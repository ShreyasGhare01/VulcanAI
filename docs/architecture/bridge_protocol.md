# Bridge Protocol

The bridge is a small FastAPI + WebSocket server between a browser front end (the HUD) and
Vulcan's cognitive loop. Code: `vulcan/bridge/server.py`. Entry point: `python -m vulcan.server`.

It uses the same core as the PySide6 app (`vulcan/app.py: build_core`), so memory, the model and
the cognitive-loop rules are identical in both.

## Running it

```powershell
ollama serve                      # if Ollama isn't already running
python -m vulcan.server           # prints the HUD link and opens it
```

The server prints a link like `http://127.0.0.1:8765/?token=...` and opens it in your browser.
That link signs the browser in (see "Access token" below); after that, http://127.0.0.1:8765 opens
the browser HUD, a command center with ten modules (Overview, Assistant, Workflows, Agents,
Memory, Capabilities, System Monitor, Activity, Voice Studio, Settings; described in MANUAL.md):
streamed chat with a live "forging" timer while the model works on its first token, an operating
state worked out from real events, telemetry, skills you can switch on and off, approvals, a
"Claude" button that prepares a question for you to paste into claude.ai, and optional hands-free
voice (see "Local voice" below).

The HUD is plain HTML, CSS and JavaScript modules in `vulcan/bridge/static/` (`index.html`,
`hud.css`, `views.css`, `hud.js` and `js/`), with no build step. It holds no authority: every rule
is enforced by the server, and its own preferences (accent, density, widgets) are kept in the
browser's localStorage and never include permissions.

Set `VULCAN_BRIDGE_PORT` to use another port. Stop the server with Ctrl+C (or Ctrl+Break); it lets
memory extraction for the last reply finish before exiting.

## HTTP endpoints

| Method and path | Response |
|---|---|
| `GET /` | The HUD (`vulcan/bridge/static/index.html`) for a signed-in browser; otherwise HTTP 401 and a "locked" page. |
| `GET /?token=...` | Signs the browser in: sets the access cookie and redirects (303) to `/`, so the token leaves the address bar. A wrong token gets 401. |
| `GET /static/...` | The HUD's CSS and JS. HUD files are sent with `Cache-Control: no-cache`. |
| `GET /health` | `{"status": "ok"}` once the server is up. Makes no model call. |
| `GET /status` | `{"ollama_online": bool, "model": str, "pending_memory": int, "memories": int, "saved_turns": int, "db_bytes": int, "memory_vectors": int \| null, "vault_chunks": int \| null, "summary_updated": float \| null, "life_log": [{"timestamp": float, "action": str, "result": str}]}` for a signed-in client; otherwise HTTP 401. |

| `GET /hud/life_log?limit=200` | `{"entries": [{"id": int, "timestamp": float, "subsystem": str, "action": str, "result": str, "summary": str, "correlation_id": str \| null, "metadata": {...}}]}`: Life Log entries, newest first (`limit` 1-500). The HUD's Activity module. |
| `GET /hud/memories` | `{"memories": [{"uuid", "title", "category", "memory_type", "importance", "confidence", "version", "source", "created_at", "updated_at"}]}`: the long-term memory catalog, most recently updated first (at most 500). |
| `GET /hud/memories/{uuid}` | One memory: the fields above plus `text` (from Vulcan's memory vault, cut at 4000 characters), `metadata` and `relationships`. 404 for an unknown one. |
| `GET /hud/conversations?q=` | `{"current": str, "conversations": [{"session_id", "created_at", "updated_at", "active_model", "turns", "first_message"}]}`: saved conversations (one per session), newest first (at most 200); with `q`, only those with a message containing it (any case). `current` is the session the model is in now. |
| `GET /hud/conversations/{session_id}` | `{"turns": [{"user", "assistant", "timestamp"}]}`: that conversation's saved exchanges, oldest first. |
| `GET /hud/agents` | `{"agents": [{"name", "title", "prompt", "capabilities"}]}`: the agent personas (`vulcan/agents/personas/`). |
| `GET /hud/system` | Versions, `started_at`, `workspace_dir`, `bridge_port`, the model settings (`name`, `ollama_url`, `temperature`, timeouts, `thinking_off`), `knowledge_vault` (bool), `folder_watch` (folder count), the voice settings, and `resources`: `{"available": bool, "cpu_percent", "cpu_count", "ram_total", "ram_used", "ram_percent", "process_rss", "disk": {"total", "used", "free"}}`, or `{"available": false, "reason": str, "disk": ...}` without `psutil`. No secrets. |
| `GET /hud/system_check` | The system check (`vulcan/services/system_check.py`, a few seconds, read only): `{"ran_at": float, "took_ms": int, "platform": str, "overall": "ok" \| "warn" \| "bad" \| "unknown", "checks": [{"id": "cpu" \| "ram" \| "disk" \| "temps" \| "drives" \| "drive_log" \| "ollama", "name": str, "status": "ok" \| "warn" \| "bad" \| "unknown", "summary": str, "details": [str]}]}`. |
| `POST /stop?source=key` | The stop key (`python -m vulcan.stop`, which sends the token as the cookie): ends the reply being made, denies every action waiting for approval, pauses running workflows and sends `stopped` to every HUD. Returns `{"reply_stopped": bool, "approvals_denied": int, "workflows_paused": int}`. 401 without the token, 403 for a foreign `Origin`. |
| `GET /voice/status` | `{"stt": bool, "tts": bool, "stt_model": str, "tts_voice": str, "partials": bool, "wake": bool, "wake_enabled": bool, "wake_phrase": str}`: what is installed, whether live text is on, and whether the wake word is installed and switched on. Also starts loading (and running once) the models in the background. |
| `POST /voice/transcribe` | Body: 16 kHz mono 16-bit little-endian PCM (at most 30 s). Returns `{"text": str}` (`""` for silence or noise). With `?partial=1`: live text for speech still going on, from the smaller model; `{"text": null}` means the previous live-text request is still running. |
| `POST /voice/speak` | Body: `{"text": str}` (at most 1000 characters). Returns `audio/wav`. |
| `POST /voice/wake` | Body: `{"enabled": bool}`. Switches the wake word on or off and saves the choice in `<workspace>/voice_settings.json`. Returns `{"wake_enabled": bool}`; 503 if the wake word engine's package (faster-whisper, or openwakeword) isn't installed. |
| `WS /voice/wake` | While the wake word is on: binary messages of 16 kHz mono 16-bit PCM in (the HUD sends 80 ms at a time); `{"type": "ready"}` once the model is loaded and `{"type": "wake", "score": float}` each time the phrase is heard, out. Closed with 1008 while the wake word is off. |

| `GET /hud/settings` | The Settings module: `{"settings": [{"key", "group", "label", "help", "kind", "live", "choices", "min", "max", "optional", "value", "running", "base", "source": "default" \| "env" \| "hud", "env", "env_set", "pending", "problem"}], "file", "restart_available", "restart_pending", "next_port"}`. `value` is what the next start uses, `running` what's in use now; folder lists are lists. |
| `POST /hud/settings` | Body (JSON): `{"changes": {key: value or null}, "dry_run": bool}`. `null` removes the saved value (back to the environment variable or default). Checked by `vulcan/config/settings.py`: 422 `{"errors": {key: message}}` and nothing saved if any change fails; 400 for an unknown key or a bad body. Otherwise saved to `<workspace>/settings.json`, live settings applied, a Life Log entry written, and the new `GET /hud/settings` returned (`{"ok": true}` for a dry run, which saves nothing). |
| `GET /hud/models` | `{"models": [str]}`: the models Ollama has installed (empty when it's offline). |
| `GET /hud/startup`, `POST /hud/startup` | `{"supported": bool, "installed": bool}`: whether Vulcan starts with Windows. POST `{"enabled": bool}` installs or removes `Vulcan.cmd` in the Startup folder (`vulcan/startup.py`); 409 off Windows. |
| `POST /hud/restart` | Body `{}`. Stops the server so `python -m vulcan.server` builds Vulcan again in the same process with the saved settings; returns `{"restarting": true, "port": int}` (the port it will listen on). 409 when the bridge wasn't started by `python -m vulcan.server`. |

The `/hud/*` endpoints other than the Settings ones only read (code: `vulcan/bridge/hud_routes.py`):
nothing in them changes anything, runs a tool or calls the model. The Settings endpoints
(`vulcan/bridge/settings_routes.py`) change only what's listed above, and a POST must also be sent
as `application/json` (415 otherwise). They need the access cookie (401 without it) and refuse
a request whose `Origin` isn't local (403). `cpu_percent` is measured since the previous call (the
HUD reads `/hud/system` every 5 s only while System Monitor > Resources is open).

The `/voice/*` endpoints need the access cookie (401 without it) and refuse a request whose
`Origin` isn't local (403; the wake word socket refuses the handshake). A bad body gets 400 and audio over the limit 413, both with
`{"error": str}`; 503 means the voice packages aren't installed (or a voice couldn't be
downloaded).

`pending_memory` is the number of turns waiting in the offline memory queue (turns whose memory
extraction failed and will be retried, at most 3 times). `memories` counts long-term memories,
`saved_turns` the saved chat exchanges, and `db_bytes` is the SQLite database's size on disk.
`memory_vectors` is how many memories are in the Chroma search index and `vault_chunks` how many
chunks of the personal vault are; each is `null` when Chroma isn't available (memory search then
falls back to SQLite) or, for `vault_chunks`, when the vault feature is off. `summary_updated` is
when the rolling summary of past conversations was last updated (Unix seconds), or `null` before
the first one. `life_log` holds the latest 8 Life Log entries, newest first (`timestamp` in Unix seconds).

## WebSocket `/ws`

All messages are JSON objects with a `type`.

### Client → server

```json
{"type": "user_message", "id": "42", "text": "What's my favorite editor?"}
```

- `id` is chosen by the client and echoed on every message about that reply. Any JSON value works;
  strings are recommended.
- `text` must be a non-empty string.

```json
{"type": "skill_toggle", "id": "skill-1", "skill": "filesystem", "enabled": true}
```

- Enables or disables a skill. The choice is saved (`<workspace>/toolbox.json`) and survives a
  restart. The server answers with a fresh `toolbox` message, or an `error` with this `id` for an
  unknown skill or a non-boolean `enabled`.
- Handled as soon as it arrives, not queued behind replies.
- Only clients that passed the Origin check can send it, so a web page on another site can't
  switch a skill on.

```json
{"type": "auto_tools", "id": "skill-auto-1", "enabled": true}
```

- Switches "Let Vulcan pick tools" on or off (see "Tools the model picks" below). Saved in
  `<workspace>/toolbox.json` with the skills, so each workspace keeps its own setting; off by
  default. Answered with a fresh `toolbox` message, or an `error` for a non-boolean `enabled`.
  Handled right away, and only from clients that passed the Origin check.

```json
{"type": "chat_settings", "id": "cs-1", "summary_when_idle": true}
```

- Chooses when the rolling conversation summary is updated: `true` (the default) waits until chat
  has been quiet for 60 seconds, so a new message doesn't wait behind it; `false` updates it right
  after the reply that makes it due. Saved in `<workspace>/chat_settings.json`. Answered with a fresh
  `toolbox` message (its `summary_when_idle` field), or an `error` for a non-boolean `summary_when_idle`. Handled right away.

```json
{"type": "claude_handoff", "id": "h1", "text": "Help me plan my thesis", "include_chat": true}
```

- Builds a prompt for the user to send in claude.ai (the HUD's "Claude" button): the question,
  with `include_chat` (optional, default false) the latest saved exchanges, plus the long-term
  memories and vault snippets relevant to it. The server answers with a `claude_handoff`
  message, or an `error` for empty `text` or an `include_chat` that isn't a boolean.
- Makes no model call, sends nothing off the machine and isn't saved to the chat history. It is
  handled right away, not queued behind replies.

```json
{"type": "approval_response", "id": "a1", "request_id": "3f2c...", "approved": true}
```

- The user's answer to an `approval_request`. Handled right away (the action is holding up a
  reply). An `error` comes back if `request_id`/`approved` are missing or wrong, or if that request
  is no longer waiting (already answered, timed out).
- Only clients that passed the Origin check can send it, so a web page on another site can't
  approve anything.

```json
{"type": "workflow_action", "id": "wf-1", "workflow_id": "3f2c9a1b7e4d", "action": "retry", "step_id": "s2"}
```

- Controls a workflow (see `workflows` below). `action` is `pause`, `resume`, `abort`, `retry` (a
  failed step), `skip` (a failed or waiting step; later steps get an empty result in its place),
  `approve` (a step in `review`; an optional `text` replaces what the agent wrote; for a
  `claude.handoff` step, `text` is Claude's answer, pasted by the user), `reject` (a step in
  `review`; it fails) or `claude` (a failed step: hand it to the workflow's Claude hand-off step,
  with the failure added to the prompt). `step_id` is needed for every action but `pause`,
  `resume` and `abort`. Pause and abort take effect when the step that's
  running finishes. Handled right away; the answer is the next `workflows` message, or an `error`
  with this `id` when the action doesn't apply (unknown workflow, already finished, ...).

```json
{"type": "new_conversation", "id": "conv-1"}
```

- Starts a new conversation: the model's chat context starts empty, as after a restart. Long-term
  memories, the rolling summary and the saved chats are kept, and later exchanges are saved under
  the new session. Queued like a `user_message` (so a reply in progress finishes first), makes no
  model call, and is answered with `conversation_started`.

```json
{"type": "reflect", "id": "refl-1"}
{"type": "reflection_action", "id": "refl-2", "action": "apply", "proposal_id": "9b1c0e2f4a6d"}
{"type": "reflection_action", "id": "refl-3", "action": "remove_note", "persona": "coder", "note": "..."}
```

- Reflection (ROADMAP Phase 8). `reflect` looks over the Life Log, the saved workflows and the
  memory catalog (no model call) and answers with a `reflection` message; the report is also
  saved in Vulcan's memory vault (`Reflections/<date>.md`). `reflection_action` applies or
  dismisses a proposal (`apply`, `dismiss` with its `proposal_id`) or removes a lesson
  (`remove_note` with `persona` and `note`), and answers with a fresh `reflection`. An `error`
  comes back for an unknown action or a proposal that isn't suggested any more. Both are handled
  right away, not queued behind replies.

```json
{"type": "reminder_action", "id": "rem-1", "action": "snooze", "reminder_id": 3, "minutes": 10}
{"type": "reminder_action", "id": "rem-2", "action": "cancel", "reminder_id": 4}
```

- The HUD's reminder buttons. `cancel` removes a reminder or timer that hasn't gone off; `snooze`
  sets one that just went off again, `minutes` (1 to 1440, default 10) from now. Answered with
  `reminder_result`; the list itself comes in the next `reminders`. Handled right away. Setting,
  listing and cancelling also work as `user_message` text ("remind me in 10 minutes to ...",
  "set a timer for 5 minutes", "list reminders", "cancel reminder 3", "snooze", "morning brief"),
  answered without a model call (`vulcan/services/reminders.py`).

```json
{"type": "stop", "id": "stop-1", "source": "button"}
```

- The stop key from the HUD (`source`: `button`, `key`, `voice`, `palette`; at most 20
  characters). Handled right away, never queued: same as `POST /stop`, and answered with
  `stopped` to every client. A reply that was being made ends with `reply_end` carrying
  `"stopped": true`.

### Server → client

| Message | When |
|---|---|
| `{"type": "status", "ollama_online": true, "model": "...", "pending_memory": 0, ...}` | Once, right after the connection is accepted. Same fields as `GET /status`. |
| `{"type": "history", "turns": [{"user": "...", "assistant": "...", "timestamp": 1765000000.0}]}` | Once, right after `status`. The latest 50 saved exchanges across all sessions, oldest first (`timestamp` is Unix seconds). Empty on a fresh install. |
| `{"type": "toolbox", "skills": [{"name": "filesystem", "version": "0.1.0", "description": "...", "capabilities": ["filesystem.read"], "permissions": [{"name": "filesystem.read", "consequential": false}], "enabled": false}], "auto_tools": false, "summary_when_idle": true}` | Once, right after `history`, and in answer to each `skill_toggle`, `auto_tools` and `chat_settings`. Every discovered skill, its declared permissions and whether it's enabled, whether "Let Vulcan pick tools" is on, and whether the conversation summary waits for a pause. |
| `{"type": "workflows", "workflows": [{"id": "3f2c9a1b7e4d", "goal": "...", "status": "running", "created_at": 1765000000.0, "updated_at": 1765000005.0, "log": [{"t": 1765000000.0, "message": "Planned 3 steps."}], "steps": [{"step_id": "s1", "title": "Find the Markdown files", "capability": "filesystem.find", "arguments": {"pattern": "*.md"}, "depends_on": [], "status": "done", "output": "a.md", "error": null, "hint": null, "attempts": 1, "started_at": 1765000001.0, "finished_at": 1765000001.2}]}]}` | Once, right after `toolbox`, and to every client after any change to a workflow. The latest 10 workflows, newest first. Workflow `status` is `running`, `paused`, `failed` (waiting on a failed step: retry, skip or abort), `done` or `aborted`; step `status` is `pending`, `running`, `review` (an agent wrote `output`; waiting for approve or reject), `done`, `failed` or `skipped`, and `agent` names the agent of a "delegate:" step (or is null). A `claude.handoff` step's `output` is the prompt for the user to paste into Claude while it's in `review`, and Claude's answer once approved. `repair_to`, `repairs_left` and `feedback` are the self-repair state of a "develop:" step. Workflow `status` is also `review` while a step waits for review. `hint` is a suggested fix for a failed step. Workflows are started with a `user_message` "plan: <goal>". |
| `{"type": "approval_request", "request_id": "3f2c...", "capability": "notes.write", "permissions": ["notes.write"], "arguments": {"path": "a.md"}, "chosen_by_model": false, "timeout_s": 60, "expires_at": 1765000060.0}` | A capability is waiting for the user's approval. Sent to every connected client, and again to a client that connects while it waits. `arguments` are what the capability would run with; `chosen_by_model` is true when the model picked the tool rather than the user's own words; `expires_at` is Unix seconds. |
| `{"type": "approval_resolved", "request_id": "3f2c...", "approved": false, "reason": "timeout"}` | The request is over, so every client can close its prompt. `reason` is `answered`, `timeout`, `no_one_to_ask`, `stopped` (the stop key) or `shutdown`. |
| `{"type": "claude_handoff", "id": "h1", "prompt": "...", "hidden": "1 secret hidden (key)", "memories": 1, "vault_notes": 2, "chat_turns": 6}` | In answer to a `claude_handoff`. `prompt` is the question, followed by the recent exchanges (when asked for) and a "Context about me" list when anything relevant was found; the counts say what was added. The leak guard (`vulcan/utils/privacy.py`) has already replaced keys, one-time codes, card numbers and passwords in `prompt` with `[hidden ...]` markers; `hidden` says how many and what kind ("" when none). |
| `{"type": "tool_activity", "capability": "git.status", "state": "running"}` | To every client when a tool starts (`running`, after any approval), finishes (`done`) or is refused or fails (`failed`), in chat or in a workflow. The HUD core shows `RUNNING TOOL` while one runs. |
| `{"type": "reflection", "id": "refl-1", "generated_at": 1765000000.0, "looked_at": {"life_log": 120, "workflows": 4, "memories": 30}, "findings": [{"kind": "refused", "text": "...", "count": 3}], "proposals": [{"id": "9b1c0e2f4a6d", "kind": "persona_note", "title": "...", "why": "...", "persona": "coder", "note": "...", "keep": null, "archive": []}], "notes": {"coder": ["..."]}}` | In answer to `reflect` and `reflection_action`. Finding `kind` is `refused`, `circular`, `repairs` or `memory`; proposal `kind` is `persona_note` (a lesson for `persona`) or `archive_memories` (keep `keep`, archive the memories in `archive`). `notes` are the lessons agents are given now. |
| `{"type": "conversation_started", "id": "conv-1", "session_id": "..."}` | In answer to `new_conversation`, once the new session is active. |
| `{"type": "reminders", "reminders": [{"reminder_id": 3, "kind": "timer", "text": "pasta", "due": 1765000600.0}]}` | Right after `workflows` when any are set (a HUD starts with an empty list), and to every client after any change. The reminders and timers that haven't gone off, soonest first (`kind` is `reminder` or `timer`; `due` is Unix seconds). |
| `{"type": "reminder", "reminder_id": 3, "kind": "timer", "text": "pasta", "due": 1765000600.0, "missed": false}` | A reminder or timer went off. Sent to every client; also shown as a desktop notification. One that went off while no HUD was open is sent, with `missed: true`, to the next client that connects (after `reminders`). |
| `{"type": "brief", "text": "Good morning. It's Thursday, ...", "scheduled": true}` | The daily morning brief, once a day, to the clients open at or after `brief.time` (Settings > System; up to 12 hours later). Asking "morning brief" answers as an ordinary reply instead. |
| `{"type": "reminder_result", "id": "rem-1", "text": "Snoozed for 10 minutes: pasta."}` | In answer to `reminder_action`. |
| `{"type": "reply_start", "id": "42"}` | The server has started working on message `42`. |
| `{"type": "reply_status", "id": "42", "text": "Reading chat history"}` | Right after `reply_start`, only when the reply first waits for background model work to stop (`Reading chat history` for the summary, `Saving a memory`, `Getting ready` for the start-up warm-up). The HUD shows it and, with voice on, says it. |
| `{"type": "token", "id": "42", "text": "Your"}` | A piece of the reply, in order. Concatenate the `text` fields to get the reply. |
| `{"type": "reply_end", "id": "42", "metrics": {"time_to_first_token_ms": 812.4, "total_ms": 4120.9, "memory_hits": 2, "vault_notes": 1}}` | The reply is complete. With `"stopped": true` the user pressed the stop key: the reply ends where it was, is kept in the session, and no memories are extracted from it. |
| `{"type": "stopped", "source": "key", "reply_stopped": true, "approvals_denied": 1, "workflows_paused": 0}` | To every client after the stop key (from any HUD or `POST /stop`). The HUD stops speaking. |
| `{"type": "system_check", "id": "42", "report": {...}}` | After the tokens of a "system check" reply (same report as `GET /hud/system_check`); `reply_end` follows. The reply text comes from the check, not the model. |
| `{"type": "error", "id": "42", "message": "..."}` | The reply failed (e.g. Ollama went away mid-reply). No `reply_end` follows. Tokens already sent stay valid but the reply is incomplete. |

Notes:

- Metrics are measured on the server from `reply_start`, so they exclude time spent waiting in the
  queue. `time_to_first_token_ms` is `null` if the reply had no text.
- Every exchange is saved to SQLite as it was shown, status and error text included, so `history`
  survives a reload or a server restart. It is for display only: the model's context for a new
  server process still starts empty (facts carry over through long-term memory).
- `memory_hits` is how many long-term memories were recalled into the prompt for this reply.
- `vault_notes` is how many notes from the personal Obsidian vault (the read-only knowledge source,
  `VULCAN_KNOWLEDGE_VAULT_PATH`) had a snippet in the prompt for this reply. Always `0` while that
  setting is unset.
- Replies that don't come from the model arrive as ordinary tokens followed by `reply_end`. The
  main one is `"Local model unavailable. Please verify Ollama is running."` when Ollama is down
  before the reply starts; check `status.ollama_online` to tell the two apart.
- A malformed message (not JSON, unknown `type`, empty `text`) gets an `error` with the message's
  `id` (or `null` if it had none). The connection stays open.

### Ordering and concurrency

- The server handles **one message at a time**, across all connections, because Ollama serves one
  request at a time on CPU. A message sent while a reply is streaming waits and is answered next,
  in the order received. Messages are never dropped.
- Each message gets exactly one model call, with Qwen3's thinking pass turned off.
- Memory extraction for a reply runs on a background worker after `reply_end`, so it never delays
  that reply. It is a model call too, though: if the next message arrives while extraction is still
  running, Ollama answers the extraction first and the next reply's time to first token includes
  that wait.

### Disconnects

If a client disconnects mid-reply, the server keeps reading the model's reply to the end. The turn
is recorded and memory extraction runs on the complete reply. Messages the client had already sent
are still processed (so they reach memory); their replies are discarded. The server keeps serving
other connections.

## Local voice

Install with `pip install -e .[voice]` (faster-whisper, piper-tts and openwakeword). Without it,
`/voice/status` reports them as missing and the HUD hides its Mic and Voice buttons and its Voice
panel.

- **Mic** (hands-free): the HUD captures the microphone with the browser's echo cancellation and
  noise suppression on, and detects speech itself (an energy threshold that follows the room's
  noise floor, `vulcan/bridge/static/voice.js`). When you stop talking (0.8 s of quiet) it sends
  the clip to `/voice/transcribe`, where faster-whisper (CPU, int8, greedy decoding, its own VAD
  filter on) turns it into text, and the text is sent like a typed message. Clips under 0.25 s
  are dropped; one is cut off at 20 s.
- **Live text:** while you speak, the HUD shows a rough transcript under the conversation. It
  comes from a smaller model (`tiny.en`) via `/voice/transcribe?partial=1`: one request at a
  time, the first after 0.7 s of speech, and none started once you've been quiet for 0.2 s, so it
  is finished before the 0.8 s pause that ends the utterance. Measured on this project's laptop
  CPU (i5-12450H) with generated speech: the final transcript took a median of 1.3 s after you
  stop talking both with and without live text (16 runs, outliers to 3 s either way when the CPU
  was busy), and each live-text request takes about 0.4-0.6 s of CPU.
- **Wake word** (off by default; the switch is in the HUD's Voice panel): "Vulcan". While it's
  on, the mic stays open and its audio streams over the loopback to `WS /voice/wake` in 80 ms
  chunks, thrown away once checked. Speech the server doesn't wake on is dropped in the browser
  and never sent as a message. "Vulcan, what's the time?" sends "what's the time?"; the word
  alone opens an 8 s window for the request. The word also interrupts Vulcan while it speaks
  (other talking doesn't, with the wake word on). Two engines (`VULCAN_VOICE_WAKE_ENGINE`):
  - `whisper` (default, `KeywordWakeDetector` in `vulcan/services/voice.py`): an energy check on
    each chunk (the same noise-floor rule as the HUD) finds bursts of speech; the first 2 s of
    each burst (or all of it, if it ends sooner) is transcribed once by faster-whisper `tiny.en`
    (int8, 2 threads, greedy, no VAD pass), and the wake word counts as heard if one of the first
    four words, or two neighbours joined, is at least 0.75 similar to `VULCAN_VOICE_WAKE_WORD`
    (difflib ratio: "Vulkan" and "volcano" pass, "falcon" doesn't). Silence costs one RMS per
    chunk; a burst costs one small transcription. The check text is never logged, stored or
    returned. Chosen because openWakeWord has no "vulcan" model, and training one needs its
    training pipeline (thousands of synthetic clips, a large negative dataset, a GPU notebook),
    and short one-word custom models are prone to false wakes. The cost is a little latency (the
    wake arrives after the name is transcribed, so the HUD keeps a dropped utterance 2.5 s in
    case the wake for it arrives late) and CPU for every burst of speech in the room.
  - `openwakeword`: openWakeWord scores the audio itself, 80 ms at a time (about 3 ms of CPU
    each), with its pretrained "hey jarvis" model (`VULCAN_VOICE_WAKE_MODEL`, which also takes the
    path of a custom `.onnx` model, such as a "vulcan" model trained with openWakeWord's Colab
    notebook: steps in MANUAL.md) and `VULCAN_VOICE_WAKE_THRESHOLD`. The pretrained models are
    licensed CC BY-NC-SA 4.0 (non-commercial use). `VULCAN_VOICE_WAKE_VERIFIER` adds an
    openWakeWord custom verifier (a logistic regression on your own recordings, built by
    `python -m vulcan.wake_verifier <folder>` from `vulcan/` and `other/` WAV folders): a model
    score of 0.3 or more is passed to it, and its score replaces the model's. It is a pickle
    file, so only point it at one you made.
- **Hint:** every faster-whisper call (final, live text and the wake check) gets
  `initial_prompt` = `VULCAN_VOICE_STT_HINT` (default "Vulcan."), so the name is spelled
  "Vulcan". Empty turns it off.
- **Voice panel:** the mic state (off or muted, waiting for the wake word, listening, hearing
  you, transcribing, or "click to start mic" when the browser needs a click before audio can
  start), a mic level meter with a mark where speech starts counting, the wake word switch, the
  last speech-to-text time and the last speech start (from a reply's text being ready to its
  voice starting).
- **Voice** (read-aloud): as a reply streams in, each finished sentence goes to `/voice/speak`,
  where Piper reads it, so speech starts after the first sentence rather than the whole reply.
  The first chunk of a reply may end at its first comma, colon or semicolon (after 30
  characters), because the model writes only a few words a second on this CPU. Sentences play in
  order. Piper runs on 4 threads (`VULCAN_VOICE_TTS_THREADS`): onnxruntime's default of all cores
  measured about 500 ms per short sentence after a pause, 4 threads about 210 ms. Speech started
  365 ms after the model finished a one-sentence reply in an end-to-end run (goal: under 500 ms).
- **Barge-in:** talking while Vulcan speaks stops it straight away. While it's speaking, the
  speech threshold is higher, so its own voice leaking into the mic doesn't count, and a
  transcript made then that is mostly words Vulcan just said is dropped. Headphones avoid the
  problem entirely. Esc also stops it.
- The browser's own speech services (`SpeechRecognition`, `speechSynthesis`) are not used: some
  send audio or text to the cloud.

Audio and text are handled in memory and never saved. The only network use is downloading the
models once: faster-whisper's models from Hugging Face on first use, the Piper voice from the
`rhasspy/piper-voices` repository on Hugging Face into `<workspace>/voices`, and the wake word
models (`openwakeword` engine only) from the openWakeWord releases on GitHub into
`<workspace>/voices/openwakeword`. Settings:
`VULCAN_VOICE_STT_MODEL` (default `base.en`; `small.en` is more accurate and about three times
slower), `VULCAN_VOICE_STT_LANGUAGE` (default `en`, empty to detect), `VULCAN_VOICE_STT_THREADS`,
`VULCAN_VOICE_TTS_VOICE` (default `en_GB-alan-medium`), `VULCAN_VOICE_TTS_THREADS` (default 4),
`VULCAN_VOICE_VOICES_DIR`, `VULCAN_VOICE_STT_PARTIAL_MODEL` (default `tiny.en`, empty for no live
text), `VULCAN_VOICE_STT_HINT` (default `Vulcan.`), `VULCAN_VOICE_WAKE_ENGINE` (default `whisper`), `VULCAN_VOICE_WAKE_WORD` (default
`vulcan`), `VULCAN_VOICE_WAKE_STT_MODEL` (default `tiny.en`), `VULCAN_VOICE_WAKE_MODEL` (default
`hey_jarvis_v0.1`), `VULCAN_VOICE_WAKE_THRESHOLD` (default 0.5) and `VULCAN_VOICE_WAKE_VERIFIER`
(default none).

## Security rules

The bridge exposes a local model and personal memory, so it only talks to this machine:

1. **Loopback only.** The server binds to `127.0.0.1`. The host is not configurable; only the port
   is (`VULCAN_BRIDGE_PORT`, default `8765`).
2. **Origin check on the WebSocket (DNS-rebinding protection).** A connection whose `Origin`
   header isn't `http(s)://localhost`, `127.0.0.1` or `[::1]` (any port) is refused before it's
   accepted: the client sees the handshake fail with HTTP 403 (the server closes with code 1008). A missing `Origin` is allowed: browsers always send one, so a
   missing header means a local script, not a web page.
3. **Host header check.** Every request (HTTP and WebSocket) must use `localhost`, `127.0.0.1` or
   `[::1]` as its host, or it gets HTTP 400. A page on an attacker's domain that has been
   rebound to 127.0.0.1 still sends its own domain as the Host, so it can't read `/status` either.

The idea of refusing non-local origins comes from adewaskar/jarvis; no code was copied.

   **Phone access (opt-in).** With `bridge.phone_host` set (HUD Settings > System, or
   `VULCAN_BRIDGE_PHONE_HOST`; must end in `.ts.net`), that one Tailscale name is also accepted
   as a Host, and `https://<that name>` (any port) as an Origin, so `tailscale serve` on this
   computer can pass a phone's requests through. The server still binds to 127.0.0.1 and the
   access token below is still required. `GET /hud/phone` (token + allowed Origin) returns
   `{"enabled", "host", "url", "qr_svg"}`: the phone's sign-in link and its QR code as SVG.

4. **Access token.** The bridge keeps a random token (32 bytes, URL-safe) in
   `<workspace>/bridge_token`, created on first start and kept across restarts. `GET /`,
   `GET /status` and the WebSocket need the `vulcan_token` cookie with that token (compared in
   constant time); without it, `/` and `/status` give 401 and the WebSocket is closed with code
   1008 before it's accepted. The cookie is set by opening the startup link: it is `HttpOnly`,
   `SameSite=Strict` and lasts 30 days (opening the link again renews it). `/health` and the
   HUD's CSS and JS hold nothing private and need no token. A HUD whose cookie no longer matches
   (e.g. the token file was deleted) shows "LOCKED - OPEN THE LINK VULCAN PRINTED" instead of
   retrying.

   What this protects against: other programs and other users on the machine that can reach
   127.0.0.1 but can't read your workspace folder or your browser's cookies. A program running
   as you can read the token file, so it is not a defence against malware you are already
   running. Local tools that need the bridge can read the token file and send the cookie.

## Skill permissions

The rules are enforced in the backend (`vulcan/core/permissions.py`), in the one handler that runs
tools (`ExecuteCapability` on the command bus), so they hold whatever sends the command:

1. **Every skill starts disabled.** A capability of a disabled skill is refused.
2. **Only read-only permissions can run on an enabled skill alone.** A permission is
   `<area>.<action>`; only the action `read` counts as read-only. Anything else (write, delete,
   shell, network, ...) is consequential and needs the user's approval **each time it runs**:
   the capability waits while the HUD shows an Approve/Deny prompt. Nothing is approved
   automatically. It is denied if the user denies it, if nobody answers within 60 s, if no HUD is
   connected to ask, or if Vulcan shuts down while it waits. The reply that triggered it waits
   too (one message at a time).
3. **`filesystem.read` stays inside the workspace** (`VULCAN_APP_WORKSPACE_DIR`). Absolute paths,
   `..` and symlinks that lead outside it are refused. Files are cut off at 4000 characters.

Fixed phrases run a skill without a model call: "read file plan.txt", "write file a.md: text",
"append to file a.md: text", "git status|log|branches [repo]", "run command: dir",
"search the web for kilns" (`websearch` opens a Google search in the chosen web browser; Vulcan doesn't read the
results) and "add to note Inbox.md: text" (`vaultwriter` appends to a note in the personal vault,
or creates it; it never changes or deletes existing text, and reads each write back to check
it) and "ask claude: why is steel hard" (`claude` asks Claude Code on the user's own plan; the
approval's `prompt` argument is exactly the text sent, and "ask claude about this chat: …" adds
what `claude_handoff` would). The reply is the tool's output, except for "read my screen" (optionally ": question"):
`screen` returns the window's text as an `AskModel` result, and the reply is the model's
explanation of it, streamed as usual from that message's single model call. The HUD's Screen
button sends that phrase as an ordinary `user_message`.

### Tools the model picks

When enabled skills have tools that describe their inputs (`ITool.parameters`, a JSON Schema),
the reply's single model call offers them to the model (Ollama's `tools` field; tool names have
`_` for `.`, e.g. `filesystem_read`). If the model asks for one, it runs through the same
`ExecuteCapability` handler, marked `chosen_by_model`, and its output becomes the reply (after
anything the model wrote first). Nothing else changes about the turn: still one model call, and
the model doesn't see the tool's output.

- Only enabled skills' tools are offered; a tool the model names that wasn't offered isn't run.
- Only the tool's declared arguments are passed on, so the model can't set internal fields.
- Only the first tool call of a reply runs; the reply says so if the model asked for more.
- **"Let Vulcan pick tools" off (the default):** every tool the model picks asks for approval,
  read-only ones included. The prompt says "Vulcan picked this tool itself".
- **On:** read-only tools the model picks run without asking. Consequential ones still ask, every
  time; the switch never covers them.
- A tool's output isn't sent to memory extraction as something Vulcan said; the user's message
  still is.
- If the model has no tool support, Ollama refuses the `tools` field and the request is sent
  again without it.
