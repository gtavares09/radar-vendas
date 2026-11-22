"""Conjuntos fixos de avaliação: conversas sintéticas com a resposta certa.

- ``desafio``: 20 casos difíceis escritos à mão (negação, citação, injeção, dado disfarçado);
- ``amostras``: as 10 conversas de ``data/samples/synthetic`` (dois por setor);
- ``realistas``: conversas escritas à mão no jeito do WhatsApp de verdade, com horário real, fora
  dos padrões do gerador (``realistas.yaml``). ``realistas-validacao`` foi escrito depois do
  ajuste das regras e nunca serviu para mexer nelas; ``resultados`` tem o desfecho da venda
  anotado (ganha, perdida ou em aberto) para medir a sugestão de resultado;
- ``teste``: conversas do split de teste do gerador (famílias de template que o treino dos
  modelos nunca viu), geradas na hora com semente fixa — a mesma semente dá as mesmas conversas.

A suíte ``ci`` junta desafio, amostras e realistas (rápida, sem rede). A ``completa`` acrescenta o
teste.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from radar.taxonomy import DEFAULT_SEVERITY
from radar_synth import __version__ as synth_version
from radar_synth.challenge import load_challenge
from radar_synth.dataset import build_dataset
from radar_synth.model import ExpectedAlert, PiiAnnotation, SynthConversation, SynthMessage

SUITES = ("ci", "completa")
DEFAULT_TEST_SIZE = 100
DEFAULT_SEED = 20261118


@dataclass(frozen=True, slots=True)
class EvalCase:
    conversation: SynthConversation
    #: ``desafio`` | ``amostras`` | ``teste``
    group: str

    @property
    def id(self) -> str:
        return self.conversation.id


def samples_dir() -> Path:
    """``data/samples/synthetic`` do repositório (ou ``RADAR_SAMPLES_DIR/synthetic``)."""
    from radar.config import get_settings

    configured = get_settings().samples_dir
    if configured is not None:
        return configured / "synthetic"
    return Path(__file__).resolve().parents[3] / "data" / "samples" / "synthetic"


def load_samples(folder: Path | None = None) -> list[SynthConversation]:
    path = (folder or samples_dir()) / "anotacoes.jsonl"
    if not path.is_file():
        raise FileNotFoundError(f"{path} não existe (rode `uv run radar-synth samples`).")
    return [
        SynthConversation.from_dict(json.loads(line))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


#: Terça-feira, 9h: o horário comercial padrão vale para as conversas realistas.
_REALISTIC_START = datetime(2025, 3, 11, 9, 0, 0)


def _realistic_message(index: int, raw: list[Any], seller: str, customer: str) -> SynthMessage:
    sender, minute, text, *rest = raw
    pii = []
    cursor = 0
    for kind, value in rest[0] if rest else []:
        start = text.find(value, cursor)
        if start < 0:
            raise ValueError(f"realistas: '{value}' não está no texto da mensagem {index}")
        pii.append(PiiAnnotation(kind, start, start + len(value), value))
        cursor = start + len(value)
    return SynthMessage(
        index=index,
        sender=sender,
        author=seller if sender == "vendedor" else customer,
        timestamp=_REALISTIC_START + timedelta(minutes=int(minute)),
        kind="texto",
        text=text,
        labels=[],
        pii=pii,
        act="realista",
        family="realista",
        stage="negociacao",
    )


@cache
def load_realistic() -> tuple[tuple[str, SynthConversation], ...]:
    """``(grupo, conversa)`` de ``realistas.yaml``."""
    text = resources.files(__package__).joinpath("realistas.yaml").read_text(encoding="utf-8")
    items = []
    for item in yaml.safe_load(text):
        seller, customer = item["vendedor"], item["cliente"]
        messages = [
            _realistic_message(i, raw, seller, customer) for i, raw in enumerate(item["mensagens"])
        ]
        conversation = SynthConversation(
            id=item["id"],
            seed=0,
            sector=item["setor"],
            split=item["grupo"],
            seller_profile="realista",
            customer_profile="realista",
            outcome=item.get("resultado") or "em_andamento",
            company="Empresa Exemplo",
            seller_display=seller,
            customer_display=customer,
            messages=messages,
            exported_at=messages[-1].timestamp + timedelta(hours=item["exportado_depois_horas"]),
            expected_alerts=[
                ExpectedAlert(kind, DEFAULT_SEVERITY[kind].value, index, item["descricao"])
                for kind, index in item.get("alertas") or []
            ],
            generator_version=synth_version,
        )
        items.append((item["grupo"], conversation))
    return tuple(items)


def load_cases(
    suite: str = "ci", *, size: int = DEFAULT_TEST_SIZE, seed: int = DEFAULT_SEED
) -> list[EvalCase]:
    if suite not in SUITES:
        raise ValueError(f"suíte desconhecida: {suite} (use {', '.join(SUITES)})")
    cases = [EvalCase(c, "desafio") for c in load_challenge()]
    cases += [EvalCase(c, "amostras") for c in load_samples()]
    cases += [EvalCase(c, group) for group, c in load_realistic()]
    if suite == "completa" and size > 0:
        cases += [EvalCase(c, "teste") for c in build_dataset(sizes={"test": size}, seed=seed)]
    return cases
