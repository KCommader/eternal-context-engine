#!/usr/bin/env python3
"""
Nightly maintenance for Omniscience Engine.

Runs:
- local doctor check
- admin cleanup endpoint (if engine is running)

Logs output to .omniscience/nightly.log.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from context_state import ensure_state_files, refresh_freshness_report
from link_check import write_report
from memory_files import rollover

from home import HOME as ROOT
RUNTIME_DIR = ROOT / ".omniscience"
STATE_FILE = RUNTIME_DIR / "state.json"
NIGHTLY_LOG = RUNTIME_DIR / "nightly.log"


def _log(msg: str) -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    with NIGHTLY_LOG.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(line)


def _read_state() -> dict | None:
    if not STATE_FILE.exists():
        return None
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def run_doctor(python_bin: str, vault: Path) -> int:
    cmd = [python_bin, str(Path(__file__).resolve().with_name("omniscience.py")), "doctor", "--vault", str(vault)]
    _log("doctor: start")
    proc = subprocess.run(cmd, cwd=str(ROOT), text=True, capture_output=True, encoding="utf-8", errors="replace")
    if proc.stdout:
        _log("doctor: stdout begin")
        for ln in proc.stdout.splitlines():
            _log(f"doctor> {ln}")
    if proc.stderr:
        _log("doctor: stderr begin")
        for ln in proc.stderr.splitlines():
            _log(f"doctor! {ln}")
    _log(f"doctor: exit={proc.returncode}")
    return proc.returncode


def try_admin_cleanup(state: dict | None) -> bool:
    if not state:
        _log("cleanup: skipped (engine state not found)")
        return False

    host = state.get("host", "127.0.0.1")
    port = int(state.get("port", 8765))
    url = f"http://{host}:{port}/admin/cleanup"

    headers = {"Content-Type": "application/json"}
    token = (
        os.getenv("OMNI_API_KEYS_ADMIN", "").split(",")[0].strip()
        or os.getenv("OMNI_API_KEY", "").strip()
    )
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, data=b"{}", headers=headers, method="POST")
    _log(f"cleanup: request {url}")
    try:
        # 900 s: the cleanup now also compacts the LanceDB table.
        with urllib.request.urlopen(req, timeout=900) as resp:
            body = resp.read().decode("utf-8", errors="ignore")
            _log(f"cleanup: ok status={resp.status} body={body[:500]}")
            return True
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        _log(f"cleanup: http_error status={exc.code} body={body[:500]}")
        return False
    except Exception as exc:
        _log(f"cleanup: error {exc}")
        return False


def purge_cache_tier(vault: Path) -> int:
    """Delete all files from vault/Cache/ — session memory, not worth keeping."""
    cache_dir = vault / "Cache"
    if not cache_dir.exists():
        _log("cache_purge: Cache/ directory not found, skipping")
        return 0
    removed = 0
    for f in cache_dir.glob("*.md"):
        try:
            f.unlink()
            _log(f"cache_purge: removed {f.name}")
            removed += 1
        except Exception as exc:
            _log(f"cache_purge: failed to remove {f.name}: {exc}")
    _log(f"cache_purge: done removed={removed}")
    return removed


def expire_short_term(vault: Path, ttl_days: int = 30) -> int:
    """Move short-term memory files older than ttl_days to Archive/short_expired, so no history is lost."""
    short_dir = vault / "Archive" / "short"
    if not short_dir.exists():
        return 0
    cutoff = time.time() - (ttl_days * 86400)
    removed = 0
    expired_dir = vault / "Archive" / "short_expired"
    expired_dir.mkdir(parents=True, exist_ok=True)
    for f in short_dir.glob("*.md"):
        try:
            if f.stat().st_mtime < cutoff:
                f.rename(expired_dir / f.name)
                _log(f"short_term_expire: archived {f.name} (>{ttl_days}d old)")
                removed += 1
        except Exception as exc:
            _log(f"short_term_expire: failed {f.name}: {exc}")
    _log(f"short_term_expire: done removed={removed}")
    return removed


def trash_old_quarantine(db_dir: Path, keep_days: int = 7) -> int:
    """The engine's self-heal moves crash-damaged index files to .lancedb/quarantine/<stamp>/.
    The index can always be rebuilt from the vault, so after keep_days a quarantine folder
    has no further use: send it to the desktop trash (recoverable), not a hard delete."""
    qdir = db_dir / "quarantine"
    if not qdir.exists():
        return 0
    cutoff = time.time() - keep_days * 86400
    trashed = 0
    for folder in qdir.iterdir():
        if folder.is_dir() and folder.stat().st_mtime < cutoff:
            r = subprocess.run(["gio", "trash", str(folder)], capture_output=True, text=True, encoding="utf-8")
            _log(f"quarantine: trashed {folder.name}" if r.returncode == 0
                 else f"quarantine: could not trash {folder.name}: {r.stderr.strip()}")
            trashed += r.returncode == 0
    return trashed


def tidy_memory(vault: Path) -> None:
    """File new MEMORY.md entries into the monthly logs, so the startup file stays short."""
    try:
        _log(f"memory: filed {rollover(vault)} entries")
    except Exception as exc:  # nothing is lost: MEMORY.md is only rewritten after a full check
        _log(f"memory: skipped ({exc})")


def live_index_ok(vault: Path, state: dict | None, wait_sec: int = 60) -> bool:
    """Write a note and see whether search finds it. The engine once answered every health
    check while silently ignoring all new notes."""
    if not state:
        return False
    word = f"canary{int(time.time())}"
    note = vault / "Knowledge" / f"{word}.md"  # searches leave Cache/ out
    url = f"http://{state.get('host', '127.0.0.1')}:{state.get('port', 8765)}/search"
    note.parent.mkdir(parents=True, exist_ok=True)
    try:
        note.write_text(f"# {word}\n\nNightly live-index check {word}: this note must be findable within a minute.\n",
                        encoding="utf-8")
        deadline = time.time() + wait_sec
        while time.time() < deadline:
            time.sleep(4)
            body = json.dumps({"query": f"{word} live-index check", "k": 5}).encode()
            try:
                req = urllib.request.Request(url, body, {"content-type": "application/json"})
                with urllib.request.urlopen(req, timeout=20) as resp:
                    if any(word in r.get("path", "") for r in json.load(resp).get("results", [])):
                        return True
            except OSError:
                pass
        return False
    finally:
        note.unlink(missing_ok=True)


def main() -> int:
    if os.name == "nt":      # Windows would use its old alphabet and break accents
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if stream is not None:
                stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Nightly maintenance")
    parser.add_argument("--python", default=sys.executable, help="Python executable")
    parser.add_argument("--vault", default=str(ROOT / "vault"), help="Vault path")
    parser.add_argument("--short-term-ttl", type=int, default=30, help="Days before short-term memory expires")
    args = parser.parse_args()

    vault = Path(args.vault).resolve()
    _log("nightly: start")

    # 1. Engine health check
    doctor_rc = run_doctor(args.python, vault)

    # 2. Engine admin cleanup (cache, temp files)
    cleanup_ok = try_admin_cleanup(_read_state())

    # 2b. Quarantined index files older than a week go to the trash
    trash_old_quarantine(vault.parent / ".lancedb")

    # 3. Purge vault/Cache/ (session-level noise)
    purge_cache_tier(vault)

    # 4. Expire old short-term memory files
    expire_short_term(vault, ttl_days=args.short_term_ttl)

    # 4b. Keep MEMORY.md short, list broken links, prove that new notes become searchable
    tidy_memory(vault)
    _log(f"links: {write_report(vault)} broken")
    indexing_ok = live_index_ok(vault, _read_state())
    _log(f"live index: {'ok' if indexing_ok else 'FAILED, new notes are not searchable'}")

    # 5. Refresh operating-state files and the freshness snapshot
    ensure_state_files(vault)
    freshness = refresh_freshness_report(vault, stale_days=args.short_term_ttl, write=True)
    _log(
        "freshness: "
        f"fresh={freshness['counts']['fresh']} "
        f"stale={freshness['counts']['stale']} "
        f"missing={freshness['counts']['missing']}"
    )

    _log(f"nightly: done doctor_rc={doctor_rc} cleanup_ok={cleanup_ok} indexing_ok={indexing_ok}")
    # A failed cleanup means the engine was unreachable and the index was not compacted.
    # Exit non-zero so systemd records the night as failed instead of hiding it.
    return 0 if (doctor_rc == 0 and cleanup_ok and indexing_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
