"""HTTP endpoints for local voice: the HUD records and plays audio, the server does the speech work.

Same rules as the rest of the bridge: a signed-in browser (the access cookie) on a local page
only. Audio and text are handled in memory and never stored or sent anywhere.
"""

import asyncio
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

from vulcan.services.voice import MAX_AUDIO_BYTES, VoiceService, VoiceUnavailable
from vulcan.utils.logging import get_logger

logger = get_logger("bridge.voice")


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

    @router.post("/transcribe", response_model=None)
    async def transcribe(request: Request) -> Response | dict[str, Any]:
        """Body: 16 kHz mono 16-bit little-endian PCM. Returns {"text": str}."""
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
        try:
            text = await asyncio.to_thread(service.transcribe, bytes(audio))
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
