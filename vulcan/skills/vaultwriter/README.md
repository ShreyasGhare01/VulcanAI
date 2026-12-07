# Vault Writer Skill

Adds text to a note in your personal Obsidian vault (`VULCAN_KNOWLEDGE_VAULT_PATH`): say
`add to note <path>: <text>`, for example `add to note Inbox.md: call the smith`.

- It declares `vault.write`, a consequential permission: it is off until enabled in the HUD
  toolbox, and even then every write waits for you to approve it. The pop-up shows the note and
  the exact text.
- It only adds: the text goes at the end of the note, or into a new note. It never changes or
  deletes existing text, and never deletes a note.
- Only `.md` notes inside the vault. Paths outside it, `..`, and hidden folders such as
  `.obsidian`, `.git` and `.trash` are refused. At most 5,000 characters per write.
- Each write is checked as a transaction: the note is read first, the new version is written to
  a temporary file and swapped in, then read back and compared. If the note changed while it was
  being written, or the read-back doesn't match, the original is put back and the reply says so.
- Off when `VULCAN_KNOWLEDGE_VAULT_PATH` isn't set.
