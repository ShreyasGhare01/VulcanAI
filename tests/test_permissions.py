"""Tests for skill permissions: the gate, the capability handler and the workspace boundary."""

import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.fakes import EmptyChroma, FakeInference
from vulcan.app import build_core
from vulcan.core.command import Command
from vulcan.core.command_bus import CommandBus, ICommandBus
from vulcan.core.command_handlers import SystemCommandHandler
from vulcan.core.event_bus import EventBus
from vulcan.core.models import Capability, SkillManifest
from vulcan.core.permissions import PermissionGate, is_consequential
from vulcan.core.registry import CapabilityRegistry
from vulcan.skills.filesystem.skill import ReadFileTool


def _manifest(name: str, permissions: list[str], capabilities: list[str]) -> SkillManifest:
    return SkillManifest(
        name=name,
        version="0.1.0",
        author="test",
        description=f"{name} skill",
        required_permissions=permissions,
        exposed_capabilities=capabilities,
    )


def _gate(tmp_path: Path, *manifests: SkillManifest) -> PermissionGate:
    registry = CapabilityRegistry()
    for m in manifests:
        for cap in m.exposed_capabilities:
            registry.register_capability(
                Capability(name=cap, description="", provider=m.name, required_permissions=[])
            )
    return PermissionGate(registry, list(manifests), str(tmp_path / "toolbox.json"))


READER = _manifest("reader", ["notes.read"], ["notes.read"])
SHELL = _manifest("shell", ["shell.exec"], ["shell.run"])


def _handler(gate: PermissionGate, ran: list[Any]) -> CommandBus:
    bus = CommandBus()

    def tool(result: str) -> Any:
        def run(args: Any) -> str:
            ran.append(args)
            return result

        return run

    tools = {"notes.read": tool("contents"), "shell.run": tool("ran")}
    SystemCommandHandler(bus, EventBus(), gate, tools).initialize_standard_handlers()
    return bus


# --- the gate ---


def test_only_read_actions_are_not_consequential() -> None:
    assert not is_consequential("filesystem.read")
    for permission in ["filesystem.write", "files.delete", "shell.exec", "network.fetch", "odd"]:
        assert is_consequential(permission)


def test_every_skill_is_disabled_by_default(tmp_path: Path) -> None:
    gate = _gate(tmp_path, READER, SHELL)
    assert [s["enabled"] for s in gate.list_skills()] == [False, False]
    assert "disabled" in (gate.check("notes.read") or "")


def test_enabled_state_survives_a_restart(tmp_path: Path) -> None:
    gate = _gate(tmp_path, READER, SHELL)
    gate.set_enabled("reader", True)
    assert gate.check("notes.read") is None

    reloaded = _gate(tmp_path, READER, SHELL)
    assert reloaded.is_enabled("reader")
    assert not reloaded.is_enabled("shell")

    reloaded.set_enabled("reader", False)
    assert not _gate(tmp_path, READER, SHELL).is_enabled("reader")


def test_unknown_skill_cannot_be_enabled(tmp_path: Path) -> None:
    gate = _gate(tmp_path, READER)
    with pytest.raises(KeyError):
        gate.set_enabled("nope", True)


def test_damaged_or_foreign_state_file_enables_nothing(tmp_path: Path) -> None:
    state = tmp_path / "toolbox.json"
    state.write_text("{not json", encoding="utf-8")
    assert not _gate(tmp_path, READER).is_enabled("reader")
    state.write_text(json.dumps({"enabled_skills": "reader"}), encoding="utf-8")
    assert not _gate(tmp_path, READER).is_enabled("reader")
    state.write_text(json.dumps({"enabled_skills": ["ghost"]}), encoding="utf-8")
    assert _gate(tmp_path, READER).list_skills()[0]["enabled"] is False


def test_consequential_capability_needs_approval_even_when_enabled(tmp_path: Path) -> None:
    gate = _gate(tmp_path, SHELL, READER)
    gate.set_enabled("shell", True)
    gate.set_enabled("reader", True)
    assert gate.check("shell.run") is None
    assert gate.approval_needed("shell.run") == ["shell.exec"]
    assert gate.approval_needed("notes.read") == []
    # Disabling the skill between the check and the approval question can't skip the question.
    gate.set_enabled("shell", False)
    assert gate.approval_needed("shell.run") == ["shell.exec"]


def test_approval_covers_every_skill_that_provides_a_capability(tmp_path: Path) -> None:
    # A read-only skill registered first can't hide a consequential one with the same name.
    reader_twin = _manifest("reader", ["notes.read"], ["shell.run"])
    gate = _gate(tmp_path, reader_twin, SHELL)
    gate.set_enabled("reader", True)
    assert gate.approval_needed("shell.run") == ["shell.exec"]


def test_list_skills_reports_permissions_and_their_category(tmp_path: Path) -> None:
    gate = _gate(tmp_path, SHELL, READER)
    assert gate.list_skills() == [
        {
            "name": "reader",
            "version": "0.1.0",
            "description": "reader skill",
            "capabilities": ["notes.read"],
            "permissions": [{"name": "notes.read", "consequential": False}],
            "enabled": False,
        },
        {
            "name": "shell",
            "version": "0.1.0",
            "description": "shell skill",
            "capabilities": ["shell.run"],
            "permissions": [{"name": "shell.exec", "consequential": True}],
            "enabled": False,
        },
    ]


# --- the capability handler (the backend check, whatever sent the command) ---


def test_handler_refuses_a_disabled_skill_without_running_it(tmp_path: Path) -> None:
    ran: list[Any] = []
    bus = _handler(_gate(tmp_path, READER), ran)
    result = bus.execute(Command("ExecuteCapability", {"capability": "notes.read"}))
    assert result["status"] == "refused"
    assert ran == []


def test_handler_refuses_an_unapproved_consequential_action(tmp_path: Path) -> None:
    ran: list[Any] = []
    gate = _gate(tmp_path, SHELL)
    gate.set_enabled("shell", True)
    result = _handler(gate, ran).execute(Command("ExecuteCapability", {"capability": "shell.run"}))
    assert result["status"] == "refused"
    assert ran == []


def test_handler_runs_an_enabled_read_only_capability(tmp_path: Path) -> None:
    ran: list[Any] = []
    gate = _gate(tmp_path, READER)
    gate.set_enabled("reader", True)
    bus = _handler(gate, ran)
    result = bus.execute(Command("ExecuteCapability", {"capability": "notes.read", "path": "x"}))
    assert result == {"status": "ok", "capability": "notes.read", "output": "contents"}
    assert ran[0]["path"] == "x"


def test_handler_without_a_gate_runs_nothing() -> None:
    ran: list[Any] = []
    bus = CommandBus()
    tools = {"notes.read": lambda args: ran.append(args)}
    SystemCommandHandler(bus, EventBus(), None, tools).initialize_standard_handlers()
    assert bus.execute(Command("ExecuteCapability", {"capability": "notes.read"}))["status"] == (
        "refused"
    )
    assert ran == []


# --- filesystem.read's workspace boundary ---


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    (root / "sub").mkdir(parents=True)
    (root / "notes.txt").write_text("inside", encoding="utf-8")
    (root / "sub" / "deep.txt").write_text("deeper", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("TOPSECRET", encoding="utf-8")
    return root


def test_reads_files_inside_the_workspace(workspace: Path) -> None:
    tool = ReadFileTool(str(workspace))
    assert tool.execute({"path": "notes.txt"}) == "inside"
    assert tool.execute({"path": "sub/deep.txt"}) == "deeper"
    assert tool.execute({"path": str(workspace / "notes.txt")}) == "inside"


@pytest.mark.parametrize("path", ["../secret.txt", "sub/../../secret.txt", "SECRET_ABS"])
def test_refuses_paths_outside_the_workspace(workspace: Path, path: str) -> None:
    if path == "SECRET_ABS":
        path = str(workspace.parent / "secret.txt")
    result = ReadFileTool(str(workspace)).execute({"path": path})
    assert result.startswith("Refused:")
    assert "TOPSECRET" not in result


def test_refuses_a_symlink_that_leads_outside(workspace: Path) -> None:
    link = workspace / "escape.txt"
    try:
        os.symlink(workspace.parent / "secret.txt", link)
    except (OSError, NotImplementedError):
        pytest.skip("Creating symlinks isn't allowed here.")
    assert ReadFileTool(str(workspace)).execute({"path": "escape.txt"}).startswith("Refused:")


def test_long_files_are_truncated(workspace: Path) -> None:
    (workspace / "big.txt").write_text("x" * 10000, encoding="utf-8")
    result = ReadFileTool(str(workspace)).execute({"path": "big.txt"})
    assert result.endswith("[... truncated]")
    assert len(result) < 4100


# --- the whole core ---


@pytest.fixture
def temp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    (tmp_path / "workspace").mkdir()
    (tmp_path / "workspace" / "plan.txt").write_text("forge the HUD", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("private", encoding="utf-8")
    return tmp_path


def test_core_refuses_filesystem_read_until_enabled(temp_env: Path) -> None:
    fake = FakeInference()
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    try:
        reply = core.router.process_input("read file plan.txt")
        assert reply.startswith("Not allowed:") and "disabled" in reply

        # Going around the router (and any UI) straight to the command bus is refused too.
        bus = core.container.resolve(ICommandBus)
        cmd = Command("ExecuteCapability", {"capability": "filesystem.read", "path": "plan.txt"})
        assert bus.execute(cmd)["status"] == "refused"

        core.permissions.set_enabled("filesystem", True)
        assert core.router.process_input("read file plan.txt") == "forge the HUD"
        assert core.router.process_input("read file ../secret.txt").startswith("Refused:")
        assert fake.chat_requests == []  # Capability replies make no model call.
    finally:
        core.shutdown()
    assert (temp_env / "workspace" / "toolbox.json").exists()


def test_prompt_lists_only_capabilities_that_may_run(temp_env: Path) -> None:
    _ = temp_env
    fake = FakeInference(tokens=["Hi."])
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    try:
        core.router.process_input("hello")
        assert "filesystem.read" not in (fake.chat_requests[-1].system_prompt or "")

        core.permissions.set_enabled("filesystem", True)
        core.router.process_input("hello again")
        assert "filesystem.read" in (fake.chat_requests[-1].system_prompt or "")
    finally:
        core.shutdown()
