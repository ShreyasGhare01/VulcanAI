# Screen Skill

Reads the window in front of you and explains it: say `read my screen`, or ask a question with
`read my screen: what does this error mean?`, or press **Screen** in the HUD (it uses whatever
you've typed as the question).

- **Only when you ask.** The model is never offered this tool, and nothing runs in the background.
- **Asks every time.** It declares `screen.capture`, a consequential permission: it's off until
  enabled in the HUD toolbox, and even then each read waits for your Approve, whatever the
  "Let Vulcan pick tools" switch says.
- **What it reads.** After you approve, it waits 3 seconds so you can switch to the window you
  want read, then captures that one window (not the whole screen). If the HUD is still in front,
  it stops and says so.
- **How.** The text is read with the OCR engine built into Windows (free, no download, runs on
  the CPU in well under a second). The model is text-only, so it explains the text, not pictures
  or layout. At most 4,000 characters go to the model; on CPU that adds roughly 10 to 20 seconds
  before the reply starts.
- **Stays on your PC.** The screenshot is held in memory and never saved. The screen's text is
  used for that one reply only: the chat keeps your question and Vulcan's explanation, and
  nothing from the screen or the explanation goes to long-term memory. Each read is written to
  the Life Log with the window's title.
- **Windows only.** It needs the packages in `pyproject.toml` (Pillow and the `winrt-*` OCR
  packages) and a Windows language with text recognition (English has it).
