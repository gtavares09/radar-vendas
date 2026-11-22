"""Exportação em CSV (alertas e conversas), pronta para abrir no Excel em português.

Ponto e vírgula como separador e BOM UTF-8 (o Excel brasileiro usa vírgula como decimal e só
reconhece acentos com o BOM). Células que começam com ``=``, ``+``, ``-`` ou ``@`` ganham um
apóstrofo na frente, para o Excel não executar fórmula vinda de texto de conversa (CSV injection).
Só texto mascarado e pseudônimo de cliente.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import Session

from radar.db.models import Alert, Conversation
from radar.taxonomy import SEVERITY_PT, label_pt

MAX_ROWS = 50_000
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def cell(value: object) -> str:
    if value is None:
        return ""
    text = str(value)
    return "'" + text if text.startswith(_FORMULA_START) else text


def local_time(value: datetime | None, zone: ZoneInfo) -> str:
    return value.astimezone(zone).strftime("%d/%m/%Y %H:%M") if value is not None else ""


def to_csv(header: Sequence[str], rows: Iterable[Sequence[object]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([cell(value) for value in row])
    return buffer.getvalue().encode("utf-8-sig")


ALERT_HEADER = (
    "criado_em",
    "severidade",
    "tipo",
    "alerta",
    "status",
    "vendedor",
    "cliente",
    "conversa_id",
    "mensagem",
    "evidencia",
    "explicacao",
    "camadas",
    "responsavel",
    "revisado_em",
    "nota_da_revisao",
)


def alerts_csv(db: Session, filters: Sequence[ColumnElement[bool]], zone: ZoneInfo) -> bytes:
    rows = db.scalars(
        select(Alert).where(*filters).order_by(Alert.created_at.desc()).limit(MAX_ROWS)
    )

    def lines() -> Iterable[Sequence[object]]:
        for alert in rows:
            conversation = alert.conversation
            yield (
                local_time(alert.created_at, zone),
                SEVERITY_PT.get(alert.severity, alert.severity),
                alert.type,
                label_pt(alert.type),
                alert.status.value,
                conversation.seller.display_name if conversation.seller else "",
                conversation.customer_label,
                conversation.id,
                alert.message_index if alert.message_index is not None else "",
                alert.evidence,
                alert.explanation,
                ", ".join(sorted(alert.sources or {})),
                alert.assigned_to.name if alert.assigned_to else "",
                local_time(alert.reviewed_at, zone),
                alert.review_note,
            )

    return to_csv(ALERT_HEADER, lines())


CONVERSATION_HEADER = (
    "conversa_id",
    "cliente",
    "vendedor",
    "origem",
    "playbook",
    "status",
    "mensagens",
    "do_vendedor",
    "do_cliente",
    "audios",
    "inicio",
    "ultima_mensagem",
    "nota",
    "alertas_abertos",
    "severidade_maxima",
    "analisada_em",
)


def conversations_csv(db: Session, filters: Sequence[ColumnElement[bool]], zone: ZoneInfo) -> bytes:
    rows = db.scalars(
        select(Conversation)
        .where(*filters)
        .order_by(Conversation.last_message_at.desc().nulls_last())
        .limit(MAX_ROWS)
    )

    def lines() -> Iterable[Sequence[object]]:
        for conversation in rows:
            yield (
                conversation.id,
                conversation.customer_label,
                conversation.seller.display_name if conversation.seller else "",
                conversation.source.value,
                conversation.playbook,
                conversation.status.value,
                conversation.message_count,
                conversation.seller_message_count,
                conversation.customer_message_count,
                conversation.audio_count,
                local_time(conversation.started_at, zone),
                local_time(conversation.last_message_at, zone),
                conversation.score if conversation.score is not None else "",
                conversation.open_alerts,
                SEVERITY_PT.get(conversation.max_severity or "", ""),
                local_time(conversation.analyzed_at, zone),
            )

    return to_csv(CONVERSATION_HEADER, lines())
