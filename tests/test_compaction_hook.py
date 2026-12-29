"""The save before a compaction runs without the AI, so nobody would notice if it broke."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent.parent / "engine" / "compaction_hook.py"


def say(who, text, **more):
    return {"type": who, "message": {"role": who, "content": [{"type": "text", "text": text}]}, **more}


@pytest.fixture
def run(tmp_path):
    (tmp_path / "vault").mkdir()
    env = os.environ | {"OMNI_VAULT_PATH": str(tmp_path / "vault"), "CLAUDE_CONFIG_DIR": str(tmp_path / "claude dir")}

    def go(action, rows=None, raw=None, session="abc-123"):
        if rows is not None:
            (tmp_path / "chat.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
        event = {"session_id": session, "transcript_path": str(tmp_path / "chat.jsonl"), "cwd": "/work"}
        return subprocess.run([sys.executable, str(HOOK), action], input=(raw if raw is not None else json.dumps(event)).encode(),
                              capture_output=True, env=env, timeout=30)
    go.notes = lambda: list((tmp_path / "vault").rglob("*.md"))
    go.settings = tmp_path / "claude dir" / "settings.json"
    return go


CHAT = [
    say("user", "Ana quiere inglés y español primero."),
    say("assistant", "Done, page one fits.\n# Not a heading"),
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Edit", "input": {"file_path": "/work/pdf.py"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "content": "SECRET TOOL OUTPUT"}]}},
    say("user", "<system-reminder>machine note</system-reminder>next is the title on page two"),
    say("user", "from a helper", isSidechain=True),
    say("user", "a hidden instruction", isMeta=True),
    {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "sent while it worked", "origin": {"kind": "human"}}},
]


def test_saves_and_gives_it_back(run):
    saved = run("save", CHAT)
    assert saved.returncode == 0 and b"compactions" in saved.stdout
    text = run.notes()[0].read_text(encoding="utf-8")
    for kept in ("inglés y español", "page one fits", "/work/pdf.py", "title on page two", "sent while it worked"):
        assert kept in text
    for left_out in ("SECRET TOOL OUTPUT", "machine note", "from a helper", "a hidden instruction", "\n# Not a heading"):
        assert left_out not in text
    back = run("restore").stdout.decode("utf-8")
    assert "title on page two" in back and "not a new request" in back


def test_a_second_compaction_adds_and_repeats_nothing(run):
    run("save", CHAT)
    run("save", CHAT + [{"type": "system", "subtype": "compact_boundary"}, say("user", "the summary", isCompactSummary=True), say("user", "now the index")])
    text = run.notes()[0].read_text(encoding="utf-8")
    assert len(run.notes()) == 1 and text.count("inglés y español") == 1
    assert "now the index" in text and "the summary" not in text
    back = run("restore").stdout.decode("utf-8")
    assert "now the index" in back and "inglés" not in back


def test_hides_passwords_and_keys(run):
    run("save", [say("user", "my password is hunter2222 and the key is sk-ant-" + "a1B2" * 8 + " at postgres://ana:cuchara99@db/x")])
    text = run.notes()[0].read_text(encoding="utf-8")
    assert "hunter2222" not in text and "a1B2a1B2" not in text and "cuchara99" not in text and "[hidden]" in text


def test_a_long_chat_fits_what_claude_code_accepts(run):
    run("save", [say("user", f"message {i} " + "ñandú " * 400) for i in range(80)])
    back = run("restore").stdout.decode("utf-8")
    assert len(back) < 10_000 and "message 0 " in back and "message 79 " in back


def test_the_note_keeps_long_messages_whole_and_only_the_reply_is_shortened(run):
    long = "start " + "detail " * 500 + "THE DECISION IN THE MIDDLE " + "detail " * 500 + "end"
    run("save", [say("user", long), say("assistant", long), say("user", "go on")])
    text = run.notes()[0].read_text(encoding="utf-8")
    assert text.count("THE DECISION IN THE MIDDLE") == 2 and "[…]" not in text
    back = run("restore").stdout.decode("utf-8")
    assert back.count("[…]") == 2 and "go on" in back


@pytest.mark.parametrize("raw", ["", "nonsense", "{}", "[]", '{"session_id": "../../x", "transcript_path": "/nope"}'])
def test_a_bad_call_never_blocks_the_compaction(run, raw):
    for action in ("save", "restore"):
        assert run(action, raw=raw).returncode == 0
    assert run.notes() == []


def test_install_keeps_other_settings_and_is_undone(run):
    run.settings.parent.mkdir()
    before = {"model": "x", "hooks": {"PreCompact": [{"hooks": [{"type": "command", "command": "mine.sh"}]}], "Stop": [{"hooks": []}]}}
    run.settings.write_text(json.dumps(before), encoding="utf-8")
    run.settings.chmod(0o600)
    for _ in range(2):
        assert run("install").returncode == 0
    now = json.loads(run.settings.read_text(encoding="utf-8"))
    assert now["model"] == "x" and len(now["hooks"]["PreCompact"]) == 2 and len(now["hooks"]["SessionStart"]) == 1
    assert now["hooks"]["SessionStart"][0]["matcher"] == "compact"
    if os.name != "nt":
        assert {f.stat().st_mode & 0o777 for f in run.settings.parent.glob("*.json")} == {0o600}
    run("uninstall")
    assert json.loads(run.settings.read_text(encoding="utf-8")) == before


def test_install_leaves_a_broken_settings_file_alone(run):
    run.settings.parent.mkdir()
    run.settings.write_text("{broken", encoding="utf-8")
    assert run("install").returncode == 1
    assert run.settings.read_text(encoding="utf-8") == "{broken"


def test_the_command_turns_it_on_and_it_saves(run, tmp_path):
    main = HOOK.with_name("omniscience.py")
    env = os.environ | {"OMNI_VAULT_PATH": str(tmp_path / "vault"), "CLAUDE_CONFIG_DIR": str(run.settings.parent)}
    assert subprocess.run([sys.executable, str(main), "autosave", "on"], env=env, capture_output=True, timeout=60).returncode == 0
    command = json.loads(run.settings.read_text(encoding="utf-8"))["hooks"]["PreCompact"][0]["hooks"][0]["command"]
    assert "--vault" in command
    env = {k: v for k, v in os.environ.items() if k != "OMNI_VAULT_PATH"}      # as Claude Code starts it
    (tmp_path / "chat.jsonl").write_text(json.dumps(CHAT[0]), encoding="utf-8")
    event = json.dumps({"session_id": "real", "transcript_path": str(tmp_path / "chat.jsonl")}).encode()
    done = subprocess.run(command, shell=True, input=event, capture_output=True, timeout=30, env=env)
    assert done.returncode == 0 and len(run.notes()) == 1
