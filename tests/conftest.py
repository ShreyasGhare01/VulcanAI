"""Fixtures shared by every test."""

import pytest


@pytest.fixture(autouse=True)
def no_knowledge_vault(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keeps a VULCAN_KNOWLEDGE_VAULT_PATH set on this machine from reaching the tests, so the
    real personal vault is never indexed. Tests that want the feature set it themselves."""
    monkeypatch.delenv("VULCAN_KNOWLEDGE_VAULT_PATH", raising=False)
