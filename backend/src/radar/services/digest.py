"""Resumo da semana para a gestão, por e-mail e Telegram.

Toda segunda às 8h (no fuso da empresa), cada canal com ``weekly_digest`` recebe o resumo da
semana que acabou, de segunda a domingo: os destaques dos insights, os números de vendas e de
atendimento e o que pede ação agora (alertas críticos em aberto, clientes esperando resposta,
vendas com chance alta paradas e resultados para confirmar), com os links do painel.

Como os avisos de alerta, só vai texto mascarado e o pseudônimo do cliente; cada frase passa pela
trava :func:`radar.services.webhooks.safe_text`. Semana sem nenhum movimento não gera e-mail.
"""

from __future__ import annotations

import statistics
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from radar.config import Settings, get_settings
from radar.db.models import Alert, Conversation, NotificationChannel, Seller, Tenant
from radar.db.session import session_scope
from radar.logs import get_logger
from radar.services.analysis import OPEN_STATUSES
from radar.services.ingestion import tenant_timezone
from radar.services.insights import _period_conversations, team_insights
from radar.services.notifications import Notice, NotificationError, send
from radar.services.webhooks import conversation_url, safe_text
from radar.taxonomy import label_pt
from radar.textutil import duration_pt, plural

log = get_logger(__name__)

#: Segunda-feira, 8h no fuso da empresa.
SEND_WEEKDAY = 0
SEND_AT = time(8, 0)
#: Venda com chance alta sem mensagem há mais que isto entra em "para agir".
STALLED_AFTER = timedelta(days=2)
#: Venda parada há mais que isto já não é "chance alta" de verdade: fica de fora da lista.
STALLED_LIMIT = timedelta(days=30)
#: Itens por lista (o Telegram corta mensagens com mais de 4096 caracteres).
MAX_ITEMS = 3
MAX_CHARS = 3800


@dataclass(frozen=True, slots=True)
class Week:
    """A semana do resumo: de segunda 0h a segunda 0h, no fuso da empresa (em UTC)."""

    start: datetime
    end: datetime
    zone: ZoneInfo

    @property
    def label(self) -> str:
        first = self.start.astimezone(self.zone)
        last = (self.end - timedelta(seconds=1)).astimezone(self.zone)
        return f"{first:%d/%m} a {last:%d/%m}"


def last_week(now: datetime, zone: ZoneInfo) -> Week:
    """A semana completa mais recente (a que terminou na última segunda, 0h)."""
    local = now.astimezone(zone)
    monday = local.date() - timedelta(days=local.weekday())
    end = datetime.combine(monday, time(), tzinfo=zone).astimezone(UTC)
    return Week(start=end - timedelta(days=7), end=end, zone=zone)


def send_moment(now: datetime, zone: ZoneInfo) -> datetime:
    """Segunda desta semana às 8h no fuso da empresa (em UTC)."""
    local = now.astimezone(zone)
    monday = local.date() - timedelta(days=local.weekday() - SEND_WEEKDAY)
    return datetime.combine(monday, SEND_AT, tzinfo=zone).astimezone(UTC)


def panel_url(path: str, settings: Settings) -> str:
    return f"{settings.public_base_url.rstrip('/')}/{path.lstrip('/')}"


def _aware(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment


def _average(scores: list[int]) -> int | None:
    return round(statistics.fmean(scores)) if scores else None


def _week_numbers(db: Session, week: Week) -> dict[str, Any]:
    current = _period_conversations(db, week.start, week.end)
    previous = _period_conversations(db, week.start - timedelta(days=7), week.start)
    by_seller: dict[uuid.UUID, list[int]] = defaultdict(list)
    for row in current:
        if row.seller_id is not None and row.score is not None:
            by_seller[row.seller_id].append(row.score)
    names = {s.id: s.display_name for s in db.scalars(select(Seller))}
    ranked = sorted(
        (
            (names.get(seller_id, "Vendedor removido"), _average(scores) or 0, len(scores))
            for seller_id, scores in by_seller.items()
            if len(scores) >= 2
        ),
        key=lambda item: (-item[1], item[0]),
    )
    return {
        "conversations": len(current),
        "average": _average([r.score for r in current if r.score is not None]),
        "previous_average": _average([r.score for r in previous if r.score is not None]),
        "best": ranked[0] if len(ranked) >= 2 else None,
        "worst": ranked[-1] if len(ranked) >= 2 and ranked[-1][1] < ranked[0][1] else None,
    }


def _actions(db: Session, now: datetime, settings: Settings) -> dict[str, Any]:
    critical = list(
        db.scalars(
            select(Alert)
            .where(Alert.severity == "critico", Alert.status.in_(OPEN_STATUSES))
            .order_by(Alert.created_at.desc())
        )
    )
    waiting = db.scalar(
        select(func.count())
        .select_from(Alert)
        .where(Alert.type == "cliente_sem_resposta", Alert.status.in_(OPEN_STATUSES))
    )
    stalled = list(
        db.scalars(
            select(Conversation)
            .where(
                Conversation.outcome.is_(None),
                Conversation.chance == "alta",
                Conversation.last_message_at < now - STALLED_AFTER,
                Conversation.last_message_at >= now - STALLED_LIMIT,
            )
            .order_by(Conversation.last_message_at.desc())
        )
    )
    suggested = db.scalar(
        select(func.count())
        .select_from(Conversation)
        .where(Conversation.outcome_suggestion.is_not(None))
    )
    lines: list[str] = []
    if critical:
        lines.append(
            f"{plural(len(critical), 'alerta crítico', 'alertas críticos')} em aberto "
            f"({panel_url('/alertas?severity=critico', settings)}):"
        )
        for alert in critical[:MAX_ITEMS]:
            conversation = alert.conversation
            seller = conversation.seller.display_name if conversation.seller else "sem vendedor"
            anchor = f"#m-{alert.message_id}" if alert.message_id else ""
            lines.append(
                f"  • {label_pt(alert.type)} · {seller} com {conversation.customer_label}: "
                f"{conversation_url(conversation.id, settings)}{anchor}"
            )
        if len(critical) > MAX_ITEMS:
            lines.append(f"  • e mais {len(critical) - MAX_ITEMS}")
    if waiting:
        lines.append(
            f"{plural(int(waiting), 'cliente esperando', 'clientes esperando')} resposta do "
            f"vendedor: {panel_url('/alertas?type=cliente_sem_resposta', settings)}"
        )
    if stalled:
        lines.append(
            f"{plural(len(stalled), 'venda', 'vendas')} com chance alta "
            f"{'parada' if len(stalled) == 1 else 'paradas'} há mais de 2 dias:"
        )
        for conversation in stalled[:MAX_ITEMS]:
            seller = conversation.seller.display_name if conversation.seller else "sem vendedor"
            last = _aware(conversation.last_message_at) or now
            idle = duration_pt((now - last).total_seconds() / 60)
            lines.append(
                f"  • {conversation.customer_label} ({seller}), sem mensagem há {idle}: "
                f"{conversation_url(conversation.id, settings)}"
            )
        if len(stalled) > MAX_ITEMS:
            lines.append(f"  • e mais {len(stalled) - MAX_ITEMS}")
    if suggested:
        lines.append(
            f"{plural(int(suggested), 'resultado de venda', 'resultados de venda')} sugerido"
            f"{'' if suggested == 1 else 's'} pelo Radar para confirmar: "
            f"{panel_url('/conversas?venda=confirmar', settings)}"
        )
    return {"lines": lines, "critical": len(critical)}


def build_digest(
    db: Session, tenant: Tenant, settings: Settings, *, now: datetime | None = None
) -> Notice | None:
    """O resumo da última semana completa. ``None`` se a semana não teve movimento nenhum."""
    now = now or datetime.now(UTC)
    week = last_week(now, tenant_timezone(tenant))
    insights = team_insights(db, days=7, until=week.end, pending_highlight=False)
    sales = insights["sales"]
    numbers = _week_numbers(db, week)
    actions = _actions(db, now, settings)
    if not numbers["conversations"] and not (sales["won"] + sales["lost"]) and not actions["lines"]:
        return None

    lines = [f"Resumo da semana de {week.label} · {tenant.name}", ""]
    if insights["highlights"]:
        lines.append("Destaques")
        lines += [f"• {safe_text(text)}" for text in insights["highlights"]]
        lines.append("")

    lines.append("Números da semana")
    average = numbers["average"]
    sentence = f"• {plural(numbers['conversations'], 'conversa analisada', 'conversas analisadas')}"
    if average is not None:
        sentence += f", nota média {average}"
        if numbers["previous_average"] is not None:
            sentence += f" (semana anterior: {numbers['previous_average']})"
    lines.append(sentence + ".")
    decided = sales["won"] + sales["lost"]
    if decided:
        money = f", {_money(sales['won_value'])} em vendas ganhas" if sales["won_value"] else ""
        lines.append(
            f"• Vendas com resultado: {sales['won']} ganhas e {sales['lost']} perdidas"
            f" ({sales['win_rate']}% de fechamento){money}."
        )
    if numbers["best"] is not None:
        name, score, count = numbers["best"]
        sentence = f"• Melhor nota: {name} ({score} em {count} conversas)"
        if numbers["worst"] is not None:
            low_name, low_score, low_count = numbers["worst"]
            sentence += f"; pede atenção: {low_name} ({low_score} em {low_count} conversas)"
        lines.append(sentence + ".")
    lines.append("")

    if actions["lines"]:
        lines.append("Para agir agora")
        lines += [line if line.startswith("  ") else f"• {line}" for line in actions["lines"]]
        lines.append("")
    lines.append(f"Insights da equipe: {panel_url('/insights', settings)}")

    body = "\n".join(lines)
    if len(body) > MAX_CHARS:
        body = body[: MAX_CHARS - 40].rsplit("\n", 1)[0] + "\n… (o resto está no painel)"
    subject = f"[Radar de Vendas] Resumo da semana de {week.label}"
    if decided:
        subject += f" · {sales['win_rate']}% de fechamento"
    return Notice(subject=subject, body=body)


def _money(value: float) -> str:
    text = f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {text}"


# ---------------------------------------------------------------- agenda
def due_channels(now: datetime | None = None) -> dict[uuid.UUID, list[uuid.UUID]]:
    """``{empresa: [canais]}`` que já passaram da hora do resumo desta semana sem recebê-lo.

    Um canal criado depois da hora desta semana espera a próxima segunda."""
    now = now or datetime.now(UTC)
    with session_scope() as db:
        rows = db.execute(
            select(
                NotificationChannel.id,
                NotificationChannel.tenant_id,
                NotificationChannel.created_at,
                NotificationChannel.last_digest_at,
            ).where(
                NotificationChannel.is_active.is_(True),
                NotificationChannel.weekly_digest.is_(True),
            )
        ).all()
        tenant_ids = {row.tenant_id for row in rows}
        tenants = {
            tenant.id: tenant
            for tenant in db.scalars(
                select(Tenant).where(Tenant.id.in_(tenant_ids), Tenant.is_active.is_(True))
            )
        }
        moments = {tid: send_moment(now, tenant_timezone(t)) for tid, t in tenants.items()}
    due: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for row in rows:
        moment = moments.get(row.tenant_id)
        baseline = _aware(row.last_digest_at) or _aware(row.created_at)
        if moment is not None and baseline is not None and baseline < moment <= now:
            due[row.tenant_id].append(row.id)
    return dict(due)


def send_weekly_digests(now: datetime | None = None) -> dict[str, str]:
    """Tarefa periódica: manda o resumo aos canais que estão na hora. Devolve o que aconteceu
    com cada canal (``enviado``, ``sem_movimento`` ou ``erro``)."""
    now = now or datetime.now(UTC)
    settings = get_settings()
    outcome: dict[str, str] = {}
    for tenant_id, channel_ids in due_channels(now).items():
        with session_scope(tenant_id) as db:
            tenant = db.get(Tenant, tenant_id)
            if tenant is None:
                continue
            notice = build_digest(db, tenant, settings, now=now)
            for channel in db.scalars(
                select(NotificationChannel).where(NotificationChannel.id.in_(channel_ids))
            ):
                # Marca a semana mesmo com erro: a gestão vê o erro no painel e pode reenviar;
                # tentar de novo a cada 15 min só encheria o log.
                channel.last_digest_at = now
                if notice is None:
                    outcome[str(channel.id)] = "sem_movimento"
                    continue
                try:
                    send(channel, notice, settings)
                except (NotificationError, ValueError) as exc:
                    channel.last_error = str(exc)[:500]
                    outcome[str(channel.id)] = "erro"
                    log.warning("resumo_nao_enviado", canal=str(channel.id), erro=str(exc))
                else:
                    channel.last_sent_at, channel.last_error = now, ""
                    outcome[str(channel.id)] = "enviado"
    if outcome:
        log.info("resumo_semanal", canais=outcome)
    return outcome
