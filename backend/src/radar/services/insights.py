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
from radar.taxonomy import OBJECTION_TYPES, label_pt

WEEKS = 8


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _reference(db: Session) -> datetime:
    latest = _aware(db.scalar(select(func.max(Conversation.last_message_at))))
    return latest or datetime.now(UTC)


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

    reference = _aware(conversations[0].last_message_at) if conversations else None
    return {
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


def team_insights(db: Session, *, days: int) -> dict[str, Any]:
    """Padrões da equipe no período: objeções e quem as trata melhor, alertas que subiram,
    tempo de resposta e pedidos esquecidos, com frases prontas para a reunião da equipe."""
    from radar.textutil import duration_pt

    reference = _reference(db) + timedelta(seconds=1)
    since = reference - timedelta(days=days)
    previous_since = since - timedelta(days=days)
    current = _period_conversations(db, since, reference)
    previous = _period_conversations(db, previous_since, since)
    ids = [c.id for c in current]
    names = {s.id: s.display_name for s in db.scalars(select(Seller)) if s.id is not None}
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
    if objection_rows:
        top = objection_rows[0]
        well = f" ({top['bem_pct']}% bem respondida)" if top["bem_pct"] else ""
        sentence = (
            f"A objeção mais comum foi {top['label'].lower()}: apareceu em "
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
                f"{unanswered['sem_resposta_pct']}% das objeções de "
                f"{unanswered['label'].lower().removeprefix('objeção: ')} ficaram sem resposta."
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
        "highlights": highlights,
    }
