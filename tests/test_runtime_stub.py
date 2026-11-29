"""R01 · the deterministic stub runtime: every variant, id propagation, abort semantics.

The stub is a real implementation of the R01 contract (not a mock): these tests drive it through
the event-iterator seam exactly as later slices will, including the asynchronous abort path. The
abort/id/union locks each have a reverse injection in ``tests/test_reverse_checks.py`` (09 §2.1).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from postel_studio.runtime import (
    EVENT_TYPES,
    PROVIDER_ERROR_CODES,
    STUB_ERROR_CODE,
    STUB_ERROR_MESSAGE,
    AgentRuntime,
    AgentRuntimeEvent,
    RunCancelledEvent,
    RunDoneEvent,
    RunErrorEvent,
    StubRuntime,
    SubagentDoneEvent,
    SubagentStartedEvent,
    event_to_dict,
)
from tests.runtime_util import abort_after, collect, collect_via, make_request


def _types(events: list[AgentRuntimeEvent]) -> set[str]:
    return {event.type for event in events}


def test_stub_emits_every_documented_variant() -> None:
    """R01-A1: across the three terminal paths the stub emits every documented variant."""

    async def scenario() -> set[str]:
        emitted: set[str] = set()

        done_events = await collect(StubRuntime(), make_request())
        assert isinstance(done_events[-1], RunDoneEvent)
        emitted.update(_types(done_events))

        error_events = await collect(StubRuntime(terminal="error"), make_request())
        assert isinstance(error_events[-1], RunErrorEvent)
        emitted.update(_types(error_events))

        cancelled_events = await abort_after(StubRuntime(), make_request(), events_before=2)
        assert isinstance(cancelled_events[-1], RunCancelledEvent)
        emitted.update(_types(cancelled_events))

        return emitted

    assert asyncio.run(scenario()) == set(EVENT_TYPES)


def test_stub_run_is_deterministic() -> None:
    """R01-A5 / D10: identical requests produce identical payloads; child ids come from run."""
    first = asyncio.run(collect(StubRuntime(), make_request()))
    second = asyncio.run(collect(StubRuntime(), make_request()))
    assert [event_to_dict(event) for event in first] == [event_to_dict(event) for event in second]
    child_ids = {
        event.child_run_id
        for event in first
        if isinstance(event, (SubagentStartedEvent, SubagentDoneEvent))
    }
    assert child_ids == {"run-1.1"}


def test_ids_are_propagated_to_every_event() -> None:
    """R01-A2: the request's run id and thread id reach every event unchanged."""
    request = make_request(run_id="run-42", thread_id="thread-7")
    events = asyncio.run(collect(StubRuntime(), request))
    assert events
    for event in events:
        assert event.run_id == "run-42"
        assert event.thread_id == "thread-7"


def test_abort_terminates_the_iteration() -> None:
    """R01-A4: abort ends the stream at an event boundary with ``run.cancelled``, then stops."""
    events = asyncio.run(abort_after(StubRuntime(), make_request(), events_before=3))
    assert len(events) == 4
    assert isinstance(events[-1], RunCancelledEvent)
    assert events[-1].reason == "aborted"
    # exactly one terminal event, and it is the last one: nothing may follow a terminal event
    terminal = [
        index
        for index, event in enumerate(events)
        if isinstance(event, (RunDoneEvent, RunErrorEvent, RunCancelledEvent))
    ]
    assert terminal == [len(events) - 1]


def test_abort_before_the_first_event_cancels_the_run() -> None:
    """D8: an abort between ``run()`` and the first ``anext()`` must not be lost."""

    async def scenario() -> list[AgentRuntimeEvent]:
        runtime = StubRuntime()
        request = make_request()
        iterator: AsyncIterator[AgentRuntimeEvent] = runtime.run(request)
        await runtime.abort(request.run_id)
        return [event async for event in iterator]

    events = asyncio.run(scenario())
    assert len(events) == 1
    assert isinstance(events[0], RunCancelledEvent)


def test_abort_of_unknown_or_finished_run_is_a_noop() -> None:
    """D8: abort is idempotent and no-op-safe; it never raises for ids it does not own."""

    async def scenario() -> None:
        runtime = StubRuntime()
        request = make_request()
        await runtime.abort("no-such-run")
        events = await collect(runtime, request)
        assert isinstance(events[-1], RunDoneEvent)
        await runtime.abort(request.run_id)
        await runtime.abort(request.run_id)

    asyncio.run(scenario())


def test_abort_is_idempotent_mid_stream() -> None:
    """D8: aborting twice mid-stream still yields exactly one terminal event."""

    async def scenario() -> list[AgentRuntimeEvent]:
        runtime = StubRuntime()
        request = make_request()
        events: list[AgentRuntimeEvent] = []
        iterator: AsyncIterator[AgentRuntimeEvent] = runtime.run(request)
        events.append(await anext(iterator))
        await runtime.abort(request.run_id)
        await runtime.abort(request.run_id)
        async for event in iterator:
            events.append(event)
        return events

    events = asyncio.run(scenario())
    assert isinstance(events[-1], RunCancelledEvent)
    assert sum(isinstance(event, RunCancelledEvent) for event in events) == 1


def test_stub_error_terminal_carries_normalised_code() -> None:
    """D5: ``run.error.code`` is a doc 16 §4 normalised code, never a made-up string."""
    events = asyncio.run(collect(StubRuntime(terminal="error"), make_request()))
    assert isinstance(events[-1], RunErrorEvent)
    assert events[-1].code == STUB_ERROR_CODE
    assert STUB_ERROR_CODE in PROVIDER_ERROR_CODES
    assert events[-1].message == STUB_ERROR_MESSAGE


def test_subagent_events_respect_the_depth_cap() -> None:
    """D6 / doc 20 U33: default cap emits one child level; cap 0 emits none; no grand-child."""
    default_events = asyncio.run(collect(StubRuntime(), make_request()))
    started = [event for event in default_events if isinstance(event, SubagentStartedEvent)]
    done = [event for event in default_events if isinstance(event, SubagentDoneEvent)]
    assert len(started) == 1
    assert len(done) == 1
    assert started[0].child_run_id == done[0].child_run_id == "run-1.1"
    assert started[0].child_run_id.count(".") == 1, "R01 never emits nested subagents"

    capped = asyncio.run(collect(StubRuntime(), make_request(max_subagent_depth=0)))
    assert not any(isinstance(event, (SubagentStartedEvent, SubagentDoneEvent)) for event in capped)

    deeper = asyncio.run(collect(StubRuntime(), make_request(max_subagent_depth=5)))
    assert len([e for e in deeper if isinstance(e, SubagentStartedEvent)]) == 1


def test_second_concurrent_run_with_the_same_id_is_rejected() -> None:
    """One run id is one live run; starting it twice is an implementation error, not a merge."""

    async def scenario() -> None:
        runtime = StubRuntime()
        request = make_request()
        iterator: AsyncIterator[AgentRuntimeEvent] = runtime.run(request)
        with pytest.raises(RuntimeError):
            runtime.run(request)
        await runtime.abort(request.run_id)
        async for _ in iterator:
            pass

    asyncio.run(scenario())


def test_stub_satisfies_the_agent_runtime_protocol() -> None:
    """R01-A1: ``StubRuntime`` is assignable to the protocol *and* works through it."""
    runtime: AgentRuntime = StubRuntime()
    events = asyncio.run(collect_via(runtime, make_request()))
    assert isinstance(events[-1], RunDoneEvent)
