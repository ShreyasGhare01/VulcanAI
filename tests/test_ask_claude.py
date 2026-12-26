"""The claude skill: `claude -p` on the user's own plan, after approval. A fake Claude Code
program stands in for the real one."""

import json
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.fakes import EmptyChroma, FakeInference
from vulcan.app import Core, build_core
from vulcan.bridge.server import create_app
from vulcan.cognition.models import DecisionType
from vulcan.cognition.planner import PICK_UP, Planner
from vulcan.cognition.router import CLAUDE_HISTORY_CHARS
from vulcan.core.permissions import is_consequential
from vulcan.skills.claude import skill as claude
from vulcan.skills.claude.skill import AskClaudeTool, ClaudeUnavailable

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake is a POSIX script")

PLAN = {
    "loggedIn": True,
    "authMethod": "claude.ai",
    "apiProvider": "firstParty",
    "subscriptionType": "pro",
}
FAKE = """#!{python}
import json, os, sys, time
here = {here!r}
kind = "status" if sys.argv[1:3] == ["auth", "status"] else "ask"
seen = dict(args=sys.argv[1:], env=dict(os.environ), cwd=os.getcwd(), files=os.listdir("."),
            stdin=sys.stdin.read())
with open(os.path.join(here, kind + ".json"), "w") as f:
    json.dump(seen, f)
if kind == "ask" and os.path.exists(os.path.join(here, "hang")):
    time.sleep(60)
print(open(os.path.join(here, kind + ".out")).read())
"""


class FakeClaude:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.program = folder / "claude"
        self.program.write_text(FAKE.format(python=sys.executable, here=str(folder)))
        self.program.chmod(0o755)
        self.status(PLAN)
        self.result({"is_error": False, "result": "Forty-two."})

    def status(self, value: Any) -> None:
        (self.folder / "status.out").write_text(json.dumps(value))

    def result(self, value: Any) -> None:
        (self.folder / "ask.out").write_text(json.dumps(value))

    def hang(self) -> None:
        (self.folder / "hang").touch()

    @property
    def asked(self) -> dict[str, Any] | None:
        path = self.folder / "ask.json"
        return json.loads(path.read_text()) if path.exists() else None


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeClaude:
    folder = tmp_path / "bin"
    folder.mkdir()
    fake = FakeClaude(folder)
    monkeypatch.setattr(claude, "find_claude", lambda: str(fake.program))
    return fake


def _wait_for(condition: Callable[[], Any]) -> None:
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


# --- the tool ---


def test_the_question_goes_on_stdin_with_no_tools_and_no_settings(fake_claude: FakeClaude) -> None:
    assert AskClaudeTool().execute({"prompt": "Why?"}) == "Claude says:\n\nForty-two."
    asked = fake_claude.asked
    assert asked is not None
    assert asked["stdin"] == "Why?"
    assert "Why?" not in asked["args"]  # Not readable in the computer's process list.
    args = asked["args"]
    assert args[args.index("--tools") + 1] == ""
    assert args[args.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in args and "--no-session-persistence" in args
    assert "--bare" not in args  # It ignores the plan sign-in.
    # An "@/path" in the text must not attach that file.
    assert "--restricted" in args
    assert asked["env"]["CLAUDE_CODE_DISABLE_ATTACHMENTS"] == "1"
    assert asked["files"] == [] and not os.path.exists(asked["cwd"])


def test_nothing_that_bills_an_api_account_reaches_claude(
    fake_claude: FakeClaude, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "plan-token")
    AskClaudeTool().execute({"prompt": "Why?"})
    asked = fake_claude.asked
    assert asked is not None
    assert not [k for k in asked["env"] if k.startswith(claude.BILLED_ENV_PREFIXES)]
    assert asked["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "plan-token"


@pytest.mark.parametrize(
    ("status", "why"),
    [
        ({"loggedIn": False, "authMethod": "none"}, "isn't signed in"),
        ({**PLAN, "authMethod": "api_key"}, "isn't using a Claude plan"),
        ({**PLAN, "authMethod": "api_key_helper"}, "isn't using a Claude plan"),
        ({**PLAN, "authMethod": "something_new"}, "isn't using a Claude plan"),
        ({**PLAN, "subscriptionType": None}, "isn't using a Claude plan"),
        ({**PLAN, "apiProvider": "bedrock"}, "isn't using a Claude plan"),
        ("nonsense", "didn't say how it's signed in"),
    ],
)
def test_without_a_plan_sign_in_nothing_is_sent(
    fake_claude: FakeClaude, status: Any, why: str
) -> None:
    fake_claude.status(status)
    with pytest.raises(ClaudeUnavailable, match=why):
        AskClaudeTool().execute({"prompt": "Why?"})
    assert fake_claude.asked is None


def test_secrets_are_hidden_whoever_calls_the_tool(fake_claude: FakeClaude) -> None:
    AskClaudeTool().execute({"prompt": "my password is hunter2, is that good?"})
    assert fake_claude.asked is not None
    assert "hunter2" not in fake_claude.asked["stdin"]


def test_a_reached_limit_points_to_copy_and_paste(fake_claude: FakeClaude) -> None:
    fake_claude.result({"is_error": True, "subtype": "success", "result": "You've hit your limit"})
    with pytest.raises(ClaudeUnavailable, match="hit your limit.*Send to Claude"):
        AskClaudeTool().execute({"prompt": "Why?"})


def test_claude_code_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude, "find_claude", lambda: None)
    with pytest.raises(ClaudeUnavailable, match="isn't installed"):
        AskClaudeTool().execute({"prompt": "Why?"})


def test_a_slow_answer_is_stopped(fake_claude: FakeClaude) -> None:
    fake_claude.hang()
    with pytest.raises(ClaudeUnavailable, match="didn't answer within 1 seconds"):
        AskClaudeTool(timeout_seconds=1).execute({"prompt": "Why?"})


# --- the phrases ---


@pytest.mark.parametrize(
    ("said", "question", "with_chat"),
    [
        ("ask claude: why is steel hard?", "why is steel hard?", False),
        ("Vulcan, please ask Claude why steel is hard", "why steel is hard", False),
        ("ask claude about this chat: what next?", "what next?", True),
        ("ask claude about this chat", PICK_UP, True),
        ("ask claude about my chat app design", "about my chat app design", False),
        ("ask claude: line one\nline two", "line one\nline two", False),
    ],
)
def test_phrases(said: str, question: str, with_chat: bool) -> None:
    decision = Planner.instant_decision(said)
    assert decision is not None and decision.decision_type == DecisionType.EXECUTE_CAPABILITY
    assert decision.arguments == {
        "capability": "claude.ask",
        "prompt": question,
        "with_chat": with_chat,
    }


def test_phrases_that_ask_nothing() -> None:
    empty = Planner.instant_decision("ask claude")
    assert empty is not None and empty.decision_type == DecisionType.REJECT_REQUEST
    assert Planner.instant_decision("should I ask Claude about this?") is None
    assert Planner.instant_decision("ask claudette out") is None


# --- the whole way: phrase, pop-up, answer ---


@pytest.fixture
def running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Core, FakeInference, TestClient]]:
    from tests.test_bridge import TEST_TOKEN, signed_in_client

    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    model = FakeInference()
    core = build_core(inference_provider=model, chroma_service=EmptyChroma())
    yield core, model, signed_in_client(create_app(core, token=TEST_TOKEN))
    core.shutdown()


def _until(ws: Any, kind: str) -> dict[str, Any]:
    while True:
        message: dict[str, Any] = ws.receive_json()
        if message["type"] == kind:
            return message


def _say(ws: Any, text: str) -> None:
    ws.send_json({"type": "user_message", "id": "m1", "text": text})


def test_off_by_default_and_never_offered_to_the_local_model(
    running: tuple[Core, FakeInference, TestClient], fake_claude: FakeClaude
) -> None:
    core, _model, client = running
    assert is_consequential("claude.ask")
    assert not core.permissions.is_enabled("claude")
    assert [t.parameters for t in core.tools if t.name == "claude.ask"] == [None]
    with client.websocket_connect("ws://localhost/ws") as ws:
        _say(ws, "ask claude: why?")
        assert "disabled" in _until(ws, "token")["text"]
    assert fake_claude.asked is None


def test_the_pop_up_shows_exactly_what_is_sent(
    running: tuple[Core, FakeInference, TestClient], fake_claude: FakeClaude
) -> None:
    core, model, client = running
    core.permissions.set_enabled("claude", True)
    chat = core.memory_manager.get_conversation_memory()
    chat.record_turn("s1", "model", "My pin is 4821", "Noted.")
    fake_claude.result({"is_error": False, "result": "x" * 2000})
    with client.websocket_connect("ws://localhost/ws") as ws:
        _say(ws, "ask claude about this chat: what next?")
        request = _until(ws, "approval_request")
        shown = request["arguments"]["prompt"]
        assert request["arguments"] == {"prompt": shown}
        assert shown.startswith("what next?") and "Vulcan: Noted." in shown
        assert "4821" not in shown
        assert fake_claude.asked is None  # Nothing leaves before Approve.
        ws.send_json(
            {
                "type": "approval_response",
                "id": "a1",
                "request_id": request["request_id"],
                "approved": True,
            }
        )
        answer = _until(ws, "token")["text"]
        _until(ws, "reply_end")
    assert fake_claude.asked is not None and fake_claude.asked["stdin"] == shown
    assert answer == "Claude says:\n\n" + "x" * 2000
    assert model.chat_requests == []
    # The saved chat keeps the whole answer; the local model's own context only its start.
    assert chat.get_recent_turns(1)[0]["assistant_message"] == answer
    session = core.router.session_manager.get_active_session()
    assert session is not None
    assert len(session.history[-1].content) <= CLAUDE_HISTORY_CHARS + 10


def test_deny_sends_nothing(
    running: tuple[Core, FakeInference, TestClient], fake_claude: FakeClaude
) -> None:
    core, _model, client = running
    core.permissions.set_enabled("claude", True)
    with client.websocket_connect("ws://localhost/ws") as ws:
        _say(ws, "ask claude: why?")
        request_id = _until(ws, "approval_request")["request_id"]
        ws.send_json(
            {"type": "approval_response", "id": "a1", "request_id": request_id, "approved": False}
        )
        assert "You denied it" in _until(ws, "token")["text"]
    assert fake_claude.asked is None


def test_the_stop_key_cuts_the_question_off(
    running: tuple[Core, FakeInference, TestClient], fake_claude: FakeClaude
) -> None:
    core, _model, _client = running
    fake_claude.hang()
    tool = next(t for t in core.tools if t.name == "claude.ask")
    failures: list[str] = []

    def ask() -> None:
        try:
            tool.execute({"prompt": "Why?"})
        except ClaudeUnavailable as e:
            failures.append(str(e))

    thread = threading.Thread(target=ask)
    thread.start()
    _wait_for(lambda: (fake_claude.folder / "ask.json").exists())
    core.stop_tools()
    thread.join(timeout=10)
    assert failures == ["You stopped it."]
