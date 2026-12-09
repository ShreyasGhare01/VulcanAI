"""Tests for per-action approval: the broker, the capability handler and the bridge."""

import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.fakes import TEST_TOKEN, EmptyChroma, FakeInference, signed_in_client
from vulcan.app import Core, build_core
from vulcan.bridge import create_app
from vulcan.core.approvals import ApprovalBroker
from vulcan.core.command import Command
from vulcan.core.command_bus import CommandBus, ICommandBus
from vulcan.core.command_handlers import SystemCommandHandler
from vulcan.core.event_bus import EventBus
from vulcan.core.models import Capability, SkillManifest
from vulcan.core.permissions import PermissionGate
from vulcan.core.registry import CapabilityRegistry

WS_URL = "ws://localhost/ws"

SCRIBE = SkillManifest(
    name="scribe",
    version="0.1.0",
    author="test",
    description="writes notes",
    required_permissions=["notes.write"],
    exposed_capabilities=["notes.write"],
)


class Recorder:
    """A front end that records what it was sent, and can be 'not connected'."""

    def __init__(self, connected: bool = True) -> None:
        self.connected = connected
        self.messages: list[dict[str, Any]] = []
        self.got_request = threading.Event()

    def __call__(self, message: dict[str, Any]) -> bool:
        if not self.connected:
            return False
        self.messages.append(message)
        if message["type"] == "approval_request":
            self.got_request.set()
        return True


def _ask_in_background(broker: ApprovalBroker) -> tuple[threading.Thread, list[Any]]:
    result: list[Any] = []
    thread = threading.Thread(
        target=lambda: result.append(broker.request("notes.write", ["notes.write"], {"x": 1}))
    )
    thread.start()
    return thread, result


# --- the broker ---


def test_nothing_is_approved_when_no_front_end_is_connected() -> None:
    broker = ApprovalBroker(timeout_seconds=5)
    assert broker.request("notes.write", ["notes.write"], {})[0] is False
    broker.set_listener(Recorder(connected=False))
    approved, reason = broker.request("notes.write", ["notes.write"], {})
    assert approved is False and "No HUD" in reason
    assert broker.pending_requests() == []


def test_the_users_answer_decides() -> None:
    broker = ApprovalBroker(timeout_seconds=5)
    hud = Recorder()
    broker.set_listener(hud)

    for answer in (True, False):
        hud.got_request.clear()
        thread, result = _ask_in_background(broker)
        assert hud.got_request.wait(5)
        request = hud.messages[-1]
        assert request["capability"] == "notes.write"
        assert request["permissions"] == ["notes.write"]
        assert request["arguments"] == {"x": 1}
        assert [r["request_id"] for r in broker.pending_requests()] == [request["request_id"]]
        assert broker.resolve(request["request_id"], answer) is True
        thread.join(5)
        assert result[0][0] is answer
        assert hud.messages[-1] == {
            "type": "approval_resolved",
            "request_id": request["request_id"],
            "approved": answer,
            "reason": "answered",
        }
        # A second answer to the same request changes nothing.
        assert broker.resolve(request["request_id"], True) is False


def test_no_answer_in_time_means_denied() -> None:
    broker = ApprovalBroker(timeout_seconds=0.1)
    hud = Recorder()
    broker.set_listener(hud)
    approved, reason = broker.request("notes.write", ["notes.write"], {})
    assert approved is False and "No answer" in reason
    assert hud.messages[-1]["reason"] == "timeout"
    assert broker.pending_requests() == []


def test_shutdown_denies_what_is_waiting_and_refuses_new_requests() -> None:
    broker = ApprovalBroker(timeout_seconds=30)
    hud = Recorder()
    broker.set_listener(hud)
    thread, result = _ask_in_background(broker)
    assert hud.got_request.wait(5)
    started = time.monotonic()
    broker.close()
    thread.join(5)
    assert time.monotonic() - started < 2
    assert result[0][0] is False and "shut down" in result[0][1]
    assert broker.request("notes.write", ["notes.write"], {})[0] is False


# --- the capability handler ---


def _scribe_bus(tmp_path: Path, approver: Any) -> tuple[CommandBus, list[Any]]:
    registry = CapabilityRegistry()
    registry.register_capability(
        Capability(name="notes.write", description="", provider="scribe", required_permissions=[])
    )
    gate = PermissionGate(registry, [SCRIBE], str(tmp_path / "toolbox.json"))
    gate.set_enabled("scribe", True)
    ran: list[Any] = []

    def write(args: dict[str, Any]) -> str:
        ran.append(args)
        return "written"

    bus = CommandBus()
    SystemCommandHandler(
        bus, EventBus(), gate, {"notes.write": write}, approver=approver
    ).initialize_standard_handlers()
    return bus, ran


def _write_command() -> Command:
    return Command(
        "ExecuteCapability", {"capability": "notes.write", "path": "a.md", "session_id": "s1"}
    )


def test_handler_runs_a_consequential_action_only_after_approval(tmp_path: Path) -> None:
    asked: list[Any] = []

    def approve(
        capability: str, permissions: list[str], arguments: dict[str, Any], by_model: bool
    ) -> Any:
        asked.append((capability, permissions, arguments, by_model))
        return True, "Approved."

    bus, ran = _scribe_bus(tmp_path, approve)
    assert bus.execute(_write_command())["status"] == "ok"
    # The user is shown the action's own arguments, not internal fields.
    assert asked == [("notes.write", ["notes.write"], {"path": "a.md"}, False)]
    assert len(ran) == 1


def test_handler_does_not_run_a_denied_action(tmp_path: Path) -> None:
    bus, ran = _scribe_bus(tmp_path, lambda *_: (False, "You denied it."))
    result = bus.execute(_write_command())
    assert result["status"] == "refused" and "You denied it." in result["message"]
    assert ran == []


def test_handler_without_an_approver_refuses_consequential_actions(tmp_path: Path) -> None:
    bus, ran = _scribe_bus(tmp_path, None)
    assert bus.execute(_write_command())["status"] == "refused"
    assert ran == []


# --- the bridge ---


@pytest.fixture
def core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Core]:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    core.approvals.timeout_seconds = 5
    yield core
    core.shutdown()


def _skip_greeting(ws: Any) -> None:
    for expected in ("status", "history", "toolbox", "workflows"):
        assert ws.receive_json()["type"] == expected


def _ask(core: Core) -> tuple[threading.Thread, list[Any]]:
    """Asks for approval the way the capability handler does, from a worker thread."""
    return _ask_in_background(core.approvals)


def test_hud_is_asked_and_its_answer_is_used(core: Core) -> None:
    client = signed_in_client(create_app(core, token=TEST_TOKEN))
    with client.websocket_connect(WS_URL) as ws:
        _skip_greeting(ws)
        thread, result = _ask(core)
        request = ws.receive_json()
        assert request["type"] == "approval_request"
        assert request["capability"] == "notes.write"
        assert request["timeout_s"] == 5

        ws.send_json(
            {
                "type": "approval_response",
                "id": "a1",
                "request_id": request["request_id"],
                "approved": True,
            }
        )
        resolved = ws.receive_json()
        assert resolved["type"] == "approval_resolved" and resolved["approved"] is True
        thread.join(5)
    assert result[0][0] is True


def test_a_reloaded_hud_sees_requests_still_waiting(core: Core) -> None:
    client = signed_in_client(create_app(core, token=TEST_TOKEN))
    with client.websocket_connect(WS_URL) as first:
        _skip_greeting(first)
        thread, result = _ask(core)
        request_id = first.receive_json()["request_id"]

    with client.websocket_connect(WS_URL) as second:
        _skip_greeting(second)
        again = second.receive_json()
        assert again["type"] == "approval_request" and again["request_id"] == request_id
        second.send_json(
            {"type": "approval_response", "id": "a1", "request_id": request_id, "approved": False}
        )
        assert second.receive_json()["approved"] is False
        thread.join(5)
    assert result[0][0] is False


def test_without_a_connected_hud_the_action_is_denied(core: Core) -> None:
    create_app(core)
    approved, reason = core.approvals.request("notes.write", ["notes.write"], {})
    assert approved is False and "No HUD" in reason


def test_bad_or_stale_approval_responses_get_an_error(core: Core) -> None:
    client = signed_in_client(create_app(core, token=TEST_TOKEN))
    with client.websocket_connect(WS_URL) as ws:
        _skip_greeting(ws)
        ws.send_json({"type": "approval_response", "id": "a1", "request_id": "x", "approved": 1})
        assert ws.receive_json()["message"].startswith("approval_response needs")
        ws.send_json(
            {"type": "approval_response", "id": "a2", "request_id": "gone", "approved": True}
        )
        assert ws.receive_json() == {
            "type": "error",
            "id": "a2",
            "message": "That request is no longer waiting for an answer.",
        }


def test_whole_core_asks_before_running_a_consequential_capability(core: Core) -> None:
    """End to end: the command bus, the gate, the broker and the HUD."""
    core.registry.register_capability(
        Capability(name="notes.write", description="", provider="scribe", required_permissions=[])
    )
    core.permissions.manifests["scribe"] = SCRIBE
    core.permissions.set_enabled("scribe", True)
    bus = core.container.resolve(ICommandBus)
    handler = bus._handlers["ExecuteCapability"].__self__
    ran: list[Any] = []

    def write(args: dict[str, Any]) -> str:
        ran.append(args)
        return "written"

    handler.tools["notes.write"] = write

    client = signed_in_client(create_app(core, token=TEST_TOKEN))
    with client.websocket_connect(WS_URL) as ws:
        _skip_greeting(ws)
        result: list[Any] = []
        thread = threading.Thread(target=lambda: result.append(bus.execute(_write_command())))
        thread.start()
        request = ws.receive_json()
        assert request["arguments"] == {"path": "a.md"}
        assert ran == []  # Nothing runs while it waits.
        ws.send_json(
            {
                "type": "approval_response",
                "id": "a1",
                "request_id": request["request_id"],
                "approved": True,
            }
        )
        thread.join(5)
    assert result[0]["status"] == "ok"
    assert len(ran) == 1
