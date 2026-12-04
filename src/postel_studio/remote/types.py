"""PRP (Postel Remote Protocol) normalised domain types — doc 17 §2.

**Why this module exists**: the app core must never see a GitHub-shaped object. GitHub's REST
payloads leak pagination, HTML rendering, fork semantics and platform ids into every caller; the
same happens again for Gitee/GitCode. PRP is the single normalised vocabulary between the app and
*any* remote platform (17 §1), so this module is pure data: no IO, no imports from the rest of the
package, nothing that can fail.

Three rules the types encode (and the contract tests enforce):

1. **Raw text is not rendered.** ``Comment`` keeps the platform body untouched (``raw_body``);
   markers (``<postel-…>``, doc 14) only exist in raw bodies, so any rendering here would destroy
   the identity evidence. ``body`` is an alias of ``raw_body`` (G01 D3), never a second field.
2. **The adapter owns the platform.** Ids are opaque strings (D5); numbers are ints because they are
   the addressing key; timestamps are ISO-8601 UTC strings (D4) because platforms disagree and
   frames carry strings anyway.
3. **Field sets match doc 17 §2 exactly** (D1: snake_case here, camelCase only at the frame
   boundary). ``tests/test_remote_types.py`` parses doc 17 and reconciles field names, so a rename
   in either place fails a test instead of drifting silently.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Self


class Capability(StrEnum):
    """What an adapter is allowed to do (17 §2). Values are the document's literals.

    G08 adds two names:

    - :attr:`FORKS_READ` — a genuinely new literal (``forks_read``) for the first *optional read*
      (G08 D5): an adapter that cannot observe the fork relationship refuses ``list_forks``
      instead of inventing an empty list;
    - :attr:`REVIEW_WRITE` — the M5 plan's name for the review write. It is an **alias of the same
      value** as :attr:`REVIEW`, not a second bit: doc 17 §2 froze ``review`` as the write
      capability and G01 D11 built ``WRITE_OP_CAPABILITY`` on it, so two literals would let a page
      check one flag while an adapter guards the other. ``Capability.REVIEW_WRITE is
      Capability.REVIEW`` is pinned by a test.
    """

    READ = "read"
    COMMENT = "comment"
    PULL_REQUEST = "pull_request"
    REVIEW = "review"
    REVIEW_WRITE = "review"
    FORKS_READ = "forks_read"


#: A set of capability flags. ``RepoRef.capabilities`` carries it so the UI can hide unsupported
#: tabs (17 §1) instead of faking data.
Capabilities = frozenset[Capability]

#: Every adapter must at least read; writes are opt-in per platform (17 §3, D11).
READ_ONLY_CAPABILITIES: Capabilities = frozenset({Capability.READ})


class RefKind(StrEnum):
    """What a ``Ref`` points at. git has exactly these two kinds (17 §2 does not enumerate them)."""

    BRANCH = "branch"
    TAG = "tag"


class TreeEntryType(StrEnum):
    """git tree entry classes (D10)."""

    BLOB = "blob"
    TREE = "tree"
    COMMIT = "commit"


class PullRequestState(StrEnum):
    """``PullRequest.state`` values (D10).

    No ``merged`` member: doc 17 §2's ``PullRequest`` has no merged field, so a merged PR is
    reported as ``closed``. Showing "merged" requires amending 17 first (open question Q2).
    """

    OPEN = "open"
    CLOSED = "closed"


class IssueState(StrEnum):
    """``Issue.state`` values (D10)."""

    OPEN = "open"
    CLOSED = "closed"


class ReviewState(StrEnum):
    """Normalised ``Review.state`` values (D10)."""

    APPROVED = "approved"
    CHANGES_REQUESTED = "changes_requested"
    COMMENTED = "commented"
    PENDING = "pending"
    DISMISSED = "dismissed"


class ReviewEvent(StrEnum):
    """The ``event`` argument of ``submitReview`` (D10), i.e. what the reviewer decided."""

    APPROVE = "approve"
    REQUEST_CHANGES = "request_changes"
    COMMENT = "comment"


@dataclass(frozen=True, slots=True)
class Actor:
    """A platform account (17 §2). ``platform_id`` is opaque and never parsed (D5)."""

    platform_id: str
    login: str
    display_name: str


@dataclass(frozen=True, slots=True)
class RepoRef:
    """A bound remote repository (17 §2): the identity the rest of PRP is addressed against."""

    id: str
    owner: str
    name: str
    default_branch: str
    private: bool
    capabilities: Capabilities


@dataclass(frozen=True, slots=True)
class Ref:
    """A branch or tag (17 §2). ``sha`` is the commit it resolves to."""

    name: str
    sha: str
    kind: RefKind


@dataclass(frozen=True, slots=True)
class TreeEntry:
    """One entry of a repository tree (17 §2).

    ``getTree`` returns a *recursive flat* list of these (D6), so a directory and its children are
    separate entries. ``size`` is ``None`` for ``tree``/``commit`` entries: git has no directory
    size, and inventing one would make two adapters disagree.
    """

    path: str
    mode: str
    type: TreeEntryType
    size: int | None
    sha: str


@dataclass(frozen=True, slots=True)
class Commit:
    """A commit (17 §2; doc 15 §3.2's old name ``CommitSummary`` is superseded, D2)."""

    sha: str
    parents: tuple[str, ...]
    author: Actor
    message: str
    date: str


@dataclass(frozen=True, slots=True)
class Readme:
    """The repository README (17 §2). ``text`` is raw Markdown, never rendered here."""

    path: str
    text: str


@dataclass(frozen=True, slots=True)
class FileContent:
    """A file's text at a ref (D2: doc 17 §2 does not name a ``getFile`` return type).

    Same shape as ``Readme`` on purpose — see open question Q1 about merging the two.
    """

    path: str
    text: str


@dataclass(frozen=True, slots=True)
class ForkSummary:
    """One fork of the bound repository (G08 D2 / doc 17 §2).

    The PRP shape, not GitHub's fork payload: who forked, what the fork is called, when it appeared
    and where a human opens it. ``id`` is the **fork repository's** platform id, opaque like every
    other id (D5). The list is paginated (``Page[ForkSummary]``) because a popular repository's
    fork list is long; ``created_at`` is ISO-8601 UTC (D4) like every other timestamp.
    """

    id: str
    owner: str
    name: str
    url: str
    created_at: str


@dataclass(frozen=True, slots=True)
class PullRequest:
    """A pull request (17 §2).

    ``head`` / ``base`` are ref *names* as the platform reports them (GitHub may include the fork
    owner as ``owner:branch``); ``state`` cannot say "merged" (D10/Q2).
    """

    number: int
    title: str
    body: str
    state: PullRequestState
    draft: bool
    head: str
    base: str
    author: Actor
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class Review:
    """A PR review (17 §2)."""

    id: str
    state: ReviewState
    body: str
    author: Actor
    submitted_at: str


@dataclass(frozen=True, slots=True)
class Issue:
    """An issue (17 §2). Labels are plain strings; the app owns colouring."""

    number: int
    title: str
    body: str
    state: IssueState
    labels: tuple[str, ...]
    author: Actor


@dataclass(frozen=True, slots=True)
class Comment:
    """A PR comment (17 §2) carrying the **raw** platform body.

    ``raw_body`` is byte-for-byte what the platform returned: markers intact, no Markdown
    rendering, no HTML escaping, no newline normalisation (D3, 17 §4/§8). ``body`` is an alias for
    display layers; it must never diverge from ``raw_body``.
    """

    id: str
    raw_body: str
    author: Actor
    created_at: str

    @property
    def body(self) -> str:
        """Display alias of ``raw_body``. Read-only on purpose: two writable copies would drift."""
        return self.raw_body


@dataclass(frozen=True, slots=True)
class MarkerEnvelope:
    """The marker identity of a comment we are about to post (D2, doc 14).

    G05's serialiser produces these tokens; G01 only carries them so an adapter can look the
    comment up again on retry (17 §4 "comment lookup by marker before posting on retry"). The
    adapter treats ``marker`` as a prefix hint: the key it looks for is the body's own
    **attempt-scoped** bot header (V08, doc 14 §2.1), so the same Bot's second comment is not
    mistaken for a retry of its first. The adapter never parses or re-serialises the rest of the
    marker/body.
    """

    marker: str
    mentions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CreatePullRequestInput:
    """The argument object of ``createPullRequest``.

    17 §3 spells it ``{head, base, title, body, draft}``.
    """

    head: str
    base: str
    title: str
    body: str
    draft: bool = False


@dataclass(frozen=True, slots=True)
class ReviewSubmission:
    """The argument object of ``submitReview`` (G08 D3, doc 17 §3).

    ``body`` is **the text the user typed**. The Bot's invisible marker (doc 14 §2) is appended by
    the *caller* before the body reaches the adapter — the adapter carries the body verbatim, it
    never adds, strips or re-serialises a marker (G08 D6). Two fields in one frozen object on
    purpose: positional ``(event, body)`` are both strings and silently swappable, and
    ``create_pull_request`` already takes a params object (G04 D4).
    """

    event: ReviewEvent
    body: str


@dataclass(frozen=True, slots=True)
class Page[T]:
    """One page of a list result (17 §2).

    ``next_cursor is None`` means this is the last page. The cursor is opaque (D8): callers only
    pass it back into the same operation with the same parameters.
    """

    items: tuple[T, ...]
    next_cursor: str | None

    @property
    def has_more(self) -> bool:
        """True when another page exists."""
        return self.next_cursor is not None

    @classmethod
    def empty(cls) -> Self:
        """An empty, last page — what "0 results" looks like without special-casing adapters."""
        return cls(items=(), next_cursor=None)
