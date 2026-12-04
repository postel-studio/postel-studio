"""G02 D10/D7: the auth + read service surface, end to end over real loopback HTTP.

The service is where vault + account state + OAuth + adapter meet, so these tests assert the
cross-cutting rules that none of the lower layers can prove alone:

- validation before storage (a bad token never becomes "connected");
- tri-state status with no token field anywhere, and a corrupt account file is ``needs_reauth``
  rather than a silent logout;
- one refresh + one replay on 401, then ``needs_reauth`` + erased tokens when it is dead;
- OAuth loopback / device flows actually store a *validated* token and the account metadata;
- the 12 read operations are reachable through the service, and no token shape appears in any
  status/error/account file (D5).
"""

from __future__ import annotations

import ast
import json
import threading
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from postel_studio.remote import (
    READ_OPS,
    Capability,
    CreatePullRequestInput,
    MarkerEnvelope,
)
from postel_studio.remote.errors import RemoteError, RemoteErrorKind
from postel_studio.remote.github.account import AccountState, AccountStore, AuthKind
from postel_studio.remote.github.adapter import GITHUB_PLATFORM_CAPABILITIES
from postel_studio.remote.github.oauth import OAuthEndpoints
from postel_studio.remote.github.service import (
    ACCESS_TOKEN_NAME,
    GITHUB_DIR,
    REFRESH_TOKEN_NAME,
    VAULT_DIR,
    GitHubService,
    OAuthFlow,
    open_github_service,
)
from postel_studio.remote.github.transport import UrllibTransport
from postel_studio.security.vault import Vault
from tests.fixtures.fake_github import BOT_ULID, TEST_TOKEN, FakeGitHub
from tests.fixtures.fake_oauth import (
    ACCESS_TOKEN,
    AUTHORIZED_CODE,
    CLIENT_ID,
    DEVICE_ACCESS_TOKEN,
    REFRESH_TOKEN,
    FakeOAuth,
)
from tests.fixtures.loopback import Response

SERVICE_SOURCE = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "postel_studio"
    / "remote"
    / "github"
    / "service.py"
)


class Clock:
    """A mutable clock so token expiry is testable without sleeping."""

    def __init__(self, value: float = 1000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


@pytest.fixture
def github() -> Iterator[FakeGitHub]:
    with FakeGitHub(page_size=2) as running:
        yield running


@pytest.fixture
def oauth(github: FakeGitHub) -> FakeOAuth:
    fixture = FakeOAuth(github)
    fixture.install()
    return fixture


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def service(github: FakeGitHub, oauth: FakeOAuth, tmp_path: Path, clock: Clock) -> GitHubService:
    return GitHubService(
        "octo",
        "demo",
        vault=Vault(tmp_path / VAULT_DIR, keyring_enabled=False, machine_id="test-machine"),
        account_store=AccountStore(tmp_path / GITHUB_DIR),
        transport=UrllibTransport(timeout=5.0),
        endpoints=OAuthEndpoints(**oauth.endpoints()),
        client_id=CLIENT_ID,
        clock=clock,
        sleep=lambda seconds: None,
    )


def _browse(url: str) -> int:
    try:
        with urllib.request.urlopen(url, timeout=5.0) as response:
            return int(response.status)
    except urllib.error.HTTPError as error:  # pragma: no cover
        return int(error.code)


def _authorize(flow: Any, state: str, *, code: str = AUTHORIZED_CODE) -> threading.Thread:
    redirect = flow.redirect_uri
    thread = threading.Thread(
        target=lambda: _browse(f"{redirect}?code={code}&state={state}"), daemon=True
    )
    thread.start()
    return thread


def _begin(service: GitHubService, oauth: FakeOAuth) -> tuple[OAuthFlow, str, str]:
    """Start the loopback flow, arm the fake PKCE check, return (flow, state, challenge)."""
    flow = service.begin_oauth()
    query = parse_qs(urlparse(flow.authorize_url).query)
    assert query["code_challenge_method"] == ["S256"]
    challenge = query["code_challenge"][0]
    oauth.expected_challenge = challenge
    return flow, query["state"][0], challenge


# -- status and the service surface --------------------------------------------------------------
def test_status_starts_disconnected(service: GitHubService) -> None:
    status = service.status()
    assert status.state is AccountState.DISCONNECTED
    assert status.account is None
    assert status.login is None
    assert status.connected is False


def test_service_surface_exposes_the_twelve_reads(service: GitHubService) -> None:
    for operation in READ_OPS:
        assert callable(getattr(service, operation)), operation
    available = {name for name in dir(service) if not name.startswith("_")}
    assert set(READ_OPS) <= available


# -- PAT import ----------------------------------------------------------------------------------
def test_pat_connect_validates_stores_and_reports_connected(
    service: GitHubService, github: FakeGitHub
) -> None:
    status = service.connect_with_pat(TEST_TOKEN)
    assert status.state is AccountState.CONNECTED
    assert status.login == "octo"
    assert status.auth_kind is AuthKind.PAT
    assert status.scopes == ("repo", "read:user")
    assert service._vault.get(ACCESS_TOKEN_NAME) == TEST_TOKEN
    assert github.requests_for("GET", "/api/user")  # validated against the API
    # Connected means readable — the very next call uses the stored token.
    assert service.get_repo().name == "demo"


def test_bad_pat_is_auth_error_without_token_leak(
    service: GitHubService, github: FakeGitHub
) -> None:
    bad = "ghp_" + "z" * 36
    with pytest.raises(RemoteError) as excinfo:
        service.connect_with_pat(bad)
    assert excinfo.value.kind is RemoteErrorKind.AUTH
    assert bad not in str(excinfo.value)
    assert bad not in excinfo.value.message
    assert service.status().state is AccountState.DISCONNECTED
    assert service._vault.get(ACCESS_TOKEN_NAME) is None


def test_pat_input_validation(service: GitHubService) -> None:
    with pytest.raises(RemoteError) as blank:
        service.connect_with_pat("   ")
    assert blank.value.kind is RemoteErrorKind.AUTH
    with pytest.raises(RemoteError) as multiline:
        service.connect_with_pat("line-one\nline-two")
    assert multiline.value.kind is RemoteErrorKind.AUTH


def test_pat_connect_never_writes_the_token_to_the_account_file(
    service: GitHubService, tmp_path: Path
) -> None:
    service.connect_with_pat(TEST_TOKEN)
    account_file = tmp_path / GITHUB_DIR / "account.json"
    raw = account_file.read_text(encoding="utf-8")
    assert TEST_TOKEN not in raw
    assert "token" not in json.loads(raw)["account"]
    assert (account_file.stat().st_mode & 0o777) == 0o600


# -- OAuth PKCE loopback -------------------------------------------------------------------------
def test_oauth_flow_stores_tokens_after_callback(service: GitHubService, oauth: FakeOAuth) -> None:
    flow, state, _challenge = _begin(service, oauth)
    thread = _authorize(flow, state)
    status = flow.complete(timeout=5.0)
    thread.join(timeout=5.0)

    assert status.state is AccountState.CONNECTED
    assert status.auth_kind is AuthKind.OAUTH
    assert status.account is not None
    assert status.account.client_id == CLIENT_ID
    assert service._vault.get(ACCESS_TOKEN_NAME) == ACCESS_TOKEN
    assert service._vault.get(REFRESH_TOKEN_NAME) == REFRESH_TOKEN
    # The exchange carried a verifier whose S256 the fake server validated.
    bodies = oauth.token_request_bodies()
    assert len(bodies) == 1
    assert isinstance(bodies[0].get("code_verifier"), str)


def test_oauth_wrong_state_stores_nothing(service: GitHubService, oauth: FakeOAuth) -> None:
    flow, _state, _challenge = _begin(service, oauth)
    thread = _authorize(flow, "attacker-state")
    with pytest.raises(RemoteError) as excinfo:
        flow.complete(timeout=5.0)
    thread.join(timeout=5.0)
    assert excinfo.value.kind is RemoteErrorKind.AUTH
    assert "state mismatch" in excinfo.value.message
    assert service.status().state is AccountState.DISCONNECTED


def test_oauth_pkce_failure_stores_nothing(service: GitHubService, oauth: FakeOAuth) -> None:
    flow, state, _challenge = _begin(service, oauth)
    oauth.expected_challenge = "a-different-challenge"
    thread = _authorize(flow, state)
    with pytest.raises(RemoteError) as excinfo:
        flow.complete(timeout=5.0)
    thread.join(timeout=5.0)
    assert excinfo.value.kind is RemoteErrorKind.AUTH
    assert "PKCE" in excinfo.value.message
    assert service.status().state is AccountState.DISCONNECTED


def test_oauth_timeout_stores_nothing(service: GitHubService) -> None:
    flow = service.begin_oauth()
    with pytest.raises(RemoteError) as excinfo:
        flow.complete(timeout=0.2)
    assert excinfo.value.kind is RemoteErrorKind.AUTH
    assert service.status().state is AccountState.DISCONNECTED


def test_oauth_without_client_id_is_auth_error(
    service: GitHubService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("POSTEL_GITHUB_CLIENT_ID", raising=False)
    unconfigured = GitHubService(
        "octo",
        "demo",
        vault=service._vault,
        account_store=service._account_store,
        transport=UrllibTransport(timeout=5.0),
        endpoints=service._endpoints,
        clock=service._clock,
    )
    with pytest.raises(RemoteError) as excinfo:
        unconfigured.begin_oauth()
    assert excinfo.value.kind is RemoteErrorKind.AUTH
    assert "POSTEL_GITHUB_CLIENT_ID" in excinfo.value.message


# -- device flow ---------------------------------------------------------------------------------
def test_device_flow_stores_tokens(service: GitHubService, oauth: FakeOAuth) -> None:
    oauth.device_polls = ["authorization_pending"]
    handle = service.begin_device_flow()
    assert handle.user_code == "ABCD-1234"
    assert handle.verification_uri.endswith("/device")
    status = handle.wait()
    assert status.state is AccountState.CONNECTED
    assert service._vault.get(ACCESS_TOKEN_NAME) == DEVICE_ACCESS_TOKEN


def test_device_flow_denied_is_auth_error(service: GitHubService, oauth: FakeOAuth) -> None:
    oauth.device_polls = ["access_denied"]
    handle = service.begin_device_flow()
    with pytest.raises(RemoteError) as excinfo:
        handle.wait()
    assert excinfo.value.kind is RemoteErrorKind.AUTH
    assert service.status().state is AccountState.DISCONNECTED


# -- refresh lifecycle ---------------------------------------------------------------------------
def test_proactive_refresh_before_request(
    service: GitHubService, oauth: FakeOAuth, clock: Clock
) -> None:
    flow, state, _challenge = _begin(service, oauth)
    _authorize(flow, state)
    flow.complete(timeout=5.0)
    # The token expires at T+3600; move past it and the next read refreshes first.
    clock.value = 5000.0
    assert service.refresh_if_needed() is True
    assert service.get_repo().name == "demo"
    assert any(body.get("grant_type") == "refresh_token" for body in oauth.token_request_bodies())
    assert service.status().state is AccountState.CONNECTED


def test_401_refreshes_once_and_retries(
    service: GitHubService, github: FakeGitHub, oauth: FakeOAuth
) -> None:
    flow, state, _challenge = _begin(service, oauth)
    _authorize(flow, state)
    flow.complete(timeout=5.0)
    github.clear_requests()
    # The first read gets a 401 even though a refresh token exists; the service must refresh once
    # and replay the same read, which then succeeds with the new token.
    github.arm_error(
        "GET", r"/api/repos/octo/demo", Response.json({"message": "Bad credentials"}, status=401)
    )
    assert service.get_repo().name == "demo"
    refreshes = [
        body for body in oauth.token_request_bodies() if body.get("grant_type") == "refresh_token"
    ]
    assert len(refreshes) == 1
    assert len(github.requests_for("GET", "/api/repos/octo/demo")) == 2


def test_refresh_failure_marks_needs_reauth(
    service: GitHubService, github: FakeGitHub, oauth: FakeOAuth
) -> None:
    flow, state, _challenge = _begin(service, oauth)
    _authorize(flow, state)
    flow.complete(timeout=5.0)
    oauth.refresh_fails = True
    github.arm_error(
        "GET", r"/api/repos/octo/demo", Response.json({"message": "Bad credentials"}, status=401)
    )
    with pytest.raises(RemoteError) as excinfo:
        service.get_repo()
    assert excinfo.value.kind is RemoteErrorKind.AUTH
    assert service.status().state is AccountState.NEEDS_REAUTH
    assert service._vault.get(ACCESS_TOKEN_NAME) is None


def test_pat_401_has_no_refresh_path_and_needs_reauth(
    service: GitHubService, github: FakeGitHub
) -> None:
    service.connect_with_pat(TEST_TOKEN)
    github.arm_error(
        "GET", r"/api/repos/octo/demo", Response.json({"message": "Bad credentials"}, status=401)
    )
    with pytest.raises(RemoteError) as excinfo:
        service.get_repo()
    assert excinfo.value.kind is RemoteErrorKind.AUTH
    assert service.status().state is AccountState.NEEDS_REAUTH


# -- account state failures ----------------------------------------------------------------------
def test_corrupt_account_file_is_needs_reauth_not_silent_logout(
    service: GitHubService, tmp_path: Path
) -> None:
    service.connect_with_pat(TEST_TOKEN)
    account_file = tmp_path / GITHUB_DIR / "account.json"
    account_file.write_text("{not json", encoding="utf-8")
    status = service.status()
    assert status.state is AccountState.NEEDS_REAUTH
    assert status.detail is not None and "account file" in status.detail
    with pytest.raises(RemoteError) as excinfo:
        service.get_repo()
    assert excinfo.value.kind is RemoteErrorKind.AUTH


def test_tokens_deleted_but_account_present_is_needs_reauth(service: GitHubService) -> None:
    service.connect_with_pat(TEST_TOKEN)
    service._vault.delete(ACCESS_TOKEN_NAME)
    assert service.status().state is AccountState.NEEDS_REAUTH


def test_disconnect_erases_tokens_and_account(service: GitHubService) -> None:
    service.connect_with_pat(TEST_TOKEN)
    status = service.disconnect()
    assert status.state is AccountState.DISCONNECTED
    assert service._vault.names() == ()
    assert service._account_store.load() is None


# -- reads through the service -------------------------------------------------------------------
def test_every_read_operation_returns_data(service: GitHubService) -> None:
    service.connect_with_pat(TEST_TOKEN)
    assert service.get_repo().id == "octo/demo"
    assert len(service.list_refs()) == 4
    assert any(entry.path == "docs/guide.md" for entry in service.get_tree("main"))
    assert service.get_file("main", "src/app.py").text == "print('hello')\n"
    assert service.get_readme("main").path == "README.md"
    commits = service.list_commits("main")
    assert len(commits.items) == 5
    assert commits.next_cursor is None
    assert service.list_pull_requests().items[0].number == 1
    assert service.get_pull_request(1).title == "Add the read path"
    assert service.list_comments(1)[0].raw_body.startswith("<postel-b-")
    issues = service.list_issues()
    assert [issue.number for issue in issues.items] == [3, 4]
    assert service.get_issue(3).title == "Marker rendering puzzle"
    assert service.list_reviews(1)[0].state.value == "approved"


# -- secrets at the boundary ---------------------------------------------------------------------
def test_status_and_errors_never_contain_the_token(
    service: GitHubService, github: FakeGitHub
) -> None:
    service.connect_with_pat(TEST_TOKEN)
    status = service.status()
    assert TEST_TOKEN not in repr(status)
    assert TEST_TOKEN not in repr(service._vault)
    github.arm_error(
        "GET",
        r"/api/repos/octo/demo",
        Response.json({"message": f"Bad credentials: {TEST_TOKEN}"}, status=500),
    )
    with pytest.raises(RemoteError) as excinfo:
        service.get_repo()
    assert TEST_TOKEN not in str(excinfo.value)
    assert TEST_TOKEN not in excinfo.value.message


def test_service_module_has_no_upper_layer_imports() -> None:
    tree = ast.parse(SERVICE_SOURCE.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    forbidden = ("postel_studio.api", "postel_studio.web", "postel_studio.gitops")
    for name in imported:
        assert not name.startswith(forbidden), f"service imports upper layer {name}"


# -- default factory -----------------------------------------------------------------------------
def test_open_github_service_defaults_to_the_state_root(
    tmp_path: Path, github: FakeGitHub, oauth: FakeOAuth
) -> None:
    service = open_github_service(
        "octo",
        "demo",
        state_root=tmp_path,
        transport=UrllibTransport(timeout=5.0),
        endpoints=OAuthEndpoints(**oauth.endpoints()),
    )
    assert service.status().state is AccountState.DISCONNECTED
    assert (tmp_path / VAULT_DIR).is_dir()
    # The vault was created with the machine-bound fallback (no OS keyring in CI).
    assert (tmp_path / VAULT_DIR / "master.key").is_file()


# -- write surface (G04 D6) ----------------------------------------------------------------------
WRITE_NUMBER = 3
WRITE_PATH = f"/api/repos/octo/demo/issues/{WRITE_NUMBER}/comments"
WRITE_PATTERN = rf"/api/repos/octo/demo/issues/{WRITE_NUMBER}/comments"
COMMENT_MARKER = f"<postel-b-{BOT_ULID}>"
WRITE_BODY = f"{COMMENT_MARKER}\r\nhello from the Bot\n"


def test_service_write_surface_exposes_comment_and_pull_request(service: GitHubService) -> None:
    available = {name for name in dir(service) if not name.startswith("_")}
    assert {"post_comment", "create_pull_request"} <= available
    for name in ("post_comment", "create_pull_request"):
        assert callable(getattr(service, name)), name


def test_service_capabilities_advertise_the_platform_set(
    service: GitHubService,
) -> None:
    """G08: the service mirrors the adapter's platform truth, review + forks_read included."""
    capabilities = service.capabilities()
    assert capabilities == GITHUB_PLATFORM_CAPABILITIES
    assert capabilities == frozenset(
        {
            Capability.READ,
            Capability.COMMENT,
            Capability.PULL_REQUEST,
            Capability.REVIEW,
            Capability.FORKS_READ,
        }
    )


def test_service_post_comment_end_to_end(service: GitHubService, github: FakeGitHub) -> None:
    service.connect_with_pat(TEST_TOKEN)
    comment = service.post_comment(WRITE_NUMBER, WRITE_BODY, MarkerEnvelope(marker=COMMENT_MARKER))
    assert comment.raw_body == WRITE_BODY
    posted = github.requests_for("POST", WRITE_PATH)
    assert len(posted) == 1
    payload = json.loads(posted[0].body.decode("utf-8"))
    assert payload["body"] == WRITE_BODY


def test_service_create_pull_request_end_to_end(service: GitHubService) -> None:
    service.connect_with_pat(TEST_TOKEN)
    pull = service.create_pull_request(
        CreatePullRequestInput(head="test", base="main", title="Ship the write path", body="body")
    )
    assert pull.number == 3
    assert pull.head == "test"
    assert pull.base == "main"


def test_service_write_401_refreshes_once_and_replays(
    service: GitHubService, github: FakeGitHub, oauth: FakeOAuth
) -> None:
    flow, state, _challenge = _begin(service, oauth)
    _authorize(flow, state)
    flow.complete(timeout=5.0)
    github.clear_requests()
    # The first POST gets a 401; the service must refresh once and replay the write.
    github.arm_error(
        "POST", WRITE_PATTERN, Response.json({"message": "Bad credentials"}, status=401)
    )
    comment = service.post_comment(WRITE_NUMBER, WRITE_BODY, MarkerEnvelope(marker=COMMENT_MARKER))
    assert comment.raw_body == WRITE_BODY
    refreshes = [
        body for body in oauth.token_request_bodies() if body.get("grant_type") == "refresh_token"
    ]
    assert len(refreshes) == 1
    assert len(github.requests_for("POST", WRITE_PATH)) == 2


def test_service_write_second_401_marks_needs_reauth(
    service: GitHubService, github: FakeGitHub, oauth: FakeOAuth
) -> None:
    flow, state, _challenge = _begin(service, oauth)
    _authorize(flow, state)
    flow.complete(timeout=5.0)
    for _ in range(2):
        github.arm_error(
            "POST", WRITE_PATTERN, Response.json({"message": "Bad credentials"}, status=401)
        )
    with pytest.raises(RemoteError) as excinfo:
        service.post_comment(WRITE_NUMBER, WRITE_BODY, MarkerEnvelope(marker=COMMENT_MARKER))
    assert excinfo.value.kind is RemoteErrorKind.AUTH
    assert service.status().state is AccountState.NEEDS_REAUTH
    assert service._vault.get(ACCESS_TOKEN_NAME) is None


def test_service_write_errors_never_contain_the_token(
    service: GitHubService, github: FakeGitHub
) -> None:
    service.connect_with_pat(TEST_TOKEN)
    github.arm_error(
        "POST",
        WRITE_PATTERN,
        Response.json({"message": f"Bad credentials for {TEST_TOKEN}"}, status=403),
    )
    with pytest.raises(RemoteError) as excinfo:
        service.post_comment(WRITE_NUMBER, WRITE_BODY, MarkerEnvelope(marker=COMMENT_MARKER))
    assert excinfo.value.kind is RemoteErrorKind.FORBIDDEN
    assert TEST_TOKEN not in excinfo.value.message
    assert TEST_TOKEN not in str(excinfo.value)
    assert "***" in excinfo.value.message
