from __future__ import annotations

import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:      # Windows
    fcntl = None
    import msvcrt


def _lock(fh) -> None:
    if fcntl:
        fcntl.flock(fh, fcntl.LOCK_EX)
        return
    while True:      # msvcrt gives up after 10 seconds; the other writer may need longer
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            return
        except OSError:
            continue


def _unlock(fh) -> None:
    if fcntl:
        fcntl.flock(fh, fcntl.LOCK_UN)
        return
    fh.seek(0)
    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


def _replace(tmp: str, path: Path) -> None:
    """os.replace; on Windows it is refused while another program has the file open, so try for 5 s."""
    for _ in range(50 if os.name == "nt" else 0):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.1)
    os.replace(tmp, path)


@contextmanager
def file_lock(path: Path):
    """Exclusive lock shared by every process writing `path` (several AIs write the same vault files)."""
    lock = path.with_name(f".{path.name}.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "w") as fh:
        _lock(fh)
        try:
            yield
        finally:
            _unlock(fh)


def atomic_write_text(path: Path, text: str) -> None:
    """Write via temp file + rename, so a crash or power loss never leaves a half-written or empty file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o644
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        _replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise

ACTIVE_CONTEXT_PATH = "Core/ACTIVE_CONTEXT.md"
SESSION_HANDOFF_PATH = "Core/SESSION_HANDOFF.md"
FRESHNESS_PATH = "Core/FRESHNESS.md"
REPLACED = "Archive/replaced"
EARLIER = "## Earlier handoffs"
EARLIER_KEPT = 8        # older ones move to Archive/replaced

STATE_FILE_PATHS = {
    "active_context": ACTIVE_CONTEXT_PATH,
    "session_handoff": SESSION_HANDOFF_PATH,
    "freshness": FRESHNESS_PATH,
}

TRACKED_FRESHNESS_FILES = [
    "Core/USER.md",
    "Core/SOUL.md",
    "Core/COMPANY-SOUL.md",
    ACTIVE_CONTEXT_PATH,
    SESSION_HANDOFF_PATH,
    "Archive/MEMORY.md",
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _json_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    return json.dumps("" if value is None else str(value))


def _frontmatter_text(metadata: dict[str, Any]) -> str:
    lines = ["---"]
    for key, value in metadata.items():
        if isinstance(value, list):
            rendered = ", ".join(_json_scalar(item) for item in value)
            lines.append(f"{key}: [{rendered}]")
        else:
            lines.append(f"{key}: {_json_scalar(value)}")
    lines.append("---")
    return "\n".join(lines)


def _parse_listish(value: str) -> list[str]:
    text = (value or "").strip()
    if not text:
        return []
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    return [
        item.strip().strip("\"'")
        for item in text.split(",")
        if item.strip()
    ]


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text

    metadata: dict[str, Any] = {}
    for idx in range(1, len(lines)):
        line = lines[idx]
        if line.strip() == "---":
            body = "\n".join(lines[idx + 1:]).lstrip()
            return metadata, body
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        raw = value.strip()
        if raw.startswith("[") and raw.endswith("]"):
            metadata[key] = _parse_listish(raw)
            continue
        if raw.lower() in {"true", "false"}:
            metadata[key] = raw.lower() == "true"
            continue
        try:
            metadata[key] = json.loads(raw)
            continue
        except Exception:
            metadata[key] = raw.strip("\"'")
    return {}, text


def read_markdown(vault: Path, relative_path: str) -> tuple[dict[str, Any], str, Path]:
    full_path = (vault / relative_path).resolve()
    if not str(full_path).startswith(str(vault.resolve())):
        raise PermissionError("Path traversal not allowed")
    if not full_path.exists():
        return {}, "", full_path
    text = full_path.read_text(encoding="utf-8")
    metadata, body = parse_frontmatter(text)
    return metadata, body, full_path


def _inside(vault: Path, relative_path: str) -> Path:
    full_path = (vault / relative_path).resolve()
    if not str(full_path).startswith(str(vault.resolve())):
        raise PermissionError("Path traversal not allowed")
    return full_path


def _write_locked(full_path: Path, metadata: dict[str, Any], body: str) -> Path:
    """Write while the caller holds file_lock(full_path)."""
    atomic_write_text(full_path, _frontmatter_text(metadata).rstrip() + "\n\n" + body.rstrip() + "\n")
    return full_path


def write_markdown(vault: Path, relative_path: str, metadata: dict[str, Any], body: str) -> Path:
    full_path = _inside(vault, relative_path)
    with file_lock(full_path):
        return _write_locked(full_path, metadata, body)


def _lower_headings(text: str) -> str:
    """Headings inside a saved text must not split the note that holds it."""
    return re.sub(r"(?m)^#{1,3}(?=\s)", "####", text.strip())


def keep_replaced(vault: Path, relative_path: str, text: str, by: str = "", when: str = "") -> None:
    """Several AIs share the vault: what one of them replaces is kept in Archive/replaced, never lost."""
    if not text.strip():
        return
    kept = vault / REPLACED / (relative_path.removesuffix(".md").replace("/", "-") + ".md")
    entry = f"## {when or utc_now_iso()}{f', {by}' if by else ''}\n\n{_lower_headings(text)}\n"
    with file_lock(kept):
        old = kept.read_text(encoding="utf-8") if kept.exists() else f"# Replaced versions of {relative_path}\n"
        atomic_write_text(kept, old.rstrip() + "\n\n" + entry)


def _render_bullets(items: list[str], empty_label: str) -> str:
    clean = [item.strip() for item in items if item and item.strip()]
    if not clean:
        return f"- {empty_label}"
    return "\n".join(f"- {item}" for item in clean)


def _split_sections(body: str) -> dict[str, str]:
    sections: dict[str, str] = {}
    matches = list(re.finditer(r"^##\s+(.+?)\s*$", body, re.MULTILINE))
    if not matches:
        return sections
    for idx, match in enumerate(matches):
        title = match.group(1).strip().lower()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
        sections[title] = body[start:end].strip()
    return sections


def _extract_bullets(section: str) -> list[str]:
    return [
        line[2:].strip()
        for line in section.splitlines()
        if line.strip().startswith("- ")
    ]


def _parse_iso(value: str) -> datetime | None:
    if not value:
        return None
    try:
        normalized = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def ensure_state_files(vault: Path) -> list[Path]:
    created: list[Path] = []
    now = utc_now_iso()
    templates = {
        ACTIVE_CONTEXT_PATH: (
            {
                "type": "state",
                "state_id": "active-context",
                "status": "active",
                "last_verified": now,
                "review_after_days": 3,
                "updated_by": "ece",
                "active_project": "",
                "active_mission": "",
            },
            (
                "# Active Context\n\n"
                "## Mission\n"
                "Set the current mission for the session or operating window.\n\n"
                "## Current Summary\n"
                "Capture the current state in a few tight sentences.\n\n"
                "## Current Priorities\n"
                "- Add the highest-leverage priorities here.\n\n"
                "## Constraints\n"
                "- Add constraints, guardrails, or non-negotiables here.\n\n"
                "## Open Questions\n"
                "- Add unresolved questions here.\n\n"
                "## Next Actions\n"
                "- Add the next concrete actions here.\n\n"
                "## Relevant Files\n"
                "- Add paths or systems that matter right now.\n"
            ),
        ),
        SESSION_HANDOFF_PATH: (
            {
                "type": "state",
                "state_id": "session-handoff",
                "status": "active",
                "last_verified": now,
                "review_after_days": 2,
                "updated_by": "ece",
            },
            (
                "# Session Handoff\n\n"
                "## Latest Summary\n"
                "Write the latest durable handoff summary here.\n\n"
                "## Next Actions\n"
                "- Add the next actions here.\n\n"
                "## Changed Files\n"
                "- Add changed files or systems here.\n\n"
                "## Open Questions\n"
                "- Add unresolved questions here.\n\n"
                "## Risks\n"
                "- Add live risks or watch items here.\n"
            ),
        ),
        FRESHNESS_PATH: (
            {
                "type": "state",
                "state_id": "freshness-report",
                "status": "active",
                "last_verified": now,
                "review_after_days": 1,
                "updated_by": "ece",
            },
            (
                "# Freshness Report\n\n"
                "Run `freshness_report()` to regenerate this file.\n"
            ),
        ),
    }

    for relative_path, (metadata, body) in templates.items():
        full_path = vault / relative_path
        if full_path.exists():
            continue
        created.append(write_markdown(vault, relative_path, metadata, body))
    return created


def read_working_set(vault: Path) -> dict[str, Any]:
    ensure_state_files(vault)
    metadata, body, path = read_markdown(vault, ACTIVE_CONTEXT_PATH)
    sections = _split_sections(body)
    return {
        "path": path,
        "metadata": metadata,
        "mission": sections.get("mission", "").strip(),
        "summary": sections.get("current summary", "").strip(),
        "priorities": _extract_bullets(sections.get("current priorities", "")),
        "constraints": _extract_bullets(sections.get("constraints", "")),
        "open_questions": _extract_bullets(sections.get("open questions", "")),
        "next_actions": _extract_bullets(sections.get("next actions", "")),
        "files": _extract_bullets(sections.get("relevant files", "")),
        "body": body,
    }


def update_working_set(
    vault: Path,
    *,
    project: str = "",
    mission: str = "",
    summary: str = "",
    priorities: list[str] | None = None,
    constraints: list[str] | None = None,
    open_questions: list[str] | None = None,
    next_actions: list[str] | None = None,
    files: list[str] | None = None,
    source: str = "agent",
) -> Path:
    ensure_state_files(vault)
    path = _inside(vault, ACTIVE_CONTEXT_PATH)
    with file_lock(path):        # read and write in one turn, or two AIs writing together lose one of the two
        current = read_working_set(vault)
        metadata = dict(current["metadata"])
        metadata.update(
            {
                "type": "state",
                "state_id": "active-context",
                "status": "active",
                "last_verified": utc_now_iso(),
                "review_after_days": int(metadata.get("review_after_days", 3) or 3),
                "updated_by": source,
                "active_project": project or metadata.get("active_project", ""),
                "active_mission": mission or metadata.get("active_mission", ""),
            }
        )

        body = (
            "# Active Context\n\n"
            "## Mission\n"
            f"{(mission or current['mission'] or 'No mission set.').strip()}\n\n"
            "## Current Summary\n"
            f"{(summary or current['summary'] or 'No summary set.').strip()}\n\n"
            "## Current Priorities\n"
            f"{_render_bullets(priorities if priorities is not None else current['priorities'], 'No priorities set.')}\n\n"
            "## Constraints\n"
            f"{_render_bullets(constraints if constraints is not None else current['constraints'], 'No constraints set.')}\n\n"
            "## Open Questions\n"
            f"{_render_bullets(open_questions if open_questions is not None else current['open_questions'], 'No open questions.')}\n\n"
            "## Next Actions\n"
            f"{_render_bullets(next_actions if next_actions is not None else current['next_actions'], 'No next actions set.')}\n\n"
            "## Relevant Files\n"
            f"{_render_bullets(files if files is not None else current['files'], 'No files listed.')}\n"
        )
        if body.strip() != current["body"].strip() and "Set the current mission for the session" not in current["mission"]:
            keep_replaced(vault, ACTIVE_CONTEXT_PATH, re.sub(r"\A# .*\n+", "", current["body"].lstrip()),
                          str(current["metadata"].get("updated_by", "")), str(current["metadata"].get("last_verified", "")))
        return _write_locked(path, metadata, body)


def split_handoffs(body: str) -> tuple[str, list[str]]:
    """The newest handoff without its title, and the earlier ones, newest first."""
    latest, _, rest = body.partition(f"\n{EARLIER}\n")
    earlier = [part.strip() for part in re.split(r"(?m)^(?=### )", rest) if part.strip()]
    return re.sub(r"\A# .*\n+", "", latest.strip() + "\n").strip(), earlier


def read_handoff(vault: Path) -> dict[str, Any]:
    ensure_state_files(vault)
    metadata, body, path = read_markdown(vault, SESSION_HANDOFF_PATH)
    sections = _split_sections(body)
    return {
        "path": path,
        "metadata": metadata,
        "summary": sections.get("latest summary", "").strip(),
        "next_actions": _extract_bullets(sections.get("next actions", "")),
        "changed_files": _extract_bullets(sections.get("changed files", "")),
        "open_questions": _extract_bullets(sections.get("open questions", "")),
        "risks": _extract_bullets(sections.get("risks", "")),
        "earlier": split_handoffs(body)[1],
        "body": body,
    }


def record_handoff(
    vault: Path,
    *,
    summary: str,
    next_actions: list[str] | None = None,
    changed_files: list[str] | None = None,
    open_questions: list[str] | None = None,
    risks: list[str] | None = None,
    source: str = "agent",
) -> Path:
    """Write the newest handoff on top. The one it follows stays whole below it, whoever wrote it."""
    if not summary.strip():
        raise ValueError("summary is empty")
    ensure_state_files(vault)
    path = _inside(vault, SESSION_HANDOFF_PATH)
    with file_lock(path):        # read and write in one turn, or two AIs writing together lose one of the two
        metadata, old, _ = read_markdown(vault, SESSION_HANDOFF_PATH)
        latest, earlier = split_handoffs(old)
        if latest and "Write the latest durable handoff summary here." not in latest:
            when = str(metadata.get("last_verified", ""))[:16].replace("T", " ")
            earlier.insert(0, f"### {when} UTC, {metadata.get('updated_by') or 'agent'}\n\n{_lower_headings(latest)}")
        for entry in reversed(earlier[EARLIER_KEPT:]):
            title, _, text = entry.removeprefix("### ").partition("\n")
            keep_replaced(vault, SESSION_HANDOFF_PATH, text, when=title)
        metadata = {
            **metadata,
            "type": "state",
            "state_id": "session-handoff",
            "status": "active",
            "last_verified": utc_now_iso(),
            "review_after_days": int(metadata.get("review_after_days", 2) or 2),
            "updated_by": source,
        }
        body = (
            "# Session Handoff\n\n"
            "## Latest Summary\n"
            f"{_lower_headings(summary)}\n\n"
            "## Next Actions\n"
            f"{_render_bullets(next_actions or [], 'No next actions set.')}\n\n"
            "## Changed Files\n"
            f"{_render_bullets(changed_files or [], 'No changed files recorded.')}\n\n"
            "## Open Questions\n"
            f"{_render_bullets(open_questions or [], 'No open questions.')}\n\n"
            "## Risks\n"
            f"{_render_bullets(risks or [], 'No active risks recorded.')}\n"
        )
        if earlier:
            body += f"\n{EARLIER}\n\n" + "\n\n".join(earlier[:EARLIER_KEPT]) + "\n"
        return _write_locked(path, metadata, body)


def verify_vault_file(
    vault: Path,
    *,
    relative_path: str,
    status: str = "active",
    note: str = "",
    review_after_days: int | None = None,
    source: str = "agent",
) -> Path:
    full_path = _inside(vault, relative_path)
    if not full_path.exists():
        raise FileNotFoundError(f"Not found: {relative_path}")
    with file_lock(full_path):
        metadata, body, _ = read_markdown(vault, relative_path)
        metadata = dict(metadata)
        metadata["last_verified"] = utc_now_iso()
        metadata["status"] = status.strip() or metadata.get("status", "active")
        metadata["verified_by"] = source
        if note.strip():
            metadata["verified_note"] = note.strip()
        if review_after_days is not None:
            metadata["review_after_days"] = int(review_after_days)
        elif "review_after_days" not in metadata:
            metadata["review_after_days"] = 7
        return _write_locked(full_path, metadata, body or full_path.read_text(encoding="utf-8"))


def refresh_freshness_report(
    vault: Path,
    *,
    stale_days: int = 7,
    write: bool = True,
) -> dict[str, Any]:
    ensure_state_files(vault)
    now = datetime.now(timezone.utc)
    entries: list[dict[str, Any]] = []

    for relative_path in TRACKED_FRESHNESS_FILES:
        metadata, _body, full_path = read_markdown(vault, relative_path)
        if not full_path.exists():
            entries.append(
                {
                    "path": relative_path,
                    "freshness": "missing",
                    "status": "missing",
                    "last_verified": "",
                    "review_after_days": "",
                    "age_days": "",
                    "notes": "File missing",
                }
            )
            continue

        last_verified = str(metadata.get("last_verified", "")).strip()
        review_after = int(metadata.get("review_after_days", stale_days) or stale_days)
        note_parts: list[str] = []
        dt = _parse_iso(last_verified)

        if dt is None:
            dt = datetime.fromtimestamp(full_path.stat().st_mtime, tz=timezone.utc)
            last_verified = dt.replace(microsecond=0).isoformat()
            note_parts.append("using file mtime")

        age_days = round((now - dt).total_seconds() / 86400, 1)
        freshness = "stale" if age_days > review_after else "fresh"
        status = str(metadata.get("status", "active")).strip() or "active"
        if "review_after_days" not in metadata:
            note_parts.append("review_after_days defaulted")

        entries.append(
            {
                "path": relative_path,
                "freshness": freshness,
                "status": status,
                "last_verified": last_verified,
                "review_after_days": review_after,
                "age_days": age_days,
                "notes": "; ".join(note_parts) or "ok",
            }
        )

    counts = {
        "fresh": sum(1 for item in entries if item["freshness"] == "fresh"),
        "stale": sum(1 for item in entries if item["freshness"] == "stale"),
        "missing": sum(1 for item in entries if item["freshness"] == "missing"),
    }

    table_lines = [
        "| File | Freshness | Status | Last Verified | Review After (days) | Age (days) | Notes |",
        "|---|---|---|---|---:|---:|---|",
    ]
    for item in entries:
        table_lines.append(
            "| {path} | {freshness} | {status} | {last_verified} | {review_after_days} | {age_days} | {notes} |".format(
                **item
            )
        )

    markdown = (
        "# Freshness Report\n\n"
        f"- generated_at: {utc_now_iso()}\n"
        f"- fresh: {counts['fresh']}\n"
        f"- stale: {counts['stale']}\n"
        f"- missing: {counts['missing']}\n\n"
        "## Tracked Files\n\n"
        + "\n".join(table_lines)
        + "\n"
    )

    if write:
        metadata, _body, _path = read_markdown(vault, FRESHNESS_PATH)
        next_metadata = dict(metadata)
        next_metadata.update(
            {
                "type": "state",
                "state_id": "freshness-report",
                "status": "active",
                "last_verified": utc_now_iso(),
                "review_after_days": int(next_metadata.get("review_after_days", 1) or 1),
                "updated_by": "nightly-maintenance" if write else "ece",
            }
        )
        write_markdown(vault, FRESHNESS_PATH, next_metadata, markdown)

    return {"entries": entries, "counts": counts, "markdown": markdown}
