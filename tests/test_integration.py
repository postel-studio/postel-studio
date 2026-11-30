"""V05 · maintainer integration: real git, real commits, real SQLite, real V02/V03/V04 seams.

Real behaviour first (CONTRIBUTING "真实行为优先"): every repository is created by the real ``git``
executable, commits are real commits, the state DB is a real SQLite file under an isolated
``POSTEL_HOME``, the worker's checkout comes from **V02's real provider** (``git worktree add``),
the workstream from **V03's real service**, and the submission from **V04's real service**. Nothing
under test is mocked; the only injected stand-ins are the *store wrapper* (to force the post-write
failure of B18) and the *release seam* (to force B19) — both are the service's declared seams, not
its code.

Test names are anchored by the V05 spec (§4 boundary matrix, §5 acceptance map); the three reverse
injections in ``tests/test_reverse_checks.py`` point at three of them by name:

- ``test_protected_path_refuses_with_the_matched_paths`` — nothing else re-checks the final diff;
- ``test_store_failure_after_the_ref_update_rolls_main_back`` — the unwind is what keeps `main`
  byte-identical when the state transaction refuses;
- ``test_concurrent_integration_loses_the_compare_and_swap`` — the expected-old value in
  ``update-ref`` is the whole concurrency story.
"""

from __future__ import annotations

import dataclasses
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from postel_studio import integration_service as service_module
from postel_studio.api import errors
from postel_studio.domain import integration as domain_integration
from postel_studio.domain.integration import (
    INTEGRATION_BLOCKED,
    INTEGRATION_BLOCKER_CODES,
    INTEGRATION_GATES,
    SHARED_POLICY_BLOCKERS,
    IntegrationRecord,
    IntegrationStateError,
    next_step_for,
)
from postel_studio.domain.models import Repo, repo_id
from postel_studio.domain.repos import RepoBinding, ReviewPolicy
from postel_studio.domain.submissions import (
    ACCEPTED,
    CHANGES_REQUESTED,
    OPEN,
    POLICY_BLOCKER_CODES,
    SubmissionRecord,
)
from postel_studio.gitops import branch_advance
from postel_studio.gitops.worktree_provider import ReleaseResult, WorktreeProvider
from postel_studio.integration_service import (
    IntegrateRequest,
    IntegrationOutcome,
    IntegrationService,
    IntegrationServiceError,
)
from postel_studio.storage import paths
from postel_studio.storage.db import BotStore, RepoStore, open_state_db
from postel_studio.storage.integration_store import IntegrationStore
from postel_studio.storage.repo_bindings import RepoBindingStore
from postel_studio.storage.submission_store import SubmissionStore
from postel_studio.storage.workstream_store import WorkstreamStore
from postel_studio.storage.worktree_store import WorktreeStore
from postel_studio.submission_service import SubmissionService, SubmitRequest
from postel_studio.workstream_service import AllocationRequest, WorkstreamService

WORKER_ACTOR = "human:maintainer"
DEFAULT_PROTECTED = (
    ".github/workflows/**",
    ".github/actions/**",
    "LICENSE",
    "LICENSE.*",
    "NOTICE",
    "release/**",
    "scripts/release*",
    "migrations/**",
    "**/*.pem",
    "**/*.key",
    "**/secrets/**",
    ".env*",
)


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


def _init_repo(path: Path) -> Path:
    """A real repository with one commit on ``main``."""
    path.mkdir(parents=True)
    _git("init", "-q", "--initial-branch=main", cwd=path)
    (path / "README.md").write_text("base\n", encoding="utf-8")
    _git("add", "-A", cwd=path)
    _git("commit", "-q", "-m", "base", cwd=path)
    return path


def _commit(cwd: Path, name: str, content: str, message: str) -> str:
    """Write one file, commit it, return the new commit id."""
    target = cwd / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git("add", "-A", cwd=cwd)
    _git("commit", "-q", "-m", message, cwd=cwd)
    return _head(cwd)


def _head(cwd: Path) -> str:
    return _git("rev-parse", "HEAD", cwd=cwd).strip()


def _main_sha(repo: Path) -> str:
    return _git("rev-parse", "refs/heads/main", cwd=repo).strip()


def _status(cwd: Path) -> list[str]:
    return [line for line in _git("status", "--porcelain", cwd=cwd).splitlines() if line.strip()]


def _count(cwd: Path, spec: str) -> int:
    return int(_git("rev-list", "--count", spec, cwd=cwd).strip())


@dataclass
class Reviewer:
    """A deterministic stand-in for the maintainer roster (V04's injected seam)."""

    bot_id: str | None
    deleted: bool = False

    def reviewer_for(self, repo_id: str, worker_bot_id: str) -> tuple[str, bool] | None:
        return None if self.bot_id is None else (self.bot_id, self.deleted)


@dataclass
class FailingStore:
    """V05's store, decorated to refuse the state transaction exactly once (B18).

    A wrapper (not a monkeypatch) because the failure must happen *after* the ref update — the path
    the unwind exists for. Everything else is forwarded to the real store.
    """

    inner: IntegrationStore
    fail_on_commit: bool = True

    def record_attempt(
        self, kind: str, *, key: str, payload: dict[str, object], now: float
    ) -> None:
        self.inner.record_attempt(kind, key=key, payload=payload, now=now)

    def commit_integration(
        self,
        *,
        submission_id: str,
        workstream_id: str,
        integration_sha: str,
        main_before: str,
        main_after: str,
        integrated_by: str,
        payload: dict[str, object],
        now: float,
    ) -> None:
        if not self.fail_on_commit:  # pragma: no cover - the second call is not the scenario
            raise AssertionError("commit_integration must only be refused once in this test")
        self.fail_on_commit = False
        raise IntegrationStateError("WORKTREE_CONFLICT", "the store refused the state move")

    def integration_record(self, submission_id: str) -> IntegrationRecord | None:
        return self.inner.integration_record(submission_id)

    def accepted_decision_actor(self, submission_id: str) -> str | None:
        return self.inner.accepted_decision_actor(submission_id)


@dataclass
class RacingStore:
    """V05's store, decorated to let a *second integration win* at the worst possible moment.

    The race V05 must survive is "main moves after the gates were read but before the update lands".
    A second thread would be flaky; instead the real store's ``record_attempt`` —
    called once, right before the ref update — performs the competing integration here. That is the
    exact interleaving ``update-ref <ref> <new> <old>`` exists for.
    """

    inner: IntegrationStore
    repo: Path
    racer: str
    raced: bool = False

    def record_attempt(
        self, kind: str, *, key: str, payload: dict[str, object], now: float
    ) -> None:
        if kind == "integration.started" and not self.raced:
            self.raced = True
            # Another maintainer's integration lands, completely: ref and checkout.
            branch_advance.advance_branch(
                self.repo, "main", self.racer, expected_old=_main_sha(self.repo)
            )
            branch_advance.reconcile_checkout(self.repo, self.racer)
        self.inner.record_attempt(kind, key=key, payload=payload, now=now)

    def commit_integration(self, **kwargs: object) -> None:
        self.inner.commit_integration(**kwargs)  # type: ignore[arg-type]

    def integration_record(self, submission_id: str) -> IntegrationRecord | None:
        return self.inner.integration_record(submission_id)

    def accepted_decision_actor(self, submission_id: str) -> str | None:
        return self.inner.accepted_decision_actor(submission_id)


@dataclass
class LateDirt:
    """V05's store, decorated to dirty the checkout **after** the dry run (the user keeps typing).

    The dry run happens before the audit row; this wrapper writes the conflicting file while the
    attempt is being recorded, i.e. between the check and the real `read-tree`. V05 must then unwind
    and answer `CHECKOUT_DIRTY` — local work wins, `main` goes back.
    """

    inner: IntegrationStore
    repo: Path
    dirtied: bool = False

    def record_attempt(
        self, kind: str, *, key: str, payload: dict[str, object], now: float
    ) -> None:
        if kind == "integration.started" and not self.dirtied:
            self.dirtied = True
            (self.repo / "feature.txt").write_text("typed while integrating\n", encoding="utf-8")
        self.inner.record_attempt(kind, key=key, payload=payload, now=now)

    def commit_integration(self, **kwargs: object) -> None:
        self.inner.commit_integration(**kwargs)  # type: ignore[arg-type]

    def integration_record(self, submission_id: str) -> IntegrationRecord | None:
        return self.inner.integration_record(submission_id)

    def accepted_decision_actor(self, submission_id: str) -> str | None:
        return self.inner.accepted_decision_actor(submission_id)


@dataclass
class BrokenRelease:
    """V02's release seam that reports failure (B19: bookkeeping must not undo `main`)."""

    calls: int = 0

    def release(self, repo_id: object, bot_id: object) -> ReleaseResult:
        self.calls += 1
        return ReleaseResult(record=None, released=False, dirty=False)


@dataclass
class Env:
    """An isolated world: repo, Bots, workstream, checkout, stores, services, event sink."""

    root: Path
    repo: Path
    repo_id: str
    bot_id: str
    maintainer_id: str
    workstream_id: str
    checkout: Path
    db_path: Path
    repos: RepoStore
    bots: BotStore
    workstreams: WorkstreamStore
    worktrees: WorktreeStore
    provider: WorktreeProvider
    submissions: SubmissionStore
    integrations: IntegrationStore
    bindings: RepoBindingStore
    submission_service: SubmissionService
    workstream_service: WorkstreamService
    service: IntegrationService
    reviewer: Reviewer
    events: list[tuple[str, dict[str, object]]] = field(default_factory=list)

    @property
    def branch(self) -> str:
        record = self.workstreams.get(self.workstream_id)
        assert record is not None
        branch: str = record.branch
        return branch


@pytest.fixture
def env(tmp_path: Path, state_home: Path) -> Iterator[Env]:
    """A repo, two Bots, a real state DB and V02/V03/V04/V05 over them."""
    repo = _init_repo(tmp_path / "repo")
    db_path = paths.state_db_file()
    bound_id = repo_id(str(repo.resolve()))
    bindings = RepoBindingStore(db_path)
    bound, _ = bindings.bind(
        Repo(
            repo_id=bound_id,
            path=str(repo.resolve()),
            origin_url=None,
            default_branch="main",
            added_at=time.time(),
        ),
        binding=RepoBinding(),
        review_policy=ReviewPolicy.AUTO,
        protected_paths=DEFAULT_PROTECTED,
    )
    assert bound.repo_id == bound_id
    bots = BotStore(db_path)
    identity = bots.create("builder", permission="L1")
    maintainer = bots.create("maintainer", permission="L2+")
    workstreams = WorkstreamStore(db_path)
    worktree_store = WorktreeStore(db_path)
    events: list[tuple[str, dict[str, object]]] = []
    provider = WorktreeProvider(
        worktree_store,
        worktrees_root=paths.worktrees_root(),
        clock=lambda: 1000.0,
        emit=lambda name, payload: events.append((name, dict(payload))),
    )
    repos = RepoStore(db_path)
    workstream_service = WorkstreamService(
        workstreams,
        repos,
        worktrees=worktree_store,
        clock=lambda: 2000.0,
        emit=lambda name, payload: events.append((name, dict(payload))),
    )
    allocation = workstream_service.allocate(
        AllocationRequest(repo_id=bound_id, bot_id=identity.bot_id)
    )
    acquired = provider.acquire(workstream_service.acquire_request(allocation.record.workstream_id))
    submission_store = SubmissionStore(db_path)
    reviewer = Reviewer(bot_id=maintainer.bot_id)
    submission_service = SubmissionService(
        submission_store,
        workstreams=workstreams,
        worktrees=worktree_store,
        repos=repos,
        bindings=bindings,
        reviewers=reviewer,
        clock=lambda: 3000.0,
        emit=lambda name, payload: events.append((name, dict(payload))),
    )
    integration_store = IntegrationStore(db_path)
    service = IntegrationService(
        integration_store,
        submissions=submission_store,
        workstreams=workstreams,
        repos=repos,
        bindings=bindings,
        worktrees=provider,
        clock=lambda: 4000.0,
        emit=lambda name, payload: events.append((name, dict(payload))),
    )
    environment = Env(
        root=paths.worktrees_root(),
        repo=repo,
        repo_id=bound_id,
        bot_id=identity.bot_id,
        maintainer_id=maintainer.bot_id,
        workstream_id=allocation.record.workstream_id,
        checkout=Path(acquired.record.path),
        db_path=db_path,
        repos=repos,
        bots=bots,
        workstreams=workstreams,
        worktrees=worktree_store,
        provider=provider,
        submissions=submission_store,
        integrations=integration_store,
        bindings=bindings,
        submission_service=submission_service,
        workstream_service=workstream_service,
        service=service,
        reviewer=reviewer,
        events=events,
    )
    try:
        yield environment
    finally:
        integration_store.close()
        submission_store.close()
        workstreams.close()
        worktree_store.close()
        bindings.close()
        bots.close()
        environment.repos.close()


def _work(env: Env, name: str = "feature.txt", content: str = "one\n") -> str:
    """One real commit by the Bot in its checkout; returns the new head."""
    return _commit(env.checkout, name, content, f"wip: {name}")


def _side_commit(repo: Path, name: str, content: str, message: str) -> str:
    """A real commit that is **not** on `main` yet (a competitor's integration, waiting).

    Made on a throwaway branch and left there: the object exists, so a later `update-ref main` can
    point at it — which is exactly what "another integration landed first" is.
    """
    _git("checkout", "-q", "-b", "competitor", cwd=repo)
    sha = _commit(repo, name, content, message)
    _git("checkout", "-q", "main", cwd=repo)
    return sha


def _accepted_submission(env: Env, *, decided_by: str = "human:me") -> str:
    """Submit, review and accept one submission; return its id (the V05 starting state)."""
    _work(env)
    submitted = env.submission_service.submit(
        SubmitRequest(workstream_id=env.workstream_id, title="Add the feature")
    )
    submission_id: str = submitted.submission.submission_id
    env.submission_service.start_review(submission_id, reviewer_bot_id=env.maintainer_id)
    env.submission_service.decide(submission_id, ACCEPTED, decided_by=decided_by)
    return submission_id


def _submission(env: Env, submission_id: str) -> SubmissionRecord:
    """The recorded submission (asserted present: every caller just created/used one)."""
    record = env.submissions.get(submission_id)
    assert record is not None, f"no submission {submission_id}"
    return record


@dataclass
class HeldError:
    """The exception a `_expect` block raised (pytest only exposes it after the block exits)."""

    error: IntegrationServiceError | None = None

    def get(self) -> IntegrationServiceError:
        assert self.error is not None, "the block did not raise"
        return self.error


@contextmanager
def _expect(code: str) -> Iterator[HeldError]:
    """Assert the block raises `IntegrationServiceError` with exactly ``code``."""
    held = HeldError()
    with pytest.raises(IntegrationServiceError) as caught:
        yield held
    assert caught.value.code == code, caught.value.message
    held.error = caught.value


def _refuse(env: Env, submission_id: str, *, actor: str = WORKER_ACTOR) -> IntegrationOutcome:
    """Integrate and assert it was refused, returning the outcome (main must not move)."""
    before = _main_sha(env.repo)
    outcome = env.service.integrate(
        IntegrateRequest(submission_id=submission_id, integrated_by=actor)
    )
    assert outcome.integrated is False
    assert outcome.refusal_code == INTEGRATION_BLOCKED
    assert _main_sha(env.repo) == before, "a refused integration must leave main byte-identical"
    return outcome


# ---------------------------------------------------------------------------
# A1–A4 · the fast-forward itself
# ---------------------------------------------------------------------------


def test_integrate_fast_forwards_main_to_the_exact_head(env: Env) -> None:
    """A1: `main` becomes exactly the submission head; both rows are `merged`; events fire."""
    submission_id = _accepted_submission(env)
    head = _submission(env, submission_id).head_sha
    before = _main_sha(env.repo)
    outcome = env.service.integrate(
        IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR)
    )

    assert outcome.integrated is True
    assert outcome.refusal_code is None
    assert outcome.main_before == before
    assert outcome.main_after == head
    assert outcome.integration_sha == head, "ff-only: the integration sha is the submission head"
    assert _main_sha(env.repo) == head
    assert _submission(env, submission_id).state == "merged"
    assert env.workstreams.get(env.workstream_id).state == "merged"  # type: ignore[union-attr]
    names = [name for name, _ in env.events]
    assert "integration.started" in names
    assert "integration.succeeded" in names
    succeeded = dict(env.events[names.index("integration.succeeded")][1])
    assert succeeded["integrationSha"] == head
    assert succeeded["mainBefore"] == before


def test_integration_creates_no_merge_commit(env: Env) -> None:
    """A2: `main` advanced by exactly one commit, and it is the submission's own commit."""
    submission_id = _accepted_submission(env)
    before = _main_sha(env.repo)
    env.service.integrate(IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR))

    assert _count(env.repo, f"{before}..main") == 1
    parents = _git("rev-list", "--parents", "-1", "main", cwd=env.repo).split()
    assert len(parents) == 2, "a merge commit would have two parents (ff-only means one)"
    assert _git("rev-parse", "main^", cwd=env.repo).strip() == before


def test_primary_checkout_follows_the_advanced_ref(env: Env) -> None:
    """A3: the user's working tree follows the ref (no phantom deletions in `git status`)."""
    submission_id = _accepted_submission(env)
    head = _submission(env, submission_id).head_sha
    outcome = env.service.integrate(
        IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR)
    )

    assert outcome.integrated is True
    assert outcome.reconciled is True
    assert (env.repo / "feature.txt").read_text(encoding="utf-8") == "one\n"
    assert _status(env.repo) == [], _status(env.repo)
    assert _head(env.repo) == head


def test_detached_and_bare_primary_skip_reconciliation(env: Env, tmp_path: Path) -> None:
    """A4: a detached checkout / a bare repository integrates, and reconciliation is skipped."""
    # detached: main is not checked out, so the ref update must not touch the working tree
    _git("checkout", "-q", "--detach", "HEAD", cwd=env.repo)
    submission_id = _accepted_submission(env)
    outcome = env.service.integrate(
        IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR)
    )
    assert outcome.integrated is True
    assert outcome.reconciled is False
    assert _main_sha(env.repo) == outcome.integration_sha


def test_integration_works_on_a_bare_origin(env: Env, tmp_path: Path) -> None:
    """A4 (bare): a bare bound repository has no working tree; the ref still advances."""
    bare = tmp_path / "bare.git"
    _git("clone", "-q", "--bare", str(env.repo), str(bare), cwd=tmp_path)
    # Rebind: a new repo row pointing at the bare clone, plus a workstream cut from it.
    bare_id = repo_id(str(bare.resolve()))
    bound, _ = env.bindings.bind(
        Repo(
            repo_id=bare_id,
            path=str(bare.resolve()),
            origin_url=None,
            default_branch="main",
            added_at=time.time(),
        ),
        binding=RepoBinding(),
    )
    assert bound.default_branch == "main"
    allocation = env.workstream_service.allocate(
        AllocationRequest(repo_id=bare_id, bot_id=env.bot_id)
    )
    acquired = env.provider.acquire(
        env.workstream_service.acquire_request(allocation.record.workstream_id)
    )
    checkout = Path(acquired.record.path)
    _commit(checkout, "bare-only.txt", "bare\n", "wip: bare")
    submitted = env.submission_service.submit(
        SubmitRequest(workstream_id=allocation.record.workstream_id, title="Bare work")
    )
    submission_id = submitted.submission.submission_id
    env.submission_service.decide(submission_id, ACCEPTED, decided_by="human:me")
    head = submitted.submission.head_sha

    outcome = env.service.integrate(
        IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR)
    )
    assert outcome.integrated is True
    assert outcome.reconciled is False
    assert _git("rev-parse", "refs/heads/main", cwd=bare).strip() == head


# ---------------------------------------------------------------------------
# A5–A8 · the main-moved / not-fast-forward family
# ---------------------------------------------------------------------------


def test_diverged_main_refuses_with_not_fast_forward(env: Env) -> None:
    """A5: `main` moved and the branch was not rebased → `NOT_FAST_FORWARD`, actionable."""
    submission_id = _accepted_submission(env)
    _commit(env.repo, "elsewhere.txt", "other work\n", "someone else's commit")
    outcome = _refuse(env, submission_id)

    assert outcome.blocker_codes() == ("NOT_FAST_FORWARD",)
    assert outcome.next_step == "rebase_and_resubmit"
    assert _submission(env, submission_id).state == ACCEPTED
    assert env.workstreams.get(env.workstream_id).state == "active"  # type: ignore[union-attr]


def test_rebased_branch_integrates(env: Env) -> None:
    """A5/B5 (doc 11 §4 rework protocol): main moved → changes → rebase → round 2 → integrate.

    The exact loop task 5 asks for: `NOT_FAST_FORWARD` is a state the worker acts on (rebase and
    open a new round), and after that the same submission integrates ff-only.
    """
    _work(env)
    submitted = env.submission_service.submit(
        SubmitRequest(workstream_id=env.workstream_id, title="Add the feature")
    )
    submission_id = submitted.submission.submission_id
    env.submission_service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
    _commit(env.repo, "elsewhere.txt", "other work\n", "someone else's commit")
    main_now = _main_sha(env.repo)
    # The worker rebases its branch onto the new main (a real rebase, in its own checkout) and
    # resubmits: V04 records the new head and opens round 2.
    _git("rebase", main_now, cwd=env.checkout)
    env.submission_service.resubmit(submission_id)
    env.submission_service.decide(submission_id, ACCEPTED, decided_by="human:me")
    rebased_head = _head(env.checkout)

    outcome = env.service.integrate(
        IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR)
    )
    assert outcome.integrated is True
    assert outcome.integration_sha == rebased_head
    assert _main_sha(env.repo) == rebased_head
    assert _count(env.repo, f"{main_now}..main") == 1


def test_rewritten_main_refuses_with_main_moved(env: Env) -> None:
    """A7: `main` was rewritten so the recorded base is gone → `MAIN_MOVED`."""
    submission_id = _accepted_submission(env)
    # Rewrite main onto an orphan history: the submission's base is no longer contained.
    _git("checkout", "-q", "--orphan", "rewritten", cwd=env.repo)
    _commit(env.repo, "orphan.txt", "orphan\n", "orphan root")
    _git("branch", "-f", "main", "rewritten", cwd=env.repo)
    _git("checkout", "-q", "main", cwd=env.repo)
    _git("branch", "-D", "rewritten", cwd=env.repo)

    outcome = _refuse(env, submission_id)
    assert "MAIN_MOVED" in outcome.blocker_codes()


def test_expected_main_sha_mismatch_is_refused(env: Env) -> None:
    """A8: the caller's optimistic sha is stale → `MAIN_MOVED` even before any write."""
    submission_id = _accepted_submission(env)
    # `main` has exactly one commit, so a plausible-but-wrong sha is any real object id that is not
    # it: the submission's own head (the caller's page was loaded before the integration).
    stale = _submission(env, submission_id).head_sha
    before = _main_sha(env.repo)
    assert stale != before
    outcome = env.service.integrate(
        IntegrateRequest(
            submission_id=submission_id, integrated_by=WORKER_ACTOR, expected_main_sha=stale
        )
    )
    assert outcome.integrated is False
    assert outcome.blocker_codes() == ("MAIN_MOVED",)
    assert _main_sha(env.repo) == before


# ---------------------------------------------------------------------------
# A9 · protected paths
# ---------------------------------------------------------------------------


def test_protected_path_refuses_with_the_matched_paths(env: Env) -> None:
    """A9: a `.github/workflows/**` file blocks the integration in every mode, paths listed."""
    _work(env, ".github/workflows/ci.yml", "on: push\n")
    submitted = env.submission_service.submit(
        SubmitRequest(workstream_id=env.workstream_id, title="Touch CI")
    )
    submission_id = submitted.submission.submission_id
    env.submission_service.decide(submission_id, ACCEPTED, decided_by="human:me")

    outcome = _refuse(env, submission_id)
    assert outcome.blocker_codes() == ("PROTECTED_PATH_TOUCHED",)
    assert outcome.matched_paths == (".github/workflows/ci.yml",)
    assert outcome.next_step == "human_review"
    assert _submission(env, submission_id).state == ACCEPTED


def test_protected_path_via_rename_is_caught(env: Env) -> None:
    """A9 (B9): renaming a file onto `LICENSE` is a delete + an add under `--no-renames`."""
    _work(env, "docs/terms.txt", "the license text\n")
    _git("mv", "docs/terms.txt", "LICENSE", cwd=env.checkout)
    _git("commit", "-q", "-m", "rename onto LICENSE", cwd=env.checkout)
    submitted = env.submission_service.submit(
        SubmitRequest(workstream_id=env.workstream_id, title="Rename to LICENSE")
    )
    submission_id = submitted.submission.submission_id
    env.submission_service.decide(submission_id, ACCEPTED, decided_by="human:me")

    outcome = _refuse(env, submission_id)
    assert "PROTECTED_PATH_TOUCHED" in outcome.blocker_codes()
    assert "LICENSE" in outcome.matched_paths


# ---------------------------------------------------------------------------
# A10–A14 · state, identity and workstream gates
# ---------------------------------------------------------------------------


def test_non_accepted_states_are_refused(env: Env) -> None:
    """A10 (B10): `open` / `changes_requested` cannot be integrated; `main` stays put."""
    _work(env)
    submitted = env.submission_service.submit(
        SubmitRequest(workstream_id=env.workstream_id, title="Open submission")
    )
    submission_id = submitted.submission.submission_id
    assert _submission(env, submission_id).state == OPEN
    outcome = _refuse(env, submission_id)
    assert outcome.blocker_codes() == ("SUBMISSION_NOT_ACCEPTED",)

    env.submission_service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
    outcome = _refuse(env, submission_id)
    assert outcome.blocker_codes() == ("SUBMISSION_NOT_ACCEPTED",)


def test_second_integration_reports_already_merged(env: Env) -> None:
    """A11 (B11): a second click is `ALREADY_MERGED` with the recorded integration sha."""
    submission_id = _accepted_submission(env)
    first = env.service.integrate(
        IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR)
    )
    assert first.integrated is True
    second = _refuse(env, submission_id)
    # Every gate is evaluated on every attempt (spec D2), so a second click also reports the state
    # it now sees (workstream merged, main already contains the head). `ALREADY_MERGED` comes first.
    assert second.blocker_codes()[0] == "ALREADY_MERGED"
    assert second.integration_sha == first.integration_sha
    record = env.service.get(submission_id)
    assert record is not None and record.integration_sha == first.integration_sha


def test_empty_diff_is_refused(env: Env) -> None:
    """A12 (B12): a submission whose head tree equals its base tree is `EMPTY_DIFF`."""
    submission_id = _accepted_submission(env)
    record = _submission(env, submission_id)
    # Re-point the submission at the base commit: the diff is now empty (same tree, same sha).
    conn = open_state_db(env.db_path)
    try:
        conn.execute(
            "UPDATE submissions SET head_sha = base_sha WHERE submission_id = ?",
            (submission_id,),
        )
        conn.commit()
    finally:
        conn.close()
    assert record is not None
    outcome = _refuse(env, submission_id)
    assert "EMPTY_DIFF" in outcome.blocker_codes()


def test_author_equal_reviewer_is_refused(env: Env) -> None:
    """A13 (B13/B14, doc 20 U35): the author may not integrate **or** approve its own work."""
    submission_id = _accepted_submission(env)
    outcome = _refuse(env, submission_id, actor=env.bot_id)
    assert outcome.blocker_codes() == ("REVIEWER_IS_WORKER",)
    assert "own submission" in outcome.blockers[0].detail

    # Self-approval: the deciding actor is the submitting Bot, the integrator a human.
    _work(env, "second.txt", "two\n")
    submitted = env.submission_service.submit(
        SubmitRequest(workstream_id=env.workstream_id, title="Self approved")
    )
    second = submitted.submission.submission_id
    env.submission_service.decide(second, ACCEPTED, decided_by=env.bot_id)
    outcome = _refuse(env, second)
    assert outcome.blocker_codes() == ("REVIEWER_IS_WORKER",)
    assert "self-approval" in outcome.blockers[0].detail


def test_inactive_workstream_is_refused(env: Env) -> None:
    """A14 (B15): an abandoned/merged workstream cannot be integrated."""
    submission_id = _accepted_submission(env)
    env.workstream_service.abandon(env.workstream_id)
    outcome = _refuse(env, submission_id)
    assert outcome.blocker_codes() == ("WORKSTREAM_NOT_ACTIVE",)


# ---------------------------------------------------------------------------
# A15–A19 · concurrency, rollback, release
# ---------------------------------------------------------------------------


def test_concurrent_integration_loses_the_compare_and_swap(env: Env) -> None:
    """A15 (B16): another integration lands after our gates → our CAS refuses, theirs survives."""
    submission_id = _accepted_submission(env)
    # The competitor's commit exists but is not on main yet; the race lands it mid-integration.
    other = _side_commit(env.repo, "elsewhere.txt", "other work\n", "someone else's commit")
    racing = RacingStore(env.integrations, repo=env.repo, racer=other)
    service = IntegrationService(
        racing,
        submissions=env.submissions,
        workstreams=env.workstreams,
        repos=env.repos,
        bindings=env.bindings,
        worktrees=env.provider,
        clock=lambda: 5500.0,
        emit=lambda name, payload: env.events.append((name, dict(payload))),
    )
    outcome = service.integrate(
        IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR)
    )
    assert racing.raced is True, "the race must actually have happened"
    assert outcome.integrated is False
    assert outcome.blocker_codes() == ("MAIN_MOVED",)
    assert outcome.next_step == "rebase_and_resubmit"
    assert _main_sha(env.repo) == other, "the winner's commit must survive; never overwrite it"
    assert _submission(env, submission_id).state == ACCEPTED
    assert env.workstreams.get(env.workstream_id).state == "active"  # type: ignore[union-attr]
    assert _status(env.repo) == []


def test_main_moving_before_the_gates_is_a_plain_refusal(env: Env) -> None:
    """A15 (B4): when main already moved, the gates say so before any write is attempted."""
    submission_id = _accepted_submission(env)
    other = _commit(env.repo, "elsewhere.txt", "other work\n", "someone else's commit")
    outcome = _refuse(env, submission_id)
    assert "NOT_FAST_FORWARD" in outcome.blocker_codes()
    assert _main_sha(env.repo) == other


def test_store_failure_after_the_ref_update_rolls_main_back(env: Env) -> None:
    """A16 (B18): the state transaction refuses after the ref moved → main is rolled back."""
    submission_id = _accepted_submission(env)
    before = _main_sha(env.repo)
    failing = FailingStore(env.integrations)
    service = IntegrationService(
        failing,
        submissions=env.submissions,
        workstreams=env.workstreams,
        repos=env.repos,
        bindings=env.bindings,
        worktrees=env.provider,
        clock=lambda: 5000.0,
        emit=lambda name, payload: env.events.append((name, dict(payload))),
    )
    with _expect("WORKTREE_CONFLICT") as held:
        service.integrate(IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR))
    error = held.get()
    assert error.rolled_back is True
    assert error.main_before == before
    assert error.main_after == before
    assert _main_sha(env.repo) == before, "a failed integration must leave main byte-identical"
    assert _submission(env, submission_id).state == ACCEPTED
    assert env.workstreams.get(env.workstream_id).state == "active"  # type: ignore[union-attr]
    assert _status(env.repo) == [], "the unwind must leave the checkout clean too"


def test_dirty_primary_checkout_rolls_main_back(env: Env) -> None:
    """A17 (B17): local edits the update would overwrite → `CHECKOUT_DIRTY`, main untouched."""
    submission_id = _accepted_submission(env)
    # Edit a file the submission introduces, in the *primary* checkout.
    (env.repo / "feature.txt").write_text("local work in progress\n", encoding="utf-8")
    before = _main_sha(env.repo)
    outcome = env.service.integrate(
        IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR)
    )
    assert outcome.integrated is False
    assert outcome.blocker_codes() == ("CHECKOUT_DIRTY",)
    assert _main_sha(env.repo) == before
    assert (env.repo / "feature.txt").read_text(encoding="utf-8") == "local work in progress\n"


def test_checkout_dirtied_after_the_dry_run_is_unwound(env: Env) -> None:
    """A17 (B17, second half): the user types between the dry run and the update → unwind."""
    submission_id = _accepted_submission(env)
    before = _main_sha(env.repo)
    late = LateDirt(env.integrations, repo=env.repo)
    service = IntegrationService(
        late,
        submissions=env.submissions,
        workstreams=env.workstreams,
        repos=env.repos,
        bindings=env.bindings,
        worktrees=env.provider,
        clock=lambda: 5200.0,
        emit=lambda name, payload: env.events.append((name, dict(payload))),
    )
    outcome = service.integrate(
        IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR)
    )
    assert late.dirtied is True, "the post-write refusal path must actually be exercised"
    assert outcome.integrated is False
    assert outcome.blocker_codes() == ("CHECKOUT_DIRTY",)
    assert outcome.reconciled is False
    assert _main_sha(env.repo) == before, "the ref must be rolled back"
    assert (env.repo / "feature.txt").read_text(encoding="utf-8") == "typed while integrating\n"
    assert _submission(env, submission_id).state == ACCEPTED
    names = [name for name, _ in env.events]
    assert names.count("integration.failed") >= 1


def test_release_failure_does_not_undo_the_integration(env: Env) -> None:
    """A18 (B19): a failing release is reported, never paid for by rewriting main."""
    submission_id = _accepted_submission(env)
    broken = BrokenRelease()
    service = IntegrationService(
        env.integrations,
        submissions=env.submissions,
        workstreams=env.workstreams,
        repos=env.repos,
        bindings=env.bindings,
        worktrees=broken,
        clock=lambda: 6000.0,
        emit=lambda name, payload: env.events.append((name, dict(payload))),
    )
    outcome = service.integrate(
        IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR)
    )
    assert outcome.integrated is True
    assert outcome.worktree_released is False
    assert broken.calls == 1
    assert _main_sha(env.repo) == outcome.integration_sha


def test_dirty_worktree_is_released_without_losing_bytes(env: Env) -> None:
    """A19 (B20, doc 20 D10): the worker's uncommitted file survives the release."""
    submission_id = _accepted_submission(env)
    (env.checkout / "uncommitted.txt").write_text("do not lose me\n", encoding="utf-8")
    outcome = env.service.integrate(
        IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR)
    )
    assert outcome.integrated is True
    assert outcome.worktree_released is True
    assert outcome.worktree_dirty is True
    assert (env.checkout / "uncommitted.txt").read_text(encoding="utf-8") == "do not lose me\n"
    record = env.worktrees.get(env.repo_id, env.bot_id)
    assert record is not None and record.state == "dirty"
    assert record.lease_run_id is None


# ---------------------------------------------------------------------------
# A20–A25 · audit, refusal shape, codes, immutability, ids
# ---------------------------------------------------------------------------


def test_audit_trail_records_the_gates(env: Env) -> None:
    """A20: the ledger carries the gates and the shas — ids only, never a path."""
    submission_id = _accepted_submission(env)
    before = _main_sha(env.repo)
    env.service.integrate(IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR))
    record = env.service.get(submission_id)
    assert record is not None
    assert record.main_before == before
    assert record.main_after == record.integration_sha
    assert record.integrated_by == WORKER_ACTOR

    conn = open_state_db(env.db_path)
    try:
        rows = conn.execute(
            "SELECT action, payload_json FROM audit_log WHERE action LIKE 'integration.%'"
            " ORDER BY created_at, action"
        ).fetchall()
    finally:
        conn.close()
    actions = [str(row["action"]) for row in rows]
    assert "integration.started" in actions
    assert "integration.succeeded" in actions
    started = next(row for row in rows if row["action"] == "integration.started")
    payload = str(started["payload_json"])
    assert str(env.repo) not in payload
    assert str(paths.state_root()) not in payload
    assert '"gate"' in payload or '"gates"' in payload


def test_errors_and_events_do_not_leak_absolute_paths(env: Env) -> None:
    """A21 (B23): no message and no event payload contains an absolute path (05 §4.2)."""
    submission_id = _accepted_submission(env)
    _commit(env.repo, "elsewhere.txt", "x\n", "moved")
    outcome = env.service.integrate(
        IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR)
    )
    assert outcome.integrated is False
    state_root = str(paths.state_root())
    repo_path = str(env.repo)
    for name, payload in env.events:
        blob = repr(payload)
        assert state_root not in blob, name
        assert repo_path not in blob, name
    with _expect("INVALID_PARAMS") as held:
        env.service.integrate(IntegrateRequest(submission_id="sub_X", integrated_by=WORKER_ACTOR))
    assert "/" not in held.get().message


def test_every_code_this_slice_emits_is_registered() -> None:
    """A22: only registered 07 §1.3 codes leave this slice; blockers are data, not codes."""
    domain_codes = {
        value
        for name, value in vars(domain_integration).items()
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
    assert INTEGRATION_BLOCKED in errors.ERROR_TEXT
    assert INTEGRATION_BLOCKED not in POLICY_BLOCKER_CODES
    assert not (INTEGRATION_BLOCKER_CODES & set(errors.ERROR_TEXT))


def test_blocker_codes_reuse_policy_vocabulary() -> None:
    """A22 (pure): the shared codes are V04's, verbatim; the gate list has all eight names."""
    assert {"MAIN_MOVED", "PROTECTED_PATH_TOUCHED", "REVIEWER_IS_WORKER"} == SHARED_POLICY_BLOCKERS
    assert SHARED_POLICY_BLOCKERS <= POLICY_BLOCKER_CODES, "V04 owns the shared codes"
    assert INTEGRATION_BLOCKER_CODES & POLICY_BLOCKER_CODES == SHARED_POLICY_BLOCKERS
    assert {
        "NOT_FAST_FORWARD",
        "SUBMISSION_NOT_ACCEPTED",
        "ALREADY_MERGED",
        "WORKSTREAM_NOT_ACTIVE",
        "EMPTY_DIFF",
        "CHECKOUT_DIRTY",
    } == INTEGRATION_BLOCKER_CODES - POLICY_BLOCKER_CODES
    assert len(INTEGRATION_GATES) == 8
    assert next_step_for(["MAIN_MOVED"]) == "rebase_and_resubmit"
    assert next_step_for(["NOT_FAST_FORWARD"]) == "rebase_and_resubmit"
    assert next_step_for(["PROTECTED_PATH_TOUCHED"]) == "human_review"
    assert next_step_for(["ALREADY_MERGED"]) == "none"
    assert next_step_for([]) == "none"


def test_outcome_is_immutable() -> None:
    """A23: frozen values — D04b cannot mutate a result on the way out."""
    assert IntegrateRequest.__dataclass_params__.frozen  # type: ignore[attr-defined]
    assert IntegrationOutcome.__dataclass_params__.frozen  # type: ignore[attr-defined]
    outcome = IntegrationOutcome(
        integrated=False,
        submission_id="sub_x",
        repo_id=None,
        workstream_id=None,
        integration_sha=None,
        main_before=None,
        main_after=None,
        blockers=(),
        matched_paths=(),
        next_step="none",
        refusal_code=None,
        reconciled=None,
        worktree_released=None,
        worktree_dirty=None,
        gates=(),
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        outcome.integrated = True  # type: ignore[misc]


def test_the_submission_branch_survives(env: Env) -> None:
    """A23 (B25, doc 19 §5): the worker's branch and its commit are kept after integration."""
    submission_id = _accepted_submission(env)
    branch = env.branch
    head = _submission(env, submission_id).head_sha
    env.service.integrate(IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR))
    assert _git("rev-parse", f"refs/heads/{branch}", cwd=env.repo).strip() == head


def test_invalid_and_unknown_ids_are_refused(env: Env) -> None:
    """A24 (B21): malformed ids and unknown submissions are `INVALID_PARAMS`, nothing written."""
    for bad in ("", "sub_short", "sub_" + "I" * 26, "not-an-id"):
        with _expect("INVALID_PARAMS"):
            env.service.integrate(IntegrateRequest(submission_id=bad, integrated_by=WORKER_ACTOR))
    with _expect("INVALID_PARAMS"):
        env.service.integrate(
            IntegrateRequest(submission_id="sub_" + "Z" * 26, integrated_by=WORKER_ACTOR)
        )
    for bad_actor in ("", "   ", 42):
        with _expect("INVALID_PARAMS"):
            env.service.integrate(
                IntegrateRequest(submission_id="sub_" + "Z" * 26, integrated_by=bad_actor)  # type: ignore[arg-type]
            )
    assert env.service.get("nonsense") is None


def test_unbound_repo_is_refused(env: Env) -> None:
    """A24 (B22): a repo that is no longer bound is `REPO_NOT_BOUND`, nothing written."""
    submission_id = _accepted_submission(env)
    before = _main_sha(env.repo)

    class Vanished:
        """The repo read seam answering "this repo is not bound" (the scenario, not the code)."""

        def get(self, repo_id: str) -> Repo | None:
            return None

    service = IntegrationService(
        env.integrations,
        submissions=env.submissions,
        workstreams=env.workstreams,
        repos=Vanished(),
        bindings=env.bindings,
        worktrees=env.provider,
        clock=lambda: 7000.0,
    )
    with _expect("REPO_NOT_BOUND"):
        service.integrate(IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR))
    assert _main_sha(env.repo) == before


# ---------------------------------------------------------------------------
# The write surface itself (gitops/branch_advance.py)
# ---------------------------------------------------------------------------


def test_branch_advance_compare_and_swap(env: Env) -> None:
    """A15 (unit): the CAS refuses a stale expected value and leaves the ref untouched."""
    before = _main_sha(env.repo)
    with pytest.raises(branch_advance.GitRefusedError):
        branch_advance.advance_branch(env.repo, "main", before, expected_old="0" * 40)
    assert _main_sha(env.repo) == before
    assert branch_advance.checked_out_branch(env.repo) == "main"
    assert branch_advance.is_bare_repository(env.repo) is False
    assert branch_advance.dry_run_reconcile(env.repo, before) is True
    for bad in ("--force", "main..x", "refs/heads/main", "with space"):
        with pytest.raises(branch_advance.GitRefusedError):
            branch_advance.advance_branch(env.repo, bad, before, expected_old=before)


def test_branch_advance_rejects_abbreviated_object_ids(env: Env) -> None:
    """The write surface never abbreviates: a short sha is refused before it reaches git."""
    with pytest.raises(branch_advance.GitRefusedError):
        branch_advance.advance_branch(env.repo, "main", "abc123", expected_old=_main_sha(env.repo))
    with pytest.raises(branch_advance.GitRefusedError):
        branch_advance.reconcile_checkout(env.repo, "HEAD")


# ---------------------------------------------------------------------------
# The store's refusals (unit, on a real SQLite file)
# ---------------------------------------------------------------------------


def test_store_refuses_a_state_move_it_cannot_justify(env: Env) -> None:
    """The one transaction is conditional: a row that is not `accepted` cannot be merged."""
    submission_id = _accepted_submission(env)
    record = _submission(env, submission_id)
    before = _main_sha(env.repo)
    # A workstream id that does not exist: nothing may be written, including the submission move.
    with pytest.raises(IntegrationStateError) as caught:
        env.integrations.commit_integration(
            submission_id=submission_id,
            workstream_id="ws_" + "Z" * 26,
            integration_sha=record.head_sha,
            main_before=before,
            main_after=record.head_sha,
            integrated_by=WORKER_ACTOR,
            payload={},
            now=9000.0,
        )
    assert caught.value.code == "WORKTREE_CONFLICT"
    assert _submission(env, submission_id).state == ACCEPTED
    assert env.integrations.integration_record(submission_id) is None

    # A submission that is not `accepted`: same refusal, still nothing written.
    with pytest.raises(IntegrationStateError) as second:
        env.integrations.commit_integration(
            submission_id="sub_" + "Z" * 26,
            workstream_id=env.workstream_id,
            integration_sha=record.head_sha,
            main_before=before,
            main_after=record.head_sha,
            integrated_by=WORKER_ACTOR,
            payload={},
            now=9001.0,
        )
    assert second.value.code == "WORKTREE_CONFLICT"


def test_store_attempt_rows_are_validated_and_idempotent(env: Env) -> None:
    """`record_attempt` refuses a bad kind/key and writes a repeated key only once."""
    with pytest.raises(IntegrationStateError):
        env.integrations.record_attempt("integration.succeeded", key="k", payload={}, now=1.0)
    with pytest.raises(IntegrationStateError):
        env.integrations.record_attempt("integration.started", key="", payload={}, now=1.0)
    env.integrations.record_attempt("integration.failed", key="same", payload={"a": 1}, now=2.0)
    env.integrations.record_attempt("integration.failed", key="same", payload={"a": 1}, now=3.0)
    conn = open_state_db(env.db_path)
    try:
        count = conn.execute(
            "SELECT COUNT(*) FROM audit_log WHERE action = 'integration.failed'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert count == 1


def test_store_reads_return_none_for_unknown_rows(env: Env) -> None:
    """Reads never invent: no ledger row / no decision row means `None`, not a guess."""
    assert env.integrations.integration_record("sub_" + "Z" * 26) is None
    assert env.integrations.accepted_decision_actor("sub_" + "Z" * 26) is None
    assert env.integrations.submission_exists("sub_" + "Z" * 26) is False


def test_service_get_is_case_insensitive_and_rejects_malformed_ids(env: Env) -> None:
    """A submission id round-trips in either case; a malformed one is simply "no record"."""
    submission_id = _accepted_submission(env)
    env.service.integrate(IntegrateRequest(submission_id=submission_id, integrated_by=WORKER_ACTOR))
    assert env.service.get(submission_id.lower()) is not None
    assert env.service.get("nonsense") is None
    assert env.service.get(None) is None


# ---------------------------------------------------------------------------
# The pure gate evaluation (no IO)
# ---------------------------------------------------------------------------


def _verdict(**overrides: object) -> domain_integration.IntegrationVerdict:
    """One `evaluate_integration_gates` call with a healthy default and the given overrides."""
    facts: dict[str, object] = {
        "submission_state": ACCEPTED,
        "workstream_state": "active",
        "head_sha": "a" * 40,
        "base_sha": "b" * 40,
        "main_sha": "b" * 40,
        "integrated_by": WORKER_ACTOR,
        "author_bot_id": "bot_worker",
        "decision_actor": "human:me",
        "changed_paths": ("src/app.py",),
        "protected_patterns": DEFAULT_PROTECTED,
        "base_contained": True,
        "ff_possible": True,
    }
    facts.update(overrides)
    return domain_integration.evaluate_integration_gates(**facts)  # type: ignore[arg-type]


def test_pure_gates_pass_the_whole_matrix() -> None:
    """A healthy set passes all eight names; each refusal names its own gate (spec D2)."""
    verdict = _verdict()
    assert verdict.ok is True
    assert [gate.name for gate in verdict.gates] == list(INTEGRATION_GATES)
    assert verdict.gate("protected_paths") is not None
    assert verdict.gate("no_such_gate") is None
    assert verdict.blocker_codes() == ()
    assert verdict.next_step() == "none"

    moved = _verdict(ff_possible=False)
    assert moved.blocker_codes() == ("NOT_FAST_FORWARD",)
    assert moved.next_step() == "rebase_and_resubmit"
    assert moved.gate("ff_possible").detail.startswith("main is at")  # type: ignore[union-attr]

    base_gone = _verdict(base_contained=False)
    assert "MAIN_MOVED" in base_gone.blocker_codes()

    no_work = _verdict(workstream_state=None)
    assert no_work.blocker_codes() == ("WORKSTREAM_NOT_ACTIVE",)
    assert no_work.gate("workstream_state").detail == "the workstream is not recorded"  # type: ignore[union-attr]

    protected = _verdict(changed_paths=(".env.local", "src/app.py"))
    assert protected.blocker_codes() == ("PROTECTED_PATH_TOUCHED",)
    assert protected.matched_paths == (".env.local",)
    assert protected.next_step() == "human_review"


def test_pure_gates_fail_closed_on_an_unknown_author() -> None:
    """doc 20 U35: an unrecorded author cannot prove a distinct maintainer — refuse, do not pass."""
    verdict = _verdict(author_bot_id=None)
    assert verdict.blocker_codes() == ("REVIEWER_IS_WORKER",)
    assert "cannot be proven" in verdict.blockers[0].detail

    self_approved = _verdict(decision_actor="bot_worker")
    assert self_approved.blocker_codes() == ("REVIEWER_IS_WORKER",)
    assert "self-approval" in self_approved.blockers[0].detail


def test_pure_gates_report_every_closed_gate_at_once() -> None:
    """No short-circuit: a doubly-broken attempt reports both blockers (U05's checks card)."""
    verdict = _verdict(submission_state=OPEN, ff_possible=False, changed_paths=())
    assert set(verdict.blocker_codes()) == {
        "SUBMISSION_NOT_ACCEPTED",
        "NOT_FAST_FORWARD",
        "EMPTY_DIFF",
    }
    assert verdict.ok is False
