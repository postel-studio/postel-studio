"""V07 · the wired worktree: submit → review → integrate over the **real frame layer**.

What is real in this file: the kernel (in-process uvicorn running the shipped `create_app`), the
WebSocket connection, the git repository, the SQLite state DB, V02's provider, V03/V04/V05's
services and the 07 §1.3 worktree codes. What is not: the model. One `thread.send` needs a `runs`
row to exist (`worktrees.lease_run_id` is an FK), so the R02 `FakeProvider` seam answers it — the
same seam A02's acceptance scripts use (`POSTEL_ACCEPT_REAL_MODEL` is the opt-in for a real model,
never the default).

The defect this file exists for (D06 §6 F2): `worktree.acquire` used to delegate to S7's git-only
service, so `worktree.get` was permanently `absent`, `worktree.reset` a no-op and
`submission.create` permanently `WORKTREE_CONFLICT` — the whole V04/V05 write path had no happy path
over RPC. Every claim about the user path below is driven by frames, never by a service call.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, cast

import websockets
from websockets.asyncio.client import ClientConnection

from postel_studio.api.protocol_store import SettingsStore
from postel_studio.api.worktrees import WorktreeService
from postel_studio.domain.protocol import Settings
from postel_studio.runtime.fake import (
    DEFAULT_CAPABILITIES,
    FakeProvider,
    FakeStep,
    canonical_script,
)
from postel_studio.runtime.providers import ProviderChunk, ProviderRequest
from postel_studio.storage.db import BotStore, RepoStore
from tests.gateway_util import (
    InProcessKernel,
    decode_frame,
    frame_error_code,
    frame_result,
    in_process_kernel,
)

STEP_TIMEOUT: Final = 30.0
#: The pre-V07 placeholder branch S7 hands out (`gitops/worktrees.py`: `bot/<bot>/workspace`).
PLACEHOLDER: Final = "bot/builder/workspace"


# ---------------------------------------------------------------------------
# Real git, real commits (the worker's own edits, not the kernel's)
# ---------------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.email=worker@example.invalid",
            "-c",
            "user.name=worker",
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


def _commit(checkout: Path, name: str, content: str, message: str) -> str:
    (checkout / name).write_text(content, encoding="utf-8")
    _git("add", "-A", cwd=checkout)
    _git("commit", "-q", "-m", message, cwd=checkout)
    return _git("rev-parse", "HEAD", cwd=checkout).strip()


def _sha(repo: Path, ref: str) -> str:
    return _git("rev-parse", ref, cwd=repo).strip()


def _branches(repo: Path) -> list[str]:
    out = _git("branch", "--format=%(refname:short)", cwd=repo)
    return sorted(line for line in out.splitlines() if line)


def _make_repo(path: Path) -> Path:
    path.mkdir()
    _git("init", "-q", "--initial-branch=main", cwd=path)
    (path / "README.md").write_text("base\n", encoding="utf-8")
    _git("add", "-A", cwd=path)
    _git("commit", "-q", "-m", "base", cwd=path)
    return path


# ---------------------------------------------------------------------------
# The one stand-in: a provider that can hold a run open (R02's FakeProvider seam)
# ---------------------------------------------------------------------------


class _GatedProvider:
    """Streams a canonical R02 reply once the gate opens (keeps the run *live* meanwhile)."""

    capabilities = DEFAULT_CAPABILITIES

    def __init__(self, release: threading.Event) -> None:
        self._release = release

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        del request
        # `_iterate` yields the canonical script, whose steps are chunks (no injected error).
        return cast(AsyncIterator[ProviderChunk], self._iterate())

    async def _iterate(self) -> AsyncIterator[FakeStep]:
        deadline = time.monotonic() + STEP_TIMEOUT
        while not self._release.is_set() and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        for chunk in FakeProvider(script=canonical_script()).script:
            yield chunk


@dataclass
class Plans:
    """The `provider_factory` seam: gated providers when asked, plain scripted ones otherwise."""

    gate: threading.Event = field(default_factory=threading.Event)
    gated: bool = False

    def __call__(self, model: object, config: object) -> object:
        del model, config
        if self.gated and not self.gate.is_set():
            return _GatedProvider(self.gate)
        return FakeProvider(script=canonical_script())


# ---------------------------------------------------------------------------
# A tiny frame client: one request, wait for its answer, fail loudly on a wrong shape
# ---------------------------------------------------------------------------


class Wire:
    """`await wire.ok("bot.create", {...})` → the `data`; `await wire.error(...)` → the code."""

    def __init__(self, ws: ClientConnection) -> None:
        self._ws = ws
        self._counter = 0

    async def frame(
        self, method: str, params: dict[str, object] | None = None
    ) -> dict[str, object]:
        self._counter += 1
        request_id = f"v07-{self._counter}"
        await self._ws.send(
            json.dumps({"type": "req", "id": request_id, "method": method, "params": params or {}})
        )
        deadline = time.monotonic() + STEP_TIMEOUT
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

    async def ok_list(
        self, method: str, params: dict[str, object] | None = None
    ) -> list[dict[str, object]]:
        data = frame_result(await self.frame(method, params))["data"]
        assert isinstance(data, list), f"{method} answered a non-array payload: {data!r}"
        items = [item for item in data if isinstance(item, dict)]
        assert len(items) == len(data), f"{method} answered a non-object array entry: {data!r}"
        return items

    async def error(self, method: str, params: dict[str, object] | None = None) -> str:
        return frame_error_code(await self.frame(method, params))

    async def wait_task(self, task_id: str) -> dict[str, object]:
        deadline = time.monotonic() + STEP_TIMEOUT
        while time.monotonic() < deadline:
            state = await self.ok("task.status", {"taskId": task_id})
            if state.get("state") in ("succeeded", "failed", "cancelled"):
                return state
            await asyncio.sleep(0.02)
        raise AssertionError(f"task {task_id} never reached a terminal state")


# ---------------------------------------------------------------------------
# One kernel per test: real app, real WS, isolated `POSTEL_HOME` (the `state_home` fixture)
# ---------------------------------------------------------------------------


@contextmanager
def _kernel(plans: Plans) -> Iterator[InProcessKernel]:
    with in_process_kernel("/gateway/v07", app_kwargs={"provider_factory": plans}) as kernel:
        yield kernel


def _run(
    kernel: InProcessKernel,
    scenario: Callable[[Wire], Awaitable[dict[str, object]]],
) -> dict[str, object]:
    """Connect one real WS connection, run the scenario coroutine, return what it collected."""

    async def connect() -> dict[str, object]:
        ticket, ws_path = kernel.fetch_page()
        url = kernel.ws_url(ticket, path=ws_path)
        async with websockets.connect(url) as ws:
            return await scenario(Wire(ws))

    result: dict[str, object] = asyncio.run(connect())
    return result


@dataclass
class World:
    """A bound repo and one Bot, produced by frames."""

    repo: Path
    repo_id: str
    bot_id: str


async def _world(wire: Wire, repo: Path, *, name: str = "builder") -> World:
    bound = await wire.ok("repo.bind", {"path": str(repo)})
    repo_id = str(bound["repoId"])
    bot = await wire.ok("bot.create", {"repoId": repo_id, "name": name})
    return World(repo=repo, repo_id=repo_id, bot_id=str(bot["botId"]))


def _dict(value: object) -> dict[str, object]:
    assert isinstance(value, dict), value
    return value


def _dict_list(value: object) -> list[dict[str, object]]:
    assert isinstance(value, list), value
    return [_dict(item) for item in value]


def _seed_settings() -> None:
    """The D04 run path resolves `(provider, model)` from settings — nothing else is configured."""
    SettingsStore().write(Settings(default_provider="openai_chat", default_model="test-model"))


# ---------------------------------------------------------------------------
# AC1 · the happy path: acquire → get(ready) → commit → submit → diff → review → integrate
# ---------------------------------------------------------------------------


def test_v07_submit_review_integrate_happy_path_over_ws(state_home: Path, tmp_path: Path) -> None:
    """The M5 §1.1 path, frame by frame — nothing here is a service call.

    Before V07 this scenario could not survive its third frame (`submission.create` →
    `WORKTREE_CONFLICT`), which is exactly D06 §6 F2's measurement.
    """
    repo = _make_repo(tmp_path / "repo")
    main_before = _sha(repo, "refs/heads/main")
    plans = Plans()

    async def scenario(wire: Wire) -> dict[str, object]:
        world = await _world(wire, repo)
        # 1 · the gesture the Workspace panel sends, with no workstream allocated beforehand.
        acquired = await wire.ok(
            "worktree.acquire", {"repoId": world.repo_id, "botId": world.bot_id}
        )
        checkout = Path(str(acquired["path"]))
        # 2 · the M4 row exists and is ready (permanently `absent` before this slice).
        detail = await wire.ok("worktree.get", {"repoId": world.repo_id, "botId": world.bot_id})
        workstreams = await wire.ok_list("workstream.list", {"repoId": world.repo_id})
        assert len(workstreams) == 1, workstreams
        # 3 · the worker commits in the checkout the kernel just gave it.
        committed = _commit(checkout, "feature.txt", "feature\n", "work: feature")
        # 4 · submit → diff → review → decide → integrate, all over the wire.
        created = await wire.ok(
            "submission.create",
            {"workstreamId": workstreams[0]["workstreamId"], "title": "Add the feature"},
        )
        submission_id = str(created["submissionId"])
        diff = await wire.ok("submission.diff", {"submissionId": submission_id})
        started = await wire.ok("review.start", {"submissionId": submission_id})
        comment = await wire.ok(
            "review.comment",
            {"submissionId": submission_id, "body": "looks good", "authorKind": "user"},
        )
        decided = await wire.ok(
            "review.decide",
            {
                "submissionId": submission_id,
                "decision": "accepted",
                "decidedBy": "human:reviewer",
            },
        )
        outcome = await wire.ok(
            "submission.integrate",
            {"submissionId": submission_id, "integratedBy": "human:maintainer"},
        )
        return {
            "acquired": acquired,
            "detail": detail,
            "workstream": _dict(workstreams[0]),
            "committed": committed,
            "created": created,
            "diff": diff,
            "started": started,
            "comment": comment,
            "decided": decided,
            "outcome": outcome,
        }

    with _kernel(plans) as kernel:
        out = _run(kernel, scenario)

    acquired = _dict(out["acquired"])
    detail = _dict(out["detail"])
    workstream = _dict(out["workstream"])
    created = _dict(out["created"])
    outcome = _dict(out["outcome"])
    committed = str(out["committed"])

    # -- the acquisition: one row, the workstream's branch, a real checkout ----------------
    assert acquired["branch"] == workstream["branch"]
    assert acquired["branch"] != PLACEHOLDER, "the S7 placeholder branch is gone"
    # doc 19 §2's scheme: `bot/<bot-slug>/<workstream-ulid-bare>`.
    assert str(acquired["branch"]) == f"bot/builder/{str(workstream['workstreamId'])[3:]}".lower()
    assert Path(str(acquired["path"])).is_dir() and acquired["reused"] is False
    assert detail["state"] == "ready" and detail["worktreeId"] is not None
    assert detail["branch"] == workstream["branch"]
    assert detail["leaseRunId"] is None and detail["dirty"] is False
    checkouts = _dict_list(detail["checkouts"])
    assert [item["tracked"] for item in checkouts] == [True]
    assert checkouts[0]["branch"] == workstream["branch"]
    assert str(checkouts[0]["headSha"]).startswith(str(acquired["headSha"]))

    # -- the submission: the worker's commit becomes the submission head, the diff is real --
    # V04 squashes the WIP (doc 19 §3): the recorded head is a fresh commit whose parent is the
    # workstream's base, so it is *not* the worker's commit id but it carries the same tree.
    head = str(created["headSha"])
    assert str(created["baseSha"]) == str(workstream["baseSha"]) == main_before
    assert created["state"] == "open"
    assert head != committed, "submit squashes the worker's WIP commit"
    assert _sha(repo, f"{head}^") == main_before
    assert _git("show", f"{head}:feature.txt", cwd=repo).strip() == "feature"
    # The linked checkout follows the ref V04 moved (CAS `update-ref`), so the worker sees the
    # submission head too — that is what `review.comment` writes line numbers against.
    assert _sha(Path(str(acquired["path"])), "HEAD") == head
    diff = _dict(out["diff"])
    assert diff["headSha"] == head and "+feature" in str(diff["patch"])
    stat = _dict(diff["stat"])
    assert stat["filesChanged"] == 1 and int(str(stat["insertions"])) >= 1

    # -- the review: start / comment / decide ----------------------------------------------
    started = _dict(out["started"])
    assert started["state"] == "in_review" and started["submissionId"] == str(
        created["submissionId"]
    )
    # The comment lands on round 1 of this submission; the decision closes it as accepted.
    comment = _dict(out["comment"])
    assert comment["roundId"] and comment["authorKind"] == "user"
    assert comment["body"] == "looks good"
    decided = _dict(out["decided"])
    assert decided["state"] == "accepted"

    # -- the integration: main moved, ff-only, to the submission's head --------------------
    assert outcome["integrated"] is True and outcome["refusalCode"] is None
    assert outcome["mainBefore"] == main_before
    assert outcome["mainAfter"] == head == outcome["integrationSha"]
    gates = _dict_list(outcome["gates"])
    assert gates and all(gate["ok"] is True for gate in gates), gates
    # git's own answer, not the kernel's: `main` really moved to the submission head.
    assert _sha(repo, "refs/heads/main") == head


# ---------------------------------------------------------------------------
# AC2 · one checkout, one branch: a second acquire reuses instead of branching again
# ---------------------------------------------------------------------------


def test_v07_acquire_is_idempotent_on_one_checkout_and_one_branch(
    state_home: Path, tmp_path: Path
) -> None:
    repo = _make_repo(tmp_path / "repo")
    plans = Plans()
    before: list[str] = []
    after: list[str] = []

    async def scenario(wire: Wire) -> dict[str, object]:
        world = await _world(wire, repo)
        first = await wire.ok("worktree.acquire", {"repoId": world.repo_id, "botId": world.bot_id})
        before.extend(_branches(repo))
        second = await wire.ok("worktree.acquire", {"repoId": world.repo_id, "botId": world.bot_id})
        after.extend(_branches(repo))
        workstreams = await wire.ok_list("workstream.list", {"repoId": world.repo_id})
        detail = await wire.ok("worktree.get", {"repoId": world.repo_id, "botId": world.bot_id})
        return {"first": first, "second": second, "workstreams": workstreams, "detail": detail}

    with _kernel(plans) as kernel:
        out = _run(kernel, scenario)

    first = _dict(out["first"])
    second = _dict(out["second"])
    assert first["reused"] is False and second["reused"] is True
    assert second["path"] == first["path"] and second["branch"] == first["branch"]
    # Exactly one workstream, one bot branch — the placeholder is never created.
    assert len(_dict_list(out["workstreams"])) == 1
    assert before == after
    assert [name for name in after if name.startswith("bot/")] == [first["branch"]]


# ---------------------------------------------------------------------------
# AC3 · the migration: an S7 placeholder checkout is adopted, bytes included
# ---------------------------------------------------------------------------


def test_v07_legacy_placeholder_checkout_is_adopted(state_home: Path, tmp_path: Path) -> None:
    """An install that already has an S7 workspace keeps it (V07 D4), on the new branch."""
    repo = _make_repo(tmp_path / "repo")
    plans = Plans()

    async def scenario(wire: Wire) -> dict[str, object]:
        world = await _world(wire, repo)
        # The pre-V07 state: S7's service creates a checkout on `bot/builder/workspace`, no row.
        with RepoStore() as repos, BotStore() as bots:
            legacy = WorktreeService(repos, bots).acquire(
                {"repoId": world.repo_id, "botId": world.bot_id}
            )
        legacy_path = Path(str(legacy["path"]))
        (legacy_path / "uncommitted.txt").write_text("work in progress\n", encoding="utf-8")
        assert _sha(repo, f"refs/heads/{PLACEHOLDER}") == _sha(repo, "refs/heads/main")
        acquired = await wire.ok(
            "worktree.acquire", {"repoId": world.repo_id, "botId": world.bot_id}
        )
        detail = await wire.ok("worktree.get", {"repoId": world.repo_id, "botId": world.bot_id})
        return {"acquired": acquired, "detail": detail, "legacy": legacy}

    with _kernel(plans) as kernel:
        out = _run(kernel, scenario)

    acquired = _dict(out["acquired"])
    detail = _dict(out["detail"])
    legacy = _dict(out["legacy"])
    path = Path(str(acquired["path"]))
    # The same directory, migrated onto the workstream branch — and its bytes survived.
    assert str(path) == str(legacy["path"])
    assert (path / "uncommitted.txt").read_text(encoding="utf-8") == "work in progress\n"
    assert acquired["reused"] is False
    assert acquired["branch"] != PLACEHOLDER
    assert detail["state"] == "dirty" and detail["branch"] == acquired["branch"]
    # git's answer: the checkout is on the new branch, at the same commit.
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=path).strip() == acquired["branch"]
    assert _sha(path, "HEAD") == _sha(repo, "refs/heads/main")


# ---------------------------------------------------------------------------
# AC4 · WORKTREE_BUSY — a live run holds the lease
# ---------------------------------------------------------------------------


def test_v07_busy_lease_blocks_acquire_and_reset(state_home: Path, tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo")
    plans = Plans(gated=True)
    _seed_settings()

    async def scenario(wire: Wire) -> dict[str, object]:
        world = await _world(wire, repo)
        acquired = await wire.ok(
            "worktree.acquire", {"repoId": world.repo_id, "botId": world.bot_id}
        )
        thread = await wire.ok("thread.create", {"kind": "bot", "botId": world.bot_id})
        sent = await wire.ok("thread.send", {"threadId": thread["threadId"], "body": "hold"})
        run_id = str(_dict(sent["run"])["runId"])
        # The run leases this Bot's workspace (doc 19 §1: "a run holds it").
        leased = await wire.ok(
            "worktree.acquire",
            {"repoId": world.repo_id, "botId": world.bot_id, "runId": run_id},
        )
        detail = await wire.ok("worktree.get", {"repoId": world.repo_id, "botId": world.bot_id})
        busy_acquire = await wire.error(
            "worktree.acquire", {"repoId": world.repo_id, "botId": world.bot_id}
        )
        busy_reset = await wire.error(
            "worktree.reset",
            {"repoId": world.repo_id, "botId": world.bot_id, "confirm": True},
        )
        after_refusals = await wire.ok(
            "worktree.get", {"repoId": world.repo_id, "botId": world.bot_id}
        )
        released = await wire.ok(
            "worktree.release", {"repoId": world.repo_id, "botId": world.bot_id}
        )
        freed = await wire.ok(
            "worktree.reset", {"repoId": world.repo_id, "botId": world.bot_id, "confirm": True}
        )
        return {
            "acquired": acquired,
            "leased": leased,
            "detail": detail,
            "busy_acquire": busy_acquire,
            "busy_reset": busy_reset,
            "after_refusals": after_refusals,
            "released": released,
            "freed": freed,
            "path": acquired["path"],
        }

    with _kernel(plans) as kernel:
        try:
            out = _run(kernel, scenario)
        finally:
            plans.gate.set()

    path = Path(str(out["path"]))
    leased = _dict(out["leased"])
    detail = _dict(out["detail"])
    # The lease is visible on the row, on the same checkout.
    assert leased["branch"] == _dict(out["acquired"])["branch"]
    assert detail["state"] == "leased" and detail["leaseRunId"]
    # Both refusals are the registered code, not the coarse `WORKTREE_CONFLICT`.
    assert out["busy_acquire"] == "WORKTREE_BUSY"
    assert out["busy_reset"] == "WORKTREE_BUSY"
    # Refusing is not doing: the row is still leased and the checkout still on disk.
    after = _dict(out["after_refusals"])
    assert after["state"] == "leased" and path.is_dir()
    # `release` clears the lease and keeps the directory (doc 19 §1's release).
    released = _dict(out["released"])
    assert released["removed"] is False and released["released"] is True
    assert path.is_dir()
    # With the lease gone the destructive path works again.
    freed = _dict(out["freed"])
    assert freed["reset"] is True


# ---------------------------------------------------------------------------
# AC5 · WORKTREE_DIRTY — a dirty reset without `confirm`
# ---------------------------------------------------------------------------


def test_v07_dirty_reset_without_confirm_is_refused(state_home: Path, tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo")
    plans = Plans()

    async def scenario(wire: Wire) -> dict[str, object]:
        world = await _world(wire, repo)
        acquired = await wire.ok(
            "worktree.acquire", {"repoId": world.repo_id, "botId": world.bot_id}
        )
        path = Path(str(acquired["path"]))
        (path / "wip.txt").write_text("not committed yet\n", encoding="utf-8")
        code = await wire.error("worktree.reset", {"repoId": world.repo_id, "botId": world.bot_id})
        detail = await wire.ok("worktree.get", {"repoId": world.repo_id, "botId": world.bot_id})
        return {"code": code, "detail": detail, "path": str(path)}

    with _kernel(plans) as kernel:
        out = _run(kernel, scenario)

    assert out["code"] == "WORKTREE_DIRTY"
    # Nothing was discarded: the file is still there and the row still says dirty.
    path = Path(str(out["path"]))
    assert (path / "wip.txt").read_text(encoding="utf-8") == "not committed yet\n"
    detail = _dict(out["detail"])
    # `dirty` is git's answer (the row is only healed by the next operation — V02's rule), and the
    # file the user would have lost is still exactly where they left it.
    assert detail["dirty"] is True


def test_v07_confirm_reset_checkpoints_then_resets(state_home: Path, tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo")
    plans = Plans()

    async def scenario(wire: Wire) -> dict[str, object]:
        world = await _world(wire, repo)
        acquired = await wire.ok(
            "worktree.acquire", {"repoId": world.repo_id, "botId": world.bot_id}
        )
        path = Path(str(acquired["path"]))
        (path / "wip.txt").write_text("throw me away\n", encoding="utf-8")
        reset = await wire.ok(
            "worktree.reset",
            {"repoId": world.repo_id, "botId": world.bot_id, "confirm": True},
        )
        detail = await wire.ok("worktree.get", {"repoId": world.repo_id, "botId": world.bot_id})
        return {"reset": reset, "detail": detail, "path": str(path), "branch": acquired["branch"]}

    with _kernel(plans) as kernel:
        out = _run(kernel, scenario)

    reset = _dict(out["reset"])
    assert reset["reset"] is True and reset["discardedFiles"] == 1
    assert reset["wipCommit"] and reset["discardedDiffSha256"]
    path = Path(str(out["path"]))
    # The discarded work is a real WIP commit (doc 19 §1: "the checkpoint sha is in the audit
    # event"): not on the branch — reset hard-resets back to the pre-checkpoint HEAD — but
    # recoverable by that sha, which is the whole point of checkpointing first.
    assert not (path / "wip.txt").exists()
    assert _git("show", f"{reset['wipCommit']}:wip.txt", cwd=repo).strip() == "throw me away"
    subject = _git("log", "--format=%s", f"{reset['wipCommit']}", "-n", "1", cwd=repo).strip()
    assert subject.startswith("wip(reset)")
    # The branch is back at its pre-checkpoint HEAD, so the WIP commit is the audited escape hatch
    # rather than part of the submission history.
    assert str(reset["wipCommit"]) not in _git("log", "--format=%H", str(out["branch"]), cwd=repo)
    assert _sha(repo, str(out["branch"])) == _sha(repo, "refs/heads/main")
    detail = _dict(out["detail"])
    assert detail["state"] == "ready" and detail["dirty"] is False


# ---------------------------------------------------------------------------
# AC6 · WORKTREE_LIMIT — doc 19 §1's second fix checkout
# ---------------------------------------------------------------------------


def test_v07_second_fix_checkout_hits_the_limit(state_home: Path, tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo")
    plans = Plans()

    async def scenario(wire: Wire) -> dict[str, object]:
        world = await _world(wire, repo)
        await wire.ok("worktree.acquire", {"repoId": world.repo_id, "botId": world.bot_id})
        first = await wire.ok(
            "worktree.acquire",
            {"repoId": world.repo_id, "botId": world.bot_id, "purpose": "fix"},
        )
        code = await wire.error(
            "worktree.acquire",
            {"repoId": world.repo_id, "botId": world.bot_id, "purpose": "fix"},
        )
        detail = await wire.ok("worktree.get", {"repoId": world.repo_id, "botId": world.bot_id})
        return {"first": first, "code": code, "detail": detail}

    with _kernel(plans) as kernel:
        out = _run(kernel, scenario)

    first = _dict(out["first"])
    assert first["purpose"] == "fix" and first["index"] == 1
    assert Path(str(first["path"])).is_dir()
    assert out["code"] == "WORKTREE_LIMIT"
    # main + exactly one fix checkout, and the limit did not create a third directory.
    checkouts = _dict_list(_dict(out["detail"])["checkouts"])
    assert [item["tracked"] for item in checkouts] == [True, False]


# ---------------------------------------------------------------------------
# AC7 · the M3 task flow takes the same path (V07 D5)
# ---------------------------------------------------------------------------


def test_v07_dispatch_uses_the_same_worktree_path(state_home: Path, tmp_path: Path) -> None:
    """No `worktree.acquire` first: the orchestrator's acquisition is the wired one.

    Before V07 the orchestrator called S7 directly, so a dispatched task worked in a checkout on
    `bot/<bot>/workspace` with no row — the same Bot then had an unsubmittable workspace.
    """
    repo = _make_repo(tmp_path / "repo")
    plans = Plans()

    async def scenario(wire: Wire) -> dict[str, object]:
        world = await _world(wire, repo)
        dispatched = await wire.ok(
            "task.dispatch", {"botId": world.bot_id, "prompt": "look around and answer"}
        )
        task = await wire.wait_task(str(dispatched["taskId"]))
        detail = await wire.ok("worktree.get", {"repoId": world.repo_id, "botId": world.bot_id})
        workstreams = await wire.ok_list("workstream.list", {"repoId": world.repo_id})
        acquired = await wire.ok(
            "worktree.acquire", {"repoId": world.repo_id, "botId": world.bot_id}
        )
        return {
            "task": task,
            "detail": detail,
            "workstreams": workstreams,
            "acquired": acquired,
        }

    with _kernel(plans) as kernel:
        out = _run(kernel, scenario)

    assert _dict(out["task"])["state"] == "succeeded"
    detail = _dict(out["detail"])
    workstreams = _dict_list(out["workstreams"])
    assert len(workstreams) == 1
    # The dispatch allocated the workstream and wrote the row on its branch.
    assert detail["state"] == "ready" and detail["worktreeId"] is not None
    assert detail["branch"] == workstreams[0]["branch"]
    assert _dict(out["acquired"])["branch"] == workstreams[0]["branch"]
    # And no placeholder branch was ever created for this Bot.
    assert PLACEHOLDER not in _branches(repo)


# ---------------------------------------------------------------------------
# AC8 · `baseRef` still means something: it seeds the workstream's base
# ---------------------------------------------------------------------------


def test_v07_base_ref_seeds_the_workstream_base(state_home: Path, tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "repo")
    _git("checkout", "-q", "-b", "feature", cwd=repo)
    feature_sha = _commit(repo, "feature.txt", "feature\n", "feature work")
    _git("checkout", "-q", "main", cwd=repo)
    plans = Plans()

    async def scenario(wire: Wire) -> dict[str, object]:
        world = await _world(wire, repo)
        acquired = await wire.ok(
            "worktree.acquire",
            {"repoId": world.repo_id, "botId": world.bot_id, "baseRef": "feature"},
        )
        workstreams = await wire.ok_list("workstream.list", {"repoId": world.repo_id})
        bad_shape = await wire.error(
            "worktree.acquire",
            {"repoId": world.repo_id, "botId": world.bot_id, "baseRef": "-x"},
        )
        missing = await wire.error(
            "worktree.acquire",
            {"repoId": world.repo_id, "botId": world.bot_id, "baseRef": "no-such-branch"},
        )
        return {
            "acquired": acquired,
            "workstream": _dict(workstreams[0]),
            "bad_shape": bad_shape,
            "missing": missing,
        }

    with _kernel(plans) as kernel:
        out = _run(kernel, scenario)

    acquired = _dict(out["acquired"])
    workstream = _dict(out["workstream"])
    # The explicit base is both the workstream's base and the checkout's start point.
    assert workstream["baseSha"] == feature_sha
    assert acquired["headSha"] == feature_sha[:8]
    assert out["bad_shape"] == "INVALID_PARAMS"
    assert out["missing"] == "BAD_BASE_REF"


# ---------------------------------------------------------------------------
# AC9 · after an integration the next workstream gets the same checkout (V07 D6)
# ---------------------------------------------------------------------------


def test_v07_after_integration_the_next_workstream_reuses_the_checkout(
    state_home: Path, tmp_path: Path
) -> None:
    """Merging ends the workstream, not the Bot's workspace.

    A Bot has one `worktrees` row (`UNIQUE(repo_id, bot_id)`) but works through several workstreams;
    after `submission.integrate` the merged workstream leaves the row on a branch nobody can submit
    to. The next acquisition has to hand the checkout to the new workstream — and must refuse while
    the tree still holds uncommitted work (never silently move a user's tree).
    """
    repo = _make_repo(tmp_path / "repo")
    plans = Plans()

    async def scenario(wire: Wire) -> dict[str, object]:
        world = await _world(wire, repo)
        first = await wire.ok("worktree.acquire", {"repoId": world.repo_id, "botId": world.bot_id})
        checkout = Path(str(first["path"]))
        committed = _commit(checkout, "one.txt", "one\n", "work: one")
        workstreams = await wire.ok_list("workstream.list", {"repoId": world.repo_id})
        created = await wire.ok(
            "submission.create",
            {"workstreamId": workstreams[0]["workstreamId"], "title": "Add one"},
        )
        submission_id = str(created["submissionId"])
        await wire.ok("review.start", {"submissionId": submission_id})
        await wire.ok(
            "review.decide",
            {
                "submissionId": submission_id,
                "decision": "accepted",
                "decidedBy": "human:reviewer",
            },
        )
        merged = await wire.ok(
            "submission.integrate",
            {"submissionId": submission_id, "integratedBy": "human:maintainer"},
        )
        # Uncommitted work blocks the hand-off: the checkout must not move under it.
        (checkout / "uncommitted.txt").write_text("later\n", encoding="utf-8")
        refused = await wire.error(
            "worktree.acquire", {"repoId": world.repo_id, "botId": world.bot_id}
        )
        kept = (checkout / "uncommitted.txt").read_text(encoding="utf-8")
        await wire.ok(
            "worktree.reset",
            {"repoId": world.repo_id, "botId": world.bot_id, "confirm": True},
        )
        second = await wire.ok("worktree.acquire", {"repoId": world.repo_id, "botId": world.bot_id})
        detail = await wire.ok("worktree.get", {"repoId": world.repo_id, "botId": world.bot_id})
        after = await wire.ok_list("workstream.list", {"repoId": world.repo_id})
        return {
            "first": first,
            "committed": committed,
            "merged": merged,
            "refused": refused,
            "kept": kept,
            "second": second,
            "detail": detail,
            "workstreams": after,
            "path": str(checkout),
        }

    with _kernel(plans) as kernel:
        out = _run(kernel, scenario)

    first = _dict(out["first"])
    second = _dict(out["second"])
    merged = _dict(out["merged"])
    detail = _dict(out["detail"])
    # The integration merged the workstream (bookkeeping) and advanced main to the submission head.
    assert merged["integrated"] is True and merged["mainAfter"] == merged["integrationSha"]
    assert _sha(repo, "refs/heads/main") == str(merged["integrationSha"])
    # The dirty tree blocked the hand-off, and kept its bytes.
    assert out["refused"] == "WORKTREE_CONFLICT"
    assert out["kept"] == "later\n"
    # After the explicit reset the same directory serves the new workstream.
    assert second["path"] == first["path"] == out["path"]
    assert second["branch"] != first["branch"], "a new workstream means a new branch"
    # `reused` is S7's answer about the *directory* (it existed, nothing was created), not about the
    # branch: the workstream hand-off moved the same checkout onto the new ref.
    assert second["reused"] is True
    assert detail["state"] == "ready" and detail["branch"] == second["branch"]
    workstreams = _dict_list(out["workstreams"])
    assert len(workstreams) == 2, workstreams
    assert {item["state"] for item in workstreams} == {"merged", "active"}
    # git agrees: the checkout is on the new branch, based on the merged main.
    checkout = Path(str(out["path"]))
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=checkout).strip() == second["branch"]
    assert _sha(repo, str(second["branch"])) == _sha(repo, "refs/heads/main")
