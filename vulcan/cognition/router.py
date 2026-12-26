"""Cognitive Router (traffic controller) managing cognitive loop orchestration and state transitions."""

import re
import threading
import time
from collections.abc import Callable, Generator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from vulcan.agents.framework import ITool
from vulcan.agents.personas import AgentPersona
from vulcan.cognition.context import ContextAssemblyPipeline, ContextPiece
from vulcan.cognition.models import (
    AssistantMessage,
    CognitiveState,
    ConversationTurn,
    DecisionType,
    PlannerDecision,
    UserMessage,
)
from vulcan.cognition.planner import CLAUDE_CAPABILITY, Planner
from vulcan.cognition.prompt_builder import PromptBuilder
from vulcan.cognition.quick import answer_quick
from vulcan.cognition.session import SessionManager
from vulcan.cognition.workflows import (
    PlanError,
    WorkflowCoordinator,
    build_plan_request,
    describe_plan,
    develop_plan,
    parse_plan,
)
from vulcan.core.command import Command
from vulcan.core.command_bus import ICommandBus
from vulcan.core.event_bus import IEventBus
from vulcan.core.exceptions import ModelError, ModelInterrupted, ReplyStopped
from vulcan.core.models import AskModel
from vulcan.events import Event
from vulcan.services.inference import IInferenceProvider, InferenceRequest, ToolCall
from vulcan.utils.logging import get_logger
from vulcan.utils.privacy import mask

# Memory extraction only keeps what users say about themselves, so a message without any of
# these words ("What's the capital of Australia?") gets no extraction call. On a CPU that call
# takes about 5 s, and a reply asked for meanwhile has to wait for it.
SELF_WORDS = re.compile(
    # Not "me" alone: "tell me a joke" says nothing about the user, but "call me Shrey" does.
    r"\b(i|i'm|im|i've|i'd|i'll|call me|my|mine|myself|we|we're|our|ours|us|remember)\b",
    re.IGNORECASE,
)
# How many times background model work gives way to a chat reply before it's dropped.
MAX_INTERRUPTIONS = 20
# How much of Claude's answer the local model sees in later messages: on a CPU, every 1,000
# characters add about 5 s to each reply. The user and the saved chat keep the whole answer.
CLAUDE_HISTORY_CHARS = 600
# With summary_when_idle, the conversation summary waits for a pause this long after a reply.
SUMMARY_QUIET_SECONDS = 60.0
# Shown in the HUD when a reply has to wait for background work to stop.
SUMMARY_LABEL = "Reading chat history"
MEMORY_LABEL = "Saving a memory"


def may_state_facts(user_input: str) -> bool:
    """True if the message could tell Vulcan something about the user."""
    return SELF_WORDS.search(user_input.replace("’", "'")) is not None


@dataclass
class _Turn:
    """Everything one cycle of the loop carries between planning and completion."""

    session: Any
    session_id: str
    correlation_id: str
    user_input: str
    user_msg: UserMessage
    start_time: float
    context_pieces: list[ContextPiece]
    system_instructions: str
    decision: PlannerDecision
    # Tools offered to the model this turn: function name -> (capability, argument names).
    offered: dict[str, tuple[str, set[str]]] = field(default_factory=dict)
    # Set when a typed command's tool returned AskModel: the model answers this prompt instead
    # of the user's message, and the reply goes to memory only if the tool allows it.
    model_prompt: str | None = None
    remember_reply: bool = True
    max_tokens: int | None = None
    # Text shown after the model's answer to model_prompt (AskModel.footer).
    reply_footer: str = ""


class CognitiveRouter:
    """The core traffic controller of the Vulcan Cognitive Loop and State Machine."""

    def __init__(
        self,
        session_manager: SessionManager,
        context_pipeline: ContextAssemblyPipeline,
        prompt_builder: PromptBuilder,
        inference_provider: IInferenceProvider,
        planner: Planner,
        command_bus: ICommandBus,
        event_bus: IEventBus,
        memory_manager: Any = None,
        disable_thinking: bool = True,
        temperature: float = 0.7,
        tools: Callable[[], list[ITool]] | None = None,
        workflows: WorkflowCoordinator | None = None,
        personas: dict[str, AgentPersona] | None = None,
    ):
        self.session_manager = session_manager
        self.context_pipeline = context_pipeline
        self.prompt_builder = prompt_builder
        self.inference_provider = inference_provider
        self.planner = planner
        self.command_bus = command_bus
        self.event_bus = event_bus
        self.memory_manager = memory_manager
        self.disable_thinking = disable_thinking
        # For chat replies; the Settings module can change it while Vulcan runs.
        self.temperature = temperature
        # The tools the model may pick right now (those of enabled skills). None offers none.
        self.tools = tools
        # Runs the workflows that "plan: <goal>" creates. None: planning isn't available.
        self.workflows = workflows
        # The agents "delegate: <goal>" can give steps to.
        self.personas = personas or {}
        # Reminders, timers and the morning brief (a ReminderService); set by build_core().
        self.reminders: Any = None
        # ListService (vulcan/services/lists.py), set by build_core().
        self.lists: Any = None
        # Adds the chat and what Vulcan knows to a question for Claude; set by the bridge.
        self.claude_prompt: Callable[[str], str] | None = None
        # Clear while a chat turn is being worked on; agents wait for it before their own
        # model calls, so they never hold up a reply that hasn't started.
        self.idle = threading.Event()
        self.idle.set()
        self.logger = get_logger("cognitive_router")
        # Memory extraction runs here, after the reply is returned, so it never delays the user.
        # One worker keeps memory writes in order.
        self._memory_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="memory")
        self._memory_tasks: list[Future[Any]] = []
        # What the background work running now is doing, for the HUD ("Reading chat history").
        self.background_label: str | None = None
        # True: the conversation summary is made once the user has paused for
        # SUMMARY_QUIET_SECONDS, so it never makes a reply wait (HUD Settings, saved in
        # <workspace>/chat_settings.json). False: right after the reply that made it due.
        self.summary_when_idle = False
        self._summary_timer: threading.Timer | None = None

    def _transition_state(
        self, state: CognitiveState, session_id: str, correlation_id: str
    ) -> None:
        """Helper to log and publish transitions on the Event Bus."""
        self.logger.debug(f"[Session: {session_id}] Transitioned to state: {state.value}")
        self.event_bus.publish(
            Event(
                name="Cognition.StateChanged",
                subsystem="cognition",
                data={"session_id": session_id, "state": state.value},
                correlation_id=correlation_id,
            )
        )

    def process_input(self, user_input: str) -> str:
        """Executes a single cycle of the cognitive loop and returns the whole reply."""
        turn = self._begin_turn(user_input)

        text = self._non_model_reply(turn)
        reply_generated = False
        prompt_tokens = 0
        completion_tokens = 0
        latency_ms = 0.0

        if text is None:
            # DIRECT_RESPONSE or similar -> generate response from LLM
            try:
                req = self._build_request(turn)
                response = self.inference_provider.generate(req)
                text = response.assistant_message
                reply_generated = True
                if turn.reply_footer and not response.tool_calls:
                    text += turn.reply_footer
                if response.tool_calls:
                    text += self._tool_part(text, self._run_model_tool(turn, response.tool_calls))
                    # The reply is the tool's output, not something the model said.
                    reply_generated = False
                reply_generated = reply_generated and turn.remember_reply

                prompt_tokens = response.metrics.prompt_tokens
                completion_tokens = response.metrics.completion_tokens
                latency_ms = response.metrics.latency_ms

                # Transition: UPDATING_SESSION
                self._transition_state(
                    CognitiveState.UPDATING_SESSION, turn.session_id, turn.correlation_id
                )
                turn.session.update_metrics(prompt_tokens, completion_tokens, latency_ms)

            except Exception as e:
                self.logger.error(f"Inference execution failed: {e}")
                text = f"Error generating response: {e}"

        self._finish_turn(turn, text, reply_generated, prompt_tokens, completion_tokens)
        return text

    def process_input_stream(self, user_input: str) -> Generator[str, None, None]:
        """Runs one cycle of the cognitive loop, yielding the reply as text chunks.

        Same rules as process_input: one model call, thinking off, memory extraction in the
        background once the reply is complete, and error/status text never sent to memory.
        Replies that don't come from the model (e.g. "Local model unavailable") are yielded
        as a single chunk. If the model fails, the turn is recorded and ModelError is raised
        after any chunks already yielded. If the caller stops early (closes the generator),
        the turn is still recorded and the user's message still goes to memory.
        """
        turn = self._begin_turn(user_input)

        text = self._non_model_reply(turn)
        if text is not None:
            self._finish_turn(turn, text, reply_generated=False)
            yield text
            return

        parts: list[str] = []
        prompt_tokens = 0
        completion_tokens = 0
        completed = False
        used_tool = False
        error: Exception | None = None
        try:
            req = self._build_request(turn)
            tool_calls: list[ToolCall] = []
            for chunk in self.inference_provider.stream(req):
                if chunk.metrics is not None:
                    prompt_tokens = chunk.metrics.prompt_tokens
                    completion_tokens = chunk.metrics.completion_tokens
                tool_calls += chunk.tool_calls
                if chunk.content:
                    parts.append(chunk.content)
                    yield chunk.content
            if tool_calls:
                tool_part = self._tool_part("".join(parts), self._run_model_tool(turn, tool_calls))
                parts.append(tool_part)
                used_tool = True
                yield tool_part
            elif turn.reply_footer:
                parts.append(turn.reply_footer)
                yield turn.reply_footer
            completed = True
        except ReplyStopped:
            # The user stopped it: handled like a reply the caller stopped reading.
            self.logger.info("Reply stopped by the user.")
        except Exception as e:
            self.logger.error(f"Streaming inference failed: {e}")
            error = e
        finally:
            # Runs on success, on error and when the consumer closes the generator early.
            reply = "".join(parts)
            if completed:
                latency_ms = (time.perf_counter() - turn.start_time) * 1000.0
                self._transition_state(
                    CognitiveState.UPDATING_SESSION, turn.session_id, turn.correlation_id
                )
                turn.session.update_metrics(prompt_tokens, completion_tokens, latency_ms)
                # A tool's output isn't something the model said; don't extract memories from it.
                self._finish_turn(
                    turn,
                    reply,
                    not used_tool and turn.remember_reply,
                    prompt_tokens,
                    completion_tokens,
                )
            elif error is not None:
                self._finish_turn(turn, f"Error generating response: {error}", False)
            else:
                # Stopped early: keep the partial reply in the session, but don't extract
                # memories from a reply that was cut off.
                self._finish_turn(turn, reply, False)

        if error is not None:
            raise ModelError(f"Error generating response: {error}") from error

    def _begin_turn(self, user_input: str) -> "_Turn":
        """Records the user message, builds context and the prompt, and plans the turn."""
        session = self.session_manager.get_active_session()
        assert session is not None
        session_id = session.session_id

        # Generate a unique Correlation ID for tracing this interaction run
        correlation_id = str(uuid4())

        self.idle.clear()
        # Transition: RECEIVING_INPUT
        self._transition_state(CognitiveState.RECEIVING_INPUT, session_id, correlation_id)

        # Add user message to session
        user_msg = UserMessage(content=user_input)
        session.add_message(user_msg)

        # 1. Fire Event: Inference.Started
        self.event_bus.publish(
            Event(
                name="Inference.Started",
                subsystem="cognition",
                data={"session_id": session_id, "user_input": user_input},
                correlation_id=correlation_id,
            )
        )

        start_time = time.perf_counter()

        # An instant command ("volume up") never reaches the model, so it skips the context
        # (memory search, vault notes, prompt): that would be most of its time.
        instant = self.planner.instant_decision(user_input)
        context_pieces: list[ContextPiece] = []
        system_instructions = ""
        if instant is None:
            # 2. Transition: BUILDING_CONTEXT
            self._transition_state(CognitiveState.BUILDING_CONTEXT, session_id, correlation_id)
            context_pieces = self.context_pipeline.assemble(session_id, user_input=user_input)

            # 3. Transition: CONSTRUCTING_PROMPT
            self._transition_state(CognitiveState.CONSTRUCTING_PROMPT, session_id, correlation_id)
            system_instructions = self.prompt_builder.build_prompt_sequence(
                context_pieces, session.history[:-1], user_input
            )

        # 4. Transition: PLANNING
        self._transition_state(CognitiveState.PLANNING, session_id, correlation_id)
        decision: PlannerDecision
        if instant is not None:
            decision = instant
        else:
            capabilities_piece = next((p for p in context_pieces if p.type == "capabilities"), None)
            caps = capabilities_piece.content if capabilities_piece else {}
            decision = self.planner.make_decision(user_input, caps)

        # 5. Publish planning completion
        self.event_bus.publish(
            Event(
                name="Planning.Completed",
                subsystem="cognition",
                data={
                    "session_id": session_id,
                    "decision_type": decision.decision_type.value,
                    "reasoning": decision.reasoning,
                },
                correlation_id=correlation_id,
            )
        )

        return _Turn(
            session=session,
            session_id=session_id,
            correlation_id=correlation_id,
            user_input=user_input,
            user_msg=user_msg,
            start_time=start_time,
            context_pieces=context_pieces,
            system_instructions=system_instructions,
            decision=decision,
        )

    def _non_model_reply(self, turn: "_Turn") -> str | None:
        """Returns the reply for decisions answered without the chat reply call, or None. Also
        None when a typed command's tool returned AskModel: the model then answers its prompt.
        Planning a workflow makes this message's one model call here."""
        decision = turn.decision
        if decision.decision_type == DecisionType.SCHEDULE_TASK:
            if decision.arguments.get("develop") is True:
                return self._develop(str(decision.arguments.get("goal", "")))
            return self._plan_workflow(
                turn,
                str(decision.arguments.get("goal", "")),
                decision.arguments.get("agents") is True,
            )
        if decision.decision_type == DecisionType.REMINDERS:
            if self.reminders is None:
                return "Reminders aren't available here."
            return str(self.reminders.handle(decision.arguments))
        if decision.decision_type == DecisionType.QUICK_ANSWER:
            return answer_quick(decision.arguments)
        if decision.decision_type == DecisionType.LISTS:
            if self.lists is None:
                return "Lists aren't available here."
            return str(self.lists.handle(decision.arguments))
        if decision.decision_type == DecisionType.MODEL_UNAVAILABLE:
            return "Local model unavailable. Please verify Ollama is running."
        if decision.decision_type == DecisionType.REJECT_REQUEST:
            return f"Request Rejected: {decision.reasoning}"
        if decision.decision_type == DecisionType.EXECUTE_CAPABILITY:
            # Transition: DISPATCHING_COMMAND
            self._transition_state(
                CognitiveState.DISPATCHING_COMMAND, turn.session_id, turn.correlation_id
            )

            # Construct a domain-oriented command to route via the Command Bus
            cmd_name = decision.capability_name or "ExecuteCapability"
            cmd_payload = decision.arguments
            cmd_payload["session_id"] = turn.session_id
            if cmd_payload.get("capability") == CLAUDE_CAPABILITY:
                # The final text, secrets hidden, so the approval shows exactly what is sent.
                text = str(cmd_payload["prompt"])
                if cmd_payload.pop("with_chat", False) and self.claude_prompt is not None:
                    text = self.claude_prompt(text)
                cmd_payload["prompt"] = mask(text)

            try:
                cmd = Command(name=cmd_name, payload=cmd_payload)
                self.logger.info(f"Dispatching capability command to command bus: {cmd_name}")

                # Execute on Command Bus. The handler checks the skill's permissions.
                result = self.command_bus.execute(cmd)
                if isinstance(result, dict) and result.get("status") == "ok":
                    output = result.get("output")
                    if isinstance(output, AskModel):
                        # The model answers from the tool's output in this turn's one call.
                        turn.model_prompt = output.prompt
                        turn.remember_reply = output.remember
                        turn.max_tokens = output.max_tokens
                        turn.reply_footer = output.footer
                        return None
                return self._capability_reply(cmd_payload.get("capability"), result)
            except Exception as e:
                return f"Failed to execute command '{cmd_name}': {e}"
        return None

    def _develop(self, goal: str) -> str:
        """Starts "develop: <goal>": a fixed plan, so no model call in this turn; the agents'
        own calls come later, in the background."""
        if self.workflows is None:
            return "Workflows aren't available here."
        missing = [a for a in ("coder", "tester", "writer") if a not in (self.personas or {})]
        if missing:
            return f"Developing needs the {', '.join(missing)} agents, which aren't there."
        enabled = {t.name for t in (self.tools() if self.tools else [])}
        if "dev.sandbox" not in enabled:
            return (
                "Enable the 'developer' skill in the HUD toolbox first. Every step it takes "
                "asks you before it runs."
            )
        return describe_plan(self.workflows.start(goal, develop_plan(goal)))

    def _plan_workflow(self, turn: "_Turn", goal: str, use_agents: bool = False) -> str:
        """Plans a workflow for the goal in one model call (no chat context, to keep it quick),
        starts it, and returns the plan as the reply. Only enabled skills' tools are offered.
        With use_agents, each step goes to an agent persona, which can also write text."""
        if self.workflows is None:
            return "Workflows aren't available here."
        if use_agents and not self.personas:
            return "There are no agents to delegate to."
        tools = [t for t in (self.tools() if self.tools else []) if t.parameters is not None]
        if not tools and not use_agents:
            return (
                "There's nothing to plan with yet: enable a skill in the HUD toolbox first. "
                "Plans only use enabled skills."
            )
        self._transition_state(
            CognitiveState.INFERENCE_RUNNING, turn.session_id, turn.correlation_id
        )
        agents = self.personas if use_agents else None
        request = build_plan_request(
            goal,
            tools,
            turn.session.active_model,
            False if self.disable_thinking else None,
            agents,
        )
        try:
            response = self.inference_provider.generate(request)
            steps = parse_plan(response.assistant_message, tools, agents)
        except PlanError as e:
            return f"Couldn't make a plan: {e}"
        except Exception as e:
            self.logger.error(f"Planning failed: {e}")
            return f"Couldn't make a plan: {e}"
        return describe_plan(self.workflows.start(goal, steps))

    @staticmethod
    def _capability_reply(capability: Any, result: Any) -> str:
        """Turns a capability command's result into the text shown to the user."""
        if not isinstance(result, dict):
            return f"Ran {capability}."
        if result.get("status") == "ok":
            output = result.get("output", "")
            if isinstance(output, AskModel):
                # No model call is left to answer it (the model picked this tool itself).
                return output.shown or output.summary
            return str(output)
        if result.get("status") == "refused":
            return f"Not allowed: {result.get('message')}"
        if result.get("status") == "unimplemented":
            return f"{capability} isn't implemented yet."
        return f"{capability} failed: {result.get('message', result.get('status'))}"

    def _offer_tools(self, offered: dict[str, tuple[str, set[str]]]) -> list[dict[str, Any]]:
        """The tools the model may call this turn, in Ollama's format, recorded in offered."""
        specs: list[dict[str, Any]] = []
        for tool in self.tools() if self.tools is not None else []:
            parameters = tool.parameters
            if parameters is None:
                continue
            # Function names can't contain dots everywhere: filesystem.read -> filesystem_read.
            function_name = tool.name.replace(".", "_")
            offered[function_name] = (tool.name, set(parameters.get("properties", {})))
            specs.append(
                {
                    "type": "function",
                    "function": {
                        "name": function_name,
                        "description": tool.description,
                        "parameters": parameters,
                    },
                }
            )
        return specs

    def _run_model_tool(self, turn: "_Turn", calls: list[ToolCall]) -> str:
        """Runs the first tool the model asked for, through the command bus, so the permission
        gate decides (and asks the user) exactly as for a typed command. Returns the text to
        show. Only one tool runs per message: there is no second model call to use its output."""
        call = calls[0]
        offered = turn.offered.get(call.name)
        if offered is None:
            return f"The model asked for a tool that isn't available: {call.name}."
        capability, argument_names = offered
        self._transition_state(
            CognitiveState.DISPATCHING_COMMAND, turn.session_id, turn.correlation_id
        )
        # Only the tool's declared arguments: the model can't set the internal fields.
        payload: dict[str, Any] = {k: v for k, v in call.arguments.items() if k in argument_names}
        payload.update(capability=capability, session_id=turn.session_id, chosen_by_model=True)
        try:
            result = self.command_bus.execute(Command(name="ExecuteCapability", payload=payload))
        except Exception as e:
            return f"Failed to run {capability}: {e}"
        text = self._capability_reply(capability, result)
        if isinstance(result, dict) and result.get("status") == "ok":
            text = f"Used {capability}:\n{text}"
        if len(calls) > 1:
            text += f"\n(The model asked for {len(calls)} tools; only the first one ran.)"
        return text

    @staticmethod
    def _tool_part(said: str, tool_text: str) -> str:
        """The tool's result as it follows the model's own words (if it said anything)."""
        return f"\n\n{tool_text}" if said.strip() else tool_text

    def _build_request(self, turn: "_Turn") -> InferenceRequest:
        """Builds the single chat request for this turn."""
        # Transition: GENERATING_RESPONSE
        self._transition_state(
            CognitiveState.GENERATING_RESPONSE, turn.session_id, turn.correlation_id
        )
        formatted_messages = self.prompt_builder.format_messages_for_provider(
            system_prompt=turn.system_instructions,
            conversation_history=turn.session.history[:-1],
            current_user_input=turn.model_prompt or turn.user_input,
            message_context=self.prompt_builder.message_context(turn.context_pieces),
        )

        # Transition: INFERENCE_RUNNING
        self._transition_state(
            CognitiveState.INFERENCE_RUNNING, turn.session_id, turn.correlation_id
        )

        return InferenceRequest(
            model=turn.session.active_model,
            system_prompt=turn.system_instructions,
            messages=formatted_messages,
            temperature=self.temperature,
            max_tokens=turn.max_tokens,
            think=False if self.disable_thinking else None,
            # No tools when answering a tool's output: one tool per message.
            tools=(
                None if turn.model_prompt is not None else self._offer_tools(turn.offered) or None
            ),
        )

    def _finish_turn(
        self,
        turn: "_Turn",
        final_assistant_text: str,
        reply_generated: bool,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        """Records the turn, publishes completion events and queues memory extraction.

        reply_generated is True only when the model actually produced the reply (not an
        error or status message).
        """
        session = turn.session
        session_id = turn.session_id
        correlation_id = turn.correlation_id
        start_time = turn.start_time

        # Complete turn tracking
        kept = final_assistant_text
        if (
            turn.decision.arguments.get("capability") == CLAUDE_CAPABILITY
            and len(kept) > CLAUDE_HISTORY_CHARS
        ):
            kept = kept[:CLAUDE_HISTORY_CHARS].rstrip() + " [...]"
        assistant_msg = AssistantMessage(content=kept)
        session.add_message(assistant_msg)

        conv_turn = ConversationTurn(
            user_message=turn.user_msg,
            assistant_message=assistant_msg,
            metrics={
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "latency_ms": (time.perf_counter() - start_time) * 1000.0,
                # Long-term memories that were put into this turn's prompt.
                "memory_hits": sum(
                    1 for p in turn.context_pieces if p.type == "long_term_knowledge"
                ),
                # Notes from the user's personal vault that were put into this turn's prompt.
                "vault_notes": len(
                    {p.metadata.get("path") for p in turn.context_pieces if p.type == "vault_note"}
                ),
            },
            latency_ms=(time.perf_counter() - start_time) * 1000.0,
            planner_decision=turn.decision.decision_type.value,
            context_provider_count=len(turn.context_pieces),
            token_usage=prompt_tokens + completion_tokens,
            model_name=session.active_model,
            execution_duration_ms=(time.perf_counter() - start_time) * 1000.0,
        )
        session.add_turn(conv_turn)
        self._save_transcript(turn, final_assistant_text)

        # 7. Fire response generation complete events
        self.event_bus.publish(
            Event(
                name="Inference.Completed",
                subsystem="cognition",
                data={
                    "session_id": session_id,
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                },
                correlation_id=correlation_id,
            )
        )
        self.event_bus.publish(
            Event(
                name="Response.Generated",
                subsystem="cognition",
                data={"session_id": session_id, "content": final_assistant_text},
                correlation_id=correlation_id,
            )
        )

        # 8. Hand the turn to the Memory Council in the background. Not for a typed command
        # ("git status", "plan: ..."): it holds nothing to remember, and its extraction call would
        # hold up the next reply on a CPU for up to a minute.
        command = turn.decision.decision_type in (
            DecisionType.EXECUTE_CAPABILITY,
            DecisionType.SCHEDULE_TASK,
            DecisionType.REMINDERS,
            DecisionType.QUICK_ANSWER,
            DecisionType.LISTS,
        )
        if self.memory_manager and not command:
            self._memory_tasks = [t for t in self._memory_tasks if not t.done()]
            if may_state_facts(turn.user_input):
                self._memory_tasks.append(
                    self._memory_executor.submit(
                        self._extract_memories,
                        session_id,
                        turn.user_input,
                        # Status and error text isn't something Vulcan said; don't extract it.
                        final_assistant_text if reply_generated else "",
                        correlation_id,
                    )
                )
            # Then, every few turns, fold the latest turns into the conversation summary.
            summarizer = getattr(self.memory_manager, "summarizer", None)
            if summarizer is not None:
                self._queue_summary(summarizer.summarize_if_due)

        # Transition: COMPLETED
        self._transition_state(CognitiveState.COMPLETED, session_id, correlation_id)

        # Transition: IDLE
        self._transition_state(CognitiveState.IDLE, session_id, correlation_id)
        self.idle.set()

    def _save_transcript(self, turn: "_Turn", assistant_text: str) -> None:
        """Saves the exchange as shown to the user, so the chat survives a restart."""
        if not self.memory_manager:
            return
        try:
            self.memory_manager.get_conversation_memory().record_turn(
                turn.session_id, turn.session.active_model, turn.user_input, assistant_text
            )
        except Exception as e:
            # A failed save must not cost the user their reply.
            self.logger.error(f"Saving the conversation turn failed: {e}")

    def _extract_memories(
        self,
        session_id: str,
        user_input: str,
        assistant_response: str,
        correlation_id: str,
    ) -> None:
        try:
            self.logger.info("Invoking Memory Council to evaluate and extract facts...")
            self._when_chat_idle(
                lambda: self.memory_manager.council.evaluate_and_process(
                    session_id=session_id,
                    user_input=user_input,
                    assistant_response=assistant_response,
                    correlation_id=correlation_id,
                )
            )
        except Exception as e:
            self.logger.error(f"Memory Council processing failed: {e}")

    def _when_chat_idle(self, fn: Callable[[], Any], label: str = MEMORY_LABEL) -> Any:
        """Runs background model work while no reply is being made. When a message comes in
        meanwhile, the model call stops (ModelInterrupted) and fn runs again after the reply.
        label says what it's doing, for a reply that has to wait for it to stop."""
        for _ in range(MAX_INTERRUPTIONS):
            self.idle.wait()
            self.background_label = label
            try:
                return fn()
            except ModelInterrupted:
                self.logger.info("Background model work gave way to a reply; trying again.")
            finally:
                self.background_label = None
        self.logger.warning("Background model work kept giving way to replies; dropped.")
        return None

    def run_in_background(self, fn: Any, label: str = MEMORY_LABEL) -> None:
        """Runs fn on the memory worker, after any memory work already queued."""

        def guarded() -> None:
            try:
                self._when_chat_idle(fn, label)
            except Exception as e:
                self.logger.error(f"Background memory task failed: {e}")

        self._memory_tasks.append(self._memory_executor.submit(guarded))

    def _queue_summary(self, summarize: Callable[[], Any]) -> None:
        """Queues the conversation summary check: now, or with summary_when_idle once the user
        has paused for SUMMARY_QUIET_SECONDS (each new reply starts the wait again)."""
        if self._summary_timer is not None:
            self._summary_timer.cancel()
            self._summary_timer = None
        if not self.summary_when_idle:
            self.run_in_background(summarize, SUMMARY_LABEL)
            return

        def when_quiet() -> None:
            try:
                self.run_in_background(summarize, SUMMARY_LABEL)
            except RuntimeError:  # shut down meanwhile: it's still due next time
                pass

        timer = threading.Timer(SUMMARY_QUIET_SECONDS, when_quiet)
        timer.daemon = True
        timer.start()
        self._summary_timer = timer

    def waiting_on(self) -> str | None:
        """What a reply starting now has to wait for (a background model call that is being
        stopped), or None when the model is free."""
        if getattr(self.inference_provider, "background_running", False):
            return self.background_label
        return None

    def warm_up(self) -> None:
        """Has Ollama load the model and read the system prompt (and tool list) now, so the
        first reply only reads the new message: about 2 s instead of 8 s on a CPU. One
        background request with a one-token answer, which nobody sees."""
        session = self.session_manager.get_active_session()
        if session is None:
            return
        pieces = self.context_pipeline.assemble(session.session_id, user_input="")
        self.inference_provider.generate(
            InferenceRequest(
                model=session.active_model,
                system_prompt=self.prompt_builder.build_prompt_sequence(pieces, [], ""),
                messages=[{"role": "user", "content": "Hi"}],
                max_tokens=1,
                think=False if self.disable_thinking else None,
                tools=self._offer_tools({}) or None,
                metadata={"background": True},
            )
        )

    def wait_for_background_tasks(self, timeout: float | None = None) -> None:
        """Blocks until queued memory extraction has finished (used by tests and shutdown)."""
        for task in list(self._memory_tasks):
            task.result(timeout=timeout)
        self._memory_tasks = [t for t in self._memory_tasks if not t.done()]

    def shutdown(self) -> None:
        """Finishes pending memory work and stops the background worker. A summary still
        waiting for a pause is left for next time (it's still due then)."""
        if self._summary_timer is not None:
            self._summary_timer.cancel()
        self._memory_executor.shutdown(wait=True)
