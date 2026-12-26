"""Claude skill: asks Claude one question after the user approves the exact text.

It runs Claude Code's script mode (`claude -p`), which the user installed and signed in to
themselves, so a question draws on their own Claude plan and there is no API bill. Vulcan never
sees, asks for or stores that sign-in.

- Its permission (claude.ask) is consequential: every question waits for Approve in the HUD,
  which shows the text that will be sent. The model is never offered the tool.
- Script mode uses an API key whenever it finds one, and that is billed. So the variables that
  select a key or a cloud provider are removed, and `claude auth status` must then report a
  Claude plan, or nothing is sent.
- Claude gets text only: no tools, no MCP servers, no settings, skills or memory files, an empty
  folder to run in, and the conversation isn't saved. (Not `--bare`: it ignores the plan.)
- Even with no tools, Claude Code attaches the file behind an "@/path" in the text, which the
  pop-up wouldn't show (a note or the chat could hold one). `--restricted` limits that to the
  empty folder, and CLAUDE_CODE_DISABLE_ATTACHMENTS turns it off; each works without the other.
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from vulcan.agents.framework import ISkill, ITool, SkillContext
from vulcan.utils.privacy import mask, mask_secrets

TIMEOUT_SECONDS = 300
STATUS_TIMEOUT_SECONDS = 30
MAX_ERROR_CHARS = 300

# Variables that would send the question to another account or address than the user's plan.
BILLED_ENV_PREFIXES = ("ANTHROPIC_", "CLAUDE_CODE_USE_")
# What `claude auth status` calls a Claude plan: /login, or a token from `claude setup-token`.
PLAN_SIGN_INS = ("claude.ai", "oauth_token")

SYSTEM_PROMPT = (
    "You answer questions passed on by Vulcan, a personal assistant on the user's computer. "
    "You have no tools and can't ask anything back, so give your best complete answer and say "
    "what you assumed. Your answer is shown as plain text and may be read aloud: no Markdown "
    "headings, tables or bold. Be as brief as the question allows."
)
ARGUMENTS = (
    "-p",
    "--output-format",
    "json",
    "--tools",
    "",
    "--restricted",
    "--strict-mcp-config",
    "--setting-sources",
    "",
    "--disable-slash-commands",
    "--no-session-persistence",
    "--system-prompt",
    SYSTEM_PROMPT,
)
BY_HAND = "To send it yourself, use the Claude button and then Send to Claude."


class ClaudeUnavailable(Exception):
    """Claude couldn't answer; the message says why, for the reply."""


def find_claude() -> str | None:
    """The Claude Code program, or None. Its installer's own folder is checked too: a program
    started from the desktop often doesn't have it on PATH."""
    found = shutil.which("claude")
    if found:
        return found
    name = "claude.exe" if sys.platform == "win32" else "claude"
    path = Path.home() / ".local" / "bin" / name
    return str(path) if path.is_file() else None


def plan_environment() -> dict[str, str]:
    """This process's environment without anything that would bill an API account."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(BILLED_ENV_PREFIXES)}
    env["CLAUDE_CODE_DISABLE_ATTACHMENTS"] = "1"
    env["CLAUDE_CODE_MAX_RETRIES"] = "2"  # Say so soon when Claude can't be reached.
    return env


def _stop_tree(process: subprocess.Popen[str]) -> None:
    """Stops the process and anything it started."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, check=False
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.kill()


class AskClaudeTool(ITool):
    def __init__(self, timeout_seconds: float = TIMEOUT_SECONDS) -> None:
        self.timeout_seconds = timeout_seconds
        self._process: subprocess.Popen[str] | None = None
        self._stopped = False

    @property
    def name(self) -> str:
        return "claude.ask"

    @property
    def description(self) -> str:
        return "Sends a question to Claude on the user's own plan and returns the answer."

    # No `parameters`: only the user's own words ask Claude, never the local model or a plan.

    def stop(self) -> None:
        self._stopped = True
        process = self._process
        if process is not None:
            _stop_tree(process)

    def execute(self, arguments: dict[str, Any]) -> Any:
        self._stopped = False
        # The leak guard ran before the pop-up; it runs again here so no caller can skip it.
        prompt = mask_secrets(str(arguments.get("prompt", "")).strip()).text
        if not prompt:
            raise ClaudeUnavailable("There's no question to send.")
        program = find_claude()
        if program is None:
            raise ClaudeUnavailable(
                "Claude Code isn't installed on this computer, so nothing was sent. Install it "
                f"and sign in with your Claude plan (see the manual). {BY_HAND}"
            )
        env = plan_environment()
        with tempfile.TemporaryDirectory(prefix="vulcan-claude-") as empty:
            self._check_plan(program, env, empty)
            stdout, stderr = self._run([program, *ARGUMENTS], prompt, env, empty)
        return f"Claude says:\n\n{self._answer(stdout, stderr)}"

    def _check_plan(self, program: str, env: dict[str, str], cwd: str) -> None:
        """Raises unless Claude Code would use the user's Claude plan."""
        stdout, _ = self._run([program, "auth", "status"], "", env, cwd, STATUS_TIMEOUT_SECONDS)
        try:
            status = json.loads(stdout)
        except ValueError:
            status = None
        if not isinstance(status, dict):
            raise ClaudeUnavailable(
                "Claude Code didn't say how it's signed in, so nothing was sent. Updating it "
                f"(claude update) may help. {BY_HAND}"
            )
        method = status.get("authMethod")
        if not status.get("loggedIn") or method == "none":
            raise ClaudeUnavailable(
                "Claude Code isn't signed in, so nothing was sent. Run claude in a terminal and "
                f"sign in with your Claude plan. {BY_HAND}"
            )
        on_plan = method in PLAN_SIGN_INS and status.get("apiProvider") == "firstParty"
        if not on_plan or (method == "claude.ai" and not status.get("subscriptionType")):
            raise ClaudeUnavailable(
                "Claude Code isn't using a Claude plan here (it would bill an API account), so "
                f"nothing was sent. Run claude and use /login to pick your plan. {BY_HAND}"
            )

    def _run(
        self,
        command: list[str],
        text: str,
        env: dict[str, str],
        cwd: str,
        timeout: float | None = None,
    ) -> tuple[str, str]:
        extra: dict[str, Any] = {"start_new_session": True}
        if sys.platform == "win32":
            extra = {"creationflags": subprocess.CREATE_NO_WINDOW}
        try:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                **extra,
            )
        except OSError as e:
            raise ClaudeUnavailable(f"Claude Code couldn't be started: {e}. {BY_HAND}") from e
        self._process = process
        limit = timeout or self.timeout_seconds
        try:
            if self._stopped:  # Stop was pressed just before it started.
                _stop_tree(process)
            stdout, stderr = process.communicate(text, timeout=limit)
        except subprocess.TimeoutExpired as e:
            _stop_tree(process)
            process.communicate()
            raise ClaudeUnavailable(
                f"Claude didn't answer within {limit:g} seconds, so I stopped it. {BY_HAND}"
            ) from e
        finally:
            self._process = None
        if self._stopped:
            raise ClaudeUnavailable("You stopped it.")
        return stdout, stderr

    @staticmethod
    def _answer(stdout: str, stderr: str) -> str:
        """Claude's answer. A failure (such as a reached limit) also comes as a result, marked
        is_error."""
        try:
            result = json.loads(stdout)
        except ValueError:
            result = None
        if not isinstance(result, dict):
            why = stderr.strip() or "it gave no answer"
        elif result.get("is_error") or not str(result.get("result") or "").strip():
            why = str(result.get("result") or "").strip() or "the answer was empty"
        else:
            return str(result["result"]).strip()
        raise ClaudeUnavailable(f"Claude couldn't answer: {mask(why)[:MAX_ERROR_CHARS]}. {BY_HAND}")


class ClaudeSkill(ISkill):
    @property
    def name(self) -> str:
        return "claude"

    @property
    def tools(self) -> list[ITool]:
        return [AskClaudeTool()]


def create_skill(_context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return ClaudeSkill()
