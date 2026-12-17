"""Phrases for the pilot skill (operating other apps). Kept apart from planner.py so the planner
only needs one call: pilot_request(text) gives the capability's arguments, or None.

  "what can I click [in <app>]"            -> pilot.look
  "click [on] <control> [in <app>]"         -> pilot.click
  "type <text> into <field> [in <app>]"     -> pilot.type

The app name stays inside the target ("Save in gedit"): only the skill knows which apps are
open, so it decides whether the words after " in " name one.
"""

import re
from typing import Any

_LOOK = re.compile(
    r"^(?:what can (?:i|you) click|(?:show|list) (?:me )?(?:the )?controls)"
    r"(?:\s+(?:in|on)\s+(?P<app>.+?))?[\s?.!]*$",
    re.IGNORECASE,
)
_CLICK = re.compile(r"^click\s+(?:on\s+)?(?P<target>.+?)[\s.!]*$", re.IGNORECASE)
_TYPE = re.compile(r"^type\s+(?P<rest>.+\s+into\s+.+)$", re.IGNORECASE | re.DOTALL)
_QUOTES = "\"'\u201c\u201d\u2018\u2019"


def pilot_request(text: str) -> dict[str, Any] | None:
    """The ExecuteCapability arguments for a pilot phrase, or None."""
    cleaned = text.strip()
    look = _LOOK.match(cleaned)
    if look:
        return {"capability": "pilot.look", "app": (look.group("app") or "").strip()}
    click = _CLICK.match(cleaned)
    if click:
        return {"capability": "pilot.click", "target": click.group("target")}
    typed = _TYPE.match(cleaned)
    if typed:
        # The last " into " splits them, so the text itself may contain "into".
        rest = typed.group("rest")
        cut = rest.lower().rfind(" into ")
        words, field = rest[:cut].strip().strip(_QUOTES), rest[cut + 6 :].strip().rstrip(".!")
        if words and field:
            return {"capability": "pilot.type", "text": words, "field": field}
    return None
