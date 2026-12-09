"""Phase 7: "develop: <goal>", the developer skill's sandbox, and the self-repair loop."""

import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.test_workflows import ScriptedBus
from vulcan.cognition.workflows import WorkflowCoordinator, develop_plan
from vulcan.memory.workflow_store import WorkflowStore
from vulcan.skills.developer import skill as dev
from vulcan.skills.developer.skill import (
    GUIDE,
    CheckTool,
    CommitTool,
    PullRequestTool,
    SandboxTool,
    WriteTool,
    parse_files,
)

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git isn't installed")


def test_files_are_read_from_headers_and_fences_dropped() -> None:
    text = "=== a/b.py ===\n```python\nx = 1\n```\n=== tests/test_b.py ===\ny = 2\n"
    assert parse_files(text) == {"a/b.py": "x = 1\n", "tests/test_b.py": "y = 2\n"}
    assert parse_files("no headers here") == {}
    # Seen from qwen3 4B: a stray "===" line after an empty file.
    text = "=== a/__init__.py ===\n===\n=== a/b.py ===\nx = 1\n"
    assert parse_files(text) == {"a/__init__.py": "", "a/b.py": "x = 1\n"}


# --- the self-repair loop ---


def _wait(coord: WorkflowCoordinator, wf_id: str, status: str) -> Any:
    deadline = time.time() + 5
    while time.time() < deadline:
        wf = coord.get(wf_id)
        if wf is not None and wf.status == status:
            return wf
        time.sleep(0.01)
    raise AssertionError(coord.get(wf_id))


@pytest.fixture
def coord(tmp_path: Path) -> Iterator[tuple[WorkflowCoordinator, ScriptedBus, list[str]]]:
    bus, tasks = ScriptedBus(), []

    def ask(agent: str, task: str) -> str:
        tasks.append(task)
        return f"{agent} answer {len(tasks)}"

    c = WorkflowCoordinator(bus, WorkflowStore(str(tmp_path / "v.db")), ask=ask)  # type: ignore[arg-type]
    yield c, bus, tasks
    c.close()


def _approve_until(coord: WorkflowCoordinator, wf_id: str, step_id: str) -> Any:
    """Approves every review until the given step is the one waiting."""
    while True:
        wf = _wait(coord, wf_id, "review")
        waiting = next(s for s in wf.steps if s.status == "review")
        if waiting.step_id == step_id:
            return wf
        coord.control(wf_id, "approve", waiting.step_id)


def test_failed_checks_go_back_to_the_coder_with_the_errors(
    coord: tuple[WorkflowCoordinator, ScriptedBus, list[str]],
) -> None:
    c, bus, tasks = coord
    bus.results["dev.check"] = [
        {"status": "ok", "output": "exit code 1\n## ruff: FAILED\nE501 line too long"},
        {"status": "ok", "output": "exit code 0\nall passed"},
    ]
    wf = c.start("a calculator skill", develop_plan("a calculator skill"))
    _wait(c, wf.id, "review")
    c.control(wf.id, "approve", "s2")  # the first attempt
    # The check failed, so s2 ran again with the errors and waits for review again.
    wf = _approve_until(c, wf.id, "s5")
    assert len(tasks) == 3  # coder, coder again, tester
    assert "Goal: a calculator skill" in tasks[0] and "E501" not in tasks[0]
    assert "failed these checks" in tasks[1] and "E501 line too long" in tasks[1]
    assert wf.step("s4").repairs_left == 1 and wf.step("s4").output.endswith("all passed")
    assert any("sending the errors back to step s2" in e["message"] for e in wf.log)
    c.control(wf.id, "approve", "s5")
    # Even when the checks pass, Claude inspects it before the commit: the step's output is the
    # prompt to paste into Claude, and the user's paste of Claude's answer replaces it.
    wf = _approve_until(c, wf.id, "s6")
    prompt = wf.step("s6").output
    assert "Goal: a calculator skill" in prompt and "coder answer 2" in prompt
    assert "all passed" in prompt and "tester answer 3" in prompt and "LGTM" in prompt
    assert not [call for call in bus.calls if call["capability"] == "dev.commit"]
    c.control(wf.id, "approve", "s6", "LGTM")
    _approve_until(c, wf.id, "s10")
    c.control(wf.id, "approve", "s10")
    wf = _wait(c, wf.id, "done")
    assert wf.step("s6").output == "LGTM" and len(tasks) == 4  # no model call for Claude
    calls = [call["capability"] for call in bus.calls]
    assert calls.count("dev.check") == 3 and calls.index("dev.commit") > calls.index("dev.write")
    assert [c["files"] for c in bus.calls if c["capability"] == "dev.write"][-1] == "LGTM"


def test_the_workflow_stops_when_no_repairs_are_left(
    coord: tuple[WorkflowCoordinator, ScriptedBus, list[str]],
) -> None:
    c, bus, tasks = coord
    bus.results["dev.check"] = [{"status": "ok", "output": "exit code 1\nbroken"}] * 3
    wf = c.start("x", develop_plan("x"))
    for _ in range(3):
        _wait(c, wf.id, "review")
        c.control(wf.id, "approve", "s2")
    wf = _wait(c, wf.id, "failed")
    assert len(tasks) == 3 and wf.step("s4").status == "failed"
    assert "Ask Claude" in wf.step("s4").hint

    # "Ask Claude": the review is skipped and the hand-off prompt carries the failure.
    c.control(wf.id, "claude", "s4")
    wf = _wait(c, wf.id, "review")
    assert [wf.step(s).status for s in ("s4", "s5", "s6")] == ["skipped", "skipped", "review"]
    assert "couldn't get it to pass" in wf.step("s6").output and "broken" in wf.step("s6").output

    # Claude's fix fails the checks too: asking Claude again goes back to the hand-off.
    bus.results["dev.check"] = [{"status": "ok", "output": "exit code 1\nstill broken"}]
    c.control(wf.id, "approve", "s6", "=== tests/test_x.py ===\nx = 1\n")
    wf = _wait(c, wf.id, "failed")
    assert wf.step("s8").status == "failed"
    c.control(wf.id, "claude", "s8")
    wf = _wait(c, wf.id, "review")
    assert wf.step("s6").status == "review" and "still broken" in wf.step("s6").output
    assert len(tasks) == 3  # Claude is never called by Vulcan


def test_repair_state_survives_a_restart(tmp_path: Path) -> None:
    store = WorkflowStore(str(tmp_path / "v.db"))
    steps = develop_plan("x")
    steps[1].feedback = "ruff failed"
    c = WorkflowCoordinator(ScriptedBus(), store)  # type: ignore[arg-type]
    wf = c.start("x", steps)
    c.close()
    loaded = WorkflowStore(str(tmp_path / "v.db")).load_recent()[0]
    s2, s4 = loaded["steps"][1], loaded["steps"][3]
    assert (s2["feedback"], s4["repair_to"], s4["repairs_left"]) == ("ruff failed", "s2", 2)
    assert loaded["id"] == wf.id


# --- the developer skill on a real git repository ---


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "source"
    (repo / "vulcan" / "skills" / "old").mkdir(parents=True)
    (repo / "vulcan" / "skills" / "old" / "skill.py").write_text("x = 1\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    monkeypatch.setattr(dev, "SOURCE_REPO", repo)
    return repo


@needs_git
def test_sandbox_write_commit_and_pr(source: Path, tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    where = {"path": "agents/abc123"}
    out = SandboxTool(str(workspace)).execute(where)
    clone = workspace / "agents" / "abc123" / "repo"
    assert out.startswith(f"Sandbox: {clone} on branch vulcan/dev-abc123") and GUIDE in out

    write = WriteTool(str(workspace))
    refused = write.execute(
        where | {"files": "=== vulcan/skills/old/skill.py ===\ny\n=== setup.py ===\nz\n"}
    )
    assert refused.startswith("exit code 1") and "already exists" in refused
    assert "setup.py: only" in refused
    assert (clone / "vulcan/skills/old/skill.py").read_text() == "x = 1\n"
    # Windows ignores case, and a new file in an existing skill would change that skill.
    for sneaky in ("vulcan/skills/old/Skill.py", "vulcan/skills/old/extra.py"):
        assert write.execute(where | {"files": f"=== {sneaky} ===\ny\n"}).startswith("exit code 1")
    assert not (clone / "vulcan/skills/old/extra.py").exists()
    files = "=== vulcan/skills/calc/skill.py ===\nx = 2\n=== tests/test_calc.py ===\nt = 1\n"
    assert write.execute(where | {"files": files}).startswith("Wrote 2 files")
    # A new attempt replaces the last one.
    write.execute(where | {"files": "=== tests/test_calc.py ===\nt = 2\n"})
    assert not (clone / "vulcan/skills/calc/skill.py").exists()

    # Only new, allowed files are committed: a changed Vulcan file stops the commit.
    (clone / "vulcan/skills/old/skill.py").write_text("x = 666\n")
    refused = CommitTool(str(workspace)).execute(where | {"message": "Add calc"})
    assert refused.startswith("Refused") and "vulcan/skills/old/skill.py" in refused
    _git(clone, "checkout", "--", "vulcan/skills/old/skill.py")
    assert "test_calc.py" in CommitTool(str(workspace)).execute(where | {"message": "Add calc"})
    pr = PullRequestTool(str(workspace)).execute(where | {"text": "# Add calc"})
    assert f'git fetch "{clone}" vulcan/dev-abc123:vulcan/dev-abc123' in pr
    assert (workspace / "agents" / "abc123" / "PULL_REQUEST.md").read_text().startswith("# Add")
    # The source repository was never written.
    branches = subprocess.run(
        ["git", "-C", str(source), "branch"], capture_output=True, text=True, check=True
    ).stdout
    assert branches.split() == ["*", "main"]


@pytest.mark.parametrize("path", ["", "agents", "agents/a/b", "../x", "\\\\host\\share", "x/y"])
def test_only_a_workflow_sandbox_is_accepted(tmp_path: Path, path: str) -> None:
    assert SandboxTool(str(tmp_path)).execute({"path": path}).startswith("Refused")


@needs_git
@pytest.mark.skipif(not (dev.SOURCE_REPO / ".git").exists(), reason="not a git checkout")
def test_the_guides_example_skill_passes_every_check(tmp_path: Path) -> None:
    """The example the Coder is shown is itself a skill that passes all the checks, in a real
    copy of this repository."""
    workspace, where = tmp_path / "ws", {"path": "agents/guide1"}
    SandboxTool(str(workspace)).execute(where)
    example = GUIDE.split("\n\nRules:")[0].split("\n", 2)[2]
    assert WriteTool(str(workspace)).execute(where | {"files": example}).startswith("Wrote 4")
    report = CheckTool(str(workspace)).execute(where)
    assert report.startswith("exit code 0"), report
    assert "echo: loads" in report and "Discovered skill pack" not in report
    WriteTool(str(workspace)).execute(
        where | {"files": example.replace('"echo.say"', '"echo.shout"', 1)}
    )
    report = CheckTool(str(workspace)).execute(where)
    assert report.startswith("exit code 1") and "Vulcan couldn't load this skill" in report
