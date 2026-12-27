"""Opens ECE like any other program: an icon that starts the engine if needed and shows its window.

    python engine/omniscience.py app             open it
    python engine/omniscience.py install-app     put the icon in the menu (Linux, macOS, Windows)
    python engine/omniscience.py uninstall-app   take it out again

The address is always 127.0.0.1, never "localhost": some computers point that name somewhere else.
"""
from __future__ import annotations

import html
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

ENGINE = Path(__file__).resolve().parent
ROOT = ENGINE.parent
WAIT_SEC = 1800      # the first start downloads the model, and some connections are slow

_WAITING = """<!DOCTYPE html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>ECE</title><style>body{margin:0;min-height:100vh;display:grid;place-content:center;justify-items:center;text-align:center;
background:#07070f radial-gradient(circle at 50% 42%,#2a1764,#07070f 46%);color:#ece9fb;font:17px/1.5 system-ui,sans-serif}
img{animation:b 2.4s ease-in-out infinite}@keyframes b{50%{transform:scale(1.06)}}h1{font-size:28px;margin:22px 0 6px}
p{max-width:48ch;margin:0 24px 12px;color:#d6d0f2}pre{text-align:left;max-width:80vw;white-space:pre-wrap;background:#0c0b18;border-radius:9px;padding:14px;font-size:13px}
@media(prefers-reduced-motion:reduce){img{animation:none}}</style>
<img src="/icon.png" width="128" height="128" alt=""><h1 id="h">Waking up your memory</h1><p id="p" role="status">A few seconds.</p><pre id="l" hidden></pre>
<script>const $=i=>document.getElementById(i),t0=Date.now();(async function look(){let s;try{s=await(await fetch('/status')).json()}catch{s={state:'gone'}}
if(s.state=='ready'){window.close();setTimeout(()=>{location=s.url},600);return}
if(s.state=='failed'){$('h').textContent='ECE could not start';$('p').textContent=s.text;$('l').textContent=s.log;$('l').hidden=!s.log;return}
if(s.state=='gone'){$('p').textContent='Open the ECE icon again.';return}
if(Date.now()-t0>20000)$('p').textContent='Still loading. The first time, ECE downloads its search model, so this can take a few minutes. It happens only once.';
setTimeout(look,700)})()</script></html>"""


def _browsers() -> list[str]:
    """Browsers that can show a page in a window of its own, without tabs or address bar."""
    if os.name == "nt":
        bases = [os.environ.get(k, "") for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        tails = [r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe",
                 r"BraveSoftware\Brave-Browser\Application\brave.exe"]
        return [p for t in tails for b in bases if b and os.path.isfile(p := os.path.join(b, t))]
    if sys.platform == "darwin":
        names = ["Google Chrome", "Microsoft Edge", "Brave Browser", "Chromium"]
        return [p for n in names for b in ("/Applications", str(Path.home() / "Applications"))
                if os.path.isfile(p := f"{b}/{n}.app/Contents/MacOS/{n}")]
    names = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "brave-browser", "microsoft-edge", "vivaldi"]
    return [p for n in names if (p := shutil.which(n))]


def show(url: str) -> None:
    for browser in _browsers():
        try:
            subprocess.Popen([browser, f"--app={url}", "--window-size=1440,900"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=os.name != "nt")
            return
        except OSError:
            continue
    webbrowser.open(url)


def _taken(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def service_unit() -> str:
    """The systemd service that runs this very copy of ECE, if there is one."""
    if not shutil.which("systemctl"):
        return ""
    unit = Path.home() / ".config/systemd/user/ece.service"
    return "ece.service" if unit.exists() and str(ENGINE / "omniscience.py") in unit.read_text(encoding="utf-8") else ""


def open_app(port: int, alive: Callable[[], bool], start: Callable[[], tuple[bool, str]]) -> int:
    """`alive` asks the engine if it answers; `start` starts it and returns (worked, end of its log)."""
    url = f"http://127.0.0.1:{port}/app"
    if alive():
        show(url)
        return 0
    status = {"state": "starting"}
    told = threading.Event()

    class Waiting(BaseHTTPRequestHandler):
        def do_GET(self):
            kind, body = "text/html; charset=utf-8", _WAITING.encode()
            if self.path == "/status":
                kind, body = "application/json", json.dumps(status).encode()
            elif self.path == "/icon.png":
                kind, body = "image/png", (ENGINE / "app/icon.png").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            if self.path == "/status" and status["state"] != "starting":
                told.set()

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Waiting)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    show(f"http://127.0.0.1:{server.server_port}/")

    if _taken(port) and not alive():
        status = {"state": "failed", "log": "", "text": f"Another program is using port {port}. Close it and open ECE again."}
    else:
        worked, log = start()
        limit = time.monotonic() + WAIT_SEC
        while worked and not alive() and time.monotonic() < limit:
            time.sleep(0.5)
        status = ({"state": "ready", "url": url} if worked and alive() else
                  {"state": "failed", "log": log, "text": "This is the end of its log. It is also in .omniscience/engine.log."})
    if status["state"] == "ready":
        show(url)
    else:
        print(status["text"], status["log"], sep="\n")
    told.wait(15)
    time.sleep(1)
    server.shutdown()
    return 0 if status["state"] == "ready" else 1


# ── The icon ──────────────────────────────────────────────────────────────────
def _places() -> list[Path]:
    home = Path.home()
    if os.name == "nt":
        return [Path(os.environ["APPDATA"]) / r"Microsoft\Windows\Start Menu\Programs\ECE.lnk", home / "Desktop/ECE.lnk"]
    if sys.platform == "darwin":
        return [home / "Applications/ECE.app"]
    return [Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / "applications/ece.desktop"]


def _quoted(text: str) -> str:
    return '"' + "".join("\\" + c if c in '"`$\\' else c for c in text).replace("%", "%%") + '"'


def _desktop_entry(python: str) -> str:
    return ("[Desktop Entry]\nType=Application\nName=ECE\nComment=Your AIs' memory\n"
            f"Exec={_quoted(python)} {_quoted(str(ENGINE / 'omniscience.py'))} app\nIcon={ENGINE / 'app/icon.png'}\n"
            "Terminal=false\nCategories=Utility;\nKeywords=memory;notes;AI;\n"
            "StartupWMClass=chrome-127.0.0.1__app-Default\n")


def _mac_app(app: Path, python: str) -> None:
    import shlex

    (app / "Contents/MacOS").mkdir(parents=True, exist_ok=True)
    (app / "Contents/Resources").mkdir(exist_ok=True)
    (app / "Contents/Info.plist").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>'
        + "".join(f"<key>{k}</key><string>{html.escape(v)}</string>" for k, v in {
            "CFBundleName": "ECE", "CFBundleIdentifier": "local.ece.app", "CFBundleExecutable": "ECE",
            "CFBundleIconFile": "ECE", "CFBundlePackageType": "APPL", "CFBundleVersion": "1"}.items())
        + "</dict></plist>\n", encoding="utf-8")
    run = app / "Contents/MacOS/ECE"
    run.write_text(f"#!/bin/bash\nexec {shlex.join([python, str(ENGINE / 'omniscience.py'), 'app'])}\n", encoding="utf-8")
    run.chmod(0o755)
    if shutil.which("sips"):
        subprocess.run(["sips", "-s", "format", "icns", str(ENGINE / "app/icon.png"), "--out",
                        str(app / "Contents/Resources/ECE.icns")], capture_output=True)


def _windows_link(link: Path, python: str) -> None:
    quiet = Path(python).with_name("pythonw.exe")      # no black window behind it
    script = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:ECE_LINK);$s.TargetPath=$env:ECE_PY;"
              "$s.Arguments='\"'+$env:ECE_RUN+'\" app';$s.WorkingDirectory=$env:ECE_ROOT;$s.IconLocation=$env:ECE_ICON;$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True, env=os.environ | {
        "ECE_LINK": str(link), "ECE_PY": str(quiet if quiet.exists() else python), "ECE_ROOT": str(ROOT),
        "ECE_RUN": str(ENGINE / "omniscience.py"), "ECE_ICON": str(ENGINE / "app/icon.ico")})


def install(python: str = sys.executable) -> int:
    done = []
    for place in _places():
        if os.name == "nt" and not place.parent.is_dir():      # e.g. a Desktop kept in OneDrive
            continue
        place.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            _windows_link(place, python)
        elif sys.platform == "darwin":
            _mac_app(place, python)
        else:
            place.write_text(_desktop_entry(python), encoding="utf-8")
            if shutil.which("update-desktop-database"):
                subprocess.run(["update-desktop-database", str(place.parent)], capture_output=True)
        done.append(place)
    print("ECE is in your programs now. Look for its icon, or open it with: omniscience.py app")
    for place in done:
        print(f"  {place}")
    return 0


def uninstall() -> int:
    for place in _places():
        if place.is_dir():
            shutil.rmtree(place)
        elif place.exists():
            place.unlink()
        else:
            continue
        print(f"Removed {place}")
    return 0
