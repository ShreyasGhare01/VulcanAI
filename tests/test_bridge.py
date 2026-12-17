"""Tests for the bridge server (vulcan/bridge) with a fake inference provider."""

import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.fakes import (
    TEST_TOKEN,
    EmptyChroma,
    FakeInference,
    RecalledMemories,
    signed_in_client,
)
from vulcan.app import Core, build_core
from vulcan.bridge import create_app
from vulcan.bridge.server import (
    COOKIE_NAME,
    TOKEN_FILE,
    is_local_origin,
    load_or_create_token,
    startup_url,
)
from vulcan.config import load_config

WS_URL = "ws://localhost/ws"


@pytest.fixture
def temp_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Points every memory store at a temp folder so the real one is never touched."""
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    return tmp_path


def _start(fake: FakeInference) -> tuple[Core, TestClient]:
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    return core, signed_in_client(create_app(core, token=TEST_TOKEN))


@pytest.fixture
def fake() -> FakeInference:
    return FakeInference(tokens=["Your", " favorite", " is", " Python."])


@pytest.fixture
def bridge(temp_memory: Path, fake: FakeInference) -> Iterator[tuple[Core, TestClient]]:
    _ = temp_memory
    core, client = _start(fake)
    yield core, client
    core.shutdown()


def _send(ws: Any, msg_id: str, text: str) -> None:
    ws.send_json({"type": "user_message", "id": msg_id, "text": text})


def _read_until(ws: Any, msg_type: str, msg_id: str) -> list[dict[str, Any]]:
    """Collects server messages up to and including the given type for the given id."""
    received = []
    while True:
        message = ws.receive_json()
        received.append(message)
        if message["type"] == msg_type and message.get("id") == msg_id:
            return received


def _wait_for(condition: Any, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


# --- HTTP ---


def test_health(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_status_reports_ollama_model_and_pending_memory(bridge: tuple[Core, TestClient]) -> None:
    core, client = bridge
    status = client.get("/status").json()
    assert status["db_bytes"] > 0
    del status["db_bytes"]
    assert status == {
        "ollama_online": True,
        "model": core.config.model.default_model,
        "pending_memory": 0,
        "memories": 0,
        "saved_turns": 0,
        # The test core has no Chroma and no personal vault.
        "memory_vectors": None,
        "vault_chunks": None,
        "summary_updated": None,
        "life_log": [],
    }


def test_status_shows_saved_turns_and_the_latest_life_log(bridge: tuple[Core, TestClient]) -> None:
    core, client = bridge
    core.router.process_input("read file plan.txt")  # refused: the skill is disabled
    core.router.wait_for_background_tasks(timeout=10)
    status = client.get("/status").json()
    assert status["saved_turns"] == 1
    assert [(e["action"], e["result"]) for e in status["life_log"]] == [
        ("Did not run filesystem.read", "refused")
    ]


def test_test_page_is_served(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    response = client.get("/")
    assert response.status_code == 200
    assert "VULCAN" in response.text


def test_requests_for_other_host_names_are_refused(bridge: tuple[Core, TestClient]) -> None:
    """A DNS-rebound attacker domain still arrives with its own Host header."""
    _, client = bridge
    assert client.get("/status", headers={"host": "attacker.example"}).status_code == 400


def test_port_comes_from_config(monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_config().bridge.port == 8765
    monkeypatch.setenv("VULCAN_BRIDGE_PORT", "9123")
    assert load_config().bridge.port == 9123


# --- WebSocket ---


def test_status_message_on_connect(bridge: tuple[Core, TestClient]) -> None:
    core, client = bridge
    with client.websocket_connect(WS_URL) as ws:
        message = ws.receive_json()
    assert message["type"] == "status"
    assert message["model"] == core.config.model.default_model
    assert message["ollama_online"] is True


def test_tokens_arrive_in_order_then_reply_end_with_metrics(
    bridge: tuple[Core, TestClient], fake: FakeInference
) -> None:
    _, client = bridge
    with client.websocket_connect(WS_URL) as ws:
        ws.receive_json()  # status
        ws.receive_json()  # history
        ws.receive_json()  # toolbox
        ws.receive_json()  # workflows
        _send(ws, "m1", "What's my favorite language?")
        received = _read_until(ws, "reply_end", "m1")

    assert received[0] == {"type": "reply_start", "id": "m1"}
    tokens = [m["text"] for m in received if m["type"] == "token"]
    assert tokens == ["Your", " favorite", " is", " Python."]
    assert all(m["id"] == "m1" for m in received)

    metrics = received[-1]["metrics"]
    assert metrics["time_to_first_token_ms"] >= 0
    assert metrics["total_ms"] >= metrics["time_to_first_token_ms"]
    assert len(fake.chat_requests) == 1
    assert fake.chat_requests[0].think is False


def test_history_is_empty_on_a_fresh_install(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    with client.websocket_connect(WS_URL) as ws:
        ws.receive_json()  # status
        assert ws.receive_json() == {"type": "history", "turns": []}


def test_chat_survives_a_reload_and_a_server_restart(temp_memory: Path) -> None:
    _ = temp_memory
    core, client = _start(FakeInference(tokens=["Hi", " there."]))
    with client.websocket_connect(WS_URL) as ws:
        ws.receive_json()  # status
        ws.receive_json()  # history
        ws.receive_json()  # toolbox
        ws.receive_json()  # workflows
        _send(ws, "m1", "Hello")
        _read_until(ws, "reply_end", "m1")

    # A reload: a new connection to the same server.
    with client.websocket_connect(WS_URL) as ws:
        ws.receive_json()  # status
        turns = ws.receive_json()["turns"]
    assert [(t["user"], t["assistant"]) for t in turns] == [("Hello", "Hi there.")]
    core.shutdown()

    # A restart: a new core over the same memory folder.
    core, client = _start(FakeInference(tokens=["Again."]))
    with client.websocket_connect(WS_URL) as ws:
        ws.receive_json()  # status
        turns = ws.receive_json()["turns"]
        _send(ws, "m1", "Second")
        _read_until(ws, "reply_end", "m1")
    assert [(t["user"], t["assistant"]) for t in turns] == [("Hello", "Hi there.")]
    assert isinstance(turns[0]["timestamp"], float)

    with client.websocket_connect(WS_URL) as ws:
        ws.receive_json()  # status
        turns = ws.receive_json()["turns"]
    assert [t["user"] for t in turns] == ["Hello", "Second"]
    core.shutdown()


def test_history_is_capped_to_the_latest_turns(
    bridge: tuple[Core, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    core, client = bridge
    monkeypatch.setattr("vulcan.bridge.server.HISTORY_TURNS", 2)
    conversations = core.memory_manager.get_conversation_memory()
    for i in range(3):
        conversations.record_turn("s1", "model", f"q{i}", f"a{i}")
    with client.websocket_connect(WS_URL) as ws:
        ws.receive_json()  # status
        turns = ws.receive_json()["turns"]
    assert [t["user"] for t in turns] == ["q1", "q2"]


def test_reply_end_reports_memory_hits(bridge: tuple[Core, TestClient]) -> None:
    core, client = bridge
    with client.websocket_connect(WS_URL) as ws:
        ws.receive_json()  # status
        ws.receive_json()  # history
        ws.receive_json()  # toolbox
        ws.receive_json()  # workflows
        _send(ws, "m1", "Hello")
        assert _read_until(ws, "reply_end", "m1")[-1]["metrics"]["memory_hits"] == 0

        core.router.context_pipeline.register_provider(RecalledMemories(3))
        _send(ws, "m2", "What do you remember?")
        assert _read_until(ws, "reply_end", "m2")[-1]["metrics"]["memory_hits"] == 3


def test_model_error_is_reported_with_the_message_id(temp_memory: Path) -> None:
    _ = temp_memory
    core, client = _start(FakeInference(tokens=["Par", "tial"], fail_after=1))
    try:
        with client.websocket_connect(WS_URL) as ws:
            ws.receive_json()  # status
            ws.receive_json()  # history
            ws.receive_json()  # toolbox
            ws.receive_json()  # workflows
            _send(ws, "m1", "Hello")
            received = _read_until(ws, "error", "m1")
    finally:
        core.shutdown()

    assert [m["type"] for m in received] == ["reply_start", "token", "error"]
    assert received[1]["text"] == "Par"
    assert "model went away" in received[2]["message"]


def test_invalid_messages_get_an_error_and_the_connection_stays_open(
    bridge: tuple[Core, TestClient],
) -> None:
    _, client = bridge
    with client.websocket_connect(WS_URL) as ws:
        ws.receive_json()  # status
        ws.receive_json()  # history
        ws.receive_json()  # toolbox
        ws.receive_json()  # workflows
        ws.send_text("not json")
        assert ws.receive_json()["type"] == "error"
        ws.send_json({"type": "user_message", "id": "m0", "text": "   "})
        assert ws.receive_json() == {
            "type": "error",
            "id": "m0",
            "message": "user_message needs a non-empty 'text'.",
        }
        _send(ws, "m1", "Still there?")
        assert _read_until(ws, "reply_end", "m1")[-1]["type"] == "reply_end"


def test_foreign_origin_is_refused(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect(WS_URL, headers={"origin": "http://evil.example"}) as ws:
            ws.receive_json()
    assert refused.value.code == 1008


def test_local_origin_is_accepted(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    with client.websocket_connect(WS_URL, headers={"origin": "http://localhost:8765"}) as ws:
        assert ws.receive_json()["type"] == "status"


@pytest.mark.parametrize(
    ("origin", "allowed"),
    [
        (None, True),
        ("http://localhost:8765", True),
        ("http://127.0.0.1:3000", True),
        ("http://[::1]:8765", True),
        ("https://localhost", True),
        ("http://evil.example", False),
        ("http://localhost.evil.example", False),
        ("http://127.0.0.1.nip.io", False),
        ("file://", False),
        ("null", False),
    ],
)
def test_origin_rules(origin: str | None, allowed: bool) -> None:
    assert is_local_origin(origin) is allowed


def test_two_messages_are_answered_in_order(
    bridge: tuple[Core, TestClient], fake: FakeInference
) -> None:
    _, client = bridge
    with client.websocket_connect(WS_URL) as ws:
        ws.receive_json()  # status
        ws.receive_json()  # history
        ws.receive_json()  # toolbox
        ws.receive_json()  # workflows
        _send(ws, "first", "One")
        _send(ws, "second", "Two")  # sent mid-reply: waits, isn't dropped
        received = _read_until(ws, "reply_end", "second")

    sequence = [(m["type"], m["id"]) for m in received if m["type"] != "token"]
    assert sequence == [
        ("reply_start", "first"),
        ("reply_end", "first"),
        ("reply_start", "second"),
        ("reply_end", "second"),
    ]
    assert [r.messages[-1]["content"] for r in fake.chat_requests] == ["One", "Two"]


def test_disconnect_mid_reply_keeps_server_up_and_memory_work_runs(temp_memory: Path) -> None:
    _ = temp_memory
    gate = threading.Semaphore(0)
    fake = FakeInference(tokens=["A", "B", "C"], gate=gate)
    core, client = _start(fake)
    try:
        with client.websocket_connect(WS_URL) as ws:
            ws.receive_json()  # status
            ws.receive_json()  # history
            ws.receive_json()  # toolbox
            ws.receive_json()  # workflows
            _send(ws, "m1", "My favorite color is red")
            gate.release()  # let one token through
            assert ws.receive_json()["type"] == "reply_start"
            assert ws.receive_json() == {"type": "token", "id": "m1", "text": "A"}
            # Release the rest only after the client has gone.
            threading.Timer(0.3, lambda: gate.release(2)).start()
        # The client is gone: the reply still finishes and the turn reaches memory.
        assert _wait_for(
            lambda: any(
                "My favorite color is red" in r.messages[-1]["content"]
                for r in fake.extraction_requests
            )
        )

        # And the server keeps serving new connections.
        fake.gate = None
        with client.websocket_connect(WS_URL) as ws:
            ws.receive_json()  # status
            ws.receive_json()  # history
            ws.receive_json()  # toolbox
            ws.receive_json()  # workflows
            _send(ws, "m2", "Hello again")
            assert _read_until(ws, "reply_end", "m2")[-1]["type"] == "reply_end"
    finally:
        core.shutdown()


# --- Shutdown ---


def test_app_shutdown_finishes_memory_work_when_it_owns_the_core(temp_memory: Path) -> None:
    """Regression: uvicorn re-raises Ctrl+Break after shutting down, which ends the process on
    Windows, so the core must be shut down inside the app's own shutdown, not after it."""
    _ = temp_memory
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    finished = threading.Event()

    def slow_memory_work() -> None:
        time.sleep(0.3)
        finished.set()

    with TestClient(create_app(core, shut_down_core=True), base_url="http://localhost") as client:
        assert client.get("/health").status_code == 200
        core.router.run_in_background(slow_memory_work)
    # Leaving the block ran the app's shutdown, which waited for the memory worker.
    assert finished.is_set()
    with pytest.raises(RuntimeError):
        core.router.run_in_background(lambda: None)


def test_app_leaves_the_core_running_by_default(temp_memory: Path) -> None:
    _ = temp_memory
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    try:
        with TestClient(create_app(core), base_url="http://localhost") as client:
            client.get("/health")
        core.router.run_in_background(lambda: None)  # still accepts work
    finally:
        core.shutdown()


# --- HUD static files ---


def test_hud_page_links_its_css_and_js(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    page = client.get("/").text
    assert '<link rel="stylesheet" href="/static/hud.css">' in page
    assert '<script type="module" src="/static/hud.js"></script>' in page


@pytest.mark.parametrize(
    ("path", "content_type"),
    [("/static/hud.css", "text/css"), ("/static/hud.js", "javascript")],
)
def test_hud_assets_are_served(
    bridge: tuple[Core, TestClient], path: str, content_type: str
) -> None:
    _, client = bridge
    response = client.get(path)
    assert response.status_code == 200
    assert content_type in response.headers["content-type"]


def test_static_route_does_not_serve_files_outside_the_static_folder(
    bridge: tuple[Core, TestClient],
) -> None:
    _, client = bridge
    assert client.get("/static/../server.py").status_code == 404
    assert client.get("/static/%2e%2e/server.py").status_code == 404


def test_static_files_also_require_a_local_host_header(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    response = client.get("/static/hud.js", headers={"host": "attacker.example"})
    assert response.status_code == 400


@pytest.mark.parametrize("path", ["/", "/static/hud.css", "/static/hud.js"])
def test_hud_files_are_revalidated_so_updates_are_not_served_stale(
    bridge: tuple[Core, TestClient], path: str
) -> None:
    _, client = bridge
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"


# --- toolbox ---


def _connect_and_read_toolbox(ws: Any) -> dict[str, Any]:
    ws.receive_json()  # status
    ws.receive_json()  # history
    toolbox: dict[str, Any] = ws.receive_json()
    assert ws.receive_json()["type"] == "workflows"
    return toolbox


def test_toolbox_lists_skills_disabled_by_default(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    with client.websocket_connect(WS_URL) as ws:
        toolbox = _connect_and_read_toolbox(ws)
    assert toolbox["type"] == "toolbox"
    fs = next(s for s in toolbox["skills"] if s["name"] == "filesystem")
    assert fs["enabled"] is False
    assert fs["capabilities"] == ["filesystem.read", "filesystem.find", "filesystem.headings"]
    assert fs["permissions"] == [{"name": "filesystem.read", "consequential": False}]


def test_skill_toggle_enables_the_skill_and_persists(
    bridge: tuple[Core, TestClient], temp_memory: Path
) -> None:
    core, client = bridge
    (temp_memory / "workspace" / "plan.txt").write_text("forge", encoding="utf-8")
    with client.websocket_connect(WS_URL) as ws:
        _connect_and_read_toolbox(ws)
        _send(ws, "m1", "read file plan.txt")
        reply = "".join(m.get("text", "") for m in _read_until(ws, "reply_end", "m1"))
        assert reply.startswith("Not allowed:")

        ws.send_json({"type": "skill_toggle", "id": "t1", "skill": "filesystem", "enabled": True})
        toolbox = ws.receive_json()
        assert toolbox["type"] == "toolbox"
        assert next(s for s in toolbox["skills"] if s["name"] == "filesystem")["enabled"] is True

        _send(ws, "m2", "read file plan.txt")
        reply = "".join(m.get("text", "") for m in _read_until(ws, "reply_end", "m2"))
        assert reply == "forge"

    # A restarted server reads the saved state.
    core.shutdown()
    restarted, _client = _start(FakeInference())
    try:
        assert restarted.permissions.is_enabled("filesystem")
    finally:
        restarted.shutdown()


def test_skill_toggle_rejects_bad_input(bridge: tuple[Core, TestClient]) -> None:
    core, client = bridge
    with client.websocket_connect(WS_URL) as ws:
        _connect_and_read_toolbox(ws)
        ws.send_json({"type": "skill_toggle", "id": "t1", "skill": "nope", "enabled": True})
        assert ws.receive_json() == {
            "type": "error",
            "id": "t1",
            "message": "Unknown skill: 'nope'",
        }
        ws.send_json({"type": "skill_toggle", "id": "t2", "skill": "filesystem", "enabled": "yes"})
        error = ws.receive_json()
        assert error["type"] == "error" and error["id"] == "t2"
    assert not core.permissions.is_enabled("filesystem")


def test_a_foreign_page_cannot_toggle_a_skill(bridge: tuple[Core, TestClient]) -> None:
    core, client = bridge
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect(WS_URL, headers={"origin": "http://evil.example"}) as ws:
            ws.send_json(
                {"type": "skill_toggle", "id": "t1", "skill": "filesystem", "enabled": True}
            )
            ws.receive_json()
    assert refused.value.code == 1008
    assert not core.permissions.is_enabled("filesystem")


# --- Send to Claude ---


class _Snippet:
    def __init__(self, title: str, text: str) -> None:
        self.title, self.text, self.path, self.similarity = title, text, f"{title}.md", 0.9


class _FakeVault:
    def search(self, _query: str) -> list[_Snippet]:
        return [_Snippet("Courses", "BME 301 on Tuesdays.")]

    def stop(self) -> None:
        pass


def _handoff(client: TestClient, text: str, **extra: Any) -> dict[str, Any]:
    with client.websocket_connect(WS_URL) as ws:
        ws.receive_json()  # status
        ws.receive_json()  # history
        ws.receive_json()  # toolbox
        ws.receive_json()  # workflows
        ws.send_json({"type": "claude_handoff", "id": "h1", "text": text, **extra})
        message: dict[str, Any] = ws.receive_json()
        return message


def test_claude_handoff_without_context_is_just_the_question(
    bridge: tuple[Core, TestClient], fake: FakeInference
) -> None:
    core, client = bridge
    message = _handoff(client, "  Explain Fourier transforms  ")
    assert message == {
        "type": "claude_handoff",
        "id": "h1",
        "prompt": "Explain Fourier transforms",
        "hidden": "",
        "memories": 0,
        "vault_notes": 0,
        "chat_turns": 0,
    }
    # No model call, and nothing is added to the saved chat.
    assert fake.chat_requests == []
    assert core.memory_manager.get_conversation_memory().get_recent_turns(10) == []


def test_claude_handoff_adds_memories_and_vault_notes(
    bridge: tuple[Core, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    core, client = bridge

    class _Memories:
        def __init__(self, _manager: Any) -> None:
            pass

        def provide_context(self, _session_id: str, **_kwargs: Any) -> list[Any]:
            pieces = RecalledMemories(1).provide_context("")
            return [p for p in pieces if p.type == "long_term_knowledge"]

    monkeypatch.setattr("vulcan.bridge.server.MemoryContextProvider", _Memories)
    monkeypatch.setattr(core, "knowledge_vault", _FakeVault())

    message = _handoff(client, "Plan my week")
    assert message["memories"] == 1
    assert message["vault_notes"] == 1
    prompt = message["prompt"]
    assert prompt.startswith(
        "Plan my week\n\n---\nContext about me from my personal assistant:\n- "
    )
    assert 'From the user\'s note "Courses": BME 301 on Tuesdays.' in prompt


def test_claude_handoff_leaves_the_chat_out_unless_asked(bridge: tuple[Core, TestClient]) -> None:
    core, client = bridge
    core.memory_manager.get_conversation_memory().record_turn("s1", "model", "q", "a")
    message = _handoff(client, "Help")
    assert message["prompt"] == "Help"
    assert message["chat_turns"] == 0


def test_claude_handoff_includes_the_latest_exchanges(
    bridge: tuple[Core, TestClient], fake: FakeInference, monkeypatch: pytest.MonkeyPatch
) -> None:
    core, client = bridge
    monkeypatch.setattr("vulcan.bridge.server.HANDOFF_CHAT_TURNS", 2)
    monkeypatch.setattr("vulcan.bridge.server.HANDOFF_CHAT_CHARS", 10)
    conversations = core.memory_manager.get_conversation_memory()
    conversations.record_turn("s1", "model", "q0", "a0")
    conversations.record_turn("s1", "model", "What is a Fourier series?", "A sum of sines.")
    conversations.record_turn("s1", "model", "q2", "a2")

    message = _handoff(client, "Pick this up", include_chat=True)
    assert message["chat_turns"] == 2
    assert message["prompt"] == (
        "Pick this up\n\n---\nMy conversation so far with my local assistant, Vulcan:\n"
        "Me: What is a [...]\nVulcan: A sum of s [...]\n"
        "Me: q2\nVulcan: a2"
    )
    # Still no model call, and the hand-off isn't saved as an exchange.
    assert fake.chat_requests == []
    assert len(conversations.get_recent_turns(10)) == 3


def test_claude_handoff_include_chat_must_be_a_bool(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    message = _handoff(client, "Help", include_chat="yes")
    assert message == {
        "type": "error",
        "id": "h1",
        "message": "'include_chat' must be true or false.",
    }


def test_claude_handoff_needs_text(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    message = _handoff(client, "   ")
    assert message == {
        "type": "error",
        "id": "h1",
        "message": "claude_handoff needs a non-empty 'text'.",
    }


# --- access token ---


def _stranger(core: Core) -> TestClient:
    """A local client that doesn't have the token."""
    return TestClient(create_app(core, token=TEST_TOKEN), base_url="http://localhost")


def test_without_the_token_nothing_but_health_and_static_files_is_served(
    bridge: tuple[Core, TestClient],
) -> None:
    core, _ = bridge
    client = _stranger(core)
    assert client.get("/health").status_code == 200
    assert client.get("/static/hud.js").status_code == 200  # no secrets in the HUD's code
    page = client.get("/")
    assert page.status_code == 401 and "Locked" in page.text
    assert client.get("/status").status_code == 401
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect(WS_URL) as ws:
            ws.receive_json()
    assert refused.value.code == 1008


def test_a_wrong_token_is_refused(bridge: tuple[Core, TestClient]) -> None:
    core, _ = bridge
    client = _stranger(core)
    assert client.get("/?token=guess").status_code == 401
    client.cookies.set(COOKIE_NAME, "guess")
    assert client.get("/status").status_code == 401
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(WS_URL) as ws:
            ws.receive_json()


def test_the_startup_link_signs_the_browser_in(bridge: tuple[Core, TestClient]) -> None:
    core, _ = bridge
    client = _stranger(core)
    response = client.get(f"/?token={TEST_TOKEN}", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/"
    cookie = response.headers["set-cookie"]
    assert f"{COOKIE_NAME}={TEST_TOKEN}" in cookie
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie
    # The client now holds the cookie: the HUD, /status and the WebSocket all work.
    assert "VULCAN" in client.get("/").text
    assert client.get("/status").status_code == 200
    with client.websocket_connect(WS_URL) as ws:
        assert ws.receive_json()["type"] == "status"


def test_the_token_is_kept_across_restarts(tmp_path: Path) -> None:
    path = tmp_path / "ws" / TOKEN_FILE
    token = load_or_create_token(path)
    assert len(token) >= 32
    assert load_or_create_token(path) == token
    path.write_text("short", encoding="utf-8")  # damaged: replaced with a fresh one
    assert load_or_create_token(path) not in ("short", token)


def test_startup_url_carries_the_workspace_token(bridge: tuple[Core, TestClient]) -> None:
    core, _ = bridge
    token = load_or_create_token(Path(core.config.app.workspace_dir) / TOKEN_FILE)
    assert startup_url(core) == f"http://127.0.0.1:{core.config.bridge.port}/?token={token}"
    client = TestClient(create_app(core), base_url="http://localhost")
    assert client.get("/?" + urlsplit(startup_url(core)).query).status_code == 200


def test_chat_settings_switch_the_summary_wait_and_are_saved(
    bridge: tuple[Core, TestClient],
) -> None:
    core, client = bridge
    with client.websocket_connect(WS_URL) as ws:
        ws.receive_json()  # status
        ws.receive_json()  # history
        assert ws.receive_json()["summary_when_idle"] is True  # toolbox: waits by default
        ws.receive_json()  # workflows
        ws.send_json({"type": "chat_settings", "id": "c1", "summary_when_idle": False})
        toolbox = ws.receive_json()
        assert toolbox["type"] == "toolbox" and toolbox["summary_when_idle"] is False
        assert core.router.summary_when_idle is False
        ws.send_json({"type": "chat_settings", "id": "c2", "summary_when_idle": "no"})
        error = ws.receive_json()
        assert error["type"] == "error" and error["id"] == "c2"
    saved = (Path(core.config.app.workspace_dir) / "chat_settings.json").read_text("utf-8")
    assert '"summary_when_idle": false' in saved


def test_a_reply_waiting_on_background_work_says_so(
    bridge: tuple[Core, TestClient], fake: FakeInference
) -> None:
    core, client = bridge
    core.wait_for_background_tasks(timeout=10)
    fake.background_running = True  # type: ignore[attr-defined]
    core.router.background_label = "Reading chat history"
    with client.websocket_connect(WS_URL) as ws:
        for _ in range(4):
            ws.receive_json()  # status, history, toolbox, workflows
        _send(ws, "m1", "Hello")
        received = _read_until(ws, "reply_end", "m1")
    assert received[:2] == [
        {"type": "reply_start", "id": "m1"},
        {"type": "reply_status", "id": "m1", "text": "Reading chat history"},
    ]


# --- reminders ---


def test_reminders_over_the_bridge(bridge: tuple[Core, TestClient], fake: FakeInference) -> None:
    core, client = bridge
    assert core.reminders is not None
    shown: list[tuple[str, str]] = []
    core.reminders.desktop_notify = lambda title, body: shown.append((title, body)) is None
    with client.websocket_connect(WS_URL) as ws:
        _send(ws, "r1", "set a timer for 2 seconds for tea")
        received = _read_until(ws, "reply_end", "r1")
        text = "".join(m["text"] for m in received if m["type"] == "token")
        assert text.startswith("Timer 1 set for 2 seconds.")
        listed = [m for m in received if m["type"] == "reminders"]
        assert listed and listed[-1]["reminders"][0]["text"] == "tea"

        fired = _read_until_type(ws, "reminder", timeout=10)
        assert fired["text"] == "tea" and fired["kind"] == "timer"
        assert shown == [("Vulcan: Timer done", "tea")]

        ws.send_json(
            {
                "type": "reminder_action",
                "id": "rem-1",
                "action": "snooze",
                "reminder_id": 1,
                "minutes": 5,
            }
        )
        result = _read_until(ws, "reminder_result", "rem-1")[-1]
        assert result["text"] == "Snoozed for 5 minutes: tea."
        ws.send_json(
            {"type": "reminder_action", "id": "rem-2", "action": "cancel", "reminder_id": 2}
        )
        assert _read_until(ws, "reminder_result", "rem-2")[-1]["text"] == "Cancelled timer 2: tea."

        ws.send_json(
            {"type": "reminder_action", "id": "rem-3", "action": "explode", "reminder_id": 2}
        )
        assert _read_until(ws, "error", "rem-3")[-1]["message"].startswith("reminder_action needs")
    # A command, not chat: no model call for it, not even memory extraction.
    assert fake.chat_requests == [] and fake.extraction_requests == []


def _read_until_type(ws: Any, msg_type: str, timeout: float = 5.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        message = ws.receive_json()
        if message["type"] == msg_type:
            return message
    raise AssertionError(f"no {msg_type} message")
