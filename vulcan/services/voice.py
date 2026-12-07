"""Local speech: faster-whisper for speech-to-text and Piper for text-to-speech.

Both run on the CPU, on this machine. Audio and text never leave it; the only network use is a
one-time download of the models the first time they're needed (faster-whisper fetches its model
from Hugging Face, and Piper voices are fetched from the rhasspy/piper-voices repo there).

Both packages are optional (`pip install -e .[voice]`). Without them, `available()` says so and
the HUD hides its voice buttons; nothing else changes.
"""

import importlib.util
import io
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


def pcm16_to_float(audio: bytes) -> Any:
    """16-bit little-endian PCM to the float32 array in [-1, 1] faster-whisper takes."""
    import numpy as np

    if len(audio) % 2:
        audio = audio[:-1]
    return np.frombuffer(audio, dtype="<i2").astype(np.float32) / 32768.0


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
        self._stt: Any = None
        self._tts: Any = None
        self._stt_lock = threading.Lock()
        self._tts_lock = threading.Lock()
        self._warming = False

    # ---------- status ----------

    def available(self) -> dict[str, Any]:
        return {
            "stt": _installed("faster_whisper"),
            "tts": _installed("piper_tts") or _installed("piper"),
            "stt_model": self.config.stt_model,
            "tts_voice": self.config.tts_voice,
        }

    def warm_up(self) -> None:
        """Loads both models on a background thread, so the first sentence isn't slow."""
        if self._warming:
            return
        self._warming = True

        def load() -> None:
            status = self.available()
            for wanted, loader in (
                (status["stt"], self._load_stt),
                (status["tts"], self._load_tts),
            ):
                if not wanted:
                    continue
                try:
                    loader()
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
            segments, _info = model.transcribe(
                audio,
                language=language,
                beam_size=1,  # greedy: much faster on CPU, barely less accurate for commands
                vad_filter=True,  # drops leading/trailing silence and pure-noise clips
                condition_on_previous_text=False,
            )
            text = " ".join(s.text.strip() for s in segments)
        return text.strip()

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
        self.voices_dir.mkdir(parents=True, exist_ok=True)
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
            tmp = target.with_suffix(target.suffix + ".part")
            with httpx.stream("GET", url, follow_redirects=True, timeout=60.0) as response:
                if response.status_code != 200:
                    raise VoiceUnavailable(
                        f"Couldn't download Piper voice {voice!r} (HTTP {response.status_code})."
                    )
                with open(tmp, "wb") as f:
                    for chunk in response.iter_bytes():
                        f.write(chunk)
            tmp.replace(target)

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
