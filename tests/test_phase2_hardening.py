"""Regression tests for the Phase 2 hardening fixes.

Covers: memory query reaching the context pipeline, no hard-coded model names, the pending
memory queue keeping failed work, a single blocking model call per user message, and the
issues found in the first live run on Windows.
"""

import os
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from vulcan.cognition.context import ContextAssemblyPipeline, ContextPiece, IContextProvider
from vulcan.cognition.identity import IdentityProvider
from vulcan.cognition.models import DecisionType
from vulcan.cognition.planner import Planner
from vulcan.cognition.prompt_builder import PromptBuilder
from vulcan.cognition.router import CognitiveRouter
from vulcan.cognition.session import SessionManager
from vulcan.config import ModelConfig, VulcanConfig
from vulcan.core.command_bus import CommandBus
from vulcan.core.event_bus import EventBus
from vulcan.core.exceptions import ModelError
from vulcan.memory.manager import MemoryManager
from vulcan.memory.sqlite_store import SQLiteRepository
from vulcan.services.inference import (
    IInferenceProvider,
    InferenceRequest,
    InferenceResponse,
    OllamaProvider,
    ProviderCapabilities,
)


class RecordingInference(IInferenceProvider):
    """Records every generate() call; optionally fails them all."""

    def __init__(self, online: bool = True, fail: bool = False, reply: str = "[]") -> None:
        self.online = online
        self.fail = fail
        self.reply = reply
        self.requests: list[InferenceRequest] = []

    def is_online(self) -> bool:
        return self.online

    def get_version(self) -> str | None:
        return "test"

    def get_installed_models(self) -> list[Any]:
        return []

    def get_running_models(self) -> list[Any]:
        return []

    def generate(self, request: InferenceRequest) -> InferenceResponse:
        self.requests.append(request)
        if self.fail:
            raise ModelError("model went away")
        return InferenceResponse(assistant_message=self.reply)

    def stream(self, request: InferenceRequest) -> Iterator[Any]:
        _ = request
        return iter([])

    def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities()


class EmptyChroma:
    def is_available(self) -> bool:
        return False

    def get_collection(self, _name: str) -> Any:
        return None


class QueryRecordingProvider(IContextProvider):
    def __init__(self) -> None:
        self.seen_kwargs: dict[str, Any] = {}

    @property
    def name(self) -> str:
        return "query_recorder"

    def provide_context(self, session_id: str, **kwargs: Any) -> list[ContextPiece]:
        _ = session_id
        self.seen_kwargs = kwargs
        return []


@pytest.fixture
def workspace() -> Iterator[str]:
    path = tempfile.mkdtemp()
    yield path
    shutil.rmtree(path)


def _config(workspace: str) -> VulcanConfig:
    config = VulcanConfig()
    config.sqlite.db_path = os.path.join(workspace, "vulcan.db")
    config.obsidian.vault_path = os.path.join(workspace, "vault")
    return config


def _router(
    inference: IInferenceProvider,
    pipeline: ContextAssemblyPipeline | None = None,
    memory_manager: Any = None,
) -> CognitiveRouter:
    return CognitiveRouter(
        session_manager=SessionManager(default_model="test-model:1b"),
        context_pipeline=pipeline or ContextAssemblyPipeline(),
        prompt_builder=PromptBuilder(),
        inference_provider=inference,
        planner=Planner(inference),
        command_bus=CommandBus(),
        event_bus=EventBus(),
        memory_manager=memory_manager,
    )


# --- Bug 1: the user's message must reach memory retrieval ---


def test_router_passes_user_input_to_context_pipeline() -> None:
    recorder = QueryRecordingProvider()
    pipeline = ContextAssemblyPipeline()
    pipeline.register_provider(recorder)

    _router(RecordingInference(), pipeline).process_input("What do I prefer?")

    assert recorder.seen_kwargs.get("user_input") == "What do I prefer?"


# --- Bug 2: no hard-coded model names ---


def test_default_model_is_qwen3_and_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    from vulcan.config import load_config

    assert ModelConfig().default_model == "qwen3:4b-instruct-2507-q4_K_M"
    monkeypatch.setenv("VULCAN_MODEL_DEFAULT_MODEL", "qwen3:1.7b")
    assert load_config().model.default_model == "qwen3:1.7b"


def test_boolean_env_override_parses_false(monkeypatch: pytest.MonkeyPatch) -> None:
    from vulcan.config import load_config

    monkeypatch.setenv("VULCAN_MODEL_DISABLE_THINKING", "false")
    assert load_config().model.disable_thinking is False


def test_reply_uses_session_model_and_disables_thinking() -> None:
    inference = RecordingInference()
    _router(inference).process_input("hello")

    assert len(inference.requests) == 1
    assert inference.requests[0].model == "test-model:1b"
    assert inference.requests[0].think is False


def test_memory_extraction_uses_configured_model(workspace: str) -> None:
    config = _config(workspace)
    config.model.default_model = "custom-model:2b"
    inference = RecordingInference()
    manager = MemoryManager(config, inference, EventBus(), EmptyChroma())  # type: ignore[arg-type]

    manager.council.evaluate_and_process("s1", "I use Linux", "Noted.")

    assert [r.model for r in inference.requests] == ["custom-model:2b"]
    assert inference.requests[0].think is False


# --- Bug 3: failed memory work stays queued ---


def test_failed_live_extraction_is_queued(workspace: str) -> None:
    inference = RecordingInference(fail=True)
    manager = MemoryManager(_config(workspace), inference, EventBus(), EmptyChroma())  # type: ignore[arg-type]

    manager.council.evaluate_and_process("s1", "My birthday is June 3", "Got it.")

    assert len(manager.sqlite_repo.get_pending_extractions()) == 1


def test_failed_pending_extraction_is_kept(workspace: str) -> None:
    inference = RecordingInference(fail=True)
    manager = MemoryManager(_config(workspace), inference, EventBus(), EmptyChroma())  # type: ignore[arg-type]
    manager.sqlite_repo.queue_extraction("s1", "My birthday is June 3", "Got it.")

    manager.council.process_pending_queue()
    assert len(manager.sqlite_repo.get_pending_extractions()) == 1

    inference.fail = False
    manager.council.process_pending_queue()
    assert manager.sqlite_repo.get_pending_extractions() == []


# --- Bug 4: one blocking model call per message ---


def test_planner_makes_no_model_call() -> None:
    inference = RecordingInference()
    decision = Planner(inference).make_decision("Tell me about the forge")

    assert decision.decision_type == DecisionType.DIRECT_RESPONSE
    assert inference.requests == []


def test_one_model_call_before_reply_then_memory_in_background(workspace: str) -> None:
    inference = RecordingInference()
    manager = MemoryManager(_config(workspace), inference, EventBus(), EmptyChroma())  # type: ignore[arg-type]
    router = _router(inference, memory_manager=manager)

    router.process_input("My favorite editor is VS Code")
    router.wait_for_background_tasks(timeout=30)
    router.shutdown()

    # Exactly two calls total: the reply, then one extraction (no planner, no validator call).
    systems = [r.system_prompt or "" for r in inference.requests]
    assert len(systems) == 2
    assert "Memory Extractor" not in systems[0]
    assert "Memory Extractor" in systems[1]


# --- Ollama payload ---


def test_ollama_payload_think_flag() -> None:
    provider = OllamaProvider(ModelConfig())
    with_flag = provider._build_ollama_payload(InferenceRequest(model="m", think=False))
    without_flag = provider._build_ollama_payload(InferenceRequest(model="m"))

    assert with_flag["think"] is False
    assert "think" not in without_flag


def test_ollama_keeps_the_model_loaded() -> None:
    # Unloaded after Ollama's default 5 idle minutes, the next reply took 70-100 s on a CPU.
    assert OllamaProvider(ModelConfig())._build_ollama_payload(InferenceRequest(model="m"))[
        "keep_alive"
    ] == ("1h")
    config = ModelConfig()
    config.keep_alive = "-1"  # always: sent as a number, which is what Ollama takes
    assert OllamaProvider(config)._build_ollama_payload(InferenceRequest(model="m"))[
        "keep_alive"
    ] == (-1)
    config.keep_alive = ""
    assert "keep_alive" not in OllamaProvider(config)._build_ollama_payload(
        InferenceRequest(model="m")
    )


def test_ollama_generation_uses_long_timeout() -> None:
    provider = OllamaProvider(ModelConfig())
    assert isinstance(provider.generation_timeout, httpx.Timeout)
    assert provider.generation_timeout.read == 300


# --- Issues found in the first live run (Windows, real Ollama) ---


def test_default_model_is_an_instruct_build() -> None:
    # The plain qwen3:4b tag is thinking-only and times out on CPU.
    assert "instruct" in ModelConfig().default_model


def test_sqlite_connections_are_closed(workspace: str) -> None:
    repo = SQLiteRepository(os.path.join(workspace, "closed.db"))
    with repo._get_connection() as conn:
        conn.execute("SELECT 1")
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")  # closed connections refuse further use
    # On Windows an open connection would make this fail with WinError 32.
    os.remove(os.path.join(workspace, "closed.db"))


def test_pending_queue_migrates_old_databases(workspace: str) -> None:
    db = os.path.join(workspace, "old.db")
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE pending_extractions (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "session_id TEXT NOT NULL, user_input TEXT NOT NULL, "
        "assistant_response TEXT NOT NULL, timestamp REAL NOT NULL)"
    )
    conn.commit()
    conn.close()

    repo = SQLiteRepository(db)
    repo.queue_extraction("s1", "hi", "hello")
    record = repo.get_pending_extractions()[0]
    assert record["attempts"] == 0
    assert repo.record_failed_extraction(record["id"]) == 1


def test_unparseable_extraction_is_queued_not_dropped(workspace: str) -> None:
    inference = RecordingInference(reply="Let me think about this step by step...")
    manager = MemoryManager(_config(workspace), inference, EventBus(), EmptyChroma())  # type: ignore[arg-type]

    manager.council.evaluate_and_process("s1", "My cat is named Ember", "Nice name.")

    assert len(manager.sqlite_repo.get_pending_extractions()) == 1


def test_think_block_is_stripped_before_parsing(workspace: str) -> None:
    reply = '<think>The user named a cat.</think>[{"title": "Cat", "content": "The user has a cat named Ember", "category": "fact"}]'
    inference = RecordingInference(reply=reply)
    manager = MemoryManager(_config(workspace), inference, EventBus(), EmptyChroma())  # type: ignore[arg-type]

    candidates = manager.council.extractor.extract_candidates("s1", "My cat is named Ember", "")

    assert [c.content for c in candidates] == ["The user has a cat named Ember"]


def test_queue_gives_up_after_max_attempts(workspace: str) -> None:
    inference = RecordingInference(fail=True)
    manager = MemoryManager(_config(workspace), inference, EventBus(), EmptyChroma())  # type: ignore[arg-type]
    manager.sqlite_repo.queue_extraction("s1", "My birthday is June 3", "Got it.")

    for _ in range(manager.council.MAX_EXTRACTION_ATTEMPTS - 1):
        manager.council.process_pending_queue()
        assert len(manager.sqlite_repo.get_pending_extractions()) == 1

    manager.council.process_pending_queue()
    assert manager.sqlite_repo.get_pending_extractions() == []


def test_error_text_is_not_sent_to_memory_as_a_reply(workspace: str) -> None:
    class ReplyFailsThenExtractionWorks(RecordingInference):
        def generate(self, request: InferenceRequest) -> InferenceResponse:
            if "Memory Extractor" not in (request.system_prompt or ""):
                self.requests.append(request)
                raise ModelError("timed out")
            return super().generate(request)

    inference = ReplyFailsThenExtractionWorks()
    manager = MemoryManager(_config(workspace), inference, EventBus(), EmptyChroma())  # type: ignore[arg-type]
    router = _router(inference, memory_manager=manager)

    reply = router.process_input("I live in Louisville")
    router.wait_for_background_tasks(timeout=30)
    router.shutdown()

    assert reply.startswith("Error generating response")
    extraction_prompt = inference.requests[-1].messages[0]["content"]
    assert "I live in Louisville" in extraction_prompt
    assert "Error generating response" not in extraction_prompt


def test_identity_rules_forbid_claiming_saves() -> None:
    rules = " ".join(IdentityProvider(VulcanConfig()).assemble_identity().operating_rules)
    assert "Life Log" not in rules
    assert "Never claim" in rules
    assert "describe the user, not you" in rules


# --- Second live run: a generic title made a new preference overwrite the old one ---


class ScriptedExtraction(RecordingInference):
    """Returns the next scripted reply on each call."""

    def __init__(self, replies: list[str]) -> None:
        super().__init__()
        self.replies = list(replies)

    def generate(self, request: InferenceRequest) -> InferenceResponse:
        self.requests.append(request)
        return InferenceResponse(assistant_message=self.replies.pop(0))


def _fact(title: str, content: str) -> str:
    return f'[{{"title": "{title}", "content": "{content}", "category": "preference"}}]'


def test_two_preferences_with_generic_titles_are_both_kept(workspace: str) -> None:
    inference = ScriptedExtraction(
        [
            _fact("Preference", "The user's favorite programming language is Python"),
            _fact("Preference", "The user's favorite code editor is VS Code"),
        ]
    )
    manager = MemoryManager(_config(workspace), inference, EventBus(), EmptyChroma())  # type: ignore[arg-type]

    manager.council.evaluate_and_process("s1", "My favorite programming language is Python", "")
    manager.council.evaluate_and_process("s1", "My favorite code editor is VS Code", "")

    catalog = manager.sqlite_repo.list_catalog({})
    assert sorted(c["title"] for c in catalog) == [
        "Favorite code editor",
        "Favorite programming language",
    ]
    recalled = [
        r.candidate.content for r in manager.get_knowledge_memory().search("favorite", limit=5)
    ]
    assert "The user's favorite programming language is Python" in recalled
    assert "The user's favorite code editor is VS Code" in recalled


def test_repeating_a_fact_does_not_create_a_new_version(workspace: str) -> None:
    fact = _fact(
        "Favorite programming language", "The user's favorite programming language is Python"
    )
    inference = ScriptedExtraction([fact, fact.replace("Python", "Python.")])
    manager = MemoryManager(_config(workspace), inference, EventBus(), EmptyChroma())  # type: ignore[arg-type]

    manager.council.evaluate_and_process("s1", "My favorite programming language is Python", "")
    manager.council.evaluate_and_process(
        "s2", "What's my favorite programming language?", "Python."
    )

    catalog = manager.sqlite_repo.list_catalog({})
    assert len(catalog) == 1
    assert catalog[0]["version"] == 1


def test_changed_fact_with_same_title_is_an_update(workspace: str) -> None:
    inference = ScriptedExtraction(
        [
            _fact("Favorite code editor", "The user's favorite code editor is VS Code"),
            _fact("Favorite code editor", "The user's favorite code editor is Neovim"),
        ]
    )
    manager = MemoryManager(_config(workspace), inference, EventBus(), EmptyChroma())  # type: ignore[arg-type]

    manager.council.evaluate_and_process("s1", "My favorite code editor is VS Code", "")
    manager.council.evaluate_and_process("s1", "Actually, I switched to Neovim", "")

    catalog = manager.sqlite_repo.list_catalog({})
    assert len(catalog) == 1
    assert catalog[0]["version"] == 2
    recalled = [
        r.candidate.content for r in manager.get_knowledge_memory().search("editor", limit=5)
    ]
    assert recalled == ["The user's favorite code editor is Neovim"]


def test_extraction_prompt_excludes_questions() -> None:
    inference = RecordingInference()
    from vulcan.memory.pipeline import MemoryExtractor

    MemoryExtractor(inference, "m").extract_candidates("s1", "What's my favorite language?", "")
    prompt = inference.requests[0].messages[0]["content"]
    assert "A question" in prompt and "states no new facts" in prompt
