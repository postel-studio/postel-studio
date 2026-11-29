"""A fake GitHub OAuth server on the same real loopback HTTP server as the API fixture (G02 D11).

Implements the four endpoints doc 17 §6 needs, with the error shapes GitHub actually returns:

- ``POST /login/oauth/access_token`` — authorization-code exchange (validates PKCE when the test
  arms :attr:`FakeOAuth.expected_challenge`), refresh-token grant (with an optional
  ``invalid_grant`` mode) and the device-code poll grant (driven by a scripted queue of
  ``authorization_pending`` /
  ``slow_down`` / terminal errors);
- ``POST /login/device/code`` — the device authorization payload;
- ``GET /login/oauth/authorize`` — an HTML page (the tests never "browse" it; they parse the URL);
- ``GET /api/user`` lives in :mod:`tests.fixtures.fake_github` and accepts any token the OAuth
  fixture has issued, which is how "the exchanged token is then used by the API client" is proven.

The PKCE validation is the important part: the test extracts ``code_challenge`` from the authorize
URL, stores it here, and the fixture recomputes ``S256(code_verifier)`` from the token request. A
wrong verifier therefore fails the exchange exactly like GitHub would, without the test ever seeing
(or asserting on) the verifier directly.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Mapping

from tests.fixtures.fake_github import FakeGitHub
from tests.fixtures.loopback import Request, Response

CLIENT_ID = "test-client-id"
AUTHORIZED_CODE = "test-authorization-code"
ACCESS_TOKEN = "oauth-access-1"
REFRESH_TOKEN = "oauth-refresh-1"
DEVICE_ACCESS_TOKEN = "oauth-access-device"
DEVICE_REFRESH_TOKEN = "oauth-refresh-device"

DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"


def _s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


class FakeOAuth:
    """OAuth endpoints installed onto a started :class:`FakeGitHub` server."""

    def __init__(self, server: FakeGitHub, *, client_id: str = CLIENT_ID) -> None:
        self._server = server
        self.client_id = client_id
        self.expected_challenge: str | None = None
        self.refresh_fails = False
        self.refresh_rotates = False
        self.device_polls: list[str] = []
        self.device_token = DEVICE_ACCESS_TOKEN
        self.token_requests: list[Request] = []
        self.issued_refresh_tokens: set[str] = {REFRESH_TOKEN, DEVICE_REFRESH_TOKEN}
        self._refresh_sequence = 0

    # -- public API ------------------------------------------------------------------------------
    @property
    def api_base(self) -> str:
        return f"{self._server.base_url}/api"

    def install(self) -> None:
        """Register the routes; call once, after the server is started (base_url is needed)."""
        self._server.route("GET", r"/login/oauth/authorize", self._authorize)
        self._server.route("POST", r"/login/oauth/access_token", self._token)
        self._server.route("POST", r"/login/device/code", self._device_code)

    def endpoints(self) -> dict[str, str]:
        return {
            "authorize_url": f"{self._server.base_url}/login/oauth/authorize",
            "token_url": f"{self._server.base_url}/login/oauth/access_token",
            "device_code_url": f"{self._server.base_url}/login/device/code",
            "api_base": self.api_base,
        }

    def token_request_bodies(self) -> list[dict[str, object]]:
        return [dict(request.json_body()) for request in self.token_requests]

    # -- routes ----------------------------------------------------------------------------------
    def _authorize(self, request: Request) -> Response:
        return Response.text("<html><body>GitHub authorization</body></html>")

    def _device_code(self, request: Request) -> Response:
        return Response.json(
            {
                "device_code": "device-code-1",
                "user_code": "ABCD-1234",
                "verification_uri": f"{self._server.base_url}/device",
                "expires_in": 900,
                "interval": 1,
            }
        )

    def _token(self, request: Request) -> Response:
        body = request.json_body()
        self.token_requests.append(request)
        if "client_id" not in body:
            return Response.json(
                {"error": "invalid_request", "error_description": "client_id is required"}
            )
        grant_type = body.get("grant_type")
        if grant_type == "refresh_token":
            return self._refresh_token(body)
        if grant_type == DEVICE_GRANT:
            return self._device_token()
        return self._exchange_code(body)

    def _exchange_code(self, body: Mapping[str, object]) -> Response:
        if body.get("code") != AUTHORIZED_CODE:
            return Response.json(
                {"error": "bad_verification_code", "error_description": "The code passed is wrong"}
            )
        verifier = body.get("code_verifier")
        if self.expected_challenge is not None and (
            not isinstance(verifier, str) or _s256(verifier) != self.expected_challenge
        ):
            return Response.json(
                {"error": "invalid_grant", "error_description": "PKCE verification failed"}
            )
        if not body.get("redirect_uri"):
            return Response.json(
                {"error": "redirect_uri_mismatch", "error_description": "redirect_uri is required"}
            )
        self._server.accepted_tokens.add(ACCESS_TOKEN)
        return Response.json(
            {
                "access_token": ACCESS_TOKEN,
                "token_type": "bearer",
                "scope": "repo, read:user",
                "refresh_token": REFRESH_TOKEN,
                "expires_in": 3600,
            }
        )

    def _refresh_token(self, body: Mapping[str, object]) -> Response:
        refresh = body.get("refresh_token")
        if self.refresh_fails or refresh not in self.issued_refresh_tokens:
            return Response.json(
                {"error": "invalid_grant", "error_description": "The refresh token is invalid"}
            )
        self._refresh_sequence += 1
        access = f"oauth-access-refreshed-{self._refresh_sequence}"
        self._server.accepted_tokens.add(access)
        payload: dict[str, object] = {
            "access_token": access,
            "token_type": "bearer",
            "scope": "repo",
            "expires_in": 3600,
        }
        if self.refresh_rotates:
            rotated = f"oauth-refresh-rotated-{self._refresh_sequence}"
            self.issued_refresh_tokens.add(rotated)
            payload["refresh_token"] = rotated
        return Response.json(payload)

    def _device_token(self) -> Response:
        if self.device_polls:
            error_code = self.device_polls.pop(0)
            return Response.json(
                {"error": error_code, "error_description": f"device flow: {error_code}"}
            )
        self._server.accepted_tokens.add(self.device_token)
        return Response.json(
            {
                "access_token": self.device_token,
                "token_type": "bearer",
                "scope": "repo",
                "refresh_token": DEVICE_REFRESH_TOKEN,
                "expires_in": 3600,
            }
        )


__all__ = [
    "ACCESS_TOKEN",
    "AUTHORIZED_CODE",
    "CLIENT_ID",
    "DEVICE_ACCESS_TOKEN",
    "DEVICE_GRANT",
    "REFRESH_TOKEN",
    "FakeOAuth",
]
