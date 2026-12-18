# Clipboard Skill

Explains, summarises or translates the text you last copied: say `explain my clipboard`,
`explain my clipboard: what does this error mean?`, `summarize my clipboard` or
`translate my clipboard to Hindi`.

- **Only when you ask.** The model is never offered this tool.
- **Read-only, no pop-up.** It declares `clipboard.read`: off until enabled in the HUD toolbox,
  then it runs without asking, like the other read-only skills. It never changes the clipboard.
- **Secrets hidden.** Passwords, keys, codes and card numbers are masked (`vulcan/utils/privacy.py`)
  before the model sees the text, and the text is labelled as outside content.
- **One reply only.** Like the screen skill, it answers through `AskModel`: nothing from the
  clipboard or the answer goes to long-term memory. At most 3,000 characters are read.
- **How.** Linux: `wl-paste` on Wayland (`sudo apt install wl-clipboard`), else `xclip` or `xsel`
  (`sudo apt install xclip`). Windows: PowerShell's `Get-Clipboard`. Not yet tried on GNOME Wayland.
