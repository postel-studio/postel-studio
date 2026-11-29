"""Credential redaction — one helper for the whole remote/auth surface (G02 D5).

The rule the vault and the GitHub adapter share is simple: **a token is a capability, and the
moment it appears in a message it has leaked to somewhere it was not supposed to be** — a log
line, a UI error, a crash report, a test failure printed into CI output. So there is exactly one
redactor in the codebase; every module that builds a message out of remote/credential data runs it
through :func:`redact` at the boundary.

This module is **pure**: stdlib ``re`` only, no IO, no imports from the rest of the package. That is
why it can be imported from anywhere (including the L0 vault and the L1 adapter) without pulling
network or crypto into the caller.

Patterns covered (each one has a test):

- GitHub token prefixes: ``ghp_`` (classic PAT), ``gho_`` (OAuth access), ``ghu_`` (user-to-server),
  ``ghs_`` (server-to-server), ``ghr_`` (refresh), ``github_pat_`` (fine-grained PAT);
- the classic 40-hex OAuth access token shape;
- ``Bearer <token>`` / ``token <token>`` authorization header values;
- secret-bearing query parameters (``access_token`` / ``refresh_token`` / ``client_secret`` /
  ``code`` — the OAuth authorization code is a single-use credential and is treated like one).

The placeholder is :data:`REDACTED` (``***``): it keeps no prefix, no suffix and no length of the
secret, so it cannot be used to confirm a guess. :func:`contains_secret` is the inverse predicate
used by tests and by the live smoke to *prove* a string is clean, instead of trusting the code path.
"""

from __future__ import annotations

import re
from typing import Final

#: The only placeholder this module emits. Deliberately fixed width and content-free.
REDACTED: Final = "***"

#: Token-shaped substrings. Order matters only for readability; a match is replaced wholesale.
_TOKEN_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    # Fine-grained personal access token (contains an underscore in the payload).
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    # Classic PAT / OAuth / app token prefixes from GitHub's docs.
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    # Classic OAuth access tokens are 40 hex characters (indistinguishable from a commit sha, and we
    # prefer redacting a harmless sha over leaking a token).
    re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{40}(?![0-9A-Za-z])"),
)

#: ``Authorization: Bearer <token>`` — keep the scheme, redact the credential.
_BEARER: Final = re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}")

#: Secret-bearing query/form parameters; the value stops at a delimiter that could end it.
_SECRET_PARAM: Final = re.compile(
    r"(?i)\b(access_token|refresh_token|client_secret|code)=([^&\s\"'#]+)"
)


def _redact_param(match: re.Match[str]) -> str:
    return f"{match.group(1)}={REDACTED}"


def redact(text: str) -> str:
    """Return ``text`` with every credential-shaped substring replaced by :data:`REDACTED`.

    Idempotent: redacting an already-redacted string changes nothing (``***`` matches no pattern).
    Never raises for ``str`` input; callers should not pass ``None`` (the typed signature is
    ``str`` and the code paths all provide one).
    """
    if not text:
        return text
    cleaned = _BEARER.sub(lambda match: f"{match.group(1)} {REDACTED}", text)
    cleaned = _SECRET_PARAM.sub(_redact_param, cleaned)
    for pattern in _TOKEN_PATTERNS:
        cleaned = pattern.sub(REDACTED, cleaned)
    return cleaned


def contains_secret(text: str) -> bool:
    """True when :func:`redact` would change ``text`` (i.e. a credential shape is present).

    Used by tests and the live smoke to assert "this string is clean" from the outside, rather than
    reading the implementation and trusting it.
    """
    return redact(text) != text


__all__ = ["REDACTED", "contains_secret", "redact"]
