"""Phase 6: agent personas, "delegate:" plans, agent steps behind a review gate."""

import json
import time
from pathlib import Path
from typing import Any

import pytest

from tests.fakes import EmptyChroma, FakeInference
from vulcan.agents.personas import load_personas
from vulcan.app import build_core
from vulcan.cognition.workflows import ASK, PlanError, parse_plan


def test_shipped_personas_load() -> None:
    personas = load_personas()
    assert {"researcher", "coder", "writer", "tester"} <= set(personas)
    assert "shell.run" in personas["coder"].capabilities


def test_a_broken_or_misnamed_persona_is_left_out(tmp_path: Path) -> None:
    (tmp_path / "ok.json").write_text(
        json.dumps({"name": "ok", "title": "Ok", "prompt": "p", "capabilities": []})
    )
    (tmp_path / "bad.json").write_text("{")
    (tmp_path / "other.json").write_text(
        json.dumps({"name": "ok2", "title": "x", "prompt": "p", "capabilities": []})
    )
    assert list(load_personas(tmp_path)) == ["ok"]


def test_delegate_plans_check_agents_and_their_tools() -> None:
    personas = load_personas()
    plan = {"steps": [{"id": "s1", "agent": "coder", "tool": "ask", "arguments": {"task": "x"}}]}
    steps = parse_plan(json.dumps(plan), [], personas)
    assert steps[0].capability == ASK and steps[0].agent == "coder"
    plan["steps"][0]["agent"] = "pirate"
    with pytest.raises(PlanError, match="unknown agent"):
        parse_plan(json.dumps(plan), [], personas)


def _wait(core: Any, status: str) -> dict[str, Any]:
    deadline = time.time() + 5
    while time.time() < deadline:
        wfs = core.workflows.snapshot()
        if wfs and wfs[0]["status"] == status:
            return dict(wfs[0])
        time.sleep(0.02)
    raise AssertionError(core.workflows.snapshot())


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key, sub in (
        ("SQLITE_DB_PATH", "vulcan.db"),
        ("CHROMA_PERSIST_DIRECTORY", "chroma"),
        ("OBSIDIAN_VAULT_PATH", "vault"),
        ("APP_WORKSPACE_DIR", "workspace"),
    ):
        monkeypatch.setenv(f"VULCAN_{key}", str(tmp_path / sub))
    (tmp_path / "workspace").mkdir()
    return tmp_path / "workspace"


def test_an_agents_output_waits_for_review_then_is_passed_on(env: Path) -> None:
    plan = json.dumps(
        {
            "steps": [
                {
                    "id": "s1",
                    "agent": "writer",
                    "tool": "ask",
                    "arguments": {"task": "Draft a note"},
                },
                {
                    "id": "s2",
                    "agent": "writer",
                    "tool": "ask",
                    "arguments": {"task": "Review: {{s1}}"},
                    "depends_on": ["s1"],
                },
            ]
        }
    )
    fake = FakeInference(tokens=[plan])
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    messages: list[dict[str, Any]] = []
    try:
        from vulcan.core.event_bus import IEventBus

        core.container.resolve(IEventBus).subscribe(
            "Agent.Message", lambda e: messages.append(dict(e.data))
        )
        reply = core.router.process_input("delegate: write and review a note")
        assert reply.startswith("Planned 2 steps") and "writer: writes" in reply
        wf = _wait(core, "review")
        assert wf["steps"][0]["status"] == "review"
        assert (env / "agents" / wf["id"]).is_dir()  # the sandbox folder
        core.workflows.control(wf["id"], "approve", "s1", "My edited draft")
        wf = _wait(core, "review")
        # The second agent got the user's edited text, not the original.
        assert "Review: My edited draft" in fake.chat_requests[-1].messages[-1]["content"]
        assert messages[0]["from"] == "writer" and messages[0]["to"] == ["writer"]
        core.workflows.control(wf["id"], "reject", "s2")
        wf = _wait(core, "failed")
        assert "Retry" in wf["steps"][1]["hint"]
    finally:
        core.shutdown()
