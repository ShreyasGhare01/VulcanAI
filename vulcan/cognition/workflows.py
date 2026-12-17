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

Agents (ROADMAP Phase 6): "delegate: <goal>" plans the same way, but each step is assigned to an
agent persona (vulcan/agents/personas.py: Researcher, Coder, Tech Writer, Tester, ...). An
agent's step either runs one of the tools that agent may use, or "ask": the agent writes text
(code, a review, a draft) in its own model call. Those calls are the one place Vulcan makes more
than one model call for a message, so they run only here, on the workflow thread, one at a time,
and each waits until no chat reply is being worked on. Nothing an agent writes is used until the
user has reviewed it: the workflow stops on the step, and the user approves it (as written or
edited) or rejects it. An approved output goes to the agents of the steps that use it as an
"Agent.Message" event on the event bus. Each delegated workflow gets a sandbox folder in the
workspace, agents/<workflow id>, that its steps can name as {{sandbox}}.
"""

import json
import os
import queue
import re
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any
from uuid import uuid4

from vulcan.agents.framework import ITool
from vulcan.agents.personas import AgentPersona
from vulcan.core.command import Command
from vulcan.core.command_bus import ICommandBus
from vulcan.core.event_bus import IEventBus
from vulcan.core.models import AskModel
from vulcan.events import Event
from vulcan.memory.workflow_store import WorkflowStore
from vulcan.services.inference import IInferenceProvider, InferenceRequest
from vulcan.utils.logging import get_logger
from vulcan.utils.privacy import UNTRUSTED_RULE, mask, untrusted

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
# An agent's output waiting for the user (a step status, and the workflow's while it waits).
REVIEW = "review"
FINAL = (DONE, ABORTED)

# The step kind where an agent writes text in its own model call (not a tool).
ASK = "agent.ask"
# A step that hands a prompt to the user to paste into Claude; their paste of Claude's answer
# becomes its output. No model call: Vulcan never calls Claude itself.
HANDOFF = "claude.handoff"
# A Claude prompt can carry the code, the check results and a review.
HANDOFF_MAX_CHARS = 40000
# Where a delegated workflow's agents keep files, inside the workspace.
SANDBOX_DIR = "agents"
# The longest text an agent writes in one step, in tokens (each costs time on CPU).
ASK_MAX_TOKENS = 800
# What an agent writes can be longer than a tool's output: code for a whole skill and its tests.
ASK_MAX_CHARS = 16000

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
                    "agent": {"type": "string"},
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

DELEGATE_PROMPT = """You are Vulcan's coordinator. Break the user's goal into a short list of \
steps and give each step to one of the agents below. A step either runs one of that agent's \
tools, or uses the tool "ask": the agent writes text (code, a review, a draft, an answer) from \
the task you give it.

Reply with JSON only, in this shape:
{"steps": [{"id": "s1", "title": "<what the step does>", "agent": "<agent name>", "tool": \
"<tool name or ask>", "arguments": {<argument>: <value>}, "depends_on": []}]}

Rules:
- Give each step to the agent best suited to it, using only that agent's tools or "ask".
- "ask" takes one argument, "task": what the agent should write, with any inputs it needs. An agent can't open files during "ask": put the text it needs in the task with "{{s1}}" (e.g. the step that wrote the code), never just a file name.
- At most 8 steps. Fewer is better.
- To use an earlier step's output, write its id in double braces inside the argument's text, \
like "{{s1}}", and list that step in depends_on.
- Files the agents make go in the folder {{sandbox}}, e.g. "{{sandbox}}/hello.py".
- If the goal can't be done by these agents, reply {"steps": []}.

Agents:
AGENTS

Tools:
TOOLS
- ask(task: string): the step's agent writes text for the task.

Examples (they may use agents or tools you don't have):
Goal: summarize notes/plan.md
{"steps": [{"id": "s1", "title": "Read the file", "agent": "researcher", "tool": "filesystem.read", "arguments": {"path": "notes/plan.md"}, "depends_on": []}, {"id": "s2", "title": "Summarize it", "agent": "writer", "tool": "ask", "arguments": {"task": "Summarize this text in a few sentences: {{s1}}"}, "depends_on": ["s1"]}]}

Goal: write a hello world script and check it compiles
{"steps": [{"id": "s1", "title": "Write the script", "agent": "coder", "tool": "ask", \
"arguments": {"task": "Write a Python script that prints hello world."}, "depends_on": []}, \
{"id": "s2", "title": "Save it", "agent": "coder", "tool": "filesystem.write", "arguments": \
{"path": "{{sandbox}}/hello.py", "text": "{{s1}}", "mode": "create"}, "depends_on": ["s1"]}, \
{"id": "s3", "title": "Compile it", "agent": "tester", "tool": "shell.run", "arguments": \
{"command": "python -m py_compile {{sandbox}}/hello.py"}, "depends_on": ["s2"]}]}"""


class PlanError(Exception):
    """The model's plan can't be used; the message says why, for the user."""


@dataclass
class Step:
    step_id: str
    title: str
    capability: str
    arguments: dict[str, Any]
    depends_on: list[str]
    # The agent persona the step is given to; None in a plain "plan:" workflow.
    agent: str | None = None
    status: str = PENDING
    output: str | None = None
    error: str | None = None
    # A suggested fix, shown when the step failed.
    hint: str | None = None
    attempts: int = 0
    started_at: float | None = None
    finished_at: float | None = None
    # Self-repair ("develop:", Phase 7): when this step's command fails, the steps from
    # repair_to up to this one run again (at most repairs_left more times), and the repair_to
    # step, an agent's "ask", gets the failure as feedback.
    repair_to: str | None = None
    repairs_left: int = 0
    feedback: str | None = None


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

    @property
    def sandbox(self) -> str:
        """The folder (relative to the workspace) where this workflow's agents keep files."""
        return f"{SANDBOX_DIR}/{self.id}"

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


def _agent_tools(persona: AgentPersona, tools: list[ITool]) -> list[ITool]:
    """The tools this agent may use right now: its own capabilities that are enabled."""
    return [t for t in tools if t.name in persona.capabilities and t.parameters is not None]


def build_plan_request(
    goal: str,
    tools: list[ITool],
    model: str,
    think: bool | None,
    agents: dict[str, AgentPersona] | None = None,
) -> InferenceRequest:
    """The single model call that plans a workflow for the goal, using only these tools (and,
    for "delegate:", giving each step to one of these agents)."""
    if agents:
        usable = {t.name for p in agents.values() for t in _agent_tools(p, tools)}
        tool_lines = "\n".join(_describe_tool(t) for t in tools if t.name in usable)
        agent_lines = "\n".join(
            f"- {p.name} ({p.title}): tools: "
            + (", ".join(t.name for t in _agent_tools(p, tools)) or "none")
            + ", ask"
            for p in agents.values()
        )
        prompt = DELEGATE_PROMPT.replace("AGENTS", agent_lines).replace("TOOLS", tool_lines)
    else:
        prompt = PLAN_PROMPT.replace("TOOLS", "\n".join(_describe_tool(t) for t in tools))
    return InferenceRequest(
        model=model,
        system_prompt=prompt,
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


ASK_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {"task": {"type": "string"}},
    "required": ["task"],
}


def parse_plan(
    text: str, tools: list[ITool], agents: dict[str, AgentPersona] | None = None
) -> list[Step]:
    """The steps of the model's plan, checked: known tools only, their declared arguments
    only, required arguments present, dependencies and {{variables}} pointing at earlier steps
    (so there are no cycles), at most MAX_STEPS. With agents, every step must name a known
    agent and use one of that agent's tools or "ask". Raises PlanError."""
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
        tool_name = str(raw.get("tool", "")).strip()
        agent: str | None = None
        if agents:
            agent = str(raw.get("agent", "")).strip().lower()
            persona = agents.get(agent)
            if persona is None:
                raise PlanError(f"step {step_id} names an unknown agent: {raw.get('agent')!r}.")
        if agents and tool_name in ("ask", ASK):
            capability, params = ASK, ASK_PARAMETERS
        else:
            picked = by_name.get(tool_name)
            if picked is None:
                raise PlanError(f"step {step_id} uses a tool that isn't enabled: {tool_name!r}.")
            if agents and picked.name not in agents[str(agent)].capabilities:
                raise PlanError(f"step {step_id}: the {agent} agent may not use {picked.name}.")
            capability, params = picked.name, picked.parameters or {}
        declared = set(params.get("properties", {}))
        raw_args = raw.get("arguments")
        arguments = {
            k: _as_text(k, v)
            for k, v in (raw_args.items() if isinstance(raw_args, dict) else [])
            if k in declared
        }
        missing = [a for a in params.get("required", []) if a not in arguments]
        if missing:
            raise PlanError(f"step {step_id} ({capability}) is missing {', '.join(missing)}.")
        earlier = {s.step_id for s in steps}
        raw_deps = raw.get("depends_on")
        depends_on = [str(d) for d in raw_deps] if isinstance(raw_deps, list) else []
        for value in arguments.values():
            if isinstance(value, str):
                depends_on += [v for v in VARIABLE.findall(value) if v != "sandbox"]
        depends_on = list(dict.fromkeys(depends_on))
        unknown = [d for d in depends_on if d not in earlier]
        if unknown:
            raise PlanError(f"step {step_id} depends on {', '.join(unknown)}, not an earlier step.")
        title = str(raw.get("title") or capability).strip()[:120]
        steps.append(Step(step_id, title, capability, arguments, depends_on, agent))
    return steps


# --- "develop:": a fixed plan, no planning call (ROADMAP Phase 7) ---

# How many times a failed check goes back to the Coder before the workflow stops on it.
DEV_REPAIRS = 2
DEV_FILES_FORMAT = (
    'Reply with every file: a line "=== <path> ===" and then the whole file, for each file, '
    "and nothing else. Write a new skill folder under vulcan/skills/ and a pytest file "
    "tests/test_<skill name>.py that tests it."
)
DEV_REVIEW = """Review this change to Vulcan against its rules. For each rule, say whether the change follows it, then give a verdict: "Ready" or "Needs changes", with what to change.

Rules: skills use only Python's standard library and vulcan.agents.framework; no network, no paid APIs, no model calls and no hard-coded model names; a skill that only reads or computes declares "<area>.read", anything that writes, runs or sends declares another permission (asked each time); bad input is reported as "Error: ..." text, never raised; it has tests; code is small and readable.

The change:
{{code}}

Check results:
{{checks}}"""
# The prompt the user pastes into Claude for the final inspection (no API call).
DEV_CLAUDE = """Please inspect a new skill for Vulcan, my local Python 3.12 assistant, \
before I commit it.

Goal: {{goal}}

How a Vulcan skill is built, and its rules:
{{s1}}

The files:
{{s2}}

Check results (ruff, black, mypy, pytest, Vulcan's skill loader):
{{s4}}

Review by Vulcan's Tester agent:
{{s5}}

If everything is correct and follows the rules, reply only "LGTM". Otherwise fix it and reply \
with every file, complete, each starting with a line "=== <path> ===", and nothing else. Only \
new files under vulcan/skills/<name>/ and tests/test_<name>.py are allowed."""


def develop_plan(goal: str) -> list[Step]:
    """The steps of "develop: <goal>": the Coder writes a new skill in a sandbox copy of the
    repository; checks run there, and failures go back to the Coder (up to DEV_REPAIRS times);
    the Tester reviews it against the rules; it's committed on the sandbox branch; the Tech
    Writer writes the pull request. Everything an agent writes is reviewed by the user, and
    every developer-skill step asks first."""
    where = {"path": "{{sandbox}}"}
    return [
        Step("s1", "Copy Vulcan's repo into a sandbox", "dev.sandbox", dict(where), []),
        Step(
            "s2",
            "Write the skill and its tests",
            ASK,
            {"task": f"Goal: {goal}\n\n{{{{s1}}}}\n\n{DEV_FILES_FORMAT}"},
            ["s1"],
            agent="coder",
        ),
        Step(
            "s3",
            "Write the files into the sandbox",
            "dev.write",
            dict(where, files="{{s2}}"),
            ["s2"],
            repair_to="s2",
            repairs_left=DEV_REPAIRS,
        ),
        Step(
            "s4",
            "Run ruff, black, mypy, pytest and the skill loader",
            "dev.check",
            dict(where),
            ["s3"],
            repair_to="s2",
            repairs_left=DEV_REPAIRS,
        ),
        Step(
            "s5",
            "Review the change against Vulcan's rules",
            ASK,
            {"task": DEV_REVIEW.replace("{{code}}", "{{s2}}").replace("{{checks}}", "{{s4}}")},
            ["s4"],
            agent="tester",
        ),
        Step(
            "s6",
            "Final inspection by Claude",
            HANDOFF,
            {"task": DEV_CLAUDE.replace("{{goal}}", goal)},
            ["s5"],
        ),
        Step(
            "s7",
            "Write Claude's fixes, if any",
            "dev.write",
            dict(where, files="{{s6}}", optional=True),
            ["s6"],
        ),
        Step("s8", "Run the checks again", "dev.check", dict(where), ["s7"]),
        Step(
            "s9",
            "Commit on the sandbox branch",
            "dev.commit",
            dict(where, message=f"Add a skill: {goal}"[:200]),
            ["s8"],
        ),
        Step(
            "s10",
            "Write the pull request description",
            ASK,
            {
                "task": f"Write a short pull request description for this change to Vulcan. "
                f"Goal: {goal}\n\nCommit:\n{{{{s9}}}}\n\nReview notes:\n{{{{s5}}}}\n\n"
                "Use Markdown with a title line, a Summary section and a Test plan section."
            },
            ["s9"],
            agent="writer",
        ),
        Step("s11", "Save the pull request text", "dev.pr", dict(where, text="{{s10}}"), ["s10"]),
    ]


def describe_plan(workflow: Workflow) -> str:
    """The plan as a short numbered list, for the chat reply."""
    position = {s.step_id: i for i, s in enumerate(workflow.steps, start=1)}
    lines = [f"Planned {len(workflow.steps)} steps for: {workflow.goal}"]
    for i, s in enumerate(workflow.steps, start=1):
        after = ", ".join(str(position[d]) for d in s.depends_on)
        how = s.capability if s.agent is None else f"{s.agent}: {_kind(s)}"
        lines.append(f"{i}. {s.title} ({how}" + (f", after {after})" if after else ")"))
    lines.append("It's running now; follow it in the Workflows panel.")
    if any(s.capability == ASK for s in workflow.steps):
        lines.append("You'll review what each agent writes before anything uses it.")
    return "\n".join(lines)


def _kind(step: Step) -> str:
    return "writes" if step.capability == ASK else step.capability


# --- running ---


class AgentAsker:
    """Makes an agent's "ask" step: one model call with the agent's own instructions. Waits
    until no chat reply is being worked on, so agents never hold up the user's chat."""

    def __init__(
        self,
        inference_provider: IInferenceProvider,
        model: str,
        personas: dict[str, AgentPersona],
        think: bool | None = False,
        wait_for_chat: Callable[[], Any] | None = None,
        lessons: Callable[[str], list[str]] | None = None,
    ) -> None:
        self.inference_provider = inference_provider
        # Lessons the user approved for an agent (Phase 8 reflection), added to its prompt.
        self.lessons = lessons
        self.model = model
        self.personas = personas
        self.think = think
        self.wait_for_chat = wait_for_chat

    def __call__(self, agent: str, task: str) -> str:
        persona = self.personas.get(agent)
        if persona is None:
            raise ValueError(f"There's no '{agent}' agent.")
        if self.wait_for_chat is not None:
            self.wait_for_chat()
        system_prompt = (
            persona.prompt
            + "\n\nYou are one of several agents working on a goal for the user. The user "
            "reviews what you write before anyone uses it. Reply with your work only.\n"
            + UNTRUSTED_RULE
        )
        lessons = self.lessons(agent) if self.lessons is not None else []
        if lessons:
            system_prompt += "\n\nLessons from your past work, approved by the user:\n" + "\n".join(
                f"- {lesson}" for lesson in lessons
            )
        response = self.inference_provider.generate(
            InferenceRequest(
                model=self.model,
                system_prompt=system_prompt,
                messages=[{"role": "user", "content": task}],
                temperature=0.3,
                max_tokens=persona.max_tokens or ASK_MAX_TOKENS,
                think=self.think,
            )
        )
        text = response.assistant_message.strip()
        if not text:
            raise ValueError("The agent wrote nothing.")
        return text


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
    if status == "command_failed":
        return "The command ran but failed (see its output). Fix the cause, then Retry or Skip."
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
        ask: Callable[[str, str], str] | None = None,
        workspace_dir: str | None = None,
    ) -> None:
        self.command_bus = command_bus
        self.store = store
        self.event_bus = event_bus
        # Runs an agent's "ask" step (AgentAsker). None: such steps fail.
        self.ask = ask
        # Where sandbox folders are made for delegated workflows.
        self.workspace_dir = workspace_dir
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
        if self.workspace_dir is not None and any(s.agent for s in steps):
            try:
                os.makedirs(os.path.join(self.workspace_dir, wf.sandbox), exist_ok=True)
            except OSError as e:
                self.logger.error(f"Couldn't make the sandbox folder for {wf.id}: {e}")
        with self._lock:
            self._workflows[wf.id] = wf
            self._changed(wf, status_changed=True)
        self._queue.put(wf.id)
        return wf

    def control(
        self,
        workflow_id: str,
        action: str,
        step_id: str | None = None,
        text: str | None = None,
    ) -> None:
        """pause, resume, abort, retry (a failed step), skip (a failed or pending step),
        approve (an agent's output, as written or replaced by text) or reject (it).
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
            elif action in ("retry", "skip", "approve", "reject"):
                step = wf.step(step_id or "")
                if step is None:
                    raise ValueError("No such step.")
                if action in ("approve", "reject"):
                    if step.status != REVIEW:
                        raise ValueError(
                            "Only an agent's output waiting for review can be approved or rejected."
                        )
                    if action == "approve" and step.capability == HANDOFF:
                        # The output was the prompt for Claude; Claude's answer replaces it
                        # (empty: Claude found nothing to change).
                        step.status, step.output = DONE, (text or "")[:ASK_MAX_CHARS]
                        edited = False
                    elif action == "approve":
                        edited = text is not None and text != step.output
                        step.status = DONE
                        step.output = (text if text is not None else step.output or "")[
                            :ASK_MAX_CHARS
                        ]
                        wf.note(
                            f"You approved step {step.step_id}"
                            + (" with your edits." if edited else ".")
                        )
                        if step.agent:
                            self._publish_message(wf, step)
                    else:
                        step.status, step.error = FAILED, "You rejected what the agent wrote."
                        step.hint = "Retry to have the agent try again, or Skip it."
                        wf.note(f"You rejected step {step.step_id}.")
                    if wf.status == REVIEW:
                        if action == "approve":
                            wf.status, run = RUNNING, True
                        else:
                            wf.status = FAILED
                elif action == "retry":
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
                if wf.status == FAILED and action in ("retry", "skip"):
                    wf.status, run = RUNNING, True
            elif action == "claude":
                step = wf.step(step_id or "")
                if step is None or step.status != FAILED:
                    raise ValueError("Only a failed step can be handed to Claude.")
                self._to_claude(wf, step)
                if wf.status == FAILED:
                    wf.status, run = RUNNING, True
            else:
                raise ValueError(f"Unknown workflow action: {action!r}.")
            self._changed(wf, status_changed=wf.status != old_status)
        if run:
            self._queue.put(workflow_id)

    def pause_running(self) -> int:
        """Pauses every running workflow (the stop key); a step that's running finishes first.
        Returns how many were paused. Resume them in the Workflows panel."""
        with self._lock:
            running = [wf.id for wf in self._workflows.values() if wf.status == RUNNING]
        paused = 0
        for workflow_id in running:
            try:
                self.control(workflow_id, "pause")
                paused += 1
            except ValueError:
                pass  # It finished or changed in the meantime.
        return paused

    def _publish_message(self, wf: Workflow, step: Step) -> None:
        """Sends an approved agent output to the agents of the steps that use it."""
        if self.event_bus is None:
            return
        readers = [s.agent for s in wf.steps if step.step_id in s.depends_on and s.agent]
        self.event_bus.publish(
            Event(
                name="Agent.Message",
                subsystem="agents",
                data={
                    "workflow_id": wf.id,
                    "step_id": step.step_id,
                    "from": step.agent,
                    "to": list(dict.fromkeys(readers)),
                    "content": step.output,
                },
            )
        )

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
                outputs["sandbox"] = wf.sandbox
                # An agent (or Claude) gets a tool's output labelled as outside text, so
                # instructions hidden in a file or a command's output aren't followed.
                # Agents' own outputs were reviewed by the user, so they go in as they are.
                tool_steps = (
                    {s.step_id for s in wf.steps if s.capability not in (ASK, HANDOFF)}
                    if step.capability in (ASK, HANDOFF)
                    else set()
                )

                def fill(m: re.Match[str]) -> str:
                    name = m.group(1)
                    text = outputs.get(name, "")
                    if name in tool_steps and text:
                        return untrusted(f"output of step {name}", text)
                    return text

                arguments = {
                    k: VARIABLE.sub(fill, v) if isinstance(v, str) else v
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
                if ok and step.capability in (ASK, HANDOFF):
                    # Nothing an agent writes is used until the user has reviewed it; a Claude
                    # hand-off waits for the user to paste Claude's answer.
                    limit = HANDOFF_MAX_CHARS if step.capability == HANDOFF else ASK_MAX_CHARS
                    step.status, step.output, step.error = REVIEW, text[:limit], None
                    wf.note(
                        f"Step {step.step_id}: copy the prompt to Claude and paste its answer."
                        if step.capability == HANDOFF
                        else f"The {step.agent} agent finished step {step.step_id}; review it."
                    )
                    if wf.status == RUNNING:
                        wf.status = REVIEW
                        self._changed(wf, status_changed=True)
                        return
                elif ok:
                    step.status, step.output, step.error = DONE, text[:MAX_OUTPUT_CHARS], None
                    wf.note(f"Step {step.step_id} done.")
                elif status == "command_failed" and self._repair(wf, step, text):
                    pass
                elif status in ("error", "tool_error") and step.attempts <= AUTO_RETRIES:
                    step.status, step.error = PENDING, text
                    wf.note(f"Step {step.step_id} failed ({text}); trying it once more.")
                else:
                    step.status, step.error, step.hint = FAILED, text, _hint(status, text)
                    if step.repair_to and any(s.capability == HANDOFF for s in wf.steps):
                        step.hint = (
                            "The Coder couldn't fix it. Ask Claude to finish it, or Retry, "
                            "Skip or Abort."
                        )
                    wf.note(f"Step {step.step_id} failed: {text}")
                    if wf.status == RUNNING:
                        wf.status = FAILED
                        self._changed(wf, status_changed=True)
                        return
                self._changed(wf)

    def _repair(self, wf: Workflow, step: Step, failure: str) -> bool:
        """Sends a failed check back to the agent step it names (repair_to) with the failure
        as feedback, and queues the steps from there to this one again. False when the step
        has no repair or none left."""
        target = wf.step(step.repair_to) if step.repair_to else None
        if target is None or step.repairs_left <= 0:
            return False
        step.repairs_left -= 1
        first, last = wf.steps.index(target), wf.steps.index(step)
        for s in wf.steps[first : last + 1]:
            s.status, s.output, s.error, s.hint = PENDING, None, None, None
            s.started_at = s.finished_at = None
        target.feedback = failure[:MAX_OUTPUT_CHARS]
        wf.note(
            f"Step {step.step_id} failed; sending the errors back to step {target.step_id} "
            f"({step.repairs_left} more tries after this one)."
        )
        return True

    def _to_claude(self, wf: Workflow, failed: Step) -> None:
        """Hands a failed step to Claude: the next hand-off step (or, if it comes after the
        last one, that one again) gets the failure, and the steps in between are skipped."""
        position, failure = wf.steps.index(failed), failed.error or ""
        later = [s for s in wf.steps[position + 1 :] if s.capability == HANDOFF]
        earlier = [s for s in wf.steps[:position] if s.capability == HANDOFF]
        if later:
            handoff = later[0]
            for s in wf.steps[position : wf.steps.index(handoff)]:
                if s.status not in (DONE, SKIPPED):
                    s.status, s.output, s.hint = SKIPPED, "", None
                    s.finished_at = time.time()
        elif earlier:
            handoff = earlier[-1]
            for s in wf.steps[wf.steps.index(handoff) : position + 1]:
                s.status, s.output, s.error, s.hint = PENDING, None, None, None
                s.started_at = s.finished_at = None
        else:
            raise ValueError("This workflow has no step that hands over to Claude.")
        handoff.feedback = failure[:MAX_OUTPUT_CHARS]
        wf.note(f"Handing step {failed.step_id}'s failure to Claude (step {handoff.step_id}).")

    def _execute(
        self, wf: Workflow, step: Step, arguments: dict[str, Any]
    ) -> tuple[bool, str, str]:
        """Runs one step through the command bus (or, for "ask", the agent). Returns (ok,
        output or error, status)."""
        if step.capability == HANDOFF:
            prompt = str(arguments.get("task", ""))
            if step.feedback:
                prompt += (
                    "\n\nVulcan's own agents couldn't get it to pass. The last failure:\n"
                    + step.feedback
                )
            # The leak guard: the prompt is for claude.ai, so secrets are hidden first.
            return True, mask(prompt), "ok"
        if step.capability == ASK:
            if self.ask is None or step.agent is None:
                return False, "Agents can't run here.", "unimplemented"
            task = str(arguments.get("task", ""))
            if step.feedback:
                task += (
                    "\n\nYour last attempt failed these checks. Fix every problem and reply "
                    "with your whole answer again:\n" + step.feedback
                )
            try:
                return True, self.ask(step.agent, task), "ok"
            except Exception as e:
                return False, f"The {step.agent} agent couldn't do it: {e}", "error"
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
        if isinstance(output, AskModel) and output.shown:
            # The tool's plain-text form (such as web search results), as for a tool the model
            # picks: workflows make no extra model call to answer its prompt.
            output = output.shown
        if not isinstance(output, str | int | float):
            return False, "This tool's output needs the model, which workflows don't call.", "x"
        text = str(output)
        # Tools report their own problems as text ("Error: ...", "Refused: ...").
        if text.startswith("Error"):
            return False, text, "tool_error"
        if text.startswith("Refused"):
            return False, text, "tool_refused"
        # A command that ran but failed (shell.run reports "exit code N" first).
        exit_code = re.match(r"exit code (-?\d+)", text)
        if exit_code and exit_code.group(1) != "0":
            return False, text, "command_failed"
        return True, text, status
