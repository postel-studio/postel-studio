"""GitHub OAuth: PKCE authorization code (loopback callback) + device flow + PAT validation.

Doc 17 §6 freezes the shape: a **public client** (no client secret stored in the app) using OAuth
2.0 authorization code + PKCE (S256) with a loopback redirect, a device-flow fallback when the
browser/loopback is unavailable, user-supplied client id (U30: no bundled id yet), refresh-token
handling and PAT import as the escape hatch.

Security properties this module owns, each with a test:

- ``state`` is 32 random bytes, compared with :func:`secrets.compare_digest`, and accepted exactly
  once (a replayed callback fails). A wrong/missing state fails the flow **before** the code is
  exchanged, so a CSRF-style callback cannot inject an attacker's code.
- ``code_verifier`` (64 random bytes, URL-safe) never leaves the process: only its SHA-256 S256
  challenge goes into the authorize URL, and the verifier is discarded after the exchange.
- the loopback server binds ``127.0.0.1`` only, on an ephemeral port, and matches the exact callback
  path; the response page 200/400 contains no code, state or token, so a browser history/screenshot
  cannot leak the authorization code.
- every failure (wrong state, provider ``error=``, timeout, device ``access_denied``) is a
  normalised ``RemoteError(auth)`` with a redacted message, and nothing is stored until the token
  has been validated against ``GET /user`` by the caller (``service.py``).

Network is confined to two places: the injected :class:`Transport` (HTTP) and the loopback
``http.server`` below (which never leaves ``127.0.0.1``). Everything else is pure string/JSON data.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import secrets
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Final

from postel_studio.remote.errors import RemoteError, RemoteErrorKind
from postel_studio.remote.github.errors import error, malformed, raise_for_response
from postel_studio.remote.github.transport import (
    DEFAULT_API_VERSION,
    DEFAULT_USER_AGENT,
    HttpResponse,
    Transport,
    TransportError,
)

#: Default GitHub OAuth endpoints (overridable so the tests point at a loopback server).
DEFAULT_AUTHORIZE_URL: Final = "https://github.com/login/oauth/authorize"
DEFAULT_TOKEN_URL: Final = "https://github.com/login/oauth/access_token"
DEFAULT_DEVICE_CODE_URL: Final = "https://github.com/login/device/code"
DEFAULT_API_BASE: Final = "https://api.github.com"

#: The loopback callback path frozen by doc 17 §6.
CALLBACK_PATH: Final = "/oauth/github/callback"

#: Client-id override (U30: user-supplied works in G02; the bundled id is an M3 deployment task).
CLIENT_ID_ENV: Final = "POSTEL_GITHUB_CLIENT_ID"
BUNDLED_CLIENT_ID: Final[str | None] = None

#: Default scopes: ``repo`` covers public *and* private repositories; no org/admin scopes (17 §6).
DEFAULT_SCOPES: Final[tuple[str, ...]] = ("repo",)

#: The device-code grant type of RFC 8628 as GitHub spells it.
DEVICE_GRANT: Final = "urn:ietf:params:oauth:grant-type:device_code"

#: Browser/loopback wait budget (doc 17 §6: cancel/timeout returns to settings).
DEFAULT_FLOW_TIMEOUT_SECONDS: Final = 180.0

#: Device-flow polling budget.
DEVICE_FLOW_TIMEOUT_SECONDS: Final = 900.0

_JSON_HEADERS: Final[Mapping[str, str]] = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "User-Agent": DEFAULT_USER_AGENT,
}


@dataclass(frozen=True, slots=True)
class OAuthEndpoints:
    """Where the OAuth and API calls go; the only thing the tests swap for a fake server."""

    authorize_url: str = DEFAULT_AUTHORIZE_URL
    token_url: str = DEFAULT_TOKEN_URL
    device_code_url: str = DEFAULT_DEVICE_CODE_URL
    api_base: str = DEFAULT_API_BASE


@dataclass(frozen=True, slots=True)
class TokenSet:
    """The token response, with credentials hidden from ``repr`` (it ends up in tracebacks)."""

    access_token: str = field(repr=False)
    token_type: str
    scopes: tuple[str, ...]
    refresh_token: str | None = field(default=None, repr=False)
    expires_at: float | None = None


@dataclass(frozen=True, slots=True)
class PKCEPair:
    """A PKCE verifier/challenge pair; only the challenge is safe to put in a URL."""

    verifier: str = field(repr=False)
    challenge: str


@dataclass(frozen=True, slots=True)
class GitHubIdentity:
    """The authenticated account as reported by ``GET /user`` (never contains a token)."""

    platform_id: str
    login: str
    display_name: str
    scopes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DeviceAuthorization:
    """The first device-flow response: what to show the user and how fast to poll."""

    device_code: str = field(repr=False)
    user_code: str
    verification_uri: str
    expires_in: int
    interval: int


# -- pure helpers -------------------------------------------------------------------------------


def new_pkce_pair() -> PKCEPair:
    """A fresh S256 PKCE pair (verifier 64 random bytes → 86 URL-safe chars, RFC 7636 length ok)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return PKCEPair(verifier=verifier, challenge=challenge)


def new_state() -> str:
    """A fresh anti-CSRF state value (32 random bytes, URL-safe)."""
    return secrets.token_urlsafe(32)


def resolve_client_id(client_id: str | None = None) -> str:
    """Explicit argument → ``POSTEL_GITHUB_CLIENT_ID`` → the (M3, U30) bundled id → error.

    The U30 default is "no bundled id in G02": a public OAuth App registration is an M3 deployment
    task. The failure names both escapes (env var, PAT import) and is an ``auth`` error because the
    remedy is a user configuration action, not a transient remote fault.
    """
    candidate = (client_id or "").strip()
    if not candidate:
        candidate = os.environ.get(CLIENT_ID_ENV, "").strip()
    if not candidate:
        candidate = (BUNDLED_CLIENT_ID or "").strip()
    if not candidate:
        raise error(
            RemoteErrorKind.AUTH,
            "GitHub OAuth is not configured: no client id. Set POSTEL_GITHUB_CLIENT_ID or import "
            "a personal access token instead (the bundled client id is an M3 task, U30).",
            op="oauth.client_id",
        )
    return candidate


def build_authorize_url(
    endpoints: OAuthEndpoints,
    *,
    client_id: str,
    redirect_uri: str,
    scopes: tuple[str, ...],
    state: str,
    code_challenge: str,
) -> str:
    """The URL the system browser opens (17 §6): only the challenge, never the verifier."""
    query = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": " ".join(scopes),
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
    )
    separator = "&" if urllib.parse.urlparse(endpoints.authorize_url).query else "?"
    return f"{endpoints.authorize_url}{separator}{query}"


def _scopes_from(payload: Mapping[str, object]) -> tuple[str, ...]:
    raw = payload.get("scope")
    if not isinstance(raw, str) or not raw.strip():
        return ()
    return tuple(raw.replace(",", " ").split())


def _oauth_error(payload: Mapping[str, object], *, op: str) -> RemoteError:
    description = payload.get("error_description") or payload.get("error") or "unknown OAuth error"
    return error(RemoteErrorKind.AUTH, f"GitHub OAuth failed: {description}", op=op)


def token_set_from_payload(payload: Mapping[str, object], *, op: str, now: float) -> TokenSet:
    """Parse a token/refresh/device response; an OAuth ``error`` becomes ``RemoteError(auth)``."""
    access_token = payload.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise _oauth_error(payload, op=op)
    token_type_raw = payload.get("token_type")
    token_type = token_type_raw if isinstance(token_type_raw, str) and token_type_raw else "bearer"
    refresh_raw = payload.get("refresh_token")
    refresh_token = refresh_raw if isinstance(refresh_raw, str) and refresh_raw else None
    expires_in = payload.get("expires_in")
    expires_at: float | None = None
    if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool) and expires_in > 0:
        expires_at = now + float(expires_in)
    return TokenSet(
        access_token=access_token,
        token_type=token_type,
        scopes=_scopes_from(payload),
        refresh_token=refresh_token,
        expires_at=expires_at,
    )


# -- HTTP helpers (JSON over the injected transport) ---------------------------------------------


def _decode_json(op: str, response: HttpResponse) -> Mapping[str, object]:
    try:
        payload = json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise malformed(op, "the OAuth response body is not JSON") from exc
    if not isinstance(payload, Mapping):
        raise malformed(op, "the OAuth response is not a JSON object")
    return payload


def _post(
    transport: Transport,
    url: str,
    payload: Mapping[str, object],
    *,
    op: str,
    now: float,
) -> Mapping[str, object]:
    body = json.dumps(dict(payload)).encode("utf-8")
    try:
        response = transport.request("POST", url, headers=_JSON_HEADERS, body=body)
    except TransportError as exc:
        detail = "timed out" if exc.timed_out else "the connection failed"
        raise error(
            RemoteErrorKind.NETWORK, f"GitHub OAuth endpoint unreachable ({detail})", op=op
        ) from exc
    raise_for_response(op, response, now=now)
    return _decode_json(op, response)


def _get(
    transport: Transport,
    url: str,
    *,
    token: str,
    op: str,
    now: float,
) -> HttpResponse:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": DEFAULT_API_VERSION,
        "User-Agent": DEFAULT_USER_AGENT,
    }
    try:
        response = transport.request("GET", url, headers=headers)
    except TransportError as exc:
        detail = "timed out" if exc.timed_out else "the connection failed"
        raise error(RemoteErrorKind.NETWORK, f"GitHub API unreachable ({detail})", op=op) from exc
    raise_for_response(op, response, now=now)
    return response


# -- token exchange / refresh / validation -------------------------------------------------------


def exchange_code(
    transport: Transport,
    endpoints: OAuthEndpoints,
    *,
    client_id: str,
    code: str,
    redirect_uri: str,
    code_verifier: str,
    now: float,
) -> TokenSet:
    """Exchange the loopback authorization code (with the PKCE verifier) for tokens (17 §6)."""
    payload = _post(
        transport,
        endpoints.token_url,
        {
            "client_id": client_id,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        },
        op="oauth.exchange_code",
        now=now,
    )
    return token_set_from_payload(payload, op="oauth.exchange_code", now=now)


def refresh_tokens(
    transport: Transport,
    endpoints: OAuthEndpoints,
    *,
    client_id: str,
    refresh_token: str,
    now: float,
) -> TokenSet:
    """Refresh an expiring access token (GitHub rotates the refresh token when it issues one)."""
    payload = _post(
        transport,
        endpoints.token_url,
        {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": refresh_token,
        },
        op="oauth.refresh",
        now=now,
    )
    return token_set_from_payload(payload, op="oauth.refresh", now=now)


def validate_token(
    transport: Transport,
    endpoints: OAuthEndpoints,
    token: str,
    *,
    now: float,
) -> GitHubIdentity:
    """Validate a PAT/OAuth token with ``GET /user`` and return the account (17 §6, D5).

    This is the single gate before anything is stored: an unvalidated token must never become
    "connected", otherwise a broken credential is indistinguishable from a working one until the
    first read fails. The token is sent only in the header, never in a URL or a message.
    """
    response = _get(
        transport,
        f"{endpoints.api_base.rstrip('/')}/user",
        token=token,
        op="github.auth.validate",
        now=now,
    )
    payload = _decode_json("github.auth.validate", response)
    platform_id = payload.get("id")
    login = payload.get("login")
    if not isinstance(login, str) or not login:
        raise malformed("github.auth.validate", "the user object has no login")
    display = payload.get("name")
    scopes_header = response.headers.get("x-oauth-scopes", "")
    return GitHubIdentity(
        platform_id=str(platform_id) if isinstance(platform_id, int) else "",
        login=login,
        display_name=display if isinstance(display, str) and display else login,
        scopes=tuple(part.strip() for part in scopes_header.split(",") if part.strip()),
    )


def request_device_code(
    transport: Transport,
    endpoints: OAuthEndpoints,
    *,
    client_id: str,
    scopes: tuple[str, ...] = DEFAULT_SCOPES,
    now: float,
) -> DeviceAuthorization:
    """Start the device flow (17 §6 fallback): the user enters ``user_code`` on GitHub."""
    payload = _post(
        transport,
        endpoints.device_code_url,
        {"client_id": client_id, "scope": " ".join(scopes)},
        op="oauth.device_code",
        now=now,
    )
    if "error" in payload and "device_code" not in payload:
        raise _oauth_error(payload, op="oauth.device_code")
    device_code = payload.get("device_code")
    user_code = payload.get("user_code")
    verification_uri = payload.get("verification_uri")
    expires_in = payload.get("expires_in")
    interval = payload.get("interval")
    if not isinstance(device_code, str) or not device_code:
        raise malformed("oauth.device_code", "no device_code in the response")
    if not isinstance(user_code, str) or not user_code:
        raise malformed("oauth.device_code", "no user_code in the response")
    if not isinstance(verification_uri, str) or not verification_uri:
        raise malformed("oauth.device_code", "no verification_uri in the response")
    return DeviceAuthorization(
        device_code=device_code,
        user_code=user_code,
        verification_uri=verification_uri,
        expires_in=expires_in if isinstance(expires_in, int) and expires_in > 0 else 900,
        interval=interval if isinstance(interval, int) and interval > 0 else 5,
    )


# -- loopback callback server --------------------------------------------------------------------


class LoopbackCallback:
    """A one-shot loopback HTTP server that receives the OAuth redirect (17 §6).

    Lifecycle: :meth:`start` (bind ``127.0.0.1:0``, record the real port) → put
    :attr:`redirect_uri` into the authorize URL → :meth:`wait` (blocks until the browser hits it or
    the timeout expires) → :meth:`close` (always, including on failure).

    The server answers **every** request with a tiny fixed HTML page: no code, no state, no token is
    echoed back, so browser history or a screenshot cannot become a credential leak.
    """

    def __init__(
        self,
        *,
        path: str = CALLBACK_PATH,
        host: str = "127.0.0.1",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._path = path
        self._host = host
        self._clock = clock
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._events: queue.Queue[_CallbackEvent] = queue.Queue()

    def start(self) -> None:
        if self._server is not None:
            raise RuntimeError("LoopbackCallback.start() called twice")
        events = self._events
        expected_path = self._path

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != expected_path:
                    self._respond(404, "Not found")
                    return
                query = urllib.parse.parse_qs(parsed.query)
                events.put(
                    _CallbackEvent(
                        state=_first(query, "state"),
                        code=_first(query, "code"),
                        error=_first(query, "error"),
                    )
                )
                self._respond(
                    200,
                    "Postel Studio received the GitHub authorisation. You can close this window.",
                )

            def _respond(self, status: int, text: str) -> None:
                body = (
                    "<!doctype html><meta charset='utf-8'><title>Postel Studio</title>"
                    f"<p>{text}</p>"
                ).encode()
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return  # never log query strings: they carry the one-time code

        self._server = ThreadingHTTPServer((self._host, 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("LoopbackCallback is not started")
        return int(self._server.server_address[1])

    @property
    def redirect_uri(self) -> str:
        return f"http://{self._host}:{self.port}{self._path}"

    def wait(self, expected_state: str, *, timeout: float = DEFAULT_FLOW_TIMEOUT_SECONDS) -> str:
        """Block for the callback, validate ``state`` once, and return the authorization code."""
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        deadline = self._clock() + timeout
        try:
            event = self._events.get(timeout=timeout)
        except queue.Empty:
            raise error(
                RemoteErrorKind.AUTH,
                "GitHub authorisation timed out before the browser reached the local callback",
                op="oauth.loopback",
            ) from None
        if self._clock() > deadline:  # pragma: no cover - queue.get already enforces the deadline
            raise error(
                RemoteErrorKind.AUTH,
                "GitHub authorisation timed out before the browser reached the local callback",
                op="oauth.loopback",
            )
        if event.error:
            raise error(
                RemoteErrorKind.AUTH,
                f"GitHub authorisation was not granted (error={event.error})",
                op="oauth.loopback",
            )
        if event.state is None or not secrets.compare_digest(event.state, expected_state):
            raise error(
                RemoteErrorKind.AUTH,
                "GitHub OAuth state mismatch: the authorisation response was rejected",
                op="oauth.loopback",
            )
        if not event.code:
            raise error(
                RemoteErrorKind.AUTH,
                "GitHub OAuth callback carried no authorization code",
                op="oauth.loopback",
            )
        return event.code

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def __enter__(self) -> LoopbackCallback:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"LoopbackCallback(port={self.port if self._server else None}, path={self._path!r})"


@dataclass(frozen=True, slots=True)
class _CallbackEvent:
    state: str | None
    code: str | None
    error: str | None


def _first(query: Mapping[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    if not values:
        return None
    return values[0]


# -- device flow handle --------------------------------------------------------------------------


class DeviceFlow:
    """Polls the device-flow token endpoint until the user approves (17 §6 fallback).

    The wait loop uses injected ``sleep``/clocks, so tests run instantly while production waits
    the real interval. ``slow_down`` adds five seconds per RFC 8628.
    """

    def __init__(
        self,
        transport: Transport,
        endpoints: OAuthEndpoints,
        *,
        client_id: str,
        authorization: DeviceAuthorization,
        now: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = DEVICE_FLOW_TIMEOUT_SECONDS,
    ) -> None:
        self._transport = transport
        self._endpoints = endpoints
        self._client_id = client_id
        self._authorization = authorization
        self._now = now
        self._monotonic = monotonic
        self._sleep = sleep
        self._timeout = timeout

    @property
    def user_code(self) -> str:
        return self._authorization.user_code

    @property
    def verification_uri(self) -> str:
        return self._authorization.verification_uri

    @property
    def expires_in(self) -> int:
        return self._authorization.expires_in

    def wait(self) -> TokenSet:
        """Poll until approval → TokenSet; expiry/denial/timeout raise ``RemoteError(auth)``."""
        interval = float(max(1, self._authorization.interval))
        deadline = self._monotonic() + self._timeout
        while self._monotonic() < deadline:
            payload = _post(
                self._transport,
                self._endpoints.token_url,
                {
                    "client_id": self._client_id,
                    "device_code": self._authorization.device_code,
                    "grant_type": DEVICE_GRANT,
                },
                op="oauth.device_poll",
                now=self._now(),
            )
            error_code = payload.get("error")
            if error_code == "authorization_pending":
                self._sleep(interval)
                continue
            if error_code == "slow_down":
                interval += 5.0
                self._sleep(interval)
                continue
            if isinstance(error_code, str) and error_code:
                raise error(
                    RemoteErrorKind.AUTH,
                    f"GitHub device authorisation failed (error={error_code})",
                    op="oauth.device_poll",
                )
            return token_set_from_payload(payload, op="oauth.device_poll", now=self._now())
        raise error(
            RemoteErrorKind.AUTH,
            "GitHub device authorisation did not complete in time",
            op="oauth.device_poll",
        )


__all__ = [
    "BUNDLED_CLIENT_ID",
    "CALLBACK_PATH",
    "CLIENT_ID_ENV",
    "DEFAULT_API_BASE",
    "DEFAULT_AUTHORIZE_URL",
    "DEFAULT_DEVICE_CODE_URL",
    "DEFAULT_FLOW_TIMEOUT_SECONDS",
    "DEFAULT_SCOPES",
    "DEFAULT_TOKEN_URL",
    "DEVICE_FLOW_TIMEOUT_SECONDS",
    "DEVICE_GRANT",
    "DeviceAuthorization",
    "DeviceFlow",
    "GitHubIdentity",
    "LoopbackCallback",
    "OAuthEndpoints",
    "PKCEPair",
    "TokenSet",
    "build_authorize_url",
    "exchange_code",
    "new_pkce_pair",
    "new_state",
    "refresh_tokens",
    "request_device_code",
    "resolve_client_id",
    "token_set_from_payload",
    "validate_token",
]
