---
paths:
  - "vulcan/memory/**"
  - "vulcan/services/**"
  - "vulcan/cognition/context.py"
  - "vulcan/cognition/prompt_builder.py"
  - "vulcan/cognition/router.py"
  - "vulcan/app.py"
---

# Memory, vaults and services

## Vaults

- Two vaults, never the same: Vulcan's own (`VULCAN_OBSIDIAN_VAULT_PATH`, default `~/.vulcan/obsidian_vault/`) and the user's, as a read-only knowledge source (`VULCAN_KNOWLEDGE_VAULT_PATH`, off when unset). Both can be set in Settings > Vaults. `build_core()` raises `ConfigurationError` when one is the other, inside it or around it, or when Chroma's folder sits in the user's vault.
- `knowledge_vault.py` must only ever read. It indexes in Chroma on a background thread, rechecks every 60 s, and `VaultKnowledgeProvider` adds up to 3 snippets per reply. Tests clear the variable (`tests/conftest.py`).

## Conversation memory

- A rolling summary (`memory/summaries.py`) is updated every 10 turns, after a 60 s pause in chat by default (`<workspace>/chat_settings.json`). After a restart the model sees that summary and long-term memories, not the saved exchanges, so the latest few turns may be missing.
- A background call stopped by a reply raises `ModelInterrupted`; the router runs it again afterwards.

## Services

- `reminders.py`: phrases are routed before any model call; kept in `<workspace>/reminders.json`; fires on its own thread through the bridge and a desktop notification. Repeating reminders keep their `repeat` and fire a one-off copy.
- `lists.py`: `<workspace>/lists.json`. `weather.py`: Open-Meteo, off until `weather.location` is set.
- `folder_watch.py`: file names, sizes and times only, never contents; off by default.
- `speaker_id.py`: drops Vulcan's own voice and, with "Only answer my voice" on, everyone but the enrolled user, before transcribing.
- `system_check.py` only reads.
