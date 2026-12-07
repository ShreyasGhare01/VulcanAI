"""Tests for local voice: VoiceService (vulcan/services/voice.py) and the bridge's /voice routes.

The real models are never loaded here: fake engines stand in for faster-whisper and Piper.
"""

import io
import struct
import wave
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.fakes import TEST_TOKEN, EmptyChroma, FakeInference, signed_in_client
from vulcan.app import Core, build_core
from vulcan.bridge import create_app
from vulcan.config import VoiceConfig, load_config
from vulcan.services import voice as voice_mod
from vulcan.services.voice import (
    MAX_AUDIO_BYTES,
    MAX_SPEAK_CHARS,
    VoiceService,
    VoiceUnavailable,
    pcm16_to_float,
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

    monkeypatch.setattr(voice_mod.httpx, "stream", fake_stream)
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
    assert set(body) == {"stt", "tts", "stt_model", "tts_voice"}
    assert body["stt_model"] == "base.en"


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
    [("get", "/voice/status"), ("post", "/voice/transcribe"), ("post", "/voice/speak")],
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
    [("get", "/voice/status"), ("post", "/voice/transcribe"), ("post", "/voice/speak")],
)
def test_voice_routes_refuse_a_foreign_origin(
    voice_bridge: tuple[Core, VoiceService, TestClient], method: str, path: str
) -> None:
    _, service, client = voice_bridge
    res = getattr(client, method)(path, headers={"Origin": "http://evil.example"})
    assert res.status_code == 403
    assert service._stt.calls == [] and service._tts.spoken == []
