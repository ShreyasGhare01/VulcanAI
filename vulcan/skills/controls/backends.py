"""How the controls skill changes volume, media, brightness and the lock screen on each system.

Everything here uses what the system already has, so nothing needs installing:

- Linux (Ubuntu): PipeWire's `wpctl` (PulseAudio's `pactl` as a fallback) for volume, the
  MPRIS media-player interface over D-Bus (`gdbus`) for media, the kernel's backlight with
  systemd-logind's SetBrightness (no root needed) for brightness, and `loginctl` (or GNOME's
  screensaver) to lock.
- Windows: the keyboard's volume and media keys (sent with `keybd_event`), WMI through
  PowerShell for a laptop screen's brightness, and LockWorkStation to lock.

Each call takes a few milliseconds (PowerShell, for brightness on Windows, about half a second).
"""

import ctypes
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

TIMEOUT_SECONDS = 5.0
# The lowest brightness Vulcan sets: 0 would turn some screens black.
MIN_BRIGHTNESS = 1


class ControlError(Exception):
    """A control couldn't be used; the message says why, in words for the user."""


# Runs a command and returns what it printed; raises ControlError if it fails.
Runner = Callable[[list[str]], str]


def run(args: list[str]) -> str:
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError as e:
        raise ControlError(f"'{args[0]}' isn't installed.") from e
    except subprocess.TimeoutExpired as e:
        raise ControlError(f"'{args[0]}' didn't answer.") from e
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        raise ControlError(detail[-1] if detail else f"'{args[0]}' failed.")
    return result.stdout


@dataclass
class Volume:
    percent: int | None  # None when the system can't tell (Windows).
    muted: bool | None


def clamp(value: int, low: int = 0, high: int = 100) -> int:
    return max(low, min(high, value))


class LinuxControls:
    """Linux. which and runner are swapped in tests."""

    SINK_WP = "@DEFAULT_AUDIO_SINK@"
    SINK_PA = "@DEFAULT_SINK@"
    MPRIS_PATH = "/org/mpris/MediaPlayer2"
    MPRIS_PLAYER = "org.mpris.MediaPlayer2.Player"

    def __init__(
        self,
        runner: Runner = run,
        which: Callable[[str], str | None] = shutil.which,
        backlight_dir: Path = Path("/sys/class/backlight"),
    ) -> None:
        self.run = runner
        self.which = which
        self.backlight_dir = backlight_dir

    # --- volume ---

    def volume(self, action: str, value: int) -> Volume:
        if self.which("wpctl"):
            return self._wpctl(action, value)
        if self.which("pactl"):
            return self._pactl(action, value)
        raise ControlError("Neither 'wpctl' (PipeWire) nor 'pactl' (PulseAudio) is installed.")

    def _wpctl(self, action: str, value: int) -> Volume:
        sink = self.SINK_WP
        if action in ("up", "down", "set"):
            amount = f"{value}%" + {"up": "+", "down": "-", "set": ""}[action]
            # -l 1.0: never above 100%.
            self.run(["wpctl", "set-volume", "-l", "1.0", sink, amount])
            if action != "down":
                self.run(["wpctl", "set-mute", sink, "0"])  # like a volume key: up unmutes
        elif action in ("mute", "unmute"):
            self.run(["wpctl", "set-mute", sink, "1" if action == "mute" else "0"])
        # "Volume: 0.40" or "Volume: 0.40 [MUTED]"
        said = self.run(["wpctl", "get-volume", sink])
        m = re.search(r"([\d.]+)", said)
        percent = round(float(m[1]) * 100) if m else None
        return Volume(percent, "MUTED" in said)

    def _pactl_percent(self) -> int | None:
        m = re.search(r"(\d+)%", self.run(["pactl", "get-sink-volume", self.SINK_PA]))
        return int(m[1]) if m else None

    def _pactl(self, action: str, value: int) -> Volume:
        sink = self.SINK_PA
        if action in ("up", "down", "set"):
            current = self._pactl_percent() or 0
            target = {"up": current + value, "down": current - value, "set": value}[action]
            self.run(["pactl", "set-sink-volume", sink, f"{clamp(target)}%"])
            if action != "down":
                self.run(["pactl", "set-sink-mute", sink, "0"])
        elif action in ("mute", "unmute"):
            self.run(["pactl", "set-sink-mute", sink, "1" if action == "mute" else "0"])
        muted = "yes" in self.run(["pactl", "get-sink-mute", sink]).lower()
        return Volume(self._pactl_percent(), muted)

    # --- media ---

    def _gdbus(self, *args: str) -> str:
        if not self.which("gdbus"):
            raise ControlError("'gdbus' isn't installed (sudo apt install libglib2.0-bin).")
        return self.run(["gdbus", "call", "--session", *args])

    def _players(self) -> list[str]:
        said = self._gdbus(
            "--dest",
            "org.freedesktop.DBus",
            "--object-path",
            "/org/freedesktop/DBus",
            "--method",
            "org.freedesktop.DBus.ListNames",
        )
        return re.findall(r"'(org\.mpris\.MediaPlayer2\.[^']+)'", said)

    def _status(self, player: str) -> str:
        try:
            said = self._gdbus(
                "--dest",
                player,
                "--object-path",
                self.MPRIS_PATH,
                "--method",
                "org.freedesktop.DBus.Properties.Get",
                self.MPRIS_PLAYER,
                "PlaybackStatus",
            )
        except ControlError:
            return ""
        m = re.search(r"'(\w+)'", said)
        return m[1] if m else ""

    def media(self, action: str) -> str:
        """Sends the action to media players; returns the player's name ("" if unknown)."""
        players = self._players()
        if not players:
            raise ControlError("No media player is open.")
        statuses = {p: self._status(p) for p in players}
        if action == "pause":
            targets = [p for p in players if statuses[p] == "Playing"]
            if not targets:
                raise ControlError("Nothing is playing.")
        else:
            # The one playing, or else the one paused most recently (the first paused one).
            playing = [p for p in players if statuses[p] == "Playing"]
            paused = [p for p in players if statuses[p] == "Paused"]
            targets = (playing or paused or players)[:1]
        method = {"pause": "Pause", "play": "Play", "next": "Next", "previous": "Previous"}
        for player in targets:
            self._gdbus(
                "--dest",
                player,
                "--object-path",
                self.MPRIS_PATH,
                "--method",
                f"{self.MPRIS_PLAYER}.{method[action]}",
            )
        return _player_name(targets[0])

    # --- brightness ---

    def _backlight(self) -> Path:
        """The screen's backlight, picked the way GNOME does: firmware, platform, then raw."""
        try:
            devices = [d for d in self.backlight_dir.iterdir() if (d / "brightness").exists()]
        except OSError:
            devices = []
        if not devices:
            raise ControlError("This computer has no screen backlight Vulcan can change.")
        order = {"firmware": 0, "platform": 1, "raw": 2}

        def rank(device: Path) -> tuple[int, str]:
            try:
                kind = (device / "type").read_text(encoding="utf-8").strip()
            except OSError:
                kind = ""
            return order.get(kind, 3), device.name

        return min(devices, key=rank)

    def brightness(self, action: str, value: int) -> int:
        device = self._backlight()
        try:
            maximum = int((device / "max_brightness").read_text(encoding="utf-8"))
            current = int((device / "brightness").read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise ControlError(f"Couldn't read the backlight: {e}") from e
        percent = round(current * 100 / maximum) if maximum else 0
        target = {"up": percent + value, "down": percent - value, "set": value}[action]
        target = clamp(target, MIN_BRIGHTNESS)
        raw = max(1, round(target * maximum / 100))
        if self.which("gdbus"):
            # logind lets the user at the screen set the backlight without root.
            self.run(
                [
                    "gdbus",
                    "call",
                    "--system",
                    "--dest",
                    "org.freedesktop.login1",
                    "--object-path",
                    "/org/freedesktop/login1/session/auto",
                    "--method",
                    "org.freedesktop.login1.Session.SetBrightness",
                    "'backlight'",
                    f"'{device.name}'",
                    f"uint32 {raw}",
                ]
            )
        elif self.which("brightnessctl"):
            self.run(["brightnessctl", "--device", device.name, "set", str(raw)])
        else:
            raise ControlError("Neither 'gdbus' nor 'brightnessctl' is installed.")
        return target

    # --- lock ---

    def lock(self) -> None:
        attempts: list[list[str]] = [
            ["loginctl", "lock-session"],
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.gnome.ScreenSaver",
                "--object-path",
                "/org/gnome/ScreenSaver",
                "--method",
                "org.gnome.ScreenSaver.Lock",
            ],
            ["xdg-screensaver", "lock"],
        ]
        errors: list[str] = []
        for args in attempts:
            if not self.which(args[0]):
                continue
            try:
                self.run(args)
                return
            except ControlError as e:
                errors.append(str(e))
        raise ControlError("Couldn't lock the screen" + (f": {errors[-1]}" if errors else "."))


def _player_name(bus_name: str) -> str:
    """ "org.mpris.MediaPlayer2.spotify" -> "Spotify"; browsers' instance numbers dropped."""
    name = bus_name.removeprefix("org.mpris.MediaPlayer2.").split(".")[0]
    return name.replace("_", " ").replace("-", " ").title()


# Windows virtual-key codes.
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT = 0xB0
VK_MEDIA_PREV = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x2
# One press of a volume key moves Windows' volume by 2%.
WINDOWS_VOLUME_STEP = 2


def _press_key(code: int) -> None:  # pragma: no cover - Windows only
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    user32.keybd_event(code, 0, 0, 0)
    user32.keybd_event(code, 0, KEYEVENTF_KEYUP, 0)


def _lock_workstation() -> None:  # pragma: no cover - Windows only
    if not ctypes.windll.user32.LockWorkStation():  # type: ignore[attr-defined]
        raise ControlError("Windows refused to lock the screen.")


class WindowsControls:
    """Windows. press, runner and locker are swapped in tests."""

    def __init__(
        self,
        press: Callable[[int], None] = _press_key,
        runner: Runner = run,
        locker: Callable[[], None] = _lock_workstation,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        self.press = press
        self.run = runner
        self.locker = locker
        self.pause = pause

    def _presses(self, code: int, count: int) -> None:
        for _ in range(count):
            self.press(code)

    def volume(self, action: str, value: int) -> Volume:
        # The keys can't read the volume or whether it's muted, so this works blind: a volume
        # key unmutes, and 50 presses down reach 0.
        steps = -(-value // WINDOWS_VOLUME_STEP)  # rounded up
        if action == "up":
            self._presses(VK_VOLUME_UP, steps)
        elif action == "down":
            self._presses(VK_VOLUME_DOWN, steps)
        elif action == "set":
            self._presses(VK_VOLUME_DOWN, 100 // WINDOWS_VOLUME_STEP)
            self._presses(VK_VOLUME_UP, value // WINDOWS_VOLUME_STEP)
            return Volume(value, False)
        elif action in ("mute", "unmute"):
            # Up then down: unmuted, at the same volume. Then the mute key mutes it.
            self.press(VK_VOLUME_UP)
            self.press(VK_VOLUME_DOWN)
            if action == "mute":
                self.press(VK_VOLUME_MUTE)
            return Volume(None, action == "mute")
        return Volume(None, False)

    def media(self, action: str) -> str:
        # Windows has one play/pause key: it toggles.
        code = {
            "pause": VK_MEDIA_PLAY_PAUSE,
            "play": VK_MEDIA_PLAY_PAUSE,
            "next": VK_MEDIA_NEXT,
            "previous": VK_MEDIA_PREV,
        }[action]
        self.press(code)
        return ""

    def _powershell(self, script: str) -> str:
        return self.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script])

    def brightness(self, action: str, value: int) -> int:
        try:
            said = self._powershell(
                "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness"
                " -ErrorAction Stop | Select-Object -First 1).CurrentBrightness"
            )
            current = int(said.strip())
        except (ControlError, ValueError) as e:
            raise ControlError(
                "Windows can't change this screen's brightness (it works on laptop screens, "
                "not most desktop monitors)."
            ) from e
        target = {"up": current + value, "down": current - value, "set": value}[action]
        target = clamp(target, MIN_BRIGHTNESS)
        self._powershell(
            "Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods"
            " -ErrorAction Stop | Invoke-CimMethod -MethodName WmiSetBrightness"
            f" -Arguments @{{Timeout=1; Brightness={target}}} | Out-Null"
        )
        return target

    def lock(self) -> None:
        self.locker()


def for_this_system() -> LinuxControls | WindowsControls:
    if sys.platform == "win32":
        return WindowsControls()
    if sys.platform.startswith("linux"):
        return LinuxControls()
    raise ControlError("System controls work on Linux and Windows only.")
