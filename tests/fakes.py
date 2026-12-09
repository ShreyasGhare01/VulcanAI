"""Shared test doubles: a scripted inference provider, an empty and an in-memory Chroma
service, and a context provider that "recalls" fixed memories."""

import re
import threading
from collections.abc import Iterator
from typing import Any

from vulcan.cognition.context import ContextPiece, IContextProvider
from vulcan.core.exceptions import ModelError
from vulcan.services.chroma import IChromaService
from vulcan.services.inference import (
    IInferenceProvider,
    InferenceMetrics,
    InferenceRequest,
    InferenceResponse,
    InferenceStreamChunk,
    ProviderCapabilities,
    ToolCall,
)


class FakeInference(IInferenceProvider):
    """Streams a scripted reply token by token and records every model call.

    fail_after: raise ModelError after this many tokens of a chat reply (0 = before any).
    gate: if set, each chat token waits for gate.release(), so a test can act mid-reply.
    tool_calls: tools the model "asks" to run, after its tokens (chat replies only).
    """

    def __init__(
        self,
        tokens: list[str] | None = None,
        online: bool = True,
        fail_after: int | None = None,
        gate: threading.Semaphore | None = None,
        tool_calls: list[ToolCall] | None = None,
    ) -> None:
        self.tokens = tokens if tokens is not None else ["Hello", ", ", "world", "."]
        self.online = online
        self.fail_after = fail_after
        self.gate = gate
        self.tool_calls = tool_calls or []
        self.chat_requests: list[InferenceRequest] = []
        self.extraction_requests: list[InferenceRequest] = []
        self.summary_requests: list[InferenceRequest] = []
        self.summary = "- The user is forging a blade."
        self.lock = threading.Lock()

    def _is_extraction(self, request: InferenceRequest) -> bool:
        return "memory extractor" in (request.system_prompt or "").lower()

    def is_online(self) -> bool:
        return self.online

    def get_version(self) -> str | None:
        return "fake"

    def get_installed_models(self) -> list[Any]:
        return []

    def get_running_models(self) -> list[Any]:
        return []

    def generate(self, request: InferenceRequest) -> InferenceResponse:
        with self.lock:
            if self._is_extraction(request):
                self.extraction_requests.append(request)
                return InferenceResponse(assistant_message="[]")
            if "conversation summarizer" in (request.system_prompt or "").lower():
                self.summary_requests.append(request)
                return InferenceResponse(assistant_message=self.summary)
            self.chat_requests.append(request)
        if self.fail_after is not None:
            raise ModelError("model went away")
        return InferenceResponse(
            assistant_message="".join(self.tokens), tool_calls=list(self.tool_calls)
        )

    def stream(self, request: InferenceRequest) -> Iterator[InferenceStreamChunk]:
        with self.lock:
            self.chat_requests.append(request)
        for i, token in enumerate(self.tokens):
            if self.fail_after is not None and i >= self.fail_after:
                raise ModelError("model went away")
            if self.gate is not None:
                self.gate.acquire()
            yield InferenceStreamChunk(content=token)
        if self.fail_after is not None and self.fail_after >= len(self.tokens):
            raise ModelError("model went away")
        if self.tool_calls:
            yield InferenceStreamChunk(content="", tool_calls=list(self.tool_calls))
        yield InferenceStreamChunk(
            content="",
            finish_reason="stop",
            metrics=InferenceMetrics(prompt_tokens=3, completion_tokens=len(self.tokens)),
        )

    def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities()


class EmptyChroma(IChromaService):
    """A Chroma service that is never available (memory search falls back to SQLite)."""

    def is_available(self) -> bool:
        return False

    def get_collection(self, name: str) -> Any | None:
        _ = name
        return None

    def delete_collection(self, name: str) -> bool:
        _ = name
        return False


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


class WordCollection:
    """An in-memory stand-in for a Chroma collection. A document's similarity to a query is
    the share of the query's words it contains; distances follow Chroma's default space for
    unit vectors (squared L2 = 2 - 2 * similarity)."""

    def __init__(self) -> None:
        self.items: dict[str, tuple[str, dict[str, Any]]] = {}
        self.query_count = 0

    def add(self, ids: list[str], documents: list[str], metadatas: list[dict[str, Any]]) -> None:
        for i, doc, meta in zip(ids, documents, metadatas, strict=True):
            self.items[i] = (doc, meta)

    def count(self) -> int:
        return len(self.items)

    def get(self, include: list[str] | None = None) -> dict[str, Any]:
        _ = include
        return {
            "ids": list(self.items),
            "metadatas": [meta for _, meta in self.items.values()],
        }

    def delete(self, where: dict[str, Any]) -> None:
        self.items = {
            i: (doc, meta)
            for i, (doc, meta) in self.items.items()
            if any(meta.get(k) != v for k, v in where.items())
        }

    def query(
        self, query_texts: list[str], n_results: int, include: list[str] | None = None
    ) -> dict[str, Any]:
        _ = include
        self.query_count += 1
        words = _words(query_texts[0])
        scored = sorted(
            (
                (2.0 - 2.0 * len(words & _words(doc)) / max(len(words), 1), i)
                for i, (doc, _) in self.items.items()
            ),
        )[:n_results]
        return {
            "ids": [[i for _, i in scored]],
            "distances": [[d for d, _ in scored]],
            "documents": [[self.items[i][0] for _, i in scored]],
            "metadatas": [[self.items[i][1] for _, i in scored]],
        }


class WordChroma(IChromaService):
    """A Chroma service backed by WordCollection, one per name."""

    def __init__(self) -> None:
        self.collections: dict[str, WordCollection] = {}

    def is_available(self) -> bool:
        return True

    def get_collection(self, name: str) -> Any | None:
        return self.collections.setdefault(name, WordCollection())

    def delete_collection(self, name: str) -> bool:
        return self.collections.pop(name, None) is not None


class RecalledMemories(IContextProvider):
    """Adds `count` long-term memories, plus one unrelated piece, to every prompt."""

    def __init__(self, count: int) -> None:
        self.count = count

    @property
    def name(self) -> str:
        return "recalled_memories"

    def provide_context(self, session_id: str, **kwargs: Any) -> list[ContextPiece]:
        _ = session_id, kwargs
        pieces = [
            ContextPiece(source=self.name, type="long_term_knowledge", content=f"memory {i}")
            for i in range(self.count)
        ]
        return pieces + [ContextPiece(source=self.name, type="status", content="ok")]


# The bridge's access token in tests, and a client that is signed in with it.
TEST_TOKEN = "test-token-" + "x" * 32


def signed_in_client(app: Any) -> Any:
    """A TestClient for a bridge app built with token=TEST_TOKEN, holding its cookie."""
    from fastapi.testclient import TestClient

    from vulcan.bridge.server import COOKIE_NAME

    client = TestClient(app, base_url="http://localhost")
    client.cookies.set(COOKIE_NAME, TEST_TOKEN)
    return client
