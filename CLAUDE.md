# CLAUDE.md — VulcanAI

This file is the working guide for Claude Code in this repo. For the full background, see the "VulcanAI — Project Context" doc in the claude.ai project.

## What this is

Vulcan is a personal Jarvis-style assistant. It has a Python core (cognitive loop + memory) and runs a local Qwen3 model through Ollama for everyday chat. For harder tasks, the HUD's "Claude" button prepares the question with relevant memories for the user to paste into claude.ai (no API use: Shreyas doesn't want API charges, and using his Pro login from Vulcan is against Anthropic's terms). The interface is moving from PySide6 to a browser HUD (red and black) ported from adewaskar/jarvis.

## Setup and checks (Windows, PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .[dev]
ollama pull qwen3:4b-instruct-2507-q4_K_M

# tests (headless Qt)
$env:QT_QPA_PLATFORM="offscreen"; pytest tests/

ruff check vulcan/ tests/
black --check vulcan/ tests/
mypy vulcan/
```

Run the tests and ruff before saying a change is done.

## Layout

- `vulcan/app.py`: `build_core()`, the composition shared by the PySide6 app and the bridge
- `vulcan/core/`: bootstrap, DI container, event bus, command bus, capability registry, permission gate (`permissions.py`)
- `vulcan/cognition/`: router (the cognitive loop), planner, context pipeline, prompt builder, sessions, workflows (`workflows.py`: "plan: <goal>" plans in one model call; `WorkflowCoordinator` runs the steps through the command bus, saved by `memory/workflow_store.py`)
- `vulcan/memory/`: MemoryManager, Memory Council, SQLite store, Obsidian vault, Chroma
- `vulcan/services/`: Ollama inference provider, Chroma client
- `vulcan/skills/`: skill packages (`manifest.json` + code). A folder with a valid manifest is loaded at startup; its `entry_point` (`"skill:create_skill"`) builds its code (`vulcan/agents/plugins.py`). No list to edit, and every skill still starts disabled.
- `vulcan/bridge/`: FastAPI + WebSocket bridge for the browser HUD (`python -m vulcan.server`)
- `vulcan/ui/`: PySide6 UI (**being retired**: don't extend it)
- `docs/architecture/`: Constitution, specs, ADRs

## How to work (Karpathy guidelines)

1. **Think before coding.** Read the relevant code and say your plan before editing. If the request is ambiguous, ask.
2. **Simplicity first.** Write the smallest change that solves the problem. Add no abstractions, layers or config "for later."
3. **Surgical changes.** Touch only what the task needs. Don't reformat, rename or refactor unrelated code in the same change.
4. **Goal-driven execution.** Define what "done" looks like (a passing test, a working command), then work until it's verified.

## Rules

- **The hardware is CPU only** (no NVIDIA GPU). Every model call costs seconds.
  - Make one model call per user message.
  - Stream responses.
  - Run memory extraction in the background after the reply. Background model calls pass `metadata={"background": True}`, so `OllamaProvider` stops them (`ModelInterrupted`) when a reply is waiting; the router runs them again afterwards. The conversation summary waits for a 60 s pause in chat by default (`<workspace>/chat_settings.json`, HUD Settings > Voice > Chat summary).
  - Keep the system prompt the same from message to message (per-message context goes with the user's message): Ollama only reuses its work on an unchanged prompt start.
  - Turn Qwen3's thinking mode off for chat.
- **Never hard-code a model name.** Read it from `VulcanConfig`.
- **Local models must be instruct (non-thinking) builds.** `qwen3:4b` is thinking-only and times out on CPU.
- **Respect the layers:** UI → cognition → memory/services → core. Memory must never import UI code.
- **Consequential actions need user approval**, enforced in the backend. Tools declare a permission category, and nothing is enabled by default.
  - `PermissionGate` (`vulcan/core/permissions.py`) is checked by the `ExecuteCapability` handler, the only place tools run. Don't add another way to run a tool.
  - Only `<area>.read` permissions and `<area>.control` (`device.control`, the `controls` skill: volume, media, brightness, lock; `home.control`, the `smarthome` skill: lights, plugs, LED strips, fans through Home Assistant; Shreyas's choice, 2026-12-17, `INSTANT_ACTIONS` in `permissions.py`) run on an enabled skill alone. Locks, doors and alarms are `home.secure` (`homesecurity`) and ask every time. Don't add other actions to that set without asking him. Anything else is consequential and needs the user's approval each time it runs (`vulcan/core/approvals.py`; the HUD shows Approve/Deny). It's denied on Deny, after 60 s without an answer, when no HUD is connected, and at shutdown. Never add an auto-approve path.
  - Skills are switched on in the HUD toolbox (WebSocket `skill_toggle`), saved to `<workspace>/toolbox.json`.
  - A gate check is per skill: every capability of a skill needs all of the skill's permissions.
- **Leak guard and labels** (`vulcan/utils/privacy.py`): text that leaves the PC (Claude hand-off, web search) or is written down (logs, Life Log, memories) goes through `mask_secrets`/`mask`; outside text given to the model (vault notes, file changes, tool output for agents) goes through `untrusted()`, explained by `UNTRUSTED_RULE` in the system prompt. Use them for any new path.
- **Obsidian vault:** read freely, ask before editing, never delete.
- **Code borrowed from adewaskar/jarvis:** keep its MIT notice and record the source file and commit in `THIRD_PARTY_NOTICES.md`. Don't copy Jarvis's audio files.
- Keep docs honest: README and ROADMAP must describe what actually works.
- Write a new ADR only for a significant architectural decision.

## Vault

Shreyas's Obsidian vault holds VulcanAI's working memory (state, decisions, backlog, session logs). Its own `CLAUDE.md` has the folder rules. Use the path for the computer you are on:

- ThinkPad (Ubuntu, `sgThinkPadT14`): `/home/shreyas-ghare/MyVaults/Vault/10 Projects/VulcanAI`
- MiniCube (Windows, `SG-MiniCube`): `C:\Users\Shreyas Ghare\Vault\10 Projects\VulcanAI`

- **Start of a session:** read every file in `Memory/` (`context.md`, `decisions.md`, `preferences.md`, and the README) and `Tasks.md`.
- **End of a session:** write a log in `Logs/` named `YYYY-MM-DD <topic>.md` (append if it exists), and update `Tasks.md` (tick what's done, add new tasks, never delete).
- Record real decisions as short ADRs in `Decisions/`, and durable facts in `Memory/`. Memory notes are append-or-edit, never wiped.
- The repo wins when it and a note disagree: fix the note. Subagents in `.claude/agents/` read the vault and never write it.
- Vault rules: never delete notes, use `[[wikilinks]]`, frontmatter on new notes, tasks as `- [ ]`, don't touch `.obsidian/` or `.git/`, and don't commit or push the vault (Obsidian Git syncs it). No secrets in the vault.
- This is separate from Vulcan's own memory folder (`VULCAN_OBSIDIAN_VAULT_PATH`, default `~/.vulcan/obsidian_vault/`). Never point that setting at this vault. Both paths can also be set in the HUD's Settings > Vaults (`vulcan/config/settings.py`, saved in `<workspace>/settings.json`, which wins over the environment variable); `build_core()` raises `ConfigurationError` when Vulcan's vault is the knowledge vault, inside it or around it, however it was set.
- Vulcan can use this vault read-only as a knowledge source for replies: set `VULCAN_KNOWLEDGE_VAULT_PATH` (off when unset). `vulcan/memory/knowledge_vault.py` indexes it in Chroma on a background thread at startup, rechecks it every 60 s for changed notes, and `VaultKnowledgeProvider` adds up to 3 relevant snippets per reply; `reply_end.metrics.vault_notes` counts the notes used. That code must only ever read the vault. The one writer is the `vaultwriter` skill: append-only, off by default, approval for each write, checked by reading back. And `build_core()` refuses a vault that Vulcan's memory vault or Chroma folder sits in. Tests clear the variable (`tests/conftest.py`).

## Current focus

Done since the HUD: saved conversations, the Obsidian vault as a read-only knowledge source,
backend skill permissions with a HUD toolbox, a "Send to Claude" handoff button, per-use
approval pop-ups, the bridge access token, the Life Log, `filewriter`, `git`, `terminal`,
`websearch` (reads results from a local SearXNG, `scripts/searxng_setup.sh`, and answers through `AskModel` with the links as its `footer`; opens the browser when SearXNG is off or down) and `screen` (OCR of the window in front, on request; Tesseract and the Wayland screenshot portal on Linux) skills, `pilot` (operates other apps through AT-SPI over jeepney / UI Automation: controls' own actions only, never synthesized input; `cognition/pilot_phrases.py`), instant commands (`cognition/instant.py`: "volume up", "pause", "lock the screen", "open firefox"; no model call and no context assembly; `controls` and `apps` skills, Linux and Windows), the smart home through Home Assistant's REST API (`services/home_assistant.py`: "lights off", "set the LEDs to red" via `smarthome`, no pop-up; "lock the front door" via `homesecurity`, asks; address in `home.url`, token in `<workspace>/home_assistant_token` or `VULCAN_HOME_TOKEN`, never returned by the HUD; setup in `docs/home_assistant_setup.md`), the model picking tools itself (with a per-workspace "Let Vulcan pick tools"
switch, off by default), memory consolidation (rolling conversation summary), search index counts
in the HUD, the `vaultwriter` skill, manifest validation, local voice in the HUD (faster-whisper + Piper, `pip install -e .[voice]`) with voice ID (`services/speaker_id.py`, sherpa-onnx: drops Vulcan's own voice and, with "Only answer my voice" on, anyone but the enrolled user, before transcribing), Memory and Life Log panels in the HUD, a history budget, and workflows ("plan: <goal>", with a
Workflows panel in the HUD), and agents ("delegate: <goal>": personas in `vulcan/agents/personas/`,
agent writing steps run as background model calls only while chat is idle, and wait for review in
the Workflows panel), and the development agent ("develop: <goal>": the `developer` skill builds a
new skill in a sandbox clone with checks, self-repair and a Claude hand-off before the commit;
nothing is pushed or merged), and reflection (the HUD's Reflection panel, `cognition/reflection.py`:
no model call; it suggests lessons for agents, saved in `<workspace>/persona_notes.json`, and
archiving duplicate memories, each applied only by the user), and Phase 9's background mode
(`python -m vulcan.server --background`, `python -m vulcan.startup install|remove|open`) and folder
watching (`VULCAN_WATCH_FOLDERS`, `services/folder_watch.py`: stats files only, never opens them,
off by default; `FileChangesProvider` adds recent changes to replies about files), reminders, timers and the morning brief (`services/reminders.py`: the planner routes "remind me ...", "set a timer ...", "morning brief" to `DecisionType.REMINDERS` before any model call; `ReminderService` keeps `<workspace>/reminders.json`, fires on its own thread through the bridge's `deliver` and `notify-send`/a PowerShell toast, and shows the brief once a day at `brief.time`; repeating reminders keep their `repeat` and move on, firing a one-off copy), quick answers (`cognition/quick.py`: maths through a whitelisted `ast` evaluator, unit conversions, time and date incl. other cities via `zoneinfo`; `DecisionType.QUICK_ANSWER`) and lists (`services/lists.py`, `<workspace>/lists.json`, `DecisionType.LISTS`, read-only `/hud/lists` + Overview widget), both returned by `Planner.instant_decision`, so no context assembly and no model call, the `clipboard` skill (`clipboard.read`, read-only, `AskModel` with `mask_secrets` + `untrusted()`), phone access (`bridge.phone_host`: a `*.ts.net` name let through `TrustedHostMiddleware` and the Origin checks as `https://<name>` only, for `tailscale serve`; still binds 127.0.0.1, still needs the token; `/hud/phone` gives the sign-in link and a segno QR), weather (`services/weather.py`: Open-Meteo, no key, "what's the weather" routed with the reminders and a line in the brief; off until `weather.location` is set) with an optional tray icon (`vulcan/tray.py`, `pip install -e .[tray]`). The desktop app (`python -m vulcan.desktop`, `vulcan/desktop/`: PySide6 QWebEngineView around the HUD, red V icon in `desktop/assets/`) fast-forwards the checkout from GitHub on launch (`updater.py`, standard library only, skips on local changes), (a merged PR branch moves to main), starts `ollama serve` if Ollama is down, then `python -m vulcan.server --desktop` as a child process that stops when the app closes its stdin; on close it unloads Ollama's models (keep_alive 0) and stops the Ollama it started; one instance (QLocalServer), window geometry in QSettings; `install|remove` add an app-menu / Start-menu entry (`launchers.py`). Don't freeze the backend with PyInstaller. The HUD is a command center (`vulcan/bridge/static/`: `index.html`, `hud.css`, `views.css`, `hud.js` and ES modules in `js/` and `js/views/`, no build step): ten modules, an operating state from real events (`js/opstate.js`), a command palette and notifications. Its extra data comes from read-only `/hud/*` endpoints (`bridge/hud_routes.py`); presentation preferences live in localStorage, never permissions. Settings > Vaults to System edit real config through `/hud/settings` (`bridge/settings_routes.py`, checked by `config/settings.py`, saved in `<workspace>/settings.json`); a few apply live, the rest after **Restart Vulcan now** (`/hud/restart`, an in-process restart loop in `vulcan/server.py`). Tests point `VULCAN_SETTINGS_FILE` at a temp file (`tests/conftest.py`). ROADMAP Phases 0 to 8 are done and Phase 9 is partly done; the ROADMAP lists what each one
does and leaves out.
Step 3 (the browser HUD, written from scratch rather than ported from adewaskar/jarvis) is done.
Step 2 (the bridge) is done: `python -m vulcan.server` on 127.0.0.1:8765, protocol in
`docs/architecture/bridge_protocol.md`. Step 1 (Phase 2 fixes) is done.

The stop key (`python -m vulcan.stop [install|remove]`, `vulcan/stop.py`; the HUD's STOP button, Ctrl+Alt+S, "Vulcan, stop"; `POST /stop` and WebSocket `stop`) ends the reply (`IInferenceProvider.stop_reply()` raises `ReplyStopped`, handled by the router as a cut-off reply), denies waiting approvals (`ApprovalBroker.deny_all`) and pauses running workflows; it never runs or undoes anything. The system check ("system check" in chat, `GET /hud/system_check`, `vulcan/services/system_check.py`) only reads: CPU, RAM, disk, temperatures, drive health (NVMe sysfs, Windows disk health, smartctl when present), drive errors in the system log, Ollama.

Known leftovers, not urgent:
- After a restart the model doesn't see the saved exchanges themselves, only long-term memories and the rolling conversation summary (`memory/summaries.py`, updated every 10 turns, so the latest few turns may not be in it yet).
- The bridge's `/status` reads memory stats and the Life Log through `memory_manager.sqlite_repo`.
- A tool the model picks runs once and its output is the reply; the model doesn't see the output (that would be a second model call). Only the first tool call of a reply runs.
- mypy reports 4 errors in `ui/main_window.py` (PySide6, being retired); everything else is clean, as are ruff and black.
- The bridge's access token (`<workspace>/bridge_token`) keeps out other programs and users that can't read your files, not programs running as you.
- The PySide6 UI still uses the non-streaming `process_input`.
