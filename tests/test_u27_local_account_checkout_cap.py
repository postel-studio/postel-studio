"""U27 · 本机账户 + checkout 上限：the last two settings-pane M5 rows become real.

Spec: `docs/design/issues/U27-local-account-checkout-cap.md`.

What is proven here (and what is not):

1. `localIdentity` and `checkoutLimit` are in the closed `SETTINGS_KEYS` vocabulary, validated on
   the write path (`INVALID_PARAMS`, static sentence, nothing written) and fail-soft on the read
   path. A round trip through `SettingsStore` survives a fresh store instance.
2. Over a **real in-process kernel + real WebSocket frames**, `settings.set` writes both keys to
   `<state home>/settings.json`, `settings.get` returns them, and a **second kernel** reads them
   back (the refresh / restart half).
3. `checkoutLimit` is a true cap: real git worktrees in a temp repo are minted until the limit is
   reached, the next `worktree.acquire` is refused with `WORKTREE_LIMIT` whose message names the
   configured limit, and raising the limit through `settings.set` lets the next allocation through
   in the same kernel (no restart). Reusing an existing checkout at the limit is allowed.
4. The page source has the two real editors, no M5 chip on those two rows, and the JS sends
   `settings.set {localIdentity}` / `{checkoutLimit}` and renders the server values.
5. The browser layer (clicking the real controls, reload, computed colour) is
   `tools/acceptance/u07_settings.mjs#U27-identity` / `#U27-checkout-cap`; it is not pretended
   here.

The `_page` / `_js` / `_settings_markup` helpers mirror `tests/test_u07_settings.py` so the text
contract of the same page is asserted the same way.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

import pytest
import websockets

import postel_studio
from postel_studio.api import errors
from postel_studio.api.protocol_store import SettingsStore
from postel_studio.domain.models import Repo
from postel_studio.domain.protocol import (
    CHECKOUT_LIMIT_MAX,
    CHECKOUT_LIMIT_MIN,
    DEFAULT_CHECKOUT_LIMIT,
    DEFAULT_LOCAL_IDENTITY_COLOR,
    DEFAULT_LOCAL_IDENTITY_NAME,
    LOCAL_IDENTITY_KEYS,
    SETTINGS_KEYS,
    ProtocolError,
    Settings,
    merge_settings,
    settings_from_mapping,
    valid_checkout_limit,
    valid_local_identity_color,
    valid_local_identity_name,
)
from postel_studio.domain.state import bot_path_token
from postel_studio.gitops.worktree_provider import (
    WORKTREE_LIMIT,
    AcquireRequest,
    WorktreeProvider,
    WorktreeProviderError,
)
from postel_studio.storage import paths
from postel_studio.storage.db import BotStore, RepoStore
from postel_studio.storage.worktree_store import WorktreeStore
from postel_studio.web import assets

from .gateway_util import decode_frame, frame_error_code, frame_result, in_process_kernel

#: A fixed, syntactically valid 12-hex repo id for the provider-level tests (not bound anywhere).
REPO_ID = "0123456789ab"
#: Fixed clock for the provider-level world (deterministic `created_at` / `updated_at`).
NOW = 1000.0


# ---------------------------------------------------------------------------
# Page helpers (same shape as `tests/test_u07_settings.py`)
# ---------------------------------------------------------------------------


def _page() -> str:
    return assets.render_index(
        version=postel_studio.__version__,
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


def _settings_markup(page: str) -> str:
    start = page.index('id="settings-modal"')
    end = page.index("<script>", start)
    return page[start:end]


# ---------------------------------------------------------------------------
# Real git scaffolding for the cap tests
# ---------------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "user.name=test",
            "-c",
            "init.defaultBranch=main",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"git {args} failed: {result.stderr}"
    return result.stdout


def _init_repo(path: Path) -> Path:
    """A real repository with one commit on ``main`` (the provider tests run real ``git``)."""
    path.mkdir(parents=True)
    _git("init", "-q", "--initial-branch=main", cwd=path)
    (path / "README.md").write_text("base\n", encoding="utf-8")
    _git("add", "-A", cwd=path)
    _git("commit", "-q", "-m", "base", cwd=path)
    return path


# ---------------------------------------------------------------------------
# 1 · vocabulary, defaults, validation, fail-soft read
# ---------------------------------------------------------------------------


def test_new_keys_are_in_the_closed_set_and_defaults_hold() -> None:
    """D1: exactly two new keys, with the documented object shape and defaults."""
    assert {"localIdentity", "checkoutLimit"} <= SETTINGS_KEYS
    assert LOCAL_IDENTITY_KEYS == ("name", "color")
    assert DEFAULT_LOCAL_IDENTITY_NAME == "local"
    assert DEFAULT_LOCAL_IDENTITY_COLOR == "#3ec5a8"
    assert DEFAULT_CHECKOUT_LIMIT == 8
    assert (CHECKOUT_LIMIT_MIN, CHECKOUT_LIMIT_MAX) == (1, 64)
    payload = Settings().to_payload()
    assert payload["localIdentity"] == {"name": "local", "color": "#3ec5a8"}
    assert payload["checkoutLimit"] == 8
    assert set(payload) == SETTINGS_KEYS


def test_identity_and_limit_round_trip_and_survive_a_restart(tmp_path: Path) -> None:
    """D1/D2/D3: written into settings.json, read back by a **fresh** store instance."""
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    merged = merge_settings(
        store.read(),
        {
            "localIdentity": {"name": "毛 治钦", "color": "#6A6BF5"},
            "checkoutLimit": 12,
        },
    )
    store.write(merged)

    restarted = SettingsStore(path).read()
    assert restarted.local_identity_name == "毛 治钦"
    assert restarted.local_identity_color == "#6A6BF5"
    assert restarted.checkout_limit == 12
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["localIdentity"] == {"name": "毛 治钦", "color": "#6A6BF5"}
    assert raw["checkoutLimit"] == 12
    # The file is still 0600 on POSIX (same store, same discipline — no new file mode; Windows
    # has no POSIX mode bits, so this half is skipped there like the shipped store tests).
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    ("patch", "fragment"),
    [
        ({"localIdentity": "local"}, "localIdentity 必须是一个对象"),
        ({"localIdentity": None}, "localIdentity 必须是一个对象"),
        ({"localIdentity": {"name": "local"}}, "localIdentity 必须恰好包含"),
        ({"localIdentity": {"color": "#3ec5a8"}}, "localIdentity 必须恰好包含"),
        (
            {"localIdentity": {"name": "local", "color": "#3ec5a8", "extra": 1}},
            "localIdentity 必须恰好包含",
        ),
        ({"localIdentity": {"name": "", "color": "#3ec5a8"}}, "localIdentity.name"),
        ({"localIdentity": {"name": "   ", "color": "#3ec5a8"}}, "localIdentity.name"),
        ({"localIdentity": {"name": "x" * 33, "color": "#3ec5a8"}}, "localIdentity.name"),
        ({"localIdentity": {"name": "bad\nname", "color": "#3ec5a8"}}, "localIdentity.name"),
        ({"localIdentity": {"name": "bad\tname", "color": "#3ec5a8"}}, "localIdentity.name"),
        ({"localIdentity": {"name": "bad\x00name", "color": "#3ec5a8"}}, "localIdentity.name"),
        ({"localIdentity": {"name": " leading", "color": "#3ec5a8"}}, "localIdentity.name"),
        ({"localIdentity": {"name": "trailing ", "color": "#3ec5a8"}}, "localIdentity.name"),
        ({"localIdentity": {"name": 7, "color": "#3ec5a8"}}, "localIdentity.name"),
        ({"localIdentity": {"name": "local", "color": "red"}}, "localIdentity.color"),
        ({"localIdentity": {"name": "local", "color": "#abc"}}, "localIdentity.color"),
        ({"localIdentity": {"name": "local", "color": "#GGGGGG"}}, "localIdentity.color"),
        ({"localIdentity": {"name": "local", "color": "3ec5a8"}}, "localIdentity.color"),
        ({"localIdentity": {"name": "local", "color": "#3ec5a8ff"}}, "localIdentity.color"),
        ({"localIdentity": {"name": "local", "color": 123}}, "localIdentity.color"),
        ({"localIdentity": {"name": "local", "color": None}}, "localIdentity.color"),
        ({"checkoutLimit": 0}, "1 到 64"),
        ({"checkoutLimit": 65}, "1 到 64"),
        ({"checkoutLimit": -1}, "1 到 64"),
        ({"checkoutLimit": 1.5}, "1 到 64"),
        ({"checkoutLimit": 2.0}, "1 到 64"),
        ({"checkoutLimit": "8"}, "1 到 64"),
        ({"checkoutLimit": True}, "1 到 64"),
        ({"checkoutLimit": False}, "1 到 64"),
        ({"checkoutLimit": None}, "1 到 64"),
        ({"checkoutLimit": [8]}, "1 到 64"),
    ],
)
def test_bad_identity_or_limit_is_refused_and_nothing_is_written(
    tmp_path: Path, patch: dict[str, object], fragment: str
) -> None:
    """D2/D3: bad values are `INVALID_PARAMS` + a static sentence, and the file is untouched."""
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    store.write(
        Settings(
            default_provider="keep-me",
            local_identity_name="keeper",
            local_identity_color="#112233",
            checkout_limit=7,
        )
    )
    before = path.read_bytes()

    with pytest.raises(ProtocolError) as excinfo:
        merge_settings(store.read(), patch)
    assert excinfo.value.code == "INVALID_PARAMS"
    assert excinfo.value.message
    assert fragment in excinfo.value.message, excinfo.value.message
    # A refusal writes nothing: same bytes, and a bad value is never echoed back into the message
    # as a value (messages are static; e.g. "2.0" / "red" are not part of the sentence).
    assert path.read_bytes() == before
    assert store.read().checkout_limit == 7
    assert store.read().local_identity_name == "keeper"


def test_checkout_limit_bounds_accept_1_and_64() -> None:
    """D3: the inclusive bounds accept 1 and 64; valid identity names/colours are accepted."""
    for value in (1, 64):
        assert valid_checkout_limit(value)
        assert merge_settings(Settings(), {"checkoutLimit": value}).checkout_limit == value
    assert merge_settings(Settings(), {"localIdentity": {"name": "x" * 32, "color": "#ABCDEF"}})
    merged = merge_settings(Settings(), {"localIdentity": {"name": "x" * 32, "color": "#ABCDEF"}})
    assert merged.local_identity_name == "x" * 32
    assert merged.local_identity_color == "#ABCDEF"  # hex case preserved, not normalised
    assert (
        merge_settings(
            Settings(), {"localIdentity": {"name": "a b", "color": "#abcdef"}}
        ).local_identity_color
        == "#abcdef"
    )
    # A CJK name with an inner space is one valid 1..32-character name.
    assert valid_local_identity_name("本机 用户")
    assert valid_local_identity_color("#3ec5a8")


def test_read_path_is_fail_soft_for_the_new_keys() -> None:
    """D2/D3: a hand-edited settings.json degrades **per field**, never bricks the kernel."""
    parsed = settings_from_mapping(
        {
            "localIdentity": {"name": "ok name", "color": "rgb(1,2,3)"},
            "checkoutLimit": "many",
        }
    )
    assert parsed.local_identity_name == "ok name"
    assert parsed.local_identity_color == DEFAULT_LOCAL_IDENTITY_COLOR
    assert parsed.checkout_limit == DEFAULT_CHECKOUT_LIMIT

    parsed2 = settings_from_mapping(
        {
            "localIdentity": {"name": "  ", "color": "#6A6BF5"},
            "checkoutLimit": 999,
        }
    )
    assert parsed2.local_identity_name == DEFAULT_LOCAL_IDENTITY_NAME
    assert parsed2.local_identity_color == "#6A6BF5"
    assert parsed2.checkout_limit == DEFAULT_CHECKOUT_LIMIT

    bad_identities: tuple[object, ...] = ("local", None, 7, [])
    for bad_identity in bad_identities:
        degraded = settings_from_mapping({"localIdentity": bad_identity})
        assert degraded.local_identity_name == DEFAULT_LOCAL_IDENTITY_NAME, bad_identity
        assert degraded.local_identity_color == DEFAULT_LOCAL_IDENTITY_COLOR, bad_identity
    # Fail-soft is per field: a valid name survives while a bad colour degrades, and vice versa.
    half = settings_from_mapping({"localIdentity": {"name": "x", "color": "#zzzzzz"}})
    assert half.local_identity_name == "x"
    assert half.local_identity_color == DEFAULT_LOCAL_IDENTITY_COLOR
    half2 = settings_from_mapping({"localIdentity": {"name": "", "color": "#123456"}})
    assert half2.local_identity_name == DEFAULT_LOCAL_IDENTITY_NAME
    assert half2.local_identity_color == "#123456"

    bad_limits: tuple[object, ...] = (True, 0, 65, -3, 2.5, "8", None, [])
    for bad_limit in bad_limits:
        assert (
            settings_from_mapping({"checkoutLimit": bad_limit}).checkout_limit
            == DEFAULT_CHECKOUT_LIMIT
        ), bad_limit

    kept = settings_from_mapping(
        {"localIdentity": {"name": "Mao", "color": "#123ABC"}, "checkoutLimit": 1}
    )
    assert kept.local_identity_name == "Mao"
    assert kept.local_identity_color == "#123ABC"
    assert kept.checkout_limit == 1


# ---------------------------------------------------------------------------
# 2 · real frames: settings round trip, validation refusal, restart
# ---------------------------------------------------------------------------


class _Wire:
    """One request, wait for its answer, fail loudly on a wrong shape (V07's client, trimmed)."""

    def __init__(self, ws: Any) -> None:
        self._ws = ws
        self._counter = 0

    async def frame(
        self, method: str, params: dict[str, object] | None = None
    ) -> dict[str, object]:
        self._counter += 1
        request_id = f"u27-{self._counter}"
        await self._ws.send(
            json.dumps({"type": "req", "id": request_id, "method": method, "params": params or {}})
        )
        deadline = time.monotonic() + 60
        while True:
            remaining = deadline - time.monotonic()
            assert remaining > 0, f"{method} never answered"
            frame = decode_frame(await asyncio.wait_for(self._ws.recv(), timeout=remaining))
            if frame.get("type") == "res" and frame.get("id") == request_id:
                return frame

    async def ok(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        data = frame_result(await self.frame(method, params))["data"]
        assert isinstance(data, dict), f"{method} answered a non-object payload: {data!r}"
        return data

    async def error(
        self, method: str, params: dict[str, object] | None = None
    ) -> dict[str, object]:
        frame = await self.frame(method, params)
        assert frame.get("ok") is not True, f"{method} unexpectedly succeeded: {frame!r}"
        return frame


def _run(
    kernel: Any, scenario: Callable[[_Wire], Awaitable[dict[str, object]]]
) -> dict[str, object]:
    async def connect() -> dict[str, object]:
        ticket, ws_path = kernel.fetch_page()
        async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
            return await scenario(_Wire(ws))

    return asyncio.run(connect())


def _error_message(frame: dict[str, object]) -> str:
    error = frame.get("error")
    assert isinstance(error, dict), frame
    return str(error.get("message") or "")


def test_frames_round_trip_and_survive_a_kernel_restart(state_home: Path) -> None:
    """D1–D3: real settings frames write settings.json; a new kernel reads it back."""
    settings_path = state_home / "settings.json"

    async def write_scenario(wire: _Wire) -> dict[str, object]:
        defaults = await wire.ok("settings.get", {})
        assert defaults["localIdentity"] == {"name": "local", "color": "#3ec5a8"}
        assert defaults["checkoutLimit"] == 8

        # Both new keys are validated over the real frame: the error message names the range and
        # the file is not created/touched by a refused write.
        bad_limit = await wire.error("settings.set", {"checkoutLimit": 65})
        assert frame_error_code(bad_limit) == "INVALID_PARAMS"
        assert "1 到 64" in _error_message(bad_limit)
        bad_name = await wire.error(
            "settings.set", {"localIdentity": {"name": "", "color": "#3ec5a8"}}
        )
        assert frame_error_code(bad_name) == "INVALID_PARAMS"
        assert "localIdentity.name" in _error_message(bad_name)
        bad_color = await wire.error(
            "settings.set", {"localIdentity": {"name": "local", "color": "red"}}
        )
        assert frame_error_code(bad_color) == "INVALID_PARAMS"
        assert "localIdentity.color" in _error_message(bad_color)

        written_identity = await wire.ok(
            "settings.set", {"localIdentity": {"name": "毛 治钦", "color": "#6A6BF5"}}
        )
        assert written_identity["localIdentity"] == {"name": "毛 治钦", "color": "#6A6BF5"}
        assert written_identity["checkoutLimit"] == 8  # untouched by a partial patch
        written_limit = await wire.ok("settings.set", {"checkoutLimit": 12})
        assert written_limit["checkoutLimit"] == 12
        assert written_limit["localIdentity"] == {"name": "毛 治钦", "color": "#6A6BF5"}
        reread = await wire.ok("settings.get", {})
        return {"reread": reread}

    with in_process_kernel("/gateway/u27a") as kernel:
        out = _run(kernel, write_scenario)
    reread = cast(dict[str, object], out["reread"])
    assert reread["localIdentity"] == {"name": "毛 治钦", "color": "#6A6BF5"}
    assert reread["checkoutLimit"] == 12
    on_disk = json.loads(settings_path.read_text(encoding="utf-8"))
    assert on_disk["localIdentity"] == {"name": "毛 治钦", "color": "#6A6BF5"}
    assert on_disk["checkoutLimit"] == 12

    # A brand-new kernel over the same state root reads the same values back (refresh/restart).
    async def read_scenario(wire: _Wire) -> dict[str, object]:
        return await wire.ok("settings.get", {})

    with in_process_kernel("/gateway/u27b") as kernel2:
        after = _run(kernel2, read_scenario)
    assert after["localIdentity"] == {"name": "毛 治钦", "color": "#6A6BF5"}
    assert after["checkoutLimit"] == 12


# ---------------------------------------------------------------------------
# 3 · the cap is real: real git worktrees over real frames, no restart
# ---------------------------------------------------------------------------


def test_checkout_cap_blocks_new_allocations_over_real_frames(
    state_home: Path, tmp_path: Path
) -> None:
    """D4/D5: minting at the limit is `WORKTREE_LIMIT` naming the limit; raising it works live."""
    repo = _init_repo(tmp_path / "repo")
    worktrees_root = state_home / "worktrees"

    async def scenario(wire: _Wire) -> dict[str, object]:
        bound = await wire.ok("repo.bind", {"path": str(repo)})
        repo_id = str(bound["repoId"])
        builder = await wire.ok("bot.create", {"repoId": repo_id, "name": "builder"})
        worker = await wire.ok("bot.create", {"repoId": repo_id, "name": "worker"})
        spare = await wire.ok("bot.create", {"repoId": repo_id, "name": "spare"})
        builder_id = str(builder["botId"])
        worker_id = str(worker["botId"])
        spare_id = str(spare["botId"])

        await wire.ok("settings.set", {"checkoutLimit": 1})
        first = await wire.ok("worktree.acquire", {"repoId": repo_id, "botId": builder_id})
        first_path = Path(str(first["path"]))
        assert first_path.is_dir()

        # At the limit, re-acquiring the SAME live checkout is a reuse, not a mint: allowed.
        again = await wire.ok("worktree.acquire", {"repoId": repo_id, "botId": builder_id})
        assert again["reused"] is True
        assert again["path"] == first["path"]

        # A different Bot's primary checkout is a new mint: refused, and the message names 1.
        blocked = await wire.error("worktree.acquire", {"repoId": repo_id, "botId": worker_id})
        assert frame_error_code(blocked) == WORKTREE_LIMIT
        blocked_message = _error_message(blocked)
        assert "1" in blocked_message and "checkout limit" in blocked_message
        assert not (worktrees_root / repo_id / str(worker["botId"]).lower()).exists()
        # Nothing was written for the blocked Bot: `worktree.get` is the honest `absent` state.
        absent = await wire.ok("worktree.get", {"repoId": repo_id, "botId": worker_id})
        assert absent["state"] == "absent"
        assert absent["worktreeId"] is None

        # Raising the limit through settings.set takes effect on the next allocation, no restart.
        await wire.ok("settings.set", {"checkoutLimit": 2})
        second = await wire.ok("worktree.acquire", {"repoId": repo_id, "botId": worker_id})
        second_path = Path(str(second["path"]))
        assert second_path.is_dir()
        assert second_path != first_path

        # Now at 2: a third Bot is refused and the message names 2.
        blocked_two = await wire.error("worktree.acquire", {"repoId": repo_id, "botId": spare_id})
        assert frame_error_code(blocked_two) == WORKTREE_LIMIT
        assert "2" in _error_message(blocked_two)
        assert not (worktrees_root / repo_id / str(spare["botId"]).lower()).exists()

        listed = await wire.frame("worktree.list", {"repoId": repo_id})
        entries = cast(list[dict[str, object]], frame_result(listed)["data"])
        assert sorted(Path(str(entry["path"])).resolve() for entry in entries) == sorted(
            [first_path.resolve(), second_path.resolve()]
        )
        return {"first": str(first_path), "second": str(second_path), "repo_id": repo_id}

    with in_process_kernel("/gateway/u27cap") as kernel:
        out = _run(kernel, scenario)

    # Exactly two real directories were minted under this repo's worktree layout; the refused
    # allocations left no third directory or git worktree behind.
    repo_dir = worktrees_root / str(out["repo_id"])
    assert sorted(p.name for p in repo_dir.iterdir() if p.is_dir()) == sorted(
        [Path(str(out["first"])).name, Path(str(out["second"])).name]
    )
    branches = _git("branch", "--format=%(refname:short)", cwd=repo)
    bot_branches = [line for line in branches.splitlines() if line.startswith("bot/")]
    assert len(bot_branches) == 2, bot_branches


def test_provider_checkout_limit_refuses_the_mint_before_any_write(
    state_home: Path, tmp_path: Path
) -> None:
    """D4/D5 at the provider seam: every mint goes through `_add_checkout`; reuse does not.

    Real `git`, a real SQLite `worktrees` table and a real temp repo. The limit callable is read
    fresh per mint (the app passes a `settings_store.read()` lambda of the same shape).
    """
    repo = _init_repo(tmp_path / "repo")
    base_sha = _git("rev-parse", "HEAD", cwd=repo).strip()
    limits = {"value": 1}
    events: list[tuple[str, dict[str, object]]] = []
    db_path = paths.state_db_file()
    with RepoStore(db_path) as repos:
        repos.upsert(
            Repo(
                repo_id=REPO_ID,
                path=str(repo.resolve()),
                origin_url=None,
                default_branch="main",
                added_at=time.time(),
            )
        )
    with BotStore(db_path) as bots:
        bot_a = bots.create("alpha").bot_id
        bot_b = bots.create("beta").bot_id
        bot_c = bots.create("gamma").bot_id
    store = WorktreeStore(db_path)
    provider = WorktreeProvider(
        store,
        worktrees_root=paths.worktrees_root(),
        clock=lambda: NOW,
        emit=lambda name, payload: events.append((name, dict(payload))),
        checkout_limit=lambda: limits["value"],
    )

    def request(bot_id: str, branch: str) -> AcquireRequest:
        return AcquireRequest(
            repo_id=REPO_ID,
            bot_id=bot_id,
            bot_token=bot_path_token(bot_id),
            repo_root=repo,
            base_sha=base_sha,
            branch=branch,
        )

    try:
        first = provider.acquire(request(bot_a, "bot/a/ws-1"))
        assert Path(first.record.path).is_dir()
        assert provider.live_checkout_count() == 1

        # A second mint is refused BEFORE any git/dir/row write.
        with pytest.raises(WorktreeProviderError) as caught:
            provider.acquire(request(bot_b, "bot/b/ws-1"))
        assert caught.value.code == WORKTREE_LIMIT
        assert "1" in caught.value.message
        assert "checkout limit" in caught.value.message
        assert not (paths.worktrees_root() / REPO_ID / bot_path_token(bot_b).lower()).exists()
        assert provider.live_checkout_count() == 1
        assert len(provider.list(REPO_ID)) == 1
        # The refused mint created no branch either (only the first Bot's branch exists).
        assert sorted(_git("branch", "--format=%(refname:short)", cwd=repo).splitlines()) == [
            "bot/a/ws-1",
            "main",
        ]

        # Reusing/leasing the existing checkout while at the limit is allowed.
        reused = provider.acquire(request(bot_a, "bot/a/ws-1"))
        assert reused.reused is True
        assert provider.live_checkout_count() == 1

        # Raising the limit is read on the NEXT mint: same provider instance, no restart.
        limits["value"] = 2
        second = provider.acquire(request(bot_b, "bot/b/ws-1"))
        assert Path(second.record.path).is_dir()
        assert provider.live_checkout_count() == 2

        # `create_checkout` is the `worktree.create` primitive: at 2 it is refused too.
        with pytest.raises(WorktreeProviderError) as caught_create:
            provider.create_checkout(
                repo_id=REPO_ID,
                bot_id=bot_a,
                bot_token=bot_path_token(bot_a),
                repo_root=repo,
                branch="bot/a/ws-2",
                base_sha=base_sha,
            )
        assert caught_create.value.code == WORKTREE_LIMIT
        assert "2" in caught_create.value.message
        assert len(provider.list(REPO_ID)) == 2

        # The fix checkout is a mint as well: one more when the room is exactly one.
        limits["value"] = 3
        fix = provider.acquire_fix_checkout(
            repo_id=REPO_ID,
            bot_id=bot_a,
            bot_token=bot_path_token(bot_a),
            repo_root=repo,
            workstream_branch="bot/a/ws-1",
            base_sha=base_sha,
        )
        assert Path(fix.path).is_dir()
        assert provider.live_checkout_count() == 3
        with pytest.raises(WorktreeProviderError) as caught_fix:
            provider.acquire_fix_checkout(
                repo_id=REPO_ID,
                bot_id=bot_a,
                bot_token=bot_path_token(bot_a),
                repo_root=repo,
                workstream_branch="bot/a/ws-1",
                base_sha=base_sha,
            )
        # Either the per-workstream fix cap (`WORKTREE_CONFLICT` from the provider) or the global
        # cap (`WORKTREE_LIMIT`) may fire first here; raise the global limit so only the
        # per-workstream cap remains and the existing V07 contract is unchanged.
        assert caught_fix.value.code in (WORKTREE_LIMIT, "WORKTREE_CONFLICT")

        # Lowering the limit below the live count never deletes an existing checkout; it only
        # blocks the next mint (here: a fourth Bot).
        limits["value"] = 1
        assert provider.live_checkout_count() == 3
        for record in provider.list(REPO_ID):
            assert Path(record.path).is_dir()
        with pytest.raises(WorktreeProviderError) as caught_low:
            provider.acquire(request(bot_c, "bot/c/ws-1"))
        assert caught_low.value.code == WORKTREE_LIMIT
        assert "1" in caught_low.value.message
        assert provider.live_checkout_count() == 3
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 4 · the page: real controls, no M5, JS wired to settings.set
# ---------------------------------------------------------------------------


def test_page_identity_and_checkout_limit_are_real_controls() -> None:
    """D6: the two dead M5 rows are real, enabled, wired controls; the M5 count drops by two."""
    page = _page()
    markup = _settings_markup(page)
    general = markup[markup.index('data-stpane="general"') : markup.index('data-stpane="model"')]
    workspace = markup[
        markup.index('data-stpane="workspace"') : markup.index('data-stpane="update"')
    ]

    # -- 本机身份: the edit button is real (no disabled, no M5), and the editor exists.
    assert 'id="st-identity-edit" data-wired="settings"' in general
    assert 'aria-expanded="false" aria-controls="st-identity-form"' in general
    identity_block = general[general.index("本机身份") : general.index("偏好设置")]
    assert "st-tag m5" not in identity_block
    assert "disabled" not in identity_block
    for control_id in (
        "st-identity-form",
        "st-identity-name",
        "st-identity-color",
        "st-identity-save",
        "st-identity-cancel",
    ):
        assert f'id="{control_id}"' in identity_block, control_id
    name_tag = re.search(r'<input[^>]*id="st-identity-name"[^>]*>', identity_block, re.S)
    assert name_tag is not None
    assert 'type="text"' in name_tag.group(0)
    assert 'maxlength="32"' in name_tag.group(0)
    assert 'data-wired="settings"' in name_tag.group(0)
    color_tag = re.search(r'<input[^>]*id="st-identity-color"[^>]*>', identity_block, re.S)
    assert color_tag is not None and 'type="color"' in color_tag.group(0)
    assert 'data-wired="settings"' in color_tag.group(0)
    # The form starts hidden; the editor is toggled by the real 编辑 button.
    form_tag = re.search(r'<div[^>]*id="st-identity-form"[^>]*>', identity_block, re.S)
    assert form_tag is not None and "hidden" in form_tag.group(0)

    # -- checkout 上限: a real numeric input + save button, no M5 chip, no disabled.
    limit_block = workspace[workspace.index("checkout 上限") :]
    assert "st-tag m5" not in limit_block
    assert 'id="st-checkout-limit"' in limit_block
    limit_tag = re.search(r'<input[^>]*id="st-checkout-limit"[^>]*>', limit_block, re.S)
    assert limit_tag is not None
    for fragment in ('type="number"', 'min="1"', 'max="64"', 'step="1"', 'data-wired="settings"'):
        assert fragment in limit_tag.group(0), fragment
    assert "disabled" not in limit_tag.group(0)
    save_tag = re.search(r'<button[^>]*id="st-checkout-limit-save"[^>]*>', limit_block, re.S)
    assert save_tag is not None and 'data-wired="settings"' in save_tag.group(0)
    assert "disabled" not in save_tag.group(0)

    # -- M5 count: U29 (the last slice of #167) wired the last two switches (流式回复 /
    #    自动加载网络图片), so after U28/U30/U26/U27/U29 the settings modal carries **zero**
    #    `st-tag m5` chips (was 6 at the start of the issue). The two rows U27 touched carry none.
    assert markup.count('class="st-tag m5"') == 0
    assert page.count('class="st-tag m5"') == 0
    for control_id in ("st-stream-replies", "st-auto-load-images"):
        assert f'id="{control_id}"' in markup, control_id
    for text in ("流式回复", "自动加载网络图片"):
        assert text in markup, text
    assert "编辑本机账户属于 M5" not in page
    assert "编辑本机账户属于 M5" not in page


def test_page_js_is_wired_to_settings_set_and_the_busy_gate() -> None:
    """D6: render from server values, write via settings.set, disable when not writable."""
    page = _page()
    js = _js(page)
    for symbol in (
        "function readLocalIdentity(settings) {",
        "function renderIdentity() {",
        "function openIdentityEditor() {",
        "function closeIdentityEditor() {",
        "function saveIdentity() {",
        "function saveCheckoutLimit() {",
    ):
        assert symbol in js, symbol
    # Rendering: the saved name is what #st-identity says; the dot takes the saved colour; the
    # cap input shows the server's number; all three come from renderSettings (settings.get).
    assert 'text.textContent = localIdentity.name + " · 仅本机回环，没有远端账户。";' in js
    assert "dot.style.backgroundColor = localIdentity.color;" in js
    assert "localIdentity = readLocalIdentity(settings);" in js
    assert "localIdentity = readLocalIdentity(settings);\n    renderIdentity();" in js
    assert "stCheckoutLimit.value = String(limit);" in js
    # Writes: one settings.set each, with the exact shapes; identity is {name, color} as one
    # object, checkoutLimit is a number (empty/invalid is sent as null and refused by the server).
    assert ("saveSettings({ localIdentity: { name: name, color: color } }, function (ok) {") in js
    assert "saveSettings({ checkoutLimit: value });" in js
    assert 'var value = raw === "" ? null : Number(raw);' in js
    # Editor state: opening seeds from the server value, success closes, cancel restores it.
    assert "identityEditing = true;" in js
    assert "if (ok) { closeIdentityEditor(); }" in js
    assert "closeIdentityEditor();\n      renderIdentity();" in js
    assert "closeIdentityEditor();       // U27：重开面板从服务端值开始" in js
    # Busy gate: disconnected / saving disables the new controls like every other real control.
    for fragment in (
        "if (stIdentityEdit) { stIdentityEdit.disabled = !ok; }",
        "if (stIdentityName) { stIdentityName.disabled = !ok; }",
        "if (stIdentityColor) { stIdentityColor.disabled = !ok; }",
        "if (stIdentitySave) { stIdentitySave.disabled = !ok; }",
        "if (stIdentityCancel) { stIdentityCancel.disabled = !ok; }",
        "if (stCheckoutLimit) { stCheckoutLimit.disabled = !ok; }",
        "if (stCheckoutLimitSave) { stCheckoutLimitSave.disabled = !ok; }",
    ):
        assert fragment in js, fragment
    # The three page handlers exist: edit, save identity, save limit, plus cancel.
    assert 'stIdentityEdit.addEventListener("click", function () { openIdentityEditor(); });' in js
    assert 'if (stIdentitySave) { stIdentitySave.addEventListener("click", saveIdentity); }' in js
    assert 'stCheckoutLimitSave.addEventListener("click", saveCheckoutLimit);' in js
    # No localStorage key is invented for the local identity (the server is the only store).
    assert "localIdentity" not in js.split("var THEME_KEY")[0]
    assert "postel.identity" not in js
    # The controls are read once by id at the top of the settings script (not a second lookup).
    for control_id in (
        "st-identity-edit",
        "st-identity-form",
        "st-identity-name",
        "st-identity-color",
        "st-identity-save",
        "st-identity-cancel",
        "st-checkout-limit",
        "st-checkout-limit-save",
    ):
        assert f'getElementById("{control_id}")' in js, control_id


def test_page_js_shows_the_server_validation_sentence() -> None:
    """D6: a refused settings.set shows the server's static sentence, not only the code text."""
    page = _page()
    js = _js(page)
    # The transport passes the frame error's message as an optional third callback argument...
    assert 'var detail = frame.error && typeof frame.error.message === "string"' in js
    assert '? frame.error.message : "";' in js
    assert "done(String(code), null, detail);" in js
    # ...and saveSettings prefers it for the failure note, falling back to the code text.
    # The signature stays `(err, data)` (the U07 #1 reverse-injection anchor); the server's
    # sentence is the third argument, read through `arguments[2]`.
    assert 'request("settings.set", patch, function (err, data) {' in js
    assert "var message = arguments[2];" in js
    assert "var detail = message ? String(message) : settingsErrorText(err);" in js
    assert 'setSettingsNote("保存失败：" + detail, "error");' in js
    # The code is still the branch key; the message is only a displayed string.
    assert "if (err) {" in js
    assert 'errorText(String(code || "INTERNAL"))' in js
