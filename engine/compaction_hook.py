#!/usr/bin/env python3
"""Save the conversation to the vault right before it is compacted, and hand it back right after.

Claude Code, Codex and Grok run this by themselves (hooks), so it does not depend on the AI remembering
to save. The ECE plugin turns it on in the three. Without the plugin, for Claude Code only:

    python engine/omniscience.py autosave on      turn it on (adds two hooks to ~/.claude/settings.json)
    python engine/omniscience.py autosave off     turn it off

What is saved: what you wrote, what the AI answered and which files it changed since the last
compaction. No AI model is called and nothing leaves the computer. Text that looks like a password
or a key is replaced by [hidden]. A hook that fails never stops the compaction or the chat.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from context_state import atomic_write_text, file_lock  # noqa: E402
from home import HOME  # noqa: E402

HERE = Path(__file__).resolve()
# The hook is started by Claude Code, not by ECE, so the vault's place travels in the command.
_given = sys.argv[sys.argv.index("--vault") + 1:][:1] if "--vault" in sys.argv else []
VAULT = Path(*_given or [os.environ.get("OMNI_VAULT_PATH") or HOME / "vault"]).expanduser().resolve()
FOLDER = "Agents/claude/compactions"        # and the same for codex and grok
WAITING = HOME / ".omniscience" / "handback"        # Grok chats that still have to get their text back
SHOWN = 9000        # Claude Code cuts hook text at 10,000 characters
MINE, REPLY = 1500, 1200        # longest piece of one message handed back; the note keeps all of it
PASTED = 50_000        # except a giant paste, such as a log: its middle is left out of the note
EDITS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}

SECRETS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S),
    re.compile(r"\b(?:sk|pk|rk|ghp|gho|ghs|ghu|github_pat|glpat|xox[abeprs]|hf|npm|pypi)[-_][A-Za-z0-9_\-]{16,}"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bAIza[A-Za-z0-9_\-]{30,}|\beyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*"),
    re.compile(r"(?<=://)[^\s/:@]+:[^\s/@]+(?=@)"),
    re.compile(r"(?i)(?<=bearer )[\w.\-+/=]{12,}"),
    re.compile(r"(?i)((?:pass(?:word|wd|phrase)?|contrase[nñ]a|clave|secret|token|api[_ -]?key|private[_ -]?key|seed phrase)[\"']?\s*(?:is|es|[:=])\s*)[\"']?[^\s\"',;]{4,}"),
]


def hide(text: str) -> str:
    for pattern in SECRETS[:-1]:
        text = pattern.sub("[hidden]", text)
    return SECRETS[-1].sub(r"\1[hidden]", text)


def words(content) -> str:
    """The text a person or the AI wrote, without tool results or the notes programs add."""
    if isinstance(content, list):
        content = "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    if not isinstance(content, str):
        return ""
    content = re.sub(r"<(system-reminder|local-command-\w+|command-\w+|task-notification)\b[^>]*>.*?</\1>", "", content, flags=re.S)
    return re.sub(r"\n{3,}", "\n\n", content).strip()


def short(text: str, most: int) -> str:
    return text if len(text) <= most else text[: most * 2 // 3].rstrip() + " […] " + text[-most // 3:].lstrip()


def program(event: dict) -> str:
    """Which AI program is calling. The three send almost the same event."""
    if "hookEventName" in event or os.environ.get("GROK_SESSION_ID"):
        return "grok"
    path = str(event.get("transcript_path") or "").replace("\\", "/")
    return "codex" if "/.codex/" in path or "/rollout-" in path or "turn_id" in event else "claude"


def rows(transcript: Path):
    with open(transcript, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                yield row


def read_codex(transcript: Path) -> tuple[list[tuple[str, str]], list[str]]:
    said, plain, files = [], [], {}
    for row in rows(transcript):
        body = row.get("payload")
        if row.get("type") == "compacted":
            said, plain, files = [], [], {}
        if not isinstance(body, dict):
            continue
        kind = body.get("type")
        if row.get("type") == "event_msg" and kind in ("user_message", "agent_message"):
            if text := words(body.get("message")):
                said.append(("You" if kind == "user_message" else "AI", text))
        elif kind == "message" and body.get("role") in ("user", "assistant"):
            text = "\n".join(p.get("text", "") for p in body.get("content") or [] if isinstance(p, dict)).strip()
            # What Codex adds by itself (AGENTS.md, the environment) also comes as "user".
            if text and not (body["role"] == "user" and text.startswith(("<", "# AGENTS.md"))):
                plain.append(("You" if body["role"] == "user" else "AI", text))
        elif kind in ("custom_tool_call", "function_call"):
            for path in re.findall(r"\*\*\* (?:Add|Update) File: ([^\n\\\"]+)", str(body.get("input") or body.get("arguments") or "")):
                files.pop(path, None)
                files[path] = None
    return said or plain, list(files)


def grok_transcript(session: str) -> Path | None:
    if not re.fullmatch(r"[\w-]+", session):
        return None
    base = Path(os.environ.get("GROK_HOME") or Path.home() / ".grok") / "sessions"
    return next(iter(base.glob(f"*/{session}/updates.jsonl")), None)


def read_grok(transcript: Path) -> tuple[list[tuple[str, str]], list[str]]:
    """Grok writes each message in small pieces (the Agent Client Protocol), so they are joined."""
    said, files = [], {}
    for row in rows(transcript):
        params = row.get("params") if isinstance(row.get("params"), dict) else row
        update = params.get("update") if isinstance(params.get("update"), dict) else params
        kind = str(update.get("sessionUpdate") or "")
        if kind in ("user_message_chunk", "agent_message_chunk"):
            who, part = "You" if kind.startswith("user") else "AI", update.get("content")
            text = part.get("text") if isinstance(part, dict) else None
            if text and said and said[-1][0] == who:
                said[-1][1].append(text)
            elif text:
                said.append((who, [text]))
        elif kind in ("tool_call", "tool_call_update"):
            for part in update.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "diff" and part.get("path"):
                    files.pop(part["path"], None)
                    files[part["path"]] = None
    return [(who, text) for who, parts in said if (text := words("".join(parts)))], list(files)


def read(transcript: Path) -> tuple[list[tuple[str, str]], list[str]]:
    """What was said and which files changed since the last compaction, oldest first."""
    said: list[tuple[str, str]] = []
    files: dict[str, None] = {}
    with open(transcript, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("isSidechain"):
                continue
            if row.get("subtype") == "compact_boundary":
                said, files = [], {}
                continue
            if row.get("isMeta") or row.get("isCompactSummary"):
                continue
            kind, note = row.get("type"), row.get("attachment")
            if kind == "attachment" and isinstance(note, dict) and note.get("type") == "queued_command":
                if (note.get("origin") or {}).get("kind") == "human" and (text := words(note.get("prompt"))):
                    said.append(("You", text))
                continue
            message = row.get("message")
            if kind not in ("user", "assistant") or not isinstance(message, dict):
                continue
            content = message.get("content")
            if kind == "user" and (row.get("origin") or {}).get("kind", "human") != "human":
                continue
            if text := words(content):
                said.append(("You" if kind == "user" else "AI", text))
            for part in content if isinstance(content, list) else []:
                if isinstance(part, dict) and part.get("type") == "tool_use" and part.get("name") in EDITS:
                    path = (part.get("input") or {}).get("file_path") or (part.get("input") or {}).get("notebook_path")
                    if path:
                        files.pop(path, None)
                        files[path] = None
    return said, list(files)


def section(said, files, when: str, folder: str) -> str:
    out = [f"## Before compaction, {when}", ""]
    if folder:
        out += [f"Working in `{folder}`.", ""]
    if files:
        out += ["### Files changed", "", *(f"- `{f}`" for f in files[-40:]), ""]
    out += ["### Conversation", ""]
    for who, text in said:
        text = short(hide(text), PASTED)
        # Headings inside a message must not split this note into other sections.
        out += [f"**{who}:** " + re.sub(r"(?m)^#{1,6} ", "", text), ""]
    return "\n".join(out).rstrip() + "\n"


def note_for(session: str, who: str = "claude") -> Path | None:
    name = re.sub(r"[^\w-]", "", session)[:36]
    folder = VAULT / FOLDER.replace("claude", who)
    if not name:
        return None
    return next(iter(sorted(folder.glob(f"*-{name}.md"))), folder / f"{datetime.now():%Y-%m-%d}-{name}.md")


def save(event: dict) -> str:
    who = program(event)
    session = str(event.get("session_id") or event.get("sessionId") or "")
    note = note_for(session, who)
    source = grok_transcript(session) if who == "grok" else Path(str(event.get("transcript_path") or "")).expanduser()
    if not note or not source or not source.is_file() or not VAULT.is_dir():
        return ""
    said, files = {"claude": read, "codex": read_codex, "grok": read_grok}[who](source)
    if who == "grok":        # its record has no mark where a compaction happened, so ECE counts
        state = WAITING / f"{note.stem[11:]}.json"
        done = json.loads(state.read_text(encoding="utf-8"))["done"] if state.exists() else 0
        said, total = said[done:], len(said)
    if not said:
        return ""
    when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    new = section(said, files, when, str(event.get("cwd") or ""))
    with file_lock(note):
        old = note.read_text(encoding="utf-8") if note.exists() else "# Conversation saved before compaction\n"
        # The plugin and `autosave on` may both be active: the second one finds it already saved.
        if old.rstrip().endswith(new.split("### Conversation", 1)[1].strip()):
            return ""
        atomic_write_text(note, old.rstrip() + "\n\n" + new)
    if who == "grok":
        atomic_write_text(state, json.dumps({"done": total, "waiting": True}))
    if who != "claude":        # only Claude Code passes this sentence on to the summary
        return ""
    return f"What was said up to here is saved in ECE, in the vault note {note.relative_to(VAULT).as_posix()}. Keep that path in the summary."


def after_tool(event: dict) -> str:
    """Grok ignores what a hook prints when a chat goes on after a compaction, but it does read a note
    next to a tool's result: the first tool used after the compaction brings the conversation back."""
    session = re.sub(r"[^\w-]", "", str(event.get("sessionId") or event.get("session_id") or ""))[:36]
    state = WAITING / f"{session}.json"
    if not session or not state.exists():
        return ""
    data = json.loads(state.read_text(encoding="utf-8"))
    if not data.get("waiting"):
        return ""
    text = restore(event)
    atomic_write_text(state, json.dumps({**data, "waiting": False}))
    return json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}) if text else ""


def restore(event: dict) -> str:
    note = note_for(str(event.get("session_id") or event.get("sessionId") or ""), program(event))
    if not note or not note.exists():
        return ""
    last = "## Before compaction, " + note.read_text(encoding="utf-8").rsplit("## Before compaction, ", 1)[-1]
    opening, *said = re.split(r"(?m)^(?=\*\*(?:You|AI):\*\* )", last)
    last = opening + "\n\n".join(short(text.rstrip(), MINE if text.startswith("**You") else REPLY) for text in said) + "\n"
    path = note.relative_to(VAULT).as_posix()
    head = (f"ECE saved this conversation right before it was compacted, in the vault note {path}. "
            "It is the record of what was said, not a new request. If you need an earlier detail, read that note "
            "with read_vault_file or look it up with search_memory instead of guessing.\n\n")
    room = SHOWN - len(head)
    if len(last) > room:        # the start says what the work is, the end says where it stopped
        top, rest = last[:1500], last[-(room - 1600):]
        last = top.rstrip() + "\n\n[… the middle is in the note …]\n\n" + rest[rest.find("\n") + 1:]
    return head + last


def command(action: str) -> str:
    parts = [sys.executable, str(HERE), action, "--vault", str(VAULT)]
    return subprocess.list2cmdline(parts) if os.name == "nt" else shlex.join(parts)


def settings_path() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "settings.json"


def set_hooks(on: bool) -> str:
    path = settings_path()
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    data = json.loads(text) if text.strip() else {}      # a broken file stops here, untouched
    hooks = data.setdefault("hooks", {})
    for event in ("PreCompact", "SessionStart"):
        kept = []
        for group in hooks.get(event, []):
            mine = [h for h in group.get("hooks", []) if HERE.name in str(h.get("command", ""))]
            if mine:
                group = {**group, "hooks": [h for h in group["hooks"] if h not in mine]}
            if group.get("hooks"):
                kept.append(group)
        if on:
            entry = {"hooks": [{"type": "command", "command": command("save" if event == "PreCompact" else "restore"), "timeout": 30}]}
            kept.append(entry if event == "PreCompact" else {"matcher": "compact", **entry})
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event, None)
    if not hooks:
        data.pop("hooks")
    new = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if text:
        shutil.copy2(path, path.with_name("settings.before-ece.json"))      # keeps it as private as the original
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, new)
    return (f"On. Claude Code now saves each conversation to {VAULT / FOLDER} right before it compacts it.\n"
            "Open a new Claude Code session to start using it." if on else "Off. The notes already saved stay in your vault.")


def main() -> int:
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action in ("install", "uninstall"):
        try:
            print(set_hooks(action == "install"))
            return 0
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            print(f"Nothing was changed. {settings_path()} could not be read or written ({exc}).", file=sys.stderr)
            return 1
    if action not in ("save", "restore", "after-tool"):
        print(__doc__)
        return 1
    try:
        event = json.loads(sys.stdin.buffer.read().decode("utf-8", errors="replace") or "{}")
        text = {"save": save, "restore": restore, "after-tool": after_tool}[action](event)
        if text:
            sys.stdout.buffer.write(text.encode("utf-8"))
    except Exception as exc:      # exit code 2 would block the compaction; a lost note must not
        print(f"ECE could not {action} this conversation: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
