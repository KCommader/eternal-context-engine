"""Regressions found on 2026-12-24: silent watcher, noisy classifier, oversized MEMORY.md."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import engine
import link_check
import memory_files
from memory_classifier import MemoryTier, classify


def _watcher(vault: Path):
    return engine.VaultWatcher(SimpleNamespace(vault=vault))


def test_watcher_accepts_notes_when_the_vault_sits_under_an_ignored_name(tmp_path):
    vault = tmp_path / "ECE" / "live" / "vault"
    w = _watcher(vault)
    assert w._relevant(str(vault / "Knowledge" / "note.md"))
    assert not w._relevant(str(vault / "node_modules" / "x" / "README.md"))
    assert not w._relevant(str(vault / "DASHBOARD.md"))
    assert not w._relevant(str(tmp_path / "elsewhere.md"))


def test_change_arriving_during_a_flush_is_kept(tmp_path):
    first, second = tmp_path / "a.md", tmp_path / "b.md"
    first.write_text("a", encoding="utf-8"), second.write_text("b", encoding="utf-8")
    seen = []
    fake = SimpleNamespace(vault=tmp_path, table=SimpleNamespace(count_rows=lambda: 0),
                           _update_dashboard=lambda *a: None)
    w = engine.VaultWatcher(fake)

    def index_file(p):
        seen.append(p.name)
        if p == first:
            w._pending.add(str(second))

    fake.index_file = index_file
    w._pending.add(str(first))
    w.flush()
    w.flush()
    assert seen == ["a.md", "b.md"]


def test_long_text_that_mentions_a_test_is_never_cache():
    text = ("Verdict: ECE is ahead for memory and search. Worth borrowing a cold walk test and a "
            "scripted link check. Please check the numbers again today before changing anything.")
    assert classify(text).tier != MemoryTier.CACHE
    assert classify("just testing, ignore this").tier == MemoryTier.CACHE


def test_masks_expand_shared_paths_to_every_chunk():
    ix = engine._LexicalIndex(["1", "2", "3"], ["A/xray.md", "A/xray.md", "B/y.md"], ["a", "a", "b"], ["w", "w", "w"])
    assert len(ix.paths_lower) == 2
    assert ix.allowed_mask({"a"}, None, None).tolist() == [True, True, False]
    assert ix.allowed_mask(None, {"a"}, None).tolist() == [False, False, True]
    assert ix.allowed_mask(None, None, "b/").tolist() == [False, False, True]
    assert ix.hide_mask({"a/xray.md"}).tolist() == [False, False, True]
    assert np.asarray(ix.section_mask(["xray"])).tolist() == [True, True, False]


OLD = """# Long-Term Memory

## Rules
- keep me on top

## Log start (added 2026-06-07)
- [2026-06-07T01:00:00] — decision — first
continuation of first
- [2026-07-02T01:00:00] — unknown — second
- undated bullet stays with second
- 2026-12-13 — third
"""


def _vault(tmp_path):
    (tmp_path / "Archive").mkdir()
    (tmp_path / "Archive" / "MEMORY.md").write_text(OLD, encoding="utf-8")
    return tmp_path


def test_convert_then_rollover_loses_nothing(tmp_path):
    vault = _vault(tmp_path)
    memory = vault / "Archive" / "MEMORY.md"
    memory_files.convert(vault, "## Log start")
    july = (vault / "Archive" / "memory" / "2026-07.md").read_text(encoding="utf-8")
    assert "second" in july and "undated bullet" in july
    assert "keep me on top" in memory.read_text(encoding="utf-8")
    with memory.open("a", encoding="utf-8") as f:
        f.write("- [2026-12-24T09:00:00] — decision — appended by an AI\nwith a second line\n")
    assert memory_files.rollover(vault) == 1
    december = (vault / "Archive" / "memory" / "2026-12.md").read_text(encoding="utf-8")
    assert "appended by an AI\nwith a second line" in december and "third" in december
    assert memory_files.rollover(vault) == 0
    assert december == (vault / "Archive" / "memory" / "2026-12.md").read_text(encoding="utf-8")


def test_rollover_refuses_a_file_without_markers(tmp_path):
    vault = _vault(tmp_path)
    with pytest.raises(RuntimeError):
        memory_files.rollover(vault)
    assert (vault / "Archive" / "MEMORY.md").read_text(encoding="utf-8") == OLD


def test_link_check(tmp_path):
    (tmp_path / "Core").mkdir()
    (tmp_path / "Core" / "a.md").write_text("[[b]] [[gone]] [x](b.md) [y](nope.md) [z](https://e.com) `[[code]]`", encoding="utf-8")
    (tmp_path / "Core" / "b.md").write_text("ok", encoding="utf-8")
    assert link_check.broken_links(tmp_path) == [("Core/a.md", "gone"), ("Core/a.md", "nope.md")]
    assert link_check.write_report(tmp_path) == 2
    (tmp_path / "Core" / "a.md").write_text("[[b]]", encoding="utf-8")
    assert link_check.write_report(tmp_path) == 0
    assert not (tmp_path / "Core" / "BROKEN_LINKS.md").exists()


def test_streamed_texts_build_the_same_index():
    import pyarrow as pa

    texts = [f"note {i} about orchard" if i % 3 else None for i in range(4500)]
    ids, paths = [str(i) for i in range(4500)], ["a.md"] * 4500
    whole = engine._LexicalIndex(ids, paths, ["a"] * 4500, [x or "" for x in texts])
    streamed = engine._LexicalIndex(ids, paths, ["a"] * 4500, engine._ColumnTexts(pa.chunked_array([texts[:1000], texts[1000:]])))
    assert whole.vocab == streamed.vocab
    assert np.array_equal(whole.docs, streamed.docs) and np.array_equal(whole.tfs, streamed.tfs)


def test_searches_at_the_same_time_take_turns_reading_the_table(engine_instance):
    """Eight searches at once used to load eight copies of the vectors (2.1 GB)."""
    import threading
    import time

    running, most = 0, 0

    class SlowScan:
        def to_list(self):
            nonlocal running, most
            running += 1
            most = max(most, running)
            time.sleep(0.02)
            running -= 1
            return []

    threads = [threading.Thread(target=engine_instance._scan, args=(SlowScan(),)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert most == 1
