"""Skill permissions: which skills are enabled, and whether a capability may run.

Rules (CLAUDE.md): every skill starts disabled, and a consequential action needs the user's
approval. A permission is "<area>.<action>" (e.g. "filesystem.read"). Only read-only actions
and harmless device controls ("device.control") can run on an enabled skill alone; any other action (write, delete, shell, network, ...) is
consequential and also needs the user's approval for each use (see vulcan/core/approvals.py).

When the model picks a tool itself (native tool calling), every use asks the user, read-only
ones included, unless the user switched on "Let Vulcan pick tools" for this workspace
(auto_tools, off by default). That switch only covers read-only tools: consequential ones
always ask.
"""

import json
import os
import threading
from pathlib import Path
from typing import Any

from vulcan.core.models import SkillManifest
from vulcan.core.registry import ICapabilityRegistry

# Allowlist: an action not listed here is treated as consequential.
READ_ONLY_ACTIONS = {"read"}
# Device controls that are harmless and undone in a second (volume, media keys, brightness,
# locking the screen: the controls skill). Shreyas chose, on 2026-12-17, to have these run on
# an enabled skill without asking each time, so "volume up" is instant. Like read-only actions
# they still need the skill switched on in the toolbox. Opening or closing apps is not one.
# home.control (the smarthome skill: lights, plugs, LED strips and fans through Home Assistant)
# is the same kind of control; locks, doors and alarms are home.secure and always ask.
INSTANT_ACTIONS = {"control"}


def is_consequential(permission: str) -> bool:
    """True unless the permission's action is known to be read-only or a harmless control."""
    return permission.rsplit(".", 1)[-1] not in READ_ONLY_ACTIONS | INSTANT_ACTIONS


class PermissionGate:
    """Holds the enabled/disabled state of each skill (saved to a JSON file) and decides
    whether a capability may run."""

    def __init__(
        self, registry: ICapabilityRegistry, manifests: list[SkillManifest], state_path: str
    ) -> None:
        self.registry = registry
        self.manifests = {m.name: m for m in manifests}
        self.state_path = Path(state_path)
        self._lock = threading.Lock()
        self._enabled: set[str] = set()
        self._auto_tools = False
        self._load()

    def _load(self) -> None:
        """Reads the saved state. A missing or damaged file enables nothing."""
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            names = data.get("enabled_skills", [])
            auto_tools = data.get("auto_tools", False)
        except (OSError, ValueError, AttributeError):
            return  # Missing or damaged: nothing enabled, the switch off.
        if isinstance(names, list):
            self._enabled = {n for n in names if isinstance(n, str) and n in self.manifests}
        self._auto_tools = auto_tools is True

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        state = {"enabled_skills": sorted(self._enabled), "auto_tools": self._auto_tools}
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)

    @property
    def auto_tools(self) -> bool:
        """True when the user lets the model run read-only tools it picks without asking."""
        return self._auto_tools

    def set_auto_tools(self, enabled: bool) -> None:
        """Switches "Let Vulcan pick tools" on or off and saves the change."""
        with self._lock:
            self._auto_tools = enabled
            self._save()

    def is_enabled(self, skill: str) -> bool:
        return skill in self._enabled

    def set_enabled(self, skill: str, enabled: bool) -> None:
        """Enables or disables a skill and saves the change. Raises KeyError if unknown."""
        if skill not in self.manifests:
            raise KeyError(f"Unknown skill: {skill!r}")
        with self._lock:
            if enabled:
                self._enabled.add(skill)
            else:
                self._enabled.discard(skill)
            self._save()

    def check(self, capability: str) -> str | None:
        """Returns None if the capability may run now, otherwise the reason it may not."""
        providers = self.registry.get_providers(capability)
        if not providers:
            return f"No skill provides '{capability}'."
        enabled = [p for p in providers if p in self._enabled and p in self.manifests]
        if not enabled:
            return (
                f"The '{providers[0]}' skill is disabled. Enable it in the HUD toolbox to "
                f"allow '{capability}'."
            )
        return None

    def approval_needed(self, capability: str, chosen_by_model: bool = False) -> list[str]:
        """The permissions to ask the user about before this use: if any, it needs the user's
        approval. Empty only for a read-only capability that the user asked for by name, or
        that the model picked while "Let Vulcan pick tools" is on.

        Fails closed: it looks at every skill that provides the capability, enabled or not,
        so neither a toggle between check() and this call nor a second provider can skip the
        question. A provider with no manifest counts as consequential."""
        needed: list[str] = []
        declared: list[str] = []
        for provider in self.registry.get_providers(capability):
            manifest = self.manifests.get(provider)
            permissions = manifest.required_permissions if manifest else [f"{provider}.unknown"]
            needed += [p for p in permissions if is_consequential(p) and p not in needed]
            declared += [p for p in permissions if p not in declared]
        if chosen_by_model and not needed and not self._auto_tools:
            # The switch is off: what the model picks asks too, read-only or not.
            needed = declared or [capability]
        return needed

    def list_skills(self) -> list[dict[str, Any]]:
        """Every discovered skill, its declared permissions and whether it's enabled."""
        return [
            {
                "name": m.name,
                "version": m.version,
                "description": m.description,
                "capabilities": list(m.exposed_capabilities),
                "permissions": [
                    {"name": p, "consequential": is_consequential(p)}
                    for p in m.required_permissions
                ],
                "enabled": m.name in self._enabled,
            }
            for m in sorted(self.manifests.values(), key=lambda m: m.name)
        ]
