"""Smart home skill: lights, plugs, LED strips and fans through Home Assistant.

Only from fixed phrases ("lights off", "turn on the desk plug", "set the LEDs to red";
vulcan/cognition/instant.py): the model is never offered these tools. Its permission,
home.control, is a harmless control like the controls skill's (INSTANT_ACTIONS in
vulcan/core/permissions.py), so once the skill is enabled it runs without an Approve pop-up.
Each use is still written to the Life Log.

It only ever touches CONTROL_DOMAINS (light, switch, fan, input_boolean, media_player). Locks,
doors, garage doors and alarms are the homesecurity skill's, which asks every time; asked to
switch one of those, this skill says so and does nothing.
"""

from collections.abc import Callable
from typing import Any

from vulcan.agents.framework import ISkill, ITool, SkillContext
from vulcan.services.home_assistant import (
    COLORS,
    CONTROL_DOMAINS,
    SECURE_DOMAINS,
    Connector,
    Entity,
    HomeAssistant,
    HomeAssistantError,
    names,
    resolve,
)

Connect = Callable[[], HomeAssistant]
POWER_ACTIONS = ("on", "off", "toggle")
DEFAULT_STEP = 20
MAX_TARGET_CHARS = 80


def find(
    home: HomeAssistant, target: str, domains: tuple[str, ...], what: str
) -> list[Entity] | str:
    """The devices target names, or what to tell the user instead."""
    entities = home.entities()
    areas = home.areas()
    match = resolve(target, entities, areas, domains)
    if match.ambiguous:
        return f"More than one {what} fits '{target}': {names(match.entities)}. Say the full name."
    if match.entities:
        return match.entities
    others = [d for d in (CONTROL_DOMAINS + SECURE_DOMAINS) if d not in domains]
    elsewhere = resolve(target, entities, areas, others).entities
    if elsewhere and all(e.domain in SECURE_DOMAINS for e in elsewhere):
        return (
            f"{names(elsewhere)} is a lock, door or alarm. Vulcan only does those through "
            'the homesecurity skill, which asks you first ("lock the front door").'
        )
    if elsewhere:
        return f"{names(elsewhere)} isn't a {what}."
    return f"I couldn't find '{target}' in Home Assistant."


def _by_domain(entities: list[Entity]) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for e in entities:
        grouped.setdefault(e.domain, []).append(e.entity_id)
    return grouped


def done_text(entities: list[Entity], what: str) -> str:
    if len(entities) == 1:
        return f"{entities[0].name} {what}."
    return f"{names(entities)} {what}."


def target_of(arguments: dict[str, Any]) -> str:
    return str(arguments.get("target", "")).strip()[:MAX_TARGET_CHARS]


def power(home: HomeAssistant, arguments: dict[str, Any]) -> str:
    action = str(arguments.get("action", ""))
    target = target_of(arguments)
    if action not in POWER_ACTIONS or not target:
        return "Say which device, such as 'turn off the desk plug'."
    found = find(home, target, CONTROL_DOMAINS, "light or plug")
    if isinstance(found, str):
        return found
    service = {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}[action]
    for domain, ids in _by_domain(found).items():
        home.call(domain, service, {"entity_id": ids})
    return done_text(found, {"on": "on", "off": "off", "toggle": "switched"}[action])


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def light(home: HomeAssistant, arguments: dict[str, Any]) -> str:
    """Colour, brightness ("set ... to 40%") or a step ("dim" -20, "brighten" +20)."""
    target = target_of(arguments)
    color = str(arguments.get("color", "") or "").lower()
    brightness = _int(arguments.get("brightness"))
    step = _int(arguments.get("step"))
    if not target or (not color and brightness is None and step is None):
        return "Say which light and what to do, such as 'set the LEDs to red'."
    if color and color not in COLORS:
        return f"I don't know the colour '{color}'."
    found = find(home, target, ("light",), "light")
    if isinstance(found, str):
        return found
    data: dict[str, Any] = {"entity_id": [e.entity_id for e in found]}
    if color:
        data.update(COLORS[color])
    if brightness is not None:
        data["brightness_pct"] = max(1, min(brightness, 100))
    elif step is not None:
        data["brightness_step_pct"] = max(-90, min(step, 100))
    home.call("light", "turn_on", data)
    if color and brightness is not None:
        return done_text(found, f"{color} at {data['brightness_pct']}%")
    if color:
        return done_text(found, color)
    if brightness is not None:
        return done_text(found, f"at {data['brightness_pct']}%")
    return done_text(found, "dimmed" if (step or 0) < 0 else "brighter")


class HomeTool(ITool):
    """One capability. connect is called on each use (a Connector, which keeps one client
    while the address and token stay the same), so a change in Settings applies at once, and
    tests pass a fake."""

    def __init__(
        self,
        name: str,
        description: str,
        act: Callable[[HomeAssistant, dict[str, Any]], str],
        connect: Connect,
    ) -> None:
        self._name = name
        self._description = description
        self._act = act
        self._connect = connect

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return self._description

    def execute(self, arguments: dict[str, Any]) -> Any:
        try:
            home = self._connect()
        except HomeAssistantError as e:
            return str(e)
        try:
            return self._act(home, arguments)
        except HomeAssistantError as e:
            return str(e)
        except Exception as e:  # Unexpected: report it, don't crash the turn.
            return f"Couldn't do that: {type(e).__name__}."


class SmartHomeSkill(ISkill):
    def __init__(self, connect: Connect) -> None:
        self._connect = connect

    @property
    def name(self) -> str:
        return "smarthome"

    @property
    def tools(self) -> list[ITool]:
        return [
            HomeTool(
                "home.power",
                "Turns a light, plug, LED strip or fan on or off.",
                power,
                self._connect,
            ),
            HomeTool("home.light", "Sets a light's colour or brightness.", light, self._connect),
        ]


def create_skill(context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return SmartHomeSkill(Connector(context.config))
