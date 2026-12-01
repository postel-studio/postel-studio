"""The turn loop: one prompt in, a typed event stream out (doc 16 §3, R03/R07).

This is the first **real** :class:`~postel_studio.runtime.contract.AgentRuntime`: it builds the
provider-neutral history, calls the injected
:class:`~postel_studio.runtime.providers.ModelProvider`,
relays streamed chunks as the frozen R01 events, assembles tool calls with R02's
:func:`~postel_studio.runtime.providers.assemble_tool_calls`, executes them through an injected
:class:`ToolExecutor` (after an injected :class:`ApprovalGate`), feeds the results back as history
and continues — until it stops with **exactly one** terminal event.

R07 adds the three pieces doc 16 §3 names as this loop's responsibilities beyond the happy path:

* **interrupt/cancel** — every in-flight await (one provider chunk, one tool execution, one retry
  backoff sleep) races the run's cancellation event; ``abort()`` cancels the in-flight call and the
  loop ends the run within the same turn with ``run.cancelled``. An interrupted round emits no
  ``text.done``/``turn.done``; an interrupted tool emits no ``tool.done`` and no fed-back tool
  message (no partial tool result). R05's parked wait is woken through the park seam and the
  ``_drive`` finalizer still closes the park, so no answerable ``ask`` outlives its run.
* **retry policy** — :class:`~postel_studio.runtime.retry.RetryPolicy` (injected, with injected
  ``sleep``/``rand``) retries ``provider_rate_limit`` / ``provider_network`` / timeout failures with
  jittered exponential backoff, only while no tool has executed in the run and nothing was relayed
  to the consumer. Tool calls are retried only when their descriptor is ``idempotent`` **and** the
  executor raised. Exhaustion surfaces the normalised provider error.
* **usage accounting** — each completed model round contributes its prompt/completion/cached tokens
  and a cost estimate (from an injected :class:`~postel_studio.runtime.registry.ModelCost`) to the
  cumulative ``usage`` event exactly once, ``turn.done.usage`` carries the round's own accounting,
  and an error/interrupt terminal is preceded by the usage accrued so far.

What is injected (doc 16 §1: the runtime never touches the network, a tool registry or a store):

* ``provider`` — a :class:`~postel_studio.runtime.providers.ModelProvider` (R02 fake or wire
  adapter; the caller resolves the model's provider and constructs it);
* ``executor`` — the :class:`ToolExecutor` seam R04 fills with the real registry;
* ``gate`` — the :class:`ApprovalGate` seam R05 fills with the real rule matcher;
* ``park`` — the :class:`~postel_studio.runtime.approvals.ApprovalPark` seam R05 added: when a gate
  asks for approval the loop emits ``ask`` and awaits a decision there (R05 D6);
* ``clock`` — a monotonic clock, injectable so the wall-clock stop is deterministic in tests.

This module is **pure** (R01 D9 / R02 D8): no IO, no network, no process spawning, no database, no
upper layer. It imports the standard library (``json``, ``time``) and the runtime's own pure modules
only. ``openai_chat.py`` remains the single network file.

The event order, the finish/limit mapping and the fail-closed approval rules are frozen by
``docs/design/issues/R03-turn-loop.md`` (D2–D11); the docstrings below restate the parts that are
easy to break.

R05's ask/park branch lives inside ``_turn_loop`` for the same reason: the ``ask`` event and the
two "parked ended the run" terminals (abort / approval timeout) are yielded here, nothing
downstream invents a terminal.

One discipline holds the whole thing together: **only this module's ``_turn_loop`` yields a
terminal event**, and every terminal-yielding branch returns immediately. A helper that discovers an
anomaly raises :class:`~postel_studio.runtime.providers.ProviderError`; the loop maps that to
``run.error`` exactly once. That is what keeps "exactly one terminal event" from becoming a comment
that is not true (reverse check R03 #1).
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any, Final, Literal, Protocol, cast

from postel_studio.runtime.approvals import (
    ApprovalAbortedError,
    ApprovalDescriber,
    ApprovalPark,
    ApprovalRequest,
    ApprovalTimeoutError,
    approval_id_for,
    approval_question,
)
from postel_studio.runtime.contract import (
    ApprovalEffect,
    ApprovalPolicy,
    Message,
    RunRequest,
    ToolCallRef,
    ToolDescriptor,
)
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    AskEvent,
    FinishReason,
    RunCancelledEvent,
    RunDoneEvent,
    RunDoneReason,
    RunErrorEvent,
    RunStartedEvent,
    TextDeltaEvent,
    TextDoneEvent,
    ThinkingDeltaEvent,
    ToolDoneEvent,
    ToolStartedEvent,
    ToolState,
    ToolUpdatedEvent,
    TurnDoneEvent,
    TurnStartedEvent,
    Usage,
    UsageEvent,
)
from postel_studio.runtime.providers import (
    AssembledToolCall,
    ModelProvider,
    ProviderChunk,
    ProviderError,
    ProviderRequest,
    TextChunk,
    ThinkingChunk,
    ToolCallChunk,
    UsageChunk,
    assemble_tool_calls,
)
from postel_studio.runtime.registry import ModelCost
from postel_studio.runtime.retry import RetryPolicy

# Appended to a tool result that exceeded ``Limits.max_tool_output_bytes`` (D4). A marker rather
# than a silent cut: the model (and the transcript) must be able to tell truncated data from short.
TRUNCATION_MARKER: Final = "\n[truncated]"
# Static, safe fed-back messages. Never built from a provider body or a secret (D7).
INVALID_ARGUMENTS_MESSAGE: Final = "tool call arguments are not a JSON object"
NO_EXECUTOR_MESSAGE: Final = "tool execution is not available in this run"
DENIED_MESSAGE: Final = "tool call denied by the approval policy"
FAILED_MESSAGE: Final = "tool execution failed"
# C11 / D06 F3: the one mid-flight state change a tool call has — attempt n failed and the
# bounded retry is about to run it again. Static like the others: never built from a raised
# exception's text (that is provider/tool body content, D7).
RETRYING_MESSAGE: Final = "tool execution failed; retrying"
# R07 D4: a seam timeout is not a ``ProviderError`` yet; normalising it here keeps
# "exhaustion surfaces the normalised provider error" true for both shapes.
PROVIDER_TIMEOUT_MESSAGE: Final = "provider request timed out"

# Provider finish reasons that terminate the run instead of continuing it (D6).
_TERMINAL_FINISH: Final[tuple[FinishReason, ...]] = ("error", "cancelled")

type ToolOutcome = Literal["ok", "error"]


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCall:
    """One assembled tool call, ready for approval and execution (D4).

    ``arguments`` is the raw JSON text (needed to replay history byte-for-byte); ``input`` is the
    parsed object the executor actually consumes; ``tool`` is the matching descriptor from the
    request, or ``None`` when the model called a tool it was not offered (the executor/registry is
    the authority on whether that is an error).
    """

    call_id: str
    name: str
    arguments: str
    input: dict[str, Any]
    tool: ToolDescriptor | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolResult:
    """What an injected executor returns for one call (D4).

    ``content`` is fed back to the model as the ``tool`` message; ``result`` is the structured
    payload surfaced on ``tool.done`` (``None`` when the tool has no structured result). ``state``
    is deliberately only ``ok | error``: ``denied`` is produced by the loop's approval branch, not
    by an executor, so a tool cannot claim it executed when the gate refused it.
    """

    content: str
    state: ToolOutcome = "ok"
    result: dict[str, Any] | None = None


class ToolExecutor(Protocol):
    """The tool execution seam (doc 16 §3 step 3); the real registry is R04.

    ``execute`` is async because a real tool reads files or runs commands; the loop awaits it and
    never spawns anything itself. Everything the executor needs (timeouts, output caps, the worktree
    root) belongs to the executor/registry; ``ToolCall.tool`` carries the descriptor when the model
    called an offered tool.
    """

    async def execute(self, call: ToolCall) -> ToolResult:
        """Execute one approved call and return its result (never a provider error)."""
        ...


class ApprovalGate(Protocol):
    """The approval seam (doc 16 §3 step 3, §5); the real rule matcher is R05.

    The gate returns R01's :data:`~postel_studio.runtime.contract.ApprovalEffect` vocabulary rather
    than inventing a new decision type. In R03 only ``always_allow`` executes: ``deny``,
    ``require_approval``, a missing gate and a gate that raises all fail closed, because parking the
    run and asking a human is R05/R06 and "nobody answered yet" must never mean "execute".
    """

    async def check(self, call: ToolCall, policy: ApprovalPolicy) -> ApprovalEffect:
        """Decide whether this call may execute under the run's policy."""
        ...


class _AbortedError(Exception):
    """Internal signal: the run's cancellation token fired inside a cancellable await (R07 D1).

    Never escapes :meth:`LoopRuntime._turn_loop` — it is translated there into the single
    ``run.cancelled`` terminal, which keeps the "exactly one terminal, yielded only here" invariant
    mechanical even for the in-flight paths.
    """


@dataclass(slots=True)
class _Cancellation:
    """Cooperative cancellation token for one run (D11; R07 owns in-flight cancellation).

    ``requested`` is the flag the existing boundary checks read (R03 D11 kept); ``event`` is what
    in-flight awaits race, so an ``abort()`` during a blocked provider chunk / tool / backoff sleep
    interrupts immediately instead of at the next event boundary.
    """

    requested: bool = False
    event: asyncio.Event = field(default_factory=asyncio.Event)

    def request(self) -> None:
        self.requested = True
        self.event.set()


@dataclass(slots=True)
class _UsageTotals:
    """The run's committed accounting: completed model rounds only (R07 D6)."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cost_estimate: float | None = None

    @property
    def accrued(self) -> bool:
        """True when at least one completed round reported tokens."""
        return self.prompt_tokens > 0 or self.completion_tokens > 0 or self.cached_tokens > 0

    def add(self, usage: Usage) -> None:
        """Commit one completed round's usage exactly once (cost is additive when known)."""
        self.prompt_tokens += usage.prompt_tokens
        self.completion_tokens += usage.completion_tokens
        self.cached_tokens += usage.cached_tokens
        if usage.cost_estimate is not None:
            self.cost_estimate = (self.cost_estimate or 0.0) + usage.cost_estimate


@dataclass(slots=True)
class _TurnAccumulator:
    """What one model round accumulates while its chunks stream past (mutable on purpose)."""

    text: list[str] = field(default_factory=list)
    chunks: list[ProviderChunk] = field(default_factory=list)
    usage: Usage | None = None
    finish_reason: FinishReason | None = None
    finished: bool = False
    # R07 D3: a retry must not duplicate consumer-visible content. Set as soon as a text/thinking
    # delta is relayed; a failed attempt with ``relayed`` true is surfaced, never retried.
    relayed: bool = False


@dataclass(slots=True)
class _RoundOutcome:
    """Where ``_stream_round`` stores a completed round (async generators cannot return values)."""

    accumulator: _TurnAccumulator | None = None
    attempt: int = 1


class LoopRuntime:
    """The real turn loop (doc 16 §3); implements R01's structural :class:`AgentRuntime`.

    One instance may serve several runs sequentially; ``run()`` registers the run id eagerly so an
    ``abort()`` issued between ``run()`` and the first event is not lost (same rule as the R01
    stub).

    R07 adds three injected knobs, all defaulting to production behaviour:

    * ``retry`` — :class:`~postel_studio.runtime.retry.RetryPolicy` (attempt budgets, delays);
    * ``sleep`` / ``rand`` — the clock and randomness behind the backoff, so tests can assert the
      exact delay list without wall-clock waiting;
    * ``cost`` — the resolved :class:`~postel_studio.runtime.registry.ModelCost` for this model;
      the loop never looks a price up itself (R07 D8).
    """

    def __init__(
        self,
        provider: ModelProvider,
        *,
        executor: ToolExecutor | None = None,
        gate: ApprovalGate | None = None,
        park: ApprovalPark | None = None,
        clock: Callable[[], float] | None = None,
        retry: RetryPolicy | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        rand: Callable[[], float] | None = None,
        cost: ModelCost | None = None,
    ) -> None:
        self._provider = provider
        self._executor = executor
        self._gate = gate
        self._park = park
        self._clock: Callable[[], float] = time.monotonic if clock is None else clock
        self._retry: RetryPolicy = RetryPolicy() if retry is None else retry
        self._sleep: Callable[[float], Awaitable[None]] = _default_sleep if sleep is None else sleep
        self._rand: Callable[[], float] = random.random if rand is None else rand
        self._cost: ModelCost | None = cost
        # run id -> cancellation token. Registered in `run()` (eagerly) and removed when the
        # iterator ends, so a second concurrent `run()` with the same id is rejected instead of
        # silently sharing state (R01 D8's rule, mirrored here).
        self._runs: dict[str, _Cancellation] = {}

    def run(self, request: RunRequest) -> AsyncIterator[AgentRuntimeEvent]:
        """Start one run (sync, per doc 16 §1) and return its event iterator."""
        if request.run_id in self._runs:
            raise RuntimeError(f"run is already active: {request.run_id}")
        cancellation = _Cancellation()
        self._runs[request.run_id] = cancellation
        return self._drive(request, cancellation)

    async def abort(self, run_id: str) -> None:
        """Flag a live run for cancellation and interrupt its in-flight await (D11/R07 D1).

        Unknown or finished runs are a no-op. The flag makes an abort between events deterministic
        (R03 D11); the cancellation event wakes the in-flight provider chunk, tool execution or
        retry backoff so the run ends within the same turn instead of at the next boundary. R05: a
        parked run is woken through the park seam so an abort during ``ask`` ends with one terminal
        event instead of hanging until the approval timeout (R05 A5).
        """
        cancellation = self._runs.get(run_id)
        if cancellation is not None:
            cancellation.request()
            if self._park is not None:
                self._park.cancel_run(run_id)

    async def _drive(
        self, request: RunRequest, cancellation: _Cancellation
    ) -> AsyncIterator[AgentRuntimeEvent]:
        """Relay ``_turn_loop``'s events and drop the run registration when it ends."""
        try:
            async for event in self._turn_loop(request, cancellation):
                yield event
        finally:
            if self._park is not None:
                # An ask that outlives its run must not stay answerable (R05 D6).
                self._park.close_run(request.run_id)
            self._runs.pop(request.run_id, None)

    async def _turn_loop(
        self, request: RunRequest, cancellation: _Cancellation
    ) -> AsyncIterator[AgentRuntimeEvent]:
        """The loop itself: the only place in this module that yields a terminal event."""
        started_at = self._clock()
        if cancellation.requested:
            yield _cancelled(request, "aborted")
            return
        yield RunStartedEvent(
            run_id=request.run_id,
            thread_id=request.thread_id,
            bot_id=request.bot_id,
            provider=request.model.provider,
            model=request.model.model_id,
        )
        messages = list(request.messages)
        # R05 D7: "always allow this tool for this run" suppresses further asks for that tool,
        # but never overrides a deny effect — the set is per run, never persisted here.
        run_allows: set[str] = set()
        turn_index = 0
        totals = _UsageTotals()
        # R07 D3: doc 16 §3 only retries "before any tool call executes in that turn"; this loop
        # implements the conservative per-run reading (no provider retry after a tool executed).
        tools_executed = 0
        while True:
            # D8: limits are checked *before* a turn, so a run whose last turn stops normally
            # reports "stop" and a limit only fires when the loop would otherwise continue.
            if cancellation.requested:
                async for event in self._interrupted(request, totals):
                    yield event
                return
            if self._clock() - started_at > request.limits.wall_clock_seconds:
                yield _done(request, "wall_clock")
                return
            if totals.prompt_tokens + totals.completion_tokens >= request.limits.max_tokens:
                yield _done(request, "max_tokens")
                return
            if turn_index >= request.limits.max_turns:
                yield _done(request, "max_turns")
                return

            yield TurnStartedEvent(
                run_id=request.run_id, thread_id=request.thread_id, index=turn_index
            )
            outcome = _RoundOutcome()
            async for event in self._stream_round(
                request, messages, cancellation, totals, tools_executed, outcome
            ):
                yield event
            accumulator = outcome.accumulator
            if accumulator is None:
                return  # a terminal event (with its usage snapshot) was already yielded
            finish_reason = accumulator.finish_reason
            assert finish_reason is not None  # _stream_turn guarantees a finish chunk

            text = "".join(accumulator.text)
            yield TextDoneEvent(run_id=request.run_id, thread_id=request.thread_id, text=text)
            round_usage: Usage | None = None
            if accumulator.usage is not None:
                round_usage = self._round_usage(accumulator.usage)
                totals.add(round_usage)
                # D9: cumulative "run so far" (doc 16 §2); the round's own total is on turn.done.
                yield _usage_event(request, totals)
            yield TurnDoneEvent(
                run_id=request.run_id,
                thread_id=request.thread_id,
                index=turn_index,
                finish_reason=finish_reason,
                usage=round_usage,
            )

            if finish_reason in _TERMINAL_FINISH:
                if finish_reason == "error":
                    snapshot = self._usage_snapshot(request, totals)
                    if snapshot is not None:
                        yield snapshot
                    yield _error(
                        request,
                        "provider_invalid",
                        "provider reported an error finish reason",
                    )
                else:
                    async for event in self._interrupted(request, totals, "provider"):
                        yield event
                return

            try:
                calls = assemble_tool_calls(accumulator.chunks)
            except ProviderError as error:
                snapshot = self._usage_snapshot(request, totals)
                if snapshot is not None:
                    yield snapshot
                yield _error(request, "provider_invalid", error.message)
                return

            if calls:
                if cancellation.requested:
                    async for event in self._interrupted(request, totals):
                        yield event
                    return
                assistant_calls = tuple(
                    ToolCallRef(id=call.id, name=call.name, arguments=call.arguments)
                    for call in calls
                )
                messages.append(Message(role="assistant", content=text, tool_calls=assistant_calls))
                results: list[tuple[AssembledToolCall, ToolResult]] = []
                try:
                    for call in calls:
                        if cancellation.requested:
                            raise _AbortedError
                        tool_call = _prepare_call(call, request.tools)
                        if tool_call is None:
                            result = ToolResult(content=INVALID_ARGUMENTS_MESSAGE, state="error")
                            results.append((call, result))
                            yield ToolStartedEvent(
                                run_id=request.run_id,
                                thread_id=request.thread_id,
                                call_id=call.id,
                                name=call.name,
                                input={},
                            )
                            yield _tool_done(
                                request, call, "error", {"error": result.content}, result.content
                            )
                            continue
                        effect = await self._approval(request, tool_call)
                        if effect == "require_approval" and tool_call.name in run_allows:
                            effect = "always_allow"
                        if effect == "require_approval" and self._park is not None:
                            # R05 D6: the loop owns the `ask` event, the park owns the wait. Nothing
                            # executes before a decision; the terminal branches (abort / timeout)
                            # yield here because this generator is the only terminal-yield site.
                            ask = _approval_request(request, tool_call, self._gate)
                            self._park.request(ask)
                            yield AskEvent(
                                run_id=request.run_id,
                                thread_id=request.thread_id,
                                approval_id=ask.approval_id,
                                call_id=call.id,
                                question=ask.question,
                                tool=call.name,
                                risk=ask.risk,
                            )
                            try:
                                decision = await self._park.wait(ask.approval_id)
                            except ApprovalTimeoutError:
                                async for event in self._interrupted(
                                    request, totals, "approval_timeout"
                                ):
                                    yield event
                                return
                            except ApprovalAbortedError:
                                async for event in self._interrupted(request, totals):
                                    yield event
                                return
                            except Exception:
                                # A broken channel fails closed: answer the call as denied and keep
                                # the "exactly one terminal" invariant.
                                decision = None
                            if decision is not None and decision.decision == "allow":
                                if _confirmed(self._gate, ask, tool_call):
                                    effect = "always_allow"
                                    if decision.scope == "run":
                                        run_allows.add(tool_call.name)
                                else:
                                    # R05 D10: the approved path changed while parked -> never
                                    # execute.
                                    effect = "deny"
                            else:
                                effect = "deny"
                        if effect != "always_allow":
                            # D5/R05 D7: nothing executes when a human answer is required or
                            # refused. No tool.started: it never started; one tool.done(denied)
                            # answers the call.
                            result = ToolResult(content=DENIED_MESSAGE, state="error")
                            results.append((call, result))
                            yield _tool_done(
                                request, call, "denied", {"error": result.content}, result.content
                            )
                            continue
                        yield ToolStartedEvent(
                            run_id=request.run_id,
                            thread_id=request.thread_id,
                            call_id=call.id,
                            name=call.name,
                            input=dict(tool_call.input),
                        )
                        tools_executed += 1
                        # C11 / D06 F3: `_execute` yields a `tool.updated` for every attempt it
                        # retries; the one result lands in `tool_outcome` (an async generator
                        # cannot return a value, and a mutable out-parameter is the smallest
                        # honest shape).
                        tool_outcome: list[ToolResult] = []
                        async for progress in self._execute(
                            request, tool_call, cancellation, tool_outcome
                        ):
                            yield progress
                        result = _truncate(tool_outcome[0], request.limits.max_tool_output_bytes)
                        results.append((call, result))
                        yield _tool_done(
                            request,
                            call,
                            result.state,
                            None if result.result is None else dict(result.result),
                            result.content,
                        )
                except _AbortedError:
                    # R07 A1: the interrupted call gets no tool.done and the batch is not fed back
                    # (no partial tool result in the transcript).
                    async for event in self._interrupted(request, totals):
                        yield event
                    return
                for call, call_result in results:
                    messages.append(
                        Message(
                            role="tool",
                            content=call_result.content,
                            tool_call_id=call.id,
                            name=call.name,
                        )
                    )
                turn_index += 1
                continue

            if finish_reason == "length":
                # Doc 16 §3's RunDoneReason has no "length"; the provider truncating the answer IS
                # the token limit being hit (D6).
                yield _done(request, "max_tokens")
                return
            if finish_reason == "tool_calls":
                snapshot = self._usage_snapshot(request, totals)
                if snapshot is not None:
                    yield snapshot
                yield _error(
                    request,
                    "provider_invalid",
                    "provider finished with tool_calls but sent none",
                )
                return
            yield _done(request, "stop")
            return

    async def _stream_round(
        self,
        request: RunRequest,
        messages: list[Message],
        cancellation: _Cancellation,
        totals: _UsageTotals,
        tools_executed: int,
        outcome: _RoundOutcome,
    ) -> AsyncIterator[AgentRuntimeEvent]:
        """Stream one model round with the retry policy (R07 D3/D4).

        Yields the relayed round events and the terminal event of a failed round; on success it
        stores the completed accumulator on ``outcome``. Returning through a mutable box (instead of
        a value) is what lets this stay an async generator while the caller keeps the single
        terminal-yield site.
        """
        attempt = 1
        while True:
            accumulator = _TurnAccumulator()
            try:
                async for event in self._stream_turn(request, messages, accumulator, cancellation):
                    yield event
            except _AbortedError:
                async for event in self._interrupted(request, totals):
                    yield event
                return
            except (ProviderError, TimeoutError) as failure:
                error = _normalise_provider_failure(failure)
                if not self._should_retry_provider(error, attempt, accumulator, tools_executed):
                    snapshot = self._usage_snapshot(request, totals)
                    if snapshot is not None:
                        yield snapshot
                    yield _error(request, error.code, error.message)
                    return
                delay = self._retry.delay(attempt, rand=self._rand)
                try:
                    await self._sleep_cancellable(delay, cancellation)
                except _AbortedError:
                    async for event in self._interrupted(request, totals):
                        yield event
                    return
                attempt += 1
                continue
            except Exception:
                # A provider that violates the seam (any non-ProviderError) must still terminate
                # the stream; "provider_invalid" is the truthful closed-namespace code for it.
                snapshot = self._usage_snapshot(request, totals)
                if snapshot is not None:
                    yield snapshot
                yield _error(request, "provider_invalid", "provider stream failed unexpectedly")
                return
            outcome.accumulator = accumulator
            outcome.attempt = attempt
            return

    async def _stream_turn(
        self,
        request: RunRequest,
        messages: list[Message],
        accumulator: _TurnAccumulator,
        cancellation: _Cancellation,
    ) -> AsyncIterator[AgentRuntimeEvent]:
        """Relay one model round's chunks as events; raise :class:`ProviderError` on anomalies.

        This helper never yields a terminal event: an anomaly is raised and mapped by
        ``_turn_loop``, which is what makes the "exactly one terminal" invariant mechanical.

        R07: each provider chunk is awaited through the cancellation race, so an ``abort()``
        interrupts a blocked stream instead of waiting for the provider to send something. A
        cancellation raises the internal :class:`_AbortedError`; cancelling the task closes the
        provider async generator, so its transport is released (R07 D2).
        """
        provider_request = ProviderRequest(
            model=request.model,
            system_prompt=request.system_prompt,
            messages=tuple(messages),
            tools=request.tools,
            reasoning_effort=request.reasoning_effort,
        )
        iterator = self._provider.stream(provider_request).__aiter__()
        while True:
            chunk = await self._next_chunk(iterator, cancellation)
            if chunk is None:
                break
            if isinstance(chunk, TextChunk):
                _reject_after_finish(accumulator, "content")
                accumulator.text.append(chunk.delta)
                accumulator.relayed = True
                yield TextDeltaEvent(
                    run_id=request.run_id, thread_id=request.thread_id, delta=chunk.delta
                )
            elif isinstance(chunk, ThinkingChunk):
                _reject_after_finish(accumulator, "reasoning content")
                accumulator.relayed = True
                yield ThinkingDeltaEvent(
                    run_id=request.run_id, thread_id=request.thread_id, delta=chunk.delta
                )
            elif isinstance(chunk, ToolCallChunk):
                _reject_after_finish(accumulator, "tool-call content")
                accumulator.chunks.append(chunk)
            elif isinstance(chunk, UsageChunk):
                # R02 D3: usage may arrive before or after the finish chunk. Buffer the last one and
                # emit it at the round boundary (D2) so event order does not depend on the wire.
                accumulator.usage = chunk.usage
            else:  # FinishChunk
                if accumulator.finished:
                    raise ProviderError(
                        "provider_invalid", "provider sent more than one finish chunk"
                    )
                accumulator.finished = True
                accumulator.finish_reason = chunk.reason
        if not accumulator.finished:
            raise ProviderError("provider_invalid", "provider stream ended without a finish chunk")

    async def _next_chunk(
        self, iterator: AsyncIterator[ProviderChunk], cancellation: _Cancellation
    ) -> ProviderChunk | None:
        """One provider chunk through the cancellation race; ``None`` = stream ended (R07 D1)."""
        try:
            return await self._race_cancellation(anext(iterator), cancellation)
        except StopAsyncIteration:
            return None

    async def _race_cancellation[T](self, work: Awaitable[T], cancellation: _Cancellation) -> T:
        """Await ``work`` unless the run is aborted first, then cancel it and raise the signal.

        This is the mechanical form of R07 D1: one in-flight await (a provider chunk, a tool
        execution, a backoff sleep) is raced against the run's cancellation event. Once the event
        fires the work task is cancelled and awaited, so an async provider generator's ``finally``
        runs and its transport is released. If both complete in the same loop iteration the abort
        wins — an authorised ``abort()`` is authoritative, not best-effort.
        """
        if cancellation.requested:
            # Not started yet: close the coroutine so Python does not warn about it never being
            # awaited, and report the abort without touching the provider/tool.
            _close_awaitable(work)
            raise _AbortedError
        work_task: asyncio.Task[T] = asyncio.ensure_future(work)
        wake_task: asyncio.Task[bool] = asyncio.ensure_future(cancellation.event.wait())
        waiters: set[asyncio.Task[Any]] = {work_task, wake_task}
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            work_task.cancel()
            wake_task.cancel()
            await asyncio.gather(work_task, wake_task, return_exceptions=True)
            raise
        if cancellation.requested:
            work_task.cancel()
            wake_task.cancel()
            await asyncio.gather(work_task, wake_task, return_exceptions=True)
            raise _AbortedError
        wake_task.cancel()
        await asyncio.gather(wake_task, return_exceptions=True)
        return work_task.result()

    async def _sleep_cancellable(self, delay: float, cancellation: _Cancellation) -> None:
        """Await one retry backoff sleep, interruptible by abort (R07 D1/D5)."""
        await self._race_cancellation(self._sleep(delay), cancellation)

    def _should_retry_provider(
        self,
        error: ProviderError,
        attempt: int,
        accumulator: _TurnAccumulator,
        tools_executed: int,
    ) -> bool:
        """R07 D3: retry only while safe — nothing executed, nothing was relayed, budget left."""
        if tools_executed > 0:
            return False
        if accumulator.relayed:
            return False
        return self._retry.should_retry_provider(attempt, error.code)

    def _should_retry_tool(self, call: ToolCall, attempt: int) -> bool:
        """R07 D9: a tool is retryable only when its descriptor declares it idempotent."""
        descriptor = call.tool
        if descriptor is None or not descriptor.idempotent:
            return False
        return self._retry.should_retry_tool(attempt)

    async def _interrupted(
        self, request: RunRequest, totals: _UsageTotals, reason: str = "aborted"
    ) -> AsyncIterator[AgentRuntimeEvent]:
        """The single interrupted-run terminal path: usage accrued so far, then ``run.cancelled``.

        Kept as one helper so every interrupt path (in-flight provider/tool/backoff, parked ask,
        provider-reported cancellation, parked timeout) has the same shape, and the terminal is
        still yielded from ``_turn_loop`` (directly or through a nested ``async for``).
        """
        snapshot = self._usage_snapshot(request, totals)
        if snapshot is not None:
            yield snapshot
        yield _cancelled(request, reason)

    def _usage_snapshot(self, request: RunRequest, totals: _UsageTotals) -> UsageEvent | None:
        """Final cumulative usage before an error/cancel terminal, when usage accrued (R07 D7)."""
        if not totals.accrued:
            return None
        return _usage_event(request, totals)

    def _round_usage(self, usage: Usage) -> Usage:
        """The round's own accounting, with the cost estimate computed from the injected price."""
        return Usage(
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cached_tokens=usage.cached_tokens,
            cost_estimate=self._cost_estimate(usage),
        )

    def _cost_estimate(self, usage: Usage) -> float | None:
        """USD estimate for one round, or ``None`` when no ``ModelCost`` was injected (R07 D8)."""
        cost = self._cost
        if cost is None:
            return None
        cached = min(usage.cached_tokens, usage.prompt_tokens)
        billable_input = usage.prompt_tokens - cached
        cached_price = (
            cost.cached_input_per_million
            if cost.cached_input_per_million is not None
            else cost.input_per_million
        )
        total = (
            billable_input * cost.input_per_million
            + cached * cached_price
            + usage.completion_tokens * cost.output_per_million
        )
        return total / 1_000_000

    async def _approval(self, request: RunRequest, call: ToolCall) -> ApprovalEffect:
        """Ask the injected gate; any failure (missing/raising gate) fails closed (D5)."""
        if self._gate is None:
            return "deny"
        try:
            return await self._gate.check(call, request.approval_policy)
        except Exception:
            return "deny"

    async def _execute(
        self,
        request: RunRequest,
        call: ToolCall,
        cancellation: _Cancellation,
        outcome: list[ToolResult],
    ) -> AsyncIterator[ToolUpdatedEvent]:
        """Run one approved call with the bounded, opt-in tool retry (R07 D9).

        A tool failure is normally a result, never a crash (R03 D4); the one retryable shape is the
        executor **raising** (a seam/infrastructure failure) on a descriptor that declares
        ``idempotent``. A returned ``state="error"`` result is deterministic tool data and is fed
        back once, never re-executed.

        The result is appended to ``outcome`` (an async generator cannot return one), and every
        retried attempt **yields** a ``tool.updated`` first: between the failed attempt and the next
        one the call sits in the jittered backoff (0.5 s … 8 s), which is the only moment a tool
        call's state changes mid-flight. Without it a subscriber's card says `running` with nothing
        behind it — the dead topic D06 F3 reported.
        """
        if self._executor is None:
            outcome.append(
                ToolResult(
                    content=NO_EXECUTOR_MESSAGE,
                    state="error",
                    result={"error": NO_EXECUTOR_MESSAGE},
                )
            )
            return
        attempt = 1
        while True:
            try:
                outcome.append(
                    await self._race_cancellation(self._executor.execute(call), cancellation)
                )
                return
            except _AbortedError:
                raise
            except Exception:
                if not self._should_retry_tool(call, attempt):
                    outcome.append(
                        ToolResult(
                            content=FAILED_MESSAGE, state="error", result={"error": FAILED_MESSAGE}
                        )
                    )
                    return
                yield ToolUpdatedEvent(
                    run_id=request.run_id,
                    thread_id=request.thread_id,
                    call_id=call.call_id,
                    name=call.name,
                    state="running",
                    output=RETRYING_MESSAGE,
                )
                # Same backoff arithmetic as before C11: the **current** attempt index is the
                # exponent, and the counter advances after the wait (R07 D9's exact delays).
                await self._sleep_cancellable(
                    self._retry.delay(attempt, rand=self._rand), cancellation
                )
                attempt += 1


def _usage_event(request: RunRequest, totals: _UsageTotals) -> UsageEvent:
    """The cumulative ``usage`` event for the run so far (R03 D9 / R07 A5)."""
    return UsageEvent(
        run_id=request.run_id,
        thread_id=request.thread_id,
        prompt_tokens=totals.prompt_tokens,
        completion_tokens=totals.completion_tokens,
        cached_tokens=totals.cached_tokens,
        cost_estimate=totals.cost_estimate,
    )


def _normalise_provider_failure(failure: ProviderError | TimeoutError) -> ProviderError:
    """Map a seam failure onto the normalised provider-error namespace (R07 D4).

    A provider adapter normally raises :class:`ProviderError`; a raw ``TimeoutError`` from the seam
    is the one other retryable shape doc 16 §3 names, and it surfaces as ``provider_network``.
    """
    if isinstance(failure, ProviderError):
        return failure
    return ProviderError("provider_network", PROVIDER_TIMEOUT_MESSAGE)


def _close_awaitable(work: Awaitable[object]) -> None:
    """Close a coroutine that was never started (a pre-emptive abort), avoiding a warning."""
    if isinstance(work, Coroutine):
        work.close()


async def _default_sleep(delay: float) -> None:
    """The production backoff sleep; tests inject a recorder instead (R07 D5)."""
    await asyncio.sleep(delay)


def _approval_request(
    request: RunRequest, call: ToolCall, gate: ApprovalGate | None
) -> ApprovalRequest:
    """Build the parked ask for one call (R05 D6/D9).

    The risk comes from the descriptor (``high`` for a tool the request did not offer — such a call
    is denied by a real gate, but the event still has to carry a truthful risk). The subject is the
    resolved relative path the call would touch, when the gate can describe it (R05 D10); a gate
    that raises while describing fails closed to "no subject".
    """
    descriptor = call.tool
    risk = "high" if descriptor is None else descriptor.risk
    subject: str | None = None
    if isinstance(gate, ApprovalDescriber):
        try:
            subject = gate.approval_subject(call)
        except Exception:
            subject = None
    return ApprovalRequest(
        approval_id=approval_id_for(request.run_id, call.call_id),
        run_id=request.run_id,
        call_id=call.call_id,
        tool=call.name,
        risk=risk,
        question=approval_question(call.name, risk),
        mode=request.approval_policy.mode,
        subject=subject,
    )


def _confirmed(gate: ApprovalGate | None, ask: ApprovalRequest, call: ToolCall) -> bool:
    """Re-validate an approved call's path after the decision (R05 D10 / TOCTOU).

    A gate without :class:`ApprovalDescriber` gets no re-validation (R03's one-method gates never
    park); a raising gate fails closed (deny, never execute).
    """
    if not isinstance(gate, ApprovalDescriber):
        return True
    try:
        return bool(gate.confirm(ask, call))
    except Exception:
        return False


def _reject_after_finish(accumulator: _TurnAccumulator, what: str) -> None:
    """Content after the finish chunk is a contract violation (R02 D3 / R03 D6)."""
    if accumulator.finished:
        raise ProviderError("provider_invalid", f"provider sent {what} after the finish chunk")


def _tool_done(
    request: RunRequest,
    call: AssembledToolCall,
    state: ToolState,
    result: dict[str, Any] | None,
    output: str = "",
) -> ToolDoneEvent:
    """One call's terminal tool event (``ok`` / ``error`` / ``denied``), from its assembled call.

    ``output`` is the executor's ``ToolResult.content`` (D04b): the tool's real text output travels
    with the terminal event, so the frame layer and the persisted row both carry it. Refusal paths
    (invalid arguments / denied by the gate) pass their static message, which is also what a client
    shows; the empty default keeps every pre-D04b call site valid.
    """
    return ToolDoneEvent(
        run_id=request.run_id,
        thread_id=request.thread_id,
        call_id=call.id,
        name=call.name,
        state=state,
        result=result,
        output=output,
    )


def _prepare_call(call: AssembledToolCall, tools: tuple[ToolDescriptor, ...]) -> ToolCall | None:
    """Parse one assembled call; ``None`` means its arguments are not a JSON object (D4)."""
    descriptor = next((tool for tool in tools if tool.name == call.name), None)
    if not call.arguments.strip():
        # A no-argument tool: an empty argument string is the wire form of "{}", not a parse error.
        return ToolCall(
            call_id=call.id,
            name=call.name,
            arguments=call.arguments,
            input={},
            tool=descriptor,
        )
    try:
        parsed = json.loads(call.arguments)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    return ToolCall(
        call_id=call.id,
        name=call.name,
        arguments=call.arguments,
        input=cast("dict[str, Any]", parsed),
        tool=descriptor,
    )


def _truncate(result: ToolResult, max_bytes: int) -> ToolResult:
    """Cap the fed-back tool content at ``max_bytes`` UTF-8 bytes with a marker (D4)."""
    encoded = result.content.encode("utf-8")
    if len(encoded) <= max_bytes:
        return result
    clipped = encoded[:max_bytes].decode("utf-8", "ignore") + TRUNCATION_MARKER
    return ToolResult(content=clipped, state=result.state, result=result.result)


def _done(request: RunRequest, reason: RunDoneReason) -> RunDoneEvent:
    """The normal terminal event (D6)."""
    return RunDoneEvent(run_id=request.run_id, thread_id=request.thread_id, reason=reason)


def _error(request: RunRequest, code: str, message: str) -> RunErrorEvent:
    """The failure terminal event; ``code`` comes from the normalised provider namespace (D7)."""
    return RunErrorEvent(
        run_id=request.run_id,
        thread_id=request.thread_id,
        code=code,
        message=message,
    )


def _cancelled(request: RunRequest, reason: str) -> RunCancelledEvent:
    """The abort terminal event (D11)."""
    return RunCancelledEvent(run_id=request.run_id, thread_id=request.thread_id, reason=reason)


__all__ = [
    "DENIED_MESSAGE",
    "FAILED_MESSAGE",
    "INVALID_ARGUMENTS_MESSAGE",
    "NO_EXECUTOR_MESSAGE",
    "PROVIDER_TIMEOUT_MESSAGE",
    "RETRYING_MESSAGE",
    "TRUNCATION_MARKER",
    "ApprovalGate",
    "LoopRuntime",
    "ToolCall",
    "ToolExecutor",
    "ToolOutcome",
    "ToolResult",
]
