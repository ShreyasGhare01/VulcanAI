"""Bridge server entry point: python -m vulcan.server

Serves the HUD bridge on http://127.0.0.1:<VULCAN_BRIDGE_PORT> (default 8765).
"""

import threading
import webbrowser

import uvicorn

from vulcan.app import build_core
from vulcan.bridge import BIND_HOST, create_app
from vulcan.bridge.server import startup_url


def main() -> None:
    core = build_core()
    # The app shuts the core down during its own shutdown, so memory extraction finishes even
    # when the server is stopped with Ctrl+Break.
    app = create_app(core, shut_down_core=True)
    url = startup_url(core)
    print(f"Vulcan HUD: {url}", flush=True)
    print("(This link signs your browser in. Keep it private.)", flush=True)
    # Open the HUD once the server has had a moment to start.
    threading.Timer(1.5, webbrowser.open, args=(url,)).start()
    try:
        # Loopback only: the bridge is never reachable from other machines.
        uvicorn.run(app, host=BIND_HOST, port=core.config.bridge.port, log_level="info")
    finally:
        core.shutdown()  # For when the server never started (e.g. port in use). Idempotent.


if __name__ == "__main__":
    main()
