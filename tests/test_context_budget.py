"""Tests for the history budget: each request carries only the newest conversation that fits."""

from pathlib import Path

import pytest

from tests.fakes import EmptyChroma, FakeInference
from vulcan.app import build_core
from vulcan.cognition.models import AssistantMessage, Message, UserMessage
from vulcan.cognition.prompt_builder import HISTORY_CHAR_BUDGET, PromptBuilder, recent_history


def _chat(*texts: str) -> list[Message]:
    """Alternating user and assistant messages."""
    return [
        UserMessage(content=t) if i % 2 == 0 else AssistantMessage(content=t)
        for i, t in enumerate(texts)
    ]


def test_short_history_is_kept_whole() -> None:
    history = _chat("hi", "hello", "how are you", "fine")
    assert recent_history(history) == history


def test_only_the_newest_messages_that_fit_are_kept() -> None:
    history = _chat("a" * 40, "b" * 40, "c" * 40, "d" * 40)
    kept = recent_history(history, budget=100, step=1)
    assert [m.content[0] for m in kept] == ["c", "d"]


def test_the_window_never_starts_with_a_reply() -> None:
    history = _chat("a" * 40, "b" * 40, "c" * 40, "d" * 40, "e" * 40)
    # 100 characters fit "d" (a reply) and "e"; the reply is dropped.
    assert [m.content[0] for m in recent_history(history, budget=100, step=1)] == ["e"]


def test_one_message_over_budget_leaves_no_history() -> None:
    assert recent_history(_chat("x" * 50), budget=10, step=1) == []


def test_the_current_input_is_always_sent() -> None:
    history = _chat("old " * 5000, "reply")
    messages = PromptBuilder().format_messages_for_provider("", history, "now")
    assert messages == [{"role": "user", "content": "now"}]


@pytest.fixture
def temp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))


@pytest.mark.usefixtures("temp_env")
def test_a_long_chat_keeps_requests_within_the_budget() -> None:
    fake = FakeInference(tokens=["x" * 500])
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    try:
        for i in range(40):
            core.router.process_input(f"message {i} " + "y" * 300)
    finally:
        core.shutdown()
    last = fake.chat_requests[-1]
    history = last.messages[:-1]
    assert sum(len(m["content"]) for m in history) <= HISTORY_CHAR_BUDGET
    assert last.messages[-1]["content"].startswith("message 39 ")
    assert history and history[0]["role"] == "user"


def test_the_window_start_stays_put_for_several_turns() -> None:
    # Ollama reuses its work on an unchanged prompt start: the oldest kept message should only
    # change every few exchanges, not every turn.
    starts = set()
    history: list[Message] = []
    for i in range(12):
        history += _chat(f"q{i} " + "y" * 96, f"a{i} " + "z" * 96)
        kept = recent_history(history, budget=1000, step=4)
        assert sum(len(m.content) for m in kept) <= 1000
        assert kept[0].content.startswith("q")  # a question, not a reply
        starts.add(kept[0].content.split()[0])
    # 24 messages, dropped 4 at a time: the start moved only a few times.
    assert len(starts) <= 5
