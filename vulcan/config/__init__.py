"""Configuration models and loading mechanics for Vulcan AI OS."""

import json
import os
from pathlib import Path
from typing import Any

# The checkout Vulcan runs from. Relative data paths are read against it, not against the folder
# Vulcan happens to be started in, so the startup script, the tray and `python -m vulcan.startup
# open` all find the same workspace (and the same sign-in token) wherever they're run from.
REPO_DIR = Path(__file__).resolve().parents[2]
DEFAULT_WORKSPACE = "./vulcan/workspace"


class AppConfig:
    """General application settings."""

    def __init__(self) -> None:
        self.name: str = "Vulcan AI Operating System"
        self.version: str = "0.1.0"
        self.debug: bool = False
        self.environment: str = "production"
        self.workspace_dir: str = DEFAULT_WORKSPACE


class LoggingConfig:
    """Logging configuration settings."""

    def __init__(self) -> None:
        self.level: str = "INFO"
        self.log_to_file: bool = True
        self.log_file_path: str = "./logs/vulcan.log"
        self.rotation: str = "10 MB"
        self.retention: str = "1 week"
        self.structured: bool = True


class ModelConfig:
    """Model/Inference service configuration settings."""

    def __init__(self) -> None:
        # 127.0.0.1, not localhost: on Windows "localhost" tries IPv6 first, and Ollama only
        # listens on IPv4, which cost about 2 s on every request.
        self.ollama_url: str = "http://127.0.0.1:11434"
        # Small enough to run on CPU-only hardware. Override with VULCAN_MODEL_DEFAULT_MODEL.
        # Must be a non-thinking (instruct) model: the plain "qwen3:4b" tag pulls a thinking-only
        # build that ignores think=false and reasons for minutes before answering on CPU.
        self.default_model: str = "qwen3:4b-instruct-2507-q4_K_M"
        self.temperature: float = 0.7
        # Timeout for quick status calls (health checks, model lists).
        self.timeout_seconds: int = 10
        # Timeout for generation calls. CPU inference can take minutes for long replies.
        self.generation_timeout_seconds: int = 300
        # Ask thinking-capable models (e.g. Qwen3) to answer directly, without a reasoning pass.
        self.disable_thinking: bool = True
        # How long Ollama keeps the model loaded after a request (VULCAN_MODEL_KEEP_ALIVE): an
        # Ollama duration such as "1h", "-1" for always, or "" for Ollama's own default (5 min).
        # Unloaded, the next reply waits for the model to load and the whole prompt to be read
        # again: 70-100 s on a CPU, against 5-15 s with the model still in memory.
        self.keep_alive: str = "1h"


class UIConfig:
    """User Interface configuration settings."""

    def __init__(self) -> None:
        self.theme: str = "dark"
        self.width: int = 1200
        self.height: int = 800
        self.persist_layout: bool = True


class SQLiteConfig:
    """SQLite Database configuration settings."""

    def __init__(self, db_path: str = "./vulcan/workspace/vulcan.db") -> None:
        self.db_path: str = db_path
        self.timeout_seconds: int = 5


class ChromaConfig:
    """ChromaDB configuration settings."""

    def __init__(self, persist_directory: str = "./vulcan/workspace/chroma") -> None:
        self.persist_directory: str = persist_directory
        self.collection_name: str = "vulcan_memories"


class ObsidianConfig:
    """Obsidian vault configuration settings."""

    def __init__(self, vault_path: str = "~/.vulcan/obsidian_vault/") -> None:
        self.vault_path: str = os.path.expanduser(vault_path)


class KnowledgeConfig:
    """The user's personal Obsidian vault, used read-only as a knowledge source for replies.

    Not Vulcan's own memory vault (ObsidianConfig). Off while vault_path is empty; set it with
    VULCAN_KNOWLEDGE_VAULT_PATH.
    """

    def __init__(self) -> None:
        self.vault_path: str = ""


class MemoryRetrievalConfig:
    """Configurable weights for multidimensional memory retrieval."""

    def __init__(self) -> None:
        self.similarity_weight: float = 0.4
        self.recency_weight: float = 0.2
        self.importance_weight: float = 0.2
        self.confidence_weight: float = 0.2


class BridgeConfig:
    """Bridge server (browser HUD <-> cognitive loop) settings.

    The server always binds to 127.0.0.1; only the port is configurable (VULCAN_BRIDGE_PORT).
    phone_host: this computer's Tailscale name, such as sgthinkpadt14.tail1234.ts.net
    (VULCAN_BRIDGE_PHONE_HOST). When set, a page served by `tailscale serve` under that name (on
    your own phone, signed in with the access token) is let in too. "" = this computer only.
    """

    def __init__(self) -> None:
        self.port: int = 8765
        self.phone_host: str = ""


class GitConfig:
    """Repositories the read-only git skill may look at.

    repos: folder paths separated by the OS path separator (';' on Windows, ':' elsewhere). Set it
    with VULCAN_GIT_REPOS. Empty means the git skill has nothing to look at.
    """

    def __init__(self) -> None:
        self.repos: str = ""


class WatchConfig:
    """Folders Vulcan watches for changed files (ROADMAP Phase 9), noted in the Life Log.

    folders: folder paths separated by the OS path separator (';' on Windows), set with
    VULCAN_WATCH_FOLDERS. Empty (the default) means nothing is watched. Files are only listed
    and their sizes and times compared; their contents are never read.
    interval_seconds: how often the folders are checked (VULCAN_WATCH_INTERVAL_SECONDS).
    """

    def __init__(self) -> None:
        self.folders: str = ""
        self.interval_seconds: float = 30.0


class VoiceConfig:
    """Local voice: faster-whisper speech-to-text and Piper text-to-speech, both on the CPU.

    stt_model: a faster-whisper model name (VULCAN_VOICE_STT_MODEL). "base.en" is quick on a
    laptop CPU; "small.en" is more accurate and about three times slower.
    stt_language: spoken language code, or "" to detect it (VULCAN_VOICE_STT_LANGUAGE).
    stt_threads: CPU threads for Whisper, 0 for its default (VULCAN_VOICE_STT_THREADS).
    tts_voice: a Piper voice name (VULCAN_VOICE_TTS_VOICE), downloaded on first use.
    tts_threads: CPU threads for Piper, 0 for onnxruntime's default (VULCAN_VOICE_TTS_THREADS).
    The default, all cores, measured 2-3x slower per sentence on a 12-thread laptop CPU than 4.
    tts_metallic: a metallic filter on Piper's voice: "off", "light" or "strong"
    (VULCAN_VOICE_TTS_METALLIC). Done in numpy on this computer, after Piper.
    voices_dir: where Piper voices are kept; "" means <workspace>/voices (VULCAN_VOICE_VOICES_DIR).
    stt_partial_model: a smaller faster-whisper model for the live text shown while you speak,
    or "" for no live text (VULCAN_VOICE_STT_PARTIAL_MODEL).
    stt_hint: text Whisper is told to expect, so it spells the name "Vulcan" rather than
    "vulture" or "Volcan"; "" for none (VULCAN_VOICE_STT_HINT). Used for every transcription,
    the wake word check included.
    The wake word itself is off until switched on in the HUD.
    wake_engine: how the wake word is heard (VULCAN_VOICE_WAKE_ENGINE). "whisper" (the default)
    turns each short burst of speech into text with a tiny Whisper model and looks for wake_word
    in it: any word works, nothing to train. "openwakeword" runs an openWakeWord model
    (wake_model) on the audio itself: lighter and quicker, but only for phrases it has a model of.
    wake_word: the word the "whisper" engine listens for (VULCAN_VOICE_WAKE_WORD).
    wake_stt_model: the faster-whisper model that engine uses (VULCAN_VOICE_WAKE_STT_MODEL).
    wake_model: an openWakeWord model, either the name of a pretrained one (downloaded on first
    use) or a path to an .onnx file (VULCAN_VOICE_WAKE_MODEL).
    wake_threshold: openWakeWord's score (0-1) at which the wake word counts as heard
    (VULCAN_VOICE_WAKE_THRESHOLD).
    wake_verifier: a custom verifier for the openWakeWord model, trained on your own voice with
    `python -m vulcan.wake_verifier` (a .pkl file), or "" for none (VULCAN_VOICE_WAKE_VERIFIER).
    speaker_model: the voice ID model (VULCAN_VOICE_SPEAKER_MODEL): the name of a sherpa-onnx
    speaker-recognition model, downloaded on first use, or the full path of an .onnx file.
    speaker_threshold: how closely speech must match your enrolled voice (0-1) when "Only
    answer my voice" is on (VULCAN_VOICE_SPEAKER_THRESHOLD). Clips under 2 s get 0.1 less.
    """

    def __init__(self) -> None:
        self.stt_model: str = "base.en"
        self.stt_language: str = "en"
        self.stt_threads: int = 0
        self.tts_voice: str = "en_GB-alan-medium"
        self.tts_threads: int = 4
        self.tts_metallic: str = "off"
        self.voices_dir: str = ""
        self.stt_partial_model: str = "tiny.en"
        self.stt_hint: str = "Vulcan."
        self.wake_engine: str = "whisper"
        self.wake_word: str = "vulcan"
        self.wake_stt_model: str = "tiny.en"
        self.wake_model: str = "hey_jarvis_v0.1"
        self.wake_threshold: float = 0.5
        self.wake_verifier: str = ""
        self.speaker_model: str = "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx"
        self.speaker_threshold: float = 0.45


class ApprovalsConfig:
    """Approval pop-ups (vulcan/core/approvals.py).

    timeout_seconds: how long an approval request waits for an answer before it is denied
    (VULCAN_APPROVALS_TIMEOUT_SECONDS). Running out of time always means "deny".
    """

    def __init__(self) -> None:
        self.timeout_seconds: float = 60.0


class WebConfig:
    """The websearch skill (HUD Settings > System).

    browser: "auto" for the computer's default browser, a name from
    vulcan/skills/websearch/skill.py BROWSERS (chrome, firefox, edge, opera_gx, ...), or "custom"
    for the program in browser_path (VULCAN_WEB_BROWSER, VULCAN_WEB_BROWSER_PATH).
    searxng_url: the SearXNG search engine on this computer that Vulcan reads results from
    (VULCAN_WEB_SEARXNG_URL). "" turns it off; when it isn't running, searches open in the
    browser.
    """

    def __init__(self) -> None:
        self.browser: str = "auto"
        self.browser_path: str = ""
        self.searxng_url: str = "http://127.0.0.1:8888"


class BriefConfig:
    """The daily morning brief (vulcan/services/reminders.py).

    time: "HH:MM", 24-hour, local time (VULCAN_BRIEF_TIME). The brief is shown once a day in
    the first HUD open at or after this time (up to 12 hours later). "" turns it off; you can
    still ask for it with "morning brief".
    """

    def __init__(self) -> None:
        self.time: str = "07:30"


class WeatherConfig:
    """Weather from Open-Meteo, free and without a key (vulcan/services/weather.py).

    location: a town ("Pune, India"), or "latitude, longitude" (VULCAN_WEATHER_LOCATION). It is
    sent to Open-Meteo to find the place and its forecast. "" (the default) turns weather off.
    units: "celsius" (°C, km/h) or "fahrenheit" (°F, mph) (VULCAN_WEATHER_UNITS).
    """

    def __init__(self) -> None:
        self.location: str = ""
        self.units: str = "celsius"


class HomeConfig:
    """Home Assistant, for the smarthome and homesecurity skills (vulcan/services/home_assistant.py).

    url: its address, such as http://localhost:8123 or http://homeassistant.local:8123
    (VULCAN_HOME_URL, HUD Settings > System). "" = not set up. The access token is not a
    setting: it is kept in <workspace>/home_assistant_token or VULCAN_HOME_TOKEN.
    """

    def __init__(self) -> None:
        self.url: str = ""


class VulcanConfig:
    """Main layered configuration container for Vulcan AI OS."""

    def __init__(self) -> None:
        self.app = AppConfig()
        self.logging = LoggingConfig()
        self.model = ModelConfig()
        self.ui = UIConfig()
        self.sqlite = SQLiteConfig()
        self.chroma = ChromaConfig()
        self.obsidian = ObsidianConfig()
        self.knowledge = KnowledgeConfig()
        self.retrieval = MemoryRetrievalConfig()
        self.bridge = BridgeConfig()
        self.git = GitConfig()
        self.voice = VoiceConfig()
        self.watch = WatchConfig()
        self.approvals = ApprovalsConfig()
        self.web = WebConfig()
        self.brief = BriefConfig()
        self.weather = WeatherConfig()
        self.home = HomeConfig()
        # Settings saved from the HUD that were skipped at load, by key, with the reason.
        self.settings_problems: dict[str, str] = {}


def load_config(
    config_dict: dict[str, Any] | None = None,
    config_filepath: str | None = None,
    saved_settings: bool = True,
) -> VulcanConfig:
    """Loads configuration by resolving priorities:

    1. Defaults
    2. Configuration File (JSON/YAML/etc. - loaded here via dict)
    3. Runtime overrides (via config_dict parameter)
    4. Environment Variables (prefixed with VULCAN_)
    5. Settings saved from the HUD's Settings module (<workspace>/settings.json), unless
       saved_settings is False. Each is checked again here; one that no longer passes is
       skipped (see vulcan/config/settings.py).
    """
    config = VulcanConfig()

    # Load custom configuration from file if specified
    if config_filepath and os.path.exists(config_filepath):
        try:
            with open(config_filepath) as f:
                file_data = json.load(f)
                config = _overlay_dict(config, file_data)
        except Exception:
            pass

    # Apply runtime configurations override
    if config_dict:
        config = _overlay_dict(config, config_dict)

    # Process environment variable overrides
    # (e.g. VULCAN_OBSIDIAN_VAULT_PATH or VULCAN_MODEL_DEFAULT_MODEL)
    for env_key, env_val in os.environ.items():
        if env_key.startswith("VULCAN_"):
            parts = env_key[7:].lower().split("_")
            if len(parts) >= 2:
                category = parts[0]
                field = "_".join(parts[1:])
                if hasattr(config, category):
                    target = getattr(config, category)
                    if hasattr(target, field):
                        # Convert type of env_val to match original type of default
                        orig_val = getattr(target, field)
                        try:
                            if isinstance(orig_val, bool):
                                # bool("false") is True, so parse booleans explicitly.
                                lowered = env_val.strip().lower()
                                if lowered not in (
                                    "1",
                                    "true",
                                    "yes",
                                    "on",
                                    "0",
                                    "false",
                                    "no",
                                    "off",
                                ):
                                    raise ValueError(f"Not a boolean: {env_val}")
                                converted_val: Any = lowered in ("1", "true", "yes", "on")
                            else:
                                converted_val = type(orig_val)(env_val)
                            setattr(target, field, converted_val)
                        except Exception:
                            setattr(target, field, env_val)

    _place_data(config)
    if saved_settings:
        from vulcan.config.settings import apply_saved_settings

        apply_saved_settings(config)
    return config


def _place_data(config: VulcanConfig) -> None:
    """Puts the database and the search index in the workspace when only the workspace was
    moved (VULCAN_APP_WORKSPACE_DIR), and reads relative data paths against the checkout."""
    workspace = config.app.workspace_dir
    if workspace != DEFAULT_WORKSPACE:
        if config.sqlite.db_path == SQLiteConfig().db_path:
            config.sqlite.db_path = os.path.join(workspace, "vulcan.db")
        if config.chroma.persist_directory == ChromaConfig().persist_directory:
            config.chroma.persist_directory = os.path.join(workspace, "chroma")

    def anchored(path: str) -> str:
        expanded = os.path.expanduser(path)
        return expanded if os.path.isabs(expanded) else os.path.normpath(REPO_DIR / expanded)

    config.app.workspace_dir = anchored(config.app.workspace_dir)
    config.sqlite.db_path = anchored(config.sqlite.db_path)
    config.chroma.persist_directory = anchored(config.chroma.persist_directory)
    config.logging.log_file_path = anchored(config.logging.log_file_path)


def _overlay_dict(config: VulcanConfig, overlay: dict[str, Any]) -> VulcanConfig:
    """Helper to overlay standard nested dict onto the vulcan config."""
    for category, settings in overlay.items():
        if hasattr(config, category) and isinstance(settings, dict):
            target = getattr(config, category)
            for k, v in settings.items():
                if hasattr(target, k):
                    setattr(target, k, v)
        elif hasattr(config, category):
            setattr(config, category, settings)
    return config
