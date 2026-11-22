"""Métricas determinísticas: tempo de resposta em horário comercial, silêncio e follow-up."""

from __future__ import annotations

import re
import statistics
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from radar.analysis.models import ConversationInput, ResponseMetrics
from radar.taxonomy import SenderRole
from radar.tenant_settings import BusinessHours
from radar.textutil import fold

#: O cliente encerrou a conversa (agradeceu, se despediu ou desistiu): não falta follow-up.
_CLOSING_RE = re.compile(
    r"\b(?:obrigad|brigad|obg|valeu|vlw|tchau|ate mais|ate logo|nao tenho mais interesse|desisti"
    r"|nao vai (?:dar|rolar)|pode me tirar da lista|mudei de planos)"
)
#: Confirmação curta do cliente que não pede resposta ("ok", "blz", "certo"). "Sim" fica de fora:
#: costuma aceitar uma oferta ("posso te mandar a simulação?" → "sim") e pede o próximo passo.
_CUSTOMER_ACK_RE = re.compile(
    r"^(?:ok\w*|okay|blz|beleza|certo|ta bom|ta certo|ta|show|perfeito|entendi|entendido|combinado"
    r"|joia|top)\b"
)
_LETTERS_RE = re.compile(r"[0-9a-z]")
#: Um follow-up é uma mensagem do vendedor enviada pelo menos este tempo depois do cliente.
FOLLOW_UP_GAP = timedelta(hours=20)


def business_minutes(start: datetime, end: datetime, hours: BusinessHours, zone: ZoneInfo) -> int:
    """Minutos entre ``start`` e ``end`` (com fuso) dentro do horário de atendimento da empresa."""
    if end <= start:
        return 0
    local_start, local_end = start.astimezone(zone), end.astimezone(zone)
    total = 0.0
    day: date = local_start.date()
    while day <= local_end.date():
        if day.weekday() in hours.weekdays:
            opens = datetime.combine(day, hours.start, tzinfo=zone)
            closes = datetime.combine(
                day, hours.end if hours.end > hours.start else time(23, 59), tzinfo=zone
            )
            overlap = (min(local_end, closes) - max(local_start, opens)).total_seconds()
            total += max(0.0, overlap)
        day += timedelta(days=1)
    return int(total // 60)


def is_closing(text: str) -> bool:
    return bool(_CLOSING_RE.search(fold(text)))


def needs_reply(text: str) -> bool:
    """A mensagem do cliente pede resposta? Agradecimento, despedida, "ok" e emoji solto não."""
    folded = fold(text).strip()
    if not _LETTERS_RE.search(folded):
        return False
    if "?" in folded:
        return True  # "obrigado! e o frete?" ainda é pergunta
    if is_closing(folded):
        return False
    return not (len(folded.split()) <= 3 and _CUSTOMER_ACK_RE.match(folded))


def compute_metrics(conversation: ConversationInput) -> ResponseMetrics:
    messages = conversation.messages
    metrics = ResponseMetrics()
    last_customer: int | None = None
    waiting: int | None = None  # última mensagem do cliente ainda sem resposta
    for message in messages:
        if message.sender is SenderRole.CLIENTE:
            last_customer = message.index
            waiting = message.index
        elif message.sender is SenderRole.VENDEDOR and waiting is not None:
            minutes = business_minutes(
                messages[waiting].sent_at,
                message.sent_at,
                conversation.business_hours,
                conversation.timezone,
            )
            metrics.replies.append((waiting, message.index, minutes))
            waiting = None
    if metrics.replies:
        values = [m for _, _, m in metrics.replies]
        metrics.median_reply_minutes = statistics.median(values)
        metrics.max_reply_minutes = max(values)

    if last_customer is None:
        return metrics
    customer_message = messages[last_customer]
    metrics.customer_closed = is_closing(customer_message.text)
    if waiting is not None and needs_reply(customer_message.text):
        # O cliente falou por último: a espera conta da primeira mensagem dele que pede resposta.
        last_seller = max(
            (m.index for m in messages if m.sender is SenderRole.VENDEDOR), default=-1
        )
        anchor = next(
            m
            for m in messages[last_seller + 1 :]
            if m.sender is SenderRole.CLIENTE and needs_reply(m.text)
        )
        metrics.pending_index = anchor.index
        metrics.pending_minutes = business_minutes(
            anchor.sent_at,
            conversation.reference_time,
            conversation.business_hours,
            conversation.timezone,
        )
        waited = conversation.reference_time - anchor.sent_at
        metrics.pending_wall_minutes = max(0, int(waited.total_seconds() // 60))
    silence = conversation.reference_time - customer_message.sent_at
    metrics.silence_hours = silence.total_seconds() / 3600
    trailing = [m for m in messages[last_customer + 1 :] if m.sender is SenderRole.VENDEDOR]
    followed_up = any(m.sent_at - customer_message.sent_at >= FOLLOW_UP_GAP for m in trailing)
    metrics.follow_up_missing = (
        bool(trailing)
        and not followed_up
        and not metrics.customer_closed
        and metrics.silence_hours >= conversation.follow_up_hours
    )
    return metrics
