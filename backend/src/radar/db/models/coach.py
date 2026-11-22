"""Coach e busca: feedback da gestão por conversa, biblioteca de boas respostas e embeddings."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Index, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from radar.db.base import Base, IdMixin, TenantScoped, TimestampMixin, utcnow
from radar.db.types import EmbeddingType, UtcDateTime


class CoachNote(IdMixin, TenantScoped, Base):
    """Feedback da gestão para o vendedor sobre uma conversa. O vendedor lê no painel."""

    __tablename__ = "coach_notes"
    __table_args__ = (Index("ix_coach_notes_seller_created", "seller_id", "created_at"),)

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    seller_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("sellers.id", ondelete="SET NULL"), nullable=True
    )
    #: Mensagem comentada (opcional): o feedback pode ser sobre a conversa inteira.
    message_index: Mapped[int | None] = mapped_column(nullable=True)
    author_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    author_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, nullable=False)
    #: Quando o vendedor abriu o feedback pela primeira vez.
    read_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class AnswerExample(IdMixin, TimestampMixin, TenantScoped, Base):
    """Uma boa resposta de verdade, escolhida pela gestão, para a equipe aprender com ela.

    Guarda uma cópia do texto **mascarado** da situação e da resposta: o exemplo continua mesmo
    se a conversa de origem for apagada pela retenção.
    """

    __tablename__ = "answer_examples"
    __table_args__ = (Index("ix_answer_examples_tenant_label", "tenant_id", "label"),)

    #: Tipo de objeção (``objecao_preco``…), ``pedido_cliente``, ``sinal_compra`` ou ``geral``.
    label: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    #: O que o cliente disse (mascarado).
    situation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    #: O que o vendedor respondeu (mascarado).
    answer: Mapped[str] = mapped_column(Text, nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("messages.id", ondelete="SET NULL"), nullable=True
    )
    seller_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("sellers.id", ondelete="SET NULL"), nullable=True
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class MessageEmbedding(IdMixin, TenantScoped, Base):
    """Vetor de uma mensagem mascarada, para a busca em linguagem natural (pgvector)."""

    __tablename__ = "message_embeddings"
    __table_args__ = (
        # Índice aproximado (HNSW) por cosseno no PostgreSQL; no SQLite vira um índice comum.
        Index(
            "ix_message_embeddings_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    embedding: Mapped[list[float]] = mapped_column(EmbeddingType, nullable=False)
    model: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, nullable=False)
