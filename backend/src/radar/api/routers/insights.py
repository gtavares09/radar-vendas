"""Indicadores do painel: visão geral e desempenho por vendedor."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from radar.api.deps import DbDep, SettingsDep, require
from radar.api.errors import NotFound
from radar.api.schemas.conversations import ConversationOut, SellerBrief
from radar.auth.principal import Permission, Principal
from radar.db.models import Seller, Tenant
from radar.services.analysis import get_router, llm_mode
from radar.services.insights import overview, seller_performance, team_insights

router = APIRouter(tags=["visão geral"])

AnalystDep = Annotated[Principal, Depends(require(Permission.ANALYTICS_READ))]


class WeekOut(BaseModel):
    week_start: date
    conversations: int
    average_score: float | None
    critical_alerts: int


class SellerSummaryOut(BaseModel):
    seller_id: uuid.UUID
    name: str
    conversations: int
    average_score: float | None
    open_alerts: int
    critical_alerts: int


class TypeCountOut(BaseModel):
    type: str
    label: str
    count: int


class LLMStatusOut(BaseModel):
    """Como a análise está rodando: sem LLM, o Radar perde boa parte do que é dito de outro
    jeito (ver EVALS.md), e o painel avisa a gestão."""

    #: ``cloud`` | ``local`` | ``off`` (o da empresa, ou o do servidor quando ela herda).
    mode: str
    #: O que a empresa escolheu nas configurações (``herdar`` segue o servidor).
    tenant_mode: str
    #: Há algum provedor configurado para esse modo (chave de API ou Ollama).
    available: bool
    providers: list[str]


class OverviewOut(BaseModel):
    period_days: int
    #: Data da atividade mais recente da empresa: o período conta a partir dela.
    reference_date: date
    conversations_analyzed: int
    average_score: float | None
    open_alerts: dict[str, int]
    weekly: list[WeekOut]
    sellers: list[SellerSummaryOut]
    alert_types: list[TypeCountOut]
    llm: LLMStatusOut


class ObjectionStatsOut(BaseModel):
    type: str
    label: str
    total: int
    bem: int
    parcial: int
    mal: int
    sem_resposta: int


class CriterionAverageOut(BaseModel):
    id: str
    label: str
    average_points: float
    maximum: int


class SellerSalesOut(BaseModel):
    won: int
    lost: int
    #: Ganhas sobre as vendas com resultado, em % (``None`` sem nenhuma).
    win_rate: int | None
    #: Soma do valor das vendas ganhas que têm valor (R$).
    won_value: float | None
    #: Vendas em aberto com chance alta.
    open_high: int


class SellerPerformanceOut(BaseModel):
    seller: SellerBrief
    sales: SellerSalesOut
    conversations: int
    average_score: float | None
    weekly: list[WeekOut]
    alerts_by_type: list[TypeCountOut]
    objections: list[ObjectionStatsOut]
    criteria: list[CriterionAverageOut]
    #: Pontos a melhorar mais repetidos nas análises (vêm do LLM).
    improvements: list[str]
    recent: list[ConversationOut]


@router.get("/overview", response_model=OverviewOut, summary="Visão geral da empresa")
def get_overview(
    db: DbDep,
    principal: AnalystDep,
    settings: SettingsDep,
    days: Annotated[int, Query(ge=7, le=365, description="Tamanho do período, em dias")] = 30,
) -> OverviewOut:
    tenant = db.get(Tenant, principal.tenant_id)
    if tenant is None:
        raise NotFound("Empresa não encontrada.")
    mode = llm_mode(tenant, settings)
    router = get_router(mode)
    providers = [provider.name for provider in router.providers] if router is not None else []
    return OverviewOut.model_validate(
        {
            **overview(db, days=days),
            "llm": {
                "mode": mode,
                "tenant_mode": tenant.get_settings().llm_mode,
                "available": router is not None,
                "providers": providers,
            },
        }
    )


@router.get(
    "/sellers/{seller_id}/performance",
    response_model=SellerPerformanceOut,
    summary="Desempenho de um vendedor",
)
def get_seller_performance(
    seller_id: uuid.UUID, db: DbDep, principal: AnalystDep
) -> SellerPerformanceOut:
    seller = db.get(Seller, seller_id)
    if seller is None:
        raise NotFound("Vendedor não encontrado.")
    data = seller_performance(db, seller)
    data["recent"] = [ConversationOut.model_validate(c) for c in data["recent"]]
    return SellerPerformanceOut.model_validate(data)


class ObjectionInsightOut(BaseModel):
    type: str
    label: str
    total: int
    conversations: int
    share_of_conversations: int
    bem_pct: int
    parcial_pct: int
    mal_pct: int
    sem_resposta_pct: int
    #: Teve resposta (bem ou parcial). Sem LLM, a heurística não chega a dizer "bem".
    answered_pct: int
    #: Respostas adequadas: "bem" vale 1 e "parcial" meio.
    quality_pct: int
    #: Quem se sai claramente melhor nesta objeção (3+ ocorrências, dois vendedores ou mais e
    #: pelo menos 10 pontos acima da equipe); ``None`` quando ninguém se destaca.
    best_seller: str | None
    best_seller_pct: int | None


class AlertTrendOut(BaseModel):
    type: str
    label: str
    current: int
    previous: int
    change: int


class SellerHabitsOut(BaseModel):
    seller_id: uuid.UUID
    name: str
    median_reply_minutes: float | None
    requests: int
    requests_unanswered: int


class FunnelStageOut(BaseModel):
    stage: str
    label: str
    open: int
    alta: int
    media: int
    baixa: int


class SellerSalesRowOut(SellerSalesOut):
    seller_id: uuid.UUID
    name: str


class LossReasonOut(BaseModel):
    reason: str
    label: str
    count: int


class LostVsWonOut(BaseModel):
    """Alerta ou objeção que aparece bem mais nas vendas perdidas que nas ganhas."""

    type: str
    label: str
    lost: int
    won: int
    lost_pct: int
    won_pct: int


class SalesInsightsOut(BaseModel):
    #: Vendas com resultado marcado no período (pela data do resultado).
    won: int
    lost: int
    win_rate: int | None
    previous_win_rate: int | None
    won_value: float | None
    #: Conversas do período ainda sem resultado.
    open: int
    open_high: int
    #: Sugestões do Radar esperando confirmação (todas, não só do período).
    pending_suggestions: int
    funnel: list[FunnelStageOut]
    sellers: list[SellerSalesRowOut]
    loss_reasons: list[LossReasonOut]
    #: Só com 3 vendas ganhas e 3 perdidas ou mais; é correlação, não causa.
    lost_vs_won: list[LostVsWonOut]


class TeamInsightsOut(BaseModel):
    period_days: int
    reference_date: date
    conversations: int
    previous_conversations: int
    objections: list[ObjectionInsightOut]
    alerts: list[AlertTrendOut]
    sellers: list[SellerHabitsOut]
    team_median_reply_minutes: float | None
    #: Resultado das vendas e funil das vendas em aberto.
    sales: SalesInsightsOut
    #: Frases prontas para a reunião da equipe.
    highlights: list[str]


@router.get("/insights/team", response_model=TeamInsightsOut, summary="Insights da equipe")
def get_team_insights(
    db: DbDep,
    principal: AnalystDep,
    days: Annotated[int, Query(ge=7, le=365, description="Tamanho do período, em dias")] = 30,
) -> TeamInsightsOut:
    """Objeções que mais aparecem e quem as trata melhor, alertas que subiram em relação ao
    período anterior, tempo de resposta e pedidos esquecidos por vendedor."""
    return TeamInsightsOut.model_validate(team_insights(db, days=days))
