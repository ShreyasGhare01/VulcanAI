"""HTTP endpoints for local voice: the HUD records and plays audio, the server does the speech work.

Same rules as the rest of the bridge: a signed-in browser (the access cookie) on a local page
only. Audio and text are handled in memory and never stored or sent anywhere.

The wake word is a WebSocket (/voice/wake) the HUD streams mic audio into while the wake word is
switched on; the server answers only when it hears the phrase.

Voice ID: /voice/enroll adds a clip of the user's voice to their voiceprint (DELETE forgets it),
/voice/speaker switches "Only answer my voice" on or off, and /voice/verify checks a clip
(the HUD asks before letting speech over Vulcan's voice interrupt it). /voice/transcribe runs the
same check first and answers {"text": "", "ignored": reason} for a refused clip.
"""

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from starlette.responses import Response

from vulcan.services.voice import MAX_AUDIO_BYTES, VoiceService, VoiceUnavailable
from vulcan.utils.logging import get_logger

logger = get_logger("bridge.voice")

WS_POLICY_VIOLATION = 1008
# The HUD sends 80 ms (2560 bytes) at a time; anything far larger isn't a mic stream.
MAX_WAKE_CHUNK_BYTES = 64 * 1024


def voice_router(
    service: VoiceService,
    signed_in: Callable[[Any], bool],
    is_local_origin: Callable[[str | None], bool],
) -> APIRouter:
    router = APIRouter(prefix="/voice")

    def refused(request: Request) -> Response | None:
        if not signed_in(request.cookies):
            return Response(status_code=401)
        # The cookie is SameSite=Strict already; this also turns away a page on another host
        # that reached us through DNS rebinding.
        if not is_local_origin(request.headers.get("origin")):
            return Response(status_code=403)
        return None

    def failed(e: Exception) -> JSONResponse:
        if isinstance(e, ValueError):
            return JSONResponse({"error": str(e)}, status_code=400)
        if isinstance(e, VoiceUnavailable):
            return JSONResponse({"error": str(e)}, status_code=503)
        logger.error(f"Voice request failed: {e}")
        return JSONResponse({"error": f"Voice failed: {e}"}, status_code=500)

    async def read_audio(request: Request) -> bytes | Response:
        length = request.headers.get("content-length")
        if length is not None and length.isdigit() and int(length) > MAX_AUDIO_BYTES:
            return JSONResponse({"error": "Audio is too long."}, status_code=413)
        audio = bytearray()
        async for chunk in request.stream():
            audio += chunk
            if len(audio) > MAX_AUDIO_BYTES:
                return JSONResponse({"error": "Audio is too long."}, status_code=413)
        return bytes(audio)

    @router.get("/status", response_model=None)
    async def status(request: Request) -> Response | dict[str, Any]:
        if (no := refused(request)) is not None:
            return no
        result = service.available()
        if result["stt"] or result["tts"]:
            service.warm_up()  # The HUD asks on load: have the models ready by the first word.
        return result

    @router.post("/wake", response_model=None)
    async def set_wake(request: Request) -> Response | dict[str, Any]:
        """Body: {"enabled": bool}. Switches the wake word on or off and saves the choice."""
        if (no := refused(request)) is not None:
            return no
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Body must be JSON."}, status_code=400)
        enabled = body.get("enabled") if isinstance(body, dict) else None
        if not isinstance(enabled, bool):
            return JSONResponse({"error": "wake needs a boolean 'enabled'."}, status_code=400)
        if enabled and not service.available()["wake"]:
            return failed(VoiceUnavailable(service.wake_missing()))
        await asyncio.to_thread(service.set_wake_enabled, enabled)
        return {"wake_enabled": enabled}

    @router.websocket("/wake")
    async def wake_stream(websocket: WebSocket) -> None:
        """Binary messages in: 16 kHz mono 16-bit PCM. Text out: {"type": "ready"} once the
        model is loaded, {"type": "wake", "score": float} each time the phrase is heard."""
        if not is_local_origin(websocket.headers.get("origin")) or not signed_in(websocket.cookies):
            await websocket.close(code=WS_POLICY_VIOLATION)
            return
        await websocket.accept()
        if not service.wake_enabled():
            # Accepted first so the browser sees this code (a refused handshake shows up as 1006)
            # and stops reconnecting.
            await websocket.close(code=WS_POLICY_VIOLATION, reason="wake word is off")
            return
        try:
            detector = await asyncio.to_thread(service.wake_detector)
            await websocket.send_json({"type": "ready"})
            while True:
                chunk = await websocket.receive_bytes()
                if len(chunk) > MAX_WAKE_CHUNK_BYTES:
                    await websocket.close(code=WS_POLICY_VIOLATION, reason="chunk too large")
                    return
                score = await asyncio.to_thread(detector.feed, chunk)
                if score:
                    await websocket.send_json({"type": "wake", "score": round(score, 3)})
        except WebSocketDisconnect:
            return
        except Exception as e:
            logger.error(f"Wake word stream failed: {e}")
            try:
                await websocket.send_json({"type": "error", "message": str(e)})
                await websocket.close()
            except Exception:
                pass

    @router.post("/transcribe", response_model=None)
    async def transcribe(request: Request) -> Response | dict[str, Any]:
        """Body: 16 kHz mono 16-bit little-endian PCM. Returns {"text": str}.

        With ?partial=1 it's live text for speech still going on, from the smaller model:
        {"text": str | None}, None meaning the previous one is still running."""
        if (no := refused(request)) is not None:
            return no
        audio = await read_audio(request)
        if isinstance(audio, Response):
            return audio
        try:
            if request.query_params.get("partial") == "1":
                return {"text": await asyncio.to_thread(service.transcribe_partial, audio)}
            return await asyncio.to_thread(service.transcribe_checked, audio)
        except Exception as e:
            return failed(e)

    @router.post("/verify", response_model=None)
    async def verify(request: Request) -> Response | dict[str, Any]:
        """Body: 16 kHz mono 16-bit PCM. Returns {"accepted": bool, "reason": str, "user":
        score | None, "vulcan": score | None}; nothing is turned into text."""
        if (no := refused(request)) is not None:
            return no
        audio = await read_audio(request)
        if isinstance(audio, Response):
            return audio
        try:
            return await asyncio.to_thread(service.verify, audio)
        except Exception as e:
            return failed(e)

    @router.post("/enroll", response_model=None)
    async def enroll(request: Request) -> Response | dict[str, Any]:
        """Body: a clip (16 kHz mono 16-bit PCM, 2 s or more) of the user reading a sentence.
        Returns {"enrolled": clips saved}."""
        if (no := refused(request)) is not None:
            return no
        audio = await read_audio(request)
        if isinstance(audio, Response):
            return audio
        try:
            return {"enrolled": await asyncio.to_thread(service.enroll, audio)}
        except Exception as e:
            return failed(e)

    @router.delete("/enroll", response_model=None)
    async def forget(request: Request) -> Response | dict[str, Any]:
        """Deletes the voiceprint and switches "Only answer my voice" off."""
        if (no := refused(request)) is not None:
            return no
        await asyncio.to_thread(service.forget_voice)
        return {"enrolled": 0, "speaker_lock": False}

    @router.post("/speaker", response_model=None)
    async def set_speaker_lock(request: Request) -> Response | dict[str, Any]:
        """Body: {"enabled": bool}. "Only answer my voice", saved like the wake word."""
        if (no := refused(request)) is not None:
            return no
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Body must be JSON."}, status_code=400)
        enabled = body.get("enabled") if isinstance(body, dict) else None
        if not isinstance(enabled, bool):
            return JSONResponse({"error": "speaker needs a boolean 'enabled'."}, status_code=400)
        try:
            await asyncio.to_thread(service.set_speaker_lock, enabled)
        except Exception as e:
            return failed(e)
        return {"speaker_lock": enabled}

    @router.post("/speak", response_model=None)
    async def speak(request: Request) -> Response:
        """Body: {"text": str}. Returns a WAV file."""
        if (no := refused(request)) is not None:
            return no
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Body must be JSON."}, status_code=400)
        text = body.get("text") if isinstance(body, dict) else None
        if not isinstance(text, str):
            return JSONResponse({"error": "speak needs a 'text' string."}, status_code=400)
        try:
            wav = await asyncio.to_thread(service.speak, text)
        except Exception as e:
            return failed(e)
        return Response(wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    return router
