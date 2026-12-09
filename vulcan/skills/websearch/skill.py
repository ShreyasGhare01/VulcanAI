"""Web search skill: opens a Google search in Chrome, after the user approves it.

There is no search API (that would cost money), so Vulcan doesn't see the results: the search
page opens in the user's browser. Its permission (web.open) is consequential, so every search
waits for the user's Approve in the HUD, which shows the exact words.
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

MAX_QUERY_CHARS = 500
SEARCH_URL = "https://www.google.com/search?q="


def find_chrome() -> str | None:
    """Chrome's executable, from its usual install folders or PATH, or None."""
    candidates: list[Path] = []
    if sys.platform == "win32":
        for var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(var)
            if base:
                candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    elif sys.platform == "darwin":
        candidates.append(Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    for path in candidates:
        if path.is_file():
            return str(path)
    for name in ("chrome", "google-chrome", "google-chrome-stable", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return None


def open_in_chrome(url: str) -> str:
    """Opens url in Chrome, or the default browser if Chrome isn't found. Returns which."""
    chrome = find_chrome()
    if chrome is not None:
        subprocess.Popen(
            [chrome, url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return "Chrome"
    if not webbrowser.open(url):
        raise RuntimeError("no browser could be opened")
    return "your default browser (Chrome wasn't found)"


class WebSearchTool(ITool):
    """opener opens a URL and returns the browser's name; tests pass a fake."""

    def __init__(self, opener: Callable[[str], str] | None = None) -> None:
        self.opener = opener or open_in_chrome

    @property
    def name(self) -> str:
        return "web.search"

    @property
    def description(self) -> str:
        return "Opens a Google search for the given words in the user's Chrome browser."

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
        try:
            browser = self.opener(SEARCH_URL + quote_plus(query))
        except Exception as e:
            return f"Couldn't open the browser: {e}"
        return (
            f'Opened a Google search for "{query}" in {browser}. '
            "I can't read the results; they're in your browser."
        )


class WebSearchSkill(ISkill):
    def __init__(self, opener: Callable[[str], str] | None = None) -> None:
        self.opener = opener or open_in_chrome

    @property
    def name(self) -> str:
        return "websearch"

    @property
    def tools(self) -> list[ITool]:
        return [WebSearchTool(self.opener)]


def create_skill(_context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return WebSearchSkill()
