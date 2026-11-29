"""R02 · the provider seam itself: chunk union, tool-call assembly, finish/error vocabulary.

These are the contract tests for doc 16 §4's "provider chunks are normalised into
text/thinking/tool-call/usage/finish". The wire adapter and the fake provider are proven elsewhere;
this file owns the *normalised* semantics every adapter must land on.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError, fields
from typing import Any, assert_type, cast, get_args

import pytest

from postel_studio.runtime import (
    PROVIDER_ERROR_CODES,
    AssembledToolCall,
    FakeProvider,
    FinishChunk,
    FinishReason,
    ModelProvider,
    ProviderCapabilities,
    ProviderChunk,
    ProviderError,
    ProviderErrorCode,
    TextChunk,
    ThinkingChunk,
    ToolCallChunk,
    Usage,
    UsageChunk,
    assemble_tool_calls,
    canonical_script,
    normalise_finish_reason,
)
from tests.provider_util import make_provider_request

_TEXT = TextChunk(delta="hello")
_THINKING = ThinkingChunk(delta="thinking")
_TOOL = ToolCallChunk(index=0, id="call_1", name="fs.read", arguments_delta='{"path":')
_USAGE = UsageChunk(usage=Usage(prompt_tokens=3, completion_tokens=2))
_FINISH = FinishChunk(reason="stop")


def test_chunk_union_covers_the_five_normalised_kinds() -> None:
    """R02-A1 / D2: every documented chunk kind is part of the closed union."""
    samples: tuple[ProviderChunk, ...] = (_TEXT, _THINKING, _TOOL, _USAGE, _FINISH)
    assert [type(chunk).__name__ for chunk in samples] == [
        "TextChunk",
        "ThinkingChunk",
        "ToolCallChunk",
        "UsageChunk",
        "FinishChunk",
    ]
    for chunk in samples:
        assert isinstance(chunk, (TextChunk, ThinkingChunk, ToolCallChunk, UsageChunk, FinishChunk))
    assert assert_type(_TEXT.delta, str) == "hello"
    assert assert_type(_TOOL.arguments_delta, str) == '{"path":'


def test_chunk_field_names_are_frozen() -> None:
    """D2: the field names are the contract later slices pattern-match on."""
    assert [field.name for field in fields(TextChunk)] == ["delta"]
    assert [field.name for field in fields(ThinkingChunk)] == ["delta"]
    assert [field.name for field in fields(ToolCallChunk)] == [
        "index",
        "id",
        "name",
        "arguments_delta",
    ]
    assert [field.name for field in fields(UsageChunk)] == ["usage"]
    assert [field.name for field in fields(FinishChunk)] == ["reason"]


def test_chunks_and_requests_are_frozen() -> None:
    """A chunk mutated after it was yielded would make the accumulation untrustworthy."""
    with pytest.raises(FrozenInstanceError):
        _TEXT.delta = "changed"  # type: ignore[misc]
    request = make_provider_request()
    with pytest.raises(FrozenInstanceError):
        request.system_prompt = "changed"  # type: ignore[misc]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("stop", "stop"),
        ("length", "length"),
        ("tool_calls", "tool_calls"),
        ("function_call", "tool_calls"),
        ("content_filter", "error"),
        ("something_new", "error"),
    ],
)
def test_finish_reason_is_normalised_without_inventing_stop(
    raw: str, expected: FinishReason
) -> None:
    """D3: unknown wire reasons end the stream as ``error``, never as a normal stop."""
    assert normalise_finish_reason(raw) == expected


def test_provider_error_code_namespace_matches_the_event_namespace() -> None:
    """D5: the seam's code type is doc 16 §4's closed namespace, not a parallel invention."""
    # PEP 695 aliases expose their value as ``__value__``; ``get_args`` on the alias itself is empty
    # on Python 3.12, so unwrap explicitly instead of asserting against an empty tuple.
    alias_value = cast(Any, ProviderErrorCode).__value__
    assert set(get_args(alias_value)) == set(PROVIDER_ERROR_CODES)


def test_provider_error_carries_code_message_and_status() -> None:
    """D5: the normalised code is a field, and ``str()`` keeps it visible for logs."""
    error = ProviderError("provider_auth", "provider rejected the credentials", status_code=401)
    assert error.code == "provider_auth"
    assert error.message == "provider rejected the credentials"
    assert error.status_code == 401
    assert str(error) == "provider_auth: provider rejected the credentials"
    assert isinstance(error, Exception)


def test_assembled_tool_call_arguments_span_chunks() -> None:
    """R02-A2 / D4: argument fragments concatenate in stream order into one JSON string."""
    chunks: tuple[ProviderChunk, ...] = (
        TextChunk(delta="I will read that"),
        ToolCallChunk(index=0, id="call_1", name="fs.read", arguments_delta='{"pa'),
        ToolCallChunk(index=0, arguments_delta='th": "RE'),
        ToolCallChunk(index=0, arguments_delta='ADME.md"}'),
    )
    assembled = assemble_tool_calls(chunks)
    assert len(assembled) == 1
    assert assembled[0] == AssembledToolCall(
        index=0, id="call_1", name="fs.read", arguments='{"path": "README.md"}'
    )
    assert assert_type(assembled[0].id, str) == "call_1"


def test_parallel_tool_calls_assemble_by_index() -> None:
    """R02-A2: interleaved fragments for two indices become two calls, in index order."""
    chunks: tuple[ProviderChunk, ...] = (
        ToolCallChunk(index=0, id="call_a", name="fs.read", arguments_delta='{"path"'),
        ToolCallChunk(index=1, id="call_b", name="fs.read", arguments_delta='{"path"'),
        ToolCallChunk(index=1, arguments_delta=': "b.txt"}'),
        ToolCallChunk(index=0, arguments_delta=': "a.txt"}'),
    )
    assembled = assemble_tool_calls(chunks)
    assert [call.index for call in assembled] == [0, 1]
    assert [call.id for call in assembled] == ["call_a", "call_b"]
    assert [call.arguments for call in assembled] == ['{"path": "a.txt"}', '{"path": "b.txt"}']


def test_id_and_name_are_first_non_empty_wins() -> None:
    """D4: a provider that repeats the same id/name is tolerated; repeats are ignored."""
    chunks: tuple[ProviderChunk, ...] = (
        ToolCallChunk(index=0, id="call_1", name="fs.read", arguments_delta="{}"),
        ToolCallChunk(index=0, id="call_1", name="fs.read", arguments_delta=""),
        ToolCallChunk(index=0, id="call_1"),
    )
    assembled = assemble_tool_calls(chunks)
    assert assembled[0].id == "call_1"
    assert assembled[0].name == "fs.read"
    assert assembled[0].arguments == "{}"


def test_tool_call_with_empty_arguments_is_allowed() -> None:
    """A no-argument tool is a real call, not a malformed one."""
    assembled = assemble_tool_calls((ToolCallChunk(index=0, id="call_1", name="fs.list"),))
    assert assembled[0].arguments == ""


def test_tool_call_without_id_is_rejected() -> None:
    """D4: inventing an id would make a fabricated tool result look real."""
    with pytest.raises(ProviderError) as excinfo:
        assemble_tool_calls((ToolCallChunk(index=0, name="fs.read", arguments_delta="{}"),))
    assert excinfo.value.code == "provider_invalid"
    assert "no call id" in excinfo.value.message


def test_tool_call_without_name_is_rejected() -> None:
    """D4: a call without a tool name cannot be dispatched, so it is a provider failure."""
    with pytest.raises(ProviderError) as excinfo:
        assemble_tool_calls((ToolCallChunk(index=0, id="call_1", arguments_delta="{}"),))
    assert excinfo.value.code == "provider_invalid"
    assert "no tool name" in excinfo.value.message


def test_conflicting_id_on_one_index_is_rejected() -> None:
    """D4: one index identifying two different calls is malformed, not "last one wins"."""
    with pytest.raises(ProviderError) as excinfo:
        assemble_tool_calls(
            (
                ToolCallChunk(index=0, id="call_1", name="fs.read"),
                ToolCallChunk(index=0, id="call_2"),
            )
        )
    assert excinfo.value.code == "provider_invalid"
    assert "changed its id" in excinfo.value.message


def test_conflicting_name_on_one_index_is_rejected() -> None:
    """D4: the same call cannot turn into a different tool mid-stream."""
    with pytest.raises(ProviderError) as excinfo:
        assemble_tool_calls(
            (
                ToolCallChunk(index=0, id="call_1", name="fs.read"),
                ToolCallChunk(index=0, name="fs.write"),
            )
        )
    assert excinfo.value.code == "provider_invalid"
    assert "changed its name" in excinfo.value.message


def test_assembler_ignores_non_tool_chunks() -> None:
    """The assembler consumes a whole stream, so text/thinking/usage rows must be skipped."""
    assembled = assemble_tool_calls(
        (TextChunk(delta="x"), _THINKING, _USAGE, ToolCallChunk(index=0, id="c", name="t"), _FINISH)
    )
    assert [call.id for call in assembled] == ["c"]


def test_fake_provider_satisfies_the_protocol_statically() -> None:
    """R02-A1: the fake provider is assignable to the protocol (mypy proves the shape)."""
    provider: ModelProvider = FakeProvider(script=canonical_script())
    assert provider.capabilities == ProviderCapabilities(
        tools=True, parallel_tool_calls=True, reasoning=True, max_context=128_000
    )
