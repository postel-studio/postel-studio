"""One HTTP transport for the GitHub side of PRP (G02 D1/D9).

Why a transport seam instead of calling ``urllib`` from the adapter: the adapter's job is the
*normalisation* (GitHub JSON → PRP, HTTP status → the 7 error kinds, ``Link`` → opaque cursors,
ETag → cache) and that job must be testable without a socket. The transport is the only place that
knows about ``urllib``; the adapter takes a :class:`Transport` and the tests hand it a transport
backed by a real ``127.0.0.1`` server (D11) — real HTTP, no parser mock.

Two non-negotiables:

- **HTTP error statuses are responses, not exceptions.** ``urllib`` raises ``HTTPError`` for
  4xx/5xx, but the adapter needs the status *and* the error body to normalise the failure (401 vs
  403-rights
  vs 403-rate-limit vs 404). So the transport unwraps them into :class:`HttpResponse`.
- **Only transport failures are exceptions.** Timeout / connection reset become
  :class:`TransportError`, which the adapter maps to ``network`` (the one retryable kind besides
  ``rate_limited``). The message never contains the URL's query or any header value.
"""

from __future__ import annotations

import contextlib
import http.client
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Protocol

#: Default per-request timeout. GitHub's p99 is far below this; a timeout is a ``network`` failure.
DEFAULT_TIMEOUT_SECONDS: Final = 15.0

#: User agent is mandatory for the GitHub API and identifies our client without leaking anything.
DEFAULT_USER_AGENT: Final = "postel-studio"

#: GitHub rejects requests without an API version once it deprecates the default.
DEFAULT_API_VERSION: Final = "2022-11-28"


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """Status, headers and body of one exchange (4xx/5xx are responses, not exceptions)."""

    status: int
    headers: Mapping[str, str]
    body: bytes

    def json_text(self) -> str:
        """The body decoded as UTF-8 (``platform`` errors are built from it; never raises here)."""
        return self.body.decode("utf-8", errors="replace")


class TransportError(Exception):
    """The request never produced an HTTP response (timeout / connection failure / bad URL).

    ``timed_out`` is the only distinction the adapter needs: both cases map to ``network`` and both
    are retried once for idempotent reads (D9). The message is deliberately free of URLs, headers
    and bodies so a caller can log it without a redaction pass (it still runs through one).

    **Every** pre-response failure is this class (C08 D4). A malformed URL is the case that used to
    escape: ``urllib.request.Request(...)`` raised ``ValueError`` outside the ``try`` and
    ``http.client.InvalidURL`` is an ``HTTPException`` (not ``URLError``/``OSError``), so both left
    the transport as stdlib exceptions — and ``InvalidURL``'s message quotes the authority, i.e. a
    ``user:password@`` userinfo if the caller's URL carried one:

    >>> UrllibTransport().request("GET", "https://alice:s3cret@host/x")   # doctest: +SKIP
    ... http.client.InvalidURL: nonnumeric port: 's3cret@host'
    """

    def __init__(self, message: str, *, timed_out: bool = False) -> None:
        super().__init__(message)
        self.timed_out = timed_out


def _append_params(url: str, params: Mapping[str, str | int | None] | None) -> str:
    """Add query parameters to an already absolute URL (transport-internal)."""
    if not params:
        return url
    pairs = [(key, str(value)) for key, value in params.items() if value is not None]
    if not pairs:
        return url
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}{urllib.parse.urlencode(pairs)}"


def build_url(base: str, path: str, params: Mapping[str, str | int | None] | None = None) -> str:
    """Join a base URL, a path and query parameters (pure; no socket, no request).

    Lives here so the adapter never has to import ``urllib`` for string assembly (D1): the adapter
    passes ``(base, path, params)`` and the transport is the only module that knows URL syntax.
    ``path`` is percent-encoded (slashes preserved) so a branch like ``feature/x`` or a file name
    with spaces cannot break out of its segment.
    """
    joined = f"{base.rstrip('/')}/{urllib.parse.quote(path.lstrip('/'), safe='/')}"
    if not params:
        return joined
    pairs = [(key, str(value)) for key, value in params.items() if value is not None]
    return f"{joined}?{urllib.parse.urlencode(pairs)}" if pairs else joined


class Transport(Protocol):
    """The seam the GitHub adapter depends on (one method, real HTTP in production)."""

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str | int | None] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        """Perform one request and return its response; raise :class:`TransportError` on no reply.

        ``params`` is assembled into the URL by the transport (see :func:`build_url`), which keeps
        URL syntax out of the adapter while still letting it express a GitHub query.
        """
        ...


def _lower_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    """HTTP header names are case-insensitive; the adapter reads ``etag`` / ``retry-after``."""
    if not headers:
        return {}
    return {str(key).lower(): str(value) for key, value in headers.items()}


class UrllibTransport:
    """Production transport: stdlib ``urllib`` only (no ``requests`` / ``httpx`` dependency).

    A 4xx/5xx is returned as :class:`HttpResponse` because the adapter normalises it; a
    timeout/connection failure is raised as :class:`TransportError`. Redirects are followed by
    ``urllib`` (GitHub uses them for a few endpoints and that is fine — the redirect target is not
    logged or exposed).
    """

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be positive seconds")
        self._timeout = timeout
        self._user_agent = user_agent

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, str | int | None] | None = None,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        merged = {"User-Agent": self._user_agent, **dict(headers or {})}
        try:
            # `Request(...)` validates the URL, so it belongs inside the `try` (C08 D4): a bad
            # IPv6 URL raises a bare `ValueError` here, before any socket exists.
            request = urllib.request.Request(
                _append_params(url, params), data=body, headers=merged, method=method
            )
            with urllib.request.urlopen(request, timeout=timeout or self._timeout) as response:
                return HttpResponse(
                    status=int(response.status),
                    headers=_lower_headers(dict(response.headers.items())),
                    body=response.read(),
                )
        except urllib.error.HTTPError as error:
            # ``HTTPError`` *is* a response: read the error body (GitHub's JSON message) and return.
            with contextlib.closing(error):
                return HttpResponse(
                    status=int(error.code),
                    headers=_lower_headers(dict(error.headers.items())),
                    body=error.read(),
                )
        except TimeoutError as error:
            raise TransportError("the request timed out", timed_out=True) from error
        except urllib.error.URLError as error:
            reason = error.reason
            timed_out = isinstance(reason, TimeoutError)
            raise TransportError(
                f"the connection failed ({type(reason).__name__})", timed_out=timed_out
            ) from error
        except (ValueError, OSError, http.client.HTTPException) as error:
            # Bad URL / TLS failure / reset. No URL in the message: it can carry query parameters,
            # and `http.client.InvalidURL`'s own text quotes the authority (i.e. the userinfo).
            # `HTTPException` first, `ValueError` still covers the `Request(...)` rejection above.
            raise TransportError(
                f"the request could not be completed ({type(error).__name__})"
            ) from error


__all__ = [
    "DEFAULT_API_VERSION",
    "DEFAULT_TIMEOUT_SECONDS",
    "DEFAULT_USER_AGENT",
    "HttpResponse",
    "Transport",
    "TransportError",
    "UrllibTransport",
    "build_url",
]
