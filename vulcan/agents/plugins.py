"""Builds each discovered skill's code from its manifest's entry point, so a new skill is added
by dropping its folder into vulcan/skills: no list to edit.

A skill folder's code runs when Vulcan starts (importing it is like installing it), so only put
code you trust there. Building a skill doesn't enable it: every skill still starts disabled, and
the permission gate decides each use.

A skill whose code breaks the rules is left out (logged), so it can't affect the others:
- its entry point must return an ISkill with the manifest's name;
- each tool must be one of the capabilities its manifest exposes, so a skill can't run code under
  another skill's capability (or permissions);
- no two skills may provide the same tool.
"""

import importlib
from typing import Any

from vulcan.agents.framework import ISkill, SkillContext
from vulcan.utils.logging import get_logger

logger = get_logger("skill_plugins")


def build_skills(manifests: list[Any], context: SkillContext, package: str) -> list[ISkill]:
    """The skills built from each manifest's entry_point, in manifest order.

    manifests: SkillManifest objects from SkillLoader. package: the importable package holding
    the skill folders (e.g. "vulcan.skills")."""
    skills: list[ISkill] = []
    taken: set[str] = set()
    for manifest in manifests:
        if manifest.entry_point is None:
            continue
        module_name, function_name = manifest.entry_point.split(":")
        where = f"{package}.{manifest.name}.{module_name}:{function_name}"
        try:
            factory = getattr(
                importlib.import_module(f"{package}.{manifest.name}.{module_name}"), function_name
            )
            skill = factory(context)
            tool_names = [tool.name for tool in skill.tools]
        except Exception as e:
            logger.error(f"Skill '{manifest.name}': couldn't build it from {where}: {e}. Left out.")
            continue
        problem = _check(manifest, skill, tool_names, taken)
        if problem:
            logger.error(f"Skill '{manifest.name}': {problem}. Left out.")
            continue
        taken.update(tool_names)
        skills.append(skill)
    return skills


def _check(manifest: Any, skill: Any, tool_names: list[str], taken: set[str]) -> str | None:
    if not isinstance(skill, ISkill):
        return "its entry point didn't return a skill"
    if skill.name != manifest.name:
        return f"its code is named '{skill.name}', not '{manifest.name}'"
    undeclared = [n for n in tool_names if n not in manifest.exposed_capabilities]
    if undeclared:
        return f"tools {undeclared} aren't capabilities in its manifest"
    repeated = [n for n in tool_names if n in taken or tool_names.count(n) > 1]
    if repeated:
        return f"tools {sorted(set(repeated))} are already provided"
    return None
