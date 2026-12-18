"""Tests for quick answers (maths, units, time), lists, the clipboard skill and phone access
over Tailscale."""

import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.fakes import TEST_TOKEN, EmptyChroma, FakeInference, signed_in_client
from vulcan.app import Core, build_core
from vulcan.bridge import create_app
from vulcan.bridge.server import phone_link, phone_origin_ok
from vulcan.cognition.models import DecisionType
from vulcan.cognition.planner import Planner, clipboard_request
from vulcan.cognition.quick import answer_quick, parse_quick
from vulcan.config.settings import SETTINGS, coerce
from vulcan.core.models import AskModel
from vulcan.core.permissions import is_consequential
from vulcan.services.lists import ListService, parse_command
from vulcan.skills.clipboard import skill as clipboard_skill
from vulcan.skills.clipboard.skill import ClipboardError, ReadClipboardTool


@pytest.fixture
def temp_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    return tmp_path


def _quick(text: str) -> str | None:
    command = parse_quick(text)
    return None if command is None else answer_quick(command)


# --- quick answers ---


@pytest.mark.parametrize(
    ("said", "answer"),
    [
        ("what's 15% of 240", "36."),
        ("12 times 7", "84."),
        ("Vulcan, what's 12 * 7?", "84."),
        ("calculate (3 + 4) * 2", "14."),
        ("2 to the power of 10", "1,024."),
        ("square root of 81", "9."),
        ("what is 10 / 3", "3.333333333."),
        ("1,000 + 250", "1,250."),
        ("what is 0.1 + 0.2", "0.3."),
        ("10 divided by 0", "That divides by zero, so there's no answer."),
        ("9 ** 9 ** 9", "That power is too big to work out."),
        ("convert 5 miles to km", "5 miles is 8.0467 kilometres."),
        ("3.5 kg in pounds", "3.5 kilograms is 7.7162 pounds."),
        ("100 km/h in mph", "100 km/h is 62.1371 mph."),
        ("70 f in c", "70 °F is 21.11 °C."),
        ("0 c to f", "0 °C is 32 °F."),
        ("how many cups in a liter", "1 litre is 4.2268 cups."),
        ("how many feet are in 3 meters", "3 metres is 9.8425 feet."),
        ("5 kg in km", "I can't convert mass to length."),
    ],
)
def test_quick_answers(said: str, answer: str) -> None:
    assert _quick(said) == answer


@pytest.mark.parametrize(
    "said",
    [
        "hello there",
        "what is love",
        "what is a dog",
        "open firefox",
        "-5",
        "555-1234",
        "play 2 songs",
        "set a timer for 10 minutes",
        "what's the weather",
        "remind me at 5 to call mum",
        "2 cups in a bowl",
        "__import__('os').system('ls')",
    ],
)
def test_other_messages_are_not_quick_answers(said: str) -> None:
    assert parse_quick(said) is None


def test_time_and_date() -> None:
    # 18 December 2026, 05:07 UTC: a Friday, 10:37 AM in India, the evening before in New York.
    now = lambda: datetime(2026, 12, 18, 5, 7, tzinfo=UTC)  # noqa: E731
    assert parse_quick("What time is it in Tokyo?") == {"action": "time", "place": "tokyo"}
    assert answer_quick({"action": "time", "place": ""}, now) == "It's 5:07 AM, Friday."
    assert (
        answer_quick({"action": "time", "place": "pune"}, now) == "It's 10:37 AM (Friday) in Pune."
    )
    assert (
        answer_quick({"action": "time", "place": "new york"}, now)
        == "It's 12:07 AM (Friday) in New York."
    )
    assert (
        answer_quick({"action": "time", "place": "los angeles"}, now)
        == "It's 9:07 PM yesterday (Thursday) in Los Angeles."
    )
    assert "don't know the time zone for Narnia" in answer_quick(
        {"action": "time", "place": "narnia"}, now
    )
    assert parse_quick("what's the date") == {"action": "date"}
    assert parse_quick("what day is it today") == {"action": "date"}
    assert answer_quick({"action": "date"}, now) == "Today is Friday, 18 December 2026."


def test_planner_routes_quick_answers_and_lists_before_the_model() -> None:
    decision = Planner.instant_decision("what's 15% of 240")
    assert decision is not None and decision.decision_type == DecisionType.QUICK_ANSWER
    decision = Planner.instant_decision("add milk to my shopping list")
    assert decision is not None and decision.decision_type == DecisionType.LISTS
    assert Planner.instant_decision("tell me about lists") is None


# --- lists ---


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        (
            "Add milk, eggs and bread to my shopping list",
            {"action": "add", "list": "shopping", "items": ["milk", "eggs", "bread"]},
        ),
        (
            "add salt and pepper to my grocery list",
            {"action": "add", "list": "shopping", "items": ["salt and pepper"]},
        ),
        (
            "put call the bank on my to-do list",
            {"action": "add", "list": "to-do", "items": ["call the bank"]},
        ),
        (
            "Vulcan, add sunscreen to my packing list please",
            {"action": "add", "list": "packing", "items": ["sunscreen"]},
        ),
        ("add pens to my list", {"action": "add", "list": "to-do", "items": ["pens"]}),
        ("What's on my shopping list?", {"action": "show", "list": "shopping"}),
        ("read my todo list", {"action": "show", "list": "to-do"}),
        ("my shopping list", {"action": "show", "list": "shopping"}),
        (
            "cross eggs off my shopping list",
            {"action": "remove", "list": "shopping", "items": ["eggs"]},
        ),
        (
            "remove item 2 from my to do list",
            {"action": "remove", "list": "to-do", "items": ["item 2"]},
        ),
        ("clear my shopping list", {"action": "clear", "list": "shopping"}),
        ("what lists do I have", {"action": "lists"}),
    ],
)
def test_list_phrases(said: str, expected: dict[str, Any]) -> None:
    assert parse_command(said) == expected


@pytest.mark.parametrize(
    "said",
    [
        "add a new tab",
        "add to note ideas: a b",
        "remind me to add milk to my list",
        "list reminders",
    ],
)
def test_other_messages_are_not_list_commands(said: str) -> None:
    assert parse_command(said) is None


def test_list_service_keeps_lists_on_disk(tmp_path: Path) -> None:
    lists = ListService(tmp_path)
    say = lambda text: lists.handle(parse_command(text) or {})  # noqa: E731
    assert say("what's on my shopping list") == "Your shopping list is empty."
    assert say("add milk, eggs and bread to my shopping list") == (
        "Added milk, eggs and bread to your shopping list. It has 3 items."
    )
    assert say("add Milk and butter to my shopping list") == (
        "Added butter to your shopping list. Milk was already on it. It has 4 items."
    )
    assert say("cross eggs off my shopping list") == (
        "Removed eggs from your shopping list. 3 items left."
    )
    assert say("remove item 1 and cheese from my shopping list") == (
        "Removed milk from your shopping list. I couldn't find cheese on it. 2 items left."
    )
    # A new service (after a restart) reads the same file.
    again = ListService(tmp_path)
    assert again.handle({"action": "show", "list": "shopping"}) == (
        "Your shopping list (2):\n1. bread\n2. butter"
    )
    assert again.snapshot() == {"shopping": ["bread", "butter"]}
    assert "bread and butter, in case you want" in again.handle(
        {"action": "clear", "list": "shopping"}
    )
    assert again.handle({"action": "lists"}).startswith("You have no lists yet.")


def test_core_answers_quick_questions_and_lists_without_the_model(
    temp_memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = temp_memory
    inference = FakeInference()
    core = build_core(inference_provider=inference, chroma_service=EmptyChroma())
    assembled: list[str] = []
    original = core.router.context_pipeline.assemble
    monkeypatch.setattr(
        core.router.context_pipeline,
        "assemble",
        lambda *a, **k: assembled.append("x") or original(*a, **k),
    )
    try:
        started = time.perf_counter()
        assert core.router.process_input("what's 15% of 240") == "36."
        assert "".join(core.router.process_input_stream("5 miles in km")) == (
            "5 miles is 8.0467 kilometres."
        )
        assert core.router.process_input("add milk to my shopping list").startswith("Added milk")
        assert time.perf_counter() - started < 1.0
        assert core.lists is not None and core.lists.snapshot() == {"shopping": ["milk"]}
        assert inference.chat_requests == []
        assert assembled == []
        core.router.wait_for_background_tasks(timeout=10)
        assert inference.extraction_requests == []
    finally:
        core.shutdown()


# --- clipboard ---


@pytest.mark.parametrize(
    ("said", "question"),
    [
        ("explain my clipboard", ""),
        ("Explain my clipboard: what does this error mean?", "what does this error mean?"),
        ("what did I copy?", ""),
        ("what's on my clipboard", ""),
        ("summarize my clipboard", "Summarize it briefly."),
        ("summarize my clipboard in two lines", "Summarize it in two lines"),
        ("translate my clipboard to Hindi", "Translate it to Hindi"),
        ("explain my clipboard manager settings", None),
        ("tell me about clipboards", None),
    ],
)
def test_clipboard_phrases(said: str, question: str | None) -> None:
    assert clipboard_request(said) == question


def test_clipboard_permission_is_read_only() -> None:
    assert not is_consequential("clipboard.read")


def test_clipboard_text_goes_to_the_model_with_secrets_hidden() -> None:
    copied = "Traceback: KeyError 'user'\npassword: hunter2hunter2"
    result = ReadClipboardTool(reader=lambda: copied).execute({"question": "what broke?"})
    assert isinstance(result, AskModel)
    assert "KeyError 'user'" in result.prompt
    assert "hunter2hunter2" not in result.prompt
    assert "<<<UNTRUSTED clipboard" in result.prompt
    assert "what broke?" in result.prompt
    assert "1 secret hidden (password)" in result.summary
    assert result.remember is False


def test_clipboard_problems_are_reported() -> None:
    assert "no text" in ReadClipboardTool(reader=lambda: "  \n").execute({})

    def broken() -> str:
        raise ClipboardError("No clipboard program found. Install one with: sudo apt install xclip")

    assert "sudo apt install xclip" in ReadClipboardTool(reader=broken).execute({})


def test_clipboard_reads_with_the_first_program_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clipboard_skill.sys, "platform", "linux")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(
        clipboard_skill.shutil, "which", lambda name: "/usr/bin/xclip" if name == "xclip" else None
    )
    ran: list[list[str]] = []

    class Done:
        returncode = 0
        stdout = b"copied text"
        stderr = b""

    monkeypatch.setattr(
        clipboard_skill.subprocess, "run", lambda command, **_k: ran.append(command) or Done()
    )
    assert clipboard_skill.read_clipboard() == "copied text"
    assert ran == [["xclip", "-selection", "clipboard", "-out"]]
    monkeypatch.setattr(clipboard_skill.shutil, "which", lambda _name: None)
    with pytest.raises(ClipboardError, match="wl-clipboard"):
        clipboard_skill.read_clipboard()


def test_core_reads_the_clipboard_without_a_pop_up(
    temp_memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = temp_memory
    monkeypatch.setattr(clipboard_skill, "read_clipboard", lambda: "def f(): return 1")
    inference = FakeInference(tokens=["It", " returns", " 1."])
    core = build_core(inference_provider=inference, chroma_service=EmptyChroma())
    asked: list[dict[str, Any]] = []
    core.approvals.set_listener(lambda m: asked.append(m) or True)
    try:
        assert "disabled" in core.router.process_input("explain my clipboard")
        core.permissions.set_enabled("clipboard", True)
        assert core.router.process_input("explain my clipboard") == "It returns 1."
        assert asked == []
        assert len(inference.chat_requests) == 1
    finally:
        core.shutdown()


# --- phone access ---


def test_phone_origin_is_only_https_and_the_exact_name() -> None:
    host = "sgthinkpadt14.tail1234.ts.net"
    assert phone_origin_ok(f"https://{host}", host)
    assert phone_origin_ok(f"https://{host}:8443", host)
    assert not phone_origin_ok(f"http://{host}", host)
    assert not phone_origin_ok(f"https://evil.{host}.example.com", host)
    assert not phone_origin_ok("https://other.tail1234.ts.net", host)
    assert not phone_origin_ok(f"https://{host}", "")
    assert not phone_origin_ok(None, host)
    assert phone_link(host, "t0ken") == f"https://{host}/?token=t0ken"


def test_phone_host_setting_takes_only_a_tailscale_name() -> None:
    setting = next(s for s in SETTINGS if s.key == "bridge.phone_host")
    assert coerce(setting, "https://SGThinkPadT14.tail1234.ts.net/") == (
        "sgthinkpadt14.tail1234.ts.net"
    )
    assert coerce(setting, "") == ""
    for bad in ("example.com", "192.168.1.5", "attacker.ts.net.example.com"):
        with pytest.raises(ValueError, match="ts.net"):
            coerce(setting, bad)


@pytest.fixture
def phone_bridge(
    temp_memory: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Core, TestClient]]:
    _ = temp_memory
    monkeypatch.setenv("VULCAN_BRIDGE_PHONE_HOST", "sgthinkpadt14.tail1234.ts.net")
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    yield core, signed_in_client(create_app(core, token=TEST_TOKEN))
    core.shutdown()


def test_phone_reaches_the_hud_through_tailscale_serve(
    phone_bridge: tuple[Core, TestClient],
) -> None:
    _, client = phone_bridge
    host = "sgthinkpadt14.tail1234.ts.net"
    phone = {"host": host, "origin": f"https://{host}"}
    assert client.get("/status", headers=phone).status_code == 200
    assert client.get("/status", headers={"host": "attacker.example"}).status_code == 400
    with client.websocket_connect("ws://localhost/ws", headers=phone) as ws:
        assert ws.receive_json()["type"]
    info = client.get("/hud/phone").json()
    assert info["enabled"] is True
    assert info["url"] == f"https://{host}/?token={TEST_TOKEN}"
    assert info["qr_svg"] is None or info["qr_svg"].startswith("<svg")


def test_phone_access_is_off_by_default(temp_memory: Path) -> None:
    _ = temp_memory
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    try:
        client = signed_in_client(create_app(core, token=TEST_TOKEN))
        host = "sgthinkpadt14.tail1234.ts.net"
        assert client.get("/status", headers={"host": host}).status_code == 400
        assert client.get("/hud/phone").json() == {"enabled": False, "host": ""}
        unsigned = TestClient(create_app(core, token=TEST_TOKEN), base_url="http://localhost")
        assert unsigned.get("/hud/phone").status_code == 401
    finally:
        core.shutdown()


def test_hud_lists_endpoint(temp_memory: Path) -> None:
    _ = temp_memory
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    try:
        client = signed_in_client(create_app(core, token=TEST_TOKEN))
        assert client.get("/hud/lists").json() == {"lists": {}}
        core.router.process_input("add tea to my shopping list")
        assert client.get("/hud/lists").json() == {"lists": {"shopping": ["tea"]}}
    finally:
        core.shutdown()
