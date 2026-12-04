"""The ``RemoteAdapter`` interface — doc 17 §3.

This Protocol is the whole seam: the app core talks to PRP (normalised types + these operations) and
never to a platform API (17 §1). GitHub, the local git adapter and any future Gitee/GitCode adapter
are implementations of *this* interface, which is why G07's conformance suite can run the same tests
against all of them.

Read operations are unconditional (every adapter can read). Write operations are **capability
gated** (D11): an adapter that cannot do something does not get called and silently do nothing — it
advertises fewer capabilities, and the call raises ``forbidden``. That is also how G04 expresses
U31's deferred ``submitReview``: GitHub simply does not declare the ``review`` capability.

G08 adds the one **optional read**: ``list_forks`` is capability gated on ``forks_read`` (D5 there).
The 12 universal reads keep degrading honestly to an empty page / ``not_found``; forks are different
because a local repository cannot observe a fork relationship at all, so ``[]`` would be a claim it
cannot make. ``OPTIONAL_READ_OPS`` is the fact source for that class, mirroring
``WRITE_OP_CAPABILITY``.

Signature notes (all rulings are in ``docs/design/issues/G01-prp-adapter.md``):

- ``listComments`` / ``listReviews`` take no cursor: doc 17 §3 gives them none, so they return
  complete tuples (D9). The three paginated lists take a ``Cursor | None`` and return ``Page[T]``.
- ``getTree`` returns a recursive flat tuple (D6).
- ``postComment`` takes a :class:`MarkerEnvelope` whose ``marker`` is the body's leading token; the
  adapter derives the **attempt-scoped** prefix from the body (V08: the Bot's marker now carries an
  optional attempt id, doc 14 §2.1) and never parses or re-serialises the rest of the body
  (D3/G05).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Protocol

from postel_studio.remote.errors import RemoteError, RemoteErrorKind
from postel_studio.remote.pagination import Cursor
from postel_studio.remote.types import (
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
    RepoRef,
    Review,
    ReviewSubmission,
    TreeEntry,
)

#: The read operations of doc 17 §3, in documentation order. Exported so tests and (later) the MCP
#: tool surface enumerate the same list instead of hand-copying it.
READ_OPS: Final[tuple[str, ...]] = (
    "get_repo",
    "list_refs",
    "get_tree",
    "get_file",
    "get_readme",
    "list_commits",
    "list_pull_requests",
    "get_pull_request",
    "list_comments",
    "list_issues",
    "get_issue",
    "list_reviews",
    "list_forks",
)

#: The write operations of doc 17 §3. All three are capability gated (D11).
WRITE_OPS: Final[tuple[str, ...]] = (
    "post_comment",
    "create_pull_request",
    "submit_review",
)

#: Write operation → the capability that unlocks it. **The** fact source for gating: adapters call
#: :func:`require_capability` with this mapping, so a new write op cannot ship ungated by accident.
WRITE_OP_CAPABILITY: Final[Mapping[str, Capability]] = MappingProxyType(
    {
        "post_comment": Capability.COMMENT,
        "create_pull_request": Capability.PULL_REQUEST,
        "submit_review": Capability.REVIEW_WRITE,
    }
)

#: Optional-read operation → the capability that unlocks it (G08 D5). The 12 universal reads are
#: **not** in here: they degrade honestly (empty page / ``not_found``) on every adapter. An
#: optional read is one whose empty answer would be a factual claim the adapter cannot make (a
#: local repository has no fork relationship, so ``[]`` would be an invented "0 forks"), and the
#: honest answer to a question you cannot answer is a typed refusal, not silence or zero.
OPTIONAL_READ_OPS: Final[Mapping[str, Capability]] = MappingProxyType(
    {"list_forks": Capability.FORKS_READ}
)

#: The bot header's idempotency prefix: the frozen ``<postel-b-ULID>`` plus V08's optional attempt
#: suffix (doc 14 §2.1). Mirrors :data:`postel_studio.markers.tokens.MARKER_RE`; it is duplicated
#: here because ``remote/types.py`` and this seam must stay importable without the marker package
#: (02-layers: PRP is IO-free and does not depend on the marker package).
IDEMPOTENCY_PREFIX_RE: Final = re.compile(
    r"<postel-b-[0-9A-HJKMNP-TV-Z]{26}(?:-[0-9A-HJKMNP-TV-Z]{26})?>"
)


def idempotency_prefix(body: str, marker: str) -> str:
    """The prefix of ``body`` that identifies **this attempt** (V08, doc 14 §2.1).

    ``marker`` is the caller's hint — normally ``MessageDoc.body_marker()``, i.e. exactly the
    body's leading token. The body wins: when it starts with an attempt-scoped
    ``<postel-b-BOT-ATTEMPT>`` while the caller handed the Bot-only ``<postel-b-BOT>``, the suffix
    is part of the key. Without that, every attempt by one Bot would share a key and a new comment
    would be silently suppressed by the previous one (the Q02 G1 functional half).

    A caller that hands the **frozen Bot-only** marker for an attempt-scoped body (the two differ
    only by the ``-ATTEMPT`` suffix inside the tag) is recognised too, so the old envelope shape
    cannot re-create the per-Bot collision. An empty/absent hint keeps the documented "no
    idempotency key, no retry" behaviour: a human comment is not deduplicated.
    """
    if not marker:
        return marker
    match = IDEMPOTENCY_PREFIX_RE.match(body)
    if match is None:
        return marker
    prefix = match.group(0)
    if prefix.startswith(marker):
        return prefix
    # `<postel-b-ULID>` handed for a `<postel-b-ULID-ATTEMPT>` body: the suffix is the key.
    if marker.endswith(">") and prefix.startswith(marker[:-1] + "-"):
        return prefix
    return marker


def require_capability(capabilities: Capabilities, needed: Capability, *, op: str) -> None:
    """Raise ``forbidden`` when the adapter does not advertise ``needed`` (D11).

    Deliberately a hard error rather than a ``False`` return: a caller that ignores a boolean
    ends up posting nothing and reporting success, which is exactly the silent-success class of
    bug this seam exists to prevent.
    """
    if needed not in capabilities:
        raise RemoteError(
            RemoteErrorKind.FORBIDDEN,
            f"{op} is not available on this adapter (missing the {needed.value} capability)",
            op=op,
        )


class RemoteAdapter(Protocol):
    """PRP adapter as declared by doc 17 §3 (13 read + 3 write operations).

    ``list_forks`` is the one optional read (``forks_read``, G08 D5); the other 12 reads are
    unconditional.
    Implementations must be safe to call repeatedly and must never render or normalise raw bodies
    (D3). Every failure is a :class:`postel_studio.remote.errors.RemoteError`.
    """

    def capabilities(self) -> Capabilities:
        """Capability flags this adapter actually implements (17 §3, D11)."""
        ...

    # -- read operations (doc 17 §3, all adapters) ------------------------------------------------
    def get_repo(self) -> RepoRef:
        """The bound repository, including its capability flags."""
        ...

    def list_refs(self) -> tuple[Ref, ...]:
        """Branches and tags (``Ref.name`` / ``Ref.sha`` / ``Ref.kind``)."""
        ...

    def get_tree(self, ref: str) -> tuple[TreeEntry, ...]:
        """Every tree entry under ``ref`` as a recursive flat tuple (D6)."""
        ...

    def get_file(self, ref: str, path: str) -> FileContent:
        """A single file's text at ``ref`` (D2's ``FileContent``; text only)."""
        ...

    def get_readme(self, ref: str) -> Readme:
        """The repository README at ``ref``; ``not_found`` when there is none."""
        ...

    def list_commits(self, ref: str, page: Cursor | None = None) -> Page[Commit]:
        """Commits reachable from ``ref``, newest first, cursor-paginated (D8)."""
        ...

    def list_pull_requests(
        self, state: PullRequestState | None = None, page: Cursor | None = None
    ) -> Page[PullRequest]:
        """Pull requests, newest number first; ``state=None`` means every state (D10)."""
        ...

    def get_pull_request(self, number: int) -> PullRequest:
        """One pull request by its platform number (D5)."""
        ...

    def list_comments(self, number: int) -> tuple[Comment, ...]:
        """Every comment on a pull request, raw bodies intact (D3/D9)."""
        ...

    def list_issues(
        self, state: IssueState | None = None, page: Cursor | None = None
    ) -> Page[Issue]:
        """Issues, newest number first; ``state=None`` means every state (D10)."""
        ...

    def get_issue(self, number: int) -> Issue:
        """One issue by its platform number (D5)."""
        ...

    def list_reviews(self, number: int) -> tuple[Review, ...]:
        """Every review on a pull request (D9)."""
        ...

    def list_forks(self, page: Cursor | None = None) -> Page[ForkSummary]:
        """Forks of the bound repository, cursor-paginated (G08 D1/D2).

        **Optional read**: requires the ``forks_read`` capability (G08 D5). An adapter that cannot
        observe the fork relationship raises ``forbidden`` instead of returning an empty page —
        "no forks" is a claim a local git repository cannot make.
        """
        ...

    # -- write operations (doc 17 §3, capability-gated) -------------------------------------------
    def post_comment(self, number: int, body: str, marker_envelope: MarkerEnvelope) -> Comment:
        """Post ``body`` verbatim and return the created comment (17 §4: idempotent per marker)."""
        ...

    def create_pull_request(self, params: CreatePullRequestInput) -> PullRequest:
        """Open a pull request; a duplicate head/base pair is ``conflict`` (D7)."""
        ...

    def submit_review(self, number: int, review: ReviewSubmission) -> Review:
        """Submit a review; requires the ``review`` (``review_write``) capability (D11, U31).

        ``review.body`` is sent verbatim: the caller appended the Bot's marker, the adapter carries
        the text and never edits it (G08 D6). A transport failure is ambiguous — GitHub has no
        dedupe key for a review — so it is ``network`` and never retried automatically (G08 D7).
        """
        ...


__all__ = [
    "IDEMPOTENCY_PREFIX_RE",
    "OPTIONAL_READ_OPS",
    "READ_OPS",
    "WRITE_OPS",
    "WRITE_OP_CAPABILITY",
    "RemoteAdapter",
    "idempotency_prefix",
    "require_capability",
]
