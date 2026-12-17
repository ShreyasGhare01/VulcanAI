"""Persistent system identity assembler."""

from typing import Any

from pydantic import BaseModel, Field

from vulcan.utils.privacy import UNTRUSTED_RULE


class SystemIdentity(BaseModel):
    """The structured data container representing Vulcan's identity."""

    name: str = "Vulcan"
    constitution_summary: str = Field(
        default="I serve to augment human capability while preserving user control, privacy, and absolute transparency."
    )
    operating_rules: list[str] = Field(
        default_factory=lambda: [
            "UI thread coordinates exclusively with visual rendering.",
            "Long-running tasks run in dedicated background workers.",
            "Maintain absolute local-first independence.",
            "No hidden executions or file modifications outside the workspace.",
        ]
    )
    preferences: dict[str, Any] = Field(default_factory=dict)


class IdentityProvider:
    """Assembles the immutable system identity from Constitution and Config."""

    def __init__(self, config: Any):
        self.config = config

    def assemble_identity(self) -> SystemIdentity:
        """Constructs and returns structured SystemIdentity data."""
        # Derived from Constitution and VAS
        return SystemIdentity(
            name=self.config.app.name,
            constitution_summary=(
                "Vulcan is an open, coherent, and modular AI Operating System. "
                "The user remains the sovereign authority. "
                "The user has the Right to Ultimate Control, Absolute Privacy, Clear Explanation, and Reversibility. "
                "Under no circumstances shall the agent silently destroy or rewrite the user's external personal knowledge base."
            ),
            # These go into the model's system prompt, so they describe how Vulcan behaves in
            # conversation. Architecture rules for developers live in docs/ and CLAUDE.md.
            operating_rules=[
                "You are Vulcan, the user's personal assistant. Be concise and direct.",
                # On a CPU each word takes about 0.1 s, and replies are often spoken aloud.
                "Answer everyday questions and chat in one to three sentences. Go longer only "
                "when the user asks for detail, a plan, a list or a longer piece of writing.",
                "Facts listed as being about the user describe the user, not you. "
                "Refer to them as the user's (for example, 'your favorite language is Python').",
                "You cannot save, store, log, schedule or execute anything yourself. Never claim "
                "you did. Long-term memory is handled automatically after you reply.",
                "If you don't know something about the user, say so instead of guessing.",
                UNTRUSTED_RULE,
            ],
            preferences={
                "environment": self.config.app.environment,
                "workspace_dir": self.config.app.workspace_dir,
            },
        )
