"""Tests for the Life Log recorder: what Vulcan writes to its Life Log, and when."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.fakes import EmptyChroma, FakeInference
from vulcan.app import build_core
from vulcan.bridge.server import set_skill_enabled
from vulcan.core.event_bus import EventBus
from vulcan.events import Event
from vulcan.memory.life_log_recorder import LifeLogRecorder


class FakeLifeLog:
    def __init__(self, fail: bool = False) -> None:
        self.entries: list[dict[str, Any]] = []
        self.fail = fail

    def log_event(self, subsystem: str, action: str, result: str, summary: str, *_: Any) -> None:
        if self.fail:
            raise OSError("disk full")
        self.entries.append(
            {"subsystem": subsystem, "action": action, "result": result, "summary": summary}
        )


def _recorder(
    run: Callable[[Callable[[], None]], None] | None = None, fail: bool = False
) -> tuple[EventBus, FakeLifeLog]:
    bus = EventBus()
    log = FakeLifeLog(fail)
    LifeLogRecorder(bus, log, run or (lambda fn: fn()))  # type: ignore[arg-type]
    return bus, log


def test_capabilities_that_ran_or_were_refused_are_logged() -> None:
    bus, log = _recorder()
    bus.publish(
        Event(
            name="Command.Executed",
            subsystem="orchestrator",
            data={"command": "ExecuteCapability", "capability": "filesystem.read"},
        )
    )
    bus.publish(
        Event(
            name="Capability.ExecutionFailed",
            subsystem="orchestrator",
            data={"session_id": "s", "capability": "shell.run", "reason": "You denied it."},
        )
    )
    assert [(e["action"], e["result"]) for e in log.entries] == [
        ("Ran filesystem.read", "ok"),
        ("Did not run shell.run", "refused"),
    ]
    assert log.entries[1]["summary"] == "You denied it."


def test_other_commands_are_not_logged() -> None:
    bus, log = _recorder()
    bus.publish(
        Event(name="Command.Executed", subsystem="orchestrator", data={"command": "Shutdown"})
    )
    bus.publish(Event(name="Response.Generated", subsystem="cognition", data={"content": "hi"}))
    assert log.entries == []


def test_saved_and_updated_memories_are_logged() -> None:
    bus, log = _recorder()
    bus.publish(
        Event(name="MemoryStored", subsystem="memory", data={"title": "Likes Python", "version": 1})
    )
    bus.publish(
        Event(name="MemoryUpdated", subsystem="memory", data={"title": "Likes Rust", "version": 2})
    )
    assert [e["action"] for e in log.entries] == [
        "Saved memory: Likes Python",
        "Updated memory: Likes Rust",
    ]


def test_logging_goes_through_the_background_worker() -> None:
    queued: list[Callable[[], None]] = []
    bus, log = _recorder(run=queued.append)
    bus.publish(
        Event(
            name="Command.Executed",
            subsystem="orchestrator",
            data={"command": "ExecuteCapability", "capability": "x"},
        )
    )
    assert log.entries == []  # nothing written on the publishing thread
    queued[0]()
    assert len(log.entries) == 1


def test_after_the_worker_stops_entries_are_written_directly() -> None:
    def stopped(_fn: Callable[[], None]) -> None:
        raise RuntimeError("cannot schedule new futures after shutdown")

    bus, log = _recorder(run=stopped)
    bus.publish(Event(name="MemoryStored", subsystem="memory", data={"title": "t"}))
    assert len(log.entries) == 1


def test_a_failed_write_does_not_break_the_caller() -> None:
    bus, log = _recorder(fail=True)
    bus.publish(Event(name="MemoryStored", subsystem="memory", data={"title": "t"}))
    assert log.entries == []


# --- the whole core ---


@pytest.fixture
def temp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    (tmp_path / "workspace").mkdir()
    (tmp_path / "workspace" / "plan.txt").write_text("forge the HUD", encoding="utf-8")
    return tmp_path


def test_core_logs_capabilities_and_skill_toggles(temp_env: Path) -> None:
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    try:
        core.router.process_input("read file plan.txt")  # refused: the skill is disabled
        set_skill_enabled(core, "filesystem", True)
        assert core.router.process_input("read file plan.txt") == "forge the HUD"
        core.router.wait_for_background_tasks(timeout=10)
        log = core.memory_manager.sqlite_repo.get_life_log()
    finally:
        core.shutdown()

    actions = [e["action"] for e in reversed(log)]  # oldest first
    assert actions == [
        "Did not run filesystem.read",
        "Enabled skill filesystem",
        "Ran filesystem.read",
    ]
    timeline = temp_env / "vault" / "LifeLog" / "Life_Log_Timeline.md"
    assert "Ran filesystem.read" in timeline.read_text(encoding="utf-8")
