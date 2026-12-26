---
paths:
  - "vulcan/desktop/**"
---

# Desktop app

- `python -m vulcan.desktop` is a PySide6 `QWebEngineView` around the HUD. PySide6 stays a dependency for this, not for the old window in `vulcan/ui/`.
- On launch `updater.py` (standard library only) fast-forwards the checkout from GitHub. It skips on local changes, and moves a merged PR branch to main. It runs git with no prompt, so a private repo needs a saved GitHub sign-in or updates stop silently.
- It starts `ollama serve` if Ollama is down, then `python -m vulcan.server --desktop` as a child that stops when the app closes its stdin. On close it unloads Ollama's models and stops only the Ollama it started.
- One instance (`QLocalServer`); window geometry in `QSettings`; `install|remove` manage the menu entry (`launchers.py`).
- Don't freeze the backend with PyInstaller.
