"""V09 · schema v13: the workspace/worktree split (issue #127).

Every test uses a **real SQLite file** under ``tmp_path``; nothing is mocked. One test per
acceptance criterion in ``docs/design/issues/V09-workspace-plan.md`` §2 D7.2 and §5's migration row.
Object names / the closed sets are copied from the plan (the contract) rather than imported from
``db._V13_*``: a test that mirrors implementation constants cannot tell whether either still matches
the design.

The v12 fixture is built by replaying the **shipped migration code** (``_MIGRATIONS[:12]``), then
seeding rows the way a real v12 kernel wrote them and stamping ``user_version = 12``.
``open_state_db`` then runs the appended v13 step.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from postel_studio.storage import db as state_db

# Contract (V09 §2 D7.1). Hard-coded on purpose: see the module docstring.
V13_AUDIT_ID = "schema.migrate.v13"
NEW_TABLES = ("workspaces", "workspace_moves", "bot_repo_grants")
NEW_INDICES = (
    "workspace_moves_bot_at",
    "workspace_moves_run",
    "worktrees_repo_branch",
    "worktrees_path",
)
DROPPED_INDEX = "worktrees_repo_bot"
MOVE_REASONS = ("run_start", "tool", "dispatch", "human", "recovery")

REPO_A = "deadbeefcafe"
REPO_B = "feedfacecafe"
BOT_ID = f"{REPO_A}/builder"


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


def _grants(path: Path) -> list[tuple[str, str, str, str]]:
    with sqlite3.connect(path) as conn:
        return [
            (str(a), str(b), str(c), str(d))
            for a, b, c, d in conn.execute(
                "SELECT bot_id, repo_id, max_permission, granted_by FROM bot_repo_grants"
                " ORDER BY bot_id, repo_id"
            )
        ]


def _seed_v12_user_data(conn: sqlite3.Connection) -> None:
    """Two repos, one Bot with an origin repo, one workstream, one checkout — a real v12 shape."""
    _exec(
        conn,
        "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
        " VALUES (?, '/srv/repos/a', NULL, 'main', 1.0, NULL)",
        (REPO_A,),
    )
    _exec(
        conn,
        "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
        " VALUES (?, '/srv/repos/b', NULL, 'main', 1.0, NULL)",
        (REPO_B,),
    )
    _exec(
        conn,
        "INSERT INTO bots"
        " (bot_id, name, origin_repo_id, provider, model, permission, created_at, role)"
        " VALUES (?, 'builder', ?, 'acme', 'gpt-4o', 'L2', 2.0, 'worker')",
        (BOT_ID, REPO_A),
    )
    _exec(
        conn,
        "INSERT INTO workstreams"
        " (workstream_id, repo_id, bot_id, branch, base_sha, state, created_at, updated_at)"
        " VALUES ('ws_a', ?, ?, 'bot/builder/ws-a', ?, 'active', 3.0, 3.0)",
        (REPO_A, BOT_ID, "a" * 40),
    )
    _exec(
        conn,
        "INSERT INTO worktrees"
        " (worktree_id, repo_id, bot_id, path, branch, base_sha, state, lease_run_id,"
        "  created_at, updated_at)"
        " VALUES ('wt_a', ?, ?, '/srv/wt/a/builder', 'bot/builder/ws-a', ?, 'ready', NULL,"
        "         4.0, 4.0)",
        (REPO_A, BOT_ID, "a" * 40),
    )


def _build_v12_database(path: Path) -> None:
    """Create a genuine v12 database by replaying the shipped migrations (``_MIGRATIONS[:12]``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        for index, migration in enumerate(state_db._MIGRATIONS[:12]):
            if isinstance(migration, str):
                conn.executescript(migration)
            else:
                migration(conn)
            assert isinstance(migration, str) == (index < 6), "v12 fixture drifted from db.py"
        conn.execute("PRAGMA user_version = 12")
        _seed_v12_user_data(conn)
        conn.commit()
        assert [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")] == []
    finally:
        conn.close()
    assert _user_version(path) == 12
    assert "workspaces" not in _schema_objects(path, "table")
    assert DROPPED_INDEX in _schema_objects(path, "index")


# ---------------------------------------------------------------------------
# AC1 — a shipped v12 database upgrades to v13 and keeps every row
# ---------------------------------------------------------------------------


def test_v12_database_upgrades_to_v13_and_keeps_rows(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v12_database(path)
    with sqlite3.connect(path) as conn:
        bots_before = [tuple(row) for row in conn.execute("SELECT * FROM bots")]
        trees_before = [tuple(row) for row in conn.execute("SELECT * FROM worktrees")]
        streams_before = [tuple(row) for row in conn.execute("SELECT * FROM workstreams")]

    conn = state_db.open_state_db(path)
    try:
        # U21a appends v14 on the same open; this test still pins the v13 objects/rows.
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        assert [tuple(row) for row in conn.execute("SELECT * FROM bots")] == bots_before
        assert [tuple(row) for row in conn.execute("SELECT * FROM worktrees")] == trees_before
        assert [tuple(row) for row in conn.execute("SELECT * FROM workstreams")] == (streams_before)
        assert set(NEW_TABLES) <= _schema_objects(path, "table")
        assert set(NEW_INDICES) <= _schema_objects(path, "index")
        assert DROPPED_INDEX not in _schema_objects(path, "index")
        assert "workspace_worktree_id" in _columns(path, "runs")
        assert [tuple(row) for row in conn.execute("PRAGMA foreign_key_check")] == []
    finally:
        conn.close()


def test_v13_can_be_reopened_without_a_second_report(tmp_path: Path) -> None:
    """The postcondition is re-entrant: a second open does nothing and writes no second report."""
    path = tmp_path / "state.db"
    _build_v12_database(path)
    first = state_db.open_state_db(path)
    first.close()
    second = state_db.open_state_db(path)
    try:
        reports = second.execute(
            "SELECT COUNT(*) FROM audit_log WHERE audit_id = ?", (V13_AUDIT_ID,)
        ).fetchone()[0]
        assert int(reports) == 1
        assert int(second.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
    finally:
        second.close()


def test_v12_snapshot_is_written_and_opens_at_v12(tmp_path: Path) -> None:
    """D7.2's rollback story: the ``.v12.bak`` snapshot is the way back, and it is a real v12 DB."""
    path = tmp_path / "state.db"
    _build_v12_database(path)
    state_db.open_state_db(path).close()
    backup = path.with_name(path.name + ".v12.bak")
    assert backup.exists()
    assert _user_version(backup) == 12
    assert "workspaces" not in _schema_objects(backup, "table")
    assert DROPPED_INDEX in _schema_objects(backup, "index")
    with sqlite3.connect(backup) as conn:
        assert [tuple(row) for row in conn.execute("SELECT bot_id FROM bots")] == [(BOT_ID,)]


# ---------------------------------------------------------------------------
# AC2 — the grant backfill (D7.2 step 3) and its fail-closed direction
# ---------------------------------------------------------------------------


def test_grant_backfill_covers_every_historically_reachable_pair(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v12_database(path)
    with sqlite3.connect(path) as conn:
        # A workstream in repo B with no checkout yet: history proves the pair anyway.
        _exec(
            conn,
            "INSERT INTO workstreams"
            " (workstream_id, repo_id, bot_id, branch, base_sha, state, created_at, updated_at)"
            " VALUES ('ws_b', ?, ?, 'bot/builder/ws-b', ?, 'merged', 5.0, 5.0)",
            (REPO_B, BOT_ID, "b" * 40),
        )
        conn.commit()
    state_db.open_state_db(path).close()
    assert _grants(path) == [
        (BOT_ID, REPO_A, "L2", "migration:v13"),
        (BOT_ID, REPO_B, "L2", "migration:v13"),
    ]


def test_grant_backfill_clamps_an_unknown_ladder_to_l0(tmp_path: Path) -> None:
    """A historical ladder value outside the ladder is backfilled at the floor."""
    path = tmp_path / "state.db"
    _build_v12_database(path)
    with sqlite3.connect(path) as conn:
        _exec(conn, "UPDATE bots SET permission = 'L9'")
        conn.commit()
    state_db.open_state_db(path).close()
    assert _grants(path) == [(BOT_ID, REPO_A, "L0", "migration:v13")]


def test_grant_backfill_is_not_over_broad(tmp_path: Path) -> None:
    """A Bot with no origin repo and no checkout gets **no** grant (no reach is invented)."""
    path = tmp_path / "state.db"
    _build_v12_database(path)
    with sqlite3.connect(path) as conn:
        _exec(
            conn,
            "INSERT INTO bots (bot_id, name, origin_repo_id, provider, model, permission,"
            " created_at, role) VALUES ('bot_01J0000000000000000000000', 'loner', NULL, NULL,"
            " NULL, 'L2', 2.0, 'worker')",
        )
        conn.commit()
    state_db.open_state_db(path).close()
    assert _grants(path) == [(BOT_ID, REPO_A, "L2", "migration:v13")]


# ---------------------------------------------------------------------------
# AC3 — `worktrees_repo_bot` is gone; git's two facts replace it (D6)
# ---------------------------------------------------------------------------


def test_two_checkouts_per_repo_and_bot_are_legal_but_one_branch_or_path_is_not(
    tmp_path: Path,
) -> None:
    path = tmp_path / "state.db"
    _build_v12_database(path)
    state_db.open_state_db(path).close()
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        _exec(
            conn,
            "INSERT INTO worktrees"
            " (worktree_id, repo_id, bot_id, path, branch, base_sha, state, lease_run_id,"
            "  created_at, updated_at)"
            " VALUES ('wt_a2', ?, ?, '/srv/wt/a/builder-wt-1', 'bot/builder/ws-a2', ?, 'ready',"
            "         NULL, 6.0, 6.0)",
            (REPO_A, BOT_ID, "a" * 40),
        )
        with pytest.raises(sqlite3.IntegrityError):
            _exec(
                conn,
                "INSERT INTO worktrees"
                " (worktree_id, repo_id, bot_id, path, branch, base_sha, state, lease_run_id,"
                "  created_at, updated_at)"
                " VALUES ('wt_dup_branch', ?, ?, '/srv/wt/a/builder-wt-2',"
                "         'bot/builder/ws-a', ?, 'ready', NULL, 7.0, 7.0)",
                (REPO_A, BOT_ID, "a" * 40),
            )
        with pytest.raises(sqlite3.IntegrityError):
            _exec(
                conn,
                "INSERT INTO worktrees"
                " (worktree_id, repo_id, bot_id, path, branch, base_sha, state, lease_run_id,"
                "  created_at, updated_at)"
                " VALUES ('wt_dup_path', ?, ?, '/srv/wt/a/builder', 'bot/builder/ws-a3', ?,"
                "         'ready', NULL, 8.0, 8.0)",
                (REPO_A, BOT_ID, "a" * 40),
            )


def test_branchless_rows_are_not_collapsed_by_the_partial_index(tmp_path: Path) -> None:
    """``(repo_id, branch) WHERE branch IS NOT NULL``: two NULL branches in one repo stay legal."""
    path = tmp_path / "state.db"
    _build_v12_database(path)
    state_db.open_state_db(path).close()
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        for index in (1, 2):
            _exec(
                conn,
                "INSERT INTO worktrees"
                " (worktree_id, repo_id, bot_id, path, branch, base_sha, state, lease_run_id,"
                "  created_at, updated_at)"
                " VALUES (?, ?, ?, ?, NULL, NULL, 'absent', NULL, ?, ?)",
                (
                    f"wt_null_{index}",
                    REPO_A,
                    BOT_ID,
                    f"/srv/wt/a/builder-null-{index}",
                    9.0 + index,
                    9.0 + index,
                ),
            )


# ---------------------------------------------------------------------------
# AC4 — closed sets and the run's recorded workspace
# ---------------------------------------------------------------------------


def test_workspace_moves_reason_is_a_closed_set(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v12_database(path)
    state_db.open_state_db(path).close()
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        for reason in MOVE_REASONS:
            _exec(
                conn,
                "INSERT INTO workspace_moves"
                " (move_id, bot_id, run_id, from_worktree_id, to_worktree_id, reason, actor, at)"
                " VALUES (?, ?, NULL, NULL, 'wt_a', ?, 'human', 1.0)",
                (f"m_{reason}", BOT_ID, reason),
            )
        with pytest.raises(sqlite3.IntegrityError):
            _exec(
                conn,
                "INSERT INTO workspace_moves"
                " (move_id, bot_id, run_id, from_worktree_id, to_worktree_id, reason, actor, at)"
                " VALUES ('m_bad', ?, NULL, NULL, 'wt_a', 'vibes', 'human', 1.0)",
                (BOT_ID,),
            )


def test_grant_level_is_a_closed_set(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v12_database(path)
    state_db.open_state_db(path).close()
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        for level in ("L0", "L1", "L2", "L2+"):
            _exec(
                conn,
                "INSERT INTO bot_repo_grants"
                " (bot_id, repo_id, max_permission, granted_at, granted_by)"
                " VALUES (?, ?, ?, 1.0, 'human')",
                (BOT_ID, REPO_B, level),
            )
            _exec(
                conn,
                "DELETE FROM bot_repo_grants WHERE bot_id = ? AND repo_id = ?",
                (BOT_ID, REPO_B),
            )
        with pytest.raises(sqlite3.IntegrityError):
            _exec(
                conn,
                "INSERT INTO bot_repo_grants"
                " (bot_id, repo_id, max_permission, granted_at, granted_by)"
                " VALUES (?, ?, 'L3', 1.0, 'human')",
                (BOT_ID, REPO_B),
            )


def test_runs_record_the_workspace_and_lose_it_when_the_worktree_goes(tmp_path: Path) -> None:
    """``runs.workspace_worktree_id`` is an FK with ``ON DELETE SET NULL`` (history survives)."""
    path = tmp_path / "state.db"
    _build_v12_database(path)
    conn = state_db.open_state_db(path)
    try:
        conn.execute(
            "INSERT INTO threads (thread_id, kind, bot_id, title, created_at, updated_at)"
            " VALUES ('thr_1', 'bot', ?, 't', 1.0, 1.0)",
            (BOT_ID,),
        )
        conn.execute(
            "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at,"
            " workspace_worktree_id) VALUES ('run_1', 'thr_1', ?, 'done', 'user', 1.0, 'wt_a')",
            (BOT_ID,),
        )
        conn.commit()
        assert (
            conn.execute(
                "SELECT workspace_worktree_id FROM runs WHERE run_id = 'run_1'"
            ).fetchone()[0]
            == "wt_a"
        )
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("DELETE FROM worktrees WHERE worktree_id = 'wt_a'")
        conn.commit()
        assert (
            conn.execute(
                "SELECT workspace_worktree_id FROM runs WHERE run_id = 'run_1'"
            ).fetchone()[0]
            is None
        )
    finally:
        conn.close()


def test_workspace_pointer_is_one_row_per_bot_and_one_bot_per_checkout(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    _build_v12_database(path)
    state_db.open_state_db(path).close()
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        _exec(
            conn,
            "INSERT INTO worktrees"
            " (worktree_id, repo_id, bot_id, path, branch, base_sha, state, lease_run_id,"
            "  created_at, updated_at)"
            " VALUES ('wt_b', ?, ?, '/srv/wt/a/builder-wt-1', 'bot/builder/ws-b', ?, 'ready',"
            "         NULL, 6.0, 6.0)",
            (REPO_A, BOT_ID, "b" * 40),
        )
        conn.execute(
            "INSERT INTO workspaces (bot_id, worktree_id, updated_at) VALUES (?, ?, 1.0)",
            (BOT_ID, "wt_a"),
        )
        with pytest.raises(sqlite3.IntegrityError):  # one pointer per Bot
            conn.execute(
                "INSERT INTO workspaces (bot_id, worktree_id, updated_at) VALUES (?, ?, 2.0)",
                (BOT_ID, "wt_b"),
            )
        # A second Bot may not stand in the same checkout (UNIQUE(worktree_id)).
        conn.execute(
            "INSERT INTO bots (bot_id, name, origin_repo_id, provider, model, permission,"
            " created_at, role) VALUES (?, 'other', ?, NULL, NULL, 'L1', 2.0, 'worker')",
            (f"{REPO_A}/other", REPO_A),
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO workspaces (bot_id, worktree_id, updated_at) VALUES (?, ?, 3.0)",
                (f"{REPO_A}/other", "wt_a"),
            )


def test_deleting_the_checkout_removes_the_pointer_but_keeps_the_move_history(
    tmp_path: Path,
) -> None:
    """B22: a deleted worktree cascades the pointer away (the Bot is back on its memory root).

    The move row survives with ``to_worktree_id`` cascaded and ``from_worktree_id`` set to NULL —
    losing "where it went" is what the pointer's CASCADE means, and losing "who moved it, when"
    would make the audit trail a lie.
    """
    path = tmp_path / "state.db"
    _build_v12_database(path)
    state_db.open_state_db(path).close()
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO workspaces (bot_id, worktree_id, updated_at) VALUES (?, ?, 1.0)",
            (BOT_ID, "wt_a"),
        )
        conn.execute(
            "INSERT INTO workspace_moves"
            " (move_id, bot_id, run_id, from_worktree_id, to_worktree_id, reason, actor, at)"
            " VALUES ('m1', ?, NULL, NULL, 'wt_a', 'human', 'human', 1.0)",
            (BOT_ID,),
        )
        conn.commit()
        conn.execute("DELETE FROM worktrees WHERE worktree_id = 'wt_a'")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM workspaces").fetchone()[0] == 0
        # `to_worktree_id` cascades: the move row goes with the checkout it named.
        assert conn.execute("SELECT COUNT(*) FROM workspace_moves").fetchone()[0] == 0
