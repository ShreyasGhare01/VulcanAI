"""Clipboard skill: Vulcan explains, summarises or translates the text you last copied.

Only when you ask ("explain my clipboard", "summarize my clipboard: in two lines"): the model is
never offered this tool. Its permission is clipboard.read, a read-only one, so once the skill is
switched on in the toolbox it runs without a pop-up. It only reads the clipboard's text, never
changes it. Passwords, keys, codes and card numbers are hidden before the model sees the text,
and the text is used for that one reply only: it isn't kept in the chat history or long-term
memory. Nothing leaves the computer.

How the text is read:
- Linux, Wayland: `wl-paste` (sudo apt install wl-clipboard)
- Linux, X11: `xclip` or `xsel` (sudo apt install xclip)
- Windows: PowerShell's Get-Clipboard
"""

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from typing import Any

from vulcan.agents.framework import ISkill, ITool, SkillContext
from vulcan.core.models import AskModel
from vulcan.utils.privacy import describe_masked, mask_secrets, untrusted

# Same budget as the screen skill: every 1,000 characters is about 5 s on a CPU.
MAX_TEXT_CHARS = 3000
MAX_ANSWER_TOKENS = 300
MAX_QUESTION_CHARS = 500
TIMEOUT_SECONDS = 5
DEFAULT_QUESTION = "Explain this briefly."


class ClipboardError(Exception):
    """The clipboard couldn't be read; the message says what to do."""


def _commands() -> list[list[str]]:
    """The programs to try, in order, for this desktop."""
    if sys.platform == "win32":
        return [["powershell", "-NoProfile", "-NonInteractive", "-Command", "Get-Clipboard -Raw"]]
    commands = []
    if os.environ.get("WAYLAND_DISPLAY"):
        commands.append(["wl-paste", "--no-newline", "--type", "text"])
    commands += [
        ["xclip", "-selection", "clipboard", "-out"],
        ["xsel", "--clipboard", "--output"],
    ]
    return commands


def read_clipboard() -> str:
    tried = []
    for command in _commands():
        if shutil.which(command[0]) is None:
            tried.append(command[0])
            continue
        try:
            done = subprocess.run(
                command, capture_output=True, timeout=TIMEOUT_SECONDS, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ClipboardError(f"{command[0]} didn't answer: {e}") from e
        if done.returncode == 0:
            return done.stdout.decode("utf-8", errors="replace")
        # wl-paste exits 1 with "No selection" / "No suitable type" when there's no text.
        message = done.stderr.decode("utf-8", errors="replace").strip()
        if "no selection" in message.lower() or "no suitable type" in message.lower():
            return ""
        raise ClipboardError(f"{command[0]} failed: {message or done.returncode}")
    if sys.platform == "win32":
        raise ClipboardError("PowerShell wasn't found.")
    package = "wl-clipboard" if os.environ.get("WAYLAND_DISPLAY") else "xclip"
    raise ClipboardError(
        f"No clipboard program found (tried {', '.join(tried)}). "
        f"Install one with: sudo apt install {package}"
    )


def build_prompt(text: str, question: str) -> str:
    truncated = len(text) > MAX_TEXT_CHARS
    shown = text[:MAX_TEXT_CHARS] + ("\n[... the rest was cut off]" if truncated else "")
    return (
        "Here is the text I copied to my clipboard.\n"
        f"{untrusted('clipboard', shown)}\n\n"
        f"{question}\n"
        "Answer from that text in a few short sentences (under 100 words), plain text, unless I "
        "asked for something longer, such as a translation."
    )


class ReadClipboardTool(ITool):
    """reader returns the clipboard's text; tests pass a fake. parameters stays None, so the
    model is never offered this tool."""

    def __init__(self, reader: Callable[[], str] | None = None) -> None:
        self.reader = reader or read_clipboard

    @property
    def name(self) -> str:
        return "clipboard.read"

    @property
    def description(self) -> str:
        return "Reads the text on the clipboard so Vulcan can explain it."

    def execute(self, arguments: dict[str, Any]) -> Any:
        question = " ".join(str(arguments.get("question") or "").split()) or DEFAULT_QUESTION
        if len(question) > MAX_QUESTION_CHARS:
            return f"Refused: the question is longer than {MAX_QUESTION_CHARS} characters."
        try:
            text = self.reader()
        except ClipboardError as e:
            return f"Couldn't read the clipboard: {e}"
        except Exception as e:  # Don't crash the turn on an unexpected desktop error.
            return f"Couldn't read the clipboard: {type(e).__name__}: {e}"
        text = text.strip()
        if not text:
            return "The clipboard has no text in it. Copy some text first, then ask again."
        masked = mask_secrets(text)
        hidden = describe_masked(masked)
        summary = f"Read the clipboard ({len(text)} characters of text)."
        if hidden:
            summary = summary[:-2] + f"; {hidden})."
        return AskModel(
            prompt=build_prompt(masked.text, question),
            summary=summary,
            max_tokens=MAX_ANSWER_TOKENS if "translat" not in question.lower() else None,
        )


class ClipboardSkill(ISkill):
    def __init__(self, reader: Callable[[], str] | None = None) -> None:
        self.reader = reader

    @property
    def name(self) -> str:
        return "clipboard"

    @property
    def tools(self) -> list[ITool]:
        return [ReadClipboardTool(self.reader)]


def create_skill(_context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return ClipboardSkill()
