# Vulcan Developer Setup & Contribution Guide

This guide helps contributors boot up, run, and test the Vulcan AI Operating System.

---

## 1. Quick Setup

### Prerequisites
- Python 3.12 or higher.
- [Ollama](https://ollama.com) running locally.

### Installation
```bash
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate
pip install -e .[dev]
ollama pull qwen3:4b-instruct-2507-q4_K_M
```

### Choosing the local model
The default model is `qwen3:4b-instruct-2507-q4_K_M` (Qwen3 4B Instruct, 4-bit), sized for CPU-only machines.
To use another model, set `VULCAN_MODEL_DEFAULT_MODEL`.

Use an *instruct* (non-thinking) model. The plain `qwen3:4b` tag currently pulls a
thinking-only build that reasons for minutes before answering on a CPU, so replies time out.
Vulcan asks Qwen3 to answer without its "thinking" pass; set `VULCAN_MODEL_DISABLE_THINKING=false`
to turn that off.

### Run the bridge
The bridge is a local FastAPI + WebSocket server that browser front ends (the coming HUD) use to
talk to Vulcan. It uses the same memory and model as the desktop app.

```bash
python -m vulcan.server
```

Then open http://127.0.0.1:8765 for a minimal test page that streams replies and shows the time to
first token. Set `VULCAN_BRIDGE_PORT` to change the port. The server only listens on 127.0.0.1 and
refuses WebSocket connections from pages that aren't served from localhost. Message format and
security rules: [docs/architecture/bridge_protocol.md](architecture/bridge_protocol.md).

Stop it with Ctrl+C; it waits for memory extraction of the last reply to finish before exiting.

To try it without touching your real memory, point the stores at a temp folder first:

```powershell
$env:VULCAN_SQLITE_DB_PATH="$env:TEMP\vulcan-try\vulcan.db"
$env:VULCAN_CHROMA_PERSIST_DIRECTORY="$env:TEMP\vulcan-try\chroma"
$env:VULCAN_OBSIDIAN_VAULT_PATH="$env:TEMP\vulcan-try\vault"
python -m vulcan.server
```

### Voice (optional)
For hands-free talk and read-aloud in the HUD, install the voice extra. Both models run on the CPU
on this computer; the first use downloads them (about 200 MB together).

```powershell
pip install -e .[voice]
python -m vulcan.server
```

The HUD then shows **Mic** (click once, then just talk; click again to stop) and **Voice** (read
replies aloud; talk over it or press Esc to stop it). Use headphones if Vulcan keeps hearing
itself. Settings and details: "Local voice" in
[docs/architecture/bridge_protocol.md](architecture/bridge_protocol.md).

### Windows: long folder paths
If the project lives in a deeply nested folder, Qt can fail to load its platform plugin (the path
to `qoffscreen.dll` / `qwindows.dll` inside `.venv` passes Windows' 260-character limit) and shows
"no Qt platform plugin could be initialized". Keep the project (or at least `.venv`) at a short
path such as `C:\dev\VulcanAI`.

---

## 2. Code Quality & Standards

We enforce strict validation prior to every submission:

- **Formatting (Black)**:
  ```bash
  black vulcan/ tests/
  ```
- **Linting (Ruff)**:
  ```bash
  ruff check vulcan/ tests/ --fix
  ```
- **Static Typing (MyPy)**:
  ```bash
  mypy vulcan/ tests/
  ```
- **Automated Tests (Pytest)**:
  ```bash
  PYTHONPATH=. QT_QPA_PLATFORM=offscreen pytest tests/
  ```
