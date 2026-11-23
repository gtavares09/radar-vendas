"""Integrações: webhooks de saída, canais de alerta e números da WhatsApp Cloud API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from radar.db.base import Base, IdMixin, TenantScoped, TimestampMixin, utcnow
from radar.db.models.core import Seller
from radar.db.types import EncryptedText, JSONType, UtcDateTime


class WebhookEndpoint(IdMixin, TimestampMixin, TenantScoped, Base):
    """Um endereço que recebe eventos do Radar (N8N, CRM, Zapier…), assinados com HMAC."""

    __tablename__ = "webhook_endpoints"

    url: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    #: Segredo da assinatura. Cifrado: o Radar precisa dele em claro para assinar.
    secret: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    #: Eventos assinados (``alerta.criado``, ``analise.concluida``…).
    events: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    last_success_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    last_failure_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    #: Entregas que falharam em sequência (zera a cada sucesso).
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class WebhookDelivery(IdMixin, TenantScoped, Base):
    """Uma entrega de um evento a um endereço, com as tentativas."""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        Index("ix_webhook_deliveries_endpoint_created", "endpoint_id", "created_at"),
        Index("ix_webhook_deliveries_status_next", "status", "next_attempt_at"),
    )

    endpoint_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("webhook_endpoints.id", ondelete="CASCADE"), nullable=False
    )
    event: Mapped[str] = mapped_column(String(60), nullable=False)
    #: Corpo enviado (só texto mascarado). O mesmo em todas as tentativas.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    #: ``pendente`` | ``entregue`` | ``falhou``
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="pendente")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    response_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)

    endpoint: Mapped[WebhookEndpoint] = relationship(lazy="joined")


class NotificationChannel(IdMixin, TimestampMixin, TenantScoped, Base):
    """Para onde vão os avisos de alerta: e-mail ou Telegram."""

    __tablename__ = "notification_channels"

    #: ``email`` | ``telegram``
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    #: E-mails separados por vírgula, ou o ``chat_id`` do Telegram. Cifrado (é dado pessoal).
    target: Mapped[str] = mapped_column(EncryptedText, nullable=False)
    #: Avisa a partir desta severidade (``critico``, ``atencao`` ou ``info``); ``nenhum`` deixa o
    #: canal só para o resumo semanal.
    min_severity: Mapped[str] = mapped_column(String(10), nullable=False, default="critico")
    #: Só estes tipos de alerta (vazio = todos).
    alert_types: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_sent_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: Recebe o resumo da semana toda segunda às 8h (fuso da empresa).
    weekly_digest: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: Quando o último resumo semanal saiu (ou foi pulado por falta de movimento).
    last_digest_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class WhatsAppCloudNumber(IdMixin, TimestampMixin, TenantScoped, Base):
    """Um número da WhatsApp Cloud API (oficial) ligado a um vendedor, em modo espelho."""

    __tablename__ = "whatsapp_cloud_numbers"

    #: ``phone_number_id`` da Meta (único na instalação: é por ele que o webhook acha a empresa).
    phone_number_id: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    seller_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("sellers.id", ondelete="CASCADE"), nullable=False
    )
    #: Só os 4 últimos dígitos do número, para a gestão conferir qual é.
    phone_tail: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_event_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)

    seller: Mapped[Seller] = relationship(lazy="joined")
