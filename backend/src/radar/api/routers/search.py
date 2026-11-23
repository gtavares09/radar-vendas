"""Busca em linguagem natural nas conversas (texto mascarado, semântica + palavras)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from radar.api.deps import DbDep, SettingsDep, request_meta, require
from radar.api.errors import NotFound
from radar.auth.principal import Permission, Principal
from radar.db.models import Message, Tenant
from radar.services import ask as ask_service
from radar.services.analysis import get_router, llm_mode
from radar.services.audit import AuditAction, record_audit
from radar.services.search import search
from radar.taxonomy import SenderRole

router = APIRouter(prefix="/search", tags=["conversas"])

ReaderDep = Annotated[Principal, Depends(require(Permission.CONVERSATIONS_READ))]
AnalystDep = Annotated[Principal, Depends(require(Permission.ANALYTICS_READ))]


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


# ---------------------------------------------------------------- pergunte ao Radar
class AskIn(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    days: int = Field(default=90, ge=7, le=365, description="Período dos números e das conversas")


class AskLineOut(BaseModel):
    sender: str
    text: str


class AskSourceOut(BaseModel):
    #: Código usado na resposta: ``C1``, ``C2``…
    ref: str
    #: A resposta cita esta conversa.
    cited: bool
    conversation_id: uuid.UUID
    message_id: uuid.UUID
    customer_label: str
    seller_name: str | None
    sent_at: datetime
    excerpt: list[AskLineOut]
    summary: str


class AskOut(BaseModel):
    #: A pergunta como foi analisada (mascarada).
    question: str
    #: Texto da resposta, com as conversas citadas como [C1]; vazio sem LLM.
    answer: str
    #: ``llm`` (resposta escrita) ou ``sem_llm`` (só números e conversas).
    mode: str
    #: ``alta`` | ``media`` | ``baixa`` (o que o LLM diz da própria resposta).
    confidence: str | None
    period_days: int
    #: Os números do período que a resposta pode usar.
    facts: list[str]
    sources: list[AskSourceOut]
    #: Vendedores citados na pergunta (os números deles entram nos fatos).
    seller_names: list[str]
    provider: str
    llm_error: str | None


@router.post("/ask", response_model=AskOut, summary="Pergunte ao Radar")
async def ask(
    body: AskIn, request: Request, db: DbDep, settings: SettingsDep, principal: AnalystDep
) -> AskOut:
    """Pergunta em português sobre a equipe ("por que perdemos vendas?", "o que a Camila pode
    melhorar?"): a resposta usa os números do período e as conversas mais parecidas com a
    pergunta, citadas como [C1]. A pergunta é mascarada antes de ir ao LLM. Sem LLM, vêm só os
    números e as conversas."""
    tenant = db.get(Tenant, principal.tenant_id)
    if tenant is None:
        raise NotFound("Empresa não encontrada.")
    result = await run_in_threadpool(
        ask_service.ask,
        db,
        body.question,
        router=get_router(llm_mode(tenant, settings)),
        is_postgres=not settings.is_sqlite,
        days=body.days,
        mask_names=tenant.get_settings().mask_person_names,
    )
    record_audit(
        db,
        tenant_id=principal.tenant_id,
        action=AuditAction.SEARCH,
        principal=principal,
        resource_type="pergunta",
        details={
            "pergunta": result.question[:300],
            "modo": result.mode,
            "conversas": [str(s.conversation_id) for s in result.sources if s.cited],
        },
        **request_meta(request),
    )
    db.commit()
    return AskOut(
        question=result.question,
        answer=result.answer,
        mode=result.mode,
        confidence=result.confidence,
        period_days=result.period_days,
        facts=result.facts,
        sources=[
            AskSourceOut(
                ref=source.ref,
                cited=source.cited,
                conversation_id=source.conversation_id,
                message_id=source.message_id,
                customer_label=source.customer_label,
                seller_name=source.seller_name,
                sent_at=source.sent_at,
                excerpt=[AskLineOut(sender=who, text=text) for who, text in source.excerpt],
                summary=source.summary,
            )
            for source in result.sources
        ],
        seller_names=result.seller_names,
        provider=result.provider,
        llm_error=result.llm_error,
    )
