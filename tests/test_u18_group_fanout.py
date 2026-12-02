"""U18 · a group message is a **broadcast** unless you name someone.

The user's rule, in their words: 「如果是@某一个，就是单独响应，如果是不@，就直接全部人都要相应，
你看看 Rakazo 怎么做的群聊就知道了」.

The page had been resolving every group message to the group's **first** member, so 「你们好」
got one answer and the chat read like a private one. The kernel only ever accepted a single
`botId`, so the fix is an additive `botIds` on `thread.send`: one user message, N runs.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from postel_studio.domain.protocol import GROUP_FANOUT_MAX
from tests.d04_util import D04Env, make_bot, new_env


@pytest.fixture
def env(state_home: Any) -> Iterator[D04Env]:
    # Synchronous spawn: every run executes against the scripted factory, so nothing leaks into a
    # background thread (a `spawn=None` service would start a real executor and warn).
    built = new_env()
    try:
        yield built
    finally:
        built.close()


def _group(env_: D04Env, names: tuple[str, ...]) -> tuple[str, list[str]]:
    """A group chat with one Bot per name; returns `(groupId, botIds)`."""
    ids = [make_bot(env_, name) for name in names]
    group = env_.groups.create({"name": "team"})
    group_id = str(group["groupId"])
    env_.store.add_members(group_id, ids)
    return group_id, ids


def _send(env_: D04Env, thread_id: str, body: str, **extra: Any) -> dict[str, Any]:
    return env_.runs.send({"threadId": thread_id, "body": body, **extra})


def _thread_for(env_: D04Env, group_id: str) -> str:
    return str(env_.threads.create({"kind": "group", "groupId": group_id})["threadId"])


def _runs_for(env_: D04Env, thread_id: str) -> list[dict[str, Any]]:
    """Every run on this thread, read straight from the table (the store exposes no list)."""
    rows = env_.store._conn.execute(
        "SELECT run_id, bot_id, state FROM runs WHERE thread_id = ?", (thread_id,)
    ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# the rule
# ---------------------------------------------------------------------------


def test_a_group_message_with_no_mention_reaches_every_member(env: D04Env) -> None:
    """「你们好」 must fan out: one user message, one run per member."""
    group_id, bot_ids = _group(env, ("ada", "bob", "cleo"))
    thread_id = _thread_for(env, group_id)

    result = _send(env, thread_id, "你们好", botIds=bot_ids)

    assert len(result["runs"]) == 3
    assert {str(run["botId"]) for run in result["runs"]} == set(bot_ids)
    assert result["run"]["runId"] == result["runs"][0]["runId"], (
        "the legacy `run` key must still be the first one, for older clients"
    )
    # exactly ONE user message on the thread, however many Bots answer
    messages = env.store.list_messages_before(thread_id, before_seq=None, limit=50)[0]
    assert [m.role for m in messages] == ["user"]


def test_a_mention_narrows_the_fanout_to_that_bot(env: D04Env) -> None:
    """@ada → only ada answers, even though the group has three members."""
    group_id, bot_ids = _group(env, ("ada", "bob", "cleo"))
    thread_id = _thread_for(env, group_id)

    result = _send(env, thread_id, "@ada 你看一下", botIds=[bot_ids[1]], mentions=[bot_ids[1]])

    assert len(result["runs"]) == 1
    assert result["runs"][0]["botId"] == bot_ids[1]


def test_the_single_bot_id_still_works(env: D04Env) -> None:
    """Everything that already sent `botId` keeps working — this is additive."""
    group_id, bot_ids = _group(env, ("ada", "bob"))
    thread_id = _thread_for(env, group_id)

    result = _send(env, thread_id, "只发给你", botId=bot_ids[0])

    assert len(result["runs"]) == 1
    assert result["run"]["botId"] == bot_ids[0]


def test_duplicate_ids_are_collapsed_and_order_is_kept(env: D04Env) -> None:
    """The same Bot answering twice to one message is noise, not a feature."""
    group_id, bot_ids = _group(env, ("ada", "bob"))
    thread_id = _thread_for(env, group_id)

    result = _send(env, thread_id, "hi", botIds=[bot_ids[1], bot_ids[0], bot_ids[1]])

    assert [run["botId"] for run in result["runs"]] == [bot_ids[1], bot_ids[0]]


# ---------------------------------------------------------------------------
# the refusals: all-or-nothing
# ---------------------------------------------------------------------------


def test_a_group_with_too_many_members_is_refused(env: D04Env) -> None:
    """The cap keeps one message from becoming an unbounded burst of concurrent runs."""
    group_id, bot_ids = _group(env, ("ada",))
    thread_id = _thread_for(env, group_id)
    too_many = [bot_ids[0]] * (GROUP_FANOUT_MAX + 1)

    from postel_studio.api.frames import FrameError

    with pytest.raises(FrameError) as caught:
        _send(env, thread_id, "hi", botIds=too_many)
    assert "10" in str(caught.value) or "最多" in str(caught.value)


def test_an_unknown_bot_refuses_the_whole_send(env: D04Env) -> None:
    """Half a broadcast is worse than none: validate every target before writing anything."""
    group_id, bot_ids = _group(env, ("ada", "bob"))
    thread_id = _thread_for(env, group_id)

    from postel_studio.api.frames import FrameError

    with pytest.raises(FrameError):
        _send(env, thread_id, "hi", botIds=[bot_ids[0], "bot_does_not_exist"])

    assert _runs_for(env, thread_id) == [], "nothing may be written when a target is invalid"
    assert env.store.list_messages_before(thread_id, before_seq=None, limit=50)[0] == []


def test_a_busy_member_refuses_the_whole_send(env: D04Env) -> None:
    """`RUN_BUSY` for one member means the broadcast did not happen — and said nothing was sent."""
    group_id, bot_ids = _group(env, ("ada", "bob"))
    thread_id = _thread_for(env, group_id)
    env.store.insert_run(thread_id, bot_ids[0], origin="user", provider=None, model=None)

    from postel_studio.api.frames import FrameError

    with pytest.raises(FrameError) as caught:
        _send(env, thread_id, "hi", botIds=bot_ids)

    assert "RUN_BUSY" in repr(caught.value) or "回合" in str(caught.value)
    assert len(_runs_for(env, thread_id)) == 1, "only the pre-existing busy run exists"
    assert env.store.list_messages_before(thread_id, before_seq=None, limit=50)[0] == []


# ---------------------------------------------------------------------------
# a bot thread is not a group
# ---------------------------------------------------------------------------


def test_a_bot_thread_ignores_bot_ids_and_answers_as_itself(env: D04Env) -> None:
    """A private chat has one participant; a stray `botIds` must not turn it into a fan-out."""
    ada = make_bot(env, "ada")
    other = make_bot(env, "other")
    thread_id = str(env.threads.create({"kind": "bot", "botId": ada})["threadId"])

    result = _send(env, thread_id, "hi", botIds=[other])

    assert len(result["runs"]) == 1
    assert result["run"]["botId"] == ada
