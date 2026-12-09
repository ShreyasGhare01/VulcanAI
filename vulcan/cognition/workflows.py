"""Workflows (ROADMAP Phase 5): a goal broken into steps that run one after another.

"plan: <goal>" makes one model call (the message's only one, as CLAUDE.md requires on this
CPU-only PC) that returns a plan: a list of steps, each running one tool of an enabled skill,
with the earlier steps it depends on. A step's arguments can use an earlier step's output by
writing "{{s1}}". The WorkflowCoordinator then runs the steps on its own thread without any
further model calls, through the command bus, so the permission gate and the approval pop-ups
apply to every step exactly as they do in chat. Steps count as tools the model picked: read-only
ones ask first unless "Let Vulcan pick tools" is on, and consequential ones always ask.

A failed step is retried once when the failure may be temporary. After that the workflow stops
on that step with a suggested fix, and the user picks Retry, Skip or Abort. Workflows are saved
in SQLite after every change; after a restart an unfinished one comes back paused, never
resumed on its own.
"""

import json
import queue
import re
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import uuid4

from vulcan.agents.framework import ITool
from vulcan.core.command import Command
from vulcan.core.command_bus import ICommandBus
from vulcan.core.event_bus import IEventBus
from vulcan.events import Event
from vulcan.memory.workflow_store import WorkflowStore
from vulcan.services.inference import InferenceRequest
from vulcan.utils.logging import get_logger

MAX_STEPS = 8
# Automatic retries of a step whose failure may be temporary, before asking the user.
AUTO_RETRIES = 1
# How many workflows the HUD is sent.
RECENT_WORKFLOWS = 10
# The longest step output kept and shown (tool outputs are already capped at about this).
MAX_OUTPUT_CHARS = 4000

# Small models often write a newline in a step's text as the two characters "\\n". Those are
# turned into real newlines, except in arguments that name files, patterns or commands.
LITERAL_ARGUMENTS = {"path", "paths", "pattern", "repo", "note", "command", "query"}

VARIABLE = re.compile(r"\{\{\s*([A-Za-z0-9_-]+)\s*\}\}")

# Step statuses, and workflow statuses. A "failed" workflow waits on its failed step: the user
# retries it, skips it or aborts the workflow.
PENDING, RUNNING, DONE, FAILED, SKIPPED = "pending", "running", "done", "failed", "skipped"
PAUSED, ABORTED = "paused", "aborted"
FINAL = (DONE, ABORTED)

PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "tool": {"type": "string"},
                    "arguments": {"type": "object"},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id", "title", "tool", "arguments", "depends_on"],
            },
        }
    },
    "required": ["steps"],
}

PLAN_PROMPT = """You are Vulcan's workflow planner. Break the user's goal into a short list of \
steps. Each step runs exactly one of the tools listed below.

Reply with JSON only, in this shape:
{"steps": [{"id": "s1", "title": "<what the step does>", "tool": "<tool name>", \
"arguments": {<argument>: <value>}, "depends_on": []}]}

Rules:
- Use only the tools listed below, with only their listed arguments.
- At most 8 steps. Fewer is better.
- To use an earlier step's output as an argument, write its id in double braces inside the \
argument's text, like "{{s1}}", and list that step in depends_on.
- If the goal can't be done with these tools, reply {"steps": []}.

Tools:
TOOLS

Example (it may use tools you don't have; use only the tools above):
Goal: save the git status of my repo to status.txt
{"steps": [{"id": "s1", "title": "Get the git status", "tool": "git.status", "arguments": \
{"repo": ""}, "depends_on": []}, {"id": "s2", "title": "Save it to status.txt", "tool": \
"filesystem.write", "arguments": {"path": "status.txt", "text": "{{s1}}", "mode": "create"}, \
"depends_on": ["s1"]}]}"""


class PlanError(Exception):
    """The model's plan can't be used; the message says why, for the user."""


@dataclass
class Step:
    step_id: str
    title: str
    capability: str
    arguments: dict[str, Any]
    depends_on: list[str]
    status: str = PENDING
    output: str | None = None
    error: str | None = None
    # A suggested fix, shown when the step failed.
    hint: str | None = None
    attempts: int = 0
    started_at: float | None = None
    finished_at: float | None = None


@dataclass
class Workflow:
    goal: str
    steps: list[Step]
    id: str = field(default_factory=lambda: uuid4().hex[:12])
    status: str = RUNNING
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    log: list[dict[str, Any]] = field(default_factory=list)

    def note(self, message: str) -> None:
        self.log.append({"t": time.time(), "message": message})

    def step(self, step_id: str) -> Step | None:
        return next((s for s in self.steps if s.step_id == step_id), None)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Workflow":
        known = set(Step.__dataclass_fields__)
        return cls(
            goal=data["goal"],
            steps=[Step(**{k: v for k, v in s.items() if k in known}) for s in data["steps"]],
            id=data["id"],
            status=data["status"],
            created_at=data["created_at"],
            updated_at=data.get("updated_at") or data["created_at"],
            log=list(data.get("log") or []),
        )


# --- planning: one model call ---


def _describe_tool(tool: ITool) -> str:
    params = tool.parameters or {}
    required = set(params.get("required", []))
    args = []
    for name, spec in params.get("properties", {}).items():
        kind = spec.get("type", "string")
        if "enum" in spec:
            kind = "|".join(str(v) for v in spec["enum"])
        args.append(f"{name}: {kind}{'' if name in required else ', optional'}")
    return f"- {tool.name}({'; '.join(args)}): {tool.description}"


def build_plan_request(
    goal: str, tools: list[ITool], model: str, think: bool | None
) -> InferenceRequest:
    """The single model call that plans a workflow for the goal, using only these tools."""
    tool_lines = "\n".join(_describe_tool(t) for t in tools)
    return InferenceRequest(
        model=model,
        system_prompt=PLAN_PROMPT.replace("TOOLS", tool_lines),
        messages=[{"role": "user", "content": f"Goal: {goal}"}],
        temperature=0.2,
        think=think,
        format=PLAN_SCHEMA,
    )


def _as_text(name: str, value: Any) -> Any:
    """Argument values the model wrote as numbers or lists become the text a tool expects."""
    if isinstance(value, str):
        if name not in LITERAL_ARGUMENTS and "\n" not in value:
            value = value.replace("\\n", "\n")
        return value
    if isinstance(value, bool | int | float) or value is None:
        return value
    return json.dumps(value)


def parse_plan(text: str, tools: list[ITool]) -> list[Step]:
    """The steps of the model's plan, checked: known tools only, their declared arguments
    only, required arguments present, dependencies and {{variables}} pointing at earlier steps
    (so there are no cycles), at most MAX_STEPS. Raises PlanError."""
    by_name: dict[str, ITool] = {}
    for tool in tools:
        if tool.parameters is not None:
            by_name[tool.name] = tool
            by_name[tool.name.replace(".", "_")] = tool
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise PlanError("the model's plan wasn't valid JSON.") from e
    raw_steps = data.get("steps") if isinstance(data, dict) else None
    if not isinstance(raw_steps, list):
        raise PlanError("the model's plan had no list of steps.")
    if not raw_steps:
        raise PlanError("the model found no way to do that with the enabled skills.")
    if len(raw_steps) > MAX_STEPS:
        raise PlanError(f"the plan had {len(raw_steps)} steps; the limit is {MAX_STEPS}.")

    steps: list[Step] = []
    for n, raw in enumerate(raw_steps, start=1):
        if not isinstance(raw, dict):
            raise PlanError(f"step {n} isn't an object.")
        step_id = str(raw.get("id") or f"s{n}").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", step_id) or any(s.step_id == step_id for s in steps):
            raise PlanError(f"step {n} has a missing, odd or repeated id ({step_id!r}).")
        picked = by_name.get(str(raw.get("tool", "")).strip())
        if picked is None:
            raise PlanError(f"step {step_id} uses a tool that isn't enabled: {raw.get('tool')!r}.")
        params = picked.parameters or {}
        declared = set(params.get("properties", {}))
        raw_args = raw.get("arguments")
        arguments = {
            k: _as_text(k, v)
            for k, v in (raw_args.items() if isinstance(raw_args, dict) else [])
            if k in declared
        }
        missing = [a for a in params.get("required", []) if a not in arguments]
        if missing:
            raise PlanError(f"step {step_id} ({picked.name}) is missing {', '.join(missing)}.")
        earlier = {s.step_id for s in steps}
        raw_deps = raw.get("depends_on")
        depends_on = [str(d) for d in raw_deps] if isinstance(raw_deps, list) else []
        for value in arguments.values():
            if isinstance(value, str):
                depends_on += VARIABLE.findall(value)
        depends_on = list(dict.fromkeys(depends_on))
        unknown = [d for d in depends_on if d not in earlier]
        if unknown:
            raise PlanError(f"step {step_id} depends on {', '.join(unknown)}, not an earlier step.")
        title = str(raw.get("title") or picked.name).strip()[:120]
        steps.append(Step(step_id, title, picked.name, arguments, depends_on))
    return steps


def describe_plan(workflow: Workflow) -> str:
    """The plan as a short numbered list, for the chat reply."""
    position = {s.step_id: i for i, s in enumerate(workflow.steps, start=1)}
    lines = [f"Planned {len(workflow.steps)} steps for: {workflow.goal}"]
    for i, s in enumerate(workflow.steps, start=1):
        after = ", ".join(str(position[d]) for d in s.depends_on)
        lines.append(f"{i}. {s.title} ({s.capability}" + (f", after {after})" if after else ")"))
    lines.append("It's running now; follow it in the Workflows panel.")
    return "\n".join(lines)


# --- running: no model calls ---


def _hint(status: str, message: str) -> str:
    """A suggested fix for a step that didn't run or failed."""
    if "skill is disabled" in message:
        skill = re.search(r"The '([^']+)' skill", message)
        name = skill.group(1) if skill else "needed"
        return f"Enable the '{name}' skill in the HUD toolbox, then Retry."
    if "You denied it" in message:
        return "You denied this step. Retry to be asked again, or Skip it."
    if "No HUD is connected" in message:
        return "Open the HUD so Vulcan can ask you, then Retry."
    if "No answer within" in message:
        return "Nobody answered in time. Retry to be asked again."
    if status == "unimplemented":
        return "Nothing can run this step. Skip it or Abort."
    return "Retry it, Skip it (steps after it get an empty result) or Abort."


class WorkflowCoordinator:
    """Runs workflows on one background thread, one step at a time, and keeps them saved.

    Thread-safe: the HUD's controls (pause, resume, abort, retry, skip) come from the bridge
    while a step runs on the worker. A running step is never interrupted; pause and abort take
    effect when it finishes.
    """

    def __init__(
        self,
        command_bus: ICommandBus,
        store: WorkflowStore | None = None,
        event_bus: IEventBus | None = None,
    ) -> None:
        self.command_bus = command_bus
        self.store = store
        self.event_bus = event_bus
        self.logger = get_logger("workflows")
        self._lock = threading.RLock()
        self._workflows: dict[str, Workflow] = {}
        self._listener: Callable[[list[dict[str, Any]]], Any] | None = None
        self._queue: queue.Queue[str | None] = queue.Queue()
        # Set at shutdown: no new step starts, and a step cut short (e.g. its approval was
        # denied because Vulcan is closing) goes back to waiting instead of failing.
        self._closing = False
        self._load()
        self._worker = threading.Thread(target=self._work, name="workflows", daemon=True)
        self._worker.start()

    # --- state ---

    def _load(self) -> None:
        """Loads saved workflows. One that was running when Vulcan stopped comes back paused:
        it never resumes on its own, since a step may need the user."""
        if self.store is None:
            return
        try:
            saved = self.store.load_recent(RECENT_WORKFLOWS)
        except Exception as e:
            self.logger.error(f"Couldn't load saved workflows: {e}")
            return
        for data in saved:
            wf = Workflow.from_dict(data)
            if wf.status == RUNNING:
                wf.status = PAUSED
                for s in wf.steps:
                    if s.status == RUNNING:
                        s.status = PENDING
                wf.note("Vulcan restarted, so the workflow was paused. Press Resume to go on.")
                self._save(wf)
            self._workflows[wf.id] = wf

    def _save(self, wf: Workflow) -> None:
        wf.updated_at = time.time()
        if self.store is None:
            return
        try:
            self.store.save(wf.to_dict())
        except Exception as e:
            self.logger.error(f"Couldn't save workflow {wf.id}: {e}")

    def set_listener(self, listener: Callable[[list[dict[str, Any]]], Any] | None) -> None:
        """Called with snapshot() after every change (the bridge sends it to the HUD)."""
        self._listener = listener

    def snapshot(self) -> list[dict[str, Any]]:
        """The latest workflows, newest first, as plain dicts."""
        with self._lock:
            recent = sorted(self._workflows.values(), key=lambda w: w.created_at, reverse=True)
            return [w.to_dict() for w in recent[:RECENT_WORKFLOWS]]

    def get(self, workflow_id: str) -> Workflow | None:
        with self._lock:
            return self._workflows.get(workflow_id)

    def _changed(self, wf: Workflow, status_changed: bool = False) -> None:
        self._save(wf)
        if status_changed and self.event_bus is not None:
            self.event_bus.publish(
                Event(
                    name="Workflow.StatusChanged",
                    subsystem="workflows",
                    data={"workflow_id": wf.id, "goal": wf.goal, "status": wf.status},
                )
            )
        listener = self._listener
        if listener is not None:
            try:
                listener(self.snapshot())
            except Exception as e:
                self.logger.error(f"Workflow listener failed: {e}")

    # --- the user's controls ---

    def start(self, goal: str, steps: list[Step]) -> Workflow:
        """Saves a new workflow and queues it to run."""
        wf = Workflow(goal=goal, steps=steps)
        wf.note(f"Planned {len(steps)} steps.")
        with self._lock:
            self._workflows[wf.id] = wf
            self._changed(wf, status_changed=True)
        self._queue.put(wf.id)
        return wf

    def control(self, workflow_id: str, action: str, step_id: str | None = None) -> None:
        """pause, resume, abort, retry (a failed step) or skip (a failed or pending step).
        Raises ValueError with a message for the user when the action doesn't apply."""
        with self._lock:
            wf = self._workflows.get(workflow_id)
            if wf is None:
                raise ValueError("No such workflow.")
            if wf.status in FINAL:
                raise ValueError(f"That workflow is already {wf.status}.")
            old_status, run = wf.status, False
            if action == "pause":
                if wf.status != RUNNING:
                    raise ValueError("Only a running workflow can be paused.")
                wf.status = PAUSED
                wf.note("Paused. A step that was running finishes first.")
            elif action == "resume":
                if wf.status != PAUSED:
                    raise ValueError("Only a paused workflow can be resumed.")
                wf.status, run = RUNNING, True
                wf.note("Resumed.")
            elif action == "abort":
                wf.status = ABORTED
                wf.note("Aborted. A step that was running finishes first.")
            elif action in ("retry", "skip"):
                step = wf.step(step_id or "")
                if step is None:
                    raise ValueError("No such step.")
                if action == "retry":
                    if step.status != FAILED:
                        raise ValueError("Only a failed step can be retried.")
                    step.status, step.attempts, step.error, step.hint = PENDING, 0, None, None
                    wf.note(f"Retrying step {step.step_id}.")
                else:
                    if step.status not in (FAILED, PENDING):
                        raise ValueError("Only a failed or waiting step can be skipped.")
                    step.status, step.output, step.hint = SKIPPED, "", None
                    step.finished_at = time.time()
                    wf.note(f"Skipped step {step.step_id}; steps after it get an empty result.")
                if wf.status == FAILED:
                    wf.status, run = RUNNING, True
            else:
                raise ValueError(f"Unknown workflow action: {action!r}.")
            self._changed(wf, status_changed=wf.status != old_status)
        if run:
            self._queue.put(workflow_id)

    def stop(self) -> None:
        """Starts no more steps. Running workflows stay saved as running, so the next start
        loads them paused. Doesn't wait: see close()."""
        self._closing = True
        self._queue.put(None)

    def close(self) -> None:
        """stop(), then waits (up to 5 s) for the step that's running to finish."""
        self.stop()
        self._worker.join(timeout=5)

    # --- the worker ---

    def _work(self) -> None:
        while (workflow_id := self._queue.get()) is not None:
            try:
                self._run(workflow_id)
            except Exception as e:
                self.logger.error(f"Workflow {workflow_id} crashed: {e}")

    def _next_step(self, wf: Workflow) -> Step | None:
        """The first waiting step whose dependencies are all done or skipped."""
        finished = {s.step_id for s in wf.steps if s.status in (DONE, SKIPPED)}
        for s in wf.steps:
            if s.status == PENDING and all(d in finished for d in s.depends_on):
                return s
        return None

    def _run(self, workflow_id: str) -> None:
        while True:
            with self._lock:
                wf = self._workflows.get(workflow_id)
                if wf is None or wf.status != RUNNING or self._closing:
                    return
                step = self._next_step(wf)
                if step is None:
                    if all(s.status in (DONE, SKIPPED) for s in wf.steps):
                        wf.status = DONE
                        wf.note("Finished.")
                    else:
                        # Can't happen with a checked plan, but never spin.
                        wf.status = FAILED
                        wf.note("No step can run: a step it depends on hasn't finished.")
                    self._changed(wf, status_changed=True)
                    return
                outputs = {s.step_id: s.output or "" for s in wf.steps}
                arguments = {
                    k: (
                        VARIABLE.sub(lambda m: outputs.get(m.group(1), ""), v)
                        if isinstance(v, str)
                        else v
                    )
                    for k, v in step.arguments.items()
                }
                step.status, step.started_at = RUNNING, time.time()
                step.attempts += 1
                self._changed(wf)

            ok, text, status = self._execute(wf, step, arguments)

            with self._lock:
                if self._closing and not ok:
                    # Cut short by shutdown: run it again after the restart (and Resume).
                    step.status, step.attempts, step.started_at = PENDING, step.attempts - 1, None
                    self._save(wf)
                    return
                step.finished_at = time.time()
                if ok:
                    step.status, step.output, step.error = DONE, text[:MAX_OUTPUT_CHARS], None
                    wf.note(f"Step {step.step_id} done.")
                elif status in ("error", "tool_error") and step.attempts <= AUTO_RETRIES:
                    step.status, step.error = PENDING, text
                    wf.note(f"Step {step.step_id} failed ({text}); trying it once more.")
                else:
                    step.status, step.error, step.hint = FAILED, text, _hint(status, text)
                    wf.note(f"Step {step.step_id} failed: {text}")
                    if wf.status == RUNNING:
                        wf.status = FAILED
                        self._changed(wf, status_changed=True)
                        return
                self._changed(wf)

    def _execute(
        self, wf: Workflow, step: Step, arguments: dict[str, Any]
    ) -> tuple[bool, str, str]:
        """Runs one step through the command bus. Returns (ok, output or error, status)."""
        payload = dict(arguments)
        payload.update(
            capability=step.capability, session_id=f"workflow:{wf.id}", chosen_by_model=True
        )
        try:
            result = self.command_bus.execute(Command(name="ExecuteCapability", payload=payload))
        except Exception as e:
            return False, str(e), "error"
        if not isinstance(result, dict):
            return False, "The step returned nothing usable.", "error"
        status = str(result.get("status"))
        if status != "ok":
            return False, str(result.get("message") or status), status
        output = result.get("output")
        if not isinstance(output, str | int | float):
            return False, "This tool's output needs the model, which workflows don't call.", "x"
        text = str(output)
        # Tools report their own problems as text ("Error: ...", "Refused: ...").
        if text.startswith("Error"):
            return False, text, "tool_error"
        if text.startswith("Refused"):
            return False, text, "tool_refused"
        return True, text, status
