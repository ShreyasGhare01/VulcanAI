# Pilot Skill ("Pilot lite")

Lets Vulcan operate the apps on your computer, one step at a time, each step after you approve
it:

| Say | What happens |
|---|---|
| `what can I click in gedit` (or `what can I click`) | Lists the buttons, menus, tabs, links, checkboxes and fields of that app's window. |
| `click Save in gedit`, `click the OK button` | Runs that control's own action (click, toggle, select, open). |
| `type hello world into Search in Firefox` | Puts the text in that field. |

- **Asks every time.** It declares `ui.operate`, a consequential permission (deliberately not a `.control` permission, which the instant
  commands' harmless device controls use and which runs without asking): it's off until you
  switch it on in Capabilities, and every step, listing included, waits for your Approve. The
  pop-up shows the words you used. The model is never offered these tools; they run from the
  phrases above only (and from workflow steps, which ask too).
- **Exact names only.** It acts only on a control whose name is exactly what you said (ignoring
  case, underlines and a trailing "..."). A near match ("Delete" when the button says "Delete
  all") is suggested, never clicked, and two controls with the same name are refused.
- **Which window.** With `in <app>` it uses that app's window (by program name or window
  title), wherever it is. Without it, Vulcan waits 3 seconds after you approve so you can bring
  the app to the front, then uses the window in front. It never operates Vulcan's own window (so
  it can't approve its own requests).
- **Fields.** One-line fields get their text replaced. In a document or text area (Linux), the
  text is added at the cursor instead; on Windows, documents are refused (UI Automation could
  only replace the whole text). Password fields are never typed into, and it never reads what a
  field contains, only the names of controls.
- **No mouse, no keys.** Everything goes through the accessibility interface screen readers use,
  never synthesized mouse moves or key presses, so it can only reach the control it was aimed at
  and nothing goes to whatever window happens to have focus.
- **Stays on your PC.** No model call and nothing sent anywhere. Each step is in the Life Log.

## Linux (AT-SPI)

Talks to AT-SPI over D-Bus with `jeepney` (pure Python, installed with Vulcan on Linux). Works on
**X11 and Wayland** alike, because it only reads the control tree, runs controls' actions and
sets text, which go through the app's toolkit. What Wayland would block (synthesized input and
screen coordinates) isn't used. Which apps show their controls:

- GTK and GNOME apps (Files, Text Editor, Settings, gedit...): always.
- Firefox, Thunderbird, LibreOffice: yes on GNOME.
- Chromium, Chrome, Opera, Brave and Electron apps (VS Code, Discord...): only with accessibility
  switched on, e.g. start them with `--force-renderer-accessibility`. Without it you'll see the
  window but few or no controls.
- Qt / KDE apps: start them with `QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1`.

Tried against a real GTK 3 window (buttons, a checkbox, a text field, a password field and a
text area) on X11 under Xvfb. Not yet tried on Shreyas's GNOME Wayland session.

## Windows (UI Automation)

Uses the `uiautomation` package (installed with Vulcan on Windows) and only the Invoke, Toggle,
SelectionItem, ExpandCollapse and Value patterns. Not yet run on real Windows.
