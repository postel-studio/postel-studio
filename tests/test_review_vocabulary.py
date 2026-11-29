"""D04a AC11: the review vocabularies are closed, and the write boundary enforces them.

Real SQLite files: an illegal value must be refused **before** a row exists, and a legal decision
must land the round row and the decision row in one transaction.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from postel_studio.domain.state import (
    ALREADY_EXISTS,
    INVALID_PARAMS,
    REVIEW_DECISIONS,
    REVIEW_ROUND_STATES,
    REVIEW_ROUND_TERMINAL,
    REVIEW_ROUND_TRANSITIONS,
    StateError,
    review_decision_error_code,
    review_decision_ok,
    review_round_consistency_error_code,
    review_round_state_error_code,
    review_round_state_ok,
    review_round_transition_ok,
)
from postel_studio.storage.db import ReviewStore, open_state_db

SUBMISSION_ID = "sub_00000000000000000000000001"


def _db(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


def _seed_submission(db: Path, submission_id: str = SUBMISSION_ID) -> None:
    """Insert the v9 submission row the round needs as an FK parent (real DB, no mock)."""
    connection = open_state_db(db)
    try:
        connection.execute(
            "INSERT INTO submissions"
            " (submission_id, head_sha, base_sha, title, state, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'in_review', 10.0, 10.0)",
            (submission_id, "a" * 40, "b" * 40, "feat: demo"),
        )
        connection.commit()
    finally:
        connection.close()


def _count(db: Path, table: str, where: str = "", params: tuple[object, ...] = ()) -> int:
    sql = f"SELECT COUNT(*) FROM {table}"
    if where:
        sql += f" WHERE {where}"
    connection = open_state_db(db)
    try:
        return int(connection.execute(sql, params).fetchone()[0])
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Vocabulary constants and pure predicates
# ---------------------------------------------------------------------------


def test_review_round_state_vocabulary_is_closed() -> None:
    assert frozenset({"open", "decided", "abandoned"}) == REVIEW_ROUND_STATES
    assert frozenset({"decided", "abandoned"}) == REVIEW_ROUND_TERMINAL
    assert {
        "open": frozenset({"decided", "abandoned"}),
        "decided": frozenset(),
        "abandoned": frozenset(),
    } == REVIEW_ROUND_TRANSITIONS
    for legal in REVIEW_ROUND_STATES:
        assert review_round_state_ok(legal) is True
        assert review_round_state_error_code(legal) is None
    for illegal in ("OPEN", "pending", "in_review", "", None, 1, b"open"):
        assert review_round_state_ok(illegal) is False
        assert review_round_state_error_code(illegal) == INVALID_PARAMS


def test_review_decision_vocabulary_is_closed() -> None:
    assert frozenset({"accepted", "changes_requested", "rejected"}) == REVIEW_DECISIONS
    for legal in REVIEW_DECISIONS:
        assert review_decision_ok(legal) is True
        assert review_decision_error_code(legal) is None
    for illegal in ("approve", "accept", "APPROVED", "approved", "reject", "", None, 3):
        assert review_decision_ok(illegal) is False
        assert review_decision_error_code(illegal) == INVALID_PARAMS


def test_review_round_transitions_are_closed() -> None:
    assert review_round_transition_ok("open", "decided") is True
    assert review_round_transition_ok("open", "abandoned") is True
    for terminal in REVIEW_ROUND_TERMINAL:
        assert review_round_transition_ok(terminal, "open") is False
        assert review_round_transition_ok(terminal, "decided") is False
        assert review_round_transition_ok(terminal, "abandoned") is False
    assert review_round_transition_ok("pending", "decided") is False
    assert review_round_transition_ok(None, "decided") is False


def test_cross_column_consistency_is_closed() -> None:
    assert review_round_consistency_error_code("open", None) is None
    assert review_round_consistency_error_code("abandoned", None) is None
    assert review_round_consistency_error_code("decided", "accepted") is None
    assert review_round_consistency_error_code("decided", "changes_requested") is None
    assert review_round_consistency_error_code("decided", "rejected") is None
    # A decided round must carry a legal decision; a live/abandoned one must carry none.
    assert review_round_consistency_error_code("decided", None) == INVALID_PARAMS
    assert review_round_consistency_error_code("decided", "approved") == INVALID_PARAMS
    assert review_round_consistency_error_code("open", "accepted") == INVALID_PARAMS
    assert review_round_consistency_error_code("abandoned", "accepted") == INVALID_PARAMS
    assert review_round_consistency_error_code("pending", None) == INVALID_PARAMS


# ---------------------------------------------------------------------------
# Write boundary: illegal vocabulary never reaches a row
# ---------------------------------------------------------------------------


def test_review_store_refuses_an_illegal_round_state(state_home: Path, tmp_path: Path) -> None:
    """A row with an invented state (only possible because v10 has no CHECK) is not operable."""
    db = _db(tmp_path)
    _seed_submission(db)
    connection = open_state_db(db)
    try:
        connection.execute(
            "INSERT INTO review_rounds (round_id, submission_id, round_no, state)"
            # No DB CHECK on the vocabulary: this is why app-level validation exists.
            " VALUES ('rnd_bad', ?, 1, 'pending')",
            (SUBMISSION_ID,),
        )
        connection.commit()
    finally:
        connection.close()
    with ReviewStore(db) as store:
        with pytest.raises(StateError) as captured:
            store.decide("rnd_bad", "accepted", decided_by="maintainer")
        assert captured.value.code == INVALID_PARAMS
        with pytest.raises(StateError) as captured:
            store.abandon_round("rnd_bad")
        assert captured.value.code == INVALID_PARAMS
        # The illegal round is untouched and no decision was recorded.
        round_row = store.get_round("rnd_bad")
        assert round_row is not None and round_row.state == "pending"
        assert store.list_decisions("rnd_bad") == []


def test_review_store_refuses_an_illegal_decision(state_home: Path, tmp_path: Path) -> None:
    db = _db(tmp_path)
    _seed_submission(db)
    with ReviewStore(db) as store:
        store.open_round("rnd_1", SUBMISSION_ID, started_at=20.0)
        for illegal in ("approve", "accept", "APPROVED", ""):
            with pytest.raises(StateError) as captured:
                store.decide("rnd_1", illegal, decided_by="maintainer")
            assert captured.value.code == INVALID_PARAMS
        # Nothing was written by the refusals: round still open, no decision row.
        round_row = store.get_round("rnd_1")
        assert round_row is not None and round_row.state == "open"
        assert store.list_decisions("rnd_1") == []
        assert _count(db, "review_decisions") == 0


def test_round_open_refuses_bad_input(state_home: Path, tmp_path: Path) -> None:
    db = _db(tmp_path)
    _seed_submission(db)
    with ReviewStore(db) as store:
        for bad_round_no in (0, -1, True, 1.5):
            with pytest.raises(StateError) as captured:
                store.open_round("rnd_bad_no", SUBMISSION_ID, round_no=bad_round_no)  # type: ignore[arg-type]
            assert captured.value.code == INVALID_PARAMS
        with pytest.raises(StateError) as captured:
            store.open_round("", SUBMISSION_ID)
        assert captured.value.code == INVALID_PARAMS
        with pytest.raises(StateError) as captured:
            store.open_round("rnd_missing_submission", "sub_does_not_exist")
        assert captured.value.code == INVALID_PARAMS
        # Duplicate round id and duplicate (submission, round_no) are conflicts, not params.
        store.open_round("rnd_1", SUBMISSION_ID)
        with pytest.raises(StateError) as captured:
            store.open_round("rnd_1", SUBMISSION_ID, round_no=2)
        assert captured.value.code == ALREADY_EXISTS
        with pytest.raises(StateError) as captured:
            store.open_round("rnd_2", SUBMISSION_ID, round_no=1)
        assert captured.value.code == ALREADY_EXISTS
        assert _count(db, "review_rounds") == 1


# ---------------------------------------------------------------------------
# Legal lifecycle
# ---------------------------------------------------------------------------


def test_a_round_can_be_decided_once(state_home: Path, tmp_path: Path) -> None:
    db = _db(tmp_path)
    _seed_submission(db)
    with ReviewStore(db) as store:
        opened = store.open_round("rnd_1", SUBMISSION_ID, reviewer_bot_id=None)
        assert opened.state == "open" and opened.decision is None
        decided = store.decide("rnd_1", "changes_requested", decided_by="maintainer", at=30.0)
        assert decided.state == "decided"
        assert decided.decision == "changes_requested"
        assert decided.finished_at == 30.0
        with pytest.raises(StateError) as captured:
            store.decide("rnd_1", "accepted", decided_by="maintainer")
        assert captured.value.code == INVALID_PARAMS
        assert _count(db, "review_decisions") == 1
        decisions = store.list_decisions("rnd_1")
        assert len(decisions) == 1
        assert decisions[0].decision == "changes_requested"
        assert decisions[0].decided_by == "maintainer"
        assert decisions[0].decision_id.startswith("dec_")


def test_round_transitions_are_enforced(state_home: Path, tmp_path: Path) -> None:
    db = _db(tmp_path)
    _seed_submission(db)
    with ReviewStore(db) as store:
        store.open_round("rnd_decided", SUBMISSION_ID, round_no=1)
        store.decide("rnd_decided", "accepted", decided_by="bot_maintainer")
        with pytest.raises(StateError) as captured:
            store.abandon_round("rnd_decided")
        assert captured.value.code == INVALID_PARAMS
        # Abandoning an open round is legal and idempotent.
        store.open_round("rnd_open", SUBMISSION_ID, round_no=2)
        abandoned = store.abandon_round("rnd_open", at=40.0)
        assert abandoned.state == "abandoned" and abandoned.decision is None
        assert abandoned.finished_at == 40.0
        assert store.abandon_round("rnd_open").state == "abandoned"
        assert _count(db, "review_rounds", "state = 'abandoned'") == 1
        # An abandoned round cannot be decided afterwards.
        with pytest.raises(StateError) as captured:
            store.decide("rnd_open", "accepted", decided_by="maintainer")
        assert captured.value.code == INVALID_PARAMS
        with pytest.raises(StateError) as captured:
            store.abandon_round("rnd_does_not_exist")
        assert captured.value.code == INVALID_PARAMS


def test_decide_writes_the_round_and_decision_atomically(state_home: Path, tmp_path: Path) -> None:
    db = _db(tmp_path)
    _seed_submission(db)
    with ReviewStore(db) as store:
        store.open_round("rnd_1", SUBMISSION_ID, started_at=20.0)
        store.decide("rnd_1", "rejected", decided_by="maintainer", body="not this time", at=50.0)
        # Read the rows back with a plain connection (no store method involved).
        connection = open_state_db(db)
        try:
            round_row = connection.execute(
                "SELECT state, decision, finished_at FROM review_rounds WHERE round_id = 'rnd_1'"
            ).fetchone()
            decision_row = connection.execute(
                "SELECT decision, body, decided_by, created_at FROM review_decisions"
                " WHERE round_id = 'rnd_1'"
            ).fetchone()
        finally:
            connection.close()
        assert round_row is not None
        assert (round_row["state"], round_row["decision"], round_row["finished_at"]) == (
            "decided",
            "rejected",
            50.0,
        )
        assert decision_row is not None
        assert (
            decision_row["decision"],
            decision_row["body"],
            decision_row["decided_by"],
            decision_row["created_at"],
        ) == ("rejected", "not this time", "maintainer", 50.0)


def test_rounds_are_listed_in_order(state_home: Path, tmp_path: Path) -> None:
    db = _db(tmp_path)
    _seed_submission(db)
    with ReviewStore(db) as store:
        store.open_round("rnd_2", SUBMISSION_ID, round_no=2)
        store.open_round("rnd_1", SUBMISSION_ID, round_no=1)
        assert [item.round_no for item in store.list_rounds(SUBMISSION_ID)] == [1, 2]


def test_missing_round_is_reported_not_created(state_home: Path, tmp_path: Path) -> None:
    db = _db(tmp_path)
    with ReviewStore(db) as store:
        with pytest.raises(StateError) as captured:
            store.decide("rnd_nope", "accepted", decided_by="maintainer")
        assert captured.value.code == INVALID_PARAMS
        assert store.get_round("rnd_nope") is None


def test_review_tables_have_no_db_check_for_the_two_vocabularies(
    state_home: Path, tmp_path: Path
) -> None:
    """Documents *why* app-level validation exists: v10 deliberately has no CHECK (D02 D3)."""
    db = _db(tmp_path)
    connection = open_state_db(db)
    try:
        sql = str(
            connection.execute(
                "SELECT group_concat(sql, ' ') FROM sqlite_master"
                " WHERE name IN ('review_rounds', 'review_decisions')"
            ).fetchone()[0]
        )
    finally:
        connection.close()
    assert "review_rounds" in sql and "review_decisions" in sql
    # The only CHECK on these tables is `round_no >= 1`; neither vocabulary has one.
    assert "state IN (" not in sql
    assert "decision IN (" not in sql
    assert "round_no >= 1" in sql
    # Prove it: a raw insert with an invented state is accepted by SQLite.
    _seed_submission(db)
    connection = open_state_db(db)
    try:
        connection.execute(
            "INSERT INTO review_rounds (round_id, submission_id, round_no, state)"
            " VALUES ('rnd_raw', ?, 1, 'invented')",
            (SUBMISSION_ID,),
        )
        connection.commit()
        row = connection.execute(
            "SELECT state FROM review_rounds WHERE round_id = 'rnd_raw'"
        ).fetchone()
    finally:
        connection.close()
    assert row is not None and row["state"] == "invented"


def test_sqlite_error_type_is_not_masked(state_home: Path, tmp_path: Path) -> None:
    """A genuine DB failure keeps its type (the store only adds `StateError` for state rules)."""
    db = _db(tmp_path)
    _seed_submission(db)
    connection = open_state_db(db)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO review_comments (comment_id, round_id, body, author_kind,"
                " created_at) VALUES ('c1', 'missing-round', 'x', 'bot', 1.0)"
            )
    finally:
        connection.close()
