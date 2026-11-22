"""Publica o dataset e os modelos do Radar no Hugging Face Hub.

Sem ``--yes`` só mostra o plano. Precisa de ``HF_TOKEN`` (token com escrita, gratuito).

    uv run python scripts/publish_hf.py dataset --namespace SEU_USUARIO
    uv run python scripts/publish_hf.py model pii-ner-ptbr --namespace SEU_USUARIO
    uv run python scripts/publish_hf.py space --namespace SEU_USUARIO
    uv run python scripts/publish_hf.py tudo --namespace SEU_USUARIO --yes

O pacote do dataset sai de ``uv run radar-synth export-hf --dataset data/generated/<versão>``;
os modelos, de ``uv run radar-train run <modelo>`` (extra ``train``). O Space é montado na hora em
``data/hf/space``: a app Gradio de ``space/``, o pacote ``radar``, os playbooks e as amostras.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Annotated

import typer

ROOT = Path(__file__).resolve().parents[1]
DATASET_DIR = ROOT / "data" / "hf" / "radar-vendas-conversas-sinteticas"
MODELS = ("pii-ner-ptbr", "sales-intent-ptbr")
SPACE_DIR = ROOT / "data" / "hf" / "space"
SPACE_NAME = "radar-vendas"

app = typer.Typer(help=__doc__, no_args_is_help=True)

Namespace = Annotated[str, typer.Option(help="Usuário ou organização no Hugging Face")]
Yes = Annotated[bool, typer.Option("--yes", help="Publica de verdade (sem isso, só o plano)")]


def _token(yes: bool) -> str | None:
    token = os.environ.get("HF_TOKEN")
    if yes and not token:
        typer.echo("Defina HF_TOKEN (token com escrita do Hugging Face).", err=True)
        raise typer.Exit(code=1)
    return token


def _show(repo_id: str, folder: Path, files: list[Path]) -> None:
    total = sum(p.stat().st_size for p in files) / 1_000_000
    typer.echo(f"{repo_id}: {len(files)} arquivos, {total:.0f} MB")
    for path in files:
        typer.echo(f"  {path.relative_to(folder).as_posix()}")


@app.command()
def dataset(namespace: Namespace, folder: Path = DATASET_DIR, yes: Yes = False) -> None:
    """Publica o dataset sintético (CC BY 4.0)."""
    from radar_training.publish import dataset_id, publish_folder

    if not (folder / "README.md").is_file():
        typer.echo(
            f"{folder} não tem o pacote. Rode: uv run radar-synth export-hf --dataset <pasta>",
            err=True,
        )
        raise typer.Exit(code=1)
    repo_id = dataset_id(namespace)
    files = [p for p in sorted(folder.rglob("*")) if p.is_file()]
    _show(repo_id, folder, files)
    if yes:
        typer.echo(
            publish_folder(folder, repo_id, repo_type="dataset", files=files, token=_token(yes))
        )


@app.command()
def model(
    name: Annotated[str, typer.Argument(help="pii-ner-ptbr ou sales-intent-ptbr")],
    namespace: Namespace,
    models: Path = ROOT / "models",
    yes: Yes = False,
) -> None:
    """Publica um modelo (pesos do Transformers, ONNX e model card)."""
    from radar_training.publish import dataset_id, model_plan, publish_folder

    folder = models / name
    repo_id = f"{namespace}/{name}"
    files = model_plan(folder, repo_id, dataset_id=dataset_id(namespace))
    _show(repo_id, folder, files)
    if yes:
        typer.echo(
            publish_folder(folder, repo_id, repo_type="model", files=files, token=_token(yes))
        )


def build_space(target: Path = SPACE_DIR) -> list[Path]:
    """Monta a pasta do Space: app, pacote ``radar``, playbooks e amostras sintéticas."""
    if target.exists():
        shutil.rmtree(target)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "tests")
    shutil.copytree(ROOT / "space", target, ignore=ignore)
    shutil.copytree(ROOT / "backend" / "src" / "radar", target / "radar", ignore=ignore)
    (target / "playbooks").mkdir()
    for path in sorted((ROOT / "playbooks").glob("*.yaml")):
        shutil.copy2(path, target / "playbooks" / path.name)
    (target / "samples").mkdir()
    for path in sorted((ROOT / "data" / "samples" / "synthetic").glob("*.zip")):
        shutil.copy2(path, target / "samples" / path.name)
    shutil.copy2(ROOT / "LICENSE", target / "LICENSE")
    return [p for p in sorted(target.rglob("*")) if p.is_file()]


@app.command()
def space(
    namespace: Namespace,
    yes: Yes = False,
    with_models: Annotated[
        bool, typer.Option(help="Aponta o Space para os modelos publicados em <namespace>/")
    ] = False,
) -> None:
    """Monta e publica o Space (Gradio). As chaves de LLM ficam nos Secrets do Space."""
    files = build_space()
    repo_id = f"{namespace}/{SPACE_NAME}"
    _show(repo_id, SPACE_DIR, files)
    if not yes:
        typer.echo(f"Pasta pronta em {SPACE_DIR} (teste: cd {SPACE_DIR} && python app.py).")
        return
    from huggingface_hub import HfApi

    api = HfApi(token=_token(yes))
    api.create_repo(repo_id, repo_type="space", space_sdk="gradio", exist_ok=True)
    if with_models:
        api.add_space_variable(repo_id, "RADAR_NER_HUB_ID", f"{namespace}/pii-ner-ptbr")
        api.add_space_variable(repo_id, "RADAR_CLASSIFIER_HUB_ID", f"{namespace}/sales-intent-ptbr")
    commit = api.upload_folder(
        folder_path=str(SPACE_DIR),
        repo_id=repo_id,
        repo_type="space",
        commit_message="Publica a demonstração do Radar de Vendas",
    )
    typer.echo(str(commit))
    typer.echo(
        "Para resumo e sugestão, adicione GROQ_API_KEY e/ou GEMINI_API_KEY em Settings → "
        "Secrets do Space."
    )


@app.command()
def tudo(namespace: Namespace, yes: Yes = False) -> None:
    """Dataset, os dois modelos e o Space."""
    dataset(namespace, DATASET_DIR, yes)
    for name in MODELS:
        model(name, namespace, ROOT / "models", yes)
    space(namespace, yes, with_models=True)
    if not yes:
        typer.echo("Só o plano. Para publicar: --yes (com HF_TOKEN no ambiente).")


if __name__ == "__main__":
    sys.exit(app())
