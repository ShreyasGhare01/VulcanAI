"""Bridge server entry point: python -m vulcan.server [--background]

Serves the HUD bridge on http://127.0.0.1:<VULCAN_BRIDGE_PORT> (default 8765).

--background (ROADMAP Phase 9) is for running Vulcan quietly, for example started with Windows
by `python -m vulcan.startup install`: no browser window opens, a tray icon (with pystray,
`pip install -e .[tray]`) opens the HUD or quits, and the output goes to
<workspace>/server.log. `python -m vulcan.startup open` opens the HUD later.

--desktop is for the desktop app (`python -m vulcan.desktop`), which shows the HUD in its own
window: no browser opens, and the server stops when the app closes its input (or dies).
"""

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

from vulcan.app import build_core
from vulcan.bridge import BIND_HOST, create_app
from vulcan.bridge.server import startup_url
from vulcan.config import load_config
from vulcan.tray import start_tray

LOG_FILE = "server.log"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m vulcan.server")
    parser.add_argument(
        "--background",
        action="store_true",
        help="don't open the browser; write the output to <workspace>/server.log",
    )
    parser.add_argument(
        "--desktop",
        action="store_true",
        help="started by the desktop app: no browser; stop when the app closes stdin",
    )
    args = parser.parse_args(argv)
    background = args.background
    if background:
        # Started without a console (pythonw), there's nowhere else for the output to go.
        workspace = Path(load_config().app.workspace_dir)
        workspace.mkdir(parents=True, exist_ok=True)
        log = open(workspace / LOG_FILE, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = sys.stderr = log

    # The Settings module's Restart button stops the server and sets this; the loop then builds
    # Vulcan again in this same process, with the settings saved since it started.
    restart = threading.Event()
    tray = None
    current_url = {"url": ""}
    holder: dict[str, uvicorn.Server] = {}
    stop = threading.Event()
    if args.desktop:
        threading.Thread(target=_stop_on_eof, args=(stop, holder), daemon=True).start()
    first = True
    try:
        while True:
            restart.clear()
            core = build_core(warm_up=True)

            def ask_restart() -> None:
                restart.set()
                holder["server"].should_exit = True

            # The app shuts the core down during its own shutdown, so memory extraction
            # finishes even when the server is stopped with Ctrl+Break.
            app = create_app(core, shut_down_core=True, restart=ask_restart)
            url = startup_url(core)
            current_url["url"] = url
            # Loopback only: the bridge is never reachable from other machines.
            server = holder["server"] = uvicorn.Server(
                uvicorn.Config(
                    app,
                    host=BIND_HOST,
                    port=core.config.bridge.port,
                    log_level="warning" if background else "info",
                )
            )
            if stop.is_set():  # The app closed while Vulcan was being built.
                server.should_exit = True
            if args.desktop:
                if first:
                    print("Vulcan is running for the desktop app.", flush=True)
            elif first and background:
                print(
                    "Vulcan is running. Open the HUD with: python -m vulcan.startup open",
                    flush=True,
                )
                # "Quit Vulcan" in the tray stops the server the way Ctrl+C would.
                tray = start_tray(
                    lambda: current_url["url"],
                    lambda: setattr(holder["server"], "should_exit", True),
                )
            elif first:
                print(f"Vulcan HUD: {url}", flush=True)
                print("(This link signs your browser in. Keep it private.)", flush=True)
                # Open the HUD once the server has had a moment to start.
                threading.Timer(1.5, webbrowser.open, args=(url,)).start()
            else:
                # The open HUD reconnects by itself.
                print(f"Vulcan restarted with the saved settings. HUD: {url}", flush=True)
            first = False
            try:
                server.run()
            finally:
                core.shutdown()  # For when the server never started (e.g. port in use).
            if not restart.is_set() or stop.is_set():
                break
    finally:
        if tray is not None:
            tray.stop()


def _stop_on_eof(stop: threading.Event, holder: dict[str, uvicorn.Server]) -> None:
    """--desktop: the app keeps stdin open while it runs; its end stops the server."""
    if sys.stdin is None:  # No input to watch: keep running.
        return
    try:
        while sys.stdin.buffer.read(1024):
            pass
    except (OSError, ValueError):
        pass
    stop.set()
    if "server" in holder:
        holder["server"].should_exit = True


if __name__ == "__main__":
    main()
