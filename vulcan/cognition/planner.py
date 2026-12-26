"""Rule-based planner deciding how the cognitive loop handles each message."""

import re
from typing import Any

from vulcan.cognition.instant import parse_instant
from vulcan.cognition.models import DecisionType, PlannerDecision
from vulcan.cognition.pilot_phrases import pilot_request
from vulcan.cognition.quick import parse_quick
from vulcan.services.inference import IInferenceProvider
from vulcan.services.lists import parse_command as parse_list
from vulcan.services.reminders import parse_command as parse_reminder
from vulcan.services.weather import parse_request as parse_weather

CLAUDE_CAPABILITY = "claude.ask"
# Phrases that ask Vulcan to read the screen. A question can follow after ":" (or ",").
SCREEN_PHRASES = (
    "read my screen",
    "read the screen",
    "explain my screen",
    "explain the screen",
    "look at my screen",
    "what's on my screen",
    "what is on my screen",
    "what am i looking at",
)


# "explain my clipboard[: question]", "summarize my clipboard", "translate my clipboard to Hindi".
_CLIPBOARD = re.compile(
    r"^(?:(?:hey|ok|okay)\s+)?(?:vulcan[,\s]+)?(?:please\s+)?"
    r"(?:(read|explain|summari[sz]e|translate|check|look at)\s+(?:my|the)\s+clipboard"
    r"|what(?:'s| is)\s+(?:on|in)\s+(?:my|the)\s+clipboard|what did i (?:just )?copy)"
    r"(.*)$",
    re.IGNORECASE | re.DOTALL,
)


def clipboard_request(text: str) -> str | None:
    """The question if text asks about the clipboard ("" for the default), otherwise None."""
    m = _CLIPBOARD.match(text.strip().replace("\u2019", "'"))
    if not m:
        return None
    verb = (m[1] or "").lower()
    rest = m[2].strip()
    if rest and rest[0] in ":,":
        rest = rest[1:].strip()
    elif rest.strip("?.! "):
        # "translate my clipboard to Hindi", "summarize my clipboard in 2 lines"
        if not re.match(r"(?:to|into|in|for|as)\b", rest, re.IGNORECASE):
            return None
    else:
        rest = ""
    if verb.startswith("summar"):
        return f"Summarize it {rest}".strip() if rest else "Summarize it briefly."
    if verb == "translate":
        return f"Translate it {rest}".strip() if rest else "Translate it to English."
    return rest


# "ask claude: <question>", or "ask claude about this chat[: question]" to include the chat.
_CLAUDE = re.compile(
    r"^(?:(?:hey|ok|okay)\s+)?(?:vulcan[,\s]+)?(?:please\s+)?ask claude(?=[\s:,.?!]|$)"
    r"(\s+(?:with|about)\s+(?:this|the|our|my)\s+(?:chat|conversation)(?=\s*(?:[:,]|[.?!]*$)))?"
    r"[\s:,]*(.*)$",
    re.IGNORECASE | re.DOTALL,
)
PICK_UP = "Please pick up this conversation and help me with my last question."


def claude_decision(text: str) -> PlannerDecision | None:
    """The decision if text asks Vulcan to ask Claude, otherwise None."""
    m = _CLAUDE.match(text.strip())
    if not m:
        return None
    question = m[2].strip()
    if not question.strip(".?! "):
        if not m[1]:
            return PlannerDecision(
                decision_type=DecisionType.REJECT_REQUEST,
                reasoning="Say it as 'ask claude: <question>'.",
            )
        question = PICK_UP
    return PlannerDecision(
        decision_type=DecisionType.EXECUTE_CAPABILITY,
        capability_name="ExecuteCapability",
        arguments={
            "capability": CLAUDE_CAPABILITY,
            "prompt": question,
            "with_chat": m[1] is not None,
        },
        reasoning="Heuristic mapped user intent directly to claude.ask.",
    )


def _screen_request(text: str) -> str | None:
    """The question if text asks to read the screen ("" for none), otherwise None."""
    lowered = text.lower().replace("\u2019", "'")
    for phrase in SCREEN_PHRASES:
        if not lowered.startswith(phrase):
            continue
        rest = text[len(phrase) :].strip()
        if not rest.strip("?.!"):
            return ""
        if rest[0] in ":,":
            return rest[1:].strip()
    return None


class Planner:
    """Routes messages with deterministic rules; anything unmatched is answered directly."""

    def __init__(self, inference_provider: IInferenceProvider):
        self.inference_provider = inference_provider

    @staticmethod
    def instant_decision(user_input: str) -> PlannerDecision | None:
        """The decision for an instant command ("volume up", "open firefox"), a quick answer
        ("what's 15% of 240", "5 miles in km", "what time is it") or a list command ("add milk
        to my shopping list") or a question for Claude ("ask claude: ..."), or None. These need no chat context and no model call
        (vulcan/cognition/instant.py, quick.py, vulcan/services/lists.py)."""
        claude = claude_decision(user_input)
        if claude is not None:
            return claude
        arguments = parse_instant(user_input)
        if arguments is None:
            quick = parse_quick(user_input)
            if quick is not None:
                return PlannerDecision(
                    decision_type=DecisionType.QUICK_ANSWER,
                    arguments=quick,
                    reasoning=f"Quick answer ({quick['action']}), worked out without the model.",
                )
            list_command = parse_list(user_input)
            if list_command is not None:
                return PlannerDecision(
                    decision_type=DecisionType.LISTS,
                    arguments=list_command,
                    reasoning=f"List command ({list_command['action']}).",
                )
            return None
        return PlannerDecision(
            decision_type=DecisionType.EXECUTE_CAPABILITY,
            capability_name="ExecuteCapability",
            arguments=arguments,
            reasoning=f"Instant command mapped to {arguments['capability']}.",
        )

    def make_decision(
        self, user_input: str, capabilities: dict[str, Any] | None = None
    ) -> PlannerDecision:
        """Determines the immediate orchestrator action (DirectResponse, ExecuteCapability, etc.)."""
        _ = capabilities  # Reserved for tool selection in the skills framework.
        # --- 1. Deterministic Rule Engine (Heuristics First) ---
        cleaned = user_input.strip()
        if not cleaned:
            return PlannerDecision(
                decision_type=DecisionType.REJECT_REQUEST,
                reasoning="Empty input request received.",
            )

        # Instant commands: volume, media, brightness, lock, open/close an app.
        instant = self.instant_decision(cleaned)
        if instant is not None:
            return instant

        # UI commands / diagnostics commands
        if cleaned.lower() in ("shutdown", "shutdown system", "poweroff"):
            return PlannerDecision(
                decision_type=DecisionType.DEFER_EXECUTION,
                capability_name="ShutdownSystem",
                reasoning="User issued direct system shutdown command.",
            )

        if cleaned.lower() in ("diagnostics", "status", "system status"):
            return PlannerDecision(
                decision_type=DecisionType.DIRECT_RESPONSE,
                reasoning="Heuristics identified diagnostic query. Please review the visual panels.",
            )

        # Check for simple file reads / workspace actions
        if cleaned.lower().startswith("read file") or cleaned.lower().startswith("view file"):
            # Mock or direct mapping to a capability
            return PlannerDecision(
                decision_type=DecisionType.EXECUTE_CAPABILITY,
                capability_name="ExecuteCapability",
                arguments={"capability": "filesystem.read", "path": cleaned.split(" ", 2)[-1]},
                reasoning="Heuristic mapped user intent directly to filesystem.read.",
            )

        # Writing: "write file <path>: <text>" creates a file, "append to file <path>: <text>"
        # adds to one. The capability handler asks the user to approve each write.
        for prefix, mode in (("write file ", "create"), ("append to file ", "append")):
            if cleaned.lower().startswith(prefix):
                path, sep, text = cleaned[len(prefix) :].partition(": ")
                if not sep:
                    path, sep, text = cleaned[len(prefix) :].partition("\n")
                if not sep or not path.strip() or not text.strip():
                    return PlannerDecision(
                        decision_type=DecisionType.REJECT_REQUEST,
                        reasoning=f"Say it as '{prefix.strip()} <path>: <text>'.",
                    )
                return PlannerDecision(
                    decision_type=DecisionType.EXECUTE_CAPABILITY,
                    capability_name="ExecuteCapability",
                    arguments={
                        "capability": "filesystem.write",
                        "path": path.strip(),
                        "text": text,
                        "mode": mode,
                    },
                    reasoning=f"Heuristic mapped user intent directly to filesystem.write ({mode}).",
                )

        # Git (read-only): "git status|log|branches [repo]".
        for verb in ("status", "log", "branches"):
            phrase = f"git {verb}"
            if cleaned.lower() == phrase or cleaned.lower().startswith(phrase + " "):
                return PlannerDecision(
                    decision_type=DecisionType.EXECUTE_CAPABILITY,
                    capability_name="ExecuteCapability",
                    arguments={"capability": f"git.{verb}", "repo": cleaned[len(phrase) :].strip()},
                    reasoning=f"Heuristic mapped user intent directly to git.{verb}.",
                )

        # Terminal: "run command: <command>". The capability handler asks the user to approve it.
        if cleaned.lower().startswith("run command:"):
            command = cleaned[len("run command:") :].strip()
            if not command:
                return PlannerDecision(
                    decision_type=DecisionType.REJECT_REQUEST,
                    reasoning="Say it as 'run command: <command>'.",
                )
            return PlannerDecision(
                decision_type=DecisionType.EXECUTE_CAPABILITY,
                capability_name="ExecuteCapability",
                arguments={"capability": "shell.run", "command": command},
                reasoning="Heuristic mapped user intent directly to shell.run.",
            )

        # Vault: "add to note <path>: <text>" appends to a note in the user's Obsidian vault.
        # The capability handler asks the user to approve it.
        if cleaned.lower().startswith("add to note "):
            note, sep, text = cleaned[len("add to note ") :].partition(": ")
            if not sep or not note.strip() or not text.strip():
                return PlannerDecision(
                    decision_type=DecisionType.REJECT_REQUEST,
                    reasoning="Say it as 'add to note <path>: <text>'.",
                )
            return PlannerDecision(
                decision_type=DecisionType.EXECUTE_CAPABILITY,
                capability_name="ExecuteCapability",
                arguments={"capability": "vault.append", "note": note.strip(), "text": text},
                reasoning="Heuristic mapped user intent directly to vault.append.",
            )

        # Web search: "search the web for <words>" reads results from SearXNG (or opens the browser). The
        # capability handler asks the user to approve it.
        for prefix in ("search the web for ", "search google for "):
            if cleaned.lower().startswith(prefix):
                return PlannerDecision(
                    decision_type=DecisionType.EXECUTE_CAPABILITY,
                    capability_name="ExecuteCapability",
                    arguments={"capability": "web.search", "query": cleaned[len(prefix) :]},
                    reasoning="Heuristic mapped user intent directly to web.search.",
                )

        # Screen: "read my screen" (optionally ": <question>") reads the window in front and the
        # model explains it. The capability handler asks the user to approve each read.
        screen_question = _screen_request(cleaned)
        if screen_question is not None:
            return PlannerDecision(
                decision_type=DecisionType.EXECUTE_CAPABILITY,
                capability_name="ExecuteCapability",
                arguments={"capability": "screen.read", "question": screen_question},
                reasoning="Heuristic mapped user intent directly to screen.read.",
            )

        # Clipboard: "explain my clipboard[: question]" reads the copied text and the model
        # explains it. Read-only, so an enabled clipboard skill runs it without a pop-up.
        clipboard_question = clipboard_request(cleaned)
        if clipboard_question is not None:
            return PlannerDecision(
                decision_type=DecisionType.EXECUTE_CAPABILITY,
                capability_name="ExecuteCapability",
                arguments={"capability": "clipboard.read", "question": clipboard_question},
                reasoning="Heuristic mapped user intent directly to clipboard.read.",
            )

        # Reminders, timers and the morning brief: "remind me in 10 minutes to ...", "set a timer
        # for 5 minutes", "list reminders", "morning brief". No model call, so they work offline.
        # Weather ("what's the weather", "will it rain tomorrow") goes the same way, answered by
        # the WeatherService from Open-Meteo without a model call.
        reminder = parse_weather(cleaned) or parse_reminder(cleaned)
        if reminder is not None:
            return PlannerDecision(
                decision_type=DecisionType.REMINDERS,
                arguments=reminder,
                reasoning=f"Heuristic mapped user intent to reminders ({reminder['action']}).",
            )

        # Pilot: "click <control> [in <app>]", "type <text> into <field>", "what can I click".
        # Operates another app; the capability handler asks the user to approve each step.
        pilot = pilot_request(cleaned)
        if pilot is not None:
            return PlannerDecision(
                decision_type=DecisionType.EXECUTE_CAPABILITY,
                capability_name="ExecuteCapability",
                arguments=pilot,
                reasoning=f"Heuristic mapped user intent directly to {pilot['capability']}.",
            )

        # Workflows: "plan: <goal>" makes one model call that plans the steps; they then run
        # without further model calls (vulcan/cognition/workflows.py).
        # "delegate: <goal>" does the same with agent personas (Phase 6): each step goes to an
        # agent, and agents may write text in model calls of their own, in the background.
        # "develop: <goal>" (Phase 7) runs a fixed plan: agents build a new skill in a sandbox.
        for prefix in ("plan:", "workflow:", "delegate:", "develop:"):
            if cleaned.lower().startswith(prefix):
                goal = cleaned[len(prefix) :].strip()
                if not goal:
                    return PlannerDecision(
                        decision_type=DecisionType.REJECT_REQUEST,
                        reasoning=f"Say it as '{prefix} <goal>'.",
                    )
                if not self.inference_provider.is_online():
                    return PlannerDecision(
                        decision_type=DecisionType.MODEL_UNAVAILABLE,
                        reasoning="Local model provider is offline; it's needed to plan.",
                    )
                return PlannerDecision(
                    decision_type=DecisionType.SCHEDULE_TASK,
                    arguments={
                        "goal": goal,
                        "agents": prefix == "delegate:",
                        "develop": prefix == "develop:",
                    },
                    reasoning="Heuristic mapped user intent to planning a workflow.",
                )

        # --- 2. Default: answer directly ---
        # There is no LLM planning call: on CPU-only hardware every model call costs seconds,
        # so each message gets exactly one (the reply). When enabled skills offer tools, the
        # model may pick one in that same call (native tool calling, see the router).
        if not self.inference_provider.is_online():
            return PlannerDecision(
                decision_type=DecisionType.MODEL_UNAVAILABLE,
                reasoning="Local model provider is offline. Falling back gracefully.",
            )

        return PlannerDecision(
            decision_type=DecisionType.DIRECT_RESPONSE,
            reasoning="No rule matched; answering directly.",
        )


class MockPlanner(Planner):
    """Simple offline Mock planner for direct test execution without live model calls."""

    def make_decision(
        self, user_input: str, capabilities: dict[str, Any] | None = None
    ) -> PlannerDecision:
        _ = capabilities
        cleaned = user_input.strip()
        if cleaned.lower() == "test capability":
            return PlannerDecision(
                decision_type=DecisionType.EXECUTE_CAPABILITY,
                capability_name="ExecuteCapability",
                arguments={"capability": "filesystem.read"},
                reasoning="Directly mapped executing mock filesystem capability.",
            )
        return PlannerDecision(
            decision_type=DecisionType.DIRECT_RESPONSE,
            reasoning="Mock direct conversation response.",
        )
