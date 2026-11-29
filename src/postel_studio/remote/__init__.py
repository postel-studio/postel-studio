"""PRP (Postel Remote Protocol) — the remote-platform seam (doc 17).

The app core talks PRP, never a platform API. This package is the executable form of that seam:

- :mod:`postel_studio.remote.types` — the normalised domain types of doc 17 §2;
- :mod:`postel_studio.remote.errors` — the closed 7-kind error taxonomy of doc 17 §3 and its
  (deliberately lossy) projection onto the app's frame error codes;
- :mod:`postel_studio.remote.pagination` — ``Page`` cursors and their query binding;
- :mod:`postel_studio.remote.adapter` — the ``RemoteAdapter`` Protocol (12 read + 3 write ops);
- :mod:`postel_studio.remote.fake` — the deterministic in-memory adapter the contract suite runs
  against (imported explicitly by tests; it is a fixture, not part of the production surface).

G01 (this slice) has no caller: it imports no ``api`` / ``web`` / ``storage`` and makes no IO.
G02 wires the first real adapter. Rulings and the acceptance→test map live in
``docs/design/issues/G01-prp-adapter.md``.
"""

from __future__ import annotations

from postel_studio.remote.adapter import (
    READ_OPS,
    WRITE_OP_CAPABILITY,
    WRITE_OPS,
    RemoteAdapter,
    require_capability,
)
from postel_studio.remote.errors import (
    APP_ERROR_CODE,
    ERROR_KINDS,
    RETRYABLE_KINDS,
    RemoteError,
    RemoteErrorKind,
    app_code_for,
)
from postel_studio.remote.pagination import (
    CURSOR_VERSION,
    Cursor,
    decode_cursor,
    encode_cursor,
    page_of,
    query_fingerprint,
    resolve_offset,
)
from postel_studio.remote.types import (
    READ_ONLY_CAPABILITIES,
    Actor,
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
    RefKind,
    RepoRef,
    Review,
    ReviewEvent,
    ReviewState,
    TreeEntry,
    TreeEntryType,
)

__all__ = [
    "APP_ERROR_CODE",
    "CURSOR_VERSION",
    "ERROR_KINDS",
    "READ_ONLY_CAPABILITIES",
    "READ_OPS",
    "RETRYABLE_KINDS",
    "WRITE_OPS",
    "WRITE_OP_CAPABILITY",
    "Actor",
    "Capabilities",
    "Capability",
    "Comment",
    "Commit",
    "CreatePullRequestInput",
    "Cursor",
    "FileContent",
    "Issue",
    "IssueState",
    "MarkerEnvelope",
    "Page",
    "PullRequest",
    "PullRequestState",
    "Readme",
    "Ref",
    "RefKind",
    "RemoteAdapter",
    "RemoteError",
    "RemoteErrorKind",
    "RepoRef",
    "Review",
    "ReviewEvent",
    "ReviewState",
    "TreeEntry",
    "TreeEntryType",
    "app_code_for",
    "decode_cursor",
    "encode_cursor",
    "page_of",
    "query_fingerprint",
    "require_capability",
    "resolve_offset",
]
