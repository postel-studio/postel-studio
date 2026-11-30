"""Persistence for the v9 submission / review-flow rows (V04, doc 18 §3.2 / doc 19 §3).

Why a new module instead of extending :class:`postel_studio.storage.db`'s ``ReviewStore`` or adding
a ``SubmissionStore`` to ``storage/db.py``: ``storage/db.py`` is shared with other lane-D slices and
owns the migration machinery, and ``ReviewStore`` (D04a) is the **round-only** write boundary used
by D04's ``review.start``/``review.decide`` RPC. V04 needs the *flow*: a decision must close the
round **and** move the submission in one transaction (doc 19 §3), which cannot span two
connections. This module therefore owns:

- ``submissions`` — insert, state moves, the one-active-per-workstream guard;
- ``review_rounds`` / ``review_comments`` / ``review_decisions`` — the flow writes (open round, cap,
  decide, comment, abandon), still validated by **D04a's** predicates in ``domain/state.py``;
- two ``audit_log`` ledgers the v10 schema has no columns for (spec D6/Q3):
  ``review.round_started:<round_id>`` (the head each round reviewed, so the per-round delta is
  computable) and ``review.round_cap_override:<round_id>`` (who lifted the cap and why), plus a
  ``submission.rejected`` row carrying the cap reason.

Invariants enforced here (not left to the caller):

- a row is born ``state='open'`` with **round 1 open** — "round 1 starts on submit" (doc 19 §3);
- **one active submission per workstream** — D02's `submissions_active_per_workstream` partial
  unique index is the database's guarantee, and the pre-check + INSERT run inside one
  ``BEGIN IMMEDIATE`` so the store answers ``BUSY`` before SQLite has to raise;
- the round number is computed **inside** the write transaction (max+1), so two racing resubmits
  cannot both open round 3; ``UNIQUE(submission_id, round_no)`` stays the database's backstop;
- the cap is checked **before** any write, and a capped resubmit writes the rejection + its reason
  instead of a round;
- ``decide`` requires an **open** round and a decidable submission, writes the decision row and both
  state moves in one transaction (a second decision cannot slip in behind a closed round);
- parent rows are pre-checked (repo / workstream / bot) so a refused write leaves no row behind.

L0 storage module: SQLite + the pure domain types, no upper-layer imports, no process, no git.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Final, cast

from postel_studio.domain.state import (
    review_decision_error_code,
    review_round_consistency_error_code,
    review_round_transition_ok,
)
from postel_studio.domain.submissions import (
    BUSY,
    INTERNAL,
    INVALID_PARAMS,
    REPO_NOT_BOUND,
    ROUND_CAP,
    SUBMISSION_ACTIVE,
    SUBMISSION_DECIDABLE,
    SUBMISSION_STATES,
    WORKTREE_CONFLICT,
    BotRecord,
    CommentRecord,
    RoundOpenOutcome,
    RoundRecord,
    SubmissionRecord,
    SubmissionStateError,
    SubmissionStats,
    submission_transition_ok,
)
from postel_studio.storage.db import open_state_db

#: `submissions` columns, in doc 18 §3.2 order (one source for every SELECT).
_SUBMISSION_COLUMNS: Final = (
    "submission_id, repo_id, workstream_id, bot_id, head_sha, base_sha, title, body, state,"
    " legacy_candidate_id, created_at, updated_at"
)
_ROUND_COLUMNS: Final = (
    "round_id, submission_id, round_no, state, reviewer_bot_id, started_at, finished_at, decision"
)
_COMMENT_COLUMNS: Final = (
    "comment_id, round_id, path, line, body, author_kind, bot_id, severity, created_at"
)
_ACTIVE_PLACEHOLDERS: Final = ", ".join("?" for _ in SUBMISSION_ACTIVE)

#: Audit ledger actions (spec D6/D7). `audit_id` is deterministic so a retried write is idempotent
#: (`INSERT OR IGNORE`, the `run_queue` precedent) and replay cannot duplicate a ledger row.
AUDIT_ROUND_STARTED: Final = "review.round_started"
AUDIT_ROUND_CAP_OVERRIDE: Final = "review.round_cap_override"
AUDIT_SUBMISSION_REJECTED: Final = "submission.rejected"

# Fixed messages: no user input, no path, no SQL text (05 §4.2). The code is the contract.
_MSG_DUPLICATE: Final = "a submission row already exists for this id"
_MSG_ACTIVE_EXISTS: Final = "this workstream already has an active submission"
_MSG_MISSING_ROW: Final = "the submission row does not exist"
_MSG_WRONG_STATE: Final = "that submission state cannot be reached this way"
_MSG_PARENT_MISSING: Final = "the parent repo, workstream or Bot does not exist"
_MSG_ROUND_MISSING: Final = "the review round does not exist"
_MSG_NO_OPEN_ROUND: Final = "the submission has no open review round"
_MSG_ROUND_CLOSED: Final = "that review round is closed"
_MSG_DECISION_INVALID: Final = "the review decision is not one of the closed values"
_MSG_ROUND_EXISTS: Final = "that round number is already recorded for this submission"
_MSG_REFUSED: Final = "the store refused a write it could not justify"


def _row_to_submission(row: sqlite3.Row) -> SubmissionRecord:
    """One ``submissions`` row → the typed value, with the closed-state check re-asserted."""
    record = SubmissionRecord(
        submission_id=str(row["submission_id"]),
        repo_id=None if row["repo_id"] is None else str(row["repo_id"]),
        workstream_id=None if row["workstream_id"] is None else str(row["workstream_id"]),
        bot_id=None if row["bot_id"] is None else str(row["bot_id"]),
        head_sha=str(row["head_sha"]),
        base_sha=str(row["base_sha"]),
        title=str(row["title"]),
        body=None if row["body"] is None else str(row["body"]),
        state=str(row["state"]),
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
        legacy_candidate_id=(
            None if row["legacy_candidate_id"] is None else str(row["legacy_candidate_id"])
        ),
    )
    if record.state not in SUBMISSION_STATES:  # pragma: no cover - the D02 CHECK prevents this
        raise SubmissionStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
    return record


def _row_to_round(
    row: sqlite3.Row, *, head_sha: str | None = None, base_sha: str | None = None
) -> RoundRecord:
    raw_started = row["started_at"]
    if raw_started is not None:
        assert isinstance(raw_started, int | float) and not isinstance(raw_started, bool)
    raw_finished = row["finished_at"]
    if raw_finished is not None:
        assert isinstance(raw_finished, int | float) and not isinstance(raw_finished, bool)
    raw_no = row["round_no"]
    assert isinstance(raw_no, int) and not isinstance(raw_no, bool)
    return RoundRecord(
        round_id=str(row["round_id"]),
        submission_id=str(row["submission_id"]),
        round_no=int(raw_no),
        state=str(row["state"]),
        reviewer_bot_id=(None if row["reviewer_bot_id"] is None else str(row["reviewer_bot_id"])),
        started_at=float(raw_started) if raw_started is not None else 0.0,
        finished_at=float(raw_finished) if raw_finished is not None else None,
        decision=None if row["decision"] is None else str(row["decision"]),
        head_sha=head_sha,
        base_sha=base_sha,
    )


def _row_to_comment(row: sqlite3.Row) -> CommentRecord:
    raw_line = row["line"]
    if raw_line is not None:
        assert isinstance(raw_line, int) and not isinstance(raw_line, bool)
    return CommentRecord(
        comment_id=str(row["comment_id"]),
        round_id=str(row["round_id"]),
        path=None if row["path"] is None else str(row["path"]),
        line=None if raw_line is None else int(raw_line),
        body=str(row["body"]),
        author_kind=str(row["author_kind"]),
        bot_id=None if row["bot_id"] is None else str(row["bot_id"]),
        severity=None if row["severity"] is None else str(row["severity"]),
        created_at=float(row["created_at"]),
    )


def _stat_value(stat: dict[str, object], key: str) -> int:
    """One counter out of the ledger's `stat` object (absent/malformed counts as 0)."""
    raw = stat.get(key)
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def _round_no_of(payload: dict[str, object]) -> int:
    """`payload["roundNo"]` as an int (the ledger is our own JSON; a bad shape sorts as 0)."""
    raw = payload.get("roundNo")
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def _integrity_code(exc: sqlite3.IntegrityError) -> str:
    """Map a refused write onto the slice vocabulary (SQLite names the failing column/index).

    The partial unique index reports ``submissions.workstream_id`` — that is the one-active rule,
    i.e. ``BUSY``. A duplicate primary key is ``ALREADY_EXISTS``-shaped but this store mints its own
    ids, so it is reported as ``BUSY`` too (there is a submission for this workstream; the caller's
    next action is identical). Everything else is the generic conflict.
    """
    message = str(exc).lower()
    if "submissions.workstream_id" in message or "submissions.submission_id" in message:
        return BUSY
    if "review_rounds" in message:
        return WORKTREE_CONFLICT
    if "foreign key" in message:
        return REPO_NOT_BOUND
    return WORKTREE_CONFLICT


class SubmissionStore:
    """The ``submissions`` row plus the review **flow** writes; one connection, one lock.

    ``id_factory``/``comment_id_factory`` are injected so tests can pin ids; production callers get
    the module defaults from the service. Nothing here mints a *submission* id — the service owns
    clock/randomness injection (the V03 precedent).
    """

    def __init__(
        self,
        path: Path | None = None,
        *,
        comment_id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._path = path
        self._conn = open_state_db(path)
        self._lock = threading.Lock()
        self._comment_id_factory = comment_id_factory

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

    def __enter__(self) -> SubmissionStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- reads -------------------------------------------------------------
    def get(self, submission_id: str) -> SubmissionRecord | None:
        """The row for one id, or ``None``. The caller normalises the id (domain layer)."""
        with self._lock:
            row = self._select_submission(submission_id)
        return None if row is None else _row_to_submission(row)

    def list_for_repo(self, repo_id: str) -> list[SubmissionRecord]:
        """Every submission of one repo, newest first (the PR tab's order)."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_SUBMISSION_COLUMNS} FROM submissions WHERE repo_id = ?"
                " ORDER BY updated_at DESC, submission_id DESC",
                (repo_id,),
            ).fetchall()
        return [_row_to_submission(row) for row in rows]

    def active_for_workstream(self, workstream_id: str) -> SubmissionRecord | None:
        """The single active submission of a workstream — the invariant this slice enforces."""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_SUBMISSION_COLUMNS} FROM submissions WHERE workstream_id = ?"
                f" AND state IN ({_ACTIVE_PLACEHOLDERS})",
                (workstream_id, *sorted(SUBMISSION_ACTIVE)),
            ).fetchone()
        return None if row is None else _row_to_submission(row)

    def bot_facts(self, bot_id: str) -> BotRecord | None:
        """Existence, permission and tombstone flag for one Bot (``None`` when absent)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT bot_id, permission, deleted_at FROM bots WHERE bot_id = ?", (bot_id,)
            ).fetchone()
        if row is None:
            return None
        return BotRecord(
            bot_id=str(row["bot_id"]),
            permission=str(row["permission"]),
            deleted=row["deleted_at"] is not None,
        )

    def rounds(self, submission_id: str) -> list[RoundRecord]:
        """Every round of one submission, `round_no` ascending, each with its ledger head."""
        with self._lock:
            return self._rounds_locked(submission_id)

    def _rounds_locked(self, submission_id: str) -> list[RoundRecord]:
        """`rounds` without taking the lock (`threading.Lock` is not reentrant)."""
        rows = self._conn.execute(
            f"SELECT {_ROUND_COLUMNS} FROM review_rounds WHERE submission_id = ? ORDER BY round_no",
            (submission_id,),
        ).fetchall()
        ledger = self._ledger_heads(submission_id)
        out: list[RoundRecord] = []
        for row in rows:
            round_id = str(row["round_id"])
            entry = ledger.get(round_id)
            out.append(
                _row_to_round(
                    row,
                    head_sha=None if entry is None else entry[0],
                    base_sha=None if entry is None else entry[1],
                )
            )
        return out

    def open_rounds(self, submission_id: str) -> list[RoundRecord]:
        """The rounds of one submission still in `state='open'` (normally 0 or 1)."""
        with self._lock:
            rounds = self._rounds_locked(submission_id)
        return [record for record in rounds if record.state == "open"]

    def cap_reached(self, submission_id: str) -> bool:
        """Would the *next* round exceed doc 19 §3's cap? (`max(round_no) >= ROUND_CAP`)."""
        with self._lock:
            raw = self._conn.execute(
                "SELECT MAX(round_no) FROM review_rounds WHERE submission_id = ?",
                (submission_id,),
            ).fetchone()
        highest = None if raw is None or raw[0] is None else int(raw[0])
        return highest is not None and highest >= ROUND_CAP

    def stats(self, submission_id: str) -> SubmissionStats | None:
        """The diff-stat snapshot recorded when round 1 opened (v10 has no stat columns)."""
        with self._lock:
            entry = self._ledger_stats(submission_id)
        return entry

    def comments(self, round_id: str) -> list[CommentRecord]:
        """Every comment of one round, oldest first."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COMMENT_COLUMNS} FROM review_comments WHERE round_id = ?"
                " ORDER BY created_at, comment_id",
                (round_id,),
            ).fetchall()
        return [_row_to_comment(row) for row in rows]

    def decisions(self, round_id: str) -> list[tuple[str, str, str, str | None]]:
        """One round's decision rows as ``(decision_id, decision, decided_by, body)``."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT decision_id, decision, decided_by, body FROM review_decisions"
                " WHERE round_id = ? ORDER BY created_at, decision_id",
                (round_id,),
            ).fetchall()
        return [
            (
                str(row["decision_id"]),
                str(row["decision"]),
                str(row["decided_by"]),
                None if row["body"] is None else str(row["body"]),
            )
            for row in rows
        ]

    def latest_decision(self, submission_id: str) -> str | None:
        """The decision of the highest-numbered decided round (the policy gate's input)."""
        with self._lock:
            rounds = self._rounds_locked(submission_id)
        for record in reversed(rounds):
            if record.state == "decided":
                return record.decision
        return None

    # -- writes ------------------------------------------------------------
    def insert(
        self,
        *,
        submission_id: str,
        repo_id: str,
        workstream_id: str,
        bot_id: str,
        head_sha: str,
        base_sha: str,
        title: str,
        body: str | None,
        state: str,
        round_id: str,
        stat: SubmissionStats,
        now: float,
    ) -> SubmissionRecord:
        """Insert a submission **and** open round 1, in one ``BEGIN IMMEDIATE`` transaction.

        The one-active-per-workstream pre-check runs inside the write lock (so the store can answer
        ``BUSY`` instead of leaking ``IntegrityError``), the parent rows are pre-checked (a refused
        write leaves no row), and the round's head/stat go into the audit ledger (spec D6).
        """
        if state not in SUBMISSION_STATES:
            raise SubmissionStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        if state != "open":
            # A row is born open: every other state is a lifecycle outcome (doc 19 §3).
            raise SubmissionStateError(INVALID_PARAMS, _MSG_WRONG_STATE)
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                self._require_parents(repo_id, workstream_id, bot_id)
                if self._has_active(workstream_id):
                    raise SubmissionStateError(BUSY, _MSG_ACTIVE_EXISTS)
                self._conn.execute(
                    f"INSERT INTO submissions ({_SUBMISSION_COLUMNS})"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)",
                    (
                        submission_id,
                        repo_id,
                        workstream_id,
                        bot_id,
                        head_sha,
                        base_sha,
                        title,
                        body,
                        state,
                        now,
                        now,
                    ),
                )
                self._conn.execute(
                    f"INSERT INTO review_rounds ({_ROUND_COLUMNS})"
                    " VALUES (?, ?, 1, 'open', NULL, ?, NULL, NULL)",
                    (round_id, submission_id, now),
                )
                self._write_round_ledger(
                    submission_id,
                    round_id,
                    round_no=1,
                    head_sha=head_sha,
                    base_sha=base_sha,
                    stat=stat,
                    now=now,
                )
                self._conn.commit()
            except SubmissionStateError:
                self._conn.rollback()
                raise
            except sqlite3.IntegrityError as exc:
                self._conn.rollback()
                raise SubmissionStateError(_integrity_code(exc), _MSG_DUPLICATE) from exc
            except BaseException:
                self._conn.rollback()
                raise
            row = self._select_submission(submission_id)
        if row is None:  # pragma: no cover - the row was just committed
            raise SubmissionStateError(INTERNAL, _MSG_REFUSED)
        return _row_to_submission(row)

    def try_open_round(
        self,
        submission_id: str,
        *,
        round_id: str,
        head_sha: str,
        base_sha: str,
        stat: SubmissionStats,
        now: float,
        allow_over_cap: bool = False,
    ) -> RoundOpenOutcome:
        """Open the next round for a `changes_requested` submission, unless the cap refuses it.

        The round number is computed under the write lock (`MAX(round_no)+1`), the submission moves
        to `in_review` **in the same transaction**, and the new head/base go into the ledger. When
        `next > ROUND_CAP` and `allow_over_cap` is `False`, **nothing is written**: the outcome says
        `cap_reached=True` and the caller decides (reject, or override with a reason).
        """
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                row = self._select_submission(submission_id)
                if row is None:
                    raise SubmissionStateError(INVALID_PARAMS, _MSG_MISSING_ROW)
                record = _row_to_submission(row)
                if record.state != "changes_requested":
                    raise SubmissionStateError(WORKTREE_CONFLICT, _MSG_WRONG_STATE)
                highest = self._highest_round_no(submission_id)
                next_no = highest + 1
                if next_no > ROUND_CAP and not allow_over_cap:
                    self._conn.rollback()
                    return RoundOpenOutcome(round=None, cap_reached=True, round_no=next_no)
                self._conn.execute(
                    f"INSERT INTO review_rounds ({_ROUND_COLUMNS})"
                    " VALUES (?, ?, ?, 'open', NULL, ?, NULL, NULL)",
                    (round_id, submission_id, next_no, now),
                )
                self._write_round_ledger(
                    submission_id,
                    round_id,
                    round_no=next_no,
                    head_sha=head_sha,
                    base_sha=base_sha,
                    stat=stat,
                    now=now,
                )
                self._move_submission(
                    submission_id,
                    from_states=(record.state,),
                    to_state="in_review",
                    now=now,
                    head_sha=head_sha,
                    base_sha=base_sha,
                )
                round_row = self._select_round(round_id)
                self._conn.commit()
            except SubmissionStateError:
                self._conn.rollback()
                raise
            except sqlite3.IntegrityError as exc:
                self._conn.rollback()
                raise SubmissionStateError(_integrity_code(exc), _MSG_ROUND_EXISTS) from exc
            except BaseException:
                self._conn.rollback()
                raise
        assert round_row is not None
        return RoundOpenOutcome(
            round=_row_to_round(round_row, head_sha=head_sha, base_sha=base_sha),
            cap_reached=False,
            round_no=next_no,
        )

    def reject_for_round_cap(
        self, submission_id: str, *, reason: str, round_no: int, now: float
    ) -> SubmissionRecord:
        """Move a `changes_requested` submission to `rejected` and record **why** (capture the cap).

        No round is opened. The reason (`ROUNDS_EXCEEDED`) is not a 07 §1.3 code and has no v10
        column, so it is written to ``audit_log`` as data (spec D6/Q3) and returned to the caller
        for the event payload.
        """
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                record = self._require_submission(submission_id)
                if record.state != "changes_requested":
                    raise SubmissionStateError(WORKTREE_CONFLICT, _MSG_WRONG_STATE)
                self._move_submission(
                    submission_id,
                    from_states=("changes_requested",),
                    to_state="rejected",
                    now=now,
                )
                self._audit(
                    audit_id=f"{AUDIT_SUBMISSION_REJECTED}:{submission_id}",
                    action=AUDIT_SUBMISSION_REJECTED,
                    subject=submission_id,
                    payload={
                        "submissionId": submission_id,
                        "state": "rejected",
                        "reason": reason,
                        "roundNo": round_no,
                    },
                    now=now,
                )
                self._conn.commit()
            except SubmissionStateError:
                self._conn.rollback()
                raise
            except BaseException:
                self._conn.rollback()
                raise
            updated = self._select_submission(submission_id)
        assert updated is not None
        return _row_to_submission(updated)

    def record_cap_override(
        self, submission_id: str, *, round_no: int, actor: str, reason: str, now: float
    ) -> None:
        """Record who lifted the cap and why — one idempotent audit row (spec D4)."""
        with self._lock, self._conn:
            self._audit(
                audit_id=f"{AUDIT_ROUND_CAP_OVERRIDE}:{submission_id}:{round_no}",
                action=AUDIT_ROUND_CAP_OVERRIDE,
                subject=submission_id,
                payload={
                    "submissionId": submission_id,
                    "roundNo": round_no,
                    "actor": actor,
                    "reason": reason,
                },
                now=now,
            )

    def start_review(
        self, submission_id: str, *, reviewer_bot_id: str | None, now: float
    ) -> SubmissionRecord:
        """`open → in_review` (doc 19 §3's `review.start` edge), idempotent when already there.

        The reviewer Bot is recorded on the **open round** (`review_rounds.reviewer_bot_id`),
        which is the only place v10 can put it. Already `in_review` returns the row unchanged (a
        retried `start_review` must not fail); any other state → `WORKTREE_CONFLICT`.
        """
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                record = self._require_submission(submission_id)
                if record.state == "in_review":
                    if reviewer_bot_id is not None:
                        self._conn.execute(
                            "UPDATE review_rounds SET reviewer_bot_id = ?"
                            " WHERE submission_id = ? AND state = 'open'",
                            (reviewer_bot_id, submission_id),
                        )
                    self._conn.commit()
                elif record.state == "open":
                    self._move_submission(
                        submission_id, from_states=("open",), to_state="in_review", now=now
                    )
                    if reviewer_bot_id is not None:
                        self._conn.execute(
                            "UPDATE review_rounds SET reviewer_bot_id = ?"
                            " WHERE submission_id = ? AND state = 'open'",
                            (reviewer_bot_id, submission_id),
                        )
                    self._conn.commit()
                else:
                    raise SubmissionStateError(WORKTREE_CONFLICT, _MSG_WRONG_STATE)
            except SubmissionStateError:
                self._conn.rollback()
                raise
            except BaseException:
                self._conn.rollback()
                raise
            row = self._select_submission(submission_id)
        if row is None:  # pragma: no cover
            raise SubmissionStateError(INTERNAL, _MSG_REFUSED)
        return _row_to_submission(row)

    def decide(
        self,
        submission_id: str,
        decision: str,
        *,
        decided_by: str,
        body: str | None,
        now: float,
    ) -> tuple[SubmissionRecord, RoundRecord]:
        """Close the open round and move the submission, **one transaction** (doc 19 §3).

        Refusals (all leave the transaction rolled back, so neither row changes):

        - the decision is not one of D04a's closed values → `INVALID_PARAMS`;
        - the submission is not `open|in_review` (e.g. already decided) → `WORKTREE_CONFLICT`;
        - there is no open round → `WORKTREE_CONFLICT` (deciding a closed round is not a review);
        - the round is already `decided` (a second decision row) → `INVALID_PARAMS`.
        """
        code = review_decision_error_code(decision)
        if code is not None:
            raise SubmissionStateError(code, _MSG_DECISION_INVALID)
        if not isinstance(decided_by, str) or not decided_by.strip():
            raise SubmissionStateError(INVALID_PARAMS, _MSG_DECISION_INVALID)
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                record = self._require_submission(submission_id)
                if record.state not in SUBMISSION_DECIDABLE:
                    raise SubmissionStateError(WORKTREE_CONFLICT, _MSG_WRONG_STATE)
                if not submission_transition_ok(record.state, decision):
                    raise SubmissionStateError(WORKTREE_CONFLICT, _MSG_WRONG_STATE)
                round_row = self._open_round_row(submission_id)
                if round_row is None:
                    raise SubmissionStateError(WORKTREE_CONFLICT, _MSG_NO_OPEN_ROUND)
                current = str(round_row["state"])
                if not review_round_transition_ok(current, "decided"):
                    raise SubmissionStateError(INVALID_PARAMS, _MSG_ROUND_CLOSED)
                consistency = review_round_consistency_error_code("decided", decision)
                assert consistency is None  # the closed value was validated above
                self._conn.execute(
                    "INSERT INTO review_decisions"
                    " (decision_id, round_id, decision, body, decided_by, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        "dec_" + str(round_row["round_id"])[len("rnd_") :],
                        str(round_row["round_id"]),
                        decision,
                        body,
                        decided_by,
                        now,
                    ),
                )
                self._conn.execute(
                    "UPDATE review_rounds SET state = 'decided', decision = ?, finished_at = ?"
                    " WHERE round_id = ? AND state = 'open'",
                    (decision, now, str(round_row["round_id"])),
                )
                self._move_submission(
                    submission_id,
                    from_states=(record.state,),
                    to_state=decision,
                    now=now,
                )
                updated_round = self._select_round(str(round_row["round_id"]))
                self._conn.commit()
            except SubmissionStateError:
                self._conn.rollback()
                raise
            except BaseException:
                self._conn.rollback()
                raise
            updated = self._select_submission(submission_id)
        assert updated is not None and updated_round is not None
        ledger = self._ledger_heads(submission_id).get(str(round_row["round_id"]))
        return (
            _row_to_submission(updated),
            _row_to_round(
                updated_round,
                head_sha=None if ledger is None else ledger[0],
                base_sha=None if ledger is None else ledger[1],
            ),
        )

    def add_comment(
        self,
        submission_id: str,
        *,
        comment_id: str,
        round_no: int | None,
        path: str | None,
        line: int | None,
        body: str,
        author_kind: str,
        bot_id: str | None,
        severity: str | None,
        now: float,
    ) -> tuple[RoundRecord, CommentRecord]:
        """Append one comment to a submission's **open** round (a closed round refuses).

        `round_no=None` targets the open round. Comments on a decided/abandoned round are refused
        (`WORKTREE_CONFLICT`): a review comment that no round owns would never be shown.
        """
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                record = self._require_submission(submission_id)
                target = self._target_round(record, round_no)
                if target is None:
                    raise SubmissionStateError(WORKTREE_CONFLICT, _MSG_NO_OPEN_ROUND)
                if target.state != "open":
                    raise SubmissionStateError(WORKTREE_CONFLICT, _MSG_ROUND_CLOSED)
                self._conn.execute(
                    f"INSERT INTO review_comments ({_COMMENT_COLUMNS})"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        comment_id,
                        target.round_id,
                        path,
                        line,
                        body,
                        author_kind,
                        bot_id,
                        severity,
                        now,
                    ),
                )
                self._conn.commit()
            except SubmissionStateError:
                self._conn.rollback()
                raise
            except sqlite3.IntegrityError as exc:
                self._conn.rollback()
                raise SubmissionStateError(_integrity_code(exc), _MSG_DUPLICATE) from exc
            except BaseException:
                self._conn.rollback()
                raise
            row = self._conn.execute(
                f"SELECT {_COMMENT_COLUMNS} FROM review_comments WHERE comment_id = ?",
                (comment_id,),
            ).fetchone()
        if row is None:  # pragma: no cover
            raise SubmissionStateError(INTERNAL, _MSG_REFUSED)
        return target, _row_to_comment(row)

    def abandonment(self, submission_id: str, *, now: float) -> tuple[SubmissionRecord, bool]:
        """`active → abandoned` plus abandoning the open round; never deletes anything.

        | current state | result |
        |---|---|
        | `open` / `in_review` / `changes_requested` | written, `changed=True`, round abandoned |
        | `abandoned` | untouched, `changed=False` (idempotent retry) |
        | `accepted` / `merged` / `rejected` | `WORKTREE_CONFLICT` (history is not rewritten) |
        """
        with self._lock:
            row = self._select_submission(submission_id)
            if row is None:
                raise SubmissionStateError(INVALID_PARAMS, _MSG_MISSING_ROW)
            record = _row_to_submission(row)
            if record.state == "abandoned":
                return record, False
            if record.state not in SUBMISSION_ACTIVE:
                raise SubmissionStateError(WORKTREE_CONFLICT, _MSG_WRONG_STATE)
            try:
                with self._conn:
                    changed = self._conn.execute(
                        "UPDATE submissions SET state = 'abandoned', updated_at = ?"
                        f" WHERE submission_id = ? AND state IN ({_ACTIVE_PLACEHOLDERS})",
                        (now, submission_id, *sorted(SUBMISSION_ACTIVE)),
                    ).rowcount
                    if changed:
                        self._conn.execute(
                            "UPDATE review_rounds SET state = 'abandoned', finished_at = ?"
                            " WHERE submission_id = ? AND state = 'open'",
                            (now, submission_id),
                        )
            except sqlite3.IntegrityError as exc:  # pragma: no cover - no constraint can fire
                raise SubmissionStateError(_integrity_code(exc), _MSG_REFUSED) from exc
            updated = self._select_submission(submission_id)
        if updated is None:  # pragma: no cover
            raise SubmissionStateError(INTERNAL, _MSG_REFUSED)
        return _row_to_submission(updated), changed > 0

    # -- internals ---------------------------------------------------------
    def _select_submission(self, submission_id: str) -> sqlite3.Row | None:
        return cast(
            "sqlite3.Row | None",
            self._conn.execute(
                f"SELECT {_SUBMISSION_COLUMNS} FROM submissions WHERE submission_id = ?",
                (submission_id,),
            ).fetchone(),
        )

    def _select_round(self, round_id: str) -> sqlite3.Row | None:
        return cast(
            "sqlite3.Row | None",
            self._conn.execute(
                f"SELECT {_ROUND_COLUMNS} FROM review_rounds WHERE round_id = ?", (round_id,)
            ).fetchone(),
        )

    def _require_submission(self, submission_id: str) -> SubmissionRecord:
        row = self._select_submission(submission_id)
        if row is None:
            raise SubmissionStateError(INVALID_PARAMS, _MSG_MISSING_ROW)
        return _row_to_submission(row)

    def _highest_round_no(self, submission_id: str) -> int:
        raw = self._conn.execute(
            "SELECT MAX(round_no) FROM review_rounds WHERE submission_id = ?", (submission_id,)
        ).fetchone()
        return 0 if raw is None or raw[0] is None else int(raw[0])

    def _open_round_row(self, submission_id: str) -> sqlite3.Row | None:
        return cast(
            "sqlite3.Row | None",
            self._conn.execute(
                f"SELECT {_ROUND_COLUMNS} FROM review_rounds"
                " WHERE submission_id = ? AND state = 'open' ORDER BY round_no DESC LIMIT 1",
                (submission_id,),
            ).fetchone(),
        )

    def _target_round(self, record: SubmissionRecord, round_no: int | None) -> RoundRecord | None:
        rounds = self._rounds_locked(record.submission_id)
        if round_no is None:
            return next((item for item in reversed(rounds) if item.state == "open"), None)
        return next((item for item in rounds if item.round_no == round_no), None)

    def _has_active(self, workstream_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM submissions WHERE workstream_id = ?"
            f" AND state IN ({_ACTIVE_PLACEHOLDERS}) LIMIT 1",
            (workstream_id, *sorted(SUBMISSION_ACTIVE)),
        ).fetchone()
        return row is not None

    def _move_submission(
        self,
        submission_id: str,
        *,
        from_states: tuple[str, ...],
        to_state: str,
        now: float,
        head_sha: str | None = None,
        base_sha: str | None = None,
    ) -> int:
        """Conditional `UPDATE … WHERE state IN (…)`: a racing writer sees `rowcount == 0`."""
        placeholders = ", ".join("?" for _ in from_states)
        assignments = ["state = ?", "updated_at = ?"]
        params: list[object] = [to_state, now]
        if head_sha is not None:
            assignments.append("head_sha = ?")
            params.append(head_sha)
        if base_sha is not None:
            assignments.append("base_sha = ?")
            params.append(base_sha)
        params.append(submission_id)
        params.extend(from_states)
        return self._conn.execute(
            f"UPDATE submissions SET {', '.join(assignments)}"
            f" WHERE submission_id = ? AND state IN ({placeholders})",
            tuple(params),
        ).rowcount

    def _require_parents(self, repo_id: str, workstream_id: str, bot_id: str) -> None:
        if not self._exists("repos", "repo_id", repo_id):
            raise SubmissionStateError(REPO_NOT_BOUND, _MSG_PARENT_MISSING)
        if not self._exists("workstreams", "workstream_id", workstream_id):
            raise SubmissionStateError(INVALID_PARAMS, _MSG_PARENT_MISSING)
        if not self._exists("bots", "bot_id", bot_id):
            raise SubmissionStateError(INVALID_PARAMS, _MSG_PARENT_MISSING)

    def _exists(self, table: str, column: str, value: str) -> bool:
        row = self._conn.execute(
            f"SELECT 1 FROM {table} WHERE {column} = ? LIMIT 1", (value,)
        ).fetchone()
        return row is not None

    # -- the audit ledger (spec D6) ----------------------------------------
    def _write_round_ledger(
        self,
        submission_id: str,
        round_id: str,
        *,
        round_no: int,
        head_sha: str,
        base_sha: str,
        stat: SubmissionStats,
        now: float,
    ) -> None:
        """Record which commit pair a round reviewed (v10's `review_rounds` has no such column)."""
        self._audit(
            audit_id=f"{AUDIT_ROUND_STARTED}:{round_id}",
            action=AUDIT_ROUND_STARTED,
            subject=round_id,
            payload={
                "submissionId": submission_id,
                "roundNo": round_no,
                "headSha": head_sha,
                "baseSha": base_sha,
                "stat": {
                    "filesChanged": stat.files_changed,
                    "insertions": stat.insertions,
                    "deletions": stat.deletions,
                },
            },
            now=now,
        )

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
            " VALUES (?, 'submission', ?, ?, ?, ?)",
            (audit_id, action, subject, json.dumps(payload, sort_keys=True), now),
        )

    def _ledger_entries(self, submission_id: str) -> dict[str, dict[str, object]]:
        rows = self._conn.execute(
            "SELECT subject, payload_json FROM audit_log WHERE action = ?"
            " AND payload_json LIKE ? ORDER BY created_at, subject",
            (AUDIT_ROUND_STARTED, f'%"submissionId": "{submission_id}"%'),
        ).fetchall()
        entries: dict[str, dict[str, object]] = {}
        for row in rows:
            raw = row["payload_json"]
            if not isinstance(raw, str):
                continue
            try:
                parsed = json.loads(raw)
            except ValueError:  # pragma: no cover - only our own json is written
                continue
            if isinstance(parsed, dict):
                entries[str(row["subject"])] = parsed
        return entries

    def _ledger_heads(self, submission_id: str) -> dict[str, tuple[str, str]]:
        out: dict[str, tuple[str, str]] = {}
        for round_id, payload in self._ledger_entries(submission_id).items():
            head = payload.get("headSha")
            base = payload.get("baseSha")
            if isinstance(head, str) and isinstance(base, str):
                out[round_id] = (head, base)
        return out

    def _ledger_stats(self, submission_id: str) -> SubmissionStats | None:
        """The stat snapshot of the **lowest** round (round 1 is the submission's own diff)."""
        entries = self._ledger_entries(submission_id)
        if not entries:
            return None
        first = min(entries.values(), key=lambda payload: _round_no_of(payload))
        stat = first.get("stat")
        if not isinstance(stat, dict):
            return None
        return SubmissionStats(
            files_changed=_stat_value(stat, "filesChanged"),
            insertions=_stat_value(stat, "insertions"),
            deletions=_stat_value(stat, "deletions"),
        )


__all__ = [
    "AUDIT_ROUND_CAP_OVERRIDE",
    "AUDIT_ROUND_STARTED",
    "AUDIT_SUBMISSION_REJECTED",
    "SubmissionStore",
]
