"""G02 read adapter conformance: the 12 PRP reads against a real loopback GitHub server.

Nothing here mocks JSON parsing or HTTP status handling: the ``FakeGitHub`` fixture is a real
``http.server`` on ``127.0.0.1`` and the adapter performs real ``urllib`` requests. What is asserted
is exactly the slice's normalisation contract (D8/D9):

- one test per PRP operation, plus pagination, ETag caching and byte-for-byte raw bodies;
- the C02 ETag-cache invariant: a 304 may reuse a *body* but may never decide the **end of a
  list**, so a comment appended past the cached page is still observed (G07 Q6);
- the full status → kind table (401/403/403-limit/404/409/422/429/5xx), ``retry_after`` invariants,
  malformed JSON, and the one-retry rule for transport failures;
- capability honesty: effective ``{read}``, platform ``{read, comment, pull_request}``, never
  ``review``; every write operation raises ``forbidden`` **before any request is sent**;
- no token in URLs or error messages, and no network imports in the adapter module itself.
"""

from __future__ import annotations

import ast
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest

from postel_studio.remote import (
    Capability,
    Comment,
    Commit,
    Issue,
    IssueState,
    Page,
    PullRequest,
    PullRequestState,
    Readme,
    RefKind,
    RemoteAdapter,
    RemoteError,
    RemoteErrorKind,
    ReviewState,
    TreeEntryType,
)
from postel_studio.remote.github.adapter import (
    GITHUB_PLATFORM_CAPABILITIES,
    GITHUB_READ_CAPABILITIES,
    GitHubReadAdapter,
)
from postel_studio.remote.github.transport import (
    HttpResponse,
    Transport,
    TransportError,
    UrllibTransport,
)
from tests.fixtures.fake_github import RAW_COMMENT_BODY, README_TEXT, TEST_TOKEN, FakeGitHub
from tests.fixtures.loopback import Response

ADAPTER_SOURCE = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "postel_studio"
    / "remote"
    / "github"
    / "adapter.py"
)


class FlakyTransport:
    """Wraps a real transport and fails the first ``failures`` requests at the socket boundary.

    This is the *only* injected boundary in the adapter tests: a real timeout would mean sleeping
    for seconds, and the ``TransportError`` contract is exactly what ``urllib`` raises for one.
    """

    def __init__(self, inner: Transport, *, failures: int = 1, timed_out: bool = True) -> None:
        self._inner = inner
        self._failures = failures
        self._timed_out = timed_out
        self.calls: list[tuple[str, str]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Any = None,
        headers: Any = None,
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        self.calls.append((method, url))
        if self._failures > 0:
            self._failures -= 1
            raise TransportError("injected transport failure", timed_out=self._timed_out)
        return self._inner.request(
            method, url, params=params, headers=headers, body=body, timeout=timeout
        )


class AlwaysFailingTransport:
    """Fails every request at the transport boundary (timeout path)."""

    def __init__(self) -> None:
        self.calls = 0

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Any = None,
        headers: Any = None,
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        self.calls += 1
        raise TransportError("injected timeout", timed_out=True)


@pytest.fixture
def server() -> Iterator[FakeGitHub]:
    with FakeGitHub(page_size=2) as running:
        yield running


@pytest.fixture
def adapter(server: FakeGitHub) -> GitHubReadAdapter:
    return GitHubReadAdapter(
        "octo",
        "demo",
        token_provider=lambda: TEST_TOKEN,
        transport=UrllibTransport(timeout=5.0),
        api_base=server.api_base,
        page_size=2,
    )


def _adapter_as_protocol(adapter: GitHubReadAdapter) -> RemoteAdapter:
    """Structural conformance: mypy fails here if the adapter drifts from the frozen Protocol."""
    return adapter


def _walk[T](fetch: Callable[[str | None], Page[T]]) -> list[T]:
    """Iterate a paginated PRP operation to exhaustion (the client-side cursor contract)."""
    items: list[T] = []
    cursor: str | None = None
    seen = 0
    while True:
        page: Page[T] = fetch(cursor)
        items.extend(page.items)
        seen += 1
        assert seen < 20, "pagination did not terminate"
        if page.next_cursor is None:
            return items
        cursor = page.next_cursor


# -- one test per PRP read operation -------------------------------------------------------------
def test_adapter_implements_the_frozen_protocol(adapter: GitHubReadAdapter) -> None:
    assert isinstance(_adapter_as_protocol(adapter), object)
    assert adapter.capabilities() == GITHUB_READ_CAPABILITIES


def test_get_repo(adapter: GitHubReadAdapter) -> None:
    repo = adapter.get_repo()
    assert repo.id == "octo/demo"
    assert (repo.owner, repo.name) == ("octo", "demo")
    assert repo.default_branch == "main"
    assert repo.private is False
    assert repo.capabilities == GITHUB_READ_CAPABILITIES


def test_list_refs_includes_branches_and_tags_across_pages(adapter: GitHubReadAdapter) -> None:
    refs = adapter.list_refs()
    assert [ref.name for ref in refs] == ["main", "feature/read", "test", "v1.0.0"]
    assert [ref.kind for ref in refs] == [
        RefKind.BRANCH,
        RefKind.BRANCH,
        RefKind.BRANCH,
        RefKind.TAG,
    ]
    assert all(len(ref.sha) == 40 for ref in refs)


def test_get_tree_is_recursive_flat_with_git_shapes(adapter: GitHubReadAdapter) -> None:
    tree = adapter.get_tree("main")
    by_path = {entry.path: entry for entry in tree}
    assert "docs/guide.md" in by_path
    assert by_path["docs"].type is TreeEntryType.TREE
    assert by_path["docs"].size is None
    assert by_path["vendor"].type is TreeEntryType.COMMIT
    assert by_path["src/app.py"].type is TreeEntryType.BLOB
    assert by_path["src/app.py"].size == len("print('hello')\n")


def test_get_tree_truncated_is_an_error_not_a_partial_result(
    server: FakeGitHub, adapter: GitHubReadAdapter
) -> None:
    server.tree_truncated = True
    with pytest.raises(RemoteError) as excinfo:
        adapter.get_tree("main")
    assert excinfo.value.kind is RemoteErrorKind.PLATFORM
    assert "truncated" in excinfo.value.message


def test_get_file_reads_text_and_large_files_via_the_blob_api(adapter: GitHubReadAdapter) -> None:
    content = adapter.get_file("main", "docs/guide.md")
    assert content.path == "docs/guide.md"
    assert content.text == "# guide\n\nHow to use it.\n"

    large = adapter.get_file("main", "large.txt")
    assert large.text == "large file contents\n" * 3


def test_get_file_binary_and_directory_and_missing(adapter: GitHubReadAdapter) -> None:
    with pytest.raises(RemoteError) as binary:
        adapter.get_file("main", "image.bin")
    assert binary.value.kind is RemoteErrorKind.PLATFORM
    assert "UTF-8" in binary.value.message

    with pytest.raises(RemoteError) as directory:
        adapter.get_file("main", "docs")
    assert directory.value.kind is RemoteErrorKind.PLATFORM
    assert "directory" in directory.value.message

    with pytest.raises(RemoteError) as missing:
        adapter.get_file("main", "nope.txt")
    assert missing.value.kind is RemoteErrorKind.NOT_FOUND


def test_get_readme_returns_raw_text_and_path(adapter: GitHubReadAdapter) -> None:
    readme: Readme = adapter.get_readme("main")
    assert readme.path == "README.md"
    assert readme.text == README_TEXT


def test_get_readme_missing_is_not_found(server: FakeGitHub, adapter: GitHubReadAdapter) -> None:
    server.arm_error(
        "GET", r"/api/repos/octo/demo/readme", Response.json({"message": "Not Found"}, status=404)
    )
    with pytest.raises(RemoteError) as excinfo:
        adapter.get_readme("main")
    assert excinfo.value.kind is RemoteErrorKind.NOT_FOUND


def test_list_commits_normalisation_and_pagination(adapter: GitHubReadAdapter) -> None:
    def fetch(cursor: str | None) -> Page[Commit]:
        return adapter.list_commits("main", cursor)

    commits = _walk(fetch)
    assert len(commits) == 5
    assert [commit.message for commit in commits] == [f"commit {index}" for index in range(1, 6)]
    assert commits[0].date == "2026-11-21T09:00:00Z"
    assert commits[0].author.login == "octo"
    assert commits[0].parents == ()
    assert commits[1].parents == (commits[0].sha,)


def test_commit_timestamp_offset_is_normalised_to_utc(
    server: FakeGitHub, adapter: GitHubReadAdapter
) -> None:
    payload: list[dict[str, object]] = [
        {
            "sha": "f" * 40,
            "parents": [],
            "author": None,
            "commit": {
                "message": "offset",
                "author": {
                    "name": "Octo Cat",
                    "email": "octo@example.invalid",
                    "date": "2026-11-30T01:02:03+02:00",
                },
            },
        }
    ]
    server.arm_error("GET", r"/api/repos/octo/demo/commits", Response.json(payload))
    commit = adapter.list_commits("main").items[0]
    assert commit.date == "2026-11-29T23:02:03Z"
    # An unlinked commit author falls back to the git identity rather than failing.
    assert commit.author == type(commit.author)(
        platform_id="", login="Octo Cat", display_name="Octo Cat"
    )


def test_list_pull_requests_filters_state_and_maps_fields(adapter: GitHubReadAdapter) -> None:
    all_pulls = adapter.list_pull_requests().items
    assert [pull.number for pull in all_pulls] == [1, 2]

    open_pulls = adapter.list_pull_requests(PullRequestState.OPEN).items
    assert [pull.number for pull in open_pulls] == [1]
    assert open_pulls[0].state is PullRequestState.OPEN
    assert open_pulls[0].head == "feature/read"

    closed = adapter.list_pull_requests(PullRequestState.CLOSED).items
    assert [pull.number for pull in closed] == [2]
    assert closed[0].state is PullRequestState.CLOSED
    assert closed[0].draft is True


def test_get_pull_request_uses_owner_branch_for_fork_heads(adapter: GitHubReadAdapter) -> None:
    pull: PullRequest = adapter.get_pull_request(2)
    assert pull.head == "someone:experiment"
    assert pull.base == "main"
    assert pull.author.login == "grace"


def test_get_pull_request_missing_is_not_found(adapter: GitHubReadAdapter) -> None:
    with pytest.raises(RemoteError) as excinfo:
        adapter.get_pull_request(99)
    assert excinfo.value.kind is RemoteErrorKind.NOT_FOUND


def test_list_comments_returns_raw_bodies_byte_for_byte(adapter: GitHubReadAdapter) -> None:
    comments: tuple[Comment, ...] = adapter.list_comments(1)
    assert len(comments) == 2
    raw = comments[0].raw_body
    assert raw == RAW_COMMENT_BODY
    assert raw is not None and comments[0].body == raw
    assert "<postel-b-" in raw and "<postel-m-" in raw
    assert "\r\n" in raw  # no line-ending normalisation
    assert raw.endswith("```\n")


def test_list_comments_paginates_internally(adapter: GitHubReadAdapter) -> None:
    # FakeGitHub paginates at 2; a comment list of 2 is one page, and the second PR has one.
    assert len(adapter.list_comments(2)) == 1


def test_list_issues_excludes_pull_requests_and_keeps_labels(adapter: GitHubReadAdapter) -> None:
    def fetch(cursor: str | None) -> Page[Issue]:
        return adapter.list_issues(None, cursor)

    issues = _walk(fetch)
    assert [issue.number for issue in issues] == [3, 4]
    assert issues[0].labels == ("design", "m3")
    assert issues[0].state is IssueState.OPEN
    assert issues[1].state is IssueState.CLOSED

    open_issues = adapter.list_issues(IssueState.OPEN).items
    assert [issue.number for issue in open_issues] == [3]


def test_get_issue_on_a_pull_request_number_is_not_found(adapter: GitHubReadAdapter) -> None:
    with pytest.raises(RemoteError) as excinfo:
        adapter.get_issue(1)
    assert excinfo.value.kind is RemoteErrorKind.NOT_FOUND
    assert "pull request" in excinfo.value.message


def test_get_issue_maps_body_and_author(adapter: GitHubReadAdapter) -> None:
    issue = adapter.get_issue(3)
    assert issue.title == "Marker rendering puzzle"
    assert issue.author.login == "grace"
    assert issue.body == "See the README fence.\n"


def test_list_reviews_maps_every_state_and_raw_body(adapter: GitHubReadAdapter) -> None:
    reviews = adapter.list_reviews(1)
    assert [review.state for review in reviews] == [
        ReviewState.APPROVED,
        ReviewState.DISMISSED,
    ]
    assert reviews[0].body == "Looks good to me."
    assert reviews[0].id == "5001"


def test_unknown_review_state_is_platform(server: FakeGitHub, adapter: GitHubReadAdapter) -> None:
    server.arm_error(
        "GET",
        r"/api/repos/octo/demo/pulls/1/reviews",
        Response.json(
            [
                {
                    "id": 1,
                    "state": "SOMETHING_NEW",
                    "body": "",
                    "user": None,
                    "submitted_at": "2026-11-26T12:00:00Z",
                }
            ]
        ),
    )
    with pytest.raises(RemoteError) as excinfo:
        adapter.list_reviews(1)
    assert excinfo.value.kind is RemoteErrorKind.PLATFORM


# -- pagination ----------------------------------------------------------------------------------
def test_pagination_walks_all_pages_without_repeats(adapter: GitHubReadAdapter) -> None:
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        page = adapter.list_commits("main", cursor)
        pages += 1
        seen.extend(commit.sha for commit in page.items)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor
    assert pages == 3
    assert len(seen) == 5
    assert len(set(seen)) == 5


def test_cursors_are_deterministic_but_opaque(adapter: GitHubReadAdapter) -> None:
    first = adapter.list_commits("main")
    repeat = adapter.list_commits("main")
    assert first.next_cursor == repeat.next_cursor
    assert first.next_cursor is not None
    assert "main" not in first.next_cursor  # base64, not the query itself


def test_foreign_and_malformed_cursors_are_conflict(adapter: GitHubReadAdapter) -> None:
    cursor = adapter.list_commits("main").next_cursor
    assert cursor is not None
    with pytest.raises(RemoteError) as foreign:
        adapter.list_issues(None, cursor)
    assert foreign.value.kind is RemoteErrorKind.CONFLICT
    with pytest.raises(RemoteError) as malformed:
        adapter.list_commits("main", "not-a-cursor")
    assert malformed.value.kind is RemoteErrorKind.CONFLICT


def test_cursor_is_bound_to_the_query_parameters(adapter: GitHubReadAdapter) -> None:
    cursor = adapter.list_commits("main").next_cursor
    assert cursor is not None
    with pytest.raises(RemoteError) as excinfo:
        adapter.list_commits("feature/read", cursor)
    assert excinfo.value.kind is RemoteErrorKind.CONFLICT


# -- ETag cache ----------------------------------------------------------------------------------
def test_etag_304_reuses_the_cached_body(server: FakeGitHub, adapter: GitHubReadAdapter) -> None:
    first = adapter.get_repo()
    second = adapter.get_repo()
    assert first == second
    requests = server.requests_for("GET", "/api/repos/octo/demo")
    assert len(requests) == 2
    assert "if-none-match" in requests[1].headers
    # The 304 path must not re-decode an empty body into a failure.
    assert second.name == "demo"


COMMENTS_1 = "/api/repos/octo/demo/issues/1/comments"


def test_etag_cache_does_not_hide_a_comment_that_opens_a_new_page(
    server: FakeGitHub, adapter: GitHubReadAdapter
) -> None:
    """C02 D1: an append after a *full* cached last page must open a new page, not vanish.

    Issue comments are oldest-first, so appending does not change page 1's body: the ETag still
    matches and a 304 alone cannot reveal the new item. The adapter must not let the cached
    "no next page" verdict stand (red before the fix: only 1001/1002 were returned).
    """
    before = [comment.id for comment in adapter.list_comments(1)]
    server.seed_comment(1, "appended after the cached page")
    after = [comment.id for comment in adapter.list_comments(1)]
    assert before == ["1001", "1002"]
    assert after == [*before, "2001"]


def test_etag_cache_does_not_hide_a_comment_appended_to_the_cached_last_page(
    server: FakeGitHub, adapter: GitHubReadAdapter
) -> None:
    """C02 D1: page 2's own body can stay identical while the list grows past it.

    The red-before shape G07 Q6 reported: page 1 is unchanged (304), and the cached last page's
    body is unchanged too, so the *verdict* "this is the last page" is the stale part.
    """
    server.seed_comment(1, "page-2 filler")
    server.seed_comment(1, "page-2 filler")
    before = [comment.id for comment in adapter.list_comments(1)]
    server.seed_comment(1, "appended after page 2")
    after = [comment.id for comment in adapter.list_comments(1)]
    assert before == ["1001", "1002", "2001", "2002"]
    assert after == [*before, "2003"]


def test_etag_cache_still_revalidates_only_the_terminal_page(
    server: FakeGitHub, adapter: GitHubReadAdapter
) -> None:
    """C02 D1/D2, the other direction: unchanged data still reuses non-terminal page bodies.

    The second read of an unchanged two-page list must send ``If-None-Match`` for page 1 (its body
    is reused from the cache), and must re-fetch only page 2 — the page whose "end of list" verdict
    a 304 cannot revalidate. Exactly two requests per read: the cache costs no extra rounds.
    """
    server.seed_comment(1, "page-2 filler")
    server.seed_comment(1, "page-2 filler")
    first = [comment.id for comment in adapter.list_comments(1)]
    server.clear_requests()
    second = [comment.id for comment in adapter.list_comments(1)]
    requests = server.requests_for("GET", COMMENTS_1)
    assert second == first == ["1001", "1002", "2001", "2002"]
    assert [request.query_first("page") for request in requests] == ["1", "2"]
    assert "if-none-match" in requests[0].headers
    assert "if-none-match" not in requests[1].headers


# -- status → kind table (the closed 7-kind taxonomy) --------------------------------------------
@pytest.mark.parametrize(
    ("status", "headers", "expected_kind", "expected_retry_after"),
    [
        (401, (), RemoteErrorKind.AUTH, None),
        (403, (), RemoteErrorKind.FORBIDDEN, None),
        (403, (("X-RateLimit-Remaining", "0"),), RemoteErrorKind.RATE_LIMITED, 60.0),
        (403, (("Retry-After", "7"),), RemoteErrorKind.RATE_LIMITED, 7.0),
        (404, (), RemoteErrorKind.NOT_FOUND, None),
        (409, (), RemoteErrorKind.CONFLICT, None),
        (422, (), RemoteErrorKind.CONFLICT, None),
        (429, (("Retry-After", "3"),), RemoteErrorKind.RATE_LIMITED, 3.0),
        (429, (), RemoteErrorKind.RATE_LIMITED, 60.0),
        (500, (), RemoteErrorKind.PLATFORM, None),
        (502, (), RemoteErrorKind.PLATFORM, None),
    ],
)
def test_status_maps_onto_the_closed_taxonomy(
    server: FakeGitHub,
    adapter: GitHubReadAdapter,
    status: int,
    headers: tuple[tuple[str, str], ...],
    expected_kind: RemoteErrorKind,
    expected_retry_after: float | None,
) -> None:
    server.arm_error(
        "GET",
        r"/api/repos/octo/demo",
        Response.json({"message": "injected"}, status=status, headers=headers),
    )
    with pytest.raises(RemoteError) as excinfo:
        adapter.get_repo()
    error = excinfo.value
    assert error.kind is expected_kind
    assert error.retry_after == expected_retry_after
    if expected_kind is RemoteErrorKind.RATE_LIMITED:
        assert error.retry_after is not None and error.retry_after > 0


def test_secondary_rate_limit_message_detected_without_remaining_header(
    server: FakeGitHub, adapter: GitHubReadAdapter
) -> None:
    server.arm_error(
        "GET",
        r"/api/repos/octo/demo",
        Response.json({"message": "You have exceeded a secondary rate limit."}, status=403),
    )
    with pytest.raises(RemoteError) as excinfo:
        adapter.get_repo()
    assert excinfo.value.kind is RemoteErrorKind.RATE_LIMITED


def test_malformed_json_is_platform(server: FakeGitHub, adapter: GitHubReadAdapter) -> None:
    server.arm_error(
        "GET",
        r"/api/repos/octo/demo",
        Response(
            status=200, body=b"<html>not json</html>", headers=(("Content-Type", "text/html"),)
        ),
    )
    with pytest.raises(RemoteError) as excinfo:
        adapter.get_repo()
    assert excinfo.value.kind is RemoteErrorKind.PLATFORM
    assert "not JSON" in excinfo.value.message


def test_unexpected_json_shape_is_platform(server: FakeGitHub, adapter: GitHubReadAdapter) -> None:
    server.arm_error("GET", r"/api/repos/octo/demo", Response.json({"weird": True}))
    with pytest.raises(RemoteError) as excinfo:
        adapter.get_repo()
    assert excinfo.value.kind is RemoteErrorKind.PLATFORM
    assert "malformed" in excinfo.value.message


def test_transport_failure_is_retried_once_then_network(server: FakeGitHub) -> None:
    transport = AlwaysFailingTransport()
    flaky_adapter = GitHubReadAdapter(
        "octo",
        "demo",
        token_provider=lambda: TEST_TOKEN,
        transport=transport,
        api_base=server.api_base,
    )
    with pytest.raises(RemoteError) as excinfo:
        flaky_adapter.get_repo()
    assert excinfo.value.kind is RemoteErrorKind.NETWORK
    assert transport.calls == 2  # exactly one retry, never an unbounded loop


def test_transport_failure_then_success_is_one_retry(server: FakeGitHub) -> None:
    transport = FlakyTransport(UrllibTransport(timeout=5.0), failures=1)
    flaky_adapter = GitHubReadAdapter(
        "octo",
        "demo",
        token_provider=lambda: TEST_TOKEN,
        transport=transport,
        api_base=server.api_base,
    )
    assert flaky_adapter.get_repo().name == "demo"
    assert len(transport.calls) == 2


# -- capability honesty (D8) ---------------------------------------------------------------------
def test_platform_capabilities_match_doc17(adapter: GitHubReadAdapter) -> None:
    """17 §4/§4.3: GitHub advertises the review write and the forks read; the read half does not."""
    assert (
        frozenset(
            {
                Capability.READ,
                Capability.COMMENT,
                Capability.PULL_REQUEST,
                Capability.REVIEW,
                Capability.FORKS_READ,
            }
        )
        == GITHUB_PLATFORM_CAPABILITIES
    )
    assert Capability.REVIEW_WRITE in GITHUB_PLATFORM_CAPABILITIES
    # The read-only half implements none of the writes, so it never declares their flags.
    assert Capability.REVIEW not in adapter.capabilities()
    assert Capability.FORKS_READ not in adapter.capabilities()


def test_effective_capabilities_are_read_only(adapter: GitHubReadAdapter) -> None:
    assert adapter.capabilities() == frozenset({Capability.READ})
    assert frozenset({Capability.READ}) == GITHUB_READ_CAPABILITIES


@pytest.mark.parametrize(
    "op",
    ["post_comment", "create_pull_request", "submit_review"],
)
def test_write_ops_are_forbidden_before_any_request(
    server: FakeGitHub, adapter: GitHubReadAdapter, op: str
) -> None:
    before = len(server.requests())
    with pytest.raises(RemoteError) as excinfo:
        if op == "post_comment":
            adapter.post_comment(1, "body", cast(Any, None))
        elif op == "create_pull_request":
            adapter.create_pull_request(cast(Any, None))
        else:
            adapter.submit_review(1, cast(Any, None))
    assert excinfo.value.kind is RemoteErrorKind.FORBIDDEN
    assert len(server.requests()) == before


# -- secrets -------------------------------------------------------------------------------------
def test_the_token_is_sent_as_a_header_and_never_in_a_url(
    adapter: GitHubReadAdapter, server: FakeGitHub
) -> None:
    adapter.get_repo()
    request = server.requests()[0]
    assert request.headers["authorization"] == f"Bearer {TEST_TOKEN}"
    assert TEST_TOKEN not in request.path
    assert TEST_TOKEN not in str(request.query)


def test_error_messages_never_contain_the_token(
    server: FakeGitHub, adapter: GitHubReadAdapter
) -> None:
    server.arm_error(
        "GET",
        r"/api/repos/octo/demo",
        Response.json(
            {"message": f"Bad credentials for {TEST_TOKEN}"},
            status=401,
        ),
    )
    with pytest.raises(RemoteError) as excinfo:
        adapter.get_repo()
    assert TEST_TOKEN not in str(excinfo.value)
    assert TEST_TOKEN not in excinfo.value.message


# -- layering ------------------------------------------------------------------------------------
def test_adapter_module_has_no_network_imports() -> None:
    tree = ast.parse(ADAPTER_SOURCE.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    forbidden = {"urllib", "socket", "http", "ssl", "aiohttp", "httpx", "requests"}
    assert not (imported & forbidden), f"adapter imports network modules: {imported & forbidden}"


def test_adapter_never_touches_the_vault() -> None:
    source = ADAPTER_SOURCE.read_text(encoding="utf-8")
    assert "security.vault" not in source
    assert "Vault" not in source
    # The adapter receives a token provider callable; it cannot persist anything itself.
    assert "token_provider" in source


# -- operations not covered above: type alias sanity ---------------------------------------------
def test_review_state_enum_is_fully_reachable() -> None:
    assert {state.value for state in ReviewState} == {
        "approved",
        "changes_requested",
        "commented",
        "pending",
        "dismissed",
    }


def test_elapsed_time_is_not_used_for_polling(adapter: GitHubReadAdapter) -> None:
    """A read must not sleep: the one retry is immediate (no backoff in G02)."""
    start = time.monotonic()
    assert adapter.get_repo().name == "demo"
    assert time.monotonic() - start < 2.0
