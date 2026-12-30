"""Embedding models that run without PyTorch (ONNX Runtime + tokenizers only).

Each model is pinned: one exact revision and one exact SHA-256 per file. A file that does not
match is deleted and never loaded, so a changed or tampered download cannot reach the engine.
A model here is data (numbers and standard math operations); no code from a model is ever run.

Files are downloaded once from Hugging Face into models/ and used offline from then on.
"""
from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from context_state import file_lock
from home import HOME

MODELS_DIR = Path(os.getenv("OMNI_MODELS_DIR") or HOME / "models")


@dataclass(frozen=True)
class ReadyModel:
    repo: str
    revision: str
    graph: str
    graph_sha256: str
    tokenizer_sha256: str
    pooling: str                 # "first" token, "last" token or "mean" of all tokens
    dim: int
    megabytes: int
    query_prefix: str = ""
    end_token: int | None = None  # added after the text when the tokenizer does not do it


READY: dict[str, ReadyModel] = {
    "qwen/qwen3-embedding-0.6b": ReadyModel(
        repo="onnx-community/Qwen3-Embedding-0.6B-ONNX",
        revision="c25a394dd583836952667c12f008335071b3f43d",
        graph="onnx/model_q4f16.onnx",
        graph_sha256="7f9ebb9a77c428f2b4c2d8ed8a2ee64f292a0b1ce7a3f027ccaaef150ef7bdd1",
        tokenizer_sha256="def76fb086971c7867b829c23a26261e38d9d74e02139253b38aeb9df8b4b50a",
        pooling="last", dim=1024, megabytes=579, end_token=151643,
        query_prefix="Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery:",
    ),
    "ibm-granite/granite-embedding-97m-multilingual-r2": ReadyModel(
        repo="ibm-granite/granite-embedding-97m-multilingual-r2",
        revision="d0638e6c9b1f30388df3fd3187951b547c422883",
        graph="onnx/model_quint8_avx2.onnx",
        graph_sha256="a6022dd8220ea6f6595562a1328ee216f4a94faa55362f2f4747c80f1e78772e",
        tokenizer_sha256="4f2842d568e2724370aec203652a42ac783c7937f8347a1a2cc7506d71f1582f",
        pooling="first", dim=384, megabytes=124,
    ),
    "sentence-transformers/paraphrase-multilingual-minilm-l12-v2": ReadyModel(
        repo="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        revision="e8f8c211226b894fcb81acc59f3b34ba3efd5f42",
        graph="onnx/model_quint8_avx2.onnx",
        graph_sha256="98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f",
        tokenizer_sha256="2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8",
        pooling="mean", dim=384, megabytes=128,
    ),
}


def _sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _fetch(spec: ReadyModel, name: str, sha256: str, folder: Path) -> Path:
    """The file on disk, downloaded if needed. Checked in full right after the download."""
    target = folder / Path(name).name
    if target.exists():
        return target
    if os.getenv("HF_HUB_OFFLINE") == "1":
        raise FileNotFoundError(f"{target} is missing and downloads are turned off (HF_HUB_OFFLINE=1)")
    with file_lock(folder):      # two programs may start for the first time together: the second one waits
        return target if target.exists() else _download(spec, name, sha256, target)


def _download(spec: ReadyModel, name: str, sha256: str, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(target.suffix + ".part")
    url = f"https://huggingface.co/{spec.repo}/resolve/{spec.revision}/{name}"
    print(f"   Downloading {target.name} (model total: {spec.megabytes} MB, only the first time)...")
    try:
        with urllib.request.urlopen(url, timeout=60) as resp, part.open("wb") as out:
            while block := resp.read(1 << 20):
                out.write(block)
        if _sha256(part) != sha256:
            raise ValueError(f"{name} does not match its known fingerprint; it was deleted and not used")
        part.replace(target)
    except urllib.error.URLError as exc:
        raise SystemExit(f"Could not download the model ({exc.reason}). Check the internet connection and start ECE again.") from None
    finally:
        part.unlink(missing_ok=True)
    return target


def _splitter(tokenizer_json: Path, max_length: int) -> Callable[[str], list[int]]:
    """Text to token ids. The compact version, where it applies, gives the same ids and saves
    about 280 MB; it is prepared once, next to the model."""
    import light_tokenizer

    compact = tokenizer_json.with_suffix(".vocab.npz")
    if not compact.exists() and light_tokenizer.supported(json.loads(tokenizer_json.read_text(encoding="utf-8"))):
        with file_lock(tokenizer_json.parent):
            if not compact.exists():
                part = compact.with_suffix(".part")
                light_tokenizer.write_vocabulary(tokenizer_json, part)
                part.replace(compact)
    if compact.exists():
        return light_tokenizer.LightTokenizer(compact, max_length).encode

    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(tokenizer_json))
    tokenizer.no_padding()
    tokenizer.enable_truncation(max_length)
    return lambda text: tokenizer.encode(text).ids


class OnnxEmbedder:
    def __init__(self, spec: ReadyModel, max_seq_length: int):
        import onnxruntime as ort

        folder = MODELS_DIR / f"{spec.repo.split('/')[-1]}-{spec.revision[:8]}"
        self._spec = spec
        self.query_prefix = spec.query_prefix
        self._split = _splitter(_fetch(spec, "tokenizer.json", spec.tokenizer_sha256, folder), max_seq_length)
        self.max_seq_length = max_seq_length
        options = ort.SessionOptions()
        options.intra_op_num_threads = int(os.getenv("OMP_NUM_THREADS") or min(4, os.cpu_count() or 1))
        options.enable_cpu_mem_arena = False  # give memory back after every text
        options.enable_mem_pattern = False
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        graph = _fetch(spec, spec.graph, spec.graph_sha256, folder)
        self._session = ort.InferenceSession(str(graph), options, providers=["CPUExecutionProvider"])
        self._inputs = self._session.get_inputs()
        self._output = self._session.get_outputs()[0].name

    def get_embedding_dimension(self) -> int:
        return self._spec.dim

    def _ids(self, text: str) -> list[int]:
        ids = self._split(text)
        end = self._spec.end_token
        if end is not None and (not ids or ids[-1] != end):
            ids = ids[: self.max_seq_length - 1] + [end]
        return ids

    def _feed(self, ids: list[int]) -> dict[str, np.ndarray]:
        n = len(ids)
        feed = {}
        for spec in self._inputs:
            if spec.name == "input_ids":
                feed[spec.name] = np.array([ids], dtype=np.int64)
            elif spec.name == "attention_mask":
                feed[spec.name] = np.ones((1, n), dtype=np.int64)
            elif spec.name == "position_ids":
                feed[spec.name] = np.arange(n, dtype=np.int64)[None]
            elif spec.name == "token_type_ids":
                feed[spec.name] = np.zeros((1, n), dtype=np.int64)
            else:  # an empty cache of earlier tokens, which text-generation graphs ask for
                kind = np.float16 if "float16" in spec.type else np.float32
                feed[spec.name] = np.zeros((1, spec.shape[1], 0, spec.shape[3]), dtype=kind)
        return feed

    def encode(self, texts: list[str], normalize_embeddings: bool = True, **_: Any) -> np.ndarray:
        """One vector per text. One text at a time: compressed models give slightly different
        vectors when texts share a batch, and on a CPU batches are not faster."""
        out = np.zeros((len(texts), self._spec.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            tokens = self._session.run([self._output], self._feed(self._ids(text)))[0][0].astype(np.float32)
            pooling = self._spec.pooling
            vector = tokens[0] if pooling == "first" else tokens[-1] if pooling == "last" else tokens.mean(axis=0)
            out[row] = vector / max(float(np.linalg.norm(vector)), 1e-12) if normalize_embeddings else vector
        return out


def load(model_name: str, max_seq_length: int) -> OnnxEmbedder | None:
    """The model, or None when it is not one of the ready ones. A failed download or a wrong
    fingerprint is an error, not a reason to fall back to another model in silence."""
    spec = READY.get(model_name.lower())
    return OnnxEmbedder(spec, max_seq_length) if spec else None
