"""Integration vocabulary: the gates of doc 19 §5 and the audio record of one attempt (V05).

Layer **L0** (like :mod:`postel_studio.domain.submissions`): no IO, no git, no SQLite, no
framework. Four reasons this is its own module instead of edits to `submissions.py`:

* **The gate list is a contract.** doc 19 §5 names four preconditions (accepted, base contained by
  main, ff-only possible, no protected path) and doc 20 U35 adds a fifth (a distinct maintainer).
  They are evaluated into frozen values here — with a `detail` each — so D04b/U05 render *why*
  `集成到 main` is refused instead of a boolean, and so a reviewer can read the whole table in one
  place.
* **The blocker vocabulary is deliberately shared, not copied.** `MAIN_MOVED`,
  `PROTECTED_PATH_TOUCHED` and `REVIEWER_IS_WORKER` are V04's policy-blocker codes; this module
  imports the set and asserts the overlap instead of re-spelling the strings (a second spelling is
  how two layers start disagreeing about what "main moved" means).
* **The protected-path matcher is V04's.** :func:`domain.submissions.protected_paths_touched` is
  the one implementation of doc 19 §4's glob list; V05 calls it and must never grow a second one —
  a gate that disagrees with the policy line U05 renders is worse than no gate.
* **"Nothing moved" must be assertable from the value.** :class:`IntegrationOutcome` carries
  `main_before` / `main_after` / `rolled_back`, so the atomicity promise (a failure leaves `main`
  byte-identical) is testable without reading a log.

The row value type and the store Protocol live here for the same reason V02/V03/V04 put theirs in
`domain/`: `storage/` must be able to import what it produces without importing an upper layer.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from postel_studio.domain.submissions import (
    ACCEPTED,
    MERGED,
    POLICY_BLOCKER_CODES,
    protected_paths_touched,
)
from postel_studio.domain.workstreams import ACTIVE

# ---------------------------------------------------------------------------
# 07 §1.3 codes this slice may answer with
# ---------------------------------------------------------------------------

#: The **one** new code (07 §1.3 + `api/errors.ERROR_TEXT`, both in this PR — 09 §2.2).
#:
#: A refusal is *data* (a state the worker or the human can act on), but a frame still needs one
#: stable code. The actionable part — `MAIN_MOVED` / `NOT_FAST_FORWARD` / `PROTECTED_PATH_TOUCHED`
#: / … — travels in :attr:`IntegrationOutcome.blockers`, not in the code, because V04 froze those
#: strings as policy data and registered-code checks assert the two sets stay disjoint.
INTEGRATION_BLOCKED: Final = "INTEGRATION_BLOCKED"

INVALID_PARAMS: Final = "INVALID_PARAMS"
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"
WORKTREE_CONFLICT: Final = "WORKTREE_CONFLICT"
ADAPTER_UNAVAILABLE: Final = "ADAPTER_UNAVAILABLE"
INTERNAL: Final = "INTERNAL"

#: Existing codes the service raises for hard failures (not refusals). No new code beyond
#: :data:`INTEGRATION_BLOCKED`.
HARD_FAILURE_CODES: Final[tuple[str, ...]] = (
    INVALID_PARAMS,
    REPO_NOT_BOUND,
    WORKTREE_CONFLICT,
    ADAPTER_UNAVAILABLE,
    INTERNAL,
)

# ---------------------------------------------------------------------------
# The blocker vocabulary (data, not error codes)
# ---------------------------------------------------------------------------

#: The three codes this slice **reuses** from doc 19 §4 / doc 20 U35 through V04's closed set.
#: Spelling them again here would be a second source of truth, so the overlap is a module-level
#: assertion as well as a test
#: (`tests/test_integration.py::test_blocker_codes_reuse_policy_vocabulary`).
SHARED_POLICY_BLOCKERS: Final = frozenset(
    {"MAIN_MOVED", "PROTECTED_PATH_TOUCHED", "REVIEWER_IS_WORKER"}
)

#: Codes that exist only on the integration path (doc 19 §5 + the boundary matrix's states).
INTEGRATION_ONLY_BLOCKERS: Final = frozenset(
    {
        "NOT_FAST_FORWARD",
        "SUBMISSION_NOT_ACCEPTED",
        "ALREADY_MERGED",
        "WORKSTREAM_NOT_ACTIVE",
        "EMPTY_DIFF",
        "CHECKOUT_DIRTY",
    }
)

#: Closed set of refusal reasons. Not 07 §1.3 codes: they are payload data (04 §B45's rule).
INTEGRATION_BLOCKER_CODES: Final = SHARED_POLICY_BLOCKERS | INTEGRATION_ONLY_BLOCKERS

assert SHARED_POLICY_BLOCKERS <= POLICY_BLOCKER_CODES  # V04 owns these; we only reuse them

#: Next actions, as data. `rebase_and_resubmit` is task 5's "the worker can act on it": the kernel
#: reports the state and **never** rebases on its own (doc 19 §6).
NEXT_REBASE_AND_RESUBMIT: Final = "rebase_and_resubmit"
NEXT_CLEAN_CHECKOUT: Final = "clean_checkout"
NEXT_HUMAN_REVIEW: Final = "human_review"
NEXT_NONE: Final = "none"

#: Next step per blocker code, most-actionable-first is resolved by :func:`next_step_for`.
_NEXT_STEPS: Final[dict[str, str]] = {
    "MAIN_MOVED": NEXT_REBASE_AND_RESUBMIT,
    "NOT_FAST_FORWARD": NEXT_REBASE_AND_RESUBMIT,
    "CHECKOUT_DIRTY": NEXT_CLEAN_CHECKOUT,
    "PROTECTED_PATH_TOUCHED": NEXT_HUMAN_REVIEW,
    "REVIEWER_IS_WORKER": NEXT_HUMAN_REVIEW,
    "SUBMISSION_NOT_ACCEPTED": NEXT_NONE,
    "ALREADY_MERGED": NEXT_NONE,
    "WORKSTREAM_NOT_ACTIVE": NEXT_NONE,
    "EMPTY_DIFF": NEXT_NONE,
}

#: The eight gates in evaluation order (doc 19 §5, then doc 20 U35's distinct-maintainer rule).
INTEGRATION_GATES: Final[tuple[str, ...]] = (
    "submission_state",
    "workstream_state",
    "distinct_maintainer",
    "client_view",
    "base_contained",
    "non_empty",
    "ff_possible",
    "protected_paths",
)

#: Audit actions (v10 has no integration columns; the ledger is where a fact about the past lives,
#: the same D6 decision V04 took for per-round heads).
AUDIT_INTEGRATION_STARTED: Final = "integration.started"
AUDIT_INTEGRATION_SUCCEEDED: Final = "integration.succeeded"
AUDIT_INTEGRATION_FAILED: Final = "integration.failed"

#: Bounds for the opaque acting identity (a Bot id or a `human:<name>` label).
ACTOR_MAX_LENGTH: Final = 200

# ---------------------------------------------------------------------------
# Value types
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IntegrationGate:
    """One doc-19 §5 condition, evaluated. `detail` is human-readable and path-free."""

    name: str
    ok: bool
    detail: str


@dataclass(frozen=True, slots=True)
class IntegrationBlocker:
    """One reason the integration was refused. `code ∈ INTEGRATION_BLOCKER_CODES`."""

    code: str
    detail: str


@dataclass(frozen=True, slots=True)
class IntegrationVerdict:
    """The gate evaluation as data (pure; the service writes nothing when it is not `ok`)."""

    gates: tuple[IntegrationGate, ...]
    blockers: tuple[IntegrationBlocker, ...]
    matched_paths: tuple[str, ...]

    @property
    def ok(self) -> bool:
        """All eight gates passed — the only value that lets the service touch `main`."""
        return not self.blockers

    def gate(self, name: str) -> IntegrationGate | None:
        """One gate by name (U05/D04b render them in :data:`INTEGRATION_GATES` order)."""
        for item in self.gates:
            if item.name == name:
                return item
        return None

    def blocker_codes(self) -> tuple[str, ...]:
        """The blocker codes in emission order."""
        return tuple(item.code for item in self.blockers)

    def next_step(self) -> str:
        """The most actionable next step across the blockers (task 5: never a dead end)."""
        return next_step_for(self.blocker_codes())


@dataclass(frozen=True, slots=True)
class IntegrationRecord:
    """One successful integration, read back from the audit ledger (spec D5).

    `integration_sha` **is** the submission head: ff-only means `main` becomes exactly that commit,
    so there is no third commit and no second sha to reconcile (`tests/test_integration.py` asserts
    the equality). `main_before` / `main_after` are the recorded pair doc 19 §5 asks for.
    """

    submission_id: str
    repo_id: str
    workstream_id: str
    integration_sha: str
    main_before: str
    main_after: str
    integrated_by: str
    created_at: float


# ---------------------------------------------------------------------------
# Gate evaluation (pure)
# ---------------------------------------------------------------------------


def next_step_for(codes: Sequence[str]) -> str:
    """The next action implied by a blocker list (`none` when nothing is actionable)."""
    for code in codes:
        step = _NEXT_STEPS.get(code)
        if step is not None and step != NEXT_NONE:
            return step
    return NEXT_NONE


def _submission_gate(
    *, state: str, merged_sha: str | None
) -> tuple[IntegrationGate, IntegrationBlocker | None]:
    if state == ACCEPTED:
        return IntegrationGate("submission_state", True, ""), None
    if state == MERGED:
        detail = f"already integrated at {merged_sha or 'an unrecorded sha'}"
        return IntegrationGate("submission_state", False, detail), IntegrationBlocker(
            "ALREADY_MERGED", detail
        )
    return IntegrationGate("submission_state", False, state), IntegrationBlocker(
        "SUBMISSION_NOT_ACCEPTED", f"submission state is {state}"
    )


def _workstream_gate(state: str | None) -> tuple[IntegrationGate, IntegrationBlocker | None]:
    if state == ACTIVE:
        return IntegrationGate("workstream_state", True, ""), None
    detail = "the workstream is not recorded" if state is None else state
    return IntegrationGate("workstream_state", False, detail), IntegrationBlocker(
        "WORKSTREAM_NOT_ACTIVE", detail
    )


def _distinct_gate(
    *, integrated_by: str, author_bot_id: str | None, decision_actor: str | None
) -> tuple[IntegrationGate, IntegrationBlocker | None]:
    """doc 20 U35: the author may not be the integrator **or** the approver.

    Fails closed when the author is unknown (legacy rows with a NULL `bot_id`): "we cannot prove
    they are different people" is not a pass — that is exactly the direction that matters.
    """
    if author_bot_id is None:
        detail = "the submitting Bot is not recorded, so a distinct maintainer cannot be proven"
        return IntegrationGate("distinct_maintainer", False, detail), IntegrationBlocker(
            "REVIEWER_IS_WORKER", detail
        )
    if integrated_by == author_bot_id:
        detail = "the submitting Bot cannot integrate its own submission"
        return IntegrationGate("distinct_maintainer", False, detail), IntegrationBlocker(
            "REVIEWER_IS_WORKER", detail
        )
    if decision_actor == author_bot_id:
        detail = "the submitting Bot accepted its own submission (self-approval)"
        return IntegrationGate("distinct_maintainer", False, detail), IntegrationBlocker(
            "REVIEWER_IS_WORKER", detail
        )
    return IntegrationGate("distinct_maintainer", True, ""), None


def _client_view_gate(
    *, expected_main_sha: str | None, main_sha: str
) -> tuple[IntegrationGate, IntegrationBlocker | None]:
    if expected_main_sha is None or expected_main_sha == main_sha:
        return IntegrationGate("client_view", True, ""), None
    detail = f"main is at {main_sha}, not {expected_main_sha}"
    return IntegrationGate("client_view", False, detail), IntegrationBlocker("MAIN_MOVED", detail)


def _base_gate(
    *, base_sha: str, main_sha: str, contained: bool
) -> tuple[IntegrationGate, IntegrationBlocker | None]:
    if contained:
        return IntegrationGate("base_contained", True, ""), None
    detail = f"the recorded base is not contained by main ({main_sha})"
    return IntegrationGate("base_contained", False, detail), IntegrationBlocker(
        "MAIN_MOVED", detail
    )


def _non_empty_gate(
    *, changed_paths: Sequence[str]
) -> tuple[IntegrationGate, IntegrationBlocker | None]:
    if changed_paths:
        return IntegrationGate("non_empty", True, ""), None
    detail = "the integration diff is empty"
    return IntegrationGate("non_empty", False, detail), IntegrationBlocker("EMPTY_DIFF", detail)


def _ff_gate(
    *, main_sha: str, head_sha: str, possible: bool
) -> tuple[IntegrationGate, IntegrationBlocker | None]:
    if possible:
        return IntegrationGate("ff_possible", True, ""), None
    detail = f"main is at {main_sha}, head is at {head_sha}"
    return IntegrationGate("ff_possible", False, detail), IntegrationBlocker(
        "NOT_FAST_FORWARD", detail
    )


def _protected_gate(*, matched: Sequence[str]) -> tuple[IntegrationGate, IntegrationBlocker | None]:
    if not matched:
        return IntegrationGate("protected_paths", True, ""), None
    detail = ", ".join(matched[:5])
    return IntegrationGate("protected_paths", False, detail), IntegrationBlocker(
        "PROTECTED_PATH_TOUCHED", detail
    )


def evaluate_integration_gates(
    *,
    submission_state: str,
    merged_sha: str | None = None,
    workstream_state: str | None,
    head_sha: str,
    base_sha: str,
    main_sha: str,
    integrated_by: str,
    author_bot_id: str | None,
    decision_actor: str | None = None,
    changed_paths: Sequence[str],
    protected_patterns: Sequence[object],
    base_contained: bool,
    ff_possible: bool,
    expected_main_sha: str | None = None,
) -> IntegrationVerdict:
    """Evaluate all eight gates into frozen values (no IO; the caller reads the facts).

    Every gate is evaluated on every attempt — no short-circuit — so a refused outcome shows the
    whole picture (`ff_possible` can be fine while `protected_paths` blocks, and an auditor can see
    it). The protected-path list is the **final diff**'s path list; this function never guesses
    which diff the caller passed.
    """
    matched = protected_paths_touched(changed_paths, protected_patterns)
    pairs = (
        _submission_gate(state=submission_state, merged_sha=merged_sha),
        _workstream_gate(workstream_state),
        _distinct_gate(
            integrated_by=integrated_by,
            author_bot_id=author_bot_id,
            decision_actor=decision_actor,
        ),
        _client_view_gate(expected_main_sha=expected_main_sha, main_sha=main_sha),
        _base_gate(base_sha=base_sha, main_sha=main_sha, contained=base_contained),
        _non_empty_gate(changed_paths=changed_paths),
        _ff_gate(main_sha=main_sha, head_sha=head_sha, possible=ff_possible),
        _protected_gate(matched=matched),
    )
    gates = tuple(gate for gate, _ in pairs)
    blockers = tuple(blocker for _, blocker in pairs if blocker is not None)
    return IntegrationVerdict(gates=gates, blockers=blockers, matched_paths=matched)


# ---------------------------------------------------------------------------
# Store seam
# ---------------------------------------------------------------------------


class IntegrationStateError(RuntimeError):
    """A write refused by the store, carrying an already-registered 07 §1.3 code.

    The service re-raises its own typed error with the same code, so the frame layer never has to
    know which layer refused: the code is the contract, the message is not.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class IntegrationStateStore(Protocol):
    """Persistence contract; the real implementation is `storage/integration_store.py`.

    - `record_attempt` appends one audit row (`integration.started` / `.failed`), idempotent by id;
    - `commit_integration` is **one transaction**: `submissions accepted → merged`,
      `workstreams active → merged` and the `integration.succeeded` audit row, or nothing;
    - `integration_record` / `accepted_decision_actor` are reads used by the gates.
    """

    def record_attempt(
        self,
        kind: str,
        *,
        key: str,
        payload: dict[str, object],
        now: float,
    ) -> None: ...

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
    ) -> None: ...

    def integration_record(self, submission_id: str) -> IntegrationRecord | None: ...

    def accepted_decision_actor(self, submission_id: str) -> str | None: ...


__all__ = [
    "ACTOR_MAX_LENGTH",
    "ADAPTER_UNAVAILABLE",
    "AUDIT_INTEGRATION_FAILED",
    "AUDIT_INTEGRATION_STARTED",
    "AUDIT_INTEGRATION_SUCCEEDED",
    "HARD_FAILURE_CODES",
    "INTEGRATION_BLOCKED",
    "INTEGRATION_BLOCKER_CODES",
    "INTEGRATION_GATES",
    "INTEGRATION_ONLY_BLOCKERS",
    "INTERNAL",
    "INVALID_PARAMS",
    "NEXT_CLEAN_CHECKOUT",
    "NEXT_HUMAN_REVIEW",
    "NEXT_NONE",
    "NEXT_REBASE_AND_RESUBMIT",
    "REPO_NOT_BOUND",
    "SHARED_POLICY_BLOCKERS",
    "WORKTREE_CONFLICT",
    "IntegrationBlocker",
    "IntegrationGate",
    "IntegrationRecord",
    "IntegrationStateError",
    "IntegrationStateStore",
    "IntegrationVerdict",
    "evaluate_integration_gates",
    "next_step_for",
]
