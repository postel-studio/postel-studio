"""GitHub account state: a small, token-free JSON file until D03 lands the remote tables (G02 D7).

Why not ``storage/db.py``: D03 owns the remote-account tables (schema v8 is frozen, D01), and G02
must not change the schema. So the connected account is persisted as a **small private JSON file**
in the state root, and the only secret (the token) lives in the vault under a fixed entry name
(D4). The file is deliberately boring: it answers "who is connected, how, with which scopes and
when does the token expire" for the settings/status surfaces, and it contains **no credential, no
prefix of a credential, and no auth header**.

Fail-closed rule (D7): a corrupt/unreadable account file raises :class:`AccountStoreError` instead
of being silently reset. Silently logging a user out because a parse bug hit is impossible to
explain; an explicit error is actionable. The caller (``service.status()``) turns it into the
``needs_reauth`` state with a detail string, so the UI can still render.

The store receives its path by injection (like ``logging.py`` / ``vault.py``); only
``remote/github/service.py``'s default factory knows about ``storage.paths``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

from postel_studio.security.vault import write_atomic_private

#: File name inside the injected directory (``<state_root>/github/account.json`` by default).
ACCOUNT_FILE: Final = "account.json"

#: Envelope version; a bump must either migrate or fail closed.
ACCOUNT_VERSION: Final = 1


class AccountStoreError(RuntimeError):
    """The account file cannot be trusted (corrupt JSON, wrong version, malformed fields)."""


class AccountState(StrEnum):
    """The three states the settings/status surface renders (D7; no fourth state invented)."""

    DISCONNECTED = "disconnected"
    CONNECTED = "connected"
    NEEDS_REAUTH = "needs_reauth"


class AuthKind(StrEnum):
    """How the account was connected: OAuth flow or the PAT escape hatch (17 §6)."""

    OAUTH = "oauth"
    PAT = "pat"


@dataclass(frozen=True, slots=True)
class GitHubAccount:
    """Non-secret account metadata. The access/refresh tokens are **never** fields of this type."""

    login: str
    platform_id: str
    display_name: str
    scopes: tuple[str, ...]
    auth_kind: AuthKind
    connected_at: float
    expires_at: float | None = None
    client_id: str | None = None

    def to_payload(self) -> dict[str, object]:
        """The on-disk shape (order is irrelevant; ``write_atomic_private`` sorts nothing)."""
        return {
            "login": self.login,
            "platform_id": self.platform_id,
            "display_name": self.display_name,
            "scopes": list(self.scopes),
            "auth_kind": self.auth_kind.value,
            "connected_at": self.connected_at,
            "expires_at": self.expires_at,
            "client_id": self.client_id,
        }

    @classmethod
    def from_payload(cls, payload: object) -> GitHubAccount:
        """Parse and strictly validate the on-disk shape; anything odd is a fail-closed error."""
        if not isinstance(payload, dict):
            raise AccountStoreError("the account file entry is not an object")
        login = payload.get("login")
        platform_id = payload.get("platform_id")
        display_name = payload.get("display_name")
        scopes = payload.get("scopes")
        auth_kind = payload.get("auth_kind")
        connected_at = payload.get("connected_at")
        expires_at = payload.get("expires_at")
        client_id = payload.get("client_id")
        if not isinstance(login, str) or not login:
            raise AccountStoreError("the account file has no login")
        if platform_id is not None and not isinstance(platform_id, str):
            raise AccountStoreError("the account file has a malformed platform_id")
        if display_name is not None and not isinstance(display_name, str):
            raise AccountStoreError("the account file has a malformed display_name")
        if not isinstance(scopes, list) or not all(isinstance(item, str) for item in scopes):
            raise AccountStoreError("the account file has malformed scopes")
        if not isinstance(auth_kind, str):
            raise AccountStoreError("the account file has a malformed auth_kind")
        try:
            kind = AuthKind(auth_kind)
        except ValueError:
            raise AccountStoreError("the account file has an unknown auth_kind") from None
        if isinstance(connected_at, bool) or not isinstance(connected_at, (int, float)):
            raise AccountStoreError("the account file has a malformed connected_at")
        if expires_at is not None and not isinstance(expires_at, (int, float)):
            raise AccountStoreError("the account file has a malformed expires_at")
        if client_id is not None and not isinstance(client_id, str):
            raise AccountStoreError("the account file has a malformed client_id")
        return cls(
            login=login,
            platform_id=platform_id or "",
            display_name=display_name or login,
            scopes=tuple(scopes),
            auth_kind=kind,
            connected_at=float(connected_at),
            expires_at=float(expires_at) if isinstance(expires_at, (int, float)) else None,
            client_id=client_id,
        )


@dataclass(frozen=True, slots=True)
class AccountStatus:
    """What the service reports to a later UI slice: state, non-secret metadata, detail."""

    state: AccountState
    account: GitHubAccount | None = None
    detail: str | None = None

    @property
    def connected(self) -> bool:
        return self.state is AccountState.CONNECTED

    @property
    def login(self) -> str | None:
        return self.account.login if self.account is not None else None

    @property
    def auth_kind(self) -> AuthKind | None:
        return self.account.auth_kind if self.account is not None else None

    @property
    def scopes(self) -> tuple[str, ...]:
        return self.account.scopes if self.account is not None else ()

    @property
    def expires_at(self) -> float | None:
        return self.account.expires_at if self.account is not None else None


class AccountStore:
    """Reads/writes the token-free account file (atomic, ``0600``, fail-closed on corruption)."""

    def __init__(self, directory: Path) -> None:
        self._directory = Path(directory)
        self._path = self._directory / ACCOUNT_FILE

    @property
    def path(self) -> Path:
        """The account file path (for ``doctor``/tests; the content is never secret)."""
        return self._path

    def load(self) -> GitHubAccount | None:
        """Return the stored account, or ``None`` when nothing is connected (never a reset)."""
        if not self._path.is_file():
            return None
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AccountStoreError(
                "the account file is unreadable or corrupt; refusing to reset it silently"
            ) from exc
        if not isinstance(raw, dict) or raw.get("version") != ACCOUNT_VERSION:
            raise AccountStoreError(
                f"the account file has an unsupported envelope (expected version {ACCOUNT_VERSION})"
            )
        account = raw.get("account")
        if account is None:
            return None
        return GitHubAccount.from_payload(account)

    def save(self, account: GitHubAccount) -> None:
        """Persist the account metadata atomically (mode ``0600`` via the shared helper)."""
        payload = json.dumps(
            {"version": ACCOUNT_VERSION, "account": account.to_payload()},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        write_atomic_private(self._path, payload)

    def clear(self) -> None:
        """Write an explicit empty envelope (disconnect); the file itself may stay behind."""
        payload = json.dumps(
            {"version": ACCOUNT_VERSION, "account": None},
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        write_atomic_private(self._path, payload)


__all__ = [
    "ACCOUNT_FILE",
    "ACCOUNT_VERSION",
    "AccountState",
    "AccountStatus",
    "AccountStore",
    "AccountStoreError",
    "AuthKind",
    "GitHubAccount",
]
