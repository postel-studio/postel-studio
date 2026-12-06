"""U23 · repository mention semantics + the ownership guard.

The user's ruling (2026-12-05, [M5-release](../../docs/design/issues/M5-release.md) §3):

* a **repo** conversation with no `@` is a **broadcast**: every Bot of that repository answers,
  one user message, one run each;
* every other surface (PR / issue / a private bot thread) must name **exactly one** Bot and never
  fans out.

The page already did the right thing; the kernel trusted it. These tests are the frame-layer
evidence that a crafted `thread.send` cannot broadcast outside a room, cannot reach a Bot that does
not belong to the conversation, and that nothing is written when either rule is broken.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from postel_studio.api.frames import FrameError
from postel_studio.domain.models import Repo, repo_id
from tests.d04_util import D04Env, make_bot, new_env


@pytest.fixture
def env(state_home: Any) -> Iterator[D04Env]:
    # Synchronous spawn: every run executes against the scripted factory, so nothing leaks into a
    # background thread (the same harness U18 uses).
    built = new_env()
    try:
        yield built
    finally:
        built.close()


# ---------------------------------------------------------------------------
# harness
# ---------------------------------------------------------------------------


def _group(env_: D04Env, names: tuple[str, ...]) -> tuple[str, list[str]]:
    """A group chat with one Bot per name; returns `(groupId, botIds)`."""
    ids = [make_bot(env_, name) for name in names]
    group = env_.groups.create({"name": "team"})
    group_id = str(group["groupId"])
    env_.store.add_members(group_id, ids)
    return group_id, ids


def _bind_repo(env_: D04Env, path: Path) -> str:
    """A bound repository row (the production `RepositoryService.bind` needs a real git repo;
    `repo.upsert` is the store API the same bind uses, so the FK and `originRepoId` are real)."""
    path.mkdir(parents=True, exist_ok=True)
    rid = repo_id(str(path))
    env_.repos.upsert(
        Repo(
            repo_id=rid,
            path=str(path),
            origin_url=None,
            default_branch="main",
            added_at=time.time(),
            origin_hash=None,
        )
    )
    return rid


def _repo_bot(env_: D04Env, name: str, rid: str) -> str:
    """A Bot bound to the repository (`bot.list {repoId}` will list it: `origin_repo_id`)."""
    payload = env_.bots_rpc.create({"name": name, "originRepoId": rid})
    bot_id = payload["botId"]
    assert isinstance(bot_id, str)
    return bot_id


def _thread(env_: D04Env, kind: str, target: str) -> str:
    field = {"group": "groupId", "repo": "repoId", "bot": "botId"}[kind]
    created = env_.threads.create({"kind": kind, field: target})
    thread_id = str(created["threadId"])
    return thread_id


def _send(env_: D04Env, thread_id: str, body: str, **extra: Any) -> dict[str, Any]:
    return env_.runs.send({"threadId": thread_id, "body": body, **extra})


def _code(call: Any) -> str:
    with pytest.raises(FrameError) as caught:
        call()
    return caught.value.code


def _runs_for(env_: D04Env, thread_id: str) -> list[dict[str, Any]]:
    """Every run on this thread, read straight from the table (the store exposes no list)."""
    rows = env_.store._conn.execute(
        "SELECT run_id, bot_id, state FROM runs WHERE thread_id = ?", (thread_id,)
    ).fetchall()
    return [dict(row) for row in rows]


def _messages_for(env_: D04Env, thread_id: str) -> list[Any]:
    return env_.store.list_messages_before(thread_id, before_seq=None, limit=50)[0]


def _assert_nothing_written(env_: D04Env, thread_id: str) -> None:
    assert _runs_for(env_, thread_id) == [], "a refused send must not leave a run row"
    assert _messages_for(env_, thread_id) == [], "a refused send must not leave a message row"


# ---------------------------------------------------------------------------
# a room (repo / group) may broadcast
# ---------------------------------------------------------------------------


def test_a_repo_message_with_no_mention_reaches_every_repo_bot(env: D04Env, tmp_path: Path) -> None:
    """The page's `botIds` (every repo Bot) is accepted: one user message, N runs."""
    rid = _bind_repo(env, tmp_path / "proj")
    ada = _repo_bot(env, "ada", rid)
    bob = _repo_bot(env, "bob", rid)
    thread_id = _thread(env, "repo", rid)

    result = _send(env, thread_id, "你们好", botIds=[ada, bob])

    assert len(result["runs"]) == 2
    assert {str(run["botId"]) for run in result["runs"]} == {ada, bob}
    assert result["run"]["runId"] == result["runs"][0]["runId"], (
        "the legacy `run` key must still be the first one, for older clients"
    )
    # exactly ONE user message, however many Bots answer
    assert [message.role for message in _messages_for(env, thread_id)] == ["user"]


def test_a_mention_narrows_a_repo_message_to_that_bot(env: D04Env, tmp_path: Path) -> None:
    """@bob on a repo thread: only bob answers, even though the repo has two Bots."""
    rid = _bind_repo(env, tmp_path / "proj")
    ada = _repo_bot(env, "ada", rid)
    bob = _repo_bot(env, "bob", rid)
    thread_id = _thread(env, "repo", rid)

    result = _send(env, thread_id, "@bob 你看一下", botIds=[bob], mentions=[bob])

    assert len(result["runs"]) == 1
    assert result["runs"][0]["botId"] == bob
    assert result["runs"][0]["botId"] != ada


# ---------------------------------------------------------------------------
# the refusals: nothing outside the room, nothing foreign, nothing written
# ---------------------------------------------------------------------------


def test_a_group_message_may_not_reach_a_non_member(env: D04Env) -> None:
    """A group's `botIds` naming a Bot outside the member list is a permission error."""
    group_id, bot_ids = _group(env, ("ada", "bob"))
    outsider = make_bot(env, "outsider")
    thread_id = _thread(env, "group", group_id)

    assert _code(lambda: _send(env, thread_id, "hi", botIds=[bot_ids[0], outsider])) == (
        "PERMISSION_DENIED"
    )
    _assert_nothing_written(env, thread_id)


def test_a_repo_message_may_not_reach_another_repos_bot(env: D04Env, tmp_path: Path) -> None:
    """`origin_repo_id` is the ownership fact: a Bot of another repo is foreign."""
    rid = _bind_repo(env, tmp_path / "proj-a")
    other_rid = _bind_repo(env, tmp_path / "proj-b")
    mine = _repo_bot(env, "mine", rid)
    foreign = _repo_bot(env, "foreign", other_rid)
    thread_id = _thread(env, "repo", rid)

    assert _code(lambda: _send(env, thread_id, "hi", botIds=[mine, foreign])) == (
        "PERMISSION_DENIED"
    )
    _assert_nothing_written(env, thread_id)


def test_only_a_room_may_broadcast(env: D04Env) -> None:
    """A `bot` (private) thread is not a room: two targets are refused, not fanned out."""
    ada = make_bot(env, "ada")
    other = make_bot(env, "other")
    thread_id = _thread(env, "bot", ada)

    assert _code(lambda: _send(env, thread_id, "hi", botIds=[ada, other])) == ("PERMISSION_DENIED")
    _assert_nothing_written(env, thread_id)


def test_the_legacy_single_bot_id_is_owned_too(env: D04Env) -> None:
    """The guard covers `botId`, not just `botIds`: the old field is not a back door."""
    group_id, bot_ids = _group(env, ("ada",))
    outsider = make_bot(env, "outsider")
    thread_id = _thread(env, "group", group_id)

    assert _code(lambda: _send(env, thread_id, "hi", botId=outsider)) == "PERMISSION_DENIED"
    assert bot_ids  # the group really has a member; the refused target is the outsider
    _assert_nothing_written(env, thread_id)


# ---------------------------------------------------------------------------
# the additive path: one target keeps working everywhere
# ---------------------------------------------------------------------------


def test_a_single_target_still_works_on_every_thread(env: D04Env, tmp_path: Path) -> None:
    """A single id is not a broadcast: group/repo/bot keep their old answer."""
    group_id, group_ids = _group(env, ("ada", "bob"))
    group_thread = _thread(env, "group", group_id)
    group_result = _send(env, group_thread, "只发给你", botIds=[group_ids[1]])
    assert [run["botId"] for run in group_result["runs"]] == [group_ids[1]]

    rid = _bind_repo(env, tmp_path / "proj")
    repo_ids = [_repo_bot(env, "repo-ada", rid), _repo_bot(env, "repo-bob", rid)]
    repo_thread = _thread(env, "repo", rid)
    repo_result = _send(env, repo_thread, "只发给你", botIds=[repo_ids[1]])
    assert [run["botId"] for run in repo_result["runs"]] == [repo_ids[1]]

    ada = make_bot(env, "solo")
    bot_thread = _thread(env, "bot", ada)
    bot_result = _send(env, bot_thread, "hi", botIds=[ada])
    assert [run["botId"] for run in bot_result["runs"]] == [ada]


def test_a_repeated_id_is_not_a_broadcast(env: D04Env) -> None:
    """Dedupe happens before the cardinality rule: the same Bot twice is one target."""
    ada = make_bot(env, "ada")
    thread_id = _thread(env, "bot", ada)

    result = _send(env, thread_id, "hi", botIds=[ada, ada])

    assert [run["botId"] for run in result["runs"]] == [ada]


# ---------------------------------------------------------------------------
# repository page: the label and the mention picker (U23 copy)
# ---------------------------------------------------------------------------


def _page() -> str:
    from postel_studio.api import errors
    from postel_studio.web import assets

    return assets.render_index(
        version="0.2.0",
        api_version="1",
        state_root="/tmp/state",
        handshake_ticket="t" * 64,
        ws_path="/gateway/x",
        error_text=errors.ERROR_TEXT,
        unknown_code_text=errors.UNKNOWN_CODE_TEXT,
    )


def _js(page: str) -> str:
    start = page.index("<script>") + len("<script>")
    end = page.index("</script>", start)
    return page[start:end]


def _function_source(js: str, name: str) -> str:
    """One function's source text, braces matched (the page is a string, not importable JS)."""
    start = js.index(f"function {name}(")
    brace = js.index("{", start)
    depth = 0
    for index in range(brace, len(js)):
        char = js[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return js[start : index + 1]
    raise AssertionError(f"{name} 的大括号没有闭合")


#: Runs the extracted `updateRouteLabel` against fake surfaces. `addressedBots` is stubbed with
#: the one behaviour the label depends on (mentions narrow, no mentions = every surface Bot).
_NODE_LABEL_HARNESS = r"""
let raw = "";
process.stdin.on("data", (chunk) => { raw += chunk; });
process.stdin.on("end", () => {
  const payload = JSON.parse(raw);
  function addressedBots(surface, mentions) {
    const ids = (mentions || []).map((mention) => mention.botId);
    if (!ids.length) { return surface.bots; }
    return surface.bots.filter((bot) => ids.indexOf(bot.botId) >= 0);
  }
  eval(payload.fn);
  const out = payload.cases.map((item) => {
    const surface = {
      kind: item.kind,
      route: { textContent: "", title: "" },
      mentions: item.mentions.map((botId) => ({ botId })),
      bots: item.bots
    };
    updateRouteLabel(surface);
    return surface.route.textContent;
  });
  process.stdout.write(JSON.stringify(out));
});
"""


def test_page_repo_route_label_names_the_repo_bots() -> None:
    """The repo branch exists in the page, and the picker lists only that repo's Bots.

    The picker already scoped to `repoBots` before U23 — this pins it so a future copy change
    cannot silently make a repo conversation look like a group or a private chat.
    """
    js = _js(_page())

    assert 'surface.route.textContent = "仓库的 " + targets.length + " 个 Bot";' in js
    # the repo branch is guarded by the thread kind + "nobody was @-ed" (a single target is
    # handled by the earlier 「发给 X」 branch)
    assert 'surface.kind === "repo" && !(surface.mentions || []).length' in js
    # the mention picker on a repo surface is exactly `repoBots`, filtered by originRepoId
    mention_fn = js.split("function mentionCandidates(surface) {", 1)[1].split(
        "function mentionCandidateRows", 1
    )[0]
    assert "var bots = repoBots(surface.targetId);" in mention_fn
    repo_bots_fn = js.split("function repoBots(repoId) {", 1)[1].split("function runOrdinalFor", 1)[
        0
    ]
    assert 'String(railBots[i].originRepoId || "") === String(repoId)' in repo_bots_fn
    assert "railGroups" not in repo_bots_fn, "a repo picker must not read group members"


def test_the_repo_route_label_is_computed_from_the_targets() -> None:
    """Behaviour, not just the copy string: a repo with 2 Bots reads 「仓库的 2 个 Bot」.

    `updateRouteLabel` is a closed-over page function, so this extracts exactly that function and
    runs it in node with the real targeting shape: single → 「发给 X」, group → 「全员 N 个」,
    repo with several → 「仓库的 N 个 Bot」, and a repo where the user @-ed one keeps 「发给 X」.
    Skips when node is absent (same rule as `test_u09_parity_gate.py`: never fake the evidence).
    """
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不在 PATH 上；这条行为断言需要 node≥18")
    fn = _function_source(_js(_page()), "updateRouteLabel")
    ada = {"botId": "bot_a", "name": "ada"}
    bob = {"botId": "bot_b", "name": "bob"}
    cases = [
        {"kind": "repo", "mentions": [], "bots": [ada, bob]},
        {"kind": "group", "mentions": [], "bots": [ada, bob]},
        {"kind": "repo", "mentions": [], "bots": [ada]},
        {"kind": "repo", "mentions": ["bot_b"], "bots": [ada, bob]},
    ]
    completed = subprocess.run(
        [node, "-e", _NODE_LABEL_HARNESS],
        input=json.dumps({"fn": fn, "cases": cases}),
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == ["仓库的 2 个 Bot", "全员 2 个", "发给 ada", "发给 bob"]
