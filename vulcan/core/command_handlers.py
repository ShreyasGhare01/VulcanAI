"""Default lightweight handlers for domain-oriented system/capability commands."""

from collections.abc import Callable, Mapping
from typing import Any

from vulcan.core.command import Command
from vulcan.core.command_bus import ICommandBus
from vulcan.core.event_bus import IEventBus
from vulcan.core.permissions import PermissionGate
from vulcan.events import Event

# A tool takes the command's arguments and returns its result.
Tool = Callable[[dict[str, Any]], Any]
# Asks the user to approve one use of a consequential capability; blocks until answered.
# Takes (capability, consequential permissions, arguments); returns (approved, reason).
Approver = Callable[[str, list[str], dict[str, Any]], tuple[bool, str]]


class SystemCommandHandler:
    """Standard system and capability command coordinator."""

    def __init__(
        self,
        command_bus: ICommandBus,
        event_bus: IEventBus,
        gate: PermissionGate | None = None,
        tools: Mapping[str, Tool] | None = None,
        approver: Approver | None = None,
    ):
        self.command_bus = command_bus
        self.event_bus = event_bus
        self.gate = gate
        self.tools = tools or {}
        self.approver = approver

    def initialize_standard_handlers(self) -> None:
        """Registers handlers for core domain actions."""
        self.command_bus.register_handler("ExecuteCapability", self.handle_execute_capability)
        self.command_bus.register_handler("ShutdownSystem", self.handle_shutdown_system)

    def handle_execute_capability(self, command: Command) -> Any:
        """Runs a capability's tool, but only if the permission gate allows it.

        This is the one place tools are run, so the check holds whatever front end (or
        script) sent the command. Without a gate, nothing runs.
        """
        session_id = command.payload.get("session_id", "default")
        capability_name = command.payload.get("capability", "unknown")

        reason: str | None = "No permission gate is configured."
        if self.gate is not None:
            reason = self.gate.check(capability_name)
        if reason is None and capability_name not in self.tools:
            reason = "CapabilityNotImplemented"
        if reason is None and self.gate is not None:
            reason = self._ask_approval(capability_name, dict(command.payload))

        if reason is not None:
            self._publish_failed(session_id, capability_name, reason)
            status = "unimplemented" if reason == "CapabilityNotImplemented" else "refused"
            return {"status": status, "capability": capability_name, "message": reason}

        try:
            output = self.tools[capability_name](dict(command.payload))
        except Exception as e:
            self._publish_failed(session_id, capability_name, str(e))
            return {"status": "error", "capability": capability_name, "message": str(e)}

        self.event_bus.publish(
            Event(
                name="Command.Executed",
                subsystem="orchestrator",
                data={"command": "ExecuteCapability", "capability": capability_name},
            )
        )
        return {"status": "ok", "capability": capability_name, "output": output}

    def _ask_approval(self, capability_name: str, payload: dict[str, Any]) -> str | None:
        """None if the capability may run; otherwise why not. Nothing is approved
        automatically: without an approver a consequential capability is refused."""
        assert self.gate is not None
        consequential = self.gate.approval_needed(capability_name)
        if not consequential:
            return None
        if self.approver is None:
            return f"'{capability_name}' needs your approval, and there's no way to ask for it."
        arguments = {k: v for k, v in payload.items() if k not in ("capability", "session_id")}
        approved, why = self.approver(capability_name, consequential, arguments)
        return None if approved else f"'{capability_name}' was not run: {why}"

    def _publish_failed(self, session_id: str, capability_name: str, reason: str) -> None:
        self.event_bus.publish(
            Event(
                name="Capability.ExecutionFailed",
                subsystem="orchestrator",
                data={"session_id": session_id, "capability": capability_name, "reason": reason},
            )
        )

    def handle_shutdown_system(self, _command: Command) -> Any:
        """Fires safe shutdown logic."""
        self.event_bus.publish(
            Event(
                name="System.Stopped",
                subsystem="core",
                data={"reason": "User requested shutdown command."},
            )
        )
        self.event_bus.publish(
            Event(
                name="Command.Executed",
                subsystem="orchestrator",
                data={"command": "ShutdownSystem"},
            )
        )
        return {"status": "shutting_down"}
