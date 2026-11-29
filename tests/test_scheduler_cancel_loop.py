"""R08-A6 · cancelling a **really parked** run through the real loop and park implementations.

The unit tests in `test_scheduler_runs.py` prove `cancel()` calls the injected abort seam and
records the terminal state. This file proves the seam is the right one: the abort callback is bound
to `LoopRuntime.abort`, the runtime is really parked on an `ask` (a real worktree, the real
`RuleApprovalGate`, the real `ToolRegistry`), and cancelling from another thread wakes the park and
ends the run with exactly one `run.cancelled(reason="aborted")` — while the scheduler row goes
`running → waiting_approval → cancelled` and the tool never executes.

That is the whole "delegating to `LoopRuntime.abort`/park close" acceptance in one executable
trace; it uses the same consumer protocol a later server/A01 composition root will use. The second
test is the counter-example that keeps the first honest: the same parked run can resume and finish,
so `waiting_approval → cancelled` is a real branch, not the only path through this wiring.
"""

from __future__ import annotations

import asyncio
import json
import queue
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

from postel_studio.runtime.approvals import InMemoryApprovalPark, RuleApprovalGate
from postel_studio.runtime.contract import ApprovalPolicy, ApprovalRule, RunRequest
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    AskEvent,
    RunCancelledEvent,
    RunDoneEvent,
    RunErrorEvent,
    ToolStartedEvent,
)
from postel_studio.runtime.fake import canonical_script, tool_call_script
from postel_studio.runtime.loop import LoopRuntime
from postel_studio.runtime.tools import ToolRegistry, approval_path_resolver
from postel_studio.scheduler import RunScheduler
from postel_studio.storage.run_queue import RunQueueStore
from tests.runtime_tools_util import (
    RecordingSink,
    ScriptedProvider,
    git_worktree,
    make_tool_request,
)

BOT = "bot-1"
THREAD = "thread-1"


def write_script(path: str, content: str) -> tuple[Any, ...]:
    """One `fs.write` tool-call round, then a plain stop (R02's scripted provider steps)."""
    return tool_call_script(
        call_id="call_1",
        name="fs.write",
        arguments=json.dumps({"path": path, "content": content}),
    )


def _seed(db_path: Path, scheduler: RunScheduler, request: RunRequest) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO bots (bot_id, name, created_at) VALUES (?, ?, 1.0)", (BOT, "parked-bot")
        )
        conn.execute(
            "INSERT INTO threads (thread_id, kind, bot_id, created_at, updated_at)"
            " VALUES (?, 'bot', ?, 1.0, 1.0)",
            (THREAD, BOT),
        )
    scheduler.submit(thread_id=request.thread_id, bot_id=request.bot_id, run_id=request.run_id)


def _parked_request(root: Path, registry: ToolRegistry) -> RunRequest:
    return replace(
        make_tool_request(root, registry),
        approval_policy=ApprovalPolicy(
            mode="ask", rules=(ApprovalRule(tool="fs.write", effect="require_approval"),)
        ),
    )


def _consume(
    runtime: LoopRuntime,
    request: RunRequest,
    scheduler: RunScheduler,
    events: list[AgentRuntimeEvent],
    asks: queue.Queue[AskEvent],
    loop_holder: list[asyncio.AbstractEventLoop],
) -> None:
    """The consumer protocol: map every runtime event to the matching scheduler action."""

    async def drive() -> None:
        loop_holder.append(asyncio.get_running_loop())
        async for event in runtime.run(request):
            events.append(event)
            if isinstance(event, AskEvent):
                scheduler.park(request.run_id)  # `ask` was emitted -> the run is parked
                asks.put(event)
            elif isinstance(event, RunCancelledEvent):
                scheduler.finish(request.run_id, "cancelled")
            elif isinstance(event, RunDoneEvent):
                scheduler.finish(request.run_id, "done")
            elif isinstance(event, RunErrorEvent):
                scheduler.finish(request.run_id, "failed", error_code=event.code)

    asyncio.run(drive())


def test_cancel_a_really_parked_run_through_loop_runtime(tmp_path: Path) -> None:
    """`ask` → cancel (via `LoopRuntime.abort`) → one `run.cancelled`, DB `cancelled`, no tool."""
    db_path = tmp_path / "state.db"
    root = git_worktree(tmp_path)
    sink = RecordingSink()
    registry = ToolRegistry(root, audit=sink, max_output_bytes=4096)
    provider = ScriptedProvider(
        [write_script("out.txt", "must not be written"), canonical_script()]
    )
    park = InMemoryApprovalPark()
    runtime = LoopRuntime(
        provider,
        executor=registry,
        gate=RuleApprovalGate(resolver=approval_path_resolver(root)),
        park=park,
    )
    request = _parked_request(root, registry)

    store = RunQueueStore(db_path)
    try:
        scheduler = RunScheduler(store)
        _seed(db_path, scheduler, request)
        assert scheduler.claim(request.run_id) is not None

        events: list[AgentRuntimeEvent] = []
        asks: queue.Queue[AskEvent] = queue.Queue()
        loop_holder: list[asyncio.AbstractEventLoop] = []
        errors: list[BaseException] = []

        def run_loop() -> None:
            try:
                _consume(runtime, request, scheduler, events, asks, loop_holder)
            except BaseException as error:
                errors.append(error)

        thread = threading.Thread(target=run_loop)
        thread.start()
        try:
            ask = asks.get(timeout=30)
            assert ask is not None
            # The consumer recorded the park before it published the ask.
            assert scheduler.require(request.run_id).state == "waiting_approval"

            def bridge(run_id: str) -> None:
                """The composition root's sync adapter for `LoopRuntime.abort` (async)."""
                future = asyncio.run_coroutine_threadsafe(runtime.abort(run_id), loop_holder[0])
                future.result(timeout=30)

            assert scheduler.cancel(request.run_id, abort=bridge).state == "cancelled"
        finally:
            thread.join(timeout=30)

        assert not thread.is_alive()
        assert not errors, errors
        terminal = events[-1]
        assert isinstance(terminal, RunCancelledEvent)
        assert terminal.reason == "aborted"
        assert not any(isinstance(event, ToolStartedEvent) for event in events)
        assert not (root / "out.txt").exists()
        assert sink.entries == []
        assert scheduler.require(request.run_id).state == "cancelled"
    finally:
        store.close()


def test_park_and_resume_through_the_real_loop(tmp_path: Path) -> None:
    """The same wiring with an `allow` decision: `waiting_approval → running → done`, tool runs."""
    db_path = tmp_path / "state.db"
    root = git_worktree(tmp_path)
    sink = RecordingSink()
    registry = ToolRegistry(root, audit=sink, max_output_bytes=4096)
    provider = ScriptedProvider([write_script("out.txt", "written"), canonical_script()])
    park = InMemoryApprovalPark()
    runtime = LoopRuntime(
        provider,
        executor=registry,
        gate=RuleApprovalGate(resolver=approval_path_resolver(root)),
        park=park,
    )
    request = _parked_request(root, registry)

    store = RunQueueStore(db_path)
    try:
        scheduler = RunScheduler(store)
        _seed(db_path, scheduler, request)
        assert scheduler.claim(request.run_id) is not None

        events: list[AgentRuntimeEvent] = []
        asks: queue.Queue[AskEvent] = queue.Queue()
        loop_holder: list[asyncio.AbstractEventLoop] = []
        errors: list[BaseException] = []

        def run_loop() -> None:
            try:
                _consume(runtime, request, scheduler, events, asks, loop_holder)
            except BaseException as error:
                errors.append(error)

        thread = threading.Thread(target=run_loop)
        thread.start()
        try:
            ask = asks.get(timeout=30)
            assert scheduler.require(request.run_id).state == "waiting_approval"
            # The service records the resume before it releases the parked wait.
            assert scheduler.unpark(request.run_id).state == "running"
            future = asyncio.run_coroutine_threadsafe(
                park.decide_by_id(ask.approval_id, allow=True), loop_holder[0]
            )
            future.result(timeout=30)
        finally:
            thread.join(timeout=30)

        assert not thread.is_alive()
        assert not errors, errors
        assert isinstance(events[-1], RunDoneEvent)
        assert scheduler.require(request.run_id).state == "done"
        assert (root / "out.txt").read_text(encoding="utf-8") == "written"
    finally:
        store.close()
