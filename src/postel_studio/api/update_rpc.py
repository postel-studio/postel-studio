"""`app.update.check`: one explicit read of the published version, honest about the unknown (U30).

The settings → 更新 pane used to show a dead, `disabled` button labelled 「已是最新」. This
module makes the check real — and makes its failure states as visible as its success.

What it does:

- one call = **one** HTTPS GET to PyPI's JSON projection of `postel-studio` (the index the
  documented `uv tool install --upgrade postel-studio` command reads);
- compares the published `info.version` with the running package version using SemVer 2.0.0
  precedence (prereleases included);
- answers exactly one of three states: `update-available` (latest version + the documented
  upgrade command), `up-to-date` (only when a well-formed answer confirms it), or `unknown`
  with a closed-set reason (`offline` / `timeout` / `blocked` / `http-error` / `malformed`).

What it deliberately does not do:

- no polling, no timer, no check on page load: the page sends the frame only from a click;
- no retry, no auto-download, no auto-install: a click is one request, the command is text for
  the user to copy;
- no URL or query string in the log: only scheme://host:port/path is ever written;
- no state persisted: the answer lives in this one response.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Final

from postel_studio import __version__

__all__ = [
    "BLOCKED",
    "HTTP_ERROR",
    "MALFORMED",
    "OFFLINE",
    "TIMEOUT",
    "UNKNOWN",
    "UPDATE_AVAILABLE",
    "UPDATE_MAX_BYTES",
    "UPDATE_RELEASE_URL",
    "UPDATE_TIMEOUT_SECONDS",
    "UPDATE_URL_ENV",
    "UPGRADE_COMMAND",
    "UP_TO_DATE",
    "UpdateFetchError",
    "UpdateService",
    "fetch_latest_release",
    "normalise_version",
    "release_url",
    "safe_target",
    "version_key",
]

logger = logging.getLogger(__name__)

#: The default (and only) source: PyPI's JSON projection of the package. The upgrade command
#: the frame hands back installs from this same index, so "latest" means "what that command
#: would install" (U30 D2). GitHub Releases is not read: it can lag and is not the install source.
UPDATE_RELEASE_URL: Final = "https://pypi.org/pypi/postel-studio/json"
#: Kernel-process override for tests and mirrors. Read from the environment, never from a frame
#: parameter — the page cannot choose the target.
UPDATE_URL_ENV: Final = "POSTEL_UPDATE_URL"
#: The upgrade guide's step 2 command (docs/upgrade-guide.md §2); a constant, never executed.
UPGRADE_COMMAND: Final = "uv tool install --upgrade postel-studio"
#: Enough time to reach PyPI and get a small JSON object; short enough that a dead network is
#: reported as `timeout` without freezing the settings pane.
UPDATE_TIMEOUT_SECONDS: Final = 8.0
#: The JSON document is ~30 KB today; this cap refuses a runaway/hostile body instead of
#: buffering it forever. Exceeding it is `malformed`.
UPDATE_MAX_BYTES: Final = 2 * 1024 * 1024
PACKAGE_NAME: Final = "postel-studio"

UPDATE_AVAILABLE: Final = "update-available"
UP_TO_DATE: Final = "up-to-date"
UNKNOWN: Final = "unknown"

#: Closed set of reasons for `unknown` (U30 D4). The page has one sentence per value.
OFFLINE: Final = "offline"
TIMEOUT: Final = "timeout"
BLOCKED: Final = "blocked"
HTTP_ERROR: Final = "http-error"
MALFORMED: Final = "malformed"

#: HTTP statuses that mean "something refused the request", not "the release server is broken":
#: 403 Forbidden, 407 Proxy Authentication Required, 429 Too Many Requests, 451 Unavailable For
#: Legal Reasons (the "blocked" family).
_BLOCKED_HTTP_STATUS: Final = frozenset({403, 407, 429, 451})

#: SemVer 2.0.0 with an optional leading `v`/`V` (tags are often `v0.6.0`). PEP 440-only spellings
#: (`0.6.0.post1`, `0.6.0.dev1`, four-part versions) are deliberately not accepted — D3 says a
#: version we cannot order is `malformed`, not a guess.
_SEMVER: Final = re.compile(
    r"^[vV]?(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<prerelease>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+(?P<build>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)

#: `(major, minor, patch, release-flag, prerelease-identifiers)`. The release flag is 1 for a
#: final release and 0 for a prerelease, so `0.6.0 > 0.6.0-rc.1` falls out of tuple ordering.
#: Each prerelease identifier is `(0, int)` for numeric or `(1, str)` for alphanumeric, so a
#: numeric identifier sorts below an alphanumeric one and a shared prefix is ordered by length.
type VersionKey = tuple[int, int, int, int, tuple[tuple[int, int | str], ...]]

#: A fetcher returns the published version string or raises `UpdateFetchError`. Injectable so
#: tests and the protocol-conformance kernel never touch the real network.
type Fetcher = Callable[[], str]


class UpdateFetchError(Exception):
    """A check failed for one of the five documented reasons. No URL is carried."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def version_key(text: str) -> VersionKey | None:
    """Parse a SemVer 2.0.0 version into a comparable key, or None if it is not one."""
    match = _SEMVER.match(text.strip())
    if match is None:
        return None
    major = int(match.group("major"))
    minor = int(match.group("minor"))
    patch = int(match.group("patch"))
    prerelease = match.group("prerelease")
    if prerelease is None:
        return (major, minor, patch, 1, ())
    identifiers: list[tuple[int, int | str]] = []
    for part in prerelease.split("."):
        if part.isdigit():
            # SemVer 2.0.0 §9: numeric identifiers MUST NOT include leading zeroes.
            if len(part) > 1 and part[0] == "0":
                return None
            identifiers.append((0, int(part)))
        else:
            identifiers.append((1, part))
    return (major, minor, patch, 0, tuple(identifiers))


def normalise_version(text: str) -> str | None:
    """Return the version without an optional leading `v`, or None when it is not SemVer."""
    stripped = text.strip()
    if version_key(stripped) is None:
        return None
    return stripped[1:] if stripped[:1] in ("v", "V") else stripped


def safe_target(url: str) -> str:
    """The URL as it may appear in a log line: scheme, host (with port) and path only.

    Query, fragment and userinfo are dropped — a query string can carry a token or signature and
    must never reach `kernel.log`. Anything that is not an absolute http(s)-shaped URL becomes
    the literal `<url>` rather than echoing the raw string.
    """
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return "<url>"
    if not parts.scheme or not parts.hostname:
        return "<url>"
    host = parts.hostname
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    if port is not None:
        host = f"{host}:{port}"
    return f"{parts.scheme}://{host}{parts.path}"


def release_url() -> str:
    """The URL this kernel checks: the default source, or the process's `POSTEL_UPDATE_URL`."""
    override = os.environ.get(UPDATE_URL_ENV, "").strip()
    return override if override else UPDATE_RELEASE_URL


def _reason_for_urlerror(reason: object) -> str:
    """Map the `reason` attached to a `URLError` to one of the documented failure reasons."""
    if isinstance(reason, TimeoutError):
        return TIMEOUT
    if isinstance(reason, ssl.SSLError):
        return BLOCKED
    if isinstance(reason, (ConnectionResetError, ConnectionAbortedError)):
        return BLOCKED
    if isinstance(reason, http.client.HTTPException):
        return BLOCKED
    return OFFLINE


def _fail(reason: str) -> UpdateFetchError:
    logger.warning("update check: failed (reason=%s)", reason)
    return UpdateFetchError(reason)


def fetch_latest_release(
    url: str = UPDATE_RELEASE_URL, timeout: float = UPDATE_TIMEOUT_SECONDS
) -> str:
    """GET one PyPI JSON document and return its `info.version` as a bare SemVer string.

    Every network/format failure becomes `UpdateFetchError` with one of the five reasons; no
    exception text (which could carry the URL) is logged. The request has no query string by
    default; `safe_target` makes sure an override's query never reaches the log either.
    """
    logger.info("update check: GET %s", safe_target(url))
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": f"postel-studio/{__version__}",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(UPDATE_MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        exc.close()
        reason = BLOCKED if status in _BLOCKED_HTTP_STATUS else HTTP_ERROR
        logger.warning("update check: failed (reason=%s, HTTP %s)", reason, status)
        raise UpdateFetchError(reason) from None
    except urllib.error.URLError as exc:
        raise _fail(_reason_for_urlerror(exc.reason)) from None
    except TimeoutError:
        raise _fail(TIMEOUT) from None
    except ssl.SSLError:
        raise _fail(BLOCKED) from None
    except (ConnectionResetError, ConnectionAbortedError):
        raise _fail(BLOCKED) from None
    except http.client.HTTPException:
        raise _fail(BLOCKED) from None
    except OSError:
        raise _fail(OFFLINE) from None

    if len(raw) > UPDATE_MAX_BYTES:
        raise _fail(MALFORMED)
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise _fail(MALFORMED) from None
    if not isinstance(document, dict):
        raise _fail(MALFORMED)
    info = document.get("info")
    if not isinstance(info, dict):
        raise _fail(MALFORMED)
    if info.get("name") != PACKAGE_NAME:
        # A mirror answered for some other project: that is not an answer about this package.
        raise _fail(MALFORMED)
    published = info.get("version")
    if not isinstance(published, str):
        raise _fail(MALFORMED)
    version = normalise_version(published)
    if version is None:
        raise _fail(MALFORMED)
    logger.info("update check: published version %s", version)
    return version


def _payload(
    current: str,
    state: str,
    latest: str | None,
    command: str | None,
    reason: str | None,
) -> dict[str, object]:
    """The frozen five-field payload (U30 D1): every key is always present, null when empty."""
    return {
        "state": state,
        "currentVersion": current,
        "latestVersion": latest,
        "upgradeCommand": command,
        "reason": reason,
    }


class UpdateService:
    """`app.update.check {}` → `{state, currentVersion, latestVersion, upgradeCommand, reason}`."""

    def __init__(
        self,
        fetcher: Fetcher | None = None,
        current_version: str | None = None,
    ) -> None:
        if fetcher is None:
            fetcher = lambda: fetch_latest_release(release_url())  # noqa: E731 - tiny closure
        self._fetcher: Fetcher = fetcher
        self._current: str = current_version if current_version is not None else __version__

    def check(self, params: dict[str, object]) -> dict[str, object]:
        """One call = one fetcher invocation. Parameters are ignored (there are none)."""
        del params
        current = self._current
        try:
            fetched = self._fetcher()
        except UpdateFetchError as exc:
            logger.warning("update check: latest version unknown (reason=%s)", exc.reason)
            return _payload(current, UNKNOWN, None, None, exc.reason)
        latest = normalise_version(fetched) if isinstance(fetched, str) else None
        latest_key = version_key(latest) if latest is not None else None
        current_key = version_key(current)
        if latest is None or latest_key is None or current_key is None:
            logger.warning("update check: latest version unknown (reason=%s)", MALFORMED)
            return _payload(current, UNKNOWN, None, None, MALFORMED)
        if latest_key > current_key:
            logger.info("update check: a newer release is available (%s -> %s)", current, latest)
            return _payload(current, UPDATE_AVAILABLE, latest, UPGRADE_COMMAND, None)
        logger.info("update check: already on the latest release (%s)", current)
        return _payload(current, UP_TO_DATE, latest, None, None)
