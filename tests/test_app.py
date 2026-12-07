"""Tests for the shared core composition (vulcan/app.py) and the PySide6 entry point using it."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from tests.fakes import EmptyChroma, FakeInference
from vulcan.app import Core, build_core


@pytest.fixture
def temp_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Points every memory store at a temp folder so the real one is never touched."""
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    return tmp_path


def test_build_core_wires_the_cognitive_loop(temp_memory: Path) -> None:
    fake = FakeInference(tokens=["Hi", " there"])
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    try:
        assert core.config.sqlite.db_path == str(temp_memory / "vulcan.db")
        assert core.router.inference_provider is fake
        assert core.router.memory_manager is core.memory_manager
        assert "memory_context" in core.router.context_pipeline.list_providers()
        assert core.router.process_input("hello") == "Hi there"
    finally:
        core.shutdown()


def test_main_boots_through_build_core(temp_memory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """main() builds the shared core, shows the window and shuts the core down on exit."""
    _ = temp_memory
    import vulcan.main as main_module

    built: list[Core] = []

    def fake_build_core() -> Core:
        core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
        built.append(core)
        return core

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    # Qt allows one QApplication per process; reuse pytest-qt's if it already made one.
    qt_app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(main_module, "QApplication", lambda *_args: qt_app)
    monkeypatch.setattr(type(qt_app), "exec", lambda *_args: 0)
    monkeypatch.setattr(main_module, "build_core", fake_build_core)

    assert main_module.main() == 0
    assert len(built) == 1
    # shutdown() stopped the memory worker: nothing more can be queued.
    with pytest.raises(RuntimeError):
        built[0].router.run_in_background(lambda: None)
