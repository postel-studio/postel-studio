"""V03 · workstreams: branch allocation, Bot assignment, abandon, main_moved freshness.

Real behaviour first (CONTRIBUTING "真实行为优先"): every repository is a real git repository
created by the real executable, the state DB is a real SQLite file under an isolated
``POSTEL_HOME``, and the worktree side of the cycle goes through **V02's real provider**
(``git worktree add`` and the real ``worktrees`` row). No mock of the code under test.

Test names are anchored by the V03 spec (§4 boundary matrix, §5 acceptance map); the two reverse
injections in ``tests/test_reverse_checks.py`` point at two of them by name:

- ``test_second_allocate_for_the_same_bot_is_busy`` — one active workstream per ``(repo, bot)`` is
  the store's ``BEGIN IMMEDIATE`` pre-check (v10 has no index for it, spec D6/Q2);
- ``test_abandon_keeps_the_branch_and_the_commits`` — abandoning must not delete the branch.
"""

from __future__ import annotations

import dataclasses
import shutil
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from postel_studio import workstream_service as service_module
from postel_studio.domain import workstreams as domain_workstreams
from postel_studio.domain.models import Repo, repo_id
from postel_studio.domain.state import bot_path_token
from postel_studio.domain.workstreams import (
    INVALID_PARAMS,
    WORKSTREAM_STATES,
    WORKSTREAM_TRANSITIONS,
    WorkstreamRecord,
    bot_slug,
    is_workstream_branch,
    is_workstream_id,
    new_workstream_id,
    normalize_workstream_id,
    workstream_branch,
    workstream_transition_ok,
    workstream_ulid,
)
from postel_studio.gitops.worktree_provider import WorktreeProvider
from postel_studio.storage import paths
from postel_studio.storage.db import BotStore, RepoStore, open_state_db
from postel_studio.storage.workstream_store import WorkstreamStore
from postel_studio.storage.worktree_store import WorktreeStore
from postel_studio.workstream_service import (
    BAD_BASE_REF,
    BUSY,
    REPO_NOT_BOUND,
    WORKTREE_CONFLICT,
    AbandonResult,
    AllocationRequest,
    WorkstreamService,
    WorkstreamServiceError,
)
from postel_studio.workstream_service import INVALID_PARAMS as SERVICE_INVALID_PARAMS

BRANCH_PREFIX = "bot"


# ---------------------------------------------------------------------------
# Scaffolding: real git, real files, real SQLite
# ---------------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> str:
    """The real ``git`` executable (test scaffolding; the code under test spawns its own)."""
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


def _init_repo(path: Path, *, commits: int = 1) -> Path:
    """A real repository with ``commits`` commits on ``main`` (0 = an empty repository)."""
    path.mkdir(parents=True)
    _git("init", "-q", "--initial-branch=main", cwd=path)
    for index in range(commits):
        _git("commit", "-q", "--allow-empty", "-m", f"commit-{index + 1}", cwd=path)
    return path


def _head(cwd: Path) -> str:
    return _git("rev-parse", "HEAD", cwd=cwd).strip()


def _status(cwd: Path) -> list[str]:
    return [line for line in _git("status", "--porcelain", cwd=cwd).splitlines() if line.strip()]


def _refs(cwd: Path) -> dict[str, str]:
    """Every local branch → its tip: the snapshot an "abandon does not touch git" test pins."""
    output = _git("for-each-ref", "refs/heads/", "--format=%(refname:short) %(objectname)", cwd=cwd)
    return {
        line.split(" ", 1)[0]: line.split(" ", 1)[1] for line in output.splitlines() if line.strip()
    }


def _branch_tip(cwd: Path, branch: str) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(cwd), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else None


@dataclass
class Env:
    """One isolated world: a repo, a Bot, a state DB, the stores, the service and the sink."""

    root: Path
    repo: Path
    repo_id: str
    bot_id: str
    db_path: Path
    repos: RepoStore
    bots: BotStore
    workstreams: WorkstreamStore
    worktrees: WorktreeStore
    provider: WorktreeProvider
    service: WorkstreamService
    events: list[tuple[str, dict[str, object]]] = field(default_factory=list)

    @property
    def base_sha(self) -> str:
        return _head(self.repo)


@pytest.fixture
def env(tmp_path: Path, state_home: Path) -> Iterator[Env]:
    """A repo, a Bot, a real state DB, V02's provider and the V03 service over them."""
    repo = _init_repo(tmp_path / "repo")
    db_path = paths.state_db_file()
    bound_id = repo_id(str(repo.resolve()))
    with RepoStore(db_path) as repos:
        repos.upsert(
            Repo(
                repo_id=bound_id,
                path=str(repo.resolve()),
                origin_url=None,
                default_branch="main",
                added_at=time.time(),
            )
        )
    bots = BotStore(db_path)
    identity = bots.create("builder")
    workstreams = WorkstreamStore(db_path)
    worktrees = WorktreeStore(db_path)
    events: list[tuple[str, dict[str, object]]] = []
    provider = WorktreeProvider(
        worktrees,
        worktrees_root=paths.worktrees_root(),
        clock=lambda: 1000.0,
        emit=lambda name, payload: events.append((name, dict(payload))),
    )
    repos = RepoStore(db_path)
    service = WorkstreamService(
        workstreams,
        repos,
        worktrees=worktrees,
        clock=lambda: 2000.0,
        emit=lambda name, payload: events.append((name, dict(payload))),
    )
    environment = Env(
        root=paths.worktrees_root(),
        repo=repo,
        repo_id=bound_id,
        bot_id=identity.bot_id,
        db_path=db_path,
        repos=repos,
        bots=bots,
        workstreams=workstreams,
        worktrees=worktrees,
        provider=provider,
        service=service,
        events=events,
    )
    try:
        yield environment
    finally:
        workstreams.close()
        worktrees.close()
        bots.close()
        environment.repos.close()


def _add_repo(
    env: Env, name: str, *, default_branch: str | None = "main", commits: int = 1
) -> tuple[Path, str]:
    """A second real repository, bound in the same state DB (``commits=0`` = empty repo)."""
    path = _init_repo(env.repo.parent / name, commits=commits)
    new_id = repo_id(str(path.resolve()))
    env.repos.upsert(
        Repo(
            repo_id=new_id,
            path=str(path.resolve()),
            origin_url=None,
            default_branch=default_branch,
            added_at=time.time(),
        )
    )
    return path, new_id


def _make_run(env: Env, run_id: str = "run-1", *, state: str = "running") -> str:
    """Insert the thread+run rows a worktree lease needs (``lease_run_id`` is an FK)."""
    thread_id = f"th-{run_id}"
    conn = open_state_db(env.db_path)
    try:
        conn.execute(
            "INSERT INTO threads (thread_id, kind, bot_id, created_at, updated_at)"
            " VALUES (?, 'bot', ?, ?, ?)",
            (thread_id, env.bot_id, time.time(), time.time()),
        )
        conn.execute(
            "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at)"
            " VALUES (?, ?, ?, ?, 'user', ?)",
            (run_id, thread_id, env.bot_id, state, time.time()),
        )
        conn.commit()
    finally:
        conn.close()
    return run_id


def _raw_row(db_path: Path, workstream_id: str) -> tuple[str, str, str, str] | None:
    """``(state, branch, base_sha, bot_id)`` straight from SQL — the DB's answer, not the row's."""
    conn = open_state_db(db_path)
    try:
        row = conn.execute(
            "SELECT state, branch, base_sha, bot_id FROM workstreams WHERE workstream_id = ?",
            (workstream_id,),
        ).fetchone()
    finally:
        conn.close()
    return None if row is None else (str(row[0]), str(row[1]), str(row[2]), str(row[3]))


def _raw_exec(db_path: Path, sql: str, params: tuple[object, ...] = ()) -> None:
    """Run one statement directly (used to prove what SQLite alone does or refuses)."""
    conn = open_state_db(db_path)
    try:
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _allocate(
    env: Env,
    *,
    workstream_id: str | None = None,
    bot_id: str | None = None,
    repo: str | None = None,
) -> str:
    result = env.service.allocate(
        AllocationRequest(
            repo_id=env.repo_id if repo is None else repo,
            bot_id=env.bot_id if bot_id is None else bot_id,
            workstream_id=workstream_id,
        )
    )
    return result.record.workstream_id


@contextmanager
def _expect(code: str) -> Iterator[None]:
    """Assert the block fails with exactly ``code`` (the contract, never the message)."""
    with pytest.raises(WorkstreamServiceError) as caught:
        yield
    assert caught.value.code == code, caught.value.message


# ---------------------------------------------------------------------------
# A1/A2 · the row, the branch name and idempotency
# ---------------------------------------------------------------------------


def test_allocate_records_the_branch_and_the_default_branch_base(env: Env) -> None:
    """A1: branch `bot/<slug>/<ulid>`, base = the default branch's head, **no git write**."""
    base = _head(env.repo)
    refs_before = _refs(env.repo)

    result = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id))

    record = result.record
    assert result.created is True
    assert result.branch_existed is False
    assert result.base_sha == base
    assert record.state == "active"
    assert record.repo_id == env.repo_id
    assert record.bot_id == env.bot_id
    assert record.base_sha == base
    assert record.created_at == 2000.0
    assert record.updated_at == 2000.0
    # The branch is exactly doc 19 §2's shape, built from the **id-derived** token.
    slug = bot_path_token(env.bot_id)
    assert record.branch == f"{BRANCH_PREFIX}/{slug}/{workstream_ulid(record.workstream_id)}"
    assert is_workstream_branch(record.branch)
    assert record.branch == workstream_branch(env.bot_id, record.workstream_id)
    # Allocation is a reservation: git has not changed at all (V02's acquire creates the ref).
    assert _refs(env.repo) == refs_before
    assert _status(env.repo) == []
    assert _raw_row(env.db_path, record.workstream_id) == (
        "active",
        record.branch,
        base,
        env.bot_id,
    )
    assert [name for name, _ in env.events] == ["workstream.allocated"]


def test_allocate_is_idempotent_for_the_same_workstream_id(env: Env) -> None:
    """A2: the same workstream id returns the same row and writes nothing."""
    first = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    second = env.service.allocate(
        AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id, workstream_id=first.workstream_id)
    )

    assert second.created is False
    assert second.record == first
    assert second.base_sha == first.base_sha
    assert len(env.workstreams.list_for_repo(env.repo_id)) == 1
    assert [name for name, _ in env.events].count("workstream.allocated") == 1


def test_allocate_refuses_the_same_id_with_a_different_base(env: Env) -> None:
    """A3: a retried id after main moved keeps the original base and refuses (spec D4 row E)."""
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    _git("commit", "-q", "--allow-empty", "-m", "main moved", cwd=env.repo)
    assert _head(env.repo) != record.base_sha

    with _expect(WORKTREE_CONFLICT):
        env.service.allocate(
            AllocationRequest(
                repo_id=env.repo_id, bot_id=env.bot_id, workstream_id=record.workstream_id
            )
        )

    assert _raw_row(env.db_path, record.workstream_id) == (
        "active",
        record.branch,
        record.base_sha,
        env.bot_id,
    )


def test_second_allocate_for_the_same_bot_is_busy(env: Env) -> None:
    """A4: one active workstream per `(repo, bot)` — a competing allocation is `BUSY`."""
    first = _allocate(env)

    with _expect(BUSY):
        env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id))

    assert len(env.workstreams.list_for_repo(env.repo_id)) == 1
    assert env.workstreams.active_for(env.repo_id, env.bot_id) is not None
    assert _raw_row(env.db_path, first) is not None
    # No second branch was created and no ref at all exists (allocation never touches git).
    assert _branch_tip(env.repo, workstream_branch(env.bot_id, first)) is None
    assert len(_refs(env.repo)) == 1  # only main


def test_allocate_after_abandon_uses_a_new_branch(env: Env) -> None:
    """A5: abandoned (and merged) rows do not block a new allocation (spec D4 row H)."""
    first = _allocate(env)
    abandoned = env.service.abandon(first)
    assert abandoned.changed is True

    second = _allocate(env)

    assert second != first
    listed = env.workstreams.list_for_repo(env.repo_id)
    records = {record.workstream_id: record for record in listed}
    assert records[first].state == "abandoned"
    assert records[second].state == "active"
    assert records[second].branch != records[first].branch
    # A merged row is terminal too, and also does not block the next allocation.
    env.service.abandon(second)
    _raw_exec(
        env.db_path, "UPDATE workstreams SET state = 'merged' WHERE workstream_id = ?", (second,)
    )
    third = _allocate(env)
    assert third not in {first, second}


# ---------------------------------------------------------------------------
# A6/A7/A8 · an existing branch, a reused id
# ---------------------------------------------------------------------------


def test_existing_branch_at_the_same_base_is_adopted(env: Env) -> None:
    """A6: a branch that already contains the base is adopted, with no git write (spec D4 row B)."""
    workstream_id = new_workstream_id()
    branch = workstream_branch(env.bot_id, workstream_id)
    base = _head(env.repo)
    _git("branch", branch, base, cwd=env.repo)
    before = _refs(env.repo)

    result = env.service.allocate(
        AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id, workstream_id=workstream_id)
    )

    assert result.created is True
    assert result.branch_existed is True
    assert result.record.branch == branch
    assert result.record.base_sha == base
    assert _refs(env.repo) == before  # adopted, never moved
    assert env.events[-1][1]["branchExisted"] is True


def test_existing_branch_with_a_different_base_is_refused(env: Env) -> None:
    """A7: a branch that does not contain the base is a conflict (spec D4 row C)."""
    workstream_id = new_workstream_id()
    branch = workstream_branch(env.bot_id, workstream_id)
    # An unrelated history: a root commit that main does not contain.
    _git("checkout", "-q", "--orphan", "stray", cwd=env.repo)
    _git("commit", "-q", "--allow-empty", "-m", "unrelated root", cwd=env.repo)
    stray = _head(env.repo)
    _git("branch", branch, stray, cwd=env.repo)
    _git("checkout", "-q", "main", cwd=env.repo)
    _git("branch", "-D", "stray", cwd=env.repo)
    before = _refs(env.repo)

    with _expect(WORKTREE_CONFLICT):
        env.service.allocate(
            AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id, workstream_id=workstream_id)
        )

    assert _refs(env.repo) == before
    assert _raw_row(env.db_path, workstream_id) is None


def test_workstream_id_reused_for_another_bot_is_refused(env: Env) -> None:
    """A8: a workstream id belongs to one `(repo, bot)`; reusing it elsewhere is a conflict."""
    first = _allocate(env)
    conn = open_state_db(env.db_path)
    try:
        other_bot = BotStore(env.db_path).create("tester")
    finally:
        conn.close()
    before = _refs(env.repo)

    with _expect(WORKTREE_CONFLICT):
        env.service.allocate(
            AllocationRequest(repo_id=env.repo_id, bot_id=other_bot.bot_id, workstream_id=first)
        )

    assert _refs(env.repo) == before
    assert _raw_row(env.db_path, first) == (
        "active",
        workstream_branch(env.bot_id, first),
        _head(env.repo),
        env.bot_id,
    )


# ---------------------------------------------------------------------------
# A9/A10/A11/A12 · repo, base and Bot refusals
# ---------------------------------------------------------------------------


def test_allocate_rejects_unknown_and_missing_repos(env: Env) -> None:
    """A9: a malformed or unbound repo id never reaches git, and no row is written."""
    with _expect(SERVICE_INVALID_PARAMS):
        env.service.allocate(AllocationRequest(repo_id="not-a-repo-id", bot_id=env.bot_id))
    with _expect(SERVICE_INVALID_PARAMS):
        env.service.allocate(AllocationRequest(repo_id="", bot_id=env.bot_id))

    with _expect(REPO_NOT_BOUND):
        env.service.allocate(AllocationRequest(repo_id="0123456789ab", bot_id=env.bot_id))

    # A repo id is 12 lowercase hex: an uppercased one is a shape error, not "not bound" (S3's
    # identity rule — the id is the hash of the bound path, and hashes are lowercase).
    with _expect(SERVICE_INVALID_PARAMS):
        env.service.allocate(AllocationRequest(repo_id=env.repo_id.upper(), bot_id=env.bot_id))

    assert env.workstreams.list_for_repo(env.repo_id) == []
    assert env.workstreams.list_for_bot(env.bot_id) == []


def test_allocate_rejects_a_repo_whose_path_is_gone(env: Env) -> None:
    """A9: a bound path that is no longer a repository is `REPO_NOT_BOUND` (T25's judgement)."""
    shutil.rmtree(env.repo)

    with _expect(REPO_NOT_BOUND):
        env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id))

    assert env.workstreams.list_for_repo(env.repo_id) == []


def test_allocate_rejects_an_empty_repo(env: Env) -> None:
    """A9: 0 commits means there is no base commit — `BAD_BASE_REF`, not a fabricated sha."""
    empty, empty_id = _add_repo(env, "empty", commits=0)
    assert _git("rev-list", "--all", cwd=empty).strip() == ""

    with _expect(BAD_BASE_REF):
        env.service.allocate(AllocationRequest(repo_id=empty_id, bot_id=env.bot_id))

    assert env.workstreams.list_for_repo(empty_id) == []


def test_allocate_requires_a_recorded_default_branch(env: Env) -> None:
    """A10: the base comes from the **recorded** default branch (spec D3), never from HEAD."""
    _, detached_id = _add_repo(env, "no-default", default_branch=None)

    with _expect(SERVICE_INVALID_PARAMS):
        env.service.allocate(AllocationRequest(repo_id=detached_id, bot_id=env.bot_id))

    assert env.workstreams.list_for_repo(detached_id) == []


def test_allocate_rejects_a_missing_default_branch_ref(env: Env) -> None:
    """A10: the recorded branch must still resolve to a commit, else `BAD_BASE_REF`."""
    _git("branch", "-m", "main", "trunk", cwd=env.repo)
    assert _branch_tip(env.repo, "main") is None

    with _expect(BAD_BASE_REF):
        env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id))

    assert env.workstreams.list_for_repo(env.repo_id) == []


def test_allocate_uses_the_default_branch_when_head_is_detached(env: Env) -> None:
    """A11: a detached HEAD moves the checkout, not the recorded base of the next Bot."""
    main_head = _head(env.repo)
    _git("checkout", "-q", "--detach", "HEAD", cwd=env.repo)
    _git("commit", "-q", "--allow-empty", "-m", "detached work", cwd=env.repo)
    detached_head = _head(env.repo)
    assert detached_head != main_head

    result = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id))

    assert result.record.base_sha == main_head
    assert result.record.base_sha != detached_head


def test_allocate_rejects_unknown_and_deleted_bots(env: Env) -> None:
    """A12: an unknown or tombstoned Bot cannot be assigned work (doc 14 §5.3)."""
    with _expect(SERVICE_INVALID_PARAMS):
        env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id="bot_does_not_exist"))
    with _expect(SERVICE_INVALID_PARAMS):
        env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=""))

    env.bots.tombstone(env.bot_id)
    with _expect(SERVICE_INVALID_PARAMS):
        env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id))

    assert env.workstreams.list_for_repo(env.repo_id) == []
    assert env.workstreams.list_for_bot(env.bot_id) == []


def test_allocate_rejects_a_malformed_workstream_id(env: Env) -> None:
    """A12: a caller-supplied id is validated before any read or write (spec B20)."""
    for bad in ("", "ws_short", "ws_" + "A" * 25, "ws_" + "I" * 26, "../escape", 42):
        with _expect(SERVICE_INVALID_PARAMS):
            env.service.allocate(
                AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id, workstream_id=bad)  # type: ignore[arg-type]
            )
    assert env.workstreams.list_for_repo(env.repo_id) == []


# ---------------------------------------------------------------------------
# A13/A14 · the two uniqueness rules and where they live
# ---------------------------------------------------------------------------


def test_database_refuses_a_duplicate_branch(env: Env) -> None:
    """A13: `workstreams_repo_branch` (D02's index) refuses a second row for one branch."""
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    with pytest.raises(Exception) as caught:
        _raw_exec(
            env.db_path,
            "INSERT INTO workstreams (workstream_id, repo_id, bot_id, branch, base_sha, state,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'active', 1.0, 1.0)",
            (new_workstream_id(), env.repo_id, env.bot_id, record.branch, record.base_sha),
        )
    assert "UNIQUE" in str(caught.value).upper() or "unique" in str(caught.value).lower()


def test_store_maps_the_branch_index_violation(env: Env) -> None:
    """A13: the store turns the index violation into the frozen code, not a raw IntegrityError.

    A **different** Bot reuses the branch: the one-active pre-check passes (that Bot has nothing),
    so the refusal can only come from ``workstreams_repo_branch`` — which is the point of the test.
    """
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    other = env.bots.create("branch-thief")
    with pytest.raises(Exception) as caught:
        env.workstreams.insert(
            workstream_id=new_workstream_id(),
            repo_id=env.repo_id,
            bot_id=other.bot_id,
            branch=record.branch,
            base_sha=record.base_sha,
            state="active",
            now=3000.0,
        )
    assert getattr(caught.value, "code", None) == WORKTREE_CONFLICT
    assert len(env.workstreams.list_for_repo(env.repo_id)) == 1


def test_store_refuses_a_second_active_workstream(env: Env) -> None:
    """A14: the store's `BEGIN IMMEDIATE` pre-check is what enforces the one-active rule."""
    env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id))
    with pytest.raises(Exception) as caught:
        env.workstreams.insert(
            workstream_id=new_workstream_id(),
            repo_id=env.repo_id,
            bot_id=env.bot_id,
            branch="bot/builder/01J8ZZZZZZZZZZZZZZZZZZZZZ",
            base_sha=_head(env.repo),
            state="active",
            now=3000.0,
        )
    assert getattr(caught.value, "code", None) == BUSY
    assert len(env.workstreams.list_for_repo(env.repo_id)) == 1


def test_database_alone_does_not_block_two_active_workstreams(env: Env) -> None:
    """A14 / B24: v10 has no partial unique index for the rule — the store is the enforcement.

    This is the honest half of spec D6: raw SQL *can* insert a second active row, which is exactly
    why every write path must go through the store (Q2 tracks the schema step that would move the
    rule into the database).
    """
    first = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    second_id = new_workstream_id()
    _raw_exec(
        env.db_path,
        "INSERT INTO workstreams (workstream_id, repo_id, bot_id, branch, base_sha, state,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'active', 2.0, 2.0)",
        (
            second_id,
            env.repo_id,
            env.bot_id,
            workstream_branch(env.bot_id, second_id),
            first.base_sha,
        ),
    )
    raw = _raw_row(env.db_path, second_id)
    assert raw is not None and raw[0] == "active"
    # The store's read path still answers "the active one" deterministically; the service would
    # refuse to allocate a third because the invariant it owns is violated.
    assert env.workstreams.active_for(env.repo_id, env.bot_id) is not None
    with _expect(BUSY):
        env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id))


# ---------------------------------------------------------------------------
# A15-A18 · abandon
# ---------------------------------------------------------------------------


def test_abandon_keeps_the_branch_and_the_commits(env: Env) -> None:
    """A15: `active → abandoned` is bookkeeping; the branch, its commits and files survive."""
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    # V02 creates the branch and the checkout; work is committed on it.
    request = env.service.acquire_request(record.workstream_id)
    acquired = env.provider.acquire(request)
    checkout = Path(acquired.record.path)
    (checkout / "work.txt").write_text("bot work\n", encoding="utf-8")
    _git("add", "-A", cwd=checkout)
    _git(
        "-c",
        "user.email=bot@example.invalid",
        "-c",
        "user.name=bot",
        "commit",
        "-q",
        "-m",
        "work",
        cwd=checkout,
    )
    tip = _head(checkout)
    refs_before = _refs(env.repo)
    assert refs_before[record.branch] == tip

    result = env.service.abandon(record.workstream_id)

    assert result.changed is True
    assert result.record.state == "abandoned"
    assert result.record.updated_at == 2000.0
    assert _raw_row(env.db_path, record.workstream_id) == (
        "abandoned",
        record.branch,
        record.base_sha,
        env.bot_id,
    )
    # Nothing in git changed: the branch still points at the commit, the checkout still exists.
    assert _refs(env.repo) == refs_before
    assert _branch_tip(env.repo, record.branch) == tip
    assert (checkout / "work.txt").read_text(encoding="utf-8") == "bot work\n"
    assert env.events[-1][0] == "workstream.abandoned"


def test_abandon_is_idempotent(env: Env) -> None:
    """A16: a retried abandon reports `changed=False` and does not bump `updated_at` again."""
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    first = env.service.abandon(record.workstream_id)
    second = env.service.abandon(record.workstream_id)

    assert first.changed is True
    assert second.changed is False
    assert second.record.state == "abandoned"
    assert second.record.updated_at == first.record.updated_at
    assert [name for name, _ in env.events].count("workstream.abandoned") == 1


def test_abandon_refuses_a_merged_workstream(env: Env) -> None:
    """A16: `merged` is terminal — an integrated workstream cannot be abandoned (doc 19 §2)."""
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    _raw_exec(
        env.db_path,
        "UPDATE workstreams SET state = 'merged' WHERE workstream_id = ?",
        (record.workstream_id,),
    )

    with _expect(WORKTREE_CONFLICT):
        env.service.abandon(record.workstream_id)

    assert _raw_row(env.db_path, record.workstream_id) == (
        "merged",
        record.branch,
        record.base_sha,
        env.bot_id,
    )


def test_abandon_refuses_an_unknown_workstream(env: Env) -> None:
    """A16: an unknown id is `INVALID_PARAMS` (the code the shipped handlers use for that)."""
    with _expect(SERVICE_INVALID_PARAMS):
        env.service.abandon(new_workstream_id())
    with _expect(SERVICE_INVALID_PARAMS):
        env.service.abandon("not-an-id")


def test_abandon_is_busy_while_a_run_holds_the_lease(env: Env) -> None:
    """A17: a live run owns the workspace; the workstream must not change under it."""
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    run = _make_run(env)
    acquired = env.provider.acquire(env.service.acquire_request(record.workstream_id, run_id=run))
    assert acquired.record.state == "leased"
    refs_before = _refs(env.repo)

    with _expect(BUSY):
        env.service.abandon(record.workstream_id)

    row = _raw_row(env.db_path, record.workstream_id)
    assert row is not None and row[0] == "active"
    assert _refs(env.repo) == refs_before
    # Releasing the lease is the caller's step; once done, the abandon succeeds.
    env.provider.release(env.repo_id, env.bot_id)
    assert env.service.abandon(record.workstream_id).changed is True


def test_abandon_keeps_a_dirty_checkout(env: Env) -> None:
    """A18: dirty work keeps its workstream active; abandoning leaves every byte in place."""
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    acquired = env.provider.acquire(env.service.acquire_request(record.workstream_id))
    checkout = Path(acquired.record.path)
    (checkout / "scratch.txt").write_text("uncommitted\n", encoding="utf-8")
    assert _status(checkout) != []

    result = env.service.abandon(record.workstream_id)

    assert result.record.state == "abandoned"
    assert (checkout / "scratch.txt").read_text(encoding="utf-8") == "uncommitted\n"
    assert _status(checkout) != []
    assert env.worktrees.get(env.repo_id, env.bot_id) is not None


# ---------------------------------------------------------------------------
# A19 · the whole cycle with V02
# ---------------------------------------------------------------------------


def test_allocate_acquire_abandon_cycle(env: Env) -> None:
    """A19: allocate → V02 acquire → work → abandon; the checkout and the branch survive."""
    base = _head(env.repo)
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    assert _branch_tip(env.repo, record.branch) is None

    acquired = env.provider.acquire(env.service.acquire_request(record.workstream_id))

    assert acquired.created is True
    checkout = Path(acquired.record.path)
    assert acquired.record.branch == record.branch
    assert Path(acquired.record.path) == paths.worktree_dir_for_bot(env.repo_id, env.bot_id)
    assert _branch_tip(env.repo, record.branch) == base
    assert _head(checkout) == base
    assert _status(env.repo) == []  # the user's own working tree is untouched

    (checkout / "cycle.txt").write_text("cycle\n", encoding="utf-8")
    env.provider.checkpoint(env.repo_id, env.bot_id, task="v03")
    tip = _head(checkout)
    assert tip != base

    abandoned = env.service.abandon(record.workstream_id)

    assert abandoned.record.state == "abandoned"
    assert _branch_tip(env.repo, record.branch) == tip
    assert checkout.is_dir()
    assert (checkout / "cycle.txt").read_text(encoding="utf-8") == "cycle\n"
    assert env.worktrees.get(env.repo_id, env.bot_id) is not None
    assert [name for name, _ in env.events] == [
        "workstream.allocated",
        "workspace.acquired",
        "workstream.abandoned",
    ]


# ---------------------------------------------------------------------------
# A20/A21 · freshness is data
# ---------------------------------------------------------------------------


def test_freshness_reports_main_moved_and_advanced(env: Env) -> None:
    """A20: a fast-forward commit on main is `main_advanced`, **not** `main_moved`."""
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    unchanged = env.service.freshness(record.workstream_id)
    assert unchanged is not None
    assert unchanged.checked is True
    assert unchanged.default_branch == "main"
    assert unchanged.head_sha == record.base_sha
    assert unchanged.main_moved is False
    assert unchanged.main_advanced is False

    _git("commit", "-q", "--allow-empty", "-m", "main moved on", cwd=env.repo)
    moved = env.service.freshness(record.workstream_id)

    assert moved is not None
    assert moved.checked is True
    assert moved.head_sha == _head(env.repo)
    assert moved.base_sha == record.base_sha
    assert moved.main_moved is False
    assert moved.main_advanced is True
    # Freshness is a read: the row and the branch are exactly as allocated.
    assert _raw_row(env.db_path, record.workstream_id) == (
        "active",
        record.branch,
        record.base_sha,
        env.bot_id,
    )
    assert _branch_tip(env.repo, record.branch) is None


def test_freshness_reports_a_rewritten_main(env: Env) -> None:
    """A20: when main no longer contains the base, `main_moved` is True."""
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    _git("checkout", "-q", "--orphan", "rewritten", cwd=env.repo)
    _git("commit", "-q", "--allow-empty", "-m", "new root", cwd=env.repo)
    rewritten = _head(env.repo)
    _git("update-ref", "refs/heads/main", rewritten, cwd=env.repo)
    _git("checkout", "-q", "main", cwd=env.repo)
    assert _head(env.repo) == rewritten != record.base_sha

    freshness = env.service.freshness(record.workstream_id)

    assert freshness is not None
    assert freshness.checked is True
    assert freshness.head_sha == rewritten
    assert freshness.main_moved is True
    assert freshness.main_advanced is True


def test_freshness_is_unchecked_without_a_repo_or_base(env: Env) -> None:
    """A21: an unanswerable question is `checked=False` — both flags are meaningless then."""
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    shutil.rmtree(env.repo)

    unchecked = env.service.freshness(record.workstream_id)

    assert unchecked is not None
    assert unchecked.checked is False
    assert unchecked.head_sha is None
    assert unchecked.main_moved is False
    assert unchecked.main_advanced is False
    assert env.service.freshness(new_workstream_id()) is None


def test_freshness_is_listed_for_a_repo(env: Env) -> None:
    """A21: the Inbox gets one freshness row per workstream, in allocation order."""
    first = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    env.service.abandon(first.workstream_id)
    second = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record

    freshness = env.service.freshness_for_repo(env.repo_id)

    assert [item.workstream_id for item in freshness] == [
        first.workstream_id,
        second.workstream_id,
    ]
    assert all(item.checked for item in freshness)


# ---------------------------------------------------------------------------
# A22/A23 · queries
# ---------------------------------------------------------------------------


def test_resolve_branch_for_run(env: Env) -> None:
    """A22: a run resolves to its Bot's active workstream branch — or `None`, never an error."""
    run = _make_run(env)
    assert env.service.resolve_branch_for_run(run) is None  # nothing allocated yet

    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    assert env.service.resolve_branch_for_run(run) == record.branch

    env.service.abandon(record.workstream_id)
    assert env.service.resolve_branch_for_run(run) is None
    assert env.service.resolve_branch_for_run("run-does-not-exist") is None
    with _expect(SERVICE_INVALID_PARAMS):
        env.service.resolve_branch_for_run("")
    with _expect(SERVICE_INVALID_PARAMS):
        env.service.resolve_branch_for_run(None)


def test_lists_by_repo_and_bot_are_stable(env: Env) -> None:
    """A23: repo/bot lists are stable, empty is not an error, an unknown id is `None`."""
    _, other_repo = _add_repo(env, "second")
    first = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    env.service.abandon(first.workstream_id)
    second = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    third = env.service.allocate(AllocationRequest(repo_id=other_repo, bot_id=env.bot_id)).record

    assert [r.workstream_id for r in env.service.list_for_repo(env.repo_id)] == [
        first.workstream_id,
        second.workstream_id,
    ]
    assert [r.workstream_id for r in env.service.list_for_bot(env.bot_id)] == [
        first.workstream_id,
        second.workstream_id,
        third.workstream_id,
    ]
    assert env.service.list_for_repo("0123456789ab") == []
    assert env.service.get(second.workstream_id) == second
    assert env.service.get(new_workstream_id()) is None
    assert env.service.get("nonsense") is None
    assert env.service.active_for(env.repo_id, env.bot_id) == second
    assert env.service.active_for(other_repo, env.bot_id) == third


# ---------------------------------------------------------------------------
# A24/A25/A26 · identity, composition and hygiene
# ---------------------------------------------------------------------------


def test_branch_is_stable_across_a_bot_rename(env: Env) -> None:
    """A24: the slug is id-derived (D04a), so a rename moves neither the branch nor the checkout."""
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    assert record.branch.split("/")[1] == bot_path_token(env.bot_id)

    env.bots.rename(env.bot_id, "renamed-bot")

    assert env.service.get(record.workstream_id) == record
    assert workstream_branch(env.bot_id, record.workstream_id) == record.branch
    assert bot_slug(env.bot_id) == bot_path_token(env.bot_id)


def test_acquire_request_matches_the_workstream(env: Env) -> None:
    """A25: the V02 request carries exactly the recorded triple and the id-derived token."""
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record

    request = env.service.acquire_request(record.workstream_id)

    assert request.repo_id == record.repo_id
    assert request.bot_id == record.bot_id
    assert request.branch == record.branch
    assert request.base_sha == record.base_sha
    assert request.bot_token == bot_path_token(record.bot_id)
    assert request.repo_root == env.repo.resolve()
    assert request.run_id is None
    assert env.service.acquire_request(record.workstream_id, run_id="run-9").run_id == "run-9"
    with _expect(SERVICE_INVALID_PARAMS):
        env.service.acquire_request(record.workstream_id, run_id="")
    with _expect(SERVICE_INVALID_PARAMS):
        env.service.acquire_request(new_workstream_id())


def test_errors_and_events_do_not_leak_absolute_paths(env: Env) -> None:
    """A26: no message and no event payload contains the state root or the repo path (05 §4.2)."""
    record = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    env.service.abandon(record.workstream_id)
    failures: list[Callable[[], object]] = [
        lambda: env.service.allocate(AllocationRequest(repo_id="0123456789ab", bot_id=env.bot_id)),
        lambda: env.service.abandon(new_workstream_id()),
        lambda: env.service.resolve_branch_for_run(""),
    ]
    messages: list[str] = []
    for call in failures:
        with pytest.raises(WorkstreamServiceError) as caught:
            call()
        messages.append(caught.value.message)

    state_root = str(paths.state_root())
    repo_path = str(env.repo)
    for message in messages:
        assert state_root not in message
        assert repo_path not in message
        assert "/" not in message
    for name, payload in env.events:
        assert name.startswith("workstream.")
        blob = repr(payload)
        assert state_root not in blob
        assert repo_path not in blob
        assert "path" not in payload


# ---------------------------------------------------------------------------
# Domain vocabulary (the pure contract the store and the service share)
# ---------------------------------------------------------------------------


def test_branch_format_matches_the_documented_policy() -> None:
    """`bot/<bot-slug>/<ulid>`, and git agrees the name is a legal ref."""
    workstream_id = new_workstream_id()
    branch = workstream_branch("bot_01J8MHRRT7F1118DN66NE2G6M4", workstream_id)
    slug, body = branch.split("/")[1], branch.split("/")[2]
    assert branch.startswith("bot/")
    assert slug == "bot_01j8mhrrt7f1118dn66ne2g6m4"
    assert body == workstream_ulid(workstream_id)
    assert len(body) == 26 and body == body.lower()
    # `check-ref-format` exits 0 and prints nothing: acceptance is the exit code, not output.
    assert _git("check-ref-format", f"refs/heads/{branch}", cwd=Path.cwd()) == ""


def test_workstream_id_normalisation_is_case_insensitive() -> None:
    """A lowercase id is the same workstream: the branch and the row never split in two."""
    identifier = new_workstream_id()
    lowered = identifier.lower()
    assert is_workstream_id(lowered)
    assert normalize_workstream_id(lowered) == identifier
    assert normalize_workstream_id(identifier) == identifier
    assert workstream_ulid(lowered) == workstream_ulid(identifier)
    assert normalize_workstream_id("ws_" + "I" * 26) is None  # I is not Crockford
    assert normalize_workstream_id("ws_" + "U" * 26) is None  # U is not Crockford
    assert normalize_workstream_id(None) is None


def test_lowercase_workstream_id_hits_the_same_row(env: Env) -> None:
    """B21: re-allocating with the lowercased id is an idempotent hit, not a second workstream."""
    first = env.service.allocate(AllocationRequest(repo_id=env.repo_id, bot_id=env.bot_id)).record
    again = env.service.allocate(
        AllocationRequest(
            repo_id=env.repo_id, bot_id=env.bot_id, workstream_id=first.workstream_id.lower()
        )
    )

    assert again.created is False
    assert again.record.workstream_id == first.workstream_id
    assert len(env.workstreams.list_for_repo(env.repo_id)) == 1


def test_state_machine_is_closed() -> None:
    """doc 19 §2: `active → abandoned | merged`; both successors are terminal."""
    assert set(WORKSTREAM_STATES) == {"active", "abandoned", "merged"}
    assert WORKSTREAM_TRANSITIONS["active"] == frozenset({"abandoned", "merged"})
    assert WORKSTREAM_TRANSITIONS["abandoned"] == frozenset()
    assert WORKSTREAM_TRANSITIONS["merged"] == frozenset()
    assert workstream_transition_ok("active", "abandoned") is True
    assert workstream_transition_ok("active", "merged") is True
    assert workstream_transition_ok("abandoned", "active") is False
    assert workstream_transition_ok("merged", "abandoned") is False
    assert workstream_transition_ok("active", "active") is False
    assert workstream_transition_ok("nonsense", "abandoned") is False
    assert workstream_transition_ok(None, "abandoned") is False


def test_every_code_this_slice_emits_is_registered() -> None:
    """D8: the slice answers with 07 §1.3 codes only — no `WORKSTREAM_*` invention.

    The domain module and the service each name their codes as constants; every one of them must
    have a row in `api/errors.ERROR_TEXT`, which `tests/test_states.py` already reconciles against
    the 07 contract. This test closes the same loop for the new vocabulary.
    """
    from postel_studio.api import errors

    domain_codes = {
        value
        for name, value in vars(domain_workstreams).items()
        if name.isupper() and isinstance(value, str) and value == name
    }
    service_codes = {
        value
        for name, value in vars(service_module).items()
        if name.isupper() and isinstance(value, str) and value == name
    }
    emitted = domain_codes | service_codes
    assert emitted, "no codes found — the constants moved and this test stopped checking"
    unregistered = sorted(emitted - set(errors.ERROR_TEXT))
    assert unregistered == [], f"codes outside the 07 §1.3 table: {unregistered}"
    assert "WORKTREE_CONFLICT" in emitted and "BUSY" in emitted


def test_typed_results_are_immutable() -> None:
    """The service hands frozen values to D04b: nobody can mutate a result on the way out."""
    assert AbandonResult.__dataclass_params__.frozen  # type: ignore[attr-defined]
    record = WorkstreamRecord(
        workstream_id=new_workstream_id(),
        repo_id="0123456789ab",
        bot_id="bot_x",
        branch="bot/bot_x/01J8ZZZZZZZZZZZZZZZZZZZZZ",
        base_sha="0" * 40,
        state="abandoned",
        created_at=1.0,
        updated_at=2.0,
    )
    result = AbandonResult(record=record, changed=True)
    with pytest.raises(dataclasses.FrozenInstanceError):
        result.changed = False  # type: ignore[misc]
    assert INVALID_PARAMS == "INVALID_PARAMS"
