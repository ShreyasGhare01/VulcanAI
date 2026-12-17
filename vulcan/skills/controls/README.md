# Controls Skill

Volume, media, brightness and the lock screen, answered in about a tenth of a second with no
model call. The phrases are in `vulcan/cognition/instant.py` (see MANUAL.md, "Instant commands"):
`volume up`, `set volume to 40`, `mute the sound`, `pause`, `play`, `next song`,
`brightness down`, `lock the screen`, and a few more ways of saying each.

- **Only from those phrases.** The model is never offered these tools.
- **No pop-up.** Its permission, `device.control`, is a harmless control
  (`INSTANT_ACTIONS` in `vulcan/core/permissions.py`): once you switch the skill on in
  Capabilities, it runs without asking. Shreyas chose this on 2026-12-17. Each use is still in
  the Life Log.
- **Ubuntu / Linux.** Nothing to install on Ubuntu: volume with PipeWire's `wpctl` (or
  PulseAudio's `pactl`), media with the MPRIS D-Bus interface every player offers (`gdbus`),
  brightness by reading `/sys/class/backlight` and setting it through systemd-logind (no root),
  lock with `loginctl lock-session`, then GNOME's screensaver, then `xdg-screensaver`.
  Pause pauses every player that's playing; play and skip go to the one playing, or else the one
  paused.
- **Windows.** Volume and media press the keyboard's media keys (2% per volume step), so the
  volume can't be read back and play and pause both toggle. Brightness uses WMI through
  PowerShell, which works on laptop screens but not most desktop monitors. Lock uses
  `LockWorkStation`.
- **Untested on real hardware** when written: the backends were tested with fakes.
