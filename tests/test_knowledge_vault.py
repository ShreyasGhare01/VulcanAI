"""Tests for the personal Obsidian vault as a read-only knowledge source."""

import os
import stat
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.fakes import TEST_TOKEN, FakeInference, WordChroma, signed_in_client
from vulcan.app import Core, build_core
from vulcan.bridge.server import create_app
from vulcan.cognition.context import VaultKnowledgeProvider
from vulcan.core.exceptions import ConfigurationError
from vulcan.memory.knowledge_vault import (
    COLLECTION_NAME,
    MAX_CHUNK_CHARS,
    KnowledgeVault,
    chunk_note,
)


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """A small personal vault, including folders that must never be read."""
    root = tmp_path / "personal"
    _write(root, "Garden.md", "---\ntags: [home]\n---\nThe tomatoes need water every morning.")
    _write(root, "School/Physics.md", "Exam on optics and lenses next Friday.")
    _write(root, ".obsidian/workspace.md", "tomatoes secret settings")
    _write(root, ".git/notes.md", "tomatoes git data")
    _write(root, ".trash/Old.md", "tomatoes deleted note")
    _write(root, "image.png", "not a note")
    return root


def _snapshot(root: Path) -> dict[str, tuple[bytes, float]]:
    return {
        str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_indexing_and_search_never_change_the_vault(vault: Path) -> None:
    before = _snapshot(vault)
    files = [p for p in vault.rglob("*") if p.is_file()]
    # Read-only files: any attempt to write one would raise.
    for p in files:
        os.chmod(p, stat.S_IREAD)
    try:
        kv = KnowledgeVault(str(vault), WordChroma())
        assert kv.build_index() == 2
        assert kv.search("tomatoes water")
    finally:
        for p in files:
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
    assert _snapshot(vault) == before


def test_hidden_folders_and_other_files_are_skipped(vault: Path) -> None:
    chroma = WordChroma()
    KnowledgeVault(str(vault), chroma).build_index()
    paths = {m["path"] for m in chroma.collections[COLLECTION_NAME].get()["metadatas"]}
    assert paths == {"Garden.md", "School/Physics.md"}


def test_frontmatter_is_not_indexed(vault: Path) -> None:
    chroma = WordChroma()
    KnowledgeVault(str(vault), chroma).build_index()
    docs = [doc for doc, _ in chroma.collections[COLLECTION_NAME].items.values()]
    assert not any("tags" in doc for doc in docs)


def test_search_caps_results_and_drops_irrelevant_chunks(tmp_path: Path) -> None:
    root = tmp_path / "personal"
    for i in range(6):
        _write(root, f"Trip {i}.md", f"Packing list for the hiking trip, day {i}.")
    _write(root, "Recipes.md", "Pancakes with maple syrup.")
    kv = KnowledgeVault(str(root), WordChroma())
    kv.build_index()

    hits = kv.search("hiking trip packing")
    assert len(hits) == 3
    assert all(h.title.startswith("Trip") for h in hits)
    assert kv.search("quantum chromodynamics") == []
    assert kv.search("   ") == []


def test_provider_adds_nothing_when_nothing_is_relevant(vault: Path) -> None:
    kv = KnowledgeVault(str(vault), WordChroma())
    kv.build_index()
    provider = VaultKnowledgeProvider(kv)
    assert provider.provide_context("s1", user_input="what is the capital of peru") == []
    pieces = provider.provide_context("s1", user_input="optics exam on friday")
    assert [p.type for p in pieces] == ["vault_note"]
    assert pieces[0].metadata["path"] == "School/Physics.md"
    assert "optics" in pieces[0].content


def test_changed_and_deleted_notes_are_picked_up_on_restart(vault: Path) -> None:
    chroma = WordChroma()
    KnowledgeVault(str(vault), chroma).build_index()

    _write(vault, "Garden.md", "The roses need pruning in spring.")
    os.utime(vault / "Garden.md", (1, 1))  # a different modified time
    (vault / "School" / "Physics.md").unlink()

    restarted = KnowledgeVault(str(vault), chroma)
    assert restarted.build_index() == 1
    assert restarted.search("roses pruning")[0].path == "Garden.md"
    assert restarted.search("tomatoes water") == []
    assert restarted.search("optics exam") == []
    # Unchanged notes aren't re-embedded on the next restart.
    assert KnowledgeVault(str(vault), chroma).build_index() == 0


def test_a_running_server_picks_up_edited_and_new_notes(vault: Path) -> None:
    knowledge = KnowledgeVault(str(vault), WordChroma())
    knowledge.start_indexing(refresh_seconds=0.05)
    try:
        knowledge.wait_for_index(timeout=10)
        assert knowledge.search("roses pruning") == []

        _write(vault, "Garden.md", "The roses need pruning in spring.")
        os.utime(vault / "Garden.md", (1, 1))  # a different modified time
        _write(vault, "Music.md", "Guitar practice scales daily.")

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not knowledge.search("guitar scales"):
            time.sleep(0.05)
        assert knowledge.search("guitar scales")[0].path == "Music.md"
        assert knowledge.search("roses pruning")[0].path == "Garden.md"
        assert knowledge.search("tomatoes water") == []
    finally:
        knowledge.stop()
    assert knowledge._thread is not None and not knowledge._thread.is_alive()


def test_stop_ends_background_indexing_promptly(vault: Path) -> None:
    knowledge = KnowledgeVault(str(vault), WordChroma())
    knowledge.start_indexing(refresh_seconds=3600)
    knowledge.wait_for_index(timeout=10)
    started = time.monotonic()
    knowledge.stop()
    assert time.monotonic() - started < 2
    assert knowledge._thread is not None and not knowledge._thread.is_alive()


def test_chunks_are_short() -> None:
    text = "\n\n".join(["word " * 30] * 10 + ["x" * (MAX_CHUNK_CHARS * 2 + 10)])
    chunks = chunk_note(text)
    assert len(chunks) > 3
    assert all(0 < len(c) <= MAX_CHUNK_CHARS for c in chunks)


# --- composition and the reply metric ---


@pytest.fixture
def temp_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Points every memory store at a temp folder so the real one is never touched."""
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    return tmp_path


def _build(chroma: Any = None) -> Core:
    return build_core(inference_provider=FakeInference(), chroma_service=chroma or WordChroma())


def test_feature_is_off_when_unset(temp_memory: Path) -> None:
    _ = temp_memory
    chroma = WordChroma()
    core = _build(chroma)
    try:
        assert core.knowledge_vault is None
        assert "knowledge_vault" not in core.router.context_pipeline.list_providers()
        core.router.process_input("tomatoes")
        session = core.router.session_manager.get_active_session()
        assert session is not None
        assert session.turns[-1].metrics["vault_notes"] == 0
        assert COLLECTION_NAME not in chroma.collections
    finally:
        core.shutdown()


def test_feature_is_off_when_the_folder_is_missing(
    temp_memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VULCAN_KNOWLEDGE_VAULT_PATH", str(temp_memory / "nowhere"))
    core = _build()
    try:
        assert core.knowledge_vault is None
    finally:
        core.shutdown()


def test_vault_that_vulcan_writes_into_is_refused(
    temp_memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Vulcan's search index (Chroma) inside the personal vault: the feature stays off.
    notes = temp_memory / "notes"
    notes.mkdir()
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(notes / "chroma"))
    monkeypatch.setenv("VULCAN_KNOWLEDGE_VAULT_PATH", str(notes))
    core = _build()
    try:
        assert core.knowledge_vault is None
    finally:
        core.shutdown()


def test_vulcan_wont_start_with_its_own_vault_in_the_personal_vault(
    temp_memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Vulcan's own memory vault is inside temp_memory: it would write into the personal vault.
    monkeypatch.setenv("VULCAN_KNOWLEDGE_VAULT_PATH", str(temp_memory))
    with pytest.raises(ConfigurationError):
        _build()


@pytest.fixture
def vault_bridge(
    temp_memory: Path, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Core, TestClient]]:
    _ = temp_memory
    monkeypatch.setenv("VULCAN_KNOWLEDGE_VAULT_PATH", str(vault))
    core = _build()
    assert core.knowledge_vault is not None
    core.knowledge_vault.wait_for_index(timeout=10)
    yield core, signed_in_client(create_app(core, token=TEST_TOKEN))
    core.shutdown()


def _reply_end(ws: Any, msg_id: str, text: str) -> dict[str, Any]:
    ws.send_json({"type": "user_message", "id": msg_id, "text": text})
    while True:
        msg: dict[str, Any] = ws.receive_json()
        if msg.get("type") == "reply_end" and msg.get("id") == msg_id:
            return msg


def test_reply_end_reports_vault_notes(vault_bridge: tuple[Core, TestClient]) -> None:
    core, client = vault_bridge
    with client.websocket_connect("ws://localhost/ws") as ws:
        ws.receive_json()  # status
        ws.receive_json()  # history
        assert _reply_end(ws, "m1", "Hello")["metrics"]["vault_notes"] == 0
        assert _reply_end(ws, "m2", "optics exam on friday")["metrics"]["vault_notes"] == 1

    fake = core.inference_provider
    assert isinstance(fake, FakeInference)
    # Still one model call per message, and the note reached the prompt.
    assert len(fake.chat_requests) == 2
    assert "optics and lenses" in fake.chat_requests[-1].messages[-1]["content"]
    assert "optics and lenses" not in str(fake.chat_requests[0].messages)
    # The system prompt stays the same, so Ollama can reuse its work on it.
    assert fake.chat_requests[0].system_prompt == fake.chat_requests[-1].system_prompt
