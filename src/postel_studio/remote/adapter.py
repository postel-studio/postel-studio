"""The ``RemoteAdapter`` interface — doc 17 §3.

This Protocol is the whole seam: the app core talks to PRP (normalised types + these operations) and
never to a platform API (17 §1). GitHub, the local git adapter and any future Gitee/GitCode adapter
are implementations of *this* interface, which is why G07's conformance suite can run the same tests
against all of them.

Read operations are unconditional (every adapter can read). Write operations are **capability
gated** (D11): an adapter that cannot do something does not get called and silently do nothing — it
advertises fewer capabilities, and the call raises ``forbidden``. That is also how G04 expresses
U31's deferred ``submitReview``: GitHub simply does not declare the ``review`` capability.

Signature notes (all rulings are in ``docs/design/issues/G01-prp-adapter.md``):

- ``listComments`` / ``listReviews`` take no cursor: doc 17 §3 gives them none, so they return
  complete tuples (D9). The three paginated lists take a ``Cursor | None`` and return ``Page[T]``.
- ``getTree`` returns a recursive flat tuple (D6).
- ``postComment`` takes a :class:`MarkerEnvelope` that the adapter only uses to find an existing
  comment on retry; it never parses or serialises markers (D3/G05).
"""

from __future__ import annotations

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
    ReviewEvent,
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
        "submit_review": Capability.REVIEW,
    }
)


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
    """PRP adapter as declared by doc 17 §3 (12 read + 3 write operations).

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

    # -- write operations (doc 17 §3, capability-gated) -------------------------------------------
    def post_comment(self, number: int, body: str, marker_envelope: MarkerEnvelope) -> Comment:
        """Post ``body`` verbatim and return the created comment (17 §4: idempotent per marker)."""
        ...

    def create_pull_request(self, params: CreatePullRequestInput) -> PullRequest:
        """Open a pull request; a duplicate head/base pair is ``conflict`` (D7)."""
        ...

    def submit_review(self, number: int, event: ReviewEvent, body: str) -> Review:
        """Submit a review; requires the ``review`` capability (D11, U31)."""
        ...


__all__ = [
    "READ_OPS",
    "WRITE_OPS",
    "WRITE_OP_CAPABILITY",
    "RemoteAdapter",
    "require_capability",
]
