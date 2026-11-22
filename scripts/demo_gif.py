"""Grava o GIF da demonstração do README navegando pelo painel de verdade (Playwright + Pillow).

Precisa do painel no ar com a empresa de demonstração (``docker compose up``) e do Chromium do
Playwright (uma vez: ``uv run --with playwright playwright install chromium``):

    uv run --with playwright python scripts/demo_gif.py \\
        --email gestor@demo.radar --password "$RADAR_DEMO_PASSWORD"

Só dados sintéticos aparecem: a empresa de demonstração é inventada.
"""

from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Annotated

import typer
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
app = typer.Typer(add_completion=False)


@app.command()
def main(
    url: Annotated[str, typer.Option(help="Endereço do painel")] = "http://localhost:3000",
    email: Annotated[
        str, typer.Option(help="Login (gestor da demonstração)")
    ] = "gestor@demo.radar",
    password: Annotated[str, typer.Option(help="Senha (padrão: RADAR_DEMO_PASSWORD)")] = "",
    out: Annotated[Path, typer.Option(help="Arquivo GIF")] = ROOT / "docs" / "img" / "demo.gif",
    width: Annotated[int, typer.Option(help="Largura do GIF")] = 960,
) -> None:
    from playwright.sync_api import sync_playwright

    password = password or os.environ.get("RADAR_DEMO_PASSWORD", "")
    if not password:
        typer.echo("Informe --password (ou RADAR_DEMO_PASSWORD).", err=True)
        raise typer.Exit(code=2)
    frames: list[tuple[bytes, int]] = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800}, device_scale_factor=1)

        def shot(milliseconds: int) -> None:
            page.wait_for_timeout(600)
            frames.append((page.screenshot(), milliseconds))

        page.goto(f"{url}/login")
        page.get_by_label("E-mail").fill(email)
        page.get_by_label("Senha").fill(password)
        page.get_by_role("button", name="Entrar").click()
        page.wait_for_url(f"{url}/")
        page.get_by_text("O que precisa de você agora").wait_for()
        shot(3200)

        page.goto(f"{url}/alertas?severity=critico")
        page.get_by_role("heading", name="Alertas").wait_for()
        shot(2600)

        # A conversa do alerta crítico mais recente, aberta no trecho do alerta.
        alert = page.request.get(f"{url}/api/v1/alerts?severity=critico&open_only=true&limit=1")
        item = alert.json()["items"][0]
        page.goto(f"{url}/conversas/{item['conversation_id']}#m-{item['message_id']}")
        page.get_by_text("Como eu responderia?").first.wait_for()
        shot(2800)
        page.get_by_text("Como eu responderia?").first.click()
        page.get_by_role("heading", name="Como eu responderia?").wait_for()
        shot(3000)

        page.goto(f"{url}/busca?q=cliente%20achou%20caro")
        page.get_by_text("Busca pelo sentido").wait_for()
        shot(2800)

        page.goto(f"{url}/insights")
        page.get_by_text("Para a reunião da equipe").wait_for()
        shot(3200)
        browser.close()

    images = []
    for data, _ in frames:
        image = Image.open(io.BytesIO(data)).convert("RGB")
        height = round(image.height * width / image.width)
        images.append(
            image.resize((width, height), Image.Resampling.LANCZOS).quantize(
                colors=128, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE
            )
        )
    out.parent.mkdir(parents=True, exist_ok=True)
    images[0].save(
        out,
        save_all=True,
        append_images=images[1:],
        duration=[ms for _, ms in frames],
        loop=0,
        optimize=True,
    )
    typer.echo(f"{out} ({len(images)} quadros, {out.stat().st_size / 1_000_000:.1f} MB)")


if __name__ == "__main__":
    app()
