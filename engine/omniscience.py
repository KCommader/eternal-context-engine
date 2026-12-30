#!/usr/bin/env python3
"""
Omniscience Thin Launcher
=========================
Small wrapper to run Omniscience Engine like an app.

Commands:
  setup            Prepare your ECE folder, start ECE and say how to connect your AIs
  start            Start background engine process
  stop             Stop background engine process
  status           Show process status
  app              Open the ECE window (starts the engine if needed)
  install-app      Put the ECE icon with your other programs
  doctor           Validate local setup
  logs             Show recent log output
  sentinel-start   Start engine sentinel in background
  sentinel-stop    Stop the sentinel
  sentinel-status  Show sentinel status
  mcp-start        Start MCP HTTP server in background (for NAS / network)
  mcp-stop         Stop the MCP HTTP server
  mcp-status       Show MCP server status
  setup-ai         Write MCP config for Claude Code, Desktop, Cursor, or Zed
  autosave         Save each Claude Code conversation right before it is compacted
  backup           Snapshot vault + index to a timestamped archive
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from home import CODE, ECE, HOME as ROOT, POINTER  # noqa: E402

ENGINE_SCRIPT = Path(__file__).resolve().with_name("engine.py")
MCP_SCRIPT = Path(__file__).resolve().with_name("mcp_server.py")
RUNTIME_DIR = ROOT / ".omniscience"
STATE_FILE = RUNTIME_DIR / "state.json"
LOG_FILE = RUNTIME_DIR / "engine.log"
MCP_STATE_FILE = RUNTIME_DIR / "mcp.json"
MCP_LOG_FILE = RUNTIME_DIR / "mcp.log"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_MCP_PORT = 8766
DEFAULT_VAULT = ROOT / "vault"


def _ensure_runtime_dir() -> None:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)


def _read_state() -> dict[str, Any] | None:
    if not STATE_FILE.exists():
        return None
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        return None
    return None


def _write_state(data: dict[str, Any]) -> None:
    _ensure_runtime_dir()
    STATE_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _remove_state() -> None:
    try:
        STATE_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def _is_process_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":      # there os.kill(pid, 0) sends Ctrl+C instead of asking
        import psutil

        return psutil.pid_exists(pid)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _wait_for_exit(pid: int, timeout_sec: float) -> bool:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if not _is_process_running(pid):
            return True
        time.sleep(0.2)
    return not _is_process_running(pid)


def _health(state: dict[str, Any]) -> dict[str, Any] | None:
    """What the engine says about itself, or None while it is not answering."""
    import urllib.error
    import urllib.request

    host = state.get("host", DEFAULT_HOST)
    headers = {"Authorization": f"Bearer {os.environ['OMNI_API_KEY']}"} if os.getenv("OMNI_API_KEY") else {}
    host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    try:
        url = f"http://{host}:{state.get('port', DEFAULT_PORT)}/health"
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=3) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:      # it is up, and asks for a key this terminal does not have
        return {"files": "unknown number of"} if exc.code in (401, 403) else None
    except (OSError, ValueError):
        return None


def _print_progress(state: dict[str, Any]) -> None:
    health = _health(state)
    if health is None:
        print("Not answering yet: it is loading (the first time it also downloads the model).")
        print("See how it goes with: omniscience.py status")
    else:
        print(f"Ready: {health.get('files', 0)} notes in the index")


def _template() -> Path:
    """The empty vault that comes with ECE."""
    packaged = CODE / "template"
    return packaged if packaged.is_dir() else CODE.parent / "vault"


def prepare_home(home: Path) -> list[str]:
    """Create what is missing in your folder. A file that exists is never touched."""
    vault, source, made = home / "vault", _template(), []
    for folder in ("Core", "Archive", "Knowledge", "Skills"):
        (vault / folder).mkdir(parents=True, exist_ok=True)
    for src in sorted(source.rglob("*")) if source.is_dir() else []:
        rel = src.relative_to(source)
        # A copy from GitHub may hold your own notes next to the template: only the template is copied.
        if not src.is_file() or (source.name == "vault" and src.suffix != ".example" and rel.as_posix() not in ("HOME.md", "config.yaml")):
            continue
        target = vault / rel.with_suffix("") if src.suffix == ".example" else vault / rel
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "xb") as fh:
                fh.write(src.read_bytes())
            made.append(target.relative_to(home).as_posix())
    return made


SERVICE = """[Unit]
Description=ECE - Eternal Context Engine
After=network.target

[Service]
Type=simple
Environment="ECE_HOME={home}"
ExecStart="{python}" "{script}" start --foreground
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
"""


def _autostart() -> str:
    unit = Path.home() / ".config/systemd/user/ece.service"
    if not shutil.which("systemctl"):
        return "Starting at login needs Linux with systemd. Open ECE with its icon, or run: ece start"
    script = str(Path(__file__).resolve())
    if unit.exists() and script not in unit.read_text(encoding="utf-8"):
        return f"{unit} belongs to another copy of ECE, so it was left as it is."
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(SERVICE.format(home=ROOT, python=sys.executable, script=script), encoding="utf-8")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
    ok = subprocess.run(["systemctl", "--user", "enable", "--now", "ece.service"], check=False).returncode == 0
    return "ECE starts by itself at every login." if ok else "systemd did not accept the service. Run: ece start"


PLUGIN = "KCommader/eternal-context-engine"
CONNECT = {
    "claude": ("Claude Code", f"claude plugin marketplace add {PLUGIN}", "claude plugin install ece@ece"),
    "codex": ("Codex", f"codex plugin marketplace add {PLUGIN}", "codex plugin add ece@ece"),
    "grok": ("Grok", f"grok plugin marketplace add {PLUGIN}", "grok plugin install ece --trust"),
}


def cmd_setup(args: argparse.Namespace) -> int:
    """First run. Safe to repeat: it only adds what is missing."""
    if args.home and Path(args.home).expanduser().resolve() != ROOT.resolve():
        home = Path(args.home).expanduser().resolve()
        POINTER.parent.mkdir(parents=True, exist_ok=True)
        POINTER.write_text(str(home) + "\n", encoding="utf-8")
        again = [sys.executable, str(Path(__file__).resolve()), "setup"]
        again += ["--no-start"] * args.no_start + ["--autostart"] * args.autostart
        return subprocess.call(again, env=os.environ | {"ECE_HOME": str(home)})
    made = prepare_home(ROOT)
    print(f"Your ECE folder: {ROOT}")
    print(f"  {len(made)} files created" if made else "  everything was already there, nothing was changed")
    if args.autostart:
        print(_autostart())
    elif not args.no_start:
        print("Starting ECE. The first time it downloads its model (579 MB).")
        if cmd_start(build_parser().parse_args(["start"])):
            return 1
    found = [value for name, value in CONNECT.items() if shutil.which(name)]
    print("\nConnect your AI:")
    for title, *commands in found or CONNECT.values():
        print(f"\n  {title}")
        for command in commands:
            print(f"    {command}")
    print("\nOpen the screen:  ece app\nTell it who you are:  " + str(ROOT / "vault/Core/USER.md"))
    return 0


def cmd_start(args: argparse.Namespace) -> int:
    state = _read_state()
    if state and _is_process_running(int(state.get("pid", 0))):
        print(f"Engine already running (pid={state['pid']})")
        print(f"Endpoint: http://{state.get('host', DEFAULT_HOST)}:{state.get('port', DEFAULT_PORT)}")
        return 0

    if state:
        _remove_state()

    if not ENGINE_SCRIPT.exists():
        print(f"Engine script not found: {ENGINE_SCRIPT}")
        return 1

    vault = Path(args.vault).resolve()
    if not vault.exists():
        print(f"Vault path not found: {vault}")
        return 1

    with socket.socket() as probe:
        probe.settimeout(1)
        if probe.connect_ex(("127.0.0.1" if args.host == "0.0.0.0" else args.host, args.port)) == 0:
            print(f"Port {args.port} is in use by another program, perhaps another copy of ECE. Nothing was started.")
            print("Close it, or choose another port: start --port 8775")
            return 1

    # Apply vault/config.yaml before spawning — the subprocess inherits these
    # env vars, so OMNI_* constants in engine.py pick them up at import time.
    try:
        sys.path.insert(0, str(ENGINE_SCRIPT.parent))
        from config import apply_yaml_config
        apply_yaml_config(vault)
    except Exception:
        pass  # YAML config is optional — fall through to env vars / defaults

    # Lets Linux take unused memory back; without these the engine keeps several hundred MB more.
    os.environ.setdefault("MALLOC_ARENA_MAX", "2")
    os.environ.setdefault("ARROW_DEFAULT_MEMORY_POOL", "system")
    os.environ.setdefault("OMP_NUM_THREADS", str(min(4, os.cpu_count() or 1)))

    cmd = [
        args.python,
        "-u",  # write the log as things happen
        str(ENGINE_SCRIPT),
        "--vault",
        str(vault),
        "--watch",
        "--host",
        args.host,
        "--port",
        str(args.port),
    ]

    if args.foreground:
        print("Running in foreground:")
        print(" ", " ".join(cmd))
        return subprocess.call(cmd, cwd=str(ROOT))

    _ensure_runtime_dir()
    with LOG_FILE.open("a", encoding="utf-8") as logf:
        logf.write(f"\n\n=== START {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        logf.write("CMD: " + " ".join(cmd) + "\n")
        logf.flush()

        popen_kwargs: dict[str, Any] = {
            "cwd": str(ROOT),
            "stdout": logf,
            "stderr": subprocess.STDOUT,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd, **popen_kwargs)

    time.sleep(0.8)
    if proc.poll() is not None:
        print("Engine failed to start. Check logs:")
        print(f"  {LOG_FILE}")
        return 1

    state = {
        "pid": proc.pid,
        "started_at": time.time(),
        "host": args.host,
        "port": args.port,
        "vault": str(vault),
        "python": args.python,
        "log": str(LOG_FILE),
        "cmd": cmd,
    }
    _write_state(state)

    # Wait a little for it to answer, so that "started" means it works.
    deadline = time.monotonic() + 20
    while proc.poll() is None and time.monotonic() < deadline and _health(state) is None:
        time.sleep(0.5)
    if proc.poll() is not None:
        _remove_state()
        print("Engine failed to start. The end of its log:")
        print("\n".join(LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-12:]))
        return 1

    print(f"Engine started (pid={proc.pid})")
    _print_progress(state)
    print(f"Endpoint: http://{args.host}:{args.port}")
    print(f"Log: {LOG_FILE}")
    return 0


def cmd_app(args: argparse.Namespace) -> int:
    """Open the ECE window. Whatever state the engine is in, the person sees a page that says so."""
    import app_window

    def state() -> dict[str, Any]:
        return _read_state() or {"host": DEFAULT_HOST, "port": args.port}

    def start() -> tuple[bool, str]:
        unit = app_window.service_unit()
        if unit:
            worked = subprocess.run(["systemctl", "--user", "start", unit], capture_output=True).returncode == 0
        else:
            current = _read_state()
            if current and _is_process_running(int(current.get("pid", 0))):
                return True, ""      # it is loading
            options = ["start", "--vault", args.vault, "--port", str(args.port)]
            worked = cmd_start(build_parser().parse_args(options)) == 0
        log = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-12:] if LOG_FILE.exists() else []
        return worked, "\n".join(log)

    return app_window.open_app(int(state().get("port", args.port)), lambda: _health(state()) is not None, start)


def cmd_install_app(_: argparse.Namespace) -> int:
    import app_window

    return app_window.install()


def cmd_uninstall_app(_: argparse.Namespace) -> int:
    import app_window

    return app_window.uninstall()


def cmd_reindex(args: argparse.Namespace) -> int:
    """Read the whole vault again, e.g. after changing the embedding model."""
    import urllib.error
    import urllib.request

    state = _read_state() or {}
    url = f"http://{state.get('host', DEFAULT_HOST)}:{state.get('port', DEFAULT_PORT)}/admin/reindex?force=true"
    headers = {"Authorization": f"Bearer {os.environ['OMNI_API_KEY']}"} if os.getenv("OMNI_API_KEY") else {}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="POST", headers=headers), timeout=30) as resp:
            print(f"Reindex: {json.loads(resp.read())['status']}. Follow it with: omniscience.py logs")
        return 0
    except (urllib.error.URLError, OSError) as exc:
        print(f"Could not reach the engine ({exc}). Start it first: omniscience.py start")
        return 1


def cmd_stop(args: argparse.Namespace) -> int:
    state = _read_state()
    if not state:
        print("Engine is not running (no state file).")
        return 0

    pid = int(state.get("pid", 0))
    if not _is_process_running(pid):
        print("Engine is already stopped (stale state removed).")
        _remove_state()
        return 0

    print(f"Stopping engine pid={pid}...")

    try:
        os.kill(pid, signal.SIGTERM)
    except Exception as exc:
        print(f"Failed to send SIGTERM: {exc}")

    if _wait_for_exit(pid, args.timeout):
        _remove_state()
        print("Engine stopped.")
        return 0

    print("Graceful stop timed out; forcing shutdown...")
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], check=False, capture_output=True)
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass

    if _wait_for_exit(pid, 3):
        _remove_state()
        print("Engine force-stopped.")
        return 0

    print("Failed to stop engine.")
    return 1


def cmd_status(_: argparse.Namespace) -> int:
    state = _read_state()
    if not state:
        print("status: stopped")
        return 0

    pid = int(state.get("pid", 0))
    if not _is_process_running(pid):
        print("status: stopped (stale state)")
        _remove_state()
        return 0

    print("status: running")
    _print_progress(state)
    print(f"pid: {pid}")
    print(f"endpoint: http://{state.get('host', DEFAULT_HOST)}:{state.get('port', DEFAULT_PORT)}")
    print(f"vault: {state.get('vault', str(DEFAULT_VAULT))}")
    print(f"log: {state.get('log', str(LOG_FILE))}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    errors: list[str] = []
    warnings: list[str] = []

    print("[doctor] checking engine script...")
    if not ENGINE_SCRIPT.exists():
        errors.append(f"Missing engine script: {ENGINE_SCRIPT}")

    vault = Path(args.vault).resolve()
    print("[doctor] checking vault path...")
    if not vault.exists():
        errors.append(f"Missing vault path: {vault}")

    print("[doctor] checking runtime dir write access...")
    try:
        _ensure_runtime_dir()
        test_file = RUNTIME_DIR / ".write_test"
        test_file.write_text("ok", encoding="utf-8")
        test_file.unlink(missing_ok=True)
    except Exception as exc:
        errors.append(f"Runtime dir not writable: {exc}")

    print("[doctor] checking Python dependencies...")
    deps = [
        "lancedb",
        "pyarrow",
        "fastapi",
        "uvicorn",
        "watchdog",
        "httpx",
        "yaml",
        "onnxruntime",
        "tokenizers",
        "sentinel",
    ]
    for dep in deps:
        try:
            importlib.import_module(dep)
        except Exception as exc:
            errors.append(f"Missing or broken dependency '{dep}': {exc}")

    print("[doctor] checking current engine status...")
    state = _read_state()
    if state:
        pid = int(state.get("pid", 0))
        if not _is_process_running(pid):
            warnings.append("Stale state file detected (engine not running).")

    # ── Search quality verification ────────────────────────────────────────
    # Index a known test document, search for it, verify it ranks #1.
    # Proves the full pipeline works, not just "engine is running."
    print("[doctor] running search quality check...")
    try:
        import httpx

        port = int(state.get("port", 8765)) if state else 8765
        base = f"http://127.0.0.1:{port}"

        # Check if engine is reachable
        health = httpx.get(f"{base}/health", timeout=5)
        if health.status_code == 200:
            # Write a note and wait until search returns it, then remove it.
            from nightly_maintenance import live_index_ok

            if live_index_ok(vault, {"port": port}):
                print("[doctor] search quality: PASS, a new note was found")
            else:
                warnings.append("Search quality: a new note was not searchable within a minute. See .omniscience/engine.log")
        else:
            warnings.append("Search quality: engine not reachable — skipping search quality check")
    except Exception as exc:
        warnings.append(f"Search quality check skipped ({exc})")

    if warnings:
        print("\nWarnings:")
        for w in warnings:
            print(f"- {w}")

    if errors:
        print("\nErrors:")
        for e in errors:
            print(f"- {e}")
        return 1

    print("\nDoctor check passed.")
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    if not LOG_FILE.exists():
        print(f"No log file yet: {LOG_FILE}")
        return 0

    lines = LOG_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()
    tail = lines[-args.lines :]
    for line in tail:
        print(line)
    return 0


def cmd_sentinel_start(args: argparse.Namespace) -> int:
    """Start the sentinel in the background."""
    pid_file = RUNTIME_DIR / "sentinel.pid"
    if pid_file.exists():
        try:
            existing_pid = int(pid_file.read_text(encoding="utf-8").strip())
            if _is_process_running(existing_pid):
                print(f"Sentinel already running (pid={existing_pid})")
                return 0
        except Exception:
            pass

    sentinel_script = Path(__file__).resolve().with_name("sentinel.py")
    if not sentinel_script.exists():
        print(f"Sentinel script not found: {sentinel_script}")
        return 1

    _ensure_runtime_dir()
    log_path = RUNTIME_DIR / "sentinel.log"
    with log_path.open("a", encoding="utf-8") as logf:
        popen_kwargs: dict[str, Any] = {
            "cwd": str(ROOT),
            "stdout": logf,
            "stderr": subprocess.STDOUT,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen([args.python, str(sentinel_script), "run"], **popen_kwargs)

    time.sleep(0.5)
    if proc.poll() is not None:
        print("Sentinel failed to start.")
        return 1

    print(f"Sentinel started (pid={proc.pid})")
    print(f"Log: {log_path}")
    return 0


def cmd_sentinel_stop(_: argparse.Namespace) -> int:
    """Stop the running sentinel."""
    pid_file = RUNTIME_DIR / "sentinel.pid"
    if not pid_file.exists():
        print("Sentinel is not running (no pid file).")
        return 0

    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
    except Exception:
        print("Could not read sentinel pid file.")
        pid_file.unlink(missing_ok=True)
        return 1

    if not _is_process_running(pid):
        print("Sentinel already stopped (stale pid file removed).")
        pid_file.unlink(missing_ok=True)
        return 0

    try:
        os.kill(pid, signal.SIGTERM)
        _wait_for_exit(pid, 5.0)
        pid_file.unlink(missing_ok=True)
        print(f"Sentinel stopped (pid={pid}).")
    except Exception as exc:
        print(f"Failed to stop sentinel: {exc}")
        return 1

    return 0


def cmd_sentinel_status(_: argparse.Namespace) -> int:
    """Show whether the sentinel is running."""
    pid_file = RUNTIME_DIR / "sentinel.pid"
    if not pid_file.exists():
        print("sentinel: stopped")
        return 0

    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
    except Exception:
        print("sentinel: stopped (unreadable pid file)")
        return 0

    if _is_process_running(pid):
        log_path = RUNTIME_DIR / "sentinel.log"
        print(f"sentinel: running (pid={pid})")
        print(f"log: {log_path}")
    else:
        print("sentinel: stopped (stale pid file)")
        pid_file.unlink(missing_ok=True)

    return 0


def cmd_mcp_start(args: argparse.Namespace) -> int:
    """Start MCP HTTP server as a background process (NAS / network mode)."""
    state = json.loads(MCP_STATE_FILE.read_text(encoding="utf-8")) if MCP_STATE_FILE.exists() else None
    if state and _is_process_running(int(state.get("pid", 0))):
        print(f"MCP server already running (pid={state['pid']})")
        print(f"MCP endpoint: http://0.0.0.0:{state.get('port', DEFAULT_MCP_PORT)}/mcp")
        return 0

    if not MCP_SCRIPT.exists():
        print(f"MCP server script not found: {MCP_SCRIPT}")
        return 1

    vault = Path(args.vault).resolve()
    port = args.port
    python = args.python

    env = os.environ.copy()
    env["OMNI_VAULT_PATH"] = str(vault)
    env["OMNI_ENGINE_URL"] = f"http://127.0.0.1:{DEFAULT_PORT}"
    if args.key:
        env["OMNI_MCP_KEY"] = args.key

    cmd = [python, str(MCP_SCRIPT), "--transport", "http", "--port", str(port)]

    _ensure_runtime_dir()
    with MCP_LOG_FILE.open("a", encoding="utf-8") as logf:
        logf.write(f"\n\n=== MCP START {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        logf.write("CMD: " + " ".join(cmd) + "\n")
        logf.flush()

        popen_kwargs: dict[str, Any] = {
            "cwd": str(ROOT),
            "stdout": logf,
            "stderr": subprocess.STDOUT,
            "env": env,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd, **popen_kwargs)

    time.sleep(0.8)
    if proc.poll() is not None:
        print("MCP server failed to start. Check logs:")
        print(f"  {MCP_LOG_FILE}")
        return 1

    mcp_state = {
        "pid": proc.pid,
        "started_at": time.time(),
        "port": port,
        "vault": str(vault),
        "log": str(MCP_LOG_FILE),
    }
    _ensure_runtime_dir()
    MCP_STATE_FILE.write_text(json.dumps(mcp_state, indent=2), encoding="utf-8")

    print(f"MCP server started (pid={proc.pid})")
    print(f"MCP endpoint: http://0.0.0.0:{port}/mcp")
    print(f"Auth: {'enabled (OMNI_MCP_KEY set)' if args.key else 'open — pass --key to secure'}")
    print(f"Log: {MCP_LOG_FILE}")
    print()
    print("Connect any AI on your network by adding this to its MCP config:")
    print(f'  "url": "http://YOUR_IP:{port}/mcp"')
    if args.key:
        print(f'  "headers": {{"Authorization": "Bearer {args.key}"}}')
    return 0


def cmd_mcp_stop(_: argparse.Namespace) -> int:
    """Stop the running MCP HTTP server."""
    if not MCP_STATE_FILE.exists():
        print("MCP server is not running (no state file).")
        return 0

    try:
        state = json.loads(MCP_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        MCP_STATE_FILE.unlink(missing_ok=True)
        return 0

    pid = int(state.get("pid", 0))
    if not _is_process_running(pid):
        print("MCP server already stopped (stale state removed).")
        MCP_STATE_FILE.unlink(missing_ok=True)
        return 0

    try:
        os.kill(pid, signal.SIGTERM)
        _wait_for_exit(pid, 5.0)
        MCP_STATE_FILE.unlink(missing_ok=True)
        print(f"MCP server stopped (pid={pid}).")
    except Exception as exc:
        print(f"Failed to stop MCP server: {exc}")
        return 1
    return 0


def cmd_mcp_status(_: argparse.Namespace) -> int:
    """Show MCP HTTP server status."""
    if not MCP_STATE_FILE.exists():
        print("mcp: stopped")
        return 0

    try:
        state = json.loads(MCP_STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        print("mcp: stopped (unreadable state file)")
        return 0

    pid = int(state.get("pid", 0))
    if _is_process_running(pid):
        port = state.get("port", DEFAULT_MCP_PORT)
        print(f"mcp: running (pid={pid})")
        print(f"endpoint: http://0.0.0.0:{port}/mcp")
        print(f"log: {state.get('log', MCP_LOG_FILE)}")
    else:
        print("mcp: stopped (stale state removed)")
        MCP_STATE_FILE.unlink(missing_ok=True)
    return 0


def cmd_sync_skills(args: argparse.Namespace) -> int:
    from skill_adapter import (
        sync_skills, import_from_runtimes, list_skills_table,
        _SKILLS_SOURCE, ADAPTERS,
    )
    verbose = not getattr(args, "quiet", False)

    if getattr(args, "list_skills", False):
        list_skills_table(_SKILLS_SOURCE)
        return 0

    runtimes = getattr(args, "runtimes", None)
    if runtimes:
        unknown = [r for r in runtimes if r not in ADAPTERS]
        if unknown:
            print(f"Unknown runtime(s): {', '.join(unknown)}. Valid: {', '.join(ADAPTERS)}")
            return 1

    if getattr(args, "reverse", False):
        import_from_runtimes(runtimes=runtimes, vault_skills_path=_SKILLS_SOURCE,
                             dry_run=args.dry_run, verbose=verbose)
    else:
        results = sync_skills(runtimes=runtimes, source=_SKILLS_SOURCE,
                              dry_run=args.dry_run, verbose=verbose)
        errors = [r for rs in results.values() for r in rs if r.action == "error"]
        if errors:
            return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Omniscience launcher")
    sub = parser.add_subparsers(dest="command", required=True)

    p_setup = sub.add_parser("setup", help="Prepare your ECE folder, start ECE and say how to connect your AIs")
    p_setup.add_argument("--home", metavar="DIR", help="Folder for your notes, models and index (default: ~/ECE)")
    p_setup.add_argument("--no-start", action="store_true", help="Only prepare the folder")
    p_setup.add_argument("--autostart", action="store_true", help="Also start ECE at every login (Linux, systemd)")
    p_setup.set_defaults(func=cmd_setup)

    p_start = sub.add_parser("start", help="Start engine in background")
    p_start.add_argument("--vault", default=str(DEFAULT_VAULT), help="Vault path")
    p_start.add_argument("--host", default=DEFAULT_HOST, help="API host (default: 127.0.0.1)")
    p_start.add_argument("--port", type=int, default=DEFAULT_PORT, help="API port")
    p_start.add_argument("--python", default=sys.executable, help="Python executable")
    p_start.add_argument("--foreground", action="store_true", help="Run attached to terminal")
    p_start.set_defaults(func=cmd_start)

    p_stop = sub.add_parser("stop", help="Stop running engine")
    p_stop.add_argument("--timeout", type=float, default=8.0, help="Graceful stop timeout seconds")
    p_stop.set_defaults(func=cmd_stop)

    p_reindex = sub.add_parser("reindex", help="Read the whole vault again (after changing the embedding model)")
    p_reindex.set_defaults(func=cmd_reindex)

    p_status = sub.add_parser("status", help="Show current status")
    p_status.set_defaults(func=cmd_status)

    p_app = sub.add_parser("app", help="Open the ECE window (starts the engine if needed)")
    p_app.add_argument("--vault", default=str(DEFAULT_VAULT), help="Vault path")
    p_app.add_argument("--port", type=int, default=DEFAULT_PORT, help="API port")
    p_app.set_defaults(func=cmd_app)

    p_icon = sub.add_parser("install-app", help="Put the ECE icon with your other programs")
    p_icon.set_defaults(func=cmd_install_app)

    p_noicon = sub.add_parser("uninstall-app", help="Remove the ECE icon")
    p_noicon.set_defaults(func=cmd_uninstall_app)

    p_doc = sub.add_parser("doctor", help="Validate setup")
    p_doc.add_argument("--vault", default=str(DEFAULT_VAULT), help="Vault path")
    p_doc.set_defaults(func=cmd_doctor)

    p_logs = sub.add_parser("logs", help="Show engine logs")
    p_logs.add_argument("--lines", type=int, default=60, help="Number of log lines")
    p_logs.set_defaults(func=cmd_logs)

    # sentinel subcommands
    p_wd_start = sub.add_parser("sentinel-start", help="Start engine sentinel in background")
    p_wd_start.add_argument("--python", default=sys.executable, help="Python executable")
    p_wd_start.set_defaults(func=cmd_sentinel_start)

    p_wd_stop = sub.add_parser("sentinel-stop", help="Stop the engine sentinel")
    p_wd_stop.set_defaults(func=cmd_sentinel_stop)

    p_wd_status = sub.add_parser("sentinel-status", help="Show sentinel status")
    p_wd_status.set_defaults(func=cmd_sentinel_status)

    p_sync = sub.add_parser("sync-skills", help="Sync vault/Skills/ to all AI runtimes")
    p_sync.add_argument(
        "--runtime", "-r", action="append", dest="runtimes", metavar="NAME",
        help="Runtime to sync (claude, gemini, codex, custom-ai). Repeat for multiple. Default: all."
    )
    p_sync.add_argument("--dry-run", "-n", action="store_true", help="Preview without writing")
    p_sync.add_argument("--list", "-l", action="store_true", dest="list_skills", help="List vault skills and exit")
    p_sync.add_argument("--reverse", action="store_true", help="Import FROM runtimes INTO vault")
    p_sync.add_argument("--quiet", "-q", action="store_true", help="Suppress output")
    p_sync.set_defaults(func=cmd_sync_skills)

    p_setup = sub.add_parser(
        "setup-ai",
        help="Write MCP config + bootstrap instruction for a connected AI runtime",
    )
    p_setup.add_argument(
        "runtime",
        nargs="?",
        default="claude-code",
        choices=["claude-code", "claude-desktop", "cursor", "zed"],
        help="Which AI runtime to configure (default: claude-code)",
    )
    p_setup.add_argument(
        "--vault", default=str(DEFAULT_VAULT), metavar="PATH",
        help="Absolute path to the vault directory",
    )
    p_setup.add_argument(
        "--http", metavar="HOST_OR_IP",
        help="Generate network/NAS config pointing to this IP (e.g. 192.168.1.10 or myvault.local)",
    )
    p_setup.add_argument(
        "--mcp-port", type=int, default=DEFAULT_MCP_PORT, metavar="PORT",
        help=f"MCP HTTP port to use in the generated config (default: {DEFAULT_MCP_PORT})",
    )
    p_setup.set_defaults(func=cmd_setup_ai)

    # MCP HTTP server management
    p_auto = sub.add_parser("autosave", help="Save each Claude Code conversation right before it is compacted")
    p_auto.add_argument("state", choices=["on", "off"])
    p_auto.add_argument("--vault", default=os.environ.get("OMNI_VAULT_PATH") or str(DEFAULT_VAULT), help="Vault path")
    p_auto.set_defaults(func=cmd_autosave)

    p_mcp_start = sub.add_parser("mcp-start", help="Start MCP HTTP server in background (NAS / network)")
    p_mcp_start.add_argument("--vault", default=str(DEFAULT_VAULT), help="Vault path")
    p_mcp_start.add_argument("--port", type=int, default=DEFAULT_MCP_PORT, help=f"MCP port (default: {DEFAULT_MCP_PORT})")
    p_mcp_start.add_argument("--key", default=os.environ.get("OMNI_MCP_KEY", ""), help="Bearer token (auth)")
    p_mcp_start.add_argument("--python", default=sys.executable, help="Python executable")
    p_mcp_start.set_defaults(func=cmd_mcp_start)

    p_mcp_stop = sub.add_parser("mcp-stop", help="Stop the MCP HTTP server")
    p_mcp_stop.set_defaults(func=cmd_mcp_stop)

    p_mcp_status = sub.add_parser("mcp-status", help="Show MCP HTTP server status")
    p_mcp_status.set_defaults(func=cmd_mcp_status)

    p_backup = sub.add_parser("backup", help="Snapshot vault + index to a timestamped archive")
    p_backup.add_argument("--vault", default=str(DEFAULT_VAULT), help="Vault path")
    p_backup.add_argument("--output", "-o", metavar="DIR", help="Output directory (default: .omniscience/backups/)")
    p_backup.set_defaults(func=cmd_backup)

    p_import = sub.add_parser(
        "import-history",
        help="Import AI conversation exports (Claude, ChatGPT, Gemini) into the vault",
    )
    p_import.add_argument("source", type=Path, help="Path to export file or directory")
    p_import.add_argument(
        "--provider", "-p", required=True,
        choices=["claude", "gpt", "gemini"],
        help="Which AI provider: claude, gpt, or gemini",
    )
    p_import.add_argument("--vault", type=Path, default=DEFAULT_VAULT, help="Vault path")
    p_import.add_argument("--dry-run", action="store_true", help="Show what would be imported without writing")
    p_import.add_argument("--limit", type=int, default=0, help="Only process first N conversations (0=all)")
    p_import.add_argument("--quiet", "-q", action="store_true", help="Suppress progress output")
    p_import.set_defaults(func=cmd_import_history)

    return parser


_CLAUDE_MD = """# Memory

At the start of every session call `bootstrap_agent(reason="session_start")` before anything else.
Before answering about past decisions, call `search_memory`.
At the end of meaningful work call `record_handoff`.
"""


def _client_config_path(runtime: str, root: Path) -> Path:
    """Where each AI program reads its MCP servers from."""
    if runtime == "claude-code":
        return root / ".mcp.json"
    if runtime == "cursor":
        return Path.home() / ".cursor" / "mcp.json"
    if runtime == "zed":
        base = Path(os.environ["APPDATA"]) / "Zed" if os.name == "nt" else Path.home() / ".config" / "zed"
        return base / "settings.json"
    if os.name == "nt":
        base = Path(os.environ["APPDATA"])
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path.home() / ".config"
    return base / "Claude" / "claude_desktop_config.json"


def _add_mcp_server(path: Path, key: str, server: dict) -> bool:
    """Add or update only the "ece" entry. False, with the file untouched, when it cannot be
    read as JSON: writing then would delete the user's other settings."""
    settings: dict = {}
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if text.strip():
        try:
            settings = json.loads(text)
        except ValueError:
            return False
        if not isinstance(settings, dict) or not isinstance(settings.get(key, {}), dict):
            return False
        path.with_name(path.name + ".before-ece").write_text(text, encoding="utf-8")
    settings.setdefault(key, {})["ece"] = server
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)
    return True


def cmd_setup_ai(args: argparse.Namespace) -> int:
    """Write MCP config and bootstrap instructions for the chosen AI runtime."""
    import json as _json

    root = ROOT.resolve()
    vault = Path(args.vault).resolve()
    mcp_script = MCP_SCRIPT.as_posix()
    runtime = args.runtime
    http_host = getattr(args, "http", None)
    mcp_port = getattr(args, "mcp_port", DEFAULT_MCP_PORT)

    # ── Network / NAS mode ────────────────────────────────────────────────────
    if http_host:
        mcp_url = f"http://{http_host}:{mcp_port}/mcp"
        network_block: dict = {"type": "http", "url": mcp_url}
        mcp_key = os.environ.get("OMNI_MCP_KEY", "")
        if mcp_key:
            network_block["headers"] = {"Authorization": f"Bearer {mcp_key}"}

        snippet = _json.dumps({"mcpServers": {"ece": network_block}}, indent=2)
        print("── Network / NAS MCP config ─────────────────────────────────────────")
        print()
        print("Paste this into your AI client's MCP config (settings.json / mcp.json):")
        print()
        print(snippet)
        print()
        if not mcp_key:
            print("The server needs a key to accept other computers. Run this again with OMNI_MCP_KEY set")
            print("to the same key, and it will be part of the text above.")
            print()
        print("On your NAS / server, start the MCP HTTP server:")
        print(f"  {ECE} mcp-start --port {mcp_port} --key YOUR_KEY")
        print()
        print("HTTPS (recommended for internet access):")
        print("  Use Caddy or nginx as a reverse proxy in front of the MCP port.")
        print("  Caddy example (automatic TLS):")
        print(f"    myvault.yourdomain.com {{")
        print(f"      reverse_proxy localhost:{mcp_port}")
        print(f"    }}")
        print()
        print("  Then update your AI config url to: https://myvault.yourdomain.com/mcp")
        return 0

    # ── Local stdio mode ──────────────────────────────────────────────────────
    mcp_block = {
        "mcpServers": {
            "ece": {
                "command": sys.executable,
                "args": [mcp_script],
                "env": {
                    "OMNI_VAULT_PATH": vault.as_posix(),
                    "OMNI_ENGINE_URL": f"http://127.0.0.1:{DEFAULT_PORT}",
                },
            }
        }
    }

    server = mcp_block["mcpServers"]["ece"]
    key = "context_servers" if runtime == "zed" else "mcpServers"
    config_path = _client_config_path(runtime, root)
    if not _add_mcp_server(config_path, key, server):
        print(f"[setup-ai] {config_path} is not plain JSON (it may have comments), so it was left as it is.")
        print("Add this to it by hand:")
        print()
        print(_json.dumps({key: {"ece": server}}, indent=2))
        return 1
    print(f"[setup-ai] Added ECE to {config_path}")

    if runtime == "claude-code":
        guide = root / "CLAUDE.md"
        if not guide.exists():
            guide.write_text(_CLAUDE_MD, encoding="utf-8")
            print(f"[setup-ai] Wrote {guide}")
        print()
        print("That covers Claude Code opened in this folder. For every project on this computer, run:")
        print()
        print("  " + shlex.join([
            "claude", "mcp", "add", "--scope", "user", "--transport", "stdio",
            *(part for name, value in server["env"].items() for part in ("--env", f"{name}={value}")),
            "ece", "--", server["command"], *server["args"],
        ]))
    else:
        print()
        print(f"Restart {runtime.replace('-', ' ').title()} to load it. Then start a conversation with:")
        print("  bootstrap_agent(reason='session_start')")

    print()
    print(f"Done. Run `{ECE} doctor` to verify.")
    return 0


def cmd_autosave(args: argparse.Namespace) -> int:
    """Turn the save before each compaction on or off (Claude Code)."""
    script = Path(__file__).resolve().parent / "compaction_hook.py"
    return subprocess.call([sys.executable, str(script), "install" if args.state == "on" else "uninstall", "--vault", args.vault])


def cmd_import_history(args: argparse.Namespace) -> int:
    """Import AI conversation history exports into the vault."""
    from history_ingester import ingest
    stats = ingest(
        source=args.source,
        provider=args.provider,
        vault=args.vault,
        dry_run=args.dry_run,
        verbose=not args.quiet,
        limit=args.limit,
    )
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    """Create a timestamped .tar.gz snapshot of the vault and LanceDB index."""
    import shutil
    import tarfile
    from datetime import datetime as _dt

    vault = Path(args.vault).resolve()
    if not vault.is_dir():
        print(f"Vault not found: {vault}")
        return 1

    backup_dir = Path(args.output) if args.output else RUNTIME_DIR / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)

    stamp = _dt.now().strftime("%Y%m%d-%H%M%S")
    archive_name = f"ece-backup-{stamp}.tar.gz"
    archive_path = backup_dir / archive_name

    db_dir = vault.parent / ".lancedb"

    print(f"Backing up vault: {vault}")
    if db_dir.is_dir():
        print(f"Backing up index: {db_dir}")

    with tarfile.open(archive_path, "w:gz") as tar:
        tar.add(vault, arcname="vault")
        if db_dir.is_dir():
            tar.add(db_dir, arcname=".lancedb")

    size_mb = archive_path.stat().st_size / (1024 * 1024)
    print(f"\nBackup saved: {archive_path}")
    print(f"Size: {size_mb:.1f} MB")
    print(f"\nRestore: tar xzf {archive_path.name} -C /path/to/ECE/")
    return 0


def main() -> int:
    if os.name == "nt":      # Windows would use its old alphabet and break accents
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if stream is not None:
                stream.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
