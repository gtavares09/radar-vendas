"""Relatórios em PDF (ReportLab, puro Python): da equipe e de cada vendedor.

Feitos para a reunião semanal: o resumo do período numa frase, a nota por semana em gráfico, a
equipe da pior para a melhor nota, os alertas e objeções que mais aparecem e as frases dos
insights. Só números, rótulos, pseudônimos e texto mascarado: nenhum dado pessoal em claro.
"""

from __future__ import annotations

import io
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from xml.sax.saxutils import escape

from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.shapes import Drawing, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    Flowable,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from radar.textutil import duration_pt, plural

INK = colors.HexColor("#14161c")
MUTED = colors.HexColor("#5b6170")
LINE = colors.HexColor("#d9dce3")
SIGNAL = colors.HexColor("#1f9d55")
CRITICAL = colors.HexColor("#b91c1c")

_styles = getSampleStyleSheet()
TITLE = ParagraphStyle(
    "titulo", parent=_styles["Title"], fontSize=20, leading=24, textColor=INK, alignment=0
)
H2 = ParagraphStyle(
    "secao", parent=_styles["Heading2"], fontSize=13, leading=16, textColor=INK, spaceBefore=12
)
BODY = ParagraphStyle("texto", parent=_styles["BodyText"], fontSize=10, leading=14, textColor=INK)
SMALL = ParagraphStyle("pequeno", parent=BODY, fontSize=8, leading=11, textColor=MUTED)
CELL = ParagraphStyle("celula", parent=BODY, fontSize=9, leading=12)


def _p(text: object, style: ParagraphStyle = BODY) -> Paragraph:
    return Paragraph(escape(str(text)), style)


def _score(value: float | None) -> str:
    return "—" if value is None else f"{value:.0f}"


def _table(
    header: Sequence[str], rows: Sequence[Sequence[object]], widths: Sequence[float]
) -> Table:
    data = [[_p(h, SMALL) for h in header]] + [[_p(v, CELL) for v in row] for row in rows]
    table = Table(data, colWidths=list(widths), repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, INK),
                ("LINEBELOW", (0, 1), (-1, -1), 0.3, LINE),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    return table


def weekly_chart(weekly: Sequence[dict[str, Any]], width: float = 16 * cm) -> Drawing:
    """Nota média por semana (barras); semana sem conversa fica vazia."""
    height = 5 * cm
    drawing = Drawing(width, height)
    chart = VerticalBarChart()
    chart.x, chart.y = round(1.2 * cm), round(0.9 * cm)
    chart.width, chart.height = round(width - 1.6 * cm), round(height - 1.4 * cm)
    chart.data = [[float(w["average_score"] or 0) for w in weekly]]
    chart.categoryAxis.categoryNames = [
        datetime.fromisoformat(str(w["week_start"])).strftime("%d/%m") for w in weekly
    ]
    chart.categoryAxis.labels.fontSize = 7
    chart.valueAxis.valueMin, chart.valueAxis.valueMax, chart.valueAxis.valueStep = 0, 100, 20
    chart.valueAxis.labels.fontSize = 7
    chart.bars[0].fillColor = SIGNAL
    chart.bars[0].strokeColor = None
    for index, week in enumerate(weekly):
        if week.get("critical_alerts"):
            chart.bars[(0, index)].fillColor = CRITICAL
    drawing.add(chart)
    drawing.add(
        String(
            1.2 * cm,
            height - 0.35 * cm,
            "Nota média por semana (vermelho: semana com alerta crítico em aberto)",
            fontSize=7,
            fillColor=MUTED,
        )
    )
    return drawing


def _document(title: str, subtitle: str, story: list[Flowable], generated_at: datetime) -> bytes:
    buffer = io.BytesIO()
    footer = f"Radar de Vendas · gerado em {generated_at:%d/%m/%Y %H:%M} · só texto mascarado e pseudônimos"

    def decorate(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(MUTED)
        canvas.drawString(2 * cm, 1.2 * cm, footer)
        canvas.drawRightString(A4[0] - 2 * cm, 1.2 * cm, f"página {doc.page}")
        canvas.restoreState()

    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
        topMargin=1.8 * cm,
        bottomMargin=2 * cm,
        title=title,
        author="Radar de Vendas",
    )
    document.build(
        [_p(title, TITLE), _p(subtitle, SMALL), Spacer(1, 0.4 * cm), *story],
        onFirstPage=decorate,
        onLaterPages=decorate,
    )
    return buffer.getvalue()


def team_pdf(
    *,
    tenant_name: str,
    overview: dict[str, Any],
    insights: dict[str, Any],
    generated_at: datetime,
) -> bytes:
    days = overview["period_days"]
    reference = datetime.fromisoformat(str(overview["reference_date"]))
    open_alerts = overview["open_alerts"]
    story: list[Flowable] = [
        _p(
            f"Nos {days} dias até {reference:%d/%m/%Y}, o Radar analisou "
            f"{plural(overview['conversations_analyzed'], 'conversa', 'conversas')}, com nota média "
            f"{_score(overview['average_score'])}. Em aberto: "
            f"{plural(open_alerts.get('critico', 0), 'alerta crítico', 'alertas críticos')} e "
            f"{plural(open_alerts.get('atencao', 0), 'de atenção', 'de atenção')}."
        ),
        Spacer(1, 0.3 * cm),
        weekly_chart(overview["weekly"]),
    ]
    if insights["highlights"]:
        story.append(_p("O que chamou a atenção", H2))
        story += [_p(f"• {line}") for line in insights["highlights"]]
    if overview["sellers"]:
        story.append(_p("Equipe (da pior para a melhor nota)", H2))
        story.append(
            _table(
                ["Vendedor", "Conversas", "Nota média", "Alertas abertos", "Críticos"],
                [
                    [
                        s["name"],
                        s["conversations"],
                        _score(s["average_score"]),
                        s["open_alerts"],
                        s["critical_alerts"],
                    ]
                    for s in overview["sellers"]
                ],
                [6 * cm, 2.4 * cm, 2.4 * cm, 2.8 * cm, 2.2 * cm],
            )
        )
    if insights["objections"]:
        story.append(_p("Objeções", H2))
        story.append(
            _table(
                ["Objeção", "Vezes", "Respondida", "Sem resposta", "Quem se sai melhor"],
                [
                    [
                        o["label"],
                        o["total"],
                        f"{o['answered_pct']}%",
                        f"{o['sem_resposta_pct']}%",
                        f"{o['best_seller']} ({o['best_seller_pct']}%)"
                        if o["best_seller"]
                        else "—",
                    ]
                    for o in insights["objections"]
                ],
                [5 * cm, 1.6 * cm, 2.4 * cm, 2.4 * cm, 4.4 * cm],
            )
        )
    if insights["alerts"]:
        story.append(_p("Alertas no período (fora os falsos positivos)", H2))
        story.append(
            _table(
                ["Tipo", "Agora", "Período anterior", "Variação"],
                [
                    [a["label"], a["current"], a["previous"], f"{a['change']:+d}"]
                    for a in insights["alerts"][:10]
                ],
                [7.4 * cm, 2.4 * cm, 3.4 * cm, 2.6 * cm],
            )
        )
    slow = [s for s in insights["sellers"] if s["median_reply_minutes"] is not None]
    if slow:
        story.append(
            KeepTogether(
                [
                    _p("Tempo de resposta e pedidos", H2),
                    _table(
                        ["Vendedor", "Mediana para responder", "Pedidos", "Sem resposta"],
                        [
                            [
                                s["name"],
                                duration_pt(s["median_reply_minutes"])
                                if s["median_reply_minutes"] is not None
                                else "—",
                                s["requests"],
                                s["requests_unanswered"],
                            ]
                            for s in insights["sellers"]
                        ],
                        [6 * cm, 4 * cm, 2.6 * cm, 3.2 * cm],
                    ),
                ]
            )
        )
    return _document(
        f"Relatório da equipe — {tenant_name}",
        f"Últimos {days} dias até {reference:%d/%m/%Y}",
        story,
        generated_at,
    )


def seller_pdf(
    *,
    tenant_name: str,
    performance: dict[str, Any],
    notes: Sequence[dict[str, Any]],
    generated_at: datetime,
) -> bytes:
    seller = performance["seller"]
    name = seller["display_name"] if isinstance(seller, dict) else seller.display_name
    story: list[Flowable] = [
        _p(
            f"{plural(performance['conversations'], 'conversa analisada', 'conversas analisadas')}, "
            f"nota média {_score(performance['average_score'])}."
        ),
        Spacer(1, 0.3 * cm),
        weekly_chart(performance["weekly"]),
    ]
    if performance["criteria"]:
        story.append(_p("Critérios da nota (média)", H2))
        story.append(
            _table(
                ["Critério", "Pontos", "Máximo"],
                [
                    [c["label"], f"{c['average_points']:g}", c["maximum"]]
                    for c in performance["criteria"]
                ],
                [9 * cm, 3 * cm, 3 * cm],
            )
        )
    if performance["improvements"]:
        story.append(_p("Pontos a melhorar que mais se repetem", H2))
        story += [_p(f"• {item}") for item in performance["improvements"]]
    if performance["objections"]:
        story.append(_p("Objeções", H2))
        story.append(
            _table(
                ["Objeção", "Vezes", "Bem", "Parcial", "Mal", "Sem resposta"],
                [
                    [o["label"], o["total"], o["bem"], o["parcial"], o["mal"], o["sem_resposta"]]
                    for o in performance["objections"]
                ],
                [5.6 * cm, 1.8 * cm, 1.8 * cm, 2 * cm, 1.8 * cm, 2.6 * cm],
            )
        )
    if performance["alerts_by_type"]:
        story.append(_p("Alertas em aberto", H2))
        story.append(
            _table(
                ["Tipo", "Quantidade"],
                [[a["label"], a["count"]] for a in performance["alerts_by_type"]],
                [12 * cm, 3 * cm],
            )
        )
    if notes:
        story.append(_p("Feedback da gestão", H2))
        story += [
            _p(f"• {note['created_at']:%d/%m} — {note['author_name']}: {note['text']}")
            for note in notes
        ]
    return _document(f"Desempenho de {name}", tenant_name, story, generated_at)
