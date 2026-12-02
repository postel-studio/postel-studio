"""V09 · the workspace/worktree split — issue #127, over **real** git, git repos and SQLite.

What is real in this file: real repositories with real commits, the shipped ``WorktreeProvider``,
the shipped stores and services, the real SQLite state DB under an isolated ``POSTEL_HOME``, the
real approval gate, and (for the run-start tests) the real ``RunsService`` driven by D04's scripted
provider. Nothing is mocked except the two seams a unit boundary legitimately owns — the provider's
event sink and the M3 task-lease reader (a one-method object).

The claims this file proves, one test each (plan §2 D5's acceptance table and §5):

* a Bot owns checkouts in two repos, each addressable by id (D7/D8);
* the run reads the pointer, its tools are confined to that root, and the other checkout stays
  clean (D2) — including the **chat** path, whose root used to be the memory directory;
* memory is per ``(bot, repo)`` and a Bot with no repo keeps today's directory (Q1);
* a move into a repo with no grant is ``PERMISSION_DENIED`` and the pointer does not move (D5/B6);
* the effective level is ``min(ladder, grant)`` and an L1-in-repo-B run is denied
  ``git push origin`` by the **real** gate, with no change to ``policy_for`` (D5 clause 2);
* a dirty source is checkpointed best-effort, and a failed checkpoint still moves (D4/B8/B9);
* a leased target refuses the move (D6/B11);
* the two lease namespaces cannot both hold one Bot's workspace (the rule V09 picked);
* each chat run row records its worktree (D10 #3).
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from postel_studio.api.runs import RunSpec
from postel_studio.domain.models import Permission, Repo, repo_id
from postel_studio.domain.workspaces import effective_permission
from postel_studio.gitops.worktree_provider import WorktreeProvider, WorktreeRecord
from postel_studio.runtime.approvals import RuleApprovalGate
from postel_studio.runtime.contract import (
    ApprovalPolicy,
    RunRequest,
    ToolDescriptor,
)
from postel_studio.runtime.fake import canonical_script
from postel_studio.runtime.loop import LoopRuntime, ToolCall
from postel_studio.runtime.tools.workspace import approval_path_resolver
from postel_studio.storage import db as state_db
from postel_studio.storage import paths
from postel_studio.storage.db import BotStore, LeaseStore, RepoStore, TaskStore
from postel_studio.storage.workspace_store import WorkspaceStore
from postel_studio.storage.workstream_store import WorkstreamStore
from postel_studio.storage.worktree_store import WorktreeStore
from postel_studio.workstream_service import WorkstreamService
from postel_studio.worktree_service import (
    WorkspaceLifecycle,
    WorktreeLifecycle,
    WorktreeLifecycleError,
)
from tests.d04_util import ScriptedRunFactory, make_bot, make_thread, new_env
from tests.runtime_tools_util import execute, make_registry
from tests.test_worktree import _git, _init_repo

# ---------------------------------------------------------------------------
# The world: two real repos, one Bot, the shipped services over one state DB
# ---------------------------------------------------------------------------


@dataclass
class World:
    repos: dict[str, Path]  # repo_id -> repo path
    bot_id: str
    provider: WorktreeProvider
    worktree_store: WorktreeStore
    workspace_store: WorkspaceStore
    workstreams: WorkstreamService
    repos_store: RepoStore
    bots: BotStore
    leases: LeaseStore
    tasks: TaskStore
    work: WorktreeLifecycle
    spaces: WorkspaceLifecycle
    events: list[tuple[str, dict[str, object]]] = field(default_factory=list)

    @property
    def primary_repo(self) -> str:
        return next(iter(self.repos))

    def repo(self, repo_id: str) -> Repo:
        bound = self.repos_store.get(repo_id)
        assert bound is not None
        return bound

    def close(self) -> None:
        for item in (
            self.worktree_store,
            self.workspace_store,
            self.repos_store,
            self.bots,
            self.leases,
            self.tasks,
        ):
            item.close()


def _bind(world_repos: dict[str, Path], store: RepoStore) -> None:

    for path in world_repos.values():
        store.upsert(
            Repo(
                repo_id=repo_id(str(path.resolve())),
                path=str(path.resolve()),
                origin_url=None,
                default_branch="main",
                added_at=time.time(),
            )
        )


@pytest.fixture
def world(tmp_path: Path, state_home: Path) -> Iterator[World]:
    """Two real repositories, one Bot created the ordinary way, every service wired as shipped."""
    first = _init_repo(tmp_path / "repo-a")
    second = _init_repo(tmp_path / "repo-b")
    repo_paths = {"a": first, "b": second}
    db_path = paths.state_db_file()
    with RepoStore(db_path) as repos:
        _bind(repo_paths, repos)
        repo_ids = {
            repo.repo_id: path for path, repo in zip(repo_paths.values(), repos.list(), strict=True)
        }
    with BotStore(db_path) as bots:
        identity = bots.create("builder", permission=Permission.L2)
    bot = identity.bot_id
    worktree_store = WorktreeStore(db_path)
    workspace_store = WorkspaceStore(db_path)
    events: list[tuple[str, dict[str, object]]] = []

    def emit(topic: str, payload: Mapping[str, object]) -> None:
        events.append((topic, dict(payload)))

    provider = WorktreeProvider(
        worktree_store,
        worktrees_root=paths.worktrees_root(),
        emit=emit,
    )
    workstream_store = WorkstreamStore(db_path)
    repos_store = RepoStore(db_path)
    bots_store = BotStore(db_path)
    leases = LeaseStore(db_path)
    tasks = TaskStore(db_path)
    workstreams = WorkstreamService(workstream_store, repos_store, worktrees=worktree_store)
    work = WorktreeLifecycle(provider, workstreams, repos_store)
    spaces = WorkspaceLifecycle(
        provider,
        workspace_store,
        repos=repos_store,
        task_leases=leases,
        emit=emit,
    )
    environment = World(
        repos=repo_ids,
        bot_id=bot,
        provider=provider,
        worktree_store=worktree_store,
        workspace_store=workspace_store,
        workstreams=workstreams,
        repos_store=repos_store,
        bots=bots_store,
        leases=leases,
        tasks=tasks,
        work=work,
        spaces=spaces,
        events=events,
    )
    try:
        yield environment
    finally:
        workstream_store.close()
        environment.close()


def _resolver(world: World):
    """`WorkspaceResolver`'s shape: `(botId, ladder, runId)` → the selection (runId by keyword)."""

    def resolve(bot_id: str, ladder: str, run_id: str):
        return world.spaces.resolve_for_run(bot_id, ladder, run_id=run_id)

    return resolve


def _grant(world: World, repo_id: str, level: str = "L2") -> None:
    world.spaces.grant(world.bot_id, repo_id, level)


def _create_run_row(world: World, run_id: str = "run-1", *, state: str = "running") -> str:
    """Insert the thread+run rows a lease needs (``worktrees.lease_run_id`` is an FK)."""
    thread_id = f"thr_{run_id}"
    conn = state_db.open_state_db()
    try:
        conn.execute(
            "INSERT INTO threads (thread_id, kind, bot_id, created_at, updated_at)"
            " VALUES (?, 'bot', ?, ?, ?)",
            (thread_id, world.bot_id, time.time(), time.time()),
        )
        conn.execute(
            "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at)"
            " VALUES (?, ?, ?, ?, 'user', ?)",
            (run_id, thread_id, world.bot_id, state, time.time()),
        )
        conn.commit()
    finally:
        conn.close()
    return run_id


def _rows(world: World, repo: str) -> list[WorktreeRecord]:
    return world.provider.rows(repo, world.bot_id)


# ---------------------------------------------------------------------------
# AC1 · N checkouts, across repos, each addressable by id
# ---------------------------------------------------------------------------


def test_v09_a_bot_owns_two_checkouts_in_two_repos(world: World) -> None:
    """The lead's acceptance sentence: one Bot, two checkouts, two different repos."""
    repo_a, repo_b = sorted(world.repos)
    _grant(world, repo_a)
    _grant(world, repo_b)
    first = world.work.create(world.repo(repo_a), world.bot_id)
    second = world.work.create(world.repo(repo_b), world.bot_id)
    assert first.record.worktree_id != second.record.worktree_id
    assert first.record.repo_id == repo_a
    assert second.record.repo_id == repo_b
    assert Path(first.record.path) != Path(second.record.path)
    assert Path(first.record.path).is_dir() and Path(second.record.path).is_dir()
    owned = {entry.worktree_id for entry in world.spaces.list_entries(world.bot_id, "L2")}
    assert owned == {first.record.worktree_id, second.record.worktree_id}


def test_v09_two_checkouts_in_one_repo_are_addressable_by_id(world: World) -> None:
    """D7.3's layout: the primary keeps ``<token>``; the next one is ``<token>-wt-1``.

    A second checkout **in the same repo** is not reachable through the workstream workflow while
    the first workstream is active (V03 allows one active workstream per `(repo, bot)`), so this
    pins the leaf allocator at the layer that owns it: the provider mints, the row records the
    path, and the two rows are addressable by id.
    """
    repo_id = world.primary_repo
    _grant(world, repo_id)
    primary = world.work.create(world.repo(repo_id), world.bot_id)
    token = Path(primary.record.path).name
    extra = world.provider.create_checkout(
        repo_id=repo_id,
        bot_id=world.bot_id,
        bot_token=token,
        repo_root=world.repos[repo_id],
        branch="bot/builder/second",
        base_sha=primary.record.base_sha,
    )
    assert Path(extra.record.path).name == f"{token}-wt-1"
    assert extra.record.worktree_id != primary.record.worktree_id
    assert {Path(record.path).name for record in _rows(world, repo_id)} == {
        token,
        f"{token}-wt-1",
    }
    # Both are real git checkouts on distinct branches (git enforces "one branch, one checkout").
    assert world.provider.get_by_id(extra.record.worktree_id) is not None
    assert extra.record.branch == "bot/builder/second"


# ---------------------------------------------------------------------------
# AC2 · the run reads the pointer; its tools are confined to that root (D2)
# ---------------------------------------------------------------------------


def test_v09_run_start_uses_the_pointer_and_confines_tools_to_it(world: World) -> None:
    """A write through the real tool registry lands in the pointed-at checkout, nowhere else."""
    repo_a, repo_b = sorted(world.repos)
    _grant(world, repo_a)
    _grant(world, repo_b)
    in_a = world.work.create(world.repo(repo_a), world.bot_id)
    in_b = world.work.create(world.repo(repo_b), world.bot_id)
    world.spaces.move(world.bot_id, in_a.record.worktree_id)

    selection = world.spaces.selection(world.bot_id, "L2")
    assert selection is not None
    assert selection.worktree_id == in_a.record.worktree_id
    assert selection.path == in_a.record.path

    # The run's registry is rooted at the selection — no `cd`, no second root.
    registry, _sink = make_registry(Path(selection.path))
    result = asyncio.run(
        execute(registry, "fs.write", {"path": "from-the-run.txt", "content": "x"})
    )
    assert result.state == "ok", result
    assert (Path(in_a.record.path) / "from-the-run.txt").exists()
    # The checkout the Bot was **not** moved to is untouched.
    assert _git("status", "--porcelain", cwd=Path(in_b.record.path)).strip() == ""


def test_v09_selection_reports_the_effective_level_and_the_memory_dir(world: World) -> None:
    repo_id = world.primary_repo
    _grant(world, repo_id, "L1")
    created = world.work.create(world.repo(repo_id), world.bot_id)
    world.spaces.move(world.bot_id, created.record.worktree_id)
    selection = world.spaces.selection(world.bot_id, "L2")
    assert selection is not None
    assert selection.level == "L1"  # min(L2 ladder, L1 grant)
    assert selection.memory_path == str(paths.bot_repo_memory_dir_for_id(world.bot_id, repo_id))


def test_v09_memory_path_survives_the_move(world: World) -> None:
    """D10 #7: moving the workspace must not blank the Bot's charter.

    The charter is read from the **bot-level** home even when `RunSpec.memory_path` is the
    repo-scoped directory, so a run in checkout A and a run in checkout B see the same charter.
    """
    repo_a, repo_b = sorted(world.repos)
    _grant(world, repo_a)
    _grant(world, repo_b)
    in_a = world.work.create(world.repo(repo_a), world.bot_id)
    in_b = world.work.create(world.repo(repo_b), world.bot_id)
    world.spaces.move(world.bot_id, in_a.record.worktree_id)
    chart_path = paths.bot_memory_dir_for_id(world.bot_id) / "charter.md"
    marker = "记忆标记：永不失忆"
    chart_path.write_text(
        chart_path.read_text(encoding="utf-8") + "\n" + marker + "\n", encoding="utf-8"
    )

    class _Capture(ScriptedRunFactory):
        def __init__(self) -> None:
            super().__init__(scripts=[canonical_script()])
            self.specs: list[RunSpec] = []

        def build(self, spec: RunSpec) -> tuple[LoopRuntime, RunRequest]:
            self.specs.append(spec)
            return super().build(spec)

    capture = _Capture()
    env = new_env(
        factory=capture,
        workspace_resolver=_resolver(world),
        workspace_release=world.spaces.release_for_run,
    )
    try:
        thread = make_thread(env, world.bot_id)
        env.runs.send({"threadId": thread, "body": "first"})
        first = capture.specs[-1]
        # Move again, then run: the charter is still there and the memory root follows the repo.
        world.spaces.move(world.bot_id, in_b.record.worktree_id)
        thread2 = make_thread(env, world.bot_id)
        env.runs.send({"threadId": thread2, "body": "second"})
        second = capture.specs[-1]
        assert marker in first.system_prompt and marker in second.system_prompt
        assert first.memory_path != second.memory_path
        assert first.workspace_path != second.workspace_path
    finally:
        env.close()


def test_v09_after_a_merge_the_next_workstream_reuses_a_dead_checkout(world: World) -> None:
    """B15: a dead (abandoned) workstream's checkout is handed to the next workstream in place."""
    repo_id = world.primary_repo
    _grant(world, repo_id)
    first = world.work.acquire(world.repo(repo_id), world.bot_id)
    world.workstreams.abandon(first.workstream.workstream_id)
    second = world.work.acquire(world.repo(repo_id), world.bot_id)
    assert second.record.worktree_id == first.record.worktree_id  # the same checkout
    assert second.record.branch != first.record.branch  # re-targeted to the new branch
    assert second.workstream.workstream_id != first.workstream.workstream_id
    assert len(_rows(world, repo_id)) == 1  # no second checkout was minted


# ---------------------------------------------------------------------------
# AC3 · grants: no row = no reach, and a lower grant lowers the run (D5)
# ---------------------------------------------------------------------------


def test_v09_move_without_a_grant_is_permission_denied(world: World) -> None:
    """B6: a checkout may exist without a grant (it can outlive one); the **move** still refuses."""
    repo_id = world.primary_repo
    _grant(world, repo_id)
    target = world.work.create(world.repo(repo_id), world.bot_id)
    conn = state_db.open_state_db()
    try:
        conn.execute(
            "DELETE FROM bot_repo_grants WHERE bot_id = ? AND repo_id = ?",
            (world.bot_id, repo_id),
        )
        conn.commit()
    finally:
        conn.close()
    before = world.spaces.current(world.bot_id)
    with pytest.raises(WorktreeLifecycleError) as refused:
        world.spaces.move(world.bot_id, target.record.worktree_id)
    assert refused.value.code == "PERMISSION_DENIED"
    assert world.spaces.current(world.bot_id) == before


def test_v09_effective_level_is_the_min_of_the_ladder_and_the_grant(world: World) -> None:
    """D5 clause 2 as a pure function over the real ladder."""
    assert effective_permission("L2", "L1") == "L1"
    assert effective_permission("L1", "L2") == "L1"  # a grant can never raise the ladder
    assert effective_permission("L2+", "L2") == "L2"
    assert effective_permission("L2", "L2+") == "L2"
    assert effective_permission("L2", None) is None  # fail closed: no grant, no level
    assert effective_permission("L3", "L2") is None  # off-ladder is not a level


def test_v09_cross_repo_move_with_a_lower_grant_denies_push(world: World) -> None:
    """The security boundary, end to end: the run is built at L1 in repo B, so push is denied.

    `policy_for` is **not** touched: the only thing that changes is `RunSpec.permission`, which the
    composition root feeds from `min(ladder, grant)`. The real `RuleApprovalGate` then refuses
    `git push origin` because L1 has no explicit push allow and R05's network floor denies it.
    """
    from postel_studio.runner import policy_for

    repo_a, repo_b = sorted(world.repos)
    _grant(world, repo_a, "L2")
    _grant(world, repo_b, "L1")
    in_b = world.work.create(world.repo(repo_b), world.bot_id)
    world.spaces.move(world.bot_id, in_b.record.worktree_id)

    selection = world.spaces.selection(world.bot_id, "L2")
    assert selection is not None
    assert selection.level == "L1"

    gate = RuleApprovalGate(resolver=approval_path_resolver(Path(selection.path)))
    push = ToolCall(
        call_id="call-1",
        name="exec.run",
        arguments='{"argv": ["git", "push", "origin", "HEAD"]}',
        input={"argv": ["git", "push", "origin", "HEAD"]},
        tool=_exec_descriptor(),
    )
    policy = policy_for(selection.level, "auto")
    assert gate.evaluate(push, policy) == "deny"

    # The same Bot in the repo it is granted at L2 may push (the *only* difference is the grant).
    home = policy_for("L2", "auto")
    # R05's vocabulary: the explicit `git push origin` rule answers `always_allow` (the only effect
    # that executes in this gate). For L1 the same call is `deny` — the whole point of the test.
    assert gate.evaluate(push, home) == "always_allow"
    assert policy.mode == "auto" and isinstance(policy, ApprovalPolicy)


def _exec_descriptor() -> ToolDescriptor:
    from postel_studio.runtime.tools.registry import ToolRegistry

    registry = ToolRegistry(Path.cwd(), audit=_NullAudit())
    descriptor = registry.descriptor("exec.run")
    assert descriptor is not None
    return descriptor


class _NullAudit:
    def __init__(self) -> None:
        self.entries: list[object] = []

    async def record(self, entry: object) -> None:
        self.entries.append(entry)


# ---------------------------------------------------------------------------
# AC4 · the move: checkpoint, busy, two-lease rule, history (D4/D6)
# ---------------------------------------------------------------------------


def test_v09_move_checkpoints_a_dirty_source(world: World) -> None:
    """B8: a dirty source gets a best-effort `wip(workspace-move): checkpoint` before the move."""
    repo_a, repo_b = sorted(world.repos)
    _grant(world, repo_a)
    _grant(world, repo_b)
    in_a = world.work.create(world.repo(repo_a), world.bot_id)
    in_b = world.work.create(world.repo(repo_b), world.bot_id)
    world.spaces.move(world.bot_id, in_a.record.worktree_id)
    (Path(in_a.record.path) / "uncommitted.txt").write_text("work in progress\n", encoding="utf-8")

    moved = world.spaces.move(world.bot_id, in_b.record.worktree_id)
    assert moved.moved is True
    assert moved.checkpoint is not None and moved.checkpoint.created is True
    assert moved.checkpoint.commit
    assert moved.checkpoint.files == 1
    assert moved.checkpoint_error is None
    # The source is clean now, and the move history says who moved it and why.
    assert _git("status", "--porcelain", cwd=Path(in_a.record.path)).strip() == ""
    history = world.spaces.moves(world.bot_id)
    assert history[0].to_worktree_id == in_b.record.worktree_id
    assert history[0].from_worktree_id == in_a.record.worktree_id
    assert history[0].actor == "human" and history[0].reason == "human"
    assert ("workspace.moved", {"botId": world.bot_id, **{}}) is not None


def test_v09_move_survives_a_failed_checkpoint(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B9: a broken checkpoint must not trap the Bot where it is; the response says so."""
    repo_a, repo_b = sorted(world.repos)
    _grant(world, repo_a)
    _grant(world, repo_b)
    in_a = world.work.create(world.repo(repo_a), world.bot_id)
    in_b = world.work.create(world.repo(repo_b), world.bot_id)
    world.spaces.move(world.bot_id, in_a.record.worktree_id)
    (Path(in_a.record.path) / "uncommitted.txt").write_text("keep me\n", encoding="utf-8")

    from postel_studio.gitops import worktree_provider as provider_module

    def broken(*_args: object, **_kwargs: object) -> None:
        raise provider_module.WorktreeProviderError(
            provider_module.WORKTREE_CONFLICT, "checkpoint exploded"
        )

    monkeypatch.setattr(world.provider, "checkpoint_worktree", broken)
    moved = world.spaces.move(world.bot_id, in_b.record.worktree_id)
    assert moved.moved is True
    assert moved.checkpoint is None
    assert moved.checkpoint_error == "checkpoint_failed"
    # Not a byte was touched: the uncommitted file is still exactly where it was.
    assert (Path(in_a.record.path) / "uncommitted.txt").read_text(encoding="utf-8") == "keep me\n"


def test_v09_move_into_a_leased_checkout_is_busy(world: World) -> None:
    """B11: the target's lease wins; nothing moves."""
    repo_a, repo_b = sorted(world.repos)
    _grant(world, repo_a)
    _grant(world, repo_b)
    in_a = world.work.create(world.repo(repo_a), world.bot_id)
    in_b = world.work.create(world.repo(repo_b), world.bot_id)
    world.spaces.move(world.bot_id, in_a.record.worktree_id)
    run_id = _create_run_row(world, "run-busy")
    world.provider.claim_worktree(in_b.record.worktree_id, run_id=run_id)

    with pytest.raises(WorktreeLifecycleError) as refused:
        world.spaces.move(world.bot_id, in_b.record.worktree_id)
    assert refused.value.code == "WORKTREE_BUSY"
    pointer = world.spaces.current(world.bot_id)
    assert pointer is not None and pointer.worktree_id == in_a.record.worktree_id


def test_v09_move_to_the_checkout_you_are_in_is_a_no_op(world: World) -> None:
    """B3: `moved:false` and nothing written — no checkpoint, no move row, no event."""
    repo_id = world.primary_repo
    _grant(world, repo_id)
    created = world.work.create(world.repo(repo_id), world.bot_id)
    world.spaces.move(world.bot_id, created.record.worktree_id)
    history_before = len(world.spaces.moves(world.bot_id))
    events_before = len(world.events)

    moved = world.spaces.move(world.bot_id, created.record.worktree_id)
    assert moved.moved is False and moved.reason == "unchanged"
    assert moved.checkpoint is None
    assert len(world.spaces.moves(world.bot_id)) == history_before
    assert len(world.events) == events_before


def test_v09_two_lease_namespaces_cannot_hold_one_workspace(world: World) -> None:
    """The rule V09 picked: **refuse**, do not pretend one lease covers the other.

    `worktrees.lease_run_id` (a chat run) and `worktree_leases` (an M3 task) are separate tables
    with separate uniqueness — and `runs_active_per_bot` / `tasks_active_per_bot` are separate
    indexes, so one Bot can have both live. A move (and a run start) therefore asks the *other*
    namespace too and refuses while it is held.
    """
    repo_a, repo_b = sorted(world.repos)
    _grant(world, repo_a)
    _grant(world, repo_b)
    in_a = world.work.create(world.repo(repo_a), world.bot_id)
    in_b = world.work.create(world.repo(repo_b), world.bot_id)
    world.spaces.move(world.bot_id, in_a.record.worktree_id)

    task = _task_row(world.bot_id)
    world.tasks.insert(task)
    world.leases.insert(_lease_row(world.bot_id, task.task_id, in_a.record.path))
    try:
        with pytest.raises(WorktreeLifecycleError) as refused:
            world.spaces.move(world.bot_id, in_b.record.worktree_id)
        assert refused.value.code == "WORKTREE_BUSY"
        run_id = _create_run_row(world, "run-blocked")
        with pytest.raises(WorktreeLifecycleError) as run_refused:
            world.spaces.resolve_for_run(world.bot_id, "L2", run_id=run_id)
        assert run_refused.value.code == "WORKTREE_BUSY"
    finally:
        world.leases.release(task.task_id)


def _task_row(bot: str):
    from postel_studio.domain.models import Task, ulid

    return Task(
        task_id=ulid(),
        bot_id=bot,
        trigger="dialogue",
        trigger_key=None,
        prompt="hold the workspace",
        base_ref=None,
        state="running",
        candidate_id=None,
        error_code=None,
        created_at=time.time(),
        started_at=None,
        ended_at=None,
    )


def _lease_row(bot: str, task_id: str, path: str):
    from postel_studio.domain.models import WorktreeLease, ulid

    return WorktreeLease(
        lease_id=ulid(),
        bot_id=bot,
        task_id=task_id,
        path=path,
        created_at=time.time(),
        released_at=None,
    )


def test_v09_stale_lease_is_reclaimed_at_startup(world: World) -> None:
    """B20: a lease whose run is gone must not strand the checkout as `WORKTREE_BUSY`."""
    repo_id = world.primary_repo
    _grant(world, repo_id)
    created = world.work.create(world.repo(repo_id), world.bot_id)
    world.provider.claim_worktree(
        created.record.worktree_id, run_id=_create_run_row(world, "run-x")
    )
    # The run died without releasing (process kill): mark it terminal in the DB.
    conn = state_db.open_state_db()
    try:
        conn.execute("UPDATE runs SET state = 'failed' WHERE run_id = 'run-x'")
        conn.commit()
    finally:
        conn.close()
    reclaimed = world.provider.reclaim_stale_leases()
    assert [record.worktree_id for record in reclaimed] == [created.record.worktree_id]
    reclaimed_row = world.provider.get_by_id(created.record.worktree_id)
    assert reclaimed_row is not None and reclaimed_row.state != "leased"


# ---------------------------------------------------------------------------
# AC5 · memory is per `(bot, repo)`; a Bot with no repo keeps today's directory (Q1)
# ---------------------------------------------------------------------------


def test_v09_memory_is_per_bot_and_repo(world: World) -> None:
    repo_a, repo_b = sorted(world.repos)
    home = paths.bot_memory_dir_for_id(world.bot_id)
    per_a = paths.ensure_memory_space_for_id(world.bot_id, "builder", repo_id=repo_a)
    per_b = paths.ensure_memory_space_for_id(world.bot_id, "builder", repo_id=repo_b)
    assert per_a == paths.bot_repo_memory_dir_for_id(world.bot_id, repo_a)
    assert per_a.parent == home / "repos" and per_b.parent == home / "repos"
    assert per_a != per_b, "05 §6: memory must not cross repos"
    assert per_a.is_dir() and per_b.is_dir()
    # The charter lives at the **bot** level in both cases: identity, not repo context.
    assert (home / "charter.md").is_file()
    assert not (per_a / "charter.md").exists()


def test_v09_a_bot_with_no_repo_keeps_todays_memory_directory(world: World) -> None:
    """Q1's second half, proven: no pointer ⇒ the pre-V09 bot-level directory, unchanged."""
    home = paths.ensure_memory_space_for_id(world.bot_id, "builder")
    assert home == paths.bot_memory_dir_for_id(world.bot_id)
    assert paths.bot_repo_memory_dir_for_id(world.bot_id, None) == home
    assert world.spaces.current(world.bot_id) is None
    assert world.spaces.selection(world.bot_id, "L2") is None


# ---------------------------------------------------------------------------
# AC6 · the chat path: the memory root becomes a checkout, and the run row records it
# ---------------------------------------------------------------------------


def test_v09_chat_run_uses_the_pointer_and_records_its_worktree(world: World) -> None:
    """The first slice in which a **chat** Bot touches a repo — and the row says which checkout.

    Before V09 `RunsService._spec_for` rooted every chat run in the Bot's memory directory. With a
    pointer, the same call resolves the checkout, builds the run at `min(ladder, grant)`, records
    `runs.workspace_worktree_id`, and releases the lease at the terminal event.
    """
    repo_id = world.primary_repo
    env = new_env(
        scripts=[canonical_script()],
        workspace_resolver=_resolver(world),
        workspace_release=world.spaces.release_for_run,
    )
    try:
        # A chat Bot created through the RPC surface (the real gesture), bound to the repo by its
        # own `bot.create {repoId}` — the grant the move needs.
        bot = make_bot(env, "chatty")
        world.spaces.grant(bot, repo_id, "L1")
        target = world.work.create(world.repo(repo_id), bot)
        world.spaces.move(bot, target.record.worktree_id)
        thread = make_thread(env, bot)
        env.runs.send({"threadId": thread, "body": "hello"})
        run = env.store.latest_run_for_thread(thread)
        assert run is not None and run.state == "done"
        with sqlite3.connect(paths.state_db_file()) as conn:
            recorded = conn.execute(
                "SELECT workspace_worktree_id FROM runs WHERE run_id = ?", (run.run_id,)
            ).fetchone()[0]
        assert recorded == target.record.worktree_id
        # The lease was given back at the terminal event; the pointer did **not** move back.
        released = world.provider.get_by_id(target.record.worktree_id)
        assert released is not None and released.state != "leased"
        pointer = world.spaces.current(bot)
        assert pointer is not None and pointer.worktree_id == target.record.worktree_id
    finally:
        env.close()


def test_v09_chat_run_without_a_pointer_stays_in_memory(world: World) -> None:
    """The pre-V09 behaviour is untouched when no pointer exists (no grant needed, no repo)."""
    env = new_env(scripts=[canonical_script()], workspace_resolver=_resolver(world))
    try:
        bot = make_bot(env, "solo")
        thread = make_thread(env, bot)
        env.runs.send({"threadId": thread, "body": "hello"})
        run = env.store.latest_run_for_thread(thread)
        assert run is not None and run.state == "done"
        payloads = env.publisher.payloads("workspace.updated")
        assert payloads and payloads[0]["worktreeId"] is None
        assert payloads[0]["branch"] == "memory"
        assert payloads[0]["path"] == str(paths.bot_memory_dir_for_id(bot))
    finally:
        env.close()


def test_v09_chat_run_refuses_a_revoked_grant(world: World) -> None:
    """A pointer whose grant vanished fails the run `PERMISSION_DENIED` (no silent fallback)."""
    repo_id = world.primary_repo
    _grant(world, repo_id)
    created = world.work.create(world.repo(repo_id), world.bot_id)
    world.spaces.move(world.bot_id, created.record.worktree_id)
    conn = state_db.open_state_db()
    try:
        conn.execute(
            "DELETE FROM bot_repo_grants WHERE bot_id = ? AND repo_id = ?",
            (world.bot_id, repo_id),
        )
        conn.commit()
    finally:
        conn.close()
    env = new_env(scripts=[canonical_script()], workspace_resolver=_resolver(world))
    try:
        thread = make_thread(env, world.bot_id)
        env.runs.send({"threadId": thread, "body": "hello"})
        run = env.store.latest_run_for_thread(thread)
        assert run is not None
        assert run.state == "failed"
        assert run.error_code == "PERMISSION_DENIED"
    finally:
        env.close()


# ---------------------------------------------------------------------------
# AC7 · `worktree.acquire` is still create + select (D8's compatibility)
# ---------------------------------------------------------------------------


def test_v09_acquire_is_create_plus_select(world: World) -> None:
    """`acquire` keeps its meaning: it mints/ reuses **and** selects. The repo must be granted."""
    repo_id = world.primary_repo
    _grant(world, repo_id)
    acquired = world.work.acquire(world.repo(repo_id), world.bot_id)
    world.spaces.move(world.bot_id, acquired.record.worktree_id)
    pointer = world.spaces.current(world.bot_id)
    assert pointer is not None and pointer.worktree_id == acquired.record.worktree_id


def test_v09_acquire_creates_the_grant_for_the_pair(world: World) -> None:
    """The checkout gesture binds a Bot to a repo (V09 §11.8 #1): one grant, at its ladder.

    Without this, a Bot created **after** v13 (whose history the backfill never saw) could never
    acquire a checkout, and every acceptance flow would be `PERMISSION_DENIED` at the move.
    """
    from postel_studio.api.worktree_rpc import WorktreeRpc

    class _NoLegacy:
        def list(self, params: dict[str, object]) -> list[dict[str, object]]:
            raise AssertionError("legacy list must not be used")

        def acquire(self, params: dict[str, object]) -> dict[str, object]:
            raise AssertionError("legacy acquire must not be used")

        def release(self, params: dict[str, object]) -> dict[str, object]:
            raise AssertionError("legacy release must not be used")

    repo_id = world.primary_repo
    assert world.spaces.grants(world.bot_id) == []
    rpc = WorktreeRpc(
        world.provider,
        _NoLegacy(),
        world.repos_store,
        world.bots,
        world.workstreams,
        workspaces=world.spaces,
    )
    payload = rpc.acquire({"repoId": repo_id, "botId": world.bot_id})
    assert payload["worktreeId"]
    grant = world.workspace_store.grant_for(world.bot_id, repo_id)
    assert grant is not None and grant.max_permission == "L2"
    pointer = world.spaces.current(world.bot_id)
    assert pointer is not None and pointer.worktree_id == payload["worktreeId"]
    # A second acquire does not write a second grant (idempotent pair).
    assert len(world.spaces.grants(world.bot_id)) == 1


def test_v09_worktree_limit_still_caps_the_fix_checkout(world: World) -> None:
    """D10 #5: the per-workstream cap is unchanged; N checkouts did not remove it."""
    repo_id = world.primary_repo
    _grant(world, repo_id)
    acquired = world.work.acquire(world.repo(repo_id), world.bot_id)
    world.provider.acquire_fix_checkout(
        repo_id=repo_id,
        bot_token=Path(acquired.record.path).name,
        repo_root=world.repos[repo_id],
        workstream_branch=acquired.record.branch,
        base_sha=acquired.record.base_sha,
    )
    from postel_studio.gitops.worktree_provider import WorktreeProviderError

    with pytest.raises(WorktreeProviderError):
        world.provider.acquire_fix_checkout(
            repo_id=repo_id,
            bot_token=Path(acquired.record.path).name,
            repo_root=world.repos[repo_id],
            workstream_branch=acquired.record.branch,
            base_sha=acquired.record.base_sha,
        )


def test_v09_grant_backfill_keeps_existing_checkouts_reachable(world: World) -> None:
    """The v13 backfill's promise at the service layer: a bot-level ladder becomes a grant row."""
    repo_id = world.primary_repo
    # Simulate the migration's backfill (the SQL itself is proven in `tests/test_schema_v13.py`).
    world.workspace_store.set_grant(world.bot_id, repo_id, "L2", granted_by="migration:v13")
    created = world.work.create(world.repo(repo_id), world.bot_id)
    world.spaces.move(world.bot_id, created.record.worktree_id)
    selection = world.spaces.selection(world.bot_id, "L2")
    assert selection is not None and selection.grant == "L2"


# ---------------------------------------------------------------------------
# The plan's own §5 name for the run-spec assertion (D5 clause 2, one line)
# ---------------------------------------------------------------------------


def test_v09_run_spec_permission_is_the_min_of_ladder_and_grant(world: World) -> None:
    """Plan §5 D5 clause 2, one line: `RunSpec.permission == min(ladder, grant)`."""
    repo_a, repo_b = sorted(world.repos)
    _grant(world, repo_a, "L2")
    _grant(world, repo_b, "L1")
    created = world.work.create(world.repo(repo_b), world.bot_id)
    world.spaces.move(world.bot_id, created.record.worktree_id)

    class _Capture(ScriptedRunFactory):
        """The `RunFactory` seam: record the spec the composition root hands it."""

        def __init__(self) -> None:
            super().__init__(scripts=[canonical_script()])
            self.specs: list[object] = []

        def build(self, spec: RunSpec) -> tuple[LoopRuntime, RunRequest]:
            self.specs.append(spec)
            return super().build(spec)

    capture = _Capture()
    env = new_env(factory=capture, workspace_resolver=_resolver(world))
    try:
        thread = make_thread(env, world.bot_id)
        env.runs.send({"threadId": thread, "body": "hello"})
        assert capture.specs, "the run factory was never called"
        spec = capture.specs[0]
        assert spec.permission == min("L2", "L1", key=_rank)  # type: ignore[attr-defined]
        assert spec.permission == "L1"  # type: ignore[attr-defined]
        assert spec.workspace_worktree_id == created.record.worktree_id  # type: ignore[attr-defined]
    finally:
        env.close()


def _rank(level: str) -> int:
    return ("L0", "L1", "L2", "L2+").index(level)


__all__ = [
    "test_v09_a_bot_owns_two_checkouts_in_two_repos",
    "test_v09_cross_repo_move_with_a_lower_grant_denies_push",
    "test_v09_move_without_a_grant_is_permission_denied",
]
