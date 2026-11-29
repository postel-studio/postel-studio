"""PRP pagination: cursor codec + page slicing — doc 17 §3, G01 D8.

``Page`` itself lives in :mod:`postel_studio.remote.types` (doc 17 §2). This module owns the cursor
*contract*:

- a cursor is an **opaque string** (``Cursor = str``) — callers only pass back what they received;
- it is **bound to the query that produced it** (op + parameter fingerprint), because a remote
  platform that receives the wrong cursor happily serves a different window, which is the worst kind
  of silent error;
- malformed / foreign / version-mismatched cursors raise ``RemoteError(conflict)`` so the client
  restarts from the first page instead of trusting a wrong window;
- encoding is deterministic (same query + offset → same cursor), so contract tests are repeatable.

The base64url payload is a *convention for adapters*, not an external protocol: G02/G06 may use
these helpers or roll their own cursor format — the contract suite only depends on the four
semantics above (D8).
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Sequence
from typing import Final

from postel_studio.remote.errors import RemoteError, RemoteErrorKind
from postel_studio.remote.types import Page

#: An opaque pagination cursor. Never parsed by callers (D8).
Cursor = str

#: Cursor format version. Bumping it makes every outstanding cursor a ``conflict`` on decode, which
#: is what we want when the paging semantics change.
CURSOR_VERSION: Final = "1"
_PREFIX: Final = "prp"
_SEPARATOR: Final = "|"


def _canonical(value: object) -> str:
    """Stable text for a parameter value (enums use their value, ``None`` gets a marker)."""
    if value is None:
        return "\x00none"
    return str(value)


def query_fingerprint(op: str, **params: object) -> str:
    """Short stable fingerprint of ``(op, params)`` — a cursor is only valid for one of these.

    Deterministic by construction: keyword names are sorted, values are stringified canonically, so
    two adapters (or two test runs) computing the fingerprint of the same query get the same string.
    """
    if not op:
        raise ValueError("query_fingerprint needs a non-empty operation name")
    parts = [op, *(f"{name}={_canonical(params[name])}" for name in sorted(params))]
    digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
    return digest[:16]


def encode_cursor(query: str, offset: int) -> str:
    """Encode ``(query fingerprint, offset)`` into an opaque cursor."""
    if not query:
        raise ValueError("cursor needs a query fingerprint")
    if offset < 0:
        raise ValueError(f"cursor offset must be >= 0, got {offset}")
    payload = f"{_PREFIX}/{CURSOR_VERSION}{_SEPARATOR}{query}{_SEPARATOR}{offset}"
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(cursor: Cursor) -> tuple[str, int]:
    """Decode a cursor back to ``(query fingerprint, offset)``.

    Raises ``RemoteError(conflict)`` for anything this codec did not produce: garbage, another
    adapter's format, another version, or a negative offset. That is a deliberate mapping — the
    caller's recovery (restart from page one) is identical for all of them and none of them is a
    platform fault (D8).
    """
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as exc:
        raise _bad_cursor("cursor is not valid base64url") from exc
    # The payload is ``prp/<version>|<query>|<offset>``; split from the left so a query containing
    # the separator could never be produced (the fingerprint is hex), and fail closed if it does.
    head, separator, rest = raw.partition(_SEPARATOR)
    prefix, separator2, version = head.partition("/")
    query, separator3, offset_text = rest.partition(_SEPARATOR)
    if not separator or not separator2 or not separator3 or prefix != _PREFIX:
        raise _bad_cursor("cursor has an unknown shape")
    if version != CURSOR_VERSION:
        raise _bad_cursor(f"cursor version {version!r} is not {CURSOR_VERSION!r}")
    if not query or not offset_text.isdigit():
        raise _bad_cursor("cursor payload is not (query, offset)")
    return query, int(offset_text)


def _bad_cursor(reason: str) -> RemoteError:
    return RemoteError(
        RemoteErrorKind.CONFLICT,
        f"{reason}; restart from the first page",
        op="decode_cursor",
    )


def resolve_offset(cursor: Cursor | None, *, query: str) -> int:
    """Where does this page start? ``None`` = first page; a foreign cursor = ``conflict``.

    This is the one call an adapter needs at the top of a paginated operation: it decodes the
    cursor and verifies it belongs to the query being asked now (D8's query binding).
    """
    if cursor is None:
        return 0
    decoded_query, offset = decode_cursor(cursor)
    if decoded_query != query:
        raise RemoteError(
            RemoteErrorKind.CONFLICT,
            "cursor belongs to a different query; restart from the first page",
            op="resolve_offset",
        )
    return offset


def page_of[T](items: Sequence[T], *, query: str, offset: int, page_size: int) -> Page[T]:
    """Slice ``items`` into one deterministic page and compute the next cursor.

    Out-of-range offsets yield an empty last page rather than an error: a result set can shrink
    between pages, and "nothing left" is the honest answer there.
    """
    if page_size < 1:
        raise ValueError(f"page_size must be >= 1, got {page_size}")
    if offset < 0:
        raise ValueError(f"offset must be >= 0, got {offset}")
    window = tuple(items[offset : offset + page_size])
    next_offset = offset + len(window)
    next_cursor = encode_cursor(query, next_offset) if next_offset < len(items) else None
    return Page(items=window, next_cursor=next_cursor)
