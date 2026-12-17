# Apps Skill

Opens and closes apps by name: `open firefox`, `launch spotify`, `open browser` (your default
one), `close opera gx`, `quit spotify`. The phrases are in `vulcan/cognition/instant.py`; the
model is never offered these tools.

- **Asks every time.** Its permission, `apps.manage`, is consequential: closing an app can lose
  unsaved work, and opening one starts a program.
- **Finding the app.** Matched by name without case or spaces ("opera gx" = "Opera GX"), then by
  how the name starts, then by its words; the shortest name wins a tie. Linux: the `.desktop`
  entries of the app grid (`~/.local/share/applications`, `XDG_DATA_DIRS`, snaps, flatpaks).
  Windows: the Start menu's shortcuts, then `Get-StartApps` (Store apps too).
- **Opening.** Linux: `gio launch` (or `gtk-launch`). Windows: the shortcut, or
  `explorer shell:AppsFolder\<AppID>`.
- **Closing.** Asks the app to quit so it can save: SIGTERM on Linux (`flatpak kill` for a
  flatpak), `taskkill` without `/F` on Windows. Only your own processes, never Vulcan or what
  started it (the desktop app, the terminal).
