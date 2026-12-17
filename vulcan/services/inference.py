"""Inference provider abstract interface and concrete OllamaProvider implementation."""

import json
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from typing import Any

import httpx
from pydantic import BaseModel, Field

from vulcan.config import ModelConfig
from vulcan.core.models import HealthState, HealthStatus, ModelInfo
from vulcan.core.service_lifecycle import LifecycleService
from vulcan.utils.logging import get_logger


class ProviderCapabilities(BaseModel):
    """The advertised support attributes of a model inference provider."""

    streaming: bool = True
    json_mode: bool = True
    tool_calling: bool = False
    vision: bool = False
    embeddings: bool = False
    function_calling: bool = False
    reasoning_tokens: bool = False


class InferenceMetrics(BaseModel):
    """Execution metrics for an inference request."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_ms: float = 0.0
    inference_duration_ms: float = 0.0


class ToolCall(BaseModel):
    """A tool the model asked to run, with its arguments."""

    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class InferenceRequest(BaseModel):
    """A strongly typed inference request package."""

    model: str
    system_prompt: str | None = None
    messages: list[dict[str, str]] = Field(default_factory=list)
    temperature: float = 0.7
    top_p: float = 0.9
    max_tokens: int | None = None
    stop: list[str] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    stream: bool = False
    # None leaves the model's default. False asks thinking models to skip their reasoning pass.
    think: bool | None = None
    # Tools the model may call, in Ollama's format ({"type": "function", "function": {...}}).
    tools: list[dict[str, Any]] | None = None
    # Constrains the reply: "json", or a JSON Schema the reply must match (Ollama's "format").
    format: str | dict[str, Any] | None = None


class InferenceResponse(BaseModel):
    """A strongly typed completed inference response package."""

    assistant_message: str
    finish_reason: str = "stop"
    tool_calls: list[ToolCall] = Field(default_factory=list)
    metrics: InferenceMetrics = Field(default_factory=InferenceMetrics)
    raw_provider_metadata: dict[str, Any] = Field(default_factory=dict)


class InferenceStreamChunk(BaseModel):
    """A strongly typed incremental stream chunk."""

    content: str
    finish_reason: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    metrics: InferenceMetrics | None = None
    raw_provider_metadata: dict[str, Any] = Field(default_factory=dict)


class IInferenceProvider(ABC):
    """Generic interface for local inference providers like Ollama, llama.cpp, vLLM."""

    @abstractmethod
    def is_online(self) -> bool:
        """Determines if the local inference provider HTTP server is active and responding."""
        pass

    @abstractmethod
    def get_version(self) -> str | None:
        """Queries the provider version."""
        pass

    @abstractmethod
    def get_installed_models(self) -> list[ModelInfo]:
        """Lists downloaded/installed models on the local instance."""
        pass

    @abstractmethod
    def get_running_models(self) -> list[ModelInfo]:
        """Lists models currently loaded in memory."""
        pass

    @abstractmethod
    def generate(self, request: InferenceRequest) -> InferenceResponse:
        """Executes a non-streaming chat generation request."""
        pass

    @abstractmethod
    def stream(self, request: InferenceRequest) -> Iterator[InferenceStreamChunk]:
        """Executes a streaming chat generation request, returning an iterator of chunks."""
        pass

    @abstractmethod
    def get_capabilities(self) -> ProviderCapabilities:
        """Returns the advertised capabilities supported by this provider instance."""
        pass

    def begin_reply(self) -> None:
        """A new chat reply starts: forget an earlier stop_reply(). Providers that can't stop
        a reply do nothing."""

    def stop_reply(self) -> bool:
        """Stops the chat reply being streamed (stream() then raises ReplyStopped). True if one
        was stopped. Background requests aren't affected. Providers that can't stop one say
        False."""
        return False


class OllamaProvider(LifecycleService, IInferenceProvider):
    """resilient concrete implementation of IInferenceProvider mapping Ollama API endpoints."""

    def __init__(self, config: ModelConfig):
        super().__init__()
        self.base_url = config.ollama_url.rstrip("/")
        self.timeout = config.timeout_seconds
        self.generation_timeout = httpx.Timeout(
            config.generation_timeout_seconds, connect=config.timeout_seconds
        )
        self.logger = get_logger("ollama_provider")
        self._http: httpx.Client | None = None
        self.keep_alive = config.keep_alive
        # True while a chat reply is waiting or being made (build_core sets it). Ollama answers
        # one request at a time on a CPU, so a background request (metadata["background"],
        # memory work) stops at its first word when this is True, instead of holding the reply
        # up for up to a minute; it raises ModelInterrupted and is tried again later.
        self.chat_waiting: Callable[[], bool] | None = None
        self._background_response: httpx.Response | None = None
        # True while a background request is with Ollama (a reply now would wait for it to stop).
        self.background_running = False
        # The stop key: set by stop_reply() until the next begin_reply(). Closing the chat
        # reply's response makes Ollama stop generating at once, as for background requests.
        self._reply_stop = threading.Event()
        self._reply_response: httpx.Response | None = None

    def begin_reply(self) -> None:
        self._reply_stop.clear()

    def stop_reply(self) -> bool:
        self._reply_stop.set()
        response = self._reply_response
        if response is None:
            return False
        try:
            response.close()
        except Exception as e:  # pragma: no cover - depends on httpx internals
            self.logger.debug(f"Closing the reply stream failed: {e}")
        return True

    def _client(self) -> httpx.Client:
        """One client for every request: making one costs about 0.4 s on Windows (it loads the
        certificate store), several times per message. httpx clients are thread-safe."""
        if self._http is None:
            self._http = httpx.Client()
        return self._http

    def _get(self, endpoint: str) -> httpx.Response | None:
        """Performs a GET query, recovering gracefully from connectivity issues."""
        url = f"{self.base_url}{endpoint}"
        try:
            with nullcontext(self._client()) as client:
                resp = client.get(url, timeout=self.timeout)
                if resp.status_code == 200:
                    return resp
        except Exception as e:
            self.logger.debug(f"Connection failure to Ollama endpoint {url}: {e}")
        return None

    def is_online(self) -> bool:
        resp = self._get("/")
        return resp is not None

    def get_version(self) -> str | None:
        resp = self._get("/api/version")
        if resp:
            try:
                data = resp.json()
                if isinstance(data, dict) and "version" in data:
                    val: str = data["version"]
                    return val
            except Exception as e:
                self.logger.error(f"Error parsing Ollama version json: {e}")
        return None

    def get_installed_models(self) -> list[ModelInfo]:
        resp = self._get("/api/tags")
        if resp:
            try:
                data = resp.json()
                if isinstance(data, dict) and "models" in data:
                    models_list = []
                    for m in data["models"]:
                        models_list.append(
                            ModelInfo(
                                name=m.get("name", "Unknown"),
                                version=m.get("details", {}).get("parameter_size", None),
                                size_bytes=m.get("size", None),
                                details=m,
                            )
                        )
                    return models_list
            except Exception as e:
                self.logger.error(f"Error parsing Ollama tags json: {e}")
        return []

    def get_running_models(self) -> list[ModelInfo]:
        resp = self._get("/api/ps")
        if resp:
            try:
                data = resp.json()
                if isinstance(data, dict) and "models" in data:
                    models_list = []
                    for m in data["models"]:
                        models_list.append(
                            ModelInfo(
                                name=m.get("name", "Unknown"),
                                version=None,
                                size_bytes=m.get("size", None),
                                details=m,
                            )
                        )
                    return models_list
            except Exception as e:
                self.logger.error(f"Error parsing Ollama ps json: {e}")
        return []

    def health(self) -> HealthStatus:
        if self.is_online():
            return HealthStatus(
                status=HealthState.ONLINE,
                message="Ollama inference provider is online.",
                details={"version": self.get_version() or "Unknown"},
            )
        return HealthStatus(
            status=HealthState.OFFLINE,
            message="Ollama local service is offline. Mark inference as offline.",
        )

    def get_capabilities(self) -> ProviderCapabilities:
        # Ollama supports streaming, json_mode, and embeddings locally
        return ProviderCapabilities(
            streaming=True,
            json_mode=True,
            tool_calling=True,
            vision=False,
            embeddings=True,
            function_calling=True,
            reasoning_tokens=False,
        )

    def _build_ollama_payload(self, request: InferenceRequest) -> dict[str, Any]:
        """Translates the generic InferenceRequest into the format expected by /api/chat."""
        ollama_messages = []
        if request.system_prompt:
            ollama_messages.append({"role": "system", "content": request.system_prompt})
        for msg in request.messages:
            ollama_messages.append({"role": msg["role"], "content": msg["content"]})

        options: dict[str, Any] = {
            "temperature": request.temperature,
            "top_p": request.top_p,
        }
        if request.max_tokens is not None:
            options["num_predict"] = request.max_tokens
        if request.stop is not None:
            options["stop"] = request.stop

        payload: dict[str, Any] = {
            "model": request.model,
            "messages": ollama_messages,
            "stream": request.stream,
            "options": options,
        }
        if self.keep_alive:
            # Ollama reads a bare number as seconds ("-1": keep it loaded), anything else as a
            # duration such as "1h"; a number sent as a string isn't a valid duration.
            keep = self.keep_alive.strip()
            payload["keep_alive"] = int(keep) if keep.lstrip("-").isdigit() else keep
        if request.think is not None:
            payload["think"] = request.think
        if request.tools:
            payload["tools"] = request.tools
        if request.format is not None:
            payload["format"] = request.format
        return payload

    @staticmethod
    def _drop_rejected_option(payload: dict[str, Any], status_code: int, body: str) -> bool:
        """When Ollama refused the request only because the model has no thinking mode or no
        tool support, removes that option from payload and returns True (try again)."""
        if status_code != 400:
            return False
        for option in ("think", "tools"):
            if option in payload and option in body.lower():
                payload.pop(option)
                return True
        return False

    @staticmethod
    def _tool_calls(data: dict[str, Any]) -> list[ToolCall]:
        """The tool calls in one /api/chat response or stream chunk."""
        calls: list[ToolCall] = []
        for call in data.get("message", {}).get("tool_calls") or []:
            function = call.get("function", {}) if isinstance(call, dict) else {}
            arguments = function.get("arguments", {})
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except json.JSONDecodeError:
                    arguments = {}
            if isinstance(function.get("name"), str):
                calls.append(
                    ToolCall(
                        name=function["name"],
                        arguments=arguments if isinstance(arguments, dict) else {},
                    )
                )
        return calls

    def generate(self, request: InferenceRequest) -> InferenceResponse:
        """Executes a non-streaming chat request against Ollama's /api/chat."""
        import time

        if request.metadata.get("background") and self.chat_waiting is not None:
            return self._generate_yielding(request, self.chat_waiting)

        start_time = time.perf_counter()

        if not self.is_online():
            from vulcan.core.exceptions import ModelError

            raise ModelError("Ollama local service is offline.")

        url = f"{self.base_url}/api/chat"
        payload = self._build_ollama_payload(request)
        payload["stream"] = False

        try:
            with nullcontext(self._client()) as client:
                resp = client.post(url, json=payload, timeout=self.generation_timeout)
                while self._drop_rejected_option(payload, resp.status_code, resp.text):
                    resp = client.post(url, json=payload, timeout=self.generation_timeout)
                if resp.status_code != 200:
                    from vulcan.core.exceptions import ModelError

                    raise ModelError(f"Ollama returned status code {resp.status_code}: {resp.text}")

                data = resp.json()
                latency_ms = (time.perf_counter() - start_time) * 1000.0

                assistant_content = data.get("message", {}).get("content", "")

                # Retrieve token counts and durational stats
                prompt_eval_count = data.get("prompt_eval_count", 0)
                eval_count = data.get("eval_count", 0)
                data.get("total_duration", 0)
                eval_duration_ns = data.get("eval_duration", 0)

                metrics = InferenceMetrics(
                    prompt_tokens=prompt_eval_count,
                    completion_tokens=eval_count,
                    total_tokens=prompt_eval_count + eval_count,
                    latency_ms=latency_ms,
                    inference_duration_ms=(
                        eval_duration_ns / 1_000_000.0 if eval_duration_ns else latency_ms
                    ),
                )

                return InferenceResponse(
                    assistant_message=assistant_content,
                    finish_reason="stop",
                    tool_calls=self._tool_calls(data),
                    metrics=metrics,
                    raw_provider_metadata=data,
                )
        except Exception as e:
            from vulcan.core.exceptions import ModelError

            self.logger.error(f"Ollama chat generation failed: {e}")
            raise ModelError(f"Ollama inference failure: {e}") from e

    def _generate_yielding(
        self, request: InferenceRequest, chat_waiting: Callable[[], bool]
    ) -> InferenceResponse:
        """generate() for background work, streamed so it can be stopped: a watcher closes the
        stream as soon as a chat reply is waiting, which makes Ollama stop at once, even while
        it is still reading the prompt (measured: the next request started 0.6 s later)."""
        from vulcan.core.exceptions import ModelInterrupted

        if chat_waiting():
            raise ModelInterrupted("A chat reply is being made.")
        done = threading.Event()
        interrupted = threading.Event()

        def watch() -> None:
            while not done.wait(0.1):
                if chat_waiting():
                    interrupted.set()
                    response = self._background_response
                    if response is not None:
                        response.close()
                    return

        threading.Thread(target=watch, name="yield-to-chat", daemon=True).start()
        parts: list[str] = []
        calls: list[ToolCall] = []
        last: InferenceStreamChunk | None = None
        chunks = self.stream(request)
        self.background_running = True
        try:
            for chunk in chunks:
                if interrupted.is_set():
                    break
                parts.append(chunk.content)
                calls += chunk.tool_calls
                last = chunk
        except Exception as e:
            if interrupted.is_set():
                raise ModelInterrupted("Stopped for a chat reply.") from e
            raise
        finally:
            done.set()
            chunks.close()  # type: ignore[attr-defined]
            self.background_running = False
        # A closed stream just ends, so its text so far would look like a whole answer.
        if interrupted.is_set():
            raise ModelInterrupted("Stopped for a chat reply.")
        return InferenceResponse(
            assistant_message="".join(parts),
            tool_calls=calls,
            metrics=(last.metrics if last and last.metrics else InferenceMetrics()),
            raw_provider_metadata=last.raw_provider_metadata if last else {},
        )

    def stream(self, request: InferenceRequest) -> Iterator[InferenceStreamChunk]:
        """Executes a streaming chat request against Ollama's /api/chat."""
        import time

        from vulcan.core.exceptions import ModelError, ReplyStopped

        start_time = time.perf_counter()
        background = bool(request.metadata.get("background"))
        if not background and self._reply_stop.is_set():
            raise ReplyStopped("Stopped before the reply started.")

        if not self.is_online():
            raise ModelError("Ollama local service is offline.")

        url = f"{self.base_url}/api/chat"
        payload = self._build_ollama_payload(request)
        payload["stream"] = True

        try:
            with nullcontext(self._client()) as client:
                while True:
                    with client.stream(
                        "POST", url, json=payload, timeout=self.generation_timeout
                    ) as r:
                        if r.status_code == 200:
                            if background:
                                self._background_response = r  # closed to stop it
                            else:
                                self._reply_response = r  # closed by stop_reply()
                                if self._reply_stop.is_set():
                                    raise ReplyStopped("Stopped before the first word.")
                            try:
                                yield from self._iter_stream_chunks(r, start_time)
                            except Exception as e:
                                if not background and self._reply_stop.is_set():
                                    raise ReplyStopped("Stopped by the user.") from e
                                raise
                            finally:
                                if background:
                                    self._background_response = None
                                else:
                                    self._reply_response = None
                            # A closed stream can just end: its text so far isn't a whole reply.
                            if not background and self._reply_stop.is_set():
                                raise ReplyStopped("Stopped by the user.")
                            return
                        r.read()
                        # Rejected before generating because the model has no thinking mode
                        # or no tool support: try again without that option.
                        if not self._drop_rejected_option(payload, r.status_code, r.text):
                            raise ModelError(f"Ollama stream returned status code {r.status_code}")
        except ReplyStopped:
            raise
        except Exception as e:
            self.logger.error(f"Ollama stream generation failed: {e}")
            raise ModelError(f"Ollama stream inference failure: {e}") from e

    def _iter_stream_chunks(
        self, response: httpx.Response, start_time: float
    ) -> Iterator[InferenceStreamChunk]:
        """Parses Ollama's newline-delimited JSON stream into typed chunks."""
        import time

        for line in response.iter_lines():
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            content = data.get("message", {}).get("content", "")
            done = data.get("done", False)

            metrics = None
            if done:
                prompt_eval_count = data.get("prompt_eval_count", 0)
                eval_count = data.get("eval_count", 0)
                eval_duration_ns = data.get("eval_duration", 0)
                latency_ms = (time.perf_counter() - start_time) * 1000.0
                metrics = InferenceMetrics(
                    prompt_tokens=prompt_eval_count,
                    completion_tokens=eval_count,
                    total_tokens=prompt_eval_count + eval_count,
                    latency_ms=latency_ms,
                    inference_duration_ms=(
                        eval_duration_ns / 1_000_000.0 if eval_duration_ns else latency_ms
                    ),
                )

            yield InferenceStreamChunk(
                content=content,
                finish_reason="stop" if done else None,
                tool_calls=self._tool_calls(data),
                metrics=metrics,
                raw_provider_metadata=data,
            )
