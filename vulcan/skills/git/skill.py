"""Git skill: read-only status, log and branches for repositories the user listed.

Only folders named in VULCAN_GIT_REPOS can be looked at. Commands are fixed (no user-supplied
git arguments), run without a shell, with prompts, pagers and the fsmonitor hook turned off.
"""

import os
import subprocess
from pathlib import Path
from typing import Any

from vulcan.agents.framework import ISkill, ITool, SkillContext

MAX_CHARS = 4000
TIMEOUT_SECONDS = 15

# capability -> the git arguments it runs
COMMANDS: dict[str, list[str]] = {
    "git.status": ["status", "--short", "--branch"],
    "git.log": ["log", "--oneline", "--decorate", "-n", "15"],
    "git.branches": ["branch", "-vv"],
}


def parse_repos(setting: str) -> dict[str, Path]:
    """Repository name (its folder name) -> path, from the VULCAN_GIT_REPOS setting."""
    repos: dict[str, Path] = {}
    for raw in setting.split(os.pathsep):
        if raw.strip():
            path = Path(raw.strip()).expanduser().resolve()
            repos.setdefault(path.name.lower(), path)
    return repos


class GitTool(ITool):
    def __init__(self, capability: str, repos: dict[str, Path]) -> None:
        self.capability = capability
        self.repos = repos

    @property
    def name(self) -> str:
        return self.capability

    @property
    def description(self) -> str:
        return f"Shows `git {' '.join(COMMANDS[self.capability][:1])}` for a listed repository."

    @property
    def parameters(self) -> dict[str, Any] | None:
        names = ", ".join(sorted(self.repos)) or "none listed"
        return {
            "type": "object",
            "properties": {
                "repo": {
                    "type": "string",
                    "description": f"Repository folder name ({names}). Optional if only one.",
                }
            },
        }

    def _pick(self, wanted: str) -> Path | str:
        """The repository's path, or a message saying why there isn't one."""
        if not self.repos:
            return "No repositories are set up. List them in VULCAN_GIT_REPOS and restart Vulcan."
        names = ", ".join(sorted(self.repos))
        if not wanted:
            if len(self.repos) == 1:
                return next(iter(self.repos.values()))
            return f"Which repository? Add its name: {names}."
        path = self.repos.get(wanted.lower())
        return path if path is not None else f"'{wanted}' isn't a listed repository ({names})."

    def execute(self, arguments: dict[str, Any]) -> Any:
        repo = self._pick(str(arguments.get("repo", "")).strip())
        if isinstance(repo, str):
            return repo
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
        command = [
            "git",
            "-C",
            str(repo),
            "-c",
            "core.fsmonitor=false",
            "-c",
            "color.ui=false",
            "--no-pager",
            *COMMANDS[self.capability],
        ]
        try:
            done = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=TIMEOUT_SECONDS,
                env=env,
                stdin=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            return "git isn't installed or isn't on PATH."
        except subprocess.TimeoutExpired:
            return f"git took longer than {TIMEOUT_SECONDS} s, so it was stopped."
        output = (done.stdout or done.stderr).strip() or "(nothing to show)"
        if len(output) > MAX_CHARS:
            output = output[:MAX_CHARS] + "\n[... truncated]"
        return f"{repo.name}:\n{output}"


class GitSkill(ISkill):
    def __init__(self, repos_setting: str) -> None:
        self.repos = parse_repos(repos_setting)

    @property
    def name(self) -> str:
        return "git"

    @property
    def tools(self) -> list[ITool]:
        return [GitTool(capability, self.repos) for capability in COMMANDS]


def create_skill(context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return GitSkill(context.config.git.repos)
