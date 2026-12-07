"""File writer skill: creates or appends to text files inside Vulcan's workspace folder.

It never overwrites or deletes. Its permission (filesystem.write) is consequential, so every
write waits for the user's approval in the HUD (vulcan/core/approvals.py).
"""

from pathlib import Path
from typing import Any

from vulcan.agents.framework import ISkill, ITool, SkillContext
from vulcan.skills.filesystem.skill import resolve_in_workspace

# Largest text one write may add.
MAX_WRITE_CHARS = 20_000


class WriteFileTool(ITool):
    """protected: Vulcan's own files and folders in the workspace, which it must not write."""

    def __init__(self, workspace_dir: str, protected: list[str] | None = None) -> None:
        self.root = Path(workspace_dir).expanduser().resolve()
        self.protected = [Path(p).expanduser().resolve() for p in protected or []]

    @property
    def name(self) -> str:
        return "filesystem.write"

    @property
    def description(self) -> str:
        return "Creates or appends to a text file inside Vulcan's workspace folder."

    @property
    def parameters(self) -> dict[str, Any] | None:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path inside the workspace."},
                "text": {"type": "string", "description": "The text to write."},
                "mode": {
                    "type": "string",
                    "enum": ["create", "append"],
                    "description": "create makes a new file; append adds to an existing one.",
                },
            },
            "required": ["path", "text", "mode"],
        }

    def _is_protected(self, target: Path) -> bool:
        return any(target == p or target.is_relative_to(p) for p in self.protected)

    def execute(self, arguments: dict[str, Any]) -> Any:
        path = str(arguments.get("path", "")).strip().strip("\"'")
        text = str(arguments.get("text", ""))
        mode = arguments.get("mode", "create")
        if not path:
            return "Error: no file path given."
        if mode not in ("create", "append"):
            return f"Error: unknown write mode {mode!r}."
        if not text.strip():
            return "Error: nothing to write."
        if len(text) > MAX_WRITE_CHARS:
            return f"Refused: that's {len(text)} characters; the limit is {MAX_WRITE_CHARS}."
        target = resolve_in_workspace(self.root, path)
        if target is None or target == self.root:
            return f"Refused: '{path}' is outside the workspace ({self.root})."
        if self._is_protected(target):
            return f"Refused: '{path}' is one of Vulcan's own files."
        if target.is_dir():
            return f"Refused: '{path}' is a folder."
        if mode == "create" and target.exists():
            return f"Refused: '{path}' already exists. Use 'append to file' to add to it."

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if mode == "create":
                with open(target, "x", encoding="utf-8") as f:
                    f.write(text if text.endswith("\n") else text + "\n")
                return f"Created {path} ({len(text)} characters)."
            with open(target, "a", encoding="utf-8") as f:
                f.write(text if text.endswith("\n") else text + "\n")
            return f"Appended {len(text)} characters to {path}."
        except Exception as e:
            return f"Error writing {path}: {e}"


class FileWriterSkill(ISkill):
    def __init__(self, workspace_dir: str, protected: list[str] | None = None) -> None:
        self.workspace_dir = workspace_dir
        self.protected = protected

    @property
    def name(self) -> str:
        return "filewriter"

    @property
    def tools(self) -> list[ITool]:
        return [WriteFileTool(self.workspace_dir, self.protected)]


def create_skill(context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return FileWriterSkill(context.config.app.workspace_dir, protected=context.protected_files)
