"""Persistence for the v9 ``workstreams`` rows (V03, doc 18 §3.2 / doc 19 §2).

Why a new module instead of extending :class:`postel_studio.storage.db.RepoStore` or adding a
``WorkstreamStore`` to ``storage/db.py``: ``storage/db.py`` is shared with other lane-D slices and
owns the migration machinery. V03 needs one table, so it opens its own connection with
:func:`postel_studio.storage.db.open_state_db` and owns exactly the ``workstreams`` write path —
D02's DDL, the ``CHECK (state IN (…))`` and the ``UNIQUE(repo_id, branch)`` index are already frozen
there and are **not** re-declared here. Schema stays **v10**: this module adds no object.

The layer edge this module adds is a *downward* one: it imports the row value type and the store
Protocol from :mod:`postel_studio.domain.workstreams` (L0, pure). V02 had to register a
``storage → gitops`` peer edge because its Protocol lived in the provider; V03's Protocol sits below
the storage layer, so this store keeps storage's "no upper-layer imports" rule unchanged.

Invariants enforced here (not left to the caller):

- ``state`` is one of the three doc-18 values and a **new** row may only be ``active`` (an
  abandoned/merged row is a lifecycle outcome, not an allocation);
- **one active workstream per ``(repo_id, bot_id)``** — v10 has no partial unique index for it
  (D02's index set is frozen; spec D6/Q2), so the pre-check and the INSERT run inside one
  ``BEGIN IMMEDIATE`` transaction, the same single-writer technique ``BotStore.create`` uses for
  the global Bot-name rule. A store-level refusal is ``BUSY``;
- ``workstreams_repo_branch`` (D02's named index) stays the database's own guarantee; its violation
  is mapped to ``WORKTREE_CONFLICT`` instead of leaking a raw ``sqlite3.IntegrityError``;
- ``abandon`` is a conditional ``UPDATE … WHERE state = 'active'``: two racing callers cannot both
  claim to have changed it, and a ``merged`` row can never be moved back to ``abandoned``;
- parent rows are pre-checked (a Bot must exist and not be tombstoned) so a refused write leaves no
  row and no directory.

L0 storage module: SQLite + the domain value types, no upper-layer imports, no process, no network.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Final, cast

from postel_studio.domain.workstreams import (
    ACTIVE,
    BUSY,
    INTERNAL,
    INVALID_PARAMS,
    REPO_NOT_BOUND,
    WORKSTREAM_STATES,
    WORKTREE_CONFLICT,
    BotFacts,
    WorkstreamAbandonment,
    WorkstreamRecord,
    WorkstreamStateError,
)
from postel_studio.storage.db import open_state_db

#: The eight columns doc 18 §3.2 defines, in read order. One source for every SELECT.
_COLUMNS: Final = "workstream_id, repo_id, bot_id, branch, base_sha, state, created_at, updated_at"

# Fixed messages: no user input, no path, no SQL text (05 §4.2). The code is the contract.
_MSG_DUPLICATE: Final = "a workstream already exists for this id or branch"
_MSG_ACTIVE_EXISTS: Final = "this Bot already has an active workstream in this repo"
_MSG_MISSING_ROW: Final = "the workstream row does not exist"
_MSG_WRONG_STATE: Final = "that state is not one a workstream may hold"
_MSG_PARENT_MISSING: Final = "the parent repo or Bot does not exist"
_MSG_BOT_TOMBSTONED: Final = "the Bot is tombstoned and cannot be assigned work"
_MSG_REFUSED: Final = "the store refused an illegal workstream transition"


def _row_to_record(row: sqlite3.Row) -> WorkstreamRecord:
    """One ``workstreams`` row → the typed value, with the closed-state check re-asserted."""
    record = WorkstreamRecord(
        workstream_id=str(row["workstream_id"]),
        repo_id=str(row["repo_id"]),
        bot_id=str(row["bot_id"]),
        branch=str(row["branch"]),
        base_sha=str(row["base_sha"]),
        state=str(row["state"]),
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
    )
    if record.state not in WORKSTREAM_STATES:  # pragma: no cover - the D02 CHECK prevents this
        raise WorkstreamStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
    return record


def _integrity_code(exc: sqlite3.IntegrityError) -> str:
    """Map a refused write onto the slice vocabulary (SQLite names the failing column/index).

    The branch index reports ``workstreams.repo_id, workstreams.branch`` (both key columns), so the
    **branch** column is what identifies it; matching ``workstreams.repo_id`` would misread it as a
    missing parent row (measured: that exact message is ``UNIQUE constraint failed:
    workstreams.repo_id, workstreams.branch``). Everything that is not a foreign-key refusal is a
    uniqueness refusal, i.e. ``WORKTREE_CONFLICT``.
    """
    message = str(exc).lower()
    if "workstreams.branch" in message:
        return WORKTREE_CONFLICT
    if "foreign key" in message:
        return REPO_NOT_BOUND
    return WORKTREE_CONFLICT


class WorkstreamStore:
    """The ``workstreams`` row: get / list / active / insert / abandon.

    Opens its own SQLite connection (same state DB file as ``RepoStore``) and takes a lock on every
    public method: a ``sqlite3`` connection may cross threads (``check_same_thread=False``) but
    concurrent use must be serialised. ``id_factory`` is not used here — the service mints ids (it
    owns the clock/randomness injection) — so nothing in this class invents a workstream id.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._conn = open_state_db(path)
        self._lock = threading.Lock()
        self._listeners: list[Callable[[str, dict[str, object]], None]] = []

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

    def __enter__(self) -> WorkstreamStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- reads -------------------------------------------------------------
    def get(self, workstream_id: str) -> WorkstreamRecord | None:
        """The row for one id, or ``None``. The caller normalises the id (domain layer)."""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_COLUMNS} FROM workstreams WHERE workstream_id = ?",
                (workstream_id,),
            ).fetchone()
        return None if row is None else _row_to_record(row)

    def list_for_repo(self, repo_id: str) -> list[WorkstreamRecord]:
        """Every workstream of one repo, oldest first (stable output for the Inbox)."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM workstreams WHERE repo_id = ?"
                " ORDER BY created_at, workstream_id",
                (repo_id,),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def list_for_bot(self, bot_id: str) -> list[WorkstreamRecord]:
        """Every workstream of one Bot, oldest first (across repositories)."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM workstreams WHERE bot_id = ?"
                " ORDER BY created_at, workstream_id",
                (bot_id,),
            ).fetchall()
        return [_row_to_record(row) for row in rows]

    def active_for(self, repo_id: str, bot_id: str) -> WorkstreamRecord | None:
        """The single active workstream of ``(repo, bot)`` — the invariant this slice enforces."""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_COLUMNS} FROM workstreams WHERE repo_id = ? AND bot_id = ?"
                " AND state = ? ORDER BY created_at DESC LIMIT 1",
                (repo_id, bot_id, ACTIVE),
            ).fetchone()
        return None if row is None else _row_to_record(row)

    def active_for_bot(self, bot_id: str) -> WorkstreamRecord | None:
        """The Bot's most recently updated active workstream (one lease per Bot is V02's rule)."""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_COLUMNS} FROM workstreams WHERE bot_id = ? AND state = ?"
                " ORDER BY updated_at DESC, created_at DESC LIMIT 1",
                (bot_id, ACTIVE),
            ).fetchone()
        return None if row is None else _row_to_record(row)

    def bot_facts(self, bot_id: str) -> BotFacts | None:
        """Existence + tombstone flag for one Bot (``None`` when there is no such row)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT bot_id, deleted_at FROM bots WHERE bot_id = ?", (bot_id,)
            ).fetchone()
        if row is None:
            return None
        deleted = row["deleted_at"] is not None
        return BotFacts(bot_id=str(row["bot_id"]), deleted=bool(deleted))

    def bot_for_run(self, run_id: str) -> BotFacts | None:
        """The Bot that owns one run (``None`` when the run does not exist)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT bots.bot_id AS bot_id, bots.deleted_at AS deleted_at"
                " FROM runs JOIN bots ON bots.bot_id = runs.bot_id WHERE runs.run_id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        return BotFacts(bot_id=str(row["bot_id"]), deleted=bool(row["deleted_at"] is not None))

    # -- writes ------------------------------------------------------------
    def insert(
        self,
        *,
        workstream_id: str,
        repo_id: str,
        bot_id: str,
        branch: str,
        base_sha: str,
        state: str,
        now: float,
    ) -> WorkstreamRecord:
        """Insert one ``active`` workstream. Refused writes raise and leave no row.

        The one-active-per-``(repo, bot)`` pre-check runs **inside** ``BEGIN IMMEDIATE``: the write
        lock is held from the moment the check reads, so a competing allocation in another thread
        (or another connection on the same file) is serialised behind it. A second active row for
        one Bot is ``BUSY``; a second row for one ``(repo_id, branch)`` is the DB's index and is
        mapped to ``WORKTREE_CONFLICT``.
        """
        if state not in WORKSTREAM_STATES:
            raise WorkstreamStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        if state != ACTIVE:
            # A row is born active; abandoned/merged are lifecycle outcomes of an active row.
            raise WorkstreamStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                self._require_repo(repo_id)
                self._require_bot(bot_id)
                if self._has_active(repo_id, bot_id):
                    raise WorkstreamStateError(BUSY, _MSG_ACTIVE_EXISTS)
                self._conn.execute(
                    f"INSERT INTO workstreams ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (workstream_id, repo_id, bot_id, branch, base_sha, state, now, now),
                )
                self._conn.commit()
            except WorkstreamStateError:
                self._conn.rollback()
                raise
            except sqlite3.IntegrityError as exc:
                self._conn.rollback()
                raise WorkstreamStateError(_integrity_code(exc), _MSG_DUPLICATE) from exc
            except BaseException:
                self._conn.rollback()
                raise
            row = self._select(workstream_id)
        if row is None:  # pragma: no cover - the row was just committed
            raise WorkstreamStateError(INTERNAL, _MSG_REFUSED)
        return _row_to_record(row)

    def abandon(self, workstream_id: str, *, now: float) -> WorkstreamAbandonment:
        """`active → abandoned` in one conditional UPDATE; never deletes anything.

        | current state | result |
        |---|---|
        | `active` | written; `changed=True` |
        | `abandoned` | untouched; `changed=False` (idempotent retry) |
        | `merged` | `WORKTREE_CONFLICT`: a terminal, integrated workstream cannot be abandoned |
        | no row | `INVALID_PARAMS` (the caller resolved an id that does not exist) |

        The condition lives in the ``WHERE`` clause, so a concurrent second call sees
        ``rowcount == 0`` and reports "already abandoned" instead of overwriting a newer state.
        """
        with self._lock:
            row = self._select(workstream_id)
            if row is None:
                raise WorkstreamStateError(INVALID_PARAMS, _MSG_MISSING_ROW)
            record = _row_to_record(row)
            if record.state == "abandoned":
                return WorkstreamAbandonment(record=record, changed=False)
            if record.state != ACTIVE:
                raise WorkstreamStateError(WORKTREE_CONFLICT, _MSG_WRONG_STATE)
            with self._conn:
                changed = self._conn.execute(
                    "UPDATE workstreams SET state = 'abandoned', updated_at = ?"
                    " WHERE workstream_id = ? AND state = 'active'",
                    (now, workstream_id),
                ).rowcount
            if changed == 0:
                # A racing writer moved it first: report the truth, do not fight over it.
                row = self._select(workstream_id)
                if row is None:  # pragma: no cover - the row existed a statement ago
                    raise WorkstreamStateError(INTERNAL, _MSG_REFUSED)
                return WorkstreamAbandonment(record=_row_to_record(row), changed=False)
            updated = self._select(workstream_id)
        if updated is None:  # pragma: no cover
            raise WorkstreamStateError(INTERNAL, _MSG_REFUSED)
        return WorkstreamAbandonment(record=_row_to_record(updated), changed=True)

    # -- internals ---------------------------------------------------------
    def _select(self, workstream_id: str) -> sqlite3.Row | None:
        row = self._conn.execute(
            f"SELECT {_COLUMNS} FROM workstreams WHERE workstream_id = ?", (workstream_id,)
        ).fetchone()
        return cast("sqlite3.Row | None", row)

    def _exists(self, table: str, column: str, value: str) -> bool:
        row = self._conn.execute(
            f"SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1", (value,)
        ).fetchone()
        return row is not None

    def _has_active(self, repo_id: str, bot_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM workstreams WHERE repo_id = ? AND bot_id = ? AND state = 'active'"
            " LIMIT 1",
            (repo_id, bot_id),
        ).fetchone()
        return row is not None

    def _require_repo(self, repo_id: str) -> None:
        if not self._exists("repos", "repo_id", repo_id):
            raise WorkstreamStateError(REPO_NOT_BOUND, _MSG_PARENT_MISSING)

    def _require_bot(self, bot_id: str) -> None:
        row = self._conn.execute(
            "SELECT deleted_at FROM bots WHERE bot_id = ?", (bot_id,)
        ).fetchone()
        if row is None:
            raise WorkstreamStateError(INVALID_PARAMS, _MSG_PARENT_MISSING)
        if row["deleted_at"] is not None:
            raise WorkstreamStateError(INVALID_PARAMS, _MSG_BOT_TOMBSTONED)


__all__ = ["WorkstreamStore"]
