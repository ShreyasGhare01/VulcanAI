"""Tests for the smart home: the phrases, finding devices by name, the token, the smarthome and
homesecurity skills against a fake Home Assistant, the core running them, and the HUD routes."""

import json
import os
import stat
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.fakes import EmptyChroma, FakeInference
from tests.test_bridge import TEST_TOKEN, signed_in_client
from vulcan.app import Core, build_core
from vulcan.bridge.server import COOKIE_NAME, create_app
from vulcan.cognition.instant import INSTANT_CAPABILITIES, parse_instant
from vulcan.config import load_config
from vulcan.config.settings import BY_KEY, coerce
from vulcan.core.permissions import is_consequential
from vulcan.services import home_assistant as ha
from vulcan.services.home_assistant import Area, Connector, Entity, resolve
from vulcan.skills.homesecurity import skill as security_skill
from vulcan.skills.smarthome import skill as smarthome_skill

TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJpc3MiOiJhYmMifQ.c2lnbmF0dXJlLXZhbHVl"

# --- the phrases ---


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("lights off", {"capability": "home.power", "action": "off", "target": "lights"}),
        (
            "Vulcan, turn off the lights please",
            {"capability": "home.power", "action": "off", "target": "lights"},
        ),
        (
            "turn on the desk plug",
            {"capability": "home.power", "action": "on", "target": "desk plug"},
        ),
        ("switch the fan off", {"capability": "home.power", "action": "off", "target": "fan"}),
        ("LEDs on", {"capability": "home.power", "action": "on", "target": "leds"}),
        (
            "turn on the lights in the bedroom",
            {"capability": "home.power", "action": "on", "target": "bedroom lights"},
        ),
        ("toggle the lamp", {"capability": "home.power", "action": "toggle", "target": "lamp"}),
        ("set the LEDs to red", {"capability": "home.light", "target": "leds", "color": "red"}),
        (
            "make the desk lamp warm white at 40%",
            {
                "capability": "home.light",
                "target": "desk lamp",
                "color": "warm white",
                "brightness": 40,
            },
        ),
        (
            "set the bedroom lights to 30 percent",
            {"capability": "home.light", "target": "bedroom lights", "brightness": 30},
        ),
        ("dim the lights", {"capability": "home.light", "target": "lights", "step": -20}),
        (
            "brighten the desk lamp",
            {"capability": "home.light", "target": "desk lamp", "step": 20},
        ),
        (
            "lock the front door",
            {"capability": "home.lock", "action": "lock", "target": "front door"},
        ),
        ("lock the door", {"capability": "home.lock", "action": "lock", "target": "door"}),
        (
            "unlock the back door",
            {"capability": "home.lock", "action": "unlock", "target": "back door"},
        ),
        (
            "close the garage door",
            {"capability": "home.cover", "action": "close", "target": "garage door"},
        ),
        ("open the blinds", {"capability": "home.cover", "action": "open", "target": "blinds"}),
    ],
)
def test_smart_home_phrases(said: str, expected: dict[str, Any]) -> None:
    assert parse_instant(said) == expected
    assert expected["capability"] in INSTANT_CAPABILITIES


@pytest.mark.parametrize(
    ("said", "capability"),
    [
        ("dim the screen", "controls.brightness"),
        ("lock the screen", "controls.lock"),
        ("turn up the volume", "controls.volume"),
        ("open firefox", "apps.open"),
        ("close opera gx", "apps.close"),
    ],
)
def test_computer_phrases_stay_with_their_skills(said: str, capability: str) -> None:
    command = parse_instant(said)
    assert command is not None and command["capability"] == capability


@pytest.mark.parametrize(
    "said",
    [
        "turn it off",
        "turn off notifications",
        "turn off wifi",
        "turn off the alarm",
        "turn the sound off",
        "turn on dark mode",
        "unlock my computer",
        "lock in",
        "game on",
        "carry on",
        "set a timer for 5 minutes",
        "turn off the lights and tell me a story about the old lighthouse keeper",
    ],
)
def test_other_sentences_go_to_the_model(said: str) -> None:
    assert parse_instant(said) is None


def test_smarthome_is_a_harmless_control_and_homesecurity_asks() -> None:
    assert not is_consequential("home.control")
    assert is_consequential("home.secure")


# --- finding devices ---

ENTITIES = [
    Entity("light.desk_lamp", "Desk Lamp", "on"),
    Entity("light.bedroom_ceiling", "Bedroom Ceiling", "on"),
    Entity("light.bedroom_bedside", "Bedside Lamp", "off"),
    Entity("light.led_strip", "LED Strip", "on"),
    Entity("switch.desk_plug", "Desk Plug", "off"),
    Entity("switch.heater_plug", "Heater Plug", "off"),
    Entity("lock.front_door", "Front Door", "locked"),
    Entity("cover.garage_door", "Garage Door", "closed"),
]
AREAS = [Area("bedroom", "Bedroom", ["light.bedroom_ceiling", "light.bedroom_bedside"])]
CONTROL = ha.CONTROL_DOMAINS


def _ids(said: str, domains: tuple[str, ...] = CONTROL) -> list[str]:
    return [e.entity_id for e in resolve(said, ENTITIES, AREAS, domains).entities]


def test_devices_are_found_by_name_area_kind_and_near_spelling() -> None:
    assert _ids("desk plug") == ["switch.desk_plug"]
    assert _ids("Desk Lamp") == ["light.desk_lamp"]
    assert _ids("lights") == [
        "light.desk_lamp",
        "light.bedroom_ceiling",
        "light.bedroom_bedside",
        "light.led_strip",
    ]
    assert _ids("bedroom lights") == ["light.bedroom_ceiling", "light.bedroom_bedside"]
    assert _ids("bedroom") == ["light.bedroom_ceiling", "light.bedroom_bedside"]
    assert _ids("leds") == ["light.led_strip"]
    assert _ids("led strip") == ["light.led_strip"]
    assert _ids("plugs") == ["switch.desk_plug", "switch.heater_plug"]
    assert _ids("desk lamps") == ["light.desk_lamp"]
    assert _ids("heater plg") == ["switch.heater_plug"]
    assert _ids("kitchen") == []


def test_one_name_that_fits_several_devices_is_ambiguous() -> None:
    match = resolve("desk", ENTITIES, AREAS, CONTROL)
    assert match.ambiguous and len(match.entities) == 2
    assert not resolve("lamps", ENTITIES, AREAS, CONTROL).ambiguous


def test_security_devices_are_never_in_the_control_domains() -> None:
    assert _ids("front door") == []
    assert _ids("front door", ("lock",)) == ["lock.front_door"]


# --- the token and the address ---


def test_the_token_is_saved_for_the_user_only_and_the_environment_wins(tmp_path: Path) -> None:
    workspace = str(tmp_path / "ws")
    assert ha.load_token(workspace, {}) == ("", "")
    ha.save_token(workspace, f"  {TOKEN}\n")
    assert ha.load_token(workspace, {}) == (TOKEN, "file")
    if sys.platform != "win32":
        mode = stat.S_IMODE(os.stat(ha.token_path(workspace)).st_mode)
        assert mode == 0o600
    assert ha.load_token(workspace, {ha.TOKEN_ENV: "other"}) == ("other", "env")
    ha.save_token(workspace, None)
    assert ha.load_token(workspace, {}) == ("", "")
    for bad in ("", "two words", "x" * 2000):
        with pytest.raises(ValueError):
            ha.check_token(bad)


def test_the_address_must_be_just_a_web_address() -> None:
    url = BY_KEY["home.url"]
    assert coerce(url, "http://homeassistant.local:8123/") == "http://homeassistant.local:8123"
    assert coerce(url, "https://192.168.1.20:8123") == "https://192.168.1.20:8123"
    assert coerce(url, "") == ""
    for bad in (
        "homeassistant.local:8123",
        "ftp://x",
        "http://user:pw@x:8123",
        "http://x:8123/api",
        "http://x:99999",
    ):
        with pytest.raises(ValueError):
            coerce(url, bad)


def test_the_token_is_never_in_the_logs_or_life_log() -> None:
    from vulcan.utils.privacy import mask

    assert TOKEN not in mask(f"Bearer {TOKEN}")
    assert TOKEN not in mask(f"token {TOKEN}")


# --- a fake Home Assistant ---


class FakeHA:
    def __init__(self, entities: list[Entity] = ENTITIES, status: int = 200) -> None:
        self.entities = entities
        self.status = status
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.auth: list[str] = []
        self.template_calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.auth.append(request.headers.get("authorization", ""))
        if self.status != 200:
            return httpx.Response(self.status)
        path = request.url.path
        if path == "/api/config":
            return httpx.Response(200, json={"location_name": "Home", "version": "2026.12.1"})
        if path == "/api/states":
            return httpx.Response(
                200,
                json=[
                    {
                        "entity_id": e.entity_id,
                        "state": e.state,
                        "attributes": {"friendly_name": e.name},
                    }
                    for e in self.entities
                ]
                + [{"entity_id": "sensor.temp", "state": "21", "attributes": {}}],
            )
        if path == "/api/template":
            self.template_calls += 1
            data = [{"id": a.id, "name": a.name, "entities": a.entity_ids} for a in AREAS]
            return httpx.Response(200, text=json.dumps(data))
        if path.startswith("/api/services/"):
            self.calls.append((path.removeprefix("/api/services/"), json.loads(request.content)))
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


class Config:
    def __init__(self, workspace: Path, url: str = "http://ha.local:8123") -> None:
        self.app = type("App", (), {"workspace_dir": str(workspace)})()
        self.home = type("Home", (), {"url": url})()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[FakeHA, Config]:
    monkeypatch.delenv(ha.TOKEN_ENV, raising=False)
    ha.save_token(str(tmp_path), TOKEN)
    return FakeHA(), Config(tmp_path)


def _skill(fake: FakeHA, config: Config) -> dict[str, Any]:
    connector = Connector(config, fake.transport())
    tools = smarthome_skill.SmartHomeSkill(connector).tools
    tools += security_skill.HomeSecuritySkill(connector).tools
    return {t.name: t.execute for t in tools}


def test_lights_plugs_and_colours(home: tuple[FakeHA, Config]) -> None:
    fake, config = home
    run = _skill(fake, config)
    assert run["home.power"]({"action": "off", "target": "lights"}) == (
        "Desk Lamp, Bedroom Ceiling, Bedside Lamp and LED Strip off."
    )
    assert fake.calls[-1] == (
        "light/turn_off",
        {
            "entity_id": [
                "light.desk_lamp",
                "light.bedroom_ceiling",
                "light.bedroom_bedside",
                "light.led_strip",
            ]
        },
    )
    assert run["home.power"]({"action": "on", "target": "desk plug"}) == "Desk Plug on."
    assert fake.calls[-1] == ("switch/turn_on", {"entity_id": ["switch.desk_plug"]})
    assert run["home.light"]({"target": "leds", "color": "red"}) == "LED Strip red."
    assert fake.calls[-1] == (
        "light/turn_on",
        {"entity_id": ["light.led_strip"], "color_name": "red"},
    )
    run["home.light"]({"target": "bedroom lights", "brightness": 30})
    assert fake.calls[-1][1]["brightness_pct"] == 30
    run["home.light"]({"target": "desk lamp", "step": -20})
    assert fake.calls[-1][1]["brightness_step_pct"] == -20
    assert fake.auth and all(a == f"Bearer {TOKEN}" for a in fake.auth)
    assert fake.template_calls == 1  # areas are kept between uses


def test_smarthome_never_touches_a_lock(home: tuple[FakeHA, Config]) -> None:
    fake, config = home
    run = _skill(fake, config)
    reply = run["home.power"]({"action": "off", "target": "front door"})
    assert "homesecurity" in reply
    assert fake.calls == []


def test_unclear_or_unknown_names_do_nothing(home: tuple[FakeHA, Config]) -> None:
    fake, config = home
    run = _skill(fake, config)
    assert "More than one" in run["home.power"]({"action": "on", "target": "desk"})
    assert "couldn't find 'kitchen'" in run["home.power"]({"action": "on", "target": "kitchen"})
    assert "colour" in run["home.light"]({"target": "leds", "color": "plaid"})
    assert "isn't a light" in run["home.light"]({"target": "desk plug", "color": "red"})
    assert fake.calls == []


def test_locks_and_doors(home: tuple[FakeHA, Config]) -> None:
    fake, config = home
    run = _skill(fake, config)
    assert run["home.lock"]({"action": "unlock", "target": "front door"}) == (
        "Front Door unlocking."
    )
    assert fake.calls[-1] == ("lock/unlock", {"entity_id": ["lock.front_door"]})
    assert run["home.cover"]({"action": "close", "target": "garage door"}) == (
        "Garage Door closing."
    )
    assert fake.calls[-1] == ("cover/close_cover", {"entity_id": ["cover.garage_door"]})


def test_problems_are_said_plainly_without_the_token(tmp_path: Path) -> None:
    fake = FakeHA(status=401)
    ha.save_token(str(tmp_path), TOKEN)
    run = _skill(fake, Config(tmp_path))
    reply = run["home.power"]({"action": "on", "target": "lamp"})
    assert "refused the access token" in reply and TOKEN not in reply

    run = _skill(FakeHA(), Config(tmp_path, url=""))
    assert "isn't set up yet" in run["home.power"]({"action": "on", "target": "lamp"})

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    connector = Connector(Config(tmp_path), httpx.MockTransport(down))
    tool = smarthome_skill.SmartHomeSkill(connector).tools[0]
    reply = tool.execute({"action": "on", "target": "lamp"})
    assert "Couldn't reach Home Assistant" in reply and TOKEN not in reply


def test_a_new_token_starts_a_new_client(home: tuple[FakeHA, Config]) -> None:
    fake, config = home
    connector = Connector(config, fake.transport())
    first = connector()
    assert connector() is first
    ha.save_token(config.app.workspace_dir, "another-token")
    assert connector() is not first


# --- the core ---


@pytest.fixture
def core_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    monkeypatch.setenv("VULCAN_HOME_URL", "http://ha.local:8123")
    monkeypatch.delenv(ha.TOKEN_ENV, raising=False)
    ha.save_token(str(tmp_path / "workspace"), TOKEN)
    return tmp_path


def _fake_connectors(monkeypatch: pytest.MonkeyPatch, fake: FakeHA) -> None:
    for module in (smarthome_skill, security_skill):
        monkeypatch.setattr(module, "Connector", lambda config: Connector(config, fake.transport()))


@pytest.mark.usefixtures("core_env")
def test_core_switches_lights_instantly_without_asking_or_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeHA()
    _fake_connectors(monkeypatch, fake)
    inference = FakeInference()
    core = build_core(inference_provider=inference, chroma_service=EmptyChroma())
    asked: list[dict[str, Any]] = []
    core.approvals.set_listener(lambda m: asked.append(m) or True)
    try:
        assert "disabled" in core.router.process_input("lights off")
        core.permissions.set_enabled("smarthome", True)
        started = time.perf_counter()
        assert core.router.process_input("Vulcan, turn on the desk plug") == "Desk Plug on."
        assert time.perf_counter() - started < 0.5
        assert "".join(core.router.process_input_stream("set the LEDs to blue")) == (
            "LED Strip blue."
        )
        assert asked == []
        assert inference.chat_requests == []
    finally:
        core.shutdown()


@pytest.mark.usefixtures("core_env")
def test_core_asks_before_unlocking_a_door(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeHA()
    _fake_connectors(monkeypatch, fake)
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    answers = [False, True]
    shown: list[dict[str, Any]] = []

    def hud(message: dict[str, Any]) -> bool:
        if message["type"] == "approval_request":
            shown.append(message["arguments"])
            threading.Thread(
                target=core.approvals.resolve, args=(message["request_id"], answers.pop(0))
            ).start()
        return True

    core.approvals.set_listener(hud)
    try:
        core.permissions.set_enabled("homesecurity", True)
        assert "You denied it" in core.router.process_input("unlock the front door")
        assert fake.calls == []
        assert core.router.process_input("unlock the front door") == "Front Door unlocking."
        assert fake.calls == [("lock/unlock", {"entity_id": ["lock.front_door"]})]
        assert shown == [{"action": "unlock", "target": "front door"}] * 2
    finally:
        core.shutdown()


# --- the HUD ---


@pytest.fixture
def bridge(core_env: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Core, TestClient]]:
    _ = core_env
    fake = FakeHA()
    connect = ha.connect
    monkeypatch.setattr(ha, "connect", lambda config: connect(config, fake.transport()))
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    client = signed_in_client(create_app(core, token=TEST_TOKEN))
    yield core, client
    core.shutdown()


def test_the_hud_never_gets_the_token_back(bridge: tuple[Core, TestClient]) -> None:
    core, client = bridge
    state = client.get("/hud/home").json()
    assert state == {"url": "http://ha.local:8123", "token_set": True, "token_source": "file"}
    assert TOKEN not in client.get("/hud/settings").text
    assert client.post("/hud/home/token", json={"token": "a b"}).status_code == 422
    assert client.post("/hud/home/token", json={"token": None}).json()["token_set"] is False
    assert client.post("/hud/home/token", json={"token": TOKEN}).json()["token_set"] is True
    assert ha.load_token(core.config.app.workspace_dir) == (TOKEN, "file")


def test_the_hud_tests_the_connection(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    result = client.post("/hud/home/test", json={}).json()
    assert result["ok"] and result["version"] == "2026.12.1"
    assert result["areas"] == ["Bedroom"]
    secure = {d["entity_id"] for d in result["devices"] if d["secure"]}
    assert secure == {"lock.front_door", "cover.garage_door"}
    assert TOKEN not in json.dumps(result)


def test_home_routes_need_the_cookie_and_a_local_origin(bridge: tuple[Core, TestClient]) -> None:
    _, client = bridge
    evil = {"origin": "https://attacker.example"}
    assert client.get("/hud/home", headers=evil).status_code == 403
    assert client.post("/hud/home/token", json={"token": "x"}, headers=evil).status_code == 403
    assert client.post("/hud/home/test", json={}, headers=evil).status_code == 403
    client.cookies.delete(COOKIE_NAME)
    assert client.get("/hud/home").status_code == 401
    assert client.post("/hud/home/token", json={"token": "x"}).status_code == 401


@pytest.mark.usefixtures("core_env")
def test_the_address_is_read_from_the_environment() -> None:
    assert load_config().home.url == "http://ha.local:8123"
