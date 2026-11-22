"""Embeddings para a busca em linguagem natural (``intfloat/multilingual-e5-small``, ONNX, CPU).

O modelo transforma cada mensagem **mascarada** num vetor de 384 números; perguntas parecidas
("cliente achou caro") ficam perto das mensagens que falam disso ("tá puxado pra mim"), mesmo sem
palavra em comum. A família E5 pede um prefixo: ``passage:`` para o que é guardado e ``query:``
para a pergunta. Vetores saem normalizados, então o produto escalar é o cosseno.

Pasta esperada (a mesma do repositório no Hugging Face): ``tokenizer.json`` e um destes ONNX,
na ordem de preferência de :data:`ONNX_CANDIDATES`. Sem PyTorch.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

#: Arquivos ONNX aceitos, do preferido (int8, ~118 MB) ao fp32 (~470 MB).
ONNX_CANDIDATES = (
    "onnx/model_quantized.onnx",
    "onnx/model_qint8_avx512_vnni.onnx",
    "onnx/model_int8.onnx",
    "onnx/model.onnx",
)
#: O que baixar do Hugging Face para o runtime (o resto do repositório não é necessário).
HUB_FILES = ("tokenizer.json", "onnx/model_qint8_avx512_vnni.onnx")


def find_onnx(path: Path) -> Path | None:
    return next((path / name for name in ONNX_CANDIDATES if (path / name).is_file()), None)


def is_embedding_dir(path: Path) -> bool:
    return (path / "tokenizer.json").is_file() and find_onnx(path) is not None


class OnnxEmbedder:
    """Modelo de embeddings carregado (tokenizador + sessão do ONNX Runtime)."""

    def __init__(self, path: Path, *, threads: int = 0, max_length: int = 256) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        model_file = find_onnx(path)
        if model_file is None or not (path / "tokenizer.json").is_file():
            raise FileNotFoundError(f"{path}: faltam tokenizer.json ou o arquivo ONNX")
        self.path = path
        self.name = path.name.split("--")[-1]
        self.tokenizer = Tokenizer.from_file(str(path / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.enable_truncation(max_length)
        pad = self.tokenizer.token_to_id("<pad>")
        self.pad_id = pad if pad is not None else (self.tokenizer.token_to_id("[PAD]") or 0)
        options = ort.SessionOptions()
        if threads:
            options.intra_op_num_threads = threads
        options.log_severity_level = 3
        self.session = ort.InferenceSession(
            str(model_file), options, providers=["CPUExecutionProvider"]
        )
        self.input_names = {item.name for item in self.session.get_inputs()}

    def _run(self, texts: Sequence[str]) -> NDArray[np.float32]:
        encodings = self.tokenizer.encode_batch(list(texts))
        width = max(len(e.ids) for e in encodings)
        shape = (len(encodings), width)
        ids = np.full(shape, self.pad_id, dtype=np.int64)
        attention = np.zeros(shape, dtype=np.int64)
        for row, encoding in enumerate(encodings):
            ids[row, : len(encoding.ids)] = encoding.ids
            attention[row, : len(encoding.ids)] = 1
        feeds = {
            "input_ids": ids,
            "attention_mask": attention,
            "token_type_ids": np.zeros(shape, dtype=np.int64),
        }
        hidden = np.asarray(
            self.session.run(None, {k: v for k, v in feeds.items() if k in self.input_names})[0],
            dtype=np.float32,
        )
        # Média dos tokens de verdade (sem o preenchimento) e normalização L2.
        mask = attention[:, :, None].astype(np.float32)
        pooled = (hidden * mask).sum(axis=1) / np.clip(mask.sum(axis=1), 1e-9, None)
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        return np.asarray(pooled / np.clip(norms, 1e-9, None), dtype=np.float32)

    def embed(
        self, texts: Sequence[str], *, query: bool = False, batch_size: int = 32
    ) -> NDArray[np.float32]:
        """Um vetor normalizado por texto. ``query=True`` para a pergunta da busca."""
        prefix = "query: " if query else "passage: "
        prepared = [prefix + (text or "").strip() for text in texts]
        if not prepared:
            return np.zeros((0, 0), dtype=np.float32)
        parts = [
            self._run(prepared[start : start + batch_size])
            for start in range(0, len(prepared), batch_size)
        ]
        return np.concatenate(parts, axis=0)
