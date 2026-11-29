"""The turn loop: one prompt in, a typed event stream out (doc 16 §3, R03).

This is the first **real** :class:`~postel_studio.runtime.contract.AgentRuntime`: it builds the
provider-neutral history, calls the injected
:class:`~postel_studio.runtime.providers.ModelProvider`,
relays streamed chunks as the frozen R01 events, assembles tool calls with R02's
:func:`~postel_studio.runtime.providers.assemble_tool_calls`, executes them through an injected
:class:`ToolExecutor` (after an injected :class:`ApprovalGate`), feeds the results back as history
and continues — until it stops with **exactly one** terminal event.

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

import json
import time
from collections.abc import AsyncIterator, Callable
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

# Appended to a tool result that exceeded ``Limits.max_tool_output_bytes`` (D4). A marker rather
# than a silent cut: the model (and the transcript) must be able to tell truncated data from short.
TRUNCATION_MARKER: Final = "\n[truncated]"
# Static, safe fed-back messages. Never built from a provider body or a secret (D7).
INVALID_ARGUMENTS_MESSAGE: Final = "tool call arguments are not a JSON object"
NO_EXECUTOR_MESSAGE: Final = "tool execution is not available in this run"
DENIED_MESSAGE: Final = "tool call denied by the approval policy"
FAILED_MESSAGE: Final = "tool execution failed"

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


@dataclass(slots=True)
class _Cancellation:
    """Cooperative cancellation flag for one run (D11; R07 owns in-flight cancellation)."""

    requested: bool = False

    def request(self) -> None:
        self.requested = True


@dataclass(slots=True)
class _TurnAccumulator:
    """What one model round accumulates while its chunks stream past (mutable on purpose)."""

    text: list[str] = field(default_factory=list)
    chunks: list[ProviderChunk] = field(default_factory=list)
    usage: Usage | None = None
    finish_reason: FinishReason | None = None
    finished: bool = False


class LoopRuntime:
    """The real turn loop (doc 16 §3); implements R01's structural :class:`AgentRuntime`.

    One instance may serve several runs sequentially; ``run()`` registers the run id eagerly so an
    ``abort()`` issued between ``run()`` and the first event is not lost (same rule as the R01
    stub).
    """

    def __init__(
        self,
        provider: ModelProvider,
        *,
        executor: ToolExecutor | None = None,
        gate: ApprovalGate | None = None,
        park: ApprovalPark | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._provider = provider
        self._executor = executor
        self._gate = gate
        self._park = park
        self._clock: Callable[[], float] = time.monotonic if clock is None else clock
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
        """Flag a live run for cancellation; unknown or finished runs are a no-op (D11).

        R05: a parked run is woken through the park seam so an abort during ``ask`` ends with one
        terminal event instead of hanging until the approval timeout (R05 A5).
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
        prompt_tokens = 0
        completion_tokens = 0
        cached_tokens = 0
        while True:
            # D8: limits are checked *before* a turn, so a run whose last turn stops normally
            # reports "stop" and a limit only fires when the loop would otherwise continue.
            if cancellation.requested:
                yield _cancelled(request, "aborted")
                return
            if self._clock() - started_at > request.limits.wall_clock_seconds:
                yield _done(request, "wall_clock")
                return
            if prompt_tokens + completion_tokens >= request.limits.max_tokens:
                yield _done(request, "max_tokens")
                return
            if turn_index >= request.limits.max_turns:
                yield _done(request, "max_turns")
                return

            yield TurnStartedEvent(
                run_id=request.run_id, thread_id=request.thread_id, index=turn_index
            )
            accumulator = _TurnAccumulator()
            try:
                async for event in self._stream_turn(request, messages, accumulator):
                    yield event
            except ProviderError as error:
                # A3/D7: the provider's own normalised code and safe message, exactly once.
                yield _error(request, error.code, error.message)
                return
            except Exception:
                # A provider that violates the seam (any non-ProviderError) must still terminate the
                # stream; "provider_invalid" is the truthful closed-namespace code for it.
                yield _error(request, "provider_invalid", "provider stream failed unexpectedly")
                return
            finish_reason = accumulator.finish_reason
            assert finish_reason is not None  # _stream_turn guarantees a finish chunk

            text = "".join(accumulator.text)
            yield TextDoneEvent(run_id=request.run_id, thread_id=request.thread_id, text=text)
            if accumulator.usage is not None:
                prompt_tokens += accumulator.usage.prompt_tokens
                completion_tokens += accumulator.usage.completion_tokens
                cached_tokens += accumulator.usage.cached_tokens
                # D9: cumulative "run so far" (doc 16 §2); the round's own total is on turn.done.
                yield UsageEvent(
                    run_id=request.run_id,
                    thread_id=request.thread_id,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cached_tokens=cached_tokens,
                    cost_estimate=None,
                )
            yield TurnDoneEvent(
                run_id=request.run_id,
                thread_id=request.thread_id,
                index=turn_index,
                finish_reason=finish_reason,
                usage=accumulator.usage,
            )

            if finish_reason in _TERMINAL_FINISH:
                if finish_reason == "error":
                    yield _error(
                        request,
                        "provider_invalid",
                        "provider reported an error finish reason",
                    )
                else:
                    yield _cancelled(request, "provider")
                return

            try:
                calls = assemble_tool_calls(accumulator.chunks)
            except ProviderError as error:
                yield _error(request, "provider_invalid", error.message)
                return

            if calls:
                if cancellation.requested:
                    yield _cancelled(request, "aborted")
                    return
                assistant_calls = tuple(
                    ToolCallRef(id=call.id, name=call.name, arguments=call.arguments)
                    for call in calls
                )
                messages.append(Message(role="assistant", content=text, tool_calls=assistant_calls))
                results: list[tuple[AssembledToolCall, ToolResult]] = []
                for call in calls:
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
                        yield _tool_done(request, call, "error", {"error": result.content})
                        continue
                    effect = await self._approval(request, tool_call)
                    if effect == "require_approval" and tool_call.name in run_allows:
                        effect = "always_allow"
                    if effect == "require_approval" and self._park is not None:
                        # R05 D6: the loop owns the `ask` event, the park owns the wait. Nothing
                        # executes before a decision; the terminal branches (abort / timeout) yield
                        # here because this generator is the only terminal-yield site.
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
                            yield _cancelled(request, "approval_timeout")
                            return
                        except ApprovalAbortedError:
                            yield _cancelled(request, "aborted")
                            return
                        except Exception:
                            # A broken channel fails closed: answer the call as denied and keep the
                            # "exactly one terminal" invariant.
                            decision = None
                        if decision is not None and decision.decision == "allow":
                            if _confirmed(self._gate, ask, tool_call):
                                effect = "always_allow"
                                if decision.scope == "run":
                                    run_allows.add(tool_call.name)
                            else:
                                # R05 D10: the approved path changed while parked -> never execute.
                                effect = "deny"
                        else:
                            effect = "deny"
                    if effect != "always_allow":
                        # D5/R05 D7: nothing executes when a human answer is required or refused.
                        # No tool.started: it never started; one tool.done(denied) answers the call.
                        result = ToolResult(content=DENIED_MESSAGE, state="error")
                        results.append((call, result))
                        yield _tool_done(request, call, "denied", {"error": result.content})
                        continue
                    yield ToolStartedEvent(
                        run_id=request.run_id,
                        thread_id=request.thread_id,
                        call_id=call.id,
                        name=call.name,
                        input=dict(tool_call.input),
                    )
                    result = _truncate(
                        await self._execute(tool_call), request.limits.max_tool_output_bytes
                    )
                    results.append((call, result))
                    yield _tool_done(
                        request,
                        call,
                        result.state,
                        None if result.result is None else dict(result.result),
                    )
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
                yield _error(
                    request,
                    "provider_invalid",
                    "provider finished with tool_calls but sent none",
                )
                return
            yield _done(request, "stop")
            return

    async def _stream_turn(
        self,
        request: RunRequest,
        messages: list[Message],
        accumulator: _TurnAccumulator,
    ) -> AsyncIterator[AgentRuntimeEvent]:
        """Relay one model round's chunks as events; raise :class:`ProviderError` on anomalies.

        This helper never yields a terminal event: an anomaly is raised and mapped by
        ``_turn_loop``, which is what makes the "exactly one terminal" invariant mechanical.
        """
        provider_request = ProviderRequest(
            model=request.model,
            system_prompt=request.system_prompt,
            messages=tuple(messages),
            tools=request.tools,
        )
        async for chunk in self._provider.stream(provider_request):
            if isinstance(chunk, TextChunk):
                _reject_after_finish(accumulator, "content")
                accumulator.text.append(chunk.delta)
                yield TextDeltaEvent(
                    run_id=request.run_id, thread_id=request.thread_id, delta=chunk.delta
                )
            elif isinstance(chunk, ThinkingChunk):
                _reject_after_finish(accumulator, "reasoning content")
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

    async def _approval(self, request: RunRequest, call: ToolCall) -> ApprovalEffect:
        """Ask the injected gate; any failure (missing/raising gate) fails closed (D5)."""
        if self._gate is None:
            return "deny"
        try:
            return await self._gate.check(call, request.approval_policy)
        except Exception:
            return "deny"

    async def _execute(self, call: ToolCall) -> ToolResult:
        """Run one approved call; a tool failure is a result, never a crash (D4)."""
        if self._executor is None:
            return ToolResult(
                content=NO_EXECUTOR_MESSAGE, state="error", result={"error": NO_EXECUTOR_MESSAGE}
            )
        try:
            return await self._executor.execute(call)
        except Exception:
            return ToolResult(
                content=FAILED_MESSAGE, state="error", result={"error": FAILED_MESSAGE}
            )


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
) -> ToolDoneEvent:
    """One call's terminal tool event (``ok`` / ``error`` / ``denied``), from its assembled call."""
    return ToolDoneEvent(
        run_id=request.run_id,
        thread_id=request.thread_id,
        call_id=call.id,
        name=call.name,
        state=state,
        result=result,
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
    "TRUNCATION_MARKER",
    "ApprovalGate",
    "LoopRuntime",
    "ToolCall",
    "ToolExecutor",
    "ToolOutcome",
    "ToolResult",
]
