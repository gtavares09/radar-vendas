"""Integrações: webhooks de saída assinados e canais de alerta (e-mail e Telegram)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from radar.api.deps import DbDep, SettingsDep, request_meta, require
from radar.api.errors import NotFound, Unprocessable
from radar.auth.principal import Permission, Principal
from radar.db.models import (
    NotificationChannel,
    Seller,
    Tenant,
    WebhookDelivery,
    WebhookEndpoint,
    WhatsAppCloudNumber,
)
from radar.integrations import whatsapp_cloud
from radar.logs import get_logger
from radar.services import digest, notifications, webhooks
from radar.services.audit import AuditAction, record_audit

router = APIRouter(prefix="/integrations", tags=["integrações"])
#: Endereço público que a Meta chama (sem login; a assinatura é a autenticação).
cloud_webhook_router = APIRouter(prefix="/integrations/whatsapp-cloud", include_in_schema=False)
log = get_logger(__name__)

AdminDep = Annotated[Principal, Depends(require(Permission.SETTINGS_MANAGE))]
#: ``nenhum``: o canal não recebe avisos de alerta (fica só para o resumo semanal).
SeverityName = Literal["critico", "atencao", "info", "nenhum"]


# ---------------------------------------------------------------- esquemas
class EventOut(BaseModel):
    name: str
    description: str


class IntegrationStatusOut(BaseModel):
    """O que está configurado no servidor (``.env``), para o painel explicar o que falta."""

    email: bool
    telegram: bool
    whatsapp_cloud: bool
    webhook_private_hosts: bool
    events: list[EventOut]


def _events(value: list[str]) -> list[str]:
    unknown = sorted(set(value) - set(webhooks.EVENTS))
    if unknown:
        raise ValueError(f"eventos desconhecidos: {', '.join(unknown)}")
    if not value:
        raise ValueError("escolha pelo menos um evento")
    return sorted(set(value))


class WebhookIn(BaseModel):
    url: str = Field(max_length=500)
    description: str = Field(default="", max_length=200)
    events: list[str] = Field(default_factory=lambda: sorted(webhooks.EVENTS))
    is_active: bool = True

    _check_events = field_validator("events")(_events)


class WebhookUpdate(BaseModel):
    url: str | None = Field(default=None, max_length=500)
    description: str | None = Field(default=None, max_length=200)
    events: list[str] | None = None
    is_active: bool | None = None
    #: Gera um segredo novo (o antigo deixa de valer na hora).
    rotate_secret: bool = False

    @field_validator("events")
    @classmethod
    def _check(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _events(value)


class WebhookOut(BaseModel):
    id: uuid.UUID
    url: str
    description: str
    events: list[str]
    is_active: bool
    created_at: datetime
    last_success_at: datetime | None
    last_failure_at: datetime | None
    consecutive_failures: int
    #: O segredo completo só aparece ao criar ou ao gerar um novo.
    secret: str | None = None


class DeliveryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    endpoint_id: uuid.UUID
    event: str
    status: str
    attempts: int
    response_status: int | None
    error: str
    created_at: datetime
    delivered_at: datetime | None
    next_attempt_at: datetime | None


class ChannelIn(BaseModel):
    kind: Literal["email", "telegram"]
    name: str = Field(default="", max_length=120)
    #: E-mails separados por vírgula, ou o chat_id do Telegram.
    target: str = Field(min_length=1, max_length=1000)
    min_severity: SeverityName = "critico"
    alert_types: list[str] = Field(default_factory=list)
    is_active: bool = True
    #: Recebe o resumo da semana toda segunda às 8h (fuso da empresa).
    weekly_digest: bool = False


class ChannelUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    target: str | None = Field(default=None, min_length=1, max_length=1000)
    min_severity: SeverityName | None = None
    alert_types: list[str] | None = None
    is_active: bool | None = None
    weekly_digest: bool | None = None


class ChannelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    name: str
    target: str
    min_severity: str
    alert_types: list[str]
    is_active: bool
    created_at: datetime
    last_sent_at: datetime | None
    last_error: str
    weekly_digest: bool
    last_digest_at: datetime | None


class DigestPreviewOut(BaseModel):
    """O resumo da última semana completa, como sairia agora."""

    subject: str
    body: str
    #: Semana sem nenhum movimento: na segunda, nada é enviado.
    empty: bool


class TestResultOut(BaseModel):
    ok: bool
    detail: str = ""


# ---------------------------------------------------------------- estado
@router.get("/status", response_model=IntegrationStatusOut, summary="O que está configurado")
def status(settings: SettingsDep, _principal: AdminDep) -> IntegrationStatusOut:
    return IntegrationStatusOut(
        email=bool(settings.smtp_host),
        telegram=settings.telegram_bot_token is not None,
        whatsapp_cloud=settings.whatsapp_cloud_app_secret is not None
        and settings.whatsapp_cloud_verify_token is not None,
        webhook_private_hosts=settings.webhook_allow_private_hosts,
        events=[EventOut(name=k, description=v) for k, v in webhooks.EVENTS.items()],
    )


# ---------------------------------------------------------------- webhooks
def _webhook_out(row: WebhookEndpoint, secret: str | None = None) -> WebhookOut:
    """Nunca lê o segredo da linha: ele só sai quando acabou de ser gerado."""
    return WebhookOut(
        id=row.id,
        url=row.url,
        description=row.description,
        events=row.events,
        is_active=row.is_active,
        created_at=row.created_at,
        last_success_at=row.last_success_at,
        last_failure_at=row.last_failure_at,
        consecutive_failures=row.consecutive_failures,
        secret=secret,
    )


def _endpoint(db: DbDep, endpoint_id: uuid.UUID) -> WebhookEndpoint:
    row = db.get(WebhookEndpoint, endpoint_id)
    if row is None:
        raise NotFound("Webhook não encontrado.")
    return row


def _checked_url(url: str, settings: SettingsDep) -> str:
    try:
        return webhooks.validate_url(url, settings)
    except webhooks.WebhookUrlError as exc:
        raise Unprocessable(str(exc), code="webhook_url_invalida") from exc


@router.get("/webhooks", response_model=list[WebhookOut], summary="Listar webhooks")
def list_webhooks(db: DbDep, _principal: AdminDep) -> list[WebhookOut]:
    rows = db.scalars(select(WebhookEndpoint).order_by(WebhookEndpoint.created_at)).all()
    return [_webhook_out(row) for row in rows]


@router.post("/webhooks", response_model=WebhookOut, status_code=201, summary="Criar webhook")
def create_webhook(
    body: WebhookIn, request: Request, db: DbDep, settings: SettingsDep, principal: AdminDep
) -> WebhookOut:
    """O segredo da assinatura aparece **uma única vez**, nesta resposta."""
    secret = webhooks.new_secret()
    row = WebhookEndpoint(
        tenant_id=principal.tenant_id,
        url=_checked_url(body.url, settings),
        description=body.description.strip(),
        secret=secret,
        events=body.events,
        is_active=body.is_active,
        created_by_user_id=principal.user_id,
    )
    db.add(row)
    db.flush()
    record_audit(
        db,
        tenant_id=principal.tenant_id,
        action=AuditAction.WEBHOOK_SAVED,
        principal=principal,
        resource_type="webhook",
        resource_id=row.id,
        details={"eventos": body.events, "criado": True},
        **request_meta(request),
    )
    db.commit()
    return _webhook_out(row, secret)


@router.patch("/webhooks/{endpoint_id}", response_model=WebhookOut, summary="Alterar webhook")
def update_webhook(
    endpoint_id: uuid.UUID,
    body: WebhookUpdate,
    request: Request,
    db: DbDep,
    settings: SettingsDep,
    principal: AdminDep,
) -> WebhookOut:
    row = _endpoint(db, endpoint_id)
    if body.url is not None:
        row.url = _checked_url(body.url, settings)
    if body.description is not None:
        row.description = body.description.strip()
    if body.events is not None:
        row.events = body.events
    if body.is_active is not None:
        row.is_active = body.is_active
        if body.is_active:
            row.consecutive_failures = 0
    secret = webhooks.new_secret() if body.rotate_secret else None
    if secret is not None:
        row.secret = secret
    record_audit(
        db,
        tenant_id=principal.tenant_id,
        action=AuditAction.WEBHOOK_SAVED,
        principal=principal,
        resource_type="webhook",
        resource_id=row.id,
        details={"segredo_novo": secret is not None},
        **request_meta(request),
    )
    db.commit()
    db.refresh(row)
    return _webhook_out(row, secret)


@router.delete("/webhooks/{endpoint_id}", status_code=204, summary="Excluir webhook")
def delete_webhook(
    endpoint_id: uuid.UUID, request: Request, db: DbDep, principal: AdminDep
) -> Response:
    row = _endpoint(db, endpoint_id)
    db.delete(row)
    record_audit(
        db,
        tenant_id=principal.tenant_id,
        action=AuditAction.WEBHOOK_DELETED,
        principal=principal,
        resource_type="webhook",
        resource_id=endpoint_id,
        **request_meta(request),
    )
    db.commit()
    return Response(status_code=204)


@router.post(
    "/webhooks/{endpoint_id}/test", response_model=DeliveryOut, summary="Enviar um evento de teste"
)
async def send_test_webhook(endpoint_id: uuid.UUID, db: DbDep, principal: AdminDep) -> DeliveryOut:
    """Manda um ``ping`` assinado na hora e devolve o resultado da entrega."""
    row = _endpoint(db, endpoint_id)
    delivery = WebhookDelivery(
        tenant_id=principal.tenant_id,
        endpoint_id=row.id,
        event=webhooks.PING,
        payload={
            "id": str(uuid.uuid4()),
            "evento": webhooks.PING,
            "criado_em": datetime.now(UTC).isoformat(),
            "empresa": str(principal.tenant_id),
            "dados": {"mensagem": "Teste do Radar de Vendas: a assinatura e o endereço funcionam."},
        },
    )
    db.add(delivery)
    db.commit()
    await run_in_threadpool(webhooks.deliver, delivery.id, principal.tenant_id)
    db.expire_all()
    return DeliveryOut.model_validate(db.get(WebhookDelivery, delivery.id))


@router.get(
    "/webhooks/{endpoint_id}/deliveries",
    response_model=list[DeliveryOut],
    summary="Últimas entregas de um webhook",
)
def list_deliveries(
    endpoint_id: uuid.UUID,
    db: DbDep,
    _principal: AdminDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[DeliveryOut]:
    _endpoint(db, endpoint_id)
    rows = db.scalars(
        select(WebhookDelivery)
        .where(WebhookDelivery.endpoint_id == endpoint_id)
        .order_by(WebhookDelivery.created_at.desc())
        .limit(limit)
    ).all()
    return [DeliveryOut.model_validate(row) for row in rows]


@router.post(
    "/deliveries/{delivery_id}/resend", response_model=DeliveryOut, summary="Reenviar uma entrega"
)
def resend_delivery(delivery_id: uuid.UUID, db: DbDep, principal: AdminDep) -> DeliveryOut:
    delivery = db.get(WebhookDelivery, delivery_id)
    if delivery is None:
        raise NotFound("Entrega não encontrada.")
    webhooks.resend(db, delivery)
    db.commit()
    webhooks.dispatch([delivery.id], principal.tenant_id)
    db.expire_all()
    return DeliveryOut.model_validate(db.get(WebhookDelivery, delivery_id))


# ---------------------------------------------------------------- canais de alerta
def _channel(db: DbDep, channel_id: uuid.UUID) -> NotificationChannel:
    row = db.get(NotificationChannel, channel_id)
    if row is None:
        raise NotFound("Canal não encontrado.")
    return row


def _target(kind: str, target: str) -> str:
    try:
        return notifications.validate_target(kind, target)
    except ValueError as exc:
        raise Unprocessable(str(exc), code="destino_invalido") from exc


@router.get("/channels", response_model=list[ChannelOut], summary="Listar canais de alerta")
def list_channels(db: DbDep, _principal: AdminDep) -> list[ChannelOut]:
    rows = db.scalars(select(NotificationChannel).order_by(NotificationChannel.created_at)).all()
    return [ChannelOut.model_validate(row) for row in rows]


@router.post(
    "/channels", response_model=ChannelOut, status_code=201, summary="Criar canal de alerta"
)
def create_channel(body: ChannelIn, request: Request, db: DbDep, principal: AdminDep) -> ChannelOut:
    row = NotificationChannel(
        tenant_id=principal.tenant_id,
        kind=body.kind,
        name=body.name.strip() or ("E-mail" if body.kind == "email" else "Telegram"),
        target=_target(body.kind, body.target),
        min_severity=body.min_severity,
        alert_types=sorted(set(body.alert_types)),
        is_active=body.is_active,
        weekly_digest=body.weekly_digest,
    )
    db.add(row)
    db.flush()
    record_audit(
        db,
        tenant_id=principal.tenant_id,
        action=AuditAction.SETTINGS_UPDATED,
        principal=principal,
        resource_type="notification_channel",
        resource_id=row.id,
        details={"canal": body.kind, "criado": True},
        **request_meta(request),
    )
    db.commit()
    return ChannelOut.model_validate(row)


@router.patch("/channels/{channel_id}", response_model=ChannelOut, summary="Alterar canal")
def update_channel(
    channel_id: uuid.UUID, body: ChannelUpdate, request: Request, db: DbDep, principal: AdminDep
) -> ChannelOut:
    row = _channel(db, channel_id)
    if body.name is not None:
        row.name = body.name.strip() or row.name
    if body.target is not None:
        row.target = _target(row.kind, body.target)
    if body.min_severity is not None:
        row.min_severity = body.min_severity
    if body.alert_types is not None:
        row.alert_types = sorted(set(body.alert_types))
    if body.is_active is not None:
        row.is_active = body.is_active
    if body.weekly_digest is not None:
        row.weekly_digest = body.weekly_digest
    record_audit(
        db,
        tenant_id=principal.tenant_id,
        action=AuditAction.SETTINGS_UPDATED,
        principal=principal,
        resource_type="notification_channel",
        resource_id=row.id,
        **request_meta(request),
    )
    db.commit()
    db.refresh(row)
    return ChannelOut.model_validate(row)


@router.delete("/channels/{channel_id}", status_code=204, summary="Excluir canal")
def delete_channel(
    channel_id: uuid.UUID, request: Request, db: DbDep, principal: AdminDep
) -> Response:
    db.delete(_channel(db, channel_id))
    record_audit(
        db,
        tenant_id=principal.tenant_id,
        action=AuditAction.SETTINGS_UPDATED,
        principal=principal,
        resource_type="notification_channel",
        resource_id=channel_id,
        details={"excluido": True},
        **request_meta(request),
    )
    db.commit()
    return Response(status_code=204)


@router.post(
    "/channels/{channel_id}/test", response_model=TestResultOut, summary="Enviar aviso de teste"
)
async def send_test_channel(
    channel_id: uuid.UUID, db: DbDep, settings: SettingsDep, _principal: AdminDep
) -> TestResultOut:
    row = _channel(db, channel_id)
    try:
        await run_in_threadpool(notifications.send, row, notifications.sample_notice(), settings)
    except (notifications.NotificationError, ValueError) as exc:
        row.last_error = str(exc)[:500]
        db.commit()
        return TestResultOut(ok=False, detail=str(exc))
    row.last_error = ""
    db.commit()
    return TestResultOut(ok=True, detail="Aviso de teste enviado.")


@router.get("/digest/preview", response_model=DigestPreviewOut, summary="Prévia do resumo semanal")
def preview_digest(db: DbDep, settings: SettingsDep, principal: AdminDep) -> DigestPreviewOut:
    """O resumo da última semana completa (segunda a domingo), como os canais recebem."""
    tenant = db.get(Tenant, principal.tenant_id)
    if tenant is None:
        raise NotFound("Empresa não encontrada.")
    notice = digest.build_digest(db, tenant, settings)
    if notice is None:
        return DigestPreviewOut(
            subject="",
            body="A última semana não teve conversas, vendas nem alertas em aberto: "
            "nesse caso o resumo não é enviado.",
            empty=True,
        )
    return DigestPreviewOut(subject=notice.subject, body=notice.body, empty=False)


@router.post(
    "/channels/{channel_id}/digest",
    response_model=TestResultOut,
    summary="Enviar o resumo semanal agora",
)
async def send_digest_now(
    channel_id: uuid.UUID, db: DbDep, settings: SettingsDep, principal: AdminDep
) -> TestResultOut:
    """Manda o resumo da última semana para este canal agora. Não muda o envio de segunda."""
    row = _channel(db, channel_id)
    tenant = db.get(Tenant, principal.tenant_id)
    if tenant is None:
        raise NotFound("Empresa não encontrada.")
    notice = digest.build_digest(db, tenant, settings)
    if notice is None:
        return TestResultOut(ok=False, detail="A última semana não teve movimento para resumir.")
    try:
        await run_in_threadpool(notifications.send, row, notice, settings)
    except (notifications.NotificationError, ValueError) as exc:
        row.last_error = str(exc)[:500]
        db.commit()
        return TestResultOut(ok=False, detail=str(exc))
    row.last_error, row.last_sent_at = "", datetime.now(UTC)
    db.commit()
    return TestResultOut(ok=True, detail="Resumo da semana enviado.")


# ---------------------------------------------------------------- WhatsApp Cloud API
class CloudNumberIn(BaseModel):
    phone_number_id: str = Field(min_length=3, max_length=40, pattern=r"^\d+$")
    seller_id: uuid.UUID
    #: O número em si só serve para mostrar os 4 últimos dígitos; não é guardado inteiro.
    display_phone: str = Field(default="", max_length=30)


class CloudNumberOut(BaseModel):
    id: uuid.UUID
    phone_number_id: str
    seller_id: uuid.UUID
    seller_name: str
    phone_tail: str
    is_active: bool
    last_event_at: datetime | None


@router.get(
    "/whatsapp-cloud/numbers",
    response_model=list[CloudNumberOut],
    summary="Números da WhatsApp Cloud API",
)
def list_cloud_numbers(db: DbDep, _principal: AdminDep) -> list[CloudNumberOut]:
    rows = db.scalars(select(WhatsAppCloudNumber).order_by(WhatsAppCloudNumber.created_at)).all()
    return [CloudNumberOut.model_validate(item) for item in whatsapp_cloud.numbers_for(rows)]


@router.post(
    "/whatsapp-cloud/numbers",
    response_model=CloudNumberOut,
    status_code=201,
    summary="Ligar um número da Cloud API a um vendedor",
)
def create_cloud_number(
    body: CloudNumberIn, request: Request, db: DbDep, principal: AdminDep
) -> CloudNumberOut:
    seller = db.get(Seller, body.seller_id)
    if seller is None:
        raise NotFound("Vendedor não encontrado.")
    taken = db.execute(
        select(WhatsAppCloudNumber.id)
        .where(WhatsAppCloudNumber.phone_number_id == body.phone_number_id)
        .execution_options(skip_tenant_filter=True)
    ).first()
    if taken is not None:
        raise Unprocessable("Este número já está ligado a um vendedor.", code="numero_em_uso")
    row = WhatsAppCloudNumber(
        tenant_id=principal.tenant_id,
        phone_number_id=body.phone_number_id,
        seller_id=seller.id,
        phone_tail=whatsapp_cloud.phone_tail(body.display_phone),
    )
    db.add(row)
    db.flush()
    record_audit(
        db,
        tenant_id=principal.tenant_id,
        action=AuditAction.SETTINGS_UPDATED,
        principal=principal,
        resource_type="whatsapp_cloud_number",
        resource_id=row.id,
        details={"vendedor": str(seller.id)},
        **request_meta(request),
    )
    db.commit()
    db.refresh(row)
    return CloudNumberOut.model_validate(whatsapp_cloud.numbers_for([row])[0])


@router.delete("/whatsapp-cloud/numbers/{number_id}", status_code=204, summary="Desligar um número")
def delete_cloud_number(
    number_id: uuid.UUID, request: Request, db: DbDep, principal: AdminDep
) -> Response:
    row = db.get(WhatsAppCloudNumber, number_id)
    if row is None:
        raise NotFound("Número não encontrado.")
    db.delete(row)
    record_audit(
        db,
        tenant_id=principal.tenant_id,
        action=AuditAction.SETTINGS_UPDATED,
        principal=principal,
        resource_type="whatsapp_cloud_number",
        resource_id=number_id,
        details={"excluido": True},
        **request_meta(request),
    )
    db.commit()
    return Response(status_code=204)


@cloud_webhook_router.get("/webhook")
def cloud_verify(request: Request, settings: SettingsDep) -> PlainTextResponse:
    """Verificação do endereço pela Meta (``hub.mode=subscribe``)."""
    answer = whatsapp_cloud.challenge_response(dict(request.query_params), settings)
    if answer is None:
        raise NotFound("Não encontrado.")
    return PlainTextResponse(answer)


@cloud_webhook_router.post("/webhook")
async def cloud_webhook(request: Request, settings: SettingsDep) -> dict[str, object]:
    """Eventos da Cloud API. Sem assinatura válida, 401; o resto sempre 200 (a Meta reenvia)."""
    import json

    raw = await request.body()
    if not whatsapp_cloud.valid_signature(
        raw, request.headers.get("x-hub-signature-256"), settings
    ):
        from radar.api.errors import Unauthorized

        raise Unauthorized("Assinatura inválida.")
    try:
        body = json.loads(raw)
    except ValueError:
        return {"ok": False, "motivo": "json_invalido"}
    if not isinstance(body, dict):
        return {"ok": False, "motivo": "formato_inesperado"}
    outcomes = await run_in_threadpool(whatsapp_cloud.handle_payload, body, settings)
    log.debug("whatsapp_cloud_evento", resultado=outcomes)
    return {"ok": True, "resultado": outcomes}
