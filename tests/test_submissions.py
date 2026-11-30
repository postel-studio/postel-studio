"""V04 · submissions, review rounds and review policy: real git, real SQLite, real providers.

Real behaviour first (CONTRIBUTING "真实行为优先"): every repository is created by the real ``git``
executable, commits are real commits, the state DB is a real SQLite file under an isolated
``POSTEL_HOME``, and the worktree side of the cycle goes through **V02's real provider** and **V03's
real service** (``git worktree add`` / allocation / the real rows). No mock of the code under test.

Test names are anchored by the V04 spec (§4 boundary matrix, §5 acceptance map); the two reverse
injections in ``tests/test_reverse_checks.py`` point at two of them by name:

- ``test_store_refuses_a_second_active_submission`` — one active submission per workstream is the
  store's ``BEGIN IMMEDIATE`` pre-check **and** D02's partial unique index (two locks, spec D3/§8);
- ``test_round_cap_rejects_after_ten_rounds`` — the cap exists only in the store (nothing in SQLite
  caps ``round_no``), so the store must be the guard (spec D4/§8).
"""

from __future__ import annotations

import dataclasses
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from postel_studio import submission_service as service_module
from postel_studio.domain import submissions as domain_submissions
from postel_studio.domain.models import Repo, repo_id
from postel_studio.domain.repos import RepoBinding, ReviewPolicy
from postel_studio.domain.state import REVIEW_DECISIONS
from postel_studio.domain.submissions import (
    ACCEPTED,
    BUSY,
    CHANGES_REQUESTED,
    IN_REVIEW,
    INVALID_PARAMS,
    OPEN,
    POLICY_BLOCKER_CODES,
    POLICY_GATES,
    REJECTED,
    REVIEW_AUTHOR_KINDS,
    REVIEW_SEVERITIES,
    ROUND_CAP,
    ROUNDS_EXCEEDED,
    SUBMISSION_ACTIVE,
    SUBMISSION_STATES,
    SUBMISSION_TERMINAL,
    SUBMISSION_TRANSITIONS,
    SubmissionRecord,
    SubmissionStats,
    is_submission_id,
    new_submission_id,
    normalize_submission_id,
    protected_path_matches,
    protected_paths_touched,
    review_comment_error_code,
    round_cap_reached,
    submission_transition_ok,
)
from postel_studio.domain.workstreams import new_workstream_id
from postel_studio.gitops.worktree_provider import WorktreeProvider
from postel_studio.storage import paths
from postel_studio.storage.db import BotStore, RepoStore, ReviewStore, open_state_db
from postel_studio.storage.repo_bindings import RepoBindingStore
from postel_studio.storage.submission_store import SubmissionStore
from postel_studio.storage.workstream_store import WorkstreamStore
from postel_studio.storage.worktree_store import WorktreeStore
from postel_studio.submission_service import (
    WORKTREE_CONFLICT,
    SubmissionService,
    SubmissionServiceError,
    SubmitRequest,
)
from postel_studio.workstream_service import AllocationRequest, WorkstreamService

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


def _init_repo(path: Path, *, commits: int = 1) -> Path:
    """A real repository with ``commits`` commits on ``main`` (0 = an empty repository)."""
    path.mkdir(parents=True)
    _git("init", "-q", "--initial-branch=main", cwd=path)
    (path / "README.md").write_text("base\n", encoding="utf-8")
    _git("add", "-A", cwd=path)
    for index in range(commits):
        (path / "base.txt").write_text(f"base-{index}\n", encoding="utf-8")
        _git("add", "-A", cwd=path)
        _git("commit", "-q", "-m", f"commit-{index + 1}", cwd=path)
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


def _count(cwd: Path, spec: str) -> int:
    return int(_git("rev-list", "--count", spec, cwd=cwd).strip())


def _status(cwd: Path) -> list[str]:
    return [line for line in _git("status", "--porcelain", cwd=cwd).splitlines() if line.strip()]


@dataclass
class Reviewer:
    """A deterministic stand-in for the maintainer roster (the service's injected seam)."""

    bot_id: str | None
    deleted: bool = False

    def reviewer_for(self, repo_id: str, worker_bot_id: str) -> tuple[str, bool] | None:
        return None if self.bot_id is None else (self.bot_id, self.deleted)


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
    store: SubmissionStore
    bindings: RepoBindingStore
    service: SubmissionService
    workstream_service: WorkstreamService
    reviewer: Reviewer
    events: list[tuple[str, dict[str, object]]] = field(default_factory=list)

    @property
    def base_sha(self) -> str:
        return _git("rev-parse", f"refs/heads/{self.branch}", cwd=self.repo).strip()

    @property
    def branch(self) -> str:
        record = self.workstreams.get(self.workstream_id)
        assert record is not None
        return record.branch


@pytest.fixture
def env(tmp_path: Path, state_home: Path) -> Iterator[Env]:
    """A repo, two Bots, a real state DB, V02's provider, V03's service and V04 over them."""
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
    bindings = RepoBindingStore(db_path)
    bound = bindings.get(bound_id)
    assert bound is not None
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
    service = SubmissionService(
        submission_store,
        workstreams=workstreams,
        worktrees=worktree_store,
        repos=repos,
        bindings=bindings,
        reviewers=reviewer,
        clock=lambda: 3000.0,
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
        store=submission_store,
        bindings=bindings,
        service=service,
        workstream_service=workstream_service,
        reviewer=reviewer,
        events=events,
    )
    try:
        yield environment
    finally:
        submission_store.close()
        workstreams.close()
        worktree_store.close()
        bindings.close()
        bots.close()
        environment.repos.close()


def _work(env: Env, name: str = "feature.txt", content: str = "one\n") -> str:
    """One real commit by the Bot in its checkout; returns the new head."""
    return _commit(env.checkout, name, content, f"wip: {name}")


def _submit(env: Env, *, title: str = "Add the feature", body: str | None = None) -> str:
    """Submit the workstream and return the submission id."""
    result = env.service.submit(
        SubmitRequest(workstream_id=env.workstream_id, title=title, body=body)
    )
    return result.submission.submission_id


def _message(env: Env, code: str) -> str:
    """The fixed message of the first emitted event with this name (asserted path-free)."""
    for name, payload in env.events:
        if name == code:
            return repr(payload)
    raise AssertionError(f"no event {code}")


@contextmanager
def _expect(code: str) -> Iterator[None]:
    """Assert the block fails with exactly ``code`` (the contract, never the message)."""
    with pytest.raises(SubmissionServiceError) as caught:
        yield
    assert caught.value.code == code, caught.value.message


def _raw_exec(db_path: Path, sql: str, params: tuple[object, ...] = ()) -> None:
    """Run one statement directly (used to prove what SQLite alone does or refuses)."""
    conn = open_state_db(db_path)
    try:
        conn.execute(sql, params)
        conn.commit()
    finally:
        conn.close()


def _raw_count(db_path: Path, sql: str, params: tuple[object, ...] = ()) -> int:
    conn = open_state_db(db_path)
    try:
        row = conn.execute(sql, params).fetchone()
        assert row is not None
        return int(row[0])
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# A1/A2 · submit squashes and opens round 1
# ---------------------------------------------------------------------------


def test_submit_squashes_wip_into_one_commit_on_the_base(env: Env) -> None:
    """A1: two WIP commits become exactly one commit on the recorded base; the checkout follows."""
    base = env.base_sha
    _work(env, "one.txt", "one\n")
    _work(env, "two.txt", "two\n")
    result = env.service.submit(SubmitRequest(workstream_id=env.workstream_id, title="Squash me"))

    head = result.submission.head_sha
    assert result.submission.base_sha == base
    assert head != base
    assert _count(env.repo, f"{base}..{head}") == 1, "the submission head must be one commit"
    # The squash keeps every file: the WIP *messages* disappear, never a byte of content.
    head_files = _git("ls-tree", "-r", "--name-only", head, cwd=env.repo).split()
    assert "one.txt" in head_files and "two.txt" in head_files and "README.md" in head_files
    # The branch and the Bot's checkout both point at the squashed commit and stay clean.
    assert env.base_sha == head
    assert _head(env.checkout) == head
    assert _status(env.checkout) == []
    assert result.squashed is True
    assert result.stat.files_changed == 2
    assert result.submission.state == OPEN


def test_submit_opens_round_one_and_emits_events(env: Env) -> None:
    """A2: round 1 is open on submit and both doc-19 §7 events are emitted."""
    _work(env)
    result = env.service.submit(SubmitRequest(workstream_id=env.workstream_id, title="Round 1"))

    assert result.round.round_no == 1
    assert result.round.state == "open"
    assert result.round.head_sha == result.submission.head_sha
    rounds = env.service.rounds(result.submission.submission_id)
    assert [item.round_no for item in rounds] == [1]
    assert rounds[0].state == "open"
    names = [name for name, _ in env.events]
    assert "submission.created" in names
    created = dict(env.events[names.index("submission.created")][1])
    assert created["headSha"] == result.submission.head_sha
    assert created["baseSha"] == result.submission.base_sha
    assert created["filesChanged"] == 1


def test_submit_refuses_a_branch_without_commits(env: Env) -> None:
    """A3: `head == base` (no commits since the base) is `INVALID_PARAMS`; nothing is written."""
    with _expect(INVALID_PARAMS):
        env.service.submit(SubmitRequest(workstream_id=env.workstream_id, title="Nothing"))
    assert env.store.list_for_repo(env.repo_id) == []


def test_submit_refuses_a_dirty_checkout(env: Env) -> None:
    """A4: uncommitted bytes are not a submission — `WORKTREE_CONFLICT`, files untouched."""
    _work(env)
    (env.checkout / "uncommitted.txt").write_text("dirty\n", encoding="utf-8")
    with _expect(WORKTREE_CONFLICT):
        env.service.submit(SubmitRequest(workstream_id=env.workstream_id, title="Dirty"))
    assert (env.checkout / "uncommitted.txt").read_text(encoding="utf-8") == "dirty\n"
    assert env.store.list_for_repo(env.repo_id) == []
    (env.checkout / "uncommitted.txt").unlink()


def test_second_submit_is_busy(env: Env) -> None:
    """A5: one active submission per workstream — the second submit is `BUSY`, still one row."""
    _work(env)
    first = _submit(env)
    with _expect(BUSY):
        env.service.submit(SubmitRequest(workstream_id=env.workstream_id, title="again"))
    rows = env.store.list_for_repo(env.repo_id)
    assert [row.submission_id for row in rows] == [first]
    assert rows[0].active is True


def test_submit_allowed_after_acceptance(env: Env) -> None:
    """A6: `accepted` is not active — the next submission of the workstream is allowed."""
    _work(env)
    first = _submit(env)
    env.service.decide(first, ACCEPTED, decided_by="human:me")
    _work(env, "more.txt", "more\n")
    second = _submit(env, title="Second round of work")
    assert second != first
    assert len(env.store.list_for_repo(env.repo_id)) == 2


def test_submit_rejects_a_non_active_workstream(env: Env) -> None:
    """A7: `abandoned` / `merged` workstreams cannot be submitted; an unknown id is invalid."""
    env.workstream_service.abandon(env.workstream_id)
    _work(env)
    with _expect(WORKTREE_CONFLICT):
        env.service.submit(SubmitRequest(workstream_id=env.workstream_id, title="gone"))
    with _expect(INVALID_PARAMS):
        env.service.submit(SubmitRequest(workstream_id=new_workstream_id(), title="unknown"))


def test_submit_rejects_a_malformed_workstream_id(env: Env) -> None:
    """A7 (shape): a non-`ws_` id is `INVALID_PARAMS` before any read."""
    for bad in ("", "ws_short", "ws_" + "I" * 26, "../etc/passwd"):
        with _expect(INVALID_PARAMS):
            env.service.submit(SubmitRequest(workstream_id=bad, title="x"))


def test_submit_requires_a_checkout_on_the_workstream_branch(env: Env) -> None:
    """A8: no worktrees row, or a row on another branch, is `WORKTREE_CONFLICT`."""
    _work(env)
    conn = open_state_db(env.db_path)
    try:
        conn.execute(
            "UPDATE worktrees SET branch = 'bot/other/branch' WHERE repo_id = ? AND bot_id = ?",
            (env.repo_id, env.bot_id),
        )
        conn.commit()
    finally:
        conn.close()
    with _expect(WORKTREE_CONFLICT):
        env.service.submit(SubmitRequest(workstream_id=env.workstream_id, title="wrong branch"))


def test_submit_refuses_a_branch_that_no_longer_contains_the_base(env: Env) -> None:
    """A9: a rewritten branch (base not an ancestor) is `WORKTREE_CONFLICT`."""
    _work(env)
    # Rewrite the branch onto an orphan history: the recorded base is gone from its ancestry.
    _git("checkout", "-q", "--orphan", "rewritten", cwd=env.checkout)
    _commit(env.checkout, "only.txt", "only\n", "orphan commit")
    _git("branch", "-f", env.branch, "rewritten", cwd=env.checkout)
    _git("checkout", "-q", env.branch, cwd=env.checkout)
    _git("branch", "-D", "rewritten", cwd=env.checkout)
    with _expect(WORKTREE_CONFLICT):
        env.service.submit(SubmitRequest(workstream_id=env.workstream_id, title="rewritten"))


# ---------------------------------------------------------------------------
# A10–A14 · review: start, decision, comments
# ---------------------------------------------------------------------------


def test_start_review_is_idempotent(env: Env) -> None:
    """A10: `open → in_review` once; the second call reports the same state."""
    _work(env)
    submission_id = _submit(env)
    first = env.service.start_review(submission_id, reviewer_bot_id=env.maintainer_id)
    second = env.service.start_review(submission_id, reviewer_bot_id=env.maintainer_id)
    assert first.state == IN_REVIEW
    assert second.state == IN_REVIEW
    rounds = env.service.rounds(submission_id)
    assert rounds[0].reviewer_bot_id == env.maintainer_id


def test_decide_accepted_closes_the_round_and_the_submission(env: Env) -> None:
    """A11: `accepted` closes the open round and moves the submission; one event."""
    _work(env)
    submission_id = _submit(env)
    env.service.start_review(submission_id)
    result = env.service.decide(submission_id, ACCEPTED, decided_by="human:me", body="ship it")

    assert result.submission.state == ACCEPTED
    assert result.round.state == "decided"
    assert result.round.decision == ACCEPTED
    assert result.round.finished_at is not None
    assert result.decided_by == "human:me"
    assert (
        "review.decided",
        {
            "submissionId": submission_id,
            "state": ACCEPTED,
            "roundNo": 1,
            "decision": ACCEPTED,
            "decidedBy": "human:me",
        },
    ) in env.events


def test_decision_without_an_open_round_is_refused(env: Env) -> None:
    """A12: a second decision (no open round) is `WORKTREE_CONFLICT`; nothing changes."""
    _work(env)
    submission_id = _submit(env)
    env.service.decide(submission_id, ACCEPTED, decided_by="human:me")
    with _expect(WORKTREE_CONFLICT):
        env.service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
    assert env.store.get(submission_id) is not None
    stored = env.store.get(submission_id)
    assert stored is not None and stored.state == ACCEPTED


def test_comment_lands_on_the_open_round(env: Env) -> None:
    """A13: a comment attaches to the open round and is readable through `detail`."""
    _work(env)
    submission_id = _submit(env)
    result = env.service.comment(
        submission_id,
        "please rename this",
        author_kind="user",
        path="feature.txt",
        line=1,
        severity="warning",
    )
    assert result.round_no == 1
    assert result.comment.body == "please rename this"
    detail = env.service.detail(submission_id)
    assert detail.comments[0][0] == 1
    assert [item.body for item in detail.comments[0][1]] == ["please rename this"]
    assert any(name == "review.comment_added" for name, _ in env.events)


def test_comment_on_a_closed_round_is_refused(env: Env) -> None:
    """A13: after the decision the round is closed — no comment row is written."""
    _work(env)
    submission_id = _submit(env)
    env.service.decide(submission_id, ACCEPTED, decided_by="human:me")
    with _expect(WORKTREE_CONFLICT):
        env.service.comment(submission_id, "late", author_kind="user")
    conn = open_state_db(env.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM review_comments").fetchone()[0] == 0
    finally:
        conn.close()


def test_comment_validation(env: Env) -> None:
    """A14: body / author kind / severity / anchor rules are all `INVALID_PARAMS`, none written."""
    _work(env)
    submission_id = _submit(env)
    bad_calls: list[dict[str, object]] = [
        {"body": "", "author_kind": "user"},
        {"body": "   ", "author_kind": "user"},
        {"body": "x" * (10_001), "author_kind": "user"},
        {"body": "ok", "author_kind": "robot"},
        {"body": "ok", "author_kind": "user", "severity": "fatal"},
        {"body": "ok", "author_kind": "user", "line": 3},  # line needs a path
        {"body": "ok", "author_kind": "user", "line": 0, "path": "a.txt"},
        {"body": "ok", "author_kind": "user", "path": "/etc/passwd"},
        {"body": "ok", "author_kind": "user", "path": "../outside.txt"},
    ]
    for kwargs in bad_calls:
        body = kwargs.pop("body")
        with _expect(INVALID_PARAMS):
            env.service.comment(submission_id, body, **kwargs)
    conn = open_state_db(env.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM review_comments").fetchone()[0] == 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# A15–A22 · rounds, cap, abandon
# ---------------------------------------------------------------------------


def test_changes_requested_opens_the_next_round(env: Env) -> None:
    """A15: `changes_requested` → new commits → round 2, and the delta is previous..new."""
    _work(env, "first.txt", "first\n")
    submission_id = _submit(env)
    first = env.service.diff(submission_id)
    assert first.available is True
    env.service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")

    new_head = _work(env, "second.txt", "second\n")
    result = env.service.resubmit(submission_id)

    assert result.submission.state == IN_REVIEW
    assert result.round.round_no == 2
    assert result.submission.head_sha != new_head  # squashed, not the WIP commit itself
    rounds = env.service.rounds(submission_id)
    assert [item.round_no for item in rounds] == [1, 2]
    assert rounds[0].state == "decided" and rounds[1].state == "open"
    assert rounds[0].head_sha == first.head_sha
    assert rounds[1].head_sha == result.submission.head_sha

    delta = env.service.diff(submission_id, round_no=2)
    assert delta.available is True
    assert delta.base_sha == rounds[0].head_sha
    assert delta.head_sha == rounds[1].head_sha
    assert delta.stat is not None and delta.stat.files_changed == 1
    assert "second.txt" in (delta.patch or "")
    assert "first.txt" not in (delta.patch or ""), "the delta is not the whole submission"
    assert any(name == "review.round_started" for name, _ in env.events)


def test_resubmit_without_new_commits_is_refused(env: Env) -> None:
    """A16: no new commits → `INVALID_PARAMS`; the submission stays `changes_requested`."""
    _work(env)
    submission_id = _submit(env)
    env.service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
    with _expect(INVALID_PARAMS):
        env.service.resubmit(submission_id)
    stored = env.store.get(submission_id)
    assert stored is not None and stored.state == CHANGES_REQUESTED
    assert len(env.service.rounds(submission_id)) == 1


def test_resubmit_after_a_rebase_adopts_the_new_base(env: Env) -> None:
    """A17: a rebased branch (new main is an ancestor) adopts main's head as the base."""
    _work(env)
    submission_id = _submit(env)
    env.service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
    # main moves forward, then the worker rebases its branch onto the new main.
    _commit(env.repo, "main.txt", "main\n", "main moves")
    new_main = _head(env.repo)
    _git("rebase", "-q", "main", cwd=env.checkout)
    _work(env, "after-rebase.txt", "x\n")

    result = env.service.resubmit(submission_id)
    assert result.submission.base_sha == new_main
    assert result.round.base_sha == new_main
    assert _count(env.repo, f"{new_main}..{result.submission.head_sha}") == 1


def test_round_cap_rejects_after_ten_rounds(env: Env) -> None:
    """A18: ten rounds is the cap — resubmitting again is `rejected` with `ROUNDS_EXCEEDED`."""
    _work(env)
    submission_id = _submit(env)
    for round_no in range(2, ROUND_CAP + 1):
        env.service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
        _work(env, f"round-{round_no}.txt", f"{round_no}\n")
        result = env.service.resubmit(submission_id)
        assert result.round.round_no == round_no
        assert result.submission.state == IN_REVIEW

    env.service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
    _work(env, "round-11.txt", "eleven\n")
    capped = env.service.resubmit(submission_id)

    assert capped.submission.state == REJECTED
    assert capped.squashed is False
    assert len(env.service.rounds(submission_id)) == ROUND_CAP, "round 11 must not exist"
    conn = open_state_db(env.db_path)
    try:
        row = conn.execute(
            "SELECT payload_json FROM audit_log WHERE action = 'submission.rejected'"
            " AND subject = ?",
            (submission_id,),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None and ROUNDS_EXCEEDED in str(row[0])
    assert any(
        name == "submission.rejected" and payload.get("reason") == ROUNDS_EXCEEDED
        for name, payload in env.events
    )


def test_round_cap_override_is_audited(env: Env) -> None:
    """A19: an override needs a reason and an actor, and writes one audit row."""
    _work(env)
    submission_id = _submit(env)
    for round_no in range(2, ROUND_CAP + 1):
        env.service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
        _work(env, f"r{round_no}.txt", f"{round_no}\n")
        env.service.resubmit(submission_id)
    env.service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
    _work(env, "r11.txt", "eleven\n")

    with _expect(INVALID_PARAMS):  # no reason
        env.service.resubmit(submission_id, override_cap=True)
    with _expect(INVALID_PARAMS):  # no actor
        env.service.resubmit(submission_id, override_cap=True, override_reason="hotfix")

    result = env.service.resubmit(
        submission_id, override_cap=True, override_reason="security hotfix", actor="human:me"
    )
    assert result.round.round_no == ROUND_CAP + 1
    assert result.submission.state == IN_REVIEW
    conn = open_state_db(env.db_path)
    try:
        rows = conn.execute(
            "SELECT payload_json FROM audit_log WHERE action = 'review.round_cap_override'"
            " AND subject = ?",
            (submission_id,),
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 1
    assert "security hotfix" in str(rows[0][0])


def test_rejected_is_terminal(env: Env) -> None:
    """A20: `rejected` accepts no resubmit and no further decision."""
    _work(env)
    submission_id = _submit(env)
    env.service.decide(submission_id, REJECTED, decided_by="human:me")
    _work(env, "later.txt", "later\n")
    with _expect(WORKTREE_CONFLICT):
        env.service.resubmit(submission_id)
    with _expect(WORKTREE_CONFLICT):
        env.service.decide(submission_id, ACCEPTED, decided_by="human:me")
    with _expect(WORKTREE_CONFLICT):
        env.service.abandon(submission_id)


def test_abandon_closes_the_open_round(env: Env) -> None:
    """A21: abandon moves the submission and abandons the open round; commits stay."""
    _work(env)
    submission_id = _submit(env)
    branch_tip = env.base_sha
    abandoned = env.service.abandon(submission_id)
    assert abandoned.state == "abandoned"
    rounds = env.service.rounds(submission_id)
    assert rounds[0].state == "abandoned"
    assert env.base_sha == branch_tip, "abandon never deletes the branch or its commits"
    assert any(name == "submission.abandoned" for name, _ in env.events)


def test_abandon_is_idempotent_and_refuses_accepted(env: Env) -> None:
    """A21: abandoning twice is a no-op; abandoning an accepted submission is refused."""
    _work(env)
    first = _submit(env)
    env.service.abandon(first)
    again = env.service.abandon(first)
    assert again.state == "abandoned"
    assert len([name for name, _ in env.events if name == "submission.abandoned"]) == 1

    _work(env, "next.txt", "next\n")
    second = _submit(env, title="Second")
    env.service.decide(second, ACCEPTED, decided_by="human:me")
    with _expect(WORKTREE_CONFLICT):
        env.service.abandon(second)


def test_decision_after_the_workstream_was_abandoned_is_refused(env: Env) -> None:
    """A22: a workstream abandoned mid-review cannot be decided behind the user's back."""
    _work(env)
    submission_id = _submit(env)
    env.workstream_service.abandon(env.workstream_id)
    with _expect(WORKTREE_CONFLICT):
        env.service.decide(submission_id, ACCEPTED, decided_by="human:me")
    stored = env.store.get(submission_id)
    assert stored is not None and stored.state == OPEN


def test_abandon_for_workstream_closes_the_submission(env: Env) -> None:
    """A22: `abandon_for_workstream` is V03's hand-off point and closes the active submission."""
    _work(env)
    submission_id = _submit(env)
    closed = env.service.abandon_for_workstream(env.workstream_id)
    assert closed is not None and closed.submission_id == submission_id
    assert closed.state == "abandoned"
    assert env.service.abandon_for_workstream(env.workstream_id) is None


# ---------------------------------------------------------------------------
# A23/A24 · the database's own guarantees
# ---------------------------------------------------------------------------


def test_database_refuses_a_second_active_submission(env: Env) -> None:
    """A23: D02's partial unique index refuses a second active row — the store is bypassed."""
    _work(env)
    submission_id = _submit(env)
    stored = env.store.get(submission_id)
    assert stored is not None
    with pytest.raises(Exception) as caught:  # sqlite3.IntegrityError, from SQLite itself
        _raw_exec(
            env.db_path,
            "INSERT INTO submissions (submission_id, repo_id, workstream_id, bot_id, head_sha,"
            " base_sha, title, body, state, created_at, updated_at)"
            " VALUES ('sub_01J8ZZZZZZZZZZZZZZZZZZZZ', ?, ?, ?, ?, ?, 'dup', NULL, 'open', 1, 1)",
            (
                stored.repo_id,
                stored.workstream_id,
                stored.bot_id,
                stored.head_sha,
                stored.base_sha,
            ),
        )
    assert "UNIQUE" in str(caught.value)
    assert (
        _raw_count(
            env.db_path,
            "SELECT COUNT(*) FROM submissions WHERE workstream_id = ?",
            (env.workstream_id,),
        )
        == 1
    )


def test_store_refuses_a_second_active_submission(env: Env) -> None:
    """A23: the store's `BEGIN IMMEDIATE` pre-check answers `BUSY` (injection #1 target)."""
    _work(env)
    stored_id = _submit(env)
    stored = env.store.get(stored_id)
    assert stored is not None
    with pytest.raises(domain_submissions.SubmissionStateError) as caught:
        env.store.insert(
            submission_id=new_submission_id(),
            repo_id=env.repo_id,
            workstream_id=env.workstream_id,
            bot_id=env.bot_id,
            head_sha=stored.head_sha,
            base_sha=stored.base_sha,
            title="second",
            body=None,
            state=OPEN,
            round_id="rnd_second_1",
            stat=SubmissionStats(0, 0, 0),
            now=4000.0,
        )
    assert caught.value.code == BUSY


def test_database_alone_does_not_cap_rounds(env: Env) -> None:
    """The cap is not in SQLite (spec §8 #2): round 11 is storable — hence the store guard."""
    _work(env)
    submission_id = _submit(env)
    _raw_exec(
        env.db_path,
        "INSERT INTO review_rounds (round_id, submission_id, round_no, state, started_at)"
        " VALUES ('rnd_manual_11', ?, 11, 'open', 1)",
        (submission_id,),
    )
    assert (
        _raw_count(
            env.db_path,
            "SELECT COUNT(*) FROM review_rounds WHERE submission_id = ? AND round_no = 11",
            (submission_id,),
        )
        == 1
    )


def test_database_refuses_a_duplicate_round_number(env: Env) -> None:
    """A24: `review_rounds_submission_round` refuses two round 1 rows (the DB unique index)."""
    _work(env)
    submission_id = _submit(env)
    with pytest.raises(Exception) as caught:
        _raw_exec(
            env.db_path,
            "INSERT INTO review_rounds (round_id, submission_id, round_no, state, started_at)"
            " VALUES ('rnd_duplicate_1', ?, 1, 'open', 1)",
            (submission_id,),
        )
    assert "UNIQUE" in str(caught.value)


# ---------------------------------------------------------------------------
# A25–A28 · review policy
# ---------------------------------------------------------------------------


def _set_policy(env: Env, policy: ReviewPolicy, protected: tuple[str, ...] | None = None) -> None:
    """Rewrite the repo's review policy (and optionally its protected list) through V01's store."""
    bound = env.bindings.get(env.repo_id)
    assert bound is not None
    env.bindings.bind(
        bound.repo,
        binding=RepoBinding(),
        review_policy=policy,
        protected_paths=protected,
    )


def test_policy_reports_each_gate(env: Env) -> None:
    """A25: all four doc-19 §4 gates are present, and each failing one names its blocker."""
    _work(env, "src/app.py", "x\n")
    submission_id = _submit(env)
    verdict = env.service.policy(submission_id)

    assert [gate.name for gate in verdict.gates] == list(POLICY_GATES)
    assert verdict.configured == ReviewPolicy.AUTO.value
    assert verdict.auto_allowed is False
    assert verdict.blocker_codes() == ("NO_REVIEW_DECISION",)
    assert verdict.effective == ReviewPolicy.AUTO.value

    env.service.decide(submission_id, ACCEPTED, decided_by="human:me")
    accepted = env.service.policy(submission_id)
    assert accepted.auto_allowed is True
    assert accepted.blocker_codes() == ()
    assert all(gate.ok for gate in accepted.gates)
    assert accepted.reviewer_bot_id == env.maintainer_id


def test_policy_auto_allowed_when_every_gate_passes(env: Env) -> None:
    """A25: the positive case — every gate's `detail` is empty and `auto_allowed` is true."""
    _work(env, "src/app.py", "x\n")
    submission_id = _submit(env)
    env.service.decide(submission_id, ACCEPTED, decided_by="human:me")
    verdict = env.service.policy(submission_id)
    for gate in verdict.gates:
        assert gate.ok is True, gate
        assert gate.detail == ""
    assert verdict.auto_allowed is True


def test_policy_downgrades_auto_to_assisted(env: Env) -> None:
    """A26: worker above L1, or a protected path touched, downgrades `auto` → `assisted`."""
    _work(env, "src/app.py", "x\n")
    submission_id = _submit(env)
    env.bots.set_permission(env.bot_id, "L2")
    by_permission = env.service.policy(submission_id)
    assert by_permission.effective == ReviewPolicy.ASSISTED.value
    assert by_permission.gate("worker_permission") is not None
    assert "WORKER_PERMISSION_TOO_HIGH" in by_permission.blocker_codes()

    env.bots.set_permission(env.bot_id, "L1")
    _work(env, ".github/workflows/ci.yml", "on: push\n")
    # The protected file is in the WIP commit, so a new submission must carry it.
    env.service.abandon(submission_id)
    protected_id = _submit(env, title="Touches CI")
    by_path = env.service.policy(protected_id)
    assert by_path.effective == ReviewPolicy.ASSISTED.value
    # The path gate is closed **and** no decision exists yet: both are reported, in gate order.
    assert by_path.blocker_codes() == ("PROTECTED_PATH_TOUCHED", "NO_REVIEW_DECISION")
    gate = by_path.gate("protected_paths")
    assert gate is not None and gate.ok is False
    assert ".github/workflows/ci.yml" in gate.detail


def test_policy_is_manual_without_a_reviewer(env: Env) -> None:
    """A26: no maintainer Bot → `manual` + `NO_REVIEWER`; the worker is `REVIEWER_IS_WORKER`."""
    _work(env, "src/app.py", "x\n")
    submission_id = _submit(env)
    env.service.decide(submission_id, ACCEPTED, decided_by="human:me")

    env.reviewer.bot_id = None
    no_reviewer = env.service.policy(submission_id)
    assert no_reviewer.effective == ReviewPolicy.MANUAL.value
    assert no_reviewer.auto_allowed is False
    assert no_reviewer.blocker_codes() == ("NO_REVIEWER",)

    env.reviewer.bot_id = env.bot_id  # the worker cannot review its own work
    self_review = env.service.policy(submission_id)
    assert self_review.effective == ReviewPolicy.MANUAL.value
    assert "REVIEWER_IS_WORKER" in self_review.blocker_codes()

    env.reviewer.bot_id = env.maintainer_id
    env.reviewer.deleted = True
    tombstones = env.service.policy(submission_id)
    assert tombstones.effective == ReviewPolicy.MANUAL.value
    assert "NO_REVIEWER" in tombstones.blocker_codes()


def test_policy_manual_mode_is_reported_as_data(env: Env) -> None:
    """A26 (B32): a repo configured `manual` stays `manual` even when all four gates pass."""
    _work(env, "src/app.py", "x\n")
    submission_id = _submit(env)
    env.service.decide(submission_id, ACCEPTED, decided_by="human:me")
    _set_policy(env, ReviewPolicy.MANUAL)
    verdict = env.service.policy(submission_id)
    assert verdict.configured == ReviewPolicy.MANUAL.value
    assert verdict.effective == ReviewPolicy.MANUAL.value
    assert verdict.auto_allowed is False
    assert all(gate.ok for gate in verdict.gates)


def test_policy_reports_decision_and_main_moved(env: Env) -> None:
    """A25 (B35–B37): no decision / not accepted / main moved each produce their own blocker."""
    _work(env, "src/app.py", "x\n")
    submission_id = _submit(env)
    verdict = env.service.policy(submission_id)
    assert "NO_REVIEW_DECISION" in verdict.blocker_codes()

    # `changes_requested` then `accepted` is the real path (one decision per round).
    env.service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
    changed = env.service.policy(submission_id)
    assert "DECISION_NOT_ACCEPTED" in changed.blocker_codes()
    _work(env, "next.txt", "next\n")
    env.service.resubmit(submission_id)
    env.service.decide(submission_id, ACCEPTED, decided_by="human:me")
    _commit(env.repo, "moved.txt", "moved\n", "main moves after the base")
    moved = env.service.policy(submission_id)
    assert "MAIN_MOVED" in moved.blocker_codes()
    gate = moved.gate("main_unchanged")
    assert gate is not None and gate.ok is False and gate.detail


def test_protected_path_matcher() -> None:
    """A28 (B44): doc 19 §4's default list, matched and not matched by the documented cases."""
    hits = (
        "LICENSE",
        "LICENSE.md",
        "NOTICE",
        "migrations/001_init.sql",
        "a/b/c.pem",
        "certs/server.key",
        "src/secrets/token.txt",
        ".env",
        ".env.local",
        ".github/workflows/ci.yml",
        ".github/actions/build/action.yml",
        "release/notes.md",
        "scripts/release.sh",
        "LICENSE/anything",
    )
    misses = (
        "license",
        "LICENSEX",
        "src/main.py",
        "scripts/build.sh",
        "docs/README.md",
        "env.example",
        ".github/ISSUE_TEMPLATE.md",
        "src/keys/server.pem.bak",
    )
    for path in hits:
        assert any(protected_path_matches(pattern, path) for pattern in DEFAULT_PROTECTED), path
    for path in misses:
        assert not any(protected_path_matches(pattern, path) for pattern in DEFAULT_PROTECTED), path
    assert protected_paths_touched(
        ["src/a.py", "LICENSE", "NOTICE", "LICENSE"], DEFAULT_PROTECTED
    ) == (
        "LICENSE",
        "NOTICE",
    )
    # Absolute and traversing paths are never "protected" — they are not repo-relative names.
    assert protected_path_matches("**/*.pem", "/etc/ssl/x.pem") is False
    assert protected_path_matches("LICENSE", "") is False


def test_review_vocabulary_parity_with_review_store(env: Env) -> None:
    """A27: the flow store refuses exactly what D04a's `ReviewStore` refuses (one vocabulary)."""
    _work(env)
    submission_id = _submit(env)
    store = env.store
    record = store.get(submission_id)
    assert record is not None
    first_round = store.rounds(submission_id)[0]

    with pytest.raises(domain_submissions.SubmissionStateError) as flow_error:
        store.decide(submission_id, "approve", decided_by="human:me", body=None, now=1.0)
    with ReviewStore(env.db_path) as review, pytest.raises(Exception) as review_error:
        review.decide(first_round.round_id, "approve", decided_by="human:me")
    assert flow_error.value.code == INVALID_PARAMS
    assert "INVALID_PARAMS" in str(review_error.value)
    assert set(REVIEW_DECISIONS) == {"accepted", "changes_requested", "rejected"}
    assert frozenset({"user", "bot", "system"}) == REVIEW_AUTHOR_KINDS
    assert frozenset({"info", "warning", "blocking"}) == REVIEW_SEVERITIES


# ---------------------------------------------------------------------------
# A29 · diffs
# ---------------------------------------------------------------------------


def test_submission_diff_and_round_delta(env: Env) -> None:
    """A29: the submission diff is base..head; round 2's delta is the previous head..new head."""
    _work(env, "one.txt", "one\n")
    submission_id = _submit(env)
    stored = env.store.get(submission_id)
    assert stored is not None
    full = env.service.diff(submission_id)
    assert full.available is True
    assert full.base_sha == stored.base_sha
    assert full.head_sha == stored.head_sha
    assert full.stat is not None and full.stat.files_changed == 1
    assert "one.txt" in (full.patch or "")
    round_one = env.service.diff(submission_id, round_no=1)
    assert round_one.available is True
    assert round_one.patch == full.patch

    env.service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
    _work(env, "two.txt", "two\n")
    env.service.resubmit(submission_id)
    delta = env.service.diff(submission_id, round_no=2)
    assert delta.available is True
    assert delta.stat is not None and delta.stat.files_changed == 1
    assert "two.txt" in (delta.patch or "")
    assert "one.txt" not in (delta.patch or "")


def test_round_delta_is_unavailable_without_a_ledger_row(env: Env) -> None:
    """A29 (B43): a round with no ledger row reports `available=False` plus a reason, no guess."""
    _work(env)
    submission_id = _submit(env)
    env.service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
    _work(env, "next.txt", "next\n")
    env.service.resubmit(submission_id)
    # Drop round 2's ledger row: the head it reviewed is genuinely unknown now.
    _raw_exec(
        env.db_path,
        "DELETE FROM audit_log WHERE action = 'review.round_started' AND subject LIKE ?",
        ("rnd_%_2",),
    )
    delta = env.service.diff(submission_id, round_no=2)
    assert delta.available is False
    assert delta.reason == "the previous round's head is not recorded"
    assert delta.patch is None and delta.stat is None


def test_diff_rejects_an_unknown_round(env: Env) -> None:
    """A29: an unknown round number is `INVALID_PARAMS` (not an empty diff)."""
    _work(env)
    submission_id = _submit(env)
    for bad in (0, -1, 99, "2", True):
        with _expect(INVALID_PARAMS):
            env.service.diff(submission_id, round_no=bad)


# ---------------------------------------------------------------------------
# A30/A31 · hygiene of errors, events and the frozen vocabulary
# ---------------------------------------------------------------------------


def test_errors_and_events_do_not_leak_absolute_paths(env: Env) -> None:
    """A30: no message and no event payload contains the state root or the repo path (05 §4.2)."""
    _work(env)
    submission_id = _submit(env)
    env.service.comment(submission_id, "ok", author_kind="user")
    env.service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
    failures: list[Callable[[], object]] = [
        lambda: env.service.submit(SubmitRequest(workstream_id=env.workstream_id, title="x")),
        lambda: env.service.detail("sub_" + "Z" * 26),
        lambda: env.service.diff(submission_id, round_no=42),
        lambda: env.service.comment(submission_id, "", author_kind="user"),
    ]
    messages: list[str] = []
    for call in failures:
        with pytest.raises(SubmissionServiceError) as caught:
            call()
        messages.append(caught.value.message)

    state_root = str(paths.state_root())
    repo_path = str(env.repo)
    for message in messages:
        assert state_root not in message
        assert repo_path not in message
        assert "/" not in message
    for name, payload in env.events:
        assert "." in name
        blob = repr(payload)
        assert state_root not in blob
        assert repo_path not in blob
        # A review anchor may name a file, but only repo-relatively (never an absolute path).
        anchor = payload.get("path")
        assert anchor is None or (isinstance(anchor, str) and not anchor.startswith("/"))


def test_every_code_this_slice_emits_is_registered() -> None:
    """A31: the slice answers with 07 §1.3 codes only — no invented code, no `POLICY_*` leak."""
    from postel_studio.api import errors

    # `ROUNDS_EXCEEDED` is policy **data** (the cap reason), not an error code: it is excluded by
    # name, the same way V03's test excludes nothing but names the codes it expects.
    data_named = {"ROUNDS_EXCEEDED"}
    domain_codes = {
        value
        for name, value in vars(domain_submissions).items()
        if name.isupper() and isinstance(value, str) and value == name and value not in data_named
    }
    service_codes = {
        value
        for name, value in vars(service_module).items()
        if name.isupper() and isinstance(value, str) and value == name and value not in data_named
    }
    emitted = domain_codes | service_codes
    assert emitted, "no codes found — the constants moved and this test stopped checking"
    unregistered = sorted(emitted - set(errors.ERROR_TEXT))
    assert unregistered == [], f"codes outside the 07 §1.3 table: {unregistered}"
    # The policy vocabulary is data, not errors: it must NOT reuse 07 §1.3 names.
    assert {"PROTECTED_PATH_TOUCHED", "MAIN_MOVED", "NO_REVIEW_DECISION"} == set(
        POLICY_BLOCKER_CODES
    ) & {"PROTECTED_PATH_TOUCHED", "MAIN_MOVED", "NO_REVIEW_DECISION"}
    assert not (POLICY_BLOCKER_CODES & set(errors.ERROR_TEXT))
    assert ROUNDS_EXCEEDED not in errors.ERROR_TEXT, "the cap reason is not an error code"


def test_typed_results_are_immutable() -> None:
    """A31: the service hands frozen values to D04b: nobody can mutate a result on the way out."""
    assert SubmitRequest.__dataclass_params__.frozen  # type: ignore[attr-defined]
    assert SubmissionStats.__dataclass_params__.frozen  # type: ignore[attr-defined]
    record = SubmissionRecord(
        submission_id=new_submission_id(),
        repo_id="0123456789ab",
        workstream_id=new_workstream_id(),
        bot_id="bot_x",
        head_sha="0" * 40,
        base_sha="0" * 40,
        title="t",
        body=None,
        state=OPEN,
        created_at=1.0,
        updated_at=2.0,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        record.state = "accepted"  # type: ignore[misc]


def test_submission_state_machine_is_closed() -> None:
    """A31 (pure): doc 19 §3's seven states, the transition table, and the active set."""
    assert SUBMISSION_STATES == (
        "open",
        "in_review",
        "changes_requested",
        "accepted",
        "merged",
        "rejected",
        "abandoned",
    )
    assert frozenset({"open", "in_review", "changes_requested"}) == SUBMISSION_ACTIVE
    assert frozenset({"merged", "rejected", "abandoned"}) == SUBMISSION_TERMINAL
    assert SUBMISSION_TRANSITIONS["accepted"] == frozenset({"merged"})
    for terminal in SUBMISSION_TERMINAL:
        assert submission_transition_ok(terminal, "open") is False
    assert submission_transition_ok("open", "in_review") is True
    assert submission_transition_ok("changes_requested", "in_review") is True
    assert submission_transition_ok("open", "merged") is False, "only V05 may merge"
    assert submission_transition_ok("nonsense", "open") is False


def test_submission_id_normalisation_is_case_insensitive() -> None:
    """A31 (pure): `sub_` + ULID, either case, normalises to one canonical row id."""
    identifier = new_submission_id()
    assert is_submission_id(identifier)
    assert is_submission_id(identifier.lower())
    assert normalize_submission_id(identifier.lower()) == identifier
    assert normalize_submission_id("sub_" + "I" * 26) is None  # I is not Crockford
    assert normalize_submission_id("") is None
    assert normalize_submission_id("ws_" + "A" * 26) is None


def test_round_cap_and_comment_rules_are_pure() -> None:
    """A31 (pure): the cap arithmetic and the comment validator answer without IO."""
    assert round_cap_reached(ROUND_CAP) is False
    assert round_cap_reached(ROUND_CAP + 1) is True
    assert round_cap_reached("11") is False
    assert review_comment_error_code(body="ok", author_kind="user") is None
    assert review_comment_error_code(body="ok", author_kind="system", severity="blocking") is None
    assert review_comment_error_code(body="ok", author_kind="user", path="a/b.py", line=9) is None
    assert review_comment_error_code(body="", author_kind="user") == INVALID_PARAMS
    assert review_comment_error_code(body="ok", author_kind=None) == INVALID_PARAMS


# ---------------------------------------------------------------------------
# Additional boundary rows (§4 B5/B7/B8/B10/B13/B14/B23/B27/B28)
# ---------------------------------------------------------------------------


def test_store_read_helpers(env: Env) -> None:
    """B13/B14/B43: rounds, open rounds, decisions, the cap flag and the stat snapshot."""
    assert env.store.get(new_submission_id()) is None
    assert env.store.active_for_workstream(env.workstream_id) is None
    assert env.store.rounds(new_submission_id()) == []
    assert env.store.cap_reached(new_submission_id()) is False
    assert env.store.stats(new_submission_id()) is None

    _work(env)
    submission_id = _submit(env)
    rounds = env.store.rounds(submission_id)
    assert [item.round_no for item in rounds] == [1]
    assert env.store.open_rounds(submission_id) == rounds
    assert env.store.decisions(rounds[0].round_id) == []
    assert env.store.latest_decision(submission_id) is None
    stat = env.store.stats(submission_id)
    assert stat is not None and stat.files_changed == 1
    assert env.store.comments(rounds[0].round_id) == []

    env.service.decide(submission_id, ACCEPTED, decided_by="human:me", body="ok")
    decided = env.store.rounds(submission_id)[0]
    assert env.store.open_rounds(submission_id) == []
    decisions = env.store.decisions(decided.round_id)
    assert len(decisions) == 1
    decision_id, decision, decided_by, body = decisions[0]
    assert decision == ACCEPTED and decided_by == "human:me" and body == "ok"
    assert decision_id.startswith("dec_")
    assert env.store.latest_decision(submission_id) == ACCEPTED


def test_store_refuses_a_row_that_is_not_born_open(env: Env) -> None:
    """B27/B28: the store refuses an unknown or non-`open` initial state, and missing parents."""
    with pytest.raises(domain_submissions.SubmissionStateError) as unknown:
        env.store.insert(
            submission_id=new_submission_id(),
            repo_id=env.repo_id,
            workstream_id=env.workstream_id,
            bot_id=env.bot_id,
            head_sha="0" * 40,
            base_sha="0" * 40,
            title="t",
            body=None,
            state="not_a_state",
            round_id="rnd_x_1",
            stat=SubmissionStats(0, 0, 0),
            now=1.0,
        )
    assert unknown.value.code == INVALID_PARAMS

    with pytest.raises(domain_submissions.SubmissionStateError) as not_open:
        env.store.insert(
            submission_id=new_submission_id(),
            repo_id=env.repo_id,
            workstream_id=env.workstream_id,
            bot_id=env.bot_id,
            head_sha="0" * 40,
            base_sha="0" * 40,
            title="t",
            body=None,
            state=ACCEPTED,
            round_id="rnd_y_1",
            stat=SubmissionStats(0, 0, 0),
            now=1.0,
        )
    assert not_open.value.code == INVALID_PARAMS

    with pytest.raises(domain_submissions.SubmissionStateError) as no_parent:
        env.store.insert(
            submission_id=new_submission_id(),
            repo_id="0123456789ab",
            workstream_id=env.workstream_id,
            bot_id=env.bot_id,
            head_sha="0" * 40,
            base_sha="0" * 40,
            title="t",
            body=None,
            state=OPEN,
            round_id="rnd_z_1",
            stat=SubmissionStats(0, 0, 0),
            now=1.0,
        )
    assert no_parent.value.code == "REPO_NOT_BOUND"
    assert env.store.list_for_repo(env.repo_id) == []


def test_store_abandonment_refuses_unknown_and_terminal(env: Env) -> None:
    """B23: abandoning an unknown id is `INVALID_PARAMS`; a decided submission is history."""
    with pytest.raises(domain_submissions.SubmissionStateError) as missing:
        env.store.abandonment(new_submission_id(), now=1.0)
    assert missing.value.code == INVALID_PARAMS
    _work(env)
    submission_id = _submit(env)
    env.service.decide(submission_id, REJECTED, decided_by="human:me")
    with pytest.raises(domain_submissions.SubmissionStateError) as terminal:
        env.store.abandonment(submission_id, now=1.0)
    assert terminal.value.code == WORKTREE_CONFLICT


def test_service_rejects_unknown_ids(env: Env) -> None:
    """B7/B10: every read/write entry point answers `INVALID_PARAMS` for a malformed/unknown id."""
    unknown = new_submission_id()
    assert env.service.get(unknown) is None
    assert env.service.get("nonsense") is None
    assert env.service.list_for_repo(env.repo_id) == []
    assert env.service.active_for_workstream(new_workstream_id()) is None
    calls: list[Callable[[], object]] = [
        lambda: env.service.detail(unknown),
        lambda: env.service.rounds(unknown),
        lambda: env.service.diff(unknown),
        lambda: env.service.policy(unknown),
        lambda: env.service.decide(unknown, ACCEPTED, decided_by="human:me"),
        lambda: env.service.abandon(unknown),
        lambda: env.service.resubmit(unknown),
        lambda: env.service.start_review(unknown),
        lambda: env.service.detail("sub_short"),
        lambda: env.service.list_for_repo("not-a-repo-id"),
    ]
    for call in calls:
        with _expect(INVALID_PARAMS):
            call()


def test_start_review_requires_a_live_reviewer(env: Env) -> None:
    """B10: an unknown or tombstoned reviewer Bot is `INVALID_PARAMS`; nothing is written."""
    _work(env)
    submission_id = _submit(env)
    with _expect(INVALID_PARAMS):
        env.service.start_review(submission_id, reviewer_bot_id="bot_" + "Z" * 26)
    with _expect(INVALID_PARAMS):
        env.service.start_review(submission_id, reviewer_bot_id="")
    env.bots.tombstone(env.maintainer_id)
    with _expect(INVALID_PARAMS):
        env.service.start_review(submission_id, reviewer_bot_id=env.maintainer_id)
    stored = env.store.get(submission_id)
    assert stored is not None and stored.state == OPEN


def test_comment_targets_an_explicit_round_and_validates_the_bot(env: Env) -> None:
    """B13: `round_no` names the round to comment on; a bad author Bot id is refused."""
    _work(env, "one.txt", "one\n")
    submission_id = _submit(env)
    env.service.decide(submission_id, CHANGES_REQUESTED, decided_by="human:me")
    _work(env, "two.txt", "two\n")
    env.service.resubmit(submission_id)

    on_round_two = env.service.comment(
        submission_id, "about round 2", author_kind="user", round_no=2
    )
    assert on_round_two.round_no == 2
    # Round 1 is closed: naming it explicitly does not bypass the "open round only" rule.
    with _expect(WORKTREE_CONFLICT):
        env.service.comment(submission_id, "about round 1", author_kind="user", round_no=1)
    with _expect(WORKTREE_CONFLICT):
        env.service.comment(submission_id, "x", author_kind="user", round_no=99)
    with _expect(INVALID_PARAMS):
        env.service.comment(submission_id, "x", author_kind="bot", bot_id="")


def test_resubmit_outside_changes_requested_is_refused(env: Env) -> None:
    """B15/B21: resubmit from `open`/`in_review`/`rejected` is `WORKTREE_CONFLICT`."""
    _work(env)
    submission_id = _submit(env)
    with _expect(WORKTREE_CONFLICT):
        env.service.resubmit(submission_id)
    env.service.decide(submission_id, REJECTED, decided_by="human:me")
    _work(env, "more.txt", "more\n")
    with _expect(WORKTREE_CONFLICT):
        env.service.resubmit(submission_id)


def test_submit_refuses_a_repo_that_is_no_longer_a_checkout(env: Env) -> None:
    """B12: the bound path stopped being a git repository → `REPO_NOT_BOUND`, nothing written."""
    import shutil

    _work(env)
    shutil.rmtree(env.repo / ".git")
    with _expect("REPO_NOT_BOUND"):
        env.service.submit(SubmitRequest(workstream_id=env.workstream_id, title="gone"))
    assert env.store.list_for_repo(env.repo_id) == []


def test_comment_body_limit_and_details_after_abandon(env: Env) -> None:
    """B22: the detail view of an abandoned submission still lists its (abandoned) round."""
    _work(env)
    submission_id = _submit(env)
    env.service.comment(submission_id, "looks fine", author_kind="user", severity="info")
    env.service.abandon(submission_id)
    detail = env.service.detail(submission_id)
    assert detail.submission.state == "abandoned"
    assert [item.state for item in detail.rounds] == ["abandoned"]
    assert [item.body for item in detail.comments[0][1]] == ["looks fine"]
    assert detail.stat is not None


# ---------------------------------------------------------------------------
# A32 · the whole loop on a real repository
# ---------------------------------------------------------------------------


def test_full_review_trace(env: Env) -> None:
    """A32: submit → round 1 → changes_requested → new head → round 2 → accepted.

    The trace also pins the two facts U05 relies on: round 2's delta is the incremental diff, and
    the policy verdict flips from "blocked: no decision" to "auto allowed" only after the accept.
    """
    base = env.base_sha
    _work(env, "src/feature.py", "def feature():\n    return 1\n")
    submitted = env.service.submit(
        SubmitRequest(workstream_id=env.workstream_id, title="Add feature", body="first cut")
    )
    submission_id = submitted.submission.submission_id
    assert submitted.round.round_no == 1
    assert submitted.submission.base_sha == base

    env.service.start_review(submission_id, reviewer_bot_id=env.maintainer_id)
    env.service.comment(
        submission_id,
        "needs a test",
        author_kind="bot",
        bot_id=env.maintainer_id,
        path="src/feature.py",
        line=1,
    )
    first = env.service.decide(
        submission_id, CHANGES_REQUESTED, decided_by=env.maintainer_id, body="please add tests"
    )
    assert first.submission.state == CHANGES_REQUESTED

    new_head = _work(env, "tests/test_feature.py", "def test_feature():\n    assert 1\n")
    second = env.service.resubmit(submission_id)
    assert second.round.round_no == 2
    assert second.submission.state == IN_REVIEW
    assert new_head != second.submission.head_sha  # squashed
    assert _count(env.repo, f"{base}..{second.submission.head_sha}") == 1

    rounds = env.service.rounds(submission_id)
    delta = env.service.diff(submission_id, round_no=2)
    assert delta.available is True
    assert delta.base_sha == rounds[0].head_sha
    assert "tests/test_feature.py" in (delta.patch or "")
    assert "src/feature.py" not in (delta.patch or "")

    before = env.service.policy(submission_id)
    assert before.auto_allowed is False
    # Round 1 was decided `changes_requested`; round 2 is under review, so the latest decision is
    # still "not accepted" — the gate reports the truth rather than "no decision".
    assert before.blocker_codes() == ("DECISION_NOT_ACCEPTED",)

    final = env.service.decide(submission_id, ACCEPTED, decided_by=env.maintainer_id, body="lgtm")
    assert final.submission.state == ACCEPTED
    assert final.round.round_no == 2

    after = env.service.policy(submission_id)
    assert after.auto_allowed is True
    assert after.effective == ReviewPolicy.AUTO.value

    detail = env.service.detail(submission_id)
    assert [item.round_no for item in detail.rounds] == [1, 2]
    assert [item.decision for item in detail.rounds] == [CHANGES_REQUESTED, ACCEPTED]
    assert detail.stat is not None and detail.stat.files_changed == 1
    names = [name for name, _ in env.events]
    for expected in ("submission.created", "review.comment_added", "review.decided"):
        assert expected in names
    assert names.count("review.round_started") == 1, "exactly one new round was opened"
    assert any(gate.name == "protected_paths" and gate.ok for gate in after.gates)
