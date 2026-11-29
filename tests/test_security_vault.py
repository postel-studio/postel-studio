"""G02 D2/D3: the vault is AES-256-GCM at rest, fails closed, and is machine-bound.

The security claims are tested the only way they can be trusted: by writing real files, reading raw
bytes, corrupting them, moving ciphertexts between entries, changing the machine id, and asserting a
``VaultError`` instead of a silent new vault. The keyring provider is exercised through an injected
keyring-shaped object (the OS backend is not available in CI); the key-file path is real filesystem
IO with real permissions.
"""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

import pytest

from postel_studio.security.vault import (
    KEY_FILE,
    VAULT_FILE,
    FileKeyProvider,
    KeyringKeyProvider,
    KeySourceUnavailableError,
    SecretNotFoundError,
    Vault,
    VaultError,
    default_key_providers,
    resolve_master_key,
)

SECRET = "ghp_" + "A" * 36


class FakeKeyring:
    """An in-memory stand-in for the OS keyring API used by ``KeyringKeyProvider``."""

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, value: str) -> None:
        self.store[(service, username)] = value


class BrokenKeyring:
    """A keyring whose backend is unusable (no D-Bus session / locked)."""

    def get_password(self, service: str, username: str) -> str | None:
        raise RuntimeError("no D-Bus session")

    def set_password(self, service: str, username: str, value: str) -> None:
        raise RuntimeError("no D-Bus session")


def _vault(
    directory: Path,
    *,
    machine_id: str = "machine-a",
    keyring: object | None = None,
    keyring_enabled: bool | None = False,
) -> Vault:
    return Vault(
        directory,
        machine_id=machine_id,
        keyring_enabled=keyring_enabled,
        keyring_module=keyring,
    )


def _read_envelope(directory: Path) -> dict[str, object]:
    payload: dict[str, object] = json.loads((directory / VAULT_FILE).read_text(encoding="utf-8"))
    return payload


def test_roundtrip_encrypts_at_rest(tmp_path: Path) -> None:
    vault = _vault(tmp_path / "vault")
    vault.put("github.access_token", SECRET)
    vault.put("github.refresh_token", "refresh-token-value")

    assert vault.get("github.access_token") == SECRET
    assert vault.require("github.refresh_token") == "refresh-token-value"
    assert vault.names() == ("github.access_token", "github.refresh_token")
    assert "github.access_token" in vault
    assert "missing.entry" not in vault

    raw = (tmp_path / "vault" / VAULT_FILE).read_bytes()
    assert SECRET.encode() not in raw
    assert base64.b64encode(SECRET.encode()) not in raw
    assert b"refresh-token-value" not in raw
    assert repr(vault).find(SECRET) == -1

    assert vault.delete("github.access_token") is True
    assert vault.delete("github.access_token") is False
    assert vault.get("github.access_token") is None
    with pytest.raises(SecretNotFoundError):
        vault.require("github.access_token")


def test_file_and_dir_permissions_are_private(tmp_path: Path) -> None:
    directory = tmp_path / "vault"
    vault = _vault(directory)
    vault.put("github.access_token", SECRET)
    # A rewrite must not widen the mode.
    vault.put("github.access_token", SECRET + "2")

    assert (directory.stat().st_mode & 0o777) == 0o700
    assert ((directory / VAULT_FILE).stat().st_mode & 0o777) == 0o600
    assert ((directory / KEY_FILE).stat().st_mode & 0o777) == 0o600


def test_unicode_secret_survives_and_stays_encrypted(tmp_path: Path) -> None:
    vault = _vault(tmp_path / "vault")
    secret = "令牌-üñïçødé-🔐"
    vault.put("github.access_token", secret)
    assert vault.get("github.access_token") == secret
    assert secret.encode() not in (tmp_path / "vault" / VAULT_FILE).read_bytes()


def test_wrong_key_fails_closed_without_reinitialising(tmp_path: Path) -> None:
    directory = tmp_path / "vault"
    _vault(directory, machine_id="machine-a").put("github.access_token", SECRET)
    before = (directory / VAULT_FILE).read_bytes()

    with pytest.raises(VaultError, match="cannot be decrypted"):
        _vault(directory, machine_id="machine-b")

    # The vault file must be byte-identical: a failed open never rewrites the secret store.
    assert (directory / VAULT_FILE).read_bytes() == before


def test_missing_key_file_with_existing_vault_fails_closed(tmp_path: Path) -> None:
    directory = tmp_path / "vault"
    _vault(directory).put("github.access_token", SECRET)
    (directory / KEY_FILE).unlink()

    with pytest.raises(VaultError, match="master key is unavailable"):
        _vault(directory)

    # No new key was generated and the vault still holds the original ciphertext.
    assert not (directory / KEY_FILE).exists()
    assert SECRET.encode() not in (directory / VAULT_FILE).read_bytes()


def test_ciphertext_is_bound_to_its_entry(tmp_path: Path) -> None:
    directory = tmp_path / "vault"
    vault = _vault(directory)
    vault.put("github.access_token", SECRET)
    vault.put("github.refresh_token", "refresh-value")

    envelope = _read_envelope(directory)
    entries = envelope["entries"]
    assert isinstance(entries, dict)
    access = entries["github.access_token"]
    refresh = entries["github.refresh_token"]
    assert isinstance(access, dict) and isinstance(refresh, dict)
    access["ciphertext"], refresh["ciphertext"] = refresh["ciphertext"], access["ciphertext"]
    (directory / VAULT_FILE).write_text(json.dumps(envelope), encoding="utf-8")

    with pytest.raises(VaultError, match="cannot be decrypted"):
        _vault(directory)


def test_tampered_ciphertext_fails_closed(tmp_path: Path) -> None:
    directory = tmp_path / "vault"
    _vault(directory).put("github.access_token", SECRET)
    envelope = _read_envelope(directory)
    entries = envelope["entries"]
    assert isinstance(entries, dict)
    entry = entries["github.access_token"]
    assert isinstance(entry, dict)
    ciphertext = base64.b64decode(str(entry["ciphertext"]))
    tampered = ciphertext[:-1] + bytes([ciphertext[-1] ^ 0xFF])
    entry["ciphertext"] = base64.b64encode(tampered).decode()
    (directory / VAULT_FILE).write_text(json.dumps(envelope), encoding="utf-8")

    with pytest.raises(VaultError, match="cannot be decrypted"):
        _vault(directory)


@pytest.mark.parametrize(
    "payload",
    [
        "not json at all",
        json.dumps({"version": 99, "entries": {}}),
        json.dumps({"version": 1}),
        json.dumps({"version": 1, "entries": {"github.access_token": {"nonce": "!!"}}}),
    ],
)
def test_corrupt_envelope_fails_closed(tmp_path: Path, payload: str) -> None:
    directory = tmp_path / "vault"
    _vault(directory).put("github.access_token", SECRET)
    (directory / VAULT_FILE).write_text(payload, encoding="utf-8")
    with pytest.raises(VaultError):
        _vault(directory)


def test_keyring_provider_stores_and_reads_the_key() -> None:
    keyring = FakeKeyring()
    provider = KeyringKeyProvider(module=keyring)
    assert provider.load() is None
    created = provider.create()
    assert len(created) == 32
    assert provider.load() == created
    # Stored as base64 under the stable coordinates; never raw in some other format.
    stored = keyring.store[("postel-studio", "vault-master-key")]
    assert base64.b64decode(stored) == created


def test_keyring_provider_raises_when_the_backend_is_unusable() -> None:
    provider = KeyringKeyProvider(module=BrokenKeyring())
    with pytest.raises(KeySourceUnavailableError):
        provider.load()


def test_keyring_falls_back_to_keyfile(tmp_path: Path) -> None:
    directory = tmp_path / "vault"
    vault = _vault(directory, keyring=BrokenKeyring(), keyring_enabled=True)
    assert vault.key_source() == "keyfile"
    vault.put("github.access_token", SECRET)
    assert (directory / KEY_FILE).is_file()


def test_keyring_is_preferred_when_available(tmp_path: Path) -> None:
    keyring = FakeKeyring()
    directory = tmp_path / "vault"
    vault = _vault(directory, keyring=keyring, keyring_enabled=True)
    assert vault.key_source() == "keyring"
    vault.put("github.access_token", SECRET)
    assert not (directory / KEY_FILE).exists()
    # Reopening with the same keyring works; without it, the key is gone -> fail closed.
    assert (
        _vault(directory, keyring=keyring, keyring_enabled=True).get("github.access_token")
        == SECRET
    )
    with pytest.raises(VaultError, match="master key is unavailable"):
        _vault(directory, keyring_enabled=False)


def test_keyfile_is_machine_bound(tmp_path: Path) -> None:
    directory = tmp_path / "vault"
    provider = FileKeyProvider(directory / KEY_FILE, machine_id="machine-a")
    key_a = provider.create()
    provider_b = FileKeyProvider(directory / KEY_FILE, machine_id="machine-b")
    assert provider_b.load() != key_a


def test_resolution_order_and_env_off_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = tmp_path / "vault"
    keyring = FakeKeyring()
    providers = default_key_providers(directory, keyring_module=keyring)
    assert [provider.source for provider in providers] == ["keyring", "keyfile"]

    monkeypatch.setenv("POSTEL_VAULT_KEYRING", "0")
    disabled = default_key_providers(directory, keyring_module=keyring)
    assert [provider.source for provider in disabled] == ["keyfile"]

    # A brand-new vault gets the keyring key; an existing vault with no key fails closed.
    key, source = resolve_master_key(providers, vault_exists=False)
    assert source == "keyring" and len(key) == 32
    assert resolve_master_key(providers, vault_exists=True) == (key, "keyring")

    other = default_key_providers(tmp_path / "other", keyring_module=FakeKeyring())
    with pytest.raises(VaultError, match="master key is unavailable"):
        resolve_master_key(other, vault_exists=True)


def test_entry_name_validation_and_empty_secret(tmp_path: Path) -> None:
    vault = _vault(tmp_path / "vault")
    for bad in ("", "Upper", "../escape", "with space", "a" * 65):
        with pytest.raises(ValueError):
            vault.put(bad, SECRET)
        with pytest.raises(ValueError):
            vault.get(bad)
    with pytest.raises(ValueError):
        vault.put("github.access_token", "")
    vault.put("github.access_token", SECRET)
    vault.erase()
    assert vault.names() == ()
    assert vault.get("github.access_token") is None


def test_no_secret_appears_in_errors_or_repr(tmp_path: Path) -> None:
    directory = tmp_path / "vault"
    vault = _vault(directory)
    vault.put("github.access_token", SECRET)
    assert SECRET not in repr(vault)
    (directory / KEY_FILE).unlink()
    with pytest.raises(VaultError) as excinfo:
        _vault(directory)
    assert SECRET not in str(excinfo.value)
    assert SECRET not in repr(excinfo.value)


def test_atomic_rewrite_leaves_a_readable_vault(tmp_path: Path) -> None:
    directory = tmp_path / "vault"
    vault = _vault(directory)
    for index in range(5):
        vault.put("github.access_token", f"{SECRET}-{index}")
    assert _vault(directory).get("github.access_token") == f"{SECRET}-4"
    # No temporary files are left behind by the atomic write.
    assert sorted(path.name for path in directory.iterdir()) == [KEY_FILE, VAULT_FILE]
    assert os.access(directory / KEY_FILE, os.R_OK)
