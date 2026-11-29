"""G01: the error taxonomy is closed and its projection uses only documented codes (D7).

Two reconciliations, both against the documents rather than against a hand-copied constant:

- doc 17 §3's sentence is the **taxonomy**: ``auth | forbidden | not_found | conflict |
  rate_limited | network | platform`` — no more, no fewer;
- doc 07 §1.3's table is the **code set**: every projected code must already be in it (09 §2.2
  forbids new codes). ``api/errors.ERROR_TEXT`` is cross-checked too, because it is the app's single
  source of code → user text.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from postel_studio.api import errors as app_errors
from postel_studio.remote import (
    APP_ERROR_CODE,
    ERROR_KINDS,
    RETRYABLE_KINDS,
    RemoteError,
    RemoteErrorKind,
    app_code_for,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DOC17 = REPO_ROOT / "docs" / "design" / "17-remote-protocol.md"
DOC07 = REPO_ROOT / "docs" / "design" / "07-api-contract.md"


def _documented_kinds() -> set[str]:
    """The taxonomy sentence in doc 17 §3."""
    text = DOC17.read_text(encoding="utf-8")
    match = re.search(r"Errors normalise to `([^`]+)`", text)
    assert match is not None, "doc 17 §3 no longer states the normalised error kinds"
    return {part.strip() for part in match.group(1).split("|")}


def _documented_app_codes() -> set[str]:
    """The frame error-code table of doc 07 §1.3 (process-start codes live in another table)."""
    text = DOC07.read_text(encoding="utf-8")
    section = text.split("#### 进程启动错误码", 1)[0].split("### 1.3 错误码", 1)[1]
    return set(re.findall(r"^\| `([A-Z][A-Z_]+)` \|", section, re.MULTILINE))


def test_taxonomy_matches_doc17() -> None:
    """验收 3: exactly the seven documented kinds, in the documented order."""
    assert [kind.value for kind in ERROR_KINDS] == [
        "auth",
        "forbidden",
        "not_found",
        "conflict",
        "rate_limited",
        "network",
        "platform",
    ]
    assert {kind.value for kind in ERROR_KINDS} == _documented_kinds()
    assert set(RemoteErrorKind) == set(ERROR_KINDS)


def test_every_kind_maps_to_a_documented_app_code() -> None:
    """D7: the projection is total and uses only codes that already exist in 07 §1.3."""
    documented_codes = _documented_app_codes()
    assert set(APP_ERROR_CODE) == set(RemoteErrorKind), "a kind has no projection"
    projected = set(APP_ERROR_CODE.values())
    assert projected <= documented_codes, (
        f"invented code(s): {sorted(projected - documented_codes)}"
    )
    assert projected <= set(app_errors.DOCUMENTED_CODES), "code missing from api.errors.ERROR_TEXT"


def test_the_projection_is_deliberately_not_injective() -> None:
    """D7's cost is pinned: ``auth`` and ``forbidden`` collapse onto one code on purpose.

    If someone "fixes" this by inventing a code, the test above fails; if someone changes the
    collapse without updating the spec, this one fails.
    """
    assert APP_ERROR_CODE[RemoteErrorKind.AUTH] == app_code_for(RemoteErrorKind.FORBIDDEN)
    assert APP_ERROR_CODE[RemoteErrorKind.AUTH] == "PERMISSION_DENIED"
    assert len(set(APP_ERROR_CODE.values())) == 6


def test_retry_after_only_on_rate_limited() -> None:
    """D7 invariant: ``rate_limited`` always carries the hint, every other kind never does."""
    for kind in RemoteErrorKind:
        if kind is RemoteErrorKind.RATE_LIMITED:
            continue
        error = RemoteError(kind, "boom")
        assert error.retry_after is None
        with pytest.raises(ValueError, match="rate_limited"):
            RemoteError(kind, "boom", retry_after=3.0)
    limited = RemoteError(RemoteErrorKind.RATE_LIMITED, "slow down", retry_after=30)
    assert limited.retry_after == 30.0
    with pytest.raises(ValueError, match="retry_after"):
        RemoteError(RemoteErrorKind.RATE_LIMITED, "slow down")
    for invalid in (0, -1, 0.0):
        with pytest.raises(ValueError, match="positive"):
            RemoteError(RemoteErrorKind.RATE_LIMITED, "slow down", retry_after=invalid)


def test_unknown_kind_is_rejected() -> None:
    """The taxonomy is closed at construction: no adapter can smuggle in an eighth kind."""
    with pytest.raises(ValueError, match="unknown remote error kind"):
        RemoteError("timeout", "gateway timeout")


def test_message_must_be_a_non_empty_string() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        RemoteError(RemoteErrorKind.NETWORK, "")
    with pytest.raises(ValueError, match="non-empty"):
        RemoteError(RemoteErrorKind.NETWORK, "   ")


def test_retryable_kinds_are_exactly_rate_limit_and_network() -> None:
    """D7: automatic retry is opt-in per kind; ``platform`` is deliberately excluded."""
    assert {RemoteErrorKind.RATE_LIMITED, RemoteErrorKind.NETWORK} == RETRYABLE_KINDS
    for kind in RemoteErrorKind:
        error = RemoteError(
            kind, "x", retry_after=1.0 if kind is RemoteErrorKind.RATE_LIMITED else None
        )
        assert error.retryable is (kind in RETRYABLE_KINDS)


def test_error_is_an_exception_with_stable_fields() -> None:
    error = RemoteError(RemoteErrorKind.NOT_FOUND, "no such PR", op="get_pull_request")
    assert isinstance(error, Exception)
    assert error.kind is RemoteErrorKind.NOT_FOUND
    assert error.message == "no such PR"
    assert error.op == "get_pull_request"
    assert error.app_code == "REPO_NOT_BOUND"
    assert "not_found" in str(error)
    assert "get_pull_request" in str(error)


@pytest.mark.parametrize("kind", sorted(RemoteErrorKind, key=str))
def test_app_code_for_accepts_strings_and_members(kind: RemoteErrorKind) -> None:
    assert app_code_for(kind) == app_code_for(kind.value) == APP_ERROR_CODE[kind]
