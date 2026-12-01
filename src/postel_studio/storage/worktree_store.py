"""Persistence for the v9 ``worktrees`` rows (V02, doc 18 §3.2 / doc 19 §1).

Why a new module instead of extending :class:`postel_studio.storage.db.RepoStore` or adding a
``WorktreeStore`` to ``storage/db.py``: ``storage/db.py`` is shared with other lane-D slices and is
the single writer of the migration machinery. V02 only needs one table, so it opens its own
connection with :func:`postel_studio.storage.db.open_state_db` and owns exactly the ``worktrees``
write path — the v9 DDL, the ``CHECK``s and the partial unique indices are already frozen there
(D02) and are **not** re-declared here.

The layer edge this module adds is deliberate: it imports the row value type and the store Protocol
from :mod:`postel_studio.gitops.worktree_provider` (a peer L0 module). gitops keeps its "never
imports storage" rule — the dependency points the other way — and ``scripts/gate-layers.py``
registers this file as storage that may use the provider's **value** module but not the git
process-spawning modules.

Invariants enforced here (not left to the provider):

- ``state`` is one of the five doc-18 values and is validated before the INSERT/UPDATE;
- the lease coupling ``(state='leased') <=> (lease_run_id IS NOT NULL)`` is the D02 ``CHECK``;
  this store only ever writes both halves together, and it refuses a ``set_state('leased')``
  (that transition belongs to :meth:`claim`);
- one active lease per Bot (D02's partial unique index) is mapped to ``BUSY`` instead of
  leaking a raw ``sqlite3.IntegrityError`` to the caller;
- ``claim`` on a row that is already leased by the **same** run is idempotent (a retried acquire
  must not fail), while a different run gets ``BUSY``;
- parent rows (repo / bot / run) are pre-checked so a refused write leaves no row and no checkout.

L0 storage module: SQLite + the provider's value types, no upper-layer imports, no process.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Final, cast

from postel_studio.domain.models import ulid
from postel_studio.gitops.worktree_provider import (
    BUSY,
    INVALID_PARAMS,
    REPO_NOT_BOUND,
    WORKTREE_CONFLICT,
    WORKTREE_STATES,
    WorktreeRecord,
    WorktreeStateError,
)
from postel_studio.storage.db import open_state_db

#: The ten columns doc 18 §3.2 defines, in read order. One source for every SELECT.
_COLUMNS: Final = (
    "worktree_id, repo_id, bot_id, path, branch, base_sha, state, lease_run_id,"
    " created_at, updated_at"
)

#: Refused writes in the provider's vocabulary (the provider re-raises with the same code).
_MSG_ROW_REQUIRED: Final = "the worktrees row does not exist"
_MSG_LEASE_HELD: Final = "another run holds the lease for this Bot"
_MSG_DUPLICATE: Final = "a worktree row already exists for this (repo, bot)"
_MSG_WRONG_STATE: Final = "that transition must go through the lifecycle operations"
_MSG_PARENT_MISSING: Final = "the parent repo/bot/run does not exist"


def _row_to_record(row: sqlite3.Row) -> WorktreeRecord:
    """One ``worktrees`` row → the typed value, with the closed-state check re-asserted."""
    record = WorktreeRecord(
        worktree_id=str(row["worktree_id"]),
        repo_id=str(row["repo_id"]),
        bot_id=str(row["bot_id"]),
        path=str(row["path"]),
        branch=None if row["branch"] is None else str(row["branch"]),
        base_sha=None if row["base_sha"] is None else str(row["base_sha"]),
        state=str(row["state"]),
        lease_run_id=None if row["lease_run_id"] is None else str(row["lease_run_id"]),
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
    )
    if record.state not in WORKTREE_STATES:  # pragma: no cover - the D02 CHECK prevents this
        raise WorktreeStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
    if (record.state == "leased") != (record.lease_run_id is not None):  # pragma: no cover
        raise WorktreeStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
    return record


def _integrity_code(exc: sqlite3.IntegrityError) -> str:
    """Map a refused write onto the provider vocabulary (SQLite names the failing column/index)."""
    message = str(exc).lower()
    if "worktrees.bot_id" in message:
        return BUSY
    if "foreign key" in message:
        return REPO_NOT_BOUND
    return WORKTREE_CONFLICT


def _default_id_factory() -> str:
    return "wt_" + ulid()


class WorktreeStore:
    """The ``worktrees`` row: get / list / insert / claim / release / set_state.

    Opens its own SQLite connection (same state DB file as ``RepoStore``) and takes a lock on every
    public method: a ``sqlite3`` connection is safe across threads (``check_same_thread=False``) but
    concurrent use must be serialised. ``id_factory`` is injectable for deterministic tests.
    """

    def __init__(
        self,
        path: Path | None = None,
        *,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._path = path
        self._conn = open_state_db(path)
        self._lock = threading.Lock()
        self._id_factory = id_factory if id_factory is not None else _default_id_factory

    @property
    def path(self) -> Path:
        """The SQLite file this store writes (tests and the future doctor point at it)."""
        from postel_studio.storage.db import state_db_path

        return state_db_path() if self._path is None else self._path

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        """Close the connection (idempotent; the context manager calls it)."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> WorktreeStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- reads -------------------------------------------------------------
    def get(self, repo_id: str, bot_id: str) -> WorktreeRecord | None:
        """The row for one ``(repo, bot)`` or ``None``. The v9 unique key is exactly this pair."""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_COLUMNS} FROM worktrees WHERE repo_id = ? AND bot_id = ?",
                (repo_id, bot_id),
            ).fetchone()
        return None if row is None else _row_to_record(row)

    def list_for_repo(self, repo_id: str) -> list[WorktreeRecord]:
        """All rows of one repo, ordered by ``bot_id`` (stable output for the Workspace panel)."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM worktrees WHERE repo_id = ? ORDER BY bot_id",
                (repo_id,),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def leased_for_bot(self, bot_id: str) -> WorktreeRecord | None:
        """The Bot's current lease (at most one — D02's partial unique index), or ``None``."""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_COLUMNS} FROM worktrees WHERE bot_id = ? AND state = 'leased'"
                " ORDER BY updated_at DESC LIMIT 1",
                (bot_id,),
            ).fetchone()
        return None if row is None else _row_to_record(row)

    # -- writes ------------------------------------------------------------
    def insert(
        self,
        *,
        repo_id: str,
        bot_id: str,
        path: str,
        branch: str,
        base_sha: str,
        state: str,
        lease_run_id: str | None,
        now: float,
    ) -> WorktreeRecord:
        """Insert one row. Refused writes raise :class:`WorktreeStateError` and leave no row."""
        if state not in WORKTREE_STATES:
            raise WorktreeStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        if (state == "leased") != (lease_run_id is not None):
            raise WorktreeStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        with self._lock:
            self._require_repo(repo_id)
            self._require_bot(bot_id)
            if lease_run_id is not None:
                self._require_run(lease_run_id)
            worktree_id = self._id_factory()
            try:
                with self._conn:
                    self._conn.execute(
                        f"INSERT INTO worktrees ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            worktree_id,
                            repo_id,
                            bot_id,
                            path,
                            branch,
                            base_sha,
                            state,
                            lease_run_id,
                            now,
                            now,
                        ),
                    )
            except sqlite3.IntegrityError as exc:
                raise WorktreeStateError(_integrity_code(exc), _MSG_DUPLICATE) from exc
            row = self._conn.execute(
                f"SELECT {_COLUMNS} FROM worktrees WHERE worktree_id = ?", (worktree_id,)
            ).fetchone()
        assert row is not None  # just inserted; a missing row means the connection is broken
        return _row_to_record(row)

    def claim(self, repo_id: str, bot_id: str, *, run_id: str, now: float) -> WorktreeRecord:
        """Move an un-leased row to ``leased`` for ``run_id`` (idempotent for the same run)."""
        with self._lock:
            row = self._select(repo_id, bot_id)
            if row is None:
                raise WorktreeStateError(WORKTREE_CONFLICT, _MSG_ROW_REQUIRED)
            record = _row_to_record(row)
            if record.state == "leased":
                if record.lease_run_id == run_id:
                    return record
                raise WorktreeStateError(BUSY, _MSG_LEASE_HELD)
            self._require_run(run_id)
            try:
                with self._conn:
                    self._conn.execute(
                        "UPDATE worktrees SET state = 'leased', lease_run_id = ?, updated_at = ?"
                        " WHERE worktree_id = ?",
                        (run_id, now, record.worktree_id),
                    )
            except sqlite3.IntegrityError as exc:
                raise WorktreeStateError(_integrity_code(exc), _MSG_LEASE_HELD) from exc
            updated = self._select(repo_id, bot_id)
        assert updated is not None
        return _row_to_record(updated)

    def release(self, repo_id: str, bot_id: str, *, state: str, now: float) -> WorktreeRecord:
        """Clear the lease and write the truthful ``ready``/``dirty``/``absent`` state."""
        if state not in {"ready", "dirty", "absent"}:
            raise WorktreeStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        with self._lock:
            row = self._select(repo_id, bot_id)
            if row is None:
                raise WorktreeStateError(WORKTREE_CONFLICT, _MSG_ROW_REQUIRED)
            record = _row_to_record(row)
            with self._conn:
                self._conn.execute(
                    "UPDATE worktrees SET state = ?, lease_run_id = NULL, updated_at = ?"
                    " WHERE worktree_id = ?",
                    (state, now, record.worktree_id),
                )
            updated = self._select(repo_id, bot_id)
        assert updated is not None
        return _row_to_record(updated)

    def set_state(self, repo_id: str, bot_id: str, *, state: str, now: float) -> WorktreeRecord:
        """Write a non-leased lifecycle state (``ready``/``dirty``/``absent``).

        ``leased`` is refused here on purpose: only :meth:`claim` may take a lease (it needs a run
        id), and a leased row can only leave that state through :meth:`release`.
        """
        if state not in {"ready", "dirty", "absent"}:
            raise WorktreeStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        with self._lock:
            row = self._select(repo_id, bot_id)
            if row is None:
                raise WorktreeStateError(WORKTREE_CONFLICT, _MSG_ROW_REQUIRED)
            record = _row_to_record(row)
            if record.state == "leased":
                raise WorktreeStateError(BUSY, _MSG_LEASE_HELD)
            with self._conn:
                self._conn.execute(
                    "UPDATE worktrees SET state = ?, updated_at = ? WHERE worktree_id = ?",
                    (state, now, record.worktree_id),
                )
            updated = self._select(repo_id, bot_id)
        assert updated is not None
        return _row_to_record(updated)

    def retarget(
        self,
        repo_id: str,
        bot_id: str,
        *,
        branch: str,
        base_sha: str,
        state: str,
        now: float,
    ) -> WorktreeRecord:
        """Point an **un-leased** row at another workstream branch (V07 D6).

        A Bot has one row (v9's ``UNIQUE(repo_id, bot_id)``) while it may work through several
        workstreams over time; after an integration the merged workstream leaves the row pointing at
        a branch nobody can submit to any more. This is the one write that follows the Bot's current
        workstream. It refuses a leased row (the run owns the checkout) and a ``leased`` state
        (only :meth:`claim` may take a lease) — the same two rules as :meth:`set_state`.
        """
        if state not in {"ready", "dirty", "absent"}:
            raise WorktreeStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        if not branch:
            raise WorktreeStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        with self._lock:
            row = self._select(repo_id, bot_id)
            if row is None:
                raise WorktreeStateError(WORKTREE_CONFLICT, _MSG_ROW_REQUIRED)
            record = _row_to_record(row)
            if record.state == "leased":
                raise WorktreeStateError(BUSY, _MSG_LEASE_HELD)
            with self._conn:
                self._conn.execute(
                    "UPDATE worktrees SET branch = ?, base_sha = ?, state = ?, updated_at = ?"
                    " WHERE worktree_id = ?",
                    (branch, base_sha, state, now, record.worktree_id),
                )
            updated = self._select(repo_id, bot_id)
        assert updated is not None
        return _row_to_record(updated)

    # -- internals ---------------------------------------------------------
    def _select(self, repo_id: str, bot_id: str) -> sqlite3.Row | None:
        row = self._conn.execute(
            f"SELECT {_COLUMNS} FROM worktrees WHERE repo_id = ? AND bot_id = ?",
            (repo_id, bot_id),
        ).fetchone()
        return cast("sqlite3.Row | None", row)

    def _exists(self, table: str, column: str, value: str) -> bool:
        row = self._conn.execute(
            f"SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1", (value,)
        ).fetchone()
        return row is not None

    def _require_repo(self, repo_id: str) -> None:
        if not self._exists("repos", "repo_id", repo_id):
            raise WorktreeStateError(REPO_NOT_BOUND, _MSG_PARENT_MISSING)

    def _require_bot(self, bot_id: str) -> None:
        if not self._exists("bots", "bot_id", bot_id):
            raise WorktreeStateError(INVALID_PARAMS, _MSG_PARENT_MISSING)

    def _require_run(self, run_id: str) -> None:
        if not self._exists("runs", "run_id", run_id):
            raise WorktreeStateError(INVALID_PARAMS, _MSG_PARENT_MISSING)


__all__ = ["WorktreeStore"]
