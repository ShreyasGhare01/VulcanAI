"""Filesystem skill: reads text files inside Vulcan's workspace folder."""

from pathlib import Path
from typing import Any

from vulcan.agents.framework import ISkill, ITool, SkillContext

# A reply is shown in the chat and saved to the transcript, so keep it to a readable size.
MAX_CHARS = 4000


def resolve_in_workspace(root: Path, path: str) -> Path | None:
    """The file's real path if it's inside root, otherwise None.

    Relative paths are taken from root. ".." and symlinks are resolved first, so neither can
    lead outside it.
    """
    target = (root / Path(path).expanduser()).resolve()
    return target if target.is_relative_to(root) else None


class ReadFileTool(ITool):
    def __init__(self, workspace_dir: str) -> None:
        self.root = Path(workspace_dir).expanduser().resolve()

    @property
    def name(self) -> str:
        return "filesystem.read"

    @property
    def description(self) -> str:
        return "Reads a text file inside Vulcan's workspace folder."

    @property
    def parameters(self) -> dict[str, Any] | None:
        return {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File path inside the workspace."}
            },
            "required": ["path"],
        }

    def resolve(self, path: str) -> Path | None:
        """The file's real path if it's inside the workspace, otherwise None."""
        return resolve_in_workspace(self.root, path)

    def execute(self, arguments: dict[str, Any]) -> Any:
        path = str(arguments.get("path", "")).strip().strip("\"'")
        if not path:
            return "Error: no file path given."
        target = self.resolve(path)
        if target is None:
            return f"Refused: '{path}' is outside the workspace ({self.root})."
        try:
            with open(target, encoding="utf-8", errors="replace") as f:
                text = f.read(MAX_CHARS + 1)
        except Exception as e:
            return f"Error reading file {path}: {e}"
        if len(text) > MAX_CHARS:
            text = text[:MAX_CHARS] + "\n[... truncated]"
        return text


class FilesystemSkill(ISkill):
    def __init__(self, workspace_dir: str) -> None:
        self.workspace_dir = workspace_dir

    @property
    def name(self) -> str:
        return "filesystem"

    @property
    def tools(self) -> list[ITool]:
        return [ReadFileTool(self.workspace_dir)]


def create_skill(context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return FilesystemSkill(context.config.app.workspace_dir)
