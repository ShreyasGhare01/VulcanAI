"""Bridge server entry point: python -m vulcan.server [--background]

Serves the HUD bridge on http://127.0.0.1:<VULCAN_BRIDGE_PORT> (default 8765).

--background (ROADMAP Phase 9) is for running Vulcan quietly, for example started with Windows
by `python -m vulcan.startup install`: no browser window opens and the output goes to
<workspace>/server.log. `python -m vulcan.startup open` opens the HUD later.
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

LOG_FILE = "server.log"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m vulcan.server")
    parser.add_argument(
        "--background",
        action="store_true",
        help="don't open the browser; write the output to <workspace>/server.log",
    )
    background = parser.parse_args(argv).background
    if background:
        # Started without a console (pythonw), there's nowhere else for the output to go.
        workspace = Path(load_config().app.workspace_dir)
        workspace.mkdir(parents=True, exist_ok=True)
        log = open(workspace / LOG_FILE, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = sys.stderr = log

    core = build_core()
    # The app shuts the core down during its own shutdown, so memory extraction finishes even
    # when the server is stopped with Ctrl+Break.
    app = create_app(core, shut_down_core=True)
    url = startup_url(core)
    if background:
        print("Vulcan is running. Open the HUD with: python -m vulcan.startup open", flush=True)
    else:
        print(f"Vulcan HUD: {url}", flush=True)
        print("(This link signs your browser in. Keep it private.)", flush=True)
        # Open the HUD once the server has had a moment to start.
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()
    try:
        # Loopback only: the bridge is never reachable from other machines.
        uvicorn.run(
            app,
            host=BIND_HOST,
            port=core.config.bridge.port,
            log_level="warning" if background else "info",
        )
    finally:
        core.shutdown()  # For when the server never started (e.g. port in use). Idempotent.


if __name__ == "__main__":
    main()
