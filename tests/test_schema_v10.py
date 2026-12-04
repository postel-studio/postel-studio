"""D03 · schema v10: global `bots` rebuild, tombstones, remote/identity tables (v9 → v10).

Every test below uses a **real SQLite file** under `tmp_path`; nothing is mocked. One test per
acceptance criterion in `docs/design/issues/D03-bots-remote-schema.md` §2; the table/index/column
names asserted here are copied from doc 18 §2.2/§3.3/§4 (the contract) and intentionally **not**
imported from `db._V10_*` — a test that mirrors the implementation constants cannot tell whether
either still matches the design.

The v9 fixture is built by running the **shipped migration code** (`_MIGRATIONS[:9]`), including
D01's and D02's function steps, against a raw connection, then seeding rows the way real M3/D01/D02
kernels wrote them (twelve Bot-referencing child tables are populated on purpose: the v10 rebuild
is only proven when every one of them survives). `user_version` is stamped to 9 before
`open_state_db` sees the file.

Why constraints are asserted with `pytest.raises(sqlite3.IntegrityError)` on `conn.execute`
without committing: a refused write leaves the statement failed and the transaction clean, so the
next assertion starts from the same known rows (same technique as the v8/v9 tests).

**D05 extension.** AC15's test (a newer schema is refused) now also proves the *kernel* side: since
D05, `open_state_db` raises `SchemaTooNewError` instead of opening a future database read-write.
`doctor`'s read-only diagnosis and the kernel's refusal are two different jobs and both are
asserted on the same byte-identical file.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path

import pytest

from postel_studio.diagnostics import FAIL, check_db
from postel_studio.domain.models import Bot
from postel_studio.storage import db as state_db

# Contract (doc 18 §2.2 / §3.3 / §4). Hard-coded on purpose: see the module docstring.
V10_BOTS_COLUMNS = (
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
)
V9_BOTS_LEGACY_COLUMNS = ("repo_id", "agent_kind")
V10_TABLES = ("remote_accounts", "remote_comment_refs")
V10_INDICES = (
    "bots_name_nocase",
    "bots_deleted_at",
    "bots_origin_repo",
    "remote_accounts_platform_login",
    "remote_comment_refs_account_comment",
    "remote_comment_refs_platform_comment",
    "remote_comment_refs_thread",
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
# Every table with a foreign key to `bots(bot_id)` at v9. The rebuild must not lose a row from any
# of them (D03 AC9); the pinned order is the contract list from the spec's D3.
BOT_CHILD_TABLES = (
    "tasks",
    "worktree_leases",
    "chat_group_members",
    "threads",
    "messages",
    "runs",
    "sessions",
    "worktrees",
    "workstreams",
    "submissions",
    "review_rounds",
    "review_comments",
)
V8_AUDIT_ID = "schema.migrate.v8"
V9_AUDIT_ID = "schema.migrate.v9"
V10_AUDIT_ID = "schema.migrate.v10"
V11_AUDIT_ID = "schema.migrate.v11"
V12_AUDIT_ID = "schema.migrate.v12"
V13_AUDIT_ID = "schema.migrate.v13"  # V09 (issue #127): appended on the same open
V14_AUDIT_ID = "schema.migrate.v14"  # U21a (issue #145): appended on the same open

REPO_ID = "deadbeefcafe"
BOT_ID = f"{REPO_ID}/builder"
THREAD_ID = "thread-v8"
RUN_ID = "run-v8"

# The fixture's duplicate-name shape (doc 18 §2.2: names are globally unique, case-insensitively).
# `r4/builder (2)` is created first and keeps the literal suffixed name, so the generated suffix for
# `r2/builder` has to skip it (D5's "generated suffixes never collide with pre-existing ones").
# Processing order is `(created_at, bot_id)`; the expected outcome is:
#   r4/builder (2)  created 1.0  -> "builder (2)"   (unchanged)
#   r1/builder      created 2.5  -> "builder"       (unchanged)
#   r2/builder      created 3.5  -> "builder (3)"   (literal "builder (2)" already taken)
#   r3/Builder      created 4.5  -> "Builder (4)"   (case-insensitive collisions)
EXPECTED_BOT_NAMES = {
    BOT_ID: "builder",
    "r2/builder": "builder (3)",
    "r3/Builder": "Builder (4)",
    "r4/builder (2)": "builder (2)",
}
EXPECTED_RENAMED = [
    {"bot_id": "r2/builder", "from": "builder", "to": "builder (3)"},
    {"bot_id": "r3/Builder", "from": "Builder", "to": "Builder (4)"},
]
EXPECTED_FOLDED = [{"bot_id": "r2/builder", "agent_kind": "opencode"}]

# Explicit column lists: an assertion must not silently grow when a later slice adds a column.
_BOT_CHILD_SELECTS = {
    "tasks": (
        "SELECT task_id, bot_id, trigger, trigger_key, prompt, base_ref, state, candidate_id,"
        " error_code, created_at, started_at, ended_at FROM tasks ORDER BY task_id"
    ),
    "worktree_leases": (
        "SELECT lease_id, bot_id, task_id, path, created_at, released_at"
        " FROM worktree_leases ORDER BY lease_id"
    ),
    "chat_group_members": (
        "SELECT chat_group_id, bot_id, position FROM chat_group_members"
        " ORDER BY chat_group_id, bot_id"
    ),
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
    "sessions": (
        "SELECT session_id, thread_id, bot_id, state, transcript_path, last_checkpoint_json,"
        " created_at, updated_at FROM sessions ORDER BY session_id"
    ),
    "worktrees": (
        "SELECT worktree_id, repo_id, bot_id, path, branch, base_sha, state, lease_run_id,"
        " created_at, updated_at FROM worktrees ORDER BY worktree_id"
    ),
    "workstreams": (
        "SELECT workstream_id, repo_id, bot_id, branch, base_sha, state, created_at, updated_at"
        " FROM workstreams ORDER BY workstream_id"
    ),
    "submissions": (
        "SELECT submission_id, repo_id, workstream_id, bot_id, head_sha, base_sha, title, body,"
        " state, legacy_candidate_id, created_at, updated_at FROM submissions"
        " ORDER BY submission_id"
    ),
    "review_rounds": (
        "SELECT round_id, submission_id, round_no, state, reviewer_bot_id, started_at,"
        " finished_at, decision FROM review_rounds ORDER BY round_id"
    ),
    "review_comments": (
        "SELECT comment_id, round_id, path, line, body, author_kind, bot_id, severity, created_at"
        " FROM review_comments ORDER BY comment_id"
    ),
}
# Tables that do not reference bots but must also survive the upgrade unchanged.
_OTHER_SELECTS = {
    "repos": (
        "SELECT repo_id, path, origin_url, default_branch, added_at, origin_hash, remote_kind,"
        " remote_owner, remote_name, remote_id, default_remote_branch, review_policy,"
        " protected_paths_json, updated_at FROM repos ORDER BY repo_id"
    ),
    "candidates": (
        "SELECT candidate_id, task_id, branch, base_sha, head_sha, files_changed, insertions,"
        " deletions, review_state, remote, target, created_at, reject_reason"
        " FROM candidates ORDER BY candidate_id"
    ),
    "events": (
        "SELECT event_id, thread_id, seq, run_id, type, payload_json, created_at"
        " FROM events ORDER BY event_id"
    ),
    "review_decisions": (
        "SELECT decision_id, round_id, decision, body, decided_by, created_at"
        " FROM review_decisions ORDER BY decision_id"
    ),
}
# The v9 `bots` shape, read before the upgrade.
_V9_BOT_SELECT = (
    "SELECT bot_id, repo_id, name, permission, agent_kind, created_at FROM bots ORDER BY bot_id"
)
# The v10 `bots` shape, read after the upgrade.
_V10_BOT_SELECT = (
    "SELECT bot_id, name, folder_id, origin_repo_id, color, avatar_seed, provider, model,"
    " permission, approval_mode, deleted_at, created_at FROM bots ORDER BY bot_id"
)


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


def _exec(conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()) -> None:
    """Run one statement and commit: keeps each assertion's transaction boundary obvious."""
    conn.execute(sql, params)
    conn.commit()


# ---------------------------------------------------------------------------
# The v9 fixture: replay the shipped migrations, then seed a real v9 user database
# ---------------------------------------------------------------------------


def _seed_bots(conn: sqlite3.Connection) -> None:
    """Four bots in four repos, with cross-repo duplicates and a case-only duplicate.

    This is the shape doc 18 §2.2's global unique name has to resolve deterministically (D5); the
    child rows below all hang off `r1/builder`.
    """
    bots = (
        (BOT_ID, REPO_ID, "builder", "L2", None, 2.5),
        ("r2/builder", "r2", "builder", "L1", "opencode", 3.5),
        ("r3/Builder", "r3", "Builder", "L1", None, 4.5),
        ("r4/builder (2)", "r4", "builder (2)", "L1", None, 1.0),
    )
    for bot_id, repo, name, permission, agent_kind, created_at in bots:
        conn.execute(
            "INSERT INTO bots (bot_id, repo_id, name, permission, agent_kind, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (bot_id, repo, name, permission, agent_kind, created_at),
        )


def _seed_repos(conn: sqlite3.Connection) -> None:
    """The four repo rows the fixture bots bind to (parents before children)."""
    for repo_id, path in (
        (REPO_ID, "/srv/repos/r1"),
        ("r2", "/srv/repos/r2"),
        ("r3", "/srv/repos/r3"),
        ("r4", "/srv/repos/r4"),
    ):
        conn.execute(
            "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
            " VALUES (?, ?, NULL, 'main', 1.0, NULL)",
            (repo_id, path),
        )


def _seed_children(conn: sqlite3.Connection) -> None:
    """One row in every Bot-referencing table, plus the frozen history and v9 repo domain."""
    # v7 children.
    conn.execute(
        "INSERT INTO tasks (task_id, bot_id, trigger, trigger_key, prompt, base_ref, state,"
        " candidate_id, error_code, created_at, started_at, ended_at)"
        " VALUES ('task-1', ?, 'manual', 'key-1', 'review this', 'main', 'succeeded',"
        " 'cand-1', NULL, 3.5, 4.0, 5.0)",
        (BOT_ID,),
    )
    conn.execute(
        "INSERT INTO candidates (candidate_id, task_id, branch, base_sha, head_sha,"
        " files_changed, insertions, deletions, review_state, remote, target, created_at,"
        " reject_reason) VALUES ('cand-1', 'task-1', 'bot/builder/cand-1', ?, ?, 3, 10, 2,"
        " 'pushed', NULL, NULL, 5.5, NULL)",
        ("a" * 40, "b" * 40),
    )
    conn.execute(
        "INSERT INTO worktree_leases (lease_id, bot_id, task_id, path, created_at, released_at)"
        " VALUES ('lease-1', ?, 'task-1', '/srv/worktrees/r1/builder', 4.0, 6.0)",
        (BOT_ID,),
    )
    # v8 children.
    conn.execute(
        "INSERT INTO chat_groups (chat_group_id, name, created_at, updated_at)"
        " VALUES ('group-1', 'g', 1.0, 1.0)"
    )
    conn.execute(
        "INSERT INTO chat_group_members (chat_group_id, bot_id) VALUES ('group-1', ?)", (BOT_ID,)
    )
    conn.execute(
        "INSERT INTO threads (thread_id, kind, bot_id, created_at, updated_at, last_message_at)"
        " VALUES (?, 'bot', ?, 10.0, 12.0, 11.0)",
        (THREAD_ID, BOT_ID),
    )
    conn.execute(
        "INSERT INTO messages (message_id, thread_id, seq, role, author_kind, bot_id, body,"
        " created_at) VALUES ('message-1', ?, 1, 'assistant', 'bot', ?, 'hi', 11.0)",
        (THREAD_ID, BOT_ID),
    )
    conn.execute(
        "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at, started_at,"
        " finished_at) VALUES (?, ?, ?, 'done', 'user', 11.0, 11.0, 12.0)",
        (RUN_ID, THREAD_ID, BOT_ID),
    )
    conn.execute(
        "INSERT INTO events (event_id, thread_id, seq, run_id, type, payload_json, created_at)"
        " VALUES ('event-1', ?, 1, ?, 'run.done', '{}', 12.0)",
        (THREAD_ID, RUN_ID),
    )
    conn.execute(
        "INSERT INTO sessions (session_id, thread_id, bot_id, state, created_at, updated_at)"
        " VALUES ('session-1', ?, ?, 'done', 10.0, 12.0)",
        (THREAD_ID, BOT_ID),
    )
    # v9 children.
    conn.execute(
        "INSERT INTO worktrees (worktree_id, repo_id, bot_id, path, state, created_at, updated_at)"
        " VALUES ('wt-1', ?, ?, '/srv/worktrees/r1/builder', 'ready', 10.0, 10.0)",
        (REPO_ID, BOT_ID),
    )
    conn.execute(
        "INSERT INTO workstreams (workstream_id, repo_id, bot_id, branch, base_sha, state,"
        " created_at, updated_at) VALUES ('ws-1', ?, ?, 'bot/builder/01abc', ?, 'active',"
        " 10.0, 10.0)",
        (REPO_ID, BOT_ID, "a" * 40),
    )
    conn.execute(
        "INSERT INTO submissions (submission_id, repo_id, workstream_id, bot_id, head_sha,"
        " base_sha, title, state, created_at, updated_at)"
        " VALUES ('sub-1', ?, 'ws-1', ?, ?, ?, 'title', 'open', 10.0, 10.0)",
        (REPO_ID, BOT_ID, "b" * 40, "a" * 40),
    )
    conn.execute(
        "INSERT INTO review_rounds (round_id, submission_id, round_no, state, reviewer_bot_id,"
        " started_at) VALUES ('round-1', 'sub-1', 1, 'running', ?, 10.0)",
        (BOT_ID,),
    )
    conn.execute(
        "INSERT INTO review_comments (comment_id, round_id, path, line, body, author_kind,"
        " bot_id, severity, created_at)"
        " VALUES ('comment-1', 'round-1', 'src/x.py', 12, 'nit', 'bot', ?, 'info', 10.0)",
        (BOT_ID,),
    )
    conn.execute(
        "INSERT INTO review_decisions (decision_id, round_id, decision, body, decided_by,"
        " created_at) VALUES ('decision-1', 'round-1', 'changes_requested', 'see comment',"
        " 'reviewer-bot', 10.0)"
    )


def _build_v9_database(path: Path) -> None:
    """Create a genuine v9 database by replaying the shipped migrations (`_MIGRATIONS[:9]`)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        # The real kernel opens `state.db` with FK enforcement on (db._connect); the fixture must
        # too, otherwise it can seed dangling rows that a *correct* migration would refuse.
        conn.execute("PRAGMA foreign_keys=ON")
        for index, migration in enumerate(state_db._MIGRATIONS[:9]):
            if isinstance(migration, str):
                conn.executescript(migration)
            else:  # v7/v8/v9 function steps own their transactions and are re-entrant
                migration(conn)
            # v1..v6 are SQL strings; v7 (index 6), v8 (7) and v9 (8) are function steps.
            assert isinstance(migration, str) == (index < 6), "v9 fixture drifted from db.py"
        conn.execute("PRAGMA user_version = 9")
        _seed_repos(conn)
        _seed_bots(conn)
        _seed_children(conn)
        conn.commit()
        assert [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")] == [], (
            "fixture bug: a genuine user database cannot start with dangling foreign keys"
        )
    finally:
        conn.close()
    # The fixture really is v9 with v9 data, or every test below would be testing nothing.
    assert _user_version(path) == 9
    assert set(V7_TABLES) <= _table_names(path)
    assert set(V8_TABLES) <= _table_names(path)
    assert "submissions" in _table_names(path)
    with sqlite3.connect(path) as check:
        assert V10_TABLES[0] not in {
            str(row[0]) for row in check.execute("SELECT name FROM sqlite_master")
        }, "the fixture must be v9, not v10"
        assert int(check.execute("SELECT COUNT(*) FROM bots").fetchone()[0]) == 4


def _fresh_v10(tmp_path: Path) -> sqlite3.Connection:
    """A brand-new state.db opened (and therefore migrated) by the kernel's own entry point."""
    return state_db.open_state_db(tmp_path / "state.db")


# ---------------------------------------------------------------------------
# Parent rows the v10 tables need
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


def _seed_bot(conn: sqlite3.Connection, *, name: str = "builder", repo_id: str = REPO_ID) -> str:
    """Insert a bot through the store's current shape mapping and return its id."""
    bot_id = f"{repo_id}/{name}"
    _exec(
        conn,
        "INSERT INTO bots (bot_id, name, origin_repo_id, permission, created_at)"
        " VALUES (?, ?, ?, 'L1', 2.0)",
        (bot_id, name, repo_id),
    )
    return bot_id


# ---------------------------------------------------------------------------
# AC1 — a shipped v9 database upgrades and keeps every row
# ---------------------------------------------------------------------------


def test_v9_database_upgrades_to_v10_and_keeps_every_row(tmp_path: Path) -> None:
    """AC1: the v9 fixture opens at v10; children and other domains are untouched, bots mapped."""
    path = tmp_path / "state.db"
    _build_v9_database(path)
    children_before = _dump(path, _BOT_CHILD_SELECTS)
    others_before = _dump(path, _OTHER_SELECTS)
    bots_before = _dump(path, {"bots": _V9_BOT_SELECT})["bots"]
    assert len(state_db._MIGRATIONS) == state_db.SCHEMA_VERSION
    assert state_db.SCHEMA_VERSION >= 10

    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
        tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master")}
        assert set(V10_TABLES) <= tables
        # The bots shape is exactly doc 18 §2.2 (the same list, both directions).
        assert _columns(conn, "bots") == set(V10_BOTS_COLUMNS) | {"role"}  # D09 appends role
        assert set(V9_BOTS_LEGACY_COLUMNS).isdisjoint(_columns(conn, "bots"))
        # Identity/permission/created_at survive; the repo binding becomes the legacy hint.
        old = {str(row[0]): row for row in bots_before}
        new = {str(row[0]): row for row in conn.execute(_V10_BOT_SELECT)}
        assert set(new) == set(old), "the rebuild lost or invented bots rows"
        for bot_id, row in old.items():
            (
                _old_id,
                old_repo,
                _old_name,
                old_permission,
                old_agent_kind,
                old_created,
            ) = row
            (
                new_id,
                new_name,
                folder_id,
                origin_repo_id,
                color,
                avatar_seed,
                provider,
                model,
                permission,
                approval_mode,
                deleted_at,
                created_at,
            ) = new[bot_id]
            assert new_id == bot_id
            assert origin_repo_id == old_repo
            assert permission == old_permission
            assert created_at == old_created
            assert new_name == EXPECTED_BOT_NAMES[bot_id]
            # D4: non-NULL agent_kind folds to provider='acp-legacy', NULL stays NULL.
            assert provider == ("acp-legacy" if old_agent_kind is not None else None)
            assert folder_id is None and avatar_seed is None and model is None
            assert deleted_at is None, "no bot was deleted before v10"
            assert color == "#6A6BF5"
            assert approval_mode == "ask"
        # Every Bot-referencing child table is byte-for-byte the same rows as before.
        for table, sql in _BOT_CHILD_SELECTS.items():
            rows = [tuple(row) for row in conn.execute(sql)]
            assert rows == children_before[table], f"{table} changed during the v10 rebuild"
            assert rows, f"fixture bug: {table} must have a row to prove survival"
        # No other domain was touched (`repos` gain nothing here; candidates stay frozen).
        for table, sql in _OTHER_SELECTS.items():
            rows = [tuple(row) for row in conn.execute(sql)]
            assert rows == others_before[table], f"{table} changed during the v10 migration"
        # Three migration reports now: v8, v9 and v10 (string order puts v10 first).
        reports = [
            str(row[0]) for row in conn.execute("SELECT audit_id FROM audit_log ORDER BY audit_id")
        ]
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


# ---------------------------------------------------------------------------
# AC2 — fresh install creates v10 directly
# ---------------------------------------------------------------------------


def test_fresh_database_is_created_at_v10_with_identity_and_remote_tables(tmp_path: Path) -> None:
    """AC2: a brand-new install is v10 at once: bots shape, two tables, seven indices, no backup."""
    path = tmp_path / "state.db"
    assert not path.exists()

    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
        assert _columns(conn, "bots") == set(V10_BOTS_COLUMNS) | {"role"}  # D09 appends role
        tables = {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master")}
        assert set(V10_TABLES) <= tables
        assert set(V10_INDICES) <= {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
            )
        }
        # Defaults are the doc's, and the one closed vocabulary is enforced.
        _exec(
            conn,
            "INSERT INTO bots (bot_id, name, created_at) VALUES ('bot-1', 'solo', 1.0)",
        )
        assert tuple(
            conn.execute(
                "SELECT color, approval_mode, deleted_at, folder_id, origin_repo_id, provider,"
                " model, avatar_seed FROM bots WHERE bot_id = 'bot-1'"
            ).fetchone()
        ) == ("#6A6BF5", "ask", None, None, None, None, None, None)
        for bad_mode in ("sometimes", "auto ", ""):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO bots (bot_id, name, approval_mode, created_at)"
                    " VALUES (?, 'x', ?, 1.0)",
                    (f"bad-{bad_mode}", bad_mode),
                )
            conn.rollback()
        # The v10 report is the third one and says "nothing to back up".
        report = conn.execute(
            "SELECT actor, action, subject, payload_json FROM audit_log WHERE audit_id = ?",
            (V10_AUDIT_ID,),
        ).fetchall()
        assert len(report) == 1
        actor, action, subject, payload_json = report[0]
        assert (actor, action, subject) == ("migration", "schema.migrate", "v9->v10")
        payload = json.loads(str(payload_json))
        assert payload["backup"] is None, "a database with no user rows needs no backup"
        assert payload["from_version"] == 9 and payload["to_version"] == 10
        assert sorted(payload["tables"]) == sorted(["bots", *V10_TABLES])
        assert sorted(payload["indices"]) == sorted(V10_INDICES)
        # The report is written by the migration, *before* this test inserts its bot: the fresh
        # install had zero bots and nothing to map.
        assert payload["bots"] == {
            "total": 0,
            "renamed": [],
            "agent_kind_folded": [],
            "tombstoned": 0,
        }
        assert payload["child_rows"] == {table: 0 for table in BOT_CHILD_TABLES}
    finally:
        conn.close()

    assert _user_version(path) == state_db.SCHEMA_VERSION
    assert list(tmp_path.glob("*.bak")) == [], "fresh install must not leave a backup"


# ---------------------------------------------------------------------------
# AC3 — reopening is a no-op
# ---------------------------------------------------------------------------


def test_reopening_a_v10_database_is_a_no_op(tmp_path: Path) -> None:
    """AC3: opening an already-v10 database does not re-run anything or change the schema."""
    path = tmp_path / "state.db"
    _build_v9_database(path)
    with state_db.RepoStore(path):
        pass
    schema_before = _schema_signature(path)
    children_before = _dump(path, _BOT_CHILD_SELECTS)
    conn = state_db.open_state_db(path)
    try:
        bots_before = [tuple(row) for row in conn.execute(_V10_BOT_SELECT)]
        audit_before = [
            tuple(row)
            for row in conn.execute(
                "SELECT audit_id, payload_json FROM audit_log ORDER BY audit_id"
            )
        ]
    finally:
        conn.close()
    assert [row[0] for row in audit_before] == [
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
        bots_after = [tuple(row) for row in conn.execute(_V10_BOT_SELECT)]
        audit_after = [
            tuple(row)
            for row in conn.execute(
                "SELECT audit_id, payload_json FROM audit_log ORDER BY audit_id"
            )
        ]
    finally:
        conn.close()
    assert audit_after == audit_before, "reopening must not write a second migration report"
    assert bots_after == bots_before, "reopening must not rename the bots a second time"
    assert _schema_signature(path) == schema_before
    assert _dump(path, _BOT_CHILD_SELECTS) == children_before


# ---------------------------------------------------------------------------
# AC4 — a failed v10 step rolls back and propagates
# ---------------------------------------------------------------------------


def test_failed_v10_step_leaves_the_v9_database_unchanged(tmp_path: Path) -> None:
    """AC4: a v10 step that cannot finish aborts atomically — including the bots rebuild.

    The failure is real: the v9 database already contains a hand-made `remote_accounts` table, so
    the v10 remote DDL raises *after* the bots rebuild ran inside the transaction. What is asserted
    is the state after the failure: version 9, `bots` still in the v9 shape, no v10 table, every
    child/v7/v9 row intact, `.v9.bak` already on disk — and that a repaired database still
    upgrades.
    """
    path = tmp_path / "state.db"
    _build_v9_database(path)
    children_before = _dump(path, _BOT_CHILD_SELECTS)
    others_before = _dump(path, _OTHER_SELECTS)
    bots_before = _dump(path, {"bots": _V9_BOT_SELECT})["bots"]
    with sqlite3.connect(path) as raw:
        raw.execute("CREATE TABLE remote_accounts (account_id TEXT PRIMARY KEY)")  # the conflict
        raw.execute("PRAGMA user_version = 9")

    error: sqlite3.DatabaseError | None = None
    opened: sqlite3.Connection | None = None
    try:
        opened = state_db.open_state_db(path)
    except sqlite3.DatabaseError as exc:
        error = exc
    try:
        assert error is not None, (
            "a failing v10 step must raise; swallowing it would mark a half-migrated database"
            " as migrated"
        )
        assert opened is None
        assert _user_version(path) == 9
        tables = _table_names(path)
        assert "remote_comment_refs" not in tables, f"v10 DDL leaked past the rollback: {tables}"
        with sqlite3.connect(path) as raw:
            bot_columns = str([str(row[1]) for row in raw.execute("PRAGMA table_info(bots)")])
        assert "repo_id" in bot_columns and "deleted_at" not in bot_columns, (
            "the bots rebuild must roll back with the rest of the step"
        )
        assert _dump(path, {"bots": _V9_BOT_SELECT})["bots"] == bots_before
        assert _dump(path, _BOT_CHILD_SELECTS) == children_before, (
            "the failed migration changed child rows"
        )
        assert _dump(path, _OTHER_SELECTS) == others_before, (
            "the failed migration changed other domain rows"
        )
        backup = tmp_path / "state.db.v9.bak"
        assert backup.exists(), "the backup must be written before the risky DDL"
        assert _user_version(backup) == 9
    finally:
        if opened is not None:
            opened.close()

    # Repair (drop the conflicting table) and retry: the aborted attempt left a usable database.
    with sqlite3.connect(path) as raw:
        raw.execute("DROP TABLE remote_accounts")
    conn = state_db.open_state_db(path)
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        reports = int(
            conn.execute(
                "SELECT COUNT(*) FROM audit_log WHERE audit_id = ?", (V10_AUDIT_ID,)
            ).fetchone()[0]
        )
        assert reports == 1
        names = {str(row[0]): str(row[1]) for row in conn.execute("SELECT bot_id, name FROM bots")}
        assert names == EXPECTED_BOT_NAMES
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC5 — crash point between the DDL commit and the version write
# ---------------------------------------------------------------------------


def test_crash_between_v10_commit_and_version_write_is_reentrant(tmp_path: Path) -> None:
    """AC5: objects committed but `user_version=9` (SIGKILL window) re-opens cleanly.

    The v10 step is re-entered with all of its objects already present. It must detect the
    postcondition and return instead of failing on "table bots_v10 already exists" / "index
    bots_name_nocase already exists", must not rename the bots a second time (the second rename
    would be `builder (2) (2)`), and must not overwrite the pristine `.v9.bak`.
    """
    path = tmp_path / "state.db"
    _build_v9_database(path)
    conn = state_db.open_state_db(path)
    try:
        bots_before = [tuple(row) for row in conn.execute(_V10_BOT_SELECT)]
    finally:
        conn.close()
    backup = tmp_path / "state.db.v9.bak"
    pristine = backup.read_bytes()
    with sqlite3.connect(path) as raw:
        raw.execute("PRAGMA user_version = 9")  # simulate: DDL committed, version not written

    try:
        reopened = state_db.open_state_db(path)
    except sqlite3.DatabaseError as exc:  # pragma: no cover - only a non-reentrant step gets here
        pytest.fail(f"the v10 step is not re-entrant (re-open after the crash point failed): {exc}")
    try:
        assert int(reopened.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        reports = reopened.execute(
            "SELECT COUNT(*) FROM audit_log WHERE audit_id = ?", (V10_AUDIT_ID,)
        ).fetchone()[0]
        assert int(reports) == 1
        assert [tuple(row) for row in reopened.execute(_V10_BOT_SELECT)] == bots_before
        assert set(V10_TABLES) <= {
            str(row[0]) for row in reopened.execute("SELECT name FROM sqlite_master")
        }
    finally:
        reopened.close()
    assert backup.read_bytes() == pristine, "a re-run overwrote the pristine v9 backup"


# ---------------------------------------------------------------------------
# AC6 — the backup is a genuine, checksummed v9 database
# ---------------------------------------------------------------------------


def test_upgrade_leaves_a_restorable_v9_backup_with_a_checksum_report(tmp_path: Path) -> None:
    """AC6: `<state.db>.v9.bak` is a real v9 database with the pre-upgrade rows, 0600.

    No down-migration exists (D01 D9), so the only honest rollback is restoring this file;
    therefore it is opened and compared row by row, not just checked for existence. The backup is
    taken **before** the rebuild, so it still has the v9 `bots` shape and no v10 table at all.
    """
    path = tmp_path / "state.db"
    _build_v9_database(path)
    children_before = _dump(path, _BOT_CHILD_SELECTS)
    bots_before = _dump(path, {"bots": _V9_BOT_SELECT})["bots"]

    conn = state_db.open_state_db(path)
    try:
        payload_json = conn.execute(
            "SELECT payload_json FROM audit_log WHERE audit_id = ?", (V10_AUDIT_ID,)
        ).fetchone()[0]
    finally:
        conn.close()
    payload = json.loads(str(payload_json))
    backup_info = payload["backup"]
    assert isinstance(backup_info, dict)

    backup = tmp_path / str(backup_info["path"])
    assert backup.name == "state.db.v9.bak"
    assert backup.exists()
    assert backup.stat().st_mode & 0o777 == 0o600, oct(backup.stat().st_mode & 0o777)
    # Reported checksum/size are the real ones (a report nobody can verify is decoration).
    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
    assert backup_info["sha256"] == digest
    assert backup_info["size"] == backup.stat().st_size
    # And the file is restorable: it opens as v9 with exactly the pre-upgrade rows.
    assert _user_version(backup) == 9
    assert set(V7_TABLES) <= _table_names(backup)
    assert _dump(backup, {"bots": _V9_BOT_SELECT})["bots"] == bots_before
    assert _dump(backup, _BOT_CHILD_SELECTS) == children_before
    # The rebuild runs *after* the backup: the backup still has the v9 bots shape and no v10 table.
    assert "remote_accounts" not in _table_names(backup)
    with sqlite3.connect(backup) as raw:
        columns = {str(row[1]) for row in raw.execute("PRAGMA table_info(bots)")}
    assert set(V9_BOTS_LEGACY_COLUMNS) <= columns


# ---------------------------------------------------------------------------
# AC7 — duplicate names are renamed deterministically and reported
# ---------------------------------------------------------------------------


def test_duplicate_bot_names_are_renamed_deterministically_and_reported(tmp_path: Path) -> None:
    """AC7: doc 18 §2.2's global case-insensitive name is reached by deterministic renames."""
    first = tmp_path / "one" / "state.db"
    second = tmp_path / "two" / "state.db"
    _build_v9_database(first)
    _build_v9_database(second)
    conn = state_db.open_state_db(first)
    try:
        names = {str(row[0]): str(row[1]) for row in conn.execute("SELECT bot_id, name FROM bots")}
        assert names == EXPECTED_BOT_NAMES
        # The unique index is case-insensitive and global: a same-name Bot in *any* repo is
        # refused (doc 18 §2.2 `UNIQUE INDEX bots_name_nocase`).
        for duplicate in ("builder", "Builder", "BUILDER"):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO bots (bot_id, name, origin_repo_id, created_at)"
                    " VALUES ('r9/x', ?, 'r9', 1.0)",
                    (duplicate,),
                )
            conn.rollback()
        payload = json.loads(
            str(
                conn.execute(
                    "SELECT payload_json FROM audit_log WHERE audit_id = ?", (V10_AUDIT_ID,)
                ).fetchone()[0]
            )
        )
        assert payload["bots"]["total"] == 4
        assert payload["bots"]["renamed"] == EXPECTED_RENAMED
        assert payload["bots"]["agent_kind_folded"] == EXPECTED_FOLDED
        assert payload["bots"]["tombstoned"] == 0
        # The name dedupe is not case-blind: `Builder (4)` is unique under `COLLATE NOCASE`.
        assert _index_sql(conn, "bots_name_nocase") == (
            "CREATE UNIQUE INDEX bots_name_nocase ON bots (name COLLATE NOCASE)"
        )
    finally:
        conn.close()
    # Determinism: the same v9 database produces exactly the same names on another run.
    conn = state_db.open_state_db(second)
    try:
        assert [tuple(row) for row in conn.execute(_V10_BOT_SELECT)] == [
            tuple(row) for row in _dump(first, {"bots": _V10_BOT_SELECT})["bots"]
        ]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC8 — tombstones (doc 14 §5) are the only deletion
# ---------------------------------------------------------------------------


def test_tombstoned_bots_are_hidden_from_the_roster_but_kept_for_history(tmp_path: Path) -> None:
    """AC8: `deleted_at` keeps identity + history renderable while the roster drops it."""
    path = tmp_path / "state.db"
    conn = _fresh_v10(tmp_path)
    try:
        _seed_repo(conn)
        _seed_bot(conn)
        _exec(
            conn,
            "INSERT INTO threads (thread_id, kind, bot_id, created_at, updated_at)"
            " VALUES ('thread-1', 'bot', ?, 10.0, 10.0)",
            (BOT_ID,),
        )
        _exec(
            conn,
            "INSERT INTO messages (message_id, thread_id, seq, role, author_kind, bot_id,"
            " body, created_at) VALUES ('message-1', 'thread-1', 1, 'assistant', 'bot', ?,"
            " 'hello', 11.0)",
            (BOT_ID,),
        )
    finally:
        conn.close()

    with state_db.BotStore(path) as bots:
        assert [bot.bot_id for bot in bots.list_for_repo(REPO_ID)] == [BOT_ID]
        tombstoned = bots.tombstone(BOT_ID, at=123.0)
        assert tombstoned is not None and tombstoned.bot_id == BOT_ID
        # Idempotent: the first timestamp wins, a second call does not overwrite it.
        again = bots.tombstone(BOT_ID, at=999.0)
        assert again is not None
        # Roster excludes it; the identity lookup used by the renderer includes it.
        assert bots.list_for_repo(REPO_ID) == []
        assert [bot.bot_id for bot in bots.list_for_repo(REPO_ID, include_deleted=True)] == [BOT_ID]
        kept = bots.get(BOT_ID)
        assert kept is not None and kept.name == "builder"
        # The name stays occupied: no id/name reuse for a re-created Bot (doc 14 §5.1 #4).
        with pytest.raises(sqlite3.IntegrityError):
            bots.insert(
                Bot(
                    bot_id="other/new-builder",
                    repo_id=REPO_ID,
                    name="builder",
                    permission="L1",
                    agent_kind=None,
                    created_at=5.0,
                )
            )
        # A Bot history points at cannot be hard-deleted — the tombstone is the deletion.
        with sqlite3.connect(path) as raw:
            raw.execute("PRAGMA foreign_keys=ON")
            with pytest.raises(sqlite3.IntegrityError):
                raw.execute("DELETE FROM bots WHERE bot_id = ?", (BOT_ID,))
    # History is still readable and still points at the tombstoned identity.
    with sqlite3.connect(path) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        deleted_at = raw.execute(
            "SELECT deleted_at FROM bots WHERE bot_id = ?", (BOT_ID,)
        ).fetchone()
        assert tuple(deleted_at) == (123.0,)
        rows = raw.execute(
            "SELECT m.body, m.bot_id FROM messages m JOIN threads t ON t.thread_id = m.thread_id"
            " WHERE t.bot_id = ?",
            (BOT_ID,),
        ).fetchall()
        assert [tuple(row) for row in rows] == [("hello", BOT_ID)]
        # `bots(deleted_at)` is a declared index (doc 18 §4), not a hope.
        assert "bots_deleted_at" in {
            str(row[0])
            for row in raw.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
            )
        }
        # A bot's folder binding is a real FK, and deleting the folder keeps the bot (SET NULL).
        raw.execute(
            "INSERT INTO bot_folders (bot_folder_id, name, created_at) VALUES ('f1','F',1.0)"
        )
        raw.execute("UPDATE bots SET folder_id = 'f1' WHERE bot_id = ?", (BOT_ID,))
        raw.execute("DELETE FROM bot_folders WHERE bot_folder_id = 'f1'")
        folder = raw.execute("SELECT folder_id FROM bots WHERE bot_id = ?", (BOT_ID,)).fetchone()
        assert folder[0] is None
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute("UPDATE bots SET folder_id = 'no-such-folder' WHERE bot_id = ?", (BOT_ID,))


# ---------------------------------------------------------------------------
# AC9 — child rows survive the rebuild (the hard part)
# ---------------------------------------------------------------------------


def test_child_rows_survive_the_bots_rebuild(tmp_path: Path) -> None:
    """AC9: every Bot-referencing child row survives, and the FKs still resolve afterwards.

    This is the executable form of D03's rebuild technique: the migration must run with
    `PRAGMA foreign_keys=OFF` outside the transaction (otherwise `DROP TABLE bots` cascades
    `tasks`/`worktree_leases`/`chat_group_members` and fails on the no-action children), and it
    must restore the pragma afterwards. The test deliberately converts a migration exception into
    an assertion failure so the reverse injection (`D03 #2`) fails for an assertion reason.
    """
    path = tmp_path / "state.db"
    _build_v9_database(path)
    children_before = _dump(path, _BOT_CHILD_SELECTS)

    error: sqlite3.DatabaseError | None = None
    conn: sqlite3.Connection | None = None
    try:
        conn = state_db.open_state_db(path)
    except sqlite3.DatabaseError as exc:
        error = exc
    try:
        assert error is None, f"the bots rebuild broke a child table/FK: {error}"
        assert conn is not None
        # Whole-database FK check: every child reference resolves to a preserved bot row.
        assert [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")] == []
        for table, sql in _BOT_CHILD_SELECTS.items():
            rows = [tuple(row) for row in conn.execute(sql)]
            assert rows == children_before[table], (
                f"{table} rows changed across the bots rebuild (lost or cascaded away)"
            )
        # The migration's own guard recorded the same before/after counts.
        payload = json.loads(
            str(
                conn.execute(
                    "SELECT payload_json FROM audit_log WHERE audit_id = ?", (V10_AUDIT_ID,)
                ).fetchone()[0]
            )
        )
        assert payload["child_rows"] == {
            table: len(rows) for table, rows in children_before.items()
        }
        # Every child that names a bot names an existing one (no orphan by id).
        for table, sql in (
            ("tasks", "SELECT bot_id FROM tasks"),
            ("threads", "SELECT bot_id FROM threads WHERE bot_id IS NOT NULL"),
            ("messages", "SELECT bot_id FROM messages WHERE bot_id IS NOT NULL"),
            ("submissions", "SELECT bot_id FROM submissions WHERE bot_id IS NOT NULL"),
            (
                "review_comments",
                "SELECT bot_id FROM review_comments WHERE bot_id IS NOT NULL",
            ),
        ):
            for row in conn.execute(sql):
                assert (
                    conn.execute("SELECT 1 FROM bots WHERE bot_id = ?", (row[0],)).fetchone()
                    is not None
                ), f"orphan {table} row references a missing bot: {row[0]}"
        # The pragma is restored to the caller's value and FK enforcement is live again.
        assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO threads (thread_id, kind, bot_id, created_at, updated_at)"
                " VALUES ('thread-orphan', 'bot', 'no-such-bot', 1.0, 1.0)"
            )
        conn.rollback()
    finally:
        if conn is not None:
            conn.close()


# ---------------------------------------------------------------------------
# AC10 — repo deletion does not delete global bots
# ---------------------------------------------------------------------------


def test_deleting_a_repo_keeps_global_bots(tmp_path: Path) -> None:
    """AC10: `origin_repo_id` is `ON DELETE SET NULL`; the M3 cascade from repos is gone."""
    path = tmp_path / "state.db"
    conn = _fresh_v10(tmp_path)
    try:
        _seed_repo(conn)
        _seed_bot(conn)
    finally:
        conn.close()
    with sqlite3.connect(path) as raw:
        raw.execute("PRAGMA foreign_keys=ON")
        raw.execute("DELETE FROM repos WHERE repo_id = ?", (REPO_ID,))
        raw.commit()
        assert raw.execute("SELECT bot_id, origin_repo_id FROM bots").fetchall() == [
            (BOT_ID, None)
        ], "deleting a repo must keep the global Bot and only clear the legacy hint"
    # The repo-scoped M3 view no longer lists it (no origin), but identity lookup still works.
    with state_db.BotStore(path) as bots:
        assert bots.list_for_repo(REPO_ID) == []
        kept = bots.get(BOT_ID)
        assert kept is not None
        assert kept.repo_id == "", "a bot without an origin repo has no repo-scoped home"
        assert kept.name == "builder"


# ---------------------------------------------------------------------------
# AC11 — remote/identity tables are constrained
# ---------------------------------------------------------------------------


def test_remote_accounts_and_comment_refs_are_constrained(tmp_path: Path) -> None:
    """AC11: doc 18 §3.3's uniqueness, FKs and the trust flag are enforced by SQLite."""
    conn = _fresh_v10(tmp_path)
    try:
        _seed_repo(conn)
        _seed_bot(conn)
        _exec(
            conn,
            "INSERT INTO threads (thread_id, kind, bot_id, created_at, updated_at)"
            " VALUES ('thread-1', 'bot', ?, 10.0, 10.0)",
            (BOT_ID,),
        )
        _exec(
            conn,
            "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at)"
            " VALUES ('run-1', 'thread-1', ?, 'done', 'user', 10.0)",
            (BOT_ID,),
        )
        _exec(
            conn,
            "INSERT INTO remote_accounts (account_id, platform, login, token_ref, created_at)"
            " VALUES ('acct-1', 'github', 'octocat', 'vault:github:octocat', 10.0)",
        )
        # UNIQUE(platform, login).
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO remote_accounts (account_id, platform, login, token_ref, created_at)"
                " VALUES ('acct-dup', 'github', 'octocat', 'vault:github:octocat', 10.0)"
            )
        conn.rollback()
        # The reference is mandatory; `created_at` too.
        for missing in ("token_ref", "platform", "login", "created_at"):
            columns = {
                "account_id": "'acct-x'",
                "platform": "'github'",
                "login": "'x'",
                "token_ref": "'vault:x'",
                "created_at": "1.0",
            }
            columns[missing] = "NULL"
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO remote_accounts"
                    " (account_id, platform, login, token_ref, created_at)"
                    f" VALUES ({columns['account_id']}, {columns['platform']},"
                    f" {columns['login']}, {columns['token_ref']}, {columns['created_at']})"
                )
            conn.rollback()
        # A comment ref needs a real account, and the trust flag is 0/1.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO remote_comment_refs (ref_id, account_id, platform_comment_id,"
                " body_hash, created_at) VALUES ('ref-orphan', 'no-such-account', 'c1', 'h', 1.0)"
            )
        conn.rollback()
        for trusted in (2, -1):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO remote_comment_refs (ref_id, account_id, platform_comment_id,"
                    " body_hash, trusted, created_at)"
                    " VALUES (?, 'acct-1', 'c1', 'h', ?, 1.0)",
                    (f"ref-trusted-{trusted}", trusted),
                )
            conn.rollback()
        # The legal row lands, defaults `trusted=0`, and resolves its parents.
        _exec(
            conn,
            "INSERT INTO remote_comment_refs (ref_id, account_id, repo_id, platform_comment_id,"
            " thread_id, run_id, body_hash, created_at)"
            " VALUES ('ref-1', 'acct-1', ?, 'c1', 'thread-1', 'run-1', 'sha256:abc', 10.0)",
            (REPO_ID,),
        )
        assert tuple(
            conn.execute(
                "SELECT account_id, repo_id, thread_id, run_id, trusted FROM remote_comment_refs"
                " WHERE ref_id = 'ref-1'"
            ).fetchone()
        ) == ("acct-1", REPO_ID, "thread-1", "run-1", 0)
        # UNIQUE(account_id, platform_comment_id): the same platform comment cannot be recorded
        # twice for one account, but it may be recorded for a different account.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO remote_comment_refs (ref_id, account_id, platform_comment_id,"
                " body_hash, created_at)"
                " VALUES ('ref-dup', 'acct-1', 'c1', 'h', 1.0)"
            )
        conn.rollback()
        _exec(
            conn,
            "INSERT INTO remote_accounts (account_id, platform, login, token_ref, created_at)"
            " VALUES ('acct-2', 'github', 'other', 'vault:github:other', 10.0)",
        )
        _exec(
            conn,
            "INSERT INTO remote_comment_refs (ref_id, account_id, platform_comment_id, body_hash,"
            " created_at) VALUES ('ref-other-account', 'acct-2', 'c1', 'h', 1.0)",
        )
        # Unknown parents are refused (repo/thread/run), and the account cannot reference itself
        # with a platform id it does not own in this database's recording (id string is free).
        for column, value in (
            ("repo_id", "'no-such-repo'"),
            ("thread_id", "'no-such-thread'"),
            ("run_id", "'no-such-run'"),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO remote_comment_refs (ref_id, account_id, repo_id, thread_id,"
                    f" run_id, platform_comment_id, body_hash, created_at)"
                    f" VALUES ('ref-bad-{column}', 'acct-1',"
                    f" {value if column == 'repo_id' else 'NULL'},"
                    f" {value if column == 'thread_id' else 'NULL'},"
                    f" {value if column == 'run_id' else 'NULL'}, 'c2', 'h', 1.0)"
                )
            conn.rollback()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC12 — no secret material is required or representable by accident
# ---------------------------------------------------------------------------


def test_remote_accounts_need_no_secret_material(tmp_path: Path) -> None:
    """AC12: `token_ref` is a vault reference; the schema asks for no secret and stores none."""
    conn = _fresh_v10(tmp_path)
    try:
        _seed_repo(conn)
        # `token_ref` is the *only* secret-adjacent column; everything else would be a leak seam.
        secret_shaped = re.compile(
            r"(?i)(token|secret|password|passwd|credential|api[_-]?key|access[_-]?key|"
            r"refresh|bearer|private[_-]?key)"
        )
        for table in V10_TABLES:
            matches = {column for column in _columns(conn, table) if secret_shaped.search(column)}
            assert matches <= {"token_ref"}, f"{table} has secret-shaped columns: {sorted(matches)}"
        # A row inserts with a reference-shaped value only: nothing asks for the secret itself.
        _exec(
            conn,
            "INSERT INTO remote_accounts (account_id, platform, login, token_ref, created_at)"
            " VALUES ('acct-1', 'github', 'octocat', 'vault:github:octocat', 10.0)",
        )
        stored = conn.execute(
            "SELECT token_ref FROM remote_accounts WHERE account_id = 'acct-1'"
        ).fetchone()[0]
        assert stored == "vault:github:octocat", "the reference is stored verbatim, not resolved"
        # No table created by v10 carries a `remote_tokens`-style encrypted secret column (G02's
        # vault owns it; doc 18 §3.3 is authoritative for this schema version).
        assert "remote_tokens" not in _table_names(tmp_path / "state.db")
        ddl = "\n".join(
            str(row[0] or "")
            for row in conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table'")
        )
        assert "access_token" not in ddl and "refresh_token" not in ddl
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC13 — the new indices exist and are used
# ---------------------------------------------------------------------------


def test_identity_indices_exist_and_are_used(tmp_path: Path) -> None:
    """AC13: doc 18 §4's access paths are real indices, and the planner actually picks them."""
    path = tmp_path / "state.db"
    conn = state_db.open_state_db(path)
    try:
        assert set(V10_INDICES) <= _index_names(path)
        # The unique / collation definitions are contract, not just the names.
        assert _index_sql(conn, "bots_name_nocase").startswith("CREATE UNIQUE INDEX")
        assert "COLLATE NOCASE" in _index_sql(conn, "bots_name_nocase")
        assert _index_sql(conn, "remote_accounts_platform_login").startswith("CREATE UNIQUE INDEX")
        assert _index_sql(conn, "remote_comment_refs_account_comment").startswith(
            "CREATE UNIQUE INDEX"
        )
        # The documented access paths use those indices (a declared index nobody uses is a lie).
        plans = {
            "bots_name_nocase": (
                "SELECT * FROM bots WHERE name = ? COLLATE NOCASE",
                ("builder",),
            ),
            "bots_origin_repo": (
                "SELECT * FROM bots WHERE origin_repo_id = ? AND deleted_at IS NULL"
                " ORDER BY created_at, bot_id",
                (REPO_ID,),
            ),
            "bots_deleted_at": (
                "SELECT * FROM bots WHERE deleted_at > ?",
                (0.0,),
            ),
            "remote_accounts_platform_login": (
                "SELECT * FROM remote_accounts WHERE platform = ? AND login = ?",
                ("github", "octocat"),
            ),
            "remote_comment_refs_account_comment": (
                "SELECT * FROM remote_comment_refs WHERE account_id = ?"
                " AND platform_comment_id = ?",
                ("acct-1", "c1"),
            ),
            "remote_comment_refs_platform_comment": (
                "SELECT * FROM remote_comment_refs WHERE platform_comment_id = ?",
                ("c1",),
            ),
            "remote_comment_refs_thread": (
                "SELECT * FROM remote_comment_refs WHERE thread_id = ?",
                ("thread-1",),
            ),
        }
        for index_name, (sql, params) in plans.items():
            explained = conn.execute("EXPLAIN QUERY PLAN " + sql, params).fetchall()
            detail = " | ".join(str(row[3]) for row in explained)
            assert index_name in detail, f"{index_name} not used by the planner: {detail}"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC14 — the migration report
# ---------------------------------------------------------------------------


def test_migration_report_records_bots_and_backup(tmp_path: Path) -> None:
    """AC14: one v10 report row with the Bot mapping, child-row guard and backup metadata."""
    path = tmp_path / "state.db"
    _build_v9_database(path)
    conn = state_db.open_state_db(path)
    try:
        rows = conn.execute(
            "SELECT actor, action, subject, payload_json FROM audit_log WHERE audit_id = ?",
            (V10_AUDIT_ID,),
        ).fetchall()
        assert len(rows) == 1, "reopening must not duplicate the v10 report"
        actor, action, subject, payload_json = rows[0]
        assert (actor, action, subject) == ("migration", "schema.migrate", "v9->v10")
        payload = json.loads(str(payload_json))
        assert payload["from_version"] == 9 and payload["to_version"] == 10
        assert sorted(payload["tables"]) == sorted(["bots", *V10_TABLES])
        assert sorted(payload["indices"]) == sorted(V10_INDICES)
        assert payload["bots"] == {
            "total": 4,
            "renamed": EXPECTED_RENAMED,
            "agent_kind_folded": EXPECTED_FOLDED,
            "tombstoned": 0,
        }
        assert set(payload["child_rows"]) == set(BOT_CHILD_TABLES)
        assert all(count >= 1 for count in payload["child_rows"].values())
        backup = payload["backup"]
        assert isinstance(backup, dict)
        backup_path = tmp_path / str(backup["path"])
        assert backup_path.stat().st_size == backup["size"]
        assert hashlib.sha256(backup_path.read_bytes()).hexdigest() == backup["sha256"]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC15 — a newer schema is refused, not migrated downwards
# ---------------------------------------------------------------------------


def test_newer_schema_is_refused_by_doctor_and_left_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC15: `diagnostics.check_db` reports fail for `user_version > SCHEMA_VERSION`."""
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

    # D05 closes the other half: `doctor` only *diagnoses*, so the kernel itself must refuse to
    # open a future schema (an old build used to open it read-write and write into it silently).
    with pytest.raises(state_db.SchemaTooNewError) as refused:
        state_db.open_state_db(path)
    assert refused.value.code == "SCHEMA_TOO_NEW"
    assert refused.value.found == newer and refused.value.supported == state_db.SCHEMA_VERSION
    assert _user_version(path) == newer
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
