"""R08 · the single-process run scheduler: claim, states, restart safety, cancel, resume.

Every test below uses a **real SQLite `state.db`** under `tmp_path` (created by the shipped
migration path through :class:`~postel_studio.storage.run_queue.RunQueueStore`) and, where the
acceptance is about concurrency, **real threads with their own connections**. Nothing about the
claim is mocked: the race is the SQLite write lock.

The boundary matrix in `docs/design/issues/R08-scheduler.md` §3 is the enumeration these tests
follow (two concurrent claims, restart during each of the seven states, cancel queued vs running
vs parked, Bot deleted while queued, database locked, stale running row, double dispatch after a
crash). Test names match the spec's acceptance → test map.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from postel_studio.domain.state import StateError
from postel_studio.scheduler import (
    ACTIVE_RUN_STATES,
    DISPATCH_RETURNED_REASON,
    RUN_STATES,
    TERMINAL_RUN_STATES,
    IllegalTransitionError,
    RunNotFoundError,
    RunNotResumableError,
    RunRecord,
    RunScheduler,
    SchedulerError,
    transition_ok,
)
from postel_studio.storage.run_queue import (
    BOT_UNAVAILABLE_REASON,
    RunQueueLockedError,
    RunQueueStore,
)

# Two ids whose rows a test needs; the schema's `threads` CHECK wants exactly one target, and a
# Bot's name is globally unique (D04a), so the helpers below use distinct names.
BOT = "bot_a"
THREAD = "thread_1"
OTHER_BOT = "bot_b"
OTHER_THREAD = "thread_2"
THREADS = 8


# ---------------------------------------------------------------------------
# Fixtures / helpers (real SQLite only)
# ---------------------------------------------------------------------------


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """A fresh `state.db` path (the first store to open it runs the real migration)."""
    return tmp_path / "state.db"


def seed_bot(
    db_path: Path, bot_id: str = BOT, *, name: str | None = None, deleted: bool = False
) -> None:
    """Insert one v10 `bots` row (the scheduler only reads `deleted_at`)."""
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO bots (bot_id, name, created_at, deleted_at) VALUES (?, ?, ?, ?)",
            (bot_id, name if name is not None else f"bot-{bot_id}", 1.0, 1.0 if deleted else None),
        )


def seed_thread(db_path: Path, thread_id: str = THREAD, bot_id: str = BOT) -> None:
    """Insert one bot-thread (v8 `threads` requires exactly one target)."""
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO threads (thread_id, kind, bot_id, created_at, updated_at)"
            " VALUES (?, 'bot', ?, 1.0, 1.0)",
            (thread_id, bot_id),
        )


def force_state(db_path: Path, run_id: str, state: str) -> None:
    """Put a run row into an arbitrary state (the only way to construct some boundary rows)."""
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE runs SET state = ?,"
            " started_at = CASE WHEN started_at IS NULL AND ? != 'queued'"
            " THEN 2.0 ELSE started_at END,"
            " finished_at = CASE WHEN ? IN ('done','failed','cancelled','interrupted')"
            " THEN 3.0 ELSE finished_at END"
            " WHERE run_id = ?",
            (state, state, state, run_id),
        )


def seed_run(
    db_path: Path,
    run_id: str,
    state: str,
    *,
    bot_id: str = BOT,
    thread_id: str = THREAD,
) -> None:
    """Seed a run row in ``state`` without going through the scheduler (boundary construction)."""
    seed_bot(db_path, bot_id, name=f"bot-{bot_id}")
    seed_thread(db_path, thread_id, bot_id)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at,"
            " started_at, finished_at) VALUES (?, ?, ?, ?, 'user', 1.0, NULL, NULL)",
            (run_id, thread_id, bot_id, state),
        )
    force_state(db_path, run_id, state)


def enqueue(
    scheduler: RunScheduler,
    *,
    thread_id: str = THREAD,
    bot_id: str = BOT,
    run_id: str | None = None,
) -> RunRecord:
    return scheduler.submit(thread_id=thread_id, bot_id=bot_id, run_id=run_id)


def audit_rows(db_path: Path, action: str) -> list[tuple[str, dict[str, Any]]]:
    """`(subject, decoded payload)` for one audit action, oldest first."""
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT subject, payload_json FROM audit_log WHERE action = ?"
            " ORDER BY created_at, audit_id",
            (action,),
        ).fetchall()
    return [(str(subject), json.loads(payload)) for subject, payload in rows]


# ---------------------------------------------------------------------------
# A1 — transactional claim / no double dispatch (real threads)
# ---------------------------------------------------------------------------


def test_concurrent_claims_have_exactly_one_winner(db_path: Path) -> None:
    """Eight real threads, eight connections, one queued run: exactly one claim wins."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        run = enqueue(RunScheduler(store))

    winners: list[RunRecord] = []
    failures: list[BaseException] = []
    lock = threading.Lock()
    barrier = threading.Barrier(THREADS)

    def claimer() -> None:
        try:
            with RunQueueStore(db_path) as thread_store:
                scheduler = RunScheduler(thread_store)
                barrier.wait(timeout=30)
                claimed = scheduler.claim(run.run_id)
                if claimed is not None:
                    with lock:
                        winners.append(claimed)
        except BaseException as error:
            with lock:
                failures.append(error)

    threads = [threading.Thread(target=claimer) for _ in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not failures, failures
    assert len(winners) == 1, [record.run_id for record in winners]
    winner = winners[0]
    assert winner.state == "running"
    assert winner.started_at is not None
    with RunQueueStore(db_path) as store:
        # The row itself says "running" exactly once; nothing double-wrote it.
        stored = RunScheduler(store).require(run.run_id)
        assert stored.state == "running"
        assert stored.started_at == winner.started_at


def test_concurrent_dispatch_invokes_the_worker_exactly_once(db_path: Path) -> None:
    """Race `dispatch` from eight threads: the worker runs once, the run reaches terminal."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        run = enqueue(RunScheduler(store))

    calls: list[str] = []
    results: list[RunRecord | None] = []
    failures: list[BaseException] = []
    lock = threading.Lock()
    barrier = threading.Barrier(THREADS)

    def dispatcher() -> None:
        try:
            with RunQueueStore(db_path) as thread_store:
                scheduler = RunScheduler(thread_store)

                def worker(record: RunRecord) -> None:
                    with lock:
                        calls.append(record.run_id)
                    scheduler.finish(record.run_id, "done")

                barrier.wait(timeout=30)
                claimed = scheduler.dispatch(run.run_id, worker)
                with lock:
                    results.append(claimed)
        except BaseException as error:
            with lock:
                failures.append(error)

    threads = [threading.Thread(target=dispatcher) for _ in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not failures, failures
    assert calls == [run.run_id]
    assert sum(result is not None for result in results) == 1
    with RunQueueStore(db_path) as store:
        assert RunScheduler(store).require(run.run_id).state == "done"


# ---------------------------------------------------------------------------
# A2 — one active run per Bot (BUSY), parked runs only block their own Bot
# ---------------------------------------------------------------------------


def test_one_active_run_per_bot_is_busy(db_path: Path) -> None:
    """A second active run for the same Bot is BUSY; another Bot is unaffected."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        seed_bot(db_path, OTHER_BOT)
        seed_thread(db_path, OTHER_THREAD, OTHER_BOT)
        scheduler = RunScheduler(store)
        first = enqueue(scheduler)
        with pytest.raises(StateError) as error:
            enqueue(scheduler)
        assert error.value.code == "BUSY"
        # A different Bot still has its own slot.
        other = enqueue(scheduler, thread_id=OTHER_THREAD, bot_id=OTHER_BOT)
        assert scheduler.claim(other.run_id) is not None
        # Finishing frees the first Bot.
        assert scheduler.claim(first.run_id) is not None
        scheduler.finish(first.run_id, "done")
        assert enqueue(scheduler) is not None


def test_concurrent_submits_have_exactly_one_winner(db_path: Path) -> None:
    """Check-then-insert race: the D01 partial unique index is the data-level backstop (BUSY)."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
    successes: list[RunRecord] = []
    busy: list[StateError] = []
    failures: list[BaseException] = []
    lock = threading.Lock()
    barrier = threading.Barrier(THREADS)

    def submitter() -> None:
        try:
            with RunQueueStore(db_path) as thread_store:
                scheduler = RunScheduler(thread_store)
                barrier.wait(timeout=30)
                try:
                    record = enqueue(scheduler)
                except StateError as error:
                    with lock:
                        busy.append(error)
                else:
                    with lock:
                        successes.append(record)
        except BaseException as error:
            with lock:
                failures.append(error)

    threads = [threading.Thread(target=submitter) for _ in range(THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not failures, failures
    assert len(successes) == 1
    assert len(busy) == THREADS - 1
    assert {error.code for error in busy} == {"BUSY"}
    with RunQueueStore(db_path) as store:
        assert len(RunScheduler(store).active()) == 1


def test_waiting_approval_does_not_block_another_bot(db_path: Path) -> None:
    """A parked run holds its own Bot only; another Bot can submit, claim and run."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        seed_bot(db_path, OTHER_BOT)
        seed_thread(db_path, OTHER_THREAD, OTHER_BOT)
        scheduler = RunScheduler(store)
        parked = enqueue(scheduler)
        assert scheduler.claim(parked.run_id) is not None
        assert scheduler.park(parked.run_id).state == "waiting_approval"
        other = enqueue(scheduler, thread_id=OTHER_THREAD, bot_id=OTHER_BOT)
        assert scheduler.claim(other.run_id) is not None
        assert scheduler.finish(other.run_id, "done").state == "done"
        assert scheduler.require(parked.run_id).state == "waiting_approval"
        assert len(scheduler.active()) == 1


def test_submit_refuses_unknown_or_tombstoned_bot(db_path: Path) -> None:
    """An unknown/tombstoned Bot is refused before any row is written (INVALID_PARAMS)."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path, deleted=True)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        with pytest.raises(StateError) as unknown:
            scheduler.submit(thread_id=THREAD, bot_id="bot_missing")
        assert unknown.value.code == "INVALID_PARAMS"
        with pytest.raises(StateError) as tombstoned:
            enqueue(scheduler)
        assert tombstoned.value.code == "INVALID_PARAMS"
        assert scheduler.active() == ()
        with sqlite3.connect(db_path) as conn:
            assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# A3 — the transition table
# ---------------------------------------------------------------------------

# Deliberately hard-coded from doc 16 §7 / R08 D2, not imported from the module: a table that
# mirrors the implementation cannot tell whether either still matches the design.
_EXPECTED_EDGES = {
    "queued": {"running", "cancelled"},
    "running": {"waiting_approval", "done", "failed", "cancelled", "interrupted"},
    "waiting_approval": {"running", "cancelled", "interrupted"},
    "done": set(),
    "failed": set(),
    "cancelled": set(),
    "interrupted": set(),
}


def test_transition_table_matches_doc_16() -> None:
    assert set(RUN_STATES) == set(_EXPECTED_EDGES)
    assert set(ACTIVE_RUN_STATES) == {"queued", "running", "waiting_approval"}
    assert set(TERMINAL_RUN_STATES) == {"done", "failed", "cancelled", "interrupted"}
    for current in RUN_STATES:
        for target in RUN_STATES:
            expected = target in _EXPECTED_EDGES[current]
            assert transition_ok(current, target) is expected, (current, target)


def test_transition_table_is_enforced(db_path: Path) -> None:
    """Illegal edges are refused before any write; legal ones agree with the table."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        run = enqueue(scheduler)
        with pytest.raises(IllegalTransitionError):
            scheduler.finish(run.run_id, "done")  # queued -> done is not an edge
        with pytest.raises(IllegalTransitionError):
            scheduler.unpark(run.run_id)  # queued -> running is claim's job, not unpark's
        assert scheduler.require(run.run_id).state == "queued"
        assert scheduler.claim(run.run_id) is not None
        assert scheduler.park(run.run_id).state == "waiting_approval"
        assert scheduler.unpark(run.run_id).state == "running"
        assert scheduler.finish(run.run_id, "done").state == "done"
        with pytest.raises(IllegalTransitionError):
            scheduler.park(run.run_id)


def test_first_terminal_wins_and_same_terminal_is_idempotent(db_path: Path) -> None:
    """A repeated terminal is a no-op; a different terminal is refused (cancel vs loop race)."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        run = enqueue(scheduler)
        assert scheduler.claim(run.run_id) is not None
        first = scheduler.finish(run.run_id, "done")
        assert scheduler.finish(run.run_id, "done") == first
        with pytest.raises(IllegalTransitionError):
            scheduler.finish(run.run_id, "failed", error_code="INTERNAL")
        with pytest.raises(IllegalTransitionError):
            scheduler.finish(run.run_id, "cancelled")


# ---------------------------------------------------------------------------
# A4 — restart recovery
# ---------------------------------------------------------------------------


def test_restart_marks_every_state_exactly_once(db_path: Path) -> None:
    """Walk all seven states: only `running`/`waiting_approval` become `interrupted`."""
    with RunQueueStore(db_path) as store:
        scheduler = RunScheduler(store)
        ids: dict[str, str] = {}
        for index, state in enumerate(RUN_STATES):
            run_id = f"run_{index}"
            seed_run(db_path, run_id, state, bot_id=f"bot_{index}", thread_id=f"thread_{index}")
            ids[state] = run_id
        report = scheduler.recover_after_restart(reason="test restart")
        assert set(report.interrupted_ids) == {ids["running"], ids["waiting_approval"]}
        assert scheduler.require(ids["queued"]).state == "queued"
        for terminal in TERMINAL_RUN_STATES:
            assert scheduler.require(ids[terminal]).state == terminal
        # Everything the index counts as active is now either the untouched queued row or terminal.
        assert [record.state for record in scheduler.active()] == ["queued"]
        # Recovery is idempotent.
        assert scheduler.recover_after_restart().interrupted == ()
        # An interrupted row is unreachable for dispatch.
        assert scheduler.claim(ids["running"]) is None
        assert scheduler.claim(ids["waiting_approval"]) is None


def test_restart_interrupts_in_flight_runs_with_a_reason(db_path: Path) -> None:
    """The reason is persisted to `audit_log` in the same transaction as the transition."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        seed_bot(db_path, "bot_parked")
        seed_thread(db_path, "thread_parked", "bot_parked")
        scheduler = RunScheduler(store)
        running = enqueue(scheduler)
        parked = enqueue(scheduler, thread_id="thread_parked", bot_id="bot_parked")
        assert scheduler.claim(running.run_id) is not None
        assert scheduler.claim(parked.run_id) is not None
        assert scheduler.park(parked.run_id).state == "waiting_approval"

        report = scheduler.recover_after_restart(reason="kernel restart in the test")
        assert set(report.interrupted_ids) == {running.run_id, parked.run_id}
        for record in report.interrupted:
            assert record.state == "interrupted"
            assert record.finished_at is not None
        rows = audit_rows(db_path, "run.interrupted")
        assert {subject for subject, _payload in rows} == {running.run_id, parked.run_id}
        for _subject, payload in rows:
            assert payload["reason"] == "kernel restart in the test"
        assert {payload["from"] for _subject, payload in rows} == {"running", "waiting_approval"}
        # No fake-running row survives the restart.
        with sqlite3.connect(db_path) as conn:
            in_flight = conn.execute(
                "SELECT COUNT(*) FROM runs WHERE state IN ('running', 'waiting_approval')"
            ).fetchone()[0]
        assert in_flight == 0


def test_restart_keeps_queued_runs_dispatchable(db_path: Path) -> None:
    """A queued run never started, so a restart must not interrupt it."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        run = enqueue(scheduler)
        report = scheduler.recover_after_restart()
        assert report.interrupted == ()
        assert [record.run_id for record in report.queued] == [run.run_id]
        assert scheduler.claim(run.run_id) is not None


def test_stale_running_row_is_never_reclaimed(db_path: Path) -> None:
    """A `running` row with no worker (crashed process) is not claimable, only recoverable."""
    with RunQueueStore(db_path) as store:
        seed_run(db_path, "run_stale", "running")
        scheduler = RunScheduler(store)
        assert scheduler.claim("run_stale") is None
        calls: list[str] = []
        assert scheduler.dispatch("run_stale", lambda record: calls.append(record.run_id)) is None
        assert calls == []
        report = scheduler.recover_after_restart()
        assert report.interrupted_ids == ("run_stale",)


# ---------------------------------------------------------------------------
# A5 — checkpoints and resume
# ---------------------------------------------------------------------------


def test_checkpoint_round_trip_and_terminal_refusal(db_path: Path) -> None:
    """The checkpoint is opaque JSON while active; a terminal run refuses a new one."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        run = enqueue(scheduler)
        assert scheduler.claim(run.run_id) is not None
        payload: dict[str, object] = {"label": "turn", "turn_index": 2, "message_seq": 7}
        saved = scheduler.save_checkpoint(run.run_id, payload)
        assert saved.checkpoint_json is not None
        assert scheduler.checkpoint(run.run_id) == payload
        scheduler.finish(run.run_id, "done")
        with pytest.raises(IllegalTransitionError):
            scheduler.save_checkpoint(run.run_id, payload)


def test_corrupt_checkpoint_is_refused(db_path: Path) -> None:
    """A hand-edited checkpoint is refused, never half-resumed."""
    with RunQueueStore(db_path) as store:
        seed_run(db_path, "run_corrupt", "interrupted")
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                "UPDATE runs SET checkpoint_json = 'not-json' WHERE run_id = ?",
                ("run_corrupt",),
            )
        scheduler = RunScheduler(store)
        with pytest.raises(SchedulerError):
            scheduler.checkpoint("run_corrupt")


def test_resume_creates_a_new_queued_run_from_the_last_checkpoint(db_path: Path) -> None:
    """Resume is a new `queued` run (origin=resume, parent link); the source stays terminal."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        source = enqueue(scheduler)
        assert scheduler.claim(source.run_id) is not None
        payload: dict[str, object] = {"label": "turn", "turn_index": 1}
        scheduler.save_checkpoint(source.run_id, payload)
        force_state(db_path, source.run_id, "interrupted")

        resumed = scheduler.resume(source.run_id)
        assert resumed.run_id != source.run_id
        assert resumed.state == "queued"
        assert resumed.origin == "resume"
        assert resumed.parent_run_id == source.run_id
        assert resumed.thread_id == source.thread_id
        assert resumed.bot_id == source.bot_id
        assert scheduler.checkpoint(resumed.run_id) == payload
        # The source is history now: still interrupted, never re-dispatched.
        assert scheduler.require(source.run_id).state == "interrupted"
        assert scheduler.claim(source.run_id) is None
        assert scheduler.claim(resumed.run_id) is not None


def test_resume_refuses_what_cannot_be_resumed(db_path: Path) -> None:
    """Wrong state, no checkpoint, or a busy Bot are all refused with a registered outcome."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        queued = enqueue(scheduler)
        with pytest.raises(RunNotResumableError):
            scheduler.resume(queued.run_id)
        assert scheduler.claim(queued.run_id) is not None
        scheduler.finish(queued.run_id, "cancelled")
        with pytest.raises(RunNotResumableError):  # cancelled without a checkpoint
            scheduler.resume(queued.run_id)
        # A checkpointed interrupted run cannot resume while the Bot already has an active run.
        checkpointed = enqueue(scheduler, run_id="run_checkpointed")
        assert scheduler.claim(checkpointed.run_id) is not None
        scheduler.save_checkpoint(checkpointed.run_id, {"label": "turn"})
        force_state(db_path, checkpointed.run_id, "interrupted")
        active = enqueue(scheduler)
        assert scheduler.claim(active.run_id) is not None
        with pytest.raises(StateError) as busy:
            scheduler.resume(checkpointed.run_id)
        assert busy.value.code == "BUSY"


# ---------------------------------------------------------------------------
# A6 — cancel in every state
# ---------------------------------------------------------------------------


def test_cancel_queued_run_needs_no_abort_and_frees_the_bot(db_path: Path) -> None:
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        run = enqueue(scheduler)
        aborts: list[str] = []
        cancelled = scheduler.cancel(run.run_id, abort=aborts.append)
        assert cancelled.state == "cancelled"
        assert cancelled.finished_at is not None
        assert aborts == []
        # The Bot is free again: the partial unique index no longer sees an active row.
        assert enqueue(scheduler) is not None


def test_cancel_running_and_parked_runs_delegate_to_the_abort_seam(db_path: Path) -> None:
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        seed_bot(db_path, "bot_parked")
        seed_thread(db_path, "thread_parked", "bot_parked")
        scheduler = RunScheduler(store)
        running = enqueue(scheduler)
        parked = enqueue(scheduler, thread_id="thread_parked", bot_id="bot_parked")
        assert scheduler.claim(running.run_id) is not None
        assert scheduler.claim(parked.run_id) is not None
        assert scheduler.park(parked.run_id).state == "waiting_approval"
        aborts: list[str] = []

        assert scheduler.cancel(running.run_id, abort=aborts.append).state == "cancelled"
        assert scheduler.cancel(parked.run_id, abort=aborts.append).state == "cancelled"
        assert aborts == [running.run_id, parked.run_id]
        # A loop terminal that lands after the cancel is a same-terminal no-op.
        assert scheduler.finish(running.run_id, "cancelled").state == "cancelled"


def test_cancel_after_terminal_returns_it_and_cancel_unknown_raises(db_path: Path) -> None:
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        run = enqueue(scheduler)
        assert scheduler.claim(run.run_id) is not None
        done = scheduler.finish(run.run_id, "done")
        aborts: list[str] = []
        assert scheduler.cancel(run.run_id, abort=aborts.append) == done
        assert aborts == []
        with pytest.raises(RunNotFoundError):
            scheduler.cancel("run_unknown")


def test_cancel_propagates_an_abort_failure_without_changing_state(db_path: Path) -> None:
    """Recording a cancel whose worker was never signalled would be a fake state (R08 D7)."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        run = enqueue(scheduler)
        assert scheduler.claim(run.run_id) is not None

        def broken_abort(_run_id: str) -> None:
            raise RuntimeError("abort channel is down")

        with pytest.raises(RuntimeError):
            scheduler.cancel(run.run_id, abort=broken_abort)
        assert scheduler.require(run.run_id).state == "running"


# ---------------------------------------------------------------------------
# A7 — honest failure / boundary states
# ---------------------------------------------------------------------------


def test_dispatch_crash_fails_the_run_and_raises(db_path: Path) -> None:
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        run = enqueue(scheduler)

        def crashed(record: RunRecord) -> None:
            raise RuntimeError("dispatch exploded")

        with pytest.raises(RuntimeError, match="dispatch exploded"):
            scheduler.dispatch(run.run_id, crashed)
        failed = scheduler.require(run.run_id)
        assert failed.state == "failed"
        assert failed.error_code == "INTERNAL"
        assert failed.finished_at is not None
        rows = audit_rows(db_path, "run.dispatch_failed")
        assert [(subject, payload["reason"]) for subject, payload in rows] == [
            (run.run_id, "the dispatcher raised RuntimeError")
        ]


def test_dispatch_that_returns_while_active_is_a_failure(db_path: Path) -> None:
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        run = enqueue(scheduler)
        with pytest.raises(SchedulerError):
            scheduler.dispatch(run.run_id, lambda record: None)
        failed = scheduler.require(run.run_id)
        assert failed.state == "failed"
        assert failed.error_code == "INTERNAL"
        rows = audit_rows(db_path, "run.dispatch_failed")
        assert rows == [(run.run_id, {"from": "running", "reason": DISPATCH_RETURNED_REASON})]


def test_tombstoned_bot_queued_run_is_cancelled_not_dispatched(db_path: Path) -> None:
    """Deleting the Bot after submit must not leave a queued-forever row (R08 D9)."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        run = enqueue(scheduler)
        with sqlite3.connect(db_path) as conn:
            conn.execute("UPDATE bots SET deleted_at = 9.0 WHERE bot_id = ?", (BOT,))
        calls: list[str] = []
        assert scheduler.claim(run.run_id) is None
        assert scheduler.dispatch(run.run_id, lambda record: calls.append(record.run_id)) is None
        assert calls == []
        resolved = scheduler.require(run.run_id)
        assert resolved.state == "cancelled"
        assert resolved.error_code is None  # an intentional delete is not an error
        rows = audit_rows(db_path, "run.cancelled")
        assert rows == [(run.run_id, {"from": "queued", "reason": BOT_UNAVAILABLE_REASON})]


def test_locked_database_is_a_typed_failure_and_changes_nothing(db_path: Path) -> None:
    """A write lock past `busy_timeout` is a retryable typed failure, never a fake claim."""
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        run = enqueue(RunScheduler(store))

    locker = sqlite3.connect(db_path, isolation_level=None)
    locker.execute("BEGIN IMMEDIATE")
    try:
        with RunQueueStore(db_path, busy_timeout_ms=20) as locked_store:
            scheduler = RunScheduler(locked_store)
            with pytest.raises(RunQueueLockedError):
                scheduler.claim(run.run_id)
            assert scheduler.require(run.run_id).state == "queued"
    finally:
        locker.execute("ROLLBACK")
        locker.close()

    # Once the lock is gone the same queued row is claimable: nothing was corrupted.
    with RunQueueStore(db_path) as store:
        claimed = RunScheduler(store).claim(run.run_id)
    assert claimed is not None and claimed.state == "running"


def test_duplicate_run_id_is_refused(db_path: Path) -> None:
    with RunQueueStore(db_path) as store:
        seed_bot(db_path)
        seed_thread(db_path)
        scheduler = RunScheduler(store)
        seed_bot(db_path, OTHER_BOT)
        seed_thread(db_path, OTHER_THREAD, OTHER_BOT)
        run = enqueue(scheduler, run_id="run_fixed")
        with pytest.raises(StateError) as duplicate:
            scheduler.submit(thread_id=OTHER_THREAD, bot_id=OTHER_BOT, run_id="run_fixed")
        assert duplicate.value.code == "INVALID_PARAMS"
        assert len(scheduler.active()) == 1
        assert scheduler.require(run.run_id).state == "queued"


def test_claim_next_is_fifo(db_path: Path) -> None:
    """The single worker takes the oldest queued run first (doc 16 §7: thread queue is FIFO)."""
    ticks = iter(range(1, 100))

    def clock() -> float:
        return float(next(ticks))

    with RunQueueStore(db_path, clock=clock) as store:
        for index in range(3):
            bot_id = f"bot_{index}"
            seed_bot(db_path, bot_id, name=f"bot-{bot_id}")
            seed_thread(db_path, f"thread_{index}", bot_id)
        scheduler = RunScheduler(store)
        first = enqueue(scheduler, thread_id="thread_0", bot_id="bot_0")
        second = enqueue(scheduler, thread_id="thread_1", bot_id="bot_1")
        third = enqueue(scheduler, thread_id="thread_2", bot_id="bot_2")
        order = [scheduler.claim_next(), scheduler.claim_next(), scheduler.claim_next()]
        assert [record.run_id if record is not None else None for record in order] == [
            first.run_id,
            second.run_id,
            third.run_id,
        ]
        assert scheduler.claim_next() is None
