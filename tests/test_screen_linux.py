"""Tests for reading the screen on Linux: the window in front on X11, the whole screen through
the screenshot portal on Wayland, and Tesseract for the text. The desktop is faked."""

import shutil
from pathlib import Path
from typing import Any

import pytest

from vulcan.core.models import AskModel
from vulcan.skills.screen import linux
from vulcan.skills.screen.capture import ScreenError, Window
from vulcan.skills.screen.skill import ReadScreenTool

ACTIVE = "_NET_ACTIVE_WINDOW(WINDOW): window id # 0x3a00007\n"
INFO = """
xwininfo: Window id: 0x3a00007 "main.py - Code"
  Absolute upper-left X:  70
  Absolute upper-left Y:  -5
  Width: 1200
  Height: 800
  Map State: IsViewable
"""
NAME = '_NET_WM_NAME(UTF8_STRING) = "main.py — \\"Code\\""\nWM_NAME(STRING) = "main.py"\n'


def _session(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    for name in ("WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    if kind == "wayland":
        monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    elif kind == "x11":
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setattr(linux.shutil, "which", lambda name: f"/usr/bin/{name}")


def _x11(monkeypatch: pytest.MonkeyPatch, info: str = INFO, active: str = ACTIVE) -> list[Any]:
    calls: list[Any] = []

    def run(args: list[str]) -> str:
        calls.append(args)
        if args[1] == "-root":
            return active
        return info if args[0] == "xwininfo" else NAME

    _session(monkeypatch, "x11")
    monkeypatch.setattr(linux, "_run", run)
    return calls


def test_x11_reads_the_window_in_front(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _x11(monkeypatch)
    assert linux.foreground_window() == Window('main.py — "Code"', (70, -5, 1270, 795))
    assert calls[1] == ["xwininfo", "-id", "0x3a00007"]


def test_x11_without_an_active_window_reads_the_whole_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _x11(monkeypatch, active="_NET_ACTIVE_WINDOW(WINDOW): window id # 0x0\n")
    assert linux.foreground_window() == Window(linux.WHOLE_SCREEN, None)


def test_x11_refuses_a_minimized_window(monkeypatch: pytest.MonkeyPatch) -> None:
    _x11(monkeypatch, info=INFO.replace("IsViewable", "IsUnMapped"))
    with pytest.raises(ScreenError, match="minimized"):
        linux.foreground_window()


def test_wayland_reads_the_whole_screen(monkeypatch: pytest.MonkeyPatch) -> None:
    _session(monkeypatch, "wayland")
    assert linux.foreground_window() == Window(linux.WHOLE_SCREEN, None)


def test_no_desktop_session_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _session(monkeypatch, "none")
    with pytest.raises(ScreenError, match="No desktop session"):
        linux.foreground_window()


def test_the_portal_picture_is_loaded_then_deleted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from PIL import Image

    picture = tmp_path / "Screenshot.png"
    Image.new("RGB", (40, 30), "white").save(picture)
    _session(monkeypatch, "wayland")
    monkeypatch.setattr(linux, "portal_screenshot", lambda: picture)
    image = linux.grab(None)
    assert image.size == (40, 30)
    assert not picture.exists()


def test_wayland_without_a_portal_or_grim_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_portal() -> Path:
        raise ScreenError("The desktop has no screenshot portal.")

    _session(monkeypatch, "wayland")
    monkeypatch.setattr(linux, "portal_screenshot", no_portal)
    monkeypatch.setattr(linux.shutil, "which", lambda _name: None)
    with pytest.raises(ScreenError, match="no screenshot portal"):
        linux.grab(None)


def test_missing_tesseract_says_how_to_install_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from PIL import Image

    monkeypatch.setattr(linux.shutil, "which", lambda _name: None)
    with pytest.raises(ScreenError, match="sudo apt install tesseract-ocr"):
        linux.read_text(Image.new("RGB", (10, 10)))


@pytest.mark.skipif(not shutil.which("tesseract"), reason="Tesseract isn't installed")
def test_tesseract_reads_small_screen_text() -> None:
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (900, 120), (30, 30, 30))
    try:
        font: Any = ImageFont.truetype("DejaVuSans.ttf", 13)
    except OSError:
        font = ImageFont.load_default(13)
    text = "TypeError: cannot unpack non-iterable NoneType object"
    ImageDraw.Draw(image).text((20, 40), text, font=font, fill=(220, 220, 220))
    assert "cannot unpack non-iterable" in linux.read_text(image)


def test_a_whole_screen_read_is_described_as_the_screen() -> None:
    def read() -> tuple[Window, str]:
        return Window(linux.WHOLE_SCREEN, None), "Battery 87%"

    tool = ReadScreenTool(read, sleep=lambda _s: None)
    result = tool.execute({})
    assert isinstance(result, AskModel)
    assert result.prompt.startswith("I'm looking at my screen.")
    assert result.summary == "Read the screen: the whole screen (11 characters of text)."
    empty = ReadScreenTool(lambda: (Window("", None), " "), sleep=lambda _s: None).execute({})
    assert empty == "I captured the whole screen but found no text in it to read."
