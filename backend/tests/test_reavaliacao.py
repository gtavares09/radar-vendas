"""Reavaliação das conversas ao vivo paradas: cliente esperando resposta e follow-up.

Um export é uma foto (o "agora" é a hora em que chegou); uma conversa do WhatsApp conectado ou da
API continua no tempo, então o Radar volta a olhar para ela depois da última mensagem.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from radar.db.models import Alert, Analysis, Conversation, Message, Tenant
from radar.services import analysis as service
from radar.taxonomy import ConversationStatus, ImportSource, MessageKind, SenderRole
from radar.tenant_settings import BusinessHours
from radar.worker.runner import PERIODIC


@pytest.fixture
def tenant(make_tenant: Callable[..., Tenant], db: Session) -> Tenant:
    tenant = make_tenant()
    settings = tenant.get_settings()
    # Atendimento 24 h todos os dias: o teste não depende do dia e da hora em que roda.
    settings.business_hours = BusinessHours(start=time(0, 0), end=time(0, 0), weekdays=[*range(7)])
    tenant.set_settings(settings)
    db.commit()
    return tenant


def _conversation(
    db: Session,
    tenant: Tenant,
    lines: list[tuple[SenderRole, str]],
    *,
    last_at: datetime,
    source: ImportSource = ImportSource.EVOLUTION,
) -> Conversation:
    conversation = Conversation(
        tenant_id=tenant.id,
        source=source,
        external_id=f"teste:{uuid.uuid4().hex}",
        fingerprint=uuid.uuid4().hex,
        playbook="generico",
        status=ConversationStatus.ANALISADA,
        last_message_at=last_at,
        analyzed_at=last_at + timedelta(minutes=1),
    )
    db.add(conversation)
    db.flush()
    for position, (sender, text) in enumerate(lines):
        sent_at = last_at - timedelta(minutes=2 * (len(lines) - 1 - position))
        db.add(
            Message(
                tenant_id=tenant.id,
                conversation_id=conversation.id,
                position=position,
                sent_at=sent_at,
                sender_role=sender,
                kind=MessageKind.TEXTO,
                text_raw=text,
                text_masked=text,
                dedupe_hash=hashlib.sha256(f"{position}{text}".encode()).hexdigest(),
            )
        )
    db.commit()
    return conversation


def _alert_types(db: Session, conversation: Conversation) -> set[str]:
    db.expire_all()
    return set(db.scalars(select(Alert.type).where(Alert.conversation_id == conversation.id)))


WAITING = [
    (SenderRole.CLIENTE, "Oi, vocês entregam em Sorocaba?"),
    (SenderRole.VENDEDOR, "Entregamos sim"),
    (SenderRole.CLIENTE, "E qual o prazo? Preciso pra sexta"),
]


def test_conversa_ao_vivo_parada_ganha_o_alerta_de_cliente_sem_resposta(
    db: Session, tenant: Tenant
):
    now = datetime.now(UTC)
    conversation = _conversation(db, tenant, WAITING, last_at=now - timedelta(hours=3))
    assert "cliente_sem_resposta" not in _alert_types(db, conversation)

    assert service.enqueue_due_rechecks(now) == 1  # fila síncrona nos testes
    assert "cliente_sem_resposta" in _alert_types(db, conversation)
    current = db.scalar(
        select(Analysis).where(
            Analysis.conversation_id == conversation.id, Analysis.is_current.is_(True)
        )
    )
    assert current is not None
    assert current.details["metrics"]["pending_index"] == 2

    # Já reavaliada depois do ponto de 2 h: só volta a olhar no próximo ponto (6 h).
    assert service.enqueue_due_rechecks(now + timedelta(minutes=30)) == 0
    assert service.enqueue_due_rechecks(now + timedelta(hours=4)) == 1


def test_export_e_conversa_antiga_nao_sao_reavaliados(db: Session, tenant: Tenant):
    now = datetime.now(UTC)
    _conversation(
        db, tenant, WAITING, last_at=now - timedelta(hours=3), source=ImportSource.WHATSAPP_EXPORT
    )
    _conversation(db, tenant, WAITING, last_at=now - timedelta(days=20))
    assert service.due_rechecks(now) == []


def test_ponto_de_follow_up_segue_o_prazo_da_empresa(db: Session, tenant: Tenant):
    settings = tenant.get_settings()
    settings.follow_up_hours = 72
    tenant.set_settings(settings)
    db.commit()
    now = datetime.now(UTC)
    conversation = _conversation(db, tenant, WAITING, last_at=now - timedelta(hours=73))
    conversation.analyzed_at = now - timedelta(hours=40)  # depois dos pontos de 2, 6 e 24 h
    db.commit()
    assert service.due_rechecks(now) == [(conversation.id, tenant.id)]
    assert service.due_rechecks(now - timedelta(hours=2)) == []


def test_reavaliacao_sem_mudanca_nao_repete_o_evento(
    db: Session, tenant: Tenant, monkeypatch: pytest.MonkeyPatch
):
    published: list[uuid.UUID] = []
    monkeypatch.setattr(
        "radar.services.events.publish_analysis",
        lambda _db, conversation, *_args: published.append(conversation.id),
    )
    now = datetime.now(UTC)
    lines = [(SenderRole.CLIENTE, "Quanto custa?"), (SenderRole.VENDEDOR, "R$ 99, segue o link")]
    conversation = _conversation(db, tenant, lines, last_at=now - timedelta(hours=3))
    service.recheck_conversation(conversation.id, tenant.id)
    assert published == [conversation.id]  # primeira análise gravada: nota nova
    service.recheck_conversation(conversation.id, tenant.id)
    assert published == [conversation.id]


def test_mensagem_nova_tira_a_conversa_da_reavaliacao(db: Session, tenant: Tenant):
    now = datetime.now(UTC)
    conversation = _conversation(db, tenant, WAITING, last_at=now - timedelta(hours=3))
    conversation.status = ConversationStatus.AGUARDANDO
    db.commit()
    assert service.due_rechecks(now) == []
    service.recheck_conversation(conversation.id, tenant.id)
    assert _alert_types(db, conversation) == set()


def test_agendador_tem_a_tarefa():
    assert "conversas_paradas" in {name for name, _every, _func in PERIODIC}
