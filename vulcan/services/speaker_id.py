"""Voice ID: tells your voice from other people's, and from Vulcan's own voice coming back
through the speakers.

A small speaker-embedding model (3D-Speaker's CAM++, trained on VoxCeleb, run by sherpa-onnx on
the CPU, about 30-60 ms a clip) turns a clip of speech into a "voiceprint": 512 numbers that are
close together for the same voice and far apart for different ones. Nothing is turned into text
and no audio is kept. What is kept:

- your voiceprint, from the clips you record in the HUD (Voice Studio > Voice ID), saved in
  <workspace>/voiceprint.json. It's a list of numbers, not a recording, and never leaves this
  computer.
- Vulcan's own voiceprint, learnt from the first few sentences Piper speaks, in memory only.

The model is downloaded once from the sherpa-onnx releases on GitHub. sherpa-onnx is optional
(`pip install -e .[voice]`); without it, the voice check is skipped and everything else works.

Measured on sherpa-onnx's own test recordings (fangjun/leijun/liudehua) and Piper's Alan voice:
the same voice scores 0.56-0.9 on 2 s or longer, other people 0.35 or less; under 2 s the two
start to overlap (1.5 s: 0.32 vs 0.33 at worst), so short clips get a lower bar. Piper played
through a simulated room scores 0.33-0.62 against Vulcan's voiceprint, people 0.11 or less.
"""

import importlib.util
import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vulcan.utils.logging import get_logger

logger = get_logger("speaker_id")

SAMPLE_RATE = 16000
SPEAKER_MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/{name}"
)
VOICEPRINT_FILE = "voiceprint.json"
# A clip recorded to enroll must hold at least this much audio.
ENROLL_MIN_SECONDS = 2.0
ENROLL_MAX_CLIPS = 20
# "Only answer my voice" can be switched on once this many clips are enrolled.
ENROLL_READY_CLIPS = 3
# Clips shorter than this are scored against a lower bar (threshold - SHORT_CLIP_ALLOWANCE):
# a second of speech says less about a voice than three.
SHORT_CLIP_SECONDS = 2.0
SHORT_CLIP_ALLOWANCE = 0.1
# Clips too short to say anything about a voice are never refused on it.
MIN_CHECK_SECONDS = 0.5
# Vulcan's own voice: learnt from this many of its sentences, and a clip counts as Vulcan
# when it scores at least this against that voiceprint (and clearly more than against yours).
OWN_VOICE_CLIPS = 5
OWN_VOICE_THRESHOLD = 0.3
OWN_VOICE_MARGIN = 0.1


def installed() -> bool:
    return importlib.util.find_spec("sherpa_onnx") is not None


def _unit(vector: Any) -> Any:
    import numpy as np

    v = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(v))
    return v / norm if norm > 0 else v


def resample(audio: Any, rate: int) -> Any:
    """float32 audio at rate to 16 kHz (linear interpolation: plenty for a voiceprint)."""
    import numpy as np

    if rate == SAMPLE_RATE or not len(audio):
        return audio.astype(np.float32)
    out_len = int(len(audio) * SAMPLE_RATE / rate)
    positions = np.arange(out_len) * (rate / SAMPLE_RATE)
    return np.interp(positions, np.arange(len(audio)), audio).astype(np.float32)


@dataclass(frozen=True)
class SpeakerVerdict:
    """accepted: whether the clip may go on. reason: "" or "vulcan" (Vulcan's own voice) or
    "not_you" (someone else, with "Only answer my voice" on). user / vulcan: the scores, None
    when that voiceprint wasn't checked."""

    accepted: bool
    reason: str = ""
    user: float | None = None
    vulcan: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "reason": self.reason,
            "user": None if self.user is None else round(self.user, 3),
            "vulcan": None if self.vulcan is None else round(self.vulcan, 3),
        }


class SpeakerId:
    """Loads the embedding model on first use and keeps it. Thread-safe."""

    def __init__(self, model_name: str, models_dir: Path, workspace_dir: Path) -> None:
        self.model_name = model_name
        # A full path is your own model file; a bare name is one of the sherpa-onnx releases.
        self.custom = Path(model_name).expanduser().is_absolute()
        self.model_path = (
            Path(model_name).expanduser() if self.custom else models_dir / "speaker" / model_name
        )
        self.voiceprint_path = workspace_dir / VOICEPRINT_FILE
        self._extractor: Any = None
        self._lock = threading.Lock()
        self._own: list[Any] = []  # Vulcan's voice, one embedding per sentence

    # ---------- the model ----------

    def _load(self) -> Any:
        """Caller holds _lock."""
        if self._extractor is None:
            if not installed():
                raise RuntimeError("Voice ID needs sherpa-onnx: pip install -e .[voice]")
            if not (self.model_path.exists() and self.model_path.stat().st_size > 0):
                if self.custom:
                    raise RuntimeError(f"Voice ID model {self.model_name!r} doesn't exist.")
                from vulcan.services.voice import _download

                logger.info(f"Downloading voice ID model {self.model_path.name}...")
                _download(SPEAKER_MODEL_URL.format(name=self.model_path.name), self.model_path)
            import sherpa_onnx

            config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(self.model_path), num_threads=1
            )
            if not config.validate():
                raise RuntimeError(f"Voice ID model {self.model_path.name!r} can't be loaded.")
            self._extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
            logger.info("Voice ID model loaded.")
        return self._extractor

    def embed(self, audio: Any) -> Any:
        """The voiceprint of float32 16 kHz audio, scaled to length 1."""
        with self._lock:
            extractor = self._load()
            stream = extractor.create_stream()
            stream.accept_waveform(SAMPLE_RATE, audio)
            stream.input_finished()
            return _unit(extractor.compute(stream))

    def loaded(self) -> bool:
        return self._extractor is not None

    def warm_up(self) -> None:
        with self._lock:
            self._load()

    # ---------- your voice ----------

    def _saved(self) -> list[Any]:
        try:
            data = json.loads(self.voiceprint_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, dict) or data.get("model") != self.model_path.name:
            return []  # made with another model: its numbers mean nothing to this one
        clips = data.get("embeddings")
        if not isinstance(clips, list):
            return []
        return [_unit(c) for c in clips if isinstance(c, list) and c]

    def enrolled(self) -> int:
        """How many clips of your voice are saved."""
        return len(self._saved())

    def enroll(self, audio: Any) -> int:
        """Adds a clip of your voice (at least ENROLL_MIN_SECONDS) and returns the clip count.
        The oldest clips are dropped past ENROLL_MAX_CLIPS."""
        if len(audio) < SAMPLE_RATE * ENROLL_MIN_SECONDS:
            raise ValueError(f"Record at least {ENROLL_MIN_SECONDS:.0f} seconds of speech.")
        clips = [*self._saved(), self.embed(audio)][-ENROLL_MAX_CLIPS:]
        self.voiceprint_path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "model": self.model_path.name,
            "embeddings": [[round(float(x), 6) for x in c] for c in clips],
        }
        tmp = self.voiceprint_path.with_suffix(".json.part")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(self.voiceprint_path)
        return len(clips)

    def forget(self) -> None:
        """Deletes your saved voiceprint."""
        self.voiceprint_path.unlink(missing_ok=True)

    # ---------- Vulcan's voice ----------

    def wants_own_voice(self) -> bool:
        return len(self._own) < OWN_VOICE_CLIPS

    def learn_own_voice(self, audio: Any) -> None:
        """Adds one of Vulcan's spoken sentences (16 kHz float32) to its voiceprint."""
        if self.wants_own_voice() and len(audio) >= SAMPLE_RATE:
            self._own.append(self.embed(audio))

    # ---------- the check ----------

    def check(
        self, audio: Any, only_user: bool, threshold: float, own_voice: bool = True
    ) -> SpeakerVerdict:
        """Whether a clip of 16 kHz float32 audio may go on.

        Refused as "vulcan" when own_voice is on (Vulcan is speaking or just was) and it sounds
        like Vulcan's own voice, and more like it than like yours; refused as "not_you" when only_user is on, your voice is enrolled, and the clip
        scores under threshold against it (a lower bar for clips under SHORT_CLIP_SECONDS)."""
        import numpy as np

        if len(audio) < SAMPLE_RATE * MIN_CHECK_SECONDS:
            return SpeakerVerdict(True)
        saved = self._saved() if only_user else []
        own = self._own if own_voice else []
        if not saved and not own:
            return SpeakerVerdict(True)
        clip = self.embed(audio)
        user = None
        if saved:
            user = float(_unit(np.mean(saved, axis=0)) @ clip)
        vulcan = None
        if own:
            vulcan = float(_unit(np.mean(own, axis=0)) @ clip)
            if vulcan >= OWN_VOICE_THRESHOLD and (
                user is None or vulcan >= user + OWN_VOICE_MARGIN
            ):
                return SpeakerVerdict(False, "vulcan", user, vulcan)
        if user is not None:
            bar = threshold
            if len(audio) < SAMPLE_RATE * SHORT_CLIP_SECONDS:
                bar -= SHORT_CLIP_ALLOWANCE
            if user < bar:
                return SpeakerVerdict(False, "not_you", user, vulcan)
        return SpeakerVerdict(True, "", user, vulcan)
