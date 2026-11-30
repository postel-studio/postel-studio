"""The submission + review-round service (V04, doc 19 §3–§4) — typed, framework-free.

Layer **L3** orchestration, the same discipline as :mod:`postel_studio.workstream_service` (V03):
it knows the repo domain (doc 19 §3's submission/round state machine, §4's review policy), reads the
workstream through an injected store, the checkout through V02's provider, the repo policy/protected
paths through V01's store, and writes rows through an injected :class:`SubmissionStateStore`. It
never imports ``api/``: D04b maps :class:`SubmissionServiceError` onto frames.

The five decisions that shape this module (the spec's D2–D7, one paragraph each):

1. **Submitting squashes, and the squash is one commit on the recorded base.** ``git commit-tree``
   of the tip's tree with the base as parent plus a compare-and-swap ``update-ref``; the WIP commit
   *messages* disappear, no file does (doc 19 §1/§3). The worktree follows the ref, so the Bot's
   checkout stays usable and clean.
2. **The reviewer's question is "what changed since I last looked".** ``diff(round_no=N)`` answers
   the delta `previous head..head`; the full `base..head` is the submission diff. Both come from
   S5's diff helpers — this module owns no diff implementation.
3. **One active submission per workstream, and the round loop is bounded.** The store enforces the
   first (D02's partial unique index plus a `BEGIN IMMEDIATE` pre-check), the service refuses the
   second (`ROUND_CAP = 10` → `rejected` with `ROUNDS_EXCEEDED`, or an audited override).
4. **Review policy is data, not a boolean.** :meth:`policy` returns doc 19 §4's four gates with a
   detail each, the effective mode after the documented downgrades, and a closed set of blocker
   codes — so U05 can render *why* auto-acceptance is blocked and V05 can consume the same record.
5. **V04 reports gates; it never integrates.** No ff-only merge, no `main` write, no rebase, no
   push: those are V05/V06. The submission states `accepted` and `merged` exist here only as
   vocabulary (``merged`` is unreachable in this slice, and a test says so).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from postel_studio.domain.models import Repo
from postel_studio.domain.repos import BoundRepo, ReviewPolicy, resolve_protected_paths
from postel_studio.domain.state import review_decision_error_code
from postel_studio.domain.submissions import (
    ACCEPTED,
    BUSY,
    CHANGES_REQUESTED,
    IN_REVIEW,
    INVALID_PARAMS,
    OPEN,
    ROUND_CAP,
    ROUND_CAP_REASON,
    SUBMISSION_ACTIVE,
    SUBMISSION_STATES,
    WORKTREE_CONFLICT,
    AutoAcceptance,
    CommentRecord,
    RoundRecord,
    SubmissionRecord,
    SubmissionStateError,
    SubmissionStateStore,
    SubmissionStats,
    body_error_code,
    evaluate_review_policy,
    new_submission_id,
    normalize_submission_id,
    review_comment_error_code,
    submission_transition_ok,
    title_error_code,
)
from postel_studio.domain.workstreams import (
    ACTIVE,
    WorkstreamRecord,
    is_workstream_id,
    normalize_workstream_id,
)
from postel_studio.gitops import repo as gitops
from postel_studio.gitops import worktrees as git_write
from postel_studio.gitops.worktree_provider import (
    REPO_NOT_BOUND as PROVIDER_REPO_NOT_BOUND,
)
from postel_studio.gitops.worktree_provider import (
    WORKTREE_CONFLICT as PROVIDER_WORKTREE_CONFLICT,
)
from postel_studio.gitops.worktree_provider import (
    WorktreeRecord,
)

#: Shape of a repo id (06 §2.1): the same 12 lowercase hex every path/token derivation requires.
_REPO_ID_RE: Final = re.compile(r"^[0-9a-f]{12}$")
#: A Bot id: opaque, but never empty and never path-shaped by us (V02/V03 validate their own use).
_BOT_ID_MAX_LENGTH: Final = 200
#: Default commit subject for a submission (kernel-generated, no user prose inside the *squash*
#: message: the title lives on the row and in the review request, not in the commit).
COMMIT_SUBJECT: Final = "submission"
#: The diff payload cap for one response (the S5/U16 boundary sets the same order of magnitude).
DEFAULT_DIFF_BYTES: Final = gitops.DIFF_MAX_BYTES

# Fixed messages: readable, no user input, no path, no git output (05 §4.2). The code is the
# contract; the text may change without a protocol break.
MSG_INVALID_SUBMISSION_ID: Final = "submission id is not a sub_ + ULID id"
MSG_MISSING_SUBMISSION: Final = "no submission is recorded for this id"
MSG_INVALID_WORKSTREAM_ID: Final = "workstream id is not a ws_ + ULID id"
MSG_MISSING_WORKSTREAM: Final = "no workstream is recorded for this id"
MSG_INACTIVE_WORKSTREAM: Final = "the workstream is not active and cannot be submitted"
MSG_REPO_NOT_BOUND: Final = "the repository is not bound or no longer a usable git repository"
MSG_BUSY_ACTIVE: Final = "this workstream already has an active submission"
MSG_NO_CHECKOUT: Final = "the Bot has no checkout for this workstream"
MSG_WRONG_BRANCH: Final = "the checkout is not on the workstream branch"
MSG_DIRTY_CHECKOUT: Final = "the checkout has uncommitted changes; checkpoint them first"
MSG_NO_COMMITS: Final = "the branch has no commits on top of its base"
MSG_BASE_NOT_ANCESTOR: Final = "the recorded base is no longer contained by the branch"
MSG_CONFLICT_STATE: Final = "the submission is not in a state that allows this"
MSG_NO_OPEN_ROUND: Final = "the submission has no open review round"
MSG_NO_NEW_COMMITS: Final = "the branch has no commits since the last round"
MSG_TITLE_INVALID: Final = "the submission title is empty or too long"
MSG_BODY_INVALID: Final = "the submission body is too long"
MSG_INVALID_BOT_ID: Final = "bot id is missing or not a string"
MSG_INVALID_REVIEWER: Final = "reviewer Bot does not exist"
MSG_COMMENT_INVALID: Final = (
    "the review comment is missing a valid body, author, severity or anchor"
)
MSG_INTERNAL: Final = "the kernel could not complete the submission operation"
MSG_GIT_UNAVAILABLE: Final = "the git executable is not available"
MSG_GIT_TIMEOUT: Final = "the git command timed out"
MSG_GIT_REFUSED: Final = "git refused to answer"


class SubmissionServiceError(Exception):
    """A typed service failure: ``code`` is an existing 07 §1.3 code (spec §4 B46).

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


class RepoPolicySource(Protocol):
    """What this service needs from V01's binding store: the policy and the protected list."""

    def get(self, repo_id: str) -> BoundRepo | None: ...


class WorkstreamFactsSource(Protocol):
    """What this service needs from V03's store (read-only)."""

    def get(self, workstream_id: str) -> WorkstreamRecord | None: ...


class WorktreeFactsSource(Protocol):
    """What this service needs from V02's store (read-only)."""

    def get(self, repo_id: str, bot_id: str) -> WorktreeRecord | None: ...


class ReviewerSource(Protocol):
    """The maintainer side of doc 19 §4: which Bot would auto-accept, and is it still here?

    V04 has no reviewer roster of its own (D03's Bot table is the only place a Bot lives), so the
    caller injects this read: ``reviewer_for(repo_id, worker_bot_id)`` returns the maintainer Bot's
    id, or ``None`` when this repo has no distinct live reviewer. U09/D04b wire it to the real
    roster; tests inject a deterministic answer. The service never guesses a reviewer.
    """

    def reviewer_for(self, repo_id: str, worker_bot_id: str) -> tuple[str, bool] | None: ...


@dataclass(frozen=True, slots=True)
class SubmitRequest:
    """One submission attempt. ``workstream_id`` identifies the branch to squash."""

    workstream_id: str
    title: str
    body: str | None = None


@dataclass(frozen=True, slots=True)
class SubmitResult:
    """The recorded submission, the round it opened and what the call actually did."""

    submission: SubmissionRecord
    round: RoundRecord
    stat: SubmissionStats
    squashed: bool


@dataclass(frozen=True, slots=True)
class DecisionResult:
    """A recorded decision: the moved submission, the closed round and the decision row's author."""

    submission: SubmissionRecord
    round: RoundRecord
    decision: str
    decided_by: str


@dataclass(frozen=True, slots=True)
class CommentResult:
    """One recorded review comment and the round it landed on."""

    comment: CommentRecord
    round_no: int


@dataclass(frozen=True, slots=True)
class SubmissionDiff:
    """The diff U05 renders (spec D7).

    | field | meaning |
    |---|---|
    | `base_sha` / `head_sha` | the pair diffed (`base..head`; `prev..head` per round) |
    | `stat` | `gitops.DiffStat` equivalent, `None` when the pair is unknown |
    | `patch` | the full patch text (possibly `""`), `None` when git could not answer |
    | `truncated` | `True` when the payload hit `max_bytes` |
    | `available` / `reason` | `False` + a fixed reason when there is nothing to diff |
    | `round_no` | the round this delta belongs to, `None` for the whole submission |
    """

    submission_id: str
    round_no: int | None
    base_sha: str | None
    head_sha: str | None
    stat: SubmissionStats | None
    patch: str | None
    truncated: bool
    available: bool
    reason: str | None


@dataclass(frozen=True, slots=True)
class SubmissionDetail:
    """Everything one submission page needs in one read (U05's `submission.get`)."""

    submission: SubmissionRecord
    rounds: tuple[RoundRecord, ...]
    comments: tuple[tuple[int, tuple[CommentRecord, ...]], ...]
    stat: SubmissionStats | None
    policy: AutoAcceptance


class SubmissionService:
    """Submit, review, decide, abandon; expose policy and diffs for U05/V05.

    ``store``/``workstreams``/``worktrees``/``repos``/``bindings`` are injected (the service has no
    SQLite of its own); ``clock`` and ``id_factory`` are injectable so tests can pin ``created_at``
    and the id; ``emit`` receives doc 19 §7 events.
    """

    def __init__(
        self,
        store: SubmissionStateStore,
        *,
        workstreams: WorkstreamFactsSource,
        worktrees: WorktreeFactsSource,
        repos: RepoFactsSource,
        bindings: RepoPolicySource,
        reviewers: ReviewerSource,
        clock: Callable[[], float] | None = None,
        emit: Callable[[str, Mapping[str, object]], None] | None = None,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self._store = store
        self._workstreams = workstreams
        self._worktrees = worktrees
        self._repos = repos
        self._bindings = bindings
        self._reviewers = reviewers
        self._clock = clock if clock is not None else time.time
        self._emit_sink = emit
        self._id_factory = id_factory if id_factory is not None else new_submission_id

    # -- reads -------------------------------------------------------------
    def get(self, submission_id: object) -> SubmissionRecord | None:
        """One submission by id (case-normalised); ``None`` for a malformed or unknown id."""
        checked = self._canonical_id(submission_id)
        return None if checked is None else self._store.get(checked)

    def list_for_repo(self, repo_id: object) -> list[SubmissionRecord]:
        """Every submission of a repo, newest first. An unbound repo is an empty list."""
        return self._store.list_for_repo(self._checked_repo_id(repo_id))

    def active_for_workstream(self, workstream_id: object) -> SubmissionRecord | None:
        """The workstream's active submission, or ``None`` (the Inbox's "in review" marker)."""
        canonical = normalize_workstream_id(workstream_id)
        return None if canonical is None else self._store.active_for_workstream(canonical)

    def rounds(self, submission_id: object) -> list[RoundRecord]:
        """Every round of one submission, `round_no` ascending."""
        checked = self._canonical_id(submission_id)
        if checked is None:
            raise SubmissionServiceError(INVALID_PARAMS, MSG_INVALID_SUBMISSION_ID)
        if self._store.get(checked) is None:
            raise SubmissionServiceError(INVALID_PARAMS, MSG_MISSING_SUBMISSION)
        return self._store.rounds(checked)

    def detail(self, submission_id: object) -> SubmissionDetail:
        """The submission, its rounds, the comments per round, the stat snapshot and the policy."""
        record = self._require_submission(submission_id)
        rounds = self._store.rounds(record.submission_id)
        comments = tuple(
            (item.round_no, tuple(self._store.comments(item.round_id))) for item in rounds
        )
        return SubmissionDetail(
            submission=record,
            rounds=tuple(rounds),
            comments=comments,
            stat=self._store.stats(record.submission_id),
            policy=self._policy_for(record),
        )

    # -- submit ------------------------------------------------------------
    def submit(self, request: SubmitRequest) -> SubmitResult:
        """Squash the workstream's WIP into one submission commit and open round 1.

        Validation order is deliberate: identity shapes, then the workstream (state), then the
        competing submission (``BUSY`` — the caller's real answer), then the checkout and git facts,
        and only then any write. The squash happens **before** the row insert, so a refused insert
        leaves a squashed branch the caller can retry with (idempotent: the head is already one
        commit on the base, and the second submit then sees no new commits and says so).
        """
        workstream_id = self._require_workstream_id(request.workstream_id)
        title_code = title_error_code(request.title)
        if title_code is not None:
            raise SubmissionServiceError(title_code, MSG_TITLE_INVALID)
        body_code = body_error_code(request.body)
        if body_code is not None:
            raise SubmissionServiceError(body_code, MSG_BODY_INVALID)
        workstream = self._require_active_workstream(workstream_id)
        repo = self._require_repo(workstream.repo_id)
        if self._store.active_for_workstream(workstream_id) is not None:
            raise SubmissionServiceError(BUSY, MSG_BUSY_ACTIVE)
        head_sha, stat, previous_head = self._prepare_head(repo, workstream)
        now = self._clock()
        submission_id = self._resolve_submission_id()
        round_id = self._round_id_for(submission_id, 1)
        try:
            record = self._store.insert(
                submission_id=submission_id,
                repo_id=workstream.repo_id,
                workstream_id=workstream.workstream_id,
                bot_id=workstream.bot_id,
                head_sha=head_sha,
                base_sha=workstream.base_sha,
                title=request.title,
                body=request.body,
                state=OPEN,
                round_id=round_id,
                stat=stat,
                now=now,
            )
        except SubmissionStateError as exc:
            raise SubmissionServiceError(exc.code, exc.message) from exc
        self._emit(
            "submission.created",
            {
                "submissionId": record.submission_id,
                "repoId": record.repo_id,
                "workstreamId": record.workstream_id,
                "botId": record.bot_id,
                "state": record.state,
                "headSha": record.head_sha,
                "baseSha": record.base_sha,
                "title": record.title,
                "filesChanged": stat.files_changed,
                "insertions": stat.insertions,
                "deletions": stat.deletions,
            },
        )
        return SubmitResult(
            submission=record,
            round=RoundRecord(
                round_id=round_id,
                submission_id=record.submission_id,
                round_no=1,
                state="open",
                reviewer_bot_id=None,
                started_at=now,
                finished_at=None,
                decision=None,
                head_sha=head_sha,
                base_sha=workstream.base_sha,
            ),
            stat=stat,
            squashed=head_sha != previous_head,
        )

    # -- review ------------------------------------------------------------
    def start_review(
        self, submission_id: object, *, reviewer_bot_id: object = None
    ) -> SubmissionRecord:
        """`open → in_review` (doc 19 §3's `review.start` edge); idempotent.

        A reviewer Bot id, when given, must exist and not be tombstoned; it is recorded on the
        **open round** so U05 can name the reviewer. Reviewing is optional bookkeeping: a decision
        works from `open` too (spec D2).
        """
        record = self._require_submission(submission_id)
        reviewer = self._checked_reviewer(reviewer_bot_id)
        if not submission_transition_ok(record.state, IN_REVIEW) and record.state != IN_REVIEW:
            raise SubmissionServiceError(WORKTREE_CONFLICT, MSG_CONFLICT_STATE)
        try:
            updated = self._store.start_review(
                record.submission_id, reviewer_bot_id=reviewer, now=self._clock()
            )
        except SubmissionStateError as exc:
            raise SubmissionServiceError(exc.code, exc.message) from exc
        self._emit(
            "submission.updated",
            {
                "submissionId": updated.submission_id,
                "state": updated.state,
                "reviewerBotId": reviewer,
            },
        )
        return updated

    def comment(
        self,
        submission_id: object,
        body: object,
        *,
        author_kind: object,
        round_no: object = None,
        path: object = None,
        line: object = None,
        bot_id: object = None,
        severity: object = None,
    ) -> CommentResult:
        """Append one review comment to the submission's open round (spec D4)."""
        record = self._require_submission(submission_id)
        code = review_comment_error_code(
            body=body, author_kind=author_kind, severity=severity, path=path, line=line
        )
        if code is not None:
            raise SubmissionServiceError(code, MSG_COMMENT_INVALID)
        if round_no is not None and (
            isinstance(round_no, bool) or not isinstance(round_no, int) or round_no < 1
        ):
            raise SubmissionServiceError(INVALID_PARAMS, MSG_COMMENT_INVALID)
        author_bot = self._checked_bot(bot_id)
        comment_id = "cmt_" + self._id_factory()[len("sub_") :]
        try:
            round_record, comment = self._store.add_comment(
                record.submission_id,
                comment_id=comment_id,
                round_no=round_no,
                path=path if isinstance(path, str) else None,
                line=line if isinstance(line, int) and not isinstance(line, bool) else None,
                body=str(body),
                author_kind=str(author_kind),
                bot_id=author_bot,
                severity=severity if isinstance(severity, str) else None,
                now=self._clock(),
            )
        except SubmissionStateError as exc:
            raise SubmissionServiceError(exc.code, exc.message) from exc
        self._emit(
            "review.comment_added",
            {
                "submissionId": record.submission_id,
                "roundNo": round_record.round_no,
                "commentId": comment.comment_id,
                "authorKind": comment.author_kind,
                "botId": comment.bot_id,
                "severity": comment.severity,
                "path": comment.path,
                "line": comment.line,
            },
        )
        return CommentResult(comment=comment, round_no=round_record.round_no)

    def decide(
        self, submission_id: object, decision: object, *, decided_by: object, body: object = None
    ) -> DecisionResult:
        """Record a decision: closes the open round and moves the submission, atomically."""
        code = review_decision_error_code(decision)
        if code is not None:
            raise SubmissionServiceError(code, MSG_COMMENT_INVALID)
        if not isinstance(decided_by, str) or not decided_by.strip():
            raise SubmissionServiceError(INVALID_PARAMS, MSG_COMMENT_INVALID)
        body_code = body_error_code(body)
        if body_code is not None:
            raise SubmissionServiceError(body_code, MSG_BODY_INVALID)
        record = self._require_submission(submission_id)
        # B24: a workstream abandoned mid-review must not be decided behind the user's back.
        workstream = self._workstream_of(record)
        if workstream is not None and workstream.state != ACTIVE:
            raise SubmissionServiceError(WORKTREE_CONFLICT, MSG_INACTIVE_WORKSTREAM)
        try:
            updated, round_record = self._store.decide(
                record.submission_id,
                str(decision),
                decided_by=decided_by.strip(),
                body=body if isinstance(body, str) else None,
                now=self._clock(),
            )
        except SubmissionStateError as exc:
            raise SubmissionServiceError(exc.code, exc.message) from exc
        self._emit(
            "review.decided",
            {
                "submissionId": updated.submission_id,
                "state": updated.state,
                "roundNo": round_record.round_no,
                "decision": str(decision),
                "decidedBy": decided_by.strip(),
            },
        )
        return DecisionResult(
            submission=updated,
            round=round_record,
            decision=str(decision),
            decided_by=decided_by.strip(),
        )

    def resubmit(
        self,
        submission_id: object,
        *,
        override_cap: bool = False,
        override_reason: object = None,
        actor: object = None,
    ) -> SubmitResult:
        """New head after `changes_requested` → round `round_no + 1` (doc 19 §3), cap-bounded.

        When the cap refuses, the submission moves to `rejected` with `ROUNDS_EXCEEDED` recorded on
        its audit row (spec D6) and the round is **not** opened; `result.round` is the closed round,
        `result.squashed` is `False`. An override needs a reason (and an actor) and writes an audit
        row; it then opens the over-cap round like any other.
        """
        record = self._require_submission(submission_id)
        if record.state != CHANGES_REQUESTED:
            raise SubmissionServiceError(WORKTREE_CONFLICT, MSG_CONFLICT_STATE)
        if override_cap:
            if not isinstance(override_reason, str) or not override_reason.strip():
                raise SubmissionServiceError(INVALID_PARAMS, MSG_CONFLICT_STATE)
            if not isinstance(actor, str) or not actor.strip():
                raise SubmissionServiceError(INVALID_PARAMS, MSG_CONFLICT_STATE)
        workstream = self._require_active_workstream(self._workstream_id_of(record))
        repo = self._require_repo(workstream.repo_id)
        head_sha, stat, base_sha = self._prepare_resubmission(repo, workstream, record)
        now = self._clock()
        round_id = self._round_id_for(record.submission_id, self._next_round_no(record))
        try:
            if override_cap:
                self._store.record_cap_override(
                    record.submission_id,
                    round_no=self._next_round_no(record),
                    actor=str(actor).strip(),
                    reason=str(override_reason).strip(),
                    now=now,
                )
            outcome = self._store.try_open_round(
                record.submission_id,
                round_id=round_id,
                head_sha=head_sha,
                base_sha=base_sha,
                stat=stat,
                now=now,
                allow_over_cap=override_cap,
            )
            if outcome.round is None:  # the cap refused the write: reject, do not loop
                rejected = self._store.reject_for_round_cap(
                    record.submission_id,
                    reason=ROUND_CAP_REASON,
                    round_no=outcome.round_no,
                    now=now,
                )
                self._emit(
                    "submission.rejected",
                    {
                        "submissionId": rejected.submission_id,
                        "state": rejected.state,
                        "reason": ROUND_CAP_REASON,
                        "roundNo": outcome.round_no,
                    },
                )
                closed = self._store.rounds(rejected.submission_id)[-1]
                return SubmitResult(submission=rejected, round=closed, stat=stat, squashed=False)
        except SubmissionStateError as exc:
            raise SubmissionServiceError(exc.code, exc.message) from exc
        updated = self._store.get(record.submission_id)
        assert updated is not None  # the round was just opened in one transaction
        self._emit(
            "review.round_started",
            {
                "submissionId": updated.submission_id,
                "roundNo": outcome.round.round_no,
                "headSha": head_sha,
                "baseSha": base_sha,
                "title": updated.title,
            },
        )
        return SubmitResult(submission=updated, round=outcome.round, stat=stat, squashed=True)

    # -- abandon -----------------------------------------------------------
    def abandon(self, submission_id: object) -> SubmissionRecord:
        """`active → abandoned` and the open round with it; the branch and commits are kept."""
        record = self._require_submission(submission_id)
        try:
            updated, changed = self._store.abandonment(record.submission_id, now=self._clock())
        except SubmissionStateError as exc:
            raise SubmissionServiceError(exc.code, exc.message) from exc
        if changed:
            self._emit(
                "submission.abandoned",
                {
                    "submissionId": updated.submission_id,
                    "state": updated.state,
                    "workstreamId": updated.workstream_id,
                },
            )
        return updated

    def abandon_for_workstream(self, workstream_id: object) -> SubmissionRecord | None:
        """Abandon the workstream's active submission (V03's `abandon` calls this, spec B25)."""
        active = self.active_for_workstream(workstream_id)
        return None if active is None else self.abandon(active.submission_id)

    # -- review policy -----------------------------------------------------
    def policy(self, submission_id: object) -> AutoAcceptance:
        """doc 19 §4's verdict for one submission: effective mode, four gates, blocker codes."""
        return self._policy_for(self._require_submission(submission_id))

    def _policy_for(self, record: SubmissionRecord) -> AutoAcceptance:
        bound = self._bindings.get(record.repo_id or "")
        configured = ReviewPolicy.AUTO.value if bound is None else bound.review_policy.value
        patterns = resolve_protected_paths(None) if bound is None else bound.protected_paths
        changed = self._changed_paths(record)
        worker = None if record.bot_id is None else self._store.bot_facts(record.bot_id)
        reviewer, reviewer_deleted = self._maintainer(record)
        main_sha, main_checked = self._main_head(record)
        return evaluate_review_policy(
            configured=configured,
            changed_paths=changed,
            protected_patterns=patterns,
            worker_permission=None if worker is None else worker.permission,
            worker_bot_id=record.bot_id or "",
            reviewer_bot_id=reviewer,
            reviewer_deleted=reviewer_deleted,
            decision=self._store.latest_decision(record.submission_id),
            base_sha=record.base_sha,
            main_sha=main_sha,
            main_checked=main_checked,
        )

    def _maintainer(self, record: SubmissionRecord) -> tuple[str | None, bool]:
        """`(reviewer_bot_id, reviewer_deleted)` from the injected roster (doc 19 §4/§9).

        An empty answer means "no maintainer side exists for this repo", which the policy record
        reports as `NO_REVIEWER` and which forces `manual` — never as "auto is fine".
        """
        if record.repo_id is None or record.bot_id is None:
            return None, False
        found = self._reviewers.reviewer_for(record.repo_id, record.bot_id)
        if found is None:
            return None, False
        reviewer, deleted = found
        return reviewer, deleted

    def _changed_paths(self, record: SubmissionRecord) -> tuple[str, ...]:
        """The submission's changed paths (read from git; the protected-path gate's input)."""
        repo = self._repos.get(record.repo_id or "")
        if repo is None:
            return ()
        try:
            paths = gitops.diff_paths(
                Path(repo.path), record.base_sha, record.head_sha, three_dot=False
            )
        except gitops.GIT_ERRORS:
            return ()
        return () if paths is None else tuple(paths)

    def _main_head(self, record: SubmissionRecord) -> tuple[str | None, bool]:
        """The default branch's current head and whether it could be read at all."""
        repo = self._repos.get(record.repo_id or "")
        if repo is None or repo.default_branch is None:
            return None, False
        try:
            head = gitops.resolve_commit(Path(repo.path), f"refs/heads/{repo.default_branch}")
        except gitops.GIT_ERRORS:
            return None, False
        return head, head is not None

    # -- diff --------------------------------------------------------------
    def diff(
        self,
        submission_id: object,
        *,
        round_no: object = None,
        max_bytes: int = DEFAULT_DIFF_BYTES,
    ) -> SubmissionDiff:
        """The submission diff (`base..head`) or one round's delta (spec D7)."""
        record = self._require_submission(submission_id)
        if round_no is not None and (
            isinstance(round_no, bool) or not isinstance(round_no, int) or round_no < 1
        ):
            raise SubmissionServiceError(INVALID_PARAMS, MSG_NO_OPEN_ROUND)
        repo = self._repos.get(record.repo_id or "")
        if repo is None:
            raise SubmissionServiceError(PROVIDER_REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        root = Path(repo.path)
        if round_no is None:
            return self._diff_for(
                record.submission_id, None, root, record.base_sha, record.head_sha, max_bytes
            )
        rounds = self._store.rounds(record.submission_id)
        target = next((item for item in rounds if item.round_no == round_no), None)
        if target is None:
            raise SubmissionServiceError(INVALID_PARAMS, MSG_NO_OPEN_ROUND)
        if target.round_no == 1:  # round 1 reviews the submission itself: no previous head
            return self._diff_for(
                record.submission_id,
                1,
                root,
                record.base_sha,
                target.head_sha or record.head_sha,
                max_bytes,
            )
        previous = next((item for item in rounds if item.round_no == target.round_no - 1), None)
        base_sha = None if previous is None else previous.head_sha
        if base_sha is None or target.head_sha is None:
            return SubmissionDiff(
                submission_id=record.submission_id,
                round_no=target.round_no,
                base_sha=base_sha,
                head_sha=target.head_sha,
                stat=None,
                patch=None,
                truncated=False,
                available=False,
                reason="the previous round's head is not recorded",
            )
        return self._diff_for(
            record.submission_id, target.round_no, root, base_sha, target.head_sha, max_bytes
        )

    def _diff_for(
        self,
        submission_id: str,
        round_no: int | None,
        root: Path,
        base_sha: str,
        head_sha: str,
        max_bytes: int,
    ) -> SubmissionDiff:
        try:
            stat = gitops.diff_stat(root, base_sha, head_sha, three_dot=False)
            if stat is None:
                return SubmissionDiff(
                    submission_id=submission_id,
                    round_no=round_no,
                    base_sha=base_sha,
                    head_sha=head_sha,
                    stat=None,
                    patch=None,
                    truncated=False,
                    available=False,
                    reason="git could not diff these two commits",
                )
            patch = gitops.diff_patch(
                root, base_sha, head_sha, max_bytes=max_bytes, three_dot=False
            )
        except gitops.GitUnavailableError as exc:
            raise SubmissionServiceError("ADAPTER_UNAVAILABLE", MSG_GIT_UNAVAILABLE) from exc
        except gitops.GitTimeoutError as exc:
            raise SubmissionServiceError("INTERNAL", MSG_GIT_TIMEOUT) from exc
        if patch is None:
            return SubmissionDiff(
                submission_id=submission_id,
                round_no=round_no,
                base_sha=base_sha,
                head_sha=head_sha,
                stat=SubmissionStats(stat.files_changed, stat.insertions, stat.deletions),
                patch=None,
                truncated=False,
                available=False,
                reason="git could not produce the patch",
            )
        return SubmissionDiff(
            submission_id=submission_id,
            round_no=round_no,
            base_sha=base_sha,
            head_sha=head_sha,
            stat=SubmissionStats(stat.files_changed, stat.insertions, stat.deletions),
            patch=patch,
            truncated=len(patch.encode("utf-8")) >= max_bytes,
            available=True,
            reason=None,
        )

    # -- git writes (all through the declared write surface) ----------------
    def _prepare_head(
        self, repo: Repo, workstream: WorkstreamRecord
    ) -> tuple[str, SubmissionStats, str]:
        """Validate the checkout, squash the WIP; return `(head, stat, previous head)`.

        The previous head is returned so `SubmitResult.squashed` reports a fact ("the branch tip
        moved") instead of an assumption.
        """
        checkout = self._checkout_of(repo, workstream)
        head = self._head_of_checkout(checkout)
        if head == workstream.base_sha:
            raise SubmissionServiceError(INVALID_PARAMS, MSG_NO_COMMITS)
        ancestor = self._is_ancestor(Path(repo.path), workstream.base_sha, head)
        if ancestor is not True:
            raise SubmissionServiceError(WORKTREE_CONFLICT, MSG_BASE_NOT_ANCESTOR)
        squashed = self._squash(repo, workstream, head)
        stat = self._stat(Path(repo.path), workstream.base_sha, squashed)
        return squashed, stat, head

    def _prepare_resubmission(
        self, repo: Repo, workstream: WorkstreamRecord, record: SubmissionRecord
    ) -> tuple[str, SubmissionStats, str]:
        """Validate the new head, decide the base (kept or rebased), squash; return the triple."""
        checkout = self._checkout_of(repo, workstream)
        head = self._head_of_checkout(checkout)
        if head == record.head_sha:
            raise SubmissionServiceError(INVALID_PARAMS, MSG_NO_NEW_COMMITS)
        root = Path(repo.path)
        main_head = self._main_head(record)[0]
        if main_head is not None and self._is_ancestor(root, main_head, head) is True:
            # The worker rebased onto the current main: adopt it as the base, so the submission
            # diff (and the "main unchanged since base" gate) describes the worker's own changes
            # instead of re-attributing main's commits to the submission.
            base_sha = main_head
        elif self._is_ancestor(root, record.base_sha, head) is True:
            base_sha = record.base_sha  # main moved but the branch was not rebased: keep the base
        else:
            raise SubmissionServiceError(WORKTREE_CONFLICT, MSG_BASE_NOT_ANCESTOR)
        squashed = self._squash(repo, workstream, head, base_sha=base_sha)
        stat = self._stat(root, base_sha, squashed)
        return squashed, stat, base_sha

    def _squash(
        self, repo: Repo, workstream: WorkstreamRecord, head: str, *, base_sha: str | None = None
    ) -> str:
        """Collapse `head` onto the base through `gitops/worktrees.squash_branch`."""
        base = workstream.base_sha if base_sha is None else base_sha
        try:
            return git_write.squash_branch(
                Path(repo.path),
                workstream.branch,
                base_sha=base,
                head_sha=head,
                message=COMMIT_SUBJECT,
            )
        except git_write.GitRefusedError as exc:
            raise SubmissionServiceError(WORKTREE_CONFLICT, MSG_GIT_REFUSED) from exc
        except gitops.GitUnavailableError as exc:
            raise SubmissionServiceError("ADAPTER_UNAVAILABLE", MSG_GIT_UNAVAILABLE) from exc
        except gitops.GitTimeoutError as exc:
            raise SubmissionServiceError("INTERNAL", MSG_GIT_TIMEOUT) from exc

    def _checkout_of(self, repo: Repo, workstream: WorkstreamRecord) -> Path:
        """The Bot's checkout for this workstream: recorded row, right branch, clean tree."""
        record = self._worktrees.get(workstream.repo_id, workstream.bot_id)
        if record is None:
            raise SubmissionServiceError(PROVIDER_WORKTREE_CONFLICT, MSG_NO_CHECKOUT)
        path = Path(record.path)
        if record.branch != workstream.branch:
            raise SubmissionServiceError(PROVIDER_WORKTREE_CONFLICT, MSG_WRONG_BRANCH)
        if not path.is_dir():
            raise SubmissionServiceError(PROVIDER_WORKTREE_CONFLICT, MSG_NO_CHECKOUT)
        try:
            dirty = git_write.is_dirty(path)
        except git_write.GIT_WRITE_ERRORS as exc:
            raise SubmissionServiceError(PROVIDER_WORKTREE_CONFLICT, MSG_WRONG_BRANCH) from exc
        if dirty:
            raise SubmissionServiceError(WORKTREE_CONFLICT, MSG_DIRTY_CHECKOUT)
        return path

    def _head_of_checkout(self, checkout: Path) -> str:
        try:
            return git_write.head_commit(checkout)
        except git_write.GIT_WRITE_ERRORS as exc:
            raise SubmissionServiceError(PROVIDER_WORKTREE_CONFLICT, MSG_NO_CHECKOUT) from exc

    def _stat(self, root: Path, base_sha: str, head_sha: str) -> SubmissionStats:
        try:
            stat = gitops.diff_stat(root, base_sha, head_sha, three_dot=False)
        except gitops.GitUnavailableError as exc:
            raise SubmissionServiceError("ADAPTER_UNAVAILABLE", MSG_GIT_UNAVAILABLE) from exc
        except gitops.GitTimeoutError as exc:
            raise SubmissionServiceError("INTERNAL", MSG_GIT_TIMEOUT) from exc
        if stat is None:
            raise SubmissionServiceError(WORKTREE_CONFLICT, MSG_BASE_NOT_ANCESTOR)
        return SubmissionStats(stat.files_changed, stat.insertions, stat.deletions)

    def _is_ancestor(self, root: Path, ancestor: str, descendant: str) -> bool | None:
        try:
            return gitops.is_ancestor(root, ancestor, descendant)
        except gitops.GitUnavailableError as exc:
            raise SubmissionServiceError("ADAPTER_UNAVAILABLE", MSG_GIT_UNAVAILABLE) from exc
        except gitops.GitTimeoutError as exc:
            raise SubmissionServiceError("INTERNAL", MSG_GIT_TIMEOUT) from exc

    # -- validation helpers ------------------------------------------------
    @staticmethod
    def _checked_repo_id(value: object) -> str:
        if not isinstance(value, str) or _REPO_ID_RE.fullmatch(value) is None:
            raise SubmissionServiceError(INVALID_PARAMS, MSG_REPO_NOT_BOUND)
        return value

    @staticmethod
    def _checked_bot(value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or not value or len(value) > _BOT_ID_MAX_LENGTH:
            raise SubmissionServiceError(INVALID_PARAMS, MSG_INVALID_BOT_ID)
        return value

    def _checked_reviewer(self, value: object) -> str | None:
        checked = self._checked_bot(value)
        if checked is None:
            return None
        facts = self._store.bot_facts(checked)
        if facts is None or facts.deleted:
            raise SubmissionServiceError(INVALID_PARAMS, MSG_INVALID_REVIEWER)
        return checked

    @staticmethod
    def _canonical_id(value: object) -> str | None:
        return normalize_submission_id(value)

    def _resolve_submission_id(self) -> str:
        candidate = self._id_factory()
        canonical = normalize_submission_id(candidate)
        if canonical is None:  # pragma: no cover - a broken id factory is a code defect
            raise SubmissionServiceError("INTERNAL", MSG_INTERNAL)
        return canonical

    def _round_id_for(self, submission_id: str, round_no: int) -> str:
        """Round id derived from the submission id + round number (deterministic, unique)."""
        return f"rnd_{submission_id[len('sub_') :].lower()}_{round_no}"

    def _require_submission_id(self, value: object) -> str:
        canonical = self._canonical_id(value)
        if canonical is None:
            raise SubmissionServiceError(INVALID_PARAMS, MSG_INVALID_SUBMISSION_ID)
        return canonical

    def _require_submission(self, value: object) -> SubmissionRecord:
        canonical = self._require_submission_id(value)
        record = self._store.get(canonical)
        if record is None:
            raise SubmissionServiceError(INVALID_PARAMS, MSG_MISSING_SUBMISSION)
        return record

    def _require_workstream_id(self, value: object) -> str:
        if not is_workstream_id(value):
            raise SubmissionServiceError(INVALID_PARAMS, MSG_INVALID_WORKSTREAM_ID)
        canonical = normalize_workstream_id(value)
        if canonical is None:  # pragma: no cover - is_workstream_id implies normalisable
            raise SubmissionServiceError(INVALID_PARAMS, MSG_INVALID_WORKSTREAM_ID)
        return canonical

    def _workstream_of(self, record: SubmissionRecord) -> WorkstreamRecord | None:
        workstream_id = record.workstream_id
        return None if workstream_id is None else self._workstreams.get(workstream_id)

    def _workstream_id_of(self, record: SubmissionRecord) -> str:
        workstream_id = record.workstream_id
        if workstream_id is None:
            raise SubmissionServiceError(WORKTREE_CONFLICT, MSG_MISSING_WORKSTREAM)
        return workstream_id

    def _require_active_workstream(self, workstream_id: str) -> WorkstreamRecord:
        record = self._workstreams.get(workstream_id)
        if record is None:
            raise SubmissionServiceError(INVALID_PARAMS, MSG_MISSING_WORKSTREAM)
        if record.state != ACTIVE:
            raise SubmissionServiceError(WORKTREE_CONFLICT, MSG_INACTIVE_WORKSTREAM)
        return record

    def _require_repo(self, repo_id: str) -> Repo:
        repo = self._repos.get(repo_id)
        if repo is None:
            raise SubmissionServiceError(PROVIDER_REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        root = Path(repo.path)
        try:
            usable = gitops.is_usable_repo(root)
        except gitops.GitUnavailableError as exc:
            raise SubmissionServiceError("ADAPTER_UNAVAILABLE", MSG_GIT_UNAVAILABLE) from exc
        except gitops.GitTimeoutError as exc:
            raise SubmissionServiceError("INTERNAL", MSG_GIT_TIMEOUT) from exc
        if not usable:
            raise SubmissionServiceError(PROVIDER_REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        return repo

    def _next_round_no(self, record: SubmissionRecord) -> int:
        rounds = self._store.rounds(record.submission_id)
        return 0 if not rounds else max(item.round_no for item in rounds) + 1

    def _emit(self, event: str, payload: Mapping[str, object]) -> None:
        """Emit one doc-19 §7 event to the injected sink (ids/shas only — never a path)."""
        if self._emit_sink is not None:
            self._emit_sink(event, payload)


__all__ = [
    "ACCEPTED",
    "BUSY",
    "CHANGES_REQUESTED",
    "COMMIT_SUBJECT",
    "DEFAULT_DIFF_BYTES",
    "INVALID_PARAMS",
    "IN_REVIEW",
    "OPEN",
    "ROUND_CAP",
    "ROUND_CAP_REASON",
    "SUBMISSION_ACTIVE",
    "SUBMISSION_STATES",
    "WORKTREE_CONFLICT",
    "CommentResult",
    "DecisionResult",
    "RepoFactsSource",
    "RepoPolicySource",
    "ReviewerSource",
    "SubmissionDetail",
    "SubmissionDiff",
    "SubmissionService",
    "SubmissionServiceError",
    "SubmitRequest",
    "SubmitResult",
    "WorkstreamFactsSource",
    "WorktreeFactsSource",
]
