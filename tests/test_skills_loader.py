import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from vulcan.agents.framework import SkillContext
from vulcan.agents.plugins import build_skills
from vulcan.config import VulcanConfig
from vulcan.core.models import SkillManifest
from vulcan.core.registry import CapabilityRegistry
from vulcan.core.skills_loader import SkillLoader


def test_skills_loader_isolation_and_validation(tmp_path: Any) -> None:
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()

    # Create a valid skill pack
    skill_valid = skills_dir / "filesystem"
    skill_valid.mkdir()
    manifest_valid = {
        "manifest_version": 1,
        "name": "filesystem",
        "version": "1.0.0",
        "author": "Core",
        "description": "Valid Pack",
        "exposed_capabilities": ["filesystem.read"],
    }
    with open(skill_valid / "manifest.json", "w") as f:
        json.dump(manifest_valid, f)

    # Create an invalid skill pack (unsupported/low manifest_version)
    skill_invalid_version = skills_dir / "old_skill"
    skill_invalid_version.mkdir()
    manifest_invalid = {
        "manifest_version": 0,  # Invalid version!
        "name": "old_skill",
        "version": "0.1.0",
        "author": "Legacy",
        "description": "Invalid manifest version",
        "exposed_capabilities": ["legacy.run"],
    }
    with open(skill_invalid_version / "manifest.json", "w") as f:
        json.dump(manifest_invalid, f)

    # Run the loader and verify failure isolation
    registry = CapabilityRegistry()
    loader = SkillLoader(registry=registry, skills_dir=str(skills_dir))
    discovered = loader.discover_and_register_all()

    # The loader should skip 'old_skill' but successfully load 'filesystem'
    assert len(discovered) == 1
    assert discovered[0].name == "filesystem"
    assert registry.has_capability("filesystem.read")
    assert not registry.has_capability("legacy.run")


def _write_manifest(skills_dir: Any, folder: str, **fields: Any) -> None:
    manifest = {
        "manifest_version": 1,
        "name": folder,
        "version": "1.0.0",
        "author": "Test",
        "description": "test",
        "required_permissions": ["notes.read"],
        "exposed_capabilities": ["notes.read"],
    }
    manifest.update(fields)
    (skills_dir / folder).mkdir()
    with open(skills_dir / folder / "manifest.json", "w", encoding="utf-8") as f:
        json.dump(manifest, f)


def test_manifests_that_break_the_rules_are_skipped(tmp_path: Any) -> None:
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    _write_manifest(skills_dir, "good")
    _write_manifest(skills_dir, "future", manifest_version=2)
    _write_manifest(skills_dir, "badperm", required_permissions=["read everything"])
    _write_manifest(skills_dir, "badcap", exposed_capabilities=["NotDotted"])
    _write_manifest(skills_dir, "nocaps", exposed_capabilities=[])
    _write_manifest(skills_dir, "repeats", required_permissions=["a.read", "a.read"])
    _write_manifest(skills_dir, "folder", name="othername")
    _write_manifest(skills_dir, "Upper", name="Upper")

    registry = CapabilityRegistry()
    discovered = SkillLoader(
        registry=registry, skills_dir=str(skills_dir)
    ).discover_and_register_all()
    assert [m.name for m in discovered] == ["good"]


def test_the_shipped_skills_have_valid_manifests() -> None:
    registry = CapabilityRegistry()
    discovered = SkillLoader(registry=registry).discover_and_register_all()
    assert {m.name for m in discovered} >= {"filesystem", "filewriter"}
    assert registry.has_capability("filesystem.write")


# --- skill code from entry points (vulcan/agents/plugins.py) ---

PLUGIN_CODE = """
from vulcan.agents.framework import ISkill, ITool


class Tool(ITool):
    def __init__(self, name):
        self._name = name

    @property
    def name(self):
        return self._name

    @property
    def description(self):
        return "test tool"

    def execute(self, arguments):
        return "ran " + self._name


class Skill(ISkill):
    def __init__(self, name, tools):
        self._name = name
        self._tools = tools

    @property
    def name(self):
        return self._name

    @property
    def tools(self):
        return [Tool(t) for t in self._tools]


def create_skill(context):
    return Skill(SKILL, TOOLS)


def broken(context):
    raise RuntimeError("no luck")
"""


def _plugin(root: Path, folder: str, code_name: str, tools: list[str], entry: str) -> None:
    (root / folder).mkdir(parents=True)
    manifest = {
        "manifest_version": 1,
        "name": folder,
        "version": "1.0.0",
        "author": "t",
        "description": "d",
        "required_permissions": [f"{folder}.read"],
        "exposed_capabilities": [f"{folder}.look"],
        "entry_point": entry,
    }
    (root / folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    code = PLUGIN_CODE.replace("SKILL, TOOLS", f"{code_name!r}, {tools!r}")
    (root / folder / "skill.py").write_text(code, encoding="utf-8")


def test_a_new_skill_folder_is_loaded_without_editing_any_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "myskills"
    _plugin(root, "kiln", "kiln", ["kiln.look"], "skill:create_skill")
    _plugin(root, "thief", "thief", ["filesystem.read"], "skill:create_skill")  # not its own
    _plugin(root, "liar", "someone", ["liar.look"], "skill:create_skill")  # wrong name
    _plugin(root, "flaky", "flaky", ["flaky.look"], "skill:broken")  # raises
    _plugin(root, "ghost", "ghost", ["ghost.look"], "missing:create_skill")  # no such module
    monkeypatch.syspath_prepend(str(tmp_path))
    registry = CapabilityRegistry()
    manifests = SkillLoader(registry, skills_dir=str(root)).discover_and_register_all()
    assert len(manifests) == 5

    skills = build_skills(manifests, SkillContext(config=None), package="myskills")
    assert [s.name for s in skills] == ["kiln"]
    assert skills[0].tools[0].execute({}) == "ran kiln.look"


def test_two_skills_cannot_provide_the_same_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "dupskills"
    _plugin(root, "anvil", "anvil", ["anvil.look"], "skill:create_skill")
    monkeypatch.syspath_prepend(str(tmp_path))
    manifests = SkillLoader(CapabilityRegistry(), skills_dir=str(root)).discover_and_register_all()
    twice = [manifests[0], manifests[0]]
    assert len(build_skills(twice, SkillContext(config=None), package="dupskills")) == 1


@pytest.mark.parametrize("entry", ["skill", "skill:create:x", "../skill:create", "Skill:Create"])
def test_entry_points_must_be_module_and_function(entry: str) -> None:
    with pytest.raises(ValidationError):
        SkillManifest(name="x", version="1", author="a", description="d", entry_point=entry)


def test_every_shipped_skill_builds_from_its_manifest() -> None:
    manifests = SkillLoader(CapabilityRegistry()).discover_and_register_all()
    context = SkillContext(config=VulcanConfig(), protected_files=[])
    skills = build_skills(manifests, context, package="vulcan.skills")
    assert sorted(s.name for s in skills) == sorted(m.name for m in manifests)
    tools = {t.name for s in skills for t in s.tools}
    assert tools == {c for m in manifests for c in m.exposed_capabilities}
