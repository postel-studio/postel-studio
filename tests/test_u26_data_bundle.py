"""U26 · 导出 / 导入：一个可校验的状态包（规格 `docs/design/issues/U26-data-bundle.md`）。

每条约束都用真实状态根、真 SQLite 文件、真 zip 文件验。要守的东西：

- 包里永远是 D05 的 manifest + 每个文件的 size/sha256；vault、密钥、日志、锁进不来；
- 预检先做（路径 → 归档结构 → 大小 → 私有临时目录 → `verify_backup` → 条目集 → 冲突），
  任何失败对状态根与 `.imports/` 是**零字节**；
- 导入只写 `<state-root>.imports/<stamp>/`（一份既有 restore 能直接吃的备份目录），
  不热替换运行中的 `state.db`；真正的换入仍是 `postel-studio restore`。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import zipfile
from pathlib import Path
from typing import cast

import pytest

from postel_studio.api import errors, frames, gateway
from postel_studio.api.bundle import (
    BUNDLE_CONFLICT,
    BUNDLE_CORRUPT,
    BUNDLE_INCOMPATIBLE,
    BUNDLE_INVALID,
    BundleService,
)
from postel_studio.storage import backup
from postel_studio.storage import db as state_db
from postel_studio.web import assets

from .test_backup_restore import _make_state_root, _tree
from .test_schema_v10 import _build_v9_database

FIXED_NOW = 1_800_000_000.0
EXPECTED_KEYS = {
    "bundle.export": {
        "path",
        "bytes",
        "sha256",
        "format",
        "formatVersion",
        "schemaVersion",
        "appVersion",
        "createdAt",
        "files",
        "vaultRefs",
        "omitted",
    },
    "bundle.import.inspect": {
        "valid",
        "code",
        "reason",
        "schemaVersion",
        "appVersion",
        "createdAt",
        "files",
        "vaultRefs",
        "omitted",
        "conflicts",
        "kernelRunning",
        "needsConfirm",
    },
    "bundle.import": {
        "path",
        "schemaVersion",
        "files",
        "vaultRefs",
        "conflicts",
        "kernelRunning",
        "nextCommand",
    },
}


# ---------------------------------------------------------------------------
# Helpers: zip read/write, manifest rewriting, a fixed-clock service
# ---------------------------------------------------------------------------


def _service(root: Path, now: float = FIXED_NOW) -> BundleService:
    return BundleService(root, now=lambda: now)


def _items(bundle: Path) -> list[tuple[str, bytes]]:
    with zipfile.ZipFile(bundle) as archive:
        return [(info.filename, archive.read(info)) for info in archive.infolist()]


def _write_items(path: Path, items: list[tuple[str, bytes]]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in items:
            archive.writestr(name, data)
    return path


def _replace_items(
    source: Path,
    destination: Path,
    *,
    replace: dict[str, bytes] | None = None,
    drop: set[str] | None = None,
    add: list[tuple[str, bytes]] | None = None,
) -> Path:
    """Copy a bundle with a few entries replaced/dropped/added (everything else byte-for-byte)."""
    replaced = replace or {}
    dropped = drop or set()
    items = [
        (name, replaced.get(name, data)) for name, data in _items(source) if name not in dropped
    ]
    return _write_items(destination, items + list(add or []))


def _manifest_of(bundle: Path) -> dict[str, object]:
    with zipfile.ZipFile(bundle) as archive:
        raw = json.loads(archive.read("manifest.json"))
    assert isinstance(raw, dict)
    return raw


def _with_manifest(bundle: Path, destination: Path, **overrides: object) -> Path:
    items = dict(_items(bundle))
    manifest = json.loads(items["manifest.json"])
    manifest.update(overrides)
    items["manifest.json"] = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
    return _write_items(destination, list(items.items()))


def _replace_payload_and_rehash(
    bundle: Path, destination: Path, name: str, new_bytes: bytes
) -> Path:
    """Replace one payload and recompute its manifest size/sha (reaches the DB integrity check)."""
    items = dict(_items(bundle))
    manifest = json.loads(items["manifest.json"])
    for item in manifest["files"]:
        if item["path"] == name:
            item["size"] = len(new_bytes)
            item["sha256"] = hashlib.sha256(new_bytes).hexdigest()
    items[name] = new_bytes
    items["manifest.json"] = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
    return _write_items(destination, list(items.items()))


def _assert_refused_by_inspect(
    service: BundleService, bundle: Path, code: str
) -> dict[str, object]:
    report = service.inspect_import({"path": str(bundle)})
    assert report["valid"] is False, report
    assert report["code"] == code, report
    assert isinstance(report["reason"], str) and report["reason"], report
    assert report["files"] == [] and report["vaultRefs"] == [] and report["conflicts"] == []
    assert report["needsConfirm"] is False
    assert not service.default_imports_root().exists(), "inspect must never create staging"
    return report


# ---------------------------------------------------------------------------
# AC1 — export writes a verifiable bundle with a D05 manifest
# ---------------------------------------------------------------------------


def test_export_writes_a_verifiable_bundle_with_a_manifest(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    service = _service(root)
    result = service.export({})

    assert set(result) == EXPECTED_KEYS["bundle.export"]
    bundle = Path(str(result["path"]))
    assert bundle.name == "20270115T080000Z.postelbundle"
    assert bundle.parent == tmp_path / "home.bundles"
    assert bundle.is_file()
    assert result["bytes"] == bundle.stat().st_size
    assert result["sha256"] == hashlib.sha256(bundle.read_bytes()).hexdigest()
    assert result["format"] == backup.FORMAT
    assert result["formatVersion"] == backup.FORMAT_VERSION
    assert result["schemaVersion"] == state_db.SCHEMA_VERSION

    with zipfile.ZipFile(bundle) as archive:
        names = archive.namelist()
        manifest = json.loads(archive.read("manifest.json"))
        payloads = {name: archive.read(name) for name in names if name != "manifest.json"}
    assert names[0] == "manifest.json", "manifest is written first"
    assert set(names) == {
        "manifest.json",
        "state.db",
        "transcripts/thread-1.jsonl",
        "github/account.json",
    }
    assert manifest["format"] == backup.FORMAT
    assert manifest["format_version"] == backup.FORMAT_VERSION
    assert manifest["schema_version"] == state_db.SCHEMA_VERSION
    assert manifest["omitted"] == list(backup.OMITTED)
    assert manifest["files"] == result["files"]
    for item in manifest["files"]:
        data = payloads[item["path"]]
        assert item["size"] == len(data)
        assert item["sha256"] == hashlib.sha256(data).hexdigest()
    # `state.db` is stored, not deflated: a legitimate bundle can never trip the ratio guard.
    with zipfile.ZipFile(bundle) as archive:
        db_info = archive.getinfo("state.db")
        assert db_info.compress_type == zipfile.ZIP_STORED
        assert db_info.compress_size == db_info.file_size

    # It is a real D05 backup directory once unpacked: the shared verifier accepts it.
    unpacked = tmp_path / "unpacked"
    unpacked.mkdir()
    with zipfile.ZipFile(bundle) as archive:
        archive.extractall(unpacked)
    verified = backup.verify_backup(unpacked)
    assert verified.kind == "directory"
    assert verified.schema_version == state_db.SCHEMA_VERSION
    assert [item.path for item in verified.files] == [item["path"] for item in manifest["files"]]

    # Same fixed clock twice: the default destination never overwrites; `-2` is picked.
    second = service.export({})
    assert Path(str(second["path"])).name == "20270115T080000Z-2.postelbundle"
    assert bundle.is_file() and Path(str(second["path"])).is_file()


# ---------------------------------------------------------------------------
# AC2 — no vault, no keys, no logs; vault refs are names only
# ---------------------------------------------------------------------------


def test_export_never_carries_the_vault_or_a_secret(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    vault_marker = "VAULT-CIPHERTEXT-MARKER-7f3a"
    master_marker = "MASTER-KEY-MARKER-9c2e"
    server_marker = "SERVER-TOKEN-MARKER-51ab"
    audit_marker = "AUDIT-COMMAND-MARKER-4d10"
    log_marker = "LOG-LINE-MARKER-8e44"
    (root / "vault").mkdir()
    (root / "vault" / "vault.json").write_text(
        json.dumps({"version": 1, "entries": {"github.access_token": vault_marker}}), "utf-8"
    )
    (root / "vault" / "master.key").write_bytes(master_marker.encode())
    (root / "master.key").write_bytes(master_marker.encode())
    (root / "token").write_text("token-file-marker", "utf-8")
    (root / "kernel.lock").write_text('{"pid": 1}', "utf-8")
    (root / "server.json").write_text(json.dumps({"port": 1, "handshake": server_marker}), "utf-8")
    (root / "audit.jsonl").write_text(
        json.dumps({"action": "deny", "command": audit_marker}) + "\n", "utf-8"
    )
    (root / "logs").mkdir()
    (root / "logs" / "kernel.log").write_text(log_marker + "\n", "utf-8")
    (root / "state.db.v10.bak").write_bytes(b"old migration snapshot marker")

    # A token-shaped `token_ref` in the user database: reported as `<invalid reference>` in the
    # manifest (never echoed there), while the database payload itself is copied verbatim (D05 D4).
    token_shape = "ghp_" + "a" * 36
    conn = sqlite3.connect(root / "state.db")
    try:
        conn.execute(
            "UPDATE remote_accounts SET token_ref = ? WHERE account_id = 'acct-1'", (token_shape,)
        )
        conn.commit()
    finally:
        conn.close()

    service = _service(root)
    before = _tree(root)
    result = service.export({})
    assert _tree(root) == before, "export must not modify the state it copies"
    bundle = Path(str(result["path"]))
    raw = bundle.read_bytes()
    for marker in (vault_marker, master_marker, server_marker, audit_marker, log_marker):
        assert marker.encode() not in raw, f"{marker} leaked into the bundle"
    with zipfile.ZipFile(bundle) as archive:
        names = archive.namelist()
        manifest_raw = archive.read("manifest.json")
    for forbidden in ("vault/", "master.key", "token", "kernel.lock", "server.json"):
        assert forbidden not in names
    assert not any(name.startswith("logs/") for name in names)
    assert "audit.jsonl" not in names and "state.db.v10.bak" not in names
    assert token_shape not in manifest_raw.decode("utf-8"), "token-shaped ref must not be echoed"
    manifest = json.loads(manifest_raw)
    assert manifest["vault_refs"] == [backup.INVALID_REFERENCE]
    assert result["vaultRefs"] == [backup.INVALID_REFERENCE]
    assert "vault/" in manifest["omitted"] and "master.key" in manifest["omitted"]

    # A clean entry name is kept, names only (never a value).
    conn = sqlite3.connect(root / "state.db")
    try:
        conn.execute(
            "UPDATE remote_accounts SET token_ref = 'github.access_token' "
            "WHERE account_id = 'acct-1'"
        )
        conn.commit()
    finally:
        conn.close()
    (root / "vault" / "vault.json").write_text(
        json.dumps({"version": 1, "entries": {"github.access_token": vault_marker}}), "utf-8"
    )
    clean = service.export({})
    with zipfile.ZipFile(str(clean["path"])) as archive:
        clean_manifest = json.loads(archive.read("manifest.json"))
    assert clean_manifest["vault_refs"] == ["github.access_token"]
    assert vault_marker not in json.dumps(clean_manifest)


# ---------------------------------------------------------------------------
# AC3 — a consistent snapshot while a writer holds an uncommitted transaction
# ---------------------------------------------------------------------------


def test_export_while_a_writer_holds_an_uncommitted_transaction(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    source = root / "state.db"
    digest_before = hashlib.sha256(source.read_bytes()).hexdigest()
    service = _service(root)

    writer = sqlite3.connect(source, isolation_level=None, timeout=10)
    try:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute(
            "INSERT INTO repos (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
            " VALUES ('uncommitted', '/srv/repos/r2', NULL, 'main', 9.0, NULL)"
        )
        result = service.export({})
    finally:
        writer.execute("ROLLBACK")
        writer.close()

    unpacked = tmp_path / "unpacked"
    with zipfile.ZipFile(str(result["path"])) as archive:
        archive.extract("state.db", unpacked)
    snapshot = unpacked / "state.db"
    with sqlite3.connect(snapshot) as conn:
        rows = [row[0] for row in conn.execute("SELECT repo_id FROM repos ORDER BY repo_id")]
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert rows == ["deadbeefcafe"], "the snapshot saw an uncommitted row"
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest_before, (
        "exporting must not modify the state it copies"
    )


# ---------------------------------------------------------------------------
# AC4 — destination rules: default sibling, never overwrite, never inside
# ---------------------------------------------------------------------------


def test_export_destination_rules(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    service = _service(root)

    existing = tmp_path / "already.postelbundle"
    existing.write_bytes(b"keep me")
    with pytest.raises(frames.FrameError) as caught:
        service.export({"path": str(existing)})
    assert caught.value.code == BUNDLE_CONFLICT
    assert existing.read_bytes() == b"keep me", "an existing file is never overwritten"

    inside = root / "inside.postelbundle"
    with pytest.raises(frames.FrameError) as caught:
        service.export({"path": str(inside)})
    assert caught.value.code == BUNDLE_INVALID
    assert not inside.exists()

    with pytest.raises(frames.FrameError) as caught:
        service.export({"path": "relative.postelbundle"})
    assert caught.value.code == BUNDLE_INVALID

    bad_exports: tuple[dict[str, object], ...] = (
        {"path": 7},
        {"path": ""},
        {"path": "x" * 5000},
    )
    for bad in bad_exports:
        with pytest.raises(frames.FrameError) as caught:
            service.export(bad)
        assert caught.value.code == frames.INVALID_PARAMS, bad

    # An explicit absolute destination outside the state root is accepted.
    explicit = tmp_path / "explicit" / "copy.postelbundle"
    result = service.export({"path": str(explicit)})
    assert Path(str(result["path"])) == explicit and explicit.is_file()

    # A dangling symlink at the destination is a conflict (never followed).
    if hasattr(os, "symlink"):
        link = tmp_path / "dangling.postelbundle"
        try:
            os.symlink(tmp_path / "nowhere.postelbundle", link)
        except OSError:
            pass  # Windows without developer mode: symlink creation is a privilege, not a contract
        else:
            with pytest.raises(frames.FrameError) as caught:
                service.export({"path": str(link)})
            assert caught.value.code == BUNDLE_CONFLICT
            assert not (tmp_path / "nowhere.postelbundle").exists()


def test_export_of_an_empty_state_root_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "empty-home"
    root.mkdir()
    service = _service(root)
    with pytest.raises(frames.FrameError) as caught:
        service.export({})
    assert caught.value.code == BUNDLE_INVALID
    assert not (tmp_path / "empty-home.bundles").exists()

    explicit = tmp_path / "out.postelbundle"
    with pytest.raises(frames.FrameError) as caught:
        service.export({"path": str(explicit)})
    assert caught.value.code == BUNDLE_INVALID
    assert not explicit.exists()


# ---------------------------------------------------------------------------
# AC5 — inspect reports a valid bundle + conflicts as data (kernel state untouched)
# ---------------------------------------------------------------------------


def test_inspect_reports_a_valid_bundle_and_conflicts(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    service = _service(root)
    exported = service.export({})
    bundle = Path(str(exported["path"]))
    before = _tree(root)

    report = service.inspect_import({"path": str(bundle)})
    assert set(report) == EXPECTED_KEYS["bundle.import.inspect"]
    assert report["valid"] is True
    assert report["code"] is None and report["reason"] == ""
    assert report["schemaVersion"] == state_db.SCHEMA_VERSION
    assert report["files"] == exported["files"]
    assert report["vaultRefs"] == exported["vaultRefs"]
    assert report["omitted"] == exported["omitted"]
    assert report["conflicts"] == [
        "github/account.json",
        "state.db",
        "transcripts/thread-1.jsonl",
    ]
    assert report["needsConfirm"] is True
    assert report["kernelRunning"] is False
    assert _tree(root) == before, "inspect is a pure read"
    assert not service.default_imports_root().exists()

    # A live lock makes `kernelRunning` true (still no write, still no claim it can restore now).
    (root / "kernel.lock").write_text(json.dumps({"pid": os.getpid()}), "utf-8")
    live = service.inspect_import({"path": str(bundle)})
    assert live["valid"] is True and live["kernelRunning"] is True
    assert live["needsConfirm"] is True

    # Empty state root → no conflicts → no confirmation needed.
    shutil.rmtree(root)
    root.mkdir()
    fresh = service.inspect_import({"path": str(bundle)})
    assert fresh["valid"] is True
    assert fresh["conflicts"] == []
    assert fresh["needsConfirm"] is False
    assert fresh["kernelRunning"] is False


# ---------------------------------------------------------------------------
# AC5/AC6 — invalid bundles are data on inspect; the code says why
# ---------------------------------------------------------------------------


def test_inspect_reports_invalid_bundles_as_data(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    service = _service(root)
    before = _tree(root)

    missing = tmp_path / "no-such.postelbundle"
    report = _assert_refused_by_inspect(service, missing, BUNDLE_INVALID)
    assert "does not exist" in str(report["reason"])

    not_a_zip = tmp_path / "not-a-zip.postelbundle"
    not_a_zip.write_bytes(b"this is not a zip archive")
    _assert_refused_by_inspect(service, not_a_zip, BUNDLE_INVALID)

    empty_zip = tmp_path / "empty.postelbundle"
    with zipfile.ZipFile(empty_zip, "w"):
        pass
    _assert_refused_by_inspect(service, empty_zip, BUNDLE_INVALID)

    exported = service.export({})
    base = Path(str(exported["path"]))

    bad_json = tmp_path / "bad-json.postelbundle"
    _replace_items(base, bad_json, replace={"manifest.json": b"{not json"})
    _assert_refused_by_inspect(service, bad_json, BUNDLE_INVALID)

    wrong_format = _with_manifest(base, tmp_path / "wrong-format.postelbundle", format="other")
    _assert_refused_by_inspect(service, wrong_format, BUNDLE_INVALID)

    no_manifest = _replace_items(
        base, tmp_path / "no-manifest.postelbundle", drop={"manifest.json"}
    )
    _assert_refused_by_inspect(service, no_manifest, BUNDLE_INVALID)

    # A manifest that lists a payload outside the three shapes is refused before any extraction.
    items = dict(_items(base))
    manifest = json.loads(items["manifest.json"])
    manifest["files"].append({"path": "../outside.txt", "size": 1, "sha256": "0" * 64})
    items["manifest.json"] = json.dumps(manifest).encode()
    _write_items(tmp_path / "escape-manifest.postelbundle", list(items.items()))
    _assert_refused_by_inspect(service, tmp_path / "escape-manifest.postelbundle", BUNDLE_INVALID)

    # Non-absolute path: data on inspect (a malformed parameter is INVALID_PARAMS below).
    relative = service.inspect_import({"path": "relative.postelbundle"})
    assert relative["valid"] is False and relative["code"] == BUNDLE_INVALID

    bad_inspects: tuple[dict[str, object], ...] = (
        {},
        {"path": 7},
        {"path": ""},
        {"path": "x" * 5000},
    )
    for bad in bad_inspects:
        with pytest.raises(frames.FrameError) as caught:
            service.inspect_import(bad)
        assert caught.value.code == frames.INVALID_PARAMS, bad

    assert _tree(root) == before
    assert not service.default_imports_root().exists()


# ---------------------------------------------------------------------------
# AC6 — checksums, missing payloads, corrupt DB, incompatible versions
# ---------------------------------------------------------------------------


def test_checksum_and_integrity_refusals(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    service = _service(root)
    exported = service.export({})
    base = Path(str(exported["path"]))
    before = _tree(root)

    # Same-length tamper: only the manifest's sha256 can catch it.
    original = dict(_items(base))["transcripts/thread-1.jsonl"]
    tampered_bytes = bytes([original[0] ^ 0xFF]) + original[1:]
    assert len(tampered_bytes) == len(original) and tampered_bytes != original
    tampered = _replace_items(
        base,
        tmp_path / "tampered.postelbundle",
        replace={"transcripts/thread-1.jsonl": tampered_bytes},
    )
    report = _assert_refused_by_inspect(service, tampered, BUNDLE_CORRUPT)
    assert "checksum" in str(report["reason"])

    missing_payload = _replace_items(
        base, tmp_path / "missing-payload.postelbundle", drop={"transcripts/thread-1.jsonl"}
    )
    _assert_refused_by_inspect(service, missing_payload, BUNDLE_CORRUPT)

    truncated = _replace_items(
        base,
        tmp_path / "truncated.postelbundle",
        replace={"state.db": dict(_items(base))["state.db"][:100]},
    )
    report = _assert_refused_by_inspect(service, truncated, BUNDLE_CORRUPT)
    assert "bytes" in str(report["reason"])

    # A corrupt database whose manifest checksum *matches* it: the shared integrity_check refuses.
    db_bytes = bytearray(dict(_items(base))["state.db"])
    db_bytes[4096 : 4096 + 2048] = b"\xff" * 2048
    corrupt_db = _replace_payload_and_rehash(
        base, tmp_path / "corrupt-db.postelbundle", "state.db", bytes(db_bytes)
    )
    _assert_refused_by_inspect(service, corrupt_db, BUNDLE_CORRUPT)

    assert _tree(root) == before
    assert not service.default_imports_root().exists()


def test_incompatible_versions_are_refused_and_older_schema_is_accepted(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    service = _service(root)
    base = Path(str(service.export({})["path"]))

    newer_format = _with_manifest(
        base,
        tmp_path / "newer-format.postelbundle",
        format_version=backup.FORMAT_VERSION + 1,
    )
    _assert_refused_by_inspect(service, newer_format, BUNDLE_INCOMPATIBLE)

    # A database whose real user_version is newer than SCHEMA_VERSION (manifest says the same).
    newer_root = tmp_path / "newer-home"
    newer_root.mkdir()
    shutil.copyfile(root / "state.db", newer_root / "state.db")
    conn = sqlite3.connect(newer_root / "state.db")
    try:
        conn.execute(f"PRAGMA user_version = {state_db.SCHEMA_VERSION + 1}")
        conn.commit()
    finally:
        conn.close()
    newer_service = _service(newer_root)
    with pytest.raises(frames.FrameError) as caught:
        newer_service.export({})
    assert caught.value.code == BUNDLE_INCOMPATIBLE
    assert not newer_service.default_bundles_root().exists()

    # Rebuild a bundle from the newer database by hand (manifest version follows the DB) and
    # check the import preflight refuses it as incompatible, not merely corrupt.
    items = dict(_items(base))
    manifest = json.loads(items["manifest.json"])
    new_db = (newer_root / "state.db").read_bytes()
    items["state.db"] = new_db
    manifest["schema_version"] = state_db.SCHEMA_VERSION + 1
    for item in manifest["files"]:
        if item["path"] == "state.db":
            item["size"] = len(new_db)
            item["sha256"] = hashlib.sha256(new_db).hexdigest()
    items["manifest.json"] = json.dumps(manifest).encode()
    hand = _write_items(tmp_path / "newer-schema.postelbundle", list(items.items()))
    _assert_refused_by_inspect(service, hand, BUNDLE_INCOMPATIBLE)

    # An older-schema backup is accepted (restore's rule: the next start migrates and writes .bak).
    old_root = tmp_path / "old-home"
    old_root.mkdir()
    _build_v9_database(old_root / "state.db")
    old_service = _service(old_root)
    old_export = old_service.export({})
    assert old_export["schemaVersion"] == 9
    old_bundle = Path(str(old_export["path"]))
    old_report = old_service.inspect_import({"path": str(old_bundle)})
    assert old_report["valid"] is True and old_report["schemaVersion"] == 9
    staged = old_service.import_bundle({"path": str(old_bundle), "confirm": True})
    target = tmp_path / "restored-home"
    restored, blockers = backup.restore_backup(Path(str(staged["path"])), state_root=target)
    assert blockers == () and restored is not None
    conn = state_db.open_state_db(target / "state.db")
    try:
        assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == state_db.SCHEMA_VERSION
    finally:
        conn.close()
    assert (target / "state.db.v9.bak").is_file()


# ---------------------------------------------------------------------------
# AC7/AC8 — archive attacks and size caps
# ---------------------------------------------------------------------------


def _special_entry(
    path: Path, items: list[tuple[str, bytes]], *, name: str, data: bytes, mode: int
) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry_name, entry_data in items:
            archive.writestr(entry_name, entry_data)
        info = zipfile.ZipInfo(name)
        info.create_system = 3
        info.external_attr = mode << 16
        archive.writestr(info, data)
    return path


def test_archive_attacks_are_refused_before_anything_is_written(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    service = _service(root)
    base = Path(str(service.export({})["path"]))
    before = _tree(root)

    # A name with `..` that would escape the private temp dir if it were ever joined.
    escape_name = f"../u26-escape-{os.getpid()}.txt"
    escape_target = Path(os.path.realpath(Path(os.environ.get("TEMP", tmp_path)) / escape_name))
    # The temp dir is created via tempfile.mkdtemp (system temp). A unique file name means we can
    # check the filesystem root of system temp for it without colliding with anything else.
    escaped = Path(os.environ.get("TEMP", str(tmp_path))) / Path(escape_name).name
    escaped.unlink(missing_ok=True)
    traversal = _write_items(
        tmp_path / "traversal.postelbundle", [*_items(base), (escape_name, b"escaped")]
    )
    _assert_refused_by_inspect(service, traversal, BUNDLE_INVALID)
    assert not escaped.exists(), "a `..` entry must never be written outside the temp dir"
    assert not escape_target.exists() or escape_target == escaped

    absolute = _write_items(
        tmp_path / "absolute.postelbundle", [*_items(base), ("/u26-absolute.txt", b"x")]
    )
    _assert_refused_by_inspect(service, absolute, BUNDLE_INVALID)

    backslash = _write_items(
        tmp_path / "backslash.postelbundle",
        [*_items(base), ("transcripts\\evil.jsonl", b"x")],
    )
    _assert_refused_by_inspect(service, backslash, BUNDLE_INVALID)

    duplicate = _write_items(
        tmp_path / "duplicate.postelbundle",
        [*_items(base), ("transcripts/thread-1.jsonl", b"duplicate")],
    )
    _assert_refused_by_inspect(service, duplicate, BUNDLE_INVALID)

    unknown = _write_items(tmp_path / "unknown.postelbundle", [*_items(base), ("notes.txt", b"x")])
    _assert_refused_by_inspect(service, unknown, BUNDLE_INVALID)

    directory = _write_items(
        tmp_path / "directory.postelbundle", [*_items(base), ("transcripts/", b"")]
    )
    _assert_refused_by_inspect(service, directory, BUNDLE_INVALID)

    symlink = _special_entry(
        tmp_path / "symlink.postelbundle",
        _items(base),
        name="transcripts/link.jsonl",
        data=b"state.db",
        mode=stat.S_IFLNK | 0o777,
    )
    report = _assert_refused_by_inspect(service, symlink, BUNDLE_INVALID)
    assert "symlink" in str(report["reason"])

    # Every attack is also refused by the write frame, still without touching state or staging.
    for attack in (traversal, absolute, backslash, duplicate, unknown, directory, symlink):
        with pytest.raises(frames.FrameError) as caught:
            service.import_bundle({"path": str(attack), "confirm": True})
        assert caught.value.code == BUNDLE_INVALID
        assert not service.default_imports_root().exists()

    assert _tree(root) == before, "the state root is byte-identical after every refused attack"


def test_an_extra_undeclared_entry_is_refused(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    service = _service(root)
    base = Path(str(service.export({})["path"]))
    before = _tree(root)

    # A payload-shaped file that is *not* in the manifest: verify_backup alone would ignore it.
    extra = _write_items(
        tmp_path / "extra.postelbundle",
        [*_items(base), ("transcripts/extra.jsonl", b'{"seq": 1}\n')],
    )
    report = _assert_refused_by_inspect(service, extra, BUNDLE_INVALID)
    assert "does not declare" in str(report["reason"])
    with pytest.raises(frames.FrameError) as caught:
        service.import_bundle({"path": str(extra), "confirm": True})
    assert caught.value.code == BUNDLE_INVALID
    assert _tree(root) == before
    assert not service.default_imports_root().exists()


def test_zip_bomb_and_size_caps_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_state_root(tmp_path)
    service = _service(root)
    base = Path(str(service.export({})["path"]))
    before = _tree(root)

    # A > 8 MiB entry of zeros compressed to a few KiB: ratio far above 50×.
    import postel_studio.api.bundle as bundle_module

    bomb = _write_items(
        tmp_path / "bomb.postelbundle",
        [*_items(base), ("transcripts/bomb.jsonl", b"\x00" * (9 * 1024 * 1024))],
    )
    report = _assert_refused_by_inspect(service, bomb, BUNDLE_INVALID)
    assert "compression" in str(report["reason"])

    # The caps are real constants, checked before extraction: lower them on the module for the
    # test so the same real bundle crosses each one (the policy numbers live in the spec).
    with monkeypatch.context() as patch:
        patch.setattr(bundle_module, "MAX_BUNDLE_ENTRY_BYTES", 1024)
        _assert_refused_by_inspect(service, base, BUNDLE_INVALID)
    with monkeypatch.context() as patch:
        patch.setattr(bundle_module, "MAX_BUNDLE_TOTAL_BYTES", 1024)
        _assert_refused_by_inspect(service, base, BUNDLE_INVALID)
    with monkeypatch.context() as patch:
        patch.setattr(bundle_module, "MAX_BUNDLE_ENTRIES", 2)
        _assert_refused_by_inspect(service, base, BUNDLE_INVALID)
    with monkeypatch.context() as patch:
        patch.setattr(bundle_module, "MAX_BUNDLE_BYTES", 10)
        _assert_refused_by_inspect(service, base, BUNDLE_INVALID)

    assert _tree(root) == before
    assert not service.default_imports_root().exists()


# ---------------------------------------------------------------------------
# AC9/AC10 — conflict confirmation, staging, zero bytes on refusal, collision suffix
# ---------------------------------------------------------------------------


def test_import_requires_confirmation_and_stages_a_restorable_backup(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    service = _service(root)
    exported = service.export({})
    bundle = Path(str(exported["path"]))
    before = _tree(root)

    with pytest.raises(frames.FrameError) as caught:
        service.import_bundle({"path": str(bundle)})
    assert caught.value.code == BUNDLE_CONFLICT
    assert _tree(root) == before
    assert not service.default_imports_root().exists()

    bad_confirms: tuple[object, ...] = (0, 1, "true", [])
    for bad_confirm in bad_confirms:
        with pytest.raises(frames.FrameError) as caught:
            service.import_bundle({"path": str(bundle), "confirm": bad_confirm})
        assert caught.value.code == frames.INVALID_PARAMS, bad_confirm
    # Even a malformed `confirm` must not stage.
    assert not service.default_imports_root().exists()

    staged = service.import_bundle({"path": str(bundle), "confirm": True})
    assert set(staged) == EXPECTED_KEYS["bundle.import"]
    staged_dir = Path(str(staged["path"]))
    assert staged_dir.parent == tmp_path / "home.imports"
    assert staged_dir.name == "20270115T080000Z"
    assert staged["schemaVersion"] == state_db.SCHEMA_VERSION
    assert staged["files"] == exported["files"]
    assert staged["vaultRefs"] == exported["vaultRefs"]
    assert staged["conflicts"] == [
        "github/account.json",
        "state.db",
        "transcripts/thread-1.jsonl",
    ]
    assert staged["kernelRunning"] is False
    assert str(staged_dir) in str(staged["nextCommand"])
    assert str(staged["nextCommand"]).endswith(" --force")

    # The staged directory is a byte-identical D05 backup directory.
    for item in cast("list[dict[str, object]]", exported["files"]):
        assert (staged_dir / str(item["path"])).read_bytes() == dict(_items(bundle))[
            str(item["path"])
        ]
    assert (staged_dir / "manifest.json").read_bytes() == dict(_items(bundle))["manifest.json"]
    verified = backup.verify_backup(staged_dir)
    assert verified.schema_version == state_db.SCHEMA_VERSION
    assert _tree(root) == before, "staging an import must not touch the live state root"
    assert not (root / "state.db.pre-restore-20270115T080000Z").exists()

    # With no local state there is no conflict: no confirmation, no `--force`.
    empty_root = tmp_path / "brand-new"
    empty_root.mkdir()
    fresh_service = _service(empty_root)
    fresh = fresh_service.import_bundle({"path": str(bundle)})
    assert fresh["conflicts"] == []
    assert "--force" not in str(fresh["nextCommand"])
    assert Path(str(fresh["path"])).is_dir()
    assert _tree(empty_root) == {}


def test_a_staged_import_restores_through_the_unchanged_cli_path(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    service = _service(root)
    exported = service.export({})
    bundle = Path(str(exported["path"]))
    staged = service.import_bundle({"path": str(bundle), "confirm": True})
    staged_dir = Path(str(staged["path"]))

    target = tmp_path / "replacement"
    target.mkdir()
    # An existing target state: restore must move it aside (never delete) and keep its bytes.
    (target / "state.db").write_bytes(b"earlier state marker")
    restored, blockers = backup.restore_backup(staged_dir, state_root=target, force=True)
    assert blockers == () and restored is not None
    assert restored.kind == "directory"
    assert restored.payload_count == len(cast("list[dict[str, object]]", exported["files"]))
    assert "state.db" in restored.restored
    assert "transcripts/thread-1.jsonl" in restored.restored
    moved = dict(restored.moved_aside)
    assert "state.db" in moved
    assert moved["state.db"].startswith("state.db.pre-restore-")
    assert (target / moved["state.db"]).read_bytes() == b"earlier state marker"

    with sqlite3.connect(target / "state.db") as conn:
        repos = [row[0] for row in conn.execute("SELECT repo_id FROM repos ORDER BY repo_id")]
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert repos == ["deadbeefcafe"]
    assert (target / "transcripts" / "thread-1.jsonl").read_bytes() == (
        root / "transcripts" / "thread-1.jsonl"
    ).read_bytes()
    assert (target / "github" / "account.json").read_bytes() == (
        root / "github" / "account.json"
    ).read_bytes()


def test_a_refused_import_writes_zero_bytes(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    service = _service(root)
    exported = service.export({})
    base = Path(str(exported["path"]))
    before = _tree(root)

    # Build one bad bundle of each preflight class before touching the root.
    bad_cases: list[tuple[Path, str]] = []
    bad_cases.append((tmp_path / "missing.postelbundle", BUNDLE_INVALID))
    not_zip = tmp_path / "not-zip.postelbundle"
    not_zip.write_bytes(b"nope")
    bad_cases.append((not_zip, BUNDLE_INVALID))
    original = dict(_items(base))["transcripts/thread-1.jsonl"]
    tampered = _replace_items(
        base,
        tmp_path / "tampered.postelbundle",
        replace={"transcripts/thread-1.jsonl": bytes([original[0] ^ 0xFF]) + original[1:]},
    )
    bad_cases.append((tampered, BUNDLE_CORRUPT))
    bad_cases.append(
        (
            _with_manifest(
                base, tmp_path / "newer.postelbundle", format_version=backup.FORMAT_VERSION + 1
            ),
            BUNDLE_INCOMPATIBLE,
        )
    )
    bad_cases.append(
        (
            _replace_items(base, tmp_path / "extra.postelbundle", add=[("notes.txt", b"x")]),
            BUNDLE_INVALID,
        )
    )

    for bad_bundle, code in bad_cases:
        with pytest.raises(frames.FrameError) as caught:
            service.import_bundle({"path": str(bad_bundle), "confirm": True})
        assert caught.value.code == code, bad_bundle
        assert not service.default_imports_root().exists(), bad_bundle
    assert _tree(root) == before

    # Conflict without confirmation is also a zero-byte refusal.
    with pytest.raises(frames.FrameError) as caught:
        service.import_bundle({"path": str(base)})
    assert caught.value.code == BUNDLE_CONFLICT
    assert not service.default_imports_root().exists()
    assert _tree(root) == before

    # `import` re-runs the preflight: after a successful inspect, the file changes on disk.
    assert service.inspect_import({"path": str(base)})["valid"] is True
    rewritten = _write_items(base, _items(tampered))
    assert rewritten == base
    with pytest.raises(frames.FrameError) as caught:
        service.import_bundle({"path": str(base), "confirm": True})
    assert caught.value.code == BUNDLE_CORRUPT
    assert not service.default_imports_root().exists()


def test_staging_collisions_get_a_suffix(tmp_path: Path) -> None:
    root = _make_state_root(tmp_path)
    service = _service(root)
    bundle = Path(str(service.export({})["path"]))

    first = service.import_bundle({"path": str(bundle), "confirm": True})
    second = service.import_bundle({"path": str(bundle), "confirm": True})
    first_dir = Path(str(first["path"]))
    second_dir = Path(str(second["path"]))
    assert first_dir.name == "20270115T080000Z"
    assert second_dir.name == "20270115T080000Z-2"
    assert first_dir.is_dir() and second_dir.is_dir()
    assert (first_dir / "manifest.json").is_file() and (second_dir / "manifest.json").is_file()
    # Earlier staging is never overwritten or removed.
    assert backup.verify_backup(first_dir).schema_version == state_db.SCHEMA_VERSION


# ---------------------------------------------------------------------------
# AC11 — frames registered, documented, new codes mapped
# ---------------------------------------------------------------------------


def test_frames_are_registered_and_documented() -> None:
    import dataclasses

    from tests import protocol_cases

    provider_fields = {field.name for field in dataclasses.fields(gateway.Providers)}
    assert {"bundle_export", "bundle_import_inspect", "bundle_import"} <= provider_fields

    routed = {
        "bundle.export": "bundle_export",
        "bundle.import.inspect": "bundle_import_inspect",
        "bundle.import": "bundle_import",
    }
    for method, provider in routed.items():
        assert f'if method == "{method}":' in Path(gateway.__file__).read_text(encoding="utf-8")
        assert f"return providers.{provider}(params)" in Path(gateway.__file__).read_text(
            encoding="utf-8"
        )

    cases_text = Path(protocol_cases.__file__).read_text(encoding="utf-8")
    for method in routed:
        assert f'"{method}"' in cases_text, method

    contract = Path(__file__).resolve().parents[1] / "docs" / "design" / "07-api-contract.md"
    text = contract.read_text(encoding="utf-8")
    for method in routed:
        assert f"`{method}`" in text, method
    assert "### 4.14.11 U26" in text
    for code in (BUNDLE_INVALID, BUNDLE_CORRUPT, BUNDLE_INCOMPATIBLE, BUNDLE_CONFLICT):
        assert f"| `{code}` |" in text, code
        assert code in errors.ERROR_TEXT, code
        assert errors.ERROR_TEXT[code] != code


# ---------------------------------------------------------------------------
# AC12 — the settings data section is real; every outcome has a sentence
# ---------------------------------------------------------------------------


def _data_section() -> str:
    page = assets.INDEX_HTML
    general = page[page.index('data-stpane="general"') : page.index('data-stpane="model"')]
    start = general.index('<div class="st-sec"><div class="st-sec-h">数据</div>')
    return general[start:]


def test_the_settings_data_section_is_wired_to_the_frames() -> None:
    page = assets.INDEX_HTML
    section = _data_section()

    assert "导出 / 导入" in section
    assert "本地数据打包与恢复，M5 落地。" not in page
    assert "M5" not in section, "the data section has no M5 tag or placeholder copy left"
    assert 'class="st-tag m5"' not in section

    for element_id in (
        "st-data-export",
        "st-data-import",
        "st-data-export-path",
        "st-data-import-path",
        "st-data-note",
    ):
        assert f'id="{element_id}"' in section, element_id
    for element_id in (
        "st-data-export",
        "st-data-import",
        "st-data-export-path",
        "st-data-import-path",
    ):
        tag = re.search(rf'<(?:button|input)\b[^>]*\bid="{element_id}"[^>]*>', page, re.DOTALL)
        assert tag is not None, element_id
        assert 'data-wired="bundle"' in tag.group(0), element_id
        assert "disabled" not in tag.group(0), element_id

    # Real frame calls for all three methods, and no fabricated success.
    assert 'request("bundle.export", params, function (err, data) {' in page
    assert 'request("bundle.import.inspect", { path: path }, function (err, report) {' in page
    assert 'request("bundle.import", { path: path, confirm: confirmed },' in page
    # The data block keeps the settings-module convention (inline status, never a toast) and the
    # status line is its own live region.
    data_js = page[
        page.index("U26（issue #167）· 导出 / 导入") : page.index(
            "</script>", page.index("U26（issue #167）· 导出 / 导入")
        )
    ]
    assert "toast(" not in data_js
    assert 'id="st-data-note"' in section and 'role="status"' in section
    assert "导出数据" in section and "导入数据" in section
    assert "不含" in section and "vault" in section and "密钥" in section


def test_every_ui_outcome_has_a_sentence() -> None:
    page = assets.INDEX_HTML
    for fragment in (
        "已导出：",  # export success: path, count, bytes, sha256 prefix
        "导出失败：",
        "没有生成文件",
        "预检未通过：",
        "没有写入任何文件",
        "本地已有数据：",
        "再点一次「导入数据」确认",
        "已校验并暂存：",
        "停掉内核后运行：",
        "postel-studio restore",
        "连接未就绪：",
        "不含 vault、密钥、日志与锁",
    ):
        assert fragment in page, fragment
    # The note's state machine is the testable contract (`data-state`), plus `data-path` on success.
    for state in ("exported", "conflict", "staged", "refused", "error", "busy"):
        assert f'setDataNote("{state}"' in page, state
    assert "stDataNote.dataset.path = path;" in page
    assert "stDataNote.dataset.path = staged;" in page
