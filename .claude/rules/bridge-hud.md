---
paths:
  - "vulcan/bridge/**"
  - "vulcan/server.py"
  - "vulcan/stop.py"
  - "vulcan/startup.py"
  - "vulcan/tray.py"
  - "vulcan/config/**"
---

# Bridge, HUD and settings

- `python -m vulcan.server` serves the HUD on 127.0.0.1:8765. It never binds to another address. The protocol is `docs/architecture/bridge_protocol.md`; update it with any message or endpoint change.
- Access needs the token in `<workspace>/bridge_token`. It keeps out programs and users that can't read your files, not programs running as you.
- Phone access: `bridge.phone_host` lets one `*.ts.net` name through `TrustedHostMiddleware` and the Origin checks, as `https://<name>` only, for `tailscale serve`. The token is still needed. `/hud/phone` gives the sign-in link and QR.
- The HUD (`static/`: `index.html`, `hud.css`, `views.css`, `hud.js`, ES modules in `js/` and `js/views/`) has no build step. It shows only what Vulcan reports: operating states come from real events (`js/opstate.js`).
- The data endpoints in `hud_routes.py` are read-only. The ones that change something are in `settings_routes.py` (settings, startup, Home Assistant token, restart) and `voice_routes.py`. Presentation preferences live in localStorage; permissions never do.
- Settings are checked by `config/settings.py` and saved in `<workspace>/settings.json`, which wins over environment variables. A few apply live, the rest after a restart (an in-process loop in `server.py`). Tests point `VULCAN_SETTINGS_FILE` at a temp file (`tests/conftest.py`).
- Stop (`POST /stop`, WebSocket `stop`, Ctrl+Alt+S, "Vulcan, stop") ends the reply (`stop_reply()` raises `ReplyStopped`), denies waiting approvals pauses workflows and calls every tool's `stop()`. It never runs or undoes anything.
- `--background` runs without a browser; `python -m vulcan.startup install|remove|open` handles sign-in start on Windows.
- `/status` reads memory stats and the Life Log through `memory_manager.sqlite_repo` (known shortcut).
