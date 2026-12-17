"""Controls skill: volume, media, brightness and the lock screen, answered with no model call.

Only from fixed phrases ("volume up", "pause", "lock the screen"; vulcan/cognition/instant.py):
the model is never offered these tools. Their permission, device.control, is a harmless
control (vulcan/core/permissions.py), so once the skill is enabled in the toolbox they run
without an Approve pop-up. Each use is still written to the Life Log.
"""

from collections.abc import Callable
from typing import Any

from vulcan.agents.framework import ISkill, ITool, SkillContext
from vulcan.skills.controls.backends import (
    ControlError,
    LinuxControls,
    Volume,
    WindowsControls,
    clamp,
    for_this_system,
)

Backend = LinuxControls | WindowsControls
VOLUME_ACTIONS = ("up", "down", "set", "mute", "unmute")
MEDIA_ACTIONS = ("pause", "play", "next", "previous")
BRIGHTNESS_ACTIONS = ("up", "down", "set")


def _value(arguments: dict[str, Any]) -> int:
    try:
        return clamp(int(arguments.get("value", 10)))
    except (TypeError, ValueError):
        return 10


def _say_volume(action: str, volume: Volume) -> str:
    if volume.muted:
        return "Muted."
    if action == "unmute":
        return "Unmuted." if volume.percent is None else f"Unmuted, volume {volume.percent}%."
    if volume.percent is None:
        return {"up": "Volume up.", "down": "Volume down."}.get(action, "Done.")
    return f"Volume {volume.percent}%."


class ControlTool(ITool):
    """One capability. backend is resolved when first used, so a skill that is never used
    costs nothing, and tests pass a fake."""

    def __init__(
        self,
        name: str,
        description: str,
        act: Callable[[Backend, dict[str, Any]], str],
        backend: Callable[[], Backend] = for_this_system,
    ) -> None:
        self._name = name
        self._description = description
        self._act = act
        self._backend = backend

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return self._description

    def execute(self, arguments: dict[str, Any]) -> Any:
        try:
            return self._act(self._backend(), arguments)
        except ControlError as e:
            return f"Couldn't do that: {e}"
        except Exception as e:  # An unexpected system error: report it, don't crash the turn.
            return f"Couldn't do that: {type(e).__name__}: {e}"


def _volume(backend: Backend, arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", ""))
    if action not in VOLUME_ACTIONS:
        return f"Unknown volume action: {action!r}."
    return _say_volume(action, backend.volume(action, _value(arguments)))


def _media(backend: Backend, arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", ""))
    if action not in MEDIA_ACTIONS:
        return f"Unknown media action: {action!r}."
    player = backend.media(action)
    done = {"pause": "Paused", "play": "Playing", "next": "Next track", "previous": "Back a track"}
    if isinstance(backend, WindowsControls) and action in ("pause", "play"):
        return "Play/pause pressed."  # Windows' one key toggles.
    return f"{done[action]}{f' ({player})' if player else ''}."


def _brightness(backend: Backend, arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", ""))
    if action not in BRIGHTNESS_ACTIONS:
        return f"Unknown brightness action: {action!r}."
    return f"Brightness {backend.brightness(action, _value(arguments))}%."


def _lock(backend: Backend, _arguments: dict[str, Any]) -> str:
    backend.lock()
    return "Locked."


class ControlsSkill(ISkill):
    def __init__(self, backend: Callable[[], Backend] | None = None) -> None:
        self._backend: Backend | None = None
        self._make = backend or for_this_system

    def _get(self) -> Backend:
        if self._backend is None:
            self._backend = self._make()
        return self._backend

    @property
    def name(self) -> str:
        return "controls"

    @property
    def tools(self) -> list[ITool]:
        return [
            ControlTool(
                "controls.volume",
                "Turns the volume up or down, sets it, or mutes it.",
                _volume,
                self._get,
            ),
            ControlTool(
                "controls.media", "Plays, pauses or skips what's playing.", _media, self._get
            ),
            ControlTool(
                "controls.brightness", "Changes the screen's brightness.", _brightness, self._get
            ),
            ControlTool("controls.lock", "Locks the screen.", _lock, self._get),
        ]


def create_skill(_context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return ControlsSkill()
