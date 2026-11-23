"""Relatório em markdown e travas de qualidade (para a CI falhar quando algo piora)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from radar.taxonomy import label_pt


@dataclass(frozen=True, slots=True)
class Gate:
    """Uma trava: o valor medido tem que passar no teste, senão a avaliação falha."""

    name: str
    description: str
    read: Callable[[dict[str, Any]], Any]
    passes: Callable[[Any], bool]


def _get(*path: str) -> Callable[[dict[str, Any]], Any]:
    def read(data: dict[str, Any]) -> Any:
        value: Any = data
        for key in path:
            if not isinstance(value, dict) or key not in value:
                return None
            value = value[key]
        return value

    return read


def _at_least(limit: float) -> Callable[[Any], bool]:
    return lambda value: value is not None and value >= limit


def _at_most(limit: float) -> Callable[[Any], bool]:
    return lambda value: value is not None and value <= limit


#: Valores medidos na suíte ``ci`` sem LLM e sem os modelos próprios (é como a CI roda), menos uma
#: folga pequena: piorar além disso quebra a CI. Com LLM e modelos os números sobem.
GATES: tuple[Gate, ...] = (
    Gate(
        "mascara",
        "cobertura da máscara ≥ 92% (só regex; com o NER próprio passa de 99%)",
        _get("mascara", "cobertura"),
        _at_least(0.92),
    ),
    Gate(
        "desalinhadas",
        "nenhuma conversa lida diferente do que foi gerado",
        _get("mascara", "conversas_desalinhadas"),
        _at_most(0),
    ),
    Gate(
        "leitura",
        "nenhum export recusado pelo parser",
        lambda d: len(d["identificacao"]["erros_de_leitura"]),
        _at_most(0),
    ),
    Gate(
        "identificacao",
        "vendedor e cliente identificados em ≥ 90% das conversas",
        _get("identificacao", "acerto"),
        _at_least(0.9),
    ),
    Gate(
        "desafio_criticos",
        "nenhum alerta crítico falso no conjunto de desafio (negação, citação)",
        _get("alertas_por_grupo", "desafio", "criticos", "fp"),
        _at_most(0),
    ),
    Gate(
        "realistas_criticos",
        "nenhum alerta crítico falso nas conversas realistas (validação, escrita depois do ajuste)",
        _get("alertas_por_grupo", "realistas-validacao", "criticos", "fp"),
        _at_most(0),
    ),
    Gate(
        "realistas_revocacao",
        "revocação dos alertas nas conversas realistas de validação ≥ 30% (sem LLM)",
        _get("alertas_por_grupo", "realistas-validacao", "conversa", "revocacao"),
        _at_least(0.3),
    ),
    Gate(
        "criticos_revocacao",
        "revocação dos alertas críticos ≥ 60% (sem LLM)",
        _get("alertas", "criticos", "revocacao"),
        _at_least(0.6),
    ),
    Gate(
        "alertas_f1",
        "F1 dos alertas por conversa ≥ 0,75",
        _get("alertas", "conversa", "f1"),
        _at_least(0.75),
    ),
    Gate(
        "alertas_precisao",
        "precisão dos alertas por conversa ≥ 90%",
        _get("alertas", "conversa", "precisao"),
        _at_least(0.9),
    ),
    Gate(
        "promessas",
        "nenhum alerta falso nas conversas de promessa de retorno (validação)",
        _get("alertas_por_grupo", "promessas-validacao", "conversa", "fp"),
        _at_most(0),
    ),
    Gate(
        "resultado_a_mao",
        "nenhuma sugestão de resultado de venda errada nas conversas escritas à mão",
        _get("resultado_escrito_a_mao", "fp"),
        _at_most(0),
    ),
    Gate(
        "resultado_precisao",
        "precisão da sugestão de resultado de venda ≥ 85%",
        _get("resultado", "precisao"),
        _at_least(0.85),
    ),
    Gate(
        "resultado_revocacao",
        "revocação da sugestão de resultado nas conversas escritas à mão ≥ 75%",
        _get("resultado_escrito_a_mao", "revocacao"),
        _at_least(0.75),
    ),
    Gate(
        "nota",
        "nota média: bom > médio > problemático",
        _get("nota", "ordem_respeitada"),
        lambda value: value is True,
    ),
)


def check_gates(summary: dict[str, Any]) -> list[tuple[Gate, Any, bool]]:
    return [(gate, gate.read(summary), gate.passes(gate.read(summary))) for gate in GATES]


# ---------------------------------------------------------------- markdown
def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}%".replace(".", ",")


def _num(value: float | None, digits: int = 2) -> str:
    return "—" if value is None else f"{value:.{digits}f}".replace(".", ",")


def _prf_row(name: str, block: dict[str, Any]) -> str:
    return (
        f"| {name} | {_pct(block['precisao'])} | {_pct(block['revocacao'])} | "
        f"{_num(block['f1'])} | {block['tp']} | {block['fp']} | {block['fn']} |"
    )


def render_markdown(summary: dict[str, Any], meta: dict[str, Any]) -> str:
    alerts = summary["alertas"]
    masking = summary["mascara"]
    cost = summary["custo"]
    ident = summary["identificacao"]
    lines = [
        f"# Avaliação do Radar de Vendas — suíte `{meta['suite']}`",
        "",
        f"Versão {meta['version']} · {meta['date']} · {summary['casos']} conversas "
        f"({', '.join(f'{n} {g}' for g, n in summary['por_grupo'].items())}) · "
        f"LLM: {meta['llm']} · classificador: {meta['classifier']} · máscara: {meta['pii_layers']}",
        "",
        "Todas as conversas são sintéticas e passam pelo caminho real: export do WhatsApp → "
        "parser → identificação de vendedor e cliente → máscara → análise em camadas.",
        "",
    ]
    gates = meta.get("gates")
    if gates:
        lines += ["## Travas de qualidade", "", "| Trava | Medido | Resultado |", "|---|---|---|"]
        for name, description, value, ok in gates:
            shown = _num(value) if isinstance(value, float) else str(value)
            lines.append(f"| {description} | {shown} | {'ok' if ok else '**falhou**'} |")
            _ = name
        lines.append("")

    lines += [
        "## Alertas",
        "",
        "| Nível | Precisão | Revocação | F1 | Acertos | Falsos | Perdidos |",
        "|---|---|---|---|---|---|---|",
        _prf_row("por conversa", alerts["conversa"]),
        _prf_row("por mensagem", alerts["mensagem"]),
        _prf_row("só críticos (por conversa)", alerts["criticos"]),
        "",
        f"Falsos positivos por conversa: {_num(alerts['falsos_positivos_por_conversa'])}.",
        "",
        "### Por grupo (por conversa)",
        "",
        "| Grupo | Precisão | Revocação | F1 | Acertos | Falsos | Perdidos |",
        "|---|---|---|---|---|---|---|",
    ]
    for group, block in summary["alertas_por_grupo"].items():
        lines.append(_prf_row(group, block["conversa"]))
    lines += [
        "",
        "### Por tipo (por conversa)",
        "",
        "| Tipo | Precisão | Revocação | F1 | Acertos | Falsos | Perdidos |",
        "|---|---|---|---|---|---|---|",
    ]
    for alert_type, block in alerts["por_tipo"].items():
        lines.append(_prf_row(label_pt(alert_type), block))
    if alerts["falsos_alarmes_criticos"]:
        lines += ["", "Alertas críticos sem motivo:", ""]
        lines += [
            f"- `{item['caso']}` ({item['grupo']}): {label_pt(item['tipo'])}"
            for item in alerts["falsos_alarmes_criticos"][:20]
        ]

    lines += [
        "",
        "## Máscara de dados pessoais",
        "",
        f"{masking['entidades']} entidades anotadas; **{_pct(masking['cobertura'])}** ficaram "
        f"inteiras debaixo de máscara. Trechos mascarados que não eram dado pessoal anotado: "
        f"{masking['trechos_mascarados_a_mais']}.",
        "",
        "| Tipo | Entidades | Cobertura |",
        "|---|---|---|",
    ]
    for kind, block in masking["por_tipo"].items():
        lines.append(f"| {kind} | {block['entidades']} | {_pct(block['cobertura'])} |")
    if masking["vazamentos"]:
        lines += ["", "Entidades que escaparam da máscara:", ""]
        lines += [
            f"- `{item['caso']}`, mensagem {item['mensagem']}: {item['tipo']}"
            for item in masking["vazamentos"][:20]
        ]

    outcome = summary.get("resultado")
    if outcome:
        by_hand = summary["resultado_escrito_a_mao"]
        lines += [
            "",
            "## Resultado da venda (sugestão)",
            "",
            f"{outcome['com_resultado']} conversas com venda ganha ou perdida; o Radar sugeriu "
            f'{outcome["sugestoes"]} resultados. Nas sintéticas, parte das vendas "ganhas" do '
            "gerador termina no link de pagamento, sem prova de que o cliente pagou: a revocação "
            "ali é menor por desenho.",
            "",
            "| Conjunto | Precisão | Revocação | F1 | Acertos | Falsos | Perdidos |",
            "|---|---|---|---|---|---|---|",
            _prf_row("todas", outcome),
            _prf_row("escritas à mão", by_hand),
            _prf_row("só venda ganha", outcome["por_resultado"]["ganha"]),
            _prf_row("só venda perdida", outcome["por_resultado"]["perdida"]),
        ]
        if outcome["sugestoes_erradas"]:
            lines += ["", "Sugestões erradas:", ""]
            lines += [
                f"- `{item['caso']}` ({item['grupo']}): sugeriu {item['sugerido']}, "
                f"era {item['esperado'] or 'em aberto'}"
                for item in outcome["sugestoes_erradas"][:20]
            ]

    score = summary["nota"]
    lines += [
        "",
        "## Nota e identificação",
        "",
        "Nota média por perfil de vendedor: "
        + (
            ", ".join(
                f"{profile} {_num(value, 1)} ({score['conversas_por_perfil'][profile]})"
                for profile, value in score["media_por_perfil"].items()
            )
            or "—"
        )
        + f" — ordem esperada {'respeitada' if score['ordem_respeitada'] else '**não respeitada**'}.",
        "",
        f"Vendedor e cliente identificados corretamente em {_pct(ident['acerto'])} das conversas "
        f"(confiança: {', '.join(f'{k} {v}' for k, v in sorted(ident['confianca'].items()))}).",
        "",
        "## Tempo e custo",
        "",
        f"Por conversa: mediana {_num(cost['tempo_ms']['mediana'], 0)} ms, p95 "
        f"{_num(cost['tempo_ms']['p95'], 0)} ms, máximo {_num(cost['tempo_ms']['max'], 0)} ms "
        f"(etapas: "
        + ", ".join(f"{k} {_num(v, 1)} ms" for k, v in cost["tempo_por_etapa_ms"].items())
        + ").",
        "",
    ]
    llm = cost["llm"]
    if llm["conversas_com_llm"]:
        lines.append(
            f"LLM em {llm['conversas_com_llm']} conversas "
            f"({', '.join(f'{k} {v}' for k, v in llm['provedores'].items())}; "
            f"{llm['do_cache']} do cache): {llm['tokens_entrada']} tokens de entrada e "
            f"{llm['tokens_saida']} de saída."
        )
    else:
        lines.append("Sem LLM nesta execução (regras, classificador e métricas).")
    if llm["conversas_sem_llm"] and llm["conversas_com_llm"]:
        lines.append(f"Conversas sem resposta do LLM: {llm['conversas_sem_llm']}.")

    judge = summary.get("juiz")
    if judge:
        lines += [
            "",
            "## LLM como juiz (1 a 5)",
            "",
            f"{judge['julgados']} análises julgadas por {', '.join(judge['modelos']) or '—'}.",
            "",
            "| Critério | Média |",
            "|---|---|",
        ]
        lines += [f"| {name} | {_num(value)} |" for name, value in judge["media"].items()]
        if judge["comentarios"]:
            lines += ["", "Comentários do juiz nas piores notas:", ""]
            lines += [f"- `{c['caso']}`: {c['comentario']}" for c in judge["comentarios"]]
    lines.append("")
    return "\n".join(lines)
