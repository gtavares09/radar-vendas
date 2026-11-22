"""Avisos de alerta por e-mail e Telegram.

Um aviso por conversa analisada, com os alertas novos que passam no filtro do canal (severidade
mínima e tipos). Só vai texto mascarado, pseudônimo do cliente e o link do painel; cada trecho
passa pela trava :func:`radar.services.webhooks.safe_text`. Falha de um canal não impede os outros
e fica em ``last_error`` para a gestão ver no painel.
"""

from __future__ import annotations

import contextlib
import smtplib
import ssl
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import getaddresses

import httpx
from sqlalchemy import select

from radar.config import Settings, get_settings
from radar.db.models import Alert, Conversation, NotificationChannel
from radar.db.session import session_scope
from radar.logs import get_logger
from radar.services.webhooks import conversation_url, safe_text
from radar.taxonomy import SEVERITY_PT, Severity, label_pt
from radar.textutil import plural

log = get_logger(__name__)

CHANNEL_KINDS = ("email", "telegram")
_RANK = {s.value: s.rank for s in Severity}

#: Transporte HTTP do Telegram (testes trocam por um ``httpx.MockTransport``).
_telegram_transport: httpx.BaseTransport | None = None
#: Fábrica da conexão SMTP (testes trocam por uma falsa).
_smtp_factory: type[smtplib.SMTP] = smtplib.SMTP


def set_telegram_transport(transport: httpx.BaseTransport | None) -> None:
    global _telegram_transport
    _telegram_transport = transport


def set_smtp_factory(factory: type[smtplib.SMTP] | None) -> None:
    global _smtp_factory
    _smtp_factory = factory or smtplib.SMTP


class NotificationError(RuntimeError):
    """Um canal não conseguiu entregar. A mensagem é para a gestão."""


@dataclass(frozen=True, slots=True)
class Notice:
    subject: str
    body: str


# ---------------------------------------------------------------- destino
def parse_emails(target: str) -> list[str]:
    addresses = [address for _, address in getaddresses([target]) if "@" in address]
    if not addresses:
        raise ValueError("Informe pelo menos um e-mail.")
    return addresses


def validate_target(kind: str, target: str) -> str:
    value = target.strip()
    if kind == "email":
        return ", ".join(parse_emails(value))
    if kind == "telegram":
        if not value.lstrip("-").isdigit() and not value.startswith("@"):
            raise ValueError("Use o chat_id numérico do Telegram (ou @canal).")
        return value
    raise ValueError(f"Tipo de canal desconhecido: {kind}")


def matches(channel: NotificationChannel, alert: Alert) -> bool:
    if _RANK.get(alert.severity, 0) < _RANK.get(channel.min_severity, 3):
        return False
    return not channel.alert_types or alert.type in channel.alert_types


# ---------------------------------------------------------------- texto
def build_notice(conversation: Conversation, alerts: Sequence[Alert], settings: Settings) -> Notice:
    ordered = sorted(alerts, key=lambda a: -_RANK.get(a.severity, 0))
    worst = ordered[0].severity
    count = plural(len(ordered), "alerta novo", "alertas novos")
    seller = (
        conversation.seller.display_name if conversation.seller else "vendedor não identificado"
    )
    subject = f"[Radar de Vendas] {SEVERITY_PT.get(worst, worst)}: {count} · {seller}"
    lines = [
        f"{count.capitalize()} na conversa de {seller} com {conversation.customer_label}"
        + (f" (nota {conversation.score})" if conversation.score is not None else "")
        + ":",
        "",
    ]
    for alert in ordered[:10]:
        evidence = safe_text(alert.evidence)
        quote = f": “{evidence[:200]}”" if evidence else ""
        lines.append(
            f"• {SEVERITY_PT.get(alert.severity, alert.severity)} — {label_pt(alert.type)}{quote}"
        )
    if len(ordered) > 10:
        lines.append(f"• e mais {len(ordered) - 10}")
    lines += ["", f"Abrir no painel: {conversation_url(conversation.id, settings)}"]
    return Notice(subject=subject, body="\n".join(lines))


# ---------------------------------------------------------------- envio
def send_email(settings: Settings, recipients: Sequence[str], notice: Notice) -> None:
    if not settings.smtp_host:
        raise NotificationError("E-mail não configurado (RADAR_SMTP_HOST vazio).")
    message = EmailMessage()
    message["Subject"] = notice.subject
    message["From"] = settings.smtp_from
    message["To"] = ", ".join(recipients)
    message.set_content(notice.body)
    try:
        with _smtp_factory(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
            if settings.smtp_starttls:
                smtp.starttls(context=ssl.create_default_context())
            if settings.smtp_user:
                password = (
                    settings.smtp_password.get_secret_value() if settings.smtp_password else ""
                )
                smtp.login(settings.smtp_user, password)
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        raise NotificationError(f"Falha no envio de e-mail: {exc.__class__.__name__}") from exc


def send_telegram(settings: Settings, chat_id: str, notice: Notice) -> None:
    token = settings.telegram_bot_token.get_secret_value() if settings.telegram_bot_token else ""
    if not token:
        raise NotificationError("Telegram não configurado (RADAR_TELEGRAM_BOT_TOKEN vazio).")
    try:
        with httpx.Client(timeout=15, transport=_telegram_transport) as client:
            response = client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={
                    "chat_id": chat_id,
                    "text": f"{notice.subject}\n\n{notice.body}",
                    "disable_web_page_preview": True,
                },
            )
    except httpx.HTTPError as exc:
        raise NotificationError("Falha de conexão com o Telegram.") from exc
    if response.status_code != 200:
        description = ""
        with contextlib.suppress(ValueError):
            description = str(response.json().get("description", ""))[:200]
        raise NotificationError(f"Telegram respondeu {response.status_code} {description}".strip())


def send(channel: NotificationChannel, notice: Notice, settings: Settings) -> None:
    if channel.kind == "email":
        send_email(settings, parse_emails(channel.target), notice)
    elif channel.kind == "telegram":
        send_telegram(settings, channel.target, notice)
    else:
        raise NotificationError(f"Tipo de canal desconhecido: {channel.kind}")


def sample_notice() -> Notice:
    return Notice(
        subject="[Radar de Vendas] Teste do canal de alertas",
        body="Este é um teste: os alertas da sua equipe vão chegar aqui.",
    )


def notify_alerts(
    tenant_id: uuid.UUID, conversation_id: uuid.UUID, alert_ids: Sequence[uuid.UUID]
) -> dict[str, str]:
    """Job: avisa os canais da empresa sobre os alertas novos de uma conversa."""
    settings = get_settings()
    outcome: dict[str, str] = {}
    with session_scope(tenant_id) as db:
        conversation = db.get(Conversation, conversation_id)
        if conversation is None:
            return outcome
        alerts = list(db.scalars(select(Alert).where(Alert.id.in_(list(alert_ids)))))
        channels = db.scalars(
            select(NotificationChannel).where(NotificationChannel.is_active.is_(True))
        ).all()
        for channel in channels:
            selected = [a for a in alerts if matches(channel, a)]
            if not selected:
                continue
            try:
                send(channel, build_notice(conversation, selected, settings), settings)
            except (NotificationError, ValueError) as exc:
                channel.last_error = str(exc)[:500]
                outcome[str(channel.id)] = "erro"
                log.warning("aviso_nao_enviado", canal=str(channel.id), erro=str(exc))
            else:
                channel.last_sent_at, channel.last_error = datetime.now(UTC), ""
                outcome[str(channel.id)] = "enviado"
    return outcome
