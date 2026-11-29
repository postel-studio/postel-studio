"""R06 · session lifecycle, the recording tee, restart resume and crash recovery (D6–D13).

The acceptance proof of this slice lives here: a run recorded through the real store + real JSONL is
reopened after the store is closed (a restart), resumed from its last checkpoint, and continued; a
run that dies mid-tool round is recovered as `interrupted` and its torn tool call is never replayed;
a stale checkpoint excludes exactly the unanchored tail; and a store failure propagates instead of
producing a run that only looks successful.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from postel_studio.runtime import (
    AgentRuntimeEvent,
    CheckpointEvent,
    FinishChunk,
    LoopRuntime,
    RunRequest,
    TextChunk,
    ToolStartedEvent,
    Usage,
    UsageChunk,
    event_to_dict,
    tool_call_script,
)
from postel_studio.runtime.compaction import HeuristicTokenEstimator
from postel_studio.runtime.session import SessionRunner
from postel_studio.runtime.store import (
    Checkpoint,
    RunStore,
    SessionClosedError,
    StoreError,
    UsageTotals,
)
from postel_studio.storage.run_store import SQLiteRunStore
from tests.session_util import (
    SYSTEM_PROMPT,
    THREAD_ID,
    AllowGate,
    RecordingExecutor,
    SequencedProvider,
    drain,
    fixed_clock,
    make_request,
    make_store,
    raw_connection,
    user_message,
)

STOP_SCRIPT = (TextChunk(delta="done"), FinishChunk(reason="stop"))
ESTIMATOR = HeuristicTokenEstimator()


def _loop(scripts: list[Any]) -> LoopRuntime:
    provider = SequencedProvider(scripts)
    return LoopRuntime(provider, executor=RecordingExecutor(), gate=AllowGate())


def _record(
    store: SQLiteRunStore,
    scripts: list[Any],
    *,
    request: RunRequest | None = None,
    persist_user: bool = True,
) -> Any:
    """Persist the user turn, then record one run; return the drained events + outcome holder."""
    runner = SessionRunner(store, clock=fixed_clock())
    run_request = make_request([user_message("hello")]) if request is None else request
    runner.create_session(run_request.thread_id, run_request.bot_id)
    if persist_user:
        runner.append_message(
            run_request.thread_id,
            run_request.messages[-1],
            key=f"{run_request.run_id}:user",
        )
    recorded = runner.record_run(run_request, _loop(scripts).run(run_request))
    return asyncio.run(drain(recorded))


class FailingStore:
    """A real store that fails on purpose (fault injection for the recorder's failure paths)."""

    def __init__(self, real: RunStore, *, fail: str, label: str = "turn") -> None:
        self._real = real
        self._fail = fail
        self._label = label

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def save_checkpoint(self, checkpoint: Checkpoint) -> Checkpoint:
        if self._fail == "save_checkpoint" and checkpoint.label == self._label:
            raise StoreError("injected checkpoint failure")
        return self._real.save_checkpoint(checkpoint)

    def append_event(self, event: AgentRuntimeEvent, *, key: str) -> Any:
        if self._fail == "append_event":
            raise StoreError("injected event failure")
        return self._real.append_event(event, key=key)


class ObservingStore:
    """Delegates to a real store and records the checkpoints written (assertion helper)."""

    def __init__(self, real: RunStore) -> None:
        self._real = real
        self.checkpoints: list[Checkpoint] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def save_checkpoint(self, checkpoint: Checkpoint) -> Checkpoint:
        self.checkpoints.append(checkpoint)
        return self._real.save_checkpoint(checkpoint)


# ---------------------------------------------------------------------------
# Recording (R06-A2/A3/A12)
# ---------------------------------------------------------------------------


def test_recording_a_run_persists_events_messages_usage_and_checkpoints(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        events = _record(store, [tool_call_script(name="fs.read"), STOP_SCRIPT])
        snapshot = store.read_thread(THREAD_ID)
        # 1. Every yielded run event is persisted, in order, with a store-assigned seq.
        run_events = [
            stored.event
            for stored in snapshot.events
            if not isinstance(stored.event, CheckpointEvent)
        ]
        assert run_events == events
        assert [stored.seq for stored in snapshot.events] == list(
            range(1, len(snapshot.events) + 1)
        )
        # 2. The projected messages mirror the loop's own history (the user turn was persisted by
        #    the caller; the tool round and the final answer were projected from the events).
        roles = [stored.message.role for stored in snapshot.messages]
        assert roles == ["user", "assistant", "tool", "assistant"]
        assert snapshot.messages[1].message.tool_calls[0].name == "fs.read"
        assert snapshot.messages[2].message.tool_call_id == "call_1"
        assert snapshot.messages[3].message.content == "done"
        # 3. Checkpoints: run-start, one per completed round, terminal.
        labels = [
            stored.event.label
            for stored in snapshot.events
            if isinstance(stored.event, CheckpointEvent)
        ]
        assert labels == ["run-start", "turn", "terminal"]
        assert snapshot.last_checkpoint is not None
        assert snapshot.last_checkpoint.label == "terminal"
        assert snapshot.last_checkpoint.message_seq == len(snapshot.messages)
        assert snapshot.last_checkpoint.turn_index == 2
        # 4. The run follows the terminal event.
        assert [run.state for run in snapshot.runs] == ["done"]
        # 5. The transcript on disk equals the index.
        reloaded = store.reload_transcript(THREAD_ID)
        assert reloaded.records == snapshot.messages
        assert reloaded.consistent is True
        # 6. The session was created on demand and is active.
        assert snapshot.session is not None
        assert snapshot.session.state == "active"
    finally:
        store.close()


def test_usage_rows_are_recorded_per_round(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        tool_round = (
            TextChunk(delta="calling"),
            *tool_call_script(name="fs.read")[:-1],
            UsageChunk(usage=Usage(prompt_tokens=5, completion_tokens=1)),
            FinishChunk(reason="tool_calls"),
        )
        stop_round = (
            TextChunk(delta="done"),
            UsageChunk(usage=Usage(prompt_tokens=9, completion_tokens=2)),
            FinishChunk(reason="stop"),
        )
        runner = SessionRunner(store, clock=fixed_clock())
        request = make_request([user_message()])
        runner.create_session(THREAD_ID, request.bot_id)
        runner.append_message(THREAD_ID, request.messages[-1], key="run-1:user")
        recorded = runner.record_run(request, _loop([tool_round, stop_round]).run(request))
        asyncio.run(drain(recorded))
        raw = raw_connection(tmp_path)
        try:
            rows = raw.execute("SELECT prompt_tokens, completion_tokens FROM usage").fetchall()
        finally:
            raw.close()
        assert [(row["prompt_tokens"], row["completion_tokens"]) for row in rows] == [
            (5, 1),
            (9, 2),
        ]
        assert recorded.outcome is not None
        assert recorded.outcome.usage == UsageTotals(
            prompt_tokens=14, completion_tokens=3, cached_tokens=0, cost_micros=0
        )
    finally:
        store.close()


def test_recorded_run_is_a_transparent_tee(tmp_path: Path) -> None:
    scripts = [tool_call_script(name="fs.read"), STOP_SCRIPT]
    plain_dir = tmp_path / "plain"
    recorded_dir = tmp_path / "recorded"
    plain_dir.mkdir()
    recorded_dir.mkdir()
    plain = make_store(plain_dir)
    recording = make_store(recorded_dir)
    try:
        request = make_request([user_message()])
        plain_events = asyncio.run(drain(_loop(list(scripts)).run(request)))
        recording_runner = SessionRunner(recording, clock=fixed_clock())
        recorded_events = asyncio.run(
            drain(recording_runner.record_run(request, _loop(list(scripts)).run(request)))
        )
        assert [event_to_dict(event) for event in recorded_events] == [
            event_to_dict(event) for event in plain_events
        ]
    finally:
        plain.close()
        recording.close()


def test_store_failure_propagates_out_of_the_recorder(tmp_path: Path) -> None:
    real = make_store(tmp_path)
    failing = FailingStore(real, fail="append_event")
    try:
        runner = SessionRunner(failing, clock=fixed_clock())
        request = make_request([user_message()])
        recorded = runner.record_run(request, _loop([STOP_SCRIPT]).run(request))

        async def consume() -> None:
            async for _event in recorded:
                pass

        with pytest.raises(StoreError):
            asyncio.run(consume())
        # The run row was registered before the first event, so it is recoverable — and the run is
        # `running`, not a fake success.
        assert [run.state for run in real.read_thread(THREAD_ID).runs] == ["running"]
        report = real.recover()
        assert [run.state for run in report.recovered] == ["interrupted"]
    finally:
        real.close()


# ---------------------------------------------------------------------------
# Restart + resume (R06-A4/A7/A10)
# ---------------------------------------------------------------------------


def test_restart_resumes_from_the_last_checkpoint(tmp_path: Path) -> None:
    first = make_store(tmp_path)
    try:
        _record(first, [tool_call_script(name="fs.read"), STOP_SCRIPT])
        before = first.read_thread(THREAD_ID)
        before_bytes = Path(first.reload_transcript(THREAD_ID).path or "").read_bytes()
        assert [message.message.role for message in before.messages] == [
            "user",
            "assistant",
            "tool",
            "assistant",
        ]
    finally:
        first.close()

    # Restart: a brand-new connection and a brand-new runner over the same files.
    second = make_store(tmp_path)
    try:
        runner = SessionRunner(second, clock=fixed_clock())
        plan = runner.resume(THREAD_ID, system_prompt=SYSTEM_PROMPT, budget_tokens=100_000)
        assert plan.anchored is True
        assert plan.checkpoint is not None and plan.checkpoint.label == "terminal"
        assert plan.history == before.messages
        assert plan.prompt == tuple(message.message for message in plan.history)
        assert plan.interrupted == ()

        follow_up = user_message("and then?")
        runner.append_message(THREAD_ID, follow_up, key="run-2:user")
        resumed_request = make_request([*plan.prompt, follow_up], run_id="run-2", origin="resume")
        provider = SequencedProvider([STOP_SCRIPT])
        loop = LoopRuntime(provider, executor=RecordingExecutor(), gate=AllowGate())
        recorded = runner.record_run(
            resumed_request, loop.run(resumed_request), compaction=plan.compaction
        )
        asyncio.run(drain(recorded))
        # The resumed run really saw the recorded history (plus the new user message).
        assert provider.requests[0].messages == (*plan.prompt, follow_up)
        snapshot = second.read_thread(THREAD_ID)
        assert [run.run_id for run in snapshot.runs] == ["run-1", "run-2"]
        assert [run.state for run in snapshot.runs] == ["done", "done"]
        assert snapshot.last_checkpoint is not None
        assert snapshot.last_checkpoint.run_id == "run-2"
        assert snapshot.last_checkpoint.message_seq == len(snapshot.messages) == 6
        assert snapshot.messages[:4] == before.messages
        # Append-only: the pre-restart transcript is a byte prefix of the new one.
        after_bytes = Path(second.reload_transcript(THREAD_ID).path or "").read_bytes()
        assert after_bytes.startswith(before_bytes)
        reloaded = second.reload_transcript(THREAD_ID)
        assert reloaded.records == snapshot.messages
        assert reloaded.consistent is True
    finally:
        second.close()


def test_empty_session_resumes_unanchored(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        runner = SessionRunner(store, clock=fixed_clock())
        runner.create_session(THREAD_ID, "bot-1")
        plan = runner.resume(THREAD_ID, budget_tokens=10_000)
        assert plan.checkpoint is None
        assert plan.anchored is False
        assert plan.history == ()
        assert plan.prompt == ()
        assert plan.compaction is None
        assert plan.unanchored == ()
    finally:
        store.close()


def test_closed_session_is_not_resumable(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        runner = SessionRunner(store, clock=fixed_clock())
        _record(store, [STOP_SCRIPT])
        runner.close_session(THREAD_ID)
        with pytest.raises(SessionClosedError):
            runner.resume(THREAD_ID, budget_tokens=10_000)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Crash recovery (R06-A5/A6)
# ---------------------------------------------------------------------------


def test_crash_mid_tool_round_recovers_interrupted_without_tool_result(tmp_path: Path) -> None:
    first = make_store(tmp_path)
    try:
        runner = SessionRunner(first, clock=fixed_clock())
        request = make_request([user_message()])
        runner.create_session(THREAD_ID, request.bot_id)
        runner.append_message(THREAD_ID, request.messages[-1], key="run-1:user")
        recorded = runner.record_run(
            request, _loop([tool_call_script(name="fs.read"), STOP_SCRIPT]).run(request)
        )

        async def consume_until_tool_started() -> None:
            async for event in recorded:
                if isinstance(event, ToolStartedEvent):
                    await recorded.aclose()
                    return

        asyncio.run(consume_until_tool_started())
        assert recorded.outcome is None  # no invented success
        # The torn tool call is visible as an event, but it never became a message.
        snapshot = first.read_thread(THREAD_ID)
        assert [message.message.role for message in snapshot.messages] == ["user"]
        assert any(stored.type == "tool.started" for stored in snapshot.events)
        assert not any(stored.type == "tool.done" for stored in snapshot.events)
        assert [run.state for run in snapshot.runs] == ["running"]
    finally:
        first.close()

    # Restart: recovery must report interruption and anchor the session at the pre-run checkpoint.
    second = make_store(tmp_path)
    try:
        runner = SessionRunner(second, clock=fixed_clock())
        plan = runner.resume(THREAD_ID, system_prompt=SYSTEM_PROMPT, budget_tokens=100_000)
        assert [run.state for run in plan.interrupted] == ["interrupted"]
        assert plan.anchored is True
        assert [message.message.role for message in plan.history] == ["user"]
        snapshot = second.read_thread(THREAD_ID)
        assert "finished_from_terminal_event" not in plan.recovery.anomalies
        assert [run.state for run in snapshot.runs] == ["interrupted"]
        # No partial tool result was replayed into history.
        assert [message.message.role for message in snapshot.messages] == ["user"]
        assert snapshot.session is not None and snapshot.session.state == "active"
        # The session is resumable: a new run continues from the recorded user turn.
        resumed = make_request([user_message("retry")], run_id="run-2", origin="resume")
        provider = SequencedProvider([STOP_SCRIPT])
        loop = LoopRuntime(provider, executor=RecordingExecutor(), gate=AllowGate())
        recorded = runner.record_run(resumed, loop.run(resumed))
        asyncio.run(drain(recorded))
        assert provider.requests[0].messages == (user_message("retry"),)
        assert [run.state for run in second.read_thread(THREAD_ID).runs] == [
            "interrupted",
            "done",
        ]
    finally:
        second.close()


def test_stale_checkpoint_excludes_unanchored_messages(tmp_path: Path) -> None:
    """Crash between the message write and its checkpoint: resume uses the checkpoint only."""
    real = make_store(tmp_path)
    failing = FailingStore(real, fail="save_checkpoint", label="turn")
    try:
        runner = SessionRunner(failing, clock=fixed_clock())
        request = make_request([user_message()])
        real.create_session(THREAD_ID, request.bot_id)
        real.append_message(THREAD_ID, request.messages[-1], key="run-1:user")
        recorded = runner.record_run(
            request, _loop([tool_call_script(name="fs.read"), STOP_SCRIPT]).run(request)
        )

        async def consume() -> None:
            async for _event in recorded:
                pass

        with pytest.raises(StoreError):
            asyncio.run(consume())
        written = real.read_thread(THREAD_ID).messages
        assert [message.message.role for message in written] == ["user", "assistant", "tool"]
        stale = real.read_thread(THREAD_ID).last_checkpoint
        assert stale is not None
        assert stale.label == "run-start"
    finally:
        real.close()

    restarted = make_store(tmp_path)
    try:
        runner = SessionRunner(restarted, clock=fixed_clock())
        plan = runner.resume(THREAD_ID, system_prompt=SYSTEM_PROMPT, budget_tokens=100_000)
        assert plan.anchored is True
        assert [message.seq for message in plan.history] == [1]  # only the pre-run user turn
        assert [message.seq for message in plan.unanchored] == [2, 3]
        assert plan.recovery.unanchored == (2, 3)
        assert [run.state for run in plan.interrupted] == ["interrupted"]
    finally:
        restarted.close()


# ---------------------------------------------------------------------------
# Compaction on resume (R06-A8)
# ---------------------------------------------------------------------------


def _three_turn_history(store: SQLiteRunStore) -> list[Any]:
    """Three runs (three user turns) so compaction has older turns to replace with a summary."""
    runner = SessionRunner(store, clock=fixed_clock())
    runner.create_session(THREAD_ID, "bot-1")
    for index in range(3):
        question = user_message(f"question {index}: " + "x" * 300)
        request = make_request([question], run_id=f"run-{index + 1}")
        runner.append_message(THREAD_ID, request.messages[-1], key=f"run-{index + 1}:user")
        recorded = runner.record_run(request, _loop([STOP_SCRIPT]).run(request))
        asyncio.run(drain(recorded))
    return list(store.read_thread(THREAD_ID).messages)


def test_resume_records_the_compaction_in_the_run_start_checkpoint(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        history = _three_turn_history(store)
        full = ESTIMATOR.estimate(SYSTEM_PROMPT) + sum(
            ESTIMATOR.estimate_message(message.message) for message in history
        )
        budget = full - 10
        runner = SessionRunner(store, clock=fixed_clock())
        plan = runner.resume(
            THREAD_ID, system_prompt=SYSTEM_PROMPT, budget_tokens=budget, recent_turns=1
        )
        assert plan.compaction is not None
        assert plan.compaction.applied is True
        assert plan.compaction.fits is True
        assert plan.compaction.summary is not None
        assert plan.compaction.dropped_count > 0

        observing = ObservingStore(store)
        resumed_runner = SessionRunner(observing, clock=fixed_clock())
        resumed = make_request(
            [*plan.prompt, user_message("next")], run_id="run-4", origin="resume"
        )
        resumed_runner.append_message(THREAD_ID, resumed.messages[-1], key="run-4:user")
        recorded = resumed_runner.record_run(
            resumed,
            _loop([STOP_SCRIPT]).run(resumed),
            compaction=plan.compaction,
        )
        asyncio.run(drain(recorded))
        run_start = observing.checkpoints[0]
        assert run_start.label == "run-start"
        assert run_start.run_id == "run-4"
        assert run_start.compaction is not None
        assert run_start.compaction.dropped_count == plan.compaction.dropped_count
        assert run_start.compaction.budget_tokens == budget
        # The raw history is untouched: compaction changed only the prompt, never the transcript.
        snapshot = store.read_thread(THREAD_ID)
        assert len(snapshot.messages) == len(history) + 2
        assert store.reload_transcript(THREAD_ID).records == snapshot.messages
    finally:
        store.close()


def test_resume_compaction_is_deterministic_across_restarts(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        history = _three_turn_history(store)
        last_turn = history[-2:]
        budget = sum(ESTIMATOR.estimate_message(message.message) for message in last_turn) + 120
        first = SessionRunner(store, clock=fixed_clock()).resume(
            THREAD_ID, system_prompt=SYSTEM_PROMPT, budget_tokens=budget, recent_turns=1
        )
    finally:
        store.close()
    restarted = make_store(tmp_path)
    try:
        second = SessionRunner(restarted, clock=fixed_clock()).resume(
            THREAD_ID, system_prompt=SYSTEM_PROMPT, budget_tokens=budget, recent_turns=1
        )
        assert first.compaction == second.compaction
        assert first.prompt == second.prompt
        assert first.history == second.history
    finally:
        restarted.close()
