"""Bridge server entry point: python -m vulcan.server

Serves the HUD bridge on http://127.0.0.1:<VULCAN_BRIDGE_PORT> (default 8765).
"""

import uvicorn

from vulcan.app import build_core
from vulcan.bridge import BIND_HOST, create_app


def main() -> None:
    core = build_core()
    # The app shuts the core down during its own shutdown, so memory extraction finishes even
    # when the server is stopped with Ctrl+Break.
    app = create_app(core, shut_down_core=True)
    try:
        # Loopback only: the bridge is never reachable from other machines.
        uvicorn.run(app, host=BIND_HOST, port=core.config.bridge.port, log_level="info")
    finally:
        core.shutdown()  # For when the server never started (e.g. port in use). Idempotent.


if __name__ == "__main__":
    main()
