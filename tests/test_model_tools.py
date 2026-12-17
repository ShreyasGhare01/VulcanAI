"""Tests for tools the model picks itself (native tool calling), the "Let Vulcan pick tools"
switch, and the web search skill."""

import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.fakes import TEST_TOKEN, EmptyChroma, FakeInference, signed_in_client
from vulcan.agents.framework import SkillContext
from vulcan.app import Core, build_core
from vulcan.bridge.server import create_app
from vulcan.cognition.models import DecisionType
from vulcan.cognition.planner import Planner
from vulcan.config import ModelConfig, VulcanConfig
from vulcan.config.settings import BY_KEY
from vulcan.core.models import Capability, SkillManifest
from vulcan.core.permissions import PermissionGate
from vulcan.core.registry import CapabilityRegistry
from vulcan.services.inference import InferenceRequest, OllamaProvider, ToolCall
from vulcan.skills.websearch import skill as websearch
from vulcan.skills.websearch.skill import BROWSERS, SEARCH_URL, WebSearchTool

# --- the permission gate ---


def _manifest(name: str, permission: str, capability: str) -> SkillManifest:
    return SkillManifest(
        manifest_version=1,
        name=name,
        version="0.1.0",
        author="t",
        description="",
        required_permissions=[permission],
        dependencies=[],
        exposed_capabilities=[capability],
        minimum_vulcan_version="0.1.0",
    )


def _gate(tmp_path: Path) -> PermissionGate:
    registry = CapabilityRegistry()
    for name, cap in (("reader", "notes.read"), ("shell", "shell.run")):
        registry.register_capability(
            Capability(name=cap, description="", provider=name, required_permissions=[])
        )
    manifests = [
        _manifest("reader", "notes.read", "notes.read"),
        _manifest("shell", "shell.exec", "shell.run"),
    ]
    return PermissionGate(registry, manifests, str(tmp_path / "toolbox.json"))


def test_model_picks_ask_every_time_while_the_switch_is_off(tmp_path: Path) -> None:
    gate = _gate(tmp_path)
    assert gate.auto_tools is False  # off by default
    assert gate.approval_needed("notes.read") == []  # typed by the user: read-only runs
    assert gate.approval_needed("notes.read", chosen_by_model=True) == ["notes.read"]
    assert gate.approval_needed("shell.run", chosen_by_model=True) == ["shell.exec"]


def test_the_switch_lets_only_read_only_picks_run_without_asking(tmp_path: Path) -> None:
    gate = _gate(tmp_path)
    gate.set_auto_tools(True)
    assert gate.approval_needed("notes.read", chosen_by_model=True) == []
    assert gate.approval_needed("shell.run", chosen_by_model=True) == ["shell.exec"]
    # A capability nobody provides still asks (and check() refuses it anyway).
    assert gate.approval_needed("ghost.read", chosen_by_model=False) == []
    gate.set_auto_tools(False)
    assert gate.approval_needed("ghost.read", chosen_by_model=True) == ["ghost.read"]


def test_the_switch_is_saved_with_the_workspace(tmp_path: Path) -> None:
    gate = _gate(tmp_path)
    gate.set_enabled("reader", True)
    gate.set_auto_tools(True)
    saved = json.loads((tmp_path / "toolbox.json").read_text(encoding="utf-8"))
    assert saved == {"enabled_skills": ["reader"], "auto_tools": True}
    again = _gate(tmp_path)
    assert again.auto_tools is True and again.is_enabled("reader")


@pytest.mark.parametrize("value", ['"yes"', "1", "null"])
def test_only_a_saved_true_switches_it_on(tmp_path: Path, value: str) -> None:
    (tmp_path / "toolbox.json").write_text(
        '{"enabled_skills": [], "auto_tools": ' + value + "}", encoding="utf-8"
    )
    assert _gate(tmp_path).auto_tools is False


# --- the Ollama provider ---


def test_ollama_payload_offers_tools_only_when_given() -> None:
    provider = OllamaProvider(ModelConfig())
    tools = [{"type": "function", "function": {"name": "f", "parameters": {}}}]
    assert (
        provider._build_ollama_payload(InferenceRequest(model="m", tools=tools))["tools"] == tools
    )
    assert "tools" not in provider._build_ollama_payload(InferenceRequest(model="m"))


def test_ollama_tool_calls_are_parsed() -> None:
    data = {
        "message": {
            "content": "",
            "tool_calls": [
                {"function": {"name": "web_search", "arguments": {"query": "kiln"}}},
                {"function": {"name": "git_log", "arguments": '{"repo": "forge"}'}},
                {"function": {"name": "bad", "arguments": "not json"}},
                {"function": {"arguments": {}}},
            ],
        }
    }
    assert OllamaProvider._tool_calls(data) == [
        ToolCall(name="web_search", arguments={"query": "kiln"}),
        ToolCall(name="git_log", arguments={"repo": "forge"}),
        ToolCall(name="bad", arguments={}),
    ]
    assert OllamaProvider._tool_calls({"message": {"content": "hi"}}) == []


@pytest.fixture
def ollama(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[OllamaProvider, list[Any]]]:
    """An OllamaProvider talking to a fake /api/chat that has no tool support until the
    request comes without tools, then streams a tool call."""
    seen: list[Any] = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if "tools" in body:
            return httpx.Response(400, json={"error": "model does not support tools"})
        lines = [
            {"message": {"content": "Sure"}, "done": False},
            {
                "message": {
                    "content": "",
                    "tool_calls": [{"function": {"name": "f", "arguments": {"a": 1}}}],
                },
                "done": False,
            },
            {"message": {"content": ""}, "done": True, "eval_count": 2},
        ]
        return httpx.Response(200, text="\n".join(json.dumps(x) for x in lines))

    real_client = httpx.Client
    monkeypatch.setattr(
        "vulcan.services.inference.httpx.Client",
        lambda **kw: real_client(transport=httpx.MockTransport(handle), **kw),
    )
    provider = OllamaProvider(ModelConfig())
    monkeypatch.setattr(provider, "is_online", lambda: True)
    yield provider, seen


def test_ollama_retries_without_tools_when_the_model_has_none(
    ollama: tuple[OllamaProvider, list[Any]],
) -> None:
    provider, seen = ollama
    tools = [{"type": "function", "function": {"name": "f", "parameters": {}}}]
    chunks = list(provider.stream(InferenceRequest(model="m", tools=tools)))
    assert ["tools" in body for body in seen] == [True, False]
    assert "".join(c.content for c in chunks) == "Sure"
    assert [c.tool_calls for c in chunks if c.tool_calls] == [
        [ToolCall(name="f", arguments={"a": 1})]
    ]


# --- the whole core ---


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "plan.txt").write_text("forge the blade", encoding="utf-8")
    return workspace


class Hud:
    """Stands in for the HUD: records approval requests and answers them in turn."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self.answers: list[bool] = []
        self.shown: list[dict[str, Any]] = []
        core.approvals.set_listener(self)

    def __call__(self, message: dict[str, Any]) -> bool:
        if message["type"] == "approval_request":
            self.shown.append(message)
            threading.Thread(
                target=self.core.approvals.resolve,
                args=(message["request_id"], self.answers.pop(0)),
            ).start()
        return True


def _core(*calls: ToolCall, tokens: list[str] | None = None) -> tuple[Core, FakeInference]:
    fake = FakeInference(tokens=tokens if tokens is not None else [], tool_calls=list(calls))
    return build_core(inference_provider=fake, chroma_service=EmptyChroma()), fake


def _offered(fake: FakeInference) -> list[str] | None:
    tools = fake.chat_requests[-1].tools
    return None if tools is None else [t["function"]["name"] for t in tools]


@pytest.mark.usefixtures("env")
def test_no_tools_are_offered_until_a_skill_is_enabled() -> None:
    core, fake = _core(tokens=["Hi."])
    try:
        assert core.router.process_input("hello") == "Hi."
        assert _offered(fake) is None
        core.permissions.set_enabled("filesystem", True)
        core.permissions.set_enabled("websearch", True)
        core.router.process_input("hello")
        assert _offered(fake) == [
            "filesystem_read",
            "filesystem_find",
            "filesystem_headings",
            "web_search",
        ]
        assert len(fake.chat_requests) == 2  # still one model call per message
    finally:
        core.shutdown()


@pytest.mark.usefixtures("env")
def test_a_model_pick_asks_first_while_the_switch_is_off() -> None:
    # The model tries to smuggle in another capability; only declared arguments get through.
    call = ToolCall(
        name="filesystem_read", arguments={"path": "plan.txt", "capability": "shell.run"}
    )
    core, _ = _core(call)
    hud = Hud(core)
    try:
        core.permissions.set_enabled("filesystem", True)
        hud.answers.append(False)
        assert "You denied it" in core.router.process_input("what's my plan?")
        hud.answers.append(True)
        assert core.router.process_input("what's my plan?") == (
            "Used filesystem.read:\nforge the blade"
        )
        assert [m["arguments"] for m in hud.shown] == [{"path": "plan.txt"}] * 2
        assert all(m["chosen_by_model"] is True for m in hud.shown)
        assert hud.shown[0]["permissions"] == ["filesystem.read"]
    finally:
        core.shutdown()


def test_with_the_switch_on_reads_run_and_everything_else_still_asks(env: Path) -> None:
    core, _ = _core(ToolCall(name="filesystem_read", arguments={"path": "plan.txt"}))
    hud = Hud(core)
    try:
        core.permissions.set_enabled("filesystem", True)
        core.permissions.set_auto_tools(True)
        assert core.router.process_input("plan?") == "Used filesystem.read:\nforge the blade"
        assert hud.shown == []
    finally:
        core.shutdown()

    core, _ = _core(
        ToolCall(
            name="filesystem_write", arguments={"path": "x.txt", "text": "hi", "mode": "create"}
        )
    )
    hud = Hud(core)
    try:
        core.permissions.set_enabled("filewriter", True)
        core.permissions.set_auto_tools(True)
        hud.answers.append(False)
        assert "You denied it" in core.router.process_input("note that down")
        assert not (env / "x.txt").exists()
        assert len(hud.shown) == 1 and hud.shown[0]["permissions"] == ["filesystem.write"]
    finally:
        core.shutdown()


@pytest.mark.usefixtures("env")
def test_a_disabled_or_unknown_tool_does_not_run() -> None:
    core, _ = _core(ToolCall(name="shell_run", arguments={"command": "echo hi"}))
    hud = Hud(core)
    try:
        core.permissions.set_enabled("filesystem", True)  # terminal stays off
        reply = core.router.process_input("run something")
        assert reply == "The model asked for a tool that isn't available: shell_run."
        assert hud.shown == []
    finally:
        core.shutdown()


@pytest.mark.usefixtures("env")
def test_streaming_shows_the_models_words_then_the_tool_result() -> None:
    core, fake = _core(
        ToolCall(name="filesystem_read", arguments={"path": "plan.txt"}),
        ToolCall(name="filesystem_read", arguments={"path": "other.txt"}),
        tokens=["Let me look."],
    )
    try:
        core.permissions.set_enabled("filesystem", True)
        core.permissions.set_auto_tools(True)
        chunks = list(core.router.process_input_stream("what is my plan?"))
        assert chunks == [
            "Let me look.",
            "\n\nUsed filesystem.read:\nforge the blade"
            "\n(The model asked for 2 tools; only the first one ran.)",
        ]
        core.router.wait_for_background_tasks(timeout=10)
        # The tool's output isn't something Vulcan said: memory sees only the user's words.
        assert fake.extraction_requests
        assert "forge the blade" not in fake.extraction_requests[-1].messages[-1]["content"]
    finally:
        core.shutdown()


# --- web search ---


def test_web_search_opens_google_with_the_words() -> None:
    opened: list[str] = []

    def opener(url: str) -> str:
        opened.append(url)
        return "Chrome"

    tool = WebSearchTool(opener)
    reply = tool.execute({"query": "  best   bread & butter "})
    assert opened == [SEARCH_URL + "best+bread+%26+butter"]
    assert reply.startswith('Opened a Google search for "best bread & butter" in Chrome.')
    assert "nothing to search" in tool.execute({"query": " "})
    assert "longer than" in tool.execute({"query": "x" * 600})
    assert len(opened) == 1


def test_web_search_reports_a_browser_that_will_not_open() -> None:
    def broken(_url: str) -> str:
        raise OSError("no display")

    assert "Couldn't open the browser: no display" in WebSearchTool(broken).execute({"query": "a"})


def test_browser_setting_choices_match_the_skill() -> None:
    names = [v for v, _label in BY_KEY["web.browser"].choices]
    assert names == ["auto", *BROWSERS, "custom"]


def test_open_url_uses_the_chosen_browser(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    launched: list[list[str]] = []
    defaults: list[str] = []
    monkeypatch.setattr(websearch, "_launch", lambda program, url: launched.append([program, url]))
    monkeypatch.setattr(websearch, "open_default", defaults.append)
    monkeypatch.setattr(websearch.sys, "platform", "linux")
    monkeypatch.setattr(websearch.shutil, "which", lambda _name: None)

    assert websearch.open_url("u") == "your default browser"
    assert defaults == ["u"] and launched == []

    # Snap browsers (Opera GX on Ubuntu) are found in /snap/bin even when it isn't on PATH.
    snap = tmp_path / "opera-gx"
    snap.write_text("")
    snap.chmod(0o755)
    monkeypatch.setattr(websearch, "LINUX_EXTRA_DIRS", (str(tmp_path),))
    assert websearch.open_url("u", "opera_gx") == "Opera GX"
    assert launched == [[str(snap), "u"]]

    assert websearch.open_url("u", "firefox") == "your default browser (Firefox wasn't found)"
    assert websearch.open_url("u", "custom", str(snap)) == "opera-gx"
    assert "no custom browser program is set" in websearch.open_url("u", "custom", "")
    assert len(defaults) == 3


def test_web_search_reads_the_browser_setting_each_time(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        websearch, "open_url", lambda url, browser, path: calls.append((url, browser, path)) or "B"
    )
    config = VulcanConfig()
    tool = websearch.create_skill(SkillContext(config)).tools[0]
    tool.execute({"query": "a"})
    config.web.browser = "opera_gx"  # what a live change from the HUD does
    tool.execute({"query": "a"})
    assert [c[1] for c in calls] == ["auto", "opera_gx"]


def test_planner_maps_web_search_phrases() -> None:
    planner = Planner(FakeInference())
    decision = planner.make_decision("Search the web for kiln temperatures")
    assert decision.decision_type == DecisionType.EXECUTE_CAPABILITY
    assert decision.arguments == {"capability": "web.search", "query": "kiln temperatures"}
    assert planner.make_decision("search google for ore").arguments["query"] == "ore"


@pytest.mark.usefixtures("env")
def test_web_search_always_asks(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []

    def opener(url: str, *_setting: str) -> str:
        opened.append(url)
        return "Chrome"

    monkeypatch.setattr("vulcan.skills.websearch.skill.open_url", opener)
    core, _ = _core()
    hud = Hud(core)
    try:
        assert "disabled" in core.router.process_input("search the web for kilns")
        core.permissions.set_enabled("websearch", True)
        core.permissions.set_auto_tools(True)  # doesn't cover anything beyond reading
        hud.answers += [False, True]
        assert "You denied it" in core.router.process_input("search the web for kilns")
        assert opened == []
        assert "Opened a Google search" in core.router.process_input("search the web for kilns")
        assert len(opened) == 1
        assert [m["arguments"] for m in hud.shown] == [{"query": "kilns"}] * 2
    finally:
        core.shutdown()


# --- the bridge ---


@pytest.mark.usefixtures("env")
def test_bridge_switches_auto_tools_and_reports_it() -> None:
    core, _ = _core()
    try:
        client = signed_in_client(create_app(core, token=TEST_TOKEN))
        with client.websocket_connect("ws://localhost/ws") as ws:
            assert ws.receive_json()["type"] == "status"
            assert ws.receive_json()["type"] == "history"
            toolbox = ws.receive_json()
            assert toolbox["type"] == "toolbox" and toolbox["auto_tools"] is False
            assert "websearch" in [s["name"] for s in toolbox["skills"]]
            assert ws.receive_json()["type"] == "workflows"

            ws.send_json({"type": "auto_tools", "id": "a1", "enabled": True})
            assert ws.receive_json()["auto_tools"] is True
            assert core.permissions.auto_tools is True

            ws.send_json({"type": "auto_tools", "id": "a2", "enabled": "yes"})
            error = ws.receive_json()
            assert error["type"] == "error" and error["id"] == "a2"
            assert core.permissions.auto_tools is True
    finally:
        core.shutdown()
