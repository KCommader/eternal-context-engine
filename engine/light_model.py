"""Run the embedding model with ONNX Runtime instead of PyTorch.

Same model and same vectors (they differ by less than 0.000001, so nothing has to be
indexed again) for several hundred MB less memory. The word table, 384 of the model's
470 MB, is read straight from the downloaded weights on disk, so only the rows a text
needs are loaded.

`load` returns None whenever anything is missing or unfamiliar, and the engine then uses
sentence-transformers as before. To create the file it runs from (once per model, needs
the `onnx` package):

    .venv/bin/python engine/light_model.py sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
"""
from __future__ import annotations

import json
import os
import struct
import sys
from pathlib import Path
from typing import Any, Callable

import numpy as np

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
WORDS = "embeddings.word_embeddings.weight"


def _snapshot(model_name: str) -> Path | None:
    """Folder of the already downloaded model, if it is a kind this file can run:
    a plain BERT with mean pooling."""
    try:
        from huggingface_hub import snapshot_download

        folder = Path(snapshot_download(model_name, local_files_only=True))
        config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        pooling = json.loads((folder / "1_Pooling" / "config.json").read_text(encoding="utf-8"))
        steps = [m["type"].rsplit(".", 1)[-1] for m in json.loads((folder / "modules.json").read_text(encoding="utf-8"))]
    except Exception:
        return None
    supported = (
        config.get("model_type") == "bert"
        and config.get("hidden_act") == "gelu"
        and config.get("position_embedding_type", "absolute") == "absolute"
        and steps == ["Transformer", "Pooling"]
        and [k for k, on in pooling.items() if k.startswith("pooling_mode_") and on] == ["pooling_mode_mean_tokens"]
        and (folder / "model.safetensors").exists()
        and (folder / "tokenizer.json").exists()
    )
    return folder if supported else None


def _weights(folder: Path) -> dict[str, np.ndarray]:
    """The model's tensors, mapped from disk (nothing is read until it is used)."""
    raw = np.memmap(folder / "model.safetensors", dtype=np.uint8, mode="r")
    size = struct.unpack("<Q", raw[:8].tobytes())[0]
    header = json.loads(raw[8:8 + size].tobytes())
    header.pop("__metadata__", None)
    return {
        name: raw[8 + size + t["data_offsets"][0]:8 + size + t["data_offsets"][1]].view("<f4").reshape(t["shape"])
        for name, t in header.items() if t["dtype"] == "F32"
    }


def _graph_file(folder: Path) -> Path:
    # Named after the exact model revision: another revision needs another file.
    return MODELS_DIR / f"light-{folder.name}.onnx"


def _vocabulary_file(folder: Path) -> Path:
    return MODELS_DIR / f"light-{folder.name}.vocab.npz"


def _tokenizer(folder: Path, max_length: int) -> Callable[[str], list[int]]:
    """Text to token ids, with the compact tokenizer when it was built for this model."""
    if _vocabulary_file(folder).exists():
        from light_tokenizer import LightTokenizer

        return LightTokenizer(_vocabulary_file(folder), max_length).encode
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_truncation(max_length)
    tokenizer.no_padding()
    return lambda text: tokenizer.encode(text).ids


class LightModel:
    def __init__(self, folder: Path, max_seq_length: int):
        import onnxruntime as ort

        weights = _weights(folder)
        self._words = weights[WORDS]
        self._positions = (
            np.array(weights["embeddings.position_embeddings.weight"])
            + weights["embeddings.token_type_embeddings.weight"][0]
        )
        self.max_seq_length = min(max_seq_length, len(self._positions))
        self._ids = _tokenizer(folder, self.max_seq_length)
        options = ort.SessionOptions()
        options.intra_op_num_threads = int(os.getenv("OMP_NUM_THREADS") or min(4, os.cpu_count() or 1))
        options.enable_cpu_mem_arena = False  # give memory back after every text
        options.enable_mem_pattern = False
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self._session = ort.InferenceSession(str(_graph_file(folder)), options, providers=["CPUExecutionProvider"])

    def get_embedding_dimension(self) -> int:
        return int(self._words.shape[1])

    def encode(self, texts: list[str], normalize_embeddings: bool = True, **_: Any) -> np.ndarray:
        """One vector per text. One text at a time: on a CPU that is faster than batches
        (no padding) and needs the least memory."""
        out = np.zeros((len(texts), self.get_embedding_dimension()), dtype=np.float32)
        for row, text in enumerate(texts):
            ids = self._ids(text)
            tokens = self._session.run(None, {
                "x": (self._words[ids] + self._positions[:len(ids)])[None],
                "mask": np.ones((1, len(ids)), dtype=np.int32),
            })[0][0]
            vector = tokens.mean(axis=0)
            out[row] = vector / max(float(np.linalg.norm(vector)), 1e-12) if normalize_embeddings else vector
        return out


def load(model_name: str, max_seq_length: int) -> LightModel | None:
    folder = _snapshot(model_name)
    if folder is None or not _graph_file(folder).exists():
        return None
    try:
        return LightModel(folder, max_seq_length)
    except Exception as exc:
        print(f"   ⚠️  Light model not usable ({type(exc).__name__}: {exc}), using sentence-transformers")
        return None


def build(model_name: str) -> Path:
    """Write the model, minus its word table, as an ONNX file."""
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    folder = _snapshot(model_name)
    if folder is None:
        raise SystemExit(f"{model_name} is not downloaded, or is not a BERT model with mean pooling")
    config = json.loads((folder / "config.json").read_text(encoding="utf-8"))
    dim, eps = config["hidden_size"], config["layer_norm_eps"]
    weights = _weights(folder)
    constants, nodes = [], []

    def const(name: str, value: np.ndarray) -> str:
        constants.append(numpy_helper.from_array(np.ascontiguousarray(value), name))
        return name

    def node(op: str, inputs: list[str], output: str, **attrs: Any) -> str:
        nodes.append(helper.make_node(op, inputs, [output], name=output, **attrs))
        return output

    def linear(x: str, key: str, output: str) -> str:
        product = node("MatMul", [x, const(f"{key}.w", weights[f"{key}.weight"].T)], f"{output}_product")
        return node("Add", [product, const(f"{key}.b", weights[f"{key}.bias"])], output)

    def norm(x: str, key: str, output: str) -> str:
        scale, bias = const(f"{key}.w", weights[f"{key}.weight"]), const(f"{key}.b", weights[f"{key}.bias"])
        return node("LayerNormalization", [x, scale, bias], output, axis=-1, epsilon=eps)

    layers = config["num_hidden_layers"]
    x = norm("x", "embeddings.LayerNorm", "embedded")
    for i in range(layers):
        key = f"encoder.layer.{i}"
        parts = [linear(x, f"{key}.attention.self.{part}", f"{part}{i}") for part in ("query", "key", "value")]
        attended = node("MultiHeadAttention", [*parts, "", "mask"], f"attention{i}",
                        domain="com.microsoft", num_heads=config["num_attention_heads"])
        mixed = linear(attended, f"{key}.attention.output.dense", f"mixed{i}")
        x = norm(node("Add", [x, mixed], f"sum{i}"), f"{key}.attention.output.LayerNorm", f"attended{i}")
        wide = node("Gelu", [linear(x, f"{key}.intermediate.dense", f"wide{i}")], f"gelu{i}")
        narrow = linear(wide, f"{key}.output.dense", f"narrow{i}")
        x = norm(node("Add", [x, narrow], f"total{i}"), f"{key}.output.LayerNorm", "y" if i == layers - 1 else f"layer{i}")
    graph = helper.make_graph(
        nodes, "light-bert",
        [helper.make_tensor_value_info("x", TensorProto.FLOAT, ["texts", "tokens", dim]),
         helper.make_tensor_value_info("mask", TensorProto.INT32, ["texts", "tokens"])],
        [helper.make_tensor_value_info("y", TensorProto.FLOAT, ["texts", "tokens", dim])],
        constants,
    )
    model = helper.make_model(
        graph, ir_version=10,
        opset_imports=[helper.make_opsetid("", 20), helper.make_opsetid("com.microsoft", 1)],
    )
    MODELS_DIR.mkdir(exist_ok=True)
    target = _graph_file(folder)
    onnx.save(model, str(target.with_suffix(".part")))
    target.with_suffix(".part").replace(target)
    build_vocabulary(model_name)
    return target


def build_vocabulary(model_name: str) -> Path | None:
    from light_tokenizer import write_vocabulary

    folder = _snapshot(model_name)
    target = _vocabulary_file(folder)
    try:
        write_vocabulary(folder / "tokenizer.json", target)
    except ValueError as exc:
        print(f"keeping the standard tokenizer: {exc}")
        return None
    return target


if __name__ == "__main__":
    print("written:", build(sys.argv[1]))
