"""Typed event union emitted by the native runtime (doc 16 §2).

**Why this module is the contract** (R01): every later slice consumes these objects — the store
writes them as `events` rows, the UI bridge renders them, the conformance suite pattern-matches
them. Doc 16 §2 is authoritative and additive-only: consumers ignore unknown fields, and the set of
`type` strings is closed until a slice updates this module, the slice spec and the tests together.

Conventions frozen by R01 (see `docs/design/issues/R01-runtime-contracts.md` D2–D5):

* every event is a frozen dataclass carrying ``run_id`` + ``thread_id``;
* the discriminator is doc 16's dotted string (``run.started``, ``text.delta``, …), exposed as the
  ``EVENT_TYPE`` class constant and a read-only ``type`` property;
* there is **no** ``seq`` field: the store assigns per-thread ordering (doc 16 §2), so a runtime
  event is position-free and replayable;
* payloads are JSON-native; :func:`event_to_dict` / :func:`event_from_dict` are the single
  (de)serialisation path. An unknown ``type`` is rejected: silently treating an unknown event as a
  known one would corrupt the transcript.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Literal, cast, get_args, get_type_hints

# Provider-neutral value aliases. Adapters normalise their wire vocabulary onto these (doc 16 §4).
type ToolState = Literal["running", "ok", "error", "denied"]
type FinishReason = Literal["stop", "tool_calls", "length", "cancelled", "error"]
type Risk = Literal["low", "medium", "high"]
type RunDoneReason = Literal["stop", "max_turns", "max_tokens", "wall_clock"]

# doc 16 §4: provider errors normalise to this namespace. These are **runtime** codes, not
# `07 §1.3` WebSocket frame error codes — R01 adds no frame code (spec §7).
PROVIDER_ERROR_CODES: tuple[str, ...] = (
    "provider_auth",
    "provider_rate_limit",
    "provider_context",
    "provider_network",
    "provider_invalid",
)


class EventDecodeError(ValueError):
    """A persisted event payload could not be decoded into the union."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Usage:
    """Token accounting for one model round (doc 16 §2's ``turn.done.usage``)."""

    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int = 0
    cost_estimate: float | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RuntimeEvent:
    """Base class: every event belongs to exactly one run on exactly one thread (D2)."""

    run_id: str
    thread_id: str

    EVENT_TYPE: ClassVar[str] = "runtime.event"

    @property
    def type(self) -> str:
        """The doc 16 §2 discriminator string."""
        return self.EVENT_TYPE


# ---------------------------------------------------------------------------
# Variants, in doc 16 §2 order. One class per `type` string.
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class RunStartedEvent(RuntimeEvent):
    """``run.started``: a run begins on a thread."""

    EVENT_TYPE: ClassVar[str] = "run.started"
    bot_id: str
    provider: str
    model: str


@dataclass(frozen=True, slots=True, kw_only=True)
class TextDeltaEvent(RuntimeEvent):
    """``text.delta``: one streamed chunk of assistant text."""

    EVENT_TYPE: ClassVar[str] = "text.delta"
    delta: str


@dataclass(frozen=True, slots=True, kw_only=True)
class TextDoneEvent(RuntimeEvent):
    """``text.done``: the accumulated assistant text of the current turn."""

    EVENT_TYPE: ClassVar[str] = "text.done"
    text: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ThinkingDeltaEvent(RuntimeEvent):
    """``thinking.delta``: one streamed chunk of provider reasoning (provider-gated)."""

    EVENT_TYPE: ClassVar[str] = "thinking.delta"
    delta: str


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnStartedEvent(RuntimeEvent):
    """``turn.started``: a model round begins."""

    EVENT_TYPE: ClassVar[str] = "turn.started"
    index: int


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnDoneEvent(RuntimeEvent):
    """``turn.done``: a model round ended."""

    EVENT_TYPE: ClassVar[str] = "turn.done"
    index: int
    finish_reason: FinishReason
    usage: Usage | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolStartedEvent(RuntimeEvent):
    """``tool.started``: a tool call began."""

    EVENT_TYPE: ClassVar[str] = "tool.started"
    call_id: str
    name: str
    input: dict[str, Any]
    state: ToolState = "running"


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolUpdatedEvent(RuntimeEvent):
    """``tool.updated``: progress for a long-running tool (doc 16 §3)."""

    EVENT_TYPE: ClassVar[str] = "tool.updated"
    call_id: str
    name: str
    state: ToolState = "running"
    output: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolDoneEvent(RuntimeEvent):
    """``tool.done``: a tool call reached a terminal state.

    D04b extended this event **additively** with ``output`` (default ``""``): the executor's
    ``ToolResult.content`` — the text the model is fed back — which the frame layer puts on
    ``agent.tool.done`` so a reloaded client can render a real diff card instead of inventing a
    patch (U02 §8.3). Every pre-D04b construction and every additive-only consumer keeps working;
    the store row and the frame carry the same text.
    """

    EVENT_TYPE: ClassVar[str] = "tool.done"
    call_id: str
    name: str
    state: ToolState
    result: dict[str, Any] | None = None
    output: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class AskEvent(RuntimeEvent):
    """``ask``: an approval request; the run parks until answered (doc 16 §3, §5).

    R05 extended this event **additively** with ``approval_id`` (default ``""``): the consumer
    answers the parked ask through the approval channel, and doc 16 §2's fields stay untouched, so
    every pre-R05 construction and every additive-only consumer keeps working (R05 D9).
    """

    EVENT_TYPE: ClassVar[str] = "ask"
    call_id: str
    question: str
    tool: str
    risk: Risk
    approval_id: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageEvent(RuntimeEvent):
    """``usage``: accounting for the run so far (doc 16 §2)."""

    EVENT_TYPE: ClassVar[str] = "usage"
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int = 0
    cost_estimate: float | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class CheckpointEvent(RuntimeEvent):
    """``checkpoint``: resumable state was recorded (doc 16 §2, §6)."""

    EVENT_TYPE: ClassVar[str] = "checkpoint"
    label: str
    worktree_state: str
    commit: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class SubagentStartedEvent(RuntimeEvent):
    """``subagent.started``: a delegated child run began (M1 cap: one level, D6)."""

    EVENT_TYPE: ClassVar[str] = "subagent.started"
    child_run_id: str
    bot_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class SubagentDoneEvent(RuntimeEvent):
    """``subagent.done``: a delegated child run finished."""

    EVENT_TYPE: ClassVar[str] = "subagent.done"
    child_run_id: str
    bot_id: str
    result: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RunDoneEvent(RuntimeEvent):
    """``run.done``: terminal — the run finished normally."""

    EVENT_TYPE: ClassVar[str] = "run.done"
    reason: RunDoneReason


@dataclass(frozen=True, slots=True, kw_only=True)
class RunErrorEvent(RuntimeEvent):
    """``run.error``: terminal — the run failed (``code`` is a doc 16 §4 provider/runtime code)."""

    EVENT_TYPE: ClassVar[str] = "run.error"
    code: str
    message: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RunCancelledEvent(RuntimeEvent):
    """``run.cancelled``: terminal — the run was aborted (doc 16 §3 interrupt semantics)."""

    EVENT_TYPE: ClassVar[str] = "run.cancelled"
    reason: str


type AgentRuntimeEvent = (
    RunStartedEvent
    | TextDeltaEvent
    | TextDoneEvent
    | ThinkingDeltaEvent
    | TurnStartedEvent
    | TurnDoneEvent
    | ToolStartedEvent
    | ToolUpdatedEvent
    | ToolDoneEvent
    | AskEvent
    | UsageEvent
    | CheckpointEvent
    | SubagentStartedEvent
    | SubagentDoneEvent
    | RunDoneEvent
    | RunErrorEvent
    | RunCancelledEvent
)

# The closed registry (D3). A new variant must be added here, in the spec and in the tests at the
# same time — `tests/test_runtime_events.py::test_union_covers_every_documented_event_type` fails
# otherwise (09 §1.1: the contract is the thing, not an implementation detail).
EVENT_TYPES: dict[str, type[RuntimeEvent]] = {
    "run.started": RunStartedEvent,
    "text.delta": TextDeltaEvent,
    "text.done": TextDoneEvent,
    "thinking.delta": ThinkingDeltaEvent,
    "turn.started": TurnStartedEvent,
    "turn.done": TurnDoneEvent,
    "tool.started": ToolStartedEvent,
    "tool.updated": ToolUpdatedEvent,
    "tool.done": ToolDoneEvent,
    "ask": AskEvent,
    "usage": UsageEvent,
    "checkpoint": CheckpointEvent,
    "subagent.started": SubagentStartedEvent,
    "subagent.done": SubagentDoneEvent,
    "run.done": RunDoneEvent,
    "run.error": RunErrorEvent,
    "run.cancelled": RunCancelledEvent,
}


def event_to_dict(event: RuntimeEvent) -> dict[str, Any]:
    """Encode an event as the JSON-native mapping a store row or WS frame will carry (D4)."""
    payload: dict[str, Any] = {"type": event.EVENT_TYPE}
    payload.update(dataclasses.asdict(event))
    return payload


def _nested_dataclass(hint: Any) -> Any:
    """Return the dataclass type inside ``hint`` (bare or ``X | None``), else ``None``."""
    if isinstance(hint, type) and dataclasses.is_dataclass(hint):
        return hint
    for argument in get_args(hint):
        if isinstance(argument, type) and dataclasses.is_dataclass(argument):
            return argument
    return None


def _decode_value(value: Any, hint: Any) -> Any:
    """Decode one payload value, rebuilding nested dataclasses (only :class:`Usage` today)."""
    if not isinstance(value, Mapping):
        return value
    nested_class = _nested_dataclass(hint)
    if nested_class is None:
        return value
    constructor: Any = nested_class
    hints = get_type_hints(nested_class)
    nested = {
        field.name: _decode_value(value[field.name], hints.get(field.name))
        for field in dataclasses.fields(nested_class)
        if field.name in value
    }
    return constructor(**nested)


def event_from_dict(payload: Mapping[str, Any]) -> AgentRuntimeEvent:
    """Decode a persisted event payload back into the typed union (D4).

    Unknown extra fields are ignored (additive-only events); an unknown ``type`` or a missing
    required field is an :class:`EventDecodeError`.
    """
    kind = payload.get("type")
    if not isinstance(kind, str):
        raise EventDecodeError("event payload has no string 'type' field")
    event_class = EVENT_TYPES.get(kind)
    if event_class is None:
        raise EventDecodeError(f"unknown event type: {kind!r}")
    hints = get_type_hints(event_class)
    kwargs: dict[str, Any] = {
        field.name: _decode_value(payload[field.name], hints.get(field.name))
        for field in dataclasses.fields(event_class)
        if field.name in payload
    }
    try:
        decoded = event_class(**kwargs)
    except TypeError as exc:
        raise EventDecodeError(f"{kind}: invalid payload ({exc})") from exc
    return cast(AgentRuntimeEvent, decoded)
