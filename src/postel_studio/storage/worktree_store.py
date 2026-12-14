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

V09 (issue #127) removed ``UNIQUE(repo_id, bot_id)``: a Bot may own **N checkouts in one repo
and in several repos**, so a row is addressed by ``worktree_id``. Pair-addressed methods stay
and mean **the Bot's primary checkout** (its oldest row in the repo — the one the pre-V09
layout names ``<repo>/<bot-token>``); that keeps every pre-V09 caller's meaning exact, while
``get_by_id`` / ``list_for_bot`` / ``claim_by_id`` / ``release_by_id`` / ``retarget_by_id`` serve
the new ones. Two unique indices replaced the old rule, and they are facts git enforces: one
branch can be checked out once per repo, and one checkout has one path.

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
_MSG_DUPLICATE: Final = "a worktree row already exists for this (repo, branch) or path"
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
        """The Bot's **primary** row in one repo, or ``None``.

        Pre-V09 this pair was the unique key. V09 removed that index (a Bot owns N checkouts), so
        "the row for this pair" now needs a definition: the primary checkout is the Bot's oldest row
        in the repo, which is the one the pre-V09 on-disk layout names ``<repo>/<bot-token>``. Every
        caller that still thinks in pairs (acquire / release / reset / the panel's "when worktreeId
        is absent" precedence) gets the same row it always got.
        """
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_COLUMNS} FROM worktrees WHERE repo_id = ? AND bot_id = ?"
                " ORDER BY created_at, worktree_id LIMIT 1",
                (repo_id, bot_id),
            ).fetchone()
        return None if row is None else _row_to_record(row)

    def get_by_id(self, worktree_id: str) -> WorktreeRecord | None:
        """One row by its primary key (the address every V09 path uses)."""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_COLUMNS} FROM worktrees WHERE worktree_id = ?", (worktree_id,)
            ).fetchone()
        return None if row is None else _row_to_record(row)

    def list_for_bot(self, bot_id: str) -> list[WorktreeRecord]:
        """**Every** checkout this Bot owns, across repos, oldest first (D7.3 / list)."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM worktrees WHERE bot_id = ?"
                " ORDER BY created_at, worktree_id",
                (bot_id,),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def list_for_bot_repo(self, repo_id: str, bot_id: str) -> list[WorktreeRecord]:
        """Every checkout this Bot owns **in one repo**, oldest first (leaf allocator)."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM worktrees WHERE repo_id = ? AND bot_id = ?"
                " ORDER BY created_at, worktree_id",
                (repo_id, bot_id),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def list_for_repo(self, repo_id: str) -> list[WorktreeRecord]:
        """All rows of one repo, ordered by ``bot_id`` (stable output for the Workspace panel)."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM worktrees WHERE repo_id = ? ORDER BY bot_id",
                (repo_id,),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def list_all(self) -> list[WorktreeRecord]:
        """**Every** row of the `worktrees` table, across repos and Bots (U27).

        The provider's global checkout cap counts live rows from here; ``ORDER BY`` makes the
        answer deterministic for tests. No git call, no write.
        """
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM worktrees ORDER BY created_at, worktree_id"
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

    def list_stale_leases(self) -> list[WorktreeRecord]:
        """Rows still marked ``leased`` by a run that is no longer live (D6 / B20).

        The two lease namespaces are deliberately separate (a chat run's lease is
        ``worktrees.lease_run_id``, an M3 task's is ``worktree_leases.task_id``); this query only
        reads the run half, by asking the ``runs`` table that shares the same database. "No longer
        live" is exact: the run row is missing, or its state is terminal.
        """
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM worktrees WHERE state = 'leased' AND NOT EXISTS ("
                " SELECT 1 FROM runs WHERE runs.run_id = worktrees.lease_run_id"
                " AND runs.state IN ('queued', 'running', 'waiting_approval'))",
            ).fetchall()
        return [_row_to_record(row) for row in rows]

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
        """Move the Bot's **primary** row to ``leased`` for ``run_id`` (idempotent for same run)."""
        with self._lock:
            row = self._select(repo_id, bot_id)
            if row is None:
                raise WorktreeStateError(WORKTREE_CONFLICT, _MSG_ROW_REQUIRED)
            return self._claim_row(_row_to_record(row), run_id=run_id, now=now)

    def claim_by_id(self, worktree_id: str, *, run_id: str, now: float) -> WorktreeRecord:
        """Move **one addressed row** to ``leased`` for ``run_id`` (idempotent for the same run).

        ``worktrees_active_lease_per_bot`` still answers "this Bot already leases *some* checkout":
        a second lease for a different row is ``BUSY``, exactly as before N checkouts existed. What
        changed is only that the row is named rather than derived from a pair.
        """
        with self._lock:
            row = self._select_by_id(worktree_id)
            if row is None:
                raise WorktreeStateError(WORKTREE_CONFLICT, _MSG_ROW_REQUIRED)
            return self._claim_row(_row_to_record(row), run_id=run_id, now=now)

    def release(self, repo_id: str, bot_id: str, *, state: str, now: float) -> WorktreeRecord:
        """Clear the **primary** row's lease; write the truthful ``ready``/``dirty``/``absent``."""
        if state not in {"ready", "dirty", "absent"}:
            raise WorktreeStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        with self._lock:
            row = self._select(repo_id, bot_id)
            if row is None:
                raise WorktreeStateError(WORKTREE_CONFLICT, _MSG_ROW_REQUIRED)
            return self._release_row(_row_to_record(row), state=state, now=now)

    def release_by_id(self, worktree_id: str, *, state: str, now: float) -> WorktreeRecord:
        """Clear one addressed row's lease and write the truthful state."""
        if state not in {"ready", "dirty", "absent"}:
            raise WorktreeStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        with self._lock:
            row = self._select_by_id(worktree_id)
            if row is None:
                raise WorktreeStateError(WORKTREE_CONFLICT, _MSG_ROW_REQUIRED)
            return self._release_row(_row_to_record(row), state=state, now=now)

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
            return self._set_state_row(_row_to_record(row), state=state, now=now)

    def set_state_by_id(self, worktree_id: str, *, state: str, now: float) -> WorktreeRecord:
        """Write a non-leased lifecycle state on one addressed row."""
        if state not in {"ready", "dirty", "absent"}:
            raise WorktreeStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        with self._lock:
            row = self._select_by_id(worktree_id)
            if row is None:
                raise WorktreeStateError(WORKTREE_CONFLICT, _MSG_ROW_REQUIRED)
            return self._set_state_row(_row_to_record(row), state=state, now=now)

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
            return self._retarget_row(
                _row_to_record(row), branch=branch, base_sha=base_sha, state=state, now=now
            )

    def retarget_by_id(
        self,
        worktree_id: str,
        *,
        branch: str,
        base_sha: str,
        state: str,
        now: float,
    ) -> WorktreeRecord:
        """Point one addressed row at another workstream branch (V07 D6, now per checkout)."""
        if state not in {"ready", "dirty", "absent"}:
            raise WorktreeStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        if not branch:
            raise WorktreeStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        with self._lock:
            row = self._select_by_id(worktree_id)
            if row is None:
                raise WorktreeStateError(WORKTREE_CONFLICT, _MSG_ROW_REQUIRED)
            return self._retarget_row(
                _row_to_record(row), branch=branch, base_sha=base_sha, state=state, now=now
            )

    # -- internals ---------------------------------------------------------
    def _select(self, repo_id: str, bot_id: str) -> sqlite3.Row | None:
        row = self._conn.execute(
            f"SELECT {_COLUMNS} FROM worktrees WHERE repo_id = ? AND bot_id = ?"
            " ORDER BY created_at, worktree_id LIMIT 1",
            (repo_id, bot_id),
        ).fetchone()
        return cast("sqlite3.Row | None", row)

    def _select_by_id(self, worktree_id: str) -> sqlite3.Row | None:
        row = self._conn.execute(
            f"SELECT {_COLUMNS} FROM worktrees WHERE worktree_id = ?", (worktree_id,)
        ).fetchone()
        return cast("sqlite3.Row | None", row)

    def _select_record(self, worktree_id: str) -> WorktreeRecord | None:
        row = self._select_by_id(worktree_id)
        return None if row is None else _row_to_record(row)

    def _claim_row(self, record: WorktreeRecord, *, run_id: str, now: float) -> WorktreeRecord:
        """Shared body of :meth:`claim` / :meth:`claim_by_id` (caller holds the lock)."""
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
        updated = self._select_record(record.worktree_id)
        assert updated is not None
        return updated

    def _release_row(self, record: WorktreeRecord, *, state: str, now: float) -> WorktreeRecord:
        with self._conn:
            self._conn.execute(
                "UPDATE worktrees SET state = ?, lease_run_id = NULL, updated_at = ?"
                " WHERE worktree_id = ?",
                (state, now, record.worktree_id),
            )
        updated = self._select_record(record.worktree_id)
        assert updated is not None
        return updated

    def _set_state_row(self, record: WorktreeRecord, *, state: str, now: float) -> WorktreeRecord:
        if record.state == "leased":
            raise WorktreeStateError(BUSY, _MSG_LEASE_HELD)
        with self._conn:
            self._conn.execute(
                "UPDATE worktrees SET state = ?, updated_at = ? WHERE worktree_id = ?",
                (state, now, record.worktree_id),
            )
        updated = self._select_record(record.worktree_id)
        assert updated is not None
        return updated

    def _retarget_row(
        self,
        record: WorktreeRecord,
        *,
        branch: str,
        base_sha: str,
        state: str,
        now: float,
    ) -> WorktreeRecord:
        if record.state == "leased":
            raise WorktreeStateError(BUSY, _MSG_LEASE_HELD)
        with self._conn:
            self._conn.execute(
                "UPDATE worktrees SET branch = ?, base_sha = ?, state = ?, updated_at = ?"
                " WHERE worktree_id = ?",
                (branch, base_sha, state, now, record.worktree_id),
            )
        updated = self._select_record(record.worktree_id)
        assert updated is not None
        return updated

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
