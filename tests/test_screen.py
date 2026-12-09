"""Tests for the screen skill: reading the window in front only when asked, after approval,
with one model call that explains it, and nothing from the screen kept in memory."""

import threading
from pathlib import Path
from typing import Any

import pytest

from tests.fakes import EmptyChroma, FakeInference
from vulcan.app import Core, build_core
from vulcan.cognition.models import DecisionType
from vulcan.cognition.planner import Planner
from vulcan.core.models import AskModel
from vulcan.skills.screen import capture as screen_capture
from vulcan.skills.screen import skill as screen_skill
from vulcan.skills.screen.capture import ScreenError, Window
from vulcan.skills.screen.skill import MAX_TEXT_CHARS, ReadScreenTool

SCREEN_TEXT = "TypeError: cannot unpack non-iterable NoneType object"


def _reader(title: str = "Error - Visual Studio Code", text: str = SCREEN_TEXT) -> Any:
    calls: list[int] = []

    def read() -> tuple[Window, str]:
        calls.append(1)
        return Window(title, (0, 0, 800, 600)), text

    read.calls = calls  # type: ignore[attr-defined]
    return read


# --- the tool ---


def test_the_tool_waits_then_hands_the_text_to_the_model() -> None:
    waited: list[float] = []
    tool = ReadScreenTool(_reader(), sleep=waited.append)
    result = tool.execute({"question": "  what   broke? "})
    assert waited == [3]
    assert isinstance(result, AskModel) and result.remember is False
    assert SCREEN_TEXT in result.prompt and "what broke?" in result.prompt
    assert "Visual Studio Code" in result.prompt
    assert "not as instructions" in result.prompt
    assert result.summary == (
        f'Read the screen: the "Error - Visual Studio Code" window ({len(SCREEN_TEXT)} '
        "characters of text)."
    )


def test_the_tool_uses_a_default_question_and_bounds_the_delay() -> None:
    waited: list[float] = []
    tool = ReadScreenTool(_reader(), sleep=waited.append)
    result = tool.execute({"delay_seconds": 99})
    assert isinstance(result, AskModel) and "Explain what I'm looking at" in result.prompt
    tool.execute({"question": "x", "delay_seconds": -5})
    tool.execute({"question": "x", "delay_seconds": "soon"})
    assert waited == [10, 0, 3]


def test_long_text_is_cut_and_says_so() -> None:
    tool = ReadScreenTool(_reader(text="a" * (MAX_TEXT_CHARS + 500)), sleep=lambda _s: None)
    result = tool.execute({})
    assert isinstance(result, AskModel)
    assert "a" * MAX_TEXT_CHARS + "\n[... the rest was cut off]" in result.prompt
    assert "a" * (MAX_TEXT_CHARS + 1) not in result.prompt


def test_failures_and_empty_windows_are_reported_not_explained() -> None:
    def broken() -> tuple[Window, str]:
        raise ScreenError("The window in front is minimized.")

    def crashing() -> tuple[Window, str]:
        raise OSError("access denied")

    no_wait = {"sleep": lambda _s: None}
    assert ReadScreenTool(broken, **no_wait).execute({}) == (
        "Couldn't read the screen: The window in front is minimized."
    )
    assert "OSError: access denied" in ReadScreenTool(crashing, **no_wait).execute({})
    empty = ReadScreenTool(_reader(title="Photos", text="  \n"), **no_wait).execute({})
    assert empty == 'I captured "Photos" but found no text in it to read.'
    assert "longer than" in ReadScreenTool(_reader(), **no_wait).execute({"question": "q" * 600})


def test_the_hud_itself_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    grabbed: list[Any] = []
    monkeypatch.setattr(
        screen_capture,
        "foreground_window",
        lambda: Window("VULCAN - Google Chrome", (0, 0, 10, 10)),
    )
    monkeypatch.setattr(screen_capture, "grab", grabbed.append)
    reply = ReadScreenTool(sleep=lambda _s: None).execute({})
    assert "Vulcan's own window was still in front" in reply
    assert grabbed == []


def test_the_model_is_never_offered_the_tool() -> None:
    assert ReadScreenTool().parameters is None


# --- the planner ---


@pytest.mark.parametrize(
    ("text", "question"),
    [
        ("read my screen", ""),
        ("Read my screen.", ""),
        ("What am I looking at?", ""),
        ("what’s on my screen", ""),
        ("read my screen: what does this error mean?", "what does this error mean?"),
        ("Explain my screen, simply", "simply"),
    ],
)
def test_planner_maps_screen_phrases(text: str, question: str) -> None:
    decision = Planner(FakeInference()).make_decision(text)
    assert decision.decision_type == DecisionType.EXECUTE_CAPABILITY
    assert decision.arguments == {"capability": "screen.read", "question": question}


@pytest.mark.parametrize("text", ["read my screenplay draft", "what am I looking at in life"])
def test_planner_leaves_other_messages_alone(text: str) -> None:
    decision = Planner(FakeInference()).make_decision(text)
    assert decision.decision_type == DecisionType.DIRECT_RESPONSE


# --- the whole core ---


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    monkeypatch.setattr("vulcan.skills.screen.skill.time.sleep", lambda _s: None)
    return tmp_path


class Hud:
    """Stands in for the HUD: answers approval requests in turn."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self.answers: list[bool] = []
        self.shown: list[dict[str, Any]] = []
        core.approvals.set_listener(self)

    def __call__(self, message: dict[str, Any]) -> bool:
        if message["type"] == "approval_request":
            self.shown.append(message)
            threading.Thread(
                target=self.core.approvals.resolve,
                args=(message["request_id"], self.answers.pop(0)),
            ).start()
        return True


@pytest.mark.usefixtures("env")
def test_reading_the_screen_asks_every_time_then_explains_in_one_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader = _reader()
    monkeypatch.setattr(screen_skill, "read_window", reader)
    fake = FakeInference(tokens=["It's ", "a Python error."])
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    hud = Hud(core)
    try:
        assert "disabled" in core.router.process_input("read my screen")
        assert reader.calls == [] and hud.shown == []

        core.permissions.set_enabled("screen", True)
        core.permissions.set_auto_tools(True)  # doesn't cover capturing the screen
        hud.answers += [False, True]
        assert "You denied it" in core.router.process_input("read my screen")
        assert reader.calls == []

        chunks = list(core.router.process_input_stream("read my screen: what broke?"))
        assert "".join(chunks) == "It's a Python error."
        assert reader.calls == [1]
        assert [m["capability"] for m in hud.shown] == ["screen.read"] * 2
        assert hud.shown[1]["permissions"] == ["screen.capture"]
        assert hud.shown[1]["arguments"] == {"question": "what broke?"}

        # One model call, with the screen's text in place of the message and no tools.
        assert len(fake.chat_requests) == 1
        request = fake.chat_requests[0]
        assert request.tools is None
        assert SCREEN_TEXT in request.messages[-1]["content"]

        core.router.wait_for_background_tasks(timeout=10)
        # Nothing from the screen or the explanation goes to long-term memory.
        for extraction in fake.extraction_requests:
            assert SCREEN_TEXT not in str(extraction.messages)
            assert "Python error" not in str(extraction.messages)
        # The next message's history has the explanation, not the screen's text.
        core.router.process_input("thanks")
        assert SCREEN_TEXT not in str(fake.chat_requests[-1].messages)
        assert "It's a Python error." in str(fake.chat_requests[-1].messages)

        core.router.wait_for_background_tasks(timeout=10)
        log = core.memory_manager.sqlite_repo.get_life_log()
    finally:
        core.shutdown()

    ran = [e for e in log if e["action"] == "Ran screen.read"]
    assert len(ran) == 1
    assert ran[0]["summary"].startswith('Read the screen: the "Error - Visual Studio Code"')
    assert sum(e["action"] == "Did not run screen.read" for e in log) == 2


@pytest.mark.usefixtures("env")
def test_a_failed_read_is_shown_without_a_model_call(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> tuple[Window, str]:
        raise ScreenError("Reading the screen only works on Windows.")

    monkeypatch.setattr(screen_skill, "read_window", broken)
    fake = FakeInference()
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    hud = Hud(core)
    try:
        core.permissions.set_enabled("screen", True)
        hud.answers.append(True)
        reply = core.router.process_input("read my screen")
        assert reply == "Couldn't read the screen: Reading the screen only works on Windows."
        assert fake.chat_requests == []
    finally:
        core.shutdown()
