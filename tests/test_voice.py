"""Tests for local voice: VoiceService (vulcan/services/voice.py) and the bridge's /voice routes.

The real models are never loaded here: fake engines stand in for faster-whisper and Piper.
"""

import io
import json
import shutil
import struct
import subprocess
import threading
import wave
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.fakes import TEST_TOKEN, EmptyChroma, FakeInference, signed_in_client
from vulcan.app import Core, build_core
from vulcan.bridge import create_app
from vulcan.config import VoiceConfig, load_config
from vulcan.services import speaker_id
from vulcan.services import voice as voice_mod
from vulcan.services.voice import (
    MAX_AUDIO_BYTES,
    MAX_SPEAK_CHARS,
    KeywordWakeDetector,
    VoiceService,
    VoiceUnavailable,
    WakeWordDetector,
    pcm16_to_float,
    wake_phrase,
    wake_word_score,
)


class _Segment:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeWhisper:
    def __init__(self, texts: list[str]) -> None:
        self.texts = texts
        self.calls: list[dict[str, Any]] = []

    def transcribe(self, audio: Any, **kwargs: Any) -> tuple[Iterator[_Segment], None]:
        self.calls.append({"samples": len(audio), **kwargs})
        return iter(_Segment(t) for t in self.texts), None


class FakePiper:
    def __init__(self) -> None:
        self.spoken: list[str] = []

    def synthesize_wav(self, text: str, wav: wave.Wave_write) -> None:
        self.spoken.append(text)
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(22050)
        wav.writeframes(b"\x00\x00" * 100)


def _service(tmp_path: Path) -> VoiceService:
    service = VoiceService(VoiceConfig(), str(tmp_path))
    service._stt = FakeWhisper([" Hello", " Vulcan. "])
    service._tts = FakePiper()
    return service


def _pcm(seconds: float) -> bytes:
    return b"\x10\x00" * int(16000 * seconds)


# ---------- VoiceService ----------


def test_pcm16_to_float_scales_to_unit_range() -> None:
    audio = pcm16_to_float(struct.pack("<3h", 0, 16384, -32768))
    assert audio.tolist() == [0.0, 0.5, -1.0]


def test_pcm16_to_float_drops_a_trailing_odd_byte() -> None:
    assert len(pcm16_to_float(b"\x00\x00\x01")) == 1


def test_transcribe_joins_segments_and_uses_fast_cpu_settings(tmp_path: Path) -> None:
    service = _service(tmp_path)
    assert service.transcribe(_pcm(1.0)) == "Hello Vulcan."
    call = service._stt.calls[0]
    assert call["samples"] == 16000
    assert call["beam_size"] == 1
    assert call["vad_filter"] is True
    assert call["language"] == "en"


def test_transcribe_detects_language_when_none_is_set(tmp_path: Path) -> None:
    service = _service(tmp_path)
    service.config.stt_language = ""
    service.transcribe(_pcm(1.0))
    assert service._stt.calls[0]["language"] is None


def test_transcribe_ignores_a_tiny_clip_without_loading_a_model(tmp_path: Path) -> None:
    service = VoiceService(VoiceConfig(), str(tmp_path))  # no model loaded or loadable
    assert service.transcribe(_pcm(0.05)) == ""
    assert service._stt is None


def test_transcribe_refuses_audio_over_the_limit(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        _service(tmp_path).transcribe(b"\x00" * (MAX_AUDIO_BYTES + 2))


def test_speak_returns_a_wav_file(tmp_path: Path) -> None:
    service = _service(tmp_path)
    data = service.speak("  The forge is ready.  ")
    assert service._tts.spoken == ["The forge is ready."]
    with wave.open(io.BytesIO(data)) as wav:
        assert wav.getframerate() == 22050
        assert wav.getnframes() == 100


@pytest.mark.parametrize("text", ["", "   ", "x" * (MAX_SPEAK_CHARS + 1)])
def test_speak_refuses_empty_or_overlong_text(tmp_path: Path, text: str) -> None:
    with pytest.raises(ValueError):
        _service(tmp_path).speak(text)


def test_missing_packages_are_reported_not_crashed_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice_mod, "_installed", lambda _name: False)
    service = VoiceService(VoiceConfig(), str(tmp_path))
    status = service.available()
    assert status["stt"] is False and status["tts"] is False
    with pytest.raises(VoiceUnavailable):
        service.transcribe(_pcm(1.0))
    with pytest.raises(VoiceUnavailable):
        service.speak("hello")


def test_voices_live_in_the_workspace_unless_configured(tmp_path: Path) -> None:
    assert VoiceService(VoiceConfig(), str(tmp_path)).voices_dir == tmp_path / "voices"
    config = VoiceConfig()
    config.voices_dir = str(tmp_path / "elsewhere")
    assert VoiceService(config, str(tmp_path)).voices_dir == tmp_path / "elsewhere"


def test_a_malformed_voice_name_is_refused_before_any_download(tmp_path: Path) -> None:
    config = VoiceConfig()
    config.tts_voice = "not a voice"
    with pytest.raises(VoiceUnavailable):
        VoiceService(config, str(tmp_path))._download_voice()


def test_voice_downloads_go_to_the_piper_voices_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    urls: list[str] = []

    class _Response:
        status_code = 200

        def __enter__(self) -> "_Response":
            return self

        def __exit__(self, *_: Any) -> None:
            pass

        def iter_bytes(self) -> Iterator[bytes]:
            yield b"data"

    def fake_stream(_method: str, url: str, **_kwargs: Any) -> _Response:
        urls.append(url)
        return _Response()

    monkeypatch.setattr(httpx, "stream", fake_stream)
    service = VoiceService(VoiceConfig(), str(tmp_path))
    service._download_voice()
    base = "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_GB/alan/medium/"
    assert urls == [
        base + "en_GB-alan-medium.onnx.json?download=true",
        base + "en_GB-alan-medium.onnx?download=true",
    ]
    assert (tmp_path / "voices" / "en_GB-alan-medium.onnx").read_bytes() == b"data"
    service._download_voice()  # already there: nothing fetched again
    assert len(urls) == 2


def test_voice_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VULCAN_VOICE_STT_MODEL", "small.en")
    monkeypatch.setenv("VULCAN_VOICE_TTS_VOICE", "en_US-ryan-high")
    monkeypatch.setenv("VULCAN_VOICE_STT_THREADS", "4")
    config = load_config()
    assert config.voice.stt_model == "small.en"
    assert config.voice.tts_voice == "en_US-ryan-high"
    assert config.voice.stt_threads == 4


# ---------- bridge routes ----------


@pytest.fixture
def voice_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Core, VoiceService, TestClient]]:
    monkeypatch.setenv("VULCAN_SQLITE_DB_PATH", str(tmp_path / "vulcan.db"))
    monkeypatch.setenv("VULCAN_CHROMA_PERSIST_DIRECTORY", str(tmp_path / "chroma"))
    monkeypatch.setenv("VULCAN_OBSIDIAN_VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setenv("VULCAN_APP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    core = build_core(inference_provider=FakeInference(tokens=["ok"]), chroma_service=EmptyChroma())
    service = _service(tmp_path)
    service.warm_up = lambda: None  # type: ignore[method-assign]
    client = signed_in_client(create_app(core, token=TEST_TOKEN, voice=service))
    yield core, service, client
    core.shutdown()


def test_status_reports_what_is_installed(
    voice_bridge: tuple[Core, VoiceService, TestClient],
) -> None:
    _, _, client = voice_bridge
    body = client.get("/voice/status").json()
    assert set(body) == {
        "stt",
        "tts",
        "stt_model",
        "tts_voice",
        "partials",
        "wake",
        "wake_enabled",
        "wake_phrase",
        "speaker",
        "speaker_lock",
        "enrolled",
        "enroll_ready",
    }
    assert body["speaker_lock"] is False  # off until switched on
    assert body["enrolled"] == 0
    assert body["stt_model"] == "base.en"
    assert body["wake_enabled"] is False  # off until switched on
    assert body["wake_phrase"] == "vulcan"


def test_transcribe_route_returns_text(
    voice_bridge: tuple[Core, VoiceService, TestClient],
) -> None:
    _, _, client = voice_bridge
    res = client.post(
        "/voice/transcribe",
        content=_pcm(1.0),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert res.status_code == 200
    assert res.json() == {"text": "Hello Vulcan."}


def test_transcribe_route_refuses_overlong_audio(
    voice_bridge: tuple[Core, VoiceService, TestClient],
) -> None:
    _, service, client = voice_bridge
    res = client.post("/voice/transcribe", content=b"\x00" * (MAX_AUDIO_BYTES + 2))
    assert res.status_code == 413
    assert service._stt.calls == []


def test_speak_route_returns_wav(voice_bridge: tuple[Core, VoiceService, TestClient]) -> None:
    _, service, client = voice_bridge
    res = client.post("/voice/speak", json={"text": "Good evening."})
    assert res.status_code == 200
    assert res.headers["content-type"] == "audio/wav"
    assert res.content[:4] == b"RIFF"
    assert service._tts.spoken == ["Good evening."]


@pytest.mark.parametrize("body", [{"text": ""}, {"text": 5}, {}, ["x"]])
def test_speak_route_refuses_bad_bodies(
    voice_bridge: tuple[Core, VoiceService, TestClient], body: Any
) -> None:
    _, _, client = voice_bridge
    assert client.post("/voice/speak", json=body).status_code == 400


def test_missing_voice_packages_give_503(
    voice_bridge: tuple[Core, VoiceService, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, service, client = voice_bridge
    service._stt = None
    service._tts = None
    monkeypatch.setattr(voice_mod, "_installed", lambda _name: False)
    assert client.post("/voice/transcribe", content=_pcm(1.0)).status_code == 503
    assert client.post("/voice/speak", json={"text": "hi"}).status_code == 503


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/voice/status"),
        ("post", "/voice/transcribe"),
        ("post", "/voice/speak"),
        ("post", "/voice/wake"),
    ],
)
def test_voice_routes_need_the_access_cookie(
    voice_bridge: tuple[Core, VoiceService, TestClient], method: str, path: str
) -> None:
    _, service, client = voice_bridge
    client.cookies.clear()
    assert getattr(client, method)(path).status_code == 401
    assert service._stt.calls == [] and service._tts.spoken == []


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/voice/status"),
        ("post", "/voice/transcribe"),
        ("post", "/voice/speak"),
        ("post", "/voice/wake"),
    ],
)
def test_voice_routes_refuse_a_foreign_origin(
    voice_bridge: tuple[Core, VoiceService, TestClient], method: str, path: str
) -> None:
    _, service, client = voice_bridge
    res = getattr(client, method)(path, headers={"Origin": "http://evil.example"})
    assert res.status_code == 403
    assert service._stt.calls == [] and service._tts.spoken == []


# ---------- live text (partial transcripts) ----------


def test_partial_uses_the_small_model_without_vad(tmp_path: Path) -> None:
    service = _service(tmp_path)
    service._partial_stt = FakeWhisper([" Hello"])
    assert service.transcribe_partial(_pcm(1.0)) == "Hello"
    assert service._partial_stt.calls[0]["vad_filter"] is False
    assert service._stt.calls == []  # the main model is left free for the final transcript


def test_partial_skips_while_the_last_one_is_running(tmp_path: Path) -> None:
    service = _service(tmp_path)
    service._partial_stt = FakeWhisper([" Hello"])
    with service._partial_lock:
        assert service.transcribe_partial(_pcm(1.0)) is None
    assert service._partial_stt.calls == []


def test_partials_can_be_turned_off(tmp_path: Path) -> None:
    service = _service(tmp_path)
    service.config.stt_partial_model = ""
    assert service.available()["partials"] is False
    with pytest.raises(ValueError):
        service.transcribe_partial(_pcm(1.0))


def test_partial_route(voice_bridge: tuple[Core, VoiceService, TestClient]) -> None:
    _, service, client = voice_bridge
    service._partial_stt = FakeWhisper([" Hel"])
    res = client.post("/voice/transcribe?partial=1", content=_pcm(1.0))
    assert res.json() == {"text": "Hel"}
    assert service._stt.calls == []


def test_warm_up_runs_each_model_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice_mod, "_installed", lambda name: name != "openwakeword")
    service = _service(tmp_path)
    service._partial_stt = FakeWhisper([""])
    service._prime_tts()
    service._prime_stt()
    service._prime_partial_stt()
    assert service._tts.spoken == ["Ready."]
    assert len(service._stt.calls) == 1 and len(service._partial_stt.calls) == 1


# ---------- wake word ----------


class FakeWakeModel:
    def __init__(self, scores: list[float]) -> None:
        self.scores = scores
        self.resets = 0

    def predict(self, _audio: Any) -> dict[str, float]:
        return {"hey_jarvis_v0.1": self.scores.pop(0) if self.scores else 0.0}

    def reset(self) -> None:
        self.resets += 1


CHUNK = b"\x00\x00" * 1280  # 80 ms


def test_wake_phrase_comes_from_the_model_name() -> None:
    assert wake_phrase("hey_jarvis_v0.1") == "hey jarvis"
    assert wake_phrase("C:/models/hey_vulcan.onnx") == "hey vulcan"
    assert wake_phrase("alexa_v0.1") == "alexa"


def test_detector_reports_a_score_over_the_threshold_once() -> None:
    model = FakeWakeModel([0.1, 0.9, 0.95, 0.9])
    detector = WakeWordDetector(model, threshold=0.5)
    results = [detector.feed(CHUNK) for _ in range(4)]
    assert results == [0.0, 0.9, 0.0, 0.0]  # quiet for 1.5 s after a detection
    assert model.resets == 1


def test_detector_hears_again_after_the_quiet_period() -> None:
    model = FakeWakeModel([0.9] + [0.0] * 19 + [0.9])
    detector = WakeWordDetector(model, threshold=0.5)
    results = [detector.feed(CHUNK) for _ in range(21)]
    assert results[0] == 0.9 and results[-1] == 0.9


def test_wake_word_is_off_by_default_and_the_choice_is_saved(tmp_path: Path) -> None:
    service = VoiceService(VoiceConfig(), str(tmp_path))
    assert service.wake_enabled() is False
    service.set_wake_enabled(True)
    assert VoiceService(VoiceConfig(), str(tmp_path)).wake_enabled() is True


def test_a_corrupt_settings_file_means_off(tmp_path: Path) -> None:
    (tmp_path / "voice_settings.json").write_text("{not json")
    assert VoiceService(VoiceConfig(), str(tmp_path)).wake_enabled() is False


def test_wake_models_download_from_openwakeword_releases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched: list[str] = []

    def fake_download(url: str, target: Path) -> None:
        fetched.append(url)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"onnx")

    monkeypatch.setattr(voice_mod, "_download", fake_download)
    service = VoiceService(VoiceConfig(), str(tmp_path))
    model, melspec, embedding = service._wake_files()
    base = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/"
    assert fetched == [
        base + "melspectrogram.onnx",
        base + "embedding_model.onnx",
        base + "hey_jarvis_v0.1.onnx",
    ]
    assert model == tmp_path / "voices" / "openwakeword" / "hey_jarvis_v0.1.onnx"
    service._wake_files()
    assert len(fetched) == 3  # already there


def test_a_missing_custom_wake_model_is_reported(tmp_path: Path) -> None:
    config = VoiceConfig()
    config.wake_model = str(tmp_path / "hey_vulcan.onnx")
    with pytest.raises(VoiceUnavailable):
        VoiceService(config, str(tmp_path))._wake_files()


def test_wake_route_switches_and_saves(
    voice_bridge: tuple[Core, VoiceService, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, service, client = voice_bridge
    monkeypatch.setattr(voice_mod, "_installed", lambda _name: True)
    assert client.post("/voice/wake", json={"enabled": True}).json() == {"wake_enabled": True}
    assert service.wake_enabled() is True
    assert client.get("/voice/status").json()["wake_enabled"] is True
    client.post("/voice/wake", json={"enabled": False})
    assert service.wake_enabled() is False


@pytest.mark.parametrize("body", [{"enabled": "yes"}, {}, ["x"]])
def test_wake_route_refuses_bad_bodies(
    voice_bridge: tuple[Core, VoiceService, TestClient], body: Any
) -> None:
    _, _, client = voice_bridge
    assert client.post("/voice/wake", json=body).status_code == 400


@pytest.mark.parametrize(
    ("engine", "package"), [("whisper", "faster-whisper"), ("openwakeword", "openwakeword")]
)
def test_wake_route_needs_the_engine_installed(
    voice_bridge: tuple[Core, VoiceService, TestClient],
    monkeypatch: pytest.MonkeyPatch,
    engine: str,
    package: str,
) -> None:
    _, service, client = voice_bridge
    service.config.wake_engine = engine
    wanted = package.replace("-", "_")
    monkeypatch.setattr(voice_mod, "_installed", lambda name: name != wanted)
    res = client.post("/voice/wake", json={"enabled": True})
    assert res.status_code == 503
    assert package in res.json()["error"]
    assert service.wake_enabled() is False


def test_wake_stream_answers_when_the_phrase_is_heard(
    voice_bridge: tuple[Core, VoiceService, TestClient],
) -> None:
    _, service, client = voice_bridge
    service.set_wake_enabled(True)
    service.wake_detector = lambda: WakeWordDetector(  # type: ignore[method-assign]
        FakeWakeModel([0.0, 0.8]), threshold=0.5
    )
    with client.websocket_connect("ws://localhost/voice/wake") as ws:
        assert ws.receive_json() == {"type": "ready"}
        ws.send_bytes(CHUNK)
        ws.send_bytes(CHUNK)
        assert ws.receive_json() == {"type": "wake", "score": 0.8}


def test_wake_stream_is_refused_while_the_wake_word_is_off(
    voice_bridge: tuple[Core, VoiceService, TestClient],
) -> None:
    _, _, client = voice_bridge
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect("ws://localhost/voice/wake") as ws:
            ws.receive_json()
    assert refused.value.code == 1008


@pytest.mark.parametrize("problem", ["no cookie", "foreign origin"])
def test_wake_stream_is_refused_to_strangers(
    voice_bridge: tuple[Core, VoiceService, TestClient], problem: str
) -> None:
    _, service, client = voice_bridge
    service.set_wake_enabled(True)
    headers = {}
    if problem == "no cookie":
        client.cookies.clear()
    else:
        headers["Origin"] = "http://evil.example"
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect("ws://localhost/voice/wake", headers=headers) as ws:
            ws.receive_json()
    assert refused.value.code == 1008


# ---------- the "Vulcan" wake word (whisper engine) ----------


def _tone(seconds: float, level: int) -> list[bytes]:
    """80 ms chunks of a square wave at level (0 for silence)."""
    chunk = struct.pack("<2h", level, -level) * 640
    return [chunk] * round(seconds / 0.08)


class FakeEar:
    """Stands in for the tiny Whisper model: returns the next text, records the audio length."""

    def __init__(self, *texts: str) -> None:
        self.texts = list(texts)
        self.heard: list[float] = []

    def __call__(self, audio: Any) -> str:
        self.heard.append(len(audio) / 16000)
        return self.texts.pop(0) if self.texts else ""


@pytest.mark.parametrize(
    ("text", "heard"),
    [
        ("Vulcan, what's the time?", True),
        ("Hey Vulcan.", True),
        ("Vulkan open my notes", True),
        ("Volcano, what time is it?", True),
        ("Vul can you hear me", True),
        ("What's the weather like?", False),
        ("The falcon landed", False),
        ("Balkan history", False),
        ("I was reading about the Roman god of fire, Vulcan", False),  # not near the start
        ("", False),
    ],
)
def test_wake_word_score(text: str, heard: bool) -> None:
    assert (wake_word_score(text, "vulcan") >= voice_mod.KEYWORD_SIMILARITY) is heard


def test_keyword_detector_ignores_silence_without_transcribing() -> None:
    ear = FakeEar()
    detector = KeywordWakeDetector(ear, "vulcan")
    assert all(detector.feed(c) == 0.0 for c in _tone(5, 0) + _tone(5, 100))
    assert ear.heard == []


def test_keyword_detector_hears_the_word_when_a_burst_ends() -> None:
    ear = FakeEar("Vulcan.")
    detector = KeywordWakeDetector(ear, "vulcan")
    results = [detector.feed(c) for c in _tone(1, 0) + _tone(0.6, 8000) + _tone(1, 0)]
    hits = [r for r in results if r]
    assert len(hits) == 1 and hits[0] == 1.0
    assert len(ear.heard) == 1 and ear.heard[0] < 1.2  # the burst and a little either side


def test_keyword_detector_checks_long_speech_after_two_seconds_once() -> None:
    ear = FakeEar("Vulcan, set a timer for ten minutes and remind me to")
    detector = KeywordWakeDetector(ear, "vulcan")
    results = [detector.feed(c) for c in _tone(1, 0) + _tone(6, 8000)]
    first_hit = next(i for i, r in enumerate(results) if r)
    assert 12 + 20 <= first_hit <= 12 + 27  # about 2 s into the speech, while it goes on
    assert ear.heard == [2.0]  # once per burst, only its first two seconds
    assert sum(1 for r in results if r) == 1


def test_keyword_detector_drops_other_speech_and_clicks() -> None:
    ear = FakeEar("What's for dinner?")
    detector = KeywordWakeDetector(ear, "vulcan")
    speech = _tone(1, 0) + _tone(0.8, 8000) + _tone(1, 0)
    click = _tone(0.16, 8000) + _tone(1, 0)
    assert all(detector.feed(c) == 0.0 for c in speech + click)
    assert len(ear.heard) == 1  # the click was too short to transcribe


def test_keyword_detector_listens_to_each_burst() -> None:
    ear = FakeEar("Hello there.", "Vulcan")
    detector = KeywordWakeDetector(ear, "vulcan")
    burst = _tone(0.6, 8000) + _tone(0.8, 0)
    results = [detector.feed(c) for c in _tone(1, 0) + burst + burst]
    assert len(ear.heard) == 2
    assert sum(1 for r in results if r) == 1


def test_keyword_engine_is_the_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(voice_mod, "_installed", lambda name: name == "faster_whisper")
    service = VoiceService(VoiceConfig(), str(tmp_path))
    service._wake_stt = FakeWhisper([" Vulcan,", " what time is it?"])
    status = service.available()
    assert status["wake"] is True and status["wake_phrase"] == "vulcan"
    detector = service.wake_detector()
    assert isinstance(detector, KeywordWakeDetector)
    results = [detector.feed(c) for c in _tone(1, 0) + _tone(0.6, 8000) + _tone(1, 0)]
    assert any(results)
    call = service._wake_stt.calls[0]
    assert call["vad_filter"] is False and call["language"] == "en"


def test_openwakeword_engine_keeps_its_phrase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(voice_mod, "_installed", lambda name: name == "openwakeword")
    config = VoiceConfig()
    config.wake_engine = "openwakeword"
    status = VoiceService(config, str(tmp_path)).available()
    assert status["wake"] is True and status["wake_phrase"] == "hey jarvis"


def test_new_voice_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VULCAN_VOICE_WAKE_MODEL", "alexa_v0.1")
    monkeypatch.setenv("VULCAN_VOICE_WAKE_THRESHOLD", "0.7")
    monkeypatch.setenv("VULCAN_VOICE_STT_PARTIAL_MODEL", "")
    monkeypatch.setenv("VULCAN_VOICE_TTS_THREADS", "2")
    monkeypatch.setenv("VULCAN_VOICE_WAKE_ENGINE", "openwakeword")
    monkeypatch.setenv("VULCAN_VOICE_WAKE_WORD", "Friday")
    voice = load_config().voice
    assert voice.wake_engine == "openwakeword"
    assert voice.wake_word == "Friday"
    assert voice.wake_model == "alexa_v0.1"
    assert voice.wake_threshold == 0.7
    assert voice.stt_partial_model == ""
    assert voice.tts_threads == 2


# ---------- the "Vulcan" hint and the openWakeWord verifier ----------


def test_every_transcription_is_hinted_to_expect_vulcan(tmp_path: Path) -> None:
    service = _service(tmp_path)
    service._partial_stt = FakeWhisper(["Vul"])
    service._wake_stt = FakeWhisper(["Vulcan"])
    service.transcribe(_pcm(1.0))
    service.transcribe_partial(_pcm(1.0))
    service._listen_for_wake_word(pcm16_to_float(_pcm(1.0)))
    for model in (service._stt, service._partial_stt, service._wake_stt):
        assert model.calls[0]["initial_prompt"] == "Vulcan."


def test_the_hint_can_be_turned_off(tmp_path: Path) -> None:
    service = _service(tmp_path)
    service.config.stt_hint = ""
    service.transcribe(_pcm(1.0))
    assert service._stt.calls[0]["initial_prompt"] is None


def _fake_openwakeword(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Stands in for the openwakeword package; returns the arguments each Model got."""
    import sys
    import types

    made: list[dict[str, Any]] = []
    package = types.ModuleType("openwakeword")
    module = types.ModuleType("openwakeword.model")
    module.Model = lambda **kwargs: made.append(kwargs) or FakeWakeModel([])  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "openwakeword", package)
    monkeypatch.setitem(sys.modules, "openwakeword.model", module)
    monkeypatch.setattr(voice_mod, "_installed", lambda _name: True)
    return made


def _custom_model_service(tmp_path: Path) -> VoiceService:
    folder = tmp_path / "voices" / "openwakeword"
    folder.mkdir(parents=True)
    for name in ("melspectrogram", "embedding_model"):
        (folder / f"{name}.onnx").write_bytes(b"onnx")
    (tmp_path / "vulcan.onnx").write_bytes(b"onnx")
    config = VoiceConfig()
    config.wake_engine = "openwakeword"
    config.wake_model = str(tmp_path / "vulcan.onnx")
    return VoiceService(config, str(tmp_path))


def test_a_custom_vulcan_model_runs_on_openwakeword(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = _fake_openwakeword(monkeypatch)
    service = _custom_model_service(tmp_path)
    assert service.available()["wake_phrase"] == "vulcan"
    assert isinstance(service.wake_detector(), WakeWordDetector)
    assert made[0]["wakeword_models"] == [str(tmp_path / "vulcan.onnx")]
    assert "custom_verifier_models" not in made[0]


def test_a_verifier_is_passed_to_openwakeword_under_the_model_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = _fake_openwakeword(monkeypatch)
    service = _custom_model_service(tmp_path)
    verifier = tmp_path / "vulcan_verifier.pkl"
    verifier.write_bytes(b"pkl")
    service.config.wake_verifier = str(verifier)
    service.wake_detector()
    assert made[0]["custom_verifier_models"] == {"vulcan": str(verifier)}
    assert made[0]["custom_verifier_threshold"] == voice_mod.WAKE_VERIFIER_THRESHOLD


def test_a_missing_verifier_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_openwakeword(monkeypatch)
    service = _custom_model_service(tmp_path)
    service.config.wake_verifier = str(tmp_path / "nope.pkl")
    with pytest.raises(VoiceUnavailable):
        service.wake_detector()


def _write_wav(path: Path, seconds: float, rate: int = 44100, channels: int = 2) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x10" * channels * int(rate * seconds))


def test_verifier_clips_are_converted_to_16k_mono(tmp_path: Path) -> None:
    from vulcan.wake_verifier import to_16k_mono

    _write_wav(tmp_path / "in.wav", 1.5)
    assert to_16k_mono(tmp_path / "in.wav", tmp_path / "out.wav") == pytest.approx(1.5, abs=0.01)
    with wave.open(str(tmp_path / "out.wav"), "rb") as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 16000)


@pytest.mark.parametrize(
    ("engine", "clips", "other_seconds", "message"),
    [
        ("whisper", 5, 12, "openWakeWord engine only"),
        ("openwakeword", 2, 12, "at least 3"),
        ("openwakeword", 5, 6, "at least 10 seconds"),
    ],
)
def test_the_verifier_command_checks_before_training(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    engine: str,
    clips: int,
    other_seconds: float,
    message: str,
) -> None:
    from vulcan import wake_verifier

    monkeypatch.setenv("VULCAN_VOICE_WAKE_ENGINE", engine)
    monkeypatch.setattr(wake_verifier, "_installed", lambda _name: True)
    (tmp_path / "vulcan").mkdir()
    (tmp_path / "other").mkdir()
    for i in range(clips):
        _write_wav(tmp_path / "vulcan" / f"{i}.wav", 1.0, rate=16000, channels=1)
    _write_wav(tmp_path / "other" / "talk.wav", other_seconds, rate=16000, channels=1)
    assert wake_verifier.main([str(tmp_path)]) == 1
    assert message in capsys.readouterr().out


# --- HUD voice commands (voice.js, run with Node when it's installed) ---

VOICE_JS = Path(__file__).resolve().parents[1] / "vulcan" / "bridge" / "static" / "voice.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_mute_commands_are_recognised() -> None:
    script = (
        "global.window = {}; global.performance = { now: () => 0 };"
        f"require({json.dumps(str(VOICE_JS))});"
        "const { isMuteCommand } = window.VulcanVoice._internals;"
        "process.stdout.write(JSON.stringify(JSON.parse(process.argv[1]).map(isMuteCommand)));"
    )
    said = {
        "Mute.": True,
        "mute": True,
        "Turn off mic.": True,
        "turn off the microphone": True,
        "Turn the mic off!": True,
        "What is mute?": False,
        "Turn off the lights": False,
        "mute the TV": False,
    }
    out = subprocess.run(
        ["node", "-e", script, json.dumps(list(said))],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
    assert dict(zip(said, json.loads(out), strict=True)) == said


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_speaking_sooner_cuts_the_first_chunk_after_a_few_words() -> None:
    script = (
        "global.window = {}; global.performance = { now: () => 0 };"
        f"require({json.dumps(str(VOICE_JS))});"
        "const { sentenceEnd } = window.VulcanVoice._internals;"
        "const t = 'Pune is usually pleasant and dry in December';"
        "process.stdout.write(JSON.stringify(["
        "sentenceEnd(t, true, false), sentenceEnd(t, true, true), sentenceEnd(t, false, true),"
        "sentenceEnd('Yes. And then', true, true), sentenceEnd('Only four words here', true, true)]));"
    )
    out = subprocess.run(
        ["node", "-e", script], capture_output=True, text=True, check=True, timeout=30
    ).stdout
    # Off: wait for the sentence. On: the first five words, only for a reply's first chunk,
    # and a finished sentence still wins.
    assert json.loads(out) == [0, len("Pune is usually pleasant and "), 0, len("Yes."), 0]


# ---------- voice ID ----------

# The fake voiceprint model tells voices apart by the clip's sample value: each value is a voice.
USER, VULCAN, STRANGER, LIKE_USER = 1000, 2000, 3000, 4000
VOICEPRINTS = {
    USER: [1.0, 0.0, 0.0],
    VULCAN: [0.0, 1.0, 0.0],
    STRANGER: [0.0, 0.0, 1.0],
    LIKE_USER: [0.4, 0.0, 0.9165],  # scores 0.4 against the user
}


class FakeExtractor:
    """Stands in for sherpa-onnx's SpeakerEmbeddingExtractor."""

    def __init__(self) -> None:
        self.clips: list[float] = []

    class _Stream:
        def __init__(self) -> None:
            self.audio: Any = None

        def accept_waveform(self, _rate: int, audio: Any) -> None:
            self.audio = audio

        def input_finished(self) -> None:
            pass

    def create_stream(self) -> "FakeExtractor._Stream":
        return self._Stream()

    def compute(self, stream: "FakeExtractor._Stream") -> list[float]:
        self.clips.append(len(stream.audio) / 16000)
        return VOICEPRINTS[round(float(stream.audio[0]) * 32768)]


def _voice(who: int, seconds: float) -> bytes:
    return struct.pack("<h", who) * int(16000 * seconds)


@pytest.fixture
def id_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> VoiceService:
    monkeypatch.setattr(speaker_id, "installed", lambda: True)
    service = _service(tmp_path)
    service.speaker._extractor = FakeExtractor()
    return service


def _enroll(service: VoiceService, clips: int = 3) -> None:
    for _ in range(clips):
        service.enroll(_voice(USER, 3))


def test_enrolling_keeps_a_voiceprint_not_audio(id_service: VoiceService) -> None:
    with pytest.raises(ValueError, match="at least 2 seconds"):
        id_service.enroll(_voice(USER, 1))
    _enroll(id_service, 2)
    saved = json.loads(id_service.speaker.voiceprint_path.read_text(encoding="utf-8"))
    assert saved == {"model": id_service.config.speaker_model, "embeddings": [[1, 0, 0]] * 2}
    assert id_service.available()["enrolled"] == 2


def test_enrolling_keeps_only_the_latest_clips(id_service: VoiceService) -> None:
    _enroll(id_service, speaker_id.ENROLL_MAX_CLIPS + 3)
    assert id_service.speaker.enrolled() == speaker_id.ENROLL_MAX_CLIPS


def test_a_voiceprint_from_another_model_is_not_used(id_service: VoiceService) -> None:
    _enroll(id_service)
    path = id_service.speaker.voiceprint_path
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "model": "other.onnx"}), encoding="utf-8")
    assert id_service.speaker.enrolled() == 0


def test_only_my_voice_needs_enough_samples(id_service: VoiceService) -> None:
    _enroll(id_service, speaker_id.ENROLL_READY_CLIPS - 1)
    with pytest.raises(ValueError, match="Record at least"):
        id_service.set_speaker_lock(True)
    _enroll(id_service, 1)
    id_service.set_speaker_lock(True)
    assert id_service.speaker_lock() is True
    id_service.forget_voice()
    assert id_service.speaker_lock() is False
    assert id_service.speaker.enrolled() == 0


def test_only_my_voice_needs_voice_id_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speaker_id, "installed", lambda: False)
    with pytest.raises(VoiceUnavailable, match="sherpa-onnx"):
        _service(tmp_path).set_speaker_lock(True)


def test_with_nothing_to_compare_no_voiceprint_is_made(id_service: VoiceService) -> None:
    assert id_service.transcribe_checked(_voice(STRANGER, 3)) == {"text": "Hello Vulcan."}
    assert id_service.speaker._extractor.clips == []


def test_only_my_voice_drops_other_people_before_transcribing(id_service: VoiceService) -> None:
    _enroll(id_service)
    id_service.set_speaker_lock(True)
    whisper = id_service._stt
    assert id_service.transcribe_checked(_voice(USER, 3)) == {"text": "Hello Vulcan."}
    result = id_service.transcribe_checked(_voice(STRANGER, 3))
    assert result["text"] == "" and result["ignored"] == "not_you"
    assert result["speaker"]["user"] == 0.0
    assert len(whisper.calls) == 1  # the stranger was never turned into text


def test_short_clips_get_a_lower_bar(id_service: VoiceService) -> None:
    _enroll(id_service)
    id_service.set_speaker_lock(True)
    # 0.4 against the user: under the 0.45 bar for 3 s, over the 0.35 one for 1.5 s.
    assert id_service.transcribe_checked(_voice(LIKE_USER, 3))["ignored"] == "not_you"
    assert "ignored" not in id_service.transcribe_checked(_voice(LIKE_USER, 1.5))
    # Under half a second nothing is refused on voice.
    assert "ignored" not in id_service.transcribe_checked(_voice(STRANGER, 0.3))


def test_the_threshold_setting_applies_at_once(id_service: VoiceService) -> None:
    _enroll(id_service)
    id_service.set_speaker_lock(True)
    id_service.config.speaker_threshold = 0.3
    assert "ignored" not in id_service.transcribe_checked(_voice(LIKE_USER, 3))


def _learn_vulcan(service: VoiceService) -> None:
    for _ in range(speaker_id.OWN_VOICE_CLIPS + 2):
        service.speaker.learn_own_voice(pcm16_to_float(_voice(VULCAN, 2)))


def test_vulcans_own_voice_is_dropped_while_it_speaks(id_service: VoiceService) -> None:
    _learn_vulcan(id_service)
    assert len(id_service.speaker._own) == speaker_id.OWN_VOICE_CLIPS
    # Not speaking: nothing is compared with Vulcan's voice.
    assert "ignored" not in id_service.transcribe_checked(_voice(VULCAN, 3))
    id_service.speak("I have saved that note.")
    assert id_service.just_spoke()
    assert id_service.transcribe_checked(_voice(VULCAN, 3))["ignored"] == "vulcan"
    assert id_service.verify(_voice(VULCAN, 1))["accepted"] is False
    assert id_service.verify(_voice(STRANGER, 1))["accepted"] is True  # lock off: anyone else


def test_vulcans_voice_is_learnt_from_what_it_says_once_the_model_is_loaded(
    id_service: VoiceService, monkeypatch: pytest.MonkeyPatch
) -> None:
    learnt: list[bytes] = []
    monkeypatch.setattr(id_service, "_learn_own_voice", learnt.append)
    monkeypatch.setattr(threading, "Thread", _InlineThread)
    id_service.speak("One.")
    assert len(learnt) == 1
    id_service.speaker._extractor = None  # not loaded: no download in the middle of speech
    id_service.speak("Two.")
    assert len(learnt) == 1


class _InlineThread:
    def __init__(self, target: Any, args: tuple[Any, ...] = (), **_: Any) -> None:
        self.target, self.args = target, args

    def start(self) -> None:
        self.target(*self.args)


def test_own_voice_learning_resamples_pipers_audio(id_service: VoiceService) -> None:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(22050)
        wav.writeframes(struct.pack("<h", VULCAN) * 22050 * 2)
    id_service._learn_own_voice(buffer.getvalue())
    assert id_service.speaker._extractor.clips == [2.0]


def test_echo_of_vulcans_words_is_spotted_only_while_it_speaks(id_service: VoiceService) -> None:
    assert not id_service.heard_own_words("Vulcan here")
    id_service.speak("Vulcan here, how can I help?")
    assert id_service.heard_own_words("Vulcan here.")
    assert not id_service.heard_own_words("Vulcan, what time is it?")
    id_service._speaking_until -= 60
    assert not id_service.heard_own_words("Vulcan here.")


def test_a_failing_voice_id_lets_speech_through_unless_only_my_voice_is_on(
    id_service: VoiceService,
) -> None:
    _enroll(id_service)

    class Broken:
        def create_stream(self) -> Any:
            raise RuntimeError("model broke")

    id_service.speaker._extractor = Broken()
    id_service.speaker._own = [speaker_id._unit(VOICEPRINTS[VULCAN])]
    id_service.speak("Hello.")
    assert "ignored" not in id_service.transcribe_checked(_voice(VULCAN, 3))
    id_service._save_setting("speaker_lock", True)
    with pytest.raises(VoiceUnavailable, match="model broke"):
        id_service.transcribe_checked(_voice(USER, 3))


def test_keyword_detector_skips_voices_voice_id_refuses() -> None:
    ear = FakeEar("Vulcan.")
    detector = KeywordWakeDetector(ear, "vulcan", accept=lambda _audio: False)
    assert not any(detector.feed(c) for c in _tone(1, 0) + _tone(0.6, 8000) + _tone(1, 0))
    assert ear.heard == []  # refused before it was turned into text


def test_keyword_detector_ignores_vulcan_saying_its_own_name() -> None:
    ear = FakeEar("Vulcan here.")
    detector = KeywordWakeDetector(ear, "vulcan", echo=lambda text: text == "Vulcan here.")
    assert not any(detector.feed(c) for c in _tone(1, 0) + _tone(0.6, 8000) + _tone(1, 0))


def test_openwakeword_detector_checks_the_voice_that_said_it() -> None:
    heard: list[float] = []

    def refuse(audio: Any) -> bool:
        heard.append(len(audio) / 16000)
        return False

    detector = WakeWordDetector(FakeWakeModel([0.0] * 30 + [0.9]), 0.5, accept=refuse)
    assert not any(detector.feed(CHUNK) for _ in range(31))
    assert heard and 1.9 <= heard[0] <= 2.1  # the last two seconds


def test_voice_id_routes(
    voice_bridge: tuple[Core, VoiceService, TestClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, service, client = voice_bridge
    monkeypatch.setattr(speaker_id, "installed", lambda: True)
    service.speaker._extractor = FakeExtractor()
    assert client.post("/voice/speaker", json={"enabled": True}).status_code == 400
    for count in (1, 2, 3):
        assert client.post("/voice/enroll", content=_voice(USER, 3)).json() == {"enrolled": count}
    assert client.post("/voice/enroll", content=_voice(USER, 1)).status_code == 400
    assert client.post("/voice/speaker", json={"enabled": "yes"}).status_code == 400
    assert client.post("/voice/speaker", json={"enabled": True}).json() == {"speaker_lock": True}
    assert client.get("/voice/status").json()["speaker_lock"] is True
    refused = client.post("/voice/transcribe", content=_voice(STRANGER, 3)).json()
    assert refused["text"] == "" and refused["ignored"] == "not_you"
    assert client.post("/voice/transcribe", content=_voice(USER, 3)).json() == {
        "text": "Hello Vulcan."
    }
    assert client.post("/voice/verify", content=_voice(USER, 3)).json()["accepted"] is True
    assert client.post("/voice/enroll", content=b"\x00" * (MAX_AUDIO_BYTES + 2)).status_code == 413
    assert client.delete("/voice/enroll").json() == {"enrolled": 0, "speaker_lock": False}
    assert service.speaker_lock() is False


def test_voice_id_routes_need_the_access_cookie(
    voice_bridge: tuple[Core, VoiceService, TestClient],
) -> None:
    _, _, client = voice_bridge
    client.cookies.clear()
    assert client.post("/voice/enroll", content=_voice(USER, 3)).status_code == 401
    assert client.delete("/voice/enroll").status_code == 401
    assert client.post("/voice/verify", content=_voice(USER, 3)).status_code == 401
    assert client.post("/voice/speaker", json={"enabled": False}).status_code == 401
