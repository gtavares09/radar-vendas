"""Busca em linguagem natural nas conversas (texto mascarado, semântica + palavras)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from radar.api.deps import DbDep, SettingsDep, require
from radar.auth.principal import Permission, Principal
from radar.db.models import Message
from radar.services.search import search
from radar.taxonomy import SenderRole

router = APIRouter(prefix="/search", tags=["conversas"])

ReaderDep = Annotated[Principal, Depends(require(Permission.CONVERSATIONS_READ))]


class SearchMessageOut(BaseModel):
    index_position: int
    sender: str
    text: str
    sent_at: datetime


class SearchHitOut(BaseModel):
    conversation_id: uuid.UUID
    customer_label: str
    seller_name: str | None
    message: SearchMessageOut
    before: list[SearchMessageOut]
    after: list[SearchMessageOut]
    score: float
    #: Similaridade de sentido (0 a 1); ``None`` quando achou só pelas palavras.
    semantic: float | None
    matched_terms: list[str]


class SearchOut(BaseModel):
    query: str
    #: ``semantica`` (com o modelo de embeddings) ou ``palavras``.
    mode: str
    terms: list[str]
    hits: list[SearchHitOut]


def _message(message: Message) -> SearchMessageOut:
    return SearchMessageOut(
        index_position=message.position,
        sender=message.sender_role.value,
        text=message.text_masked or "",
        sent_at=message.sent_at,
    )


@router.get("", response_model=SearchOut, summary="Buscar nas conversas")
def search_conversations(
    db: DbDep,
    settings: SettingsDep,
    principal: ReaderDep,
    q: Annotated[
        str, Query(min_length=2, max_length=300, description="O que procurar, em português")
    ],
    seller_id: uuid.UUID | None = None,
    sender: Literal["vendedor", "cliente"] | None = None,
    days: Annotated[int | None, Query(ge=1, le=3650)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> SearchOut:
    """Ex.: "cliente achou caro", "pediu desconto", "pagamento por fora". Vendedores buscam só
    nas próprias conversas."""
    if principal.is_seller_restricted:
        if principal.only_seller_id is None:
            return SearchOut(query=q, mode="palavras", terms=[], hits=[])
        seller_id = principal.only_seller_id
    result = search(
        db,
        q,
        is_postgres=not settings.is_sqlite,
        seller_id=seller_id,
        sender=SenderRole(sender) if sender else None,
        days=days,
        limit=limit,
        now=datetime.now(UTC),
    )
    return SearchOut(
        query=q,
        mode=result.mode,
        terms=result.terms,
        hits=[
            SearchHitOut(
                conversation_id=hit.conversation.id,
                customer_label=hit.conversation.customer_label,
                seller_name=hit.conversation.seller.display_name
                if hit.conversation.seller
                else None,
                message=_message(hit.message),
                before=[_message(m) for m in hit.before],
                after=[_message(m) for m in hit.after],
                score=hit.score,
                semantic=hit.semantic,
                matched_terms=hit.matched_terms,
            )
            for hit in result.hits
        ],
    )
