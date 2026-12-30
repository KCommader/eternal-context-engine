"""The one-line install: your notes live apart from the code, and setup never touches what exists."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "engine" / "cli.py"


def ece(home, *words, **more):
    env = {k: v for k, v in os.environ.items() if not k.startswith("OMNI_")} | {"ECE_HOME": str(home)}
    return subprocess.run([sys.executable, str(CLI), *words], capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, **more)


def test_setup_creates_the_vault_and_keeps_your_notes(tmp_path):
    first = ece(tmp_path, "setup", "--no-start")
    assert first.returncode == 0, first.stderr
    user = tmp_path / "vault/Core/USER.md"
    assert user.exists() and (tmp_path / "vault/config.yaml").exists() and not list(tmp_path.rglob("*.example"))
    user.write_text("I am Ana", encoding="utf-8")
    again = ece(tmp_path, "setup", "--no-start")
    assert "nothing was changed" in again.stdout and user.read_text(encoding="utf-8") == "I am Ana"


def test_every_program_uses_the_same_folder(tmp_path):
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import omniscience, mcp_server, compaction_hook, ready_models;"
            "print(omniscience.DEFAULT_VAULT, mcp_server.VAULT_PATH, compaction_hook.VAULT, ready_models.MODELS_DIR.parent / 'vault', sep='\\n')")
    env = {k: v for k, v in os.environ.items() if not k.startswith("OMNI_")} | {"ECE_HOME": str(tmp_path)}
    out = subprocess.run([sys.executable, "-c", code, str(ROOT / "engine")], capture_output=True, text=True, env=env, timeout=60)
    assert {Path(line).resolve() for line in out.stdout.splitlines()} == {(tmp_path / "vault").resolve()}, out.stderr


def test_the_memory_server_answers(tmp_path):
    ask = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
    out = ece(tmp_path, "mcp", input=ask)        # no vault here, so no engine is started
    assert "record_handoff" in {t["name"] for t in json.loads(out.stdout.splitlines()[0])["result"]["tools"]}


def test_the_plugin_files_agree():
    plugin = ROOT / "plugins/ece"
    version = {}
    exec((ROOT / "engine/__version__.py").read_text(encoding="utf-8"), version)
    for name in (".claude-plugin", ".codex-plugin", ".grok-plugin"):
        assert json.loads((plugin / name / "plugin.json").read_text(encoding="utf-8"))["version"] == version["__version__"]
    for name in ("hooks.json", "grok.json"):
        for groups in json.loads((plugin / "hooks" / name).read_text(encoding="utf-8"))["hooks"].values():
            assert all(h["command"].startswith("ece hook ") for g in groups for h in g["hooks"])
