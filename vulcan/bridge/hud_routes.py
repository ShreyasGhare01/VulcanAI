"""Read-only HTTP endpoints behind the HUD's modules (Activity, Memory, Agents, System Monitor).

They only read what Vulcan already keeps: the Life Log, the memory catalog, saved
conversations, the agent personas and its own configuration. Nothing here changes anything,
runs a tool or calls the model. Same rules as the rest of the bridge: loopback only, the access
cookie, and a local Origin when the browser sends one. No secrets: the access token and
anything like it are never included.
"""

import asyncio
import json
import os
import platform
import shutil
import sys
import time
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

from vulcan.agents.personas import load_personas
from vulcan.app import Core
from vulcan.services.system_check import run_system_check

# How much a list endpoint returns at most; the HUD filters and searches what it gets.
MAX_LIFE_LOG = 500
MAX_MEMORIES = 500
MAX_CONVERSATIONS = 200
# A memory's text is cut to this many characters in its detail view.
MEMORY_TEXT_CHARS = 4000

try:  # Optional: CPU and RAM figures for the System Monitor. Without it the HUD says so.
    import psutil
except ImportError:  # pragma: no cover - depends on the environment
    psutil = None

_STARTED_AT = time.time()


def _metadata(raw: Any) -> Any:
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return {}


def get_life_log(core: Core, limit: int) -> list[dict[str, Any]]:
    """Life Log entries, newest first, with their subsystem, summary and metadata."""
    repo = core.memory_manager.sqlite_repo
    return [
        {
            "id": e["id"],
            "timestamp": e["timestamp"],
            "subsystem": e["subsystem"],
            "action": e["action"],
            "result": e["result"],
            "summary": e["summary"],
            "correlation_id": e["correlation_id"],
            "metadata": _metadata(e["metadata"]),
        }
        for e in repo.get_life_log(limit=limit)
    ]


MEMORY_FIELDS = (
    "uuid",
    "title",
    "category",
    "memory_type",
    "importance",
    "confidence",
    "version",
    "source",
    "created_at",
    "updated_at",
)


def list_memories(core: Core) -> list[dict[str, Any]]:
    """The long-term memory catalog, most recently updated first (no text: see get_memory)."""
    rows = core.memory_manager.sqlite_repo.list_catalog()
    rows.sort(key=lambda r: r.get("updated_at") or 0, reverse=True)
    return [{k: r.get(k) for k in MEMORY_FIELDS} for r in rows[:MAX_MEMORIES]]


def get_memory(core: Core, uuid: str) -> dict[str, Any] | None:
    """One memory: its catalog entry and its text from Vulcan's memory vault (read only)."""
    record = core.memory_manager.sqlite_repo.get_catalog(uuid)
    if record is None:
        return None
    text = ""
    try:
        vault = core.memory_manager.knowledge_memory.obsidian_vault
        _front, text = vault.read_markdown(record["vault_path"])
    except Exception:
        text = ""
    text = text.strip()
    if len(text) > MEMORY_TEXT_CHARS:
        text = text[:MEMORY_TEXT_CHARS].rstrip() + " [...]"
    return {
        **{k: record.get(k) for k in MEMORY_FIELDS},
        "text": text,
        "metadata": _metadata(record.get("metadata")),
        "relationships": [
            {"relationship": r["relationship"], "target": r["target_uuid"]}
            for r in core.memory_manager.sqlite_repo.get_relationships(uuid)
        ],
    }


def _current_session_id(core: Core) -> str | None:
    session = core.router.session_manager.get_active_session()
    return session.session_id if session is not None else None


def list_conversations(core: Core, query: str = "") -> dict[str, Any]:
    """Saved conversations, newest first (with query: only those with a message containing
    it), and which one the model is in now."""
    return {
        "current": _current_session_id(core),
        "conversations": core.memory_manager.sqlite_repo.list_conversations(
            MAX_CONVERSATIONS, query.strip()[:200]
        ),
    }


def get_conversation(core: Core, session_id: str) -> list[dict[str, Any]]:
    return [
        {
            "user": t["user_message"],
            "assistant": t["assistant_message"],
            "timestamp": t["timestamp"],
        }
        for t in core.memory_manager.sqlite_repo.get_turns(session_id)
    ]


def list_agents() -> list[dict[str, Any]]:
    """The agent personas "delegate:" can hand steps to."""
    return [
        {
            "name": p.name,
            "title": p.title,
            "prompt": p.prompt,
            "capabilities": list(p.capabilities),
        }
        for p in load_personas().values()
    ]


def _resources(workspace: str) -> dict[str, Any]:
    """CPU, RAM and disk figures, or why there are none. Each call is a few cheap reads."""
    disk: dict[str, Any] | None
    try:
        usage = shutil.disk_usage(workspace if os.path.isdir(workspace) else os.getcwd())
        disk = {"total": usage.total, "used": usage.used, "free": usage.free}
    except OSError:
        disk = None
    if psutil is None:
        return {"available": False, "reason": "psutil is not installed", "disk": disk}
    mem = psutil.virtual_memory()
    proc = psutil.Process()
    return {
        "available": True,
        # Since the previous call (the first call after startup reports 0).
        "cpu_percent": psutil.cpu_percent(interval=None),
        "cpu_count": psutil.cpu_count(),
        "ram_total": mem.total,
        "ram_used": mem.total - mem.available,
        "ram_percent": mem.percent,
        "process_rss": proc.memory_info().rss,
        "disk": disk,
    }


def get_system(core: Core) -> dict[str, Any]:
    """What the System Monitor and Settings show: versions, configuration and resources.
    Settings only, never secrets (there is no token or key in it)."""
    config = core.config
    voice = config.voice
    watch = core.folder_watch
    return {
        "version": config.app.version,
        "python": sys.version.split()[0],
        "platform": platform.platform(terse=True),
        "started_at": _STARTED_AT,
        "workspace_dir": os.path.abspath(config.app.workspace_dir),
        "bridge_port": config.bridge.port,
        "model": {
            "name": config.model.default_model,
            "ollama_url": config.model.ollama_url,
            "temperature": config.model.temperature,
            "timeout_seconds": config.model.timeout_seconds,
            "generation_timeout_seconds": config.model.generation_timeout_seconds,
            "thinking_off": config.model.disable_thinking,
        },
        "knowledge_vault": core.knowledge_vault is not None,
        "folder_watch": len(watch.folders) if watch is not None else 0,
        "voice": {
            "stt_model": voice.stt_model,
            "stt_language": voice.stt_language or "auto",
            "stt_partial_model": voice.stt_partial_model,
            "tts_voice": voice.tts_voice,
            "wake_engine": voice.wake_engine,
            "wake_word": voice.wake_word,
            "wake_threshold": voice.wake_threshold,
        },
        "resources": _resources(config.app.workspace_dir),
    }


def hud_router(
    core: Core,
    signed_in: Callable[[Any], bool],
    is_local_origin: Callable[[str | None], bool],
) -> APIRouter:
    router = APIRouter(prefix="/hud")

    def refused(request: Request) -> Response | None:
        if not signed_in(request.cookies):
            return Response(status_code=401)
        if not is_local_origin(request.headers.get("origin")):
            return Response(status_code=403)
        return None

    def _limit(request: Request, default: int, most: int) -> int:
        try:
            value = int(request.query_params.get("limit", default))
        except ValueError:
            value = default
        return max(1, min(value, most))

    @router.get("/life_log", response_model=None)
    async def life_log(request: Request) -> Any:
        if (r := refused(request)) is not None:
            return r
        limit = _limit(request, 200, MAX_LIFE_LOG)
        return {"entries": await asyncio.to_thread(get_life_log, core, limit)}

    @router.get("/memories", response_model=None)
    async def memories(request: Request) -> Any:
        if (r := refused(request)) is not None:
            return r
        return {"memories": await asyncio.to_thread(list_memories, core)}

    @router.get("/memories/{uuid}", response_model=None)
    async def memory(uuid: str, request: Request) -> Any:
        if (r := refused(request)) is not None:
            return r
        found = await asyncio.to_thread(get_memory, core, uuid)
        if found is None:
            return JSONResponse({"error": "No such memory."}, status_code=404)
        return found

    @router.get("/conversations", response_model=None)
    async def conversations(request: Request) -> Any:
        if (r := refused(request)) is not None:
            return r
        query = request.query_params.get("q", "")
        return await asyncio.to_thread(list_conversations, core, query)

    @router.get("/conversations/{session_id}", response_model=None)
    async def conversation(session_id: str, request: Request) -> Any:
        if (r := refused(request)) is not None:
            return r
        return {"turns": await asyncio.to_thread(get_conversation, core, session_id)}

    @router.get("/agents", response_model=None)
    async def agents(request: Request) -> Any:
        if (r := refused(request)) is not None:
            return r
        return {"agents": await asyncio.to_thread(list_agents)}

    @router.get("/system", response_model=None)
    async def system(request: Request) -> Any:
        if (r := refused(request)) is not None:
            return r
        return await asyncio.to_thread(get_system, core)

    @router.get("/lists", response_model=None)
    async def lists(request: Request) -> Any:
        """Shopping, to-do and other lists (vulcan/services/lists.py), read-only."""
        if (r := refused(request)) is not None:
            return r
        if core.lists is None:
            return {"lists": {}}
        return {"lists": await asyncio.to_thread(core.lists.snapshot)}

    @router.get("/system_check", response_model=None)
    async def system_check(request: Request) -> Any:
        """The system check (vulcan/services/system_check.py): read-only, a few seconds."""
        if (r := refused(request)) is not None:
            return r
        config = core.config
        return await asyncio.to_thread(
            run_system_check,
            config.app.workspace_dir,
            config.model.ollama_url,
            config.model.default_model,
        )

    return router
