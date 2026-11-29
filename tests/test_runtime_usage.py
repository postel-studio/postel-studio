"""R07 · usage accounting through the real turn loop (doc 16 §2/§6, R07 A5).

The loop must account every completed model round exactly once — prompt/completion/cached tokens
plus a cost estimate from the injected :class:`~postel_studio.runtime.registry.ModelCost` — report
the cumulative run total on ``usage``, the round's own accounting on ``turn.done``, and never lose
(or double count) accounting on a retry, an error or an interrupt.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import pytest

from postel_studio.runtime.contract import RunRequest
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    RunDoneEvent,
    RunErrorEvent,
    ToolDoneEvent,
    Usage,
)
from postel_studio.runtime.fake import (
    DEFAULT_CAPABILITIES,
    FakeProvider,
    FakeStep,
    canonical_script,
    error_script,
    tool_call_script,
)
from postel_studio.runtime.loop import LoopRuntime, ToolCall, ToolResult
from postel_studio.runtime.providers import (
    FinishChunk,
    ProviderCapabilities,
    ProviderChunk,
    ProviderRequest,
    TextChunk,
    UsageChunk,
)
from postel_studio.runtime.registry import ModelCost
from tests.runtime_tools_util import ScriptedProvider
from tests.runtime_util import make_request

TERMINAL_TYPES = ("run.done", "run.error", "run.cancelled")


# ---------------------------------------------------------------------------
# In-test seams
# ---------------------------------------------------------------------------


class RecordingExecutor:
    """A real executor that returns one scripted result and records the calls."""

    def __init__(self) -> None:
        self.calls: list[ToolCall] = []

    async def execute(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        return ToolResult(content="file body", state="ok", result={"bytes": 9})


class FixedGate:
    """A real gate returning one fixed effect."""

    def __init__(self, effect: str) -> None:
        self.effect = effect

    async def check(self, call: ToolCall, policy: Any) -> str:
        return self.effect


class BlockingAfterRoundsProvider:
    """Serves the given scripts, then blocks forever — the consumer aborts mid-round (R07 D1)."""

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def __init__(self, scripts: list[tuple[FakeStep, ...]]) -> None:
        self._scripts = scripts
        self.requests = 0
        self.blocked = asyncio.Event()

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        self.requests += 1
        if self.requests <= len(self._scripts):
            return FakeProvider(script=self._scripts[self.requests - 1]).stream(request)
        return self._block()

    async def _block(self) -> AsyncIterator[ProviderChunk]:
        self.blocked.set()
        await asyncio.Event().wait()  # the test aborts while this is pending
        yield FinishChunk(reason="stop")  # pragma: no cover - never reached


def usage_round(prompt: int, completion: int, *, cached: int = 0) -> tuple[FakeStep, ...]:
    """A completed round that reports usage and stops."""
    return (
        UsageChunk(
            usage=Usage(prompt_tokens=prompt, completion_tokens=completion, cached_tokens=cached)
        ),
        FinishChunk(reason="stop"),
    )


def tool_usage_round(prompt: int, completion: int) -> tuple[FakeStep, ...]:
    """A completed round that asks for a tool and reports usage."""
    return (
        *tool_call_script(),
        UsageChunk(usage=Usage(prompt_tokens=prompt, completion_tokens=completion)),
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def usage_request() -> RunRequest:
    """A request whose token limit does not fire across the multi-round accounting scenarios."""
    base = make_request()
    return replace(base, limits=replace(base.limits, max_tokens=10_000))


def run(runtime: LoopRuntime, request: RunRequest) -> list[AgentRuntimeEvent]:
    async def collect() -> list[AgentRuntimeEvent]:
        return [event async for event in runtime.run(request)]

    return asyncio.run(collect())


def single_terminal(events: list[AgentRuntimeEvent]) -> AgentRuntimeEvent:
    terminals = [event for event in events if event.type in TERMINAL_TYPES]
    assert len(terminals) == 1, [event.type for event in events]
    assert events[-1] is terminals[0], [event.type for event in events]
    return terminals[0]


def usage_events(events: list[AgentRuntimeEvent]) -> list[Any]:
    return [event for event in events if event.type == "usage"]


def turn_usage(events: list[AgentRuntimeEvent]) -> list[Usage | None]:
    return [event.usage for event in events if event.type == "turn.done"]  # type: ignore[union-attr]


def runtime_with(
    provider: Any, *, cost: ModelCost | None = None, executor: Any = None, gate: Any = None
) -> LoopRuntime:
    return LoopRuntime(
        provider,
        executor=executor,
        gate=gate,
        sleep=_no_sleep,
        rand=lambda: 0.0,
        cost=cost,
    )


async def _no_sleep(delay: float) -> None:
    return None


# ---------------------------------------------------------------------------
# A5 — per-round accounting, cumulative usage, cost estimate
# ---------------------------------------------------------------------------


def test_usage_is_cumulative_and_turn_done_carries_the_round() -> None:
    """`usage` is the run total; `turn.done.usage` is exactly the round's own accounting."""
    second_round: tuple[FakeStep, ...] = (
        UsageChunk(usage=Usage(prompt_tokens=20, completion_tokens=5)),
        TextChunk(delta="done"),
        FinishChunk(reason="stop"),
    )
    provider = ScriptedProvider([tool_usage_round(10, 2), second_round])
    runtime = runtime_with(provider, executor=RecordingExecutor(), gate=FixedGate("always_allow"))
    events = run(runtime, usage_request())

    assert [(event.prompt_tokens, event.completion_tokens) for event in usage_events(events)] == [
        (10, 2),
        (30, 7),
    ]
    assert turn_usage(events) == [
        Usage(prompt_tokens=10, completion_tokens=2),
        Usage(prompt_tokens=20, completion_tokens=5),
    ]
    assert isinstance(single_terminal(events), RunDoneEvent)


def test_cost_estimate_is_computed_from_the_injected_model_cost() -> None:
    """Cost = input/output prices per million, carried on both `turn.done` and `usage` (R07 D8)."""
    provider = ScriptedProvider([usage_round(1000, 500)])
    cost = ModelCost(input_per_million=3.0, output_per_million=15.0)
    events = run(runtime_with(provider, cost=cost), usage_request())

    expected = 1000 * 3.0 / 1_000_000 + 500 * 15.0 / 1_000_000
    usage = usage_events(events)[0]
    assert usage.cost_estimate == pytest.approx(expected)
    assert turn_usage(events)[0] is not None
    assert turn_usage(events)[0].cost_estimate == pytest.approx(expected)  # type: ignore[union-attr]


def test_cached_tokens_use_the_cached_price() -> None:
    """Cached prompt tokens are billed at the cached price, not the input price (R07 D8)."""
    provider = ScriptedProvider([usage_round(1000, 0, cached=400)])
    cost = ModelCost(input_per_million=3.0, output_per_million=15.0, cached_input_per_million=1.0)
    events = run(runtime_with(provider, cost=cost), usage_request())

    expected = (600 * 3.0 + 400 * 1.0) / 1_000_000
    assert usage_events(events)[0].cached_tokens == 400
    assert usage_events(events)[0].cost_estimate == pytest.approx(expected)


def test_cached_input_falls_back_to_the_input_price() -> None:
    """No cached price configured → cached tokens are billed at the input price."""
    provider = ScriptedProvider([usage_round(1000, 0, cached=1000)])
    cost = ModelCost(input_per_million=3.0, output_per_million=15.0)
    events = run(runtime_with(provider, cost=cost), usage_request())

    assert usage_events(events)[0].cost_estimate == pytest.approx(1000 * 3.0 / 1_000_000)


def test_cost_is_cumulative_across_rounds() -> None:
    """The run total adds each completed round's estimate; `turn.done` keeps the round's own."""
    provider = ScriptedProvider([tool_usage_round(1000, 0), usage_round(0, 1000)])
    cost = ModelCost(input_per_million=3.0, output_per_million=15.0)
    events = run(
        runtime_with(
            provider, cost=cost, executor=RecordingExecutor(), gate=FixedGate("always_allow")
        ),
        usage_request(),
    )

    totals = [event.cost_estimate for event in usage_events(events)]
    assert totals[0] == pytest.approx(0.003)
    assert totals[1] == pytest.approx(0.018)
    assert turn_usage(events)[0].cost_estimate == pytest.approx(0.003)  # type: ignore[union-attr]
    assert turn_usage(events)[1].cost_estimate == pytest.approx(0.015)  # type: ignore[union-attr]


def test_no_cost_configured_means_no_cost_estimate() -> None:
    """Without an injected price the loop never invents one (R03 behaviour preserved)."""
    events = run(runtime_with(ScriptedProvider([usage_round(10, 2)])), usage_request())
    assert usage_events(events)[0].cost_estimate is None
    assert turn_usage(events)[0] == Usage(prompt_tokens=10, completion_tokens=2)


def test_provider_without_usage_keeps_zero_accounting() -> None:
    """A provider that reports no usage produces no `usage` event and `None` on `turn.done`."""
    provider = ScriptedProvider([(TextChunk(delta="no usage"), FinishChunk(reason="stop"))])
    events = run(runtime_with(provider), usage_request())
    assert usage_events(events) == []
    assert turn_usage(events) == [None]


# ---------------------------------------------------------------------------
# A5 — accounting survives error and interrupt terminals
# ---------------------------------------------------------------------------


def test_error_terminal_reports_accrued_usage() -> None:
    """A run that fails after a completed round ends with a final cumulative usage snapshot."""
    provider = ScriptedProvider([tool_usage_round(10, 2), error_script("provider_rate_limit")])
    executor = RecordingExecutor()
    events = run(
        runtime_with(provider, executor=executor, gate=FixedGate("always_allow")), usage_request()
    )

    terminal = single_terminal(events)
    assert isinstance(terminal, RunErrorEvent)
    assert events[-2].type == "usage"
    assert (events[-2].prompt_tokens, events[-2].completion_tokens) == (10, 2)  # type: ignore[union-attr]
    assert [(event.prompt_tokens, event.completion_tokens) for event in usage_events(events)] == [
        (10, 2),
        (10, 2),
    ]
    assert isinstance(executor.calls[0].name, str)


def test_interrupt_terminal_reports_accrued_usage() -> None:
    """An abort mid-round ends with a final cumulative usage snapshot, then `run.cancelled`."""
    provider = BlockingAfterRoundsProvider([tool_usage_round(10, 2)])
    executor = RecordingExecutor()
    runtime = runtime_with(provider, executor=executor, gate=FixedGate("always_allow"))
    request = usage_request()

    async def scenario() -> list[AgentRuntimeEvent]:
        events: list[AgentRuntimeEvent] = []
        iterator = runtime.run(request)
        task = asyncio.create_task(_drain(iterator, events))
        await asyncio.wait_for(provider.blocked.wait(), 2.0)
        await runtime.abort(request.run_id)
        await asyncio.wait_for(task, 2.0)
        return events

    events = asyncio.run(scenario())
    terminal = single_terminal(events)
    assert terminal.type == "run.cancelled"
    assert events[-2].type == "usage"
    assert (events[-2].prompt_tokens, events[-2].completion_tokens) == (10, 2)  # type: ignore[union-attr]
    # The interrupted second round closed nothing: only the first round has a turn.done.
    assert [event.type for event in events].count("turn.done") == 1


async def _drain(
    iterator: AsyncIterator[AgentRuntimeEvent], events: list[AgentRuntimeEvent]
) -> None:
    async for event in iterator:
        events.append(event)


def test_usage_event_is_not_double_counted_across_rounds() -> None:
    """Each completed round contributes exactly once — no doubled totals on the second event."""
    provider = ScriptedProvider([tool_usage_round(1000, 100), usage_round(1000, 100)])
    cost = ModelCost(input_per_million=3.0, output_per_million=15.0)
    events = run(
        runtime_with(
            provider, cost=cost, executor=RecordingExecutor(), gate=FixedGate("always_allow")
        ),
        usage_request(),
    )

    first, second = usage_events(events)
    assert (second.prompt_tokens, second.completion_tokens) == (2000, 200)
    assert second.cost_estimate == pytest.approx(2 * first.cost_estimate)


def test_a_tool_done_still_answers_every_started_call() -> None:
    """Sanity: the usage work did not disturb the tool event pairing of a normal tool round."""
    from postel_studio.runtime.events import ToolStartedEvent

    provider = ScriptedProvider([tool_call_script(), canonical_script()])
    events = run(
        runtime_with(provider, executor=RecordingExecutor(), gate=FixedGate("always_allow")),
        usage_request(),
    )
    started = [event for event in events if isinstance(event, ToolStartedEvent)]
    done = [event for event in events if isinstance(event, ToolDoneEvent)]
    assert len(started) == len(done) == 1


class SeamViolatingAfterRoundProvider:
    """Serves one scripted round, then raises a non-``ProviderError`` (R03 D7 seam violation)."""

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def __init__(self, scripts: list[tuple[FakeStep, ...]]) -> None:
        self._scripts = scripts
        self.requests = 0

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        self.requests += 1
        if self.requests <= len(self._scripts):
            return FakeProvider(script=self._scripts[self.requests - 1]).stream(request)
        raise RuntimeError("this provider never agreed to the ModelProvider contract")


def _assert_snapshot_before_terminal(
    events: list[AgentRuntimeEvent], *, prompt: int, completion: int
) -> None:
    assert events[-2].type == "usage", [event.type for event in events]
    assert (events[-2].prompt_tokens, events[-2].completion_tokens) == (prompt, completion)  # type: ignore[union-attr]


def test_error_finish_after_a_completed_round_reports_accrued_usage() -> None:
    """A provider-reported ``error`` finish still reports accrued usage before the terminal."""
    provider = ScriptedProvider([tool_usage_round(100, 10), (FinishChunk(reason="error"),)])
    events = run(
        runtime_with(provider, executor=RecordingExecutor(), gate=FixedGate("always_allow")),
        usage_request(),
    )

    terminal = single_terminal(events)
    assert isinstance(terminal, RunErrorEvent) and terminal.code == "provider_invalid"
    _assert_snapshot_before_terminal(events, prompt=100, completion=10)


def test_tool_calls_without_calls_reports_accrued_usage() -> None:
    """A ``tool_calls`` finish with no assembled call is an error, with the usage snapshot kept."""
    provider = ScriptedProvider([tool_usage_round(100, 10), (FinishChunk(reason="tool_calls"),)])
    events = run(
        runtime_with(provider, executor=RecordingExecutor(), gate=FixedGate("always_allow")),
        usage_request(),
    )

    terminal = single_terminal(events)
    assert isinstance(terminal, RunErrorEvent) and terminal.code == "provider_invalid"
    _assert_snapshot_before_terminal(events, prompt=100, completion=10)


def test_provider_seam_violation_reports_accrued_usage() -> None:
    """A seam-violating provider (non-``ProviderError``) still reports accrued usage first."""
    provider = SeamViolatingAfterRoundProvider([tool_usage_round(100, 10)])
    events = run(
        runtime_with(provider, executor=RecordingExecutor(), gate=FixedGate("always_allow")),
        usage_request(),
    )

    terminal = single_terminal(events)
    assert isinstance(terminal, RunErrorEvent) and terminal.code == "provider_invalid"
    _assert_snapshot_before_terminal(events, prompt=100, completion=10)
    assert provider.requests == 2
