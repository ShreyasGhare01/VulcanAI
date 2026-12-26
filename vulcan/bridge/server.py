"""Bridge server: HTTP + WebSocket between the browser HUD and the cognitive loop.

Protocol and security rules: docs/architecture/bridge_protocol.md.
"""

import asyncio
import json
import os
import secrets
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import Response

from vulcan.app import Core, save_chat_settings
from vulcan.bridge.hud_routes import hud_router
from vulcan.bridge.settings_routes import settings_router
from vulcan.bridge.voice_routes import voice_router
from vulcan.cognition.context import MemoryContextProvider, VaultKnowledgeProvider
from vulcan.core.event_bus import IEventBus
from vulcan.events import Event
from vulcan.memory.knowledge_vault import COLLECTION_NAME as VAULT_COLLECTION
from vulcan.memory.store import MEMORY_COLLECTION
from vulcan.services.system_check import describe, is_system_check, run_system_check
from vulcan.services.voice import VoiceService
from vulcan.utils.logging import get_logger
from vulcan.utils.privacy import describe_masked, mask_secrets

# The HUD's files are small and local: make the browser check for a newer copy on each load
# (a cheap 304 when unchanged) so an updated HUD is never served stale from cache.
NO_CACHE = {"Cache-Control": "no-cache"}

# The server only ever listens on the loopback interface.
BIND_HOST = "127.0.0.1"
# Host names a local page or client may use. Anything else (e.g. a DNS-rebound attacker
# domain that resolves to 127.0.0.1) is refused.
LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "::1"}
# Starlette's TrustedHostMiddleware matches the Host header without its port.
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
# How many saved exchanges a newly connected client is sent, so the HUD can show the chat
# from before a reload or restart.
HISTORY_TURNS = 50
# What the Claude button includes of the chat: the latest exchanges, each message cut to a
# length that keeps the prompt within what claude.ai will prefill from a link.
HANDOFF_CHAT_TURNS = 6
HANDOFF_CHAT_CHARS = 1200
# How many of the latest Life Log entries the HUD shows.
LIFE_LOG_ENTRIES = 8
# What the HUD can do to a workflow (WebSocket "workflow_action").
WORKFLOW_ACTIONS = ("pause", "resume", "abort", "retry", "skip", "approve", "reject", "claude")
REFLECTION_ACTIONS = ("apply", "dismiss", "remove_note")
# What the HUD can do to a reminder (WebSocket "reminder_action").
REMINDER_ACTIONS = ("cancel", "snooze")
# WebSocket close code for "policy violation" (a forbidden Origin).
WS_POLICY_VIOLATION = 1008

# Access token: only a browser that opened the link Vulcan printed at startup (or a local tool
# that read the token file) gets in. Kept in the workspace so a restart doesn't sign the HUD out.
TOKEN_FILE = "bridge_token"
COOKIE_NAME = "vulcan_token"
COOKIE_MAX_AGE = 30 * 24 * 3600  # Opening the startup link again renews it.

STATIC_DIR = Path(__file__).parent / "static"
LOCKED_PAGE = (
    "<!doctype html><meta charset='utf-8'><title>VULCAN - locked</title>"
    "<body style='background:#0a0506;color:#e0242f;font-family:monospace;padding:3em'>"
    "<h1>VULCAN</h1><p>Locked. Open the link Vulcan printed when it started "
    "(it opens in your browser automatically).</p></body>"
)
_END = object()  # Marks the end of a reply stream.

logger = get_logger("bridge")


def is_local_origin(origin: str | None) -> bool:
    """True when a WebSocket Origin header is absent or names this machine.

    Browsers always send Origin, so a missing one means a local script or tool, not a web
    page. A page served from any other host is refused (DNS-rebinding protection).
    """
    if origin is None:
        return True
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and (parts.hostname or "") in LOCAL_HOSTNAMES


def phone_origin_ok(origin: str | None, phone_host: str) -> bool:
    """True when origin is the HUD opened on the phone through `tailscale serve`: https and
    exactly this computer's Tailscale name (bridge.phone_host). Any port: serve may use 8443."""
    if not phone_host or not origin:
        return False
    try:
        parts = urlsplit(origin)
    except ValueError:
        return False
    return parts.scheme == "https" and (parts.hostname or "") == phone_host


def phone_link(phone_host: str, token: str) -> str:
    """The link that signs the phone in, through `tailscale serve` (https on port 443)."""
    return f"https://{phone_host}/?token={token}"


def qr_svg(text: str) -> str | None:
    """text as a QR code (SVG markup), or None when segno isn't installed."""
    try:
        import segno
    except ImportError:  # pragma: no cover - depends on the environment
        return None
    return str(segno.make(text, error="m").svg_inline(scale=5, dark="#000", light="#fff"))


def load_or_create_token(path: Path) -> str:
    """The bridge's access token, created on first use and kept in the workspace."""
    try:
        token = path.read_text(encoding="utf-8").strip()
        if len(token) >= 32:
            return token
    except FileNotFoundError:
        pass
    token = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    # Owner-only from the moment it exists, where the OS supports it (no effect on Windows,
    # where the workspace folder's own permissions apply).
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token)
    os.replace(tmp, path)
    return token


def startup_url(core: Core, token: str | None = None) -> str:
    """The link that signs a browser in: opening it sets the token cookie."""
    if token is None:
        token = load_or_create_token(Path(core.config.app.workspace_dir) / TOKEN_FILE)
    return f"http://{BIND_HOST}:{core.config.bridge.port}/?token={token}"


class _RevalidatedStaticFiles(StaticFiles):
    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers.update(NO_CACHE)
        return response


def _vector_count(chroma: Any, collection: str) -> int | None:
    """How many items a Chroma collection holds, or None when Chroma isn't available."""
    try:
        col = chroma.get_collection(collection) if chroma.is_available() else None
        return int(col.count()) if col is not None else None
    except Exception:
        return None


def get_status(core: Core) -> dict[str, Any]:
    """Ollama availability, the configured model, the memory work still waiting, what memory
    holds, and the latest Life Log entries (newest first)."""
    repo = core.memory_manager.sqlite_repo
    stats = repo.get_stats()
    chroma = core.memory_manager.knowledge_memory.chroma_service
    summary = repo.get_latest_summary()
    return {
        "ollama_online": core.inference_provider.is_online(),
        "model": core.config.model.default_model,
        "pending_memory": stats["pending"],
        "memories": stats["memories"],
        "saved_turns": stats["turns"],
        "db_bytes": stats["db_bytes"],
        "memory_vectors": _vector_count(chroma, MEMORY_COLLECTION),
        "vault_chunks": (
            _vector_count(chroma, VAULT_COLLECTION) if core.knowledge_vault is not None else None
        ),
        "summary_updated": summary["timestamp"] if summary else None,
        "life_log": [
            {"timestamp": e["timestamp"], "action": e["action"], "result": e["result"]}
            for e in repo.get_life_log(limit=LIFE_LOG_ENTRIES)
        ],
    }


def get_history(core: Core) -> list[dict[str, Any]]:
    """The latest saved exchanges, oldest first."""
    turns = core.memory_manager.get_conversation_memory().get_recent_turns(HISTORY_TURNS)
    return [
        {
            "user": t["user_message"],
            "assistant": t["assistant_message"],
            "timestamp": t["timestamp"],
        }
        for t in turns
    ]


def get_toolbox(core: Core) -> dict[str, Any]:
    """Every skill, its declared permissions and whether it's enabled, plus whether Vulcan may
    run the read-only tools it picks without asking (auto_tools) and whether the conversation
    summary waits for a pause (summary_when_idle)."""
    return {
        "type": "toolbox",
        "skills": core.permissions.list_skills(),
        "auto_tools": core.permissions.auto_tools,
        "summary_when_idle": core.router.summary_when_idle,
    }


def set_chat_settings(core: Core, summary_when_idle: bool) -> dict[str, Any]:
    """Changes the chat settings (saved in the workspace); returns the updated toolbox."""
    core.router.summary_when_idle = summary_when_idle
    save_chat_settings(core.config.app.workspace_dir, {"summary_when_idle": summary_when_idle})
    return get_toolbox(core)


def set_skill_enabled(core: Core, skill: str, enabled: bool) -> dict[str, Any]:
    """Enables or disables a skill (saved across restarts); returns the updated toolbox."""
    core.permissions.set_enabled(skill, enabled)
    state = "enabled" if enabled else "disabled"
    logger.info(f"Skill {skill!r} {state} from the HUD")
    core.life_log.record(
        "toolbox", f"{state.capitalize()} skill {skill}", "ok", f"You {state} '{skill}' in the HUD."
    )
    return get_toolbox(core)


def set_auto_tools(core: Core, enabled: bool) -> dict[str, Any]:
    """Switches "Let Vulcan pick tools" (saved across restarts); returns the updated toolbox."""
    core.permissions.set_auto_tools(enabled)
    state = "on" if enabled else "off"
    logger.info(f"'Let Vulcan pick tools' switched {state} from the HUD")
    core.life_log.record(
        "toolbox",
        f"Switched 'Let Vulcan pick tools' {state}",
        "ok",
        f"You switched 'Let Vulcan pick tools' {state} in the HUD.",
    )
    return get_toolbox(core)


def start_conversation(core: Core) -> str:
    """Starts a new conversation: the model's chat context starts empty, as after a restart.
    Long-term memories, the rolling summary and the saved chats are kept."""
    sessions = core.router.session_manager
    session = sessions.create_session()
    sessions.set_active_session(session.session_id)
    logger.info("New conversation started from the HUD")
    return session.session_id


def _clip(text: str) -> str:
    text = (text or "").strip()
    return (
        text if len(text) <= HANDOFF_CHAT_CHARS else text[:HANDOFF_CHAT_CHARS].rstrip() + " [...]"
    )


def build_claude_handoff(core: Core, text: str, include_chat: bool = False) -> dict[str, Any]:
    """A prompt for the user to paste into claude.ai: the question plus what Vulcan knows that
    bears on it (recalled memories and vault snippets) and, with include_chat, the latest saved
    exchanges of the chat. Makes no model call and sends nothing anywhere; the user sees the
    prompt and decides whether to paste it."""
    memories = MemoryContextProvider(core.memory_manager).provide_context("", user_input=text)
    notes = (
        VaultKnowledgeProvider(core.knowledge_vault).provide_context("", user_input=text)
        if core.knowledge_vault is not None
        else []
    )
    turns = (
        core.memory_manager.get_conversation_memory().get_recent_turns(HANDOFF_CHAT_TURNS)
        if include_chat
        else []
    )
    prompt = text.strip()
    if turns:
        prompt += "\n\n---\nMy conversation so far with my local assistant, Vulcan:\n" + "\n".join(
            f"Me: {_clip(t['user_message'])}\nVulcan: {_clip(t['assistant_message'])}"
            for t in turns
        )
    if memories or notes:
        lines = [str(p.content) for p in memories + notes]
        prompt += "\n\n---\nContext about me from my personal assistant:\n" + "\n".join(
            f"- {line}" for line in lines
        )
    # The leak guard: keys, codes, card numbers and passwords are hidden before the user can
    # copy or open the prompt, since it leaves the computer for claude.ai.
    masked = mask_secrets(prompt)
    return {
        "prompt": masked.text,
        "hidden": describe_masked(masked),
        "memories": len(memories),
        "vault_notes": len(notes),
        "chat_turns": len(turns),
    }


class StopSwitch:
    """The stop key's count. A reply remembers the count it started with; when the count has
    moved on, the user pressed stop and the reply ends where it is."""

    def __init__(self) -> None:
        self.presses = 0

    def press(self) -> None:
        self.presses += 1


def stop_everything(core: Core, switch: StopSwitch) -> dict[str, Any]:
    """The stop key: ends the reply being made, denies every action waiting for approval and
    pauses running workflows (a step already running finishes; resume them in Workflows). A
    question on its way to Claude is cut off.
    The HUDs stop speaking when they get the "stopped" message. Runs no tool, calls no model,
    and is safe to press any number of times."""
    switch.press()
    core.stop_tools()
    return {
        "reply_stopped": core.inference_provider.stop_reply(),
        "approvals_denied": core.approvals.deny_all("stopped"),
        "workflows_paused": core.workflows.pause_running(),
    }


def create_app(
    core: Core,
    shut_down_core: bool = False,
    token: str | None = None,
    voice: VoiceService | None = None,
    restart: Callable[[], None] | None = None,
) -> FastAPI:
    """Builds the bridge app around an already-built core.

    token: the access token. None loads it from (or creates) the workspace's token file.
    voice: the local speech service behind /voice/*. None builds one from the core's config
    (it loads no model until the HUD asks).
    restart: stops the server so its launcher starts Vulcan again (the Settings module's
    Restart button); None when nothing would start it again.

    With shut_down_core, the app shuts the core down (letting memory extraction finish) as
    part of its own shutdown. That must happen there: after a signal-triggered shutdown,
    uvicorn re-raises the signal, and on Windows Ctrl+Break (or SIGTERM elsewhere) then ends
    the process before any code after uvicorn.run() would run.
    """

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        for name, handler in tool_handlers.items():
            events.unsubscribe(name, handler)
        if shut_down_core:
            logger.info("Waiting for background memory work to finish...")
            await asyncio.to_thread(core.shutdown)
            logger.info("Memory work finished.")

    app = FastAPI(
        title="Vulcan Bridge", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    # Phone access (bridge.phone_host): Vulcan still listens on 127.0.0.1 only. `tailscale serve`
    # on this computer forwards the phone's requests here with the Tailscale name as their Host
    # and Origin, so that one name is let in as well. The access token is still needed.
    phone_host = (getattr(core.config.bridge, "phone_host", "") or "").strip().lower()
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS + ([phone_host] if phone_host else [])
    )
    if token is None:
        token = load_or_create_token(Path(core.config.app.workspace_dir) / TOKEN_FILE)
    expected = token.encode()

    def origin_ok(origin: str | None) -> bool:
        return is_local_origin(origin) or phone_origin_ok(origin, phone_host)

    def signed_in(cookies: Any) -> bool:
        return secrets.compare_digest(cookies.get(COOKIE_NAME, "").encode(), expected)

    # Ollama serves one request at a time, so the whole server handles one message at a time,
    # across all connections, in the order they arrive.
    turn_lock = asyncio.Lock()
    stop_switch = StopSwitch()

    # Connected HUDs, so an approval request (raised on a worker thread) reaches every open tab.
    clients: set[_Client] = set()
    loop_holder: dict[str, asyncio.AbstractEventLoop] = {}

    def deliver(message: dict[str, Any]) -> bool:
        """Sends a message to every connected HUD from any thread. False if none is connected,
        in which case an approval request is denied straight away."""
        loop = loop_holder.get("loop")
        targets = [c for c in list(clients) if c.connected]
        if loop is None or loop.is_closed() or not targets:
            return False
        for c in targets:
            asyncio.run_coroutine_threadsafe(c.send(message), loop)
        return True

    core.approvals.set_listener(deliver)
    # "ask claude about this chat" sends what the Claude button prepares.
    core.router.claude_prompt = lambda text: build_claude_handoff(core, text, True)["prompt"]
    # A tool starting and finishing (in chat or a workflow) drives the HUD core's tool state.
    events = core.container.resolve(IEventBus)

    def tool_activity(state: str) -> Callable[[Event], None]:
        def send(event: Event) -> None:
            capability = event.data.get("capability")
            if capability and event.data.get("command", "ExecuteCapability") == "ExecuteCapability":
                deliver({"type": "tool_activity", "capability": capability, "state": state})

        return send

    tool_handlers = {
        "Command.Started": tool_activity("running"),
        "Command.Executed": tool_activity("done"),
        "Capability.ExecutionFailed": tool_activity("failed"),
    }
    for name, handler in tool_handlers.items():
        events.subscribe(name, handler)
    # Every change to a workflow (a step started or finished, a control used) updates the HUD.
    core.workflows.set_listener(
        lambda workflows: deliver({"type": "workflows", "workflows": workflows})
    )
    # Reminders that go off, the morning brief and changes to the list of reminders.
    if core.reminders is not None:
        core.reminders.set_listener(deliver)

    async def stop(source: str) -> dict[str, Any]:
        replying = turn_lock.locked()  # a reply (or a system check) is being made
        result = await asyncio.to_thread(stop_everything, core, stop_switch)
        result["reply_stopped"] = result["reply_stopped"] or replying
        logger.info(f"Stop ({source}): {result}")
        deliver({"type": "stopped", "source": source, **result})
        return result

    @app.post("/stop", response_model=None)
    async def stop_route(request: Request) -> Any:
        """The global stop key (python -m vulcan.stop) and anything else local that holds the
        access token (sent as the cookie). Stopping changes nothing that can't be resumed."""
        if not signed_in(request.cookies):
            return Response(status_code=401)
        if not origin_ok(request.headers.get("origin")):
            return Response(status_code=403)
        source = request.query_params.get("source", "key")[:20]
        return await stop(source)

    @app.get("/", response_model=None)
    async def index(request: Request) -> Response:
        given = request.query_params.get("token")
        if given is not None:
            # The startup link: set the cookie, then drop the token from the address bar.
            if not secrets.compare_digest(given.encode(), expected):
                return HTMLResponse(LOCKED_PAGE, status_code=401, headers=NO_CACHE)
            response = RedirectResponse("/", status_code=303)
            response.set_cookie(
                COOKIE_NAME, token, max_age=COOKIE_MAX_AGE, httponly=True, samesite="strict"
            )
            return response
        if not signed_in(request.cookies):
            return HTMLResponse(LOCKED_PAGE, status_code=401, headers=NO_CACHE)
        return FileResponse(STATIC_DIR / "index.html", headers=NO_CACHE)

    # The HUD's CSS and JS. Same origin as the WebSocket, so the Origin check passes.
    app.mount("/static", _RevalidatedStaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/hud/phone", response_model=None)
    async def phone(request: Request) -> Any:
        """Phone access: the sign-in link and its QR code, for Settings > System. Only to a
        signed-in HUD, which already holds the token."""
        if not signed_in(request.cookies):
            return Response(status_code=401)
        if not origin_ok(request.headers.get("origin")):
            return Response(status_code=403)
        if not phone_host:
            return {"enabled": False, "host": ""}
        link = phone_link(phone_host, token)
        return {"enabled": True, "host": phone_host, "url": link, "qr_svg": qr_svg(link)}

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/status", response_model=None)
    async def status(request: Request) -> dict[str, Any] | Response:
        if not signed_in(request.cookies):
            return Response(status_code=401)
        return await asyncio.to_thread(get_status, core)

    if voice is None:
        voice = VoiceService(core.config.voice, core.config.app.workspace_dir)
    app.include_router(voice_router(voice, signed_in, origin_ok))
    # Read-only data for the HUD's modules (Life Log, memories, conversations, agents, system).
    app.include_router(hud_router(core, signed_in, origin_ok))
    # The Settings module: checked changes, start with Windows, restart.
    app.include_router(settings_router(core, signed_in, origin_ok, restart))

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        origin = websocket.headers.get("origin")
        if not origin_ok(origin):
            logger.warning(f"Refused WebSocket connection from origin {origin!r}")
            await websocket.close(code=WS_POLICY_VIOLATION)
            return
        if not signed_in(websocket.cookies):
            logger.warning("Refused WebSocket connection without a valid token")
            await websocket.close(code=WS_POLICY_VIOLATION)
            return

        await websocket.accept()
        client = _Client(websocket)
        await client.send({"type": "status", **await asyncio.to_thread(get_status, core)})
        await client.send({"type": "history", "turns": await asyncio.to_thread(get_history, core)})
        await client.send(await asyncio.to_thread(get_toolbox, core))
        await client.send({"type": "workflows", "workflows": core.workflows.snapshot()})
        loop_holder["loop"] = asyncio.get_running_loop()
        clients.add(client)
        # The reminders, and any that went off while no HUD was open.
        if core.reminders is not None:
            for reminder_message in await asyncio.to_thread(core.reminders.on_connect):
                await client.send(reminder_message)
        # A reloaded HUD shows requests that are still waiting for an answer.
        for request in core.approvals.pending_requests():
            await client.send({"type": "approval_request", **request})

        # Messages wait here in order; one worker per connection takes them one at a time.
        inbox: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        worker = asyncio.create_task(_process_messages(core, client, inbox, turn_lock, stop_switch))
        try:
            while True:
                raw = await websocket.receive_text()
                message = _parse_message(raw)
                if "error" in message:
                    await client.send({"type": "error", **message["error"]})
                    continue
                if message["type"] == "stop":
                    # Right away, never queued: it has to cut into the reply being made.
                    await stop(message["source"])
                    continue
                if message["type"] == "skill_toggle":
                    # Handled right away, not queued behind replies. Only a client that
                    # passed the Origin check above can get here.
                    try:
                        toolbox = await asyncio.to_thread(
                            set_skill_enabled, core, message["skill"], message["enabled"]
                        )
                    except KeyError as e:
                        await client.send(
                            {"type": "error", "id": message["id"], "message": e.args[0]}
                        )
                        continue
                    await client.send(toolbox)
                    continue
                if message["type"] == "auto_tools":
                    # Like skill_toggle: right away, and only from a client that passed the
                    # Origin check.
                    toolbox = await asyncio.to_thread(set_auto_tools, core, message["enabled"])
                    await client.send(toolbox)
                    continue
                if message["type"] == "chat_settings":
                    settings = await asyncio.to_thread(
                        set_chat_settings, core, message["summary_when_idle"]
                    )
                    await client.send(settings)
                    continue
                if message["type"] == "approval_response":
                    # Handled right away: the action it answers is holding up a reply.
                    resolved = await asyncio.to_thread(
                        core.approvals.resolve, message["request_id"], message["approved"]
                    )
                    if not resolved:
                        await client.send(
                            {
                                "type": "error",
                                "id": message["id"],
                                "message": "That request is no longer waiting for an answer.",
                            }
                        )
                    continue
                if message["type"] == "workflow_action":
                    # Handled right away: steps run on their own thread, not as replies.
                    try:
                        await asyncio.to_thread(
                            core.workflows.control,
                            message["workflow_id"],
                            message["action"],
                            message["step_id"],
                            message["text"],
                        )
                    except ValueError as e:
                        await client.send({"type": "error", "id": message["id"], "message": str(e)})
                    continue
                if message["type"] in ("reflect", "reflection_action"):
                    # No model call, so it isn't queued behind replies.
                    try:
                        if message["type"] == "reflect":
                            report = await asyncio.to_thread(core.reflector.run)
                        else:
                            report = await asyncio.to_thread(
                                core.reflector.act,
                                message["action"],
                                message["proposal_id"],
                                message["persona"],
                                message["note"],
                            )
                    except ValueError as e:
                        await client.send({"type": "error", "id": message["id"], "message": str(e)})
                        continue
                    await client.send({"type": "reflection", "id": message["id"], **report})
                    continue
                if message["type"] == "reminder_action":
                    # No model call, so it isn't queued behind replies.
                    if core.reminders is None:
                        reply = "Reminders aren't available here."
                    else:
                        reply = await asyncio.to_thread(
                            core.reminders.hud_action,
                            message["action"],
                            message["reminder_id"],
                            message["minutes"],
                        )
                    await client.send(
                        {"type": "reminder_result", "id": message["id"], "text": reply}
                    )
                    continue
                if message["type"] == "claude_handoff":
                    # No model call, so it isn't queued behind replies.
                    handoff = await asyncio.to_thread(
                        build_claude_handoff, core, message["text"], message["include_chat"]
                    )
                    await client.send({"type": "claude_handoff", "id": message["id"], **handoff})
                    continue
                await inbox.put(message)
        except WebSocketDisconnect:
            client.connected = False
        finally:
            clients.discard(client)
            # Messages already received are still answered, so memory sees them; the replies
            # just have nowhere to go.
            await inbox.put(None)
            await worker

    return app


class _Client:
    """A WebSocket that turns into a no-op once the client has gone."""

    def __init__(self, websocket: WebSocket) -> None:
        self.websocket = websocket
        self.connected = True

    async def send(self, payload: dict[str, Any]) -> None:
        if not self.connected:
            return
        try:
            await self.websocket.send_json(payload)
        except Exception:
            # The client disconnected; keep going so the turn and its memory work complete.
            self.connected = False


def _parse_message(raw: str) -> dict[str, Any]:
    """Validates a client message. Returns it, or {"error": {...}} describing the problem."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {"error": {"id": None, "message": "Message is not valid JSON."}}
    if not isinstance(data, dict):
        return {"error": {"id": None, "message": "Message must be a JSON object."}}
    msg_id = data.get("id")
    if data.get("type") == "skill_toggle":
        skill = data.get("skill")
        enabled = data.get("enabled")
        if not isinstance(skill, str) or not isinstance(enabled, bool):
            return {
                "error": {
                    "id": msg_id,
                    "message": "skill_toggle needs a 'skill' name and a boolean 'enabled'.",
                }
            }
        return {"type": "skill_toggle", "id": msg_id, "skill": skill, "enabled": enabled}
    if data.get("type") == "auto_tools":
        enabled = data.get("enabled")
        if not isinstance(enabled, bool):
            return {"error": {"id": msg_id, "message": "auto_tools needs a boolean 'enabled'."}}
        return {"type": "auto_tools", "id": msg_id, "enabled": enabled}
    if data.get("type") == "chat_settings":
        when_idle = data.get("summary_when_idle")
        if not isinstance(when_idle, bool):
            return {
                "error": {
                    "id": msg_id,
                    "message": "chat_settings needs a boolean 'summary_when_idle'.",
                }
            }
        return {"type": "chat_settings", "id": msg_id, "summary_when_idle": when_idle}
    if data.get("type") == "approval_response":
        request_id = data.get("request_id")
        approved = data.get("approved")
        if not isinstance(request_id, str) or not isinstance(approved, bool):
            return {
                "error": {
                    "id": msg_id,
                    "message": "approval_response needs a 'request_id' and a boolean 'approved'.",
                }
            }
        return {
            "type": "approval_response",
            "id": msg_id,
            "request_id": request_id,
            "approved": approved,
        }
    if data.get("type") == "workflow_action":
        workflow_id = data.get("workflow_id")
        action = data.get("action")
        step_id = data.get("step_id")
        text = data.get("text")
        if (
            not isinstance(workflow_id, str)
            or action not in WORKFLOW_ACTIONS
            or not (step_id is None or isinstance(step_id, str))
            or not (text is None or isinstance(text, str))
        ):
            return {
                "error": {
                    "id": msg_id,
                    "message": "workflow_action needs a 'workflow_id', an 'action' ("
                    + ", ".join(WORKFLOW_ACTIONS)
                    + ") and, to act on a step, a 'step_id' (approve may add 'text').",
                }
            }
        return {
            "type": "workflow_action",
            "id": msg_id,
            "workflow_id": workflow_id,
            "action": action,
            "step_id": step_id,
            "text": text,
        }
    if data.get("type") == "reflect":
        return {"type": "reflect", "id": msg_id}
    if data.get("type") == "reflection_action":
        fields = {k: data.get(k) for k in ("proposal_id", "persona", "note")}
        if data.get("action") not in REFLECTION_ACTIONS or not all(
            v is None or isinstance(v, str) for v in fields.values()
        ):
            return {
                "error": {
                    "id": msg_id,
                    "message": "reflection_action needs an 'action' ("
                    + ", ".join(REFLECTION_ACTIONS)
                    + ") and a 'proposal_id', or for remove_note a 'persona' and a 'note'.",
                }
            }
        return {"type": "reflection_action", "id": msg_id, "action": data["action"], **fields}
    if data.get("type") == "reminder_action":
        rid = data.get("reminder_id")
        minutes = data.get("minutes")
        if (
            data.get("action") not in REMINDER_ACTIONS
            or not isinstance(rid, int)
            or isinstance(rid, bool)
            or not (
                minutes is None
                or (
                    isinstance(minutes, (int, float))
                    and not isinstance(minutes, bool)
                    and 0 < minutes <= 24 * 60
                )
            )
        ):
            return {
                "error": {
                    "id": msg_id,
                    "message": "reminder_action needs an 'action' ("
                    + ", ".join(REMINDER_ACTIONS)
                    + "), a numeric 'reminder_id' and, to snooze, 'minutes' (1 to 1440).",
                }
            }
        return {
            "type": "reminder_action",
            "id": msg_id,
            "action": data["action"],
            "reminder_id": rid,
            "minutes": minutes,
        }
    if data.get("type") == "new_conversation":
        return {"type": "new_conversation", "id": msg_id}
    if data.get("type") == "stop":
        source = data.get("source", "hud")
        if not isinstance(source, str):
            source = "hud"
        return {"type": "stop", "id": msg_id, "source": source[:20]}
    msg_type = data.get("type")
    if msg_type not in ("user_message", "claude_handoff"):
        return {"error": {"id": msg_id, "message": f"Unknown message type: {msg_type!r}."}}
    text = data.get("text")
    if not isinstance(text, str) or not text.strip():
        return {"error": {"id": msg_id, "message": f"{msg_type} needs a non-empty 'text'."}}
    if msg_type == "claude_handoff":
        include_chat = data.get("include_chat", False)
        if not isinstance(include_chat, bool):
            return {"error": {"id": msg_id, "message": "'include_chat' must be true or false."}}
        return {"type": msg_type, "id": msg_id, "text": text, "include_chat": include_chat}
    return {"type": msg_type, "id": msg_id, "text": text}


async def _process_messages(
    core: Core,
    client: _Client,
    inbox: "asyncio.Queue[dict[str, Any] | None]",
    turn_lock: asyncio.Lock,
    stop_switch: StopSwitch | None = None,
) -> None:
    switch = stop_switch or StopSwitch()
    while (message := await inbox.get()) is not None:
        async with turn_lock:
            if message["type"] == "new_conversation":
                await client.send(
                    {
                        "type": "conversation_started",
                        "id": message["id"],
                        "session_id": await asyncio.to_thread(start_conversation, core),
                    }
                )
                continue
            await _reply(core, client, message["id"], message["text"], switch)


def _last_turn_metric(core: Core, name: str) -> int | None:
    """A count (e.g. memory_hits) for the turn that just finished. Turns run one at a time, so
    the session's last turn is the one this reply belongs to."""
    session = core.router.session_manager.get_active_session()
    if session is None or not session.turns:
        return None
    value = session.turns[-1].metrics.get(name)
    return value if isinstance(value, int) else None


async def _system_check_reply(core: Core, client: _Client, msg_id: Any) -> None:
    """ "System check": runs the check and answers with it, without the model (a few seconds).
    Not part of the conversation the model sees, and nothing from it goes to memory."""
    await client.send({"type": "reply_status", "id": msg_id, "text": "Running the system check"})
    start = time.perf_counter()
    config = core.config
    report = await asyncio.to_thread(
        run_system_check,
        config.app.workspace_dir,
        config.model.ollama_url,
        config.model.default_model,
    )
    await client.send({"type": "token", "id": msg_id, "text": describe(report)})
    await client.send({"type": "system_check", "id": msg_id, "report": report})
    total_ms = round((time.perf_counter() - start) * 1000.0, 1)
    await client.send(
        {
            "type": "reply_end",
            "id": msg_id,
            "metrics": {"time_to_first_token_ms": total_ms, "total_ms": total_ms},
        }
    )


async def _reply(
    core: Core, client: _Client, msg_id: Any, text: str, switch: StopSwitch | None = None
) -> None:
    """Streams one reply. The stream is read to the end, even if the client is gone, so the
    turn is recorded and memory extraction runs on the complete reply. The one exception is
    the stop key: then the reply ends where it is (kept in the chat, no memories from it)."""
    switch = switch or StopSwitch()
    presses = switch.presses
    await client.send({"type": "reply_start", "id": msg_id})
    if is_system_check(text):
        await _system_check_reply(core, client, msg_id)
        return
    core.inference_provider.begin_reply()
    # Background work the model is still on: the reply waits a few seconds for it to stop.
    waiting_on = core.router.waiting_on()
    if waiting_on:
        await client.send({"type": "reply_status", "id": msg_id, "text": waiting_on})
    start = time.perf_counter()
    first_token_ms: float | None = None

    stream = core.router.process_input_stream(text)
    stopped = False
    try:
        while True:
            if switch.presses != presses:
                # Stopped before or between chunks (stop_reply() ends one that's streaming).
                stopped = True
                await asyncio.to_thread(stream.close)
                break
            # Each step of the stream blocks on Ollama, so it runs off the event loop.
            chunk = await asyncio.to_thread(next, stream, _END)
            if chunk is _END:
                stopped = switch.presses != presses
                break
            if first_token_ms is None:
                first_token_ms = (time.perf_counter() - start) * 1000.0
            await client.send({"type": "token", "id": msg_id, "text": chunk})
    except Exception as e:
        logger.error(f"Reply {msg_id!r} failed: {e}")
        await client.send({"type": "error", "id": msg_id, "message": str(e)})
        return

    await client.send(
        {
            "type": "reply_end",
            "id": msg_id,
            "metrics": {
                "time_to_first_token_ms": (
                    round(first_token_ms, 1) if first_token_ms is not None else None
                ),
                "total_ms": round((time.perf_counter() - start) * 1000.0, 1),
                "memory_hits": _last_turn_metric(core, "memory_hits"),
                "vault_notes": _last_turn_metric(core, "vault_notes"),
            },
            **({"stopped": True} if stopped else {}),
        }
    )
