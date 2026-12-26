# CLAUDE.md — VulcanAI

Working guide for Claude Code in this repo. It holds what every session needs; the details of each subsystem load from `.claude/rules/` when you open its files. What Vulcan does today is in `ROADMAP.md` (by phase, with what was left out and why) and `MANUAL.md` (for the user).

## What this is

Vulcan is Shreyas's personal Jarvis-style assistant: a Python core (cognitive loop, memory, skills) running a small local model through Ollama, behind a browser HUD (red and black) that also opens as a desktop app. It runs on his ThinkPad (Ubuntu); the Windows PC (SG-MiniCube) has a failing drive, but Windows stays supported.

Two different models are involved, and the rules differ:

- **You (Claude)** plan, write and review Vulcan's code.
- **The local model inside Vulcan** (Qwen3 4B, CPU) answers the user. Limits below such as "one model call per message" are about it, not about you.

For harder questions the HUD's "Claude" button prepares a prompt for the user to paste into claude.ai. The `claude` skill (off by default) can also ask through `claude -p` on his own plan, with approval for each question (ADR-0021). Vulcan never uses the Claude API (Shreyas doesn't want API charges), and calls Claude no other way without his decision.

## Setup and checks

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\Activate.ps1, and `py` for python
pip install -e .[dev]
ollama pull qwen3:4b-instruct-2507-q4_K_M

QT_QPA_PLATFORM=offscreen pytest tests/             # PowerShell: $env:QT_QPA_PLATFORM="offscreen"
ruff check vulcan/ tests/
black --check vulcan/ tests/
mypy vulcan/
```

A change is done when its own tests pass and one full run of the four checks passes at the end. While working, run only the tests for what you touched, and don't repeat a passing run when nothing changed. mypy has 5 known errors on Linux: 4 in `ui/main_window.py`, 1 in `skills/terminal/skill.py` (a Windows-only constant).

Tests use fakes, so they can't show that something works on real hardware. If a change needs a microphone, a phone, a real Home Assistant or a real desktop to confirm, say which part is untried in the PR.

## Layout

- `vulcan/app.py`: `build_core()`, the composition every front end shares
- `vulcan/core/`: bootstrap, DI container, event and command bus, capability registry, `permissions.py`, `approvals.py`
- `vulcan/cognition/`: router (the cognitive loop), planner, instant and quick answers, context pipeline, prompt builder, workflows, reflection
- `vulcan/memory/`: MemoryManager, Memory Council, SQLite, Chroma, Vulcan's own Obsidian vault, `knowledge_vault.py` (the user's vault, read-only)
- `vulcan/services/`: Ollama, voice, voice ID, reminders, lists, weather, Home Assistant, folder watch, system check
- `vulcan/skills/`: one folder per skill (`manifest.json` + code)
- `vulcan/agents/`: personas and the skill plugin loader
- `vulcan/bridge/`: FastAPI + WebSocket server and the HUD (`static/`)
- `vulcan/desktop/`: the desktop app
- `vulcan/ui/`, `vulcan/main.py`: the old PySide6 window, being retired. Don't extend it.
- `docs/architecture/`: Constitution (binding), bridge protocol (current), specification and ADRs (partly historical, see the note at the top of the specification)

## How to work

- Write the smallest change that solves the problem, and touch only what the task needs: no abstractions, layers or config "for later", no unrelated reformatting.
- For something that can be undone, pick the most likely reading, do it, and say which reading you chose. Ask first about anything in the Rules below that needs Shreyas's decision.
- Shreyas prefers one large PR to many small ones for multi-phase work.
- Keep README, ROADMAP and MANUAL true: they describe what works, in the same PR that changes it.
- Write an ADR only for a significant architectural decision.

## Rules

- **The local model is slow** (CPU only, no NVIDIA GPU), so every call costs the user seconds.
  - Make one model call per user message, and stream it. Anything a fixed phrase can answer should make no call.
  - Background calls (memory extraction, summaries, agents) pass `metadata={"background": True}`, so `OllamaProvider` stops them when a reply is waiting.
  - Keep the system prompt the same from message to message; per-message context goes with the user's message. Ollama only reuses its work on an unchanged prompt start.
  - Local models must be instruct (non-thinking) builds: `qwen3:4b` is thinking-only and times out. Never hard-code a model name; read it from `VulcanConfig`.
- **Layers:** UI → cognition → memory/services → core. Memory never imports UI code.
- **Consequential actions need the user's approval each time, enforced in the backend**, and every skill starts disabled. `ExecuteCapability` through `PermissionGate` is the only way a tool runs; never add another way or an auto-approve path. The exceptions are listed in `.claude/rules/skills.md`; adding one is Shreyas's decision.
- **Text that leaves the PC or is written down** (Claude hand-off, web search, logs, Life Log, memories) goes through `mask_secrets`/`mask`, and **outside text given to the model** goes through `untrusted()` (`vulcan/utils/privacy.py`). Use them on every new path.
- **Code copied from another project** keeps its license notice and is recorded in `THIRD_PARTY_NOTICES.md` (none so far, so the file doesn't exist yet).
- **The user's Obsidian vault:** Vulcan reads it freely, asks before each write, and never deletes from it. `VULCAN_OBSIDIAN_VAULT_PATH` is Vulcan's own memory folder and must never point at it, because that code can delete and rename.

## Vault

Shreyas's Obsidian vault holds VulcanAI's working memory (state, decisions, backlog, session logs). Its own `CLAUDE.md` has the folder rules. Use the path for the computer you are on:

- ThinkPad (Ubuntu, `sgThinkPadT14`): `/home/shreyas-ghare/MyVaults/Vault/10 Projects/VulcanAI`
- MiniCube (Windows, `SG-MiniCube`): `C:\Users\Shreyas Ghare\Vault\10 Projects\VulcanAI`

- **Before planning or changing behaviour:** read `Memory/` and `Tasks.md`. A question or a small fix doesn't need them. A cloud session can't reach the vault: say so and carry on from the repo.
- **After a session that changed something:** write a log in `Logs/` named `YYYY-MM-DD <topic>.md` (append if it exists), and update `Tasks.md` (tick what's done, add new tasks, never delete).
- Record real decisions as short ADRs in `Decisions/`, and durable facts in `Memory/`. Memory notes are append-or-edit, never wiped.
- The repo wins when it and a note disagree: fix the note. Subagents in `.claude/agents/` read the vault and never write it.
- Vault rules: never delete notes, use `[[wikilinks]]`, frontmatter on new notes, tasks as `- [ ]`, don't touch `.obsidian/` or `.git/`, and don't commit or push the vault (Obsidian Git syncs it). No secrets in the vault.
