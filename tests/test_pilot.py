"""Tests for the pilot skill: operating other apps through their accessibility interface, one
approved step at a time, never Vulcan's own window and never a password field."""

import threading
from pathlib import Path
from typing import Any

import pytest

from tests.fakes import EmptyChroma, FakeInference
from vulcan.app import Core, build_core
from vulcan.cognition.models import DecisionType
from vulcan.cognition.planner import Planner
from vulcan.skills.pilot import skill as pilot_skill
from vulcan.skills.pilot.backend import AppWindow, Control, PilotError
from vulcan.skills.pilot.skill import ClickTool, LookTool, TypeTool, match_control, split_app


class FakeBackend:
    def __init__(self) -> None:
        self.wins = [
            AppWindow("gnome-text-editor", "Notes.txt", active=False, handle="editor"),
            AppWindow("firefox", "VULCAN - Mozilla Firefox", active=True, handle="hud"),
            AppWindow("nautilus", "Downloads", active=False, handle="files"),
        ]
        self.tree = {
            "editor": [
                Control("_Save", "push button", ["click"]),
                Control("Save As…", "menu item", ["click"]),
                Control("Open", "push button", ["click"]),
                Control("Search", "text", ["activate"], editable=True),
                Control("Body", "text", [], editable=True, multi_line=True),
                Control("Password", "password text", [], editable=True, password=True),
                Control("Delete line", "menu item", ["click"]),
                Control("Delete file", "menu item", ["click"]),
                Control("OK", "label", []),
                Control("OK", "push button", ["click"]),
            ],
            "hud": [Control("Approve", "push button", ["click"])],
            "files": [Control("Sign in with Google", "link", ["jump"])],
        }
        self.done: list[tuple[str, str, str]] = []
        self.closed = False

    def windows(self) -> list[AppWindow]:
        return self.wins

    def controls(self, window: AppWindow) -> list[Control]:
        return self.tree[window.handle]

    def activate(self, control: Control) -> str:
        self.done.append(("activate", control.name, ""))
        return control.actions[0]

    def enter_text(self, control: Control, text: str) -> str:
        self.done.append(("text", control.name, text))
        return "inserted" if control.multi_line else "replaced"

    def close(self) -> None:
        self.closed = True


def tools(backend: FakeBackend) -> tuple[LookTool, ClickTool, TypeTool, list[float]]:
    waited: list[float] = []
    return (
        LookTool(lambda: backend, waited.append),
        ClickTool(lambda: backend, waited.append),
        TypeTool(lambda: backend, waited.append),
        waited,
    )


# --- matching ---


def test_split_app_only_when_the_words_name_an_open_app() -> None:
    wins = FakeBackend().wins
    assert split_app("Save in text editor", wins)[0] == "Save"
    assert split_app("Save in text editor", wins)[1] is wins[0]
    assert split_app("Sign in with Google", wins) == ("Sign in with Google", None)
    assert split_app("OK in Downloads", wins)[1] is wins[2]  # by window title


def test_match_acts_on_exact_names_only_and_refuses_ambiguity() -> None:
    controls = FakeBackend().tree["editor"]
    assert match_control(controls, "save", "click").name == "_Save"
    assert match_control(controls, "Save As", "click").name == "Save As…"
    assert match_control(controls, "the OK button", "click").role == "push button"
    assert match_control(controls, "search field", "type").name == "Search"
    with pytest.raises(PilotError, match='Did you mean "Delete line", "Delete file"'):
        match_control(controls, "delete", "click")
    with pytest.raises(PilotError, match="More than one"):
        match_control(controls + [Control("Open", "menu item", ["click"])], "open", "click")
    with pytest.raises(PilotError, match="no clickable control"):
        match_control(controls, "Print", "click")
    with pytest.raises(PilotError, match="no text control"):
        match_control(controls, "Open", "type")


# --- the tools ---


def test_click_in_a_named_app_runs_its_own_action_without_waiting() -> None:
    backend = FakeBackend()
    _, click, _, waited = tools(backend)
    reply = click.execute({"target": "Save in text editor"})
    assert reply == ('Done: click on the "_Save" push button in gnome-text-editor ("Notes.txt").')
    assert backend.done == [("activate", "_Save", "")] and waited == [] and backend.closed


def test_without_an_app_it_waits_then_uses_the_window_in_front() -> None:
    backend = FakeBackend()
    backend.wins[1].active = False
    backend.wins[2].active = True
    _, click, _, waited = tools(backend)
    assert click.execute({"target": "sign in with google"}).startswith("Done: jump on")
    assert waited == [3]
    click.execute({"target": "sign in with google", "delay_seconds": 99})
    assert waited == [3, 10]


def test_vulcans_own_window_is_never_operated() -> None:
    backend = FakeBackend()  # The HUD is in front.
    look, click, _, _ = tools(backend)
    assert "Vulcan's own window" in click.execute({"target": "Approve"})
    assert "Vulcan's own window" in click.execute({"target": "Approve in firefox"})
    assert "Vulcan's own window" in look.execute({})
    assert backend.done == []


def test_typing_replaces_a_field_inserts_in_a_document_and_never_a_password() -> None:
    backend = FakeBackend()
    _, _, type_, _ = tools(backend)
    assert "5 characters put in" in type_.execute(
        {"text": "hello", "field": "Search in text editor"}
    )
    assert "added at the cursor" in type_.execute({"text": "more", "field": "Body in text editor"})
    assert "never type into password" in type_.execute(
        {"text": "hunter2", "field": "Password in text editor"}
    )
    assert backend.done == [("text", "Search", "hello"), ("text", "Body", "more")]
    assert "more than" in type_.execute({"text": "x" * 3000, "field": "Search in text editor"})


def test_look_lists_names_and_roles_but_no_field_contents() -> None:
    backend = FakeBackend()
    look, _, _, _ = tools(backend)
    reply = look.execute({"app": "text editor"})
    assert reply.startswith('Controls in gnome-text-editor ("Notes.txt"):')
    assert "- Search (text)" in reply and "password field, never typed into" in reply
    assert "No open window" in look.execute({"app": "gimp"})


def test_errors_are_reported_not_raised() -> None:
    def broken() -> Any:
        raise PilotError("Operating apps works on Linux and Windows only.")

    assert ClickTool(broken).execute({"target": "x"}) == (
        "Couldn't operate the app: Operating apps works on Linux and Windows only."
    )
    backend = FakeBackend()
    backend.activate = lambda _c: (_ for _ in ()).throw(TimeoutError("hung"))  # type: ignore
    _, click, _, _ = tools(backend)
    assert click.execute({"target": "Open in text editor"}) == (
        "Couldn't operate the app: TimeoutError: hung"
    )
    assert backend.closed


def test_the_model_is_never_offered_these_tools() -> None:
    backend = FakeBackend()
    assert all(t.parameters is None for t in tools(backend)[:3])


# --- the planner ---


@pytest.mark.parametrize(
    ("text", "arguments"),
    [
        ("what can I click", {"capability": "pilot.look", "app": ""}),
        ("What can you click in Firefox?", {"capability": "pilot.look", "app": "Firefox"}),
        ("show me the controls in gedit", {"capability": "pilot.look", "app": "gedit"}),
        ("click Save", {"capability": "pilot.click", "target": "Save"}),
        (
            "Click on the OK button in gedit.",
            {"capability": "pilot.click", "target": "the OK button in gedit"},
        ),
        (
            'type "walk into town" into Search in Firefox',
            {"capability": "pilot.type", "text": "walk into town", "field": "Search in Firefox"},
        ),
    ],
)
def test_planner_maps_pilot_phrases(text: str, arguments: dict[str, Any]) -> None:
    decision = Planner(FakeInference()).make_decision(text)
    assert decision.decision_type == DecisionType.EXECUTE_CAPABILITY
    assert decision.arguments == arguments


@pytest.mark.parametrize(
    "text", ["clicking sounds in my car", "type of dog is best?", "what can I do"]
)
def test_planner_leaves_other_messages_alone(text: str) -> None:
    decision = Planner(FakeInference()).make_decision(text)
    assert decision.decision_type == DecisionType.DIRECT_RESPONSE


# --- the whole core ---


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    return tmp_path


class Hud:
    """Stands in for the HUD: answers approval requests in turn."""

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


@pytest.mark.usefixtures("env")
def test_every_step_asks_first_and_needs_no_model_call(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = FakeBackend()
    monkeypatch.setattr(pilot_skill, "default_backend", lambda: backend)
    fake = FakeInference()
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    hud = Hud(core)
    try:
        assert "disabled" in core.router.process_input("click Save in text editor")
        core.permissions.set_enabled("pilot", True)
        core.permissions.set_auto_tools(True)  # doesn't cover operating apps
        hud.answers += [False, True, True]
        assert "You denied it" in core.router.process_input("click Save in text editor")
        assert backend.done == []
        reply = core.router.process_input("click Save in text editor")
        assert reply.startswith('Done: click on the "_Save" push button')
        reply = core.router.process_input("type hello into Search in text editor")
        assert reply.startswith("Done: 5 characters put in")
        assert [m["capability"] for m in hud.shown] == ["pilot.click"] * 2 + ["pilot.type"]
        assert {tuple(m["permissions"]) for m in hud.shown} == {("ui.control",)}
        assert hud.shown[1]["arguments"] == {"target": "Save in text editor"}
        assert hud.shown[2]["arguments"] == {"text": "hello", "field": "Search in text editor"}
        assert fake.chat_requests == []
    finally:
        core.shutdown()
