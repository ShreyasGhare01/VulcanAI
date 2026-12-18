"""Fixtures shared by every test."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def no_knowledge_vault(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keeps a VULCAN_KNOWLEDGE_VAULT_PATH set on this machine from reaching the tests, so the
    real personal vault is never indexed. Tests that want the feature set it themselves."""
    monkeypatch.delenv("VULCAN_KNOWLEDGE_VAULT_PATH", raising=False)


@pytest.fixture(autouse=True)
def no_saved_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings saved from the HUD on this machine (<workspace>/settings.json) never reach the
    tests: each test gets its own, empty settings file."""
    monkeypatch.setenv("VULCAN_SETTINGS_FILE", str(tmp_path / "hud-settings.json"))


@pytest.fixture(autouse=True)
def no_scheduled_brief(monkeypatch: pytest.MonkeyPatch) -> None:
    """The morning brief isn't pushed into the tests' HUD connections by the clock. Tests of
    the brief set the time themselves."""
    monkeypatch.setenv("VULCAN_BRIEF_TIME", "")


@pytest.fixture(autouse=True)
def no_searxng(monkeypatch: pytest.MonkeyPatch) -> None:
    """A SearXNG running on this machine never answers the tests' web searches: they open the
    (fake) browser. Tests of SearXNG point the setting at their own server."""
    monkeypatch.setenv("VULCAN_WEB_SEARXNG_URL", "")
