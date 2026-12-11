"""Radar de Vendas — demonstração no Hugging Face Spaces.

Cole uma conversa do WhatsApp (ou envie o export .zip/.txt) e veja a máscara dos dados pessoais,
os alertas com a evidência marcada, a nota explicada, o resumo e a próxima mensagem sugerida.

Roda o mesmo código do Radar (``radar.offline``), em memória: nada é gravado. Com LLM, só o texto
mascarado sai daqui. Localmente:

    uv run --with gradio python space/app.py
"""

from __future__ import annotations

import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_SAMPLES = HERE.parent / "data" / "samples" / "synthetic"

# No Space, o pacote `radar`, os playbooks e as amostras vão junto da app (scripts/publish_hf.py).
if (HERE / "playbooks").is_dir():
    os.environ.setdefault("RADAR_PLAYBOOKS_DIR", str(HERE / "playbooks"))
os.environ.setdefault("RADAR_DATA_DIR", str(Path(tempfile.gettempdir()) / "radar-space"))
os.environ.setdefault("RADAR_TRANSCRIPTION_ENABLED", "false")
# Privacidade também com o Gradio: nada de telemetria de uso.
os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")

import gradio as gr  # noqa: E402
from rendering import (  # noqa: E402
    CSS,
    render_alerts,
    render_conversation,
    render_score,
    render_summary,
)

from radar.ingest import open_export  # noqa: E402
from radar.offline import (  # noqa: E402
    OfflineError,
    analyze_export,
    build_classifier,
    build_llm,
)
from radar.playbooks import available_playbooks  # noqa: E402

#: O Space é público: o máximo de análises com LLM por hora (as cotas grátis são do dono).
LLM_PER_HOUR = int(os.environ.get("RADAR_SPACE_LLM_PER_HOUR", "30"))
MAX_MESSAGES = 1500
MAX_TEXT_CHARS = 200_000

PRIVACY = """
**Privacidade.** Use só conversas fictícias ou suas. Nada é gravado: a análise roda em memória e
some quando a página fecha. CPF, telefone, e-mail, nomes e outros dados pessoais viram tarjas
(`[CPF]`, `[TELEFONE]`…) **antes** de qualquer análise; com o LLM ligado, só esse texto mascarado
vai para o provedor (Groq ou Gemini, planos gratuitos). As conversas de exemplo são 100% sintéticas.
"""

INTRO = """
# Radar de Vendas
Supervisor de vendas com IA para equipes que vendem pelo WhatsApp: aponta riscos e oportunidades
perdidas com a evidência marcada, dá uma nota explicável e sugere a próxima mensagem — em
português, com LGPD em primeiro lugar. [Código no GitHub](https://github.com/gtavares09/radar-vendas).
"""


class _HourlyBudget:
    """Janela deslizante de uma hora, compartilhada por todos os visitantes."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._used: list[float] = []
        self._lock = threading.Lock()

    def take(self) -> bool:
        now = time.monotonic()
        with self._lock:
            self._used = [t for t in self._used if now - t < 3600]
            if len(self._used) >= self.limit:
                return False
            self._used.append(now)
            return True


_budget = _HourlyBudget(LLM_PER_HOUR)
_llm = build_llm("cloud")
_classifier = build_classifier()


def _samples_dir() -> Path:
    local = HERE / "samples"
    return local if local.is_dir() else REPO_SAMPLES


#: Texto de cada exemplo → o zip de onde ele veio. Ao analisar um exemplo, o Radar lê o zip, que
#: traz o título da conversa e a transcrição dos áudios (o texto colado não traz).
_EXAMPLE_FILES: dict[str, Path] = {}


def load_examples() -> list[tuple[str, str, str]]:
    """``(rótulo, texto do export, playbook)`` das amostras sintéticas."""
    examples = []
    for path in sorted(_samples_dir().glob("*.zip")):
        with open_export(path) as bundle:
            text = bundle.chat_text
        _EXAMPLE_FILES[text] = path
        sector = path.stem.removeprefix("amostra-").rsplit("-", 1)[0]
        profile = "vendedor com problemas" if path.stem.endswith("-1") else "bom atendimento"
        examples.append((f"{sector.capitalize()} · {profile}", text, sector))
    return examples


def analyze(
    text: str, file: str | None, playbook: str, seller: str, use_llm: bool
) -> tuple[str, str, str, str, dict[str, Any]]:
    if file:
        source: Path | str = Path(file)
        filename = Path(file).name
    elif text in _EXAMPLE_FILES:
        source, filename = _EXAMPLE_FILES[text], None
    elif text and text.strip():
        if len(text) > MAX_TEXT_CHARS:
            raise gr.Error(
                "Conversa grande demais para a demonstração (limite: 200 mil caracteres)."
            )
        source, filename = text, None
    else:
        raise gr.Error("Cole uma conversa exportada do WhatsApp ou envie o arquivo .zip/.txt.")

    llm, note = None, ""
    if use_llm:
        if _llm is None:
            note = (
                "ℹ️ Nenhuma chave de LLM configurada neste Space: análise só com regras e métricas."
            )
        elif _budget.take():
            llm = _llm
        else:
            note = (
                "ℹ️ O limite de análises com LLM desta hora acabou (as cotas gratuitas são "
                "compartilhadas). Esta análise saiu só com regras e métricas."
            )
    try:
        result = analyze_export(
            source,
            filename=filename,
            playbook=playbook,
            seller_hint=seller.strip() or None,
            llm=llm,
            classifier=_classifier,
            max_messages=MAX_MESSAGES,
        )
    except OfflineError as exc:
        raise gr.Error(str(exc)) from exc
    data = result.to_dict()
    if llm is not None and data["llm_error"]:
        note = "ℹ️ O LLM não respondeu agora; a análise saiu só com regras e métricas."
    return (
        render_score(data),
        render_conversation(data),
        render_alerts(data),
        render_summary(data, note),
        data,
    )


def build_app() -> gr.Blocks:
    examples = load_examples()
    playbooks = available_playbooks()
    with gr.Blocks(title="Radar de Vendas", analytics_enabled=False) as demo:
        gr.Markdown(INTRO)
        with gr.Row(equal_height=False):
            with gr.Column(scale=5):
                with gr.Tab("Colar a conversa"):
                    text = gr.Textbox(
                        label="Conversa exportada do WhatsApp",
                        placeholder="25/03/2025 09:12 - Carla: Bom dia! Em que posso ajudar?",
                        lines=14,
                        max_lines=24,
                    )
                with gr.Tab("Enviar o export"):
                    file = gr.File(
                        label="Arquivo .zip ou .txt (WhatsApp → Mais → Exportar conversa)",
                        file_types=[".zip", ".txt"],
                        type="filepath",
                    )
                with gr.Row():
                    playbook = gr.Dropdown(
                        playbooks, value="consorcio", label="Setor (playbook)", scale=2
                    )
                    seller = gr.Textbox(
                        label="Nome do vendedor (opcional)",
                        placeholder="como aparece na conversa",
                        scale=3,
                    )
                use_llm = gr.Checkbox(
                    value=_llm is not None,
                    interactive=_llm is not None,
                    label="Usar LLM para resumo, sugestão e revisão dos alertas",
                )
                button = gr.Button("Analisar", variant="primary")
                gr.Examples(
                    examples=[[t, p] for _, t, p in examples],
                    example_labels=[label for label, _, _ in examples],
                    inputs=[text, playbook],
                    label="Conversas de exemplo (sintéticas)",
                )
                gr.Markdown(PRIVACY)
            with gr.Column(scale=6):
                score = gr.HTML(label="Nota")
                alerts = gr.HTML(label="Alertas")
                summary = gr.Markdown()
                with gr.Accordion("Conversa mascarada, com a evidência marcada", open=True):
                    conversation = gr.HTML()
                with gr.Accordion("Resultado completo (JSON, só texto mascarado)", open=False):
                    raw = gr.JSON()
        button.click(
            analyze,
            inputs=[text, file, playbook, seller, use_llm],
            outputs=[score, conversation, alerts, summary, raw],
            concurrency_limit=4,
        )
    return demo


if __name__ == "__main__":
    build_app().queue(max_size=32).launch(
        css=CSS,
        max_file_size="20mb",
        server_name=os.environ.get("GRADIO_SERVER_NAME", "127.0.0.1"),
        footer_links=["gradio"],
    )
