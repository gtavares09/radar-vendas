"""Etapa de análise do pipeline: monta a entrada (só texto mascarado), roda as camadas e grava a
análise e os alertas.

Reanalisar não apaga o trabalho humano: um alerta é reconhecido pela impressão digital (tipo +
mensagem), então status, responsável e nota de revisão continuam. Alertas abertos que não se
repetem na nova análise somem; os revisados ficam como registro.
"""

from __future__ import annotations

import hashlib
import time
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from radar.analysis import (
    ConversationAnalysis,
    ConversationInput,
    MessageInput,
    analyze_conversation,
)
from radar.analysis.llm_analyzer import RouterAnalyzer
from radar.analysis.models import MessageClassifier
from radar.config import Settings, get_settings
from radar.db.models import Alert, Analysis, Conversation, Message, Tenant, TenantPlaybook
from radar.db.session import session_scope
from radar.llm import LLMRouter, build_router
from radar.logs import get_logger
from radar.playbooks import Playbook, PlaybookError, parse_playbook, read_builtin
from radar.services.ingestion import tenant_timezone
from radar.services.outcomes import suggestion_key, suggestion_visible
from radar.taxonomy import AlertStatus, ConversationStatus, ImportSource, SenderRole, Severity

log = get_logger(__name__)

#: Alertas que ainda pedem atenção (contam em ``open_alerts`` e na severidade da conversa).
OPEN_STATUSES = frozenset({AlertStatus.ABERTO, AlertStatus.EM_REVISAO, AlertStatus.CONFIRMADO})
_SEVERITY_RANK = {s.value: s.rank for s in Severity}

# ---------------------------------------------------------------- LLM e classificador
_router_override: LLMRouter | None = None
_has_override = False


def set_llm_router(router: LLMRouter | None, *, clear: bool = False) -> None:
    """Troca o roteador de LLM do processo (testes e demos). ``clear=True`` volta ao padrão."""
    global _router_override, _has_override
    _router_override, _has_override = (None, False) if clear else (router, True)
    _router_for.cache_clear()


@cache
def _router_for(mode: str) -> LLMRouter | None:
    return build_router(mode=mode)  # type: ignore[arg-type]


def llm_mode(tenant: Tenant, settings: Settings) -> str:
    chosen = tenant.get_settings().llm_mode
    return settings.llm_mode if chosen == "herdar" else chosen


def get_router(mode: str) -> LLMRouter | None:
    """Roteador de LLM do modo (respeita a troca feita em testes); ``None`` sem LLM."""
    if _has_override:
        return _router_override
    if mode == "off":
        return None
    return _router_for(mode)


def get_analyzer(mode: str, settings: Settings) -> RouterAnalyzer | None:
    if _has_override:
        router = _router_override
    elif mode == "off":
        return None
    else:
        router = _router_for(mode)
    if router is None:
        return None
    return RouterAnalyzer(router, max_conversation_tokens=settings.llm_max_conversation_tokens)


def get_classifier() -> MessageClassifier | None:
    """Classificador próprio (ONNX), se houver; sem ele a análise segue com regras e LLM."""
    from radar.ml.loader import load_classifier

    return load_classifier()


# ---------------------------------------------------------------- playbook
def playbook_resolver(db: Session) -> Any:
    def resolve(slug: str) -> str | None:
        row = db.scalar(
            select(TenantPlaybook).where(
                TenantPlaybook.slug == slug, TenantPlaybook.is_active.is_(True)
            )
        )
        return row.content if row is not None else read_builtin(slug)

    return resolve


def resolve_playbook(db: Session, slug: str) -> tuple[Playbook, int]:
    """Playbook da empresa (se houver) ou o padrão; ``generico`` se o nome não existir."""
    resolve = playbook_resolver(db)
    row = db.scalar(
        select(TenantPlaybook).where(
            TenantPlaybook.slug == slug, TenantPlaybook.is_active.is_(True)
        )
    )
    text = resolve(slug)
    if text is not None:
        try:
            return parse_playbook(text, resolver=resolve), row.version if row else 1
        except PlaybookError:
            log.exception("playbook_invalido", playbook=slug)
    return parse_playbook(read_builtin("generico") or "", resolver=resolve), 1


# ---------------------------------------------------------------- entrada
def build_input(
    db: Session, conversation: Conversation, tenant: Tenant, playbook: Playbook
) -> tuple[ConversationInput, list[Message]]:
    rows = [
        m
        for m in db.scalars(
            select(Message)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.sent_at, Message.position)
        )
        if m.sender_role in (SenderRole.VENDEDOR, SenderRole.CLIENTE)
    ]
    messages = [
        MessageInput(index, row.sender_role, row.text_masked or "", row.sent_at, row.kind, row.id)
        for index, row in enumerate(rows)
    ]
    now = datetime.now(UTC)
    if conversation.source is ImportSource.WHATSAPP_EXPORT and rows:
        # Um export é uma foto: o "agora" da conversa é quando ela chegou ao Radar.
        reference = max(row.created_at for row in rows)
    else:
        reference = now
    settings = tenant.get_settings()
    return (
        ConversationInput(
            messages=messages,
            playbook=playbook,
            timezone=tenant_timezone(tenant),
            business_hours=settings.business_hours,
            reference_time=reference,
            response_sla_minutes=settings.response_sla_minutes,
            follow_up_hours=settings.follow_up_hours,
            conversation_id=conversation.id,
        ),
        rows,
    )


# ---------------------------------------------------------------- gravação
def _fingerprint(alert_type: str, message: Message | None) -> str:
    anchor = message.dedupe_hash if message is not None else "conversa"
    return hashlib.sha256(f"{alert_type}|{anchor}".encode()).hexdigest()


def refresh_alert_summary(db: Session, conversation: Conversation) -> None:
    """Atualiza ``open_alerts`` e ``max_severity`` da conversa a partir dos alertas."""
    db.flush()
    open_alerts = db.scalars(
        select(Alert).where(
            Alert.conversation_id == conversation.id, Alert.status.in_(OPEN_STATUSES)
        )
    ).all()
    conversation.open_alerts = len(open_alerts)
    conversation.max_severity = max(
        (a.severity for a in open_alerts), key=lambda s: _SEVERITY_RANK.get(s, 0), default=None
    )


def save_analysis(
    db: Session,
    conversation: Conversation,
    result: ConversationAnalysis,
    rows: Sequence[Message],
    playbook: Playbook,
    playbook_version: int,
    duration_ms: int,
) -> tuple[Analysis, list[Alert]]:
    """Grava a análise e os alertas. Devolve também os alertas que não existiam (para avisar)."""
    db.execute(
        update(Analysis)
        .where(Analysis.conversation_id == conversation.id, Analysis.is_current.is_(True))
        .values(is_current=False),
        execution_options={"synchronize_session": False},
    )
    analysis = Analysis(
        tenant_id=conversation.tenant_id,
        conversation_id=conversation.id,
        score=result.score,
        playbook=playbook.id,
        playbook_version=playbook_version,
        summary=result.summary,
        suggestion=result.suggestion,
        sentiment=result.sentiment,
        stage=result.stage,
        layers=result.layers,
        criteria=[
            {
                "id": c.id,
                "label": c.label,
                "points": c.points,
                "maximum": c.maximum,
                "justification": c.justification,
                "estimated": c.estimated,
            }
            for c in result.criteria
        ],
        details={
            "objections": [o.model_dump() for o in result.objections],
            "requests": [r.model_dump() for r in result.requests],
            "metrics": {
                "median_reply_minutes": result.metrics.median_reply_minutes,
                "max_reply_minutes": result.metrics.max_reply_minutes,
                "silence_hours": round(result.metrics.silence_hours, 1),
                "follow_up_missing": result.metrics.follow_up_missing,
                "pending_index": result.metrics.pending_index,
                "pending_minutes": result.metrics.pending_minutes,
            },
            "message_labels": {str(k): v for k, v in result.message_labels.items()},
            "discarded": result.discarded,
            "strengths": result.strengths,
            "improvements": result.improvements,
            "injection_suspected": result.injection_suspected,
            "outcome": _outcome_details(result, rows),
            "chance": (
                {
                    "level": result.chance.level,
                    "points": result.chance.points,
                    "reasons": [
                        {"text": r.text, "effect": r.effect} for r in result.chance.reasons
                    ],
                }
                if result.chance
                else None
            ),
        },
        llm_provider=str(result.llm.get("provider", ""))[:40],
        llm_model=str(result.llm.get("model", ""))[:120],
        llm_error=result.llm_error or "",
        tokens_in=int(result.llm.get("tokens_in", 0)),
        tokens_out=int(result.llm.get("tokens_out", 0)),
        duration_ms=duration_ms,
    )
    db.add(analysis)
    db.flush()

    existing = {
        alert.fingerprint: alert
        for alert in db.scalars(select(Alert).where(Alert.conversation_id == conversation.id))
    }
    seen: set[str] = set()
    created: list[Alert] = []
    for finding in result.findings:
        message = rows[finding.message_index] if finding.message_index is not None else None
        fingerprint = _fingerprint(finding.type, message)
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        alert = existing.get(fingerprint)
        if alert is None:
            alert = Alert(
                tenant_id=conversation.tenant_id,
                conversation_id=conversation.id,
                fingerprint=fingerprint,
                status=AlertStatus.ABERTO,
            )
            db.add(alert)
            created.append(alert)
        alert.analysis_id = analysis.id
        alert.message_id = message.id if message is not None else None
        alert.seller_id = conversation.seller_id
        alert.type = finding.type
        alert.category = finding.category
        alert.severity = finding.severity
        alert.message_index = finding.message_index
        alert.evidence = finding.evidence
        alert.explanation = finding.explanation
        alert.sources = finding.sources
        alert.confidence = finding.confidence
        alert.contested = finding.contested
    for fingerprint, alert in existing.items():
        if fingerprint not in seen and alert.status is AlertStatus.ABERTO:
            db.delete(alert)

    conversation.score = result.score
    conversation.analyzed_at = datetime.now(UTC)
    _update_outcome(conversation, result, rows)
    refresh_alert_summary(db, conversation)
    return analysis, created


def _outcome_details(
    result: ConversationAnalysis, rows: Sequence[Message]
) -> dict[str, Any] | None:
    suggestion = result.outcome
    if suggestion is None or not 0 <= suggestion.message_index < len(rows):
        return None
    message = rows[suggestion.message_index]
    return {
        "result": suggestion.result,
        "message_index": suggestion.message_index,
        "message_id": str(message.id),
        "evidence": suggestion.evidence,
        "source": suggestion.source,
        "description": suggestion.description,
        "key": suggestion_key(suggestion.result, message),
    }


def _update_outcome(
    conversation: Conversation, result: ConversationAnalysis, rows: Sequence[Message]
) -> None:
    """Resumo da venda na conversa: a sugestão (se ninguém já decidiu) e a chance de fechar."""
    conversation.chance = result.chance.level if result.chance else None
    suggestion = result.outcome
    if suggestion is None or not 0 <= suggestion.message_index < len(rows):
        conversation.outcome_suggestion = None
        return
    message = rows[suggestion.message_index]
    visible = suggestion_visible(
        conversation, suggestion.result, message.sent_at, suggestion_key(suggestion.result, message)
    )
    conversation.outcome_suggestion = suggestion.result if visible else None


def analysis_stage(
    db: Session, conversation: Conversation, settings: Settings, *, quiet: bool = False
) -> dict[str, Any] | None:
    """Analisa e grava. ``quiet``: reavaliação periódica; só avisa (webhooks, canais) se a nota
    mudou ou surgiu alerta novo, para não repetir "análise concluída" a cada checagem."""
    tenant = db.get(Tenant, conversation.tenant_id)
    if tenant is None:
        return None
    playbook, version = resolve_playbook(db, conversation.playbook)
    conversation_input, rows = build_input(db, conversation, tenant, playbook)
    if not conversation_input.messages:
        return None
    previous_score = conversation.score
    started = time.perf_counter()
    result = analyze_conversation(
        conversation_input,
        llm=get_analyzer(llm_mode(tenant, settings), settings),
        classifier=get_classifier(),
    )
    duration = int((time.perf_counter() - started) * 1000)
    analysis, created = save_analysis(db, conversation, result, rows, playbook, version, duration)
    db.commit()
    from radar.services.events import publish_analysis

    if not quiet or created or result.score != previous_score:
        publish_analysis(db, conversation, analysis, created, settings)
    if result.llm_error:
        log.warning(
            "analise_sem_llm", conversation_id=str(conversation.id), motivo=result.llm_error
        )
    return {
        "provider": result.llm.get("provider", ""),
        "tokens_in": result.llm.get("tokens_in", 0),
        "tokens_out": result.llm.get("tokens_out", 0),
    }


# ---------------------------------------------------------------- reavaliação das conversas paradas
#: Conversas que chegam aos poucos não têm "hora do export": depois da última análise o cliente
#: pode ficar esperando resposta, ou sumir sem follow-up. Elas são reavaliadas nestes momentos
#: depois da última mensagem (e depois do prazo de follow-up da empresa). A conversa não mudou,
#: então a resposta do LLM vem do cache e a reavaliação não gasta cota.
RECHECK_AFTER = (timedelta(hours=2), timedelta(hours=6), timedelta(hours=24))
RECHECK_SOURCES = (ImportSource.EVOLUTION, ImportSource.WHATSAPP_CLOUD, ImportSource.API)
#: Conversa parada há mais tempo que isto não é mais reavaliada sozinha.
RECHECK_WINDOW = timedelta(days=8)


def recheck_points(follow_up_hours: int) -> tuple[timedelta, ...]:
    return (*RECHECK_AFTER, timedelta(hours=follow_up_hours, minutes=30))


def due_rechecks(now: datetime | None = None) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """``(conversa, empresa)`` das conversas ao vivo que passaram de um ponto de checagem desde
    a última análise."""
    now = now or datetime.now(UTC)
    with session_scope() as db:
        rows = db.execute(
            select(
                Conversation.id,
                Conversation.tenant_id,
                Conversation.last_message_at,
                Conversation.analyzed_at,
            ).where(
                Conversation.source.in_(RECHECK_SOURCES),
                Conversation.status == ConversationStatus.ANALISADA,
                Conversation.last_message_at.is_not(None),
                Conversation.analyzed_at.is_not(None),
                Conversation.last_message_at >= now - RECHECK_WINDOW,
            )
        ).all()
        tenant_ids = {tenant_id for _, tenant_id, _, _ in rows}
        follow_up = {
            tenant.id: tenant.get_settings().follow_up_hours
            for tenant in db.scalars(select(Tenant).where(Tenant.id.in_(tenant_ids)))
        }
    due = []
    for conversation_id, tenant_id, last, analyzed in rows:
        if last is None or analyzed is None:
            continue
        points = recheck_points(follow_up.get(tenant_id, 48))
        if any(analyzed < last + point <= now for point in points):
            due.append((conversation_id, tenant_id))
    return due


def enqueue_due_rechecks(now: datetime | None = None) -> int:
    from radar.worker.jobs import enqueue_recheck

    due = due_rechecks(now)
    for conversation_id, tenant_id in due:
        enqueue_recheck(conversation_id, tenant_id)
    if due:
        log.info("reavaliacoes_enfileiradas", conversas=len(due))
    return len(due)


def recheck_conversation(conversation_id: uuid.UUID, tenant_id: uuid.UUID) -> None:
    """Job: só a etapa de análise (as mensagens já estão transcritas e mascaradas)."""
    settings = get_settings()
    with session_scope(tenant_id) as db:
        conversation = db.get(Conversation, conversation_id)
        if conversation is None or conversation.status is not ConversationStatus.ANALISADA:
            return  # chegou mensagem nova: a análise normal cuida dela
        try:
            analysis_stage(db, conversation, settings, quiet=True)
        except Exception:
            db.rollback()
            log.exception("reavaliacao_falhou", conversation_id=str(conversation_id))


def current_analysis(db: Session, conversation_id: Any) -> Analysis | None:
    return db.scalar(
        select(Analysis)
        .where(Analysis.conversation_id == conversation_id, Analysis.is_current.is_(True))
        .order_by(Analysis.created_at.desc())
    )


def alert_counts(db: Session) -> dict[str, int]:
    rows = db.execute(
        select(Alert.severity, func.count())
        .where(Alert.status.in_(OPEN_STATUSES))
        .group_by(Alert.severity)
    )
    return dict(rows)
