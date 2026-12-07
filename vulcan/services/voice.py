"""Local speech: faster-whisper for speech-to-text and Piper for text-to-speech.

Both run on the CPU, on this machine. Audio and text never leave it; the only network use is a
one-time download of the models the first time they're needed (faster-whisper fetches its model
from Hugging Face, and Piper voices are fetched from the rhasspy/piper-voices repo there).

The wake word uses openWakeWord (also in the voice extra) with a pretrained model fetched from
the openWakeWord releases on GitHub on first use. It is off until switched on in the HUD; while
it is on, the HUD streams mic audio to this server over the loopback, where it is checked 80 ms
at a time and thrown away.

All of these packages are optional (`pip install -e .[voice]`). Without them, `available()` says
so and the HUD hides its voice controls; nothing else changes.
"""

import importlib.util
import io
import json
import re
import threading
import wave
from pathlib import Path
from typing import Any

import httpx

from vulcan.config import VoiceConfig
from vulcan.utils.logging import get_logger

logger = get_logger("voice")

# The HUD sends 16 kHz mono 16-bit PCM: the format Whisper works in.
SAMPLE_RATE = 16000
# Longest utterance accepted (the HUD cuts one off at 20 s).
MAX_SECONDS = 30
MAX_AUDIO_BYTES = SAMPLE_RATE * 2 * MAX_SECONDS
# Longest text spoken in one request (the HUD sends a sentence at a time).
MAX_SPEAK_CHARS = 1000

# openWakeWord's pretrained models, and the two feature models every wake word model runs on.
WAKE_MODEL_URL = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/{name}.onnx"
WAKE_FEATURE_MODELS = ("melspectrogram", "embedding_model")
# After a detection, the same phrase can't trigger again for this long.
WAKE_REFRACTORY_SECONDS = 1.5

PIPER_VOICE_URL = (
    "https://huggingface.co/rhasspy/piper-voices/resolve/main/"
    "{family}/{code}/{name}/{quality}/{voice}{ext}?download=true"
)


class VoiceUnavailable(RuntimeError):
    """The package or model a voice feature needs is missing."""


def _installed(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def _piper_module() -> Any:
    """piper-tts 1.9 renamed its package to piper_tts; older releases (1.3+) call it piper."""
    if _installed("piper_tts"):
        import piper_tts

        return piper_tts
    import piper

    return piper


def _priming_audio() -> Any:
    """A second of faint noise, to run a model once before it's needed."""
    import numpy as np

    return (np.random.default_rng(0).standard_normal(SAMPLE_RATE) * 0.01).astype(np.float32)


def _run_whisper(model: Any, audio: Any, language: str | None, vad: bool) -> str:
    segments, _info = model.transcribe(
        audio,
        language=language,
        beam_size=1,  # greedy: much faster on CPU, barely less accurate for commands
        vad_filter=vad,
        condition_on_previous_text=False,
        without_timestamps=True,
    )
    return " ".join(s.text.strip() for s in segments).strip()


def pcm16_to_float(audio: bytes) -> Any:
    """16-bit little-endian PCM to the float32 array in [-1, 1] faster-whisper takes."""
    import numpy as np

    if len(audio) % 2:
        audio = audio[:-1]
    return np.frombuffer(audio, dtype="<i2").astype(np.float32) / 32768.0


def _download(url: str, target: Path) -> None:
    """Fetches url into target (via a .part file, so a broken download is never mistaken for a
    whole one)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    with httpx.stream("GET", url, follow_redirects=True, timeout=60.0) as response:
        if response.status_code != 200:
            raise VoiceUnavailable(
                f"Couldn't download {target.name} (HTTP {response.status_code})."
            )
        with open(tmp, "wb") as f:
            for chunk in response.iter_bytes():
                f.write(chunk)
    tmp.replace(target)


def wake_phrase(model: str) -> str:
    """What to say for a wake word model: "hey_jarvis_v0.1" -> "hey jarvis"."""
    stem = Path(model).name.removesuffix(".onnx")
    return re.sub(r"_v\d+(\.\d+)*$", "", stem).replace("_", " ").strip()


class WakeWordDetector:
    """One mic stream's wake word state. Feed it 16 kHz mono 16-bit PCM as it arrives."""

    def __init__(self, model: Any, threshold: float) -> None:
        self.model = model
        self.threshold = threshold
        self._quiet_samples = 0  # samples left in the refractory period after a detection

    def feed(self, pcm16: bytes) -> float:
        """The highest wake word score in this chunk if it counts as heard, else 0.0."""
        import numpy as np

        if len(pcm16) % 2:
            pcm16 = pcm16[:-1]
        audio = np.frombuffer(pcm16, dtype="<i2")
        if not len(audio):
            return 0.0
        scores = self.model.predict(audio)
        score = float(max(scores.values(), default=0.0))
        if self._quiet_samples > 0:
            self._quiet_samples -= len(audio)
            return 0.0
        if score < self.threshold:
            return 0.0
        self.model.reset()
        self._quiet_samples = int(SAMPLE_RATE * WAKE_REFRACTORY_SECONDS)
        return score


class VoiceService:
    """Loads each model on first use (or on `warm_up`) and keeps it for the server's lifetime.

    One lock per model: a transcription and a sentence of speech can run at the same time, but
    two calls never share a model.
    """

    def __init__(self, config: VoiceConfig, workspace_dir: str) -> None:
        self.config = config
        self.voices_dir = (
            Path(config.voices_dir).expanduser()
            if config.voices_dir
            else Path(workspace_dir) / "voices"
        )
        self.settings_path = Path(workspace_dir) / "voice_settings.json"
        self._stt: Any = None
        self._partial_stt: Any = None
        self._tts: Any = None
        self._stt_lock = threading.Lock()
        self._partial_lock = threading.Lock()
        self._tts_lock = threading.Lock()
        self._wake_lock = threading.Lock()
        self._warming = False

    # ---------- status ----------

    def available(self) -> dict[str, Any]:
        stt = _installed("faster_whisper")
        return {
            "stt": stt,
            "tts": _installed("piper_tts") or _installed("piper"),
            "stt_model": self.config.stt_model,
            "tts_voice": self.config.tts_voice,
            "partials": stt and bool(self.config.stt_partial_model),
            "wake": _installed("openwakeword"),
            "wake_enabled": self.wake_enabled(),
            "wake_phrase": wake_phrase(self.config.wake_model),
        }

    # ---------- saved settings ----------

    def _settings(self) -> dict[str, Any]:
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def wake_enabled(self) -> bool:
        """Whether the wake word is switched on. Off unless the user turned it on."""
        return self._settings().get("wake_enabled") is True

    def set_wake_enabled(self, enabled: bool) -> None:
        settings = self._settings()
        settings["wake_enabled"] = enabled
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    def warm_up(self) -> None:
        """Loads both models on a background thread, so the first sentence isn't slow."""
        if self._warming:
            return
        self._warming = True

        def load() -> None:
            status = self.available()
            # The first run of a freshly loaded model is several times slower than the rest
            # (measured: Piper 1 s for a sentence, then 40-240 ms), so each is run once here.
            for wanted, prime in (
                (status["tts"], self._prime_tts),
                (status["stt"], self._prime_stt),
                (status["partials"], self._prime_partial_stt),
            ):
                if not wanted:
                    continue
                try:
                    prime()
                except Exception as e:
                    logger.warning(f"Voice warm-up failed: {e}")

        threading.Thread(target=load, name="voice-warm-up", daemon=True).start()

    # ---------- speech-to-text ----------

    def _load_stt(self) -> Any:
        with self._stt_lock:
            if self._stt is None:
                if not _installed("faster_whisper"):
                    raise VoiceUnavailable(
                        "Speech-to-text needs faster-whisper: pip install -e .[voice]"
                    )
                from faster_whisper import WhisperModel

                logger.info(f"Loading Whisper model {self.config.stt_model!r} (CPU, int8)...")
                self._stt = WhisperModel(
                    self.config.stt_model,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=self.config.stt_threads,
                )
                logger.info("Whisper model loaded.")
            return self._stt

    def _load_partial_stt(self) -> Any:
        """The small model behind live text. Caller holds _partial_lock."""
        if self._partial_stt is None:
            if not _installed("faster_whisper"):
                raise VoiceUnavailable("Live text needs faster-whisper: pip install -e .[voice]")
            from faster_whisper import WhisperModel

            name = self.config.stt_partial_model
            logger.info(f"Loading Whisper model {name!r} for live text...")
            self._partial_stt = WhisperModel(
                name, device="cpu", compute_type="int8", cpu_threads=self.config.stt_threads
            )
        return self._partial_stt

    def _prime_stt(self) -> None:
        model = self._load_stt()
        with self._stt_lock:
            _run_whisper(model, _priming_audio(), self.config.stt_language or None, vad=False)

    def _prime_partial_stt(self) -> None:
        with self._partial_lock:
            model = self._load_partial_stt()
            _run_whisper(model, _priming_audio(), self.config.stt_language or None, vad=False)

    def _prime_tts(self) -> None:
        voice = self._load_tts()
        with self._tts_lock, wave.open(io.BytesIO(), "wb") as wav:
            voice.synthesize_wav("Ready.", wav)

    def transcribe_partial(self, pcm16: bytes) -> str | None:
        """Rough text of speech still in progress, from the smaller model. None when the last
        request is still running (the HUD shows the next one instead of queueing them up)."""
        if not self.config.stt_partial_model:
            raise ValueError("Live text is turned off (stt_partial_model is empty).")
        if len(pcm16) > MAX_AUDIO_BYTES:
            raise ValueError(f"Audio is longer than {MAX_SECONDS} seconds.")
        if len(pcm16) < SAMPLE_RATE // 10 * 2:
            return ""
        if not self._partial_lock.acquire(blocking=False):
            return None
        try:
            model = self._load_partial_stt()
            # No VAD pass: speech is known to be going on, and it saves time.
            return _run_whisper(
                model, pcm16_to_float(pcm16), self.config.stt_language or None, vad=False
            )
        finally:
            self._partial_lock.release()

    def transcribe(self, pcm16: bytes) -> str:
        """Text of a 16 kHz mono 16-bit PCM clip ("" for silence or noise)."""
        if len(pcm16) > MAX_AUDIO_BYTES:
            raise ValueError(f"Audio is longer than {MAX_SECONDS} seconds.")
        if len(pcm16) < SAMPLE_RATE // 10 * 2:  # under 0.1 s
            return ""
        model = self._load_stt()
        audio = pcm16_to_float(pcm16)
        language = self.config.stt_language or None
        with self._stt_lock:
            # VAD drops leading/trailing silence and pure-noise clips.
            return _run_whisper(model, audio, language, vad=True)

    # ---------- wake word ----------

    def _wake_files(self) -> tuple[Path, Path, Path]:
        """The wake word model and its two feature models, downloading any that are missing."""
        folder = self.voices_dir / "openwakeword"
        configured = self.config.wake_model
        if configured.endswith(".onnx"):
            model = Path(configured).expanduser()
            if not model.exists():
                raise VoiceUnavailable(f"Wake word model {configured!r} doesn't exist.")
        else:
            model = folder / f"{configured}.onnx"
        features = [folder / f"{name}.onnx" for name in WAKE_FEATURE_MODELS]
        for target in (*features, model):
            if not (target.exists() and target.stat().st_size > 0):
                logger.info(f"Downloading wake word file {target.name}...")
                _download(WAKE_MODEL_URL.format(name=target.stem), target)
        return model, features[0], features[1]

    def wake_detector(self) -> WakeWordDetector:
        """A detector for one mic stream (each keeps its own audio history)."""
        if not _installed("openwakeword"):
            raise VoiceUnavailable("The wake word needs openwakeword: pip install -e .[voice]")
        with self._wake_lock:  # one download at a time
            model, melspec, embedding = self._wake_files()
        from openwakeword.model import Model

        oww = Model(
            wakeword_models=[str(model)],
            inference_framework="onnx",
            melspec_model_path=str(melspec),
            embedding_model_path=str(embedding),
        )
        return WakeWordDetector(oww, self.config.wake_threshold)

    # ---------- text-to-speech ----------

    def _voice_files(self) -> tuple[Path, Path]:
        voice = self.config.tts_voice
        return self.voices_dir / f"{voice}.onnx", self.voices_dir / f"{voice}.onnx.json"

    def _download_voice(self) -> None:
        """Fetches the configured Piper voice (model + config) into voices_dir, once."""
        voice = self.config.tts_voice
        try:
            code, name, quality = voice.split("-")
        except ValueError:
            raise VoiceUnavailable(
                f"Piper voice {voice!r} should look like 'en_GB-alan-medium'."
            ) from None
        for ext in (".onnx.json", ".onnx"):
            target = self.voices_dir / f"{voice}{ext}"
            if target.exists() and target.stat().st_size > 0:
                continue
            url = PIPER_VOICE_URL.format(
                family=code.split("_")[0],
                code=code,
                name=name,
                quality=quality,
                voice=voice,
                ext=ext,
            )
            logger.info(f"Downloading Piper voice file {target.name}...")
            _download(url, target)

    def _load_tts(self) -> Any:
        with self._tts_lock:
            if self._tts is None:
                if not (_installed("piper_tts") or _installed("piper")):
                    raise VoiceUnavailable("Speech needs piper-tts: pip install -e .[voice]")
                model, model_config = self._voice_files()
                if not (model.exists() and model_config.exists()):
                    self._download_voice()
                logger.info(f"Loading Piper voice {self.config.tts_voice!r}...")
                self._tts = _piper_module().PiperVoice.load(model, config_path=model_config)
                if self.config.tts_threads > 0 and hasattr(self._tts, "session"):
                    # Piper doesn't take session options, so its session is rebuilt with them.
                    import onnxruntime

                    options = onnxruntime.SessionOptions()
                    options.intra_op_num_threads = self.config.tts_threads
                    self._tts.session = onnxruntime.InferenceSession(
                        str(model), sess_options=options, providers=["CPUExecutionProvider"]
                    )
                logger.info("Piper voice loaded.")
            return self._tts

    def speak(self, text: str) -> bytes:
        """A WAV file of the text spoken by the configured Piper voice."""
        text = text.strip()
        if not text:
            raise ValueError("Nothing to say.")
        if len(text) > MAX_SPEAK_CHARS:
            raise ValueError(f"Text is longer than {MAX_SPEAK_CHARS} characters.")
        voice = self._load_tts()
        buffer = io.BytesIO()
        with self._tts_lock, wave.open(buffer, "wb") as wav:
            voice.synthesize_wav(text, wav)
        return buffer.getvalue()
