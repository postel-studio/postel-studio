"""The marker package's single storage boundary: the D03 tables (G05 D10).

Everything else in :mod:`postel_studio.markers` is a pure leaf (no storage, no network, no
framework). This module is the one file allowed to open ``state.db`` because the trust rule and the
tombstone rule are *facts about rows*, and proving them without the real schema would be a mock of
the thing under test:

- **Trust** comes from ``remote_comment_refs`` (doc 18 §3.3): the pair
  ``(account_id, platform_comment_id)`` with ``trusted = 1`` is the only proof that a body's markers
  are ours (doc 14 §4). ``UNIQUE(account_id, platform_comment_id)`` makes the lookup single-row.
- **Identity** comes from ``bots``: the renderer's lookup **includes** tombstoned rows
  (``deleted_at`` set) and maps them to :attr:`BotState.DELETED`; a missing id is ``None`` (the
  renderer degrades to ``unresolved``, doc 14 §5.2). Roster-style filtering (``deleted_at IS NULL``)
  is *not* this lookup — that is D03's distinction, and copying it here would break tombstones.

The one write is :meth:`MarkersStore.record_comment_ref`, which inserts a reference row for a
comment our integration posted (the future post path calls it; the tests use it to make the trust
rule provable). It never writes ``bots``, never updates/deletes anything, never touches a remote
platform: history is immutable (doc 14 §5.1).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from postel_studio.markers.render import BotIdentity, BotState
from postel_studio.markers.tokens import new_ulid
from postel_studio.storage.db import open_state_db

_REF_SELECT: str = (
    "SELECT trusted FROM remote_comment_refs WHERE account_id = ? AND platform_comment_id = ?"
)
_BOT_SELECT: str = "SELECT bot_id, name, deleted_at FROM bots WHERE bot_id = ?"
_REF_INSERT: str = (
    "INSERT INTO remote_comment_refs"
    " (ref_id, account_id, repo_id, platform_comment_id, thread_id, run_id,"
    "  body_hash, trusted, created_at)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


class MarkersStore:
    """Read/write binding to ``remote_comment_refs`` + read binding to ``bots`` (D03 tables).

    Implements both injected Protocols
    (:class:`postel_studio.markers.trust.TrustedCommentLookup` and
    :class:`postel_studio.markers.render.BotResolver`) so a page can build one store per request
    and pass it to the pure pipeline.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._conn = open_state_db(path)
        self._lock = threading.Lock()

    def close(self) -> None:
        """Close the connection (also on ``with`` exit). Idempotent."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> MarkersStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- TrustedCommentLookup ---------------------------------------------------------------

    def is_trusted(self, *, account_id: str, platform_comment_id: str) -> bool:
        """``True`` iff the recorded reference for exactly this pair has ``trusted = 1``.

        A blank id is never trusted (fail-closed; the pure module also refuses it before asking).
        A comment id recorded for a **different** account does not match — the unique index is on
        the pair, not on the comment id alone.
        """
        if not account_id or not platform_comment_id:
            return False
        with self._lock:
            row = self._conn.execute(_REF_SELECT, (account_id, platform_comment_id)).fetchone()
        return row is not None and int(row["trusted"]) == 1

    # -- BotResolver ------------------------------------------------------------------------

    def resolve(self, bot_id: str) -> BotIdentity | None:
        """The Bot by id **including tombstones**; ``None`` when the id is unknown (D03 D9)."""
        if not bot_id:
            return None
        with self._lock:
            row = self._conn.execute(_BOT_SELECT, (bot_id,)).fetchone()
        if row is None:
            return None
        state = BotState.DELETED if row["deleted_at"] is not None else BotState.ACTIVE
        return BotIdentity(bot_id=str(row["bot_id"]), display_name=str(row["name"]), state=state)

    # -- the one write ----------------------------------------------------------------------

    def record_comment_ref(
        self,
        *,
        account_id: str,
        platform_comment_id: str,
        body_hash: str,
        trusted: bool = False,
        repo_id: str | None = None,
        thread_id: str | None = None,
        run_id: str | None = None,
        ref_id: str | None = None,
        created_at: float | None = None,
    ) -> str:
        """Record a posted comment so its markers can be trusted later; returns the ``ref_id``.

        ``trusted`` defaults to ``False``: a reference row records *what we posted*, and trusting it
        is an explicit act (doc 14 §4 — ``trusted`` is the D03 column's whole vocabulary). The
        account row must already exist (``account_id`` is a foreign key); a duplicate
        ``(account_id, platform_comment_id)`` is refused by the unique index rather than silently
        overwritten.
        """
        if not account_id or not platform_comment_id or not body_hash:
            raise ValueError(
                "a comment reference needs account_id, platform_comment_id and body_hash"
            )
        if not isinstance(trusted, bool):
            raise TypeError("trusted is a bool")
        identifier = new_ulid() if ref_id is None else ref_id
        stamp = time.time() if created_at is None else created_at
        with self._lock, self._conn:
            self._conn.execute(
                _REF_INSERT,
                (
                    identifier,
                    account_id,
                    repo_id,
                    platform_comment_id,
                    thread_id,
                    run_id,
                    body_hash,
                    int(trusted),
                    stamp,
                ),
            )
        return identifier
