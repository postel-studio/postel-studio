"""The shared PRP conformance checks (G07 D5–D12).

One function per check, all of the shape ``check_xxx(profile: AdapterProfile) -> None``:

- return normally = pass;
- raise :class:`~tests.conformance.model.CheckSkippedError` = the check is not part of this
  adapter's documented contract (only legal when declared in ``profile.expected_skips``, D4);
- raise anything else = fail, with the assertion message naming the violated rule.

The checks are **table-driven from the profile**, never adapter-specific: a new Gitee/GitCode
adapter reuses this file unchanged (doc 21). The reasons are written for the failure message a
reader sees in the report — "what could a broken adapter do that this assertion catches".
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial

from postel_studio.api import errors as app_errors
from postel_studio.remote import (
    ERROR_KINDS,
    OPTIONAL_READ_OPS,
    RETRYABLE_KINDS,
    WRITE_OP_CAPABILITY,
    WRITE_OPS,
    Capability,
    Comment,
    Commit,
    CreatePullRequestInput,
    FileContent,
    ForkSummary,
    Issue,
    MarkerEnvelope,
    Page,
    PullRequest,
    Readme,
    Ref,
    RefKind,
    RemoteAdapter,
    RemoteError,
    RemoteErrorKind,
    Review,
    ReviewEvent,
    ReviewState,
    ReviewSubmission,
    TreeEntry,
    TreeEntryType,
)
from tests.conformance.model import (
    AdapterProfile,
    CheckSkippedError,
    ConformanceFacts,
    ObjectKind,
)

#: Markers used by the write checks. The values are distinct so that — on the shared, stateful
#: GitHub fake server — one check's idempotent retry cannot make another check's post look done
#: (D12). All are valid Crockford-base32 ULIDs (doc 14 §2).
WRITE_MARKER = "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W4>"
RAW_WRITE_MARKER = "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W6>"
IDEMPOTENCY_MARKER = "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W7>"
GATING_MARKER = "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W8>"
#: V08's attempt-scoped marker: the bot id plus an attempt id inside the same tag (doc 14 §2.1).
AUTHORSHIP_MARKER = "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W9-01J8Z3K4M5N6P7Q8R9S0T1V2X1>"

#: The review body the raw-text check submits (G08 D6): both marker shapes, a `javascript:` link,
#: CRLF, a fenced block, an HTML-looking tag and a long line. Every one of those is text a reviewer
#: can type; an adapter that escapes, trims or line-ending-normalises any of it is broken, and a
#: body this size also proves nothing silently truncates.
HOSTILE_REVIEW_BODY = (
    f"{IDEMPOTENCY_MARKER}approving, but read this first<postel-m-01J8Z3K4M5N6P7Q8R9S0T1V2W3>\r\n"
    "a link that must stay text: javascript:alert('x')\n"
    "<script>alert('marker must stay raw')</script>\n"
    "\n"
    "```text\n"
    "fenced marker sample: <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>\n"
    "```\n" + ("reviewer prose padded to prove nothing truncates: " * 60) + "\n"
)

#: Check function signature.
CheckRunner = Callable[[AdapterProfile], None]


@dataclass(frozen=True, slots=True)
class Check:
    """One named check: the report and ``expected_skips`` address checks by ``name``."""

    name: str
    run: CheckRunner


# -- helpers -------------------------------------------------------------------------------------
def _caps_text(capabilities: Iterable[Capability]) -> str:
    return "{" + ", ".join(sorted(cap.value for cap in capabilities)) + "}"


def _remote_error(call: Callable[[], object], *, context: str) -> RemoteError:
    """Invoke ``call`` and return the ``RemoteError`` it must raise (anything else is a failure)."""
    try:
        call()
    except RemoteError as exc:
        return exc
    except Exception as exc:  # a raw platform exception is exactly the class of bug this catches
        raise AssertionError(
            f"{context}: raised {type(exc).__name__} ({exc}), not RemoteError"
        ) from exc
    raise AssertionError(f"{context}: did not raise RemoteError")


def _assert_raw_text(expected: str, actual: str, *, context: str) -> None:
    """The byte-exact text rule of D9: no rendering, no escaping, no line-ending normalisation."""
    assert "&lt;" not in actual and "&amp;" not in actual, (
        f"{context} HTML-escaped the body; PRP returns raw text"
    )
    assert actual == expected, (
        f"{context}: text was normalised (expected {len(expected)} chars, got {len(actual)})"
    )
    if "```" in expected:
        assert "```" in actual, f"{context}: fenced code blocks were lost"
    if "<postel-" in expected:
        assert actual.count("<postel-") == expected.count("<postel-"), (
            f"{context}: marker-shaped text was mutated (markers are identity evidence)"
        )
    if "\r\n" in expected:
        assert "\r\n" in actual, f"{context}: line endings were normalised"


def _invoke_optional_read(adapter: RemoteAdapter, op: str) -> object:
    """Call one optional read with fixture-ish arguments (the gate, not the data, is under test)."""
    if op == "list_forks":
        return adapter.list_forks()
    raise AssertionError(f"unknown optional read {op!r}")


def _invoke_write(adapter: RemoteAdapter, op: str, facts: ConformanceFacts) -> object:
    """Call one write operation with fixture-ish arguments (gating is checked before validation)."""
    if op == "post_comment":
        return adapter.post_comment(
            facts.write_number, "conformance", MarkerEnvelope(marker=GATING_MARKER)
        )
    if op == "create_pull_request":
        return adapter.create_pull_request(
            CreatePullRequestInput(
                head=facts.create_head,
                base=facts.create_base,
                title="conformance",
                body="conformance",
            )
        )
    if op == "submit_review":
        return adapter.submit_review(
            facts.review_number, ReviewSubmission(event=ReviewEvent.COMMENT, body="conformance")
        )
    raise AssertionError(f"unknown write operation {op!r}")


# -- 1. capabilities (D3/D4) ---------------------------------------------------------------------
def check_capabilities(profile: AdapterProfile) -> None:
    """The adapter advertises exactly the profile's capability set, and `read` is always there."""
    adapter = profile.make_adapter()
    advertised = adapter.capabilities()
    assert advertised == profile.capabilities, (
        f"adapter advertises {_caps_text(advertised)}, profile says "
        f"{_caps_text(profile.capabilities)}"
    )
    assert Capability.READ in advertised, "every adapter must advertise read (17 §3)"
    assert advertised <= frozenset(Capability), f"unknown capability flags: {advertised!r}"
    repo = adapter.get_repo()
    assert repo.capabilities == advertised, (
        f"get_repo().capabilities {_caps_text(repo.capabilities)} disagrees with capabilities() "
        f"{_caps_text(advertised)}"
    )


# -- 2. read surface (D5/D11) --------------------------------------------------------------------
def check_read_surface(profile: AdapterProfile) -> None:
    """Read ops return normalised types; present objects exist, absent ones degrade honestly."""
    adapter = profile.make_adapter()
    facts = profile.facts

    repo = adapter.get_repo()
    assert repo.name == facts.repo_name, f"RepoRef.name {repo.name!r} != {facts.repo_name!r}"
    assert repo.default_branch == facts.default_branch, (
        f"RepoRef.default_branch {repo.default_branch!r} != {facts.default_branch!r}"
    )

    refs = adapter.list_refs()
    assert refs, "list_refs returned nothing"
    assert all(isinstance(ref, Ref) for ref in refs), "list_refs returned a non-Ref"
    by_name = {ref.name: ref for ref in refs}
    assert facts.ref in by_name, f"fixture ref {facts.ref!r} is missing from list_refs"
    assert by_name[facts.ref].kind is RefKind.BRANCH
    assert facts.other_ref in by_name, f"second fixture ref {facts.other_ref!r} is missing"
    assert all(len(ref.sha) in (40, 64) for ref in refs), "a Ref.sha is not an object id"

    entries = adapter.get_tree(facts.ref)
    assert entries, "get_tree returned nothing"
    assert all(isinstance(entry, TreeEntry) for entry in entries), "get_tree returned a non-entry"
    paths = {entry.path for entry in entries}
    assert facts.file_path in paths, f"{facts.file_path!r} is missing from the tree"
    directories = [entry for entry in entries if entry.type is TreeEntryType.TREE]
    blobs = [entry for entry in entries if entry.type is TreeEntryType.BLOB]
    assert directories and all(entry.size is None for entry in directories), (
        "a directory entry must have size None (17 §2, G01 D6)"
    )
    assert blobs and all(isinstance(entry.size, int) for entry in blobs), (
        "a blob entry must have an integer size"
    )

    content = adapter.get_file(facts.ref, facts.file_path)
    assert isinstance(content, FileContent)
    assert content.path == facts.file_path
    assert content.text == facts.file_text, f"get_file({facts.file_path!r}) text differs"

    readme = adapter.get_readme(facts.ref)
    assert isinstance(readme, Readme)
    assert readme.path == facts.readme_path, f"README path {readme.path!r}"
    assert readme.text == facts.readme_text, "get_readme text differs"

    commits = adapter.list_commits(facts.ref)
    assert isinstance(commits, Page), "list_commits did not return a Page"
    assert commits.items, "list_commits returned an empty first page"
    assert all(isinstance(commit, Commit) for commit in commits.items)
    assert len(commits.items) == min(facts.page_size, len(facts.commits)), (
        "the first commit page is not page_size long"
    )

    if ObjectKind.PULL_REQUEST in profile.object_support:
        pulls = adapter.list_pull_requests()
        assert all(isinstance(pull, PullRequest) for pull in pulls.items)
        assert tuple(pull.number for pull in pulls.items) == facts.pull_request_page, (
            "the first pull request page is not the fixture page"
        )
        first_pull = adapter.get_pull_request(facts.pull_request_page[0])
        assert isinstance(first_pull, PullRequest)
        assert first_pull.number == facts.pull_request_page[0]
    else:
        assert adapter.list_pull_requests() == Page.empty(), (
            "a platform without pull requests must return an honest empty page"
        )
        missing = _remote_error(
            lambda: adapter.get_pull_request(1), context="get_pull_request without PR data"
        )
        assert missing.kind is RemoteErrorKind.NOT_FOUND

    if ObjectKind.ISSUE in profile.object_support:
        issues = adapter.list_issues()
        assert all(isinstance(issue, Issue) for issue in issues.items)
        assert tuple(issue.number for issue in issues.items) == facts.issue_page, (
            "the first issue page is not the fixture page"
        )
        first_issue = adapter.get_issue(facts.issue_page[0])
        assert isinstance(first_issue, Issue)
        assert first_issue.number == facts.issue_page[0]
    else:
        assert adapter.list_issues() == Page.empty(), (
            "a platform without issues must return an honest empty page"
        )
        missing_issue = _remote_error(
            lambda: adapter.get_issue(1), context="get_issue without issue data"
        )
        assert missing_issue.kind is RemoteErrorKind.NOT_FOUND

    if ObjectKind.COMMENT in profile.object_support:
        comments = adapter.list_comments(facts.comment_number)
        assert all(isinstance(comment, Comment) for comment in comments)
        assert tuple(comment.id for comment in comments[: len(facts.comment_ids)]) == (
            facts.comment_ids
        ), "the fixture comments are missing or reordered"
    else:
        missing_comments = _remote_error(
            lambda: adapter.list_comments(1), context="list_comments without comment data"
        )
        assert missing_comments.kind is RemoteErrorKind.NOT_FOUND

    if ObjectKind.REVIEW in profile.object_support:
        reviews = adapter.list_reviews(facts.review_number)
        assert all(isinstance(review, Review) for review in reviews)
        assert tuple(review.id for review in reviews[: len(facts.review_ids)]) == (
            facts.review_ids
        ), "the fixture reviews are missing or reordered"
    else:
        missing_reviews = _remote_error(
            lambda: adapter.list_reviews(1), context="list_reviews without review data"
        )
        assert missing_reviews.kind is RemoteErrorKind.NOT_FOUND


# -- 2b. the optional read: forks (G08 D1/D5) ----------------------------------------------------
def check_forks_read(profile: AdapterProfile) -> None:
    """A declared ``forks_read`` produces the real list — paginated, ordered, deterministic.

    This is the check that makes an invented ``Page.empty()`` impossible to ship: the fixture spans
    more than one page, so the walk has to advance a cursor, and the last page has to be short. An
    adapter that claims ``forks_read`` and returns nothing (or one flat page, or a different order)
    fails here rather than on a page that renders "0 forks".
    """
    if Capability.FORKS_READ not in profile.capabilities:
        raise CheckSkippedError(
            "no forks_read capability: the adapter refuses list_forks instead of inventing an "
            "empty fork list (G08 D5); capability_gating proves the refusal without a request"
        )
    facts = profile.facts
    expected = facts.forks
    assert len(expected) > facts.page_size, "the fixture must span more than one page (model.py)"

    adapter = profile.make_adapter()
    page = adapter.list_forks()
    seen: list[str] = []
    pages = 1
    while True:
        assert isinstance(page, Page), "list_forks did not return a Page"
        assert all(isinstance(fork, ForkSummary) for fork in page.items), (
            "list_forks returned something that is not a ForkSummary"
        )
        for fork in page.items:
            assert fork.id and fork.owner and fork.name and fork.url, (
                f"a ForkSummary is missing an identity field: {fork!r}"
            )
            assert fork.created_at.endswith("Z") and "T" in fork.created_at, (
                f"ForkSummary.created_at is not ISO-8601 UTC: {fork.created_at!r}"
            )
            seen.append(f"{fork.owner}/{fork.name}")
        if page.next_cursor is None:
            break
        assert len(page.items) == facts.page_size, (
            f"page {pages} is not full ({len(page.items)} items, expected {facts.page_size})"
        )
        page = adapter.list_forks(page.next_cursor)
        pages += 1
        assert pages <= len(expected) // facts.page_size + 2, (
            "the fork cursor did not terminate (a cursor that does not advance is a failure)"
        )
    assert tuple(seen) == expected, (
        f"the fork walk is {seen!r}, the fixture says {list(expected)!r} (order and content)"
    )
    assert len(set(seen)) == len(seen), "the fork walk repeated an item"

    rerun = profile.make_adapter()
    assert tuple(f"{fork.owner}/{fork.name}" for fork in rerun.list_forks().items) == (
        tuple(f"{fork.owner}/{fork.name}" for fork in profile.make_adapter().list_forks().items)
    ), "two fresh adapters returned different first pages (non-deterministic list_forks)"

    cursor = rerun.list_forks().next_cursor
    assert cursor is not None, "the fixture must produce a fork cursor (more than one page)"
    foreign = _remote_error(
        lambda: rerun.list_forks(profile.make_adapter().list_commits(facts.ref).next_cursor or ""),
        context="a list_commits cursor used on list_forks",
    )
    assert foreign.kind is RemoteErrorKind.CONFLICT, (
        "a cursor from another operation must be conflict on list_forks too"
    )


# -- 3. error normalisation (D6) -----------------------------------------------------------------
def check_error_normalisation(profile: AdapterProfile) -> None:
    """Every reachable kind is produced exactly; every unreachable kind is documented (D6)."""
    reachable = set(profile.error_scenarios)
    unreachable = set(profile.unreachable_kinds)
    assert reachable | unreachable == set(ERROR_KINDS), (
        "the profile does not account for every one of the 7 error kinds: missing "
        f"{sorted(kind.value for kind in set(ERROR_KINDS) - (reachable | unreachable))}"
    )
    assert not (reachable & unreachable), "a kind is both reachable and declared unreachable"

    for kind in ERROR_KINDS:
        if kind in unreachable:
            assert profile.unreachable_kinds[kind].strip(), (
                f"{kind.value} is declared unreachable without a reason"
            )
            continue
        error = _remote_error(
            profile.error_scenarios[kind], context=f"scenario for the {kind.value} kind"
        )
        assert error.kind is kind, (
            f"the {kind.value} scenario raised {error.kind.value}: {error.message}"
        )
        assert error.app_code in app_errors.DOCUMENTED_CODES, (
            f"{kind.value} projects to {error.app_code!r}, which is not a documented 07 §1.3 code"
        )
        assert error.message.strip(), f"{kind.value} carries an empty message"
        if kind is RemoteErrorKind.RATE_LIMITED:
            assert error.retry_after is not None and error.retry_after > 0, (
                "rate_limited must carry a positive retry_after (17 §3)"
            )
            assert error.retryable, "rate_limited must be retryable"
        else:
            assert error.retry_after is None, (
                f"{kind.value} must not carry retry_after (only rate_limited does)"
            )
            assert error.retryable == (kind in RETRYABLE_KINDS), (
                f"{kind.value} retryability disagrees with the documented taxonomy"
            )


# -- 4. cursor contract (D7) ---------------------------------------------------------------------
def check_cursor_query_binding(profile: AdapterProfile) -> None:
    """A cursor is bound to its query; anything else is ``conflict``, never a new window."""
    facts = profile.facts
    first_page = profile.make_adapter().list_commits(facts.ref)
    cursor = first_page.next_cursor
    assert cursor is not None, "the fixture must produce a cursor (more than one commit page)"

    next_page = profile.make_adapter().list_commits(facts.ref, cursor)
    assert next_page.items, "a valid cursor must serve the next page"

    foreign_query = _remote_error(
        lambda: profile.make_adapter().list_commits(facts.other_ref, cursor),
        context="cursor from list_commits(ref) used on list_commits(other_ref)",
    )
    assert foreign_query.kind is RemoteErrorKind.CONFLICT, (
        "a cursor from a different query must be conflict, not a different window"
    )

    foreign_op = _remote_error(
        lambda: profile.make_adapter().list_issues(page=cursor),
        context="cursor from list_commits used on list_issues",
    )
    assert foreign_op.kind is RemoteErrorKind.CONFLICT, (
        "a cursor from another operation must be conflict"
    )

    malformed = _remote_error(
        lambda: profile.make_adapter().list_commits(facts.ref, "not-a-cursor"),
        context="list_commits with a malformed cursor",
    )
    assert malformed.kind is RemoteErrorKind.CONFLICT, (
        "a malformed cursor must be conflict (restart from page one)"
    )


# -- 5. pagination (D8) --------------------------------------------------------------------------
def check_pagination(profile: AdapterProfile) -> None:
    """Full traversal: exact order, no repeats, no drops, deterministic, bounded."""
    facts = profile.facts
    maximum_pages = len(facts.commits) // facts.page_size + 2

    def walk() -> list[str]:
        adapter = profile.make_adapter()
        page = adapter.list_commits(facts.ref)
        keys = [commit.sha for commit in page.items]
        pages = 1
        while page.next_cursor is not None:
            assert len(page.items) == facts.page_size, (
                f"page {pages} is not full ({len(page.items)} items, expected {facts.page_size})"
            )
            page = adapter.list_commits(facts.ref, page.next_cursor)
            keys.extend(commit.sha for commit in page.items)
            pages += 1
            assert pages <= maximum_pages, (
                f"pagination did not terminate within {maximum_pages} pages "
                "(a cursor that does not advance is a conformance failure, not a hang)"
            )
        assert 1 <= len(page.items) <= facts.page_size, "the last page has an illegal size"
        return keys

    first = walk()
    second = walk()
    assert tuple(first) == facts.commits, "the walked commit order does not match the fixture"
    assert len(set(first)) == len(first), "pagination repeated an item"
    assert first == second, "two fresh adapters walked different commit sequences"


# -- 6. raw bodies, read path (D9) ---------------------------------------------------------------
def check_raw_body_preservation(profile: AdapterProfile) -> None:
    """The read surface is byte-exact raw text: markers, fences, CRLF, no HTML escaping."""
    adapter = profile.make_adapter()
    facts = profile.facts
    readme = adapter.get_readme(facts.ref)
    _assert_raw_text(facts.readme_text, readme.text, context="get_readme")

    if ObjectKind.COMMENT not in profile.object_support:
        return
    expected = facts.comment_body
    assert expected is not None
    comments = adapter.list_comments(facts.comment_number)
    fixture_id = facts.comment_ids[0]
    matches = [comment for comment in comments if comment.id == fixture_id]
    assert matches, f"the fixture comment {fixture_id!r} is missing from list_comments"
    comment = matches[0]
    _assert_raw_text(expected, comment.raw_body, context=f"comment {fixture_id}")
    assert comment.body == expected, "Comment.body must be the raw_body alias (no second copy)"


# -- 7. raw bodies, write path (D9) --------------------------------------------------------------
def check_raw_body_preservation_write(profile: AdapterProfile) -> None:
    """A posted body is stored and returned byte-for-byte (markers, fences, CRLF intact)."""
    if Capability.COMMENT not in profile.capabilities:
        raise CheckSkippedError(
            "post_comment is not advertised (no comment capability); capability_gating proves the "
            "refusal and raw_body_preservation covers the read surface"
        )
    facts = profile.facts
    body = (
        f"{RAW_WRITE_MARKER}conformance raw body\r\n"
        "an inline mention Reviewer<postel-m-01J8Z3K4M5N6P7Q8R9S0T1V2W3>\n"
        "\n"
        "```text\n"
        "fenced marker sample: <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>\n"
        "```\n"
    )
    writer = profile.make_adapter()
    created = writer.post_comment(facts.write_number, body, MarkerEnvelope(marker=RAW_WRITE_MARKER))
    assert created.raw_body == body, "post_comment returned a body different from what was posted"
    stored = [
        comment
        for comment in profile.read_back(writer).list_comments(facts.write_number)
        if comment.id == created.id
    ]
    assert stored, f"the posted comment {created.id!r} is not readable back"
    _assert_raw_text(body, stored[0].raw_body, context="posted comment")


# -- 7b. raw bodies, review write (G08 D6) ------------------------------------------------------
def check_raw_body_preservation_review(profile: AdapterProfile) -> None:
    """A submitted review body arrives byte-for-byte — markers, `javascript:`, CRLF, long text.

    The review body is user prose the caller prefixed with the Bot's marker; the seam's job is to
    carry it unchanged (no escaping, no trimming, no line-ending normalisation, no truncation). A
    page's "request changes" text is exactly where an adapter would be tempted to sanitise.
    """
    if Capability.REVIEW_WRITE not in profile.capabilities:
        raise CheckSkippedError(
            "no review capability, so there is no submitted review body to preserve (G08 D6); "
            "capability_gating proves the refusal"
        )
    facts = profile.facts
    writer = profile.make_adapter()
    created = writer.submit_review(
        facts.review_number,
        ReviewSubmission(event=ReviewEvent.REQUEST_CHANGES, body=HOSTILE_REVIEW_BODY),
    )
    assert isinstance(created, Review)
    assert created.state is ReviewState.CHANGES_REQUESTED
    _assert_raw_text(HOSTILE_REVIEW_BODY, created.body, context="submit_review response")
    stored = [
        review
        for review in profile.read_back(writer).list_reviews(facts.review_number)
        if review.id == created.id
    ]
    assert stored, f"the submitted review {created.id!r} is not readable back"
    _assert_raw_text(HOSTILE_REVIEW_BODY, stored[0].body, context=f"review {created.id}")


# -- 8. capability gating (D10) ------------------------------------------------------------------
def check_capability_gating(profile: AdapterProfile) -> None:
    """Writes require their capability, and a refusal happens before any request is sent."""
    facts = profile.facts
    declared = profile.make_adapter()
    for op in WRITE_OPS:
        needed = WRITE_OP_CAPABILITY[op]
        if needed in profile.capabilities:
            continue
        refused = _remote_error(
            partial(_invoke_write, declared, op, facts),
            context=f"{op} on an adapter without the {needed.value} capability",
        )
        assert refused.kind is RemoteErrorKind.FORBIDDEN, (
            f"{op} without {needed.value} must be forbidden (no silent success)"
        )
        assert refused.app_code == "PERMISSION_DENIED"

    gated, counter = profile.make_gated_adapter()
    advertised = gated.capabilities()
    assert advertised == profile.gated_capabilities, (
        f"the gated adapter advertises {_caps_text(advertised)}, expected "
        f"{_caps_text(profile.gated_capabilities)}"
    )
    for op in WRITE_OPS:
        before = counter() if counter is not None else None
        refused = _remote_error(
            partial(_invoke_write, gated, op, facts),
            context=f"{op} on the gated read-only adapter",
        )
        assert refused.kind is RemoteErrorKind.FORBIDDEN, (
            f"{op} must be forbidden on the gated read-only adapter"
        )
        if counter is not None and before is not None:
            after = counter()
            assert after == before, (
                f"{op} refused only after sending {after - before} HTTP request(s); capability "
                "gating must precede the request"
            )

    # G08 D5: an optional read is gated exactly like a write — refusal, then nothing sent.
    for op, needed in OPTIONAL_READ_OPS.items():
        if needed in profile.capabilities:
            continue
        refused = _remote_error(
            partial(_invoke_optional_read, declared, op),
            context=f"{op} on an adapter without the {needed.value} capability",
        )
        assert refused.kind is RemoteErrorKind.FORBIDDEN, (
            f"{op} without {needed.value} must be forbidden — an empty page would invent a fact"
        )
        if counter is not None:
            before = counter()
            refused_gated = _remote_error(
                partial(_invoke_optional_read, gated, op),
                context=f"{op} on the gated read-only adapter",
            )
            after = counter()
            assert refused_gated.kind is RemoteErrorKind.FORBIDDEN
            assert after == before, (
                f"{op} refused only after sending {after - before} HTTP request(s); a gated read "
                "must be refused before the request"
            )


# -- 9/10/11. write honesty: a declared capability must have an observable effect (D11) ---------
def check_write_honesty_post_comment(profile: AdapterProfile) -> None:
    """A declared ``comment`` capability really posts: the comment is visible via list_comments."""
    if Capability.COMMENT not in profile.capabilities:
        raise CheckSkippedError(
            "post_comment is not advertised (no comment capability); capability_gating proves the "
            "refusal instead of a silent no-op"
        )
    facts = profile.facts
    body = f"{WRITE_MARKER}conformance comment\n"
    writer = profile.make_adapter()
    created = writer.post_comment(facts.write_number, body, MarkerEnvelope(marker=WRITE_MARKER))
    assert isinstance(created, Comment)
    assert created.raw_body == body, "the created comment does not carry the posted body verbatim"
    assert created.id, "the created comment has no platform id"
    comments = profile.read_back(writer).list_comments(facts.write_number)
    matches = [comment for comment in comments if comment.id == created.id]
    assert len(matches) == 1, (
        f"a declared comment capability produced no readable comment (id {created.id!r}); "
        "the adapter claimed success without posting"
    )
    assert matches[0].raw_body == body


def check_write_honesty_create_pull_request(profile: AdapterProfile) -> None:
    """A declared ``pull_request`` capability really creates: ``get_pull_request`` returns it."""
    if Capability.PULL_REQUEST not in profile.capabilities:
        raise CheckSkippedError(
            "create_pull_request is not advertised (no pull_request capability); "
            "capability_gating proves the refusal instead of a silent no-op"
        )
    facts = profile.facts
    writer = profile.make_adapter()
    created = writer.create_pull_request(
        CreatePullRequestInput(
            head=facts.create_head,
            base=facts.create_base,
            title="conformance: create",
            body="conformance body",
        )
    )
    assert isinstance(created, PullRequest)
    assert created.number > 0
    seen = profile.read_back(writer).get_pull_request(created.number)
    assert seen.number == created.number, (
        "a declared pull_request capability created a PR that get_pull_request cannot see"
    )
    assert seen.title == created.title
    assert seen.state is created.state
    assert (seen.head, seen.base) == (created.head, created.base), (
        "the created PR's head/base do not round-trip through get_pull_request"
    )
    assert seen.draft == created.draft


def check_write_honesty_submit_review(profile: AdapterProfile) -> None:
    """A declared ``review`` capability really submits: the review is visible via list_reviews."""
    if Capability.REVIEW not in profile.capabilities:
        raise CheckSkippedError(
            "submit_review is not advertised (no review capability, U31/17 §4); "
            "capability_gating proves the refusal instead of a silent no-op"
        )
    facts = profile.facts
    writer = profile.make_adapter()
    review = writer.submit_review(
        facts.review_number,
        ReviewSubmission(event=ReviewEvent.COMMENT, body="conformance review"),
    )
    assert isinstance(review, Review)
    assert review.state is ReviewState.COMMENTED
    reviews = profile.read_back(writer).list_reviews(facts.review_number)
    assert any(existing.id == review.id for existing in reviews), (
        "a declared review capability submitted a review nothing can read back"
    )


# -- 12. write idempotency by marker (D12) -------------------------------------------------------
def check_write_idempotency_post_comment(profile: AdapterProfile) -> None:
    """A retry with the same marker returns the existing comment instead of posting a duplicate."""
    if Capability.COMMENT not in profile.capabilities:
        raise CheckSkippedError(
            "no comment capability, so there is no post_comment retry contract to prove"
        )
    if not profile.marker_idempotency:
        raise CheckSkippedError(
            "marker idempotency is not part of this platform's write contract (17 §4)"
        )
    facts = profile.facts
    body = f"{IDEMPOTENCY_MARKER}first body\n"
    writer = profile.make_adapter()
    created = writer.post_comment(
        facts.write_number, body, MarkerEnvelope(marker=IDEMPOTENCY_MARKER)
    )
    after_first = len(profile.read_back(writer).list_comments(facts.write_number))
    retry = profile.read_back(writer)
    again = retry.post_comment(
        facts.write_number,
        "a different retry body",
        MarkerEnvelope(marker=IDEMPOTENCY_MARKER),
    )
    assert again.id == created.id, (
        "retrying by marker created a second comment instead of returning the existing one"
    )
    assert len(profile.read_back(writer).list_comments(facts.write_number)) == after_first, (
        "retrying by marker duplicated the comment"
    )
    stored = [
        comment
        for comment in profile.read_back(writer).list_comments(facts.write_number)
        if comment.id == created.id
    ]
    assert stored and stored[0].raw_body == body, (
        "the retry's body overwrote the original comment; the first body must win (17 §4)"
    )


def check_write_idempotency_authorship(profile: AdapterProfile) -> None:
    """A stranger's copy of our marker is not our attempt: it neither suppresses nor stands in.

    V08/Q02 G1: marker idempotency is prefix **and** author. The check writes a comment authored by
    a third party that starts with the exact attempt-scoped marker, then posts our body with the
    same marker. A correct adapter ignores the stranger's comment, POSTs ours and returns it; an
    author-blind adapter returns the stranger's comment (suppression + impersonation).
    """
    if Capability.COMMENT not in profile.capabilities:
        raise CheckSkippedError(
            "post_comment is not advertised (no comment capability); capability_gating proves the "
            "refusal and there is no lookup to make author-aware"
        )
    if not profile.marker_idempotency:
        raise CheckSkippedError(
            "marker idempotency is not part of this platform's write contract (17 §4)"
        )
    seeder = profile.seed_foreign_comment
    if seeder is None:  # AdapterProfile.__post_init__ also refuses this; belt and braces.
        raise CheckSkippedError("the profile provides no third-party comment seeder")
    facts = profile.facts
    body = f"{AUTHORSHIP_MARKER}our genuine comment\n"
    writer = profile.make_adapter()
    foreign_id = seeder(writer, facts.write_number, f"{AUTHORSHIP_MARKER}stranger copy\n")
    assert foreign_id, "the profile's seed_foreign_comment hook returned no platform id"

    created = writer.post_comment(
        facts.write_number, body, MarkerEnvelope(marker=AUTHORSHIP_MARKER)
    )
    assert created.id != foreign_id, (
        "the marker lookup returned a stranger's comment; a marker copy is not authorship (V08)"
    )
    assert created.raw_body == body, (
        "post_comment returned the stranger's body instead of the one this call posted"
    )
    comments = profile.read_back(writer).list_comments(facts.write_number)
    assert any(comment.id == foreign_id for comment in comments), (
        "the stranger's comment disappeared; a refused marker copy must not be edited or deleted"
    )
    ours = [comment for comment in comments if comment.id == created.id]
    assert len(ours) == 1, f"our post is not readable back (id {created.id!r})"
    assert "our genuine comment" in ours[0].raw_body, (
        "the comment our post created does not carry our body"
    )


#: The conformance registry: **the** list of checks (D5). Order is report order and dependency
#: order (reads before writes so the shared GitHub server is read cleanly before it mutates).
CHECKS: tuple[Check, ...] = (
    Check("capabilities", check_capabilities),
    Check("read_surface", check_read_surface),
    Check("error_normalisation", check_error_normalisation),
    Check("cursor_query_binding", check_cursor_query_binding),
    Check("pagination", check_pagination),
    Check("forks_read", check_forks_read),
    Check("raw_body_preservation", check_raw_body_preservation),
    Check("raw_body_preservation:write", check_raw_body_preservation_write),
    Check("raw_body_preservation:review", check_raw_body_preservation_review),
    Check("capability_gating", check_capability_gating),
    Check("write_honesty:post_comment", check_write_honesty_post_comment),
    Check("write_honesty:create_pull_request", check_write_honesty_create_pull_request),
    Check("write_honesty:submit_review", check_write_honesty_submit_review),
    Check("write_idempotency:post_comment", check_write_idempotency_post_comment),
    Check("write_idempotency:authorship", check_write_idempotency_authorship),
)

#: The check ids, in registry order — used for parity and ``expected_skips`` reconciliation.
CHECK_NAMES: tuple[str, ...] = tuple(check.name for check in CHECKS)

#: The check families the slice deliverable names explicitly (a regression check for the registry).
REQUIRED_CHECK_FAMILIES: tuple[str, ...] = (
    "capabilities",
    "read_surface",
    "forks_read",
    "error_normalisation",
    "cursor_query_binding",
    "pagination",
    "raw_body_preservation",
    "capability_gating",
    "write_honesty",
    "write_idempotency",
)


__all__ = [
    "AUTHORSHIP_MARKER",
    "CHECKS",
    "CHECK_NAMES",
    "GATING_MARKER",
    "HOSTILE_REVIEW_BODY",
    "IDEMPOTENCY_MARKER",
    "RAW_WRITE_MARKER",
    "REQUIRED_CHECK_FAMILIES",
    "WRITE_MARKER",
    "Check",
    "CheckRunner",
]
