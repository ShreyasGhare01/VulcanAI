"""HTTP endpoints for local voice: the HUD records and plays audio, the server does the speech work.

Same rules as the rest of the bridge: a signed-in browser (the access cookie) on a local page
only. Audio and text are handled in memory and never stored or sent anywhere.

The wake word is a WebSocket (/voice/wake) the HUD streams mic audio into while the wake word is
switched on; the server answers only when it hears the phrase.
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
            return failed(
                VoiceUnavailable("The wake word needs openwakeword: pip install -e .[voice]")
            )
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
        length = request.headers.get("content-length")
        if length is not None and length.isdigit() and int(length) > MAX_AUDIO_BYTES:
            return JSONResponse({"error": "Audio is too long."}, status_code=413)
        audio = bytearray()
        async for chunk in request.stream():
            audio += chunk
            if len(audio) > MAX_AUDIO_BYTES:
                return JSONResponse({"error": "Audio is too long."}, status_code=413)
        partial = request.query_params.get("partial") == "1"
        try:
            work = service.transcribe_partial if partial else service.transcribe
            text = await asyncio.to_thread(work, bytes(audio))
        except Exception as e:
            return failed(e)
        return {"text": text}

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
