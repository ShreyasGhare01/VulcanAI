"""Reflection (ROADMAP Phase 8): Vulcan looks back over its own history and suggests changes.

It reads the Life Log, the saved workflows and the memory catalog, and makes no model call
(the hardware is CPU only). It finds:

- capabilities that were refused or failed again and again, and why;
- goals planned several times that kept failing (circular work);
- checks the agents' code keeps failing in "develop:" runs (ruff rules, mypy, tests, ...);
- memories saved more than once under the same title.

From those it proposes changes, and nothing changes until the user applies one in the HUD:

- a "lesson" added to an agent's instructions (saved in <workspace>/persona_notes.json and
  given to that agent with every task; the persona files in the repo aren't touched);
- archiving the older copies of a duplicated memory (their notes move to the memory vault's
  .history folder, so it can be undone by hand).

Each run is saved as a readable report in Vulcan's own memory vault (Reflections/).
"""

import hashlib
import json
import re
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from vulcan.utils.logging import get_logger

logger = get_logger("reflection")

NOTES_FILE = "persona_notes.json"
LIFE_LOG_ENTRIES = 2000
WORKFLOWS = 200
MEMORIES = 2000
# How often something has to happen before it's worth a finding or a proposal.
MIN_REFUSALS = 3
MIN_REPEATS = 2
SIMILAR_TITLES = 0.9
MAX_NOTES = 10

_TYPING = (
    'Write type hints as "X | Y", "X | None", "dict" and "list"; never typing.Union, '
    "Optional, Dict or List (ruff UP006, UP007, UP035, UP045)."
)
# Lessons for the ruff rules agents' code broke, by rule code.
RUFF_LESSONS = {
    "UP006": _TYPING,
    "UP007": _TYPING,
    "UP035": _TYPING,
    "UP045": _TYPING,
    "E501": "Keep every line at most 100 characters (ruff E501).",
    "F401": "Import only what the code uses (ruff F401).",
    "F841": "Don't assign a variable you never use (ruff F841).",
    "I001": "Sort imports: standard library, then third-party, then vulcan, a blank line "
    "between the groups (ruff I001).",
    "B006": "Never use a list or dict as a default argument (ruff B006).",
}
# Lessons for the other checks, by the check's name in a dev.check report.
CHECK_LESSONS = {
    "black": "Format code the way black does: double quotes, and a trailing comma after the "
    "last item of a list or call split over several lines.",
    "mypy": "Type-annotate every function's arguments and return value, and make the return "
    "type cover every value the function can return.",
    "pytest": "In a test, expect exactly what the code returns, down to the punctuation of an "
    "error message, and import only names the code defines.",
    "loader": "Make the folder name, the manifest's \"name\" and the skill's name match, and "
    'list every tool name in "exposed_capabilities".',
}
# The only lessons an agent can be given: a notes file holding anything else (edited by hand,
# or by another program) can't put its own text into an agent's instructions.
KNOWN_LESSONS = frozenset(RUFF_LESSONS.values()) | frozenset(CHECK_LESSONS.values())
_FAILED_CHECK = re.compile(r"^## (\w+): FAILED", re.MULTILINE)
_RUFF_CODE = re.compile(r"^([A-Z]{1,3}\d{3,4}) ", re.MULTILINE)


@dataclass
class Finding:
    kind: str
    text: str
    count: int


@dataclass
class Proposal:
    id: str
    kind: str  # "persona_note" or "archive_memories"
    title: str
    why: str
    persona: str | None = None
    note: str | None = None
    keep: dict[str, Any] | None = None
    archive: list[dict[str, Any]] = field(default_factory=list)


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _goal_key(goal: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", goal.lower()))


def _id(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:12]


def _refusals(life_log: list[dict[str, Any]]) -> list[Finding]:
    by_capability: dict[str, Counter[str]] = defaultdict(Counter)
    for entry in life_log:
        if entry.get("subsystem") == "capabilities" and entry.get("result") == "refused":
            capability = str(entry.get("action", "")).removeprefix("Did not run ").strip()
            by_capability[capability][str(entry.get("summary", "")).strip()] += 1
    findings = []
    for capability, reasons in by_capability.items():
        total = sum(reasons.values())
        if total >= MIN_REFUSALS:
            reason, _ = reasons.most_common(1)[0]
            findings.append(
                Finding(
                    "refused",
                    f"'{capability}' didn't run {total} times. Most often: {reason}",
                    total,
                )
            )
    return findings


def _repeated_goals(workflows: list[dict[str, Any]]) -> list[Finding]:
    by_goal: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for wf in workflows:
        by_goal[_goal_key(wf["goal"])].append(wf)
    findings = []
    for runs in by_goal.values():
        failed = [w for w in runs if w["status"] in ("failed", "aborted")]
        if len(runs) >= MIN_REPEATS and len(failed) >= MIN_REPEATS:
            done = sum(1 for w in runs if w["status"] == "done")
            findings.append(
                Finding(
                    "circular",
                    f"'{runs[0]['goal']}' was started {len(runs)} times and finished "
                    f"{done} times; {len(failed)} runs failed or were aborted. Try a smaller "
                    "or differently worded goal.",
                    len(runs),
                )
            )
    return findings


def _failures(workflow: dict[str, Any]) -> tuple[set[str], set[str], set[str]]:
    """The agents that needed repairs in a workflow, and the checks and ruff rules that
    failed in it."""
    agents: set[str] = set()
    checks: set[str] = set()
    codes: set[str] = set()
    for step in workflow["steps"]:
        feedback = step.get("feedback") or ""
        if step.get("agent") and (step.get("attempts") or 0) > 1:
            agents.add(step["agent"])
        checks.update(_FAILED_CHECK.findall(feedback))
        codes.update(_RUFF_CODE.findall(feedback))
    return agents, checks, codes


def _lessons(
    workflows: list[dict[str, Any]], notes: dict[str, list[str]]
) -> tuple[list[Finding], list[Proposal]]:
    repaired: Counter[str] = Counter()
    lessons: Counter[str] = Counter()
    for wf in workflows:
        agents, checks, codes = _failures(wf)
        repaired.update(agents)
        # One workflow counts once per lesson, however many times it failed the same way.
        found = {RUFF_LESSONS[c] for c in codes if c in RUFF_LESSONS}
        found |= {CHECK_LESSONS[c] for c in checks if c in CHECK_LESSONS}
        lessons.update(found)
    findings = [
        Finding(
            "repairs",
            f"The {agent} agent's work needed another try in {_count(n, 'workflow', 'workflows')}.",
            n,
        )
        for agent, n in repaired.items()
        if n >= MIN_REPEATS
    ]
    # The agent who writes the code in "develop:" is the coder.
    proposals = [
        Proposal(
            id=_id("note", "coder", lesson),
            kind="persona_note",
            title="Add a lesson to the coder's instructions",
            why=f"The coder's code failed this way in {n} workflows.",
            persona="coder",
            note=lesson,
        )
        for lesson, n in lessons.most_common()
        if n >= MIN_REPEATS and lesson not in notes.get("coder", [])
    ]
    return findings, proposals


def _duplicates(memories: list[dict[str, Any]]) -> list[Proposal]:
    groups: list[list[dict[str, Any]]] = []
    for memory in sorted(memories, key=lambda m: m.get("updated_at") or 0, reverse=True):
        key = _goal_key(str(memory.get("title", "")))
        for group in groups:
            first = group[0]
            if first.get("memory_type") == memory.get("memory_type") and (
                _goal_key(str(first.get("title", ""))) == key
                or SequenceMatcher(None, _goal_key(str(first.get("title", ""))), key).ratio()
                >= SIMILAR_TITLES
            ):
                group.append(memory)
                break
        else:
            groups.append([memory])
    proposals = []
    for group in groups:
        if len(group) < 2:
            continue
        keep, older = group[0], group[1:]  # newest first
        brief = [{"uuid": m["uuid"], "title": m["title"]} for m in older]
        proposals.append(
            Proposal(
                id=_id("archive", *sorted(m["uuid"] for m in group)),
                kind="archive_memories",
                title=f"Archive {_count(len(older), 'older copy', 'older copies')} of the memory "
                f"'{keep['title']}'",
                why=f"{len(group)} memories have the same or nearly the same title; the newest "
                "is kept. Their notes move to the memory vault's .history folder.",
                keep={"uuid": keep["uuid"], "title": keep["title"]},
                archive=brief,
            )
        )
    return proposals


def reflect(
    life_log: list[dict[str, Any]],
    workflows: list[dict[str, Any]],
    memories: list[dict[str, Any]],
    notes: dict[str, list[str]],
    dismissed: set[str] | None = None,
) -> dict[str, Any]:
    """What Vulcan's history shows, and the changes it suggests (not those dismissed)."""
    dismissed = dismissed or set()
    lesson_findings, lesson_proposals = _lessons(workflows, notes)
    abandoned = sum(1 for e in life_log if e.get("result") == "abandoned")
    findings = _refusals(life_log) + _repeated_goals(workflows) + lesson_findings
    if abandoned:
        findings.append(
            Finding(
                "memory",
                f"Memory extraction gave up on {abandoned} turns (the model was offline or "
                "its answers couldn't be read).",
                abandoned,
            )
        )
    proposals = [p for p in lesson_proposals + _duplicates(memories) if p.id not in dismissed]
    return {
        "generated_at": time.time(),
        "looked_at": {
            "life_log": len(life_log),
            "workflows": len(workflows),
            "memories": len(memories),
        },
        "findings": [asdict(f) for f in sorted(findings, key=lambda f: -f.count)],
        "proposals": [asdict(p) for p in proposals],
    }


def report_markdown(report: dict[str, Any], notes: dict[str, list[str]]) -> str:
    """The report as Markdown, for the memory vault."""
    seen = report["looked_at"]
    lines = [
        f"Looked at {_count(seen['life_log'], 'Life Log entry', 'Life Log entries')}, "
        f"{_count(seen['workflows'], 'workflow', 'workflows')} and "
        f"{_count(seen['memories'], 'memory', 'memories')}.",
        "",
        "## What stands out",
    ]
    lines += [f"- {f['text']}" for f in report["findings"]] or ["- Nothing."]
    lines += ["", "## Suggested changes (none applied without you)"]
    lines += [f"- {p['title']}: {p['note'] or p['why']}" for p in report["proposals"]] or [
        "- None."
    ]
    lines += ["", "## Lessons agents are given now"]
    lines += [f"- {agent}: {note}" for agent, items in notes.items() for note in items] or [
        "- None."
    ]
    return "\n".join(lines)


class PersonaNotes:
    """Lessons the user added to agents' instructions, and the proposals they dismissed:
    <workspace>/persona_notes.json."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"notes": {}, "dismissed": []}
        except (OSError, ValueError) as e:
            logger.error(f"{self.path.name} can't be read, so agents get no lessons: {e}")
            return {"notes": {}, "dismissed": []}
        notes = data.get("notes") if isinstance(data, dict) else None
        dismissed = data.get("dismissed") if isinstance(data, dict) else None
        known = {
            str(k): [n for n in v if n in KNOWN_LESSONS]
            for k, v in (notes or {}).items()
            if isinstance(v, list)
        }
        return {
            "notes": {k: v for k, v in known.items() if v},
            "dismissed": [str(d) for d in dismissed or []],
        }

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def notes(self) -> dict[str, list[str]]:
        with self._lock:
            notes: dict[str, list[str]] = self._load()["notes"]
            return notes

    def dismissed(self) -> set[str]:
        with self._lock:
            return set(self._load()["dismissed"])

    def for_persona(self, persona: str) -> list[str]:
        return self.notes().get(persona, [])

    def add(self, persona: str, note: str) -> None:
        if note not in KNOWN_LESSONS:
            raise ValueError("Only Vulcan's own lessons can be added.")
        with self._lock:
            data = self._load()
            items = data["notes"].setdefault(persona, [])
            if note in items:
                return
            if len(items) >= MAX_NOTES:
                raise ValueError(
                    f"The {persona} agent already has {MAX_NOTES} lessons; remove one first."
                )
            items.append(note)
            self._save(data)

    def remove(self, persona: str, note: str) -> None:
        with self._lock:
            data = self._load()
            items = data["notes"].get(persona, [])
            if note not in items:
                raise ValueError("That lesson isn't there any more.")
            items.remove(note)
            if not items:
                del data["notes"][persona]
            self._save(data)

    def dismiss(self, proposal_id: str) -> None:
        with self._lock:
            data = self._load()
            if proposal_id not in data["dismissed"]:
                data["dismissed"].append(proposal_id)
                self._save(data)


class Reflector:
    """Runs a reflection on demand and applies the proposals the user picks."""

    def __init__(
        self,
        memory_manager: Any,
        load_workflows: Callable[[int], list[dict[str, Any]]],
        notes: PersonaNotes,
        record: Callable[[str, str, str, str], None],
    ) -> None:
        self.memory_manager = memory_manager
        self.load_workflows = load_workflows
        self.notes = notes
        self.record = record
        self._lock = threading.Lock()

    def _report(self) -> dict[str, Any]:
        repo = self.memory_manager.sqlite_repo
        notes = self.notes.notes()
        report = reflect(
            repo.get_life_log(limit=LIFE_LOG_ENTRIES),
            self.load_workflows(WORKFLOWS),
            repo.list_catalog()[:MEMORIES],
            notes,
            self.notes.dismissed(),
        )
        report["notes"] = notes
        return report

    def run(self) -> dict[str, Any]:
        """A fresh report. It's also saved in the memory vault, and noted in the Life Log."""
        with self._lock:
            report = self._report()
            day = time.strftime("%Y-%m-%d", time.localtime(report["generated_at"]))
            try:
                self.memory_manager.get_reflection_memory().store(
                    day, report_markdown(report, report["notes"])
                )
            except Exception as e:  # The report still reaches the HUD.
                logger.error(f"Couldn't save the reflection report: {e}")
            self.record(
                "reflection",
                "Reflected on Vulcan's history",
                "ok",
                f"{len(report['findings'])} findings, {len(report['proposals'])} suggested "
                "changes.",
            )
            return report

    def act(
        self,
        action: str,
        proposal_id: str | None = None,
        persona: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Applies or dismisses a proposal, or removes a lesson; returns the new report."""
        with self._lock:
            if action == "remove_note":
                if not persona or not note:
                    raise ValueError("remove_note needs a 'persona' and a 'note'.")
                self.notes.remove(persona, note)
                self.record(
                    "reflection",
                    f"Removed a lesson from the {persona} agent",
                    "ok",
                    f"You removed: {note}",
                )
                return self._report()
            proposal = next(
                (p for p in self._report()["proposals"] if p["id"] == proposal_id), None
            )
            if proposal is None:
                raise ValueError("That suggestion isn't there any more; reflect again.")
            if action == "dismiss":
                self.notes.dismiss(proposal["id"])
            elif action == "apply" and proposal["kind"] == "persona_note":
                self.notes.add(proposal["persona"], proposal["note"])
                self.record(
                    "reflection",
                    f"Added a lesson to the {proposal['persona']} agent",
                    "ok",
                    f"You approved: {proposal['note']}",
                )
            elif action == "apply" and proposal["kind"] == "archive_memories":
                knowledge = self.memory_manager.get_knowledge_memory()
                for memory in proposal["archive"]:
                    knowledge.delete(memory["uuid"], mode="archive")
                self.record(
                    "reflection",
                    f"Archived {_count(len(proposal['archive']), 'duplicate memory', 'duplicate memories')}",
                    "ok",
                    f"You approved archiving older copies of '{proposal['keep']['title']}'.",
                )
            else:
                raise ValueError(f"Unknown reflection action: {action!r}.")
            return self._report()
