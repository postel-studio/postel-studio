"""G08 acceptance: the two new adapter operations, over real HTTP and over the two local shapes.

The conformance suite (``tests/conformance/``) proves the *contract* for every adapter; this file
proves the things the shared checks cannot express:

- the **wire shape** of both GitHub calls — exact method, path, query and JSON body (the conformance
  runner reads PRP, never the request);
- the **event mapping** and the error mapping of the review POST (422/404/401/429/no-reply);
- the **hostile body** does not get escaped, trimmed or normalised on its way to the socket;
- the **local adapter's refusal is structurally cheap**: no git subprocess starts, no fake list;
- the **capability names** answer "can this adapter do it" without probing, and ``REVIEW_WRITE`` is
  the same bit as the frozen ``review``.

Evidence-producing slice spec: ``docs/design/issues/G08-adapter-surface.md``.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from postel_studio.remote import (
    READ_ONLY_CAPABILITIES,
    Capability,
    ForkSummary,
    LocalGitAdapter,
    Page,
    RemoteError,
    RemoteErrorKind,
    Review,
    ReviewEvent,
    ReviewState,
    ReviewSubmission,
)
from postel_studio.remote import local as local_mod
from postel_studio.remote.fake import ALL_CAPABILITIES, FakeRemoteAdapter
from postel_studio.remote.github.adapter import (
    GITHUB_PLATFORM_CAPABILITIES,
    GitHubAdapter,
    GitHubReadAdapter,
)
from postel_studio.remote.github.retry import RetryPolicy
from postel_studio.remote.github.transport import (
    HttpResponse,
    Transport,
    TransportError,
    UrllibTransport,
)
from tests.fixtures.fake_github import BOT_ULID, TEST_TOKEN, FakeGitHub
from tests.fixtures.loopback import Response
from tests.test_conformance import _report_text  # noqa: F401  (kept for failure-message parity)
from tests.test_local_adapter import _init as init_repo

#: The two route patterns this slice writes to (``fullmatch`` against the fake server's paths).
FORKS_PATH = "/api/repos/octo/demo/forks"
REVIEWS_PATH = "/api/repos/octo/demo/pulls/1/reviews"
REVIEWS_PATTERN = r"/api/repos/octo/demo/pulls/\d+/reviews"

#: A hostile review body: markers, a `javascript:` link, an HTML-looking tag, CRLF, a fenced block
#: and 4k+ characters of prose. Every byte must survive (G08 D6).
HOSTILE = (
    f"<postel-b-{BOT_ULID}>request changes, see below\r\n"
    "javascript:alert('this is text, not a link target')\n"
    "<script>alert('markers stay raw')</script>\n"
    "\n"
    "```text\n"
    f"fenced marker sample: <postel-m-{BOT_ULID}>\n"
    "```\n"
    + ("a long sentence a reviewer typed, repeated to prove nothing truncates. " * 60)
    + "\n"
)


class Recorder:
    """Collects the durations the adapter asks to sleep — no test sleeps for real."""

    def __init__(self) -> None:
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)


class FailingPostTransport:
    """Fails every POST **before** any reply: the ambiguous "did it land?" case."""

    def __init__(self, inner: Transport) -> None:
        self._inner = inner
        self.posts = 0

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str | int | None] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        if method == "POST":
            self.posts += 1
            raise TransportError("the connection was refused", timed_out=False)
        return self._inner.request(
            method, url, params=params, headers=headers, body=body, timeout=timeout
        )


@pytest.fixture
def server() -> Iterator[FakeGitHub]:
    with FakeGitHub(page_size=2) as running:
        yield running


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


def _adapter(
    server: FakeGitHub,
    recorder: Recorder,
    *,
    transport: Transport | None = None,
    capabilities: frozenset[Capability] | None = None,
) -> GitHubAdapter:
    """The production adapter over real loopback HTTP, with retries made deterministic."""
    return GitHubAdapter(
        "octo",
        "demo",
        token_provider=lambda: TEST_TOKEN,
        transport=transport or UrllibTransport(timeout=5.0),
        api_base=server.api_base,
        page_size=2,
        capabilities=capabilities,
        retry_policy=RetryPolicy(jitter=0.0),
        sleep=recorder.sleep,
        rand=lambda: 0.0,
        expected_author="octo",
    )


def _local_repo(root: Path) -> Path:
    """A real (empty) git repository: enough for the local adapter to construct."""
    path = init_repo(root / "repo")
    (path / "README.md").write_text("# proj\n", encoding="utf-8")
    return path


# -- capabilities: the name the page asks, without probing ---------------------------------------
def test_review_write_is_the_same_bit_as_the_frozen_review_capability() -> None:
    """G08 D4: one flag, two names — a page and an adapter cannot check different switches."""
    alias: Capability = Capability.REVIEW_WRITE
    assert Capability.REVIEW is alias, "the alias must resolve to the frozen member itself"
    assert Capability.REVIEW_WRITE.value == "review"
    assert Capability.FORKS_READ.value == "forks_read"
    assert len(set(Capability)) == 5, "one bit per capability — aliases do not add a member"


def test_github_declares_both_and_the_local_adapter_declares_neither(
    server: FakeGitHub, recorder: Recorder, tmp_path: Path
) -> None:
    """The honest answer the pages read from ``RepoRef.capabilities`` (17 §1, G08 D4/D5)."""
    platform = _adapter(server, recorder)
    assert Capability.REVIEW_WRITE in platform.capabilities()
    assert Capability.FORKS_READ in platform.capabilities()
    assert platform.get_repo().capabilities == platform.capabilities()

    local = LocalGitAdapter(_local_repo(tmp_path))
    assert Capability.REVIEW_WRITE not in local.capabilities()
    assert Capability.FORKS_READ not in local.capabilities()
    assert local.get_repo().capabilities == READ_ONLY_CAPABILITIES

    # The read-only GitHub half is still honest about what it does not implement.
    read_only = GitHubReadAdapter(
        "octo", "demo", token_provider=lambda: TEST_TOKEN, transport=UrllibTransport(timeout=5.0)
    )
    assert read_only.capabilities() == frozenset({Capability.READ})
    assert GITHUB_PLATFORM_CAPABILITIES - read_only.capabilities() == {
        Capability.COMMENT,
        Capability.PULL_REQUEST,
        Capability.REVIEW_WRITE,
        Capability.FORKS_READ,
    }


# -- list_forks: the wire shape ----------------------------------------------------------------
def test_list_forks_hits_the_documented_endpoint_and_maps_the_prp_shape(
    server: FakeGitHub, recorder: Recorder
) -> None:
    """``GET /repos/{o}/{r}/forks``, newest first, reduced to ``ForkSummary`` (G08 D1/D2)."""
    page = _adapter(server, recorder).list_forks()
    assert isinstance(page, Page)
    assert [type(item) for item in page.items] == [ForkSummary, ForkSummary]
    first = page.items[0]
    assert (first.id, first.owner, first.name) == ("7001", "mallory", "demo")
    assert first.url == "https://github.invalid/mallory/demo"
    assert first.created_at == "2026-11-28T15:00:00Z"

    (request,) = server.requests_for("GET", FORKS_PATH)
    assert request.query_first("per_page") == "2"
    assert request.query_first("page") == "1"
    assert request.query_first("sort") == "newest"


def test_list_forks_paginates_when_the_page_fills(server: FakeGitHub, recorder: Recorder) -> None:
    """A full page yields a cursor; the last page is short and ends the walk (G08 D1)."""
    adapter = _adapter(server, recorder)
    first = adapter.list_forks()
    assert len(first.items) == 2
    assert first.next_cursor is not None

    second = adapter.list_forks(first.next_cursor)
    assert [fork.owner for fork in second.items] == ["grace"]
    assert second.next_cursor is None
    assert server.requests_for("GET", FORKS_PATH)[-1].query_first("page") == "2"


def test_a_foreign_cursor_is_conflict_on_list_forks(server: FakeGitHub, recorder: Recorder) -> None:
    """The cursor is bound to its query, like every other paginated read (G01 D8)."""
    adapter = _adapter(server, recorder)
    commits = adapter.list_commits("main")
    assert commits.next_cursor is not None
    with pytest.raises(RemoteError) as caught:
        adapter.list_forks(commits.next_cursor)
    assert caught.value.kind is RemoteErrorKind.CONFLICT


def test_list_forks_error_mapping_reuses_the_closed_taxonomy(
    server: FakeGitHub, recorder: Recorder
) -> None:
    """A malformed fork payload is ``platform``, not a partially-filled object (G08 D7)."""
    server.arm_error(
        "GET",
        r"/api/repos/octo/demo/forks",
        Response.json([{"id": 1, "name": "demo"}]),  # no owner, no html_url, no created_at
    )
    with pytest.raises(RemoteError) as caught:
        _adapter(server, recorder).list_forks()
    assert caught.value.kind is RemoteErrorKind.PLATFORM

    server.arm_error(
        "GET", r"/api/repos/octo/demo/forks", Response.json({"message": "Not Found"}, status=404)
    )
    with pytest.raises(RemoteError) as caught:
        _adapter(server, recorder).list_forks()
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND


# -- submit_review: the wire shape and the body discipline ------------------------------------
@pytest.mark.parametrize(
    ("event", "wire_event", "state"),
    [
        (ReviewEvent.APPROVE, "APPROVE", ReviewState.APPROVED),
        (ReviewEvent.REQUEST_CHANGES, "REQUEST_CHANGES", ReviewState.CHANGES_REQUESTED),
        (ReviewEvent.COMMENT, "COMMENT", ReviewState.COMMENTED),
    ],
    ids=[event.value for event in ReviewEvent],
)
def test_submit_review_maps_the_event_and_returns_a_normalised_review(
    server: FakeGitHub,
    recorder: Recorder,
    event: ReviewEvent,
    wire_event: str,
    state: ReviewState,
) -> None:
    """``POST /repos/{o}/{r}/pulls/{n}/reviews`` with GitHub's event literals (17 §4.3)."""
    review = _adapter(server, recorder).submit_review(
        1, ReviewSubmission(event=event, body=f"{event.value} note")
    )
    assert isinstance(review, Review)
    assert review.state is state
    assert review.body == f"{event.value} note"
    assert review.author.login == "octo"
    assert review.submitted_at == "2026-11-30T00:00:00Z"

    (request,) = server.requests_for("POST", REVIEWS_PATH)
    payload = request.json_body()
    assert payload == {"event": wire_event, "body": f"{event.value} note"}


def test_submit_review_sends_a_hostile_body_byte_for_byte(
    server: FakeGitHub, recorder: Recorder
) -> None:
    """G08 D6: markers, `javascript:`, CRLF and 4k of prose reach the wire unescaped and intact."""
    adapter = _adapter(server, recorder)
    created = adapter.submit_review(
        1, ReviewSubmission(event=ReviewEvent.REQUEST_CHANGES, body=HOSTILE)
    )
    (request,) = server.requests_for("POST", REVIEWS_PATH)
    wire = request.json_body()["body"]
    assert isinstance(wire, str)
    assert wire == HOSTILE
    assert wire.encode("utf-8") == HOSTILE.encode("utf-8")
    # The three shapes a normaliser would damage are still there.
    assert "\r\n" in wire
    assert "```text" in wire
    assert f"<postel-m-{BOT_ULID}>" in wire
    assert "javascript:alert(" in wire
    assert "&lt;" not in wire and "&amp;" not in wire
    assert created.body == HOSTILE

    stored = adapter.list_reviews(1)
    assert any(review.id == created.id and review.body == HOSTILE for review in stored), (
        "the review body does not round-trip through list_reviews"
    )


def test_submit_review_error_mapping(server: FakeGitHub, recorder: Recorder) -> None:
    """404 → not_found, 401 → auth, 422 → conflict; each reuses the shared table (G08 D7)."""
    with pytest.raises(RemoteError) as caught:
        _adapter(server, recorder).submit_review(
            99, ReviewSubmission(event=ReviewEvent.APPROVE, body="lgtm")
        )
    assert caught.value.kind is RemoteErrorKind.NOT_FOUND

    server.arm_error("POST", REVIEWS_PATTERN, Response.json({"message": "Bad"}, status=401))
    with pytest.raises(RemoteError) as caught:
        _adapter(server, recorder).submit_review(
            1, ReviewSubmission(event=ReviewEvent.APPROVE, body="lgtm")
        )
    assert caught.value.kind is RemoteErrorKind.AUTH

    server.arm_error(
        "POST", REVIEWS_PATTERN, Response.json({"message": "Validation Failed"}, status=422)
    )
    with pytest.raises(RemoteError) as caught:
        _adapter(server, recorder).submit_review(
            1, ReviewSubmission(event=ReviewEvent.APPROVE, body="lgtm")
        )
    assert caught.value.kind is RemoteErrorKind.CONFLICT


def test_a_rate_limited_review_is_waited_out_because_nothing_landed(
    server: FakeGitHub, recorder: Recorder
) -> None:
    """429 proves the review was *not* created, so the bounded retry is safe (G08 D7)."""
    server.arm_error(
        "POST",
        REVIEWS_PATTERN,
        Response.json({"message": "slow down"}, status=429, headers=(("Retry-After", "2"),)),
    )
    before = len(server.reviews[1])
    review = _adapter(server, recorder).submit_review(
        1, ReviewSubmission(event=ReviewEvent.APPROVE, body="lgtm")
    )
    assert review.state is ReviewState.APPROVED
    assert recorder.sleeps and recorder.sleeps[0] > 0
    # Two POSTs on the wire (the rate-limited one and the retry) but exactly one review created:
    # the 429 proves the first attempt left no state behind.
    assert len(server.requests_for("POST", REVIEWS_PATH)) == 2
    assert len(server.reviews[1]) == before + 1


def test_a_lost_reply_is_network_and_never_retried(server: FakeGitHub, recorder: Recorder) -> None:
    """A review has no idempotency key: an ambiguous failure says so instead of duplicating it."""
    transport = FailingPostTransport(UrllibTransport(timeout=5.0))
    adapter = _adapter(server, recorder, transport=transport)
    with pytest.raises(RemoteError) as caught:
        adapter.submit_review(1, ReviewSubmission(event=ReviewEvent.APPROVE, body="lgtm"))
    assert caught.value.kind is RemoteErrorKind.NETWORK
    assert caught.value.retryable is True
    assert "may have been submitted" in caught.value.message
    assert transport.posts == 1, "a review write must not be retried automatically"
    assert server.requests_for("POST", REVIEWS_PATH) == ()


@pytest.mark.parametrize(
    ("event", "body"),
    [(ReviewEvent.COMMENT, ""), (ReviewEvent.COMMENT, "   ")],
    ids=["empty", "whitespace"],
)
def test_a_comment_only_review_without_text_is_refused_before_the_request(
    server: FakeGitHub, recorder: Recorder, event: ReviewEvent, body: str
) -> None:
    """GitHub would answer 422; failing locally keeps the message actionable (G08 D7)."""
    with pytest.raises(RemoteError) as caught:
        _adapter(server, recorder).submit_review(1, ReviewSubmission(event=event, body=body))
    assert caught.value.kind is RemoteErrorKind.CONFLICT
    assert server.requests_for("POST", REVIEWS_PATH) == ()


# -- the local adapter: refusal is cheap and honest -------------------------------------------
def test_local_list_forks_and_submit_review_are_forbidden_without_a_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """G08 D5: the refusal is the capability's, and it happens before git is even considered."""
    adapter = LocalGitAdapter(_local_repo(tmp_path))

    def explode(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("a capability refusal must not run git")

    monkeypatch.setattr(local_mod, "_run_git", explode)
    monkeypatch.setattr(local_mod, "_run_git_bytes", explode)

    with pytest.raises(RemoteError) as caught:
        adapter.list_forks()
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN
    assert caught.value.op == "list_forks"
    assert "forks_read" in caught.value.message

    with pytest.raises(RemoteError) as caught:
        adapter.submit_review(1, ReviewSubmission(event=ReviewEvent.APPROVE, body="lgtm"))
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN
    assert caught.value.op == "submit_review"


def test_local_never_invents_a_fork_page(tmp_path: Path) -> None:
    """The one thing G08 forbids: "0 forks" from an adapter that cannot observe forks."""
    adapter = LocalGitAdapter(_local_repo(tmp_path))
    with pytest.raises(RemoteError) as caught:
        adapter.list_forks()
    assert caught.value.kind is not None
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN


# -- the fake adapter: deterministic data, so the page slices can be tested offline ------------
def test_fake_forks_are_deterministic_and_paginated() -> None:
    first, second = FakeRemoteAdapter(), FakeRemoteAdapter()
    one, two = first.list_forks(), second.list_forks()
    assert one == two
    assert [f"{fork.owner}/{fork.name}" for fork in one.items] == [
        "mallory/example",
        "ada/example",
    ]
    assert one.next_cursor is not None
    rest = first.list_forks(one.next_cursor)
    assert [f"{fork.owner}/{fork.name}" for fork in rest.items] == ["grace/example-fork"]
    assert rest.next_cursor is None


def test_fake_echoes_a_review_body_verbatim() -> None:
    adapter = FakeRemoteAdapter()
    created = adapter.submit_review(
        1, ReviewSubmission(event=ReviewEvent.REQUEST_CHANGES, body=HOSTILE)
    )
    assert created.body == HOSTILE
    assert adapter.list_reviews(1)[-1] == created


def test_fake_refuses_both_when_the_capability_is_gone() -> None:
    """The same gate the local adapter uses — the fake is the reference, not an exception."""
    adapter = FakeRemoteAdapter(capabilities=READ_ONLY_CAPABILITIES)
    assert adapter.capabilities() == READ_ONLY_CAPABILITIES
    with pytest.raises(RemoteError) as caught:
        adapter.list_forks()
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN
    with pytest.raises(RemoteError) as caught:
        adapter.submit_review(1, ReviewSubmission(event=ReviewEvent.COMMENT, body="note"))
    assert caught.value.kind is RemoteErrorKind.FORBIDDEN
    assert {
        Capability.FORKS_READ,
        Capability.REVIEW_WRITE,
    } <= ALL_CAPABILITIES - READ_ONLY_CAPABILITIES
