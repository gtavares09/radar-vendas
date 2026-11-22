"""Exportação em CSV: abre no Excel em português, sem fórmula vinda da conversa e com auditoria."""

from __future__ import annotations

import csv
import io

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from radar.db.models import AuditLog
from radar.services.exports import cell, to_csv
from radar.taxonomy import Role
from radar.testing import AccountFactory

CHAT = (
    "11/03/2025 10:00 - Roberto Lima: Oi, quero saber do consórcio de carro\n"
    '11/03/2025 10:02 - Carla Mendes: =HYPERLINK("x") Contemplação garantida no terceiro mês\n'
    "11/03/2025 10:05 - Roberto Lima: Me manda uma simulação?\n"
)


def _rows(content: bytes) -> list[list[str]]:
    assert content.startswith(b"\xef\xbb\xbf")  # BOM: o Excel reconhece os acentos
    return list(csv.reader(io.StringIO(content.decode("utf-8-sig")), delimiter=";"))


def _import(client: TestClient, headers: dict[str, str]) -> str:
    response = client.post(
        "/api/v1/imports",
        headers=headers,
        files=[("files", ("Conversa do WhatsApp com Roberto Lima.txt", CHAT.encode()))],
        data={"playbook": "consorcio"},
    )
    assert response.status_code == 201, response.text
    return str(response.json()[0]["conversation_id"])


def test_celula_que_parece_formula_ganha_apostrofo():
    assert cell("=SOMA(A1)") == "'=SOMA(A1)"
    assert cell("-10") == "'-10"
    assert cell("@x") == "'@x"
    assert cell("texto") == "texto"
    assert cell(None) == ""
    assert _rows(to_csv(["a", "b"], [["=1", "ç"]])) == [["a", "b"], ["'=1", "ç"]]


def test_exporta_alertas_e_conversas(client: TestClient, make_account: AccountFactory, db: Session):
    admin = make_account(Role.ADMIN)
    conversation_id = _import(client, admin.headers)
    auditor = make_account(Role.AUDITOR, tenant=admin.tenant)

    response = client.get("/api/v1/reports/alerts.csv", headers=auditor.headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    rows = _rows(response.content)
    header, data = rows[0], rows[1:]
    assert header[:4] == ["criado_em", "severidade", "tipo", "alerta"]
    promise = next(r for r in data if r[2] == "promessa_indevida")
    assert promise[1] == "Crítico"
    assert promise[6].startswith("Cliente")  # pseudônimo, nunca o nome
    assert promise[7] == conversation_id
    assert not any(value.startswith("=") for row in data for value in row)
    assert "Roberto" not in response.content.decode("utf-8-sig")

    critical = _rows(
        client.get(
            "/api/v1/reports/alerts.csv", params={"severity": "critico"}, headers=admin.headers
        ).content
    )
    assert {r[1] for r in critical[1:]} == {"Crítico"}

    conversations = _rows(
        client.get("/api/v1/reports/conversations.csv", headers=admin.headers).content
    )
    assert conversations[1][0] == conversation_id
    assert conversations[1][2] == "Carla Mendes"
    assert db.scalars(select(AuditLog).where(AuditLog.action == "report.exported")).all()


def test_vendedor_nao_exporta_e_token_de_leitura_exporta(
    client: TestClient, make_account: AccountFactory
):
    admin = make_account(Role.ADMIN)
    _import(client, admin.headers)
    vendedor = make_account(Role.VENDEDOR, tenant=admin.tenant)
    assert client.get("/api/v1/reports/alerts.csv", headers=vendedor.headers).status_code == 403

    token = client.post(
        "/api/v1/api-tokens", headers=admin.headers, json={"name": "planilha", "scopes": ["read"]}
    ).json()["token"]
    response = client.get(
        "/api/v1/reports/conversations.csv", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 200


def test_outra_empresa_nao_aparece(client: TestClient, make_account: AccountFactory):
    one = make_account(Role.ADMIN)
    _import(client, one.headers)
    other = make_account(Role.ADMIN)
    rows = _rows(client.get("/api/v1/reports/alerts.csv", headers=other.headers).content)
    assert rows[1:] == []
