"""Métricas do sistema inteiro a partir dos resultados por caso.

Alertas em dois níveis:

- **conversa**: o tipo de alerta aparece (ou não) na conversa — é o que o gestor vê na fila;
- **mensagem**: tipo + mensagem de evidência batem exatamente (alertas da conversa inteira,
  como follow-up ausente, batem só pelo tipo).

Máscara: uma entidade anotada está protegida se algum trecho mascarado a cobre inteira, qualquer
que seja o tipo que o detector deu (para a LGPD, um PIX mascarado como telefone está protegido).
"""

from __future__ import annotations

import itertools
import statistics
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from typing import Any

from radar.taxonomy import Severity
from radar_evals.runner import CaseResult

CRITICAL = Severity.CRITICO.value
PROFILE_ORDER = ("bom", "medio", "problematico")


def _prf(tp: int, fp: int, fn: int) -> dict[str, Any]:
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    if precision is None or recall is None or precision + recall == 0:
        f1 = None if precision is None and recall is None else 0.0
    else:
        f1 = 2 * precision * recall / (precision + recall)
    return {"tp": tp, "fp": fp, "fn": fn, "precisao": precision, "revocacao": recall, "f1": f1}


def _ok(results: Iterable[CaseResult]) -> list[CaseResult]:
    return [r for r in results if r.error is None]


# ---------------------------------------------------------------- alertas
#: O gerador sintético não conhece o alerta de retorno prometido não cumprido: quando o vendedor
#: promete ("já te respondo") e some, ele anota "follow-up ausente". O Radar põe o alerta mais
#: preciso no lugar do follow-up (os dois seriam o mesmo problema), então ele conta como o
#: follow-up esperado quando a anotação não traz o tipo novo.
_SPECIFIC_FOR = {"retorno_nao_cumprido": "follow_up_ausente"}


def _predicted(result: CaseResult) -> set[tuple[str, int | None]]:
    predicted = {(p.type, p.message_index) for p in result.predicted}
    expected_types = {t for t, _, _ in result.expected}
    for specific, general in _SPECIFIC_FOR.items():
        found = {pair for pair in predicted if pair[0] == specific}
        if (
            found
            and specific not in expected_types
            and general in expected_types
            and all(t != general for t, _ in predicted)
        ):
            general_index = next(i for t, i, _ in result.expected if t == general)
            predicted = (predicted - found) | {(general, general_index)}
    return predicted


def alert_metrics(results: Sequence[CaseResult]) -> dict[str, Any]:
    by_type: dict[str, Counter[str]] = defaultdict(Counter)
    message_level = Counter[str]()
    conversation_level = Counter[str]()
    critical = Counter[str]()
    false_positives_per_case: list[int] = []
    critical_false_alarms: list[dict[str, Any]] = []
    for result in _ok(results):
        expected = {(t, i) for t, i, _ in result.expected}
        predicted = _predicted(result)
        severity = {p.type: p.severity for p in result.predicted}
        expected_types = {t for t, _ in expected}
        predicted_types = {t for t, _ in predicted}

        message_level["tp"] += len(expected & predicted)
        message_level["fp"] += len(predicted - expected)
        message_level["fn"] += len(expected - predicted)

        conversation_level["tp"] += len(expected_types & predicted_types)
        conversation_level["fp"] += len(predicted_types - expected_types)
        conversation_level["fn"] += len(expected_types - predicted_types)
        false_positives_per_case.append(len(predicted_types - expected_types))

        for alert_type in expected_types | predicted_types:
            hit_e, hit_p = alert_type in expected_types, alert_type in predicted_types
            by_type[alert_type]["tp" if hit_e and hit_p else "fn" if hit_e else "fp"] += 1

        expected_critical = {t for t, _, s in result.expected if s == CRITICAL}
        predicted_critical = {t for t in predicted_types if severity.get(t) == CRITICAL}
        critical["tp"] += len(expected_critical & predicted_critical)
        critical["fn"] += len(expected_critical - predicted_critical)
        for alert_type in sorted(predicted_critical - expected_critical):
            critical["fp"] += 1
            critical_false_alarms.append(
                {"caso": result.case_id, "grupo": result.group, "tipo": alert_type}
            )

    return {
        "conversa": _prf(
            conversation_level["tp"], conversation_level["fp"], conversation_level["fn"]
        ),
        "mensagem": _prf(message_level["tp"], message_level["fp"], message_level["fn"]),
        "criticos": _prf(critical["tp"], critical["fp"], critical["fn"]),
        "falsos_alarmes_criticos": critical_false_alarms,
        "falsos_positivos_por_conversa": (
            statistics.mean(false_positives_per_case) if false_positives_per_case else 0.0
        ),
        "por_tipo": {
            alert_type: _prf(c["tp"], c["fp"], c["fn"]) for alert_type, c in sorted(by_type.items())
        },
    }


# ---------------------------------------------------------------- máscara
def _covered(entity: tuple[int, str, int, int], found: Sequence[tuple[int, str, int, int]]) -> bool:
    index, _, start, end = entity
    return any(f[0] == index and f[2] <= start and f[3] >= end for f in found)


def masking_metrics(results: Sequence[CaseResult]) -> dict[str, Any]:
    per_type: dict[str, Counter[str]] = defaultdict(Counter)
    extra = 0
    misaligned = 0
    leaks: list[dict[str, Any]] = []
    for result in _ok(results):
        if not result.aligned:
            misaligned += 1
            continue
        for entity in result.gold_entities:
            protected = _covered(entity, result.found_entities)
            per_type[entity[1]]["cobertas" if protected else "vazadas"] += 1
            if not protected:
                leaks.append({"caso": result.case_id, "mensagem": entity[0], "tipo": entity[1]})
        for found in result.found_entities:
            index, _, start, end = found
            if not any(g[0] == index and g[2] < end and start < g[3] for g in result.gold_entities):
                extra += 1
    total = sum(c["cobertas"] + c["vazadas"] for c in per_type.values())
    covered = sum(c["cobertas"] for c in per_type.values())
    return {
        "entidades": total,
        "cobertura": covered / total if total else None,
        "vazamentos": leaks,
        "trechos_mascarados_a_mais": extra,
        "conversas_desalinhadas": misaligned,
        "por_tipo": {
            kind: {
                "entidades": c["cobertas"] + c["vazadas"],
                "cobertura": c["cobertas"] / (c["cobertas"] + c["vazadas"]),
            }
            for kind, c in sorted(per_type.items())
        },
    }


# ---------------------------------------------------------------- nota, identificação, custo
def score_metrics(results: Sequence[CaseResult]) -> dict[str, Any]:
    by_profile: dict[str, list[int]] = defaultdict(list)
    for result in _ok(results):
        if result.score is not None and result.seller_profile in PROFILE_ORDER:
            by_profile[result.seller_profile].append(result.score)
    averages = {
        profile: round(statistics.mean(by_profile[profile]), 1)
        for profile in PROFILE_ORDER
        if by_profile[profile]
    }
    ordered = list(averages.values())
    return {
        "media_por_perfil": averages,
        "conversas_por_perfil": {p: len(by_profile[p]) for p in PROFILE_ORDER if by_profile[p]},
        # O vendedor bom deve ter nota maior que o médio, e o médio maior que o problemático.
        "ordem_respeitada": all(a > b for a, b in itertools.pairwise(ordered)),
    }


def identification_metrics(results: Sequence[CaseResult]) -> dict[str, Any]:
    ok = _ok(results)
    confidence = Counter(r.role_confidence for r in ok)
    return {
        "conversas": len(ok),
        "acerto": sum(r.seller_identified for r in ok) / len(ok) if ok else None,
        "confianca": dict(confidence),
        "erros_de_leitura": [{"caso": r.case_id, "erro": r.error} for r in results if r.error],
    }


def _percentile(values: Sequence[float], q: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    position = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[position]


def cost_metrics(results: Sequence[CaseResult]) -> dict[str, Any]:
    ok = _ok(results)
    totals = [r.total_ms for r in ok]
    stages: dict[str, list[float]] = defaultdict(list)
    for result in ok:
        for stage, value in result.timings_ms.items():
            stages[stage].append(value)
    providers = Counter(str(r.llm.get("provider") or "") for r in ok if r.llm)
    return {
        "tempo_ms": {
            "mediana": round(_percentile(totals, 0.5), 1),
            "p95": round(_percentile(totals, 0.95), 1),
            "max": round(max(totals), 1) if totals else 0.0,
        },
        "tempo_por_etapa_ms": {
            stage: round(statistics.median(values), 1) for stage, values in sorted(stages.items())
        },
        "llm": {
            "conversas_com_llm": sum(1 for r in ok if r.llm),
            "conversas_sem_llm": sum(1 for r in ok if not r.llm),
            "provedores": dict(providers),
            "do_cache": sum(1 for r in ok if r.llm.get("cached")),
            "tokens_entrada": sum(int(r.llm.get("tokens_in", 0)) for r in ok),
            "tokens_saida": sum(int(r.llm.get("tokens_out", 0)) for r in ok),
            "erros": Counter(
                (r.llm_error or "").split(":")[0] for r in ok if r.llm_error and not r.llm
            ).most_common(5),
        },
    }


def outcome_metrics(results: Sequence[CaseResult]) -> dict[str, Any]:
    """Sugestão de resultado da venda contra o desfecho do gerador. Precisão é o que importa:
    uma sugestão errada faz alguém perder tempo. A revocação fica baixa nas sintéticas porque
    muita venda "ganha" do gerador termina no link de pagamento, sem prova de que pagou."""
    ok = _ok(results)
    tp = sum(1 for r in ok if r.predicted_outcome and r.predicted_outcome == r.expected_outcome)
    fp = sum(1 for r in ok if r.predicted_outcome and r.predicted_outcome != r.expected_outcome)
    fn = sum(1 for r in ok if r.expected_outcome and r.predicted_outcome != r.expected_outcome)
    per_result = {}
    for kind in ("ganha", "perdida"):
        k_tp = sum(1 for r in ok if r.predicted_outcome == kind and r.expected_outcome == kind)
        k_fp = sum(1 for r in ok if r.predicted_outcome == kind and r.expected_outcome != kind)
        k_fn = sum(1 for r in ok if r.expected_outcome == kind and r.predicted_outcome != kind)
        per_result[kind] = _prf(k_tp, k_fp, k_fn)
    return {
        **_prf(tp, fp, fn),
        "sugestoes": tp + fp,
        "com_resultado": sum(1 for r in ok if r.expected_outcome),
        "por_resultado": per_result,
        "sugestoes_erradas": [
            {
                "caso": r.case_id,
                "grupo": r.group,
                "sugerido": r.predicted_outcome,
                "esperado": r.expected_outcome,
            }
            for r in ok
            if r.predicted_outcome and r.predicted_outcome != r.expected_outcome
        ],
    }


def summarize(results: Sequence[CaseResult]) -> dict[str, Any]:
    groups = sorted({r.group for r in results})
    return {
        "casos": len(results),
        "por_grupo": {g: sum(1 for r in results if r.group == g) for g in groups},
        "alertas": alert_metrics(results),
        "alertas_por_grupo": {
            g: alert_metrics([r for r in results if r.group == g]) for g in groups
        },
        "mascara": masking_metrics(results),
        "nota": score_metrics(results),
        "identificacao": identification_metrics(results),
        "resultado": outcome_metrics(results),
        # Conversas escritas à mão (desafio, realistas, resultados): o desfecho é certo; nas
        # sintéticas o "ganha" do gerador às vezes termina no link de pagamento.
        "resultado_escrito_a_mao": outcome_metrics(
            [r for r in results if r.group not in ("amostras", "teste")]
        ),
        "custo": cost_metrics(results),
    }
