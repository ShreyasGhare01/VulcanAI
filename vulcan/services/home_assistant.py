"""Home Assistant over its plain REST API: the smarthome and homesecurity skills and the HUD's
Settings > System > Home Assistant box use this.

Home Assistant (https://www.home-assistant.io) runs on the user's own network and talks to the
lights, plugs and LED strips itself, mostly without any cloud. Vulcan only needs its address
(home.url, a normal setting) and a long-lived access token. The token is a secret, so it is
not a setting: it lives in its own file, <workspace>/home_assistant_token, readable only by the
user, or in the VULCAN_HOME_TOKEN environment variable (which wins). It is only ever sent to
home.url, in the Authorization header, and never written to a log, the Life Log or a reply
(error messages here never include it, and the leak guard masks Home Assistant's JWT tokens).

Devices are found by the names shown in Home Assistant ("Desk Plug", "LED Strip"), or by an
area ("bedroom lights"): resolve() turns what was said into entity ids.
"""

import difflib
import json
import os
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

TOKEN_FILE = "home_assistant_token"
TOKEN_ENV = "VULCAN_HOME_TOKEN"
MAX_TOKEN_CHARS = 1000
TIMEOUT_SECONDS = 5.0
AREAS_TTL_SECONDS = 300.0

# What the smarthome skill may switch, with no approval: harmless and undone in a second.
CONTROL_DOMAINS = ("light", "switch", "fan", "input_boolean", "media_player")
# Security devices: only the homesecurity skill touches these, and it asks every time.
SECURE_DOMAINS = ("lock", "cover", "alarm_control_panel")
# Words that say what kind of device, not which one: "bedroom lights" = the lights in the
# bedroom area. Each maps to the domains it means.
KIND_WORDS: dict[str, tuple[str, ...]] = {
    "light": ("light",),
    "lamp": ("light",),
    "bulb": ("light",),
    "led": ("light",),
    "strip": ("light",),
    "plug": ("switch",),
    "outlet": ("switch",),
    "socket": ("switch",),
    "switch": ("switch",),
    "fan": ("fan",),
    "tv": ("media_player",),
    "lock": ("lock",),
    "door": ("lock", "cover"),
    "garage": ("cover",),
    "blind": ("cover",),
    "curtain": ("cover",),
    "shade": ("cover",),
    "shutter": ("cover",),
    "gate": ("cover",),
}
# Kind words that mean the whole domain, never a name: "lights" = every light.
_GENERIC_KINDS = {"light", "plug", "switch", "outlet", "socket", "fan"}
_FILLER = {"the", "my", "our", "a", "all", "every", "both"}


class HomeAssistantError(Exception):
    """Something the user should be told, already in plain words (never with the token)."""


# --- the token ---


def token_path(workspace: str) -> Path:
    return Path(workspace) / TOKEN_FILE


def load_token(workspace: str, environ: dict[str, str] | None = None) -> tuple[str, str]:
    """(token, where it came from: "env", "file" or "" when there is none)."""
    env = (environ if environ is not None else os.environ).get(TOKEN_ENV, "").strip()
    if env:
        return env, "env"
    try:
        saved = token_path(workspace).read_text(encoding="utf-8").strip()
    except OSError:
        return "", ""
    return (saved, "file") if saved else ("", "")


def check_token(token: str) -> str:
    """The token as it will be saved, or ValueError with a message for the HUD."""
    token = token.strip()
    if not token:
        raise ValueError("Paste the token first.")
    if len(token) > MAX_TOKEN_CHARS or re.search(r"\s", token):
        raise ValueError("That doesn't look like a Home Assistant access token.")
    return token


def save_token(workspace: str, token: str | None) -> None:
    """Saves the token (only the user can read the file), or removes it for None."""
    path = token_path(workspace)
    if token is None:
        path.unlink(missing_ok=True)
        return
    token = check_token(token)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token)
    os.replace(tmp, path)


# --- the client ---


@dataclass
class Entity:
    entity_id: str
    name: str
    state: str
    attributes: dict[str, Any] = field(default_factory=dict)

    @property
    def domain(self) -> str:
        return self.entity_id.split(".", 1)[0]


@dataclass
class Area:
    id: str
    name: str
    entity_ids: list[str]


class HomeAssistant:
    """One Home Assistant. transport is for tests (httpx.MockTransport)."""

    def __init__(self, url: str, token: str, transport: httpx.BaseTransport | None = None) -> None:
        self.url = url.rstrip("/")
        self._client = httpx.Client(
            base_url=self.url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            timeout=TIMEOUT_SECONDS,
            transport=transport,
        )
        self._areas: list[Area] | None = None
        self._areas_at = 0.0

    def close(self) -> None:
        self._client.close()

    def _request(self, method: str, path: str, body: Any = None) -> httpx.Response:
        try:
            response = self._client.request(method, path, json=body)
        except httpx.TimeoutException:
            raise HomeAssistantError(
                f"Home Assistant didn't answer at {self.url} within {TIMEOUT_SECONDS:g} s."
            ) from None
        except httpx.HTTPError as e:
            raise HomeAssistantError(
                f"Couldn't reach Home Assistant at {self.url} ({type(e).__name__}). Is it "
                "running, and is the address in Settings right?"
            ) from None
        if response.status_code == 401:
            raise HomeAssistantError(
                "Home Assistant refused the access token. Make a new long-lived token in Home "
                "Assistant (your profile, Security tab) and paste it in Settings > System."
            )
        if response.status_code >= 400:
            raise HomeAssistantError(
                f"Home Assistant answered {response.status_code} for {method} {path}."
            )
        return response

    def info(self) -> dict[str, Any]:
        """Its name and version (GET /api/config): the connection test."""
        data = self._request("GET", "/api/config").json()
        return {
            "name": str(data.get("location_name") or "Home"),
            "version": str(data.get("version") or "?"),
        }

    def entities(self, domains: Iterable[str] = CONTROL_DOMAINS + SECURE_DOMAINS) -> list[Entity]:
        wanted = set(domains)
        found = []
        for item in self._request("GET", "/api/states").json():
            entity_id = str(item.get("entity_id", ""))
            attributes = item.get("attributes") or {}
            if entity_id.split(".", 1)[0] not in wanted:
                continue
            name = str(attributes.get("friendly_name") or entity_id.split(".", 1)[-1])
            found.append(Entity(entity_id, name, str(item.get("state", "")), attributes))
        return found

    def areas(self) -> list[Area]:
        """The areas (rooms) and their entities, through a template: the REST API has no
        areas endpoint. [] if this Home Assistant can't answer it. Kept for 5 minutes."""
        if self._areas is not None and time.monotonic() - self._areas_at < AREAS_TTL_SECONDS:
            return self._areas
        template = (
            "{% set ns = namespace(out=[]) %}{% for a in areas() %}"
            "{% set ns.out = ns.out + [{'id': a, 'name': area_name(a), "
            "'entities': area_entities(a)}] %}{% endfor %}{{ ns.out | tojson }}"
        )
        try:
            text = self._request("POST", "/api/template", {"template": template}).text
            data = json.loads(text)
            areas = [Area(str(a["id"]), str(a["name"]), list(a["entities"])) for a in data]
        except (HomeAssistantError, ValueError, KeyError, TypeError):
            areas = []
        self._areas, self._areas_at = areas, time.monotonic()
        return areas

    def call(self, domain: str, service: str, data: dict[str, Any]) -> None:
        self._request("POST", f"/api/services/{domain}/{service}", data)


def connect(config: Any, transport: httpx.BaseTransport | None = None) -> HomeAssistant:
    """The Home Assistant in Vulcan's settings, or HomeAssistantError if it isn't set up."""
    url = str(getattr(getattr(config, "home", None), "url", "") or "")
    token, _source = load_token(config.app.workspace_dir)
    if not url or not token:
        missing = (
            "address and access token"
            if not url and not token
            else ("address" if not url else "access token")
        )
        raise HomeAssistantError(
            f"Home Assistant isn't set up yet: add its {missing} in Settings > System > Home "
            "Assistant."
        )
    return HomeAssistant(url, token, transport)


class Connector:
    """connect() for a skill: keeps one client (and its area cache) while the address and
    token stay the same, and starts a new one when either changes in Settings."""

    def __init__(self, config: Any, transport: httpx.BaseTransport | None = None) -> None:
        self._config = config
        self._transport = transport
        self._key: tuple[str, str] | None = None
        self._home: HomeAssistant | None = None

    def __call__(self) -> HomeAssistant:
        url = str(getattr(getattr(self._config, "home", None), "url", "") or "")
        token, _source = load_token(self._config.app.workspace_dir)
        if self._home is not None and self._key == (url, token):
            return self._home
        home = connect(self._config, self._transport)
        if self._home is not None:
            self._home.close()
        self._home, self._key = home, (url, token)
        return home


# --- finding devices by what was said ---


def _singular(word: str) -> str:
    if len(word) > 3 and re.search(r"(?:ch|sh|x|ss)es$", word):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def words(text: str) -> list[str]:
    """Lowercase words, singular, without "the"/"my": "the LEDs" -> ["led"]."""
    raw = re.findall(r"[a-z0-9]+", text.lower().replace("\u2019", "'"))
    return [_singular(w) for w in raw if w not in _FILLER]


def _plural(text: str) -> bool:
    raw = re.findall(r"[a-z0-9]+", text.lower())
    return any(_singular(w) != w for w in raw) or bool(raw and raw[0] in ("all", "every", "both"))


@dataclass
class Match:
    entities: list[Entity]
    # When several devices fit and it isn't clear the user meant all of them.
    ambiguous: bool = False


def resolve(said: str, entities: list[Entity], areas: list[Area], domains: Iterable[str]) -> Match:
    """The devices in domains that said names: an exact name, "lights" (all of them), an area
    with an optional kind ("bedroom lights", "kitchen"), a name the words fit ("desk" ->
    "Desk Lamp"), or a near spelling ("desk lamps" -> "Desk Lamp")."""
    domains = tuple(domains)
    pool = [e for e in entities if e.domain in domains]
    target = words(said)
    if not target:
        return Match([])
    plural = _plural(said)

    exact = [e for e in pool if words(e.name) == target or e.entity_id == said.strip().lower()]
    if exact:
        return Match(exact, ambiguous=len(exact) > 1 and not plural)

    kinds = [w for w in target if w in KIND_WORDS]
    rest = [w for w in target if w not in KIND_WORDS]
    kind_domains = {d for w in kinds for d in KIND_WORDS[w]} & set(domains) or set(domains)

    # "lights", "all the plugs": every device of that kind. "LEDs", "lamps" are kinds too, but
    # they're usually in the names: those named so first, then every light.
    if kinds and not rest and plural:
        if not set(kinds) <= _GENERIC_KINDS:
            named = [e for e in pool if set(target) <= set(words(e.name))]
            if named:
                return Match(named)
        return Match([e for e in pool if e.domain in kind_domains])

    # "bedroom lights", "living room": an area.
    if rest:
        for area in areas:
            if words(area.name) == rest:
                in_area = set(area.entity_ids)
                found = [e for e in pool if e.entity_id in in_area and e.domain in kind_domains]
                if found:
                    return Match(found)

    # Every word said is in the name: "desk" -> "Desk Lamp".
    partial = [e for e in pool if set(target) <= set(words(e.name))]
    if partial:
        return Match(partial, ambiguous=len(partial) > 1 and not plural)

    # A near spelling, as speech-to-text gets things a little wrong.
    names = {" ".join(words(e.name)): e for e in pool}
    close = difflib.get_close_matches(" ".join(target), list(names), n=2, cutoff=0.8)
    if close:
        return Match([names[close[0]]], ambiguous=len(close) > 1)
    return Match([])


def names(entities: list[Entity], limit: int = 4) -> str:
    """ "Desk Lamp, LED Strip and 3 more"."""
    shown = [e.name for e in entities[:limit]]
    more = len(entities) - len(shown)
    if more:
        return f"{', '.join(shown)} and {more} more"
    if len(shown) > 1:
        return f"{', '.join(shown[:-1])} and {shown[-1]}"
    return shown[0] if shown else ""


# Colours a light can be set to by name, and what Home Assistant gets for each (light.turn_on).
# Most are CSS colour names, which Home Assistant knows; the whites are colour temperatures.
COLORS: dict[str, dict[str, Any]] = {
    **{
        name: {"color_name": name}
        for name in (
            "red",
            "orange",
            "yellow",
            "green",
            "blue",
            "purple",
            "pink",
            "cyan",
            "magenta",
            "violet",
            "teal",
            "lime",
            "gold",
            "turquoise",
            "lavender",
            "crimson",
            "aqua",
            "coral",
            "indigo",
        )
    },
    "amber": {"rgb_color": [255, 191, 0]},
    "white": {"color_temp_kelvin": 4000},
    "warm white": {"color_temp_kelvin": 2700},
    "warm": {"color_temp_kelvin": 2700},
    "cool white": {"color_temp_kelvin": 6500},
    "cool": {"color_temp_kelvin": 6500},
    "daylight": {"color_temp_kelvin": 5500},
}
