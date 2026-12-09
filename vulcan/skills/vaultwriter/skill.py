"""Vault writer skill: adds text to a note in the user's Obsidian vault, after approval.

The rule (CLAUDE.md): read the vault freely, ask before editing, never delete. Its permission
(vault.write) is consequential, so every write waits for the user's Approve in the HUD. It only
appends to a note or creates a new one, and each write is a checked transaction: write a
temporary file, swap it in, read it back, and put the original back if anything is off.
"""

import os
from pathlib import Path
from typing import Any
from uuid import uuid4

from vulcan.agents.framework import ISkill, ITool, SkillContext

MAX_WRITE_CHARS = 5000


class AppendNoteTool(ITool):
    """vault_path: the user's vault, or None when the feature is off."""

    def __init__(self, vault_path: str | None) -> None:
        self.root = Path(vault_path).expanduser().resolve() if vault_path else None

    @property
    def name(self) -> str:
        return "vault.append"

    @property
    def description(self) -> str:
        return (
            "Adds text to the end of a note in the user's Obsidian vault, creating the note if "
            "it doesn't exist. Never changes or deletes existing text."
        )

    @property
    def parameters(self) -> dict[str, Any] | None:
        return {
            "type": "object",
            "properties": {
                "note": {"type": "string", "description": "Note path in the vault, e.g. Inbox.md"},
                "text": {"type": "string", "description": "The text to add."},
            },
            "required": ["note", "text"],
        }

    def _resolve(self, note: str) -> Path | str:
        """The note's real path, or why it's refused."""
        assert self.root is not None
        if not note.lower().endswith(".md"):
            note += ".md"
        target = (self.root / Path(note).expanduser()).resolve()
        if not target.is_relative_to(self.root) or target == self.root:
            return f"Refused: '{note}' is outside the vault."
        if any(part.startswith(".") for part in target.relative_to(self.root).parts):
            return f"Refused: '{note}' is in a hidden folder (such as .obsidian or .git)."
        if target.is_dir():
            return f"Refused: '{note}' is a folder."
        return target

    def execute(self, arguments: dict[str, Any]) -> Any:
        if self.root is None or not self.root.is_dir():
            return "The vault isn't set up. Set VULCAN_KNOWLEDGE_VAULT_PATH and restart Vulcan."
        note = str(arguments.get("note", "")).strip().strip("\"'")
        text = str(arguments.get("text", "")).strip("\n")
        if not note:
            return "Error: no note given."
        if not text.strip():
            return "Error: nothing to add."
        if len(text) > MAX_WRITE_CHARS:
            return f"Refused: that's {len(text)} characters; the limit is {MAX_WRITE_CHARS}."
        target = self._resolve(note)
        if isinstance(target, str):
            return target
        shown = target.relative_to(self.root).as_posix()
        return self._append(target, shown, text)

    @staticmethod
    def _append(target: Path, shown: str, text: str) -> str:
        """Appends text as one checked transaction. Returns what happened."""
        before = target.read_bytes() if target.exists() else None
        old = before or b""
        if not old or old.endswith(b"\n\n"):
            separator = b""
        else:
            separator = b"\n" if old.endswith(b"\n") else b"\n\n"
        expected = old + separator + text.encode("utf-8") + b"\n"

        target.parent.mkdir(parents=True, exist_ok=True)
        # A dot-file in the same folder: Obsidian ignores it, and the swap is atomic.
        temp = target.with_name(f".{target.name}.{uuid4().hex[:8]}.vulcan-tmp")
        try:
            temp.write_bytes(expected)
            current = target.read_bytes() if target.exists() else None
            if current != before:
                return f"Not written: {shown} changed while Vulcan was writing it. Try again."
            os.replace(temp, target)
        finally:
            if temp.exists():
                temp.unlink()  # Vulcan's own temporary file, never a note.

        if target.read_bytes() == expected:
            if before is None:
                return f"Created {shown} with {len(text)} characters (checked)."
            return f"Added {len(text)} characters to {shown} (checked)."
        if before is not None:
            target.write_bytes(before)  # put the original back
            return f"Not written: the check of {shown} failed, so the original was put back."
        return f"Warning: the check of the new note {shown} failed. Please look at it."


class VaultWriterSkill(ISkill):
    def __init__(self, vault_path: str | None) -> None:
        self.vault_path = vault_path

    @property
    def name(self) -> str:
        return "vaultwriter"

    @property
    def tools(self) -> list[ITool]:
        return [AppendNoteTool(self.vault_path)]


def create_skill(context: SkillContext) -> ISkill:
    """The entry point named in manifest.json."""
    return VaultWriterSkill(context.config.knowledge.vault_path or None)
