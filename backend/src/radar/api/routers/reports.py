"""Relatórios e exportações (CSV para planilha; PDF da equipe e de cada vendedor)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import ColumnElement, select

from radar.api.deps import DbDep, request_meta, require
from radar.api.errors import NotFound
from radar.auth.principal import Permission, Principal
from radar.db.models import Alert, CoachNote, Conversation, Seller, Tenant
from radar.services import exports, reports_pdf
from radar.services.analysis import OPEN_STATUSES
from radar.services.audit import AuditAction, record_audit
from radar.services.ingestion import tenant_timezone, to_utc
from radar.services.insights import overview, seller_performance, team_insights
from radar.taxonomy import AlertStatus, ConversationStatus

router = APIRouter(prefix="/reports", tags=["relatórios"])

ExporterDep = Annotated[Principal, Depends(require(Permission.REPORTS_EXPORT))]
DateFrom = Annotated[datetime | None, Query(description="A partir de (ISO 8601)")]
DateTo = Annotated[datetime | None, Query(description="Até (ISO 8601)")]


def _tenant(db: DbDep, principal: Principal) -> Tenant:
    tenant = db.get(Tenant, principal.tenant_id)
    if tenant is None:
        raise NotFound("Empresa não encontrada.")
    return tenant


def _download(content: bytes, filename: str, media_type: str) -> Response:
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%d-%H%M")


def _audit(
    db: DbDep, request: Request, principal: Principal, kind: str, details: dict[str, object]
) -> None:
    record_audit(
        db,
        tenant_id=principal.tenant_id,
        action=AuditAction.REPORT_EXPORTED,
        principal=principal,
        resource_type="report",
        resource_id=kind,
        details=details,
        **request_meta(request),
    )
    db.commit()


@router.get(
    "/alerts.csv",
    summary="Exportar alertas (CSV)",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}}},
)
def alerts_csv(
    request: Request,
    db: DbDep,
    principal: ExporterDep,
    status: AlertStatus | None = None,
    severity: str | None = None,
    type: str | None = None,
    seller_id: uuid.UUID | None = None,
    open_only: bool = False,
    date_from: DateFrom = None,
    date_to: DateTo = None,
) -> Response:
    """Uma linha por alerta, com a evidência mascarada, o status da revisão e o responsável."""
    zone = tenant_timezone(_tenant(db, principal))
    filters: list[ColumnElement[bool]] = []
    if principal.is_seller_restricted:
        filters.append(Alert.seller_id == principal.only_seller_id)
    elif seller_id is not None:
        filters.append(Alert.seller_id == seller_id)
    if status is not None:
        filters.append(Alert.status == status)
    if open_only:
        filters.append(Alert.status.in_(OPEN_STATUSES))
    if severity is not None:
        filters.append(Alert.severity == severity)
    if type is not None:
        filters.append(Alert.type == type)
    if date_from is not None:
        filters.append(Alert.created_at >= to_utc(date_from, zone))
    if date_to is not None:
        filters.append(Alert.created_at <= to_utc(date_to, zone))
    content = exports.alerts_csv(db, filters, zone)
    _audit(db, request, principal, "alertas.csv", {"formato": "csv"})
    return _download(content, f"radar-alertas-{_stamp()}.csv", "text/csv; charset=utf-8")


@router.get(
    "/conversations.csv",
    summary="Exportar conversas (CSV)",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}}},
)
def conversations_csv(
    request: Request,
    db: DbDep,
    principal: ExporterDep,
    seller_id: uuid.UUID | None = None,
    status: ConversationStatus | None = None,
    date_from: DateFrom = None,
    date_to: DateTo = None,
) -> Response:
    """Uma linha por conversa: vendedor, cliente (pseudônimo), contagens, nota e alertas."""
    zone = tenant_timezone(_tenant(db, principal))
    filters: list[ColumnElement[bool]] = []
    if principal.is_seller_restricted:
        filters.append(Conversation.seller_id == principal.only_seller_id)
    elif seller_id is not None:
        filters.append(Conversation.seller_id == seller_id)
    if status is not None:
        filters.append(Conversation.status == status)
    if date_from is not None:
        filters.append(Conversation.last_message_at >= to_utc(date_from, zone))
    if date_to is not None:
        filters.append(Conversation.last_message_at <= to_utc(date_to, zone))
    content = exports.conversations_csv(db, filters, zone)
    _audit(db, request, principal, "conversas.csv", {"formato": "csv"})
    return _download(content, f"radar-conversas-{_stamp()}.csv", "text/csv; charset=utf-8")


PDF = "application/pdf"


@router.get(
    "/team.pdf",
    summary="Relatório da equipe (PDF)",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def team_report(
    request: Request,
    db: DbDep,
    principal: ExporterDep,
    days: Annotated[int, Query(ge=7, le=365)] = 30,
) -> Response:
    """Resumo do período, nota por semana, equipe, objeções, alertas e insights."""
    tenant = _tenant(db, principal)
    content = reports_pdf.team_pdf(
        tenant_name=tenant.name,
        overview=overview(db, days=days),
        insights=team_insights(db, days=days),
        generated_at=datetime.now(UTC).astimezone(tenant_timezone(tenant)),
    )
    _audit(db, request, principal, "equipe.pdf", {"formato": "pdf", "dias": days})
    return _download(content, f"radar-equipe-{_stamp()}.pdf", PDF)


@router.get(
    "/sellers/{seller_id}.pdf",
    summary="Relatório de um vendedor (PDF)",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
def seller_report(
    seller_id: uuid.UUID, request: Request, db: DbDep, principal: ExporterDep
) -> Response:
    seller = db.get(Seller, seller_id)
    if seller is None:
        raise NotFound("Vendedor não encontrado.")
    tenant = _tenant(db, principal)
    zone = tenant_timezone(tenant)
    notes = [
        {"created_at": n.created_at.astimezone(zone), "author_name": n.author_name, "text": n.text}
        for n in db.scalars(
            select(CoachNote)
            .where(CoachNote.seller_id == seller.id)
            .order_by(CoachNote.created_at.desc())
            .limit(10)
        )
    ]
    performance = seller_performance(db, seller)
    performance["seller"] = {"id": seller.id, "display_name": seller.display_name}
    content = reports_pdf.seller_pdf(
        tenant_name=tenant.name,
        performance=performance,
        notes=notes,
        generated_at=datetime.now(UTC).astimezone(zone),
    )
    _audit(db, request, principal, "vendedor.pdf", {"formato": "pdf", "vendedor": str(seller.id)})
    return _download(content, f"radar-vendedor-{_stamp()}.pdf", PDF)
