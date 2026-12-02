"""D04b · `worktree.*` / `workstream.*` / `submission.*` / `review.*` / `submission.integrate`.

Real behaviour first: a real git repository created by the real executable, a real SQLite state DB
under an isolated `POSTEL_HOME`, the worker's checkout from **V02's real provider** (`git worktree
add`), the workstream from **V03's real service**, the submission/rounds from **V04's real service**
and the integration from **V05's real service**. The handlers under test are the real ones; no
service is mocked. The only stand-ins are two declared seams:

* `RecordingLegacy` — the shipped S7 worktree handler, recorded instead of run, because the claim
  under test is "`purpose:"main"` delegates **byte-identically**" (S7's own behaviour is covered by
  `tests/test_worktree.py`);
* `NoMaintainerRoster` — the production reviewer seam (D04b Q4), imported, not re-implemented.

Two claims are unique to this slice and get reverse injections (`tests/test_reverse_checks.py`):

- ``test_submission_list_counts_and_state_filter`` — `submission.list` answers the service's real
  rows (D04b #2);
- ``test_worktree_reset_requires_confirm_and_classifies_dirty_and_leased`` — the lease refusal is
  the registered `WORKTREE_BUSY`, not the coarse `WORKTREE_CONFLICT` (D04b #4).
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from postel_studio.api import frames
from postel_studio.api.protocol_store import ProtocolStore
from postel_studio.api.submission_rpc import (
    IntegrationRpc,
    NoMaintainerRoster,
    SubmissionRpc,
)
from postel_studio.api.worktree_rpc import (
    WORKTREE_BUSY,
    WORKTREE_DIRTY,
    WORKTREE_LIMIT,
    WorkstreamRpc,
    WorktreeRpc,
)
from postel_studio.domain.models import Repo, repo_id
from postel_studio.domain.repos import RepoBinding, ReviewPolicy
from postel_studio.domain.submissions import ACCEPTED, CHANGES_REQUESTED
from postel_studio.gitops.worktree_provider import AcquireRequest as AcquisitionRequest
from postel_studio.gitops.worktree_provider import WorktreeProvider
from postel_studio.integration_service import IntegrationService
from postel_studio.storage import paths
from postel_studio.storage.db import BotStore, RepoStore
from postel_studio.storage.integration_store import IntegrationStore
from postel_studio.storage.repo_bindings import RepoBindingStore
from postel_studio.storage.submission_store import SubmissionStore
from postel_studio.storage.workstream_store import WorkstreamStore
from postel_studio.storage.worktree_store import WorktreeStore
from postel_studio.submission_service import SubmissionService, SubmitRequest
from postel_studio.workstream_service import AllocationRequest, WorkstreamService

DEFAULT_PROTECTED = (
    ".github/workflows/**",
    "LICENSE",
    ".env*",
)


# ---------------------------------------------------------------------------
# Real git / SQLite scaffolding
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


def _commit(cwd: Path, name: str, content: str, message: str) -> str:
    target = cwd / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git("add", "-A", cwd=cwd)
    _git("commit", "-q", "-m", message, cwd=cwd)
    return _git("rev-parse", "HEAD", cwd=cwd).strip()


def _main_sha(repo: Path) -> str:
    return _git("rev-parse", "refs/heads/main", cwd=repo).strip()


@dataclass
class RecordingLegacy:
    """The shipped S7 handler behind `worktree.list/acquire/release`, recorded (D04b D6)."""

    calls: list[tuple[str, dict[str, object]]] = field(default_factory=list)

    def list(self, params: dict[str, object]) -> list[dict[str, object]]:
        self.calls.append(("list", dict(params)))
        return [{"repoId": params.get("repoId"), "botId": "legacy-bot"}]

    def acquire(self, params: dict[str, object]) -> dict[str, object]:
        self.calls.append(("acquire", dict(params)))
        return {"repoId": params.get("repoId"), "botId": params.get("botId"), "reused": False}

    def release(self, params: dict[str, object]) -> dict[str, object]:
        self.calls.append(("release", dict(params)))
        return {"removed": True, "path": "/state/worktrees/x"}


@dataclass
class Env:
    root: Path
    repo: Path
    repo_id: str
    bot_id: str
    maintainer_id: str
    workstream_id: str
    checkout: Path
    repos: RepoStore
    bots: BotStore
    workstreams: WorkstreamStore
    worktrees: WorktreeStore
    provider: WorktreeProvider
    submissions: SubmissionStore
    integrations: IntegrationStore
    bindings: RepoBindingStore
    workstream_service: WorkstreamService
    submission_service: SubmissionService
    integration_service: IntegrationService
    legacy: RecordingLegacy
    protocol: ProtocolStore
    worktree_rpc: WorktreeRpc
    workstream_rpc: WorkstreamRpc
    submission_rpc: SubmissionRpc
    integration_rpc: IntegrationRpc

    def close(self) -> None:
        for store in (
            self.protocol,
            self.integrations,
            self.submissions,
            self.workstreams,
            self.worktrees,
            self.bindings,
            self.bots,
            self.repos,
        ):
            store.close()


@pytest.fixture
def env(tmp_path: Path, state_home: Path) -> Iterator[Env]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git("init", "-q", "--initial-branch=main", cwd=repo)
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "base", cwd=repo)

    db_path = paths.state_db_file()
    bindings = RepoBindingStore(db_path)
    bound_id = repo_id(str(repo.resolve()))
    bindings.bind(
        Repo(
            repo_id=bound_id,
            path=str(repo.resolve()),
            origin_url=None,
            default_branch="main",
            added_at=0.0,
        ),
        binding=RepoBinding(),
        review_policy=ReviewPolicy.AUTO,
        protected_paths=DEFAULT_PROTECTED,
    )
    repos = RepoStore(db_path)
    bots = BotStore(db_path)
    identity = bots.create("builder", permission="L1")
    maintainer = bots.create("maintainer", permission="L2+")

    worktrees = WorktreeStore(db_path)
    workstreams = WorkstreamStore(db_path)
    provider = WorktreeProvider(worktrees, worktrees_root=paths.worktrees_root())
    workstream_service = WorkstreamService(workstreams, repos, worktrees=worktrees)
    allocation = workstream_service.allocate(
        AllocationRequest(repo_id=bound_id, bot_id=identity.bot_id)
    )
    acquired = provider.acquire(workstream_service.acquire_request(allocation.record.workstream_id))

    submissions = SubmissionStore(db_path)
    submission_service = SubmissionService(
        submissions,
        workstreams=workstreams,
        worktrees=worktrees,
        repos=repos,
        bindings=bindings,
        reviewers=NoMaintainerRoster(),
    )
    integrations = IntegrationStore(db_path)
    integration_service = IntegrationService(
        integrations,
        submissions=submissions,
        workstreams=workstreams,
        repos=repos,
        bindings=bindings,
        worktrees=provider,
    )
    legacy = RecordingLegacy()
    protocol_store = ProtocolStore(db_path)
    environment = Env(
        root=paths.worktrees_root(),
        repo=repo,
        repo_id=bound_id,
        bot_id=identity.bot_id,
        maintainer_id=maintainer.bot_id,
        workstream_id=allocation.record.workstream_id,
        checkout=Path(acquired.record.path),
        repos=repos,
        bots=bots,
        workstreams=workstreams,
        worktrees=worktrees,
        provider=provider,
        submissions=submissions,
        integrations=integrations,
        bindings=bindings,
        workstream_service=workstream_service,
        submission_service=submission_service,
        integration_service=integration_service,
        legacy=legacy,
        protocol=protocol_store,
        worktree_rpc=WorktreeRpc(provider, legacy, repos, bots, workstream_service),
        workstream_rpc=WorkstreamRpc(workstream_service, repos),
        submission_rpc=SubmissionRpc(submission_service, integration_service),
        integration_rpc=IntegrationRpc(integration_service),
    )
    try:
        yield environment
    finally:
        environment.close()


def _work(env: Env, name: str = "feature.txt", content: str = "one\n") -> str:
    return _commit(env.checkout, name, content, f"wip: {name}")


def _accepted(env: Env, *, title: str = "Add the feature") -> str:
    _work(env)
    submitted = env.submission_service.submit(
        SubmitRequest(workstream_id=env.workstream_id, title=title)
    )
    submission_id = submitted.submission.submission_id
    env.submission_service.decide(submission_id, ACCEPTED, decided_by="human:reviewer")
    return submission_id


def _code(call: object) -> str:
    assert callable(call)
    with pytest.raises(frames.FrameError) as caught:
        call()
    return caught.value.code


def _dict(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return value


def _list(value: object) -> list[dict[str, object]]:
    assert isinstance(value, list)
    assert all(isinstance(item, dict) for item in value)
    return [item for item in value if isinstance(item, dict)]


# ---------------------------------------------------------------------------
# AC5/AC7 · worktree.get + acquire's `purpose`
# ---------------------------------------------------------------------------


def test_worktree_get_reports_row_and_checkouts(env: Env) -> None:
    payload = env.worktree_rpc.get({"repoId": env.repo_id, "botId": env.bot_id})
    assert payload["repoId"] == env.repo_id and payload["botId"] == env.bot_id
    assert payload["worktreeId"] and payload["path"]
    assert payload["state"] == "ready"
    assert payload["leaseRunId"] is None
    assert payload["baseSha"]
    assert payload["dirty"] is False
    checkouts = _list(payload["checkouts"])
    assert len(checkouts) == 1 and checkouts[0]["tracked"] is True
    assert checkouts[0]["path"] == str(env.checkout)

    # A real write in the checkout makes the next read say `dirty` (git's answer, not the row's).
    (env.checkout / "uncommitted.txt").write_text("x\n", encoding="utf-8")
    assert env.worktree_rpc.get({"repoId": env.repo_id, "botId": env.bot_id})["dirty"] is True


def test_worktree_get_without_a_row_is_absent_not_an_error(env: Env) -> None:
    other = env.bots.create("other", permission="L1")
    payload = env.worktree_rpc.get({"repoId": env.repo_id, "botId": other.bot_id})
    assert payload["state"] == "absent"
    assert payload["worktreeId"] is None and payload["path"] is None
    assert payload["dirty"] is False and payload["checkouts"] == []


def test_worktree_get_refuses_unknown_ids(env: Env) -> None:
    assert _code(lambda: env.worktree_rpc.get({"botId": env.bot_id})) == frames.INVALID_PARAMS
    assert _code(lambda: env.worktree_rpc.get({"repoId": env.repo_id})) == frames.INVALID_PARAMS
    assert (
        _code(lambda: env.worktree_rpc.get({"repoId": env.repo_id, "botId": "bot_missing"}))
        == frames.INVALID_PARAMS
    )
    assert (
        _code(lambda: env.worktree_rpc.get({"repoId": "0123456789ab", "botId": env.bot_id}))
        == "REPO_NOT_BOUND"
    )


def test_worktree_acquire_main_goes_through_the_provider(env: Env) -> None:
    """V07 D6 amendment: `main` is V02's provider on V03's branch, no longer S7's placeholder.

    D04b D6 froze "delegate to S7 byte-identically"; D06 §6 F2 measured the cost (no row → no
    submission path), so V07 amends it. What must still hold: S7's seven payload fields, and
    `worktree.list` / `worktree.release` still delegating.
    """
    fresh = env.bots.create("fresh", permission="L1")
    direct = env.worktree_rpc.acquire({"repoId": env.repo_id, "botId": fresh.bot_id})
    assert env.legacy.calls == [], "main must not delegate to S7 (V07)"
    assert set(direct) == {
        "repoId",
        "botId",
        "botName",
        "path",
        "branch",
        "headSha",
        "reused",
        # V09 (issue #127, 07 §5 additive): which checkout the gesture selected. With N checkouts
        # per Bot the seven frozen fields cannot identify the row; the added id can.
        "worktreeId",
    }
    assert direct["repoId"] == env.repo_id and direct["botId"] == fresh.bot_id
    assert direct["reused"] is False
    path = Path(str(direct["path"]))
    # V09: `botName` is the Bot's **name**. It used to echo the directory leaf, which was the
    # id-derived path token, not a Bot name; with `<token>-wt-<n>` checkouts the leaf cannot stand
    # in for the name any more.
    assert path.is_dir() and direct["botName"] == "fresh"
    head = str(direct["headSha"])
    assert len(head) == 8 and head == head.lower()
    # The checkout is on the **workstream's** branch (V07 D2) and the row records it: that pair is
    # exactly what `submission.create` requires.
    workstream = env.workstream_service.active_for(env.repo_id, fresh.bot_id)
    assert workstream is not None
    assert direct["branch"] == workstream.branch
    detail = env.worktree_rpc.get({"repoId": env.repo_id, "botId": fresh.bot_id})
    assert detail["state"] == "ready" and detail["worktreeId"]
    assert detail["branch"] == workstream.branch and detail["baseSha"] == workstream.base_sha
    # A second acquire reuses it: no second branch, no second workstream.
    again = env.worktree_rpc.acquire({"repoId": env.repo_id, "botId": fresh.bot_id})
    assert again["reused"] is True and again["branch"] == workstream.branch
    second = env.workstream_service.active_for(env.repo_id, fresh.bot_id)
    assert second is not None and second.workstream_id == workstream.workstream_id
    # The other two S7 methods still delegate (07 §2.8's payloads are frozen).
    assert env.worktree_rpc.list({"repoId": env.repo_id}) == [
        {"repoId": env.repo_id, "botId": "legacy-bot"}
    ]
    released = env.worktree_rpc.release({"repoId": env.repo_id, "botId": fresh.bot_id})
    assert released["removed"] is True and released["path"] == "/state/worktrees/x"
    assert released["released"] is True
    assert [name for name, _ in env.legacy.calls] == ["list", "release"]


def test_worktree_acquire_fix_checkout_and_the_limit(env: Env) -> None:
    fix = env.worktree_rpc.acquire({"repoId": env.repo_id, "botId": env.bot_id, "purpose": "fix"})
    assert fix["repoId"] == env.repo_id and fix["purpose"] == "fix"
    assert fix["index"] == 1 and isinstance(fix["path"], str) and fix["branch"]
    assert Path(str(fix["path"])).is_dir()
    # doc 19 §1: main + one fix checkout; the second is WORKTREE_LIMIT, before any write.
    assert env.legacy.calls == [], "a fix acquire must not delegate to S7"
    before = sorted(p.name for p in env.root.iterdir())
    assert (
        _code(
            lambda: env.worktree_rpc.acquire(
                {"repoId": env.repo_id, "botId": env.bot_id, "purpose": "fix"}
            )
        )
        == WORKTREE_LIMIT
    )
    assert sorted(p.name for p in env.root.iterdir()) == before
    # The fix checkout is visible to `worktree.get` (untracked) and is not the main one.
    checkouts = _list(
        env.worktree_rpc.get({"repoId": env.repo_id, "botId": env.bot_id})["checkouts"]
    )
    assert [item["tracked"] for item in checkouts] == [True, False]


def test_worktree_acquire_fix_without_a_workstream_and_bad_purpose(env: Env) -> None:
    lonely = env.bots.create("lonely", permission="L1")
    assert (
        _code(
            lambda: env.worktree_rpc.acquire(
                {"repoId": env.repo_id, "botId": lonely.bot_id, "purpose": "fix"}
            )
        )
        == frames.INVALID_PARAMS
    )
    assert (
        _code(
            lambda: env.worktree_rpc.acquire(
                {"repoId": env.repo_id, "botId": env.bot_id, "purpose": "second"}
            )
        )
        == frames.INVALID_PARAMS
    )


# ---------------------------------------------------------------------------
# AC6/AC8 · worktree.reset classification + the three registered codes
# ---------------------------------------------------------------------------


def test_worktree_reset_requires_confirm_and_classifies_dirty_and_leased(env: Env) -> None:
    # A leased row can never be reset: the run owns the checkout.
    leased = env.provider.acquire(_acquire_with_run(env, "lease"))
    assert leased.record.state == "leased"
    assert (
        _code(
            lambda: env.worktree_rpc.reset(
                {"repoId": env.repo_id, "botId": env.bot_id, "confirm": True}
            )
        )
        == WORKTREE_BUSY
    )
    env.provider.release(env.repo_id, env.bot_id)

    # A clean checkout without confirm is a *parameter* mistake, not data loss.
    assert (
        _code(lambda: env.worktree_rpc.reset({"repoId": env.repo_id, "botId": env.bot_id}))
        == frames.INVALID_PARAMS
    )
    # A dirty one without confirm is WORKTREE_DIRTY, and nothing on disk changes.
    (env.checkout / "unsaved.txt").write_text("keep me\n", encoding="utf-8")
    assert (
        _code(lambda: env.worktree_rpc.reset({"repoId": env.repo_id, "botId": env.bot_id}))
        == WORKTREE_DIRTY
    )
    assert (env.checkout / "unsaved.txt").exists()
    # `confirm: 1` is not `true` (no truthiness coercion at the frame boundary).
    assert (
        _code(
            lambda: env.worktree_rpc.reset(
                {"repoId": env.repo_id, "botId": env.bot_id, "confirm": 1}
            )
        )
        == frames.INVALID_PARAMS
    )
    # No row is an idempotent no-op, never an error.
    other = env.bots.create("clean-bot", permission="L1")
    payload = env.worktree_rpc.reset({"repoId": env.repo_id, "botId": other.bot_id})
    assert payload["reset"] is False and payload["discardedFiles"] == 0


def test_worktree_reset_checkpoints_then_discards(env: Env) -> None:
    (env.checkout / "unsaved.txt").write_text("drop me\n", encoding="utf-8")
    head_before = _git("rev-parse", "HEAD", cwd=env.checkout).strip()
    payload = env.worktree_rpc.reset(
        {"repoId": env.repo_id, "botId": env.bot_id, "confirm": True, "task": "d04b"}
    )
    assert payload["reset"] is True
    assert payload["discardedFiles"] == 1
    assert (
        isinstance(payload["discardedDiffSha256"], str)
        and len(payload["discardedDiffSha256"]) == 64
    )
    wip = payload["wipCommit"]
    assert isinstance(wip, str) and wip != head_before
    # The WIP commit is recoverable locally; the working tree is clean at the pre-reset head.
    assert _git("cat-file", "-t", wip, cwd=env.checkout).strip() == "commit"
    assert _git("rev-parse", "HEAD", cwd=env.checkout).strip() == head_before
    assert not (env.checkout / "unsaved.txt").exists()
    assert _git("status", "--porcelain", cwd=env.checkout).strip() == ""


def test_deferred_codes_are_registered_and_produced(env: Env) -> None:
    """AC8: the three names are in 07 §1.3 + ERROR_TEXT **and** a handler really emits one."""
    from postel_studio.api import errors

    for code in (WORKTREE_BUSY, WORKTREE_DIRTY, WORKTREE_LIMIT):
        assert code in errors.ERROR_TEXT
        assert errors.user_text(code) != errors.UNKNOWN_CODE_TEXT
    emitted = {
        _code(lambda: env.worktree_rpc.reset({"repoId": env.repo_id, "botId": env.bot_id})),
    }
    (env.checkout / "unsaved2.txt").write_text("x\n", encoding="utf-8")
    emitted.add(_code(lambda: env.worktree_rpc.reset({"repoId": env.repo_id, "botId": env.bot_id})))
    assert emitted == {frames.INVALID_PARAMS, WORKTREE_DIRTY}


def _acquire_with_run(env: Env, label: str) -> AcquisitionRequest:
    """A real `runs` row (the lease's FK) + the exact V02 request for it (D9 composition)."""
    thread = env.protocol.create_thread("bot", bot_id=env.bot_id)
    run = env.protocol.insert_run(
        thread.thread_id, env.bot_id, origin="user", provider=None, model=None
    )
    assert run.run_id
    return env.workstream_service.acquire_request(env.workstream_id, run_id=run.run_id)


# ---------------------------------------------------------------------------
# AC9 · workstream.*
# ---------------------------------------------------------------------------


def test_workstream_allocate_get_list_abandon(env: Env) -> None:
    record = env.workstream_rpc.get({"workstreamId": env.workstream_id})
    assert record["workstreamId"] == env.workstream_id
    assert record["state"] == "active" and record["repoId"] == env.repo_id
    freshness = _dict(record["freshness"])
    assert freshness["checked"] is True
    assert freshness["mainMoved"] is False and freshness["mainAdvanced"] is False
    assert freshness["defaultBranch"] == "main" and freshness["headSha"]

    by_repo = _list(env.workstream_rpc.list({"repoId": env.repo_id}))
    assert [row["workstreamId"] for row in by_repo] == [env.workstream_id]
    by_bot = _list(env.workstream_rpc.list({"botId": env.bot_id}))
    assert [row["workstreamId"] for row in by_bot] == [env.workstream_id]

    # Idempotent allocation on the same id: `created:false`, same branch/base.
    again = env.workstream_rpc.allocate(
        {"repoId": env.repo_id, "botId": env.bot_id, "workstreamId": env.workstream_id}
    )
    assert again["created"] is False
    assert again["branch"] == record["branch"] and again["baseSha"] == record["baseSha"]

    abandoned = env.workstream_rpc.abandon({"workstreamId": env.workstream_id})
    assert abandoned["state"] == "abandoned" and abandoned["changed"] is True
    # Abandon keeps the branch: the ref is still there.
    assert _git("rev-parse", "--verify", f"refs/heads/{record['branch']}", cwd=env.repo).strip()
    retry = env.workstream_rpc.abandon({"workstreamId": env.workstream_id})
    assert retry["changed"] is False


def test_workstream_list_requires_exactly_one_scope(env: Env) -> None:
    assert _code(lambda: env.workstream_rpc.list({})) == frames.INVALID_PARAMS
    assert (
        _code(lambda: env.workstream_rpc.list({"repoId": env.repo_id, "botId": env.bot_id}))
        == frames.INVALID_PARAMS
    )
    assert (
        _code(lambda: env.workstream_rpc.get({"workstreamId": "ws_missing"}))
        == frames.INVALID_PARAMS
    )
    assert (
        _code(lambda: env.workstream_rpc.allocate({"repoId": env.repo_id})) == frames.INVALID_PARAMS
    )


def test_workstream_allocate_refuses_a_second_active_workstream(env: Env) -> None:
    assert (
        _code(lambda: env.workstream_rpc.allocate({"repoId": env.repo_id, "botId": env.bot_id}))
        == "BUSY"
    )
    other = env.bots.create("second", permission="L1")
    allocated = env.workstream_rpc.allocate({"repoId": env.repo_id, "botId": other.bot_id})
    assert allocated["created"] is True and allocated["botId"] == other.bot_id


def test_workstream_freshness_reports_main_moved(env: Env) -> None:
    new_main = _commit(env.repo, "main.txt", "moved\n", "advance main")
    freshness = _dict(env.workstream_rpc.get({"workstreamId": env.workstream_id})["freshness"])
    assert freshness["checked"] is True
    assert freshness["headSha"] == new_main
    assert freshness["mainAdvanced"] is True and freshness["mainMoved"] is False


# ---------------------------------------------------------------------------
# AC10 · submission.*
# ---------------------------------------------------------------------------


def test_submission_list_counts_and_state_filter(env: Env) -> None:
    first = _accepted(env)
    empty = env.workstream_rpc.list({"repoId": env.repo_id})
    assert len(empty) == 1  # one workstream, its active submission accepted
    payload = env.submission_rpc.list({"repoId": env.repo_id})
    rows = _list(payload["submissions"])
    counts = _dict(payload["counts"])
    assert [row["submissionId"] for row in rows] == [first]
    assert counts["accepted"] == 1, "the counts are over the whole repo set"
    assert set(counts) == {
        "open",
        "in_review",
        "changes_requested",
        "accepted",
        "merged",
        "rejected",
        "abandoned",
    }
    assert counts["open"] == 0 and counts["merged"] == 0
    # The filter narrows the rows but never the counts (U06-S04's four numbers).
    filtered = env.submission_rpc.list({"repoId": env.repo_id, "state": "open"})
    assert filtered["submissions"] == []
    assert _dict(filtered["counts"])["accepted"] == 1
    assert (
        _code(lambda: env.submission_rpc.list({"repoId": env.repo_id, "state": "OPEN"}))
        == frames.INVALID_PARAMS
    )
    # An unbound repo is an empty page, not an error.
    empty_repo = env.submission_rpc.list({"repoId": "aaaaaaaaaaaa"})
    assert empty_repo["submissions"] == []


def test_submission_create_then_get_and_diff(env: Env) -> None:
    _work(env)
    created = env.submission_rpc.create(
        {"workstreamId": env.workstream_id, "title": "Add the feature", "body": "why"}
    )
    submission_id = str(created["submissionId"])
    assert created["state"] == "open"
    assert created["title"] == "Add the feature" and created["body"] == "why"
    assert created["squashed"] is True
    round_payload = _dict(created["round"])
    assert round_payload["roundNo"] == 1 and round_payload["state"] == "open"
    stat = _dict(created["stat"])
    assert stat["filesChanged"] == 1 and stat["insertions"] == 1

    detail = env.submission_rpc.get({"submissionId": submission_id})
    assert _dict(detail["submission"])["submissionId"] == submission_id
    assert len(_list(detail["rounds"])) == 1
    assert _list(detail["comments"])[0]["roundNo"] == 1
    assert detail["integration"] is None
    policy = _dict(detail["policy"])
    # M4 has no maintainer assignment: the honest answer is `NO_REVIEWER` + manual (D04b Q4).
    assert policy["effective"] == "manual"
    assert "NO_REVIEWER" in [item["code"] for item in _list(policy["blockers"])]

    full = env.submission_rpc.diff({"submissionId": submission_id})
    assert full["available"] is True and full["roundNo"] is None
    assert isinstance(full["patch"], str) and "feature.txt" in full["patch"]
    assert full["truncated"] is False
    round_one = env.submission_rpc.diff({"submissionId": submission_id, "roundNo": 1})
    assert round_one["roundNo"] == 1 and round_one["baseSha"] == detail["submission"]["baseSha"]  # type: ignore[index]
    assert (
        _code(lambda: env.submission_rpc.diff({"submissionId": submission_id, "roundNo": 9}))
        == frames.INVALID_PARAMS
    )
    assert (
        _code(lambda: env.submission_rpc.diff({"submissionId": submission_id, "maxBytes": 0}))
        == frames.INVALID_PARAMS
    )
    small = env.submission_rpc.diff({"submissionId": submission_id, "maxBytes": 8})
    assert small["truncated"] is True


def test_submission_create_refuses_a_second_active_submission(env: Env) -> None:
    _work(env)
    env.submission_rpc.create({"workstreamId": env.workstream_id, "title": "first"})
    assert (
        _code(
            lambda: env.submission_rpc.create({"workstreamId": env.workstream_id, "title": "again"})
        )
        == "BUSY"
    )
    assert (
        _code(lambda: env.submission_rpc.create({"workstreamId": env.workstream_id, "title": ""}))
        == frames.INVALID_PARAMS
    )
    assert (
        _code(lambda: env.submission_rpc.create({"workstreamId": "ws_missing", "title": "x"}))
        == frames.INVALID_PARAMS
    )


# ---------------------------------------------------------------------------
# AC11 · review.* (the flow service, never the round-only store)
# ---------------------------------------------------------------------------


def test_review_decide_moves_the_submission_through_the_flow(env: Env) -> None:
    _work(env)
    created = env.submission_rpc.create({"workstreamId": env.workstream_id, "title": "rounds"})
    submission_id = str(created["submissionId"])
    # decide works from `open` too (V04 D2) and moves the submission, not only the round.
    decided = env.submission_rpc.decide(
        {
            "submissionId": submission_id,
            "decision": CHANGES_REQUESTED,
            "decidedBy": "human:reviewer",
            "body": "please rename",
        }
    )
    assert decided["state"] == "changes_requested"
    assert decided["decision"] == CHANGES_REQUESTED
    assert decided["decidedBy"] == "human:reviewer"
    closed = _dict(decided["round"])
    assert closed["state"] == "decided" and closed["decision"] == CHANGES_REQUESTED
    assert closed["finishedAt"] is not None
    # The persisted row agrees with the frame (a round-only store would leave `open`).
    stored = env.submissions.get(submission_id)
    assert stored is not None and stored.state == "changes_requested"
    # A second decision on a terminal-ish row is a conflict, not a silent overwrite.
    assert (
        _code(
            lambda: env.submission_rpc.decide(
                {
                    "submissionId": submission_id,
                    "decision": ACCEPTED,
                    "decidedBy": "human:reviewer",
                }
            )
        )
        == "WORKTREE_CONFLICT"
    )


def test_review_start_is_idempotent_and_comment_validation_is_v04s(env: Env) -> None:
    _work(env)
    created = env.submission_rpc.create({"workstreamId": env.workstream_id, "title": "review"})
    submission_id = str(created["submissionId"])
    started = env.submission_rpc.start(
        {"submissionId": submission_id, "reviewerBotId": env.maintainer_id}
    )
    assert started["state"] == "in_review"
    again = env.submission_rpc.start({"submissionId": submission_id})
    assert again["state"] == "in_review"
    comment = env.submission_rpc.comment(
        {
            "submissionId": submission_id,
            "body": "looks good",
            "authorKind": "bot",
            "botId": env.maintainer_id,
            "path": "feature.txt",
            "line": 1,
            "severity": "warning",
        }
    )
    assert comment["roundNo"] == 1 and comment["body"] == "looks good"
    assert comment["path"] == "feature.txt" and comment["line"] == 1
    for bad in (
        {"submissionId": submission_id, "body": "", "authorKind": "bot"},
        {"submissionId": submission_id, "body": "x", "authorKind": "alien"},
        {"submissionId": submission_id, "body": "x", "authorKind": "bot", "severity": "huge"},
        {"submissionId": submission_id, "body": "x", "authorKind": "bot", "line": 3},
        {
            "submissionId": submission_id,
            "body": "x",
            "authorKind": "bot",
            "path": "/etc/passwd",
        },
    ):
        assert _code(lambda params=bad: env.submission_rpc.comment(params)) == frames.INVALID_PARAMS


# ---------------------------------------------------------------------------
# AC12 · submission.integrate
# ---------------------------------------------------------------------------


def test_submission_integrate_moves_main_ff_only(env: Env) -> None:
    submission_id = _accepted(env)
    stored = env.submissions.get(submission_id)
    assert stored is not None
    before = _main_sha(env.repo)
    outcome = env.integration_rpc.integrate(
        {"submissionId": submission_id, "integratedBy": "human:reviewer"}
    )
    assert outcome["integrated"] is True
    assert outcome["refusalCode"] is None
    assert outcome["mainBefore"] == before
    assert outcome["mainAfter"] == stored.head_sha == outcome["integrationSha"]
    assert _main_sha(env.repo) == stored.head_sha
    assert _list(outcome["gates"]) and all(_dict(gate)["ok"] for gate in _list(outcome["gates"]))
    assert env.submissions.get(submission_id).state == "merged"  # type: ignore[union-attr]
    # The recorded ledger is what `submission.get` reports back.
    detail = env.submission_rpc.get({"submissionId": submission_id})
    integration = _dict(detail["integration"])
    assert integration["integrationSha"] == stored.head_sha
    assert integration["integratedBy"] == "human:reviewer"


def test_submission_integrate_refusal_is_a_result_with_blockers(env: Env) -> None:
    _work(env)
    created = env.submission_rpc.create(
        {"workstreamId": env.workstream_id, "title": "not accepted"}
    )
    submission_id = str(created["submissionId"])
    before = _main_sha(env.repo)
    outcome = env.integration_rpc.integrate(
        {"submissionId": submission_id, "integratedBy": "human:reviewer"}
    )
    assert outcome["integrated"] is False
    assert outcome["refusalCode"] == "INTEGRATION_BLOCKED"
    codes = [item["code"] for item in _list(outcome["blockers"])]
    assert "SUBMISSION_NOT_ACCEPTED" in codes
    assert outcome["nextStep"] == "none"
    assert outcome["mainBefore"] == outcome["mainAfter"] == before
    assert _main_sha(env.repo) == before


def test_submission_integrate_second_click_reports_the_recorded_sha(env: Env) -> None:
    submission_id = _accepted(env)
    first = env.integration_rpc.integrate(
        {"submissionId": submission_id, "integratedBy": "human:reviewer"}
    )
    assert first["integrated"] is True
    again = env.integration_rpc.integrate(
        {"submissionId": submission_id, "integratedBy": "human:reviewer"}
    )
    assert again["integrated"] is False
    assert again["integrationSha"] == first["integrationSha"]
    assert "ALREADY_MERGED" in [item["code"] for item in _list(again["blockers"])]
    assert _main_sha(env.repo) == first["integrationSha"]


def test_submission_integrate_refuses_unknown_ids_and_bad_params(env: Env) -> None:
    assert (
        _code(lambda: env.integration_rpc.integrate({"integratedBy": "human:x"}))
        == frames.INVALID_PARAMS
    )
    assert (
        _code(
            lambda: env.integration_rpc.integrate(
                {"submissionId": "sub_missing", "integratedBy": "human:x"}
            )
        )
        == frames.INVALID_PARAMS
    )
    assert (
        _code(
            lambda: env.integration_rpc.integrate({"submissionId": "sub_x", "integratedBy": "   "})
        )
        == frames.INVALID_PARAMS
    )


# ---------------------------------------------------------------------------
# AC1/AC5/AC9/AC10 · the same methods over a real WebSocket (real kernel, real git)
# ---------------------------------------------------------------------------


def test_d04b_methods_are_reachable_over_the_real_kernel(state_home: Path, tmp_path: Path) -> None:
    """Every new method answers over the wire with real data (no `UNKNOWN_METHOD`, no stub)."""
    import asyncio
    import json

    import websockets
    from websockets.asyncio.client import ClientConnection

    from postel_studio.api.protocol_store import SettingsStore
    from postel_studio.domain.protocol import Settings
    from tests.gateway_util import decode_frame, frame_error_code, frame_result, in_process_kernel

    SettingsStore().write(Settings(default_provider="openai_chat", default_model="test-model"))
    repo = tmp_path / "wire"
    repo.mkdir()
    _git("init", "-q", "--initial-branch=main", cwd=repo)
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "base", cwd=repo)

    async def call(
        ws: ClientConnection, request_id: str, method: str, params: dict[str, object]
    ) -> dict[str, object]:
        await ws.send(
            json.dumps({"type": "req", "id": request_id, "method": method, "params": params})
        )
        while True:
            frame = decode_frame(await ws.recv())
            if frame.get("type") == "res" and frame.get("id") == request_id:
                return frame

    async def data(
        ws: ClientConnection, request_id: str, method: str, params: dict[str, object]
    ) -> dict[str, object]:
        return _dict(frame_result(await call(ws, request_id, method, params))["data"])

    async def scenario(kernel: object, ticket: str, ws_path: str) -> dict[str, object]:
        async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:  # type: ignore[attr-defined]
            bound = await data(ws, "b1", "repo.bind", {"path": str(repo)})
            repo_id = str(bound["repoId"])
            roster = await data(ws, "b2", "bot.create", {"name": "wirebot", "repoId": repo_id})
            bot_id = str(roster["botId"])
            thread = await data(ws, "t1", "thread.create", {"kind": "bot", "botId": bot_id})
            thread_id = str(thread["threadId"])
            workstream = await data(
                ws, "w1", "workstream.allocate", {"repoId": repo_id, "botId": bot_id}
            )
            await data(ws, "w2", "worktree.acquire", {"repoId": repo_id, "botId": bot_id})
            return {
                "repoId": repo_id,
                "botId": bot_id,
                "threadId": thread_id,
                "workstream": workstream,
                "detail": await data(
                    ws, "w3", "worktree.get", {"repoId": repo_id, "botId": bot_id}
                ),
                "workstreams": frame_result(
                    await call(ws, "w4", "workstream.list", {"repoId": repo_id})
                )["data"],
                "events": await data(ws, "e1", "thread.events", {"threadId": thread_id}),
                "submissions": await data(ws, "s1", "submission.list", {"repoId": repo_id}),
                # V07: the checkout is clean, so an unconfirmed reset is a *parameter* mistake
                # (`INVALID_PARAMS`), and a confirmed one really resets.
                "reset_refused": await call(
                    ws, "w5", "worktree.reset", {"repoId": repo_id, "botId": bot_id}
                ),
                "reset": await data(
                    ws,
                    "w6",
                    "worktree.reset",
                    {"repoId": repo_id, "botId": bot_id, "confirm": True},
                ),
                "bad": await call(ws, "x1", "worktree.remove", {"repoId": repo_id}),
            }

    with in_process_kernel("/gateway/d04b") as kernel:
        ticket, ws_path = kernel.fetch_page()
        out = asyncio.run(scenario(kernel, ticket, ws_path))

    workstream = _dict(out["workstream"])
    assert workstream["created"] is True and workstream["state"] == "active"
    assert workstream["repoId"] == out["repoId"] and workstream["botId"] == out["botId"]
    detail = _dict(out["detail"])
    # V07: `worktree.acquire` is V02's provider on V03's branch, so the M4 row exists and is
    # `ready` — the state D06 §6 F2 measured as permanently `absent` before this slice.
    assert detail["state"] == "ready" and detail["worktreeId"] is not None
    assert detail["branch"] == workstream["branch"] and detail["leaseRunId"] is None
    checkouts = _list(detail["checkouts"])
    assert checkouts and checkouts[0]["tracked"] is True
    assert checkouts[0]["branch"] == workstream["branch"]
    listed = _list(out["workstreams"])
    assert [row["workstreamId"] for row in listed] == [workstream["workstreamId"]]
    events = _dict(out["events"])
    assert events["events"] == [] and events["nextAfter"] == 0  # no message sent: an empty page
    submissions = _dict(out["submissions"])
    assert submissions["submissions"] == [] and _dict(submissions["counts"])["open"] == 0
    # A clean checkout without `confirm` is a parameter mistake (07 §4.14.3), not data loss.
    assert frame_error_code(_dict(out["reset_refused"])) == "INVALID_PARAMS"
    reset = _dict(out["reset"])
    assert reset["reset"] is True and reset["discardedFiles"] == 0 and reset["wipCommit"] is None
    # A method nobody implemented still refuses honestly.
    assert frame_error_code(_dict(out["bad"])) == "UNKNOWN_METHOD"
