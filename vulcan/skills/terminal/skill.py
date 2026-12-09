"""Terminal skill: runs one shell command in Vulcan's workspace folder, after the user approves it.

Its permission (shell.exec) is consequential, so each command waits for the user's Approve in
the HUD, which shows the exact command. The command runs in the system shell (cmd.exe on
Windows, /bin/sh elsewhere) with no input, and is stopped, with everything it started, after
TIMEOUT_SECONDS.
"""

import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from vulcan.agents.framework import ISkill, ITool, SkillContext

MAX_CHARS = 4000
MAX_COMMAND_CHARS = 2000
TIMEOUT_SECONDS = 60


def _stop_tree(process: subprocess.Popen[str]) -> None:
    """Stops the process and anything it started."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.kill()


class RunCommandTool(ITool):
    def __init__(self, workspace_dir: str, timeout_seconds: float = TIMEOUT_SECONDS) -> None:
        self.cwd = Path(workspace_dir).expanduser().resolve()
        self.timeout_seconds = timeout_seconds

    @property
    def name(self) -> str:
        return "shell.run"

    @property
    def description(self) -> str:
        return "Runs a shell command in Vulcan's workspace folder."

    @property
    def parameters(self) -> dict[str, Any] | None:
        return {
            "type": "object",
            "properties": {"command": {"type": "string", "description": "The command to run."}},
            "required": ["command"],
        }

    def execute(self, arguments: dict[str, Any]) -> Any:
        command = str(arguments.get("command", "")).strip()
        if not command:
            return "Error: no command given."
        if len(command) > MAX_COMMAND_CHARS:
            return f"Refused: the command is longer than {MAX_COMMAND_CHARS} characters."
        self.cwd.mkdir(parents=True, exist_ok=True)
        extra: dict[str, Any] = (
            {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            if sys.platform == "win32"
            else {"start_new_session": True}
        )
        try:
            process = subprocess.Popen(
                command,
                shell=True,
                cwd=self.cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                **extra,
            )
        except OSError as e:
            return f"Couldn't start the command: {e}"
        try:
            output, _ = process.communicate(timeout=self.timeout_seconds)
        except subprocess.TimeoutExpired:
            _stop_tree(process)
            output, _ = process.communicate()
            output = (output or "") + f"\n[stopped after {self.timeout_seconds:g} s]"
        output = (output or "").strip() or "(no output)"
        if len(output) > MAX_CHARS:
            output = output[:MAX_CHARS] + "\n[... truncated]"
        return f"exit code {process.returncode}\n{output}"


class TerminalSkill(ISkill):
    def __init__(self, workspace_dir: str) -> None:
        self.workspace_dir = workspace_dir

    @property
    def name(self) -> str:
        return "terminal"

    @property
    def tools(self) -> list[ITool]:
        return [RunCommandTool(self.workspace_dir)]


def create_skill(context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return TerminalSkill(context.config.app.workspace_dir)
