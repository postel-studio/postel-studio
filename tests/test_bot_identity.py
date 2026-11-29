"""D04a AC1–AC7: global Bot identity, tombstones, rename/restore, provider migration.

Real SQLite files under ``tmp_path`` and a real per-test ``POSTEL_HOME`` (``state_home``); the
memory directory assertions look at the actual filesystem, not at a mock.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from postel_studio.domain.state import (
    ALREADY_EXISTS,
    INVALID_PARAMS,
    NOT_SUPPORTED,
    PROVIDER_ACP_LEGACY,
    StateError,
    bot_path_token,
    is_global_bot_id,
    is_legacy_bot_id,
    marker_bot_ulid,
    new_bot_id,
    provider_for_new_run,
)
from postel_studio.storage.db import BotStore, open_state_db
from postel_studio.storage.paths import (
    bot_memory_dir_for_id,
    bots_root,
    ensure_memory_space_for_id,
    worktree_dir_for_bot,
)

LEGACY_REPO = "0a1b2c3d4e5f"
LEGACY_ID = f"{LEGACY_REPO}/builder"


def _new_db(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


def _insert_legacy_bot(db: Path, bot_id: str, name: str, *, permission: str = "L1") -> None:
    """Write a v10-migrated legacy row directly (the shape the shipped migration produces)."""
    conn = open_state_db(db)
    try:
        # `origin_repo_id` stays NULL here: this fixture has no `repos` row, and the migration's
        # FK hint is independent of the id shape under test.
        conn.execute(
            "INSERT INTO bots (bot_id, name, permission, created_at) VALUES (?, ?, ?, ?)",
            (bot_id, name, permission, 100.0),
        )
        conn.commit()
    finally:
        conn.close()


def _row_count(db: Path, sql: str, params: tuple[object, ...] = ()) -> int:
    conn = open_state_db(db)
    try:
        return int(conn.execute(sql, params).fetchone()[0])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC1 — new Bots get a global id and a memory space
# ---------------------------------------------------------------------------


def test_new_bot_gets_a_global_ulid_id_and_memory_space(state_home: Path, tmp_path: Path) -> None:
    db = _new_db(tmp_path)
    with BotStore(db) as store:
        bot = store.create("builder")
        assert is_global_bot_id(bot.bot_id)
        assert bot.bot_id.startswith("bot_")
        assert len(bot.bot_id) == 30
        assert bot.name == "builder"
        assert bot.permission == "L1"
        assert bot.approval_mode == "ask"
        assert bot.color == "#6A6BF5"
        assert bot.deleted is False
        assert store.get_global(bot.bot_id) == bot
        # The id body is exactly the marker body G05 emits (doc 14 §2).
        assert marker_bot_ulid(bot.bot_id) == bot.bot_id[4:]
        memory = bot_memory_dir_for_id(bot.bot_id)
        assert memory.is_dir()
        assert memory.parent == bots_root()
        assert (memory / "charter.md").is_file()
        assert (memory / "memory").is_dir()
        assert (memory / "sessions").is_dir()
    # The id survives a reopen: identity, not process state.
    with BotStore(db) as reopened:
        assert reopened.get_global(bot.bot_id) == bot
    # Ids are never reused: a second create mints a different id even for the same name.
    with BotStore(db) as store2:
        other = store2.create("builder-two")
        assert other.bot_id != bot.bot_id
        assert is_global_bot_id(other.bot_id)


def test_new_bot_ids_are_deterministic_for_an_injected_clock() -> None:
    clock = 1_700_000_000_000
    first = new_bot_id(clock, b"\x00" * 10)
    second = new_bot_id(clock, b"\x00" * 10)
    assert first == second
    assert is_global_bot_id(first)
    assert new_bot_id(clock + 1, b"\x00" * 10) != first


# ---------------------------------------------------------------------------
# AC2 — legacy ids and paths are preserved; malformed ids never leak "" segments
# ---------------------------------------------------------------------------


def test_legacy_bot_id_and_memory_path_are_preserved(state_home: Path, tmp_path: Path) -> None:
    db = _new_db(tmp_path)
    _insert_legacy_bot(db, LEGACY_ID, "builder")
    ensure_memory_space_for_id(LEGACY_ID, "builder")
    with BotStore(db) as store:
        assert is_legacy_bot_id(LEGACY_ID)
        assert store.get_global(LEGACY_ID) is not None
        assert store.get(LEGACY_ID) is not None  # M3 read path keeps working
        roster = store.list_global()
        assert [bot.bot_id for bot in roster] == [LEGACY_ID]
        assert roster[0].origin_repo_id is None  # FK hint absent in this fixture
    # The memory path is the M3 layout, byte for byte: no migration, no charter move.
    assert bot_memory_dir_for_id(LEGACY_ID) == bots_root() / LEGACY_REPO / "builder"
    assert (bots_root() / LEGACY_REPO / "builder" / "charter.md").is_file()
    # The row was not rewritten by any read.
    assert _row_count(db, "SELECT COUNT(*) FROM bots WHERE bot_id = ?", (LEGACY_ID,)) == 1


def test_malformed_legacy_id_hashes_instead_of_leaking_an_empty_repo_segment(
    state_home: Path,
) -> None:
    # A Bot whose origin repo was deleted reads `repo_id=""` (D03 Q2). The path must still be a
    # single, stable directory under the bots root — never `bots//name`.
    malformed = "builder"
    path = bot_memory_dir_for_id(malformed)
    assert path.parent == bots_root()
    assert path.name.startswith("legacy-")
    assert bot_path_token(malformed) == path.name
    assert path == bot_memory_dir_for_id(malformed)  # stable across calls
    assert "" not in path.parts
    # Path traversal shapes are hashed, not spliced.
    for hostile in ("../escape", "/etc/passwd", "a/b/c", "   "):
        token = bot_path_token(hostile)
        assert "/" not in token and token.startswith("legacy-")
        assert bot_memory_dir_for_id(hostile).parent == bots_root()
    with pytest.raises(ValueError):
        bot_path_token("")
    with pytest.raises(ValueError):
        bot_memory_dir_for_id("")


def test_workspace_path_is_derived_from_the_bot_id(state_home: Path) -> None:
    global_id = "bot_01J8Z3K4M5N6P7Q8R9S0T1V2W3"
    assert is_global_bot_id(global_id)  # doc 14 §2's example id
    global_path = worktree_dir_for_bot(LEGACY_REPO, global_id)
    assert global_path.parent.name == LEGACY_REPO
    assert global_path.name == global_id.lower()
    # Legacy ids keep the M3 `(repo, name)` directory so an existing checkout is not orphaned.
    assert worktree_dir_for_bot(LEGACY_REPO, LEGACY_ID).name == "builder"
    with pytest.raises(ValueError):
        worktree_dir_for_bot("not-a-repo", global_id)


# ---------------------------------------------------------------------------
# AC3 — the global name is validated before any side effect
# ---------------------------------------------------------------------------


def test_duplicate_global_name_is_refused_before_any_side_effect(
    state_home: Path, tmp_path: Path
) -> None:
    db = _new_db(tmp_path)
    with BotStore(db) as store:
        store.create("builder")
        before = {entry.name for entry in bots_root().iterdir()}
        with pytest.raises(StateError) as captured:
            store.create("builder")
        assert captured.value.code == ALREADY_EXISTS
        # No row, no directory: the refusal happened before either side effect.
        assert _row_count(db, "SELECT COUNT(*) FROM bots") == 1
        assert {entry.name for entry in bots_root().iterdir()} == before


def test_case_only_duplicate_across_origin_repos_is_refused(
    state_home: Path, tmp_path: Path
) -> None:
    db = _new_db(tmp_path)
    # A hand-edited/legacy row with an uppercase name (the whitelist forbids it for new Bots, but
    # the DB's UNIQUE index is NOCASE and the global pre-check must agree with it).
    _insert_legacy_bot(db, "ffffffffffff/Legacy", "Legacy")
    with BotStore(db) as store:
        with pytest.raises(StateError) as captured:
            store.create("legacy")
        assert captured.value.code == ALREADY_EXISTS


def test_tombstoned_name_stays_occupied(state_home: Path, tmp_path: Path) -> None:
    db = _new_db(tmp_path)
    with BotStore(db) as store:
        bot = store.create("builder")
        store.tombstone(bot.bot_id)
        with pytest.raises(StateError) as captured:
            store.create("builder")
        assert captured.value.code == ALREADY_EXISTS
        assert store.list_global() == []  # roster excludes it
        assert store.get_global(bot.bot_id) is not None  # history includes it


def test_invalid_name_is_refused_before_the_filesystem(state_home: Path, tmp_path: Path) -> None:
    db = _new_db(tmp_path)
    with BotStore(db) as store:
        for bad in ("Builder", "9lives", "-lead", "", "x" * 33):
            with pytest.raises(StateError) as captured:
                store.create(bad)
            assert captured.value.code == INVALID_PARAMS
    assert not bots_root().exists()
    assert _row_count(db, "SELECT COUNT(*) FROM bots") == 0


def test_permission_is_validated_before_the_filesystem(state_home: Path, tmp_path: Path) -> None:
    db = _new_db(tmp_path)
    with BotStore(db) as store:
        with pytest.raises(StateError) as captured:
            store.create("builder", permission="L0")
        assert captured.value.code == NOT_SUPPORTED
        with pytest.raises(StateError) as captured:
            store.create("builder", permission="L9")
        assert captured.value.code == INVALID_PARAMS
    assert not bots_root().exists()


# ---------------------------------------------------------------------------
# AC4/AC5 — tombstones, rename, restore
# ---------------------------------------------------------------------------


def test_tombstone_excludes_from_roster_and_keeps_history(state_home: Path, tmp_path: Path) -> None:
    db = _new_db(tmp_path)
    with BotStore(db) as store:
        keep = store.create("keep")
        gone = store.create("gone")
        first = store.tombstone(gone.bot_id, at=111.0)
        second = store.tombstone(gone.bot_id, at=222.0)
        assert first is not None and second is not None
        deleted = store.get_global(gone.bot_id)
        assert deleted is not None and deleted.deleted_at == 111.0  # first timestamp wins
        assert [bot.bot_id for bot in store.list_global()] == [keep.bot_id]
        assert {bot.bot_id for bot in store.list_global(include_deleted=True)} == {
            keep.bot_id,
            gone.bot_id,
        }


def test_tombstone_is_idempotent_and_restore_clears_it(state_home: Path, tmp_path: Path) -> None:
    db = _new_db(tmp_path)
    with BotStore(db) as store:
        bot = store.create("builder")
        store.tombstone(bot.bot_id)
        restored = store.restore(bot.bot_id)
        assert restored is not None and restored.deleted is False
        assert [item.bot_id for item in store.list_global()] == [bot.bot_id]
        assert store.restore(bot.bot_id) == restored  # idempotent
        assert store.restore("bot_doesnotexist000000000000000000") is None


def test_rename_keeps_the_id_and_refuses_global_collision(state_home: Path, tmp_path: Path) -> None:
    db = _new_db(tmp_path)
    with BotStore(db) as store:
        first = store.create("alpha")
        second = store.create("beta")
        renamed = store.rename(first.bot_id, "gamma")
        assert renamed is not None
        assert renamed.bot_id == first.bot_id  # identity is the id, never the name
        assert renamed.name == "gamma"
        assert store.find_by_name("gamma") is not None
        assert store.find_by_name("alpha") is None
        # Historical marker semantics: the marker body did not change with the name.
        assert marker_bot_ulid(renamed.bot_id) == marker_bot_ulid(first.bot_id)
        with pytest.raises(StateError) as captured:
            store.rename(first.bot_id, second.name)
        assert captured.value.code == ALREADY_EXISTS
        assert store.rename("bot_doesnotexist000000000000000000", "x") is None


def test_rename_to_the_same_name_is_a_no_op(state_home: Path, tmp_path: Path) -> None:
    db = _new_db(tmp_path)
    with BotStore(db) as store:
        bot = store.create("builder")
        assert store.rename(bot.bot_id, "builder") == bot
        connection = open_state_db(db)
        try:
            row = connection.execute(
                "SELECT name, created_at FROM bots WHERE bot_id = ?", (bot.bot_id,)
            ).fetchone()
        finally:
            connection.close()
        assert row is not None and row["name"] == "builder"


def test_rename_refuses_a_tombstoned_bot(state_home: Path, tmp_path: Path) -> None:
    db = _new_db(tmp_path)
    with BotStore(db) as store:
        bot = store.create("builder")
        store.tombstone(bot.bot_id)
        with pytest.raises(StateError) as captured:
            store.rename(bot.bot_id, "renamed")
        assert captured.value.code == INVALID_PARAMS
        # The deleted Bot keeps the identity history renders (doc 14 §5.1).
        after = store.get_global(bot.bot_id)
        assert after is not None and after.name == "builder" and after.deleted


def test_bot_store_exposes_no_hard_delete() -> None:
    """AC6: the tombstone is the only deletion path; purge is future explicit tooling."""
    assert not hasattr(BotStore, "delete")
    assert not hasattr(BotStore, "purge")
    assert not hasattr(BotStore, "hard_delete")
    source = Path("src/postel_studio/storage/db.py").read_text(encoding="utf-8")
    assert "DELETE FROM bots" not in source


# ---------------------------------------------------------------------------
# AC7 — provider migration for new runs
# ---------------------------------------------------------------------------


def test_acp_legacy_provider_maps_to_the_native_provider_for_new_runs() -> None:
    configured = {"configured_provider": "openai", "configured_model": "gpt-5"}
    assert provider_for_new_run(PROVIDER_ACP_LEGACY, None, **configured) == ("openai", "gpt-5")
    assert provider_for_new_run(None, None, **configured) == ("openai", "gpt-5")
    # A declared native provider/model is kept verbatim.
    assert provider_for_new_run("anthropic", "claude-x", **configured) == ("anthropic", "claude-x")
    # A non-string model is never coerced out of an arbitrary type.
    assert provider_for_new_run("anthropic", 42, **configured) == ("anthropic", None)
    with pytest.raises(ValueError):
        provider_for_new_run(None, None, configured_provider="  ", configured_model=None)


def test_stored_provider_is_not_rewritten_for_history(state_home: Path, tmp_path: Path) -> None:
    """D4: the mapping is read-time; a historical row keeps saying `acp-legacy`."""
    db = _new_db(tmp_path)
    conn = open_state_db(db)
    try:
        conn.execute(
            "INSERT INTO bots (bot_id, name, provider, permission, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (LEGACY_ID, "builder", PROVIDER_ACP_LEGACY, "L1", 100.0),
        )
        conn.commit()
    finally:
        conn.close()
    with BotStore(db) as store:
        bot = store.get_global(LEGACY_ID)
        assert bot is not None and bot.provider == PROVIDER_ACP_LEGACY
        assert provider_for_new_run(
            bot.provider, bot.model, configured_provider="openai", configured_model="gpt-5"
        ) == ("openai", "gpt-5")
        # Reading did not rewrite the row.
        assert _row_count(db, "SELECT COUNT(*) FROM bots WHERE provider = 'acp-legacy'") == 1
