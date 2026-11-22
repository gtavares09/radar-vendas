"""Webhooks de saída: eventos do Radar para N8N, CRM e afins, assinados com HMAC.

Cada evento vira uma entrega por endereço assinante (``webhook_deliveries``), com o corpo fixo e
as tentativas registradas. A assinatura segue o formato usado por Stripe e GitHub:

    X-Radar-Timestamp: 1763500000
    X-Radar-Signature: sha256=<hex de HMAC-SHA256(segredo, "<timestamp>.<corpo>")>

Quem recebe recalcula o HMAC sobre o corpo cru e recusa timestamp com mais de 5 minutos. Falhou?
Nova tentativa em 30 s, 2 min, 10 min, 1 h e 6 h; depois disso a entrega fica como ``falhou`` e
pode ser reenviada pelo painel.

Privacidade: o corpo só leva texto mascarado e pseudônimos. Mesmo assim, cada campo de texto passa
pela trava :func:`radar.privacy.guard.ensure_masked` antes de sair; o que falhar é trocado por um
aviso, nunca enviado. Endereços internos (rede local, ``localhost``, metadados de nuvem) são
recusados, a menos que ``RADAR_WEBHOOK_ALLOW_PRIVATE_HOSTS=true`` (ex.: N8N no mesmo Compose).
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from radar import __version__
from radar.config import Settings, get_settings
from radar.db.models import Alert, Analysis, Conversation, WebhookDelivery, WebhookEndpoint
from radar.db.session import session_scope
from radar.logs import get_logger
from radar.privacy.guard import UnmaskedDataError, ensure_masked
from radar.taxonomy import label_pt

log = get_logger(__name__)

#: Eventos que um endereço pode assinar, com a descrição para o painel.
EVENTS: dict[str, str] = {
    "alerta.criado": "Um alerta novo apareceu numa conversa (risco ou oportunidade perdida).",
    "analise.concluida": "Uma conversa foi analisada ou reanalisada (nota, resumo, sugestão).",
    "venda.resultado": "Alguém marcou uma venda como ganha ou perdida (ou reabriu a venda).",
}
PING = "ping"
RETRY_DELAYS: tuple[timedelta, ...] = (
    timedelta(seconds=30),
    timedelta(minutes=2),
    timedelta(minutes=10),
    timedelta(hours=1),
    timedelta(hours=6),
)
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1
SIGNATURE_TOLERANCE_SECONDS = 300
_REDACTED = "[removido: dado pessoal sem máscara]"

#: Transporte HTTP do processo (testes trocam por um ``httpx.MockTransport``).
_transport: httpx.BaseTransport | None = None


def set_transport(transport: httpx.BaseTransport | None) -> None:
    global _transport
    _transport = transport


class WebhookUrlError(ValueError):
    """Endereço de webhook recusado. A mensagem é para quem cadastrou."""


# ---------------------------------------------------------------- segredo, assinatura, endereço
def new_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(32)


def sign(secret: str, timestamp: int, body: bytes) -> str:
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return "sha256=" + digest.hexdigest()


def verify_signature(
    secret: str,
    timestamp: str | int,
    body: bytes,
    signature: str,
    *,
    now: float | None = None,
    tolerance: int = SIGNATURE_TOLERANCE_SECONDS,
) -> bool:
    """Como quem recebe confere um evento (referência para a documentação e os testes)."""
    try:
        moment = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs((now if now is not None else time.time()) - moment) > tolerance:
        return False
    return hmac.compare_digest(sign(secret, moment, body), signature)


def _blocked(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def validate_url(url: str, settings: Settings | None = None) -> str:
    """Normaliza e confere o endereço. Sem rede interna (SSRF), salvo configuração explícita."""
    settings = settings or get_settings()
    value = url.strip()
    parts = urlsplit(value)
    allow_private = settings.webhook_allow_private_hosts
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise WebhookUrlError("Use um endereço completo, começando com https://.")
    if parts.scheme == "http" and not allow_private and settings.environment == "prod":
        raise WebhookUrlError("Em produção, o webhook precisa usar https://.")
    if parts.username or parts.password:
        raise WebhookUrlError("Não coloque usuário e senha no endereço; use a assinatura.")
    if len(value) > 500:
        raise WebhookUrlError("Endereço longo demais (máximo de 500 caracteres).")
    if allow_private:
        return value
    host = parts.hostname
    try:
        literal = ipaddress.ip_address(host)
        addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [literal]
    except ValueError:
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            raise WebhookUrlError("Endereço interno não é permitido.") from None
        try:
            infos = socket.getaddrinfo(host, parts.port or 443, proto=socket.IPPROTO_TCP)
        except OSError as exc:
            raise WebhookUrlError(f"Não consegui resolver o endereço {host}.") from exc
        addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    if any(_blocked(address) for address in addresses):
        raise WebhookUrlError(
            "Endereço interno não é permitido. Para um N8N na mesma rede, ligue "
            "RADAR_WEBHOOK_ALLOW_PRIVATE_HOSTS."
        )
    return value


# ---------------------------------------------------------------- corpo dos eventos
def safe_text(value: str | None) -> str:
    """Texto que vai sair: se ainda tiver dado pessoal estruturado, não sai."""
    if not value:
        return ""
    try:
        ensure_masked(value)
    except UnmaskedDataError:
        log.warning("webhook_texto_com_dado_pessoal_removido")
        return _REDACTED
    return value


def conversation_url(conversation_id: uuid.UUID, settings: Settings) -> str:
    return f"{settings.public_base_url.rstrip('/')}/conversas/{conversation_id}"


def _conversation_data(conversation: Conversation, settings: Settings) -> dict[str, Any]:
    seller = conversation.seller
    return {
        "id": str(conversation.id),
        "cliente": conversation.customer_label,
        "vendedor": {"id": str(seller.id), "nome": seller.display_name} if seller else None,
        "origem": conversation.source.value,
        "playbook": conversation.playbook,
        "nota": conversation.score,
        "alertas_abertos": conversation.open_alerts,
        "severidade_maxima": conversation.max_severity,
        "resultado": conversation.outcome.value if conversation.outcome else None,
        "chance": conversation.chance,
        "url": conversation_url(conversation.id, settings),
    }


def alert_data(alert: Alert, settings: Settings) -> dict[str, Any]:
    return {
        "alerta": {
            "id": str(alert.id),
            "tipo": alert.type,
            "rotulo": label_pt(alert.type),
            "categoria": alert.category,
            "severidade": alert.severity,
            "mensagem": alert.message_index,
            "evidencia": safe_text(alert.evidence),
            "explicacao": safe_text(alert.explanation),
            "camadas": sorted(alert.sources or {}),
        },
        "conversa": _conversation_data(alert.conversation, settings),
    }


def analysis_data(
    conversation: Conversation, analysis: Analysis, new_alerts: int, settings: Settings
) -> dict[str, Any]:
    return {
        "analise": {
            "id": str(analysis.id),
            "nota": analysis.score,
            "resumo": safe_text(analysis.summary),
            "sugestao": safe_text(analysis.suggestion),
            "etapa": analysis.stage,
            "sentimento": analysis.sentiment,
            "camadas": analysis.layers,
            "criterios": [
                {"id": c["id"], "rotulo": c["label"], "pontos": c["points"], "maximo": c["maximum"]}
                for c in analysis.criteria
            ],
            "alertas_novos": new_alerts,
        },
        "conversa": _conversation_data(conversation, settings),
    }


def outcome_data(conversation: Conversation, settings: Settings) -> dict[str, Any]:
    cents = conversation.outcome_value_cents
    return {
        "venda": {
            "resultado": conversation.outcome.value if conversation.outcome else None,
            "quando": conversation.outcome_at.isoformat() if conversation.outcome_at else None,
            "valor": round(cents / 100, 2) if cents is not None else None,
            "motivo": conversation.outcome_reason,
            "origem": conversation.outcome_source,
            "marcado_por": conversation.outcome_by_label or None,
        },
        "conversa": _conversation_data(conversation, settings),
    }


# ---------------------------------------------------------------- emissão e entrega
def emit(db: Session, tenant_id: uuid.UUID, event: str, data: dict[str, Any]) -> list[uuid.UUID]:
    """Cria uma entrega por endereço ativo que assina o evento. Envie depois do commit
    (:func:`dispatch`)."""
    endpoints = db.scalars(
        select(WebhookEndpoint).where(
            WebhookEndpoint.tenant_id == tenant_id, WebhookEndpoint.is_active.is_(True)
        )
    ).all()
    now = datetime.now(UTC)
    ids = []
    for endpoint in endpoints:
        if event != PING and event not in (endpoint.events or []):
            continue
        delivery = WebhookDelivery(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            endpoint_id=endpoint.id,
            event=event,
            payload={
                "id": str(uuid.uuid4()),
                "evento": event,
                "criado_em": now.isoformat(),
                "empresa": str(tenant_id),
                "dados": data,
            },
            next_attempt_at=now,
        )
        db.add(delivery)
        ids.append(delivery.id)
    return ids


def dispatch(delivery_ids: Sequence[uuid.UUID], tenant_id: uuid.UUID) -> None:
    from radar.worker.jobs import enqueue_webhook

    for delivery_id in delivery_ids:
        enqueue_webhook(delivery_id, tenant_id, attempt=0)


def deliver(delivery_id: uuid.UUID, tenant_id: uuid.UUID) -> str:
    """Uma tentativa de entrega. Devolve o status (``entregue``, ``pendente`` ou ``falhou``)."""
    settings = get_settings()
    retry: tuple[int, timedelta] | None = None
    with session_scope(tenant_id) as db:
        delivery = db.get(WebhookDelivery, delivery_id)
        if delivery is None or delivery.status != "pendente":
            return delivery.status if delivery is not None else "inexistente"
        endpoint = delivery.endpoint
        now = datetime.now(UTC)
        if not endpoint.is_active:
            delivery.status, delivery.error, delivery.next_attempt_at = (
                "falhou",
                "endereço desativado",
                None,
            )
            return delivery.status
        body = json.dumps(delivery.payload, ensure_ascii=False, separators=(",", ":")).encode()
        timestamp = int(time.time())
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": f"RadarDeVendas-Webhook/{__version__}",
            "X-Radar-Event": delivery.event,
            "X-Radar-Delivery": str(delivery.id),
            "X-Radar-Timestamp": str(timestamp),
            "X-Radar-Signature": sign(endpoint.secret, timestamp, body),
        }
        status_code: int | None = None
        try:
            # Confere de novo na hora de enviar: o DNS pode ter mudado desde o cadastro.
            url = validate_url(endpoint.url, settings)
            with httpx.Client(
                timeout=settings.webhook_timeout_seconds,
                follow_redirects=False,
                transport=_transport,
            ) as client:
                response = client.post(url, content=body, headers=headers)
            status_code = response.status_code
            error = "" if 200 <= status_code < 300 else f"HTTP {status_code}"
        except (httpx.HTTPError, WebhookUrlError) as exc:
            error = str(exc)[:500] or exc.__class__.__name__
        delivery.attempts += 1
        delivery.response_status = status_code
        if not error:
            delivery.status, delivery.error, delivery.next_attempt_at = "entregue", "", None
            delivery.delivered_at = now
            endpoint.last_success_at, endpoint.consecutive_failures = now, 0
        else:
            delivery.error = error
            endpoint.last_failure_at = now
            endpoint.consecutive_failures += 1
            if delivery.attempts >= MAX_ATTEMPTS or delivery.event == PING:
                delivery.status, delivery.next_attempt_at = "falhou", None
            else:
                delay = RETRY_DELAYS[delivery.attempts - 1]
                delivery.next_attempt_at = now + delay
                retry = (delivery.attempts, delay)
            log.warning(
                "webhook_falhou",
                entrega=str(delivery.id),
                tentativa=delivery.attempts,
                erro=error,
            )
        status = delivery.status
    if retry is not None and settings.queue_mode != "sync":
        # No modo sync (testes) não há atraso: a nova tentativa fica com o agendador.
        from radar.worker.jobs import enqueue_webhook

        enqueue_webhook(delivery_id, tenant_id, attempt=retry[0], delay=retry[1])
    return status


def resend(db: Session, delivery: WebhookDelivery) -> None:
    """Volta uma entrega para a fila, do zero (o corpo é o mesmo)."""
    delivery.status, delivery.attempts, delivery.error = "pendente", 0, ""
    delivery.next_attempt_at = datetime.now(UTC)
    delivery.delivered_at = None


def retry_overdue(now: datetime | None = None) -> int:
    """Reenfileira entregas pendentes esquecidas (worker reiniciado no meio). Agendador."""
    from radar.worker.jobs import enqueue_webhook

    now = now or datetime.now(UTC)
    with session_scope() as db:
        rows = db.execute(
            select(WebhookDelivery.id, WebhookDelivery.tenant_id, WebhookDelivery.attempts).where(
                WebhookDelivery.status == "pendente",
                WebhookDelivery.next_attempt_at <= now - timedelta(minutes=2),
            )
        ).all()
    for delivery_id, tenant_id, attempts in rows:
        enqueue_webhook(delivery_id, tenant_id, attempt=attempts)
    return len(rows)
