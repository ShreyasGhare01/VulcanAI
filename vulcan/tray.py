"""A tray icon for Vulcan running in the background (ROADMAP Phase 9): "Open HUD" (also on a
click of the icon) and "Quit Vulcan".

Optional: it needs pystray (`pip install -e .[tray]`). Without it, background Vulcan runs the
same, without the icon.
"""

import webbrowser
from collections.abc import Callable
from typing import Any

from vulcan.utils.logging import get_logger

logger = get_logger("tray")

RED = (220, 30, 30)
SIZE = 64


def _image() -> Any:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (SIZE, SIZE), (0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((8, 8, SIZE - 8, SIZE - 8), outline=RED, width=6)
    draw.ellipse((24, 24, SIZE - 24, SIZE - 24), fill=RED)
    return image


def start_tray(url: str | Callable[[], str], quit_vulcan: Callable[[], None]) -> Any | None:
    """Shows the icon on its own thread; returns it (stop() removes it), or None without
    pystray. url: the HUD link, or a function giving it (it changes when the port does)."""
    try:
        import pystray

        image = _image()
    except ImportError:
        logger.info("No tray icon: pystray or Pillow isn't installed (pip install -e .[tray]).")
        return None

    def quit_clicked(icon: Any) -> None:
        icon.stop()
        quit_vulcan()

    icon = pystray.Icon(
        "vulcan",
        image,
        "Vulcan",
        menu=pystray.Menu(
            pystray.MenuItem(
                "Open HUD", lambda: webbrowser.open(url() if callable(url) else url), default=True
            ),
            pystray.MenuItem("Quit Vulcan", quit_clicked),
        ),
    )
    icon.run_detached()
    return icon
