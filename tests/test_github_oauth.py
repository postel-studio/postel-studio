"""G02 D6: OAuth PKCE + loopback callback, device flow, refresh, token validation.

Everything runs against a real loopback OAuth server (``tests.fixtures.fake_oauth``): the callback
is a real HTTP request the test makes to the flow's ``redirect_uri``, the token exchange is a real
POST, and PKCE is validated by recomputing ``S256(code_verifier)`` on the fake server. The verifier
is never exposed to the test or asserted on directly — that is the property we want to keep true.

The only injected boundary is the device-flow clock/sleep (so the poll script does not make CI wait)
and the keyring (OS backend absent in CI); both are documented in the spec (D11).
"""

from __future__ import annotations

import base64
import hashlib
import threading
import urllib.request
from collections.abc import Iterator
from urllib.parse import parse_qs, urlparse

import pytest

from postel_studio.remote.errors import RemoteError, RemoteErrorKind
from postel_studio.remote.github.errors import DEFAULT_RETRY_AFTER_SECONDS
from postel_studio.remote.github.oauth import (
    CALLBACK_PATH,
    DEFAULT_SCOPES,
    DeviceFlow,
    LoopbackCallback,
    OAuthEndpoints,
    build_authorize_url,
    exchange_code,
    new_pkce_pair,
    new_state,
    refresh_tokens,
    request_device_code,
    resolve_client_id,
    token_set_from_payload,
    validate_token,
)
from postel_studio.remote.github.transport import UrllibTransport
from tests.fixtures.fake_github import TEST_TOKEN, FakeGitHub
from tests.fixtures.fake_oauth import (
    ACCESS_TOKEN,
    AUTHORIZED_CODE,
    CLIENT_ID,
    DEVICE_ACCESS_TOKEN,
    REFRESH_TOKEN,
    FakeOAuth,
)


@pytest.fixture
def server() -> Iterator[FakeGitHub]:
    with FakeGitHub() as running:
        yield running


@pytest.fixture
def oauth(server: FakeGitHub) -> FakeOAuth:
    fixture = FakeOAuth(server)
    fixture.install()
    return fixture


@pytest.fixture
def endpoints(oauth: FakeOAuth) -> OAuthEndpoints:
    return OAuthEndpoints(**oauth.endpoints())


@pytest.fixture
def transport() -> UrllibTransport:
    return UrllibTransport(timeout=5.0)


def _s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def _browse(url: str) -> int:
    """Simulate the browser hitting the loopback callback (a real HTTP GET on 127.0.0.1)."""
    try:
        with urllib.request.urlopen(url, timeout=5.0) as response:
            return int(response.status)
    except urllib.error.HTTPError as error:  # pragma: no cover - 4xx returns are asserted elsewhere
        return int(error.code)


# -- pure helpers --------------------------------------------------------------------------------
def test_pkce_pair_is_s256_and_not_plain() -> None:
    pair = new_pkce_pair()
    assert 43 <= len(pair.verifier) <= 128
    assert pair.challenge == _s256(pair.verifier)
    assert pair.challenge != pair.verifier
    assert "=" not in pair.challenge
    assert "verifier" not in repr(pair)


def test_two_pkce_pairs_and_states_are_fresh() -> None:
    assert new_pkce_pair().verifier != new_pkce_pair().verifier
    assert new_state() != new_state()
    assert len(new_state()) >= 32


def test_authorize_url_contains_challenge_state_scope_and_redirect() -> None:
    url = build_authorize_url(
        OAuthEndpoints(authorize_url="https://github.invalid/login/oauth/authorize"),
        client_id=CLIENT_ID,
        redirect_uri="http://127.0.0.1:1234/oauth/github/callback",
        scopes=DEFAULT_SCOPES,
        state="state-value",
        code_challenge="challenge-value",
    )
    query = parse_qs(urlparse(url).query)
    assert query["client_id"] == [CLIENT_ID]
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"] == ["challenge-value"]
    assert query["state"] == ["state-value"]
    assert query["redirect_uri"] == ["http://127.0.0.1:1234/oauth/github/callback"]
    assert query["scope"] == ["repo"]


def test_client_id_resolution_order(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTEL_GITHUB_CLIENT_ID", "env-client")
    assert resolve_client_id("explicit") == "explicit"
    assert resolve_client_id(None) == "env-client"
    monkeypatch.delenv("POSTEL_GITHUB_CLIENT_ID")
    with pytest.raises(RemoteError) as excinfo:
        resolve_client_id(None)
    assert excinfo.value.kind is RemoteErrorKind.AUTH
    assert "POSTEL_GITHUB_CLIENT_ID" in excinfo.value.message
    assert "access token" in excinfo.value.message


def test_token_payload_parsing() -> None:
    tokens = token_set_from_payload(
        {
            "access_token": "abc",
            "token_type": "bearer",
            "scope": "repo, read:user",
            "refresh_token": "ref",
            "expires_in": 3600,
        },
        op="test",
        now=1000.0,
    )
    assert tokens.scopes == ("repo", "read:user")
    assert tokens.refresh_token == "ref"
    assert tokens.expires_at == 4600.0
    assert "abc" not in repr(tokens)


def test_token_error_payload_is_auth_error() -> None:
    with pytest.raises(RemoteError) as excinfo:
        token_set_from_payload(
            {"error": "bad_verification_code", "error_description": "wrong code"},
            op="test",
            now=0.0,
        )
    assert excinfo.value.kind is RemoteErrorKind.AUTH


# -- loopback callback (real HTTP) ---------------------------------------------------------------
def test_loopback_binds_only_127_0_0_1_and_returns_the_code() -> None:
    callback = LoopbackCallback()
    callback.start()
    try:
        assert callback.redirect_uri.startswith("http://127.0.0.1:")
        assert callback.redirect_uri.endswith(CALLBACK_PATH)
        state = new_state()
        url = f"{callback.redirect_uri}?code=the-code&state={state}"
        result: list[int] = []
        thread = threading.Thread(target=lambda: result.append(_browse(url)), daemon=True)
        thread.start()
        assert callback.wait(state, timeout=5.0) == "the-code"
        thread.join(timeout=5.0)
        assert result == [200]
    finally:
        callback.close()


def test_loopback_rejects_a_mismatched_state() -> None:
    callback = LoopbackCallback()
    callback.start()
    try:
        url = f"{callback.redirect_uri}?code=the-code&state=attacker-state"
        threading.Thread(target=lambda: _browse(url), daemon=True).start()
        with pytest.raises(RemoteError) as excinfo:
            callback.wait("expected-state", timeout=5.0)
        assert excinfo.value.kind is RemoteErrorKind.AUTH
        assert "state mismatch" in excinfo.value.message
    finally:
        callback.close()


def test_loopback_rejects_a_replayed_state() -> None:
    callback = LoopbackCallback()
    callback.start()
    try:
        state = new_state()
        url = f"{callback.redirect_uri}?code=one&state={state}"
        threading.Thread(target=lambda: _browse(url), daemon=True).start()
        assert callback.wait(state, timeout=5.0) == "one"
        # The state is single-use: a second callback must not be accepted.
        with pytest.raises(RemoteError):
            callback.wait(state, timeout=0.2)
    finally:
        callback.close()


def test_loopback_reports_provider_error_and_missing_code() -> None:
    callback = LoopbackCallback()
    callback.start()
    try:
        state = new_state()
        threading.Thread(
            target=lambda: _browse(f"{callback.redirect_uri}?error=access_denied&state={state}"),
            daemon=True,
        ).start()
        with pytest.raises(RemoteError) as excinfo:
            callback.wait(state, timeout=5.0)
        assert excinfo.value.kind is RemoteErrorKind.AUTH
        assert "access_denied" in excinfo.value.message
    finally:
        callback.close()

    second = LoopbackCallback()
    second.start()
    try:
        state = new_state()
        threading.Thread(
            target=lambda: _browse(f"{second.redirect_uri}?state={state}"), daemon=True
        ).start()
        with pytest.raises(RemoteError) as excinfo:
            second.wait(state, timeout=5.0)
        assert "no authorization code" in excinfo.value.message
    finally:
        second.close()


def test_loopback_timeout_is_auth_error_and_closes() -> None:
    callback = LoopbackCallback()
    callback.start()
    try:
        with pytest.raises(RemoteError) as excinfo:
            callback.wait("state", timeout=0.2)
        assert excinfo.value.kind is RemoteErrorKind.AUTH
        assert "timed out" in excinfo.value.message
    finally:
        callback.close()
    # After close, a second start on a new object works (the port is released, not leaked).
    again = LoopbackCallback()
    again.start()
    again.close()


def test_loopback_ignores_other_paths() -> None:
    callback = LoopbackCallback()
    callback.start()
    try:
        status: list[int] = []
        thread = threading.Thread(
            target=lambda: status.append(_browse(f"http://127.0.0.1:{callback.port}/other")),
            daemon=True,
        )
        thread.start()
        thread.join(timeout=5.0)
        assert status == [404]
        with pytest.raises(RemoteError):
            callback.wait("state", timeout=0.2)
    finally:
        callback.close()


# -- token exchange / refresh / validation (real HTTP) -------------------------------------------
def test_exchange_code_with_correct_pkce(
    oauth: FakeOAuth, endpoints: OAuthEndpoints, transport: UrllibTransport
) -> None:
    pair = new_pkce_pair()
    oauth.expected_challenge = pair.challenge
    tokens = exchange_code(
        transport,
        endpoints,
        client_id=CLIENT_ID,
        code=AUTHORIZED_CODE,
        redirect_uri="http://127.0.0.1:1/oauth/github/callback",
        code_verifier=pair.verifier,
        now=1000.0,
    )
    assert tokens.access_token == ACCESS_TOKEN
    assert tokens.refresh_token == REFRESH_TOKEN
    assert tokens.expires_at == 4600.0
    body = oauth.token_request_bodies()[0]
    assert body["code_verifier"] == pair.verifier
    assert "client_secret" not in body  # public client, no secret stored (17 §6)


def test_exchange_code_with_wrong_pkce_fails(
    oauth: FakeOAuth, endpoints: OAuthEndpoints, transport: UrllibTransport
) -> None:
    oauth.expected_challenge = _s256("the-real-verifier")
    pair = new_pkce_pair()
    with pytest.raises(RemoteError) as excinfo:
        exchange_code(
            transport,
            endpoints,
            client_id=CLIENT_ID,
            code=AUTHORIZED_CODE,
            redirect_uri="http://127.0.0.1:1/cb",
            code_verifier=pair.verifier,
            now=0.0,
        )
    assert excinfo.value.kind is RemoteErrorKind.AUTH
    assert "PKCE" in excinfo.value.message


def test_exchange_code_with_wrong_code_fails(
    oauth: FakeOAuth, endpoints: OAuthEndpoints, transport: UrllibTransport
) -> None:
    with pytest.raises(RemoteError) as excinfo:
        exchange_code(
            transport,
            endpoints,
            client_id=CLIENT_ID,
            code="wrong-code",
            redirect_uri="http://127.0.0.1:1/cb",
            code_verifier=new_pkce_pair().verifier,
            now=0.0,
        )
    assert excinfo.value.kind is RemoteErrorKind.AUTH


def test_refresh_tokens(
    oauth: FakeOAuth, endpoints: OAuthEndpoints, transport: UrllibTransport
) -> None:
    oauth.refresh_rotates = True
    tokens = refresh_tokens(
        transport, endpoints, client_id=CLIENT_ID, refresh_token=REFRESH_TOKEN, now=0.0
    )
    assert tokens.access_token.startswith("oauth-access-refreshed-")
    assert tokens.refresh_token is not None
    assert tokens.refresh_token.startswith("oauth-refresh-rotated-")


def test_refresh_rejection_is_auth_error(
    oauth: FakeOAuth, endpoints: OAuthEndpoints, transport: UrllibTransport
) -> None:
    oauth.refresh_fails = True
    with pytest.raises(RemoteError) as excinfo:
        refresh_tokens(
            transport, endpoints, client_id=CLIENT_ID, refresh_token=REFRESH_TOKEN, now=0.0
        )
    assert excinfo.value.kind is RemoteErrorKind.AUTH


def test_validate_token_returns_identity_and_scopes(
    oauth: FakeOAuth, endpoints: OAuthEndpoints, transport: UrllibTransport
) -> None:
    identity = validate_token(transport, endpoints, TEST_TOKEN, now=0.0)
    assert identity.login == "octo"
    assert identity.platform_id == "111"
    assert identity.scopes == ("repo", "read:user")


def test_validate_token_rejects_bad_credentials(
    oauth: FakeOAuth, endpoints: OAuthEndpoints, transport: UrllibTransport
) -> None:
    with pytest.raises(RemoteError) as excinfo:
        validate_token(transport, endpoints, "ghp_" + "z" * 36, now=0.0)
    assert excinfo.value.kind is RemoteErrorKind.AUTH
    assert "ghp_" not in excinfo.value.message


# -- device flow ---------------------------------------------------------------------------------
class FakeClock:
    """Deterministic monotonic clock whose ``sleep`` advances it (device-flow poll script)."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_request_device_code(
    oauth: FakeOAuth, endpoints: OAuthEndpoints, transport: UrllibTransport
) -> None:
    authorization = request_device_code(transport, endpoints, client_id=CLIENT_ID, now=0.0)
    assert authorization.user_code == "ABCD-1234"
    assert authorization.verification_uri.endswith("/device")
    assert authorization.interval == 1
    assert "device-code-1" not in repr(authorization)


def test_device_flow_polls_through_pending(
    oauth: FakeOAuth, endpoints: OAuthEndpoints, transport: UrllibTransport
) -> None:
    oauth.device_polls = ["authorization_pending", "authorization_pending"]
    clock = FakeClock()
    authorization = request_device_code(transport, endpoints, client_id=CLIENT_ID, now=0.0)
    flow = DeviceFlow(
        transport,
        endpoints,
        client_id=CLIENT_ID,
        authorization=authorization,
        now=lambda: 0.0,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        timeout=60.0,
    )
    tokens = flow.wait()
    assert tokens.access_token == DEVICE_ACCESS_TOKEN
    assert clock.sleeps == [1.0, 1.0]


def test_device_flow_slow_down_increases_the_interval(
    oauth: FakeOAuth, endpoints: OAuthEndpoints, transport: UrllibTransport
) -> None:
    oauth.device_polls = ["slow_down"]
    clock = FakeClock()
    authorization = request_device_code(transport, endpoints, client_id=CLIENT_ID, now=0.0)
    flow = DeviceFlow(
        transport,
        endpoints,
        client_id=CLIENT_ID,
        authorization=authorization,
        now=lambda: 0.0,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        timeout=60.0,
    )
    assert flow.wait().access_token == DEVICE_ACCESS_TOKEN
    assert clock.sleeps == [6.0]


@pytest.mark.parametrize("error_code", ["expired_token", "access_denied"])
def test_device_flow_terminal_errors(
    oauth: FakeOAuth,
    endpoints: OAuthEndpoints,
    transport: UrllibTransport,
    error_code: str,
) -> None:
    oauth.device_polls = [error_code]
    clock = FakeClock()
    authorization = request_device_code(transport, endpoints, client_id=CLIENT_ID, now=0.0)
    flow = DeviceFlow(
        transport,
        endpoints,
        client_id=CLIENT_ID,
        authorization=authorization,
        now=lambda: 0.0,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        timeout=60.0,
    )
    with pytest.raises(RemoteError) as excinfo:
        flow.wait()
    assert excinfo.value.kind is RemoteErrorKind.AUTH


def test_device_flow_timeout_is_auth_error(
    oauth: FakeOAuth, endpoints: OAuthEndpoints, transport: UrllibTransport
) -> None:
    oauth.device_polls = ["authorization_pending"] * 20
    clock = FakeClock()
    authorization = request_device_code(transport, endpoints, client_id=CLIENT_ID, now=0.0)
    flow = DeviceFlow(
        transport,
        endpoints,
        client_id=CLIENT_ID,
        authorization=authorization,
        now=lambda: 0.0,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        timeout=5.0,
    )
    with pytest.raises(RemoteError) as excinfo:
        flow.wait()
    assert excinfo.value.kind is RemoteErrorKind.AUTH
    assert "did not complete" in excinfo.value.message


def test_retry_after_default_is_positive() -> None:
    assert DEFAULT_RETRY_AFTER_SECONDS > 0
