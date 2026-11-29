"""GitHub side of the PRP seam (G02): transport, read adapter, OAuth, account state, service.

Module map (each has its own layer registration in ``scripts/gate-layers.py``):

- :mod:`postel_studio.remote.github.transport` — the one stdlib ``urllib`` transport; the only place
  that knows URL syntax and HTTP status objects;
- :mod:`postel_studio.remote.github.errors` — GitHub HTTP status → the closed 7-kind PRP taxonomy,
  with ``retry_after`` derivation and boundary redaction (shared by adapter and OAuth);
- :mod:`postel_studio.remote.github.adapter` — ``RemoteAdapter`` read implementation (12 ops),
  no network imports of its own;
- :mod:`postel_studio.remote.github.oauth` — PKCE + loopback callback, device flow, token
  exchange/refresh, ``GET /user`` validation;
- :mod:`postel_studio.remote.github.account` — the token-free account state JSON (until D03);
- :mod:`postel_studio.remote.github.service` — the auth + read service surface for later WS/UI
  slices, including the one-refresh-on-401 rule.

Scope ruling D8: the adapter implements the whole **read** half of the frozen interface and
advertises ``{read}``; the write half is G04/G05. Doc 17 §4's platform capabilities
(``read + comment + pull_request``, never ``review`` per U31) are recorded in
``GITHUB_PLATFORM_CAPABILITIES`` for the write slice.
"""

from __future__ import annotations

from postel_studio.remote.github.account import (
    ACCOUNT_FILE,
    ACCOUNT_VERSION,
    AccountState,
    AccountStatus,
    AccountStore,
    AccountStoreError,
    AuthKind,
    GitHubAccount,
)
from postel_studio.remote.github.adapter import (
    DEFAULT_API_BASE,
    DEFAULT_MAX_PAGES,
    DEFAULT_PAGE_SIZE,
    ETAG_CACHE_ENTRIES,
    GITHUB_PLATFORM_CAPABILITIES,
    GITHUB_READ_CAPABILITIES,
    GitHubAdapter,
    GitHubReadAdapter,
    TokenProvider,
)
from postel_studio.remote.github.errors import (
    DEFAULT_RETRY_AFTER_SECONDS,
    error,
    error_message,
    is_rate_limited,
    malformed,
    raise_for_response,
    retry_after,
)
from postel_studio.remote.github.oauth import (
    BUNDLED_CLIENT_ID,
    CALLBACK_PATH,
    CLIENT_ID_ENV,
    DEFAULT_FLOW_TIMEOUT_SECONDS,
    DEFAULT_SCOPES,
    DEVICE_FLOW_TIMEOUT_SECONDS,
    DEVICE_GRANT,
    DeviceAuthorization,
    DeviceFlow,
    GitHubIdentity,
    LoopbackCallback,
    OAuthEndpoints,
    PKCEPair,
    TokenSet,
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
from postel_studio.remote.github.retry import (
    BASE_DELAY_SECONDS,
    JITTER_FRACTION,
    MAX_ATTEMPTS,
    MAX_DELAY_SECONDS,
    RetryPolicy,
)
from postel_studio.remote.github.service import (
    ACCESS_TOKEN_NAME,
    GITHUB_DIR,
    REFRESH_TOKEN_NAME,
    TOKEN_REFRESH_SKEW_SECONDS,
    VAULT_DIR,
    DeviceFlowHandle,
    GitHubService,
    OAuthFlow,
    open_github_service,
)
from postel_studio.remote.github.transport import (
    DEFAULT_API_VERSION,
    DEFAULT_TIMEOUT_SECONDS,
    DEFAULT_USER_AGENT,
    HttpResponse,
    Transport,
    TransportError,
    UrllibTransport,
    build_url,
)

__all__ = [
    "ACCESS_TOKEN_NAME",
    "ACCOUNT_FILE",
    "ACCOUNT_VERSION",
    "BASE_DELAY_SECONDS",
    "BUNDLED_CLIENT_ID",
    "CALLBACK_PATH",
    "CLIENT_ID_ENV",
    "DEFAULT_API_BASE",
    "DEFAULT_API_VERSION",
    "DEFAULT_FLOW_TIMEOUT_SECONDS",
    "DEFAULT_MAX_PAGES",
    "DEFAULT_PAGE_SIZE",
    "DEFAULT_RETRY_AFTER_SECONDS",
    "DEFAULT_SCOPES",
    "DEFAULT_TIMEOUT_SECONDS",
    "DEFAULT_USER_AGENT",
    "DEVICE_FLOW_TIMEOUT_SECONDS",
    "DEVICE_GRANT",
    "ETAG_CACHE_ENTRIES",
    "GITHUB_DIR",
    "GITHUB_PLATFORM_CAPABILITIES",
    "GITHUB_READ_CAPABILITIES",
    "JITTER_FRACTION",
    "MAX_ATTEMPTS",
    "MAX_DELAY_SECONDS",
    "REFRESH_TOKEN_NAME",
    "TOKEN_REFRESH_SKEW_SECONDS",
    "VAULT_DIR",
    "AccountState",
    "AccountStatus",
    "AccountStore",
    "AccountStoreError",
    "AuthKind",
    "DeviceAuthorization",
    "DeviceFlow",
    "DeviceFlowHandle",
    "GitHubAccount",
    "GitHubAdapter",
    "GitHubIdentity",
    "GitHubReadAdapter",
    "GitHubService",
    "HttpResponse",
    "LoopbackCallback",
    "OAuthEndpoints",
    "OAuthFlow",
    "PKCEPair",
    "RetryPolicy",
    "TokenProvider",
    "TokenSet",
    "Transport",
    "TransportError",
    "UrllibTransport",
    "build_authorize_url",
    "build_url",
    "error",
    "error_message",
    "exchange_code",
    "is_rate_limited",
    "malformed",
    "new_pkce_pair",
    "new_state",
    "open_github_service",
    "raise_for_response",
    "refresh_tokens",
    "request_device_code",
    "resolve_client_id",
    "retry_after",
    "token_set_from_payload",
    "validate_token",
]
