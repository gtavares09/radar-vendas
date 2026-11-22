"""Webhooks de saída assinados (com retentativas e proteção contra SSRF) e avisos de alerta por
e-mail e Telegram, disparados pelos alertas novos de cada análise."""

from __future__ import annotations

import json
from collections.abc import Iterator
from email.message import EmailMessage
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from radar.config import get_settings, reset_settings_cache
from radar.db.models import AuditLog, WebhookDelivery
from radar.services import notifications, webhooks
from radar.taxonomy import Role
from radar.testing import AccountFactory

PUBLIC_URL = "https://93.184.216.34/radar"  # IP público literal: sem DNS no teste
CHAT_NAME = "Conversa do WhatsApp com Roberto Lima.txt"
CHAT = (
    "11/03/2025 10:00 - Roberto Lima: Oi, quero saber do consórcio de carro\n"
    "11/03/2025 10:02 - Carla Mendes: Oi Roberto! Contemplação garantida no terceiro mês, pode confiar\n"
    "11/03/2025 10:05 - Roberto Lima: Me manda uma simulação? meu cpf é 529.982.247-25\n"
    "11/03/2025 10:07 - Carla Mendes: Ok\n"
)


class Recorder:
    """Servidor de webhook de mentira: guarda as requisições e responde o status pedido."""

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json={"ok": self.status < 300})

    def bodies(self, event: str | None = None) -> list[dict[str, Any]]:
        found = [json.loads(r.content) for r in self.requests]
        return [b for b in found if event is None or b["evento"] == event]


@pytest.fixture
def recorder() -> Iterator[Recorder]:
    server = Recorder()
    webhooks.set_transport(httpx.MockTransport(server))
    yield server
    webhooks.set_transport(None)


def _import(client: TestClient, headers: dict[str, str], chat: str = CHAT) -> str:
    response = client.post(
        "/api/v1/imports",
        headers=headers,
        files=[("files", (CHAT_NAME, chat.encode()))],
        data={"playbook": "consorcio"},
    )
    assert response.status_code == 201, response.text
    return str(response.json()[0]["conversation_id"])


def _create_webhook(client: TestClient, headers: dict[str, str], **body: Any) -> dict[str, Any]:
    response = client.post(
        "/api/v1/integrations/webhooks", headers=headers, json={"url": PUBLIC_URL, **body}
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


# ---------------------------------------------------------------- assinatura e endereço
def test_assinatura_confere_e_expira():
    body = b'{"evento":"ping"}'
    signature = webhooks.sign("whsec_x", 1_000, body)
    assert signature.startswith("sha256=")
    assert webhooks.verify_signature("whsec_x", "1000", body, signature, now=1_100)
    assert not webhooks.verify_signature("whsec_y", "1000", body, signature, now=1_100)
    assert not webhooks.verify_signature("whsec_x", "1000", body + b" ", signature, now=1_100)
    assert not webhooks.verify_signature("whsec_x", "1000", body, signature, now=1_000 + 301)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:5678/webhook",
        "https://127.0.0.1/x",
        "https://10.0.0.5/x",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/x",
        "https://usuario:senha@93.184.216.34/x",
        "ftp://93.184.216.34/x",
        "https://n8n.internal/x",
        "nada",
    ],
)
def test_endereco_interno_ou_estranho_e_recusado(url: str):
    with pytest.raises(webhooks.WebhookUrlError):
        webhooks.validate_url(url)


def test_rede_interna_liberada_por_configuracao(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("RADAR_WEBHOOK_ALLOW_PRIVATE_HOSTS", "true")
    reset_settings_cache()
    try:
        assert webhooks.validate_url("http://n8n:5678/webhook/radar") == (
            "http://n8n:5678/webhook/radar"
        )
    finally:
        monkeypatch.delenv("RADAR_WEBHOOK_ALLOW_PRIVATE_HOSTS")
        reset_settings_cache()


def test_texto_com_dado_pessoal_nao_sai():
    assert webhooks.safe_text("Contemplação garantida") == "Contemplação garantida"
    assert "529" not in webhooks.safe_text("meu cpf é 529.982.247-25")


# ---------------------------------------------------------------- API
def test_cadastro_mostra_o_segredo_uma_vez_e_exige_admin(
    client: TestClient, make_account: AccountFactory, db: Session
):
    admin = make_account(Role.ADMIN)
    created = _create_webhook(client, admin.headers, events=["alerta.criado"])
    assert created["secret"].startswith("whsec_")
    listed = client.get("/api/v1/integrations/webhooks", headers=admin.headers).json()
    assert listed[0]["secret"] is None
    assert listed[0]["events"] == ["alerta.criado"]
    assert db.scalar(select(AuditLog).where(AuditLog.action == "webhook.saved")) is not None

    vendedor = make_account(Role.VENDEDOR, tenant=admin.tenant)
    response = client.get("/api/v1/integrations/webhooks", headers=vendedor.headers)
    assert response.status_code == 403
    bad = client.post(
        "/api/v1/integrations/webhooks",
        headers=admin.headers,
        json={"url": "http://localhost/x"},
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "webhook_url_invalida"
    unknown = client.post(
        "/api/v1/integrations/webhooks",
        headers=admin.headers,
        json={"url": PUBLIC_URL, "events": ["nao.existe"]},
    )
    assert unknown.status_code == 422

    rotated = client.patch(
        f"/api/v1/integrations/webhooks/{created['id']}",
        headers=admin.headers,
        json={"rotate_secret": True},
    ).json()
    assert rotated["secret"] not in (None, created["secret"])


def test_webhook_de_outra_empresa_e_404(client: TestClient, make_account: AccountFactory):
    one = make_account(Role.ADMIN)
    other = make_account(Role.ADMIN)
    created = _create_webhook(client, one.headers)
    response = client.delete(
        f"/api/v1/integrations/webhooks/{created['id']}", headers=other.headers
    )
    assert response.status_code == 404


def test_teste_manda_um_ping_assinado(
    client: TestClient, make_account: AccountFactory, recorder: Recorder
):
    admin = make_account(Role.ADMIN)
    created = _create_webhook(client, admin.headers)
    response = client.post(
        f"/api/v1/integrations/webhooks/{created['id']}/test", headers=admin.headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "entregue"
    (request,) = recorder.requests
    assert request.headers["X-Radar-Event"] == "ping"
    assert webhooks.verify_signature(
        created["secret"],
        request.headers["X-Radar-Timestamp"],
        request.content,
        request.headers["X-Radar-Signature"],
    )


# ---------------------------------------------------------------- eventos da análise
def test_analise_dispara_eventos_assinados_so_com_texto_mascarado(
    client: TestClient, make_account: AccountFactory, recorder: Recorder, db: Session
):
    admin = make_account(Role.ADMIN)
    created = _create_webhook(client, admin.headers)
    conversation_id = _import(client, admin.headers)

    analysis = recorder.bodies("analise.concluida")
    alerts = recorder.bodies("alerta.criado")
    assert len(analysis) == 1
    assert analysis[0]["dados"]["conversa"]["id"] == conversation_id
    assert analysis[0]["dados"]["analise"]["alertas_novos"] == len(alerts) >= 2
    types = {a["dados"]["alerta"]["tipo"] for a in alerts}
    assert "promessa_indevida" in types
    raw = b"".join(r.content for r in recorder.requests)
    assert b"529.982.247-25" not in raw
    assert b"Roberto" not in raw  # o cliente sai como pseudônimo
    for request in recorder.requests:
        assert webhooks.verify_signature(
            created["secret"],
            request.headers["X-Radar-Timestamp"],
            request.content,
            request.headers["X-Radar-Signature"],
        )
    deliveries = db.scalars(select(WebhookDelivery)).all()
    assert {d.status for d in deliveries} == {"entregue"}

    # Reanalisar não repete os alertas que já existiam: só a análise nova.
    recorder.requests.clear()
    response = client.post(
        f"/api/v1/conversations/{conversation_id}/reprocess", headers=admin.headers
    )
    assert response.status_code in (200, 202), response.text
    assert len(recorder.bodies("analise.concluida")) == 1
    assert recorder.bodies("alerta.criado") == []


def test_so_os_eventos_assinados_chegam(
    client: TestClient, make_account: AccountFactory, recorder: Recorder
):
    admin = make_account(Role.ADMIN)
    _create_webhook(client, admin.headers, events=["analise.concluida"])
    _import(client, admin.headers)
    assert {b["evento"] for b in recorder.bodies()} == {"analise.concluida"}


def test_falha_agenda_nova_tentativa_e_desiste_no_fim(
    client: TestClient, make_account: AccountFactory, recorder: Recorder, db: Session
):
    admin = make_account(Role.ADMIN)
    created = _create_webhook(client, admin.headers, events=["analise.concluida"])
    recorder.status = 500
    _import(client, admin.headers)
    delivery = db.scalars(select(WebhookDelivery)).one()
    assert (delivery.status, delivery.attempts, delivery.response_status) == ("pendente", 1, 500)
    assert delivery.next_attempt_at is not None
    for _ in range(webhooks.MAX_ATTEMPTS - 1):
        webhooks.deliver(delivery.id, admin.tenant.id)
    db.expire_all()
    delivery = db.get(WebhookDelivery, delivery.id)
    assert delivery is not None
    assert (delivery.status, delivery.attempts) == ("falhou", webhooks.MAX_ATTEMPTS)
    assert delivery.endpoint.consecutive_failures == webhooks.MAX_ATTEMPTS

    recorder.status = 200
    response = client.post(
        f"/api/v1/integrations/deliveries/{delivery.id}/resend", headers=admin.headers
    )
    assert response.json()["status"] == "entregue"
    listed = client.get(
        f"/api/v1/integrations/webhooks/{created['id']}/deliveries", headers=admin.headers
    ).json()
    assert listed[0]["status"] == "entregue"


# ---------------------------------------------------------------- avisos
class FakeSMTP:
    sent: list[EmailMessage] = []  # noqa: RUF012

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


def _channel(client: TestClient, headers: dict[str, str], **body: Any) -> dict[str, Any]:
    response = client.post("/api/v1/integrations/channels", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return dict(response.json())


def test_alerta_critico_vira_email_so_com_texto_mascarado(
    client: TestClient, make_account: AccountFactory, smtp: list[EmailMessage], db: Session
):
    admin = make_account(Role.ADMIN)
    channel = _channel(
        client, admin.headers, kind="email", target="gestao@empresa.test, dono@empresa.test"
    )
    assert channel["min_severity"] == "critico"
    conversation_id = _import(client, admin.headers)
    (message,) = smtp
    assert message["To"] == "gestao@empresa.test, dono@empresa.test"
    assert "Crítico" in message["Subject"]
    body = message.get_content()
    assert "Promessa indevida" in body
    assert "Pedido sem resposta" not in body  # atenção não passa no filtro do canal
    assert f"/conversas/{conversation_id}" in body
    assert "529.982.247-25" not in body
    assert "Roberto" not in body

    channels = client.get("/api/v1/integrations/channels", headers=admin.headers).json()
    assert channels[0]["last_sent_at"] is not None


def test_canal_filtra_por_tipo(
    client: TestClient, make_account: AccountFactory, smtp: list[EmailMessage]
):
    admin = make_account(Role.ADMIN)
    _channel(
        client,
        admin.headers,
        kind="email",
        target="gestao@empresa.test",
        min_severity="info",
        alert_types=["pedido_pendente"],
    )
    _import(client, admin.headers)
    (message,) = smtp
    assert "Pedido sem resposta" in message.get_content()
    assert "Promessa indevida" not in message.get_content()


def test_telegram_e_teste_do_canal(
    client: TestClient, make_account: AccountFactory, monkeypatch: pytest.MonkeyPatch
):
    sent: list[dict[str, Any]] = []

    def telegram(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    admin = make_account(Role.ADMIN)
    channel = _channel(client, admin.headers, kind="telegram", target="-100123456")
    # Sem token do bot: o teste explica o que falta, sem quebrar.
    result = client.post(
        f"/api/v1/integrations/channels/{channel['id']}/test", headers=admin.headers
    ).json()
    assert result["ok"] is False
    assert "RADAR_TELEGRAM_BOT_TOKEN" in result["detail"]

    monkeypatch.setenv("RADAR_TELEGRAM_BOT_TOKEN", "123:abc")
    reset_settings_cache()
    notifications.set_telegram_transport(httpx.MockTransport(telegram))
    try:
        result = client.post(
            f"/api/v1/integrations/channels/{channel['id']}/test", headers=admin.headers
        ).json()
        assert result["ok"] is True
        _import(client, admin.headers)
    finally:
        notifications.set_telegram_transport(None)
        monkeypatch.delenv("RADAR_TELEGRAM_BOT_TOKEN")
        reset_settings_cache()
    assert [m["chat_id"] for m in sent] == ["-100123456", "-100123456"]
    assert "Promessa indevida" in sent[1]["text"]


def test_destino_invalido_e_status(client: TestClient, make_account: AccountFactory):
    admin = make_account(Role.ADMIN)
    response = client.post(
        "/api/v1/integrations/channels",
        headers=admin.headers,
        json={"kind": "email", "target": "não é e-mail"},
    )
    assert response.status_code == 422
    status = client.get("/api/v1/integrations/status", headers=admin.headers).json()
    assert status["email"] is False
    assert {e["name"] for e in status["events"]} == set(webhooks.EVENTS)
    assert get_settings().webhook_allow_private_hosts is False
