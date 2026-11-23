"""Chance de fechar uma venda em aberto: alta, média ou baixa, sempre com os motivos.

É uma **estimativa explicada**, não uma probabilidade: os pesos abaixo saem do que um gestor de
vendas olha numa conversa (o cliente pediu para fechar? a proposta saiu? ele sumiu?). Sem vendas
marcadas de verdade não há como calibrar um número; quando a empresa marcar os resultados, os
insights mostram quantas vendas de cada nível fecharam e os pesos podem ser revistos.

A conta usa só o que a análise já sabe (sinais de compra, pedidos, objeções, etapa, sentimento e
tempos), então funciona sem LLM, com menos precisão (sem etapa e sem sentimento).
"""

from __future__ import annotations

from collections.abc import Sequence

from radar.analysis.models import (
    ChanceEstimate,
    ChanceReason,
    Finding,
    ObjectionAssessment,
    OutcomeSuggestion,
    RequestAssessment,
    ResponseMetrics,
    SignalAssessment,
)
from radar.textutil import duration_pt

BASE = 40
HIGH = 65
MEDIUM = 40
#: Quantos motivos aparecem (os de maior peso).
MAX_REASONS = 4

_STAGE: dict[str, tuple[int, str]] = {
    "pos_venda": (25, "a conversa já está no pós-venda"),
    "fechamento": (15, "a conversa chegou ao fechamento"),
    "negociacao": (10, "há uma proposta em negociação"),
    "proposta": (10, "a proposta já foi apresentada"),
    "apresentacao": (5, "o produto já foi apresentado"),
    "qualificacao": (-5, "a conversa ainda está no começo"),
    "primeiro_contato": (-5, "a conversa ainda está no começo"),
}


def _level(points: int) -> str:
    if points >= HIGH:
        return "alta"
    if points >= MEDIUM:
        return "media"
    return "baixa"


def estimate_chance(
    *,
    stage: str | None,
    sentiment: str | None,
    signals: Sequence[SignalAssessment],
    objections: Sequence[ObjectionAssessment],
    requests: Sequence[RequestAssessment],
    findings: Sequence[Finding],
    metrics: ResponseMetrics,
    follow_up_hours: int,
    outcome: OutcomeSuggestion | None = None,
) -> ChanceEstimate:
    if outcome is not None:
        # A conversa já mostra o resultado: a chance só confirma o que a sugestão diz.
        if outcome.result == "ganha":
            return ChanceEstimate(
                "alta", 95, [ChanceReason("a conversa indica que a venda fechou", 55)]
            )
        return ChanceEstimate(
            "baixa", 5, [ChanceReason("o cliente indicou que desistiu da compra", -35)]
        )

    reasons: list[ChanceReason] = []

    def add(effect: int, text: str) -> None:
        if effect and not any(r.text == text for r in reasons):
            reasons.append(ChanceReason(text, effect))

    if any(s.handled for s in signals):
        add(30, "o cliente quis fechar e teve o próximo passo")
    elif signals:
        add(15, "o cliente quis fechar, mas ficou sem retorno")
    if stage in _STAGE:
        add(*_STAGE[stage])
    answered = [r for r in requests if r.answered]
    if answered:
        add(10, "o vendedor atendeu o pedido do cliente (simulação, proposta, documento)")
    if any(not r.answered for r in requests):
        add(-10, "um pedido do cliente ficou sem resposta")
    weak = [o for o in objections if o.handling in ("mal", "sem_resposta")]
    if weak:
        add(-min(20, 10 * len(weak)), "objeção do cliente sem boa resposta")
    good = [o for o in objections if o.handling == "bem"]
    if good:
        add(min(10, 5 * len(good)), "objeções bem respondidas")
    if sentiment == "positivo":
        add(10, "o cliente está receptivo")
    elif sentiment == "negativo":
        add(-15, "o cliente está insatisfeito")
    silence = duration_pt(round(metrics.silence_hours * 60))
    if metrics.follow_up_missing:
        add(-25, f"o cliente não responde há {silence} e não houve follow-up")
    elif not metrics.customer_closed and metrics.silence_hours >= follow_up_hours:
        add(-10, f"o cliente não responde há {silence}")
    if any(f.type == "cliente_sem_resposta" for f in findings):
        add(-10, "o cliente está esperando resposta do vendedor")
    if any(f.type == "retorno_nao_cumprido" for f in findings):
        add(-10, "o vendedor prometeu um retorno e não voltou")

    points = max(0, min(100, BASE + sum(r.effect for r in reasons)))
    ranked = sorted(reasons, key=lambda r: -abs(r.effect))[:MAX_REASONS]
    return ChanceEstimate(_level(points), points, ranked)
