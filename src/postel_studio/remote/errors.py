"""PRP normalised error taxonomy — doc 17 §3.

Every adapter failure is normalised into **one of exactly seven kinds** and nothing else: the
taxonomy is closed, so the app has one ``except RemoteError`` seam and never has to know whether a
failure came from GitHub, a local git repository or the network.

The second half of this module is the projection onto the app's frame error codes
(``docs/design/07-api-contract.md`` §1.3). That table is **not injective** on purpose: 07 is
the local kernel's code table and has no remote-specific codes, and 09 §2.2 forbids inventing codes.
``auth``/``forbidden`` therefore share ``PERMISSION_DENIED`` and the PRP kind stays on the
exception, so a later text layer can still say "re-authorise" vs "you lack the rights" (G01 D7).
When G02/G04 wire remotes into WS they either amend 07 §1.3 (same PR, plus
``api/errors.ERROR_TEXT``) or render text from ``kind``; this module never pretends the
projection is lossless.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Final


class RemoteErrorKind(StrEnum):
    """The seven normalised failure kinds of doc 17 §3 (snake_case, verbatim)."""

    AUTH = "auth"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    RATE_LIMITED = "rate_limited"
    NETWORK = "network"
    PLATFORM = "platform"


#: The taxonomy as an ordered tuple: the contract test reconciles it against doc 17 §3's sentence,
#: so adding a kind on one side only fails a test instead of widening the seam silently.
ERROR_KINDS: Final[tuple[RemoteErrorKind, ...]] = (
    RemoteErrorKind.AUTH,
    RemoteErrorKind.FORBIDDEN,
    RemoteErrorKind.NOT_FOUND,
    RemoteErrorKind.CONFLICT,
    RemoteErrorKind.RATE_LIMITED,
    RemoteErrorKind.NETWORK,
    RemoteErrorKind.PLATFORM,
)

#: PRP kind → app frame error code (07 §1.3). Every value must already be in that table — the
#: contract test asserts it against both the document and ``api.errors.ERROR_TEXT`` (D7).
APP_ERROR_CODE: Final[Mapping[RemoteErrorKind, str]] = MappingProxyType(
    {
        RemoteErrorKind.AUTH: "PERMISSION_DENIED",
        RemoteErrorKind.FORBIDDEN: "PERMISSION_DENIED",
        RemoteErrorKind.NOT_FOUND: "REPO_NOT_BOUND",
        RemoteErrorKind.CONFLICT: "ALREADY_EXISTS",
        RemoteErrorKind.RATE_LIMITED: "BUSY",
        RemoteErrorKind.NETWORK: "ADAPTER_UNAVAILABLE",
        RemoteErrorKind.PLATFORM: "INTERNAL",
    }
)

#: Kinds an automatic retry may replay (D7: "retries only for idempotent reads / rate-limited
#: writes", doc 15 §3.2). ``platform`` is deliberately absent: an unknown fault is never replayed.
RETRYABLE_KINDS: Final[frozenset[RemoteErrorKind]] = frozenset(
    {RemoteErrorKind.RATE_LIMITED, RemoteErrorKind.NETWORK}
)


class RemoteError(Exception):
    """A normalised remote failure: kind + human message + optional retry hint.

    Invariants (D7, enforced at construction so no adapter can smuggle a half-valid error):

    - ``kind`` must be one of the seven :class:`RemoteErrorKind` members (a string is coerced, an
      unknown one raises ``ValueError``);
    - ``message`` must be non-empty; it is for logs/debugging, never a condition (07 §1.3) and must
      not carry credentials — redaction happens at the frame boundary (``api/errors.message_safe``);
    - ``retry_after`` is required and positive for ``rate_limited`` and forbidden for every other
      kind, so "wait N seconds" cannot appear on an error the caller should not retry.
    """

    kind: RemoteErrorKind
    message: str
    retry_after: float | None
    op: str | None

    def __init__(
        self,
        kind: RemoteErrorKind | str,
        message: str,
        *,
        retry_after: float | None = None,
        op: str | None = None,
    ) -> None:
        try:
            resolved = RemoteErrorKind(kind)
        except ValueError:
            raise ValueError(
                f"unknown remote error kind {kind!r}; doc 17 §3 allows exactly "
                f"{[member.value for member in ERROR_KINDS]}"
            ) from None
        if not isinstance(message, str) or not message.strip():
            raise ValueError("RemoteError.message must be a non-empty string")
        if resolved is RemoteErrorKind.RATE_LIMITED:
            if retry_after is None:
                raise ValueError("rate_limited carries retry_after (doc 17 §3)")
            if not isinstance(retry_after, (int, float)) or retry_after <= 0:
                raise ValueError(
                    f"rate_limited retry_after must be positive seconds, got {retry_after!r}"
                )
            retry_after = float(retry_after)
        elif retry_after is not None:
            raise ValueError(f"retry_after is only legal on rate_limited, not on {resolved.value}")
        super().__init__(message)
        self.kind = resolved
        self.message = message
        self.retry_after = retry_after
        self.op = op

    @property
    def app_code(self) -> str:
        """The 07 §1.3 frame code this kind projects onto (D7; deliberately lossy)."""
        return APP_ERROR_CODE[self.kind]

    @property
    def retryable(self) -> bool:
        """True when an automatic retry may replay this failure (D7)."""
        return self.kind in RETRYABLE_KINDS

    def __str__(self) -> str:
        prefix = f"{self.op}: " if self.op else ""
        suffix = f" (retry after {self.retry_after:g}s)" if self.retry_after is not None else ""
        return f"{prefix}{self.kind.value}: {self.message}{suffix}"


def app_code_for(kind: RemoteErrorKind | str) -> str:
    """Project a kind onto its 07 §1.3 code without building an exception (pure function)."""
    return APP_ERROR_CODE[RemoteErrorKind(kind)]
