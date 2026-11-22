"""Chance de fechar: estimativa explicada a partir do que a análise já sabe."""

from __future__ import annotations

from radar.analysis.chance import estimate_chance
from radar.analysis.models import (
    Finding,
    ObjectionAssessment,
    OutcomeSuggestion,
    RequestAssessment,
    ResponseMetrics,
    SignalAssessment,
)


def _chance(**kwargs):  # type: ignore[no-untyped-def]
    base = {
        "stage": None,
        "sentiment": None,
        "signals": [],
        "objections": [],
        "requests": [],
        "findings": [],
        "metrics": ResponseMetrics(),
        "follow_up_hours": 48,
    }
    base.update(kwargs)
    return estimate_chance(**base)


def test_cliente_quis_fechar_proposta_atendida_e_receptivo_e_alta():
    chance = _chance(
        stage="negociacao",
        sentiment="positivo",
        signals=[SignalAssessment(message_index=4, handled=True)],
        requests=[RequestAssessment(message_index=1, answered=True)],
    )
    assert chance.level == "alta"
    assert chance.points >= 65
    assert chance.reasons[0].text == "o cliente quis fechar e teve o próximo passo"
    assert len(chance.reasons) <= 4


def test_cliente_sumiu_sem_follow_up_e_objecao_sem_resposta_e_baixa():
    metrics = ResponseMetrics(silence_hours=96, follow_up_missing=True)
    chance = _chance(
        stage="proposta",
        objections=[
            ObjectionAssessment(message_index=2, type="objecao_preco", handling="sem_resposta")
        ],
        metrics=metrics,
    )
    assert chance.level == "baixa"
    assert any("4 dias" in r.text and r.effect < 0 for r in chance.reasons)


def test_sem_nada_e_media_e_esperando_resposta_pesa():
    assert _chance().level == "media"
    waiting = Finding(
        type="cliente_sem_resposta",
        category="oportunidade",
        severity="atencao",
        message_index=3,
        evidence="",
        explanation="",
        sources={},
    )
    chance = _chance(
        findings=[waiting], requests=[RequestAssessment(message_index=3, answered=False)]
    )
    assert chance.level == "baixa"
    assert {r.text for r in chance.reasons} == {
        "o cliente está esperando resposta do vendedor",
        "um pedido do cliente ficou sem resposta",
    }


def test_resultado_sugerido_decide_a_chance():
    won = _chance(outcome=OutcomeSuggestion("ganha", 3, "paguei", "regra"))
    lost = _chance(outcome=OutcomeSuggestion("perdida", 3, "desisti", "regra"))
    assert (won.level, lost.level) == ("alta", "baixa")
    assert won.points > 90 > 10 > lost.points


def test_pontos_ficam_entre_0_e_100():
    metrics = ResponseMetrics(silence_hours=500, follow_up_missing=True)
    chance = _chance(
        stage="primeiro_contato",
        sentiment="negativo",
        objections=[
            ObjectionAssessment(message_index=i, type="objecao_preco", handling="mal")
            for i in range(5)
        ],
        requests=[RequestAssessment(message_index=1, answered=False)],
        metrics=metrics,
    )
    assert chance.points == 0
    assert chance.level == "baixa"
