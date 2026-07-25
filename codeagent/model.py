"""The model behind the loop, and a scripted stand-in for it.

The agent talks to a `ModelClient`, never to the SDK directly. That is what lets the
whole loop — including a first attempt that fails and a later one that succeeds — run
in tests and in the offline demo without an API key, and it keeps provider details out
of the control flow.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, Sequence

from codeagent.config import DEFAULT_EFFORT, DEFAULT_MODEL
from codeagent.errors import ModelError


@dataclass(frozen=True)
class Usage:
    """Token accounting for one call, summable across a run."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_creation_input_tokens=self.cache_creation_input_tokens
            + other.cache_creation_input_tokens,
            cache_read_input_tokens=self.cache_read_input_tokens
            + other.cache_read_input_tokens,
        )

    @property
    def total_input_tokens(self) -> int:
        """Every token the model read, cached or not.

        `input_tokens` alone is the *uncached remainder* — reporting it as "input" is
        the classic way to under-report an agent run by an order of magnitude.
        """
        return (
            self.input_tokens
            + self.cache_creation_input_tokens
            + self.cache_read_input_tokens
        )

    def as_dict(self) -> dict[str, int]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "total_input_tokens": self.total_input_tokens,
        }


@dataclass(frozen=True)
class ToolCall:
    """One tool the model asked for."""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ModelResponse:
    """One assistant turn, normalised across clients."""

    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    stop_reason: str = "end_turn"
    usage: Usage = field(default_factory=Usage)
    #: The provider's own content blocks, appended verbatim to the conversation.
    #: Thinking blocks must be echoed back unchanged, so this is never rebuilt by hand.
    content: list[Any] = field(default_factory=list)

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


class ModelClient(Protocol):
    """What the agent loop needs from a model."""

    model: str

    def complete(
        self,
        *,
        system: str,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
    ) -> ModelResponse: ...


class AnthropicClient:
    """The live path.

    Adaptive thinking with `xhigh` effort is the recommended setting for agentic coding
    on this model, and requests are streamed because `max_tokens` is large enough that a
    non-streaming call would risk an HTTP timeout.
    """

    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        effort: str = DEFAULT_EFFORT,
        max_tokens: int = 32_000,
        client: Any = None,
        fallback_model: str | None = "claude-opus-4-8",
    ) -> None:
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.fallback_model = fallback_model
        self._client = client if client is not None else self._build_client()
        # Flipped off permanently the first time the beta is rejected, so a single
        # 400 does not cost us one wasted request per turn for the rest of the run.
        self._use_fallbacks = fallback_model is not None

    @staticmethod
    def _build_client() -> Any:
        try:
            import anthropic
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise ModelError("the `anthropic` package is required for live runs") from exc
        return anthropic.Anthropic()

    def complete(
        self,
        *,
        system: str,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
    ) -> ModelResponse:
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": list(messages),
            "tools": list(tools),
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self.effort},
            # Auto-caching places the breakpoint on the last cacheable block, so an
            # attempt's growing history is reused turn over turn instead of being
            # re-read at full price.
            "cache_control": {"type": "ephemeral"},
        }

        message = self._send(request)
        return self._convert(message)

    def _send(self, request: dict[str, Any]) -> Any:
        """Send the request, preferring the server-side refusal fallback."""
        if self._use_fallbacks:
            try:
                return self._stream(
                    self._client.beta.messages,
                    {
                        **request,
                        "betas": ["server-side-fallback-2026-07-01"],
                        "fallbacks": "default",
                    },
                )
            except Exception as exc:  # noqa: BLE001 - narrowed by inspection below
                if not _is_unsupported_beta(exc):
                    raise ModelError(f"model call failed: {exc}") from exc
                self._use_fallbacks = False

        try:
            return self._stream(self._client.messages, request)
        except Exception as exc:  # noqa: BLE001 - the SDK raises a family of errors
            raise ModelError(f"model call failed: {exc}") from exc

    @staticmethod
    def _stream(endpoint: Any, request: dict[str, Any]) -> Any:
        with endpoint.stream(**request) as stream:
            return stream.get_final_message()

    @staticmethod
    def _convert(message: Any) -> ModelResponse:
        stop_reason = getattr(message, "stop_reason", "end_turn") or "end_turn"
        if stop_reason == "refusal":
            details = getattr(message, "stop_details", None)
            category = getattr(details, "category", None) or "unspecified"
            raise ModelError(f"the model declined this request (category: {category})")

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []
        for block in getattr(message, "content", []) or []:
            block_type = getattr(block, "type", None)
            if block_type == "text":
                text_parts.append(getattr(block, "text", ""))
            elif block_type == "tool_use":
                tool_calls.append(
                    ToolCall(
                        id=getattr(block, "id", ""),
                        name=getattr(block, "name", ""),
                        arguments=dict(getattr(block, "input", {}) or {}),
                    )
                )

        raw_usage = getattr(message, "usage", None)
        usage = Usage(
            input_tokens=getattr(raw_usage, "input_tokens", 0) or 0,
            output_tokens=getattr(raw_usage, "output_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(raw_usage, "cache_creation_input_tokens", 0) or 0,
            cache_read_input_tokens=getattr(raw_usage, "cache_read_input_tokens", 0) or 0,
        )

        return ModelResponse(
            text="\n".join(part for part in text_parts if part).strip(),
            tool_calls=tuple(tool_calls),
            stop_reason=stop_reason,
            usage=usage,
            content=list(getattr(message, "content", []) or []),
        )


def _is_unsupported_beta(exc: Exception) -> bool:
    """Whether an SDK error means "this beta is not available to you".

    Anything else — a rate limit, an overload, a malformed request — must propagate;
    silently retrying those without the fallback would hide a real problem.
    """
    if getattr(exc, "status_code", None) != 400:
        return False
    text = str(exc).lower()
    return "fallback" in text or "beta" in text


@dataclass
class ScriptedResponse:
    """One canned assistant turn for the offline client."""

    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    stop_reason: str | None = None
    usage: Usage = field(default_factory=lambda: Usage(input_tokens=1200, output_tokens=180))

    @classmethod
    def calling(cls, name: str, /, text: str = "", **arguments: Any) -> ScriptedResponse:
        """Shorthand for a turn that calls exactly one tool."""
        return cls(text=text, tool_calls=(ToolCall(id=f"call_{name}", name=name, arguments=arguments),))

    def to_response(self) -> ModelResponse:
        content: list[dict[str, Any]] = []
        if self.text:
            content.append({"type": "text", "text": self.text})
        for call in self.tool_calls:
            content.append(
                {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
            )
        stop_reason = self.stop_reason or ("tool_use" if self.tool_calls else "end_turn")
        return ModelResponse(
            text=self.text,
            tool_calls=self.tool_calls,
            stop_reason=stop_reason,
            usage=self.usage,
            content=content,
        )


#: A script may be a fixed list of turns, or a function of the conversation so far —
#: the latter is what lets a test drive "fail, read the failure, then fix it".
Script = Sequence[ScriptedResponse] | Callable[[list[dict[str, Any]]], ScriptedResponse]


class ScriptedClient:
    """Replays canned turns. No network, fully deterministic."""

    model = "scripted"

    def __init__(self, script: Script, *, model: str = "scripted") -> None:
        self.model = model
        self._script = script
        self._index = 0
        self.requests: list[dict[str, Any]] = []

    @property
    def calls(self) -> int:
        return len(self.requests)

    def complete(
        self,
        *,
        system: str,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]],
    ) -> ModelResponse:
        conversation = [_plain(message) for message in messages]
        self.requests.append({"system": system, "messages": conversation, "tools": list(tools)})

        if callable(self._script):
            return self._script(conversation).to_response()

        if self._index >= len(self._script):
            raise ModelError(
                f"scripted client ran out of responses after {self._index} turns; "
                "the loop asked for more than the script provides"
            )
        response = self._script[self._index]
        self._index += 1
        return response.to_response()


def _plain(message: dict[str, Any]) -> dict[str, Any]:
    """Best-effort JSON-able copy of a message, for scripts that inspect history."""
    try:
        return json.loads(json.dumps(message, default=str))
    except (TypeError, ValueError):  # pragma: no cover - default=str makes this rare
        return {"role": message.get("role", "?"), "content": str(message.get("content", ""))}
