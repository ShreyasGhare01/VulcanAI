"""Starts Vulcan's server for the desktop app, or finds the one already running.

The server runs as its own process (`python -m vulcan.server --desktop`), from the code on disk
after the update check, with its output in <workspace>/server.log. It stops by itself, the
normal way (memories saved first), when the app closes its input, and also when the app dies.
"""

import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import IO
from urllib.parse import urlsplit

from vulcan.bridge.server import BIND_HOST, TOKEN_FILE, load_or_create_token
from vulcan.config import REPO_DIR, load_config
from vulcan.server import LOG_FILE

STOP_TIMEOUT = 60  # seconds for the server to save memories and stop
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

    def start(self) -> None:
        """Starts the server (no-op when one is already running on the port)."""
        if self.running():
            return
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

    def wait_ready(self, timeout: float = 180) -> bool:
        """Waits for the server to answer; False if it stopped or took too long."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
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
        """Stops the server this app started; leaves one it found running alone."""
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
