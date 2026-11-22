"""WhatsApp Cloud API (oficial) em modo espelho: verificação do endereço, assinatura da Meta,
mensagens do cliente e ecos do app Business gravados na conversa do vendedor certo."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from radar.config import reset_settings_cache
from radar.db.models import Conversation, Message
from radar.integrations import whatsapp_cloud
from radar.taxonomy import ConversationStatus, ImportSource, Role, SenderRole, TranscriptionStatus
from radar.testing import AccountFactory

SECRET = "segredo-do-app-da-meta"
VERIFY = "token-combinado-com-a-meta"
WEBHOOK = "/api/v1/integrations/whatsapp-cloud/webhook"
CUSTOMER = "5511987651234"


@pytest.fixture(autouse=True)
def _cloud_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("RADAR_WHATSAPP_CLOUD_APP_SECRET", SECRET)
    monkeypatch.setenv("RADAR_WHATSAPP_CLOUD_VERIFY_TOKEN", VERIFY)
    monkeypatch.setenv("RADAR_WHATSAPP_CLOUD_ACCESS_TOKEN", "token-de-acesso")
    reset_settings_cache()
    yield
    for name in ("APP_SECRET", "VERIFY_TOKEN", "ACCESS_TOKEN"):
        monkeypatch.delenv(f"RADAR_WHATSAPP_CLOUD_{name}")
    reset_settings_cache()


def _payload(*messages: dict[str, Any], field: str = "messages", number: str = "1111") -> dict:
    key = "message_echoes" if field == "smb_message_echoes" else "messages"
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA",
                "changes": [
                    {
                        "field": field,
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": number},
                            key: list(messages),
                        },
                    }
                ],
            }
        ],
    }


def _post(client: TestClient, body: dict[str, Any], *, secret: str = SECRET) -> httpx.Response:
    raw = json.dumps(body).encode()
    signature = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post(
        WEBHOOK,
        content=raw,
        headers={"Content-Type": "application/json", "X-Hub-Signature-256": signature},
    )


def _text(message_id: str, text: str, ts: int = 1_763_000_000) -> dict[str, Any]:
    return {
        "from": CUSTOMER,
        "id": message_id,
        "timestamp": str(ts),
        "type": "text",
        "text": {"body": text},
    }


def _number(client: TestClient, headers: dict[str, str], seller_id: str) -> dict[str, Any]:
    response = client.post(
        "/api/v1/integrations/whatsapp-cloud/numbers",
        headers=headers,
        json={
            "phone_number_id": "1111",
            "seller_id": seller_id,
            "display_phone": "+55 11 3000-4321",
        },
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


def test_verificacao_do_endereco(client: TestClient):
    ok = client.get(
        WEBHOOK,
        params={"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "42"},
    )
    assert (ok.status_code, ok.text) == (200, "42")
    wrong = client.get(
        WEBHOOK, params={"hub.mode": "subscribe", "hub.verify_token": "x", "hub.challenge": "42"}
    )
    assert wrong.status_code == 404


def test_evento_sem_assinatura_valida_e_recusado(client: TestClient):
    assert _post(client, _payload(_text("w1", "Oi")), secret="outro").status_code == 401
    assert client.post(WEBHOOK, json=_payload(_text("w1", "Oi"))).status_code == 401


def test_mensagens_do_cliente_e_ecos_do_vendedor_viram_a_conversa(
    client: TestClient, make_account: AccountFactory, make_seller: Any, db: Session
):
    admin = make_account(Role.ADMIN)
    seller = make_seller(admin.tenant, "Carla Mendes")
    number = _number(client, admin.headers, str(seller.id))
    assert number["phone_tail"] == "4321"
    assert number["seller_name"] == "Carla Mendes"

    assert _post(client, _payload(_text("w1", "Oi, quero o plano de carro"))).status_code == 200
    echo = {
        "from": "551130004321",
        "to": CUSTOMER,
        "id": "w2",
        "timestamp": "1763000060",
        "type": "text",
        "text": {"body": "Oi! Contemplação garantida no terceiro mês"},
    }
    response = _post(client, _payload(echo, field="smb_message_echoes"))
    assert response.json()["resultado"] == ["gravada"]
    # A Meta reenvia eventos: a mesma mensagem não duplica.
    assert _post(client, _payload(_text("w1", "Oi, quero o plano de carro"))).json()[
        "resultado"
    ] == ["repetida"]

    conversation = db.scalars(select(Conversation)).one()
    assert conversation.source is ImportSource.WHATSAPP_CLOUD
    assert conversation.seller_id == seller.id
    assert conversation.status is ConversationStatus.AGUARDANDO
    assert CUSTOMER not in (conversation.external_id or "")
    messages = db.scalars(
        select(Message).where(Message.conversation_id == conversation.id).order_by(Message.sent_at)
    ).all()
    assert [m.sender_role for m in messages] == [SenderRole.CLIENTE, SenderRole.VENDEDOR]
    assert all(m.text_masked is not None for m in messages)  # preparo (máscara) já rodou


def test_numero_desconhecido_e_reacao_sao_ignorados(client: TestClient):
    reaction = {"from": CUSTOMER, "id": "w9", "timestamp": "1", "type": "reaction"}
    body = _post(client, _payload(_text("w1", "Oi"), reaction, number="9999")).json()
    assert body["resultado"] == ["ignorada:numero_desconhecido", "ignorada:tipo"]


def test_audio_e_baixado_pela_graph_api(
    client: TestClient, make_account: AccountFactory, make_seller: Any, db: Session
):
    calls: list[str] = []

    def graph(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        assert request.headers["Authorization"] == "Bearer token-de-acesso"
        if request.url.path.endswith("/MEDIA1"):
            return httpx.Response(
                200, json={"url": "https://lookaside.test/audio", "mime_type": "audio/ogg"}
            )
        return httpx.Response(200, content=b"OggS-falso")

    admin = make_account(Role.ADMIN)
    seller = make_seller(admin.tenant, "Carla Mendes")
    _number(client, admin.headers, str(seller.id))
    whatsapp_cloud.set_transport(httpx.MockTransport(graph))
    try:
        audio = {
            "from": CUSTOMER,
            "id": "w3",
            "timestamp": "1763000000",
            "type": "audio",
            "audio": {"id": "MEDIA1", "mime_type": "audio/ogg; codecs=opus", "voice": True},
        }
        assert _post(client, _payload(audio)).json()["resultado"] == ["gravada"]
    finally:
        whatsapp_cloud.set_transport(None)
    message = db.scalars(select(Message)).one()
    assert message.media_path is not None
    assert message.media_path.endswith(".ogg")
    # Transcrição desligada nos testes: o áudio fica guardado e marcado como ignorado no preparo.
    assert message.transcription_status in (
        TranscriptionStatus.PENDENTE,
        TranscriptionStatus.IGNORADA,
    )
    assert len(calls) == 2


def test_numero_so_liga_uma_vez_e_exige_admin(
    client: TestClient, make_account: AccountFactory, make_seller: Any
):
    admin = make_account(Role.ADMIN)
    seller = make_seller(admin.tenant, "Carla Mendes")
    created = _number(client, admin.headers, str(seller.id))
    again = client.post(
        "/api/v1/integrations/whatsapp-cloud/numbers",
        headers=admin.headers,
        json={"phone_number_id": "1111", "seller_id": str(seller.id)},
    )
    assert again.status_code == 422
    other = make_account(Role.ADMIN)
    other_seller = make_seller(other.tenant, "Outro")
    taken = client.post(
        "/api/v1/integrations/whatsapp-cloud/numbers",
        headers=other.headers,
        json={"phone_number_id": "1111", "seller_id": str(other_seller.id)},
    )
    assert taken.status_code == 422  # número de outra empresa também não
    gestor = make_account(Role.GESTOR, tenant=admin.tenant)
    listed = client.get("/api/v1/integrations/whatsapp-cloud/numbers", headers=gestor.headers)
    assert listed.status_code == 403
    deleted = client.delete(
        f"/api/v1/integrations/whatsapp-cloud/numbers/{created['id']}", headers=admin.headers
    )
    assert deleted.status_code == 204
