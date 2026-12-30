"""The ECE screen: the page the engine serves at /app, and what it needs to work.

It shows what the memory holds, answers questions, and lets the owner correct or forget
anything the AIs saved. Rules it follows:

  * The notes stay plain Markdown files. The screen has no storage of its own except
    .omniscience/usage.json (when each note was last found by a search).
  * Nothing is lost: what is corrected or forgotten is first copied to .omniscience/trash.
  * Only files that really live in the vault can be changed. A linked folder is read only.
  * Private namespaces (vault/Local) never leave through here.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from context_state import SESSION_HANDOFF_PATH, atomic_write_text, file_lock, read_handoff
from memory_classifier import MemoryTier, already_saved, write_to_tier
from memory_files import AUTO_END, AUTO_START, build_auto
from time_sense import _day_in

PAGE = Path(__file__).resolve().parent / "app"
FILES = {"app.js": "text/javascript", "app.css": "text/css", "icon.png": "image/png",
         "app.webmanifest": "application/manifest+json"}
# Notes may contain anything an AI wrote. Even if some of it looked like code, the browser would not run it.
SAFE = {"Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                                   "img-src 'self'; connect-src 'self'; manifest-src 'self'; worker-src 'self'; "
                                   "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-cache"}

CORE = {"Core/USER.md": "You", "Core/SOUL.md": "How the AI behaves", "Core/COMPANY-SOUL.md": "The project",
        "Core/ACTIVE_CONTEXT.md": "Right now"}
HIDDEN = {"DASHBOARD.md", "HOME.md", "Core/FRESHNESS.md", SESSION_HANDOFF_PATH}
SHOWN = {"core": 4, "know": 70, "mem": 40, "skill": 16}      # how many of each kind fit on the map
MAX_NOTE = 2_000_000

# One saved memory, in the shapes the engine writes:
#   - [2026-01-31T10:00:00 claude] — category — text       Archive/MEMORY.md and Archive/memory/
#   [2026-01-31T10:00:00] [claude] text                    Archive/short/
#   - [2026-01-31T10:00:00] #tag [namespace=x] [source=y] — text      Archive/capture-*.md
_START = re.compile(r"^(?:- )?\[(20\d\d-\d\d-\d\d)([^\]\n]*)\] ")
_LONG = re.compile(r"(— [^—\n]{0,60} — )")
_SHORT = re.compile(r"(\[([^\]\n]*)\] )")
_CAPTURE = re.compile(r"((?:#\S+ )?(?:\[namespace=[^\]\n]*\] )?\[source=([^\]\n]*)\] — )")
_ORIGIN = re.compile(r"(\[origin=([^\]\n]*)\] )")
_FRONT = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n+", re.S)
_WIKI = re.compile(r"\[\[([^\]|#\n]+)|\]\(([^)\s]+\.md)\)")


_SMALL = set("what when where which who whom whose why how did does do done was were are is the and for not with about from that this "
             "have has had our your you we they them there would should could can will que cual cuando donde quien como por para con "
             "sobre los las una uno del fue era son esta este esto hay hemos nuestro nuestra".split())


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _plain(text: str) -> str:
    """Markdown to readable text, for previews."""
    text = _FRONT.sub("", text)
    text = re.sub(r"<!--.*?-->|```.*?```", " ", text, flags=re.S)
    text = re.sub(r"!?\[\[([^\]|]+)(?:\|([^\]]+))?\]\]", lambda m: m[2] or m[1].rsplit("/", 1)[-1], text)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"^\s*(?:#{1,6}\s+.*|[-:| ]{3,})$", " ", text, flags=re.M)
    text = re.sub(r"^\s*(?:> ?(?:\[!\w+\][+-]?)?|[-*+] (?:\[.\] )?|\d+\. )", "", text, flags=re.M)
    return " ".join(re.sub(r"\*\*|__|`|~~", "", text).replace("|", " ").split())


def _cut(text: str, size: int) -> str:
    return text if len(text) <= size else text[:size].rsplit(" ", 1)[0].rstrip(" ,.;:") + "…"


def _epoch(day: str, rest: str = "") -> float:
    try:
        when = datetime.fromisoformat(day + (rest.split(" ")[0] or "T12:00:00"))
    except ValueError:
        try:
            when = datetime.fromisoformat(day + "T12:00:00")
        except ValueError:
            return 0.0
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()


class Entry:
    """One memory inside a log file. `head` is everything before its text."""

    __slots__ = ("raw", "head", "text", "when", "by", "origin")

    def __init__(self, raw: str):
        self.raw = raw
        start = _START.match(raw)
        rest, self.by = raw[start.end():], start[2].partition(" ")[2].strip()
        self.when = _epoch(start[1], start[2])
        self.head = start.group()
        self.origin = ""
        for pattern in (_LONG, _CAPTURE, _SHORT):
            if found := pattern.match(rest):
                self.head += found[1]
                rest = rest[found.end():]
                if pattern is not _LONG:
                    self.by = found[2].strip()
                break
        if orig := _ORIGIN.match(rest):
            self.head += orig[1]
            self.origin = orig[2].strip()
            rest = rest[orig.end():]
        self.text = rest.strip()

    def rewritten(self, text: str) -> str:
        """The same entry with other text, marked as the owner's words."""
        text = "\n  ".join(line.strip() for line in text.strip().splitlines() if line.strip())
        start = _START.match(self.head)
        rest = self.head[start.end():]
        if _LONG.match(rest):
            stamp = start[1] + start[2].split(" ")[0]
            return f"- [{stamp} you] {rest}{text}"
        if _CAPTURE.match(rest):
            rest = re.sub(r"\[source=[^\]\n]*\]", "[source=you]", rest)
        elif _SHORT.match(rest):
            rest = "[you] "
        return start.group() + rest + text


def entries_of(text: str) -> list[Entry]:
    """The memories in a log. What ECE generates (the middle of MEMORY.md) is not one."""
    if AUTO_START in text and AUTO_END in text:
        top, rest = text.split(AUTO_START, 1)
        text = top + "\n<!-- -->\n" + rest.split(AUTO_END, 1)[1]
    found: list[Entry] = []
    block: list[str] = []
    for line in [*text.splitlines(), "#"]:
        starts = _START.match(line)
        if block and (starts or line.startswith(("#", "<!--"))):
            found.append(Entry("\n".join(block).rstrip()))
            block = []
        if starts or block:
            block.append(line)
    return [e for e in found if e.text]


def is_log(rel: str) -> bool:
    return rel == "Archive/MEMORY.md" or rel.startswith(("Archive/memory/", "Archive/short/", "Archive/capture-"))


def kind_of(rel: str) -> str:
    return "core" if rel in CORE else "skill" if rel.startswith("Skills/") else "know"


class Usage:
    """When each note was last found by a search, and when each AI was last here."""

    def __init__(self, path: Path):
        self.path, self.lock, self.saved = path, threading.Lock(), 0.0
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.notes = {str(k): float(v) for k, v in data["notes"].items()}
            self.agents = {str(k): float(v) for k, v in data["agents"].items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.notes, self.agents = {}, {}

    def saw(self, ids: list[str], agent: str = "") -> None:
        now = time.time()
        with self.lock:
            self.notes.update(dict.fromkeys(ids, now))
            if agent:
                self.agents[agent] = now
            if now - self.saved > 20:
                self._save()

    def flush(self) -> None:
        with self.lock:
            self._save()

    def _save(self) -> None:
        self.saved = time.time()
        for name, most in (("notes", 20_000), ("agents", 50)):
            data = getattr(self, name)
            if len(data) > most:
                setattr(self, name, dict(sorted(data.items(), key=lambda kv: -kv[1])[:most]))
        try:
            atomic_write_text(self.path, json.dumps({"notes": self.notes, "agents": self.agents}))
        except OSError as exc:      # a full disk must not stop a search
            print(f"⚠️  usage.json: {exc}")


class Screen:
    def __init__(self, engine: Any, list_files: Callable[[Path], list[Path]], namespace: Callable[[str], str],
                 private: Callable[[], set[str]], tokens: Callable[[str], list[str]]):
        self.engine, self.vault = engine, Path(engine.vault)
        self.list_files, self.namespace, self.private, self.tokens = list_files, namespace, private, tokens
        self.runtime = self.vault.parent / ".omniscience"
        self.trash = self.runtime / "trash"
        self.usage = Usage(self.runtime / "usage.json")
        self._cache: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
        self._lock = threading.Lock()
        self._index_lock = threading.Lock()

    # ── Reading ────────────────────────────────────────────────────────────────
    def _read(self, path: Path, rel: str) -> dict[str, Any] | None:
        """What the screen needs to know about one file, read again only when it changes."""
        try:
            stat = path.stat()
            key = (stat.st_mtime_ns, stat.st_size)
            if (old := self._cache.get(rel)) and old[0] == key:
                return old[1]
            if stat.st_size > MAX_NOTE:
                return None
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return None
        info: dict[str, Any] = {"rel": rel, "saved": stat.st_mtime}
        if is_log(rel):
            info["entries"] = entries_of(text)
        else:
            front = _FRONT.match(text)
            head = re.search(r"^# +(.+)$", text, re.M)
            name = path.parent.name if path.name == "SKILL.md" else path.stem
            title = CORE.get(rel) or (_plain(head[1]) if head and path.name != "SKILL.md" else "")
            named = _day_in(path.name) or (_day_in(front.group()) if front else None)
            born = getattr(stat, "st_birthtime", stat.st_mtime)
            if named and named <= date.today():
                born = min(born, _epoch(named.isoformat()))
            info |= {"title": _cut(title or re.sub(r"[-_]+", " ", name).strip().capitalize(), 60),
                     "text": _cut(_plain(_FRONT.sub("", text)[:3000]), 240), "born": min(born, stat.st_mtime),
                     "links": {(m[1] or m[2]).strip().removesuffix(".md").rsplit("/", 1)[-1].lower()
                               for m in _WIKI.finditer(text)}}
        self._cache[rel] = (key, info)
        return info

    def files(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            private, found = self.private(), {}
            for path in self.list_files(self.vault):
                rel = path.relative_to(self.vault).as_posix()
                if rel in HIDDEN or rel.startswith("Cache/") or self.namespace(rel) in private:
                    continue
                if info := self._read(path, rel):
                    found[rel] = info
            for gone in self._cache.keys() - found.keys():
                del self._cache[gone]
            return found

    @staticmethod
    def entry_id(rel: str, entry: Entry) -> str:
        return f"{rel}#{_hash(entry.raw)}"

    def _entry_row(self, rel: str, e: Entry) -> dict[str, Any]:
        id_ = self.entry_id(rel, e)
        text = _plain(e.text) or e.text
        return {"id": id_, "title": _cut(re.split(r"(?<=[.:;!?])\s|, ", text, maxsplit=1)[0].rstrip(".,:;"), 34), "kind": "mem",
                "born": e.when, "used": max(e.when, self.usage.notes.get(id_, 0)), "by": e.by, "text": _cut(text, 600),
                "links": []}

    def rows(self) -> list[dict[str, Any]]:
        out = []
        for rel, info in self.files().items():
            if "entries" in info:
                out += [self._entry_row(rel, e) for e in info["entries"]]
            else:
                out.append({"id": rel, "title": info["title"], "kind": kind_of(rel), "born": info["born"],
                            "used": max(info["saved"], self.usage.notes.get(rel, 0)), "by": "",
                            "text": info["text"], "links": info["links"]})
        return out

    def map(self) -> dict[str, Any]:
        rows = self.rows()
        rows.sort(key=lambda r: -r["used"])
        shown: list[dict[str, Any]] = []
        for kind, most in SHOWN.items():
            mine = [r for r in rows if r["kind"] == kind]
            if len(mine) > most:      # mostly the newest, plus a few from each age, so the map shows all of it
                fresh = most * 2 // 3
                rest, few = mine[fresh:], most - fresh
                mine = mine[:fresh] + [rest[i * (len(rest) - 1) // max(few - 1, 1)] for i in range(few)]
            shown += mine
        names: dict[str, str] = {}
        for r in shown:
            if r["kind"] != "mem":
                names.setdefault(Path(r["id"]).stem.lower(), r["id"])
                names.setdefault(r["title"].lower(), r["id"])
        titles = [(re.compile(rf"(?<!\w){re.escape(t)}(?!\w)"), id_) for t, id_ in names.items() if len(t) > 3]
        nodes = []
        for r in shown:
            if r["kind"] == "mem":
                text = r["text"].lower()
                links = {id_ for pattern, id_ in titles if pattern.search(text)}
            else:
                links = {names[name] for name in r["links"] if name in names}
            nodes.append({**r, "links": sorted(links - {r["id"]})})
        counts = {k: sum(r["kind"] == k for r in rows) for k in SHOWN}
        learned = sorted((r for r in rows if r["kind"] == "mem"), key=lambda r: -r["born"])[:60]
        return {"now": time.time(), "total": len(rows), "counts": counts, "nodes": nodes,
                "learned": [{**r, "links": []} for r in learned],
                "all": [[r["id"], r["title"], r["kind"], round(r["used"])] for r in rows],
                "births": sorted(round(r["born"]) for r in rows), "handoff": self.handoff(),
                "agents": sorted(([name, seen] for name, seen in self.usage.agents.items()), key=lambda a: -a[1])[:5],
                "obsidian": (self.vault / ".obsidian").is_dir()}

    def handoff(self) -> dict[str, Any]:
        data = read_handoff(self.vault)
        summary = _plain(data["summary"])
        if summary == "Write the latest durable handoff summary here.":
            return {"summary": "", "next": [], "by": "", "when": 0}
        steps = []
        for raw in data["next_actions"]:
            if raw in ("No next actions set.", "Add the next actions here."):
                continue
            done = raw.lower().startswith("[x] ")
            text = raw[4:] if raw[:4].lower() in ("[x] ", "[ ] ") else raw
            steps.append({"text": text, "show": _plain(text) or text, "done": done})
        when = str(data["metadata"].get("last_verified", ""))
        return {"summary": summary, "next": steps, "by": str(data["metadata"].get("updated_by", "")),
                "when": _epoch(when[:10], when[10:]) if when else 0}

    def _find(self, id_: str) -> tuple[str, dict[str, Any], Entry | None]:
        """Only ids the screen itself lists exist, so a made-up path leads nowhere."""
        rel, _, mark = id_.partition("#")
        info = self.files().get(rel)
        if info is None or (("entries" in info) != bool(mark)):
            raise HTTPException(404, "That note is not in the vault any more.")
        if not mark:
            return rel, info, None
        for entry in info["entries"]:
            if _hash(entry.raw) == mark:
                return rel, info, entry
        raise HTTPException(404, "That memory changed or was removed since this page loaded.")

    def _own(self, rel: str) -> bool:
        return (self.vault / rel).resolve().is_relative_to(self.vault.resolve())

    def note(self, id_: str) -> dict[str, Any]:
        rel, info, entry = self._find(id_)
        path = self.vault / rel
        own = self._own(rel)
        base = {"id": id_, "file": rel, "path": str(path), "edit": own, "forget": own and rel not in CORE}
        if entry:
            return base | self._entry_row(rel, entry) | {"text": entry.text, "version": _hash(entry.raw)}
        text = path.read_text(encoding="utf-8", errors="ignore")
        return base | {"title": info["title"], "kind": kind_of(rel), "born": info["born"], "by": "", "links": [],
                       "used": max(info["saved"], self.usage.notes.get(rel, 0)),
                       "text": _FRONT.sub("", text).strip(), "version": _hash(text)}

    # ── Asking ─────────────────────────────────────────────────────────────────
    def _overlap(self, words: set[str], text: str) -> int:
        have = set(self.tokens(text))
        return len(words & have)

    def _entry_in(self, rel: str, chunk: str, words: set[str]) -> Entry | None:
        """The memory a search result is about: a result covers several lines of a log."""
        info = self.files_cached(rel)
        flat = " ".join(chunk.split())
        near = [e for e in (info or {}).get("entries", []) if " ".join(e.text.split())[:80] in flat]
        return max(near, key=lambda e: (self._overlap(words, e.text), e.when), default=None)

    def files_cached(self, rel: str) -> dict[str, Any] | None:
        return self._read(self.vault / rel, rel) if self.namespace(rel) not in self.private() else None

    def found(self, results: list[dict[str, Any]], query: str, agent: str = "") -> list[tuple[str, dict[str, Any]]]:
        """Turn search results into note ids and remember that they were used."""
        words, out = set(self.tokens(query)), []
        with self._lock:
            for r in results:
                rel = str(r.get("path") or "")
                if not rel or rel in HIDDEN:
                    continue
                if is_log(rel):
                    entry = self._entry_in(rel, str(r.get("text", "")), words)
                    if entry:
                        out.append((self.entry_id(rel, entry), r))
                else:
                    out.append((rel, r))
        self.usage.saw([id_ for id_, _ in out], agent)
        return out

    def _passage(self, chunk: str, words: set[str]) -> str:
        """The part of a result that answers, not its whole section."""
        parts = [p for p in (_plain(x) for x in re.split(r"\n\s*\n|\n(?=\s*(?:[-*+]|\d+\.) )", _FRONT.sub("", chunk))) if p]
        if not parts:
            return _cut(_plain(chunk) or chunk.strip(), 300)
        best = max(range(len(parts)), key=lambda i: (self._overlap(words, parts[i]), -i))
        text = parts[best]
        while len(text) < 140 and best + 1 < len(parts):
            best += 1
            text = f"{text} {parts[best]}"
        return _cut(text, 320)

    def _covers(self, words: set[str], text: str) -> float:
        """Share of the question's real words found in a text ("decide" also finds "decided")."""
        have = {t[:5] for t in self.tokens(text)}
        return sum(w[:5] in have for w in words) / len(words) if words else 0.0

    def _plain_match(self, query: str, answers: list[dict[str, Any]]) -> None:
        """Search ranks whole sections of a log. When one memory holds more of the question's
        words than anything it found, that memory goes first."""
        words = {t for t in self.tokens(query) if len(t) > 2 and t not in _SMALL}
        logs = [(rel, e) for rel, info in self.files().items() if "entries" in info for e in info["entries"]]
        rel, entry = max(logs, key=lambda x: (self._covers(words, x[1].text), x[1].when), default=("", None))
        if entry is None or len(words) < 2:
            return
        share = self._covers(words, entry.text)
        if share >= 0.6 and share > max((self._covers(words, f"{a['title']} {a['text']}") for a in answers), default=0):
            answers.insert(0, self._entry_row(rel, entry))
            del answers[3:]

    def ask(self, query: str) -> dict[str, Any]:
        payload = self.engine.search_with_grounding(query=query, top_k=10)
        words, seen, answers = set(self.tokens(query)), set(), []
        for id_, r in self.found(payload["results"], query):
            if id_ in seen or len(answers) == 3:
                continue
            seen.add(id_)
            try:
                rel, info, entry = self._find(id_)
            except HTTPException:
                continue
            if entry:
                answers.append(self._entry_row(rel, entry))
            else:
                answers.append({"id": id_, "title": info["title"], "kind": kind_of(rel), "by": "", "links": [],
                                "born": info["born"], "used": time.time(), "text": self._passage(str(r["text"]), words)})
        self._plain_match(query, answers)
        return {"answers": answers, "sure": payload["grounding"].get("verdict") == "grounded"}

    # ── Changing ───────────────────────────────────────────────────────────────
    def _keep(self, action: str, rel: str, **more: Any) -> str:
        token = datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(4)
        folder = self.trash / token
        folder.mkdir(parents=True)
        (folder / "info.json").write_text(json.dumps({"action": action, "file": rel, **more}, ensure_ascii=False),
                                          encoding="utf-8")
        return token

    def _after(self, rel: str) -> None:
        """Search must know at once; a long file can take a few seconds, so not while the page waits."""
        if rel.startswith("Archive/memory/"):
            self._refresh_index_page()

        def work() -> None:
            with self._index_lock:
                try:
                    path = self.vault / rel
                    self.engine.index_file(path, quiet=True) if path.exists() else self.engine.remove_file(rel)
                except Exception as exc:      # the watcher and the hourly pass will try again
                    print(f"⚠️  {rel}: {exc}")

        threading.Thread(target=work, daemon=True).start()

    def _refresh_index_page(self) -> None:
        """MEMORY.md repeats the newest entries; a forgotten one must not stay there."""
        page = self.vault / "Archive/MEMORY.md"
        if not page.exists():
            return
        with file_lock(page):
            text = page.read_text(encoding="utf-8")
            if AUTO_START in text and AUTO_END in text:
                top, rest = text.split(AUTO_START, 1)
                tail = rest.split(AUTO_END, 1)[1]
                atomic_write_text(page, f"{top}{AUTO_START}\n\n{build_auto(page.parent / 'memory')}\n\n{AUTO_END}{tail}")

    def _swap(self, rel: str, old: str, new: str, missing: str) -> str:
        """Replace one entry in a log; returns the entry that followed it. "" removes it."""
        path = self.vault / rel
        with file_lock(path):
            text = path.read_text(encoding="utf-8")
            found = re.search(rf"^{re.escape(old)}[ \t]*$", text, re.M)
            if not found:
                raise HTTPException(409, missing)
            before, after = text[:found.start()], text[found.end():]
            atomic_write_text(path, before + (new + after if new else after.removeprefix("\n")))
        return next((e.raw for e in entries_of(after)), "")

    def _writable(self, rel: str) -> None:
        if not self._own(rel):
            raise HTTPException(403, "This note is a link to a file outside the vault. Change it there.")

    def correct(self, id_: str, text: str, version: str) -> dict[str, Any]:
        rel, _, entry = self._find(id_)
        self._writable(rel)
        if entry:
            new = entry.rewritten(text)
            self._swap(rel, entry.raw, new, "That memory changed since this page loaded.")
            undo = self._keep("correct", rel, old=entry.raw, new=new)
            self._after(rel)
            return {"id": self.entry_id(rel, Entry(new)), "undo": undo}
        path = self.vault / rel
        with file_lock(path):
            old = path.read_text(encoding="utf-8")
            if _hash(old) != version:
                raise HTTPException(409, "This note changed since you opened it. Open it again to see the new text.")
            front = _FRONT.match(old)
            new = (front.group() if front else "") + text.strip() + "\n"
            undo = self._keep("correct", rel, after=_hash(new))
            shutil.copy2(path, self.trash / undo / "note.md")
            atomic_write_text(path, new)
        self._after(rel)
        return {"id": rel, "undo": undo}

    def forget(self, id_: str) -> dict[str, Any]:
        rel, _, entry = self._find(id_)
        self._writable(rel)
        if entry:
            follows = self._swap(rel, entry.raw, "", "That memory changed since this page loaded.")
            undo = self._keep("forget", rel, old=entry.raw, before=follows)
        else:
            if rel in CORE:
                raise HTTPException(403, "Every AI loads this note first. Correct it instead of removing it.")
            undo = self._keep("forget", rel)
            shutil.move(self.vault / rel, self.trash / undo / "note.md")
        self._after(rel)
        return {"undo": undo}

    def undo(self, token: str) -> dict[str, Any]:
        if not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{8}", token) or not (self.trash / token / "info.json").is_file():
            raise HTTPException(404, "Nothing to undo.")
        folder = self.trash / token
        info = json.loads((folder / "info.json").read_text(encoding="utf-8"))
        rel, path, busy = info["file"], self.vault / info["file"], "The note changed again, so this cannot be undone here."
        if "old" in info and info["action"] == "correct":
            self._swap(rel, info["new"], info["old"], busy)
        elif "old" in info:
            with file_lock(path):
                text = path.read_text(encoding="utf-8") if path.exists() else ""
                follows = info["before"]
                at = text.find("\n" + follows) + 1 if follows else 0
                if follows and text.startswith(follows):
                    text = info["old"] + "\n" + text
                elif at:
                    text = text[:at] + info["old"] + "\n" + text[at:]
                else:
                    text += ("" if not text or text.endswith("\n") else "\n") + info["old"] + "\n"
                atomic_write_text(path, text)
        elif info["action"] == "forget":
            if path.exists():
                raise HTTPException(409, "A new note with that name exists. The old one is in .omniscience/trash.")
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(folder / "note.md", path)
        else:
            with file_lock(path):
                if not path.exists() or _hash(path.read_text(encoding="utf-8")) != info["after"]:
                    raise HTTPException(409, busy)
                atomic_write_text(path, (folder / "note.md").read_text(encoding="utf-8"))
        shutil.rmtree(folder)
        self._after(rel)
        return {"status": "ok"}

    def remember(self, text: str) -> dict[str, Any]:
        text = " ".join(text.split())
        if already_saved(text, MemoryTier.LONG_TERM, self.vault):
            raise HTTPException(409, "That is already in your memory.")
        path = write_to_tier(text, MemoryTier.LONG_TERM, self.vault, category="note", source="you")
        rel = path.relative_to(self.vault).as_posix()
        self._after(rel)
        entry = [e for e in entries_of(path.read_text(encoding="utf-8")) if e.text == text][-1]
        return {"id": self.entry_id(rel, entry)}

    def step(self, text: str, done: bool) -> dict[str, Any]:
        """Tick a next step in the handoff: every AI reads "[x]" as done."""
        path = self.vault / SESSION_HANDOFF_PATH
        with file_lock(path):
            lines = path.read_text(encoding="utf-8").split("\n")
            for i, line in enumerate(lines):
                found = re.fullmatch(r"(\s*- )(?:\[[ xX]\] )?(.*?)\s*", line)
                if found and found[2] == text:
                    lines[i] = found[1] + ("[x] " if done else "") + found[2]
                    atomic_write_text(path, "\n".join(lines))
                    self._after(SESSION_HANDOFF_PATH)
                    return {"status": "ok"}
        raise HTTPException(409, "The handoff changed since this page loaded.")


class Question(BaseModel):
    query: str = Field(min_length=1, max_length=2000)


class Correction(BaseModel):
    id: str
    text: str = Field(min_length=1, max_length=MAX_NOTE, pattern=r"\S")
    version: str = ""


class Target(BaseModel):
    id: str


class Undo(BaseModel):
    undo: str


class Fact(BaseModel):
    text: str = Field(min_length=1, max_length=4000, pattern=r"\S")


class Step(BaseModel):
    text: str
    done: bool


def add_screen(app: FastAPI, screen: Screen, require_role: Callable[[str, str | None], None]) -> None:
    """The page itself is public: it holds no data. Everything under /app/api asks for the key, if there is one."""
    key = Header(default=None, alias="Authorization")

    @app.get("/", include_in_schema=False)
    def home():
        return RedirectResponse("/app")

    @app.get("/app", include_in_schema=False)
    def page():
        return FileResponse(PAGE / "index.html", media_type="text/html", headers=SAFE)

    @app.get("/app/sw.js", include_in_schema=False)
    def worker():
        return FileResponse(PAGE / "sw.js", media_type="text/javascript", headers=SAFE | {"Service-Worker-Allowed": "/app"})

    @app.get("/app/{name}", include_in_schema=False)
    def asset(name: str):
        if name not in FILES:
            raise HTTPException(404)
        return FileResponse(PAGE / name, media_type=FILES[name], headers=SAFE)

    @app.get("/app/api/map")
    def map_(authorization: str | None = key):
        require_role("read", authorization)
        return JSONResponse(screen.map())

    @app.get("/app/api/note")
    def note(id: str, authorization: str | None = key):
        require_role("read", authorization)
        return JSONResponse(screen.note(id))

    @app.post("/app/api/seen")
    def seen(authorization: str | None = key, name: str = Header(default="", alias="X-Agent-Name")):
        require_role("read", authorization)
        name = re.sub(r"[^\w .-]", "", name)[:40].strip()
        if name:
            screen.usage.saw([], name)
        return {"ok": bool(name)}

    @app.post("/app/api/ask")
    def ask(req: Question, authorization: str | None = key):
        require_role("read", authorization)
        return JSONResponse(screen.ask(req.query))

    @app.post("/app/api/correct")
    def correct(req: Correction, authorization: str | None = key):
        require_role("write", authorization)
        return JSONResponse(screen.correct(req.id, req.text, req.version))

    @app.post("/app/api/forget")
    def forget(req: Target, authorization: str | None = key):
        require_role("write", authorization)
        return JSONResponse(screen.forget(req.id))

    @app.post("/app/api/undo")
    def undo(req: Undo, authorization: str | None = key):
        require_role("write", authorization)
        return JSONResponse(screen.undo(req.undo))

    @app.post("/app/api/remember")
    def remember(req: Fact, authorization: str | None = key):
        require_role("write", authorization)
        return JSONResponse(screen.remember(req.text))

    @app.post("/app/api/step")
    def step(req: Step, authorization: str | None = key):
        require_role("write", authorization)
        return JSONResponse(screen.step(req.text, req.done))
