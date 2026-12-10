"""Tests for CognitiveRouter.process_input_stream (the streaming cognitive loop)."""

import threading
from typing import Any

import pytest

from tests.fakes import FakeInference, RecalledMemories
from vulcan.cognition.context import ContextAssemblyPipeline
from vulcan.cognition.planner import Planner
from vulcan.cognition.prompt_builder import PromptBuilder
from vulcan.cognition.router import CognitiveRouter
from vulcan.cognition.session import SessionManager
from vulcan.core.command_bus import CommandBus
from vulcan.core.event_bus import EventBus
from vulcan.core.exceptions import ModelError


class RecordingCouncil:
    """Stands in for the Memory Council; records what each turn hands to memory."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.called = threading.Event()

    def evaluate_and_process(self, **kwargs: Any) -> list[Any]:
        self.calls.append(kwargs)
        self.called.set()
        return []


class RecordingConversations:
    """Stands in for ConversationMemory; records the saved transcript."""

    def __init__(self, fail: bool = False) -> None:
        self.saved: list[tuple[str, str]] = []
        self.fail = fail

    def record_turn(
        self, _session_id: str, _active_model: str, user_message: str, assistant_message: str
    ) -> None:
        if self.fail:
            raise OSError("disk full")
        self.saved.append((user_message, assistant_message))


class RecordingMemory:
    def __init__(self, conversations: RecordingConversations | None = None) -> None:
        self.council = RecordingCouncil()
        self.conversations = conversations or RecordingConversations()

    def get_conversation_memory(self) -> RecordingConversations:
        return self.conversations


def _router(inference: FakeInference, memory: RecordingMemory | None = None) -> CognitiveRouter:
    return CognitiveRouter(
        session_manager=_session_manager(),
        context_pipeline=ContextAssemblyPipeline(),
        prompt_builder=PromptBuilder(),
        inference_provider=inference,
        planner=Planner(inference),
        command_bus=CommandBus(),
        event_bus=EventBus(),
        memory_manager=memory,
    )


def _session_manager() -> SessionManager:
    manager = SessionManager(default_model="test-model:1b")
    manager.create_session()
    return manager


def test_stream_yields_tokens_in_order_with_one_model_call() -> None:
    fake = FakeInference(tokens=["Your", " favorite", " is", " Python."])
    router = _router(fake)

    chunks = list(router.process_input_stream("What's my favorite language?"))

    assert chunks == ["Your", " favorite", " is", " Python."]
    assert len(fake.chat_requests) == 1
    assert fake.chat_requests[0].think is False
    assert fake.chat_requests[0].model == "test-model:1b"
    session = router.session_manager.get_active_session()
    assert session is not None
    assert session.history[-1].content == "Your favorite is Python."


def test_turn_metrics_count_the_memories_recalled_into_the_prompt() -> None:
    router = _router(FakeInference(tokens=["Hi."]))
    router.context_pipeline.register_provider(RecalledMemories(2))

    list(router.process_input_stream("Hello"))

    session = router.session_manager.get_active_session()
    assert session is not None
    assert session.turns[-1].metrics["memory_hits"] == 2


def test_memory_gets_the_full_reply_only_after_streaming_finishes() -> None:
    memory = RecordingMemory()
    router = _router(FakeInference(tokens=["Noted", "."]), memory)

    stream = router.process_input_stream("My favorite editor is VS Code")
    assert next(stream) == "Noted"
    assert memory.council.calls == []  # nothing handed to memory mid-reply
    assert list(stream) == ["."]

    router.wait_for_background_tasks(timeout=5)
    assert len(memory.council.calls) == 1
    call = memory.council.calls[0]
    assert call["user_input"] == "My favorite editor is VS Code"
    assert call["assistant_response"] == "Noted."


def test_model_failure_mid_stream_raises_and_keeps_error_out_of_memory() -> None:
    memory = RecordingMemory()
    router = _router(FakeInference(tokens=["Par", "tial", "!"], fail_after=2), memory)

    received: list[str] = []
    with pytest.raises(ModelError):
        for chunk in router.process_input_stream("Tell me something about my day"):
            received.append(chunk)

    assert received == ["Par", "tial"]
    router.wait_for_background_tasks(timeout=5)
    assert memory.council.calls[0]["user_input"] == "Tell me something about my day"
    assert memory.council.calls[0]["assistant_response"] == ""
    session = router.session_manager.get_active_session()
    assert session is not None
    assert session.history[-1].content.startswith("Error generating response:")


def test_offline_model_yields_status_text_without_a_model_call() -> None:
    memory = RecordingMemory()
    fake = FakeInference(online=False)
    router = _router(fake, memory)

    chunks = list(router.process_input_stream("Hello, I'm back?"))

    assert chunks == ["Local model unavailable. Please verify Ollama is running."]
    assert fake.chat_requests == []
    router.wait_for_background_tasks(timeout=5)
    assert memory.council.calls[0]["assistant_response"] == ""


def test_closing_the_stream_early_still_sends_the_message_to_memory() -> None:
    memory = RecordingMemory()
    router = _router(FakeInference(tokens=["One", " two", " three"]), memory)

    stream = router.process_input_stream("My favorite color is red")
    assert next(stream) == "One"
    stream.close()  # e.g. the client disconnected

    assert memory.council.called.wait(timeout=5)
    call = memory.council.calls[0]
    assert call["user_input"] == "My favorite color is red"
    assert call["assistant_response"] == ""  # a cut-off reply isn't extracted from


def test_process_input_still_returns_the_whole_reply() -> None:
    fake = FakeInference(tokens=["Hi", " there"])
    router = _router(fake)

    assert router.process_input("hello") == "Hi there"
    assert len(fake.chat_requests) == 1


def test_each_exchange_is_saved_to_the_transcript() -> None:
    memory = RecordingMemory()
    router = _router(FakeInference(tokens=["Hi", " there."]), memory)

    list(router.process_input_stream("Hello"))
    router.process_input("Again")

    assert memory.conversations.saved == [("Hello", "Hi there."), ("Again", "Hi there.")]


def test_status_and_error_text_are_saved_as_shown() -> None:
    memory = RecordingMemory()
    router = _router(FakeInference(online=False), memory)
    list(router.process_input_stream("Hello?"))
    assert memory.conversations.saved == [
        ("Hello?", "Local model unavailable. Please verify Ollama is running.")
    ]

    memory = RecordingMemory()
    router = _router(FakeInference(tokens=["Par", "tial"], fail_after=1), memory)
    with pytest.raises(ModelError):
        list(router.process_input_stream("Tell me"))
    assert memory.conversations.saved[0][1].startswith("Error generating response:")


def test_a_failed_save_does_not_cost_the_reply() -> None:
    memory = RecordingMemory(RecordingConversations(fail=True))
    router = _router(FakeInference(tokens=["Still", " here."]), memory)

    assert list(router.process_input_stream("Hello")) == ["Still", " here."]


def test_typed_commands_skip_memory_extraction() -> None:
    # "git status" holds nothing to remember, and its extraction call would delay the next reply.
    memory = RecordingMemory()
    fake = FakeInference()
    router = _router(fake, memory)

    list(router.process_input_stream("git status"))
    router.wait_for_background_tasks(timeout=5)

    assert memory.council.calls == []
    assert memory.conversations.saved[0][0] == "git status"  # Still saved to the chat history.
