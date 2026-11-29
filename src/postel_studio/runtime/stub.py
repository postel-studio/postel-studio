"""Deterministic stub runtime — a real implementation of the R01 contract.

This is not a test double bolted onto the tests: it is the first implementation of
:class:`~postel_studio.runtime.contract.AgentRuntime`, and it is what keeps R03/R09 honest until a
fake provider exists. It emits the canonical script below, in order, with every value derived from
the :class:`RunRequest` — no clock, no randomness, no IO — so two runs with the same request produce
identical event sequences (R01 D10).

Canonical script (one run): ``run.started`` → ``turn.started`` → ``thinking.delta`` → two
``text.delta`` → ``text.done`` → ``tool.started`` / ``tool.updated`` / ``tool.done`` → ``ask`` →
``usage`` → ``checkpoint`` → ``subagent.started`` / ``subagent.done`` (only when the subagent cap
allows a child, D6) → ``turn.done`` → one terminal event.

Terminal events: ``terminal="done"`` yields ``run.done``; ``terminal="error"`` yields ``run.error``
with a normalised provider code (doc 16 §4). ``run.cancelled`` is produced only by
:meth:`StubRuntime.abort` (D8): ``abort()`` flags the run, and the iterator ends with
``run.cancelled`` at the next event boundary — including before the first event.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Literal

from postel_studio.runtime.contract import RunRequest
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    AskEvent,
    CheckpointEvent,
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
)

type StubTerminal = Literal["done", "error"]

# Deterministic script values. Kept module-level so the tests assert against a named fact instead
# of re-typing the literals (a typo would otherwise "pass" on both sides).
STUB_ERROR_CODE = "provider_invalid"
STUB_ERROR_MESSAGE = "stub runtime failed on purpose"
STUB_TOOL_CALL_ID = "call-1"
STUB_TOOL_NAME = "fs.read"
STUB_ASK_CALL_ID = "call-2"
STUB_ASK_TOOL = "fs.write"
STUB_CHILD_BOT_ID = "stub-helper"
STUB_TEXT = "stub reply"


def _cancelled(request: RunRequest) -> RunCancelledEvent:
    return RunCancelledEvent(
        run_id=request.run_id,
        thread_id=request.thread_id,
        reason="aborted",
    )


class StubRuntime:
    """Deterministic, dependency-free implementation of the R01 runtime contract."""

    def __init__(self, *, terminal: StubTerminal = "done") -> None:
        self._terminal = terminal
        # run id -> cancellation token. Registered in `run()` (eagerly) so an abort between
        # `run()` and the first `anext()` is not silently lost; removed when the iterator ends.
        self._abort_tokens: dict[str, asyncio.Event] = {}

    def run(self, request: RunRequest) -> AsyncIterator[AgentRuntimeEvent]:
        """Start one run (sync, per doc 16 §1) and return its event iterator."""
        if request.run_id in self._abort_tokens:
            raise RuntimeError(f"run is already active: {request.run_id}")
        token = asyncio.Event()
        self._abort_tokens[request.run_id] = token
        return self._stream(request, token)

    async def abort(self, run_id: str) -> None:
        """Flag a live run for cancellation; unknown or finished runs are a no-op (D8)."""
        token = self._abort_tokens.get(run_id)
        if token is not None:
            token.set()

    async def _stream(
        self, request: RunRequest, token: asyncio.Event
    ) -> AsyncIterator[AgentRuntimeEvent]:
        try:
            if token.is_set():
                yield _cancelled(request)
                return
            for event in self._script(request):
                yield event
                if token.is_set():
                    yield _cancelled(request)
                    return
            yield self._terminal_event(request)
        finally:
            self._abort_tokens.pop(request.run_id, None)

    def _terminal_event(self, request: RunRequest) -> AgentRuntimeEvent:
        if self._terminal == "error":
            return RunErrorEvent(
                run_id=request.run_id,
                thread_id=request.thread_id,
                code=STUB_ERROR_CODE,
                message=STUB_ERROR_MESSAGE,
            )
        return RunDoneEvent(
            run_id=request.run_id,
            thread_id=request.thread_id,
            reason="stop",
        )

    def _script(self, request: RunRequest) -> tuple[AgentRuntimeEvent, ...]:
        """The canonical, request-derived event script — identical for identical requests."""
        run_id = request.run_id
        thread_id = request.thread_id
        usage = Usage(prompt_tokens=42, completion_tokens=7, cached_tokens=0, cost_estimate=None)
        events: list[AgentRuntimeEvent] = [
            RunStartedEvent(
                run_id=run_id,
                thread_id=thread_id,
                bot_id=request.bot_id,
                provider=request.model.provider,
                model=request.model.model_id,
            ),
            TurnStartedEvent(run_id=run_id, thread_id=thread_id, index=0),
            ThinkingDeltaEvent(run_id=run_id, thread_id=thread_id, delta="checking the workspace"),
            TextDeltaEvent(run_id=run_id, thread_id=thread_id, delta="stub "),
            TextDeltaEvent(run_id=run_id, thread_id=thread_id, delta="reply"),
            TextDoneEvent(run_id=run_id, thread_id=thread_id, text=STUB_TEXT),
            ToolStartedEvent(
                run_id=run_id,
                thread_id=thread_id,
                call_id=STUB_TOOL_CALL_ID,
                name=STUB_TOOL_NAME,
                input={"path": "README.md"},
            ),
            ToolUpdatedEvent(
                run_id=run_id,
                thread_id=thread_id,
                call_id=STUB_TOOL_CALL_ID,
                name=STUB_TOOL_NAME,
                state="running",
                output="",
            ),
            ToolDoneEvent(
                run_id=run_id,
                thread_id=thread_id,
                call_id=STUB_TOOL_CALL_ID,
                name=STUB_TOOL_NAME,
                state="ok",
                result={"bytes": 12},
            ),
            AskEvent(
                run_id=run_id,
                thread_id=thread_id,
                call_id=STUB_ASK_CALL_ID,
                question="Allow fs.write on README.md?",
                tool=STUB_ASK_TOOL,
                risk="medium",
            ),
            UsageEvent(
                run_id=run_id,
                thread_id=thread_id,
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                cached_tokens=usage.cached_tokens,
                cost_estimate=usage.cost_estimate,
            ),
            CheckpointEvent(
                run_id=run_id,
                thread_id=thread_id,
                label="turn-0",
                worktree_state="clean",
                commit=None,
            ),
        ]
        if request.limits.max_subagent_depth >= 1:  # doc 20 U33: one level, cap 0 = none
            child_run_id = f"{run_id}.1"
            events.append(
                SubagentStartedEvent(
                    run_id=run_id,
                    thread_id=thread_id,
                    child_run_id=child_run_id,
                    bot_id=STUB_CHILD_BOT_ID,
                )
            )
            events.append(
                SubagentDoneEvent(
                    run_id=run_id,
                    thread_id=thread_id,
                    child_run_id=child_run_id,
                    bot_id=STUB_CHILD_BOT_ID,
                    result="subagent finished",
                )
            )
        events.append(
            TurnDoneEvent(
                run_id=run_id,
                thread_id=thread_id,
                index=0,
                finish_reason="stop",
                usage=usage,
            )
        )
        return tuple(events)
