"""G05 storage-binding tests: the D03 tables behind the marker trust and tombstone rules.

This is the package's only IO boundary (``markers/store.py``), so these tests use a **real** SQLite
file built by the real v10 migration (``MarkersStore`` calls ``open_state_db``) — no mock of the
schema under test. The pure pipeline tests live in ``tests/test_markers.py``; here the question is
whether the Protocol implementations answer from the actual D03 rows:

- trust comes from ``remote_comment_refs`` (account + platform comment id, ``trusted = 1``);
- identity resolution includes tombstoned ``bots`` rows and returns ``None`` for unknown ids;
- the binding never rewrites a Bot row or a remote history row.
"""

from __future__ import annotations

import inspect
import re
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from postel_studio.markers import (
    BotState,
    CommentRef,
    MentionPart,
    MentionSegment,
    MessageDoc,
    RenderedMention,
    TextPart,
    parse_comment,
    render,
    serialize,
)
from postel_studio.markers import store as store_module
from postel_studio.markers.store import MarkersStore

BOT_A = "01J8Z3K4M5N6P7Q8R9S0T1V2W3"
BOT_B = "01J8Z3K4M5N6P7Q8R9S0T1V2W4"
BOT_C = "01J8Z3K4M5N6P7Q8R9S0T1V2W5"
ACCOUNT = "acct-github-1"
OTHER_ACCOUNT = "acct-github-2"
COMMENT = "platform-comment-1"


def _exec(db_path: Path, sql: str, params: tuple[object, ...]) -> None:
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(sql, params)
        connection.commit()
    finally:
        connection.close()


def _seed_account(db_path: Path, account_id: str = ACCOUNT, login: str = "octocat") -> None:
    _exec(
        db_path,
        "INSERT INTO remote_accounts"
        " (account_id, platform, login, token_ref, created_at)"
        " VALUES (?, 'github', ?, 'vault:github', 1000.0)",
        (account_id, login),
    )


def _seed_bot(db_path: Path, bot_id: str, name: str, deleted_at: float | None = None) -> None:
    _exec(
        db_path,
        "INSERT INTO bots (bot_id, name, created_at, deleted_at) VALUES (?, ?, 1000.0, ?)",
        (bot_id, name, deleted_at),
    )


def _seed_ref(
    db_path: Path,
    *,
    account_id: str = ACCOUNT,
    platform_comment_id: str = COMMENT,
    trusted: int = 1,
    ref_id: str = "ref-1",
) -> None:
    _exec(
        db_path,
        "INSERT INTO remote_comment_refs"
        " (ref_id, account_id, platform_comment_id, body_hash, trusted, created_at)"
        " VALUES (?, ?, ?, 'hash', ?, 1000.0)",
        (ref_id, account_id, platform_comment_id, trusted),
    )


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


@pytest.fixture
def store(db_path: Path) -> Iterator[MarkersStore]:
    markers = MarkersStore(db_path)  # creates + migrates the real v10 schema
    try:
        yield markers
    finally:
        markers.close()


# ---------------------------------------------------------------------------
# Trust: remote_comment_refs (doc 14 §4, G05 D5/D10)
# ---------------------------------------------------------------------------


def test_trust_comes_from_the_recorded_remote_comment_ref(
    db_path: Path, store: MarkersStore
) -> None:
    _seed_account(db_path)
    _seed_ref(db_path, trusted=1)
    body = serialize(
        MessageDoc(
            bot_id=BOT_A,
            parts=(TextPart("hi "), MentionPart(BOT_B, "Reviewer"), TextPart(" end")),
        )
    )
    assert store.is_trusted(account_id=ACCOUNT, platform_comment_id=COMMENT) is True
    parsed = parse_comment(store, CommentRef(ACCOUNT, COMMENT), body)
    assert parsed.bot is not None and parsed.bot.bot_id == BOT_A
    mentions = [segment for segment in parsed.segments if isinstance(segment, MentionSegment)]
    assert [(mention.bot_id, mention.visible_name) for mention in mentions] == [(BOT_B, "Reviewer")]
    rendered = render(parsed, store)
    chips = [part for part in rendered.parts if isinstance(part, RenderedMention)]
    assert [(chip.bot_id, chip.visible_name) for chip in chips] == [(BOT_B, "Reviewer")]


def test_an_untrusted_ref_and_a_missing_ref_are_both_untrusted(
    db_path: Path, store: MarkersStore
) -> None:
    _seed_account(db_path)
    _seed_ref(db_path, platform_comment_id="untrusted-comment", trusted=0)
    assert store.is_trusted(account_id=ACCOUNT, platform_comment_id="untrusted-comment") is False
    assert store.is_trusted(account_id=ACCOUNT, platform_comment_id="never-recorded") is False
    assert store.is_trusted(account_id=ACCOUNT, platform_comment_id="") is False
    assert store.is_trusted(account_id="", platform_comment_id=COMMENT) is False


def test_trust_is_scoped_to_the_account_and_the_comment_id(
    db_path: Path, store: MarkersStore
) -> None:
    _seed_account(db_path, ACCOUNT, "octocat")
    _seed_account(db_path, OTHER_ACCOUNT, "monalisa")
    _seed_ref(db_path, account_id=ACCOUNT, platform_comment_id=COMMENT, trusted=1, ref_id="ref-a")
    # The same platform comment id under a different account is a different reference.
    assert store.is_trusted(account_id=OTHER_ACCOUNT, platform_comment_id=COMMENT) is False
    assert store.is_trusted(account_id=ACCOUNT, platform_comment_id="other-comment") is False
    assert store.is_trusted(account_id=ACCOUNT, platform_comment_id=COMMENT) is True


def test_record_comment_ref_round_trips(db_path: Path, store: MarkersStore) -> None:
    _seed_account(db_path)
    ref_id = store.record_comment_ref(
        account_id=ACCOUNT,
        platform_comment_id=COMMENT,
        body_hash="sha256-body",
        trusted=True,
    )
    assert len(ref_id) == 26
    assert store.is_trusted(account_id=ACCOUNT, platform_comment_id=COMMENT) is True

    # trusted defaults to False: recording a comment is not the same act as trusting it.
    other = store.record_comment_ref(
        account_id=ACCOUNT, platform_comment_id="second-comment", body_hash="sha256-2"
    )
    assert other != ref_id
    assert store.is_trusted(account_id=ACCOUNT, platform_comment_id="second-comment") is False

    with pytest.raises(sqlite3.IntegrityError):
        _seed_ref(db_path, platform_comment_id=COMMENT, ref_id="duplicate-ref")


def test_record_comment_ref_validates_its_input(db_path: Path, store: MarkersStore) -> None:
    _seed_account(db_path)
    with pytest.raises(ValueError):
        store.record_comment_ref(account_id="", platform_comment_id=COMMENT, body_hash="h")
    with pytest.raises(ValueError):
        store.record_comment_ref(account_id=ACCOUNT, platform_comment_id="", body_hash="h")
    with pytest.raises(ValueError):
        store.record_comment_ref(account_id=ACCOUNT, platform_comment_id=COMMENT, body_hash="")
    with pytest.raises(TypeError):
        store.record_comment_ref(
            account_id=ACCOUNT,
            platform_comment_id=COMMENT,
            body_hash="h",
            trusted=1,  # type: ignore[arg-type]
        )


# ---------------------------------------------------------------------------
# Identity: bots including tombstones (doc 14 §5.2, D03 D9, G05 D6)
# ---------------------------------------------------------------------------


def test_tombstoned_bots_resolve_as_deleted_and_unknown_ids_unresolved(
    db_path: Path, store: MarkersStore
) -> None:
    _seed_bot(db_path, BOT_A, "builder")
    _seed_bot(db_path, BOT_B, "reviewer", deleted_at=2000.0)
    active = store.resolve(BOT_A)
    assert active is not None
    assert (active.bot_id, active.display_name, active.state) == (
        BOT_A,
        "builder",
        BotState.ACTIVE,
    )
    deleted = store.resolve(BOT_B)
    assert deleted is not None
    assert (deleted.bot_id, deleted.display_name, deleted.state) == (
        BOT_B,
        "reviewer",
        BotState.DELETED,
    )
    assert store.resolve(BOT_C) is None
    assert store.resolve("") is None


def test_the_service_never_rewrites_bots_or_remote_history(
    db_path: Path, store: MarkersStore
) -> None:
    _seed_account(db_path)
    _seed_ref(db_path, trusted=1)
    _seed_bot(db_path, BOT_A, "builder")
    _seed_bot(db_path, BOT_B, "reviewer", deleted_at=2000.0)
    before = _snapshot(db_path)

    body = serialize(
        MessageDoc(
            bot_id=BOT_A,
            parts=(TextPart("hi "), MentionPart(BOT_B, "Reviewer"), TextPart(" end")),
        )
    )
    rendered = render(parse_comment(store, CommentRef(ACCOUNT, COMMENT), body), store)
    assert rendered.bot is not None and rendered.bot.state is BotState.ACTIVE
    assert _snapshot(db_path) == before

    # The guarantee is structural too: the boundary module contains no UPDATE / DELETE statement.
    source = Path(inspect.getfile(store_module)).read_text(encoding="utf-8")
    assert re.search(r"\b(UPDATE|DELETE)\b", source) is None


def test_end_to_end_trusted_comment_renders_active_deleted_and_unresolved(
    db_path: Path, store: MarkersStore
) -> None:
    _seed_account(db_path)
    _seed_ref(db_path, trusted=1)
    _seed_bot(db_path, BOT_A, "active-bot")
    _seed_bot(db_path, BOT_B, "deleted-bot", deleted_at=2000.0)
    body = serialize(
        MessageDoc(
            bot_id=BOT_A,
            parts=(
                TextPart("hi "),
                MentionPart(BOT_B, "old-name"),
                TextPart(" and "),
                MentionPart(BOT_C, "unknown-name"),
                TextPart(" end"),
            ),
        )
    )
    rendered = render(parse_comment(store, CommentRef(ACCOUNT, COMMENT), body), store)
    assert rendered.bot is not None
    assert (rendered.bot.display_name, rendered.bot.state) == ("active-bot", BotState.ACTIVE)
    chips = [part for part in rendered.parts if isinstance(part, RenderedMention)]
    assert [(chip.bot_id, chip.state, chip.display_name, chip.actionable) for chip in chips] == [
        (BOT_B, BotState.DELETED, "deleted-bot", False),
        (BOT_C, BotState.UNRESOLVED, None, False),
    ]
    assert rendered.visible_text() == "hi deleted-bot and unknown-name end"


def _snapshot(db_path: Path) -> dict[str, list[tuple[object, ...]]]:
    connection = sqlite3.connect(db_path)
    try:
        return {
            table: connection.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in ("bots", "remote_comment_refs", "remote_accounts")
        }
    finally:
        connection.close()
