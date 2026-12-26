"""Keep Archive/MEMORY.md short.

Every AI loads MEMORY.md at startup, and every AI appends to it. Left alone it grew to
35,000 tokens. It is now an index: a curated top, a generated middle (the monthly logs and
the newest entries) and an inbox at the bottom where anyone can append as before. The
nightly job files the inbox into Archive/memory/YYYY-MM.md. Nothing is dropped: MEMORY.md
is rewritten only after every filed line has been read back from the monthly logs.
"""
from __future__ import annotations

import os
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

AUTO_START = "<!-- AUTO:START (rebuilt nightly, do not edit) -->"
AUTO_END = "<!-- AUTO:END -->"
INBOX = "## Inbox"
RECENT = 12
RECENT_CHARS = 170

_ENTRY = re.compile(r"^(?:- \[?\*{0,2}20\d\d-\d\d-\d\d|## )")
_DATE = re.compile(r"\b(20\d\d-(?:0[1-9]|1[0-2]))-\d\d")


def split_entries(text: str, month: str) -> list[tuple[str, str]]:
    """[(YYYY-MM, entry text)] in order. An entry runs until the next dated bullet or
    heading; one without its own date belongs to the month of the entry before it."""
    entries: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        if _ENTRY.match(line) or not entries:
            found = _DATE.search(line[:120]) if _ENTRY.match(line) else None
            month = found.group(1) if found else month
            entries.append((month, []))
        entries[-1][1].append(line)
    return [(m, "\n".join(lines).strip("\n")) for m, lines in entries if any(x.strip() for x in lines)]


def _lines(text: str) -> Counter:
    return Counter(line.rstrip() for line in text.splitlines() if line.strip())


def file_entries(folder: Path, entries: list[tuple[str, str]]) -> None:
    """Append entries to their monthly logs and prove that every line arrived."""
    folder.mkdir(parents=True, exist_ok=True)
    by_month: dict[str, list[str]] = {}
    for month, body in entries:
        by_month.setdefault(month, []).append(body)
    for month, bodies in by_month.items():
        log = folder / f"{month}.md"
        old = log.read_text(encoding="utf-8") if log.exists() else f"# Long-term memory, {month}\n"
        new = old.rstrip("\n") + "\n\n" + "\n".join(bodies) + "\n"
        _replace(log, new)
        lost = (_lines(old) + _lines("\n".join(bodies))) - _lines(log.read_text(encoding="utf-8"))
        if lost:
            raise RuntimeError(f"{log.name}: {sum(lost.values())} line(s) missing after write")


def _replace(path: Path, text: str) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def build_auto(folder: Path) -> str:
    """The generated middle: one line per monthly log, then the newest entries."""
    out = ["## Monthly logs", ""]
    newest: list[tuple[str, str]] = []
    for log in sorted(folder.glob("20??-??.md"), reverse=True):
        body = log.read_text(encoding="utf-8")
        entries = split_entries(body.split("\n", 1)[1] if "\n" in body else "", log.stem)
        topics = [e.splitlines()[0][3:].strip() for _, e in entries if e.startswith("## ")]
        out.append(f"- [{log.stem}](memory/{log.name}): {len(entries)} entries"
                   + (f". Sections: {'; '.join(t[:60] for t in topics)}" if topics else ""))
        if len(newest) < RECENT:
            newest += [(log.stem, e) for _, e in reversed(entries) if not e.startswith("## ")]
    out += ["", "## Newest entries", ""]
    for _, entry in newest[:RECENT]:
        line = " ".join(entry.split())
        line = re.sub(r"^- \[(20\d\d-\d\d-\d\d)[^\]]*\] — [\w-]+ — ", r"- \1: ", line)
        out.append(line if len(line) <= RECENT_CHARS else line[:RECENT_CHARS].rsplit(" ", 1)[0] + " …")
    return "\n".join(out)


def rollover(vault: Path) -> int:
    """File the inbox and rebuild the index. Returns the number of entries filed."""
    memory = vault / "Archive" / "MEMORY.md"
    folder = vault / "Archive" / "memory"
    text = memory.read_text(encoding="utf-8")
    if AUTO_START not in text or AUTO_END not in text or f"\n{INBOX}\n" not in text:
        raise RuntimeError("MEMORY.md has lost its markers; left untouched")
    top, rest = text.split(AUTO_START, 1)
    middle, tail = rest.split(AUTO_END, 1)
    before_inbox, inbox = tail.split(f"\n{INBOX}\n", 1)
    note, _, written = inbox.partition("\n\n") if inbox.lstrip().startswith("_") else ("", "", inbox)
    stray = before_inbox.strip()  # text someone added between the markers and the inbox
    entries = split_entries("\n".join(x for x in (stray, written) if x.strip()),
                            datetime.now().strftime("%Y-%m"))
    if entries:
        file_entries(folder, entries)
    if memory.read_text(encoding="utf-8") != text:
        # An AI wrote while we worked. The entries are filed; keep the file, so nothing
        # is lost, and let the next run tidy up.
        raise RuntimeError("MEMORY.md changed during the rollover; will retry next run")
    _replace(memory, f"{top}{AUTO_START}\n\n{build_auto(folder)}\n\n{AUTO_END}\n\n{INBOX}\n{note}\n\n")
    return len(entries)


def convert(vault: Path, keep_until: str) -> dict[str, int]:
    """One-time: turn the old single-file MEMORY.md into index + monthly logs.
    Everything before the heading that starts with `keep_until` stays on top."""
    memory = vault / "Archive" / "MEMORY.md"
    text = memory.read_text(encoding="utf-8")
    if AUTO_START in text:
        raise RuntimeError("already converted")
    cut = text.index(f"\n{keep_until}") + 1
    top, log = text[:cut], text[cut:]
    first = _DATE.search(log)
    entries = split_entries(log, first.group(1) if first else datetime.now().strftime("%Y-%m"))
    folder = vault / "Archive" / "memory"
    file_entries(folder, entries)
    everything = _lines(top)
    for f in folder.glob("20??-??.md"):
        everything += _lines(f.read_text(encoding="utf-8"))
    lost = _lines(text) - everything
    if lost:
        raise RuntimeError(f"{sum(lost.values())} line(s) would be lost")
    if memory.read_text(encoding="utf-8") != text:
        raise RuntimeError("MEMORY.md changed during the conversion")
    top = top.replace(
        "Auto-captured facts, decisions, and permanent directives.\nThe engine appends here. You can also write directly.\n",
        "Permanent facts, decisions and directives. This file is the index every AI loads at startup;\n"
        "the full entries are in `Archive/memory/`, one log per month, and search finds them.\n"
        "To add something permanent, append it at the very end of this file (the inbox).\n")
    note = "_Append here, one dated bullet per fact. Filed into the monthly log every night._"
    _replace(memory, f"{top.rstrip()}\n\n{AUTO_START}\n\n{build_auto(folder)}\n\n{AUTO_END}\n\n{INBOX}\n{note}\n\n")
    return {"entries": len(entries), "lines": sum(_lines(text).values()),
            "before": len(text), "after": memory.stat().st_size}
