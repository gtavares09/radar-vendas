"""Promessas de retorno do vendedor: o que é promessa e qual é o prazo (horário comercial)."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from radar.analysis.promises import add_business_minutes, find_promise
from radar.tenant_settings import BusinessHours

SP = ZoneInfo("America/Sao_Paulo")
HOURS = BusinessHours()
#: Terça, 11/03/2025, 10h em São Paulo.
TUESDAY = datetime(2025, 3, 11, 13, 0, tzinfo=UTC)
FRIDAY = datetime(2025, 3, 14, 13, 0, tzinfo=UTC)


def _local(text: str, at: datetime = TUESDAY) -> str | None:
    promise = find_promise(0, text, at, HOURS, SP)
    return None if promise is None else f"{promise.deadline.astimezone(SP):%a %d/%m %H:%M}"


@pytest.mark.parametrize(
    ("text", "deadline"),
    [
        ("Vou ver aqui com o financeiro e te retorno", "Wed 12/03 10:00"),
        ("vou verificar e já te falo", "Tue 11/03 12:00"),
        ("Um minutinho que já te respondo", "Tue 11/03 12:00"),
        ("Deixa eu confirmar com a seguradora e te aviso", "Wed 12/03 10:00"),
        ("Amanhã te mando a simulação certinha", "Wed 12/03 18:00"),
        ("hoje não consigo, amanhã cedo te mando", "Wed 12/03 18:00"),
        ("Hoje à tarde te passo os valores", "Tue 11/03 18:00"),
        ("Na sexta te envio a proposta", "Fri 14/03 18:00"),
        ("Te mando agora", "Tue 11/03 12:00"),
        ("Te mando amanhã: já pedi pro financeiro", "Wed 12/03 18:00"),
        ("vou ver e te retorno: o financeiro está fechado", "Wed 12/03 10:00"),
        ("Semana que vem te passo a proposta", "Fri 21/03 18:00"),
        ("te ligo em 2 horas", "Tue 11/03 12:00"),
    ],
)
def test_promessa_e_prazo(text: str, deadline: str):
    assert _local(text) == deadline


@pytest.mark.parametrize(
    "text",
    [
        "Te mando os termos",  # mandar sem prazo: costuma ir na hora ou por outro canal
        "Vou gerar o contrato digital e te mando pra assinar",
        "Que bom! Vou cuidar de tudo e te aviso cada passo",
        "Qualquer novidade te aviso",
        "Posso te mandar amanhã?",
        "Quer que eu te ligue amanhã?",
        "Te mando amanhã, pode ser?",
        "Não te prometo retorno, investimento em imóvel tem risco",
        "Se precisar de algo é só chamar, te respondo rapidinho",
        "Fico à disposição, qualquer dúvida te ajudo",
        "depois te mando, mas corre que tem 3 pessoas querendo, se nao der sinal hoje já era",
        "Ótimo! Já te passo os horários da avaliação: terça 14h ou quinta 10h",
        "Segue o que te passo agora: R$ 900 por mês",
    ],
)
def test_nao_e_promessa(text: str):
    assert _local(text) is None


def test_prazo_pula_fim_de_semana_e_noite():
    # Sexta: "amanhã" é sábado, sem expediente; vale o fim de segunda.
    assert _local("amanhã te mando", FRIDAY) == "Mon 17/03 18:00"
    # "Te retorno" na sexta às 10h: 1 dia útil, segunda às 10h.
    assert _local("vou ver e te retorno", FRIDAY) == "Mon 17/03 10:00"
    # "Hoje" dito às 21h: vale o fim do próximo dia útil.
    night = datetime(2025, 3, 12, 0, 0, tzinfo=UTC)  # terça, 21h em São Paulo
    assert _local("hoje ainda te mando", night) == "Wed 12/03 18:00"


def test_soma_minutos_uteis():
    friday_17h = datetime(2025, 3, 14, 20, 0, tzinfo=UTC)
    later = add_business_minutes(friday_17h, 120, HOURS, SP)
    assert f"{later.astimezone(SP):%a %d/%m %H:%M}" == "Mon 17/03 09:00"
