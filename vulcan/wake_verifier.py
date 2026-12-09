"""Trains a wake word verifier on your own voice, for the openWakeWord engine.

    python -m vulcan.wake_verifier <folder>

<folder> holds two subfolders of WAV recordings of you:
    vulcan/   saying the wake word on its own, at least 3 clips (10 to 20 is better)
    other/    talking about anything else, at least 10 seconds in all

The verifier is a small classifier that checks each wake the model hears against your voice,
which cuts false wakes from the TV or other people (and means it answers others less often).
It's saved next to the voices as <model>_verifier.pkl; the command prints the setting to use.

Runs on this PC only, in a few seconds. Needs the voice extra: pip install -e .[voice]
"""

import argparse
import sys
import tempfile
import wave
from pathlib import Path

from vulcan.config import load_config
from vulcan.services.voice import SAMPLE_RATE, VoiceService, VoiceUnavailable, _installed

MIN_POSITIVE_CLIPS = 3
MIN_NEGATIVE_SECONDS = 10.0


def to_16k_mono(source: Path, target: Path) -> float:
    """Writes source (any 8/16/32-bit PCM WAV) as 16 kHz mono 16-bit, the format openWakeWord
    reads. Returns its length in seconds."""
    import numpy as np

    with wave.open(str(source), "rb") as wav:
        channels, width, rate = wav.getnchannels(), wav.getsampwidth(), wav.getframerate()
        raw = wav.readframes(wav.getnframes())
    if width == 1:
        audio = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128) / 128
    elif width == 2:
        audio = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
    elif width == 4:
        audio = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648
    else:
        raise ValueError(f"{source.name}: {width * 8}-bit audio isn't supported; export 16-bit.")
    audio = audio.reshape(-1, channels).mean(axis=1)
    if rate != SAMPLE_RATE:
        length = int(len(audio) * SAMPLE_RATE / rate)
        audio = np.interp(np.linspace(0, len(audio) - 1, length), np.arange(len(audio)), audio)
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(str(target), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(pcm.tobytes())
    return len(pcm) / SAMPLE_RATE


def convert_folder(source: Path, target: Path) -> tuple[list[str], float]:
    """Converts every WAV in source into target. Returns the new paths and their total seconds."""
    target.mkdir(parents=True, exist_ok=True)
    paths: list[str] = []
    seconds = 0.0
    for clip in sorted(source.glob("*.wav")):
        out = target / clip.name
        seconds += to_16k_mono(clip, out)
        paths.append(str(out))
    return paths, seconds


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("folder", type=Path, help="folder with vulcan/ and other/ WAV subfolders")
    args = parser.parse_args(argv)

    config = load_config()
    voice = config.voice
    if voice.wake_engine.strip().lower() != "openwakeword":
        print(
            "A verifier works with the openWakeWord engine only. Set "
            "VULCAN_VOICE_WAKE_ENGINE=openwakeword and VULCAN_VOICE_WAKE_MODEL first."
        )
        return 1
    if not _installed("openwakeword"):
        print("This needs openwakeword: pip install -e .[voice]")
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        try:
            positives, _ = convert_folder(args.folder / "vulcan", Path(tmp) / "vulcan")
            negatives, negative_seconds = convert_folder(args.folder / "other", Path(tmp) / "other")
        except (OSError, ValueError, wave.Error) as e:
            print(f"Couldn't read the recordings: {e}")
            return 1
        if len(positives) < MIN_POSITIVE_CLIPS:
            print(f"Put at least {MIN_POSITIVE_CLIPS} WAV clips of the wake word in vulcan/.")
            return 1
        if negative_seconds < MIN_NEGATIVE_SECONDS:
            print(f"Put at least {MIN_NEGATIVE_SECONDS:.0f} seconds of other speech in other/.")
            return 1

        service = VoiceService(voice, config.app.workspace_dir)
        try:
            model, melspec, embedding = service._wake_files()
        except VoiceUnavailable as e:
            print(e)
            return 1
        output = model.with_name(f"{model.stem}_verifier.pkl")
        from openwakeword import train_custom_verifier

        train_custom_verifier(
            positive_reference_clips=positives,
            negative_reference_clips=negatives,
            output_path=str(output),
            model_name=str(model),
            inference_framework="onnx",
            melspec_model_path=str(melspec),
            embedding_model_path=str(embedding),
        )
    print(f"Saved {output}. Set VULCAN_VOICE_WAKE_VERIFIER={output} and restart Vulcan.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
