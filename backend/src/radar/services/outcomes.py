"""Resultado da venda: quem marca, a sugestão do Radar e o aviso para os sistemas da empresa.

O resultado é sempre de alguém da empresa (pelo painel) ou de um sistema dela (pela API). O
Radar só **sugere** ("o cliente mandou o comprovante: a venda fechou?"), com o trecho da
conversa, e a sugestão vale só depois de confirmada. Assim os números de fechamento nunca
dependem de um palpite.

Uma conversa é o fio inteiro com o cliente: depois de uma venda perdida o cliente pode voltar, e
depois de ganha pode comprar de novo. Por isso o resultado tem data, e a sugestão volta a
aparecer quando uma mensagem **posterior** indica um resultado diferente.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy.orm import Session

from radar.auth.principal import Principal
from radar.config import Settings
from radar.db.models import Conversation, Message
from radar.logs import get_logger
from radar.services import webhooks
from radar.taxonomy import LossReason, OutcomeSource, SaleResult

log = get_logger(__name__)

EVENT = "venda.resultado"


class OutcomeError(ValueError):
    """Pedido de resultado inválido; a mensagem vai para quem marcou."""


def suggestion_key(result: str, message: Message | None) -> str:
    """Identifica uma sugestão (resultado + mensagem de evidência) entre reanálises."""
    anchor = message.dedupe_hash if message is not None else "conversa"
    return hashlib.sha256(f"{result}|{anchor}".encode()).hexdigest()


def to_cents(value: float | Decimal | None) -> int | None:
    if value is None:
        return None
    cents = (Decimal(str(value)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    if cents < 0:
        raise OutcomeError("O valor da venda não pode ser negativo.")
    return int(cents)


def _aware(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def suggestion_visible(
    conversation: Conversation, result: str | None, evidence_at: datetime | None, key: str
) -> bool:
    """Mostra a sugestão? Não se alguém já disse que está errada; com resultado gravado, só se
    ela for diferente e vier de uma mensagem depois do resultado (o cliente voltou)."""
    if result is None or key == conversation.outcome_dismissed:
        return False
    if conversation.outcome is None:
        return True
    if result == conversation.outcome.value:
        return False
    marked_at, seen_at = _aware(conversation.outcome_at), _aware(evidence_at)
    return marked_at is not None and seen_at is not None and seen_at > marked_at


def set_outcome(
    conversation: Conversation,
    principal: Principal,
    *,
    result: SaleResult,
    closed_at: datetime | None = None,
    value: float | Decimal | None = None,
    reason: LossReason | None = None,
    note: str = "",
    source: OutcomeSource,
    by_label: str = "",
) -> dict[str, Any]:
    """Grava o resultado. Devolve o que mudou (para a auditoria)."""
    if reason is not None and result is not SaleResult.PERDIDA:
        raise OutcomeError("O motivo só vale para venda perdida.")
    when = _aware(closed_at) or datetime.now(UTC)
    if when > datetime.now(UTC):
        raise OutcomeError("A data do resultado não pode estar no futuro.")
    before = conversation.outcome.value if conversation.outcome else None
    conversation.outcome = result
    conversation.outcome_at = when
    conversation.outcome_value_cents = to_cents(value)
    conversation.outcome_reason = reason.value if reason else None
    conversation.outcome_note = note.strip()[:2000]
    conversation.outcome_source = source.value
    conversation.outcome_by_label = (by_label or principal.label)[:200]
    conversation.outcome_by_user_id = principal.user_id
    # Decidido: a sugestão some até uma mensagem nova indicar outra coisa.
    conversation.outcome_suggestion = None
    return {
        "antes": before,
        "resultado": result.value,
        "origem": source.value,
        "valor": conversation.outcome_value_cents,
        "motivo": conversation.outcome_reason,
    }


def clear_outcome(conversation: Conversation) -> dict[str, Any]:
    """Volta a venda para "em aberto"."""
    before = conversation.outcome.value if conversation.outcome else None
    conversation.outcome = None
    conversation.outcome_at = None
    conversation.outcome_value_cents = None
    conversation.outcome_reason = None
    conversation.outcome_note = ""
    conversation.outcome_source = None
    conversation.outcome_by_label = ""
    conversation.outcome_by_user_id = None
    return {"antes": before, "resultado": None}


def dismiss_suggestion(conversation: Conversation, key: str) -> None:
    """Quem conhece a venda disse que a sugestão está errada: ela não volta para a mesma mensagem."""
    conversation.outcome_dismissed = key
    conversation.outcome_suggestion = None


def publish_outcome(db: Session, conversation: Conversation, settings: Settings) -> None:
    """Avisa os webhooks que assinam ``venda.resultado``. Nunca derruba quem marcou."""
    try:
        deliveries = webhooks.emit(
            db, conversation.tenant_id, EVENT, webhooks.outcome_data(conversation, settings)
        )
        db.commit()
    except Exception:
        db.rollback()
        log.exception("evento_de_resultado_falhou", conversation_id=str(conversation.id))
        return
    try:
        webhooks.dispatch(deliveries, conversation.tenant_id)
    except Exception:
        log.exception("envio_do_resultado_falhou", conversation_id=str(conversation.id))


DEMO_MANAGER = "Gustavo Gestor"


def apply_demo_outcome(conversation: Conversation, outcome: str, *, cutoff: datetime) -> None:
    """Demonstração: grava o desfecho que o gerador sintético deu à conversa, como um gestor
    faria com as vendas antigas. As que terminam depois de ``cutoff`` (a última semana da
    demonstração) ficam em aberto, para o Radar sugerir e alguém confirmar."""
    last, limit = _aware(conversation.last_message_at), _aware(cutoff)
    if last is None or limit is None or last >= limit or conversation.outcome is not None:
        return
    marks = {
        "ganha": (SaleResult.GANHA, None),
        "perdida": (SaleResult.PERDIDA, LossReason.DESISTIU),
        "esfriou": (SaleResult.PERDIDA, LossReason.SUMIU),
    }
    if outcome not in marks:
        return
    result, reason = marks[outcome]
    conversation.outcome = result
    conversation.outcome_at = last
    conversation.outcome_reason = reason.value if reason else None
    conversation.outcome_source = OutcomeSource.PAINEL.value
    conversation.outcome_by_label = DEMO_MANAGER


def evidence_message(db: Session, details: dict[str, Any] | None) -> Message | None:
    """A mensagem que embasa a sugestão gravada na análise (se ainda existir)."""
    suggestion = (details or {}).get("outcome") or {}
    raw = suggestion.get("message_id")
    if not raw:
        return None
    try:
        return db.get(Message, uuid.UUID(str(raw)))
    except ValueError:
        return None
