"""Submission / review-round vocabulary and the review-policy evaluation (V04, doc 19 §3–§4).

Layer **L0** (like :mod:`postel_studio.domain.workstreams`): no IO, no git, no SQLite, no
framework. Five reasons this is a module of its own instead of edits to `models.py` / `state.py`:

* **The state machine is a contract.** doc 19 §3 fixes seven submission states and which decision
  moves which way; the store refuses an illegal write with a registered code instead of trusting
  its caller, and D04b/U05 read the same table.
* **The round cap is a number with a name.** `ROUND_CAP = 10` plus `ROUND_CAP_REASON` appear in the
  service, the store, the tests and (later) U05's copy. One constant, one reason string.
* **A review comment has closed vocabularies** (`author_kind`, `severity`) and one cross-field
  rule (`line` requires `path`; the path must stay inside the repository). Validating it here keeps
  the store's write path honest and gives D04b the same answer without a second table.
* **The protected-path matcher is a security decision.** doc 19 §4's glob list decides whether a
  human must look at a diff. It is a pure function so it can be asserted line by line, and it is
  reused by V05's integration gate rather than re-implemented there.
* **"Why is auto-acceptance blocked?" must be data.** doc 19 §4's four gates are evaluated here
  into frozen values (`AutoAcceptance` → gates + blockers), never into a boolean hidden inside the
  service: U05 renders the reasons, V05 consumes the same record.

The row value types and the store Protocol live here for the same reason V03 put its Protocol in
`domain/`: `storage/` must be able to import what it produces without importing an upper layer.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from postel_studio.domain.models import Permission, permission_covers, ulid
from postel_studio.domain.repos import ReviewPolicy
from postel_studio.domain.state import (
    REVIEW_DECISIONS,
    REVIEW_ROUND_STATES,
    review_decision_error_code,
    review_round_consistency_error_code,
    review_round_transition_ok,
)

# ---------------------------------------------------------------------------
# 07 §1.3 codes this slice may answer with (no new code — spec D5/§4 B46)
# ---------------------------------------------------------------------------

INVALID_PARAMS: Final = "INVALID_PARAMS"
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"
BAD_BASE_REF: Final = "BAD_BASE_REF"
WORKTREE_CONFLICT: Final = "WORKTREE_CONFLICT"
BUSY: Final = "BUSY"
ADAPTER_UNAVAILABLE: Final = "ADAPTER_UNAVAILABLE"
NOT_SUPPORTED: Final = "NOT_SUPPORTED"
INTERNAL: Final = "INTERNAL"

# ---------------------------------------------------------------------------
# Submission id
# ---------------------------------------------------------------------------

#: Row prefix, the same shape as `ws_` / `wt_` / `cand_`: `<prefix><ULID>`.
SUBMISSION_ID_PREFIX: Final = "sub_"
SUBMISSION_ULID_LENGTH: Final = 26
SUBMISSION_ID_LENGTH: Final = len(SUBMISSION_ID_PREFIX) + SUBMISSION_ULID_LENGTH

# Crockford body, **either case**: clients may send the lowercased id, and `normalize_submission_id`
# upper-cases it, so the two spellings can never become two rows (the V03 D2 rule).
_ULID_BODY_RE: Final = re.compile(r"^[0-9A-HJKMNP-TV-Za-hjkmnp-tv-z]{26}$")


def new_submission_id(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    """Mint a submission id: `sub_` + uppercase ULID (same generator as every other row id)."""
    return SUBMISSION_ID_PREFIX + ulid(now_ms, randomness)


def is_submission_id(value: object) -> bool:
    """`sub_` + 26 Crockford chars in either case (shape only; normalise before comparing)."""
    if not isinstance(value, str) or len(value) != SUBMISSION_ID_LENGTH:
        return False
    return value.startswith(SUBMISSION_ID_PREFIX) and (
        _ULID_BODY_RE.fullmatch(value[len(SUBMISSION_ID_PREFIX) :]) is not None
    )


def normalize_submission_id(value: object) -> str | None:
    """The canonical form (`sub_` + uppercase body), or `None` for a malformed id."""
    if not is_submission_id(value):
        return None
    assert isinstance(value, str)  # implied by is_submission_id
    return SUBMISSION_ID_PREFIX + value[len(SUBMISSION_ID_PREFIX) :].upper()


# ---------------------------------------------------------------------------
# States, transitions, rounds
# ---------------------------------------------------------------------------

#: The v9 `submissions.state` CHECK vocabulary (doc 19 §3) in lifecycle order.
SUBMISSION_STATES: Final[tuple[str, ...]] = (
    "open",
    "in_review",
    "changes_requested",
    "accepted",
    "merged",
    "rejected",
    "abandoned",
)

#: Exactly D02's partial unique index `submissions_active_per_workstream`: one of these per
#: workstream. `accepted` is **not** active — V05 integrates it while the next submission starts.
SUBMISSION_ACTIVE: Final[frozenset[str]] = frozenset({"open", "in_review", "changes_requested"})

#: States a decision may be recorded from: both have an open round (doc 19 §3's two `decide` edges).
SUBMISSION_DECIDABLE: Final[frozenset[str]] = frozenset({"open", "in_review"})

#: Terminal states: no outgoing edge at all.
SUBMISSION_TERMINAL: Final[frozenset[str]] = frozenset({"merged", "rejected", "abandoned"})

OPEN: Final = "open"
IN_REVIEW: Final = "in_review"
CHANGES_REQUESTED: Final = "changes_requested"
ACCEPTED: Final = "accepted"
MERGED: Final = "merged"
REJECTED: Final = "rejected"
ABANDONED: Final = "abandoned"

#: The one transition table (same shape as `WORKSTREAM_TRANSITIONS`): a missing edge is impossible.
#: `decide(changes_requested)` from `open` is doc 19 §3's down-then-up path: the decision *is* the
#: target state, so `open --decide(changes)--> changes_requested` and
#: `changes_requested --resubmit--> in_review` are the two halves of one loop.
SUBMISSION_TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    "open": frozenset({"in_review", "changes_requested", "accepted", "rejected", "abandoned"}),
    "in_review": frozenset({"changes_requested", "accepted", "rejected", "abandoned"}),
    "changes_requested": frozenset({"in_review", "rejected", "abandoned"}),
    "accepted": frozenset({"merged"}),
    "merged": frozenset(),
    "rejected": frozenset(),
    "abandoned": frozenset(),
}

#: doc 19 §3: "Max 10 rounds, then the submission is `rejected` with reason `ROUNDS_EXCEEDED`".
ROUND_CAP: Final = 10

#: The cap's reason **value** (doc 19 §3 spells it). The constant is deliberately *not* named like
#: the 07 §1.3 codes: this string is policy data on the audit row and in the `submission.rejected`
#: event, never an `error.code` (`tests/test_states.py` reconciles code-shaped constants).
ROUND_CAP_REASON: Final = "ROUNDS_EXCEEDED"

#: D04a's closed round vocabularies are re-exported from `domain.state` (one source of truth): this
#: module must not invent a second `review_rounds.state` / `review_decisions.decision` list.

#: The one decision that is not a target in `SUBMISSION_DECIDABLE` order but is a valid value.
CHANGES: Final = "changes_requested"


def submission_transition_ok(current: object, target: object) -> bool:
    """Is `current → target` an edge of doc 19 §3's machine? Pure; unknown states fail closed."""
    if not isinstance(current, str) or not isinstance(target, str):
        return False
    allowed = SUBMISSION_TRANSITIONS.get(current)
    return allowed is not None and target in allowed


def is_active_submission(value: object) -> bool:
    """`open | in_review | changes_requested` — the "one per workstream" set of D02's index."""
    return isinstance(value, str) and value in SUBMISSION_ACTIVE


def round_cap_reached(round_no: object) -> bool:
    """Would opening round `round_no` exceed doc 19 §3's cap?"""
    return isinstance(round_no, int) and not isinstance(round_no, bool) and round_no > ROUND_CAP


# ---------------------------------------------------------------------------
# Review comments: closed vocabularies + one cross-field rule
# ---------------------------------------------------------------------------

#: `review_comments.author_kind` (doc 18 §3.2 leaves it open; the v8 `messages.author_kind`
#: vocabulary is the precedent: who wrote it, not which provider role it is).
REVIEW_AUTHOR_KINDS: Final[frozenset[str]] = frozenset({"user", "bot", "system"})

#: `review_comments.severity`. `blocking` is the only value V05 will refuse to integrate over
#: (doc 19 §4: "no open review comments flagged `blocking`"); the other two are advisory.
REVIEW_SEVERITIES: Final[frozenset[str]] = frozenset({"info", "warning", "blocking"})
BLOCKING: Final = "blocking"

#: Body bounds for a comment and for a submission title/body. A comment is human prose; a title is
#: a one-liner. Both are bounded so a frame cannot park a megabyte in SQLite (D04's caps precedent).
COMMENT_BODY_MAX_CHARS: Final = 10_000
TITLE_MAX_CHARS: Final = 200
BODY_MAX_CHARS: Final = 10_000

#: A repo-relative POSIX path: no absolute path, no `..`, no backslash, no NUL.
#: `review_comments.path` is rendered next to a diff hunk, so it must name a file **inside** the
#: repository.
_SAFE_PATH_RE: Final = re.compile(r"^(?!/)(?!.*\\)(?!.*(?:^|/)\.\.?(?:/|$))[^\x00]+$")


def comment_path_ok(value: object) -> bool:
    """A repo-relative POSIX path (see `_SAFE_PATH_RE`); rejects absolute, `..`, `\\`, NUL."""
    return isinstance(value, str) and bool(value) and _SAFE_PATH_RE.match(value) is not None


def review_comment_error_code(
    *,
    body: object,
    author_kind: object,
    severity: object = None,
    path: object = None,
    line: object = None,
) -> str | None:
    """`INVALID_PARAMS` for an unwritable comment, `None` when writable (no new code).

    | field | rule | violation |
    |---|---|---|
    | `body` | non-blank string, ≤ 10 000 chars | `INVALID_PARAMS` |
    | `author_kind` | one of `user|bot|system` | `INVALID_PARAMS` |
    | `severity` | `None` or `info|warning|blocking` | `INVALID_PARAMS` |
    | `line` | `None` or an integer ≥ 1, and **only with** `path` | `INVALID_PARAMS` |
    | `path` | `None` or a repo-relative POSIX path | `INVALID_PARAMS` |

    Severity and path are independent of each other; `line` is not (a line number without a file is
    not an anchor, and silently dropping it would make U05 render a comment in the wrong place).
    """
    if not isinstance(body, str) or not body.strip():
        return INVALID_PARAMS
    if len(body) > COMMENT_BODY_MAX_CHARS:
        return INVALID_PARAMS
    if not isinstance(author_kind, str) or author_kind not in REVIEW_AUTHOR_KINDS:
        return INVALID_PARAMS
    if severity is not None and (
        not isinstance(severity, str) or severity not in REVIEW_SEVERITIES
    ):
        return INVALID_PARAMS
    if path is not None and not comment_path_ok(path):
        return INVALID_PARAMS
    if line is None:
        return None
    if isinstance(line, bool) or not isinstance(line, int) or line < 1:
        return INVALID_PARAMS
    return None if path is not None else INVALID_PARAMS


def title_error_code(value: object) -> str | None:
    """A submission title: non-blank string, ≤ 200 chars; body is optional and ≤ 10 000."""
    if not isinstance(value, str) or not value.strip() or len(value) > TITLE_MAX_CHARS:
        return INVALID_PARAMS
    return None


def body_error_code(value: object) -> str | None:
    """An optional body: `None` (absent) or a string ≤ 10 000 chars."""
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > BODY_MAX_CHARS:
        return INVALID_PARAMS
    return None


# ---------------------------------------------------------------------------
# Protected paths (doc 19 §4)
# ---------------------------------------------------------------------------


def _glob_to_regex(pattern: str) -> str:
    """Translate one doc-19 §4 glob into an anchored regex body.

    | glob | meaning |
    |---|---|
    | `**/` | any number of leading segments (including none) |
    | `**` | anything, `/` included |
    | `*` | anything except `/` |
    | `?` | exactly one character except `/` |
    | anything else | itself |

    A pattern with **no** wildcard also matches everything under it (`LICENSE` covers
    `LICENSE/anything`), which is what "directories match recursively" means for a bare directory
    name — measured against doc 19 §4's list in spec §4 B44.
    """
    out: list[str] = []
    index = 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            out.append(".*")
            index += 2
        elif pattern[index] == "*":
            out.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(pattern[index]))
            index += 1
    body = "".join(out)
    if "*" not in pattern and "?" not in pattern:
        body += "(?:/.*)?"
    return body


def protected_path_matches(pattern: object, path: object) -> bool:
    """Does one protected-path glob match one repo-relative POSIX path? Pure, no IO.

    Case-sensitive on every platform (doc 19 §4: "case-sensitive on Linux"); matching a Windows
    checkout more strictly than git does would be a *silently narrower* gate, which is the wrong
    direction for a security list.
    """
    if not isinstance(pattern, str) or not pattern or not isinstance(path, str):
        return False
    if not path or path.startswith("/"):
        return False
    return re.fullmatch(_glob_to_regex(pattern), path.replace("\\", "/")) is not None


def protected_paths_touched(
    changed: Iterable[object], patterns: Sequence[object]
) -> tuple[str, ...]:
    """Every changed path that matches at least one protected glob, sorted and de-duplicated.

    The caller passes the **effective** pattern list (`domain.repos.resolve_protected_paths`, i.e.
    V01's `'[]'`→default rule), so this function never decides what "default" means.
    """
    hits: set[str] = set()
    for path in changed:
        if not isinstance(path, str) or not path:
            continue
        if any(protected_path_matches(pattern, path) for pattern in patterns):
            hits.add(path)
    return tuple(sorted(hits))


# ---------------------------------------------------------------------------
# Review policy: the four gates and why auto-acceptance is blocked (doc 19 §4)
# ---------------------------------------------------------------------------

#: Closed set of blocker codes. **Not** 07 §1.3 error codes: they are policy data for U05/V05.
POLICY_BLOCKER_CODES: Final[frozenset[str]] = frozenset(
    {
        "NO_REVIEWER",
        "REVIEWER_IS_WORKER",
        "WORKER_PERMISSION_TOO_HIGH",
        "PROTECTED_PATH_TOUCHED",
        "NO_REVIEW_DECISION",
        "DECISION_NOT_ACCEPTED",
        "MAIN_MOVED",
        "MAIN_UNCHECKED",
    }
)

#: The four doc-19 §4 conditions that gate auto-acceptance, in the document's order.
POLICY_GATES: Final[tuple[str, ...]] = (
    "worker_permission",
    "protected_paths",
    "review_decision",
    "main_unchanged",
)

#: Effective review modes (doc 19 §4's table; `domain.repos.ReviewPolicy` is the stored vocabulary).
EFFECTIVE_MODES: Final[frozenset[str]] = frozenset({"auto", "assisted", "manual"})


@dataclass(frozen=True, slots=True)
class PolicyGate:
    """One doc-19 §4 condition, evaluated. `detail` is human-readable and never a path list > 5."""

    name: str
    ok: bool
    detail: str


@dataclass(frozen=True, slots=True)
class PolicyBlocker:
    """One reason auto-acceptance is blocked. `code ∈ POLICY_BLOCKER_CODES`."""

    code: str
    detail: str


@dataclass(frozen=True, slots=True)
class AutoAcceptance:
    """The review-policy verdict as data (doc 19 §4; consumed by U05 and V05).

    | field | meaning |
    |---|---|
    | `configured` | `repos.review_policy` verbatim (`auto|assisted|manual`) |
    | `effective` | what applies after the downgrades of doc 19 §4 (see `_effective_mode`) |
    | `gates` | the four conditions, always all four, each with `ok` and a `detail` |
    | `blockers` | every closed gate / reviewer condition, as codes |
    | `auto_allowed` | effective is `auto` **and** every gate passes **and** the reviewer is
      distinct |
    | `reviewer_bot_id` | the maintainer Bot whose capability was assumed, `None` when none |
    """

    configured: str
    effective: str
    gates: tuple[PolicyGate, ...]
    blockers: tuple[PolicyBlocker, ...]
    auto_allowed: bool
    reviewer_bot_id: str | None

    def gate(self, name: str) -> PolicyGate | None:
        """One gate by name (U05 renders them in `POLICY_GATES` order)."""
        for gate in self.gates:
            if gate.name == name:
                return gate
        return None

    def blocker_codes(self) -> tuple[str, ...]:
        """The blocker codes in emission order (handy for assertions and payloads)."""
        return tuple(blocker.code for blocker in self.blockers)


def _effective_mode(configured: str, *, worker_gate_ok: bool, protected_ok: bool) -> str:
    """doc 19 §4's downgrades (spec D5/Q4): the **paragraph** wins over the table.

    - configured `manual` → `manual`; configured `assisted` → `assisted` (no upgrade, ever);
    - configured `auto` + (worker permission > L1 **or** a protected path matched) → `assisted`
      ("auto falls back to `assisted` when a path matches"), so the mode line U05 renders stays
      truthful while the path gate is what actually blocks integration;
    - otherwise `auto`.
    """
    if configured == ReviewPolicy.MANUAL.value:
        return ReviewPolicy.MANUAL.value
    if configured == ReviewPolicy.ASSISTED.value:
        return ReviewPolicy.ASSISTED.value
    if not worker_gate_ok or not protected_ok:
        return ReviewPolicy.ASSISTED.value
    return ReviewPolicy.AUTO.value


def evaluate_review_policy(
    *,
    configured: str,
    changed_paths: Sequence[str],
    protected_patterns: Sequence[str],
    worker_permission: object,
    worker_bot_id: str,
    reviewer_bot_id: str | None,
    reviewer_deleted: bool = False,
    decision: str | None = None,
    base_sha: str,
    main_sha: str | None,
    main_checked: bool = True,
) -> AutoAcceptance:
    """Evaluate doc 19 §4 into frozen gates + blockers (no IO; inputs are facts read by the caller).

    The four gates are always evaluated, in every mode: U05's policy line shows the protected-path
    verdict even when the human decides, and V05 needs the same booleans. `auto_allowed` is the only
    field that combines them, and it additionally requires a **distinct, live** reviewer
    (doc 19 §9's open question, default **no**).
    """
    touched = protected_paths_touched(changed_paths, protected_patterns)
    # `permission_covers("L1", worker)` = "L1 covers what the worker holds" = worker ≤ L1. It fails
    # closed for an unparseable value (`L3`, `None`, `"l1"`), which is the direction that matters.
    worker_ok = permission_covers(Permission.L1.value, worker_permission)
    decision_ok = decision == ACCEPTED
    main_ok = bool(main_checked) and main_sha is not None and main_sha == base_sha

    gates = (
        PolicyGate(
            name="worker_permission",
            ok=worker_ok,
            detail="" if worker_ok else f"worker permission {worker_permission!s} is above L1",
        ),
        PolicyGate(
            name="protected_paths",
            ok=not touched,
            detail="" if not touched else ", ".join(touched[:5]),
        ),
        PolicyGate(
            name="review_decision",
            ok=decision_ok,
            detail="" if decision_ok else f"latest decision: {decision or 'none'}",
        ),
        PolicyGate(
            name="main_unchanged",
            ok=main_ok,
            detail="" if main_ok else f"main is at {main_sha or 'unknown'}",
        ),
    )

    blockers: list[PolicyBlocker] = []
    if not worker_ok:
        blockers.append(PolicyBlocker("WORKER_PERMISSION_TOO_HIGH", f"{worker_permission!s} > L1"))
    if touched:
        blockers.append(PolicyBlocker("PROTECTED_PATH_TOUCHED", ", ".join(touched[:5])))
    if decision is None:
        blockers.append(PolicyBlocker("NO_REVIEW_DECISION", "no round has been decided yet"))
    elif not decision_ok:
        blockers.append(PolicyBlocker("DECISION_NOT_ACCEPTED", f"latest decision: {decision}"))
    if not main_ok:
        code = "MAIN_UNCHECKED" if not main_checked else "MAIN_MOVED"
        blockers.append(PolicyBlocker(code, f"main is at {main_sha or 'unknown'}"))
    if reviewer_bot_id is None or reviewer_deleted:
        blockers.append(PolicyBlocker("NO_REVIEWER", "no live maintainer Bot holds review"))
    elif reviewer_bot_id == worker_bot_id:
        blockers.append(
            PolicyBlocker("REVIEWER_IS_WORKER", "the worker cannot review its own work")
        )

    reviewer_ok = (
        reviewer_bot_id is not None and not reviewer_deleted and reviewer_bot_id != worker_bot_id
    )
    effective = _effective_mode(configured, worker_gate_ok=worker_ok, protected_ok=not touched)
    if not reviewer_ok:
        # doc 19 §4: "no reviewer capability → manual". A mode line that says `auto` while no Bot
        # can review would be a lie on U05's policy line.
        effective = ReviewPolicy.MANUAL.value
    auto_allowed = effective == "auto" and all(gate.ok for gate in gates)
    return AutoAcceptance(
        configured=configured,
        effective=effective,
        gates=gates,
        blockers=tuple(blockers),
        auto_allowed=auto_allowed,
        reviewer_bot_id=reviewer_bot_id,
    )


# ---------------------------------------------------------------------------
# Row value types (what `storage/submission_store.py` produces)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SubmissionStats:
    """The diff-stat snapshot (files / insertions / deletions) — a **snapshot**, not a live read."""

    files_changed: int
    insertions: int
    deletions: int


@dataclass(frozen=True, slots=True)
class SubmissionRecord:
    """One `submissions` row (doc 18 §3.2), exactly as persisted. No stat columns exist in v10."""

    submission_id: str
    repo_id: str | None
    workstream_id: str | None
    bot_id: str | None
    head_sha: str
    base_sha: str
    title: str
    body: str | None
    state: str
    created_at: float
    updated_at: float
    legacy_candidate_id: str | None = None

    @property
    def active(self) -> bool:
        """`open | in_review | changes_requested` (D02's partial unique index set)."""
        return is_active_submission(self.state)


@dataclass(frozen=True, slots=True)
class RoundRecord:
    """One `review_rounds` row **plus** the head it reviewed (from the audit ledger, spec D6).

    `head_sha`/`base_sha` are `None` when the ledger has no row for that round (a v9 candidate
    mirrored by D02 never had one); `review_rounds` itself has no such columns in v10.
    """

    round_id: str
    submission_id: str
    round_no: int
    state: str
    reviewer_bot_id: str | None
    started_at: float
    finished_at: float | None
    decision: str | None
    head_sha: str | None = None
    base_sha: str | None = None


@dataclass(frozen=True, slots=True)
class CommentRecord:
    """One `review_comments` row."""

    comment_id: str
    round_id: str
    path: str | None
    line: int | None
    body: str
    author_kind: str
    bot_id: str | None
    severity: str | None
    created_at: float


@dataclass(frozen=True, slots=True)
class BotRecord:
    """Three facts about a Bot: it exists, its level, and whether it is tombstoned."""

    bot_id: str
    permission: str
    deleted: bool


class SubmissionStateError(RuntimeError):
    """A write refused by the store, carrying an already-registered 07 §1.3 code.

    The service catches it and re-raises its own typed error with the same code, so the frame layer
    (D04b) never has to know which layer refused: the code is the contract, the message is not.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class RoundOpenOutcome:
    """Result of the store's `try_open_round` (spec D4/D8).

    | field | meaning |
    |---|---|
    | `round` | the row that was opened, `None` when the cap refused it |
    | `cap_reached` | `True` = nothing was written **because** `round_no` would exceed the cap |
    | `round_no` | the round number that was (or would have been) opened |
    """

    round: RoundRecord | None
    cap_reached: bool
    round_no: int


class SubmissionStateStore(Protocol):
    """Persistence contract; the real implementation is `storage/submission_store.py`.

    Writes are transactional and conditional: `insert` pre-checks the one-active rule **inside
    one `BEGIN IMMEDIATE`**, `try_open_round` decides the round number and enforces the cap, and
    `decide` closes the round *and* moves the submission in the same transaction (doc 19 §3).
    """

    def get(self, submission_id: str) -> SubmissionRecord | None: ...

    def list_for_repo(self, repo_id: str) -> list[SubmissionRecord]: ...

    def active_for_workstream(self, workstream_id: str) -> SubmissionRecord | None: ...

    def bot_facts(self, bot_id: str) -> BotRecord | None: ...

    def insert(
        self,
        *,
        submission_id: str,
        repo_id: str,
        workstream_id: str,
        bot_id: str,
        head_sha: str,
        base_sha: str,
        title: str,
        body: str | None,
        state: str,
        round_id: str,
        stat: SubmissionStats,
        now: float,
    ) -> SubmissionRecord: ...

    def rounds(self, submission_id: str) -> list[RoundRecord]: ...

    def latest_decision(self, submission_id: str) -> str | None: ...

    def open_rounds(self, submission_id: str) -> list[RoundRecord]: ...

    def cap_reached(self, submission_id: str) -> bool: ...

    def try_open_round(
        self,
        submission_id: str,
        *,
        round_id: str,
        head_sha: str,
        base_sha: str,
        stat: SubmissionStats,
        now: float,
        allow_over_cap: bool = False,
    ) -> RoundOpenOutcome: ...

    def reject_for_round_cap(
        self, submission_id: str, *, reason: str, round_no: int, now: float
    ) -> SubmissionRecord: ...

    def record_cap_override(
        self, submission_id: str, *, round_no: int, actor: str, reason: str, now: float
    ) -> None: ...

    def start_review(
        self, submission_id: str, *, reviewer_bot_id: str | None, now: float
    ) -> SubmissionRecord: ...

    def decide(
        self,
        submission_id: str,
        decision: str,
        *,
        decided_by: str,
        body: str | None,
        now: float,
    ) -> tuple[SubmissionRecord, RoundRecord]: ...

    def add_comment(
        self,
        submission_id: str,
        *,
        comment_id: str,
        round_no: int | None,
        path: str | None,
        line: int | None,
        body: str,
        author_kind: str,
        bot_id: str | None,
        severity: str | None,
        now: float,
    ) -> tuple[RoundRecord, CommentRecord]: ...

    def comments(self, round_id: str) -> list[CommentRecord]: ...

    def decisions(self, round_id: str) -> list[tuple[str, str, str, str | None]]: ...

    def abandonment(self, submission_id: str, *, now: float) -> tuple[SubmissionRecord, bool]: ...

    def stats(self, submission_id: str) -> SubmissionStats | None: ...


__all__ = [
    "ABANDONED",
    "ACCEPTED",
    "ADAPTER_UNAVAILABLE",
    "BAD_BASE_REF",
    "BLOCKING",
    "BODY_MAX_CHARS",
    "BUSY",
    "CHANGES",
    "CHANGES_REQUESTED",
    "COMMENT_BODY_MAX_CHARS",
    "EFFECTIVE_MODES",
    "INTERNAL",
    "INVALID_PARAMS",
    "IN_REVIEW",
    "MERGED",
    "NOT_SUPPORTED",
    "OPEN",
    "POLICY_BLOCKER_CODES",
    "POLICY_GATES",
    "REJECTED",
    "REPO_NOT_BOUND",
    "REVIEW_AUTHOR_KINDS",
    "REVIEW_DECISIONS",
    "REVIEW_ROUND_STATES",
    "REVIEW_SEVERITIES",
    "ROUND_CAP",
    "ROUND_CAP_REASON",
    "SUBMISSION_ACTIVE",
    "SUBMISSION_DECIDABLE",
    "SUBMISSION_ID_LENGTH",
    "SUBMISSION_ID_PREFIX",
    "SUBMISSION_STATES",
    "SUBMISSION_TERMINAL",
    "SUBMISSION_TRANSITIONS",
    "SUBMISSION_ULID_LENGTH",
    "TITLE_MAX_CHARS",
    "WORKTREE_CONFLICT",
    "AutoAcceptance",
    "BotRecord",
    "CommentRecord",
    "PolicyBlocker",
    "PolicyGate",
    "RoundOpenOutcome",
    "RoundRecord",
    "SubmissionRecord",
    "SubmissionStateError",
    "SubmissionStateStore",
    "SubmissionStats",
    "body_error_code",
    "comment_path_ok",
    "evaluate_review_policy",
    "is_active_submission",
    "is_submission_id",
    "new_submission_id",
    "normalize_submission_id",
    "protected_path_matches",
    "protected_paths_touched",
    "review_comment_error_code",
    "review_decision_error_code",
    "review_round_consistency_error_code",
    "review_round_transition_ok",
    "round_cap_reached",
    "submission_transition_ok",
    "title_error_code",
]
