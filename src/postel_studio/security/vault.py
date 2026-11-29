"""Local secret vault: AES-256-GCM at rest, fail-closed key handling (G02 D2/D3).

Why this module exists
======================

The GitHub account token is a **capability**: whoever holds it can read (and, with a broad PAT,
write) the user's repositories. Doc 20 froze the design: *"local vault: AES-256-GCM, master key from
OS keyring, fallback machine-bound key file 0600"*. This module is that decision made executable.

The security properties it actually gives (and the one it does not — D14):

- **At rest**: every secret is encrypted with AES-256-GCM under a random 32-byte master key, a
  fresh 12-byte nonce per write, and associated data ``b"postel-vault/v1/" + entry_name``. The
  associated data is what stops a ciphertext from being moved to another entry: a swapped blob
  fails the GCM tag check.
- **Fail closed**: a wrong key, a missing key, a corrupt envelope or a tampered ciphertext raises
  :class:`VaultError` and **never** silently starts a new empty vault. Losing a token must be
  visible ("re-authorise"), not silently "log the user out and re-initialise".
- **Key sources**, in order (D3): the OS keyring (optional ``keyring`` package, key never touches
  disk), then a machine-bound ``0600`` key file. The file path binds the key to the machine through
  HKDF salt = machine id, so copying ``vault.json`` + ``master.key`` to another machine fails closed
  instead of decrypting.
- **Not defended against**: an attacker running as the same OS user can read both the key and the
  vault. This is a capability boundary, not an OS boundary (17 §8 says the same about the MCP
  bearer token).

Layering (D1): this is an L0 leaf. It receives its directory and its
:class:`MasterKeyProvider` by injection — like ``logging.py``, it does not know where the state root
is — and it never imports a network module, ``storage``, or any upper package.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import platform
import re
import secrets
import tempfile
from pathlib import Path
from typing import Final, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

#: Envelope version. A future format bump must keep old vaults readable or fail closed explicitly.
VAULT_VERSION: Final = 1

#: File names inside the vault directory.
VAULT_FILE: Final = "vault.json"
KEY_FILE: Final = "master.key"

#: OS-keyring coordinates. Stable strings: changing them orphans every stored key.
KEYRING_SERVICE: Final = "postel-studio"
KEYRING_USERNAME: Final = "vault-master-key"

#: Environment switch to skip the keyring step (headless hosts, containers, tests).
KEYRING_ENV: Final = "POSTEL_VAULT_KEYRING"

_DIR_MODE: Final = 0o700
_FILE_MODE: Final = 0o600
_KEY_BYTES: Final = 32
_NONCE_BYTES: Final = 12
_AAD_PREFIX: Final = b"postel-vault/v1/"
#: Entry names are identifiers so the name→AAD binding is unambiguous (D2).
_ENTRY_NAME_RE: Final = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_KDF_SALT_PREFIX: Final = b"postel-vault-kdf-v1\x00"
_KDF_INFO: Final = b"postel-vault-master"
_MACHINE_ID_FILES: Final = ("/etc/machine-id", "/var/lib/dbus/machine-id")


class VaultError(RuntimeError):
    """Base class for every vault failure. Never carries secret material in its message."""


class SecretNotFoundError(VaultError):
    """A named entry does not exist (distinct from "the vault cannot be opened")."""


class KeySourceUnavailableError(VaultError):
    """This key provider cannot produce a key here (e.g. the keyring backend is missing).

    Only :func:`resolve_master_key` catches this to try the next provider; callers should treat any
    other :class:`VaultError` as fatal.
    """


class MasterKeyProvider(Protocol):
    """One source of the 32-byte vault master key (D3).

    ``load`` must **not** create anything: a missing key while a vault already exists is a fatal
    condition, so creation is a separate, explicit step the vault only takes for a brand-new vault.
    """

    @property
    def source(self) -> str:
        """Short name reported by :meth:`Vault.key_source` (``"keyring"`` / ``"keyfile"``)."""
        ...

    def load(self) -> bytes | None:
        """Return the stored key, or ``None`` when this source has never been initialised."""
        ...

    def create(self) -> bytes:
        """Generate and persist a new 32-byte key, returning it."""
        ...


def _validate_key(key: bytes) -> bytes:
    if not isinstance(key, bytes) or len(key) != _KEY_BYTES:
        raise VaultError(f"master key must be {_KEY_BYTES} raw bytes, got an unexpected value")
    return key


def _machine_id() -> str:
    """Best-effort stable machine identity used to bind the key file (D3).

    ``/etc/machine-id`` is the systemd one; the dbus file is the fallback on some distros; the node
    name is the last resort. It is not a secret — it only has to differ between machines.
    """
    for candidate in _MACHINE_ID_FILES:
        try:
            value = Path(candidate).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if value:
            return value
    return platform.node() or platform.machine() or "unknown-machine"


def _chmod(path: Path, mode: int) -> None:
    """Tighten permissions; a no-op when they already match (best effort on exotic filesystems)."""
    try:
        if (path.stat().st_mode & 0o777) != mode:
            path.chmod(mode)
    except OSError:
        # Do not turn a permissions nicety into an unopenable vault; the creation path sets 0600
        # explicitly and the tests run on a real filesystem.
        return


def _read_private_file(path: Path) -> bytes:
    return path.read_bytes()


def _write_private_file(path: Path, data: bytes) -> None:
    """Create a file with mode ``0600`` and never leave a wider window (``O_EXCL`` + chmod)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    _chmod(path.parent, _DIR_MODE)
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _FILE_MODE)
    except FileExistsError:
        descriptor = os.open(path, os.O_WRONLY | os.O_TRUNC, _FILE_MODE)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    _chmod(path, _FILE_MODE)


class KeyringKeyProvider:
    """Master key from the OS keyring (D3 step 2).

    The ``keyring`` package is optional in G02 (Q1): when it is missing, or the backend raises
    (no D-Bus session, locked keyring), :meth:`load` raises
    :class:`KeySourceUnavailableError` so the resolver can fall back to the machine-bound key file.
    Tests inject a keyring-shaped object
    (``get_password`` / ``set_password``) instead of depending on the real OS backend.
    """

    def __init__(
        self,
        *,
        module: object | None = None,
        service: str = KEYRING_SERVICE,
        username: str = KEYRING_USERNAME,
    ) -> None:
        self._module = module
        self._service = service
        self._username = username

    @property
    def source(self) -> str:
        return "keyring"

    def _keyring(self) -> object:
        if self._module is not None:
            return self._module
        try:  # pragma: no cover - exercised only on hosts that have keyring installed
            # Optional dependency: imported lazily so the vault works on hosts without it.
            import keyring  # type: ignore[import-not-found]
        except ImportError as exc:
            raise KeySourceUnavailableError(
                "the OS keyring is unavailable (the optional `keyring` package is not installed); "
                "falling back to the machine-bound key file"
            ) from exc
        self._module = keyring
        return keyring

    def load(self) -> bytes | None:
        keyring = self._keyring()
        try:
            stored = keyring.get_password(self._service, self._username)  # type: ignore[attr-defined]
        except Exception as exc:  # any backend failure means "fall back", not crash
            raise KeySourceUnavailableError(
                "the OS keyring backend is not usable; falling back to the machine-bound key file"
            ) from exc
        if stored is None:
            return None
        try:
            key = base64.b64decode(stored.encode("ascii"), validate=True)
        except (ValueError, UnicodeEncodeError) as exc:
            raise VaultError(
                "the stored keyring entry is not valid base64; refusing to guess"
            ) from exc
        return _validate_key(key)

    def create(self) -> bytes:
        key = secrets.token_bytes(_KEY_BYTES)
        keyring = self._keyring()
        try:
            keyring.set_password(  # type: ignore[attr-defined]
                self._service, self._username, base64.b64encode(key).decode("ascii")
            )
        except Exception as exc:  # same "fall back" contract as load()
            raise KeySourceUnavailableError(
                "the OS keyring backend cannot store a key; falling back to the key file"
            ) from exc
        return key


class FileKeyProvider:
    """Machine-bound ``0600`` key file (D3 step 3).

    The file holds a random 32-byte *secret*, not the key itself: the effective master key is
    ``HKDF-SHA256(secret, salt="postel-vault-kdf-v1" + machine_id, info="postel-vault-master")``.
    Copying the file to another machine therefore produces a different key and the vault fails
    closed, which is the whole point of "machine-bound".
    """

    def __init__(self, path: Path, *, machine_id: str | None = None) -> None:
        self._path = path
        self._machine = machine_id if machine_id is not None else _machine_id()

    @property
    def source(self) -> str:
        return "keyfile"

    @property
    def path(self) -> Path:
        """The key-file path (for tests and a future ``doctor`` check; never the content)."""
        return self._path

    def load(self) -> bytes | None:
        try:
            raw = _read_private_file(self._path)
        except FileNotFoundError:
            return None
        except OSError:
            raise
        _chmod(self._path, _FILE_MODE)
        if not raw.strip():
            raise VaultError("the key file exists but is empty; refusing to guess a key")
        try:
            secret = base64.b64decode(raw.strip(), validate=True)
        except (ValueError, UnicodeDecodeError) as exc:
            raise VaultError("the key file is not valid base64; refusing to guess a key") from exc
        if len(secret) != _KEY_BYTES:
            raise VaultError("the key file does not contain a 32-byte secret")
        return self._derive(secret)

    def create(self) -> bytes:
        secret = secrets.token_bytes(_KEY_BYTES)
        _write_private_file(self._path, base64.b64encode(secret) + b"\n")
        return self._derive(secret)

    def _derive(self, secret: bytes) -> bytes:
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=_KEY_BYTES,
            salt=_KDF_SALT_PREFIX + self._machine.encode("utf-8"),
            info=_KDF_INFO,
        )
        return hkdf.derive(secret)


def default_key_providers(
    vault_dir: Path,
    *,
    keyring_enabled: bool | None = None,
    keyring_module: object | None = None,
    machine_id: str | None = None,
) -> tuple[MasterKeyProvider, ...]:
    """The D3 resolution order: keyring first (unless switched off), then the key file."""
    if keyring_enabled is None:
        keyring_enabled = os.environ.get(KEYRING_ENV, "1") != "0"
    providers: list[MasterKeyProvider] = []
    if keyring_enabled:
        providers.append(KeyringKeyProvider(module=keyring_module))
    providers.append(FileKeyProvider(vault_dir / KEY_FILE, machine_id=machine_id))
    return tuple(providers)


def resolve_master_key(
    providers: tuple[MasterKeyProvider, ...], *, vault_exists: bool
) -> tuple[bytes, str]:
    """Walk the providers and return ``(key, source)``.

    Fail-closed rules (D2): if the vault exists, a provider that has no key is skipped, and if no
    provider has one the vault must not be re-initialised. For a brand-new vault the first working
    provider *creates* the key, so the keyring is preferred and the key file is the fallback.
    """
    unavailable: list[str] = []
    for provider in providers:
        try:
            key = provider.load()
        except KeySourceUnavailableError as exc:
            unavailable.append(f"{provider.source}: {exc}")
            continue
        if key is not None:
            return _validate_key(key), provider.source
    if vault_exists:
        detail = "; ".join(unavailable) if unavailable else "no provider has a key"
        raise VaultError(
            "the vault exists but the master key is unavailable "
            f"({detail}); refusing to initialise a new key over existing secrets (fail closed)"
        )
    for provider in providers:
        try:
            return _validate_key(provider.create()), provider.source
        except KeySourceUnavailableError:
            continue
    raise KeySourceUnavailableError(
        "no master-key source available: install the optional `keyring` package or use a "
        "machine-bound key file"
    )


class Vault:
    """Encrypted named-secret store on disk (D2).

    Construct with an injected directory and (optionally) an injected provider tuple: the default
    provider order is :func:`default_key_providers`. All IO is local file IO; nothing here touches
    the network or the rest of the application.
    """

    def __init__(
        self,
        directory: Path,
        *,
        providers: tuple[MasterKeyProvider, ...] | None = None,
        keyring_enabled: bool | None = None,
        keyring_module: object | None = None,
        machine_id: str | None = None,
    ) -> None:
        self._dir = Path(directory)
        self._path = self._dir / VAULT_FILE
        self._dir.mkdir(parents=True, exist_ok=True)
        _chmod(self._dir, _DIR_MODE)
        self._providers = providers or default_key_providers(
            self._dir,
            keyring_enabled=keyring_enabled,
            keyring_module=keyring_module,
            machine_id=machine_id,
        )
        key, source, entries = self._open()
        self._aes: AESGCM = AESGCM(key)
        self._entries = entries
        self._key_source = source

    # -- public surface -------------------------------------------------------------------------
    @property
    def directory(self) -> Path:
        """The vault directory (the injected path, not the state root — this module has no root)."""
        return self._dir

    def key_source(self) -> str:
        """``"keyring"`` or ``"keyfile"``: where the master key came from (never the key itself)."""
        return self._key_source

    def get(self, name: str) -> str | None:
        """Return the decrypted secret, or ``None`` when that entry does not exist."""
        self._validate_name(name)
        entries = self._read_envelope()
        blob = entries.get(name)
        if blob is None:
            return None
        return self._decrypt(name, blob)

    def require(self, name: str) -> str:
        """Like :meth:`get`, but a missing entry raises :class:`SecretNotFoundError`."""
        value = self.get(name)
        if value is None:
            raise SecretNotFoundError(f"no secret named {name!r} in the vault")
        return value

    def put(self, name: str, secret: str) -> None:
        """Encrypt and store ``secret`` under ``name`` (overwrites atomically)."""
        self._validate_name(name)
        if not isinstance(secret, str) or not secret:
            raise ValueError("vault secrets must be non-empty strings")
        entries = self._read_envelope()
        entries[name] = self._encrypt(name, secret)
        self._write_envelope(entries)

    def delete(self, name: str) -> bool:
        """Remove ``name``; returns whether it existed. The key is never discarded."""
        self._validate_name(name)
        entries = self._read_envelope()
        if name not in entries:
            return False
        del entries[name]
        self._write_envelope(entries)
        return True

    def names(self) -> tuple[str, ...]:
        """Entry names in stable order (no values — safe to show in a diagnostic)."""
        return tuple(sorted(self._read_envelope()))

    def erase(self) -> None:
        """Delete every entry (disconnect). The master key stays, so the file remains valid."""
        self._write_envelope({})

    def __contains__(self, name: object) -> bool:
        if not isinstance(name, str) or not _ENTRY_NAME_RE.fullmatch(name):
            return False
        return name in self._read_envelope()

    def __repr__(self) -> str:
        # Deliberately no values, no key, no ciphertext: repr ends up in debug logs and tracebacks.
        return (
            f"Vault(directory={self._dir!s}, entries={len(self._entries)}, "
            f"key_source={self._key_source!r})"
        )

    # -- envelope IO ----------------------------------------------------------------------------
    def _open(self) -> tuple[bytes, str, dict[str, dict[str, str]]]:
        exists = self._path.is_file()
        key, source = resolve_master_key(self._providers, vault_exists=exists)
        entries = self._read_envelope()
        if entries:
            # Validate the key immediately: a wrong key must fail at construction, not on first
            # read (a "connected" account that cannot decrypt its token is a worse failure).
            first = next(iter(entries.items()))
            _decrypt_blob(AESGCM(key), first[0], first[1])
        return key, source, entries

    def _read_envelope(self) -> dict[str, dict[str, str]]:
        if not self._path.is_file():
            return {}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise VaultError(
                "the vault file is unreadable or corrupt; refusing to reinterpret it (fail closed)"
            ) from exc
        if not isinstance(raw, dict) or raw.get("version") != VAULT_VERSION:
            raise VaultError(
                f"unsupported vault envelope (expected version {VAULT_VERSION}); fail closed"
            )
        entries = raw.get("entries")
        if not isinstance(entries, dict):
            raise VaultError("the vault envelope has no entries map; fail closed")
        checked: dict[str, dict[str, str]] = {}
        for name, blob in entries.items():
            if not isinstance(name, str) or not isinstance(blob, dict):
                raise VaultError("the vault envelope has a malformed entry; fail closed")
            nonce = blob.get("nonce")
            ciphertext = blob.get("ciphertext")
            if not isinstance(nonce, str) or not isinstance(ciphertext, str):
                raise VaultError("the vault envelope has a malformed entry; fail closed")
            checked[name] = {"nonce": nonce, "ciphertext": ciphertext}
        return checked

    def _write_envelope(self, entries: dict[str, dict[str, str]]) -> None:
        payload = json.dumps(
            {"version": VAULT_VERSION, "entries": entries},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        write_atomic_private(self._path, payload)

    # -- crypto ---------------------------------------------------------------------------------
    def _aad(self, name: str) -> bytes:
        return _AAD_PREFIX + name.encode("utf-8")

    def _encrypt(self, name: str, secret: str) -> dict[str, str]:
        nonce = secrets.token_bytes(_NONCE_BYTES)
        ciphertext = self._aes.encrypt(nonce, secret.encode("utf-8"), self._aad(name))
        return {
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        }

    def _decrypt(self, name: str, blob: dict[str, str]) -> str:
        return _decrypt_blob(self._aes, name, blob)

    def _validate_name(self, name: str) -> None:
        if not isinstance(name, str) or not _ENTRY_NAME_RE.fullmatch(name):
            raise ValueError(
                f"vault entry names must match [a-z0-9][a-z0-9._-]{{0,63}}: got {name!r}"
            )


def _decrypt_blob(aes: AESGCM, name: str, blob: dict[str, str]) -> str:
    """Decrypt one envelope entry; every failure mode is a fail-closed :class:`VaultError`."""
    try:
        nonce = base64.b64decode(blob["nonce"].encode("ascii"), validate=True)
        ciphertext = base64.b64decode(blob["ciphertext"].encode("ascii"), validate=True)
    except (KeyError, ValueError, UnicodeEncodeError) as exc:
        raise VaultError(
            "a vault entry is not valid base64; refusing to reinterpret it (fail closed)"
        ) from exc
    if len(nonce) != _NONCE_BYTES:
        raise VaultError("a vault entry has a malformed nonce; fail closed")
    try:
        plaintext = aes.decrypt(nonce, ciphertext, _AAD_PREFIX + name.encode("utf-8"))
    except InvalidTag as exc:
        raise VaultError(
            "the vault cannot be decrypted with the available master key "
            "(wrong key or tampered/corrupt vault); refusing to continue (fail closed)"
        ) from exc
    try:
        return plaintext.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise VaultError("a decrypted vault entry is not UTF-8 text; fail closed") from exc


def write_atomic_private(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically and with mode ``0600`` (D2)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    _chmod(path.parent, _DIR_MODE)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        Path(temporary).chmod(_FILE_MODE)
        Path(temporary).replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            Path(temporary).unlink()
        raise
    _chmod(path, _FILE_MODE)


__all__ = [
    "KEYRING_ENV",
    "KEYRING_SERVICE",
    "KEYRING_USERNAME",
    "KEY_FILE",
    "VAULT_FILE",
    "VAULT_VERSION",
    "FileKeyProvider",
    "KeySourceUnavailableError",
    "KeyringKeyProvider",
    "MasterKeyProvider",
    "SecretNotFoundError",
    "Vault",
    "VaultError",
    "default_key_providers",
    "resolve_master_key",
    "write_atomic_private",
]
