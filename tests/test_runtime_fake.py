"""R02 · the deterministic fake provider: scripts, error injection and capability honesty.

The fake is a real implementation of the provider protocol (not a mock): its behaviour is data, and
these tests are what later slices (R03/R09) rely on when they need reproducible provider streams.
"""

from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError

import pytest

from postel_studio.runtime import (
    PROVIDER_ERROR_CODES,
    FakeProvider,
    FinishChunk,
    ModelProvider,
    ProviderCapabilities,
    ProviderError,
    ProviderErrorCode,
    TextChunk,
    ThinkingChunk,
    ToolCallChunk,
    UsageChunk,
    assemble_tool_calls,
    canonical_script,
    empty_stream_script,
    error_script,
    parallel_tool_call_script,
    partial_then_error_script,
    tool_call_script,
)
from tests.provider_util import (
    collect,
    collect_error,
    drain_until_error,
    make_provider_request,
)


def test_canonical_script_streams_text_thinking_and_usage() -> None:
    """R02-A1/A4: doc 16 §10's acceptance stream — text + thinking + usage + finish."""
    chunks = collect(FakeProvider(script=canonical_script()), make_provider_request())
    assert [type(chunk).__name__ for chunk in chunks] == [
        "ThinkingChunk",
        "TextChunk",
        "TextChunk",
        "UsageChunk",
        "FinishChunk",
    ]
    text = "".join(chunk.delta for chunk in chunks if isinstance(chunk, TextChunk))
    thinking = "".join(chunk.delta for chunk in chunks if isinstance(chunk, ThinkingChunk))
    assert text == "fake reply"
    assert thinking == "checking the workspace"
    usage_chunks = [chunk for chunk in chunks if isinstance(chunk, UsageChunk)]
    assert usage_chunks[0].usage.prompt_tokens == 42
    assert usage_chunks[0].usage.completion_tokens == 7
    finish = chunks[-1]
    assert isinstance(finish, FinishChunk)
    assert finish.reason == "stop"


def test_fake_provider_is_deterministic() -> None:
    """R02-A4 / D7: same script twice → equal chunk tuples (no clock, no random, no request use)."""
    provider = FakeProvider(script=canonical_script())
    first = collect(provider, make_provider_request())
    second = collect(provider, make_provider_request())
    assert first == second
    assert all(
        isinstance(chunk, (TextChunk, ThinkingChunk, ToolCallChunk, UsageChunk, FinishChunk))
        for chunk in first
    )


def test_stream_is_driven_through_the_protocol() -> None:
    """R02-A1: the fake is used exactly like a real provider (protocol-typed)."""
    provider: ModelProvider = FakeProvider(script=canonical_script())
    requested = make_provider_request()
    chunks = collect(provider, requested)
    assert isinstance(chunks, tuple)
    assert chunks


def test_empty_stream_has_only_a_finish_chunk() -> None:
    """R02-A4: an empty completion is still a well-formed stream (D3: exactly one finish)."""
    chunks = collect(FakeProvider(script=empty_stream_script()), make_provider_request())
    assert len(chunks) == 1
    assert isinstance(chunks[0], FinishChunk)
    assert chunks[0].reason == "stop"


def test_tool_call_script_assembles() -> None:
    """R02-A2/A4: split argument deltas in a scripted stream assemble into one call."""
    arguments = '{"path": "README.md"}'
    chunks = collect(
        FakeProvider(script=tool_call_script(arguments=arguments)), make_provider_request()
    )
    assert isinstance(chunks[-1], FinishChunk)
    assert chunks[-1].reason == "tool_calls"
    assembled = assemble_tool_calls(chunks)
    assert len(assembled) == 1
    assert assembled[0].id == "call_1"
    assert assembled[0].name == "fs.read"
    assert assembled[0].arguments == arguments
    # The script really did split the arguments, rather than sending one complete fragment.
    deltas = [chunk.arguments_delta for chunk in chunks if isinstance(chunk, ToolCallChunk)]
    assert len(deltas) > 2


def test_parallel_tool_call_script_assembles() -> None:
    """R02-A2/A4: two interleaved scripted calls assemble independently."""
    chunks = collect(FakeProvider(script=parallel_tool_call_script()), make_provider_request())
    assembled = assemble_tool_calls(chunks)
    assert [call.id for call in assembled] == ["call_1", "call_2"]
    assert [call.arguments for call in assembled] == ['{"path": "a.txt"}', '{"path": "b.txt"}']


@pytest.mark.parametrize("code", PROVIDER_ERROR_CODES)
def test_every_provider_error_kind_is_injectable(code: ProviderErrorCode) -> None:
    """R02-A4: all five doc 16 §4 kinds can be injected before the first chunk."""
    error = collect_error(FakeProvider(script=error_script(code)), make_provider_request())
    assert error.code == code
    assert error.message


@pytest.mark.parametrize("code", PROVIDER_ERROR_CODES)
def test_partial_then_error_keeps_the_chunks_already_streamed(code: ProviderErrorCode) -> None:
    """R02-A4: a mid-stream failure preserves the partial output emitted before it."""
    chunks, error = asyncio.run(
        drain_until_error(
            FakeProvider(script=partial_then_error_script(code)),
            make_provider_request(),
        )
    )
    assert [type(chunk).__name__ for chunk in chunks] == ["TextChunk"]
    assert error.code == code


def test_fake_provider_is_frozen() -> None:
    """The script is fixed at construction so a stream cannot change behaviour halfway."""
    provider = FakeProvider(script=canonical_script())
    with pytest.raises(FrozenInstanceError):
        provider.script = ()  # type: ignore[misc]


def test_fake_provider_rejects_thinking_without_reasoning() -> None:
    """R02-A4 / D6: capability honesty — a non-reasoning provider cannot stream thinking."""
    capabilities = ProviderCapabilities(tools=True, parallel_tool_calls=True, reasoning=False)
    with pytest.raises(ValueError, match="reasoning=False"):
        FakeProvider(script=(ThinkingChunk(delta="hmm"),), capabilities=capabilities)


def test_fake_provider_rejects_tool_calls_without_tool_support() -> None:
    """R02-A4 / D6: a provider that says tools=False cannot stream a tool call."""
    capabilities = ProviderCapabilities(tools=False, reasoning=True)
    with pytest.raises(ValueError, match="tools=False"):
        FakeProvider(script=(ToolCallChunk(index=0, id="c", name="t"),), capabilities=capabilities)


def test_fake_provider_rejects_parallel_calls_without_parallel_support() -> None:
    """R02-A4 / D6: two indices require the parallel_tool_calls flag."""
    capabilities = ProviderCapabilities(tools=True, parallel_tool_calls=False, reasoning=True)
    with pytest.raises(ValueError, match="parallel_tool_calls=False"):
        FakeProvider(
            script=(
                ToolCallChunk(index=0, id="a", name="t"),
                ToolCallChunk(index=1, id="b", name="t"),
            ),
            capabilities=capabilities,
        )


def test_fake_provider_rejects_non_streaming_capabilities() -> None:
    """R02-A4 / D6: the protocol is streaming-only, so streaming=False is contradictory."""
    capabilities = ProviderCapabilities(streaming=False)
    with pytest.raises(ValueError, match="streaming=False"):
        FakeProvider(script=(FinishChunk(reason="stop"),), capabilities=capabilities)


def test_script_builders_are_deterministic_pure_data() -> None:
    """D7: scripts are plain tuples — comparable, recyclable, serialisable by inspection."""
    assert canonical_script() == canonical_script()
    assert tool_call_script() == tool_call_script()
    assert len(empty_stream_script()) == 1
    # ProviderError compares by identity (it is an exception), so compare its code instead.
    first_error = error_script("provider_network")
    second_error = error_script("provider_network")
    assert len(first_error) == len(second_error) == 1
    assert isinstance(first_error[0], ProviderError)
    assert isinstance(second_error[0], ProviderError)
    assert first_error[0].code == second_error[0].code
    # A script is a tuple of ProviderChunk/ProviderError values, not a callable or generator.
    for step in (*canonical_script(), *tool_call_script(), *error_script("provider_invalid")):
        assert isinstance(
            step,
            (TextChunk, ThinkingChunk, ToolCallChunk, UsageChunk, FinishChunk, ProviderError),
        )


def test_invalid_argument_chunk_size_is_rejected() -> None:
    """A zero-sized split would append nothing and hang the assembler semantics."""
    with pytest.raises(ValueError, match="at least 1"):
        tool_call_script(arguments_delta_size=0)
