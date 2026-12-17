"""The stop key (bridge, provider, router, approvals, workflows, python -m vulcan.stop) and the
system check (vulcan/services/system_check.py)."""

import json
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.fakes import TEST_TOKEN, EmptyChroma, FakeInference, signed_in_client
from vulcan import stop as stop_cli
from vulcan.app import Core, build_core
from vulcan.bridge import create_app
from vulcan.bridge import server as bridge_server
from vulcan.config import ModelConfig
from vulcan.core.approvals import ApprovalBroker
from vulcan.core.exceptions import ReplyStopped
from vulcan.services import system_check as sc
from vulcan.services.inference import InferenceRequest, InferenceStreamChunk, OllamaProvider

WS_URL = "ws://localhost/ws"


@pytest.fixture
def temp_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    return tmp_path


def _start(fake: FakeInference) -> tuple[Core, TestClient]:
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    return core, signed_in_client(create_app(core, token=TEST_TOKEN))


def _read_until(ws: Any, msg_type: str, msg_id: str | None = None) -> list[dict[str, Any]]:
    received = []
    while True:
        message = ws.receive_json()
        received.append(message)
        if message["type"] == msg_type and (msg_id is None or message.get("id") == msg_id):
            return received


# --- the stop key in the bridge ---


def test_stop_ends_the_reply_where_it_is_and_tells_every_hud(temp_memory: Path) -> None:
    _ = temp_memory
    gate = threading.Semaphore(0)
    fake = FakeInference(tokens=["One", " two", " three", " four."], gate=gate)
    core, client = _start(fake)
    try:
        with client.websocket_connect(WS_URL) as ws:
            ws.send_json({"type": "user_message", "id": "m1", "text": "Count for me"})
            gate.release()
            _read_until(ws, "token", "m1")
            ws.send_json({"type": "stop", "id": "s1", "source": "button"})
            stopped = _read_until(ws, "stopped")[-1]
            assert stopped["source"] == "button"
            assert stopped["approvals_denied"] == 0
            for _ in range(10):  # let the next token through: the reply sees the stop
                gate.release()
            received = _read_until(ws, "reply_end", "m1")
            end = received[-1]
            text = "".join(m["text"] for m in received if m["type"] == "token")
        assert end.get("stopped") is True
        assert "four" not in text
        core.wait_for_background_tasks(timeout=5)
        # The partial reply stays in the chat, but no memories come from a cut-off reply.
        assert fake.extraction_requests == []
        session = core.router.session_manager.get_active_session()
        assert session is not None
        assert session.turns[-1].assistant_message.content.startswith("One")
    finally:
        core.shutdown()


def test_a_reply_after_a_stop_runs_normally(temp_memory: Path) -> None:
    _ = temp_memory
    core, client = _start(FakeInference(tokens=["Fine", "."]))
    try:
        with client.websocket_connect(WS_URL) as ws:
            ws.send_json({"type": "stop", "id": "s1"})
            _read_until(ws, "stopped")
            ws.send_json({"type": "user_message", "id": "m2", "text": "Hello"})
            received = _read_until(ws, "reply_end", "m2")
        assert "stopped" not in received[-1]
        assert "".join(m["text"] for m in received if m["type"] == "token") == "Fine."
    finally:
        core.shutdown()


def test_stop_route_needs_the_token_and_reports_what_it_stopped(temp_memory: Path) -> None:
    _ = temp_memory
    core, client = _start(FakeInference())
    try:
        assert client.post("/stop").status_code == 200
        body = client.post("/stop?source=key").json()
        assert set(body) == {"reply_stopped", "approvals_denied", "workflows_paused"}
        stranger = TestClient(create_app(core, token=TEST_TOKEN), base_url="http://localhost")
        assert stranger.post("/stop").status_code == 401
        foreign = client.post("/stop", headers={"origin": "http://evil.example"})
        assert foreign.status_code == 403
    finally:
        core.shutdown()


def test_the_global_key_reaches_the_bridge_with_the_workspace_token(
    temp_memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The command's copies of the bridge's names must stay the same.
    assert stop_cli.BIND_HOST == bridge_server.BIND_HOST
    assert stop_cli.COOKIE_NAME == bridge_server.COOKIE_NAME
    assert stop_cli.TOKEN_FILE == bridge_server.TOKEN_FILE
    workspace = temp_memory / "workspace"
    workspace.mkdir()
    (workspace / "bridge_token").write_text(TEST_TOKEN)
    seen: dict[str, Any] = {}

    class Answer:
        def __enter__(self) -> "Answer":
            return self

        def __exit__(self, *_: Any) -> None:
            return None

        def read(self) -> bytes:
            return b'{"reply_stopped": true}'

    def urlopen(request: Any, **_: Any) -> Answer:
        seen["url"] = request.full_url
        seen["cookie"] = request.get_header("Cookie")
        seen["method"] = request.get_method()
        return Answer()

    monkeypatch.setattr(stop_cli.urllib.request, "urlopen", urlopen)
    assert stop_cli.main([]) == 0
    assert seen["method"] == "POST"
    assert seen["url"].startswith("http://127.0.0.1:") and "/stop" in seen["url"]
    assert seen["cookie"] == f"vulcan_token={TEST_TOKEN}"


def test_the_global_key_says_so_when_vulcan_is_not_running(
    temp_memory: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = temp_memory
    assert stop_cli.main([]) == 1
    assert "isn't running" in capsys.readouterr().err
    assert stop_cli.main(["bogus"]) == 2


def test_install_adds_a_gnome_shortcut_and_remove_takes_it_away(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stop_cli.sys, "platform", "linux")
    state = {"list": "@as []", "keys": {}}

    def gsettings(*args: str) -> str:
        if args[0] == "get":
            return state["list"]
        if args[0] == "set" and args[2] == "custom-keybindings":
            state["list"] = args[3]
        elif args[0] == "set":
            state["keys"][args[2]] = args[3]
        elif args[0] == "reset-recursively":
            state["keys"] = {}
        return ""

    monkeypatch.setattr(stop_cli, "_gsettings", gsettings)
    assert "Ctrl+Alt+S" in stop_cli.install()
    assert stop_cli.parse_gsettings_list(state["list"]) == [stop_cli.GNOME_PATH]
    assert state["keys"]["binding"] == "<Control><Alt>s"
    assert state["keys"]["command"].endswith("-m vulcan.stop")
    stop_cli.install()  # twice: still one entry
    assert stop_cli.parse_gsettings_list(state["list"]) == [stop_cli.GNOME_PATH]
    assert stop_cli.remove() == "Removed the stop key."
    assert stop_cli.parse_gsettings_list(state["list"]) == []
    assert stop_cli.remove() == "There was no stop key to remove."


def test_parse_gsettings_list_keeps_other_shortcuts() -> None:
    assert stop_cli.parse_gsettings_list("@as []") == []
    assert stop_cli.parse_gsettings_list("['/a/', '/b/']\n") == ["/a/", "/b/"]


# --- approvals and workflows ---


def test_deny_all_denies_what_waits_and_still_asks_new_requests() -> None:
    broker = ApprovalBroker(timeout_seconds=5)
    broker.set_listener(lambda _message: True)
    results: list[tuple[bool, str]] = []
    waiter = threading.Thread(
        target=lambda: results.append(broker.request("terminal.run", ["terminal.run"], {}))
    )
    waiter.start()
    deadline = time.monotonic() + 5
    while not broker.pending_requests() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert broker.deny_all() == 1
    waiter.join(5)
    assert results == [(False, "You pressed stop, so it was denied.")]
    assert broker.deny_all() == 0
    # Not closed: a later action is asked as usual.
    later = threading.Thread(target=lambda: broker.request("x.run", ["x.run"], {}))
    later.start()
    while not broker.pending_requests() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(broker.pending_requests()) == 1
    broker.close()
    later.join(5)


def test_stop_pauses_running_workflows(temp_memory: Path) -> None:
    _ = temp_memory
    core = build_core(inference_provider=FakeInference(), chroma_service=EmptyChroma())
    try:
        workflows = core.workflows
        workflows.stop()  # no step runs, so the workflow stays "running"
        from vulcan.cognition.workflows import Step

        wf = workflows.start(
            "Count",
            [Step(step_id="1", title="a", capability="x.read", arguments={}, depends_on=[])],
        )
        assert wf.status == "running"
        assert workflows.pause_running() == 1
        assert workflows.get(wf.id).status == "paused"  # type: ignore[union-attr]
        assert workflows.pause_running() == 0
    finally:
        core.shutdown()


# --- Ollama provider ---


def _provider(lines: list[dict[str, Any]], gate: threading.Event | None = None) -> OllamaProvider:
    def body() -> Iterator[bytes]:
        for i, line in enumerate(lines):
            if i == 1 and gate is not None:
                gate.wait(5)
            yield (json.dumps(line) + "\n").encode()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/chat":
            return httpx.Response(200, content=body())
        return httpx.Response(200, text="Ollama is running")

    provider = OllamaProvider(ModelConfig())
    provider._http = httpx.Client(transport=httpx.MockTransport(handler))
    return provider


CHAT = [
    {"message": {"content": "One"}, "done": False},
    {"message": {"content": " two"}, "done": False},
    {"message": {"content": ""}, "done": True},
]


def _request() -> InferenceRequest:
    return InferenceRequest(model="m", prompt="hi")


def test_stop_reply_ends_the_stream_with_reply_stopped() -> None:
    gate = threading.Event()
    provider = _provider(CHAT, gate)
    provider.begin_reply()
    chunks = provider.stream(_request())
    first = next(chunks)
    assert first.content == "One"
    assert provider.stop_reply() is True
    gate.set()
    with pytest.raises(ReplyStopped):
        list(chunks)


def test_a_stop_before_the_reply_starts_stops_it_and_begin_reply_clears_it() -> None:
    provider = _provider(CHAT)
    assert provider.stop_reply() is False  # nothing streaming
    with pytest.raises(ReplyStopped):
        next(provider.stream(_request()))
    provider.begin_reply()
    text = "".join(c.content for c in provider.stream(_request()))
    assert text == "One two"


def test_stop_reply_leaves_background_requests_alone() -> None:
    provider = _provider(CHAT)
    provider.stop_reply()
    request = InferenceRequest(model="m", prompt="hi", metadata={"background": True})
    assert "".join(c.content for c in provider.stream(request)) == "One two"


class StoppedMidReply(FakeInference):
    def stream(self, request: InferenceRequest) -> Iterator[InferenceStreamChunk]:
        with self.lock:
            self.chat_requests.append(request)
        yield InferenceStreamChunk(content="Half")
        raise ReplyStopped("Stopped by the user.")


def test_the_router_treats_a_stopped_reply_as_cut_off_not_as_an_error(temp_memory: Path) -> None:
    _ = temp_memory
    fake = StoppedMidReply()
    core = build_core(inference_provider=fake, chroma_service=EmptyChroma())
    try:
        assert list(core.router.process_input_stream("Tell me a story")) == ["Half"]
        core.wait_for_background_tasks(timeout=5)
        assert fake.extraction_requests == []
        session = core.router.session_manager.get_active_session()
        assert session is not None
        assert session.turns[-1].assistant_message.content == "Half"
    finally:
        core.shutdown()


# --- the system check ---


@pytest.mark.parametrize(
    "said,expected",
    [
        ("System check", True),
        ("system check.", True),
        ("Vulcan, run a system check please", True),
        ("hey vulcan, check my computer", True),
        ("Can you do a health check?", True),
        ("check my email", False),
        ("system", False),
        ("what is a system check", False),
    ],
)
def test_system_check_phrases(said: str, expected: bool) -> None:
    assert sc.is_system_check(said) is expected


def test_nvme_smart_figures_are_read() -> None:
    healthy = {
        "model_name": "Samsung SSD",
        "smart_status": {"passed": True},
        "nvme_smart_health_information_log": {
            "critical_warning": 0,
            "media_errors": 0,
            "num_err_log_entries": 3,
            "percentage_used": 4,
            "temperature": 41,
            "unsafe_shutdowns": 12,
            "available_spare": 100,
            "available_spare_threshold": 10,
        },
    }
    status, details = sc.smart_summary(healthy)
    assert status == sc.OK
    assert "4% worn" in details[0] and "12 unsafe shutdowns" in details[0]
    failing = json.loads(json.dumps(healthy))
    failing["nvme_smart_health_information_log"]["media_errors"] = 7
    status, details = sc.smart_summary(failing)
    assert status == sc.BAD and any("7 media" in d for d in details)
    assert sc.smart_summary({"smart_status": {"passed": False}})[0] == sc.BAD


def test_linux_nvme_drives_report_state_and_pcie_errors(tmp_path: Path) -> None:
    ctrl = tmp_path / "nvme0"
    (ctrl / "device").mkdir(parents=True)
    (ctrl / "model").write_text("BIWIN CE480\n")
    (ctrl / "firmware_rev").write_text("1.4.6.48\n")
    (ctrl / "state").write_text("live\n")
    (ctrl / "device" / "aer_dev_correctable").write_text("RxErr 0\nTOTAL_ERR_COR 0\n")
    status, details = sc.linux_nvme_drives(tmp_path)
    assert status == sc.OK and details == ["BIWIN CE480 (firmware 1.4.6.48): live"]
    (ctrl / "device" / "aer_dev_correctable").write_text("RxErr 3\nTOTAL_ERR_COR 3\n")
    status, details = sc.linux_nvme_drives(tmp_path)
    assert status == sc.WARN and "3 corrected" in details[0]
    (ctrl / "state").write_text("resetting\n")
    assert sc.linux_nvme_drives(tmp_path)[0] == sc.BAD
    assert sc.linux_nvme_drives(tmp_path / "missing") == (sc.UNKNOWN, [])


def _completed(stdout: str, stderr: str = "", code: int = 0) -> Any:
    return subprocess.CompletedProcess([], code, stdout=stdout, stderr=stderr)


def test_kernel_log_errors_are_found(monkeypatch: pytest.MonkeyPatch) -> None:
    log = (
        "Dec 17 kernel: usb 1-2: device descriptor read error\n"
        "Dec 17 kernel: nvme nvme0: I/O 12 QID 3 timeout, reset controller\n"
        "Dec 17 kernel: Buffer I/O error on dev nvme0n1p2\n"
    )
    monkeypatch.setattr(sc, "_run", lambda *_, **__: _completed(log))
    status, lines, count = sc.linux_log_errors()
    assert count == 2 and status == sc.WARN
    assert "reset controller" in lines[0]
    monkeypatch.setattr(sc, "_run", lambda *_, **__: _completed(""))
    assert sc.linux_log_errors() == (sc.OK, [], 0)


def test_no_access_to_the_kernel_log_is_not_reported_as_no_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hint = "Hint: You are currently not seeing messages from other users and the system."
    monkeypatch.setattr(sc, "_run", lambda *_, **__: _completed("", hint))
    monkeypatch.setattr(sc.os, "name", "posix")
    check = sc.check_drive_log()
    assert check.status == sc.UNKNOWN and "adm group" in check.summary


def test_windows_event_log_errors_are_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    events = [
        {"Time": "Wed 14:02", "Source": "stornvme", "Id": 129, "Text": "Reset to device"},
        {"Time": "Wed 14:03", "Source": "disk", "Id": 153, "Text": "The IO operation was retried"},
    ]
    monkeypatch.setattr(sc, "_powershell", lambda _script: events)
    status, lines, count = sc.windows_log_errors()
    assert (status, count) == (sc.WARN, 2)
    assert lines[0] == "Wed 14:02 stornvme 129: Reset to device"
    monkeypatch.setattr(sc, "_powershell", lambda _script: None)
    assert sc.windows_log_errors() == (sc.OK, [], 0)


def test_windows_disk_health(monkeypatch: pytest.MonkeyPatch) -> None:
    disk = {"Name": "BIWIN CE480", "Health": "Warning", "Status": "OK", "Temp": 61, "Wear": 3}
    monkeypatch.setattr(sc, "_powershell", lambda _script: disk)
    status, details = sc.windows_disks()
    assert status == sc.WARN and details == ["BIWIN CE480: Warning, OK, 61°C, 3% worn"]


def test_ollama_down_is_a_problem() -> None:
    check = sc.check_ollama("http://127.0.0.1:9", "qwen3")
    assert check.status == sc.BAD and "not answering" in check.summary


def test_one_broken_check_does_not_stop_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> sc.Check:
        raise RuntimeError("sensor exploded")

    monkeypatch.setattr(sc, "check_temperatures", broken)
    monkeypatch.setattr(
        sc, "check_drives", lambda: sc.Check("drives", "Drive health", "ok", "fine")
    )
    monkeypatch.setattr(sc, "check_drive_log", lambda: sc.Check("drive_log", "Log", "ok", "none"))
    monkeypatch.setattr(
        sc, "check_ollama", lambda *_: sc.Check("ollama", "Ollama", "ok", "running")
    )
    report = sc.run_system_check(str(tmp_path), "http://127.0.0.1:9", "m")
    ids = [c["id"] for c in report["checks"]]
    assert ids == ["cpu", "ram", "disk", "temps", "drives", "drive_log", "ollama"]
    temps = report["checks"][3]
    assert temps["status"] == sc.UNKNOWN and "sensor exploded" in temps["summary"]
    text = sc.describe(report)
    assert text.startswith("System check:")
    assert "Temperatures" in text


def test_describe_puts_problems_first_with_their_details() -> None:
    report = {
        "took_ms": 1200,
        "checks": [
            {"id": "cpu", "name": "CPU", "status": "ok", "summary": "5% busy", "details": []},
            {
                "id": "drive_log",
                "name": "Drive errors",
                "status": "bad",
                "summary": "6 entries",
                "details": ["stornvme 129: Reset to device"],
            },
        ],
    }
    text = sc.describe(report)
    assert text.splitlines()[0] == "System check: 1 thing to look at (Drive errors)."
    assert text.index("PROBLEM: Drive errors") < text.index("OK: CPU")
    assert "stornvme 129" in text


FAKE_REPORT = {
    "ran_at": 0,
    "took_ms": 5,
    "platform": "linux",
    "overall": "ok",
    "checks": [{"id": "cpu", "name": "CPU", "status": "ok", "summary": "5% busy", "details": []}],
}


def test_saying_system_check_answers_without_the_model(
    temp_memory: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = temp_memory
    monkeypatch.setattr(bridge_server, "run_system_check", lambda *_: FAKE_REPORT)
    fake = FakeInference()
    core, client = _start(fake)
    try:
        with client.websocket_connect(WS_URL) as ws:
            ws.send_json({"type": "user_message", "id": "c1", "text": "Vulcan, system check"})
            received = _read_until(ws, "reply_end", "c1")
        text = "".join(m["text"] for m in received if m["type"] == "token")
        assert text.startswith("System check: everything looks fine.")
        assert any(m["type"] == "system_check" for m in received)
        assert fake.chat_requests == []
    finally:
        core.shutdown()


def test_hud_system_check_route(temp_memory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = temp_memory
    from vulcan.bridge import hud_routes

    monkeypatch.setattr(hud_routes, "run_system_check", lambda *_: FAKE_REPORT)
    core, client = _start(FakeInference())
    try:
        assert client.get("/hud/system_check").json() == FAKE_REPORT
        stranger = TestClient(create_app(core, token=TEST_TOKEN), base_url="http://localhost")
        assert stranger.get("/hud/system_check").status_code == 401
    finally:
        core.shutdown()


def test_the_real_check_runs_here_without_raising(tmp_path: Path) -> None:
    report = sc.run_system_check(str(tmp_path), "http://127.0.0.1:9", "m")
    assert {c["status"] for c in report["checks"]} <= {sc.OK, sc.WARN, sc.BAD, sc.UNKNOWN}
    assert report["took_ms"] < 30000


# --- "Vulcan, stop" in voice.js ---

VOICE_JS = Path(__file__).resolve().parents[1] / "vulcan" / "bridge" / "static" / "voice.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_stop_commands_are_recognised() -> None:
    script = (
        "global.window = {}; global.performance = { now: () => 0 };"
        f"require({json.dumps(str(VOICE_JS))});"
        "const { isStopCommand } = window.VulcanVoice._internals;"
        "process.stdout.write(JSON.stringify(JSON.parse(process.argv[1]).map(isStopCommand)));"
    )
    said = {
        "Stop.": True,
        "stop talking": True,
        "Cancel that!": True,
        "never mind": True,
        "Be quiet please": True,
        "stop the music": False,
        "How do I stop a timer?": False,
    }
    out = subprocess.run(
        ["node", "-e", script, json.dumps(list(said))],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
    assert dict(zip(said, json.loads(out), strict=True)) == said
