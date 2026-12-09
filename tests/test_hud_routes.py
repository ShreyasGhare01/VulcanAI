"""Tests for the HUD's read-only endpoints (vulcan/bridge/hud_routes.py) and new conversations."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.fakes import FakeInference
from tests.test_bridge import WS_URL, _read_until, _send, _start
from vulcan.app import Core
from vulcan.bridge.server import COOKIE_NAME


@pytest.fixture
def bridge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Core, TestClient]]:
    """A bridge on a fake model, with every memory store in a temp folder."""
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    core, client = _start(FakeInference(tokens=["Your", " favorite", " is", " Python."]))
    yield core, client
    core.shutdown()


PATHS = [
    "/hud/life_log",
    "/hud/memories",
    "/hud/memories/nope",
    "/hud/conversations",
    "/hud/conversations/nope",
    "/hud/agents",
    "/hud/system",
]


@pytest.mark.parametrize("path", PATHS)
def test_hud_endpoints_need_the_access_cookie(bridge: tuple[Core, TestClient], path: str) -> None:
    _, client = bridge
    client.cookies.delete(COOKIE_NAME)
    assert client.get(path).status_code == 401


@pytest.mark.parametrize("path", PATHS)
def test_hud_endpoints_refuse_another_origin(bridge: tuple[Core, TestClient], path: str) -> None:
    _, client = bridge
    assert client.get(path, headers={"origin": "https://attacker.example"}).status_code == 403


def test_hud_endpoints_need_a_local_host_header(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    assert client.get("/hud/system", headers={"host": "attacker.example"}).status_code == 400


def test_life_log_has_subsystem_and_summary(bridge: tuple[Core, TestClient]) -> None:
    core, client = bridge
    core.router.process_input("read file plan.txt")  # refused: the skill is disabled
    core.router.wait_for_background_tasks(timeout=10)
    entries = client.get("/hud/life_log").json()["entries"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["action"] == "Did not run filesystem.read"
    assert entry["result"] == "refused"
    assert entry["subsystem"]
    assert entry["summary"]
    assert isinstance(entry["metadata"], dict)
    assert client.get("/hud/life_log?limit=abc").status_code == 200


def test_conversations_list_saved_chats_and_the_current_one(
    bridge: tuple[Core, TestClient],
) -> None:
    core, client = bridge
    core.router.process_input("hello there")
    core.router.wait_for_background_tasks(timeout=10)
    body = client.get("/hud/conversations").json()
    assert len(body["conversations"]) == 1
    convo = body["conversations"][0]
    assert convo["session_id"] == body["current"]
    assert convo["turns"] == 1
    assert convo["first_message"] == "hello there"
    turns = client.get(f"/hud/conversations/{convo['session_id']}").json()["turns"]
    assert [t["user"] for t in turns] == ["hello there"]
    assert client.get("/hud/conversations/unknown").json() == {"turns": []}
    assert len(client.get("/hud/conversations?q=THERE").json()["conversations"]) == 1
    assert client.get("/hud/conversations?q=nowhere").json()["conversations"] == []
    assert client.get("/hud/conversations?q=50%_").json()["conversations"] == []


def test_new_conversation_switches_session_after_the_reply_in_progress(
    bridge: tuple[Core, TestClient],
) -> None:
    core, client = bridge
    before = core.router.session_manager.get_active_session()
    assert before is not None
    with client.websocket_connect(WS_URL) as ws:
        _send(ws, "1", "first")
        ws.send_json({"type": "new_conversation", "id": "n1"})
        received: list[dict[str, Any]] = _read_until(ws, "conversation_started", "n1")
        types = [m["type"] for m in received if m.get("id") in ("1", "n1")]
        # Queued like a message: the reply already asked for finishes first.
        assert types.index("reply_end") < types.index("conversation_started")
        started = received[-1]["session_id"]
        _send(ws, "2", "second")
        _read_until(ws, "reply_end", "2")
    after = core.router.session_manager.get_active_session()
    assert after is not None
    assert after.session_id == started != before.session_id
    assert [m.content for m in after.history if m.role == "user"] == ["second"]


def test_memories_list_and_detail(bridge: tuple[Core, TestClient]) -> None:
    core, client = bridge
    assert client.get("/hud/memories").json() == {"memories": []}
    core.memory_manager.knowledge_memory.store("Favourite editor", "Shreyas uses VS Code.")
    memories = client.get("/hud/memories").json()["memories"]
    assert len(memories) == 1
    assert memories[0]["title"] == "Favourite editor"
    detail = client.get(f"/hud/memories/{memories[0]['uuid']}").json()
    assert "VS Code" in detail["text"]
    assert client.get("/hud/memories/unknown").status_code == 404


def test_agents_lists_the_personas(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    agents = {a["name"]: a for a in client.get("/hud/agents").json()["agents"]}
    assert {"coder", "researcher", "tester", "writer"} <= set(agents)
    assert agents["coder"]["title"] == "Coder"
    assert "filesystem.read" in agents["coder"]["capabilities"]


def test_system_reports_config_and_no_token(bridge: tuple[Core, TestClient]) -> None:
    core, client = bridge
    response = client.get("/hud/system")
    body = response.json()
    assert body["model"]["name"] == core.config.model.default_model
    assert body["voice"]["wake_word"] == core.config.voice.wake_word
    assert "available" in body["resources"]
    assert "test-token" not in response.text
