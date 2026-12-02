"""Persistence for the v13 ``workspaces`` / ``workspace_moves`` / ``bot_repo_grants`` rows (V09).

Why a new store module instead of extending :class:`postel_studio.storage.db.RepoStore`: the same
reason V02 gave for ``storage/worktree_store.py`` — ``storage/db.py`` is shared with other lanes and
is the single writer of the migration machinery. The v13 DDL, the ``CHECK``s and the unique indices
are frozen there (V09 §2 D7.1) and are **not** re-declared here.

Three tables, three invariants this module owns:

* **`workspaces` is a pointer, not a log.** One row per Bot, at most; ``UNIQUE(worktree_id)`` says
  two Bots never stand in one checkout. ``DELETE`` rather than a NULL column is how "back to the
  memory directory" is written, matching the plan's "no row = memory" encoding.
* **`workspace_moves` is append-only.** Only :meth:`WorkspaceStore.move` writes it, in the **same
  transaction** as the pointer update — a move that was recorded but not applied (or applied but not
  recorded) is the one state the audit may not have.
* **`bot_repo_grants` is fail-closed.** There is no method that reads a missing grant as "full
  access"; :meth:`grant` is an explicit human gesture and :meth:`grant_for` answers ``None``.

L0 storage module: SQLite + the value types, no upper-layer imports, no process.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from postel_studio.domain.models import ulid
from postel_studio.domain.workspaces import MOVE_REASONS, effective_permission
from postel_studio.storage.db import open_state_db

#: The closed grant levels. Same four as `domain.models.Permission`; spelled out so this module
#: can refuse a bad value without importing the enum's ordering (a ceiling, not a comparison).
GRANT_LEVELS: Final[tuple[str, ...]] = ("L0", "L1", "L2", "L2+")

#: The column list, one source for every SELECT.
_MOVE_COLUMNS: Final = (
    "move_id, bot_id, run_id, from_worktree_id, to_worktree_id, reason, actor, at"
)

MSG_GRANT_INVALID: Final = "maxPermission is not one of L0 / L1 / L2 / L2+"
MSG_REASON_INVALID: Final = "reason is not a workspace move reason"
MSG_ACTOR_INVALID: Final = "actor is missing"


@dataclass(frozen=True, slots=True)
class WorkspacePointer:
    """The Bot's current workspace row. ``None`` (no row) means the Bot's memory directory."""

    bot_id: str
    worktree_id: str
    updated_at: float


@dataclass(frozen=True, slots=True)
class WorkspaceMove:
    """One append-only move record (the pointer answers "now"; this answers "then")."""

    move_id: str
    bot_id: str
    run_id: str | None
    from_worktree_id: str | None
    to_worktree_id: str
    reason: str
    actor: str
    at: float


@dataclass(frozen=True, slots=True)
class RepoGrant:
    """One ``(bot, repo)`` permission ceiling (§2 D5 clause 1)."""

    bot_id: str
    repo_id: str
    max_permission: str
    granted_at: float
    granted_by: str


def _row_to_move(row: sqlite3.Row) -> WorkspaceMove:
    return WorkspaceMove(
        move_id=str(row["move_id"]),
        bot_id=str(row["bot_id"]),
        run_id=None if row["run_id"] is None else str(row["run_id"]),
        from_worktree_id=(
            None if row["from_worktree_id"] is None else str(row["from_worktree_id"])
        ),
        to_worktree_id=str(row["to_worktree_id"]),
        reason=str(row["reason"]),
        actor=str(row["actor"]),
        at=float(row["at"]),
    )


def _row_to_grant(row: sqlite3.Row) -> RepoGrant:
    return RepoGrant(
        bot_id=str(row["bot_id"]),
        repo_id=str(row["repo_id"]),
        max_permission=str(row["max_permission"]),
        granted_at=float(row["granted_at"]),
        granted_by=str(row["granted_by"]),
    )


def _default_id_factory() -> str:
    return "wmv_" + ulid()


class WorkspaceStore:
    """The three v13 tables: the pointer, its append-only history, and the grants.

    Opens its own SQLite connection (same state DB file as every other store) and serialises every
    public method with a lock: a ``sqlite3`` connection is thread-safe to *use* but not to use
    concurrently. ``clock``/``id_factory`` are injectable so tests can pin values.
    """

    def __init__(
        self,
        path: Path | None = None,
        *,
        clock: Callable[[], float] | None = None,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._path = path
        self._conn = open_state_db(path)
        self._lock = threading.Lock()
        self._clock = clock if clock is not None else time.time
        self._id_factory = id_factory if id_factory is not None else _default_id_factory

    @property
    def path(self) -> Path:
        """The SQLite file this store writes (tests point at it)."""
        from postel_studio.storage.db import state_db_path

        return state_db_path() if self._path is None else self._path

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        """Close the connection (idempotent)."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> WorkspaceStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- pointer -----------------------------------------------------------
    def current(self, bot_id: str) -> WorkspacePointer | None:
        """The Bot's pointer, or ``None`` for "the memory directory" (today's behaviour)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT bot_id, worktree_id, updated_at FROM workspaces WHERE bot_id = ?",
                (bot_id,),
            ).fetchone()
        if row is None:
            return None
        return WorkspacePointer(
            bot_id=str(row["bot_id"]),
            worktree_id=str(row["worktree_id"]),
            updated_at=float(row["updated_at"]),
        )

    def pointer_for_worktree(self, worktree_id: str) -> WorkspacePointer | None:
        """The Bot that currently stands in ``worktree_id``, if any (``UNIQUE(worktree_id)``)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT bot_id, worktree_id, updated_at FROM workspaces WHERE worktree_id = ?",
                (worktree_id,),
            ).fetchone()
        if row is None:
            return None
        return WorkspacePointer(
            bot_id=str(row["bot_id"]),
            worktree_id=str(row["worktree_id"]),
            updated_at=float(row["updated_at"]),
        )

    # -- moves -------------------------------------------------------------
    def moves(self, bot_id: str, *, limit: int = 50) -> list[WorkspaceMove]:
        """The Bot's move history, newest first (bounded by ``limit``)."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_MOVE_COLUMNS} FROM workspace_moves WHERE bot_id = ?"
                " ORDER BY at DESC, move_id DESC LIMIT ?",
                (bot_id, max(1, min(limit, 500))),
            ).fetchall()
        return [_row_to_move(row) for row in rows]

    def move(
        self,
        bot_id: str,
        *,
        to_worktree_id: str,
        reason: str,
        actor: str,
        run_id: str | None = None,
        from_worktree_id: str | None = None,
        at: float | None = None,
    ) -> WorkspaceMove:
        """Write the move record **and** move the pointer, in one transaction.

        This is the only write path for the pointer: a caller that could set the pointer without
        recording who moved it would make ``workspace_moves`` a best-effort log, which is exactly
        what §2 D1 rejected. A missing parent (bot / worktree / run) raises ``IntegrityError``
        before anything is written.
        """
        if reason not in MOVE_REASONS:
            raise ValueError(MSG_REASON_INVALID)
        if not actor:
            raise ValueError(MSG_ACTOR_INVALID)
        now = self._clock() if at is None else at
        move_id = self._id_factory()
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT INTO workspace_moves ({_MOVE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    move_id,
                    bot_id,
                    run_id,
                    from_worktree_id,
                    to_worktree_id,
                    reason,
                    actor,
                    now,
                ),
            )
            self._conn.execute(
                "INSERT INTO workspaces (bot_id, worktree_id, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT(bot_id) DO UPDATE SET"
                " worktree_id = excluded.worktree_id, updated_at = excluded.updated_at",
                (bot_id, to_worktree_id, now),
            )
        return WorkspaceMove(
            move_id=move_id,
            bot_id=bot_id,
            run_id=run_id,
            from_worktree_id=from_worktree_id,
            to_worktree_id=to_worktree_id,
            reason=reason,
            actor=actor,
            at=now,
        )

    def clear_pointer(self, bot_id: str) -> bool:
        """Drop the pointer (the Bot goes back to its memory directory). Returns if it existed."""
        with self._lock, self._conn:
            cursor = self._conn.execute("DELETE FROM workspaces WHERE bot_id = ?", (bot_id,))
        return cursor.rowcount > 0

    # -- grants ------------------------------------------------------------
    def grant_for(self, bot_id: str, repo_id: str) -> RepoGrant | None:
        """The ceiling for one pair, or ``None`` = **no reach** (never "unlimited")."""
        with self._lock:
            row = self._conn.execute(
                "SELECT bot_id, repo_id, max_permission, granted_at, granted_by"
                " FROM bot_repo_grants WHERE bot_id = ? AND repo_id = ?",
                (bot_id, repo_id),
            ).fetchone()
        return None if row is None else _row_to_grant(row)

    def grants_for_bot(self, bot_id: str) -> list[RepoGrant]:
        """Every grant a Bot holds, ordered by repo (stable output for the panel)."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT bot_id, repo_id, max_permission, granted_at, granted_by"
                " FROM bot_repo_grants WHERE bot_id = ? ORDER BY repo_id",
                (bot_id,),
            ).fetchall()
        return [_row_to_grant(row) for row in rows]

    def level_for(self, bot_id: str, repo_id: str, ladder: object) -> str | None:
        """``min(ladder, grant)`` for one pair, or ``None`` when there is no grant (fail closed)."""
        grant = self.grant_for(bot_id, repo_id)
        if grant is None:
            return None
        return effective_permission(ladder, grant.max_permission)

    def set_grant(
        self,
        bot_id: str,
        repo_id: str,
        max_permission: str,
        *,
        granted_by: str,
        at: float | None = None,
    ) -> RepoGrant:
        """Create or replace one ceiling. The **only** writer; there is no model-facing frame."""
        if max_permission not in GRANT_LEVELS:
            raise ValueError(MSG_GRANT_INVALID)
        now = self._clock() if at is None else at
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO bot_repo_grants"
                " (bot_id, repo_id, max_permission, granted_at, granted_by)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(bot_id, repo_id) DO UPDATE SET"
                " max_permission = excluded.max_permission,"
                " granted_at = excluded.granted_at,"
                " granted_by = excluded.granted_by",
                (bot_id, repo_id, max_permission, now, granted_by),
            )
        return RepoGrant(
            bot_id=bot_id,
            repo_id=repo_id,
            max_permission=max_permission,
            granted_at=now,
            granted_by=granted_by,
        )


__all__ = [
    "GRANT_LEVELS",
    "RepoGrant",
    "WorkspaceMove",
    "WorkspacePointer",
    "WorkspaceStore",
]
