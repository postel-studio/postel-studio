"""R07 · retry policy end-to-end through the real turn loop (doc 16 §3, R07 A3/A4).

Every test drives the shipped :class:`~postel_studio.runtime.loop.LoopRuntime` with a real provider
implementation (the R02 scripted :class:`~postel_studio.runtime.fake.FakeProvider` behind
:class:`~tests.runtime_tools_util.ScriptedProvider`) and, where a tool is involved, a real in-test
executor. No wall-clock sleeping happens: the loop's ``sleep`` seam is a recorder and ``rand`` is a
constant, so the exact backoff list is asserted instead of "it waited a bit".
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from postel_studio.runtime.contract import RunRequest, ToolDescriptor
from postel_studio.runtime.events import (
    PROVIDER_ERROR_CODES,
    AgentRuntimeEvent,
    RunDoneEvent,
    RunErrorEvent,
    ToolDoneEvent,
    ToolUpdatedEvent,
    Usage,
)
from postel_studio.runtime.fake import (
    DEFAULT_CAPABILITIES,
    FakeProvider,
    FakeStep,
    canonical_script,
    error_script,
    partial_then_error_script,
    tool_call_script,
)
from postel_studio.runtime.loop import (
    PROVIDER_TIMEOUT_MESSAGE,
    RETRYING_MESSAGE,
    LoopRuntime,
    ToolCall,
    ToolResult,
)
from postel_studio.runtime.providers import (
    FinishChunk,
    ProviderCapabilities,
    ProviderChunk,
    ProviderError,
    ProviderErrorCode,
    ProviderRequest,
    TextChunk,
    UsageChunk,
)
from postel_studio.runtime.retry import RETRYABLE_PROVIDER_CODES, RetryPolicy
from tests.runtime_tools_util import ScriptedProvider
from tests.runtime_util import make_request

TERMINAL_TYPES = ("run.done", "run.error", "run.cancelled")


# ---------------------------------------------------------------------------
# In-test seams (real implementations, not mocks of the loop)
# ---------------------------------------------------------------------------


class SleepRecorder:
    """Records every backoff delay instead of sleeping (R07 D5)."""

    def __init__(self) -> None:
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)


class FailingExecutor:
    """A real executor that raises for the first ``failures`` calls, then succeeds."""

    def __init__(self, failures: int = 99) -> None:
        self.calls: list[ToolCall] = []
        self._failures = failures

    async def execute(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        if len(self.calls) <= self._failures:
            raise RuntimeError("executor transport failed")
        return ToolResult(content="file body", state="ok", result={"bytes": 9})


class ErrorResultExecutor:
    """A real executor that reports a deterministic tool failure (never raises)."""

    def __init__(self) -> None:
        self.calls: list[ToolCall] = []

    async def execute(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        return ToolResult(content="boom", state="error", result={"error": "boom"})


class FixedGate:
    """A real gate returning one fixed effect (same shape as R03's test gate)."""

    def __init__(self, effect: str) -> None:
        self.effect = effect

    async def check(self, call: ToolCall, policy: Any) -> str:
        return self.effect


class BrokenProvider:
    """A provider that violates the seam (non-``ProviderError``), recorded for request counts."""

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def __init__(self) -> None:
        self.requests = 0

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        self.requests += 1
        raise RuntimeError("this provider never agreed to the ModelProvider contract")


class TimeoutThenProvider:
    """Fails with a raw ``TimeoutError`` once, then serves a script (R07 D4)."""

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def __init__(self, script: tuple[FakeStep, ...]) -> None:
        self._script = script
        self.requests = 0

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        self.requests += 1
        if self.requests == 1:
            return _timed_out_stream()
        return FakeProvider(script=self._script).stream(request)


class AlwaysTimeoutProvider:
    """A provider whose every round times out (normalised-exhaustion path)."""

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def __init__(self) -> None:
        self.requests = 0

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        self.requests += 1
        return _timed_out_stream()


async def _timed_out_stream() -> AsyncIterator[ProviderChunk]:
    raise TimeoutError("read timed out")
    yield  # pragma: no cover - keeps this an async generator


def provider_failure(code: ProviderErrorCode) -> ProviderError:
    """A scripted step that raises a normalised provider error in place (R02's ``FakeStep``)."""
    return ProviderError(code, "scripted provider failure")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def run(runtime: LoopRuntime, request: RunRequest) -> list[AgentRuntimeEvent]:
    async def collect() -> list[AgentRuntimeEvent]:
        return [event async for event in runtime.run(request)]

    return asyncio.run(collect())


def single_terminal(events: list[AgentRuntimeEvent]) -> AgentRuntimeEvent:
    terminals = [event for event in events if event.type in TERMINAL_TYPES]
    assert len(terminals) == 1, [event.type for event in events]
    assert events[-1] is terminals[0], [event.type for event in events]
    return terminals[0]


def tool_request(*, name: str = "fs.read", idempotent: bool = True) -> RunRequest:
    """A request whose one tool descriptor is ``name`` (``idempotent`` per argument)."""
    base = make_request()
    descriptor = ToolDescriptor(
        name=name,
        description="test tool",
        input_schema={"type": "object"},
        category="fs",
        risk="low",
        idempotent=idempotent,
        timeout_ms=1000,
        max_output_bytes=4096,
        source="native",
    )
    return RunRequest(
        run_id=base.run_id,
        thread_id=base.thread_id,
        bot_id=base.bot_id,
        model=base.model,
        system_prompt=base.system_prompt,
        messages=(),
        tools=(descriptor,),
        limits=base.limits,
        approval_policy=base.approval_policy,
        workspace=base.workspace,
    )


def runtime_with(
    provider: Any,
    *,
    retry: RetryPolicy | None = None,
    executor: Any = None,
    gate: Any = None,
    sleep: SleepRecorder | None = None,
) -> LoopRuntime:
    return LoopRuntime(
        provider,
        executor=executor,
        gate=gate,
        retry=retry,
        sleep=sleep,
        rand=lambda: 0.0,
    )


# ---------------------------------------------------------------------------
# A3 — provider errors are retried with a bounded, jittered policy
# ---------------------------------------------------------------------------


def test_provider_rate_limit_is_retried_then_succeeds() -> None:
    """A 429-shaped failure is retried once and the same round then completes (R07 A3)."""
    provider = ScriptedProvider([error_script("provider_rate_limit"), canonical_script()])
    sleep = SleepRecorder()
    events = run(runtime_with(provider, sleep=sleep), make_request())

    assert len(provider.requests) == 2
    assert sleep.delays == [0.5]
    assert [event.type for event in events].count("turn.started") == 1
    terminal = single_terminal(events)
    assert isinstance(terminal, RunDoneEvent) and terminal.reason == "stop"


def test_provider_network_error_is_retried_then_succeeds() -> None:
    """5xx/timeout-shaped ``provider_network`` is retryable too (R07 A3)."""
    provider = ScriptedProvider([error_script("provider_network"), canonical_script()])
    sleep = SleepRecorder()
    events = run(runtime_with(provider, sleep=sleep), make_request())

    assert len(provider.requests) == 2
    assert sleep.delays == [0.5]
    assert isinstance(single_terminal(events), RunDoneEvent)


def test_timeout_is_normalised_and_retried_then_succeeds() -> None:
    """A raw seam ``TimeoutError`` is normalised to ``provider_network`` and retried (R07 D4)."""
    provider = TimeoutThenProvider(canonical_script())
    sleep = SleepRecorder()
    events = run(runtime_with(provider, sleep=sleep), make_request())

    assert provider.requests == 2
    assert sleep.delays == [0.5]
    assert isinstance(single_terminal(events), RunDoneEvent)


def test_timeout_exhaustion_surfaces_the_normalised_provider_error() -> None:
    """When retries run out, a raw timeout surfaces as ``run.error(provider_network)`` (R07 D4)."""
    provider = AlwaysTimeoutProvider()
    events = run(runtime_with(provider, sleep=SleepRecorder()), make_request())

    assert provider.requests == 3
    terminal = single_terminal(events)
    assert isinstance(terminal, RunErrorEvent)
    assert terminal.code == "provider_network"
    assert terminal.message == PROVIDER_TIMEOUT_MESSAGE


@pytest.mark.parametrize("code", ["provider_auth", "provider_context", "provider_invalid"])
def test_non_retryable_provider_errors_are_not_retried(code: str) -> None:
    """Only rate-limit/network are retryable; credential/context/protocol failures are final."""
    provider = ScriptedProvider([error_script(code)])  # type: ignore[arg-type]
    sleep = SleepRecorder()
    events = run(runtime_with(provider, sleep=sleep), make_request())

    assert len(provider.requests) == 1
    assert sleep.delays == []
    terminal = single_terminal(events)
    assert isinstance(terminal, RunErrorEvent)
    assert terminal.code == code


def test_unexpected_provider_exception_is_not_retried() -> None:
    """A seam-violating provider is ``provider_invalid``; retrying a bug cannot help."""
    provider = BrokenProvider()
    sleep = SleepRecorder()
    events = run(runtime_with(provider, sleep=sleep), make_request())

    assert provider.requests == 1
    assert sleep.delays == []
    terminal = single_terminal(events)
    assert isinstance(terminal, RunErrorEvent)
    assert terminal.code == "provider_invalid"


def test_retry_exhaustion_surfaces_the_normalised_provider_error() -> None:
    """Three attempts, two backoffs, then one `run.error` carrying the provider's own code."""
    provider = ScriptedProvider(
        [
            error_script("provider_rate_limit"),
            error_script("provider_rate_limit"),
            error_script("provider_rate_limit"),
        ]
    )
    sleep = SleepRecorder()
    events = run(runtime_with(provider, sleep=sleep), make_request())

    assert len(provider.requests) == 3
    assert sleep.delays == [0.5, 1.0]
    terminal = single_terminal(events)
    assert isinstance(terminal, RunErrorEvent)
    assert terminal.code == "provider_rate_limit"


# ---------------------------------------------------------------------------
# A3/D3 — retry safety boundaries
# ---------------------------------------------------------------------------


def test_mid_stream_failure_is_not_retried() -> None:
    """A retry after consumer-visible text would duplicate the stream, so it must not happen."""
    provider = ScriptedProvider([partial_then_error_script("provider_network")])
    sleep = SleepRecorder()
    events = run(runtime_with(provider, sleep=sleep), make_request())

    assert len(provider.requests) == 1
    assert sleep.delays == []
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "text.delta",
        "run.error",
    ]


def test_retry_is_disabled_after_a_tool_call_executed() -> None:
    """Doc 16 §3: once a tool executed in the run, a provider failure is surfaced, not retried."""
    provider = ScriptedProvider(
        [tool_call_script(), error_script("provider_rate_limit"), canonical_script()]
    )
    executor = FailingExecutor(failures=0)
    gate = FixedGate("always_allow")
    sleep = SleepRecorder()
    events = run(runtime_with(provider, executor=executor, gate=gate, sleep=sleep), tool_request())

    assert len(provider.requests) == 2, "a retry happened after a tool executed"
    assert sleep.delays == []
    terminal = single_terminal(events)
    assert isinstance(terminal, RunErrorEvent)
    assert terminal.code == "provider_rate_limit"


def test_retried_attempt_usage_is_not_double_counted() -> None:
    """A failed attempt's usage is discarded; the retry supersedes the round (R07 D6)."""
    failed_attempt: tuple[FakeStep, ...] = (
        UsageChunk(usage=Usage(prompt_tokens=5, completion_tokens=2)),
        provider_failure("provider_rate_limit"),
    )
    retried_attempt: tuple[FakeStep, ...] = (
        UsageChunk(usage=Usage(prompt_tokens=10, completion_tokens=2)),
        TextChunk(delta="recovered"),
        FinishChunk(reason="stop"),
    )
    provider = ScriptedProvider([failed_attempt, retried_attempt])
    events = run(runtime_with(provider, sleep=SleepRecorder()), make_request())

    usage_events = [event for event in events if event.type == "usage"]
    assert [(event.prompt_tokens, event.completion_tokens) for event in usage_events] == [  # type: ignore[union-attr]
        (10, 2)
    ]
    turn_done = [event for event in events if event.type == "turn.done"]
    assert turn_done[-1].usage == Usage(prompt_tokens=10, completion_tokens=2)  # type: ignore[union-attr]
    assert isinstance(single_terminal(events), RunDoneEvent)


# ---------------------------------------------------------------------------
# A3 — the arithmetic itself
# ---------------------------------------------------------------------------


def test_retry_delays_use_jittered_exponential_backoff() -> None:
    """Delays double per failed attempt and only ever grow with jitter (R07 D5)."""
    plain = RetryPolicy()
    assert plain.delay(1, rand=lambda: 0.0) == 0.5
    assert plain.delay(2, rand=lambda: 0.0) == 1.0
    assert plain.delay(3, rand=lambda: 0.0) == 2.0
    assert plain.delay(1, rand=lambda: 1.0) == pytest.approx(0.625)
    assert plain.delay(2, rand=lambda: 1.0) == pytest.approx(1.25)
    # The cap applies after jitter too.
    capped = RetryPolicy(base_delay=5.0, max_delay=6.0)
    assert capped.delay(3, rand=lambda: 1.0) == 6.0
    assert capped.delay(3, rand=lambda: 0.0) == 6.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"provider_max_attempts": 0},
        {"tool_max_attempts": 0},
        {"base_delay": 0.0},
        {"max_delay": 0.0},
        {"base_delay": 2.0, "max_delay": 1.0},
        {"jitter": -0.1},
        {"jitter": 1.5},
    ],
)
def test_retry_policy_rejects_impossible_values(kwargs: dict[str, Any]) -> None:
    """An impossible policy must fail at construction, not deep inside a run (R07 D5)."""
    with pytest.raises(ValueError):
        RetryPolicy(**kwargs)


def test_retry_policy_retryable_codes_are_the_provider_transient_set() -> None:
    """The retryable set is exactly doc 16 §3's 429/5xx vocabulary, inside the closed namespace."""
    assert frozenset({"provider_rate_limit", "provider_network"}) == RETRYABLE_PROVIDER_CODES
    assert set(PROVIDER_ERROR_CODES) >= RETRYABLE_PROVIDER_CODES
    policy = RetryPolicy()
    assert policy.should_retry_provider(1, "provider_rate_limit") is True
    assert policy.should_retry_provider(2, "provider_network") is True
    assert policy.should_retry_provider(3, "provider_rate_limit") is False
    assert policy.should_retry_provider(1, "provider_auth") is False
    assert policy.should_retry_tool(1) is True
    assert policy.should_retry_tool(2) is False
    for bad in (0, -1):
        with pytest.raises(ValueError):
            policy.delay(bad)
        with pytest.raises(ValueError):
            policy.should_retry_provider(bad, "provider_network")
        with pytest.raises(ValueError):
            policy.should_retry_tool(bad)


# ---------------------------------------------------------------------------
# A4/D9 — tool retries are opt-in by descriptor and bounded
# ---------------------------------------------------------------------------


def test_idempotent_tool_is_retried_when_the_executor_raises() -> None:
    """An idempotent descriptor + a raised executor failure is retried once (R07 D9)."""
    provider = ScriptedProvider([tool_call_script(), canonical_script()])
    executor = FailingExecutor(failures=1)
    sleep = SleepRecorder()
    events = run(
        runtime_with(provider, executor=executor, gate=FixedGate("always_allow"), sleep=sleep),
        tool_request(),
    )

    assert len(executor.calls) == 2
    assert sleep.delays == [0.5]
    assert [event.state for event in events if isinstance(event, ToolDoneEvent)] == ["ok"]
    assert isinstance(single_terminal(events), RunDoneEvent)


def test_a_retried_tool_call_publishes_tool_updated() -> None:
    """C11 / D06 F3: the retry transition is the one mid-flight state change a tool call has.

    D06 found `agent.tool.updated` registered but never constructed outside `runtime/stub.py`, so a
    subscriber waited forever. The loop now emits one `tool.updated` per retried attempt — the
    window where the card would otherwise say `running` through the whole jittered backoff — and
    the terminal event is still exactly one `tool.done`.
    """
    provider = ScriptedProvider([tool_call_script(), canonical_script()])
    executor = FailingExecutor(failures=1)
    sleep = SleepRecorder()
    events = run(
        runtime_with(provider, executor=executor, gate=FixedGate("always_allow"), sleep=sleep),
        tool_request(),
    )

    kinds = [event.type for event in events]
    assert kinds.count("tool.updated") == 1, kinds
    started = kinds.index("tool.started")
    updated = kinds.index("tool.updated")
    done = kinds.index("tool.done")
    # The update belongs between the attempt that failed and the terminal state — not before the
    # call started and not after it finished.
    assert started < updated < done, kinds
    event = next(event for event in events if isinstance(event, ToolUpdatedEvent))
    assert event.state == "running"
    assert event.output == RETRYING_MESSAGE
    assert event.call_id and event.name == "fs.read"
    # **One** update for **one** retry: the bounded budget (two attempts) must not turn into a
    # per-millisecond progress stream.
    assert sleep.delays == [0.5]


def test_non_idempotent_tool_is_not_retried() -> None:
    """A descriptor without ``idempotent`` is never retried, even on an executor failure."""
    provider = ScriptedProvider([tool_call_script(name="fs.patch"), canonical_script()])
    executor = FailingExecutor()
    sleep = SleepRecorder()
    events = run(
        runtime_with(provider, executor=executor, gate=FixedGate("always_allow"), sleep=sleep),
        tool_request(name="fs.patch", idempotent=False),
    )

    assert len(executor.calls) == 1
    assert sleep.delays == []
    done = [event for event in events if isinstance(event, ToolDoneEvent)]
    assert [event.state for event in done] == ["error"]
    assert isinstance(single_terminal(events), RunDoneEvent)


def test_tool_retry_exhaustion_becomes_one_error_result() -> None:
    """The tool budget is bounded: two attempts, then one error result fed back to the model."""
    provider = ScriptedProvider([tool_call_script(), canonical_script()])
    executor = FailingExecutor()
    sleep = SleepRecorder()
    events = run(
        runtime_with(provider, executor=executor, gate=FixedGate("always_allow"), sleep=sleep),
        tool_request(),
    )

    assert len(executor.calls) == 2
    assert sleep.delays == [0.5]
    done = [event for event in events if isinstance(event, ToolDoneEvent)]
    assert [event.state for event in done] == ["error"]
    assert isinstance(single_terminal(events), RunDoneEvent)


def test_a_returned_error_result_is_not_retried() -> None:
    """A tool-reported ``error`` is deterministic data; retrying it would fabricate a call."""
    provider = ScriptedProvider([tool_call_script(), canonical_script()])
    executor = ErrorResultExecutor()
    sleep = SleepRecorder()
    events = run(
        runtime_with(provider, executor=executor, gate=FixedGate("always_allow"), sleep=sleep),
        tool_request(),
    )

    assert len(executor.calls) == 1
    assert sleep.delays == []
    assert isinstance(single_terminal(events), RunDoneEvent)


def test_unknown_tool_call_is_not_retried() -> None:
    """A call the request did not offer has no descriptor, so no retry contract exists."""
    provider = ScriptedProvider([tool_call_script(name="nope", arguments="{}"), canonical_script()])
    executor = FailingExecutor()
    sleep = SleepRecorder()
    events = run(
        runtime_with(provider, executor=executor, gate=FixedGate("always_allow"), sleep=sleep),
        tool_request(),
    )

    assert len(executor.calls) == 1
    assert sleep.delays == []
    assert isinstance(single_terminal(events), RunDoneEvent)


def test_denied_tool_call_is_not_retried() -> None:
    """A denied call never reaches the executor, so there is nothing to retry."""
    provider = ScriptedProvider([tool_call_script(), canonical_script()])
    executor = FailingExecutor()
    gate = FixedGate("deny")
    sleep = SleepRecorder()
    events = run(runtime_with(provider, executor=executor, gate=gate, sleep=sleep), tool_request())

    assert executor.calls == []
    assert sleep.delays == []
    done = [event for event in events if isinstance(event, ToolDoneEvent)]
    assert [event.state for event in done] == ["denied"]
    assert isinstance(single_terminal(events), RunDoneEvent)
