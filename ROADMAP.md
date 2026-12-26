# VulcanAI Master Development Roadmap

This document establishes the official engineering roadmap and master development plan for the Vulcan AI Operating System. Rather than serving as an issue tracker or simple feature list, this roadmap details the technical vision, architectural dependencies, success metrics, and design constraints across all ten development phases (0–9).

The goal of this document is to ensure that all core developers and open-source contributors understand not only *what* is being built, but also *why* features are implemented in a specific sequence, and why certain concepts are intentionally deferred.

---

## Roadmap Overview

```
                      ┌────────────────────────────────────────┐
                      │    Phase 0: Architectural Foundation   │  ✅ Completed
                      └───────────────────┬────────────────────┘
                                          │
                                          ▼
                      ┌────────────────────────────────────────┐
                      │        Phase 1: Cognitive Core         │  ✅ Completed
                      └───────────────────┬────────────────────┘
                                          │
                                          ▼
                      ┌────────────────────────────────────────┐
                      │       Phase 2: Memory & Context        │  ✅ Completed
                      └───────────────────┬────────────────────┘
                                          │
                                          ▼
                      ┌────────────────────────────────────────┐
                      │   Phase 3: Skills & Capability Fmwk    │  ✅ Completed
                      └───────────────────┬────────────────────┘
                                          │
                                          ▼
                      ┌────────────────────────────────────────┐
                      │         Phase 4: Voice Interface       │  ✅ Completed
                      └───────────────────┬────────────────────┘
                                          │
                                          ▼
                      ┌────────────────────────────────────────┐
                      │      Phase 5: Planning & Workflows     │  ✅ Completed
                      └───────────────────┬────────────────────┘
                                          │
                                          ▼
                      ┌────────────────────────────────────────┐
                      │      Phase 6: Multi-Agent System       │  ✅ Completed
                      └───────────────────┬────────────────────┘
                                          │
                                          ▼
                      ┌────────────────────────────────────────┐
                      │       Phase 7: Development Agent       │  ✅ Completed
                      └───────────────────┬────────────────────┘
                                          │
                                          ▼
                      ┌────────────────────────────────────────┐
                      │     Phase 8: Autonomous Improvement    │  ✅ Completed
                      └───────────────────┬────────────────────┘
                                          │
                                          ▼
                      ┌────────────────────────────────────────┐
                      │      Phase 9: AI Operating System      │  🟡 Partly done
                      └────────────────────────────────────────┘
```

**How to read it:** each phase's **Status** is what exists today. The Objective, Deliverables and
Success Criteria under it are the original August 2026 plan, kept for history; where they mention
PySide6 docks, Docker or model calls that Status says were left out, Status wins.

---

## Phase 0 — Architectural Foundation

### Status
✅ Completed

### Objective
Establish the primary system architecture patterns, core package layout boundaries, basic UI structures, and asynchronous/synchronous messaging infrastructure. Guarantee strict separation of concerns before building any high-level AI or planning capabilities.

### Major Deliverables / Milestones
*   **Package Namespace Layout:** Enforce unified `vulcan` root package layout.
*   **Decoupled Communication Backbone:** Implement the asynchronous pattern-matching `EventBus` and synchronous `CommandBus`.
*   **Dependency Injection Container:** Build the central `ServiceContainer` mapping interfaces to implementations.
*   **Capability Registry:** Create a thread-safe registry to catalog functional abilities and permissions.
*   **Unified Configuration Engine:** Design layered configuration supporting defaults, files, environment variables, and runtime overrides.
*   **Dockable GUI Shell:** Implement PySide6 interface using `QDockWidget` with state saving and restoration (`saveState`/`restoreState`).
*   **Governance Documentation:** Formalize `Constitution.md`, `Vulcan_Architecture_Specification.md`, and initial ADRs.

### Success Criteria
*   Zero circular or vertical layer dependency violations (validated by Ruff/MyPy).
*   UI layout and dock configurations persist reliably across application restarts.
*   All unit and PySide6 integration tests execute successfully under Pytest and Pytest-Qt.

### Dependencies
*   Python 3.12+, PySide6, and the standard library testing framework.

### Explicitly Out of Scope
*   Live local language model (LLM) interaction or chat histories.
*   Semantic memory storage or vector indexing.
*   Actual filesystem or system execution operations.

---

## Phase 1 — Cognitive Core

### Status
✅ Completed

### Objective
Develop Vulcan's primary reasoning loop. Create a model-provider abstraction layer, formalize session management, compile environmental context, and build deterministic and LLM planning routing to process simple conversational turns.

### Major Deliverables / Milestones
*   **Model-Provider Abstraction:** Implement `IInferenceProvider` interface and construct `OllamaProvider` using robust `httpx` adapters.
*   **Deterministic Reasoning Layer:** Integrate a heuristic rule planner to instantly catch empty, system, or diagnostic inputs without invoking LLMs.
*   **Pluggable Context Pipeline:** Implement `IContextProvider` to collect environmental variables, configurations, active capabilities, and session properties into structured `ContextPiece` objects.
*   **Prompt Builder:** Build an assembly pipeline to compile structured, replaceable, and testable prompt sections.
*   **Unified Cognitive Loop Router:** Establish `CognitiveRouter` to sequentialize message input, context compilation, prompt builder execution, inference, and response dispatching.
*   **Interactive Chat UI:** Provide functional chat widgets, token tracking panels, and background execution threading for non-blocking UI rendering.

### Success Criteria
*   The system detects and executes diagnostic commands (e.g., shutdown, UI layout resets) deterministically.
*   Conversation processing runs on a dedicated background thread without causing GUI stutters.
*   Inference degrades gracefully with custom `MODEL_UNAVAILABLE` fallbacks when the local Ollama service is offline.

### Dependencies
*   Phase 0 Architectural Foundation.
*   Local Ollama installation and access to Qwen/similar GGUF models.

### Explicitly Out of Scope
*   Long-term persistent memory across sessions.
*   Executing state-altering bash scripts or file edits.
*   Subordinate agent creation or task delegation.

---

## Phase 2 — Memory & Context

### Status
✅ Completed

Done: SQLite storage (memory catalog, saved conversations, retry queue), ChromaDB search, the
user's Obsidian vault as a read-only knowledge source, the Life Log (capabilities run or refused,
skill toggles, memories saved), a history budget that keeps each request to the newest ~6,000
characters of conversation, and memory counts, database size and the latest Life Log entries in
the HUD, memory consolidation (every 10 saved turns, one background model call folds them into
a rolling summary of past conversations; it goes into every prompt and into reflection memory,
so Vulcan keeps the thread after a restart), search index counts and the summary's age in the
HUD, and writing to the user's vault through checked transactions (`vaultwriter`: append-only,
approval each time, read back and compared, original restored on a mismatch).

### Objective
Implement the multi-domain memory framework, enabling long-term persistence across user sessions. Bridge semantic vector search (ChromaDB) with relational timeline logs (SQLite) and establish a respectful, non-destructive bridge to the user's personal Obsidian knowledge vault.

### Major Deliverables / Milestones
*   **Relational Storage Layer:** Create relational databases for conversations, turn histories, system status records, and experience logs.
*   **ChromaDB Vector Integration:** Provide a fully-typed vector search adapter implementing semantic knowledge storage.
*   **Obsidian User Memory Interface:** Establish the `IUserMemory` provider to read and carefully interface with the user's personal vault files.
*   **Context Budget Manager:** Build dynamic truncation, sliding window prompts, and vector similarity thresholds to prevent LLM context overflows.
*   **Life Log Subsystem:** Implement a chronological structured event log recording autonomous milestones separate from system debug files.
*   **Memory Consolidation Service:** Build background routines to synthesize dialogue turns, summarize active experiences, and store key observations in reflection memory.

### Success Criteria
*   The system retrieves relevant historical context from past sessions when a matching prompt topic is raised.
*   Obsidian files are accessed read-only by default, and modified only through explicit, verified transactions.
*   The application tracks and displays memory vector metrics and db sizes inside the GUI diagnostic docks.

### Dependencies
*   Phase 1 Cognitive Core.
*   SQLite standard library hooks and local ChromaDB bindings.

### Explicitly Out of Scope
*   Invoking external terminal shells or editing code files.
*   Exposing agent tools or capability APIs to the prompt builder.

---

## Phase 3 — Skills & Capability Framework

### Status
✅ Completed

Done: skill packages discovered from `manifest.json` and validated (supported
`manifest_version`, `<area>.<action>` permissions and capabilities, unique names matching their
folder); backend permission checks with a HUD toolbox (every skill off by default); a per-use
approve/deny pop-up in the HUD for any consequential permission (denied on timeout, with no HUD,
and at shutdown); four first-party skills, triggered by fixed phrases: `filesystem` ("read file
…"), `filewriter` ("write file …: …", "append to file …: …", workspace only, asks each time),
`git` (read-only "git status/log/branches" for repositories listed in `VULCAN_GIT_REPOS`) and
`terminal` ("run command: …" in the workspace folder, asks each time, 60 s limit) and `websearch`
("search the web for …", asks each time: with a local SearXNG the model answers from the top
results' snippets in that message's one call, with the links below; otherwise it opens a Google
search in the chosen web browser), `claude` ("ask claude: …", asks each time: through Claude Code
on the user's own Claude plan, text only, no API; not yet tried with a real plan sign-in), and `screen` ("read my screen[: question]" or the HUD's
Screen button: after you approve, captures the window in front a few seconds later, reads its
text with Windows' built-in OCR (Tesseract on Linux, where Wayland reads the whole screen), and the model explains it in that message's single call; never
offered to the model, never in the background, logged in the Life Log, and nothing from the
screen goes to long-term memory), and `pilot` ("what can I click in <app>", "click <control> [in
<app>]", "type <text> into <field> [in <app>]": operates other apps through AT-SPI on Linux, X11
or Wayland, and UI Automation on Windows; only controls' own actions, never synthesized mouse or
keys; exact names only, never password fields or Vulcan's own window; every step asks). The model can also pick a tool itself (Ollama native tool
calling, in the same single model call): tools declare their inputs as JSON Schema, only enabled
skills' tools are offered, and the tool's output becomes the reply. A skill is added by dropping its folder into `vulcan/skills/`: the manifest's `entry_point` (`"skill:create_skill"`) names the function that builds its code, so there's no list to edit; a skill whose tools aren't capabilities in its own manifest, or that repeats another skill's tool, is left out. A per-workspace "Let Vulcan
pick tools" switch (off by default) decides whether the model's read-only picks ask first;
consequential ones always ask. Left out on purpose (Shreyas's call, since they'd break the one-model-call-per-message rule): feeding the output of a tool the model picked back to the
model for a written answer (that would be a second model call per message; typed commands can,
as `screen` does, because they make no model call to pick the tool), chaining several tools,
and understanding pictures on screen (a local vision model is too slow on this CPU-only PC).

### Objective
Transition Vulcan from a conversational system into an actionable desktop tool. Allow the Cognitive Router and Planner to select, permission-gate, and invoke local system capabilities through the unified Command Bus.

### Major Deliverables / Milestones
*   **First-Party Skill Packages:** Develop standard modules for safe filesystem read/writes, git branch audits, browser searching, and local terminal execution.
*   **Manifest Validation Engine:** Validate dynamic `manifest.json` schemas containing `manifest_version` declarations and permission maps.
*   **The Tool Execution Engine:** Map Pydantic-defined tool schemas into prompt capability definitions.
*   **Permission Gatekeepers:** Force manual visual approval prompts inside the PySide6 UI whenever a capability requests access outside the workspace boundaries.
*   **Dynamic Command Handlers:** Bind capability tool triggers to specific Command Bus execution streams.

### Success Criteria
*   The Planner successfully generates tool calls that match capability parameters.
*   All file edits outside the primary workspace path are blocked automatically unless overriding permissions are confirmed by the user.
*   Developers can register a new skill simply by adding a directory containing a valid manifest.

### Dependencies
*   Phase 2 Memory & Context.

### Explicitly Out of Scope
*   Multi-agent coordination or delegation.
*   Complex multi-step task generation and workflows (execution is strictly limited to single immediate capabilities).

---

## Phase 4 — Voice Interface

### Status
✅ Completed, in the browser HUD (`pip install -e .[voice]`): hands-free mic with voice activity
detection, faster-whisper speech-to-text with live text while you speak, Piper read-aloud
sentence by sentence as the reply streams, barge-in, and an optional wake word, off by default:
"Vulcan", heard by transcribing the start of each burst of speech with Whisper `tiny.en`
(openWakeWord's pretrained "hey jarvis" is still available as `VULCAN_VOICE_WAKE_ENGINE=openwakeword`;
a custom "vulcan" openWakeWord model can be trained with openWakeWord's Colab notebook and
loaded the same way, optionally with a verifier trained on your own voice; none has been trained
yet). The "Vulcan" wake word hasn't been tried with
a real microphone yet. The audio dashboard is the HUD's Voice panel (mic state, level
meter, wake word switch, timings) instead of a PySide6 dock, since the PySide6 UI is being
retired. Measured on this PC: speech started 365 ms after the model finished its turn (goal
500 ms); the final transcript arrives about 1.3 s after you stop talking. Tested end to end in
Chrome with generated speech fed in as the mic; a check with a real microphone is still to be
done by hand. Details: `docs/architecture/bridge_protocol.md`, "Local voice".

### Objective
Incorporate physical desktop presence by adding voice inputs and outputs. Empower users to converse with their local assistant hands-free.

### Major Deliverables / Milestones
*   **Local Wake Word Engine:** Integrate light-weight local wake word detection (e.g., openwakeword or similar).
*   **Streaming Speech-to-Text (STT):** Deploy Whisper or similar local models to translate spoken words into text streams.
*   **Voice Activity Detection (VAD):** Build silences-and-interruption handlers to halt TTS output if the user starts speaking.
*   **Local Text-to-Speech (TTS):** Integrate local streaming TTS (e.g., Piper, Kokoro) to synthesize responsive natural speech.
*   **PySide6 Audio Controls:** Design an audio dashboard dock displaying input volumes, active listening states, and mute controls.

### Success Criteria
*   Audio processing runs entirely on dedicated background threads, maintaining visual UI fluidity.
*   TTS streaming starts within 500ms of the local model concluding its reasoning turn.
*   Interruption detection successfully pauses speaking queues as soon as user voice inputs are registered.

### Dependencies
*   Phase 3 Skills & Capability Framework.

### Explicitly Out of Scope
*   Complex audio recording storage.
*   Voice-based authentication or cryptographic key unlocking.

---

## Phase 5 — Planning & Workflows

### Status
✅ Completed. "plan: <goal>" makes the message's one model call, which returns the plan as JSON
(Ollama structured output): up to 8 steps, each running one tool of an enabled skill, with the
earlier steps it depends on. A step's arguments can use an earlier step's output (`{{s1}}`).
The plan is checked before it runs (known tools, declared and required arguments, dependencies
on earlier steps only, so no cycles). The steps then run on a background thread without further
model calls, through the command bus, so the permission gate and approval pop-ups apply to each
step: steps count as tools the model picked (read-only ones ask unless "Let Vulcan pick tools"
is on; anything else always asks). A failure that may be temporary is retried once; then the
workflow stops on that step with a suggested fix (e.g. "enable the filesystem skill, then
Retry") and you pick Retry, Skip (later steps get an empty result) or Abort. Pause and Resume
take effect between steps. Workflows, step outputs and a log are saved in SQLite after every
change; after a restart an unfinished one comes back paused, never resumed on its own. The
planner monitor is the HUD's Workflows panel (step nodes with status, dependencies, outputs and
the controls) rather than a PySide6 dock. Two read-only tools were added so the example goal can
run: `filesystem.find` and `filesystem.headings`. Measured on this PC: planning takes 15-40 s
(qwen3 4B instruct, CPU), and the example goal ran end to end, asking only for the report write.
Left out on purpose (one model call per message): steps that ask the model to write or summarize
text, so a "summary report" is assembled from step outputs rather than written by the model;
re-planning around a failure (the "workaround" is a suggested fix for the user); and parallel
steps (one at a time, since Ollama serves one request at a time on CPU anyway).

### Objective
Empower Vulcan to accomplish complex, multi-stage goals. Move past immediate query-response structures toward sustained, persistent task planning, tracking, and recovery.

### Major Deliverables / Milestones
*   **Hierarchical Plan Generation:** Upgrade Planners to decompose high-level objectives into tree-like structures of dependent, executable `Task` nodes.
*   **State-Aware Workflow Coordinator:** Build scheduling queues that can suspend, resume, or abort long-running multi-step processes.
*   **Workflow Persistence:** Save active plan trees, variable state mappings, and execution logs in SQLite so state can survive application restarts.
*   **Visual Planner Monitor:** Build a interactive workflow diagram dock in PySide6 to display task nodes, current statuses (Pending, Running, Complete, Failed), and active variables.

### Success Criteria
*   Vulcan completes a multi-step objective (e.g., "Find all Markdown files, extract headers, and generate a summary report") without manual user intervention for intermediate steps.
*   If a sub-task fails, the planner performs a structured exception handling loop (e.g., retrying or proposing a workaround).

### Dependencies
*   Phase 3 Skills & Capability Framework.

### Explicitly Out of Scope
*   Spawning separate subordinate agent runtimes.
*   Direct code creation or automated self-modifications.

---

## Phase 6 — Multi-Agent System

### Status
✅ Completed. Agents are personas, each a JSON file in `vulcan/agents/personas/` (Researcher,
Coder, Tech Writer, Tester) with its own prompt and the tools it may use. "delegate: <goal>" makes
the message's one model call, which plans steps like "plan:" and gives each step to an agent: the
step either runs one of that agent's tools (through the command bus, so the permission gate and
approval pop-ups still apply) or asks the agent to write something (code, a review). Writing
steps are the one exception to one model call per message (decided by Shreyas): each is one more
model call, made in the background, one at a time, and only while no chat reply is running. What
an agent writes waits in the HUD's Workflows panel for review: you approve it, edit it first, or
reject it (the step fails and can be retried or skipped). Only the approved text reaches later
steps (`{{s1}}`), which is how agents pass work to each other; each hand-off is published on the
event bus as an `Agent.Message` (JSON: workflow_id, step_id, from, to, content) and written to the Life Log.
Each delegated workflow gets a sandbox folder, `<workspace>/agents/<workflow id>/`, which steps
use as `{{sandbox}}`. A step whose command exits with an error now fails instead of passing on the
error text. Measured on this PC: "write a Python script that prints the first 10 square numbers,
save it, check that it compiles, and have the tech writer review its readability" planned 4 steps
in about 60 s and finished in about 95 s; the Coder wrote the script, the Tester compiled it with
`py -m py_compile` and the Tech Writer reviewed it. Left out: agents don't talk to each other
outside the plan's steps (no free conversation, which would cost model calls without review);
no shared temporary database (the sandbox folder is shared, through the plan); writing steps can't
open files themselves, so the plan passes the text in.

### Objective
Introduce agent specialization and task delegation. Transition Vulcan from a single reasoning core into a cooperative swarm of localized virtual specialists.

### Major Deliverables / Milestones
*   **Agent Definition Engine:** Model specialized system personas (e.g., Researcher, Coder, Tech Writer, Tester) with custom prompts and gated capabilities.
*   **Context-Based Message Routing:** Build channels for agents to exchange queries, share context pieces, and propose solutions.
*   **Sovereign Human-in-the-Loop Gate:** Create a central dashboard where the user reviews, approves, or edits communication and action proposals exchanged between subordinate agents.
*   **Cooperative Workspace Management:** Allow agents to checkout sandbox directories and share localized temporary database workspaces.

### Success Criteria
*   The primary coordinator agent successfully assigns a code compilation task to the Coder Agent and a document evaluation task to the Technical Writer.
*   Sub-agents communicate and share outputs securely using JSON formats over the Event Bus.

### Dependencies
*   Phase 5 Planning & Workflows.

### Explicitly Out of Scope
*   Autonomous changes to the primary repository codebase.
*   Direct network-to-network inter-device agent orchestration.

---

## Phase 7 — Development Agent

### Status
✅ Completed. "develop: <goal>" (with the `developer` skill enabled) runs a fixed plan, with no
planning call, that has the agents build a new first-party skill:
1. Clone the repository Vulcan runs from into the workflow's sandbox,
   `<workspace>/agents/<id>/repo`, on a branch `vulcan/dev-<id>`. That's the isolated
   workspace: a folder, not Docker.
2. The Coder writes the skill and its tests (shown a small example skill and the rules).
3. Write the files into the clone. Only new files, only under `vulcan/skills/<new skill>/` and
   `tests/test_<name>.py`, compared case-insensitively.
4. Run ruff, black, mypy, pytest and Vulcan's own skill loader on the new files, inside the
   clone.
5. When writing or a check fails, the errors go back to the Coder, which tries again (2 more
   tries).
6. The Tester reviews the change against Vulcan's rules (the self-critic review).
7. **Claude's final inspection** (Shreyas's addition): Vulcan prepares a prompt with the goal,
   the rules, the files, the check results and the Tester's review. You paste it into claude.ai
   ("Copy & open Claude"), then paste Claude's answer back: "LGTM", or fixed files, which are
   written and checked again. This happens every time, even when the first try passes. Vulcan
   doesn't ask Claude by itself here.
8. Commit on the sandbox branch, refusing if any of Vulcan's own files changed.
9. The Tech Writer writes the pull request, saved as `<workspace>/agents/<id>/PULL_REQUEST.md`
   with the commands to fetch the branch.

If the Coder still fails after its tries, "Ask Claude" skips to the Claude step with the
failure in the prompt. Every developer step asks for approval (the checks run code an agent
wrote), and you review everything the agents write. Nothing is pushed or merged: you fetch the
branch and merge it yourself.

Measured on this PC: the Coder (qwen3 4B instruct, CPU) took about 3 to 4 minutes per try for a
calculator skill. In the first run it didn't get all checks to pass in 3 tries: a wrong class
name in its tests, then a stray `===` line, which the parser now ignores. That is where "Ask
Claude" comes in.

Left out:
- Docker isolation: the clone runs checks with your Python, after your approval.
- A git hook or CI.
- Changes to existing files: only new skills.
- Automatic merging: merging is always your step.

### Objective
Equip Vulcan with the capabilities to safely maintain and evolve its own codebase under strict human supervision. Enable the AI to develop, test, and package new first-party skills.

### Major Deliverables / Milestones
*   **Strict Execution Sandbox:** Establish a completely isolated docker or folder-level workspace sandbox.
*   **Automated Git Operations:** Enable the agent to create dedicated feature branches, stage changes, and compile descriptive commits.
*   **Local Test & Lint Runners:** Integrate background runners executing `pytest`, `black`, `ruff`, and `mypy` against modified code.
*   **Code Review Pipeline:** Program a self-critic review loop comparing the generated codebase with the rules in the VAS and Constitution.
*   **Supervised PR Generator:** Output formatted, structured pull requests and await human authorization before executing local branch merges.

### Success Criteria
*   Vulcan successfully develops a new, fully functional basic capability (e.g., a simple Calculator Skill), passes all linting and test rules inside the sandbox, and generates a valid PR.
*   Any syntax or static typing error triggers automated self-repair loops within the sandbox.

### Dependencies
*   Phase 6 Multi-Agent System.

### Explicitly Out of Scope
*   Modifying the active runtime codebase or the master/main branches directly.
*   Pushing code to remote repositories without manual human security review.

---

## Phase 8 — Autonomous Improvement

### Status
✅ Completed, with you approving every change. The HUD's Reflection panel ("REFLECT") looks back
over the latest 2,000 Life Log entries, 200 workflows and the memory catalog. It makes no model
call. It reports:
- capabilities refused or failed 3 or more times, and the most common reason;
- goals started 2 or more times that failed or were aborted 2 or more times (circular work);
- agents whose work needed another try in 2 or more workflows;
- how often memory extraction gave up.

From that it suggests changes, which do nothing until you click APPLY:
- **A lesson for an agent:** when "develop:" runs fail the same check in 2 or more workflows (a
  ruff rule such as UP007, black, mypy, pytest or the skill loader), it proposes a one-line
  lesson for the Coder, from a fixed list (no other text can reach an agent this way). Applied
  lessons are saved in `<workspace>/persona_notes.json` (the file writer skill can't touch it) and added
  to that agent's instructions in every task (still one model call per step). The persona files
  in the repo aren't changed. At most 10 per agent; REMOVE takes one back.
- **Archiving duplicate memories:** memories of the same type with the same or nearly the same
  title. The newest is kept; the older copies leave the catalog and the search index, and their
  notes move to the memory vault's `.history` folder (so it can be undone by hand).

DISMISS hides a suggestion for good. Each run is saved as a readable report in Vulcan's own
memory vault (`Reflections/<date>.md`) and noted in the Life Log, as is every change you apply.

Left out:
- Reflection on a schedule: it runs when you press REFLECT.
- Rewriting prompts by itself, or with a model call: lessons come from a fixed list matched to
  the failures, and you apply each one.
- Measuring reply or search latency over time: replies aren't timed in the Life Log yet, so the
  "latency stays flat" criterion isn't measured.
- Merging duplicate memories' contents: the newest copy is kept as it is.

### Objective
Allow Vulcan to learn from experience. Establish continuous optimization loops where the system reviews historical Life Logs, identifies latency or performance bottlenecks, refines prompts, and optimizes memory structures.

### Major Deliverables / Milestones
*   **Life Log Reflection Engine:** Develop background analytical agents that parse the system's Life Log to find failed plans or repetitive behaviors.
*   **Self-Driven Prompt Optimizer:** Automatically adjust system prompts and agent instruction sets to improve output clarity and reduce token consumption.
*   **Memory Pruning & Compression:** Synthesize sparse vector points into high-density reflection summaries, removing redundant or irrelevant historical records.
*   **Structural Optimization Proposals:** Generate readable system enhancement reports proposing new capability pathways or alternative configurations.

### Success Criteria
*   The system successfully identifies redundant prompts or circular workflow behaviors in past logs and modifies its internal persona rules to prevent them.
*   Semantic vector search latency remains flat or decreases over prolonged use due to automated index pruning.

### Dependencies
*   Phase 7 Development Agent.

### Explicitly Out of Scope
*   Altering architectural boundaries, interfaces, or Constitutional articles.

---

## Phase 9 — AI Operating System

### Status
🟡 Partly done. These parts fit the rules (local only, CPU only, your approval for actions):
- **Running in the background:** `python -m vulcan.server --background` starts Vulcan with no
  browser window. Its output goes to `<workspace>/server.log`. `python -m vulcan.startup
  install` adds `Vulcan.cmd` to your Windows Startup folder, so Vulcan starts windowless
  (pythonw) when you sign in; `remove` takes it out, and `open` opens the HUD of the running
  Vulcan. Nothing is installed until you run `install` yourself.
- **Idle footprint, measured on this PC:** about 113 MB of memory and about 50 ms of CPU per
  30 s while idle. That's Vulcan only; Ollama's model is a separate process.
- **Folder watching:** set `VULCAN_WATCH_FOLDERS` (folders separated by `;`) and every 30 s
  (`VULCAN_WATCH_INTERVAL_SECONDS`) Vulcan notes files added, changed or removed there in the
  Life Log, for example "Files changed in Notes: added todo.md". It only compares file sizes
  and times and never opens a file. It skips hidden and build folders and Vulcan's own files.
  It's off by default. When a message is about files ("what did I change today?") or names a
  watched folder or a changed file, the latest changes (names only) are added to the prompt.
- **Reminders, timers and a morning brief:** "remind me at 5pm to ...", "set a timer for 10
  minutes", "morning brief" (`vulcan/services/reminders.py`). No model call and no cloud: kept in
  `<workspace>/reminders.json`, shown in the HUD and as a desktop notification, and the brief
  (built from reminders, workflows and the Life Log) once a day at Settings > System > Morning
  brief time. Repeating reminders ("every weekday at 8", "every monday and thursday"), not
  every few hours. Weather from Open-Meteo (free, no key) for "what's the weather" and in the
  brief, off until Settings > System > Weather location is set.
- **Smart home through Home Assistant:** "lights off", "set the LEDs to red", "bedroom lights
  off" switch lights, plugs, LED strips and fans with no model call and no pop-up (`smarthome`);
  "lock the front door", "close the garage door" ask every time (`homesecurity`). Vulcan talks
  only to your own Home Assistant (`docs/home_assistant_setup.md`), never to a brand's cloud
  itself. Alarm panels are left out. Not yet tried against a real Home Assistant.
- **Quick answers and lists:** maths, unit conversions and the time and date ("what's 15% of
  240", "5 miles in km", "what time is it in Tokyo") are worked out exactly with no model call
  (`vulcan/cognition/quick.py`); shopping, to-do and named lists ("add milk to my shopping
  list") are kept in `<workspace>/lists.json` (`vulcan/services/lists.py`), with an Overview
  widget.
- **Clipboard:** "explain my clipboard[: question]", "summarize my clipboard", "translate my
  clipboard to Hindi" (`clipboard` skill, read-only, secrets hidden first).
- **Phone access:** the HUD on your phone through `tailscale serve` (your own private network,
  free). Vulcan still binds to 127.0.0.1; only the Tailscale name set in Settings > System is
  let in besides localhost, and the access token is still needed (QR code in Settings). Not yet
  tried on a real phone.
- **Tray icon:** with `pip install -e .[tray]` (pystray), background Vulcan shows a red ring in
  the notification area: a click opens the HUD, and its menu has "Quit Vulcan".

Left out:
- **Email and calendar:** they'd need cloud accounts and their sign-ins.
- **Running agents in parallel ("swarms"):** one CPU-bound model call at a time is already
  slow; agents still take turns, and only while chat is idle.
- **Self-healing code patches:** a fix Vulcan applied by itself would skip your approval.
  `develop:` with Claude's inspection is the supervised way to change code.
- **Dockable widgets:** the HUD stays a browser page.

### Objective
Unify every subsystem into a persistent, modular, and highly polished AI Operating System. Realize Vulcan as a cohesive computing companion capable of managing your local hardware, digital knowledge, and professional workflows natively.

### Major Deliverables / Milestones
*   **Persistent Desktop Daemon:** Run Vulcan as a background OS process with minimal idle memory consumption.
*   **Unified Voice, Vision & UI Channels:** Allow users to seamlessly transition between voice commands, screen-capture inputs, desktop chats, and dockable widgets.
*   **Global Knowledge & Event Integration:** Bind Vulcan directly to local file modifications, incoming emails, or calendar notifications via safe OS-level event listeners.
*   **Full Swarm Automation:** Orchestrate background swarms of specialized agents executing complex research, software development, and life-logging tasks simultaneously.
*   **Self-Healing Architecture:** Let the system automatically patch minor runtime exceptions, compile optimized libraries, and upgrade skill dependencies.

### Success Criteria
*   Vulcan serves as a fully featured, persistent desktop companion capable of handling end-to-end multi-hour development, automation, and research activities locally.
*   System resource utilization scales cleanly, respecting the user's running applications and workstation constraints.

### Dependencies
*   All prior phases (0 through 8).

### Explicitly Out of Scope
*   Closed-source commercialization of core system features.
*   Replacing native host OS security or hardware abstraction policies.
