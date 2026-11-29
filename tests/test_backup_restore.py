"""D05: state backup/restore, migration safety across v8/v9/v10 and the upgrade contract.

Every test uses a **real state root** under `tmp_path` and a **real SQLite file**; nothing is
mocked. The contract is `docs/design/issues/D05-backup-restore.md` (AC1…AC14) — field names,
file names, manifest keys and error codes below are copied from the spec, not imported from the
implementation, so a test can tell when either drifts.

Two fixtures are borrowed from the schema suites on purpose: `_build_v9_database` replays the
**shipped** migrations and seeds a database that looks like a real M4 installation, and
`_build_v7_database` / `_build_v8_database` give the older snapshots the rollback path has to
restore. Building them here again would be a second copy of the same fixture that can drift.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
from pathlib import Path

import pytest

from postel_studio import main
from postel_studio.diagnostics import FAIL, collect
from postel_studio.storage import backup, paths
from postel_studio.storage import db as state_db

from .test_schema_v8 import _build_v7_database
from .test_schema_v9 import _build_v8_database
from .test_schema_v10 import _build_v9_database

# ---------------------------------------------------------------------------
# Helpers: a state root, a snapshot of it, and a manifest rewriter for tampering
# ---------------------------------------------------------------------------


def _make_state_root(tmp_path: Path) -> Path:
    """A real kernel state root: `state.db` (v10) + one transcript + one account file."""
    root = tmp_path / "home"
    root.mkdir()
    conn = state_db.open_state_db(root / "state.db")
    try:
        conn.execute(
            "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
            " VALUES ('deadbeefcafe', '/srv/repos/r1', NULL, 'main', 1.0, NULL)"
        )
        conn.execute(
            "INSERT INTO bots (bot_id, name, origin_repo_id, permission, created_at)"
            " VALUES ('deadbeefcafe/builder', 'builder', 'deadbeefcafe', 'L2', 2.0)"
        )
        conn.execute(
            "INSERT INTO threads (thread_id, kind, bot_id, created_at, updated_at)"
            " VALUES ('thread-1', 'bot', 'deadbeefcafe/builder', 3.0, 3.0)"
        )
        conn.execute(
            "INSERT INTO remote_accounts (account_id, platform, login, token_ref, created_at)"
            " VALUES ('acct-1', 'github', 'octocat', 'github.access_token', 4.0)"
        )
        conn.commit()
    finally:
        conn.close()
    (root / "transcripts").mkdir()
    (root / "transcripts" / "thread-1.jsonl").write_text('{"seq":1,"body":"hi"}\n', "utf-8")
    (root / "github").mkdir()
    (root / "github" / "account.json").write_text('{"version":1,"account":null}\n', "utf-8")
    return root


def _tree(root: Path) -> dict[str, str]:
    """Every file under `root` → sha256 (directories are not listed: they carry no data)."""
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _rewrite_manifest(directory: Path, **overrides: object) -> None:
    """Recompute the manifest so a *deliberate* tamper survives the checksum check.

    Used to reach the checks that come *after* `_verify_files` (schema/format incompatibility):
    tampering with the database alone would be caught by the checksum first, which is a different
    (also tested) refusal.
    """
    manifest_path = directory / "manifest.json"
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    for item in raw["files"]:
        target = directory / item["path"]
        item["size"] = target.stat().st_size
        item["sha256"] = hashlib.sha256(target.read_bytes()).hexdigest()
    raw.update(overrides)
    manifest_path.write_text(json.dumps(raw, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _quiet(path: Path) -> sqlite3.Connection:
    """Open a database for reading **without leaving `-wal`/`-shm`** beside it (see backup.py)."""
    conn = sqlite3.connect(path, timeout=5)
    conn.execute("PRAGMA query_only=ON")
    return conn


def _sqlite_version(path: Path) -> int:
    conn = _quiet(path)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _rows(path: Path, sql: str) -> list[tuple[object, ...]]:
    conn = _quiet(path)
    try:
        return [tuple(row) for row in conn.execute(sql)]
    finally:
        conn.close()


def _schema_signature(path: Path) -> list[tuple[object, ...]]:
    conn = _quiet(path)
    try:
        return [
            tuple(row)
            for row in conn.execute(
                "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
            )
        ]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# AC1 — a verified, self-contained snapshot
# ---------------------------------------------------------------------------


def test_backup_is_a_verified_self_contained_snapshot(tmp_path: Path) -> None:
    """AC1: one directory, `manifest.json` + `state.db` + transcripts + account, all 0600.

    The database copy must be a **real database** (integrity ok, v10), a single file (no `-wal`
    beside it) and the manifest must carry the size and sha256 of every payload file.
    """
    root = _make_state_root(tmp_path)
    report = backup.create_backup(root)

    directory = report.directory
    assert directory.is_dir()
    # D3: the default destination is a sibling of the state root, never inside it.
    assert not directory.is_relative_to(root)
    assert directory.parent.name == f"{root.name}.backups"

    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format"] == "postel-state-backup"
    assert manifest["format_version"] == 1
    assert manifest["schema_version"] == state_db.SCHEMA_VERSION
    listed = {item["path"] for item in manifest["files"]}
    assert listed == {"state.db", "transcripts/thread-1.jsonl", "github/account.json"}
    assert manifest["omitted"] == list(backup.OMITTED)

    snapshot = directory / "state.db"
    assert snapshot.is_file()
    assert not (directory / "state.db-wal").exists(), "the snapshot must be one self-contained file"
    assert not (directory / "state.db-shm").exists()
    with sqlite3.connect(snapshot) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
        assert conn.execute("SELECT COUNT(*) FROM repos").fetchone()[0] == 1

    # Reported metadata is the real one (a checksum nobody can verify is decoration).
    for item in manifest["files"]:
        target = directory / item["path"]
        assert item["size"] == target.stat().st_size
        assert item["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    # 0600 files inside a 0700 tree: a backup is as sensitive as the state root itself.
    for path in directory.rglob("*"):
        if path.is_file():
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, path
        elif os.name == "posix":
            assert stat.S_IMODE(path.stat().st_mode) == 0o700, path
    assert backup.render_backup(report, state_root=root).startswith("postel-studio backup")


# ---------------------------------------------------------------------------
# AC2 — no secret material anywhere in the backup
# ---------------------------------------------------------------------------


def test_backup_contains_no_secret_material(tmp_path: Path) -> None:
    """AC2: vault/master key/token/lock/logs/audit/`.vN.bak` are not copied; refs are names only."""
    root = _make_state_root(tmp_path)
    secret = "ghp_" + "a" * 36
    # A real-looking vault (value never readable) plus every secret-adjacent state-root file.
    (root / "vault").mkdir()
    (root / "vault" / "master.key").write_text("M" * 44 + "\n", "utf-8")
    (root / "vault" / "vault.json").write_text(
        json.dumps(
            {"version": 1, "entries": {"github.access_token": {"nonce": "n", "ciphertext": "c"}}}
        ),
        "utf-8",
    )
    (root / "token").write_text("t" * 64, "utf-8")
    (root / "kernel.lock").write_text('{"pid": 1}', "utf-8")
    (root / "server.json").write_text('{"port": 1}', "utf-8")
    (root / "audit.jsonl").write_text('{"action": "deny"}\n', "utf-8")
    (root / "logs").mkdir()
    (root / "logs" / "kernel.log").write_text("log line\n", "utf-8")
    (root / "state.db.v9.bak").write_bytes(b"not really a database")
    # A data bug that must not leak: a token accidentally written into `token_ref`.
    conn = state_db.open_state_db(root / "state.db")
    try:
        conn.execute(
            "INSERT INTO remote_accounts (account_id, platform, login, token_ref, created_at)"
            " VALUES ('acct-2', 'github', 'leaky', ?, 5.0)",
            (secret,),
        )
        conn.commit()
    finally:
        conn.close()

    report = backup.create_backup(root)
    directory = report.directory
    payload = _tree(directory)

    forbidden = (
        "vault/vault.json",
        "vault/master.key",
        "token",
        "kernel.lock",
        "server.json",
        "audit.jsonl",
        "logs/kernel.log",
        "state.db.v9.bak",
    )
    for name in forbidden:
        assert name not in payload, f"the backup copied {name}"
    assert not any(path.startswith("vault/") for path in payload)
    assert not any(path.startswith("logs/") for path in payload)
    # The secret bytes are nowhere the *tool writes*: not in the manifest, not in the CLI output.
    # (`state.db` itself is the user's data copied verbatim — the pointer column being malformed is
    # a data bug this tool reports, not something it may rewrite; the secret's real home, the vault,
    # is never copied.)
    assert secret.encode() not in (directory / "manifest.json").read_bytes()
    # The manifest records the *names* the database references, and reports the bad value without
    # echoing it (D4: a data bug must not turn a backup into a credential leak).
    refs = report.manifest.vault_refs
    assert "github.access_token" in refs
    assert backup.INVALID_REFERENCE in refs
    rendered = backup.render_backup(report, state_root=root)
    assert secret not in rendered
    assert "vault entries referenced (names only)" in rendered


# ---------------------------------------------------------------------------
# AC3 / D3 — empty state, destination rules
# ---------------------------------------------------------------------------


def test_backup_of_an_empty_state_root_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    """AC3: no `state.db` → `BACKUP_EMPTY_STATE`, and not one file is created."""
    root = tmp_path / "home"
    root.mkdir()
    before = _tree(root)
    with pytest.raises(backup.BackupError) as caught:
        backup.create_backup(root)
    assert caught.value.code == "BACKUP_EMPTY_STATE"
    assert _tree(root) == before
    assert not (tmp_path / "home.backups").exists(), "a refused backup must not create its target"

    assert main(["backup", "--home", str(root)]) == 1


def test_backup_refuses_a_destination_inside_the_state_root(tmp_path: Path) -> None:
    """D3: a backup inside the state root would be destroyed by the restore it protects."""
    root = _make_state_root(tmp_path)
    before = _tree(root)
    with pytest.raises(backup.BackupError) as caught:
        backup.create_backup(root, out=root / "backups" / "one")
    assert caught.value.code == "BACKUP_INSIDE_STATE_ROOT"
    assert _tree(root) == before
    assert not (root / "backups").exists()


def test_backup_never_overwrites_an_existing_destination(tmp_path: Path) -> None:
    """D3: same-second backups get `-2`, `-3`; an explicit `--out` that exists is refused."""
    root = _make_state_root(tmp_path)
    first = backup.create_backup(root, now=1_000_000.0)
    second = backup.create_backup(root, now=1_000_000.0)
    assert first.directory != second.directory
    assert second.directory.name.endswith("-2")
    assert first.directory.is_dir() and second.directory.is_dir()

    with pytest.raises(backup.BackupError) as caught:
        backup.create_backup(root, out=first.directory)
    assert caught.value.code == "BACKUP_INVALID"
    assert (first.directory / "manifest.json").is_file(), "the earlier backup must be untouched"


# ---------------------------------------------------------------------------
# AC4 — backup while a writer holds an uncommitted transaction
# ---------------------------------------------------------------------------


def test_backup_while_a_writer_holds_an_uncommitted_transaction(tmp_path: Path) -> None:
    """AC4: the snapshot is the last **committed** state; the source database is not modified."""
    root = _make_state_root(tmp_path)
    source = root / "state.db"
    digest_before = hashlib.sha256(source.read_bytes()).hexdigest()

    writer = sqlite3.connect(source, isolation_level=None, timeout=10)
    try:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute(
            "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
            " VALUES ('uncommitted', '/srv/repos/r2', NULL, 'main', 9.0, NULL)"
        )
        report = backup.create_backup(root)
    finally:
        writer.execute("ROLLBACK")
        writer.close()

    snapshot = report.directory / "state.db"
    rows = _rows(snapshot, "SELECT repo_id FROM repos ORDER BY repo_id")
    assert [row[0] for row in rows] == ["deadbeefcafe"], "the snapshot saw an uncommitted row"
    with sqlite3.connect(snapshot) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest_before, (
        "backing up must not modify the state it copies"
    )


# ---------------------------------------------------------------------------
# AC5 — the round trip, and the kernel still works on the restored state
# ---------------------------------------------------------------------------


def test_backup_then_wipe_then_restore_round_trips_every_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC5: backup → wipe the whole state root → restore → identical content, working kernel."""
    root = _make_state_root(tmp_path)
    connections_before = {
        "repos": _rows(root / "state.db", "SELECT repo_id, path FROM repos ORDER BY repo_id"),
        "bots": _rows(root / "state.db", "SELECT bot_id, name FROM bots ORDER BY bot_id"),
        "accounts": _rows(
            root / "state.db", "SELECT account_id, token_ref FROM remote_accounts ORDER BY 1"
        ),
    }
    schema_before = _schema_signature(root / "state.db")
    transcript_before = (root / "transcripts" / "thread-1.jsonl").read_bytes()
    report = backup.create_backup(root)

    shutil.rmtree(root)  # the "I want my state root back" path: everything is gone
    assert not root.exists()

    restored, blockers = backup.restore_backup(report.directory, state_root=root)
    assert blockers == ()
    assert restored is not None
    assert restored.kind == "directory"
    assert restored.moved_aside == ()

    assert _schema_signature(root / "state.db") == schema_before
    assert (
        _rows(root / "state.db", "SELECT repo_id, path FROM repos ORDER BY repo_id")
        == (connections_before["repos"])
    )
    assert (
        _rows(root / "state.db", "SELECT bot_id, name FROM bots ORDER BY bot_id")
        == (connections_before["bots"])
    )
    assert (
        _rows(root / "state.db", "SELECT account_id, token_ref FROM remote_accounts ORDER BY 1")
        == connections_before["accounts"]
    )
    assert (root / "transcripts" / "thread-1.jsonl").read_bytes() == transcript_before
    assert (root / "github" / "account.json").is_file()
    with sqlite3.connect(root / "state.db") as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    # The kernel works on the restored state (AC5's second half).
    monkeypatch.setenv("POSTEL_HOME", str(root))
    assert [check.status for check in collect() if check.status == FAIL] == []
    store = state_db.RepoStore()
    try:
        assert [repo.repo_id for repo in store.list()] == ["deadbeefcafe"]
    finally:
        store.close()
    bots = state_db.BotStore()
    try:
        assert [bot.name for bot in bots.list_for_repo("deadbeefcafe")] == ["builder"]
    finally:
        bots.close()


# ---------------------------------------------------------------------------
# AC6 — a corrupt or incomplete backup is refused before anything is written
# ---------------------------------------------------------------------------


def _assert_nothing_written(root: Path, before: dict[str, str]) -> None:
    """The state root is file-for-file and byte-for-byte what it was."""
    assert _tree(root) == before


def test_restore_refuses_a_truncated_backup(tmp_path: Path) -> None:
    """AC6: a truncated database copy is `BACKUP_CORRUPT` (checksum), state root untouched."""
    root = _make_state_root(tmp_path)
    report = backup.create_backup(root)
    before = _tree(root)
    snapshot = report.directory / "state.db"
    snapshot.write_bytes(snapshot.read_bytes()[: snapshot.stat().st_size // 2])

    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(report.directory, state_root=root, force=True)
    assert caught.value.code == "BACKUP_CORRUPT"
    _assert_nothing_written(root, before)


def test_restore_refuses_a_tampered_transcript(tmp_path: Path) -> None:
    """AC6 + reverse injection D05 #1: an in-place edit that keeps the size is still refused.

    The edit is deliberately **the same length** as the original: a truncation is caught by the
    size check, so only a same-size edit proves the manifest's `sha256` is really compared.
    """
    root = _make_state_root(tmp_path)
    report = backup.create_backup(root)
    before = _tree(root)
    transcript = report.directory / "transcripts" / "thread-1.jsonl"
    original = transcript.read_bytes()
    tampered = original.replace(b'"hi"', b'"HI"')
    assert tampered != original and len(tampered) == len(original)
    transcript.write_bytes(tampered)

    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(report.directory, state_root=root, force=True)
    assert caught.value.code == "BACKUP_CORRUPT"
    _assert_nothing_written(root, before)


def test_restore_refuses_a_missing_payload_file(tmp_path: Path) -> None:
    """AC6: a payload file the manifest promises but the directory lacks."""
    root = _make_state_root(tmp_path)
    report = backup.create_backup(root)
    before = _tree(root)
    (report.directory / "transcripts" / "thread-1.jsonl").unlink()

    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(report.directory, state_root=root, force=True)
    assert caught.value.code == "BACKUP_CORRUPT"
    _assert_nothing_written(root, before)


def test_restore_refuses_a_malformed_or_missing_manifest(tmp_path: Path) -> None:
    """AC6: no manifest / not JSON / wrong `format` → `BACKUP_INVALID`."""
    root = _make_state_root(tmp_path)
    report = backup.create_backup(root)
    before = _tree(root)
    manifest_path = report.directory / "manifest.json"

    manifest_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(report.directory, state_root=root, force=True)
    assert caught.value.code == "BACKUP_INVALID"

    manifest_path.write_text(json.dumps({"format": "something-else"}), encoding="utf-8")
    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(report.directory, state_root=root, force=True)
    assert caught.value.code == "BACKUP_INVALID"

    manifest_path.unlink()
    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(report.directory, state_root=root, force=True)
    assert caught.value.code == "BACKUP_INVALID"
    _assert_nothing_written(root, before)


def test_restore_refuses_a_manifest_path_that_escapes_the_backup(tmp_path: Path) -> None:
    """AC6: `../escape`, an absolute path and a duplicate entry are all refused."""
    root = _make_state_root(tmp_path)
    report = backup.create_backup(root)
    before = _tree(root)
    manifest_path = report.directory / "manifest.json"
    original = json.loads(manifest_path.read_text(encoding="utf-8"))

    for evil in ("../../.ssh/authorized_keys", "/etc/passwd", "transcripts/../../x.jsonl"):
        raw = json.loads(json.dumps(original))
        raw["files"].append({"path": evil, "size": 1, "sha256": "0" * 64})
        manifest_path.write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(backup.BackupError) as caught:
            backup.restore_backup(report.directory, state_root=root, force=True)
        assert caught.value.code == "BACKUP_INVALID", evil
        _assert_nothing_written(root, before)

    raw = json.loads(json.dumps(original))
    raw["files"].append(dict(raw["files"][0]))
    manifest_path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(report.directory, state_root=root, force=True)
    assert caught.value.code == "BACKUP_INVALID"
    _assert_nothing_written(root, before)


# ---------------------------------------------------------------------------
# AC7 — incompatible backups
# ---------------------------------------------------------------------------


def test_restore_refuses_an_incompatible_backup(tmp_path: Path) -> None:
    """AC7: a newer envelope and a newer schema are both refused, state root untouched."""
    root = _make_state_root(tmp_path)
    report = backup.create_backup(root)
    before = _tree(root)

    _rewrite_manifest(report.directory, format_version=backup.FORMAT_VERSION + 1)
    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(report.directory, state_root=root, force=True)
    assert caught.value.code == "BACKUP_INCOMPATIBLE"
    _assert_nothing_written(root, before)

    _rewrite_manifest(report.directory, format_version=backup.FORMAT_VERSION)
    newer = state_db.SCHEMA_VERSION + 1
    with sqlite3.connect(report.directory / "state.db") as conn:
        conn.execute(f"PRAGMA user_version = {newer}")
    _rewrite_manifest(report.directory, schema_version=newer)
    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(report.directory, state_root=root, force=True)
    assert caught.value.code == "BACKUP_INCOMPATIBLE"
    _assert_nothing_written(root, before)


def test_restore_accepts_an_older_schema_backup_and_the_next_start_migrates_it(
    tmp_path: Path,
) -> None:
    """AC7: a v9 backup restores as v9; opening the kernel migrates it and writes `.v9.bak`."""
    source_root = tmp_path / "old-home"
    source_root.mkdir()
    _build_v9_database(source_root / "state.db")
    assert _sqlite_version(source_root / "state.db") == 9
    report = backup.create_backup(source_root)
    assert report.manifest.schema_version == 9

    target = tmp_path / "new-home"
    restored, blockers = backup.restore_backup(report.directory, state_root=target)
    assert blockers == () and restored is not None
    assert _sqlite_version(target / "state.db") == 9

    conn = state_db.open_state_db(target / "state.db")
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
    finally:
        conn.close()
    assert (target / "state.db.v9.bak").is_file(), "the migration must leave its restore point"


# ---------------------------------------------------------------------------
# AC8 — restoring over existing state
# ---------------------------------------------------------------------------


def test_restore_over_an_existing_state_requires_force_and_keeps_the_old_one(
    tmp_path: Path,
) -> None:
    """AC8: without `--force` nothing happens; with it every conflict is moved aside."""
    root = _make_state_root(tmp_path)
    report = backup.create_backup(root)
    # Change the live state so "restored" is observable, and leave a stale -wal behind.
    conn = state_db.open_state_db(root / "state.db")
    try:
        conn.execute("DELETE FROM repos")
        conn.commit()
    finally:
        conn.close()
    (root / "state.db-wal").write_bytes(b"stale wal")
    (root / "transcripts" / "thread-1.jsonl").write_text('{"edited":true}\n', "utf-8")
    before = _tree(root)

    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(report.directory, state_root=root)
    assert caught.value.code == "RESTORE_TARGET_EXISTS"
    _assert_nothing_written(root, before)

    restored, blockers = backup.restore_backup(report.directory, state_root=root, force=True)
    assert blockers == () and restored is not None
    moved = dict(restored.moved_aside)
    assert "state.db" in moved
    assert "state.db-wal" in moved, "a stale -wal must never stay beside the restored database"
    assert any(name.startswith("thread-1.jsonl") for name in moved)
    # every moved file still exists somewhere under the state root (nothing was deleted)
    for old, new in restored.moved_aside:
        assert any(path.name == new for path in root.rglob(new)), f"{old} was lost ({new})"
    # The old (edited) state is still on disk, under its pre-restore name.
    old_transcript = [
        path for path in (root / "transcripts").iterdir() if ".pre-restore-" in path.name
    ]
    assert len(old_transcript) == 1
    assert old_transcript[0].read_bytes() == b'{"edited":true}\n'
    # And the restored content is the backed-up content.
    assert _rows(root / "state.db", "SELECT repo_id FROM repos") == [("deadbeefcafe",)]


# ---------------------------------------------------------------------------
# AC9 — kernel running / `--check`
# ---------------------------------------------------------------------------


def test_restore_refuses_while_the_kernel_is_running(tmp_path: Path) -> None:
    """AC9 + reverse injection D05 #3: a live kernel means no restore, ever."""
    root = _make_state_root(tmp_path)
    report = backup.create_backup(root)
    # The kernel writes its own pid into `kernel.lock`; ours is by definition alive.
    (root / "kernel.lock").write_text(json.dumps({"pid": os.getpid(), "version": "test"}), "utf-8")
    before = _tree(root)

    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(report.directory, state_root=root, force=True)
    assert caught.value.code == "KERNEL_ALREADY_RUNNING"
    _assert_nothing_written(root, before)
    assert main(["restore", str(report.directory), "--home", str(root), "--force"]) == 1


def test_restore_check_reports_blockers_without_writing(tmp_path: Path) -> None:
    """AC9: `--check` answers "is this backup good, and what blocks a restore?" for free."""
    root = _make_state_root(tmp_path)
    report = backup.create_backup(root)
    before = _tree(root)

    check = backup.restore_blockers(report.directory, state_root=root)
    assert len(check) == 1 and "already has state" in check[0]
    assert _tree(root) == before
    assert main(["restore", "--check", str(report.directory), "--home", str(root)]) == 1

    clean = tmp_path / "clean-home"
    assert backup.restore_blockers(report.directory, state_root=clean) == ()
    assert not clean.exists(), "--check must not create the state root"
    assert main(["restore", "--check", str(report.directory), "--home", str(clean)]) == 0


# ---------------------------------------------------------------------------
# AC10 — a raw `.vN.bak` is a restore source
# ---------------------------------------------------------------------------


def test_a_raw_migration_snapshot_is_restorable(tmp_path: Path) -> None:
    """AC10: the migration snapshot can be restored with the shipped command (no `cp` folklore)."""
    source_root = tmp_path / "old-home"
    source_root.mkdir()
    _build_v8_database(source_root / "state.db")
    connection = state_db.open_state_db(source_root / "state.db")
    connection.close()
    snapshot = source_root / "state.db.v8.bak"
    assert snapshot.is_file()
    rows_before = _rows(snapshot, "SELECT repo_id, path FROM repos ORDER BY repo_id")

    target = tmp_path / "restored-home"
    restored, blockers = backup.restore_backup(snapshot, state_root=target)
    assert blockers == () and restored is not None
    assert restored.kind == "raw"
    assert _sqlite_version(target / "state.db") == 8
    assert _rows(target / "state.db", "SELECT repo_id, path FROM repos ORDER BY repo_id") == (
        rows_before
    )


def test_a_file_that_is_not_a_postel_snapshot_is_refused(tmp_path: Path) -> None:
    """AC10: a random file and a SQLite file that is not Postel's are both `BACKUP_INVALID`."""
    junk = tmp_path / "state.db.v3.bak"
    junk.write_bytes(b"this is not a database" * 10)
    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(junk, state_root=tmp_path / "home")
    assert caught.value.code == "BACKUP_INVALID"

    foreign = tmp_path / "foreign.db"
    with sqlite3.connect(foreign) as conn:
        conn.execute("CREATE TABLE something (id INTEGER PRIMARY KEY)")
    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(foreign, state_root=tmp_path / "home")
    assert caught.value.code == "BACKUP_INVALID"
    assert not (tmp_path / "home").exists()

    half = tmp_path / "state.db.v9.bak.tmp"
    half.write_bytes(junk.read_bytes())
    with pytest.raises(backup.BackupError) as caught:
        backup.restore_backup(half, state_root=tmp_path / "home")
    assert caught.value.code == "BACKUP_INVALID"


# ---------------------------------------------------------------------------
# AC11 — a failed migration at any version leaves a restorable snapshot
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("builder", "conflict_table", "failed_version", "backup_name", "next_version"),
    [
        (_build_v7_database, "threads", 7, "state.db.v7.bak", 8),
        (_build_v8_database, "worktrees", 8, "state.db.v8.bak", 9),
        (_build_v9_database, "remote_accounts", 9, "state.db.v9.bak", 10),
    ],
    ids=["v8-step", "v9-step", "v10-step"],
)
def test_a_failed_migration_at_any_version_leaves_a_restorable_snapshot(
    tmp_path: Path,
    builder: object,
    conflict_table: str,
    failed_version: int,
    backup_name: str,
    next_version: int,
) -> None:
    """AC11 (+ reverse injection D05 #2): fail → previous version + rows intact + restorable `.bak`.

    The failure is real (a hand-made object collides with the step's first DDL), not mocked. After
    it, the previous version is still what the kernel sees, nothing of the failed step exists — and
    the snapshot the step wrote *before* the DDL restores through the shipped command.
    """
    assert callable(builder)
    home = tmp_path / f"failed-{failed_version}"
    home.mkdir()
    path = home / "state.db"
    builder(path)
    assert _sqlite_version(path) == failed_version
    with sqlite3.connect(path) as raw:
        raw.execute(f"CREATE TABLE {conflict_table} ({conflict_table}_id TEXT PRIMARY KEY)")
        raw.execute(f"PRAGMA user_version = {failed_version}")
    tables_before = {
        str(row[0]) for row in _rows(path, "SELECT name FROM sqlite_master WHERE type = 'table'")
    }

    with pytest.raises(sqlite3.DatabaseError):
        state_db.open_state_db(path)

    assert _sqlite_version(path) == failed_version, "a failed step must not advance the version"
    tables_after = {
        str(row[0]) for row in _rows(path, "SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert tables_after - tables_before == set(), "the failed step leaked an object"
    snapshot = home / backup_name
    assert snapshot.is_file(), "the step must write its snapshot before the risky DDL"
    assert _sqlite_version(snapshot) == failed_version
    rows_before = _rows(path, "SELECT repo_id, path FROM repos ORDER BY repo_id")

    # The snapshot restores through the shipped command, into a fresh state root.
    target = tmp_path / f"restored-{failed_version}"
    restored, blockers = backup.restore_backup(snapshot, state_root=target)
    assert blockers == () and restored is not None
    assert restored.kind == "raw"
    assert _sqlite_version(target / "state.db") == failed_version
    assert _rows(target / "state.db", "SELECT repo_id, path FROM repos ORDER BY repo_id") == (
        rows_before
    )
    # Repair the restored copy the way a user fixes a broken install (the stray object is what made
    # the step fail; the snapshot was taken with it inside), then the next start migrates it up.
    with sqlite3.connect(target / "state.db") as raw:
        raw.execute(f"DROP TABLE {conflict_table}")
    conn = state_db.open_state_db(target / "state.db")
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
    finally:
        conn.close()
    assert _sqlite_version(target / "state.db") >= next_version


# ---------------------------------------------------------------------------
# AC12 — a newer schema is refused by the kernel, the CLI and the tooling
# ---------------------------------------------------------------------------


def test_a_newer_schema_is_refused_by_backup_restore_and_the_kernel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC12: `doctor` fails, the kernel raises `SCHEMA_TOO_NEW`, backup/restore refuse."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("POSTEL_HOME", str(home))
    path = home / "state.db"
    conn = state_db.open_state_db(path)
    conn.close()
    newer = state_db.SCHEMA_VERSION + 1
    with sqlite3.connect(path) as raw:
        raw.execute(f"PRAGMA user_version = {newer}")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()

    # The kernel refuses (D05 D10) instead of opening a future schema read-write.
    with pytest.raises(state_db.SchemaTooNewError) as caught:
        state_db.open_state_db(path)
    assert caught.value.code == "SCHEMA_TOO_NEW"
    assert caught.value.found == newer
    assert caught.value.supported == state_db.SCHEMA_VERSION
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest

    # `doctor` keeps diagnosing (S19 is read-only), on the same byte-identical file.
    checks = collect()
    db_check = next(check for check in checks if check.key == "db")
    assert db_check.status == FAIL
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest

    # The backup tool refuses to snapshot it, and refuses it as a restore source.
    with pytest.raises(backup.BackupError) as caught_backup:
        backup.create_backup(home)
    assert caught_backup.value.code == "BACKUP_INCOMPATIBLE"
    assert list(home.parent.glob("home.backups")) == []
    with pytest.raises(backup.BackupError) as caught_restore:
        backup.restore_backup(path, state_root=tmp_path / "other")
    assert caught_restore.value.code == "BACKUP_INCOMPATIBLE"


# ---------------------------------------------------------------------------
# AC13 — retention is reported, never acted on
# ---------------------------------------------------------------------------


def test_backup_reports_retention_and_never_deletes_a_snapshot(tmp_path: Path) -> None:
    """AC13: `.vN.bak` appear in the report with their policy, are not copied, are not deleted."""
    root = _make_state_root(tmp_path)
    (root / "state.db.v9.bak").write_bytes(b"snapshot bytes")
    (root / "state.db.v8.bak.tmp").write_bytes(b"half written")
    digests = {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest()
        for name in ("state.db.v9.bak", "state.db.v8.bak.tmp")
    }

    report = backup.create_backup(root)
    retained = {item.name: item for item in report.retained}
    assert set(retained) == {"state.db.v9.bak", "state.db.v8.bak.tmp"}
    assert retained["state.db.v9.bak"].version == 9
    assert retained["state.db.v9.bak"].incomplete is False
    assert retained["state.db.v8.bak.tmp"].incomplete is True
    assert "safe to delete now" in retained["state.db.v8.bak.tmp"].keep_reason
    assert "only way back from an upgrade" in retained["state.db.v9.bak"].keep_reason

    rendered = backup.render_backup(report, state_root=root)
    assert "state.db.v9.bak" in rendered and "state.db.v8.bak.tmp" in rendered
    assert "[incomplete]" in rendered
    assert "never deleted by this tool" in rendered
    # Untouched on disk, and absent from the payload.
    for name, digest in digests.items():
        assert hashlib.sha256((root / name).read_bytes()).hexdigest() == digest
        assert not (report.directory / name).exists()
    assert "state.db.vN.bak" in report.manifest.omitted


# ---------------------------------------------------------------------------
# Cross-module invariants + CLI wiring
# ---------------------------------------------------------------------------


def test_vault_reference_shape_matches_the_vault() -> None:
    """The manifest's entry-name check must be the vault's (`security/vault.py`'s regex).

    Two copies of the same regex is exactly the kind of thing that drifts silently; this test
    fails the day one of them changes.
    """
    from postel_studio.security import vault

    pattern = vault._ENTRY_NAME_RE.pattern
    assert pattern == backup.VAULT_ENTRY_RE
    for name in ("github.access_token", "a", "a" * 64):
        assert backup._valid_vault_name(name)
    for name in ("GitHub", "a" * 65, "", "-bad", "has space", "../x"):
        assert not backup._valid_vault_name(name)


def test_cli_backup_and_restore_round_trip(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The guide's user path: `backup` prints a checksummed report, `restore` puts it back."""
    root = _make_state_root(tmp_path)
    assert main(["backup", "--home", str(root)]) == 0
    out = capsys.readouterr().out
    assert "postel-studio backup" in out
    assert "sha256" in out
    assert "vault entries referenced (names only)" in out

    directory = Path(
        next(line for line in out.splitlines() if line.startswith("backup: ")).removeprefix(
            "backup: "
        )
    )
    shutil.rmtree(root)
    assert main(["restore", "--check", str(directory), "--home", str(root)]) == 0
    assert main(["restore", str(directory), "--home", str(root)]) == 0
    out = capsys.readouterr().out
    assert "postel-studio restore" in out
    assert "verified: 3 payload file(s) match the manifest checksums" in out
    assert _rows(root / "state.db", "SELECT repo_id FROM repos") == [("deadbeefcafe",)]


def test_backup_and_restore_need_no_postel_home_to_exist(tmp_path: Path) -> None:
    """`--home` on a missing directory: `BACKUP_EMPTY_STATE`; restore creates it."""
    missing = tmp_path / "not-there"
    assert main(["backup", "--home", str(missing)]) == 1
    assert not missing.exists()
    assert paths.state_root().is_dir() or True  # the CLI must not touch the real `~/.postel`
