"""Web search skill: opens a Google search in your web browser, after you approve it.

There is no search API (that would cost money), so Vulcan doesn't see the results: the search
page opens in the user's browser. Its permission (web.open) is consequential, so every search
waits for the user's Approve in the HUD, which shows the exact words.

Which browser opens is the "Web browser" setting (web.browser, HUD Settings > System):
"auto" (the default) uses the computer's default browser; a named browser is looked for in its
usual install folders and on PATH (and /snap/bin on Linux); "custom" runs the program in
web.browser_path. A browser that isn't found falls back to the default one, and the reply
says so.
"""

import os
import shutil
import subprocess
import sys
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from vulcan.agents.framework import ISkill, ITool, SkillContext
from vulcan.utils.privacy import describe_masked, mask_secrets

MAX_QUERY_CHARS = 500
SEARCH_URL = "https://www.google.com/search?q="


# name -> (label, Windows paths under Program Files / LocalAppData, program names on PATH,
#          macOS app name). The setting's choices come from this table.
BROWSERS: dict[str, tuple[str, tuple[str, ...], tuple[str, ...], str]] = {
    "chrome": (
        "Google Chrome",
        (r"Google\Chrome\Application\chrome.exe",),
        ("google-chrome", "google-chrome-stable", "chrome"),
        "Google Chrome",
    ),
    "chromium": (
        "Chromium",
        (r"Chromium\Application\chrome.exe",),
        ("chromium", "chromium-browser"),
        "Chromium",
    ),
    "firefox": ("Firefox", (r"Mozilla Firefox\firefox.exe",), ("firefox",), "Firefox"),
    "edge": (
        "Microsoft Edge",
        (r"Microsoft\Edge\Application\msedge.exe",),
        ("microsoft-edge", "microsoft-edge-stable", "msedge"),
        "Microsoft Edge",
    ),
    "brave": (
        "Brave",
        (r"BraveSoftware\Brave-Browser\Application\brave.exe",),
        ("brave-browser", "brave"),
        "Brave Browser",
    ),
    "opera": (
        "Opera",
        (r"Programs\Opera\opera.exe", r"Programs\Opera\launcher.exe"),
        ("opera",),
        "Opera",
    ),
    "opera_gx": (
        "Opera GX",
        (r"Programs\Opera GX\opera.exe", r"Programs\Opera GX\launcher.exe"),
        ("opera-gx", "opera_gx"),
        "Opera GX",
    ),
    "vivaldi": (
        "Vivaldi",
        (r"Vivaldi\Application\vivaldi.exe",),
        ("vivaldi", "vivaldi-stable"),
        "Vivaldi",
    ),
}
# Snap packages (Ubuntu) put their programs here, which isn't always on PATH for a program
# started at login or from a service.
LINUX_EXTRA_DIRS = ("/snap/bin", "/var/lib/flatpak/exports/bin")


def find_browser(name: str) -> str | None:
    """The executable of a browser named in BROWSERS, or None when it isn't installed."""
    entry = BROWSERS.get(name)
    if entry is None:
        return None
    _label, windows_paths, programs, mac_app = entry
    candidates: list[Path] = []
    if sys.platform == "win32":
        for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(var)
            if base:
                candidates += [Path(base, *p.split("\\")) for p in windows_paths]
    elif sys.platform == "darwin":
        candidates.append(Path(f"/Applications/{mac_app}.app/Contents/MacOS/{mac_app}"))
    for path in candidates:
        if path.is_file():
            return str(path)
    for program in programs:
        found = shutil.which(program)
        if found:
            return found
    if sys.platform.startswith("linux"):
        for folder in LINUX_EXTRA_DIRS:
            for program in programs:
                path = Path(folder) / program
                if path.is_file() and os.access(path, os.X_OK):
                    return str(path)
    return None


def _launch(program: str, url: str) -> None:
    subprocess.Popen(
        [program, url],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=sys.platform != "win32",
    )


def open_default(url: str) -> None:
    """Opens url in the computer's default browser."""
    if sys.platform.startswith("linux"):
        # xdg-open asks the desktop for its default browser, which also covers Snap and
        # Flatpak browsers that Python's own list doesn't know about.
        xdg = shutil.which("xdg-open")
        if xdg:
            _launch(xdg, url)
            return
    if not webbrowser.open(url):
        raise RuntimeError("no browser could be opened")


def open_url(url: str, browser: str = "auto", path: str = "") -> str:
    """Opens url in the chosen browser; returns where it opened, for the reply."""
    if browser == "custom":
        if path and os.path.isfile(path):
            _launch(path, url)
            return Path(path).stem
        open_default(url)
        why = "no custom browser program is set" if not path else f"{path} wasn't found"
        return f"your default browser ({why})"
    if browser in BROWSERS:
        label = BROWSERS[browser][0]
        found = find_browser(browser)
        if found is not None:
            _launch(found, url)
            return label
        open_default(url)
        return f"your default browser ({label} wasn't found)"
    open_default(url)
    return "your default browser"


def config_opener(config: Any) -> Callable[[str], str]:
    """An opener that reads the browser setting at each search, so a change in the HUD
    applies at once."""

    def opener(url: str) -> str:
        web = getattr(config, "web", None)
        return open_url(
            url,
            getattr(web, "browser", "auto") or "auto",
            getattr(web, "browser_path", "") or "",
        )

    return opener


class WebSearchTool(ITool):
    """opener opens a URL and returns the browser's name; tests pass a fake."""

    def __init__(self, opener: Callable[[str], str] | None = None) -> None:
        self.opener = opener or open_url

    @property
    def name(self) -> str:
        return "web.search"

    @property
    def description(self) -> str:
        return "Opens a Google search for the given words in the user's web browser."

    @property
    def parameters(self) -> dict[str, Any] | None:
        return {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "What to search for."}},
            "required": ["query"],
        }

    def execute(self, arguments: dict[str, Any]) -> Any:
        query = " ".join(str(arguments.get("query", "")).split())
        if not query:
            return "Error: nothing to search for."
        if len(query) > MAX_QUERY_CHARS:
            return f"Refused: the search is longer than {MAX_QUERY_CHARS} characters."
        # The leak guard: a key, code or card number never goes to Google.
        masked = mask_secrets(query)
        query = masked.text
        hidden = describe_masked(masked)
        try:
            browser = self.opener(SEARCH_URL + quote_plus(query))
        except Exception as e:
            return f"Couldn't open the browser: {e}"
        return (
            f'Opened a Google search for "{query}" in {browser}. '
            "I can't read the results; they're in your browser."
            + (f" ({hidden} from the search.)" if hidden else "")
        )


class WebSearchSkill(ISkill):
    def __init__(self, opener: Callable[[str], str] | None = None) -> None:
        self.opener = opener or open_url

    @property
    def name(self) -> str:
        return "websearch"

    @property
    def tools(self) -> list[ITool]:
        return [WebSearchTool(self.opener)]


def create_skill(context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return WebSearchSkill(config_opener(context.config))
