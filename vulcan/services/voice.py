"""Local speech: faster-whisper for speech-to-text and Piper for text-to-speech.

Both run on the CPU, on this machine. Audio and text never leave it; the only network use is a
one-time download of the models the first time they're needed (faster-whisper fetches its model
from Hugging Face, and Piper voices are fetched from the rhasspy/piper-voices repo there).

The wake word is off until switched on in the HUD; while it is on, the HUD streams mic audio to
this server over the loopback, where it is checked 80 ms at a time and thrown away. Two engines:

- "whisper" (the default, for "Vulcan"): a cheap loudness check finds each burst of speech, and
  only then is its first two seconds turned into text by a tiny Whisper model, in memory, to look
  for the wake word. Silence costs next to nothing; each burst costs one small transcription.
- "openwakeword": an openWakeWord model scores the audio itself, with a pretrained model fetched
  from the openWakeWord releases on GitHub on first use (or your own .onnx file).

Voice ID (services/speaker_id.py, sherpa-onnx) keeps Vulcan from answering its own voice
coming back through the speakers, and, with "Only answer my voice" on, from anyone but the
enrolled user. Speech is checked before it is turned into text.

All of these packages are optional (`pip install -e .[voice]`). Without them, `available()` says
so and the HUD hides its voice controls; nothing else changes.
"""

import difflib
import importlib.util
import io
import json
import re
import threading
import time
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

import httpx

from vulcan.config import VoiceConfig
from vulcan.services import speaker_id
from vulcan.services.speaker_id import SpeakerId, SpeakerVerdict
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
# With a verifier trained on your voice, a model score above this is passed to the verifier,
# whose answer (0-1) becomes the score (openWakeWord's own example uses 0.3).
WAKE_VERIFIER_THRESHOLD = 0.3

# The "whisper" wake engine. Loudness is RMS of 16-bit audio scaled to 0..1, as in the HUD.
KEYWORD_CHUNK_SAMPLES = 1280  # 80 ms, what the HUD sends
KEYWORD_MIN_RMS = 0.012  # never call anything quieter than this speech
KEYWORD_RATIO = 3.0  # speech is this many times louder than the room's noise floor
KEYWORD_ONSET_CHUNKS = 2  # 160 ms of loud audio starts a burst
KEYWORD_END_CHUNKS = 4  # 320 ms of quiet ends one
KEYWORD_PREROLL_CHUNKS = 3  # audio kept from before the onset, so "Vul-" isn't cut
KEYWORD_MIN_VOICED_CHUNKS = 3  # shorter bursts (a click, a cough) aren't transcribed
KEYWORD_CHECK_SECONDS = 2.0  # only a burst's start is transcribed: the wake word comes first
KEYWORD_SEARCH_WORDS = 4  # the wake word must be among the first few words heard
# How close a heard word must be to the wake word (difflib ratio): "Vulkan", "Volcan" and
# "volcano" pass for "vulcan"; "falcon" and "Balkan" don't.
KEYWORD_SIMILARITY = 0.75

# Vulcan hearing itself. Each sentence it speaks is expected to finish playing this long after
# the one before it (its own length); until ECHO_TAIL_SECONDS after the last one, speech that
# sounds like Vulcan's voice, or a wake word transcript made mostly of words it just said, is
# taken for its own voice coming back through the speakers.
ECHO_TAIL_SECONDS = 3.0
ECHO_WORD_SHARE = 0.7
# The openWakeWord engine keeps this much audio, to check whose voice said the phrase.
WAKE_CHECK_SECONDS = 2.0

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


def _run_whisper(model: Any, audio: Any, language: str | None, vad: bool, hint: str = "") -> str:
    segments, _info = model.transcribe(
        audio,
        language=language,
        beam_size=1,  # greedy: much faster on CPU, barely less accurate for commands
        vad_filter=vad,
        condition_on_previous_text=False,
        without_timestamps=True,
        # Text the model takes as coming just before the audio, which steers how it spells
        # names it heard ("Vulcan", not "vulture").
        initial_prompt=hint or None,
    )
    return " ".join(s.text.strip() for s in segments).strip()


# The metallic voice filter: (comb delay s, comb gain, doubling delay s, doubling gain,
# ring modulation Hz, ring mix). A short comb gives the hollow "inside a helmet" ring, the
# doubling thickens it, and a little ring modulation adds the robotic edge.
METALLIC = {
    "light": (0.0035, 0.45, 0.011, 0.25, 55.0, 0.18),
    "strong": (0.0045, 0.65, 0.013, 0.4, 70.0, 0.38),
}


def metallic_wav(wav_bytes: bytes, strength: str) -> bytes:
    """wav_bytes (16-bit mono, as Piper writes it) through the metallic filter; unchanged for
    "off" or an unknown strength. Keeps the loudest peak where it was, so it never clips."""
    params = METALLIC.get(strength)
    if params is None:
        return wav_bytes
    import numpy as np

    with wave.open(io.BytesIO(wav_bytes), "rb") as src:
        wav_params = src.getparams()
        frames = src.readframes(src.getnframes())
    if wav_params.sampwidth != 2 or wav_params.nchannels != 1 or not frames:
        return wav_bytes
    rate = wav_params.framerate
    x = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    comb_s, comb_gain, double_s, double_gain, ring_hz, ring_mix = params
    y = x.copy()
    for taps, delay_s, gain in ((2, comb_s, comb_gain), (1, double_s, double_gain)):
        for k in range(1, taps + 1):
            d = int(rate * delay_s * k)
            if 0 < d < len(x):
                y[d:] += (gain**k) * x[:-d]
    t = np.arange(len(y), dtype=np.float32) / rate
    y = (1.0 - ring_mix) * y + ring_mix * y * np.sin(2.0 * np.pi * ring_hz * t)
    peak_in, peak_out = float(np.max(np.abs(x))), float(np.max(np.abs(y)))
    if peak_out > 0:
        y *= min(peak_in, 0.98) / peak_out
    out = io.BytesIO()
    with wave.open(out, "wb") as dst:
        dst.setparams(wav_params)
        dst.writeframes((np.clip(y, -1.0, 1.0) * 32767.0).astype("<i2").tobytes())
    return out.getvalue()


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


def _words(text: str) -> list[str]:
    return [w.replace("'", "") for w in re.findall(r"[a-z0-9']+", text.lower())]


def is_echo(heard: str, said: list[str]) -> bool:
    """True when heard is mostly words from said: Vulcan's own speech, heard back."""
    words = _words(heard)
    spoken = {w for text in said for w in _words(text)}
    if not words or not spoken:
        return False
    return sum(w in spoken for w in words) / len(words) >= ECHO_WORD_SHARE


class WakeDetector(Protocol):
    def feed(self, pcm16: bytes) -> float: ...


def wake_word_score(text: str, word: str) -> float:
    """How closely the start of a transcript holds the wake word (0-1, best match).

    Single words and pairs of neighbours are both tried, since Whisper may split a name it
    doesn't know ("Vulcan" -> "Vul can")."""
    target = re.sub(r"[^a-z0-9]", "", word.lower())
    heard = re.findall(r"[a-z0-9']+", text.lower())[:KEYWORD_SEARCH_WORDS]
    heard = [w.replace("'", "") for w in heard]
    candidates = heard + [a + b for a, b in zip(heard, heard[1:], strict=False)]
    if not target or not candidates:
        return 0.0
    return max(difflib.SequenceMatcher(None, target, c).ratio() for c in candidates)


class KeywordWakeDetector:
    """The "whisper" engine for one mic stream: transcribes the start of each burst of speech
    with a tiny model and answers when it begins with the wake word.

    transcribe takes float32 audio in [-1, 1] and returns its text. Feed 16 kHz mono 16-bit PCM
    as it arrives; feed returns the match (0-1) when the word is heard, else 0.0."""

    def __init__(
        self,
        transcribe: Callable[[Any], str],
        word: str,
        accept: Callable[[Any], bool] | None = None,
        echo: Callable[[str], bool] | None = None,
    ) -> None:
        self.transcribe = transcribe
        self.word = word
        # accept(audio): whose voice it is (voice ID), checked before the clip is transcribed.
        # echo(text): whether the text is Vulcan's own speech heard back.
        self.accept = accept
        self.echo = echo
        self.floor = KEYWORD_MIN_RMS / KEYWORD_RATIO
        self.loud = 0
        self.preroll: list[Any] = []
        self.burst: list[Any] | None = None  # chunks of the burst going on, None between bursts
        self.voiced = 0
        self.quiet = 0
        self.checked = False  # the current burst was already transcribed

    def feed(self, pcm16: bytes) -> float:
        import numpy as np

        if len(pcm16) % 2:
            pcm16 = pcm16[:-1]
        audio = np.frombuffer(pcm16, dtype="<i2").astype(np.float32) / 32768.0
        if not len(audio):
            return 0.0
        rms = float(np.sqrt(np.mean(audio * audio)))
        threshold = max(KEYWORD_MIN_RMS, self.floor * KEYWORD_RATIO)

        if self.burst is None:
            # Follow the noise floor between bursts: fall fast, rise slowly.
            weight = 0.1 if rms < self.floor else 0.005
            self.floor = self.floor * (1 - weight) + rms * weight
            self.preroll = [*self.preroll, audio][-KEYWORD_PREROLL_CHUNKS:]
            self.loud = self.loud + 1 if rms > threshold else max(0, self.loud - 1)
            if self.loud >= KEYWORD_ONSET_CHUNKS:
                self.burst, self.preroll = self.preroll, []
                self.voiced, self.quiet, self.checked = self.loud, 0, False
            return 0.0

        self.burst.append(audio)
        if rms > threshold * 0.7:
            self.voiced += 1
            self.quiet = 0
        else:
            self.quiet += 1
        ended = self.quiet >= KEYWORD_END_CHUNKS
        long_enough = sum(len(c) for c in self.burst) >= SAMPLE_RATE * KEYWORD_CHECK_SECONDS
        score = 0.0
        if (ended or long_enough) and not self.checked:
            self.checked = True
            if self.voiced >= KEYWORD_MIN_VOICED_CHUNKS:
                clip = np.concatenate(self.burst)[: int(SAMPLE_RATE * KEYWORD_CHECK_SECONDS)]
                if self.accept is None or self.accept(clip):
                    text = self.transcribe(clip)
                    match = wake_word_score(text, self.word)
                    if match >= KEYWORD_SIMILARITY and not (self.echo and self.echo(text)):
                        score = match
        if ended:
            self.burst = None
            self.loud = 0
        elif self.checked:
            self.burst = self.burst[-1:]  # only the end is needed now, to tell when it stops
        return score


class WakeWordDetector:
    """One mic stream's openWakeWord state. Feed it 16 kHz mono 16-bit PCM as it arrives."""

    def __init__(
        self, model: Any, threshold: float, accept: Callable[[Any], bool] | None = None
    ) -> None:
        self.model = model
        self.threshold = threshold
        self.accept = accept  # accept(audio): voice ID on the last WAKE_CHECK_SECONDS
        self._recent: list[Any] = []
        self._quiet_samples = 0  # samples left in the refractory period after a detection

    def feed(self, pcm16: bytes) -> float:
        """The highest wake word score in this chunk if it counts as heard, else 0.0."""
        import numpy as np

        if len(pcm16) % 2:
            pcm16 = pcm16[:-1]
        audio = np.frombuffer(pcm16, dtype="<i2")
        if not len(audio):
            return 0.0
        if self.accept is not None:
            self._recent.append(audio)
            while sum(len(c) for c in self._recent[1:]) >= SAMPLE_RATE * WAKE_CHECK_SECONDS:
                self._recent.pop(0)
        scores = self.model.predict(audio)
        score = float(max(scores.values(), default=0.0))
        if self._quiet_samples > 0:
            self._quiet_samples -= len(audio)
            return 0.0
        if score < self.threshold:
            return 0.0
        self.model.reset()
        self._quiet_samples = int(SAMPLE_RATE * WAKE_REFRACTORY_SECONDS)
        if self.accept is not None:
            clip = np.concatenate(self._recent).astype(np.float32) / 32768.0
            self._recent = []
            if not self.accept(clip):
                return 0.0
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
        self._wake_stt: Any = None
        self._stt_lock = threading.Lock()
        self._partial_lock = threading.Lock()
        self._tts_lock = threading.Lock()
        self._wake_lock = threading.Lock()
        self._warming = False
        self.speaker = SpeakerId(config.speaker_model, self.voices_dir, Path(workspace_dir))
        self._spoken: list[str] = []  # what Vulcan said lately, for spotting its echo
        self._speaking_until = 0.0  # time.monotonic() when that is expected to end playing
        self._spoken_lock = threading.Lock()

    # ---------- status ----------

    def available(self) -> dict[str, Any]:
        stt = _installed("faster_whisper")
        return {
            "stt": stt,
            "tts": _installed("piper_tts") or _installed("piper"),
            "stt_model": self.config.stt_model,
            "tts_voice": self.config.tts_voice,
            "partials": stt and bool(self.config.stt_partial_model),
            "wake": self._wake_installed(),
            "wake_enabled": self.wake_enabled(),
            "wake_phrase": self.current_wake_phrase(),
            "speaker": speaker_id.installed(),
            "speaker_lock": self.speaker_lock(),
            "enrolled": self.speaker.enrolled(),
            "enroll_ready": speaker_id.ENROLL_READY_CLIPS,
        }

    def _keyword_engine(self) -> bool:
        return self.config.wake_engine.strip().lower() != "openwakeword"

    def _wake_installed(self) -> bool:
        return _installed("faster_whisper" if self._keyword_engine() else "openwakeword")

    def current_wake_phrase(self) -> str:
        if self._keyword_engine():
            return self.config.wake_word.strip().lower()
        return wake_phrase(self.config.wake_model)

    def wake_missing(self) -> str:
        """What to install for the wake word."""
        package = "faster-whisper" if self._keyword_engine() else "openwakeword"
        return f"The wake word needs {package}: pip install -e .[voice]"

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
        self._save_setting("wake_enabled", enabled)

    def _save_setting(self, key: str, value: Any) -> None:
        settings = self._settings()
        settings[key] = value
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    def speaker_lock(self) -> bool:
        """Whether "Only answer my voice" is on (off unless the user turned it on)."""
        return self._settings().get("speaker_lock") is True

    def set_speaker_lock(self, enabled: bool) -> None:
        if enabled:
            if not speaker_id.installed():
                raise VoiceUnavailable("Voice ID needs sherpa-onnx: pip install -e .[voice]")
            if self.speaker.enrolled() < speaker_id.ENROLL_READY_CLIPS:
                raise ValueError(
                    f"Record at least {speaker_id.ENROLL_READY_CLIPS} clips of your voice first."
                )
        self._save_setting("speaker_lock", enabled)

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
                (status["speaker"] and status["stt"], self.speaker.warm_up),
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
                model,
                pcm16_to_float(pcm16),
                self.config.stt_language or None,
                vad=False,
                hint=self.config.stt_hint,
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
            return _run_whisper(model, audio, language, vad=True, hint=self.config.stt_hint)

    def transcribe_checked(self, pcm16: bytes) -> dict[str, Any]:
        """transcribe(), after voice ID: {"text": str}, or {"text": "", "ignored": reason,
        "speaker": scores} when the clip is Vulcan's own voice or (with "Only answer my voice"
        on) not the user's. A refused clip is never turned into text."""
        if len(pcm16) > MAX_AUDIO_BYTES:
            raise ValueError(f"Audio is longer than {MAX_SECONDS} seconds.")
        if len(pcm16) >= SAMPLE_RATE // 10 * 2:
            verdict = self.check_speaker(pcm16_to_float(pcm16))
            if not verdict.accepted:
                return {"text": "", "ignored": verdict.reason, "speaker": verdict.as_dict()}
        return {"text": self.transcribe(pcm16)}

    # ---------- voice ID ----------

    def just_spoke(self) -> bool:
        """Whether Vulcan's voice may still be playing (or echoing) right now."""
        return time.monotonic() < self._speaking_until + ECHO_TAIL_SECONDS

    def heard_own_words(self, text: str) -> bool:
        """Whether text is mostly what Vulcan said while it may still have been playing."""
        if not self.just_spoke():
            return False
        with self._spoken_lock:
            said = list(self._spoken)
        return is_echo(text, said)

    def check_speaker(self, audio: Any) -> SpeakerVerdict:
        """Voice ID on float32 16 kHz audio (see SpeakerId.check). Skipped when sherpa-onnx
        isn't installed. If the model fails, the clip is let through, unless "Only answer my
        voice" is on: then the failure is raised rather than answering anyone."""
        if not speaker_id.installed():
            return SpeakerVerdict(True)
        only_user = self.speaker_lock()
        try:
            return self.speaker.check(
                audio, only_user, self.config.speaker_threshold, own_voice=self.just_spoke()
            )
        except Exception as e:
            if only_user:
                raise VoiceUnavailable(f"Voice ID failed: {e}") from e
            logger.warning(f"Voice ID failed, letting the clip through: {e}")
            return SpeakerVerdict(True)

    def verify(self, pcm16: bytes) -> dict[str, Any]:
        """Voice ID alone, for the HUD to decide whether speech over Vulcan is a barge-in."""
        if len(pcm16) > MAX_AUDIO_BYTES:
            raise ValueError(f"Audio is longer than {MAX_SECONDS} seconds.")
        return self.check_speaker(pcm16_to_float(pcm16)).as_dict()

    def enroll(self, pcm16: bytes) -> int:
        """Adds a clip of the user's voice to their voiceprint; returns how many are saved."""
        if not speaker_id.installed():
            raise VoiceUnavailable("Voice ID needs sherpa-onnx: pip install -e .[voice]")
        if len(pcm16) > MAX_AUDIO_BYTES:
            raise ValueError(f"Audio is longer than {MAX_SECONDS} seconds.")
        return self.speaker.enroll(pcm16_to_float(pcm16))

    def forget_voice(self) -> None:
        """Deletes the user's voiceprint and switches "Only answer my voice" off."""
        self.speaker.forget()
        self._save_setting("speaker_lock", False)

    def _learn_own_voice(self, wav_bytes: bytes) -> None:
        """Adds a sentence Vulcan just spoke to its own voiceprint (on a background thread)."""
        import numpy as np

        try:
            with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
                rate = wav.getframerate()
                pcm = wav.readframes(wav.getnframes())
            audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
            self.speaker.learn_own_voice(speaker_id.resample(audio, rate))
        except Exception as e:
            logger.warning(f"Couldn't learn Vulcan's own voice: {e}")

    def _note_spoken(self, text: str, wav_bytes: bytes) -> None:
        try:
            with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
                seconds = wav.getnframes() / max(1, wav.getframerate())
        except (wave.Error, EOFError):
            seconds = 0.0
        now = time.monotonic()
        with self._spoken_lock:
            if now > self._speaking_until + ECHO_TAIL_SECONDS:
                self._spoken = []  # a new stretch of speech
            self._spoken = [*self._spoken, text][-20:]
            self._speaking_until = max(now, self._speaking_until) + seconds
        # Only once the model is loaded (warm_up does that): never a download mid-sentence.
        if self.speaker.loaded() and self.speaker.wants_own_voice():
            threading.Thread(
                target=self._learn_own_voice, args=(wav_bytes,), name="own-voice", daemon=True
            ).start()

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

    def _load_wake_stt(self) -> Any:
        """The tiny model the "whisper" engine listens with. Caller holds _wake_lock."""
        if self._wake_stt is None:
            from faster_whisper import WhisperModel

            name = self.config.wake_stt_model
            logger.info(f"Loading Whisper model {name!r} for the wake word...")
            # Two threads: a wake check is a second or two of audio, and it shouldn't take
            # many cores from a reply being written or read aloud.
            self._wake_stt = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=2)
        return self._wake_stt

    def _listen_for_wake_word(self, audio: Any) -> str:
        with self._wake_lock:
            model = self._load_wake_stt()
            return _run_whisper(
                model,
                audio,
                self.config.stt_language or None,
                vad=False,
                hint=self.config.stt_hint,
            )

    def wake_detector(self) -> WakeDetector:
        """A detector for one mic stream (each keeps its own audio history)."""
        if not self._wake_installed():
            raise VoiceUnavailable(self.wake_missing())
        if self._keyword_engine():
            word = self.current_wake_phrase()
            if not word:
                raise VoiceUnavailable("The wake word is empty (VULCAN_VOICE_WAKE_WORD).")
            with self._wake_lock:  # loaded (downloaded on first use) before "ready" is sent
                self._load_wake_stt()
            return KeywordWakeDetector(
                self._listen_for_wake_word,
                word,
                accept=self._wake_accept,
                echo=self.heard_own_words,
            )
        with self._wake_lock:  # one download at a time
            model, melspec, embedding = self._wake_files()
        from openwakeword.model import Model

        verifier: dict[str, Any] = {}
        if self.config.wake_verifier:
            path = Path(self.config.wake_verifier).expanduser()
            if not path.exists():
                raise VoiceUnavailable(f"Wake word verifier {str(path)!r} doesn't exist.")
            # openWakeWord names a model after its file name without the extension.
            verifier = {
                "custom_verifier_models": {model.stem: str(path)},
                "custom_verifier_threshold": WAKE_VERIFIER_THRESHOLD,
            }
        oww = Model(
            wakeword_models=[str(model)],
            inference_framework="onnx",
            melspec_model_path=str(melspec),
            embedding_model_path=str(embedding),
            **verifier,
        )
        return WakeWordDetector(oww, self.config.wake_threshold, accept=self._wake_accept)

    def _wake_accept(self, audio: Any) -> bool:
        """Voice ID on the audio a wake word was heard in."""
        try:
            return self.check_speaker(audio).accepted
        except VoiceUnavailable as e:
            logger.warning(str(e))
            return False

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
        # The filtered audio is what plays, so it's also what the own-voice check learns.
        audio = metallic_wav(buffer.getvalue(), self.config.tts_metallic)
        self._note_spoken(text, audio)
        return audio
