# VulcanAI

An AI Operating System designed to become a persistent, local-first, modular artificial intelligence companion.

---

## Vision

Vulcan is not a chatbot. It is not an LLM wrapper. It is an **AI Operating System**.

Traditional AI tools are built as stateless, cloud-dependent interfaces that treat the user as a passive consumer and the computer as a series of disconnected API calls. Vulcan is engineered to invert this paradigm.

As a local-first, privacy-respecting, and highly modular system, Vulcan functions as a persistent digital companion. It coordinates memory, tools, and execution streams through a clean, interface-driven desktop architecture. By separating reasoning from presentation and running models locally, Vulcan aims to become a lifelong learning system that can safely automate complex workflows while keeping the user in absolute control.

---

## What Vulcan Is Not

To establish clear technical expectations and maintain engineering focus, we define what Vulcan is explicitly designed *not* to be:

*   **Not a Cloud Chatbot:** Vulcan operates on your local machine. It does not send your data, conversation logs, or codebase files to remote servers without your explicit, opt-in permission.
*   **Not a Replacement for Human Judgment:** Vulcan is designed as an agent of assistance, not an unaccountable surrogate. It proposes plans, but does not perform critical state-altering operations outside its designated sandbox without human validation.
*   **Not an AGI Project:** We make no claims of creating sentient artificial general intelligence. Vulcan is a highly structured, deterministic orchestration system that utilizes specialized local language models as reasoning coprocessors.
*   **Not a Monolithic Black Box:** Every major component—from the vector database and database engines to the visual layout and LLM providers—is strictly decoupled behind clear, stable abstract interfaces.
*   **Not Tied to a Single Model Provider:** While Ollama is integrated as a local default, Vulcan is model-agnostic and relies on unified inference contracts rather than proprietary API client SDKs.

---

## Why Vulcan Exists

Current AI assistants suffer from fundamental architectural limitations:

1.  **Stateless Conversations:** Dialogue context is lost as soon as a session ends, preventing true personalization or long-term collaboration.
2.  **Cloud Dependence:** Relying on third-party APIs exposes sensitive user data to security breaches, creates vendor lock-in, and renders the assistant useless when offline.
3.  **Poor Personalization:** Without access to a safe, private "second brain," models cannot understand the user's ongoing projects, preferences, or technical history.
4.  **Fragile Autonomy:** Standard agent platforms rely on brittle scripting loops that run blind shell commands, risking severe local filesystem damage and failing to provide explainability.
5.  **Fragmented Tooling:** Users must jump between disconnected CLI tools, browser extensions, and web-based chat panels to accomplish a single workflow.

### The Vulcan Solution

Vulcan addresses these problems directly by introducing a formal **Cognitive Architecture**:
*   A **Unified Cognitive Loop** that guarantees every interaction passes through structured context gathering, deterministic planning checks, and capability routing. (Skills declare their permissions in their manifests, and the backend enforces them: every skill starts disabled until you switch it on in the HUD toolbox, and only read-only permissions and harmless device controls (volume, media, brightness, lock) run without asking. Anything consequential, such as writes, deletes, shell or network, asks for your approval in the HUD every time it runs, and is denied if you don't answer within 60 seconds. Fourteen skills ship today: `filesystem` reads files inside the workspace folder; `filewriter` creates or appends to them there, asking each time; `git` shows status, log and branches of repositories you list in `VULCAN_GIT_REPOS`, read-only; `terminal` runs a shell command in the workspace folder, asking each time; `websearch` searches the web, asking each time: with SearXNG running on your PC (`bash scripts/searxng_setup.sh`, Docker), Vulcan reads the top results and answers with the links; without it, it opens a Google search in your web browser (the computer's default, or the one picked in Settings > System); and `screen` reads the window in front of you and explains it when you say "read my screen" (or press **Screen** in the HUD), asking each time. It reads the window's text with the OCR built into Windows (or Tesseract on Linux, where Wayland means the whole screen is read), so it's free and stays on your PC; see `vulcan/skills/screen/README.md`. And `vaultwriter` adds text to a note in your Obsidian vault, asking each time, never changing or deleting what's there, and checking each write. And instant commands ("volume up", "set brightness to 70", "pause", "next song", "lock the screen", "open firefox", "close spotify") answer in about 0.1 s with no model call, on Ubuntu and Windows: `controls` (volume, media, brightness, lock) runs without asking once it's switched on, because it's harmless and undone in a second, and `apps` (open or close an app) asks each time; see MANUAL.md. And `smarthome` switches your lights, plugs and LED strips through your own Home Assistant ("lights off", "set the LEDs to red", "bedroom lights off") with no model call and no pop-up, while `homesecurity` locks and unlocks doors and opens or closes garage doors and blinds, asking each time; see `docs/home_assistant_setup.md`. And `developer` lets agents build a new skill in a sandbox copy of the repository (`develop: <goal>`), asking before every step and never pushing or merging. And `pilot` operates your other apps through their accessibility interface (AT-SPI on Linux, X11 or Wayland; UI Automation on Windows): "what can I click in gedit", "click Save in gedit", "type hello into Search in Firefox", asking before every step, acting only on a control with exactly that name, and never on password fields or Vulcan's own window; see `vulcan/skills/pilot/README.md`. And `clipboard` explains, summarises or translates the text you last copied ("explain my clipboard"), read-only and with secrets hidden first. Quick answers (maths such as "what's 15% of 240", unit conversions such as "5 miles in km", and the time and date, in other cities too) and lists ("add milk to my shopping list", "what's on my to-do list") need no skill and no model call. And the HUD can be opened on your phone over your own Tailscale network (`tailscale serve`, Settings > System > Phone access), while Vulcan still listens on 127.0.0.1 only. Besides fixed phrases, the model can pick a tool of an enabled skill itself, in the same single model call; by default every tool it picks asks you first, and a "Let Vulcan pick tools" switch in the toolbox, saved with the workspace, lets the read-only ones run without asking. To add a skill, drop a folder with a `manifest.json` and its code into `vulcan/skills/`; the manifest's `entry_point` names the function that builds it, and it starts disabled like the rest.)
*   A **Multi-Domain Memory Manager** that separates short-term working state from permanent knowledge, historical logs, and the user’s personal Obsidian-backed notebook. (Every 10 saved turns, a background model call folds them into a short summary of past conversations, which goes into every prompt, so Vulcan keeps the thread after a restart.)
*   A **Decoupled Messaging Infrastructure** using an asynchronous Event Bus for system-wide notifications and a synchronous Command Bus for strict instruction-handler routing.
*   A **Local-First Ecosystem** built on open technologies like Ollama and PySide6, ensuring complete offline availability, deterministic latency, and rock-solid privacy.

---

## Design Philosophy

Vulcan is engineered for longevity. The codebase is guided by a core set of design principles:

*   **Local-First AI:** Privacy is non-negotiable. Personal files, system contexts, memories and the chat transcript are processed and stored locally. (The saved transcript is shown again after a restart, but the model's context starts fresh; facts carry over through long-term memory.) Cloud-based model providers are treated strictly as secondary, optional integrations.
*   **User Ownership of Data:** The user's external data is sacred. Vulcan treats personal knowledge repositories (such as Obsidian vaults) with absolute care, reading context defensively and never overwriting or restructuring personal files without explicit authorization.
*   **Interface-Driven Contractualism:** Implementations must depend strictly on stable abstract contracts prefixed with `I` (e.g., `IEventBus`, `IInferenceProvider`, `IMemoryManager`). Direct concrete imports across structural boundaries are strictly forbidden, ensuring any component can be completely swapped without side effects.
*   **Strong Separation of Concerns:** The application enforces an inward-flowing layer rule: `Presentation Layer → Orchestration Layer → Domain Layer → Infrastructure Layer`. Presentation components contain zero business, planning, or inference rules, and core domain modules have absolutely zero dependencies on GUI or database libraries.
*   **Decoupled Command and Event Flows:** Instructions and notifications are strictly isolated. Commands represent intentional requests (*what should happen*) routed to a single handler, while Events represent completed facts (*what already happened*) distributed to zero or more observers.
*   **Explicit Documentation & Governance:** Every architectural choice is recorded using a formal decision template. The codebase does not evolve through ad-hoc refactoring; it follows the rules established in the Constitution, the Vulcan Architecture Specification, and formal Architecture Decision Records (ADRs).
*   **Long-Term Maintainability over Rapid Feature Growth:** We prioritize structural stability, extensive type safety, and thorough unit and visual test coverage over rushing out fragile autonomous features.

---

## Core Principles (The Constitution Summary)

The supreme law of Vulcan is established in its companion document, the **Constitution of the Vulcan AI Operating System**. It defines immutable laws that govern every code change and capability:

1.  **Ultimate User Sovereignty:** The user is the absolute authority. No autonomous proposal can execute state-altering changes without explicit, transparent, and reversible user consent.
2.  **Absolute Privacy:** User data belongs solely to the user. No sensitive context can be transmitted to external services without informed permission.
3.  **Explainability by Default:** The user has the right to understand *why* the system or an agent proposed an action, what information was utilized, and how a decision was formulated.
4.  **Defensive Integration & Resilience:** External services and local model providers are integrated defensively. If Ollama or an external plugin goes offline, Vulcan must degrade gracefully without crashing.
5.  **Memory Domain Integrity:** Memory is never treated as a single monolith. It is strictly partitioned into non-overlapping functional domains (Working, Identity, Experience, Knowledge, Reflection, Development, and User Memory) to prevent context contamination and silent pruning.
6.  **Permission-Gated Capability Routing:** Agents do not run arbitrary code. They must request specific, schema-validated capabilities (e.g., `filesystem.read`) declared in their manifests and verified against security parameters.

---

## Architecture

At a high level, Vulcan is organized into clean, vertical layers that govern how user requests flow down to capabilities and how system responses bubble back up to the interface:

```mermaid
graph TD
    %% Define presentation layer
    subgraph Presentation Layer
        UI[PySide6 Desktop UI / Bridge server for the browser HUD]
    end

    %% Define Orchestration layer
    subgraph Orchestration Layer
        Router[Cognitive Core Router]
        Planner[Rule-based Planner]
        CBus[Command Bus]
    end

    %% Define Domain & Capability layer
    subgraph Domain & Skill Layer
        Registry[Capability Registry]
        Skills[First-Party Skills / Third-Party Plugins]
    end

    %% Define Infrastructure layer
    subgraph Infrastructure Layer
        Mem[Memory Manager: SQLite & ChromaDB]
        Inf[Inference Providers: Ollama / Local Engines]
    end

    %% Define execution flow
    UI -- 1. User Message / Inputs --> Router
    Router -- 2. Compile Context & Prompt --> Planner
    Planner -- 3. Dispatch Decision --> CBus
    CBus -- 4. Execute Intended Task --> Registry
    Registry -- 5. Route to Capability --> Skills
    Skills -- 6. Read / Write State --> Mem
    Skills -- 7. Generate Code / Process --> Inf

    %% Event Bus notifications
    EBus[Asynchronous Event Bus] -. Bubbles facts & state updates .- UI
    Skills -. Publish facts .- EBus
    Mem -. Publish changes .- EBus
```

### Vertical Layer Responsibilities

1.  **Presentation Layer:** Coordinates window management, desktop layouts, and PySide6 visual components. It remains extremely thin, dispatching intents through the Command Bus and subscribing to system-wide events via the Event Bus.
2.  **Cognitive Core:** Houses the central reasoning pipeline. It manages active sessions, coordinates pluggable context providers, builds safe prompt documents, and routes intermediate actions.
3.  **Planner:** Evaluates requests against a deterministic rule engine (to instantly catch diagnostics, empty strings, and shutdown commands). Everything else is answered directly; there is no LLM planning call, so each message costs exactly one model call. The exception that proves the rule is `plan: <goal>`: its one model call is the plan itself (JSON steps), and the steps then run without any more model calls. `delegate: <goal>` is the one deliberate exception: agent steps that write text each make a background model call, one at a time, only while no chat reply is running, and wait for your review.
4.  **Command Bus:** Decoupled execution router that maps specific instructions (like executing a filesystem read or checking capability availability) to a single registered executor.
5.  **Capabilities / Skills:** Independent functional packages (e.g., Git, Terminal, Browser, Calendar) declaring strict schemas, required permissions, and manifest files.
6.  **Infrastructure:** Low-level adapters wrapping database file systems (SQLite), vector-embedding indexes (ChromaDB), and local LLM runtime interfaces (Ollama provider).

---

## Current Development Status

The development of Vulcan is organized into consecutive, highly-structured phases designed to build a stable platform before exposing highly autonomous or self-improving agents.

*   **Phase 0 — Architectural Foundation** |  ✅ Completed
*   **Phase 1 — Cognitive Core** |  ✅ Completed
*   **Phase 2 — Memory & Context** |  ✅ Completed
*   **Phase 3 — Skills & Capability Framework** |  ✅ Completed
*   **Phase 4 — Voice Interface** |  ✅ Completed (local voice in the browser HUD: `pip install -e .[voice]`; say "Vulcan" to wake it, heard by a tiny local Whisper model, or train your own openWakeWord model)
*   **Phase 5 — Planning & Workflows** |  ✅ Completed ("plan: <goal>" plans steps in one model call; they run in the background with the HUD's Workflows panel)
*   **Phase 6 — Multi-Agent System** |  ✅ Completed ("delegate: <goal>" gives the steps to Researcher, Coder, Tech Writer and Tester agents; you review what each writes)
*   **Phase 7 — Development Agent** |  ✅ Completed ("develop: <goal>" has the agents build a new skill in a sandbox clone; checks, self-repair, Claude's final inspection, a commit and a pull request file; nothing is pushed or merged)
*   **Phase 8 — Autonomous Improvement** |  ✅ Completed (the HUD's Reflection panel finds repeated failures, circular goals and duplicate memories in Vulcan's history, with no model call, and suggests lessons for agents and memory archiving that you apply one by one)
*   **Phase 9 — AI Operating System** |  🟡 Partly done (runs in the background and can start with Windows: `python -m vulcan.server --background`, `python -m vulcan.startup install`; watches folders you choose for changed files, in the Life Log and in replies about files; an optional tray icon; a read-only system check of CPU, RAM, disk, drive health and Ollama; a global stop key; no email, calendar or parallel agents)

For exhaustive details on milestones, success criteria, and deliverables for each phase, see the master development plan in [ROADMAP.md](ROADMAP.md).

---

## Repository Structure

The Vulcan codebase is contained under a single, unified root namespace, with each subdirectory mapped to a specific architectural layer:

```
vulcan/
├── app.py         # build_core(): the composition shared by the desktop app and the bridge
├── server.py      # python -m vulcan.server: starts the bridge and the HUD (--background: no window)
├── startup.py     # python -m vulcan.startup install|remove|open: start with Windows, open the HUD
├── desktop/       # python -m vulcan.desktop: the HUD in its own window, updated from GitHub on launch
├── tray.py        # Optional tray icon for background mode (pip install -e .[tray])
├── wake_verifier.py # python -m vulcan.wake_verifier: teach a trained wake word model your voice
├── main.py        # python -m vulcan.main: the older PySide6 window
├── agents/        # Agent personas (agents/personas/), skill loading, and tool specifications
├── bridge/        # FastAPI + WebSocket bridge, read-only /hud/* data routes, voice routes and the HUD in static/
├── cognition/     # Cognitive Core: session manager, prompt builders, planners, and cognitive routers
├── config/        # Layered configuration loaders with environment overrides and validation
├── core/          # Composition root: service container, command bus, event bus, registry loaders
├── events/        # Structured, schema-validated Pydantic models for system events
├── memory/        # Multi-domain memory contracts, SQLite relational stores, and Vector wrappers
├── services/      # Concrete infrastructure providers (e.g., local Ollama httpx adapters, ChromaDB clients)
├── skills/        # Skill packages: manifest.json + code, each starting disabled
├── ui/            # Presentation Layer: PySide6 window (being retired in favour of the browser HUD)
└── utils/         # Structured Loguru utility loggers and helper functions
```

---

## Documentation

Vulcan enforces a rigorous documentation hierarchy located in `docs/architecture/`. Contributors are expected to read and adhere to these documents before proposing changes:

*   **[User Manual](MANUAL.md):** How to install, run and use Vulcan on Windows: setup from a fresh clone, the HUD module by module, skills and approvals, memory, the Obsidian vault, voice, settings and troubleshooting.
*   **[The Constitution](docs/architecture/Constitution.md):** The supreme philosophical and ethical law of Vulcan. Every future feature, capability registration, and user-agent interaction must conform strictly to these core values.
*   **[Vulcan Architecture Specification (VAS)](docs/architecture/Vulcan_Architecture_Specification.md):** The single authoritative source of truth for architectural requirements, packages, threading boundaries, and software interfaces.
*   **[Architecture Decision Records (ADRs)](docs/architecture/adr/):** A chronological collection of design documents recording key design choices, options weighed, tradeoffs made, and future architectural consequences.
*   **[Glossary](docs/architecture/Glossary.md):** The single-source registry of architectural terminology and definitions.

---

## Technology Stack

Our engineering stack is chosen strictly for local performance, extreme reliability, and structural type-safety:

*   **Core Language:** Python (3.12+) for rapid system-level integration, robust asynchronous handling, and standard library interfaces.
*   **Interface:** A browser HUD served by a local FastAPI + WebSocket bridge: run `python -m vulcan.server`, which prints a sign-in link for http://127.0.0.1:8765 and opens it (see [bridge_protocol.md](docs/architecture/bridge_protocol.md)). To keep Vulcan running in the background, start it with `python -m vulcan.server --background` (no browser; output in `<workspace>/server.log`), or run `python -m vulcan.startup install` once to have it start with Windows (`remove` undoes it), and `python -m vulcan.startup open` to open the HUD. The HUD is a command center with ten modules (Overview with an AI core that shows Vulcan's real operating state, Assistant with a searchable archive of saved chats, Workflows, Agents, Memory, Capabilities with an approval center, System Monitor, Activity for the whole Life Log, Voice Studio and Settings, where the paths of both Obsidian vaults, the model, voice, wake word, approval wait, watched folders, the web browser, startup and more are changed and checked, with a Restart button for the ones that need it), a command palette (Ctrl+K) and notifications; it's plain HTML, CSS and JavaScript with no build step, and it only shows what Vulcan reports. Replies stream token by token. A toolbox (Capabilities) lists the skills and their declared permissions and switches them on or off (saved across restarts); `read file <path>` reads from Vulcan's workspace folder, `write file <path>: <text>` or `append to file <path>: <text>` writes there after you approve it in a pop-up, `git status`, `git log` or `git branches` looks at a listed repository, `run command: <command>` runs a command after you approve it, `search the web for <words>` opens a Google search in your web browser after you approve it, and `add to note <path>: <text>` adds to a note in your Obsidian vault after you approve it. `plan: <goal>` (for example "plan: find all Markdown files, extract headers, and write a summary report") has the model plan the steps from the enabled skills in one call; the steps then run on their own, each asking like any tool the model picks, and the Workflows panel shows them with Pause, Resume, Abort, Retry and Skip. `delegate: <goal>` does the same but gives each step to an agent (Researcher, Coder, Tech Writer, Tester); an agent can also write text such as code or a review, and you approve, edit or reject that text in the Workflows panel before any later step uses it. `develop: <goal>` (with the `developer` skill on) has the agents build a new skill in a sandbox copy of the repository: the Coder writes it, ruff, black, mypy and pytest check it (failures go back to the Coder twice), the Tester reviews it, then Vulcan prepares a prompt for you to paste into Claude for a final inspection and you paste Claude's answer back, before it's committed on the sandbox branch with a pull request file. Nothing is pushed or merged. You can also just ask ("what does plan.txt say?") and the model picks the tool; it asks you first unless "Let Vulcan pick tools" is on and the tool only reads. Memory and Life Log panels show what Vulcan remembers (including the search index size and when the conversation summary was last updated) and what it did. For harder questions, a "Claude" button prepares the question with the recent chat and what Vulcan knows about it, copies it and opens claude.ai with it filled in for you to send; Vulcan never calls Claude itself. The older PySide6 (Qt for Python) desktop window still works but is being retired.
*   **Local LLM Orchestration:** Ollama over its HTTP API (synchronous `httpx`; streaming replies are read chunk by chunk). The default model is a CPU-friendly Qwen3 4B instruct build.
*   **Relational Storage:** SQLite (accessed via the standard library `sqlite3` directly to ensure zero dependency overhead and strict query control) for the memory catalog, the retry queue for memory extraction and the saved chat transcript. A Life Log records what Vulcan did and decided (capabilities run or refused, skills switched on or off, memories saved) in SQLite and as `LifeLog/Life_Log_Timeline.md` in Vulcan's own memory vault.
*   **Vector Database:** ChromaDB to store and retrieve semantic knowledge representations and contextual embeddings locally.
*   **Desktop app:** `python -m vulcan.desktop` shows the HUD in a window of its own with a red V icon instead of a browser tab: it first pulls new code from GitHub when that's safe (reinstalling only when `pyproject.toml` changed), then starts Vulcan, and allows the microphone for Vulcan's pages only; `python -m vulcan.desktop install` adds it to the Ubuntu app menu or the Windows Start menu.
*   **Personal notes as knowledge (optional):** set `VULCAN_KNOWLEDGE_VAULT_PATH` to an Obsidian vault and Vulcan indexes its Markdown notes in ChromaDB in the background (notes added, edited or deleted while it runs are picked up within a minute). Each chat reply gets at most 3 short snippets that are relevant enough, or none. The vault is only read, never written; `.obsidian/`, `.git/`, `.trash/` and other hidden folders are skipped. Off when unset. The HUD shows how many notes a reply used.
*   **Voice (optional):** `pip install -e .[voice]` adds faster-whisper for speech-to-text and Piper for reading replies aloud, both on the CPU. The wake word "Vulcan" is heard by a tiny Whisper model that checks the first two seconds of each burst of speech; every transcription is hinted to spell "Vulcan" right. You can instead train an openWakeWord model of "Vulcan" on the free Google Colab notebook and teach it your voice with `python -m vulcan.wake_verifier` (see the [manual](MANUAL.md#a-trained-vulcan-model-optional)). Voice ID (sherpa-onnx, CPU) ignores Vulcan's own voice heard back through the speakers, and with "Only answer my voice" on (Voice Studio, after recording 3 or more samples) ignores everyone but you. No audio leaves your PC.
*   **System figures:** psutil reads CPU, RAM and disk for the HUD's System Monitor, only while that tab is open.
*   **Data Validation:** Pydantic for strong typing, compile-time and runtime model checking, and declarative schemas.
*   **Static Quality & Linting:** Ruff, Black, and MyPy to guarantee consistent styling, eliminate dead code, and enforce comprehensive static typing across all modules.
*   **Verification:** Pytest and Pytest-Qt to provide thorough unit, integration, and mock graphical testing.

---

## Long-Term Vision (5+ Years)

In five years, Vulcan aims to become a fully mature, open-source AI desktop operating system that redefines how humans interact with local computing hardware.

*   **A Natural Voice Interface:** A low-latency, voice-first desktop companion capable of background activity detection, real-time streaming text-to-speech, and localized wake word orchestration.
*   **The Ultimate Dev Agent:** A secure, sandboxed, autonomous coding assistant that can run isolated test suites, perform static code analysis, resolve issues on its own branch, and submit clean pull requests to its human maintainer.
*   **Multi-Agent Coordination:** A network of specialized, local agents collaborating on complex projects—such as automated research, database auditing, and software refactoring—all coordinated through shared memory context.
*   **A Lifelong Second Brain:** An integrated knowledge manager that synthesizes user logs, local file histories, and digital libraries over months and years, constructing deeply personalized, local reflection indexes without compromising user privacy.

Vulcan will not be another application on your computer. It will become a unified, highly adaptable, and transparent intelligence environment that serves as an extension of your own mind.

---

## Contributing

We welcome contributions from engineers who value structural clean-code practices, interface-first design, and rigorous system architecture.

When contributing:
1.  **Read the Constitution & VAS:** Ensure your proposed implementation aligns with user sovereignty, strict threading boundaries, and layer separation.
2.  **Use Constructor Injection:** Avoid calling service locators inside domain logic. Define dependencies clearly in constructors.
3.  **Ensure Strict Typing:** All new files must pass `mypy` strict check, contain robust docstrings, and follow `black` and `ruff` standards.
4.  **Write Comprehensive Tests:** Every bug fix or feature must include corresponding unit tests in the `tests/` directory. Visual widget modifications must include `pytest-qt` verification.
5.  **Submit an ADR:** For significant architectural modifications, write a new ADR using the template provided in `docs/architecture/adr/template.md`.

For a step-by-step setup guide and local environment installation commands, consult the [Setup Guide](docs/setup_guide.md).

---

## License

Vulcan is licensed under the **MIT License**. We are fully committed to keeping Vulcan open-source, community-driven, and permanently accessible to individuals everywhere.

---

## Acknowledgements

Vulcan is built on the shoulders of the extraordinary open-source software and artificial intelligence communities. We sincerely acknowledge the tools and technologies that make this project possible:

*   **Python:** The core language of system integration.
*   **PySide6:** Bringing powerful, responsive native desktop visual structures to python.
*   **Ollama & Qwen Teams:** Enabling robust, offline, high-speed LLM reasoning on developer workstation hardware.
*   **Pydantic:** Raising the standard for type safety and runtime schema checking.
*   **FastAPI, faster-whisper, Piper & openWakeWord:** The local bridge and the voice that runs on a CPU.
*   **ChromaDB & SQLite:** Providing light-weight, reliable semantic and relational persistence.
*   **The Open-Source Testing Stack:** Pytest, Pytest-Qt, Ruff, Black, and MyPy for maintaining elite engineering standards.
*   **The Global AI Community:** Empowering independent developers to build local-first, privacy-respecting cognitive systems.
