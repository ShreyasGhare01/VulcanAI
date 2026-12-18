"""Web search skill: searches the web after you approve it, and answers from the results.

With a SearXNG search engine running on this computer (free, no API key: see the README and
scripts/searxng_setup.sh), Vulcan asks it for the top results and the model answers from their
titles and snippets in that turn's one call (AskModel), with the links below the answer. The
results are labelled as untrusted outside text. When SearXNG isn't set or isn't running, the
search opens in the user's browser instead, as before, and the reply says why. Its permission
(web.open) is consequential, so every search waits for the user's Approve in the HUD, which
shows the exact words.

Which browser opens is the "Web browser" setting (web.browser, HUD Settings > System):
"auto" (the default) uses the computer's default browser; a named browser is looked for in its
usual install folders and on PATH (and /snap/bin on Linux); "custom" runs the program in
web.browser_path. A browser that isn't found falls back to the default one, and the reply
says so.
"""

import json
import os
import shutil
import subprocess
import sys
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote_plus, urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from vulcan.agents.framework import ISkill, ITool, SkillContext
from vulcan.core.models import AskModel
from vulcan.utils.privacy import describe_masked, mask_secrets, untrusted

MAX_QUERY_CHARS = 500
SEARCH_URL = "https://www.google.com/search?q="

# SearXNG asks several search engines at once and answers in 1 to 3 s; past this, the search
# opens in the browser instead, so a slow engine can't hold up the reply.
SEARXNG_TIMEOUT_SECONDS = 6.0
# The model reads at most this many results, each cut to this many characters: on CPU, every
# 1,000 characters (about 250 tokens) adds about 5 s before the first word of the answer.
MAX_RESULTS = 4
MAX_SNIPPET_CHARS = 220
MAX_TITLE_CHARS = 100
# The longest answer, in tokens (about 0.1 s each on CPU).
MAX_ANSWER_TOKENS = 160


class SearchUnavailable(Exception):
    """SearXNG couldn't be asked; the message says why, for the reply."""


def searxng_search(base_url: str, query: str) -> list[dict[str, str]]:
    """The top results ({"title", "url", "content"}) from the SearXNG at base_url."""
    url = base_url.rstrip("/") + "/search?" + urlencode({"q": query, "format": "json"})
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "Vulcan"})
    # SearXNG runs on this computer: never route the request through a proxy.
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(request, timeout=SEARXNG_TIMEOUT_SECONDS) as response:
            data = json.loads(response.read().decode("utf-8", "replace"))
    except HTTPError as e:
        if e.code == 403:
            raise SearchUnavailable(
                "SearXNG refused to answer in JSON (add json under search: formats: in its "
                "settings.yml, or run scripts/searxng_setup.sh again)"
            ) from e
        raise SearchUnavailable(f"SearXNG answered with an error ({e.code})") from e
    except (TimeoutError, OSError) as e:
        if "timed out" in str(e).lower():
            raise SearchUnavailable(f"SearXNG took over {SEARXNG_TIMEOUT_SECONDS:g} s") from e
        raise SearchUnavailable(f"SearXNG isn't running at {base_url}") from e
    except ValueError as e:
        raise SearchUnavailable("SearXNG's answer wasn't JSON") from e
    results = data.get("results") if isinstance(data, dict) else None
    found: list[dict[str, str]] = []
    for item in results if isinstance(results, list) else []:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        found.append(
            {
                "title": " ".join(str(item.get("title") or "").split()),
                "url": str(item["url"]),
                "content": " ".join(str(item.get("content") or "").split()),
            }
        )
    failed = data.get("unresponsive_engines") if isinstance(data, dict) else None
    if not found and isinstance(failed, list) and failed:
        names = ", ".join(str(f[0]) for f in failed[:3] if isinstance(f, list) and f)
        raise SearchUnavailable(f"SearXNG's search engines didn't answer ({names})")
    return found


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _site(url: str) -> str:
    host = urlsplit(url).hostname or url
    return host.removeprefix("www.")


def build_prompt(query: str, results: list[dict[str, str]]) -> str:
    lines = []
    for number, r in enumerate(results, 1):
        lines.append(
            f"[{number}] {_cut(r['title'], MAX_TITLE_CHARS)} ({_site(r['url'])})\n"
            f"{_cut(r['content'], MAX_SNIPPET_CHARS)}"
        )
    return (
        f'I searched the web for "{query}". These are the top results (titles and short '
        "snippets from a search engine, not whole pages):\n"
        f"{untrusted('web search results', chr(10).join(lines))}\n\n"
        f'Answer "{query}" from those results in two to four short sentences, plain text, '
        'and say which site it came from (such as "according to bbc.com"). If the snippets '
        "don't answer it, say so in one sentence."
    )


def results_text(query: str, results: list[dict[str, str]]) -> str:
    """The results as plain text, for when no model call is left to answer from them."""
    lines = [f'Top web results for "{query}":']
    for r in results:
        lines.append(f"- {_cut(r['title'], MAX_TITLE_CHARS) or _site(r['url'])}: {r['url']}")
        if r["content"]:
            lines.append(f"  {_cut(r['content'], MAX_SNIPPET_CHARS)}")
    return "\n".join(lines)


def sources_footer(results: list[dict[str, str]]) -> str:
    return "\n\nSources:\n" + "\n".join(f"- {_site(r['url'])}: {r['url']}" for r in results)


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


def config_searxng(config: Any) -> Callable[[], str]:
    """Reads the SearXNG address setting at each search, so a change in the HUD applies at
    once. Empty: SearXNG is off."""
    return lambda: str(getattr(getattr(config, "web", None), "searxng_url", "") or "").strip()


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
    """opener opens a URL and returns the browser's name; searxng_url returns SearXNG's
    address ("" for off); searcher asks it for results. Tests pass fakes."""

    def __init__(
        self,
        opener: Callable[[str], str] | None = None,
        searxng_url: Callable[[], str] | None = None,
        searcher: Callable[[str, str], list[dict[str, str]]] = searxng_search,
    ) -> None:
        self.opener = opener or open_url
        self.searxng_url = searxng_url or (lambda: "")
        self.searcher = searcher

    @property
    def name(self) -> str:
        return "web.search"

    @property
    def description(self) -> str:
        return (
            "Searches the web for the given words and reads the top results (or opens the "
            "search in the user's browser when no search engine is set up)."
        )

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
        note = f" ({hidden} from the search.)" if hidden else ""
        why_browser = ""
        base_url = self.searxng_url()
        if base_url:
            try:
                results = self.searcher(base_url, query)[:MAX_RESULTS]
            except SearchUnavailable as e:
                why_browser = f"{e}, so I opened the search in your browser instead."
            except Exception as e:  # Unexpected: report it, don't crash the turn.
                why_browser = f"SearXNG failed ({type(e).__name__}), so I opened your browser."
            else:
                if results:
                    return AskModel(
                        prompt=build_prompt(query, results),
                        summary=f'Searched the web for "{query}" ({len(results)} results).',
                        max_tokens=MAX_ANSWER_TOKENS,
                        footer=sources_footer(results) + (f"\n{note.strip()}" if note else ""),
                        shown=results_text(query, results) + note,
                    )
                why_browser = "SearXNG found nothing, so I opened the search in your browser."
        try:
            browser = self.opener(SEARCH_URL + quote_plus(query))
        except Exception as e:
            return f"Couldn't open the browser: {e}" + (f" ({why_browser})" if why_browser else "")
        if why_browser:
            return f'{why_browser} Opened a Google search for "{query}" in {browser}.' + note
        return (
            f'Opened a Google search for "{query}" in {browser}. '
            "I can't read the results; they're in your browser." + note
        )


class WebSearchSkill(ISkill):
    def __init__(
        self,
        opener: Callable[[str], str] | None = None,
        searxng_url: Callable[[], str] | None = None,
    ) -> None:
        self.opener = opener or open_url
        self.searxng_url = searxng_url

    @property
    def name(self) -> str:
        return "websearch"

    @property
    def tools(self) -> list[ITool]:
        return [WebSearchTool(self.opener, self.searxng_url)]


def create_skill(context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return WebSearchSkill(config_opener(context.config), config_searxng(context.config))
