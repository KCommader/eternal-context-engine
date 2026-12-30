"""Where ECE keeps your things: vault, models, index and logs.

A copy from GitHub keeps them next to its code. Installed as a package, the code lives in a folder
that every update replaces, so your things go to ~/ECE (or the folder given to `ece setup --home`).
"""
import os
from pathlib import Path

CODE = Path(__file__).resolve().parent
POINTER = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "ece" / "home"
PACKAGED = bool({"site-packages", "dist-packages"} & set(CODE.parts))


def find_home() -> Path:
    if given := os.environ.get("ECE_HOME"):
        return Path(given).expanduser().resolve()
    if not PACKAGED:
        return CODE.parent
    try:
        if saved := POINTER.read_text(encoding="utf-8").strip():
            return Path(saved)
    except OSError:
        pass
    return Path.home() / "ECE"


HOME = find_home()
ECE = "ece" if PACKAGED else "python engine/omniscience.py"        # how this person runs a command
