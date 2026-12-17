"""Starts Vulcan's server for the desktop app, or finds the one already running.

Ollama: when it isn't running as the app opens, the app starts it (`ollama serve`, output in
<workspace>/ollama.log) and stops it again on close. Either way, closing the app unloads the
models Ollama has in memory, so nothing keeps holding RAM. An Ollama that runs as a system
service (Linux) or was already running stays running, idle, since it isn't the app's to stop.

The server runs as its own process (`python -m vulcan.server --desktop`), from the code on disk
after the update check, with its output in <workspace>/server.log. It stops by itself, the
normal way (memories saved first), when the app closes its input, and also when the app dies.
"""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any
from urllib.parse import urlsplit

from vulcan.bridge.server import BIND_HOST, TOKEN_FILE, load_or_create_token
from vulcan.config import REPO_DIR, load_config
from vulcan.server import LOG_FILE

STOP_TIMEOUT = 60  # seconds for the server to save memories and stop
OLLAMA_START_TIMEOUT = 20
OLLAMA_LOG = "ollama.log"
LOCAL_HOSTS = ("127.0.0.1", "localhost")


def is_local_url(url: str) -> bool:
    """True for Vulcan's own pages (any port: the port can be changed in Settings). Everything
    else opens in your normal browser, and only Vulcan's pages get the microphone."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "http" and (parts.hostname or "") in LOCAL_HOSTS


class Backend:
    def __init__(self) -> None:
        config = load_config()
        self.port = config.bridge.port
        self.ollama_url = config.model.ollama_url.rstrip("/")
        self.ollama: subprocess.Popen[bytes] | None = None  # an Ollama this app started
        self.workspace = Path(config.app.workspace_dir)
        self.log_path = self.workspace / LOG_FILE
        self.process: subprocess.Popen[bytes] | None = None
        self._log: IO[bytes] | None = None

    @property
    def base(self) -> str:
        return f"http://{BIND_HOST}:{self.port}"

    def hud_url(self) -> str:
        """The HUD's sign-in link (sets the cookie, then the HUD drops the token from view)."""
        return f"{self.base}/?token={load_or_create_token(self.workspace / TOKEN_FILE)}"

    def running(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.base}/health", timeout=1) as response:
                return bool(json.load(response).get("status") == "ok")
        except Exception:
            return False

    def _ollama_get(self, path: str) -> Any:
        with urllib.request.urlopen(f"{self.ollama_url}{path}", timeout=2) as response:
            return json.load(response)

    def ollama_running(self) -> bool:
        try:
            self._ollama_get("/api/version")
            return True
        except Exception:
            return False

    def start_ollama(self) -> None:
        """Starts `ollama serve` when Ollama isn't running and is installed."""
        exe = shutil.which("ollama")
        if exe is None or self.ollama_running():
            return
        host = urlsplit(self.ollama_url).netloc
        self.workspace.mkdir(parents=True, exist_ok=True)
        with open(self.workspace / OLLAMA_LOG, "ab") as log:
            self.ollama = subprocess.Popen(
                [exe, "serve"],
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=dict(os.environ, OLLAMA_HOST=host) if host else None,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        end = time.monotonic() + OLLAMA_START_TIMEOUT
        while time.monotonic() < end and self.ollama.poll() is None:
            if self.ollama_running():
                return
            time.sleep(0.5)

    def unload_models(self) -> list[str]:
        """Asks Ollama to drop every model it holds in memory (keep_alive 0)."""
        try:
            loaded = self._ollama_get("/api/ps")
            names = [m["name"] for m in loaded.get("models", [])]
        except Exception:
            return []
        for name in names:
            body = json.dumps({"model": name, "keep_alive": 0}).encode()
            request = urllib.request.Request(
                f"{self.ollama_url}/api/generate",
                data=body,
                headers={"Content-Type": "application/json"},
            )
            try:
                urllib.request.urlopen(request, timeout=15).close()
            except Exception:
                pass
        return names

    def stop_ollama(self) -> None:
        """Stops the Ollama this app started (an Ollama that was already running is left)."""
        process = self.ollama
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    def start(self) -> None:
        """Starts the server (no-op when one is already running on the port)."""
        if self.running():
            return
        self.start_ollama()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self._log = open(self.log_path, "ab")  # noqa: SIM115
        self.process = subprocess.Popen(
            [sys.executable, "-m", "vulcan.server", "--desktop"],
            cwd=REPO_DIR,
            stdin=subprocess.PIPE,
            stdout=self._log,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def exited(self) -> bool:
        """True when the server this app started has stopped."""
        return self.process is not None and self.process.poll() is not None

    def wait_ready(
        self, timeout: float = 180, cancelled: Callable[[], bool] = lambda: False
    ) -> bool:
        """Waits for the server to answer; False if it stopped, took too long or the app is
        closing (cancelled)."""
        end = time.monotonic() + timeout
        while time.monotonic() < end and not cancelled():
            if self.running():
                return True
            if self.exited():
                return False
            time.sleep(0.5)
        return False

    def log_tail(self, lines: int = 12) -> str:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return "\n".join(text.splitlines()[-lines:])

    def stop(self) -> None:
        """Stops the server this app started, then unloads the models and stops the Ollama it
        started. A Vulcan it found running is left alone, model and all."""
        process = self.process
        if process is None:
            return
        if process.poll() is None:
            try:
                assert process.stdin is not None
                process.stdin.close()  # The server's signal to stop.
                process.wait(timeout=STOP_TIMEOUT)
            except (OSError, subprocess.TimeoutExpired):
                process.kill()
                process.wait()
        if self._log is not None:
            self._log.close()
        self.unload_models()
        self.stop_ollama()
