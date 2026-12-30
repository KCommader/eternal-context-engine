"""Tests for deterministic Context Compiler and live Markdown line-span provenance."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))

from context_compiler import (  # noqa: E402
    compile_context,
    estimate_tokens,
    resolve_provenance,
)
from engine import chunk_markdown  # noqa: E402
from memory_classifier import MemoryTier, already_saved, write_to_tier  # noqa: E402
from screen import Entry  # noqa: E402


class TestProvenanceResolution:
    def test_exact_line_spans_with_frontmatter_and_breadcrumbs(self, tmp_path):
        note = tmp_path / "Projects" / "alpha.md"
        note.parent.mkdir(parents=True)
        content = (
            "---\n"
            "title: Alpha\n"
            "---\n"
            "\n"
            "# Alpha Plan\n"
            "\n"
            "Intro paragraph.\n"
            "\n"
            "## Database\n"
            "\n"
            "We chose PostgreSQL 16 for ACID reliability.\n"
            "Backups run nightly at 02:50 UTC.\n"
            "\n"
            "### Code Example\n"
            "\n"
            "```bash\n"
            "# not a markdown heading\n"
            "pg_dump alpha > backup.sql\n"
            "```\n"
        )
        note.write_text(content, encoding="utf-8")

        chunks = chunk_markdown(content)
        assert len(chunks) >= 2

        # Resolve the Database section chunk
        db_chunk = next(c for c in chunks if "PostgreSQL 16" in c)
        prov = resolve_provenance(tmp_path, "Projects/alpha.md", db_chunk)
        assert prov["verified"] is True
        assert prov["provenance_status"] == "verified"
        assert prov["start_line"] == 9
        assert prov["end_line"] == 12
        assert prov["citation"] == "Projects/alpha.md:L9-L12"
        assert prov["section"] == "# Alpha Plan > ## Database"
        assert len(prov["source_hash"]) == 12

        # Code block comment "# not a markdown heading" must not corrupt section
        code_chunk = next(c for c in chunks if "pg_dump" in c)
        prov_code = resolve_provenance(tmp_path, "Projects/alpha.md", code_chunk)
        assert prov_code["verified"] is True
        assert "not a markdown heading" not in prov_code["section"]
        assert "### Code Example" in prov_code["section"]

    def test_windows_crlf_line_numbers_match_editor(self, tmp_path):
        note = tmp_path / "win.md"
        note.write_bytes(b"# Title\r\n\r\nLine three fact.\r\nLine four fact.\r\n")
        prov = resolve_provenance(tmp_path, "win.md", "Line three fact.\nLine four fact.")
        assert prov["verified"] is True
        assert prov["start_line"] == 3
        assert prov["end_line"] == 4
        assert prov["citation"] == "win.md:L3-L4"

    def test_missing_file_and_path_traversal_blocked(self, tmp_path):
        missing = resolve_provenance(tmp_path, "ghost.md", "old text")
        assert missing["provenance_status"] == "missing"
        assert missing["verified"] is False

        outside = tmp_path.parent / "secret_outside.md"
        outside.write_text("top secret", encoding="utf-8")
        try:
            escaped = resolve_provenance(tmp_path, "../secret_outside.md", "top secret")
            assert escaped["provenance_status"] == "missing"
            assert escaped["verified"] is False
        finally:
            outside.unlink(missing_ok=True)

    def test_updated_on_disk_refreshes_section_live(self, tmp_path):
        note = tmp_path / "Core" / "pricing.md"
        note.parent.mkdir(parents=True)
        note.write_text("# Pricing\n\n## Tier\n\nPrice is 45 USD.\n", encoding="utf-8")
        old_chunk = "# Pricing > ## Tier\n\n## Tier\n\nPrice is 45 USD."

        # Edit disk BEFORE re-indexing
        note.write_text("# Pricing\n\n## Tier\n\nPrice is now 55 USD.\n", encoding="utf-8")

        prov = resolve_provenance(tmp_path, "Core/pricing.md", old_chunk)
        assert prov["provenance_status"] == "updated_on_disk"
        assert prov["verified"] is True
        assert "55 USD" in prov["live_text"]
        assert "45 USD" not in prov["live_text"]
        assert prov["start_line"] == 3


class TestCompileContext:
    def _fake_engine(self, vault: Path, rows: list[dict], verdict: str = "grounded"):
        class _FakeEngine:
            def __init__(self):
                self.vault = vault

            def search_with_grounding(self, **kwargs):
                return {
                    "results": rows,
                    "grounding": {"verdict": verdict, "confidence": 0.88, "reason": "ok"},
                }

        return _FakeEngine()

    def test_merges_adjacent_spans_and_skips_missing_ghosts(self, tmp_path):
        doc = tmp_path / "Knowledge" / "spec.md"
        doc.parent.mkdir(parents=True)
        doc.write_text(
            "# Spec\n"
            "\n"
            "## Auth\n"
            "Use short-lived JWT tokens.\n"
            "Rotate signing keys every 30 days.\n"
            "\n"
            "## Storage\n"
            "Store notes as plain Markdown files.\n"
            "Never lock user files in a proprietary container.\n",
            encoding="utf-8",
        )
        rows = [
            {
                "path": "Knowledge/spec.md",
                "chunk_index": 0,
                "text": "## Auth\nUse short-lived JWT tokens.\nRotate signing keys every 30 days.",
                "namespace": "knowledge",
                "similarity": 0.82,
                "fused_score": 0.05,
            },
            {
                "path": "Knowledge/spec.md",
                "chunk_index": 1,
                "text": "## Storage\nStore notes as plain Markdown files.\nNever lock user files in a proprietary container.",
                "namespace": "knowledge",
                "similarity": 0.78,
                "fused_score": 0.04,
            },
            {
                "path": "Knowledge/deleted.md",
                "chunk_index": 0,
                "text": "Stale deleted fact that should never leak.",
                "namespace": "knowledge",
                "similarity": 0.91,
                "fused_score": 0.06,
            },
        ]
        pack = compile_context(self._fake_engine(tmp_path, rows), query="auth and storage", token_budget=1500)
        assert pack["stale_skipped"] == 1
        assert len(pack["items"]) == 1  # adjacent spans merged into one clean range
        item = pack["items"][0]
        assert item["citation"] == "Knowledge/spec.md:L3-L9"
        assert item["merged_spans"] == 2
        assert "Stale deleted fact" not in pack["compiled_text"]
        assert pack["tokens_used"] <= pack["token_budget"]

    @pytest.mark.parametrize("budget", [160, 300, 800, 2000])
    def test_strict_token_budget_invariant(self, tmp_path, budget):
        doc = tmp_path / "Knowledge" / "big.md"
        doc.parent.mkdir(parents=True)
        paragraphs = [f"## Section {i}\n" + ("Detailed engineering architecture context note. " * 25) for i in range(8)]
        doc.write_text("\n\n".join(paragraphs) + "\n", encoding="utf-8")

        rows = [
            {
                "path": "Knowledge/big.md",
                "chunk_index": i,
                "text": paragraphs[i],
                "namespace": "knowledge",
                "similarity": 0.9 - i * 0.05,
                "fused_score": 0.05 - i * 0.003,
            }
            for i in range(8)
        ]
        pack = compile_context(self._fake_engine(tmp_path, rows), query="architecture", token_budget=budget)
        assert pack["token_budget"] == budget
        assert pack["tokens_used"] <= budget
        assert estimate_tokens(pack["compiled_text"]) <= budget

    def test_refreshes_edited_section_automatically(self, tmp_path):
        doc = tmp_path / "Core" / "limits.md"
        doc.parent.mkdir(parents=True)
        doc.write_text("# Limits\n\n## Cap\n\nMax leverage is 2x.\n", encoding="utf-8")
        stale_row = {
            "path": "Core/limits.md",
            "chunk_index": 0,
            "text": "# Limits > ## Cap\n\n## Cap\n\nMax leverage is 10x.",
            "namespace": "company_core",
            "similarity": 0.85,
            "fused_score": 0.05,
        }
        pack = compile_context(self._fake_engine(tmp_path, [stale_row]), query="max leverage", token_budget=1000)
        assert pack["refreshed_count"] == 1
        assert "2x" in pack["compiled_text"]
        assert "10x" not in pack["compiled_text"]

    def test_very_long_query_does_not_blow_small_budget(self, tmp_path):
        doc = tmp_path / "Core" / "note.md"
        doc.parent.mkdir(parents=True)
        doc.write_text("# Note\n\nImportant fact about deployment.\n", encoding="utf-8")
        row = {
            "path": "Core/note.md",
            "chunk_index": 0,
            "text": "# Note\n\nImportant fact about deployment.",
            "namespace": "company_core",
            "similarity": 0.9,
            "fused_score": 0.05,
        }
        long_q = "deployment details " * 80
        pack = compile_context(self._fake_engine(tmp_path, [row]), query=long_q, token_budget=160)
        assert pack["tokens_used"] <= 160
        assert estimate_tokens(pack["compiled_text"]) <= 160
        assert len(pack["items"]) == 1

    def test_rank_order_preserved_with_exact_disk_lines(self, tmp_path):
        # Preserve top RRF relevance rank (do not demote a high-ranked 2nd chunk behind low-ranked files)
        rows = []
        for idx in range(1, 6):
            p = tmp_path / "Knowledge" / f"doc_{idx}.md"
            p.parent.mkdir(parents=True, exist_ok=True)
            lines = [f"Doc {idx} fact {j} about system module {idx}." for j in range(1, 6)]
            if idx == 3:
                lines[2] = "Critical PostgreSQL vacuum tuning parameter is autovacuum_naptime=15s."
            content = f"# Doc {idx}\n\n" + "\n".join(lines) + "\n"
            p.write_text(content, encoding="utf-8")
            rows.append(
                {
                    "path": f"Knowledge/doc_{idx}.md",
                    "chunk_index": 0,
                    "text": content.strip(),
                    "namespace": "knowledge",
                    "similarity": 0.9 - idx * 0.02,
                    "fused_score": 0.05 - idx * 0.002,
                }
            )
            if idx == 1:
                extra = "Second independent section in doc 1 about backup retention."
                p.write_text(content + "\n\n\n\n\n" + extra + "\n", encoding="utf-8")
                rows.append(
                    {
                        "path": "Knowledge/doc_1.md",
                        "chunk_index": 1,
                        "text": extra,
                        "namespace": "knowledge",
                        "similarity": 0.89,
                        "fused_score": 0.049,
                    }
                )
        pack = compile_context(
            self._fake_engine(tmp_path, rows),
            query="PostgreSQL autovacuum_naptime tuning",
            token_budget=1400,
        )
        assert pack["tokens_used"] <= 1400
        paths = [it["path"] for it in pack["items"]]
        # Top-ranked doc_1 chunks stay at #1 and #2, followed by doc_2..doc_5 in rank order
        assert paths[:6] == [
            "Knowledge/doc_1.md",
            "Knowledge/doc_1.md",
            "Knowledge/doc_2.md",
            "Knowledge/doc_3.md",
            "Knowledge/doc_4.md",
            "Knowledge/doc_5.md",
        ]
        doc3 = next(it for it in pack["items"] if it["path"] == "Knowledge/doc_3.md")
        assert "autovacuum_naptime=15s" in doc3["text"]
        disk_lines = (tmp_path / "Knowledge" / "doc_3.md").read_text(encoding="utf-8").splitlines()
        cited_slice = "\n".join(disk_lines[doc3["start_line"] - 1 : doc3["end_line"]]).strip()
        assert cited_slice == doc3["text"]


class TestRealEngineAndMCPIntegration:
    def test_engine_search_includes_citations_and_compile_context(self, engine_instance):
        res = engine_instance.search_with_grounding(
            "deployment guide docker systemd",
            top_k=3,
            mode="exploratory",
            min_similarity=0.0,
        )
        assert res["results"], "Expected search results"
        first = res["results"][0]
        assert "citation" in first
        assert first["verified"] is True
        assert first["start_line"] is not None
        assert ":L" in first["citation"]

        pack = engine_instance.compile_context(
            "deployment guide docker systemd",
            token_budget=600,
            mode="exploratory",
            min_similarity=0.0,
        )
        assert pack["tokens_used"] <= 600
        assert pack["verified_count"] >= 1
        assert "# Compiled Context" in pack["compiled_text"]
        assert "## Sources" in pack["compiled_text"]

    def test_store_origin_roundtrip_with_dedup_and_screen_entry(self, tmp_path):
        vault = tmp_path / "vault"
        (vault / "Archive").mkdir(parents=True)
        path = write_to_tier(
            "We always deploy with PostgreSQL 16.",
            MemoryTier.LONG_TERM,
            vault,
            category="decision",
            source="claude",
            origin="Projects/db.md:L14-L18",
        )
        assert already_saved("We always deploy with PostgreSQL 16.", MemoryTier.LONG_TERM, vault)
        line = path.read_text(encoding="utf-8").strip().splitlines()[-1]
        entry = Entry(line)
        assert entry.by == "claude"
        assert entry.origin == "Projects/db.md:L14-L18"
        assert entry.text == "We always deploy with PostgreSQL 16."

    def test_mcp_exposes_and_calls_compile_context(self):
        # Keep sys.modules clean if mcp_server wasn't loaded yet (test_mcp patches OMNI_VAULT_PATH on first import)
        preloaded = "mcp_server" in sys.modules
        try:
            import mcp_server

            tools_resp = asyncio.run(
                mcp_server.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
            )
            names = {t["name"] for t in tools_resp["result"]["tools"]}
            assert "compile_context" in names

            mock_response = AsyncMock()
            mock_response.status_code = 200
            mock_response.raise_for_status = lambda: None
            mock_response.json = lambda: {
                "compiled_text": "# Compiled Context\n### [1] Core/USER.md:L1-L3\nTest",
                "tokens_used": 25,
                "token_budget": 1000,
            }

            with patch.object(mcp_server.httpx, "AsyncClient") as mock_client_cls:
                mock_client = AsyncMock()
                mock_client.__aenter__ = AsyncMock(return_value=mock_client)
                mock_client.__aexit__ = AsyncMock(return_value=False)
                mock_client.post = AsyncMock(return_value=mock_response)
                mock_client_cls.return_value = mock_client

                resp = asyncio.run(
                    mcp_server.handle_jsonrpc(
                        {
                            "jsonrpc": "2.0",
                            "id": 2,
                            "method": "tools/call",
                            "params": {
                                "name": "compile_context",
                                "arguments": {"query": "architecture", "token_budget": 1000},
                            },
                        }
                    )
                )
                assert resp["result"]["isError"] is False
                assert "Core/USER.md:L1-L3" in resp["result"]["content"][0]["text"]
        finally:
            if not preloaded:
                sys.modules.pop("mcp_server", None)
