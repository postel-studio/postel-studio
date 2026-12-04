"""GitHub auth + read + write service surface for later WS/UI slices (G02 D10, G04 D6).

This is the layer a later slice calls. It composes four pieces that are individually testable:

- the **vault** (``github.access_token`` / ``github.refresh_token``) — tokens only ever live here;
- the **account store** (non-secret metadata, tri-state status);
- the **OAuth client** (PKCE loopback / device flow / refresh) from ``oauth.py``;
- the **adapter** from ``adapter.py`` (12 reads + the 2 writes of G04).

The service owns the three behaviours that need all of them together:

1. **Validate before store** — a PAT/OAuth token is verified with ``GET /user`` *before* it enters
   the vault, so "connected" always means "GitHub accepted this token just now".
2. **One refresh + one retry on 401** (17 §6) — the adapter raises ``auth``; the service refreshes
   once and replays the operation exactly once (reads *and* writes: a 401 means GitHub did not
   execute the call, so the replay cannot duplicate). A second failure means the credential is
   dead: the tokens are erased and the account becomes ``needs_reauth`` (never a silent
   `disconnected`).
3. **Nothing token-shaped leaves this module** — every error message is passed through the single
   redactor (D5) at the boundary, and :class:`AccountStatus` has no token field at all.

No WS method, HTTP route, page or error code is added here (D04/U04 own those); the factory in this
module exists so the eventual assembly is a single call.
"""

from __future__ import annotations

import base64
import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, TypeVar

from postel_studio.remote.errors import RemoteError, RemoteErrorKind
from postel_studio.remote.github.account import (
    AccountState,
    AccountStatus,
    AccountStore,
    AccountStoreError,
    AuthKind,
    GitHubAccount,
)
from postel_studio.remote.github.adapter import (
    DEFAULT_MAX_PAGES,
    DEFAULT_PAGE_SIZE,
    GitHubAdapter,
)
from postel_studio.remote.github.errors import error
from postel_studio.remote.github.oauth import (
    DEFAULT_FLOW_TIMEOUT_SECONDS,
    DEFAULT_SCOPES,
    LoopbackCallback,
    OAuthEndpoints,
    TokenSet,
    build_authorize_url,
    exchange_code,
    new_pkce_pair,
    new_state,
    refresh_tokens,
    request_device_code,
    resolve_client_id,
    validate_token,
)
from postel_studio.remote.github.oauth import DeviceFlow as _DeviceFlow
from postel_studio.remote.github.retry import RetryPolicy
from postel_studio.remote.github.transport import (
    DEFAULT_TIMEOUT_SECONDS,
    Transport,
    UrllibTransport,
)
from postel_studio.remote.pagination import Cursor
from postel_studio.remote.types import (
    Capabilities,
    Comment,
    Commit,
    CreatePullRequestInput,
    FileContent,
    ForkSummary,
    Issue,
    IssueState,
    MarkerEnvelope,
    Page,
    PullRequest,
    PullRequestState,
    Readme,
    Ref,
    RepoRef,
    Review,
    ReviewSubmission,
    TreeEntry,
)
from postel_studio.security.redact import redact_url
from postel_studio.security.vault import Vault, VaultError
from postel_studio.storage import paths

#: Vault entry names (D4). Fixed strings: a rename silently orphans every stored token.
ACCESS_TOKEN_NAME: Final = "github.access_token"
REFRESH_TOKEN_NAME: Final = "github.refresh_token"

#: Directory names under the state root, used only by the default factory (D7).
VAULT_DIR: Final = "vault"
GITHUB_DIR: Final = "github"

#: Refresh a little before expiry so a request never carries a token that dies mid-flight.
TOKEN_REFRESH_SKEW_SECONDS: Final = 60.0

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class GitCredential:
    """A vault token re-expressed as git child-environment config (V06 D6).

    ``env`` is the ``GIT_CONFIG_COUNT`` / ``GIT_CONFIG_KEY_0`` / ``GIT_CONFIG_VALUE_0`` triple git
    needs to send one scoped ``Authorization`` header. The token itself never appears in a field,
    a ``repr`` or an error: only the base64 header value inside ``env`` (and that base64 *is* the
    credential — it is the child-process environment, not a log line). ``source`` says which vault
    entry produced it, for the audit trail; it is never a secret.
    """

    env: Mapping[str, str]
    source: str

    def __repr__(self) -> str:  # pragma: no cover - exercised by the leak tests
        return f"GitCredential(source={self.source!r}, keys={sorted(self.env)!r})"


class OAuthFlow:
    """An in-progress browser flow: open the URL, then wait for the loopback callback (D6)."""

    def __init__(
        self,
        service: GitHubService,
        *,
        callback: LoopbackCallback,
        client_id: str,
        state: str,
        code_verifier: str,
        scopes: tuple[str, ...],
        authorize_url: str,
    ) -> None:
        self._service = service
        self._callback = callback
        self._client_id = client_id
        self._state = state
        self._code_verifier = code_verifier
        self._scopes = scopes
        self._authorize_url = authorize_url

    @property
    def authorize_url(self) -> str:
        """The URL to open in the system browser (contains the PKCE challenge, not the verifier)."""
        return self._authorize_url

    @property
    def redirect_uri(self) -> str:
        """The loopback redirect the browser will come back to (ephemeral port)."""
        return self._callback.redirect_uri

    def complete(self, *, timeout: float = DEFAULT_FLOW_TIMEOUT_SECONDS) -> AccountStatus:
        """Wait for the callback, exchange the code (PKCE), validate and store the account."""
        try:
            code = self._callback.wait(self._state, timeout=timeout)
            tokens = exchange_code(
                self._service._transport,
                self._service._endpoints,
                client_id=self._client_id,
                code=code,
                redirect_uri=self._callback.redirect_uri,
                code_verifier=self._code_verifier,
                now=self._service._now(),
            )
            return self._service._finish_connect(
                tokens,
                auth_kind=AuthKind.OAUTH,
                client_id=self._client_id,
            )
        finally:
            self._callback.close()

    def cancel(self) -> None:
        """Close the loopback server without completing (the user cancelled the dialog)."""
        self._callback.close()

    def __repr__(self) -> str:
        # The verifier/state are intentionally absent: repr ends up in tracebacks.
        return f"OAuthFlow(client_id={self._client_id!r}, scopes={self._scopes!r})"


class DeviceFlowHandle:
    """An in-progress device flow: show the code, then :meth:`wait` for approval (D6)."""

    def __init__(self, service: GitHubService, *, client_id: str, flow: _DeviceFlow) -> None:
        self._service = service
        self._client_id = client_id
        self._flow = flow

    @property
    def user_code(self) -> str:
        return self._flow.user_code

    @property
    def verification_uri(self) -> str:
        return self._flow.verification_uri

    @property
    def expires_in(self) -> int:
        return self._flow.expires_in

    def wait(self) -> AccountStatus:
        """Poll until the user approves, then validate and store the account."""
        tokens = self._flow.wait()
        return self._service._finish_connect(
            tokens, auth_kind=AuthKind.OAUTH, client_id=self._client_id
        )

    def __repr__(self) -> str:
        return f"DeviceFlowHandle(user_code={self.user_code!r})"


class GitHubService:
    """Auth + read + write surface bound to one repository (doc 17 §4/§6; G02 D10, G04 D6)."""

    def __init__(
        self,
        owner: str,
        name: str,
        *,
        vault: Vault,
        account_store: AccountStore,
        transport: Transport,
        endpoints: OAuthEndpoints | None = None,
        client_id: str | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
        page_size: int = DEFAULT_PAGE_SIZE,
        max_pages: int = DEFAULT_MAX_PAGES,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        retry_policy: RetryPolicy | None = None,
        rand: Callable[[], float] = random.random,
    ) -> None:
        if not owner or not name:
            raise ValueError("GitHubService needs a non-empty owner and repository name")
        self._owner = owner
        self._name = name
        self._vault = vault
        self._account_store = account_store
        self._transport = transport
        self._endpoints = endpoints or OAuthEndpoints()
        self._client_id = client_id
        self._clock = clock
        self._sleep = sleep
        self._page_size = page_size
        self._max_pages = max_pages
        self._timeout = timeout
        self._retry_policy = retry_policy if retry_policy is not None else RetryPolicy()
        self._rand = rand

    # -- status ----------------------------------------------------------------------------------
    def status(self) -> AccountStatus:
        """Tri-state status (D7). A broken vault/account file becomes ``needs_reauth`` + detail."""
        try:
            account = self._account_store.load()
        except AccountStoreError as exc:
            return AccountStatus(state=AccountState.NEEDS_REAUTH, detail=redact_url(str(exc)))
        try:
            access_token = self._vault.get(ACCESS_TOKEN_NAME)
            refresh_token = self._vault.get(REFRESH_TOKEN_NAME)
        except VaultError as exc:
            return AccountStatus(
                state=AccountState.NEEDS_REAUTH,
                account=account,
                detail=redact_url(str(exc)),
            )
        if account is None:
            return AccountStatus(state=AccountState.DISCONNECTED)
        if access_token is None:
            return AccountStatus(state=AccountState.NEEDS_REAUTH, account=account)
        if (
            account.expires_at is not None
            and account.expires_at - TOKEN_REFRESH_SKEW_SECONDS <= self._now()
            and refresh_token is None
        ):
            return AccountStatus(state=AccountState.NEEDS_REAUTH, account=account)
        return AccountStatus(state=AccountState.CONNECTED, account=account)

    def capabilities(self) -> Capabilities:
        """The effective capability set of the GitHub adapter (G04 D6/17 §4).

        A later UI slice can hide an action it cannot perform instead of discovering ``forbidden``
        at the first click. Since G08 the platform set is ``read + comment + pull_request + review +
        forks_read`` (U31 landed); a reduced instance can still advertise less.
        """
        return self.adapter().capabilities()

    # -- connect ---------------------------------------------------------------------------------
    def connect_with_pat(self, token: str) -> AccountStatus:
        """Validate a PAT against ``GET /user``, store it in the vault, report connected (17 §6)."""
        cleaned = token.strip()
        if not cleaned:
            raise error(
                RemoteErrorKind.AUTH, "a personal access token is required", op="github.connect"
            )
        if any(character in cleaned for character in "\r\n"):
            raise error(
                RemoteErrorKind.AUTH,
                "a personal access token must be a single line",
                op="github.connect",
            )
        identity = validate_token(self._transport, self._endpoints, cleaned, now=self._now())
        account = GitHubAccount(
            login=identity.login,
            platform_id=identity.platform_id,
            display_name=identity.display_name,
            scopes=identity.scopes,
            auth_kind=AuthKind.PAT,
            connected_at=self._now(),
            expires_at=None,
            client_id=None,
        )
        self._store_connection(
            account,
            TokenSet(
                access_token=cleaned,
                token_type="bearer",
                scopes=identity.scopes,
            ),
        )
        return AccountStatus(state=AccountState.CONNECTED, account=account)

    def begin_oauth(
        self,
        *,
        client_id: str | None = None,
        scopes: tuple[str, ...] = DEFAULT_SCOPES,
    ) -> OAuthFlow:
        """Start the PKCE loopback flow: returns the URL to open and a completion handle."""
        resolved_client_id = resolve_client_id(client_id or self._client_id)
        callback = LoopbackCallback()
        callback.start()
        try:
            pkce = new_pkce_pair()
            state = new_state()
            authorize_url = build_authorize_url(
                self._endpoints,
                client_id=resolved_client_id,
                redirect_uri=callback.redirect_uri,
                scopes=scopes,
                state=state,
                code_challenge=pkce.challenge,
            )
        except BaseException:
            callback.close()
            raise
        return OAuthFlow(
            self,
            callback=callback,
            client_id=resolved_client_id,
            state=state,
            code_verifier=pkce.verifier,
            scopes=scopes,
            authorize_url=authorize_url,
        )

    def begin_device_flow(
        self,
        *,
        client_id: str | None = None,
        scopes: tuple[str, ...] = DEFAULT_SCOPES,
    ) -> DeviceFlowHandle:
        """Start the device flow fallback (17 §6): show ``user_code`` then :meth:`wait`."""
        resolved_client_id = resolve_client_id(client_id or self._client_id)
        authorization = request_device_code(
            self._transport,
            self._endpoints,
            client_id=resolved_client_id,
            scopes=scopes,
            now=self._now(),
        )
        flow = _DeviceFlow(
            self._transport,
            self._endpoints,
            client_id=resolved_client_id,
            authorization=authorization,
            now=self._clock,
            sleep=self._sleep,
        )
        return DeviceFlowHandle(self, client_id=resolved_client_id, flow=flow)

    def disconnect(self) -> AccountStatus:
        """Erase the tokens and the account metadata (best-effort: local erase only, §2)."""
        problem: VaultError | None = None
        for name in (ACCESS_TOKEN_NAME, REFRESH_TOKEN_NAME):
            try:
                self._vault.delete(name)
            except VaultError as exc:
                problem = exc
        self._account_store.clear()
        if problem is not None:
            raise problem
        return self.status()

    # -- token lifecycle -------------------------------------------------------------------------
    def refresh_if_needed(self) -> bool:
        """Refresh when the access token is at/near expiry; returns whether a refresh happened."""
        return self._refresh(force=False)

    def _refresh(self, *, force: bool) -> bool:
        try:
            account = self._account_store.load()
        except AccountStoreError as exc:
            raise error(
                RemoteErrorKind.AUTH,
                f"the GitHub account state is unreadable ({exc}); re-authorise the account",
                op="github.refresh",
            ) from None
        if account is None:
            return False
        expires_at = account.expires_at
        if not force and (
            expires_at is None or expires_at - TOKEN_REFRESH_SKEW_SECONDS > self._now()
        ):
            return False
        refresh = self._vault.get(REFRESH_TOKEN_NAME)
        if not refresh:
            return False
        client_id = resolve_client_id(account.client_id or self._client_id)
        try:
            tokens = refresh_tokens(
                self._transport,
                self._endpoints,
                client_id=client_id,
                refresh_token=refresh,
                now=self._now(),
            )
        except RemoteError as exc:
            if exc.kind is RemoteErrorKind.AUTH:
                self._mark_needs_reauth()
            raise self._redacted(exc) from None
        self._store_connection(
            _with_expiry(account, tokens.expires_at, client_id),
            tokens,
        )
        return True

    def _mark_needs_reauth(self) -> None:
        """Erase the dead tokens; the account row stays so the UI can say "re-authorise"."""
        for name in (ACCESS_TOKEN_NAME, REFRESH_TOKEN_NAME):
            try:
                self._vault.delete(name)
            except VaultError:
                continue

    def _token_for_request(self) -> str:
        """Token provider handed to the adapter: refreshes when needed, never logs the value."""
        self._refresh(force=False)
        token = self._vault.get(ACCESS_TOKEN_NAME)
        if token is None:
            raise error(
                RemoteErrorKind.AUTH,
                "GitHub is not connected; connect an account or import a PAT",
                op="github.token",
            )
        return token

    # -- git transport credential (V06 D6, additive) -------------------------------------------
    def git_credential(self, config_key: str) -> GitCredential:
        """The vault token as git child-environment config for one scoped ``extraHeader`` key (V06).

        This is the **only** way the sync path reaches a token, and it goes through
        :meth:`_token_for_request` — the same refresh-before-expiry path the HTTP adapter uses. It
        never returns a raw token: the value is the base64 ``user:token`` pair git needs, scoped to
        one URL by ``config_key`` (``http.<url>.extraHeader``).

        Why an environment triple instead of ``-c`` on the argv: V06 D6 requires the credential to
        be invisible to a process listing, and ``-c http.…=Authorization…`` puts it in ``/proc``.
        """
        token = self._token_for_request()
        if "\n" in token or "\r" in token or "\x00" in token:
            raise error(
                RemoteErrorKind.AUTH,
                "the stored GitHub token is malformed; reconnect the account",
                op="github.git_credential",
            )
        # Function-local import: `git_credentials` imports *this* module's types, so a module-level
        # import here would be a cycle at load time (it would crash `open_github_service`).
        from postel_studio.remote.github.git_credentials import (
            HEADER_PREFIX,
            TOKEN_USERNAME,
        )

        encoded = base64.b64encode(f"{TOKEN_USERNAME}:{token}".encode()).decode("ascii")
        env: dict[str, str] = {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": config_key,
            "GIT_CONFIG_VALUE_0": f"{HEADER_PREFIX}{encoded}",
        }
        return GitCredential(env=env, source=ACCESS_TOKEN_NAME)

    def _store_connection(self, account: GitHubAccount, tokens: TokenSet) -> None:
        """Persist the token(s) in the vault and the non-secret metadata in the account file."""
        try:
            self._vault.put(ACCESS_TOKEN_NAME, tokens.access_token)
            if tokens.refresh_token:
                self._vault.put(REFRESH_TOKEN_NAME, tokens.refresh_token)
            else:
                self._vault.delete(REFRESH_TOKEN_NAME)
            self._account_store.save(account)
        except BaseException:
            # Do not leave half a connection behind: a stored token with no account is a trap.
            for name in (ACCESS_TOKEN_NAME, REFRESH_TOKEN_NAME):
                try:
                    self._vault.delete(name)
                except VaultError:
                    continue
            raise

    def _finish_connect(
        self, tokens: TokenSet, *, auth_kind: AuthKind, client_id: str
    ) -> AccountStatus:
        """Shared tail of both OAuth flows: validate, store, report connected."""
        identity = validate_token(
            self._transport, self._endpoints, tokens.access_token, now=self._now()
        )
        scopes = tokens.scopes or identity.scopes
        account = GitHubAccount(
            login=identity.login,
            platform_id=identity.platform_id,
            display_name=identity.display_name,
            scopes=scopes,
            auth_kind=auth_kind,
            connected_at=self._now(),
            expires_at=tokens.expires_at,
            client_id=client_id,
        )
        self._store_connection(account, tokens)
        return AccountStatus(state=AccountState.CONNECTED, account=account)

    # -- read surface (the 12 PRP read operations) -----------------------------------------------
    def get_repo(self) -> RepoRef:
        return self._call("get_repo", lambda adapter: adapter.get_repo())

    def list_refs(self) -> tuple[Ref, ...]:
        return self._call("list_refs", lambda adapter: adapter.list_refs())

    def get_tree(self, ref: str) -> tuple[TreeEntry, ...]:
        return self._call("get_tree", lambda adapter: adapter.get_tree(ref))

    def get_file(self, ref: str, path: str) -> FileContent:
        return self._call("get_file", lambda adapter: adapter.get_file(ref, path))

    def get_readme(self, ref: str) -> Readme:
        return self._call("get_readme", lambda adapter: adapter.get_readme(ref))

    def list_commits(self, ref: str, page: Cursor | None = None) -> Page[Commit]:
        return self._call("list_commits", lambda adapter: adapter.list_commits(ref, page))

    def list_pull_requests(
        self, state: PullRequestState | None = None, page: Cursor | None = None
    ) -> Page[PullRequest]:
        return self._call(
            "list_pull_requests", lambda adapter: adapter.list_pull_requests(state, page)
        )

    def get_pull_request(self, number: int) -> PullRequest:
        return self._call("get_pull_request", lambda adapter: adapter.get_pull_request(number))

    def list_comments(self, number: int) -> tuple[Comment, ...]:
        return self._call("list_comments", lambda adapter: adapter.list_comments(number))

    def list_issues(
        self, state: IssueState | None = None, page: Cursor | None = None
    ) -> Page[Issue]:
        return self._call("list_issues", lambda adapter: adapter.list_issues(state, page))

    def get_issue(self, number: int) -> Issue:
        return self._call("get_issue", lambda adapter: adapter.get_issue(number))

    def list_reviews(self, number: int) -> tuple[Review, ...]:
        return self._call("list_reviews", lambda adapter: adapter.list_reviews(number))

    def list_forks(self, page: Cursor | None = None) -> Page[ForkSummary]:
        """Forks of the bound repository (G08, optional read: requires ``forks_read``)."""
        return self._call("list_forks", lambda adapter: adapter.list_forks(page))

    # -- write surface (the two PRP write operations, G04 D6) ------------------------------------
    def post_comment(self, number: int, body: str, marker_envelope: MarkerEnvelope) -> Comment:
        """Post a comment (body verbatim, idempotent by marker) through the 401-refresh wrapper."""
        return self._call(
            "post_comment", lambda adapter: adapter.post_comment(number, body, marker_envelope)
        )

    def create_pull_request(self, params: CreatePullRequestInput) -> PullRequest:
        """Open a pull request; duplicate/invalid head-base is ``conflict`` (G04 D4/D6)."""
        return self._call(
            "create_pull_request", lambda adapter: adapter.create_pull_request(params)
        )

    def submit_review(self, number: int, review: ReviewSubmission) -> Review:
        """Submit a review (G08/U31); the body is the reviewer's text, carried verbatim."""
        return self._call("submit_review", lambda adapter: adapter.submit_review(number, review))

    # -- internals -------------------------------------------------------------------------------
    def adapter(self) -> GitHubAdapter:
        """Build the write-capable adapter whose token provider refreshes when needed.

        ``expected_author`` is the connected account's login (Q02 G1): the comment idempotency key
        is the Bot marker, which is public, so "a comment that starts with our marker" is only our
        earlier attempt when *we* wrote it. :meth:`_author_login` never raises — when the account
        cannot be read the lookup proves nobody's authorship, which is the fail-closed direction.
        """
        return GitHubAdapter(
            self._owner,
            self._name,
            token_provider=self._token_for_request,
            transport=self._transport,
            api_base=self._endpoints.api_base,
            page_size=self._page_size,
            max_pages=self._max_pages,
            clock=self._clock,
            retry_policy=self._retry_policy,
            sleep=self._sleep,
            rand=self._rand,
            expected_author=self._author_login(),
        )

    def _author_login(self) -> str | None:
        """The connected account's login, or ``None`` when it is unknown (never raises).

        Read on demand from the token-free account file the same way :meth:`status` does; a
        corrupt/missing file means "not connected", and a caller that cannot name the account simply
        cannot prove authorship of a comment (Q02 G1).
        """
        try:
            account = self._account_store.load()
        except AccountStoreError:
            return None
        return None if account is None else account.login

    def _call(self, op: str, action: Callable[[GitHubAdapter], T]) -> T:
        """One operation with exactly one refresh-and-replay when GitHub answers 401 (17 §6).

        Used by reads and writes alike: a 401 means GitHub rejected the call without executing it,
        so replaying is safe; the comment's marker idempotency (G04 D3) is the second line of
        defence for the write path. A second 401 means the credential is dead (``needs_reauth``).
        """
        try:
            return action(self.adapter())
        except RemoteError as exc:
            refreshed = False
            if exc.kind is RemoteErrorKind.AUTH:
                refreshed = self._refresh_after_401()
            if refreshed:
                try:
                    return action(self.adapter())
                except RemoteError as second:
                    if second.kind is RemoteErrorKind.AUTH:
                        self._mark_needs_reauth()
                    raise self._redacted(second) from None
            if exc.kind is RemoteErrorKind.AUTH:
                self._mark_needs_reauth()
            raise self._redacted(exc) from None

    def _refresh_after_401(self) -> bool:
        """True when one refresh succeeded (the caller replays the read once)."""
        try:
            return self._refresh(force=True)
        except RemoteError:
            return False

    @staticmethod
    def _redacted(exc: RemoteError) -> RemoteError:
        """Boundary redaction (D5, C05): no credential may escape the service, even from a body.

        ``redact_url``, not ``redact``: this is the second funnel every adapter/OAuth failure
        crosses, so it must cover the URL-userinfo case too rather than trust the inner
        constructor. An adapter built before this rule (or a future one) would otherwise hand a
        userinfo password straight through a filter that only knows token shapes.
        """
        safe = redact_url(exc.message)
        if safe == exc.message:
            return exc
        return RemoteError(exc.kind, safe, retry_after=exc.retry_after, op=exc.op)

    def _now(self) -> float:
        return self._clock()


def _with_expiry(account: GitHubAccount, expires_at: float | None, client_id: str) -> GitHubAccount:
    """Return the account with refreshed expiry/client-id (frozen dataclass → rebuild)."""
    return GitHubAccount(
        login=account.login,
        platform_id=account.platform_id,
        display_name=account.display_name,
        scopes=account.scopes,
        auth_kind=account.auth_kind,
        connected_at=account.connected_at,
        expires_at=expires_at,
        client_id=client_id,
    )


def open_github_service(
    owner: str,
    name: str,
    *,
    state_root: Path | None = None,
    vault: Vault | None = None,
    account_store: AccountStore | None = None,
    transport: Transport | None = None,
    endpoints: OAuthEndpoints | None = None,
    client_id: str | None = None,
    clock: Callable[[], float] = time.time,
) -> GitHubService:
    """Default factory: the only place that reads ``storage.paths`` (D1/D7).

    Everything else is injected, which is what makes the service testable against a temporary state
    root and a loopback transport. The eventual ``api/app.py`` wiring is one call to this function;
    that wiring belongs to a later slice (Q3).
    """
    root = state_root if state_root is not None else paths.state_root()
    return GitHubService(
        owner,
        name,
        vault=vault or Vault(root / VAULT_DIR),
        account_store=account_store or AccountStore(root / GITHUB_DIR),
        transport=transport or UrllibTransport(),
        endpoints=endpoints,
        client_id=client_id,
        clock=clock,
    )


__all__ = [
    "ACCESS_TOKEN_NAME",
    "GITHUB_DIR",
    "REFRESH_TOKEN_NAME",
    "TOKEN_REFRESH_SKEW_SECONDS",
    "VAULT_DIR",
    "DeviceFlowHandle",
    "GitHubService",
    "OAuthFlow",
    "open_github_service",
]
