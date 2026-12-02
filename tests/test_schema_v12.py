"""D09 · schema v12: `bots.role` (manager / worker) — issue #128.

Every test uses a **real SQLite file** under `tmp_path`; nothing is mocked. One test per acceptance
criterion in `docs/design/issues/D09-bot-roles.md` §11. Column names / the closed set are copied
from the spec (the contract) rather than imported from `db._V12_*`: a test that mirrors
implementation constants cannot tell whether either still matches the design.

The v11 fixture is built by replaying the **shipped migration code** (`_MIGRATIONS[:11]`), including
D01/D02/D03's function steps and D08's v11 step, then seeding rows the way a real v11 kernel wrote
them and stamping `user_version = 11`. `open_state_db` then runs the appended v12 step.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from postel_studio.storage import db as state_db

# Contract (D09 §6). Hard-coded on purpose: see the module docstring.
ROLE_VALUES = ("manager", "worker")
V12_AUDIT_ID = "schema.migrate.v12"

REPO_ID = "deadbeefcafe"
BOT_ID = f"{REPO_ID}/builder"


def _exec(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> None:
    conn.execute(sql, params)


def _user_version(path: Path) -> int:
    with sqlite3.connect(path) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _table_names(path: Path) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }


def _columns(path: Path, table: str) -> tuple[str, ...]:
    with sqlite3.connect(path) as conn:
        return tuple(str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})"))


def _seed_v11_user_data(conn: sqlite3.Connection) -> None:
    """One repo + one bot at the v11 shape; enough for `_v8_has_user_data` to want a backup."""
    _exec(
        conn,
        "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
        " VALUES (?, '/srv/repos/r', NULL, 'main', 1.0, NULL)",
        (REPO_ID,),
    )
    _exec(
        conn,
        "INSERT INTO bots"
        " (bot_id, name, origin_repo_id, provider, model, permission, created_at)"
        " VALUES (?, 'builder', ?, 'acme', 'gpt-4o', 'L1', 2.0)",
        (BOT_ID, REPO_ID),
    )


def _build_v11_database(path: Path) -> None:
    """Create a genuine v11 database by replaying the shipped migrations (`_MIGRATIONS[:11]`)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        for index, migration in enumerate(state_db._MIGRATIONS[:11]):
            if isinstance(migration, str):
                conn.executescript(migration)
            else:
                migration(conn)
            assert isinstance(migration, str) == (index < 6), "v11 fixture drifted from db.py"
        conn.execute("PRAGMA user_version = 11")
        _seed_v11_user_data(conn)
        conn.commit()
        assert [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")] == []
    finally:
        conn.close()
    assert _user_version(path) == 11
    assert "role" not in _columns(path, "bots")
    assert "providers" in _table_names(path)


def _fresh_database(tmp_path: Path) -> Path:
    path = tmp_path / "state.db"
    conn = state_db.open_state_db(path)
    conn.close()
    return path


def _audit_rows(path: Path) -> list[sqlite3.Row]:
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        return list(conn.execute("SELECT * FROM audit_log ORDER BY created_at, audit_id"))


# ---------------------------------------------------------------------------
# AC1 — a shipped v11 database upgrades and keeps every row; existing bots become worker
# ---------------------------------------------------------------------------


def test_v11_database_upgrades_to_v12_and_backfills_worker(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v11_database(path)
    with sqlite3.connect(path) as conn:
        repos_before = [tuple(row) for row in conn.execute("SELECT * FROM repos ORDER BY repo_id")]
        bots_before = tuple(
            conn.execute(
                "SELECT bot_id, name, permission, provider, model, origin_repo_id, created_at"
                " FROM bots WHERE bot_id = ?",
                (BOT_ID,),
            ).fetchone()
        )

    conn = state_db.open_state_db(path)
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        # The appended v13 step (issue #127) runs on the same open; this test only pins that
        # the v12 columns are readable at the current kernel version.
        assert version == state_db.SCHEMA_VERSION >= 12
        assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
        assert [tuple(row) for row in conn.execute("SELECT * FROM repos ORDER BY repo_id")] == (
            repos_before
        )
        # The pre-v12 columns are byte-identical; the appended column is `worker`.
        row = conn.execute(
            "SELECT bot_id, name, permission, provider, model, origin_repo_id, created_at, role"
            " FROM bots WHERE bot_id = ?",
            (BOT_ID,),
        ).fetchone()
        assert row is not None
        assert tuple(row)[:7] == bots_before
        assert row[7] == "worker"
        assert (
            int(conn.execute("SELECT COUNT(*) FROM bots WHERE role = 'worker'").fetchone()[0]) == 1
        )
    finally:
        conn.close()
    assert "role" in _columns(path, "bots")


def test_upgrade_leaves_a_restorable_v11_backup_with_a_checksum_report(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v11_database(path)
    backup = path.with_name(path.name + ".v11.bak")
    assert not backup.exists()

    conn = state_db.open_state_db(path)
    conn.close()

    assert backup.exists()
    assert _user_version(backup) == 11
    assert "role" not in _columns(backup, "bots")
    with sqlite3.connect(backup) as conn:
        assert int(conn.execute("SELECT COUNT(*) FROM bots").fetchone()[0]) == 1
    reports = [row for row in _audit_rows(path) if row["audit_id"] == V12_AUDIT_ID]
    assert len(reports) == 1
    payload = json.loads(str(reports[0]["payload_json"]))
    assert payload["from_version"] == 11
    assert payload["to_version"] == 12
    assert payload["tables"] == ["bots"]
    assert payload["columns"] == ["role"]
    assert payload["bots"] == 1
    assert payload["backup"]["path"] == backup.name
    assert payload["backup"]["size"] == backup.stat().st_size
    assert payload["backup"]["sha256"] == hashlib.sha256(backup.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# AC3 — a fresh install is created at v12 with no backup
# ---------------------------------------------------------------------------


def test_fresh_database_is_created_at_v12_without_a_backup(tmp_path: Path) -> None:
    # V09 appends v13 on the same open (issue #127); this test still proves the v12 column and that
    # the v12 step wrote a report with no backup on a fresh install.
    path = _fresh_database(tmp_path)
    assert _user_version(path) == state_db.SCHEMA_VERSION >= 12
    assert "role" in _columns(path, "bots")
    assert not path.with_name(path.name + ".v11.bak").exists()
    reports = [row for row in _audit_rows(path) if row["audit_id"] == V12_AUDIT_ID]
    assert len(reports) == 1
    assert json.loads(str(reports[0]["payload_json"]))["backup"] is None


# ---------------------------------------------------------------------------
# AC4 — re-opening is a no-op
# ---------------------------------------------------------------------------


def test_reopening_a_v12_database_is_a_no_op(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v11_database(path)
    first = state_db.open_state_db(path)
    with first:
        first.execute("UPDATE bots SET role = 'manager' WHERE bot_id = ?", (BOT_ID,))
    reports_after_first = len(_audit_rows(path))

    second = state_db.open_state_db(path)
    try:
        assert int(second.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        # The re-open must not reset a promoted row back to the DEFAULT.
        assert (
            str(second.execute("SELECT role FROM bots WHERE bot_id = ?", (BOT_ID,)).fetchone()[0])
            == "manager"
        )
    finally:
        second.close()
    assert len(_audit_rows(path)) == reports_after_first


# ---------------------------------------------------------------------------
# AC5 — a failed step leaves the database at v11
# ---------------------------------------------------------------------------


def test_failed_v12_step_leaves_the_v11_database_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.db"
    _build_v11_database(path)
    monkeypatch.setattr(
        state_db,
        "_V12_DDL",
        (*state_db._V12_DDL, "ALTER TABLE bots ADD COLUMN role TEXT"),
    )
    with pytest.raises(sqlite3.OperationalError):
        state_db.open_state_db(path)
    assert _user_version(path) == 11
    assert "role" not in _columns(path, "bots")
    assert path.with_name(path.name + ".v11.bak").exists(), "the restore point is written first"
    with sqlite3.connect(path) as conn:
        assert int(conn.execute("SELECT COUNT(*) FROM bots").fetchone()[0]) == 1

    # A repaired database still upgrades: the failed attempt left nothing behind.
    monkeypatch.undo()
    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        assert (
            str(conn.execute("SELECT role FROM bots WHERE bot_id = ?", (BOT_ID,)).fetchone()[0])
            == "worker"
        )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC6 — crash between COMMIT and the version write is re-entrant
# ---------------------------------------------------------------------------


def test_crash_between_v12_commit_and_version_write_is_reentrant(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v11_database(path)
    first = state_db.open_state_db(path)
    first.close()
    backup_bytes = path.with_name(path.name + ".v11.bak").read_bytes()
    reports_before = len(_audit_rows(path))

    # Simulate the SIGKILL window: v12 objects are committed, `user_version` is still 11.
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version = 11")
    assert _user_version(path) == 11

    second = state_db.open_state_db(path)
    try:
        assert int(second.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        assert (
            str(second.execute("SELECT role FROM bots WHERE bot_id = ?", (BOT_ID,)).fetchone()[0])
            == "worker"
        )
    finally:
        second.close()
    assert path.with_name(path.name + ".v11.bak").read_bytes() == backup_bytes
    assert len(_audit_rows(path)) == reports_before, "re-entry must not write a second report"


# ---------------------------------------------------------------------------
# AC7 — NOT NULL, default `worker`, and a real closed set
# ---------------------------------------------------------------------------


def test_role_column_is_not_null_defaulted_and_closed(tmp_path: Path) -> None:
    path = _fresh_database(tmp_path)
    with sqlite3.connect(path) as conn:
        conn.row_factory = sqlite3.Row
        info = {str(row["name"]): row for row in conn.execute("PRAGMA table_info(bots)")}
        role = info["role"]
        assert int(role["notnull"]) == 1
        assert role["dflt_value"] == "'worker'"
        sql = str(conn.execute("SELECT sql FROM sqlite_master WHERE name = 'bots'").fetchone()[0])
        assert "CHECK (role IN ('manager', 'worker'))" in sql

        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO bots (bot_id, name, permission, created_at)"
            " VALUES ('bot_a', 'alpha', 'L1', 1.0)"
        )
        assert conn.execute("SELECT role FROM bots WHERE bot_id='bot_a'").fetchone()[0] == "worker"
        conn.execute(
            "INSERT INTO bots (bot_id, name, permission, created_at, role)"
            " VALUES ('bot_b', 'beta', 'L1', 1.0, 'manager')"
        )
        assert conn.execute("SELECT role FROM bots WHERE bot_id='bot_b'").fetchone()[0] == "manager"
        for bad in ("boss", "", "Manager", "admin"):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO bots (bot_id, name, permission, created_at, role)"
                    " VALUES ('bot_bad', 'bad', 'L1', 1.0, ?)",
                    (bad,),
                )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE bots SET role = 'boss' WHERE bot_id = 'bot_a'")
