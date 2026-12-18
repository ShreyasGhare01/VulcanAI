"""Instant commands: fixed phrases for the computer itself ("volume up", "pause", "brightness
50", "lock the screen", "open firefox") and the smart home ("lights off", "set the LEDs to
red", "lock the front door") that run without a model call.

parse_instant() only recognises the words; the controls, apps, smarthome and homesecurity
skills do the work, through
the command bus like every other tool, so the permission gate still decides. Anything that
doesn't match exactly goes to the model as usual, so "play some jazz" or "open up about it"
is never taken for a command.
"""

import re
from typing import Any

from vulcan.services.home_assistant import COLORS

# Said before or after a command, and dropped: "Vulcan, volume up please".
_LEAD = re.compile(r"^(?:(?:hey|ok|okay)\s+)?(?:vulcan\s+)?(?:please\s+|can you\s+|could you\s+)?")
_TAIL = re.compile(r"\s+(?:please|now|for me)$")
# One step of "volume up" or "brighter", in percent.
DEFAULT_STEP = 10

_NUMBER = r"(\d{1,3})\s*(?:%|percent|per cent)?"
_BY = rf"(?:\s+by\s+{_NUMBER})?"

_VOLUME_WORD = r"(?:the\s+)?(?:volume|sound)"
_VOLUME_UP = re.compile(
    rf"^(?:{_VOLUME_WORD}\s+up|turn\s+{_VOLUME_WORD}\s+up|turn\s+up\s+{_VOLUME_WORD}"
    rf"|(?:increase|raise)\s+{_VOLUME_WORD}|louder){_BY}$"
)
_VOLUME_DOWN = re.compile(
    rf"^(?:{_VOLUME_WORD}\s+down|turn\s+{_VOLUME_WORD}\s+down|turn\s+down\s+{_VOLUME_WORD}"
    rf"|(?:decrease|lower|reduce)\s+{_VOLUME_WORD}|quieter|softer){_BY}$"
)
_VOLUME_SET = re.compile(rf"^(?:set\s+)?{_VOLUME_WORD}\s+(?:to\s+|at\s+)?{_NUMBER}$")
_AUDIO = r"(?:\s+(?:the\s+)?(?:sound|audio|volume|speakers?|computer|pc|laptop))?"
_MUTE = re.compile(rf"^mute{_AUDIO}$")
_UNMUTE = re.compile(rf"^unmute{_AUDIO}$")

_THING = r"\s+(?:the\s+)?(?:music|song|track|video|media|playback)"
_TRACK = r"(?:this\s+|the\s+)?(?:song|track|video)"
_MEDIA = (
    (re.compile(rf"^pause(?:{_THING})?$|^stop{_THING}$"), "pause"),
    (re.compile(rf"^(?:play|resume|unpause)(?:{_THING})?$|^continue{_THING}$"), "play"),
    (re.compile(rf"^(?:next|skip)\s+{_TRACK}$|^skip$"), "next"),
    (re.compile(rf"^(?:previous|prev|last|go back a)\s+{_TRACK}$"), "previous"),
)
# Not taken alone: "stop", "next" and "continue" mean other things in a chat more often.

_BRIGHTNESS = r"(?:the\s+)?(?:screen\s+|display\s+)?brightness"
_BRIGHT_UP = re.compile(
    rf"^(?:{_BRIGHTNESS}\s+up|turn\s+{_BRIGHTNESS}\s+up|turn\s+up\s+{_BRIGHTNESS}"
    rf"|(?:increase|raise)\s+{_BRIGHTNESS}|brighter|brighten(?:\s+the)?(?:\s+screen)?)"
    rf"{_BY}$"
)
_BRIGHT_DOWN = re.compile(
    rf"^(?:{_BRIGHTNESS}\s+down|turn\s+{_BRIGHTNESS}\s+down|turn\s+down\s+{_BRIGHTNESS}"
    rf"|(?:decrease|lower|reduce)\s+{_BRIGHTNESS}|dimmer|dim(?:\s+the)?(?:\s+screen)?)"
    rf"{_BY}$"
)
_BRIGHT_SET = re.compile(rf"^(?:set\s+)?{_BRIGHTNESS}\s+(?:to\s+|at\s+)?{_NUMBER}$")

_LOCK = re.compile(
    r"^lock(?:\s+(?:the|my)?\s*(?:screen|computer|pc|laptop|desktop|session|workstation))?$"
)

# "open <app>", "close <app>": the app's name is at most this many words, and looks like a name
# (no paths, files or sentences).
MAX_APP_WORDS = 4
_OPEN = re.compile(r"^(?:open|launch)\s+(?:the\s+)?(?:app\s+)?(.+?)(?:\s+app)?$")
_CLOSE = re.compile(r"^(?:close|quit|exit)\s+(?:the\s+)?(?:app\s+)?(.+?)(?:\s+app)?$")
_APP_NAME = re.compile(r"^[\w][\w +&'-]*$")
# "open a new tab", "close my eyes", "open it": not names of apps.
_NOT_APPS = {"a", "an", "my", "your", "it", "this", "that", "these", "those", "up", "file"}

# --- the smart home (Home Assistant: the smarthome and homesecurity skills) ---

_PERCENT = r"(\d{1,3})\s*(?:%|percent|per cent)"
_COLOR = "|".join(re.escape(c) for c in sorted(COLORS, key=len, reverse=True))
_KIND = (
    r"(?:lights?|lamps?|bulbs?|leds?|(?:led\s+)?strips?|plugs?|outlets?|sockets?"
    r"|switch(?:es)?|fans?|tv)"
)
# "turn off the desk plug", "switch the fan on", "lights off", "toggle the lamp".
_POWER_FRONT = re.compile(r"^(?:turn|switch|power)\s+(on|off)\s+(.+)$")
_POWER_BACK = re.compile(r"^(?:turn|switch|power)\s+(.+?)\s+(on|off)$")
_POWER_BARE = re.compile(rf"^((?:.+\s)?{_KIND})\s+(on|off)$")
_TOGGLE = re.compile(r"^toggle\s+(.+)$")
# "set the LEDs to red", "make the desk lamp blue at 50%", "turn the lights warm white".
_LIGHT_COLOR = re.compile(
    rf"^(?:set|make|turn|change)\s+(.+?)\s+(?:to\s+|colou?r\s+to\s+)?({_COLOR})"
    rf"(?:\s+at\s+{_PERCENT})?$"
)
# "set the bedroom lights to 30%", "dim the lamp to 20 percent".
_LIGHT_LEVEL = re.compile(rf"^(?:set|dim|turn)\s+(.+?)\s+(?:brightness\s+)?(?:to|at)\s+{_PERCENT}$")
# "dim the lights", "brighten the desk lamp" (the screen is the controls skill's, above).
_LIGHT_STEP = re.compile(r"^(dim|brighten)\s+(.+)$")
LIGHT_STEP = 20
_LOCK_DEVICE = re.compile(r"^(lock|unlock)\s+(.+)$")
_LOCK_WORDS = re.compile(r"\b(?:door|lock|deadbolt|gate|garage)\b")
_COVER = re.compile(
    r"^(open|close|raise|lower)\s+(.*\b(?:garage|garage\s+doors?|doors?|blinds?|curtains?"
    r"|shades?|shutters?|gates?|awnings?))$"
)
# Things that are switched on and off but aren't smart home devices: these go to the model.
_NOT_DEVICES = re.compile(
    r"\b(?:it|this|that|these|those|everything|screen|display|monitor|computer|pc|laptop"
    r"|desktop|session|workstation|phone|volume|sound|audio|music|speakers?|mic|microphone"
    r"|camera|webcam|wi-?fi|bluetooth|notifications?|alarms?|timers?|reminders?|voice"
    r"|listening|wake word|dark mode|caps lock|vulcan|mode|setting|settings)\b"
)
MAX_DEVICE_WORDS = 6


def _device(name: str) -> str | None:
    """The device as said ("the lights in the bedroom" -> "bedroom lights"), or None when it
    isn't one."""
    name = re.sub(r"^(?:the|my|all(?:\s+the)?)\s+", "", name.strip())
    if m := re.fullmatch(r"(.+?)\s+in\s+(?:the\s+|my\s+)?(.+)", name):
        name = f"{m[2]} {m[1]}"
    words = name.split()
    if not words or len(words) > MAX_DEVICE_WORDS or words[0] in _NOT_APPS:
        return None
    if _NOT_DEVICES.search(name):
        return None
    return name


def _home(said: str) -> dict[str, Any] | None:
    for pattern, swap in ((_POWER_FRONT, False), (_POWER_BACK, True), (_POWER_BARE, True)):
        if m := pattern.fullmatch(said):
            action, name = (m[2], m[1]) if swap else (m[1], m[2])
            device = _device(name)
            return (
                {"capability": "home.power", "action": action, "target": device} if device else None
            )
    if m := _TOGGLE.fullmatch(said):
        device = _device(m[1])
        return (
            {"capability": "home.power", "action": "toggle", "target": device} if device else None
        )
    if m := _LIGHT_COLOR.fullmatch(said):
        device = _device(m[1])
        if device is None:
            return None
        command: dict[str, Any] = {"capability": "home.light", "target": device, "color": m[2]}
        if m[3]:
            command["brightness"] = min(int(m[3]), 100)
        return command
    if m := _LIGHT_LEVEL.fullmatch(said):
        device = _device(m[1])
        if device is None:
            return None
        return {"capability": "home.light", "target": device, "brightness": min(int(m[2]), 100)}
    if m := _LIGHT_STEP.fullmatch(said):
        device = _device(m[2])
        if device is None:
            return None
        step = -LIGHT_STEP if m[1] == "dim" else LIGHT_STEP
        return {"capability": "home.light", "target": device, "step": step}
    if m := _LOCK_DEVICE.fullmatch(said):
        device = _device(m[2])
        if device is None or not _LOCK_WORDS.search(device):
            return None
        return {"capability": "home.lock", "action": m[1], "target": device}
    if m := _COVER.fullmatch(said):
        device = _device(m[2])
        if device is None:
            return None
        action = "open" if m[1] in ("open", "raise") else "close"
        return {"capability": "home.cover", "action": action, "target": device}
    return None


# Every capability parse_instant can return. The router skips building the chat context for
# these: they never reach the model, and that work is most of an instant command's time.
INSTANT_CAPABILITIES = frozenset(
    {
        "controls.volume",
        "controls.media",
        "controls.brightness",
        "controls.lock",
        "apps.open",
        "apps.close",
        "home.power",
        "home.light",
        "home.lock",
        "home.cover",
    }
)


def normalize(text: str) -> str:
    """Lowercase, punctuation and courtesy words dropped: "Vulcan, volume up please!" ->
    "volume up"."""
    cleaned = text.lower().replace("\u2019", "'")
    cleaned = re.sub(r"[^\w%'&+ -]+", " ", cleaned)
    cleaned = " ".join(cleaned.split())
    cleaned = _LEAD.sub("", cleaned, count=1)
    cleaned = _TAIL.sub("", cleaned)
    return cleaned.strip()


def _step(match: re.Match[str]) -> int:
    value = match.group(1)
    return min(int(value), 100) if value else DEFAULT_STEP


def _app(name: str) -> str | None:
    name = name.strip()
    words = name.split()
    if not words or len(words) > MAX_APP_WORDS or words[0] in _NOT_APPS:
        return None
    return name if _APP_NAME.fullmatch(name) else None


def parse_instant(text: str) -> dict[str, Any] | None:
    """The capability command for an instant phrase, or None if it isn't one."""
    said = normalize(text)
    if not said or len(said) > 60:
        return None

    if m := _VOLUME_UP.fullmatch(said):
        return {"capability": "controls.volume", "action": "up", "value": _step(m)}
    if m := _VOLUME_DOWN.fullmatch(said):
        return {"capability": "controls.volume", "action": "down", "value": _step(m)}
    if m := _VOLUME_SET.fullmatch(said):
        return {"capability": "controls.volume", "action": "set", "value": min(int(m[1]), 100)}
    if _MUTE.fullmatch(said):
        return {"capability": "controls.volume", "action": "mute"}
    if _UNMUTE.fullmatch(said):
        return {"capability": "controls.volume", "action": "unmute"}

    for pattern, action in _MEDIA:
        if pattern.fullmatch(said):
            return {"capability": "controls.media", "action": action}

    if m := _BRIGHT_UP.fullmatch(said):
        return {"capability": "controls.brightness", "action": "up", "value": _step(m)}
    if m := _BRIGHT_DOWN.fullmatch(said):
        return {"capability": "controls.brightness", "action": "down", "value": _step(m)}
    if m := _BRIGHT_SET.fullmatch(said):
        return {"capability": "controls.brightness", "action": "set", "value": min(int(m[1]), 100)}

    if _LOCK.fullmatch(said):
        return {"capability": "controls.lock"}

    # Before "open"/"close" an app: "close the garage door" is a door, not an app.
    if (home := _home(said)) is not None:
        return home

    for pattern, capability in ((_OPEN, "apps.open"), (_CLOSE, "apps.close")):
        if m := pattern.fullmatch(said):
            app = _app(m[1])
            if app is not None:
                return {"capability": capability, "app": app}
            return None
    return None
