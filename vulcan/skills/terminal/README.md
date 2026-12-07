# Terminal Skill

Runs one shell command in Vulcan's workspace folder: say `run command: <command>`.

- It declares `shell.exec`, a consequential permission: it is off until enabled in the HUD
  toolbox, and even then every command waits for you to approve it. The pop-up shows the exact
  command.
- The command runs in the system shell (cmd.exe on Windows, /bin/sh elsewhere), starting in the
  workspace folder, with no input. Anything a shell can do, it can do once you approve it: read
  the command before you click Approve.
- It is stopped, along with anything it started, after 60 seconds. Output is cut at 4,000
  characters; the exit code is shown.
