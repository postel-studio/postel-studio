"""Deliberately broken adapters: the conformance suite must reject each one for the right reason.

These are **not** production code and not fixtures for other tests. They exist to prove the runner
is not decoration (G07 acceptance 4, D13): each double subclasses the deterministic fake adapter and
breaks exactly one contract behaviour, so a failure is attributable to that lie. The paired test
(``tests/test_conformance.py::test_a_broken_adapter_is_rejected_for_the_right_reason``) asserts the
**named check** failed and that the failure reason names the lie.

The two 09 §2.1 reverse injections (D14) break the *real* fake adapter in the same two ways, which
proves the checks are wired to implementation code and cannot silently stop running.
"""

from __future__ import annotations

from postel_studio.remote import (
    Comment,
    Commit,
    MarkerEnvelope,
    Page,
    PullRequest,
    RemoteError,
    RemoteErrorKind,
    Review,
    ReviewEvent,
)
from postel_studio.remote.adapter import require_capability
from postel_studio.remote.fake import FakeRemoteAdapter
from postel_studio.remote.types import Capability

#: A fixed ISO-8601 UTC timestamp for fabricated objects (PRP timestamps are strings, G01 D4).
_FAKE_TIMESTAMP = "2026-11-29T12:00:00Z"


class LyingCommentAdapter(FakeRemoteAdapter):
    """Claims ``comment`` but never stores what it reports: "posted" with nothing readable.

    This is the classic silent-success bug the capability gate was designed to prevent (G01 D11) —
    except here the adapter *does* advertise the capability, so only an observable-effect check
    (``write_honesty:post_comment``) can catch it.
    """

    def post_comment(self, number: int, body: str, marker_envelope: MarkerEnvelope) -> Comment:
        require_capability(self.capabilities(), Capability.COMMENT, op="post_comment")
        self._pull(number, op="post_comment")
        # An honest adapter would append the comment here (or return an existing marker match);
        # this one fabricates a response and stores nothing.
        return Comment(
            id="999999",
            raw_body=body,
            author=self.dataset.account,
            created_at=_FAKE_TIMESTAMP,
        )


class MarkerMutatingAdapter(FakeRemoteAdapter):
    """Mutates marker text on the way out (HTML entity escaping): raw bodies are not raw."""

    def list_comments(self, number: int) -> tuple[Comment, ...]:
        return tuple(
            Comment(
                id=comment.id,
                raw_body=comment.raw_body.replace("<postel-", "&lt;postel-"),
                author=comment.author,
                created_at=comment.created_at,
            )
            for comment in super().list_comments(number)
        )


class UnnormalisedErrorAdapter(FakeRemoteAdapter):
    """Leaks a raw ``RuntimeError`` instead of a :class:`RemoteError` (the seam's whole point)."""

    def get_pull_request(self, number: int) -> PullRequest:
        raise RuntimeError("adapter blew up instead of normalising the failure")


class WrongKindErrorAdapter(FakeRemoteAdapter):
    """Normalises to the wrong kind: ``platform`` where the contract says ``not_found``."""

    def get_pull_request(self, number: int) -> PullRequest:
        raise RemoteError(
            RemoteErrorKind.PLATFORM,
            "a missing pull request is reported as a platform failure",
            op="get_pull_request",
        )


class QueryIgnoringCursorAdapter(FakeRemoteAdapter):
    """Accepts any cursor and always serves page one: the cursor's query binding is ignored."""

    def list_commits(self, ref: str, page: str | None = None) -> Page[Commit]:
        return super().list_commits(ref, None)


class ClaimedButRefusedAdapter(FakeRemoteAdapter):
    """Advertises ``review`` but refuses every submission: capability lying backwards."""

    def submit_review(self, number: int, event: ReviewEvent, body: str) -> Review:
        raise RemoteError(
            RemoteErrorKind.FORBIDDEN,
            "the review write path is advertised but not implemented",
            op="submit_review",
        )


__all__ = [
    "ClaimedButRefusedAdapter",
    "LyingCommentAdapter",
    "MarkerMutatingAdapter",
    "QueryIgnoringCursorAdapter",
    "UnnormalisedErrorAdapter",
    "WrongKindErrorAdapter",
]
