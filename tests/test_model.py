"""The model client: request shape, response conversion, and the offline stand-in."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from codeagent.errors import ModelError
from codeagent.model import (
    AnthropicClient,
    ScriptedClient,
    ScriptedResponse,
    ToolCall,
    Usage,
)


class FakeStream:
    def __init__(self, message: Any) -> None:
        self._message = message

    def __enter__(self) -> FakeStream:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def get_final_message(self) -> Any:
        return self._message


class FakeMessages:
    """Stands in for `client.messages` / `client.beta.messages`."""

    def __init__(self, message: Any = None, error: Exception | None = None) -> None:
        self.message = message
        self.error = error
        self.requests: list[dict[str, Any]] = []

    def stream(self, **kwargs: Any) -> FakeStream:
        self.requests.append(kwargs)
        if self.error is not None:
            raise self.error
        return FakeStream(self.message)


def make_message(
    *,
    text: str = "on it",
    tools: tuple[tuple[str, dict[str, Any]], ...] = (),
    stop_reason: str = "tool_use",
    usage: Any = None,
    stop_details: Any = None,
) -> SimpleNamespace:
    content: list[Any] = [SimpleNamespace(type="text", text=text)]
    for index, (name, arguments) in enumerate(tools):
        content.append(
            SimpleNamespace(type="tool_use", id=f"toolu_{index}", name=name, input=arguments)
        )
    return SimpleNamespace(
        content=content,
        stop_reason=stop_reason,
        stop_details=stop_details,
        usage=usage
        or SimpleNamespace(
            input_tokens=100,
            output_tokens=20,
            cache_creation_input_tokens=1000,
            cache_read_input_tokens=5000,
        ),
    )


def make_client(message: Any = None, *, beta_error: Exception | None = None) -> Any:
    plain = FakeMessages(message)
    beta = FakeMessages(message, error=beta_error)
    return SimpleNamespace(messages=plain, beta=SimpleNamespace(messages=beta))


class ApiError(Exception):
    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


# ------------------------------------------------------------------------------ usage


def test_usage_adds_and_totals_every_input_token():
    a = Usage(input_tokens=10, output_tokens=2, cache_creation_input_tokens=100)
    b = Usage(input_tokens=5, output_tokens=3, cache_read_input_tokens=900)

    total = a + b

    assert total.input_tokens == 15
    assert total.output_tokens == 5
    # Cached reads are the bulk of an agent run; counting only `input_tokens` would
    # under-report this by an order of magnitude.
    assert total.total_input_tokens == 15 + 100 + 900
    assert total.as_dict()["total_input_tokens"] == 1015


# ---------------------------------------------------------------------- live client


def test_request_carries_the_settings_this_model_needs():
    client = make_client(make_message())

    AnthropicClient(client=client, model="claude-opus-5", effort="xhigh").complete(
        system="be helpful", messages=[{"role": "user", "content": "hi"}], tools=[{"name": "grep"}]
    )

    request = client.beta.messages.requests[0]
    assert request["model"] == "claude-opus-5"
    assert request["thinking"] == {"type": "adaptive"}
    assert request["output_config"] == {"effort": "xhigh"}
    assert request["cache_control"] == {"type": "ephemeral"}
    assert request["system"] == "be helpful"
    assert request["tools"] == [{"name": "grep"}]


def test_response_conversion_extracts_text_tools_and_usage():
    message = make_message(text="looking", tools=(("grep", {"pattern": "def mean"}),))

    response = AnthropicClient(client=make_client(message)).complete(
        system="s", messages=[], tools=[]
    )

    assert response.text == "looking"
    assert response.tool_calls == (
        ToolCall(id="toolu_0", name="grep", arguments={"pattern": "def mean"}),
    )
    assert response.wants_tools is True
    assert response.usage.total_input_tokens == 6100
    # Content blocks are kept verbatim — thinking blocks must be echoed back unchanged.
    assert response.content == message.content


def test_a_refusal_is_raised_rather_than_returned_as_an_empty_turn():
    message = make_message(
        text="", stop_reason="refusal", stop_details=SimpleNamespace(category="cyber")
    )

    with pytest.raises(ModelError, match="declined this request .*cyber"):
        AnthropicClient(client=make_client(message)).complete(system="s", messages=[], tools=[])


def test_fallbacks_are_requested_by_default():
    client = make_client(make_message())

    AnthropicClient(client=client).complete(system="s", messages=[], tools=[])

    request = client.beta.messages.requests[0]
    assert request["fallbacks"] == "default"
    assert request["betas"] == ["server-side-fallback-2026-07-01"]
    assert client.messages.requests == []


def test_an_unavailable_fallback_beta_degrades_once_and_stays_degraded():
    client = make_client(make_message(), beta_error=ApiError("unknown beta: fallbacks", 400))
    model = AnthropicClient(client=client)

    model.complete(system="s", messages=[], tools=[])
    model.complete(system="s", messages=[], tools=[])

    # One rejected beta attempt, then it stops paying for a request it knows will fail.
    assert len(client.beta.messages.requests) == 1
    assert len(client.messages.requests) == 2
    assert model._use_fallbacks is False


def test_fallbacks_can_be_turned_off():
    client = make_client(make_message())

    AnthropicClient(client=client, fallback_model=None).complete(system="s", messages=[], tools=[])

    assert client.beta.messages.requests == []
    assert len(client.messages.requests) == 1


def test_a_real_api_error_is_not_swallowed_by_the_fallback_retry():
    client = make_client(make_message(), beta_error=ApiError("rate limited", 429))

    with pytest.raises(ModelError, match="rate limited"):
        AnthropicClient(client=client).complete(system="s", messages=[], tools=[])

    # The 429 must not be retried as though the beta were unsupported.
    assert client.messages.requests == []


# ------------------------------------------------------------------- scripted client


def test_scripted_client_replays_turns_in_order():
    client = ScriptedClient(
        [
            ScriptedResponse.calling("grep", pattern="def mean"),
            ScriptedResponse(text="found it"),
        ]
    )

    first = client.complete(system="s", messages=[], tools=[])
    second = client.complete(system="s", messages=[], tools=[])

    assert first.tool_calls[0].name == "grep"
    assert first.stop_reason == "tool_use"
    assert second.text == "found it"
    assert second.stop_reason == "end_turn"
    assert client.calls == 2


def test_scripted_client_says_so_when_the_script_runs_out():
    client = ScriptedClient([ScriptedResponse(text="only one")])
    client.complete(system="s", messages=[], tools=[])

    with pytest.raises(ModelError, match="ran out of responses"):
        client.complete(system="s", messages=[], tools=[])


def test_scripted_client_can_react_to_the_conversation():
    def script(messages: list[dict[str, Any]]) -> ScriptedResponse:
        seen = str(messages)
        return ScriptedResponse(text="second" if "first" in seen else "first")

    client = ScriptedClient(script)

    assert client.complete(system="s", messages=[], tools=[]).text == "first"
    assert (
        client.complete(
            system="s", messages=[{"role": "user", "content": "first"}], tools=[]
        ).text
        == "second"
    )


def test_scripted_response_builds_provider_shaped_content():
    response = ScriptedResponse.calling("edit_file", text="fixing", path="a.py").to_response()

    assert response.content == [
        {"type": "text", "text": "fixing"},
        {
            "type": "tool_use",
            "id": "call_edit_file",
            "name": "edit_file",
            "input": {"path": "a.py"},
        },
    ]


def test_scripted_client_records_what_it_was_asked():
    client = ScriptedClient([ScriptedResponse(text="ok")])

    client.complete(
        system="system text",
        messages=[{"role": "user", "content": "hello"}],
        tools=[{"name": "grep"}],
    )

    assert client.requests[0]["system"] == "system text"
    assert client.requests[0]["messages"] == [{"role": "user", "content": "hello"}]
