"""Provider seam data (doc 16 §4): capabilities, chunks, protocol and normalised errors.

Capabilities come from provider config plus a probe result, never from a hardcoded per-bot table
(doc 16 §4). R01 froze the capability data type; R02 adds the seam the turn loop (R03) will meet:
the :class:`ModelProvider` protocol, the normalised :data:`ProviderChunk` union, the tool-call
assembler and the single normalised :class:`ProviderError`.

This module is **pure** (R02 D8): it imports no IO and no network. The one wire adapter lives in
``postel_studio.runtime.openai_chat``, which is also the only runtime file allowed to import the
HTTP stack.

Design rulings (see ``docs/design/issues/R02-provider-seam.md``):

* D1 — ``stream()`` is a sync method returning an async iterator (doc 16 §4's literal signature);
* D2 — the chunk union is closed and field names are frozen; text/thinking carry ``delta`` like
  the R01 event variants;
* D3 — exactly one :class:`FinishChunk` per well-formed stream, but :class:`UsageChunk` may come
  after it (OpenAI's trailing usage chunk);
* D4 — tool-call fragments merge by provider ``index``: arguments concatenate, id/name first-wins;
* D5 — provider failures are :class:`ProviderError` with a code from doc 16 §4's closed namespace
  and a message that is safe to log (never the API key, never the raw response body).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from typing import Literal, Protocol

from postel_studio.runtime.contract import Message, ModelRef, ToolDescriptor
from postel_studio.runtime.events import FinishReason, Usage

# doc 16 §4's closed provider-error namespace. Mirrors ``events.PROVIDER_ERROR_CODES`` field by
# field; ``test_runtime_providers.py`` asserts the equality, so a new kind must change both.
type ProviderErrorCode = Literal[
    "provider_auth",
    "provider_rate_limit",
    "provider_context",
    "provider_network",
    "provider_invalid",
]


@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderCapabilities:
    """What one provider/model pairing can do (doc 16 §4).

    ``max_context`` is the context window in tokens (``0`` means "not probed yet"); the rest are
    feature flags. The adapter must surface the probed value, not its own hopes.
    """

    tools: bool = False
    parallel_tool_calls: bool = False
    reasoning: bool = False
    images: bool = False
    max_context: int = 0
    streaming: bool = True


@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderRequest:
    """One provider-neutral model call (doc 16 §3 step 2).

    The runtime builds this from the bot config + history slice; the provider only translates it
    to its wire format. The provider must not add a Bot identity or provider-specific system text
    of its own — capabilities and prompts are the caller's data (doc 16 §4).
    """

    model: ModelRef
    system_prompt: str
    messages: tuple[Message, ...]
    tools: tuple[ToolDescriptor, ...] = ()
    #: D08 (issue #124): the selected reasoning 档位's API value, forwarded verbatim as
    #: ``reasoning_effort`` on the wire. ``None`` means "no parameter at all" — never a guessed
    #: level, because a different effort changes what the model does.
    reasoning_effort: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class TextChunk:
    """Assistant text delta (relayed as ``text.delta``)."""

    delta: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ThinkingChunk:
    """Provider reasoning delta (relayed as ``thinking.delta``; provider-gated)."""

    delta: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallChunk:
    """One tool-call fragment.

    ``index`` is the provider's per-call discriminator (parallel calls differ); ``id`` and ``name``
    may only appear on the first fragment; ``arguments_delta`` is a *fragment* of the JSON argument
    string and is concatenated by :func:`assemble_tool_calls`.
    """

    index: int
    id: str | None = None
    name: str | None = None
    arguments_delta: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageChunk:
    """Token accounting reported by the provider (may follow the finish chunk, D3)."""

    usage: Usage


@dataclass(frozen=True, slots=True, kw_only=True)
class FinishChunk:
    """The provider's end-of-stream marker, normalised onto R01's finish vocabulary (D3)."""

    reason: FinishReason


type ProviderChunk = TextChunk | ThinkingChunk | ToolCallChunk | UsageChunk | FinishChunk


@dataclass(frozen=True, slots=True, kw_only=True)
class AssembledToolCall:
    """A complete tool call rebuilt from :class:`ToolCallChunk` fragments (D4)."""

    index: int
    id: str
    name: str
    arguments: str


class ProviderError(Exception):
    """One normalised provider failure (doc 16 §4). ``message`` is safe to log and show.

    The code is a type-level field, not a prefix smuggled into the message text; the message is a
    static phrase plus at most a sanitised provider error token, never the API key and never the
    raw response body (R02 D5).
    """

    code: ProviderErrorCode
    message: str
    status_code: int | None

    def __init__(
        self, code: ProviderErrorCode, message: str, *, status_code: int | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


_FINISH_REASONS: dict[str, FinishReason] = {
    "stop": "stop",
    "length": "length",
    "tool_calls": "tool_calls",
    "function_call": "tool_calls",  # legacy OpenAI name for the same thing
}


def normalise_finish_reason(raw: str) -> FinishReason:
    """Map a wire finish reason onto R01's :data:`FinishReason` (D3).

    Unknown tokens (``content_filter`` included) become ``"error"``: the stream ended, but not in
    a way the runtime may treat as a normal stop. Never invent ``"stop"`` for an unknown value.
    """
    return _FINISH_REASONS.get(raw, "error")


@dataclass(slots=True)
class _PendingToolCall:
    """Mutable accumulator for one provider tool-call index (assembler-internal)."""

    index: int
    id: str | None = None
    name: str | None = None
    arguments: list[str] = field(default_factory=list)


def assemble_tool_calls(chunks: Iterable[ProviderChunk]) -> tuple[AssembledToolCall, ...]:
    """Rebuild complete tool calls from streamed fragments (D4).

    Arguments concatenate in stream order; ``id``/``name`` are first non-empty wins (a second,
    *different* value is a contract violation). The result is ordered by provider ``index``.
    An incomplete or contradictory call is ``provider_invalid``: inventing an id would make a
    fabricated tool result look like a real one.
    """
    pending: dict[int, _PendingToolCall] = {}
    for chunk in chunks:
        if not isinstance(chunk, ToolCallChunk):
            continue
        state = pending.get(chunk.index)
        if state is None:
            state = _PendingToolCall(index=chunk.index)
            pending[chunk.index] = state
        if chunk.id:
            if state.id is not None and state.id != chunk.id:
                raise ProviderError(
                    "provider_invalid", f"tool call {chunk.index} changed its id mid-stream"
                )
            state.id = chunk.id
        if chunk.name:
            if state.name is not None and state.name != chunk.name:
                raise ProviderError(
                    "provider_invalid", f"tool call {chunk.index} changed its name mid-stream"
                )
            state.name = chunk.name
        if chunk.arguments_delta:
            state.arguments.append(chunk.arguments_delta)

    assembled: list[AssembledToolCall] = []
    for index in sorted(pending):
        state = pending[index]
        if state.id is None:
            raise ProviderError("provider_invalid", f"tool call {index} has no call id")
        if state.name is None:
            raise ProviderError("provider_invalid", f"tool call {index} has no tool name")
        assembled.append(
            AssembledToolCall(
                index=index,
                id=state.id,
                name=state.name,
                arguments="".join(state.arguments),
            )
        )
    return tuple(assembled)


class ModelProvider(Protocol):
    """The model seam (doc 16 §4). Implementations: the fake provider and the wire adapters.

    ``capabilities`` is data resolved by the caller from provider config (R02 D6); an adapter must
    surface it unchanged rather than probing or guessing. ``stream()`` is a sync method returning
    an async iterator (D1) so building the stream cannot fail asynchronously.
    """

    @property
    def capabilities(self) -> ProviderCapabilities:
        """Capability data resolved by the caller from provider config (R02 D6)."""
        ...

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        """Stream normalised chunks for one model call; raise :class:`ProviderError` on failure."""
        ...
