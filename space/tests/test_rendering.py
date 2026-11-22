"""HTML do Space: escapa o texto da conversa, marca tarjas e evidências sem sobrepor tags."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from radar.offline import analyze_export

SPACE = Path(__file__).resolve().parents[1]
SAMPLES = SPACE.parent / "data" / "samples" / "synthetic"


def _rendering():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("space_rendering", SPACE / "rendering.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["space_rendering"] = module
    spec.loader.exec_module(module)
    return module


rendering = _rendering()


@pytest.fixture(scope="module")
def data():  # type: ignore[no-untyped-def]
    return analyze_export(SAMPLES / "amostra-consorcio-1.zip", playbook="consorcio").to_dict()


def test_conversa_tem_tarja_e_evidencia_sem_dado_original(data):  # type: ignore[no-untyped-def]
    page = rendering.render_conversation(data)
    assert "<span class='radar-tarja'>[EMAIL]</span>" in page
    assert "ffreitas@mail.test" not in page
    assert "<mark class='radar-marca critico'>" in page
    assert page.count("<div class='radar-msg") == len(data["messages"])


def test_alertas_vem_do_mais_grave_para_o_mais_leve(data):  # type: ignore[no-untyped-def]
    page = rendering.render_alerts(data)
    positions = [page.find(f"<li class='{s}'>") for s in ("critico", "atencao")]
    assert -1 not in positions
    assert positions == sorted(positions)


def test_nota_mostra_a_faixa_e_os_criterios(data):  # type: ignore[no-untyped-def]
    page = rendering.render_score(data)
    assert f">{data['score']}</span>" in page
    assert page.count("<tr>") == len(data["criteria"])


def test_texto_da_conversa_e_escapado():
    data = {
        "messages": [
            {
                "index": 0,
                "sender": "cliente",
                "author": "Cliente",
                "kind": "texto",
                "text": "<script>alert(1)</script> [CPF]",
                "pii": [{"type": "CPF", "start": 26, "end": 31}],
            }
        ],
        "alerts": [
            {
                "type": "promessa_indevida",
                "label": "Promessa <b>",
                "severity": "critico",
                "message_index": 0,
                "evidence": "<script>",
                "explanation": "x",
                "layers": ["regra"],
            }
        ],
    }
    page = rendering.render_conversation(data) + rendering.render_alerts(data)
    assert "<script>" not in page
    assert "&lt;script&gt;" in page
    assert "Promessa &lt;b&gt;" in page


def test_resumo_sem_llm_explica_de_onde_veio_a_nota(data):  # type: ignore[no-untyped-def]
    text = rendering.render_summary(data)
    assert "LLM" in text
    with_llm = dict(data, summary="Cliente quer *casa*", suggestion="<b>Oi</b>")
    rendered = rendering.render_summary(with_llm)
    assert "&lt;b&gt;Oi&lt;/b&gt;" in rendered
    assert r"\*casa\*" in rendered


@pytest.mark.parametrize(("score", "label"), [(85, "Bom"), (70, "Pede"), (30, "problemas")])
def test_regua_da_nota(score: int, label: str):
    assert label in rendering.score_band(score)[1]
