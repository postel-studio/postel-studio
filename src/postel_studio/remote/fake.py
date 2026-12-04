"""Deterministic in-memory PRP adapter + fixtures (G01 D12).

This is the reference implementation the contract suite runs against, and the fixture set every
later adapter slice is compared to (G06/G07). Two properties are non-negotiable:

- **Deterministic and offline.** No network, no filesystem, no real clock: timestamps start at a
  fixed fixture instant and advance one second per write, ids come from counters, so two fresh
  instances running the same sequence produce field-for-field identical results.
- **Raw bodies are verbatim.** Fixture bodies deliberately contain ``<postel-b-…>`` and
  ``<postel-m-…>`` markers — including one inside a fenced code block. The adapter stores and
  returns them byte for byte; rendering, marker parsing and normalisation belong to G05 (D3).

Fault injection is how the suite proves the whole error taxonomy:
:meth:`FakeRemoteAdapter.plan_fault` queues a failure for the next matching call,
:meth:`expire_auth` produces ``auth`` and
:meth:`set_capabilities` produces ``forbidden`` (D11).

Known divergence from GitHub: this fake gives pull requests and issues **separate number
namespaces**, so a fixture can name both ``1``. Real GitHub shares the namespace (a PR *is* an
issue); G03's GitHub adapter owns that mapping. The fake is a contract fixture, not a platform
simulator, and the divergence is stated here so nobody copies it into a real adapter.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Final

from postel_studio.remote.adapter import idempotency_prefix, require_capability
from postel_studio.remote.errors import RemoteError, RemoteErrorKind
from postel_studio.remote.pagination import Cursor, page_of, query_fingerprint, resolve_offset
from postel_studio.remote.types import (
    Actor,
    Capabilities,
    Capability,
    Comment,
    Commit,
    CreatePullRequestInput,
    FileContent,
    ForkSummary,
    Issue,
    IssueState,
    MarkerEnvelope,
    Page,
    PullRequest,
    PullRequestState,
    Readme,
    Ref,
    RefKind,
    RepoRef,
    Review,
    ReviewEvent,
    ReviewState,
    ReviewSubmission,
    TreeEntry,
    TreeEntryType,
)

#: A valid Crockford-base32 ULID (doc 14 §2), reused by the demo markers.
BOT_ULID: Final = "01J8Z3K4M5N6P7Q8R9S0T1V2W3"

#: Every capability flag — the demo adapters start fully capable so every write path (and the one
#: optional read, G08) is testable; the suite narrows this to produce ``forbidden`` (D11).
ALL_CAPABILITIES: Final[Capabilities] = frozenset(
    {
        Capability.READ,
        Capability.COMMENT,
        Capability.PULL_REQUEST,
        Capability.REVIEW_WRITE,
        Capability.FORKS_READ,
    }
)

#: README fixture: an untrusted document whose fenced code contains marker-shaped text. It is raw
#: text and must come back untouched (doc 14 §4: README markers are not mentions).
DEMO_README: Final = (
    "# example\n"
    "\n"
    "A fixture repository for the PRP contract tests.\n"
    "\n"
    "```text\n"
    f"Literal marker text, not a mention: Reviewer<postel-m-{BOT_ULID}>\n"
    "```\n"
)

#: Bot comment fixture: leading bot marker + an inline mention marker + a fenced marker sample.
DEMO_BOT_BODY: Final = (
    f"<postel-b-{BOT_ULID}>收到，开始改。\n"
    f"请 Reviewer<postel-m-{BOT_ULID}> 看一下这个提交。\n"
    "\n"
    "```text\n"
    f"not a mention inside code: Reviewer<postel-m-{BOT_ULID}>\n"
    "```\n"
)

_DEMO_ACCOUNT: Final = Actor(platform_id="1000", login="postel-user", display_name="Postel User")
_DEMO_REVIEWER: Final = Actor(platform_id="1001", login="grace", display_name="Grace Hopper")


def _isoformat(moment: datetime) -> str:
    """ISO-8601 UTC with a ``Z`` suffix — the one timestamp shape PRP allows (D4)."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(slots=True)
class FakeFault:
    """One queued failure: the next matching call raises it (D12)."""

    kind: RemoteErrorKind
    op: str | None = None
    message: str = ""
    retry_after: float | None = None
    remaining: int = 1


@dataclass(slots=True)
class FakeDataset:
    """The in-memory repository the fake adapter serves (mutable: writes land here).

    ``trees`` / ``files`` / ``readmes`` / ``commits`` are keyed by canonical **ref name**; the
    adapter resolves a sha to its ref name before looking anything up. ``pulls`` / ``issues`` /
    ``comments`` / ``reviews`` are keyed by platform number (D5).
    """

    repo: RepoRef
    account: Actor
    refs: tuple[Ref, ...] = ()
    trees: dict[str, tuple[TreeEntry, ...]] = field(default_factory=dict)
    files: dict[tuple[str, str], FileContent] = field(default_factory=dict)
    readmes: dict[str, Readme] = field(default_factory=dict)
    commits: dict[str, tuple[Commit, ...]] = field(default_factory=dict)
    pulls: dict[int, PullRequest] = field(default_factory=dict)
    issues: dict[int, Issue] = field(default_factory=dict)
    comments: dict[int, list[Comment]] = field(default_factory=dict)
    reviews: dict[int, list[Review]] = field(default_factory=dict)
    forks: tuple[ForkSummary, ...] = ()
    clock_start: datetime = field(
        default_factory=lambda: datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC)
    )

    @classmethod
    def demo(cls) -> FakeDataset:
        """A repository rich enough for every operation, pagination state and marker body."""
        main_sha = "a" * 40
        feature_sha = "b" * 40
        base = datetime(2026, 11, 20, 9, 0, 0, tzinfo=UTC)
        commits = tuple(
            Commit(
                sha=f"{index:040x}",
                parents=() if index == 1 else (f"{index - 1:040x}",),
                author=_DEMO_ACCOUNT,
                message=message,
                date=_isoformat(base + timedelta(days=index)),
            )
            for index, message in enumerate(
                (
                    "Initial commit",
                    "Add marker transport",
                    "Document the marker grammar",
                    "Paginate commit lists",
                    "Prepare the release",
                ),
                start=1,
            )
        )
        pulls = {
            1: PullRequest(
                number=1,
                title="Add marker transport",
                body=(f"Adds the marker transport.\n\nUses `<postel-b-{BOT_ULID}>` internally.\n"),
                state=PullRequestState.OPEN,
                draft=False,
                head="feature/markers",
                base="main",
                author=_DEMO_ACCOUNT,
                created_at=_isoformat(datetime(2026, 11, 25, 10, 0, 0, tzinfo=UTC)),
                updated_at=_isoformat(datetime(2026, 11, 26, 10, 0, 0, tzinfo=UTC)),
            ),
            2: PullRequest(
                number=2,
                title="Old experiment",
                body="Superseded by #1.",
                state=PullRequestState.CLOSED,
                draft=True,
                head="experiment",
                base="main",
                author=_DEMO_REVIEWER,
                created_at=_isoformat(datetime(2026, 11, 21, 8, 0, 0, tzinfo=UTC)),
                updated_at=_isoformat(datetime(2026, 11, 22, 8, 0, 0, tzinfo=UTC)),
            ),
        }
        issues = {
            1: Issue(
                number=1,
                title="Marker rendering puzzle",
                body=f"README code fences must not treat <postel-m-{BOT_ULID}> as a mention.",
                state=IssueState.OPEN,
                labels=("design", "m3"),
                author=_DEMO_REVIEWER,
            ),
            2: Issue(
                number=2,
                title="Ship the remote seam",
                body="Tracking slice G01.",
                state=IssueState.CLOSED,
                labels=(),
                author=_DEMO_ACCOUNT,
            ),
        }
        # G08: three forks (more than the default page size of two, so a cursor walk is real),
        # newest first — the order ``list_forks`` documents. Ids, urls and timestamps are fixtures,
        # not clock-derived, so two fresh adapters return field-for-field identical pages.
        forks = (
            ForkSummary(
                id="7001",
                owner="mallory",
                name="example",
                url="https://example.invalid/mallory/example",
                created_at=_isoformat(datetime(2026, 11, 28, 15, 0, 0, tzinfo=UTC)),
            ),
            ForkSummary(
                id="7002",
                owner="ada",
                name="example",
                url="https://example.invalid/ada/example",
                created_at=_isoformat(datetime(2026, 11, 27, 9, 30, 0, tzinfo=UTC)),
            ),
            ForkSummary(
                id="7003",
                owner="grace",
                name="example-fork",
                url="https://example.invalid/grace/example-fork",
                created_at=_isoformat(datetime(2026, 11, 24, 8, 0, 0, tzinfo=UTC)),
            ),
        )
        return cls(
            repo=RepoRef(
                id="postel/example",
                owner="postel",
                name="example",
                default_branch="main",
                private=False,
                capabilities=ALL_CAPABILITIES,
            ),
            account=_DEMO_ACCOUNT,
            refs=(
                Ref(name="main", sha=main_sha, kind=RefKind.BRANCH),
                Ref(name="feature/markers", sha=feature_sha, kind=RefKind.BRANCH),
                Ref(name="v0.1.0", sha=main_sha, kind=RefKind.TAG),
            ),
            trees={
                "main": (
                    TreeEntry("README.md", "100644", TreeEntryType.BLOB, 120, "1" * 40),
                    TreeEntry("docs", "040000", TreeEntryType.TREE, None, "2" * 40),
                    TreeEntry("docs/guide.md", "100644", TreeEntryType.BLOB, 64, "3" * 40),
                    TreeEntry("src", "040000", TreeEntryType.TREE, None, "4" * 40),
                    TreeEntry("src/app.py", "100644", TreeEntryType.BLOB, 18, "5" * 40),
                    TreeEntry("src/markers.py", "100644", TreeEntryType.BLOB, 96, "6" * 40),
                ),
                "feature/markers": (
                    TreeEntry("README.md", "100644", TreeEntryType.BLOB, 120, "1" * 40),
                    TreeEntry("src", "040000", TreeEntryType.TREE, None, "4" * 40),
                    TreeEntry("src/markers.py", "100644", TreeEntryType.BLOB, 140, "7" * 40),
                ),
            },
            files={
                ("main", "README.md"): FileContent("README.md", DEMO_README),
                ("main", "docs/guide.md"): FileContent(
                    "docs/guide.md", "# guide\n\nHow to use it.\n"
                ),
                ("main", "src/app.py"): FileContent("src/app.py", "print('hello')\n"),
                ("main", "src/markers.py"): FileContent(
                    "src/markers.py", "MARKERS_ARE_RAW = True\n"
                ),
                (
                    "feature/markers",
                    "src/markers.py",
                ): FileContent("src/markers.py", "MARKERS_ARE_RAW = True  # feature\n"),
            },
            readmes={"main": Readme("README.md", DEMO_README)},
            commits={"main": commits, "feature/markers": (commits[-1],)},
            pulls=pulls,
            issues=issues,
            comments={
                1: [
                    Comment(
                        id="1001",
                        raw_body=DEMO_BOT_BODY,
                        author=_DEMO_ACCOUNT,
                        created_at=_isoformat(datetime(2026, 11, 25, 11, 0, 0, tzinfo=UTC)),
                    ),
                    Comment(
                        id="1002",
                        raw_body="LGTM, thanks.",
                        author=_DEMO_REVIEWER,
                        created_at=_isoformat(datetime(2026, 11, 26, 9, 0, 0, tzinfo=UTC)),
                    ),
                ],
                2: [
                    Comment(
                        id="1003",
                        raw_body="Closing this; superseded.",
                        author=_DEMO_REVIEWER,
                        created_at=_isoformat(datetime(2026, 11, 22, 9, 0, 0, tzinfo=UTC)),
                    )
                ],
            },
            reviews={
                1: [
                    Review(
                        id="5001",
                        state=ReviewState.APPROVED,
                        body="Looks good to me.",
                        author=_DEMO_REVIEWER,
                        submitted_at=_isoformat(datetime(2026, 11, 26, 12, 0, 0, tzinfo=UTC)),
                    )
                ]
            },
            forks=forks,
        )

    @classmethod
    def empty(cls) -> FakeDataset:
        """A repository shell: no refs, tree, files, commits, PRs, issues, comments or reviews."""
        return cls(
            repo=RepoRef(
                id="postel/empty",
                owner="postel",
                name="empty",
                default_branch="main",
                private=True,
                capabilities=ALL_CAPABILITIES,
            ),
            account=_DEMO_ACCOUNT,
        )


class FakeRemoteAdapter:
    """In-memory :class:`postel_studio.remote.adapter.RemoteAdapter` (D12).

    The public surface is the PRP interface; the extra methods (``plan_fault`` /
    ``set_capabilities`` / ``expire_auth`` / ``restore_auth``) are the contract suite's controls and
    are not part of PRP.
    """

    def __init__(
        self,
        dataset: FakeDataset | None = None,
        *,
        capabilities: Capabilities | None = None,
        page_size: int = 2,
        authenticated: bool = True,
    ) -> None:
        self._dataset = FakeDataset.demo() if dataset is None else dataset
        if capabilities is not None:
            self.set_capabilities(capabilities)
        if page_size < 1:
            raise ValueError(f"page_size must be >= 1, got {page_size}")
        self._page_size = page_size
        self._authenticated = authenticated
        self._faults: list[FakeFault] = []
        self._tick = 0
        self._comment_seq = 9000
        self._review_seq = 6000

    # -- contract-suite controls (not part of PRP) ------------------------------------------------
    @property
    def dataset(self) -> FakeDataset:
        """Live fixture state, so tests can assert what a write actually changed."""
        return self._dataset

    def plan_fault(
        self,
        kind: RemoteErrorKind | str,
        *,
        op: str | None = None,
        retry_after: float | None = None,
        count: int = 1,
        message: str = "",
    ) -> None:
        """Queue ``count`` failures of ``kind`` for calls matching ``op`` (``None`` = any op)."""
        resolved = RemoteErrorKind(kind)
        if resolved is RemoteErrorKind.RATE_LIMITED and retry_after is None:
            retry_after = 1.0
        if resolved is not RemoteErrorKind.RATE_LIMITED and retry_after is not None:
            raise ValueError("retry_after is only legal for rate_limited faults (D7)")
        if count < 1:
            raise ValueError(f"count must be >= 1, got {count}")
        self._faults.append(
            FakeFault(
                kind=resolved,
                op=op,
                message=message,
                retry_after=retry_after,
                remaining=count,
            )
        )

    def set_capabilities(self, capabilities: Capabilities) -> None:
        """Advertise a different capability set (the ``forbidden`` scenario, D11)."""
        self._dataset.repo = replace(self._dataset.repo, capabilities=frozenset(capabilities))

    def expire_auth(self) -> None:
        """Make every subsequent operation fail with ``auth`` until :meth:`restore_auth`."""
        self._authenticated = False

    def restore_auth(self) -> None:
        """Return to a valid credential."""
        self._authenticated = True

    # -- internals --------------------------------------------------------------------------------
    def _guard(self, op: str) -> None:
        """Auth, then queued faults, then (per operation) capability — in that order."""
        if not self._authenticated:
            raise RemoteError(
                RemoteErrorKind.AUTH,
                "credential expired or missing; reconnect the account",
                op=op,
            )
        for index, fault in enumerate(self._faults):
            if fault.op is not None and fault.op != op:
                continue
            fault.remaining -= 1
            if fault.remaining <= 0:
                del self._faults[index]
            raise RemoteError(
                fault.kind,
                fault.message or f"injected {fault.kind.value} fault",
                retry_after=fault.retry_after,
                op=op,
            )

    def _now(self) -> str:
        """Deterministic clock: fixture start + one second per call made by a write operation."""
        moment = self._dataset.clock_start + timedelta(seconds=self._tick)
        self._tick += 1
        return _isoformat(moment)

    def _canonical_ref(self, ref: str, *, op: str) -> str:
        for candidate in self._dataset.refs:
            if ref in (candidate.name, candidate.sha):
                return candidate.name
        raise RemoteError(RemoteErrorKind.NOT_FOUND, f"ref {ref!r} does not exist", op=op)

    def _pull(self, number: int, *, op: str) -> PullRequest:
        pull = self._dataset.pulls.get(number)
        if pull is None:
            raise RemoteError(
                RemoteErrorKind.NOT_FOUND, f"pull request {number} does not exist", op=op
            )
        return pull

    def _issue(self, number: int, *, op: str) -> Issue:
        issue = self._dataset.issues.get(number)
        if issue is None:
            raise RemoteError(RemoteErrorKind.NOT_FOUND, f"issue {number} does not exist", op=op)
        return issue

    # -- read operations (doc 17 §3) ---------------------------------------------------------------
    def capabilities(self) -> Capabilities:
        # Static per platform, so it never fails: a caller may ask before authenticating.
        return self._dataset.repo.capabilities

    def get_repo(self) -> RepoRef:
        self._guard("get_repo")
        return self._dataset.repo

    def list_refs(self) -> tuple[Ref, ...]:
        self._guard("list_refs")
        return self._dataset.refs

    def get_tree(self, ref: str) -> tuple[TreeEntry, ...]:
        self._guard("get_tree")
        name = self._canonical_ref(ref, op="get_tree")
        tree = self._dataset.trees.get(name)
        if tree is None:
            raise RemoteError(
                RemoteErrorKind.NOT_FOUND, f"no tree recorded for ref {name!r}", op="get_tree"
            )
        return tree

    def get_file(self, ref: str, path: str) -> FileContent:
        self._guard("get_file")
        name = self._canonical_ref(ref, op="get_file")
        content = self._dataset.files.get((name, path))
        if content is None:
            raise RemoteError(
                RemoteErrorKind.NOT_FOUND,
                f"file {path!r} does not exist at {name!r}",
                op="get_file",
            )
        return content

    def get_readme(self, ref: str) -> Readme:
        self._guard("get_readme")
        name = self._canonical_ref(ref, op="get_readme")
        readme = self._dataset.readmes.get(name)
        if readme is None:
            raise RemoteError(
                RemoteErrorKind.NOT_FOUND, f"no README at ref {name!r}", op="get_readme"
            )
        return readme

    def list_commits(self, ref: str, page: Cursor | None = None) -> Page[Commit]:
        self._guard("list_commits")
        name = self._canonical_ref(ref, op="list_commits")
        query = query_fingerprint("list_commits", ref=name)
        offset = resolve_offset(page, query=query)
        # The dataset stores commits oldest → newest; PRP's documented order is newest first.
        newest_first = tuple(reversed(self._dataset.commits.get(name, ())))
        return page_of(newest_first, query=query, offset=offset, page_size=self._page_size)

    def list_pull_requests(
        self, state: PullRequestState | None = None, page: Cursor | None = None
    ) -> Page[PullRequest]:
        self._guard("list_pull_requests")
        query = query_fingerprint("list_pull_requests", state=state)
        offset = resolve_offset(page, query=query)
        pulls = [
            pull
            for pull in sorted(
                self._dataset.pulls.values(), key=lambda item: item.number, reverse=True
            )
            if state is None or pull.state is state
        ]
        return page_of(pulls, query=query, offset=offset, page_size=self._page_size)

    def get_pull_request(self, number: int) -> PullRequest:
        self._guard("get_pull_request")
        return self._pull(number, op="get_pull_request")

    def list_comments(self, number: int) -> tuple[Comment, ...]:
        self._guard("list_comments")
        self._pull(number, op="list_comments")
        return tuple(self._dataset.comments.get(number, ()))

    def list_issues(
        self, state: IssueState | None = None, page: Cursor | None = None
    ) -> Page[Issue]:
        self._guard("list_issues")
        query = query_fingerprint("list_issues", state=state)
        offset = resolve_offset(page, query=query)
        issues = [
            issue
            for issue in sorted(
                self._dataset.issues.values(), key=lambda item: item.number, reverse=True
            )
            if state is None or issue.state is state
        ]
        return page_of(issues, query=query, offset=offset, page_size=self._page_size)

    def get_issue(self, number: int) -> Issue:
        self._guard("get_issue")
        return self._issue(number, op="get_issue")

    def list_reviews(self, number: int) -> tuple[Review, ...]:
        self._guard("list_reviews")
        self._pull(number, op="list_reviews")
        return tuple(self._dataset.reviews.get(number, ()))

    def list_forks(self, page: Cursor | None = None) -> Page[ForkSummary]:
        """The demo dataset's forks, newest first, cursor-paginated (G08 D1/D5).

        The reference adapter is fully capable, so this must be a real list: the conformance runner
        uses it to prove that a declared ``forks_read`` produces an observable effect instead of an
        invented empty page.
        """
        self._guard("list_forks")
        require_capability(self.capabilities(), Capability.FORKS_READ, op="list_forks")
        query = query_fingerprint("list_forks")
        offset = resolve_offset(page, query=query)
        return page_of(self._dataset.forks, query=query, offset=offset, page_size=self._page_size)

    # -- write operations (doc 17 §3, capability-gated) --------------------------------------------
    def post_comment(self, number: int, body: str, marker_envelope: MarkerEnvelope) -> Comment:
        """Post a comment; a retry of the same attempt returns the existing one (17 §4).

        Same key as the real GitHub adapter (V08, Q02 G3): the body's **attempt-scoped** bot header
        as a *prefix* (not a substring — a marker quoted inside a fence is not a key), and the
        comment must have been authored by the account this adapter posts as. The reference
        implementation the conformance suite certifies must not pass a contract the real adapter
        no longer honours.
        """
        self._guard("post_comment")
        require_capability(self.capabilities(), Capability.COMMENT, op="post_comment")
        self._pull(number, op="post_comment")
        if not marker_envelope.marker:
            raise ValueError("post_comment requires a non-empty MarkerEnvelope.marker")
        marker = idempotency_prefix(body, marker_envelope.marker)
        account = self._dataset.account.login.casefold()
        existing = self._dataset.comments.setdefault(number, [])
        for comment in existing:
            if not comment.raw_body.startswith(marker):
                continue
            if comment.author.login.casefold() == account:
                return comment  # idempotent retry (17 §4): our attempt already landed
        self._comment_seq += 1
        comment = Comment(
            id=str(self._comment_seq),
            raw_body=body,
            author=self._dataset.account,
            created_at=self._now(),
        )
        existing.append(comment)
        return comment

    def create_pull_request(self, params: CreatePullRequestInput) -> PullRequest:
        self._guard("create_pull_request")
        require_capability(self.capabilities(), Capability.PULL_REQUEST, op="create_pull_request")
        head = self._canonical_ref(params.head, op="create_pull_request")
        base = self._canonical_ref(params.base, op="create_pull_request")
        for pull in self._dataset.pulls.values():
            if pull.state is PullRequestState.OPEN and pull.head == head and pull.base == base:
                raise RemoteError(
                    RemoteErrorKind.CONFLICT,
                    f"an open pull request for {head!r} -> {base!r} already exists",
                    op="create_pull_request",
                )
        number = max(self._dataset.pulls, default=0) + 1
        now = self._now()
        pull = PullRequest(
            number=number,
            title=params.title,
            body=params.body,
            state=PullRequestState.OPEN,
            draft=params.draft,
            head=head,
            base=base,
            author=self._dataset.account,
            created_at=now,
            updated_at=now,
        )
        self._dataset.pulls[number] = pull
        return pull

    def submit_review(self, number: int, review: ReviewSubmission) -> Review:
        """Append a review and return it; the body is echoed, never normalised (G08 D6).

        ``ReviewSubmission.body`` is what the caller sent (markers and all): the fake is the
        reference for the raw-text rule, so a submitted body that comes back changed is a bug in a
        double, not a licence for the real adapter to differ.
        """
        self._guard("submit_review")
        require_capability(self.capabilities(), Capability.REVIEW_WRITE, op="submit_review")
        self._pull(number, op="submit_review")
        state = {
            ReviewEvent.APPROVE: ReviewState.APPROVED,
            ReviewEvent.REQUEST_CHANGES: ReviewState.CHANGES_REQUESTED,
            ReviewEvent.COMMENT: ReviewState.COMMENTED,
        }[review.event]
        self._review_seq += 1
        created = Review(
            id=str(self._review_seq),
            state=state,
            body=review.body,
            author=self._dataset.account,
            submitted_at=self._now(),
        )
        self._dataset.reviews.setdefault(number, []).append(created)
        return created


__all__ = [
    "ALL_CAPABILITIES",
    "BOT_ULID",
    "DEMO_BOT_BODY",
    "DEMO_README",
    "FakeDataset",
    "FakeFault",
    "FakeRemoteAdapter",
]
