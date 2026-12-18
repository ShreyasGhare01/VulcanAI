"""Settings the user changes in the HUD's Settings module, saved in <workspace>/settings.json.

Every setting here is a real VulcanConfig field. A value saved from the HUD wins over the
environment variable of the same name (VULCAN_<SECTION>_<FIELD>) and the default; "Reset"
removes it again. Each value is checked when it is saved and again every time Vulcan starts:
one that no longer passes (a folder that was deleted, a vault that now overlaps the other) is
skipped and the HUD says why.

The two Obsidian vaults are the reason for most of the checks:
- knowledge.vault_path is the user's own vault. Vulcan only ever reads it.
- obsidian.vault_path is Vulcan's own memory vault, which it writes, renames and archives in.
They must never be the same folder or one inside the other, and Vulcan's vault can't be moved
onto a folder that already holds someone else's files (it must be new, empty or a copy of a
Vulcan vault). build_core() refuses to start with overlapping vaults however they were set.
"""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from vulcan.config import VulcanConfig

SETTINGS_FILE = "settings.json"
# Where the file is, instead of <workspace>/settings.json (the tests point it at a temp folder).
SETTINGS_FILE_ENV = "VULCAN_SETTINGS_FILE"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
# Folders Vulcan's memory vault has (ObsidianVault.initialize_vault); an existing folder with
# files in it is only accepted as Vulcan's vault when it looks like one.
VULCAN_VAULT_MARKERS = ("System", "LifeLog", ".history")


@dataclass(frozen=True)
class Setting:
    key: str  # "<section>.<field>" of VulcanConfig
    group: str  # the HUD tab it's shown in
    label: str
    help: str
    kind: str  # text | int | float | choice | path | paths | file
    # True: applied the moment it's saved. False: from the next start (the HUD offers a restart).
    live: bool = False
    choices: tuple[tuple[str, str], ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    optional: bool = False  # may be empty
    pattern: str | None = None
    pattern_help: str = ""
    max_length: int = 200
    suffix: str = ""  # kind "file": the file type it must be

    @property
    def env(self) -> str:
        return "VULCAN_" + self.key.replace(".", "_").upper()


WHISPER_MODELS = (
    ("tiny.en", "tiny.en (fastest)"),
    ("base.en", "base.en (default)"),
    ("small.en", "small.en (more accurate, ~3x slower)"),
    ("medium.en", "medium.en (slow on a CPU)"),
    ("tiny", "tiny (any language)"),
    ("base", "base (any language)"),
    ("small", "small (any language)"),
)

WEATHER_UNITS = (("celsius", "Celsius (°C, km/h)"), ("fahrenheit", "Fahrenheit (°F, mph)"))

# The names the websearch skill knows (vulcan/skills/websearch/skill.py BROWSERS, which says
# where each is installed), plus "auto" and "custom". A test keeps the two lists in step.
BROWSER_CHOICES = (
    ("auto", "Automatic (this computer's default browser)"),
    ("chrome", "Google Chrome"),
    ("chromium", "Chromium"),
    ("firefox", "Firefox"),
    ("edge", "Microsoft Edge"),
    ("brave", "Brave"),
    ("opera", "Opera"),
    ("opera_gx", "Opera GX"),
    ("vivaldi", "Vivaldi"),
    ("custom", "Custom program (set below)"),
)

SETTINGS: tuple[Setting, ...] = (
    # --- Vaults ---
    Setting(
        "knowledge.vault_path",
        "vaults",
        "Main vault (read-only)",
        "Your own Obsidian vault, the universal project vault. Vulcan only reads it, to bring "
        "relevant notes into its replies; it never writes, moves or deletes anything in it. "
        "Leave empty to turn this off.",
        "path",
        optional=True,
    ),
    Setting(
        "obsidian.vault_path",
        "vaults",
        "Vulcan's personal vault",
        "Where Vulcan keeps its own memory notes. Vulcan writes, renames and archives notes "
        "here, so it can't be your main vault, inside it, or around it, and it must be a new "
        "or empty folder or a copy of Vulcan's vault. Vulcan doesn't move its notes: to keep "
        "its memories, copy the old folder to the new place first.",
        "path",
    ),
    # --- Model ---
    Setting(
        "model.default_model",
        "model",
        "Chat model",
        "The Ollama model Vulcan talks with. It must be an instruct (non-thinking) build: "
        "a thinking-only model such as plain qwen3:4b reasons for minutes on a CPU.",
        "text",
        pattern=r"^[A-Za-z0-9._:/-]+$",
        pattern_help="an Ollama model tag, such as qwen3:4b-instruct-2507-q4_K_M",
        max_length=120,
    ),
    Setting(
        "model.ollama_url",
        "model",
        "Ollama address",
        "Where Ollama listens. Only this computer is allowed: Vulcan never sends your chats "
        "elsewhere.",
        "text",
        max_length=100,
    ),
    Setting(
        "model.temperature",
        "model",
        "Creativity (temperature)",
        "Lower is steadier and more literal, higher more varied. 0.7 is the default.",
        "float",
        live=True,
        minimum=0.0,
        maximum=1.5,
    ),
    Setting(
        "model.keep_alive",
        "model",
        "Keep the model loaded for",
        "An Ollama duration such as 30m or 1h, -1 for always, or empty for Ollama's own 5 "
        "minutes. Unloaded, the next reply waits 70-100 s for the model to load on a CPU.",
        "text",
        live=True,
        optional=True,
        pattern=r"^(-1|\d+|(\d+(\.\d+)?(ms|s|m|h))+)$",
        pattern_help="a duration such as 30m, 1h or 1h30m, a number of seconds, or -1",
        max_length=20,
    ),
    Setting(
        "model.generation_timeout_seconds",
        "model",
        "Reply timeout (seconds)",
        "How long Vulcan waits for one reply before giving up.",
        "int",
        minimum=30,
        maximum=900,
    ),
    # --- Voice ---
    Setting(
        "voice.stt_model",
        "voice",
        "Speech-to-text model",
        "The Whisper model that turns what you say into text.",
        "choice",
        choices=WHISPER_MODELS,
    ),
    Setting(
        "voice.stt_partial_model",
        "voice",
        "Live text while you speak",
        "A smaller Whisper model for the words shown while you're still talking.",
        "choice",
        choices=(("", "Off"), ("tiny.en", "tiny.en"), ("base.en", "base.en")),
    ),
    Setting(
        "voice.stt_language",
        "voice",
        "Spoken language",
        "A language code such as en, or empty to detect it. The .en models only know English.",
        "text",
        live=True,
        optional=True,
        pattern=r"^[a-z]{2,3}$",
        pattern_help="a two- or three-letter code such as en",
        max_length=3,
    ),
    Setting(
        "voice.stt_hint",
        "voice",
        "Spelling hint",
        "Words Whisper is told to expect, so it writes Vulcan rather than vulture. Empty for "
        "none.",
        "text",
        live=True,
        optional=True,
    ),
    Setting(
        "voice.tts_voice",
        "voice",
        "Piper voice",
        "The voice Vulcan speaks with, downloaded on first use (see the Piper voice list).",
        "text",
        pattern=r"^[a-z]{2,3}_[A-Z]{2}-[A-Za-z0-9_]+-(x_low|low|medium|high)$",
        pattern_help="a Piper voice name such as en_GB-alan-medium",
        max_length=80,
    ),
    Setting(
        "voice.tts_metallic",
        "voice",
        "Metallic voice",
        "A forge-metal filter on Vulcan's voice: off, light or strong. Made on this computer.",
        "choice",
        live=True,
        choices=(("off", "Off"), ("light", "Light"), ("strong", "Strong")),
    ),
    Setting(
        "voice.stt_threads",
        "voice",
        "Whisper CPU threads",
        "0 lets Whisper choose.",
        "int",
        minimum=0,
        maximum=32,
    ),
    Setting(
        "voice.tts_threads",
        "voice",
        "Piper CPU threads",
        "0 uses every core, which measured 2-3x slower than 4 on a 12-thread laptop.",
        "int",
        minimum=0,
        maximum=32,
    ),
    Setting(
        "voice.speaker_threshold",
        "voice",
        "Voice ID strictness",
        'How closely speech must match your enrolled voice (0.2-0.8) when "Only answer my '
        'voice" is on. Higher turns away more strangers, and more often you on a bad mic.',
        "float",
        live=True,
        minimum=0.2,
        maximum=0.8,
    ),
    # --- Wake word ---
    Setting(
        "voice.wake_engine",
        "wake",
        "Wake word engine",
        "Whisper listens for any word you choose. openWakeWord is lighter but only knows "
        "phrases it has a model of.",
        "choice",
        choices=(("whisper", "Whisper (any word)"), ("openwakeword", "openWakeWord (model)")),
    ),
    Setting(
        "voice.wake_word",
        "wake",
        "Wake word",
        "The word the Whisper engine listens for.",
        "text",
        live=True,
        pattern=r"^[A-Za-z][A-Za-z '\-]{1,29}$",
        pattern_help="2 to 30 letters (spaces allowed)",
        max_length=30,
    ),
    Setting(
        "voice.wake_stt_model",
        "wake",
        "Wake word Whisper model",
        "The model the Whisper engine checks each burst of speech with.",
        "choice",
        choices=(("tiny.en", "tiny.en (default)"), ("base.en", "base.en (more accurate)")),
    ),
    Setting(
        "voice.wake_model",
        "wake",
        "openWakeWord model",
        "A pretrained model name, or the full path of your own .onnx file.",
        "text",
        pattern=r"^[^<>|?*\"]+$",
        pattern_help="a model name or a file path",
        max_length=300,
    ),
    Setting(
        "voice.wake_threshold",
        "wake",
        "openWakeWord sensitivity",
        "The score (0.1-0.95) at which the wake word counts as heard. Lower hears it more "
        "easily, and wrongly more often.",
        "float",
        minimum=0.1,
        maximum=0.95,
    ),
    Setting(
        "voice.wake_verifier",
        "wake",
        "openWakeWord voice verifier",
        "A .pkl file made with python -m vulcan.wake_verifier, or empty for none.",
        "file",
        optional=True,
        suffix=".pkl",
    ),
    # --- Safety ---
    Setting(
        "approvals.timeout_seconds",
        "safety",
        "Approval wait (seconds)",
        "How long an approval pop-up waits for you. No answer in time always means Deny.",
        "int",
        live=True,
        minimum=15,
        maximum=300,
    ),
    # --- Folders ---
    Setting(
        "watch.folders",
        "folders",
        "Watched folders",
        "Folders whose changed files Vulcan notes in the Life Log (names, sizes and times "
        "only; it never opens the files). One per line; none turns watching off.",
        "paths",
        optional=True,
    ),
    Setting(
        "watch.interval_seconds",
        "folders",
        "Check every (seconds)",
        "How often watched folders are checked.",
        "float",
        minimum=5,
        maximum=3600,
    ),
    Setting(
        "git.repos",
        "folders",
        "Git repositories",
        "Repositories the read-only git skill may look at. One per line.",
        "paths",
        optional=True,
    ),
    # --- System ---
    Setting(
        "web.browser",
        "system",
        "Web browser",
        "The browser web searches open in. Automatic uses this computer's default browser. A "
        "browser that isn't installed falls back to the default one, and the reply says so.",
        "choice",
        live=True,
        choices=BROWSER_CHOICES,
    ),
    Setting(
        "web.browser_path",
        "system",
        "Custom browser program",
        "The full path of the browser's program, used when Web browser is Custom, such as "
        "/snap/bin/opera-gx or C:\\Users\\you\\AppData\\Local\\Programs\\Opera GX\\opera.exe.",
        "file",
        live=True,
        optional=True,
    ),
    Setting(
        "web.searxng_url",
        "system",
        "SearXNG address",
        "The SearXNG search engine on this computer that Vulcan reads web results from "
        "(scripts/searxng_setup.sh sets one up at http://127.0.0.1:8888). Empty, or not "
        "running: web searches open in the browser instead.",
        "text",
        live=True,
        optional=True,
        max_length=100,
    ),
    Setting(
        "brief.time",
        "system",
        "Morning brief time",
        "When Vulcan shows the daily brief (24-hour, such as 07:30): in the first HUD open at "
        'or after this time, once a day. Empty turns it off; "morning brief" still asks for it.',
        "text",
        live=True,
        optional=True,
        pattern=r"^([01]\d|2[0-3]):[0-5]\d$",
        pattern_help="a 24-hour time such as 07:30",
        max_length=5,
    ),
    Setting(
        "weather.location",
        "system",
        "Weather location",
        'Your town, such as Pune, India (or latitude, longitude), for "what\'s the weather" and '
        "the morning brief. Only this is sent, to Open-Meteo (free, no account). Empty turns "
        "weather off.",
        "text",
        live=True,
        optional=True,
        max_length=80,
    ),
    Setting(
        "weather.units",
        "system",
        "Weather units",
        "Temperatures and wind in metric or US units.",
        "choice",
        live=True,
        choices=WEATHER_UNITS,
    ),
    Setting(
        "home.url",
        "system",
        "Home Assistant address",
        "Where your Home Assistant runs, for the smarthome and homesecurity skills, such as "
        "http://localhost:8123 (on this computer) or http://homeassistant.local:8123. Its "
        "access token is set in the Home Assistant box below. Empty turns it off.",
        "text",
        live=True,
        optional=True,
        max_length=120,
    ),
    Setting(
        "bridge.port",
        "system",
        "HUD port",
        "The port the HUD is served on (always 127.0.0.1, this computer only).",
        "int",
        minimum=1024,
        maximum=65535,
    ),
    Setting(
        "bridge.phone_host",
        "system",
        "Phone access (Tailscale name)",
        "This computer's Tailscale name, such as sgthinkpadt14.tail1234.ts.net, to open the HUD "
        "on your phone through `tailscale serve` (see MANUAL.md, Phone access). Vulcan still "
        "listens on this computer only; your phone signs in with the QR code shown below. Empty "
        "turns it off.",
        "text",
        optional=True,
        pattern=r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*\.ts\.net",
        pattern_help="a Tailscale name ending in .ts.net",
        max_length=120,
    ),
    Setting(
        "logging.level",
        "system",
        "Log detail",
        "How much Vulcan writes to its log.",
        "choice",
        choices=(
            ("DEBUG", "Debug"),
            ("INFO", "Info"),
            ("WARNING", "Warnings"),
            ("ERROR", "Errors only"),
        ),
    ),
)

BY_KEY = {s.key: s for s in SETTINGS}
PATH_KEYS = ("knowledge.vault_path", "obsidian.vault_path")


def get_value(config: "VulcanConfig", key: str) -> Any:
    section, field = key.split(".", 1)
    return getattr(getattr(config, section), field)


def set_value(config: "VulcanConfig", key: str, value: Any) -> None:
    section, field = key.split(".", 1)
    setattr(getattr(config, section), field, value)


# --- reading and checking one value ---


def _clean_path(raw: str) -> str:
    """A path as typed or pasted: Windows "Copy as path" adds quotes; ~ is the home folder."""
    text = raw.strip().strip('"').strip("'").strip()
    return os.path.normpath(os.path.expanduser(text)) if text else ""


def _path(setting: Setting, raw: Any) -> str:
    if not isinstance(raw, str):
        raise ValueError("Must be a folder path.")
    if len(raw) > 1000:
        raise ValueError("That path is too long.")
    path = _clean_path(raw)
    if not path:
        if setting.optional:
            return ""
        raise ValueError("Can't be empty.")
    if not os.path.isabs(path):
        raise ValueError("Use a full path, such as C:\\Users\\you\\Notes.")
    return path


def coerce(setting: Setting, raw: Any) -> Any:
    """The value to save for raw, or ValueError with a message for the HUD."""
    kind = setting.kind
    if kind in ("int", "float"):
        if isinstance(raw, bool):
            raise ValueError("Must be a number.")
        try:
            number: float = int(raw) if kind == "int" else float(raw)
        except (TypeError, ValueError):
            raise ValueError("Must be a whole number." if kind == "int" else "Must be a number.")
        if kind == "int" and isinstance(raw, float) and raw != int(raw):
            raise ValueError("Must be a whole number.")
        if number != number or (setting.minimum is not None and number < setting.minimum):
            raise ValueError(f"Must be at least {setting.minimum:g}.")
        if setting.maximum is not None and number > setting.maximum:
            raise ValueError(f"Must be at most {setting.maximum:g}.")
        return number
    if kind == "choice":
        allowed = [v for v, _label in setting.choices]
        if raw not in allowed:
            raise ValueError("Pick one of the listed options.")
        return raw
    if kind == "text":
        if not isinstance(raw, str):
            raise ValueError("Must be text.")
        text = raw.strip()
        if len(text) > setting.max_length:
            raise ValueError(f"At most {setting.max_length} characters.")
        if not text:
            if setting.optional:
                return ""
            raise ValueError("Can't be empty.")
        if setting.key == "bridge.phone_host":
            # Pasted from the Tailscale app or the address bar: "https://Name.tail1.ts.net/".
            text = re.sub(r"^https?://", "", text, flags=re.IGNORECASE).split("/")[0]
            text = text.split(":")[0].lower().rstrip(".")
        if setting.pattern and not re.fullmatch(setting.pattern, text):
            raise ValueError(f"Must be {setting.pattern_help}.")
        if setting.key in ("model.ollama_url", "web.searxng_url"):
            parts = urlsplit(text)
            if parts.scheme not in ("http", "https") or (parts.hostname or "") not in LOCAL_HOSTS:
                what = "Ollama" if setting.key == "model.ollama_url" else "SearXNG"
                raise ValueError(
                    f"Must be http://127.0.0.1:<port> or localhost: {what} on this computer."
                )
        if setting.key == "home.url" and text:
            return _home_url(text)
        return text
    if kind == "file":
        path = _path(setting, raw)
        if path:
            if not path.lower().endswith(setting.suffix):
                raise ValueError(f"Must be a {setting.suffix} file.")
            if not os.path.isfile(path):
                raise ValueError("No such file.")
        return path
    if kind == "path":
        return _path(setting, raw)
    if kind == "paths":
        items = raw if isinstance(raw, list) else str(raw or "").splitlines()
        if not all(isinstance(i, str) for i in items):
            raise ValueError("Must be a list of folder paths.")
        folders: list[str] = []
        for item in items:
            path = _path(Setting(setting.key, "", "", "", "path", optional=True), item)
            if not path:
                continue
            if not os.path.isdir(path):
                raise ValueError(f"No folder at {path}.")
            if path not in folders:
                folders.append(path)
        if len(folders) > 50:
            raise ValueError("At most 50 folders.")
        return os.pathsep.join(folders)
    raise ValueError(f"Unknown kind {kind}")  # pragma: no cover


def _home_url(text: str) -> str:
    """Home Assistant's address: http(s), a host and maybe a port, nothing else. Plain http
    is normal for it on a home network; the token is only ever sent here."""
    text = text.rstrip("/")
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 (raises ValueError for a bad port)
    except ValueError:
        raise ValueError("That isn't a web address.") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("Must start with http:// or https://, such as http://localhost:8123.")
    if parts.username or parts.password or parts.path or parts.query or parts.fragment:
        raise ValueError("Just the address and port, such as http://homeassistant.local:8123.")
    return text


# --- the two vaults ---


def _real(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.expanduser(path)))


def overlaps(a: str, b: str) -> bool:
    """True when a and b are the same folder or one is inside the other (links followed)."""
    ra, rb = _real(a), _real(b)
    try:
        common = os.path.commonpath([ra, rb])
    except ValueError:  # different drives
        return False
    return common in (ra, rb)


def _too_broad(path: str) -> bool:
    """A drive root or the home folder: never a vault Vulcan writes in."""
    real = _real(path)
    return os.path.dirname(real) == real or real == _real(str(Path.home()))


def looks_like_vulcan_vault(path: str) -> bool:
    return any(os.path.isdir(os.path.join(path, m)) for m in VULCAN_VAULT_MARKERS)


def vault_conflict(config: "VulcanConfig") -> str | None:
    """Why Vulcan must not start with these vault folders, or None. Checked at every start."""
    writable = config.obsidian.vault_path
    if not writable:
        return "Vulcan's personal vault has no folder."
    if _too_broad(writable):
        return f"Vulcan's personal vault can't be a drive or your home folder ({writable})."
    knowledge = config.knowledge.vault_path
    if knowledge and overlaps(knowledge, writable):
        return (
            f"Vulcan's personal vault ({writable}) is your read-only main vault ({knowledge}), "
            "inside it or around it. Vulcan writes in its own vault, so it won't start like "
            "this: point VULCAN_OBSIDIAN_VAULT_PATH (or the setting) at another folder."
        )
    return None


def check_vaults(config: "VulcanConfig", changed: set[str]) -> dict[str, str]:
    """Problems with the vault folders of a candidate config, by setting key."""
    problems: dict[str, str] = {}
    knowledge = config.knowledge.vault_path
    writable = config.obsidian.vault_path
    if "obsidian.vault_path" in changed and writable:
        if _too_broad(writable):
            problems["obsidian.vault_path"] = "Can't be a whole drive or your home folder."
        elif os.path.exists(writable) and not os.path.isdir(writable):
            problems["obsidian.vault_path"] = "That's a file, not a folder."
        elif (
            os.path.isdir(writable)
            and any(os.scandir(writable))
            and not looks_like_vulcan_vault(writable)
        ):
            problems["obsidian.vault_path"] = (
                "That folder already holds other files. Pick a new or empty folder, or a copy "
                "of Vulcan's vault (it has System and LifeLog folders)."
            )
    if knowledge:
        if not os.path.isdir(knowledge):
            problems["knowledge.vault_path"] = "No folder there."
        else:
            for written, what in (
                (config.app.workspace_dir, "Vulcan's workspace"),
                (config.chroma.persist_directory, "Vulcan's search index"),
            ):
                if written and overlaps(knowledge, written):
                    problems["knowledge.vault_path"] = (
                        f"Vulcan writes in {what} ({written}), which is this folder, inside "
                        "it or around it."
                    )
    if knowledge and writable and overlaps(knowledge, writable):
        message = (
            "Vulcan's personal vault can't be your main vault, a folder inside it, or a "
            "folder around it."
        )
        for key in PATH_KEYS:
            if key in changed:
                problems.setdefault(key, message)
        if not changed & set(PATH_KEYS):
            problems.setdefault("obsidian.vault_path", message)
    return problems


# --- the file ---


def settings_path(config: "VulcanConfig") -> Path:
    override = os.environ.get(SETTINGS_FILE_ENV)
    return Path(override) if override else Path(config.app.workspace_dir) / SETTINGS_FILE


def read_saved(path: Path) -> dict[str, Any]:
    """The saved values by key (unknown keys dropped); {} when there's no usable file."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    values = data.get("values") if isinstance(data, dict) else None
    if not isinstance(values, dict):
        return {}
    return {k: v for k, v in values.items() if k in BY_KEY}


def write_saved(path: Path, values: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"version": 1, "values": values}, indent=2, sort_keys=True), encoding="utf-8"
    )
    os.replace(tmp, path)


def validate(
    config: "VulcanConfig", values: dict[str, Any], changed: set[str]
) -> tuple[dict[str, Any], dict[str, str]]:
    """Coerces values onto config (in place) and checks the vaults.

    Returns the coerced values and the problems by key; keys with a problem are left at what
    config had.
    """
    coerced: dict[str, Any] = {}
    problems: dict[str, str] = {}
    previous: dict[str, Any] = {}
    for key, raw in values.items():
        try:
            coerced[key] = coerce(BY_KEY[key], raw)
        except ValueError as e:
            problems[key] = str(e)
            continue
        previous[key] = get_value(config, key)
        set_value(config, key, coerced[key])
    for key, message in check_vaults(config, changed & set(coerced)).items():
        problems.setdefault(key, message)
    for key in problems:
        if key in previous:
            set_value(config, key, previous[key])
        coerced.pop(key, None)
    return coerced, problems


def apply_saved_settings(config: "VulcanConfig") -> None:
    """Puts the values saved from the HUD onto config. One that fails its checks is skipped,
    and the reason kept in config.settings_problems for the HUD."""
    saved = read_saved(settings_path(config))
    if not saved:
        config.settings_problems = {}
        return
    _coerced, problems = validate(config, saved, set(saved))
    config.settings_problems = problems
    if problems:
        from vulcan.utils.logging import get_logger

        for key, message in problems.items():
            get_logger("settings").warning(f"Saved setting {key} skipped: {message}")
