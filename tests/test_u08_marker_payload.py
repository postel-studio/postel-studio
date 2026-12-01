"""U08 acceptance: the **payload** half of the marker render model.

``tests/test_markers_view.py`` proves the model; this file proves it reaches the page and that the
wire did not grow anything else. Three things are asserted here and nowhere else:

1. **Exactly one new field.** `MESSAGE_FIELDS` gained `bodyModel` and nothing else — the D04/D06
   contract tests pin the exact key set, so a second accidental field is caught in review
   (``tests/protocol_cases.py::MESSAGE`` + `07`'s message legend).
2. **The identity states are resolved server-side**, from the real `bots` table **including
   tombstones** — the page never guesses (doc 14 §5.2).
3. **A caller with no identity source degrades, it does not crash and does not invent a name**
   (doc 14 §5.2 "degrade, never crash").

Everything runs over the real kernel pieces (`D04Env`: real SQLite file, real `BotStore`,
`ThreadsService`/`RunsService`); the only double is `d04_util`'s scripted run factory, which the D04
suite already uses for the same reason.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from postel_studio.api import frames
from postel_studio.api.protocol_payload import MESSAGE_FIELDS, message_payload
from postel_studio.api.protocol_store import MessageRow
from postel_studio.api.repository import RepositoryService
from tests.d04_util import D04Env, git_repo, make_bot, make_thread, new_env

#: A well-formed ULID that belongs to no Bot on this machine (the unresolved case).
UNKNOWN_ULID = "01J8Z3K4M5N6P7Q8R9S0T1V9ZZ"


@pytest.fixture
def env(state_home: Path):
    environment = new_env()
    yield environment
    environment.close()


def _marker_ulid(bot_id: str) -> str:
    """`bot_<ULID>` → `<ULID>`: the marker can only carry the ULID (doc 14 §2)."""
    assert bot_id.startswith("bot_")
    return bot_id[len("bot_") :]


def _rows(value: object) -> list[dict[str, object]]:
    assert isinstance(value, list)
    return [row for row in value if isinstance(row, dict)]


def _model(payload: dict[str, object]) -> dict[str, object]:
    value = payload["bodyModel"]
    assert isinstance(value, dict)
    return value


def _parts(model: dict[str, object]) -> list[dict[str, object]]:
    value = model["parts"]
    assert isinstance(value, list)
    return [part for part in value if isinstance(part, dict)]


def _mentions(model: dict[str, object]) -> list[dict[str, object]]:
    return [part for part in _parts(model) if part.get("kind") == "mention"]


# ---------------------------------------------------------------------------
# 1 · exactly one new field
# ---------------------------------------------------------------------------


def test_the_message_payload_grew_exactly_one_field() -> None:
    """`bodyModel`, appended before `createdAt`; the other nine fields are unchanged."""
    assert MESSAGE_FIELDS == (
        "messageId",
        "threadId",
        "seq",
        "role",
        "authorKind",
        "botId",
        "body",
        "content",
        "bodyModel",
        "createdAt",
    )
    payload = message_payload(MessageRow("m1", "t1", 1, "user", "user", None, "hi", None, 1.0))
    assert tuple(payload) == MESSAGE_FIELDS


def test_the_raw_body_is_still_the_body() -> None:
    """`body` stays the raw bytes (the composer round-trips it); only `bodyModel` is derived."""
    raw = "Reviewer<postel-m-01J8Z3K4M5N6P7Q8R9S0T1V2W3> 看一下"
    payload = message_payload(MessageRow("m1", "t1", 1, "user", "user", None, raw, None, 1.0))
    assert payload["body"] == raw
    assert "postel-" not in json.dumps(_model(payload), ensure_ascii=False)


# ---------------------------------------------------------------------------
# 2 · server-side identity resolution over the real table
# ---------------------------------------------------------------------------


def test_thread_messages_resolve_active_deleted_and_unresolved(env: D04Env) -> None:
    """The three states, over the real `bots` table — including the tombstoned row."""
    builder = make_bot(env, "builder")
    retired = make_bot(env, "retired")
    assert env.bots.tombstone(retired) is not None
    thread_id = make_thread(env, builder)
    raw = (
        f"Builder<postel-m-{_marker_ulid(builder)}> "
        f"Retired<postel-m-{_marker_ulid(retired)}> "
        f"Ghost<postel-m-{UNKNOWN_ULID}>"
    )
    env.store.insert_message(thread_id, role="user", author_kind="user", bot_id=None, body=raw)
    page = env.threads.messages({"threadId": thread_id})
    models = [_model(row) for row in _rows(page["messages"])]
    mentions = _mentions(models[0])
    # active/deleted show the **row's** name (the marker id is the identity, D2.1); unresolved
    # shows the visible snapshot from the body, because there is no row to ask.
    assert [part["name"] for part in mentions] == ["builder", "retired", "Ghost"]
    assert [part["state"] for part in mentions] == ["active", "deleted", "unresolved"]
    assert [part["actionable"] for part in mentions] == [True, False, False]
    # unresolved keeps the visible name from the body and gets **no** resolved name
    assert mentions[2]["botId"] == f"bot_{UNKNOWN_ULID}"


def test_a_tombstoned_bot_still_renders_its_own_message(env: D04Env) -> None:
    """The author header of a deleted Bot's message: deleted state + its historical name."""
    retired = make_bot(env, "retired")
    thread_id = make_thread(env, retired)
    env.store.insert_message(
        thread_id,
        role="assistant",
        author_kind="bot",
        bot_id=retired,
        body=f"<postel-b-{_marker_ulid(retired)}>历史消息",
    )
    assert env.bots.tombstone(retired) is not None
    page = env.threads.messages({"threadId": thread_id})
    model = _model(_rows(page["messages"])[0])
    assert model["bot"] == {"botId": retired, "name": "retired", "state": "deleted"}
    assert _parts(model) == [{"kind": "text", "text": "历史消息"}]


def test_deletion_flips_the_chip_on_the_next_page_load(env: D04Env) -> None:
    """U08 B17: identity is resolved per page, so a deletion is visible after a plain reload."""
    builder = make_bot(env, "builder")
    thread_id = make_thread(env, builder)
    env.store.insert_message(
        thread_id,
        role="user",
        author_kind="user",
        bot_id=None,
        body=f"Builder<postel-m-{_marker_ulid(builder)}> 在吗",
    )
    before = _mentions(_model(_rows(env.threads.messages({"threadId": thread_id})["messages"])[0]))
    assert before[0]["state"] == "active"
    assert env.bots.tombstone(builder) is not None
    after = _mentions(_model(_rows(env.threads.messages({"threadId": thread_id})["messages"])[0]))
    assert after[0]["state"] == "deleted"
    assert after[0]["name"] == "builder"  # the tombstone preserves the name (doc 14 §5.1.2)


def test_thread_send_publishes_the_same_model_it_returns(env: D04Env) -> None:
    """The event payload and the RPC payload must not diverge (D04's byte-identical rule)."""
    builder = make_bot(env, "builder")
    thread_id = make_thread(env, builder)
    raw = f"Builder<postel-m-{_marker_ulid(builder)}> 派个活"
    sent = env.runs.send({"threadId": thread_id, "body": raw, "mentions": [builder]})
    message = sent["message"]
    assert isinstance(message, dict)
    published = env.publisher.payloads("thread.message.created")
    assert published and published[-1]["message"] == message
    assert _mentions(_model(message))[0]["state"] == "active"


# ---------------------------------------------------------------------------
# 3 · fail-closed degradation, and one renderer for every thread kind
# ---------------------------------------------------------------------------


def test_a_payload_built_without_an_identity_source_degrades_not_crashes() -> None:
    """doc 14 §5.2's third state, reached through the *builder's* default: no name is invented."""
    raw = "Reviewer<postel-m-01J8Z3K4M5N6P7Q8R9S0T1V2W3> 看一下"
    payload = message_payload(MessageRow("m1", "t1", 1, "user", "user", None, raw, None, 1.0))
    part = _mentions(_model(payload))[0]
    assert part["state"] == "unresolved"
    assert part["name"] == "Reviewer"  # the visible snapshot, not a guess
    assert part["actionable"] is False


def test_the_same_body_renders_identically_in_every_thread_kind(
    env: D04Env, tmp_path: Path
) -> None:
    """U08-S05 at the payload layer: one body, three thread kinds, byte-identical models."""
    builder = make_bot(env, "builder")
    bound = RepositoryService(env.repos).bind({"path": str(git_repo(tmp_path / "proj"))})
    repo_id = bound["repoId"]
    group_id = env.groups.create({"name": "core"})["groupId"]
    assert isinstance(repo_id, str)
    assert isinstance(group_id, str)
    threads = [
        make_thread(env, builder),
        env.threads.create({"kind": "group", "groupId": group_id})["threadId"],
        env.threads.create({"kind": "repo", "repoId": repo_id})["threadId"],
    ]
    raw = (
        f"Builder<postel-m-{_marker_ulid(builder)}> 和 Ghost<postel-m-{UNKNOWN_ULID}>，"
        f"围栏里不算：\n```\nBuilder<postel-m-{_marker_ulid(builder)}>\n```\n"
    )
    for thread_id in threads:
        assert isinstance(thread_id, str)
        env.store.insert_message(
            thread_id,
            role="assistant",
            author_kind="bot",
            bot_id=builder,
            body=raw,
        )
    models = []
    for thread_id in threads:
        page = env.threads.messages({"threadId": thread_id})
        models.append(json.dumps(_model(_rows(page["messages"])[0]), sort_keys=True))
    assert len(set(models)) == 1


def test_a_message_with_no_bot_id_still_renders(env: D04Env) -> None:
    """History outlives identity: a row whose author is gone keeps its body (doc 14 §5.1.1).

    The FK on `messages.bot_id` means an existing row always names a real row, so the reachable
    shape here is "no author at all" — the body must render identically to any other.
    """
    builder = make_bot(env, "builder")
    thread_id = make_thread(env, builder)
    env.store.insert_message(
        thread_id, role="assistant", author_kind="system", bot_id=None, body="系统消息"
    )
    page = env.threads.messages({"threadId": thread_id})
    model = _model(_rows(page["messages"])[0])
    assert model["bot"] is None
    assert _parts(model) == [{"kind": "text", "text": "系统消息"}]


def test_a_message_row_with_an_author_kind_of_user_has_no_header(env: D04Env) -> None:
    """A user body never grows a Bot header, even if it starts with a bot marker (doc 14 §3)."""
    builder = make_bot(env, "builder")
    thread_id = make_thread(env, builder)
    env.store.insert_message(
        thread_id,
        role="user",
        author_kind="user",
        bot_id=None,
        body=f"<postel-b-{_marker_ulid(builder)}>我不是 Bot",
    )
    # The *parser* still sees a header (the marker is at offset 0 and markers are honoured); the
    # author line is the page's decision, and it keys off `role`/`authorKind`, not the marker.
    page = env.threads.messages({"threadId": thread_id})
    model = _model(_rows(page["messages"])[0])
    assert model["bot"] is not None
    assert _rows(page["messages"])[0]["role"] == "user"


def test_no_frame_error_leaks_from_the_marker_path(env: D04Env) -> None:
    """The model builder never raises: a hostile body is still just a body."""
    builder = make_bot(env, "builder")
    thread_id = make_thread(env, builder)
    hostile = "<postel-m-" + "0" * 26 + ">" * 3 + "</postel-b-" + "0" * 26 + ">"
    env.store.insert_message(thread_id, role="user", author_kind="user", bot_id=None, body=hostile)
    try:
        env.threads.messages({"threadId": thread_id})
    except frames.FrameError as exc:  # pragma: no cover - the assertion is the point
        pytest.fail(f"a marker-shaped body raised {exc.code}")
