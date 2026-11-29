"""Deterministic scripted provider (R02) — the fake every later slice can trust.

This is not a mock bolted onto the tests: it is a **real implementation** of the
:class:`~postel_studio.runtime.providers.ModelProvider` protocol whose behaviour is fully described
by data. A script is a tuple of :data:`FakeStep` — normalised chunks yielded in order, or a
:class:`~postel_studio.runtime.providers.ProviderError` raised at that position. There is no clock,
no randomness, no IO, and the request does not influence the script, so two runs of the same
provider produce equal chunk tuples (R02 D7). That is what lets R03/R09 conformance tests run
without a network.

The named script builders below cover every normalised chunk kind, split and parallel tool calls,
an empty stream, and injection of all five ``provider_*`` error kinds (doc 16 §4 taxonomy). A
provider also refuses scripts that would contradict its declared capabilities (D6): a provider
that says it cannot reason must not stream thinking, and saying otherwise would make the seam lie.

This module is pure (R02 D8): no IO, no network, no upper layer.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Final

from postel_studio.runtime.events import Usage
from postel_studio.runtime.providers import (
    FinishChunk,
    ProviderCapabilities,
    ProviderChunk,
    ProviderError,
    ProviderErrorCode,
    ProviderRequest,
    TextChunk,
    ThinkingChunk,
    ToolCallChunk,
    UsageChunk,
)

FAKE_PROVIDER: Final = "fake"
FAKE_ERROR_MESSAGE: Final = "fake provider scripted failure"
DEFAULT_CAPABILITIES: Final = ProviderCapabilities(
    tools=True,
    parallel_tool_calls=True,
    reasoning=True,
    images=False,
    max_context=128_000,
    streaming=True,
)

# One script entry: a normalised chunk to yield, or a ProviderError to raise in place.
type FakeStep = ProviderChunk | ProviderError


@dataclass(frozen=True, slots=True)
class FakeProvider:
    """A provider whose entire behaviour is the ``script`` tuple (R02 D7)."""

    script: tuple[FakeStep, ...]
    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def __post_init__(self) -> None:
        _validate_script(self.script, self.capabilities)

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        """Yield the scripted chunks; a scripted :class:`ProviderError` is raised in place."""
        return _iterate_script(self.script)


async def _iterate_script(script: tuple[FakeStep, ...]) -> AsyncIterator[ProviderChunk]:
    for step in script:
        if isinstance(step, ProviderError):
            raise step
        yield step


def canonical_script() -> tuple[FakeStep, ...]:
    """Text + thinking + usage + finish: the doc 16 §10 R02 acceptance stream."""
    return (
        ThinkingChunk(delta="checking the workspace"),
        TextChunk(delta="fake "),
        TextChunk(delta="reply"),
        UsageChunk(usage=Usage(prompt_tokens=42, completion_tokens=7)),
        FinishChunk(reason="stop"),
    )


def empty_stream_script() -> tuple[FakeStep, ...]:
    """A completion with no content: only the finish chunk (still a well-formed stream, D3)."""
    return (FinishChunk(reason="stop"),)


def error_script(code: ProviderErrorCode) -> tuple[FakeStep, ...]:
    """Fail before yielding anything, with the requested normalised code."""
    return (ProviderError(code, FAKE_ERROR_MESSAGE),)


def partial_then_error_script(code: ProviderErrorCode) -> tuple[FakeStep, ...]:
    """Stream one text delta and then fail — the mid-stream error path."""
    return (TextChunk(delta="partial"), ProviderError(code, FAKE_ERROR_MESSAGE))


def tool_call_script(
    *,
    call_id: str = "call_1",
    name: str = "fs.read",
    arguments: str = '{"path": "README.md"}',
    arguments_delta_size: int = 5,
    index: int = 0,
) -> tuple[FakeStep, ...]:
    """One tool call whose ``arguments`` are split across several ``arguments_delta`` chunks."""
    pieces = _split_arguments(arguments, arguments_delta_size)
    chunks: list[FakeStep] = [
        ToolCallChunk(index=index, id=call_id, name=name, arguments_delta=pieces[0])
    ]
    chunks.extend(ToolCallChunk(index=index, arguments_delta=piece) for piece in pieces[1:])
    chunks.append(FinishChunk(reason="tool_calls"))
    return tuple(chunks)


def parallel_tool_call_script(
    calls: tuple[tuple[str, str, str], ...] = (
        ("call_1", "fs.read", '{"path": "a.txt"}'),
        ("call_2", "fs.read", '{"path": "b.txt"}'),
    ),
    *,
    arguments_delta_size: int = 4,
) -> tuple[FakeStep, ...]:
    """Two (or more) tool calls whose argument fragments are interleaved across indices (D4)."""
    heads: list[FakeStep] = []
    tails: list[list[FakeStep]] = []
    for index, (call_id, name, arguments) in enumerate(calls):
        pieces = _split_arguments(arguments, arguments_delta_size)
        heads.append(ToolCallChunk(index=index, id=call_id, name=name, arguments_delta=pieces[0]))
        tails.append([ToolCallChunk(index=index, arguments_delta=piece) for piece in pieces[1:]])
    body: list[FakeStep] = []
    for round_index in range(max((len(tail) for tail in tails), default=0)):
        body.extend(tail[round_index] for tail in tails if round_index < len(tail))
    return (*heads, *body, FinishChunk(reason="tool_calls"))


def _split_arguments(arguments: str, size: int) -> list[str]:
    if size < 1:
        raise ValueError("arguments_delta_size must be at least 1")
    pieces = [arguments[offset : offset + size] for offset in range(0, len(arguments), size)]
    return pieces or [""]


def _validate_script(script: tuple[FakeStep, ...], capabilities: ProviderCapabilities) -> None:
    """Refuse a script that contradicts the capabilities this provider declares (D6)."""
    if not capabilities.streaming:
        raise ValueError("FakeProvider only streams; capabilities.streaming=False is contradictory")
    if not capabilities.reasoning and any(isinstance(step, ThinkingChunk) for step in script):
        raise ValueError("script emits thinking but the provider declares reasoning=False")
    if not capabilities.tools and any(isinstance(step, ToolCallChunk) for step in script):
        raise ValueError("script emits tool calls but the provider declares tools=False")
    indices = {step.index for step in script if isinstance(step, ToolCallChunk)}
    if len(indices) > 1 and not capabilities.parallel_tool_calls:
        raise ValueError(
            "script emits parallel tool calls but the provider declares parallel_tool_calls=False"
        )


__all__ = [
    "DEFAULT_CAPABILITIES",
    "FAKE_ERROR_MESSAGE",
    "FAKE_PROVIDER",
    "FakeProvider",
    "FakeStep",
    "canonical_script",
    "empty_stream_script",
    "error_script",
    "parallel_tool_call_script",
    "partial_then_error_script",
    "tool_call_script",
]
