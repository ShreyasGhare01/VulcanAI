"""Pilot skill: Vulcan operates other apps for the user, one approved step at a time.

Three commands, each run only from the user's own words (the model is never offered them):
  "what can I click [in <app>]"            lists the controls of a window.
  "click <control> [in <app>]"             runs that control's own action (click, toggle...).
  "type <text> into <field> [in <app>]"    puts text in a field.

Its permission (ui.operate) is consequential, so every step, listing included, waits for the
user's Approve in the HUD. Steps go through the app's accessibility interface (backend.py), so
nothing moves the mouse or presses keys. Without "in <app>", Vulcan waits a few seconds after
the approval so the user can bring the app to the front, then uses the window in front.

Refused: Vulcan's own window (it must never approve its own requests), password fields,
anything ambiguous (two controls with the same name: say which app or a longer name). The
contents of fields are never read, only the names of controls.
"""

import time
from collections.abc import Callable
from typing import Any

from vulcan.agents.framework import ISkill, ITool, SkillContext
from vulcan.skills.pilot.backend import AppWindow, Backend, Control, PilotError, default_backend

# Seconds between the Approve click and looking for the window in front.
DEFAULT_DELAY_SECONDS = 3
MAX_DELAY_SECONDS = 10
# Vulcan's HUD and desktop app: their titles start with this.
VULCAN_TITLE = "VULCAN"
MAX_LISTED = 40
MAX_TEXT_CHARS = 2000
MAX_TARGET_CHARS = 200
# Words naming a kind of control: "click the OK button" looks for "OK" among buttons.
ROLE_WORDS = {
    "button": ("button",),
    "tab": ("tab",),
    "menu": ("menu",),
    "link": ("link", "hyperlink"),
    "checkbox": ("check box", "checkbox"),
    "box": ("box", "entry", "text", "edit"),
    "field": ("entry", "text", "edit", "box"),
    "option": ("item", "radio", "option"),
    "item": ("item",),
}


def normalize(name: str) -> str:
    """Lowercase, without mnemonic underscores, trailing dots or extra spaces."""
    name = name.replace("_", "").replace("&", "").replace("\u2026", "").rstrip(". ")
    return " ".join(name.lower().split())


def is_vulcan(window: AppWindow) -> bool:
    return window.title.strip().upper().startswith(VULCAN_TITLE) or window.app.lower() == "vulcan"


def find_app(hint: str, windows: list[AppWindow]) -> AppWindow | None:
    """The window of the app the user named: by program name, then by title. Prefers the one
    in front. "text editor" finds gnome-text-editor."""

    def norm(name: str) -> str:
        return normalize(name.replace("-", " ").replace(".", " "))

    wanted = norm(hint)
    if not wanted:
        return None
    for hits in (
        [w for w in windows if norm(w.app) == wanted],
        [w for w in windows if wanted in norm(w.app)],
        [w for w in windows if wanted in norm(w.title)],
    ):
        if hits:
            return sorted(hits, key=lambda w: not w.active)[0]
    return None


def split_app(phrase: str, windows: list[AppWindow]) -> tuple[str, AppWindow | None]:
    """'Save in gedit' -> ('Save', gedit's window). When the words after the last ' in ' name
    no open app ('Sign in with Google'), the whole phrase is the control's name."""
    head, sep, tail = phrase.rpartition(" in ")
    if sep and head.strip():
        window = find_app(tail, windows)
        if window is not None:
            return head.strip(), window
    return phrase.strip(), None


def describe(control: Control) -> str:
    return f'the "{control.name}" {control.role}' if control.name else f"an unnamed {control.role}"


def match_control(controls: list[Control], target: str, want: str) -> Control:
    """The one control the user means. want is "click" or "type". Raises PilotError when none
    or several have that exact name (ignoring case, mnemonics and a trailing "...")."""
    words = target.strip().strip("\"'").split()
    while words and words[0].lower() in ("the", "on", "a"):
        words = words[1:]
    roles: tuple[str, ...] = ()
    if len(words) > 1 and words[-1].lower() in ROLE_WORDS:
        roles = ROLE_WORDS[words[-1].lower()]
    wanted = normalize(" ".join(words))
    if not wanted:
        raise PilotError('Say which control, e.g. "click Save in gedit".')
    usable = [c for c in controls if c.name and (c.actions if want == "click" else c.editable)]
    # With a role word ("the OK button"), first among that kind of control only.
    attempts = [(usable, wanted)]
    if roles:
        typed = [c for c in usable if any(r in c.role.lower() for r in roles)]
        attempts.insert(0, (typed, normalize(" ".join(words[:-1]))))
    # Only an exact name acts: the user approved these words, so a near match ("Delete" for
    # "Delete all") is suggested, never clicked.
    for pool, name in attempts:
        hits = [c for c in pool if normalize(c.name) == name]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            shown = ", ".join(describe(c) for c in hits[:5])
            raise PilotError(
                f'More than one control is called "{target}" ({shown}), so I did nothing.'
            )
    near = [c.name for c in usable if wanted in normalize(c.name)][:5]
    if near:
        names = ", ".join(f'"{n}"' for n in near)
        raise PilotError(f'Nothing is called exactly "{target}". Did you mean {names}?')
    kind = "clickable" if want == "click" else "text"
    raise PilotError(f'I found no {kind} control called "{target}". Ask "what can I click".')


class _PilotTool(ITool):
    """Shared by the three commands: picks the window, refuses Vulcan's own."""

    def __init__(
        self,
        backend_factory: Callable[[], Backend] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.backend_factory = backend_factory
        self.sleep = sleep

    def _delay(self, arguments: dict[str, Any]) -> float:
        try:
            delay = float(arguments.get("delay_seconds", DEFAULT_DELAY_SECONDS))
        except (TypeError, ValueError):
            delay = DEFAULT_DELAY_SECONDS
        return min(max(delay, 0.0), MAX_DELAY_SECONDS)

    def _front_window(self, backend: Backend, arguments: dict[str, Any]) -> AppWindow:
        self.sleep(self._delay(arguments))
        active = [w for w in backend.windows() if w.active]
        if not active:
            raise PilotError(
                'I couldn\'t tell which window is in front. Name the app, e.g. "... in gedit".'
            )
        return active[0]

    def _check(self, window: AppWindow) -> AppWindow:
        if is_vulcan(window):
            raise PilotError(
                "That's Vulcan's own window, which I never operate. Name the app (\"... in "
                'gedit"), or switch to it before the countdown ends.'
            )
        return window

    def execute(self, arguments: dict[str, Any]) -> Any:
        try:
            backend = (self.backend_factory or default_backend)()
        except PilotError as e:
            return f"Couldn't operate the app: {e}"
        try:
            return self.run(backend, arguments)
        except PilotError as e:
            return f"Couldn't operate the app: {e}"
        except Exception as e:  # An app or bus error: report it, don't crash the turn.
            return f"Couldn't operate the app: {type(e).__name__}: {e}"
        finally:
            close = getattr(backend, "close", None)
            if callable(close):
                close()

    def run(self, backend: Backend, arguments: dict[str, Any]) -> str:
        raise NotImplementedError


def _where(window: AppWindow) -> str:
    title = window.title.strip()
    return f'{window.app} ("{title}")' if title and title != window.app else window.app


class LookTool(_PilotTool):
    @property
    def name(self) -> str:
        return "pilot.look"

    @property
    def description(self) -> str:
        return "Lists the controls Vulcan can click or type into in an app's window."

    def run(self, backend: Backend, arguments: dict[str, Any]) -> str:
        app = str(arguments.get("app") or "").strip()
        if app:
            window = find_app(app, backend.windows())
            if window is None:
                raise PilotError(f'No open window belongs to "{app}".')
        else:
            window = self._front_window(backend, arguments)
        self._check(window)
        controls = [c for c in backend.controls(window) if c.name]
        if not controls:
            return (
                f"{_where(window)} shows no controls I can use. Some apps only publish them "
                "with accessibility switched on (see the pilot skill's README)."
            )
        lines = []
        for c in controls[:MAX_LISTED]:
            what = "password field, never typed into" if c.password else c.role
            lines.append(f"- {c.name} ({what})")
        more = len(controls) - MAX_LISTED
        tail = f"\n...and {more} more." if more > 0 else ""
        return f"Controls in {_where(window)}:\n" + "\n".join(lines) + tail


class ClickTool(_PilotTool):
    @property
    def name(self) -> str:
        return "pilot.click"

    @property
    def description(self) -> str:
        return "Clicks a named button, menu item, tab, link or checkbox in an app."

    def run(self, backend: Backend, arguments: dict[str, Any]) -> str:
        phrase = " ".join(str(arguments.get("target") or "").split())
        if not phrase or len(phrase) > MAX_TARGET_CHARS:
            raise PilotError('Say which control, e.g. "click Save in gedit".')
        target, window = split_app(phrase, backend.windows())
        if window is None:
            window = self._front_window(backend, arguments)
        self._check(window)
        control = match_control(backend.controls(window), target, "click")
        action = backend.activate(control)
        return f"Done: {action.lower()} on {describe(control)} in {_where(window)}."


class TypeTool(_PilotTool):
    @property
    def name(self) -> str:
        return "pilot.type"

    @property
    def description(self) -> str:
        return "Types text into a named field in an app."

    def run(self, backend: Backend, arguments: dict[str, Any]) -> str:
        text = str(arguments.get("text") or "")
        phrase = " ".join(str(arguments.get("field") or "").split())
        if not text or not phrase:
            raise PilotError('Say it as "type <text> into <field> [in <app>]".')
        if len(text) > MAX_TEXT_CHARS:
            raise PilotError(f"That's more than {MAX_TEXT_CHARS} characters.")
        target, window = split_app(phrase, backend.windows())
        if window is None:
            window = self._front_window(backend, arguments)
        self._check(window)
        control = match_control(backend.controls(window), target, "type")
        if control.password:
            raise PilotError("I never type into password fields. Type it yourself.")
        how = backend.enter_text(control, text)
        what = "added at the cursor in" if how == "inserted" else "put in"
        return f"Done: {len(text)} characters {what} {describe(control)} in {_where(window)}."


class PilotSkill(ISkill):
    def __init__(self, backend_factory: Callable[[], Backend] | None = None) -> None:
        self.backend_factory = backend_factory

    @property
    def name(self) -> str:
        return "pilot"

    @property
    def tools(self) -> list[ITool]:
        return [
            LookTool(self.backend_factory),
            ClickTool(self.backend_factory),
            TypeTool(self.backend_factory),
        ]


def create_skill(_context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return PilotSkill()
