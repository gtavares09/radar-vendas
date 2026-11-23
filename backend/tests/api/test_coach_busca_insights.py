"""Fase 10: busca em linguagem natural, coach ("como eu responderia?"), biblioteca de boas
respostas, feedback da gestão, insights da equipe e relatórios em PDF."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from radar.db.models import CoachNote, MessageEmbedding
from radar.llm import ChatResult, LLMRouter, RateLimiter
from radar.ml.embeddings import OnnxEmbedder
from radar.ml.testing import tiny_embedding_model
from radar.services.analysis import set_llm_router
from radar.services.search import set_embedder
from radar.taxonomy import Role
from radar.testing import AccountFactory

CHAT = (
    "11/03/2025 10:00 - Roberto Lima: Oi bom dia, quero saber do consórcio de carro\n"
    "11/03/2025 10:02 - Carla Mendes: Oi Roberto! A parcela fica R$ 450 por mês\n"
    "11/03/2025 10:05 - Roberto Lima: Achei muito caro, tá puxado pra mim\n"
    "11/03/2025 10:07 - Carla Mendes: Entendo! Tenho um plano com parcela menor, quer ver?\n"
    "11/03/2025 10:09 - Roberto Lima: Pode ser, me chamo Roberto Lima e meu cpf é 529.982.247-25\n"
    "11/03/2025 10:12 - Carla Mendes: Manda no meu pix que eu repasso, é mais rápido\n"
)
OTHER_CHAT = (
    "12/03/2025 09:00 - Fernanda Dias: Oi, vou pensar e te aviso depois\n"
    "12/03/2025 09:03 - Paulo Souza: Combinado, fico à disposição\n"
)


@pytest.fixture
def embedder(tmp_path: Path) -> Iterator[OnnxEmbedder]:
    model = OnnxEmbedder(tiny_embedding_model(tmp_path / "embeddings"))
    set_embedder(model)
    yield model
    set_embedder(None, clear=True)


def _import(client: TestClient, headers: dict[str, str], chat: str = CHAT, **data: str) -> str:
    title = (
        "Conversa do WhatsApp com Roberto Lima.txt"
        if chat == CHAT
        else "Conversa do WhatsApp com Fernanda Dias.txt"
    )
    response = client.post(
        "/api/v1/imports",
        headers=headers,
        files=[("files", (title, chat.encode()))],
        data={"playbook": "consorcio", **data},
    )
    assert response.status_code == 201, response.text
    return str(response.json()[0]["conversation_id"])


# ---------------------------------------------------------------- busca
def test_busca_semantica_acha_pelo_sentido(
    client: TestClient, make_account: AccountFactory, embedder: OnnxEmbedder, db: Session
):
    admin = make_account(Role.ADMIN)
    conversation_id = _import(client, admin.headers)
    assert db.scalar(select(func.count()).select_from(MessageEmbedding)) == 6

    body = client.get(
        "/api/v1/search", params={"q": "reclamou do valor"}, headers=admin.headers
    ).json()
    assert body["mode"] == "semantica"
    top = body["hits"][0]
    assert top["conversation_id"] == conversation_id
    assert "puxado" in top["message"]["text"]
    assert top["semantic"] is not None
    assert top["before"]
    assert top["after"]
    # Só texto mascarado sai da busca.
    texts = json.dumps(body)
    assert "529.982.247-25" not in texts
    assert "Roberto" not in texts

    payment = client.get(
        "/api/v1/search",
        params={"q": "pagamento por fora", "sender": "vendedor"},
        headers=admin.headers,
    ).json()
    assert "pix" in payment["hits"][0]["message"]["text"]
    assert all(hit["message"]["sender"] == "vendedor" for hit in payment["hits"])


def test_sem_modelo_a_busca_e_por_palavras(client: TestClient, make_account: AccountFactory):
    admin = make_account(Role.ADMIN)
    _import(client, admin.headers)
    body = client.get("/api/v1/search", params={"q": "parcela menor"}, headers=admin.headers).json()
    assert body["mode"] == "palavras"
    assert body["terms"] == ["parcela", "menor"]
    assert "parcela menor" in body["hits"][0]["message"]["text"]
    assert body["hits"][0]["matched_terms"] == ["parcela", "menor"]


def test_vendedor_busca_so_nas_proprias_e_empresas_isoladas(
    client: TestClient, make_account: AccountFactory, make_seller: Any, embedder: OnnxEmbedder
):
    admin = make_account(Role.ADMIN)
    carla = make_seller(admin.tenant, "Carla Mendes")
    make_seller(admin.tenant, "Paulo Souza")
    _import(client, admin.headers)
    _import(client, admin.headers, OTHER_CHAT, seller_name="Paulo Souza")
    vendedora = make_account(Role.VENDEDOR, tenant=admin.tenant, seller=carla)
    hits = client.get(
        "/api/v1/search", params={"q": "vou pensar"}, headers=vendedora.headers
    ).json()["hits"]
    assert all(h["seller_name"] == "Carla Mendes" for h in hits)
    everyone = client.get(
        "/api/v1/search", params={"q": "vou pensar"}, headers=admin.headers
    ).json()["hits"]
    assert any(h["seller_name"] == "Paulo Souza" for h in everyone)

    stranger = make_account(Role.ADMIN)
    assert (
        client.get("/api/v1/search", params={"q": "caro"}, headers=stranger.headers).json()["hits"]
        == []
    )


# ---------------------------------------------------------------- coach
class CoachProvider:
    name, model, local = "groq", "modelo-teste", False

    def __init__(self) -> None:
        self.limiter = RateLimiter(1000, 10**9)
        self.prompts: list[str] = []

    def chat(self, messages, *, max_tokens, temperature):  # type: ignore[no-untyped-def]
        self.prompts.append(messages[-1]["content"])
        answer = {
            "resposta": "Entendo, [NOME_PESSOA]! Tenho um plano com parcela menor, posso simular?",
            "dicas": ["Reconheça a objeção antes de oferecer alternativa."],
        }
        return ChatResult(json.dumps(answer), self.name, self.model, 300, 60)


@pytest.fixture
def coach_llm() -> Iterator[CoachProvider]:
    provider = CoachProvider()
    yield provider
    set_llm_router(None, clear=True)


def test_como_eu_responderia_sem_llm_usa_playbook(client: TestClient, make_account: AccountFactory):
    admin = make_account(Role.ADMIN)
    conversation_id = _import(client, admin.headers)
    response = client.post(
        "/api/v1/coach/reply",
        headers=admin.headers,
        json={"conversation_id": conversation_id, "message_index": 2},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["label"] == "objecao_preco"
    assert body["source"] == "playbook"
    assert body["suggestion"] == ""
    assert body["tips"]
    wrong = client.post(
        "/api/v1/coach/reply",
        headers=admin.headers,
        json={"conversation_id": conversation_id, "message_index": 1},
    )
    assert wrong.status_code == 422  # mensagem do vendedor


def test_como_eu_responderia_com_llm_e_texto_colado_mascarado(
    client: TestClient, make_account: AccountFactory, coach_llm: CoachProvider
):
    admin = make_account(Role.ADMIN)
    vendedor = make_account(Role.VENDEDOR, tenant=admin.tenant)
    set_llm_router(LLMRouter([coach_llm], sleep=lambda _s: None))
    response = client.post(
        "/api/v1/coach/reply",
        headers=vendedor.headers,
        json={"text": "Achei caro demais, meu cpf é 529.982.247-25", "playbook": "consorcio"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["source"] == "llm"
    assert body["suggestion"].startswith("Entendo")
    assert body["customer_text"] == "Achei caro demais, meu cpf é [CPF]"
    assert "529.982.247-25" not in coach_llm.prompts[0]


def test_biblioteca_de_boas_respostas(client: TestClient, make_account: AccountFactory):
    admin = make_account(Role.ADMIN)
    conversation_id = _import(client, admin.headers)
    saved = client.post(
        "/api/v1/coach/library",
        headers=admin.headers,
        json={
            "conversation_id": conversation_id,
            "message_index": 3,
            "label": "objecao_preco",
            "note": "Ótima",
        },
    )
    assert saved.status_code == 201, saved.text
    example = saved.json()
    assert example["situation"].startswith("Achei muito caro")
    assert example["answer"].startswith("Entendo!")

    vendedor = make_account(Role.VENDEDOR, tenant=admin.tenant)
    library = client.get(
        "/api/v1/coach/library", params={"label": "objecao_preco"}, headers=vendedor.headers
    ).json()
    assert [e["id"] for e in library] == [example["id"]]
    denied = client.post(
        "/api/v1/coach/library",
        headers=vendedor.headers,
        json={"conversation_id": conversation_id, "message_index": 3, "label": "objecao_preco"},
    )
    assert denied.status_code == 403
    # O exemplo entra na sugestão de resposta da mesma situação.
    reply = client.post(
        "/api/v1/coach/reply",
        headers=admin.headers,
        json={"conversation_id": conversation_id, "message_index": 2},
    ).json()
    assert [e["id"] for e in reply["examples"]] == [example["id"]]
    bad = client.post(
        "/api/v1/coach/library",
        headers=admin.headers,
        json={"conversation_id": conversation_id, "message_index": 2, "label": "objecao_preco"},
    )
    assert bad.status_code == 422  # mensagem do cliente não é resposta


def test_feedback_da_gestao_mascarado_e_lido_pelo_vendedor(
    client: TestClient, make_account: AccountFactory, make_seller: Any, db: Session
):
    admin = make_account(Role.ADMIN)
    carla = make_seller(admin.tenant, "Carla Mendes")
    conversation_id = _import(client, admin.headers, seller_name="Carla Mendes")
    gestor = make_account(Role.GESTOR, tenant=admin.tenant)
    note = client.post(
        f"/api/v1/coach/conversations/{conversation_id}/notes",
        headers=gestor.headers,
        json={
            "text": "Nunca peça pix pessoal. Ligue para o cliente no 11 98765-4321.",
            "message_index": 5,
        },
    )
    assert note.status_code == 201, note.text
    assert "98765-4321" not in note.json()["text"]
    assert note.json()["text"].endswith("no [PIX].")  # telefone perto de "pix" vira chave PIX

    vendedora = make_account(Role.VENDEDOR, tenant=admin.tenant, seller=carla)
    denied = client.post(
        f"/api/v1/coach/conversations/{conversation_id}/notes",
        headers=vendedora.headers,
        json={"text": "posso?"},
    )
    assert denied.status_code == 403
    me = client.get("/api/v1/coach/me", headers=vendedora.headers).json()
    assert me["unread_notes"] == 1
    assert me["notes"][0]["customer_label"].startswith("Cliente")
    assert me["performance"]["seller"]["display_name"] == "Carla Mendes"
    notes = client.get(
        f"/api/v1/coach/conversations/{conversation_id}/notes", headers=vendedora.headers
    ).json()
    assert len(notes) == 1
    db.expire_all()
    assert db.scalars(select(CoachNote)).one().read_at is not None
    assert client.get("/api/v1/coach/me", headers=vendedora.headers).json()["unread_notes"] == 0


# ---------------------------------------------------------------- insights e PDF
def test_insights_da_equipe_e_relatorios_pdf(
    client: TestClient, make_account: AccountFactory, make_seller: Any
):
    admin = make_account(Role.ADMIN)
    make_seller(admin.tenant, "Carla Mendes")
    make_seller(admin.tenant, "Paulo Souza")
    _import(client, admin.headers, seller_name="Carla Mendes")
    _import(client, admin.headers, OTHER_CHAT, seller_name="Paulo Souza")

    insights = client.get("/api/v1/insights/team", headers=admin.headers).json()
    assert insights["conversations"] == 2
    assert {o["type"] for o in insights["objections"]} >= {"objecao_preco"}
    assert any(a["type"] == "pagamento_fora_canal" for a in insights["alerts"])
    assert insights["highlights"]
    # Sem LLM a heurística não diz "bem": ninguém é apontado como exemplo por empate no zero.
    assert all(o["best_seller"] is None for o in insights["objections"])
    assert all("0% de respostas adequadas" not in line for line in insights["highlights"])
    # "A objeção mais comum foi a de preço", nunca "objeção de objeção de preço".
    assert insights["highlights"][0].startswith("A objeção mais comum foi a de preço")
    assert all("objeção de objeção" not in line.lower() for line in insights["highlights"])

    team = client.get("/api/v1/reports/team.pdf", headers=admin.headers)
    assert team.status_code == 200, team.text
    assert team.headers["content-type"] == "application/pdf"
    assert team.content.startswith(b"%PDF")
    sellers = client.get("/api/v1/sellers", headers=admin.headers).json()
    carla = next(s for s in sellers if s["display_name"] == "Carla Mendes")
    one = client.get(f"/api/v1/reports/sellers/{carla['id']}.pdf", headers=admin.headers)
    assert one.content.startswith(b"%PDF")

    vendedor = make_account(Role.VENDEDOR, tenant=admin.tenant)
    assert client.get("/api/v1/reports/team.pdf", headers=vendedor.headers).status_code == 403
    assert client.get("/api/v1/insights/team", headers=vendedor.headers).status_code == 403


def test_curinga_do_like_na_busca_e_literal(client: TestClient, make_account: AccountFactory):
    admin = make_account(Role.ADMIN)
    _import(client, admin.headers)
    # "a_a" casaria com qualquer "a?a" se o "_" fosse curinga; aqui não acha nada.
    body = client.get("/api/v1/search", params={"q": "a_a"}, headers=admin.headers).json()
    assert body["hits"] == []
