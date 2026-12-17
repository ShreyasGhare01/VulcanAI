# Screen Skill

Reads the window in front of you and explains it: say `read my screen`, or ask a question with
`read my screen: what does this error mean?`, or press **Screen** in the HUD (it uses whatever
you've typed as the question).

- **Only when you ask.** The model is never offered this tool, and nothing runs in the background.
- **Asks every time.** It declares `screen.capture`, a consequential permission: it's off until
  enabled in the HUD toolbox, and even then each read waits for your Approve, whatever the
  "Let Vulcan pick tools" switch says.
- **What it reads.** After you approve, it waits 3 seconds so you can switch to the window you
  want read, then captures that one window (on Linux with Wayland, the whole screen: see below). If the HUD is still in front,
  it stops and says so.
- **How.** On Windows the text is read with the OCR engine built into Windows (free, no download, runs on
  the CPU in well under a second). The model is text-only, so it explains the text, not pictures
  or layout. At most 4,000 characters go to the model; on CPU that adds roughly 10 to 20 seconds
  before the reply starts.
- **Stays on your PC.** The screenshot is held in memory and never saved. The screen's text is
  used for that one reply only: the chat keeps your question and Vulcan's explanation, and
  nothing from the screen or the explanation goes to long-term memory. Each read is written to
  the Life Log with the window's title.
- **Windows.** It needs the packages in `pyproject.toml` (Pillow and the `winrt-*` OCR
  packages) and a Windows language with text recognition (English has it).
- **Linux (Ubuntu).** The text is read with Tesseract: `sudo apt install tesseract-ocr` (free,
  CPU only, about 1 s for a 1080p screen; small screen text is enlarged 2x first).
  - On X11 it reads the window in front, found with `xprop` and `xwininfo` (Ubuntu has them).
  - On Wayland (Ubuntu's default) one program can't see another's windows, so it reads the
    **whole screen**: hide or minimize the HUD during the countdown. The screenshot comes from
    the desktop's screenshot portal (the same one GNOME's own tools use; `gnome-screenshot` no
    longer works from GNOME 49 on). GNOME may ask once whether Vulcan may take screenshots, and
    the screen may flash. The portal only hands back a file, so Vulcan loads it into memory and
    deletes it at once. On Sway or Hyprland, `grim` is used if the portal isn't there.
