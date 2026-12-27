"""The pinned models: a wrong file is never used, and a model change never mixes vectors."""
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import engine
import ready_models


def test_a_changed_download_is_deleted_and_refused(tmp_path, monkeypatch):
    source = tmp_path / "source.bin"
    source.write_bytes(b"not the real model")
    real_open = ready_models.urllib.request.urlopen
    monkeypatch.setattr(ready_models.urllib.request, "urlopen", lambda url, timeout: real_open(source.as_uri()))
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    spec = next(iter(ready_models.READY.values()))
    folder = tmp_path / "models"
    with pytest.raises(ValueError, match="fingerprint"):
        ready_models._fetch(spec, "onnx/model.onnx", "0" * 64, folder)
    assert list(folder.iterdir()) == []
    good = hashlib.sha256(source.read_bytes()).hexdigest()
    assert ready_models._fetch(spec, "onnx/model.onnx", good, folder).read_bytes() == source.read_bytes()


def test_two_programs_starting_together_download_once(tmp_path, monkeypatch):
    source = tmp_path / "source.bin"
    source.write_bytes(b"model" * 1000)
    real_open, downloads = ready_models.urllib.request.urlopen, []

    def slow_open(url, timeout):
        downloads.append(url)
        time.sleep(0.3)
        return real_open(source.as_uri())

    monkeypatch.setattr(ready_models.urllib.request, "urlopen", slow_open)
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    spec = next(iter(ready_models.READY.values()))
    good = hashlib.sha256(source.read_bytes()).hexdigest()
    with ThreadPoolExecutor(4) as pool:
        jobs = [pool.submit(ready_models._fetch, spec, "onnx/model.onnx", good, tmp_path / "models") for _ in range(4)]
        assert all(job.result().read_bytes() == source.read_bytes() for job in jobs)
    assert len(downloads) == 1


def test_every_ready_model_is_pinned():
    for name, spec in ready_models.READY.items():
        assert name == name.lower()
        assert len(spec.revision) == 40 and len(spec.graph_sha256) == 64 and len(spec.tokenizer_sha256) == 64
        assert spec.pooling in {"first", "last", "mean"}


def test_changing_to_a_model_with_the_same_vector_size_starts_a_new_index(engine_instance, monkeypatch):
    record = Path(engine_instance.db_path) / "embedding_model.txt"
    assert record.read_text(encoding="utf-8") == engine.MODEL_NAME
    dropped = []
    monkeypatch.setattr(engine, "MODEL_NAME", "another/model-same-size")
    monkeypatch.setattr(type(engine_instance.db), "drop_table", lambda self, name: dropped.append(name))
    monkeypatch.setattr(type(engine_instance.db), "create_table", lambda self, name, schema: "new table")
    manifest = engine_instance._manifest
    try:
        assert engine_instance._ensure_table() == "new table"
        assert dropped == [engine.TABLE_NAME] and engine_instance._manifest == {}
    finally:
        engine_instance._manifest = manifest
        monkeypatch.undo()
        record.write_text(engine.MODEL_NAME, encoding="utf-8")


def test_the_compact_word_splitter_gives_the_same_ids():
    from tokenizers import Tokenizer

    spec = ready_models.READY["sentence-transformers/paraphrase-multilingual-minilm-l12-v2"]
    source = ready_models.MODELS_DIR / f"{spec.repo.split('/')[-1]}-{spec.revision[:8]}" / "tokenizer.json"
    if not source.exists():
        pytest.skip("the small model is not downloaded")
    full = Tokenizer.from_file(str(source))
    full.no_padding()
    full.enable_truncation(64)
    split = ready_models._splitter(source, 64)
    for text in ["", "hola", "¿Cuánto cobra el plomero?  45 $", "ERR-7731 naïve ﬁn\n\n- list\tof 日本語", "word " * 200, "😀 ok <mask> </s>"]:
        assert split(text) == full.encode(text).ids, text
