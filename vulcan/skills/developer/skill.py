"""Developer skill (ROADMAP Phase 7): agents build a new skill in a sandbox copy of Vulcan.

The sandbox is a fresh clone of the repository this code runs from, made inside the workflow's
own folder in Vulcan's workspace (<workspace>/agents/<workflow id>/repo), on a branch of its
own. The repository Vulcan runs from, and its main branch, are never written. Agents may only
add new files under vulcan/skills/<name>/ and tests/test_<name>.py. Checks (ruff, black, mypy,
pytest, and Vulcan's own skill loader) run inside the clone; commits stay in the clone; nothing
is pushed or merged: the pull request is a text file and a branch the user fetches themselves.

Its permission (dev.exec) is consequential, so every step waits for the user's Approve, including
the checks, which run code an agent wrote.
"""

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, override

from vulcan.agents.framework import ISkill, ITool, SkillContext

# The checkout this code runs from (vulcan/skills/developer/skill.py -> the repository root).
SOURCE_REPO = Path(__file__).resolve().parents[3]
CLONE_DIR = "repo"
PR_FILE = "PULL_REQUEST.md"
# Only where agents may write: new skills and their tests.
ALLOWED_PATH = re.compile(
    r"vulcan/skills/[a-z][a-z0-9_]*/[A-Za-z0-9_.-]+|tests/test_[a-z0-9_]+\.py"
)
FILE_HEADER = re.compile(r"^=== *(\S+?) *===[ \t]*$", re.MULTILINE)
FENCE = re.compile(r"^```[A-Za-z]*\n(.*?)\n?```\s*$", re.DOTALL)
GIT_TIMEOUT = 120
CHECK_TIMEOUT = 300
SECTION_CHARS = 900
ANSI = re.compile(r"\x1b\[[0-9;]*m")
AUTHOR = ["-c", "user.name=Vulcan", "-c", "user.email=vulcan@localhost"]

# What the Coder is told about writing a skill (the output of dev.sandbox).
GUIDE = '''How a Vulcan skill is built. Copy this shape exactly; change names and behavior.

=== vulcan/skills/echo/manifest.json ===
{
  "manifest_version": 1,
  "name": "echo",
  "version": "0.1.0",
  "author": "Vulcan Agents",
  "description": "Repeats text back. Say \\"echo <text>\\".",
  "required_permissions": ["echo.read"],
  "dependencies": [],
  "exposed_capabilities": ["echo.say"],
  "minimum_vulcan_version": "0.1.0",
  "entry_point": "skill:create_skill"
}
=== vulcan/skills/echo/__init__.py ===
=== vulcan/skills/echo/skill.py ===
"""Echo skill: repeats text back."""

from typing import Any

from vulcan.agents.framework import ISkill, ITool, SkillContext


class EchoTool(ITool):
    @property
    def name(self) -> str:
        return "echo.say"

    @property
    def description(self) -> str:
        return "Repeats the given text."

    @property
    def parameters(self) -> dict[str, Any] | None:
        return {
            "type": "object",
            "properties": {"text": {"type": "string", "description": "What to repeat."}},
            "required": ["text"],
        }

    def execute(self, arguments: dict[str, Any]) -> Any:
        text = str(arguments.get("text", "")).strip()
        if not text:
            return "Error: no text given."
        return text


class EchoSkill(ISkill):
    @property
    def name(self) -> str:
        return "echo"

    @property
    def tools(self) -> list[ITool]:
        return [EchoTool()]


def create_skill(_context: SkillContext) -> ISkill:
    return EchoSkill()
=== tests/test_echo.py ===
from vulcan.skills.echo.skill import EchoTool


def test_echo_repeats_text() -> None:
    assert EchoTool().execute({"text": "hi"}) == "hi"


def test_echo_needs_text() -> None:
    assert EchoTool().execute({}).startswith("Error")

Rules: the folder name, manifest "name" and the skill's name match. Every tool name is listed
in "exposed_capabilities" and looks like "<area>.<action>". A skill that only reads or computes
declares "<area>.read"; anything that writes, runs or sends needs another permission (asked
each time). Report bad input as a string starting "Error:"; never raise. Use only Python's
standard library and vulcan.agents.framework: no network, no paid APIs, no model calls, no
model names. Type-annotate everything (mypy), lines at most 100 characters (ruff, black).'''

# Vulcan's own loader builds the new skills, so a broken manifest or entry point fails a check.
LOAD_CHECK = """
import sys
from vulcan.agents.framework import SkillContext
from vulcan.agents.plugins import build_skills
from vulcan.config import VulcanConfig
from vulcan.core.registry import CapabilityRegistry
from vulcan.core.skills_loader import SkillLoader
names = set(sys.argv[1:])
manifests = [m for m in SkillLoader(CapabilityRegistry()).discover_and_register_all()
             if m.name in names]
built = {s.name for s in build_skills(manifests, SkillContext(VulcanConfig()), "vulcan.skills")}
for name in sorted(names):
    print(f"{name}: loads" if name in built else f"{name}: Vulcan couldn't load this skill")
sys.exit(0 if built == names else 1)
"""


def _run(
    args: list[str], cwd: Path, timeout: float, env: dict[str, str] | None = None
) -> tuple[int, str]:
    """Runs a program without a shell. Returns (exit code, output)."""
    try:
        done = subprocess.run(
            args,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 1, f"stopped after {timeout:g} s"
    except OSError as e:
        return 1, f"couldn't start {args[0]}: {e}"
    # Logs (stderr) first, so a tool's own result lines end the output.
    # Only line breaks are trimmed: git status lines start with a meaningful space.
    return done.returncode, (done.stderr + "\n" + done.stdout).strip("\r\n")


def _git(clone: Path, *args: str) -> tuple[int, str]:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    return _run(["git", "-c", "core.fsmonitor=false", *args], clone, GIT_TIMEOUT, env)


def _problem(path: str, tracked: set[str]) -> str | None:
    """Why an agent may not write this path, or None. Only new files in a new skill folder, or a
    new test file. Compared case-insensitively, since Windows treats Skill.py as skill.py."""
    if not ALLOWED_PATH.fullmatch(path) or ".." in path.split("/"):
        return f"{path}: only vulcan/skills/<new skill>/... and tests/test_<name>.py"
    folded = path.casefold()
    if folded in tracked:
        return f"{path}: already exists in Vulcan; only new files are allowed"
    parts = folded.split("/")
    if parts[0] == "vulcan" and any(t.startswith("/".join(parts[:3]) + "/") for t in tracked):
        return f"{path}: vulcan/skills/{parts[2]} is an existing skill; write a new one"
    return None


def _tracked(clone: Path) -> set[str]:
    """The repository's own files, case-folded."""
    return {p.casefold() for p in _git(clone, "ls-files")[1].splitlines() if p.strip()}


def parse_files(text: str) -> dict[str, str]:
    """The files in an agent's answer: each starts with a "=== <path> ===" line."""
    headers = list(FILE_HEADER.finditer(text))
    files: dict[str, str] = {}
    for i, header in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        # Small models sometimes add a bare "===" line; it's never part of a file.
        lines = text[header.end() : end].split("\n")
        body = "\n".join(line for line in lines if line.strip() != "===").strip("\n")
        fenced = FENCE.match(body.strip())
        if fenced:
            body = fenced.group(1)
        files[header.group(1).replace("\\", "/")] = body.rstrip() + "\n" if body.strip() else ""
    return files


class _DevTool(ITool):
    """A step of "develop:", working on one workflow's sandbox."""

    capability = ""
    summary = ""

    def __init__(self, workspace_dir: str) -> None:
        self.root = (Path(workspace_dir).expanduser().resolve() / "agents").resolve()

    @property
    def name(self) -> str:
        return self.capability

    @property
    def description(self) -> str:
        return self.summary

    @property
    def parameters(self) -> dict[str, Any] | None:
        # Steps of "develop:" only: the model is never offered these tools.
        return None

    def _sandbox(self, arguments: dict[str, Any]) -> Path | None:
        """The workflow's sandbox folder, which must be a folder directly in <workspace>/agents."""
        raw = str(arguments.get("path", "")).strip()
        if not raw or raw.startswith(("\\\\", "//")):
            return None
        target = (self.root.parent / raw).resolve()
        return target if target.parent == self.root else None

    def execute(self, arguments: dict[str, Any]) -> Any:
        sandbox = self._sandbox(arguments)
        if sandbox is None:
            return "Refused: that isn't a workflow's sandbox folder."
        clone = sandbox / CLONE_DIR
        if self.capability != "dev.sandbox" and not (clone / ".git").exists():
            return "Error: the sandbox has no copy of the repository yet."
        return self.run(sandbox, clone, arguments)

    def run(self, sandbox: Path, clone: Path, arguments: dict[str, Any]) -> str:
        raise NotImplementedError


class SandboxTool(_DevTool):
    capability = "dev.sandbox"
    summary = "Copies Vulcan's repository into the workflow's sandbox, on a branch of its own."

    @override
    def run(self, sandbox: Path, clone: Path, arguments: dict[str, Any]) -> str:
        branch = f"vulcan/dev-{sandbox.name}"
        if not (clone / ".git").exists():
            if not (SOURCE_REPO / ".git").exists():
                return (
                    "Refused: Vulcan isn't running from a git checkout, so there's no repo to copy."
                )
            sandbox.mkdir(parents=True, exist_ok=True)
            code, out = _run(
                ["git", "clone", "--quiet", "--no-hardlinks", str(SOURCE_REPO), str(clone)],
                sandbox,
                GIT_TIMEOUT,
                dict(os.environ, GIT_TERMINAL_PROMPT="0"),
            )
            if code != 0:
                return f"Error: couldn't copy the repository: {out}"
            code, out = _git(clone, "switch", "--quiet", "--create", branch)
            if code != 0:
                return f"Error: couldn't make the branch {branch}: {out}"
        return f"Sandbox: {clone} on branch {branch}.\n\n{GUIDE}"


class WriteTool(_DevTool):
    capability = "dev.write"
    summary = "Writes the files an agent wrote into the sandbox (new skills and tests only)."

    @override
    def run(self, sandbox: Path, clone: Path, arguments: dict[str, Any]) -> str:
        files = parse_files(str(arguments.get("files", "")))
        if not files and arguments.get("optional") is True:
            # Claude's final inspection found nothing to change ("LGTM" or an empty answer).
            return "No file changes."
        if not files:
            return 'exit code 1\nNo files found. Start each file with a line "=== <path> ===".'
        tracked = _tracked(clone)
        problems = [p for p in (_problem(path, tracked) for path in files) if p]
        if problems:
            return "exit code 1\nThese files can't be written:\n" + "\n".join(problems)
        # A new attempt replaces the last one: files it no longer has don't linger.
        _git(clone, "clean", "-fdq", "--", "vulcan/skills", "tests")
        for path, body in files.items():
            target = clone / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8", newline="\n")
        return f"Wrote {len(files)} files: " + ", ".join(files)


class CheckTool(_DevTool):
    capability = "dev.check"
    summary = "Runs ruff, black, mypy, pytest and Vulcan's skill loader on the new files."

    @override
    def run(self, sandbox: Path, clone: Path, arguments: dict[str, Any]) -> str:
        code, status = _git(clone, "status", "--porcelain", "--untracked-files=all")
        new = [line[3:].strip() for line in status.splitlines() if line.startswith("??")]
        python = [p for p in new if p.endswith(".py")]
        tests = [p for p in python if p.startswith("tests/")]
        skills = sorted({p.split("/")[2] for p in new if p.startswith("vulcan/skills/")})
        if not python:
            return "exit code 1\nThere are no new Python files to check."
        if not tests:
            return "exit code 1\nThere's no test: add tests/test_<name>.py with pytest tests."
        # The clone's own code, not the copy Vulcan runs from; none of Vulcan's settings.
        env = {k: v for k, v in os.environ.items() if not k.startswith("VULCAN_")}
        env.update(PYTHONPATH=str(clone), QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8")
        checks = [
            ("ruff", ["-m", "ruff", "check", *python]),
            ("black", ["-m", "black", "--check", "--quiet", *python]),
            ("mypy", ["-m", "mypy", *[p for p in python if p.startswith("vulcan/")]]),
            ("pytest", ["-m", "pytest", "-q", "-p", "no:cacheprovider", *tests]),
            ("loader", ["-c", LOAD_CHECK, *skills]),
        ]
        failed, report = 0, []
        for name, args in checks:
            if name == "mypy" and len(args) == 2:
                continue
            code, out = _run([sys.executable, *args], clone, CHECK_TIMEOUT, env)
            failed += code != 0
            # Vulcan's own log lines (colored, "INFO") only crowd out the result.
            out = "\n".join(
                line for line in ANSI.sub("", out).splitlines() if " | INFO " not in line
            ).strip()
            tail = out[-SECTION_CHARS:] if len(out) > SECTION_CHARS else out
            report.append(
                f"## {name}: {'passed' if code == 0 else 'FAILED'}\n{tail or '(no output)'}"
            )
        return f"exit code {1 if failed else 0}\n" + "\n".join(report)


class CommitTool(_DevTool):
    capability = "dev.commit"
    summary = "Commits the new files on the sandbox's branch (never pushed)."

    @override
    def run(self, sandbox: Path, clone: Path, arguments: dict[str, Any]) -> str:
        message = str(arguments.get("message", "")).strip() or "Add a skill written by Vulcan"
        # Commit only new files that the write rules allow; refuse if anything else changed
        # (a check run could have touched a tracked file).
        status = _git(clone, "status", "--porcelain", "--untracked-files=all")[1].splitlines()
        changed = [line[3:] for line in status if line.strip() and not line.startswith("??")]
        if changed:
            return "Refused: Vulcan's own files changed in the sandbox: " + ", ".join(changed)
        tracked = _tracked(clone)
        new = [line[3:].strip().strip('"') for line in status if line.startswith("??")]
        problems = [p for p in (_problem(path, tracked) for path in new) if p]
        if problems:
            return "Refused: " + "; ".join(problems)
        if not new:
            return "exit code 1\nThere's nothing new to commit."
        code, out = _git(clone, "add", "--", *new)
        if code != 0:
            return f"Error: git add failed: {out}"
        code, out = _git(clone, *AUTHOR, "commit", "--quiet", "--no-verify", "-m", message[:500])
        if code != 0:
            return f"exit code 1\nNothing was committed: {out}"
        return _git(clone, "show", "--stat", "--format=%h %s", "HEAD")[1]


class PullRequestTool(_DevTool):
    capability = "dev.pr"
    summary = "Writes the pull request text next to the sandbox, with how to fetch the branch."

    @override
    def run(self, sandbox: Path, clone: Path, arguments: dict[str, Any]) -> str:
        text = str(arguments.get("text", "")).strip()
        if not text:
            return "Error: no pull request text given."
        branch = _git(clone, "branch", "--show-current")[1].strip()
        how = (
            "## How to review it\n\n"
            "Vulcan hasn't pushed or merged anything. To look at the branch in your own checkout:\n\n"
            f'    git fetch "{clone}" {branch}:{branch}\n'
            f"    git log -p main..{branch}\n\n"
            "Merge it yourself if you want it.\n"
        )
        target = sandbox / PR_FILE
        target.write_text(f"{text}\n\n{how}", encoding="utf-8", newline="\n")
        return f"Wrote {target}.\n\n{how}"


class DeveloperSkill(ISkill):
    def __init__(self, workspace_dir: str) -> None:
        self.workspace_dir = workspace_dir

    @property
    def name(self) -> str:
        return "developer"

    @property
    def tools(self) -> list[ITool]:
        kinds = (SandboxTool, WriteTool, CheckTool, CommitTool, PullRequestTool)
        return [kind(self.workspace_dir) for kind in kinds]


def create_skill(context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return DeveloperSkill(context.config.app.workspace_dir)
