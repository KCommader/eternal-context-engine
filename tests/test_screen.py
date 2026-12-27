"""The screen can change notes, so every change must be exact, reversible and kept inside the vault."""
import json
import os
import sys
from types import SimpleNamespace

import pytest

import engine
import screen as screen_module
from memory_classifier import MemoryTier, write_to_tier
from memory_files import AUTO_END, AUTO_START

LOG = """# Long-term memory, 2026-12

- [2026-12-01T10:00:00] — decision — We use PostgreSQL.
  Files were slow.
- [2026-12-02T10:00:00 codex] — decision — We use PostgreSQL. Really.
- [2026-12-03T10:00:00 claude-code] — note — <img src=x onerror=alert(1)> stays text
"""


class FakeEngine:
    def __init__(self, vault):
        self.vault, self.indexed = vault, []

    def index_file(self, path, quiet=False):
        self.indexed.append(path)

    def remove_file(self, rel):
        self.indexed.append(rel)


@pytest.fixture
def vault(tmp_path):
    v = tmp_path / "vault"
    for folder in ("Core", "Knowledge", "Local", "Archive/memory", "Archive/short", "Skills/review"):
        (v / folder).mkdir(parents=True)
    (v / "Core/USER.md").write_text("# User\n\nCooks at home.\n", encoding="utf-8")
    (v / "Knowledge/Database.md").write_text("---\ntype: note\n---\n\n# Database\n\nTables. See [[Units]].\n", encoding="utf-8")
    (v / "Knowledge/Units.md").write_text("# Units\n\nGrams first.\n", encoding="utf-8")
    (v / "Skills/review/SKILL.md").write_text("---\nname: review\n---\n\n# Anything\n", encoding="utf-8")
    (v / "Local/secret.md").write_text("# Secret\n\nprivate\n", encoding="utf-8")
    (v / "Archive/memory/2026-12.md").write_text(LOG, encoding="utf-8")
    (v / "Archive/short/2026-12-04.md").write_text("[2026-12-04T10:00:00] [gemini] The test server is down.\n", encoding="utf-8")
    (v / "Archive/MEMORY.md").write_text(
        f"# Memory\n\n{AUTO_START}\n\n- [2026-12-03T10:00:00] — note — a copy\n\n{AUTO_END}\n\n## Inbox\n_note_\n\n", encoding="utf-8")
    return v


@pytest.fixture
def s(vault):
    return screen_module.Screen(FakeEngine(vault), engine.vault_md_files, engine.infer_namespace,
                                lambda: {"local_only"}, engine._lexical_tokens)


def rows(s):
    return {r["text"]: r for r in s.rows()}


def test_the_map_shows_notes_and_memories_but_nothing_private(s):
    m = s.map()
    assert m["counts"] == {"core": 1, "know": 2, "mem": 4, "skill": 1} and m["total"] == 8 == len(m["births"])
    assert "Secret" not in json.dumps(m) and "a copy" not in json.dumps(m)
    by = {n["title"]: n for n in m["nodes"]}
    assert by["Database"]["links"] == ["Knowledge/Units.md"] and by["Review"]["kind"] == "skill"
    assert {r["by"] for r in m["learned"]} == {"", "codex", "claude-code", "gemini"}


@pytest.mark.parametrize("n", range(4))
def test_forget_and_undo_leave_the_file_as_it_was(s, vault, n):
    memory = [r for r in s.rows() if r["kind"] == "mem"][n]
    path = vault / memory["id"].split("#")[0]
    before = path.read_text(encoding="utf-8")
    undo = s.forget(memory["id"])["undo"]
    assert memory["id"] not in {r["id"] for r in s.rows()}
    assert len([r for r in s.rows() if r["kind"] == "mem"]) == 3
    s.undo(undo)
    assert path.read_text(encoding="utf-8") == before


def test_correct_changes_one_memory_and_says_who(s, vault):
    path = vault / "Archive/memory/2026-12.md"
    first = next(r for r in s.rows() if r["text"].startswith("We use PostgreSQL. Files"))
    done = s.correct(first["id"], "We use SQLite.\n- [2026-01-01T00:00:00] a line that looks like another memory\n\n# not a heading", "")
    text = path.read_text(encoding="utf-8")
    assert "- [2026-12-01T10:00:00 you] — decision — We use SQLite." in text and "Files were slow" not in text
    assert text.count("\n- [") == 3 and "We use PostgreSQL. Really." in text
    assert s.note(done["id"])["by"] == "you"
    s.undo(done["undo"])
    assert path.read_text(encoding="utf-8") == LOG


def test_a_memory_that_starts_like_another_is_not_confused(s, vault):
    path = vault / "Archive/memory/2026-12.md"
    path.write_text("- [2026-12-02T10:00:00] — a — Blue car\n- [2026-12-02T10:00:00] — a — Blue\n", encoding="utf-8")
    s.forget(rows(s)["Blue"]["id"])
    assert path.read_text(encoding="utf-8") == "- [2026-12-02T10:00:00] — a — Blue car\n"


def test_correct_a_note_keeps_its_properties_and_refuses_old_versions(s, vault):
    path, id_ = vault / "Knowledge/Database.md", "Knowledge/Database.md"
    before, note = path.read_text(encoding="utf-8"), s.note(id_)
    assert "type: note" not in note["text"]
    undo = s.correct(id_, "# Database\n\nNew.", note["version"])["undo"]
    assert path.read_text(encoding="utf-8") == "---\ntype: note\n---\n\n# Database\n\nNew.\n"
    with pytest.raises(screen_module.HTTPException) as e:
        s.correct(id_, "too late", note["version"])
    assert e.value.status_code == 409 and "New." in path.read_text(encoding="utf-8")
    s.undo(undo)
    assert path.read_text(encoding="utf-8") == before


def test_a_forgotten_note_goes_to_the_trash_and_comes_back(s, vault):
    path = vault / "Knowledge/Units.md"
    before = path.read_text(encoding="utf-8")
    undo = s.forget("Knowledge/Units.md")["undo"]
    assert not path.exists() and list((vault.parent / ".omniscience/trash").glob("*/note.md"))
    s.undo(undo)
    assert path.read_text(encoding="utf-8") == before


def test_only_the_vault_can_be_touched(s, vault, tmp_path):
    outside = tmp_path / "project"
    outside.mkdir()
    (outside / "README.md").write_text("# Mine\n", encoding="utf-8")
    (vault / "Projects").mkdir()
    try:
        (vault / "Projects/linked").symlink_to(outside)
    except OSError:
        pytest.skip("Windows only allows links in developer mode")
    linked = "Projects/linked/README.md"
    assert s.note(linked)["edit"] is False
    for call in (lambda: s.forget(linked), lambda: s.correct(linked, "x", s.note(linked)["version"]),
                 lambda: s.forget("Core/USER.md"), lambda: s.forget("../project/README.md"), lambda: s.note("Local/secret.md"),
                 lambda: s.note("/etc/passwd"), lambda: s.undo("../../project"), lambda: s.note("Archive/memory/2026-12.md")):
        with pytest.raises(screen_module.HTTPException):
            call()
    assert (outside / "README.md").read_text(encoding="utf-8") == "# Mine\n" and (vault / "Core/USER.md").exists()


def test_remember_says_you_and_is_not_saved_twice(s, vault):
    id_ = s.remember("The shop opens\n at nine")["id"]
    assert s.note(id_)["by"] == "you" and s.note(id_)["text"] == "The shop opens at nine"
    with pytest.raises(screen_module.HTTPException):
        s.remember("The shop opens at nine")


def test_the_forgotten_copy_leaves_the_index_page_too(s, vault):
    s.forget(next(r["id"] for r in s.rows() if r["by"] == "codex"))
    page = (vault / "Archive/MEMORY.md").read_text(encoding="utf-8")
    assert "Really" not in page and "a copy" not in page and "PostgreSQL" in page and page.endswith("## Inbox\n_note_\n\n")


def test_ticking_a_next_step(s, vault):
    from context_state import read_handoff, record_handoff

    assert s.handoff()["next"] == [] and s.handoff()["summary"] == ""
    record_handoff(vault, summary="Search works.", next_actions=["Test the **export**", "Ask Ana"], source="codex")
    assert [n["show"] for n in s.handoff()["next"]] == ["Test the export", "Ask Ana"]
    s.step("Test the **export**", True)
    assert [n["done"] for n in s.handoff()["next"]] == [True, False] and read_handoff(vault)["summary"] == "Search works."
    s.step("Test the **export**", False)
    assert "[x]" not in (vault / "Core/SESSION_HANDOFF.md").read_text(encoding="utf-8")


def test_use_is_remembered_after_a_restart(s, vault):
    s.found([{"path": "Knowledge/Units.md", "text": "x"},
             {"path": "Archive/memory/2026-12.md", "text": LOG}], "PostgreSQL really", "claude-code")
    s.usage.flush()
    again = screen_module.Usage(vault.parent / ".omniscience/usage.json")
    assert "Knowledge/Units.md" in again.notes and "claude-code" in again.agents
    codex = next(r["id"] for r in s.rows() if r["by"] == "codex")
    assert codex in again.notes and len(again.notes) == 2


def test_a_decision_that_says_it_all_goes_first(s):
    answers = [{"id": "x", "title": "Database", "text": "Tables."}]
    s._plain_match("Did we use PostgreSQL really?", answers)
    assert answers[0]["by"] == "codex" and len(answers) == 2
    s._plain_match("What is the weather on Mars?", answers)
    assert len(answers) == 2


def test_long_term_entries_keep_working_with_a_name(vault):
    from memory_classifier import already_saved

    write_to_tier("Paint it blue", MemoryTier.LONG_TERM, vault, "choice", "Claude Code] — x")
    assert "Claude-Code-x] — choice — Paint it blue" in (vault / "Archive/MEMORY.md").read_text(encoding="utf-8")
    assert already_saved("Paint it blue", MemoryTier.LONG_TERM, vault)


# ── Through the web server, with the real engine ─────────────────────────────
@pytest.fixture(scope="module")
def client(engine_instance):
    from fastapi.testclient import TestClient

    return TestClient(engine.create_app(engine_instance), base_url="http://127.0.0.1:8765")


def test_the_page_is_served_and_cannot_run_foreign_code(client):
    page = client.get("/app")
    assert page.status_code == 200 and "script-src 'self'" in page.headers["content-security-policy"]
    for name in ("app.js", "app.css", "icon.png", "app.webmanifest", "sw.js"):
        assert client.get(f"/app/{name}").status_code == 200
    assert client.get("/app/..%2Fengine.py").status_code == 404 and client.get("/app/engine.py").status_code == 404
    assert client.get("/", follow_redirects=False).headers["location"] == "/app"


def test_ask_answers_from_the_vault_and_other_sites_cannot(client):
    answer = client.post("/app/api/ask", json={"query": "reranker scores each candidate"}).json()
    assert answer["answers"][0]["id"] == "Knowledge/search-architecture.md"
    for path, body in (("ask", {"query": "x"}), ("forget", {"id": "x"}), ("remember", {"text": "x"})):
        assert client.post(f"/app/api/{path}", json=body, headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post("/app/api/remember", json={"text": "  "}).status_code == 422


def test_with_a_key_the_data_is_closed_and_the_own_page_works_from_a_phone(engine_instance, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("OMNI_API_KEYS_READ", "reader")
    monkeypatch.setenv("OMNI_API_KEYS_WRITE", "writer")
    phone = TestClient(engine.create_app(engine_instance, "0.0.0.0"), base_url="http://192.168.1.5:8765")
    own = {"Origin": "http://192.168.1.5:8765"}
    assert phone.get("/app").status_code == 200 and phone.get("/app/api/map").status_code == 401
    assert phone.get("/app/api/map", headers=own | {"Authorization": "Bearer reader"}).status_code == 200
    assert phone.post("/app/api/forget", json={"id": "x"}, headers=own | {"Authorization": "Bearer reader"}).status_code == 403
    assert phone.post("/app/api/forget", json={"id": "x"}, headers=own | {"Authorization": "Bearer writer"}).status_code == 404
    assert phone.get("/app", headers={"Origin": "http://[bad"}).status_code == 403
    assert phone.get("/app", headers={"Origin": "https://evil.example"}).status_code == 403


def test_an_engine_with_a_key_counts_as_running(monkeypatch):
    import urllib.error
    import urllib.request

    import omniscience

    def answer(code):
        def urlopen(request, timeout):
            raise urllib.error.HTTPError("", code, "", {}, None)
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        return omniscience._health({})

    assert answer(401) and answer(404) is None


def test_any_use_of_a_connected_ai_shows_it_as_connected(client, monkeypatch):
    import asyncio

    import mcp_server

    asked = []

    class Web:
        def __init__(self, **_): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def post(self, url, headers):
            asked.append(headers["X-Agent-Name"])
            assert url.endswith("/app/api/seen")
            return client.post("/app/api/seen", headers=headers)

    async def two_calls():
        mcp_server.CLIENT.set("robot-one")
        mcp_server._connected()
        mcp_server._connected()
        await asyncio.gather(*mcp_server._TASKS)

    monkeypatch.setattr(mcp_server.httpx, "AsyncClient", Web)
    asyncio.run(two_calls())
    assert asked == ["robot-one"]
    assert "robot-one" in [name for name, _ in client.get("/app/api/map").json()["agents"]]
    assert client.post("/app/api/seen").json() == {"ok": False}


def test_a_program_that_only_loads_its_context_is_seen_while_it_waits(vault):
    """The real server as an AI program starts it: its input stays open between messages."""
    import os
    import queue
    import subprocess
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    calls = queue.Queue()

    class Engine(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.put((self.path, self.headers["X-Agent-Name"]))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    web = HTTPServer(("127.0.0.1", 0), Engine)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    server = subprocess.Popen([sys.executable, str(screen_module.PAGE.parent / "mcp_server.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                              env=os.environ | {"OMNI_ENGINE_URL": f"http://127.0.0.1:{web.server_port}", "OMNI_VAULT_PATH": str(vault)})
    try:
        for i, (method, params) in enumerate([("initialize", {"clientInfo": {"name": "codex-mcp-client"}}),
                                              ("tools/call", {"name": "freshness_report", "arguments": {}})]):
            server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n")
            server.stdin.flush()
            assert json.loads(server.stdout.readline())["id"] == i
        assert calls.get(timeout=10) == ("/app/api/seen", "codex-mcp-client")
        server.stdin.close()
        assert server.wait(timeout=10) == 0
    finally:
        server.kill()
        web.shutdown()


# ── The icon ──────────────────────────────────────────────────────────────────
def test_the_window_opens_at_once_when_the_engine_is_up(monkeypatch):
    import app_window

    seen = []
    monkeypatch.setattr(app_window, "show", seen.append)
    assert app_window.open_app(8765, lambda: True, lambda: pytest.fail("already running")) == 0
    assert seen == ["http://127.0.0.1:8765/app"]


@pytest.mark.parametrize("works", [True, False])
def test_the_window_explains_itself_while_the_engine_starts(monkeypatch, works):
    import threading
    import time
    import urllib.request

    import app_window

    up, seen, states = threading.Event(), [], []

    def browser(url):
        seen.append(url)
        if len(seen) == 1:
            def look():
                while not states or states[-1]["state"] == "starting":
                    states.append(json.loads(urllib.request.urlopen(url + "status").read()))
                    time.sleep(0.05)
            assert b"Waking up" in urllib.request.urlopen(url).read()
            threading.Thread(target=look, daemon=True).start()

    def start():
        time.sleep(0.3)
        works and up.set()
        return works, "the reason"

    monkeypatch.setattr(app_window, "show", browser)
    monkeypatch.setattr(app_window, "_taken", lambda port: False)
    assert app_window.open_app(1, up.is_set, start) == (0 if works else 1)
    assert states[0]["state"] == "starting" and states[-1]["state"] == ("ready" if works else "failed")
    assert len(seen) == (2 if works else 1) and (works or states[-1]["log"] == "the reason")


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_the_windows_icon_points_to_this_copy(monkeypatch, tmp_path):
    import subprocess

    import app_window

    link = tmp_path / "ECE.lnk"
    monkeypatch.setattr(app_window, "_places", lambda: [link])
    app_window.install(sys.executable)
    seen = subprocess.run(["powershell", "-NoProfile", "-Command",
                           "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:ECE_LINK);$s.TargetPath;$s.Arguments"],
                          env=os.environ | {"ECE_LINK": str(link)}, capture_output=True, text=True, encoding="utf-8").stdout.splitlines()
    assert "python" in seen[0].lower() and seen[1] == f'"{app_window.ENGINE / "omniscience.py"}" app'
    app_window.uninstall()
    assert not link.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Linux and Mac")
def test_the_icon_points_to_this_copy(monkeypatch, tmp_path):
    import app_window

    monkeypatch.setattr(app_window.sys, "platform", "linux")
    monkeypatch.setattr(app_window, "os", SimpleNamespace(name="posix", environ={"XDG_DATA_HOME": str(tmp_path)}))
    app_window.install("/opt/my python/bin/python")
    entry = (tmp_path / "applications/ece.desktop").read_text(encoding="utf-8")
    assert f'Exec="/opt/my python/bin/python" "{app_window.ENGINE}/omniscience.py" app' in entry
    app_window.uninstall()
    assert not (tmp_path / "applications/ece.desktop").exists()
    app_window._mac_app(tmp_path / "ECE.app", "/opt/my python/bin/python")
    import plistlib
    assert plistlib.loads((tmp_path / "ECE.app/Contents/Info.plist").read_bytes())["CFBundleExecutable"] == "ECE"
    assert "exec '/opt/my python/bin/python'" in (tmp_path / "ECE.app/Contents/MacOS/ECE").read_text(encoding="utf-8")
