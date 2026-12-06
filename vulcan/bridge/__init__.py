"""Bridge between the browser HUD and the cognitive loop (FastAPI + WebSocket)."""

from vulcan.bridge.server import BIND_HOST, create_app

__all__ = ["BIND_HOST", "create_app"]
