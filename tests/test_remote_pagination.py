"""G01: cursor semantics and page slicing (D8) — the part with the most silent-error potential.

A wrong pagination contract does not crash: it silently shows a different window. So the tests pin
every state from the spec's boundary matrix: first / middle / last page, empty result, a cursor that
belongs to another query, a malformed cursor, a version mismatch, and determinism of the encoding.
"""

from __future__ import annotations

import base64

import pytest

from postel_studio.remote import (
    CURSOR_VERSION,
    Cursor,
    Page,
    RemoteError,
    RemoteErrorKind,
    decode_cursor,
    encode_cursor,
    page_of,
    query_fingerprint,
    resolve_offset,
)


def test_cursor_round_trip() -> None:
    cursor = encode_cursor("abc123", 4)
    assert decode_cursor(cursor) == ("abc123", 4)


def test_cursor_is_deterministic() -> None:
    """Same query + offset → same cursor. Contract tests rely on this; so do retries."""
    assert encode_cursor("q", 2) == encode_cursor("q", 2)
    assert encode_cursor("q", 2) != encode_cursor("q", 3)
    assert encode_cursor("q1", 2) != encode_cursor("q2", 2)


def test_cursor_is_opaque_text() -> None:
    """Callers must not be able to read the offset out of it (D8: opaque string)."""
    cursor = encode_cursor("q", 7)
    assert isinstance(cursor, str)
    assert "|" not in cursor
    assert " " not in cursor
    assert cursor.isascii()


@pytest.mark.parametrize(
    "cursor",
    [
        "",
        "not base64 at all!!",
        base64.urlsafe_b64encode(b"garbage").decode().rstrip("="),
        base64.urlsafe_b64encode(b"prp/9|query|0").decode().rstrip("="),
        base64.urlsafe_b64encode(b"prp/1|query|-1").decode().rstrip("="),
        base64.urlsafe_b64encode(b"prp/1|query|not-a-number").decode().rstrip("="),
        base64.urlsafe_b64encode(b"prp/1||0").decode().rstrip("="),
    ],
    ids=[
        "empty",
        "garbage",
        "unknown-shape",
        "wrong-version",
        "negative",
        "non-numeric",
        "no-query",
    ],
)
def test_malformed_cursor_is_conflict(cursor: str) -> None:
    """D8: malformed / foreign / version-mismatched cursors all map to one recovery (restart)."""
    with pytest.raises(RemoteError) as caught:
        decode_cursor(cursor)
    assert caught.value.kind is RemoteErrorKind.CONFLICT


def test_cursor_version_is_pinned() -> None:
    assert CURSOR_VERSION == "1"
    payload = base64.urlsafe_b64encode(b"prp/1|q|0").decode().rstrip("=")
    assert decode_cursor(payload) == ("q", 0)
    assert decode_cursor(encode_cursor("q", 0)).__class__ is tuple


def test_resolve_offset_first_page_and_round_trip() -> None:
    assert resolve_offset(None, query="q") == 0
    assert resolve_offset(encode_cursor("q", 6), query="q") == 6


def test_resolve_offset_rejects_a_foreign_cursor() -> None:
    """D8's query binding: the worst failure is serving a different window as if it were yours."""
    cursor = encode_cursor(query_fingerprint("list_commits", ref="main"), 2)
    with pytest.raises(RemoteError) as caught:
        resolve_offset(cursor, query=query_fingerprint("list_commits", ref="other"))
    assert caught.value.kind is RemoteErrorKind.CONFLICT


def test_query_fingerprint_is_stable_and_param_order_independent() -> None:
    first = query_fingerprint("list_issues", state="open", page_size=2)
    second = query_fingerprint("list_issues", page_size=2, state="open")
    assert first == second
    assert first != query_fingerprint("list_issues", state="closed")
    assert first != query_fingerprint("list_commits", state="open")


def test_query_fingerprint_distinguishes_none_from_a_string() -> None:
    assert query_fingerprint("op", state=None) != query_fingerprint("op", state="None")


def test_page_of_first_middle_last() -> None:
    items = ["a", "b", "c", "d", "e"]
    first = page_of(items, query="q", offset=0, page_size=2)
    assert first.items == ("a", "b")
    assert first.next_cursor is not None
    middle = page_of(items, query="q", offset=2, page_size=2)
    assert middle.items == ("c", "d")
    assert middle.next_cursor is not None
    last = page_of(items, query="q", offset=4, page_size=2)
    assert last.items == ("e",)
    assert last.next_cursor is None
    assert last.has_more is False


def test_page_of_exact_multiple_has_no_trailing_empty_page() -> None:
    page = page_of(["a", "b", "c", "d"], query="q", offset=2, page_size=2)
    assert page.items == ("c", "d")
    assert page.next_cursor is None


def test_page_of_empty_and_out_of_range_offset() -> None:
    """A result set can shrink between pages: "nothing left" is an empty last page, not an error."""
    assert page_of([], query="q", offset=0, page_size=2) == Page(items=(), next_cursor=None)
    assert page_of(["a"], query="q", offset=9, page_size=2) == Page(items=(), next_cursor=None)


def test_page_of_validates_arguments() -> None:
    with pytest.raises(ValueError, match="page_size"):
        page_of([], query="q", offset=0, page_size=0)
    with pytest.raises(ValueError, match="offset"):
        page_of([], query="q", offset=-1, page_size=2)


def test_encode_cursor_validates_arguments() -> None:
    with pytest.raises(ValueError, match="query"):
        encode_cursor("", 0)
    with pytest.raises(ValueError, match="offset"):
        encode_cursor("q", -1)


def test_cursor_positional_alias() -> None:
    """``Cursor`` is a plain string alias, not a wrapper: cursors travel in frames unchanged."""
    cursor: Cursor = encode_cursor("q", 0)
    assert isinstance(cursor, str)
