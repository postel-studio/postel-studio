"""Local security primitives for Postel Studio (G02): secret vault + credential redaction.

Two leaf modules, both L0:

- :mod:`postel_studio.security.redact` — the single redaction helper (pure ``re``, no IO):
  credential *shapes* (:func:`redact`) and, for strings that are URLs, the userinfo rule
  (:func:`redact_url` / :func:`strip_url_userinfo`);
- :mod:`postel_studio.security.vault` — AES-256-GCM vault at rest with fail-closed key handling
  (OS keyring, machine-bound ``0600`` key-file fallback).

Doc 20 froze the vault shape ("AES-256-GCM, master key from OS keyring, fallback machine-bound key
file 0600") and doc 17 §8 the redaction rule ("redaction runs on every adapter error and audit
row"). G02 is the first caller; later slices (D03 remote tables, U-series settings pages) reuse
this package rather than each inventing a secret store.

Honest boundary (G02 D14): the vault protects against **offline** disclosure. An attacker running
as the same OS user can read the key and the vault; this is a capability boundary, not an OS
boundary. Nothing here claims otherwise.
"""

from __future__ import annotations

from postel_studio.security.redact import (
    REDACTED,
    contains_secret,
    redact,
    redact_url,
    strip_url_userinfo,
)
from postel_studio.security.vault import (
    KEY_FILE,
    KEYRING_ENV,
    KEYRING_SERVICE,
    KEYRING_USERNAME,
    VAULT_FILE,
    VAULT_VERSION,
    FileKeyProvider,
    KeyringKeyProvider,
    KeySourceUnavailableError,
    MasterKeyProvider,
    SecretNotFoundError,
    Vault,
    VaultError,
    default_key_providers,
    resolve_master_key,
    write_atomic_private,
)

__all__ = [
    "KEYRING_ENV",
    "KEYRING_SERVICE",
    "KEYRING_USERNAME",
    "KEY_FILE",
    "REDACTED",
    "VAULT_FILE",
    "VAULT_VERSION",
    "FileKeyProvider",
    "KeySourceUnavailableError",
    "KeyringKeyProvider",
    "MasterKeyProvider",
    "SecretNotFoundError",
    "Vault",
    "VaultError",
    "contains_secret",
    "default_key_providers",
    "redact",
    "redact_url",
    "resolve_master_key",
    "strip_url_userinfo",
    "write_atomic_private",
]
