"""The HUD's Settings module: read and change Vulcan's settings, start with Windows, restart.

Every value is checked here before it's saved (vulcan/config/settings.py), and again at the
next start. Settings marked live apply at once; the rest apply when Vulcan restarts, which the
HUD can ask for (POST /hud/restart) when Vulcan was started with `python -m vulcan.server`.
Same protection as the other /hud routes: loopback only, the access cookie and a local Origin;
changes must also be sent as JSON.
"""

import asyncio
import os
import sys
import threading
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

from vulcan.app import Core
from vulcan.config import load_config
from vulcan.config.settings import (
    BY_KEY,
    SETTINGS,
    get_value,
    read_saved,
    set_value,
    settings_path,
    validate,
    write_saved,
)
from vulcan.services import home_assistant
from vulcan.utils.logging import get_logger

logger = get_logger("settings")


def _apply_live(core: Core, key: str, value: Any) -> None:
    """Puts a live setting into the running Vulcan."""
    set_value(core.config, key, value)  # voice settings are read from here on each use
    if key == "model.temperature":
        core.router.temperature = value
    elif key == "model.keep_alive" and hasattr(core.inference_provider, "keep_alive"):
        core.inference_provider.keep_alive = value
    elif key == "approvals.timeout_seconds":
        core.approvals.timeout_seconds = float(value)


def _shown(kind: str, value: Any) -> Any:
    """Folder lists as lists (they're kept as one string, separated by os.pathsep)."""
    if kind == "paths":
        return [p for p in str(value or "").split(os.pathsep) if p]
    return value


def _env_value(key: str) -> str | None:
    return os.environ.get(BY_KEY[key].env)


def describe(core: Core, restart_available: bool) -> dict[str, Any]:
    """Every setting with its value now, at the next start, where that comes from, and what
    it can be."""
    saved = read_saved(settings_path(core.config))
    base = load_config(saved_settings=False)  # environment variables and defaults
    upcoming = load_config()  # what the next start will use
    items = []
    for s in SETTINGS:
        value = get_value(upcoming, s.key)
        running = get_value(core.config, s.key)
        env = _env_value(s.key)
        items.append(
            {
                "key": s.key,
                "group": s.group,
                "label": s.label,
                "help": s.help,
                "kind": s.kind,
                "live": s.live,
                "choices": [{"value": v, "label": label} for v, label in s.choices],
                "min": s.minimum,
                "max": s.maximum,
                "optional": s.optional,
                "value": _shown(s.kind, value),
                "running": _shown(s.kind, running),
                "base": _shown(s.kind, get_value(base, s.key)),
                "source": "hud" if s.key in saved else ("env" if env is not None else "default"),
                "env": s.env,
                "env_set": env is not None,
                "pending": not s.live and value != running,
                "problem": upcoming.settings_problems.get(s.key),
            }
        )
    return {
        "settings": items,
        "file": str(settings_path(core.config)),
        "restart_available": restart_available,
        "restart_pending": any(i["pending"] for i in items),
        "next_port": upcoming.bridge.port,
    }


def save_changes(core: Core, changes: dict[str, Any], dry_run: bool) -> dict[str, str]:
    """Checks changes ({key: value}, None = back to the environment or default) and, unless
    dry_run, saves them and applies the live ones. Returns the problems by key ({} = saved)."""
    path = settings_path(core.config)
    saved = read_saved(path)
    candidate = load_config(saved_settings=False)
    merged = {k: v for k, v in saved.items() if k not in changes}
    merged.update({k: v for k, v in changes.items() if v is not None})
    coerced, problems = validate(candidate, merged, set(changes))
    # Problems with values saved earlier (and not changed now) are reported on load, not here.
    problems = {k: v for k, v in problems.items() if k in changes}
    if problems or dry_run:
        return problems
    keep = {k: coerced[k] for k in merged if k in coerced}
    write_saved(path, keep)
    labels = []
    for key in changes:
        setting = BY_KEY[key]
        labels.append(setting.label)
        if setting.live:
            _apply_live(core, key, get_value(candidate, key))
    logger.info(f"Settings changed from the HUD: {', '.join(changes)}")
    core.life_log.record(
        "settings",
        "Changed settings",
        "ok",
        f"You changed {', '.join(labels)} in the HUD.",
        metadata={"keys": sorted(changes)},
    )
    return {}


# --- Home Assistant (vulcan/services/home_assistant.py) ---
# The token never comes back out: GET only says whether one is set and where from.


def home_state(core: Core) -> dict[str, Any]:
    _token, source = home_assistant.load_token(core.config.app.workspace_dir)
    return {"url": core.config.home.url, "token_set": bool(source), "token_source": source}


def set_home_token(core: Core, token: str | None) -> dict[str, Any]:
    home_assistant.save_token(core.config.app.workspace_dir, token)
    what = "Saved" if token is not None else "Removed"
    logger.info(f"{what} the Home Assistant token from the HUD")
    core.life_log.record(
        "settings",
        f"{what} the Home Assistant token",
        "ok",
        f"You {what.lower()} the Home Assistant access token in the HUD.",
    )
    return home_state(core)


def test_home(core: Core) -> dict[str, Any]:
    """Connects and lists what Vulcan can switch (read only, nothing is changed)."""
    try:
        home = home_assistant.connect(core.config)
    except home_assistant.HomeAssistantError as e:
        return {"ok": False, "error": str(e)}
    try:
        info = home.info()
        entities = home.entities()
        areas = home.areas()
    except home_assistant.HomeAssistantError as e:
        return {"ok": False, "error": str(e)}
    finally:
        home.close()
    return {
        "ok": True,
        **info,
        "areas": [a.name for a in areas],
        "devices": [
            {
                "name": e.name,
                "entity_id": e.entity_id,
                "domain": e.domain,
                "state": e.state,
                "secure": e.domain in home_assistant.SECURE_DOMAINS,
            }
            for e in sorted(entities, key=lambda e: (e.domain, e.name.lower()))
        ][:300],
    }


# --- start with Windows (vulcan/startup.py) ---


def startup_state() -> dict[str, Any]:
    if sys.platform != "win32" or not os.environ.get("APPDATA"):
        return {"supported": False, "installed": False}
    from vulcan.startup import SCRIPT_NAME, startup_folder

    return {"supported": True, "installed": (startup_folder() / SCRIPT_NAME).exists()}


def set_startup(core: Core, enabled: bool) -> dict[str, Any]:
    from vulcan.startup import install, remove, startup_folder

    if enabled:
        install(startup_folder())
    else:
        remove(startup_folder())
    state = "on" if enabled else "off"
    core.life_log.record(
        "settings",
        f"Switched start with Windows {state}",
        "ok",
        f"You switched 'Start with Windows' {state} in the HUD.",
    )
    return startup_state()


def settings_router(
    core: Core,
    signed_in: Callable[[Any], bool],
    is_local_origin: Callable[[str | None], bool],
    restart: Callable[[], None] | None,
) -> APIRouter:
    """restart: stops the server so the launcher starts Vulcan again; None when nothing would
    start it again (the HUD then tells the user to restart Vulcan themselves)."""
    router = APIRouter(prefix="/hud")

    def refused(request: Request, change: bool = False) -> Response | None:
        if not signed_in(request.cookies):
            return Response(status_code=401)
        if not is_local_origin(request.headers.get("origin")):
            return Response(status_code=403)
        if change and not request.headers.get("content-type", "").startswith("application/json"):
            return Response(status_code=415)
        return None

    async def body(request: Request) -> dict[str, Any] | None:
        try:
            data = await request.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    @router.get("/settings", response_model=None)
    async def get_settings(request: Request) -> Any:
        if (r := refused(request)) is not None:
            return r
        return await asyncio.to_thread(describe, core, restart is not None)

    @router.post("/settings", response_model=None)
    async def post_settings(request: Request) -> Any:
        if (r := refused(request, change=True)) is not None:
            return r
        data = await body(request)
        changes = data.get("changes") if data else None
        if (
            not isinstance(changes, dict)
            or not changes
            or any(k not in BY_KEY for k in changes)
            or not isinstance(data.get("dry_run", False), bool)  # type: ignore[union-attr]
        ):
            return JSONResponse(
                {"error": "Send {'changes': {setting: value or null}, 'dry_run': bool}."},
                status_code=400,
            )
        dry_run = bool(data.get("dry_run", False))  # type: ignore[union-attr]
        problems = await asyncio.to_thread(save_changes, core, changes, dry_run)
        if problems:
            return JSONResponse({"errors": problems}, status_code=422)
        if dry_run:
            return {"ok": True}
        return await asyncio.to_thread(describe, core, restart is not None)

    @router.get("/models", response_model=None)
    async def models(request: Request) -> Any:
        if (r := refused(request)) is not None:
            return r

        def names() -> list[str]:
            try:
                return sorted(m.name for m in core.inference_provider.get_installed_models())
            except Exception:
                return []

        return {"models": await asyncio.to_thread(names)}

    @router.get("/startup", response_model=None)
    async def get_startup(request: Request) -> Any:
        if (r := refused(request)) is not None:
            return r
        return await asyncio.to_thread(startup_state)

    @router.post("/startup", response_model=None)
    async def post_startup(request: Request) -> Any:
        if (r := refused(request, change=True)) is not None:
            return r
        data = await body(request)
        enabled = data.get("enabled") if data else None
        if not isinstance(enabled, bool):
            return JSONResponse({"error": "Send {'enabled': bool}."}, status_code=400)
        if not (await asyncio.to_thread(startup_state))["supported"]:
            return JSONResponse({"error": "Only on Windows."}, status_code=409)
        return await asyncio.to_thread(set_startup, core, enabled)

    @router.get("/home", response_model=None)
    async def get_home(request: Request) -> Any:
        if (r := refused(request)) is not None:
            return r
        return home_state(core)

    @router.post("/home/token", response_model=None)
    async def post_home_token(request: Request) -> Any:
        if (r := refused(request, change=True)) is not None:
            return r
        data = await body(request)
        if data is None or "token" not in data:
            return JSONResponse({"error": "Send {'token': text or null}."}, status_code=400)
        token = data["token"]
        if token is not None:
            if not isinstance(token, str):
                return JSONResponse({"error": "The token must be text."}, status_code=400)
            try:
                token = home_assistant.check_token(token)
            except ValueError as e:
                return JSONResponse({"errors": {"token": str(e)}}, status_code=422)
        return await asyncio.to_thread(set_home_token, core, token)

    @router.post("/home/test", response_model=None)
    async def post_home_test(request: Request) -> Any:
        if (r := refused(request, change=True)) is not None:
            return r
        return await asyncio.to_thread(test_home, core)

    @router.post("/restart", response_model=None)
    async def post_restart(request: Request) -> Any:
        if (r := refused(request, change=True)) is not None:
            return r
        if restart is None:
            return JSONResponse(
                {"error": "Restart Vulcan yourself: it wasn't started by python -m vulcan.server."},
                status_code=409,
            )
        core.life_log.record("settings", "Restarted Vulcan", "ok", "You restarted Vulcan.")
        logger.info("Restart asked for from the HUD")
        # After this response has gone out.
        threading.Timer(0.3, restart).start()
        port = (await asyncio.to_thread(load_config)).bridge.port
        return {"restarting": True, "port": port}

    return router
