"""Teste de carga da API do Radar: leitura do painel, busca, insights e envio de conversas.

Simula uma equipe usando o painel ao mesmo tempo que um CRM manda conversas por API, e mede a
latência (p50, p95, p99) e a vazão por rota. Só dados sintéticos.

    # contra o Compose (o limite de requisições por usuário precisa estar alto para o teste):
    RADAR_RATE_LIMIT_PER_MINUTE=100000 docker compose up -d
    uv run python scripts/load_test.py --url http://localhost:3000 \\
        --email admin@demo.radar --password "$RADAR_DEMO_PASSWORD" --duration 60 --users 20

As conversas enviadas entram na fila de análise (ficam na empresa de quem fez login).
"""

from __future__ import annotations

import asyncio
import os
import random
import statistics
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated

import httpx
import typer

app = typer.Typer(add_completion=False)

QUERIES = ["cliente achou caro", "vou pensar", "pagamento", "contemplação", "desconto", "proposta"]
#: (peso, nome, método, caminho)
MIX: list[tuple[int, str, str, str]] = [
    (20, "visão geral", "GET", "/api/v1/overview?days=30"),
    (25, "alertas", "GET", "/api/v1/alerts?open_only=true&limit=50"),
    (20, "conversas", "GET", "/api/v1/conversations?limit=50"),
    (15, "busca", "GET", "/api/v1/search?q={query}"),
    (5, "insights", "GET", "/api/v1/insights/team?days=30"),
    (15, "envio por API", "POST", "/api/v1/conversations"),
]


@dataclass
class Stats:
    latencies: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    errors: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    throttled: dict[str, int] = field(default_factory=lambda: defaultdict(int))


def _conversation() -> dict[str, object]:
    start = datetime.now(UTC) - timedelta(hours=2)
    lines = [
        ("cliente", "Oi, quanto fica a parcela do plano de carro?"),
        ("vendedor", "Oi! Fica a partir de R$ 450 por mês, te mando a simulação"),
        ("cliente", "Achei caro, vou pensar"),
        ("vendedor", "Entendo! Tenho um plano com parcela menor, quer ver?"),
    ]
    return {
        "external_id": f"carga-{uuid.uuid4().hex[:12]}",
        "seller_name": "Teste de Carga",
        "customer_name": "Cliente Sintético",
        "playbook": "consorcio",
        "messages": [
            {"sent_at": (start + timedelta(minutes=3 * i)).isoformat(), "sender": who, "text": text}
            for i, (who, text) in enumerate(lines)
        ],
    }


async def _user(
    client: httpx.AsyncClient, deadline: float, stats: Stats, mix: list[tuple[int, str, str, str]]
) -> None:
    weights = [w for w, *_ in mix]
    while time.perf_counter() < deadline:
        _, name, method, path = random.choices(mix, weights=weights)[0]
        started = time.perf_counter()
        try:
            if method == "GET":
                response = await client.get(path.format(query=random.choice(QUERIES)))
            else:
                response = await client.post(path, json=_conversation())
        except httpx.HTTPError:
            stats.errors[name] += 1
            continue
        elapsed = (time.perf_counter() - started) * 1000
        if response.status_code == 429:
            stats.throttled[name] += 1
        elif response.status_code >= 400:
            stats.errors[name] += 1
        else:
            stats.latencies[name].append(elapsed)


def _pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))] if ordered else 0.0


def render(stats: Stats, duration: float, users: int, url: str) -> str:
    lines = [
        f"Teste de carga: {users} usuários simultâneos por {duration:.0f} s contra {url}",
        "",
        "| Rota | Requisições | req/s | p50 (ms) | p95 (ms) | p99 (ms) | máx (ms) | erros | 429 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    total = 0
    for _, name, *_ in MIX:
        values = stats.latencies.get(name, [])
        total += len(values)
        lines.append(
            f"| {name} | {len(values)} | {len(values) / duration:.1f} | "
            f"{_pct(values, 0.5):.0f} | {_pct(values, 0.95):.0f} | {_pct(values, 0.99):.0f} | "
            f"{max(values, default=0):.0f} | {stats.errors.get(name, 0)} | "
            f"{stats.throttled.get(name, 0)} |"
        )
    every = [v for values in stats.latencies.values() for v in values]
    lines += [
        "",
        f"Total: {total} requisições bem-sucedidas, {total / duration:.1f} req/s, mediana "
        f"{statistics.median(every) if every else 0:.0f} ms, p95 {_pct(every, 0.95):.0f} ms, "
        f"{sum(stats.errors.values())} erros, {sum(stats.throttled.values())} recusadas pelo "
        "limite de taxa.",
    ]
    return "\n".join(lines)


@app.command()
def main(
    url: Annotated[
        str, typer.Option(help="Endereço do painel ou da API")
    ] = "http://localhost:3000",
    email: Annotated[str, typer.Option(help="Login (padrão: RADAR_LOAD_EMAIL)")] = "",
    password: Annotated[str, typer.Option(help="Senha (padrão: RADAR_LOAD_PASSWORD)")] = "",
    users: Annotated[int, typer.Option(help="Usuários simultâneos")] = 10,
    duration: Annotated[float, typer.Option(help="Duração em segundos")] = 30.0,
    out: Annotated[Path | None, typer.Option(help="Gravar o resultado em markdown")] = None,
    read_only: Annotated[
        bool,
        typer.Option("--read-only", help="Só leitura: não envia conversas (a base não cresce)"),
    ] = False,
) -> None:
    email = email or os.environ.get("RADAR_LOAD_EMAIL", "")
    password = password or os.environ.get("RADAR_LOAD_PASSWORD", "")
    if not email or not password:
        typer.echo(
            "Informe --email e --password (ou RADAR_LOAD_EMAIL/RADAR_LOAD_PASSWORD).", err=True
        )
        raise typer.Exit(code=2)

    async def run() -> Stats:
        async with httpx.AsyncClient(base_url=url, timeout=60) as login:
            response = await login.post(
                "/api/v1/auth/login", json={"email": email, "password": password}
            )
            response.raise_for_status()
            token = response.json()["access_token"]
        stats = Stats()
        limits = httpx.Limits(max_connections=users * 2, max_keepalive_connections=users * 2)
        async with httpx.AsyncClient(
            base_url=url, timeout=60, limits=limits, headers={"Authorization": f"Bearer {token}"}
        ) as client:
            deadline = time.perf_counter() + duration
            mix = [item for item in MIX if not (read_only and item[2] == "POST")]
            await asyncio.gather(*(_user(client, deadline, stats, mix) for _ in range(users)))
        return stats

    stats = asyncio.run(run())
    report = render(stats, duration, users, url)
    typer.echo(report)
    if out is not None:
        out.write_text(report + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    app()
