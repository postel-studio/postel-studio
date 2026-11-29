"""R01 · the typed event union (doc 16 §2) and its JSON codec.

These tests are the mechanical version of the contract: the union is a **closed registry** of the
documented ``type`` strings, every variant is a typed object carrying run/thread ids, and the codec
is additive-only (unknown fields ignored, unknown ``type`` rejected). ``mypy --strict`` covers the
static half of "type-checked" here: :func:`typing.assert_type` narrows the variant and the codec
returns :data:`AgentRuntimeEvent`, not ``dict[str, Any]``.
"""

from __future__ import annotations

import json
from typing import Any, assert_type

import pytest

from postel_studio.runtime import (
    EVENT_TYPES,
    AgentRuntimeEvent,
    AskEvent,
    CheckpointEvent,
    EventDecodeError,
    RunCancelledEvent,
    RunDoneEvent,
    RunErrorEvent,
    RunStartedEvent,
    SubagentDoneEvent,
    SubagentStartedEvent,
    TextDeltaEvent,
    TextDoneEvent,
    ThinkingDeltaEvent,
    ToolDoneEvent,
    ToolStartedEvent,
    ToolUpdatedEvent,
    TurnDoneEvent,
    TurnStartedEvent,
    Usage,
    UsageEvent,
    event_from_dict,
    event_to_dict,
)

RUN_ID = "run-1"
THREAD_ID = "thread-1"

# The doc 16 §2 table, transcribed once. If the doc grows a variant, this set and `EVENT_TYPES`
# must grow together or `test_union_covers_every_documented_event_type` fails (R01 D3).
DOCUMENTED_EVENT_TYPES = frozenset(
    {
        "run.started",
        "text.delta",
        "text.done",
        "thinking.delta",
        "turn.started",
        "turn.done",
        "tool.started",
        "tool.updated",
        "tool.done",
        "ask",
        "usage",
        "checkpoint",
        "subagent.started",
        "subagent.done",
        "run.done",
        "run.error",
        "run.cancelled",
    }
)


def _samples() -> list[AgentRuntimeEvent]:
    """One instance per documented variant, with the same run/thread ids."""
    ids: dict[str, Any] = {"run_id": RUN_ID, "thread_id": THREAD_ID}
    return [
        RunStartedEvent(**ids, bot_id="bot-1", provider="openai_chat", model="stub-model"),
        TextDeltaEvent(**ids, delta="hello "),
        TextDoneEvent(**ids, text="hello world"),
        ThinkingDeltaEvent(**ids, delta="thinking"),
        TurnStartedEvent(**ids, index=0),
        TurnDoneEvent(
            **ids,
            index=0,
            finish_reason="stop",
            usage=Usage(prompt_tokens=42, completion_tokens=7, cached_tokens=0, cost_estimate=0.5),
        ),
        ToolStartedEvent(**ids, call_id="call-1", name="fs.read", input={"path": "README.md"}),
        ToolUpdatedEvent(**ids, call_id="call-1", name="fs.read", state="running", output=""),
        ToolDoneEvent(**ids, call_id="call-1", name="fs.read", state="ok", result={"bytes": 12}),
        AskEvent(
            **ids,
            call_id="call-2",
            question="Allow fs.write on README.md?",
            tool="fs.write",
            risk="medium",
        ),
        UsageEvent(**ids, prompt_tokens=42, completion_tokens=7, cached_tokens=0),
        CheckpointEvent(**ids, label="turn-0", worktree_state="clean", commit=None),
        SubagentStartedEvent(**ids, child_run_id="run-1.1", bot_id="helper"),
        SubagentDoneEvent(**ids, child_run_id="run-1.1", bot_id="helper", result="done"),
        RunDoneEvent(**ids, reason="stop"),
        RunErrorEvent(**ids, code="provider_invalid", message="stub failure"),
        RunCancelledEvent(**ids, reason="aborted"),
    ]


def _round_trip_cases() -> list[AgentRuntimeEvent]:
    """Union samples plus the optional-field edges (nested usage absent, tool result absent)."""
    ids: dict[str, Any] = {"run_id": RUN_ID, "thread_id": THREAD_ID}
    return [
        *_samples(),
        TurnDoneEvent(**ids, index=1, finish_reason="tool_calls", usage=None),
        ToolDoneEvent(**ids, call_id="call-9", name="fs.write", state="denied", result=None),
    ]


def test_union_covers_every_documented_event_type() -> None:
    """The registry is exactly doc 16 §2's set, and every member is exercised by a sample."""
    assert set(EVENT_TYPES) == DOCUMENTED_EVENT_TYPES
    samples = _samples()
    assert {event.type for event in samples} == DOCUMENTED_EVENT_TYPES
    for event in samples:
        assert event.type == type(event).EVENT_TYPE
        assert isinstance(event, EVENT_TYPES[event.type])


def test_every_variant_carries_run_and_thread_ids() -> None:
    """R01-A2: the ids are part of the base contract, not per-variant improvisation."""
    for event in _samples():
        assert event.run_id == RUN_ID
        assert event.thread_id == THREAD_ID


def test_variant_types_narrow_the_union() -> None:
    """The union is usable with ``isinstance`` narrowing — no ``getattr`` fallbacks downstream."""
    event: AgentRuntimeEvent = _samples()[0]
    if not isinstance(event, RunStartedEvent):
        pytest.fail(f"expected the first sample to be run.started, got {event.type!r}")
    assert assert_type(event.model, str) == "stub-model"
    assert assert_type(event.bot_id, str) == "bot-1"


@pytest.mark.parametrize("event", _round_trip_cases(), ids=lambda item: item.type)
def test_payload_round_trips_through_the_codec(event: AgentRuntimeEvent) -> None:
    """R01-A3: ``dict`` → event → ``dict`` is lossless, including frozen equality."""
    payload = event_to_dict(event)
    assert payload["type"] == event.type
    assert event_from_dict(payload) == event


@pytest.mark.parametrize("event", _round_trip_cases(), ids=lambda item: item.type)
def test_payload_is_json_serialisable(event: AgentRuntimeEvent) -> None:
    """R01-A3: the payload a store row / WS frame carries must survive ``json.dumps``."""
    assert json.loads(json.dumps(event_to_dict(event))) == event_to_dict(event)


def test_unknown_event_type_is_rejected() -> None:
    """An unknown ``type`` must not be silently coerced into a known event (D4)."""
    with pytest.raises(EventDecodeError):
        event_from_dict({"type": "run.pretty_please", "run_id": RUN_ID, "thread_id": THREAD_ID})
    with pytest.raises(EventDecodeError):
        event_from_dict({"type": 42, "run_id": RUN_ID, "thread_id": THREAD_ID})


def test_unknown_fields_are_ignored_so_the_union_can_grow() -> None:
    """D4 / doc 16 §2: additive-only events — a newer producer's extra fields are tolerated."""
    payload = event_to_dict(TextDeltaEvent(run_id=RUN_ID, thread_id=THREAD_ID, delta="hi"))
    payload["future_field"] = {"nested": [1, 2, 3]}
    assert event_from_dict(payload) == TextDeltaEvent(
        run_id=RUN_ID, thread_id=THREAD_ID, delta="hi"
    )


def test_missing_required_field_is_rejected() -> None:
    """A truncated payload is a decode error, not an event with a missing thread id."""
    with pytest.raises(EventDecodeError):
        event_from_dict({"type": "text.delta", "run_id": RUN_ID})
