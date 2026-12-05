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
