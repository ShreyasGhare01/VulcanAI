"""Memory consolidation: a rolling summary of past conversations.

Saved turns are shown in the HUD after a restart, but the model's context starts empty. Every
SUMMARY_BATCH_TURNS saved turns, one background model call folds the newest turns into a short
running summary, which is added to every prompt (ConversationSummaryProvider) and kept in
reflection memory. It runs on the router's memory worker after the reply, never on the reply's
path. Only one batch is summarized per call, and an old backlog is skipped rather than worked
through, so the extra model calls stay rare on CPU.
"""

import re
from typing import Any

from vulcan.core.event_bus import IEventBus
from vulcan.events import Event
from vulcan.memory.sqlite_store import SQLiteRepository
from vulcan.services.inference import IInferenceProvider, InferenceRequest
from vulcan.utils.logging import get_logger

# A new summary is made once this many turns have been saved since the last one.
SUMMARY_BATCH_TURNS = 10
# Longest summary kept, and longest message quoted to the summarizer.
MAX_SUMMARY_CHARS = 1200
MAX_MESSAGE_CHARS = 600

SYSTEM_PROMPT = (
    "You are Vulcan's conversation summarizer. You keep a short running summary of what the "
    "user and Vulcan talked about, for Vulcan to read at the start of later conversations."
)


class ConversationSummarizer:
    def __init__(
        self,
        sqlite_repo: SQLiteRepository,
        inference_provider: IInferenceProvider,
        model_name: str,
        disable_thinking: bool = True,
        reflection_memory: Any = None,
        event_bus: IEventBus | None = None,
    ) -> None:
        self.sqlite_repo = sqlite_repo
        self.inference_provider = inference_provider
        self.model_name = model_name
        self.disable_thinking = disable_thinking
        self.reflection_memory = reflection_memory
        self.event_bus = event_bus
        self.logger = get_logger("conversation_summarizer")

    def latest_summary(self) -> str | None:
        latest = self.sqlite_repo.get_latest_summary()
        return latest["summary"] if latest else None

    def summarize_if_due(self) -> bool:
        """Makes a new summary if enough turns were saved since the last one. True if it did.
        Never raises: a failure is logged and tried again after a later turn."""
        try:
            return self._summarize_if_due()
        except Exception as e:
            self.logger.warning(f"Conversation summary failed, will retry later: {e}")
            return False

    def _summarize_if_due(self) -> bool:
        latest = self.sqlite_repo.get_latest_summary()
        turns = self.sqlite_repo.get_turns_after(latest["upto_turn_id"] if latest else 0)
        if len(turns) < SUMMARY_BATCH_TURNS:
            return False
        if not self.inference_provider.is_online():
            return False
        batch = turns[-SUMMARY_BATCH_TURNS:]  # older ones are skipped, not worked through
        response = self.inference_provider.generate(
            InferenceRequest(
                model=self.model_name,
                system_prompt=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": self._prompt(latest, batch)}],
                temperature=0.2,
                max_tokens=400,
                think=False if self.disable_thinking else None,
                # Stops for a chat reply instead of holding it up; tried after a later turn.
                metadata={"background": True},
            )
        )
        text = re.sub(r"<think>.*?</think>", "", response.assistant_message, flags=re.DOTALL)
        text = text.strip()[:MAX_SUMMARY_CHARS].strip()
        if not text:
            return False
        self.sqlite_repo.store_summary(batch[-1]["id"], text)
        if self.reflection_memory is not None:
            self.reflection_memory.store("Conversation summary", text)
        if self.event_bus is not None:
            self.event_bus.publish(
                Event(
                    name="Memory.Consolidated",
                    subsystem="memory",
                    data={"turns": len(batch), "chars": len(text)},
                )
            )
        return True

    @staticmethod
    def _prompt(latest: dict[str, Any] | None, batch: list[dict[str, Any]]) -> str:
        lines = []
        for turn in batch:
            lines.append(f"User: {turn['user_message'][:MAX_MESSAGE_CHARS]}")
            lines.append(f"Vulcan: {turn['assistant_message'][:MAX_MESSAGE_CHARS]}")
        previous = latest["summary"] if latest else "(none yet)"
        return (
            f"Summary so far:\n{previous}\n\n"
            f"Newer conversation:\n" + "\n".join(lines) + "\n\n"
            "Write the updated summary: at most 8 short bullet points, newest topics last. "
            "Keep what the user is working on, decisions, open questions and their stated "
            "preferences. Leave out greetings and small talk. Reply with the bullets only."
        )
