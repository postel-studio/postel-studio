"""R07 · interrupt/cancel through the real turn loop (doc 16 §3, R07 A1/A2).

The loop is the shipped :class:`~postel_studio.runtime.loop.LoopRuntime`; the provider and executor
are real in-test implementations (a blocked async generator / a blocked executor), and the parked
case drives the real R05 :class:`RuleApprovalGate` + :class:`InMemoryApprovalPark` over the real R04
:class:`ToolRegistry` in a real temporary worktree. One real long-running tool test starts a
real child process with `exec.run` and aborts while it runs.

Every abort scenario asserts the same three things: exactly one terminal
(`run.cancelled("aborted")`), nothing after it, and the interrupted round/call produced no
`text.done`/`turn.done`/`tool.done`.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

import pytest

from postel_studio.runtime.approvals import (
    InMemoryApprovalPark,
    RuleApprovalGate,
    UnknownApprovalError,
)
from postel_studio.runtime.contract import ApprovalEffect, ApprovalPolicy
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    AskEvent,
    RunCancelledEvent,
    ToolDoneEvent,
    ToolStartedEvent,
)
from postel_studio.runtime.fake import (
    DEFAULT_CAPABILITIES,
    FakeProvider,
    FakeStep,
    canonical_script,
    error_script,
    parallel_tool_call_script,
    tool_call_script,
)
from postel_studio.runtime.loop import LoopRuntime, ToolCall, ToolResult
from postel_studio.runtime.providers import (
    ProviderCapabilities,
    ProviderChunk,
    ProviderRequest,
    TextChunk,
)
from postel_studio.runtime.tools import ToolRegistry, approval_path_resolver
from tests.runtime_tools_util import (
    RecordingSink,
    ScriptedProvider,
    git_worktree,
    make_tool_request,
)
from tests.runtime_util import make_request

TERMINAL_TYPES = ("run.done", "run.error", "run.cancelled")


# ---------------------------------------------------------------------------
# In-test seams: real providers/executors whose await blocks until cancelled
# ---------------------------------------------------------------------------


class BlockingFirstProvider:
    """Blocks before the first token; records whether its generator was closed (R07 D2)."""

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def __init__(self) -> None:
        self.requests = 0
        self.started = asyncio.Event()
        self.closed = False

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        self.requests += 1
        return self._block()

    async def _block(self) -> AsyncIterator[ProviderChunk]:
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.closed = True
        yield TextChunk(delta="never")  # pragma: no cover - the test aborts first


class BlockingAfterDeltaProvider:
    """Relays one text delta, then blocks mid-stream."""

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def __init__(self) -> None:
        self.requests = 0
        self.after_delta = asyncio.Event()
        self.closed = False

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        self.requests += 1
        return self._stream()

    async def _stream(self) -> AsyncIterator[ProviderChunk]:
        yield TextChunk(delta="partial answer")
        self.after_delta.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.closed = True


class AlwaysRateLimitProvider:
    """Every provider round fails with a retryable 429-shaped error (retry backoff tests)."""

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def __init__(self) -> None:
        self.requests = 0

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        self.requests += 1
        return FakeProvider(script=error_script("provider_rate_limit")).stream(request)


class AbortingSleep:
    """A backoff sleep that aborts the run instead of waiting (records the delay first)."""

    def __init__(self) -> None:
        self.delays: list[float] = []
        self.runtime: LoopRuntime | None = None

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)
        assert self.runtime is not None
        await self.runtime.abort("run-1")


class BlockingExecutor:
    """A real executor whose call blocks until cancelled; records cancellation (R07 A1)."""

    def __init__(self) -> None:
        self.calls: list[ToolCall] = []
        self.started = asyncio.Event()
        self.cancelled = False

    async def execute(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.cancelled = True
        return ToolResult(content="never returned")


class FixedGate:
    """A real gate returning one fixed effect."""

    def __init__(self, effect: ApprovalEffect) -> None:
        self.effect = effect

    async def check(self, call: ToolCall, policy: ApprovalPolicy) -> ApprovalEffect:
        return self.effect


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def single_terminal(events: list[AgentRuntimeEvent]) -> AgentRuntimeEvent:
    terminals = [event for event in events if event.type in TERMINAL_TYPES]
    assert len(terminals) == 1, [event.type for event in events]
    assert events[-1] is terminals[0], [event.type for event in events]
    return terminals[0]


async def _drain(
    iterator: AsyncIterator[AgentRuntimeEvent], events: list[AgentRuntimeEvent]
) -> None:
    async for event in iterator:
        events.append(event)


def write_script(path: str, content: str) -> tuple[FakeStep, ...]:
    return tool_call_script(
        call_id="call_1",
        name="fs.write",
        arguments=json.dumps({"path": path, "content": content}),
    )


# ---------------------------------------------------------------------------
# A1 — abort stops an in-flight provider call within the turn
# ---------------------------------------------------------------------------


def test_interrupt_ends_within_one_turn_with_one_terminal() -> None:
    """`abort()` during a blocked provider call ends the run in the turn, not after it (R07 A1)."""
    provider = BlockingFirstProvider()
    runtime = LoopRuntime(provider)
    request = make_request()

    async def scenario() -> tuple[list[AgentRuntimeEvent], float]:
        events: list[AgentRuntimeEvent] = []
        iterator = runtime.run(request)
        task = asyncio.create_task(_drain(iterator, events))
        await asyncio.wait_for(provider.started.wait(), 2.0)
        aborted_at = time.monotonic()
        await runtime.abort(request.run_id)
        await asyncio.wait_for(task, 1.0)
        return events, time.monotonic() - aborted_at

    events, elapsed = asyncio.run(scenario())
    assert elapsed < 1.0, f"abort took {elapsed:.3f}s — the in-flight call was not interrupted"
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "run.cancelled",
    ]
    terminal = single_terminal(events)
    assert isinstance(terminal, RunCancelledEvent) and terminal.reason == "aborted"
    assert provider.requests == 1, "a new provider round started after the abort"


def test_abort_before_the_first_token_cancels_the_in_flight_provider_call() -> None:
    """Aborting before any token still closes the provider generator and the round (R07 A1)."""
    provider = BlockingFirstProvider()
    runtime = LoopRuntime(provider)
    request = make_request()

    async def scenario() -> list[AgentRuntimeEvent]:
        events: list[AgentRuntimeEvent] = []
        task = asyncio.create_task(_drain(runtime.run(request), events))
        await asyncio.wait_for(provider.started.wait(), 2.0)
        await runtime.abort(request.run_id)
        await asyncio.wait_for(task, 1.0)
        return events

    events = asyncio.run(scenario())
    assert [event.type for event in events] == ["run.started", "turn.started", "run.cancelled"]
    assert "text.done" not in [event.type for event in events]
    assert provider.closed is True


def test_abort_mid_stream_stops_before_the_round_closes() -> None:
    """An abort after the first delta keeps the relayed delta but closes no round (R07 A1)."""
    provider = BlockingAfterDeltaProvider()
    runtime = LoopRuntime(provider)
    request = make_request()

    async def scenario() -> list[AgentRuntimeEvent]:
        events: list[AgentRuntimeEvent] = []
        task = asyncio.create_task(_drain(runtime.run(request), events))
        await asyncio.wait_for(provider.after_delta.wait(), 2.0)
        await runtime.abort(request.run_id)
        await asyncio.wait_for(task, 1.0)
        return events

    events = asyncio.run(scenario())
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "text.delta",
        "run.cancelled",
    ]
    assert "text.done" not in [event.type for event in events]
    assert "turn.done" not in [event.type for event in events]
    assert provider.closed is True


def test_abort_cancels_the_provider_generator() -> None:
    """Cancelling the in-flight `anext` task closes the provider async generator (R07 D2)."""
    provider = BlockingFirstProvider()
    runtime = LoopRuntime(provider)
    request = make_request()

    async def scenario() -> None:
        task = asyncio.create_task(_drain(runtime.run(request), []))
        await asyncio.wait_for(provider.started.wait(), 2.0)
        await runtime.abort(request.run_id)
        await asyncio.wait_for(task, 1.0)

    asyncio.run(scenario())
    assert provider.closed is True


# ---------------------------------------------------------------------------
# A1 — abort during a tool call and during the retry backoff
# ---------------------------------------------------------------------------


def test_abort_during_tool_execution_cancels_the_tool_call() -> None:
    """An in-flight tool is cancelled: no tool.done, no fed-back result, no second round."""
    provider = ScriptedProvider([tool_call_script(), canonical_script()])
    executor = BlockingExecutor()
    runtime = LoopRuntime(provider, executor=executor, gate=FixedGate("always_allow"))
    request = make_request()

    async def scenario() -> list[AgentRuntimeEvent]:
        events: list[AgentRuntimeEvent] = []
        task = asyncio.create_task(_drain(runtime.run(request), events))
        await asyncio.wait_for(executor.started.wait(), 2.0)
        await runtime.abort(request.run_id)
        await asyncio.wait_for(task, 1.0)
        return events

    events = asyncio.run(scenario())
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "text.done",
        "turn.done",
        "tool.started",
        "run.cancelled",
    ]
    assert len(executor.calls) == 1
    assert executor.cancelled is True
    assert [event for event in events if isinstance(event, ToolDoneEvent)] == []
    assert len(provider.requests) == 1, "the tool result was fed back and a new round started"


def test_abort_during_the_retry_backoff_ends_the_run() -> None:
    """Aborting while the loop waits between attempts ends the run, not the retry (R07 A1/A3)."""
    provider = AlwaysRateLimitProvider()
    sleep = AbortingSleep()
    runtime = LoopRuntime(provider, sleep=sleep, rand=lambda: 0.0)
    sleep.runtime = runtime
    request = make_request()

    async def collect() -> list[AgentRuntimeEvent]:
        return [event async for event in runtime.run(request)]

    events = asyncio.run(asyncio.wait_for(collect(), 2.0))
    assert [event.type for event in events] == ["run.started", "turn.started", "run.cancelled"]
    assert sleep.delays == [0.5]
    assert provider.requests == 1
    terminal = single_terminal(events)
    assert isinstance(terminal, RunCancelledEvent) and terminal.reason == "aborted"


# ---------------------------------------------------------------------------
# A2 — a parked ask cannot outlive its run (real R05 gate/park + real R04 registry)
# ---------------------------------------------------------------------------


def test_abort_while_parked_closes_the_ask(tmp_path: Path) -> None:
    """Aborting a parked run ends it and leaves no answerable ask behind (R07 A2)."""
    root = git_worktree(tmp_path).resolve()
    sink = RecordingSink()
    registry = ToolRegistry(root, audit=sink, max_output_bytes=4096)
    provider = ScriptedProvider([write_script("parked.txt", "never\n"), canonical_script()])
    park = InMemoryApprovalPark()
    gate = RuleApprovalGate(resolver=approval_path_resolver(root))
    request = replace(make_tool_request(root, registry), approval_policy=ApprovalPolicy(mode="ask"))
    runtime = LoopRuntime(provider, executor=registry, gate=gate, park=park)
    seen_confirmation: list[str] = []

    async def scenario() -> list[AgentRuntimeEvent]:
        events: list[AgentRuntimeEvent] = []
        async for event in runtime.run(request):
            events.append(event)
            if isinstance(event, AskEvent):
                # Nothing was written before the decision; abort instead of answering.
                assert not (root / "parked.txt").exists()
                seen_confirmation.append(event.type)
                await runtime.abort(request.run_id)
        return events

    events = asyncio.run(scenario())
    terminal = single_terminal(events)
    assert isinstance(terminal, RunCancelledEvent) and terminal.reason == "aborted"
    assert seen_confirmation == ["ask"]
    assert [event for event in events if isinstance(event, ToolStartedEvent)] == []
    assert sink.entries == []
    assert not (root / "parked.txt").exists()
    # R05 D6 / R07 A2: no answerable ask outlives the run.
    assert park.pending_ids == ()
    with pytest.raises(UnknownApprovalError):
        asyncio.run(park.decide(request.run_id, "call_1", allow=True))


# ---------------------------------------------------------------------------
# A7 — a real long-running tool process is interrupted within the turn
# ---------------------------------------------------------------------------


def test_abort_during_a_real_exec_run_process(tmp_path: Path) -> None:
    """`exec.run` starts a real child process; abort ends the run without waiting for it (R07 A7).

    The loop-side cancellation is what is proven here. The child itself is owned by R04's process
    shell and keeps running to its own timeout (named gap, spec §7), which is why the assertion is
    "the run ended promptly with no tool.done", not "the process died".
    """
    root = git_worktree(tmp_path).resolve()
    sink = RecordingSink()
    registry = ToolRegistry(root, audit=sink, max_output_bytes=4096)
    argv = [sys.executable, "-c", "import time; time.sleep(0.6)"]
    provider = ScriptedProvider(
        [
            tool_call_script(name="exec.run", arguments=json.dumps({"argv": argv})),
            canonical_script(),
        ]
    )
    request = make_tool_request(root, registry)
    runtime = LoopRuntime(provider, executor=registry, gate=FixedGate("always_allow"))

    async def scenario() -> tuple[list[AgentRuntimeEvent], float]:
        events: list[AgentRuntimeEvent] = []
        iterator = runtime.run(request)
        aborted_at = 0.0
        async for event in iterator:
            events.append(event)
            if event.type == "tool.started":
                aborted_at = time.monotonic()
                await runtime.abort(request.run_id)
        return events, time.monotonic() - aborted_at

    events, elapsed = asyncio.run(scenario())
    terminal = single_terminal(events)
    assert isinstance(terminal, RunCancelledEvent) and terminal.reason == "aborted"
    assert elapsed < 0.4, f"abort waited {elapsed:.3f}s for the child process"
    assert [event for event in events if isinstance(event, ToolDoneEvent)] == []
    assert len(provider.requests) == 1
    # The interrupted call never reached the registry's audit write (named gap, spec §7).
    assert sink.entries == []


class ReturningExecutor:
    """A real executor that returns immediately and records the calls (non-blocking paths)."""

    def __init__(self) -> None:
        self.calls: list[ToolCall] = []

    async def execute(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        return ToolResult(content="file body", state="ok", result={"bytes": 9})


def test_abort_after_a_tool_call_stops_before_the_next_round() -> None:
    """Abort after `tool.done` stops at the top of the next round, not on a new model call."""
    provider = ScriptedProvider([tool_call_script(), canonical_script()])
    executor = ReturningExecutor()
    runtime = LoopRuntime(provider, executor=executor, gate=FixedGate("always_allow"))
    request = make_request()

    async def scenario() -> list[AgentRuntimeEvent]:
        events: list[AgentRuntimeEvent] = []
        async for event in runtime.run(request):
            events.append(event)
            if event.type == "tool.done":
                await runtime.abort(request.run_id)
        return events

    events = asyncio.run(scenario())
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "text.done",
        "turn.done",
        "tool.started",
        "tool.done",
        "run.cancelled",
    ]
    assert len(executor.calls) == 1
    assert len(provider.requests) == 1, "a new model round started after the abort"


def test_abort_between_parallel_calls_does_not_start_the_rest() -> None:
    """Abort after the first of two parallel calls must not start the second (R07 A1)."""
    script = parallel_tool_call_script(
        (("call_1", "fs.read", '{"path": "a.txt"}'), ("call_2", "fs.read", '{"path": "b.txt"}'))
    )
    provider = ScriptedProvider([script, canonical_script()])
    executor = ReturningExecutor()
    runtime = LoopRuntime(provider, executor=executor, gate=FixedGate("always_allow"))
    request = make_request()

    async def scenario() -> list[AgentRuntimeEvent]:
        events: list[AgentRuntimeEvent] = []
        async for event in runtime.run(request):
            events.append(event)
            if event.type == "tool.done":
                await runtime.abort(request.run_id)
        return events

    events = asyncio.run(scenario())
    tool_events = [event.type for event in events if event.type in ("tool.started", "tool.done")]
    assert tool_events == ["tool.started", "tool.done"], tool_events
    assert len(executor.calls) == 1
    assert isinstance(single_terminal(events), RunCancelledEvent)
