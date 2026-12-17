"""What the pilot skill needs from an accessibility interface, and which one this OS has.

Each backend reads the controls that apps publish for screen readers (AT-SPI on Linux, UI
Automation on Windows) and acts on one through that same interface: a button's own "click"
action, a field's own "set text". Nothing synthesizes mouse moves or key presses, so an action
can only ever reach the control it was aimed at, and it works the same on X11 and Wayland.
"""

import sys
from dataclasses import dataclass
from typing import Any, Protocol


class PilotError(Exception):
    """Something the user should be told in plain words (no app found, nothing matched...)."""


@dataclass
class AppWindow:
    app: str  # The program, e.g. "gnome-text-editor" or "notepad".
    title: str  # The window's title.
    active: bool  # True for the window in front.
    handle: Any = None  # The backend's own reference.


@dataclass
class Control:
    name: str  # What it says, e.g. "Save".
    role: str  # e.g. "push button", "text", "menu item".
    actions: list[str]  # Its own actions, e.g. ["click"]. Empty: can't be clicked.
    editable: bool = False  # True for a field that takes text.
    multi_line: bool = False  # True for a document or text area, not a one-line field.
    password: bool = False  # True for a password field: never typed into.
    handle: Any = None


class Backend(Protocol):
    def windows(self) -> list[AppWindow]:
        """Every app window that is open, the one in front marked active."""
        ...

    def controls(self, window: AppWindow) -> list[Control]:
        """The window's visible controls that can be clicked or typed into."""
        ...

    def activate(self, control: Control) -> str:
        """Runs the control's own default action; returns the action's name."""
        ...

    def enter_text(self, control: Control, text: str) -> str:
        """Puts text in an editable control; returns "replaced" or "inserted"."""
        ...


def default_backend() -> Backend:
    """The backend for this OS. Raises PilotError where there is none."""
    if sys.platform.startswith("linux"):
        from vulcan.skills.pilot.atspi import AtspiBackend

        return AtspiBackend()
    if sys.platform == "win32":
        from vulcan.skills.pilot.uia import UiaBackend

        return UiaBackend()
    raise PilotError("Operating apps works on Linux and Windows only.")
