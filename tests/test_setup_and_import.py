"""Connecting an AI client and importing old chats, run the way a user runs them."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import omniscience

ROOT = Path(omniscience.__file__).resolve().parent.parent


def test_other_servers_and_settings_are_kept(tmp_path):
    path = tmp_path / "a" / "config.json"
    assert omniscience._add_mcp_server(path, "mcpServers", {"command": "one"})
    data = {"theme": "dark", "mcpServers": {"other": {"command": "x"}, "ece": {"command": "old"}}}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert omniscience._add_mcp_server(path, "mcpServers", {"command": "new"})
    data["mcpServers"]["ece"] = {"command": "new"}
    assert json.loads(path.read_text(encoding="utf-8")) == data
    assert json.loads((tmp_path / "a" / "config.json.before-ece").read_text(encoding="utf-8"))["mcpServers"]["ece"] == {"command": "old"}


@pytest.mark.parametrize("text", ['// my notes\n{"theme": "dark"}', "{broken", "[1, 2]", '{"mcpServers": []}'])
def test_a_file_it_cannot_read_is_left_alone(tmp_path, text):
    path = tmp_path / "settings.json"
    path.write_text(text, encoding="utf-8")
    assert not omniscience._add_mcp_server(path, "mcpServers", {"command": "new"})
    assert path.read_text(encoding="utf-8") == text and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("runtime,where,key", [
    ("cursor", ".cursor/mcp.json", "mcpServers"),
    pytest.param("zed", ".config/zed/settings.json", "context_servers", marks=pytest.mark.skipif(os.name == "nt", reason="path")),
    pytest.param("claude-desktop", ".config/Claude/claude_desktop_config.json", "mcpServers",
                 marks=pytest.mark.skipif(sys.platform != "linux", reason="path")),
])
def test_setup_writes_where_the_program_reads(tmp_path, runtime, where, key):
    done = subprocess.run([sys.executable, str(ROOT / "engine/omniscience.py"), "setup-ai", runtime],
                          env={**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}, capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    server = json.loads((tmp_path / where).read_text(encoding="utf-8"))[key]["ece"]
    assert Path(server["args"][0]).is_file() and Path(server["command"]).exists()


def test_import_history_runs_from_the_command_line(tmp_path):
    export = tmp_path / "conversations.json"
    export.write_text(json.dumps([{"uuid": "1", "name": "Garden plan", "created_at": "2026-01-02T10:00:00Z", "chat_messages": [
        {"sender": "human", "text": "Remember this: I always plant tomatoes in March because of the rain."},
        {"sender": "assistant", "text": "Noted. Tomatoes go in during March, before the rainy season starts, in the raised bed."},
        {"sender": "human", "text": "We also decided to use drip watering for the raised bed instead of the old hose, because "
         "the hose wastes water and the leaves get wet, which brings disease to the whole bed every summer."}]}]), encoding="utf-8")
    vault = tmp_path / "vault"
    vault.mkdir()
    done = subprocess.run([sys.executable, str(ROOT / "engine/omniscience.py"), "import-history", str(export),
                           "--provider", "claude", "--vault", str(vault)], capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    assert "tomatoes" in "".join(f.read_text(encoding="utf-8") for f in vault.rglob("*.md"))
