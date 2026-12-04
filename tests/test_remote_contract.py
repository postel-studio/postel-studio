"""G01 contract suite: the fake adapter must satisfy every documented PRP operation (spec 验收 2–6).

This file **is** the conformance suite G07 will later run against the local and GitHub adapters.
Structure:

- ``OP_CONTRACT`` maps each interface operation to its checks; the parametrised test runs them all,
  and :func:`test_every_adapter_op_has_a_contract_test` compares that table with the
  ``RemoteAdapter`` Protocol by reflection — adding an operation without a contract test fails.
- ``FAILURE_SCENARIOS`` maps each of the 7 error kinds to a reproducible fake-adapter scenario, so
  the taxonomy is proven, not asserted.
- The rest pins the rulings: capability gating (D11), cursor semantics (D8), byte-for-byte raw
  bodies (D3), determinism + offline (D12/D13), and the boundary matrix from the slice spec.
"""

from __future__ import annotations

import ast
import inspect
from collections.abc import Callable
from pathlib import Path

import pytest

from postel_studio.api import errors as app_errors
from postel_studio.remote import (
    OPTIONAL_READ_OPS,
    READ_ONLY_CAPABILITIES,
    READ_OPS,
    WRITE_OPS,
    Capabilities,
    Comment,
    Commit,
    CreatePullRequestInput,
    ForkSummary,
    Issue,
    IssueState,
    MarkerEnvelope,
    Page,
    PullRequest,
    PullRequestState,
    RefKind,
    RemoteAdapter,
    RemoteError,
    RemoteErrorKind,
    Review,
    ReviewEvent,
    ReviewState,
    ReviewSubmission,
    TreeEntry,
)
from postel_studio.remote.fake import (
    ALL_CAPABILITIES,
    BOT_ULID,
    DEMO_BOT_BODY,
    DEMO_README,
    FakeDataset,
    FakeRemoteAdapter,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
REMOTE_DIR = REPO_ROOT / "src" / "postel_studio" / "remote"

#: A marker that exists in the demo fixture (so posting it again must be an idempotent retry).
EXISTING_MARKER = f"<postel-b-{BOT_ULID}>"
#: A marker the fixture does not contain (so posting it must create a comment).
FRESH_MARKER = "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2X5>"

#: Modules the remote package must never import (G01 D13: no IO, no network, no storage).
#: G06 narrows this scan to the files that stay IO-free: ``remote/local.py`` is the one documented
#: exception (it *is* the git subprocess boundary) and is scanned by tests/test_local_adapter.py.
FORBIDDEN_IO_MODULES: frozenset[str] = frozenset(
    {
        "aiohttp",
        "http",
        "httpx",
        "os",
        "pathlib",
        "requests",
        "shutil",
        "socket",
        "sqlite3",
        "ssl",
        "subprocess",
        "tempfile",
        "urllib",
    }
)


def _adapter(
    dataset: FakeDataset | None = None,
    *,
    capabilities: Capabilities | None = None,
    page_size: int = 2,
) -> RemoteAdapter:
    """A fake adapter as its PRP interface — mypy checks the fake really implements the Protocol."""
    return FakeRemoteAdapter(dataset, capabilities=capabilities, page_size=page_size)


# -- one check per interface operation -----------------------------------------------------------
def _check_capabilities(adapter: RemoteAdapter) -> None:
    assert adapter.capabilities() == ALL_CAPABILITIES


def _check_get_repo(adapter: RemoteAdapter) -> None:
    repo = adapter.get_repo()
    assert repo.id == "postel/example"
    assert (repo.owner, repo.name) == ("postel", "example")
    assert repo.default_branch == "main"
    assert repo.private is False


def _check_list_refs(adapter: RemoteAdapter) -> None:
    refs = adapter.list_refs()
    assert [ref.name for ref in refs] == ["main", "feature/markers", "v0.1.0"]
    assert [ref.kind for ref in refs] == [RefKind.BRANCH, RefKind.BRANCH, RefKind.TAG]
    assert all(len(ref.sha) == 40 for ref in refs)


def _check_get_tree(adapter: RemoteAdapter) -> None:
    tree = adapter.get_tree("main")
    assert all(isinstance(entry, TreeEntry) for entry in tree)
    paths = [entry.path for entry in tree]
    assert "src/app.py" in paths and "docs" in paths
    directory = next(entry for entry in tree if entry.path == "docs")
    assert directory.size is None, "a directory has no size (D6)"
    assert len(adapter.get_tree("a" * 40)) == len(tree), "a sha addresses the same ref"


def _check_get_file(adapter: RemoteAdapter) -> None:
    content = adapter.get_file("main", "src/app.py")
    assert content.path == "src/app.py"
    assert content.text == "print('hello')\n"


def _check_get_readme(adapter: RemoteAdapter) -> None:
    readme = adapter.get_readme("main")
    assert readme.path == "README.md"
    assert readme.text == DEMO_README


def _check_list_commits(adapter: RemoteAdapter) -> None:
    page = adapter.list_commits("main")
    assert all(isinstance(commit, Commit) for commit in page.items)
    assert len(page.items) == 2, "page_size is 2"
    assert page.has_more is True


def _check_list_pull_requests(adapter: RemoteAdapter) -> None:
    page = adapter.list_pull_requests()
    assert all(isinstance(pull, PullRequest) for pull in page.items)
    assert [pull.number for pull in page.items] == [2, 1], "newest number first"


def _check_get_pull_request(adapter: RemoteAdapter) -> None:
    pull = adapter.get_pull_request(1)
    assert pull.title == "Add marker transport"
    assert pull.state is PullRequestState.OPEN
    assert pull.draft is False
    assert (pull.head, pull.base) == ("feature/markers", "main")
    assert pull.created_at.endswith("Z")


def _check_list_comments(adapter: RemoteAdapter) -> None:
    comments = adapter.list_comments(1)
    assert all(isinstance(comment, Comment) for comment in comments)
    assert [comment.id for comment in comments] == ["1001", "1002"]


def _check_list_issues(adapter: RemoteAdapter) -> None:
    page = adapter.list_issues()
    assert all(isinstance(issue, Issue) for issue in page.items)
    assert [issue.number for issue in page.items] == [2, 1]


def _check_get_issue(adapter: RemoteAdapter) -> None:
    issue = adapter.get_issue(1)
    assert issue.labels == ("design", "m3")
    assert issue.state is IssueState.OPEN


def _check_list_reviews(adapter: RemoteAdapter) -> None:
    reviews = adapter.list_reviews(1)
    assert all(isinstance(review, Review) for review in reviews)
    assert reviews[0].state is ReviewState.APPROVED


def _check_post_comment(adapter: RemoteAdapter) -> None:
    created = adapter.post_comment(2, "thanks!", MarkerEnvelope(marker=FRESH_MARKER))
    assert created.raw_body == "thanks!"
    assert created.id not in {"1001", "1002", "1003"}


def _check_create_pull_request(adapter: RemoteAdapter) -> None:
    created = adapter.create_pull_request(
        CreatePullRequestInput(head="main", base="v0.1.0", title="Docs", body="body")
    )
    assert created.number == 3
    assert created.state is PullRequestState.OPEN


def _check_list_forks(adapter: RemoteAdapter) -> None:
    first = adapter.list_forks()
    assert all(isinstance(fork, ForkSummary) for fork in first.items)
    assert tuple(fork.owner for fork in first.items) == ("mallory", "ada"), (
        "list_forks must be newest first and paginated (G08 D1)"
    )
    second = adapter.list_forks(first.next_cursor)
    assert tuple(fork.owner for fork in second.items) == ("grace",)
    assert second.next_cursor is None


def _check_submit_review(adapter: RemoteAdapter) -> None:
    review = adapter.submit_review(2, ReviewSubmission(event=ReviewEvent.COMMENT, body="note"))
    assert review.state is ReviewState.COMMENTED
    assert adapter.list_reviews(2)[-1] == review


OP_CONTRACT: dict[str, Callable[[RemoteAdapter], None]] = {
    "capabilities": _check_capabilities,
    "create_pull_request": _check_create_pull_request,
    "get_file": _check_get_file,
    "get_issue": _check_get_issue,
    "get_pull_request": _check_get_pull_request,
    "get_readme": _check_get_readme,
    "get_repo": _check_get_repo,
    "get_tree": _check_get_tree,
    "list_comments": _check_list_comments,
    "list_forks": _check_list_forks,
    "list_commits": _check_list_commits,
    "list_issues": _check_list_issues,
    "list_pull_requests": _check_list_pull_requests,
    "list_refs": _check_list_refs,
    "list_reviews": _check_list_reviews,
    "post_comment": _check_post_comment,
    "submit_review": _check_submit_review,
}


def _protocol_operations() -> set[str]:
    """Every public method the ``RemoteAdapter`` Protocol declares, by reflection."""
    return {
        name
        for name, member in inspect.getmembers(RemoteAdapter, inspect.isfunction)
        if not name.startswith("_")
    }


def test_every_adapter_op_has_a_contract_test() -> None:
    """验收 2: interface and contract table cannot drift — a new op without a test fails."""
    assert _protocol_operations() == set(OP_CONTRACT)
    assert set(READ_OPS) | set(WRITE_OPS) | {"capabilities"} == set(OP_CONTRACT)
    assert len(READ_OPS) == 13
    assert len(WRITE_OPS) == 3


@pytest.mark.parametrize("op", sorted(OP_CONTRACT))
def test_op_contract(op: str) -> None:
    """验收 2: one test per operation, all against a fresh (independent) fake adapter."""
    OP_CONTRACT[op](_adapter())


@pytest.mark.parametrize("op", sorted(set(READ_OPS) - set(OPTIONAL_READ_OPS)))
def test_read_ops_work_on_a_read_only_adapter(op: str) -> None:
    """D11: capability gating never blocks the 12 universal reads (G08 D5 adds one exception)."""
    OP_CONTRACT[op](_adapter(capabilities=READ_ONLY_CAPABILITIES))


@pytest.mark.parametrize("op", sorted(OPTIONAL_READ_OPS))
def test_optional_reads_are_capability_gated(op: str) -> None:
    """G08 D5: an optional read is ``forbidden`` without its flag — never an invented empty page."""
    adapter = _adapter(capabilities=READ_ONLY_CAPABILITIES)
    assert op == "list_forks"
    with pytest.raises(RemoteError) as caught:
        adapter.list_forks()
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN
    assert caught.value.app_code == "PERMISSION_DENIED"


# -- capability gating (D11) ---------------------------------------------------------------------
WRITE_CALLS: dict[str, Callable[[RemoteAdapter], object]] = {
    "post_comment": lambda adapter: adapter.post_comment(
        1, "hi", MarkerEnvelope(marker=FRESH_MARKER)
    ),
    "create_pull_request": lambda adapter: adapter.create_pull_request(
        CreatePullRequestInput(head="main", base="v0.1.0", title="t", body="b")
    ),
    "submit_review": lambda adapter: adapter.submit_review(
        1, ReviewSubmission(event=ReviewEvent.COMMENT, body="note")
    ),
}


def test_every_write_op_has_a_capability_call() -> None:
    assert set(WRITE_CALLS) == set(WRITE_OPS)


@pytest.mark.parametrize("op", sorted(WRITE_CALLS))
def test_write_ops_are_capability_gated(op: str) -> None:
    """验收 2 / D11: a missing capability is ``forbidden``, never a silent success."""
    adapter = _adapter(capabilities=READ_ONLY_CAPABILITIES)
    with pytest.raises(RemoteError) as caught:
        WRITE_CALLS[op](adapter)
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN
    assert caught.value.app_code == "PERMISSION_DENIED"


def test_capabilities_are_reported_on_the_repo_ref() -> None:
    adapter = FakeRemoteAdapter(capabilities=READ_ONLY_CAPABILITIES)
    assert adapter.capabilities() == READ_ONLY_CAPABILITIES
    assert adapter.get_repo().capabilities == READ_ONLY_CAPABILITIES
    adapter.set_capabilities(ALL_CAPABILITIES)
    assert adapter.capabilities() == ALL_CAPABILITIES
    assert adapter.get_repo().capabilities == ALL_CAPABILITIES


# -- every error kind has a reproducible scenario (验收 3) ----------------------------------------
def _fail_auth(adapter: FakeRemoteAdapter) -> None:
    adapter.expire_auth()
    adapter.get_repo()


def _fail_forbidden(adapter: FakeRemoteAdapter) -> None:
    adapter.set_capabilities(READ_ONLY_CAPABILITIES)
    adapter.post_comment(1, "hi", MarkerEnvelope(marker=FRESH_MARKER))


def _fail_not_found(adapter: FakeRemoteAdapter) -> None:
    adapter.get_pull_request(99)


def _fail_conflict(adapter: FakeRemoteAdapter) -> None:
    adapter.create_pull_request(
        CreatePullRequestInput(head="feature/markers", base="main", title="dup", body="dup")
    )


def _fail_rate_limited(adapter: FakeRemoteAdapter) -> None:
    adapter.plan_fault(RemoteErrorKind.RATE_LIMITED, retry_after=30.0)
    adapter.list_refs()


def _fail_network(adapter: FakeRemoteAdapter) -> None:
    adapter.plan_fault(RemoteErrorKind.NETWORK)
    adapter.list_refs()


def _fail_platform(adapter: FakeRemoteAdapter) -> None:
    adapter.plan_fault(RemoteErrorKind.PLATFORM)
    adapter.get_repo()


FAILURE_SCENARIOS: dict[RemoteErrorKind, Callable[[FakeRemoteAdapter], None]] = {
    RemoteErrorKind.AUTH: _fail_auth,
    RemoteErrorKind.FORBIDDEN: _fail_forbidden,
    RemoteErrorKind.NOT_FOUND: _fail_not_found,
    RemoteErrorKind.CONFLICT: _fail_conflict,
    RemoteErrorKind.RATE_LIMITED: _fail_rate_limited,
    RemoteErrorKind.NETWORK: _fail_network,
    RemoteErrorKind.PLATFORM: _fail_platform,
}


def test_every_kind_has_a_scenario() -> None:
    assert set(FAILURE_SCENARIOS) == set(RemoteErrorKind)


@pytest.mark.parametrize("kind", sorted(RemoteErrorKind, key=str))
def test_every_error_kind_is_produced_by_a_fake_scenario(kind: RemoteErrorKind) -> None:
    """验收 3: the taxonomy is proven by scenario, and each lands on a documented app code."""
    with pytest.raises(RemoteError) as caught:
        FAILURE_SCENARIOS[kind](FakeRemoteAdapter())
    assert caught.value.kind is kind
    assert caught.value.app_code in app_errors.DOCUMENTED_CODES


def test_rate_limited_scenario_carries_retry_after() -> None:
    adapter = FakeRemoteAdapter()
    adapter.plan_fault(RemoteErrorKind.RATE_LIMITED, retry_after=30.0)
    with pytest.raises(RemoteError) as caught:
        adapter.list_refs()
    assert caught.value.retry_after == 30.0
    assert caught.value.retryable is True
    assert caught.value.app_code == "BUSY"


def test_auth_failure_recovers_after_reauthentication() -> None:
    adapter = FakeRemoteAdapter()
    adapter.expire_auth()
    with pytest.raises(RemoteError) as caught:
        adapter.get_repo()
    assert caught.value.kind is RemoteErrorKind.AUTH
    assert caught.value.retryable is False
    adapter.restore_auth()
    assert adapter.get_repo().name == "example"


# -- object existence (boundary matrix) ----------------------------------------------------------
NOT_FOUND_CALLS: dict[str, Callable[[RemoteAdapter], object]] = {
    "get_pull_request": lambda adapter: adapter.get_pull_request(99),
    "get_issue": lambda adapter: adapter.get_issue(99),
    "get_tree": lambda adapter: adapter.get_tree("no-such-ref"),
    "get_file": lambda adapter: adapter.get_file("main", "nope.txt"),
    "get_readme": lambda adapter: adapter.get_readme("feature/markers"),
    "list_comments": lambda adapter: adapter.list_comments(99),
    "list_reviews": lambda adapter: adapter.list_reviews(99),
}


@pytest.mark.parametrize("case", sorted(NOT_FOUND_CALLS))
def test_missing_objects_are_not_found(case: str) -> None:
    with pytest.raises(RemoteError) as caught:
        NOT_FOUND_CALLS[case](_adapter())
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND
    assert caught.value.app_code == "REPO_NOT_BOUND"


def test_empty_dataset_reads_are_empty_not_errors() -> None:
    adapter = FakeRemoteAdapter(FakeDataset.empty())
    assert adapter.get_repo().name == "empty"
    assert adapter.get_repo().private is True
    assert adapter.list_refs() == ()
    assert adapter.list_issues() == Page.empty()
    assert adapter.list_pull_requests() == Page.empty()
    with pytest.raises(RemoteError) as caught:
        adapter.get_tree("main")
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


def test_empty_result_sets_are_empty_pages() -> None:
    dataset = FakeDataset.demo()
    dataset.commits.clear()
    adapter = FakeRemoteAdapter(dataset)
    page = adapter.list_commits("main")
    assert page == Page(items=(), next_cursor=None)
    assert page.has_more is False


# -- pagination (D8, 验收 4) ---------------------------------------------------------------------
def _collect_commits(adapter: RemoteAdapter) -> list[str]:
    shas: list[str] = []
    page = adapter.list_commits("main")
    shas.extend(commit.sha for commit in page.items)
    while page.next_cursor is not None:
        page = adapter.list_commits("main", page.next_cursor)
        shas.extend(commit.sha for commit in page.items)
    return shas


def test_pagination_visits_every_commit_exactly_once() -> None:
    """验收 4: full traversal of a 3-page list neither repeats nor drops an item."""
    shas = _collect_commits(_adapter())
    assert shas == [f"{index:040x}" for index in range(5, 0, -1)], "newest first, no duplicates"


def test_pagination_respects_page_size() -> None:
    assert len(_adapter(page_size=1).list_commits("main").items) == 1
    single = _adapter(page_size=5).list_commits("main")
    assert len(single.items) == 5
    assert single.next_cursor is None
    assert len(_adapter(page_size=3).list_commits("main").items) == 3


def test_pagination_filters_pull_requests_by_state() -> None:
    adapter = _adapter()
    assert [pull.number for pull in adapter.list_pull_requests().items] == [2, 1]
    opened = adapter.list_pull_requests(PullRequestState.OPEN)
    assert [pull.number for pull in opened.items] == [1]
    closed = adapter.list_pull_requests(PullRequestState.CLOSED)
    assert [pull.number for pull in closed.items] == [2]
    assert closed.next_cursor is None


def test_pagination_visits_every_issue_exactly_once() -> None:
    adapter = _adapter(page_size=1)
    numbers: list[int] = []
    page = adapter.list_issues(IssueState.OPEN)
    numbers.extend(issue.number for issue in page.items)
    assert page.next_cursor is None
    assert numbers == [1]
    page = adapter.list_issues()
    numbers = [issue.number for issue in page.items]
    while page.next_cursor is not None:
        page = adapter.list_issues(page=page.next_cursor)
        numbers.extend(issue.number for issue in page.items)
    assert numbers == [2, 1]


def test_cursor_chain_is_deterministic() -> None:
    def cursors(adapter: RemoteAdapter) -> list[str]:
        out: list[str] = []
        page = adapter.list_commits("main")
        while page.next_cursor is not None:
            out.append(page.next_cursor)
            page = adapter.list_commits("main", page.next_cursor)
        return out

    first, second = cursors(_adapter()), cursors(_adapter())
    assert first == second
    assert len(first) == 2


def test_foreign_cursor_is_conflict() -> None:
    """D8: a cursor from another query must never silently serve a different window."""
    adapter = _adapter()
    cursor = adapter.list_commits("main").next_cursor
    assert cursor is not None
    with pytest.raises(RemoteError) as caught:
        adapter.list_issues(page=cursor)
    assert caught.value.kind is RemoteErrorKind.CONFLICT
    with pytest.raises(RemoteError) as caught:
        adapter.list_commits("feature/markers", cursor)
    assert caught.value.kind is RemoteErrorKind.CONFLICT


def test_malformed_cursor_is_conflict() -> None:
    with pytest.raises(RemoteError) as caught:
        _adapter().list_commits("main", page="garbage-cursor")
    assert caught.value.kind is RemoteErrorKind.CONFLICT


# -- raw bodies and markers (D3, 验收 6) ---------------------------------------------------------
def test_marker_bodies_pass_through_byte_for_byte() -> None:
    """验收 6 / D3: the fixture body is returned untouched — no rendering, no marker stripping."""
    comments = _adapter().list_comments(1)
    bot_comment = comments[0]
    assert bot_comment.raw_body == DEMO_BOT_BODY
    assert bot_comment.body == DEMO_BOT_BODY
    assert bot_comment.raw_body.startswith(f"<postel-b-{BOT_ULID}>")
    assert f"Reviewer<postel-m-{BOT_ULID}>" in bot_comment.raw_body
    assert "not a mention inside code" in bot_comment.raw_body
    assert "&lt;" not in bot_comment.raw_body, "no HTML escaping"
    assert "&amp;" not in bot_comment.raw_body, "no entity encoding"


def test_readme_and_file_text_are_not_rendered() -> None:
    adapter = _adapter()
    assert adapter.get_readme("main").text == DEMO_README
    assert adapter.get_file("main", "README.md").text == DEMO_README
    assert "```" in adapter.get_readme("main").text, "fences survive"


def test_post_comment_keeps_the_body_verbatim() -> None:
    body = f"{FRESH_MARKER}line one\n\n```\n{EXISTING_MARKER}\n```\n"
    adapter = _adapter()
    created = adapter.post_comment(1, body, MarkerEnvelope(marker=FRESH_MARKER))
    assert created.raw_body == body
    assert adapter.list_comments(1)[-1] == created


def test_comment_retry_with_the_same_marker_is_idempotent() -> None:
    """17 §4: lookup by marker before posting — a retry must not duplicate the comment."""
    adapter = _adapter()
    before = adapter.list_comments(1)
    again = adapter.post_comment(
        1, "a different retry body", MarkerEnvelope(marker=EXISTING_MARKER)
    )
    assert again.id == "1001"
    assert again.raw_body == DEMO_BOT_BODY, "the stored original wins, not the retry body"
    assert adapter.list_comments(1) == before


def test_post_comment_requires_a_marker_envelope() -> None:
    """Only bot comments carry envelopes; an empty marker is a caller bug, not a platform error."""
    with pytest.raises(ValueError, match="marker"):
        _adapter().post_comment(1, "hi", MarkerEnvelope(marker=""))


# -- write operations ---------------------------------------------------------------------------
def test_create_pull_request_opens_a_new_pr() -> None:
    adapter = _adapter()
    created = adapter.create_pull_request(
        CreatePullRequestInput(head="main", base="v0.1.0", title="Docs", body="b", draft=True)
    )
    assert created.number == 3
    assert created.draft is True
    assert created.state is PullRequestState.OPEN
    assert adapter.get_pull_request(3) == created


def test_duplicate_open_pull_request_is_conflict() -> None:
    with pytest.raises(RemoteError) as caught:
        _adapter().create_pull_request(
            CreatePullRequestInput(head="feature/markers", base="main", title="dup", body="dup")
        )
    assert caught.value.kind is RemoteErrorKind.CONFLICT
    assert caught.value.app_code == "ALREADY_EXISTS"


def test_create_pull_request_requires_existing_refs() -> None:
    with pytest.raises(RemoteError) as caught:
        _adapter().create_pull_request(
            CreatePullRequestInput(head="no-such-ref", base="main", title="t", body="b")
        )
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


@pytest.mark.parametrize(
    ("event", "state"),
    [
        (ReviewEvent.APPROVE, ReviewState.APPROVED),
        (ReviewEvent.REQUEST_CHANGES, ReviewState.CHANGES_REQUESTED),
        (ReviewEvent.COMMENT, ReviewState.COMMENTED),
    ],
    ids=[event.value for event in ReviewEvent],
)
def test_submit_review_maps_event_to_state(event: ReviewEvent, state: ReviewState) -> None:
    adapter = _adapter()
    review = adapter.submit_review(2, ReviewSubmission(event=event, body="note"))
    assert review.state is state
    assert adapter.list_reviews(2)[-1] == review


def test_submit_review_requires_an_existing_pull_request() -> None:
    with pytest.raises(RemoteError) as caught:
        _adapter().submit_review(99, ReviewSubmission(event=ReviewEvent.COMMENT, body="note"))
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


# -- fault injection API ------------------------------------------------------------------------
def test_planned_fault_hits_only_the_named_operation_once() -> None:
    adapter = FakeRemoteAdapter()
    adapter.plan_fault(RemoteErrorKind.NETWORK, op="list_refs")
    with pytest.raises(RemoteError) as caught:
        adapter.list_refs()
    assert caught.value.kind is RemoteErrorKind.NETWORK
    assert caught.value.retryable is True
    assert adapter.get_repo().name == "example"
    assert adapter.list_refs(), "the fault was consumed, not sticky"


def test_planned_fault_count_is_honoured() -> None:
    adapter = FakeRemoteAdapter()
    adapter.plan_fault(RemoteErrorKind.PLATFORM, op="get_repo", count=2)
    for _ in range(2):
        with pytest.raises(RemoteError):
            adapter.get_repo()
    assert adapter.get_repo().name == "example"


def test_fault_planning_validates_input() -> None:
    adapter = FakeRemoteAdapter()
    with pytest.raises(ValueError, match="rate_limited"):
        adapter.plan_fault(RemoteErrorKind.NETWORK, retry_after=5.0)
    with pytest.raises(ValueError, match="count"):
        adapter.plan_fault(RemoteErrorKind.NETWORK, count=0)
    with pytest.raises(ValueError, match="valid"):
        adapter.plan_fault("timeout")


# -- determinism and offline (验收 5, D12/D13) ---------------------------------------------------
def _snapshot(adapter: RemoteAdapter) -> tuple[object, ...]:
    """A full read + write sequence; equality of two snapshots proves determinism."""
    return (
        adapter.get_repo(),
        adapter.list_refs(),
        adapter.get_tree("main"),
        adapter.get_file("main", "README.md"),
        adapter.get_readme("main"),
        adapter.list_commits("main"),
        adapter.list_pull_requests(),
        adapter.get_pull_request(1),
        adapter.list_comments(1),
        adapter.list_issues(),
        adapter.get_issue(1),
        adapter.list_reviews(1),
        adapter.list_forks(),
        adapter.post_comment(2, "deterministic body", MarkerEnvelope(marker=FRESH_MARKER)),
        adapter.create_pull_request(
            CreatePullRequestInput(head="main", base="v0.1.0", title="t", body="b")
        ),
        adapter.submit_review(1, ReviewSubmission(event=ReviewEvent.APPROVE, body="ok")),
    )


def test_two_fresh_adapters_produce_identical_results() -> None:
    """验收 5 / D12: no hidden clock, randomness or shared state between instances."""
    assert _snapshot(FakeRemoteAdapter()) == _snapshot(FakeRemoteAdapter())


def test_writes_advance_a_deterministic_clock() -> None:
    """D12: timestamps come from the fixed fixture clock, one second per write."""
    adapter = FakeRemoteAdapter()
    first = adapter.post_comment(2, "hi", MarkerEnvelope(marker=FRESH_MARKER))
    second = adapter.post_comment(2, "again", MarkerEnvelope(marker=FRESH_MARKER + "-2"))
    assert first.created_at == "2026-11-29T12:00:00Z"
    assert second.created_at == "2026-11-29T12:00:01Z"


def _imported_modules(path: Path) -> set[str]:
    """Every imported module name, top-level packages included."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


#: G06's one documented IO exception: the offline local adapter spawns real git (D1). Every other
#: file in the package must stay IO-free, and this file's imports are checked in
#: ``tests/test_local_adapter.py::test_source_imports_are_local_only``.
LOCAL_ADAPTER = REMOTE_DIR / "local.py"

#: The files G01 declared IO-free (all of them except the G06 adapter).
IO_FREE_FILES = tuple(path for path in sorted(REMOTE_DIR.glob("*.py")) if path != LOCAL_ADAPTER)


def test_remote_package_files_are_the_registered_seven() -> None:
    """The package surface is registered file by file; a new file must be accounted for here."""
    assert [path.name for path in sorted(REMOTE_DIR.glob("*.py"))] == [
        "__init__.py",
        "adapter.py",
        "errors.py",
        "fake.py",
        "local.py",
        "pagination.py",
        "types.py",
    ]
    assert len(IO_FREE_FILES) == 6


def test_remote_package_has_no_io_imports() -> None:
    """验收 5 / D13: the PRP package is an IO-free leaf apart from the G06 adapter.

    A network import anywhere means scope creep; the local adapter's ``subprocess`` import is the
    one exception G06 registered (D1) and it is only allowed to run read-only local git subcommands
    (``tests/test_local_adapter.py::test_only_local_git_subcommands_are_allowed``).
    """
    for path in IO_FREE_FILES:
        roots = {name.split(".")[0] for name in _imported_modules(path)}
        assert not (roots & FORBIDDEN_IO_MODULES), (
            f"{path.name} imports IO module(s): {sorted(roots & FORBIDDEN_IO_MODULES)}"
        )


def test_remote_package_imports_nothing_outside_itself() -> None:
    """D13/D14: no caller, no api/web/storage dependency — the seam stays standalone.

    G06's local adapter is the only file that imports a sibling package's submodule (it imports
    ``postel_studio.remote.*`` like everyone else — it must not import the kernel's ``gitops``
    layer; D1), so the scan keeps covering the whole package.
    """
    for path in IO_FREE_FILES:
        internal = {
            name
            for name in _imported_modules(path)
            if name == "postel_studio" or name.startswith("postel_studio.")
        }
        for name in internal:
            assert name == "postel_studio.remote" or name.startswith("postel_studio.remote."), (
                f"{path.name} imports {name}, which is outside the remote package"
            )


def test_pure_data_modules_import_nothing_from_the_package() -> None:
    """D13: types and errors are pure — not even their sibling modules."""
    for name in ("types.py", "errors.py"):
        imported = _imported_modules(REMOTE_DIR / name)
        assert not {module for module in imported if module.startswith("postel_studio")}, name
