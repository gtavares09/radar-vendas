"""Análise de uma conversa sem banco nem API: export (ou texto colado) → máscara → análise.

É o mesmo caminho do pipeline do worker (parser do export, identificação de vendedor e cliente,
detector de dados pessoais em camadas, playbook e análise em camadas), só que em memória: nada é
gravado e o texto original não sai deste processo. Quem usa:

- a CLI (``radar analyze conversa.zip``);
- o Space do Hugging Face (``space/app.py``);
- os evals do sistema inteiro (``radar-evals``).

A análise só enxerga o texto mascarado, como no pipeline. O LLM é opcional (``llm=None`` roda só
com regras, classificador e métricas) e recebe apenas texto mascarado.
"""

from __future__ import annotations

import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from radar.analysis import (
    ConversationAnalysis,
    ConversationInput,
    LLMAnalyzer,
    MessageClassifier,
    MessageInput,
    analyze_conversation,
)
from radar.ingest import (
    ArchiveLimits,
    ParsedChat,
    ParticipantInfo,
    identify_participants,
    open_export,
    parse_chat,
)
from radar.playbooks import Playbook, PlaybookError, parse_playbook, read_builtin
from radar.privacy.detection import PiiSpan
from radar.privacy.detector import PiiDetector, get_pii_detector
from radar.privacy.masking import MaskedSpan
from radar.taxonomy import MessageKind, SenderRole, label_pt
from radar.tenant_settings import BusinessHours
from radar.transcription import Transcriber

DEFAULT_TIMEZONE = "America/Sao_Paulo"

#: Rótulo que substitui o nome de cada lado na saída (o nome original não sai daqui).
ROLE_LABELS = {SenderRole.VENDEDOR: "Vendedor", SenderRole.CLIENTE: "Cliente"}


class OfflineError(ValueError):
    """A entrada não pôde ser analisada. A mensagem é para quem enviou o arquivo."""


@dataclass(frozen=True, slots=True)
class RawMessage:
    """Uma mensagem com o papel já conhecido (API, evals)."""

    sender: SenderRole
    text: str
    sent_at: datetime
    kind: MessageKind = MessageKind.TEXTO
    author: str = ""


@dataclass(slots=True)
class MaskedMessage:
    index: int
    sender: SenderRole
    sent_at: datetime
    kind: MessageKind
    #: Texto mascarado: o único que a análise (e quem chama) recebe.
    text: str
    spans: tuple[MaskedSpan, ...] = ()
    #: Trechos com dado pessoal no texto *original* (para os evals medirem a máscara). Fica fora
    #: do ``repr`` e do ``to_dict`` para não ir parar em log nem em resposta.
    found: tuple[PiiSpan, ...] = field(default=(), repr=False)

    @property
    def author(self) -> str:
        return ROLE_LABELS.get(self.sender, "Outro")


@dataclass(slots=True)
class OfflineResult:
    messages: list[MaskedMessage]
    analysis: ConversationAnalysis
    playbook: Playbook
    participants: dict[str, ParticipantInfo] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    detector_layers: tuple[str, ...] = ()
    timings_ms: dict[str, float] = field(default_factory=dict)

    @property
    def role_confidence(self) -> str:
        levels = [p.confidence for p in self.participants.values()]
        for level in ("baixa", "media"):
            if level in levels:
                return level
        return "alta"

    def to_dict(self) -> dict[str, Any]:
        """Resultado em JSON, só com texto mascarado (sem nomes nem o texto original)."""
        analysis = self.analysis
        return {
            "playbook": self.playbook.id,
            "score": analysis.score,
            "layers": analysis.layers,
            "pii_layers": list(self.detector_layers),
            "role_confidence": self.role_confidence,
            "warnings": self.warnings,
            "summary": analysis.summary,
            "suggestion": analysis.suggestion,
            "sentiment": analysis.sentiment,
            "stage": analysis.stage,
            "strengths": analysis.strengths,
            "improvements": analysis.improvements,
            "injection_suspected": analysis.injection_suspected,
            "llm_error": analysis.llm_error,
            "llm": analysis.llm,
            "criteria": [
                {
                    "id": c.id,
                    "label": c.label,
                    "points": c.points,
                    "maximum": c.maximum,
                    "justification": c.justification,
                    "estimated": c.estimated,
                }
                for c in analysis.criteria
            ],
            "alerts": [
                {
                    "type": f.type,
                    "label": label_pt(f.type),
                    "category": f.category,
                    "severity": f.severity,
                    "message_index": f.message_index,
                    "evidence": f.evidence,
                    "explanation": f.explanation,
                    "layers": sorted(f.sources),
                    "contested": f.contested,
                }
                for f in analysis.findings
            ],
            "messages": [
                {
                    "index": m.index,
                    "sender": m.sender.value,
                    "author": m.author,
                    "sent_at": m.sent_at.isoformat(),
                    "kind": m.kind.value,
                    "text": m.text,
                    "pii": [s.to_dict() for s in m.spans],
                }
                for m in self.messages
            ],
            "timings_ms": {k: round(v, 1) for k, v in self.timings_ms.items()},
        }


# ---------------------------------------------------------------- utilidades
def resolve_timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise OfflineError(f"Fuso horário desconhecido: {name}") from exc


def load_playbook_by_slug(slug: str) -> Playbook:
    text = read_builtin(slug)
    if text is None:
        raise OfflineError(f"Playbook '{slug}' não existe.")
    try:
        return parse_playbook(text, resolver=read_builtin)
    except PlaybookError as exc:  # pragma: no cover - os playbooks do repositório são testados
        raise OfflineError(f"Playbook '{slug}' inválido: {exc}") from exc


def _playbook(value: str | Playbook) -> Playbook:
    return value if isinstance(value, Playbook) else load_playbook_by_slug(value)


def _ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000


# ---------------------------------------------------------------- mensagens com papel conhecido
def analyze_messages(
    messages: Sequence[RawMessage],
    *,
    playbook: str | Playbook = "generico",
    llm: LLMAnalyzer | None = None,
    classifier: MessageClassifier | None = None,
    detector: PiiDetector | None = None,
    known_names: Sequence[str] = (),
    mask_names: bool = True,
    timezone: str = DEFAULT_TIMEZONE,
    business_hours: BusinessHours | None = None,
    reference_time: datetime | None = None,
    response_sla_minutes: int = 15,
    follow_up_hours: int = 48,
    participants: dict[str, ParticipantInfo] | None = None,
    warnings: Sequence[str] = (),
    timings_ms: dict[str, float] | None = None,
) -> OfflineResult:
    """Mascara e analisa mensagens cujo papel (vendedor/cliente) já é conhecido."""
    rows = [m for m in messages if m.sender in ROLE_LABELS]
    if not rows:
        raise OfflineError("A conversa não tem mensagens de vendedor e cliente para analisar.")
    for row in rows:
        if row.sent_at.tzinfo is None:
            raise OfflineError("As mensagens precisam de horário com fuso (UTC).")
    resolved = _playbook(playbook)
    detector = detector or get_pii_detector()
    timings = dict(timings_ms or {})

    started = time.perf_counter()
    names = [*known_names, *(m.author for m in rows if m.author)]
    masked = detector.mask_many(
        [m.text for m in rows], known_names=list(dict.fromkeys(names)), mask_names=mask_names
    )
    timings["mascara"] = _ms(started)

    out = [
        MaskedMessage(
            index=index,
            sender=row.sender,
            sent_at=row.sent_at.astimezone(UTC),
            kind=row.kind,
            text=item.text,
            spans=item.spans,
            found=item.found,
        )
        for index, (row, item) in enumerate(zip(rows, masked, strict=True))
    ]
    conversation = ConversationInput(
        messages=[MessageInput(m.index, m.sender, m.text, m.sent_at, m.kind) for m in out],
        playbook=resolved,
        timezone=resolve_timezone(timezone),
        business_hours=business_hours or BusinessHours(),
        reference_time=reference_time or datetime.now(UTC),
        response_sla_minutes=response_sla_minutes,
        follow_up_hours=follow_up_hours,
    )
    started = time.perf_counter()
    analysis = analyze_conversation(conversation, llm=llm, classifier=classifier)
    timings["analise"] = _ms(started)
    return OfflineResult(
        messages=out,
        analysis=analysis,
        playbook=resolved,
        participants=dict(participants or {}),
        warnings=list(warnings),
        detector_layers=detector.layers,
        timings_ms=timings,
    )


# ---------------------------------------------------------------- export do WhatsApp
def _chat_messages(
    chat: ParsedChat,
    participants: dict[str, ParticipantInfo],
    zone: ZoneInfo,
    audio_text: Callable[[str | None], str | None],
) -> list[RawMessage]:
    rows = []
    for message in chat.content_messages:
        info = participants.get(message.author or "")
        if info is None or info.role not in ROLE_LABELS:
            continue
        text = message.text
        if message.kind is MessageKind.AUDIO:
            text = audio_text(message.attachment) or text
        moment = message.timestamp
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=zone)
        rows.append(
            RawMessage(
                sender=info.role,
                text=text,
                sent_at=moment.astimezone(UTC),
                kind=message.kind,
                author=message.author or "",
            )
        )
    return rows


def analyze_export(
    source: Path | bytes | str,
    *,
    filename: str | None = None,
    playbook: str | Playbook = "generico",
    seller_hint: str | None = None,
    llm: LLMAnalyzer | None = None,
    classifier: MessageClassifier | None = None,
    detector: PiiDetector | None = None,
    transcriber: Transcriber | None = None,
    mask_names: bool = True,
    timezone: str = DEFAULT_TIMEZONE,
    business_hours: BusinessHours | None = None,
    reference_time: datetime | None = None,
    limits: ArchiveLimits | None = None,
    max_messages: int = 20_000,
) -> OfflineResult:
    """Analisa um export do WhatsApp (``.zip`` ou ``.txt``) ou o texto colado de um.

    ``source`` pode ser o caminho do arquivo, o conteúdo dele em bytes ou o texto já decodificado.
    Áudios usam a transcrição que vem junto no zip (``<áudio>.txt``) ou, se houver, o
    ``transcriber``; sem nenhum dos dois, entram vazios.
    """
    zone = resolve_timezone(timezone)
    timings: dict[str, float] = {}
    started = time.perf_counter()

    if isinstance(source, str):
        return _analyze_chat_text(
            source,
            title=None,
            audio_text=lambda _name: None,
            zone=zone,
            timings=timings,
            started=started,
            playbook=playbook,
            seller_hint=seller_hint,
            llm=llm,
            classifier=classifier,
            detector=detector,
            mask_names=mask_names,
            timezone=timezone,
            business_hours=business_hours,
            reference_time=reference_time,
            max_messages=max_messages,
        )

    with tempfile.TemporaryDirectory(prefix="radar-") as workdir:
        if isinstance(source, bytes):
            path = Path(workdir) / "export"
            path.write_bytes(source)
        else:
            path = source
        try:
            bundle = open_export(path, original_name=filename or path.name, limits=limits)
        except ValueError as exc:
            raise OfflineError(str(exc)) from exc
        with bundle:

            def audio_text(name: str | None) -> str | None:
                if not name or not bundle.has_media(name):
                    return None
                sidecar = bundle.read_sidecar(name)
                if sidecar:
                    return sidecar
                if transcriber is None:
                    return None
                target = bundle.save_media(name, Path(workdir) / "audio" / Path(name).name)
                try:
                    return transcriber.transcribe(target).text
                except Exception:  # um áudio ruim não derruba a análise
                    return None

            return _analyze_chat_text(
                bundle.chat_text,
                title=bundle.title,
                audio_text=audio_text,
                zone=zone,
                timings=timings,
                started=started,
                playbook=playbook,
                seller_hint=seller_hint,
                llm=llm,
                classifier=classifier,
                detector=detector,
                mask_names=mask_names,
                timezone=timezone,
                business_hours=business_hours,
                reference_time=reference_time,
                max_messages=max_messages,
            )


def _analyze_chat_text(
    text: str,
    *,
    title: str | None,
    audio_text: Callable[[str | None], str | None],
    zone: ZoneInfo,
    timings: dict[str, float],
    started: float,
    playbook: str | Playbook,
    seller_hint: str | None,
    llm: LLMAnalyzer | None,
    classifier: MessageClassifier | None,
    detector: PiiDetector | None,
    mask_names: bool,
    timezone: str,
    business_hours: BusinessHours | None,
    reference_time: datetime | None,
    max_messages: int,
) -> OfflineResult:
    try:
        chat = parse_chat(text, max_messages=max_messages)
    except ValueError as exc:
        raise OfflineError(str(exc)) from exc
    participants = identify_participants(
        chat.authors,
        seller_hint=seller_hint or None,
        chat_title=title,
        messages=chat.content_messages,
    )
    rows = _chat_messages(chat, participants, zone, audio_text)
    timings["leitura"] = _ms(started)
    return analyze_messages(
        rows,
        playbook=playbook,
        llm=llm,
        classifier=classifier,
        detector=detector,
        mask_names=mask_names,
        timezone=timezone,
        business_hours=business_hours,
        reference_time=reference_time,
        participants=participants,
        warnings=chat.warnings,
        timings_ms=timings,
    )


# ---------------------------------------------------------------- camadas opcionais
def build_llm(mode: str | None = None) -> LLMAnalyzer | None:
    """Analisador por LLM conforme o modo (``cloud``, ``local`` ou ``off``); ``None`` se não há
    provedor configurado. Com ``None``, usa o ``RADAR_LLM_MODE``."""
    from radar.analysis.llm_analyzer import RouterAnalyzer
    from radar.config import get_settings
    from radar.llm import build_router

    settings = get_settings()
    chosen = mode or settings.llm_mode
    if chosen not in ("cloud", "local", "off"):
        raise OfflineError(f"Modo de LLM desconhecido: {chosen} (use cloud, local ou off).")
    router = build_router(settings, mode=chosen)  # type: ignore[arg-type]
    if router is None:
        return None
    return RouterAnalyzer(router, max_conversation_tokens=settings.llm_max_conversation_tokens)


def build_classifier() -> MessageClassifier | None:
    """Classificador próprio, se o modelo estiver disponível (senão a camada fica de fora)."""
    from radar.ml.loader import load_classifier

    return load_classifier()
