"""Tests for memory consolidation (the rolling conversation summary), the memory search numbers
in /status, and the vault writer skill."""

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tests.fakes import (
    TEST_TOKEN,
    EmptyChroma,
    FakeInference,
    WordChroma,
    WordCollection,
    signed_in_client,
)
from vulcan.app import Core, build_core
from vulcan.bridge.server import create_app, get_status
from vulcan.cognition import router as router_module
from vulcan.cognition.context import ConversationSummaryProvider
from vulcan.cognition.models import DecisionType
from vulcan.cognition.planner import Planner
from vulcan.core.exceptions import ModelError
from vulcan.memory.sqlite_store import SQLiteRepository
from vulcan.memory.summaries import SUMMARY_BATCH_TURNS, ConversationSummarizer
from vulcan.skills.vaultwriter.skill import AppendNoteTool

# --- the summarizer ---


class Notes:
    """Stands in for reflection memory."""

    def __init__(self) -> None:
        self.stored: dict[str, Any] = {}

    def store(self, key: str, value: Any) -> None:
        self.stored[key] = value


def _repo(tmp_path: Path, turns: int) -> SQLiteRepository:
    repo = SQLiteRepository(str(tmp_path / "v.db"))
    repo.store_conversation("s1", "m")
    for i in range(turns):
        repo.add_turn("s1", f"question {i}", f"answer {i}")
    return repo


def test_no_summary_until_enough_turns_are_saved(tmp_path: Path) -> None:
    fake = FakeInference()
    summarizer = ConversationSummarizer(_repo(tmp_path, SUMMARY_BATCH_TURNS - 1), fake, "m")
    assert summarizer.summarize_if_due() is False
    assert fake.summary_requests == [] and summarizer.latest_summary() is None


def test_a_summary_folds_in_the_newest_turns(tmp_path: Path) -> None:
    repo = _repo(tmp_path, SUMMARY_BATCH_TURNS)
    fake = FakeInference()
    notes = Notes()
    summarizer = ConversationSummarizer(repo, fake, "m", reflection_memory=notes)

    assert summarizer.summarize_if_due() is True
    assert summarizer.latest_summary() == fake.summary
    assert notes.stored == {"Conversation summary": fake.summary}
    request = fake.summary_requests[0]
    assert request.think is False and request.model == "m"
    prompt = request.messages[0]["content"]
    assert "(none yet)" in prompt and "User: question 0" in prompt and "answer 9" in prompt

    # Nothing new: no second model call. Ten more turns: the next summary builds on this one.
    assert summarizer.summarize_if_due() is False
    for i in range(SUMMARY_BATCH_TURNS):
        repo.add_turn("s1", f"later {i}", "ok")
    fake.summary = "- Newer summary."
    assert summarizer.summarize_if_due() is True
    assert fake.summary in summarizer.latest_summary()  # type: ignore[operator]
    assert "- The user is forging a blade." in fake.summary_requests[1].messages[0]["content"]


def test_an_old_backlog_is_skipped_not_worked_through(tmp_path: Path) -> None:
    repo = _repo(tmp_path, SUMMARY_BATCH_TURNS * 3)
    fake = FakeInference()
    summarizer = ConversationSummarizer(repo, fake, "m")
    assert summarizer.summarize_if_due() is True
    assert summarizer.summarize_if_due() is False  # one model call, not three
    prompt = fake.summary_requests[0].messages[0]["content"]
    assert "question 29" in prompt and "question 0\n" not in prompt


def test_a_failed_summary_is_retried_later(tmp_path: Path) -> None:
    class Broken(FakeInference):
        def generate(self, _request: Any) -> Any:
            raise ModelError("model went away")

    repo = _repo(tmp_path, SUMMARY_BATCH_TURNS)
    assert ConversationSummarizer(repo, Broken(), "m").summarize_if_due() is False
    assert ConversationSummarizer(repo, FakeInference(), "m").summarize_if_due() is True
    offline = FakeInference(online=False)
    repo.add_turn("s1", "x", "y")
    assert ConversationSummarizer(repo, offline, "m").summarize_if_due() is False


def test_the_summary_goes_into_the_prompt(tmp_path: Path) -> None:
    repo = _repo(tmp_path, SUMMARY_BATCH_TURNS)
    summarizer = ConversationSummarizer(repo, FakeInference(), "m")
    provider = ConversationSummaryProvider(summarizer)
    assert provider.provide_context("s1") == []
    summarizer.summarize_if_due()
    [piece] = provider.provide_context("s1")
    assert piece.type == "conversation_summary"
    assert piece.content.endswith("- The user is forging a blade.")


# --- the whole core ---


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "memvault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    vault = tmp_path / "vault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / "Inbox.md").write_text("# Inbox\n\n- buy ore\n", encoding="utf-8")
    monkeypatch.setenv("VULCAN_KNOWLEDGE_VAULT_PATH", str(vault))
    return vault


def test_core_summarizes_in_the_background_and_uses_it_after_a_restart(env: Path) -> None:
    _ = env
    fake = FakeInference(tokens=["Sure."])
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    core.router.summary_when_idle = False  # summarize right after the reply, not after a pause
    try:
        for i in range(SUMMARY_BATCH_TURNS):
            core.router.process_input(f"message {i}")
        core.wait_for_background_tasks(timeout=10)
        assert len(fake.summary_requests) == 1
        assert len(fake.chat_requests) == SUMMARY_BATCH_TURNS  # still one call per message
        assert get_status(core)["summary_updated"] is not None
        actions = [e["action"] for e in core.memory_manager.sqlite_repo.get_life_log(limit=50)]
        assert "Updated the conversation summary" in actions
    finally:
        core.shutdown()

    restarted_fake = FakeInference(tokens=["Welcome back."])
    core = build_core(inference_provider=restarted_fake, chroma_service=EmptyChroma())
    try:
        core.router.process_input("where were we?")
        assert "- The user is forging a blade." in (
            restarted_fake.chat_requests[0].system_prompt or ""
        )
    finally:
        core.shutdown()


def test_status_counts_the_search_index(env: Path) -> None:
    _ = env
    chroma = WordChroma()
    core = build_core(inference_provider=FakeInference(), chroma_service=chroma)
    try:
        assert core.knowledge_vault is not None
        core.knowledge_vault.stop()
        chroma.collections.setdefault("vulcan_memories", WordCollection()).add(
            ["a", "b"], ["x", "y"], [{}, {}]
        )
        status = get_status(core)
        assert status["memory_vectors"] == 2
        assert isinstance(status["vault_chunks"], int)
    finally:
        core.shutdown()


# --- the vault writer ---


def test_append_adds_to_the_end_and_checks_it(tmp_path: Path) -> None:
    (tmp_path / "Inbox.md").write_text("# Inbox\n- buy ore", encoding="utf-8")
    tool = AppendNoteTool(str(tmp_path))
    assert tool.execute({"note": "Inbox", "text": "- call the smith"}) == (
        "Added 16 characters to Inbox.md (checked)."
    )
    assert (tmp_path / "Inbox.md").read_text(encoding="utf-8") == (
        "# Inbox\n- buy ore\n\n- call the smith\n"
    )
    assert tool.execute({"note": "Projects/New.md", "text": "first"}).startswith(
        "Created Projects/New.md"
    )
    assert (tmp_path / "Projects" / "New.md").read_text(encoding="utf-8") == "first\n"
    assert [p.name for p in tmp_path.rglob("*vulcan-tmp")] == []  # no temporary files left


@pytest.mark.parametrize(
    ("note", "expected"),
    [
        ("../outside.md", "outside the vault"),
        (".obsidian/app.md", "hidden folder"),
        ("Projects", "is a folder"),
    ],
)
def test_append_refuses_bad_notes(tmp_path: Path, note: str, expected: str) -> None:
    (tmp_path / "Projects.md").mkdir()
    assert expected in AppendNoteTool(str(tmp_path)).execute({"note": note, "text": "x"})


def test_append_refuses_empty_or_long_text_and_needs_the_vault(tmp_path: Path) -> None:
    tool = AppendNoteTool(str(tmp_path))
    assert "nothing to add" in tool.execute({"note": "a.md", "text": "  "})
    assert "limit" in tool.execute({"note": "a.md", "text": "x" * 6000})
    assert "VULCAN_KNOWLEDGE_VAULT_PATH" in AppendNoteTool(None).execute({"note": "a", "text": "x"})


def test_append_does_not_write_over_a_note_that_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    note = tmp_path / "Inbox.md"
    note.write_text("original\n", encoding="utf-8")
    real_write = Path.write_bytes

    def write_then_edit(self: Path, data: bytes) -> int:
        written = real_write(self, data)
        if self.name.endswith(".vulcan-tmp"):
            note.write_text("edited in Obsidian meanwhile\n", encoding="utf-8")
        return written

    monkeypatch.setattr(Path, "write_bytes", write_then_edit)
    reply = AppendNoteTool(str(tmp_path)).execute({"note": "Inbox.md", "text": "new"})
    assert reply.startswith("Not written: Inbox.md changed")
    assert note.read_text(encoding="utf-8") == "edited in Obsidian meanwhile\n"


def test_planner_maps_add_to_note() -> None:
    planner = Planner(FakeInference())
    decision = planner.make_decision("add to note Inbox.md: call the smith")
    assert decision.arguments == {
        "capability": "vault.append",
        "note": "Inbox.md",
        "text": "call the smith",
    }
    assert planner.make_decision("add to note Inbox.md").decision_type == (
        DecisionType.REJECT_REQUEST
    )


def _answer_approvals(core: Core, answers: list[bool], shown: list[dict[str, Any]]) -> None:
    def hud(message: dict[str, Any]) -> bool:
        if message["type"] == "approval_request":
            shown.append(message["arguments"])
            threading.Thread(
                target=core.approvals.resolve, args=(message["request_id"], answers.pop(0))
            ).start()
        return True

    core.approvals.set_listener(hud)


def test_core_writes_to_the_vault_only_when_approved(env: Path) -> None:
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    answers: list[bool] = []
    shown: list[dict[str, Any]] = []
    _answer_approvals(core, answers, shown)
    try:
        assert "disabled" in core.router.process_input("add to note Inbox.md: - call the smith")
        core.permissions.set_enabled("vaultwriter", True)
        core.permissions.set_auto_tools(True)  # doesn't cover writing
        answers += [False, True]
        assert "You denied it" in core.router.process_input(
            "add to note Inbox.md: - call the smith"
        )
        assert "smith" not in (env / "Inbox.md").read_text(encoding="utf-8")
        reply = core.router.process_input("add to note Inbox.md: - call the smith")
        assert reply == "Added 16 characters to Inbox.md (checked)."
        assert (env / "Inbox.md").read_text(encoding="utf-8").endswith("- call the smith\n")
        assert shown == [{"note": "Inbox.md", "text": "- call the smith"}] * 2
    finally:
        core.shutdown()


def test_bridge_status_has_the_new_memory_fields(env: Path) -> None:
    _ = env
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    try:
        status = signed_in_client(create_app(core, token=TEST_TOKEN)).get("/status").json()
        assert status["memory_vectors"] is None  # Chroma isn't available in this core
        assert status["summary_updated"] is None
    finally:
        core.shutdown()


def test_core_summarizes_once_chat_has_paused(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = env
    monkeypatch.setattr(router_module, "SUMMARY_QUIET_SECONDS", 0.3)
    fake = FakeInference(tokens=["Sure."])
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    try:
        assert core.router.summary_when_idle is True  # the default
        for i in range(SUMMARY_BATCH_TURNS):
            core.router.process_input(f"message {i}")
        core.wait_for_background_tasks(timeout=10)
        assert fake.summary_requests == []  # not while chatting
        deadline = time.monotonic() + 5
        while not fake.summary_requests and time.monotonic() < deadline:
            time.sleep(0.05)
        core.wait_for_background_tasks(timeout=10)
        assert len(fake.summary_requests) == 1
        assert get_status(core)["summary_updated"] is not None
    finally:
        core.shutdown()
