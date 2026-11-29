"""Shared scaffolding for the R02 provider tests (not a test module: no ``test_`` prefix).

Every provider test drives the seam through the protocol, so the request shape lives here once.
When ``ProviderRequest`` grows a field, exactly one file changes — the tests cannot drift into
asserting different request shapes.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from postel_studio.runtime import (
    Message,
    ModelProvider,
    ModelRef,
    ProviderChunk,
    ProviderError,
    ProviderRequest,
    ToolDescriptor,
)
from tests.runtime_util import make_request

DEFAULT_MODEL = ModelRef(provider="openai_chat", model_id="test-model")


def make_provider_request(
    *,
    model: ModelRef = DEFAULT_MODEL,
    system_prompt: str = "You are a deterministic test provider.",
    messages: tuple[Message, ...] | None = None,
    tools: tuple[ToolDescriptor, ...] | None = None,
) -> ProviderRequest:
    """A complete provider request; history/tools default to the R01 runtime fixture."""
    base = make_request()
    return ProviderRequest(
        model=model,
        system_prompt=system_prompt,
        messages=base.messages if messages is None else messages,
        tools=base.tools if tools is None else tools,
    )


def make_tool_descriptor() -> ToolDescriptor:
    """The R01 fixture tool descriptor (name/schema shared with the runtime fixture)."""
    return make_request().tools[0]


async def drain(provider: ModelProvider, request: ProviderRequest) -> tuple[ProviderChunk, ...]:
    """Drain a provider through the protocol (statically proves structural conformance)."""
    return tuple([chunk async for chunk in provider.stream(request)])


def collect(provider: ModelProvider, request: ProviderRequest) -> tuple[ProviderChunk, ...]:
    """Synchronous convenience wrapper around :func:`drain`."""
    return asyncio.run(drain(provider, request))


async def drain_error(provider: ModelProvider, request: ProviderRequest) -> ProviderError:
    """Drain expecting exactly one :class:`ProviderError`; fail the test otherwise."""
    try:
        await drain(provider, request)
    except ProviderError as error:
        return error
    raise AssertionError("provider stream did not raise ProviderError")


def collect_error(provider: ModelProvider, request: ProviderRequest) -> ProviderError:
    """Synchronous convenience wrapper around :func:`drain_error`."""
    return asyncio.run(drain_error(provider, request))


async def drain_until_error(
    provider: ModelProvider, request: ProviderRequest
) -> tuple[tuple[ProviderChunk, ...], ProviderError]:
    """Collect the chunks before a mid-stream :class:`ProviderError` (partial-output paths)."""
    chunks: list[ProviderChunk] = []
    iterator: AsyncIterator[ProviderChunk] = provider.stream(request)
    try:
        async for chunk in iterator:
            chunks.append(chunk)
    except ProviderError as error:
        return tuple(chunks), error
    raise AssertionError("provider stream did not raise ProviderError")
