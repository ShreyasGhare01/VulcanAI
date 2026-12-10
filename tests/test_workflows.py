"""Workflows (ROADMAP Phase 5): planning in one model call, the new read-only filesystem tools,
the coordinator (order, variables, retries, pause/resume/abort, retry/skip, restarts), and the
bridge's workflow messages."""

import json
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.fakes import TEST_TOKEN, EmptyChroma, FakeInference, signed_in_client
from vulcan.agents.framework import ITool
from vulcan.app import Core, build_core
from vulcan.bridge.server import create_app
from vulcan.cognition.models import DecisionType
from vulcan.cognition.planner import Planner
from vulcan.cognition.workflows import (
    AUTO_RETRIES,
    PlanError,
    Step,
    WorkflowCoordinator,
    build_plan_request,
    parse_plan,
)
from vulcan.config import ModelConfig
from vulcan.core.command import Command
from vulcan.memory.workflow_store import WorkflowStore
from vulcan.services.inference import InferenceRequest, OllamaProvider
from vulcan.skills.filesystem.skill import FindFilesTool, HeadingsTool

# --- the new filesystem tools ---


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "sub").mkdir(parents=True)
    (root / "a.md").write_text("# Alpha\nText\n## Part one\n```\n# not a heading\n```\n")
    (root / "sub" / "b.md").write_text("plain text only\n")
    (root / "c.txt").write_text("# not markdown\n")
    (tmp_path / "outside.md").write_text("# Secret\n")
    return root


def test_find_lists_matching_files_at_any_depth(notes: Path) -> None:
    tool = FindFilesTool(str(notes))
    assert tool.execute({"pattern": "*.md"}) == "a.md\nsub/b.md"
    assert tool.execute({"pattern": "sub/*.md"}) == "sub/b.md"
    assert tool.execute({"pattern": "*.pdf"}) == "No files match '*.pdf'."


@pytest.mark.parametrize("pattern", ["../*.md", "/etc/*", ""])
def test_find_never_looks_outside_the_workspace(notes: Path, pattern: str) -> None:
    out = FindFilesTool(str(notes)).execute({"pattern": pattern})
    assert "outside" not in out and "Secret" not in out


def test_headings_reads_paths_or_patterns_and_skips_code(notes: Path) -> None:
    tool = HeadingsTool(str(notes))
    expected = "a.md:\n- Alpha\n  - Part one\nsub/b.md:\n  (no headings)"
    assert tool.execute({"paths": "a.md\nsub/b.md"}) == expected
    assert tool.execute({"paths": "*.md"}) == expected
    assert tool.execute({"paths": "../outside.md"}).startswith("Error")


# --- planning ---


class _Tool(ITool):
    def __init__(self, name: str, props: dict[str, Any], required: list[str]) -> None:
        self._name = name
        self._params = {"type": "object", "properties": props, "required": required}

    @property
    def name(self) -> str:
        return self._name

    @property
    def description(self) -> str:
        return f"Does {self._name}."

    @property
    def parameters(self) -> dict[str, Any] | None:
        return self._params

    def execute(self, arguments: dict[str, Any]) -> Any:
        return arguments


TOOLS: list[ITool] = [
    _Tool("filesystem.find", {"pattern": {"type": "string"}}, ["pattern"]),
    _Tool(
        "filesystem.write",
        {"path": {"type": "string"}, "text": {"type": "string"}, "mode": {"enum": ["create"]}},
        ["path", "text"],
    ),
]


def _plan(*steps: dict[str, Any]) -> str:
    return json.dumps({"steps": list(steps)})


def test_a_plan_is_parsed_with_variables_as_dependencies() -> None:
    steps = parse_plan(
        _plan(
            {
                "id": "s1",
                "title": "Find",
                "tool": "filesystem_find",
                "arguments": {"pattern": "*.md", "extra": "x"},
                "depends_on": [],
            },  # noqa: E501
            {
                "id": "s2",
                "title": "Save",
                "tool": "filesystem.write",
                "arguments": {"path": "r.md", "text": "{{ s1 }}"},
                "depends_on": [],
            },  # noqa: E501
        ),
        TOOLS,
    )
    assert [(s.step_id, s.capability, s.depends_on) for s in steps] == [
        ("s1", "filesystem.find", []),
        ("s2", "filesystem.write", ["s1"]),
    ]
    assert steps[0].arguments == {"pattern": "*.md"}  # undeclared arguments are dropped


def test_escaped_newlines_in_text_become_real_ones_but_not_in_paths() -> None:
    step = parse_plan(
        _plan(
            {
                "id": "s1",
                "tool": "filesystem.write",
                "arguments": {"path": "notes\\new.md", "text": "# Report\\n- one"},
            }
        ),
        TOOLS,
    )[0]
    assert step.arguments == {"path": "notes\\new.md", "text": "# Report\n- one"}


@pytest.mark.parametrize(
    ("plan", "why"),
    [
        ("not json", "valid JSON"),
        (_plan(), "no way"),
        (_plan(*[{"tool": "filesystem.find", "arguments": {"pattern": "*"}}] * 9), "limit is 8"),
        (_plan({"id": "s1", "tool": "shell.run", "arguments": {}}), "isn't enabled"),
        (_plan({"id": "s1", "tool": "filesystem.write", "arguments": {"path": "x"}}), "missing"),
        (
            _plan(
                {"id": "s1", "tool": "filesystem.find", "arguments": {"pattern": "{{s2}}"}},
                {"id": "s2", "tool": "filesystem.find", "arguments": {"pattern": "*"}},
            ),
            "not an earlier step",
        ),
        (
            _plan(
                {"id": "s1", "tool": "filesystem.find", "arguments": {"pattern": "*"}},
                {"id": "s1", "tool": "filesystem.find", "arguments": {"pattern": "*"}},
            ),
            "repeated",
        ),
    ],
)
def test_bad_plans_are_refused(plan: str, why: str) -> None:
    with pytest.raises(PlanError, match=why):
        parse_plan(plan, TOOLS)


def test_the_plan_request_lists_tools_and_asks_for_json() -> None:
    request = build_plan_request("tidy my notes", TOOLS, "m", think=False)
    assert "filesystem.find(pattern: string)" in (request.system_prompt or "")
    assert "mode: create, optional" in (request.system_prompt or "")
    assert request.messages == [{"role": "user", "content": "Goal: tidy my notes"}]
    assert request.format is not None and request.tools is None and request.think is False
    payload = OllamaProvider(ModelConfig())._build_ollama_payload(request)
    assert payload["format"] == request.format


def test_planner_rule() -> None:
    planner = Planner(FakeInference())
    decision = planner.make_decision("Plan: tidy my notes")
    assert decision.decision_type == DecisionType.SCHEDULE_TASK
    assert decision.arguments == {"goal": "tidy my notes", "agents": False, "develop": False}
    assert planner.make_decision("plan:").decision_type == DecisionType.REJECT_REQUEST
    offline = Planner(FakeInference(online=False)).make_decision("workflow: x")
    assert offline.decision_type == DecisionType.MODEL_UNAVAILABLE


# --- the coordinator, with a scripted command bus ---


class ScriptedBus:
    """Answers ExecuteCapability with queued results per capability (default: echo)."""

    def __init__(self) -> None:
        self.results: dict[str, list[Any]] = {}
        self.calls: list[dict[str, Any]] = []
        self.gate: threading.Event | None = None

    def execute(self, command: Command) -> Any:
        self.calls.append(dict(command.payload))
        if self.gate is not None:
            self.gate.wait(5)
        queued = self.results.get(command.payload["capability"])
        if queued:
            return queued.pop(0)
        return {"status": "ok", "output": f"out of {command.payload['capability']}"}


def _steps() -> list[Step]:
    return [
        Step("s1", "Find", "a.find", {"pattern": "*.md"}, []),
        Step("s2", "Save", "b.write", {"text": "found: {{s1}}"}, ["s1"]),
    ]


def _wait(coord: WorkflowCoordinator, wf_id: str, *statuses: str) -> dict[str, Any]:
    deadline = time.time() + 5
    while time.time() < deadline:
        wf = coord.get(wf_id)
        if wf is not None and wf.status in statuses:
            return wf.to_dict()
        time.sleep(0.01)
    raise AssertionError(f"workflow never reached {statuses}: {coord.get(wf_id)}")


def _wait_for_call(bus: ScriptedBus) -> None:
    deadline = time.time() + 5
    while not bus.calls and time.time() < deadline:
        time.sleep(0.01)
    assert bus.calls


@pytest.fixture
def store(tmp_path: Path) -> WorkflowStore:
    return WorkflowStore(str(tmp_path / "vulcan.db"))


@pytest.fixture
def bus() -> ScriptedBus:
    return ScriptedBus()


@pytest.fixture
def coord(bus: ScriptedBus, store: WorkflowStore) -> Iterator[WorkflowCoordinator]:
    c = WorkflowCoordinator(bus, store)  # type: ignore[arg-type]
    yield c
    if bus.gate is not None:
        bus.gate.set()
    c.close()


def test_steps_run_in_order_and_pass_outputs_on(
    coord: WorkflowCoordinator, bus: ScriptedBus, store: WorkflowStore
) -> None:
    seen: list[list[dict[str, Any]]] = []
    coord.set_listener(seen.append)
    wf = coord.start("save the list", _steps())
    done = _wait(coord, wf.id, "done")
    assert [c["capability"] for c in bus.calls] == ["a.find", "b.write"]
    assert bus.calls[1]["text"] == "found: out of a.find"
    assert all(c["chosen_by_model"] is True for c in bus.calls)  # planned by the model
    assert [s["status"] for s in done["steps"]] == ["done", "done"]
    assert seen and seen[-1][0]["status"] == "done"
    assert store.load_recent()[0]["steps"][1]["output"] == "out of b.write"


def test_a_temporary_failure_is_retried_once_then_waits_for_the_user(
    coord: WorkflowCoordinator, bus: ScriptedBus
) -> None:
    error = {"status": "error", "message": "disk busy"}
    bus.results["a.find"] = [error] * (AUTO_RETRIES + 1)
    wf = coord.start("x", _steps())
    failed = _wait(coord, wf.id, "failed")
    step = failed["steps"][0]
    assert step["status"] == "failed" and step["attempts"] == AUTO_RETRIES + 1
    assert "Retry" in step["hint"] and failed["steps"][1]["status"] == "pending"

    coord.control(wf.id, "retry", "s1")
    assert _wait(coord, wf.id, "done")["steps"][0]["output"] == "out of a.find"


def test_refusals_are_not_retried_and_suggest_a_fix(
    coord: WorkflowCoordinator, bus: ScriptedBus
) -> None:
    bus.results["a.find"] = [
        {
            "status": "refused",
            "message": "The 'files' skill is disabled. Enable it in the HUD toolbox to allow it.",
        }
    ]
    wf = coord.start("x", _steps())
    step = _wait(coord, wf.id, "failed")["steps"][0]
    assert step["attempts"] == 1
    assert step["hint"] == "Enable the 'files' skill in the HUD toolbox, then Retry."


def test_skipping_a_failed_step_gives_later_steps_an_empty_result(
    coord: WorkflowCoordinator, bus: ScriptedBus
) -> None:
    bus.results["a.find"] = [{"status": "ok", "output": "Refused: outside the workspace"}]
    wf = coord.start("x", _steps())
    _wait(coord, wf.id, "failed")
    coord.control(wf.id, "skip", "s1")
    done = _wait(coord, wf.id, "done")
    assert [s["status"] for s in done["steps"]] == ["skipped", "done"]
    assert bus.calls[-1]["text"] == "found: "


def test_pause_resume_and_abort_take_effect_between_steps(
    coord: WorkflowCoordinator, bus: ScriptedBus
) -> None:
    bus.gate = threading.Event()
    wf = coord.start("x", _steps())
    _wait_for_call(bus)
    coord.control(wf.id, "pause")
    bus.gate.set()
    paused = _wait(coord, wf.id, "paused")
    time.sleep(0.1)
    assert len(bus.calls) == 1  # the running step finished; the next one didn't start
    assert paused["steps"][1]["status"] == "pending"
    with pytest.raises(ValueError, match="Only a running"):
        coord.control(wf.id, "pause")
    coord.control(wf.id, "resume")
    _wait(coord, wf.id, "done")

    wf2 = coord.start("y", _steps())
    bus.gate.clear()
    coord.control(wf2.id, "abort")
    bus.gate.set()
    aborted = _wait(coord, wf2.id, "aborted")
    with pytest.raises(ValueError, match="already aborted"):
        coord.control(wf2.id, "resume")
    assert aborted["steps"][1]["status"] == "pending"


def test_after_a_restart_an_unfinished_workflow_comes_back_paused(
    bus: ScriptedBus, store: WorkflowStore
) -> None:
    first = WorkflowCoordinator(bus, store)  # type: ignore[arg-type]
    bus.gate = threading.Event()  # hold the first step
    wf = first.start("x", _steps())
    _wait_for_call(bus)
    saved = store.load_recent()[0]
    assert saved["status"] == "running" and saved["steps"][0]["status"] == "running"

    second = WorkflowCoordinator(ScriptedBus(), store)  # type: ignore[arg-type]
    try:
        again = second.get(wf.id)
        assert again is not None and again.status == "paused"
        assert again.steps[0].status == "pending"
        assert "restarted" in again.log[-1]["message"]
    finally:
        second.close()
        bus.gate.set()
        first.close()


# --- the whole core: "plan: <goal>" ---


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    workspace = tmp_path / "workspace"
    (workspace / "notes").mkdir(parents=True)
    (workspace / "notes" / "forge.md").write_text("# Forge\n## Steel\n", encoding="utf-8")
    (workspace / "notes" / "voice.md").write_text("# Voice\n", encoding="utf-8")
    return workspace


ROADMAP_PLAN = _plan(
    {
        "id": "s1",
        "title": "Find the Markdown files",
        "tool": "filesystem.find",
        "arguments": {"pattern": "*.md"},
        "depends_on": [],
    },  # noqa: E501
    {
        "id": "s2",
        "title": "Extract their headings",
        "tool": "filesystem.headings",
        "arguments": {"paths": "{{s1}}"},
        "depends_on": ["s1"],
    },  # noqa: E501
    {
        "id": "s3",
        "title": "Write the report",
        "tool": "filesystem.write",
        "arguments": {"path": "report.md", "text": "# Headings\n{{s2}}", "mode": "create"},
        "depends_on": ["s2"],
    },  # noqa: E501
)


def _approve_all(core: Core, shown: list[dict[str, Any]]) -> None:
    def hud(message: dict[str, Any]) -> bool:
        if message["type"] == "approval_request":
            shown.append(message)
            threading.Thread(
                target=core.approvals.resolve, args=(message["request_id"], True)
            ).start()
        return True

    core.approvals.set_listener(hud)


def test_the_roadmap_example_runs_with_one_model_call(env: Path) -> None:
    fake = FakeInference(tokens=[ROADMAP_PLAN])
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    shown: list[dict[str, Any]] = []
    _approve_all(core, shown)
    try:
        core.permissions.set_enabled("filesystem", True)
        core.permissions.set_enabled("filewriter", True)
        core.permissions.set_auto_tools(True)  # read-only steps run without asking
        reply = core.router.process_input(
            "plan: find all Markdown files, extract headers, and write a summary report"
        )
        assert reply.startswith("Planned 3 steps")
        assert "3. Write the report (filesystem.write, after 2)" in reply
        wf = core.workflows.snapshot()[0]
        _wait(core.workflows, wf["id"], "done")

        assert len(fake.chat_requests) == 1  # the plan was the only model call
        request: InferenceRequest = fake.chat_requests[0]
        assert request.format is not None and request.tools is None
        report = (env / "report.md").read_text(encoding="utf-8")
        assert (
            report == "# Headings\nnotes/forge.md:\n- Forge\n  - Steel\nnotes/voice.md:\n- Voice\n"
        )
        # Only the write asked, once: reads are covered by "Let Vulcan pick tools".
        assert [m["capability"] for m in shown] == ["filesystem.write"]
        core.wait_for_background_tasks(timeout=5)
        actions = [e["action"] for e in core.memory_manager.sqlite_repo.get_life_log(20)]
        assert any(a.startswith("Finished workflow") for a in actions)
    finally:
        core.shutdown()


@pytest.mark.usefixtures("env")
def test_planning_needs_an_enabled_skill_and_a_usable_plan() -> None:
    fake = FakeInference(tokens=['{"steps": [{"id": "s1", "tool": "shell.run", "arguments": {}}]}'])
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    try:
        assert "enable a skill" in core.router.process_input("plan: anything")
        assert fake.chat_requests == []  # no model call without tools
        core.permissions.set_enabled("filesystem", True)
        reply = core.router.process_input("plan: run something")
        assert reply == "Couldn't make a plan: step s1 uses a tool that isn't enabled: 'shell.run'."
        assert core.workflows.snapshot() == []
    finally:
        core.shutdown()


# --- the bridge ---


@pytest.mark.usefixtures("env")
def test_bridge_sends_workflows_and_takes_controls() -> None:
    plan = _plan(
        {
            "id": "s1",
            "title": "Find",
            "tool": "filesystem.find",
            "arguments": {"pattern": "*.md"},
            "depends_on": [],
        },  # noqa: E501
    )
    fake = FakeInference(tokens=[plan])
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    try:
        core.permissions.set_enabled("filesystem", True)  # "Let Vulcan pick tools" stays off
        client = signed_in_client(create_app(core, token=TEST_TOKEN))
        with client.websocket_connect("ws://localhost/ws") as ws:
            for expected in ("status", "history", "toolbox"):
                assert ws.receive_json()["type"] == expected
            assert ws.receive_json() == {"type": "workflows", "workflows": []}

            ws.send_json({"type": "workflow_action", "id": "w0", "action": "explode"})
            assert ws.receive_json()["type"] == "error"
            ws.send_json(
                {"type": "workflow_action", "id": "w1", "workflow_id": "nope", "action": "pause"}
            )
            assert ws.receive_json() == {
                "type": "error",
                "id": "w1",
                "message": "No such workflow.",
            }

            ws.send_json({"type": "user_message", "id": "m1", "text": "plan: list my notes"})
            # With the switch off, the read-only step asks first; Deny it.
            workflow_id = None
            while True:
                message = ws.receive_json()
                if message["type"] == "workflows" and message["workflows"]:
                    workflow_id = message["workflows"][0]["id"]
                if message["type"] == "approval_request":
                    assert message["chosen_by_model"] is True
                    ws.send_json(
                        {
                            "type": "approval_response",
                            "id": "a1",
                            "request_id": message["request_id"],
                            "approved": False,
                        }
                    )
                if message["type"] == "workflows" and message["workflows"][0]["status"] == "failed":
                    step = message["workflows"][0]["steps"][0]
                    assert (
                        step["hint"] == "You denied this step. Retry to be asked again, or Skip it."
                    )
                    break
            assert workflow_id is not None
            ws.send_json(
                {
                    "type": "workflow_action",
                    "id": "w2",
                    "workflow_id": workflow_id,
                    "action": "skip",
                    "step_id": "s1",
                }
            )
            while True:
                message = ws.receive_json()
                if message["type"] == "workflows" and message["workflows"][0]["status"] == "done":
                    break
    finally:
        core.shutdown()


def test_a_step_cut_short_by_shutdown_waits_for_the_restart(
    bus: ScriptedBus, store: WorkflowStore
) -> None:
    first = WorkflowCoordinator(bus, store)  # type: ignore[arg-type]
    bus.gate = threading.Event()
    bus.results["a.find"] = [{"status": "refused", "message": "Vulcan is shutting down."}]
    wf = first.start("x", _steps())
    _wait_for_call(bus)
    first.stop()
    bus.gate.set()  # the approval was denied because Vulcan is closing
    first.close()
    saved = store.load_recent()[0]
    assert saved["status"] == "running"
    assert saved["steps"][0]["status"] == "pending" and saved["steps"][0]["attempts"] == 0
    assert len(bus.calls) == 1

    second = WorkflowCoordinator(ScriptedBus(), store)  # type: ignore[arg-type]
    try:
        again = second.get(wf.id)
        assert again is not None and again.status == "paused"
    finally:
        second.close()


@pytest.mark.parametrize("path", [r"\\evil-host\share\a.md", "//evil-host/share/a.md"])
def test_network_paths_are_refused_before_touching_the_disk(
    notes: Path, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from vulcan.skills.filesystem import skill

    def no_resolve(self: Path, *_args: Any, **_kwargs: Any) -> Path:
        raise AssertionError(f"resolved {self}")

    monkeypatch.setattr(Path, "resolve", no_resolve)
    assert skill.resolve_in_workspace(notes, path) is None
    assert skill.find_in_workspace(notes, path) == []


def test_an_absolute_path_inside_the_workspace_still_works(notes: Path) -> None:
    from vulcan.skills.filesystem.skill import resolve_in_workspace

    assert resolve_in_workspace(notes, str(notes / "a.md")) == notes / "a.md"
    assert resolve_in_workspace(notes, str(notes.parent / "outside.md")) is None


def test_a_command_that_exits_with_an_error_fails_the_step(
    coord: WorkflowCoordinator, bus: ScriptedBus
) -> None:
    bus.results["a.find"] = [{"status": "ok", "output": "exit code 9009\nPython was not found"}]
    wf = coord.start("x", _steps())
    step = _wait(coord, wf.id, "failed")["steps"][0]
    assert step["attempts"] == 1 and "command ran but failed" in step["hint"]
