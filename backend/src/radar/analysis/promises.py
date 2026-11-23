"""Promessas de retorno do vendedor: "vou ver e te retorno", "amanhã te mando a simulação".

Uma promessa tem prazo, contado no horário comercial da empresa: "daqui a pouco" e "agora" valem
2 horas úteis, "hoje" o fim do expediente, "amanhã" o fim do próximo dia útil, um dia da semana o
fim daquele dia e "semana que vem" o fim da semana seguinte. Sem prazo dito, uma promessa de
**voltar** ("te retorno", "te aviso", "te falo") vale 1 dia útil.

Uma promessa de **mandar** algo ("te mando os termos") só conta com prazo dito: sem prazo, o envio
costuma acontecer na hora (anexo) ou por outro canal (e-mail, assinatura digital), e o Radar não
teria como saber. Oferta ("posso te mandar amanhã?"), condição vaga ("qualquer novidade te aviso",
"te aviso cada passo") e negação não são promessa.

Este módulo só acha a promessa e o prazo; quem decide se ela foi cumprida é o pipeline, que sabe
o que conta como resposta de verdade.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from radar.tenant_settings import BusinessHours
from radar.textutil import fold

#: Promessa de voltar a falar: vale mesmo sem prazo.
_RETURN_RE = re.compile(
    r"\bte (?:retorno|dou (?:um )?retorno|aviso|falo|ligo|chamo|respondo|confirmo|atualizo)\b"
    r"|\bvolto (?:a )?(?:te )?(?:falar|chamar|procurar)\b"
    r"|\b(?:ja|logo) (?:te )?(?:retorno|volto)\b"
    r"|\bretorno (?:pra|para) (?:voce|vc|ti|a senhora|o senhor)\b"
)
#: Promessa de mandar algo: só conta com prazo dito.
_SEND_RE = re.compile(
    r"\bte (?:mando|envio|passo|encaminho|mandarei|enviarei)\b"
    r"|\b(?:vou|irei) (?:te )?(?:mandar|enviar|passar|encaminhar)\b"
    r"|\b(?:mando|envio|passo) (?:pra|para) (?:voce|vc|ti)\b"
)
#: Não é promessa: oferta, gentileza aberta, condição vaga, negação.
_NOT_A_PROMISE_RE = re.compile(
    r"\?|\bquer que\b|\bposso te\b|\bpode ser\b"
    r"|\bcada (?:passo|etapa)\b|\bqualquer (?:novidade|coisa|duvida|mudanca)\b"
    r"|\bse (?:precisar|quiser|tiver|mudar|surgir)\b|\bquando (?:quiser|precisar)\b"
    r"|\b(?:fico|estou|sigo) a disposicao\b"
    # Negação colada na promessa ("não te retorno hoje", "não vou te mandar"); "hoje não
    # consigo, amanhã te mando" continua sendo promessa.
    r"|\bnao (?:vou |posso |consigo |prometo )?(?:te )?(?:retorn|mand|envi|pass|avis|fal|lig)\w*"
    r"|\bnao te prometo\b"
)
_CLAUSE_RE = re.compile(r"[.!?;\n]")

_SOON_RE = re.compile(
    r"\b(?:daqui a pouco|ja ja|em seguida|agorinha|agora|rapidinho|em instantes"
    r"|em (?:uns |alguns )?\d+ ?(?:min|minutos)"
    r"|um minut\w*|um (?:instante|momento|segundinho|segundo)|ja te)\b"
)
_HOURS_RE = re.compile(r"\b(?:em|ate|daqui a) (\d{1,2}) ?(?:h|hora|horas)\b")
_TODAY_RE = re.compile(
    r"\b(?:ainda )?hoje\b|\bmais tarde\b|\bfim do dia\b|\bfinal do dia\b|\bdepois do almoco\b"
    r"|\b(?:a|de) tarde\b|\ba noite\b"
)
_TOMORROW_RE = re.compile(r"\bamanha\b")
_NEXT_WEEK_RE = re.compile(r"\b(?:semana que vem|proxima semana)\b")
_THIS_WEEK_RE = re.compile(r"\b(?:essa|esta|nessa|nesta) semana\b")
_WEEKDAYS = {
    "segunda": 0,
    "terca": 1,
    "quarta": 2,
    "quinta": 3,
    "sexta": 4,
    "sabado": 5,
    "domingo": 6,
}
_WEEKDAY_RE = re.compile(r"\b(segunda|terca|quarta|quinta|sexta|sabado|domingo)(?:-feira)?\b")
#: Prazo de "daqui a pouco", em minutos úteis.
SOON_MINUTES = 120
#: Até quantos caracteres do verbo o prazo pode estar ("amanhã cedo, sem falta, te mando").
_NEAR = 30


_TIME_RES = (
    _HOURS_RE,
    _SOON_RE,
    _TOMORROW_RE,
    _WEEKDAY_RE,
    _NEXT_WEEK_RE,
    _THIS_WEEK_RE,
    _TODAY_RE,
)


def _has_time(text: str) -> bool:
    return any(regex.search(text) for regex in _TIME_RES)


@dataclass(frozen=True, slots=True)
class Promise:
    message_index: int
    #: Trecho da promessa no texto (mascarado) da mensagem.
    start: int
    end: int
    evidence: str
    deadline: datetime
    #: Como o prazo aparece para a gestão: "para amanhã", "para hoje", "sem prazo dito"…
    when: str
    #: ``retorno`` (voltar a falar) ou ``envio`` (mandar algo).
    kind: str


# ---------------------------------------------------------------- calendário útil
def _closes(day: date, hours: BusinessHours, zone: ZoneInfo) -> datetime:
    end = hours.end if hours.end > hours.start else time(23, 59)
    return datetime.combine(day, end, tzinfo=zone)


def _business_day_from(day: date, hours: BusinessHours) -> date:
    """O próprio dia, se for útil, ou o próximo dia útil."""
    for _ in range(8):
        if day.weekday() in hours.weekdays:
            return day
        day += timedelta(days=1)
    return day


def _end_of_business(day: date, hours: BusinessHours, zone: ZoneInfo) -> datetime:
    return _closes(_business_day_from(day, hours), hours, zone)


def add_business_minutes(
    start: datetime, minutes: int, hours: BusinessHours, zone: ZoneInfo
) -> datetime:
    """``start`` mais ``minutes`` dentro do horário de atendimento."""
    local = start.astimezone(zone)
    remaining = timedelta(minutes=minutes)
    day = local.date()
    for _ in range(400):
        if day.weekday() in hours.weekdays:
            opens = datetime.combine(day, hours.start, tzinfo=zone)
            closes = _closes(day, hours, zone)
            begin = max(local, opens)
            if begin < closes:
                available = closes - begin
                if remaining <= available:
                    return begin + remaining
                remaining -= available
        day += timedelta(days=1)
        local = datetime.combine(day, time(), tzinfo=zone)
    return local


def _deadline(
    folded: str, sent_at: datetime, kind: str, hours: BusinessHours, zone: ZoneInfo
) -> tuple[datetime, str] | None:
    local = sent_at.astimezone(zone)
    today = local.date()
    if match := _HOURS_RE.search(folded):
        amount = int(match.group(1))
        return add_business_minutes(sent_at, amount * 60, hours, zone), f"em {amount} h"
    if _SOON_RE.search(folded):
        return add_business_minutes(sent_at, SOON_MINUTES, hours, zone), "em seguida"
    if _TOMORROW_RE.search(folded):
        return _end_of_business(today + timedelta(days=1), hours, zone), "para amanhã"
    if match := _WEEKDAY_RE.search(folded):
        target = _WEEKDAYS[match.group(1)]
        ahead = (target - today.weekday()) % 7 or 7
        name = match.group(1).replace("terca", "terça").replace("sabado", "sábado")
        return _end_of_business(today + timedelta(days=ahead), hours, zone), f"para {name}"
    if _NEXT_WEEK_RE.search(folded):
        monday = today + timedelta(days=7 - today.weekday())
        last = max((d for d in hours.weekdays if d <= 6), default=4)
        return _closes(monday + timedelta(days=last), hours, zone), "para a semana que vem"
    if _THIS_WEEK_RE.search(folded):
        monday = today - timedelta(days=today.weekday())
        last = max((d for d in hours.weekdays if d <= 6), default=4)
        end = _closes(monday + timedelta(days=last), hours, zone)
        if end > local:
            return end, "para esta semana"
    if _TODAY_RE.search(folded):
        closes = _end_of_business(today, hours, zone)
        if closes > local:
            return closes, "para hoje"
        # Prometeu "hoje" depois do expediente: vale o fim do próximo dia útil.
        return _end_of_business(today + timedelta(days=1), hours, zone), "para hoje"
    if kind == "retorno":
        day = datetime.combine(today, hours.start), datetime.combine(today, hours.end)
        length = int((day[1] - day[0]).total_seconds() // 60) if hours.end > hours.start else 1439
        return (
            add_business_minutes(sent_at, length, hours, zone),
            "sem prazo dito (vale 1 dia útil)",
        )
    return None


def find_promise(
    index: int, text: str, sent_at: datetime, hours: BusinessHours, zone: ZoneInfo
) -> Promise | None:
    """A promessa de retorno de uma mensagem do vendedor (a última, se houver mais de uma)."""
    folded = fold(text)
    found: Promise | None = None
    for regex, kind in ((_RETURN_RE, "retorno"), (_SEND_RE, "envio")):
        for match in regex.finditer(folded):
            left = max((m.end() for m in _CLAUSE_RE.finditer(folded, 0, match.start())), default=0)
            right_match = _CLAUSE_RE.search(folded, match.end())
            right = right_match.end() if right_match else len(folded)
            clause = folded[left:right]
            if _NOT_A_PROMISE_RE.search(clause):
                continue
            # O prazo tem de estar perto do verbo: em "depois te mando, mas corre que tem 3
            # pessoas querendo, se não der sinal hoje já era", o "hoje" é do cliente. O que vem
            # depois de ":" é o conteúdo, não o prazo.
            colon = folded.find(":", match.end(), right)
            stop = colon if colon >= 0 else right
            near = folded[max(left, match.start() - _NEAR) : min(stop, match.end() + _NEAR)]
            delivered = (
                kind == "envio"
                and colon >= 0
                and re.search(r"[a-z0-9]", folded[colon + 1 :]) is not None
            )
            if delivered and (not _has_time(near) or _SOON_RE.search(near)):
                # "Já te passo os horários: terça 14h ou quinta 10h" e "segue o que te passo
                # agora: R$ 900" entregam na hora; "te mando amanhã: já pedi" ainda é promessa.
                continue
            timed = _deadline(near, sent_at, kind, hours, zone)
            if timed is None:
                continue
            deadline, when = timed
            if found is None or match.start() > found.start:
                found = Promise(
                    message_index=index,
                    start=left,
                    end=right,
                    evidence=text[left:right].strip(" .!;\n"),
                    deadline=deadline,
                    when=when,
                    kind=kind,
                )
    return found
