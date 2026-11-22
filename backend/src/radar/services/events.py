"""O que acontece depois de uma análise gravada: webhooks e avisos dos alertas novos.

Roda depois do commit da análise (os jobs leem as linhas em outra sessão) e nunca derruba a
análise: integração com problema vira log e aparece no painel de integrações.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from radar.config import Settings
from radar.db.models import Alert, Analysis, Conversation, NotificationChannel
from radar.logs import get_logger
from radar.services import webhooks

log = get_logger(__name__)


def publish_analysis(
    db: Session,
    conversation: Conversation,
    analysis: Analysis,
    new_alerts: Sequence[Alert],
    settings: Settings,
) -> None:
    tenant_id = conversation.tenant_id
    try:
        deliveries = webhooks.emit(
            db,
            tenant_id,
            "analise.concluida",
            webhooks.analysis_data(conversation, analysis, len(new_alerts), settings),
        )
        for alert in new_alerts:
            deliveries += webhooks.emit(
                db, tenant_id, "alerta.criado", webhooks.alert_data(alert, settings)
            )
        has_channels = (
            db.scalar(
                select(NotificationChannel.id)
                .where(NotificationChannel.is_active.is_(True))
                .limit(1)
            )
            is not None
        )
        db.commit()
    except Exception:
        db.rollback()
        log.exception("eventos_da_analise_falharam", conversation_id=str(conversation.id))
        return
    try:
        webhooks.dispatch(deliveries, tenant_id)
        if new_alerts and has_channels:
            from radar.worker.jobs import enqueue_notifications

            enqueue_notifications(tenant_id, conversation.id, [a.id for a in new_alerts])
    except Exception:
        log.exception("envio_dos_eventos_falhou", conversation_id=str(conversation.id))


def alert_ids(alerts: Sequence[Alert]) -> list[uuid.UUID]:
    return [alert.id for alert in alerts]
