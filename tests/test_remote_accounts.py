"""D04a AC8–AC10: the G02 token-free account JSON is mirrored onto v10 without the token.

Every fixture is real: a real account file written by **G02's own** ``AccountStore.save`` (so the
two implementations cannot silently drift), a real vault with a sentinel token, a real SQLite file
whose raw bytes are searched for that token.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from postel_studio.remote.github.account import AccountStore, AuthKind, GitHubAccount
from postel_studio.security.vault import Vault
from postel_studio.storage.db import (
    GITHUB_ACCESS_TOKEN_REF,
    LEGACY_ACCOUNT_ABSENT,
    LEGACY_ACCOUNT_CREATED,
    LEGACY_ACCOUNT_DISCONNECTED,
    LEGACY_ACCOUNT_UNCHANGED,
    LEGACY_ACCOUNT_UPDATED,
    LegacyAccountError,
    RemoteAccountStore,
    open_state_db,
)

SECRET = "ghp_" + "Q" * 36


def _account(
    *,
    login: str = "octocat",
    display_name: str = "Octo Cat",
    scopes: tuple[str, ...] = ("repo", "read:user"),
    connected_at: float = 1_700_000_000.5,
) -> GitHubAccount:
    return GitHubAccount(
        login=login,
        platform_id="583231",
        display_name=display_name,
        scopes=scopes,
        auth_kind=AuthKind.OAUTH,
        connected_at=connected_at,
        expires_at=1_800_000_000.5,
        client_id="client-abc",
    )


def _write_account(directory: Path, account: GitHubAccount) -> Path:
    store = AccountStore(directory)
    store.save(account)
    return store.path


def _db(tmp_path: Path) -> Path:
    return tmp_path / "state.db"


# ---------------------------------------------------------------------------
# AC8 — mirror, idempotency, update
# ---------------------------------------------------------------------------


def test_g02_account_json_is_mirrored_without_the_token(state_home: Path, tmp_path: Path) -> None:
    account_file = _write_account(tmp_path / "github", _account())
    with RemoteAccountStore(_db(tmp_path)) as store:
        result = store.migrate_legacy_github_account(account_file)
        assert result.status == LEGACY_ACCOUNT_CREATED
        assert result.login == "octocat"
        assert result.account_id is not None
        row = store.find("github", "octocat")
        assert row is not None
        assert row.account_id == result.account_id
        assert row.display_name == "Octo Cat"
        assert row.scopes == ("repo", "read:user")
        assert row.token_ref == GITHUB_ACCESS_TOKEN_REF
        assert row.created_at == 1_700_000_000.5
        assert row.avatar_url is None
        assert row.last_used_at is None
        assert store.list() == [row]
    # The contract string is the vault entry name G02 uses, not a token or a made-up scheme.
    assert GITHUB_ACCESS_TOKEN_REF == "github.access_token"
    # The file is rollback material: untouched.
    envelope = json.loads(account_file.read_text(encoding="utf-8"))
    assert envelope["version"] == 1
    assert envelope["account"]["login"] == "octocat"


def test_migration_is_idempotent(state_home: Path, tmp_path: Path) -> None:
    account_file = _write_account(tmp_path / "github", _account())
    db = _db(tmp_path)
    with RemoteAccountStore(db) as store:
        first = store.migrate_legacy_github_account(account_file)
        second = store.migrate_legacy_github_account(account_file)
        third = store.migrate_legacy_github_account(account_file)
        assert first.status == LEGACY_ACCOUNT_CREATED
        assert second.status == LEGACY_ACCOUNT_UNCHANGED
        assert third.status == LEGACY_ACCOUNT_UNCHANGED
        assert first.account_id == second.account_id == third.account_id
        assert len(store.list()) == 1


def test_changed_account_updates_the_row(state_home: Path, tmp_path: Path) -> None:
    directory = tmp_path / "github"
    account_file = _write_account(directory, _account())
    db = _db(tmp_path)
    with RemoteAccountStore(db) as store:
        created = store.migrate_legacy_github_account(account_file)
        _write_account(
            directory,
            _account(display_name="Renamed Cat", scopes=("repo",), connected_at=1_700_000_900.0),
        )
        updated = store.migrate_legacy_github_account(account_file)
        assert updated.status == LEGACY_ACCOUNT_UPDATED
        assert updated.account_id == created.account_id  # id is stable: it is a parent key
        row = store.find("github", "octocat")
        assert row is not None
        assert row.display_name == "Renamed Cat"
        assert row.scopes == ("repo",)
        assert row.created_at == 1_700_000_900.0
        assert len(store.list()) == 1


def test_two_logins_are_two_rows(state_home: Path, tmp_path: Path) -> None:
    directory = tmp_path / "github"
    db = _db(tmp_path)
    with RemoteAccountStore(db) as store:
        store.migrate_legacy_github_account(_write_account(directory, _account()))
        store.migrate_legacy_github_account(_write_account(directory, _account(login="hubot")))
        assert {row.login for row in store.list()} == {"octocat", "hubot"}
        assert len(store.list()) == 2


# ---------------------------------------------------------------------------
# AC9 — absent / disconnected / corrupt / partial fail closed
# ---------------------------------------------------------------------------


def test_absent_account_file_is_a_no_op(state_home: Path, tmp_path: Path) -> None:
    with RemoteAccountStore(_db(tmp_path)) as store:
        result = store.migrate_legacy_github_account(tmp_path / "missing" / "account.json")
        assert result.status == LEGACY_ACCOUNT_ABSENT
        assert store.list() == []


def test_disconnected_envelope_writes_nothing(state_home: Path, tmp_path: Path) -> None:
    directory = tmp_path / "github"
    account_file = _write_account(directory, _account())
    db = _db(tmp_path)
    with RemoteAccountStore(db) as store:
        created = store.migrate_legacy_github_account(account_file)
        # G02's `clear()` writes exactly this envelope (disconnect).
        AccountStore(directory).clear()
        disconnected = store.migrate_legacy_github_account(account_file)
        assert disconnected.status == LEGACY_ACCOUNT_DISCONNECTED
        # A migration never deletes a row: disconnect is D04's RPC, not startup's decision.
        assert store.get(created.account_id or "") is not None
        assert len(store.list()) == 1


@pytest.mark.parametrize(
    "contents",
    [
        "{not json",
        json.dumps({"version": 2, "account": {"login": "x"}}),
        json.dumps({"version": 1, "account": {"login": ""}}),
        json.dumps({"version": 1, "account": {"login": "x", "scopes": "repo"}}),
        json.dumps(
            {
                "version": 1,
                "account": {
                    "login": "x",
                    "scopes": ["repo"],
                    "auth_kind": "unknown-kind",
                    "connected_at": 1.0,
                },
            }
        ),
        json.dumps(
            {
                "version": 1,
                "account": {
                    "login": "x",
                    "scopes": ["repo"],
                    "auth_kind": "oauth",
                    "connected_at": True,
                },
            }
        ),
    ],
)
def test_corrupt_or_partial_account_file_fails_closed_without_a_write(
    state_home: Path, tmp_path: Path, contents: str
) -> None:
    account_file = tmp_path / "github" / "account.json"
    account_file.parent.mkdir(parents=True)
    account_file.write_text(contents, encoding="utf-8")
    with RemoteAccountStore(_db(tmp_path)) as store:
        with pytest.raises(LegacyAccountError):
            store.migrate_legacy_github_account(account_file)
        assert store.list() == []


# ---------------------------------------------------------------------------
# AC10 — the token never reaches the database
# ---------------------------------------------------------------------------


def test_token_never_reaches_the_database(
    state_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("POSTEL_VAULT_KEYRING", "0")  # file-backed key, no OS keyring in CI
    vault = Vault(state_home / "vault")
    vault.put(GITHUB_ACCESS_TOKEN_REF, SECRET)
    account_file = _write_account(tmp_path / "github", _account())
    # A legacy / hand-edited JSON may carry a token-shaped extra field. G02 never writes it, and the
    # migration must drop it (it only promotes the whitelisted non-secret fields).
    envelope = json.loads(account_file.read_text(encoding="utf-8"))
    envelope["account"]["access_token"] = SECRET
    account_file.write_text(json.dumps(envelope), encoding="utf-8")
    db = _db(tmp_path)
    with RemoteAccountStore(db) as store:
        result = store.migrate_legacy_github_account(account_file)
        assert result.status == LEGACY_ACCOUNT_CREATED
        row = store.find("github", "octocat")
        assert row is not None
        # The reference is the vault entry name, and the vault is where the secret lives.
        assert row.token_ref == GITHUB_ACCESS_TOKEN_REF
        assert vault.get(row.token_ref) == SECRET
    # No column is secret-shaped, and no row value is the token.
    connection = open_state_db(db)
    try:
        columns = [
            str(info[1])
            for info in connection.execute("PRAGMA table_info(remote_accounts)").fetchall()
        ]
        assert "token_ref" in columns
        forbidden_names = ("access_token", "refresh_token", "token", "secret", "password")
        for forbidden in (*forbidden_names, "api_key"):
            assert forbidden not in columns
        values = [
            str(value)
            for row in connection.execute("SELECT * FROM remote_accounts").fetchall()
            for value in row
            if value is not None
        ]
        assert SECRET not in values
        schema = str(
            connection.execute("SELECT group_concat(sql, ' ') FROM sqlite_master").fetchone()[0]
        )
        assert SECRET not in schema
    finally:
        connection.close()
    # The raw database bytes (all pages, including the freelist) do not contain the token.
    assert SECRET.encode() not in db.read_bytes()
    # And the journal/WAL siblings, should they exist, do not either.
    for sibling in tmp_path.glob("state.db*"):
        assert SECRET.encode() not in sibling.read_bytes()
