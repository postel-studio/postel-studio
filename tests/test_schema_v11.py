"""D08 · schema v11: `providers` / `provider_models` (issue #124).

Every test uses a **real SQLite file** under `tmp_path`; nothing is mocked. One test per acceptance
criterion in `docs/design/issues/D08-provider-models.md` §6. Table/column names are copied from the
spec (the contract) rather than imported from `db._V11_*`: a test that mirrors implementation
constants cannot tell whether either still matches the design.

The v10 fixture is built by replaying the **shipped migration code** (`_MIGRATIONS[:10]`), including
D01/D02/D03's function steps, then seeding rows the way a real v10 kernel wrote them and stamping
`user_version = 10`. `open_state_db` then runs the appended v11 step.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from postel_studio.storage import db as state_db

# Contract (D08 D2). Hard-coded on purpose: see the module docstring.
PROVIDER_COLUMNS = (
    "provider_id",
    "display_name",
    "protocol",
    "base_url",
    "api_key_ref",
    "created_at",
    "updated_at",
)
MODEL_COLUMNS = (
    "provider_id",
    "model_id",
    "display_name",
    "context_window",
    "max_output_tokens",
    "input_types",
    "reasoning",
    "created_at",
)
#: Column-name scan (D3/AC12): no plaintext key column may ever appear on either table.
FORBIDDEN_SECRET_COLUMNS = (
    "api_key",
    "key",
    "secret",
    "password",
    "access_token",
    "refresh_token",
    "token",
)
V11_AUDIT_ID = "schema.migrate.v11"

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


def _seed_v10_user_data(conn: sqlite3.Connection) -> None:
    """One repo + bot at the v10 shape: enough for `_v8_has_user_data` to want a backup."""
    _exec(
        conn,
        "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
        " VALUES (?, '/srv/repos/r', NULL, 'main', 1.0, NULL)",
        (REPO_ID,),
    )
    _exec(
        conn,
        "INSERT INTO bots (bot_id, name, origin_repo_id, provider, model, permission, created_at)"
        " VALUES (?, 'builder', ?, 'acme', 'gpt-4o', 'L1', 2.0)",
        (BOT_ID, REPO_ID),
    )


def _build_v10_database(path: Path) -> None:
    """Create a genuine v10 database by replaying the shipped migrations (`_MIGRATIONS[:10]`)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        for index, migration in enumerate(state_db._MIGRATIONS[:10]):
            if isinstance(migration, str):
                conn.executescript(migration)
            else:
                migration(conn)
            assert isinstance(migration, str) == (index < 6), "v10 fixture drifted from db.py"
        conn.execute("PRAGMA user_version = 10")
        _seed_v10_user_data(conn)
        conn.commit()
        assert [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")] == []
    finally:
        conn.close()
    assert _user_version(path) == 10
    assert "providers" not in _table_names(path)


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
# AC1 — a shipped v10 database upgrades and keeps every row
# ---------------------------------------------------------------------------


def test_v10_database_upgrades_to_v11_and_keeps_every_row(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v10_database(path)
    # v12 (D09) appends `bots.role`; compare the v11 columns so this stays a v11 test.
    v11_bot_columns = (
        "bot_id, name, folder_id, origin_repo_id, color, avatar_seed, provider, model,"
        " permission, approval_mode, deleted_at, created_at"
    )
    with sqlite3.connect(path) as conn:
        repos_before = [tuple(row) for row in conn.execute("SELECT * FROM repos ORDER BY repo_id")]
        bots_before = [
            tuple(row)
            for row in conn.execute(f"SELECT {v11_bot_columns} FROM bots ORDER BY bot_id")
        ]

    conn = state_db.open_state_db(path)
    try:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        assert version == state_db.SCHEMA_VERSION
        assert state_db.SCHEMA_VERSION >= 11
        assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
        tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master")}
        assert {"providers", "provider_models"} <= tables
        assert [tuple(row) for row in conn.execute("SELECT * FROM repos ORDER BY repo_id")] == (
            repos_before
        )
        assert [
            tuple(row)
            for row in conn.execute(f"SELECT {v11_bot_columns} FROM bots ORDER BY bot_id")
        ] == bots_before
    finally:
        conn.close()
    assert _columns(path, "providers") == PROVIDER_COLUMNS
    assert _columns(path, "provider_models") == MODEL_COLUMNS


def test_upgrade_leaves_a_restorable_v10_backup_with_a_checksum_report(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v10_database(path)
    backup = path.with_name(path.name + ".v10.bak")
    assert not backup.exists()

    conn = state_db.open_state_db(path)
    conn.close()

    assert backup.exists()
    assert _user_version(backup) == 10
    assert "providers" not in _table_names(backup)
    with sqlite3.connect(backup) as conn:
        assert int(conn.execute("SELECT COUNT(*) FROM bots").fetchone()[0]) == 1
    reports = [row for row in _audit_rows(path) if row["audit_id"] == V11_AUDIT_ID]
    assert len(reports) == 1
    payload = json.loads(str(reports[0]["payload_json"]))
    assert payload["from_version"] == 10
    assert payload["to_version"] == 11
    assert payload["tables"] == ["providers", "provider_models"]
    assert payload["indices"] == []
    assert payload["backup"]["path"] == backup.name
    assert payload["backup"]["size"] == backup.stat().st_size
    assert payload["backup"]["sha256"] == hashlib.sha256(backup.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# AC2 — a fresh install is created at v11 with no backup
# ---------------------------------------------------------------------------


def test_fresh_database_is_created_at_v11_without_a_backup(tmp_path: Path) -> None:
    path = _fresh_database(tmp_path)
    assert _user_version(path) == state_db.SCHEMA_VERSION
    assert state_db.SCHEMA_VERSION >= 11
    assert {"providers", "provider_models"} <= _table_names(path)
    assert not path.with_name(path.name + ".v10.bak").exists()
    reports = [row for row in _audit_rows(path) if row["audit_id"] == V11_AUDIT_ID]
    assert len(reports) == 1
    assert json.loads(str(reports[0]["payload_json"]))["backup"] is None


# ---------------------------------------------------------------------------
# AC3 — re-opening is a no-op
# ---------------------------------------------------------------------------


def test_reopening_a_v11_database_is_a_no_op(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v10_database(path)
    first = state_db.open_state_db(path)
    with first:
        first.execute(
            "INSERT INTO providers VALUES ('acme','Acme','openai_chat','https://x/v1',"
            "'provider.acme.api_key',1.0,1.0)"
        )
    reports_after_first = len(_audit_rows(path))

    second = state_db.open_state_db(path)
    try:
        assert int(second.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        assert int(second.execute("SELECT COUNT(*) FROM providers").fetchone()[0]) == 1
    finally:
        second.close()
    assert len(_audit_rows(path)) == reports_after_first


# ---------------------------------------------------------------------------
# AC4 — a failed step leaves the database at v10
# ---------------------------------------------------------------------------


def test_failed_v11_step_leaves_the_v10_database_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.db"
    _build_v10_database(path)
    monkeypatch.setattr(
        state_db,
        "_V11_DDL",
        (*state_db._V11_DDL, "CREATE TABLE provider_models (broken TEXT)"),
    )
    with pytest.raises(sqlite3.OperationalError):
        state_db.open_state_db(path)
    assert _user_version(path) == 10
    tables = _table_names(path)
    assert "providers" not in tables
    assert "provider_models" not in tables
    assert path.with_name(path.name + ".v10.bak").exists(), "the restore point is written first"
    with sqlite3.connect(path) as conn:
        assert int(conn.execute("SELECT COUNT(*) FROM bots").fetchone()[0]) == 1

    # A repaired database still upgrades: the failed attempt left nothing behind.
    monkeypatch.undo()
    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC5 — crash between COMMIT and the version write is re-entrant
# ---------------------------------------------------------------------------


def test_crash_between_v11_commit_and_version_write_is_reentrant(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v10_database(path)
    first = state_db.open_state_db(path)
    first.close()
    backup_bytes = path.with_name(path.name + ".v10.bak").read_bytes()
    reports_before = len(_audit_rows(path))

    # Simulate the SIGKILL window: v11 objects are committed, `user_version` is still 10.
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version = 10")
    assert _user_version(path) == 10

    second = state_db.open_state_db(path)
    try:
        assert int(second.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        assert int(second.execute("SELECT COUNT(*) FROM providers").fetchone()[0]) == 0
    finally:
        second.close()
    assert path.with_name(path.name + ".v10.bak").read_bytes() == backup_bytes
    assert len(_audit_rows(path)) == reports_before, "re-entry must not write a second report"


# ---------------------------------------------------------------------------
# AC12 — no secret material is required or representable
# ---------------------------------------------------------------------------


def test_provider_tables_need_no_secret_material(tmp_path: Path) -> None:
    path = _fresh_database(tmp_path)
    for table in ("providers", "provider_models"):
        names = {column.casefold() for column in _columns(path, table)}
        assert not names & set(FORBIDDEN_SECRET_COLUMNS), table
    # A row is insertable with a reference-shaped value and no token-shaped value anywhere.
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO providers VALUES ('acme','Acme','openai_chat','https://x/v1',"
            "'provider.acme.api_key',1.0,1.0)"
        )
        conn.execute(
            "INSERT INTO provider_models VALUES ('acme','gpt-4o',NULL,128000,8192,"
            "'[\"text\"]',NULL,1.0)"
        )
        assert conn.execute("SELECT COUNT(*) FROM provider_models").fetchone()[0] == 1


# ---------------------------------------------------------------------------
# AC7 — constraints and the delete cascade are real
# ---------------------------------------------------------------------------


def test_provider_models_are_constrained_and_cascade(tmp_path: Path) -> None:
    path = _fresh_database(tmp_path)
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO providers VALUES ('acme','Acme','openai_chat','https://x/v1',"
            "'provider.acme.api_key',1.0,1.0)"
        )
        conn.execute(
            "INSERT INTO provider_models VALUES ('acme','m1',NULL,1000,100,'[\"text\"]',NULL,1.0)"
        )
        with pytest.raises(sqlite3.IntegrityError):
            # Duplicate composite key: a model id is unique inside one provider.
            conn.execute(
                "INSERT INTO provider_models VALUES ('acme','m1',NULL,1,1,'[\"text\"]',NULL,1.0)"
            )
        with pytest.raises(sqlite3.IntegrityError):
            # A model cannot exist without its provider (FK).
            conn.execute(
                "INSERT INTO provider_models VALUES ('nope','m1',NULL,1,1,'[\"text\"]',NULL,1.0)"
            )
        # A second provider may offer the same model id (the key is the pair, not the id).
        conn.execute(
            "INSERT INTO providers VALUES ('other','Other','openai_chat','https://y/v1',"
            "'provider.other.api_key',1.0,1.0)"
        )
        conn.execute(
            "INSERT INTO provider_models VALUES ('other','m1',NULL,1,1,'[\"text\"]',NULL,1.0)"
        )
        conn.commit()
        conn.execute("DELETE FROM providers WHERE provider_id = 'acme'")
        rows = [
            tuple(row) for row in conn.execute("SELECT provider_id, model_id FROM provider_models")
        ]
    assert rows == [("other", "m1")], "deleting a provider must cascade its models"


def test_newer_schema_is_refused_and_left_untouched(tmp_path: Path) -> None:
    path = _fresh_database(tmp_path)
    with sqlite3.connect(path) as conn:
        conn.execute(f"PRAGMA user_version = {state_db.SCHEMA_VERSION + 1}")
    before = path.read_bytes()
    with pytest.raises(state_db.SchemaTooNewError):
        state_db.open_state_db(path)
    assert path.read_bytes() == before
