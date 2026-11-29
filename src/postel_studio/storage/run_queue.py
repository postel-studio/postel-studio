"""SQLite binding for the single-process run queue (R08; doc 16 §7, schema v8 `runs`).

Two things live here and nowhere else in the scheduler slice:

* the **only** SQL that writes a run row — enqueue, the transactional claim
  (`queued → running` in one statement), compare-and-swap state transitions, checkpoint storage,
  restart recovery and the tombstoned-Bot resolution;
* the two cross-table reads the scheduler needs: `bots.deleted_at` (is the Bot still dispatchable?)
  and the `audit_log` trail that gives every non-error terminal a persisted reason.

Why a new module instead of extending `storage/db.py`: that file is concurrently owned by another
slice, the v8 schema is frozen history, and keeping the write surface in one reviewable module is
the same reason V01 created `storage/repo_bindings.py`. `storage/db.py` is not edited.

**What this module deliberately does not do** (doc 16 §7's frozen simplification, R08 D3):

* no leases, lease expiry, fence tokens or reapers — one kernel owns the file;
* no `SELECT`-then-`UPDATE` claim. Python's `sqlite3` opens a DEFERRED transaction on the first
  DML, so a claim shaped as "read the queue, then update the winner" would hold a read lock and
  then try to upgrade it; the busy handler does not retry that upgrade and the second claimer gets
  `SQLITE_BUSY` instead of "you lost". The claim is one `UPDATE … WHERE state = 'queued'`; SQLite
  serialises writers, so exactly one caller matches the row.

R06's in-flight `storage/run_store.py` owns events/messages/sessions/transcript; the only overlap
is `runs.checkpoint_json`, which this module treats as opaque JSON (R08 D5).
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final, NoReturn

from postel_studio.domain.models import ulid
from postel_studio.storage.db import open_state_db
from postel_studio.storage.paths import state_db_file

#: The v8 `runs` columns in schema order (doc 18 §3.1). Explicit so a later column does not sneak
#: into a row decoder silently.
RUN_COLUMNS: Final[tuple[str, ...]] = (
    "run_id",
    "thread_id",
    "bot_id",
    "state",
    "origin",
    "provider",
    "model",
    "parent_run_id",
    "checkpoint_json",
    "error_code",
    "created_at",
    "started_at",
    "finished_at",
)
_SELECT_RUNS: Final = "SELECT " + ", ".join(RUN_COLUMNS) + " FROM runs"

#: The three active states of D01's `runs_active_per_bot` partial unique index. Kept as the SQL
#: predicate here as well so "active" has one spelling in this module.
_ACTIVE_SQL: Final = "('queued', 'running', 'waiting_approval')"
#: The in-flight states restart recovery must resolve: they have (or had) a worker.
_IN_FLIGHT_SQL: Final = "('running', 'waiting_approval')"
#: The audit reason stored for a queued run whose Bot was tombstoned before dispatch (R08 D9).
BOT_UNAVAILABLE_REASON: Final = "the Bot was deleted before the queued run could be dispatched"


class RunQueueError(RuntimeError):
    """Base class for the storage-level failures the scheduler understands (no frame code)."""


class RunQueueLockedError(RunQueueError):
    """Another connection holds the write lock past `busy_timeout`; the operation is retryable."""


class ActiveRunExistsError(RunQueueError):
    """D01's `runs_active_per_bot` partial unique index refused a second active run for a Bot."""


class DuplicateRunIdError(RunQueueError):
    """A run with this primary key already exists (ULID collision or a caller bug)."""


class UnknownRunTargetError(RunQueueError):
    """The run references a thread or Bot that does not exist (foreign-key refusal)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RunRow:
    """One decoded `runs` row."""

    run_id: str
    thread_id: str
    bot_id: str
    state: str
    origin: str
    provider: str | None
    model: str | None
    parent_run_id: str | None
    checkpoint_json: str | None
    error_code: str | None
    created_at: float
    started_at: float | None
    finished_at: float | None


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _timestamp(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _required_timestamp(value: object) -> float:
    parsed = _timestamp(value)
    if parsed is None:
        raise RunQueueError("runs row has a non-numeric created_at")
    return parsed


def _required_text(value: object) -> str:
    if not isinstance(value, str):
        raise RunQueueError("runs row has a NULL key column")
    return value


def _run_from_row(row: sqlite3.Row) -> RunRow:
    return RunRow(
        run_id=_required_text(row["run_id"]),
        thread_id=_required_text(row["thread_id"]),
        bot_id=_required_text(row["bot_id"]),
        state=_required_text(row["state"]),
        origin=_required_text(row["origin"]),
        provider=_optional_text(row["provider"]),
        model=_optional_text(row["model"]),
        parent_run_id=_optional_text(row["parent_run_id"]),
        checkpoint_json=_optional_text(row["checkpoint_json"]),
        error_code=_optional_text(row["error_code"]),
        created_at=_required_timestamp(row["created_at"]),
        started_at=_timestamp(row["started_at"]),
        finished_at=_timestamp(row["finished_at"]),
    )


def _raise_if_locked(error: sqlite3.OperationalError) -> NoReturn:
    """Map SQLite's transient lock/busy condition onto the typed retryable failure."""
    message = str(error).lower()
    if "locked" in message or "busy" in message:
        raise RunQueueLockedError(
            "state.db is write-locked by another connection; retry the operation"
        ) from error
    raise error


def _conflict(error: sqlite3.IntegrityError) -> RunQueueError:
    """Name the `runs` integrity failure instead of leaking a bare `IntegrityError`."""
    message = str(error)
    if "runs.run_id" in message:
        return DuplicateRunIdError("a run with this run_id already exists")
    if "runs.bot_id" in message:
        return ActiveRunExistsError("the Bot already has an active run")
    if "FOREIGN KEY constraint failed" in message:
        return UnknownRunTargetError("the run references an unknown thread or bot")
    return RunQueueError(f"the runs insert was refused: {message}")


class RunQueueStore:
    """The ``runs`` queue and its audit trail (R08's single SQL writer).

    Opens its own connection (same state DB file as the other stores) with explicit transactions:
    `isolation_level = None` so a multi-statement recovery can hold `BEGIN IMMEDIATE` and so a
    single-statement claim commits atomically. Public methods take the store lock; SQLite's
    connection is serialised here, exactly like `RepoStore` / `TaskStore`.
    """

    def __init__(
        self,
        path: Path | None = None,
        *,
        clock: Callable[[], float] = time.time,
        busy_timeout_ms: int | None = None,
    ) -> None:
        self._path = path
        self._conn = open_state_db(path)
        # Explicit transactions only: recovery must hold BEGIN IMMEDIATE, and the claim's single
        # UPDATE must autocommit immediately (see the module docstring's DEFERRED-trap note).
        self._conn.isolation_level = None
        self._lock = threading.RLock()
        self._clock = clock
        if busy_timeout_ms is not None:
            if busy_timeout_ms < 0:
                raise ValueError("busy_timeout_ms must not be negative")
            self._conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")

    # -- lifecycle ---------------------------------------------------------

    @property
    def path(self) -> Path:
        """The database file this store opened (for tests and diagnostics)."""
        return state_db_file() if self._path is None else self._path

    def close(self) -> None:
        """Close the connection (idempotent; `with` also calls it)."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> RunQueueStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _now(self) -> float:
        return self._clock()

    # -- transactions ------------------------------------------------------

    @contextmanager
    def _immediate(self) -> Iterator[sqlite3.Connection]:
        """`BEGIN IMMEDIATE` … `COMMIT` with rollback; locks become `RunQueueLockedError`."""
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as error:
                _raise_if_locked(error)
            try:
                yield self._conn
            except BaseException:
                self._rollback_quietly()
                raise
            try:
                self._conn.execute("COMMIT")
            except sqlite3.OperationalError as error:
                self._rollback_quietly()
                _raise_if_locked(error)

    def _rollback_quietly(self) -> None:
        with contextlib.suppress(sqlite3.OperationalError):  # no transaction left to undo
            self._conn.execute("ROLLBACK")

    def _audit(
        self,
        conn: sqlite3.Connection,
        *,
        action: str,
        subject: str,
        payload: Mapping[str, object],
    ) -> None:
        """Write one deterministic, idempotent audit row inside the caller's transaction."""
        conn.execute(
            "INSERT OR IGNORE INTO audit_log"
            " (audit_id, actor, action, subject, payload_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                f"{action}:{subject}",
                "scheduler",
                action,
                subject,
                json.dumps(dict(payload), ensure_ascii=False, sort_keys=True),
                self._now(),
            ),
        )

    # -- reads -------------------------------------------------------------

    def get(self, run_id: str) -> RunRow | None:
        """One run row by primary key, or `None`."""
        with self._lock:
            row = self._conn.execute(f"{_SELECT_RUNS} WHERE run_id = ?", (run_id,)).fetchone()
        return None if row is None else _run_from_row(row)

    def list_in(self, states: Sequence[str]) -> list[RunRow]:
        """Rows in any of ``states``, oldest first (`created_at`, then `run_id` for determinism)."""
        if not states:
            raise ValueError("list_in needs at least one state")
        placeholders = ", ".join("?" for _ in states)
        with self._lock:
            rows = self._conn.execute(
                f"{_SELECT_RUNS} WHERE state IN ({placeholders}) ORDER BY created_at, run_id",
                tuple(states),
            ).fetchall()
        return [_run_from_row(row) for row in rows]

    def active(self) -> list[RunRow]:
        """Every row the D01 partial unique index counts as active, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                f"{_SELECT_RUNS} WHERE state IN {_ACTIVE_SQL} ORDER BY created_at, run_id"
            ).fetchall()
        return [_run_from_row(row) for row in rows]

    def oldest_queued(self, bot_id: str | None = None) -> RunRow | None:
        """The FIFO head of the queue (optionally for one Bot), or `None`."""
        if bot_id is None:
            sql = f"{_SELECT_RUNS} WHERE state = 'queued' ORDER BY created_at, run_id LIMIT 1"
            params: tuple[object, ...] = ()
        else:
            sql = (
                f"{_SELECT_RUNS} WHERE state = 'queued' AND bot_id = ?"
                " ORDER BY created_at, run_id LIMIT 1"
            )
            params = (bot_id,)
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
        return None if row is None else _run_from_row(row)

    def bot_available(self, bot_id: str) -> bool:
        """True when the Bot row exists and is not tombstoned (D03: delete = `deleted_at`)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM bots WHERE bot_id = ? AND deleted_at IS NULL", (bot_id,)
            ).fetchone()
        return row is not None

    # -- writes ------------------------------------------------------------

    def insert(
        self,
        *,
        run_id: str,
        thread_id: str,
        bot_id: str,
        origin: str,
        provider: str | None,
        model: str | None,
        parent_run_id: str | None = None,
        checkpoint_json: str | None = None,
    ) -> RunRow:
        """Insert one `queued` run (the only state the scheduler ever enqueues).

        `runs_active_per_bot` / primary-key / foreign-key violations are named here so the
        scheduler can map them onto registered codes without importing `sqlite3`.
        """
        now = self._now()
        with self._immediate() as conn:
            try:
                cursor = conn.execute(
                    "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, provider, model,"
                    " parent_run_id, checkpoint_json, error_code, created_at, started_at,"
                    " finished_at) VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, NULL, ?, NULL, NULL)",
                    (
                        run_id,
                        thread_id,
                        bot_id,
                        origin,
                        provider,
                        model,
                        parent_run_id,
                        checkpoint_json,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as error:
                raise _conflict(error) from None
            if int(cursor.rowcount) != 1:  # pragma: no cover - SQLite refuses a no-op INSERT
                raise RunQueueError("the runs insert affected no row")
            row = conn.execute(f"{_SELECT_RUNS} WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:  # pragma: no cover - the row was just inserted in this transaction
                raise RunQueueError("the inserted run row is not readable")
        return _run_from_row(row)

    def claim(self, run_id: str) -> RunRow | None:
        """Atomically move `queued → running`; `None` when another claimer (or a tombstone) won.

        One statement is the whole transaction (R08 D3). The `EXISTS` clause is the
        dispatchability guard: a tombstoned Bot can never be claimed, even if a claimer saw the
        row before the tombstone landed. The row is read back inside the same transaction so the
        winner returns the state it actually claimed.
        """
        with self._immediate() as conn:
            cursor = conn.execute(
                "UPDATE runs SET state = 'running', started_at = ?\n"
                " WHERE run_id = ? AND state = 'queued'\n"
                "   AND EXISTS (SELECT 1 FROM bots"
                " WHERE bot_id = runs.bot_id AND deleted_at IS NULL)",
                (self._now(), run_id),
            )
            if int(cursor.rowcount) != 1:
                return None
            row = conn.execute(f"{_SELECT_RUNS} WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:  # pragma: no cover - the claimed row just matched the UPDATE
                raise RunQueueError("the claimed run row is not readable")
        return _run_from_row(row)

    def transition(
        self,
        run_id: str,
        *,
        from_states: Sequence[str],
        to_state: str,
        error_code: str | None = None,
        started_at: float | None = None,
        finished_at: float | None = None,
        audit_action: str | None = None,
        audit_payload: Mapping[str, object] | None = None,
    ) -> RunRow | None:
        """Compare-and-swap one state transition; `None` when no row matched `from_states`.

        The caller (the scheduler) owns the policy table; this method only refuses to write if
        the row's current state is not one the caller declared. The optional audit row is written
        in the same transaction as the transition, so a crash cannot persist "failed" without the
        reason that explains it.
        """
        if not from_states:
            raise ValueError("transition needs at least one from-state")
        assignments = ["state = ?"]
        params: list[object] = [to_state]
        if error_code is not None:
            assignments.append("error_code = ?")
            params.append(error_code)
        if started_at is not None:
            assignments.append("started_at = ?")
            params.append(started_at)
        if finished_at is not None:
            assignments.append("finished_at = ?")
            params.append(finished_at)
        placeholders = ", ".join("?" for _ in from_states)
        params.extend((run_id, *from_states))
        sql = (
            f"UPDATE runs SET {', '.join(assignments)}"
            f" WHERE run_id = ? AND state IN ({placeholders})"
        )
        with self._immediate() as conn:
            cursor = conn.execute(sql, params)
            if int(cursor.rowcount) != 1:
                return None
            if audit_action is not None:
                self._audit(conn, action=audit_action, subject=run_id, payload=audit_payload or {})
            row = conn.execute(f"{_SELECT_RUNS} WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:  # pragma: no cover - the transitioned row just matched the UPDATE
                raise RunQueueError("the transitioned run row is not readable")
        return _run_from_row(row)

    def save_checkpoint(self, run_id: str, payload: Mapping[str, object]) -> RunRow | None:
        """Store the opaque checkpoint payload on an active run (R06 owns the payload schema)."""
        encoded = json.dumps(dict(payload), ensure_ascii=False, sort_keys=True)
        with self._immediate() as conn:
            cursor = conn.execute(
                f"UPDATE runs SET checkpoint_json = ? WHERE run_id = ? AND state IN {_ACTIVE_SQL}",
                (encoded, run_id),
            )
            if int(cursor.rowcount) != 1:
                return None
            row = conn.execute(f"{_SELECT_RUNS} WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:  # pragma: no cover - the checkpointed row just matched the UPDATE
                raise RunQueueError("the checkpointed run row is not readable")
        return _run_from_row(row)

    def cancel_if_bot_unavailable(self, run_id: str) -> RunRow | None:
        """Resolve a queued run whose Bot was tombstoned (R08 D9; never dispatched).

        The `NOT EXISTS` guard makes the write a no-op if the Bot became available again between
        the claim attempt and this statement, so a transient false negative cannot cancel a
        dispatchable run.
        """
        with self._immediate() as conn:
            cursor = conn.execute(
                "UPDATE runs SET state = 'cancelled', finished_at = ?\n"
                " WHERE run_id = ? AND state = 'queued'\n"
                "   AND NOT EXISTS (SELECT 1 FROM bots"
                " WHERE bot_id = runs.bot_id AND deleted_at IS NULL)",
                (self._now(), run_id),
            )
            if int(cursor.rowcount) != 1:
                return None
            self._audit(
                conn,
                action="run.cancelled",
                subject=run_id,
                payload={"reason": BOT_UNAVAILABLE_REASON, "from": "queued"},
            )
            row = conn.execute(f"{_SELECT_RUNS} WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:  # pragma: no cover - the cancelled row just matched the UPDATE
                raise RunQueueError("the cancelled run row is not readable")
        return _run_from_row(row)

    def interrupt_in_flight(self, *, reason: str) -> list[RunRow]:
        """Mark every `running` / `waiting_approval` row `interrupted` in one transaction.

        This is the restart path (R08 D6): the reason is persisted to `audit_log` in the same
        transaction, and the returned rows are the post-transition records. Running it again finds
        no in-flight rows and writes nothing.
        """
        if not reason:
            raise ValueError("interrupt_in_flight needs a reason")
        now = self._now()
        with self._immediate() as conn:
            rows = conn.execute(
                f"{_SELECT_RUNS} WHERE state IN {_IN_FLIGHT_SQL} ORDER BY created_at, run_id"
            ).fetchall()
            interrupted_ids: list[str] = []
            for row in rows:
                run_id = _required_text(row["run_id"])
                previous = _required_text(row["state"])
                cursor = conn.execute(
                    "UPDATE runs SET state = 'interrupted', finished_at = ?"
                    " WHERE run_id = ? AND state = ?",
                    (now, run_id, previous),
                )
                if int(cursor.rowcount) != 1:
                    continue
                self._audit(
                    conn,
                    action="run.interrupted",
                    subject=run_id,
                    payload={"reason": reason, "from": previous},
                )
                interrupted_ids.append(run_id)
        interrupted: list[RunRow] = []
        for run_id in interrupted_ids:
            row = self.get(run_id)
            if row is not None:
                interrupted.append(row)
        return interrupted

    def audit(self, *, action: str, subject: str, payload: Mapping[str, object]) -> None:
        """Append one idempotent audit row (deterministic id `action:subject`)."""
        with self._immediate() as conn:
            self._audit(conn, action=action, subject=subject, payload=payload)


def new_run_id() -> str:
    """A fresh opaque run id (`run_` + ULID), matching the global-id shape of D04a."""
    return f"run_{ulid()}"
