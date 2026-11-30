"""V06 · the git-HTTP credential transport: G02's vault, spoken as child-environment config.

`git fetch` / `git push` over HTTPS must authenticate, and the kernel has exactly **one** place a
GitHub token may come from: G02's service (`remote/github/service.py`), which owns the vault entry,
the refresh-before-expiry rule and the one-replay-on-401 rule. This module is the thin adapter that
turns that service into the three questions :class:`postel_studio.sync_service.SyncService` asks:

| question | answer |
|---|---|
| ``availability(url)`` | `connected` / `needs_auth` (G02's tri-state `status()`) / `not_required` |
| ``credential(url)`` | the child-environment additions that send the header — ``{}`` if none |
| ``classify_failure(url)`` | `auth` / `unreachable`, from one G02 read (never from git's text) |

It also owns the **pure** half of the transport (:func:`header_env`): the ``GIT_CONFIG_*`` triple
that carries one scoped ``Authorization`` header. G02's service calls it, so the token → header
conversion exists once and can be asserted without a vault, a network or a child process.

Three constraints shape the code:

1. **The token never touches argv, a file, a log line or an exception.** git accepts extra config
   through the environment (``GIT_CONFIG_COUNT`` / ``GIT_CONFIG_KEY_n`` / ``GIT_CONFIG_VALUE_n``,
   measured on git 2.53): the header value lives in the child's environment only, so it cannot
   appear in a process listing, a reflog, a `.git/config` write or a crash report. ``-c
   http.<url>.extraHeader=…`` would put it in ``/proc/<pid>/cmdline`` — that is why it is *not*
   used.
2. **The URL is scoped, not global.** The key is ``http.<url>.extraHeader`` rather than
   ``http.extraHeader``: a repository with more than one remote must not send the GitHub token to
   the other one (measured: git applies both; only the scoped form is safe).
3. **`availability` refuses before the network.** ``needs_auth`` means "the vault has no usable
   token", and attempting the fetch anyway would burn rate limit and produce a misleading failure;
   the sync service therefore never runs a git command for an unauthenticated private remote.
   `not_required` is the honest answer for a **local path** / `file://` / `ssh://` remote: those
   carry no HTTP header, and ssh credentials belong to the user's own agent (V06 §2/D6).

The service-side type this module talks to is a :class:`GitHubServiceLike` **Protocol**, not the
concrete class: `service.py` imports this module (for :func:`header_env`), so this module must not
import it back (an import cycle at load time would break `open_github_service`).
"""

from __future__ import annotations

import base64
from typing import Final, Literal, Protocol

from postel_studio.remote.errors import RemoteError, RemoteErrorKind
from postel_studio.security.redact import strip_url_userinfo

#: The four availability answers, **as strings**, matching ``domain.sync.AuthAvailability`` value
#: for value. Duplicated here (not imported) because this package's layer registration forbids
#: ``postel_studio.domain``: the GitHub seam must not depend on the kernel's domain vocabulary.
#: ``tests/test_sync.py::test_credential_availability_matches_the_domain_enum`` reconciles the two
#: sets, so a rename on either side fails a test instead of drifting silently.
Availability = Literal["connected", "needs_auth", "not_required", "unknown"]
AVAILABILITY_VALUES: Final[tuple[str, ...]] = ("connected", "needs_auth", "not_required", "unknown")

#: URL schemes that carry an HTTP credential (the only ones this module understands).
HTTP_PREFIXES: Final[tuple[str, ...]] = ("https://", "http://")

#: The header value prefix. `Basic` is base64(user:token), not an encrypted form — never log it.
HEADER_PREFIX: Final = "Authorization: Basic "
#: The username for an OAuth-app token: GitHub accepts any username, and this is the documented
#: spelling the official git credential helpers use.
TOKEN_USERNAME: Final = "x-access-token"
#: The git-config key that carries the header, scoped to one URL (see the module docstring, 2).
HEADER_CONFIG_KEY: Final = "http.{url}.extraHeader"

#: Schemes with no HTTP credential (V06 D6). `git://` is unauthenticated by design; `ssh://` and
#: the scp-like `git@host:path` form are the user agent's business and out of scope here.
_NON_HTTP_SCHEMES: Final[tuple[str, ...]] = ("file://", "ssh://", "git://")


class GitCredentialLike(Protocol):
    """The shape of G02's ``GitCredential`` value (env + source), as seen from this module."""

    @property
    def env(self) -> dict[str, str]: ...


class GitHubServiceLike(Protocol):
    """The three G02 service calls the credential source needs (no import of the class)."""

    def status(self) -> object: ...

    def git_credential(self, config_key: str) -> GitCredentialLike: ...

    def get_repo(self) -> object: ...


def is_http_url(url: object) -> bool:
    """Whether git's HTTP transport (and therefore our credential) handles this URL."""
    if not isinstance(url, str):
        return False
    cleaned = url.strip()
    if not cleaned or cleaned.startswith(_NON_HTTP_SCHEMES):
        return False
    return cleaned.startswith(HTTP_PREFIXES)


def http_scope(url: str) -> str:
    """The URL as git wants it in ``http.<url>.extraHeader``: scheme + host + port + path, no user.

    Credentials embedded in an URL are discarded rather than forwarded: a URL that already carries
    ``user:token@`` would otherwise be *another* token path (doc 17 §8). The result is also what
    :func:`postel_studio.security.redact.redact` keeps, so a scope is safe to log.

    Implemented with string splitting, not ``urllib.parse``: this package's layer registration
    forbids ``urllib`` (the GitHub seam must never import a general-purpose URL/network parser — it
    would be a second place that decides what a URL means). The grammar git's HTTP transport accepts
    here is ``scheme://[user[:pw]@]host[:port]/path``, and that is all this function parses.
    """
    text = strip_url_userinfo(url.strip())  # drop user:password@ — never forwarded, never logged
    scheme, _, rest = text.partition("://")
    if not rest:
        return text
    # The authority ends at the first `/`: an `@` in the *path* (``https://host/o@r.git``) is not
    # userinfo and must not truncate the scope. This is the same grammar rule as the shared helper
    # (C05 D3) — before C05 this line split on the first `@` anywhere, which silently scoped a
    # path-`@` URL to its own tail (`https://r.git/`).
    host, _, path = rest.partition("/")
    return f"{scheme}://{host}/{path}" if path else f"{scheme}://{host}/"


def config_key_for(url: str) -> str:
    """The scoped git-config key for one remote URL (``http.<scope>.extraHeader``)."""
    return HEADER_CONFIG_KEY.format(url=http_scope(url))


def header_env(config_key: str, token: str) -> dict[str, str]:
    """The ``GIT_CONFIG_*`` triple for one scoped header (V06 D6) — pure, no IO, no logging.

    A token containing a newline (or a NUL) is **refused**, not sanitised: a header value is one
    line by construction, and "silently stripped" would mean we sent a different credential than
    the vault holds. The base64 value is the credential; callers must treat the result as secret
    and hand it only to a child process environment.
    """
    if not isinstance(token, str) or not token:
        raise ValueError("a token is required")
    if "\n" in token or "\r" in token or "\x00" in token:
        raise ValueError("a token must be a single line")
    encoded = base64.b64encode(f"{TOKEN_USERNAME}:{token}".encode()).decode("ascii")
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": config_key,
        "GIT_CONFIG_VALUE_0": f"{HEADER_PREFIX}{encoded}",
    }


class GitHubCredentials:
    """G02's service, viewed as the sync service's ``RemoteAuthSource`` (V06 D6).

    Structural implementation of the Protocol: ``availability`` / ``credential`` /
    ``classify_failure``. The pairing rule is the service's, not this class's: it is only ever
    injected for a `remote_kind=github` binding, so the token is only ever offered to the origin of
    a repo the user bound as GitHub.
    """

    def __init__(self, service: GitHubServiceLike) -> None:
        self._service = service

    def availability(self, url: str) -> Availability:
        """``connected`` / ``needs_auth`` for an HTTP URL; ``not_required`` for anything else."""
        if not is_http_url(url):
            return "not_required"
        try:
            status = self._service.status()
        except RemoteError:  # unreadable account / vault: the honest answer is "re-authorise"
            return "needs_auth"
        if str(getattr(status, "state", "")) == "connected":
            return "connected"
        return "needs_auth"

    def credential(self, url: str) -> dict[str, str]:
        """Child-environment additions for one command; ``{}`` when no credential is required.

        ``needs_auth`` is not special-cased here: this path is only reached after
        :meth:`availability` answered (the sync service refuses first), and G02's
        ``git_credential`` itself raises ``RemoteError(AUTH)`` when the vault has no token — fail
        closed, never run git without a header and report the resulting 401 as a network problem.
        """
        if not is_http_url(url):
            return {}
        return dict(self._service.git_credential(config_key_for(url)).env)

    def classify_failure(self, url: str) -> Availability:
        """Ask G02 whether the credential works: one read, its own 7-kind taxonomy.

        ``auth`` ⇒ the token is missing/dead (G02 already erased dead tokens and marked the account
        ``needs_reauth``); every other kind — ``network``, ``not_found`` on a repo the token cannot
        see, ``forbidden`` — is ``UNKNOWN``, because neither "your token is fine" nor "reconnect"
        would be true. The sync service maps ``UNKNOWN`` onto ``UNREACHABLE``, the honest "we could
        not get through".
        """
        if not is_http_url(url):
            return "not_required"
        try:
            self._service.get_repo()
        except RemoteError as exc:
            if exc.kind is RemoteErrorKind.AUTH:
                return "needs_auth"
            return "unknown"
        return "connected"


__all__ = [
    "AVAILABILITY_VALUES",
    "HEADER_CONFIG_KEY",
    "HEADER_PREFIX",
    "TOKEN_USERNAME",
    "Availability",
    "GitCredentialLike",
    "GitHubCredentials",
    "GitHubServiceLike",
    "config_key_for",
    "header_env",
    "http_scope",
    "is_http_url",
]
