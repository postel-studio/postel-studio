"""R03 · the turn loop end-to-end with the fake provider and a real in-test executor.

Everything here drives :class:`postel_studio.runtime.LoopRuntime` through its real seams: the
scripted (deterministic) :class:`FakeProvider`, a real in-test :class:`ToolExecutor` that records
calls and returns real :class:`ToolResult`s, and real in-test :class:`ApprovalGate`s. The loop
itself is never mocked — these tests are the R03 acceptance
(see ``docs/design/issues/R03-turn-loop.md``).

Event-order constants are asserted explicitly (not as subsets) because "roughly in order" is exactly
the kind of test that lets a duplicated terminal or a dropped `text.done` through.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import FrozenInstanceError, replace
from typing import Any, assert_type

import pytest

from postel_studio.runtime import (
    DEFAULT_CAPABILITIES,
    AgentRuntime,
    AgentRuntimeEvent,
    ApprovalEffect,
    ApprovalPolicy,
    FakeProvider,
    FinishChunk,
    LoopRuntime,
    Message,
    ProviderCapabilities,
    ProviderChunk,
    ProviderError,
    ProviderErrorCode,
    ProviderRequest,
    RunDoneEvent,
    RunErrorEvent,
    RunRequest,
    TextChunk,
    ThinkingChunk,
    ToolCall,
    ToolCallChunk,
    ToolCallRef,
    ToolResult,
    ToolStartedEvent,
    Usage,
    UsageChunk,
    canonical_script,
    empty_stream_script,
    error_script,
    parallel_tool_call_script,
    partial_then_error_script,
    tool_call_script,
)
from postel_studio.runtime.fake import FAKE_ERROR_MESSAGE, FakeStep
from postel_studio.runtime.loop import (
    DENIED_MESSAGE,
    FAILED_MESSAGE,
    INVALID_ARGUMENTS_MESSAGE,
    NO_EXECUTOR_MESSAGE,
    TRUNCATION_MARKER,
)
from tests.runtime_util import make_request

TERMINAL_TYPES = ("run.done", "run.error", "run.cancelled")


# ---------------------------------------------------------------------------
# In-test seam implementations (real objects, not mocks of the loop)
# ---------------------------------------------------------------------------


class SequencedProvider:
    """A real ``ModelProvider``: each round serves the next script and records the request."""

    def __init__(self, scripts: Sequence[tuple[FakeStep, ...]]) -> None:
        self._scripts = list(scripts)
        self.requests: list[ProviderRequest] = []
        self.capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        self.requests.append(request)
        if not self._scripts:
            raise AssertionError("SequencedProvider ran out of scripts")
        return FakeProvider(script=self._scripts.pop(0)).stream(request)


class RepeatingProvider:
    """A real ``ModelProvider`` that serves the same script for every round (limit tests)."""

    def __init__(self, script: tuple[FakeStep, ...]) -> None:
        self._script = script
        self.capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        return FakeProvider(script=self._script).stream(request)


class BrokenProvider:
    """A provider that violates the seam by raising ``RuntimeError`` (A3's last sentence)."""

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def __init__(self) -> None:
        self.requests: list[ProviderRequest] = []

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        self.requests.append(request)
        raise RuntimeError("this provider never agreed to the ModelProvider contract")


class RecordingExecutor:
    """A real executor: records the calls it receives and returns one scripted result."""

    def __init__(self, result: ToolResult | None = None) -> None:
        self.result = (
            result
            if result is not None
            else ToolResult(content="file body", state="ok", result={"bytes": 9})
        )
        self.calls: list[ToolCall] = []

    async def execute(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        return self.result


class AbortingExecutor:
    """A real executor that requests cancellation while the tool is in flight (R07 D1)."""

    def __init__(self, run_id: str) -> None:
        self._run_id = run_id
        self.runtime: LoopRuntime | None = None
        self.calls: list[ToolCall] = []

    async def execute(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        assert self.runtime is not None
        await self.runtime.abort(self._run_id)
        return ToolResult(content="done anyway", state="ok")


class RaisingExecutor:
    """An executor whose tool blows up; the loop must turn that into an error result."""

    async def execute(self, call: ToolCall) -> ToolResult:
        raise RuntimeError("tool exploded")


class FixedGate:
    """A real gate returning one fixed effect and recording the calls it was asked about."""

    def __init__(self, effect: ApprovalEffect) -> None:
        self.effect = effect
        self.calls: list[ToolCall] = []

    async def check(self, call: ToolCall, policy: ApprovalPolicy) -> ApprovalEffect:
        self.calls.append(call)
        return self.effect


class RaisingGate:
    """A gate that raises; the loop must fail closed, never execute."""

    async def check(self, call: ToolCall, policy: ApprovalPolicy) -> ApprovalEffect:
        raise RuntimeError("gate exploded")


class FakeClock:
    """Injected monotonic clock so the wall-clock stop is deterministic."""

    def __init__(self, values: Sequence[float]) -> None:
        self._values = iter(values)

    def __call__(self) -> float:
        return next(self._values)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def collect(runtime: LoopRuntime, request: RunRequest) -> list[AgentRuntimeEvent]:
    return [event async for event in runtime.run(request)]


def run(runtime: LoopRuntime, request: RunRequest) -> list[AgentRuntimeEvent]:
    return asyncio.run(collect(runtime, request))


def assert_single_terminal(events: list[AgentRuntimeEvent]) -> AgentRuntimeEvent:
    """Every path ends with exactly one terminal event, and nothing follows it (A4)."""
    terminals = [event for event in events if event.type in TERMINAL_TYPES]
    assert len(terminals) == 1, (
        f"expected exactly one terminal event, got {[e.type for e in events]}"
    )
    assert events[-1] is terminals[0], f"terminal event is not last: {[e.type for e in events]}"
    return terminals[0]


def with_limits(
    request: RunRequest,
    *,
    max_turns: int = 4,
    max_tokens: int = 1000,
    wall_clock_seconds: float = 30.0,
    max_tool_output_bytes: int = 4096,
) -> RunRequest:
    limits = replace(
        request.limits,
        max_turns=max_turns,
        max_tokens=max_tokens,
        wall_clock_seconds=wall_clock_seconds,
        max_tool_output_bytes=max_tool_output_bytes,
    )
    return replace(request, limits=limits)


def plain_text_script(text: str = "hello") -> tuple[FakeStep, ...]:
    return (TextChunk(delta=text), FinishChunk(reason="stop"))


def single_tool_script(
    *,
    arguments: str = '{"path": "README.md"}',
    call_id: str = "call_1",
    name: str = "fs.read",
) -> tuple[FakeStep, ...]:
    return (
        ToolCallChunk(index=0, id=call_id, name=name, arguments_delta=arguments),
        FinishChunk(reason="tool_calls"),
    )


def tool_script_with_usage(usage: Usage) -> tuple[FakeStep, ...]:
    """One tool call plus provider-reported usage; the round continues to a second turn."""
    return (
        ToolCallChunk(
            index=0, id="call_1", name="fs.read", arguments_delta='{"path": "README.md"}'
        ),
        UsageChunk(usage=usage),
        FinishChunk(reason="tool_calls"),
    )


def tool_round_trip(
    *,
    gate: Any = None,
    executor: Any = None,
    second_script: tuple[FakeStep, ...] | None = None,
    request: RunRequest | None = None,
) -> tuple[SequencedProvider, list[AgentRuntimeEvent], Any, RunRequest]:
    """Run a two-turn tool round trip and return provider, events, executor, request."""
    resolved_request = make_request() if request is None else request
    provider = SequencedProvider([tool_call_script(), second_script or canonical_script()])
    resolved_executor = RecordingExecutor() if executor is None else executor
    resolved_gate = FixedGate("always_allow") if gate is None else gate
    runtime = LoopRuntime(provider, executor=resolved_executor, gate=resolved_gate)
    events = run(runtime, resolved_request)
    return provider, events, resolved_executor, resolved_request


# ---------------------------------------------------------------------------
# A1 / D2 — one prompt streams end-to-end
# ---------------------------------------------------------------------------


def test_one_prompt_streams_end_to_end_with_the_fake_provider() -> None:
    """R03-A1: a `RunRequest` produces the documented stream and a normal `run.done`."""
    events = run(LoopRuntime(FakeProvider(script=canonical_script())), make_request())
    terminal = assert_single_terminal(events)
    assert isinstance(terminal, RunDoneEvent)
    assert terminal.reason == "stop"
    text_done = [event for event in events if event.type == "text.done"]
    assert len(text_done) == 1
    assert text_done[0].text == "fake reply"  # type: ignore[union-attr]
    assert "".join(event.delta for event in events if event.type == "text.delta") == "fake reply"  # type: ignore[union-attr]


def test_event_order_matches_the_frozen_per_turn_order() -> None:
    """D2: the exact event order, including `usage` between `text.done` and `turn.done`."""
    events = run(LoopRuntime(FakeProvider(script=canonical_script())), make_request())
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "thinking.delta",
        "text.delta",
        "text.delta",
        "text.done",
        "usage",
        "turn.done",
        "run.done",
    ]
    started = events[0]
    assert started.bot_id == "bot-1"  # type: ignore[union-attr]
    assert started.provider == "openai_chat"  # type: ignore[union-attr]
    assert started.model == "stub-model"  # type: ignore[union-attr]


def test_streams_text_and_thinking_in_wire_order() -> None:
    """A1: deltas are relayed in provider wire order, interleaved exactly as they arrive."""
    script = (
        ThinkingChunk(delta="first "),
        TextChunk(delta="answer "),
        ThinkingChunk(delta="second"),
        TextChunk(delta="text"),
        FinishChunk(reason="stop"),
    )
    events = run(LoopRuntime(FakeProvider(script=script)), make_request())
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "thinking.delta",
        "text.delta",
        "thinking.delta",
        "text.delta",
        "text.done",
        "turn.done",
        "run.done",
    ]
    assert events[2].delta == "first "  # type: ignore[union-attr]
    assert events[3].delta == "answer "  # type: ignore[union-attr]
    assert events[6].text == "answer text"  # type: ignore[union-attr]


def test_every_event_carries_the_request_ids() -> None:
    """The loop propagates ids to every event exactly like the R01 stub (A1 contract parity)."""
    events = run(LoopRuntime(FakeProvider(script=canonical_script())), make_request())
    assert [(event.run_id, event.thread_id) for event in events] == [("run-1", "thread-1")] * len(
        events
    )


def test_finish_without_text_still_closes_the_round() -> None:
    """D10: a finish-only round emits `text.done("")`, not a silently missing round close."""
    events = run(LoopRuntime(FakeProvider(script=empty_stream_script())), make_request())
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "text.done",
        "turn.done",
        "run.done",
    ]
    assert events[2].text == ""  # type: ignore[union-attr]
    turn_done = events[3]
    assert turn_done.finish_reason == "stop"  # type: ignore[union-attr]
    assert turn_done.usage is None  # type: ignore[union-attr]
    assert_single_terminal(events)


def test_usage_after_finish_is_kept_and_cumulative() -> None:
    """D2/D9: trailing usage is kept; `usage` is the run total, turn.done is the round."""
    round_one = (
        ToolCallChunk(
            index=0, id="call_1", name="fs.read", arguments_delta='{"path": "README.md"}'
        ),
        UsageChunk(usage=Usage(prompt_tokens=10, completion_tokens=2)),
        FinishChunk(reason="tool_calls"),
    )
    round_two = (
        TextChunk(delta="done"),
        FinishChunk(reason="stop"),
        UsageChunk(usage=Usage(prompt_tokens=20, completion_tokens=5)),
    )
    provider = SequencedProvider([round_one, round_two])
    runtime = LoopRuntime(provider, executor=RecordingExecutor(), gate=FixedGate("always_allow"))
    events = run(runtime, make_request())
    usage_events = [event for event in events if event.type == "usage"]
    assert [(e.prompt_tokens, e.completion_tokens) for e in usage_events] == [  # type: ignore[union-attr]
        (10, 2),
        (30, 7),
    ]
    turn_done = [event for event in events if event.type == "turn.done"]
    assert turn_done[0].usage == Usage(prompt_tokens=10, completion_tokens=2)  # type: ignore[union-attr]
    assert turn_done[1].usage == Usage(prompt_tokens=20, completion_tokens=5)  # type: ignore[union-attr]
    assert_single_terminal(events)


def test_round_without_usage_has_no_usage_events_and_none_on_turn_done() -> None:
    """D9: no provider usage ⇒ no `usage` event and `turn.done.usage is None` (never invented)."""
    events = run(LoopRuntime(FakeProvider(script=plain_text_script())), make_request())
    assert [event.type for event in events].count("usage") == 0
    turn_done = next(event for event in events if event.type == "turn.done")
    assert turn_done.usage is None  # type: ignore[union-attr]


def test_last_usage_chunk_wins() -> None:
    """D9: several usage chunks in one round — the last one is the round's accounting."""
    script = (
        UsageChunk(usage=Usage(prompt_tokens=1, completion_tokens=1)),
        TextChunk(delta="x"),
        UsageChunk(usage=Usage(prompt_tokens=2, completion_tokens=3)),
        FinishChunk(reason="stop"),
    )
    events = run(LoopRuntime(FakeProvider(script=script)), make_request())
    usage = next(event for event in events if event.type == "usage")
    assert (usage.prompt_tokens, usage.completion_tokens) == (2, 3)  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# A3 — provider errors are normalised, never swallowed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "code",
    [
        "provider_auth",
        "provider_rate_limit",
        "provider_context",
        "provider_network",
        "provider_invalid",
    ],
)
def test_provider_error_before_first_chunk_is_a_normalised_run_error(
    code: ProviderErrorCode,
) -> None:
    """A3: every normalised provider code survives the loop as the terminal `run.error.code`."""
    events = run(LoopRuntime(FakeProvider(script=error_script(code))), make_request())
    assert [event.type for event in events] == ["run.started", "turn.started", "run.error"]
    error = events[-1]
    assert isinstance(error, RunErrorEvent)
    assert error.code == code
    assert error.message == FAKE_ERROR_MESSAGE
    assert_single_terminal(events)


def test_provider_error_mid_stream_emits_no_text_done() -> None:
    """A3: a mid-stream failure keeps the relayed delta but closes no round."""
    events = run(
        LoopRuntime(FakeProvider(script=partial_then_error_script("provider_network"))),
        make_request(),
    )
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "text.delta",
        "run.error",
    ]
    assert events[-1].code == "provider_network"  # type: ignore[union-attr]
    assert "text.done" not in [event.type for event in events]
    assert "turn.done" not in [event.type for event in events]
    assert_single_terminal(events)


def test_provider_error_after_usage_keeps_no_turn_done() -> None:
    """A3: usage already reported does not turn an interrupted round into a completed one."""
    script = (
        TextChunk(delta="part"),
        UsageChunk(usage=Usage(prompt_tokens=5, completion_tokens=2)),
        ProviderError("provider_network", "connection lost"),
    )
    events = run(LoopRuntime(FakeProvider(script=script)), make_request())
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "text.delta",
        "run.error",
    ]
    assert_single_terminal(events)


def test_unexpected_provider_exception_is_normalised_to_provider_invalid() -> None:
    """A3: a seam-violating provider still ends the stream with one normalised `run.error`."""
    events = run(LoopRuntime(BrokenProvider()), make_request())
    assert [event.type for event in events] == ["run.started", "turn.started", "run.error"]
    error = events[-1]
    assert isinstance(error, RunErrorEvent)
    assert error.code == "provider_invalid"
    assert "contract" not in error.message  # static, safe message
    assert_single_terminal(events)


# ---------------------------------------------------------------------------
# A4 / D6 — ambiguous and empty streams
# ---------------------------------------------------------------------------


def test_empty_stream_is_provider_invalid() -> None:
    """A provider stream with no chunk at all cannot be a completed turn."""
    events = run(LoopRuntime(FakeProvider(script=())), make_request())
    assert [event.type for event in events] == ["run.started", "turn.started", "run.error"]
    assert events[-1].code == "provider_invalid"  # type: ignore[union-attr]
    assert_single_terminal(events)


def test_stream_without_finish_is_provider_invalid() -> None:
    """D6: a stream that ends without a finish chunk is `provider_invalid`, not an implicit stop."""
    events = run(LoopRuntime(FakeProvider(script=(TextChunk(delta="hi"),))), make_request())
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "text.delta",
        "run.error",
    ]
    assert events[-1].code == "provider_invalid"  # type: ignore[union-attr]


def test_duplicate_finish_is_provider_invalid() -> None:
    """D6: exactly one finish chunk per round."""
    script = (TextChunk(delta="hi"), FinishChunk(reason="stop"), FinishChunk(reason="stop"))
    events = run(LoopRuntime(FakeProvider(script=script)), make_request())
    assert events[-1].type == "run.error"
    assert events[-1].code == "provider_invalid"  # type: ignore[union-attr]


def test_content_after_finish_is_provider_invalid() -> None:
    """D6: content after the finish chunk would silently extend a closed round."""
    script = (FinishChunk(reason="stop"), TextChunk(delta="late"))
    events = run(LoopRuntime(FakeProvider(script=script)), make_request())
    assert [event.type for event in events] == ["run.started", "turn.started", "run.error"]
    assert events[-1].code == "provider_invalid"  # type: ignore[union-attr]


def test_tool_calls_without_calls_is_provider_invalid() -> None:
    """D6: a `tool_calls` finish with no assembled call is a provider lie, not an empty round."""
    events = run(
        LoopRuntime(FakeProvider(script=(FinishChunk(reason="tool_calls"),))), make_request()
    )
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "text.done",
        "turn.done",
        "run.error",
    ]
    assert events[-1].code == "provider_invalid"  # type: ignore[union-attr]
    assert_single_terminal(events)


def test_finish_length_ends_with_max_tokens() -> None:
    """D6: the provider truncating the answer is the token limit being hit."""
    events = run(LoopRuntime(FakeProvider(script=(FinishChunk(reason="length"),))), make_request())
    terminal = assert_single_terminal(events)
    assert isinstance(terminal, RunDoneEvent)
    assert terminal.reason == "max_tokens"


def test_finish_error_is_provider_invalid() -> None:
    """D6: a provider-reported error finish is normalised, never treated as a normal stop."""
    events = run(LoopRuntime(FakeProvider(script=(FinishChunk(reason="error"),))), make_request())
    terminal = assert_single_terminal(events)
    assert isinstance(terminal, RunErrorEvent)
    assert terminal.code == "provider_invalid"


def test_finish_cancelled_is_run_cancelled() -> None:
    """D6: a provider-reported cancellation is a cancellation terminal, not a normal stop."""
    events = run(
        LoopRuntime(FakeProvider(script=(FinishChunk(reason="cancelled"),))), make_request()
    )
    terminal = assert_single_terminal(events)
    assert terminal.type == "run.cancelled"
    assert terminal.reason == "provider"  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# A2 — the tool round trip
# ---------------------------------------------------------------------------


def test_two_turn_tool_round_trip_through_the_injected_executor() -> None:
    """R03-A2: the acceptance proof — a call assembled, executed, fed back, then a second turn."""
    provider, events, executor, _ = tool_round_trip()
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "text.done",
        "turn.done",
        "tool.started",
        "tool.done",
        "turn.started",
        "thinking.delta",
        "text.delta",
        "text.delta",
        "text.done",
        "usage",
        "turn.done",
        "run.done",
    ]
    assert [event.index for event in events if event.type == "turn.started"] == [0, 1]  # type: ignore[union-attr]
    assert [event.finish_reason for event in events if event.type == "turn.done"] == [  # type: ignore[union-attr]
        "tool_calls",
        "stop",
    ]
    assert len(executor.calls) == 1
    call = executor.calls[0]
    assert (call.call_id, call.name, call.arguments) == (
        "call_1",
        "fs.read",
        '{"path": "README.md"}',
    )
    assert call.input == {"path": "README.md"}
    assert call.tool is not None and call.tool.name == "fs.read"
    tool_started = next(event for event in events if event.type == "tool.started")
    assert tool_started.input == {"path": "README.md"}  # type: ignore[union-attr]
    tool_done = next(event for event in events if event.type == "tool.done")
    assert tool_done.state == "ok"  # type: ignore[union-attr]
    assert tool_done.result == {"bytes": 9}  # type: ignore[union-attr]
    assert len(provider.requests) == 2
    assert_single_terminal(events)


def test_tool_history_is_replayed_to_the_next_round() -> None:
    """A2/D3: the next round sees the assistant `tool_calls` and every tool result."""
    provider, events, _, _ = tool_round_trip()
    assert_single_terminal(events)
    history = provider.requests[1].messages
    assert history[1] == Message(
        role="assistant",
        content="",
        tool_calls=(ToolCallRef(id="call_1", name="fs.read", arguments='{"path": "README.md"}'),),
    )
    assert history[2] == Message(
        role="tool",
        content="file body",
        tool_call_id="call_1",
        name="fs.read",
    )


def test_parallel_calls_execute_in_index_order() -> None:
    """A2: parallel tool calls become two calls executed in provider `index` order."""
    provider = SequencedProvider([parallel_tool_call_script(), canonical_script()])
    executor = RecordingExecutor()
    runtime = LoopRuntime(provider, executor=executor, gate=FixedGate("always_allow"))
    events = run(runtime, make_request())
    assert [call.call_id for call in executor.calls] == ["call_1", "call_2"]
    assert [call.input["path"] for call in executor.calls] == ["a.txt", "b.txt"]
    started = [event.call_id for event in events if isinstance(event, ToolStartedEvent)]
    assert started == ["call_1", "call_2"]
    tool_messages = [message for message in provider.requests[1].messages if message.role == "tool"]
    assert [message.tool_call_id for message in tool_messages] == ["call_1", "call_2"]
    assert_single_terminal(events)


def test_tool_call_without_arguments_gets_an_empty_input() -> None:
    """D4: an empty argument string is the wire form of "no arguments", not a parse error."""
    provider = SequencedProvider([single_tool_script(arguments=""), canonical_script()])
    executor = RecordingExecutor()
    runtime = LoopRuntime(provider, executor=executor, gate=FixedGate("always_allow"))
    events = run(runtime, make_request())
    assert executor.calls[0].input == {}
    tool_done = next(event for event in events if event.type == "tool.done")
    assert tool_done.state == "ok"  # type: ignore[union-attr]
    assert_single_terminal(events)


@pytest.mark.parametrize("arguments", ["{not json", "[1, 2]", '"text"'])
def test_invalid_tool_arguments_become_an_error_result(arguments: str) -> None:
    """D4: a non-object argument payload is a tool error, never handed to the executor."""
    provider = SequencedProvider([single_tool_script(arguments=arguments), canonical_script()])
    executor = RecordingExecutor()
    runtime = LoopRuntime(provider, executor=executor, gate=FixedGate("always_allow"))
    events = run(runtime, make_request())
    assert executor.calls == []
    tool_done = next(event for event in events if event.type == "tool.done")
    assert tool_done.state == "error"  # type: ignore[union-attr]
    tool_message = next(
        message for message in provider.requests[1].messages if message.role == "tool"
    )
    assert tool_message.content == INVALID_ARGUMENTS_MESSAGE
    assert_single_terminal(events)


def test_incomplete_tool_call_is_provider_invalid() -> None:
    """R02 D4/R03 D6: a call without an id (or name) is a provider lie, not an empty round."""
    script = (ToolCallChunk(index=0, arguments_delta="{}"), FinishChunk(reason="tool_calls"))
    runtime = LoopRuntime(
        FakeProvider(script=script), executor=RecordingExecutor(), gate=FixedGate("always_allow")
    )
    events = run(runtime, make_request())
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "text.done",
        "turn.done",
        "run.error",
    ]
    assert events[-1].code == "provider_invalid"  # type: ignore[union-attr]
    assert_single_terminal(events)


def test_executor_exception_becomes_an_error_result() -> None:
    """D4: a tool failure is data for the model; the run continues instead of dangling."""
    provider = SequencedProvider([tool_call_script(), canonical_script()])
    runtime = LoopRuntime(provider, executor=RaisingExecutor(), gate=FixedGate("always_allow"))
    events = run(runtime, make_request())
    tool_done = next(event for event in events if event.type == "tool.done")
    assert tool_done.state == "error"  # type: ignore[union-attr]
    assert tool_done.result == {"error": FAILED_MESSAGE}  # type: ignore[union-attr]
    assert_single_terminal(events)
    assert events[-1].type == "run.done"


def test_tool_output_is_truncated_to_the_byte_limit() -> None:
    """D4: the fed-back tool content is capped at `limits.max_tool_output_bytes`, with a marker."""
    provider = SequencedProvider([tool_call_script(), canonical_script()])
    executor = RecordingExecutor(
        ToolResult(content="0123456789abcdef", state="ok", result={"bytes": 16})
    )
    runtime = LoopRuntime(provider, executor=executor, gate=FixedGate("always_allow"))
    request = with_limits(make_request(), max_tool_output_bytes=8)
    events = run(runtime, request)
    tool_message = next(
        message for message in provider.requests[1].messages if message.role == "tool"
    )
    assert tool_message.content == "01234567" + TRUNCATION_MARKER
    # The structured result surfaced on tool.done is not truncated (it is the tool's own payload).
    tool_done = next(event for event in events if event.type == "tool.done")
    assert tool_done.result == {"bytes": 16}  # type: ignore[union-attr]
    assert_single_terminal(events)


# ---------------------------------------------------------------------------
# A7 — fail-closed executor / approval seams
# ---------------------------------------------------------------------------


def test_denied_tool_never_executes() -> None:
    """R03-A7: `deny` answers the call without a tool.started and without touching the executor."""
    executor = RecordingExecutor()
    provider, events, _, _ = tool_round_trip(gate=FixedGate("deny"), executor=executor)
    assert executor.calls == []
    assert "tool.started" not in [event.type for event in events]
    tool_done = next(event for event in events if event.type == "tool.done")
    assert tool_done.state == "denied"  # type: ignore[union-attr]
    assert tool_done.result == {"error": DENIED_MESSAGE}  # type: ignore[union-attr]
    tool_message = next(
        message for message in provider.requests[1].messages if message.role == "tool"
    )
    assert tool_message.content == DENIED_MESSAGE
    assert_single_terminal(events)


def test_require_approval_fails_closed_until_r05() -> None:
    """D5: `require_approval` must not execute in R03 — no silent run before a human answers."""
    executor = RecordingExecutor()
    _, events, _, _ = tool_round_trip(gate=FixedGate("require_approval"), executor=executor)
    assert executor.calls == []
    tool_done = next(event for event in events if event.type == "tool.done")
    assert tool_done.state == "denied"  # type: ignore[union-attr]
    assert_single_terminal(events)


def test_missing_gate_denies_every_call() -> None:
    """D5: without a gate nothing is approved (fail closed), but the call is still answered."""
    executor = RecordingExecutor()
    provider = SequencedProvider([tool_call_script(), canonical_script()])
    runtime = LoopRuntime(provider, executor=executor)
    events = run(runtime, make_request())
    assert executor.calls == []
    tool_done = next(event for event in events if event.type == "tool.done")
    assert tool_done.state == "denied"  # type: ignore[union-attr]
    assert_single_terminal(events)


def test_gate_exception_fails_closed() -> None:
    """D5: an approval gate that raises must not approve anything."""
    executor = RecordingExecutor()
    _provider, events, _, _ = tool_round_trip(gate=RaisingGate(), executor=executor)
    assert executor.calls == []
    tool_done = next(event for event in events if event.type == "tool.done")
    assert tool_done.state == "denied"  # type: ignore[union-attr]
    assert_single_terminal(events)


def test_tool_call_without_an_executor_never_executes_and_is_fed_back() -> None:
    """D4: no executor ⇒ an error result is fed back and the loop continues to the next round."""
    provider = SequencedProvider([tool_call_script(), canonical_script()])
    runtime = LoopRuntime(provider, gate=FixedGate("always_allow"))
    events = run(runtime, make_request())
    assert [event.type for event in events].count("turn.started") == 2
    tool_done = next(event for event in events if event.type == "tool.done")
    assert tool_done.state == "error"  # type: ignore[union-attr]
    tool_message = next(
        message for message in provider.requests[1].messages if message.role == "tool"
    )
    assert tool_message.content == NO_EXECUTOR_MESSAGE
    terminal = assert_single_terminal(events)
    assert terminal.type == "run.done"


# ---------------------------------------------------------------------------
# A5 — limits
# ---------------------------------------------------------------------------


def test_max_turns_stops_before_another_round() -> None:
    """D8/A5: after the tool round, `max_turns=1` stops with `run.done("max_turns")`."""
    runtime = LoopRuntime(
        RepeatingProvider(tool_call_script()),
        executor=RecordingExecutor(),
        gate=FixedGate("always_allow"),
    )
    events = run(runtime, with_limits(make_request(), max_turns=1))
    assert [event.type for event in events].count("turn.started") == 1
    terminal = assert_single_terminal(events)
    assert isinstance(terminal, RunDoneEvent)
    assert terminal.reason == "max_turns"


def test_max_tokens_stops_before_another_round() -> None:
    """D8/A5: provider-reported usage that reaches `max_tokens` stops the run."""
    runtime = LoopRuntime(
        RepeatingProvider(tool_script_with_usage(Usage(prompt_tokens=10, completion_tokens=2))),
        executor=RecordingExecutor(),
        gate=FixedGate("always_allow"),
    )
    events = run(runtime, with_limits(make_request(), max_tokens=10))
    terminal = assert_single_terminal(events)
    assert isinstance(terminal, RunDoneEvent)
    assert terminal.reason == "max_tokens"


def test_wall_clock_stops_before_another_round() -> None:
    """D8/A5: the injected clock crosses `wall_clock_seconds` before a second round starts."""
    runtime = LoopRuntime(
        RepeatingProvider(tool_call_script()),
        executor=RecordingExecutor(),
        gate=FixedGate("always_allow"),
        clock=FakeClock([0.0, 0.0, 100.0]),
    )
    events = run(runtime, with_limits(make_request(), wall_clock_seconds=30.0))
    terminal = assert_single_terminal(events)
    assert isinstance(terminal, RunDoneEvent)
    assert terminal.reason == "wall_clock"


def test_zero_max_turns_stops_before_any_turn() -> None:
    """D8: limits are checked before the first turn, so `max_turns=0` means "no turn"."""
    events = run(
        LoopRuntime(FakeProvider(script=canonical_script())),
        with_limits(make_request(), max_turns=0),
    )
    assert [event.type for event in events] == ["run.started", "run.done"]
    assert events[-1].reason == "max_turns"  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# A4 — exactly one terminal event across every path
# ---------------------------------------------------------------------------


def _canonical_scenario() -> tuple[LoopRuntime, RunRequest]:
    return LoopRuntime(FakeProvider(script=canonical_script())), make_request()


def _provider_error_scenario() -> tuple[LoopRuntime, RunRequest]:
    return LoopRuntime(FakeProvider(script=error_script("provider_auth"))), make_request()


def _empty_stream_scenario() -> tuple[LoopRuntime, RunRequest]:
    return LoopRuntime(FakeProvider(script=())), make_request()


def _finish_length_scenario() -> tuple[LoopRuntime, RunRequest]:
    return LoopRuntime(FakeProvider(script=(FinishChunk(reason="length"),))), make_request()


def _tool_round_trip_scenario() -> tuple[LoopRuntime, RunRequest]:
    return (
        LoopRuntime(
            SequencedProvider([tool_call_script(), canonical_script()]),
            executor=RecordingExecutor(),
            gate=FixedGate("always_allow"),
        ),
        make_request(),
    )


def _denied_tool_scenario() -> tuple[LoopRuntime, RunRequest]:
    return (
        LoopRuntime(
            SequencedProvider([tool_call_script(), canonical_script()]),
            executor=RecordingExecutor(),
            gate=FixedGate("deny"),
        ),
        make_request(),
    )


def _max_turns_scenario() -> tuple[LoopRuntime, RunRequest]:
    return (
        LoopRuntime(
            RepeatingProvider(tool_call_script()),
            executor=RecordingExecutor(),
            gate=FixedGate("always_allow"),
        ),
        with_limits(make_request(), max_turns=1),
    )


SCENARIOS: list[tuple[str, Callable[[], tuple[LoopRuntime, RunRequest]]]] = [
    ("canonical", _canonical_scenario),
    ("provider-error", _provider_error_scenario),
    ("empty-stream", _empty_stream_scenario),
    ("finish-length", _finish_length_scenario),
    ("tool-round-trip", _tool_round_trip_scenario),
    ("denied-tool", _denied_tool_scenario),
    ("max-turns", _max_turns_scenario),
]


@pytest.mark.parametrize(
    ("build",), [(build,) for _, build in SCENARIOS], ids=[name for name, _ in SCENARIOS]
)
def test_every_scenario_emits_exactly_one_terminal_event(
    build: Callable[[], tuple[LoopRuntime, RunRequest]],
) -> None:
    """R03-A4: no path (done/error/tool/limit) may emit a second terminal or anything after it."""
    runtime, request = build()
    events = run(runtime, request)
    terminal = assert_single_terminal(events)
    assert terminal.type in TERMINAL_TYPES


# ---------------------------------------------------------------------------
# A6 — the additive Message extension
# ---------------------------------------------------------------------------


def test_message_tool_calls_default_is_empty_and_frozen() -> None:
    """R03-A6: `tool_calls` is an additive default-() field; pre-R03 constructions stay valid."""
    plain = Message(role="user", content="hi")
    assert plain.tool_calls == ()
    assert plain == Message(role="user", content="hi", tool_calls=())
    with_calls = Message(
        role="assistant",
        content="",
        tool_calls=(ToolCallRef(id="call_1", name="fs.read", arguments="{}"),),
    )
    assert with_calls.tool_calls[0].arguments == "{}"
    with pytest.raises(FrozenInstanceError):
        with_calls.content = "nope"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        with_calls.tool_calls[0].name = "nope"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# D11 — abort
# ---------------------------------------------------------------------------


def test_abort_before_the_first_event_is_cancelled() -> None:
    """D11: an abort issued between `run()` and the first `anext()` is not lost."""
    runtime = LoopRuntime(FakeProvider(script=canonical_script()))
    request = make_request()

    async def scenario() -> list[AgentRuntimeEvent]:
        iterator = runtime.run(request)
        await runtime.abort(request.run_id)
        return [event async for event in iterator]

    events = asyncio.run(scenario())
    assert [event.type for event in events] == ["run.cancelled"]
    assert events[0].reason == "aborted"  # type: ignore[union-attr]
    assert_single_terminal(events)


def test_abort_between_rounds_is_cancelled() -> None:
    """D11: abort before executing the assembled tool calls; nothing runs, one cancellation."""
    provider = SequencedProvider([tool_call_script(), canonical_script()])
    executor = RecordingExecutor()
    runtime = LoopRuntime(provider, executor=executor, gate=FixedGate("always_allow"))
    request = make_request()

    async def scenario() -> list[AgentRuntimeEvent]:
        events: list[AgentRuntimeEvent] = []
        iterator = runtime.run(request)
        async for event in iterator:
            events.append(event)
            if event.type == "turn.done":
                await runtime.abort(request.run_id)
        return events

    events = asyncio.run(scenario())
    assert events[-1].type == "run.cancelled"
    assert executor.calls == []
    assert [event.type for event in events].count("turn.started") == 1
    assert_single_terminal(events)


def test_abort_during_tool_execution_cancels_the_tool_call() -> None:
    """R07 A1: an abort while a tool runs cancels the call — no tool.done, no next round.

    R03 D11 only stopped at the next round boundary; R07 owns in-flight cancellation, so the
    interrupted tool call never reaches a terminal state of its own and the batch is never fed back.
    """
    provider = SequencedProvider([tool_call_script(), canonical_script()])
    executor = AbortingExecutor("run-1")
    runtime = LoopRuntime(provider, executor=executor, gate=FixedGate("always_allow"))
    executor.runtime = runtime
    events = run(runtime, make_request())
    assert [event.type for event in events] == [
        "run.started",
        "turn.started",
        "text.done",
        "turn.done",
        "tool.started",
        "run.cancelled",
    ]
    assert len(executor.calls) == 1
    assert len(provider.requests) == 1  # no second model call after the abort
    assert_single_terminal(events)


def test_abort_of_unknown_run_is_a_noop() -> None:
    """D11: abort of an unknown or already-finished run is a no-op, not an error."""
    runtime = LoopRuntime(FakeProvider(script=canonical_script()))
    asyncio.run(runtime.abort("does-not-exist"))
    request = make_request()
    events = run(runtime, request)
    asyncio.run(runtime.abort(request.run_id))  # finished run: still a no-op
    assert events[-1].type == "run.done"


def test_second_concurrent_run_with_the_same_id_is_rejected() -> None:
    """D11: one active run per run id; a finished run's id may be reused sequentially."""
    runtime = LoopRuntime(FakeProvider(script=canonical_script()))
    request = make_request()

    async def scenario() -> tuple[list[AgentRuntimeEvent], list[AgentRuntimeEvent]]:
        first = runtime.run(request)
        with pytest.raises(RuntimeError, match="already active"):
            runtime.run(request)
        first_events = [event async for event in first]
        # Sequential reuse is allowed once the first iterator has finished.
        second_events = [event async for event in runtime.run(request)]
        return first_events, second_events

    first_events, second_events = asyncio.run(scenario())
    assert first_events[-1].type == "run.done"
    assert second_events[-1].type == "run.done"


# ---------------------------------------------------------------------------
# Static conformance (mypy at build time)
# ---------------------------------------------------------------------------


def test_loop_runtime_structurally_implements_the_agent_runtime_protocol() -> None:
    """R01 D1: `LoopRuntime` is assignable to the frozen `AgentRuntime` protocol."""
    runtime: AgentRuntime = LoopRuntime(FakeProvider(script=canonical_script()))
    request = make_request()
    assert_type(runtime.run(request), AsyncIterator[AgentRuntimeEvent])
