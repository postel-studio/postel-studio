"""The trust boundary: a marker is honoured only for a comment our integration recorded.

Doc 14 §4 and doc 17 §8 put it plainly: *a marker is an identity claim, not proof; the comment id
record is the proof.* Anybody can type ``<postel-m-…>`` into a README, an issue description or a
pasted comment. If the parser honoured every well-formed tag, any third party could impersonate a
Bot. Trust is therefore decided **before** parsing, from the recorded comment:

- the key is ``(account_id, platform_comment_id)`` — a body we posted through our own account and
  recorded in ``remote_comment_refs``;
- the lookup is injected (``TrustedCommentLookup``), so the decision is testable without a database
  and this module imports no storage (G05 D1/D5);
- untrusted means inert: the marker disappears like any unknown HTML tag on GitHub, no mention and
  no Bot header is produced, and the surrounding prose is untouched.

The parser flag is keyword-only and required (``parse_body(..., honoured=...)``), so a caller cannot
turn markers on by forgetting an argument; :func:`parse_comment` is the only function allowed to
derive the flag, and it asks the lookup exactly once.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from postel_studio.markers.parser import ParsedBody, parse_body


@dataclass(frozen=True, slots=True)
class CommentRef:
    """The recorded identity of a remote comment: the account and the platform comment id."""

    account_id: str
    platform_comment_id: str


class TrustedCommentLookup(Protocol):
    """The injected trust seam.

    The storage binding is :class:`postel_studio.markers.store.MarkersStore`; tests use a dict.
    """

    def is_trusted(self, *, account_id: str, platform_comment_id: str) -> bool:
        """``True`` only for a comment recorded with ``trusted = 1`` for exactly this pair."""
        ...


def markers_honoured(lookup: TrustedCommentLookup, comment: CommentRef) -> bool:
    """Whether the markers in ``comment``'s body are honoured.

    A blank account or comment id is **not trusted** rather than an error: a malformed reference is
    not a licence to honour markers (fail-closed, G05 D5).
    """
    account_id = comment.account_id
    platform_comment_id = comment.platform_comment_id
    if not account_id or not platform_comment_id:
        return False
    return lookup.is_trusted(account_id=account_id, platform_comment_id=platform_comment_id)


def parse_comment(lookup: TrustedCommentLookup, comment: CommentRef, raw_body: str) -> ParsedBody:
    """Trust decision first, then parse: the pipeline doc 14 §4 describes, in one call."""
    return parse_body(raw_body, honoured=markers_honoured(lookup, comment))
