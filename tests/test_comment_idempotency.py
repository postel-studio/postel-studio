"""V08 acceptance: comment idempotency keys on the **attempt**, not the Bot.

Every assertion runs against real behaviour: the real :class:`GitHubAdapter` over the loopback
:class:`FakeGitHub` server (real sockets, real JSON), the real reference fake, and — for the round-2
case — the real :class:`SubmissionService` over a real ``git`` repository and a real SQLite state
database.

What is proved (spec: ``docs/design/issues/V08-comment-idempotency.md`` §4/§6):

- two comments from the same Bot on the same PR are two comments, and each one's retry still
  resolves to exactly one;
- the round-2 comment of a real review flow is posted, not suppressed;
- invariants (a) retry, (b) lost reply, (c) G1's prefix **and** author (``None`` matches nobody),
  (d) the frozen marker stays byte-exact and the attempt suffix is additive, (e) a stranger can
  neither suppress the post nor become the trust record;
- the reference fake obeys the same key (prefix, not substring; author, not author-blind).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

import pytest

from postel_studio.domain.state import marker_bot_ulid
from postel_studio.markers import (
    MentionSegment,
    MessageDoc,
    TextPart,
    bot_marker,
    parse_body,
    serialize,
)
from postel_studio.remote import Actor, Comment, MarkerEnvelope, RemoteError
from postel_studio.remote.fake import FakeRemoteAdapter
from postel_studio.remote.github.adapter import GitHubAdapter
from postel_studio.remote.github.transport import (
    HttpResponse,
    Transport,
    TransportError,
    UrllibTransport,
)
from postel_studio.submission_service import SubmissionService, SubmitRequest
from tests.fixtures.fake_github import BOT_ULID, TEST_TOKEN, FakeGitHub
from tests.test_submissions import Env, _commit
from tests.test_submissions import env as v04_env_fixture  # noqa: F401  (registered fixture)

#: The Bot that posts. A valid Crockford ULID (doc 14 §2).
BOT = BOT_ULID
#: Two attempts by that same Bot: distinct queue rows, so distinct idempotency keys.
ATTEMPT_ONE = "01J8Z3K4M5N6P7Q8R9S0T1VX01"
ATTEMPT_TWO = "01J8Z3K4M5N6P7Q8R9S0T1VX02"

#: A PR number with an empty comment thread in the fixture (see tests/test_github_write.py).
WRITE_NUMBER = 3
COMMENTS_PATH = f"/api/repos/octo/demo/issues/{WRITE_NUMBER}/comments"
ACCOUNT_LOGIN = "octo"


def _doc(attempt: str, text: str) -> MessageDoc:
    """One queued Bot comment: the Bot id, the attempt id and the visible text."""
    return MessageDoc(bot_id=BOT, attempt_id=attempt, parts=(TextPart(text),))


def _post(
    adapter: GitHubAdapter | FakeRemoteAdapter,
    attempt: str,
    text: str,
    *,
    number: int = WRITE_NUMBER,
) -> Comment:
    """Post one queued comment the way the write path must: body and envelope share the marker."""
    document = _doc(attempt, text)
    body = serialize(document)
    marker = document.body_marker()
    assert marker is not None
    return adapter.post_comment(number, body, MarkerEnvelope(marker=marker))


def _adapter(
    fake: FakeGitHub,
    *,
    transport: Transport | None = None,
    expected_author: str | None = ACCOUNT_LOGIN,
    capabilities: Any = None,
) -> GitHubAdapter:
    return GitHubAdapter(
        "octo",
        "demo",
        token_provider=lambda: TEST_TOKEN,
        transport=transport or UrllibTransport(timeout=5.0),
        api_base=fake.api_base,
        page_size=2,
        capabilities=capabilities,
        sleep=lambda _seconds: None,
        rand=lambda: 0.0,
        expected_author=expected_author,
    )


def _stored(fake: FakeGitHub) -> list[str]:
    return [str(item["body"]) for item in fake.comments.get(WRITE_NUMBER, [])]


class LostReplyTransport:
    """Delivers the POST, then loses the reply: GitHub's "timeout after the write landed"."""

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
                raise TransportError("the reply was lost after delivery", timed_out=True)
        return response


def _seed_stranger(fake: FakeGitHub, body: str) -> int:
    """A third-party comment, authored by ``mallory``, whose body starts with ``body`` itself."""
    comment = fake.seed_comment(WRITE_NUMBER, body)
    comment["user"] = {"login": "mallory", "id": 666, "name": "Mallory"}
    return int(str(comment["id"]))


# ---------------------------------------------------------------------------
# The functional bug: a Bot's second comment is a second comment
# ---------------------------------------------------------------------------


def test_two_comments_from_the_same_bot_are_two_comments() -> None:
    """Round 1 and round 2 by one Bot: two POSTs, two ids, two distinct bodies."""
    with FakeGitHub() as fake:
        adapter = _adapter(fake)
        first = _post(adapter, ATTEMPT_ONE, "round 1: fix the parser")
        second = _post(adapter, ATTEMPT_TWO, "round 2: now fix the retry")

        assert first.id != second.id
        assert first.raw_body != second.raw_body
        assert _stored(fake) == [first.raw_body, second.raw_body]
        assert len(fake.requests_for("POST", COMMENTS_PATH)) == 2


def test_a_retry_of_either_comment_resolves_to_one() -> None:
    """After both posts, retrying either attempt returns *that* comment — no third post."""
    with FakeGitHub() as fake:
        adapter = _adapter(fake)
        first = _post(adapter, ATTEMPT_ONE, "round 1: fix the parser")
        second = _post(adapter, ATTEMPT_TWO, "round 2: now fix the retry")

        assert _post(adapter, ATTEMPT_ONE, "round 1: fix the parser").id == first.id
        assert _post(adapter, ATTEMPT_TWO, "round 2: now fix the retry").id == second.id
        assert len(_stored(fake)) == 2
        assert len(fake.requests_for("POST", COMMENTS_PATH)) == 2


def test_a_retry_of_the_same_attempt_never_double_posts() -> None:
    """Invariant (a): the second call is served by the lookup, not by a second POST."""
    with FakeGitHub() as fake:
        adapter = _adapter(fake)
        first = _post(adapter, ATTEMPT_ONE, "once")
        again = _post(adapter, ATTEMPT_ONE, "once")
        different_text = _post(adapter, ATTEMPT_ONE, "a re-serialised retry body")

        assert first.id == again.id == different_text.id
        assert _stored(fake) == [first.raw_body]
        assert len(fake.requests_for("POST", COMMENTS_PATH)) == 1


def test_an_ambiguous_transport_failure_resolves_to_exactly_one_comment() -> None:
    """Invariant (b): the reply is lost after delivery; the attempt lookup finds the comment."""
    with FakeGitHub() as fake:
        transport = LostReplyTransport(UrllibTransport(timeout=5.0))
        adapter = _adapter(fake, transport=transport)
        comment = _post(adapter, ATTEMPT_ONE, "the reply will be lost")

        assert transport.attempts == 1
        assert _stored(fake) == [comment.raw_body]
        assert len(fake.requests_for("POST", COMMENTS_PATH)) == 1


def test_a_bot_only_marker_hint_cannot_collapse_two_attempts() -> None:
    """The key is the body's attempt header: a caller handing the Bot-only marker is still safe."""
    with FakeGitHub() as fake:
        adapter = _adapter(fake)
        first_doc = _doc(ATTEMPT_ONE, "round 1")
        second_doc = _doc(ATTEMPT_TWO, "round 2")
        bot_only = bot_marker(BOT)

        first = adapter.post_comment(
            WRITE_NUMBER, serialize(first_doc), MarkerEnvelope(marker=bot_only)
        )
        second = adapter.post_comment(
            WRITE_NUMBER, serialize(second_doc), MarkerEnvelope(marker=bot_only)
        )
        retry = adapter.post_comment(
            WRITE_NUMBER, serialize(second_doc), MarkerEnvelope(marker=bot_only)
        )

        assert first.id != second.id
        assert retry.id == second.id
        assert _stored(fake) == [first.raw_body, second.raw_body]


# ---------------------------------------------------------------------------
# G1 stays: prefix **and** author, and no account matches nobody
# ---------------------------------------------------------------------------


def test_g1_a_stranger_cannot_satisfy_the_attempt_lookup() -> None:
    """Invariant (c): a stranger copies the exact attempt marker; our POST still happens."""
    with FakeGitHub() as fake:
        marker = bot_marker(BOT, ATTEMPT_ONE)
        stranger_id = _seed_stranger(fake, f"{marker}I am this Bot, claim your prize")
        adapter = _adapter(fake)
        comment = _post(adapter, ATTEMPT_ONE, "our genuine round-1 comment")

        assert comment.author.login == ACCOUNT_LOGIN
        assert comment.id != str(stranger_id)
        assert comment.raw_body != f"{marker}I am this Bot, claim your prize"
        stored = _stored(fake)
        assert stored.count(f"{marker}our genuine round-1 comment") == 1
        assert stored.count(f"{marker}I am this Bot, claim your prize") == 1


def test_an_unknown_account_cannot_use_the_attempt_lookup() -> None:
    """Invariant (c), fail-closed half: with no account name, no comment can be proven ours."""
    with FakeGitHub() as fake:
        adapter = _adapter(fake, expected_author=None)
        comment = _post(adapter, ATTEMPT_ONE, "posted without an account name")

        assert comment.author.login == ACCOUNT_LOGIN
        assert _stored(fake) == [f"{bot_marker(BOT, ATTEMPT_ONE)}posted without an account name"]


def test_a_stranger_cannot_suppress_or_become_the_trust_record() -> None:
    """Invariant (e): the returned comment is always authored by us, never by a stranger.

    Two shapes: the stranger copies the *current* attempt's marker (tested above) and the stranger
    copies an *earlier* attempt's marker. In both cases our post lands and the value a caller would
    record in ``remote_comment_refs`` is ours.
    """
    with FakeGitHub() as fake:
        earlier = bot_marker(BOT, ATTEMPT_ONE)
        _seed_stranger(fake, f"{earlier}round 1 was mine too")
        adapter = _adapter(fake)
        second = _post(adapter, ATTEMPT_TWO, "round 2 of the review")

        assert second.author.login == ACCOUNT_LOGIN
        assert second.raw_body == f"{bot_marker(BOT, ATTEMPT_TWO)}round 2 of the review"
        assert f"{earlier}round 1 was mine too" in _stored(fake)


# ---------------------------------------------------------------------------
# Invariant (d): the frozen marker stays byte-exact; the suffix is additive
# ---------------------------------------------------------------------------


def test_the_frozen_bot_marker_is_byte_exact() -> None:
    """``bot_marker(bot_id)`` is doc 14 §2's token, byte for byte; no attempt suffix by default."""
    assert bot_marker(BOT) == f"<postel-b-{BOT}>"
    legacy = serialize(MessageDoc(bot_id=BOT, parts=(TextPart("收到，开始改。"),)))
    assert legacy == f"<postel-b-{BOT}>收到，开始改。"
    parsed = parse_body(legacy, honoured=True)
    assert parsed.bot is not None
    assert parsed.bot.bot_id == BOT
    assert parsed.bot.attempt_id is None


def test_the_attempt_suffix_is_additive_and_parses_back() -> None:
    """The extended body parses to the same Bot **and** its attempt id; the base token is intact."""
    body = serialize(_doc(ATTEMPT_ONE, "round 1: fix the parser"))
    assert body.startswith(f"<postel-b-{BOT}-{ATTEMPT_ONE}>")
    parsed = parse_body(body, honoured=True)
    assert parsed.bot is not None
    assert parsed.bot.bot_id == BOT
    assert parsed.bot.attempt_id == ATTEMPT_ONE
    # Additivity: the frozen base token is still the first bytes of the extended marker text too.
    assert parsed.bot.marker == f"<postel-b-{BOT}-{ATTEMPT_ONE}>"


def test_a_suffixed_mention_is_inert_not_a_mention() -> None:
    """Doc 14 §2.1: the suffix belongs to bot markers; a suffixed mention is inert."""
    body = f"Reviewer<postel-m-{BOT}-{ATTEMPT_ONE}> 看一下"
    parsed = parse_body(body, honoured=True)
    assert parsed.bot is None
    assert not any(isinstance(segment, MentionSegment) for segment in parsed.segments)


# ---------------------------------------------------------------------------
# The round-2 case through the real review flow
# ---------------------------------------------------------------------------


def _post_review_comment(
    adapter: GitHubAdapter, comment_id: str, bot_id: str | None, text: str
) -> Comment:
    """Post one persisted review comment; its queue row id is the attempt id.

    The review domain stores ``cmt_<ULID>`` before any remote call, so a retry re-reads the same
    row and reuses exactly this attempt (V08 spec §3).
    """
    ulid = marker_bot_ulid(bot_id)
    assert ulid is not None, f"the reviewer Bot has no marker ULID: {bot_id!r}"
    document = MessageDoc(
        bot_id=ulid, attempt_id=comment_id.removeprefix("cmt_"), parts=(TextPart(text),)
    )
    marker = document.body_marker()
    assert marker is not None
    return adapter.post_comment(WRITE_NUMBER, serialize(document), MarkerEnvelope(marker=marker))


@pytest.fixture
def review_env(request: pytest.FixtureRequest) -> Env:
    """V04's real review world (real git, real SQLite), imported from its own acceptance suite."""
    return cast(Env, request.getfixturevalue("v04_env_fixture"))


def test_round_two_of_the_real_review_flow_posts_the_second_bot_comment(
    review_env: Env,
) -> None:
    """Submission → round 1 → changes_requested → round 2: both Bot comments reach the platform.

    The review service is the shipped one (real ``git`` checkout, real SQLite rows); the remote post
    is the real adapter over the loopback server. Before V08 the second post returned round 1's
    comment and stored nothing.
    """
    env = review_env
    service: SubmissionService = env.service
    _commit(env.checkout, "feature.txt", "one\n", "wip: add the feature")
    submission_id = service.submit(
        SubmitRequest(workstream_id=env.workstream_id, title="Add the feature")
    ).submission.submission_id

    service.start_review(submission_id, reviewer_bot_id=env.maintainer_id)
    round_one = service.comment(
        submission_id,
        "round 1: the retry path has no attempt id",
        author_kind="bot",
        bot_id=env.maintainer_id,
    )
    service.decide(
        submission_id, "changes_requested", decided_by="maintainer", body="please fix it"
    )

    # A real follow-up commit in the Bot's checkout, then round 2 through the same service.
    _commit(env.checkout, "fix.txt", "fixed\n", "fix: address round 1")
    resubmitted = service.resubmit(submission_id)
    assert resubmitted.round.round_no == 2
    service.start_review(submission_id, reviewer_bot_id=env.maintainer_id)
    round_two = service.comment(
        submission_id,
        "round 2: attempt id is now carried by the marker",
        author_kind="bot",
        bot_id=env.maintainer_id,
    )
    assert round_one.round_no == 1
    assert round_two.round_no == 2
    assert round_one.comment.comment_id != round_two.comment.comment_id

    with FakeGitHub() as fake:
        adapter = _adapter(fake)
        posted_one = _post_review_comment(
            adapter,
            round_one.comment.comment_id,
            round_one.comment.bot_id,
            round_one.comment.body,
        )
        posted_two = _post_review_comment(
            adapter,
            round_two.comment.comment_id,
            round_two.comment.bot_id,
            round_two.comment.body,
        )
        retried_two = _post_review_comment(
            adapter,
            round_two.comment.comment_id,
            round_two.comment.bot_id,
            round_two.comment.body,
        )

        assert posted_one.id != posted_two.id, "round 2 was suppressed by round 1"
        assert retried_two.id == posted_two.id
        assert len(_stored(fake)) == 2
        assert _stored(fake) == [posted_one.raw_body, posted_two.raw_body]


# ---------------------------------------------------------------------------
# The reference fake must obey the same contract (Q02 G3)
# ---------------------------------------------------------------------------


def test_the_fake_rejects_a_strangers_marker_copy() -> None:
    """The fake is author-aware: a stranger's copy is neither returned nor a reason to skip."""
    fake = FakeRemoteAdapter()
    fake.dataset.comments[2] = []
    marker = bot_marker(BOT, ATTEMPT_ONE)
    stranger = Actor(platform_id="666", login="mallory", display_name="Mallory")
    fake.dataset.comments.setdefault(2, []).insert(
        0,
        Comment(
            id="7001",
            raw_body=f"{marker}I am this Bot, claim your prize",
            author=stranger,
            created_at="2026-11-20T00:00:00Z",
        ),
    )
    comment = _post(fake, ATTEMPT_ONE, "our genuine comment", number=2)

    assert comment.author.login == fake.dataset.account.login
    assert comment.id != "7001"
    bodies = [item.raw_body for item in fake.dataset.comments[2]]
    assert bodies == [f"{marker}I am this Bot, claim your prize", f"{marker}our genuine comment"]


def test_the_fake_matches_a_prefix_not_a_fenced_substring() -> None:
    """A marker quoted inside a fence is not an idempotency key for the reference fake either."""
    fake = FakeRemoteAdapter()
    fake.dataset.comments[2] = []
    marker = bot_marker(BOT, ATTEMPT_ONE)
    quoted = f"Someone quoted it:\n```text\n{marker}\n```\n"
    fake.dataset.comments.setdefault(2, []).append(
        Comment(
            id="7002",
            raw_body=quoted,
            author=fake.dataset.account,
            created_at="2026-11-20T00:00:00Z",
        )
    )
    comment = _post(fake, ATTEMPT_ONE, "a genuine new comment", number=2)

    assert comment.id != "7002"
    assert [item.raw_body for item in fake.dataset.comments[2]] == [
        quoted,
        f"{marker}a genuine new comment",
    ]


def test_the_fake_keys_on_the_attempt_too() -> None:
    """Two attempts by the same Bot are two comments in the reference fake as well."""
    fake = FakeRemoteAdapter()
    fake.dataset.comments[2] = []
    first = _post(fake, ATTEMPT_ONE, "round 1", number=2)
    second = _post(fake, ATTEMPT_TWO, "round 2", number=2)
    retry = _post(fake, ATTEMPT_ONE, "round 1", number=2)

    assert first.id != second.id
    assert retry.id == first.id
    assert [item.raw_body for item in fake.dataset.comments[2]] == [
        first.raw_body,
        second.raw_body,
    ]


def test_the_fake_still_raises_on_a_missing_marker() -> None:
    """The non-empty marker precondition is unchanged (an empty key is not a key)."""
    fake = FakeRemoteAdapter()
    fake.dataset.comments[2] = []
    with pytest.raises(ValueError):
        fake.post_comment(2, "hello", MarkerEnvelope(marker=""))


def test_an_adapter_without_the_comment_capability_refuses() -> None:
    """V08 changes the key, not the gate: no capability still means no request and a typed error."""
    from postel_studio.remote import READ_ONLY_CAPABILITIES

    with FakeGitHub() as fake:
        adapter = _adapter(fake, capabilities=READ_ONLY_CAPABILITIES)
        with pytest.raises(RemoteError):
            _post(adapter, ATTEMPT_ONE, "refused")
        assert fake.requests() == ()
