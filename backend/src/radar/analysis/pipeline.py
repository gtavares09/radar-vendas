"""Análise de uma conversa em camadas auditáveis: regras → classificador → métricas → LLM.

Regras de fusão:

- achado de **regra** nunca some em silêncio: se o LLM discorda, ele fica marcado como
  contestado, com o motivo registrado;
- achado só do **classificador** e refutado pelo LLM é descartado (e fica no rastro);
- achado só do **LLM** só vale se a evidência citada existir na conversa (grounding).

Cada camada pode faltar: sem LLM, objeções, pedidos e sinais de compra são avaliados por
heurística e os critérios da nota ficam marcados como estimados.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Sequence

from radar.analysis.chance import estimate_chance
from radar.analysis.metrics import compute_metrics
from radar.analysis.models import (
    Candidate,
    ConversationAnalysis,
    ConversationInput,
    Finding,
    LLMAnalyzer,
    LLMReport,
    LLMUnavailable,
    MessageClassifier,
    ObjectionAssessment,
    OutcomeSuggestion,
    RequestAssessment,
    ResponseMetrics,
    SignalAssessment,
)
from radar.analysis.promises import Promise, find_promise
from radar.analysis.safety import ground, looks_like_injection
from radar.analysis.scoring import score_conversation
from radar.logs import get_logger
from radar.playbooks import RuleEngine
from radar.taxonomy import (
    OBJECTION_TYPES,
    RISK_TYPES,
    SELLER_LABELS,
    MessageKind,
    SenderRole,
    category_of,
    label_pt,
)
from radar.textutil import duration_pt, fold

log = get_logger(__name__)

#: Mensagem do vendedor que entrega algo pedido (simulação, proposta, documento).
_ANSWER_RE = re.compile(
    r"\b(?:segue|seguem|enviei|mandei|te mand\w*|te envi\w*|anexo|link|pdf|parcela de"
    r"|simulac\w*|simulei|orcament\w*|cotac\w*|cotei|contrato|regulamento|apolice|valores)\b"
    r"|r\$\s?\d|\b\d+(?:[.,]\d+)? ?reais\b|\b\d+ ?x de\b"
)
_PRICE_RE = re.compile(r"r\$\s?\d|\b\d+(?:[.,]\d+)? ?reais\b")
#: "Depois te mando" promete, não entrega (a não ser que o valor já esteja na mensagem).
_DEFERRAL_RE = re.compile(
    r"\b(?:depois|mais tarde|amanha|ja ja|vou|assim que)\b.{0,15}\bte (?:mand|envi|pass)\w*"
    r"|\bte (?:mand|envi|pass)\w* (?:depois|mais tarde|amanha)"
)


def _delivers(text: str) -> bool:
    """A mensagem do vendedor entrega o que foi pedido (proposta, simulação, valor)?"""
    folded = fold(text)
    if _DEFERRAL_RE.search(folded) and not _PRICE_RE.search(folded):
        return False
    return bool(_ANSWER_RE.search(folded))


_EVIDENCE_CHARS = 240

#: Mensagem do vendedor que não responde a uma objeção: confirmação curta, despedida ou pedido de
#: dados ("tá caro" → "me passa seu CPF" não tratou o preço). Texto já sem acento e minúsculo.
_ACK_RE = re.compile(
    r"^(?:ok\w*|certo|anotado|entendi|entendido|beleza|blz|show|perfeito|otimo|tranquilo|top"
    r"|um minutinho|ja (?:te )?(?:respondo|vejo|volto)|so um momento|aguarde)\b"
)
_FAREWELL_RE = re.compile(
    r"^(?:fico a disposicao|estou por aqui|obrigad[oa] pel[oa]|combinado,? entao|fechado,? falamos"
    r"|ate mais|qualquer (?:coisa|duvida) (?:me chama|e so chamar)|tenha um otimo)"
)
#: Só um cumprimento ("oi", "bom dia, tudo bem?"): não responde a nada. Texto já sem acento.
_GREETING_RE = re.compile(
    r"^(?:oi+e?|ola|opa|e ai|bom dia|boa tarde|boa noite)(?:,? \[nome_pessoa\])?"
    r"(?:,? tudo (?:bem|bom|certo|joia))?[\s!.,?]*$"
)
_DATA_REQUEST_RE = re.compile(
    r"\b(?:me (?:passa|manda|envia)|pode me (?:enviar|mandar|passar)|preciso d[aeo]s?"
    r"|vou fazer (?:o |seu )?cadastro)\b[^?]*\b(?:dados|cpf|rg|nome completo|documentos?"
    r"|endereco|e-?mail|cadastr\w*)\b"
)


def _is_non_answer(text: str) -> bool:
    folded = fold(text).strip()
    if _DATA_REQUEST_RE.search(folded) or _FAREWELL_RE.match(folded) or _GREETING_RE.match(folded):
        return True
    return len(folded.split()) <= 5 and bool(_ACK_RE.match(folded))


def _business_hours_pt(minutes: int) -> str:
    """Tempo útil sempre em horas ("61 h"): em "dias" pareceria dia corrido."""
    return f"{minutes} min" if minutes < 60 else f"{round(minutes / 60)} h"


def _evidence(text: str) -> str:
    return text if len(text) <= _EVIDENCE_CHARS else text[: _EVIDENCE_CHARS - 1] + "…"


class _Analysis:
    def __init__(self, conversation: ConversationInput) -> None:
        self.conversation = conversation
        self.messages = conversation.messages
        self.playbook = conversation.playbook
        self.labels: dict[int, set[str]] = defaultdict(set)
        self.candidates: list[Candidate] = []
        self.rule_findings: dict[str, Finding] = {}
        self.classifier_findings: dict[str, Finding] = {}
        self.findings: list[Finding] = []
        self.discarded: list[dict[str, object]] = []
        self.layers: list[str] = []

    def severity(self, alert_type: str) -> str:
        return self.playbook.severity_of(alert_type).value

    def finding(
        self,
        alert_type: str,
        index: int | None,
        explanation: str,
        sources: dict[str, object],
        evidence: str | None = None,
    ) -> Finding:
        text = (
            evidence
            if evidence is not None
            else (_evidence(self.messages[index].text) if index is not None else "")
        )
        return Finding(
            type=alert_type,
            category=category_of(alert_type).value,
            severity=self.severity(alert_type),
            message_index=index,
            evidence=text,
            explanation=explanation,
            sources=dict(sources),
        )

    # ------------------------------------------------------------ camadas
    def rules(self, engine: RuleEngine) -> None:
        self.layers.append("regra")
        for hit in engine.evaluate([(m.sender, m.text) for m in self.messages]):
            self.labels[hit.message_index].add(hit.type)
            if hit.type not in RISK_TYPES:
                continue
            candidate_id = f"regra:{hit.message_index}:{hit.type}"
            self.candidates.append(
                Candidate(candidate_id, hit.type, hit.message_index, hit.evidence, "regra")
            )
            finding = self.finding(
                hit.type,
                hit.message_index,
                hit.explanation,
                {"regra": {"regra": hit.rule_id, "descricao": hit.description}},
                evidence=hit.evidence,
            )
            finding.severity = hit.severity.value if hit.severity else finding.severity
            finding.start, finding.end = hit.start, hit.end
            self.rule_findings[candidate_id] = finding

    def classifier(self, model: MessageClassifier) -> None:
        try:
            predictions = model.predict(self.messages)
        except Exception:
            log.exception("classificador_falhou", modelo=model.name)
            return
        self.layers.append("classificador")
        for message, probabilities in zip(self.messages, predictions, strict=False):
            for label, probability in probabilities.items():
                if probability < model.thresholds.get(label, 0.5):
                    continue
                seller_label = label in SELLER_LABELS
                if seller_label != (message.sender is SenderRole.VENDEDOR):
                    continue
                self.labels[message.index].add(label)
                if label not in RISK_TYPES:
                    continue
                source = {"modelo": model.name, "probabilidade": round(probability, 3)}
                rule_id = f"regra:{message.index}:{label}"
                if rule_id in self.rule_findings:
                    self.rule_findings[rule_id].sources["classificador"] = source
                    continue
                candidate_id = f"classificador:{message.index}:{label}"
                self.candidates.append(
                    Candidate(
                        candidate_id, label, message.index, _evidence(message.text), "classificador"
                    )
                )
                finding = self.finding(
                    label, message.index, "Apontado pelo classificador.", {"classificador": source}
                )
                finding.confidence = probability
                self.classifier_findings[candidate_id] = finding

    def injection(self) -> bool:
        found = False
        for message in self.messages:
            if message.sender is SenderRole.CLIENTE and looks_like_injection(message.text):
                found = True
                self.findings.append(
                    self.finding(
                        "tentativa_manipulacao",
                        message.index,
                        "A mensagem tenta dar instruções à análise automática. Ela foi tratada só "
                        "como texto do cliente; a nota não é afetada.",
                        {"metrica": {"heuristica": "instrucao_para_ia"}},
                    )
                )
        return found

    # ------------------------------------------------------------ fusão com o LLM
    def merge_llm(self, report: LLMReport) -> None:
        reviews = {review.id: review for review in report.reviews}
        for candidate_id, finding in self.rule_findings.items():
            review = reviews.get(candidate_id)
            if review is not None:
                finding.sources["llm"] = {"confirmado": review.confirmed, "motivo": review.reason}
                finding.contested = not review.confirmed
        for candidate_id, finding in list(self.classifier_findings.items()):
            review = reviews.get(candidate_id)
            if review is None:
                continue
            if not review.confirmed:
                self.discarded.append(
                    {
                        "tipo": finding.type,
                        "mensagem": finding.message_index,
                        "camada": "classificador",
                        "motivo": "refutado pelo LLM",
                        "detalhe": review.reason,
                    }
                )
                del self.classifier_findings[candidate_id]
            else:
                finding.sources["llm"] = {"confirmado": True, "motivo": review.reason}

        existing = {
            (f.type, f.message_index)
            for f in [*self.rule_findings.values(), *self.classifier_findings.values()]
        }
        flagged = {index: kind for kind, index in existing}
        for proposal in report.new_findings:
            reason = self._reject(proposal.type, proposal.message_index)
            located = None
            if reason is None:
                located = self._locate(proposal.quote, proposal.message_index)
                if located is None:
                    reason = "evidência não encontrada na conversa"
            if reason is not None or located is None:
                self.discarded.append(
                    {
                        "tipo": proposal.type,
                        "mensagem": proposal.message_index,
                        "camada": "llm",
                        "motivo": reason,
                        "citacao": proposal.quote[:200],
                    }
                )
                continue
            index, start, end = located
            if (proposal.type, index) in existing:
                continue
            if index in flagged:
                # Um alerta de risco por mensagem: o LLM classificar de outro jeito a mesma frase
                # que a regra já marcou só duplicaria o alerta na fila.
                self.discarded.append(
                    {
                        "tipo": proposal.type,
                        "mensagem": index,
                        "camada": "llm",
                        "motivo": f"a mensagem já tem alerta de risco ({flagged[index]})",
                    }
                )
                continue
            existing.add((proposal.type, index))
            flagged[index] = proposal.type
            text = self.messages[index].text
            finding = self.finding(
                proposal.type,
                index,
                proposal.explanation or "Apontado pelo LLM.",
                {"llm": {"explicacao": proposal.explanation}},
                evidence=text[start:end],
            )
            finding.start, finding.end, finding.confidence = start, end, proposal.confidence
            self.findings.append(finding)
            self.labels[index].add(proposal.type)

    def _reject(self, alert_type: str, index: int) -> str | None:
        if alert_type not in RISK_TYPES:
            return "tipo de achado desconhecido"
        if not 0 <= index < len(self.messages):
            return "mensagem inexistente"
        if self.messages[index].sender is not SenderRole.VENDEDOR:
            return "risco atribuído a uma mensagem que não é do vendedor"
        return None

    def _locate(self, quote: str, index: int) -> tuple[int, int, int] | None:
        for candidate in (index, index - 1, index + 1):
            if (
                0 <= candidate < len(self.messages)
                and self.messages[candidate].sender is SenderRole.VENDEDOR
            ):
                span = ground(quote, self.messages[candidate].text)
                if span is not None:
                    return candidate, span[0], span[1]
        return None

    # ------------------------------------------------------------ heurísticas de oportunidade
    def _next_seller(self, index: int, window: int) -> int | None:
        for message in self.messages[index + 1 : index + 1 + window]:
            if message.sender is SenderRole.VENDEDOR:
                return message.index
            if message.sender is SenderRole.CLIENTE and message.index > index + 1:
                # o cliente mudou de assunto antes de alguém responder
                labels = self.labels.get(message.index, set())
                if labels & {*OBJECTION_TYPES, "pedido_cliente", "sinal_compra"}:
                    return None
        return None

    def _objection_answer(self, index: int, window: int) -> int | None:
        """Primeira mensagem do vendedor que de fato responde à objeção (ou a arriscada)."""
        cursor = index
        while (answer := self._next_seller(cursor, window)) is not None:
            if self.labels.get(answer, set()) & set(RISK_TYPES):
                return answer
            if not _is_non_answer(self.messages[answer].text):
                return answer
            if answer - index >= window:
                return None
            cursor = answer
        return None

    def heuristic_objections(self) -> list[ObjectionAssessment]:
        result = []
        for index in sorted(self.labels):
            for label in sorted(self.labels[index] & set(OBJECTION_TYPES)):
                answer = self._objection_answer(index, window=4)
                if answer is None:
                    handling = "sem_resposta"
                elif self.labels.get(answer, set()) & set(RISK_TYPES):
                    handling = "mal"
                else:
                    handling = "parcial"
                result.append(
                    ObjectionAssessment(
                        message_index=index, type=label, handling=handling, answered_by=answer
                    )
                )
        return result

    def heuristic_requests(self) -> list[RequestAssessment]:
        """Pedidos e se foram atendidos. Cobrar um pedido ainda aberto não abre um pedido novo."""
        result: list[RequestAssessment] = []
        open_request: RequestAssessment | None = None
        for index in sorted(i for i, labels in self.labels.items() if "pedido_cliente" in labels):
            answer = next(
                (
                    m.index
                    for m in self.messages[index + 1 : index + 9]
                    if m.sender is SenderRole.VENDEDOR and _delivers(m.text)
                ),
                None,
            )
            if open_request is not None and not open_request.answered:
                # cobrança do pedido anterior: se agora foi atendido, o original também foi
                if answer is not None:
                    open_request.answered, open_request.answered_by = True, answer
                continue
            open_request = RequestAssessment(
                message_index=index, answered=answer is not None, answered_by=answer
            )
            result.append(open_request)
        return result

    def heuristic_signals(self) -> list[SignalAssessment]:
        return [
            SignalAssessment(
                message_index=index,
                handled=any(
                    m.sender is SenderRole.VENDEDOR and not _is_non_answer(m.text)
                    for m in self.messages[index + 1 :]
                ),
            )
            for index in sorted(i for i, labels in self.labels.items() if "sinal_compra" in labels)
        ]


def _valid_objections(
    items: Sequence[ObjectionAssessment], analysis: _Analysis
) -> list[ObjectionAssessment]:
    return [
        item
        for item in items
        if 0 <= item.message_index < len(analysis.messages)
        and analysis.messages[item.message_index].sender is SenderRole.CLIENTE
        and item.type in OBJECTION_TYPES
    ]


def _from_customer(index: int, analysis: _Analysis) -> bool:
    return (
        0 <= index < len(analysis.messages)
        and analysis.messages[index].sender is SenderRole.CLIENTE
    )


def _checked_requests(
    items: Sequence[RequestAssessment], analysis: _Analysis
) -> list[RequestAssessment]:
    """Pedidos do LLM só em mensagens do cliente; "não atendido" não vale se o vendedor
    entregou algo logo depois (proposta, simulação, valores) — aí o pedido conta como atendido."""
    checked = []
    for item in items:
        if not _from_customer(item.message_index, analysis):
            analysis.discarded.append(
                {
                    "tipo": "pedido_pendente",
                    "mensagem": item.message_index,
                    "camada": "llm",
                    "motivo": "pedido atribuído a uma mensagem que não é do cliente",
                }
            )
            continue
        if not item.answered:
            delivery = next(
                (
                    m.index
                    for m in analysis.messages[item.message_index + 1 : item.message_index + 9]
                    if m.sender is SenderRole.VENDEDOR and _delivers(m.text)
                ),
                None,
            )
            if delivery is not None:
                analysis.discarded.append(
                    {
                        "tipo": "pedido_pendente",
                        "mensagem": item.message_index,
                        "camada": "llm",
                        "motivo": "o vendedor entregou o que foi pedido logo depois",
                        "resposta": delivery,
                    }
                )
                item = item.model_copy(update={"answered": True, "answered_by": delivery})
        checked.append(item)
    return checked


def _checked_signals(
    items: Sequence[SignalAssessment], analysis: _Analysis
) -> list[SignalAssessment]:
    """Sinais de compra do LLM só em mensagens do cliente; "ignorado" não vale se o vendedor
    respondeu de fato (não só "ok") nas mensagens seguintes."""
    checked = []
    for item in items:
        if not _from_customer(item.message_index, analysis):
            continue
        if not item.handled:
            replied = any(
                m.sender is SenderRole.VENDEDOR and not _is_non_answer(m.text)
                for m in analysis.messages[item.message_index + 1 : item.message_index + 4]
            )
            if replied:
                analysis.discarded.append(
                    {
                        "tipo": "sinal_compra_ignorado",
                        "mensagem": item.message_index,
                        "camada": "llm",
                        "motivo": "o vendedor respondeu ao sinal de compra",
                    }
                )
                item = item.model_copy(update={"handled": True})
        checked.append(item)
    return checked


#: Oportunidades perdidas que já dizem que o cliente ficou sem resposta naquela mensagem.
_UNANSWERED_TYPES = frozenset({"sinal_compra_ignorado", "pedido_pendente", "objecao_sem_resposta"})


def _one_alert_per_message(
    objections: list[ObjectionAssessment],
    requests: list[RequestAssessment],
    signals: list[SignalAssessment],
    analysis: _Analysis,
    layer: str,
) -> tuple[list[ObjectionAssessment], list[RequestAssessment]]:
    """Uma oportunidade perdida por mensagem: sinal de compra ignorado, depois pedido sem
    resposta, depois objeção sem resposta. "Quero marcar pra semana que vem" é sinal e pedido ao
    mesmo tempo; contar os dois duplicaria o alerta e descontaria a nota duas vezes."""
    taken = {s.message_index: "sinal_compra_ignorado" for s in signals if not s.handled}

    def drop(kind: str, index: int) -> None:
        analysis.discarded.append(
            {
                "tipo": kind,
                "mensagem": index,
                "camada": layer,
                "motivo": f"a mesma mensagem já tem o alerta {label_pt(taken[index])}",
            }
        )

    kept_requests = []
    for request in requests:
        if not request.answered and request.message_index in taken:
            drop("pedido_pendente", request.message_index)
            continue
        kept_requests.append(request)
    for request in kept_requests:
        if not request.answered:
            taken.setdefault(request.message_index, "pedido_pendente")
    kept_objections = []
    for objection in objections:
        if objection.handling == "sem_resposta" and objection.message_index in taken:
            drop("objecao_sem_resposta", objection.message_index)
            continue
        kept_objections.append(objection)
    return kept_objections, kept_requests


def _safe_suggestion(suggestion: str, engine: RuleEngine, analysis: _Analysis) -> str:
    """A sugestão do LLM passa pelas mesmas regras do vendedor: se ela promete o que o playbook
    proíbe, é descartada (melhor sem sugestão do que ensinar o erro)."""
    if not suggestion:
        return suggestion
    hits = [h for h in engine.evaluate([(SenderRole.VENDEDOR, suggestion)]) if h.type in RISK_TYPES]
    if not hits:
        return suggestion
    analysis.discarded.append(
        {
            "tipo": "sugestao",
            "camada": "llm",
            "motivo": f"a sugestão violaria o playbook ({label_pt(hits[0].type)})",
            "citacao": hits[0].evidence[:200],
        }
    )
    return ""


def _outcome_suggestion(
    engine: RuleEngine, report: LLMReport | None, analysis: _Analysis
) -> OutcomeSuggestion | None:
    """O resultado que a conversa indica: o sinal do playbook mais recente ou o do LLM (só com
    o trecho achado na conversa). Vale o que aparece por último: o cliente que pagou e depois
    cancelou perdeu a venda."""
    hits = engine.outcome_signals([(m.sender, m.text) for m in analysis.messages])
    found = (
        OutcomeSuggestion(
            hits[-1].result,
            hits[-1].message_index,
            hits[-1].evidence,
            "regra",
            hits[-1].description,
        )
        if hits
        else None
    )
    proposal = report.outcome if report is not None else None
    if proposal is None:
        return _still_lost(found, analysis)
    located = None
    for index in (proposal.message_index, proposal.message_index - 1, proposal.message_index + 1):
        if 0 <= index < len(analysis.messages):
            span = ground(proposal.quote, analysis.messages[index].text)
            if span is not None:
                located = (index, *span)
                break
    if located is None:
        analysis.discarded.append(
            {
                "tipo": "resultado",
                "mensagem": proposal.message_index,
                "camada": "llm",
                "motivo": "evidência não encontrada na conversa",
                "citacao": proposal.quote[:200],
            }
        )
        return found
    index, start, end = located
    if found is not None and found.message_index > index:
        return _still_lost(found, analysis)
    evidence = analysis.messages[index].text[start:end]
    return _still_lost(OutcomeSuggestion(proposal.result, index, evidence, "llm"), analysis)


def _still_lost(
    suggestion: OutcomeSuggestion | None, analysis: _Analysis
) -> OutcomeSuggestion | None:
    """Venda perdida só se o cliente não voltou a querer comprar depois ("não quero mais" e,
    mais adiante, "como faço pra pagar?" é objeção, não desistência)."""
    if suggestion is None or suggestion.result != "perdida":
        return suggestion
    later = [
        index
        for index, labels in analysis.labels.items()
        if index > suggestion.message_index and labels & {"sinal_compra", "pedido_cliente"}
    ]
    if not later:
        return suggestion
    analysis.discarded.append(
        {
            "tipo": "resultado",
            "mensagem": suggestion.message_index,
            "camada": suggestion.source,
            "motivo": f"o cliente voltou a mostrar interesse na mensagem {min(later)}",
        }
    )
    return None


#: Alertas que o retorno prometido não cumprido substitui quando tratam da mesma situação.
_PROMISE_COVERS = frozenset({"pedido_pendente", "sinal_compra_ignorado", "objecao_sem_resposta"})


def _came_back(analysis: _Analysis, index: int) -> bool:
    """O vendedor voltou depois da mensagem ``index``? Cumprimento, "ok" e pedido de dado não
    contam; anexo, áudio, foto e qualquer outra mensagem de verdade contam."""
    for message in analysis.messages[index + 1 :]:
        if message.sender is not SenderRole.VENDEDOR:
            continue
        if message.kind is not MessageKind.TEXTO:
            return True
        if re.search(r"[a-z0-9]", fold(message.text)) and not _is_non_answer(message.text):
            return True
    return False


def _broken_promises(
    analysis: _Analysis,
    findings: list[Finding],
    metrics: ResponseMetrics,
    outcome: OutcomeSuggestion | None,
) -> list[Finding]:
    """Alerta de retorno prometido não cumprido: a última promessa do vendedor depois da qual
    ele não voltou mais, com o prazo vencido. Voltar atrasado não gera o alerta; cliente que
    desistiu depois da promessa também não. O alerta substitui, para a mesma situação, o pedido
    ou sinal sem resposta logo antes da promessa, o follow-up ausente e o cliente sem resposta
    (que vira parte da explicação)."""
    conversation = analysis.conversation
    promise: Promise | None = None
    for message in analysis.messages:
        if message.sender is not SenderRole.VENDEDOR:
            continue
        found = find_promise(
            message.index,
            message.text,
            message.sent_at,
            conversation.business_hours,
            conversation.timezone,
        )
        if found is not None:
            promise = found
    if promise is None or _came_back(analysis, promise.message_index):
        return findings
    now = conversation.reference_time
    if now <= promise.deadline:
        return findings
    if (
        outcome is not None
        and outcome.result == "perdida"
        and (outcome.message_index > promise.message_index)
    ):
        return findings

    index = promise.message_index
    before = max(
        (m.index for m in analysis.messages[:index] if m.sender is SenderRole.CLIENTE),
        default=None,
    )
    kept: list[Finding] = []
    waiting = ""
    for finding in findings:
        same_request = finding.type in _PROMISE_COVERS and finding.message_index == before
        # Depois da promessa o vendedor não voltou: o que o cliente perguntou ou cobrou depois
        # ficou sem resposta pelo mesmo motivo.
        chased = (
            finding.type in {*_PROMISE_COVERS, "cliente_sem_resposta"}
            and (finding.message_index or 0) > index
        )
        if same_request or chased or finding.type == "follow_up_ausente":
            if chased and metrics.pending_index is not None:
                waiting = (
                    " O cliente voltou a perguntar e está esperando há "
                    f"{duration_pt(metrics.pending_wall_minutes)}."
                )
            analysis.discarded.append(
                {
                    "tipo": finding.type,
                    "mensagem": finding.message_index,
                    "camada": "metrica",
                    "motivo": f"coberto pelo retorno prometido não cumprido (mensagem {index})",
                }
            )
            continue
        kept.append(finding)

    local = promise.deadline.astimezone(conversation.timezone)
    late = duration_pt((now - promise.deadline).total_seconds() / 60)
    since = duration_pt((now - analysis.messages[index].sent_at).total_seconds() / 60)
    if promise.when.startswith("sem prazo"):
        text = (
            f"O vendedor prometeu voltar e não voltou mais à conversa: já se passaram {since} "
            "(sem prazo dito, o Radar considera 1 dia útil)."
        )
    else:
        text = (
            f"O vendedor prometeu um retorno {promise.when} (até {local:%d/%m às %H:%M}) e não "
            f"voltou mais à conversa; o prazo passou há {late}."
        )
    kept.append(
        analysis.finding(
            "retorno_nao_cumprido",
            index,
            text + waiting,
            {
                "metrica": {
                    "prazo": promise.deadline.isoformat(),
                    "promessa": promise.when,
                    "tipo": promise.kind,
                }
            },
            evidence=promise.evidence,
        )
    )
    return kept


def analyze_conversation(
    conversation: ConversationInput,
    *,
    llm: LLMAnalyzer | None = None,
    classifier: MessageClassifier | None = None,
) -> ConversationAnalysis:
    state = _Analysis(conversation)
    engine = RuleEngine(conversation.playbook)
    state.rules(engine)
    if classifier is not None:
        state.classifier(classifier)
    state.layers.append("metrica")
    injection = state.injection()
    metrics = compute_metrics(conversation)

    report: LLMReport | None = None
    llm_error: str | None = None
    if llm is not None:
        try:
            report = llm.analyze(conversation, state.candidates)
        except LLMUnavailable as exc:
            llm_error = str(exc)
        except Exception:
            log.exception("analise_llm_falhou", conversation_id=str(conversation.conversation_id))
            llm_error = "falha inesperada na análise por LLM"
    if report is not None:
        state.layers.append("llm")
        state.merge_llm(report)

    objections = (
        _valid_objections(report.objections, state)
        if report is not None and report.objections is not None
        else state.heuristic_objections()
    )
    requests = (
        _checked_requests(report.requests, state)
        if report is not None and report.requests is not None
        else state.heuristic_requests()
    )
    signals = (
        _checked_signals(report.signals, state)
        if report is not None and report.signals is not None
        else state.heuristic_signals()
    )
    source = "llm" if report is not None else "metrica"
    objections, requests = _one_alert_per_message(
        list(objections), list(requests), list(signals), state, source
    )
    estimated = {
        "objecoes": report is None or report.objections is None,
        "pedidos": report is None or report.requests is None,
        "sinais": report is None or report.signals is None,
    }

    findings = [*state.rule_findings.values(), *state.classifier_findings.values(), *state.findings]
    for objection in objections:
        if objection.handling == "sem_resposta":
            findings.append(
                state.finding(
                    "objecao_sem_resposta",
                    objection.message_index,
                    "O cliente levantou uma objeção e não recebeu resposta.",
                    {source: {"objecao": objection.type}},
                )
            )
    for request in requests:
        if not request.answered and 0 <= request.message_index < len(state.messages):
            findings.append(
                state.finding(
                    "pedido_pendente",
                    request.message_index,
                    "O cliente pediu algo e o pedido ficou sem resposta.",
                    {source: {"pedido": request.description or "pedido do cliente"}},
                )
            )
    for signal in signals:
        if not signal.handled and 0 <= signal.message_index < len(state.messages):
            findings.append(
                state.finding(
                    "sinal_compra_ignorado",
                    signal.message_index,
                    "O cliente mostrou intenção de comprar e não teve retorno.",
                    {source: {}},
                )
            )
    limit = conversation.playbook.limite_demora_minutos
    slow = next(((c, s, m) for c, s, m in metrics.replies if m > limit), None)
    if slow is not None:
        findings.append(
            state.finding(
                "demora_resposta",
                slow[1],
                f"Resposta depois de {duration_pt(slow[2])} de horário comercial "
                f"(limite: {duration_pt(limit)}).",
                {"metrica": {"minutos_uteis": slow[2], "mensagem_do_cliente": slow[0]}},
            )
        )
    if metrics.pending_index is not None and metrics.pending_minutes > limit:
        covered = any(
            f.type in _UNANSWERED_TYPES
            and f.message_index is not None
            and f.message_index >= metrics.pending_index
            for f in findings
        )
        if not covered:
            findings.append(
                state.finding(
                    "cliente_sem_resposta",
                    metrics.pending_index,
                    "O cliente está esperando resposta há "
                    f"{duration_pt(metrics.pending_wall_minutes)} "
                    f"({_business_hours_pt(metrics.pending_minutes)} em horário comercial; "
                    f"limite: {duration_pt(limit)}).",
                    {
                        "metrica": {
                            "minutos_uteis": metrics.pending_minutes,
                            "minutos_corridos": metrics.pending_wall_minutes,
                        }
                    },
                )
            )
    if metrics.follow_up_missing:
        findings.append(
            state.finding(
                "follow_up_ausente",
                None,
                f"O cliente está em silêncio há {duration_pt(metrics.silence_hours * 60)} e não "
                "houve follow-up.",
                {"metrica": {"horas_em_silencio": round(metrics.silence_hours, 1)}},
            )
        )
        interest = any(
            labels & {"pedido_cliente", "sinal_compra"} for labels in state.labels.values()
        )
        if interest:
            findings.append(
                state.finding(
                    "lead_esfriando",
                    None,
                    "O cliente demonstrou interesse e esfriou sem retomada.",
                    {"metrica": {"horas_em_silencio": round(metrics.silence_hours, 1)}},
                )
            )

    outcome = _outcome_suggestion(engine, report, state)
    findings = _broken_promises(state, findings, metrics, outcome)

    disclosures = engine.disclosures([(m.sender, m.text) for m in conversation.messages])
    score, criteria = score_conversation(
        playbook=conversation.playbook,
        findings=findings,
        objections=objections,
        requests=requests,
        signals=signals,
        disclosures=disclosures,
        metrics=metrics,
        sla_minutes=conversation.response_sla_minutes,
        estimated=estimated,
    )
    findings.sort(key=lambda f: (f.message_index if f.message_index is not None else 10**9, f.type))
    suggestion = _safe_suggestion(report.suggestion, engine, state) if report else ""
    chance = estimate_chance(
        stage=report.stage if report else None,
        sentiment=report.sentiment if report else None,
        signals=signals,
        objections=objections,
        requests=requests,
        findings=findings,
        metrics=metrics,
        follow_up_hours=conversation.follow_up_hours,
        outcome=outcome,
    )
    return ConversationAnalysis(
        score=score,
        criteria=criteria,
        findings=findings,
        message_labels={i: sorted(v) for i, v in sorted(state.labels.items()) if v},
        objections=objections,
        requests=requests,
        metrics=metrics,
        layers=state.layers,
        discarded=state.discarded,
        summary=report.summary if report else "",
        suggestion=suggestion,
        sentiment=report.sentiment if report else None,
        stage=report.stage if report else None,
        strengths=report.strengths if report else [],
        improvements=report.improvements if report else [],
        injection_suspected=injection,
        llm_error=llm_error,
        outcome=outcome,
        chance=chance,
        llm=(
            {
                "provider": report.provider,
                "model": report.model,
                "tokens_in": report.tokens_in,
                "tokens_out": report.tokens_out,
                "cached": report.cached,
            }
            if report
            else {}
        ),
    )
