"""Screen capture and text recognition, all on this PC (Linux: see linux.py).

On Windows, the window in front is captured into memory (never written to disk) and its text is read with
the OCR engine built into Windows (Windows.Media.Ocr), so nothing is installed or sent anywhere.
Imports of the Windows-only packages happen inside the functions, so this module loads on any
platform; the tests replace these functions with fakes.
"""

import asyncio
import ctypes
import sys
from dataclasses import dataclass
from typing import Any


class ScreenError(Exception):
    """A capture or OCR failure, with a message meant for the user."""


@dataclass
class Window:
    title: str
    # Left, top, right, bottom in physical screen pixels; None for the whole screen.
    rect: tuple[int, int, int, int] | None


# DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2: window sizes in real pixels on scaled displays.
_PER_MONITOR_AWARE_V2 = -4
# DWMWA_EXTENDED_FRAME_BOUNDS: the visible frame, without the invisible resize border.
_DWMWA_EXTENDED_FRAME_BOUNDS = 9


def foreground_window() -> Window:
    """The window in front of the user right now."""
    if sys.platform.startswith("linux"):
        from vulcan.skills.screen import linux

        return linux.foreground_window()
    if sys.platform != "win32":
        raise ScreenError("Reading the screen only works on Windows and Linux.")
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi
    user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    user32.GetForegroundWindow.restype = wintypes.HWND
    previous = user32.SetThreadDpiAwarenessContext(_PER_MONITOR_AWARE_V2)
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            raise ScreenError("No window is in front.")
        if user32.IsIconic(hwnd):
            raise ScreenError("The window in front is minimized.")
        length = user32.GetWindowTextLengthW(hwnd)
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        rect = wintypes.RECT()
        found = dwmapi.DwmGetWindowAttribute(
            hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
        )
        if found != 0 and not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            raise ScreenError("Couldn't find where the window in front is.")
    finally:
        if previous:
            user32.SetThreadDpiAwarenessContext(previous)
    return Window(buffer.value, (rect.left, rect.top, rect.right, rect.bottom))


def grab(rect: tuple[int, int, int, int] | None) -> Any:
    """A screenshot of that part of the screen, as a Pillow image (kept in memory only)."""
    if sys.platform.startswith("linux"):
        from vulcan.skills.screen import linux

        return linux.grab(rect)
    if rect is None:
        raise ScreenError("Couldn't find where the window in front is.")
    try:
        from PIL import ImageGrab
    except ImportError as e:
        raise ScreenError("Pillow isn't installed: run pip install -e . again.") from e
    left, top, right, bottom = rect
    if right - left < 8 or bottom - top < 8:
        raise ScreenError("The window in front is too small to read.")
    return ImageGrab.grab(bbox=rect, all_screens=True)


def read_text(image: Any) -> str:
    """The text in the image, line by line, from the Windows OCR engine (Tesseract on Linux)."""
    if sys.platform.startswith("linux"):
        from vulcan.skills.screen import linux

        return linux.read_text(image)
    try:
        from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import DataWriter
    except ImportError as e:
        raise ScreenError(
            "The Windows OCR packages aren't installed: run pip install -e . again."
        ) from e

    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise ScreenError(
            "Windows has no text-recognition language installed. Add one in Settings > "
            "Time & language > Language & region (e.g. English with 'Basic typing')."
        )
    # The engine refuses images larger than this on either side.
    limit = int(OcrEngine.max_image_dimension)
    if max(image.size) > limit:
        image = image.copy()
        image.thumbnail((limit, limit))
    image = image.convert("RGBA")
    writer = DataWriter()
    writer.write_bytes(image.tobytes("raw", "BGRA"))
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        writer.detach_buffer(), BitmapPixelFormat.BGRA8, image.width, image.height
    )

    async def recognize() -> Any:
        return await engine.recognize_async(bitmap)

    # Runs on the reply's worker thread, which has no event loop of its own.
    result = asyncio.run(recognize())
    return "\n".join(line.text for line in result.lines)
