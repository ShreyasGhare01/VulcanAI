"""Tests for the speed pass: replies never wait long behind memory work, the model reads the
system prompt at startup, and prompts stay the same where Ollama can reuse its work."""

import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.fakes import FakeInference
from tests.test_streaming import RecordingMemory, _router
from vulcan.app import load_chat_settings, save_chat_settings
from vulcan.cognition import router as router_module
from vulcan.cognition.context import ConversationSummaryProvider
from vulcan.cognition.router import SUMMARY_LABEL, may_state_facts
from vulcan.config import ModelConfig
from vulcan.core.exceptions import ModelInterrupted
from vulcan.core.models import AskModel
from vulcan.services.inference import (
    InferenceMetrics,
    InferenceRequest,
    InferenceStreamChunk,
    OllamaProvider,
)
from vulcan.skills.screen.capture import Window
from vulcan.skills.screen.skill import MAX_ANSWER_TOKENS, ReadScreenTool


@pytest.mark.parametrize(
    "text",
    [
        "My name is Shreyas.",
        "I live in Pune",
        "I'm a student",
        "remember the gym is at 6",
        "we moved",
        "Call me Shrey",
    ],
)
def test_messages_about_the_user_go_to_memory_extraction(text: str) -> None:
    assert may_state_facts(text)


@pytest.mark.parametrize(
    "text", ["What's the capital of Australia?", "Tell me a joke.", "17 times 23?", "Thanks!"]
)
def test_messages_with_nothing_about_the_user_skip_extraction(text: str) -> None:
    assert not may_state_facts(text)


def test_a_question_gets_no_extraction_call_but_a_fact_does() -> None:
    memory = RecordingMemory()
    router = _router(FakeInference(), memory)
    list(router.process_input_stream("What's the capital of Australia?"))
    list(router.process_input_stream("I live in Pune."))
    router.wait_for_background_tasks(timeout=5)
    assert [c["user_input"] for c in memory.council.calls] == ["I live in Pune."]


def test_interrupted_background_work_runs_again_after_the_reply() -> None:
    router = _router(FakeInference())
    attempts: list[int] = []

    def work() -> str:
        attempts.append(1)
        if len(attempts) == 1:
            raise ModelInterrupted("a reply came in")
        return "done"

    assert router._when_chat_idle(work) == "done"
    assert len(attempts) == 2


class _ScriptedOllama(OllamaProvider):
    """OllamaProvider with stream() replaced by scripted chunks; records whether the stream
    was closed (closing it is what makes Ollama stop)."""

    def __init__(self, on_first_word: Callable[[], None] = lambda: None) -> None:
        super().__init__(ModelConfig())
        self.closed = False
        self.on_first_word = on_first_word

    def stream(self, request: InferenceRequest) -> Iterator[InferenceStreamChunk]:
        del request
        try:
            for word in ["[", "]"]:
                yield InferenceStreamChunk(content=word)
                self.on_first_word()
                time.sleep(0.3)  # the model is slow: the watcher has time to notice
            yield InferenceStreamChunk(
                content="", finish_reason="stop", metrics=InferenceMetrics(prompt_tokens=7)
            )
        finally:
            self.closed = True


def _background_request() -> InferenceRequest:
    return InferenceRequest(model="m", messages=[], metadata={"background": True})


def test_background_requests_stop_when_a_reply_is_waiting() -> None:
    reply = threading.Event()
    provider = _ScriptedOllama(on_first_word=reply.set)
    provider.chat_waiting = reply.is_set
    with pytest.raises(ModelInterrupted):
        provider.generate(_background_request())
    assert provider.closed


def test_background_requests_finish_when_no_reply_is_waiting() -> None:
    provider = _ScriptedOllama()
    provider.chat_waiting = lambda: False
    response = provider.generate(_background_request())
    assert response.assistant_message == "[]"
    assert response.metrics.prompt_tokens == 7


def test_warm_up_sends_the_system_prompt_and_tools_of_the_first_reply() -> None:
    fake = FakeInference()
    router = _router(fake)
    router.warm_up()
    list(router.process_input_stream("Hello there"))
    warm, chat = fake.chat_requests
    assert warm.system_prompt == chat.system_prompt
    assert warm.tools == chat.tools
    assert warm.max_tokens == 1
    assert warm.metadata.get("background") is True


class _Summaries:
    def __init__(self) -> None:
        self.summary: str | None = None

    def latest_summary(self) -> str | None:
        return self.summary


def test_the_summary_stays_the_same_for_the_rest_of_a_session() -> None:
    summaries = _Summaries()
    provider = ConversationSummaryProvider(summaries)
    summaries.summary = "first"
    assert "first" in provider.provide_context("s1")[0].content
    summaries.summary = "second"
    assert "first" in provider.provide_context("s1")[0].content
    assert "second" in provider.provide_context("s2")[0].content


def test_screen_answers_have_a_length_limit() -> None:
    tool = ReadScreenTool(
        reader=lambda: (Window("Notes", (0, 0, 9, 9)), "hello"), sleep=lambda _: None
    )
    result: Any = tool.execute({})
    assert isinstance(result, AskModel)
    assert result.max_tokens == MAX_ANSWER_TOKENS


# --- the conversation summary waits for a pause (HUD Settings > Chat summary) ---


def test_the_summary_runs_right_after_the_reply_when_it_does_not_wait() -> None:
    router = _router(FakeInference())
    ran: list[str] = []
    router.summary_when_idle = False
    router._queue_summary(lambda: ran.append("summary"))
    router.wait_for_background_tasks(timeout=5)
    assert ran == ["summary"]


def test_the_summary_waits_for_a_pause_and_a_new_reply_restarts_the_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(router_module, "SUMMARY_QUIET_SECONDS", 0.3)
    router = _router(FakeInference())
    router.summary_when_idle = True
    ran: list[str] = []
    router._queue_summary(lambda: ran.append("first"))
    time.sleep(0.1)
    router._queue_summary(lambda: ran.append("second"))  # another reply: wait again
    time.sleep(0.15)
    assert ran == []  # 0.25 s after the first reply, 0.15 s after the second
    time.sleep(0.4)
    router.wait_for_background_tasks(timeout=5)
    assert ran == ["second"]
    router.shutdown()


def test_shutdown_cancels_a_summary_waiting_for_a_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(router_module, "SUMMARY_QUIET_SECONDS", 0.2)
    router = _router(FakeInference())
    router.summary_when_idle = True
    ran: list[str] = []
    router._queue_summary(lambda: ran.append("summary"))
    router.shutdown()
    time.sleep(0.4)
    assert ran == []


def test_a_reply_knows_what_background_work_it_waits_for() -> None:
    inference = FakeInference()
    router = _router(inference)
    assert router.waiting_on() is None
    seen: list[str | None] = []

    def summary() -> None:
        inference.background_running = True  # type: ignore[attr-defined]
        seen.append(router.waiting_on())
        inference.background_running = False  # type: ignore[attr-defined]

    router._when_chat_idle(summary, SUMMARY_LABEL)
    assert seen == ["Reading chat history"]
    assert router.waiting_on() is None


def test_chat_settings_default_to_waiting_and_are_saved(tmp_path: Path) -> None:
    assert load_chat_settings(str(tmp_path)) == {"summary_when_idle": True}
    save_chat_settings(str(tmp_path), {"summary_when_idle": False})
    assert load_chat_settings(str(tmp_path)) == {"summary_when_idle": False}
    (tmp_path / "chat_settings.json").write_text("not json", encoding="utf-8")
    assert load_chat_settings(str(tmp_path)) == {"summary_when_idle": True}
