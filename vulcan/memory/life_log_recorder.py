"""Writes Vulcan's milestones to the Life Log (Constitution, Article VIII).

The Life Log is a record of what Vulcan did and decided, not a debug log and not the chat
transcript (that is saved separately). It listens on the event bus for:

- a capability that ran, or was refused or failed (and why);
- a memory the Memory Council saved or updated, or a turn it gave up extracting from;
- a new summary of past conversations (memory consolidation);
- a workflow that started, paused, stopped on a failed step, finished or was aborted;
- an agent's output the user approved, passed on to the agents that use it.

Chat replies themselves aren't logged. Writes go through `run` (a background worker of their
own), so logging never delays a reply, and a slow memory extraction never delays the log.
"""

from collections.abc import Callable
from typing import Any

from vulcan.core.event_bus import IEventBus
from vulcan.events import Event
from vulcan.memory.interfaces import ILifeLogMemory
from vulcan.utils.logging import get_logger
from vulcan.utils.privacy import mask

logger = get_logger("life_log")


class LifeLogRecorder:
    def __init__(
        self,
        event_bus: IEventBus,
        life_log: ILifeLogMemory,
        run: Callable[[Callable[[], None]], Any],
    ) -> None:
        self.life_log = life_log
        self.run = run
        event_bus.subscribe("Command.Executed", self._on_command_executed)
        event_bus.subscribe("Capability.ExecutionFailed", self._on_capability_failed)
        event_bus.subscribe("MemoryStored", self._on_memory_saved)
        event_bus.subscribe("MemoryUpdated", self._on_memory_saved)
        event_bus.subscribe("Memory.ExtractionAbandoned", self._on_extraction_abandoned)
        event_bus.subscribe("Memory.Consolidated", self._on_consolidated)
        event_bus.subscribe("Workflow.StatusChanged", self._on_workflow)
        event_bus.subscribe("Agent.Message", self._on_agent_message)

    def record(
        self,
        subsystem: str,
        action: str,
        result: str,
        summary: str,
        correlation_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Queues one Life Log entry. Never raises: a failed log write mustn't break a turn.
        Secrets (keys, codes, card numbers, passwords) are hidden before it's written."""
        action, summary = mask(action), mask(summary)
        metadata = {k: mask(v) if isinstance(v, str) else v for k, v in (metadata or {}).items()}

        def write() -> None:
            try:
                self.life_log.log_event(
                    subsystem, action, result, summary, correlation_id, metadata or {}
                )
            except Exception as e:
                logger.error(f"Couldn't write Life Log entry {action!r}: {e}")

        try:
            self.run(write)
        except RuntimeError:
            write()  # The background worker has shut down: write it here instead.

    def _on_command_executed(self, event: Event) -> None:
        capability = event.data.get("capability")
        if event.data.get("command") != "ExecuteCapability" or not capability:
            return
        by_model = event.data.get("chosen_by_model") is True
        self.record(
            "capabilities",
            f"Ran {capability}",
            "ok",
            str(event.data.get("summary") or "")
            or f"The '{capability}' capability ran" + (", picked by Vulcan." if by_model else "."),
            event.correlation_id,
            {"capability": capability, "chosen_by_model": by_model},
        )

    def _on_capability_failed(self, event: Event) -> None:
        capability = event.data.get("capability", "?")
        reason = str(event.data.get("reason", ""))
        self.record(
            "capabilities",
            f"Did not run {capability}",
            "refused",
            reason or f"The '{capability}' capability didn't run.",
            event.correlation_id,
            {"capability": capability, "session_id": event.data.get("session_id")},
        )

    def _on_memory_saved(self, event: Event) -> None:
        title = event.data.get("title", "?")
        updated = event.name == "MemoryUpdated"
        self.record(
            "memory",
            f"{'Updated' if updated else 'Saved'} memory: {title}",
            "ok",
            f"The Memory Council {'updated' if updated else 'saved'} '{title}' "
            f"(version {event.data.get('version', 1)}).",
            event.correlation_id,
            {"uuid": event.data.get("uuid"), "version": event.data.get("version")},
        )

    def _on_extraction_abandoned(self, event: Event) -> None:
        self.record(
            "memory",
            "Gave up extracting memories from a turn",
            "abandoned",
            "Memory extraction for one turn failed too many times, so it was dropped.",
            event.correlation_id,
            dict(event.data),
        )

    def _on_consolidated(self, event: Event) -> None:
        self.record(
            "memory",
            "Updated the conversation summary",
            "ok",
            f"Folded the latest {event.data.get('turns', '?')} turns into the summary of past "
            "conversations.",
            event.correlation_id,
            dict(event.data),
        )

    def _on_workflow(self, event: Event) -> None:
        status = str(event.data.get("status", "?"))
        goal = str(event.data.get("goal", ""))
        verb = {
            "running": "Running",
            "paused": "Paused",
            "failed": "Stopped on a failed step in",
            "review": "Waiting for your review in",
            "done": "Finished",
            "aborted": "Aborted",
        }.get(status, status)
        self.record(
            "workflows",
            f"{verb} workflow: {goal[:60]}",
            status,
            f"Workflow '{goal}' is now {status}.",
            event.correlation_id,
            {"workflow_id": event.data.get("workflow_id")},
        )

    def _on_agent_message(self, event: Event) -> None:
        sender = str(event.data.get("from") or "?")
        readers = [str(r) for r in event.data.get("to") or []]
        self.record(
            "agents",
            f"Passed the {sender} agent's work on"
            + (f" to {', '.join(readers)}" if readers else ""),
            "ok",
            f"You approved what the {sender} agent wrote in step {event.data.get('step_id')}.",
            event.correlation_id,
            {"workflow_id": event.data.get("workflow_id"), "step_id": event.data.get("step_id")},
        )
