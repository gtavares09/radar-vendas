"""Resultado da venda: marcar ganha ou perdida, a sugestão do Radar, a chance de fechar e os
números de vendas nos insights."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from radar.db.models import AuditLog, Conversation, Seller
from radar.services import webhooks
from radar.taxonomy import Role
from radar.testing import AccountFactory

PUBLIC_URL = "https://93.184.216.34/radar"


def _send(
    client: TestClient,
    headers: dict[str, str],
    lines: list[tuple[str, str]],
    *,
    seller: Seller | None = None,
    day: str = "2025-03-11",
    external_id: str | None = None,
) -> str:
    """Manda uma conversa pela API (uma mensagem a cada 2 minutos a partir das 10h)."""
    body: dict[str, Any] = {
        "external_id": external_id or f"teste-{uuid.uuid4().hex[:8]}",
        "customer_name": f"Cliente {uuid.uuid4().hex[:4]}",
        "playbook": "consorcio",
        "messages": [
            {"sent_at": f"{day}T10:{2 * i:02d}:00", "sender": sender, "text": text}
            for i, (sender, text) in enumerate(lines)
        ],
    }
    if seller is not None:
        body["seller_id"] = str(seller.id)
    response = client.post("/api/v1/conversations", headers=headers, json=body)
    assert response.status_code == 201, response.text
    return str(response.json()["conversation"]["id"])


PAID = [
    ("cliente", "Oi, quero entrar no consórcio de 80 mil"),
    ("vendedor", "Ótimo! A parcela fica R$ 980, te mandei o contrato"),
    ("cliente", "Pronto, paguei a adesão, segue o comprovante"),
    ("vendedor", "Recebido, obrigada!"),
]
GAVE_UP = [
    ("cliente", "Quanto fica a parcela do de 50 mil?"),
    ("vendedor", "Fica R$ 640 por mês"),
    ("cliente", "Achei caro, deixa eu ver"),
    ("cliente", "Desisti, vou deixar pra outra hora"),
]
OPEN = [
    ("cliente", "Me manda uma simulação do de 100 mil?"),
    ("vendedor", "Segue a simulação: R$ 1.150 por mês"),
    ("cliente", "Gostei, quero fechar"),
]


def _analysis(client: TestClient, headers: dict[str, str], conversation_id: str) -> Any:
    response = client.get(f"/api/v1/conversations/{conversation_id}/analysis", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def _conversation(client: TestClient, headers: dict[str, str], conversation_id: str) -> Any:
    response = client.get(f"/api/v1/conversations/{conversation_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------- marcar o resultado
def test_gestor_marca_venda_ganha_e_reabre(
    client: TestClient, make_account: AccountFactory, db: Session
):
    gestor = make_account(Role.GESTOR)
    conversation_id = _send(client, gestor.headers, OPEN)

    response = client.put(
        f"/api/v1/conversations/{conversation_id}/outcome",
        headers=gestor.headers,
        json={"result": "ganha", "value": 1150.5, "closed_at": "2025-03-11T15:00:00"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcome"] == "ganha"
    assert body["outcome_value"] == 1150.5
    assert body["outcome_source"] == "painel"
    assert body["outcome_by_label"] == gestor.user.name
    # 15h em São Paulo é 18h em UTC.
    assert body["outcome_at"].startswith("2025-03-11T18:00:00")
    assert body["chance"] is not None  # a análise continua calculando; o painel esconde
    assert _analysis(client, gestor.headers, conversation_id)["chance"] is None

    audit = db.scalar(select(AuditLog).where(AuditLog.action == "conversation.outcome_set"))
    assert audit is not None
    assert audit.details["resultado"] == "ganha"

    reopened = client.delete(
        f"/api/v1/conversations/{conversation_id}/outcome", headers=gestor.headers
    )
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["outcome"] is None
    assert reopened.json()["outcome_value"] is None
    assert _analysis(client, gestor.headers, conversation_id)["chance"]["level"]


def test_motivo_so_em_venda_perdida_e_data_no_futuro_recusada(
    client: TestClient, make_account: AccountFactory
):
    admin = make_account(Role.ADMIN)
    conversation_id = _send(client, admin.headers, OPEN)
    url = f"/api/v1/conversations/{conversation_id}/outcome"
    wrong = client.put(url, headers=admin.headers, json={"result": "ganha", "reason": "preco"})
    assert wrong.status_code == 400
    future = client.put(
        url, headers=admin.headers, json={"result": "perdida", "closed_at": "2999-01-01T10:00:00"}
    )
    assert future.status_code == 400
    negative = client.put(url, headers=admin.headers, json={"result": "ganha", "value": -1})
    assert negative.status_code == 422
    lost = client.put(
        url,
        headers=admin.headers,
        json={"result": "perdida", "reason": "concorrente", "note": "fechou com a Alfa"},
    )
    assert lost.status_code == 200, lost.text
    assert lost.json()["outcome_reason"] == "concorrente"
    assert lost.json()["outcome_note"] == "fechou com a Alfa"


def test_vendedor_marca_so_as_proprias_e_auditor_nao_marca(
    client: TestClient, make_account: AccountFactory, make_seller: Callable[..., Seller]
):
    admin = make_account(Role.ADMIN)
    carla = make_seller(admin.tenant, "Carla Mendes")
    diego = make_seller(admin.tenant, "Diego Rocha")
    vendedora = make_account(Role.VENDEDOR, tenant=admin.tenant, seller=carla)
    auditor = make_account(Role.AUDITOR, tenant=admin.tenant)
    mine = _send(client, admin.headers, OPEN, seller=carla)
    theirs = _send(client, admin.headers, OPEN, seller=diego)
    body = {"result": "ganha"}

    ok = client.put(f"/api/v1/conversations/{mine}/outcome", headers=vendedora.headers, json=body)
    assert ok.status_code == 200, ok.text
    other = client.put(
        f"/api/v1/conversations/{theirs}/outcome", headers=vendedora.headers, json=body
    )
    assert other.status_code == 404
    reader = client.put(f"/api/v1/conversations/{mine}/outcome", headers=auditor.headers, json=body)
    assert reader.status_code == 403
    outsider = make_account(Role.ADMIN)
    assert (
        client.put(
            f"/api/v1/conversations/{mine}/outcome", headers=outsider.headers, json=body
        ).status_code
        == 404
    )


def test_crm_marca_pela_api_e_webhook_avisa(
    client: TestClient, make_account: AccountFactory, db: Session
):
    admin = make_account(Role.ADMIN)
    sent: list[dict[str, Any]] = []

    def server(request: httpx.Request) -> httpx.Response:
        import json

        sent.append(json.loads(request.content))
        return httpx.Response(200)

    webhooks.set_transport(httpx.MockTransport(server))
    try:
        created = client.post(
            "/api/v1/integrations/webhooks",
            headers=admin.headers,
            json={"url": PUBLIC_URL, "events": ["venda.resultado"]},
        )
        assert created.status_code == 201, created.text
        token = client.post(
            "/api/v1/api-tokens",
            headers=admin.headers,
            json={"name": "CRM", "scopes": ["ingest", "read"]},
        )
        assert token.status_code == 201, token.text
        crm = {"Authorization": f"Bearer {token.json()['token']}"}
        conversation_id = _send(client, crm, OPEN, external_id="negocio-42")

        found = client.get(
            "/api/v1/conversations", headers=crm, params={"external_id": "negocio-42"}
        ).json()
        assert [c["id"] for c in found["items"]] == [conversation_id]

        response = client.put(
            f"/api/v1/conversations/{conversation_id}/outcome",
            headers=crm,
            json={"result": "ganha", "value": 80000},
        )
        assert response.status_code == 200, response.text
        assert response.json()["outcome_source"] == "api"
        assert response.json()["outcome_by_label"].startswith("CRM")
    finally:
        webhooks.set_transport(None)
    events = [b for b in sent if b["evento"] == "venda.resultado"]
    assert len(events) == 1
    venda = events[0]["dados"]["venda"]
    assert venda == {
        "resultado": "ganha",
        "quando": venda["quando"],
        "valor": 80000.0,
        "motivo": None,
        "origem": "api",
        "marcado_por": venda["marcado_por"],
    }
    assert events[0]["dados"]["conversa"]["resultado"] == "ganha"


# ---------------------------------------------------------------- sugestão do Radar
def test_radar_sugere_venda_fechada_e_alguem_confirma(
    client: TestClient, make_account: AccountFactory, db: Session
):
    gestor = make_account(Role.GESTOR)
    conversation_id = _send(client, gestor.headers, PAID)

    listed = client.get(
        "/api/v1/conversations", headers=gestor.headers, params={"suggested": True}
    ).json()["items"]
    assert [c["id"] for c in listed] == [conversation_id]
    assert listed[0]["outcome_suggestion"] == "ganha"
    assert listed[0]["outcome"] is None  # sugestão não é resultado

    suggestion = _analysis(client, gestor.headers, conversation_id)["outcome_suggestion"]
    assert suggestion["result"] == "ganha"
    assert suggestion["message_index"] == 2
    assert "paguei" in suggestion["evidence"].lower()
    assert suggestion["source"] == "regra"
    evidence = next(
        m
        for m in _conversation(client, gestor.headers, conversation_id)["messages"]
        if m["id"] == suggestion["message_id"]
    )

    confirmed = client.put(
        f"/api/v1/conversations/{conversation_id}/outcome",
        headers=gestor.headers,
        json={"result": "ganha", "from_suggestion": True},
    )
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["outcome"] == "ganha"
    assert body["outcome_source"] == "sugestao"
    assert body["outcome_suggestion"] is None
    assert body["outcome_at"][:16] == evidence["sent_at"][:16]  # a hora em que o cliente pagou

    # Reanalisar não traz a sugestão de volta: o resultado já é esse.
    client.post(f"/api/v1/conversations/{conversation_id}/reprocess", headers=gestor.headers)
    assert _conversation(client, gestor.headers, conversation_id)["outcome_suggestion"] is None


def test_confirmar_sugestao_que_mudou_e_recusado(client: TestClient, make_account: AccountFactory):
    admin = make_account(Role.ADMIN)
    conversation_id = _send(client, admin.headers, PAID)
    response = client.put(
        f"/api/v1/conversations/{conversation_id}/outcome",
        headers=admin.headers,
        json={"result": "perdida", "from_suggestion": True},
    )
    assert response.status_code == 409


def test_sugestao_recusada_nao_volta_mas_mensagem_nova_traz_outra(
    client: TestClient, make_account: AccountFactory, db: Session
):
    admin = make_account(Role.ADMIN)
    external_id = "negocio-volta"
    conversation_id = _send(client, admin.headers, GAVE_UP, external_id=external_id)
    assert _conversation(client, admin.headers, conversation_id)["outcome_suggestion"] == "perdida"

    rejected = client.delete(
        f"/api/v1/conversations/{conversation_id}/outcome-suggestion", headers=admin.headers
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["outcome_suggestion"] is None
    client.post(f"/api/v1/conversations/{conversation_id}/reprocess", headers=admin.headers)
    assert _conversation(client, admin.headers, conversation_id)["outcome_suggestion"] is None
    assert (
        db.scalar(
            select(AuditLog).where(AuditLog.action == "conversation.outcome_suggestion_dismissed")
        )
        is not None
    )

    # O cliente volta dias depois e paga: a sugestão nova aparece.
    later = [*GAVE_UP, ("vendedor", "Oi! Ainda tenho aquela condição"), ("cliente", "Fiz o pix")]
    again = _send(client, admin.headers, later, external_id=external_id)
    assert again == conversation_id
    assert _conversation(client, admin.headers, conversation_id)["outcome_suggestion"] == "ganha"


def test_venda_perdida_e_cliente_que_volta_e_paga(client: TestClient, make_account: AccountFactory):
    admin = make_account(Role.ADMIN)
    external_id = "negocio-reaberto"
    conversation_id = _send(client, admin.headers, GAVE_UP, external_id=external_id)
    marked = client.put(
        f"/api/v1/conversations/{conversation_id}/outcome",
        headers=admin.headers,
        json={"result": "perdida", "reason": "preco", "closed_at": "2025-03-11T10:07:00"},
    )
    assert marked.status_code == 200, marked.text
    assert marked.json()["outcome_suggestion"] is None

    later = [*GAVE_UP, ("cliente", "Mudei de ideia, quero sim"), ("cliente", "Já fiz o pix")]
    _send(client, admin.headers, later, external_id=external_id)
    current = _conversation(client, admin.headers, conversation_id)
    assert current["outcome"] == "perdida"  # o resultado de alguém nunca muda sozinho
    assert current["outcome_suggestion"] == "ganha"


def test_chance_de_fechar_com_motivos_e_filtro(client: TestClient, make_account: AccountFactory):
    admin = make_account(Role.ADMIN)
    conversation_id = _send(client, admin.headers, OPEN)
    chance = _analysis(client, admin.headers, conversation_id)["chance"]
    assert chance["level"] in {"alta", "media", "baixa"}
    assert 0 <= chance["points"] <= 100
    assert chance["reasons"]
    assert all(set(r) == {"text", "effect"} for r in chance["reasons"])
    listed = client.get(
        "/api/v1/conversations", headers=admin.headers, params={"chance": chance["level"]}
    ).json()["items"]
    assert conversation_id in {c["id"] for c in listed}
    other = {"alta", "media", "baixa"} - {chance["level"]}
    for level in other:
        items = client.get(
            "/api/v1/conversations", headers=admin.headers, params={"chance": level}
        ).json()["items"]
        assert conversation_id not in {c["id"] for c in items}

    open_ = client.get(
        "/api/v1/conversations", headers=admin.headers, params={"outcome": "aberta"}
    ).json()["items"]
    assert conversation_id in {c["id"] for c in open_}
    client.put(
        f"/api/v1/conversations/{conversation_id}/outcome",
        headers=admin.headers,
        json={"result": "ganha"},
    )
    won = client.get(
        "/api/v1/conversations", headers=admin.headers, params={"outcome": "ganha"}
    ).json()["items"]
    assert [c["id"] for c in won] == [conversation_id]
    chance_now = client.get(
        "/api/v1/conversations", headers=admin.headers, params={"chance": chance["level"]}
    ).json()["items"]
    assert conversation_id not in {c["id"] for c in chance_now}


# ---------------------------------------------------------------- insights de vendas
def test_insights_mostram_fechamento_e_o_que_aparece_nas_perdidas(
    client: TestClient, make_account: AccountFactory, make_seller: Callable[..., Seller]
):
    admin = make_account(Role.ADMIN)
    carla = make_seller(admin.tenant, "Carla Mendes")
    diego = make_seller(admin.tenant, "Diego Rocha")
    ignored_objection = [
        ("cliente", "Quanto fica a parcela?"),
        ("vendedor", "Fica R$ 640 por mês"),
        ("cliente", "Tá muito caro pra mim"),
    ]
    answered = [
        ("cliente", "Tá muito caro pra mim"),
        ("vendedor", "Entendo! Dá pra começar com a carta de 50 mil, parcela de R$ 640"),
        ("cliente", "Assim fica bom"),
    ]
    marks: list[tuple[str, dict[str, Any]]] = []
    for i in range(3):
        marks.append(
            (
                _send(client, admin.headers, ignored_objection, seller=diego, day=f"2025-03-1{i}"),
                {"result": "perdida", "reason": "preco", "closed_at": f"2025-03-1{i}T12:00:00"},
            )
        )
        marks.append(
            (
                _send(client, admin.headers, answered, seller=carla, day=f"2025-03-1{i}"),
                {"result": "ganha", "value": 1000, "closed_at": f"2025-03-1{i}T12:00:00"},
            )
        )
    marks.append(
        (
            _send(client, admin.headers, answered, seller=carla, day="2025-03-13"),
            {"result": "ganha", "closed_at": "2025-03-13T12:00:00"},
        )
    )
    for conversation_id, body in marks:
        response = client.put(
            f"/api/v1/conversations/{conversation_id}/outcome", headers=admin.headers, json=body
        )
        assert response.status_code == 200, response.text
    _send(client, admin.headers, OPEN, seller=carla, day="2025-03-14")

    insights = client.get("/api/v1/insights/team", headers=admin.headers, params={"days": 30})
    assert insights.status_code == 200, insights.text
    sales = insights.json()["sales"]
    assert (sales["won"], sales["lost"], sales["win_rate"]) == (4, 3, 57)
    assert sales["won_value"] == 3000.0
    assert sales["open"] == 1
    assert sales["loss_reasons"] == [{"reason": "preco", "label": "Preço", "count": 3}]
    by_name = {row["name"]: row for row in sales["sellers"]}
    assert (by_name["Carla Mendes"]["won"], by_name["Carla Mendes"]["win_rate"]) == (4, 100)
    assert (by_name["Diego Rocha"]["lost"], by_name["Diego Rocha"]["win_rate"]) == (3, 0)
    assert sales["funnel"]
    assert sum(row["open"] for row in sales["funnel"]) == 1
    lost_types = {row["type"]: row for row in sales["lost_vs_won"]}
    assert "objecao_sem_resposta" in lost_types
    assert lost_types["objecao_sem_resposta"]["lost_pct"] == 100
    assert lost_types["objecao_sem_resposta"]["won_pct"] == 0
    highlights = " ".join(insights.json()["highlights"])
    assert "fechou 4 de 7 vendas" in highlights

    seller = client.get(f"/api/v1/sellers/{carla.id}/performance", headers=admin.headers)
    assert seller.status_code == 200, seller.text
    assert seller.json()["sales"]["won"] == 4
    assert seller.json()["sales"]["win_rate"] == 100


@pytest.mark.parametrize("value", [None, 0, 12.345])
def test_valor_em_centavos(value: float | None, client: TestClient, make_account: AccountFactory):
    admin = make_account(Role.ADMIN)
    conversation_id = _send(client, admin.headers, OPEN)
    response = client.put(
        f"/api/v1/conversations/{conversation_id}/outcome",
        headers=admin.headers,
        json={"result": "ganha", "value": value},
    )
    assert response.status_code == 200, response.text
    expected = None if value is None else round(value, 2)
    assert response.json()["outcome_value"] == expected


def test_conversa_apagada_leva_o_resultado(
    client: TestClient, make_account: AccountFactory, db: Session
):
    admin = make_account(Role.ADMIN)
    conversation_id = _send(client, admin.headers, OPEN)
    client.put(
        f"/api/v1/conversations/{conversation_id}/outcome",
        headers=admin.headers,
        json={"result": "ganha"},
    )
    assert (
        client.delete(f"/api/v1/conversations/{conversation_id}", headers=admin.headers).status_code
        == 204
    )
    assert db.get(Conversation, uuid.UUID(conversation_id)) is None
