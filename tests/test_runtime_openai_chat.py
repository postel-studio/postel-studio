"""R02 · OpenAI Chat Completions adapter over a **real local HTTP server**.

No SSE parser mocking: the adapter opens a TCP connection to a threaded ``http.server``, sends a
real POST, and parses the bytes the server writes. The scripted part is the provider behaviour
(status / body / chunks / delays), which is exactly the boundary R02 must normalise.

R02 acceptance: A5 (real wire adapter), A6 (error normalisation + secret safety), A8 (capabilities
surfaced as data) and the D5 table in ``docs/design/issues/R02-provider-seam.md``.
"""

from __future__ import annotations

import asyncio
import json
import socket
from typing import Any

import pytest

from postel_studio.runtime import (
    AssembledToolCall,
    FinishChunk,
    ProviderCapabilities,
    TextChunk,
    ThinkingChunk,
    ToolCallChunk,
    UsageChunk,
    assemble_tool_calls,
)
from postel_studio.runtime.openai_chat import (
    OPENAI_CHAT_PATH,
    OpenAIChatConfig,
    OpenAIChatProvider,
    endpoint_for,
)
from tests.openai_stub import (
    OpenAIChatStub,
    StubResponse,
    sse_chunks,
    sse_without_done,
)
from tests.provider_util import collect, collect_error, drain_until_error, make_provider_request

API_KEY = "sk-r02-secret-key-do-not-log"
CAPABILITIES = ProviderCapabilities(
    tools=True, parallel_tool_calls=True, reasoning=True, images=False, max_context=64_000
)
FINISH_STOP: dict[str, Any] = {"choices": [{"delta": {}, "finish_reason": "stop"}]}


def make_config(
    base_url: str,
    *,
    capabilities: ProviderCapabilities = CAPABILITIES,
    timeout_seconds: float = 5.0,
) -> OpenAIChatConfig:
    return OpenAIChatConfig(
        base_url=base_url,
        api_key=API_KEY,
        model_id="test-model",
        capabilities=capabilities,
        timeout_seconds=timeout_seconds,
    )


def make_provider(base_url: str, **config_kwargs: Any) -> OpenAIChatProvider:
    return OpenAIChatProvider(make_config(base_url, **config_kwargs))


def text_delta(text: str) -> dict[str, Any]:
    return {"choices": [{"delta": {"content": text}}]}


def reasoning_delta(text: str) -> dict[str, Any]:
    return {"choices": [{"delta": {"reasoning_content": text}}]}


def tool_call_delta(
    *,
    index: int,
    call_id: str | None = None,
    name: str | None = None,
    arguments: str | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {"index": index}
    if call_id is not None:
        entry["id"] = call_id
        entry["type"] = "function"
    function: dict[str, Any] = {}
    if name is not None:
        function["name"] = name
    if arguments is not None:
        function["arguments"] = arguments
    if function:
        entry["function"] = function
    return {"choices": [{"delta": {"tool_calls": [entry]}}]}


def finish(reason: str = "stop") -> dict[str, Any]:
    return {"choices": [{"delta": {}, "finish_reason": reason}]}


def usage_payload(
    *, prompt: int = 10, completion: int = 5, cached: int | None = None
) -> dict[str, Any]:
    raw: dict[str, Any] = {"prompt_tokens": prompt, "completion_tokens": completion}
    if cached is not None:
        raw["prompt_tokens_details"] = {"cached_tokens": cached}
    return {"choices": [], "usage": raw}


def _server(*payloads: dict[str, Any] | str) -> OpenAIChatStub:
    return OpenAIChatStub(StubResponse(chunks=sse_chunks(*payloads)))


# ---------------------------------------------------------------------------
# Wire request shape (R02-A5)
# ---------------------------------------------------------------------------


def test_request_path_headers_and_body() -> None:
    """R02-A5: one POST to /chat/completions with bearer auth and the provider-neutral payload."""
    with _server(FINISH_STOP) as stub:
        provider = make_provider(stub.base_url)
        assert collect(provider, make_provider_request()) == (FinishChunk(reason="stop"),)
        assert len(stub.requests) == 1
        captured = stub.requests[0]
        assert captured.method == "POST"
        assert captured.path == f"/v1{OPENAI_CHAT_PATH}"
        assert captured.headers["Authorization"] == f"Bearer {API_KEY}"
        assert captured.headers["Accept"] == "text/event-stream"
        assert captured.headers["Content-Type"] == "application/json"
        body = captured.json_body()
        assert body["model"] == "test-model"
        assert body["stream"] is True
        assert body["messages"][0] == {
            "role": "system",
            "content": "You are a deterministic test provider.",
        }
        assert body["messages"][1] == {"role": "user", "content": "hello"}
        assert body["tools"][0]["type"] == "function"
        # U14: the wire name is provider-safe (`^[a-zA-Z0-9_-]+$`); the internal name stays dotted.
        assert body["tools"][0]["function"]["name"] == "fs_read"
        assert body["tools"][0]["function"]["parameters"] == {
            "type": "object",
            "properties": {"path": {"type": "string"}},
        }
        assert body["tool_choice"] == "auto"


def test_request_without_tools_omits_tool_fields() -> None:
    """An empty tool list must not be sent as an empty/auto tool declaration."""
    with _server(FINISH_STOP) as stub:
        collect(make_provider(stub.base_url), make_provider_request(tools=()))
        body = stub.requests[0].json_body()
        assert "tools" not in body
        assert "tool_choice" not in body


def test_tool_message_fields_are_mapped() -> None:
    """Tool results keep their ``tool_call_id`` and optional ``name`` on the wire."""
    from postel_studio.runtime import Message

    request = make_provider_request(
        messages=(
            Message(role="user", content="read it"),
            Message(role="assistant", content="ok"),
            Message(role="tool", content="file body", tool_call_id="call_1", name="fs.read"),
        )
    )
    with _server(FINISH_STOP) as stub:
        collect(make_provider(stub.base_url), request)
        messages = stub.requests[0].json_body()["messages"]
        assert messages[-1] == {
            "role": "tool",
            "content": "file body",
            "tool_call_id": "call_1",
            "name": "fs.read",
        }


def test_assistant_tool_calls_are_mapped_to_the_wire() -> None:
    """R03-A6/D3: an assistant message's `tool_calls` history is replayed as function calls.

    R02 named this gap (R01's `Message` could not carry `tool_calls`); R03 closes it additively and
    the adapter must send the raw argument text back, not a re-serialised object.
    """
    from postel_studio.runtime import Message, ToolCallRef

    request = make_provider_request(
        messages=(
            Message(role="user", content="read it"),
            Message(
                role="assistant",
                content="",
                tool_calls=(
                    ToolCallRef(id="call_1", name="fs.read", arguments='{"path": "README.md"}'),
                ),
            ),
            Message(role="tool", content="file body", tool_call_id="call_1", name="fs.read"),
        )
    )
    with _server(FINISH_STOP) as stub:
        collect(make_provider(stub.base_url), request)
        messages = stub.requests[0].json_body()["messages"]
        assert messages[2] == {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "fs_read", "arguments": '{"path": "README.md"}'},
                }
            ],
        }
        assert messages[3] == {
            "role": "tool",
            "content": "file body",
            "tool_call_id": "call_1",
            "name": "fs.read",
        }


def test_capabilities_are_surfaced_unchanged_and_endpoint_is_chat_completions() -> None:
    """R02-A8 / D6: the adapter surfaces the caller's capabilities and calls one endpoint."""
    config = make_config("http://127.0.0.1:9/v1/")
    provider = OpenAIChatProvider(config)
    assert provider.capabilities == CAPABILITIES
    assert provider.endpoint == "http://127.0.0.1:9/v1/chat/completions"
    assert provider.provider == "openai_chat"


def test_request_that_names_another_model_is_rejected_before_any_io() -> None:
    """D6: capabilities belong to one pairing; a mismatched request must not use them silently."""
    provider = make_provider("http://127.0.0.1:9/v1")
    from postel_studio.runtime import ModelRef

    wrong = make_provider_request(model=ModelRef(provider="openai_chat", model_id="other"))
    with pytest.raises(ValueError, match="does not match this adapter"):
        provider.stream(wrong)


# ---------------------------------------------------------------------------
# Happy-path SSE parsing (R02-A5, D2/D3)
# ---------------------------------------------------------------------------


def test_stream_text_thinking_and_finish_in_one_server() -> None:
    """R02-A5: text/thinking/finish arrive as the documented chunk kinds in stream order."""
    payloads = (text_delta("Hel"), reasoning_delta("checking"), text_delta("lo"), finish())
    with _server(*payloads) as stub:
        chunks = collect(make_provider(stub.base_url), make_provider_request())
    assert [type(chunk).__name__ for chunk in chunks] == [
        "TextChunk",
        "ThinkingChunk",
        "TextChunk",
        "FinishChunk",
    ]
    assert "".join(chunk.delta for chunk in chunks if isinstance(chunk, TextChunk)) == "Hello"
    thinking = [chunk.delta for chunk in chunks if isinstance(chunk, ThinkingChunk)]
    assert thinking == ["checking"]
    assert chunks[-1] == FinishChunk(reason="stop")


def test_stream_tool_call_deltas_assemble() -> None:
    """R02-A2/A5: a split wire tool call assembles into the original arguments."""
    arguments = '{"path": "README.md"}'
    with _server(
        tool_call_delta(index=0, call_id="call_1", name="fs.read", arguments=""),
        tool_call_delta(index=0, arguments=arguments[:6]),
        tool_call_delta(index=0, arguments=arguments[6:]),
        finish("tool_calls"),
    ) as stub:
        chunks = collect(make_provider(stub.base_url), make_provider_request())
    assert chunks[-1] == FinishChunk(reason="tool_calls")
    assert assemble_tool_calls(chunks) == (
        AssembledToolCall(index=0, id="call_1", name="fs.read", arguments=arguments),
    )
    deltas = [chunk.arguments_delta for chunk in chunks if isinstance(chunk, ToolCallChunk)]
    assert len(deltas) == 3


def test_stream_parallel_tool_calls_assemble() -> None:
    """R02-A2/A5: interleaved wire indices become two independent tool calls."""
    with _server(
        tool_call_delta(index=0, call_id="call_a", name="fs.read", arguments=""),
        tool_call_delta(index=1, call_id="call_b", name="fs.read", arguments=""),
        tool_call_delta(index=1, arguments='{"path": "b.txt"}'),
        tool_call_delta(index=0, arguments='{"path": "a.txt"}'),
        finish("tool_calls"),
    ) as stub:
        chunks = collect(make_provider(stub.base_url), make_provider_request())
    assembled = assemble_tool_calls(chunks)
    assert [call.id for call in assembled] == ["call_a", "call_b"]
    assert [call.arguments for call in assembled] == ['{"path": "a.txt"}', '{"path": "b.txt"}']


def test_usage_is_parsed_with_cached_tokens() -> None:
    """Usage fields map onto R01's Usage type, cached tokens included."""
    final_usage = usage_payload(prompt=12, completion=3, cached=2)
    with _server(text_delta("hi"), finish(), final_usage) as stub:
        chunks = collect(make_provider(stub.base_url), make_provider_request())
    usage_chunks = [chunk for chunk in chunks if isinstance(chunk, UsageChunk)]
    assert len(usage_chunks) == 1
    assert usage_chunks[0].usage.prompt_tokens == 12
    assert usage_chunks[0].usage.completion_tokens == 3
    assert usage_chunks[0].usage.cached_tokens == 2


def test_usage_after_finish_is_allowed_and_kept() -> None:
    """D3: OpenAI's trailing usage chunk after finish must not be dropped."""
    with _server(finish(), usage_payload()) as stub:
        chunks = collect(make_provider(stub.base_url), make_provider_request())
    assert isinstance(chunks[0], FinishChunk)
    assert isinstance(chunks[1], UsageChunk)
    assert len(chunks) == 2


def test_usage_in_the_finish_payload_is_kept() -> None:
    """A provider may report usage in the same payload as finish_reason."""
    usage = usage_payload()["usage"]
    payload = {"choices": [{"delta": {}, "finish_reason": "length"}], "usage": usage}
    with _server(payload) as stub:
        chunks = collect(make_provider(stub.base_url), make_provider_request())
    assert chunks[0] == FinishChunk(reason="length")
    assert isinstance(chunks[1], UsageChunk)


def test_comment_and_event_lines_are_ignored() -> None:
    """SSE comments/event fields carry nothing this adapter uses and must not break parsing."""
    keepalive = (b": keep-alive\n\n", b"event: ping\n\n")
    with OpenAIChatStub(
        StubResponse(chunks=(*keepalive, *sse_chunks(text_delta("ok"), finish())))
    ) as stub:
        chunks = collect(make_provider(stub.base_url), make_provider_request())
    assert [type(chunk).__name__ for chunk in chunks] == ["TextChunk", "FinishChunk"]


def test_finish_reason_function_call_is_a_tool_call() -> None:
    """Legacy OpenAI ``function_call`` normalises onto the same tool-call finish reason."""
    with _server(text_delta("x"), finish("function_call")) as stub:
        chunks = collect(make_provider(stub.base_url), make_provider_request())
    assert chunks[-1] == FinishChunk(reason="tool_calls")


# ---------------------------------------------------------------------------
# HTTP error mapping (R02-A6, D5)
# ---------------------------------------------------------------------------


def _http_stub(status: int, body: bytes = b"") -> OpenAIChatStub:
    return OpenAIChatStub(StubResponse(status=status, body=body))


def test_http_401_maps_to_provider_auth() -> None:
    """R02-A6: rejected credentials are ``provider_auth``, not a generic invalid request."""
    with _http_stub(401, b'{"error": {"code": "invalid_api_key"}}') as stub:
        error = collect_error(make_provider(stub.base_url), make_provider_request())
    assert error.code == "provider_auth"
    assert error.status_code == 401
    assert error.message


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (401, b'{"error": {"code": "invalid_api_key"}}', "provider_auth"),
        (403, b'{"error": {"type": "permission_denied"}}', "provider_auth"),
        (404, b'{"error": {"code": "model_not_found"}}', "provider_invalid"),
        (429, b'{"error": {"code": "rate_limit_exceeded"}}', "provider_rate_limit"),
        (400, b'{"error": {"code": "context_length_exceeded"}}', "provider_context"),
        (400, b'{"error": {"type": "invalid_api_key"}}', "provider_auth"),
        (400, b'{"error": {"message": "something odd"}}', "provider_invalid"),
        (402, b"", "provider_invalid"),
        (413, b"", "provider_context"),
        (500, b'{"error": {"type": "server_error"}}', "provider_network"),
        (503, b"", "provider_network"),
    ],
    ids=[
        "401-auth",
        "403-auth",
        "404-invalid",
        "429-rate-limit",
        "400-context",
        "400-auth-code",
        "400-unknown",
        "402-invalid",
        "413-context",
        "500-network",
        "503-network",
    ],
)
def test_http_status_maps_to_normalised_code(status: int, body: bytes, expected: str) -> None:
    """R02-A6: the whole documented boundary table, one row at a time."""
    with _http_stub(status, body) as stub:
        error = collect_error(make_provider(stub.base_url), make_provider_request())
    assert error.code == expected
    assert error.status_code == status
    assert error.message


def test_timeout_before_headers_maps_to_provider_network() -> None:
    """R02-A6: an unresponsive provider is a transient ``provider_network``."""
    with OpenAIChatStub(
        StubResponse(delay_before_headers=2.0, chunks=sse_chunks(finish()))
    ) as stub:
        error = collect_error(
            make_provider(stub.base_url, timeout_seconds=0.2), make_provider_request()
        )
    assert error.code == "provider_network"
    assert error.message in {"provider connection failed", "provider request timed out"}


def test_timeout_during_stream_maps_to_provider_network() -> None:
    """R02-A6: a stalled stream keeps the partial output and reports ``provider_network``."""
    with OpenAIChatStub(
        StubResponse(chunks=(*sse_chunks(text_delta("partial")),), delay_between_chunks=2.0)
    ) as stub:
        chunks, error = asyncio.run(
            drain_until_error(
                make_provider(stub.base_url, timeout_seconds=0.2), make_provider_request()
            )
        )
    assert chunks, "the partial text chunk should have been yielded before the timeout"
    assert all(isinstance(chunk, TextChunk) for chunk in chunks)
    assert error.code == "provider_network"
    assert error.message == "provider stream timed out"


def test_connection_failure_maps_to_provider_network() -> None:
    """R02-A6: connection refused is a network failure, not a malformed response."""
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    provider = make_provider(f"http://127.0.0.1:{port}/v1", timeout_seconds=2.0)
    error = collect_error(provider, make_provider_request())
    assert error.code == "provider_network"


# ---------------------------------------------------------------------------
# Malformed / incomplete streams (R02-A6, D3)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("chunks", "expected_fragment"),
    [
        ((b"data: not-json\n\n",), "malformed SSE data"),
        ((b"data: []\n\n",), "non-object SSE payload"),
        ((b'data: {"choices": "nope"}\n\n',), "non-list choices"),
        (
            (b'data: {"choices": [{"delta": {"content": 3}}]}\n\n',),
            "non-string content delta",
        ),
        (
            (b'data: {"choices": [{"delta": {"tool_calls": [{"index": -1}]}}]}\n\n',),
            "invalid tool-call index",
        ),
        (
            (b'data: {"choices": [{"delta": {}, "finish_reason": 7}]}\n\n',),
            "non-string finish_reason",
        ),
        (
            (b'data: {"usage": {"prompt_tokens": "x", "completion_tokens": 1}}\n\n',),
            "invalid 'prompt_tokens'",
        ),
        ((b"data: \xff\n\n",), "non-UTF-8 SSE data"),
    ],
    ids=[
        "bad-json",
        "non-object",
        "bad-choices",
        "bad-content",
        "bad-tool-index",
        "bad-finish-reason",
        "bad-usage",
        "non-utf8",
    ],
)
def test_malformed_sse_is_provider_invalid(
    chunks: tuple[bytes, ...], expected_fragment: str
) -> None:
    """R02-A6: malformed wire data is ``provider_invalid`` with a message naming the field."""
    with OpenAIChatStub(StubResponse(chunks=chunks)) as stub:
        error = collect_error(make_provider(stub.base_url), make_provider_request())
    assert error.code == "provider_invalid"
    assert expected_fragment in error.message


def test_empty_response_body_is_provider_invalid() -> None:
    """R02-A6: a 200 with zero bytes is not an empty completion; it is malformed."""
    with OpenAIChatStub(StubResponse(status=200, body=b"")) as stub:
        error = collect_error(make_provider(stub.base_url), make_provider_request())
    assert error.code == "provider_invalid"
    assert "empty response body" in error.message


def test_stream_without_finish_chunk_is_provider_invalid() -> None:
    """D3: the adapter never invents a stop when the wire never said how the stream ended."""
    with OpenAIChatStub(StubResponse(chunks=sse_without_done(text_delta("hi")))) as stub:
        error = collect_error(make_provider(stub.base_url), make_provider_request())
    assert error.code == "provider_invalid"
    assert "without a finish chunk" in error.message


def test_content_after_finish_is_provider_invalid() -> None:
    """D3: finish is the last content-bearing chunk; anything but usage after it is malformed."""
    with OpenAIChatStub(StubResponse(chunks=sse_chunks(finish(), text_delta("late")))) as stub:
        chunks, error = asyncio.run(
            drain_until_error(make_provider(stub.base_url), make_provider_request())
        )
    assert chunks == (FinishChunk(reason="stop"),)
    assert error.code == "provider_invalid"
    assert "after the finish chunk" in error.message


def test_duplicate_finish_is_provider_invalid() -> None:
    """D3: exactly one finish chunk per stream."""
    with OpenAIChatStub(StubResponse(chunks=sse_chunks(finish(), finish()))) as stub:
        chunks, error = asyncio.run(
            drain_until_error(make_provider(stub.base_url), make_provider_request())
        )
    assert chunks == (FinishChunk(reason="stop"),)
    assert error.code == "provider_invalid"
    assert "more than one finish" in error.message


def test_in_stream_error_object_is_normalised() -> None:
    """Some OpenAI-compatible servers stream an error object instead of an HTTP status."""
    with OpenAIChatStub(
        StubResponse(
            chunks=sse_chunks({"error": {"type": "rate_limit_exceeded", "message": "slow down"}})
        )
    ) as stub:
        error = collect_error(make_provider(stub.base_url), make_provider_request())
    assert error.code == "provider_rate_limit"
    assert "rate_limit_exceeded" in error.message


def test_in_stream_error_without_a_recognised_token_is_invalid() -> None:
    """An error object we cannot classify becomes ``provider_invalid``, not a guess."""
    with OpenAIChatStub(StubResponse(chunks=sse_chunks({"error": "boom"}))) as stub:
        error = collect_error(make_provider(stub.base_url), make_provider_request())
    assert error.code == "provider_invalid"


# ---------------------------------------------------------------------------
# Secret safety (R02-A6/A8, D5/D9)
# ---------------------------------------------------------------------------


def test_provider_error_never_echoes_the_api_key() -> None:
    """R02-A6: a verbose provider body must not leak the key into the normalised message."""
    body = json.dumps(
        {
            "error": {
                "code": "invalid_request_error",
                "message": f"incorrect API key provided: {API_KEY}",
            }
        }
    ).encode()
    with _http_stub(401, body) as stub:
        error = collect_error(make_provider(stub.base_url), make_provider_request())
    assert error.code == "provider_auth"
    assert API_KEY not in error.message
    assert API_KEY not in str(error)
    assert API_KEY not in repr(error)
    assert "invalid_request_error" in error.message


def test_in_stream_error_never_echoes_the_api_key() -> None:
    """The streamed-error path uses the same sanitised extraction as the HTTP path."""
    payload = {"error": {"type": "rate_limit_exceeded", "message": f"key {API_KEY}"}}
    with OpenAIChatStub(StubResponse(chunks=sse_chunks(payload))) as stub:
        error = collect_error(make_provider(stub.base_url), make_provider_request())
    assert error.code == "provider_rate_limit"
    assert API_KEY not in str(error)


def test_config_and_provider_repr_hide_the_api_key() -> None:
    """R02-A8 / D9: configs and providers end up in logs; the key must not be one repr away."""
    config = make_config("http://127.0.0.1:9/v1")
    provider = OpenAIChatProvider(config)
    assert API_KEY not in repr(config)
    assert API_KEY not in repr(provider)


# ---------------------------------------------------------------------------
# Configuration validation (R02-A8)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"base_url": "ftp://example.test/v1"},
        {"base_url": "example.test/v1"},
        {"api_key": ""},
        {"model_id": ""},
        {"timeout_seconds": 0.0},
        {"timeout_seconds": -1.0},
    ],
    ids=["bad-scheme", "relative-url", "empty-key", "empty-model", "zero-timeout", "negative"],
)
def test_invalid_config_is_rejected(kwargs: dict[str, Any]) -> None:
    """Bad adapter config fails at construction, before any network call."""
    base: dict[str, Any] = {
        "base_url": "http://127.0.0.1:9/v1",
        "api_key": API_KEY,
        "model_id": "test-model",
        "capabilities": CAPABILITIES,
        "timeout_seconds": 5.0,
    }
    base.update(kwargs)
    with pytest.raises(ValueError):
        OpenAIChatConfig(**base)


def test_endpoint_for_normalises_trailing_slashes() -> None:
    """One and two trailing slashes must not produce ``//chat/completions``."""
    assert endpoint_for("http://127.0.0.1:9/v1") == "http://127.0.0.1:9/v1/chat/completions"
    assert endpoint_for("http://127.0.0.1:9/v1/") == "http://127.0.0.1:9/v1/chat/completions"
    assert OPENAI_CHAT_PATH == "/chat/completions"
