"""HTML do Space a partir do resultado da análise (``OfflineResult.to_dict()``).

Puro Python, sem Gradio, para ser testado sem a interface. Todo texto vindo da conversa passa por
``html.escape``: a conversa é dado, nunca marcação.
"""

from __future__ import annotations

import html
from typing import Any

SEVERITY_LABEL = {"critico": "Crítico", "atencao": "Atenção", "info": "Info"}
SEVERITY_RANK = {"critico": 3, "atencao": 2, "info": 1}

CSS = """
.radar-nota { display:flex; gap:1rem; align-items:center; flex-wrap:wrap; }
.radar-nota .valor { font-size:3rem; font-weight:800; line-height:1; }
.radar-nota .faixa { font-weight:600; }
.radar-bom { color:#15803d; } .radar-ajustes { color:#b45309; } .radar-problemas { color:#b91c1c; }
.radar-criterios { width:100%; border-collapse:collapse; margin-top:.75rem; font-size:.92rem; }
.radar-criterios td { padding:.35rem .5rem; border-top:1px solid rgba(127,127,127,.25); vertical-align:top; }
.radar-criterios td.pts { white-space:nowrap; font-variant-numeric:tabular-nums; font-weight:600; }
.radar-chat { display:flex; flex-direction:column; gap:.4rem; padding:.75rem; border-radius:.75rem;
  background:#efeae2; max-height:34rem; overflow-y:auto; }
.radar-msg { max-width:85%; padding:.45rem .65rem; border-radius:.6rem; color:#111b21;
  box-shadow:0 1px 1px rgba(0,0,0,.08); font-size:.93rem; white-space:pre-wrap; overflow-wrap:anywhere; }
.radar-msg.cliente { align-self:flex-start; background:#ffffff; }
.radar-msg.vendedor { align-self:flex-end; background:#d9fdd3; }
.radar-msg .quem { display:block; font-size:.72rem; font-weight:700; opacity:.7; margin-bottom:.15rem; }
.radar-msg .num { font-weight:400; opacity:.8; }
.radar-tarja { background:#1f2937; color:#f9fafb; border-radius:.25rem; padding:0 .25rem;
  font-family:ui-monospace, SFMono-Regular, Menlo, monospace; font-size:.8em; }
.radar-marca { border-radius:.2rem; padding:0 .1rem; color:#111b21; }
.radar-marca.critico { background:#fecaca; box-shadow:inset 0 -2px #b91c1c; }
.radar-marca.atencao { background:#fde68a; box-shadow:inset 0 -2px #b45309; }
.radar-marca.info { background:#bae6fd; box-shadow:inset 0 -2px #0369a1; }
.radar-alertas { list-style:none; padding:0; margin:0; display:flex; flex-direction:column; gap:.5rem; }
.radar-alertas li { border-left:4px solid #94a3b8; padding:.4rem .6rem; border-radius:.3rem;
  background:rgba(127,127,127,.08); }
.radar-alertas li.critico { border-color:#b91c1c; } .radar-alertas li.atencao { border-color:#b45309; }
.radar-alertas li.info { border-color:#0369a1; }
.radar-alertas .tipo { font-weight:700; } .radar-alertas .onde { opacity:.75; font-size:.85rem; }
.radar-alertas q { display:block; margin-top:.2rem; font-style:italic; }
.radar-selo { display:inline-block; font-size:.72rem; font-weight:700; border-radius:999px;
  padding:.05rem .45rem; margin-right:.35rem; color:#fff; }
.radar-selo.critico { background:#b91c1c; } .radar-selo.atencao { background:#b45309; }
.radar-selo.info { background:#0369a1; }
"""


def _e(text: object) -> str:
    return html.escape(str(text), quote=True)


def score_band(score: int) -> tuple[str, str]:
    """Mesma régua do painel: 80+ bom, 60+ pede ajustes, abaixo disso tem problemas."""
    if score >= 80:
        return "radar-bom", "Bom atendimento"
    if score >= 60:
        return "radar-ajustes", "Pede ajustes"
    return "radar-problemas", "Atendimento com problemas"


def render_score(data: dict[str, Any]) -> str:
    css_class, label = score_band(int(data["score"]))
    rows = "".join(
        f"<tr><td>{_e(c['label'])}{' <em>(estimado)</em>' if c['estimated'] else ''}</td>"
        f"<td class='pts'>{c['points']:g}/{c['maximum']}</td><td>{_e(c['justification'])}</td></tr>"
        for c in data["criteria"]
    )
    layers = ", ".join(data["layers"])
    return (
        f"<div class='radar-nota'><span class='valor {css_class}'>{int(data['score'])}</span>"
        f"<span><span class='faixa {css_class}'>{label}</span><br>"
        f"<small>Playbook <b>{_e(data['playbook'])}</b> · camadas: {_e(layers)} · "
        f"máscara: {_e(', '.join(data['pii_layers']))}</small></span></div>"
        f"<table class='radar-criterios'>{rows}</table>"
    )


def _segments(text: str, pii: list[dict[str, Any]], marks: list[tuple[int, int, str]]) -> str:
    """Texto com tarjas (dado pessoal) e marca-texto (evidência), sem sobrepor tags."""
    kinds: list[str | None] = [None] * len(text)
    for start, end, severity in sorted(marks, key=lambda m: SEVERITY_RANK.get(m[2], 0)):
        for position in range(max(0, start), min(len(text), end)):
            kinds[position] = f"marca:{severity}"
    for span in pii:
        for position in range(max(0, span["start"]), min(len(text), span["end"])):
            kinds[position] = "tarja"
    out: list[str] = []
    cursor = 0
    while cursor < len(text):
        kind = kinds[cursor]
        end = cursor
        while end < len(text) and kinds[end] == kind:
            end += 1
        chunk = _e(text[cursor:end])
        if kind == "tarja":
            out.append(f"<span class='radar-tarja'>{chunk}</span>")
        elif kind is not None:
            severity = kind.split(":", 1)[1]
            out.append(f"<mark class='radar-marca {severity}'>{chunk}</mark>")
        else:
            out.append(chunk)
        cursor = end
    return "".join(out)


def _evidence_marks(data: dict[str, Any]) -> dict[int, list[tuple[int, int, str]]]:
    marks: dict[int, list[tuple[int, int, str]]] = {}
    texts = {m["index"]: m["text"] for m in data["messages"]}
    for alert in data["alerts"]:
        index = alert["message_index"]
        if index is None or index not in texts:
            continue
        evidence = str(alert["evidence"]).rstrip("…").strip()
        text = texts[index]
        start = text.find(evidence) if evidence else -1
        if start < 0:
            start, end = 0, len(text)
        else:
            end = start + len(evidence)
        marks.setdefault(index, []).append((start, end, alert["severity"]))
    return marks


def render_conversation(data: dict[str, Any]) -> str:
    marks = _evidence_marks(data)
    bubbles = []
    for message in data["messages"]:
        kind = " 🎤" if message["kind"] == "audio" else ""
        if message["text"]:
            body = _segments(message["text"], message["pii"], marks.get(message["index"], []))
        elif message["kind"] == "audio":
            body = "<em>áudio sem transcrição (envie o .zip com a mídia)</em>"
        else:
            body = "<em>mídia sem texto</em>"
        bubbles.append(
            f"<div class='radar-msg {_e(message['sender'])}'>"
            f"<span class='quem'>{_e(message['author'])}{kind} "
            f"<span class='num'>#{message['index']}</span></span>{body}</div>"
        )
    return f"<div class='radar-chat'>{''.join(bubbles)}</div>"


def render_alerts(data: dict[str, Any]) -> str:
    alerts = sorted(
        data["alerts"],
        key=lambda a: (-SEVERITY_RANK.get(a["severity"], 0), a["message_index"] or 0),
    )
    if not alerts:
        return "<p>Nenhum alerta nesta conversa.</p>"
    items = []
    for alert in alerts:
        where = (
            f"mensagem #{alert['message_index']}"
            if alert["message_index"] is not None
            else "conversa inteira"
        )
        quote = f"<q>{_e(alert['evidence'])}</q>" if alert["evidence"] else ""
        contested = " · <em>o LLM discordou</em>" if alert.get("contested") else ""
        items.append(
            f"<li class='{_e(alert['severity'])}'>"
            f"<span class='radar-selo {_e(alert['severity'])}'>"
            f"{SEVERITY_LABEL.get(alert['severity'], alert['severity'])}</span>"
            f"<span class='tipo'>{_e(alert['label'])}</span> "
            f"<span class='onde'>· {where} · {_e(', '.join(alert['layers']))}{contested}</span>"
            f"{quote}<div>{_e(alert['explanation'])}</div></li>"
        )
    return f"<ul class='radar-alertas'>{''.join(items)}</ul>"


def render_summary(data: dict[str, Any], llm_note: str = "") -> str:
    """Markdown com resumo, sugestão e pontos fortes e fracos (o que vem do LLM)."""

    def md(text: object) -> str:
        # Texto que veio da análise (mascarado) não pode virar HTML nem marcação.
        return html.escape(str(text), quote=False).replace("*", "\\*").replace("_", "\\_")

    parts: list[str] = []
    if data["summary"]:
        parts += ["### Resumo", md(data["summary"])]
    if data["suggestion"]:
        parts += ["### Próxima mensagem sugerida", f"> {md(data['suggestion'])}"]
    if data["strengths"]:
        parts += ["### Pontos fortes", *(f"- {md(item)}" for item in data["strengths"])]
    if data["improvements"]:
        parts += ["### O que melhorar", *(f"- {md(item)}" for item in data["improvements"])]
    if data["injection_suspected"]:
        parts.append(
            "⚠️ A conversa tem texto que parece uma instrução para a IA. Ele foi tratado como "
            "dado e não muda a nota."
        )
    if data["role_confidence"] != "alta":
        parts.append(
            "ℹ️ Não ficou claro quem é o vendedor. Se os papéis saíram trocados, informe o nome "
            "do vendedor como aparece na conversa."
        )
    if llm_note or not (data["summary"] or data["suggestion"]):
        parts.append(
            llm_note
            or "Resumo e sugestão vêm do LLM, que não foi usado nesta análise. Os alertas e a "
            "nota saíram das regras do playbook e das métricas da conversa."
        )
    return "\n\n".join(parts)
