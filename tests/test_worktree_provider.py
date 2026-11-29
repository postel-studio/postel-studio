"""V02 · the worktree provider: acquire / release / reset, dirty/WIP handling.

Real behaviour first (CONTRIBUTING "真实行为优先"): every checkout is a real worktree of a real
``git`` repository created by the real executable, the state DB is a real SQLite file in
``tmp_path``, and the provider spawns its own ``git``. No mock of the code under test.

Test names are anchored by the V02 spec (§4 boundary matrix, §5 acceptance map); the reverse-check
injections in ``tests/test_reverse_checks.py`` point at two of them by name:

- ``test_release_keeps_dirty_checkout_and_records_dirty_state`` — a dirty checkout must be reported
  dirty (never as clean) and its files must survive;
- ``test_outside_state_root_paths_are_refused`` — the id-derived path may not escape the state root
  through a symlink.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from postel_studio.domain.models import Repo, repo_id
from postel_studio.domain.state import bot_path_token
from postel_studio.gitops.worktree_provider import (
    BAD_BASE_REF,
    BUSY,
    INVALID_PARAMS,
    PATH_OUTSIDE_ROOT,
    REPO_NOT_BOUND,
    WORKTREE_CONFLICT,
    AcquireRequest,
    WorktreeProvider,
    WorktreeProviderError,
    WorktreeStateError,
)
from postel_studio.storage import paths
from postel_studio.storage.db import BotStore, RepoStore, open_state_db
from postel_studio.storage.worktree_store import WorktreeStore

BRANCH = "bot/builder/01J8WORKSTREAM"


# ---------------------------------------------------------------------------
# Scaffolding: real git, real files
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


def _init_repo(path: Path) -> Path:
    """A real repository with one commit on ``main``."""
    path.mkdir(parents=True)
    _git("init", "-q", "--initial-branch=main", cwd=path)
    _git("commit", "-q", "--allow-empty", "-m", "init", cwd=path)
    return path


def _head(cwd: Path) -> str:
    return _git("rev-parse", "HEAD", cwd=cwd).strip()


def _status(cwd: Path) -> list[str]:
    """``git status --porcelain`` lines of a checkout (facts asserted by the tests)."""
    return [line for line in _git("status", "--porcelain", cwd=cwd).splitlines() if line.strip()]


def _touch(checkout: Path, name: str, text: str) -> None:
    (checkout / name).write_text(text, encoding="utf-8")


@dataclass
class Env:
    """One isolated world: a repo, a Bot, a state DB, a provider and its event sink."""

    repo: Path
    repo_id: str
    bot_id: str
    token: str
    base_sha: str
    db_path: Path
    store: WorktreeStore
    provider: WorktreeProvider
    events: list[tuple[str, dict[str, object]]] = field(default_factory=list)

    @property
    def root(self) -> Path:
        return paths.worktrees_root()


@pytest.fixture
def env(tmp_path: Path, state_home: Path) -> Iterator[Env]:
    """A repo, a Bot and a real state DB under an isolated ``POSTEL_HOME``."""
    repo = _init_repo(tmp_path / "repo")
    base_sha = _head(repo)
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
    with BotStore(db_path) as bots:
        identity = bots.create("builder")
    store = WorktreeStore(db_path)
    events: list[tuple[str, dict[str, object]]] = []
    provider = WorktreeProvider(
        store,
        worktrees_root=paths.worktrees_root(),
        clock=lambda: 1000.0,
        emit=lambda name, payload: events.append((name, dict(payload))),
    )
    environment = Env(
        repo=repo,
        repo_id=bound_id,
        bot_id=identity.bot_id,
        token=bot_path_token(identity.bot_id),
        base_sha=base_sha,
        db_path=db_path,
        store=store,
        provider=provider,
        events=events,
    )
    try:
        yield environment
    finally:
        store.close()


def _add_repo(env: Env, name: str) -> tuple[Path, str]:
    """A second real repository, bound in the same state DB (for the per-Bot lease tests)."""
    path = _init_repo(env.repo.parent / name)
    new_id = repo_id(str(path.resolve()))
    with RepoStore(env.db_path) as repos:
        repos.upsert(
            Repo(
                repo_id=new_id,
                path=str(path.resolve()),
                origin_url=None,
                default_branch="main",
                added_at=time.time(),
            )
        )
    return path, new_id


def _make_run(
    env: Env, run_id: str = "run-1", *, bot_id: str | None = None, state: str = "running"
) -> str:
    """Insert the thread+run rows a lease needs (``worktrees.lease_run_id`` is an FK)."""
    bot = bot_id if bot_id is not None else env.bot_id
    thread_id = f"th-{run_id}"
    conn = open_state_db(env.db_path)
    try:
        conn.execute(
            "INSERT INTO threads (thread_id, kind, bot_id, created_at, updated_at)"
            " VALUES (?, 'bot', ?, ?, ?)",
            (thread_id, bot, time.time(), time.time()),
        )
        conn.execute(
            "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, created_at)"
            " VALUES (?, ?, ?, ?, 'user', ?)",
            (run_id, thread_id, bot, state, time.time()),
        )
        conn.commit()
    finally:
        conn.close()
    return run_id


def _raw_row(env: Env, repo: str, bot: str) -> tuple[str, str | None] | None:
    """Read ``(state, lease_run_id)`` from SQL — the DB's answer, not the provider's."""
    conn = open_state_db(env.db_path)
    try:
        row = conn.execute(
            "SELECT state, lease_run_id FROM worktrees WHERE repo_id = ? AND bot_id = ?",
            (repo, bot),
        ).fetchone()
    finally:
        conn.close()
    return None if row is None else (str(row[0]), None if row[1] is None else str(row[1]))


def _request(
    env: Env,
    *,
    run_id: str | None = None,
    branch: str = BRANCH,
    base_sha: str | None = None,
    repo: Path | None = None,
    repo_id_: str | None = None,
    token: str | None = None,
) -> AcquireRequest:
    return AcquireRequest(
        repo_id=env.repo_id if repo_id_ is None else repo_id_,
        bot_id=env.bot_id,
        bot_token=env.token if token is None else token,
        repo_root=env.repo if repo is None else repo,
        base_sha=env.base_sha if base_sha is None else base_sha,
        branch=branch,
        run_id=run_id,
    )


@contextmanager
def _expect(code: str) -> Iterator[None]:
    """Assert the block fails with exactly ``code`` (the contract, never the message)."""
    with pytest.raises(WorktreeProviderError) as caught:
        yield
    assert caught.value.code == code, caught.value.message


# ---------------------------------------------------------------------------
# A1/A2/A3 · acquire, idempotency, one lease per run
# ---------------------------------------------------------------------------


def test_acquire_creates_id_derived_checkout_and_leases(env: Env) -> None:
    """A1: the checkout is at the D04a layout path, on the branch, leased to the run."""
    run = _make_run(env)
    result = env.provider.acquire(_request(env, run_id=run))

    assert result.created is True
    assert result.reused is False
    assert result.dirty is False
    record = result.record
    assert record.state == "leased"
    assert record.lease_run_id == run
    assert record.repo_id == env.repo_id
    assert record.bot_id == env.bot_id
    assert record.branch == BRANCH
    assert record.base_sha == env.base_sha
    expected = paths.worktree_dir_for_bot(env.repo_id, env.bot_id)
    assert record.path == str(expected)
    assert Path(record.path).is_dir()
    assert _head(Path(record.path)) == env.base_sha
    assert _status(Path(record.path)) == []
    # The user's main working tree is untouched: the checkout lives under the state root.
    assert _status(env.repo) == []
    assert Path(record.path).resolve().is_relative_to(env.root.resolve())
    assert _raw_row(env, env.repo_id, env.bot_id) == ("leased", run)
    assert [name for name, _ in env.events] == ["workspace.acquired"]


def test_acquire_is_idempotent_for_the_same_run(env: Env) -> None:
    """A2: re-acquiring with the same run reuses the checkout and does no git write."""
    run = _make_run(env)
    first = env.provider.acquire(_request(env, run_id=run))
    checkout = Path(first.record.path)
    _touch(checkout, "keep.txt", "work in progress")
    before = _head(checkout)

    second = env.provider.acquire(_request(env, run_id=run))

    assert second.reused is True
    assert second.created is False
    assert second.dirty is True
    assert second.record.worktree_id == first.record.worktree_id
    assert second.record.lease_run_id == run
    assert second.record.state == "leased"
    assert (checkout / "keep.txt").read_text(encoding="utf-8") == "work in progress"
    assert _head(checkout) == before


def test_second_acquire_while_leased_is_busy_and_keeps_dirty_work(env: Env) -> None:
    """A3: a run that does not own the lease is refused; nothing is written or deleted."""
    runner = _make_run(env, "run-1")
    other = _make_run(env, "run-2", state="done")
    first = env.provider.acquire(_request(env, run_id=runner))
    checkout = Path(first.record.path)
    _touch(checkout, "keep.txt", "held by run-1")

    with _expect(BUSY):
        env.provider.acquire(_request(env, run_id=other))

    assert (checkout / "keep.txt").read_text(encoding="utf-8") == "held by run-1"
    assert _raw_row(env, env.repo_id, env.bot_id) == ("leased", runner)
    # No second checkout appeared anywhere under the state root.
    assert list(env.root.rglob("keep.txt")) == [checkout / "keep.txt"]


def test_one_active_lease_per_bot_across_repositories(env: Env) -> None:
    """A4: D02's partial unique index is per Bot, so another repo is busy too."""
    other_repo, other_id = _add_repo(env, "repo-two")
    runner = _make_run(env)
    env.provider.acquire(_request(env, run_id=runner))

    with _expect(BUSY):
        env.provider.acquire(
            _request(
                env,
                run_id=runner,
                repo=other_repo,
                repo_id_=other_id,
                base_sha=_head(other_repo),
            )
        )

    assert _raw_row(env, other_id, env.bot_id) is None
    assert not paths.worktree_dir_for_bot(other_id, env.bot_id).exists()


def test_acquire_without_run_leaves_ready_state(env: Env) -> None:
    """The M3-style call (no run) acquires a clean checkout into ``ready``."""
    result = env.provider.acquire(_request(env))
    assert result.record.state == "ready"
    assert result.record.lease_run_id is None
    assert _raw_row(env, env.repo_id, env.bot_id) == ("ready", None)


# ---------------------------------------------------------------------------
# A5/A23 · release never touches uncommitted work
# ---------------------------------------------------------------------------


def test_release_keeps_dirty_checkout_and_records_dirty_state(env: Env) -> None:
    """A5: release clears the lease, makes no git write and tells the truth about dirt."""
    run = _make_run(env)
    acquired = env.provider.acquire(_request(env, run_id=run))
    checkout = Path(acquired.record.path)
    _touch(checkout, "keep.txt", "do not lose me")
    _git("add", "-A", cwd=checkout)
    (checkout / "staged.txt").write_text("staged", encoding="utf-8")

    result = env.provider.release(env.repo_id, env.bot_id)

    assert result.released is True
    assert result.dirty is True
    assert result.record is not None
    assert result.record.state == "dirty"
    assert result.record.lease_run_id is None
    assert (checkout / "keep.txt").read_text(encoding="utf-8") == "do not lose me"
    assert (checkout / "staged.txt").read_text(encoding="utf-8") == "staged"
    assert _raw_row(env, env.repo_id, env.bot_id) == ("dirty", None)
    # The checkout is still registered with git: release never removes a worktree.
    assert _git("worktree", "list", "--porcelain", cwd=env.repo).count("worktree ") == 2


def test_release_clears_the_lease_and_never_upserts_a_row(env: Env) -> None:
    """A23: releasing an unknown (repo, bot) is an idempotent no-op, not an implicit create."""
    result = env.provider.release(env.repo_id, env.bot_id)
    assert result.released is False
    assert result.record is None
    assert _raw_row(env, env.repo_id, env.bot_id) is None


# ---------------------------------------------------------------------------
# A6/A7 · checkpoint
# ---------------------------------------------------------------------------


def test_checkpoint_commits_locally_and_never_pushes(env: Env) -> None:
    """A6: the WIP checkpoint is a local-only commit; the branch never reaches the remote."""
    remote = env.repo.parent / "remote.git"
    _git("init", "-q", "--bare", str(remote), cwd=env.repo.parent)
    _git("remote", "add", "origin", str(remote), cwd=env.repo)
    _git("push", "-q", "origin", "main", cwd=env.repo)
    acquired = env.provider.acquire(_request(env))
    checkout = Path(acquired.record.path)
    _touch(checkout, "uncommitted.txt", "wip content")

    result = env.provider.checkpoint(env.repo_id, env.bot_id, task="t1")

    assert result.created is True
    assert result.commit is not None
    assert len(result.commit) == 40
    assert result.files >= 1
    assert result.diff_sha256 is not None
    assert len(result.diff_sha256) == 64
    assert _git("cat-file", "-t", result.commit, cwd=checkout).strip() == "commit"
    assert _git("log", "-1", "--format=%s", cwd=checkout).strip() == "wip(t1): checkpoint"
    assert _status(checkout) == []
    assert Path(result.record.path) == checkout
    assert _raw_row(env, env.repo_id, env.bot_id) == ("ready", None)
    # No push happened: the remote only knows main, and the Bot branch does not exist there.
    remote_refs = _git("for-each-ref", "--format=%(refname)", "refs/heads", cwd=remote).split()
    assert remote_refs == ["refs/heads/main"]
    assert f"refs/heads/{BRANCH}" not in _git("for-each-ref", "--format=%(refname)", cwd=remote)


def test_checkpoint_is_a_noop_on_a_clean_checkout(env: Env) -> None:
    """A7: a checkpoint never creates an empty commit."""
    acquired = env.provider.acquire(_request(env))
    before = _head(Path(acquired.record.path))

    result = env.provider.checkpoint(env.repo_id, env.bot_id, task="t1")

    assert result.created is False
    assert result.commit is None
    assert result.files == 0
    assert result.diff_sha256 is None
    assert _head(Path(acquired.record.path)) == before


def test_checkpoint_rejects_unsafe_task_labels(env: Env) -> None:
    """B32: the checkpoint label is a kernel label, never user prose or a path."""
    env.provider.acquire(_request(env))
    for bad in ("", "../escape", "two words", "a/b", "x" * 80):
        with _expect(INVALID_PARAMS):
            env.provider.checkpoint(env.repo_id, env.bot_id, task=bad)


# ---------------------------------------------------------------------------
# A8/A9/A10/A11/A12 · reset
# ---------------------------------------------------------------------------


def test_reset_requires_explicit_confirmation(env: Env) -> None:
    """A8: dirty without ``confirm`` is WORKTREE_CONFLICT; clean is INVALID_PARAMS."""
    acquired = env.provider.acquire(_request(env))
    checkout = Path(acquired.record.path)
    _touch(checkout, "keep.txt", "unconfirmed")

    with _expect(WORKTREE_CONFLICT):
        env.provider.reset(env.repo_id, env.bot_id, confirm=False)
    assert (checkout / "keep.txt").read_text(encoding="utf-8") == "unconfirmed"

    env.provider.checkpoint(env.repo_id, env.bot_id, task="t1")
    with _expect(INVALID_PARAMS):
        env.provider.reset(env.repo_id, env.bot_id, confirm=False)
    assert _status(checkout) == []


def test_reset_checkpoints_then_discards_and_is_recoverable(env: Env) -> None:
    """A9: WIP checkpoint first, hard reset second, audit record third; nothing is lost silently."""
    acquired = env.provider.acquire(_request(env))
    checkout = Path(acquired.record.path)
    pre_head = _head(checkout)
    _touch(checkout, "uncommitted.txt", "discard me")

    result = env.provider.reset(env.repo_id, env.bot_id, confirm=True, task="r1")

    assert result.reset is True
    assert result.discarded_files >= 1
    assert result.discarded_diff_sha256 is not None
    assert len(result.discarded_diff_sha256) == 64
    assert result.wip_commit is not None
    assert len(result.wip_commit) == 40
    assert not (checkout / "uncommitted.txt").exists()
    assert _status(checkout) == []
    assert _head(checkout) == pre_head
    assert _raw_row(env, env.repo_id, env.bot_id) == ("ready", None)
    # The discarded work is recoverable from the audited WIP commit object.
    assert _git("cat-file", "-t", result.wip_commit, cwd=checkout).strip() == "commit"
    subject = _git("show", "--format=%s", "--no-patch", result.wip_commit, cwd=checkout)
    assert subject.strip() == "wip(r1): checkpoint"
    # The audit event carries the hashes and no absolute path / file content.
    reset_events = [payload for name, payload in env.events if name == "workspace.reset"]
    assert len(reset_events) == 1
    payload = reset_events[0]
    assert payload["discardedDiffSha256"] == result.discarded_diff_sha256
    assert payload["wipCommit"] == result.wip_commit
    serialized = json.dumps(payload)
    assert str(env.root) not in serialized
    assert str(env.repo) not in serialized
    assert "discard me" not in serialized


def test_reset_is_refused_while_leased(env: Env) -> None:
    """A10: reset requires the lease to be free, even with ``confirm=True``."""
    run = _make_run(env)
    acquired = env.provider.acquire(_request(env, run_id=run))
    checkout = Path(acquired.record.path)
    _touch(checkout, "keep.txt", "leased work")

    with _expect(BUSY):
        env.provider.reset(env.repo_id, env.bot_id, confirm=True)
    assert (checkout / "keep.txt").read_text(encoding="utf-8") == "leased work"
    assert _raw_row(env, env.repo_id, env.bot_id) == ("leased", run)


def test_reset_with_no_dirty_state_succeeds_after_confirmation(env: Env) -> None:
    """A11: a clean checkout resets as a no-op (no WIP commit, no diff hash)."""
    acquired = env.provider.acquire(_request(env))
    head = _head(Path(acquired.record.path))

    result = env.provider.reset(env.repo_id, env.bot_id, confirm=True)

    assert result.reset is True
    assert result.discarded_files == 0
    assert result.wip_commit is None
    assert result.discarded_diff_sha256 is None
    assert _head(Path(acquired.record.path)) == head
    assert _raw_row(env, env.repo_id, env.bot_id) == ("ready", None)


def test_reset_with_no_row_is_an_idempotent_noop(env: Env) -> None:
    """B28: resetting a workspace that was never acquired does not invent one."""
    result = env.provider.reset(env.repo_id, env.bot_id, confirm=True)
    assert result.reset is False
    assert result.record is None
    assert _raw_row(env, env.repo_id, env.bot_id) is None


def test_acquire_release_reset_acquire_cycle(env: Env) -> None:
    """A12: the doc-19 cycle: acquire → dirty → checkpoint → explicit reset → acquire."""
    run = _make_run(env)
    acquired = env.provider.acquire(_request(env, run_id=run))
    checkout = Path(acquired.record.path)
    _touch(checkout, "cycle.txt", "cycle work")
    checkpoint = env.provider.checkpoint(env.repo_id, env.bot_id, task="t1", run_id=run)
    assert checkpoint.created is True
    env.provider.release(env.repo_id, env.bot_id)
    assert _raw_row(env, env.repo_id, env.bot_id) == ("ready", None)

    reset = env.provider.reset(env.repo_id, env.bot_id, confirm=True)
    assert reset.reset is True
    assert _status(checkout) == []
    assert checkpoint.commit is not None
    assert _git("cat-file", "-t", checkpoint.commit, cwd=checkout).strip() == "commit"

    again = env.provider.acquire(_request(env))
    assert again.record.worktree_id == acquired.record.worktree_id
    assert again.record.state == "ready"
    assert Path(again.record.path) == checkout
    assert _status(checkout) == []


def test_acquire_heals_a_checkout_without_a_row(env: Env) -> None:
    """A21/B2: a crash between ``worktree add`` and the INSERT is healed by adoption."""
    target = paths.worktree_dir_for_bot(env.repo_id, env.bot_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    _git("worktree", "add", "-b", BRANCH, str(target), env.base_sha, cwd=env.repo)
    assert _raw_row(env, env.repo_id, env.bot_id) is None

    result = env.provider.acquire(_request(env))

    assert result.reused is False
    assert result.created is False
    assert result.record.state == "ready"
    assert Path(result.record.path) == target
    assert _head(target) == env.base_sha
    assert _raw_row(env, env.repo_id, env.bot_id) == ("ready", None)


def test_acquire_recreates_a_pruned_checkout(env: Env) -> None:
    """A22/B4: a row whose directory was removed gets the checkout recreated."""
    acquired = env.provider.acquire(_request(env))
    checkout = Path(acquired.record.path)
    checkout_id = acquired.record.worktree_id
    shutil.rmtree(checkout)
    assert not checkout.exists()

    result = env.provider.acquire(_request(env))

    assert result.created is True
    assert result.reused is False
    assert result.record.worktree_id == checkout_id
    assert Path(result.record.path) == checkout
    assert checkout.is_dir()
    assert _status(checkout) == []


# ---------------------------------------------------------------------------
# A13/A19 · layout safety
# ---------------------------------------------------------------------------


def test_outside_state_root_paths_are_refused(env: Env, tmp_path: Path) -> None:
    """A13/B17–B19: symlinked roots, symlinked repo dirs and traversal tokens never build a path."""
    outside = tmp_path / "outside"
    outside.mkdir()
    root = env.root
    root.parent.mkdir(parents=True, exist_ok=True)
    root.symlink_to(outside, target_is_directory=True)
    symlinked = WorktreeProvider(env.store, worktrees_root=root)
    with _expect(PATH_OUTSIDE_ROOT):
        symlinked.layout_path(env.repo_id, env.token)
    with _expect(PATH_OUTSIDE_ROOT):
        symlinked.acquire(_request(env))
    assert list(outside.iterdir()) == []

    root.unlink()
    root.mkdir()
    repo_dir = root / env.repo_id
    repo_dir.symlink_to(outside, target_is_directory=True)
    with _expect(PATH_OUTSIDE_ROOT):
        env.provider.layout_path(env.repo_id, env.token)
    with _expect(PATH_OUTSIDE_ROOT):
        env.provider.acquire(_request(env))
    assert list(outside.iterdir()) == []
    assert not (outside / env.token).exists()

    for bad_token in ("../escape", "a/b", "", "A" * 4, "-leading"):
        with _expect(INVALID_PARAMS):
            env.provider.layout_path(env.repo_id, bad_token)
    for bad_repo in ("../repo", "abc", "A" * 12, "0" * 13):
        with _expect(INVALID_PARAMS):
            env.provider.layout_path(bad_repo, env.token)


def test_provider_layout_agrees_with_storage_paths(env: Env) -> None:
    """A19: the provider's layout and D04a's id-derived path are the same directory."""
    assert env.provider.layout_path(env.repo_id, env.token) == paths.worktree_dir_for_bot(
        env.repo_id, env.bot_id
    )
    assert env.token == bot_path_token(env.bot_id)


def test_occupied_worktree_directory_is_never_deleted(env: Env) -> None:
    """A14/B15: a non-empty directory we did not create is a conflict, and it survives."""
    target = paths.worktree_dir_for_bot(env.repo_id, env.bot_id)
    target.mkdir(parents=True)
    (target / "user-file.txt").write_text("mine", encoding="utf-8")

    with _expect(WORKTREE_CONFLICT):
        env.provider.acquire(_request(env))

    assert (target / "user-file.txt").read_text(encoding="utf-8") == "mine"
    assert _raw_row(env, env.repo_id, env.bot_id) is None

    file_target = env.repo.parent / "not-a-dir"
    file_target.write_text("file", encoding="utf-8")
    wrong = WorktreeProvider(env.store, worktrees_root=file_target)
    with _expect(PATH_OUTSIDE_ROOT):
        wrong.acquire(_request(env))
    assert file_target.read_text(encoding="utf-8") == "file"


# ---------------------------------------------------------------------------
# A15/A16/A17 · repo and git facts
# ---------------------------------------------------------------------------


def test_repo_deleted_or_git_broken_is_repo_not_bound(env: Env) -> None:
    """A15/B11: a moved/removed repository or a deleted ``.git`` is refused before any write."""
    env.provider.acquire(_request(env))
    checkout = env.provider.get(env.repo_id, env.bot_id)
    assert checkout is not None

    shutil.rmtree(env.repo / ".git")
    with _expect(REPO_NOT_BOUND):
        env.provider.acquire(_request(env))
    assert Path(checkout.path).is_dir()  # the Bot checkout is not deleted because the repo broke

    plain = env.repo.parent / "plain-dir"
    plain.mkdir()
    with _expect(REPO_NOT_BOUND):
        env.provider.acquire(_request(env, repo=plain))


def test_branch_checked_out_elsewhere_is_a_conflict(env: Env) -> None:
    """A16/B14: git's "branch is already checked out" is a normal conflict, not INTERNAL."""
    other = env.repo.parent / "elsewhere"
    _git("worktree", "add", "-b", BRANCH, str(other), env.base_sha, cwd=env.repo)

    with _expect(WORKTREE_CONFLICT):
        env.provider.acquire(_request(env))
    assert _raw_row(env, env.repo_id, env.bot_id) is None
    assert other.is_dir()


def test_base_sha_must_be_a_real_commit(env: Env) -> None:
    """A17/B13: base refs are full object ids of real commits (V02 never feeds a raw ref to git)."""
    for bad in ("deadbeef", "main", "HEAD", "f" * 40, env.base_sha.upper()):
        with _expect(BAD_BASE_REF):
            env.provider.acquire(_request(env, base_sha=bad))
    assert not paths.worktree_dir_for_bot(env.repo_id, env.bot_id).exists()


def test_acquire_rejects_an_unsafe_branch_name(env: Env) -> None:
    """B13-adjacent: a branch is an argv fragment, so its shape is validated before git sees it."""
    for bad in ("-x", "a..b", "a//b", "a/", "trailing.", "has space"):
        with _expect(INVALID_PARAMS):
            env.provider.acquire(_request(env, branch=bad))


# ---------------------------------------------------------------------------
# A18/A24 · fix checkouts (doc 19 §1's second checkout)
# ---------------------------------------------------------------------------


def test_fix_checkout_limit_is_two_total(env: Env) -> None:
    """A18: main + one fix checkout; the second fix checkout is WORKTREE_CONFLICT."""
    env.provider.acquire(_request(env))

    fix = env.provider.acquire_fix_checkout(
        repo_id=env.repo_id,
        bot_token=env.token,
        repo_root=env.repo,
        workstream_branch=BRANCH,
        base_sha=env.base_sha,
    )

    assert fix.index == 1
    assert fix.branch == f"{BRANCH}-fix-1"
    assert Path(fix.path).is_dir()
    assert Path(fix.path).name == f"{env.token}-fix-1"
    assert _head(Path(fix.path)) == env.base_sha
    assert _raw_row(env, env.repo_id, env.bot_id) == ("ready", None)  # fix checkouts are not rows

    with _expect(WORKTREE_CONFLICT):
        env.provider.acquire_fix_checkout(
            repo_id=env.repo_id,
            bot_token=env.token,
            repo_root=env.repo,
            workstream_branch=BRANCH,
            base_sha=env.base_sha,
        )
    assert _git("worktree", "list", "--porcelain", cwd=env.repo).count("worktree ") == 3


def test_fix_checkout_requires_the_main_checkout(env: Env) -> None:
    """B34: no main checkout, no fix checkout."""
    with _expect(WORKTREE_CONFLICT):
        env.provider.acquire_fix_checkout(
            repo_id=env.repo_id,
            bot_token=env.token,
            repo_root=env.repo,
            workstream_branch=BRANCH,
            base_sha=env.base_sha,
        )


def test_checkout_list_includes_main_and_fix_checkouts(env: Env) -> None:
    """A24: the Workspace panel's list comes from git and covers the untracked fix checkout."""
    env.provider.acquire(_request(env))
    fix = env.provider.acquire_fix_checkout(
        repo_id=env.repo_id,
        bot_token=env.token,
        repo_root=env.repo,
        workstream_branch=BRANCH,
        base_sha=env.base_sha,
    )

    checkouts = env.provider.checkouts(repo_id=env.repo_id, bot_token=env.token, repo_root=env.repo)

    assert [entry.tracked for entry in checkouts] == [True, False]
    assert checkouts[0].branch == BRANCH
    assert checkouts[1].branch == f"{BRANCH}-fix-1"
    assert checkouts[1].path == fix.path


# ---------------------------------------------------------------------------
# A20 · no path leakage; B35 · lease coupling at the store boundary
# ---------------------------------------------------------------------------


def test_errors_and_events_do_not_leak_absolute_paths(env: Env) -> None:
    """A20: a message never echoes the state root, the repo path or git's localized stderr."""
    messages: list[str] = []
    for call in (
        lambda: env.provider.checkpoint(env.repo_id, env.bot_id, task="t1"),
        lambda: env.provider.acquire(_request(env, base_sha="deadbeef")),
        lambda: env.provider.checkpoint(env.repo_id, env.bot_id, task="../x"),
    ):
        with pytest.raises(WorktreeProviderError) as caught:
            call()
        messages.append(caught.value.message)
    acquired = env.provider.acquire(_request(env))
    _touch(Path(acquired.record.path), "x.txt", "x")
    env.provider.checkpoint(env.repo_id, env.bot_id, task="t1")
    env.provider.release(env.repo_id, env.bot_id)
    serialized_events = json.dumps([payload for _, payload in env.events])
    for text in messages:
        assert str(env.root) not in text
        assert str(env.repo) not in text
        assert str(env.db_path) not in text
    assert str(env.root) not in serialized_events
    assert str(env.repo) not in serialized_events


def test_store_claim_on_a_leased_bot_is_refused(env: Env) -> None:
    """B35: the D02 partial unique index (one lease per Bot) is surfaced as BUSY."""
    _other_repo, other_id = _add_repo(env, "repo-two")
    first_run = _make_run(env, "run-a")
    second_run = _make_run(env, "run-b", state="done")
    env.provider.acquire(_request(env, run_id=first_run))
    # Manufacture the "ready row in another repo" state a crashed acquire could leave.
    env.store.insert(
        repo_id=other_id,
        bot_id=env.bot_id,
        path=str(paths.worktree_dir_for_bot(other_id, env.bot_id)),
        branch=BRANCH,
        base_sha=env.base_sha,
        state="ready",
        lease_run_id=None,
        now=1000.0,
    )
    with pytest.raises(WorktreeStateError) as caught:
        env.store.claim(other_id, env.bot_id, run_id=second_run, now=1000.0)
    assert caught.value.code == BUSY
    assert _raw_row(env, other_id, env.bot_id) == ("ready", None)
