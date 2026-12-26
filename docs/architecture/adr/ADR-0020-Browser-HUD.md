# ADR-0020: Browser HUD Instead of PySide6 Docks

### Status
Accepted

### Date
2026-12-26 (records decisions made and built in December 2026)

### Authors
Shreyas Ghare & Claude

---

### Context
ADR-0008 and ADR-0015 chose a PySide6 window with dockable panels. The interface Shreyas wanted, a
red and black HUD with an animated core, voice and phone access, fits a browser better, and by
December 2026 every new feature had been built there.

### Decision
The interface is a browser HUD (plain HTML, CSS and JavaScript, no build step) served by a local
FastAPI + WebSocket bridge on 127.0.0.1. The desktop app is that same HUD in a PySide6
`QWebEngineView`. The older PySide6 window (`vulcan/ui/`, `vulcan/main.py`) is not extended and is
due to be removed.

### Alternatives Considered
*   **Keep the PySide6 docks:** two interfaces to maintain, and no phone access.
*   **Electron or Tauri:** a second toolchain for what a web view already does.

### Consequences
*   **Easier:** one interface for the browser, the desktop app and the phone.
*   **Harder:** the bridge is a local server, so it needs an access token and Host and Origin checks.

### Tradeoffs
PySide6 stays a dependency for the desktop app's web view, but not for the interface itself.

### Related ADRs
*   Supersedes ADR-0008 and ADR-0015.

### References
*   `vulcan/bridge/`, `vulcan/desktop/`
*   `docs/architecture/bridge_protocol.md`
