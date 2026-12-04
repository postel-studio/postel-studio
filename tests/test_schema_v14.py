"""U21a · schema v14: `run_inputs` — the one snapshot a run **saw** (issue #145).

Every test uses a **real SQLite file** under ``tmp_path``; nothing is mocked. The v13 fixture is
built by replaying the **shipped migration code** (``_MIGRATIONS[:13]``), then seeding rows the way
a real v13 kernel wrote them and stamping ``user_version = 13``; ``open_state_db`` then runs the
appended v14 step.

Object names / column lists are copied from the contract
(``docs/design/issues/U21a-trajectory.md`` §1/§6) rather than imported from ``db._V14_*``: a test
that mirrors implementation constants cannot tell whether either still matches the design.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from postel_studio.storage import db as state_db

# Contract (U21a §1/§6). Hard-coded on purpose: see the module docstring.
V14_AUDIT_ID = "schema.migrate.v14"
TABLE = "run_inputs"
COLUMNS = ("run_id", "snapshot_json", "created_at")
BACKUP_SUFFIX = ".v13.bak"

REPO = "deadbeefcafe"
BOT_ID = "bot_01J8Z3K4M5N6P7Q8R9S0T1V2W3"
THREAD_ID = "thr_01J8Z3K4M5N6P7Q8R9S0T1V2W4"
RUN_ID = "run_01J8Z3K4M5N6P7Q8R9S0T1V2W5"
EVENT_ID = "evt_01J8Z3K4M5N6P7Q8R9S0T1V2W6"
USAGE_ID = "usg_01J8Z3K4M5N6P7Q8R9S0T1V2W7"
SNAPSHOT = '{"model":"gpt-4o","provider":"openai_chat","system_prompt":"hi"}'


def _exec(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> None:
    conn.execute(sql, params)


def _user_version(path: Path) -> int:
    with sqlite3.connect(path) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _schema_objects(path: Path, kind: str) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,))
        }


def _columns(path: Path, table: str) -> tuple[str, ...]:
    with sqlite3.connect(path) as conn:
        return tuple(str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})"))


def _seed_v13_user_data(conn: sqlite3.Connection) -> None:
    """One repo, one Bot, one bot thread, one finished run, one event, one usage row."""
    _exec(
        conn,
        "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
        " VALUES (?, '/srv/repos/a', NULL, 'main', 1.0, NULL)",
        (REPO,),
    )
    _exec(
        conn,
        "INSERT INTO bots"
        " (bot_id, name, folder_id, origin_repo_id, color, avatar_seed, provider, model,"
        "  permission, approval_mode, deleted_at, created_at, role)"
        " VALUES (?, 'builder', NULL, ?, '#6A6BF5', NULL, 'acme', 'gpt-4o', 'L2', 'ask',"
        "         NULL, 2.0, 'worker')",
        (BOT_ID, REPO),
    )
    _exec(
        conn,
        "INSERT INTO threads (thread_id, kind, bot_id, group_id, repo_id, title, created_at,"
        " updated_at, last_message_at)"
        " VALUES (?, 'bot', ?, NULL, NULL, 'a thread', 3.0, 3.0, 3.0)",
        (THREAD_ID, BOT_ID),
    )
    _exec(
        conn,
        "INSERT INTO runs"
        " (run_id, thread_id, bot_id, state, origin, provider, model, parent_run_id,"
        "  checkpoint_json, error_code, created_at, started_at, finished_at,"
        "  workspace_worktree_id)"
        " VALUES (?, ?, ?, 'done', 'user', 'openai_chat', 'gpt-4o', NULL, NULL, NULL,"
        "         4.0, 4.5, 5.0, NULL)",
        (RUN_ID, THREAD_ID, BOT_ID),
    )
    _exec(
        conn,
        "INSERT INTO events (event_id, thread_id, seq, run_id, type, payload_json, created_at)"
        " VALUES (?, ?, 1, ?, 'run.started', '{\"type\":\"run.started\"}', 4.5)",
        (EVENT_ID, THREAD_ID, RUN_ID),
    )
    _exec(
        conn,
        "INSERT INTO usage (usage_id, run_id, prompt_tokens, completion_tokens, cached_tokens,"
        " cost_micros, created_at) VALUES (?, ?, 120, 45, 0, 0, 5.0)",
        (USAGE_ID, RUN_ID),
    )


def _build_v13_database(path: Path) -> None:
    """Create a genuine v13 database by replaying the shipped migrations (``_MIGRATIONS[:13]``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        for index, migration in enumerate(state_db._MIGRATIONS[:13]):
            if isinstance(migration, str):
                conn.executescript(migration)
            else:
                migration(conn)
            assert isinstance(migration, str) == (index < 6), "v13 fixture drifted from db.py"
        conn.execute("PRAGMA user_version = 13")
        _seed_v13_user_data(conn)
        conn.commit()
        assert [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")] == []
    finally:
        conn.close()
    assert _user_version(path) == 13
    assert TABLE not in _schema_objects(path, "table")


# ---------------------------------------------------------------------------
# AC1 — a shipped v13 database upgrades to v14 and keeps every row
# ---------------------------------------------------------------------------


def test_v13_database_upgrades_to_v14_and_keeps_rows(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v13_database(path)
    with sqlite3.connect(path) as conn:
        bots_before = [tuple(row) for row in conn.execute("SELECT * FROM bots")]
        runs_before = [tuple(row) for row in conn.execute("SELECT * FROM runs")]
        events_before = [tuple(row) for row in conn.execute("SELECT * FROM events")]
        usage_before = [tuple(row) for row in conn.execute("SELECT * FROM usage")]

    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 14
        assert [tuple(row) for row in conn.execute("SELECT * FROM bots")] == bots_before
        assert [tuple(row) for row in conn.execute("SELECT * FROM runs")] == runs_before
        assert [tuple(row) for row in conn.execute("SELECT * FROM events")] == events_before
        assert [tuple(row) for row in conn.execute("SELECT * FROM usage")] == usage_before
        assert [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")] == []
    finally:
        conn.close()
    assert TABLE in _schema_objects(path, "table")
    assert _columns(path, TABLE) == COLUMNS


def test_v14_audit_report_records_the_step_and_the_backup(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v13_database(path)
    conn = state_db.open_state_db(path)
    try:
        row = conn.execute(
            "SELECT actor, action, subject, payload_json FROM audit_log WHERE audit_id = ?",
            (V14_AUDIT_ID,),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None
    actor, action, subject, payload_json = row
    assert (str(actor), str(action), str(subject)) == ("migration", "schema.migrate", "v13->v14")
    payload = json.loads(str(payload_json))
    assert payload["from_version"] == 13
    assert payload["to_version"] == 14
    assert payload["tables"] == [TABLE]
    assert payload["columns"] == list(COLUMNS)
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    assert payload["backup"]["path"] == backup.name
    assert payload["backup"]["size"] == backup.stat().st_size
    assert payload["backup"]["sha256"] == hashlib.sha256(backup.read_bytes()).hexdigest()


def test_v13_snapshot_is_written_and_opens_at_v13(tmp_path: Path) -> None:
    """The rollback story: ``.v13.bak`` is a real v13 database without the new table."""
    path = tmp_path / "state.db"
    _build_v13_database(path)
    state_db.open_state_db(path).close()
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    assert backup.exists()
    assert _user_version(backup) == 13
    assert TABLE not in _schema_objects(backup, "table")
    with sqlite3.connect(backup) as conn:
        assert [tuple(row) for row in conn.execute("SELECT run_id FROM runs")] == [(RUN_ID,)]


def test_reopening_a_v14_database_is_a_no_op(tmp_path: Path) -> None:
    """The postcondition is re-entrant: a second open does nothing and writes no second report."""
    path = tmp_path / "state.db"
    _build_v13_database(path)
    state_db.open_state_db(path).close()
    second = state_db.open_state_db(path)
    try:
        reports = second.execute(
            "SELECT COUNT(*) FROM audit_log WHERE audit_id = ?", (V14_AUDIT_ID,)
        ).fetchone()[0]
        assert int(reports) == 1
        assert int(second.execute("PRAGMA user_version").fetchone()[0]) == 14
    finally:
        second.close()


def test_crash_between_v14_commit_and_version_write_is_reentrant(tmp_path: Path) -> None:
    """Simulate the SIGKILL window: the table is committed, `user_version` is still 13."""
    path = tmp_path / "state.db"
    _build_v13_database(path)
    with sqlite3.connect(path) as conn:
        conn.execute(
            f"CREATE TABLE {TABLE} ("
            " run_id TEXT PRIMARY KEY REFERENCES runs(run_id) ON DELETE CASCADE,"
            " snapshot_json TEXT NOT NULL, created_at REAL NOT NULL)"
        )
        conn.commit()
    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 14
        # The postcondition was already met, so the step did nothing and wrote no report: the
        # database was complete before the version stamp, which is exactly the crash shape.
        reports = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE audit_id = ?", (V14_AUDIT_ID,)
        ).fetchone()[0]
        assert int(reports) == 0
    finally:
        conn.close()


def test_fresh_database_is_created_at_v14_without_a_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("POSTEL_HOME", str(tmp_path / "home"))
    path = tmp_path / "home" / "state.db"
    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 14
        assert TABLE in _schema_objects(path, "table")
    finally:
        conn.close()
    assert not path.with_name(path.name + BACKUP_SUFFIX).exists()


# ---------------------------------------------------------------------------
# AC2 — one row per run, written once, cascaded with its run
# ---------------------------------------------------------------------------


def test_run_inputs_is_one_row_per_run(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v13_database(path)
    state_db.open_state_db(path).close()
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            f"INSERT INTO {TABLE} (run_id, snapshot_json, created_at) VALUES (?, ?, 1.0)",
            (RUN_ID, SNAPSHOT),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                f"INSERT INTO {TABLE} (run_id, snapshot_json, created_at) VALUES (?, ?, 2.0)",
                (RUN_ID, "{}"),
            )


def test_run_inputs_is_cascaded_away_with_its_run(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v13_database(path)
    state_db.open_state_db(path).close()
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            f"INSERT INTO {TABLE} (run_id, snapshot_json, created_at) VALUES (?, ?, 1.0)",
            (RUN_ID, SNAPSHOT),
        )
        conn.commit()
        # `events` / `usage` predate v14 and do not cascade (out of this slice's scope); clear them
        # so the only thing under test is the new table's own ON DELETE CASCADE.
        conn.execute("DELETE FROM events WHERE run_id = ?", (RUN_ID,))
        conn.execute("DELETE FROM usage WHERE run_id = ?", (RUN_ID,))
        conn.execute("DELETE FROM runs WHERE run_id = ?", (RUN_ID,))
        conn.commit()
        assert conn.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0] == 0
        # The old data is still intact: the cascade removed the run and its snapshot together.
        assert conn.execute("SELECT COUNT(*) FROM bots").fetchone()[0] == 1


def test_run_inputs_rejects_a_snapshot_for_a_run_that_does_not_exist(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v13_database(path)
    state_db.open_state_db(path).close()
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                f"INSERT INTO {TABLE} (run_id, snapshot_json, created_at)"
                " VALUES ('run_nope', ?, 1.0)",
                (SNAPSHOT,),
            )


def test_v14_table_is_registered_in_the_migration_chain() -> None:
    assert state_db.SCHEMA_VERSION == 14
    assert len(state_db._MIGRATIONS) == 14
    assert state_db._MIGRATIONS[-1] is state_db._migrate_to_v14
