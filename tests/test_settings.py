"""Settings the HUD can change (vulcan/config/settings.py, vulcan/bridge/settings_routes.py)."""

import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.fakes import EmptyChroma, FakeInference, signed_in_client
from tests.test_bridge import TEST_TOKEN
from vulcan.app import Core, build_core
from vulcan.bridge.server import COOKIE_NAME, create_app
from vulcan.config import load_config
from vulcan.config.settings import BY_KEY, check_vaults, coerce, overlaps
from vulcan.core.exceptions import ConfigurationError


@pytest.fixture
def temp_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    return tmp_path


@pytest.fixture
def settings_file() -> Path:
    return Path(os.environ["VULCAN_SETTINGS_FILE"])


def _saved(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))["values"]


# --- checking one value ---


def test_numbers_are_checked_against_their_range() -> None:
    temp = BY_KEY["model.temperature"]
    assert coerce(temp, "0.3") == 0.3
    for bad in (2, -1, "warm", True, float("nan")):
        with pytest.raises(ValueError):
            coerce(temp, bad)
    port = BY_KEY["bridge.port"]
    assert coerce(port, 9000) == 9000
    with pytest.raises(ValueError):
        coerce(port, 80)
    with pytest.raises(ValueError):
        coerce(port, 9000.5)


def test_choices_and_patterns() -> None:
    assert coerce(BY_KEY["voice.stt_model"], "small.en") == "small.en"
    with pytest.raises(ValueError):
        coerce(BY_KEY["voice.stt_model"], "large-v3")
    assert coerce(BY_KEY["model.keep_alive"], "1h30m") == "1h30m"
    assert coerce(BY_KEY["model.keep_alive"], "-1") == "-1"
    assert coerce(BY_KEY["model.keep_alive"], "") == ""
    with pytest.raises(ValueError):
        coerce(BY_KEY["model.keep_alive"], "forever")
    with pytest.raises(ValueError):
        coerce(BY_KEY["model.default_model"], "qwen3; rm -rf /")
    with pytest.raises(ValueError):
        coerce(BY_KEY["model.default_model"], "")
    assert coerce(BY_KEY["voice.wake_word"], " Vulcan ") == "Vulcan"


def test_ollama_must_be_on_this_computer() -> None:
    url = BY_KEY["model.ollama_url"]
    assert coerce(url, "http://127.0.0.1:11434") == "http://127.0.0.1:11434"
    assert coerce(url, "http://localhost:11500") == "http://localhost:11500"
    for bad in ("http://192.168.1.5:11434", "https://api.example.com", "ftp://127.0.0.1"):
        with pytest.raises(ValueError):
            coerce(url, bad)


def test_paths_are_full_paths_and_quotes_are_dropped(tmp_path: Path) -> None:
    vault = BY_KEY["knowledge.vault_path"]
    assert coerce(vault, f'"{tmp_path}"') == str(tmp_path)
    assert coerce(vault, "  ") == ""
    with pytest.raises(ValueError):
        coerce(vault, "relative/notes")
    with pytest.raises(ValueError):
        coerce(BY_KEY["obsidian.vault_path"], "")


def test_folder_lists_need_existing_folders(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    folders = BY_KEY["watch.folders"]
    joined = coerce(folders, [str(tmp_path / "a"), "", str(tmp_path / "b"), str(tmp_path / "a")])
    assert joined.split(os.pathsep) == [str(tmp_path / "a"), str(tmp_path / "b")]
    assert coerce(folders, []) == ""
    with pytest.raises(ValueError, match="No folder"):
        coerce(folders, [str(tmp_path / "missing")])


# --- the two vaults ---


def _config(tmp_path: Path, knowledge: Path | None, writable: Path) -> Any:
    config = load_config(saved_settings=False)
    config.knowledge.vault_path = str(knowledge) if knowledge else ""
    config.obsidian.vault_path = str(writable)
    config.app.workspace_dir = str(tmp_path / "workspace")
    config.chroma.persist_directory = str(tmp_path / "workspace" / "chroma")
    return config


@pytest.mark.parametrize("where", ["same", "inside", "around"])
def test_vaults_can_never_overlap(tmp_path: Path, where: str) -> None:
    main = tmp_path / "Vault"
    main.mkdir()
    writable = {"same": main, "inside": main / "Vulcan", "around": tmp_path}[where]
    problems = check_vaults(
        _config(tmp_path, main, writable), {"obsidian.vault_path", "knowledge.vault_path"}
    )
    assert "obsidian.vault_path" in problems
    assert overlaps(str(main), str(writable))


def test_vulcans_vault_cant_take_over_a_folder_with_other_files(tmp_path: Path) -> None:
    other = tmp_path / "Somebody's notes"
    other.mkdir()
    (other / "diary.md").write_text("private", encoding="utf-8")
    problems = check_vaults(_config(tmp_path, None, other), {"obsidian.vault_path"})
    assert "already holds other files" in problems["obsidian.vault_path"]

    copy = tmp_path / "vulcan-copy"
    (copy / "System").mkdir(parents=True)
    (copy / "System" / "x.md").write_text("memory", encoding="utf-8")
    assert check_vaults(_config(tmp_path, None, copy), {"obsidian.vault_path"}) == {}
    assert check_vaults(_config(tmp_path, None, tmp_path / "new"), {"obsidian.vault_path"}) == {}


def test_vulcans_vault_cant_be_the_home_folder(tmp_path: Path) -> None:
    problems = check_vaults(_config(tmp_path, None, Path.home()), {"obsidian.vault_path"})
    assert "home folder" in problems["obsidian.vault_path"]


def test_the_main_vault_must_exist_and_hold_nothing_vulcan_writes(tmp_path: Path) -> None:
    config = _config(tmp_path, tmp_path / "missing", tmp_path / "vault")
    assert check_vaults(config, {"knowledge.vault_path"}) == {
        "knowledge.vault_path": "No folder there."
    }
    (tmp_path / "workspace").mkdir()
    config = _config(tmp_path, tmp_path, tmp_path / "elsewhere" / "vault")
    config.obsidian.vault_path = "/elsewhere/vault"
    assert "workspace" in check_vaults(config, {"knowledge.vault_path"})["knowledge.vault_path"]


def test_vulcan_wont_start_with_its_vault_inside_the_main_vault(
    temp_memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = temp_memory / "Vault"
    main.mkdir()
    monkeypatch.setenv("VULCAN_KNOWLEDGE_VAULT_PATH", str(main))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(main / "Vulcan"))
    with pytest.raises(ConfigurationError, match="won't start"):
        build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    assert not (main / "Vulcan").exists()


# --- the saved file ---


def test_saved_settings_win_over_environment_variables(
    temp_memory: Path, settings_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = temp_memory
    monkeypatch.setenv("VULCAN_MODEL_TEMPERATURE", "0.9")
    settings_file.write_text(
        json.dumps({"version": 1, "values": {"model.temperature": 0.2, "nope.x": 1}}),
        encoding="utf-8",
    )
    assert load_config().model.temperature == 0.2
    assert load_config(saved_settings=False).model.temperature == 0.9


def test_a_saved_value_that_no_longer_passes_is_skipped(
    temp_memory: Path, settings_file: Path
) -> None:
    gone = temp_memory / "gone"
    settings_file.write_text(
        json.dumps({"version": 1, "values": {"knowledge.vault_path": str(gone)}}),
        encoding="utf-8",
    )
    config = load_config()
    assert config.knowledge.vault_path == ""
    assert config.settings_problems == {"knowledge.vault_path": "No folder there."}


def test_a_broken_settings_file_is_ignored(temp_memory: Path, settings_file: Path) -> None:
    _ = temp_memory
    settings_file.write_text("{not json", encoding="utf-8")
    assert load_config().model.temperature == 0.7


# --- the routes ---


class Restarts:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1


@pytest.fixture
def bridge(temp_memory: Path) -> Iterator[tuple[Core, TestClient, Restarts]]:
    _ = temp_memory
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    restarts = Restarts()
    client = signed_in_client(create_app(core, token=TEST_TOKEN, restart=restarts))
    yield core, client, restarts
    core.shutdown()


def _post(client: TestClient, path: str, body: Any) -> Any:
    return client.post(path, json=body)


@pytest.mark.parametrize("path", ["/hud/settings", "/hud/models", "/hud/startup"])
def test_settings_routes_need_the_cookie_and_a_local_origin(
    bridge: tuple[Core, TestClient, Restarts], path: str
) -> None:
    _, client, _ = bridge
    assert client.get(path, headers={"origin": "https://attacker.example"}).status_code == 403
    client.cookies.delete(COOKIE_NAME)
    assert client.get(path).status_code == 401


def test_changes_need_json_the_cookie_and_a_local_origin(
    bridge: tuple[Core, TestClient, Restarts],
) -> None:
    _, client, restarts = bridge
    body = {"changes": {"model.temperature": 0.1}}
    assert (
        client.post(
            "/hud/settings", content=json.dumps(body), headers={"content-type": "text/plain"}
        )
    ).status_code == 415
    assert (
        client.post("/hud/settings", json=body, headers={"origin": "http://evil.example"})
    ).status_code == 403
    assert (
        client.post("/hud/restart", json={}, headers={"origin": "http://evil.example"}).status_code
        == 403
    )
    client.cookies.delete(COOKIE_NAME)
    assert client.post("/hud/settings", json=body).status_code == 401
    assert client.post("/hud/restart", json={}).status_code == 401
    assert restarts.calls == 0


def test_settings_lists_every_setting_with_its_source(
    bridge: tuple[Core, TestClient, Restarts],
) -> None:
    _, client, _ = bridge
    body = client.get("/hud/settings").json()
    by_key = {s["key"]: s for s in body["settings"]}
    assert set(by_key) == set(BY_KEY)
    vault = by_key["obsidian.vault_path"]
    assert vault["source"] == "env"
    assert vault["env"] == "VULCAN_OBSIDIAN_VAULT_PATH"
    assert by_key["model.temperature"]["source"] == "default"
    assert by_key["watch.folders"]["value"] == []
    assert body["restart_available"] is True
    assert body["restart_pending"] is False


def test_saving_the_main_vault_takes_effect_after_a_restart(
    bridge: tuple[Core, TestClient, Restarts], temp_memory: Path, settings_file: Path
) -> None:
    core, client, _ = bridge
    main = temp_memory / "My Vault"
    main.mkdir()
    res = _post(client, "/hud/settings", {"changes": {"knowledge.vault_path": f'"{main}"'}})
    assert res.status_code == 200
    item = {s["key"]: s for s in res.json()["settings"]}["knowledge.vault_path"]
    assert item["value"] == str(main)
    assert item["source"] == "hud"
    assert item["pending"] is True
    assert res.json()["restart_pending"] is True
    assert _saved(settings_file) == {"knowledge.vault_path": str(main)}
    assert core.config.knowledge.vault_path == ""  # the running Vulcan is unchanged
    assert load_config().knowledge.vault_path == str(main)


def test_the_writable_vault_is_refused_inside_the_main_vault(
    bridge: tuple[Core, TestClient, Restarts], temp_memory: Path, settings_file: Path
) -> None:
    _, client, _ = bridge
    main = temp_memory / "MainVault"  # not "Vault": on Windows that's Vulcan's own "vault"
    main.mkdir()
    assert (
        _post(client, "/hud/settings", {"changes": {"knowledge.vault_path": str(main)}}).status_code
        == 200
    )
    res = _post(client, "/hud/settings", {"changes": {"obsidian.vault_path": str(main / "V")}})
    assert res.status_code == 422
    assert "can't be your main vault" in res.json()["errors"]["obsidian.vault_path"]
    assert _saved(settings_file) == {"knowledge.vault_path": str(main)}
    # Nor the other way round: the main vault around Vulcan's.
    res = _post(client, "/hud/settings", {"changes": {"knowledge.vault_path": str(temp_memory)}})
    assert res.status_code == 422
    assert _saved(settings_file) == {"knowledge.vault_path": str(main)}


def test_live_settings_apply_at_once(bridge: tuple[Core, TestClient, Restarts]) -> None:
    core, client, _ = bridge
    res = _post(
        client,
        "/hud/settings",
        {
            "changes": {
                "model.temperature": 0.25,
                "approvals.timeout_seconds": 120,
                "voice.wake_word": "Forge",
                "model.keep_alive": "30m",
            }
        },
    )
    assert res.status_code == 200
    assert core.router.temperature == 0.25
    assert core.config.model.temperature == 0.25
    assert core.approvals.timeout_seconds == 120
    assert core.config.voice.wake_word == "Forge"
    assert res.json()["restart_pending"] is False
    core.wait_for_background_tasks(timeout=10)
    entries = core.memory_manager.sqlite_repo.get_life_log(limit=5)
    assert any(e["action"] == "Changed settings" for e in entries)


def test_reset_goes_back_to_the_environment(
    bridge: tuple[Core, TestClient, Restarts], settings_file: Path
) -> None:
    core, client, _ = bridge
    assert (
        _post(client, "/hud/settings", {"changes": {"model.temperature": 0.25}}).status_code == 200
    )
    res = _post(client, "/hud/settings", {"changes": {"model.temperature": None}})
    assert res.status_code == 200
    assert _saved(settings_file) == {}
    assert core.router.temperature == 0.7


def test_a_dry_run_checks_without_saving(
    bridge: tuple[Core, TestClient, Restarts], settings_file: Path
) -> None:
    _, client, _ = bridge
    ok = _post(client, "/hud/settings", {"changes": {"bridge.port": 9100}, "dry_run": True})
    assert ok.json() == {"ok": True}
    assert not settings_file.exists()
    bad = _post(client, "/hud/settings", {"changes": {"bridge.port": 22}, "dry_run": True})
    assert bad.status_code == 422


@pytest.mark.parametrize(
    "body",
    [{}, {"changes": {}}, {"changes": {"app.workspace_dir": "/x"}}, {"changes": 3}, []],
)
def test_malformed_changes_are_refused(
    bridge: tuple[Core, TestClient, Restarts], body: Any
) -> None:
    _, client, _ = bridge
    assert _post(client, "/hud/settings", body).status_code == 400


def test_restart_calls_the_launcher(bridge: tuple[Core, TestClient, Restarts]) -> None:
    _, client, restarts = bridge
    res = _post(client, "/hud/restart", {})
    assert res.json()["restarting"] is True
    deadline = time.time() + 3
    while restarts.calls == 0 and time.time() < deadline:
        time.sleep(0.05)
    assert restarts.calls == 1


def test_restart_needs_a_launcher(temp_memory: Path) -> None:
    _ = temp_memory
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    try:
        client = signed_in_client(create_app(core, token=TEST_TOKEN))
        assert _post(client, "/hud/restart", {}).status_code == 409
        assert client.get("/hud/settings").json()["restart_available"] is False
    finally:
        core.shutdown()


def test_start_with_windows_only_on_windows(
    bridge: tuple[Core, TestClient, Restarts], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, client, _ = bridge
    monkeypatch.setattr("sys.platform", "linux")
    assert client.get("/hud/startup").json() == {"supported": False, "installed": False}
    assert _post(client, "/hud/startup", {"enabled": True}).status_code == 409

    monkeypatch.setattr("sys.platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    assert _post(client, "/hud/startup", {"enabled": True}).json() == {
        "supported": True,
        "installed": True,
    }
    assert _post(client, "/hud/startup", {"enabled": False}).json()["installed"] is False
    assert _post(client, "/hud/startup", {"enabled": "yes"}).status_code == 400
