"""GitHub HTTP → PRP error normalisation, shared by the adapter and the OAuth client (G02 D9).

Why one module: 401/403/404/409/422/429/5xx semantics are a property of **GitHub's HTTP surface**,
not of a particular caller. The read adapter and the OAuth token/PAT/device endpoints must agree on
what a 403 means (rights vs primary rate limit vs secondary rate limit) and on how ``retry_after``
is derived; two copies would drift, and a drift here means the UI retries forever or never.

Three rules this module enforces (all proven by tests):

- the taxonomy stays closed: exactly the 7 :class:`RemoteErrorKind` values, nothing invented;
- ``rate_limited`` always carries a positive ``retry_after`` (``RemoteError`` itself enforces the
  invariant; this module computes the value from ``Retry-After``, ``X-RateLimit-Reset`` or a 60 s
  default so construction can never raise ``ValueError``);
- every message that leaves this module goes through
  :func:`postel_studio.security.redact.redact_url` (D5, C05) — the body of a GitHub error is
  untrusted text and **does** echo the request URL on transport-level failures, so a userinfo
  password would ride along if only the shape pass ran.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from email.utils import parsedate_to_datetime

from postel_studio.remote.errors import RemoteError, RemoteErrorKind
from postel_studio.remote.github.transport import HttpResponse
from postel_studio.security.redact import redact_url

#: Fallback ``retry_after`` when GitHub sends neither ``Retry-After`` nor a usable reset header.
DEFAULT_RETRY_AFTER_SECONDS: float = 60.0

#: The maximum part of a GitHub error ``message`` reflected in our own message.
_MESSAGE_LIMIT = 160


def error(
    kind: RemoteErrorKind,
    message: str,
    *,
    op: str,
    retry_after: float | None = None,
) -> RemoteError:
    """Build a normalised error with a **redacted** message (the only constructor callers need).

    ``redact_url`` rather than ``redact`` (C05 D1): GitHub's own error text can quote the request
    URL (``fatal: unable to access 'https://user:password@host/r.git'``), and a URL's userinfo is
    not token-shaped. Every error this module builds therefore loses both kinds of credential.
    """
    if kind is RemoteErrorKind.RATE_LIMITED:
        if retry_after is None:
            retry_after = DEFAULT_RETRY_AFTER_SECONDS
        return RemoteError(kind, redact_url(message), retry_after=retry_after, op=op)
    return RemoteError(kind, redact_url(message), op=op)


def malformed(op: str, detail: str) -> RemoteError:
    """GitHub returned a body that does not have the documented shape."""
    return error(RemoteErrorKind.PLATFORM, f"malformed GitHub response: {detail}", op=op)


def error_message(response: HttpResponse) -> str:
    """Short, redacted detail from an error body (never headers, never the request URL)."""
    text = response.body.decode("utf-8", errors="replace").strip()
    if not text:
        return ""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return ""
    if isinstance(payload, Mapping):
        message = payload.get("message")
        if isinstance(message, str) and message:
            return f": {redact_url(message[:_MESSAGE_LIMIT])}"
    return ""


def is_rate_limited(status: int, headers: Mapping[str, str], message: str) -> bool:
    """429, or a 403 that is actually a primary/secondary rate limit rather than missing rights."""
    if status == 429:
        return True
    if status != 403:
        return False
    if headers.get("retry-after"):
        return True  # secondary rate limit (GitHub documents Retry-After here)
    if headers.get("x-ratelimit-remaining") == "0":
        return True  # primary rate limit
    return "rate limit" in message.lower()


def retry_after(headers: Mapping[str, str], now: float) -> float:
    """Positive ``retry_after`` seconds; ``RemoteError`` requires it for ``rate_limited``."""
    raw = headers.get("retry-after")
    if raw:
        try:
            return max(1.0, float(raw))
        except ValueError:
            try:
                moment = parsedate_to_datetime(raw)
            except (TypeError, ValueError):
                moment = None
            if moment is not None:
                return max(1.0, moment.timestamp() - now)
    reset = headers.get("x-ratelimit-reset", "")
    if reset.isdigit():
        return max(1.0, float(reset) - now)
    return DEFAULT_RETRY_AFTER_SECONDS


def raise_for_response(op: str, response: HttpResponse, *, now: float) -> None:
    """Raise the normalised error for a non-2xx/304 response; return ``None`` when it is fine."""
    status = response.status
    if 200 <= status < 300 or status == 304:
        return
    message = error_message(response)
    if status == 401:
        raise error(RemoteErrorKind.AUTH, f"GitHub rejected the token (401){message}", op=op)
    if is_rate_limited(status, response.headers, message):
        raise error(
            RemoteErrorKind.RATE_LIMITED,
            f"GitHub rate-limited this request{message}",
            op=op,
            retry_after=retry_after(response.headers, now),
        )
    if status == 403:
        raise error(RemoteErrorKind.FORBIDDEN, f"GitHub refused this request (403){message}", op=op)
    if status == 404:
        raise error(RemoteErrorKind.NOT_FOUND, f"GitHub object not found (404){message}", op=op)
    if status in (409, 422):
        raise error(
            RemoteErrorKind.CONFLICT,
            f"GitHub reported a conflicting object ({status}){message}",
            op=op,
        )
    raise error(
        RemoteErrorKind.PLATFORM,
        f"unexpected GitHub response ({status}){message}",
        op=op,
    )


__all__ = [
    "DEFAULT_RETRY_AFTER_SECONDS",
    "error",
    "error_message",
    "is_rate_limited",
    "malformed",
    "raise_for_response",
    "retry_after",
]
