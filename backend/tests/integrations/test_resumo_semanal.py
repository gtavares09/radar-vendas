"""Resumo da semana por e-mail e Telegram: o que entra, quando sai e o que o painel mostra."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from radar.config import get_settings, reset_settings_cache
from radar.db.models import Alert, Conversation, NotificationChannel, Seller, Tenant
from radar.services import digest, notifications
from radar.taxonomy import ConversationStatus, ImportSource, Role, SaleResult
from radar.testing import AccountFactory
from radar.worker.runner import PERIODIC

SP = ZoneInfo("America/Sao_Paulo")
#: Segunda, 23/11/2026, 9h em São Paulo: a semana resumida é a de 16 a 22/11.
NOW = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
IN_WEEK = datetime(2026, 11, 18, 15, 0, tzinfo=UTC)


class FakeSMTP:
    sent: ClassVar[list[EmailMessage]] = []

    def __init__(self, host: str, port: int, timeout: float = 0) -> None:
        self.host = host

    def __enter__(self) -> FakeSMTP:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def starttls(self, context: object = None) -> None:
        return None

    def login(self, user: str, password: str) -> None:
        return None

    def send_message(self, message: EmailMessage) -> None:
        FakeSMTP.sent.append(message)


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[EmailMessage]]:
    monkeypatch.setenv("RADAR_SMTP_HOST", "smtp.exemplo.test")
    reset_settings_cache()
    FakeSMTP.sent = []
    notifications.set_smtp_factory(FakeSMTP)  # type: ignore[arg-type]
    yield FakeSMTP.sent
    notifications.set_smtp_factory(None)
    monkeypatch.delenv("RADAR_SMTP_HOST")
    reset_settings_cache()


def _conversation(
    db: Session,
    tenant: Tenant,
    seller: Seller | None,
    *,
    score: int,
    last_at: datetime = IN_WEEK,
    **fields: Any,
) -> Conversation:
    conversation = Conversation(
        tenant_id=tenant.id,
        seller_id=seller.id if seller else None,
        source=ImportSource.API,
        external_id=f"teste:{uuid.uuid4().hex}",
        fingerprint=uuid.uuid4().hex,
        customer_label=f"Cliente {uuid.uuid4().hex[:4].upper()}",
        playbook="generico",
        status=ConversationStatus.ANALISADA,
        last_message_at=last_at,
        analyzed_at=last_at + timedelta(minutes=1),
        score=score,
        **fields,
    )
    db.add(conversation)
    db.flush()
    return conversation


def _alert(db: Session, conversation: Conversation, kind: str, severity: str) -> Alert:
    alert = Alert(
        tenant_id=conversation.tenant_id,
        conversation_id=conversation.id,
        fingerprint=hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
        type=kind,
        category="risco" if severity == "critico" else "oportunidade",
        severity=severity,
        message_index=1,
        evidence="Contemplação garantida",
        explanation="",
    )
    db.add(alert)
    return alert


@pytest.fixture
def team(
    db: Session, make_tenant: Callable[..., Tenant], make_seller: Callable[..., Seller]
) -> Tenant:
    tenant = make_tenant("Plano Certo")
    carla = make_seller(tenant, "Carla Mendes")
    bruno = make_seller(tenant, "Bruno Teixeira")
    for score in (90, 84):
        _conversation(db, tenant, carla, score=score)
    won = _conversation(
        db,
        tenant,
        carla,
        score=88,
        outcome=SaleResult.GANHA,
        outcome_at=IN_WEEK,
        outcome_value_cents=250_000,
    )
    _conversation(db, tenant, bruno, score=58, outcome=SaleResult.PERDIDA, outcome_at=IN_WEEK)
    risky = _conversation(db, tenant, bruno, score=40)
    _alert(db, risky, "promessa_indevida", "critico")
    waiting = _conversation(db, tenant, bruno, score=61)
    _alert(db, waiting, "cliente_sem_resposta", "atencao")
    _conversation(db, tenant, carla, score=75, chance="alta", last_at=NOW - timedelta(days=3))
    _conversation(db, tenant, carla, score=70, outcome_suggestion="ganha")
    # A semana anterior, para comparar a nota média.
    _conversation(db, tenant, carla, score=50, last_at=IN_WEEK - timedelta(days=7))
    _ = won
    db.commit()
    return tenant


# ---------------------------------------------------------------- calendário
def test_semana_e_hora_do_envio_no_fuso_da_empresa():
    week = digest.last_week(NOW, SP)
    assert week.start == datetime(2026, 11, 16, 3, 0, tzinfo=UTC)
    assert week.end == datetime(2026, 11, 23, 3, 0, tzinfo=UTC)
    assert week.label == "16/11 a 22/11"
    assert digest.send_moment(NOW, SP) == datetime(2026, 11, 23, 11, 0, tzinfo=UTC)
    # Num domingo, a "semana completa" ainda é a anterior, e o envio desta semana já passou.
    sunday = datetime(2026, 11, 29, 20, 0, tzinfo=UTC)
    assert digest.last_week(sunday, SP).label == "16/11 a 22/11"
    assert digest.send_moment(sunday, SP) == datetime(2026, 11, 23, 11, 0, tzinfo=UTC)


def test_resumo_tem_destaques_numeros_e_o_que_pede_acao(db: Session, team: Tenant):
    notice = digest.build_digest(db, team, get_settings(), now=NOW)
    assert notice is not None
    assert notice.subject == (
        "[Radar de Vendas] Resumo da semana de 16/11 a 22/11 · 50% de fechamento"
    )
    body = notice.body
    assert body.startswith("Resumo da semana de 16/11 a 22/11 · Plano Certo")
    assert "Destaques\n• A equipe fechou 1 de 2 vendas com resultado marcado (50%).\n\n" in body
    assert "• 8 conversas analisadas, nota média 71 (semana anterior: 50)." in body
    assert "1 ganhas e 1 perdidas (50% de fechamento), R$ 2.500,00 em vendas ganhas" in body
    assert (
        "Melhor nota: Carla Mendes (81 em 5 conversas); pede atenção: Bruno Teixeira (53 em 3"
        in body
    )
    assert "• 1 alerta crítico em aberto" in body
    assert "  • Promessa indevida · Bruno Teixeira com Cliente " in body
    assert "• 1 cliente esperando resposta do vendedor" in body
    assert "• 1 venda com chance alta parada há mais de 2 dias:" in body
    assert "sem mensagem há 3 dias" in body
    assert "• 1 resultado de venda sugerido pelo Radar para confirmar" in body
    assert "/conversas?venda=confirmar" in body
    assert body.rstrip().endswith("/insights")
    # Só pseudônimo e texto mascarado: a evidência do alerta não entra no resumo.
    assert "garantida" not in body


def test_semana_parada_nao_gera_resumo(db: Session, make_tenant: Callable[..., Tenant]):
    tenant = make_tenant()
    assert digest.build_digest(db, tenant, get_settings(), now=NOW) is None


def test_resumo_de_uma_empresa_nao_conta_o_da_outra(
    db: Session, team: Tenant, make_tenant: Callable[..., Tenant]
):
    other = make_tenant("Outra")
    for _ in range(3):
        _alert(db, _conversation(db, other, None, score=30), "promessa_indevida", "critico")
    db.commit()
    from radar.db.session import session_scope

    with session_scope(team.id) as scoped:
        tenant = scoped.get(Tenant, team.id)
        assert tenant is not None
        notice = digest.build_digest(scoped, tenant, get_settings(), now=NOW)
    assert notice is not None
    assert "• 1 alerta crítico em aberto" in notice.body


# ---------------------------------------------------------------- agenda
def _channel(db: Session, tenant: Tenant, **fields: Any) -> NotificationChannel:
    values: dict[str, Any] = {
        "kind": "email",
        "name": "Gestão",
        "target": "gestao@exemplo.test",
        "min_severity": "nenhum",
        "weekly_digest": True,
        **fields,
    }
    channel = NotificationChannel(tenant_id=tenant.id, **values)
    db.add(channel)
    db.commit()
    channel.created_at = NOW - timedelta(days=10)
    db.commit()
    return channel


def test_resumo_sai_uma_vez_por_semana_e_so_para_quem_pediu(
    db: Session, team: Tenant, smtp: list[EmailMessage]
):
    wanted = _channel(db, team)
    _channel(db, team, weekly_digest=False)
    late = _channel(db, team)
    late.created_at = NOW - timedelta(minutes=10)  # criado depois das 8h desta segunda
    db.commit()

    assert digest.due_channels(NOW - timedelta(hours=2)) == {}  # 7h: ainda não
    assert digest.due_channels(NOW) == {team.id: [wanted.id]}
    assert digest.send_weekly_digests(NOW) == {str(wanted.id): "enviado"}
    (message,) = smtp
    assert message["Subject"].startswith("[Radar de Vendas] Resumo da semana de 16/11 a 22/11")
    assert "Para agir agora" in message.get_content()

    assert digest.due_channels(NOW + timedelta(hours=1)) == {}
    next_monday = NOW + timedelta(days=7)
    assert set(digest.due_channels(next_monday)[team.id]) == {wanted.id, late.id}


def test_semana_sem_movimento_marca_e_nao_manda(
    db: Session, make_tenant: Callable[..., Tenant], smtp: list[EmailMessage]
):
    tenant = make_tenant()
    channel = _channel(db, tenant)
    assert digest.send_weekly_digests(NOW) == {str(channel.id): "sem_movimento"}
    assert smtp == []
    assert digest.due_channels(NOW + timedelta(hours=1)) == {}


def test_canal_com_erro_fica_marcado_e_nao_tenta_a_cada_15_minutos(db: Session, team: Tenant):
    channel = _channel(db, team)  # sem RADAR_SMTP_HOST: o envio falha
    assert digest.send_weekly_digests(NOW) == {str(channel.id): "erro"}
    db.refresh(channel)
    assert "RADAR_SMTP_HOST" in channel.last_error
    assert digest.due_channels(NOW + timedelta(minutes=15)) == {}


def test_agendador_tem_o_resumo():
    assert "resumo_semanal" in {name for name, _every, _func in PERIODIC}


# ---------------------------------------------------------------- API e painel
def test_canal_so_de_resumo_previa_e_envio_na_hora(
    client: TestClient, make_account: AccountFactory, smtp: list[EmailMessage]
):
    admin = make_account(Role.ADMIN)
    gestor = make_account(Role.GESTOR, tenant=admin.tenant)
    created = client.post(
        "/api/v1/integrations/channels",
        headers=admin.headers,
        json={
            "kind": "email",
            "target": "gestao@exemplo.test",
            "min_severity": "nenhum",
            "weekly_digest": True,
        },
    )
    assert created.status_code == 201, created.text
    channel = created.json()
    assert (channel["weekly_digest"], channel["min_severity"]) == (True, "nenhum")
    assert channel["last_digest_at"] is None

    empty = client.get("/api/v1/integrations/digest/preview", headers=admin.headers)
    assert empty.status_code == 200, empty.text
    assert empty.json()["empty"] is True
    assert (
        client.get("/api/v1/integrations/digest/preview", headers=gestor.headers).status_code == 403
    )
    nothing = client.post(
        f"/api/v1/integrations/channels/{channel['id']}/digest", headers=admin.headers
    ).json()
    assert nothing["ok"] is False
    assert smtp == []

    changed = client.patch(
        f"/api/v1/integrations/channels/{channel['id']}",
        headers=admin.headers,
        json={"weekly_digest": False},
    )
    assert changed.json()["weekly_digest"] is False


def test_previa_e_envio_com_movimento(
    client: TestClient,
    make_account: AccountFactory,
    db: Session,
    smtp: list[EmailMessage],
    monkeypatch: pytest.MonkeyPatch,
):
    admin = make_account(Role.ADMIN)
    seller = Seller(tenant_id=admin.tenant.id, display_name="Carla Mendes", aliases=[])
    db.add(seller)
    db.flush()
    last_week = digest.last_week(datetime.now(UTC), SP)
    _conversation(db, admin.tenant, seller, score=80, last_at=last_week.start + timedelta(days=2))
    db.commit()
    channel = client.post(
        "/api/v1/integrations/channels",
        headers=admin.headers,
        json={"kind": "email", "target": "gestao@exemplo.test", "weekly_digest": True},
    ).json()

    preview = client.get("/api/v1/integrations/digest/preview", headers=admin.headers).json()
    assert preview["empty"] is False
    assert preview["subject"] == f"[Radar de Vendas] Resumo da semana de {last_week.label}"
    assert "1 conversa analisada, nota média 80." in preview["body"]

    sent = client.post(
        f"/api/v1/integrations/channels/{channel['id']}/digest", headers=admin.headers
    ).json()
    assert sent == {"ok": True, "detail": "Resumo da semana enviado."}
    (message,) = smtp
    assert message["Subject"] == preview["subject"]


def test_aviso_de_alerta_nao_vai_para_canal_so_de_resumo():
    channel = NotificationChannel(kind="email", target="x@y.test", min_severity="nenhum")
    alert = Alert(type="promessa_indevida", severity="critico")
    assert notifications.matches(channel, alert) is False


def test_visao_geral_diz_se_a_analise_roda_sem_llm(
    client: TestClient, make_account: AccountFactory
):
    admin = make_account(Role.ADMIN)
    body = client.get("/api/v1/overview", headers=admin.headers).json()
    assert body["llm"] == {
        "mode": body["llm"]["mode"],
        "tenant_mode": "herdar",
        "available": False,
        "providers": [],
    }
