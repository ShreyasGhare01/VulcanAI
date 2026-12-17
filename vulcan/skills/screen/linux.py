"""Linux screen capture and text recognition, all on this PC.

Capture:
- X11: the window in front (found with xprop and xwininfo), grabbed by Pillow into memory.
- Wayland: Wayland doesn't let one program see another's windows, so the whole screen is read.
  It's taken through the desktop's screenshot portal (org.freedesktop.portal.Screenshot, the
  one way left on GNOME 49 and later), or grim on wlroots desktops (Sway, Hyprland). The portal
  only hands back a file: it's loaded into memory and deleted at once. GNOME asks once whether
  Vulcan may take screenshots.

OCR: Tesseract (`sudo apt install tesseract-ocr`), run as a program, CPU only, nothing sent
anywhere. The tests replace these functions with fakes.
"""

import io
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from vulcan.skills.screen.capture import ScreenError, Window

# The title used when the whole screen is read (Wayland, or no window found on X11).
WHOLE_SCREEN = "Whole screen"
# Seconds to wait for the portal: the first time, GNOME shows an Allow/Deny dialog.
PORTAL_TIMEOUT_SECONDS = 60
OCR_TIMEOUT_SECONDS = 60
# Screen text is small for Tesseract, which reads best with letters about 30 px tall: images
# narrower than this are enlarged 2x (at about 1 s more OCR time on a 1080p screen).
UPSCALE_BELOW_WIDTH = 2000
_COMMAND_TIMEOUT = 5


def is_wayland() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY")) or (
        os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
    )


def _run(args: list[str]) -> str:
    return subprocess.run(
        args, capture_output=True, text=True, timeout=_COMMAND_TIMEOUT, check=True
    ).stdout


def foreground_window() -> Window:
    """The window in front on X11; on Wayland (or when it can't be found) the whole screen."""
    if is_wayland():
        return Window(WHOLE_SCREEN, None)
    if not os.environ.get("DISPLAY"):
        raise ScreenError("No desktop session found to read (neither Wayland nor X11).")
    if not (shutil.which("xprop") and shutil.which("xwininfo")):
        return Window(WHOLE_SCREEN, None)
    try:
        active = _run(["xprop", "-root", "_NET_ACTIVE_WINDOW"])
        found = re.search(r"[:=]\s*(?:window id # )?(0x[0-9a-fA-F]+|\d+)", active)
        if not found or int(found.group(1), 0) == 0:
            return Window(WHOLE_SCREEN, None)
        window_id = hex(int(found.group(1), 0))
        info = _run(["xwininfo", "-id", window_id])
        name = _run(["xprop", "-id", window_id, "_NET_WM_NAME", "WM_NAME"])
    except (OSError, subprocess.SubprocessError):
        return Window(WHOLE_SCREEN, None)
    if "IsViewable" not in info:
        raise ScreenError("The window in front is minimized.")

    def number(label: str) -> int:
        match = re.search(rf"{label}:\s*(-?\d+)", info)
        if not match:
            raise ScreenError("Couldn't find where the window in front is.")
        return int(match.group(1))

    left, top = number("Absolute upper-left X"), number("Absolute upper-left Y")
    titles = re.findall(r'=\s*"(.*)"', name)
    title = titles[0].replace('\\"', '"') if titles else ""
    return Window(title, (left, top, left + number("Width"), top + number("Height")))


def grab(rect: tuple[int, int, int, int] | None) -> Any:
    """A screenshot of that part of the screen (or all of it), as a Pillow image in memory."""
    try:
        from PIL import Image, ImageGrab
    except ImportError as e:
        raise ScreenError("Pillow isn't installed: run pip install -e . again.") from e
    if rect is not None:
        left, top, right, bottom = rect
        if right - left < 8 or bottom - top < 8:
            raise ScreenError("The window in front is too small to read.")
        return ImageGrab.grab(bbox=rect, xdisplay=None)
    if not is_wayland():
        return ImageGrab.grab(xdisplay=None)

    problems: list[str] = []
    try:
        path = portal_screenshot()
    except ScreenError as e:
        problems.append(str(e))
    else:
        return _load_and_delete(Image, path)
    if shutil.which("grim"):
        with tempfile.TemporaryDirectory(prefix="vulcan-screen-") as folder:
            path = Path(folder) / "screen.png"
            try:
                subprocess.run(["grim", str(path)], capture_output=True, timeout=10, check=True)
            except (OSError, subprocess.SubprocessError) as e:
                problems.append(f"grim failed ({e})")
            else:
                return _load_and_delete(Image, path)
    raise ScreenError(" ".join(problems) or "No way to take a screenshot was found.")


def _load_and_delete(image_module: Any, path: Path) -> Any:
    try:
        with image_module.open(path) as image:
            image.load()
            return image.copy()
    finally:
        path.unlink(missing_ok=True)


def portal_screenshot(timeout: float = PORTAL_TIMEOUT_SECONDS) -> Path:
    """Asks the desktop's screenshot portal for a screenshot and returns the file it saved."""
    try:
        from jeepney import DBusAddress, MatchRule, new_method_call
        from jeepney.bus_messages import message_bus
        from jeepney.io.blocking import Proxy, open_dbus_connection
    except ImportError as e:
        raise ScreenError("The jeepney package isn't installed: run pip install -e . again.") from e

    started = time.time()
    try:
        connection = open_dbus_connection(bus="SESSION")
    except Exception as e:
        raise ScreenError(f"Couldn't reach the desktop's session bus ({e}).") from e
    try:
        token = "vulcan" + secrets.token_hex(6)
        sender = (connection.unique_name or ":").lstrip(":").replace(".", "_")
        handle = f"/org/freedesktop/portal/desktop/request/{sender}/{token}"
        rule = MatchRule(
            type="signal",
            interface="org.freedesktop.portal.Request",
            member="Response",
            path=handle,
        )
        Proxy(message_bus, connection).AddMatch(rule)
        portal = DBusAddress(
            "/org/freedesktop/portal/desktop",
            bus_name="org.freedesktop.portal.Desktop",
            interface="org.freedesktop.portal.Screenshot",
        )
        options = {"handle_token": ("s", token), "interactive": ("b", False)}
        with connection.filter(rule) as queue:
            reply = connection.send_and_get_reply(
                new_method_call(portal, "Screenshot", "sa{sv}", ("", options)), timeout=10
            )
            if reply.header.message_type.name == "error":
                raise ScreenError(
                    "The desktop has no screenshot portal (install xdg-desktop-portal-gnome, "
                    "or grim on Sway/Hyprland)."
                )
            try:
                response = connection.recv_until_filtered(queue, timeout=timeout)
            except TimeoutError as e:
                raise ScreenError("The screenshot wasn't allowed in time.") from e
    except ScreenError:
        raise
    except Exception as e:
        raise ScreenError(f"The screenshot portal failed ({type(e).__name__}: {e}).") from e
    finally:
        connection.close()

    code, results = response.body
    if code != 0:
        raise ScreenError(
            "The screenshot was refused. Ask again and choose Allow when the desktop asks."
            if code == 1
            else "The screenshot was cancelled."
        )
    uri = results.get("uri", ("s", ""))[1]
    parsed = urlparse(uri)
    path = Path(unquote(parsed.path))
    # Only a file the portal has just made is loaded (and then deleted).
    if parsed.scheme != "file" or not path.is_file() or path.stat().st_mtime < started - 2:
        raise ScreenError("The screenshot portal didn't return a new picture.")
    return path


def read_text(image: Any) -> str:
    """The text in the image, line by line, from Tesseract."""
    tesseract = shutil.which("tesseract")
    if not tesseract:
        raise ScreenError(
            "Tesseract (the text reader) isn't installed: run sudo apt install tesseract-ocr"
        )
    image = image.convert("L")
    if image.width < UPSCALE_BELOW_WIDTH:
        image = image.resize((image.width * 2, image.height * 2))
    png = io.BytesIO()
    image.save(png, format="PNG")
    try:
        result = subprocess.run(
            [tesseract, "stdin", "stdout", "--psm", "3"],
            input=png.getvalue(),
            capture_output=True,
            timeout=OCR_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as e:
        raise ScreenError("Reading the text took too long.") from e
    if result.returncode != 0:
        message = result.stderr.decode(errors="replace").strip().splitlines()
        raise ScreenError(f"Tesseract failed: {message[-1] if message else 'no message'}")
    lines = result.stdout.decode(errors="replace").splitlines()
    return "\n".join(line.rstrip() for line in lines if line.strip())
