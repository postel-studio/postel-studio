"""The single-process run scheduler (R08; doc 16 §7, §10).

What this module owns: the **policy** of the run lifecycle. A run is enqueued `queued`, claimed
exactly once (`queued → running`), can park while an approval is pending (`running →
waiting_approval → running`), ends in one of four terminal states (`done`, `failed`, `cancelled`,
`interrupted`), survives a kernel restart as `interrupted` (with a persisted reason and no
re-dispatch), and a resumable terminal run is restarted as a **new** run carrying its last
checkpoint. The SQL lives in :mod:`postel_studio.storage.run_queue`; this module does not import
`sqlite3`, so the transition table can be asserted without a database.

The frozen simplification (doc 16 §7, plan port-map row D24): **one process, one worker loop, no
leases, no fence tokens, no reaper**. The transactional claim is the entire mutual-exclusion
mechanism; "one kernel per `state.db`" is the documented assumption (a second kernel would recover
the first one's in-flight runs as `interrupted`, which is exactly what D6 says a restart does).

Injected seams (the same discipline as the rest of the runtime — this module never imports an
implementation of them):

* ``abort`` — the composition root binds it to :meth:`postel_studio.runtime.loop.LoopRuntime.abort`
  (an async method adapted by the caller). R05's park close is reached **through** that call:
  ``LoopRuntime.abort`` flags the cancellation token and calls ``park.cancel_run(run_id)``, which is
  what wakes a `waiting_approval` run. The scheduler does not import `runtime.approvals`.
* the dispatcher passed to :meth:`RunScheduler.dispatch` — the worker that actually consumes the
  runtime event stream and calls :meth:`RunScheduler.finish` on the terminal event.

Checkpoints are opaque JSON at :meth:`RunScheduler.save_checkpoint` (R08 D5): R06's `Checkpoint`
value object serialises into exactly this slot, and R06's ``Checkpoint.from_json`` decodes it. R06
was **not merged** when this slice started, so the seam is the method pair rather than an import.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final, Literal, cast

from postel_studio.domain.state import INVALID_PARAMS, StateError
from postel_studio.runtime.contract import RunOrigin
from postel_studio.storage.run_queue import (
    BOT_UNAVAILABLE_REASON,
    ActiveRunExistsError,
    DuplicateRunIdError,
    RunQueueStore,
    RunRow,
    UnknownRunTargetError,
    new_run_id,
)

# ---------------------------------------------------------------------------
# Vocabulary (doc 16 §7 / schema v8 §3.1). Values are identical to R06's runtime/store.py on
# purpose: when that branch merges, the two declarations collapse into an import, not a mapping.
# ---------------------------------------------------------------------------

#: The seven run states, in doc 16 §7 order.
type RunState = Literal[
    "queued", "running", "waiting_approval", "done", "failed", "cancelled", "interrupted"
]

RUN_STATES: Final[tuple[RunState, ...]] = (
    "queued",
    "running",
    "waiting_approval",
    "done",
    "failed",
    "cancelled",
    "interrupted",
)
ACTIVE_RUN_STATES: Final[tuple[RunState, ...]] = ("queued", "running", "waiting_approval")
TERMINAL_RUN_STATES: Final[tuple[RunState, ...]] = (
    "done",
    "failed",
    "cancelled",
    "interrupted",
)
#: States that had (or have) a worker, i.e. the restart recovery set (doc 16 §7: "on process exit,
#: `running` runs become `interrupted`"; a parked run is equally in-flight).
IN_FLIGHT_RUN_STATES: Final[tuple[RunState, ...]] = ("running", "waiting_approval")

#: The frozen edge table (R08 D2). Terminal states have no outgoing edge.
RUN_TRANSITIONS: Final[Mapping[RunState, frozenset[RunState]]] = {
    "queued": frozenset({"running", "cancelled"}),
    "running": frozenset({"waiting_approval", "done", "failed", "cancelled", "interrupted"}),
    "waiting_approval": frozenset({"running", "cancelled", "interrupted"}),
    "done": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
    "interrupted": frozenset(),
}

#: The already-registered 07 §1.3 code for "this Bot already has an active run" (no new code).
BUSY: Final = "BUSY"
RUN_BUSY_MESSAGE: Final = "the Bot already has an active run; wait for it to finish"
#: Persisted reason for a restart-forced terminal (R08 D6 / D9). Static: audit payloads never
#: carry an exception message that could contain user data.
DEFAULT_RESTART_REASON: Final = "kernel restart: the in-flight run lost its worker"
DISPATCH_RETURNED_REASON: Final = "the dispatcher returned while the run was still active"

#: The runtime's terminal-event states, used by the composition root when consuming a loop stream.
TERMINAL_EVENT_STATES: Final[Mapping[str, RunState]] = {
    "run.done": "done",
    "run.error": "failed",
    "run.cancelled": "cancelled",
}

type Dispatch = Callable[["RunRecord"], None]
type Abort = Callable[[str], None]


def transition_ok(current: RunState, target: RunState) -> bool:
    """Is ``current → target`` an edge of the frozen table (R08 D2)?"""
    return target in RUN_TRANSITIONS[current]


def is_active(state: RunState) -> bool:
    """One of D01's three active states (the `runs_active_per_bot` predicate)."""
    return state in ACTIVE_RUN_STATES


def is_terminal(state: RunState) -> bool:
    """One of the four terminal states; no transition leaves them."""
    return state in TERMINAL_RUN_STATES


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class SchedulerError(RuntimeError):
    """Base class for scheduler failures (local typed errors; no 07 §1.3 code invented)."""


class RunNotFoundError(SchedulerError):
    """No `runs` row exists for the requested id."""


class IllegalTransitionError(SchedulerError):
    """A transition that is not an edge of the frozen table (or a conflicting terminal)."""


class RunNotResumableError(SchedulerError):
    """The run cannot be resumed: not a resumable state, or no checkpoint was recorded."""


# ---------------------------------------------------------------------------
# Value objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class RunRecord:
    """One decoded `runs` row (the scheduler's public view of it).

    ``checkpoint_json`` stays the raw JSON text: R08 treats the payload as opaque (R08 D5), and
    ``resume()`` copies it byte-for-byte without a decode/re-encode round trip.
    """

    run_id: str
    thread_id: str
    bot_id: str
    state: RunState
    origin: RunOrigin
    provider: str | None
    model: str | None
    parent_run_id: str | None
    checkpoint_json: str | None
    error_code: str | None
    created_at: float
    started_at: float | None
    finished_at: float | None

    @property
    def active(self) -> bool:
        """True while the run is `queued`, `running` or `waiting_approval`."""
        return is_active(self.state)

    @property
    def terminal(self) -> bool:
        """True when the run reached one of the four terminal states."""
        return is_terminal(self.state)


@dataclass(frozen=True, slots=True, kw_only=True)
class RecoveryReport:
    """What one boot-time :meth:`RunScheduler.recover_after_restart` did (R08 D6)."""

    reason: str
    interrupted: tuple[RunRecord, ...]
    queued: tuple[RunRecord, ...]

    @property
    def interrupted_ids(self) -> tuple[str, ...]:
        return tuple(record.run_id for record in self.interrupted)


def _state(value: str) -> RunState:
    if value not in RUN_STATES:
        raise SchedulerError(f"runs.state holds an unknown value: {value!r}")
    return value


RUN_ORIGINS: Final[tuple[RunOrigin, ...]] = ("user", "routine", "review", "resume")


def _origin(value: str) -> RunOrigin:
    if value not in RUN_ORIGINS:
        raise SchedulerError(f"runs.origin holds an unknown value: {value!r}")
    return value


def _record(row: RunRow) -> RunRecord:
    return RunRecord(
        run_id=row.run_id,
        thread_id=row.thread_id,
        bot_id=row.bot_id,
        state=_state(row.state),
        origin=_origin(row.origin),
        provider=row.provider,
        model=row.model,
        parent_run_id=row.parent_run_id,
        checkpoint_json=row.checkpoint_json,
        error_code=row.error_code,
        created_at=row.created_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


# ---------------------------------------------------------------------------
# The scheduler
# ---------------------------------------------------------------------------


class RunScheduler:
    """Single-process run queue: enqueue, claim, park, finish, cancel, recover, resume.

    One instance owns one :class:`~postel_studio.storage.run_queue.RunQueueStore` (one SQLite
    connection). It is safe to call from several threads — the store serialises access — and that
    is exactly what the concurrent-claim tests exercise. The scheduler itself keeps no mutable
    state, which is what makes a restart a "throw the object away and construct a new one" event.
    """

    def __init__(
        self,
        store: RunQueueStore,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._clock = clock

    @property
    def store(self) -> RunQueueStore:
        """The SQL writer this scheduler drives (read-only accessor for composition/tests)."""
        return self._store

    # -- reads -------------------------------------------------------------

    def get(self, run_id: str) -> RunRecord | None:
        """Look one run up; `None` when it does not exist."""
        row = self._store.get(run_id)
        return None if row is None else _record(row)

    def require(self, run_id: str) -> RunRecord:
        """Look one run up or raise :class:`RunNotFoundError`."""
        record = self.get(run_id)
        if record is None:
            raise RunNotFoundError(f"no run {run_id!r}")
        return record

    def active(self) -> tuple[RunRecord, ...]:
        """Every active run (`queued`/`running`/`waiting_approval`), oldest first."""
        return tuple(_record(row) for row in self._store.active())

    # -- enqueue / claim ---------------------------------------------------

    def submit(
        self,
        *,
        thread_id: str,
        bot_id: str,
        origin: RunOrigin = "user",
        provider: str | None = None,
        model: str | None = None,
        parent_run_id: str | None = None,
        run_id: str | None = None,
    ) -> RunRecord:
        """Enqueue one `queued` run for a Bot.

        Two refusal layers, both mapped to already-registered codes: an unknown/tombstoned Bot is
        refused **before** any row is written (`INVALID_PARAMS`), and a concurrent submit that
        loses the `runs_active_per_bot` race is refused as `BUSY` (R08 D4).
        """
        return self._enqueue(
            thread_id=thread_id,
            bot_id=bot_id,
            origin=origin,
            provider=provider,
            model=model,
            parent_run_id=parent_run_id,
            run_id=run_id,
            checkpoint_json=None,
        )

    def _enqueue(
        self,
        *,
        thread_id: str,
        bot_id: str,
        origin: RunOrigin,
        provider: str | None,
        model: str | None,
        parent_run_id: str | None,
        run_id: str | None,
        checkpoint_json: str | None,
    ) -> RunRecord:
        if not self._store.bot_available(bot_id):
            raise StateError(INVALID_PARAMS, "the Bot does not exist or was deleted")
        try:
            row = self._store.insert(
                run_id=run_id if run_id is not None else new_run_id(),
                thread_id=thread_id,
                bot_id=bot_id,
                origin=origin,
                provider=provider,
                model=model,
                parent_run_id=parent_run_id,
                checkpoint_json=checkpoint_json,
            )
        except ActiveRunExistsError:
            raise StateError(BUSY, RUN_BUSY_MESSAGE) from None
        except DuplicateRunIdError:
            raise StateError(INVALID_PARAMS, "a run with this run_id already exists") from None
        except UnknownRunTargetError:
            raise StateError(INVALID_PARAMS, "the thread does not exist") from None
        return _record(row)

    def claim(self, run_id: str) -> RunRecord | None:
        """Claim a `queued` run for this worker; `None` when it is not dispatchable now.

        `None` covers four honest cases and nothing else: unknown run, already non-queued, claimed
        by a concurrent claimer, or a Bot tombstoned before dispatch (that row is resolved to
        `cancelled` with an audit reason instead of being left queued forever — R08 D9).
        """
        record = self.get(run_id)
        if record is None or record.state != "queued":
            return None
        row = self._store.claim(run_id)
        if row is not None:
            return _record(row)
        self._resolve_undispatchable(run_id)
        return None

    def _resolve_undispatchable(self, run_id: str) -> None:
        """Cancel a queued run whose Bot is tombstoned; do nothing if a claimer simply won."""
        record = self.get(run_id)
        if record is None or record.state != "queued":
            return
        if self._store.bot_available(record.bot_id):
            return
        self._store.cancel_if_bot_unavailable(run_id)

    def claim_next(self, *, bot_id: str | None = None) -> RunRecord | None:
        """Claim the oldest queued run (optionally only for one Bot); FIFO within the queue.

        Each unsuccessful attempt either resolved a dead row or lost to another claimer, so the
        loop makes progress; the bound is a defensive stop against a pathological writer that keeps
        re-queuing rows, not an expected limit.
        """
        for _attempt in range(128):
            row = self._store.oldest_queued(bot_id)
            if row is None:
                return None
            claimed = self.claim(row.run_id)
            if claimed is not None:
                return claimed
        raise SchedulerError("could not claim a queued run after 128 attempts")

    def dispatch(self, run_id: str, worker: Dispatch) -> RunRecord | None:
        """Claim the run and run ``worker(record)`` synchronously; `None` when not claimed.

        The dispatcher contract is deliberately strict (R08 D9): ``worker`` must not return until
        the run is terminal. A worker that raises, or that returns while the run is still active,
        is a crashed dispatch; the run is marked `failed`/`INTERNAL` with an audit reason so no
        silently-active row survives, and the failure is re-raised.
        """
        claimed = self.claim(run_id)
        if claimed is None:
            return None
        try:
            worker(claimed)
        except BaseException as error:
            self._fail_dispatch(claimed, f"the dispatcher raised {type(error).__name__}")
            raise
        current = self.get(run_id)
        if current is None:  # pragma: no cover - the row cannot vanish under a claimed run
            raise RunNotFoundError(f"no run {run_id!r}")
        if current.active:
            self._fail_dispatch(claimed, DISPATCH_RETURNED_REASON)
            raise SchedulerError(
                f"the dispatcher for run {run_id!r} returned while the run was {current.state!r}"
            )
        return current

    def _fail_dispatch(self, claimed: RunRecord, reason: str) -> None:
        """Mark a crashed dispatch failed (idempotent; a terminal row is left alone)."""
        current = self.get(claimed.run_id)
        if current is None or not current.active:
            return
        self._store.transition(
            current.run_id,
            from_states=(current.state,),
            to_state="failed",
            error_code="INTERNAL",
            finished_at=self._clock(),
            audit_action="run.dispatch_failed",
            audit_payload={"reason": reason, "from": current.state},
        )

    # -- state transitions -------------------------------------------------

    def park(self, run_id: str) -> RunRecord:
        """Move a `running` run to `waiting_approval` (the `ask` event was emitted)."""
        record = self.require(run_id)
        if record.state == "waiting_approval":
            return record
        return self._transition(record, "waiting_approval")

    def unpark(self, run_id: str) -> RunRecord:
        """Move a `waiting_approval` run back to `running` (the approval was granted).

        Only `waiting_approval` resumes: a `queued` run reaches `running` through
        :meth:`claim` (which also enforces the Bot-dispatchability guard and sets `started_at`),
        never through this method.
        """
        record = self.require(run_id)
        if record.state == "running":
            return record
        if record.state != "waiting_approval":
            raise IllegalTransitionError(
                f"run {run_id!r} is {record.state!r}; only waiting_approval resumes"
            )
        return self._transition(record, "running")

    def finish(
        self,
        run_id: str,
        state: RunState,
        *,
        error_code: str | None = None,
    ) -> RunRecord:
        """Move an active run to a terminal state; idempotent for the same terminal state.

        This is the composition root's call on the loop's terminal event
        (``TERMINAL_EVENT_STATES`` maps the event type). "First terminal wins": a different
        terminal state is refused with :class:`IllegalTransitionError`, which is what lets a user
        cancel and a loop terminal race without corrupting the row.
        """
        if state not in TERMINAL_RUN_STATES:
            raise ValueError(f"finish needs a terminal state, got {state!r}")
        record = self.require(run_id)
        if record.state == state:
            return record
        return self._transition(record, state, error_code=error_code)

    def _transition(
        self,
        record: RunRecord,
        target: RunState,
        *,
        error_code: str | None = None,
        audit_action: str | None = None,
        audit_payload: Mapping[str, object] | None = None,
    ) -> RunRecord:
        """Validate against the frozen table, then CAS with a bounded retry on concurrent edits."""
        if error_code is not None and target != "failed":
            raise ValueError("error_code is only meaningful on a failed run")
        current = record
        for _attempt in range(4):
            if current.state == target:
                return current
            if not transition_ok(current.state, target):
                raise IllegalTransitionError(
                    f"run {current.run_id!r} cannot move from {current.state!r} to {target!r}"
                )
            started_at = (
                self._clock() if target == "running" and current.state == "queued" else None
            )
            finished_at = self._clock() if is_terminal(target) else None
            row = self._store.transition(
                current.run_id,
                from_states=(current.state,),
                to_state=target,
                error_code=error_code,
                started_at=started_at,
                finished_at=finished_at,
                audit_action=audit_action,
                audit_payload=audit_payload,
            )
            if row is not None:
                return _record(row)
            current = self.require(current.run_id)
        raise IllegalTransitionError(
            f"run {current.run_id!r} kept changing state while moving to {target!r}; retry"
        )

    # -- cancel ------------------------------------------------------------

    def cancel(self, run_id: str, *, abort: Abort | None = None) -> RunRecord:
        """Cancel a run in any state, delegating the in-flight cases to the loop's abort seam.

        * `queued` — CAS to `cancelled`; no abort needed and the Bot is free immediately.
        * `running` / `waiting_approval` — call ``abort(run_id)`` first. The composition root
          binds it to `LoopRuntime.abort`, which sets the cancellation token **and** closes the
          park's ask, so a parked run wakes and ends with ``run.cancelled``. The row is then
          recorded `cancelled`; the loop's own terminal transition is an idempotent no-op.
        * terminal — returned unchanged, abort not called ("already finished" wins).
        * unknown — :class:`RunNotFoundError`.

        An abort seam that raises propagates and leaves the row untouched: recording a cancel
        whose worker was never signalled would be exactly the fake state this slice prevents.
        """
        record = self.require(run_id)
        for _attempt in range(4):
            if is_terminal(record.state):
                return record
            if record.state == "queued":
                try:
                    return self._transition(record, "cancelled")
                except IllegalTransitionError:
                    current = self.require(run_id)
                    if is_terminal(current.state):
                        return current
                    record = current
                    continue
            if abort is not None:
                abort(run_id)
            current = self.require(run_id)
            if is_terminal(current.state):
                return current
            try:
                return self._transition(current, "cancelled")
            except IllegalTransitionError:
                record = self.require(run_id)
        raise IllegalTransitionError(
            f"run {run_id!r} kept changing state while being cancelled; retry"
        )

    # -- restart / checkpoints / resume ------------------------------------

    def recover_after_restart(self, *, reason: str = DEFAULT_RESTART_REASON) -> RecoveryReport:
        """Resolve every in-flight row `interrupted` in one audited transaction (R08 D6).

        This is the boot call. `queued` rows are left queued (they never started; they stay
        dispatchable) and terminal rows are untouched. Running it twice is a no-op.
        """
        if not reason:
            raise ValueError("recover_after_restart needs a reason")
        rows = self._store.interrupt_in_flight(reason=reason)
        queued = self._store.list_in(("queued",))
        return RecoveryReport(
            reason=reason,
            interrupted=tuple(_record(row) for row in rows),
            queued=tuple(_record(row) for row in queued),
        )

    def save_checkpoint(self, run_id: str, checkpoint: Mapping[str, object]) -> RunRecord:
        """Persist the opaque checkpoint payload while the run is active (R08 D5).

        This is the `RunStore` seam: R06's ``Checkpoint.to_json()`` is the payload, and R06's
        ``Checkpoint.from_json()`` is the reader. The scheduler never interprets it.
        """
        record = self.require(run_id)
        if not record.active:
            raise IllegalTransitionError(
                f"run {run_id!r} is {record.state!r}; it cannot checkpoint"
            )
        row = self._store.save_checkpoint(run_id, checkpoint)
        if row is None:
            raise IllegalTransitionError(
                f"run {run_id!r} changed state before the checkpoint could be written"
            )
        return _record(row)

    def checkpoint(self, run_id: str) -> Mapping[str, object] | None:
        """Read back the stored checkpoint payload, or `None` when none was recorded."""
        record = self.require(run_id)
        if record.checkpoint_json is None:
            return None
        try:
            decoded: object = json.loads(record.checkpoint_json)
        except json.JSONDecodeError as error:
            raise SchedulerError(f"run {run_id!r} has a corrupt checkpoint payload") from error
        if not isinstance(decoded, dict) or not all(isinstance(key, str) for key in decoded):
            raise SchedulerError(f"run {run_id!r} has a non-object checkpoint payload")
        return cast(Mapping[str, object], decoded)

    def resume(self, run_id: str) -> RunRecord:
        """Restart a terminal `interrupted`/`cancelled` run as a **new** queued run (R08 D8).

        The source row stays terminal; the new run carries the source's ids/model, the copied
        checkpoint payload, ``origin="resume"`` and ``parent_run_id``. It is an ordinary queued run
        from then on (claim/dispatch/`BUSY` all apply).
        """
        source = self.require(run_id)
        if source.state not in ("interrupted", "cancelled"):
            raise RunNotResumableError(
                f"run {run_id!r} is {source.state!r}; only interrupted/cancelled runs resume"
            )
        if source.checkpoint_json is None:
            raise RunNotResumableError(
                f"run {run_id!r} has no checkpoint; the user must retry instead (doc 16 §3)"
            )
        return self._enqueue(
            thread_id=source.thread_id,
            bot_id=source.bot_id,
            origin="resume",
            provider=source.provider,
            model=source.model,
            parent_run_id=source.run_id,
            run_id=None,
            checkpoint_json=source.checkpoint_json,
        )


__all__ = [
    "ACTIVE_RUN_STATES",
    "BOT_UNAVAILABLE_REASON",
    "BUSY",
    "DEFAULT_RESTART_REASON",
    "DISPATCH_RETURNED_REASON",
    "IN_FLIGHT_RUN_STATES",
    "RUN_BUSY_MESSAGE",
    "RUN_STATES",
    "RUN_TRANSITIONS",
    "TERMINAL_EVENT_STATES",
    "TERMINAL_RUN_STATES",
    "IllegalTransitionError",
    "RecoveryReport",
    "RunNotFoundError",
    "RunNotResumableError",
    "RunRecord",
    "RunScheduler",
    "RunState",
    "SchedulerError",
    "is_active",
    "is_terminal",
    "transition_ok",
]
