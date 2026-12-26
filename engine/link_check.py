"""Find links in the living notes that point to nothing.

    python engine/link_check.py [VAULT]

Checks [[wikilinks]] and relative [text](path) links. Skips generated files, history,
imported chats, other AIs' working files and skill bundles, whose links are not ours to fix.
"""
from __future__ import annotations

import os
import re
import sys
import urllib.parse
from pathlib import Path

SKIP = ("DASHBOARD.md", "Migration/", "Archive/", "Agents/", "Cache/", "Skills/", "Templates/", "Core/BROKEN_LINKS.md")
_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
_WIKI = re.compile(r"\[\[([^\]|#\n]+)")
_LINK = re.compile(r"\]\((<[^>]+>|[^)\s]+)\)")


def broken_links(vault: Path) -> list[tuple[str, str]]:
    names: set[str] = set()
    notes: list[str] = []
    for root, dirs, files in os.walk(vault):  # does not follow links into project repos
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "node_modules"]
        for f in files:
            names.add(f.lower())
            rel = (Path(root) / f).relative_to(vault).as_posix()
            if f.endswith(".md") and not rel.startswith(SKIP):
                notes.append(rel)
    bad: list[tuple[str, str]] = []
    for rel in sorted(notes):
        text = _CODE.sub("", (vault / rel).read_text(encoding="utf-8", errors="replace"))
        for m in _WIKI.finditer(text):
            name = m[1].strip().rstrip("\\").rsplit("/", 1)[-1].lower()
            if not {name, f"{name}.md", f"{name}.canvas"} & names:
                bad.append((rel, m[1].strip()))
        for m in _LINK.finditer(text):
            target = m[1].strip("<>")
            if re.match(r"^[a-zA-Z][\w+.-]*:", target) or target[:1] in "#/~":
                continue
            if not (vault / rel).parent.joinpath(urllib.parse.unquote(target.split("#")[0])).exists():
                bad.append((rel, target))
    return bad


def write_report(vault: Path) -> int:
    """Core/BROKEN_LINKS.md exists only while there is something to fix."""
    report = vault / "Core" / "BROKEN_LINKS.md"
    bad = broken_links(vault)
    if bad:
        lines = ["# Broken links", "", "Written by the nightly job; removed when all links resolve.", ""]
        report.write_text("\n".join(lines + [f"- `{f}` → `{t}`" for f, t in bad]) + "\n", encoding="utf-8")
    elif report.exists():
        report.unlink()
    return len(bad)


if __name__ == "__main__":
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "vault"
    found = broken_links(root)
    for note, target in found:
        print(f"{note}: {target}")
    print(f"{len(found)} broken")
    sys.exit(1 if found else 0)
