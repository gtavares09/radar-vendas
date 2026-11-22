"""Roda cada caso pelo caminho real do Radar: export do WhatsApp → parser → identificação de
vendedor e cliente → máscara → análise em camadas. Nada é gravado.

Os exports variam entre Android e iPhone, português e inglês, para o parser também ser avaliado.
O "agora" de cada conversa é a hora do export, como o gerador usou para decidir os alertas
esperados (silêncio do cliente, follow-up).
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

from radar.analysis import LLMAnalyzer, MessageClassifier
from radar.offline import DEFAULT_TIMEZONE, OfflineError, OfflineResult, analyze_export
from radar.privacy.detector import PiiDetector
from radar_evals.cases import EvalCase
from radar_synth.writers import export_zip

#: (plataforma, idioma) por posição do caso, para exercitar os quatro formatos de export.
FORMATS = (("android", "pt"), ("ios", "pt"), ("android", "en"), ("ios", "en"))

#: Desfechos do gerador que viram resultado de venda (os outros são venda em aberto).
OUTCOMES = ("ganha", "perdida")

#: (índice da mensagem, tipo, início, fim) de um dado pessoal no texto original.
Entity = tuple[int, str, int, int]


@dataclass(frozen=True, slots=True)
class Predicted:
    type: str
    message_index: int | None
    severity: str
    layers: tuple[str, ...]


@dataclass(slots=True)
class CaseResult:
    case_id: str
    group: str
    sector: str
    seller_profile: str
    platform: str
    language: str
    expected: list[tuple[str, int | None, str]]
    predicted: list[Predicted] = field(default_factory=list)
    score: int | None = None
    gold_entities: list[Entity] = field(default_factory=list)
    found_entities: list[Entity] = field(default_factory=list)
    #: As mensagens analisadas batem com as do gerador (mesma quantidade, papéis e texto).
    aligned: bool = True
    seller_identified: bool = False
    role_confidence: str = ""
    timings_ms: dict[str, float] = field(default_factory=dict)
    total_ms: float = 0.0
    llm: dict[str, Any] = field(default_factory=dict)
    llm_error: str | None = None
    layers: list[str] = field(default_factory=list)
    injection_suspected: bool = False
    summary: str = ""
    suggestion: str = ""
    #: Conversa mascarada (``[i] Papel: texto``), para o juiz LLM.
    transcript: list[str] = field(default_factory=list)
    alert_lines: list[str] = field(default_factory=list)
    #: Resultado da venda que o gerador deu à conversa (``None``: em aberto ou esfriou).
    expected_outcome: str | None = None
    #: Resultado que o Radar sugeriu (``None``: nenhum).
    predicted_outcome: str | None = None
    error: str | None = None


def _gold(case: EvalCase) -> list[Entity]:
    return [(m.index, p.type, p.start, p.end) for m in case.conversation.messages for p in m.pii]


def _check(case: EvalCase, outcome: OfflineResult, result: CaseResult) -> None:
    messages = case.conversation.messages
    analyzed = outcome.messages
    aligned = len(analyzed) == len(messages) and all(
        a.sender.value == m.sender for a, m in zip(analyzed, messages, strict=True)
    )
    found: list[Entity] = []
    for item in analyzed:
        for span in item.found:
            found.append((item.index, span.type.value, span.start, span.end))
            if aligned and messages[item.index].text[span.start : span.end] != span.text:
                aligned = False
    result.aligned = aligned
    result.found_entities = found

    expected_roles = {m.author: m.sender for m in messages}
    result.seller_identified = all(
        (info := outcome.participants.get(author)) is not None and info.role.value == role
        for author, role in expected_roles.items()
    )
    result.role_confidence = outcome.role_confidence


def run_case(
    case: EvalCase,
    position: int,
    *,
    llm: LLMAnalyzer | None = None,
    classifier: MessageClassifier | None = None,
    detector: PiiDetector | None = None,
) -> CaseResult:
    conversation = case.conversation
    platform, language = FORMATS[position % len(FORMATS)]
    result = CaseResult(
        case_id=case.id,
        group=case.group,
        sector=conversation.sector,
        seller_profile=conversation.seller_profile,
        platform=platform,
        language=language,
        expected=[(a.type, a.message_index, a.severity) for a in conversation.expected_alerts],
        gold_entities=_gold(case),
        expected_outcome=conversation.outcome if conversation.outcome in OUTCOMES else None,
    )
    name, data = export_zip(conversation, platform=platform, language=language)
    reference = conversation.exported_at.replace(tzinfo=ZoneInfo(DEFAULT_TIMEZONE))
    started = time.perf_counter()
    try:
        outcome = analyze_export(
            data,
            filename=name,
            playbook=conversation.sector,
            llm=llm,
            classifier=classifier,
            detector=detector,
            reference_time=reference,
        )
    except OfflineError as exc:
        result.error = str(exc)
        result.aligned = False
        return result
    result.total_ms = (time.perf_counter() - started) * 1000
    analysis = outcome.analysis
    result.predicted = [
        Predicted(f.type, f.message_index, f.severity, tuple(sorted(f.sources)))
        for f in analysis.findings
    ]
    result.score = analysis.score
    result.timings_ms = dict(outcome.timings_ms)
    result.llm = dict(analysis.llm)
    result.llm_error = analysis.llm_error
    result.layers = list(analysis.layers)
    result.injection_suspected = analysis.injection_suspected
    result.summary = analysis.summary
    result.suggestion = analysis.suggestion
    result.predicted_outcome = analysis.outcome.result if analysis.outcome else None
    result.transcript = [f"[{m.index}] {m.author}: {m.text}" for m in outcome.messages]
    result.alert_lines = [
        f"{f.type} (mensagem {f.message_index}): {f.evidence}" for f in analysis.findings
    ]
    _check(case, outcome, result)
    return result


def run_suite(
    cases: Sequence[EvalCase],
    *,
    llm: LLMAnalyzer | None = None,
    classifier: MessageClassifier | None = None,
    detector: PiiDetector | None = None,
    progress: Callable[[int, int, CaseResult], None] | None = None,
) -> list[CaseResult]:
    results = []
    for position, case in enumerate(cases):
        result = run_case(case, position, llm=llm, classifier=classifier, detector=detector)
        results.append(result)
        if progress is not None:
            progress(position + 1, len(cases), result)
    return results
