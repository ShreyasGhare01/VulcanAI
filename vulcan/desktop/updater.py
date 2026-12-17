"""Brings this checkout up to date with GitHub before the desktop app starts Vulcan.

Only safe updates are made: a fast-forward of the branch you're on from the branch it tracks.
Nothing happens when you have uncommitted changes to tracked files, when the branch has
commits GitHub doesn't, or when GitHub can't be reached; the app then starts the code you have.
Dependencies are reinstalled (`pip install -e .`, with the extras you already use) only when
pyproject.toml changed, since a pip install is slow and heavy on the disk.

Standard library only: it runs before any of Vulcan's own code is imported.
"""

import importlib.util
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# The checkout this code runs from.
REPO = Path(__file__).resolve().parents[2]
FETCH_TIMEOUT = 45  # seconds
PIP_TIMEOUT = 20 * 60
# Optional extras of pyproject.toml, kept when reinstalling if their module is installed.
EXTRAS = {"voice": "faster_whisper", "tray": "pystray", "dev": "pytest"}


@dataclass
class UpdateResult:
    updated: bool  # New code was pulled: the app starts itself again to run it.
    message: str  # One line for the splash screen.
    reinstall_failed: bool = False


class _GitError(Exception):
    pass


# No console window popping up on Windows, no git password prompt.
NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _env() -> dict[str, str]:
    return dict(os.environ, GIT_TERMINAL_PROMPT="0")


def _git(repo: Path, *args: str, timeout: float = 30) -> str:
    try:
        done = subprocess.run(
            ["git", *args],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_env(),
            creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _GitError(str(exc)) from exc
    if done.returncode != 0:
        raise _GitError(done.stderr.strip() or f"git {args[0]} failed")
    return str(done.stdout).strip()


def installed_extras() -> list[str]:
    return [name for name, module in EXTRAS.items() if importlib.util.find_spec(module)]


def reinstall(repo: Path, extras: list[str]) -> bool:
    target = f".[{','.join(extras)}]" if extras else "."
    try:
        done = subprocess.run(
            [sys.executable, "-m", "pip", "install", "-e", target],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=PIP_TIMEOUT,
            env=_env(),
            creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return bool(done.returncode == 0)


def update(
    repo: Path = REPO,
    status: Callable[[str], None] = lambda _: None,
    install: Callable[[Path, list[str]], bool] | None = None,
) -> UpdateResult:
    """Pulls new commits if it safely can. status: called with progress lines."""
    if shutil.which("git") is None:
        return UpdateResult(False, "Git isn't installed, so updates are skipped.")
    if not (repo / ".git").exists():
        return UpdateResult(False, "Not a git checkout, so updates are skipped.")
    try:
        branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        try:
            upstream = _git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
        except _GitError:
            return UpdateResult(False, f"Branch {branch} doesn't track GitHub, no update.")
        if _git(repo, "status", "--porcelain", "--untracked-files=no"):
            return UpdateResult(False, "You have local changes, so the update was skipped.")
        status("Checking GitHub for updates…")
        remote = upstream.split("/", 1)[0]
        try:
            _git(repo, "fetch", "--quiet", remote, timeout=FETCH_TIMEOUT)
        except _GitError:
            return UpdateResult(False, "Couldn't reach GitHub. Starting the version you have.")
        behind = int(_git(repo, "rev-list", "--count", "HEAD..@{u}"))
        if behind == 0:
            return UpdateResult(False, "Vulcan is up to date.")
        if int(_git(repo, "rev-list", "--count", "@{u}..HEAD")):
            return UpdateResult(False, f"{branch} has commits GitHub doesn't, no update.")
        old = _git(repo, "rev-parse", "HEAD")
        status(f"Downloading {behind} update{'s' if behind != 1 else ''}…")
        _git(repo, "merge", "--ff-only", "--quiet", "@{u}")
        new = _git(repo, "rev-parse", "--short", "HEAD")
        changed = _git(repo, "diff", "--name-only", old, "HEAD", "--", "pyproject.toml")
    except _GitError as exc:
        return UpdateResult(False, f"Update skipped: {exc.args[0].splitlines()[0]}")
    except ValueError:
        return UpdateResult(False, "Update skipped: git gave an unexpected answer.")
    message = f"Updated to {new}."
    if changed:
        status("Installing new dependencies (this can take a few minutes)…")
        if not (install or reinstall)(repo, installed_extras()):
            return UpdateResult(
                True,
                f"Updated to {new}, but reinstalling failed: run pip install -e . in the Vulcan folder.",
                reinstall_failed=True,
            )
        message = f"Updated to {new} and reinstalled."
    return UpdateResult(True, message)
