"""R09 · runtime conformance — one shared fake provider, one case table, one report.

**What this module is for.** The per-slice suites (R01–R08) each prove their own slice in
isolation. This module proves the *cross-cutting* runtime contract they all assume: the event
order, "exactly one terminal", approval exactly-once, cancellation within a turn, usage summed
once, and failure normalisation — driven through **one** shared, parameterised provider so a case
cannot quietly use a different chunk vocabulary from its neighbours.

**How to read it.** The file has four parts, in order:

1. the shared instrumentation — :class:`ConformanceProvider` (a ``FakeProvider`` script per round,
   with request recording and hold points), :class:`RecordingExecutor` (proves "the body ran
   exactly N times" instead of "an event fired"), :class:`RunDriver` (drives a run while the
   consumer answers a parked ask or aborts), and :func:`build_harness`;
2. the named checks — one function per contract statement, grouped by family;
3. :data:`CASES` — the finite case table (name / family / invariant / contract reference); this is
   the specification of the report;
4. the pytest entry points — one runner call, the verdict/report assertions, and the report line
   print, so a CI log reads as a checklist.

**What "conformance" means here** (the full argument lives in
`docs/design/issues/R09-runtime-conformance.md`): a case names the doc/slice ruling it pins, not an
implementation detail. A defect found by the suite is *declared* as an expected-failure case with a
written finding, never silently fixed here: this slice is test-only. An expected failure that starts
passing is itself a failure ("the finding is stale"), which the runner enforces.

The design mirrors D06's protocol suite (`tests/protocol_cases.py` + the runner) deliberately: D06
is the only dedicated conformance runner the tree had, and R09 is the runtime half of that idea.
"""

from __future__ import annotations

import asyncio
import json
import warnings
from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Final

import pytest

from postel_studio.runtime.approvals import (
    InMemoryApprovalPark,
    RuleApprovalGate,
    UnknownApprovalError,
    approval_id_for,
)
from postel_studio.runtime.compaction import (
    SUMMARY_PREFIX,
    HeuristicTokenEstimator,
    compact,
)
from postel_studio.runtime.contract import (
    ApprovalPolicy,
    Limits,
    Message,
    ModelRef,
    RunRequest,
    ToolCallRef,
    ToolDescriptor,
    WorkspaceRef,
)
from postel_studio.runtime.events import (
    EVENT_TYPES,
    PROVIDER_ERROR_CODES,
    AgentRuntimeEvent,
    AskEvent,
    Risk,
    RunCancelledEvent,
    RunDoneEvent,
    RunErrorEvent,
    RunStartedEvent,
    RuntimeEvent,
    TextDeltaEvent,
    TextDoneEvent,
    ThinkingDeltaEvent,
    ToolDoneEvent,
    ToolStartedEvent,
    TurnDoneEvent,
    TurnStartedEvent,
    Usage,
    UsageEvent,
)
from postel_studio.runtime.fake import (
    FAKE_ERROR_MESSAGE,
    FakeProvider,
    FakeStep,
    canonical_script,
    error_script,
    parallel_tool_call_script,
    partial_then_error_script,
    tool_call_script,
)
from postel_studio.runtime.loop import (
    FAILED_MESSAGE,
    INVALID_ARGUMENTS_MESSAGE,
    LoopRuntime,
    ToolCall,
    ToolOutcome,
    ToolResult,
)
from postel_studio.runtime.providers import (
    FinishChunk,
    ProviderCapabilities,
    ProviderChunk,
    ProviderErrorCode,
    ProviderRequest,
    TextChunk,
    ThinkingChunk,
    UsageChunk,
)
from postel_studio.runtime.registry import ModelCost
from postel_studio.runtime.retry import RetryPolicy
from postel_studio.runtime.store import StoredMessage
from tests.session_util import stored_message

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

RUN_ID: Final = "run-r09"
THREAD_ID: Final = "thread-r09"
BOT_ID: Final = "bot-r09"

TERMINAL_TYPES: Final[frozenset[str]] = frozenset({"run.done", "run.error", "run.cancelled"})
RETRYABLE_CODES: Final[frozenset[str]] = frozenset({"provider_rate_limit", "provider_network"})

BASE_LIMITS: Final = Limits(
    max_turns=6,
    max_tokens=10_000,
    wall_clock_seconds=30.0,
    max_tool_output_bytes=4096,
)

#: The shared provider's declared capabilities: tools, parallel calls and reasoning on; a real
#: context window the loop deliberately never consults (finding F2).
CAPABILITIES: Final = ProviderCapabilities(
    tools=True,
    parallel_tool_calls=True,
    reasoning=True,
    images=False,
    max_context=128_000,
    streaming=True,
)

DEFAULT_MESSAGES: Final[tuple[Message, ...]] = (Message(role="user", content="conformance prompt"),)


def _tool(
    name: str,
    *,
    category: str = "fs",
    risk: Risk = "low",
    idempotent: bool = True,
) -> ToolDescriptor:
    """One tool descriptor for the request's tool table (the executor is R09's own double)."""
    return ToolDescriptor(
        name=name,
        description=f"conformance tool {name}",
        input_schema={"type": "object", "properties": {"path": {"type": "string"}}},
        category=category,
        risk=risk,
        idempotent=idempotent,
        timeout_ms=1_000,
        max_output_bytes=4096,
        source="native",
    )


READ_TOOL: Final = _tool("fs.read")
#: Same read-only risk, but *not* idempotent: the retry rule must not retry a raising executor.
READ_TOOL_NOT_IDEMPOTENT: Final = _tool("fs.read", idempotent=False)
WRITE_TOOL: Final = _tool("fs.write", risk="medium", idempotent=False)


def read_script(
    path: str = "README.md", *, call_id: str = "call_1", arguments: str | None = None
) -> tuple[FakeStep, ...]:
    """One ``fs.read`` tool call whose arguments are split across several chunks."""
    return tool_call_script(
        call_id=call_id,
        name="fs.read",
        arguments=json.dumps({"path": path}) if arguments is None else arguments,
    )


def write_script(
    path: str = "out.txt", content: str = "hello", *, call_id: str = "call_1"
) -> tuple[FakeStep, ...]:
    """One ``fs.write`` tool call (the tool that parks under ``mode="ask"``)."""
    return tool_call_script(
        call_id=call_id,
        name="fs.write",
        arguments=json.dumps({"path": path, "content": content}),
    )


def stop_script(text: str = "done") -> tuple[FakeStep, ...]:
    """A plain completion with optional text and no usage (the default continuation round)."""
    if not text:
        return (FinishChunk(reason="stop"),)
    return (TextChunk(delta=text), FinishChunk(reason="stop"))


class SleepRecorder:
    """The injected retry sleep: records the delays so no case ever waits (R07 D5's seam)."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


async def _no_sleep(delay: float) -> None:
    """The injected backoff sleep: conformance never really waits (R07 D5's seam)."""
    del delay


# ---------------------------------------------------------------------------
# Shared instrumentation
# ---------------------------------------------------------------------------


class ConformanceProvider:
    """The one provider every case parameterises (R02's script-as-data discipline, plus holds).

    * one :class:`FakeProvider` script per model round (the last script repeats, which is what makes
      the provider-error matrix exercise all three retry attempts with one entry);
    * every :class:`ProviderRequest` is recorded, so "what the next round's history contained" is an
      assertion, not a guess;
    * ``hold_after_steps`` makes the async generator block before step *n*: that is the interrupt
      seam (R07 D1) — the loop races the blocked ``anext`` against ``abort()``;
    * ``closed`` is set by the generator's ``finally``, which is how a case proves the cancelled
      stream was released rather than leaked (R07 D2).
    """

    def __init__(
        self,
        scripts: Sequence[tuple[FakeStep, ...]],
        *,
        capabilities: ProviderCapabilities = CAPABILITIES,
        hold_after_steps: int | None = None,
    ) -> None:
        if not scripts:
            raise ValueError("a conformance provider needs at least one script")
        self._scripts = list(scripts)
        self.capabilities = capabilities
        self._hold = hold_after_steps
        self.requests: list[ProviderRequest] = []
        self.blocked = asyncio.Event()
        self.closed = False

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        """Serve the next script (or the last one again) and record the request."""
        self.requests.append(request)
        script = self._scripts.pop(0) if len(self._scripts) > 1 else self._scripts[0]
        return self._iterate(script, request)

    async def _iterate(
        self, script: tuple[FakeStep, ...], request: ProviderRequest
    ) -> AsyncIterator[ProviderChunk]:
        # The chunks are served by R02's shipped FakeProvider, so its capability-honesty check
        # and its "a scripted ProviderError raises in place" semantics are inherited, not
        # re-implemented; this wrapper only adds request recording and the optional hold point.
        try:
            index = 0
            async for chunk in FakeProvider(script=script).stream(request):
                if self._hold is not None and index == self._hold:
                    self.blocked.set()
                    await asyncio.Event().wait()  # only an abort ends this `anext`
                yield chunk
                index += 1
        finally:
            self.closed = True


class RecordingExecutor:
    """A real ``ToolExecutor``: counts the body executions and can raise / block on purpose.

    R09 asserts *"the tool body ran exactly once"*, never *"an event fired once"* (a loop that
    emits one ``tool.started`` but executes twice would satisfy the weaker reading).
    """

    def __init__(
        self,
        *,
        content: str = "tool output",
        state: ToolOutcome = "ok",
        result: dict[str, Any] | None = None,
        raises: bool = False,
        block_calls: frozenset[int] = frozenset(),
    ) -> None:
        self._content = content
        self._state = state
        self._result = {"ok": True} if result is None else result
        self._raises = raises
        self._block_calls = block_calls
        self.calls: list[ToolCall] = []
        self.entered = asyncio.Event()
        self.blocked = asyncio.Event()

    async def execute(self, call: ToolCall) -> ToolResult:
        """Record one execution; raise or block when the case asked for it."""
        self.calls.append(call)
        self.entered.set()
        if len(self.calls) in self._block_calls:
            self.blocked.set()
            await asyncio.Event().wait()
        if self._raises:
            raise RuntimeError("conformance executor raised")
        return ToolResult(content=self._content, state=self._state, result=dict(self._result))


@dataclass(slots=True)
class RunDriver:
    """Drive one run as a task so the consumer can park/abort *while* it runs.

    A parked approval and an abort are both "the consumer acts while the producer is blocked"; a
    plain ``async for`` over the iterator cannot express either without deadlocking the test. The
    driver owns the collection list so a case can inspect partial events (e.g. "no ``tool.started``
    before the decision") before it lets the run finish.
    """

    runtime: LoopRuntime
    request: RunRequest
    events: list[AgentRuntimeEvent] = field(default_factory=list)
    _task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Start draining in a task; returns before the first event is guaranteed."""
        self._task = asyncio.create_task(self._drain())

    async def _drain(self) -> None:
        async for event in self.runtime.run(self.request):
            self.events.append(event)

    def types(self) -> list[str]:
        """The event types collected so far (useful in assertion messages)."""
        return [event.type for event in self.events]

    async def wait_until(
        self,
        predicate: Callable[[], bool],
        *,
        what: str,
        timeout: float = 5.0,
    ) -> None:
        """Poll until ``predicate`` holds; fail with the events so far on timeout or early end."""
        deadline = asyncio.get_running_loop().time() + timeout
        while not predicate():
            if self._task is not None and self._task.done():
                await self._task  # re-raise a producer failure instead of timing out
                raise AssertionError(f"run ended before {what}: {self.types()}")
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError(f"timed out waiting for {what}: {self.types()}")
            await asyncio.sleep(0.001)

    async def finish(self) -> list[AgentRuntimeEvent]:
        """Await the run to its terminal and return every event."""
        if self._task is None:
            raise RuntimeError("RunDriver.finish() before start()")
        await self._task
        return self.events

    async def cancel(self) -> None:
        """Cancel a still-running drain (a no-op after ``finish``); keeps failures warning-free."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)


@dataclass(slots=True)
class Harness:
    """One run's shared instrumentation: the runtime, its request and the recording doubles."""

    runtime: LoopRuntime
    request: RunRequest
    provider: ConformanceProvider
    executor: RecordingExecutor | None
    park: InMemoryApprovalPark | None

    async def run_to_end(self) -> list[AgentRuntimeEvent]:
        """Drain the run with no consumer interaction (the happy-path driver)."""
        return [event async for event in self.runtime.run(self.request)]

    def driver(self) -> RunDriver:
        return RunDriver(self.runtime, self.request)


def build_harness(
    scripts: Sequence[tuple[FakeStep, ...]],
    *,
    tools: tuple[ToolDescriptor, ...] = (READ_TOOL,),
    messages: tuple[Message, ...] = DEFAULT_MESSAGES,
    policy: ApprovalPolicy | None = None,
    executor: RecordingExecutor | None = None,
    park: InMemoryApprovalPark | None = None,
    limits: Limits = BASE_LIMITS,
    cost: ModelCost | None = None,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], Any] | None = None,
    rand: Callable[[], float] | None = None,
    hold_after_steps: int | None = None,
    capabilities: ProviderCapabilities = CAPABILITIES,
) -> Harness:
    """Build the shipped ``LoopRuntime`` + real R05 gate around the shared provider.

    Everything injected is a seam the product itself defines: the provider (R02), the executor
    (R04), the park (R05), the clock/sleep/rand/cost (R07). Only the *tool bodies* are a recording
    double, because "ran exactly once" is the thing under test.
    """
    provider = ConformanceProvider(
        scripts, capabilities=capabilities, hold_after_steps=hold_after_steps
    )
    runtime = LoopRuntime(
        provider,
        executor=executor,
        gate=RuleApprovalGate(),
        park=park,
        clock=clock,
        retry=RetryPolicy(),
        sleep=sleep if sleep is not None else _no_sleep,
        rand=rand if rand is not None else (lambda: 0.0),
        cost=cost,
    )
    request = RunRequest(
        run_id=RUN_ID,
        thread_id=THREAD_ID,
        bot_id=BOT_ID,
        model=ModelRef(provider="fake", model_id="fake-model"),
        system_prompt="You are the R09 conformance bot.",
        messages=messages,
        tools=tools,
        limits=limits,
        approval_policy=policy if policy is not None else ApprovalPolicy(mode="auto"),
        workspace=WorkspaceRef(path="/tmp/r09-worktree", branch="main"),
    )
    return Harness(
        runtime=runtime, request=request, provider=provider, executor=executor, park=park
    )


# ---------------------------------------------------------------------------
# Assertion helpers (shared, so every case checks the same invariants the same way)
# ---------------------------------------------------------------------------


def event_types(events: Sequence[AgentRuntimeEvent]) -> list[str]:
    return [event.type for event in events]


def of_type(events: Sequence[AgentRuntimeEvent], kind: type[Any]) -> list[Any]:
    return [event for event in events if isinstance(event, kind)]


def assert_single_terminal(events: Sequence[AgentRuntimeEvent]) -> RuntimeEvent:
    """Exactly one terminal event, it is last, and it carries the run's ids (R03 D6 / R07 A6)."""
    terminals = [event for event in events if event.type in TERMINAL_TYPES]
    assert len(terminals) == 1, (
        f"expected exactly one terminal event, got {[event.type for event in terminals]}"
        f" in {event_types(events)}"
    )
    terminal = terminals[0]
    assert events[-1] is terminal, f"terminal is not the last event: {event_types(events)}"
    assert terminal.run_id == RUN_ID
    assert terminal.thread_id == THREAD_ID
    return terminal


def assert_all_events_belong_to_the_run(events: Sequence[AgentRuntimeEvent]) -> None:
    assert events, "the run produced no events"
    assert all(event.run_id == RUN_ID for event in events)
    assert all(event.thread_id == THREAD_ID for event in events)
    assert all(event.type in EVENT_TYPES for event in events)


def text_deltas(events: Sequence[AgentRuntimeEvent]) -> str:
    return "".join(event.delta for event in of_type(events, TextDeltaEvent))


def thinking_deltas(events: Sequence[AgentRuntimeEvent]) -> str:
    return "".join(event.delta for event in of_type(events, ThinkingDeltaEvent))


def terminal_matches(terminal: RuntimeEvent, spec: tuple[str, str]) -> bool:
    """Compare a terminal against ``(kind, value)``: done/reason, error/code, cancelled/reason."""
    kind, value = spec
    if kind == "done":
        return isinstance(terminal, RunDoneEvent) and terminal.reason == value
    if kind == "error":
        return isinstance(terminal, RunErrorEvent) and terminal.code == value
    return isinstance(terminal, RunCancelledEvent) and terminal.reason == value


# ---------------------------------------------------------------------------
# Family: turn shape
# ---------------------------------------------------------------------------


async def _turn_event_order() -> None:
    harness = build_harness([canonical_script()])
    events = await harness.run_to_end()

    assert event_types(events) == [
        "run.started",
        "turn.started",
        "thinking.delta",
        "text.delta",
        "text.delta",
        "text.done",
        "usage",
        "turn.done",
        "run.done",
    ], event_types(events)
    assert_all_events_belong_to_the_run(events)

    started = events[0]
    assert isinstance(started, RunStartedEvent)
    assert (started.run_id, started.thread_id) == (RUN_ID, THREAD_ID)
    assert started.bot_id == BOT_ID
    assert started.provider == "fake"
    assert started.model == "fake-model"

    turn_started = events[1]
    assert isinstance(turn_started, TurnStartedEvent)
    assert turn_started.index == 0

    turn_done = of_type(events, TurnDoneEvent)[0]
    assert turn_done.index == 0
    assert turn_done.finish_reason == "stop"

    terminal = assert_single_terminal(events)
    assert isinstance(terminal, RunDoneEvent) and terminal.reason == "stop"


def check_turn_event_order() -> None:
    asyncio.run(_turn_event_order())


async def _turn_text_accumulation() -> None:
    # Round 0 streams text *and* calls a tool; round 1 streams thinking + text and stops.
    round_zero: tuple[FakeStep, ...] = (
        TextChunk(delta="let me read "),
        *read_script()[:-1],
        FinishChunk(reason="tool_calls"),
    )
    round_one: tuple[FakeStep, ...] = (
        ThinkingChunk(delta="the file said hi"),
        TextChunk(delta="answer"),
        FinishChunk(reason="stop"),
    )
    harness = build_harness(
        [round_zero, round_one], executor=RecordingExecutor(), policy=ApprovalPolicy(mode="auto")
    )
    events = await harness.run_to_end()

    done = of_type(events, TextDoneEvent)
    assert [event.text for event in done] == ["let me read ", "answer"]
    assert len(done) == 2, "one text.done per completed round"
    assert text_deltas(events) == "let me read answer"
    assert thinking_deltas(events) == "the file said hi"
    assert len(of_type(events, ThinkingDeltaEvent)) == 1, "thinking must not be duplicated"
    assert len(of_type(events, TurnDoneEvent)) == 2
    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_turn_text_accumulation() -> None:
    asyncio.run(_turn_text_accumulation())


async def _terminal_matrix() -> None:
    """Every branch of the loop ends with exactly one terminal, last."""
    scenarios: list[tuple[str, list[AgentRuntimeEvent], tuple[str, str]]] = []

    def add(label: str, events: list[AgentRuntimeEvent], spec: tuple[str, str]) -> None:
        scenarios.append((label, events, spec))

    add("stop", await build_harness([stop_script()]).run_to_end(), ("done", "stop"))
    add(
        "tool-ok",
        await build_harness(
            [read_script(), stop_script()], executor=RecordingExecutor()
        ).run_to_end(),
        ("done", "stop"),
    )
    add(
        "tool-error-result",
        await build_harness(
            [read_script(), stop_script()],
            executor=RecordingExecutor(state="error", content="boom"),
        ).run_to_end(),
        ("done", "stop"),
    )
    add(
        "provider-error",
        await build_harness([error_script("provider_invalid")]).run_to_end(),
        ("error", "provider_invalid"),
    )
    add(
        "partial-provider-error",
        await build_harness([partial_then_error_script("provider_auth")]).run_to_end(),
        ("error", "provider_auth"),
    )
    add(
        "max-turns",
        await build_harness([stop_script()], limits=replace(BASE_LIMITS, max_turns=0)).run_to_end(),
        ("done", "max_turns"),
    )
    add(
        "max-tokens",
        await build_harness(
            [stop_script()], limits=replace(BASE_LIMITS, max_tokens=0)
        ).run_to_end(),
        ("done", "max_tokens"),
    )

    # The wall-clock stop is deterministic here because the clock is an injected seam (R03): the
    # first round runs, then the second boundary check is past the limit.
    wall_clock = iter([0.0, 1.0, 100.0])
    add(
        "wall-clock",
        await build_harness(
            [read_script(), stop_script()],
            executor=RecordingExecutor(),
            clock=wall_clock.__next__,
            limits=replace(BASE_LIMITS, wall_clock_seconds=30.0),
        ).run_to_end(),
        ("done", "wall_clock"),
    )
    add(
        "length-finish",
        await build_harness(
            [(TextChunk(delta="truncated"), FinishChunk(reason="length"))]
        ).run_to_end(),
        ("done", "max_tokens"),
    )
    add(
        "error-finish",
        await build_harness([(TextChunk(delta="bad"), FinishChunk(reason="error"))]).run_to_end(),
        ("error", "provider_invalid"),
    )
    add(
        "cancelled-finish",
        await build_harness([(FinishChunk(reason="cancelled"),)]).run_to_end(),
        ("cancelled", "provider"),
    )
    add(
        "tool-calls-without-calls",
        await build_harness([(FinishChunk(reason="tool_calls"),)]).run_to_end(),
        ("error", "provider_invalid"),
    )

    # Denied at `ask` (needs a parked decision).
    denied_park = InMemoryApprovalPark()
    denied = build_harness(
        [write_script(), stop_script()],
        tools=(READ_TOOL, WRITE_TOOL),
        policy=ApprovalPolicy(mode="ask"),
        park=denied_park,
        executor=RecordingExecutor(),
    )
    driver = denied.driver()
    await driver.start()
    try:
        await driver.wait_until(lambda: any(e.type == "ask" for e in driver.events), what="ask")
        ask = of_type(driver.events, AskEvent)[0]
        await denied_park.decide(RUN_ID, ask.call_id, allow=False)
        add("denied", await driver.finish(), ("done", "stop"))
    finally:
        await driver.cancel()

    # Abort while the provider is blocked before any chunk.
    held = build_harness([stop_script()], hold_after_steps=0)
    driver = held.driver()
    await driver.start()
    try:
        await driver.wait_until(lambda: held.provider.blocked.is_set(), what="provider hold")
        await held.runtime.abort(RUN_ID)
        add("abort-in-flight", await driver.finish(), ("cancelled", "aborted"))
    finally:
        await driver.cancel()

    # Abort before the first event: the boundary check still emits one terminal.
    pre_aborted = build_harness([stop_script()])
    iterator = pre_aborted.runtime.run(pre_aborted.request)
    await pre_aborted.runtime.abort(RUN_ID)
    add("abort-before-first-event", [event async for event in iterator], ("cancelled", "aborted"))

    assert len(scenarios) == 15, f"the terminal matrix lost a branch: {[s[0] for s in scenarios]}"
    for label, events, spec in scenarios:
        terminal = assert_single_terminal(events)
        assert terminal_matches(terminal, spec), f"{label}: expected {spec}, got {terminal!r}"
        assert_all_events_belong_to_the_run(events)


def check_turn_terminal_on_every_path() -> None:
    asyncio.run(_terminal_matrix())


# ---------------------------------------------------------------------------
# Family: tool round trip
# ---------------------------------------------------------------------------


async def _tool_round_trip() -> None:
    arguments = json.dumps({"path": "notes.txt"})
    executor = RecordingExecutor(content="contents of notes.txt", result={"bytes": 20})
    harness = build_harness(
        [
            read_script(path="notes.txt", call_id="call_42", arguments=arguments),
            stop_script("read it"),
        ],
        executor=executor,
    )
    events = await harness.run_to_end()

    started = of_type(events, ToolStartedEvent)
    done = of_type(events, ToolDoneEvent)
    assert len(started) == 1 and len(done) == 1
    assert started[0].call_id == "call_42" and started[0].name == "fs.read"
    assert started[0].input == {"path": "notes.txt"}
    assert done[0].call_id == "call_42"
    assert done[0].state == "ok"
    assert done[0].result == {"bytes": 20}
    assert done[0].output == "contents of notes.txt"
    assert event_types(events).index("tool.started") < event_types(events).index("tool.done")
    assert len(executor.calls) == 1

    # The result reaches the *next* round's history: assistant tool_calls + tool result.
    assert len(harness.provider.requests) == 2
    second = harness.provider.requests[1].messages
    original = harness.request.messages
    assert second[: len(original)] == original
    assert len(second) == len(original) + 2, "one assistant call message + one tool result"
    assistant, tool_message = second[-2], second[-1]
    assert assistant.role == "assistant"
    assert assistant.tool_calls == (ToolCallRef(id="call_42", name="fs.read", arguments=arguments),)
    assert assistant.tool_calls[0].arguments == arguments, "raw provider arguments replay verbatim"
    assert tool_message.role == "tool"
    assert tool_message.tool_call_id == "call_42"
    assert tool_message.name == "fs.read"
    assert tool_message.content == "contents of notes.txt"

    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_tool_round_trip() -> None:
    asyncio.run(_tool_round_trip())


async def _tool_error_result_continues() -> None:
    executor = RecordingExecutor(
        content="file is missing", state="error", result={"error": "missing"}
    )
    harness = build_harness([read_script(), stop_script("recovered")], executor=executor)
    events = await harness.run_to_end()

    done = of_type(events, ToolDoneEvent)
    assert len(done) == 1 and done[0].state == "error"
    assert done[0].output == "file is missing"
    assert len(executor.calls) == 1
    # The error is fed back as the tool message, and the run continues to its normal terminal.
    assert harness.provider.requests[1].messages[-1].content == "file is missing"
    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_tool_error_result_continues() -> None:
    asyncio.run(_tool_error_result_continues())


async def _tool_raised_failure_continues() -> None:
    executor = RecordingExecutor(raises=True)
    harness = build_harness(
        [read_script(), stop_script("after failure")],
        tools=(READ_TOOL_NOT_IDEMPOTENT,),
        executor=executor,
    )
    events = await harness.run_to_end()

    done = of_type(events, ToolDoneEvent)
    assert len(done) == 1 and done[0].state == "error"
    assert done[0].output == FAILED_MESSAGE
    assert len(executor.calls) == 1, "a non-idempotent tool is never retried (R07 D9)"
    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_tool_raised_failure_continues() -> None:
    asyncio.run(_tool_raised_failure_continues())


async def _tool_invalid_arguments() -> None:
    executor = RecordingExecutor()
    harness = build_harness(
        [read_script(arguments="[1, 2]"), stop_script("recovered")], executor=executor
    )
    events = await harness.run_to_end()

    started = of_type(events, ToolStartedEvent)
    done = of_type(events, ToolDoneEvent)
    assert len(started) == 1 and started[0].input == {}
    assert len(done) == 1 and done[0].state == "error"
    assert done[0].output == INVALID_ARGUMENTS_MESSAGE
    assert executor.calls == [], "invalid arguments never reach the executor body"
    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_tool_invalid_arguments() -> None:
    asyncio.run(_tool_invalid_arguments())


async def _tool_unknown_tool_denied() -> None:
    executor = RecordingExecutor()
    harness = build_harness(
        [tool_call_script(call_id="call_9", name="ghost.tool", arguments="{}"), stop_script()],
        executor=executor,
    )
    events = await harness.run_to_end()

    assert of_type(events, ToolStartedEvent) == [], "a denied call never started"
    done = of_type(events, ToolDoneEvent)
    assert len(done) == 1 and done[0].state == "denied"
    assert done[0].name == "ghost.tool"
    assert executor.calls == []
    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_tool_unknown_tool_denied() -> None:
    asyncio.run(_tool_unknown_tool_denied())


# ---------------------------------------------------------------------------
# Family: approval (park + exactly-once)
# ---------------------------------------------------------------------------


def _ask_harness(
    *,
    scripts: Sequence[tuple[FakeStep, ...]] | None = None,
) -> Harness:
    """The shared parked-approval setup: write tool, ``mode="ask"``, real park, recording body."""
    return build_harness(
        scripts if scripts is not None else [write_script(), stop_script("written")],
        tools=(READ_TOOL, WRITE_TOOL),
        policy=ApprovalPolicy(mode="ask"),
        executor=RecordingExecutor(content="wrote out.txt"),
        park=InMemoryApprovalPark(),
    )


async def _park_then_allow_once() -> None:
    harness = _ask_harness()
    park = harness.park
    assert park is not None
    driver = harness.driver()
    await driver.start()
    try:
        await driver.wait_until(lambda: any(e.type == "ask" for e in driver.events), what="ask")
        asks = of_type(driver.events, AskEvent)
        assert len(asks) == 1, f"exactly one ask while parked: {driver.types()}"
        ask = asks[0]
        assert ask.tool == "fs.write" and ask.risk == "medium"
        assert ask.approval_id == approval_id_for(RUN_ID, ask.call_id)
        # Nothing executes and no tool call "starts" before the decision.
        assert of_type(driver.events, ToolStartedEvent) == []
        assert harness.executor is not None and harness.executor.calls == []
        assert park.pending_ids == (ask.approval_id,)

        await park.decide(RUN_ID, ask.call_id, allow=True)
        events = await driver.finish()
    finally:
        await driver.cancel()

    assert len(of_type(events, AskEvent)) == 1
    started = of_type(events, ToolStartedEvent)
    done = of_type(events, ToolDoneEvent)
    assert len(started) == 1 and len(done) == 1 and done[0].state == "ok"
    assert event_types(events).index("ask") < event_types(events).index("tool.started")
    assert len(harness.executor.calls) == 1, "allow executes the body exactly once"
    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_approval_park_then_allow_once() -> None:
    asyncio.run(_park_then_allow_once())


async def _deny_never_executes() -> None:
    harness = _ask_harness()
    park = harness.park
    assert park is not None
    driver = harness.driver()
    await driver.start()
    try:
        await driver.wait_until(lambda: any(e.type == "ask" for e in driver.events), what="ask")
        ask = of_type(driver.events, AskEvent)[0]
        await park.decide(RUN_ID, ask.call_id, allow=False)
        events = await driver.finish()
    finally:
        await driver.cancel()

    assert of_type(events, ToolStartedEvent) == []
    done = of_type(events, ToolDoneEvent)
    assert len(done) == 1 and done[0].state == "denied"
    assert done[0].output == "tool call denied by the approval policy"
    assert harness.executor is not None and harness.executor.calls == []
    # The run continues: the model receives the denied result and its next round stops normally.
    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_approval_deny_never_executes() -> None:
    asyncio.run(_deny_never_executes())


async def _second_decision_refused() -> None:
    harness = _ask_harness()
    park = harness.park
    assert park is not None
    driver = harness.driver()
    await driver.start()
    try:
        await driver.wait_until(lambda: any(e.type == "ask" for e in driver.events), what="ask")
        ask = of_type(driver.events, AskEvent)[0]
        await park.decide(RUN_ID, ask.call_id, allow=True)
        events = await driver.finish()
    finally:
        await driver.cancel()

    try:
        await park.decide(RUN_ID, ask.call_id, allow=True)
    except UnknownApprovalError:
        pass
    else:
        raise AssertionError("a second decision on the same approval was accepted")
    assert harness.executor is not None and len(harness.executor.calls) == 1
    assert len(of_type(events, ToolDoneEvent)) == 1


def check_approval_second_decision_refused() -> None:
    asyncio.run(_second_decision_refused())


async def _foreign_run_refused() -> None:
    harness = _ask_harness()
    park = harness.park
    assert park is not None
    driver = harness.driver()
    await driver.start()
    try:
        await driver.wait_until(lambda: any(e.type == "ask" for e in driver.events), what="ask")
        ask = of_type(driver.events, AskEvent)[0]
        try:
            await park.decide("run-somebody-else", ask.call_id, allow=True)
        except UnknownApprovalError:
            pass
        else:
            raise AssertionError("a decision for another run was accepted")
        assert park.pending_ids == (ask.approval_id,), "the real ask is still pending"

        await park.decide(RUN_ID, ask.call_id, allow=True)
        events = await driver.finish()
    finally:
        await driver.cancel()

    assert len(of_type(events, ToolDoneEvent)) == 1
    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_approval_foreign_run_refused() -> None:
    asyncio.run(_foreign_run_refused())


async def _run_scope_suppresses_ask() -> None:
    harness = _ask_harness(
        scripts=[write_script(call_id="call_1"), write_script(call_id="call_2"), stop_script()]
    )
    park = harness.park
    assert park is not None
    driver = harness.driver()
    await driver.start()
    try:
        await driver.wait_until(lambda: any(e.type == "ask" for e in driver.events), what="ask")
        ask = of_type(driver.events, AskEvent)[0]
        await park.decide(RUN_ID, ask.call_id, allow=True, scope="run")
        events = await driver.finish()
    finally:
        await driver.cancel()

    assert len(of_type(events, AskEvent)) == 1, "a run-scoped allow suppresses the second ask"
    assert len(of_type(events, ToolStartedEvent)) == 2
    assert harness.executor is not None and len(harness.executor.calls) == 2
    assert [event.state for event in of_type(events, ToolDoneEvent)] == ["ok", "ok"]
    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_approval_run_scope_suppresses_ask() -> None:
    asyncio.run(_run_scope_suppresses_ask())


async def _abort_while_parked() -> None:
    harness = _ask_harness()
    park = harness.park
    assert park is not None
    driver = harness.driver()
    await driver.start()
    try:
        await driver.wait_until(lambda: any(e.type == "ask" for e in driver.events), what="ask")
        ask = of_type(driver.events, AskEvent)[0]
        await harness.runtime.abort(RUN_ID)
        events = await driver.finish()
    finally:
        await driver.cancel()

    terminal = assert_single_terminal(events)
    assert isinstance(terminal, RunCancelledEvent) and terminal.reason == "aborted"
    assert of_type(events, ToolStartedEvent) == []
    assert harness.executor is not None and harness.executor.calls == []
    assert park.pending_ids == (), "a parked ask never outlives its run"
    try:
        await park.decide(RUN_ID, ask.call_id, allow=True)
    except UnknownApprovalError:
        pass
    else:
        raise AssertionError("a late decision after the run closed was accepted")


def check_approval_abort_while_parked() -> None:
    asyncio.run(_abort_while_parked())


# ---------------------------------------------------------------------------
# Family: interrupt
# ---------------------------------------------------------------------------


async def _hold_before_first_token() -> None:
    harness = build_harness([stop_script()], hold_after_steps=0)
    driver = harness.driver()
    await driver.start()
    try:
        await driver.wait_until(
            lambda: harness.provider.blocked.is_set(), what="the provider to block"
        )
        assert "turn.started" in driver.types()
        await harness.runtime.abort(RUN_ID)
        events = await driver.finish()
    finally:
        await driver.cancel()

    terminal = assert_single_terminal(events)
    assert isinstance(terminal, RunCancelledEvent) and terminal.reason == "aborted"
    assert of_type(events, TextDoneEvent) == [] and of_type(events, TurnDoneEvent) == []
    assert len(of_type(events, TurnStartedEvent)) == 1, "the interrupt stops within one turn"
    assert harness.provider.closed, "the cancelled provider stream must be released (R07 D2)"
    assert len(harness.provider.requests) == 1


def check_interrupt_hold_before_first_token() -> None:
    asyncio.run(_hold_before_first_token())


async def _hold_mid_stream() -> None:
    harness = build_harness(
        [(TextChunk(delta="partial "), FinishChunk(reason="stop"))], hold_after_steps=1
    )
    driver = harness.driver()
    await driver.start()
    try:
        await driver.wait_until(
            lambda: harness.provider.blocked.is_set() and "text.delta" in driver.types(),
            what="the provider to block after one delta",
        )
        await harness.runtime.abort(RUN_ID)
        events = await driver.finish()
    finally:
        await driver.cancel()

    terminal = assert_single_terminal(events)
    assert isinstance(terminal, RunCancelledEvent) and terminal.reason == "aborted"
    assert text_deltas(events) == "partial ", "the relayed text is kept exactly once"
    assert of_type(events, TextDoneEvent) == [], (
        "no half-closed text.done for the interrupted round"
    )
    assert of_type(events, TurnDoneEvent) == []
    assert len(of_type(events, TurnStartedEvent)) == 1, "the interrupt stops within one turn"
    assert harness.provider.closed


def check_interrupt_hold_mid_stream() -> None:
    asyncio.run(_hold_mid_stream())


async def _no_tool_after_interrupt() -> None:
    parallel = parallel_tool_call_script(
        calls=(
            ("call_1", "fs.read", json.dumps({"path": "a.txt"})),
            ("call_2", "fs.read", json.dumps({"path": "b.txt"})),
        )
    )
    executor = RecordingExecutor(block_calls=frozenset({1}))
    harness = build_harness([parallel, stop_script()], executor=executor)
    driver = harness.driver()
    await driver.start()
    try:
        await driver.wait_until(executor.blocked.is_set, what="the first tool body to block")
        await harness.runtime.abort(RUN_ID)
        events = await driver.finish()
    finally:
        await driver.cancel()

    terminal = assert_single_terminal(events)
    assert isinstance(terminal, RunCancelledEvent) and terminal.reason == "aborted"
    assert len(executor.calls) == 1, "the second parallel body never executes"
    assert of_type(events, ToolDoneEvent) == [], "an interrupted call gets no tool.done"
    assert len(of_type(events, ToolStartedEvent)) == 1
    assert len(of_type(events, TurnStartedEvent)) == 1, "the interrupt stops within one turn"
    assert len(harness.provider.requests) == 1, "no second round after the interrupt"


def check_interrupt_no_tool_after() -> None:
    asyncio.run(_no_tool_after_interrupt())


# ---------------------------------------------------------------------------
# Family: context growth / compaction
# ---------------------------------------------------------------------------


async def _loop_has_no_compaction() -> None:
    # A history whose heuristic size is far beyond the provider's declared context window; the
    # loop is expected to forward it verbatim because it has no context rule at all (finding F2).
    history: tuple[Message, ...] = tuple(
        Message(role="user", content=f"message {index} " + "x" * 200_000) for index in range(4)
    )
    executor = RecordingExecutor()
    harness = build_harness([read_script(), stop_script()], messages=history, executor=executor)
    assert harness.provider.capabilities.max_context == 128_000
    events = await harness.run_to_end()

    first = harness.provider.requests[0].messages
    second = harness.provider.requests[1].messages
    assert first == history, "the caller's history is forwarded verbatim, not trimmed"
    assert second[: len(history)] == history
    assert len(second) == len(history) + 2
    assert [message.role for message in second[-2:]] == ["assistant", "tool"]
    # Nothing was dropped, summarized or truncated by the loop.
    assert all(len(message.content) > 200_000 for message in second[: len(history)])
    assert "checkpoint" not in event_types(events)
    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_context_loop_has_no_compaction() -> None:
    asyncio.run(_loop_has_no_compaction())


def _context_history(turns: int = 6) -> tuple[StoredMessage, ...]:
    """Stored history with one tool round per turn (the shape R06's planner compacts)."""
    messages: list[StoredMessage] = []
    seq = 1
    for turn in range(turns):
        messages.append(stored_message(seq, "user", f"question {turn}: " + "q" * 300))
        seq += 1
        messages.append(
            stored_message(
                seq,
                "assistant",
                f"working {turn}",
                tool_calls=((f"call_{turn}", "fs.read", '{"path":"a.txt"}'),),
            )
        )
        seq += 1
        messages.append(
            stored_message(
                seq,
                "tool",
                f"result {turn}: " + "r" * 300,
                name="fs.read",
                tool_call_id=f"call_{turn}",
            )
        )
        seq += 1
    return tuple(messages)


def _context_tokens(system_prompt: str, history: Sequence[StoredMessage]) -> int:
    estimator = HeuristicTokenEstimator()
    return estimator.estimate(system_prompt) + sum(
        estimator.estimate_message(stored.message) for stored in history
    )


async def _compaction_lossless() -> None:
    history = _context_history()
    system_prompt = "You are the R09 conformance bot."
    # A budget that forces compaction but leaves room for the last turn's tool round.
    budget = _context_tokens(system_prompt, history[-6:]) + 400
    plan = compact(system_prompt, history, budget_tokens=budget, recent_turns=2)

    assert plan.applied is True and plan.fits is True
    # Every stored message is either retained or dropped exactly once.
    assert sorted(plan.retained_seqs + plan.dropped_seqs) == [stored.seq for stored in history]
    assert plan.dropped_seqs and plan.retained_seqs
    # Deterministic: the same input gives an equal plan (R06-A8).
    assert plan == compact(system_prompt, history, budget_tokens=budget, recent_turns=2)
    # The summary replaces the oldest turns and stays bounded.
    assert plan.summary_message is not None
    assert plan.summary_message.role == "system"
    assert plan.summary_message.content.startswith(SUMMARY_PREFIX)
    assert plan.prompt[0] == plan.summary_message
    # A tool round is never split: every retained tool result's call is in a retained assistant.
    retained_call_ids: set[str] = set()
    for stored in plan.retained:
        retained_call_ids.update(call.id for call in stored.message.tool_calls)
    for stored in plan.retained:
        if stored.message.role == "tool":
            assert stored.message.tool_call_id in retained_call_ids
    for stored in plan.retained:
        if stored.message.role == "assistant" and stored.message.tool_calls:
            result_ids = {
                item.message.tool_call_id for item in plan.retained if item.message.role == "tool"
            }
            assert all(call.id in result_ids for call in stored.message.tool_calls)

    # The loop forwards the planner's prompt verbatim: compaction is the caller's rule (R06 D9),
    # not a second rule hidden in the loop.
    harness = build_harness([stop_script()], messages=plan.prompt)
    await harness.run_to_end()
    assert harness.provider.requests[0].messages == plan.prompt


def check_context_compaction_lossless() -> None:
    asyncio.run(_compaction_lossless())


# ---------------------------------------------------------------------------
# Family: usage accounting
# ---------------------------------------------------------------------------


def _usage_scripts() -> tuple[tuple[FakeStep, ...], tuple[FakeStep, ...]]:
    """Two rounds: a tool round (10/2/0) then a text round (20/5/4)."""
    tool_round = (
        *read_script()[:-1],
        UsageChunk(usage=Usage(prompt_tokens=10, completion_tokens=2, cached_tokens=0)),
        FinishChunk(reason="tool_calls"),
    )
    text_round = (
        TextChunk(delta="done"),
        UsageChunk(usage=Usage(prompt_tokens=20, completion_tokens=5, cached_tokens=4)),
        FinishChunk(reason="stop"),
    )
    return tool_round, text_round


async def _per_turn_sums_to_run() -> None:
    cost = ModelCost(input_per_million=1.0, output_per_million=2.0, cached_input_per_million=0.5)
    harness = build_harness(list(_usage_scripts()), executor=RecordingExecutor(), cost=cost)
    events = await harness.run_to_end()

    rounds = [event.usage for event in of_type(events, TurnDoneEvent)]
    assert all(usage is not None for usage in rounds)
    usages = [usage for usage in rounds if usage is not None]
    assert [(u.prompt_tokens, u.completion_tokens, u.cached_tokens) for u in usages] == [
        (10, 2, 0),
        (20, 5, 4),
    ]
    for usage in usages:
        assert 0 <= usage.cached_tokens <= usage.prompt_tokens

    cumulative = of_type(events, UsageEvent)
    assert len(cumulative) == 2, "one cumulative usage event per completed round"
    final = cumulative[-1]
    assert final.prompt_tokens == sum(usage.prompt_tokens for usage in usages) == 30
    assert final.completion_tokens == sum(usage.completion_tokens for usage in usages) == 7
    assert final.cached_tokens == sum(usage.cached_tokens for usage in usages) == 4

    # Cost: round 0 = (10*1 + 2*2)/1e6; round 1 = (16*1 + 4*0.5 + 5*2)/1e6.
    assert usages[0].cost_estimate == pytest.approx(14e-6)
    assert usages[1].cost_estimate == pytest.approx(28e-6)
    assert final.cost_estimate == pytest.approx(42e-6)
    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_usage_per_turn_sums_to_run() -> None:
    asyncio.run(_per_turn_sums_to_run())


async def _failed_attempt_not_counted() -> None:
    delays: list[float] = []

    async def sleep(delay: float) -> None:
        delays.append(delay)

    harness = build_harness(
        [error_script("provider_rate_limit"), canonical_script()],
        sleep=sleep,
        rand=lambda: 0.0,
    )
    events = await harness.run_to_end()

    assert len(harness.provider.requests) == 2, "one retry, then success (R07 A3)"
    assert delays == [0.5], "the jittered backoff arithmetic is the injected one"
    usages = of_type(events, UsageEvent)
    assert len(usages) == 1, "the failed attempt's (absent) usage is not committed"
    assert (usages[0].prompt_tokens, usages[0].completion_tokens) == (42, 7)
    rounds = [event.usage for event in of_type(events, TurnDoneEvent)]
    assert [(u.prompt_tokens, u.completion_tokens) for u in rounds if u is not None] == [(42, 7)]
    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_usage_failed_attempt_not_counted() -> None:
    asyncio.run(_failed_attempt_not_counted())


async def _zero_output_accounted() -> None:
    harness = build_harness(
        [
            (
                UsageChunk(usage=Usage(prompt_tokens=5, completion_tokens=0)),
                FinishChunk(reason="stop"),
            )
        ]
    )
    events = await harness.run_to_end()

    text_done = of_type(events, TextDoneEvent)
    assert len(text_done) == 1 and text_done[0].text == "", "a zero-output round is still a round"
    rounds = [event.usage for event in of_type(events, TurnDoneEvent)]
    assert rounds[0] is not None and rounds[0].prompt_tokens == 5
    usage = of_type(events, UsageEvent)
    assert len(usage) == 1 and usage[0].prompt_tokens == 5
    assert isinstance(assert_single_terminal(events), RunDoneEvent)


def check_usage_zero_output_accounted() -> None:
    asyncio.run(_zero_output_accounted())


async def _cached_exceeds_prompt() -> None:
    """F1: the runtime does not validate provider usage, so cached can exceed prompt."""
    harness = build_harness(
        [
            (
                UsageChunk(usage=Usage(prompt_tokens=10, completion_tokens=1, cached_tokens=50)),
                FinishChunk(reason="stop"),
            )
        ]
    )
    events = await harness.run_to_end()

    # The only assertion here is the advertised invariant (recorded-once accounting is covered by
    # usage/per-turn-sums-to-run), so an unexpected pass really means "F1 is stale".
    rounds = [event.usage for event in of_type(events, TurnDoneEvent) if event.usage is not None]
    for usage in (*rounds, *of_type(events, UsageEvent)):
        assert 0 <= usage.cached_tokens <= usage.prompt_tokens, (
            f"cached={usage.cached_tokens} > prompt={usage.prompt_tokens}: "
            "finding F1 (docs/design/issues/R09-runtime-conformance.md §5)"
        )


def check_usage_cached_exceeds_prompt() -> None:
    asyncio.run(_cached_exceeds_prompt())


# ---------------------------------------------------------------------------
# Family: failure normalisation
# ---------------------------------------------------------------------------


async def _codes_normalised() -> None:
    codes: tuple[ProviderErrorCode, ...] = (
        "provider_auth",
        "provider_rate_limit",
        "provider_context",
        "provider_network",
        "provider_invalid",
    )
    for code in codes:
        harness = build_harness([error_script(code)], sleep=SleepRecorder(), rand=lambda: 0.0)
        events = await harness.run_to_end()

        terminal = assert_single_terminal(events)
        assert isinstance(terminal, RunErrorEvent), f"{code}: {terminal!r}"
        assert terminal.code == code, f"{code} surfaced as {terminal.code}"
        assert terminal.message == FAKE_ERROR_MESSAGE
        assert code in PROVIDER_ERROR_CODES
        assert of_type(events, RunErrorEvent) == [terminal], "exactly one run.error"
        expected_requests = 3 if code in RETRYABLE_CODES else 1
        assert len(harness.provider.requests) == expected_requests, (
            f"{code}: {len(harness.provider.requests)} provider requests"
        )
        assert of_type(events, TextDoneEvent) == []


def check_failure_codes_normalised() -> None:
    asyncio.run(_codes_normalised())


async def _partial_text_kept() -> None:
    codes: tuple[ProviderErrorCode, ...] = ("provider_auth", "provider_network")
    for code in codes:
        harness = build_harness(
            [partial_then_error_script(code)], sleep=SleepRecorder(), rand=lambda: 0.0
        )
        events = await harness.run_to_end()

        terminal = assert_single_terminal(events)
        assert isinstance(terminal, RunErrorEvent) and terminal.code == code
        assert len(of_type(events, TextDeltaEvent)) == 1
        assert text_deltas(events) == "partial", (
            "streamed text is kept exactly once, not duplicated"
        )
        assert of_type(events, TextDoneEvent) == [], "an interrupted round has no text.done"
        # Relayed content makes the round unsafe to retry even for a retryable code (R07 D3).
        assert len(harness.provider.requests) == 1


def check_failure_partial_text_kept() -> None:
    asyncio.run(_partial_text_kept())


async def _error_finish_normalised() -> None:
    harness = build_harness([(TextChunk(delta="bad "), FinishChunk(reason="error"))])
    events = await harness.run_to_end()

    assert text_deltas(events) == "bad "
    done = of_type(events, TextDoneEvent)
    assert len(done) == 1 and done[0].text == "bad "
    rounds = of_type(events, TurnDoneEvent)
    assert len(rounds) == 1 and rounds[0].finish_reason == "error"
    terminal = assert_single_terminal(events)
    assert isinstance(terminal, RunErrorEvent) and terminal.code == "provider_invalid"
    assert "stop" not in event_types(events), "an unknown/error finish is never invented as stop"


def check_failure_error_finish_normalised() -> None:
    asyncio.run(_error_finish_normalised())


# ---------------------------------------------------------------------------
# The case table (the specification of the report)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Case:
    """One named conformance case: what it pins, against which ruling, and how to run it."""

    name: str
    family: str
    invariant: str
    contract: str
    check: Callable[[], None]
    expected_failure: str | None = None


CASES: Final[tuple[Case, ...]] = (
    Case(
        "turn/event-order",
        "turn",
        "prompt → run.started → turn.started → deltas → text.done → usage → turn.done → run.done",
        "doc 16 §2, R03 D2/D6",
        check_turn_event_order,
    ),
    Case(
        "turn/text-accumulation",
        "turn",
        "concatenated text.delta == text.done; thinking relayed once; one text.done per round",
        "R03 D2, R07 D3",
        check_turn_text_accumulation,
    ),
    Case(
        "turn/terminal-on-every-path",
        "turn",
        "a 15-branch matrix ends with exactly one terminal event, always last",
        "R03 D6, R07 A6",
        check_turn_terminal_on_every_path,
    ),
    Case(
        "tool/round-trip",
        "tool",
        "tool.started → tool.done(ok); the result reaches the next round's history verbatim",
        "R03 D3/D4",
        check_tool_round_trip,
    ),
    Case(
        "tool/error-result-continues",
        "tool",
        "a tool error result produces tool.done(error) and the run continues",
        "R03 D4, R05 A4",
        check_tool_error_result_continues,
    ),
    Case(
        "tool/raised-failure-continues",
        "tool",
        "a raising non-idempotent executor produces tool.done(error), no retry, run continues",
        "R07 D9, R03 D4",
        check_tool_raised_failure_continues,
    ),
    Case(
        "tool/invalid-arguments",
        "tool",
        "non-object arguments produce tool.started({}) + tool.done(error) without executing",
        "R03 D4",
        check_tool_invalid_arguments,
    ),
    Case(
        "tool/unknown-tool-denied",
        "tool",
        "a call for an unoffered tool is denied, never executed, and the run continues",
        "R05 A1/A4",
        check_tool_unknown_tool_denied,
    ),
    Case(
        "approval/park-then-allow-once",
        "approval",
        "one ask, nothing executes while parked, allow executes the body exactly once",
        "R05 A4, R03 D5",
        check_approval_park_then_allow_once,
    ),
    Case(
        "approval/deny-never-executes",
        "approval",
        "deny produces tool.done(denied), body count 0, run continues",
        "R05 A4",
        check_approval_deny_never_executes,
    ),
    Case(
        "approval/second-decision-refused",
        "approval",
        "a second decision is refused and the body still ran exactly once",
        "R05 D6/D7",
        check_approval_second_decision_refused,
    ),
    Case(
        "approval/foreign-run-refused",
        "approval",
        "a decision for another run is refused and leaves the real ask pending",
        "R05 D6/D7",
        check_approval_foreign_run_refused,
    ),
    Case(
        "approval/run-scope-suppresses-ask",
        "approval",
        "a run-scoped allow executes once and suppresses the next ask for the same tool",
        "R05 D7",
        check_approval_run_scope_suppresses_ask,
    ),
    Case(
        "approval/abort-while-parked",
        "approval",
        "abort while parked → one cancelled terminal, body never runs, park empty",
        "R05 A5, R07 A2",
        check_approval_abort_while_parked,
    ),
    Case(
        "interrupt/hold-before-first-token",
        "interrupt",
        "a never-returning provider is interrupted with one cancelled terminal and a closed stream",
        "R07 A1/D1/D2",
        check_interrupt_hold_before_first_token,
    ),
    Case(
        "interrupt/hold-mid-stream",
        "interrupt",
        "abort after one delta keeps the text once, no text.done/turn.done, one cancelled terminal",
        "R07 A1",
        check_interrupt_hold_mid_stream,
    ),
    Case(
        "interrupt/no-tool-after",
        "interrupt",
        "abort during the first of two parallel tools: the second never runs, no tool.done",
        "R07 A1",
        check_interrupt_no_tool_after,
    ),
    Case(
        "context/loop-has-no-compaction",
        "context",
        "the loop forwards the caller's history verbatim and applies no context rule (finding F2)",
        "doc 16 §6, R06 D9",
        check_context_loop_has_no_compaction,
    ),
    Case(
        "context/compaction-lossless",
        "context",
        "compact() keeps every message exactly once, fits, never splits a tool round",
        "R06 D9/D10",
        check_context_compaction_lossless,
    ),
    Case(
        "usage/per-turn-sums-to-run",
        "usage",
        "per-turn usage sums to the cumulative usage; cached ≤ prompt; injected cost",
        "R07 A5, doc 16 §2",
        check_usage_per_turn_sums_to_run,
    ),
    Case(
        "usage/failed-attempt-not-counted",
        "usage",
        "a retried round commits only the successful attempt's usage (no double count)",
        "R07 A5",
        check_usage_failed_attempt_not_counted,
    ),
    Case(
        "usage/zero-output-accounted",
        "usage",
        "a zero-output round still records text.done and its usage",
        "R07 A5",
        check_usage_zero_output_accounted,
    ),
    Case(
        "usage/cached-exceeds-prompt",
        "usage",
        "a provider reporting cached > prompt is surfaced verbatim (finding F1)",
        "R07 A5",
        check_usage_cached_exceeds_prompt,
        expected_failure=(
            "F1: runtime/loop.py copies UsageChunk verbatim; only the cost estimate clamps "
            "(docs/design/issues/R09-runtime-conformance.md §5)"
        ),
    ),
    Case(
        "failure/codes-normalised",
        "failure",
        "all five provider_* codes fail the run with that code, one run.error, bounded retries",
        "R03 D7, R07 A3/A4",
        check_failure_codes_normalised,
    ),
    Case(
        "failure/partial-text-kept",
        "failure",
        "a mid-stream provider error keeps relayed text exactly once and normalises the code",
        "R03 D7, R07 D3",
        check_failure_partial_text_kept,
    ),
    Case(
        "failure/error-finish-normalised",
        "failure",
        "an error finish reason is normalised, text kept, one run.error(provider_invalid)",
        "R02 D3, R03 D6",
        check_failure_error_finish_normalised,
    ),
)

FAMILIES: Final[tuple[str, ...]] = (
    "turn",
    "tool",
    "approval",
    "interrupt",
    "context",
    "usage",
    "failure",
)


# ---------------------------------------------------------------------------
# The runner: never fail fast, record every verdict (D06's discipline)
# ---------------------------------------------------------------------------

PASSED: Final = "PASS"
XFAIL: Final = "XFAIL"
FAILED: Final = "FAIL"


@dataclass(frozen=True, slots=True)
class Outcome:
    """One case's verdict and, when it failed, a compact reason."""

    case: Case
    status: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Report:
    """The frozen result of one run of the case table."""

    outcomes: tuple[Outcome, ...]

    @property
    def ok(self) -> bool:
        return all(outcome.status in (PASSED, XFAIL) for outcome in self.outcomes)

    @property
    def passed(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == PASSED)

    @property
    def expected_failures(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == XFAIL)

    @property
    def failed(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == FAILED)

    def failure_message(self) -> str:
        """The report plus each failing case's detail, for a readable red CI log."""
        lines = self.table()
        lines.append("")
        for outcome in self.outcomes:
            if outcome.status == FAILED:
                lines.append(f"FAILED {outcome.case.name} [{outcome.case.family}]")
                lines.append(f"  invariant: {outcome.case.invariant}")
                lines.append(f"  contract:  {outcome.case.contract}")
                lines.append(f"  detail:    {outcome.detail}")
        return "\n".join(lines)

    def table(self) -> list[str]:
        """One line per case plus a summary — the checklist the slice is missing."""
        lines = [f"R09 runtime conformance · {len(self.outcomes)} cases"]
        for outcome in self.outcomes:
            detail = f"  {outcome.detail}" if outcome.status == XFAIL else ""
            lines.append(
                f"  {outcome.case.family:<10} {outcome.case.name:<38} {outcome.status:<5}{detail}"
            )
        lines.append(
            f"  {'summary':<10} {'':<38} passed={self.passed} "
            f"expected-failure={self.expected_failures} failed={self.failed}"
        )
        return lines


def _describe(exc: BaseException) -> str:
    message = " ".join(str(exc).split())
    text = f"{type(exc).__name__}: {message}" if message else type(exc).__name__
    return text if len(text) <= 240 else text[:237] + "..."


def run_cases(cases: Iterable[Case]) -> Report:
    """Run every case, recording verdicts instead of raising on the first divergence."""
    outcomes: list[Outcome] = []
    for case in cases:
        try:
            case.check()
        except Exception as exc:  # the runner records; the report explains the verdict
            if case.expected_failure is not None:
                outcomes.append(Outcome(case, XFAIL, case.expected_failure))
            else:
                outcomes.append(Outcome(case, FAILED, _describe(exc)))
        else:
            if case.expected_failure is not None:
                outcomes.append(
                    Outcome(
                        case,
                        FAILED,
                        "expected failure did not happen — the finding is stale, remove the "
                        "expectation or update it: " + case.expected_failure,
                    )
                )
            else:
                outcomes.append(Outcome(case, PASSED))
    return Report(tuple(outcomes))


# ---------------------------------------------------------------------------
# pytest entry points
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def report() -> Report:
    """Run the whole table once for this module."""
    return run_cases(CASES)


def test_every_case_reaches_its_expected_verdict(report: Report) -> None:
    assert report.ok, report.failure_message()


def test_the_report_names_every_case_once_in_table_order(report: Report) -> None:
    names = [outcome.case.name for outcome in report.outcomes]
    assert names == [case.name for case in CASES], "the report must follow the case table"
    assert len(set(names)) == len(names), "case names are unique"
    assert {case.family for case in CASES} == set(FAMILIES), "all seven families are covered"
    for case in CASES:
        assert case.invariant.strip(), f"{case.name}: no invariant declared"
        assert case.contract.strip(), f"{case.name}: no contract reference declared"


def test_expected_failures_are_declared_and_reported(report: Report) -> None:
    declared = {case.name: case.expected_failure for case in CASES if case.expected_failure}
    reported = {
        outcome.case.name: outcome.detail for outcome in report.outcomes if outcome.status == XFAIL
    }
    assert set(reported) == set(declared), "an undeclared failure or a stale expectation"
    for name, reason in declared.items():
        assert reason is not None and "F1" in reason, f"{name}: expected failure needs a finding"


def test_the_runner_can_fail_and_flags_a_stale_expectation() -> None:
    """The suite must be able to go red: a seeded defect fails, a stale xfail is a failure too."""

    def boom() -> None:
        raise AssertionError("seeded defect")

    def clean() -> None:
        return None

    broken = run_cases(
        (
            Case("probe/raises", "turn", "probe", "probe", boom),
            Case("probe/xfail", "turn", "probe", "probe", boom, expected_failure="F1 probe"),
        )
    )
    assert [outcome.status for outcome in broken.outcomes] == [FAILED, XFAIL]
    assert broken.ok is False
    assert "seeded defect" in broken.failure_message()

    stale = run_cases(
        (Case("probe/stale", "turn", "probe", "probe", clean, expected_failure="F1 probe"),)
    )
    assert stale.ok is False
    assert stale.outcomes[0].status == FAILED
    assert "stale" in stale.outcomes[0].detail


def test_the_conformance_report_is_printed(report: Report, pytestconfig: pytest.Config) -> None:
    """Print the checklist at the end of the module (visible without ``-s``).

    Under xdist the test runs in a worker, whose terminal writes are swallowed; in that case the
    one-line summary goes through the run's warning summary so the checklist is still visible in a
    full-suite log. A focused ``pytest tests/test_r09_runtime_conformance.py`` prints the table.
    """
    lines = report.table()
    reporter = pytestconfig.pluginmanager.getplugin("terminalreporter")
    write_line = getattr(reporter, "write_line", None)
    if callable(write_line) and not hasattr(pytestconfig, "workerinput"):
        write_line("")
        for line in lines:
            write_line(line)
        return
    warnings.warn(
        pytest.PytestWarning(
            f"R09 runtime conformance: {report.passed} passed, "
            f"{report.expected_failures} expected-failure, {report.failed} failed "
            f"({len(report.outcomes)} cases; run the module alone for the per-case table)"
        ),
        stacklevel=1,
    )
