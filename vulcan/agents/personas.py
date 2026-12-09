"""Agent personas (ROADMAP Phase 6): specialists such as the Coder or the Tech Writer, each a
JSON file in vulcan/agents/personas/ with its own instructions and the capabilities it may use.

An agent's capabilities only narrow what it can do: a capability still has to belong to an
enabled skill, and still goes through the permission gate and approvals when it runs. Adding an
agent means dropping a JSON file into the folder; like skills, there is no list to edit.
"""

import json
import re
from pathlib import Path

from pydantic import BaseModel, ValidationError, field_validator

from vulcan.utils.logging import get_logger

PERSONAS_DIR = Path(__file__).parent / "personas"
logger = get_logger("agents")


class AgentPersona(BaseModel):
    name: str
    title: str
    prompt: str
    capabilities: list[str]
    # The most an agent may write in one "ask" step (tokens); None means the default.
    max_tokens: int | None = None

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", value):
            raise ValueError("an agent name is lowercase letters, digits and _")
        return value

    @field_validator("capabilities")
    @classmethod
    def _dotted(cls, values: list[str]) -> list[str]:
        for v in values:
            if not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", v):
                raise ValueError(f"capability {v!r} isn't '<area>.<action>'")
        return values


def load_personas(folder: Path = PERSONAS_DIR) -> dict[str, AgentPersona]:
    """Every valid persona in the folder, by name. A broken file or one whose name doesn't
    match its file name is logged and left out."""
    personas: dict[str, AgentPersona] = {}
    for path in sorted(folder.glob("*.json")):
        try:
            persona = AgentPersona.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, ValidationError) as e:
            logger.error(f"Agent persona {path.name} is invalid, left out: {e}")
            continue
        if persona.name != path.stem:
            logger.error(f"Agent persona {path.name} is named {persona.name!r}; left out.")
            continue
        personas[persona.name] = persona
    return personas
