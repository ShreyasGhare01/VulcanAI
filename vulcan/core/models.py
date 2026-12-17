"""Strongly-typed Pydantic domain models for Vulcan AI OS."""

import re
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator

# Manifest versions this Vulcan understands.
SUPPORTED_MANIFEST_VERSIONS = {1}
_SKILL_NAME = re.compile(r"[a-z][a-z0-9_-]*")
# "<area>.<action>", e.g. "filesystem.read". Used for permissions and capability names.
_DOTTED_NAME = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")
# "<module>:<function>" inside the skill's folder, e.g. "skill:create_skill".
_ENTRY_POINT = re.compile(r"[a-z_][a-z0-9_]*:[a-z_][a-z0-9_]*")


class HealthState(StrEnum):
    """Supported service lifecycle health states."""

    ONLINE = "Online"
    OFFLINE = "Offline"
    DEGRADED = "Degraded"
    INITIALIZING = "Initializing"
    STOPPING = "Stopping"


class HealthStatus(BaseModel):
    """Service health state reporting container."""

    status: HealthState
    message: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


class SkillManifest(BaseModel):
    """Pydantic validation schema for Skill manifests."""

    manifest_version: int = 1
    name: str
    version: str
    author: str
    description: str
    required_permissions: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    exposed_capabilities: list[str] = Field(default_factory=list)
    minimum_vulcan_version: str = "0.1.0"
    # The function in the skill's folder that builds its code ("<module>:<function>"). Without
    # one, the skill's capabilities are listed but have nothing to run.
    entry_point: str | None = None

    @field_validator("entry_point")
    @classmethod
    def _valid_entry_point(cls, value: str | None) -> str | None:
        if value is not None and not _ENTRY_POINT.fullmatch(value):
            raise ValueError(
                "entry_point must look like '<module>:<function>', e.g. 'skill:create_skill'"
            )
        return value

    @field_validator("manifest_version")
    @classmethod
    def _known_version(cls, value: int) -> int:
        if value not in SUPPORTED_MANIFEST_VERSIONS:
            raise ValueError(
                f"manifest_version {value} isn't supported (supported: "
                f"{sorted(SUPPORTED_MANIFEST_VERSIONS)})"
            )
        return value

    @field_validator("name")
    @classmethod
    def _valid_name(cls, value: str) -> str:
        if not _SKILL_NAME.fullmatch(value):
            raise ValueError("name must be lowercase letters, digits, '_' or '-'")
        return value

    @field_validator("required_permissions", "exposed_capabilities")
    @classmethod
    def _dotted_names(cls, values: list[str]) -> list[str]:
        for value in values:
            if not _DOTTED_NAME.fullmatch(value):
                raise ValueError(f"{value!r} must look like '<area>.<action>', e.g. 'files.read'")
        if len(set(values)) != len(values):
            raise ValueError("entries must not repeat")
        return values


class CapabilityStability(StrEnum):
    """Stability flag for registered capabilities."""

    EXPERIMENTAL = "Experimental"
    STABLE = "Stable"
    DEPRECATED = "Deprecated"


class Capability(BaseModel):
    """Metadata representing a registered capability."""

    name: str
    version: str = "0.1.0"
    description: str
    provider: str
    required_permissions: list[str] = Field(default_factory=list)
    stability: CapabilityStability = CapabilityStability.STABLE
    tags: list[str] = Field(default_factory=list)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)


class ModelInfo(BaseModel):
    """Model information descriptor."""

    name: str
    version: str | None = None
    size_bytes: int | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class AgentInfo(BaseModel):
    """Agent runtime descriptor metadata."""

    agent_id: str
    role: str
    status: str
    capabilities: list[str] = Field(default_factory=list)


class TaskInfo(BaseModel):
    """Task metadata descriptor."""

    id: str
    name: str
    status: str
    assigned_agent: str | None = None


class AskModel(BaseModel):
    """A tool result for the model to answer from, instead of text shown to the user as-is.

    The router sends `prompt` in place of the user's message in that turn's one model call (with
    no tools offered), so a typed command such as "read my screen" still costs a single call.
    `summary` says what the tool did, for the Life Log. Unless `remember` is True, nothing from
    the reply goes to long-term memory (the prompt may hold private text, such as the screen's).
    """

    prompt: str
    summary: str
    remember: bool = False
    # Longest answer, in tokens (None: no limit). On a CPU each token takes about 0.1 s.
    max_tokens: int | None = None
    # Shown after the model's answer, as-is (such as the links a web search answer came from).
    footer: str = ""
    # Shown as-is in place of an answer when no model call is left for the prompt: a tool the
    # model picked itself runs after the turn's one call. Empty: the summary is shown.
    shown: str = ""
