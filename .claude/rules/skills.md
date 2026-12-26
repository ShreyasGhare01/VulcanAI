---
paths:
  - "vulcan/skills/**"
  - "vulcan/agents/**"
  - "vulcan/core/permissions.py"
  - "vulcan/core/approvals.py"
  - "vulcan/cognition/planner.py"
  - "vulcan/cognition/instant.py"
  - "vulcan/cognition/quick.py"
  - "vulcan/cognition/pilot_phrases.py"
  - "vulcan/cognition/workflows.py"
  - "vulcan/cognition/reflection.py"
---

# Skills, permissions and workflows

## Permissions

- Only `<area>.read` and `<area>.control` permissions run on an enabled skill alone. Any permission whose action is `control` counts (`INSTANT_ACTIONS` in `permissions.py`), so naming a new one `<area>.control` removes its pop-up. Today that's `device.control` (`controls`: volume, media, brightness, lock) and `home.control` (`smarthome`: lights, plugs, LED strips, fans). Shreyas chose it on 2026-12-17; don't add a `.control` permission without asking him.
- Everything else asks every time (`core/approvals.py`; the HUD shows Approve/Deny), including locks, doors and garage doors (`home.secure`, `homesecurity`). It's denied on Deny, after 60 s without an answer, when no HUD is connected, and at shutdown.
- The gate check is per skill: every capability of a skill needs all of that skill's permissions. That's why `controls`/`apps` and `smarthome`/`homesecurity` are separate skills.
- Skills are switched on in the HUD toolbox (WebSocket `skill_toggle`), saved in `<workspace>/toolbox.json`.

## Adding a skill

- A folder with a valid `manifest.json` is loaded at startup; its `entry_point` (`"skill:create_skill"`) builds its code (`agents/plugins.py`). There's no list to edit.
- Fixed phrases are matched by the planner before any model call. `Planner.instant_decision` (instant commands, quick answers, lists) also skips context assembly.
- To have the model explain a tool's output, return `AskModel` (as `screen`, `clipboard` and `websearch` do): that's the message's one call.
- A tool the model picks runs once and its output is the reply; the model doesn't see it. Only the first tool call of a reply runs.

## Particular skills

- `websearch` reads results from a local SearXNG (`scripts/searxng_setup.sh`) with the links as `footer`, and opens the browser when SearXNG is off or down.
- `screen`: OCR of the window in front, on request only. Windows OCR, or Tesseract and the Wayland portal on Linux.
- `pilot`: AT-SPI over jeepney / UI Automation. Controls' own actions only, never synthesized input; never password fields.
- `smarthome`, `homesecurity`: Home Assistant's REST API (`services/home_assistant.py`). Address in `home.url`; token in `<workspace>/home_assistant_token` or `VULCAN_HOME_TOKEN`, never returned by the HUD.
- `claude`: `claude -p` on the user's own plan, only from his own words ("ask claude: …"); the model and plans are never offered it. Keep what stops billing and leaks: `ANTHROPIC_*` and `CLAUDE_CODE_USE_*` removed, the `claude auth status` check, no tools, `--restricted` and `CLAUDE_CODE_DISABLE_ATTACHMENTS` (without them an "@/path" in the text attaches that file), never `--bare`. Vulcan never handles the sign-in.
- `vaultwriter`: append-only, approval for each write, checked by reading back. The only writer to the user's vault.

## Workflows and agents

- "plan:" plans in one model call; `WorkflowCoordinator` runs the steps through the command bus, saved by `memory/workflow_store.py`.
- "delegate:" adds personas (`agents/personas/`). Their writing steps are background model calls, one at a time, only while chat is idle, and wait for the user's review.
- "develop:" builds a new skill in a sandbox clone, with checks, self-repair and a Claude hand-off before the commit. Nothing is pushed or merged.
- Reflection makes no model call. Lessons come from a fixed list, saved in `<workspace>/persona_notes.json`, and only the user applies them.
