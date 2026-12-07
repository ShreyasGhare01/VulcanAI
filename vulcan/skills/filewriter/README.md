# File Writer Skill

Creates new text files, or appends to existing ones, inside Vulcan's workspace folder
(`VULCAN_APP_WORKSPACE_DIR`, default `./vulcan/workspace`). It never overwrites or deletes.

- Paths that lead outside the workspace (absolute paths, `..`, symlinks) are refused, as for
  `filesystem.read`.
- Vulcan's own files in the workspace (its database, Chroma folder, `toolbox.json`,
  `bridge_token`) are refused too.
- At most 20,000 characters per write.
- It declares `filesystem.write`, a consequential permission: it is off until enabled in the HUD
  toolbox, and even then each write waits for you to approve it in the HUD.

Say it in the chat:

- `write file notes/todo.md: buy milk` creates the file (refused if it already exists).
- `append to file notes/todo.md: call the bank` adds a line to the end (creates the file if it
  doesn't exist).
