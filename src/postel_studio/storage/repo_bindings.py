"""Persistence for the v9 ``repos`` remote/review columns (V01, doc 18 §2.1).

Why a new module instead of extending :class:`postel_studio.storage.db.RepoStore`:
``storage/db.py`` is being edited by D04a concurrently and remains the **single writer of base repo
identity** (``repo_id`` / ``path`` / ``origin_url`` / ``origin_hash`` / ``default_branch`` /
``added_at`` — the S3.5 D1 rules that make binding idempotent). This module reuses
``RepoStore.upsert``/``list``/``get`` for those fields and owns only the eight columns D02 appended
(``remote_kind``, ``remote_owner``, ``remote_name``, ``remote_id``, ``default_remote_branch``,
``review_policy``, ``protected_paths_json``, ``updated_at``) plus the row delete.

The two writes of one bind (base upsert, then the remote-column UPDATE) are separately atomic; a
crash between them leaves the v9 defaults (``remote_kind='local'``) and a retry of the same bind
heals it (V01 §10 "not verified"). A single transaction would mean rewriting ``RepoStore`` — out of
scope for this slice, and the reason is recorded in the spec rather than hidden.

L0 storage module: SQLite + the entity/vocabulary, no upper-layer imports.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final, cast

from postel_studio.domain.models import Repo
from postel_studio.domain.repos import (
    BoundRepo,
    RemoteKind,
    RepoBinding,
    ReviewPolicy,
    UnbindOutcome,
    encode_protected_paths,
    resolve_protected_paths,
)
from postel_studio.storage.db import RepoStore, open_state_db

#: The eight columns doc 18 §2.1 appended in v9, in the order we read them back.
REMOTE_COLUMNS: Final[tuple[str, ...]] = (
    "remote_kind",
    "remote_owner",
    "remote_name",
    "remote_id",
    "default_remote_branch",
    "review_policy",
    "protected_paths_json",
    "updated_at",
)

_SELECT_REMOTE: Final = "SELECT " + ", ".join(REMOTE_COLUMNS) + " FROM repos"

#: FK actions that make a child row survive its parent. ``bots.origin_repo_id`` is the only one in
#: the M4 schema (doc 18 §2.2: legacy hint, ``ON DELETE SET NULL``). Everything else that references
#: ``repos`` is user data, so unbind refuses instead of letting SQLite delete or reject (V01 D6).
_SURVIVES_PARENT: Final[frozenset[str]] = frozenset({"SET NULL"})


class RepoBindingError(RuntimeError):
    """The persisted row shape cannot be trusted (corrupt enum value, missing remote row).

    Never raised for user input: the v9 ``CHECK`` constraints make these states unreachable from
    normal writes, so this is a "database is lying" signal that the service maps to ``INTERNAL``.
    """


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _updated_at(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _repo_binding(row: sqlite3.Row) -> RepoBinding:
    """One row's eight ``§2.1`` columns → the typed binding value."""
    try:
        kind = RemoteKind(str(row["remote_kind"]))
    except ValueError as exc:  # pragma: no cover - the CHECK constraint prevents this
        raise RepoBindingError(f"repos.remote_kind is not a known value: {exc}") from None
    return RepoBinding(
        remote_kind=kind,
        remote_owner=_optional_text(row["remote_owner"]),
        remote_name=_optional_text(row["remote_name"]),
        remote_id=_optional_text(row["remote_id"]),
        default_remote_branch=_optional_text(row["default_remote_branch"]),
    )


def _review_policy(row: sqlite3.Row) -> ReviewPolicy:
    try:
        return ReviewPolicy(str(row["review_policy"]))
    except ValueError as exc:  # pragma: no cover - the CHECK constraint prevents this
        raise RepoBindingError(f"repos.review_policy is not a known value: {exc}") from None


def _quote(identifier: str) -> str:
    """Quote a table/column name from the schema for the dependent-row probes."""
    return '"' + identifier.replace('"', '""') + '"'


class RepoBindingStore:
    """The ``repos`` v9 remote/review columns + safe row delete.

    Opens its own SQLite connection (same state DB file as ``RepoStore``) and a ``RepoStore`` for
    base identity. Public methods take the store's lock, like ``RepoStore``: SQLite's connection is
    not safe for concurrent use from multiple threads.
    """

    def __init__(
        self,
        path: Path | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._path = path
        self._conn = open_state_db(path)
        self._lock = threading.Lock()
        self._clock = clock
        self._dependent_cache: tuple[tuple[str, str], ...] | None = None
        self._repos = RepoStore(path)

    # -- lifecycle -----------------------------------------------------------------------------
    @property
    def path(self) -> Path:
        """The state DB file this store opened (tests/doctor point at it)."""
        return self._repos.path

    def close(self) -> None:
        """Close both connections (idempotent; also runs on ``with`` exit)."""
        with self._lock:
            self._conn.close()
            self._repos.close()

    def __enter__(self) -> RepoBindingStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- write ---------------------------------------------------------------------------------
    def bind(
        self,
        repo: Repo,
        *,
        binding: RepoBinding,
        review_policy: ReviewPolicy | None = None,
        protected_paths: tuple[str, ...] | None = None,
    ) -> tuple[BoundRepo, bool]:
        """Persist ``repo`` and its binding; return ``(bound_row, reused)``.

        Base identity goes through ``RepoStore.upsert`` (path-keyed, ``repo_id`` never rewritten —
        S3.5 D1), which is what makes a duplicate bind a single row. The remote columns are then
        written **in place for this path only**. ``review_policy``/``protected_paths`` are only
        overwritten when given explicitly, so a rebind does not reset user configuration (V01 D5).
        ``reused`` is ``True`` when a row already existed at this path before the call.
        """
        with self._lock:
            prior = self._stored_by_path(str(repo.path))
            stored = self._repos.upsert(repo)
            policy = (
                review_policy
                if review_policy is not None
                else (prior.review_policy if prior is not None else ReviewPolicy.AUTO)
            )
            protected_json = (
                encode_protected_paths(protected_paths)
                if protected_paths is not None
                else (prior.protected_paths_json if prior is not None else "[]")
            )
            updated_at = self._clock()
            with self._conn:  # one transaction: the UPDATE either lands or does not
                cursor = self._conn.execute(
                    f"UPDATE repos SET {', '.join(f'{name} = ?' for name in REMOTE_COLUMNS)}"
                    " WHERE path = ?",
                    (
                        binding.remote_kind.value,
                        binding.remote_owner,
                        binding.remote_name,
                        binding.remote_id,
                        binding.default_remote_branch,
                        policy.value,
                        protected_json,
                        updated_at,
                        stored.path,
                    ),
                )
                if cursor.rowcount != 1:
                    raise RepoBindingError(
                        "remote columns were not written for exactly one row"
                        f" (path={stored.path!r})"
                    )
            row = self._remote_by_path(stored.path)
        return self._merge(stored, row), prior is not None

    def unbind(self, repo_id: str) -> UnbindOutcome:
        """Delete the binding row; never touches user files (V01 D6).

        Refuses while a child table still references the repo (worktrees / workstreams /
        submissions / threads / remote comment refs) and reports those table names: the parent row
        cannot be removed without deleting user data, which is not this slice's or this product's
        call. Unbinding an absent id is the idempotent ``removed=False``.
        """
        with self._lock:
            blocking = self._blocking_tables(repo_id)
            if blocking:
                return UnbindOutcome(removed=False, blocked_by=blocking)
            with self._conn:
                cursor = self._conn.execute("DELETE FROM repos WHERE repo_id = ?", (repo_id,))
            return UnbindOutcome(removed=cursor.rowcount > 0)

    # -- read ----------------------------------------------------------------------------------
    def list(self) -> list[BoundRepo]:
        """Every bound repo, ordered like ``RepoStore.list`` (``added_at``, then ``repo_id``)."""
        with self._lock:
            repos = self._repos.list()
            columns = ", ".join(REMOTE_COLUMNS)
            rows = {
                str(row["repo_id"]): row
                for row in self._conn.execute(f"SELECT repo_id, {columns} FROM repos")
            }
        return [self._merge(repo, rows[repo.repo_id]) for repo in repos]

    def get(self, repo_id: str) -> BoundRepo | None:
        """One binding by id, or ``None`` (the service projects that to ``REPO_NOT_BOUND``)."""
        with self._lock:
            repo = self._repos.get(repo_id)
            if repo is None:
                return None
            row = self._remote_by_path(repo.path)
        return self._merge(repo, row)

    # -- internals -----------------------------------------------------------------------------
    def _stored_by_path(self, path: str) -> BoundRepo | None:
        """The pre-write binding for ``path`` (used to preserve user-managed columns on rebind).

        Only the review columns and the binding are read back here; the base row is deliberately
        read through ``RepoStore`` in the public methods so there is one base-column source.
        """
        row = self._conn.execute(f"{_SELECT_REMOTE} WHERE path = ?", (path,)).fetchone()
        if row is None:
            return None
        return BoundRepo(
            repo=Repo(repo_id="", path=path, origin_url=None, default_branch=None, added_at=0.0),
            binding=_repo_binding(row),
            review_policy=_review_policy(row),
            protected_paths=resolve_protected_paths(str(row["protected_paths_json"])),
            protected_paths_json=str(row["protected_paths_json"]),
            updated_at=_updated_at(row["updated_at"]),
        )

    def _remote_by_path(self, path: str) -> sqlite3.Row:
        row = self._conn.execute(f"{_SELECT_REMOTE} WHERE path = ?", (path,)).fetchone()
        if row is None:  # pragma: no cover - every repos row gets its remote columns at bind time
            raise RepoBindingError(f"no remote columns row for path {path!r}")
        return cast("sqlite3.Row", row)

    def _merge(self, repo: Repo, row: sqlite3.Row) -> BoundRepo:
        return BoundRepo(
            repo=repo,
            binding=_repo_binding(row),
            review_policy=_review_policy(row),
            protected_paths=resolve_protected_paths(str(row["protected_paths_json"])),
            protected_paths_json=str(row["protected_paths_json"]),
            updated_at=_updated_at(row["updated_at"]),
        )

    def _dependent_columns(self) -> tuple[tuple[str, str], ...]:
        """``(table, column)`` pairs whose rows point at ``repos`` and outlive a parent delete.

        Discovered from ``sqlite_master`` + ``PRAGMA foreign_key_list`` instead of a hard-coded list
        so a later schema slice cannot silently add an FK that turns unbind into a crash (or,
        worse, a data deletion). The schema is static per connection, so the answer is cached.
        """
        cached = self._dependent_cache
        if cached is not None:
            return cached
        pairs: list[tuple[str, str]] = []
        tables = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        for (table,) in tables:
            for fk in self._conn.execute(f"PRAGMA foreign_key_list({_quote(str(table))})"):
                parent = str(fk[2])
                column = str(fk[3])
                action = str(fk[6]).upper()
                if parent == "repos" and action not in _SURVIVES_PARENT:
                    pairs.append((str(table), column))
        self._dependent_cache = tuple(pairs)
        return self._dependent_cache

    def _blocking_tables(self, repo_id: str) -> tuple[str, ...]:
        blocking = []
        for table, column in self._dependent_columns():
            found = self._conn.execute(
                f"SELECT 1 FROM {_quote(table)} WHERE {_quote(column)} = ? LIMIT 1", (repo_id,)
            ).fetchone()
            if found is not None:
                blocking.append(table)
        return tuple(blocking)


__all__ = ["REMOTE_COLUMNS", "RepoBindingError", "RepoBindingStore"]
