"""G04 write-path acceptance: comment creation with markers, PR creation, retry/rate limit.

Every assertion here runs against the real loopback :class:`FakeGitHub` server: the adapter
performs real ``urllib`` POSTs, the server parses the real JSON bytes and the tests read the
server's request log to prove what went over the wire. What is asserted is exactly the slice's
contract (G04 D1–D5):

- the comment body is **byte-for-byte** the body passed in (markers, CRLF, fences, non-ASCII) and
  contains no inserted ``@``;
- a retry with the same marker returns the existing comment instead of posting a duplicate — even
  when the reply to a *delivered* request was lost, and even when the first post opened a **new
  page** of an oldest-first comment thread (C02 + G07 Q6);
- the marker is a **prefix** identity, so a marker quoted inside a fenced code block of an
  unrelated comment does not suppress a genuine post;
- capability gating refuses before **any** request (including the marker lookup);
- 429/secondary limits honour ``Retry-After`` with bounded attempts and additive jitter; a
  non-idempotent PR create is never retried on a transport failure;
- no token in any write URL or error message.

The only injected boundaries are (a) the transport — a wrapper that raises the same
``TransportError`` a socket timeout raises, with an option to deliver the request *before* losing
the reply (the ambiguous case that makes idempotency necessary) — and (b) ``sleep``/``rand``, which
are recorded so the retry tests are instant and deterministic. JSON parsing, status handling and
``Retry-After`` parsing are the production paths.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from typing import Any

import pytest

from postel_studio.remote import (
    READ_ONLY_CAPABILITIES,
    Capability,
    CreatePullRequestInput,
    MarkerEnvelope,
    PullRequestState,
    RemoteAdapter,
    RemoteError,
    RemoteErrorKind,
    ReviewEvent,
    ReviewSubmission,
)
from postel_studio.remote.github.adapter import (
    GITHUB_PLATFORM_CAPABILITIES,
    GITHUB_READ_CAPABILITIES,
    GitHubAdapter,
)
from postel_studio.remote.github.retry import (
    MAX_ATTEMPTS,
    MAX_DELAY_SECONDS,
    RetryPolicy,
)
from postel_studio.remote.github.transport import (
    HttpResponse,
    Transport,
    TransportError,
    UrllibTransport,
)
from tests.fixtures.fake_github import BOT_ULID, TEST_TOKEN, FakeGitHub
from tests.fixtures.loopback import Response

#: A fresh issue/PR number: the fixture's `#1` thread already contains a Bot comment, so a write
#: test on `#1` would be served by the marker lookup instead of exercising the POST.
WRITE_NUMBER = 3

#: The body marker of doc 14 §2 (a valid-but-unknown HTML tag; invisible on GitHub).
MARKER = f"<postel-b-{BOT_ULID}>"
MENTION_MARKER = f"<postel-m-{BOT_ULID}>"

#: A body with CRLF + LF, a visible plain-name mention + its invisible marker, and a fenced sample
#: of a marker — the three things a normaliser would damage.
MIXED_BODY = (
    f"{MARKER}收到，开始改。\r\n"
    f"请 Reviewer{MENTION_MARKER} 看一下这个提交。\n"
    "\n"
    "```text\n"
    f"not a mention inside code: Reviewer{MENTION_MARKER}\n"
    "```\n"
)

#: The route patterns armed for error injection (the fixture matches full paths).
COMMENTS_PATH = f"/api/repos/octo/demo/issues/{WRITE_NUMBER}/comments"
COMMENTS_PATTERN = rf"/api/repos/octo/demo/issues/{WRITE_NUMBER}/comments"
#: The C02 page-boundary case posts to ``#1`` (its thread is exactly one full page), so the
#: comments path differs from ``COMMENTS_PATH`` and the marker must not be the existing bot marker
#: of that thread (the fixture's ``#1`` starts with the ``BOT_ULID`` marker).
PAGE_TWO_MARKER = "<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W4>"
ISSUE_ONE_COMMENTS_PATH = "/api/repos/octo/demo/issues/1/comments"
PULLS_PATH = "/api/repos/octo/demo/pulls"
PULLS_PATTERN = r"/api/repos/octo/demo/pulls"


class Recorder:
    """Records the durations the adapter asked to sleep — no test ever sleeps for real."""

    def __init__(self) -> None:
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)


class RefusingTransport:
    """Fails the first ``failures`` POSTs **before** any reply (a refused connection)."""

    def __init__(self, inner: Transport, *, failures: int = 1) -> None:
        self._inner = inner
        self._remaining = failures
        self.attempts = 0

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
            self.attempts += 1
            if self._remaining > 0:
                self._remaining -= 1
                raise TransportError("the connection was refused", timed_out=False)
        return self._inner.request(
            method, url, params=params, headers=headers, body=body, timeout=timeout
        )


class LostReplyTransport:
    """Delivers the request, then loses the reply: GitHub's "timeout after the write landed"."""

    def __init__(self, inner: Transport, *, losses: int = 1) -> None:
        self._inner = inner
        self._remaining = losses
        self.attempts = 0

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
        response = self._inner.request(
            method, url, params=params, headers=headers, body=body, timeout=timeout
        )
        if method == "POST":
            self.attempts += 1
            if self._remaining > 0:
                self._remaining -= 1
                raise TransportError(
                    "the reply was lost after the request was delivered", timed_out=True
                )
        return response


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
    policy: RetryPolicy | None = None,
    capabilities: Any = None,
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
        retry_policy=policy or RetryPolicy(jitter=0.0),
        sleep=recorder.sleep,
        rand=lambda: 0.0,
        # Q02 G1: production passes the connected login; the fake account and the fake
        # server's `GET /user` both say "octo", so the marker lookup behaves as it does in
        # the kernel.
        expected_author="octo",
    )


def _wire_body(request_body: bytes) -> str:
    """The comment body as a JSON payload on the wire (the only normalisation is JSON's own)."""
    payload = json.loads(request_body.decode("utf-8"))
    assert isinstance(payload, dict)
    body = payload["body"]
    assert isinstance(body, str)
    return body


def _posted(server: FakeGitHub, path: str = COMMENTS_PATH) -> tuple[Any, ...]:
    return server.requests_for("POST", path)


# -- capabilities (G04 D1/D2) --------------------------------------------------------------------
def test_write_adapter_implements_the_frozen_protocol(
    server: FakeGitHub, recorder: Recorder
) -> None:
    adapter: RemoteAdapter = _adapter(server, recorder)
    assert adapter.capabilities() == GITHUB_PLATFORM_CAPABILITIES


def test_write_adapter_advertises_the_whole_platform_set(
    server: FakeGitHub, recorder: Recorder
) -> None:
    """G08: the write class declares every platform capability (review + forks_read included)."""
    capabilities = _adapter(server, recorder).capabilities()
    assert capabilities == frozenset(
        {
            Capability.READ,
            Capability.COMMENT,
            Capability.PULL_REQUEST,
            Capability.REVIEW,
            Capability.FORKS_READ,
        }
    )
    # The read-only class keeps its honest G02 set (D1: G08 does not change it).
    assert frozenset({Capability.READ}) == GITHUB_READ_CAPABILITIES
    assert frozenset({Capability.READ}) == READ_ONLY_CAPABILITIES


def test_get_repo_reports_the_adapters_effective_capabilities(
    server: FakeGitHub, recorder: Recorder
) -> None:
    assert _adapter(server, recorder).get_repo().capabilities == GITHUB_PLATFORM_CAPABILITIES
    reduced = _adapter(server, recorder, capabilities=READ_ONLY_CAPABILITIES)
    assert reduced.get_repo().capabilities == READ_ONLY_CAPABILITIES


def test_post_comment_requires_the_comment_capability_before_any_request(
    server: FakeGitHub, recorder: Recorder
) -> None:
    adapter = _adapter(server, recorder, capabilities=READ_ONLY_CAPABILITIES)
    with pytest.raises(RemoteError) as excinfo:
        adapter.post_comment(WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER))
    assert excinfo.value.kind is RemoteErrorKind.FORBIDDEN
    assert server.requests() == ()


def test_create_pull_request_requires_the_pull_request_capability_before_any_request(
    server: FakeGitHub, recorder: Recorder
) -> None:
    adapter = _adapter(server, recorder, capabilities=READ_ONLY_CAPABILITIES)
    params = CreatePullRequestInput(head="test", base="main", title="x", body="y")
    with pytest.raises(RemoteError) as excinfo:
        adapter.create_pull_request(params)
    assert excinfo.value.kind is RemoteErrorKind.FORBIDDEN
    assert server.requests() == ()


def test_submit_review_is_forbidden_without_the_review_capability(
    server: FakeGitHub, recorder: Recorder
) -> None:
    """G08: the gate, not the platform, decides — a reduced instance refuses before any request."""
    adapter = _adapter(server, recorder, capabilities=frozenset({Capability.READ}))
    with pytest.raises(RemoteError) as excinfo:
        adapter.submit_review(1, ReviewSubmission(event=ReviewEvent.APPROVE, body="lgtm"))
    assert excinfo.value.kind is RemoteErrorKind.FORBIDDEN
    assert server.requests() == ()


# -- comment body: byte-for-byte, no `@` (G04 D3) -----------------------------------------------
def test_post_comment_sends_the_body_byte_for_byte(server: FakeGitHub, recorder: Recorder) -> None:
    adapter = _adapter(server, recorder)
    adapter.post_comment(WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER))
    posted = _posted(server)
    assert len(posted) == 1
    wire = _wire_body(posted[0].body)
    assert wire == MIXED_BODY
    assert wire.encode("utf-8") == MIXED_BODY.encode("utf-8")
    # The three shapes a normaliser would damage must still be there.
    assert "\r\n" in wire
    assert "```text" in wire
    assert MENTION_MARKER in wire
    assert wire.startswith(MARKER)


def test_post_comment_returns_the_created_comment(server: FakeGitHub, recorder: Recorder) -> None:
    adapter = _adapter(server, recorder)
    comment = adapter.post_comment(WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER))
    assert comment.raw_body == MIXED_BODY
    assert comment.body == MIXED_BODY
    assert comment.id == "2001"
    assert comment.author.login == "octo"
    assert comment.created_at == "2026-11-30T00:00:00Z"


def test_post_comment_never_inserts_an_at_sign(server: FakeGitHub, recorder: Recorder) -> None:
    # Doc 14 §2: the mention is a visible plain name + an invisible marker, **never** `@Name`.
    body = f"{MARKER}\n请 Reviewer{MENTION_MARKER} 看一下这个提交。\n"
    assert "@" not in body
    adapter = _adapter(server, recorder)
    comment = adapter.post_comment(WRITE_NUMBER, body, MarkerEnvelope(marker=MARKER))
    wire = _wire_body(_posted(server)[0].body)
    assert "@" not in wire
    assert wire == body
    assert comment.raw_body == body


# -- marker idempotency (G04 D3) ----------------------------------------------------------------
def test_post_comment_retry_with_the_same_marker_returns_the_existing_comment(
    server: FakeGitHub, recorder: Recorder
) -> None:
    adapter = _adapter(server, recorder)
    envelope = MarkerEnvelope(marker=MARKER)
    first = adapter.post_comment(WRITE_NUMBER, MIXED_BODY, envelope)
    second = adapter.post_comment(WRITE_NUMBER, MIXED_BODY, envelope)
    assert first.id == second.id
    assert len(_posted(server)) == 1
    # The second call was served by the documented lookup path (17 §4), not by a POST.
    assert len(server.requests_for("GET", COMMENTS_PATH)) >= 2


def test_post_comment_marker_lookup_sees_a_comment_that_opened_a_new_page(
    server: FakeGitHub, recorder: Recorder
) -> None:
    """C02 + G04 D3 / G07 Q6: a same-instance retry must not duplicate on a page-one-full thread.

    ``#1`` holds exactly one page (``page_size=2``), so the first comment posted to it opens
    page 2 without changing page 1's body. The retry's marker lookup therefore has to see an
    item past the cached page — before the fix it did not, and the retry posted the body twice.
    """
    adapter = _adapter(server, recorder)
    envelope = MarkerEnvelope(marker=PAGE_TWO_MARKER)
    body = PAGE_TWO_MARKER + "\r\nopened page 2"
    first = adapter.post_comment(1, body, envelope)
    retry = adapter.post_comment(1, body, envelope)
    assert retry.id == first.id
    assert len(_posted(server, ISSUE_ONE_COMMENTS_PATH)) == 1
    stored = [comment["body"] for comment in server.comments[1]]
    assert stored.count(body) == 1


def test_post_comment_marker_inside_a_fence_is_not_an_idempotency_key(
    server: FakeGitHub, recorder: Recorder
) -> None:
    quoted = f"Someone quoted our marker:\n```text\n{MARKER}\n```\n"
    seeded = server.seed_comment(WRITE_NUMBER, quoted)
    adapter = _adapter(server, recorder)
    comment = adapter.post_comment(WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER))
    assert comment.id != str(seeded["id"])
    # The fenced occurrence is not the body prefix, so a genuine post still happens (D3).
    assert len(_posted(server)) == 1


def test_post_comment_without_a_marker_is_not_retried_on_transport_failure(
    server: FakeGitHub, recorder: Recorder
) -> None:
    transport = RefusingTransport(UrllibTransport(timeout=5.0), failures=1)
    adapter = _adapter(server, recorder, transport=transport)
    with pytest.raises(RemoteError) as excinfo:
        adapter.post_comment(WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=""))
    assert excinfo.value.kind is RemoteErrorKind.NETWORK
    # No idempotency key → no lookup and no second attempt.
    assert transport.attempts == 1
    assert server.requests_for("GET", COMMENTS_PATH) == ()
    assert recorder.sleeps == []


def test_post_comment_lost_reply_is_recovered_by_the_marker_lookup(
    server: FakeGitHub, recorder: Recorder
) -> None:
    transport = LostReplyTransport(UrllibTransport(timeout=5.0), losses=1)
    adapter = _adapter(server, recorder, transport=transport)
    comment = adapter.post_comment(WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER))
    # The request landed (one POST reached the server); the reply was lost; the lookup found it.
    assert transport.attempts == 1
    assert len(_posted(server)) == 1
    assert comment.raw_body == MIXED_BODY
    assert recorder.sleeps == []


# -- transport retry policy (G04 D5) ------------------------------------------------------------
def test_post_comment_transport_failure_before_reply_retries_with_backoff(
    server: FakeGitHub, recorder: Recorder
) -> None:
    transport = RefusingTransport(UrllibTransport(timeout=5.0), failures=1)
    adapter = _adapter(server, recorder, transport=transport)
    comment = adapter.post_comment(WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER))
    assert comment.raw_body == MIXED_BODY
    assert transport.attempts == 2  # refused once, then the real POST
    assert recorder.sleeps == [1.0]  # base_delay * 2**0, jitter disabled
    assert len(_posted(server)) == 1


def test_post_comment_transport_failure_twice_is_network(
    server: FakeGitHub, recorder: Recorder
) -> None:
    transport = RefusingTransport(UrllibTransport(timeout=5.0), failures=2)
    adapter = _adapter(
        server, recorder, transport=transport, policy=RetryPolicy(max_attempts=2, jitter=0.0)
    )
    with pytest.raises(RemoteError) as excinfo:
        adapter.post_comment(WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER))
    assert excinfo.value.kind is RemoteErrorKind.NETWORK
    assert transport.attempts == 2
    assert recorder.sleeps == [1.0]
    assert _posted(server) == ()


# -- rate limits (G04 D5) -----------------------------------------------------------------------
def _rate_limited(retry_after: str, message: str = "secondary rate limit") -> Response:
    return Response.json(
        {"message": f"You have exceeded a {message}"},
        status=429,
        headers=(("Retry-After", retry_after),),
    )


def test_post_comment_honours_retry_after_and_then_succeeds(
    server: FakeGitHub, recorder: Recorder
) -> None:
    server.arm_error("POST", COMMENTS_PATTERN, _rate_limited("2"))
    server.arm_error("POST", COMMENTS_PATTERN, _rate_limited("2"))
    comment = _adapter(server, recorder).post_comment(
        WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER)
    )
    assert comment.raw_body == MIXED_BODY
    assert recorder.sleeps == [2.0, 2.0]  # the server's delay, jitter disabled
    assert len(_posted(server)) == 3


def test_post_comment_rate_limit_retry_is_bounded(server: FakeGitHub, recorder: Recorder) -> None:
    for _ in range(MAX_ATTEMPTS):
        server.arm_error("POST", COMMENTS_PATTERN, _rate_limited("2"))
    with pytest.raises(RemoteError) as excinfo:
        _adapter(server, recorder).post_comment(
            WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER)
        )
    assert excinfo.value.kind is RemoteErrorKind.RATE_LIMITED
    assert excinfo.value.retry_after == 2.0
    assert recorder.sleeps == [2.0, 2.0]  # two waits for three attempts
    assert len(_posted(server)) == MAX_ATTEMPTS


def test_post_comment_rate_limit_beyond_the_budget_raises_immediately(
    server: FakeGitHub, recorder: Recorder
) -> None:
    server.arm_error("POST", COMMENTS_PATTERN, _rate_limited("3600"))
    with pytest.raises(RemoteError) as excinfo:
        _adapter(server, recorder).post_comment(
            WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER)
        )
    assert excinfo.value.kind is RemoteErrorKind.RATE_LIMITED
    assert excinfo.value.retry_after == 3600.0
    assert recorder.sleeps == []
    assert len(_posted(server)) == 1


def test_post_comment_rate_limit_honours_the_secondary_limit_shape(
    server: FakeGitHub, recorder: Recorder
) -> None:
    # A 403 + Retry-After is GitHub's documented secondary-limit shape (G02 D9 mapping).
    server.arm_error(
        "POST",
        COMMENTS_PATTERN,
        Response.json(
            {"message": "You have exceeded a secondary rate limit."},
            status=403,
            headers=(("Retry-After", "1"),),
        ),
    )
    comment = _adapter(server, recorder).post_comment(
        WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER)
    )
    assert comment.raw_body == MIXED_BODY
    assert recorder.sleeps == [1.0]


# -- HTTP status normalisation (G04 D5/D8) ------------------------------------------------------
def test_post_comment_401_is_auth(server: FakeGitHub, recorder: Recorder) -> None:
    server.arm_error(
        "POST", COMMENTS_PATTERN, Response.json({"message": "Bad credentials"}, status=401)
    )
    with pytest.raises(RemoteError) as excinfo:
        _adapter(server, recorder).post_comment(
            WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER)
        )
    assert excinfo.value.kind is RemoteErrorKind.AUTH


def test_post_comment_403_is_forbidden(server: FakeGitHub, recorder: Recorder) -> None:
    server.arm_error(
        "POST", COMMENTS_PATTERN, Response.json({"message": "Resource not accessible"}, status=403)
    )
    with pytest.raises(RemoteError) as excinfo:
        _adapter(server, recorder).post_comment(
            WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER)
        )
    assert excinfo.value.kind is RemoteErrorKind.FORBIDDEN


def test_post_comment_422_is_conflict(server: FakeGitHub, recorder: Recorder) -> None:
    server.arm_error(
        "POST", COMMENTS_PATTERN, Response.json({"message": "Validation Failed"}, status=422)
    )
    with pytest.raises(RemoteError) as excinfo:
        _adapter(server, recorder).post_comment(
            WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER)
        )
    assert excinfo.value.kind is RemoteErrorKind.CONFLICT


def test_write_errors_never_contain_the_token(server: FakeGitHub, recorder: Recorder) -> None:
    server.arm_error(
        "POST",
        COMMENTS_PATTERN,
        Response.json({"message": f"Bad credentials for {TEST_TOKEN}"}, status=403),
    )
    with pytest.raises(RemoteError) as excinfo:
        _adapter(server, recorder).post_comment(
            WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER)
        )
    assert excinfo.value.kind is RemoteErrorKind.FORBIDDEN
    assert TEST_TOKEN not in excinfo.value.message
    assert TEST_TOKEN not in str(excinfo.value)
    assert "***" in excinfo.value.message


def test_the_token_is_a_header_and_never_in_a_write_url(
    server: FakeGitHub, recorder: Recorder
) -> None:
    _adapter(server, recorder).post_comment(WRITE_NUMBER, MIXED_BODY, MarkerEnvelope(marker=MARKER))
    posted = _posted(server)[0]
    assert posted.headers["authorization"] == f"Bearer {TEST_TOKEN}"
    assert TEST_TOKEN not in posted.path
    assert TEST_TOKEN not in str(posted.query)
    assert TEST_TOKEN not in posted.body.decode("utf-8")


# -- pull request creation (G04 D4) -------------------------------------------------------------
def test_create_pull_request_normalises_the_created_pr(
    server: FakeGitHub, recorder: Recorder
) -> None:
    params = CreatePullRequestInput(
        head="test", base="main", title="Ship the write path", body="Body\r\nline\n", draft=False
    )
    pull = _adapter(server, recorder).create_pull_request(params)
    assert pull.number == 3
    assert pull.title == "Ship the write path"
    assert pull.body == "Body\r\nline\n"
    assert pull.head == "test"
    assert pull.base == "main"
    assert pull.state is PullRequestState.OPEN
    assert pull.draft is False
    assert len(server.requests_for("POST", PULLS_PATH)) == 1


def test_create_pull_request_duplicate_open_pr_is_conflict(
    server: FakeGitHub, recorder: Recorder
) -> None:
    # Pull #1 is open with head=feature/read, base=main.
    params = CreatePullRequestInput(head="feature/read", base="main", title="again", body="")
    with pytest.raises(RemoteError) as excinfo:
        _adapter(server, recorder).create_pull_request(params)
    assert excinfo.value.kind is RemoteErrorKind.CONFLICT
    assert "already exists" in excinfo.value.message
    assert len(server.requests_for("POST", PULLS_PATH)) == 1


@pytest.mark.parametrize(
    "params",
    [
        CreatePullRequestInput(head="", base="main", title="t", body=""),
        CreatePullRequestInput(head="test", base="", title="t", body=""),
        CreatePullRequestInput(head="test", base="main", title="   ", body=""),
        CreatePullRequestInput(head="main", base="main", title="t", body=""),
    ],
    ids=["empty-head", "empty-base", "blank-title", "same-branch"],
)
def test_create_pull_request_validates_input_before_any_request(
    server: FakeGitHub, recorder: Recorder, params: CreatePullRequestInput
) -> None:
    with pytest.raises(RemoteError) as excinfo:
        _adapter(server, recorder).create_pull_request(params)
    assert excinfo.value.kind is RemoteErrorKind.CONFLICT
    assert server.requests() == ()


def test_create_pull_request_unknown_head_is_conflict(
    server: FakeGitHub, recorder: Recorder
) -> None:
    params = CreatePullRequestInput(head="does-not-exist", base="main", title="t", body="")
    with pytest.raises(RemoteError) as excinfo:
        _adapter(server, recorder).create_pull_request(params)
    assert excinfo.value.kind is RemoteErrorKind.CONFLICT


def test_create_pull_request_lost_reply_is_not_retried(
    server: FakeGitHub, recorder: Recorder
) -> None:
    transport = LostReplyTransport(UrllibTransport(timeout=5.0), losses=1)
    adapter = _adapter(server, recorder, transport=transport)
    params = CreatePullRequestInput(head="test", base="main", title="t", body="")
    with pytest.raises(RemoteError) as excinfo:
        adapter.create_pull_request(params)
    assert excinfo.value.kind is RemoteErrorKind.NETWORK
    assert "may have been created" in excinfo.value.message
    # One POST: the request landed, the reply was lost, and a non-idempotent write is not retried.
    assert transport.attempts == 1
    assert len(server.requests_for("POST", PULLS_PATH)) == 1
    assert len(server.pulls) == 3


def test_create_pull_request_honours_retry_after(server: FakeGitHub, recorder: Recorder) -> None:
    server.arm_error("POST", PULLS_PATTERN, _rate_limited("2"))
    params = CreatePullRequestInput(head="test", base="main", title="t", body="")
    pull = _adapter(server, recorder).create_pull_request(params)
    assert pull.number == 3
    assert recorder.sleeps == [2.0]
    assert len(server.requests_for("POST", PULLS_PATH)) == 2


# -- retry arithmetic (G04 D5) ------------------------------------------------------------------
def test_default_retry_policy_is_bounded_and_jittered() -> None:
    policy = RetryPolicy()
    assert policy.max_attempts == MAX_ATTEMPTS == 3
    assert 0.0 < policy.jitter <= 1.0
    assert policy.max_delay == MAX_DELAY_SECONDS
    assert policy.exhausted(3) is True
    assert policy.exhausted(2) is False
    assert policy.rate_limit_delay(2.0, rand=lambda: 0.0) == 2.0
    assert policy.rate_limit_delay(2.0, rand=lambda: 1.0) == 2.5  # additive jitter
    assert policy.network_delay(1, rand=lambda: 0.0) == 1.0
    assert policy.network_delay(2, rand=lambda: 0.0) == 2.0
    assert policy.network_delay(99, rand=lambda: 0.0) == policy.max_delay


def test_retry_policy_never_shortens_the_server_requested_delay() -> None:
    policy = RetryPolicy(jitter=0.5)
    assert policy.rate_limit_delay(10.0, rand=lambda: 0.0) == 10.0
    assert policy.rate_limit_delay(10.0, rand=lambda: 1.0) == 15.0
    # Beyond the budget: no sleep, no retry — the caller raises ``rate_limited`` instead.
    assert policy.rate_limit_delay(policy.max_delay + 1.0, rand=lambda: 0.0) is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_attempts": 0},
        {"base_delay": 0.0},
        {"max_delay": 0.0},
        {"max_delay": 0.5, "base_delay": 1.0},
        {"jitter": -0.1},
        {"jitter": 1.5},
    ],
    ids=["attempts", "base", "cap", "cap-below-base", "jitter-low", "jitter-high"],
)
def test_retry_policy_rejects_impossible_values(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        RetryPolicy(**kwargs)  # type: ignore[arg-type]
