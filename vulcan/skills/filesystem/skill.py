"""Filesystem skill: reads text files inside Vulcan's workspace folder, finds files by pattern
and lists the headings of Markdown files (all read-only)."""

import re
from pathlib import Path
from typing import Any

from vulcan.agents.framework import ISkill, ITool, SkillContext

# A reply is shown in the chat and saved to the transcript, so keep it to a readable size.
MAX_CHARS = 4000


def resolve_in_workspace(root: Path, path: str) -> Path | None:
    """The file's real path if it's inside root, otherwise None.

    Relative paths are taken from root. ".." and symlinks are resolved first, so neither can
    lead outside it.

    An absolute path must already point inside root before anything touches the disk, so a
    network path (\\\\host\\share) is refused without Windows connecting to it (which would
    send the user's credentials to that host).
    """
    given = Path(path).expanduser()
    if path.startswith(("\\\\", "//")) or (given.anchor and not given.is_relative_to(root)):
        return None
    target = (root / given).resolve()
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


# How many paths filesystem.find lists, and how many files filesystem.headings reads.
MAX_FILES = 200
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def _relative(root: Path, target: Path) -> str:
    return target.relative_to(root).as_posix()


def find_in_workspace(root: Path, pattern: str) -> list[Path]:
    """Files under root matching a glob pattern ("*.md", "notes/**/*.txt"), sorted. A pattern
    with no folder part matches at any depth. Nothing outside root is returned."""
    pattern = pattern.strip().strip("\"'").replace("\\", "/")
    if not pattern or Path(pattern).anchor or ".." in Path(pattern).parts:
        return []
    if "/" not in pattern:
        pattern = "**/" + pattern
    found = []
    for target in root.glob(pattern):
        real = target.resolve()
        if target.is_file() and real.is_relative_to(root):
            found.append(target)
    return sorted(found)


class FindFilesTool(ITool):
    def __init__(self, workspace_dir: str) -> None:
        self.root = Path(workspace_dir).expanduser().resolve()

    @property
    def name(self) -> str:
        return "filesystem.find"

    @property
    def description(self) -> str:
        return (
            "Lists the files in Vulcan's workspace folder that match a pattern such as *.md, "
            "one path per line."
        )

    @property
    def parameters(self) -> dict[str, Any] | None:
        return {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Glob pattern, e.g. *.md or notes/*.txt.",
                }
            },
            "required": ["pattern"],
        }

    def execute(self, arguments: dict[str, Any]) -> Any:
        pattern = str(arguments.get("pattern", ""))
        if not pattern.strip():
            return "Error: no pattern given."
        found = find_in_workspace(self.root, pattern)
        if not found:
            return f"No files match '{pattern.strip()}'."
        lines = [_relative(self.root, f) for f in found[:MAX_FILES]]
        if len(found) > MAX_FILES:
            lines.append(f"[... {len(found) - MAX_FILES} more]")
        return "\n".join(lines)


class HeadingsTool(ITool):
    def __init__(self, workspace_dir: str) -> None:
        self.root = Path(workspace_dir).expanduser().resolve()

    @property
    def name(self) -> str:
        return "filesystem.headings"

    @property
    def description(self) -> str:
        return (
            "Lists the Markdown headings of files in Vulcan's workspace folder, file by file. "
            "Takes paths or patterns, one per line (e.g. the output of filesystem_find)."
        )

    @property
    def parameters(self) -> dict[str, Any] | None:
        return {
            "type": "object",
            "properties": {
                "paths": {
                    "type": "string",
                    "description": "File paths or glob patterns, one per line.",
                }
            },
            "required": ["paths"],
        }

    def _files(self, paths: str) -> list[Path]:
        files: list[Path] = []
        for line in paths.splitlines():
            line = line.strip().strip("\"'")
            if not line or line.startswith("[..."):
                continue
            if any(c in line for c in "*?["):
                matches = find_in_workspace(self.root, line)
            else:
                target = resolve_in_workspace(self.root, line)
                matches = [target] if target is not None and target.is_file() else []
            files += [m for m in matches if m not in files]
        return files[:MAX_FILES]

    def execute(self, arguments: dict[str, Any]) -> Any:
        files = self._files(str(arguments.get("paths", "")))
        if not files:
            return "Error: no matching files in the workspace."
        out: list[str] = []
        for f in files:
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                out.append(f"{_relative(self.root, f)}: couldn't read it ({e})")
                continue
            heads = []
            in_code = False
            for line in text.splitlines():
                if line.lstrip().startswith("```"):
                    in_code = not in_code
                    continue
                m = None if in_code else HEADING.match(line)
                if m:
                    heads.append("  " * (len(m.group(1)) - 1) + "- " + m.group(2))
            out.append(_relative(self.root, f) + ":")
            out += heads or ["  (no headings)"]
        text = "\n".join(out)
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
        return [
            ReadFileTool(self.workspace_dir),
            FindFilesTool(self.workspace_dir),
            HeadingsTool(self.workspace_dir),
        ]


def create_skill(context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return FilesystemSkill(context.config.app.workspace_dir)
