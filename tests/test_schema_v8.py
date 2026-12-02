"""D01 · schema v8: conversation/runtime tables and the real v7 → v8 migration.

Every test below uses a **real SQLite file** under `tmp_path`; nothing is mocked. One test per
acceptance criterion in `docs/design/issues/D01-schema-v8.md` §7; the table/index/column names
asserted here are copied from doc 18 (the contract) and intentionally **not** imported from
`db._V8_TABLES` — a test that mirrors the implementation constant cannot tell whether either
still matches the design.

The v7 fixture is built by running the **shipped historical migration code** (`_MIGRATIONS[:7]`)
against a raw connection, including the v7 table rebuild. That is the closest thing to "a real
user's database" that a test can have: it is the same sequence of statements that created every
M3 installation.

**Version pins (D02, schema v9).** D02 appended `_MIGRATIONS[8]` and moved `SCHEMA_VERSION` to 9,
so a database opened here now lands at v9. This file is the **v8 step's** proof, so the pins were
relaxed the way D01 relaxed `tests/test_bot_charter.py`'s v6 pin: "the old database reaches the
*current* version" (`== state_db.SCHEMA_VERSION`, `>= 8`), never "the current version is 8". The
v8 contract objects (twelve tables, seven indices, `tasks.thread_id`) and the v7 fixture stay
exact, and the migration report is now selected **by `audit_id`** instead of assuming a single
row — a v9 database legitimately carries one report per migration step.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from postel_studio.diagnostics import FAIL, check_db
from postel_studio.storage import db as state_db

# Contract (doc 18 §3.1 / §4). Hard-coded on purpose: see the module docstring.
V8_TABLES = (
    "bot_folders",
    "chat_groups",
    "chat_group_members",
    "threads",
    "messages",
    "runs",
    "events",
    "approvals",
    "tool_calls",
    "sessions",
    "usage",
    "audit_log",
)
V8_INDICES = (
    "threads_kind_last_message",
    "messages_thread_seq",
    "events_thread_seq",
    "events_run",
    "runs_state",
    "runs_active_per_bot",
    "tool_calls_run_call",
)
V7_TABLES = ("repos", "bots", "tasks", "worktree_leases", "candidates")
# The v8 migration report row (D01 D8). A v9 database also carries the v9 report, so tests that
# want "the v8 report" must say so by id instead of taking whichever row comes first.
V8_AUDIT_ID = "schema.migrate.v8"

REPO_ID = "deadbeefcafe"
BOT_ID = f"{REPO_ID}/builder"
TASK_ID = "task-v7"
CANDIDATE_ID = "cand-v7"

# v10（D03）起 `bots` 是全局身份表：`repo_id`→`origin_repo_id`、`agent_kind`→`provider`。
# 升级前（v7/v8 库）用 `_V7_SELECTS["bots"]` 读老形状；升级后读新形状，再按 D03 的映射比较。
_CURRENT_BOT_SELECT = (
    "SELECT bot_id, origin_repo_id, name, permission, provider, created_at"
    " FROM bots ORDER BY bot_id"
)

# Explicit column lists: an assertion must not silently grow when a later slice adds a column.
_V7_SELECTS = {
    "repos": (
        "SELECT repo_id, path, origin_url, default_branch, added_at, origin_hash"
        " FROM repos ORDER BY repo_id"
    ),
    "bots": (
        "SELECT bot_id, repo_id, name, permission, agent_kind, created_at FROM bots ORDER BY bot_id"
    ),
    "tasks": (
        "SELECT task_id, bot_id, trigger, trigger_key, prompt, base_ref, state, candidate_id,"
        " error_code, created_at, started_at, ended_at FROM tasks ORDER BY task_id"
    ),
    "worktree_leases": (
        "SELECT lease_id, bot_id, task_id, path, created_at, released_at"
        " FROM worktree_leases ORDER BY lease_id"
    ),
    "candidates": (
        "SELECT candidate_id, task_id, branch, base_sha, head_sha, files_changed, insertions,"
        " deletions, review_state, remote, target, created_at, reject_reason"
        " FROM candidates ORDER BY candidate_id"
    ),
}
# The same table list, with the v10 `bots` reader: used when comparing two **post-upgrade** dumps
# (the v7 reader would fail on the rebuilt table).
_CURRENT_SELECTS = {**_V7_SELECTS, "bots": _CURRENT_BOT_SELECT}


def _table_names(path: Path) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }


def _index_names(path: Path) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
            )
        }


def _user_version(path: Path) -> int:
    with sqlite3.connect(path) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _dump(path: Path, selects: dict[str, str] | None = None) -> dict[str, list[tuple[object, ...]]]:
    """The rows of one table version, per table, with explicit columns.

    Defaults to the v7 column lists (`_V7_SELECTS`); a post-upgrade dump must pass
    `_CURRENT_SELECTS` because v10 rebuilt `bots` into the global-identity shape.
    """
    chosen = _V7_SELECTS if selects is None else selects
    with sqlite3.connect(path) as conn:
        return {table: [tuple(row) for row in conn.execute(sql)] for table, sql in chosen.items()}


def _schema_signature(path: Path) -> list[tuple[object, ...]]:
    """`sqlite_master` in a deterministic order: the whole schema, not just table names."""
    with sqlite3.connect(path) as conn:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
            )
        ]


def _seed_v7_rows(conn: sqlite3.Connection, repo_path: Path) -> None:
    """Historical M3 data: one repo, one bot, one finished task, its lease and its candidate."""
    conn.execute(
        "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (REPO_ID, str(repo_path), "https://git.example.invalid/o/r.git", "main", 1.5, None),
    )
    conn.execute(
        "INSERT INTO bots (bot_id, repo_id, name, permission, agent_kind, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (BOT_ID, REPO_ID, "builder", "L2", None, 2.5),
    )
    conn.execute(
        "INSERT INTO tasks (task_id, bot_id, trigger, trigger_key, prompt, base_ref, state,"
        " candidate_id, error_code, created_at, started_at, ended_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            TASK_ID,
            BOT_ID,
            "manual",
            "key-1",
            "review this",
            "main",
            "succeeded",
            CANDIDATE_ID,
            None,
            3.5,
            4.0,
            5.0,
        ),
    )
    conn.execute(
        "INSERT INTO worktree_leases (lease_id, bot_id, task_id, path, created_at, released_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        ("lease-v7", BOT_ID, TASK_ID, str(repo_path) + "-wt", 4.0, 6.0),
    )
    conn.execute(
        "INSERT INTO candidates (candidate_id, task_id, branch, base_sha, head_sha,"
        " files_changed, insertions, deletions, review_state, remote, target, created_at,"
        " reject_reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            CANDIDATE_ID,
            TASK_ID,
            "bot/builder/abcd1234",
            "a" * 40,
            "b" * 40,
            3,
            10,
            2,
            "approved",
            None,
            None,
            5.5,
            None,
        ),
    )


def _build_v7_database(path: Path) -> None:
    """Create a genuine v7 database by replaying the shipped v7 migrations (`_MIGRATIONS[:7]`)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        for index, migration in enumerate(state_db._MIGRATIONS[:7]):
            if isinstance(migration, str):
                conn.executescript(migration)
            else:  # the v7 rebuild is a function step and owns its transaction
                migration(conn)
            assert isinstance(migration, str) == (index < 6), "v7 fixture drifted from db.py"
        conn.execute("PRAGMA user_version = 7")
        _seed_v7_rows(conn, path.parent / "repo")
        conn.commit()
    finally:
        conn.close()
    # The fixture really is v7, or every test below would be testing nothing.
    assert _user_version(path) == 7
    assert set(_table_names(path)) == set(V7_TABLES)


def _fresh_current(tmp_path: Path) -> sqlite3.Connection:
    """A brand-new state.db opened (and therefore migrated) by the kernel's own entry point.

    Since D02 that means schema v9: this file keeps proving the v8 objects exist there too.
    """
    return state_db.open_state_db(tmp_path / "state.db")


def _exec(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> None:
    """Run one statement and commit: keeps each assertion's transaction boundary obvious."""
    conn.execute(sql, params)
    conn.commit()


def _seed_repo_and_bot(conn: sqlite3.Connection) -> None:
    """The minimum parent rows a runtime row needs (threads/runs/sessions reference bots)."""
    _exec(
        conn,
        "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (REPO_ID, "/srv/repos/r", None, "main", 1.0, None),
    )
    _exec(
        conn,
        "INSERT INTO bots (bot_id, name, origin_repo_id, permission, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (BOT_ID, "builder", REPO_ID, "L1", 2.0),
    )


def _insert_thread(
    conn: sqlite3.Connection,
    thread_id: str,
    *,
    kind: str,
    bot_id: str | None = None,
    group_id: str | None = None,
    repo_id: str | None = None,
) -> None:
    _exec(
        conn,
        "INSERT INTO threads (thread_id, kind, bot_id, group_id, repo_id, created_at,"
        " updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (thread_id, kind, bot_id, group_id, repo_id, 10.0, 10.0),
    )


# ---------------------------------------------------------------------------
# AC1 — a shipped v7 database upgrades and keeps every row
# ---------------------------------------------------------------------------


def test_v7_database_upgrades_to_v8_and_keeps_every_row(tmp_path: Path) -> None:
    """AC1: the v7 fixture opens at the current version; repos/tasks/leases/candidates survive.

    Since D03 the version is v10 and `bots` is the **global identity** table (doc 18 §2.2), so the
    bot row is compared through the v10 shape mapping (`origin_repo_id`/`provider`) instead of the
    v7 columns. Everything D01 added — the twelve v8 tables, `tasks.thread_id`, the v8 report —
    is still asserted exactly.
    """
    path = tmp_path / "state.db"
    _build_v7_database(path)
    before = _dump(path)
    # The v8 step exists and the table of steps stays aligned with SCHEMA_VERSION. Since D01 Q2's
    # ruling every later slice appends a step (D02=v9, D03=v10); this test only guards v8 objects.
    assert len(state_db._MIGRATIONS) == state_db.SCHEMA_VERSION
    assert state_db.SCHEMA_VERSION >= 8

    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) >= 8
        assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
        tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master")}
        assert set(V8_TABLES) <= tables
        # The historical data is read back through the **new** connection, not the fixture's.
        # `bots` is excluded from the generic loop: v10 rebuilt it into the global-identity shape
        # (D03), so the row is compared through the documented mapping below.
        for table, sql in _V7_SELECTS.items():
            if table == "bots":
                continue
            rows = [tuple(row) for row in conn.execute(sql)]
            assert rows == before[table], f"{table} changed during the v8 migration"
        # v12 (D09) appends exactly one column to the v10 shape: `role`.
        assert {str(row[1]) for row in conn.execute("PRAGMA table_info(bots)")} == {
            "bot_id",
            "name",
            "folder_id",
            "origin_repo_id",
            "color",
            "avatar_seed",
            "provider",
            "model",
            "permission",
            "approval_mode",
            "deleted_at",
            "created_at",
            "role",
        }
        # v7 bot row → v10 global identity: same id/name/permission/created_at, repo binding becomes
        # the legacy `origin_repo_id` hint, and the v7 `agent_kind` (NULL in this fixture) folds
        # into `provider` (doc 18 §2.2, D03 D4).
        assert [tuple(row) for row in conn.execute(_CURRENT_BOT_SELECT)] == before["bots"]
        assert {str(row[1]) for row in conn.execute("PRAGMA table_info(tasks)")} >= {
            "task_id",
            "bot_id",
            "thread_id",
        }
        rows = conn.execute("SELECT task_id, thread_id FROM tasks").fetchall()
        assert [tuple(row) for row in rows] == [(TASK_ID, None)], (
            "tasks.thread_id must be NULL for historical dispatches (no invented conversation)"
        )
    finally:
        conn.close()
    # On disk, not in memory: the migration committed.
    assert _user_version(path) == state_db.SCHEMA_VERSION


# ---------------------------------------------------------------------------
# AC2 — fresh install creates v8 directly
# ---------------------------------------------------------------------------


def test_fresh_database_is_created_at_v8_with_all_runtime_tables(tmp_path: Path) -> None:
    """AC2: a brand-new install is v8 at once — twelve tables, seven indices, no backup file."""
    path = tmp_path / "state.db"
    assert not path.exists()

    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
        tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master")}
        assert set(V8_TABLES) <= tables
        indices = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master")}
        assert set(V8_INDICES) <= indices
        report = conn.execute(
            "SELECT actor, action, subject, payload_json FROM audit_log WHERE audit_id = ?",
            (V8_AUDIT_ID,),
        ).fetchall()
        assert len(report) == 1
        actor, action, subject, payload_json = report[0]
        assert (actor, action, subject) == ("migration", "schema.migrate", "v7->v8")
        payload = json.loads(str(payload_json))
        assert payload["backup"] is None, "a database with no user rows needs no backup"
        assert payload["from_version"] == 7 and payload["to_version"] == 8
        assert sorted(payload["tables"]) == sorted(V8_TABLES)
    finally:
        conn.close()

    assert _user_version(path) == state_db.SCHEMA_VERSION
    assert not (tmp_path / "state.db.v7.bak").exists(), "fresh install must not leave a backup"
    assert list(tmp_path.glob("*.bak")) == []


# ---------------------------------------------------------------------------
# AC3 — reopening is a no-op
# ---------------------------------------------------------------------------


def test_reopening_a_v8_database_is_a_no_op(tmp_path: Path) -> None:
    """AC3: opening an already-v8 database does not re-run anything or change the schema."""
    path = tmp_path / "state.db"
    _build_v7_database(path)
    with state_db.RepoStore(path):
        pass
    schema_before = _schema_signature(path)
    rows_before = _dump(path, _CURRENT_SELECTS)
    conn = state_db.open_state_db(path)
    try:
        audit_before = [
            tuple(row)
            for row in conn.execute(
                "SELECT audit_id, payload_json FROM audit_log ORDER BY audit_id"
            )
        ]
    finally:
        conn.close()
    assert any(row[0] == V8_AUDIT_ID for row in audit_before), "the v8 step must report itself"

    conn = state_db.open_state_db(path)  # second open = the "restart" case
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        audit_after = [
            tuple(row)
            for row in conn.execute(
                "SELECT audit_id, payload_json FROM audit_log ORDER BY audit_id"
            )
        ]
    finally:
        conn.close()
    assert audit_after == audit_before, "reopening must not write a second migration report"
    assert _schema_signature(path) == schema_before
    assert _dump(path, _CURRENT_SELECTS) == rows_before


# ---------------------------------------------------------------------------
# AC4 — a failed v8 step rolls back and propagates
# ---------------------------------------------------------------------------


def test_failed_v8_step_leaves_the_v7_database_unchanged(tmp_path: Path) -> None:
    """AC4: a v8 step that cannot finish aborts atomically; the kernel must not boot on it.

    The failure is real, not mocked: the v7 database already contains a hand-made `threads`
    table, so the first v8 DDL statement raises. What is asserted is the *state after* the
    failure: version 7, no partial v8 table, every v7 row intact — and then that a repaired
    database still migrates, so the abort did not poison it.

    Why this also guards `migrate()`: the generic "object already exists → advance the version"
    recovery is only valid for SQL-string steps. If it swallowed this function step's error and
    wrote `user_version = 8`, the assertion below would see a half-migrated database marked done.
    """
    path = tmp_path / "state.db"
    _build_v7_database(path)
    before = _dump(path)
    with sqlite3.connect(path) as raw:
        raw.execute("CREATE TABLE threads (thread_id TEXT PRIMARY KEY)")  # the conflict
        raw.execute("PRAGMA user_version = 7")

    error: sqlite3.DatabaseError | None = None
    opened: sqlite3.Connection | None = None
    try:
        opened = state_db.open_state_db(path)
    except sqlite3.DatabaseError as exc:
        error = exc
    try:
        assert error is not None, (
            "a failing v8 step must raise; swallowing it would mark a half-migrated database"
            " as migrated"
        )
        assert opened is None
        assert _user_version(path) == 7
        tables = _table_names(path)
        assert "threads" in tables  # the pre-existing object, untouched
        assert {"bot_folders", "messages", "runs", "audit_log"}.isdisjoint(tables), (
            f"v8 DDL leaked past the rollback: {sorted(tables)}"
        )
        assert _dump(path) == before, "the failed migration changed v7 data"
        backup = tmp_path / "state.db.v7.bak"
        assert backup.exists(), "the backup must be written before the risky DDL"
        assert _user_version(backup) == 7
    finally:
        if opened is not None:
            opened.close()

    # Repair (drop the conflicting table) and retry: the aborted attempt left a usable database.
    with sqlite3.connect(path) as raw:
        raw.execute("DROP TABLE threads")
    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        reports = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE audit_id = ?", (V8_AUDIT_ID,)
        ).fetchone()[0]
        assert int(reports) == 1
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC5 — crash point between the DDL commit and the version write
# ---------------------------------------------------------------------------


def test_crash_between_v8_commit_and_version_write_is_reentrant(tmp_path: Path) -> None:
    """AC5: objects committed but `user_version=7` (SIGKILL window) re-opens cleanly.

    The v8 step is re-entered with all of its objects already present. It must detect the
    postcondition and return instead of failing on "table bot_folders already exists"; the
    version then advances to 8. The backup (D7) must not be rewritten with the migrated
    database — it is the one pristine v7 restore point.
    """
    path = tmp_path / "state.db"
    _build_v7_database(path)
    conn = state_db.open_state_db(path)
    conn.close()
    backup = tmp_path / "state.db.v7.bak"
    pristine = backup.read_bytes()
    with sqlite3.connect(path) as raw:
        raw.execute("PRAGMA user_version = 7")  # simulate: DDL committed, version not written

    try:
        reopened = state_db.open_state_db(path)
    except sqlite3.DatabaseError as exc:  # pragma: no cover - only a non-reentrant step gets here
        pytest.fail(f"the v8 step is not re-entrant (re-open after the crash point failed): {exc}")
    try:
        assert int(reopened.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        reports = reopened.execute(
            "SELECT COUNT(*) FROM audit_log WHERE audit_id = ?", (V8_AUDIT_ID,)
        ).fetchone()[0]
        assert int(reports) == 1
        tables = {str(row[0]) for row in reopened.execute("SELECT name FROM sqlite_master")}
        assert set(V8_TABLES) <= tables
    finally:
        reopened.close()
    assert backup.read_bytes() == pristine, "a re-run overwrote the pristine v7 backup"


# ---------------------------------------------------------------------------
# AC6 — the backup is a genuine, checksummed v7 database
# ---------------------------------------------------------------------------


def test_upgrade_leaves_a_restorable_v7_backup_with_a_checksum_report(tmp_path: Path) -> None:
    """AC6: `<state.db>.v7.bak` is a real v7 database with the pre-migration rows, 0600.

    This is the "down" half of the acceptance: no down-migration exists (D9), so the only honest
    rollback is restoring this file. Therefore the file is opened and compared row by row, not
    just checked for existence.
    """
    path = tmp_path / "state.db"
    _build_v7_database(path)
    before = _dump(path)

    conn = state_db.open_state_db(path)
    try:
        payload_json = conn.execute(
            "SELECT payload_json FROM audit_log WHERE audit_id = ?", (V8_AUDIT_ID,)
        ).fetchone()[0]
    finally:
        conn.close()
    payload = json.loads(str(payload_json))
    backup_info = payload["backup"]
    assert isinstance(backup_info, dict)

    backup = tmp_path / str(backup_info["path"])
    assert backup.name == "state.db.v7.bak"
    assert backup.exists()
    assert backup.stat().st_mode & 0o777 == 0o600, oct(backup.stat().st_mode & 0o777)
    # Reported checksum/size are the real ones (a report nobody can verify is decoration).
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    assert backup_info["sha256"] == digest
    assert backup_info["size"] == backup.stat().st_size
    # And the file is restorable: it opens as v7 with exactly the pre-migration rows.
    assert _user_version(backup) == 7
    assert set(_table_names(backup)) == set(V7_TABLES)
    assert _dump(backup) == before


# ---------------------------------------------------------------------------
# AC7 — constraints (threads target, active run, sequences, foreign keys)
# ---------------------------------------------------------------------------


def test_thread_requires_exactly_one_target(tmp_path: Path) -> None:
    """AC7: doc 18's two thread constraints are enforced by the database, not only by code."""
    conn = _fresh_current(tmp_path)
    try:
        _seed_repo_and_bot(conn)
        _insert_thread(conn, "t-bot", kind="bot", bot_id=BOT_ID)  # valid target
        _exec(
            conn,
            "INSERT INTO chat_groups (chat_group_id, name, created_at, updated_at)"
            " VALUES ('g-1', 'main', 1.0, 1.0)",
        )
        _insert_thread(conn, "t-group", kind="group", group_id="g-1")
        _insert_thread(conn, "t-repo", kind="repo", repo_id=REPO_ID)
        # Zero targets.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO threads (thread_id, kind, created_at, updated_at)"
                " VALUES ('t-none', 'bot', 1.0, 1.0)"
            )
        conn.rollback()
        # Two targets.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO threads (thread_id, kind, bot_id, repo_id, created_at, updated_at)"
                " VALUES ('t-two', 'bot', ?, ?, 1.0, 1.0)",
                (BOT_ID, REPO_ID),
            )
        conn.rollback()
        # Unknown kind (doc 18: kind IN ('bot','group','repo')).
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO threads (thread_id, kind, bot_id, created_at, updated_at)"
                " VALUES ('t-kind', 'robot', ?, 1.0, 1.0)",
                (BOT_ID,),
            )
        conn.rollback()
    finally:
        conn.close()


def test_one_active_run_per_bot(tmp_path: Path) -> None:
    """AC7: the partial unique index keeps one active run per bot — and only in those states."""
    conn = _fresh_current(tmp_path)
    try:
        _seed_repo_and_bot(conn)
        _exec(
            conn,
            "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
            " VALUES ('feedfacecafe', '/srv/repos/r2', NULL, 'main', 1.0, NULL)",
        )
        _exec(
            conn,
            "INSERT INTO bots (bot_id, name, origin_repo_id, permission, created_at)"
            " VALUES ('feedfacecafe/other', 'other', 'feedfacecafe', 'L1', 2.0)",
        )
        _insert_thread(conn, "t-1", kind="bot", bot_id=BOT_ID)
        _insert_thread(conn, "t-2", kind="bot", bot_id="feedfacecafe/other")

        def insert_run(run_id: str, thread_id: str, bot_id: str, state: str) -> None:
            _exec(
                conn,
                "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at)"
                " VALUES (?, ?, ?, ?, 'user', 1.0)",
                (run_id, thread_id, bot_id, state),
            )

        insert_run("run-1", "t-1", BOT_ID, "running")
        for active in ("queued", "waiting_approval"):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at)"
                    " VALUES (?, 't-1', ?, ?, 'user', 1.0)",
                    (f"run-{active}", BOT_ID, active),
                )
            conn.rollback()
        # Another bot may run at the same time.
        insert_run("run-other", "t-2", "feedfacecafe/other", "running")
        # Terminal states free the slot.
        _exec(conn, "UPDATE runs SET state = 'done' WHERE run_id = 'run-1'")
        insert_run("run-3", "t-1", BOT_ID, "queued")
        # Unknown state is refused by the CHECK (the index matches exact strings, so a typo'd
        # state would silently escape it).
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at)"
                " VALUES ('run-typo', 't-1', ?, 'runningg', 'user', 1.0)",
                (BOT_ID,),
            )
        conn.rollback()
    finally:
        conn.close()


def test_message_and_event_sequences_and_tool_calls_are_unique(tmp_path: Path) -> None:
    """AC7: per-thread seq is unique for messages and events; tool calls are unique per run."""
    conn = _fresh_current(tmp_path)
    try:
        _seed_repo_and_bot(conn)
        _insert_thread(conn, "t-1", kind="bot", bot_id=BOT_ID)

        def insert_message(message_id: str, thread_id: str, seq: int) -> None:
            _exec(
                conn,
                "INSERT INTO messages (message_id, thread_id, seq, role, author_kind, body,"
                " created_at) VALUES (?, ?, ?, 'user', 'user', 'hi', 1.0)",
                (message_id, thread_id, seq),
            )

        insert_message("m-1", "t-1", 1)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO messages (message_id, thread_id, seq, role, author_kind, body,"
                " created_at) VALUES ('m-dup', 't-1', 1, 'user', 'user', 'hi', 1.0)"
            )
        conn.rollback()
        # The sequence is per thread, not global.
        _insert_thread(conn, "t-2", kind="bot", bot_id=BOT_ID)
        insert_message("m-other", "t-2", 1)
        # author_kind is a closed enum (doc 18).
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO messages (message_id, thread_id, seq, role, author_kind, body,"
                " created_at) VALUES ('m-bad', 't-1', 2, 'user', 'robot', 'hi', 1.0)"
            )
        conn.rollback()

        def insert_event(event_id: str, seq: int) -> None:
            _exec(
                conn,
                "INSERT INTO events (event_id, thread_id, seq, type, payload_json, created_at)"
                " VALUES (?, 't-1', ?, 'run.started', '{}', 1.0)",
                (event_id, seq),
            )

        insert_event("e-1", 1)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO events (event_id, thread_id, seq, type, payload_json, created_at)"
                " VALUES ('e-dup', 't-1', 1, 'run.started', '{}', 1.0)"
            )
        conn.rollback()

        _exec(
            conn,
            "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at)"
            " VALUES ('run-1', 't-1', ?, 'running', 'user', 1.0)",
            (BOT_ID,),
        )

        def insert_tool_call(tool_call_id: str, call_id: str) -> None:
            _exec(
                conn,
                "INSERT INTO tool_calls (tool_call_id, run_id, call_id, name, input_json, state)"
                " VALUES (?, 'run-1', ?, 'fs.read', '{}', 'running')",
                (tool_call_id, call_id),
            )

        insert_tool_call("tc-1", "call-1")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO tool_calls (tool_call_id, run_id, call_id, name, input_json, state)"
                " VALUES ('tc-dup', 'run-1', 'call-1', 'fs.read', '{}', 'running')"
            )
        conn.rollback()
    finally:
        conn.close()


def test_foreign_keys_are_enforced(tmp_path: Path) -> None:
    """AC7: children need their parents, and a referenced bot cannot be deleted (D4)."""
    conn = _fresh_current(tmp_path)
    try:
        assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
        _seed_repo_and_bot(conn)
        _insert_thread(conn, "t-1", kind="bot", bot_id=BOT_ID)
        _exec(
            conn,
            "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at)"
            " VALUES ('run-1', 't-1', ?, 'running', 'user', 1.0)",
            (BOT_ID,),
        )
        # A message needs a real thread.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO messages (message_id, thread_id, seq, role, author_kind, body,"
                " created_at) VALUES ('m-orphan', 'no-such-thread', 1, 'user', 'user', 'x', 1.0)"
            )
        conn.rollback()
        # An event cannot point at a run that does not exist.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO events (event_id, thread_id, seq, run_id, type, payload_json,"
                " created_at) VALUES ('e-orphan', 't-1', 1, 'no-such-run', 'run.done', '{}', 1.0)"
            )
        conn.rollback()
        # D4: the one-target CHECK means threads cannot be `ON DELETE SET NULL`, so a referenced
        # bot is protected by the database. Deleting it must fail, not silently orphan a thread.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM bots WHERE bot_id = ?", (BOT_ID,))
        conn.rollback()
        assert int(conn.execute("SELECT COUNT(*) FROM bots").fetchone()[0]) == 1
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC8 — a newer schema is refused, not migrated downwards
# ---------------------------------------------------------------------------


def test_newer_schema_is_refused_by_doctor_and_left_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC8: `diagnostics.check_db` reports fail for `user_version > SCHEMA_VERSION`.

    The literal used to be 9 ("one past v8"); since D02 v9 is the current version, so the probe is
    `SCHEMA_VERSION + 1` (= 10) — the downgrade refusal has to work for *any* newer schema.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("POSTEL_HOME", str(home))
    path = home / "state.db"
    conn = state_db.open_state_db(path)
    conn.close()
    newer = state_db.SCHEMA_VERSION + 1
    with sqlite3.connect(path) as raw:
        raw.execute(f"PRAGMA user_version = {newer}")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()

    check = check_db()
    assert check.status == FAIL
    assert f"v{newer}" in check.detail and f"v{state_db.SCHEMA_VERSION}" in check.detail, (
        check.detail
    )
    # Read-only promise: the kernel (and doctor) must not touch a newer database.
    assert _user_version(path) == newer
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
