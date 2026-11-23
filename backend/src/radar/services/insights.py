"""Indicadores do painel: visão geral da empresa e desempenho por vendedor.

O período é contado a partir da atividade mais recente da empresa (não do relógio): uma base
importada de exports antigos continua mostrando a tendência dela.
"""

from __future__ import annotations

import statistics
import uuid
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from radar.db.models import Alert, Analysis, Conversation, Seller
from radar.services.analysis import OPEN_STATUSES
from radar.taxonomy import LOSS_REASON_PT, OBJECTION_TYPES, FunnelStage, SaleResult, label_pt

WEEKS = 8


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _reference(db: Session) -> datetime:
    latest = _aware(db.scalar(select(func.max(Conversation.last_message_at))))
    return latest or datetime.now(UTC)


def latest_activity(db: Session) -> datetime:
    """Fim do período dos indicadores: a última mensagem da empresa (não o relógio)."""
    return _reference(db) + timedelta(seconds=1)


def _week_start(moment: datetime) -> date:
    day = moment.date()
    return day - timedelta(days=day.weekday())


def _weekly(
    conversations: Sequence[Any], reference: datetime, critical: Counter[uuid.UUID]
) -> list[dict[str, Any]]:
    first = _week_start(reference) - timedelta(weeks=WEEKS - 1)
    buckets: dict[date, list[Any]] = {first + timedelta(weeks=i): [] for i in range(WEEKS)}
    for conversation in conversations:
        moment = _aware(conversation.last_message_at)
        if moment is None:
            continue
        week = _week_start(moment)
        if week in buckets:
            buckets[week].append(conversation)
    weekly = []
    for week, items in sorted(buckets.items()):
        scores = [c.score for c in items if c.score is not None]
        weekly.append(
            {
                "week_start": week.isoformat(),
                "conversations": len(items),
                "average_score": round(sum(scores) / len(scores), 1) if scores else None,
                "critical_alerts": sum(critical[c.id] for c in items),
            }
        )
    return weekly


def _critical_by_conversation(db: Session, ids: list[uuid.UUID]) -> Counter[uuid.UUID]:
    if not ids:
        return Counter()
    rows = db.execute(
        select(Alert.conversation_id, func.count())
        .where(
            Alert.conversation_id.in_(ids),
            Alert.severity == "critico",
            Alert.status.in_(OPEN_STATUSES),
        )
        .group_by(Alert.conversation_id)
    )
    return Counter(dict(rows.all()))


#: Só as colunas que os indicadores usam: carregar a conversa inteira (com o vendedor) custava
#: mais de um segundo com algumas centenas de conversas no período.
_SUMMARY_COLUMNS = (
    Conversation.id,
    Conversation.seller_id,
    Conversation.score,
    Conversation.last_message_at,
    Conversation.open_alerts,
    Conversation.outcome,
    Conversation.chance,
)


def _summaries(db: Session, *filters: Any) -> list[Any]:
    return list(
        db.execute(
            select(*_SUMMARY_COLUMNS).where(Conversation.analyzed_at.is_not(None), *filters)
        ).all()
    )


def overview(db: Session, *, days: int) -> dict[str, Any]:
    reference = _reference(db)
    since = reference - timedelta(days=days)
    conversations = _summaries(db, Conversation.last_message_at >= since)
    ids = [c.id for c in conversations]
    critical = _critical_by_conversation(db, ids)
    scores = [c.score for c in conversations if c.score is not None]

    # A tendência cobre sempre as mesmas semanas, qualquer que seja o período escolhido: com
    # "30 dias" o gráfico ficava com as primeiras semanas vazias, como se não tivesse havido conversa.
    trend_start = datetime.combine(
        _week_start(reference) - timedelta(weeks=WEEKS - 1), datetime.min.time(), tzinfo=UTC
    )
    if trend_start < since:
        trend = _summaries(db, Conversation.last_message_at >= trend_start)
        trend_critical = _critical_by_conversation(db, [c.id for c in trend])
    else:
        trend, trend_critical = conversations, critical

    # "Em aberto" é sobre agora: conta os alertas de todas as conversas, não só as do período.
    open_alerts = {"critico": 0, "atencao": 0, "info": 0}
    types: Counter[str] = Counter()
    for severity, alert_type, count in db.execute(
        select(Alert.severity, Alert.type, func.count())
        .where(Alert.status.in_(OPEN_STATUSES))
        .group_by(Alert.severity, Alert.type)
    ):
        open_alerts[severity] = open_alerts.get(severity, 0) + count
        types[alert_type] += count

    by_seller: dict[uuid.UUID, list[Any]] = defaultdict(list)
    for conversation in conversations:
        if conversation.seller_id is not None:
            by_seller[conversation.seller_id].append(conversation)
    seller_rows = (
        {s.id: s for s in db.scalars(select(Seller).where(Seller.id.in_(list(by_seller))))}
        if by_seller
        else {}
    )
    sellers = []
    for seller_id, items in by_seller.items():
        seller = seller_rows.get(seller_id)
        seller_scores = [c.score for c in items if c.score is not None]
        sellers.append(
            {
                "seller_id": seller_id,
                "name": seller.display_name if seller else "Vendedor removido",
                "conversations": len(items),
                "average_score": round(sum(seller_scores) / len(seller_scores), 1)
                if seller_scores
                else None,
                "open_alerts": sum(c.open_alerts for c in items),
                "critical_alerts": sum(critical[c.id] for c in items),
            }
        )
    sellers.sort(key=lambda s: (s["average_score"] is None, s["average_score"] or 0))

    return {
        "period_days": days,
        "reference_date": reference.date().isoformat(),
        "conversations_analyzed": len(conversations),
        "average_score": round(sum(scores) / len(scores), 1) if scores else None,
        "open_alerts": open_alerts,
        "weekly": _weekly(trend, reference, trend_critical),
        "sellers": sellers,
        "alert_types": [
            {"type": t, "label": label_pt(t), "count": n} for t, n in types.most_common(8)
        ],
    }


def seller_performance(db: Session, seller: Seller) -> dict[str, Any]:
    conversations = list(
        db.scalars(
            select(Conversation)
            .where(Conversation.seller_id == seller.id, Conversation.analyzed_at.is_not(None))
            .order_by(Conversation.last_message_at.desc().nulls_last())
        )
    )
    ids = [c.id for c in conversations]
    scores = [c.score for c in conversations if c.score is not None]
    critical = _critical_by_conversation(db, ids)

    alert_types: Counter[str] = Counter()
    if ids:
        for alert_type, count in db.execute(
            select(Alert.type, func.count())
            .where(Alert.conversation_id.in_(ids), Alert.status.in_(OPEN_STATUSES))
            .group_by(Alert.type)
        ):
            alert_types[alert_type] = count

    analyses = (
        list(
            db.scalars(
                select(Analysis).where(
                    Analysis.conversation_id.in_(ids), Analysis.is_current.is_(True)
                )
            )
        )
        if ids
        else []
    )
    objections: dict[str, Counter[str]] = {t: Counter() for t in OBJECTION_TYPES}
    criteria: dict[str, list[float]] = defaultdict(list)
    criteria_meta: dict[str, tuple[str, int]] = {}
    improvements: Counter[str] = Counter()
    for analysis in analyses:
        for item in (analysis.details or {}).get("objections", []):
            if item.get("type") in objections:
                objections[item["type"]][item.get("handling", "parcial")] += 1
        for criterion in analysis.criteria or []:
            criteria[criterion["id"]].append(float(criterion["points"]))
            criteria_meta[criterion["id"]] = (criterion["label"], int(criterion["maximum"]))
        improvements.update((analysis.details or {}).get("improvements", []))

    won = [c for c in conversations if c.outcome is SaleResult.GANHA]
    lost = [c for c in conversations if c.outcome is SaleResult.PERDIDA]
    reference = _aware(conversations[0].last_message_at) if conversations else None
    return {
        "sales": {
            "won": len(won),
            "lost": len(lost),
            "win_rate": _rate(len(won), len(lost)),
            "won_value": _money(c.outcome_value_cents for c in won),
            "open_high": sum(1 for c in conversations if c.outcome is None and c.chance == "alta"),
        },
        "seller": {"id": seller.id, "display_name": seller.display_name},
        "conversations": len(conversations),
        "average_score": round(sum(scores) / len(scores), 1) if scores else None,
        "weekly": _weekly(conversations, reference or datetime.now(UTC), critical),
        "alerts_by_type": [
            {"type": t, "label": label_pt(t), "count": n} for t, n in alert_types.most_common()
        ],
        "objections": [
            {
                "type": t,
                "label": label_pt(t),
                "total": sum(c.values()),
                **{h: c.get(h, 0) for h in ("bem", "parcial", "mal", "sem_resposta")},
            }
            for t, c in objections.items()
            if sum(c.values())
        ],
        "criteria": [
            {
                "id": key,
                "label": criteria_meta[key][0],
                "average_points": round(sum(v) / len(v), 1),
                "maximum": criteria_meta[key][1],
            }
            for key, v in criteria.items()
        ],
        "improvements": [text for text, _ in improvements.most_common(5)],
        "recent": conversations[:10],
    }


# ---------------------------------------------------------------- insights da equipe
_HANDLINGS = ("bem", "parcial", "mal", "sem_resposta")
#: Ocorrências mínimas para comparar vendedores numa objeção (menos que isso é acaso).
_MIN_OBJECTIONS = 3


def _period_conversations(db: Session, start: datetime, end: datetime) -> list[Any]:
    return _summaries(db, Conversation.last_message_at >= start, Conversation.last_message_at < end)


def _alert_counts(db: Session, ids: list[uuid.UUID]) -> Counter[str]:
    if not ids:
        return Counter()
    rows = db.execute(
        select(Alert.type, func.count())
        .where(Alert.conversation_id.in_(ids), Alert.status != "falso_positivo")
        .group_by(Alert.type)
    )
    return Counter(dict(rows.all()))


def _pct(part: float, whole: float) -> int:
    return round(100 * part / whole) if whole else 0


def _objection_name(label: str) -> str:
    """ "Objeção de preço" → "de preço"; 'Objeção "vou pensar"' → '"vou pensar"'."""
    return label.removeprefix("Objeção ").removeprefix("objeção ")


def _rate(won: int, lost: int) -> int | None:
    """Taxa de fechamento: ganhas sobre as vendas com resultado (``None`` sem nenhuma)."""
    return _pct(won, won + lost) if won + lost else None


def _money(values: Any) -> float | None:
    cents = [v for v in values if v is not None]
    return round(sum(cents) / 100, 2) if cents else None


# ---------------------------------------------------------------- vendas (resultado marcado)
#: Vendas mínimas de cada lado para comparar o que aparece nas perdidas e nas ganhas.
_MIN_OUTCOMES = 3
#: Diferença mínima (pontos percentuais) para dizer que algo "aparece mais nas perdidas".
_MIN_GAP = 15
_STAGE_PT = {
    "primeiro_contato": "Primeiro contato",
    "qualificacao": "Qualificação",
    "apresentacao": "Apresentação",
    "proposta": "Proposta",
    "negociacao": "Negociação",
    "fechamento": "Fechamento",
    "pos_venda": "Pós-venda",
}


def _outcome_rows(db: Session, start: datetime, end: datetime) -> list[Any]:
    return list(
        db.execute(
            select(
                Conversation.id,
                Conversation.seller_id,
                Conversation.outcome,
                Conversation.outcome_value_cents,
                Conversation.outcome_reason,
            ).where(
                Conversation.outcome.is_not(None),
                Conversation.outcome_at >= start,
                Conversation.outcome_at < end,
            )
        ).all()
    )


def _patterns_by_conversation(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, set[str]]:
    """Tipos de alerta (menos falso positivo) e de objeção de cada conversa."""
    found: dict[uuid.UUID, set[str]] = defaultdict(set)
    if not ids:
        return found
    for conversation_id, alert_type in db.execute(
        select(Alert.conversation_id, Alert.type).where(
            Alert.conversation_id.in_(ids), Alert.status != "falso_positivo"
        )
    ):
        found[conversation_id].add(alert_type)
    for conversation_id, objections in db.execute(
        select(Analysis.conversation_id, Analysis.details["objections"]).where(
            Analysis.conversation_id.in_(ids), Analysis.is_current.is_(True)
        )
    ):
        found[conversation_id].update(
            item.get("type") for item in objections or [] if item.get("type") in OBJECTION_TYPES
        )
    return found


def sales_insights(
    db: Session,
    *,
    since: datetime,
    reference: datetime,
    previous_since: datetime,
    current: Sequence[Any],
    names: dict[uuid.UUID, str],
) -> dict[str, Any]:
    """Resultado das vendas no período (pela data do resultado), o que aparece mais nas
    perdidas, os motivos de perda e o funil das vendas em aberto."""
    rows = _outcome_rows(db, since, reference)
    before = _outcome_rows(db, previous_since, since)
    won = [r for r in rows if r.outcome is SaleResult.GANHA]
    lost = [r for r in rows if r.outcome is SaleResult.PERDIDA]
    won_before = sum(1 for r in before if r.outcome is SaleResult.GANHA)

    by_seller: dict[uuid.UUID, Counter[str]] = defaultdict(Counter)
    value_by_seller: dict[uuid.UUID, list[int]] = defaultdict(list)
    for row in rows:
        if row.seller_id is None:
            continue
        by_seller[row.seller_id][row.outcome.value] += 1
        if row.outcome is SaleResult.GANHA and row.outcome_value_cents is not None:
            value_by_seller[row.seller_id].append(row.outcome_value_cents)

    # Vendas em aberto: conversas do período sem resultado, pela etapa e pela chance.
    open_ids = [c.id for c in current if c.outcome is None]
    stages: dict[uuid.UUID, str | None] = (
        dict(
            db.execute(
                select(Analysis.conversation_id, Analysis.stage).where(
                    Analysis.conversation_id.in_(open_ids), Analysis.is_current.is_(True)
                )
            ).all()
        )
        if open_ids
        else {}
    )
    chance_of = {c.id: c.chance for c in current}
    open_high: Counter[uuid.UUID] = Counter()
    funnel: dict[str, Counter[str]] = defaultdict(Counter)
    for conversation in current:
        if conversation.outcome is not None:
            continue
        stage = stages.get(conversation.id) or "sem_etapa"
        funnel[stage]["open"] += 1
        funnel[stage][chance_of.get(conversation.id) or "sem_chance"] += 1
        if conversation.chance == "alta" and conversation.seller_id is not None:
            open_high[conversation.seller_id] += 1
    order = [s.value for s in FunnelStage] + ["sem_etapa"]
    funnel_rows = [
        {
            "stage": stage,
            "label": _STAGE_PT.get(stage, "Sem etapa (análise sem LLM)"),
            "open": funnel[stage]["open"],
            "alta": funnel[stage]["alta"],
            "media": funnel[stage]["media"],
            "baixa": funnel[stage]["baixa"],
        }
        for stage in order
        if funnel[stage]["open"]
    ]

    seller_rows: list[dict[str, Any]] = [
        {
            "seller_id": seller_id,
            "name": names.get(seller_id, "Vendedor removido"),
            "won": counts["ganha"],
            "lost": counts["perdida"],
            "win_rate": _rate(counts["ganha"], counts["perdida"]),
            "won_value": _money(value_by_seller.get(seller_id, [])),
            "open_high": open_high[seller_id],
        }
        for seller_id, counts in by_seller.items()
    ]
    for seller_id, count in open_high.items():
        if seller_id not in by_seller:
            seller_rows.append(
                {
                    "seller_id": seller_id,
                    "name": names.get(seller_id, "Vendedor removido"),
                    "won": 0,
                    "lost": 0,
                    "win_rate": None,
                    "won_value": None,
                    "open_high": count,
                }
            )

    def rank(row: dict[str, Any]) -> tuple[int, str]:
        rate = row["win_rate"]
        return (-(rate if rate is not None else -1), str(row["name"]))

    seller_rows.sort(key=rank)

    reasons = Counter(r.outcome_reason for r in lost if r.outcome_reason)
    reason_rows = [
        {"reason": reason, "label": LOSS_REASON_PT.get(reason, reason), "count": count}
        for reason, count in reasons.most_common()
    ]

    comparison: list[dict[str, Any]] = []
    if len(won) >= _MIN_OUTCOMES and len(lost) >= _MIN_OUTCOMES:
        patterns = _patterns_by_conversation(db, [r.id for r in rows])
        kinds = {k for found in patterns.values() for k in found}
        for kind in kinds:
            in_lost = sum(1 for r in lost if kind in patterns.get(r.id, set()))
            in_won = sum(1 for r in won if kind in patterns.get(r.id, set()))
            lost_pct, won_pct = _pct(in_lost, len(lost)), _pct(in_won, len(won))
            if in_lost >= 2 and lost_pct - won_pct >= _MIN_GAP:
                comparison.append(
                    {
                        "type": kind,
                        "label": label_pt(kind),
                        "lost": in_lost,
                        "won": in_won,
                        "lost_pct": lost_pct,
                        "won_pct": won_pct,
                    }
                )
        comparison.sort(key=lambda r: (-(r["lost_pct"] - r["won_pct"]), r["label"]))

    return {
        "won": len(won),
        "lost": len(lost),
        "win_rate": _rate(len(won), len(lost)),
        "previous_win_rate": _rate(won_before, len(before) - won_before),
        "won_value": _money(r.outcome_value_cents for r in won),
        "open": len(open_ids),
        "open_high": sum(1 for c in current if c.outcome is None and c.chance == "alta"),
        "pending_suggestions": int(
            db.scalar(
                select(func.count())
                .select_from(Conversation)
                .where(Conversation.outcome_suggestion.is_not(None))
            )
            or 0
        ),
        "funnel": funnel_rows,
        "sellers": seller_rows,
        "loss_reasons": reason_rows,
        "lost_vs_won": comparison[:6],
    }


def team_insights(
    db: Session, *, days: int, until: datetime | None = None, pending_highlight: bool = True
) -> dict[str, Any]:
    """Padrões da equipe no período: objeções e quem as trata melhor, alertas que subiram,
    tempo de resposta e pedidos esquecidos, com frases prontas para a reunião da equipe.

    Sem ``until``, o período termina na atividade mais recente da empresa (o painel); com ele,
    termina ali (o resumo semanal fecha a semana no domingo e põe os resultados para confirmar
    na lista do que fazer, por isso pede ``pending_highlight=False``)."""
    from radar.textutil import duration_pt

    reference = until if until is not None else _reference(db) + timedelta(seconds=1)
    since = reference - timedelta(days=days)
    previous_since = since - timedelta(days=days)
    current = _period_conversations(db, since, reference)
    previous = _period_conversations(db, previous_since, since)
    ids = [c.id for c in current]
    names = {s.id: s.display_name for s in db.scalars(select(Seller)) if s.id is not None}
    sales = sales_insights(
        db,
        since=since,
        reference=reference,
        previous_since=previous_since,
        current=current,
        names=names,
    )
    by_conversation = {c.id: c for c in current}

    # Só os pedaços do JSON da análise que os insights usam (o resto tem um rótulo por mensagem).
    analyses = (
        db.execute(
            select(
                Analysis.conversation_id,
                Analysis.details["objections"],
                Analysis.details["metrics"],
                Analysis.details["requests"],
            ).where(Analysis.conversation_id.in_(ids), Analysis.is_current.is_(True))
        ).all()
        if ids
        else []
    )
    objections: dict[str, Counter[str]] = defaultdict(Counter)
    by_seller: dict[str, dict[uuid.UUID, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))
    conversations_with: Counter[str] = Counter()
    replies: dict[uuid.UUID, list[float]] = defaultdict(list)
    requests_total: Counter[uuid.UUID] = Counter()
    requests_open: Counter[uuid.UUID] = Counter()
    for conversation_id, found_objections, metrics, found_requests in analyses:
        conversation = by_conversation.get(conversation_id)
        seller_id = conversation.seller_id if conversation else None
        seen: set[str] = set()
        for item in found_objections or []:
            kind, handling = item.get("type"), item.get("handling", "parcial")
            if kind not in OBJECTION_TYPES or handling not in _HANDLINGS:
                continue
            objections[kind][handling] += 1
            seen.add(kind)
            if seller_id is not None:
                by_seller[kind][seller_id][handling] += 1
        conversations_with.update(seen)
        median = (metrics or {}).get("median_reply_minutes")
        if seller_id is not None and median is not None:
            replies[seller_id].append(float(median))
        for request in found_requests or []:
            if seller_id is None:
                continue
            requests_total[seller_id] += 1
            if not request.get("answered"):
                requests_open[seller_id] += 1

    def quality(counts: Counter[str]) -> float:
        # Resposta adequada: "bem" vale 1, "parcial" meio; "mal" e "sem resposta", zero.
        total = sum(counts.values())
        return (counts["bem"] + 0.5 * counts["parcial"]) / total if total else 0.0

    objection_rows: list[dict[str, Any]] = []
    for kind, counts in sorted(objections.items(), key=lambda kv: -sum(kv[1].values())):
        total = sum(counts.values())
        team_quality = quality(counts)
        ranked = [
            (sid, quality(c), sum(c.values()))
            for sid, c in by_seller[kind].items()
            if sum(c.values()) >= _MIN_OBJECTIONS
        ]
        ranked.sort(key=lambda item: (-item[1], -item[2]))
        # Só aponta quem se sai melhor quando a diferença é clara (e não é empate no zero).
        standout = (
            ranked[0]
            if len(ranked) >= 2 and ranked[0][1] > 0 and ranked[0][1] >= team_quality + 0.1
            else None
        )
        objection_rows.append(
            {
                "type": kind,
                "label": label_pt(kind),
                "total": total,
                "conversations": conversations_with[kind],
                "share_of_conversations": _pct(conversations_with[kind], len(current)),
                **{f"{h}_pct": _pct(counts[h], total) for h in _HANDLINGS},
                "answered_pct": _pct(counts["bem"] + counts["parcial"], total),
                "quality_pct": round(100 * team_quality),
                "best_seller": names.get(standout[0]) if standout else None,
                "best_seller_pct": round(100 * standout[1]) if standout else None,
            }
        )

    now_alerts = _alert_counts(db, ids)
    before_alerts = _alert_counts(db, [c.id for c in previous])
    alert_rows: list[dict[str, Any]] = [
        {
            "type": kind,
            "label": label_pt(kind),
            "current": now_alerts[kind],
            "previous": before_alerts[kind],
            "change": now_alerts[kind] - before_alerts[kind],
        }
        for kind in sorted(set(now_alerts) | set(before_alerts), key=lambda k: -now_alerts[k])
    ]

    team_replies = [m for values in replies.values() for m in values]
    team_median = statistics.median(team_replies) if team_replies else None
    seller_rows: list[dict[str, Any]] = []
    for seller_id in sorted(set(replies) | set(requests_total), key=lambda s: names.get(s, "")):
        values = replies.get(seller_id, [])
        seller_rows.append(
            {
                "seller_id": seller_id,
                "name": names.get(seller_id, "Vendedor removido"),
                "median_reply_minutes": round(statistics.median(values), 1) if values else None,
                "requests": requests_total[seller_id],
                "requests_unanswered": requests_open[seller_id],
            }
        )

    highlights: list[str] = []
    decided = sales["won"] + sales["lost"]
    if decided:
        sentence = (
            f"A equipe fechou {sales['won']} de {decided} vendas com resultado marcado "
            f"({sales['win_rate']}%)"
        )
        if sales["previous_win_rate"] is not None:
            sentence += f"; no período anterior, {sales['previous_win_rate']}%"
        highlights.append(sentence + ".")
    if sales["lost_vs_won"]:
        top = sales["lost_vs_won"][0]
        highlights.append(
            f"{top['label']} apareceu em {top['lost_pct']}% das vendas perdidas e em "
            f"{top['won_pct']}% das ganhas: vale olhar como a equipe lida com isso."
        )
    if sales["pending_suggestions"] and pending_highlight:
        count = sales["pending_suggestions"]
        highlights.append(
            f"{count} {'conversa indica' if count == 1 else 'conversas indicam'} venda fechada "
            "ou perdida e espera confirmação na lista de conversas."
        )
    if objection_rows:
        top = objection_rows[0]
        well = f" ({top['bem_pct']}% bem respondida)" if top["bem_pct"] else ""
        sentence = (
            f"A objeção mais comum foi a {_objection_name(top['label'])}: apareceu em "
            f"{top['conversations']} de {len(current)} conversas e teve resposta em "
            f"{top['answered_pct']}% das vezes{well}."
        )
        if top["best_seller"]:
            sentence += (
                f" {top['best_seller']} se sai melhor nela ({top['best_seller_pct']}% de "
                f"respostas adequadas, contra {top['quality_pct']}% da equipe): vale usar as "
                "respostas dessa pessoa como exemplo."
            )
        highlights.append(sentence)
        unanswered = max(objection_rows, key=lambda r: r["sem_resposta_pct"] * r["total"])
        if unanswered["sem_resposta_pct"] >= 20:
            highlights.append(
                f"{unanswered['sem_resposta_pct']}% das objeções "
                f"{_objection_name(unanswered['label'])} ficaram sem resposta."
            )
    rising = [row for row in alert_rows if row["change"] > 0 and row["current"] >= 2]
    if rising:
        row = max(rising, key=lambda r: r["change"])
        highlights.append(
            f"{row['label']} subiu de {row['previous']} para {row['current']} em relação aos "
            f"{days} dias anteriores."
        )
    if team_median is not None:
        slow = [r for r in seller_rows if r["median_reply_minutes"] is not None]
        if len(slow) >= 2:
            worst = max(slow, key=lambda r: r["median_reply_minutes"])
            if (
                worst["median_reply_minutes"] > 1.5 * team_median
                and worst["median_reply_minutes"] > 15
            ):
                highlights.append(
                    f"{worst['name']} leva {duration_pt(worst['median_reply_minutes'])} úteis "
                    f"para responder, na mediana; a equipe, {duration_pt(team_median)}."
                )
    forgotten = sum(requests_open.values())
    if forgotten:
        worst_id = max(requests_open, key=lambda s: requests_open[s])
        highlights.append(
            f"{forgotten} pedidos de clientes (simulação, proposta, documento) ficaram sem "
            f"resposta; {requests_open[worst_id]} são de {names.get(worst_id, 'um vendedor removido')}."
        )

    return {
        "period_days": days,
        "reference_date": (reference - timedelta(seconds=1)).date().isoformat(),
        "conversations": len(current),
        "previous_conversations": len(previous),
        "objections": objection_rows,
        "alerts": alert_rows,
        "sellers": seller_rows,
        "team_median_reply_minutes": round(team_median, 1) if team_median is not None else None,
        "sales": sales,
        "highlights": highlights,
    }
