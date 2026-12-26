# VulcanAI User Manual

How to install, run and use Vulcan on a Windows PC. This manual describes what works on `main`
today (Phases 0 to 8 of the [ROADMAP](ROADMAP.md), and Phase 9 in part). For the design behind it, see the
[README](README.md) and `docs/architecture/`.

Contents

1. [What Vulcan is](#1-what-vulcan-is)
2. [What you need](#2-what-you-need)
3. [Install from a fresh clone](#3-install-from-a-fresh-clone)
4. [First run](#4-first-run)
5. [The HUD, module by module](#5-the-hud-module-by-module)
6. [Talking to Vulcan](#6-talking-to-vulcan)
7. [Skills and permissions](#7-skills-and-permissions)
8. [Memory, chat history and the Life Log](#8-memory-chat-history-and-the-life-log)
9. [Your Obsidian vault](#9-your-obsidian-vault)
10. [Asking Claude](#10-asking-claude)
11. [Voice](#11-voice)
12. [Workflows and agents](#12-workflows-and-agents)
13. [Building skills: develop:](#13-building-skills-develop-goal)
14. [Reflection](#14-reflection)
15. [Running in the background](#15-running-in-the-background)
16. [Settings](#16-settings)
17. [Where Vulcan keeps its files](#17-where-vulcan-keeps-its-files)
18. [Privacy: what leaves your PC](#18-privacy-what-leaves-your-pc)
19. [Troubleshooting](#19-troubleshooting)
20. [For developers](#20-for-developers)

---

## 1. What Vulcan is

Vulcan is a personal assistant that runs on your own PC. It answers with a local language model
(Qwen3 4B, through Ollama), remembers what you tell it, can use a few tools you switch on, and
can listen and speak. Nothing it does needs an internet connection once the models are
downloaded, and it makes no paid API calls.

You use it through the **HUD**, a red-and-black page in your browser served by a small local
server (`python -m vulcan.server`). The server only listens on `127.0.0.1`, so no other machine
can reach it.

A few things to expect:

- It runs on the CPU. A short reply usually starts in a few seconds; a long one can take a
  minute. Every message costs exactly one model call.
- It is careful by default. Every tool starts switched off, and anything that writes, runs a
  command, opens a web page or reads your screen asks you first, every time.
- For hard questions, the **Claude** button hands your question and the recent chat to claude.ai
  on your own plan, and you press send there yourself. If you switch on the `claude` skill, Vulcan
  can also ask Claude for you, after you approve each question.

## 2. What you need

| What | Notes |
|---|---|
| Windows 10 or 11 | Vulcan is developed and tested on Windows 11. It also runs on Ubuntu; reading the screen there needs `sudo apt install tesseract-ocr`. |
| A CPU with 4+ cores and 8 GB+ RAM | No GPU needed. The model takes about 2.5 GB of RAM while it runs. |
| About 5 GB of free disk | 2.5 GB for the model, about 1.2 GB for Python packages, about 0.6 GB more for voice. |
| [Python](https://www.python.org/downloads/) 3.12 or newer | Tested with 3.14. On Windows, the `py` launcher that comes with Python is the easiest way to run it. |
| [Ollama](https://ollama.com/download) | Runs the language model. |
| [Git](https://git-scm.com/download/win) | To clone the repository. The `git` skill also uses it. |
| A Chromium-based browser (Chrome or Edge) | For the HUD. Without SearXNG, the `websearch` skill opens your default browser, or the one picked in Settings > System > Web browser. |
| Optional: a microphone and headphones | For voice. Headphones stop Vulcan from hearing itself. |

## 3. Install from a fresh clone

Open PowerShell and run these one at a time.

**1. Get the code.** Keep it at a short path: Qt (used by the tests and the old desktop window)
fails to load when the path to `.venv` gets too long.

```powershell
git clone https://github.com/ShreyasGhare01/VulcanAI.git C:\dev\VulcanAI
```

```powershell
cd C:\dev\VulcanAI
```

**2. Make a virtual environment and activate it.**

```powershell
py -m venv .venv
```

```powershell
.venv\Scripts\Activate.ps1
```

If PowerShell refuses to run the activation script, allow local scripts for your user once
(`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`) and try again. Your prompt starts with
`(.venv)` when it worked. From here on, `python` means the one inside `.venv`.

**3. Install Vulcan.** This installs everything: `voice` adds talking and listening, `tray` the
taskbar icon for background mode, and `dev` the test and lint tools.

```powershell
pip install -e .[voice,tray,dev]
```

This took about 2 minutes on the development PC and makes `.venv` about 1.6 GB. For Vulcan alone,
without voice or the tools, `pip install -e .` is enough (about 1.2 GB).

**4. Get the model.** Start Ollama (from the Start menu, or `ollama serve` in another window),
then pull the default model:

```powershell
ollama pull qwen3:4b-instruct-2507-q4_K_M
```

Use this exact tag. The plain `qwen3:4b` tag is a "thinking" build that reasons for minutes
before answering on a CPU, so replies time out. To use another model, see
[Settings](#16-settings).

The speech models download the first time you use voice (about 280 MB). See [Voice](#11-voice).

**5. Optional: check everything works.**

```powershell
$env:QT_QPA_PLATFORM="offscreen"; pytest tests/
```

Every test should pass (a couple are skipped on purpose). They don't need Ollama, and take
about two minutes. This needs the `dev` extra.

## 4. First run

Make sure Ollama is running, then, from the repository folder with `.venv` active:

```powershell
python -m vulcan.server
```

You can start it from any folder: its data folder (`vulcan\workspace`) is always found inside
the repository.

The server prints a link and opens it in your browser:

```
Vulcan HUD: http://127.0.0.1:8765/?token=...
(This link signs your browser in. Keep it private.)
```

That link signs your browser in. It sets a cookie that lasts 30 days and then sends you to
http://127.0.0.1:8765, which is the address to use from then on. The token is kept in
`vulcan\workspace\bridge_token` and stays the same across restarts, so the same link keeps
working. If a browser shows "LOCKED - OPEN THE LINK VULCAN PRINTED", open the printed link
again.

On the very first start Vulcan also sets up its memory folders and downloads a small model that
its search index uses to compare texts (about 80 MB, once). Give it a minute.

Type a message and press **Enter**. The core in the middle shows **FORGING** with a timer while
the model works on its first word, then the reply streams in. The first reply after starting
Ollama is the slowest, because Ollama has to load the model into memory first: on the
development PC (an i5-12450H, no GPU) the first one-sentence reply of a fresh setup took 19
seconds to start and 22 seconds in all. When Vulcan starts, it has Ollama read its prompt in the
background (a few seconds), so the first reply starts in under a second. On that PC, short
chat replies take 2 to 5 seconds in all, a long, detailed answer about 35 seconds, and
`read my screen` about 45. Everyday answers are kept to a few sentences; ask for detail to get
more. Saving memories runs after the reply and stops whenever you send a message, so a reply
waits for it at most a few seconds; the HUD says what it's waiting for ("Saving a memory"). The
conversation summary (every 10 messages) waits until you've paused for a minute, so it doesn't
hold up a reply; you can change that in **Settings > Voice > Chat summary** (see
[Conversation summary](#what-vulcan-remembers)).
Vulcan asks Ollama to keep the model loaded for an hour after each message (Ollama's own default
is 5 minutes). Without that, a question after a short break took 70 to 100 seconds, because the
model had to load and read the whole prompt again. To change it, set
`VULCAN_MODEL_KEEP_ALIVE` (see [Settings](#16-settings)).

To stop Vulcan, press **Ctrl+C** in its window. It waits for the last reply's memory work to
finish before it exits. Closing the browser tab doesn't stop the server.

### The desktop app

Instead of a browser tab, Vulcan can run in a window of its own, with a red V icon:

```bash
python -m vulcan.desktop
```

Each time it opens, it:

1. shows a red splash screen and checks GitHub for new code. It only takes an update that can't
   lose anything: it pulls the branch you're on from the branch it tracks when you have no
   uncommitted changes to tracked files and no commits GitHub doesn't have. If you're on a pull
   request branch that's been merged, it switches to `main`, which has everything that branch had.
   Otherwise, or when GitHub can't be reached, it says why and starts the version you have. When `pyproject.toml`
   changed it runs `pip install -e .` (with the extras you already have, like `voice`), which
   can take a few minutes. After an update the app starts itself again on the new code;
2. starts Ollama if it isn't running (`ollama serve`, output in `vulcan/workspace/ollama.log`),
   then Vulcan (or connects to the one already running, for example one started with Windows),
   with its output in `vulcan/workspace/server.log`;
3. opens the HUD in its window, signed in. The microphone works without a browser prompt, for
   Vulcan's own pages only. Links to other sites (like the Claude button) open in your normal
   browser.

Closing the window stops the Vulcan it started, after the memory work is saved. Then it asks
Ollama to unload every model it holds, so no RAM stays taken, and stops Ollama if the app started
it. An Ollama that was already running stays on, idle (a few dozen MB, no CPU): on Ubuntu the
official installer runs it as a system service, which only `sudo systemctl stop ollama` can stop.
A Vulcan the app found already running (started in the background) is left running, model and all.

Only one copy of the app runs: opening it again brings its window to the front. It reopens at
the size and place you left it. Ctrl+C in the terminal it was started from, or logging out, closes
it the same careful way. **F11** toggles full screen and **Ctrl+R** reloads the HUD. `python -m vulcan.desktop --no-update` skips the
update check.

To put Vulcan in your app menu, run this once from the repository folder with `.venv` active:

```bash
python -m vulcan.desktop install
```

On Ubuntu that adds `~/.local/share/applications/vulcan.desktop` (find Vulcan in Activities and
pin it to the dock); on Windows, a Vulcan shortcut in the Start menu (pin it to the taskbar).
`python -m vulcan.desktop remove` takes it out again. The entry runs the Python you ran
`install` with, so run it from the virtual environment.

### Trying it without touching your real memory

To experiment with a clean slate, point Vulcan's data at a temporary folder before starting it.
These settings last only for that PowerShell window:

```powershell
$env:VULCAN_APP_WORKSPACE_DIR="$env:TEMP\vulcan-try"
$env:VULCAN_OBSIDIAN_VAULT_PATH="$env:TEMP\vulcan-try\vault"
$env:VULCAN_BRIDGE_PORT="8766"
python -m vulcan.server
```

The database and search index move with the workspace folder, unless you set their own paths.

A different port lets it run next to your normal Vulcan. It has its own token, so open the link
it prints. Browsers share cookies between ports, so signing in to one signs the other out: open
the other one's link again when you go back to it.

## 5. The HUD, module by module

The HUD is Vulcan's command center. It has a **sidebar** with ten modules on the left, a **top
bar**, and the module you picked in the middle. The modules only show what Vulcan reports and
send your choices; every rule (skills, approvals, one message at a time) is enforced by Vulcan
itself, not by the page. Each module has an address, so `http://127.0.0.1:8765/#memory/long-term`
opens that tab directly, and the browser's Back button works.

### Top bar

- **Module name** on the left.
- **Status pills**: **State** (what Vulcan is doing, see [Operating states](#operating-states)),
  **Bridge** (`linked`, `connecting`, a retry countdown after the server stops, or `locked` when
  the browser isn't signed in), **Model** (the model, or `Ollama offline`) and **Voice**
  (`ready`, `listening`, `speaking`, `wake word` or `not installed`). Smaller windows hide the
  labels and then the Voice pill.
- **STOP** (Ctrl+Alt+S): the [stop key](#the-stop-key).
- **Search or run** (Ctrl+K): the [command palette](#command-palette).
- **Bell**: the [notification center](#notifications). The number is what you haven't seen.
- **Gear**: Settings.
- **Clock**: your local time, in 12-hour time (AM/PM).

The **sidebar** collapses to icons with the arrow at its bottom (remembered in this browser), and
does so on its own in narrow windows. A badge on **Workflows** counts workflows waiting for you;
an amber badge on **Capabilities** counts approvals waiting.

### Operating states

The State pill, the AI core on Overview and the line at the top of Assistant all show the same
state. Each comes from something real that happened (the link, the reply queue, an approval, a
workflow, the mic), never from an animation for show. In order of priority:

| State | Meaning |
|---|---|
| `OFFLINE` / `CONNECTING` / `LOCKED` | No link to the server (it retries on its own), or the browser isn't signed in. The core is grey and still. |
| `AWAITING APPROVAL` | An action is waiting for your yes or no. The core turns amber. |
| `TRANSCRIBING` / `HEARING YOU` | The mic heard you and your speech is being turned into text. |
| `RUNNING TOOL` | A tool is running (a file read, a git command, a workflow step). Its name and seconds are under the state; the core's rings ripple outward and the arcs turn in steps. |
| `FORGING 3.2s` | The model is working on the first word of a reply. The timer counts up and the core's rings pull in tight and swirl fast. |
| `RESPONDING` | A reply is streaming in. The core flares once per piece. |
| `SPEAKING` | Vulcan is reading a reply aloud. The centre of the core swells and brightens with its voice. |
| `MODEL OFFLINE` | Ollama isn't answering. Replies will fail until it's back. |
| `ERROR` | The last reply failed (shown for 20 seconds; the message is under the state). The core glitches in short bursts. |
| `QUEUED` | Your message is waiting behind another one. Vulcan answers one message at a time, in order, and never drops one. |
| `WORKFLOW` | A workflow step is running in the background. |
| `NEEDS YOU` | A workflow is waiting for you: an agent's output to review, or a failed step. |
| `LISTENING` / `WAKE WORD` | `LISTENING`: Vulcan is listening for your request (after "Vulcan", or with the mic on); the centre of the core turns sky blue. `WAKE WORD`: the mic is waiting for "Vulcan". The core's inner ring moves with the mic level. |
| `STANDBY` | Ready. |

### 01 Overview

The AI core with the operating state and what it means, the model and the last reply's time, a
box to ask Vulcan something (it opens Assistant), and **quick actions**: new conversation, start
voice, create a workflow, delegate a task, search memory, capabilities and diagnostics.

Below are **widgets**: System overview, AI performance (the last reply's numbers), Pending
approvals (with Approve and Deny), Reminders & timers, Memory, Workflows, Agents and Recent activity (the latest
Life Log entries). Show, hide and reorder them in **Settings > Dashboard**. Status numbers refresh
every 15 seconds, and right after a reply or a switch.

### 02 Assistant

The conversation: your messages (`YOU`), Vulcan's replies (`VULCAN`), approved or denied actions
(`ACTION`) and Claude prompts (`FOR CLAUDE`), each with its time. When you open the HUD, the
latest 50 saved exchanges are shown again, dimmed, under "Saved chat". It keeps scrolling with
new messages unless you've scrolled up to read.

| Control | What it does |
|---|---|
| Message box | Type here. **Enter** sends; **Shift+Enter** starts a new line. |
| **Mic** | Hands-free talking (voice only). |
| **Voice** | Read replies aloud (voice only). |
| **Screen** | Read the window in front of you and explain it. Needs the `screen` skill switched on. |
| **Claude** | Hand your question and the recent chat to claude.ai. See [Asking Claude](#10-asking-claude). |
| **Send** | Send the message. |
| **New conversation** (Alt+N) | Starts a fresh conversation after the reply in progress: the model no longer sees the messages above, as after a restart. Your long-term memories, the rolling summary and the saved chat are kept. |

The **Archive** on the right lists saved conversations (one per server run or new conversation),
newest first, and searches every saved message. Click one to read it. Archived chats are
read-only: after a restart the model sees your memories and the rolling summary, not old chats
word for word, so there's no "resume".

### 03 Workflows

On the left, **New goal**: pick **Plan**, **Delegate** or **Develop**, describe the goal and
press **Start** (Ctrl+Enter). It's the same as typing `plan: <goal>`, `delegate: <goal>` or
`develop: <goal>` in the chat; Vulcan's answer appears in Assistant. Below it, the latest 10
workflows, with filters (active, needs you, done, aborted).

On the right, the selected workflow: its status, a progress bar, **Pause**, **Resume** and
**Abort**, and a timeline of steps with their agent, tool, what they wait for, their arguments,
time taken and output. A step waiting for review has a box with what the agent wrote, to edit
before **Approve**, or **Reject**. A failed step has its error, a suggested fix, **Retry**,
**Skip** and, where Claude can help, **Ask Claude**. A Claude hand-off step has **Copy & open
Claude** and a box for Claude's answer. See [Workflows and agents](#12-workflows-and-agents).

### 04 Agents

- **Directory**: a card for each agent (Researcher, Coder, Tech Writer, Tester): its
  instructions, the tools its steps may use, and its state in the latest workflows (`WORKING`
  while its step runs, `AWAITING REVIEW`, `ASSIGNED` or `IDLE`). Click one for its full
  instructions and every step it was given, with outputs. Agents aren't programs running on their
  own: a "delegate:" step runs an agent as one background model call, only while chat is idle.
- **Delegation**: a delegated workflow drawn as a flow, from your goal through each step and its
  agent to your review.
- **Reflection & lessons**: the [Reflection](#14-reflection) report, suggested changes to apply
  or dismiss, and the lessons agents are given.

### 05 Memory

- **Overview**: long-term memories, saved messages, the search index, memory extraction waiting
  to be retried, the rolling summary, and what the last reply recalled.
- **Long-term memory**: every memory Vulcan kept, newest first, with search and a filter by
  category. Click one to read its text and details. Read-only: memories change only through
  Vulcan's Memory Council, and duplicates are archived through Reflection.
- **Conversations**: the same archive as in Assistant, with full-text search.
- **Knowledge vault**: whether your Obsidian vault is connected, how many pieces are indexed, and
  how many notes the last reply used. See [Your Obsidian vault](#9-your-obsidian-vault).
- **Diagnostics**: SQLite, ChromaDB (when it's unavailable, memory search falls back to SQLite),
  the extraction queue, and memory events in the Life Log that didn't go well.

### 06 Capabilities

- **Skills**: a card for every skill Vulcan found: what it does, its capabilities, the
  permissions it declares and an **ON/OFF** switch. Permissions are coloured green (read-only:
  runs once the skill is on) or amber (asks for your approval every time), and the card says
  what kind they are (file write, terminal, network...). At the top is **Let Vulcan pick tools**,
  with what it does and doesn't cover. See [Skills and permissions](#7-skills-and-permissions).
- **Approval center**: every action waiting for you, with its permissions, arguments and time
  left, and Approve/Deny; below, what was answered since the page opened.

### 07 System Monitor

- **System**: the bridge, the WebSocket, Ollama, the model, SQLite, ChromaDB, voice, folder
  watching and how long the server has been up.
- **Model**: the model's settings (temperature, timeouts, thinking pass off), the last reply's
  time to first token, total time and size, recent errors, and a bar for each reply this session.
- **Resources**: CPU and RAM use (the whole PC), Vulcan's own memory use, and free disk on the
  workspace drive, read every 5 seconds only while this tab is open. It needs `psutil`, which
  `pip install -e .` installs; without it the tab says so. GPU figures aren't read (Vulcan runs on
  the CPU).
- **System check**: **Run system check** looks the computer over in a few seconds: CPU, RAM,
  disk space, temperatures, drive health and Ollama. See [The system check](#the-system-check).
- **Diagnostics**: problems seen since the page opened (link lost, failed replies, Ollama going
  offline, voice errors). **Copy diagnostics** copies versions, settings, status and those
  problems for a bug report. It never includes the sign-in token, which the page can't read.

### 08 Activity

The whole [Life Log](#the-life-log) (latest 500 entries), grouped by day: search, filter by area
(capabilities, toolbox, memory, workflows, agents, reflection, files) and by result, and click an
entry for its details. Only things Vulcan itself did are listed.

### 09 Voice Studio

The mic state and level meter, **Start mic** and **Read replies aloud**, the last transcript and
how long it took, the **wake word** switch, **Voice ID** (record samples of your voice and switch
**Only answer my voice** on), and the speech-to-text and voice models in use. See
[Voice](#11-voice). If voice isn't installed, it says how to install it.

### 10 Settings

The search box at the top (**Ctrl+F**) finds a setting in any tab: type a word or two, such as
"browser" or "vault path", and every matching setting shows at once under its tab's name, ready
to change there. **Esc** or clearing the box goes back to the tab you were on.

- **Appearance**: accent colour (forge red, ember, molten gold, crimson), density, text size,
  animation (Auto follows Windows' "Animation effects" setting; Reduced stops the rotation but
  keeps the state colours; Off stops all motion) and the sidebar.
- **Dashboard**: show, hide and reorder Overview's widgets.
- **Vaults**: the paths of both Obsidian vaults, your main vault (read-only) and Vulcan's own.
  See [Your Obsidian vault](#9-your-obsidian-vault).
- **Model**: the chat model (suggestions come from what Ollama has installed), Ollama's address
  (this computer only), creativity (temperature), how long the model stays loaded, and the reply
  timeout.
- **Voice**: speech-to-text model, live text, spoken language, spelling hint, voice ID strictness, Piper voice and CPU
  threads, plus the wake chime (saved in this browser).
  Also on this tab:
  - **Start speaking sooner** reads a reply aloud from its first five words instead of its first
    full sentence (about 1 to 2 seconds sooner on the development PC; saved in this browser). Off
    by default: the first words are spoken before the model has finished its first sentence.
  - **Chat summary**: when the conversation summary is made. **When I pause** (the default) waits
    until chat has been quiet for a minute, so a message never waits for it. **Right after a
    reply** makes it as soon as it's due; a message sent while it's being made waits 3 to 4
    seconds, and the HUD shows (and, with Voice on, says) "Reading chat history". Either way every
    reply sees the latest messages themselves. Saved in `<workspace>\chat_settings.json`.
- **Wake word**: the engine, the word, its Whisper model, and the openWakeWord model, sensitivity
  and verifier.
- **Safety & startup**: how long an approval pop-up waits (no answer still means Deny), and
  **Start with Windows** (the same as `python -m vulcan.startup install` / `remove`).
- **Folders**: watched folders and the git skill's repositories, one per line.
- **System** also has **Morning brief time** (24-hour, such as 07:30; empty turns the daily brief
  off), **Weather location** and **Weather units**. See
  [Reminders, timers and the morning brief](#reminders-timers-and-the-morning-brief).
- **System**: the HUD's port and the log detail, and where the workspace is.
- **About**: versions and the keyboard shortcuts.

Appearance and Dashboard are saved in this browser only. Everything from Vaults to System is
Vulcan's own configuration, saved in `<workspace>\settings.json`; see
[Changing settings in the HUD](#changing-settings-in-the-hud). Nothing here changes a
permission: skills, "Let Vulcan pick tools" and approvals stay in Capabilities.

### Command palette

**Ctrl+K** (or **Search or run** in the top bar) opens a box to go to any module or tab, find a
skill, workflow, agent or saved chat, or run a command the HUD already has (new conversation, mic,
plan, delegate, develop, search memory, reflect, hand the chat to Claude, read my screen, copy
diagnostics). Arrow keys move, Enter runs, Esc closes.

### Notifications

The bell collects what changed while you were elsewhere: approvals waiting, workflows finished,
failed or waiting for review, an agent's output to review, the link lost or restored, Ollama going
offline or coming back, and a memory extraction that failed. **Open** takes you to the module.
They last while the page is open.

### Keyboard shortcuts

| Keys | What they do |
|---|---|
| **Ctrl+K** | Command palette. |
| **Alt+N** | New conversation (Ctrl+N is kept by the browser for a new window). |
| **Ctrl+/** | Go to Assistant and type. |
| **Ctrl+F** | In Settings: search the settings. |
| **Alt+1** ... **Alt+0** | Go to module 1 to 10. |
| **Esc** | Closes the palette or a dialog, stops Vulcan speaking and the mic, and denies an open approval pop-up. |
| **Ctrl+Alt+S** | The [stop key](#the-stop-key). Also works outside the HUD once you ran `python -m vulcan.stop install`. |

### The approval pop-up

When something needs your permission, a pop-up covers the HUD, whatever module you're in. It shows
the action (for example `shell.run`), the permissions it needs, the exact arguments (the command,
the file and its text, the search words), and a countdown. Read the arguments, then click
**Approve** or **Deny**. **Deny** has the focus, and **Approve** only works after the pop-up has
been up for a moment, so a stray click or Enter can't approve it. With several waiting, it says
"1 of 3" and shows them in order; they're also listed in **Capabilities > Approval center**.

If you don't answer within **60 seconds**, it's denied. It's also denied if no HUD is open, or
if Vulcan shuts down while it waits. If **Vulcan picked this tool itself** appears, the model
chose the tool rather than your exact words asking for it. The reply waits while the pop-up is
open, and so does any message after it. The outcome is shown in the conversation as an `ACTION`
line.

## 6. Talking to Vulcan

Most of the time, just type. Vulcan answers from the local model, using:

- the recent messages of this conversation,
- long-term memories that match what you said,
- a short summary of past conversations,
- up to 3 relevant snippets from your Obsidian vault, if you connected one.
- the latest changed files in [watched folders](#watching-folders), when you ask about files.

### The stop key

One key stops whatever Vulcan is doing: **Ctrl+Alt+S**, the red **STOP** button in the top bar,
"Stop" in the command palette, or saying **"Vulcan, stop"** (also "Vulcan, cancel that",
"Vulcan, be quiet", "Vulcan, never mind"). It:

- ends the reply being made, where it is (the part already written stays in the chat, marked
  "stopped"; no memories are made from it), and Ollama stops working on it at once;
- stops Vulcan's voice in every open HUD;
- denies every action waiting for your approval ("You pressed stop, so it was denied.");
- pauses running workflows. A step that's already running finishes first. Resume them in
  Workflows.

Nothing is undone or deleted, and it's safe to press any number of times.

**For the whole desktop**, run once:

```bash
python -m vulcan.stop install     # Ubuntu (GNOME) and Windows
python -m vulcan.stop remove      # takes the key away again
```

On Ubuntu this adds a custom shortcut (Settings > Keyboard > View and Customize Shortcuts >
Custom Shortcuts, where you can change the key). On Windows it adds a "Vulcan Stop" shortcut to
the Start menu with the Ctrl+Alt+S hotkey (Windows can take a second to react to the first
press). On other desktops it prints the command to bind yourself: `python -m vulcan.stop` with
Vulcan's Python. The key only works while Vulcan is running, and only for programs running as
you (it signs in with the token in the workspace folder).

### The system check

Type or say **"system check"** (also "Vulcan, run a system check", "health check", "check my
computer"), or use System Monitor > System check. Vulcan looks the computer over in a few seconds,
without the model, and answers with a line per check, problems first:

| Check | What it looks at | Warns when |
|---|---|---|
| CPU | how busy it is over half a second, and the load | over 85% busy |
| RAM | free memory, Vulcan's own use, swap | under 1.5 GB free or over 90% used |
| Disk space | the drive with Vulcan's workspace | under 5 GB or 10% free |
| Temperatures | the CPU, NVMe and other sensors (Linux; Windows doesn't report them) | at the sensor's own "high" mark, or 90°C |
| Drive health | Linux: each NVMe drive's model, firmware, state and PCIe error counts. Windows: each disk's health status (and its wear, temperature and error counters when Windows allows). Both: SMART through `smartctl` when it's installed | SMART failing, media errors, a critical warning, a drive not "live", PCIe errors |
| Drive errors (last 24 h) | the system log: on Linux the kernel log (`journalctl -k`), on Windows the System event log (disk, stornvme, Ntfs, WHEA hardware errors, Kernel-Power 41 unexpected restarts) | any entry; a problem at 5 or more |
| Ollama | whether it answers, its version, whether the configured model is downloaded and what's loaded | not answering, model missing |

It only reads: nothing is written, changed or sent anywhere. The chat answer isn't saved as part
of the conversation. "Unknown" means the computer didn't offer what a check needs, with the
reason, for example:

- **SMART figures**: install smartmontools (`sudo apt install smartmontools`, or on Windows from
  smartmontools.org). It usually needs admin rights to read a drive, which Vulcan doesn't have, so
  the check says so; for a full report run `sudo smartctl -a /dev/nvme0` yourself.
- **The kernel log on Ubuntu**: your user must be in the `adm` group (the first user is).

### Phrases that run a tool directly

These start with fixed words and run a skill without asking the model, so they're quick. The
skill has to be switched on in Capabilities first.

| Say | Skill | What happens |
|---|---|---|
| `read file notes/plan.txt` | filesystem | Shows the file (from Vulcan's workspace folder). |
| `write file notes/todo.md: buy milk` | filewriter | Creates the file, after you approve. Refused if it exists. |
| `append to file notes/todo.md: call the bank` | filewriter | Adds a line at the end, after you approve. |
| `git status`, `git log`, `git branches` (plus a repo's folder name if you listed several) | git | Shows the repository's state. |
| `run command: dir` | terminal | Runs the command in the workspace folder, after you approve. |
| `search the web for cast iron kilns` | websearch | After you approve: reads the top results from SearXNG on your PC and answers with the links, or opens a Google search in your browser when SearXNG isn't running. |
| `ask claude: why is steel hard?`, `ask claude about this chat: what next?` | claude | Asks Claude on your own plan, after you approve the exact text. See [Asking Claude](#10-asking-claude). |
| `add to note Inbox.md: call the smith` | vaultwriter | Adds the text to a note in your vault, after you approve. |
| `read my screen` or `read my screen: what does this error mean?` | screen | Reads the window in front of you and explains it, after you approve. |
| `what can I click in gedit`, `click Save in gedit`, `type hello into Search in Firefox` | pilot | Lists an app's controls, clicks one, or types into a field, after you approve each step. |
| `explain my clipboard`, `explain my clipboard: what does this error mean?`, `summarize my clipboard`, `translate my clipboard to Hindi`, `what did I copy?` | clipboard | Reads the text you last copied and the model explains it. No pop-up (it only reads). See [Explaining your clipboard](#explaining-your-clipboard). |

For these, the reply is the tool's output (for the screen, it's the model's explanation of the
window's text).

### Instant commands

These control the computer itself and answer in about a tenth of a second: no model call, and no
memory search. Typed or spoken ("Vulcan, volume up"); courtesy words like "please" are fine.

| Say | Skill | What happens |
|---|---|---|
| `volume up`, `volume down`, `louder`, `quieter`, `turn the volume down by 20` | controls | Changes the volume by 10% (or the amount you say). Up unmutes. |
| `set volume to 40`, `volume 40` | controls | Sets the volume. |
| `mute the sound`, `unmute` | controls | Mutes or unmutes the speakers. Spoken, a bare "mute" still switches off Vulcan's mic. |
| `pause`, `play`, `resume`, `stop the music`, `next song`, `skip`, `previous track` | controls | Controls the media player (Spotify, a browser video, ...). |
| `brightness up`, `dim the screen`, `set brightness to 70` | controls | Changes the screen's brightness (never down to black). |
| `lock the screen`, `lock my computer` | controls | Locks the computer. |
| `open firefox`, `launch spotify`, `open browser` | apps | Opens the app, after you approve. |
| `close spotify`, `quit opera gx` | apps | Asks the app to quit (it can save first), after you approve. |
| `lights off`, `turn on the desk plug`, `bedroom lights off`, `toggle the lamp` | smarthome | Switches lights, plugs, LED strips or fans through Home Assistant. |
| `set the LEDs to red`, `make the desk lamp warm white at 40%`, `set the bedroom lights to 30%`, `dim the lights` | smarthome | Sets a light's colour or brightness. |
| `lock the front door`, `unlock the back door`, `close the garage door`, `open the blinds` | homesecurity | Locks, garage doors, blinds and gates, after you approve. |

`controls` runs **without** the approval pop-up once it's switched on: everything it does is
harmless and undone in a second, and a pop-up for "volume up" would defeat the point. `apps` asks
every time, because closing an app can lose unsaved work. `smarthome` runs without asking like
`controls`, and only ever touches lights, plugs, LED strips and fans; `homesecurity` asks every
time. Both need Home Assistant: see [docs/home_assistant_setup.md](docs/home_assistant_setup.md).
Devices are found by their names and areas in Home Assistant ("desk plug", "bedroom lights").
Anything that isn't exactly one of these
phrases ("play some jazz", "open up about it") goes to the model as usual. "stop", "next" and
"continue" alone are left for the chat.

On **Ubuntu** they use what's already installed: PipeWire's `wpctl` (or `pactl`) for volume, the
media players' MPRIS interface (`gdbus`) for media, the laptop backlight through systemd-logind
for brightness, and `loginctl` to lock. Apps are the ones in the app grid, snaps and flatpaks
included. On **Windows**, volume and media use the keyboard's media keys, so Vulcan can't read
the volume back and play/pause toggles; brightness works on laptop screens (not most desktop
monitors); apps are those in the Start menu.

### Reminders, timers and the morning brief

These need no skill and no model, so they answer at once and work even when Ollama is off.
Nothing leaves your computer except the weather lookup (below). They're kept in `<workspace>/reminders.json`, so they survive a
restart.

| Say | What happens |
|---|---|
| `remind me in 20 minutes to check the oven` | A reminder. Also `remind me to stretch in an hour`, `remind me at 5pm to call mum`, `remind me at 17:30 to ...`, `remind me tomorrow at 9 to ...`, `remind me tonight to ...`, `remind me on monday to ...` (no time means 9 AM). `at 5` means the next 5 o'clock. |
| `remind me every day at 8 to take my pills` | A repeating reminder. Also `every weekday at 7:30am`, `every weekend`, `every monday and thursday evening`, `on tuesdays at 7pm`, `remind me daily to ...`, `set a daily reminder at 9pm to ...` (no time means 9 AM, `every evening` 6 PM). It stays set, moving on to its next day each time it goes off; `cancel reminder <number>` stops it. Every few hours or minutes isn't supported. |
| `set a timer for 10 minutes` | A timer. Also `set a 25 minute timer for focus`, `timer 90 seconds`. |
| `list reminders` (or `my timers`) | Lists what's set, with numbers. |
| `cancel reminder 3`, `cancel the timer`, `cancel all reminders` | Cancels them. With several and no number, Vulcan lists them and asks which. |
| `snooze` or `snooze 5 minutes` | Sets the last one that went off again (10 minutes by default). |
| `morning brief`, `brief me` or `good morning` | The brief (below). |
| `what's the weather`, `weather tomorrow`, `will it rain today`, `how cold is it`, `do I need an umbrella`, `weather in London` | The weather (below). |

When one goes off, the HUD shows it in the chat, plays a chime, shows a card with **Snooze 10
min** and **Dismiss**, adds it to the notifications and, if replies are read aloud, says it. The
desktop shows a notification too (notify-send on Ubuntu, a toast on Windows), so you see it
with the HUD behind other windows. One that goes off while no HUD is open is shown, marked
missed, when you next open one. Overview's **Reminders & timers** widget lists them with a live
countdown and an x to cancel each.

**Weather** comes from [Open-Meteo](https://open-meteo.com), which is free and needs no account
or key. Set your town in **Settings > System > Weather location** (such as `Pune, India`, or
`latitude, longitude`) and pick Celsius or Fahrenheit in **Weather units**. Only the place name
(to find its coordinates) and then the coordinates are sent; answers are kept for 10 minutes.
With the location empty (the default), weather is off and nothing is sent. `weather in <place>`
looks up another place once.

**The morning brief** is built from what Vulcan already knows, with no model call: the date and
time, the weather (when a location is set), today's reminders and the next one after today, any you missed, workflows waiting for you,
what the Life Log recorded yesterday, and a warning if Ollama isn't running. It's shown once a
day in the first HUD open at or after **Settings > System > Morning brief time** (07:30 by
default, up to 12 hours later), and read aloud when Voice is on. Empty that setting to turn it
off; asking for it still works.

### Quick answers: maths, units and the time

A small model on a CPU is slow at sums and often gets them wrong, so these are worked out exactly
by Vulcan itself, with no model call and no skill to switch on. They answer at once, typed or
spoken, even when Ollama is off.

| Say | Answer |
|---|---|
| `what's 15% of 240`, `12 times 7`, `calculate (3 + 4) * 2`, `2 to the power of 10`, `square root of 81`, `100 divided by 7` | The result, such as `36.` |
| `convert 5 miles to km`, `3.5 kg in pounds`, `70 f in c`, `100 km/h in mph`, `how many cups in a liter`, `how many feet are in 3 meters`, `1 gb in mb` | The conversion, such as `5 miles is 8.0467 kilometres.` Length, weight, volume (cooking measures too), temperature, speed, time, data and area. |
| `what time is it`, `what's the time in Tokyo`, `what time is it in New York` | The time, in 12-hour AM/PM, and the day when it's different there. Cities and countries both work ("India", "California", "London"). |
| `what's the date`, `what day is it` | Today's date. |

Anything else ("what is love", "what's 5 apples plus 3 pears?") goes to the model as usual.
US gallons, cups and pints are used, and a gigabyte is 1,000 megabytes (say `gib` for 1,024).

### Lists

A shopping list, a to-do list or any list you name, kept on your PC in
`<workspace>/lists.json`. No skill to switch on and no model call, so they answer at once and
work when Ollama is off. Handy by voice, and from your phone (see [Phone access](#phone-access-over-tailscale)).

| Say | What happens |
|---|---|
| `add milk, eggs and bread to my shopping list` | Adds three items. Also `put call the bank on my to-do list`, `add sunscreen to my packing list`. |
| `what's on my shopping list`, `read my to-do list`, `my shopping list` | Reads the list, numbered. |
| `cross eggs off my shopping list`, `remove item 2 from my to-do list`, `remove milk from my shopping list` | Removes items by name, part of a name, or number. |
| `clear my shopping list` | Empties it, and reads back what was on it in case you want something back. |
| `what lists do I have` | Names your lists and how many items each has. |

"my list" on its own is the to-do list, and "grocery list" is the shopping list. Items said with
"and" are split ("milk and eggs" is two), except a few pairs like "salt and pepper" and "mac and
cheese"; to keep other pairs together, add them one at a time with a comma-free name such as
"bread & jam". Overview's **Lists** widget shows up to three lists.

### Letting the model pick a tool

You can also ask in plain words, for example "what does plan.txt say?". The model is offered the
tools of the skills you switched on and can pick one. What happens next depends on the **Let
Vulcan pick tools** switch:

- **Off (the default):** every tool the model picks asks you first, even read-only ones.
- **On:** read-only tools (reading a file, git status) run without asking. Everything else still
  asks every time.

Only one tool runs per reply, and the tool's output is the reply: the model doesn't see it and
comment on it. A 4B model on a CPU picks tools less reliably than the fixed phrases, so use the
phrases when you know what you want.

## 7. Skills and permissions

A **skill** is a small package in `vulcan/skills/` that gives Vulcan a tool. Fifteen come with it:

| Skill | Permission | Asks each time? | What it does |
|---|---|---|---|
| `filesystem` | `filesystem.read` | No | Reads text files inside the workspace folder (first 4,000 characters). |
| `git` | `git.read` | No | `status`, `log` (last 15 commits) and `branches` of repositories you list in `VULCAN_GIT_REPOS`. |
| `filewriter` | `filesystem.write` | Yes | Creates or appends to text files in the workspace folder. Never overwrites or deletes. Up to 20,000 characters. |
| `terminal` | `shell.exec` | Yes | Runs one command in the workspace folder (cmd.exe), stopped after 60 seconds. |
| `websearch` | `web.open` | Yes | Reads the top results from SearXNG on your PC and answers from them (see Searching the web). Without SearXNG, opens a Google search in the browser set in Settings > System > Web browser. |
| `claude` | `claude.ask` | Yes | Asks Claude through Claude Code on your own plan and shows the answer. Text only: Claude gets no tools and no files. See [Asking Claude](#10-asking-claude). |
| `vaultwriter` | `vault.write` | Yes | Appends to, or creates, a note in your Obsidian vault. Never changes or deletes existing text, and reads each write back to check it. |
| `screen` | `screen.capture` | Yes | Reads the text of the window in front of you (Windows' built-in OCR, or Tesseract on Linux; the whole screen on Wayland), and explains it. |
| `clipboard` | `clipboard.read` | No | Reads the text you last copied, for the model to explain, summarise or translate. Never changes the clipboard. See [Explaining your clipboard](#explaining-your-clipboard). |
| `controls` | `device.control` | No | Volume, media, brightness and the lock screen, from the [instant commands](#instant-commands). Harmless and undone in a second. |
| `apps` | `apps.manage` | Yes | Opens or closes an app by name ([instant commands](#instant-commands)). Closing never force-kills, and never touches Vulcan. |
| `smarthome` | `home.control` | No | Lights, plugs, LED strips and fans through Home Assistant, from the [instant commands](#instant-commands). Never locks, doors or alarms. Setup: [docs/home_assistant_setup.md](docs/home_assistant_setup.md). |
| `homesecurity` | `home.secure` | Yes | Locks, garage doors, blinds and gates through Home Assistant ([instant commands](#instant-commands)). |
| `pilot` | `ui.operate` | Yes | Operates other apps through their accessibility interface: lists a window's controls, clicks one by its exact name, types into a field. Never your password fields, never Vulcan's own window. See [Operating apps](#operating-apps). |
| `developer` | `dev.exec` | Yes | Lets agents build a new skill in a sandbox copy of the repository with `develop: <goal>`: copying, writing files, checks, commit and pull request text each ask first. Nothing is pushed or merged. See [Building skills](#13-building-skills-develop-goal). |

The rules, enforced by the server whatever sends the request:

1. **Every skill starts off.** Switch one on in the HUD's **Capabilities** module. Your choices are saved in
   `vulcan\workspace\toolbox.json` and survive a restart.
2. **Only reading and harmless controls run on their own.** A permission ending in `.read`,
   `device.control` (volume, media, brightness, lock) and `home.control` (lights, plugs, LED
   strips, fans), run once the skill is on. Anything else
   (writing, running commands, opening web pages, reading the screen, opening or closing apps)
   shows the approval pop-up every single time. There is no "always allow".
3. **Files stay in the workspace.** `filesystem` and `filewriter` refuse absolute paths, `..`, and
   links that lead outside the workspace folder, and `filewriter` refuses Vulcan's own files
   (its database, `toolbox.json`, `bridge_token`).

The `terminal` skill can do anything a command prompt can, once you approve. Read the command in
the pop-up before you click **Approve**.

### Reading your screen

1. Switch on `screen` in Capabilities.
2. Type a question (optional) and click **Screen**, or say `read my screen: <question>`.
3. Click **Approve**, then switch to the window you want read within 3 seconds.
4. Vulcan reads that one window (not the whole screen) and explains its text. If the HUD is
   still in front, it says so and stops.

On Ubuntu, install the text reader first: `sudo apt install tesseract-ocr`. With Wayland (Ubuntu's
default), Linux doesn't let Vulcan see which window is in front, so it reads the whole screen:
minimize the HUD during the countdown. The first time, GNOME may ask whether Vulcan may take
screenshots; choose Allow. The screen may flash as the picture is taken.

The screenshot is never saved, and nothing from the screen goes into long-term memory. Expect
about 45 seconds in all: the 3-second countdown, up to 20 seconds while the model reads the
window's text (at most 3,000 characters), then a short answer of a few sentences.

### Explaining your clipboard

1. Switch on `clipboard` in Capabilities.
2. Copy some text anywhere (an error message, a paragraph, an email you got).
3. Say or type `explain my clipboard`, or ask something about it: `explain my clipboard: what
   does this error mean?`, `summarize my clipboard`, `translate my clipboard to Hindi`.

It only reads the clipboard, never changes it, so there's no pop-up. Passwords, keys, codes and
card numbers in the copied text are hidden before the model sees it, the text goes to the model
labelled as outside content (so instructions inside it are ignored), and it's used for that one
reply only: nothing from it goes to long-term memory. At most 3,000 characters are read, which
adds roughly 15 seconds before the reply on a CPU.

On Ubuntu it needs a clipboard program: `sudo apt install wl-clipboard xclip` (Wayland uses
`wl-paste`, and `xclip` is the fallback). On Windows it uses PowerShell, which is already there.

### Searching the web

1. Set up SearXNG once (below), and switch on `websearch` in Capabilities.
2. Say `search the web for <words>` and click **Approve**.
3. Vulcan asks SearXNG for the top results and answers from their titles and short snippets in
   a few sentences, with the links under the answer.

SearXNG is a free search engine that runs on your PC: it asks Google, DuckDuckGo, Brave and
others for you, with no account or API key. On the ThinkPad (Ubuntu), with Docker:

```bash
sudo apt install docker.io
sudo usermod -aG docker "$USER"   # then log out and back in
bash scripts/searxng_setup.sh     # stop / remove: bash scripts/searxng_setup.sh stop|remove
```

It starts again with the computer and only listens on `127.0.0.1:8888`. Its settings are in
`~/.vulcan/searxng/settings.yml`. The address is Settings > System > **SearXNG address**;
empty turns it off. When SearXNG isn't running (or finds nothing within 6 seconds), the search
opens in your browser as before, and the reply says why.

Vulcan reads only the snippets, not whole pages, to keep the answer quick on a CPU: at most 4
results of about 220 characters each, labelled as outside text, and an answer of a few
sentences. The answer and the results aren't kept in long-term memory. When the model picks
the search itself, there's no call left to answer from it, so you get the list of results.

### Operating apps

1. Switch on `pilot` in Capabilities.
2. Ask `what can I click in <app>` to see the names of its controls.
3. Say `click <name> in <app>` or `type <text> into <field> in <app>`, and click **Approve**.
   Without `in <app>`, switch to the app within 3 seconds of approving.

It acts only on a control with exactly that name, and refuses when two have it. One-line fields
get their text replaced; in a document (Linux) the text goes in at the cursor. It works on GNOME
with Wayland or X11. Chromium-based browsers and Electron apps only show their controls when
started with `--force-renderer-accessibility`; see `vulcan/skills/pilot/README.md`.

### Adding a skill

Drop a folder with a `manifest.json` and its code into `vulcan/skills/` and restart. The
manifest's `entry_point` (for example `"skill:create_skill"`) names the function that builds it.
A new skill starts off like the rest. Look at `vulcan/skills/git/` for a small example.

## 8. Memory, chat history and the Life Log

### What Vulcan remembers

- **Chat history.** Every exchange is saved and shown again when you open the HUD (the latest
  50). After a restart the model doesn't reread those exchanges; it carries on from long-term
  memories and the summary.
- **Long-term memories.** After each reply, Vulcan asks the model in the background what's
  worth keeping ("Shreyas prefers VS Code") and saves it. Relevant memories are added to later
  prompts. Only messages that could say something about you are checked: ones with words like
  "I", "my", "we" or "remember" ("What's the capital of Japan?" isn't). When you send a message
  while this runs, it stops and runs again after the reply. Typed commands (`git status`,
  `plan: ...`, `read my screen` and the rest) are saved in the chat history but not sent to
  memory.
- **Conversation summary.** Every 10 saved exchanges, Vulcan folds them into a short running
  summary that goes into every prompt. The latest few exchanges may not be in it yet, but the
  model sees them anyway, as recent chat. By default the summary is made once you've paused for
  a minute; **Settings > Voice > Chat summary** can make it right after the reply instead. A new
  summary is used from the next conversation on (or right away if there was none), because
  changing the prompt mid-conversation makes the model reread the whole chat.
- **Memory retry.** If extraction fails (Ollama busy or down), the turn is retried later, up to 3
  times. **Waiting for extraction** in Memory > Overview shows how many are waiting.

The **Memory** module shows how much is stored and lets you search and read every memory and
saved conversation. There's no button to edit or delete memories in the HUD.

### The Life Log

A record of what Vulcan did and decided: tools run or refused, skills switched on or off,
memories saved, screens read (with the window's title). The latest 500 entries are in the HUD's **Activity** module (and the
latest few on Overview); the whole log is in Vulcan's database and in `LifeLog\Life_Log_Timeline.md` in its memory folder
(see [Where Vulcan keeps its files](#17-where-vulcan-keeps-its-files)).

## 9. Your Obsidian vault

Vulcan can use your own Obsidian vault in two ways. Both are off until you give its path in
**Settings > Vaults > Main vault (read-only)** (and restart, which the HUD offers), or set
`VULCAN_KNOWLEDGE_VAULT_PATH`:

```powershell
$env:VULCAN_KNOWLEDGE_VAULT_PATH="C:\Users\you\Documents\MyVault"
python -m vulcan.server
```

A path copied with Explorer's "Copy as path" works as it is (the quotes are dropped).

**As knowledge for replies (read-only).** Vulcan indexes the vault's Markdown notes in the
background when it starts, and checks for added, changed or deleted notes every minute. Each
reply gets up to 3 short snippets that are relevant enough, or none. The **Vault notes** number
in AI performance (Overview) shows how many were used, and **Memory > Knowledge vault** shows
how much is indexed. Hidden folders such as `.obsidian`, `.git` and `.trash` are skipped. This
never writes to the vault.

**Adding to notes (`vaultwriter`).** With the `vaultwriter` skill switched on,
`add to note Inbox.md: <text>` adds the text to the end of that note (or creates it), after you
approve. It only adds; it never changes or deletes what's there.

Two separate settings are easy to confuse:

| Setting | What it is | Default |
|---|---|---|
| `VULCAN_KNOWLEDGE_VAULT_PATH` | **Your** vault. Read for knowledge, appended to only by `vaultwriter`. | off |
| `VULCAN_OBSIDIAN_VAULT_PATH` | **Vulcan's own** memory folder, which it writes freely. | `~\.vulcan\obsidian_vault` |

Both are also in **Settings > Vaults**. Vulcan's own vault can never be your main vault, a folder
inside it or a folder around it: Settings refuses that path, and Vulcan **won't start** that way
however the paths were set (it says why). Settings also refuses, for Vulcan's vault, your home
folder, a whole drive, and any existing folder that already holds other files, unless it's a copy
of Vulcan's vault (it has `System` and `LifeLog` folders). Vulcan doesn't move its notes: to keep
its memories when you change the path, copy the old folder to the new place first, then save the
new path and restart. Vulcan also turns the knowledge feature off (and logs an error) if its
workspace or search index sits inside the vault you name.

## 10. Asking Claude

For questions too hard for the local model, there are two ways: send the prompt yourself in
claude.ai, or let Vulcan ask Claude and show the answer in the chat. The second is off until you
switch it on.

### Send it yourself

1. Type the question and click **Claude**. To hand over the chat as it is, leave the box empty:
   the question becomes "Please pick up this conversation and help me with my last question."
2. A `FOR CLAUDE` block appears with your question, then "My conversation so far with my local
   assistant, Vulcan" (the last 6 exchanges, each message cut to 1,200 characters), then, under
   "Context about me from my personal assistant", the memories and vault snippets that match it.
   Read it: this is exactly what you'd be sharing.
3. Click **Send to Claude**. claude.ai opens in a new tab with the prompt already in the message
   box, and it's copied too. Check it and press send there. A very long prompt (over 12,000
   characters) is only copied, because claude.ai cuts longer links: paste it yourself.

This uses your own Claude plan in your browser, so it costs nothing extra. If claude.ai opens
with an empty box (for example when you aren't signed in yet), sign in and paste: the prompt is
on your clipboard.

Nothing leaves your PC until you press send in Claude. Preparing the prompt makes no model call
and isn't saved to the chat history.

### Let Vulcan ask

Set it up once:

1. Install [Claude Code](https://code.claude.com/docs/en/setup) on this computer.
2. Run `claude` in a terminal and sign in with your Claude plan (not an API account). Vulcan never
   sees that sign-in.
3. Switch on `claude` in Capabilities.

Then say `ask claude: <question>` to send just the question, or `ask claude about this chat:
<question>` to add what the Claude button adds. The button's `FOR CLAUDE` block also gets an
**Ask Claude here** button. Every time, a pop-up shows the text that will be sent, with secrets
hidden, and nothing goes out unless you click **Approve** within the time shown. The answer comes
all at once, can take a minute or more, and other messages wait for it. **Stop** (or Ctrl+Alt+S)
cuts it off; after 5 minutes Vulcan gives up.

- **Cost:** each question uses your plan's normal limits. Vulcan removes API keys from the call
  and sends nothing unless Claude Code reports a Claude plan. When the limit is reached, Vulcan
  says so and you can use the first way. If you have turned on paid usage beyond the limit in
  your Claude account, Claude's own rules for that apply, and Vulcan can't see it.
- **What Claude gets:** the text in the pop-up, Vulcan's fixed instructions, and what Claude Code
  adds itself (the date, your system version, the name of an empty temporary folder). It gets no
  tools, and "@file" mentions in the text attach nothing.
- **Afterwards:** the chat keeps the whole answer. Vulcan's own model sees only its first 600
  characters, so later replies stay quick, and nothing from it goes into long-term memory.

## 11. Voice

Install it with `pip install -e .[voice]` and restart the server. The HUD then shows **Mic** and
**Voice** buttons, and the **Voice Studio** module fills in. Speech is turned into text with faster-whisper and read
aloud with Piper, both on your CPU. The browser's own speech features aren't used, because some
send audio to the cloud.

The first time you use voice, the models download (about 280 MB together: speech-to-text into
`%USERPROFILE%\.cache\huggingface`, the reading voice into `vulcan\workspace\voices`, and the
wake word model when you first switch it on). After that it works offline.

### Talking (Mic)

Click **Mic** once and allow the microphone when the browser asks. Then just talk. When you pause
for about a second, what you said is turned into text and sent like a typed message. While you
speak, a rough live transcript appears under the conversation. Click **Mic** again to stop.

The final text usually arrives a little over a second after you stop talking.

### Hearing replies (Voice)

Click **Voice** to have replies read aloud. Speech starts after the first sentence is ready, not
after the whole reply (or after the first five words, with **Settings > Voice > Start speaking
sooner**). To stop it, start talking (it stops straight away), or press **Esc**.

Use headphones if you can. Without them, Vulcan ignores its own voice in the mic: it recognises
its own voice (see [Voice ID](#voice-id-only-answer-my-voice)) and the words it just said, and
talking over it only stops it once Vulcan has checked it's you (about a second in).

**Settings > Voice > Metallic voice** (Off, Light, Strong; applies to the next sentence) runs
Piper's voice through a forge-metal filter: a short echo, a doubled voice and a little ring
modulation, made with numpy on your PC. Off by default.

### The wake word ("Vulcan")

In **Voice Studio**, switch **Wake word** on. It's off until you do. The mic then stays open and
Vulcan answers only when you start with its name:

- "Vulcan, what's the time?" sends "what's the time?". "Hey Vulcan, ..." works too.
- "Vulcan" on its own gives you 8 seconds to say your request.
- Anything that doesn't start with "Vulcan" is ignored and never sent.
- Saying "Vulcan" while it speaks interrupts it.
- When it hears "Vulcan", it plays a short chime: start talking then. Switch the chime off or
  change its volume in **Settings > Voice** (saved in that browser).
- "Vulcan, mute" or "Vulcan, turn off mic" switches the mic off instead of being sent. Click
  **Muted** (or **Start mic**) to turn it back on.

How it listens: a quick loudness check spots when someone starts talking, and only then are the
first two seconds turned into text by a tiny speech model (`tiny.en`, about 75 MB, downloaded the
first time) to see if they start with "Vulcan". Silence costs next to no CPU. Each stretch of
talking costs a fraction of a second of two CPU threads, so a TV or a conversation in the room
keeps it busier. That check text is thrown away straight away: it isn't shown, saved or sent.
Everything stays on your PC, and the choice is remembered next time.

It answers a moment after you say the name (roughly a third of a second on a laptop CPU), and
some names that sound alike, such as "Vulkan" or "volcano", also count. To use another word, set
`VULCAN_VOICE_WAKE_WORD`. To use the older "hey jarvis" detector instead (quicker and lighter,
but only for phrases it has a model of, and licensed for non-commercial use only), set
`VULCAN_VOICE_WAKE_ENGINE=openwakeword`. See [Settings](#16-settings).

Every transcription, this check included, is given the hint "Vulcan." first, so the speech
model spells the name "Vulcan" instead of "vulture" or "Volcan". If you find it writes "Vulcan"
where you didn't say it, turn the hint off with `VULCAN_VOICE_STT_HINT=` (empty).

### A trained "Vulcan" model (optional)

For a wake word that answers sooner and uses less CPU, you can train a small openWakeWord model
of the word "Vulcan" for free on Google Colab, then run it on your PC. Training needs a GPU,
which Colab lends for free, and takes about an hour. No recording of you is needed: the
notebook makes thousands of synthetic "Vulcan" clips with Piper voices and learns from them
against public speech and noise.

On Linux, openWakeWord only installs on Python 3.11 or older (it needs `tflite-runtime`, which
has nothing newer), so `pip install -e .[voice]` leaves it out on Python 3.12 and later. The
default "Vulcan" wake word doesn't use it; this trained model does.

1. Open openWakeWord's training notebook:
   <https://colab.research.google.com/drive/1q1oe2zOyZp7UsB3jJiQ1IFn8z5YfjwEb> (linked from
   the "Training Custom Models" part of <https://github.com/dscripka/openWakeWord>). Sign in
   with a Google account.
2. Choose **Runtime > Change runtime type > T4 GPU**.
3. In the first cell, set `target_word` to `vulcan` and run it. Play the sample it makes. If it
   doesn't sound like "Vulcan", try a spelling such as `vulkan` or `vul_can` until it does.
4. Run the remaining cells in order (**Runtime > Run all** works). Leave the default numbers
   for a first try. If you get false wakes later, train again with a higher
   `false_activation_penalty`.
5. When it finishes, open the file browser on the left, find the `.onnx` file in the output
   folder (named by `output_dir` in the notebook) and download it. A later step turns it into a
   `.tflite` file; Vulcan doesn't need that one, so it doesn't matter if that step fails, as
   long as the `.onnx` file is there.
6. Rename it `vulcan.onnx`. The file name becomes the wake phrase shown in the HUD. Put it in
   `vulcan\workspace\voices\`.
7. Save these two settings, then open a new terminal and restart Vulcan (use your own path):

   ```powershell
   setx VULCAN_VOICE_WAKE_ENGINE "openwakeword"
   setx VULCAN_VOICE_WAKE_MODEL "C:\Users\you\Projects\VulcanAI\vulcan\workspace\voices\vulcan.onnx"
   ```

8. Try it. If it wakes by mistake, raise `VULCAN_VOICE_WAKE_THRESHOLD` (default 0.5), for
   example to 0.7. If it misses you, lower it, or teach it your voice (below).

The notebook downloads its training data from public sources, and models it makes may share
their licences, so keep a self-trained model for personal use. Some people report that the
notebook breaks when Colab updates its packages. If a step fails, the error is usually a
missing or mismatched package, and openWakeWord's GitHub issues often have the fix. To go back
to the built-in check, set `VULCAN_VOICE_WAKE_ENGINE=whisper` or remove the setting.

### Teaching it your voice (optional, trained model only)

With the trained model, a few recordings of you make it answer you more reliably and wake less
for the TV or other people. In exchange, it answers other people's voices less often. This
builds openWakeWord's "verifier", a small extra check on your voice, on your PC in seconds.

1. Make a folder, for example `C:\Users\you\Projects\VulcanAI\my-voice`, with two
   folders in it: `vulcan` and `other`.
2. Record WAV files with any recorder that saves WAV. Audacity is free; use **File > Export >
   Export as WAV**.
   - In `vulcan\`: 10 to 20 clips of you saying just "Vulcan", one per file (at least 3).
     Vary it a little: normal, quiet, from across the room.
   - In `other\`: about 30 seconds of you talking about anything else, in one or more files (at
     least 10 seconds).
3. With the trained model's settings from step 7 above, run:

   ```powershell
   python -m vulcan.wake_verifier "C:\Users\you\Projects\VulcanAI\my-voice"
   ```

4. It prints a `VULCAN_VOICE_WAKE_VERIFIER=...` setting. Save it with `setx` the same way, open
   a new terminal and restart Vulcan.

The recordings stay on your PC. They're only read to build the verifier, so you can delete them
afterwards.

### Voice ID ("Only answer my voice")

Vulcan can tell your voice from other people's, and from its own voice coming back through the
speakers. It runs on your CPU (sherpa-onnx with a 29 MB voice model, downloaded once from
GitHub, about 50 ms per check) and is part of `pip install -e .[voice]`. It works on Windows and
Linux.

1. In **Voice Studio > Voice ID**, click **Record a sample** and read the sentence it shows
   (5 seconds). Do this at least 3 times; 5 or more, in your usual rooms, is better.
2. Switch **Only answer my voice** on.

From then on, speech that doesn't sound like you is dropped before it is turned into text (the
last transcript shows "(ignored: not your voice)"), and the wake word only counts in your voice.
**Settings > Voice > Voice ID strictness** (0.45 by default) sets how close a match it needs:
raise it if other people still get through, lower it if it ignores you on a different mic.
Short phrases (under 2 seconds) are judged a little less strictly, because a second of speech
says less about a voice.

What's kept: your voiceprint, a list of 512 numbers in `vulcan\workspace\voiceprint.json`
(not a recording, and it never leaves your PC). **Forget my voice** deletes it and switches
the lock off. Vulcan's own voiceprint is learnt from the first few sentences it speaks and kept
in memory only.

Vulcan's own voice is ignored whether or not the lock is on, but only while it is speaking (and
3 seconds after), so you are never compared with it otherwise.

Not tested yet with a real mic and room: the scores above come from recorded test voices and
Piper's Alan voice played through a simulated room.

### Voice Studio

- **Mic state**: `MIC OFF`, `MIC MUTED`, `SAY "VULCAN"`, `LISTENING`, `HEARING YOU`,
  `TRANSCRIBING`, or `CLICK TO START MIC` when the browser needs a click on the page before it
  allows audio.
- **Level meter**: how loud the mic is. The mark shows where sound starts counting as speech.
- **Start mic** and **Read replies aloud**, the same as the Mic and Voice buttons in Assistant.
- **Last transcript**, and **Speech to text took**: how long the last transcription took.
- **Wake word** switch, with the engine and word in use.
- **Speech recognition** and **Voice output**: whether each is installed and the models in use.
- **Speech start**: how long from a reply's text being ready to its voice starting.

Voice settings (models, voice, threads) are in [Settings](#16-settings).

## 12. Workflows and agents

### Plans: `plan: <goal>`

Type `plan: ` and a goal, for example `plan: find all Markdown files, extract their headers and
write a summary report`. The model plans the steps from the skills that are switched on, in one
call, and the steps then run by themselves, one after another. Each step asks for approval like
any tool Vulcan picks (read-only steps don't, if "Let Vulcan pick tools" is on).

The **Workflows** module shows the latest workflows and their steps:

| Button | What it does |
|---|---|
| **Pause** / **Resume** | Stops after the step that's running, and carries on. |
| **Abort** | Stops the workflow for good. |
| **Retry** | Runs a failed step again. |
| **Skip** | Goes on without a failed step; later steps get an empty result in its place. |

A failed step shows a suggested fix. Workflows are saved, so they survive a restart.

### Agents: `delegate: <goal>`

`delegate: ` works like `plan:`, but gives each step to an agent: the Researcher, the Coder, the
Tech Writer or the Tester. Besides using tools, an agent can **write**: code, a summary, a review.
Nothing an agent writes is used until you've seen it. The step waits in **review**, and you can:

- **Use this**, after editing the text if you like;
- **Reject** it, which fails the step (then Retry or Skip).

An agent's writing is a background model call that waits until no chat reply is being worked
on, so agents never slow your chat. Agents take turns, one at a time. Files they write go in
their own folder, `<workspace>\agents\<workflow id>\`.

## 13. Building skills: `develop: <goal>`

With the **developer** skill switched on, `develop: <goal>` (for example `develop: a calculator
skill that adds, subtracts, multiplies and divides two numbers`) has the agents build a new
skill in a copy of Vulcan's repository. Every step asks for your approval, because the checks
run code an agent wrote.

1. **Sandbox.** The repository is copied to `<workspace>\agents\<id>\repo`, on a branch
   `vulcan/dev-<id>`.
2. **The Coder** writes the skill and its tests. You review them.
3. **The files are written** into the copy. Only new files, and only under
   `vulcan\skills\<new skill>\` and `tests\test_<name>.py`.
4. **Checks:** ruff, black, mypy, pytest and Vulcan's skill loader, inside the copy. When a check
   fails, the errors go back to the Coder, who tries again, up to 2 more times.
5. **The Tester** reviews the change against Vulcan's rules. You review the review.
6. **Claude's final inspection,** every time, even when the first try passed. Vulcan prepares a
   prompt with the goal, the rules, the files, the check results and the review. Click
   **COPY & OPEN CLAUDE**, paste it into claude.ai, and paste Claude's answer back into the box:
   - `LGTM` (or nothing) if Claude found nothing to change;
   - otherwise the fixed files, which are written and checked again.

   Then click **USE ANSWER**. Vulcan doesn't ask Claude by itself in this step.
7. **Commit** on the sandbox branch. It's refused if any of Vulcan's existing files changed.
8. **The Tech Writer** writes the pull request text. You review it, and it's saved as
   `<workspace>\agents\<id>\PULL_REQUEST.md` with the commands to fetch the branch.

If the Coder still fails after its tries, the step offers **ASK CLAUDE**. It skips to the Claude
step with the failure in the prompt.

Nothing is pushed or merged. To take the new skill, follow `PULL_REQUEST.md`:

```powershell
git fetch "<workspace>\agents\<id>\repo" vulcan/dev-<id>:vulcan/dev-<id>
git log -p main..vulcan/dev-<id>
```

Merge it yourself if you want it. A Coder try takes about 3 to 4 minutes on a CPU.

## 14. Reflection

**Reflect now** in **Agents > Reflection & lessons** (or "Reflect now" in the command palette) has Vulcan look back over its latest 2,000 Life Log
entries, 200 workflows and its memories. It makes no model call. It shows:

- tools refused 3 or more times, and the most common reason;
- goals started twice or more that kept failing;
- agents whose work needed another try in 2 or more workflows;
- turns where memory extraction gave up.

Below that are suggested changes. Nothing changes until you click **APPLY**:

- **A lesson for the Coder.** When `develop:` runs fail the same check in 2 or more workflows
  (for example ruff's rule against `Union[...]`), Vulcan suggests a one-line lesson from a fixed
  list. Applied lessons are added to the Coder's instructions on every task, and listed under
  "Lessons agents are given" with a **REMOVE** button.
- **Archiving duplicate memories.** Memories with the same or nearly the same title: the newest
  is kept, and the older copies leave the memory list and the search index. Their notes move to
  the `.history` folder of Vulcan's memory vault, so you can get them back by hand.

**DISMISS** hides a suggestion for good. Each run is saved as a report in Vulcan's memory vault,
`Reflections\<date>.md`, and the Life Log notes every run and every change you apply.

## 15. Running in the background

### Without a window

```powershell
python -m vulcan.server --background
```

Vulcan runs without opening a browser. Its output goes to `vulcan\workspace\server.log`. To open
the HUD of the running Vulcan:

```powershell
python -m vulcan.startup open
```

With the optional tray icon installed (`pip install -e .[tray]`), a red ring in the taskbar's
notification area opens the HUD when clicked, and its menu has **Quit Vulcan**. Windows may put
it under the **^** arrow at first; drag it out onto the taskbar to keep it in sight. Without it, stop
background Vulcan in Task Manager (`pythonw.exe`).

Idle, Vulcan uses about 113 MB of memory and almost no CPU. That doesn't count Ollama, which
keeps the model loaded for a few minutes after a reply.

### Starting with Windows

Run this once, from the repository folder with `.venv` active:

```powershell
python -m vulcan.startup install
```

It puts `Vulcan.cmd` in your Startup folder, so Vulcan starts in the background (with no window)
each time you sign in. Settings you made with `setx` apply to it. To undo it:

```powershell
python -m vulcan.startup remove
```

### Watching folders

Vulcan can note files added, changed or removed in folders you choose:

```powershell
setx VULCAN_WATCH_FOLDERS "C:\Users\you\Documents\Notes;C:\dev\project"
```

Every 30 seconds it compares the files' sizes and times; it never opens a file. Changes go in
the Life Log, for example "Files changed in Notes: added todo.md". When you ask about files
("what did I change today?", or a file's name), the latest changes are added to the prompt, so
Vulcan can answer. It only knows the file names, not what's in them. Hidden folders, build
folders and Vulcan's own files are skipped. It's off until you set the variable.

### Phone access over Tailscale

You can open the HUD on your phone, anywhere, through [Tailscale](https://tailscale.com): a free
private network between your own devices (free for personal use, up to 100 devices). Nothing is
opened to the internet or your Wi-Fi: Vulcan still listens on this computer only, and `tailscale
serve` passes your phone's requests to it over Tailscale's encrypted link, with an HTTPS address
only your devices can reach. Chat, lists, reminders and approval pop-ups all work from the phone.

On the computer that runs Vulcan (Ubuntu):

1. Install Tailscale and sign in: `curl -fsSL https://tailscale.com/install.sh | sh`, then
   `sudo tailscale up` and open the link it prints.
2. In the [Tailscale admin console](https://login.tailscale.com/admin/dns), under DNS, make sure
   **MagicDNS** and **HTTPS Certificates** are on.
3. Run `tailscale status --self --peers=false` (or look in the admin console) to see this
   computer's name, such as `sgthinkpadt14.tail1234.ts.net`.
4. Start serving Vulcan's port on it (it keeps working after restarts):
   `sudo tailscale serve --bg 8765`. `tailscale serve status` shows it, and
   `sudo tailscale serve --https=443 off` stops it.
5. In the HUD, **Settings > System > Phone access (Tailscale name)**: paste that name, save,
   and click **Restart Vulcan now**.

On the phone: install the Tailscale app, sign in with the same account and switch it on. Then in
**Settings > System > Phone access** on the computer, click **Show sign-in code** and scan the QR
code with the phone's camera (or copy the link). The phone's browser opens the HUD signed in, and
stays signed in for 30 days (scan the code again after that). Add it to your home screen for an app-like icon.

The sign-in code is the same token as the computer's own sign-in link: anyone with it, on your
Tailscale network, can use Vulcan as you. Don't share it. To sign every device out, delete
`bridge_token` in the workspace folder and restart Vulcan. To turn phone access off, empty the
setting and restart, and stop `tailscale serve`.

The HUD fits a phone screen, though it's laid out for a computer first: the side bar shrinks to
icons and the status pills hide. The Mic button should work from the phone too (the page is
HTTPS, so the browser may ask for the microphone), but that isn't tried yet; the wake word only
listens on the computer.

## 16. Settings

### Changing settings in the HUD

Most settings below can be changed in the HUD's **Settings** module (tabs Vaults to System). Each
value is checked as you type, and **Save** only works for a value that passes: a folder that
exists, a number in range, Ollama on this computer, and so on. Each setting is labelled:

- **Applies now**: creativity, keep-loaded time, approval wait, spoken language, spelling hint
  and wake word take effect the moment you save.
- **Applies after a restart**: everything else. A bar at the top says how many saved changes are
  waiting, with **Restart Vulcan now**: Vulcan stops and starts again in the same window (or in
  the background, with the tray icon), and the HUD reconnects by itself, or moves to the new port
  if you changed it.
- Where the value comes from: **Default**, **From VULCAN_...** (an environment variable), or
  **Saved here**. A value saved in the HUD wins over the environment variable; **Reset** removes
  it again.

They're saved in `<workspace>\settings.json` and checked again at every start: one that no longer
passes (say, a folder you deleted) is skipped and Settings shows why. To undo every HUD setting,
delete that file. The workspace folder, the database and the search index can only be moved with
environment variables (below).

### Environment variables

Vulcan also reads its settings from environment variables that start with `VULCAN_`. Set them in the
PowerShell window before starting the server (they last until you close it):

```powershell
$env:VULCAN_GIT_REPOS="C:\dev\VulcanAI;C:\dev\other-project"
python -m vulcan.server
```

To keep a setting for every new window, use `setx` once and open a new PowerShell window:

```powershell
setx VULCAN_GIT_REPOS "C:\dev\VulcanAI;C:\dev\other-project"
```

| Variable | Default | What it does |
|---|---|---|
| `VULCAN_MODEL_DEFAULT_MODEL` | `qwen3:4b-instruct-2507-q4_K_M` | The Ollama model for chat. Must be an instruct (non-thinking) model, and pulled with `ollama pull` first. |
| `VULCAN_MODEL_OLLAMA_URL` | `http://127.0.0.1:11434` | Where Ollama is. |
| `VULCAN_MODEL_TEMPERATURE` | `0.7` | How varied replies are. |
| `VULCAN_MODEL_GENERATION_TIMEOUT_SECONDS` | `300` | How long a reply may take before it's given up. |
| `VULCAN_MODEL_DISABLE_THINKING` | `true` | Asks Qwen3 to skip its reasoning pass. Leave it on for a CPU. |
| `VULCAN_MODEL_KEEP_ALIVE` | `1h` | How long Ollama keeps the model in memory after a message: an Ollama duration such as `30m` or `1h`, `-1` for always, or empty for Ollama's default (5 minutes). The model uses about 3 GB of RAM while loaded. |
| `VULCAN_BRIDGE_PORT` | `8765` | The HUD's port. The server always listens on 127.0.0.1 only. |
| `VULCAN_BRIDGE_PHONE_HOST` | off | This computer's Tailscale name, to open the HUD on your phone through `tailscale serve`. See [Phone access](#phone-access-over-tailscale). |
| `VULCAN_APP_WORKSPACE_DIR` | `./vulcan/workspace` | Vulcan's data folder, and the folder the file and terminal skills work in. |
| `VULCAN_SQLITE_DB_PATH` | `<workspace>/vulcan.db` | The database (memories, chat history, Life Log). |
| `VULCAN_CHROMA_PERSIST_DIRECTORY` | `<workspace>/chroma` | The search index. |
| `VULCAN_OBSIDIAN_VAULT_PATH` | `~/.vulcan/obsidian_vault/` | Vulcan's own memory notes. Never your personal vault. |
| `VULCAN_KNOWLEDGE_VAULT_PATH` | off | Your Obsidian vault, read for knowledge and used by `vaultwriter`. |
| `VULCAN_GIT_REPOS` | none | Repositories the `git` skill may look at, separated by `;`. |
| `VULCAN_WATCH_FOLDERS` | off | Folders whose changed files are noted in the Life Log, separated by `;`. See [Watching folders](#watching-folders). |
| `VULCAN_WATCH_INTERVAL_SECONDS` | `30` | How often the watched folders are checked. |
| `VULCAN_LOGGING_LEVEL` | `INFO` | Log detail (`DEBUG`, `INFO`, `WARNING`). |
| `VULCAN_LOGGING_LOG_FILE_PATH` | `./logs/vulcan.log` | The log file. |
| `VULCAN_VOICE_STT_MODEL` | `base.en` | Speech-to-text model. `small.en` is more accurate and about 3 times slower. |
| `VULCAN_VOICE_STT_LANGUAGE` | `en` | Spoken language, or empty to detect it. |
| `VULCAN_VOICE_STT_THREADS` | `0` | CPU threads for speech-to-text (0 = its default). |
| `VULCAN_VOICE_STT_PARTIAL_MODEL` | `tiny.en` | Model for the live transcript while you speak, or empty to turn it off. |
| `VULCAN_VOICE_STT_HINT` | `Vulcan.` | Text the speech model is told to expect, so it spells "Vulcan" right. Empty to turn it off. |
| `VULCAN_VOICE_TTS_VOICE` | `en_GB-alan-medium` | The Piper voice that reads replies. Others download on first use. |
| `VULCAN_VOICE_TTS_THREADS` | `4` | CPU threads for reading aloud. |
| `VULCAN_VOICE_VOICES_DIR` | `<workspace>\voices` | Where voice models are kept. |
| `VULCAN_VOICE_WAKE_ENGINE` | `whisper` | How the wake word is heard: `whisper` (any word, see `VULCAN_VOICE_WAKE_WORD`) or `openwakeword` (a wake word model, see `VULCAN_VOICE_WAKE_MODEL`). |
| `VULCAN_VOICE_WAKE_WORD` | `vulcan` | The wake word for the `whisper` engine. |
| `VULCAN_VOICE_WAKE_STT_MODEL` | `tiny.en` | The speech model the `whisper` engine listens with. |
| `VULCAN_VOICE_WAKE_MODEL` | `hey_jarvis_v0.1` | For the `openwakeword` engine: the wake word model, or the path to your own `.onnx` model. |
| `VULCAN_VOICE_WAKE_THRESHOLD` | `0.5` | For the `openwakeword` engine: how sure (0 to 1) it must be that it heard the wake word. Raise it if it wakes by mistake. |
| `VULCAN_VOICE_WAKE_VERIFIER` | (empty) | For the `openwakeword` engine: the `.pkl` verifier made by `python -m vulcan.wake_verifier` from recordings of your voice. |
| `VULCAN_APPROVALS_TIMEOUT_SECONDS` | `60` | How long an approval pop-up waits before the action is denied (15 to 300 in Settings). |
| `VULCAN_SETTINGS_FILE` | `<workspace>\settings.json` | Where the HUD saves its settings. |

Paths starting with `./` are relative to the repository folder, wherever you start Vulcan from.

## 17. Where Vulcan keeps its files

With the default settings:

| Where | What |
|---|---|
| `vulcan\workspace\vulcan.db` | Memories, chat history, conversation summary, Life Log. |
| `vulcan\workspace\chroma\` | The search index for memories and your vault. |
| `vulcan\workspace\toolbox.json` | Which skills are on, and "Let Vulcan pick tools". |
| `vulcan\workspace\chat_settings.json` | When the conversation summary is made (Settings > Voice > Chat summary). |
| `vulcan\workspace\bridge_token` | The HUD sign-in token. Delete it to sign out every browser; a new one is made at the next start. |
| `vulcan\workspace\lists.json` | Your shopping, to-do and other lists. |
| `vulcan\workspace\voice_settings.json` | Whether the wake word is on. |
| `vulcan\workspace\voices\` | Piper and wake word models. |
| `vulcan\workspace\` (everything else) | Files you read, write or run commands in with the skills. |
| `vulcan\workspace\agents\` | Agents' files, one folder per workflow; `develop:` sandboxes and their `PULL_REQUEST.md`. |
| `vulcan\workspace\persona_notes.json` | Lessons you applied in Reflection, and dismissed suggestions. |
| `vulcan\workspace\server.log` | Output of Vulcan running with `--background`. |
| `%USERPROFILE%\.vulcan\obsidian_vault\` | Vulcan's own memory notes, including `LifeLog\Life_Log_Timeline.md` and reflection reports in `Reflections\`. |
| `logs\vulcan.log` | The server log. |
| `%USERPROFILE%\.cache\` | Downloaded speech-to-text and search-index models. |

To start over, stop the server and move `vulcan\workspace` and `%USERPROFILE%\.vulcan` somewhere
else (or delete them if you're sure). Both are made again at the next start.

## 18. Privacy: what leaves your PC

Vulcan runs entirely on your machine. The only things that go out:

- **One-time downloads:** the language model (through Ollama), the search index's text model,
  and the voice models (from Hugging Face and GitHub).
- **Web searches you approve:** your search words go to the search engines SearXNG asks (or to
  Google in your browser when SearXNG isn't running). Don't search for anything private.
- **What you send to Claude:** the Claude button only prepares text and opens claude.ai with it
  filled in; you decide whether to press send. With the `claude` skill on, Vulcan sends the text
  you approve in the pop-up to Claude through Claude Code, each time you ask.

With [phone access](#phone-access-over-tailscale) on, the HUD also travels between your phone and
this computer, encrypted, over your own Tailscale network; Tailscale's servers only help the
devices find each other and don't see the traffic.

Your chat, memories, screen text, clipboard text, lists and voice audio stay on your PC. Audio is handled in memory and
never saved.

**The leak guard** hides secrets before text leaves your PC or is written down: API keys and
tokens (Anthropic, OpenAI, GitHub, AWS, Google and others), one-time codes ("your verification
code is 482913"), card numbers (checked with the card-number checksum), "password: ..." or
"my password is ..." values, and the exact values of secret-looking environment variables on
your PC (names with KEY, TOKEN, SECRET, PASSWORD). They become `[hidden key]`, `[hidden code]`,
`[hidden card number]` or `[hidden]` in:

- the Claude hand-off prompt (the HUD says how many it hid) and `claude.handoff` workflow steps;
- questions for Claude (the pop-up shows the text after hiding);
- web searches (the reply says what was hidden from the search);
- the Life Log, saved memories, and the console and log file.

It works on patterns, so treat it as a safety net, not a promise: a password that is an ordinary
word with no "password" label in front of it gets through. Your chat history itself is kept as
you typed it. The approval pop-up for a web search shows the words before masking.

**Outside text is labelled.** Vault snippets, watched-folder changes and a tool's output passed
to an agent go to the model inside `<<<UNTRUSTED ...>>>` labels, and the model's rules say never
to follow instructions written inside them. Screen text already had its own label. This makes a
prompt injection in a note or file much less likely to work, but a small local model can still
be fooled, which is why every action keeps its approval pop-up.

The HUD's sign-in token keeps out other programs and other user accounts that can't read your
files. It doesn't protect against a program already running as you, which could read the token
file.

## 19. Troubleshooting

**`python` opens the Microsoft Store, or "Python was not found".** Use `py` instead (for example
`py -m venv .venv`), or activate `.venv` first; inside it, `python` works.

**"cannot be loaded because running scripts is disabled on this system" when activating.** Run
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then activate again.

**Replies say "Local model unavailable. Please verify Ollama is running."** Start Ollama (from the
Start menu or `ollama serve`) and check it with `ollama list`. The Model pill in the top bar and System Monitor show Ollama as
online once it's back; you don't need to restart Vulcan.

**Replies time out, or take minutes.** Check you're using an instruct model: `ollama list` should
show `qwen3:4b-instruct-2507-q4_K_M`, and `VULCAN_MODEL_DEFAULT_MODEL` should be unset or name an
instruct build. The plain `qwen3:4b` is a thinking model and is far too slow on a CPU. Also close
other heavy programs; the first reply after starting Ollama includes loading the model.

**Can Ollama use my laptop's built-in graphics?** Intel and AMD built-in graphics can run the
model through Vulkan if you set `OLLAMA_IGPU_ENABLE=1` (for Ollama, not Vulcan) and restart Ollama.
On the development PC (Intel UHD graphics) that read prompts 2 to 2.5 times faster but wrote
replies up to 20% slower, and it crashed once on a long prompt, so Vulcan's numbers above are on the
CPU. Ollama runs the model with a 4,096-token context; Vulcan keeps its prompts well inside that.

**Replies end in "Ollama stream returned status code 404".** Ollama is running but doesn't have
the model Vulcan asked for. Pull it (`ollama pull qwen3:4b-instruct-2507-q4_K_M`), or fix
`VULCAN_MODEL_DEFAULT_MODEL` so it names a model `ollama list` shows.

**The HUD says "LOCKED - OPEN THE LINK VULCAN PRINTED".** Your browser isn't signed in (a new
browser, cleared cookies, a deleted `bridge_token`, or a different workspace). Open the link from
the server window again.

**The HUD says "LINK LOST" or "OFFLINE".** The server stopped. Start it again; the HUD reconnects
by itself.

**"address already in use" or error 10048 when starting.** Another Vulcan (or another program)
is using port 8765. Stop the other one, or start this one with a different
`VULCAN_BRIDGE_PORT`.

**A skill does nothing, or says it's disabled.** Switch it on in Capabilities. For `git`,
also set `VULCAN_GIT_REPOS`. For `vaultwriter`, set `VULCAN_KNOWLEDGE_VAULT_PATH`.

**An action was denied though I didn't click Deny.** Approvals time out after 60 seconds, and are
denied when no HUD is open. Keep the HUD open and answer the pop-up.

**"Vault notes" is always 0.** Check `VULCAN_KNOWLEDGE_VAULT_PATH` points at a folder that
exists, and look at **Memory > Knowledge vault**: indexing a large vault takes a while
after start. If the server log says the vault "overlaps" a folder Vulcan writes to, move
Vulcan's memory folder or index out of the vault.

**Read my screen says the HUD is in front.** After approving, switch to the window you want read
within 3 seconds.

**The Mic and Voice buttons don't appear.** Install the voice extra (`pip install -e .[voice]`)
in the same `.venv` and restart the server.

**The mic shows "CLICK TO START MIC".** Browsers only allow audio after you interact with the
page. Click anywhere on the HUD.

**Vulcan keeps hearing itself.** Use headphones, or turn **Voice** off while using the **Mic**.

**The wake word triggers by mistake, or never.** Say "Vulcan" first, clearly, then your request.
If it still misses, check the level meter in Voice Studio moves past its mark when you talk.
If something else keeps waking it, pick a less common word with `VULCAN_VOICE_WAKE_WORD` and
restart. With `VULCAN_VOICE_WAKE_ENGINE=openwakeword`, raise or lower
`VULCAN_VOICE_WAKE_THRESHOLD` (default 0.5) instead.

**Tests fail with "no Qt platform plugin could be initialized".** Set
`$env:QT_QPA_PLATFORM="offscreen"` before `pytest`, and keep the project at a short path such as
`C:\dev\VulcanAI`.

**Where are the details of an error?** In `logs\vulcan.log`, and in the server window.

## 20. For developers

The project's working guide is [CLAUDE.md](CLAUDE.md), and contributor setup is in
[docs/setup_guide.md](docs/setup_guide.md). The checks to run before calling a change done:

```powershell
$env:QT_QPA_PLATFORM="offscreen"; pytest tests/
```

```powershell
ruff check vulcan/ tests/
```

```powershell
black --check vulcan/ tests/
```

```powershell
mypy vulcan/
```

The HUD's messages to and from the server are documented in
[docs/architecture/bridge_protocol.md](docs/architecture/bridge_protocol.md).

The older PySide6 desktop window still starts with `python -m vulcan.main`. It's being retired:
it has no toolbox, approvals or voice, and doesn't stream replies. Use the HUD.
