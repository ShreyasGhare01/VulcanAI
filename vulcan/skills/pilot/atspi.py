"""The pilot skill's Linux backend: AT-SPI, the accessibility interface GNOME's screen reader
uses, spoken to directly over D-Bus with jeepney (pure Python, so it works in a venv on any
Python version, without PyGObject).

What works on both X11 and Wayland, and is all this uses: reading the tree of controls that
apps publish, running a control's own action (a button's "click"), and setting a field's text.
What would not work on Wayland, and so is never used: synthesized mouse clicks and key presses
(AT-SPI's GenerateMouseEvent and key synthesis go through X11) and screen coordinates.

Apps that publish their controls: GTK and GNOME apps always; Firefox and LibreOffice when
accessibility is on, which GNOME turns on while the AT-SPI bus runs; Chromium-based browsers
and Electron apps only with accessibility switched on (see the skill's README); Qt apps with
QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1. Snap and Flatpak apps reach the bus through their portals.
"""

import time
from typing import Any

from vulcan.skills.pilot.backend import AppWindow, Control, PilotError

REGISTRY = "org.a11y.atspi.Registry"
ROOT_PATH = "/org/a11y/atspi/accessible/root"
ACCESSIBLE = "org.a11y.atspi.Accessible"
ACTION = "org.a11y.atspi.Action"
EDITABLE_TEXT = "org.a11y.atspi.EditableText"
TEXT = "org.a11y.atspi.Text"
COMPONENT = "org.a11y.atspi.Component"
NULL_PATH = "/org/a11y/atspi/null"

# AtspiStateType bit numbers.
STATE_ACTIVE = 1
STATE_EDITABLE = 7
STATE_ENABLED = 8
STATE_MULTI_LINE = 17
STATE_SENSITIVE = 24
STATE_SHOWING = 25

WINDOW_ROLES = {"frame", "window", "dialog", "alert", "file chooser"}
PASSWORD_ROLES = {"password text"}
# Not apps the user means: GNOME's own shell and its window frames.
SKIPPED_APPS = {"gnome-shell", "mutter-x11-frames"}

# One D-Bus call to a hung app must not hang Vulcan.
CALL_TIMEOUT_S = 2.0
# Walking a big app (a browser page) stops at these limits.
MAX_DEPTH = 30
MAX_NODES = 2500
WALK_SECONDS = 8.0


def _has(states: list[int], bit: int) -> bool:
    word, offset = divmod(bit, 32)
    return word < len(states) and bool(states[word] >> offset & 1)


class AtspiBackend:
    def __init__(self) -> None:
        try:
            from jeepney import DBusAddress, new_method_call
            from jeepney.io.blocking import open_dbus_connection
            from jeepney.wrappers import unwrap_msg
        except ImportError as e:
            raise PilotError(
                "The jeepney package is missing. Install it with: pip install jeepney"
            ) from e
        self._address = DBusAddress
        self._call_new = new_method_call
        self._unwrap = unwrap_msg
        try:
            with open_dbus_connection(bus="SESSION") as session:
                reply = session.send_and_get_reply(
                    new_method_call(
                        DBusAddress(
                            "/org/a11y/bus", bus_name="org.a11y.Bus", interface="org.a11y.Bus"
                        ),
                        "GetAddress",
                    ),
                    timeout=CALL_TIMEOUT_S,
                )
                address = unwrap_msg(reply)[0]
            self._conn = open_dbus_connection(bus=address)
        except Exception as e:
            raise PilotError(
                "Couldn't reach the accessibility bus (AT-SPI). On GNOME it runs by itself; "
                f"elsewhere install at-spi2-core. ({type(e).__name__}: {e})"
            ) from e

    def close(self) -> None:
        self._conn.close()

    # --- D-Bus helpers ---

    def _call(
        self, ref: tuple[str, str], interface: str, method: str, sig: str = "", *args: Any
    ) -> Any:
        bus_name, path = ref
        msg = self._call_new(
            self._address(path, bus_name=bus_name, interface=interface), method, sig or None, args
        )
        return self._unwrap(self._conn.send_and_get_reply(msg, timeout=CALL_TIMEOUT_S))

    def _prop(self, ref: tuple[str, str], interface: str, name: str) -> Any:
        bus_name, path = ref
        msg = self._call_new(
            self._address(path, bus_name=bus_name, interface="org.freedesktop.DBus.Properties"),
            "Get",
            "ss",
            (interface, name),
        )
        return self._unwrap(self._conn.send_and_get_reply(msg, timeout=CALL_TIMEOUT_S))[0][1]

    def _children(self, ref: tuple[str, str]) -> list[tuple[str, str]]:
        children = self._call(ref, ACCESSIBLE, "GetChildren")[0]
        return [(b, p) for b, p in children if p != NULL_PATH]

    def _role(self, ref: tuple[str, str]) -> str:
        return str(self._call(ref, ACCESSIBLE, "GetRoleName")[0])

    def _states(self, ref: tuple[str, str]) -> list[int]:
        return list(self._call(ref, ACCESSIBLE, "GetState")[0])

    def _name(self, ref: tuple[str, str]) -> str:
        return str(self._prop(ref, ACCESSIBLE, "Name") or "")

    # --- Backend ---

    def windows(self) -> list[AppWindow]:
        found: list[AppWindow] = []
        for app_ref in self._children((REGISTRY, ROOT_PATH)):
            try:
                app = self._name(app_ref)
                if app in SKIPPED_APPS:
                    continue
                for ref in self._children(app_ref):
                    if self._role(ref) not in WINDOW_ROLES:
                        continue
                    states = self._states(ref)
                    found.append(
                        AppWindow(
                            app=app,
                            title=self._name(ref),
                            active=_has(states, STATE_ACTIVE),
                            handle=ref,
                        )
                    )
            except Exception:
                continue  # An app that hangs or quits while we look is left out.
        return found

    def controls(self, window: AppWindow) -> list[Control]:
        found: list[Control] = []
        deadline = time.monotonic() + WALK_SECONDS
        stack: list[tuple[tuple[str, str], int]] = [(window.handle, 0)]
        visited = 0
        while stack and visited < MAX_NODES and time.monotonic() < deadline:
            ref, depth = stack.pop()
            visited += 1
            try:
                states = self._states(ref)
                if depth and not _has(states, STATE_SHOWING):
                    continue  # Hidden, and so is everything inside it.
                control = self._control(ref, states)
                if control is not None:
                    found.append(control)
                if depth < MAX_DEPTH:
                    # Reversed, so the walk goes in the window's own order.
                    stack += [(child, depth + 1) for child in reversed(self._children(ref))]
            except Exception:
                continue
        return found

    def _control(self, ref: tuple[str, str], states: list[int]) -> Control | None:
        if not (_has(states, STATE_SENSITIVE) or _has(states, STATE_ENABLED)):
            return None
        interfaces = set(self._call(ref, ACCESSIBLE, "GetInterfaces")[0])
        role = self._role(ref)
        editable = EDITABLE_TEXT in interfaces and _has(states, STATE_EDITABLE)
        actions: list[str] = []
        if ACTION in interfaces:
            actions = [str(a[0]) for a in self._call(ref, ACTION, "GetActions")[0]]
        if not actions and not editable:
            return None
        return Control(
            name=" ".join(self._name(ref).split()),
            role=role,
            actions=actions,
            editable=editable,
            multi_line=_has(states, STATE_MULTI_LINE),
            password=role in PASSWORD_ROLES,
            handle=ref,
        )

    def activate(self, control: Control) -> str:
        if not control.actions:
            raise PilotError(f'"{control.name}" has nothing to click.')
        preferred = ("click", "press", "activate", "toggle", "jump", "open")
        index = next((i for i, a in enumerate(control.actions) if a.lower() in preferred), 0)
        done = self._call(control.handle, ACTION, "DoAction", "i", index)[0]
        if not done:
            raise PilotError(f'The app refused to {control.actions[index]} "{control.name}".')
        return control.actions[index]

    def enter_text(self, control: Control, text: str) -> str:
        if control.multi_line:
            # A document: add at the cursor rather than replace what's there.
            position = int(self._prop(control.handle, TEXT, "CaretOffset"))
            if position < 0:
                position = int(self._prop(control.handle, TEXT, "CharacterCount"))
            done = self._call(
                control.handle, EDITABLE_TEXT, "InsertText", "isi", position, text, len(text)
            )[0]
            how = "inserted"
        else:
            done = self._call(control.handle, EDITABLE_TEXT, "SetTextContents", "s", text)[0]
            how = "replaced"
        if not done:
            raise PilotError(f'The app refused text in "{control.name}".')
        return how
