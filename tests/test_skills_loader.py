import json
from typing import Any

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
