"""U26 · 导出 / 导入：把一个状态根的用户数据打成可校验的包（`.postelbundle`），再预检 / 暂存。

**它复用什么（不是第二套格式）。** 包里的 `manifest.json` 就是 D05 的备份清单
（`postel-state-backup` v1：`files[{path,size,sha256}]`、`schema_version`、`vault_refs`、
`omitted`）。导出调用 `storage.backup.create_backup`（SQLite 备份 API + 同一份清单）；
导入的预检最后落到 `storage.backup.verify_backup`（同一套 manifest / sha256 /
`integrity_check` / schema 判定）。zip 只是**传输容器**，不是第二种清单。

**它刻意不做什么（比做什么更重要）。**

- **不热替换运行中的状态根**（D05 D1）。内核在跑时 `state.db` 有活的 WAL 句柄，`restore_backup`
  也拒绝 `KERNEL_ALREADY_RUNNING`。导入只做「预检 → 写一个真正的 D05 备份目录到状态根旁的
  `.imports/` → 给出既有 CLI 命令」。真正换入仍由 `postel-studio restore <staged> --force`
  在停掉内核后完成；旧状态被搬开、不删除（D05 D7）。
- **不带密钥**：包的条目集来自 `manifest.files`，`vault/`、`master.key`、`token`、`kernel.lock`、
  `server.json`、`logs/`、`audit.jsonl`、`.vN.bak`、`state.db-wal/-shm` 进不来；`vault_refs`
  仍然只有条目名（`<invalid reference>` 的既有守卫不重写）。
- **不信任归档**：zip 条目不交给 `ZipFile.extract`。名字走 `backup.safe_payload_path` 的
  同一张白名单（没有 `..` / 绝对路径 / 反斜杠 / NUL），拒绝符号链接、目录、加密条目、
  重名、清单没声明的额外条目与越界大小；大小从中央目录先卡一次，流式读时再卡一次。
- **预检失败不写盘**（对状态根与 `.imports/` 而言）。预检只在一个私有临时目录里解包，
  任何出口都删掉它；只有全部检查通过才创建暂存目录，`manifest.json` 最后写。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
import time
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Final

from postel_studio.api import frames
from postel_studio.api.protocol_errors import guarded
from postel_studio.domain import protocol
from postel_studio.storage import backup
from postel_studio.storage.backup import BackupError
from postel_studio.storage.paths import DIR_MODE, FILE_MODE, _chmod, atomic_write

#: 包文件的扩展名（默认导出文件名 `<UTC stamp>.postelbundle`；显式路径不强制这个后缀）。
BUNDLE_SUFFIX: Final = ".postelbundle"
#: 状态根的**兄弟**目录：导出包与暂存的导入各自一个（永不放进状态根——D05 D3 的理由）。
BUNDLES_DIR_SUFFIX: Final = ".bundles"
IMPORTS_DIR_SUFFIX: Final = ".imports"

MAX_PATH_CHARS: Final = 4096
#: 入口上限：一个 zip 的中央目录条目数（4096 个 transcript 已经远超真实用量）。
MAX_BUNDLE_ENTRIES: Final = 4096
#: 任何一个条目声明的解压大小上限。
MAX_BUNDLE_ENTRY_BYTES: Final = 256 * 1024 * 1024
#: 所有条目声明的解压大小之和的上限。
MAX_BUNDLE_TOTAL_BYTES: Final = 512 * 1024 * 1024
#: 整个 `.postelbundle` 文件的大小上限。
MAX_BUNDLE_BYTES: Final = 512 * 1024 * 1024
#: `manifest.json` 自己的上限（它是小 JSON；超了就不是这个工具写的）。
MAX_MANIFEST_BYTES: Final = 1024 * 1024
#: 解压炸弹守卫：只在声明大小 ≥ 8 MiB 的条目上查压缩比；导出把 `state.db` 存为
#: `ZIP_STORED`（比值 1），所以本工具自己导出的包永远不会被这条拒绝。
RATIO_GUARD_MIN_BYTES: Final = 8 * 1024 * 1024
MAX_COMPRESSION_RATIO: Final = 50
READ_CHUNK_BYTES: Final = 1024 * 1024
STAMP_FORMAT: Final = "%Y%m%dT%H%M%SZ"

#: 07 §1.3 的四个帧错误码（与常量同名：`tests/test_states.py` 按这个形状扫源码）。
BUNDLE_INVALID: Final = "BUNDLE_INVALID"
BUNDLE_CORRUPT: Final = "BUNDLE_CORRUPT"
BUNDLE_INCOMPATIBLE: Final = "BUNDLE_INCOMPATIBLE"
BUNDLE_CONFLICT: Final = "BUNDLE_CONFLICT"


class BundleError(frames.FrameError):
    """一次拒绝：`code` 是稳定码，`message` 是给日志/报告的一句短话（不携带绝对路径或数据）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message)


# ---------------------------------------------------------------------------
# 文件小工具（与 backup 同一套权限与原子写）
# ---------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(READ_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _stamp(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).strftime(STAMP_FORMAT)


def _mkdir_private(path: Path) -> None:
    """逐层创建并收紧到 `0700`（`mkdir(mode=…)` 受 umask 影响；D05 T38 的同一纪律）。"""
    path.mkdir(parents=True, exist_ok=True)
    _chmod(path, DIR_MODE)


def _pick_destination(base: Path) -> Path:
    """`base`，已存在就 `-2`、`-3`…：**永不覆盖**已有包或已有暂存（D05 D3 的同一规则）。"""
    candidate = base
    suffix = 2
    while candidate.exists() or candidate.is_symlink():
        # 后缀插在扩展名之前：`<stamp>-2.postelbundle`（暂存目录没有扩展名，就是 `<stamp>-2`）。
        candidate = base.with_name(f"{base.stem}-{suffix}{base.suffix}")
        suffix += 1
    return candidate


def _inside(candidate: Path, root: Path) -> bool:
    """`candidate` 解析后是否落在 `root` 里（目标还不存在时按最近的已存在父级判定）。"""
    probe = candidate
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        resolved = probe.resolve()
    except OSError:  # pragma: no cover - 只在极端权限下发生
        return False
    resolved_root = root.resolve()
    return resolved == resolved_root or resolved.is_relative_to(resolved_root)


def _absolute_path(raw: str) -> Path:
    """帧里的路径必须是绝对路径（`~` 先展开）；相对路径是数据错误，不是「相对内核的 cwd」。"""
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise BundleError(BUNDLE_INVALID, "path must be an absolute file path")
    return path


def _files_payload(files: tuple[backup.PayloadFile, ...]) -> list[dict[str, object]]:
    return [{"path": item.path, "size": item.size, "sha256": item.sha256} for item in files]


# ---------------------------------------------------------------------------
# 校验错误码映射：storage.backup 的 CLI 码 → 07 的帧码
# ---------------------------------------------------------------------------


def _map_verify_error(exc: BackupError) -> BundleError:
    """`verify_backup` 的既有拒绝原样保留语义，只换外层的码（不重写它的判定）。"""
    if exc.code == backup.ERR_BACKUP_INCOMPATIBLE:
        return BundleError(BUNDLE_INCOMPATIBLE, exc.message)
    if exc.code == backup.ERR_BACKUP_CORRUPT:
        return BundleError(BUNDLE_CORRUPT, exc.message)
    return BundleError(BUNDLE_INVALID, exc.message)


def _map_export_error(exc: BackupError) -> BundleError:
    """`create_backup` 的失败 → 帧码：schema 太新仍是不兼容；其余「做不出包」是无效请求/内部错。"""
    if exc.code == backup.ERR_BACKUP_INCOMPATIBLE:
        return BundleError(BUNDLE_INCOMPATIBLE, exc.message)
    if exc.code == backup.ERR_BACKUP_CORRUPT:
        return BundleError(BUNDLE_CORRUPT, exc.message)
    if exc.code == backup.ERR_BACKUP_FAILED:
        return BundleError(frames.INTERNAL, exc.message)
    return BundleError(BUNDLE_INVALID, exc.message)


# ---------------------------------------------------------------------------
# 读容器：白名单解包 → 用 D05 的 verify_backup 核对全部事实
# ---------------------------------------------------------------------------


def _extract_bundle(source: Path, target: Path) -> None:
    """把 `source` 的条目按白名单解到 `target`（私有临时目录）。**不调用** ZipFile.extract。

    顺序就是防线：先看条目名/类型/声明大小（中央目录），再流式读并把实际字节数与声明对照。
    任何一条不过都在写暂存目录之前抛；`ZipFile.open` 自己核 CRC（坏 CRC 是 `BUNDLE_CORRUPT`）。
    """
    try:
        archive = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, OSError) as exc:
        raise BundleError(BUNDLE_INVALID, "not a readable .postelbundle archive") from exc
    with archive:
        infos = archive.infolist()
        if not infos:
            raise BundleError(BUNDLE_INVALID, "the bundle archive is empty")
        if len(infos) > MAX_BUNDLE_ENTRIES:
            raise BundleError(
                BUNDLE_INVALID, f"the bundle has more than {MAX_BUNDLE_ENTRIES} entries"
            )
        seen: set[str] = set()
        total = 0
        for info in infos:
            name = info.filename
            if name in seen:
                raise BundleError(BUNDLE_INVALID, f"the bundle lists {name!r} twice")
            seen.add(name)
            if info.is_dir() or name.endswith("/"):
                raise BundleError(
                    BUNDLE_INVALID, f"the bundle contains a directory entry: {name!r}"
                )
            if info.flag_bits & 0x1:
                raise BundleError(BUNDLE_INVALID, f"the bundle entry {name!r} is encrypted")
            mode = (info.external_attr >> 16) & 0xFFFF
            if mode and stat.S_ISLNK(mode):
                raise BundleError(BUNDLE_INVALID, f"the bundle entry {name!r} is a symlink")
            # 很多 zip 工具（含 Python 的 `writestr`）只写权限位、不写文件类型位（mode 0o600）。
            # 只有声明了**非普通文件**的类型位才拒绝；`S_IFMT == 0` 按普通文件处理。
            if mode and stat.S_IFMT(mode) and not stat.S_ISREG(mode):
                raise BundleError(
                    BUNDLE_INVALID, f"the bundle entry {name!r} is not a regular file"
                )
            if name == backup.MANIFEST_NAME:
                if info.file_size > MAX_MANIFEST_BYTES:
                    raise BundleError(BUNDLE_INVALID, "the bundle manifest is too large")
            else:
                try:
                    backup.safe_payload_path(name)
                except BackupError:
                    raise BundleError(
                        BUNDLE_INVALID, f"the bundle contains an unexpected entry: {name!r}"
                    ) from None
            if info.file_size > MAX_BUNDLE_ENTRY_BYTES:
                raise BundleError(
                    BUNDLE_INVALID, f"the bundle entry {name!r} exceeds the per-entry size limit"
                )
            total += info.file_size
            if total > MAX_BUNDLE_TOTAL_BYTES:
                raise BundleError(BUNDLE_INVALID, "the bundle exceeds the uncompressed size limit")
            if (
                info.file_size >= RATIO_GUARD_MIN_BYTES
                and info.compress_size > 0
                and info.file_size > info.compress_size * MAX_COMPRESSION_RATIO
            ):
                raise BundleError(
                    BUNDLE_INVALID,
                    f"the bundle entry {name!r} has an implausible compression ratio",
                )
            destination = target.joinpath(*PurePosixPath(name).parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            try:
                with archive.open(info) as source_file, destination.open("wb") as out_file:
                    while True:
                        chunk = source_file.read(READ_CHUNK_BYTES)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > info.file_size or written > MAX_BUNDLE_ENTRY_BYTES:
                            raise BundleError(
                                BUNDLE_CORRUPT, f"the bundle entry {name!r} is larger than declared"
                            )
                        out_file.write(chunk)
            except zipfile.BadZipFile as exc:
                raise BundleError(
                    BUNDLE_CORRUPT, f"the bundle entry {name!r} failed its CRC"
                ) from exc
            except NotImplementedError as exc:
                raise BundleError(
                    BUNDLE_INVALID, f"the bundle entry {name!r} uses an unsupported compression"
                ) from exc
            if written != info.file_size:
                raise BundleError(
                    BUNDLE_CORRUPT, f"the bundle entry {name!r} is shorter than declared"
                )


def _materialize_bundle(source: Path) -> tuple[backup.Verified, Path]:
    """预检一个包：解到私有临时目录 → `verify_backup` → 条目集恰好等于清单。

    成功时返回 `(Verified, temp_dir)`，**调用方负责删除 `temp_dir`**；失败时这里已经删掉它。
    这一步不接触状态根，也不创建 `.imports/`。
    """
    temp = Path(tempfile.mkdtemp(prefix="postel-bundle-import-"))
    try:
        _extract_bundle(source, temp)
        try:
            verified = backup.verify_backup(temp)
        except BackupError as exc:
            raise _map_verify_error(exc) from None
        expected = {backup.MANIFEST_NAME, *(item.path for item in verified.files)}
        actual = {path.relative_to(temp).as_posix() for path in temp.rglob("*") if path.is_file()}
        if actual != expected:
            extra = sorted(actual - expected)
            raise BundleError(
                BUNDLE_INVALID,
                "the bundle contains entries the manifest does not declare: "
                + ", ".join(extra[:3]),
            )
        return verified, temp
    except BaseException:
        shutil.rmtree(temp, ignore_errors=True)
        raise


def _conflicts(root: Path, verified: backup.Verified) -> tuple[str, ...]:
    """本地已有、会被既有 restore 搬开的文件（D05 D7）：载荷路径 + `state.db` 的 `-wal`/`-shm`。"""
    found: set[str] = set()
    for item in verified.files:
        target = root / item.path
        if target.exists() or target.is_symlink():
            found.add(item.path)
    for suffix in ("-wal", "-shm"):
        sidecar = root / f"{backup.DATABASE_PAYLOAD}{suffix}"
        if sidecar.exists() or sidecar.is_symlink():
            found.add(sidecar.name)
    return tuple(sorted(found))


def _restore_command(staged: Path, *, force: bool) -> str:
    """既有 CLI 的那一条命令；`--force` 只在确有冲突时出现（restore 自己会再判一次）。"""
    command = f'postel-studio restore "{staged}"'
    return command + " --force" if force else command


# ---------------------------------------------------------------------------
# 帧处理
# ---------------------------------------------------------------------------


@guarded
class BundleService:
    """`bundle.export` / `bundle.import.inspect` / `bundle.import` 的 handler（薄，只向下）。"""

    def __init__(
        self,
        state_root: Path,
        *,
        now: Callable[[], float] | None = None,
        timeout: float = backup.BUSY_TIMEOUT_SECONDS,
    ) -> None:
        self._root = Path(state_root).resolve()
        self._now = now if now is not None else time.time
        self._timeout = timeout

    # -- helpers ----------------------------------------------------------
    def default_bundles_root(self) -> Path:
        """默认导出目录：状态根的兄弟 `<state-root>.bundles/`（D05 D3 的同一理由）。"""
        return self._root.with_name(self._root.name + BUNDLES_DIR_SUFFIX)

    def default_imports_root(self) -> Path:
        """暂存导入目录：状态根的兄弟 `<state-root>.imports/`。"""
        return self._root.with_name(self._root.name + IMPORTS_DIR_SUFFIX)

    # -- export -----------------------------------------------------------
    def export(self, params: dict[str, object]) -> dict[str, object]:
        """`bundle.export {path?}`：调用 D05 的 `create_backup`，把那份备份原样装进 zip。"""
        raw_path = protocol.optional_text(params, "path", max_chars=MAX_PATH_CHARS)
        if raw_path is not None:
            destination = _absolute_path(raw_path)
            if _inside(destination, self._root):
                raise BundleError(
                    BUNDLE_INVALID,
                    "refusing to write a bundle inside the state root (restoring replaces it)",
                )
            if destination.exists() or destination.is_symlink():
                raise BundleError(
                    BUNDLE_CONFLICT, "the destination already exists; nothing was overwritten"
                )
        else:
            stamp = _stamp(self._now())
            destination = _pick_destination(self.default_bundles_root() / f"{stamp}{BUNDLE_SUFFIX}")
        temporary_dir = Path(tempfile.mkdtemp(prefix="postel-bundle-export-"))
        temporary_zip: Path | None = None
        try:
            try:
                report = backup.create_backup(
                    self._root,
                    out=temporary_dir / "backup",
                    now=self._now(),
                    timeout=self._timeout,
                )
            except BackupError as exc:
                raise _map_export_error(exc) from None
            # Only after the snapshot exists: a refused export (empty state, newer schema) creates
            # no destination directory either.
            try:
                _mkdir_private(destination.parent)
            except OSError as exc:
                raise BundleError(
                    BUNDLE_INVALID,
                    f"the destination directory cannot be created ({type(exc).__name__})",
                ) from exc
            fd, temp_name = tempfile.mkstemp(
                dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp"
            )
            os.close(fd)
            temporary_zip = Path(temp_name)
            with zipfile.ZipFile(temporary_zip, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                archive.write(report.directory / backup.MANIFEST_NAME, arcname=backup.MANIFEST_NAME)
                for item in report.manifest.files:
                    method = (
                        zipfile.ZIP_STORED
                        if item.path == backup.DATABASE_PAYLOAD
                        else zipfile.ZIP_DEFLATED
                    )
                    archive.write(
                        report.directory / item.path, arcname=item.path, compress_type=method
                    )
            digest = _sha256(temporary_zip)
            size = temporary_zip.stat().st_size
            _chmod(temporary_zip, FILE_MODE)
            if destination.exists() or destination.is_symlink():
                raise BundleError(
                    BUNDLE_CONFLICT,
                    "the destination appeared while exporting; nothing was overwritten",
                )
            temporary_zip.replace(destination)
            temporary_zip = None
        finally:
            if temporary_zip is not None:
                temporary_zip.unlink(missing_ok=True)
            shutil.rmtree(temporary_dir, ignore_errors=True)

        manifest = report.manifest
        return {
            "path": str(destination),
            "bytes": size,
            "sha256": digest,
            "format": backup.FORMAT,
            "formatVersion": manifest.format_version,
            "schemaVersion": manifest.schema_version,
            "appVersion": manifest.app_version,
            "createdAt": manifest.created_at,
            "files": _files_payload(manifest.files),
            "vaultRefs": list(manifest.vault_refs),
            "omitted": list(manifest.omitted),
        }

    # -- import preflight (pure read) -------------------------------------
    def inspect_import(self, params: dict[str, object]) -> dict[str, object]:
        """`bundle.import.inspect {path}`：报告这次导入会怎样；内容问题以数据回答（不抛）。"""
        raw_path = protocol.require_text(params, "path", max_chars=MAX_PATH_CHARS)
        running = backup.kernel_running(self._root)
        try:
            verified, temp = self._preflight(raw_path)
        except BundleError as exc:
            return {
                "valid": False,
                "code": exc.code,
                "reason": exc.message,
                "schemaVersion": None,
                "appVersion": None,
                "createdAt": None,
                "files": [],
                "vaultRefs": [],
                "omitted": [],
                "conflicts": [],
                "kernelRunning": running,
                "needsConfirm": False,
            }
        try:
            manifest = verified.manifest
            conflicts = _conflicts(self._root, verified)
            return {
                "valid": True,
                "code": None,
                "reason": "",
                "schemaVersion": verified.schema_version,
                "appVersion": manifest.app_version if manifest is not None else None,
                "createdAt": manifest.created_at if manifest is not None else None,
                "files": _files_payload(verified.files),
                "vaultRefs": list(verified.vault_refs),
                "omitted": list(manifest.omitted) if manifest is not None else [],
                "conflicts": list(conflicts),
                "kernelRunning": running,
                "needsConfirm": bool(conflicts),
            }
        finally:
            shutil.rmtree(temp, ignore_errors=True)

    # -- import (preflight → stage; never swap live state) ----------------
    def import_bundle(self, params: dict[str, object]) -> dict[str, object]:
        """`bundle.import {path, confirm?}`：完整预检通过后写一份可恢复的暂存备份目录。"""
        raw_path = protocol.require_text(params, "path", max_chars=MAX_PATH_CHARS)
        confirm = protocol.optional_bool(params, "confirm") is True
        verified, temp = self._preflight(raw_path)
        try:
            conflicts = _conflicts(self._root, verified)
            if conflicts and not confirm:
                raise BundleError(
                    BUNDLE_CONFLICT,
                    "the state root already has state; pass confirm:true to stage this import",
                )
            staged = self._stage(verified, temp)
            return {
                "path": str(staged),
                "schemaVersion": verified.schema_version,
                "files": _files_payload(verified.files),
                "vaultRefs": list(verified.vault_refs),
                "conflicts": list(conflicts),
                "kernelRunning": backup.kernel_running(self._root),
                "nextCommand": _restore_command(staged, force=bool(conflicts)),
            }
        finally:
            shutil.rmtree(temp, ignore_errors=True)

    # -- internals --------------------------------------------------------
    def _preflight(self, raw_path: str) -> tuple[backup.Verified, Path]:
        """路径/大小闸门 + `_materialize_bundle`；失败时临时目录已清理、零个持久字节写出。"""
        source = _absolute_path(raw_path)
        if not source.exists() or not source.is_file():
            raise BundleError(BUNDLE_INVALID, "the bundle file does not exist")
        try:
            size = source.stat().st_size
        except OSError as exc:
            raise BundleError(
                BUNDLE_INVALID, f"the bundle cannot be read ({type(exc).__name__})"
            ) from exc
        if size > MAX_BUNDLE_BYTES:
            raise BundleError(BUNDLE_INVALID, "the bundle is larger than the size limit")
        return _materialize_bundle(source)

    def _stage(self, verified: backup.Verified, temp: Path) -> Path:
        """把已校验的备份目录写到 `<state-root>.imports/<stamp>/`；`manifest.json` 最后写。

        写到一半失败就删掉**本次创建的**暂存目录（与 `create_backup` 同一纪律），更早的永不碰。
        """
        imports_root = self.default_imports_root()
        _mkdir_private(imports_root)
        destination = _pick_destination(imports_root / _stamp(self._now()))
        _mkdir_private(destination)
        try:
            for item in verified.files:
                target = destination / item.path
                _mkdir_private(target.parent)
                atomic_write(target, (temp / item.path).read_bytes())
            atomic_write(
                destination / backup.MANIFEST_NAME,
                (temp / backup.MANIFEST_NAME).read_bytes(),
            )
        except BaseException:
            shutil.rmtree(destination, ignore_errors=True)
            raise
        return destination


__all__ = [
    "BUNDLES_DIR_SUFFIX",
    "BUNDLE_CONFLICT",
    "BUNDLE_CORRUPT",
    "BUNDLE_INCOMPATIBLE",
    "BUNDLE_INVALID",
    "BUNDLE_SUFFIX",
    "IMPORTS_DIR_SUFFIX",
    "MAX_BUNDLE_BYTES",
    "MAX_BUNDLE_ENTRIES",
    "MAX_BUNDLE_ENTRY_BYTES",
    "MAX_BUNDLE_TOTAL_BYTES",
    "MAX_COMPRESSION_RATIO",
    "MAX_MANIFEST_BYTES",
    "MAX_PATH_CHARS",
    "BundleError",
    "BundleService",
]
