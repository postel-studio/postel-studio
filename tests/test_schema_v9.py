"""D02 · schema v9: repo/worktree/workstream/submission/review tables and the v8 → v9 migration.

Every test below uses a **real SQLite file** under `tmp_path`; nothing is mocked. One test per
acceptance criterion in `docs/design/issues/D02-repo-schema.md` §3; the table/index/column names
asserted here are copied from doc 18 (the contract) and intentionally **not** imported from
`db._V9_TABLES` — a test that mirrors the implementation constant cannot tell whether either still
matches the design.

The v8 fixture is built by running the **shipped migration code** (`_MIGRATIONS[:8]`), including
D01's function step, against a raw connection. That is the closest thing to "the database the v8
kernel shipped" that a test can have: it is the same sequence of statements every D01 installation
ran. Rows are seeded afterwards (a genuine v8 user database has data), then `user_version` is
stamped to 8 before `open_state_db` sees the file.

Why the doc-19 state constraints are asserted with `pytest.raises(sqlite3.IntegrityError)` on
`conn.execute` without committing: a refused write leaves the statement failed and the transaction
clean, so the next assertion starts from the same known rows (same technique as the v8 tests).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from postel_studio.diagnostics import FAIL, check_db
from postel_studio.storage import db as state_db

# Contract (doc 18 §2.1 / §2.3 / §3.2 / §4). Hard-coded on purpose: see the module docstring.
V9_TABLES = (
    "worktrees",
    "workstreams",
    "submissions",
    "review_rounds",
    "review_comments",
    "review_decisions",
)
V9_INDICES = (
    "worktrees_repo_bot",
    "worktrees_lease_run",
    "worktrees_active_lease_per_bot",
    "workstreams_repo_branch",
    "submissions_repo_state_updated",
    "submissions_active_per_workstream",
    "submissions_legacy_candidate",
    "review_rounds_submission_round",
    "review_comments_round",
    "review_decisions_round",
)
V9_REPOS_COLUMNS = (
    "remote_kind",
    "remote_owner",
    "remote_name",
    "remote_id",
    "default_remote_branch",
    "review_policy",
    "protected_paths_json",
    "updated_at",
)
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
V7_TABLES = ("repos", "bots", "tasks", "worktree_leases", "candidates")
V8_AUDIT_ID = "schema.migrate.v8"
V9_AUDIT_ID = "schema.migrate.v9"
V10_AUDIT_ID = "schema.migrate.v10"
V11_AUDIT_ID = "schema.migrate.v11"
V12_AUDIT_ID = "schema.migrate.v12"
#: V09 (issue #127): the workspace/worktree split. The v9 report keeps describing what v9 wrote;
#: this constant is what the *current* kernel appends on top.
V13_AUDIT_ID = "schema.migrate.v13"
V14_AUDIT_ID = "schema.migrate.v14"  # U21a (issue #145)
V14_AUDIT_ID = "schema.migrate.v14"  # U21a (issue #145)
#: The one v9 index V09 replaces (it forbade a second checkout per `(repo, bot)`). The v9 report
#: still lists it — history says what v9 wrote — but a current database does not have it.
V13_REPLACED_INDICES = {"worktrees_repo_bot": ("worktrees_repo_branch", "worktrees_path")}

REPO_ID = "deadbeefcafe"
BOT_ID = f"{REPO_ID}/builder"
THREAD_ID = "thread-v8"
RUN_ID = "run-v8"

# doc 18 §2.3 + the shipped M3 `REVIEW_STATES` (ruling D6 in the spec): the copy must cover both.
CANDIDATE_STATE_MAP = {
    "local_only": "open",
    "pushed": "open",
    "pr_open": "in_review",
    "approved": "accepted",
    "rejected": "rejected",
}
UNMAPPED_CANDIDATE_STATE = "legacy_weird"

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
# v10（D03）起 `bots` 是全局身份表（`repo_id`→`origin_repo_id`、`agent_kind`→`provider`）。
# 升级前的转储用 `_V7_SELECTS["bots"]`；升级后的转储/比较用这份 v10 形状的读法。
_CURRENT_BOT_SELECT = (
    "SELECT bot_id, origin_repo_id, name, permission, provider, created_at"
    " FROM bots ORDER BY bot_id"
)
# Same table list, v10 reader for `bots`: for dumps taken **after** the upgrade.
_CURRENT_SELECTS = {**_V7_SELECTS, "bots": _CURRENT_BOT_SELECT}

# The v8 runtime rows this slice must not disturb. `audit_log` is excluded on purpose: a v9
# database legitimately gains one migration report (that is asserted separately, by id).
_V8_SELECTS = {
    "threads": (
        "SELECT thread_id, kind, bot_id, group_id, repo_id, title, created_at, updated_at,"
        " last_message_at FROM threads ORDER BY thread_id"
    ),
    "messages": (
        "SELECT message_id, thread_id, seq, role, author_kind, bot_id, body, content_json,"
        " created_at FROM messages ORDER BY message_id"
    ),
    "runs": (
        "SELECT run_id, thread_id, bot_id, state, origin, provider, model, parent_run_id,"
        " checkpoint_json, error_code, created_at, started_at, finished_at"
        " FROM runs ORDER BY run_id"
    ),
    "events": (
        "SELECT event_id, thread_id, seq, run_id, type, payload_json, created_at"
        " FROM events ORDER BY event_id"
    ),
}


# ---------------------------------------------------------------------------
# Small read helpers against a database *file* (used before/after an open)
# ---------------------------------------------------------------------------


def _user_version(path: Path) -> int:
    with sqlite3.connect(path) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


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


def _index_sql(conn: sqlite3.Connection, name: str) -> str:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?", (name,)
    ).fetchone()
    assert row is not None and row[0] is not None, f"index {name} does not exist"
    return str(row[0])


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def _dump(path: Path, selects: dict[str, str]) -> dict[str, list[tuple[object, ...]]]:
    with sqlite3.connect(path) as conn:
        return {table: [tuple(row) for row in conn.execute(sql)] for table, sql in selects.items()}


def _schema_signature(path: Path) -> list[tuple[object, ...]]:
    """`sqlite_master` in a deterministic order: the whole schema, not just table names."""
    with sqlite3.connect(path) as conn:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
            )
        ]


# ---------------------------------------------------------------------------
# The v8 fixture: replay the shipped migrations, then seed a real v8 user database
# ---------------------------------------------------------------------------


def _seed_v7_rows(conn: sqlite3.Connection, repo_path: Path) -> None:
    """Historical M3 data: one repo, one bot, one task per candidate, a lease, candidates.

    Six candidates cover every mapped state plus one value the migration has never seen, so the
    copy mapping is exercised on the same fixture every test uses.
    """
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
    for index, (state, _target) in enumerate(CANDIDATE_STATE_MAP.items(), start=1):
        candidate_id = f"cand-{index}"
        task_id = f"task-{index}"
        conn.execute(
            "INSERT INTO tasks (task_id, bot_id, trigger, trigger_key, prompt, base_ref, state,"
            " candidate_id, error_code, created_at, started_at, ended_at)"
            " VALUES (?, ?, 'manual', ?, 'review this', 'main', 'succeeded', ?, NULL,"
            " 3.5, 4.0, 5.0)",
            (task_id, BOT_ID, f"key-{index}", candidate_id),
        )
        conn.execute(
            "INSERT INTO candidates (candidate_id, task_id, branch, base_sha, head_sha,"
            " files_changed, insertions, deletions, review_state, remote, target, created_at,"
            " reject_reason) VALUES (?, ?, ?, ?, ?, 3, 10, 2, ?, NULL, NULL, 5.5, NULL)",
            (
                candidate_id,
                task_id,
                f"bot/builder/{candidate_id}",
                "a" * 40,
                "b" * 40,
                state,
            ),
        )
    # One value outside both doc 18 §2.3 and the shipped REVIEW_STATES: must become `abandoned`
    # *and* be recorded in the report (never silently dropped).
    conn.execute(
        "INSERT INTO tasks (task_id, bot_id, trigger, trigger_key, prompt, base_ref, state,"
        " candidate_id, error_code, created_at, started_at, ended_at)"
        " VALUES ('task-weird', ?, 'manual', 'key-weird', 'review this', 'main', 'succeeded',"
        " 'cand-weird', NULL, 3.5, 4.0, 5.0)",
        (BOT_ID,),
    )
    conn.execute(
        "INSERT INTO candidates (candidate_id, task_id, branch, base_sha, head_sha,"
        " files_changed, insertions, deletions, review_state, remote, target, created_at,"
        " reject_reason) VALUES ('cand-weird', 'task-weird', 'bot/builder/weird', ?, ?, 3, 10, 2,"
        " ?, NULL, NULL, 7.5, NULL)",
        ("a" * 40, "b" * 40, UNMAPPED_CANDIDATE_STATE),
    )
    conn.execute(
        "INSERT INTO worktree_leases (lease_id, bot_id, task_id, path, created_at, released_at)"
        " VALUES ('lease-v7', ?, 'task-1', ?, 4.0, 6.0)",
        (BOT_ID, str(repo_path) + "-wt"),
    )


def _seed_v8_rows(conn: sqlite3.Connection) -> None:
    """Rows written by D01's kernel: a bot thread, its message, a finished run and an event."""
    conn.execute(
        "INSERT INTO threads (thread_id, kind, bot_id, created_at, updated_at, last_message_at)"
        " VALUES (?, 'bot', ?, 10.0, 12.0, 11.0)",
        (THREAD_ID, BOT_ID),
    )
    conn.execute(
        "INSERT INTO messages (message_id, thread_id, seq, role, author_kind, body, created_at)"
        " VALUES ('message-v8', ?, 1, 'user', 'user', 'hi', 11.0)",
        (THREAD_ID,),
    )
    conn.execute(
        "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at, started_at,"
        " finished_at) VALUES (?, ?, ?, 'done', 'user', 11.0, 11.0, 12.0)",
        (RUN_ID, THREAD_ID, BOT_ID),
    )
    conn.execute(
        "INSERT INTO events (event_id, thread_id, seq, run_id, type, payload_json, created_at)"
        " VALUES ('event-v8', ?, 1, ?, 'run.done', '{}', 12.0)",
        (THREAD_ID, RUN_ID),
    )


def _build_v8_database(path: Path) -> None:
    """Create a genuine v8 database by replaying the shipped migrations (`_MIGRATIONS[:8]`)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        for index, migration in enumerate(state_db._MIGRATIONS[:8]):
            if isinstance(migration, str):
                conn.executescript(migration)
            else:  # v7's table rebuild and v8's table creation own their transactions
                migration(conn)
            # v1..v6 are SQL strings; v7 (index 6) and v8 (index 7) are function steps.
            assert isinstance(migration, str) == (index < 6), "v8 fixture drifted from db.py"
        conn.execute("PRAGMA user_version = 8")
        _seed_v7_rows(conn, path.parent / "repo")
        _seed_v8_rows(conn)
        conn.commit()
    finally:
        conn.close()
    # The fixture really is v8 with v8 data, or every test below would be testing nothing.
    assert _user_version(path) == 8
    assert set(V7_TABLES) <= _table_names(path)
    assert set(V8_TABLES) <= _table_names(path)
    with sqlite3.connect(path) as check:
        assert int(check.execute("SELECT COUNT(*) FROM candidates").fetchone()[0]) == 6


def _fresh_v9(tmp_path: Path) -> sqlite3.Connection:
    """A brand-new state.db opened (and therefore migrated) by the kernel's own entry point."""
    return state_db.open_state_db(tmp_path / "state.db")


def _exec(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> None:
    """Run one statement and commit: keeps each assertion's transaction boundary obvious."""
    conn.execute(sql, params)
    conn.commit()


# ---------------------------------------------------------------------------
# Parent rows the v9 tables need
# ---------------------------------------------------------------------------


def _seed_repo(
    conn: sqlite3.Connection, repo_id: str = REPO_ID, path: str = "/srv/repos/r"
) -> None:
    _exec(
        conn,
        "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
        " VALUES (?, ?, NULL, 'main', 1.0, NULL)",
        (repo_id, path),
    )


def _seed_bot(conn: sqlite3.Connection, repo_id: str = REPO_ID, bot_id: str = BOT_ID) -> None:
    _exec(
        conn,
        "INSERT INTO bots (bot_id, name, origin_repo_id, permission, created_at)"
        " VALUES (?, ?, ?, 'L1', 2.0)",
        (bot_id, bot_id.rsplit("/", 1)[-1], repo_id),
    )


def _seed_runtime(conn: sqlite3.Connection, bot_id: str = BOT_ID) -> None:
    """A bot thread with one terminal run: the parent a worktree lease needs."""
    _exec(
        conn,
        "INSERT INTO threads (thread_id, kind, bot_id, created_at, updated_at)"
        " VALUES ('thread-1', 'bot', ?, 10.0, 10.0)",
        (bot_id,),
    )
    _exec(
        conn,
        "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at)"
        " VALUES ('run-1', 'thread-1', ?, 'done', 'user', 10.0)",
        (bot_id,),
    )


def _insert_worktree(
    conn: sqlite3.Connection,
    worktree_id: str,
    *,
    repo_id: str = REPO_ID,
    bot_id: str = BOT_ID,
    state: str,
    lease_run_id: str | None = None,
    path: str | None = None,
) -> None:
    _exec(
        conn,
        "INSERT INTO worktrees (worktree_id, repo_id, bot_id, path, state, lease_run_id,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 10.0, 10.0)",
        (
            worktree_id,
            repo_id,
            bot_id,
            path or f"/srv/worktrees/{worktree_id}",
            state,
            lease_run_id,
        ),
    )


def _insert_workstream(
    conn: sqlite3.Connection,
    workstream_id: str,
    *,
    repo_id: str = REPO_ID,
    bot_id: str = BOT_ID,
    branch: str,
    state: str = "active",
) -> None:
    _exec(
        conn,
        "INSERT INTO workstreams (workstream_id, repo_id, bot_id, branch, base_sha, state,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 10.0, 10.0)",
        (workstream_id, repo_id, bot_id, branch, "a" * 40, state),
    )


def _insert_submission(
    conn: sqlite3.Connection,
    submission_id: str,
    *,
    workstream_id: str | None = None,
    state: str = "open",
    legacy_candidate_id: str | None = None,
    repo_id: str | None = REPO_ID,
    bot_id: str | None = BOT_ID,
) -> None:
    _exec(
        conn,
        "INSERT INTO submissions (submission_id, repo_id, workstream_id, bot_id, head_sha,"
        " base_sha, title, state, legacy_candidate_id, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, 't', ?, ?, 10.0, 10.0)",
        (
            submission_id,
            repo_id,
            workstream_id,
            bot_id,
            "b" * 40,
            "a" * 40,
            state,
            legacy_candidate_id,
        ),
    )


def _insert_round(
    conn: sqlite3.Connection, round_id: str, submission_id: str, round_no: int
) -> None:
    _exec(
        conn,
        "INSERT INTO review_rounds (round_id, submission_id, round_no, state, started_at)"
        " VALUES (?, ?, ?, 'running', 10.0)",
        (round_id, submission_id, round_no),
    )


# ---------------------------------------------------------------------------
# AC1 — a shipped v8 database upgrades and keeps every row
# ---------------------------------------------------------------------------


def test_v8_database_upgrades_to_v9_and_keeps_every_row(tmp_path: Path) -> None:
    """AC1: the v8 fixture opens at v9; v7 and v8 rows are untouched, repos gains its columns."""
    path = tmp_path / "state.db"
    _build_v8_database(path)
    v7_before = _dump(path, _V7_SELECTS)
    v8_before = _dump(path, _V8_SELECTS)
    assert len(state_db._MIGRATIONS) == state_db.SCHEMA_VERSION
    assert state_db.SCHEMA_VERSION >= 9

    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
        tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master")}
        assert set(V9_TABLES) <= tables
        # Historical data read back through the **new** connection, not the fixture's.
        # `bots` is excluded from the generic loop: D03 (v10) rebuilt it into the global-identity
        # shape, so the row is compared through the v10 mapping (`origin_repo_id`/`provider`).
        for table, sql in _V7_SELECTS.items():
            if table == "bots":
                continue
            rows = [tuple(row) for row in conn.execute(sql)]
            assert rows == v7_before[table], f"{table} changed during the v9 migration"
        for table, sql in _V8_SELECTS.items():
            rows = [tuple(row) for row in conn.execute(sql)]
            assert rows == v8_before[table], f"v8 table {table} changed during the v9 migration"
        # No bot row is lost and the v10 mapping preserves identity/permission/created_at and the
        # old repo binding (the fixture bots all had `agent_kind IS NULL`, so provider is NULL too).
        assert [tuple(row) for row in conn.execute(_CURRENT_BOT_SELECT)] == v7_before["bots"]
        # doc 18 §2.1: historical repos get the defaults, not NULLs, for the NOT NULL columns.
        assert set(V9_REPOS_COLUMNS) <= _columns(conn, "repos")
        repos = [
            tuple(row)
            for row in conn.execute(
                "SELECT remote_kind, remote_owner, remote_name, remote_id,"
                " default_remote_branch, review_policy, protected_paths_json, updated_at"
                " FROM repos"
            )
        ]
        assert repos == [("local", None, None, None, None, "auto", "[]", None)]
        # doc 18 §1.2/§2.3: `candidates` is frozen history — same rows as before the upgrade.
        assert [
            tuple(row)
            for row in conn.execute(
                "SELECT candidate_id, review_state FROM candidates ORDER BY candidate_id"
            )
        ] == [(cid, state) for cid, state in _expected_candidates()]
        # The v8 and v9 migration reports survive next to the new v10 one.
        reports = [
            str(row[0]) for row in conn.execute("SELECT audit_id FROM audit_log ORDER BY audit_id")
        ]
        # String order: "schema.migrate.v10" < "schema.migrate.v8" < "schema.migrate.v9".
        assert reports == [
            V10_AUDIT_ID,
            V11_AUDIT_ID,
            V12_AUDIT_ID,
            V13_AUDIT_ID,
            V14_AUDIT_ID,
            V8_AUDIT_ID,
            V9_AUDIT_ID,
        ]
    finally:
        conn.close()
    # On disk, not in memory: the migration committed.
    assert _user_version(path) == state_db.SCHEMA_VERSION


def _expected_candidates() -> list[tuple[str, str]]:
    rows = [(f"cand-{index}", state) for index, state in enumerate(CANDIDATE_STATE_MAP, start=1)]
    rows.append(("cand-weird", UNMAPPED_CANDIDATE_STATE))
    return sorted(rows)


# ---------------------------------------------------------------------------
# AC2 — fresh install creates v9 directly
# ---------------------------------------------------------------------------


def test_fresh_database_is_created_at_v9_with_all_repo_tables(tmp_path: Path) -> None:
    """AC2: a brand-new install is v9 at once: six tables, ten indices, eight columns, no backup."""
    path = tmp_path / "state.db"
    assert not path.exists()

    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
        tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master")}
        assert set(V9_TABLES) <= tables
        assert "candidates" in tables, "the frozen history table still exists"
        indices = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master")}
        # V09 replaced `worktrees_repo_bot` with git's two facts; everything else v9 wrote is here.
        assert set(V9_INDICES) - set(V13_REPLACED_INDICES) <= indices
        assert set(V9_REPOS_COLUMNS) <= _columns(conn, "repos")
        # The v9 report is the second one (v8 reported first) and says "nothing to back up".
        report = conn.execute(
            "SELECT actor, action, subject, payload_json FROM audit_log WHERE audit_id = ?",
            (V9_AUDIT_ID,),
        ).fetchall()
        assert len(report) == 1
        actor, action, subject, payload_json = report[0]
        assert (actor, action, subject) == ("migration", "schema.migrate", "v8->v9")
        payload = json.loads(str(payload_json))
        assert payload["backup"] is None, "a database with no user rows needs no backup"
        assert payload["from_version"] == 8 and payload["to_version"] == 9
        assert sorted(payload["tables"]) == sorted(V9_TABLES)
        assert sorted(payload["indices"]) == sorted(V9_INDICES)
        assert sorted(payload["repos_columns"]) == sorted(V9_REPOS_COLUMNS)
        assert payload["candidates"] == {"copied": 0, "by_state": {}, "unmapped": []}
        assert int(conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]) == 0
    finally:
        conn.close()

    assert _user_version(path) == state_db.SCHEMA_VERSION
    assert list(tmp_path.glob("*.bak")) == [], "fresh install must not leave a backup"


# ---------------------------------------------------------------------------
# AC3 — reopening is a no-op
# ---------------------------------------------------------------------------


def test_reopening_a_v9_database_is_a_no_op(tmp_path: Path) -> None:
    """AC3: opening an already-v9 database does not re-run anything or change the schema."""
    path = tmp_path / "state.db"
    _build_v8_database(path)
    with state_db.RepoStore(path):
        pass
    schema_before = _schema_signature(path)
    v7_before = _dump(path, _CURRENT_SELECTS)
    conn = state_db.open_state_db(path)
    try:
        audit_before = [
            tuple(row)
            for row in conn.execute(
                "SELECT audit_id, payload_json FROM audit_log ORDER BY audit_id"
            )
        ]
        submissions_before = int(conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0])
    finally:
        conn.close()
    assert audit_before and [row[0] for row in audit_before] == [
        V10_AUDIT_ID,
        V11_AUDIT_ID,
        V12_AUDIT_ID,
        V13_AUDIT_ID,
        V14_AUDIT_ID,
        V8_AUDIT_ID,
        V9_AUDIT_ID,
    ]

    conn = state_db.open_state_db(path)  # second open = the "restart" case
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        audit_after = [
            tuple(row)
            for row in conn.execute(
                "SELECT audit_id, payload_json FROM audit_log ORDER BY audit_id"
            )
        ]
        submissions_after = int(conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0])
    finally:
        conn.close()
    assert audit_after == audit_before, "reopening must not write a second migration report"
    assert submissions_after == submissions_before, "reopening must not copy the candidates again"
    assert _schema_signature(path) == schema_before
    assert _dump(path, _CURRENT_SELECTS) == v7_before


# ---------------------------------------------------------------------------
# AC4 — a failed v9 step rolls back and propagates
# ---------------------------------------------------------------------------


def test_failed_v9_step_leaves_the_v8_database_unchanged(tmp_path: Path) -> None:
    """AC4: a v9 step that cannot finish aborts atomically; the kernel must not boot on it.

    The failure is real: the v8 database already contains a hand-made `worktrees` table, so the
    first v9 table DDL raises. What is asserted is the *state after* the failure — version 8, no
    partial v9 table or `repos` column, every v7/v8 row intact, `.v8.bak` already on disk — and
    that a repaired database still upgrades.
    """
    path = tmp_path / "state.db"
    _build_v8_database(path)
    v7_before = _dump(path, _V7_SELECTS)
    v8_before = _dump(path, _V8_SELECTS)
    with sqlite3.connect(path) as raw:
        raw.execute("CREATE TABLE worktrees (worktree_id TEXT PRIMARY KEY)")  # the conflict
        raw.execute("PRAGMA user_version = 8")

    error: sqlite3.DatabaseError | None = None
    opened: sqlite3.Connection | None = None
    try:
        opened = state_db.open_state_db(path)
    except sqlite3.DatabaseError as exc:
        error = exc
    try:
        assert error is not None, (
            "a failing v9 step must raise; swallowing it would mark a half-migrated database"
            " as migrated"
        )
        assert opened is None
        assert _user_version(path) == 8
        tables = _table_names(path)
        assert "worktrees" in tables  # the pre-existing object, untouched
        assert {
            "workstreams",
            "submissions",
            "review_rounds",
            "review_comments",
            "review_decisions",
        }.isdisjoint(tables), f"v9 DDL leaked past the rollback: {sorted(tables)}"
        assert _dump(path, _V7_SELECTS) == v7_before, "the failed migration changed v7 data"
        assert _dump(path, _V8_SELECTS) == v8_before, "the failed migration changed v8 data"
        with sqlite3.connect(path) as raw:
            repo_columns = {str(row[1]) for row in raw.execute("PRAGMA table_info(repos)")}
        assert set(V9_REPOS_COLUMNS).isdisjoint(repo_columns), (
            "ALTER TABLE repos must roll back with the rest of the step"
        )
        backup = tmp_path / "state.db.v8.bak"
        assert backup.exists(), "the backup must be written before the risky DDL"
        assert _user_version(backup) == 8
    finally:
        if opened is not None:
            opened.close()

    # Repair (drop the conflicting table) and retry: the aborted attempt left a usable database.
    with sqlite3.connect(path) as raw:
        raw.execute("DROP TABLE worktrees")
    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        reports = int(
            conn.execute(
                "SELECT COUNT(*) FROM audit_log WHERE audit_id = ?", (V9_AUDIT_ID,)
            ).fetchone()[0]
        )
        assert reports == 1
        assert int(conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]) == 6
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC5 — crash point between the DDL commit and the version write
# ---------------------------------------------------------------------------


def test_crash_between_v9_commit_and_version_write_is_reentrant(tmp_path: Path) -> None:
    """AC5: objects committed but `user_version=8` (SIGKILL window) re-opens cleanly.

    The v9 step is re-entered with all of its objects already present. It must detect the
    postcondition and return instead of failing on "table worktrees already exists", and it must
    not copy the candidates a second time (which the `legacy_candidate_id` unique index would
    refuse) or overwrite the pristine `.v8.bak`.
    """
    path = tmp_path / "state.db"
    _build_v8_database(path)
    conn = state_db.open_state_db(path)
    try:
        submissions_before = int(conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0])
    finally:
        conn.close()
    backup = tmp_path / "state.db.v8.bak"
    pristine = backup.read_bytes()
    with sqlite3.connect(path) as raw:
        raw.execute("PRAGMA user_version = 8")  # simulate: DDL committed, version not written

    try:
        reopened = state_db.open_state_db(path)
    except sqlite3.DatabaseError as exc:  # pragma: no cover - only a non-reentrant step gets here
        pytest.fail(f"the v9 step is not re-entrant (re-open after the crash point failed): {exc}")
    try:
        assert int(reopened.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        reports = reopened.execute(
            "SELECT COUNT(*) FROM audit_log WHERE audit_id = ?", (V9_AUDIT_ID,)
        ).fetchone()[0]
        assert int(reports) == 1
        assert int(reopened.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]) == (
            submissions_before
        )
        tables = {str(row[0]) for row in reopened.execute("SELECT name FROM sqlite_master")}
        assert set(V9_TABLES) <= tables
    finally:
        reopened.close()
    assert backup.read_bytes() == pristine, "a re-run overwrote the pristine v8 backup"


# ---------------------------------------------------------------------------
# AC6 — the backup is a genuine, checksummed v8 database
# ---------------------------------------------------------------------------


def test_upgrade_leaves_a_restorable_v8_backup_with_a_checksum_report(tmp_path: Path) -> None:
    """AC6: `<state.db>.v8.bak` is a real v8 database with the pre-upgrade rows, 0600.

    No down-migration exists (D01 D9), so the only honest rollback is restoring this file;
    therefore it is opened and compared row by row, not just checked for existence.
    """
    path = tmp_path / "state.db"
    _build_v8_database(path)
    v7_before = _dump(path, _V7_SELECTS)
    v8_before = _dump(path, _V8_SELECTS)

    conn = state_db.open_state_db(path)
    try:
        payload_json = conn.execute(
            "SELECT payload_json FROM audit_log WHERE audit_id = ?", (V9_AUDIT_ID,)
        ).fetchone()[0]
    finally:
        conn.close()
    payload = json.loads(str(payload_json))
    backup_info = payload["backup"]
    assert isinstance(backup_info, dict)

    backup = tmp_path / str(backup_info["path"])
    assert backup.name == "state.db.v8.bak"
    assert backup.exists()
    assert backup.stat().st_mode & 0o777 == 0o600, oct(backup.stat().st_mode & 0o777)
    # Reported checksum/size are the real ones (a report nobody can verify is decoration).
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    assert backup_info["sha256"] == digest
    assert backup_info["size"] == backup.stat().st_size
    # And the file is restorable: it opens as v8 with exactly the pre-upgrade rows.
    assert _user_version(backup) == 8
    assert set(V7_TABLES) <= _table_names(backup)
    assert _dump(backup, _V7_SELECTS) == v7_before
    assert _dump(backup, _V8_SELECTS) == v8_before
    # The candidate copy runs *after* the backup: the backup still has the un-migrated history and
    # no `submissions` table at all, which is what makes it a genuine v8 restore point.
    assert "submissions" not in _table_names(backup)


# ---------------------------------------------------------------------------
# AC7 — worktree state machine + leases
# ---------------------------------------------------------------------------


def test_worktree_states_and_leases_are_constrained(tmp_path: Path) -> None:
    """AC7: doc 19 §1's worktree lifecycle is enforced where a database can enforce it."""
    conn = _fresh_v9(tmp_path)
    try:
        other_repo = "feedfacecafe"
        other_bot = f"{REPO_ID}/reviewer"
        # Bot names are globally unique since D03, so the third fixture bot needs its own name.
        third_bot = f"{other_repo}/reviewer-other"
        _seed_repo(conn)
        _seed_repo(conn, other_repo, "/srv/repos/r2")
        _seed_bot(conn)
        _seed_bot(conn, REPO_ID, other_bot)
        _seed_bot(conn, other_repo, third_bot)
        _seed_runtime(conn)
        # Every (repo, bot) pair is used at most once; the Bot's run holds the one lease.
        _insert_worktree(conn, "wt-leased", bot_id=BOT_ID, state="leased", lease_run_id="run-1")
        _insert_worktree(conn, "wt-ready", bot_id=other_bot, state="ready")
        _insert_worktree(conn, "wt-other-repo", repo_id=other_repo, bot_id=third_bot, state="ready")
        # Unknown state.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO worktrees (worktree_id, repo_id, bot_id, path, state,"
                " created_at, updated_at) VALUES ('wt-bad', ?, ?, '/w', 'busy', 1.0, 1.0)",
                (other_repo, BOT_ID),
            )
        conn.rollback()
        # "leased" without its run is not a legal state ("a run holds the lease").
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO worktrees (worktree_id, repo_id, bot_id, path, state,"
                " created_at, updated_at) VALUES ('wt-bare-lease', ?, ?, '/w', 'leased', 1.0, 1.0)",
                (other_repo, other_bot),
            )
        conn.rollback()
        # ... and a released/ready worktree must not keep a lease (release clears it).
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE worktrees SET state = 'ready' WHERE worktree_id = 'wt-leased'")
        conn.rollback()
        # A second leased worktree for one Bot (even in another repo) violates "one active lease".
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO worktrees (worktree_id, repo_id, bot_id, path, state, lease_run_id,"
                " created_at, updated_at)"
                " VALUES ('wt-second-lease', ?, ?, '/w2', 'leased', ?, 1.0, 1.0)",
                (other_repo, BOT_ID, "run-1"),
            )
        conn.rollback()
        # V09 (issue #127 D6): a second worktree for one (repo, bot) is **legal** now — a Bot may
        # own N checkouts. What git still forbids is one branch checked out twice and one checkout
        # at two paths, so those two inserts are the refusals.
        conn.execute(
            "INSERT INTO worktrees (worktree_id, repo_id, bot_id, path, branch, state,"
            " created_at, updated_at) VALUES ('wt-dup', ?, ?, '/w-dup', 'bot/builder/ws-2',"
            " 'ready', 1.0, 1.0)",
            (REPO_ID, BOT_ID),
        )
        with pytest.raises(sqlite3.IntegrityError):  # the same branch, checked out twice
            conn.execute(
                "INSERT INTO worktrees (worktree_id, repo_id, bot_id, path, branch, state,"
                " created_at, updated_at) VALUES ('wt-dup-branch', ?, ?, '/w-dup-2',"
                " 'bot/builder/ws-2', 'ready', 1.0, 1.0)",
                (REPO_ID, BOT_ID),
            )
        with pytest.raises(sqlite3.IntegrityError):  # one checkout, two paths
            conn.execute(
                "INSERT INTO worktrees (worktree_id, repo_id, bot_id, path, branch, state,"
                " created_at, updated_at) VALUES ('wt-dup-path', ?, ?, '/w-dup',"
                " 'bot/builder/ws-3', 'ready', 1.0, 1.0)",
                (REPO_ID, BOT_ID),
            )
        conn.rollback()
        # Releasing means clearing the lease atomically; the row is then reusable as `ready`.
        _exec(
            conn,
            "UPDATE worktrees SET state = 'ready', lease_run_id = NULL"
            " WHERE worktree_id = 'wt-leased'",
        )
        assert (
            conn.execute(
                "SELECT state, lease_run_id FROM worktrees WHERE worktree_id = 'wt-leased'"
            ).fetchone()[0]
            == "ready"
        )
        # A worktree needs real parents.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO worktrees (worktree_id, repo_id, bot_id, path, state,"
                " created_at, updated_at) VALUES ('wt-orphan', 'no-such-repo', ?, '/w', 'ready',"
                " 1.0, 1.0)",
                (third_bot,),
            )
        conn.rollback()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC8 — workstream states + branch allocation
# ---------------------------------------------------------------------------


def test_workstream_branch_collision_is_refused(tmp_path: Path) -> None:
    """AC8: doc 19 §2 — a `bot/<slug>/<ulid>` branch is allocated once per repo."""
    conn = _fresh_v9(tmp_path)
    try:
        _seed_repo(conn)
        _seed_bot(conn)
        _seed_repo(conn, "feedfacecafe", "/srv/repos/r2")
        _insert_workstream(conn, "ws-1", branch="bot/builder/01abc")
        # A branch is unique per repo even when the previous workstream is no longer active:
        # abandoned/merged workstreams keep their branch (doc 19 §2).
        for state in ("active", "abandoned", "merged"):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO workstreams (workstream_id, repo_id, bot_id, branch, base_sha,"
                    " state, created_at, updated_at)"
                    " VALUES (?, ?, ?, 'bot/builder/01abc', ?, ?, 1.0, 1.0)",
                    (f"ws-dup-{state}", REPO_ID, BOT_ID, "a" * 40, state),
                )
            conn.rollback()
        # The same branch name in another repo is a different branch.
        _insert_workstream(
            conn, "ws-other-repo", repo_id="feedfacecafe", branch="bot/builder/01abc"
        )
        # Unknown state.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO workstreams (workstream_id, repo_id, bot_id, branch, base_sha,"
                " state, created_at, updated_at)"
                " VALUES ('ws-bad', ?, ?, 'bot/builder/02def', ?, 'paused', 1.0, 1.0)",
                (REPO_ID, BOT_ID, "a" * 40),
            )
        conn.rollback()
        # Rebases are "onto the recorded base": a workstream without a base is not representable.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO workstreams (workstream_id, repo_id, bot_id, branch, base_sha,"
                " state, created_at, updated_at)"
                " VALUES ('ws-no-base', ?, ?, 'bot/builder/03ghi', NULL, 'active', 1.0, 1.0)",
                (REPO_ID, BOT_ID),
            )
        conn.rollback()
        _exec(conn, "UPDATE workstreams SET state = 'merged' WHERE workstream_id = 'ws-1'")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC9 — submission states, ff-only precondition data, one active submission per workstream
# ---------------------------------------------------------------------------


def test_submission_states_ff_only_data_and_active_uniqueness(tmp_path: Path) -> None:
    """AC9: doc 19 §3's submission machine + the ff-only precondition data are enforced."""
    conn = _fresh_v9(tmp_path)
    try:
        _seed_repo(conn)
        _seed_bot(conn)
        _insert_workstream(conn, "ws-1", branch="bot/builder/01abc")
        _insert_workstream(conn, "ws-2", branch="bot/builder/02def")
        _insert_submission(conn, "sub-1", workstream_id="ws-1")
        # One active submission per workstream, in every active state.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO submissions (submission_id, repo_id, workstream_id, bot_id, head_sha,"
                " base_sha, title, state, created_at, updated_at)"
                " VALUES ('sub-2', ?, 'ws-1', ?, ?, ?, 't', 'open', 1.0, 1.0)",
                (REPO_ID, BOT_ID, "b" * 40, "a" * 40),
            )
        conn.rollback()
        _exec(
            conn, "UPDATE submissions SET state = 'changes_requested' WHERE submission_id = 'sub-1'"
        )
        for state in ("open", "in_review", "changes_requested"):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO submissions (submission_id, repo_id, workstream_id, bot_id,"
                    " head_sha, base_sha, title, state, created_at, updated_at)"
                    " VALUES (?, ?, 'ws-1', ?, ?, ?, 't', ?, 1.0, 1.0)",
                    (f"sub-{state}", REPO_ID, BOT_ID, "b" * 40, "a" * 40, state),
                )
            conn.rollback()
        # A settled submission frees the workstream for the next one.
        _exec(conn, "UPDATE submissions SET state = 'accepted' WHERE submission_id = 'sub-1'")
        _insert_submission(conn, "sub-after-accept", workstream_id="ws-1")
        # Unknown state.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO submissions (submission_id, repo_id, workstream_id, bot_id, head_sha,"
                " base_sha, title, state, created_at, updated_at)"
                " VALUES ('sub-bad', ?, 'ws-2', ?, ?, ?, 't', 'draft', 1.0, 1.0)",
                (REPO_ID, BOT_ID, "b" * 40, "a" * 40),
            )
        conn.rollback()
        # ff-only precondition data: without both hashes `git merge --ff-only` cannot be proven.
        for column in ("head_sha", "base_sha"):
            values = {"head_sha": "'" + "b" * 40 + "'", "base_sha": "'" + "a" * 40 + "'"}
            values[column] = "NULL"
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO submissions (submission_id, repo_id, workstream_id, bot_id,"
                    " head_sha, base_sha, title, state, created_at, updated_at)"
                    f" VALUES ('sub-no-{column}', ?, 'ws-2', ?, {values['head_sha']},"
                    f" {values['base_sha']}, 't', 'open', 1.0, 1.0)",
                    (REPO_ID, BOT_ID),
                )
            conn.rollback()
        # Migrated candidates predate workstreams: NULL workstream_id rows are exempt from the
        # one-active rule (SQLite NULL-distinct), and the one-to-one legacy guard holds.
        _insert_submission(conn, "legacy:a", workstream_id=None, legacy_candidate_id="cand-a")
        _insert_submission(
            conn,
            "legacy:b",
            workstream_id=None,
            legacy_candidate_id="cand-b",
            state="changes_requested",
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO submissions (submission_id, repo_id, workstream_id, bot_id, head_sha,"
                " base_sha, title, state, legacy_candidate_id, created_at, updated_at)"
                " VALUES ('legacy:dup', ?, NULL, ?, ?, ?, 't', 'open', 'cand-a', 1.0, 1.0)",
                (REPO_ID, BOT_ID, "b" * 40, "a" * 40),
            )
        conn.rollback()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC10 — review rounds, comments and decisions
# ---------------------------------------------------------------------------


def test_review_round_ordering_and_decisions_are_constrained(tmp_path: Path) -> None:
    """AC10: doc 19 §3's round machine (1-based, one row per round) and required fields."""
    conn = _fresh_v9(tmp_path)
    try:
        _seed_repo(conn)
        _seed_bot(conn)
        _insert_submission(conn, "sub-1")
        _insert_round(conn, "round-1", "sub-1", 1)
        _insert_round(conn, "round-2", "sub-1", 2)
        # Round 0 / negative rounds are not part of the machine ("round 1 starts on submit").
        for round_no in (0, -1):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO review_rounds (round_id, submission_id, round_no, state,"
                    " started_at) VALUES (?, 'sub-1', ?, 'running', 1.0)",
                    (f"round-{round_no}", round_no),
                )
            conn.rollback()
        # A round number is allocated once per submission.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO review_rounds (round_id, submission_id, round_no, state, started_at)"
                " VALUES ('round-dup', 'sub-1', 1, 'running', 1.0)"
            )
        conn.rollback()
        # A round needs its submission; comments/decisions need their round.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO review_rounds (round_id, submission_id, round_no, state, started_at)"
                " VALUES ('round-orphan', 'no-such-submission', 1, 'running', 1.0)"
            )
        conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO review_comments (comment_id, round_id, body, author_kind, created_at)"
                " VALUES ('comment-orphan', 'no-such-round', 'x', 'bot', 1.0)"
            )
        conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO review_decisions (decision_id, round_id, decision, decided_by,"
                " created_at) VALUES ('decision-orphan', 'no-such-round', 'accept', 'human', 1.0)"
            )
        conn.rollback()
        # Required fields: a comment without a body, a decision without decision/decided_by.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO review_comments (comment_id, round_id, body, author_kind, created_at)"
                " VALUES ('comment-empty', 'round-1', NULL, 'bot', 1.0)"
            )
        conn.rollback()
        for decision, decided_by in ((None, "human"), ("accept", None)):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO review_decisions (decision_id, round_id, decision, decided_by,"
                    " created_at) VALUES (?, 'round-1', ?, ?, 1.0)",
                    (f"decision-{decision}-{decided_by}", decision, decided_by),
                )
            conn.rollback()
        # The legal rows land.
        _exec(
            conn,
            "INSERT INTO review_comments (comment_id, round_id, path, line, body, author_kind,"
            " severity, created_at) VALUES ('comment-1', 'round-1', 'src/x.py', 12, 'nit',"
            " 'bot', 'info', 10.0)",
        )
        _exec(
            conn,
            "INSERT INTO review_decisions (decision_id, round_id, decision, body, decided_by,"
            " created_at) VALUES ('decision-1', 'round-1', 'changes_requested', 'see comment',"
            " 'reviewer-bot', 10.0)",
        )
        _exec(
            conn,
            "UPDATE review_rounds SET state = 'decided', decision = 'changes_requested',"
            " finished_at = 10.0 WHERE round_id = 'round-1'",
        )
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC11 — repos §2.1 remote / review-policy columns
# ---------------------------------------------------------------------------


def test_repos_remote_columns_get_defaults_and_enums(tmp_path: Path) -> None:
    """AC11: doc 18 §2.1's pair spellings are CHECKed; historical rows get the defaults."""
    conn = _fresh_v9(tmp_path)
    try:
        _seed_repo(conn, "aaaaaaaaaaaa", "/srv/repos/defaults")
        row = conn.execute(
            "SELECT remote_kind, review_policy, protected_paths_json, updated_at FROM repos"
        ).fetchone()
        assert tuple(row) == ("local", "auto", "[]", None)
        # The closed vocabularies are real, and a full remote row is representable.
        _exec(
            conn,
            "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash,"
            " remote_kind, remote_owner, remote_name, remote_id, default_remote_branch,"
            " review_policy, protected_paths_json, updated_at)"
            " VALUES ('bbbbbbbbbbbb', '/srv/repos/remote', 'https://github.com/o/r.git', 'main',"
            " 1.0, NULL, 'github', 'o', 'r', '12345', 'main', 'manual', '[\"LICENSE\"]', 2.0)",
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO repos (repo_id, path, added_at, remote_kind)"
                " VALUES ('cccccccccccc', '/srv/repos/bad-kind', 1.0, 'svn')"
            )
        conn.rollback()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO repos (repo_id, path, added_at, review_policy)"
                " VALUES ('dddddddddddd', '/srv/repos/bad-policy', 1.0, 'robot')"
            )
        conn.rollback()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC12 — candidates → submissions copy (doc 18 §2.3, ruling D6)
# ---------------------------------------------------------------------------


def test_candidates_are_copied_into_submissions_with_mapped_states(tmp_path: Path) -> None:
    """AC12: every historical candidate becomes exactly one submission with a mapped state."""
    path = tmp_path / "state.db"
    _build_v8_database(path)
    candidates_before = _dump(path, {"candidates": _V7_SELECTS["candidates"]})["candidates"]

    conn = state_db.open_state_db(path)
    try:
        rows = [
            tuple(row)
            for row in conn.execute(
                "SELECT submission_id, repo_id, workstream_id, bot_id, head_sha, base_sha, title,"
                " body, state, legacy_candidate_id, created_at, updated_at"
                " FROM submissions ORDER BY legacy_candidate_id"
            )
        ]
        assert len(rows) == 6
        by_candidate = {str(row[9]): row for row in rows}
        assert set(by_candidate) == {
            f"cand-{index}" for index in range(1, len(CANDIDATE_STATE_MAP) + 1)
        } | {"cand-weird"}
        for index, (candidate_state, target_state) in enumerate(CANDIDATE_STATE_MAP.items(), 1):
            row = by_candidate[f"cand-{index}"]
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
                legacy_candidate_id,
                created_at,
                updated_at,
            ) = row
            assert submission_id == f"legacy:cand-{index}"
            assert repo_id == REPO_ID
            assert bot_id == BOT_ID
            assert workstream_id is None, "no workstream existed in M3"
            assert head_sha == "b" * 40 and base_sha == "a" * 40
            assert title == f"bot/builder/cand-{index}", title
            assert body is None
            assert state == target_state, (
                f"{candidate_state!r} must map to {target_state!r}, got {state!r}"
            )
            assert legacy_candidate_id == f"cand-{index}"
            assert created_at == 5.5 and updated_at == created_at
        weird = by_candidate["cand-weird"]
        assert weird[8] == "abandoned", (
            "an unmapped state must never look like an active submission"
        )
        assert weird[9] == "cand-weird"
        # The history table is untouched (frozen, doc 18 §1.2) — the original state is still there.
        assert [tuple(row) for row in conn.execute(_V7_SELECTS["candidates"])] == candidates_before
        # The report names the unmapped value (auditable, not silently swallowed).
        payload = json.loads(
            str(
                conn.execute(
                    "SELECT payload_json FROM audit_log WHERE audit_id = ?", (V9_AUDIT_ID,)
                ).fetchone()[0]
            )
        )
        assert payload["candidates"]["copied"] == 6
        assert payload["candidates"]["by_state"] == {
            state: count
            for state, count in {
                "local_only": 1,
                "pushed": 1,
                "pr_open": 1,
                "approved": 1,
                "rejected": 1,
                UNMAPPED_CANDIDATE_STATE: 1,
            }.items()
        }
        assert payload["candidates"]["unmapped"] == [UNMAPPED_CANDIDATE_STATE]
        # One-to-one survives after the migration: a second submission for the same legacy
        # candidate is refused by the partial unique index.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO submissions (submission_id, repo_id, bot_id, head_sha, base_sha,"
                " title, state, legacy_candidate_id, created_at, updated_at)"
                " VALUES ('legacy:dup', ?, ?, ?, ?, 't', 'open', 'cand-1', 1.0, 1.0)",
                (REPO_ID, BOT_ID, "b" * 40, "a" * 40),
            )
        conn.rollback()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC13 — indices exist and are used
# ---------------------------------------------------------------------------


def test_repo_domain_indices_exist_and_are_used(tmp_path: Path) -> None:
    """AC13: doc 18 §4's access paths are real indices, and the planner actually picks them."""
    conn = _fresh_v9(tmp_path)
    try:
        indices_now = _index_names(tmp_path / "state.db")
        assert set(V9_INDICES) - set(V13_REPLACED_INDICES) <= indices_now
        # V09's successors: git's two facts, both unique (D6).
        assert {"worktrees_repo_branch", "worktrees_path"} <= indices_now
        assert "worktrees_repo_bot" not in indices_now
        # The partial/unique *definitions* are contract, not just the names.
        for name in (
            "worktrees_repo_branch",
            "worktrees_path",
            "workstreams_repo_branch",
            "review_rounds_submission_round",
        ):
            assert _index_sql(conn, name).startswith("CREATE UNIQUE INDEX"), name
        assert "WHERE state = 'leased'" in _index_sql(conn, "worktrees_active_lease_per_bot")
        assert "WHERE state IN ('open', 'in_review', 'changes_requested')" in _index_sql(
            conn, "submissions_active_per_workstream"
        )
        assert "WHERE legacy_candidate_id IS NOT NULL" in _index_sql(
            conn, "submissions_legacy_candidate"
        )
        # The documented access paths use those indices (a declared index nobody uses is a lie).
        plans = {
            "worktrees_repo_branch": (
                "SELECT * FROM worktrees WHERE repo_id = ? AND branch = ?",
                (REPO_ID, "bot/builder/ws-2"),
            ),
            "worktrees_lease_run": (
                "SELECT * FROM worktrees WHERE lease_run_id = ?",
                (RUN_ID,),
            ),
            "workstreams_repo_branch": (
                "SELECT * FROM workstreams WHERE repo_id = ? AND branch = ?",
                (REPO_ID, "bot/builder/01abc"),
            ),
            "submissions_repo_state_updated": (
                "SELECT * FROM submissions WHERE repo_id = ? AND state = ?"
                " ORDER BY updated_at DESC",
                (REPO_ID, "open"),
            ),
            "review_rounds_submission_round": (
                "SELECT * FROM review_rounds WHERE submission_id = ? ORDER BY round_no DESC",
                ("sub-1",),
            ),
            "review_comments_round": (
                "SELECT * FROM review_comments WHERE round_id = ?",
                ("round-1",),
            ),
            "review_decisions_round": (
                "SELECT * FROM review_decisions WHERE round_id = ?",
                ("round-1",),
            ),
        }
        for index_name, (sql, params) in plans.items():
            explained = conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
            detail = " | ".join(str(row[3]) for row in explained)
            assert index_name in detail, f"{index_name} not used by the planner: {detail}"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC14 — a newer schema is refused, not migrated downwards
# ---------------------------------------------------------------------------


def test_newer_schema_is_refused_by_doctor_and_left_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC14: `diagnostics.check_db` reports fail for `user_version > SCHEMA_VERSION`."""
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
