"""Busca em linguagem natural nas conversas da empresa (só texto mascarado).

Híbrida: o vetor da pergunta (``multilingual-e5-small``, pgvector) acha mensagens com o mesmo
sentido mesmo sem palavra em comum ("cliente achou caro" → "tá puxado pra mim"), e as palavras da
pergunta desempatam e garantem o que foi escrito literalmente. Sem o modelo de embeddings (modo
leve, primeira subida offline), a busca continua, só por palavras.

O índice é uma etapa do pipeline (``busca``), depois da análise: cada mensagem mascarada ganha um
vetor uma vez. Apagar a conversa (retenção, titular, remoção) apaga os vetores junto.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import numpy as np
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.orm import Session

from radar.config import Settings
from radar.db.models import Conversation, Message, MessageEmbedding
from radar.logs import get_logger
from radar.taxonomy import SenderRole
from radar.textutil import fold

log = get_logger(__name__)

_WORD_RE = re.compile(r"[\wÀ-ÿ]{3,}")
_STOPWORDS = frozenset(
    [
        "que",
        "com",
        "para",
        "por",
        "uma",
        "uns",
        "umas",
        "dos",
        "das",
        "nos",
        "nas",
        "pelo",
        "pela",
        "pelos",
        "pelas",
        "sem",
        "mais",
        "menos",
        "muito",
        "cliente",
        "clientes",
        "vendedor",
        "vendedora",
        "conversa",
        "conversas",
        "mensagem",
        "mensagens",
        "quem",
        "onde",
        "quando",
        "como",
        "qual",
        "quais",
        "isso",
        "esse",
        "essa",
        "este",
        "esta",
        "aqui",
        "foi",
        "era",
        "ser",
        "ter",
        "tem",
        "sobre",
        "ele",
        "ela",
        "eles",
        "elas",
    ]
)
#: Mensagens vizinhas mostradas junto de cada resultado, para dar contexto.
CONTEXT = 1
#: Quantos candidatos o vetor traz antes do desempate por palavras.
_SEMANTIC_POOL = 80
_INDEX_BATCH = 64

_query_cache: dict[tuple[int, str], tuple[float, ...]] = {}
_QUERY_CACHE_SIZE = 256


_embedder_override: Any = None
_has_override = False


def set_embedder(model: Any, *, clear: bool = False) -> None:
    """Troca o modelo de embeddings do processo (testes e demos)."""
    global _embedder_override, _has_override
    _embedder_override, _has_override = (None, False) if clear else (model, True)
    _query_cache.clear()


def get_embedder() -> Any:
    if _has_override:
        return _embedder_override
    from radar.ml.loader import load_embedder

    return load_embedder()


def _query_vector(embedder: Any, query: str) -> tuple[float, ...]:
    """Vetor da pergunta, com um cache pequeno (a mesma busca volta ao paginar e ao filtrar)."""
    key = (id(embedder), query.lower())
    cached = _query_cache.get(key)
    if cached is None:
        cached = tuple(float(x) for x in embedder.embed([query], query=True)[0])
        if len(_query_cache) >= _QUERY_CACHE_SIZE:
            _query_cache.pop(next(iter(_query_cache)))
        _query_cache[key] = cached
    return cached


def query_terms(query: str) -> list[str]:
    seen: dict[str, None] = {}
    for word in _WORD_RE.findall(query.lower()):
        folded = fold(word)
        if folded not in _STOPWORDS:
            seen.setdefault(word)
    return list(seen)


# ---------------------------------------------------------------- índice
def index_conversation(db: Session, conversation: Conversation, embedder: Any) -> int:
    """Gera o vetor das mensagens mascaradas que ainda não têm. Devolve quantas indexou."""
    indexed = select(MessageEmbedding.message_id).where(
        MessageEmbedding.conversation_id == conversation.id
    )
    pending = db.scalars(
        select(Message).where(
            Message.conversation_id == conversation.id,
            Message.text_masked.is_not(None),
            Message.text_masked != "",
            Message.sender_role.in_([SenderRole.VENDEDOR, SenderRole.CLIENTE]),
            Message.id.not_in(indexed),
        )
    ).all()
    for start in range(0, len(pending), _INDEX_BATCH):
        batch = pending[start : start + _INDEX_BATCH]
        vectors = embedder.embed([m.text_masked or "" for m in batch])
        for message, vector in zip(batch, vectors, strict=True):
            db.add(
                MessageEmbedding(
                    tenant_id=conversation.tenant_id,
                    conversation_id=conversation.id,
                    message_id=message.id,
                    embedding=[float(x) for x in vector],
                    model=str(getattr(embedder, "name", "")),
                )
            )
    return len(pending)


def search_stage(
    db: Session, conversation: Conversation, settings: Settings
) -> dict[str, Any] | None:
    """Etapa ``busca`` do pipeline. Sem modelo de embeddings, não faz nada."""
    embedder = get_embedder()
    if embedder is None:
        return None
    count = index_conversation(db, conversation, embedder)
    if count:
        log.info("mensagens_indexadas", conversation_id=str(conversation.id), mensagens=count)
    return {"provider": str(getattr(embedder, "name", ""))}


# ---------------------------------------------------------------- busca
@dataclass(slots=True)
class SearchHit:
    message: Message
    conversation: Conversation
    score: float
    semantic: float | None
    matched_terms: list[str]
    before: list[Message] = field(default_factory=list)
    after: list[Message] = field(default_factory=list)


@dataclass(slots=True)
class SearchResult:
    hits: list[SearchHit]
    mode: str  # "semantica" | "palavras"
    terms: list[str]


def _scope(
    seller_id: uuid.UUID | None, sender: SenderRole | None, since: datetime | None
) -> list[ColumnElement[bool]]:
    filters: list[ColumnElement[bool]] = [
        Message.text_masked.is_not(None),
        Message.sender_role.in_([SenderRole.VENDEDOR, SenderRole.CLIENTE]),
    ]
    if seller_id is not None:
        filters.append(Conversation.seller_id == seller_id)
    if sender is not None:
        filters.append(Message.sender_role == sender)
    if since is not None:
        filters.append(Message.sent_at >= since)
    return filters


def _semantic(
    db: Session, vector: Sequence[float], filters: list[ColumnElement[bool]], is_postgres: bool
) -> dict[uuid.UUID, float]:
    base = (
        select(MessageEmbedding.message_id, MessageEmbedding.embedding)
        .join(Message, Message.id == MessageEmbedding.message_id)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(*filters)
    )
    if is_postgres:
        distance = MessageEmbedding.embedding.cosine_distance(list(vector))
        rows = db.execute(
            select(MessageEmbedding.message_id, distance)
            .join(Message, Message.id == MessageEmbedding.message_id)
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(*filters)
            .order_by(distance)
            .limit(_SEMANTIC_POOL)
        ).all()
        return {message_id: 1.0 - float(dist) for message_id, dist in rows}
    # SQLite (modo leve e testes): cosseno em memória.
    rows = db.execute(base).all()
    if not rows:
        return {}
    matrix = np.asarray([row[1] for row in rows], dtype=np.float32)
    scores = matrix @ np.asarray(vector, dtype=np.float32)
    best = np.argsort(-scores)[:_SEMANTIC_POOL]
    return {rows[i][0]: float(scores[i]) for i in best}


def _lexical(
    db: Session, terms: Sequence[str], filters: list[ColumnElement[bool]], limit: int
) -> list[uuid.UUID]:
    if not terms:
        return []
    patterns = []
    for term in terms:
        for variant in {term, fold(term)}:
            # "_" e "%" do texto digitado são literais, não curingas do LIKE.
            literal = variant.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            patterns.append(func.lower(Message.text_masked).like(f"%{literal}%", escape="\\"))
    rows = db.scalars(
        select(Message.id)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(*filters, or_(*patterns))
        .order_by(Message.sent_at.desc())
        .limit(limit)
    ).all()
    return list(rows)


def _matched(text: str, terms: Sequence[str]) -> list[str]:
    folded = fold(text)
    return [term for term in terms if fold(term) in folded]


def search(
    db: Session,
    query: str,
    *,
    is_postgres: bool,
    seller_id: uuid.UUID | None = None,
    sender: SenderRole | None = None,
    days: int | None = None,
    limit: int = 20,
    now: datetime | None = None,
) -> SearchResult:
    """Busca na empresa da sessão. ``seller_id`` restringe a um vendedor (o vendedor logado só
    vê as próprias conversas: quem chama passa o dele)."""
    terms = query_terms(query)
    since = (now - timedelta(days=days)) if (days and now) else None
    filters = _scope(seller_id, sender, since)
    embedder = get_embedder()
    semantic: dict[uuid.UUID, float] = {}
    if embedder is not None and query.strip():
        vector = _query_vector(embedder, query.strip())
        semantic = _semantic(db, list(vector), filters, is_postgres)
    lexical = _lexical(db, terms, filters, limit=_SEMANTIC_POOL)
    candidates = list(dict.fromkeys([*semantic, *lexical]))
    if not candidates:
        return SearchResult([], "semantica" if embedder else "palavras", terms)

    messages = {
        m.id: m for m in db.scalars(select(Message).where(Message.id.in_(candidates))).all()
    }
    scored: list[tuple[float, Message, list[str]]] = []
    for message_id in candidates:
        message = messages.get(message_id)
        if message is None:
            continue
        matched = _matched(message.text_masked or "", terms)
        coverage = len(matched) / len(terms) if terms else 0.0
        base = semantic.get(message_id)
        # Sem vetor, só as palavras contam; com vetor, as palavras desempatam (+ até 0,15).
        score = (base if base is not None else 0.0) + 0.15 * coverage
        if base is None and not semantic:
            score = coverage
        scored.append((score, message, matched))
    scored.sort(key=lambda item: (-item[0], item[1].sent_at))

    top = scored[:limit]
    # Vizinhos de todos os resultados numa consulta só (uma por resultado custava caro).
    windows = [
        and_(
            Message.conversation_id == message.conversation_id,
            Message.position.between(message.position - CONTEXT, message.position + CONTEXT),
        )
        for _, message, _ in top
    ]
    nearby: dict[uuid.UUID, list[Message]] = {}
    if windows:
        for row in db.scalars(
            select(Message)
            .where(Message.text_masked.is_not(None), or_(*windows))
            .order_by(Message.position)
        ):
            nearby.setdefault(row.conversation_id, []).append(row)
    hits: list[SearchHit] = []
    for score, message, matched in top:
        conversation = message.conversation
        neighbors = [
            m
            for m in nearby.get(message.conversation_id, [])
            if m.id != message.id and abs(m.position - message.position) <= CONTEXT
        ]
        hits.append(
            SearchHit(
                message=message,
                conversation=conversation,
                score=round(score, 4),
                semantic=round(semantic[message.id], 4) if message.id in semantic else None,
                matched_terms=matched,
                before=[m for m in neighbors if m.position < message.position],
                after=[m for m in neighbors if m.position > message.position],
            )
        )
    return SearchResult(hits, "semantica" if embedder is not None else "palavras", terms)
