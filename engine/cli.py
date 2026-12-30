"""The `ece` command of the installed package.

    ece setup            prepare ~/ECE and start it (your notes are never overwritten)
    ece mcp              the memory server an AI program starts by itself
    ece hook save        used by the plugin, right before a chat is compacted
    ece start, stop, status, app, doctor, backup ...   the same commands as engine/omniscience.py
"""
import os
import socket
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def wake_engine() -> None:
    """An AI program may open before ECE does: start the engine without waiting for it."""
    from home import HOME
    if os.environ.get("OMNI_ENGINE_URL") or not (HOME / "vault").is_dir():
        return
    with socket.socket() as probe:
        probe.settimeout(1)
        if probe.connect_ex(("127.0.0.1", 8765)) == 0:
            return
    apart = {"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True}
    quiet = subprocess.DEVNULL        # this program's own output is the conversation with the AI
    subprocess.Popen([sys.executable, str(Path(__file__).resolve().with_name("omniscience.py")), "start"],
                     stdin=quiet, stdout=quiet, stderr=quiet, **apart)


def main() -> int:
    word = sys.argv[1] if len(sys.argv) > 1 else ""
    if word == "hook":      # runs inside a chat, so it loads nothing else
        del sys.argv[1]
        import compaction_hook
        return compaction_hook.main()
    if word == "mcp":
        del sys.argv[1]
        import asyncio
        import mcp_server
        wake_engine()
        if os.name == "nt":      # Windows would use its old alphabet and break accents
            for stream in (sys.stdin, sys.stdout, sys.stderr):
                stream.reconfigure(encoding="utf-8", errors="replace")
        try:
            asyncio.run(mcp_server.main())
        except KeyboardInterrupt:
            pass
        return 0
    import omniscience
    return omniscience.main()


if __name__ == "__main__":
    sys.exit(main())
