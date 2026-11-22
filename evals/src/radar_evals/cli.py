"""CLI ``radar-evals``: avalia o sistema inteiro e escreve o relatório."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer

from radar import __version__ as radar_version
from radar.logs import configure_logging
from radar_evals.cases import DEFAULT_SEED, DEFAULT_TEST_SIZE, SUITES, load_cases
from radar_evals.metrics import summarize
from radar_evals.report import check_gates, render_markdown
from radar_evals.runner import CaseResult, run_suite

app = typer.Typer(
    name="radar-evals",
    help="Avaliação do sistema inteiro do Radar de Vendas (alertas, máscara, nota, custo).",
    no_args_is_help=True,
    add_completion=False,
)


@app.callback()
def _setup() -> None:
    # Os logs da análise (um por conversa) atrapalham a leitura do progresso.
    configure_logging("WARNING", json_output=False)
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")


@app.command()
def run(
    suite: Annotated[str, typer.Option(help=f"Suíte: {', '.join(SUITES)}")] = "ci",
    size: Annotated[int, typer.Option(help="Conversas do split de teste (suíte completa)")] = (
        DEFAULT_TEST_SIZE
    ),
    seed: Annotated[int, typer.Option(help="Semente do split de teste")] = DEFAULT_SEED,
    llm: Annotated[str, typer.Option(help="off | cloud | local")] = "off",
    classifier: Annotated[
        bool, typer.Option(help="Usar o classificador próprio, se disponível")
    ] = True,
    judge: Annotated[bool, typer.Option(help="Julgar resumo e sugestão com um LLM")] = False,
    out: Annotated[Path, typer.Option(help="Pasta do relatório")] = Path("evals/reports"),
    name: Annotated[str | None, typer.Option(help="Nome dos arquivos (padrão: a suíte)")] = None,
    check: Annotated[
        bool, typer.Option(help="Falhar (código 1) se alguma trava de qualidade não passar")
    ] = False,
) -> None:
    """Roda a suíte e grava ``<nome>.md`` e ``<nome>.json``."""
    from radar.offline import build_classifier, build_llm
    from radar.privacy.detector import get_pii_detector

    cases = load_cases(suite, size=size, seed=seed)
    analyzer = build_llm(llm) if llm != "off" else None
    if llm != "off" and analyzer is None:
        typer.secho(
            f"Nenhum provedor de LLM configurado para o modo {llm}.", fg=typer.colors.RED, err=True
        )
        raise typer.Exit(code=2)
    model = build_classifier() if classifier else None
    detector = get_pii_detector()
    typer.echo(
        f"{len(cases)} conversas · LLM {llm} · classificador "
        f"{getattr(model, 'name', 'indisponível')} · máscara {', '.join(detector.layers)}"
    )

    def progress(done: int, total: int, result: CaseResult) -> None:
        mark = "erro" if result.error else f"nota {result.score}"
        typer.echo(f"  [{done}/{total}] {result.case_id}: {mark}", err=True)

    results = run_suite(cases, llm=analyzer, classifier=model, detector=detector, progress=progress)
    summary = summarize(results)
    if judge:
        from radar_evals.judge import build_judge, judge_results

        router = build_judge()
        if router is None:
            typer.secho("Sem LLM para o juiz; pulando.", fg=typer.colors.YELLOW, err=True)
        else:
            summary["juiz"] = judge_results(
                results, router, progress=lambda d, t: typer.echo(f"  juiz {d}/{t}", err=True)
            )

    gates = check_gates(summary)
    meta = {
        "suite": suite,
        "version": radar_version,
        "date": datetime.now(UTC).date().isoformat(),
        "llm": llm,
        "classifier": getattr(model, "name", "indisponível"),
        "pii_layers": ", ".join(detector.layers),
        "gates": [(g.name, g.description, value, ok) for g, value, ok in gates],
    }
    out.mkdir(parents=True, exist_ok=True)
    stem = name or suite
    (out / f"{stem}.md").write_text(render_markdown(summary, meta), encoding="utf-8", newline="\n")
    (out / f"{stem}.json").write_text(
        json.dumps({"meta": meta, "resumo": summary}, ensure_ascii=False, indent=2, default=str)
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    alerts = summary["alertas"]["conversa"]
    typer.echo(
        f"Alertas F1 {alerts['f1'] or 0:.2f} · máscara "
        f"{(summary['mascara']['cobertura'] or 0) * 100:.1f}% · relatório em {out / f'{stem}.md'}"
    )
    failed = [g for g, _, ok in gates if not ok]
    for gate in failed:
        typer.secho(f"Trava falhou: {gate.description}", fg=typer.colors.RED, err=True)
    if check and failed:
        raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
