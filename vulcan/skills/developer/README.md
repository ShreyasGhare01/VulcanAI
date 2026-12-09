# Developer Skill

Lets Vulcan's agents build a new skill: say `develop: <what the skill should do>`, for example
`develop: a calculator skill that adds, subtracts, multiplies and divides two numbers`.

- It declares `dev.exec`, a consequential permission: it is off until enabled in the HUD
  toolbox, and even then every step waits for you to approve it.
- **Sandbox:** the first step clones the repository Vulcan runs from into the workflow's own
  folder, `<workspace>/agents/<workflow id>/repo`, on a new branch `vulcan/dev-<workflow id>`.
  The repository Vulcan runs from is only read, never written, and nothing is pushed.
- **Writing:** the Coder's files are written into the clone. Only new files are allowed, and only
  under `vulcan/skills/<name>/` and `tests/test_<name>.py`.
- **Checks:** ruff, black and mypy on the new files, pytest on the new tests, and Vulcan's own
  skill loader on the new skill, all inside the clone (with the clone's code on `PYTHONPATH` and
  no `VULCAN_` settings). This runs code the Coder wrote, which is why it asks first: read the
  code in the review box before you approve.
- **Self-repair:** when writing or a check fails, the errors go back to the Coder, which tries
  again (up to 2 more times); you review each new attempt.
- **Commit and pull request:** the change is committed on the sandbox branch (author "Vulcan"),
  and the Tech Writer's description is saved as `<workspace>/agents/<workflow id>/PULL_REQUEST.md`
  with the commands to fetch the branch into your own checkout. Merging is up to you.
