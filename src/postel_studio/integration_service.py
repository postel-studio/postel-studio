"""Maintainer integration: ff-only advance of the default branch (V05, doc 19 §5, doc 20 U35/D10).

Layer **L3** orchestration, the same discipline as :mod:`postel_studio.submission_service` (V04):
it knows the repo domain (doc 19 §5's preconditions, doc 20 U35's distinct-maintainer rule), reads
the submission through an injected store, the workstream / repo / policy through injected read
protocols, releases the worker's checkout through V02's provider seam, and writes through an
injected :class:`~postel_studio.domain.integration.IntegrationStateStore`. It never imports
``api/``: D04b maps :class:`IntegrationServiceError` onto frames.

The six decisions that shape this module (spec D2–D7, one paragraph each):

1. **The gates are evaluated before anything is written, and all of them every time.** Eight frozen
   gates (accepted state, active workstream, distinct maintainer, caller's expected main, base still
   contained by main, non-empty diff, ff possible, no protected path) come back as data with a
   ``detail`` each, so a refusal explains *why* and D04b/U05 can act on it. The protected-path and
   distinct-maintainer gates are doc 19 §4/§5's own conditions, reused rather than re-derived.
2. **The update is one compare-and-swap.** ``update-ref refs/heads/<default> <head> <old-main>``
   either moves ``main`` or refuses because someone else moved it first — that refusal is the
   concurrency story, and it is why ``--force`` does not appear anywhere in this file. ff-only means
   ``main`` becomes **exactly** the submission head: no merge commit is expressible.
3. **Nothing is written before the checkout can take it.** ``read-tree -n -u -m`` answers "would the
   user's working tree accept this update?" without touching it; a dirty checkout therefore refuses
   with ``main`` untouched (doc 20 D10: local work is never destroyed), instead of half-applying and
   rolling back.
4. **A failure after the write is unwound, and the unwind is proven.** If the store's transaction
   (which moves submission → ``merged`` **and** workstream → ``merged``) refuses, the service
   re-runs the recorded rollback (``update-ref <default> <old-main> <head>`` + ``read-tree``) and
   re-reads the ref to prove ``main`` is byte-identical. Doc 19 §5 sanctions exactly this; the audit
   records both shas.
5. **Post-integration is bookkeeping that cannot undo a correct ``main``.** The worker's checkout is
   released through V02 (`release` makes no git write; dirty bytes and ``wip`` commits stay), and a
   release failure is reported as ``worktree_released=False`` instead of rewriting ``main`` for
   bookkeeping.
6. **Refusals are values, hard failures are exceptions.** ``NOT_FAST_FORWARD`` / ``MAIN_MOVED`` are
   *states the worker can act on* (task 5: rebase and open a new round — never an automatic rebase);
   they come back in :attr:`IntegrationOutcome.blockers` with ``next_step``, carrying
   ``INTEGRATION_BLOCKED`` as the frame code. git missing, a bad repo, or a rollback that cannot be
   proven raise :class:`IntegrationServiceError` with an existing 07 §1.3 code.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from postel_studio.domain.integration import (
    ADAPTER_UNAVAILABLE,
    AUDIT_INTEGRATION_FAILED,
    AUDIT_INTEGRATION_STARTED,
    INTEGRATION_BLOCKED,
    INTERNAL,
    INVALID_PARAMS,
    REPO_NOT_BOUND,
    IntegrationBlocker,
    IntegrationGate,
    IntegrationRecord,
    IntegrationStateError,
    IntegrationStateStore,
    IntegrationVerdict,
    evaluate_integration_gates,
    next_step_for,
)
from postel_studio.domain.models import Repo
from postel_studio.domain.repos import BoundRepo, resolve_protected_paths
from postel_studio.domain.submissions import SubmissionRecord, normalize_submission_id
from postel_studio.domain.workstreams import WorkstreamRecord
from postel_studio.gitops import branch_advance as advance
from postel_studio.gitops import repo as gitops
from postel_studio.gitops.worktree_provider import ReleaseResult

#: Opaque acting identity: a Bot id (`bot_…` / legacy `{repo}/{name}`) or `human:<label>`.
_ACTOR_MAX_LENGTH: Final = 200

# Fixed messages: readable, no user input, no path, no git output (05 §4.2). The code is the
# contract; the text may change without a protocol break.
MSG_INVALID_SUBMISSION_ID: Final = "submission id is not a sub_ + ULID id"
MSG_MISSING_SUBMISSION: Final = "no submission is recorded for this id"
MSG_MISSING_WORKSTREAM: Final = "the submission's workstream is not recorded"
MSG_REPO_NOT_BOUND: Final = "the repository is not bound or no longer a usable git repository"
MSG_NO_DEFAULT_BRANCH: Final = "the repository has no readable default branch"
MSG_INVALID_ACTOR: Final = "the acting identity is missing or not a string"
MSG_INVALID_EXPECTED: Final = "the expected main sha is not an object id"
MSG_MAIN_UNREADABLE: Final = "git could not read the default branch"
MSG_REFUSED: Final = "the operation was refused"
MSG_REF_UPDATE_REFUSED: Final = "git refused the atomic ref update"
MSG_ROLLBACK_FAILED: Final = "main could not be proven unchanged after the failure"
MSG_GIT_UNAVAILABLE: Final = "the git executable is not available"
MSG_GIT_TIMEOUT: Final = "the git command timed out"
MSG_INTERNAL: Final = "the kernel could not complete the integration"


class IntegrationServiceError(Exception):
    """A typed hard failure: ``code`` is an existing 07 §1.3 code.

    Refusals do **not** raise this (they are :class:`IntegrationOutcome` values); this is for
    "the world is not what it must be" — unreadable repo, git missing, a rollback that cannot be
    proven. `main_before` / `main_after` / `rolled_back` let a caller assert "nothing moved" from
    the exception itself instead of from a log.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        main_before: str | None = None,
        main_after: str | None = None,
        rolled_back: bool = False,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.main_before = main_before
        self.main_after = main_after
        self.rolled_back = rolled_back


class SubmissionFactsSource(Protocol):
    """What this service needs from V04's store (read-only); `SubmissionStore` satisfies it."""

    def get(self, submission_id: str) -> SubmissionRecord | None: ...


class WorkstreamFactsSource(Protocol):
    """What this service needs from V03's store (read-only)."""

    def get(self, workstream_id: str) -> WorkstreamRecord | None: ...


class RepoFactsSource(Protocol):
    """What this service needs from the repo table; ``RepoStore`` satisfies it directly."""

    def get(self, repo_id: str) -> Repo | None: ...


class RepoPolicySource(Protocol):
    """The V01 binding: the effective protected-path list (and the policy, for the record)."""

    def get(self, repo_id: str) -> BoundRepo | None: ...


class WorktreeReleaseSource(Protocol):
    """V02's release seam: clears the lease, keeps every byte, makes no git write."""

    def release(self, repo_id: object, bot_id: object) -> ReleaseResult: ...


@dataclass(frozen=True, slots=True)
class IntegrateRequest:
    """One integration attempt.

    | field | meaning |
    |---|---|
    | `submission_id` | the `sub_` id; normalised, never trusted as a path |
    | `integrated_by` | the acting identity (Bot id or `human:<label>`), distinct from the author |
    | `expected_main_sha` | optimistic gate: the `main` the caller saw (U05's page load) |
    """

    submission_id: str
    integrated_by: str
    expected_main_sha: str | None = None


@dataclass(frozen=True, slots=True)
class IntegrationOutcome:
    """What one attempt did — the whole answer, refusal or success (frozen; D04b maps it).

    | field | meaning |
    |---|---|
    | `integrated` | ``True`` only when `main` moved and both rows are `merged` |
    | `integration_sha` | the submission head (ff-only ⇒ `main_after == integration_sha`) |
    | `main_before` / `main_after` | the recorded pair; equal ⇒ nothing moved |
    | `blockers` / `matched_paths` | why it was refused (data the worker/human acts on) |
    | `refusal_code` | ``INTEGRATION_BLOCKED`` for a refusal, ``None`` for success |
    | `next_step` | the most actionable next step across the blockers |
    | `reconciled` | did the primary checkout follow the ref (``None`` = not applicable) |
    | `worktree_released` / `worktree_dirty` | V02 release result (``None`` = not attempted) |
    | `gates` | all eight gates with their details (U05's checks card) |
    """

    integrated: bool
    submission_id: str
    repo_id: str | None
    workstream_id: str | None
    integration_sha: str | None
    main_before: str | None
    main_after: str | None
    blockers: tuple[IntegrationBlocker, ...]
    matched_paths: tuple[str, ...]
    next_step: str
    refusal_code: str | None
    reconciled: bool | None
    worktree_released: bool | None
    worktree_dirty: bool | None
    gates: tuple[IntegrationGate, ...]

    def blocker_codes(self) -> tuple[str, ...]:
        """The blocker codes in emission order (D04b puts them in the frame payload)."""
        return tuple(blocker.code for blocker in self.blockers)


class IntegrationService:
    """Integrate one accepted submission ff-only; return the truth about what happened.

    ``store`` / ``submissions`` / ``workstreams`` / ``repos`` / ``bindings`` / ``worktrees`` are
    injected (the service has no SQLite and no provider of its own); ``clock`` and ``emit`` are
    injectable so tests can pin times and collect doc 19 §7 events.
    """

    def __init__(
        self,
        store: IntegrationStateStore,
        *,
        submissions: SubmissionFactsSource,
        workstreams: WorkstreamFactsSource,
        repos: RepoFactsSource,
        bindings: RepoPolicySource,
        worktrees: WorktreeReleaseSource,
        clock: Callable[[], float] | None = None,
        emit: Callable[[str, Mapping[str, object]], None] | None = None,
    ) -> None:
        self._store = store
        self._submissions = submissions
        self._workstreams = workstreams
        self._repos = repos
        self._bindings = bindings
        self._worktrees = worktrees
        self._clock = clock if clock is not None else time.time
        self._emit_sink = emit

    # -- reads -------------------------------------------------------------
    def get(self, submission_id: object) -> IntegrationRecord | None:
        """The recorded integration of one submission (``None`` when there is none)."""
        canonical = normalize_submission_id(submission_id)
        return None if canonical is None else self._store.integration_record(canonical)

    # -- integrate ---------------------------------------------------------
    def integrate(self, request: IntegrateRequest) -> IntegrationOutcome:
        """Evaluate the eight gates; move `main` ff-only when all pass; unwind on any failure.

        Validation order is deliberate: identity shapes, then the rows and the git facts (which
        produce gates, not exceptions), then the checkout dry-run, and only then the two writes
        (the ref, then the one state transaction). Every exit path carries `main_before` /
        `main_after`, so "main did not move" is part of the returned/raised value.
        """
        submission_id = self._require_submission_id(request.submission_id)
        actor = self._require_actor(request.integrated_by)
        expected = self._checked_expected(request.expected_main_sha)
        record = self._submissions.get(submission_id)
        if record is None:
            raise IntegrationServiceError(INVALID_PARAMS, MSG_MISSING_SUBMISSION)
        repo = self._require_repo(record.repo_id)
        root = Path(repo.path)
        branch = repo.default_branch
        if branch is None:
            raise IntegrationServiceError(REPO_NOT_BOUND, MSG_NO_DEFAULT_BRANCH, main_before=None)
        main_before = self._main_head(root, branch)
        workstream = (
            None if record.workstream_id is None else self._workstreams.get(record.workstream_id)
        )
        merged_sha = self._merged_sha(record)
        decision_actor = self._store.accepted_decision_actor(submission_id)
        bindings = self._bindings.get(record.repo_id or "")
        patterns: Sequence[object] = (
            resolve_protected_paths(None) if bindings is None else bindings.protected_paths
        )
        # Two honest path facts: the reviewed submission diff, and (when a fast-forward is possible)
        # the exact delta `main` would gain. The gates read the latter when it exists, because the
        # former contains main's own commits after a rebase — they were already integrated, and a
        # protected path in *them* must not block this submission (spec D2).
        review_paths = self._diff_paths(root, record.base_sha, record.head_sha)
        ff_possible = self._is_ancestor(root, main_before, record.head_sha)
        base_contained = self._is_ancestor(root, record.base_sha, main_before)
        final_paths = (
            self._diff_paths(root, main_before, record.head_sha) if ff_possible else review_paths
        )
        verdict = evaluate_integration_gates(
            submission_state=record.state,
            merged_sha=merged_sha,
            workstream_state=None if workstream is None else workstream.state,
            head_sha=record.head_sha,
            base_sha=record.base_sha,
            main_sha=main_before,
            integrated_by=actor,
            author_bot_id=record.bot_id,
            decision_actor=decision_actor,
            changed_paths=final_paths,
            protected_patterns=patterns,
            base_contained=base_contained,
            ff_possible=ff_possible,
            expected_main_sha=expected,
        )
        if verdict.ok and self._checkout_check(root, branch) is True:
            # Would the user's working tree accept this update? `read-tree -n` writes nothing, so a
            # dirty checkout refuses here — before `main` moves — instead of half-applying.
            try:
                acceptable = advance.dry_run_reconcile(root, record.head_sha)
            except gitops.GitUnavailableError as exc:
                raise IntegrationServiceError(
                    ADAPTER_UNAVAILABLE, MSG_GIT_UNAVAILABLE, main_before=main_before
                ) from exc
            except gitops.GitTimeoutError as exc:
                raise IntegrationServiceError(
                    INTERNAL, MSG_GIT_TIMEOUT, main_before=main_before
                ) from exc
            if not acceptable:
                verdict = self._with_blocker(
                    verdict,
                    IntegrationBlocker(
                        "CHECKOUT_DIRTY",
                        "the local checkout has changes that the update would overwrite",
                    ),
                )
        if not verdict.ok:
            self._refuse(record, actor, main_before, verdict)
            return self._outcome(
                record,
                integrated=False,
                main_before=main_before,
                main_after=main_before,
                verdict=verdict,
                reconciled=None,
                released=None,
                dirty=None,
                # A second click still reports *where* it was integrated (spec D5).
                merged_sha=merged_sha,
            )
        return self._apply(
            record=record,
            actor=actor,
            root=root,
            branch=branch,
            main_before=main_before,
            verdict=verdict,
            merged_sha=merged_sha,
        )

    # -- the write path ----------------------------------------------------
    def _apply(
        self,
        *,
        record: SubmissionRecord,
        actor: str,
        root: Path,
        branch: str,
        main_before: str,
        verdict: IntegrationVerdict,
        merged_sha: str | None,
    ) -> IntegrationOutcome:
        """Move the ref, reconcile, commit the state transaction; unwind on any failure."""
        now = self._clock()
        key = f"{record.submission_id}:{main_before}"
        self._store.record_attempt(
            AUDIT_INTEGRATION_STARTED,
            key=key,
            payload={
                "submissionId": record.submission_id,
                "repoId": record.repo_id,
                "workstreamId": record.workstream_id,
                "headSha": record.head_sha,
                "baseSha": record.base_sha,
                "mainBefore": main_before,
                "integratedBy": actor,
                "gates": [
                    {"name": gate.name, "ok": gate.ok, "detail": gate.detail}
                    for gate in verdict.gates
                ],
            },
            now=now,
        )
        self._emit(
            "integration.started",
            {
                "submissionId": record.submission_id,
                "repoId": record.repo_id,
                "workstreamId": record.workstream_id,
                "headSha": record.head_sha,
                "baseSha": record.base_sha,
                "mainBefore": main_before,
                "integratedBy": actor,
            },
        )
        try:
            advance.advance_branch(root, branch, record.head_sha, expected_old=main_before)
        except advance.GitRefusedError:
            # The ref moved between the gate read and the CAS (or a lock is held): we lost the race
            # and changed nothing. Answer with the truth as a **refusal** (task 5: the losing worker
            # has an action, so this is data, not an exception).
            now_main = self._main_head(root, branch)
            self._fail(record, actor, main_before, now_main, ["MAIN_MOVED"])
            verdict = self._with_blocker(
                verdict,
                IntegrationBlocker(
                    "MAIN_MOVED",
                    f"main moved to {now_main} between the checks and the update",
                ),
            )
            return self._outcome(
                record,
                integrated=False,
                main_before=main_before,
                main_after=now_main,
                verdict=verdict,
                reconciled=None,
                released=None,
                dirty=None,
            )
        except gitops.GitUnavailableError as exc:
            raise IntegrationServiceError(
                ADAPTER_UNAVAILABLE,
                MSG_GIT_UNAVAILABLE,
                main_before=main_before,
                main_after=main_before,
            ) from exc
        except gitops.GitTimeoutError as exc:
            raise IntegrationServiceError(
                INTERNAL, MSG_GIT_TIMEOUT, main_before=main_before, main_after=main_before
            ) from exc

        # From here on, `main` has moved: every failure must run the recorded rollback.
        has_checkout = self._checkout_check(root, branch) is True
        try:
            if has_checkout and not advance.reconcile_checkout(root, record.head_sha):
                return self._refuse_after_write(record, actor, root, branch, main_before, verdict)
            if self._main_head(root, branch) != record.head_sha:
                # A third party rewrote the ref under us (only a force can do that). Put our value
                # back and report the truth: main did not end up where we said it would.
                self._unwind(root, branch, main_before, record.head_sha)
                raise IntegrationServiceError(
                    INTEGRATION_BLOCKED,
                    MSG_REFUSED,
                    main_before=main_before,
                    main_after=self._main_head(root, branch),
                )
            self._store.commit_integration(
                submission_id=record.submission_id,
                workstream_id=record.workstream_id or "",
                integration_sha=record.head_sha,
                main_before=main_before,
                main_after=record.head_sha,
                integrated_by=actor,
                payload={
                    "repoId": record.repo_id,
                    "baseSha": record.base_sha,
                    "headSha": record.head_sha,
                },
                now=now,
            )
        except IntegrationStateError as exc:
            self._rollback_after_failure(root, branch, main_before, record.head_sha, record, actor)
            raise IntegrationServiceError(
                exc.code,
                MSG_REFUSED,
                main_before=main_before,
                main_after=main_before,
                rolled_back=True,
            ) from exc
        except BaseException:
            self._rollback_after_failure(root, branch, main_before, record.head_sha, record, actor)
            raise

        released, dirty = self._release(record)
        self._emit(
            "integration.succeeded",
            {
                "submissionId": record.submission_id,
                "repoId": record.repo_id,
                "workstreamId": record.workstream_id,
                "integrationSha": record.head_sha,
                "mainBefore": main_before,
                "mainAfter": record.head_sha,
                "integratedBy": actor,
                "worktreeReleased": released,
            },
        )
        return self._outcome(
            record,
            integrated=True,
            main_before=main_before,
            main_after=record.head_sha,
            verdict=verdict,
            reconciled=has_checkout,
            released=released,
            dirty=dirty,
            merged_sha=merged_sha,
        )

    def _refuse_after_write(
        self,
        record: SubmissionRecord,
        actor: str,
        root: Path,
        branch: str,
        main_before: str,
        verdict: IntegrationVerdict,
    ) -> IntegrationOutcome:
        """The checkout refused the update: undo the ref move and return the refusal.

        Reached only when the dry run said "fine" and the real `read-tree` still refused (a file
        changed between the two), i.e. the user is typing while the integration runs. Local work
        wins: `main` goes back, the checkout is untouched, and the answer is `CHECKOUT_DIRTY`.
        """
        self._unwind(root, branch, main_before, record.head_sha)
        verdict = self._with_blocker(
            verdict,
            IntegrationBlocker(
                "CHECKOUT_DIRTY",
                "the local checkout refused the update and was left untouched",
            ),
        )
        self._fail(record, actor, main_before, main_before, ["CHECKOUT_DIRTY"])
        return self._outcome(
            record,
            integrated=False,
            main_before=main_before,
            main_after=main_before,
            verdict=verdict,
            reconciled=False,
            released=None,
            dirty=None,
        )

    def _rollback_after_failure(
        self,
        root: Path,
        branch: str,
        main_before: str,
        head_sha: str,
        record: SubmissionRecord,
        actor: str,
    ) -> None:
        """Undo our own ref update and prove main is where it was (doc 19 §5)."""
        self._unwind(root, branch, main_before, head_sha)
        after = self._main_head(root, branch)
        self._fail(record, actor, main_before, after, ["ROLLED_BACK"])
        if after != main_before:  # pragma: no cover - only a broken repo or a racing force
            raise IntegrationServiceError(
                INTERNAL, MSG_ROLLBACK_FAILED, main_before=main_before, main_after=after
            )

    def _unwind(self, root: Path, branch: str, main_before: str, expected_current: str) -> None:
        """The recorded rollback: CAS the ref back, then make the checkout match it again."""
        try:
            advance.advance_branch(root, branch, main_before, expected_old=expected_current)
        except advance.GitRefusedError as exc:  # pragma: no cover - ref moved again under us
            raise IntegrationServiceError(
                INTERNAL,
                MSG_ROLLBACK_FAILED,
                main_before=main_before,
                main_after=self._main_head(root, branch),
            ) from exc
        except gitops.GitUnavailableError as exc:  # pragma: no cover
            raise IntegrationServiceError(
                ADAPTER_UNAVAILABLE,
                MSG_GIT_UNAVAILABLE,
                main_before=main_before,
                main_after=None,
            ) from exc
        except gitops.GitTimeoutError as exc:  # pragma: no cover
            raise IntegrationServiceError(
                INTERNAL, MSG_GIT_TIMEOUT, main_before=main_before, main_after=None
            ) from exc
        if self._checkout_check(root, branch) is True:
            advance.reconcile_checkout(root, main_before)

    def _release(self, record: SubmissionRecord) -> tuple[bool, bool | None]:
        """V02 `release`: keep every byte, report the truth; never undo a correct main."""
        if record.repo_id is None or record.bot_id is None:  # pragma: no cover - guarded by gates
            return False, None
        try:
            result = self._worktrees.release(record.repo_id, record.bot_id)
        except Exception:
            return False, None
        return bool(result.released), bool(result.dirty)

    # -- git reads ---------------------------------------------------------
    def _require_repo(self, repo_id: object) -> Repo:
        if not isinstance(repo_id, str) or not repo_id:
            raise IntegrationServiceError(INVALID_PARAMS, MSG_REPO_NOT_BOUND)
        repo = self._repos.get(repo_id)
        if repo is None:
            raise IntegrationServiceError(REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        try:
            usable = gitops.is_usable_repo(Path(repo.path))
        except gitops.GitUnavailableError as exc:
            raise IntegrationServiceError(ADAPTER_UNAVAILABLE, MSG_GIT_UNAVAILABLE) from exc
        except gitops.GitTimeoutError as exc:
            raise IntegrationServiceError(INTERNAL, MSG_GIT_TIMEOUT) from exc
        if not usable:
            raise IntegrationServiceError(REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        return repo

    def _main_head(self, root: Path, branch: str) -> str:
        """The default branch's current head (a hard failure when it cannot be read)."""
        try:
            head = gitops.resolve_commit(root, f"refs/heads/{branch}")
        except gitops.GitUnavailableError as exc:
            raise IntegrationServiceError(ADAPTER_UNAVAILABLE, MSG_GIT_UNAVAILABLE) from exc
        except gitops.GitTimeoutError as exc:
            raise IntegrationServiceError(INTERNAL, MSG_GIT_TIMEOUT) from exc
        if head is None:
            raise IntegrationServiceError(REPO_NOT_BOUND, MSG_MAIN_UNREADABLE)
        return head

    def _is_ancestor(self, root: Path, ancestor: str, descendant: str) -> bool:
        """`merge-base --is-ancestor`; "cannot prove it" is ``False`` (fail closed, never True)."""
        try:
            answer = gitops.is_ancestor(root, ancestor, descendant)
        except gitops.GitUnavailableError as exc:
            raise IntegrationServiceError(ADAPTER_UNAVAILABLE, MSG_GIT_UNAVAILABLE) from exc
        except gitops.GitTimeoutError as exc:
            raise IntegrationServiceError(INTERNAL, MSG_GIT_TIMEOUT) from exc
        return answer is True

    def _diff_paths(self, root: Path, base: str, head: str) -> tuple[str, ...]:
        """The changed paths of `base..head` (`--no-renames`: a rename shows both names)."""
        try:
            paths = gitops.diff_paths(root, base, head, three_dot=False)
        except gitops.GitUnavailableError as exc:
            raise IntegrationServiceError(ADAPTER_UNAVAILABLE, MSG_GIT_UNAVAILABLE) from exc
        except gitops.GitTimeoutError as exc:
            raise IntegrationServiceError(INTERNAL, MSG_GIT_TIMEOUT) from exc
        return () if paths is None else tuple(paths)

    def _checkout_check(self, root: Path, branch: str) -> bool | None:
        """Does this checkout have ``branch`` checked out (and a working tree at all)?

        ``True`` = yes, reconcile it; ``False`` = a checkout on another branch or a bare repository,
        nothing to reconcile; ``None`` = git could not answer (treated as "do not touch it", and the
        outcome reports ``reconciled=None``).
        """
        try:
            if advance.is_bare_repository(root):
                return False
            current = advance.checked_out_branch(root)
        except advance.BRANCH_ADVANCE_ERRORS:
            return None
        return current == branch

    def _merged_sha(self, record: SubmissionRecord) -> str | None:
        """The integration sha of an already-merged submission (spec D5: read from the ledger)."""
        prior = self._store.integration_record(record.submission_id)
        return None if prior is None else prior.integration_sha

    # -- validation helpers ------------------------------------------------
    @staticmethod
    def _checked_expected(value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not _is_object_id(value):
            raise IntegrationServiceError(INVALID_PARAMS, MSG_INVALID_EXPECTED)
        return value

    @staticmethod
    def _require_submission_id(value: object) -> str:
        canonical = normalize_submission_id(value)
        if canonical is None:
            raise IntegrationServiceError(INVALID_PARAMS, MSG_INVALID_SUBMISSION_ID)
        return canonical

    @staticmethod
    def _require_actor(value: object) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > _ACTOR_MAX_LENGTH:
            raise IntegrationServiceError(INVALID_PARAMS, MSG_INVALID_ACTOR)
        return value.strip()

    # -- result plumbing ---------------------------------------------------
    def _with_blocker(
        self, verdict: IntegrationVerdict, blocker: IntegrationBlocker
    ) -> IntegrationVerdict:
        """Add one late-discovered blocker (the checkout dry-run) to a passing verdict."""
        gate = IntegrationGate("checkout_ready", False, blocker.detail)
        blockers = (*verdict.blockers, blocker)
        return IntegrationVerdict(
            gates=(*verdict.gates, gate),
            blockers=blockers,
            matched_paths=verdict.matched_paths,
        )

    def _refuse(
        self,
        record: SubmissionRecord,
        actor: str,
        main_before: str,
        verdict: IntegrationVerdict,
    ) -> None:
        """Record and emit one refusal (no `integration.started`: nothing was started)."""
        self._fail(record, actor, main_before, main_before, [b.code for b in verdict.blockers])

    def _fail(
        self,
        record: SubmissionRecord,
        actor: str,
        main_before: str,
        main_after: str,
        codes: Sequence[str],
    ) -> None:
        """One audit row + one event for a failed/refused attempt (ids and shas only)."""
        now = self._clock()
        self._store.record_attempt(
            AUDIT_INTEGRATION_FAILED,
            key=f"{record.submission_id}:{main_before}:{now}",
            payload={
                "submissionId": record.submission_id,
                "repoId": record.repo_id,
                "workstreamId": record.workstream_id,
                "headSha": record.head_sha,
                "mainBefore": main_before,
                "mainAfter": main_after,
                "integratedBy": actor,
                "blockers": list(codes),
            },
            now=now,
        )
        self._emit(
            "integration.failed",
            {
                "submissionId": record.submission_id,
                "repoId": record.repo_id,
                "workstreamId": record.workstream_id,
                "headSha": record.head_sha,
                "mainBefore": main_before,
                "mainAfter": main_after,
                "integratedBy": actor,
                "blockers": list(codes),
            },
        )

    def _outcome(
        self,
        record: SubmissionRecord,
        *,
        integrated: bool,
        main_before: str,
        main_after: str,
        verdict: IntegrationVerdict,
        reconciled: bool | None,
        released: bool | None,
        dirty: bool | None,
        merged_sha: str | None = None,
    ) -> IntegrationOutcome:
        """Build the frozen outcome (refusal and success share one shape)."""
        codes = tuple(blocker.code for blocker in verdict.blockers)
        return IntegrationOutcome(
            integrated=integrated,
            submission_id=record.submission_id,
            repo_id=record.repo_id,
            workstream_id=record.workstream_id,
            integration_sha=record.head_sha if integrated else merged_sha,
            main_before=main_before,
            main_after=main_after,
            blockers=verdict.blockers,
            matched_paths=verdict.matched_paths,
            next_step=next_step_for(codes),
            refusal_code=None if integrated else INTEGRATION_BLOCKED,
            reconciled=reconciled,
            worktree_released=released,
            worktree_dirty=dirty,
            gates=verdict.gates,
        )

    def _emit(self, event: str, payload: Mapping[str, object]) -> None:
        """Emit one doc-19 §7 event to the injected sink (ids/shas only — never a path)."""
        if self._emit_sink is not None:
            self._emit_sink(event, payload)


def _is_object_id(value: str) -> bool:
    """SHA-1 40 / SHA-256 64, lowercase hex (the shape `gitops` refuses to abbreviate)."""
    return len(value) in (40, 64) and all(char in "0123456789abcdef" for char in value)


__all__ = [
    "IntegrateRequest",
    "IntegrationOutcome",
    "IntegrationService",
    "IntegrationServiceError",
    "RepoFactsSource",
    "RepoPolicySource",
    "SubmissionFactsSource",
    "WorkstreamFactsSource",
    "WorktreeReleaseSource",
]
