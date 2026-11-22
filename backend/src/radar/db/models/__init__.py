"""Modelos ORM. Importar este pacote registra todas as tabelas em ``Base.metadata``."""

from radar.db.models.analysis import Alert, Analysis, StageMetric, TenantPlaybook
from radar.db.models.coach import AnswerExample, CoachNote, MessageEmbedding
from radar.db.models.conversations import Conversation, Import, Message
from radar.db.models.core import ApiToken, AuditLog, Seller, Tenant, User
from radar.db.models.integrations import (
    NotificationChannel,
    WebhookDelivery,
    WebhookEndpoint,
    WhatsAppCloudNumber,
)
from radar.db.models.jobs import QueuedJob
from radar.db.models.privacy import PARTICIPANT_ENTRY, PiiIndexEntry
from radar.db.models.whatsapp import RemovalRequest, WhatsAppConnection, WhatsAppIgnoredContact

__all__ = [
    "PARTICIPANT_ENTRY",
    "Alert",
    "Analysis",
    "AnswerExample",
    "ApiToken",
    "AuditLog",
    "CoachNote",
    "Conversation",
    "Import",
    "Message",
    "MessageEmbedding",
    "NotificationChannel",
    "PiiIndexEntry",
    "QueuedJob",
    "RemovalRequest",
    "Seller",
    "StageMetric",
    "Tenant",
    "TenantPlaybook",
    "User",
    "WebhookDelivery",
    "WebhookEndpoint",
    "WhatsAppCloudNumber",
    "WhatsAppConnection",
    "WhatsAppIgnoredContact",
]
