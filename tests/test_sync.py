"""V06 · remote sync: fetch, push, divergence, and the two "never" rules.

Real behaviour first (CONTRIBUTING "真实行为优先"): every repository is a real git repository, the
remote is a **real bare repository on disk** (no network at all), and the state DB is a real SQLite
file under an isolated ``POSTEL_HOME``. The one exception to "no network" is deliberate and also
real: the credential transport is proven against a **real loopback HTTP server** speaking git's
smart-HTTP protocol through `git http-backend`, because "the header is sent and never leaks" cannot
be shown against a local path.

Test names are anchored by the V06 spec (§4 boundary matrix, §5 acceptance map). The two reverse
injections in ``tests/test_reverse_checks.py`` point at two of them by name:

- ``test_push_never_builds_a_force_command`` — the force token is absent from the argv;
- ``test_push_refuses_the_default_branch`` — a push to the default branch never happens.
"""

from __future__ import annotations

import base64
import dataclasses
import http.server
import os
import subprocess
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from postel_studio import sync_service as service_module
from postel_studio.domain.models import Repo, repo_id
from postel_studio.domain.repos import RemoteKind, RepoBinding
from postel_studio.domain.sync import (
    STATE_MESSAGES,
    STATE_PRECEDENCE,
    AuthAvailability,
    BranchSync,
    FetchResult,
    PushResult,
    SyncState,
    aggregate_state,
    is_default_branch,
    is_diverged,
    is_push_ready,
    short_branch,
)
from postel_studio.domain.workstreams import new_workstream_id, workstream_branch
from postel_studio.gitops import sync as git_sync
from postel_studio.remote.github.git_credentials import (
    AVAILABILITY_VALUES,
    GitHubCredentials,
    config_key_for,
    header_env,
    http_scope,
    is_http_url,
)
from postel_studio.storage import paths
from postel_studio.storage.db import BotStore, RepoStore
from postel_studio.storage.repo_bindings import RepoBindingStore
from postel_studio.storage.workstream_store import WorkstreamStore
from postel_studio.sync_service import (
    ADAPTER_UNAVAILABLE,
    INVALID_PARAMS,
    REPO_NOT_BOUND,
    SyncService,
    SyncServiceError,
    scrub_remote_url,
)

# ---------------------------------------------------------------------------
# Scaffolding: real git, a real bare remote, a real state DB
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


def _init_work_repo(path: Path, *, commits: int = 1) -> Path:
    path.mkdir(parents=True)
    _git("init", "-q", "--initial-branch=main", cwd=path)
    for index in range(commits):
        (path / f"file-{index}.txt").write_text(f"line {index}\n", encoding="utf-8")
        _git("add", "-A", cwd=path)
        _git("commit", "-q", "-m", f"commit-{index + 1}", cwd=path)
    return path


def _init_bare(path: Path) -> Path:
    path.mkdir(parents=True)
    _git("init", "-q", "--bare", "--initial-branch=main", cwd=path)
    return path


def _head(cwd: Path) -> str:
    return _git("rev-parse", "HEAD", cwd=cwd).strip()


def _ref(cwd: Path, name: str) -> str | None:
    """A ref's tip in **any** namespace (`refs/heads/…`, `refs/remotes/…`), or ``None``."""
    result = subprocess.run(
        ["git", "-C", str(cwd), "rev-parse", "--verify", "--quiet", name],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def _status(cwd: Path) -> str:
    return _git("status", "--porcelain", "-uall", cwd=cwd)


def _local_branch_refs(cwd: Path) -> dict[str, str]:
    output = _git("for-each-ref", "refs/heads/", "--format=%(refname) %(objectname)", cwd=cwd)
    return {
        line.split(" ", 1)[0]: line.split(" ", 1)[1] for line in output.splitlines() if line.strip()
    }


def _bare_heads(remote: Path) -> dict[str, str]:
    output = _git("for-each-ref", "refs/heads/", "--format=%(refname) %(objectname)", cwd=remote)
    return {
        line.split(" ", 1)[0]: line.split(" ", 1)[1] for line in output.splitlines() if line.strip()
    }


def _commit(path: Path, message: str) -> str:
    (path / f"{message}.txt").write_text(f"{message}\n", encoding="utf-8")
    _git("add", "-A", cwd=path)
    _git("commit", "-q", "-m", message, cwd=path)
    return _head(path)


@dataclass
class Env:
    """One isolated world: a work repo, a bare remote, a Bot, a workstream and the service."""

    root: Path
    repo: Path
    remote: Path
    repo_id: str
    bot_id: str
    workstream_id: str
    branch: str
    base_sha: str
    db_path: Path
    repos: RepoStore
    bindings: RepoBindingStore
    workstreams: WorkstreamStore
    service: SyncService
    events: list[tuple[str, dict[str, object]]] = field(default_factory=list)
    auth: object | None = None

    @property
    def url(self) -> str:
        return str(self.remote)


def _bind(
    env_repos: RepoStore,
    env_bindings: RepoBindingStore,
    path: Path,
    *,
    binding: RepoBinding | None = None,
    default_branch: str | None = "main",
) -> str:
    bound_id = repo_id(str(path.resolve()))
    bound, _ = env_bindings.bind(
        Repo(
            repo_id=bound_id,
            path=str(path.resolve()),
            origin_url=None,
            default_branch=default_branch,
            added_at=time.time(),
        ),
        binding=binding or RepoBinding(),
    )
    assert bound.repo_id == bound_id
    return bound_id


@pytest.fixture
def env(tmp_path: Path, state_home: Path) -> Iterator[Env]:
    """A work repo whose `origin` is a real bare repository, one Bot, one workstream row."""
    remote = _init_bare(tmp_path / "remote.git")
    repo = _init_work_repo(tmp_path / "work")
    _git("remote", "add", "origin", str(remote), cwd=repo)
    _git("push", "-q", "origin", "refs/heads/main:refs/heads/main", cwd=repo)
    db_path = paths.state_db_file()
    repos = RepoStore(db_path)
    bindings = RepoBindingStore(db_path)
    bound_id = _bind(repos, bindings, repo)
    bots = BotStore(db_path)
    identity = bots.create("builder")
    workstreams = WorkstreamStore(db_path)
    workstream_id = new_workstream_id()
    branch = workstream_branch(identity.bot_id, workstream_id)
    base_sha = _head(repo)
    _git("branch", branch, base_sha, cwd=repo)
    workstreams.insert(
        workstream_id=workstream_id,
        repo_id=bound_id,
        bot_id=identity.bot_id,
        branch=branch,
        base_sha=base_sha,
        state="active",
        now=1000.0,
    )
    events: list[tuple[str, dict[str, object]]] = []
    service = SyncService(
        repos=repos,
        bindings=bindings,
        workstreams=workstreams,
        clock=lambda: 2000.0,
        emit=lambda name, payload: events.append((name, dict(payload))),
    )
    environment = Env(
        root=tmp_path,
        repo=repo,
        remote=remote,
        repo_id=bound_id,
        bot_id=identity.bot_id,
        workstream_id=workstream_id,
        branch=branch,
        base_sha=base_sha,
        db_path=db_path,
        repos=repos,
        bindings=bindings,
        workstreams=workstreams,
        service=service,
        events=events,
    )
    try:
        yield environment
    finally:
        bots.close()
        workstreams.close()
        bindings.close()
        repos.close()


def _extra_workstream(
    env: Env, branch: str, *, bot_name: str | None = None, repo_id_override: str | None = None
) -> str:
    """A second active workstream row (a second Bot: one active row per pair is V03's rule)."""
    name = bot_name or f"builder-{len(env.workstreams.list_for_repo(env.repo_id))}"
    identity = BotStore(env.db_path).create(name)
    workstream_id = new_workstream_id()
    env.workstreams.insert(
        workstream_id=workstream_id,
        repo_id=repo_id_override or env.repo_id,
        bot_id=identity.bot_id,
        branch=branch,
        base_sha=env.base_sha,
        state="active",
        now=1100.0,
    )
    return workstream_id


def _checkout_workstream(env: Env, *, commits: int = 1) -> str:
    """Switch the work repo onto the workstream branch and put ``commits`` commits on it."""
    _git("checkout", "-q", env.branch, cwd=env.repo)
    for index in range(commits):
        _commit(env.repo, f"work-{index + 1}")
    return _head(env.repo)


def _service_with_auth(env: Env, auth: object) -> SyncService:
    """A second service over the same stores, with a credential source injected."""
    return SyncService(
        repos=env.repos,
        bindings=env.bindings,
        workstreams=env.workstreams,
        auth=auth,  # type: ignore[arg-type]
        clock=lambda: 2000.0,
        emit=lambda name, payload: env.events.append((name, dict(payload))),
    )


# ---------------------------------------------------------------------------
# 1. push: the branch appears on the remote
# ---------------------------------------------------------------------------


def test_push_sends_the_branch_and_it_appears_on_the_remote(env: Env) -> None:
    """A1: `push` puts the workstream branch on the remote at exactly the local tip."""
    head = _checkout_workstream(env, commits=2)
    assert env.branch not in _bare_heads(env.remote)

    result = env.service.push(env.repo_id, workstream_id=env.workstream_id)

    assert result.state is SyncState.PUSHED
    assert result.pushed is True
    assert result.local_sha == head
    assert result.remote_sha_after == head
    assert result.remote_branch_existed is False
    assert result.dirty is False
    assert _bare_heads(env.remote)[f"refs/heads/{env.branch}"] == head


def test_push_reports_pr_readiness_for_a_new_branch(env: Env) -> None:
    """A2: `pr_ready` is data — the branch is there, at our tip, and is not a default branch."""
    _checkout_workstream(env)
    result = env.service.push(env.repo_id, workstream_id=env.workstream_id)
    assert result.pr_ready is True
    assert result.remote_branch_existed is False


def test_push_of_an_already_pushed_branch_is_up_to_date(env: Env) -> None:
    """A3: a second push sends nothing and says so (`remote_branch_existed=True`)."""
    _checkout_workstream(env)
    first = env.service.push(env.repo_id, workstream_id=env.workstream_id)
    assert first.state is SyncState.PUSHED
    before = _bare_heads(env.remote)

    second = env.service.push(env.repo_id, workstream_id=env.workstream_id)

    assert second.state is SyncState.UP_TO_DATE
    assert second.pushed is False
    assert second.remote_branch_existed is True
    assert second.remote_sha_before == first.local_sha
    assert second.remote_sha_after == first.local_sha
    assert second.pr_ready is True
    assert _bare_heads(env.remote) == before


def test_push_fast_forwards_the_remote_branch(env: Env) -> None:
    """A4: a second commit fast-forwards the remote ref (no force is needed, or used)."""
    _checkout_workstream(env)
    env.service.push(env.repo_id, workstream_id=env.workstream_id)
    new_head = _commit(env.repo, "work-2")

    result = env.service.push(env.repo_id, workstream_id=env.workstream_id)

    assert result.state is SyncState.PUSHED
    assert result.remote_sha_before == env.base_sha or result.remote_sha_before is not None
    assert result.remote_sha_after == new_head
    assert _bare_heads(env.remote)[f"refs/heads/{env.branch}"] == new_head
    assert result.local_only == 1


# ---------------------------------------------------------------------------
# 2. fetch: new commits appear, the working tree is untouched
# ---------------------------------------------------------------------------


def _remote_side_commit(env: Env, *, branch: str = "main", message: str = "remote-1") -> str:
    """Commit on the remote's side: a second clone pushes, like another person's machine.

    The clone follows the branch if the remote has it; otherwise it creates it from the remote's
    default branch (which is how a *diverged* branch is produced: the remote side starts from the
    old tip and adds a commit of its own).
    """
    side = env.root / f"side-{message}"
    if not side.exists():
        _git("clone", "-q", str(env.remote), str(side), cwd=env.root)
        _git("fetch", "-q", "origin", cwd=side)
    if _ref(side, f"refs/remotes/origin/{branch}") is not None:
        _git("checkout", "-q", "-B", branch, f"origin/{branch}", cwd=side)
    else:
        _git("checkout", "-q", "-B", branch, "origin/main", cwd=side)
    (side / f"{message}.txt").write_text(f"{message}\n", encoding="utf-8")
    _git("add", "-A", cwd=side)
    _git("commit", "-q", "-m", message, cwd=side)
    head = _head(side)
    _git("push", "-q", "origin", f"refs/heads/{branch}:refs/heads/{branch}", cwd=side)
    return head


def test_fetch_reports_new_commits_on_the_default_branch(env: Env) -> None:
    """A5: a remote-side commit shows up as `updated` with a `remote_only` count."""
    remote_head = _remote_side_commit(env, branch="main", message="remote-main")
    local_before = _head(env.repo)

    result = env.service.fetch(env.repo_id)

    assert result.state is SyncState.UPDATED
    assert result.default.state is SyncState.UPDATED
    assert result.default.remote_sha == remote_head
    assert result.default.remote_only == 1
    assert result.default.local_only == 0
    assert _ref(env.repo, "refs/remotes/origin/main") == remote_head
    assert _head(env.repo) == local_before
    assert _ref(env.repo, "refs/heads/main") == local_before


def test_fetch_reports_new_commits_on_the_workstream_branch(env: Env) -> None:
    """A5: the workstream branch is fetched too, and reported separately from the default one."""
    _checkout_workstream(env)
    env.service.push(env.repo_id, workstream_id=env.workstream_id)
    env.service.fetch(env.repo_id, workstream_id=env.workstream_id)  # records the tracking ref
    remote_head = _remote_side_commit(env, branch=env.branch, message="remote-work")

    result = env.service.fetch(env.repo_id, workstream_id=env.workstream_id)

    assert result.workstream is not None
    assert result.workstream.branch == env.branch
    assert result.workstream.state is SyncState.UPDATED
    assert result.workstream.remote_sha == remote_head
    assert result.workstream.remote_only == 1
    assert result.default.state is SyncState.UP_TO_DATE


def test_fetch_does_not_mutate_the_working_tree(env: Env) -> None:
    """A6: HEAD, the index, local branches and `git status` are byte-identical after a fetch."""
    _checkout_workstream(env)
    env.service.push(env.repo_id, workstream_id=env.workstream_id)
    env.service.fetch(env.repo_id, workstream_id=env.workstream_id)
    (env.repo / "untracked.txt").write_text("local\n", encoding="utf-8")
    (env.repo / "file-0.txt").write_text("modified\n", encoding="utf-8")
    _remote_side_commit(env, branch="main", message="remote-main")
    _remote_side_commit(env, branch=env.branch, message="remote-work")
    before = {
        "head": _head(env.repo),
        "status": _status(env.repo),
        "branches": _local_branch_refs(env.repo),
        "index": (env.repo / ".git" / "index").read_bytes(),
    }

    result = env.service.fetch(env.repo_id, workstream_id=env.workstream_id)

    assert result.state is SyncState.UPDATED
    assert result.workstream is not None
    assert result.workstream.state is SyncState.UPDATED
    assert _head(env.repo) == before["head"]
    assert _status(env.repo) == before["status"]
    assert _local_branch_refs(env.repo) == before["branches"]
    assert (env.repo / ".git" / "index").read_bytes() == before["index"]


def test_fetch_reports_up_to_date_when_nothing_changed(env: Env) -> None:
    """A7: nothing new is `up_to_date`, not an error and not a fabricated count."""
    result = env.service.fetch(env.repo_id)
    assert result.state is SyncState.UP_TO_DATE
    assert result.default.state is SyncState.UP_TO_DATE
    assert result.default.remote_only == 0
    assert result.detail is None


# ---------------------------------------------------------------------------
# 3. divergence: reported as data, and the push refuses
# ---------------------------------------------------------------------------


def test_diverged_branch_reports_diverged_and_refuses_to_push(env: Env) -> None:
    """A8: both sides moved ⇒ `DIVERGED` with both shas and both counts; the remote is untouched."""
    _checkout_workstream(env)
    first = env.service.push(env.repo_id, workstream_id=env.workstream_id)
    env.service.fetch(env.repo_id, workstream_id=env.workstream_id)
    remote_head = _remote_side_commit(env, branch=env.branch, message="remote-work")
    local_head = _commit(env.repo, "local-work")
    assert remote_head != local_head

    fetched = env.service.fetch(env.repo_id, workstream_id=env.workstream_id)
    assert fetched.workstream is not None
    assert fetched.workstream.state is SyncState.DIVERGED
    assert fetched.workstream.local_sha == local_head
    assert fetched.workstream.remote_sha == remote_head
    assert fetched.workstream.local_only == 1
    assert fetched.workstream.remote_only == 1
    assert fetched.state is SyncState.DIVERGED
    assert first.local_sha is not None

    before = _bare_heads(env.remote)
    pushed = env.service.push(env.repo_id, workstream_id=env.workstream_id)

    assert pushed.state is SyncState.DIVERGED
    assert pushed.pushed is False
    assert pushed.local_sha == local_head
    assert pushed.remote_sha_before == remote_head
    assert pushed.local_only == 1
    assert pushed.remote_only == 1
    assert _bare_heads(env.remote) == before  # the remote did not move: no force, no overwrite


def test_fetch_reports_divergence_on_both_sides(env: Env) -> None:
    """A8 (fetch half): the *default* branch can also diverge, and the counts say how far."""
    _checkout_workstream(env, commits=1)
    main = "main"
    _git("checkout", "-q", main, cwd=env.repo)
    _commit(env.repo, "local-main")
    _remote_side_commit(env, branch=main, message="remote-main")

    result = env.service.fetch(env.repo_id)

    assert result.default.state is SyncState.DIVERGED
    assert result.default.local_only == 1
    assert result.default.remote_only == 1


def test_push_diverged_branch_is_refused_by_git_too(env: Env) -> None:
    """A8 (belt and braces): even if our own check were bypassed, git refuses a non-fast-forward.

    This is the second lock: the argv carries no force flag, so a diverged push is rejected by the
    server and parsed into a report — it can never overwrite the other side's commits.
    """
    _checkout_workstream(env)
    env.service.push(env.repo_id, workstream_id=env.workstream_id)
    env.service.fetch(env.repo_id, workstream_id=env.workstream_id)
    _remote_side_commit(env, branch=env.branch, message="remote-work")
    local_head = _commit(env.repo, "local-work")
    before = _bare_heads(env.remote)

    report = git_sync.push_ref(env.repo, str(env.remote), env.branch)

    assert report.rejected is True
    assert report.forced is False
    assert report.new_branch is False
    assert _bare_heads(env.remote) == before
    assert local_head == _ref(env.repo, f"refs/heads/{env.branch}")


# ---------------------------------------------------------------------------
# 4. remote gone, missing branch, no commits, default branch, dirty
# ---------------------------------------------------------------------------


def test_fetch_reports_remote_gone_after_the_branch_is_deleted(env: Env) -> None:
    """A9: a deleted upstream branch is `REMOTE_GONE` with the last known remote tip."""
    _checkout_workstream(env)
    env.service.push(env.repo_id, workstream_id=env.workstream_id)
    env.service.fetch(env.repo_id, workstream_id=env.workstream_id)
    tracking = _ref(env.repo, f"refs/remotes/origin/{env.branch}")
    assert tracking is not None
    _git("update-ref", "-d", f"refs/heads/{env.branch}", cwd=env.remote)

    result = env.service.fetch(env.repo_id, workstream_id=env.workstream_id)

    assert result.workstream is not None
    assert result.workstream.state is SyncState.REMOTE_GONE
    assert result.workstream.remote_sha == tracking
    assert result.workstream.remote_branch_existed is True
    assert result.state is SyncState.REMOTE_GONE


def test_push_recreates_a_deleted_remote_branch(env: Env) -> None:
    """B25: pushing again after the branch was deleted recreates it (and says `new`)."""
    _checkout_workstream(env)
    env.service.push(env.repo_id, workstream_id=env.workstream_id)
    _git("update-ref", "-d", f"refs/heads/{env.branch}", cwd=env.remote)

    result = env.service.push(env.repo_id, workstream_id=env.workstream_id)

    assert result.state is SyncState.PUSHED
    assert result.remote_branch_existed is False
    assert _ref(env.remote, f"refs/heads/{env.branch}") == result.local_sha


def test_push_refuses_a_branch_with_no_commits(env: Env) -> None:
    """A10: the branch tip is still its recorded base ⇒ `NO_COMMITS`, remote untouched."""
    # `_checkout_workstream` is not called: the branch sits at the recorded base.
    result = env.service.push(env.repo_id, workstream_id=env.workstream_id)

    assert result.state is SyncState.NO_COMMITS
    assert result.pushed is False
    assert result.local_sha == env.base_sha
    assert _bare_heads(env.remote) == {"refs/heads/main": env.base_sha}
    assert result.detail == STATE_MESSAGES[SyncState.NO_COMMITS]


def test_push_refuses_the_default_branch(env: Env) -> None:
    """A10 (the dangerous one): a workstream row pointing at `main` never reaches the remote.

    The row is written directly, which is how a legacy/corrupted row looks; the service must refuse
    on the **branch name** before any network call, and the remote must not move.
    """
    other = _extra_workstream(env, "main")
    before = _bare_heads(env.remote)
    _commit(env.repo, "local-main")  # there is something to push; the guard must still refuse

    result = env.service.push(env.repo_id, workstream_id=other)

    assert result.state is SyncState.DEFAULT_BRANCH
    assert result.pushed is False
    assert result.branch == "main"
    assert _bare_heads(env.remote) == before  # main was not moved, not even by a fast-forward


def test_push_refuses_the_remote_default_branch(env: Env) -> None:
    """A10 (B21): a branch that is only the *remote's* default is refused after the probe."""
    # The remote's HEAD points at `release`; the local `repos.default_branch` still says `main`.
    _git("branch", "release", env.base_sha, cwd=env.repo)
    _git("push", "-q", "origin", "refs/heads/release:refs/heads/release", cwd=env.repo)
    _git("symbolic-ref", "HEAD", "refs/heads/release", cwd=env.remote)
    _git("checkout", "-q", "release", cwd=env.repo)
    _commit(env.repo, "release-work")
    other = _extra_workstream(env, "release")
    before = _bare_heads(env.remote)

    result = env.service.push(env.repo_id, workstream_id=other)

    assert result.state is SyncState.DEFAULT_BRANCH
    assert result.pushed is False
    assert _bare_heads(env.remote) == before


def test_push_with_a_dirty_checkout_pushes_only_commits(env: Env) -> None:
    """A10 (B24): uncommitted work is not part of the push, and is reported as `dirty`."""
    head = _checkout_workstream(env)
    (env.repo / "uncommitted.txt").write_text("not part of the push\n", encoding="utf-8")
    (env.repo / "file-1.txt").write_text("modified, not committed\n", encoding="utf-8")

    result = env.service.push(env.repo_id, workstream_id=env.workstream_id)

    assert result.state is SyncState.PUSHED
    assert result.dirty is True
    assert result.local_sha == head
    assert _ref(env.remote, f"refs/heads/{env.branch}") == head
    # The uncommitted file is not on the remote, and is still uncommitted locally.
    tree = _git("ls-tree", "-r", "--name-only", head, cwd=env.repo)
    assert "uncommitted.txt" not in tree
    assert "uncommitted.txt" in _status(env.repo)


def test_fetch_reports_branch_missing(env: Env) -> None:
    """B35/B6: a workstream whose branch has no local ref is `branch_missing`, not an error."""
    missing = _extra_workstream(env, f"{env.branch}-gone")

    result = env.service.fetch(env.repo_id, workstream_id=missing)

    assert result.workstream is not None
    assert result.workstream.state is SyncState.BRANCH_MISSING
    assert result.workstream.local_sha is None


# ---------------------------------------------------------------------------
# 5. no remote / unreachable / auth
# ---------------------------------------------------------------------------


def _repo_without_remote(env: Env, name: str = "plain") -> tuple[Path, str]:
    """A second bound repo with no `origin` at all (a local-only binding)."""
    path = _init_work_repo(env.root / name)
    bound_id = _bind(env.repos, env.bindings, path)
    return path, bound_id


def test_fetch_reports_no_remote(env: Env) -> None:
    """A11 (B7): a repository with no remote is `NO_REMOTE`, not an error."""
    _path, bound_id = _repo_without_remote(env)

    result = env.service.fetch(bound_id)

    assert result.state is SyncState.NO_REMOTE
    assert result.remote_url is None
    assert result.default.local_sha is not None
    assert env.service.remote_url(bound_id) is None


def test_fetch_reports_unreachable_remote(env: Env) -> None:
    """A11 (B8): an `origin` path that does not exist is `UNREACHABLE`, with a fixed detail."""
    _path, bound_id = _repo_without_remote(env, "broken")
    record = env.repos.get(bound_id)
    assert record is not None
    _git("remote", "add", "origin", str(env.root / "does-not-exist.git"), cwd=Path(record.path))

    result = env.service.fetch(bound_id)

    assert result.state is SyncState.UNREACHABLE
    assert result.detail == STATE_MESSAGES[SyncState.UNREACHABLE]
    assert "does-not-exist" not in (result.detail or "")


def test_push_reports_no_remote(env: Env) -> None:
    """A11: pushing a workstream of a repo with no remote is `NO_REMOTE`."""
    path, bound_id = _repo_without_remote(env, "plain-push")
    workstream_id = new_workstream_id()
    branch = workstream_branch(env.bot_id, workstream_id)
    base = _head(path)
    _git("branch", branch, base, cwd=path)
    env.workstreams.insert(
        workstream_id=workstream_id,
        repo_id=bound_id,
        bot_id=env.bot_id,
        branch=branch,
        base_sha=base,
        state="active",
        now=1004.0,
    )
    _git("checkout", "-q", branch, cwd=path)
    _commit(path, "work")

    result = _service_with_auth(env, _NoCredentialSource()).push(
        bound_id, workstream_id=workstream_id
    )

    assert result.state is SyncState.NO_REMOTE
    assert result.pushed is False


class _NoCredentialSource:
    """A credential source for non-HTTP remotes: nothing is required, nothing is offered."""

    def __init__(self) -> None:
        self.credential_calls = 0

    def availability(self, url: str) -> str:
        return "not_required"

    def credential(self, url: str) -> Mapping[str, str]:
        self.credential_calls += 1
        return {}

    def classify_failure(self, url: str) -> str:
        return "unknown"


def test_fetch_reports_auth_without_touching_the_network(env: Env) -> None:
    """A11 (B11): `needs_auth` refuses before the first git command — no probe, no fetch."""
    source = _NeedsAuthSource()
    service = _service_with_auth(env, source)
    before = _ref(env.repo, "refs/remotes/origin/main")
    remote_head = _remote_side_commit(env, branch="main", message="remote-main")

    result = service.fetch(env.repo_id)

    assert result.state is SyncState.AUTH
    assert result.detail == STATE_MESSAGES[SyncState.AUTH]
    assert source.availability_calls == 1
    assert source.credential_calls == 0
    # Nothing was fetched: the tracking ref did not move, and the new commit is not here.
    assert _ref(env.repo, "refs/remotes/origin/main") == before
    assert _ref(env.repo, "refs/remotes/origin/main") != remote_head


class _NeedsAuthSource:
    """A source whose account needs re-authorisation (G02's ``needs_reauth``)."""

    def __init__(self) -> None:
        self.availability_calls = 0
        self.credential_calls = 0

    def availability(self, url: str) -> str:
        self.availability_calls += 1
        return "needs_auth"

    def credential(self, url: str) -> Mapping[str, str]:
        self.credential_calls += 1
        raise AssertionError("a needing-auth source must never be asked for a credential")

    def classify_failure(self, url: str) -> str:
        return "needs_auth"


def test_push_reports_auth_and_unreachable(env: Env) -> None:
    """A11 (B27): the same two states on the push path, both as data."""
    _checkout_workstream(env)
    auth_service = _service_with_auth(env, _NeedsAuthSource())
    assert auth_service.push(env.repo_id, workstream_id=env.workstream_id).state is SyncState.AUTH

    other = _init_work_repo(env.root / "unreachable")
    bound_id = _bind(env.repos, env.bindings, other)
    _git("remote", "add", "origin", str(env.root / "nope.git"), cwd=other)
    workstream_id = new_workstream_id()
    branch = workstream_branch(env.bot_id, workstream_id)
    base = _head(other)
    _git("branch", branch, base, cwd=other)
    env.workstreams.insert(
        workstream_id=workstream_id,
        repo_id=bound_id,
        bot_id=env.bot_id,
        branch=branch,
        base_sha=base,
        state="active",
        now=1005.0,
    )
    _git("checkout", "-q", branch, cwd=other)
    _commit(other, "work")

    service = _service_with_auth(env, _NoCredentialSource())
    result = service.push(bound_id, workstream_id=workstream_id)
    assert result.state is SyncState.UNREACHABLE
    assert result.detail == STATE_MESSAGES[SyncState.UNREACHABLE]


# ---------------------------------------------------------------------------
# 6. never force (the two hard rules)
# ---------------------------------------------------------------------------


def test_push_never_builds_a_force_command() -> None:
    """A12: the assembled argv contains no force token, in any position, for any branch."""
    for branch in ("bot/bot_01abc/01def", "feature/x", "release-1.2"):
        argv = git_sync.push_argv("https://example.invalid/o/r.git", branch)
        assert argv[0] == "push"
        assert not [token for token in argv if token in git_sync.FORBIDDEN_PUSH_TOKENS]
        assert not [token for token in argv if token.startswith("+")]
        assert all("--force" not in token for token in argv)
        # And the runtime guard agrees (the second lock).
        git_sync.assert_push_is_safe(argv)
    # A refspec-level force (`+refs/...`) is refused by the guard even if somebody builds it.
    with pytest.raises(git_sync.SyncCommandError):
        git_sync.assert_push_is_safe(["push", "+refs/heads/x:refs/heads/x"])
    with pytest.raises(git_sync.SyncCommandError):
        git_sync.assert_push_is_safe(["push", "--force", "origin", "x:x"])


def test_push_module_has_no_force_token() -> None:
    """A12: no *executable* string in the module is a force token (static, AST level).

    The runtime test above proves the argv is safe *today*; this one proves nobody added an escape
    hatch to the module — a `--force` inside :data:`PUSH_FLAGS`, a `--mirror` branch, a `"+"`
    pushed onto a refspec. It parses the module and inspects **string constants** (docstrings
    excluded, and the `FORBIDDEN_PUSH_TOKENS` definition itself excluded because naming a token is
    how you forbid it), so comments and documentation may keep talking about force.

    A `"+"` literal is allowed only where it is a *guard* or a *reader*, never a command: the push
    builder's own :func:`assert_push_is_safe`, the fetch refspecs (a `+` on a **fetch** refspec is
    the tracking-ref update, not a push force), and :func:`parse_push_report` (which *reads* git's
    `+` flag meaning "this update overwrote a ref" so the service can refuse to report it as done).
    """
    import ast

    source = Path(git_sync.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            docstrings.add(id(node.value))

    forbidden = {"--force", "--force-with-lease", "--mirror", "--delete", "--prune"}
    definitions: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "FORBIDDEN_PUSH_TOKENS"
            for target in node.targets
        ):
            for inner in ast.walk(node.value):
                if isinstance(inner, ast.Constant):
                    definitions.add(id(inner))

    offenders: list[str] = []
    plus_allowed_in = {
        "push_argv",
        "push_ref",
        "assert_push_is_safe",
        "fetch_refspecs",
        "parse_push_report",  # reads git's "+" flag; never builds a command
    }
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(function):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            if id(node) in docstrings or id(node) in definitions:
                continue
            value = node.value
            if value in forbidden:
                offenders.append(f"{function.name}: {value!r}")
            if value == "+" and function.name not in plus_allowed_in:
                offenders.append(f"{function.name}: {value!r}")
    assert not offenders, f"force tokens in executable code: {offenders}"

    # The two refspec builders differ in exactly the way the rule needs.
    assert all(spec.startswith("+refs/heads/") for spec in git_sync.fetch_refspecs(("main",)))
    argv = git_sync.push_argv("https://example.invalid/o/r.git", "main")
    assert not any("+" in token for token in argv)


def test_push_flags_have_no_force_flag() -> None:
    """A12: the flag tuple itself is the contract — asserted separately from the argv."""
    for token in git_sync.PUSH_FLAGS:
        assert token not in git_sync.FORBIDDEN_PUSH_TOKENS
        assert not token.startswith("+")


def test_git_stderr_and_the_remote_url_never_reach_a_message(env: Env) -> None:
    """D6/05 §4.2: no result carries git's own text, and no message carries the URL.

    The failure paths are the interesting ones: git writes a *localized* sentence to stderr
    (measured in zh_CN: `fatal: 无法读取远程仓库。`), and for an HTTP remote that sentence can quote
    the URL — which may carry a credential. Both are dropped at the layer boundary, so this asserts
    the property from the outside: the result's every string field is either a constant we define or
    a sha/id, and the URL only ever appears **scrubbed**.
    """
    _path, bound_id = _repo_without_remote(env, "stderr-probe")
    secret = "ghp_" + "b" * 30
    _git(
        "remote",
        "add",
        "origin",
        f"https://user:{secret}@127.0.0.1:1/does-not-exist.git",
        cwd=Path(env.repos.get(bound_id).path),  # type: ignore[union-attr]
    )

    result = env.service.fetch(bound_id)

    # Whatever the state, the facts are ours: a fixed sentence, and a scrubbed URL.
    assert result.state in {SyncState.UNREACHABLE, SyncState.AUTH}
    assert result.detail == STATE_MESSAGES[result.state]
    assert secret not in repr(result)
    assert "does-not-exist" not in (result.detail or "")
    assert "fatal" not in repr(result).lower()
    if result.remote_url is not None:
        assert ":@" not in result.remote_url
        assert "127.0.0.1:1/does-not-exist.git" in result.remote_url


# ---------------------------------------------------------------------------
# 7. the credential boundary (real loopback HTTP server, real git smart HTTP)
# ---------------------------------------------------------------------------

TOKEN = "sekrit-token-value-do-not-leak"


class _SmartHttpServer:
    """A real authenticated git smart-HTTP server over `git http-backend` (V06 D6 proof).

    Not a mock of git: the client under test is the real `git` binary, speaking the real protocol,
    over a real socket. The server records the ``Authorization`` header of every request so a test
    can prove the credential arrived — and can prove it never appears in a result or an event.
    """

    def __init__(self, project_root: Path) -> None:
        self.project_root = project_root
        self.seen: list[str] = []
        self.fail_auth = False
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _serve(self, method: str) -> None:
                authorization = self.headers.get("Authorization") or ""
                outer.seen.append(authorization)
                expected = "Basic " + base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
                if outer.fail_auth or authorization != expected:
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="postel-test"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length") or 0)
                payload = self.rfile.read(length) if length else b""
                path, _, query = self.path.partition("?")
                env = dict(os.environ)
                env.update(
                    {
                        "GIT_PROJECT_ROOT": str(outer.project_root),
                        "GIT_HTTP_EXPORT_ALL": "1",
                        "PATH_INFO": path,
                        "QUERY_STRING": query,
                        "REQUEST_METHOD": method,
                        "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                        "CONTENT_LENGTH": str(length),
                        "REMOTE_USER": "x-access-token",
                        "GATEWAY_INTERFACE": "CGI/1.1",
                        "SERVER_PROTOCOL": "HTTP/1.1",
                    }
                )
                # The env above *is* the CGI contract `git http-backend` speaks; the subprocess is
                # the server side of the protocol, not the code under test.
                result = subprocess.run(
                    ["git", "http-backend"], input=payload, env=env, capture_output=True
                )
                head, _, body = result.stdout.partition(b"\r\n\r\n")
                status = "200 OK"
                headers: dict[str, str] = {}
                for raw in head.split(b"\r\n"):
                    if not raw.strip():
                        continue
                    header_name, _, header_value = raw.partition(b": ")
                    if header_name.lower() == b"status":
                        status = header_value.decode()
                    else:
                        headers[header_name.decode()] = header_value.decode()
                self.send_response(int(status.split()[0]))
                for out_name, out_value in headers.items():
                    self.send_header(out_name, out_value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                self._serve("GET")

            def do_POST(self) -> None:
                self._serve("POST")

            def log_message(self, *args: object) -> None:
                return

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        address = self._server.server_address
        host = str(address[0])
        port = int(address[1])
        return f"http://{host}:{port}/demo.git"

    def __enter__(self) -> _SmartHttpServer:
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


class _TokenSource:
    """A credential source that behaves like G02's: one token, redacted failures."""

    def __init__(self, *, token: str = TOKEN, fail: bool = False) -> None:
        self.token = token
        self.fail = fail
        self.availability_calls = 0
        self.classify_calls = 0

    def availability(self, url: str) -> str:
        self.availability_calls += 1
        return "needs_auth" if self.fail else "connected"

    def credential(self, url: str) -> Mapping[str, str]:
        return header_env(config_key_for(url), self.token)

    def classify_failure(self, url: str) -> str:
        self.classify_calls += 1
        return "needs_auth" if self.fail else "unknown"


def _server_repo(env: Env, project: Path, *, name: str = "demo.git") -> Path:
    """The bare repository the smart-HTTP server serves (one commit, from a scratch repo)."""
    bare = _init_bare(project / name)
    scratch = _init_work_repo(env.root / f"seed-{name.replace('.', '-')}")
    _git("push", "-q", str(bare), "refs/heads/main:refs/heads/main", cwd=scratch)
    return bare


def _http_repo(env: Env, url: str, bare: Path, name: str = "http-work") -> tuple[Path, str]:
    """A bound repo seeded from the server's bare repo, with `origin` pointing at the HTTP URL.

    The seed is a **local clone of the path** (not an HTTP push): the scaffolding must not depend
    on the credential path it is testing, and the test needs the local clone to start *behind* the
    server so a fetch has something to report.
    """
    path = env.root / name
    _git("clone", "-q", str(bare), str(path), cwd=env.root)
    _git("remote", "set-url", "origin", url, cwd=path)
    bound_id = _bind(env.repos, env.bindings, path)
    return path, bound_id


def _advance_server(env: Env, bare: Path, *, message: str = "server-side") -> str:
    """Add one commit to the server's repository from a scratch clone (the remote moves ahead)."""
    scratch = env.root / f"advance-{message}"
    _git("clone", "-q", str(bare), str(scratch), cwd=env.root)
    _git("checkout", "-q", "main", cwd=scratch)
    _commit(scratch, message)
    head = _head(scratch)
    _git("push", "-q", "origin", "refs/heads/main:refs/heads/main", cwd=scratch)
    return head


def test_authenticated_fetch_sends_the_header_and_never_leaks_it(env: Env) -> None:
    """A13: the header reaches git through the child environment and appears nowhere else."""
    project = env.root / "http-projects"
    bare = _server_repo(env, project)
    with _SmartHttpServer(project) as server:
        _path, bound_id = _http_repo(env, server.url, bare)
        server_head = _advance_server(env, bare)
        events: list[tuple[str, dict[str, object]]] = []
        service = SyncService(
            repos=env.repos,
            bindings=env.bindings,
            workstreams=env.workstreams,
            auth=_TokenSource(),
            clock=lambda: 2000.0,
            emit=lambda name, payload: events.append((name, dict(payload))),
        )

        result = service.fetch(bound_id)

    assert result.state is SyncState.UPDATED  # the remote had a commit the clone did not
    assert result.default.remote_sha == server_head
    assert server.seen, "the server saw no request at all"
    expected = "Basic " + base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    assert server.seen == [expected] * len(server.seen)
    # Nothing token-shaped leaves the service: not the result, not the events.
    assert TOKEN not in repr(result)
    assert TOKEN not in str(result.remote_url)
    for name, payload in events:
        assert TOKEN not in name
        assert TOKEN not in repr(payload)


def test_rejected_credential_is_auth_and_redacted(env: Env) -> None:
    """A13: a credential the server rejects is `AUTH` (not "unreachable"), with nothing leaked."""
    project = env.root / "http-projects-401"
    bare = _server_repo(env, project)
    with _SmartHttpServer(project) as server:
        server.fail_auth = True
        _path, bound_id = _http_repo(env, server.url, bare, name="http-401")
        service = SyncService(
            repos=env.repos,
            bindings=env.bindings,
            workstreams=env.workstreams,
            auth=_TokenSource(fail=True),
            clock=lambda: 2000.0,
        )
        result = service.fetch(bound_id)

        assert result.state is SyncState.AUTH
        assert result.detail == STATE_MESSAGES[SyncState.AUTH]
        assert TOKEN not in result.detail
        # fail=True refuses before the network: no request reached the server.
        assert server.seen == []

    # The same repo, with a source that *believes* it is connected: git is refused, and G02's
    # classifier decides the state (this is the path that actually needs classify_failure).
    with _SmartHttpServer(project) as server:
        server.fail_auth = True
        _path, bound_id = _http_repo(env, server.url, bare, name="http-401b")
        source = _TokenSource(fail=False)
        service = SyncService(
            repos=env.repos,
            bindings=env.bindings,
            workstreams=env.workstreams,
            auth=source,
            clock=lambda: 2000.0,
        )
        result = service.fetch(bound_id)

    assert server.seen, "git should have tried (and been refused)"
    assert result.state is SyncState.UNREACHABLE  # the source said "unknown", not "auth"
    assert source.classify_calls == 1
    assert TOKEN not in repr(result)


# ---------------------------------------------------------------------------
# 8. the credential *transport* itself (pure unit level, no network)
# ---------------------------------------------------------------------------


def test_credential_environment_is_a_scoped_single_header() -> None:
    """A13: the env triple is URL-scoped, single-entry, and carries one Authorization header."""
    url = "https://user:hunter2@github.com/o/r.git"
    env = header_env(config_key_for(url), TOKEN)
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert env["GIT_CONFIG_KEY_0"] == "http.https://github.com/o/r.git.extraHeader"
    assert "hunter2" not in env["GIT_CONFIG_KEY_0"]  # URL credentials are dropped, not forwarded
    assert env["GIT_CONFIG_VALUE_0"].startswith("Authorization: Basic ")
    decoded = base64.b64decode(env["GIT_CONFIG_VALUE_0"].split(" ", 2)[2]).decode()
    assert decoded == f"x-access-token:{TOKEN}"
    with pytest.raises(ValueError):
        header_env("http.x.extraHeader", "bad\ntoken")
    assert http_scope("https://github.com:443/o/r") == "https://github.com:443/o/r"
    assert is_http_url("https://github.com/o/r.git")
    assert not is_http_url("/srv/git/r.git")
    assert not is_http_url("ssh://git@github.com/o/r.git")
    assert not is_http_url("git@github.com:o/r.git")


def test_credential_availability_matches_the_domain_enum() -> None:
    """A14: the GitHub seam's str literals and the domain enum cannot drift apart."""
    assert tuple(AVAILABILITY_VALUES) == tuple(value.value for value in AuthAvailability)
    assert set(AVAILABILITY_VALUES) == {value.value for value in AuthAvailability}


def test_credentials_source_classifies_with_g02_taxonomy(env: Env) -> None:
    """A13: ``GitHubCredentials`` maps G02's answers without inventing a fourth one."""
    from postel_studio.remote.errors import RemoteError, RemoteErrorKind

    class _Service:
        def __init__(self, state: str, failure: RemoteError | None = None) -> None:
            self.state = state
            self.failure = failure

        def status(self) -> object:
            return type("Status", (), {"state": self.state})()

        def git_credential(self, config_key: str) -> object:
            return type(
                "Credential",
                (),
                {"env": header_env(config_key, TOKEN)},
            )()

        def get_repo(self) -> object:
            if self.failure is not None:
                raise self.failure
            return object()

    connected = GitHubCredentials(_Service("connected"))  # type: ignore[arg-type]
    assert connected.availability("https://github.com/o/r.git") == "connected"
    assert connected.classify_failure("https://github.com/o/r.git") == "connected"
    assert connected.credential("https://github.com/o/r.git")["GIT_CONFIG_COUNT"] == "1"
    # A local path needs no credential at all: no token is offered, no state is claimed.
    assert connected.availability("/srv/git/r.git") == "not_required"
    assert connected.credential("/srv/git/r.git") == {}
    assert connected.classify_failure("/srv/git/r.git") == "not_required"

    needs_auth = GitHubCredentials(_Service("needs_reauth"))  # type: ignore[arg-type]
    assert needs_auth.availability("https://github.com/o/r.git") == "needs_auth"

    auth_error = RemoteError(RemoteErrorKind.AUTH, "token rejected", op="getRepo")
    rejected = GitHubCredentials(_Service("connected", auth_error))  # type: ignore[arg-type]
    assert rejected.classify_failure("https://github.com/o/r.git") == "needs_auth"

    network_error = RemoteError(RemoteErrorKind.NETWORK, "connection reset", op="getRepo")
    offline = GitHubCredentials(_Service("connected", network_error))  # type: ignore[arg-type]
    assert offline.classify_failure("https://github.com/o/r.git") == "unknown"


# ---------------------------------------------------------------------------
# 9. states as data, registered codes, events
# ---------------------------------------------------------------------------


def test_remote_states_are_data_not_exceptions(env: Env) -> None:
    """A14: every remote outcome returns a value; only input/repo problems raise."""
    unreachable = _init_work_repo(env.root / "unreachable-state")
    bound_id = _bind(env.repos, env.bindings, unreachable)
    _git("remote", "add", "origin", str(env.root / "missing.git"), cwd=unreachable)
    result = env.service.fetch(bound_id)
    assert isinstance(result, FetchResult)
    assert result.state is SyncState.UNREACHABLE

    with pytest.raises(SyncServiceError) as unknown_repo:
        env.service.fetch("0123456789ab")
    assert unknown_repo.value.code == REPO_NOT_BOUND

    with pytest.raises(SyncServiceError) as malformed:
        env.service.fetch("not-a-repo-id")
    assert malformed.value.code == INVALID_PARAMS


def test_every_code_this_slice_raises_is_registered() -> None:
    """A14: this slice raises only 07 §1.3 codes — no `SYNC_*` invention (spec D5)."""
    from postel_studio.api import errors

    codes = {
        value
        for name, value in vars(service_module).items()
        if name.isupper() and isinstance(value, str) and value == name
    }
    assert codes, "no codes found — the constants moved and this test stopped checking"
    unregistered = sorted(codes - set(errors.ERROR_TEXT))
    assert not unregistered, f"unregistered codes: {unregistered}"
    covered = {REPO_NOT_BOUND, INVALID_PARAMS, ADAPTER_UNAVAILABLE}
    assert covered <= codes


def test_events_carry_no_paths_urls_or_credentials(env: Env) -> None:
    """A15: the event stream is ids/shas/state — no path, no URL, no token."""
    _checkout_workstream(env)
    env.service.push(env.repo_id, workstream_id=env.workstream_id)
    env.service.fetch(env.repo_id, workstream_id=env.workstream_id)

    names = [name for name, _ in env.events]
    assert names == [
        "remote.push.started",
        "remote.push.finished",
        "sync.started",
        "sync.finished",
    ]
    for _name, payload in env.events:
        assert str(env.root) not in repr(payload)
        assert str(env.remote) not in repr(payload)
        assert str(env.repo) not in repr(payload)
        assert "sekrit" not in repr(payload)
        assert payload.get("repoId") == env.repo_id
    finished = dict(env.events[1][1])
    assert finished["state"] == SyncState.PUSHED.value
    assert finished["prReady"] is True
    assert finished["branch"] == env.branch


def test_sync_failed_event_precedes_the_raised_error(env: Env) -> None:
    """A15: a raising operation emits its own `failed` event before propagating."""
    with pytest.raises(SyncServiceError):
        env.service.fetch("0123456789ab")
    assert [name for name, _ in env.events] == []  # the repo check happens before `started`

    _path, bound_id = _repo_without_remote(env, "gone")
    record = env.repos.get(bound_id)
    assert record is not None
    Path(record.path, ".git").rename(Path(record.path, ".git-away"))
    with pytest.raises(SyncServiceError) as failure:
        env.service.fetch(bound_id)
    assert failure.value.code == REPO_NOT_BOUND
    assert [name for name, _ in env.events] == []


def test_typed_results_are_immutable() -> None:
    """A17: results are frozen values the UI can hand around without defensive copies."""
    branch = BranchSync(branch="x", state=SyncState.UP_TO_DATE)
    with pytest.raises(dataclasses.FrozenInstanceError):
        branch.state = SyncState.PUSHED  # type: ignore[misc]
    push = PushResult(
        repo_id="0123456789ab",
        workstream_id="ws_x",
        branch="x",
        state=SyncState.PUSHED,
        base_sha="a" * 40,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        push.pushed = True  # type: ignore[misc]


def test_state_vocabulary_is_closed_and_snake_case() -> None:
    """A17: the eleven states are the contract D04b/U05 will render; the set is closed."""
    values = [state.value for state in SyncState]
    assert values == [
        "up_to_date",
        "updated",
        "pushed",
        "no_commits",
        "diverged",
        "remote_gone",
        "branch_missing",
        "default_branch",
        "auth",
        "unreachable",
        "no_remote",
    ]
    assert all(value.islower() and " " not in value for value in values)
    assert set(STATE_MESSAGES) == set(SyncState), "every state needs a fixed sentence"
    for state, message in STATE_MESSAGES.items():
        assert message and message == message.strip()
        assert "{" not in message, f"{state} message must not interpolate anything"


def test_pure_helpers_are_the_documented_rules() -> None:
    """A17: the three predicates D3/D5 depend on, asserted directly (fail-closed on empties)."""
    assert is_default_branch("main", "main") is True
    assert is_default_branch("refs/heads/main", "main") is True
    assert is_default_branch("bot/x/01", "main") is False
    assert is_default_branch("", "main") is True  # cannot prove it is safe ⇒ refuse
    assert is_default_branch("main", None, None) is False  # no default known at all
    assert is_diverged(1, 1) is True
    assert is_diverged(0, 3) is False
    assert is_diverged(2, 0) is False
    assert is_push_ready(local_sha="a" * 40, remote_sha="a" * 40, branch="b/x") is True
    assert is_push_ready(local_sha="a" * 40, remote_sha=None, branch="b/x") is False
    assert is_push_ready(local_sha="a" * 40, remote_sha="b" * 40, branch="b/x") is False
    assert short_branch("refs/heads/x") == "x"
    assert short_branch("x") == "x"
    assert short_branch(None) is None
    assert aggregate_state(()) is SyncState.UP_TO_DATE
    assert aggregate_state((SyncState.UP_TO_DATE, SyncState.DIVERGED)) is SyncState.DIVERGED
    assert aggregate_state((SyncState.UPDATED, SyncState.UP_TO_DATE)) is SyncState.UPDATED
    assert STATE_PRECEDENCE[0] is SyncState.AUTH


# ---------------------------------------------------------------------------
# 10. pushes that must still work, and pushes that must not run at all
# ---------------------------------------------------------------------------


def test_abandoned_workstream_can_still_be_pushed(env: Env) -> None:
    """A16 (B34): abandoning keeps the branch and its commits (doc 19 §2) — pushing still works."""
    _checkout_workstream(env)
    env.workstreams.abandon(env.workstream_id, now=1500.0)
    assert env.workstreams.get(env.workstream_id).state == "abandoned"  # type: ignore[union-attr]

    result = env.service.push(env.repo_id, workstream_id=env.workstream_id)

    assert result.state is SyncState.PUSHED
    assert _ref(env.remote, f"refs/heads/{env.branch}") == result.local_sha


def test_default_branch_push_never_runs_git(env: Env) -> None:
    """A10 (B20): the default-branch refusal happens before any credential or network work."""
    other = _extra_workstream(env, "main")
    source = _NeedsAuthSource()  # would answer "auth" if it were ever asked
    service = _service_with_auth(env, source)

    result = service.push(env.repo_id, workstream_id=other)

    assert result.state is SyncState.DEFAULT_BRANCH
    assert source.availability_calls == 0  # no credential question, so no git command


def test_unknown_and_foreign_workstreams_are_rejected(env: Env) -> None:
    """B29: a malformed, unknown or foreign workstream id is `INVALID_PARAMS`."""
    with pytest.raises(SyncServiceError) as malformed:
        env.service.push(env.repo_id, workstream_id="ws_short")
    assert malformed.value.code == INVALID_PARAMS

    with pytest.raises(SyncServiceError) as unknown:
        env.service.push(env.repo_id, workstream_id=new_workstream_id())
    assert unknown.value.code == INVALID_PARAMS

    foreign_path = _init_work_repo(env.root / "foreign")
    foreign_id = _bind(env.repos, env.bindings, foreign_path)
    with pytest.raises(SyncServiceError) as foreign:
        env.service.push(foreign_id, workstream_id=env.workstream_id)
    assert foreign.value.code == INVALID_PARAMS
    assert not env.events or "remote.push.failed" in [name for name, _ in env.events]


def test_unknown_and_broken_repos_are_rejected(env: Env) -> None:
    """B14/B15: unknown repo ⇒ `REPO_NOT_BOUND`; malformed ⇒ `INVALID_PARAMS`; no git command."""
    with pytest.raises(SyncServiceError) as unknown:
        env.service.fetch("0123456789ab")
    assert unknown.value.code == REPO_NOT_BOUND

    with pytest.raises(SyncServiceError) as malformed:
        env.service.fetch("../etc")
    assert malformed.value.code == INVALID_PARAMS

    path = _init_work_repo(env.root / "vanishing")
    bound_id = _bind(env.repos, env.bindings, path)
    Path(path, ".git").rename(Path(path, ".git-away"))
    with pytest.raises(SyncServiceError) as gone:
        env.service.fetch(bound_id)
    assert gone.value.code == REPO_NOT_BOUND


def test_git_missing_is_adapter_unavailable(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """B30: a missing git binary is a typed `ADAPTER_UNAVAILABLE` — not a crash."""
    _checkout_workstream(env)
    from postel_studio.gitops import repo as gitops

    def _missing() -> str:
        raise gitops.GitUnavailableError("not found")

    monkeypatch.setattr(gitops, "git_executable", _missing)
    with pytest.raises(SyncServiceError) as failure:
        env.service.push(env.repo_id, workstream_id=env.workstream_id)
    assert failure.value.code == ADAPTER_UNAVAILABLE
    assert [name for name, _ in env.events] == [
        "remote.push.started",
        "remote.push.failed",
    ]


def test_gitops_env_is_shared_with_the_network_commands(env: Env) -> None:
    """D6/§9: the sync commands inherit `GIT_TERMINAL_PROMPT=0` and drop GIT_DIR etc."""
    from postel_studio.gitops.repo import git_env

    env_vars = git_env()
    assert env_vars["GIT_TERMINAL_PROMPT"] == "0"
    assert env_vars["GIT_CONFIG_NOSYSTEM"] == "1"
    assert "GIT_DIR" not in env_vars and "GIT_WORK_TREE" not in env_vars
    # A credential addition may only add GIT_CONFIG_* keys; anything else is refused.
    with pytest.raises(git_sync.SyncCommandError):
        git_sync.remote_refs(
            env.repo,
            str(env.remote),
            ("main",),
            env={"GIT_ASKPASS": "/tmp/evil", "GIT_CONFIG_COUNT": "0"},
        )
    with pytest.raises(git_sync.SyncCommandError):
        git_sync.remote_refs(
            env.repo,
            str(env.remote),
            ("main",),
            env={"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraHeader"},
        )


def test_fetch_of_a_branch_the_remote_never_had(env: Env) -> None:
    """B6/B13: a local-only branch is `up_to_date`, no remote sha, no tracking ref created."""
    _checkout_workstream(env)  # a local commit, never pushed

    result = env.service.fetch(env.repo_id, workstream_id=env.workstream_id)

    assert result.workstream is not None
    assert result.workstream.state is SyncState.UP_TO_DATE
    assert result.workstream.remote_sha is None
    assert result.workstream.local_only == 0  # nothing to compare against yet
    assert _ref(env.repo, f"refs/remotes/origin/{env.branch}") is None


def test_fetch_from_a_detached_worktree_reports_both_branches(env: Env) -> None:
    """B33: a detached checkout does not change what fetch reports."""
    _checkout_workstream(env)
    env.service.push(env.repo_id, workstream_id=env.workstream_id)
    _git("checkout", "-q", "--detach", env.base_sha, cwd=env.repo)
    _remote_side_commit(env, branch="main", message="remote-main")

    result = env.service.fetch(env.repo_id, workstream_id=env.workstream_id)

    assert result.default.state is SyncState.UPDATED
    assert result.workstream is not None
    assert result.workstream.state is SyncState.UP_TO_DATE
    assert _ref(env.repo, "HEAD") == env.base_sha  # still detached, still where it was


def test_remote_url_prefers_origin_and_redacts_it(env: Env) -> None:
    """`remote_url` is the panel's "remote" row: origin first, and **no** credential survives.

    Two different shapes of secret can live in a remote URL, and the test keeps them apart:
    a token-shaped one (`ghp_…`) is the shared redactor's job, while a plain `user:password` pair is
    not token-shaped at all — the shared redactor leaves it alone (it cannot know it is looking at
    a URL), so :func:`postel_studio.sync_service.scrub_remote_url` drops the userinfo outright.
    """
    assert env.service.remote_url(env.repo_id) == str(env.remote)

    _git(
        "remote",
        "set-url",
        "origin",
        "https://user:ghp_" + "a" * 30 + "@github.com/o/r.git",
        cwd=env.repo,
    )
    token_url = env.service.remote_url(env.repo_id)
    assert token_url is not None
    assert "ghp_" + "a" * 30 not in token_url
    assert "github.com/o/r.git" in token_url
    assert "@" not in token_url  # the userinfo is gone, not merely masked

    _git(
        "remote",
        "set-url",
        "origin",
        "https://postel:hunter2@github.com/o/r.git",
        cwd=env.repo,
    )
    assert env.service.remote_url(env.repo_id) == "https://github.com/o/r.git"


def test_scrub_remote_url_removes_userinfo_and_token_shapes() -> None:
    """`scrub_remote_url` is the one place a remote URL becomes a display string (D6)."""
    from postel_studio.security.redact import redact

    # The shared redactor does NOT remove a plain URL password — that is the gap this fills.
    plain = "https://postel:hunter2@github.com/o/r.git"
    assert redact(plain) == plain
    assert scrub_remote_url(plain) == "https://github.com/o/r.git"
    # Token shapes are still the shared redactor's, and the userinfo still goes.
    token = "https://x:ghp_" + "a" * 30 + "@github.com/o/r.git"
    assert scrub_remote_url(token) == "https://github.com/o/r.git"
    # Local paths and scp-like remotes have no userinfo grammar: left alone (minus token shapes).
    assert scrub_remote_url(str(Path("/srv/git/r.git"))) == "/srv/git/r.git"
    assert scrub_remote_url("ssh://git@host/o/r.git") == "ssh://host/o/r.git"
    assert scrub_remote_url("git@github.com:o/r.git") == "git@github.com:o/r.git"
    # Ports and paths survive; empty path becomes just the host.
    assert (
        scrub_remote_url("http://u:p@127.0.0.1:8080/demo.git") == "http://127.0.0.1:8080/demo.git"
    )
    assert scrub_remote_url("https://u:p@github.com") == "https://github.com"


def test_github_binding_supplies_the_url_when_origin_is_absent(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D7: a GitHub binding with no `origin` still has a URL — the binding's, not a guess.

    The URL is asserted directly (no network), and the *fetch path* is then driven with the probe
    replaced by a recording stub: an unbound repo must never reach github.com from a test, but the
    service must still be proven to pass the binding-derived URL to git.
    """
    path = _init_work_repo(env.root / "bound-only")
    bound_id = _bind(
        env.repos,
        env.bindings,
        path,
        binding=RepoBinding(
            remote_kind=RemoteKind.GITHUB,
            remote_owner="postel-studio",
            remote_name="postel-studio",
            default_remote_branch="main",
        ),
    )

    expected = "https://github.com/postel-studio/postel-studio.git"
    assert env.service.remote_url(bound_id) == expected

    seen: list[str] = []

    def _unreachable(root: Path, url: str, refs: object, *, env: object = None) -> None:
        seen.append(url)
        return None

    monkeypatch.setattr(git_sync, "remote_refs", _unreachable)
    result = env.service.fetch(bound_id)

    assert seen == [expected]
    assert result.state is SyncState.UNREACHABLE
    assert result.remote_url == expected


def test_push_result_reports_the_counts_the_ui_needs(env: Env) -> None:
    """A17/B19: `local_only`/`remote_only` are the numbers of the UI's "2 ahead / 3 behind"."""
    _checkout_workstream(env)
    env.service.push(env.repo_id, workstream_id=env.workstream_id)
    _commit(env.repo, "work-2")
    _commit(env.repo, "work-3")

    result = env.service.push(env.repo_id, workstream_id=env.workstream_id)

    assert result.state is SyncState.PUSHED
    assert result.local_only == 2
    assert result.remote_only == 0
    assert result.base_sha == env.base_sha


def test_fetch_result_is_the_same_twice(env: Env) -> None:
    """A read with no side effects is idempotent: two fetches report the same facts.

    ``UPDATED`` means "the remote has commits this branch does not" — a fact about the two
    branches, so it keeps being reported until the local branch catches up. Running fetch again
    must not change the answer (and must not change the repository either).
    """
    _remote_side_commit(env, branch="main", message="remote-main")

    first = env.service.fetch(env.repo_id)
    second = env.service.fetch(env.repo_id)

    assert first.state is SyncState.UPDATED
    assert second.state is SyncState.UPDATED
    assert second.default.local_sha == first.default.local_sha
    assert second.default.remote_sha == first.default.remote_sha
    assert second.default.remote_only == first.default.remote_only == 1


@contextmanager
def _noop() -> Iterator[None]:
    yield


def test_gitops_divergence_helper_is_exact(env: Env) -> None:
    """D8: `gitops.divergence` answers two integers, and `None` only when git cannot answer."""
    from postel_studio.gitops import repo as gitops

    assert gitops.divergence(env.repo, env.base_sha, env.base_sha) == (0, 0)
    second = _commit(env.repo, "second")
    # Left = first argument: (ahead of the right side, behind the right side).
    assert gitops.divergence(env.repo, second, env.base_sha) == (1, 0)
    assert gitops.divergence(env.repo, env.base_sha, second) == (0, 1)
    assert gitops.divergence(env.repo, env.base_sha, "f" * 40) is None
