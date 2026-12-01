"""The workstream service (V03): branch allocation, Bot assignment, abandon, freshness.

Layer **L3** orchestration, the same discipline as :mod:`postel_studio.repo_service` (V01): it
knows the repo domain (doc 19 §2), reads the bound repo through an injected
:class:`RepoFactsSource`, writes rows through an injected :class:`WorkstreamStateStore`, and uses
`git` **read-only** through :mod:`postel_studio.gitops.repo`. It never imports ``api/``: D04b maps
:class:`WorkstreamServiceError` onto frames.

The three decisions that shape this module:

1. **Allocation is a reservation, not a git write** (spec D3). The branch name and the base commit
   are recorded; the single creator of ``refs/heads/bot/...`` stays V02's ``acquire``
   (``git worktree add -b``), which is also the only place that can checkout the tree. A retried
   allocation with the same workstream id returns the existing row, so the pair (branch, base)
   cannot drift between the two slices.
2. **The base comes from the recorded default branch, never from HEAD** (D3). ``gitops``'s
   ``resolve_commit`` is the one "ref → commit id" entry point S5 established; a detached HEAD
   therefore does not silently move the base of the next Bot, and an empty repository is
   ``BAD_BASE_REF`` instead of a fabricated sha.
3. **Freshness is data, never an action** (D5). ``freshness`` answers two booleans — ``main_moved``
   (the recorded base is no longer contained by main: a rewrite) and ``main_advanced`` (main simply
   gained commits) — plus the head it looked at. V03 never rebases, checkpoints, pushes or deletes:
   doc 19 §2's rebase flow belongs to V04/V05, and a reviewer must be able to see the fact before
   anybody rewrites history.

Composition with V02 (D9) is by construction, not by copying: :meth:`acquire_request` builds the
exact ``AcquireRequest`` the provider consumes, and :meth:`abandon` asks the **provider's store**
(V02's ``leased_for_bot``) whether a run holds the workspace instead of re-deriving the lease rule.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from postel_studio.domain.models import Repo
from postel_studio.domain.state import bot_path_token
from postel_studio.domain.workstreams import (
    ACTIVE,
    ADAPTER_UNAVAILABLE,
    BAD_BASE_REF,
    BUSY,
    INTERNAL,
    INVALID_PARAMS,
    NOT_SUPPORTED,
    REPO_NOT_BOUND,
    WORKTREE_CONFLICT,
    WorkstreamRecord,
    WorkstreamStateError,
    WorkstreamStateStore,
    is_workstream_id,
    new_workstream_id,
    normalize_workstream_id,
    workstream_branch,
    workstream_transition_ok,
)
from postel_studio.gitops import repo as gitops
from postel_studio.gitops.worktree_provider import AcquireRequest

#: Shape of a repo id (06 §2.1): the same 12 lowercase hex every path/token derivation requires.
_REPO_ID_RE: Final = re.compile(r"^[0-9a-f]{12}$")
#: Shape of an explicit base (V07): a full object id, never a ref name. The caller resolved it
#: through S5's `gitops.resolve_commit`, so this is the last assertion before the row records it.
_OBJECT_ID_RE: Final = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")

#: Shape of a run id this module forwards to V02 (kernel-minted; the provider re-validates).
_RUN_ID_MAX_LENGTH: Final = 128

# Fixed messages: readable, no user input, no path, no git output (05 §4.2). The code is the
# contract; the text may change without a protocol break.
MSG_INVALID_REPO_ID: Final = "repo id is missing or not a 12-character lowercase hex id"
MSG_INVALID_BOT_ID: Final = "bot id is missing or not a string"
MSG_INVALID_WORKSTREAM_ID: Final = "workstream id is not a ws_ + ULID id"
MSG_INVALID_RUN_ID: Final = "run id is missing or not a string"
MSG_REPO_NOT_BOUND: Final = "the repository is not bound or no longer a usable git repository"
MSG_NO_DEFAULT_BRANCH: Final = "the repository has no recorded default branch"
MSG_BAD_BASE_REF: Final = "the default branch does not resolve to a commit"
MSG_BOT_NOT_FOUND: Final = "the Bot does not exist"
MSG_BOT_TOMBSTONED: Final = "the Bot is deleted and cannot be assigned work"
MSG_BUSY_ACTIVE: Final = "this Bot already has an active workstream in this repo"
MSG_BUSY_LEASE: Final = "a run holds this Bot's worktree; release it before abandoning"
MSG_CONFLICT_BASE: Final = "the workstream branch exists with a different base"
MSG_CONFLICT_IDENTITY: Final = "the workstream id belongs to another (repo, bot)"
MSG_CONFLICT_STATE: Final = "that workstream state cannot be changed this way"
MSG_MISSING_WORKSTREAM: Final = "no workstream is recorded for this id"
MSG_GIT_UNAVAILABLE: Final = "the git executable is not available"
MSG_GIT_TIMEOUT: Final = "the git command timed out"
MSG_GIT_REFUSED: Final = "git refused to answer"


class WorkstreamServiceError(Exception):
    """A typed service failure: ``code`` is an existing 07 §1.3 code (spec D8).

    D04b turns ``code`` into a frame ``error.code`` verbatim; ``message`` is for logs and tests and
    never contains a path, a branch from the user, or git's localized output.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class RepoFactsSource(Protocol):
    """What this service needs from the repo table; ``RepoStore`` satisfies it directly."""

    def get(self, repo_id: str) -> Repo | None: ...


class WorktreeLeaseSource(Protocol):
    """What this service needs from V02's store: "does a run hold this Bot's workspace?".

    ``storage/worktree_store.WorktreeStore.leased_for_bot`` returns a ``WorktreeRecord | None``, so
    it satisfies this structurally — the service never imports the worktree store module, and the
    lease rule stays in one place (V02).
    """

    def leased_for_bot(self, bot_id: str) -> object | None: ...


@dataclass(frozen=True, slots=True)
class AllocationRequest:
    """One allocation attempt. ``workstream_id`` is the idempotency key (spec D4).

    ``base_sha`` is V07's additive field: an **already resolved** commit id the caller chose
    explicitly (S7's `baseRef`, resolved through S5's single ref→sha entry point by
    `worktree_service.WorktreeLifecycle`). It is not a ref name and it is not HEAD — D3's rule
    ("the base comes from the recorded default branch, never from a detached HEAD") still holds for
    every caller that leaves it ``None``, and an explicit base is exactly the caller saying which
    commit they mean.
    """

    repo_id: str
    bot_id: str
    workstream_id: str | None = None
    base_sha: str | None = None


@dataclass(frozen=True, slots=True)
class AllocationResult:
    """The recorded workstream plus what the call actually did."""

    record: WorkstreamRecord
    created: bool
    branch_existed: bool
    base_sha: str


@dataclass(frozen=True, slots=True)
class AbandonResult:
    """``changed`` is ``False`` for an idempotent retry (already abandoned)."""

    record: WorkstreamRecord
    changed: bool


@dataclass(frozen=True, slots=True)
class WorkstreamFreshness:
    """How far the recorded base has drifted from the default branch (spec D5).

    | field | meaning |
    |---|---|
    | ``default_branch`` | the recorded default branch, ``None`` when the repo row has none |
    | ``head_sha`` | current head of that branch, ``None`` when it cannot be resolved |
    | ``main_moved`` | the recorded base is **not** an ancestor of the head (main was rewritten) |
    | ``main_advanced`` | the head is not the base (main gained commits) |
    | ``checked`` | ``False`` when git could not answer; the two flags then mean *nothing* |
    """

    workstream_id: str
    repo_id: str
    bot_id: str
    branch: str
    base_sha: str
    default_branch: str | None
    head_sha: str | None
    main_moved: bool
    main_advanced: bool
    checked: bool


class WorkstreamService:
    """Allocate, abandon and read workstreams; expose freshness for V04/V05.

    ``store``/``repos``/``worktrees`` are injected (the service has no SQLite of its own and no
    worktree knowledge beyond V02's lease query); ``clock`` and ``id_factory`` are injectable so
    tests can pin ``created_at`` and the id; ``emit`` receives doc 19 §7 events.
    """

    def __init__(
        self,
        store: WorkstreamStateStore,
        repos: RepoFactsSource,
        *,
        worktrees: WorktreeLeaseSource,
        clock: Callable[[], float] | None = None,
        emit: Callable[[str, Mapping[str, object]], None] | None = None,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._store = store
        self._repos = repos
        self._worktrees = worktrees
        self._clock = clock if clock is not None else time.time
        self._emit_sink = emit
        self._id_factory = id_factory if id_factory is not None else new_workstream_id

    # -- reads -------------------------------------------------------------
    def get(self, workstream_id: object) -> WorkstreamRecord | None:
        """One workstream by id (case-normalised); ``None`` for a malformed or unknown id."""
        checked = self._canonical_id(workstream_id)
        if checked is None:
            return None
        return self._store.get(checked)

    def list_for_repo(self, repo_id: object) -> list[WorkstreamRecord]:
        """Every workstream of a repo, oldest first. An unbound repo is an empty list."""
        checked = self._checked_repo_id(repo_id)
        return self._store.list_for_repo(checked)

    def list_for_bot(self, bot_id: object) -> list[WorkstreamRecord]:
        """Every workstream of a Bot (across repos), oldest first."""
        checked = self._checked_bot_id(bot_id)
        return self._store.list_for_bot(checked)

    def active_for(self, repo_id: object, bot_id: object) -> WorkstreamRecord | None:
        """The Bot's active workstream in one repo, or ``None``."""
        return self._store.active_for(self._checked_repo_id(repo_id), self._checked_bot_id(bot_id))

    def resolve_branch_for_run(self, run_id: object) -> str | None:
        """The branch a run should work on: its Bot's most recent active workstream.

        ``None`` (not an error) when the run does not exist, the Bot was deleted, or the Bot has no
        active workstream — the caller decides whether that is a dispatch bug or a normal state.
        """
        if not isinstance(run_id, str) or not run_id or len(run_id) > _RUN_ID_MAX_LENGTH:
            raise WorkstreamServiceError(INVALID_PARAMS, MSG_INVALID_RUN_ID)
        bot = self._store.bot_for_run(run_id)
        if bot is None or bot.deleted:
            return None
        record = self._store.active_for_bot(bot.bot_id)
        return None if record is None else record.branch

    # -- allocation --------------------------------------------------------
    def allocate(self, request: AllocationRequest) -> AllocationResult:
        """Allocate (or idempotently re-return) the Bot's workstream branch in a repo.

        The order is deliberate: every identity/shape check runs **before** any read that could
        fail for an unrelated reason, and the git probe runs before the row insert, so a refusal
        leaves no row behind. ``BUSY`` is raised for a competing active workstream *before* the
        branch probe, because "this Bot already works here" is the caller's real answer.
        """
        repo_id = self._checked_repo_id(request.repo_id)
        bot_id = self._checked_bot_id(request.bot_id)
        workstream_id = self._resolve_workstream_id(request.workstream_id)
        repo = self._require_repo(repo_id)
        facts = self._store.bot_facts(bot_id)
        if facts is None:
            raise WorkstreamServiceError(INVALID_PARAMS, MSG_BOT_NOT_FOUND)
        if facts.deleted:
            raise WorkstreamServiceError(INVALID_PARAMS, MSG_BOT_TOMBSTONED)
        branch = self._branch_for(bot_id, workstream_id)
        base_sha = (
            self._default_branch_base(repo)
            if request.base_sha is None
            else self._checked_base_sha(request.base_sha)
        )
        now = self._clock()
        existing = self._store.get(workstream_id)
        if existing is not None:
            return self._reallocate(existing, repo_id, bot_id, branch, base_sha)
        competing = self._store.active_for(repo_id, bot_id)
        if competing is not None:
            raise WorkstreamServiceError(BUSY, MSG_BUSY_ACTIVE)
        branch_existed = self._branch_tip(repo, branch) is not None
        if branch_existed and not self._branch_contains_base(repo, branch, base_sha):
            raise WorkstreamServiceError(WORKTREE_CONFLICT, MSG_CONFLICT_BASE)
        try:
            record = self._store.insert(
                workstream_id=workstream_id,
                repo_id=repo_id,
                bot_id=bot_id,
                branch=branch,
                base_sha=base_sha,
                state=ACTIVE,
                now=now,
            )
        except WorkstreamStateError as exc:
            raise WorkstreamServiceError(exc.code, exc.message) from exc
        self._emit(
            "workstream.allocated",
            {
                "workstreamId": record.workstream_id,
                "repoId": record.repo_id,
                "botId": record.bot_id,
                "branch": record.branch,
                "baseSha": record.base_sha,
                "state": record.state,
                "created": True,
                "branchExisted": branch_existed,
            },
        )
        return AllocationResult(
            record=record, created=True, branch_existed=branch_existed, base_sha=base_sha
        )

    def _reallocate(
        self,
        existing: WorkstreamRecord,
        repo_id: str,
        bot_id: str,
        branch: str,
        base_sha: str,
    ) -> AllocationResult:
        """The row-exists half of :meth:`allocate` (spec D4 rows D/E/F)."""
        if existing.repo_id != repo_id or existing.bot_id != bot_id:
            raise WorkstreamServiceError(WORKTREE_CONFLICT, MSG_CONFLICT_IDENTITY)
        if existing.branch != branch:
            # The id is ours and so is the identity, but the derived branch disagrees with the row:
            # that is a corrupted row, not a retry. Never silently "fix" it by rewriting history.
            raise WorkstreamServiceError(WORKTREE_CONFLICT, MSG_CONFLICT_IDENTITY)
        if existing.base_sha != base_sha:
            raise WorkstreamServiceError(WORKTREE_CONFLICT, MSG_CONFLICT_BASE)
        return AllocationResult(
            record=existing, created=False, branch_existed=False, base_sha=existing.base_sha
        )

    # -- abandon -----------------------------------------------------------
    def abandon(self, workstream_id: object) -> AbandonResult:
        """`active → abandoned`: bookkeeping only — the branch and its commits are kept.

        A run holding the Bot's worktree blocks the transition (``BUSY``): changing the workstream
        under a live run is the same hazard V02's ``reset`` refuses while leased. V03 never clears
        a lease, never deletes a ref and never touches the checkout.
        """
        canonical = self._canonical_id(workstream_id)
        if canonical is None:
            raise WorkstreamServiceError(INVALID_PARAMS, MSG_INVALID_WORKSTREAM_ID)
        record = self._store.get(canonical)
        if record is None:
            raise WorkstreamServiceError(INVALID_PARAMS, MSG_MISSING_WORKSTREAM)
        if record.state == "abandoned":
            return AbandonResult(record=record, changed=False)
        if not workstream_transition_ok(record.state, "abandoned"):
            raise WorkstreamServiceError(WORKTREE_CONFLICT, MSG_CONFLICT_STATE)
        if self._worktrees.leased_for_bot(record.bot_id) is not None:
            raise WorkstreamServiceError(BUSY, MSG_BUSY_LEASE)
        try:
            abandoned = self._store.abandon(canonical, now=self._clock())
        except WorkstreamStateError as exc:
            raise WorkstreamServiceError(exc.code, exc.message) from exc
        if abandoned.changed:
            self._emit(
                "workstream.abandoned",
                {
                    "workstreamId": abandoned.record.workstream_id,
                    "repoId": abandoned.record.repo_id,
                    "botId": abandoned.record.bot_id,
                    "branch": abandoned.record.branch,
                    "baseSha": abandoned.record.base_sha,
                    "state": abandoned.record.state,
                },
            )
        return AbandonResult(record=abandoned.record, changed=abandoned.changed)

    # -- freshness ---------------------------------------------------------
    def freshness(self, workstream_id: object) -> WorkstreamFreshness | None:
        """How far the workstream's base has drifted from the recorded default branch."""
        record = self.get(workstream_id)
        return None if record is None else self._freshness_for(record)

    def freshness_for_repo(self, repo_id: object) -> list[WorkstreamFreshness]:
        """Freshness for every workstream of a repo (the Inbox's "main moved" markers)."""
        return [self._freshness_for(record) for record in self.list_for_repo(repo_id)]

    def _freshness_for(self, record: WorkstreamRecord) -> WorkstreamFreshness:
        unchecked = WorkstreamFreshness(
            workstream_id=record.workstream_id,
            repo_id=record.repo_id,
            bot_id=record.bot_id,
            branch=record.branch,
            base_sha=record.base_sha,
            default_branch=None,
            head_sha=None,
            main_moved=False,
            main_advanced=False,
            checked=False,
        )
        repo = self._repos.get(record.repo_id)
        if repo is None or repo.default_branch is None:
            return unchecked
        root = Path(repo.path)
        try:
            head_sha = self._resolve_branch_head(root, repo.default_branch)
        except WorkstreamServiceError:
            return unchecked
        if head_sha is None:
            return WorkstreamFreshness(
                workstream_id=record.workstream_id,
                repo_id=record.repo_id,
                bot_id=record.bot_id,
                branch=record.branch,
                base_sha=record.base_sha,
                default_branch=repo.default_branch,
                head_sha=None,
                main_moved=False,
                main_advanced=False,
                checked=False,
            )
        ancestor = self._is_ancestor(root, record.base_sha, head_sha)
        if ancestor is None:
            # git answered with something other than 0/1 (missing object, grafted history, …):
            # report "could not check" rather than inventing a divergence.
            return WorkstreamFreshness(
                workstream_id=record.workstream_id,
                repo_id=record.repo_id,
                bot_id=record.bot_id,
                branch=record.branch,
                base_sha=record.base_sha,
                default_branch=repo.default_branch,
                head_sha=head_sha,
                main_moved=False,
                main_advanced=False,
                checked=False,
            )
        return WorkstreamFreshness(
            workstream_id=record.workstream_id,
            repo_id=record.repo_id,
            bot_id=record.bot_id,
            branch=record.branch,
            base_sha=record.base_sha,
            default_branch=repo.default_branch,
            head_sha=head_sha,
            main_moved=not ancestor,
            main_advanced=head_sha != record.base_sha,
            checked=True,
        )

    # -- V02 composition ---------------------------------------------------
    def acquire_request(
        self, workstream_id: object, *, run_id: str | None = None
    ) -> AcquireRequest:
        """The exact ``AcquireRequest`` V02's provider consumes for this workstream (spec D9).

        This is the only place the triple (branch, base sha, bot token) is assembled, so the two
        slices cannot drift: the branch is the recorded one, the base is the recorded one, and the
        token is the same id-derived token the provider uses for the checkout directory.
        """
        record = self.get(workstream_id)
        if record is None:
            raise WorkstreamServiceError(INVALID_PARAMS, MSG_MISSING_WORKSTREAM)
        if run_id is not None and (
            not isinstance(run_id, str) or not run_id or len(run_id) > _RUN_ID_MAX_LENGTH
        ):
            raise WorkstreamServiceError(INVALID_PARAMS, MSG_INVALID_RUN_ID)
        repo = self._require_repo(record.repo_id)
        return AcquireRequest(
            repo_id=record.repo_id,
            bot_id=record.bot_id,
            bot_token=bot_path_token(record.bot_id),
            repo_root=Path(repo.path),
            base_sha=record.base_sha,
            branch=record.branch,
            run_id=run_id,
        )

    # -- validation helpers ------------------------------------------------
    @staticmethod
    def _checked_base_sha(value: object) -> str:
        """V07's explicit base: already resolved, so only its shape is left to check."""
        if not isinstance(value, str) or _OBJECT_ID_RE.fullmatch(value) is None:
            raise WorkstreamServiceError(BAD_BASE_REF, MSG_BAD_BASE_REF)
        return value

    @staticmethod
    def _checked_repo_id(value: object) -> str:
        if not isinstance(value, str) or _REPO_ID_RE.fullmatch(value) is None:
            raise WorkstreamServiceError(INVALID_PARAMS, MSG_INVALID_REPO_ID)
        return value

    @staticmethod
    def _checked_bot_id(value: object) -> str:
        if not isinstance(value, str) or not value:
            raise WorkstreamServiceError(INVALID_PARAMS, MSG_INVALID_BOT_ID)
        return value

    @staticmethod
    def _canonical_id(value: object) -> str | None:
        return normalize_workstream_id(value)

    def _resolve_workstream_id(self, value: object) -> str:
        """A fresh id when the caller passed ``None``; a validated canonical id otherwise."""
        if value is None:
            candidate = self._id_factory()
            canonical = normalize_workstream_id(candidate)
            if canonical is None:  # pragma: no cover - a broken id factory is a code defect
                raise WorkstreamServiceError(INTERNAL, MSG_INVALID_WORKSTREAM_ID)
            return canonical
        if not is_workstream_id(value):
            raise WorkstreamServiceError(INVALID_PARAMS, MSG_INVALID_WORKSTREAM_ID)
        canonical = normalize_workstream_id(value)
        if canonical is None:  # pragma: no cover - is_workstream_id implies normalisable
            raise WorkstreamServiceError(INVALID_PARAMS, MSG_INVALID_WORKSTREAM_ID)
        return canonical

    def _branch_for(self, bot_id: str, workstream_id: str) -> str:
        try:
            return workstream_branch(bot_id, workstream_id)
        except ValueError as exc:  # pragma: no cover - both inputs were validated above
            raise WorkstreamServiceError(INVALID_PARAMS, MSG_INVALID_WORKSTREAM_ID) from exc

    def _require_repo(self, repo_id: str) -> Repo:
        repo = self._repos.get(repo_id)
        if repo is None:
            raise WorkstreamServiceError(REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        root = Path(repo.path)
        try:
            usable = gitops.is_usable_repo(root)
        except gitops.GitUnavailableError as exc:
            raise WorkstreamServiceError(ADAPTER_UNAVAILABLE, MSG_GIT_UNAVAILABLE) from exc
        except gitops.GitTimeoutError as exc:
            raise WorkstreamServiceError(INTERNAL, MSG_GIT_TIMEOUT) from exc
        if not usable:
            raise WorkstreamServiceError(REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        return repo

    # -- git reads (all through gitops' read-only surface) -------------------
    def _default_branch_base(self, repo: Repo) -> str:
        """The commit the workstream is cut from: the **recorded** default branch's head."""
        if repo.default_branch is None or not repo.default_branch.strip():
            raise WorkstreamServiceError(INVALID_PARAMS, MSG_NO_DEFAULT_BRANCH)
        head = self._resolve_branch_head(Path(repo.path), repo.default_branch)
        if head is None:
            raise WorkstreamServiceError(BAD_BASE_REF, MSG_BAD_BASE_REF)
        return head

    def _resolve_branch_head(self, root: Path, branch: str) -> str | None:
        """`refs/heads/<branch>` → commit id, or ``None`` when it does not resolve."""
        try:
            return gitops.resolve_commit(root, f"refs/heads/{branch}")
        except gitops.GitUnavailableError as exc:
            raise WorkstreamServiceError(ADAPTER_UNAVAILABLE, MSG_GIT_UNAVAILABLE) from exc
        except gitops.GitTimeoutError as exc:
            raise WorkstreamServiceError(INTERNAL, MSG_GIT_TIMEOUT) from exc
        except gitops.GitOutputUndecodableError as exc:
            raise WorkstreamServiceError(NOT_SUPPORTED, MSG_GIT_REFUSED) from exc

    def _branch_tip(self, repo: Repo, branch: str) -> str | None:
        """The workstream branch's tip if it already exists in git, else ``None``."""
        return self._resolve_branch_head(Path(repo.path), branch)

    def _branch_contains_base(self, repo: Repo, branch: str, base_sha: str) -> bool:
        """True when the existing branch already contains ``base_sha`` (spec D4 row B)."""
        tip = self._branch_tip(repo, branch)
        if tip is None:  # pragma: no cover - the caller just saw it exist
            return False
        ancestor = self._is_ancestor(Path(repo.path), base_sha, tip)
        # An unanswerable probe is treated as "cannot prove the base": refuse, do not adopt.
        return ancestor is True

    def _is_ancestor(self, root: Path, ancestor: str, descendant: str) -> bool | None:
        """`git merge-base --is-ancestor`, translated into this service's error vocabulary.

        ``True`` = ancestor, ``False`` = not an ancestor, ``None`` = git could not answer (missing
        object, grafted/shallow history, broken repo). The probe itself is
        :func:`postel_studio.gitops.repo.is_ancestor` — **one** implementation shared with V04/V05
        (the exit-code contract lives there; this wrapper only maps the exceptions).
        """
        try:
            return gitops.is_ancestor(root, ancestor, descendant)
        except gitops.GitUnavailableError as exc:
            raise WorkstreamServiceError(ADAPTER_UNAVAILABLE, MSG_GIT_UNAVAILABLE) from exc
        except gitops.GitTimeoutError as exc:
            raise WorkstreamServiceError(INTERNAL, MSG_GIT_TIMEOUT) from exc
        except gitops.GitOutputUndecodableError as exc:  # pragma: no cover - no output expected
            raise WorkstreamServiceError(NOT_SUPPORTED, MSG_GIT_REFUSED) from exc

    def _emit(self, event: str, payload: Mapping[str, object]) -> None:
        """Emit one doc-19 §7 event to the injected sink (ids/branch/sha only — never a path)."""
        if self._emit_sink is not None:
            self._emit_sink(event, payload)


__all__ = [
    "ADAPTER_UNAVAILABLE",
    "BAD_BASE_REF",
    "BUSY",
    "INTERNAL",
    "INVALID_PARAMS",
    "NOT_SUPPORTED",
    "REPO_NOT_BOUND",
    "WORKTREE_CONFLICT",
    "AbandonResult",
    "AllocationRequest",
    "AllocationResult",
    "RepoFactsSource",
    "WorkstreamFreshness",
    "WorkstreamService",
    "WorkstreamServiceError",
    "WorktreeLeaseSource",
]
