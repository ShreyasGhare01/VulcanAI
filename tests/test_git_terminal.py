"""Tests for the git (read-only) and terminal (approval each time) skills."""

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tests.fakes import EmptyChroma, FakeInference
from vulcan.app import build_core
from vulcan.cognition.models import DecisionType
from vulcan.cognition.planner import Planner
from vulcan.skills.git.skill import GitTool, parse_repos
from vulcan.skills.terminal.skill import RunCommandTool

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git isn't installed")
PY = f'"{sys.executable}"'


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "forge"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("a", encoding="utf-8")
    _git(path, "add", "a.txt")
    _git(path, "commit", "-q", "-m", "First commit")
    (path / "b.txt").write_text("b", encoding="utf-8")  # untracked
    return path


# --- git ---


def test_repos_come_from_the_setting(tmp_path: Path) -> None:
    setting = os.pathsep.join([str(tmp_path / "One"), " ", str(tmp_path / "two")])
    assert parse_repos(setting) == {
        "one": (tmp_path / "One").resolve(),
        "two": (tmp_path / "two").resolve(),
    }
    assert parse_repos("") == {}


@needs_git
def test_git_status_log_and_branches(repo: Path) -> None:
    repos = parse_repos(str(repo))
    status = GitTool("git.status", repos).execute({})
    assert status.startswith("forge:") and "## main" in status and "?? b.txt" in status
    assert "First commit" in GitTool("git.log", repos).execute({"repo": "Forge"})
    assert "main" in GitTool("git.branches", repos).execute({})


def test_git_without_repos_says_how_to_add_them() -> None:
    assert "VULCAN_GIT_REPOS" in GitTool("git.status", {}).execute({})


def test_git_needs_a_name_when_several_repos_are_listed(tmp_path: Path) -> None:
    repos = parse_repos(os.pathsep.join([str(tmp_path / "a"), str(tmp_path / "b")]))
    assert "Which repository?" in GitTool("git.status", repos).execute({})
    assert "isn't a listed repository" in GitTool("git.status", repos).execute({"repo": "c"})


@pytest.mark.parametrize(
    ("text", "capability", "repo"),
    [
        ("git status", "git.status", ""),
        ("git log VulcanAI", "git.log", "VulcanAI"),
        ("Git branches", "git.branches", ""),
    ],
)
def test_planner_maps_git_phrases(text: str, capability: str, repo: str) -> None:
    decision = Planner(FakeInference()).make_decision(text)
    assert decision.decision_type == DecisionType.EXECUTE_CAPABILITY
    assert decision.arguments == {"capability": capability, "repo": repo}


def test_other_git_talk_goes_to_the_model() -> None:
    decision = Planner(FakeInference()).make_decision("git statuses are confusing")
    assert decision.decision_type == DecisionType.DIRECT_RESPONSE


# --- terminal ---


def test_runs_a_command_in_the_workspace(tmp_path: Path) -> None:
    result = RunCommandTool(str(tmp_path)).execute(
        {"command": f'{PY} -c "import os; print(os.getcwd())"'}
    )
    assert result.startswith("exit code 0\n")
    assert Path(result.splitlines()[1]).resolve() == tmp_path.resolve()


def test_reports_a_failing_exit_code(tmp_path: Path) -> None:
    result = RunCommandTool(str(tmp_path)).execute(
        {"command": f'{PY} -c "import sys; sys.exit(3)"'}
    )
    assert result.startswith("exit code 3")


def test_a_command_that_runs_too_long_is_stopped(tmp_path: Path) -> None:
    started = time.monotonic()
    result = RunCommandTool(str(tmp_path), timeout_seconds=1).execute(
        {"command": f'{PY} -c "import time; time.sleep(30)"'}
    )
    assert time.monotonic() - started < 15
    assert "[stopped after 1 s]" in result


@pytest.mark.parametrize(("command", "expected"), [("", "no command"), ("x" * 3000, "longer than")])
def test_refuses_bad_commands(tmp_path: Path, command: str, expected: str) -> None:
    assert expected in RunCommandTool(str(tmp_path)).execute({"command": command})


def test_planner_maps_run_command() -> None:
    planner = Planner(FakeInference())
    decision = planner.make_decision("run command: dir /b")
    assert decision.arguments == {"capability": "shell.run", "command": "dir /b"}
    assert planner.make_decision("run command:").decision_type == DecisionType.REJECT_REQUEST
    assert (
        planner.make_decision("run the numbers for me").decision_type
        == DecisionType.DIRECT_RESPONSE
    )


# --- the whole core ---


@pytest.fixture
def core_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repo: Path) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    monkeypatch.setenv("VULCAN_GIT_REPOS", str(repo))
    return tmp_path / "workspace"


@needs_git
def test_core_runs_git_without_asking_and_commands_only_when_approved(core_env: Path) -> None:
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    answers: list[bool] = []
    shown: list[dict[str, Any]] = []

    def hud(message: dict[str, Any]) -> bool:
        if message["type"] == "approval_request":
            shown.append(message["arguments"])
            threading.Thread(
                target=core.approvals.resolve, args=(message["request_id"], answers.pop(0))
            ).start()
        return True

    core.approvals.set_listener(hud)
    marker = core_env / "ran.txt"
    command = f"{PY} -c \"open('ran.txt', 'w').write('x')\""
    try:
        assert "disabled" in core.router.process_input("git status")
        core.permissions.set_enabled("git", True)
        assert "## main" in core.router.process_input("git status")
        assert shown == []  # read-only: no approval asked

        core.permissions.set_enabled("terminal", True)
        answers.append(False)
        assert "You denied it" in core.router.process_input(f"run command: {command}")
        assert not marker.exists()

        answers.append(True)
        assert core.router.process_input(f"run command: {command}").startswith("exit code 0")
        assert marker.exists()
        assert shown == [{"command": command}] * 2  # the card shows the exact command
    finally:
        core.shutdown()
