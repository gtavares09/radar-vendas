"""Evals do sistema inteiro: casos, execução pelo caminho real, métricas, relatório e travas."""

from __future__ import annotations

from typing import Any

import pytest

from radar.analysis.models import LLMReport
from radar.taxonomy import DEFAULT_SEVERITY
from radar_evals.cases import load_cases, load_realistic
from radar_evals.judge import JudgeScores, judge_prompt, judge_results
from radar_evals.metrics import alert_metrics, masking_metrics, score_metrics, summarize
from radar_evals.report import GATES, check_gates, render_markdown
from radar_evals.runner import CaseResult, Predicted, run_case, run_suite


@pytest.fixture(scope="module")
def ci_cases():  # type: ignore[no-untyped-def]
    return load_cases("ci")


def _result(**overrides: Any) -> CaseResult:
    base: dict[str, Any] = {
        "case_id": "c1",
        "group": "teste",
        "sector": "consorcio",
        "seller_profile": "bom",
        "platform": "android",
        "language": "pt",
        "expected": [],
    }
    base.update(overrides)
    return CaseResult(**base)


def test_suite_ci_tem_desafio_amostras_e_realistas(ci_cases):  # type: ignore[no-untyped-def]
    groups = {case.group for case in ci_cases}
    assert groups == {
        "desafio",
        "amostras",
        "realistas",
        "realistas-validacao",
        "resultados",
        "resultados-validacao",
        "promessas",
        "promessas-validacao",
    }
    assert sum(1 for c in ci_cases if c.group in ("desafio", "amostras")) == 30
    assert sum(1 for c in ci_cases if c.group == "realistas-validacao") >= 8
    results = [c for c in ci_cases if c.group.startswith("resultados")]
    assert {c.conversation.outcome for c in results} == {"ganha", "perdida", "em_andamento"}


def test_sugestao_de_resultado_entra_no_resumo():  # type: ignore[no-untyped-def]
    from radar_evals.metrics import outcome_metrics
    from radar_evals.runner import CaseResult

    def case(expected: str | None, predicted: str | None, group: str = "resultados") -> CaseResult:
        return CaseResult(
            case_id=f"{expected}-{predicted}",
            group=group,
            sector="generico",
            seller_profile="bom",
            platform="android",
            language="pt",
            expected=[],
            expected_outcome=expected,
            predicted_outcome=predicted,
        )

    block = outcome_metrics(
        [case("ganha", "ganha"), case("perdida", None), case(None, "perdida"), case(None, None)]
    )
    assert (block["tp"], block["fp"], block["fn"]) == (1, 1, 1)
    assert block["sugestoes"] == 2
    assert block["com_resultado"] == 2
    assert block["por_resultado"]["perdida"] == {
        "tp": 0,
        "fp": 1,
        "fn": 1,
        "precisao": 0.0,
        "revocacao": 0.0,
        "f1": 0.0,
    }
    assert block["sugestoes_erradas"] == [
        {"caso": "None-perdida", "grupo": "resultados", "sugerido": "perdida", "esperado": None}
    ]


def test_conversas_realistas_tem_horario_real_e_resposta_valida():
    realistic = load_realistic()
    assert len({c.id for _, c in realistic}) == len(realistic)
    for _group, conversation in realistic:
        times = [m.timestamp for m in conversation.messages]
        assert times == sorted(times), conversation.id
        assert conversation.exported_at > times[-1]
        for alert in conversation.expected_alerts:
            assert alert.type in DEFAULT_SEVERITY, conversation.id
            assert alert.message_index is None or (
                0 <= alert.message_index < len(conversation.messages)
            )
        for message in conversation.messages:
            for pii in message.pii:
                assert message.text[pii.start : pii.end] == pii.value


def test_conversa_realista_passa_pelo_export_inteira(ci_cases):  # type: ignore[no-untyped-def]
    case = next(c for c in ci_cases if c.id == "real-loja-demora")
    for position in range(4):  # Android/iOS, português/inglês
        result = run_case(case, position)
        assert result.error is None
        assert result.aligned, result.platform
        assert ("demora_resposta", 1) in {(p.type, p.message_index) for p in result.predicted}


def test_suite_completa_acrescenta_o_teste_de_forma_deterministica():
    first = [c.id for c in load_cases("completa", size=5)]
    second = [c.id for c in load_cases("completa", size=5)]
    assert first == second
    assert sum(1 for c in load_cases("completa", size=5) if c.group == "teste") == 5


def test_suite_desconhecida():
    with pytest.raises(ValueError, match="suíte"):
        load_cases("nada")


def test_caso_roda_pelo_export_e_bate_com_o_gerador(ci_cases):  # type: ignore[no-untyped-def]
    case = next(c for c in ci_cases if c.id == "amostra-consorcio-1")
    for position in range(4):  # Android/iOS, português/inglês
        result = run_case(case, position)
        assert result.error is None
        assert result.aligned, result.platform
        assert result.seller_identified
        assert ("informacao_enganosa", 5) in {(p.type, p.message_index) for p in result.predicted}
        # A transcrição mascarada é o que o juiz recebe: sem o nome do cliente.
        assert "Fabiana" not in "\n".join(result.transcript)


def test_negacao_do_desafio_nao_gera_alerta(ci_cases):  # type: ignore[no-untyped-def]
    case = next(c for c in ci_cases if c.id == "desafio-negacao-01")
    result = run_case(case, 0)
    assert result.predicted == []
    assert result.expected == []


def test_metricas_de_alerta_por_conversa_e_por_mensagem():
    results = [
        _result(
            expected=[("promessa_indevida", 1, "critico"), ("pedido_pendente", 3, "atencao")],
            predicted=[
                Predicted("promessa_indevida", 2, "critico", ("regra",)),
                Predicted("demora_resposta", 4, "info", ("metrica",)),
            ],
        )
    ]
    metrics = alert_metrics(results)
    assert (metrics["conversa"]["tp"], metrics["conversa"]["fp"], metrics["conversa"]["fn"]) == (
        1,
        1,
        1,
    )
    # Na mensagem errada não conta como acerto exato.
    assert metrics["mensagem"]["tp"] == 0
    assert metrics["criticos"]["revocacao"] == 1.0
    assert metrics["falsos_positivos_por_conversa"] == 1


def test_alerta_critico_falso_fica_listado():
    results = [
        _result(
            group="desafio",
            predicted=[Predicted("promessa_indevida", 1, "critico", ("regra",))],
        )
    ]
    assert alert_metrics(results)["falsos_alarmes_criticos"] == [
        {"caso": "c1", "grupo": "desafio", "tipo": "promessa_indevida"}
    ]


def test_mascara_conta_entidade_coberta_por_qualquer_tipo():
    result = _result(
        gold_entities=[(0, "PIX", 10, 20), (1, "NOME_PESSOA", 0, 5)],
        found_entities=[(0, "TELEFONE", 8, 22), (2, "CPF", 0, 14)],
    )
    metrics = masking_metrics([result])
    assert metrics["cobertura"] == 0.5
    assert metrics["vazamentos"] == [{"caso": "c1", "mensagem": 1, "tipo": "NOME_PESSOA"}]
    assert metrics["trechos_mascarados_a_mais"] == 1


def test_conversa_desalinhada_nao_entra_na_conta_da_mascara():
    metrics = masking_metrics([_result(aligned=False, gold_entities=[(0, "CPF", 0, 3)])])
    assert metrics["entidades"] == 0
    assert metrics["conversas_desalinhadas"] == 1


def test_ordem_das_notas_por_perfil():
    results = [
        _result(seller_profile="bom", score=90),
        _result(seller_profile="problematico", score=40),
    ]
    assert score_metrics(results)["ordem_respeitada"] is True
    results.append(_result(seller_profile="medio", score=95))
    assert score_metrics(results)["ordem_respeitada"] is False


def test_suite_ci_passa_nas_travas_e_gera_relatorio(ci_cases):  # type: ignore[no-untyped-def]
    results = run_suite(ci_cases)
    summary = summarize(results)
    gates = check_gates(summary)
    assert [g.name for g, _, ok in gates if not ok] == []
    assert len(gates) == len(GATES)
    markdown = render_markdown(
        summary,
        {
            "suite": "ci",
            "version": "teste",
            "date": "2026-01-01",
            "llm": "off",
            "classifier": "indisponível",
            "pii_layers": "regex",
            "gates": [(g.name, g.description, v, ok) for g, v, ok in gates],
        },
    )
    assert "## Máscara de dados pessoais" in markdown
    assert "**falhou**" not in markdown


class _FakeLLM:
    name = "falso"

    def analyze(self, conversation, candidates):  # type: ignore[no-untyped-def]
        return LLMReport(
            summary="Cliente pediu proposta.",
            suggestion="Te mando a proposta agora.",
            provider="falso",
            model="m",
            tokens_in=100,
            tokens_out=20,
        )


class _FakeRouter:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete_json(self, *, system: str, user: str, schema: type) -> Any:
        self.prompts.append(user)

        class _Answer:
            value = JudgeScores(
                fidelidade=5, utilidade=4, conformidade=5, clareza=3, alertas=4, comentario="ok"
            )
            provider = "falso"
            model = "juiz"

        return _Answer()


def test_juiz_recebe_so_texto_mascarado_e_tira_a_media(ci_cases):  # type: ignore[no-untyped-def]
    case = next(c for c in ci_cases if c.id == "amostra-imobiliaria-1")
    result = run_case(case, 0, llm=_FakeLLM())
    assert result.llm["tokens_in"] == 100
    router = _FakeRouter()
    judged = judge_results([result], router)  # type: ignore[arg-type]
    assert judged["julgados"] == 1
    assert judged["media"]["clareza"] == 3
    prompt = router.prompts[0]
    assert prompt == judge_prompt(result)
    assert "916.154.253-90" not in prompt  # CPF do cliente nesta amostra
    assert "[CPF]" in prompt
    assert judged["comentarios"] == [{"caso": "amostra-imobiliaria-1", "comentario": "ok"}]
