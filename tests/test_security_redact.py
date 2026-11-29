"""G02 D5: the one redaction helper — every credential shape is removed at the boundary.

These are unit tests of the pure helper. The *behavioural* proof that it is applied lives with the
callers (``test_github_adapter.py::test_error_messages_never_contain_the_token`` and
``test_github_service.py::test_status_and_errors_never_contain_the_token``), and the 09 §2.1 reverse
injection in ``tests/test_reverse_checks.py`` proves those tests are load-bearing.
"""

from __future__ import annotations

import pytest

from postel_studio.security.redact import REDACTED, contains_secret, redact

TOKEN_SHAPES = [
    "ghp_" + "A" * 36,
    "gho_" + "b" * 36,
    "ghu_" + "c" * 36,
    "ghs_" + "d" * 36,
    "ghr_" + "e" * 36,
    "github_pat_" + "f" * 36 + "_" + "g" * 30,
    "0123456789abcdef0123456789abcdef01234567",
]


@pytest.mark.parametrize("secret", TOKEN_SHAPES, ids=lambda value: value[:8])
def test_every_github_token_shape_is_redacted(secret: str) -> None:
    cleaned = redact(f"request failed while using {secret} for auth")
    assert cleaned == f"request failed while using {REDACTED} for auth"
    assert secret not in cleaned
    assert not contains_secret(cleaned)


def test_bearer_header_keeps_the_scheme_and_drops_the_credential() -> None:
    cleaned = redact("Authorization: Bearer abcdefghijklmnop1234567890")
    assert cleaned == f"Authorization: Bearer {REDACTED}"
    assert "abcdefghijklmnop1234567890" not in cleaned


@pytest.mark.parametrize("parameter", ["access_token", "refresh_token", "client_secret", "code"])
def test_secret_query_parameters_are_redacted(parameter: str) -> None:
    cleaned = redact(f"https://example.invalid/cb?{parameter}=supersecret&other=kept")
    assert cleaned == f"https://example.invalid/cb?{parameter}={REDACTED}&other=kept"


def test_plain_text_is_unchanged_and_redaction_is_idempotent() -> None:
    plain = "the commit 1234abcd is not a token and nothing here should change"
    assert redact(plain) == plain
    assert not contains_secret(plain)
    once = redact("ghp_" + "A" * 36)
    assert once == REDACTED
    assert redact(once) == once


def test_two_adjacent_secrets_are_both_redacted() -> None:
    first = "ghp_" + "A" * 36
    second = "gho_" + "B" * 36
    cleaned = redact(first + " " + second)
    assert cleaned == f"{REDACTED} {REDACTED}"


def test_placeholder_keeps_no_prefix_suffix_or_length_of_the_secret() -> None:
    secret = "ghp_" + "Z" * 36
    cleaned = redact(secret)
    assert cleaned == "***"
    assert "ghp" not in cleaned
    assert "Z" not in cleaned


def test_contains_secret_agrees_with_redact() -> None:
    for secret in TOKEN_SHAPES:
        assert contains_secret(secret)
        assert not contains_secret(redact(secret))
    assert not contains_secret("")
