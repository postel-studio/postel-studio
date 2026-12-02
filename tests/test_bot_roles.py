"""D09 · Bot roles: presets, the payload field, and the `require_manager(actor)` seam.

Contract: `docs/design/issues/D09-bot-roles.md` §11 (AC8–AC15). Every test runs over a real SQLite
file and the real D04 services; the only doubles are the repo service/legacy seams the
`RepoRpc.bind` test never reaches (the point is that a worker actor is refused **before** them).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from postel_studio.api import frames
from postel_studio.api.repo_rpc import RepoRpc
from postel_studio.api.repository import RepositoryService
from postel_studio.domain import protocol
from postel_studio.domain.models import (
    BOT_PRESETS,
    BOT_ROLE_DEFAULT,
    BotRole,
    Permission,
    bot_role_parse,
    preset_for_role,
    role_permits_manager,
)
from postel_studio.domain.state import INVALID_PARAMS, StateError
from postel_studio.web import assets
from tests.d04_util import D04Env, git_repo, make_bot, new_env


@pytest.fixture
def env(state_home: Path):
    environment = new_env()
    yield environment
    environment.close()


def _code(call, *args, **kwargs) -> str:
    with pytest.raises(frames.FrameError) as caught:
        call(*args, **kwargs)
    return caught.value.code


# ---------------------------------------------------------------------------
# AC8 — the preset table is the single source
# ---------------------------------------------------------------------------


def test_presets_expand_to_the_documented_pairs() -> None:
    manager, worker = BOT_PRESETS
    assert (manager.role, manager.permission) == (BotRole.MANAGER, Permission.L2)
    assert (worker.role, worker.permission) == (BotRole.WORKER, Permission.L1)
    assert worker.default is True and manager.default is False
    assert BOT_ROLE_DEFAULT is BotRole.WORKER
    # Labels/hints are server data — the page renders them; they are not empty placeholders.
    for preset in BOT_PRESETS:
        assert preset.label and preset.hint and preset.role.value in preset.label.lower()
    # The pure helpers agree with the table and fail closed on anything else.
    assert preset_for_role("manager") is manager
    assert preset_for_role("worker") is worker
    for bad in ("boss", "", "Manager", 42, None, True):
        assert bot_role_parse(bad) is None
        assert preset_for_role(bad) is None
        assert role_permits_manager(bad) is False
    assert role_permits_manager("manager") is True
    assert role_permits_manager("worker") is False


# ---------------------------------------------------------------------------
# AC9 — create expands the role; worker is the default; explicit permission wins
# ---------------------------------------------------------------------------


def test_create_expands_role_and_defaults_to_worker(env: D04Env) -> None:
    default = env.bots_rpc.create({"name": "plain"})
    assert (default["role"], default["permission"]) == ("worker", "L1")

    explicit_worker = env.bots_rpc.create({"name": "grunt", "role": "worker"})
    assert (explicit_worker["role"], explicit_worker["permission"]) == ("worker", "L1")

    manager = env.bots_rpc.create({"name": "boss", "role": "manager"})
    assert (manager["role"], manager["permission"]) == ("manager", "L2")

    # An explicit `permission` still wins over the preset (compat for scripts / older clients).
    # `L0` is not assignable at create (D04a's frozen M4 create set), so the advanced case uses
    # `L2+`: a worker that may open a PR in its own repo.
    advanced = env.bots_rpc.create({"name": "grunt-plus", "role": "worker", "permission": "L2+"})
    assert (advanced["role"], advanced["permission"]) == ("worker", "L2+")

    # The row, not just the payload, carries the pair.
    stored = env.bots.get_global(str(manager["botId"]))
    assert stored is not None and (stored.role, stored.permission) == ("manager", "L2")


def test_create_with_an_unknown_role_is_invalid(env: D04Env) -> None:
    for bad in ("boss", "", "Manager", 42, True):
        assert _code(env.bots_rpc.create, {"name": "x", "role": bad}) == INVALID_PARAMS
    assert env.bots.list_global() == []


def test_legacy_repo_scoped_create_also_carries_role(env: D04Env, tmp_path: Path) -> None:
    repositories = RepositoryService(env.repos)
    bound = repositories.bind({"path": str(git_repo(tmp_path / "proj"))})
    repo_id = bound["repoId"]
    payload = env.bots_rpc.create({"repoId": repo_id, "name": "mgr", "role": "manager"})
    # The frozen M3 payload keeps its eight fields (07 §4.7) …
    assert "role" not in payload
    # … but the stored row has the second axis, and the preset expanded the first one.
    stored = env.bots.get_global(str(payload["botId"]))
    assert stored is not None and (stored.role, stored.permission) == ("manager", "L2")


# ---------------------------------------------------------------------------
# AC10 — update is orthogonal
# ---------------------------------------------------------------------------


def test_update_role_is_orthogonal_to_permission(env: D04Env) -> None:
    bot = env.bots_rpc.create({"name": "grunt"})
    bot_id = str(bot["botId"])

    promoted = env.bots_rpc.update({"botId": bot_id, "role": "manager"})
    assert (promoted["role"], promoted["permission"]) == ("manager", "L1")  # role only

    levelled = env.bots_rpc.update({"botId": bot_id, "permission": "L2+"})
    assert (levelled["role"], levelled["permission"]) == ("manager", "L2+")  # permission only

    demoted = env.bots_rpc.update({"botId": bot_id, "role": "worker"})
    assert (demoted["role"], demoted["permission"]) == ("worker", "L2+")

    assert _code(env.bots_rpc.update, {"botId": bot_id, "role": "boss"}) == INVALID_PARAMS
    stored = env.bots.get_global(bot_id)
    assert stored is not None and stored.role == "worker"


# ---------------------------------------------------------------------------
# AC11/AC12 — payload and presets frame
# ---------------------------------------------------------------------------


def test_payload_carries_role_and_presets_frame_is_the_server_table(env: D04Env) -> None:
    created = env.bots_rpc.create({"name": "b"})
    assert tuple(created) == protocol.BOT_PAYLOAD_FIELDS
    assert created["role"] == "worker"
    assert env.bots_rpc.get({"botId": str(created["botId"])})["role"] == "worker"

    payload = env.bots_rpc.presets({})
    assert tuple(payload) == ("presets",)
    presets = payload["presets"]
    assert isinstance(presets, list) and len(presets) == 2
    assert [row["role"] for row in presets] == ["manager", "worker"]
    assert [row["permission"] for row in presets] == ["L2", "L1"]
    assert [row["default"] for row in presets] == [False, True]
    for row, preset in zip(presets, BOT_PRESETS, strict=True):
        assert row == {
            "role": preset.role.value,
            "label": preset.label,
            "hint": preset.hint,
            "permission": preset.permission.value,
            "default": preset.default,
        }


def test_storage_rejects_unknown_roles(env: D04Env) -> None:
    with pytest.raises(StateError) as caught:
        env.bots.create("stranger", role="boss")
    assert caught.value.code == INVALID_PARAMS
    assert env.bots.find_by_name("stranger") is None


# ---------------------------------------------------------------------------
# AC13 — the seam on bot delete
# ---------------------------------------------------------------------------


def test_require_manager_gate_on_bot_delete(env: D04Env) -> None:
    target = make_bot(env, "target")
    worker = make_bot(env, "grunt")
    manager = str(env.bots_rpc.create({"name": "boss", "role": "manager"})["botId"])

    # A worker actor cannot delete a bot…
    assert _code(env.bots_rpc.delete, {"botId": target}, actor=worker) == protocol.PERMISSION_DENIED
    # …an unknown actor cannot either (fail closed)…
    assert (
        _code(env.bots_rpc.delete, {"botId": target}, actor="bot_DOESNOTEXIST")
        == protocol.PERMISSION_DENIED
    )
    # …and the refused call wrote nothing.
    assert env.bots_rpc.get({"botId": target})["deletedAt"] is None

    # A manager actor can.
    env.bots_rpc.delete({"botId": target}, actor=manager)
    assert env.bots_rpc.get({"botId": target})["deletedAt"] is not None

    # The human (no actor) can, on a fresh target.
    other = make_bot(env, "other")
    env.bots_rpc.delete({"botId": other})
    assert env.bots_rpc.get({"botId": other})["deletedAt"] is not None


def test_a_tombstoned_manager_is_no_longer_an_actor(env: D04Env) -> None:
    target = make_bot(env, "target")
    manager = str(env.bots_rpc.create({"name": "boss", "role": "manager"})["botId"])
    env.bots_rpc.delete({"botId": manager})  # human tombstones the manager
    assert (
        _code(env.bots_rpc.delete, {"botId": target}, actor=manager) == protocol.PERMISSION_DENIED
    )


def test_worker_cannot_update_or_create_bots(env: D04Env) -> None:
    worker = make_bot(env, "grunt")
    assert (
        _code(env.bots_rpc.update, {"botId": worker, "color": "#010203"}, actor=worker)
        == protocol.PERMISSION_DENIED
    )
    assert _code(env.bots_rpc.create, {"name": "spawn"}, actor=worker) == protocol.PERMISSION_DENIED
    assert env.bots.find_by_name("spawn") is None


# ---------------------------------------------------------------------------
# AC14 — repo bind/unbind are gated before the service is touched
# ---------------------------------------------------------------------------


class _ExplodingRepoService:
    """Any method call is a failure: the seam must refuse *before* the service."""

    def __getattr__(self, name: str):  # pragma: no cover - only runs if the gate is missing
        raise AssertionError(f"repo service was touched: {name}")


class _LegacyBinder:
    def __init__(self) -> None:
        self.calls = 0

    def bind(self, params: dict[str, object]) -> dict[str, object]:
        self.calls += 1
        return {"repoId": "abc123abc123", "name": "r", "path": "/tmp/r"}


def test_worker_cannot_bind_a_repo(env: D04Env) -> None:
    worker = make_bot(env, "grunt")
    manager = str(env.bots_rpc.create({"name": "boss", "role": "manager"})["botId"])
    legacy = _LegacyBinder()
    rpc = RepoRpc(_ExplodingRepoService(), legacy, bots=env.bots)

    assert (
        _code(rpc.bind, {"path": "/tmp/r", "remoteKind": "local"}, actor=worker)
        == protocol.PERMISSION_DENIED
    )
    assert legacy.calls == 0, "a refused bind must not reach the legacy service"

    # Manager and human are allowed through to the delegated bind.
    rpc.bind({"path": "/tmp/r", "remoteKind": "local"}, actor=manager)
    rpc.bind({"path": "/tmp/r", "remoteKind": "local"})
    assert legacy.calls == 2


def test_worker_cannot_unbind_a_repo(env: D04Env) -> None:
    worker = make_bot(env, "grunt")
    rpc = RepoRpc(_ExplodingRepoService(), _LegacyBinder(), bots=env.bots)
    assert _code(rpc.unbind, {"repoId": "abc123abc123"}, actor=worker) == (
        protocol.PERMISSION_DENIED
    )


# ---------------------------------------------------------------------------
# AC15 — folder and group administration is gated
# ---------------------------------------------------------------------------


def test_folder_and_group_admin_ops_are_gated(env: D04Env) -> None:
    worker = make_bot(env, "grunt")
    manager = str(env.bots_rpc.create({"name": "boss", "role": "manager"})["botId"])

    assert _code(env.folders.create, {"name": "f"}, actor=worker) == protocol.PERMISSION_DENIED
    folder = env.folders.create({"name": "f"}, actor=manager)
    folder_id = str(folder["folderId"])
    assert _code(env.folders.rename, {"folderId": folder_id, "name": "g"}, actor=worker) == (
        protocol.PERMISSION_DENIED
    )
    assert _code(env.folders.delete, {"folderId": folder_id}, actor=worker) == (
        protocol.PERMISSION_DENIED
    )
    env.folders.delete({"folderId": folder_id}, actor=manager)

    assert _code(env.groups.create, {"name": "g"}, actor=worker) == protocol.PERMISSION_DENIED
    group = env.groups.create({"name": "g"}, actor=manager)
    group_id = str(group["groupId"])
    assert (
        _code(env.groups.add_members, {"groupId": group_id, "botIds": [worker]}, actor=worker)
        == protocol.PERMISSION_DENIED
    )
    env.groups.add_members({"groupId": group_id, "botIds": [worker]}, actor=manager)
    assert (
        _code(env.groups.remove_members, {"groupId": group_id, "botIds": [worker]}, actor=worker)
        == protocol.PERMISSION_DENIED
    )
    assert _code(env.groups.update, {"groupId": group_id, "name": "h"}, actor=worker) == (
        protocol.PERMISSION_DENIED
    )
    assert _code(env.groups.delete, {"groupId": group_id}, actor=worker) == (
        protocol.PERMISSION_DENIED
    )
    env.groups.delete({"groupId": group_id}, actor=manager)


def test_human_can_do_everything_with_no_actor(env: D04Env) -> None:
    """The `actor=None` branch is the one the gateway uses today: it must never be gated."""
    folder = env.folders.create({"name": "f"})
    env.folders.rename({"folderId": folder["folderId"], "name": "g"})
    env.folders.delete({"folderId": folder["folderId"]})
    group = env.groups.create({"name": "g"})
    env.groups.update({"groupId": group["groupId"], "name": "h"})
    env.groups.delete({"groupId": group["groupId"]})
    bot = make_bot(env, "human-made")
    env.bots_rpc.update({"botId": bot, "role": "manager"})
    env.bots_rpc.delete({"botId": bot})


# ---------------------------------------------------------------------------
# AC16 — the page renders the two presets from the frame (text contract; DOM is parity's job)
# ---------------------------------------------------------------------------


def test_page_renders_presets_from_the_frame() -> None:
    page = assets.INDEX_HTML
    start = page.index('id="nb-perm"')
    block = page[start : page.index("</select>", start)]
    # The create dialog no longer owns a ladder table: no hardcoded levels, and the options are
    # filled by the frame (the acceptance script asserts the rendered values).
    assert "<option" not in block, "the role options must come from bot.presets, not the page"
    assert 'id="nb-perm-hint"' in page
    assert 'request("bot.presets"' in page
    # `bot.create` sends the role; the server expands the permission (single owner of the mapping).
    assert "role: String(nbPerm.value" in page
    assert "permission: String(nbPerm.value" not in page
    assert "presetByRole" in page and "renderNewBotPresets" in page
    # The role is visible in the rail row and in the Bot detail panel.
    assert "roleBadge(bot.role)" in page or "roleBadge(bot.role)" in page
    assert 'kvRow(mem, "角色", roleLabel(bot.role));' in page
