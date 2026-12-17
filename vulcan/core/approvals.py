"""Per-action approval: a consequential capability waits here until the user approves it.

Safe defaults (CLAUDE.md: consequential actions need the user's approval, enforced in the
backend): nothing is approved automatically. The answer is "denied" when no front end is
there to ask, when the user doesn't answer within the timeout, and when Vulcan shuts down
while waiting.
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

# How long an action waits for the user's answer before it's denied.
APPROVAL_TIMEOUT_SECONDS = 60.0

# Delivers a message to the user's front end. Returns False when nobody is there to see it.
Listener = Callable[[dict[str, Any]], bool]


@dataclass
class _Pending:
    request: dict[str, Any]
    answered: threading.Event = field(default_factory=threading.Event)
    approved: bool = False
    reason: str = ""


class ApprovalBroker:
    """Holds approval requests and the user's answers. Thread-safe: requests come from the
    thread running a capability, answers from the front end."""

    def __init__(self, timeout_seconds: float = APPROVAL_TIMEOUT_SECONDS) -> None:
        self.timeout_seconds = timeout_seconds
        self._listener: Listener | None = None
        self._pending: dict[str, _Pending] = {}
        self._lock = threading.Lock()
        self._closed = False

    def set_listener(self, listener: Listener | None) -> None:
        """Sets who asks the user (the bridge). None means nobody can be asked."""
        self._listener = listener

    def request(
        self,
        capability: str,
        permissions: list[str],
        arguments: dict[str, Any],
        chosen_by_model: bool = False,
    ) -> tuple[bool, str]:
        """Asks the user and blocks until they answer, the timeout passes or shutdown.
        chosen_by_model tells the user that Vulcan picked this tool itself.
        Returns (approved, reason)."""
        request_id = uuid4().hex
        request: dict[str, Any] = {
            "request_id": request_id,
            "capability": capability,
            "permissions": list(permissions),
            "arguments": arguments,
            "chosen_by_model": chosen_by_model,
            "timeout_s": self.timeout_seconds,
            "expires_at": time.time() + self.timeout_seconds,
        }
        pending = _Pending(request)
        with self._lock:
            if self._closed:
                return False, "Vulcan is shutting down."
            self._pending[request_id] = pending

        listener = self._listener
        delivered = False
        if listener is not None:
            try:
                delivered = listener({"type": "approval_request", **request})
            except Exception:
                delivered = False
        if not delivered:
            self._finish(request_id, approved=False, reason="no_one_to_ask")
            return False, "No HUD is connected to approve it."

        answered = pending.answered.wait(self.timeout_seconds)
        # An answer that arrives just as the wait ends still counts (_finish only runs once).
        if not answered and self._finish(request_id, approved=False, reason="timeout"):
            return False, f"No answer within {self.timeout_seconds:g} s, so it was denied."
        if pending.approved:
            return True, "Approved."
        if pending.reason == "shutdown":
            return False, "Vulcan shut down before you answered, so it was denied."
        if pending.reason == "stopped":
            return False, "You pressed stop, so it was denied."
        return False, "You denied it."

    def resolve(self, request_id: str, approved: bool) -> bool:
        """Records the user's answer. False if the request is unknown or already answered."""
        return self._finish(request_id, approved=approved, reason="answered")

    def pending_requests(self) -> list[dict[str, Any]]:
        """Requests still waiting, oldest first (so a reloaded HUD can show them again)."""
        with self._lock:
            return [p.request for p in self._pending.values()]

    def deny_all(self, reason: str = "stopped") -> int:
        """Denies every request still waiting (the stop key). New requests are still asked.
        Returns how many were denied."""
        with self._lock:
            ids = list(self._pending)
        return sum(self._finish(request_id, approved=False, reason=reason) for request_id in ids)

    def close(self) -> None:
        """Denies everything still waiting and refuses new requests (shutdown)."""
        with self._lock:
            self._closed = True
            ids = list(self._pending)
        for request_id in ids:
            self._finish(request_id, approved=False, reason="shutdown")

    def _finish(self, request_id: str, approved: bool, reason: str) -> bool:
        with self._lock:
            pending = self._pending.pop(request_id, None)
        if pending is None:
            return False
        pending.approved = approved
        pending.reason = reason
        pending.answered.set()
        listener = self._listener
        if listener is not None:
            try:
                listener(
                    {
                        "type": "approval_resolved",
                        "request_id": request_id,
                        "approved": approved,
                        "reason": reason,
                    }
                )
            except Exception:
                pass
        return True
