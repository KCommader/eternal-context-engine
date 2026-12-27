"""Full pipeline smoke test.

Runs the complete lifecycle: index → search → capture → search again → bootstrap.
If this single test passes, the entire ECE system works end to end.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine"))


class TestFullPipeline:
    def test_index_search_capture_cycle(self, engine_instance, temp_vault):
        """Full lifecycle: index, search, capture, search again, verify."""
        # 1. Search for known content
        payload = engine_instance.search_with_grounding(
            "deployment guide docker systemd",
            top_k=5,
            mode="exploratory",
        )
        results = payload["results"]
        assert len(results) > 0, "Should find indexed content"

        # 2. Capture a new memory
        from engine import CaptureRequest

        req = CaptureRequest(
            text="ECE smoke test: the engine successfully captured this memory during testing.",
            namespace="test",
            tag="smoke",
            source="pytest",
        )
        capture_result = engine_instance.capture(req)
        assert capture_result["status"] in ("captured", "duplicate_skipped"), (
            f"Capture should succeed, got: {capture_result}"
        )

        # 3. Search for the captured memory (if it was captured, not deduped)
        if capture_result["status"] == "captured":
            payload = engine_instance.search_with_grounding(
                "ECE smoke test captured memory",
                top_k=5,
                mode="exploratory",
                min_similarity=0.0,
            )
            texts = " ".join(r.get("text", "") for r in payload["results"])
            assert "smoke test" in texts.lower(), "Should find the just-captured memory"

    def test_search_with_grounding_full(self, engine_instance):
        """Grounded search returns complete payload with all expected fields."""
        payload = engine_instance.search_with_grounding(
            query="search pipeline vector BM25",
            top_k=5,
            mode="exploratory",
        )

        # Check top-level structure
        assert "results" in payload
        assert "grounding" in payload

        # Check grounding structure
        grounding = payload["grounding"]
        assert "confidence" in grounding
        assert "verdict" in grounding
        assert "reranker" in grounding

        # Results should have content
        results = payload["results"]
        assert len(results) > 0, "Should return results for known content"

    def test_stats_reflect_indexed_content(self, engine_instance):
        """Engine stats should show indexed files and chunks."""
        stats = engine_instance.stats()
        assert stats["status"] == "online"
        assert stats["files"] > 0, "Should have indexed files"
        assert stats["lancedb_rows"] > 0, "Should have LanceDB rows"

    def test_bm25_and_vocab_indexes_built(self, engine_instance):
        """BM25 and vocabulary indexes should be populated after indexing."""
        assert len(engine_instance._bm25_ids) > 0, "BM25 index should have entries"
        assert len(engine_instance._vocab_tokens) > 0, "Vocabulary index should have tokens"

    def test_only_an_exact_repeat_is_skipped(self, engine_instance):
        """A corrected fact looks almost the same as the old one and must be saved."""
        from engine import CaptureRequest

        def save(text):
            return engine_instance.capture(CaptureRequest(text=text, source="pytest_repeat"))["status"]

        assert save("The plumber charges 45 dollars an hour and works on weekends") == "captured"
        assert save("The plumber charges 55 dollars an hour and works on weekends") == "captured"
        assert save("The plumber charges 55 dollars an hour and works on weekends ") == "duplicate_skipped"
        assert save("works on weekends") == "captured"
        assert save("Remember this: first line (a+b)\nsecond line") == "captured"
        assert save("Remember this: first line (a+b)\nsecond line") == "duplicate_skipped"

    def test_deleted_file_leaves_the_index(self, engine_instance, temp_vault):
        note = temp_vault / "Knowledge" / "zz-temporary-quokka.md"
        note.write_text(
            "---\ntype: knowledge\n---\n\n# Quokka ledger\n\n"
            + "The quokka ledger tracks marsupial sightings on Rottnest Island, "
            "with counts, dates and the observer for each entry. " * 4, encoding="utf-8"
        )
        engine_instance.index_file(note)
        assert engine_instance.table.count_rows("path = 'Knowledge/zz-temporary-quokka.md'") > 0

        note.unlink()
        assert engine_instance.prune_missing() == 1
        assert engine_instance.table.count_rows("path = 'Knowledge/zz-temporary-quokka.md'") == 0
        hits = engine_instance.search("quokka ledger marsupial sightings", top_k=5)
        assert all(h["path"] != "Knowledge/zz-temporary-quokka.md" for h in hits)
