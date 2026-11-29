"""D04a AC12: `permission` is validated at the domain boundary with existing 07 §1.3 codes.

The M4 new-Bot dialog (prototype `#nb-perm`, D29 parity) offers exactly `L1 / L2 / L2+`; the
update path keeps `L0` assignable so existing M3 Bots stay editable. No new error code exists:
`INVALID_PARAMS` and `NOT_SUPPORTED` are the ones 07 §1.3 already registers.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from postel_studio.domain.state import (
    INVALID_PARAMS,
    M4_EDITABLE_PERMISSIONS,
    M4_NEW_BOT_PERMISSIONS,
    NOT_SUPPORTED,
    StateError,
    permission_write_error_code,
    require_permission,
)
from postel_studio.storage.db import BotStore, open_state_db

ALL_LADDER_VALUES = ("L0", "L1", "L2", "L2+")


def _db(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


def test_m4_create_set_is_frozen() -> None:
    assert frozenset({"L1", "L2", "L2+"}) == M4_NEW_BOT_PERMISSIONS
    assert frozenset({"L0", "L1", "L2", "L2+"}) == M4_EDITABLE_PERMISSIONS
    for value in ("L1", "L2", "L2+"):
        assert permission_write_error_code(value, creating=True) is None
        assert permission_write_error_code(value, creating=False) is None


def test_l0_is_refused_at_create_but_accepted_at_update(state_home: Path, tmp_path: Path) -> None:
    assert permission_write_error_code("L0", creating=True) == NOT_SUPPORTED
    assert permission_write_error_code("L0", creating=False) is None
    db = _db(tmp_path)
    with BotStore(db) as store:
        with pytest.raises(StateError) as captured:
            store.create("builder", permission="L0")
        assert captured.value.code == NOT_SUPPORTED
        bot = store.create("builder", permission="L1")
        # The update path still accepts L0 (an existing M3 Bot must stay editable)...
        updated = store.set_permission(bot.bot_id, "L0")
        assert updated is not None and updated.permission == "L0"
        # ...but refuses L3/L4 at the same boundary.
        with pytest.raises(StateError) as captured:
            store.set_permission(bot.bot_id, "L3")
        assert captured.value.code == NOT_SUPPORTED
        assert store.get_global(bot.bot_id) is not None
        assert store.get_global(bot.bot_id).permission == "L0"  # type: ignore[union-attr]


def test_l3_and_l4_map_to_not_supported() -> None:
    for value in ("L3", "L4"):
        assert permission_write_error_code(value, creating=True) == NOT_SUPPORTED
        assert permission_write_error_code(value, creating=False) == NOT_SUPPORTED
        with pytest.raises(StateError) as captured:
            require_permission(value, creating=False)
        assert captured.value.code == NOT_SUPPORTED


@pytest.mark.parametrize("value", ["l1", "L9", "", "L2 +", "  L1  ", 42, None, ["L1"], True])
def test_unknown_permission_maps_to_invalid_params(value: object) -> None:
    assert permission_write_error_code(value, creating=True) == INVALID_PARAMS
    assert permission_write_error_code(value, creating=False) == INVALID_PARAMS
    with pytest.raises(StateError) as captured:
        require_permission(value, creating=True)
    assert captured.value.code == INVALID_PARAMS


def test_require_permission_returns_the_plain_string() -> None:
    for value in ALL_LADDER_VALUES:
        assert require_permission(value, creating=False) == value
    assert require_permission("L2+", creating=True) == "L2+"


def test_the_refused_update_wrote_nothing(state_home: Path, tmp_path: Path) -> None:
    db = _db(tmp_path)
    with BotStore(db) as store:
        bot = store.create("builder", permission="L2")
        connection = open_state_db(db)
        try:
            before = connection.execute(
                "SELECT permission FROM bots WHERE bot_id = ?", (bot.bot_id,)
            ).fetchone()
        finally:
            connection.close()
        for refused in ("L3", "L4", "L9", "l1"):
            with pytest.raises(StateError):
                store.set_permission(bot.bot_id, refused)
        connection = open_state_db(db)
        try:
            after = connection.execute(
                "SELECT permission FROM bots WHERE bot_id = ?", (bot.bot_id,)
            ).fetchone()
        finally:
            connection.close()
        assert before is not None and after is not None
        assert before["permission"] == after["permission"] == "L2"


def test_no_db_check_for_permission(state_home: Path, tmp_path: Path) -> None:
    """doc 18 §2.2: the ladder stays in `domain/`; the column has no CHECK (D04a D7)."""
    db = _db(tmp_path)
    connection = open_state_db(db)
    try:
        sql = str(
            connection.execute("SELECT sql FROM sqlite_master WHERE name = 'bots'").fetchone()[0]
        )
        # A raw row with an invented permission is accepted by SQLite — which is exactly why the
        # domain boundary, not a CHECK, is the enforcement point.
        connection.execute(
            "INSERT INTO bots (bot_id, name, permission, created_at)"
            " VALUES ('legacy-raw', 'raw', 'L9', 1.0)"
        )
        connection.commit()
        row = connection.execute(
            "SELECT permission FROM bots WHERE bot_id = 'legacy-raw'"
        ).fetchone()
    finally:
        connection.close()
    assert "permission IN (" not in sql
    assert row is not None and row["permission"] == "L9"
    with pytest.raises(sqlite3.IntegrityError):
        # The name index, on the other hand, is real.
        connection = open_state_db(db)
        try:
            connection.execute(
                "INSERT INTO bots (bot_id, name, permission, created_at)"
                " VALUES ('legacy-raw2', 'raw', 'L1', 2.0)"
            )
        finally:
            connection.close()
