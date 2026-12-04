"""Data model of the PRP adapter conformance runner (G07 D2/D3/D4).

The runner is **test-level** code (D1): it verifies adapters, it is not called by the product. Its
shape is chosen so a future adapter slice can reuse everything and only write one
:class:`AdapterProfile`:

- :class:`AdapterProfile` is the *entire* seam descriptor — how to build the adapter, what it must
  advertise, which objects the platform really has, how each error kind is produced (or why it can
  never be produced), which skips are documented, and whether write-by-marker idempotency is part of
  its contract;
- :class:`ConformanceReport` is frozen data (D2): `run_conformance` never raises on a divergence, it
  records every check's outcome so a lying adapter fails *named checks* for named reasons.

Nothing here imports a concrete adapter; profiles and checks do. That keeps the runner reusable for
Gitee/GitCode (doc 21) without touching this file.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from postel_studio.remote import Capabilities, Capability, RemoteAdapter, RemoteErrorKind

#: A request counter for adapters that talk to a transport (D10: refusal must precede the request).
type RequestCounter = Callable[[], int]

#: One reproducible scenario that must raise a :class:`~postel_studio.remote.RemoteError`.
type ErrorScenario = Callable[[], object]

#: Builds a fresh adapter; checks never share mutable adapter state.
type AdapterFactory = Callable[[], RemoteAdapter]

#: Builds a reduced-capability adapter plus an optional request counter.
type GatedFactory = Callable[[], tuple[RemoteAdapter, RequestCounter | None]]

#: How to read a write's effect back. In-memory adapters keep their state *inside* the instance
#: (so read-back must reuse it); adapters whose state lives on a server/disk read back through a
#: fresh instance so a per-instance read cache cannot mask the platform state.
type ReadBack = Callable[[RemoteAdapter], RemoteAdapter]

#: Seeds a comment authored by **somebody else** whose body starts with ``body`` and returns its
#: platform id. Used by ``write_idempotency:authorship`` (V08) to prove the adapter does not accept
#: a stranger's marker copy as its own attempt. ``None`` means the platform cannot be seeded from a
#: test; a profile that advertises ``comment`` + marker idempotency must provide one (D4: a check
#: may not weaken silently).
type ForeignCommentSeeder = Callable[[RemoteAdapter, int, str], str | None]


def same_instance(adapter: RemoteAdapter) -> RemoteAdapter:
    """The default read-back: the adapter itself owns the state (the deterministic fake)."""
    return adapter


#: The capability every adapter must advertise (17 §3: reads are unconditional).
_MINIMUM_CAPABILITIES: Final[Capabilities] = frozenset({Capability.READ})


class ObjectKind(StrEnum):
    """The object families a platform may or may not have.

    Doc 17 §3 makes the 12 reads universal, but a platform without an object returns an honest
    empty page / ``not_found`` instead of fabricating data (local adapter, 17 §4.1; G06 D11).
    """

    PULL_REQUEST = "pull_request"
    ISSUE = "issue"
    REVIEW = "review"
    COMMENT = "comment"


class OutcomeStatus(StrEnum):
    """How one check ended."""

    PASSED = "passed"
    SKIPPED = "skipped"
    FAILED = "failed"


class CheckSkippedError(Exception):
    """A check does not apply to this adapter.

    Only legal when the skip is declared in :attr:`AdapterProfile.expected_skips` (D4); the runner
    cross-checks the two sets so the suite cannot weaken silently.
    """

    def __init__(self, reason: str) -> None:
        if not reason.strip():
            raise ValueError("a conformance skip needs a documented reason")
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ConformanceFacts:
    """The fixture facts the checks compare against, one set per adapter.

    Every field is *observed ground truth for that adapter* — the runner does not manufacture data
    and does not normalise across adapters, so a difference in facts is a difference in the platform
    that the profile must state explicitly.
    """

    #: ``RepoRef.name`` the adapter must report.
    repo_name: str
    #: ``RepoRef.default_branch`` the adapter must report.
    default_branch: str
    #: A branch/ref whose reads the checks exercise (commits, tree, file, README).
    ref: str
    #: A second ref used to prove a cursor is bound to its query (different commit list).
    other_ref: str
    #: A file that exists at ``ref``; ``file_text`` is its exact text.
    file_path: str
    file_text: str
    #: The root README path/text (raw Markdown, byte-exact).
    readme_path: str
    readme_text: str
    #: Expected commit SHA order of a full ``list_commits(ref)`` walk (newest first).
    commits: tuple[str, ...]
    #: Page size every adapter under this profile is constructed with (> 1 page worth of commits).
    page_size: int
    #: First page of ``list_pull_requests()`` as platform numbers (empty when absent).
    pull_request_page: tuple[int, ...] = ()
    #: First page of ``list_issues()`` as platform numbers (empty when absent).
    issue_page: tuple[int, ...] = ()
    #: PR number whose comments exist (the read/raw-body fixture).
    comment_number: int = 1
    #: Object number used as the write target (a thread with page-one headroom, so a write-then-read
    #: on the same adapter cannot depend on the adapter's ETag cache invalidation).
    write_number: int = 1
    #: Comment ids in platform order (the first one is the raw-body fixture).
    comment_ids: tuple[str, ...] = ()
    #: Exact raw body of :attr:`comment_ids`[0]; ``None`` when the platform has no comments.
    comment_body: str | None = None
    #: PR number whose reviews exist.
    review_number: int = 1
    #: Review ids in platform order.
    review_ids: tuple[str, ...] = ()
    #: Every fork as ``owner/name``, newest first (the order ``list_forks`` documents). Empty when
    #: the platform has no fork list; a profile that advertises ``forks_read`` must fill it and the
    #: fixture must span more than one page (G08 D1/D5).
    forks: tuple[str, ...] = ()
    #: head/base pair for ``create_pull_request`` (must not collide with an existing open PR).
    create_head: str = ""
    create_base: str = ""


@dataclass(frozen=True, slots=True)
class AdapterProfile:
    """Everything the conformance runner needs from one adapter (D3).

    A future Gitee/GitCode slice writes one of these; see :mod:`tests.conformance.profiles` for the
    three shipped ones and doc 21 for the implementer-facing steps.
    """

    #: Stable label used in reports and failure messages (``fake`` / ``local`` / ``github`` / …).
    name: str
    make_adapter: AdapterFactory
    make_gated_adapter: GatedFactory
    #: The capability set the adapter must advertise.
    capabilities: Capabilities
    #: What :attr:`make_gated_adapter` advertises (normally ``{read}``).
    gated_capabilities: Capabilities
    facts: ConformanceFacts
    #: Object families this platform really has (absent ones must degrade honestly).
    object_support: frozenset[ObjectKind]
    #: ``RemoteErrorKind`` → a fresh adapter call that must raise exactly that kind.
    error_scenarios: Mapping[RemoteErrorKind, ErrorScenario]
    #: ``RemoteErrorKind`` → why this adapter can never produce it (documented, not silent).
    unreachable_kinds: Mapping[RemoteErrorKind, str]
    #: Check id → why the skip is part of the adapter's documented contract (D4).
    expected_skips: Mapping[str, str] = field(default_factory=dict)
    #: True when retry-by-marker is part of the platform's write contract (17 §4).
    marker_idempotency: bool = False
    #: How to seed a third-party marker copy (V08's authorship check); required when the profile
    #: advertises ``comment`` and marker idempotency.
    seed_foreign_comment: ForeignCommentSeeder | None = None
    #: How to observe a write's effect (default: the same instance; see :data:`ReadBack`).
    read_back: ReadBack = same_instance

    def __post_init__(self) -> None:
        """Reject a profile that would make a check vacuous or a skip unaccountable (D3/D4)."""
        if not self.name.strip():
            raise ValueError("an adapter profile needs a non-empty name")
        if Capability.READ not in self.capabilities:
            raise ValueError(f"{self.name}: every adapter must advertise read (17 §3)")
        if not self.capabilities <= frozenset(Capability):
            raise ValueError(f"{self.name}: unknown capability in {self.capabilities!r}")
        if not self.gated_capabilities <= self.capabilities:
            raise ValueError(
                f"{self.name}: gated capabilities {self.gated_capabilities!r} are not a subset of "
                f"the declared set {self.capabilities!r}"
            )
        if not self.gated_capabilities & _MINIMUM_CAPABILITIES:
            raise ValueError(f"{self.name}: the gated adapter must still be able to read")
        if self.facts.page_size < 1:
            raise ValueError(f"{self.name}: page_size must be >= 1")
        if self.facts.write_number < 1 or self.facts.comment_number < 1:
            raise ValueError(f"{self.name}: comment/write numbers must be >= 1")
        if len(self.facts.commits) <= self.facts.page_size:
            raise ValueError(
                f"{self.name}: the commit fixture must span more than one page "
                f"({len(self.facts.commits)} commits, page_size {self.facts.page_size})"
            )
        for check_name, reason in self.expected_skips.items():
            if not check_name:
                raise ValueError(f"{self.name}: an expected skip names an empty check id")
            if not reason.strip():
                raise ValueError(
                    f"{self.name}: expected skip {check_name!r} has no documented reason"
                )
        overlap = set(self.error_scenarios) & set(self.unreachable_kinds)
        if overlap:
            raise ValueError(
                f"{self.name}: kinds {sorted(kind.value for kind in overlap)} are both reachable "
                "and declared unreachable"
            )
        for kind, reason in self.unreachable_kinds.items():
            if not reason.strip():
                raise ValueError(f"{self.name}: unreachable kind {kind.value!r} has no reason")
        if ObjectKind.COMMENT in self.object_support and (
            not self.facts.comment_ids or self.facts.comment_body is None
        ):
            raise ValueError(
                f"{self.name}: comment support needs comment_ids and comment_body in the facts"
            )
        if ObjectKind.PULL_REQUEST in self.object_support and not self.facts.pull_request_page:
            raise ValueError(f"{self.name}: pull request support needs a pull_request_page")
        if ObjectKind.ISSUE in self.object_support and not self.facts.issue_page:
            raise ValueError(f"{self.name}: issue support needs an issue_page")
        if ObjectKind.REVIEW in self.object_support and not self.facts.review_ids:
            raise ValueError(f"{self.name}: review support needs review_ids")
        if Capability.FORKS_READ in self.capabilities and not self.facts.forks:
            raise ValueError(
                f"{self.name}: a forks_read capability needs the fork fixture (otherwise "
                "forks_read could silently pass on an invented empty page)"
            )
        if self.facts.forks and len(self.facts.forks) <= self.facts.page_size:
            raise ValueError(
                f"{self.name}: the fork fixture must span more than one page "
                f"({len(self.facts.forks)} forks, page_size {self.facts.page_size})"
            )
        if Capability.PULL_REQUEST in self.capabilities and (
            not self.facts.create_head or not self.facts.create_base
        ):
            raise ValueError(
                f"{self.name}: a create_pull_request capability needs create_head/create_base"
            )
        if (
            Capability.COMMENT in self.capabilities
            and self.marker_idempotency
            and self.seed_foreign_comment is None
        ):
            raise ValueError(
                f"{self.name}: marker idempotency needs a seed_foreign_comment hook, otherwise "
                "write_idempotency:authorship (V08) could silently skip the author-blind case"
            )


@dataclass(frozen=True, slots=True)
class CheckOutcome:
    """How one named check ended (D2)."""

    check: str
    status: OutcomeStatus
    detail: str = ""

    @property
    def passed(self) -> bool:
        return self.status is OutcomeStatus.PASSED


@dataclass(frozen=True, slots=True)
class ConformanceFailure:
    """One named divergence: which check, and why it failed."""

    check: str
    detail: str


@dataclass(frozen=True, slots=True)
class ConformanceReport:
    """The frozen result of one conformance run (D2)."""

    adapter: str
    outcomes: tuple[CheckOutcome, ...]
    failures: tuple[ConformanceFailure, ...]

    @property
    def ok(self) -> bool:
        """True when the adapter passed every check (no failures)."""
        return not self.failures

    @property
    def passed(self) -> tuple[str, ...]:
        """Names of the checks that passed, in registry order."""
        return tuple(o.check for o in self.outcomes if o.status is OutcomeStatus.PASSED)

    @property
    def skipped(self) -> Mapping[str, str]:
        """Check name → documented skip reason (a read-only mapping)."""
        return MappingProxyType(
            {o.check: o.detail for o in self.outcomes if o.status is OutcomeStatus.SKIPPED}
        )

    @property
    def failed(self) -> tuple[str, ...]:
        """Names of the checks that failed, in registry order."""
        return tuple(o.check for o in self.outcomes if o.status is OutcomeStatus.FAILED)

    def failure_for(self, check: str) -> ConformanceFailure | None:
        """The failure of one check (used by the broken-double tests to name the reason)."""
        for failure in self.failures:
            if failure.check == check:
                return failure
        return None

    def outcome_for(self, check: str) -> CheckOutcome | None:
        """The outcome of one check, if the registry ran it."""
        for outcome in self.outcomes:
            if outcome.check == check:
                return outcome
        return None


__all__ = [
    "AdapterFactory",
    "AdapterProfile",
    "CheckOutcome",
    "CheckSkippedError",
    "ConformanceFacts",
    "ConformanceFailure",
    "ConformanceReport",
    "ErrorScenario",
    "GatedFactory",
    "ObjectKind",
    "OutcomeStatus",
    "ReadBack",
    "RequestCounter",
    "same_instance",
]
