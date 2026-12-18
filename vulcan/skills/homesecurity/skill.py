"""Home security skill: locks, garage doors, blinds and gates through Home Assistant.

Only from fixed phrases ("lock the front door", "close the garage door";
vulcan/cognition/instant.py): the model is never offered these tools. Its permission,
home.secure, is consequential, so every use waits for the user's Approve in the HUD, and is
denied when no HUD is connected. Alarm panels are left out on purpose: arming and disarming
usually takes a code, and that's better done in Home Assistant itself.
"""

from typing import Any

from vulcan.agents.framework import ISkill, ITool, SkillContext
from vulcan.services.home_assistant import Connector, HomeAssistant
from vulcan.skills.smarthome.skill import Connect, HomeTool, done_text, find, target_of

LOCK_ACTIONS = ("lock", "unlock")
COVER_ACTIONS = ("open", "close")


def lock(home: HomeAssistant, arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", ""))
    target = target_of(arguments)
    if action not in LOCK_ACTIONS or not target:
        return "Say which lock, such as 'lock the front door'."
    found = find(home, target, ("lock",), "lock")
    if isinstance(found, str):
        return found
    home.call("lock", action, {"entity_id": [e.entity_id for e in found]})
    return done_text(found, "locking" if action == "lock" else "unlocking")


def cover(home: HomeAssistant, arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", ""))
    target = target_of(arguments)
    if action not in COVER_ACTIONS or not target:
        return "Say which one, such as 'close the garage door'."
    found = find(home, target, ("cover",), "door, blind or gate")
    if isinstance(found, str):
        return found
    home.call("cover", f"{action}_cover", {"entity_id": [e.entity_id for e in found]})
    return done_text(found, "opening" if action == "open" else "closing")


class HomeSecuritySkill(ISkill):
    def __init__(self, connect: Connect) -> None:
        self._connect = connect

    @property
    def name(self) -> str:
        return "homesecurity"

    @property
    def tools(self) -> list[ITool]:
        return [
            HomeTool("home.lock", "Locks or unlocks a smart lock.", lock, self._connect),
            HomeTool(
                "home.cover", "Opens or closes a garage door, blind or gate.", cover, self._connect
            ),
        ]


def create_skill(context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return HomeSecuritySkill(Connector(context.config))
