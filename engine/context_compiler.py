"""Deterministic context compiler and live Markdown line-span provenance for ECE.

Resolves retrieved chunks against the live Markdown files on disk without changing
the vector-table schema or requiring a reindex:
  - Exact 1-indexed line citations (`path:L12-L28`)
  - Exact ATX heading breadcrumb (`section`) and file SHA-256 prefix (`source_hash`)
  - Live staleness detection: missing/deleted files are flagged or skipped, and
    edited sections are transparently refreshed from disk before the watcher even
    finishes re-indexing.
  - Contiguous span merging for adjacent/overlapping chunks from the same file.
  - Strict token-budget packing with zero external LLM calls.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_BREADCRUMB_SPLIT_RE = re.compile(r"\s+>\s+(?=#{1,6}\s)")
_WORD_RE = re.compile(r"[a-zA-Z0-9\u00c0-\u024f]{3,}")
_STOP = {
    "the", "and", "for", "that", "this", "with", "from", "have", "has", "had",
    "was", "were", "are", "not", "but", "what", "when", "where", "which", "who",
    "how", "why", "did", "does", "would", "could", "should", "about", "into",
    "their", "there", "these", "those", "been", "being", "will", "can", "all",
    "any", "some", "more", "most", "other", "than", "then", "also", "very",
    "just", "like", "know", "really", "think", "going", "good", "great", "nice",
    "yeah", "sure", "well", "thanks", "thank", "hey", "hello", "que", "los",
    "las", "del", "por", "con", "una", "uno", "para", "como", "pero", "este",
    "esta", "esto", "son", "fue", "hay", "muy", "sin", "sobre", "donde",
    "cuando", "quien", "porque", "todo", "todos", "toda", "todas", "tiene",
}


def _query_terms(text: str) -> list[str]:
    norm = "".join(
        c for c in unicodedata.normalize("NFKD", (text or "").lower())
        if not unicodedata.combining(c)
    )
    return [w for w in _WORD_RE.findall(norm) if w not in _STOP]


def estimate_tokens(text: str) -> int:
    """Fast, conservative token estimate (no external tokenizer dependency).

    Blends character-based and word-based bounds so both dense code and
    natural-language prose (English/Spanish) stay safely under budget.
    """
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4, int(len(text.split()) * 1.35))


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _safe_vault_file(vault: Path, rel_path: str) -> Path | None:
    if not rel_path:
        return None
    try:
        root = vault.resolve()
        candidate = (root / rel_path).resolve()
        if not candidate.is_relative_to(root):
            return None
        return candidate
    except Exception:
        return None


def _load_disk_file(
    vault: Path,
    rel_path: str,
    cache: dict[str, dict[str, Any] | None],
) -> dict[str, Any] | None:
    if rel_path in cache:
        return cache[rel_path]
    full = _safe_vault_file(vault, rel_path)
    if full is None or not full.is_file():
        cache[rel_path] = None
        return None
    try:
        raw_bytes = full.read_bytes()
        content = _normalize_newlines(raw_bytes.decode("utf-8", errors="ignore"))
        lines = content.splitlines()
        sha = hashlib.sha256(raw_bytes).hexdigest()[:12]
        mtime = datetime.fromtimestamp(full.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
        info = {
            "content": content,
            "lines": lines,
            "sha": sha,
            "modified_at": mtime,
        }
    except Exception:
        info = None
    cache[rel_path] = info
    return info


def _section_at_line(lines: list[str], line_no: int) -> str:
    """Return the ATX heading breadcrumb active at 1-indexed `line_no`."""
    stack: list[tuple[int, str]] = []
    in_code = False
    limit = min(max(line_no, 1), len(lines))
    for i in range(limit):
        line = lines[i]
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        m = _HEADING_RE.match(line)
        if m:
            lvl = len(m.group(1))
            title = m.group(2).strip()
            stack = [(l, t) for l, t in stack if l < lvl]
            stack.append((lvl, title))
    return " > ".join(f"{'#' * l} {t}" for l, t in stack)


def _strip_chunk_envelope(chunk_text: str) -> tuple[str, str]:
    """Strip synthetic frontmatter/breadcrumb prefixes added by `chunk_markdown`.

    Returns `(body, breadcrumb_hint)`.
    """
    text = _normalize_newlines(chunk_text or "").strip()
    if not text:
        return "", ""

    # Strip attached YAML frontmatter preamble when present
    if text.startswith("---\n"):
        end = text.find("\n---", 3)
        if end != -1:
            after = text[end + 4 :].lstrip("\n")
            if after:
                text = after

    lines = text.splitlines()
    if not lines:
        return "", ""

    first = lines[0].strip()
    breadcrumb = ""
    # Synthetic breadcrumb added by chunk_markdown:
    #   "# H1 > ## H2\n\n<body...>"  OR  "## H2\n\n## H2\n<body...>"  OR  "## H2\n\n<para...>"
    if _HEADING_RE.match(first) and len(lines) >= 3 and lines[1].strip() == "":
        rest = "\n".join(lines[2:]).strip()
        if rest:
            breadcrumb = first
            return rest, breadcrumb

    return text, breadcrumb


def _find_section_span(lines: list[str], breadcrumb: str) -> tuple[int, int] | None:
    """Locate the 1-indexed `(start_line, end_line)` of a heading named in `breadcrumb`."""
    if not breadcrumb:
        return None
    parts = [p.strip() for p in _BREADCRUMB_SPLIT_RE.split(breadcrumb) if p.strip()]
    target_heading = parts[-1] if parts else breadcrumb.strip()
    m_target = _HEADING_RE.match(target_heading)
    if not m_target:
        return None
    target_level = len(m_target.group(1))
    target_title = m_target.group(2).strip().lower()

    in_code = False
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        if line.strip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        m = _HEADING_RE.match(line)
        if not m:
            continue
        lvl = len(m.group(1))
        title = m.group(2).strip().lower()
        if start_idx is None:
            if title == target_title and lvl == target_level:
                start_idx = idx
        else:
            if lvl <= target_level:
                # Trim trailing blank lines from section
                end_idx = idx - 1
                while end_idx > start_idx and not lines[end_idx].strip():
                    end_idx -= 1
                return start_idx + 1, end_idx + 1

    if start_idx is not None:
        end_idx = len(lines) - 1
        while end_idx > start_idx and not lines[end_idx].strip():
            end_idx -= 1
        return start_idx + 1, end_idx + 1
    return None


def _locate_body_lines(
    content: str,
    lines: list[str],
    body: str,
    breadcrumb: str,
    chunk_index: int,
) -> tuple[int, int] | None:
    """Find 1-indexed `(start_line, end_line)` of `body` inside `content`/`lines`."""
    if not body:
        return None

    # Tier 1: exact verbatim substring match (fastest and exact)
    pos = content.find(body)
    if pos != -1:
        start_line = content.count("\n", 0, pos) + 1
        end_line = start_line + body.count("\n")
        return start_line, min(end_line, len(lines))

    # Tier 2: stripped-line anchor match (handles minor indentation/blank-line normalization)
    body_lines = [ln.strip() for ln in body.splitlines() if ln.strip()]
    if not body_lines:
        return None
    first_need = body_lines[0]
    last_need = body_lines[-1]

    candidates: list[tuple[int, int, int]] = []  # (overlap_score, start_line, end_line)
    for i, disk_line in enumerate(lines):
        if disk_line.strip() != first_need:
            continue
        if len(body_lines) == 1:
            candidates.append((1, i + 1, i + 1))
            continue
        # Scan forward bounded window to match remaining non-empty body lines in order
        max_end = min(len(lines), i + max(len(body_lines) * 3, 40))
        b_idx = 1
        matched_end = i
        for j in range(i + 1, max_end):
            s = lines[j].strip()
            if not s:
                continue
            if b_idx < len(body_lines) and s == body_lines[b_idx]:
                b_idx += 1
                matched_end = j
                if b_idx == len(body_lines):
                    break
        if b_idx == len(body_lines):
            candidates.append((b_idx + 10, i + 1, matched_end + 1))
        elif b_idx >= max(2, len(body_lines) // 2):
            # Partial contiguous anchor match; extend to last_need if nearby
            for j in range(matched_end, max_end):
                if lines[j].strip() == last_need:
                    matched_end = j
                    break
            candidates.append((b_idx, i + 1, matched_end + 1))

    if candidates:
        # Prefer highest line overlap; break ties by matching heading breadcrumb then chunk order
        bread_tail = breadcrumb.split(">")[-1].strip().lower() if breadcrumb else ""

        def _rank(item: tuple[int, int, int]) -> tuple[int, int, int]:
            score, s_ln, _ = item
            sec_match = 1 if (bread_tail and bread_tail in _section_at_line(lines, s_ln).lower()) else 0
            return (score, sec_match, -abs(s_ln - (chunk_index * 15 + 1)))

        _, best_start, best_end = max(candidates, key=_rank)
        return best_start, best_end

    return None


def format_citation(rel_path: str, start_line: int | None, end_line: int | None) -> str:
    if start_line is None:
        return rel_path
    if end_line is None or end_line <= start_line:
        return f"{rel_path}:L{start_line}"
    return f"{rel_path}:L{start_line}-L{end_line}"


def resolve_provenance(
    vault: Path,
    rel_path: str,
    chunk_text: str,
    chunk_index: int = 0,
    file_cache: dict[str, dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Resolve exact line span, heading breadcrumb, file hash and live freshness on disk."""
    cache = file_cache if file_cache is not None else {}
    info = _load_disk_file(vault, rel_path, cache)
    if info is None:
        return {
            "citation": rel_path,
            "start_line": None,
            "end_line": None,
            "section": "",
            "source_hash": "",
            "modified_at": "",
            "provenance_status": "missing",
            "verified": False,
            "live_text": "",
        }

    content: str = info["content"]
    lines: list[str] = info["lines"]
    sha: str = info["sha"]
    modified_at: str = info["modified_at"]

    body, breadcrumb = _strip_chunk_envelope(chunk_text)
    span = _locate_body_lines(content, lines, body, breadcrumb, chunk_index)

    # Also try verbatim match of the full raw chunk (covers chunk 0 with frontmatter verbatim)
    if span is None:
        raw_norm = _normalize_newlines(chunk_text or "").strip()
        pos = content.find(raw_norm) if raw_norm else -1
        if pos != -1:
            s_ln = content.count("\n", 0, pos) + 1
            e_ln = min(s_ln + raw_norm.count("\n"), len(lines))
            span = (s_ln, e_ln)

    if span is not None:
        s_ln, e_ln = span
        section = _section_at_line(lines, s_ln) or breadcrumb
        live_slice = "\n".join(lines[s_ln - 1 : e_ln]).strip()
        return {
            "citation": format_citation(rel_path, s_ln, e_ln),
            "start_line": s_ln,
            "end_line": e_ln,
            "section": section,
            "source_hash": sha,
            "modified_at": modified_at,
            "provenance_status": "verified",
            "verified": True,
            "live_text": live_slice,
        }

    # Chunk text no longer matches disk verbatim -> check if its heading section was edited
    sec_span = _find_section_span(lines, breadcrumb)
    if sec_span is not None:
        s_ln, e_ln = sec_span
        section = _section_at_line(lines, s_ln) or breadcrumb
        live_slice = "\n".join(lines[s_ln - 1 : e_ln]).strip()
        if live_slice:
            return {
                "citation": format_citation(rel_path, s_ln, e_ln),
                "start_line": s_ln,
                "end_line": e_ln,
                "section": section,
                "source_hash": sha,
                "modified_at": modified_at,
                "provenance_status": "updated_on_disk",
                "verified": True,
                "live_text": live_slice,
            }

    return {
        "citation": rel_path,
        "start_line": None,
        "end_line": None,
        "section": breadcrumb,
        "source_hash": sha,
        "modified_at": modified_at,
        "provenance_status": "stale",
        "verified": False,
        "live_text": "",
    }


def enrich_results_with_provenance(vault: Path, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach exact line-span citations and live provenance fields to search results in-place."""
    if not results:
        return results
    cache: dict[str, dict[str, Any] | None] = {}
    for row in results:
        rel = str(row.get("path", ""))
        prov = resolve_provenance(
            vault=vault,
            rel_path=rel,
            chunk_text=str(row.get("text", "")),
            chunk_index=int(row.get("chunk_index", 0) or 0),
            file_cache=cache,
        )
        row["citation"] = prov["citation"]
        row["start_line"] = prov["start_line"]
        row["end_line"] = prov["end_line"]
        row["section"] = prov["section"]
        row["source_hash"] = prov["source_hash"]
        row["modified_at"] = prov["modified_at"]
        row["provenance_status"] = prov["provenance_status"]
        row["verified"] = prov["verified"]
    return results


def _merge_contiguous_items(
    items: list[dict[str, Any]],
    vault: Path,
    file_cache: dict[str, dict[str, Any] | None],
    max_gap_lines: int = 3,
    max_merged_tokens: int = 450,
) -> list[dict[str, Any]]:
    """Merge overlapping or adjacent verified spans from the same file while keeping top rank.

    Capped by `max_merged_tokens` so merging two chunks in one file never monopolizes
    a tight token budget.
    """
    if len(items) < 2:
        return items

    merged: list[dict[str, Any]] = []
    # Map path -> indices inside `merged`
    by_path: dict[str, list[int]] = {}

    for item in items:
        path = item["path"]
        s_ln = item.get("start_line")
        e_ln = item.get("end_line")
        if not item.get("verified") or s_ln is None or e_ln is None:
            merged.append(item)
            continue

        joined = False
        for idx in by_path.get(path, []):
            prev = merged[idx]
            ps, pe = prev["start_line"], prev["end_line"]
            if ps is None or pe is None:
                continue
            # Check overlap or adjacency within max_gap_lines
            if s_ln <= pe + max_gap_lines + 1 and e_ln >= ps - max_gap_lines - 1:
                new_start = min(ps, s_ln)
                new_end = max(pe, e_ln)
                info = _load_disk_file(vault, path, file_cache)
                if info is not None:
                    lines = info["lines"]
                    clamped_end = min(new_end, len(lines))
                    combined_text = "\n".join(lines[new_start - 1 : clamped_end]).strip()
                    if estimate_tokens(combined_text) > max_merged_tokens:
                        continue
                    prev["start_line"] = new_start
                    prev["end_line"] = clamped_end
                    prev["citation"] = format_citation(path, prev["start_line"], prev["end_line"])
                    prev["text"] = combined_text
                    prev["section"] = _section_at_line(lines, prev["start_line"]) or prev["section"]
                    prev["similarity"] = max(prev["similarity"], item["similarity"])
                    prev["fused_score"] = max(prev["fused_score"], item["fused_score"])
                    prev["merged_spans"] = int(prev.get("merged_spans", 1)) + 1
                    joined = True
                    break
        if not joined:
            by_path.setdefault(path, []).append(len(merged))
            merged.append(item)

    return merged


def _multihop_bridge_rows(
    engine: Any,
    query: str,
    pass1_rows: list[dict[str, Any]],
    search_kwargs: dict[str, Any],
) -> list[dict[str, Any]]:
    """Deterministic second-hop retrieval using bridge terms from Pass 1 hits (zero LLM).

    Extracts rare high-IDF bridge terms from the top Pass 1 passages and runs a
    focused secondary query to surface linked notes/sessions that did not share
    exact keywords with the original question.
    """
    if len(pass1_rows) < 2:
        return []

    q_set = set(_query_terms(query))
    bm25 = getattr(engine, "_bm25", None)
    corpus_n = len(getattr(bm25, "ids", [])) if bm25 is not None else 0

    term_counts: Counter[str] = Counter()
    for row in pass1_rows[:4]:
        for tok in set(_query_terms(str(row.get("text", "")))):
            if len(tok) < 5 or tok in q_set or tok.isdigit():
                continue
            # Skip synthetic speaker/id tags like d1, session
            if tok.startswith("session"):
                continue
            term_counts[tok] += 1

    if not term_counts:
        return []

    def _bridge_rank(item: tuple[str, int]) -> tuple[float, int]:
        tok, freq = item
        if bm25 is not None and corpus_n > 0:
            df = bm25.doc_freq(tok)
            # Prefer terms that appear in a few documents (true bridges), not ubiquitous boilerplate
            if df <= 0 or df > max(8, corpus_n * 0.25):
                return (-1.0, 0)
            idf = corpus_n / (df + 1.0)
            return (idf * (1.0 + 0.3 * freq), freq)
        return (float(freq), len(tok))

    ranked_terms = [t for t, _ in sorted(term_counts.items(), key=_bridge_rank, reverse=True) if _bridge_rank((t, term_counts[t]))[0] > 0]
    bridge_terms = ranked_terms[:3]
    if not bridge_terms:
        return []

    bridge_query = f"{query.strip()} {' '.join(bridge_terms)}"
    try:
        extra_payload = engine.search_with_grounding(
            query=bridge_query,
            top_k=10,
            **search_kwargs,
        )
        extra_rows = extra_payload.get("results", [])
    except Exception:
        return []

    seen_ids = {r.get("id") or (r.get("path"), r.get("chunk_index")) for r in pass1_rows}
    novel: list[dict[str, Any]] = []
    for row in extra_rows:
        key = row.get("id") or (row.get("path"), row.get("chunk_index"))
        if key in seen_ids:
            continue
        seen_ids.add(key)
        copy = dict(row)
        copy["fused_score"] = round(float(copy.get("fused_score", 0.0) or 0.0) * 0.85, 6)
        copy["_bridge_hit"] = True
        novel.append(copy)
    return novel


def _trim_text_to_tokens(
    text: str,
    max_tokens: int,
    start_line: int | None,
) -> tuple[str, int | None]:
    """Trim `text` at a clean line/word boundary to fit strictly inside `max_tokens`."""
    if max_tokens <= 8 or not text:
        return "", start_line
    lines = text.splitlines()
    kept: list[str] = []
    for ln in lines:
        candidate = "\n".join(kept + [ln]) + "\n..."
        if estimate_tokens(candidate) > max_tokens:
            break
        kept.append(ln)
    if kept:
        new_end = (start_line + len(kept) - 1) if start_line is not None else None
        return "\n".join(kept).rstrip() + "\n...", new_end

    # Single very long line: trim by words
    words = text.split()
    out_words: list[str] = []
    for w in words:
        candidate = " ".join(out_words + [w]) + " ..."
        if estimate_tokens(candidate) > max_tokens:
            break
        out_words.append(w)
    if not out_words:
        return "", start_line
    return " ".join(out_words) + " ...", start_line


def _format_block(index: int, item: dict[str, Any]) -> str:
    meta_parts: list[str] = []
    if item.get("source_hash"):
        meta_parts.append(f"sha:{item['source_hash'][:8]}")
    if item.get("modified_at"):
        meta_parts.append(item["modified_at"][:10])
    if item.get("section"):
        meta_parts.append(item["section"])
    if item.get("provenance_status") == "updated_on_disk":
        meta_parts.append("refreshed from disk")
    meta = f" ({' · '.join(meta_parts)})" if meta_parts else ""
    return f"### [{index}] {item['citation']}{meta}\n{item['text'].strip()}"


def compile_context(
    engine: Any,
    query: str,
    token_budget: int = 2000,
    namespaces: list[str] | None = None,
    exclude_namespaces: list[str] | None = None,
    tags: list[str] | None = None,
    path_prefix: str | None = None,
    mode: str = "balanced",
    trusted_only: bool = False,
    min_similarity: float | None = None,
    include_stale: bool = False,
    max_per_file: int | None = None,
) -> dict[str, Any]:
    """Compile a cited, freshness-verified, token-budgeted context pack from ECE.

    Zero extra LLM calls: uses ECE's hybrid retrieval (vector + BM25 + section
    routing + time sense + source trust), verifies every span against the live
    Markdown file on disk, merges contiguous spans, and packs strictly inside
    `token_budget`.
    """
    budget = max(150, min(int(token_budget or 2000), 32000))
    per_file_cap = max_per_file if max_per_file is not None else (4 if budget >= 4000 else 3)
    fetch_k = min(36, max(16, budget // 80))

    shared_search_kwargs = {
        "namespaces": namespaces,
        "exclude_namespaces": exclude_namespaces,
        "tags": tags,
        "path_prefix": path_prefix,
        "mode": mode,
        "trusted_only": trusted_only,
        "min_similarity": min_similarity,
        "require_grounded": False,
        "enforce_contract": None,
    }
    payload = engine.search_with_grounding(
        query=query,
        top_k=fetch_k,
        **shared_search_kwargs,
    )
    raw_rows: list[dict[str, Any]] = list(payload.get("results", []))
    grounding: dict[str, Any] = payload.get("grounding", {})

    # Second-hop bridge pass only when Pass 1 concentrated on <= 2 files (zero overhead on diverse hits)
    pass1_files = {str(r.get("path", "")) for r in raw_rows if r.get("path")}
    if budget >= 800 and len(raw_rows) >= 2 and len(pass1_files) <= 2:
        bridge_rows = _multihop_bridge_rows(engine, query, raw_rows, shared_search_kwargs)
        if bridge_rows:
            raw_rows.extend(bridge_rows)

    file_cache: dict[str, dict[str, Any] | None] = {}
    candidates: list[dict[str, Any]] = []
    seen_hashes: set[str] = set()
    stale_skipped = 0
    refreshed_count = 0

    for row in raw_rows:
        rel = str(row.get("path", ""))
        prov = resolve_provenance(
            vault=engine.vault,
            rel_path=rel,
            chunk_text=str(row.get("text", "")),
            chunk_index=int(row.get("chunk_index", 0) or 0),
            file_cache=file_cache,
        )
        status = prov["provenance_status"]
        if status == "missing" or (status == "stale" and not include_stale):
            stale_skipped += 1
            continue

        if status == "updated_on_disk" and prov["live_text"]:
            text = prov["live_text"]
            refreshed_count += 1
        elif status == "verified" and prov["live_text"]:
            text = prov["live_text"]
        else:
            text = str(row.get("text", "")).strip()

        if not text:
            continue

        text_sig = hashlib.sha1(re.sub(r"\s+", " ", text).strip().encode("utf-8")).hexdigest()
        if text_sig in seen_hashes:
            continue
        seen_hashes.add(text_sig)

        candidates.append(
            {
                "path": rel,
                "citation": prov["citation"],
                "start_line": prov["start_line"],
                "end_line": prov["end_line"],
                "section": prov["section"],
                "source_hash": prov["source_hash"],
                "modified_at": prov["modified_at"],
                "provenance_status": status,
                "verified": prov["verified"],
                "namespace": str(row.get("namespace", "")),
                "similarity": float(row.get("similarity", 0.0) or 0.0),
                "fused_score": float(row.get("fused_score", 0.0) or 0.0),
                "text": text,
                "truncated": False,
                "merged_spans": 1,
                "focused": False,
                "bridge_hit": bool(row.get("_bridge_hit", False)),
            }
        )

    max_merged_tokens = max(240, min(520, budget // 4))
    candidates = _merge_contiguous_items(candidates, engine.vault, file_cache, max_merged_tokens=max_merged_tokens)

    # Preserve ECE's RRF relevance rank order (engine already enforces MAX_CHUNKS_PER_FILE).
    # Do NOT push a top-ranked second chunk of a matching file behind low-ranked noise files.
    ordered_candidates = candidates

    verdict = str(grounding.get("verdict", "insufficient_context"))
    confidence = float(grounding.get("confidence", 0.0) or 0.0)

    # Reserve exact overhead for the header and compact sources footer so
    # estimate_tokens(compiled_text) <= budget always holds.
    q_clean = " ".join(query.strip().split())
    q_display = q_clean if len(q_clean) <= 120 else q_clean[:117] + "..."
    header_template = (
        "# Compiled Context\n"
        f"Query: {q_display}\n"
        "Budget: {used}/{budget} tokens · Verdict: {verdict} (confidence: {conf:.2f}) · "
        "Sources: {count} (verified: {verified}, stale skipped: {stale})"
    )
    probe_header = header_template.format(
        used=budget,
        budget=budget,
        verdict=verdict,
        conf=confidence,
        count=99,
        verified=99,
        stale=stale_skipped,
    )
    overhead = estimate_tokens(probe_header) + 28  # header + Sources heading + safety margin

    selected: list[dict[str, Any]] = []
    blocks: list[str] = []
    per_file_counts: dict[str, int] = {}
    used_tokens = overhead
    dropped_count = 0

    for item in ordered_candidates:
        path = item["path"]
        if per_file_counts.get(path, 0) >= per_file_cap:
            dropped_count += 1
            continue

        idx = len(selected) + 1
        source_line_cost = estimate_tokens(f"- [{idx}] {item['citation']} (sha:{item['source_hash'][:8]} · {item['provenance_status']})") + 2
        block = _format_block(idx, item)
        block_cost = estimate_tokens(block) + source_line_cost + 2

        if used_tokens + block_cost <= budget:
            item["tokens"] = estimate_tokens(item["text"])
            selected.append(item)
            blocks.append(block)
            per_file_counts[path] = per_file_counts.get(path, 0) + 1
            used_tokens += block_cost
            continue

        remaining = budget - used_tokens - source_line_cost - 2
        # Overhead of the block heading line alone
        heading_line = block.splitlines()[0]
        body_budget = remaining - estimate_tokens(heading_line) - 4
        if body_budget >= 40:
            trimmed_text, new_end = _trim_text_to_tokens(item["text"], body_budget, item["start_line"])
            if trimmed_text:
                trimmed_item = dict(item)
                trimmed_item["text"] = trimmed_text
                trimmed_item["end_line"] = new_end
                trimmed_item["citation"] = format_citation(path, trimmed_item["start_line"], new_end)
                trimmed_item["truncated"] = True
                trimmed_item["tokens"] = estimate_tokens(trimmed_text)
                trimmed_block = _format_block(idx, trimmed_item)
                trimmed_cost = estimate_tokens(trimmed_block) + source_line_cost + 2
                if used_tokens + trimmed_cost <= budget:
                    selected.append(trimmed_item)
                    blocks.append(trimmed_block)
                    per_file_counts[path] = per_file_counts.get(path, 0) + 1
                    used_tokens += trimmed_cost
                    continue
        dropped_count += 1

    verified_count = sum(1 for it in selected if it.get("verified"))

    def _assemble(items_in: list[dict[str, Any]], blocks_in: list[str]) -> str:
        footer_lines = ["## Sources"]
        for i, it in enumerate(items_in, 1):
            sha_part = f"sha:{it['source_hash'][:8]}" if it.get("source_hash") else "unhashed"
            footer_lines.append(f"- [{i}] {it['citation']} ({sha_part} · {it['provenance_status']})")
        body_part = "\n\n".join(blocks_in) if blocks_in else "_No verified context matched within budget._"
        footer_part = "\n".join(footer_lines) if items_in else ""

        # Compute final token count with header included
        draft_header = header_template.format(
            used=0,
            budget=budget,
            verdict=verdict,
            conf=confidence,
            count=len(items_in),
            verified=sum(1 for it in items_in if it.get("verified")),
            stale=stale_skipped,
        )
        draft_full = "\n\n".join(p for p in (draft_header, body_part, footer_part) if p)
        actual_tokens = estimate_tokens(draft_full)
        final_header = header_template.format(
            used=actual_tokens,
            budget=budget,
            verdict=verdict,
            conf=confidence,
            count=len(items_in),
            verified=sum(1 for it in items_in if it.get("verified")),
            stale=stale_skipped,
        )
        return "\n\n".join(p for p in (final_header, body_part, footer_part) if p)

    compiled_text = _assemble(selected, blocks)
    # Hard invariant guard: if combined formatting pushed over budget by a few tokens,
    # shrink or pop the final block so tokens_used <= token_budget is guaranteed.
    while selected and estimate_tokens(compiled_text) > budget:
        last = selected[-1]
        over = estimate_tokens(compiled_text) - budget
        target_body_tokens = estimate_tokens(last["text"]) - over - 12
        if target_body_tokens >= 30:
            trimmed_text, new_end = _trim_text_to_tokens(last["text"], target_body_tokens, last["start_line"])
            if trimmed_text and trimmed_text != last["text"]:
                last["text"] = trimmed_text
                last["end_line"] = new_end
                last["citation"] = format_citation(last["path"], last["start_line"], new_end)
                last["truncated"] = True
                last["tokens"] = estimate_tokens(trimmed_text)
                blocks[-1] = _format_block(len(selected), last)
                compiled_text = _assemble(selected, blocks)
                continue
        selected.pop()
        blocks.pop()
        dropped_count += 1
        compiled_text = _assemble(selected, blocks)

    tokens_used = estimate_tokens(compiled_text)

    return {
        "query": query,
        "token_budget": budget,
        "tokens_used": tokens_used,
        "grounding": grounding,
        "items": selected,
        "dropped_count": dropped_count,
        "stale_skipped": stale_skipped,
        "refreshed_count": refreshed_count,
        "verified_count": sum(1 for it in selected if it.get("verified")),
        "compiled_text": compiled_text,
    }
