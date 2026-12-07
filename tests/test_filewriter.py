"""Tests for the file writer skill: the tool, the planner rules and the whole core with approval."""

import os
import threading
from pathlib import Path
from typing import Any

import pytest

from tests.fakes import EmptyChroma, FakeInference
from vulcan.app import build_core
from vulcan.cognition.models import DecisionType
from vulcan.cognition.planner import Planner
from vulcan.skills.filewriter.skill import MAX_WRITE_CHARS, WriteFileTool


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "toolbox.json").write_text("{}", encoding="utf-8")
    (root / "chroma").mkdir()
    return root


def _tool(workspace: Path) -> WriteFileTool:
    return WriteFileTool(
        str(workspace), protected=[str(workspace / "toolbox.json"), str(workspace / "chroma")]
    )


def test_creates_a_new_file_and_its_folders(workspace: Path) -> None:
    result = _tool(workspace).execute({"path": "notes/todo.md", "text": "buy milk"})
    assert result.startswith("Created notes/todo.md")
    assert (workspace / "notes" / "todo.md").read_text(encoding="utf-8") == "buy milk\n"


def test_create_never_overwrites(workspace: Path) -> None:
    tool = _tool(workspace)
    tool.execute({"path": "a.md", "text": "first"})
    assert "already exists" in tool.execute({"path": "a.md", "text": "second"})
    assert (workspace / "a.md").read_text(encoding="utf-8") == "first\n"


def test_append_adds_to_the_end(workspace: Path) -> None:
    tool = _tool(workspace)
    tool.execute({"path": "a.md", "text": "one"})
    assert tool.execute({"path": "a.md", "text": "two", "mode": "append"}).startswith("Appended")
    assert (workspace / "a.md").read_text(encoding="utf-8") == "one\ntwo\n"


@pytest.mark.parametrize("path", ["../escape.md", "sub/../../escape.md", "ABSOLUTE"])
def test_refuses_paths_outside_the_workspace(workspace: Path, path: str) -> None:
    if path == "ABSOLUTE":
        path = str(workspace.parent / "escape.md")
    assert _tool(workspace).execute({"path": path, "text": "x"}).startswith("Refused:")
    assert not (workspace.parent / "escape.md").exists()


def test_refuses_a_symlink_that_leads_outside(workspace: Path) -> None:
    outside = workspace.parent / "outside"
    outside.mkdir()
    try:
        os.symlink(outside, workspace / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Creating symlinks isn't allowed here.")
    result = _tool(workspace).execute({"path": "link/x.md", "text": "x"})
    assert result.startswith("Refused:")
    assert not (outside / "x.md").exists()


@pytest.mark.parametrize("path", ["toolbox.json", "chroma/evil.bin"])
def test_refuses_vulcans_own_files(workspace: Path, path: str) -> None:
    result = _tool(workspace).execute({"path": path, "text": "x", "mode": "append"})
    assert result.startswith("Refused:") and "Vulcan's own" in result
    assert (workspace / "toolbox.json").read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        ({"path": "", "text": "x"}, "no file path"),
        ({"path": "a.md", "text": "  "}, "nothing to write"),
        ({"path": "a.md", "text": "x", "mode": "overwrite"}, "unknown write mode"),
        ({"path": "a.md", "text": "x" * (MAX_WRITE_CHARS + 1)}, "the limit is"),
        ({"path": ".", "text": "x"}, "Refused"),
        ({"path": "chroma", "text": "x"}, "Refused"),
    ],
)
def test_refuses_bad_requests(workspace: Path, arguments: dict[str, Any], expected: str) -> None:
    assert expected in _tool(workspace).execute(arguments)


# --- the planner ---


@pytest.mark.parametrize(
    ("text", "path", "body", "mode"),
    [
        ("write file notes/todo.md: buy milk", "notes/todo.md", "buy milk", "create"),
        ("Append to file log.md: line: with colon", "log.md", "line: with colon", "append"),
        ("write file a.md\nfirst line\nsecond", "a.md", "first line\nsecond", "create"),
    ],
)
def test_planner_maps_write_commands(text: str, path: str, body: str, mode: str) -> None:
    decision = Planner(FakeInference()).make_decision(text)
    assert decision.decision_type == DecisionType.EXECUTE_CAPABILITY
    assert decision.arguments == {
        "capability": "filesystem.write",
        "path": path,
        "text": body,
        "mode": mode,
    }


def test_planner_explains_a_write_command_without_text() -> None:
    decision = Planner(FakeInference()).make_decision("write file todo.md")
    assert decision.decision_type == DecisionType.REJECT_REQUEST
    assert "write file <path>: <text>" in decision.reasoning


# --- the whole core ---


@pytest.fixture
def core_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "workspace" / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "workspace" / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    return tmp_path / "workspace"


def test_core_writes_only_when_enabled_and_approved(core_env: Path) -> None:
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    answers: list[bool] = []
    shown: list[dict[str, Any]] = []

    def hud(message: dict[str, Any]) -> bool:
        if message["type"] == "approval_request":
            shown.append(message["arguments"])
            approved = answers.pop(0)
            threading.Thread(
                target=core.approvals.resolve, args=(message["request_id"], approved)
            ).start()
        return True

    core.approvals.set_listener(hud)
    try:
        reply = core.router.process_input("write file todo.md: buy milk")
        assert reply.startswith("Not allowed:") and "disabled" in reply

        core.permissions.set_enabled("filewriter", True)
        answers.append(False)
        assert "You denied it" in core.router.process_input("write file todo.md: buy milk")
        assert not (core_env / "todo.md").exists()

        answers.append(True)
        assert core.router.process_input("write file todo.md: buy milk").startswith("Created")
        assert (core_env / "todo.md").read_text(encoding="utf-8") == "buy milk\n"
        # The approval card shows exactly what will be written.
        assert shown[-1] == {"path": "todo.md", "text": "buy milk", "mode": "create"}

        # Vulcan's database lives in the workspace here, and stays out of reach.
        answers.append(True)
        reply = core.router.process_input("append to file vulcan.db: junk")
        assert "Vulcan's own" in reply
    finally:
        core.shutdown()
