"""Apps skill: opens and closes apps by name ("open firefox", "close spotify").

Only from fixed phrases (vulcan/cognition/instant.py): the model is never offered these tools.
Its permission, apps.manage, is consequential, so each use waits for the user's Approve.
Closing asks the app to quit (it can save first); it never force-kills, and never touches
Vulcan or what started it.
"""

from collections.abc import Callable
from typing import Any

from vulcan.agents.framework import ISkill, ITool, SkillContext
from vulcan.skills.apps.finder import AppError, LinuxApps, WindowsApps, for_this_system

Backend = LinuxApps | WindowsApps
MAX_NAME_CHARS = 60


class AppTool(ITool):
    def __init__(self, name: str, backend: Callable[[], Backend]) -> None:
        self._name = name
        self._backend = backend

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return "Opens an app by name." if self._name == "apps.open" else "Closes an app by name."

    def execute(self, arguments: dict[str, Any]) -> Any:
        said = " ".join(str(arguments.get("app") or "").split())
        if not said:
            return "Which app?"
        if len(said) > MAX_NAME_CHARS:
            return "That's too long for an app's name."
        try:
            backend = self._backend()
            app = backend.find(said)
            if app is None:
                return f'I couldn\'t find an app called "{said}".'
            if self._name == "apps.open":
                backend.open(app)
                return f"Opening {app.name}."
            closed = backend.close(app)
            if not closed:
                return f"{app.name} doesn't seem to be running."
            return f"Asked {app.name} to close."
        except AppError as e:
            return f"Couldn't do that: {e}"
        except Exception as e:  # An unexpected system error: report it, don't crash the turn.
            return f"Couldn't do that: {type(e).__name__}: {e}"


class AppsSkill(ISkill):
    def __init__(self, backend: Callable[[], Backend] | None = None) -> None:
        self._backend: Backend | None = None
        self._make = backend or for_this_system

    def _get(self) -> Backend:
        if self._backend is None:
            self._backend = self._make()
        return self._backend

    @property
    def name(self) -> str:
        return "apps"

    @property
    def tools(self) -> list[ITool]:
        return [AppTool("apps.open", self._get), AppTool("apps.close", self._get)]


def create_skill(_context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return AppsSkill()
