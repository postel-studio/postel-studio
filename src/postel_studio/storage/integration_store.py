"""Persistence for one integration attempt (V05, doc 19 §5; doc 18 §3.2's audit ledger).

Why a new module instead of extending V04's
:class:`postel_studio.storage.submission_store.SubmissionStore` or ``storage/db.py``: V04's store is
the submission **flow** boundary (submit / rounds / decide / abandon) and ``storage/db.py`` is
shared migration machinery. V05 needs three things neither owns:

1. an **audit trail** per attempt (``integration.started`` / ``.succeeded`` / ``.failed``), which is
   where v10 keeps facts it has no columns for — the same D6 decision V04 took for per-round heads;
2. **one transaction** that moves ``submissions.accepted → merged`` **and**
   ``workstreams.active → merged`` **and** writes the success row. Splitting that across two
   connections would leave a window where the submission says `merged` and the workstream still
   says `active` (or the reverse) — and V03 refuses to abandon a `merged` workstream, so the
   inconsistent shape would be permanent;
3. a read of the **accepting decision's actor** (doc 20 U35: the author may not be the approver) and
   of a previous integration (so a second click answers "already merged at <sha>" with the sha).

What it does **not** do: touch git (the service does that, through `gitops/branch_advance.py`), add
a column or an index (schema stays v10), or delete anything. Rows are written with
``INSERT OR IGNORE``-style idempotent ids so a retried call cannot duplicate a ledger entry, while a
**different** attempt always gets a different id (the key is derived from the submission and the
pre-integration main sha).

Invariants enforced here (not left to the caller):

- the state move is conditional (``WHERE state = 'accepted'`` / ``WHERE state = 'active'``): a
  racing writer sees ``rowcount == 0`` and the whole transaction is rolled back, so "two
  integrates both succeed" is not expressible;
- the audit row is written **inside** the same transaction as the move, so "merged but no audit"
  cannot exist;
- a refusal leaves no row behind.

L0 storage module: SQLite + the pure domain types; no upper layer, and no git access (the ref
write lives in `gitops/branch_advance.py`).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Final

from postel_studio.domain.integration import (
    ACTOR_MAX_LENGTH,
    AUDIT_INTEGRATION_STARTED,
    AUDIT_INTEGRATION_SUCCEEDED,
    INVALID_PARAMS,
    WORKTREE_CONFLICT,
    IntegrationRecord,
    IntegrationStateError,
)
from postel_studio.storage.db import open_state_db

#: Audit actions this store writes. `integration.failed` is written by `record_attempt`.
AUDIT_INTEGRATION_FAILED: Final = "integration.failed"
_AUDIT_ACTIONS: Final[frozenset[str]] = frozenset(
    {AUDIT_INTEGRATION_STARTED, AUDIT_INTEGRATION_FAILED}
)

# Fixed messages: no user input, no path, no SQL text (05 §4.2). The code is the contract.
_MSG_MISSING_ROW: Final = "the submission or workstream row does not exist"
_MSG_WRONG_STATE: Final = "that state cannot be reached this way"
_MSG_DUPLICATE: Final = "an integration attempt with that key already exists"
_MSG_REFUSED: Final = "the store refused a write it could not justify"


class IntegrationStore:
    """Own connection + lock; the only writer of the three integration audit actions."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._conn = open_state_db(path)
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path or Path(str(self._conn.execute("PRAGMA database_list").fetchone()[2]))

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> IntegrationStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- reads -------------------------------------------------------------
    def integration_record(self, submission_id: str) -> IntegrationRecord | None:
        """The recorded successful integration of one submission, or ``None``.

        Read from the ledger, not from the row: v10's `submissions` table has no integration column,
        and inventing one is exactly what this slice may not do (spec D5). A missing payload field
        means the row is not ours to interpret → ``None`` (honest "no record"), never a guess.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json, created_at FROM audit_log WHERE action = ?"
                " AND payload_json LIKE ? ORDER BY created_at LIMIT 1",
                (AUDIT_INTEGRATION_SUCCEEDED, f'%"submissionId": "{submission_id}"%'),
            ).fetchone()
        if row is None:
            return None
        payload = _payload_of(row["payload_json"])
        if payload is None:
            return None
        values = (
            payload.get("submissionId"),
            payload.get("repoId"),
            payload.get("workstreamId"),
            payload.get("integrationSha"),
            payload.get("mainBefore"),
            payload.get("mainAfter"),
            payload.get("integratedBy"),
        )
        if not all(isinstance(value, str) and value for value in values):
            return None
        created = row["created_at"]
        if isinstance(created, bool) or not isinstance(created, int | float):
            return None
        return IntegrationRecord(
            submission_id=str(values[0]),
            repo_id=str(values[1]),
            workstream_id=str(values[2]),
            integration_sha=str(values[3]),
            main_before=str(values[4]),
            main_after=str(values[5]),
            integrated_by=str(values[6]),
            created_at=float(created),
        )

    def accepted_decision_actor(self, submission_id: str) -> str | None:
        """Who recorded the accepting decision (doc 20 U35's second half).

        The `accepted` decision is the one that moved the submission, so it is the highest-numbered
        decided round whose decision is `accepted` — the same ordering V04's `latest_decision` uses.
        ``None`` when no such row exists (an `accepted` row without a decision means the submission
        was mirrored from a v9 candidate; the caller refuses rather than assuming a reviewer).
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT d.decided_by FROM review_decisions d"
                " JOIN review_rounds r ON r.round_id = d.round_id"
                " WHERE r.submission_id = ? AND d.decision = 'accepted'"
                " ORDER BY r.round_no DESC LIMIT 1",
                (submission_id,),
            ).fetchone()
        if row is None:
            return None
        value = row["decided_by"]
        return value if isinstance(value, str) and value else None

    def submission_exists(self, submission_id: str) -> bool:
        """Cheap existence probe (the service resolves the row through V04's store)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM submissions WHERE submission_id = ? LIMIT 1", (submission_id,)
            ).fetchone()
        return row is not None

    # -- writes ------------------------------------------------------------
    def record_attempt(
        self,
        kind: str,
        *,
        key: str,
        payload: dict[str, object],
        now: float,
    ) -> None:
        """Append one attempt row (`integration.started` / `.failed`); idempotent by ``key``.

        ``kind`` is one of the two attempt actions; `succeeded` is only written by
        :meth:`commit_integration`, because it must be in the same transaction as the state move.
        """
        if kind not in _AUDIT_ACTIONS:
            raise IntegrationStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        if not isinstance(key, str) or not key or len(key) > 200:
            raise IntegrationStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        with self._lock, self._conn:
            self._audit(
                audit_id=f"{kind}:{key}",
                action=kind,
                subject=key,
                payload=payload,
                now=now,
            )

    def commit_integration(
        self,
        *,
        submission_id: str,
        workstream_id: str,
        integration_sha: str,
        main_before: str,
        main_after: str,
        integrated_by: str,
        payload: dict[str, object],
        now: float,
    ) -> None:
        """Move both rows to `merged` and record the success — **one transaction**.

        Refusals (each rolls back everything, so neither row changes and no audit row is written):

        | condition | code |
        |---|---|
        | the submission row is gone | ``WORKTREE_CONFLICT`` |
        | the submission is not `accepted` (a racing integration won) | ``WORKTREE_CONFLICT`` |
        | the workstream row is gone | ``WORKTREE_CONFLICT`` |
        | the workstream is not `active` (abandoned/merged meanwhile) | ``WORKTREE_CONFLICT`` |
        """
        if not _actor_ok(integrated_by):
            raise IntegrationStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                if not self._exists("submissions", "submission_id", submission_id):
                    raise IntegrationStateError(WORKTREE_CONFLICT, _MSG_MISSING_ROW)
                if not self._exists("workstreams", "workstream_id", workstream_id):
                    raise IntegrationStateError(WORKTREE_CONFLICT, _MSG_MISSING_ROW)
                moved_submission = self._conn.execute(
                    "UPDATE submissions SET state = 'merged', updated_at = ?"
                    " WHERE submission_id = ? AND state = 'accepted'",
                    (now, submission_id),
                ).rowcount
                if moved_submission != 1:
                    raise IntegrationStateError(WORKTREE_CONFLICT, _MSG_WRONG_STATE)
                moved_workstream = self._conn.execute(
                    "UPDATE workstreams SET state = 'merged', updated_at = ?"
                    " WHERE workstream_id = ? AND state = 'active'",
                    (now, workstream_id),
                ).rowcount
                if moved_workstream != 1:
                    raise IntegrationStateError(WORKTREE_CONFLICT, _MSG_WRONG_STATE)
                self._audit(
                    audit_id=f"{AUDIT_INTEGRATION_SUCCEEDED}:{submission_id}:{main_before}",
                    action=AUDIT_INTEGRATION_SUCCEEDED,
                    subject=submission_id,
                    payload={
                        **payload,
                        "submissionId": submission_id,
                        "workstreamId": workstream_id,
                        "integrationSha": integration_sha,
                        "mainBefore": main_before,
                        "mainAfter": main_after,
                        "integratedBy": integrated_by,
                    },
                    now=now,
                )
                self._conn.commit()
            except IntegrationStateError:
                self._conn.rollback()
                raise
            except sqlite3.IntegrityError as exc:  # pragma: no cover - no constraint should fire
                self._conn.rollback()
                raise IntegrationStateError(_MSG_DUPLICATE, _MSG_DUPLICATE) from exc
            except BaseException:
                self._conn.rollback()
                raise

    # -- internals ---------------------------------------------------------
    def _audit(
        self,
        *,
        audit_id: str,
        action: str,
        subject: str,
        payload: dict[str, object],
        now: float,
    ) -> None:
        """One idempotent audit row inside the caller's transaction."""
        self._conn.execute(
            "INSERT OR IGNORE INTO audit_log"
            " (audit_id, actor, action, subject, payload_json, created_at)"
            " VALUES (?, 'integration', ?, ?, ?, ?)",
            (audit_id, action, subject, json.dumps(payload, sort_keys=True), now),
        )

    def _exists(self, table: str, column: str, value: str) -> bool:
        row = self._conn.execute(
            f"SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1", (value,)
        ).fetchone()
        return row is not None


def _payload_of(raw: object) -> dict[str, object] | None:
    if not isinstance(raw, str):
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:  # pragma: no cover - only our own json is written
        return None
    return parsed if isinstance(parsed, dict) else None


def _actor_ok(actor: object) -> bool:
    return isinstance(actor, str) and bool(actor.strip()) and len(actor) <= ACTOR_MAX_LENGTH


__all__ = [
    "AUDIT_INTEGRATION_FAILED",
    "IntegrationStore",
]
