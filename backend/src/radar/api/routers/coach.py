"""Coach: "como eu responderia isso?", biblioteca de boas respostas e feedback por conversa."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from radar.api.deps import DbDep, SettingsDep, request_meta, require
from radar.api.errors import NotFound, Unprocessable
from radar.api.routers.insights import SellerPerformanceOut
from radar.api.schemas.conversations import ConversationOut
from radar.auth.principal import Permission, Principal
from radar.db.models import AnswerExample, CoachNote, Conversation, Seller, Tenant, User
from radar.services import coach
from radar.services.analysis import get_router, llm_mode, resolve_playbook
from radar.services.audit import AuditAction, record_audit
from radar.services.insights import seller_performance
from radar.taxonomy import label_pt

router = APIRouter(prefix="/coach", tags=["coach"])

CoachDep = Annotated[Principal, Depends(require(Permission.COACH_USE))]
ReaderDep = Annotated[Principal, Depends(require(Permission.CONVERSATIONS_READ))]
ManagerDep = Annotated[Principal, Depends(require(Permission.ALERTS_REVIEW))]


# ---------------------------------------------------------------- esquemas
class AnswerExampleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    label: str
    label_name: str = ""
    title: str
    situation: str
    answer: str
    note: str
    conversation_id: uuid.UUID | None
    seller_id: uuid.UUID | None
    is_active: bool
    created_at: datetime


def _example(row: AnswerExample) -> AnswerExampleOut:
    out = AnswerExampleOut.model_validate(row)
    out.label_name = label_pt(row.label) if row.label != "geral" else "Geral"
    return out


class ReplyIn(BaseModel):
    """Ou uma mensagem do cliente numa conversa, ou um texto colado."""

    conversation_id: uuid.UUID | None = None
    message_index: int | None = Field(default=None, ge=0)
    text: str | None = Field(default=None, max_length=2000)
    playbook: str | None = Field(default=None, max_length=80)


class ReplyOut(BaseModel):
    label: str | None
    label_name: str | None
    #: A mensagem do cliente, mascarada.
    customer_text: str
    suggestion: str
    tips: list[str]
    avoid: list[str]
    examples: list[AnswerExampleOut]
    #: ``llm`` (resposta escrita pelo LLM) ou ``playbook`` (só dicas e exemplos).
    source: str
    llm_error: str | None


class ExampleIn(BaseModel):
    conversation_id: uuid.UUID
    #: Mensagem do vendedor que é a boa resposta (índice da análise).
    message_index: int = Field(ge=0)
    label: str = Field(max_length=40)
    title: str = Field(default="", max_length=200)
    note: str = Field(default="", max_length=2000)


class ExampleUpdate(BaseModel):
    label: str | None = Field(default=None, max_length=40)
    title: str | None = Field(default=None, max_length=200)
    note: str | None = Field(default=None, max_length=2000)
    is_active: bool | None = None


class CandidateOut(BaseModel):
    conversation_id: uuid.UUID
    message_index: int
    label: str
    label_name: str
    situation: str
    answer: str
    seller_name: str


class NoteIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    message_index: int | None = Field(default=None, ge=0)


class NoteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    message_index: int | None
    author_name: str
    text: str
    created_at: datetime
    read_at: datetime | None


class MyNoteOut(NoteOut):
    customer_label: str = ""


class MyCoachingOut(BaseModel):
    performance: SellerPerformanceOut | None
    notes: list[MyNoteOut]
    unread_notes: int
    library_size: int


# ---------------------------------------------------------------- ajudantes
def _conversation(db: DbDep, principal: Principal, conversation_id: uuid.UUID) -> Conversation:
    conversation = db.get(Conversation, conversation_id)
    if conversation is None or (
        principal.is_seller_restricted and conversation.seller_id != principal.only_seller_id
    ):
        raise NotFound("Conversa não encontrada.")
    return conversation


def _tenant(db: DbDep, principal: Principal) -> Tenant:
    tenant = db.get(Tenant, principal.tenant_id)
    if tenant is None:
        raise NotFound("Empresa não encontrada.")
    return tenant


# ---------------------------------------------------------------- como eu responderia?
@router.post("/reply", response_model=ReplyOut, summary="Como eu responderia isso?")
async def reply(body: ReplyIn, db: DbDep, settings: SettingsDep, principal: CoachDep) -> ReplyOut:
    """Sugestão para responder uma mensagem do cliente: exemplos da biblioteca, o que o playbook
    recomenda e, com LLM, uma resposta pronta. Texto colado é mascarado antes de tudo."""
    tenant = _tenant(db, principal)
    router_llm = get_router(llm_mode(tenant, settings))
    try:
        if body.conversation_id is not None:
            if body.message_index is None:
                raise coach.CoachError("Informe a mensagem do cliente (message_index).")
            conversation = _conversation(db, principal, body.conversation_id)
            playbook, _ = resolve_playbook(db, conversation.playbook)
            result = await run_in_threadpool(
                coach.reply_for_message, db, conversation, body.message_index, playbook, router_llm
            )
        elif body.text and body.text.strip():
            playbook, _ = resolve_playbook(db, body.playbook or tenant.default_playbook)
            result = await run_in_threadpool(
                coach.reply_for_text,
                db,
                body.text,
                playbook,
                router_llm,
                mask_names=tenant.get_settings().mask_person_names,
            )
        else:
            raise coach.CoachError("Escolha uma mensagem do cliente ou cole o texto dela.")
    except coach.CoachError as exc:
        raise Unprocessable(str(exc), code="coach_invalido") from exc
    return ReplyOut(
        label=result.label,
        label_name=label_pt(result.label) if result.label else None,
        customer_text=result.customer_text,
        suggestion=result.suggestion,
        tips=result.tips,
        avoid=result.avoid,
        examples=[_example(e) for e in result.examples],
        source=result.source,
        llm_error=result.llm_error,
    )


# ---------------------------------------------------------------- biblioteca
@router.get(
    "/library", response_model=list[AnswerExampleOut], summary="Biblioteca de boas respostas"
)
def list_library(
    db: DbDep,
    _principal: CoachDep,
    label: Annotated[str | None, Query(max_length=40)] = None,
) -> list[AnswerExampleOut]:
    query = select(AnswerExample).where(AnswerExample.is_active.is_(True))
    if label:
        query = query.where(AnswerExample.label == label)
    rows = db.scalars(query.order_by(AnswerExample.label, AnswerExample.created_at.desc())).all()
    return [_example(row) for row in rows]


@router.get(
    "/library/candidates",
    response_model=list[CandidateOut],
    summary="Respostas que a análise avaliou como boas",
)
def library_candidates(db: DbDep, _principal: ManagerDep) -> list[CandidateOut]:
    return [
        CandidateOut(**item, label_name=label_pt(item["label"]))
        for item in coach.library_candidates(db)
    ]


@router.post(
    "/library",
    response_model=AnswerExampleOut,
    status_code=201,
    summary="Guardar uma boa resposta na biblioteca",
)
def add_to_library(
    body: ExampleIn, request: Request, db: DbDep, principal: ManagerDep
) -> AnswerExampleOut:
    conversation = _conversation(db, principal, body.conversation_id)
    try:
        example = coach.example_from_message(
            db,
            conversation,
            body.message_index,
            label=body.label,
            title=body.title,
            note=body.note,
            created_by=principal.user_id,
        )
    except coach.CoachError as exc:
        raise Unprocessable(str(exc), code="coach_invalido") from exc
    db.flush()
    record_audit(
        db,
        tenant_id=principal.tenant_id,
        action=AuditAction.SETTINGS_UPDATED,
        principal=principal,
        resource_type="answer_example",
        resource_id=example.id,
        details={"rotulo": body.label},
        **request_meta(request),
    )
    db.commit()
    db.refresh(example)
    return _example(example)


@router.patch("/library/{example_id}", response_model=AnswerExampleOut, summary="Alterar exemplo")
def update_example(
    example_id: uuid.UUID, body: ExampleUpdate, db: DbDep, _principal: ManagerDep
) -> AnswerExampleOut:
    example = db.get(AnswerExample, example_id)
    if example is None:
        raise NotFound("Exemplo não encontrado.")
    if body.label is not None:
        if body.label not in coach.COACH_LABELS:
            raise Unprocessable("Situação desconhecida.", code="coach_invalido")
        example.label = body.label
    if body.title is not None:
        example.title = body.title.strip()
    if body.note is not None:
        example.note = body.note.strip()
    if body.is_active is not None:
        example.is_active = body.is_active
    db.commit()
    db.refresh(example)
    return _example(example)


@router.delete("/library/{example_id}", status_code=204, summary="Tirar da biblioteca")
def delete_example(example_id: uuid.UUID, db: DbDep, _principal: ManagerDep) -> Response:
    example = db.get(AnswerExample, example_id)
    if example is None:
        raise NotFound("Exemplo não encontrado.")
    db.delete(example)
    db.commit()
    return Response(status_code=204)


# ---------------------------------------------------------------- feedback por conversa
@router.get(
    "/conversations/{conversation_id}/notes",
    response_model=list[NoteOut],
    summary="Feedback da gestão sobre uma conversa",
)
def list_notes(conversation_id: uuid.UUID, db: DbDep, principal: ReaderDep) -> list[NoteOut]:
    conversation = _conversation(db, principal, conversation_id)
    rows = db.scalars(
        select(CoachNote)
        .where(CoachNote.conversation_id == conversation.id)
        .order_by(CoachNote.created_at)
    ).all()
    if principal.is_seller_restricted:
        # O vendedor abriu: o feedback conta como lido.
        now = datetime.now(UTC)
        for row in rows:
            if row.read_at is None:
                row.read_at = now
        db.commit()
    return [NoteOut.model_validate(row) for row in rows]


@router.post(
    "/conversations/{conversation_id}/notes",
    response_model=NoteOut,
    status_code=201,
    summary="Dar feedback ao vendedor",
)
def add_note(
    conversation_id: uuid.UUID,
    body: NoteIn,
    request: Request,
    db: DbDep,
    principal: ManagerDep,
) -> NoteOut:
    """O texto é mascarado antes de ser gravado (pode citar o cliente pelo nome)."""
    conversation = _conversation(db, principal, conversation_id)
    tenant = _tenant(db, principal)
    author = db.get(User, principal.user_id) if principal.user_id else None
    note = CoachNote(
        tenant_id=principal.tenant_id,
        conversation_id=conversation.id,
        seller_id=conversation.seller_id,
        message_index=body.message_index,
        author_user_id=principal.user_id,
        author_name=author.name if author else principal.label,
        text=coach.mask_note(body.text, mask_names=tenant.get_settings().mask_person_names),
    )
    db.add(note)
    db.flush()
    record_audit(
        db,
        tenant_id=principal.tenant_id,
        action=AuditAction.SETTINGS_UPDATED,
        principal=principal,
        resource_type="coach_note",
        resource_id=note.id,
        details={"conversa": str(conversation.id)},
        **request_meta(request),
    )
    db.commit()
    db.refresh(note)
    return NoteOut.model_validate(note)


# ---------------------------------------------------------------- o vendedor sobre si mesmo
@router.get("/me", response_model=MyCoachingOut, summary="Meu desempenho e o feedback que recebi")
def my_coaching(db: DbDep, principal: CoachDep) -> MyCoachingOut:
    """O vendedor vê a própria evolução (sem precisar da visão da equipe) e o feedback da
    gestão. Quem não está ligado a um cadastro de vendedor recebe só a biblioteca."""
    library_size = len(
        db.scalars(select(AnswerExample.id).where(AnswerExample.is_active.is_(True))).all()
    )
    seller = db.get(Seller, principal.seller_id) if principal.seller_id else None
    if seller is None:
        return MyCoachingOut(performance=None, notes=[], unread_notes=0, library_size=library_size)
    data = seller_performance(db, seller)
    data["recent"] = [ConversationOut.model_validate(c) for c in data["recent"]]
    notes = db.execute(
        select(CoachNote, Conversation.customer_label)
        .join(Conversation, Conversation.id == CoachNote.conversation_id)
        .where(CoachNote.seller_id == seller.id)
        .order_by(CoachNote.created_at.desc())
        .limit(20)
    ).all()
    out = [
        MyNoteOut.model_validate(note).model_copy(update={"customer_label": label})
        for note, label in notes
    ]
    return MyCoachingOut(
        performance=SellerPerformanceOut.model_validate(data),
        notes=out,
        unread_notes=sum(1 for n in out if n.read_at is None),
        library_size=library_size,
    )
