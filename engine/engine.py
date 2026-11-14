"""
Omniscience Engine
==================
A local, AI-agnostic eternal context system for personal AI assistants.

Combines:
  - Obsidian Markdown vault (human-readable, visually browsable)
  - LanceDB vector database (lightning-fast semantic search)

Usage:
  python engine.py --vault ./vault --watch    # Watch vault and serve API
  python engine.py --vault ./vault --reindex  # Force full re-index
  python engine.py --vault ./vault --search "your query here"

API Endpoints (default http://127.0.0.1:8765):
  GET  /health
  POST /search
  POST /search/grounded
  GET  /policy/grounding
  POST /capture
  POST /admin/reindex
  POST /admin/cleanup

Auth:
  - Default single key (full access): OMNI_API_KEY
  - Optional role split keys:
      OMNI_API_KEYS_READ=token1,token2
      OMNI_API_KEYS_WRITE=token3
      OMNI_API_KEYS_ADMIN=token4
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import threading
import time
import unicodedata
from collections import Counter, OrderedDict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import lancedb
import numpy as np
import pyarrow as pa
import uvicorn
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sentence_transformers import CrossEncoder, SentenceTransformer
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

# BM25 — optional but strongly recommended. Installed via requirements.txt.
# When present, search_with_grounding retrieves candidates from both vector
# and keyword paths, then merges before the reranker sees them.
try:
    from rank_bm25 import BM25Okapi as _BM25Okapi
    _BM25_AVAILABLE = True
except ImportError:
    _BM25_AVAILABLE = False
    _BM25Okapi = None  # type: ignore[assignment,misc]

# Memory tier classifier (local module)
try:
    from memory_classifier import classify, write_to_tier, MemoryTier
    _CLASSIFIER_AVAILABLE = True
except ImportError:
    _CLASSIFIER_AVAILABLE = False

# ─── Config ───────────────────────────────────────────────────────────────────
DEFAULT_VAULT = "./vault"
DB_DIR = ".lancedb"
TABLE_NAME = "context"
# Elite default: Use a much lighter, stronger, and better quantized model by default.
# The old heavy default is replaced for efficiency, especially on constrained hardware.
# You can still override with OMNI_EMBEDDING_MODEL if you want something specific.
# We now default to the lighter, stronger model you installed.
# On CONSTRAINED hardware this is forced unless you explicitly override with OMNI_EMBEDDING_MODEL.
MODEL_NAME = os.getenv("OMNI_EMBEDDING_MODEL", "nomic-embed-text-v1.5")
# EMBED_DIM is determined at runtime from the loaded model — do NOT hardcode here.
# Placeholder used only for SCHEMA construction; _ensure_table() detects dimension
# mismatches and recreates the table automatically when the model changes.
EMBED_DIM = int(os.getenv("OMNI_EMBED_DIM_HINT", "0")) or None  # None = auto-detect
# Some embedding models (e.g. nomic-embed-text) require a task prefix on queries
# like "search_query: ". This prefix must ONLY go to the embedding call, never
# to BM25 or any string-matching path.  Set via env or config.yaml.
EMBED_QUERY_PREFIX = os.getenv("OMNI_EMBED_QUERY_PREFIX", "").strip()
EMBED_DOCUMENT_PREFIX = os.getenv("OMNI_EMBED_DOCUMENT_PREFIX", "").strip()
# ── Smart Markdown chunking ───────────────────────────────────────────────────
# Replaces fixed 500-char sliding window. Chunks now respect Markdown structure:
# sections split on headings, code blocks kept whole, heading breadcrumbs
# carried into every child chunk so the reranker knows which section it's in.
CHUNK_MAX_CHARS = int(os.getenv("OMNI_CHUNK_MAX_CHARS", "1500"))
CHUNK_MIN_CHARS = int(os.getenv("OMNI_CHUNK_MIN_CHARS", "80"))
API_PORT = 8765
API_HOST = "127.0.0.1"
IGNORED_DIRS = {".lancedb", ".obsidian", ".git", "__pycache__", "venv", ".venv", ".venv-linux", "node_modules", "dist-info", "site-packages", "ECE"}
RUNTIME_DIR_NAME = ".omniscience"
INDEX_MANIFEST_FILE = "index_manifest.json"
QUERY_CACHE_TTL_SEC = int(os.getenv("OMNI_QUERY_CACHE_TTL_SEC", "3600"))
QUERY_CACHE_MAX_ITEMS = int(os.getenv("OMNI_QUERY_CACHE_MAX_ITEMS", "256"))
TMP_FILE_TTL_SEC = int(os.getenv("OMNI_TMP_TTL_SEC", str(48 * 3600)))
TMP_MAX_FILES = int(os.getenv("OMNI_TMP_MAX_FILES", "400"))
LOG_MAX_BYTES = int(os.getenv("OMNI_LOG_MAX_BYTES", str(5 * 1024 * 1024)))


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name, "1" if default else "0").strip().lower()
    return raw not in {"0", "false", "no", "off", ""}


DEFAULT_SEARCH_MODE = os.getenv("OMNI_DEFAULT_SEARCH_MODE", "balanced").strip().lower() or "balanced"
GROUNDING_MIN_SIMILARITY_STRICT = float(os.getenv("OMNI_MIN_SIMILARITY_STRICT", "0.42"))
GROUNDING_MIN_SIMILARITY_BALANCED = float(os.getenv("OMNI_MIN_SIMILARITY_BALANCED", "0.28"))
GROUNDING_MIN_SIMILARITY_EXPLORATORY = float(os.getenv("OMNI_MIN_SIMILARITY_EXPLORATORY", "0.16"))
GROUNDING_MIN_QUERY_TERM_COVERAGE_STRICT = float(os.getenv("OMNI_MIN_QUERY_TERM_COVERAGE_STRICT", "0.12"))
GROUNDING_MIN_QUERY_TERM_COVERAGE_BALANCED = float(os.getenv("OMNI_MIN_QUERY_TERM_COVERAGE_BALANCED", "0.06"))
GROUNDING_MIN_QUERY_TERM_COVERAGE_EXPLORATORY = float(
    os.getenv("OMNI_MIN_QUERY_TERM_COVERAGE_EXPLORATORY", "0.00")
)
# 3, not 4: short project names (API, CRM, XYZ) are often the whole point of a query.
LEXICAL_MIN_TOKEN_LEN = int(os.getenv("OMNI_LEXICAL_MIN_TOKEN_LEN", "3"))
RERANK_ENABLED = _env_flag("OMNI_RERANK_ENABLED", True)
# Elite recommendation: Use a much stronger modern reranker when we do load one.
# bge-reranker-v2-m3 is significantly better than the old MiniLM reranker.
RERANK_MODEL_NAME = os.getenv("OMNI_RERANK_MODEL_NAME", "BAAI/bge-reranker-v2-m3").strip()
RERANK_CANDIDATES = int(os.getenv("OMNI_RERANK_CANDIDATES", "36"))
RERANK_BATCH_SIZE = int(os.getenv("OMNI_RERANK_BATCH_SIZE", "16"))
RERANK_MIN_CANDIDATES = int(os.getenv("OMNI_RERANK_MIN_CANDIDATES", "5"))
RERANK_CPU_GATE = float(os.getenv("OMNI_RERANK_CPU_GATE", "85"))

# psutil is optional — used only for CPU gating the reranker
try:
    import psutil as _psutil
    _PSUTIL_AVAILABLE = True
except ImportError:
    _psutil = None  # type: ignore[assignment]
    _PSUTIL_AVAILABLE = False


# ─── Hardware Awareness (Elite, Self-Contained) ───────────────────────────────
# Full ProcessorClass detection + profile so ECE runs efficiently and with
# maximum assimilation quality on ANY device (laptop/server/RPi/phone).
# No external core/ dep — everything in this file for portability and reliability.
# Drives: model choice, reranker skip, multi-vector late-interaction (for fine
# detail recall of little project nuances, current project state, etc.), candidate
# volumes, early exits. BM25 stays mandatory first-class everywhere.

from enum import Enum
try:
    import torch  # type: ignore
    _TORCH_AVAILABLE = True
except Exception:
    torch = None  # type: ignore
    _TORCH_AVAILABLE = False


class ProcessorClass(str, Enum):
    HIGH = "HIGH"
    BALANCED = "BALANCED"
    CONSTRAINED = "CONSTRAINED"
    ULTRA_CONSTRAINED = "ULTRA_CONSTRAINED"


class HardwareProfile:
    def __init__(self) -> None:
        self.processor_class: ProcessorClass = ProcessorClass.BALANCED
        self.is_constrained: bool = False
        self.can_use_reranker: bool = True
        self.can_use_multi_vector: bool = True
        self.recommended_quantization: str = "8bit"
        self.cpu_count: int = 4
        self.mem_gb: float = 8.0
        self.has_sustained_perf: bool = True
        self.thermal_throttled: bool = False

    def __repr__(self) -> str:
        return f"HardwareProfile({self.processor_class.value}, constrained={self.is_constrained}, multi_vec={self.can_use_multi_vector})"


def detect_hardware_profile() -> HardwareProfile:
    """Elite hardware classifier. Real numbers, no guesses. Respects env overrides."""
    p = HardwareProfile()
    cpu_count = os.cpu_count() or 2
    mem_gb = 8.0
    thermal_temp_c = None

    if _PSUTIL_AVAILABLE:
        try:
            vm = _psutil.virtual_memory()
            mem_gb = vm.total / (1024 ** 3)
            # sustained perf proxy: if available memory low under load, mark
            if vm.available / (1024 ** 3) < 2.0:
                p.has_sustained_perf = False
        except Exception:
            pass
        try:
            temps = _psutil.sensors_temperatures() if hasattr(_psutil, "sensors_temperatures") else {}
            for key in ("coretemp", "cpu-thermal", "soc-thermal"):
                if key in temps and temps[key]:
                    thermal_temp_c = max((t.current for t in temps[key] if t.current), default=None)
                    break
        except Exception:
            pass

    # Linux thermal direct fallback (RPi, many SBCs)
    if thermal_temp_c is None:
        try:
            for zone in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
                raw = zone.read_text().strip()
                if raw:
                    thermal_temp_c = int(raw) / 1000.0
                    break
        except Exception:
            pass

    if thermal_temp_c and thermal_temp_c > 85:
        p.thermal_throttled = True
        p.has_sustained_perf = False

    p.cpu_count = cpu_count
    p.mem_gb = round(mem_gb, 1)

    # Classification (tuned for real company use: indexing heavy, retrieval responsive)
    force = os.getenv("OMNI_FORCE_PROFILE", "").strip().upper()
    if force in {e.value for e in ProcessorClass}:
        p.processor_class = ProcessorClass(force)
    else:
        if cpu_count >= 10 and mem_gb >= 16 and not p.thermal_throttled:
            p.processor_class = ProcessorClass.HIGH
        elif cpu_count >= 6 and mem_gb >= 8 and not p.thermal_throttled:
            p.processor_class = ProcessorClass.BALANCED
        elif cpu_count <= 2 or mem_gb < 4.5 or p.thermal_throttled:
            p.processor_class = ProcessorClass.ULTRA_CONSTRAINED
        else:
            p.processor_class = ProcessorClass.CONSTRAINED

    p.is_constrained = p.processor_class in (ProcessorClass.CONSTRAINED, ProcessorClass.ULTRA_CONSTRAINED)

    # Capability gates (memory + sustained perf are the real limiters for transformers)
    if p.is_constrained or mem_gb < 6.0 or not p.has_sustained_perf:
        p.can_use_reranker = False
        p.can_use_multi_vector = False
    elif p.processor_class == ProcessorClass.BALANCED:
        p.can_use_reranker = mem_gb >= 7.5
        p.can_use_multi_vector = mem_gb >= 8.0 and p.has_sustained_perf
    else:  # HIGH
        p.can_use_reranker = True
        p.can_use_multi_vector = True

    if os.getenv("OMNI_DISABLE_MULTI_VECTOR", "0") == "1":
        p.can_use_multi_vector = False
    if os.getenv("OMNI_DISABLE_RERANKER", "0") == "1":
        p.can_use_reranker = False

    return p


_HWD = detect_hardware_profile()
_HARDWARE: HardwareProfile = _HWD


def _cpu_load_too_high() -> bool:
    """Skip reranker if CPU is already saturated (default: >=85%)."""
    if not _PSUTIL_AVAILABLE or RERANK_CPU_GATE <= 0:
        return False
    return _psutil.cpu_percent(interval=None) >= RERANK_CPU_GATE


ENFORCE_ANSWER_CONTRACT_DEFAULT = _env_flag("OMNI_ENFORCE_ANSWER_CONTRACT", True)

# ── BM25 hybrid search (Elite mode: BM25 is first-class, not optional) ────────
# For maximum AI brain capability, BM25 (lexical) + vector (semantic) hybrid
# is non-negotiable. BM25 provides critical exact-match and efficiency signals
# that pure semantic search still struggles with in 2026.
# We treat BM25 as a core, always-preferred signal.
BM25_ENABLED = _env_flag("OMNI_BM25_ENABLED", True)
BM25_CANDIDATES = int(os.getenv("OMNI_BM25_CANDIDATES", "40"))
# Seconds to wait before rebuilding the lexical index again while files keep changing.
BM25_REBUILD_COOLDOWN_SEC = float(os.getenv("OMNI_BM25_REBUILD_COOLDOWN_SEC", "30"))
# Reciprocal rank fusion constant for merging vector and lexical rankings.
RRF_K = int(os.getenv("OMNI_RRF_K", "60"))
# How much each part of the vault is trusted when ranking, by path prefix; the
# first match wins. Curated notes outrank agent notes, which outrank old chat
# imports and automated signal logs, so a canonical note is not buried under
# the 100k+ chat chunks that mention the same words.
SOURCE_WEIGHTS: list[tuple[str, float]] = [
    ("core/", 1.0),
    ("projects/", 1.0),
    ("knowledge/", 1.0),
    ("skills/", 0.9),
    # Claude's folder holds curated notes the standing rules point to (PLAYBOOK);
    # other agent folders are mostly working files and copies.
    ("agents/claude/", 1.0),
    ("agents/", 0.85),
    # Archive/MEMORY.md and Archive/short/ are live memory; only expired notes
    # and the retired June vault copy are history.
    ("archive/short_expired/", 0.7),
    ("archive/from-", 0.7),
    ("archive/", 1.0),
    ("migration/", 0.6),
]
SOURCE_WEIGHT_DEFAULT = 0.8
# Files re-indexed since the last full lexical build are searched from a small
# side index; past this many files the full index is rebuilt in the background.
LEXICAL_DELTA_MAX_FILES = int(os.getenv("OMNI_LEXICAL_DELTA_MAX_FILES", "300"))
LANCE_INDEX_CACHE_MB = int(os.getenv("OMNI_LANCE_INDEX_CACHE_MB", "64"))
LANCE_METADATA_CACHE_MB = int(os.getenv("OMNI_LANCE_METADATA_CACHE_MB", "64"))
# Automated signal logs (Agents/<ai>/signals/) are the least trusted source.
SIGNAL_LOG_WEIGHT = 0.4
# Weight of the "route to the named section first" ranking in the fusion.
SECTION_ROUTE_WEIGHT = float(os.getenv("OMNI_SECTION_ROUTE_WEIGHT", "1.0"))
# At most this many chunks of one file in a result list, so one long note
# cannot fill every slot.
MAX_CHUNKS_PER_FILE = int(os.getenv("OMNI_MAX_CHUNKS_PER_FILE", "2"))

# ── Query expansion ───────────────────────────────────────────────────────────
# Before searching, expand the query with semantically related terms from the
# vault's own vocabulary. This catches cases where the user's wording doesn't
# match the stored text at all — neither vector nor BM25 can help without it.
# Uses the embedding model (no LLM, no cloud call, no extra dependency).
QUERY_EXPANSION_ENABLED = _env_flag("OMNI_QUERY_EXPANSION_ENABLED", True)
QUERY_EXPANSION_TERMS = int(os.getenv("OMNI_QUERY_EXPANSION_TERMS", "5"))

# ── Reindex throttle ────────────────────────────────────────────────────────
# On machines with <8 threads, background reindex can starve interactive
# queries of CPU. This adds a sleep between files during reindex.
# 50ms × 20 files = 1s total overhead — keeps search responsive.
REINDEX_THROTTLE_MS = int(os.getenv("OMNI_REINDEX_THROTTLE_MS", "50"))

STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "how",
    "in",
    "is",
    "it",
    "of",
    "on",
    "or",
    "that",
    "the",
    "this",
    "to",
    "was",
    "what",
    "when",
    "where",
    "which",
    "who",
    "will",
    "with",
    # English words of three letters, now that tokens that short count
    "all", "any", "but", "can", "did", "does", "get", "had", "has", "have", "her", "his",
    "its", "not", "our", "out", "she", "they", "you", "your", "about", "into", "than",
    "then", "there", "these", "those", "were", "would", "should", "could",
    # Spanish, accents folded (queries are often in Spanish)
    "que", "los", "las", "del", "por", "con", "una", "uno", "unos", "unas", "para",
    "como", "mas", "pero", "sus", "les", "este", "esta", "esto", "estos", "estas",
    "ese", "esa", "eso", "son", "fue", "era", "hay", "muy", "sin", "sobre", "cual",
    "donde", "cuando", "quien", "porque", "tambien", "entre", "desde", "hasta",
    "todo", "todos", "toda", "todas", "ser", "estar", "esta", "tiene", "hace", "nos",
    "ella", "ellos", "mis", "tus", "algo", "cada", "aqui", "asi", "ahora", "dime",
}

_TOKEN_RE = re.compile(r"\w+")


def _fold_accents(text: str) -> str:
    if text.isascii():
        return text
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _lexical_tokens(text: str) -> list[str]:
    """Lowercase, accent-folded word tokens, minus stopwords and very short words."""
    return [
        tok
        for tok in _TOKEN_RE.findall(_fold_accents((text or "").lower()))
        if len(tok) >= LEXICAL_MIN_TOKEN_LEN and tok not in STOPWORDS
    ]


def _source_weight(path: str) -> float:
    p = (path or "").lower()
    if p.startswith("agents/") and "/signals/" in p:
        return SIGNAL_LOG_WEIGHT
    for prefix, weight in SOURCE_WEIGHTS:
        if p.startswith(prefix):
            return weight
    return SOURCE_WEIGHT_DEFAULT


def _diverse_top(rows: list[dict[str, Any]], k: int) -> list[dict[str, Any]]:
    """First k rows in order, skipping exact duplicate text (copies of one note
    filed under several folders) and chunks past MAX_CHUNKS_PER_FILE per file."""
    picked: list[dict[str, Any]] = []
    seen_text: set[str] = set()
    per_file: dict[str, int] = {}
    for row in rows:
        text_key = hashlib.sha1(str(row.get("text", "")).strip().encode("utf-8")).hexdigest()
        path = str(row.get("path", ""))
        if text_key in seen_text or per_file.get(path, 0) >= MAX_CHUNKS_PER_FILE:
            continue
        seen_text.add(text_key)
        per_file[path] = per_file.get(path, 0) + 1
        picked.append(row)
        if len(picked) >= k:
            break
    return picked


def _release_free_memory() -> None:
    """Hand freed heap pages back to the OS (glibc only).

    Building the lexical index allocates several hundred MB of short-lived
    strings; without this the engine keeps that memory after the build.
    """
    try:
        pa.default_memory_pool().release_unused()
    except AttributeError:
        pass
    try:
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass


def _sql_str(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


class _LexicalIndex:
    """BM25 over an in-memory inverted index stored as CSR numpy arrays.

    A query touches only the chunks that contain one of its terms, so it costs
    milliseconds even with 100k+ chunks. Metadata arrays let the namespace and
    path filters apply before ranking instead of after.
    """

    K1 = 1.5
    B = 0.75

    def __init__(self, ids: list[str], paths: list[str], namespaces: list[str], texts: list[str]):
        from array import array

        vocab: dict[str, int] = {}
        term_col = array("i")
        doc_col = array("i")
        tf_col = array("H")
        lengths = np.zeros(len(texts), dtype=np.float32)
        for d, text in enumerate(texts):
            toks = _lexical_tokens(text)
            lengths[d] = len(toks)
            for tok, count in Counter(toks).items():
                term_col.append(vocab.setdefault(tok, len(vocab)))
                doc_col.append(d)
                tf_col.append(min(count, 65535))

        terms = np.frombuffer(term_col, dtype=np.int32)
        order = np.argsort(terms, kind="stable")
        self.docs = np.frombuffer(doc_col, dtype=np.int32)[order]
        self.tfs = np.frombuffer(tf_col, dtype=np.uint16)[order].astype(np.float32)
        self.indptr = np.zeros(len(vocab) + 1, dtype=np.int64)
        np.cumsum(np.bincount(terms, minlength=len(vocab)), out=self.indptr[1:])
        self.vocab = vocab
        self.lengths = lengths
        self.avgdl = float(lengths.mean()) if len(lengths) else 1.0
        self.ids = ids
        self.paths_lower = np.array([_fold_accents(p.lower()) for p in paths], dtype=str)
        self.namespaces = np.array([slug(n or "") for n in namespaces], dtype=str)

    def allowed_mask(
        self,
        namespaces: set[str] | None,
        exclude_namespaces: set[str] | None,
        path_prefix: str | None,
    ) -> np.ndarray | None:
        mask = None
        if namespaces:
            mask = np.isin(self.namespaces, sorted(namespaces))
        if exclude_namespaces:
            keep = ~np.isin(self.namespaces, sorted(exclude_namespaces))
            mask = keep if mask is None else (mask & keep)
        if path_prefix:
            keep = np.char.startswith(self.paths_lower, path_prefix.lower())
            mask = keep if mask is None else (mask & keep)
        return mask

    def section_mask(self, tokens: list[str]) -> np.ndarray | None:
        """Chunks whose folder or file name contains a query word: the sections
        the query names."""
        mask = None
        for tok in set(tokens):
            if len(tok) < 3 or tok.isdigit():
                continue
            hit = np.char.find(self.paths_lower, tok) >= 0
            mask = hit if mask is None else (mask | hit)
        return mask

    def doc_freq(self, tok: str) -> int:
        tid = self.vocab.get(tok)
        return 0 if tid is None else int(self.indptr[tid + 1] - self.indptr[tid])

    def top_scored(
        self,
        tokens: list[str],
        k: int,
        mask: np.ndarray | None = None,
        ref: _LexicalIndex | None = None,
    ) -> list[tuple[str, float]]:
        """Top-k (chunk id, BM25 score), best first. With `ref`, term rarity and
        average length come from that (larger) index, so the scores of a small
        index of recent changes are comparable with the main index."""
        n = len(self.ids)
        if not n or not tokens:
            return []
        n_stats = n + (len(ref.ids) if ref is not None else 0)
        avgdl = ref.avgdl if ref is not None else self.avgdl
        scores = np.zeros(n, dtype=np.float32)
        for tok in set(tokens):
            tid = self.vocab.get(tok)
            if tid is None:
                continue
            lo, hi = self.indptr[tid], self.indptr[tid + 1]
            docs = self.docs[lo:hi]
            tf = self.tfs[lo:hi]
            df = (hi - lo) + (ref.doc_freq(tok) if ref is not None else 0)
            idf = math.log(1.0 + (n_stats - df + 0.5) / (df + 0.5))
            norm = tf + self.K1 * (1.0 - self.B + self.B * self.lengths[docs] / avgdl)
            scores[docs] += idf * tf * (self.K1 + 1.0) / norm
        if mask is not None:
            scores[~mask] = 0.0
        hits = np.flatnonzero(scores)
        if not hits.size:
            return []
        best = hits[np.argsort(-scores[hits], kind="stable")[:k]]
        return [(self.ids[i], float(scores[i])) for i in best]

    def top_ids(self, tokens: list[str], k: int, mask: np.ndarray | None = None) -> list[str]:
        return [chunk_id for chunk_id, _ in self.top_scored(tokens, k, mask)]


def _slug_for_config(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", value.strip().lower())
    return cleaned.strip("_") or "default"


def _namespace_set_from_env(name: str, default: str) -> set[str]:
    return {
        _slug_for_config(x)
        for x in os.getenv(name, default).split(",")
        if x.strip()
    }


TRUSTED_NAMESPACES = _namespace_set_from_env(
    "OMNI_TRUSTED_NAMESPACES",
    "company_core,company_memory,knowledge,projects,legal_ip,bots_runtime",
)
LOW_TRUST_NAMESPACES = _namespace_set_from_env(
    "OMNI_LOW_TRUST_NAMESPACES",
    "raw_chats,chat_imports,inbox,scratch,system_runtime,dashboard_md",
)

# ── Privacy namespaces ─────────────────────────────────────────────────────────
# Namespaces listed here are hard-excluded from all default searches.
# vault/Local/ is always private. Add your own via OMNI_PRIVATE_NAMESPACES:
#   OMNI_PRIVATE_NAMESPACES=local_only,diary,medical
# Cloud AIs never see these unless a query explicitly includes the namespace.
PRIVATE_NAMESPACES = _namespace_set_from_env(
    "OMNI_PRIVATE_NAMESPACES",
    "local_only",
)

# ── Store safety ───────────────────────────────────────────────────────────────
# Rate limiter: max writes per minute per source/agent. Prevents vault flooding.
# Dedup: skip storing content that is near-identical to something already indexed.
STORE_RATE_LIMIT = int(os.getenv("OMNI_STORE_RATE_LIMIT", "30"))          # writes/min
STORE_DEDUP_THRESHOLD = float(os.getenv("OMNI_STORE_DEDUP_THRESHOLD", "0.92"))  # 0.0–1.0

ROLE_RANK = {"read": 1, "write": 2, "admin": 3}

def _make_schema(dim: int) -> pa.Schema:
    """Build the LanceDB table schema for a given embedding dimension.
    multi_vec stored as JSON string (list[list[float]] per chunk) for portable
    late-interaction / ColBERT-style MaxSim without schema fragility across
    hardware profiles or model upgrades. Extra column triggers recreate+reindex
    (desired for assimilation upgrade).
    """
    return pa.schema(
        [
            pa.field("id", pa.string()),
            pa.field("path", pa.string()),
            pa.field("chunk_index", pa.int32()),
            pa.field("text", pa.string()),
            pa.field("tags", pa.string()),
            pa.field("namespace", pa.string()),
            pa.field("source", pa.string()),
            pa.field("vector", pa.list_(pa.float32(), dim)),
            pa.field("multi_vec", pa.string()),  # JSON: "[[0.1,0.2,...], ...]" or "" when unavailable
            pa.field("indexed_at", pa.string()),
        ]
    )

# Legacy alias — overwritten per-engine-instance once model dim is known.
SCHEMA = _make_schema(384)


# ─── API Models ───────────────────────────────────────────────────────────────
class SearchRequest(BaseModel):
    query: str = Field(min_length=1)
    k: int = Field(default=5, ge=1, le=50)
    namespaces: list[str] | None = None
    exclude_namespaces: list[str] | None = None
    tags: list[str] | None = None
    path_prefix: str | None = None
    mode: str = Field(default=DEFAULT_SEARCH_MODE)
    trusted_only: bool = False
    min_similarity: float | None = Field(default=None, ge=0.0, le=1.0)
    require_grounded: bool = False
    enforce_contract: bool | None = None


class CaptureRequest(BaseModel):
    text: str = Field(min_length=1)
    tag: str = "captured"
    namespace: str = "company_memory"
    source: str = "manual"
    file_name: str | None = None


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _extract_frontmatter(text: str) -> tuple[str, str]:
    """Split YAML frontmatter from body. Returns (frontmatter_block, body)."""
    if not text.startswith("---"):
        return "", text
    end = text.find("\n---", 3)
    if end == -1:
        return "", text
    fm = text[: end + 4].strip()
    body = text[end + 4 :].lstrip("\n")
    return fm, body


def _heading_level(line: str) -> int:
    """Return ATX heading level (1–6) or 0 if the line is not a heading."""
    m = re.match(r"^(#{1,6})\s", line)
    return len(m.group(1)) if m else 0


def _split_into_sections(body: str) -> list[dict[str, str]]:
    """Walk the document and group lines into heading-delimited sections.

    Each section is a dict with:
      heading  — breadcrumb string built from the parent heading chain,
                 e.g. "## Config > ### Auth Tokens"
      content  — the raw lines of the section (heading line included)

    Code fences are tracked so headings inside a fenced block are ignored.
    """
    sections: list[dict[str, str]] = []
    heading_stack: list[tuple[int, str]] = []   # [(level, text), ...]
    current_heading: str = ""
    current_lines: list[str] = []
    in_code_block: bool = False

    def _flush() -> None:
        content = "\n".join(current_lines).strip()
        if content:
            sections.append({"heading": current_heading, "content": content})

    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code_block = not in_code_block

        level = 0 if in_code_block else _heading_level(line)

        if level > 0:
            _flush()
            current_lines = []
            # Trim stack to ancestors only, then push the new heading.
            heading_stack = [(lvl, txt) for lvl, txt in heading_stack if lvl < level]
            heading_stack.append((level, line.lstrip("#").strip()))
            # Build breadcrumb: "## H2 > ### H3"
            current_heading = " > ".join(
                f"{'#' * lvl} {txt}" for lvl, txt in heading_stack
            )
            current_lines.append(line)   # keep the heading itself in the chunk
        else:
            current_lines.append(line)

    _flush()
    return sections


def _split_on_paragraphs(text: str, prefix: str) -> list[str]:
    """Split text on blank-line paragraph boundaries, greedy-merging up to
    CHUNK_MAX_CHARS, and prepend prefix to every resulting chunk.

    Code fences are kept intact — a blank line inside a fence is not a split.
    """
    paragraphs: list[str] = []
    current: list[str] = []
    in_code = False

    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
        if not in_code and line.strip() == "" and current:
            para = "\n".join(current).strip()
            if para:
                paragraphs.append(para)
            current = []
        else:
            current.append(line)

    if current:
        para = "\n".join(current).strip()
        if para:
            paragraphs.append(para)

    if not paragraphs:
        return [text] if len(text.strip()) >= CHUNK_MIN_CHARS else []

    # Greedily merge paragraphs into chunks that stay under CHUNK_MAX_CHARS.
    chunks: list[str] = []
    bucket: list[str] = []
    bucket_len = len(prefix)

    for para in paragraphs:
        addition = len(para) + 2   # +2 for the "\n\n" separator
        if bucket and (bucket_len + addition) > CHUNK_MAX_CHARS:
            chunks.append((prefix + "\n\n".join(bucket)).strip())
            bucket = []
            bucket_len = len(prefix)
        bucket.append(para)
        bucket_len += addition

    if bucket:
        chunks.append((prefix + "\n\n".join(bucket)).strip())

    return [c for c in chunks if len(c.strip()) >= CHUNK_MIN_CHARS]


def chunk_markdown(text: str) -> list[str]:
    """Smart Markdown-aware chunker. Replaces the old fixed sliding window.

    Algorithm:
    1. Strip YAML frontmatter and attach it as a preamble to the first chunk.
    2. Walk the document splitting on ATX headings (# / ## / ###).
       Code fences are treated as atomic — headings inside them are ignored.
    3. For each section that fits within CHUNK_MAX_CHARS, emit as one chunk
       with the heading breadcrumb prepended for reranker context.
    4. Oversized sections are split further on blank-line paragraph boundaries,
       still carrying the heading breadcrumb on every sub-chunk.
    5. Files with no headings fall back to paragraph-based splitting.

    Result: chunks that are semantically coherent, context-annotated, and
    never artificially cut mid-sentence or mid-code-block.
    """
    if not text or not text.strip():
        return []

    frontmatter, body = _extract_frontmatter(text)
    sections = _split_into_sections(body)

    chunks: list[str] = []

    def _attach_frontmatter(chunk: str) -> str:
        if frontmatter and not chunks:
            return (frontmatter + "\n\n" + chunk).strip()
        return chunk

    if not sections:
        # No headings — paragraph-split the whole body.
        raw = _split_on_paragraphs(body.strip(), "")
        if raw:
            raw[0] = _attach_frontmatter(raw[0])
        return raw

    for section in sections:
        heading_crumb = section["heading"]
        content = section["content"]
        prefix = f"{heading_crumb}\n\n" if heading_crumb else ""
        full = (prefix + content).strip()

        if not full or len(full) < CHUNK_MIN_CHARS:
            continue

        if len(full) <= CHUNK_MAX_CHARS:
            chunks.append(_attach_frontmatter(full))
        else:
            sub = _split_on_paragraphs(content, prefix)
            if sub:
                sub[0] = _attach_frontmatter(sub[0])
            chunks.extend(sub)

    return [c for c in chunks if len(c.strip()) >= CHUNK_MIN_CHARS]


# Keep the old name as an alias so any external callers still work.
chunk_text = chunk_markdown


def extract_tags(text: str) -> str:
    tags = re.findall(r"#([a-zA-Z0-9_-]+)", text)
    return " ".join(sorted(set(tags)))


def chunk_id(rel_path: str, idx: int) -> str:
    return hashlib.sha256(f"{rel_path}:{idx}".encode()).hexdigest()[:16]


def vault_md_files(vault: Path) -> list[Path]:
    result = []
    for root, dirs, files in os.walk(vault, followlinks=True):
        dirs[:] = [d for d in dirs if d not in IGNORED_DIRS]
        for file_name in files:
            if file_name.endswith(".md"):
                result.append(Path(root) / file_name)
    return result


def slug(s: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", s.strip().lower())
    return cleaned.strip("_") or "default"


def infer_namespace(rel_path: str) -> str:
    rel = rel_path.replace("\\", "/").lower()
    if rel == "dashboard.md":
        return "system_runtime"
    if rel.startswith("archive/chats") or rel.startswith("archive/conversations"):
        return "raw_chats"
    if rel.startswith("imports/chats") or rel.startswith("inbox/chats"):
        return "chat_imports"
    if rel.startswith("knowledge/books"):
        return "books"
    if rel.startswith("projects/bots"):
        return "bots_runtime"
    if rel.startswith("knowledge/"):
        return "knowledge"
    if rel.startswith("projects/"):
        return "projects"
    if rel.startswith("legal/"):
        return "legal_ip"
    if rel.startswith("core/"):
        return "company_core"
    if rel.startswith("archive/"):
        return "company_memory"
    # vault/Local/ — private namespace, excluded from all default searches.
    # Used for local-LLM-only content, personal notes, anything that should
    # never reach a cloud AI. See OMNI_PRIVATE_NAMESPACES config.
    if rel.startswith("local/"):
        return "local_only"

    # Per-agent private namespaces. Files under agents/{agent_id}/ are indexed
    # under agent_{agent_id} and only surface in searches that include that
    # namespace — keeping each agent's private memory isolated from the shared vault.
    if rel.startswith("agents/"):
        parts = Path(rel).parts
        agent_id = slug(parts[1]) if len(parts) > 1 else "default"
        return f"agent_{agent_id}"

    first = Path(rel).parts[0] if Path(rel).parts else "default"
    return slug(first)


def _parse_key_list(name: str) -> set[str]:
    raw = os.getenv(name, "")
    return {x.strip() for x in raw.split(",") if x.strip()}


def load_auth_config() -> dict[str, set[str]]:
    return {
        "single": {os.getenv("OMNI_API_KEY", "").strip()} - {""},
        "read": _parse_key_list("OMNI_API_KEYS_READ"),
        "write": _parse_key_list("OMNI_API_KEYS_WRITE"),
        "admin": _parse_key_list("OMNI_API_KEYS_ADMIN"),
    }


def build_token_roles(auth_cfg: dict[str, set[str]]) -> dict[str, str]:
    token_role: dict[str, str] = {}

    # Single key default: full admin-level access.
    for token in auth_cfg["single"]:
        token_role[token] = "admin"

    for role in ("read", "write", "admin"):
        for token in auth_cfg[role]:
            prev = token_role.get(token)
            if prev is None or ROLE_RANK[role] > ROLE_RANK[prev]:
                token_role[token] = role

    return token_role


# ─── Engine ───────────────────────────────────────────────────────────────────
class OmniscienceEngine:
    def __init__(self, vault_path: str):
        self.vault = Path(vault_path).resolve()
        self.db_path = str(self.vault.parent / DB_DIR)
        self.runtime_dir = self.vault.parent / RUNTIME_DIR_NAME
        self.tmp_dir = self.runtime_dir / "tmp"
        self.log_file = self.runtime_dir / "engine.log"
        self.manifest_file = self.runtime_dir / INDEX_MANIFEST_FILE
        self.indexed_at: datetime | None = None
        self._query_cache: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()
        self._manifest: dict[str, dict[str, Any]] = {}
        self._cleanup_counter = 0

        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        self._manifest = self._load_manifest()
        self._cleanup_runtime_files()

        print("\n🧠 Omniscience Engine")
        print(f"   Vault : {self.vault}")
        print(f"   DB    : {self.db_path}")
        print(f"   Detected hardware : {_HARDWARE.processor_class.name} (constrained={_HARDWARE.is_constrained}, multi_vec={_HARDWARE.can_use_multi_vector})")
        print(f"   Model : {MODEL_NAME}")

        print("   Loading embedding model (first run downloads model weights)...")

        # Hardware-aware model selection (elite change)
        # We default to a strong but much lighter quantized model (nomic-embed-text-v1.5)
        # instead of the old heavy transformer. On CONSTRAINED hardware this is mandatory
        # for reasonable memory usage. On stronger hardware you can still override via env.
        effective_model = MODEL_NAME
        if _HARDWARE.is_constrained and "OMNI_EMBEDDING_MODEL" not in os.environ:
            effective_model = "nomic-embed-text-v1.5"

        print(f"   Using embedding model: {effective_model} (quantization optimized for {_HARDWARE.processor_class.name}, multi_vec={'on' if _HARDWARE.can_use_multi_vector else 'off'})")
        self.model = SentenceTransformer(effective_model, trust_remote_code=True)
        # Cap max_seq_length to 512 to prevent RoPE cache overflow on CPU.
        # GTE supports 8192 tokens but its new_impl RoPE cache is built lazily
        # and can overflow when batch sizes vary. 512 is safe and matches most
        # encoders' default. Override via OMNI_EMBED_MAX_SEQ_LEN if needed.
        _max_seq = int(os.getenv("OMNI_EMBED_MAX_SEQ_LEN", "512"))
        self.model.max_seq_length = _max_seq
        # Detect actual output dimension — use the model's own method, not encode(),
        # to avoid any CPU-inference bugs during the cold-start probe.
        _reported_dim = self.model.get_embedding_dimension()
        self.embed_dim: int = int(_reported_dim) if _reported_dim else 384
        self._schema = _make_schema(self.embed_dim)
        # Elite model strategy (hardware-aware):
        # On CONSTRAINED hardware we use the lighter nomic-embed-text-v1.5 you installed.
        # On stronger hardware the default (or your override) is used.
        # The heavy old models are avoided on your machine to stop the constant 2.6-3GB+ load.
        print(f"   ✅ Model ready. (dim={self.embed_dim}, max_seq={_max_seq}, effective_model={effective_model})\n")

        self.reranker: CrossEncoder | None = None

        # Hardware-aware reranker loading (elite change)
        # We only load the heavy reranker on HIGH/BALANCED hardware.
        # On CONSTRAINED or ULTRA_CONSTRAINED hardware (RPi, NAS, low-power devices),
        # we skip it entirely by default to avoid the massive memory and CPU cost.
        # The hybrid (BM25 + lighter embedding model) carries the load instead.
        should_load_reranker = (
            RERANK_ENABLED 
            and RERANK_MODEL_NAME 
            and _HARDWARE.can_use_reranker
        )

        if should_load_reranker:
            try:
                print(f"   Loading reranker model ({RERANK_MODEL_NAME})...")
                self.reranker = CrossEncoder(RERANK_MODEL_NAME)
                print("   ✅ Reranker ready.\n")
            except Exception as exc:
                print(f"   ⚠️  Reranker disabled ({exc})\n")
        else:
            reason = "disabled by config"
            if not _HARDWARE.can_use_reranker:
                reason = f"disabled for {_HARDWARE.processor_class.name} hardware (efficiency)"
            print(f"   Reranker disabled ({reason}).\n")

        # BM25 index — built lazily after first index_all() or vault change.
        # _bm25_dirty flags that the corpus has changed and needs a rebuild
        # before the next search. This avoids rebuilding on every file event.
        self._bm25: _LexicalIndex | None = None
        self._bm25_ids: list[str] = []
        self._bm25_dirty: bool = True
        self._bm25_lock = threading.Lock()
        self._bm25_building = False
        # Changes since the last full lexical build: path -> (seq, [(id, text, namespace)]).
        # A file that changed is hidden in the main index and searched here instead,
        # so a new note is findable at once without rebuilding 100k+ chunks.
        self._lexical_seq = 0
        self._lexical_gen = 0
        self._lexical_changes: dict[str, tuple[int, list[tuple[str, str, str]]]] = {}
        self._lexical_delta: tuple[int, _LexicalIndex | None, set[str]] = (-1, None, set())

        # Store safety: per-source rate limit windows and dedup state.
        self._store_rate_window: dict[str, list[float]] = {}

        # Query expansion: vocabulary embedding index — built alongside BM25.
        self._vocab_tokens: list[str] = []
        self._vocab_embeddings: Any = None  # numpy array (n_tokens, embed_dim)

        # LanceDB's default caches grew the engine by over 1 GB after a few
        # searches (measured 2026-11-09); the vault table is small enough that
        # 64 MB each keeps search time the same.
        self.db = lancedb.connect(
            self.db_path,
            session=lancedb.Session(
                index_cache_size_bytes=LANCE_INDEX_CACHE_MB << 20,
                metadata_cache_size_bytes=LANCE_METADATA_CACHE_MB << 20,
            ),
        )
        self.table = self._ensure_table()

    def _load_manifest(self) -> dict[str, dict[str, Any]]:
        if not self.manifest_file.exists():
            return {}
        try:
            data = json.loads(self.manifest_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {}

    def _save_manifest(self) -> None:
        tmp = self.manifest_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._manifest, indent=2), encoding="utf-8")
        tmp.replace(self.manifest_file)

    def _prune_manifest(self) -> None:
        keep: dict[str, dict[str, Any]] = {}
        for rel, meta in self._manifest.items():
            if (self.vault / rel).exists():
                keep[rel] = meta
        self._manifest = keep

    def _content_hash(self, content: str) -> str:
        return hashlib.sha256(content.encode("utf-8", errors="ignore")).hexdigest()

    def _normalize_filters(
        self,
        namespaces: list[str] | None,
        tags: list[str] | None,
        path_prefix: str | None,
    ) -> tuple[tuple[str, ...], tuple[str, ...], str]:
        ns = tuple(sorted(slug(x) for x in namespaces)) if namespaces else ()
        tg = tuple(sorted(slug(x) for x in tags)) if tags else ()
        pp = (path_prefix or "").strip().lower()
        return ns, tg, pp

    def _query_cache_key(
        self,
        query: str,
        top_k: int,
        namespaces: list[str] | None,
        exclude_namespaces: list[str] | None,
        tags: list[str] | None,
        path_prefix: str | None,
        mode: str,
        trusted_only: bool,
        min_similarity: float | None,
        require_grounded: bool,
        enforce_contract: bool,
    ) -> str:
        ns, tg, pp = self._normalize_filters(namespaces, tags, path_prefix)
        ex, _, _ = self._normalize_filters(exclude_namespaces, None, None)
        payload = json.dumps(
            {
                "q": query.strip(),
                "k": top_k,
                "ns": ns,
                "ex": ex,
                "tags": tg,
                "pp": pp,
                "mode": mode,
                "trusted_only": trusted_only,
                "min_similarity": min_similarity,
                "require_grounded": require_grounded,
                "enforce_contract": enforce_contract,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def _query_cache_get(self, key: str) -> dict[str, Any] | None:
        # Local reference: the lexical index rebuild swaps in a fresh dict.
        cache = self._query_cache
        now = time.time()
        hit = cache.get(key)
        if hit is None:
            return None
        ts, payload = hit
        if (now - ts) > QUERY_CACHE_TTL_SEC:
            cache.pop(key, None)
            return None
        cache.move_to_end(key)
        return payload

    def _query_cache_set(self, key: str, payload: dict[str, Any]) -> None:
        cache = self._query_cache
        cache[key] = (time.time(), payload)
        cache.move_to_end(key)
        while len(cache) > QUERY_CACHE_MAX_ITEMS:
            cache.popitem(last=False)

    def _invalidate_query_cache(self) -> None:
        self._query_cache.clear()

    def _record_lexical_change(self, rel: str, rows: list[dict[str, Any]]) -> None:
        with self._bm25_lock:
            self._lexical_seq += 1
            self._lexical_gen += 1
            self._lexical_changes[rel] = (
                self._lexical_seq,
                [(str(r["id"]), str(r["text"]), str(r["namespace"])) for r in rows],
            )

    def _lexical_delta_index(self) -> tuple[_LexicalIndex | None, set[str]]:
        """Side index over the files changed since the last full build, and the
        (folded, lowercase) paths to hide in the main index."""
        with self._bm25_lock:
            gen = self._lexical_gen
            changes = dict(self._lexical_changes)
        cached_gen, cached_index, cached_paths = self._lexical_delta
        if cached_gen == gen:
            return cached_index, cached_paths
        ids: list[str] = []
        paths: list[str] = []
        namespaces: list[str] = []
        texts: list[str] = []
        for path, (_, rows) in changes.items():
            for chunk_id_, text, namespace in rows:
                ids.append(chunk_id_)
                paths.append(path)
                namespaces.append(namespace)
                texts.append(text)
        index = _LexicalIndex(ids, paths, namespaces, texts) if ids else None
        hidden = {_fold_accents(p.lower()) for p in changes}
        self._lexical_delta = (gen, index, hidden)
        return index, hidden

    # ── BM25 hybrid index ──────────────────────────────────────────────────────

    def _rebuild_bm25_index(self) -> None:
        """Build the lexical (BM25) index from all chunks currently in LanceDB.

        Reads only the columns it needs. The new index replaces the old one in a
        single assignment, so searches running meanwhile keep the previous one.
        The index lives in memory only — nothing written to disk.
        """
        if not BM25_ENABLED:
            return
        try:
            with self._bm25_lock:
                seq_at_start = self._lexical_seq
            n = self.table.count_rows()
            if not n:
                return
            data = self.table.search().select(["id", "path", "namespace", "text"]).limit(n).to_arrow()
            index = _LexicalIndex(
                ids=data.column("id").to_pylist(),
                paths=[str(p or "") for p in data.column("path").to_pylist()],
                namespaces=[str(x or "") for x in data.column("namespace").to_pylist()],
                texts=[str(t or "") for t in data.column("text").to_pylist()],
            )
            with self._bm25_lock:
                self._bm25 = index
                self._bm25_ids = index.ids
                # Changes made after the scan started may be missing from it: keep those.
                self._lexical_changes = {
                    p: v for p, v in self._lexical_changes.items() if v[0] > seq_at_start
                }
                self._lexical_gen += 1
            # Answers cached before this build were ranked without these chunks.
            self._query_cache = OrderedDict()
            del data
            _release_free_memory()
        except Exception as exc:
            print(f"   ⚠️  BM25 index build failed ({exc})")

    def _bm25_rebuild_worker(self) -> None:
        try:
            while True:
                self._bm25_dirty = False
                self._rebuild_bm25_index()
                self._rebuild_vocab_index()
                if not self._bm25_dirty:
                    break
                time.sleep(BM25_REBUILD_COOLDOWN_SEC)
        finally:
            with self._bm25_lock:
                self._bm25_building = False

    def _ensure_bm25_fresh(self) -> None:
        """Rebuild BM25 + vocab indexes in the background if the corpus changed.

        Searches never wait for a rebuild: they use the previous index until the
        new one is ready, and skip the lexical pass only before the first build.
        """
        if len(self._lexical_changes) > LEXICAL_DELTA_MAX_FILES:
            self._bm25_dirty = True
        if not self._bm25_dirty:
            return
        with self._bm25_lock:
            if self._bm25_building:
                return
            self._bm25_building = True
        threading.Thread(target=self._bm25_rebuild_worker, daemon=True).start()

    def _bm25_candidate_ids(
        self,
        query: str,
        k: int,
        namespaces: set[str] | None = None,
        exclude_namespaces: set[str] | None = None,
        path_prefix: str | None = None,
    ) -> list[str]:
        """Return chunk IDs of the top-k BM25 matches for query, best first.

        Only chunks that contain at least one query term and pass the namespace
        and path filters are returned.
        """
        return self._lexical_ranked(
            _lexical_tokens(query), k, namespaces, exclude_namespaces, path_prefix, section=False
        )

    def _section_candidate_ids(
        self,
        query: str,
        k: int,
        namespaces: set[str] | None = None,
        exclude_namespaces: set[str] | None = None,
        path_prefix: str | None = None,
    ) -> list[str]:
        """Route first, then search: BM25 restricted to the notes whose folder or
        file name the query names (e.g. "orchard" -> Projects/orchard/)."""
        return self._lexical_ranked(
            _lexical_tokens(query), k, namespaces, exclude_namespaces, path_prefix, section=True
        )

    def _lexical_ranked(
        self,
        tokens: list[str],
        k: int,
        namespaces: set[str] | None,
        exclude_namespaces: set[str] | None,
        path_prefix: str | None,
        section: bool,
    ) -> list[str]:
        """BM25 over the main index (minus files changed since it was built) and
        the side index of those changes, merged by score."""
        main = self._bm25
        if main is None or not tokens:
            return []
        delta, hidden = self._lexical_delta_index()
        scored: list[tuple[str, float]] = []
        for index, is_main in ((main, True), (delta, False)):
            if index is None:
                continue
            mask = index.allowed_mask(namespaces, exclude_namespaces, path_prefix)
            if section:
                named = index.section_mask(tokens)
                if named is None:
                    continue
                mask = named if mask is None else (mask & named)
            if is_main and hidden:
                visible = ~np.isin(index.paths_lower, sorted(hidden))
                mask = visible if mask is None else (mask & visible)
            scored.extend(index.top_scored(tokens, k, mask, ref=None if is_main else main))
        scored.sort(key=lambda item: item[1], reverse=True)
        return [chunk_id_ for chunk_id_, _ in scored[:k]]

    def _prefilter_sql(
        self,
        namespaces: set[str] | None,
        exclude_namespaces: set[str] | None,
        path_prefix: str | None,
    ) -> str | None:
        """SQL filter applied before the vector search, so a narrow filter
        cannot come back empty just because its matches ranked below the top-k."""
        clauses = []
        if namespaces:
            clauses.append(f"namespace IN ({', '.join(_sql_str(x) for x in sorted(namespaces))})")
        if exclude_namespaces:
            listed = ", ".join(_sql_str(x) for x in sorted(exclude_namespaces))
            clauses.append(f"(namespace IS NULL OR namespace NOT IN ({listed}))")
        if path_prefix:
            clauses.append(f"lower(path) LIKE {_sql_str(path_prefix.lower() + '%')}")
        return " AND ".join(clauses) or None

    def _fetch_by_ids(self, ids: list[str]) -> list[dict[str, Any]]:
        """Fetch rows from LanceDB by chunk ID.

        Used to hydrate BM25-only candidates that the vector search didn't
        retrieve. These rows carry no _distance value — they're tagged as
        bm25-sourced so downstream filters treat them correctly.
        """
        if not ids:
            return []
        try:
            cols = ["id", "path", "chunk_index", "text", "tags", "namespace", "source", "indexed_at"]
            rows = (
                self.table.search()
                .where(f"id IN ({', '.join(_sql_str(i) for i in ids)})")
                .select(cols)
                .limit(len(ids))
                .to_list()
            )
            for row in rows:
                row["_distance"] = None       # no vector distance — BM25-sourced
                row["_retrieval_source"] = "bm25"
            return rows
        except Exception:
            return []

    # ── Query expansion ──────────────────────────────────────────────────────

    def _rebuild_vocab_index(self) -> None:
        """Build a vocabulary embedding index from all unique tokens in the vault.

        Each token that appears in the indexed corpus gets embedded once. The
        result is a small matrix: (n_tokens, embed_dim). On query, we embed
        the query, find the nearest tokens in this matrix, and append them to
        the query string. This catches vocabulary mismatches that neither
        vector search nor BM25 can solve alone.

        Built lazily alongside the BM25 index — same trigger, same lifecycle.
        """
        if not QUERY_EXPANSION_ENABLED:
            return
        try:
            df = self.table.to_pandas()["text"]
            # Collect unique tokens from the corpus
            all_tokens: set[str] = set()
            for text in df:
                all_tokens |= self._tokenize_for_overlap(str(text))
            # Filter to meaningful tokens (length > 3, not stopwords)
            vocab = sorted(t for t in all_tokens if len(t) > 3 and t not in STOPWORDS)
            if not vocab:
                self._vocab_tokens = []
                self._vocab_embeddings = None
                return
            # Cap at 5000 to keep embedding time reasonable
            if len(vocab) > 5000:
                vocab = vocab[:5000]
            self._vocab_tokens = vocab
            self._vocab_embeddings = self.embed(vocab)
        except Exception as exc:
            print(f"   ⚠️  Vocab index build failed ({exc})")
            self._vocab_tokens = []
            self._vocab_embeddings = None

    def _expand_query(self, query: str) -> str:
        """Expand a query with semantically related terms from the vault vocabulary.

        Embeds the query, finds the N nearest tokens in the vocabulary index,
        and appends them to the original query. The expanded query is used for
        both vector search and BM25 — broadening recall from both paths.

        Returns the expanded query string. If expansion is disabled or the
        vocabulary is empty, returns the original query unchanged.
        """
        if (
            not QUERY_EXPANSION_ENABLED
            or not self._vocab_tokens
            or self._vocab_embeddings is None
        ):
            return query

        try:
            import numpy as np

            q_vec = np.array(self.embed([query])[0])
            v_mat = np.array(self._vocab_embeddings)
            # Cosine similarity: dot product of normalized vectors
            q_norm = q_vec / (np.linalg.norm(q_vec) + 1e-9)
            v_norms = v_mat / (np.linalg.norm(v_mat, axis=1, keepdims=True) + 1e-9)
            sims = v_norms @ q_norm

            query_tokens = self._tokenize_for_overlap(query)
            top_indices = np.argsort(sims)[::-1]
            expansion_terms: list[str] = []
            for idx in top_indices:
                if len(expansion_terms) >= QUERY_EXPANSION_TERMS:
                    break
                token = self._vocab_tokens[idx]
                # Don't add tokens already in the query
                if token not in query_tokens:
                    expansion_terms.append(token)

            if expansion_terms:
                return query + " " + " ".join(expansion_terms)
        except Exception:
            pass
        return query

    def _trim_log_file(self) -> None:
        if not self.log_file.exists():
            return
        try:
            size = self.log_file.stat().st_size
            if size <= LOG_MAX_BYTES:
                return
            with self.log_file.open("rb") as fh:
                fh.seek(0, os.SEEK_END)
                end = fh.tell()
                start = max(0, end - LOG_MAX_BYTES)
                fh.seek(start, os.SEEK_SET)
                tail = fh.read()
            with self.log_file.open("wb") as fh:
                fh.write(tail)
        except Exception:
            pass

    def _cleanup_runtime_files(self) -> None:
        now = time.time()
        files: list[Path] = []
        for p in self.tmp_dir.rglob("*"):
            if p.is_file():
                files.append(p)

        # Age-based cleanup.
        for p in files:
            try:
                if (now - p.stat().st_mtime) > TMP_FILE_TTL_SEC:
                    p.unlink(missing_ok=True)
            except Exception:
                pass

        # Count-based cleanup.
        files = [p for p in self.tmp_dir.rglob("*") if p.is_file()]
        if len(files) > TMP_MAX_FILES:
            files.sort(key=lambda x: x.stat().st_mtime, reverse=True)
            for stale in files[TMP_MAX_FILES:]:
                try:
                    stale.unlink(missing_ok=True)
                except Exception:
                    pass

        self._trim_log_file()

    def _ensure_table(self):
        _tbl_result = self.db.list_tables()
        # LanceDB >=0.12 returns ListTablesResponse(tables=[...]) instead of a plain list
        names = set(_tbl_result.tables if hasattr(_tbl_result, "tables") else _tbl_result)
        if TABLE_NAME not in names:
            return self.db.create_table(TABLE_NAME, schema=self._schema)

        table = self.db.open_table(TABLE_NAME)
        existing_fields = [field.name for field in table.schema]
        expected_fields = [field.name for field in self._schema]

        # Also check vector dimension — switching models changes the dim.
        stored_vec_field = table.schema.field("vector") if "vector" in table.schema.names else None
        stored_dim = stored_vec_field.type.list_size if stored_vec_field is not None else None

        schema_ok = (existing_fields == expected_fields) and (stored_dim == self.embed_dim)
        if schema_ok:
            return table

        reason = "schema fields changed" if existing_fields != expected_fields else f"vector dim changed ({stored_dim} → {self.embed_dim})"
        print(f"⚠️  Table schema outdated ({reason}). Recreating and reindexing from markdown source...")
        self.db.drop_table(TABLE_NAME)
        return self.db.create_table(TABLE_NAME, schema=self._schema)

    def embed(self, texts: list[str], prefix: str = "") -> list[list[float]]:
        if prefix:
            texts = [f"{prefix}{t}" for t in texts]
        # batch_size=1 was a workaround for GTE's RoPE position-cache bug on CPU.
        # GTE is no longer the active model — use the default batch size for speed.
        # Note: If you switch back to GTE (Alibaba-NLP/gte-multilingual-base) and
        # hit IndexError during indexing, add batch_size=1 back here.
        return self.model.encode(
            texts, show_progress_bar=False, normalize_embeddings=True
        ).tolist()

    def embed_multi(self, texts: list[str], prefix: str = "") -> list[list[list[float]]]:
        """True per-token embeddings for late-interaction (MaxSim / ColBERT-style).
        Delivers the fine-grained detail recall single-vector RAG collapses.
        Used only on HIGH/BALANCED hardware with sustained memory headroom.
        Stored per chunk at ingest time; scored at query time on candidate set.
        This is what enables the AI to actually see the little details and current
        state (exact project lists, active time windows, precise edits) instead of
        high-level topic matches.
        """
        if not texts:
            return []
        if prefix:
            texts = [f"{prefix}{t}" for t in texts]
        if not (_TORCH_AVAILABLE and hasattr(self.model, "tokenizer")):
            # Graceful degradation: single dense wrapped as degenerate multi (1 "token")
            vecs = self.embed(texts, prefix="")
            return [[v] for v in vecs]
        multi: list[list[list[float]]] = []
        try:
            tok = self.model.tokenizer
            max_len = min(int(getattr(self.model, "max_seq_length", 512) or 512), 512)
            for t in texts:
                enc = tok(t, return_tensors="pt", truncation=True, padding=True, max_length=max_len)
                with torch.no_grad():
                    mod = self.model._first_module().auto_model
                    out = mod(**{k: v for k, v in enc.items()})
                    hidden = out.last_hidden_state  # [1, seq, dim]
                    mask = enc.get("attention_mask")
                    seq_len = int(mask[0].sum().item()) if mask is not None else hidden.shape[1]
                    tok_vecs = hidden[0, :seq_len].cpu().numpy().tolist()
                multi.append(tok_vecs)
        except Exception:
            vecs = self.embed(texts, prefix="")
            multi = [[v] for v in vecs]
        return multi

    def index_file(
        self,
        file_path: Path,
        quiet: bool = False,
        force: bool = False,
        persist_manifest: bool = True,
        invalidate_cache: bool = True,
    ) -> int:
        rel = str(file_path.relative_to(self.vault))
        content = file_path.read_text(encoding="utf-8", errors="ignore")
        content_hash = self._content_hash(content)

        existing = self._manifest.get(rel)
        if (not force) and existing and existing.get("content_hash") == content_hash:
            if not quiet:
                print(f"  ⏭️  {rel} unchanged (cache hit)")
            return int(existing.get("chunks", 0) or 0)

        chunks = chunk_markdown(content)
        if not chunks:
            safe_rel = rel.replace("'", "''")
            try:
                self.table.delete(f"path = '{safe_rel}'")
            except Exception:
                pass
            self._record_lexical_change(rel, [])
            self._manifest.pop(rel, None)
            if persist_manifest:
                self._save_manifest()
            if invalidate_cache:
                self._invalidate_query_cache()
            return 0

        vectors = self.embed(chunks, prefix=EMBED_DOCUMENT_PREFIX)
        # Multi-vector (token-level) only when hardware + sustained memory allow.
        # This is heavier at indexing (accepted tradeoff) but gives the late-interaction
        # MaxSim that actually assimilates the fine details single-vec loses.
        multi_vectors: list[list[list[float]]] = []
        if _HARDWARE.can_use_multi_vector:
            multi_vectors = self.embed_multi(chunks, prefix=EMBED_DOCUMENT_PREFIX)
        else:
            multi_vectors = [[] for _ in chunks]

        tags = extract_tags(content)
        now = datetime.now(timezone.utc).isoformat()
        namespace = infer_namespace(rel)

        source = "user_note"
        if rel.lower().startswith("archive/"):
            source = "captured"

        safe_rel = rel.replace("'", "''")
        try:
            self.table.delete(f"path = '{safe_rel}'")
        except Exception:
            pass

        rows = []
        for i, (chunk, vec, mvec) in enumerate(zip(chunks, vectors, multi_vectors)):
            mvec_json = json.dumps(mvec, separators=(",", ":")) if mvec else ""
            rows.append({
                "id": chunk_id(rel, i),
                "path": rel,
                "chunk_index": i,
                "text": chunk,
                "tags": tags,
                "namespace": namespace,
                "source": source,
                "vector": vec,
                "multi_vec": mvec_json,
                "indexed_at": now,
            })

        self.table.add(rows)
        self._record_lexical_change(rel, rows)
        self._manifest[rel] = {
            "content_hash": content_hash,
            "chunks": len(chunks),
            "namespace": namespace,
            "indexed_at": now,
        }
        if persist_manifest:
            self._save_manifest()
        if invalidate_cache:
            self._invalidate_query_cache()
        if not quiet:
            print(f"  📄 {rel} → {len(chunks)} chunks [{namespace}]")
        return len(chunks)

    def index_all(self, force: bool = False):
        files = vault_md_files(self.vault)
        total = 0
        print(f"🔍 Indexing {len(files)} files...\n")
        self._prune_manifest()
        self.prune_missing()
        throttle_sec = REINDEX_THROTTLE_MS / 1000.0
        for file_path in files:
            total += self.index_file(
                file_path,
                force=force,
                persist_manifest=False,
                invalidate_cache=False,
            )
            # Yield CPU to interactive queries between files.
            if throttle_sec > 0:
                time.sleep(throttle_sec)

        self.indexed_at = datetime.now(timezone.utc)
        self._save_manifest()
        self._invalidate_query_cache()
        self._cleanup_runtime_files()
        print(f"\n✅ Done. {len(files)} files → {total} chunks in LanceDB.\n")
        self._update_dashboard(len(files), total)
        # Build BM25 + vocab indexes now while the full corpus is warm in memory.
        # _invalidate_query_cache already set _bm25_dirty, but we build eagerly
        # here so the first search after startup doesn't pay the build cost.
        self._rebuild_bm25_index()
        self._rebuild_vocab_index()
        self._bm25_dirty = False

    def remove_file(self, rel: str) -> None:
        """Drop a deleted or moved-away vault file from the table and indexes."""
        safe_rel = rel.replace("'", "''")
        try:
            self.table.delete(f"path = '{safe_rel}'")
        except Exception:
            pass
        self._record_lexical_change(rel, [])
        self._manifest.pop(rel, None)
        self._save_manifest()
        self._invalidate_query_cache()

    def prune_missing(self) -> int:
        """Remove rows whose file no longer exists in the vault. Returns the
        number of files pruned."""
        try:
            n = self.table.count_rows()
            data = self.table.search().select(["path"]).limit(max(n, 1)).to_arrow()
            paths = {str(p) for p in data.column("path").to_pylist() if p}
        except Exception as exc:
            print(f"   ⚠️  Prune scan failed ({exc})")
            return 0
        missing = sorted(p for p in paths if not (self.vault / p).exists())
        for rel in missing:
            self.remove_file(rel)
        if missing:
            print(f"   🧹 Pruned {len(missing)} deleted files from the index")
        return len(missing)

    def optimize_storage(self) -> dict[str, Any]:
        """Compact the table's fragments and drop versions older than a day.

        Every re-indexed file adds a fragment and a table version. Left alone
        this reached 34k fragments, 65k versions and 29 GB on disk (2026-11-09),
        which made every scan slow. The vault files are the source of truth; old
        table versions are not needed.
        """
        start = time.time()
        try:
            self.table.optimize(cleanup_older_than=timedelta(days=1))
        except Exception as exc:  # a concurrent write can conflict; next run retries
            print(f"   ⚠️  Table optimize failed ({exc})")
            return {"status": "error", "error": str(exc)[:200]}
        return {"status": "ok", "seconds": round(time.time() - start, 1)}

    def _row_matches_filters(
        self,
        row: dict[str, Any],
        namespaces: set[str] | None,
        exclude_namespaces: set[str] | None,
        tags: set[str] | None,
        path_prefix: str | None,
    ) -> bool:
        row_ns = slug(str(row.get("namespace", "")))
        if namespaces and row_ns not in namespaces:
            return False
        if exclude_namespaces and row_ns in exclude_namespaces:
            return False

        if tags:
            row_tags = {t.lower() for t in str(row.get("tags", "")).split() if t.strip()}
            if not (row_tags & tags):
                return False

        if path_prefix:
            rp = str(row.get("path", "")).lower()
            if not rp.startswith(path_prefix.lower()):
                return False

        return True

    def _resolve_mode(self, mode: str) -> str:
        candidate = slug(mode or DEFAULT_SEARCH_MODE)
        if candidate not in {"strict", "balanced", "exploratory"}:
            return "balanced"
        return candidate

    def _resolve_min_similarity(self, mode: str, min_similarity: float | None) -> float:
        if min_similarity is not None:
            return max(0.0, min(1.0, float(min_similarity)))
        if mode == "strict":
            return GROUNDING_MIN_SIMILARITY_STRICT
        if mode == "exploratory":
            return GROUNDING_MIN_SIMILARITY_EXPLORATORY
        return GROUNDING_MIN_SIMILARITY_BALANCED

    def _distance_to_similarity(self, distance: Any) -> float:
        if distance is None:
            return 0.0
        try:
            d = abs(float(distance))
            return 1.0 / (1.0 + d)
        except Exception:
            return 0.0

    def _tokenize_for_overlap(self, text: str) -> set[str]:
        return set(_lexical_tokens(text))

    def _resolve_min_query_term_coverage(self, mode: str) -> float:
        if mode == "strict":
            return GROUNDING_MIN_QUERY_TERM_COVERAGE_STRICT
        if mode == "exploratory":
            return GROUNDING_MIN_QUERY_TERM_COVERAGE_EXPLORATORY
        return GROUNDING_MIN_QUERY_TERM_COVERAGE_BALANCED

    def _normalize_rerank_score(self, score: float | None) -> float:
        if score is None:
            return 0.0
        x = max(-20.0, min(20.0, float(score)))
        return 1.0 / (1.0 + math.exp(-x))

    def _compute_maxsim(self, query_tokens: list[list[float]], doc_tokens: list[list[float]]) -> float:
        """MaxSim (late interaction) score for multi-vector / ColBERT-style retrieval.
        For each query token vector, take the max cosine similarity to any doc token vector,
        then average. This is the mechanism that actually assimilates the little details
        and current state that single-vector + reranker alone miss (specific time windows,
        exact project status, precise code/plan fragments).
        """
        if not query_tokens or not doc_tokens:
            return 0.0
        total = 0.0
        qcount = 0
        for qv in query_tokens:
            if not qv:
                continue
            qn = sum(a * a for a in qv) ** 0.5 or 1.0
            best = -1.0
            for dv in doc_tokens:
                if not dv:
                    continue
                dn = sum(a * a for a in dv) ** 0.5 or 1.0
                dot = sum(a * b for a, b in zip(qv, dv))
                best = max(best, dot / (qn * dn))
            if best > -0.5:
                total += best
                qcount += 1
        if qcount == 0:
            return 0.0
        return total / qcount

    def _apply_reranker(self, query: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not rows or self.reranker is None:
            return rows

        # Hardware-aware + load-aware reranker skip (elite change)
        if not _HARDWARE.can_use_reranker:
            return rows

        # On CONSTRAINED hardware we are very conservative with the reranker
        # even if CPU load is acceptable — it is expensive and the hybrid
        # (BM25 + light vector) is trusted more for the AI brain use case.
        if _HARDWARE.is_constrained:
            return rows

        # Skip reranker when there are too few candidates — it can't
        # meaningfully discriminate and just adds latency (~93ms per call).
        if len(rows) < RERANK_MIN_CANDIDATES:
            return rows

        # Skip reranker if CPU is already saturated (avoids starving
        # the event loop and other interactive queries).
        if _cpu_load_too_high():
            return rows

        candidate_n = max(1, min(len(rows), RERANK_CANDIDATES))
        head = rows[:candidate_n]
        tail = rows[candidate_n:]
        pairs = [[query, str(r.get("text", ""))] for r in head]

        try:
            scores = self.reranker.predict(
                pairs,
                batch_size=RERANK_BATCH_SIZE,
                show_progress_bar=False,
            )
        except Exception:
            return rows

        scored: list[dict[str, Any]] = []
        for row, score in zip(head, scores):
            item = dict(row)
            rerank_score = float(score)
            item["rerank_score"] = round(rerank_score, 4)
            item["rerank_score_norm"] = round(self._normalize_rerank_score(rerank_score), 4)
            scored.append(item)

        scored.sort(
            key=lambda r: (float(r.get("rerank_score_norm", 0.0)), float(r.get("similarity", 0.0))),
            reverse=True,
        )
        return scored + tail

    def _score_confidence(self, rows: list[dict[str, Any]]) -> float:
        if not rows:
            return 0.0
        sims = [float(r.get("similarity", 0.0)) for r in rows]
        sims.sort(reverse=True)
        top = sims[0]
        avg = sum(sims) / len(sims)
        spread = top - sims[-1] if len(sims) > 1 else top

        if any("rerank_score_norm" in r for r in rows):
            reranks = [float(r.get("rerank_score_norm", 0.0)) for r in rows]
            reranks.sort(reverse=True)
            rr_top = reranks[0]
            rr_avg = sum(reranks) / len(reranks)
            confidence = (0.40 * top) + (0.20 * avg) + (0.30 * rr_top) + (0.10 * rr_avg)
        else:
            confidence = (0.55 * top) + (0.35 * avg) + (0.10 * min(1.0, spread + 0.2))

        # When multi-vec MaxSim was active, blend it in — it is the signal for
        # fine detail assimilation the user explicitly needs.
        if any("multivec_score" in r for r in rows):
            mvs = [float(r.get("multivec_score", 0.0)) for r in rows]
            mvs.sort(reverse=True)
            mv_top = mvs[0]
            mv_avg = sum(mvs) / len(mvs)
            confidence = 0.65 * confidence + 0.35 * (0.6 * mv_top + 0.4 * mv_avg)

        return round(max(0.0, min(1.0, confidence)), 4)

    def search_with_grounding(
        self,
        query: str,
        top_k: int = 5,
        namespaces: list[str] | None = None,
        exclude_namespaces: list[str] | None = None,
        tags: list[str] | None = None,
        path_prefix: str | None = None,
        mode: str = DEFAULT_SEARCH_MODE,
        trusted_only: bool = False,
        min_similarity: float | None = None,
        require_grounded: bool = False,
        enforce_contract: bool | None = None,
    ) -> dict[str, Any]:
        resolved_mode = self._resolve_mode(mode)
        sim_floor = self._resolve_min_similarity(resolved_mode, min_similarity)
        term_coverage_floor = self._resolve_min_query_term_coverage(resolved_mode)
        query_terms = self._tokenize_for_overlap(query)
        contract_enforced = ENFORCE_ANSWER_CONTRACT_DEFAULT if enforce_contract is None else bool(enforce_contract)

        ns_set = {slug(x) for x in namespaces} if namespaces else None
        ex_set = {slug(x) for x in exclude_namespaces} if exclude_namespaces else set()
        tag_set = {slug(x) for x in tags} if tags else None

        if trusted_only or (resolved_mode == "strict" and ns_set is None):
            ns_set = set(TRUSTED_NAMESPACES)

        # Balanced/strict defaults should avoid low-trust chat namespaces unless explicitly requested.
        if ns_set is None and resolved_mode in {"strict", "balanced"} and not trusted_only:
            ex_set |= set(LOW_TRUST_NAMESPACES)
        if trusted_only:
            ex_set |= set(LOW_TRUST_NAMESPACES)

        # Private namespaces (vault/Local/, user-defined via OMNI_PRIVATE_NAMESPACES)
        # are always excluded unless the query explicitly requests them.
        if PRIVATE_NAMESPACES and ns_set is None:
            ex_set |= set(PRIVATE_NAMESPACES)
        if ns_set:
            ex_set -= ns_set

        qkey = self._query_cache_key(
            query=query,
            top_k=top_k,
            namespaces=sorted(ns_set) if ns_set else None,
            exclude_namespaces=sorted(ex_set) if ex_set else None,
            tags=tags,
            path_prefix=path_prefix,
            mode=resolved_mode,
            trusted_only=trusted_only,
            min_similarity=sim_floor,
            require_grounded=require_grounded,
            enforce_contract=contract_enforced,
        )
        cached = self._query_cache_get(qkey)
        if cached is not None:
            return cached

        # ── Query expansion ─────────────────────────────────────────────────
        # Expand the query with semantically related terms from the vault's
        # own vocabulary. Broadens recall for both vector and BM25 paths.
        #
        # Hardware-aware: skip on CONSTRAINED hardware in non-strict modes
        # to save CPU for the AI's real-time brain usage.
        if _HARDWARE.is_constrained and resolved_mode != "strict":
            expanded_query = query
        else:
            expanded_query = self._expand_query(query)

        # Embedding uses the task prefix (e.g. "search_query: " for nomic).
        # BM25 always uses the raw expanded query — prefix would break FTS.
        vec = self.embed([expanded_query], prefix=EMBED_QUERY_PREFIX)[0]
        fetch_k = max(top_k * 8, 20)

        vector_query = self.table.search(vec).metric("cosine")
        prefilter = self._prefilter_sql(ns_set, ex_set, path_prefix)
        if prefilter:
            vector_query = vector_query.where(prefilter, prefilter=True)
        rows = (
            vector_query
            .limit(fetch_k)
            .select(["id", "path", "chunk_index", "text", "tags", "namespace", "source", "indexed_at", "_distance"])
            .to_list()
        )
        for row in rows:
            row.setdefault("_retrieval_source", "vector")
        fused_rank: dict[str, float] = {}
        for rank, row in enumerate(rows):
            if row.get("id"):
                fused_rank[row["id"]] = 1.0 / (RRF_K + rank + 1)

        # ── BM25 + Semantic Hybrid (Core of Elite AI Brain Retrieval) ─────────
        # This hybrid is one of the most important parts for making ECE a truly
        # capable long-term memory system that the AI can treat as an extension of its own brain.
        # BM25 provides fast, exact, and robust recall (especially on names, code, rare terms, entities).
        # Dense vectors provide deep semantic understanding.
        # We deliberately treat both as first-class signals and merge them early,
        # rather than treating BM25 as a weak optional add-on.
        # On CONSTRAINED hardware we still run strong BM25 but reduce expensive vector/rerank work.
        if BM25_ENABLED:
            self._ensure_bm25_fresh()
            bm25_ids = self._bm25_candidate_ids(
                expanded_query, BM25_CANDIDATES, ns_set, ex_set, path_prefix
            )
            for rank, chunk_id in enumerate(bm25_ids):
                fused_rank[chunk_id] = fused_rank.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank + 1)
            section_ids = self._section_candidate_ids(
                expanded_query, BM25_CANDIDATES, ns_set, ex_set, path_prefix
            )
            for rank, chunk_id in enumerate(section_ids):
                fused_rank[chunk_id] = fused_rank.get(chunk_id, 0.0) + SECTION_ROUTE_WEIGHT / (RRF_K + rank + 1)
            seen_ids = set(bm25_ids)
            bm25_ids = bm25_ids + [i for i in section_ids if i not in seen_ids]
            if bm25_ids:
                vec_id_set = {r.get("id") for r in rows if r.get("id")}
                extra_ids = [i for i in bm25_ids if i not in vec_id_set]
                if extra_ids:
                    rows = rows + self._fetch_by_ids(extra_ids)

        filtered: list[dict[str, Any]] = []
        for row in rows:
            if not self._row_matches_filters(row, ns_set, ex_set, tag_set, path_prefix):
                continue
            similarity = self._distance_to_similarity(row.get("_distance"))
            # Elite hybrid rule: BM25-sourced rows are intentionally allowed to bypass
            # the pure vector similarity floor. This is deliberate — BM25 provides
            # high-precision lexical matches that pure semantic search often misses.
            # These candidates are still scored by the reranker (when available) for final ranking.
            # This is a key part of making ECE a high-quality "brain" for the AI.
            if similarity < sim_floor and row.get("_retrieval_source") != "bm25":
                continue

            row_terms = self._tokenize_for_overlap(str(row.get("text", "")))
            lexical_overlap = 1.0
            if query_terms:
                lexical_overlap = len(query_terms & row_terms) / len(query_terms)

            item = dict(row)
            item["similarity"] = round(similarity, 4)
            item["query_term_overlap"] = round(max(0.0, min(1.0, lexical_overlap)), 4)
            item["evidence_id"] = f"{item.get('path', '')}:{int(item.get('chunk_index', 0))}"
            item["source_weight"] = _source_weight(str(item.get("path", "")))
            item["fused_score"] = round(fused_rank.get(item.get("id"), 0.0) * item["source_weight"], 6)
            filtered.append(item)

        # Vector and lexical candidates are merged by reciprocal rank fusion, so an
        # exact name match (BM25) can outrank weaker semantic neighbours instead of
        # being appended after all of them; each score is scaled by how much its
        # part of the vault is trusted (SOURCE_WEIGHTS).
        filtered.sort(key=lambda r: r["fused_score"], reverse=True)

        # Hardware-aware reranker decision (elite change)
        # On constrained hardware we skip the reranker in non-strict modes
        # so the AI brain stays responsive. BM25 + light vector hybrid is trusted more.
        if _HARDWARE.is_constrained and resolved_mode != "strict":
            ordered = filtered
        else:
            ordered = self._apply_reranker(query, filtered)

        # ── Actual Multi-Vector Late-Interaction (MaxSim) ────────────────────────
        # This is the real multi-vector path (not "toward"). On HIGH/BALANCED with
        # stored token vectors we run ColBERT-style MaxSim over the candidate pool.
        # It surfaces the fine-grained details and current state (active time windows,
        # exact project status, precise edits) that single-vector embeddings + even
        # strong rerankers collapse. BM25 remains first-class and protected.
        # Only activates when hardware profile + ingest-time multi_vec allow it.
        if _HARDWARE.can_use_multi_vector and len(ordered) > 1:
            q_multi = self.embed_multi([expanded_query], prefix=EMBED_QUERY_PREFIX)[0] if expanded_query else []
            budget = 48 if _HARDWARE.processor_class == ProcessorClass.HIGH else 24
            budget = min(budget, len(ordered))
            head = ordered[:budget]
            tail = ordered[budget:]
            rescored: list[dict[str, Any]] = []
            for item in head:
                mjson = str(item.get("multi_vec") or "")
                d_multi: list[list[float]] = json.loads(mjson) if mjson.startswith("[") else []
                ms = self._compute_maxsim(q_multi, d_multi) if (q_multi and d_multi) else 0.0
                it = dict(item)
                it["multivec_score"] = round(ms, 4)
                rescored.append(it)
            # Fusion: multi-vec detail signal primary for assimilation quality,
            # then existing rerank/similarity, lexical overlap as tiebreaker.
            # BM25-sourced items already protected upstream; multi boosts recall of nuances.
            rescored.sort(
                key=lambda r: (
                    float(r.get("multivec_score", 0.0)),
                    float(r.get("rerank_score_norm", r.get("similarity", 0.0))),
                    float(r.get("query_term_overlap", 0.0)),
                ),
                reverse=True,
            )
            ordered = rescored + tail

        results = _diverse_top(ordered, top_k)

        # Final hardware-aware note: On CONSTRAINED devices the hybrid (especially BM25)
        # carries more of the "understanding" load because we deliberately avoid the reranker.
        # This is intentional to keep search fast while still delivering high-quality results for the AI.

        matched_query_terms: set[str] = set()
        if query_terms and results:
            for row in results:
                matched_query_terms |= (query_terms & self._tokenize_for_overlap(str(row.get("text", ""))))
        term_coverage = 1.0 if not query_terms else (len(matched_query_terms) / len(query_terms))

        confidence = self._score_confidence(results)
        verdict = "grounded"
        reason = "sufficient evidence found"
        if not results:
            verdict = "insufficient_context"
            reason = "no evidence passed filters/thresholds"
        elif query_terms and term_coverage < term_coverage_floor:
            verdict = "insufficient_context" if term_coverage == 0 else "weak_grounding"
            reason = (
                "query-term coverage too low "
                f"({term_coverage:.2f} < {term_coverage_floor:.2f})"
            )
        elif confidence < max(0.35, sim_floor):
            verdict = "low_confidence"
            reason = "evidence relevance is weak"
        elif len(results) < min(2, top_k):
            verdict = "weak_grounding"
            reason = "only one supporting chunk found"

        allow_answer = verdict == "grounded"
        # The contract is reported to the caller (answer_contract below); results are
        # withheld only when the caller explicitly requires grounded evidence. An
        # empty answer hides the closest evidence the vault has, which is worse for
        # the AI than seeing it labelled as weak.
        if require_grounded and not allow_answer:
            results = []

        grounding = {
            "mode": resolved_mode,
            "trusted_only": bool(trusted_only),
            "min_similarity": round(sim_floor, 4),
            "min_query_term_coverage": round(term_coverage_floor, 4),
            "query_terms_count": len(query_terms),
            "query_term_coverage": round(max(0.0, min(1.0, term_coverage)), 4),
            "confidence": confidence,
            "verdict": verdict,
            "reason": reason,
            "allowed_namespaces": sorted(ns_set) if ns_set else None,
            "excluded_namespaces": sorted(ex_set) if ex_set else [],
            "require_grounded": bool(require_grounded),
            "answer_contract": {
                "enforced": bool(contract_enforced),
                "required_verdict": "grounded",
                "allow_answer": bool(allow_answer),
                "action": (
                    "answer_with_citations_only"
                    if allow_answer
                    else "reject_answer_and_request_more_context"
                ),
            },
            "reranker": {
                "enabled": bool(self.reranker is not None),
                "model": RERANK_MODEL_NAME if self.reranker is not None else None,
                "candidates": min(len(filtered), RERANK_CANDIDATES),
            },
            "multivec": {
                "enabled": bool(_HARDWARE.can_use_multi_vector),
                "active_in_query": any("multivec_score" in r for r in results),
                "candidates_scored": sum(1 for r in results if r.get("multivec_score", 0.0) > 0),
                "mechanism": "MaxSim token-level late interaction (ColBERT-style)",
            },
            "policy": {
                "if_insufficient": "respond with 'insufficient evidence' and ask for narrower scope or more sources",
                "citation_required": True,
            },
        }

        payload = {"results": results, "grounding": grounding}
        if results:  # an empty answer is not worth repeating for an hour
            self._query_cache_set(qkey, payload)
        self._cleanup_counter += 1
        if self._cleanup_counter >= 50:
            self._cleanup_counter = 0
            self._cleanup_runtime_files()
        return payload

    def search(
        self,
        query: str,
        top_k: int = 5,
        namespaces: list[str] | None = None,
        tags: list[str] | None = None,
        path_prefix: str | None = None,
    ) -> list[dict[str, Any]]:
        payload = self.search_with_grounding(
            query=query,
            top_k=top_k,
            namespaces=namespaces,
            tags=tags,
            path_prefix=path_prefix,
            mode="balanced",
            trusted_only=False,
            min_similarity=None,
            require_grounded=False,
            enforce_contract=None,
        )
        return payload["results"]

    def _check_store_rate(self, source: str) -> bool:
        """Return True if the source/agent is within the write rate limit."""
        if STORE_RATE_LIMIT <= 0:
            return True
        now = time.time()
        key = f"rate:{slug(source)}"
        window = self._store_rate_window.get(key, [])
        # Trim entries older than 60 seconds
        window = [t for t in window if (now - t) < 60.0]
        if len(window) >= STORE_RATE_LIMIT:
            return False
        window.append(now)
        self._store_rate_window[key] = window
        return True

    def _check_store_dedup(self, text: str) -> bool:
        """Return True if the content is sufficiently unique to store.

        Runs a quick vector similarity check against existing chunks.
        If anything scores above STORE_DEDUP_THRESHOLD, it's a duplicate.
        """
        if STORE_DEDUP_THRESHOLD <= 0.0 or STORE_DEDUP_THRESHOLD >= 1.0:
            return True  # dedup disabled
        try:
            vec = self.embed([text])[0]
            hits = (
                self.table.search(vec)
                .metric("cosine")
                .limit(3)
                .select(["text", "_distance"])
                .to_list()
            )
            for hit in hits:
                sim = self._distance_to_similarity(hit.get("_distance"))
                if sim >= STORE_DEDUP_THRESHOLD:
                    return False  # duplicate found
        except Exception:
            pass  # on error, allow the write
        return True

    def capture(self, req: CaptureRequest) -> dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()

        # ── Store safety: rate limit ───────────────────────────────────────────
        if not self._check_store_rate(req.source):
            return {
                "status": "rate_limited",
                "message": f"Exceeded {STORE_RATE_LIMIT} writes/min for source '{req.source}'. Try again shortly.",
                "timestamp": now_iso,
            }

        # ── Store safety: dedup check ──────────────────────────────────────────
        if not self._check_store_dedup(req.text):
            return {
                "status": "duplicate_skipped",
                "message": "Content is near-identical to an existing memory. Skipped to keep vault clean.",
                "timestamp": now_iso,
            }

        # Smart tier routing: classifier decides cache / short_term / long_term
        if _CLASSIFIER_AVAILABLE and not req.file_name:
            result = classify(req.text)
            target = write_to_tier(
                content=req.text,
                tier=result.tier,
                vault=self.vault,
                category=result.category,
                source=slug(req.source),
            )
            tier = result.tier.value
            category = result.category
        else:
            # Fallback: original behaviour — write to Archive/
            archive_dir = self.vault / "Archive"
            archive_dir.mkdir(parents=True, exist_ok=True)
            namespace = slug(req.namespace)
            tag = slug(req.tag)
            source = slug(req.source)
            if req.file_name:
                base = slug(req.file_name)
                file_name = f"{base}.md" if not base.endswith(".md") else base
            else:
                date_stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                file_name = f"capture-{date_stamp}.md"
            target = archive_dir / file_name
            entry = f"- [{now_iso}] #{tag} [namespace={namespace}] [source={source}] — {req.text}\n"
            with open(target, "a", encoding="utf-8") as f:
                f.write(entry)
            tier = "archive"
            category = tag

        self.index_file(target, quiet=True)
        self._invalidate_query_cache()

        return {
            "status": "captured",
            "file": str(target),
            "tier": tier,
            "category": category,
            "source": req.source,
            "timestamp": now_iso,
        }

    def stats(self) -> dict[str, Any]:
        files = vault_md_files(self.vault)
        rows = self.table.count_rows()
        auth_cfg = load_auth_config()
        token_roles = build_token_roles(auth_cfg)

        return {
            "status": "online",
            "vault": str(self.vault),
            "files": len(files),
            "lancedb_rows": rows,
            "last_indexed": self.indexed_at.isoformat() if self.indexed_at else "never",
            "auth_enabled": bool(token_roles),
            "query_cache_items": len(self._query_cache),
            "query_cache_ttl_sec": QUERY_CACHE_TTL_SEC,
            "query_cache_max_items": QUERY_CACHE_MAX_ITEMS,
            "tmp_ttl_sec": TMP_FILE_TTL_SEC,
            "tmp_max_files": TMP_MAX_FILES,
            "default_search_mode": DEFAULT_SEARCH_MODE,
            "enforce_answer_contract_default": ENFORCE_ANSWER_CONTRACT_DEFAULT,
            "reranker_enabled": bool(self.reranker is not None),
            "reranker_model": RERANK_MODEL_NAME if self.reranker is not None else None,
            "rerank_candidates": RERANK_CANDIDATES,
            "bm25_enabled": BM25_ENABLED,
            "bm25_corpus_size": len(self._bm25_ids),
            "trusted_namespaces": sorted(TRUSTED_NAMESPACES),
            "low_trust_namespaces": sorted(LOW_TRUST_NAMESPACES),
            "private_namespaces": sorted(PRIVATE_NAMESPACES),
            "store_rate_limit": STORE_RATE_LIMIT,
            "store_dedup_threshold": STORE_DEDUP_THRESHOLD,
            "query_expansion_enabled": QUERY_EXPANSION_ENABLED,
            "query_expansion_terms": QUERY_EXPANSION_TERMS,
            "vocab_size": len(self._vocab_tokens),
        }

    def _update_dashboard(self, file_count: int, chunk_count: int):
        dash = self.vault / "DASHBOARD.md"
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        lines = [
            "# 🧠 Omniscience Engine — Dashboard",
            "",
            "**Status**: 🟢 Online",
            f"**Last Indexed**: {now}",
            f"**Files Indexed**: {file_count}",
            f"**LanceDB Vectors**: {chunk_count}",
            "",
            "---",
            "",
            "## Quick Search",
            "POST `/search` with JSON body: `{\"query\":\"...\",\"k\":5}`",
            "",
            "## File Index",
        ]

        for file_path in vault_md_files(self.vault):
            rel = str(file_path.relative_to(self.vault))
            lines.append(f"- [[{rel.replace(chr(92), '/')}]]")

        dash.write_text("\n".join(lines), encoding="utf-8")


# ─── File Watcher ─────────────────────────────────────────────────────────────
class VaultWatcher(FileSystemEventHandler):
    def __init__(self, engine: OmniscienceEngine):
        self.engine = engine
        self._pending: set[str] = set()

    def _relevant(self, path: str) -> bool:
        p = Path(path)
        if p.name.lower() == "dashboard.md":
            return False
        return p.suffix == ".md" and not any(part in IGNORED_DIRS for part in p.parts)

    def on_modified(self, event):
        if not event.is_directory and self._relevant(event.src_path):
            self._pending.add(event.src_path)

    def on_created(self, event):
        if not event.is_directory and self._relevant(event.src_path):
            self._pending.add(event.src_path)

    def on_deleted(self, event):
        if not event.is_directory and self._relevant(event.src_path):
            self._pending.add(event.src_path)

    def on_moved(self, event):
        if event.is_directory:
            return
        if self._relevant(event.src_path):
            self._pending.add(event.src_path)
        if self._relevant(event.dest_path):
            self._pending.add(event.dest_path)

    def flush(self):
        if not self._pending:
            return
        for path in list(self._pending):
            try:
                p = Path(path)
                if not p.exists():
                    self.engine.remove_file(str(p.relative_to(self.engine.vault)))
                    continue
                self.engine.index_file(p)
            except Exception as exc:
                print(f"⚠️  {path}: {exc}")

        self._pending.clear()
        self.engine._update_dashboard(
            len(vault_md_files(self.engine.vault)),
            self.engine.table.count_rows(),
        )


# ─── FastAPI Server ───────────────────────────────────────────────────────────
def create_app(engine: OmniscienceEngine) -> FastAPI:
    from __version__ import __version__
    app = FastAPI(title="Omniscience Engine", version=__version__)

    auth_cfg = load_auth_config()
    token_roles = build_token_roles(auth_cfg)

    # ── Activity tracking ──────────────────────────────────────────────────────
    activity_log: deque[dict] = deque(maxlen=200)
    activity_lock = threading.Lock()

    def _agent_name(authorization: str | None, x_agent_name: str | None) -> str:
        """Resolve a human-readable agent name from headers."""
        if x_agent_name:
            return x_agent_name[:64].strip()
        if authorization and authorization.startswith("Bearer ") and token_roles:
            token = authorization.split(" ", 1)[1].strip()
            role = token_roles.get(token)
            if role:
                return f"token:{role}"
        return "anonymous"

    def _log(agent: str, endpoint: str, detail: str = "") -> None:
        entry = {
            "ts": datetime.now(timezone.utc).isoformat() + "Z",
            "agent": agent,
            "endpoint": endpoint,
            "detail": detail,
        }
        with activity_lock:
            activity_log.appendleft(entry)

    # ── Auth ───────────────────────────────────────────────────────────────────
    def require_role(required: str, authorization: str | None):
        # Open mode when no auth keys are configured.
        if not token_roles:
            return

        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing bearer token")

        token = authorization.split(" ", 1)[1].strip()
        role = token_roles.get(token)
        if role is None:
            raise HTTPException(status_code=403, detail="Invalid API token")

        if ROLE_RANK[role] < ROLE_RANK[required]:
            raise HTTPException(status_code=403, detail="Insufficient role for endpoint")

    @app.get("/health")
    def health(
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_agent_name: str | None = Header(default=None, alias="X-Agent-Name"),
    ):
        require_role("read", authorization)
        _log(_agent_name(authorization, x_agent_name), "/health")
        return JSONResponse(engine.stats())

    @app.get("/agents/activity")
    def agents_activity(
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_agent_name: str | None = Header(default=None, alias="X-Agent-Name"),
    ):
        require_role("read", authorization)
        _log(_agent_name(authorization, x_agent_name), "/agents/activity")

        with activity_lock:
            snapshot = list(activity_log)

        # Build per-agent summary from log
        seen: dict[str, dict] = {}
        for entry in snapshot:
            a = entry["agent"]
            if a == "anonymous" and not seen.get(a):
                pass  # still track anonymous
            if a not in seen:
                seen[a] = {
                    "name": a,
                    "first_seen": entry["ts"],
                    "last_seen": entry["ts"],
                    "last_action": entry["endpoint"],
                    "calls": 0,
                }
            seen[a]["calls"] += 1
            # snapshot is newest-first; first entry per agent = most recent
            seen[a]["last_seen"] = entry["ts"]
            seen[a]["last_action"] = entry["endpoint"]

        # Flip: snapshot is newest-first, so iterate reversed for first_seen
        for entry in reversed(snapshot):
            a = entry["agent"]
            if a in seen:
                seen[a]["first_seen"] = entry["ts"]

        agents_list = sorted(seen.values(), key=lambda x: x["last_seen"], reverse=True)

        return JSONResponse({
            "agents": agents_list,
            "recent": snapshot[:50],
            "total_logged": len(snapshot),
        })

    @app.post("/search")
    def search(
        req: SearchRequest,
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_agent_name: str | None = Header(default=None, alias="X-Agent-Name"),
    ):
        require_role("read", authorization)
        _log(_agent_name(authorization, x_agent_name), "/search", req.query)
        payload = engine.search_with_grounding(
            query=req.query,
            top_k=req.k,
            namespaces=req.namespaces,
            exclude_namespaces=req.exclude_namespaces,
            tags=req.tags,
            path_prefix=req.path_prefix,
            mode=req.mode,
            trusted_only=req.trusted_only,
            min_similarity=req.min_similarity,
            require_grounded=req.require_grounded,
            enforce_contract=req.enforce_contract,
        )
        return JSONResponse(
            {
                "query": req.query,
                "k": req.k,
                "filters": {
                    "namespaces": req.namespaces,
                    "exclude_namespaces": req.exclude_namespaces,
                    "tags": req.tags,
                    "path_prefix": req.path_prefix,
                    "mode": req.mode,
                    "trusted_only": req.trusted_only,
                    "min_similarity": req.min_similarity,
                    "require_grounded": req.require_grounded,
                    "enforce_contract": req.enforce_contract,
                },
                "grounding": payload["grounding"],
                "results": payload["results"],
            }
        )

    @app.post("/search/grounded")
    def search_grounded(
        req: SearchRequest,
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_agent_name: str | None = Header(default=None, alias="X-Agent-Name"),
    ):
        require_role("read", authorization)
        _log(_agent_name(authorization, x_agent_name), "/search/grounded", req.query)
        payload = engine.search_with_grounding(
            query=req.query,
            top_k=req.k,
            namespaces=req.namespaces,
            exclude_namespaces=req.exclude_namespaces,
            tags=req.tags,
            path_prefix=req.path_prefix,
            mode=req.mode,
            trusted_only=req.trusted_only,
            min_similarity=req.min_similarity,
            require_grounded=req.require_grounded,
            enforce_contract=req.enforce_contract,
        )
        return JSONResponse(
            {
                "query": req.query,
                "k": req.k,
                "grounding": payload["grounding"],
                "results": payload["results"],
            }
        )

    @app.get("/policy/grounding")
    def policy_grounding(
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_agent_name: str | None = Header(default=None, alias="X-Agent-Name"),
    ):
        require_role("read", authorization)
        _log(_agent_name(authorization, x_agent_name), "/policy/grounding")
        return JSONResponse(
            {
                "version": __version__,
                "rules": [
                    "Use only returned evidence chunks as factual basis.",
                    "If verdict is not grounded, explicitly say evidence is insufficient.",
                    "Do not infer facts that are absent from evidence.",
                    "Require non-trivial query-term coverage in strict/balanced modes.",
                    "Reject final answers when answer_contract.allow_answer is false.",
                    "Use reranker priority when reranker is enabled.",
                    "Cite evidence_id/path for each critical claim.",
                    "Prefer trusted namespaces for operational decisions.",
                ],
                "recommended_system_prompt": (
                    "Answer only using supplied evidence. "
                    "If grounding verdict is insufficient_context, low_confidence, or weak_grounding, "
                    "or answer_contract.allow_answer is false, state that evidence is insufficient and ask for narrower query or more sources. "
                    "Never invent missing facts."
                ),
            }
        )

    @app.post("/capture")
    def capture(
        req: CaptureRequest,
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_agent_name: str | None = Header(default=None, alias="X-Agent-Name"),
    ):
        require_role("write", authorization)
        _log(_agent_name(authorization, x_agent_name), "/capture", req.text[:80] if req.text else "")
        return JSONResponse(engine.capture(req))

    @app.post("/admin/reindex")
    def admin_reindex(
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_agent_name: str | None = Header(default=None, alias="X-Agent-Name"),
    ):
        require_role("admin", authorization)
        _log(_agent_name(authorization, x_agent_name), "/admin/reindex")

        def _run():
            engine.index_all(force=True)

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        return JSONResponse({"status": "started", "action": "reindex"})

    @app.post("/admin/cleanup")
    def admin_cleanup(
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_agent_name: str | None = Header(default=None, alias="X-Agent-Name"),
    ):
        require_role("admin", authorization)
        _log(_agent_name(authorization, x_agent_name), "/admin/cleanup")
        engine._cleanup_runtime_files()
        pruned = engine.prune_missing()
        storage = engine.optimize_storage()
        return JSONResponse({"status": "ok", "action": "cleanup", "pruned_files": pruned, "storage": storage})

    @app.get("/vault/graph")
    def vault_graph():
        """Vault as graph data: nodes (files) + edges (wikilinks + namespace rings)."""
        import re as _re

        df = engine.table.to_pandas()

        # Build unique node list (one per file path)
        seen_paths: dict[str, dict] = {}
        for _, row in df.iterrows():
            path = str(row.get("path", ""))
            if not path or path in seen_paths:
                continue
            ns = str(row.get("namespace", "unknown"))
            text = str(row.get("text", ""))
            title = path.split("/")[-1].replace(".md", "").replace("-", " ").replace("_", " ")
            seen_paths[path] = {
                "id": path, "title": title, "namespace": ns,
                "preview": text[:200].strip(), "chunk_count": 0,
            }
        for _, row in df.iterrows():
            path = str(row.get("path", ""))
            if path in seen_paths:
                seen_paths[path]["chunk_count"] += 1

        nodes = list(seen_paths.values())

        # Build edges from wikilinks
        vault_path = engine.vault
        wikilink_re = _re.compile(r"\[\[([^\]|#]+?)(?:\|[^\]]+)?\]\]")
        path_index = {n["id"]: n for n in nodes}
        edges: list[dict] = []
        seen_edges: set[tuple] = set()

        for node in nodes:
            full_path = vault_path / node["id"]
            if not full_path.exists():
                continue
            try:
                content = full_path.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            for match in wikilink_re.finditer(content):
                target_name = match.group(1).strip().lower()
                for pid, pnode in path_index.items():
                    if pid == node["id"]:
                        continue
                    if target_name in pnode["title"].lower() or pnode["title"].lower() in target_name:
                        key = tuple(sorted([node["id"], pid]))
                        if key not in seen_edges:
                            seen_edges.add(key)
                            edges.append({"source": node["id"], "target": pid, "type": "wikilink"})
                        break

        # Add namespace ring edges (weak structural links)
        ns_groups: dict[str, list[str]] = {}
        for node in nodes:
            ns_groups.setdefault(node["namespace"], []).append(node["id"])
        for ns, members in ns_groups.items():
            if len(members) < 2:
                continue
            for i in range(len(members)):
                src, tgt = members[i], members[(i + 1) % len(members)]
                key = tuple(sorted([src, tgt]))
                if key not in seen_edges:
                    seen_edges.add(key)
                    edges.append({"source": src, "target": tgt, "type": "namespace"})

        return JSONResponse({
            "nodes": nodes, "links": edges,
            "meta": {"node_count": len(nodes), "link_count": len(edges), "namespaces": list(ns_groups.keys())},
        }, headers={"Access-Control-Allow-Origin": "*"})

    # CORS for frontend access
    from fastapi.middleware.cors import CORSMiddleware
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    return app


# ─── CLI ──────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Omniscience Engine — Eternal Context for AI")
    parser.add_argument("--vault", default=DEFAULT_VAULT, help="Path to Obsidian vault")
    parser.add_argument("--watch", action="store_true", help="Watch vault + serve API")
    parser.add_argument("--reindex", action="store_true", help="Force full re-index")
    parser.add_argument("--search", type=str, help="Run a one-shot semantic search")
    parser.add_argument("--port", type=int, default=API_PORT, help="API port (default: 8765)")
    parser.add_argument("--host", default=API_HOST, help="API host (default: 127.0.0.1)")
    args = parser.parse_args()

    # ── Apply vault/config.yaml BEFORE engine init ─────────────────────────────
    # YAML sets OMNI_* env vars. Module-level constants (TRUSTED_NAMESPACES etc.)
    # are already frozen, so we re-initialize them here after applying config.
    try:
        from config import apply_yaml_config  # noqa: PLC0415
    except ImportError:
        try:
            from engine.config import apply_yaml_config  # noqa: PLC0415
        except ImportError:
            apply_yaml_config = None  # type: ignore[assignment]
    if apply_yaml_config is not None:
        apply_yaml_config(args.vault)
        # Re-freeze ALL module-level constants that read OMNI_* env vars,
        # because those vars weren't set yet when the module was first imported.
        global TRUSTED_NAMESPACES, LOW_TRUST_NAMESPACES, PRIVATE_NAMESPACES
        global MODEL_NAME, EMBED_QUERY_PREFIX, EMBED_DOCUMENT_PREFIX
        TRUSTED_NAMESPACES = _namespace_set_from_env(
            "OMNI_TRUSTED_NAMESPACES",
            "company_core,company_memory,knowledge,projects,legal_ip,bots_runtime",
        )
        LOW_TRUST_NAMESPACES = _namespace_set_from_env(
            "OMNI_LOW_TRUST_NAMESPACES",
            "raw_chats,chat_imports,inbox,scratch,system_runtime,dashboard_md",
        )
        PRIVATE_NAMESPACES = _namespace_set_from_env(
            "OMNI_PRIVATE_NAMESPACES",
            "local_only",
        )
        MODEL_NAME = os.getenv(
            "OMNI_EMBEDDING_MODEL",
            "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        )
        EMBED_QUERY_PREFIX = os.getenv("OMNI_EMBED_QUERY_PREFIX", "").strip()
        EMBED_DOCUMENT_PREFIX = os.getenv("OMNI_EMBED_DOCUMENT_PREFIX", "").strip()
        # Re-freeze BM25 and search constants missed in original fix
        global BM25_ENABLED, BM25_CANDIDATES, DEFAULT_SEARCH_MODE
        global RERANK_ENABLED, RERANK_MODEL_NAME, RERANK_CANDIDATES
        global QUERY_CACHE_TTL_SEC, QUERY_CACHE_MAX_ITEMS
        BM25_ENABLED = _env_flag("OMNI_BM25_ENABLED", True)
        BM25_CANDIDATES = int(os.getenv("OMNI_BM25_CANDIDATES", "40"))
        DEFAULT_SEARCH_MODE = os.getenv("OMNI_DEFAULT_SEARCH_MODE", "balanced").strip().lower() or "balanced"
        RERANK_ENABLED = _env_flag("OMNI_RERANK_ENABLED", True)
        RERANK_MODEL_NAME = os.getenv("OMNI_RERANK_MODEL_NAME", "cross-encoder/ms-marco-MiniLM-L-12-v2").strip()
        RERANK_CANDIDATES = int(os.getenv("OMNI_RERANK_CANDIDATES", "36"))
        QUERY_CACHE_TTL_SEC = int(os.getenv("OMNI_QUERY_CACHE_TTL_SEC", "3600"))
        QUERY_CACHE_MAX_ITEMS = int(os.getenv("OMNI_QUERY_CACHE_MAX_ITEMS", "256"))

    engine = OmniscienceEngine(args.vault)

    if args.search:
        if engine.table.count_rows() == 0:
            engine.index_all()

        results = engine.search(args.search)
        print(f"\n🔎 '{args.search}'\n")
        for result in results:
            print(
                f"  📄 {result['path']} [chunk {result['chunk_index']}] "
                f"[{result.get('namespace', 'default')}]"
            )
            print(f"     {result['text'][:200]}\n")
        return

    if args.reindex:
        engine.index_all(force=True)
    elif engine.table.count_rows() == 0:
        engine.index_all(force=True)

    if args.watch:
        watcher = VaultWatcher(engine)
        observer = Observer()
        observer.schedule(watcher, str(engine.vault), recursive=True)
        observer.start()

        print("👁️  Watching vault for changes...")
        print(f"🌐  API running at http://{args.host}:{args.port}\n")

        app = create_app(engine)
        try:
            uvicorn_thread = threading.Thread(
                target=uvicorn.run,
                kwargs={"app": app, "host": args.host, "port": args.port, "log_level": "error"},
                daemon=True,
            )
            uvicorn_thread.start()
            # The watcher only sees changes from now on: catch up on anything written while the engine was down.
            threading.Thread(target=engine.index_all, daemon=True).start()
            while True:
                time.sleep(3)
                watcher.flush()
        except KeyboardInterrupt:
            observer.stop()
        observer.join()


if __name__ == "__main__":
    main()
