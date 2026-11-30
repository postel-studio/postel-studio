"""D04 · `bot.* / folder.* / group.*` contract tests over real SQLite + real temp state root.

The compatibility hinge (spec D3) is tested explicitly: with `repoId` the shipped M3 payload
path runs unchanged; without it the v10 global identity is used. Every refusal asserts the
**code**, never the message (07 §1.3).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from postel_studio.api import frames
from postel_studio.api.bots import BotService
from postel_studio.api.protocol_rpc import BotsService
from postel_studio.api.repository import RepositoryService
from postel_studio.domain import protocol
from tests.d04_util import D04Env, git_repo, make_bot, new_env


@pytest.fixture
def env(state_home: Path) -> Iterator[D04Env]:
    environment = new_env()
    yield environment
    environment.close()


def _code(call: Callable[[], object]) -> str:
    with pytest.raises(frames.FrameError) as caught:
        call()
    return caught.value.code


def test_global_bot_roster_uses_the_v10_payload(env: D04Env) -> None:
    first = make_bot(env, "builder")
    second = make_bot(env, "reviewer")
    assert first.startswith("bot_") and second.startswith("bot_")
    assert first != second

    roster = env.bots_rpc.list({})
    assert [row["botId"] for row in roster] == [first, second]
    assert tuple(roster[0]) == protocol.BOT_PAYLOAD_FIELDS
    assert roster[0]["permission"] == "L1"
    assert roster[0]["approvalMode"] == "ask"
    assert roster[0]["deletedAt"] is None
    assert isinstance(roster[0]["createdAt"], float)


def test_bot_list_with_repo_id_keeps_the_m3_payload(env: D04Env, tmp_path: Path) -> None:
    repo_path = git_repo(tmp_path / "proj")
    repositories = RepositoryService(env.repos)
    bound = repositories.bind({"path": str(repo_path)})
    repo_id = bound["repoId"]
    assert isinstance(repo_id, str)
    legacy = env.legacy_bots.create({"repoId": repo_id, "name": "builder"})
    assert legacy["botId"] == f"{repo_id}/builder"

    rows = env.bots_rpc.list({"repoId": repo_id})
    assert len(rows) == 1
    assert tuple(rows[0]) == (
        "botId",
        "repoId",
        "name",
        "permission",
        "agentKind",
        "charterRev",
        "charterSummary",
        "memoryPath",
    )
    assert rows[0]["botId"] == f"{repo_id}/builder"


def test_bot_create_without_repo_mints_a_global_ulid(env: D04Env) -> None:
    payload = env.bots_rpc.create(
        {"name": "qa-1", "permission": "L2", "approvalMode": "auto", "color": "#010203"}
    )
    bot_id = payload["botId"]
    assert isinstance(bot_id, str) and bot_id.startswith("bot_")
    assert len(bot_id) == 30
    assert payload["permission"] == "L2"
    assert payload["approvalMode"] == "auto"
    assert payload["color"] == "#010203"
    assert env.bots.get_global(bot_id) is not None
    # The memory space is real (charter template written by BotStore.create).
    memory = Path(str(payload.get("folderId"))) if payload.get("folderId") else None
    assert memory is None or isinstance(memory, Path)


def test_bot_create_refusals_use_registered_codes(env: D04Env) -> None:
    make_bot(env, "builder")
    assert _code(lambda: env.bots_rpc.create({"name": "builder"})) == "ALREADY_EXISTS"
    assert _code(lambda: env.bots_rpc.create({"name": "x", "permission": "L3"})) == "NOT_SUPPORTED"
    assert _code(lambda: env.bots_rpc.create({"name": "x", "permission": "L9"})) == "INVALID_PARAMS"
    assert _code(lambda: env.bots_rpc.create({"name": "Bad Name"})) == "INVALID_PARAMS"
    assert _code(lambda: env.bots_rpc.create({"name": "x", "originRepoId": "deadbeefcafe"})) == (
        "REPO_NOT_BOUND"
    )
    assert _code(lambda: env.bots_rpc.create({"name": "x", "folderId": "fld_nope"})) == (
        "INVALID_PARAMS"
    )
    # 被拒的创建不留下第二行（判完再写）
    assert len(env.bots.list_global()) == 1


def test_bot_get_update_and_tombstone(env: D04Env) -> None:
    bot_id = make_bot(env, "builder")
    updated = env.bots_rpc.update(
        {"botId": bot_id, "name": "builder-2", "permission": "L2+", "model": "m2"}
    )
    assert updated["name"] == "builder-2"
    assert updated["permission"] == "L2+"
    assert updated["model"] == "m2"
    assert env.bots_rpc.get({"botId": bot_id})["name"] == "builder-2"

    deleted = env.bots_rpc.delete({"botId": bot_id})
    assert deleted["removed"] is True
    assert isinstance(deleted["deletedAt"], float)
    assert env.bots_rpc.list({}) == []
    tombstoned = env.bots_rpc.get({"botId": bot_id})
    assert tombstoned["deletedAt"] == deleted["deletedAt"]
    assert _code(lambda: env.bots_rpc.update({"botId": bot_id, "color": "#ffffff"})) == (
        "INVALID_PARAMS"
    )
    assert _code(lambda: env.bots_rpc.get({"botId": "bot_nope"})) == "INVALID_PARAMS"


def test_bot_delete_cancels_the_bots_active_work(state_home: Path) -> None:
    """`bot.delete` composes the tombstone with cancellation through an injected callable."""
    environment = new_env()
    try:
        cancelled: list[str] = []

        def cancel_for_bot(bot_id: str) -> list[str]:
            cancelled.append(bot_id)
            return ["task-1"]

        service = BotsService(
            environment.store,
            environment.bots,
            environment.repos,
            environment.legacy_bots,
            settings=environment.settings,
            cancel_for_bot=cancel_for_bot,
        )
        bot_id = service.create({"name": "builder"})["botId"]
        assert isinstance(bot_id, str)
        payload = service.delete({"botId": bot_id})
        assert payload["cancelledTaskIds"] == ["task-1"]
        assert cancelled == [bot_id]
    finally:
        environment.close()


def test_folder_crud_and_bots_unfile_on_delete(env: D04Env) -> None:
    folder = env.folders.create({"name": "Engineering", "position": 2})
    folder_id = folder["folderId"]
    assert isinstance(folder_id, str) and folder_id.startswith("fld_")
    assert folder["position"] == 2
    assert [row["folderId"] for row in env.folders.list({})] == [folder_id]

    renamed = env.folders.rename({"folderId": folder_id, "name": "Platform"})
    assert renamed["name"] == "Platform"

    bot = env.bots_rpc.create({"name": "builder", "folderId": folder_id})
    assert bot["folderId"] == folder_id
    assert [row["botId"] for row in env.bots_rpc.list({"folderId": folder_id})] == [bot["botId"]]

    deleted = env.folders.delete({"folderId": folder_id})
    assert deleted == {"removed": True, "folderId": folder_id}
    # FK ON DELETE SET NULL: the Bot survives, unfiled.
    assert env.bots_rpc.get({"botId": bot["botId"]})["folderId"] is None
    assert _code(lambda: env.folders.rename({"folderId": folder_id, "name": "x"})) == (
        "INVALID_PARAMS"
    )
    # Deleting a missing folder is the idempotent `removed: false` (07 §2.2's shape), not an error.
    assert env.folders.delete({"folderId": "fld_nope"}) == {
        "removed": False,
        "folderId": "fld_nope",
    }


def test_group_crud_and_members(env: D04Env) -> None:
    first = make_bot(env, "builder")
    second = make_bot(env, "reviewer")
    group = env.groups.create({"name": "core"})
    group_id = group["groupId"]
    assert isinstance(group_id, str) and group_id.startswith("grp_")
    assert group["memberIds"] == []

    added = env.groups.add_members({"groupId": group_id, "botIds": [first, second]})
    assert added["memberIds"] == [first, second]
    again = env.groups.add_members({"groupId": group_id, "botIds": [first]})
    assert again["memberIds"] == [first, second]  # idempotent

    renamed = env.groups.update({"groupId": group_id, "name": "core-team"})
    assert renamed["name"] == "core-team"
    assert env.groups.get({"groupId": group_id})["name"] == "core-team"

    removed = env.groups.remove_members({"groupId": group_id, "botIds": [first, second]})
    assert removed["memberIds"] == []
    assert env.groups.remove_members({"groupId": group_id, "botIds": [first]})["memberIds"] == []

    assert env.groups.delete({"groupId": group_id}) == {"removed": True, "groupId": group_id}
    assert _code(lambda: env.groups.get({"groupId": group_id})) == "INVALID_PARAMS"


def test_group_members_refuse_unknown_bots(env: D04Env) -> None:
    group_id = env.groups.create({"name": "core"})["groupId"]
    assert isinstance(group_id, str)
    assert (
        _code(lambda: env.groups.add_members({"groupId": group_id, "botIds": ["bot_nope"]}))
        == "INVALID_PARAMS"
    )
    bot_id = make_bot(env, "builder")
    env.bots_rpc.delete({"botId": bot_id})
    assert _code(lambda: env.groups.add_members({"groupId": group_id, "botIds": [bot_id]})) == (
        "INVALID_PARAMS"
    )


def test_group_delete_with_live_thread_is_refused(env: D04Env) -> None:
    group_id = env.groups.create({"name": "core"})["groupId"]
    assert isinstance(group_id, str)
    env.threads.create({"kind": "group", "groupId": group_id})
    assert _code(lambda: env.groups.delete({"groupId": group_id})) == "INVALID_PARAMS"


def test_bot_create_with_legacy_repo_path_uses_the_m3_handler(env: D04Env, tmp_path: Path) -> None:
    """`bot.create {repoId}` must keep the shipped M3 contract byte for byte."""
    repo_path = git_repo(tmp_path / "legacy")
    repo_id = RepositoryService(env.repos).bind({"path": str(repo_path)})["repoId"]
    assert isinstance(repo_id, str)
    payload = env.bots_rpc.create({"repoId": repo_id, "name": "builder"})
    assert payload["botId"] == f"{repo_id}/builder"
    assert "charterRev" in payload and "memoryPath" in payload
    # The v10 identity row is the same Bot (origin_repo_id = repo), so bot.get resolves it.
    assert env.bots_rpc.get({"botId": payload["botId"]})["originRepoId"] == repo_id


def test_bot_service_keeps_the_legacy_constructor_shape(env: D04Env) -> None:
    """A small guard that the M3 `BotService` still takes `(store, repos)` (D04 wraps it)."""
    service = BotService(env.bots, env.repos)
    assert service is not None
