"""Tests for instant commands: the phrases, the controls and apps skills on Linux and Windows
(with fakes for the system), and the core running them with no model call."""

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from tests.fakes import EmptyChroma, FakeInference
from vulcan.app import build_core
from vulcan.cognition.instant import INSTANT_CAPABILITIES, parse_instant
from vulcan.cognition.models import DecisionType
from vulcan.cognition.planner import Planner
from vulcan.core.permissions import is_consequential
from vulcan.skills.apps import skill as apps_skill
from vulcan.skills.apps.finder import App, LinuxApps, best_match, matching_processes
from vulcan.skills.controls import skill as controls_skill
from vulcan.skills.controls.backends import (
    VK_MEDIA_PLAY_PAUSE,
    VK_VOLUME_DOWN,
    VK_VOLUME_MUTE,
    VK_VOLUME_UP,
    ControlError,
    LinuxControls,
    Volume,
    WindowsControls,
)
from vulcan.skills.controls.skill import ControlsSkill

# --- the phrases ---


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ("volume up", {"capability": "controls.volume", "action": "up", "value": 10}),
        (
            "Vulcan, turn the volume down by 20%!",
            {"capability": "controls.volume", "action": "down", "value": 20},
        ),
        ("louder please", {"capability": "controls.volume", "action": "up", "value": 10}),
        ("set volume to 40", {"capability": "controls.volume", "action": "set", "value": 40}),
        ("volume 150 percent", {"capability": "controls.volume", "action": "set", "value": 100}),
        ("mute the sound", {"capability": "controls.volume", "action": "mute"}),
        ("Unmute.", {"capability": "controls.volume", "action": "unmute"}),
        ("pause", {"capability": "controls.media", "action": "pause"}),
        ("stop the music", {"capability": "controls.media", "action": "pause"}),
        ("resume", {"capability": "controls.media", "action": "play"}),
        ("skip this song", {"capability": "controls.media", "action": "next"}),
        ("previous track", {"capability": "controls.media", "action": "previous"}),
        ("brightness up", {"capability": "controls.brightness", "action": "up", "value": 10}),
        ("dim the screen", {"capability": "controls.brightness", "action": "down", "value": 10}),
        (
            "set brightness to 70%",
            {"capability": "controls.brightness", "action": "set", "value": 70},
        ),
        ("lock my computer", {"capability": "controls.lock"}),
        ("open Firefox", {"capability": "apps.open", "app": "firefox"}),
        ("launch the spotify app", {"capability": "apps.open", "app": "spotify"}),
        ("close Opera GX", {"capability": "apps.close", "app": "opera gx"}),
    ],
)
def test_instant_phrases(said: str, expected: dict[str, Any]) -> None:
    assert parse_instant(said) == expected
    assert expected["capability"] in INSTANT_CAPABILITIES


@pytest.mark.parametrize(
    "said",
    [
        "stop",
        "next",
        "continue",
        "play some jazz",
        "what's the volume?",
        "open a new tab",
        "open up about it",
        "open the file notes.txt",
        "close my eyes",
        "open the door to the castle of the north",
        "lock the door",
        "tell me about volume knobs",
    ],
)
def test_other_messages_are_not_instant(said: str) -> None:
    assert parse_instant(said) is None


def test_planner_maps_instant_commands_and_needs_no_model() -> None:
    planner = Planner(FakeInference(online=False))
    decision = planner.make_decision("volume up")
    assert decision.decision_type == DecisionType.EXECUTE_CAPABILITY
    assert decision.arguments["capability"] == "controls.volume"
    assert planner.make_decision("hello").decision_type == DecisionType.MODEL_UNAVAILABLE


def test_device_controls_are_not_consequential_but_apps_are() -> None:
    assert not is_consequential("device.control")
    assert is_consequential("apps.manage")


# --- Linux controls ---


class FakeShell:
    """Records commands and answers them from a script of (prefix, output) pairs."""

    def __init__(self, answers: dict[str, str] | None = None, fail: set[str] | None = None):
        self.calls: list[list[str]] = []
        self.answers = answers or {}
        self.fail = fail or set()

    def __call__(self, args: list[str]) -> str:
        self.calls.append(args)
        joined = " ".join(args)
        for prefix in self.fail:
            if joined.startswith(prefix):
                raise ControlError(f"{args[0]} failed")
        for prefix, output in self.answers.items():
            if prefix in joined:
                return output
        return ""


def _which(*installed: str) -> Any:
    return lambda name: f"/usr/bin/{name}" if name in installed else None


def test_linux_volume_with_wpctl() -> None:
    shell = FakeShell({"get-volume": "Volume: 0.45\n"})
    controls = LinuxControls(shell, _which("wpctl", "pactl"))
    assert controls.volume("up", 10) == Volume(45, False)
    assert shell.calls[0] == ["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "10%+"]
    assert shell.calls[1] == ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"]
    shell.calls.clear()
    shell.answers = {"get-volume": "Volume: 0.45 [MUTED]\n"}
    assert controls.volume("mute", 10) == Volume(45, True)
    assert shell.calls[0] == ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"]


def test_linux_volume_falls_back_to_pactl_and_stays_within_100() -> None:
    shell = FakeShell(
        {"get-sink-volume": "Volume: front-left: 62259 /  95% / -1.34 dB", "get-sink-mute": "no"}
    )
    controls = LinuxControls(shell, _which("pactl"))
    controls.volume("up", 10)
    assert ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "100%"] in shell.calls


def test_linux_without_audio_tools_says_so() -> None:
    with pytest.raises(ControlError, match="wpctl"):
        LinuxControls(FakeShell(), _which()).volume("up", 10)


PLAYERS = "(['org.freedesktop.DBus', 'org.mpris.MediaPlayer2.spotify', "
PLAYERS += "'org.mpris.MediaPlayer2.firefox.instance_1_42'],)"


def test_linux_media_pauses_what_is_playing() -> None:
    class Shell(FakeShell):
        def __call__(self, args: list[str]) -> str:
            super().__call__(args)
            joined = " ".join(args)
            if "ListNames" in joined:
                return PLAYERS
            if "PlaybackStatus" in joined:
                return "(<'Playing'>,)" if "firefox" in joined else "(<'Paused'>,)"
            return ""

    shell = Shell()
    controls = LinuxControls(shell, _which("gdbus"))
    assert controls.media("pause") == "Firefox"
    sent = [c for c in shell.calls if c[-1].endswith(".Pause")]
    assert len(sent) == 1 and "org.mpris.MediaPlayer2.firefox.instance_1_42" in sent[0]

    shell.calls.clear()
    assert controls.media("next") == "Firefox"  # the one playing


def test_linux_media_without_players() -> None:
    controls = LinuxControls(
        FakeShell({"ListNames": "(['org.freedesktop.DBus'],)"}), _which("gdbus")
    )
    with pytest.raises(ControlError, match="No media player"):
        controls.media("play")


def _backlight(tmp_path: Path, name: str, kind: str, value: int, maximum: int) -> None:
    device = tmp_path / name
    device.mkdir()
    (device / "type").write_text(kind)
    (device / "brightness").write_text(str(value))
    (device / "max_brightness").write_text(str(maximum))


def test_linux_brightness_goes_through_logind(tmp_path: Path) -> None:
    _backlight(tmp_path, "intel_backlight", "raw", 500, 1000)
    _backlight(tmp_path, "acpi_video0", "firmware", 50, 100)
    shell = FakeShell()
    controls = LinuxControls(shell, _which("gdbus"), backlight_dir=tmp_path)
    assert controls.brightness("down", 10) == 40
    call = shell.calls[0]
    assert "--system" in call and "org.freedesktop.login1.Session.SetBrightness" in call
    assert call[-3:] == ["'backlight'", "'acpi_video0'", "uint32 40"]  # firmware first
    assert controls.brightness("set", 0) == 1  # never black


def test_linux_brightness_without_a_backlight(tmp_path: Path) -> None:
    with pytest.raises(ControlError, match="no screen backlight"):
        LinuxControls(FakeShell(), _which("gdbus"), backlight_dir=tmp_path).brightness("up", 10)


def test_linux_lock_tries_the_next_way() -> None:
    shell = FakeShell(fail={"loginctl"})
    LinuxControls(shell, _which("loginctl", "gdbus")).lock()
    assert shell.calls[0] == ["loginctl", "lock-session"]
    assert "org.gnome.ScreenSaver.Lock" in shell.calls[1]


# --- Windows controls ---


def test_windows_volume_and_media_use_the_keys() -> None:
    pressed: list[int] = []
    controls = WindowsControls(press=pressed.append, runner=FakeShell(), locker=lambda: None)
    controls.volume("up", 10)
    assert pressed == [VK_VOLUME_UP] * 5
    pressed.clear()
    assert controls.volume("set", 40) == Volume(40, False)
    assert pressed == [VK_VOLUME_DOWN] * 50 + [VK_VOLUME_UP] * 20
    pressed.clear()
    controls.volume("mute", 10)
    assert pressed == [VK_VOLUME_UP, VK_VOLUME_DOWN, VK_VOLUME_MUTE]
    pressed.clear()
    controls.media("pause")
    assert pressed == [VK_MEDIA_PLAY_PAUSE]


def test_windows_brightness_through_wmi() -> None:
    shell = FakeShell({"CurrentBrightness": "60\r\n"})
    controls = WindowsControls(press=lambda _c: None, runner=shell, locker=lambda: None)
    assert controls.brightness("up", 10) == 70
    assert "Brightness=70" in shell.calls[1][-1]


def test_windows_brightness_on_a_desktop_monitor() -> None:
    shell = FakeShell(fail={"powershell"})
    controls = WindowsControls(press=lambda _c: None, runner=shell, locker=lambda: None)
    with pytest.raises(ControlError, match="laptop screens"):
        controls.brightness("up", 10)


# --- the controls skill's replies ---


class FakeControls(WindowsControls):
    def __init__(self) -> None:
        super().__init__(press=lambda _c: None, runner=FakeShell(), locker=self._lock)
        self.locked = 0

    def _lock(self) -> None:
        self.locked += 1


def test_skill_replies() -> None:
    linux = LinuxControls(FakeShell({"get-volume": "Volume: 0.30"}), _which("wpctl"))
    tools = {t.name: t for t in ControlsSkill(lambda: linux).tools}
    assert tools["controls.volume"].execute({"action": "set", "value": 30}) == "Volume 30%."
    assert tools["controls.volume"].execute({"action": "dance"}).startswith("Unknown")

    fake = FakeControls()
    tools = {t.name: t for t in ControlsSkill(lambda: fake).tools}
    assert tools["controls.lock"].execute({}) == "Locked." and fake.locked == 1
    assert tools["controls.volume"].execute({"action": "up", "value": 10}) == "Volume up."
    assert tools["controls.media"].execute({"action": "pause"}) == "Play/pause pressed."


def test_skill_reports_errors_instead_of_crashing() -> None:
    broken = LinuxControls(FakeShell(), _which())
    tools = {t.name: t for t in ControlsSkill(lambda: broken).tools}
    assert tools["controls.volume"].execute({"action": "up"}).startswith("Couldn't do that:")


# --- apps ---


def _desktop(folder: Path, file: str, body: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / file).write_text("[Desktop Entry]\nType=Application\n" + body, encoding="utf-8")


@pytest.fixture
def app_dirs(tmp_path: Path) -> list[Path]:
    user, system = tmp_path / "user", tmp_path / "system"
    _desktop(system, "firefox.desktop", "Name=Firefox Web Browser\nExec=firefox %u\n")
    _desktop(
        system,
        "google-chrome.desktop",
        "Name=Google Chrome\nExec=/usr/bin/google-chrome-stable %U\nStartupWMClass=Google-chrome\n",
    )
    _desktop(
        system,
        "opera-gx_opera-gx.desktop",
        "Name=Opera GX\nExec=env BAMF_DESKTOP_FILE_HINT=x /snap/bin/opera-gx %U\n",
    )
    _desktop(
        system,
        "com.spotify.Client.desktop",
        "Name=Spotify\nExec=/usr/bin/flatpak run --branch=stable com.spotify.Client\n",
    )
    _desktop(system, "code.desktop", "Name=Visual Studio Code\nExec=/usr/share/code/code %F\n")
    _desktop(system, "hidden.desktop", "Name=Secret\nExec=secret\nNoDisplay=true\n")
    # The user's own copy hides the system's.
    _desktop(system, "org.gnome.Nautilus.desktop", "Name=Old Files\nExec=nautilus\n")
    _desktop(user, "org.gnome.Nautilus.desktop", "Name=Files\nExec=nautilus --new-window\n")
    return [user, system]


def test_linux_finds_apps_by_what_people_call_them(app_dirs: list[Path]) -> None:
    apps = LinuxApps(
        dirs=lambda: app_dirs,
        start=lambda _a: None,
        which=_which("gio"),
        default_browser=lambda: "firefox.desktop",
    )
    assert apps.find("firefox").name == "Firefox Web Browser"  # type: ignore[union-attr]
    assert apps.find("chrome").name == "Google Chrome"  # type: ignore[union-attr]
    assert apps.find("opera gx").name == "Opera GX"  # type: ignore[union-attr]
    assert apps.find("code").name == "Visual Studio Code"  # type: ignore[union-attr]
    assert apps.find("files").name == "Files"  # type: ignore[union-attr]
    assert apps.find("browser").name == "Firefox Web Browser"  # type: ignore[union-attr]
    assert apps.find("secret") is None
    assert apps.find("photoshop") is None

    opera = apps.find("opera gx")
    assert opera is not None and "/snap/opera-gx" in opera.program_dirs
    spotify = apps.find("spotify")
    assert spotify is not None and spotify.flatpak_id == "com.spotify.Client"


def test_linux_opens_with_gio(app_dirs: list[Path]) -> None:
    started: list[list[str]] = []
    apps = LinuxApps(dirs=lambda: app_dirs, start=started.append, which=_which("gio"))
    tools = {t.name: t for t in apps_skill.AppsSkill(lambda: apps).tools}
    assert tools["apps.open"].execute({"app": "firefox"}) == "Opening Firefox Web Browser."
    assert started == [["gio", "launch", str(app_dirs[1] / "firefox.desktop")]]
    assert "couldn't find" in tools["apps.open"].execute({"app": "photoshop"})


def test_best_match_prefers_the_closest_name() -> None:
    apps = [App("Code - Insiders", "a"), App("Code", "b"), App("Barcode Reader", "c")]
    assert best_match("code", apps).target == "b"  # type: ignore[union-attr]


@pytest.mark.skipif(sys.platform == "win32", reason="uses a copy of a Unix program")
def test_closing_asks_the_apps_processes_to_quit(tmp_path: Path) -> None:
    sleeper = shutil.which("sleep")
    if sleeper is None:
        pytest.skip("no sleep program")
    program = tmp_path / "vulcantestapp"
    shutil.copy(sleeper, program)
    process = subprocess.Popen([str(program), "30"])
    try:
        time.sleep(0.3)
        app = App("Vulcan Test App", "x", process_names={"vulcantestapp"})
        assert [p.pid for p in matching_processes(app)] == [process.pid]
        apps = LinuxApps(dirs=lambda: [], which=_which())
        assert apps.close(app) == 1
        assert process.wait(timeout=5) != 0  # stopped by SIGTERM
        assert matching_processes(app) == []
    finally:
        process.kill()


def test_never_closes_vulcan_itself() -> None:
    me = App(
        "Python",
        "x",
        process_names={Path(sys.executable).name.lower(), "python", "python3", "pytest"},
    )

    assert os.getpid() not in [p.pid for p in matching_processes(me)]


# --- the whole core ---


@pytest.fixture(autouse=True)
def core_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    return tmp_path


def test_core_runs_controls_instantly_without_asking_or_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeControls()
    monkeypatch.setattr(controls_skill, "for_this_system", lambda: fake)
    inference = FakeInference()
    core = build_core(inference_provider=inference, chroma_service=EmptyChroma())
    asked: list[dict[str, Any]] = []
    core.approvals.set_listener(lambda m: asked.append(m) or True)
    assembled: list[str] = []
    original = core.router.context_pipeline.assemble
    monkeypatch.setattr(
        core.router.context_pipeline,
        "assemble",
        lambda *a, **k: assembled.append("x") or original(*a, **k),
    )
    try:
        assert "disabled" in core.router.process_input("lock the screen")
        core.permissions.set_enabled("controls", True)
        started = time.perf_counter()
        assert core.router.process_input("Vulcan, lock the screen") == "Locked."
        assert time.perf_counter() - started < 0.5
        assert "".join(core.router.process_input_stream("volume up")) == "Volume up."
        assert fake.locked == 1
        assert asked == []  # no Approve pop-up
        assert inference.chat_requests == []  # no model call
        assert assembled == []  # no memory search
        core.router.wait_for_background_tasks(timeout=10)
        assert inference.extraction_requests == []
    finally:
        core.shutdown()


def test_core_asks_before_opening_an_app(
    monkeypatch: pytest.MonkeyPatch, app_dirs: list[Path]
) -> None:
    started: list[list[str]] = []
    apps = LinuxApps(dirs=lambda: app_dirs, start=started.append, which=_which("gio"))
    monkeypatch.setattr(apps_skill, "for_this_system", lambda: apps)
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
        core.permissions.set_enabled("apps", True)
        assert "You denied it" in core.router.process_input("open firefox")
        assert started == []
        assert core.router.process_input("open firefox") == "Opening Firefox Web Browser."
        assert len(started) == 1
        assert shown == [{"app": "firefox"}] * 2
    finally:
        core.shutdown()
