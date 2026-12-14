"""状态根的备份、校验与恢复（D05）。

内核的状态是**两类文件、两套一致性规则**（契约见 `docs/design/issues/D05-backup-restore.md`）：

1. `state.db` 是 WAL 模式的 SQLite。运行中的内核在 `-wal` 里还留着已提交的页，直接
   `copyfile` 会丢数据；停下来的库也可能拷到半截。所以数据库快照走 **SQLite 备份 API**
   （`Connection.backup`）：一份一致的快照，含已提交但尚未 checkpoint 的 WAL 内容，且不阻塞写。
2. `<状态根>/transcripts/<thread_id>.jsonl` 是只追加的消息原文（R06 D4）。它先于索引行落盘，
   所以备份必须把两者放进**同一份清单**并各自记 checksum，恢复时才能证明收到的是什么。

三条纪律，本模块一条都不省：

- **不碰密钥**：`vault/`（含 `master.key`）、`token`、`kernel.lock`、`server.json`、`logs/`、
  `audit.jsonl`、`.vN.bak` **不进备份**，且逐项写进 manifest 的 `omitted`（D4）。数据库里只有
  vault 的**条目名**（`remote_accounts.token_ref`），manifest 只记名字；不是合法条目名的值
  写成 `<invalid reference>`，绝不回显——防止一个数据错误把真 token 抄进用户会外发的文件。
- **先验后用**：`restore` 先把 manifest、每个文件的大小与 sha256、SQLite 的 `integrity_check`、
  `user_version` 全部核完，**然后**才动状态根（D6）。备份不能被验证就只是装饰。
- **只搬不删**：恢复时把被替换的 `state.db`（连同它的 `-wal`/`-shm`）与冲突的载荷文件
  rename 到 `<name>.pre-restore-<stamp>`，永不删除（D7；09 §5 的「永不自动删用户文件」
  对备份工具最严格）。

`.vN.bak` 的保留策略是**写下来 + 报告**，不是自动清理：迁移快照是回退一次升级的唯一凭据，
本模块从不删它，只把它列出来（版本、大小、`.tmp` 标为不完整）并给出可删除的条件（D9）。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Final

from postel_studio.security.redact import contains_secret
from postel_studio.storage.db import SCHEMA_VERSION
from postel_studio.storage.paths import DIR_MODE, FILE_MODE, LOCK_FILE, _chmod, atomic_write

#: Manifest 的 `format` 字段：不是这个值的目录一律不是本工具的备份。
FORMAT: Final = "postel-state-backup"
#: Envelope 版本。**只**在格式不兼容时 +1；更新的版本一律拒绝（不做"尽力而为"）。
FORMAT_VERSION: Final = 1
MANIFEST_NAME: Final = "manifest.json"
DATABASE_PAYLOAD: Final = "state.db"
TRANSCRIPTS_PAYLOAD_DIR: Final = "transcripts"
TRANSCRIPTS_DIR: Final = "transcripts"
ACCOUNT_PAYLOAD: Final = "github/account.json"
GITHUB_DIR: Final = "github"
ACCOUNT_FILE: Final = "account.json"
VAULT_DIR: Final = "vault"
VAULT_FILE: Final = "vault.json"
#: 备份目录是状态根的**兄弟**（默认 `<状态根>.backups/<UTC 时间戳>`）：恢复的第一步就是清空
#: 状态根，放进状态根里的备份会被它自己要防的那一步毁掉（D3）。
BACKUP_ROOT_SUFFIX: Final = ".backups"
STAMP_FORMAT: Final = "%Y%m%dT%H%M%SZ"
PRE_RESTORE_MARK: Final = ".pre-restore-"
#: vault 里一个条目名的形状（`security/vault.py:_ENTRY_NAME_RE` 的副本；防漂测试在
#: `tests/test_backup_restore.py::test_vault_reference_shape_matches_the_vault`）。
VAULT_ENTRY_RE: Final = r"^[a-z0-9][a-z0-9._-]{0,63}$"
INVALID_REFERENCE: Final = "<invalid reference>"
#: 备份**不**包含的东西（逐项写进 manifest）：顺序稳定，便于按行 grep。
OMITTED: Final[tuple[str, ...]] = (
    "vault/",
    "master.key",
    "token",
    "kernel.lock",
    "server.json",
    "logs/",
    "audit.jsonl",
    "state.db.vN.bak",
    "state.db-wal",
    "state.db-shm",
)

ERR_BACKUP_EMPTY_STATE: Final = "BACKUP_EMPTY_STATE"
ERR_BACKUP_INSIDE_STATE_ROOT: Final = "BACKUP_INSIDE_STATE_ROOT"
ERR_BACKUP_INVALID: Final = "BACKUP_INVALID"
ERR_BACKUP_CORRUPT: Final = "BACKUP_CORRUPT"
ERR_BACKUP_INCOMPATIBLE: Final = "BACKUP_INCOMPATIBLE"
ERR_BACKUP_FAILED: Final = "BACKUP_FAILED"
ERR_KERNEL_RUNNING: Final = "KERNEL_ALREADY_RUNNING"
ERR_RESTORE_TARGET_EXISTS: Final = "RESTORE_TARGET_EXISTS"
ERR_RESTORE_VERIFY_FAILED: Final = "RESTORE_VERIFY_FAILED"

#: 读打开的等锁时间：内核正在写时也别立刻报错（与 `doctor` 的「忙不是坏」同一条纪律）。
BUSY_TIMEOUT_SECONDS: Final = 5.0


class BackupError(Exception):
    """备份/恢复拒绝或失败。`code` 是稳定错误码（07 §1.3 的非帧码表，文案可变）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class PayloadFile:
    """备份里的一个文件：相对路径 + 大小 + sha256。"""

    path: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class Manifest:
    """`manifest.json` 的解码结果（字段名即契约，见 spec §5）。"""

    format_version: int
    created_at: float
    app_version: str
    schema_version: int
    state_root_name: str
    files: tuple[PayloadFile, ...]
    vault_refs: tuple[str, ...]
    omitted: tuple[str, ...]

    def payload(self) -> dict[str, object]:
        """写回磁盘的 JSON 形状（键序由 `sort_keys` 统一，值原样）。"""
        return {
            "format": FORMAT,
            "format_version": self.format_version,
            "created_at": self.created_at,
            "app_version": self.app_version,
            "schema_version": self.schema_version,
            "state_root_name": self.state_root_name,
            "files": [
                {"path": item.path, "size": item.size, "sha256": item.sha256} for item in self.files
            ],
            "vault_refs": list(self.vault_refs),
            "omitted": list(self.omitted),
        }


@dataclass(frozen=True, slots=True)
class RetainedSnapshot:
    """状态根里的一个迁移快照（`.vN.bak`）或它的残片（`.tmp`）。**本模块从不删它。**"""

    name: str
    size: int
    version: int | None
    incomplete: bool

    @property
    def keep_reason(self) -> str:
        """这句人话就是保留策略：什么时候可以删（spec D9）。"""
        if self.incomplete:
            return "incomplete (.tmp left by a crash); safe to delete now"
        return (
            "keep until the new version has booted once and a verified backup exists "
            "(it is the only way back from an upgrade)"
        )


@dataclass(frozen=True, slots=True)
class BackupReport:
    """一次 `backup` 的结果（CLI 只负责渲染它）。"""

    directory: Path
    manifest: Manifest
    retained: tuple[RetainedSnapshot, ...]


@dataclass(frozen=True, slots=True)
class Verified:
    """一份**已通过校验**的备份。`kind` 区分本工具的备份目录与裸迁移快照。"""

    source: Path
    kind: str  # "directory" | "raw"
    schema_version: int
    files: tuple[PayloadFile, ...]
    vault_refs: tuple[str, ...]
    manifest: Manifest | None


@dataclass(frozen=True, slots=True)
class RestoreReport:
    """一次 `restore` 的结果。`moved_aside` 非空时，用户原来的状态仍在盘上。"""

    source: Path
    state_root: Path
    kind: str
    schema_version: int
    payload_count: int
    restored: tuple[str, ...]
    moved_aside: tuple[tuple[str, str], ...]
    vault_refs: tuple[str, ...]
    missing_vault_refs: tuple[str, ...]


# ---------------------------------------------------------------------------
# 小工具：哈希、时间戳、目录权限、载荷路径
# ---------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    """整文件 sha256（备份载荷都是 MB 级以内，一次读完比流式更好审）。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stamp(now: float | None) -> str:
    """UTC 秒级时间戳；`now` 只给测试钉住时钟用。"""
    moment = time.time() if now is None else now
    return datetime.fromtimestamp(moment, UTC).strftime(STAMP_FORMAT)


def _mkdir_private(path: Path) -> None:
    """逐层创建并收紧到 `0700`：`mkdir(mode=…)` 受 umask 影响，父级会被建松（T38）。"""
    path.mkdir(parents=True, exist_ok=True)
    _chmod(path, DIR_MODE)


def _ensure_parent(path: Path) -> None:
    """给一个载荷文件建好父目录（`0700`）。"""
    _mkdir_private(path.parent)


def _table_names(conn: sqlite3.Connection) -> set[str]:
    """库里现有的表名（`sqlite_master`）。"""
    return {
        str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _user_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _integrity_ok(conn: sqlite3.Connection) -> bool:
    """`PRAGMA integrity_check` 只回一行 `ok`；任何其它结果都算坏。"""
    row = conn.execute("PRAGMA integrity_check").fetchone()
    return bool(row) and str(row[0]) == "ok"


@contextmanager
def _open_quiet(
    path: Path, *, timeout: float = BUSY_TIMEOUT_SECONDS
) -> Iterator[sqlite3.Connection]:
    """打开一个**已存在**的库做只读检查，且**不在它旁边留下任何文件**。

    为什么不 `mode=ro`：WAL 库用 URI 只读模式打开时 SQLite 仍会建 `-wal`/`-shm`（实测），
    于是"只读校验"会在状态根（或备份目录）里凭空多出两个文件——`restore` 的「一个字节都不写」
    承诺和备份目录的 checksum 清单都会被它破坏。`query_only=ON` 是一个**写不进去的会话**：
    普通打开 + 拒绝对数据/结构做任何修改，实测不产生旁路文件。
    """
    if not path.is_file():
        raise BackupError(ERR_BACKUP_INVALID, f"{path} does not exist")
    connection = sqlite3.connect(path, timeout=timeout)
    try:
        connection.execute("PRAGMA query_only=ON")
        yield connection
    finally:
        connection.close()


def _resolve_payload(state_root: Path, relative: str) -> Path:
    """载荷相对路径 → 状态根下的真实路径（只允许本工具产出的三种形状）。"""
    if relative == DATABASE_PAYLOAD:
        return state_root / DATABASE_PAYLOAD
    if relative == ACCOUNT_PAYLOAD:
        return state_root / GITHUB_DIR / ACCOUNT_FILE
    prefix = TRANSCRIPTS_PAYLOAD_DIR + "/"
    if relative.startswith(prefix):
        name = relative[len(prefix) :]
        if name and "/" not in name and name.endswith(".jsonl"):
            return state_root / TRANSCRIPTS_DIR / name
    raise BackupError(ERR_BACKUP_INVALID, f"unexpected payload path: {relative!r}")


# ---------------------------------------------------------------------------
# 快照：读连接只读、写连接 WAL→DELETE、先 `.tmp` 校验再 rename
# ---------------------------------------------------------------------------


def _snapshot_database(source: Path, target: Path, *, timeout: float) -> int:
    """把 `source` 一致地复制成 `target`（自包含、`0600`、已校验），返回快照的 schema 版本。

    - **读连接**用 `PRAGMA query_only=ON` 而不是 `mode=ro`：WAL 库用 `mode=ro` 打开仍会在状态根
      里建 `-wal`/`-shm`；`query_only` 的会话一行都写不了，也不动目录布局（实测：来源
      `state.db` 的 sha256 前后一致）。
    - **写连接**复制完成后切到 `journal_mode=DELETE`：备份必须是**一个文件**，否则把备份拷到
      另一台机器时很容易漏掉 `-wal`，恢复出来的库"少一段"。
    - 先写 `<target>.tmp`、校验完再同目录 rename：读到的永远是完整文件。
    """
    staging = target.with_name(target.name + ".tmp")
    staging.unlink(missing_ok=True)  # 上次崩溃留下的半截文件不可信
    destination: sqlite3.Connection | None = None
    reader: sqlite3.Connection | None = None
    try:
        reader = sqlite3.connect(source, timeout=timeout)
        reader.execute("PRAGMA query_only=ON")
        destination = sqlite3.connect(staging)
        reader.backup(destination)
        # 快照必须自包含：WAL 内容已在文件里，切回 DELETE 免得旁边再出现 `-wal`。
        destination.execute("PRAGMA journal_mode=DELETE")
        if not _integrity_ok(destination):
            raise BackupError(
                ERR_BACKUP_CORRUPT, f"the snapshot of {source.name} failed PRAGMA integrity_check"
            )
        version = _user_version(destination)
    except sqlite3.Error as exc:
        staging.unlink(missing_ok=True)
        raise BackupError(ERR_BACKUP_FAILED, f"cannot snapshot {source.name}: {exc}") from exc
    finally:
        if destination is not None:
            destination.close()
        if reader is not None:
            reader.close()
    for suffix in ("-wal", "-shm"):
        staging.with_name(staging.name + suffix).unlink(missing_ok=True)
    _chmod(staging, FILE_MODE)
    staging.replace(target)  # 同目录 rename：读到的永远是完整文件
    return version


# ---------------------------------------------------------------------------
# 备份
# ---------------------------------------------------------------------------


def default_backup_root(state_root: Path) -> Path:
    """默认备份根：状态根的**兄弟**目录 `<状态根>.backups`（D3）。**不创建**。"""
    return state_root.with_name(state_root.name + BACKUP_ROOT_SUFFIX)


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


def _pick_destination(base: Path) -> Path:
    """`base`，已存在就 `-2`、`-3`…：**永不覆盖**已有备份（D3）。"""
    candidate = base
    suffix = 2
    while candidate.exists():
        candidate = base.with_name(f"{base.name}-{suffix}")
        suffix += 1
    return candidate


def _collect_payloads(state_root: Path) -> list[str]:
    """列出**存在**的载荷相对路径（顺序稳定：db、transcripts 排序、account）。

    只认真实文件：`transcripts/` 下的目录与符号链接一律不复制（备份不是 `tar`，不跟随链接）。
    """
    payload: list[str] = []
    if (state_root / DATABASE_PAYLOAD).is_file():
        payload.append(DATABASE_PAYLOAD)
    transcript_dir = state_root / TRANSCRIPTS_DIR
    if transcript_dir.is_dir():
        for path in sorted(transcript_dir.iterdir()):
            if path.is_file() and not path.is_symlink() and path.suffix == ".jsonl":
                payload.append(f"{TRANSCRIPTS_PAYLOAD_DIR}/{path.name}")
    account = state_root / GITHUB_DIR / ACCOUNT_FILE
    if account.is_file() and not account.is_symlink():
        payload.append(ACCOUNT_PAYLOAD)
    return payload


def _valid_vault_name(name: str) -> bool:
    """条目名形状（与 `security/vault.py:_ENTRY_NAME_RE` 一致；防漂测试在 test_backup_restore）。"""
    return re.fullmatch(VAULT_ENTRY_RE, name) is not None


def _safe_reference(name: str) -> str:
    """能安全写进 manifest 的引用名；其中一个字符都不该是**凭据**。

    两道判据都要：形状（vault 的条目名规则）与内容（`security/redact.contains_secret`）。
    只看形状会放过 `ghp_<36位>`——经典 PAT 的正文恰好满足 `[a-z0-9._-]`。一个把 token 误写进
    `token_ref` 的数据错误，绝不能顺手抄进用户会外发的文件里（D4）。
    """
    if not _valid_vault_name(name) or contains_secret(name):
        return INVALID_REFERENCE
    return name


def vault_references(snapshot: Path) -> tuple[str, ...]:
    """快照里 `remote_accounts.token_ref` 的**条目名**（去重排序；不是条目名的值不回显）。

    v9 及更早的快照没有这张表 → 返回空元组（备份要能覆盖老库，见 spec §6）。
    """
    with _open_quiet(snapshot) as conn:
        if "remote_accounts" not in _table_names(conn):
            return ()
        rows = conn.execute(
            "SELECT DISTINCT token_ref FROM remote_accounts ORDER BY token_ref"
        ).fetchall()
    refs: list[str] = []
    for (raw,) in rows:
        refs.append(_safe_reference(str(raw)))
    return tuple(dict.fromkeys(refs))


def retention_report(state_root: Path) -> tuple[RetainedSnapshot, ...]:
    """状态根里的 `.vN.bak` 与 `.tmp` 残片（按名字排序）。**只读、不删。**"""
    found: list[RetainedSnapshot] = []
    for path in sorted(state_root.glob("state.db.v*.bak*")):
        if not path.is_file():
            continue
        name = path.name
        incomplete = name.endswith(".tmp")
        seed = name.removeprefix("state.db.").removesuffix(".tmp").removesuffix(".bak")
        version = int(seed[1:]) if seed.startswith("v") and seed[1:].isdigit() else None
        found.append(
            RetainedSnapshot(
                name=name, size=path.stat().st_size, version=version, incomplete=incomplete
            )
        )
    return tuple(found)


def create_backup(
    state_root: Path,
    *,
    out: Path | None = None,
    now: float | None = None,
    timeout: float = BUSY_TIMEOUT_SECONDS,
) -> BackupReport:
    """把状态根备份成一个带 checksum 清单的目录，返回报告。**只读状态根。**

    失败时（`BackupError`）不留下半份备份：本次调用**自己创建**的那个目录整个删掉。
    已有目录永不覆盖（默认目标加 `-2`/`-3` 后缀；显式 `--out` 已存在则拒绝），所以
    "删掉"永远不会碰到更早的备份。
    """
    root = state_root.resolve()
    source_db = root / DATABASE_PAYLOAD
    if not source_db.is_file():
        raise BackupError(
            ERR_BACKUP_EMPTY_STATE,
            f"{root} has no {DATABASE_PAYLOAD}; there is nothing to back up "
            "(start the kernel once, or point at the state root that holds the database)",
        )
    with _open_quiet(source_db, timeout=timeout) as probe:
        version = _user_version(probe)
    if version > SCHEMA_VERSION:
        raise BackupError(
            ERR_BACKUP_INCOMPATIBLE,
            f"{DATABASE_PAYLOAD} is schema v{version} but this kernel knows v{SCHEMA_VERSION}; "
            "upgrade postel-studio instead of backing it up with an older build",
        )

    stamp = _stamp(now)
    if out is None:
        destination = _pick_destination(default_backup_root(root) / stamp)
    else:
        if out.exists():
            raise BackupError(
                ERR_BACKUP_INVALID,
                f"{out} already exists; pass a new path (this tool never overwrites a backup)",
            )
        destination = out
    if _inside(destination, root):
        raise BackupError(
            ERR_BACKUP_INSIDE_STATE_ROOT,
            f"refusing to write a backup inside the state root ({root}): restoring replaces it, "
            "which would destroy the backup the restore is meant to come from",
        )

    _mkdir_private(destination)
    try:
        snapshot_version = _snapshot_database(
            source_db, destination / DATABASE_PAYLOAD, timeout=timeout
        )
        if snapshot_version != version:  # pragma: no cover - 只有迁移与备份并发才会发生
            raise BackupError(
                ERR_BACKUP_FAILED,
                f"the schema version changed while copying (v{version} -> v{snapshot_version})",
            )
        snapshot = destination / DATABASE_PAYLOAD
        files: list[PayloadFile] = [
            PayloadFile(DATABASE_PAYLOAD, snapshot.stat().st_size, _sha256(snapshot))
        ]
        for relative in _collect_payloads(root):
            if relative == DATABASE_PAYLOAD:
                continue
            target = destination / relative
            _ensure_parent(target)
            atomic_write(target, _resolve_payload(root, relative).read_bytes())
            files.append(PayloadFile(relative, target.stat().st_size, _sha256(target)))

        manifest = Manifest(
            format_version=FORMAT_VERSION,
            created_at=time.time() if now is None else now,
            app_version=_app_version(),
            schema_version=version,
            state_root_name=root.name,
            files=tuple(files),
            vault_refs=vault_references(snapshot),
            omitted=OMITTED,
        )
        # manifest 最后写：它出现 == 这份备份已经完整（验证以它为准，D6）。
        atomic_write(
            destination / MANIFEST_NAME,
            (
                json.dumps(manifest.payload(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            ).encode("utf-8"),
        )
    except BaseException:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return BackupReport(directory=destination, manifest=manifest, retained=retention_report(root))


def _app_version() -> str:
    """包版本（唯一事实源是 `postel_studio.__version__`；函数内 import 避开包初始化期的环）。"""
    from postel_studio import __version__

    return __version__


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def _safe_relative(item: object) -> str:
    """manifest 里的路径必须是**备份目录内的相对路径**（防穿越 / 防绝对路径 / 防反斜杠）。

    这条是恢复路径上最重要的一行：一个 `../../.ssh/authorized_keys` 或 `/etc/passwd` 的
    manifest 必须在下笔之前就被拒（D6）。
    """
    raw = item.get("path") if isinstance(item, dict) else None
    if not isinstance(raw, str) or not raw:
        raise BackupError(ERR_BACKUP_INVALID, "a manifest entry has no path")
    return safe_payload_path(raw)


def safe_payload_path(raw: str) -> str:
    """校验一条载荷相对路径，返回原样。manifest 与 `.postelbundle` 的归档条目共用这一条规则。

    只接受本工具写得出的三种形状（`state.db` / `github/account.json` /
    `transcripts/<一个名字>.jsonl`）；绝对路径、反斜杠、NUL、`..`/`.` 与任何别的路径都是
    `BACKUP_INVALID`。U26 的 zip 导入在**解压之前**也调它，所以「路径穿越」只有一条判据。
    """
    if raw.startswith("/") or "\\" in raw or "\x00" in raw:
        raise BackupError(ERR_BACKUP_INVALID, f"manifest path must be relative: {raw!r}")
    parts = PurePosixPath(raw).parts
    if not parts or any(part in ("..", ".") for part in parts):
        raise BackupError(ERR_BACKUP_INVALID, f"manifest path escapes the backup: {raw!r}")
    # 只恢复本工具写得出的三种载荷形状：备份不是"往状态根里随便写文件"的通道。
    if raw not in (DATABASE_PAYLOAD, ACCOUNT_PAYLOAD):
        prefix = TRANSCRIPTS_PAYLOAD_DIR + "/"
        name = raw[len(prefix) :] if raw.startswith(prefix) else ""
        if not name or "/" in name or not name.endswith(".jsonl"):
            raise BackupError(ERR_BACKUP_INVALID, f"unexpected payload path in manifest: {raw!r}")
    return raw


def _read_manifest(directory: Path) -> Manifest:
    """读并校验 `manifest.json` 的**信封**（文件本身的内容由 `_verify_files` 核）。"""
    path = directory / MANIFEST_NAME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise BackupError(ERR_BACKUP_INVALID, f"{directory} has no {MANIFEST_NAME}") from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupError(ERR_BACKUP_INVALID, f"{MANIFEST_NAME} is unreadable or corrupt") from exc
    if not isinstance(raw, dict) or raw.get("format") != FORMAT:
        raise BackupError(ERR_BACKUP_INVALID, f"{MANIFEST_NAME} is not a Postel state backup")
    version = raw.get("format_version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise BackupError(ERR_BACKUP_INVALID, f"{MANIFEST_NAME} has no usable format_version")
    if version > FORMAT_VERSION:
        raise BackupError(
            ERR_BACKUP_INCOMPATIBLE,
            f"backup format v{version} is newer than this kernel supports (v{FORMAT_VERSION})",
        )
    schema_version = raw.get("schema_version")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        raise BackupError(ERR_BACKUP_INVALID, f"{MANIFEST_NAME} has no usable schema_version")
    files_raw = raw.get("files")
    if not isinstance(files_raw, list) or not files_raw:
        raise BackupError(ERR_BACKUP_INVALID, f"{MANIFEST_NAME} lists no payload files")
    files: list[PayloadFile] = []
    seen: set[str] = set()
    for item in files_raw:
        relative = _safe_relative(item)
        if relative in seen:
            raise BackupError(ERR_BACKUP_INVALID, f"{MANIFEST_NAME} lists {relative!r} twice")
        seen.add(relative)
        assert isinstance(item, dict)  # `_safe_relative` already rejected anything else
        size = item.get("size")
        digest = item.get("sha256")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise BackupError(ERR_BACKUP_INVALID, f"{relative!r} has no usable size")
        if not isinstance(digest, str) or len(digest) != 64:
            raise BackupError(ERR_BACKUP_INVALID, f"{relative!r} has no usable sha256")
        files.append(PayloadFile(relative, size, digest))
    if DATABASE_PAYLOAD not in seen:
        raise BackupError(ERR_BACKUP_INVALID, f"{MANIFEST_NAME} does not list {DATABASE_PAYLOAD}")
    refs_raw = raw.get("vault_refs", [])
    refs = tuple(str(name) for name in refs_raw) if isinstance(refs_raw, list) else ()
    omitted_raw = raw.get("omitted", [])
    omitted = tuple(str(name) for name in omitted_raw) if isinstance(omitted_raw, list) else ()
    created = raw.get("created_at")
    if not isinstance(created, (int, float)) or isinstance(created, bool):
        created = 0.0
    return Manifest(
        format_version=version,
        created_at=float(created),
        app_version=str(raw.get("app_version", "")),
        schema_version=schema_version,
        state_root_name=str(raw.get("state_root_name", "")),
        files=tuple(files),
        vault_refs=refs,
        omitted=omitted,
    )


def _verify_files(directory: Path, manifest: Manifest) -> None:
    """逐文件核大小与 sha256：任何一处不对都在**写任何东西之前**拒绝（D6）。"""
    for item in manifest.files:
        path = directory / item.path
        if not path.is_file() or path.is_symlink():
            raise BackupError(ERR_BACKUP_CORRUPT, f"payload file is missing: {item.path}")
        if path.stat().st_size != item.size:
            raise BackupError(
                ERR_BACKUP_CORRUPT,
                f"{item.path} is {path.stat().st_size} bytes but the manifest says {item.size}",
            )
        if _sha256(path) != item.sha256:
            raise BackupError(
                ERR_BACKUP_CORRUPT, f"{item.path} does not match the manifest checksum"
            )


def _verify_database(path: Path, expected_version: int) -> None:
    """快照本身：能打开、完整性 `ok`、schema 版本与 manifest 一致且不超过内核。"""
    try:
        with _open_quiet(path) as conn:
            if not _integrity_ok(conn):
                raise BackupError(ERR_BACKUP_CORRUPT, f"{path.name} failed integrity_check")
            version = _user_version(conn)
            tables = _table_names(conn)
    except sqlite3.Error as exc:
        raise BackupError(ERR_BACKUP_CORRUPT, f"{path.name} is not a readable database") from exc
    if version != expected_version:
        raise BackupError(
            ERR_BACKUP_CORRUPT,
            f"{path.name} is schema v{version} but the manifest says v{expected_version}",
        )
    if version > SCHEMA_VERSION:
        raise BackupError(
            ERR_BACKUP_INCOMPATIBLE,
            f"{path.name} is schema v{version} but this kernel knows v{SCHEMA_VERSION}",
        )
    if "repos" not in tables:
        raise BackupError(ERR_BACKUP_INVALID, f"{path.name} is not a Postel Studio database")


def _verify_raw_snapshot(path: Path) -> int:
    """裸 `.vN.bak`：SQLite 头 + 完整性 + 是 Postel 库 + 版本不超内核。返回其 schema 版本。"""
    if path.read_bytes()[:16] != b"SQLite format 3\x00":
        raise BackupError(ERR_BACKUP_INVALID, f"{path.name} is not a SQLite database")
    try:
        with _open_quiet(path) as conn:
            if not _integrity_ok(conn):
                raise BackupError(ERR_BACKUP_CORRUPT, f"{path.name} failed integrity_check")
            version = _user_version(conn)
            tables = _table_names(conn)
    except sqlite3.Error as exc:
        raise BackupError(ERR_BACKUP_INVALID, f"{path.name} is not a readable database") from exc
    if "repos" not in tables:
        raise BackupError(ERR_BACKUP_INVALID, f"{path.name} is not a Postel Studio database")
    if version > SCHEMA_VERSION:
        raise BackupError(
            ERR_BACKUP_INCOMPATIBLE,
            f"{path.name} is schema v{version} but this kernel knows v{SCHEMA_VERSION}",
        )
    return version


def verify_backup(source: Path) -> Verified:
    """校验一份备份目录**或**裸迁移快照，返回可传给 `restore` 的结果。**只读。**"""
    source = source.resolve()
    if source.is_dir():
        manifest = _read_manifest(source)
        _verify_files(source, manifest)
        _verify_database(source / DATABASE_PAYLOAD, manifest.schema_version)
        return Verified(
            source=source,
            kind="directory",
            schema_version=manifest.schema_version,
            files=manifest.files,
            vault_refs=manifest.vault_refs,
            manifest=manifest,
        )
    if not source.exists():
        raise BackupError(ERR_BACKUP_INVALID, f"{source} does not exist")
    if not source.is_file():
        raise BackupError(ERR_BACKUP_INVALID, f"{source} is neither a backup directory nor a file")
    if source.name.endswith(".tmp"):
        raise BackupError(
            ERR_BACKUP_INVALID,
            f"{source.name} is a half-written snapshot (.tmp); it was never a valid backup",
        )
    schema_version = _verify_raw_snapshot(source)
    return Verified(
        source=source,
        kind="raw",
        schema_version=schema_version,
        files=(),
        vault_refs=(),
        manifest=None,
    )


# ---------------------------------------------------------------------------
# 恢复
# ---------------------------------------------------------------------------


def kernel_running(state_root: Path) -> bool:
    """`kernel.lock` 里的 pid 是否还活着（复用 paths 的判定，不自己解析锁）。"""
    from postel_studio.storage import paths

    pid = paths.read_lock_pid(state_root / LOCK_FILE)
    return pid is not None and paths.pid_alive(pid)


def _target_paths(root: Path, verified: Verified) -> list[Path]:
    """恢复会写到的状态根路径（用来判断「已有状态」）。"""
    if verified.kind == "raw":
        return [root / DATABASE_PAYLOAD]
    return [_resolve_payload(root, item.path) for item in verified.files]


def restore_blockers(source: Path, *, state_root: Path) -> tuple[str, ...]:
    """`restore --check` 的人话阻断项（与 `restore` 判据同源，避免两份规则漂移）。"""
    root = state_root.resolve()
    verified = verify_backup(source)
    blockers: list[str] = []
    if kernel_running(root):
        blockers.append(
            f"the kernel is running (live pid in {root / LOCK_FILE}); stop it before restoring"
        )
    existing = [path for path in _target_paths(root, verified) if path.exists()]
    existing.extend(
        path
        for path in (root / f"{DATABASE_PAYLOAD}-wal", root / f"{DATABASE_PAYLOAD}-shm")
        if path.exists()
    )
    if existing:
        names = ", ".join(
            sorted(
                path.name if path.parent == root else f"{path.parent.name}/{path.name}"
                for path in existing
            )
        )
        blockers.append(
            f"the state root already has state ({names}); pass --force to move it aside "
            "(nothing is deleted)"
        )
    return tuple(blockers)


def _move_aside(path: Path, *, stamp: str) -> tuple[str, str] | None:
    """把已存在的文件 rename 成 `<name>.pre-restore-<stamp>`；返回 `(旧名, 新名)`。

    **永不删除**：回退做错了也应该还能回退回来（D7）。
    """
    if not path.exists():
        return None
    candidate = path.with_name(path.name + PRE_RESTORE_MARK + stamp)
    suffix = 2
    while candidate.exists():
        candidate = path.with_name(f"{path.name}{PRE_RESTORE_MARK}{stamp}-{suffix}")
        suffix += 1
    path.replace(candidate)
    return (path.name, candidate.name)


def _write_payload(target: Path, data: bytes) -> None:
    """`0700` 目录 + `0600` 文件 + 同目录原子 rename（复用 paths 的原子写）。"""
    _ensure_parent(target)
    atomic_write(target, data)


def _verify_restored(path: Path, verified: Verified) -> None:
    """恢复后的复核：sha256 与备份一致（目录备份）+ `integrity_check` 仍 `ok` + 版本不变。"""
    try:
        with _open_quiet(path) as conn:
            if not _integrity_ok(conn):
                raise BackupError(
                    ERR_RESTORE_VERIFY_FAILED, f"the restored {path.name} failed integrity_check"
                )
            if _user_version(conn) != verified.schema_version:
                raise BackupError(
                    ERR_RESTORE_VERIFY_FAILED,
                    f"the restored {path.name} is not schema v{verified.schema_version}",
                )
    except sqlite3.Error as exc:
        raise BackupError(
            ERR_RESTORE_VERIFY_FAILED, f"the restored {path.name} is not readable"
        ) from exc
    if verified.kind == "directory":
        expected = next(item for item in verified.files if item.path == DATABASE_PAYLOAD)
        if _sha256(path) != expected.sha256:
            raise BackupError(
                ERR_RESTORE_VERIFY_FAILED,
                f"the restored {path.name} does not match the backup checksum",
            )


def _vault_has(state_root: Path, name: str) -> bool:
    """这个 vault 条目名现在还能在本地解开吗？**只读**（不解密、不建 vault）。"""
    if name == INVALID_REFERENCE:
        return False
    try:
        raw = json.loads((state_root / VAULT_DIR / VAULT_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    entries = raw.get("entries") if isinstance(raw, dict) else None
    return isinstance(entries, dict) and name in entries


def restore_backup(
    source: Path,
    *,
    state_root: Path,
    force: bool = False,
    now: float | None = None,
    check: bool = False,
) -> tuple[RestoreReport | None, tuple[str, ...]]:
    """把 `source`（备份目录或裸 `.vN.bak`）恢复到 `state_root`。

    顺序是契约（spec §4 D6/D7）：

    1. **校验**（`verify_backup`）：不通过就抛，一个字节都不写；
    2. **阻断项**：内核在跑 → `KERNEL_ALREADY_RUNNING`；已有状态且没 `--force` →
       `RESTORE_TARGET_EXISTS`；`check=True` 时返回 `(None, blockers)` 而不是抛；
    3. **搬开**旧状态（`state.db` 连同 `-wal`/`-shm`、冲突的载荷文件）；
    4. **写**新状态（`0700`/`0600`，原子 rename）；
    5. **复核**：恢复后的 `state.db` sha256 与快照一致、`integrity_check` 仍 `ok`。
    """
    root = state_root.resolve()
    verified = verify_backup(source)
    blockers: list[str] = []
    running = kernel_running(root)
    if running:
        blockers.append(
            f"the kernel is running (live pid in {root / LOCK_FILE}); stop it before restoring"
        )
    existing = [path for path in _target_paths(root, verified) if path.exists()]
    existing.extend(
        path
        for path in (root / f"{DATABASE_PAYLOAD}-wal", root / f"{DATABASE_PAYLOAD}-shm")
        if path.exists()
    )
    if existing and not force:
        names = ", ".join(sorted(path.name for path in existing))
        blockers.append(
            f"the state root already has state ({names}); pass --force to move it aside "
            "(nothing is deleted)"
        )
    if blockers:
        if check:
            return None, tuple(blockers)
        raise BackupError(ERR_KERNEL_RUNNING if running else ERR_RESTORE_TARGET_EXISTS, blockers[0])

    stamp = _stamp(now)
    moved: list[tuple[str, str]] = []
    restored: list[str] = []
    # 旧库先搬开：一个旧的 `-wal` 留在新库旁边是静默的数据损坏（D7）。
    for name in (f"{DATABASE_PAYLOAD}-wal", f"{DATABASE_PAYLOAD}-shm", DATABASE_PAYLOAD):
        moved_item = _move_aside(root / name, stamp=stamp)
        if moved_item is not None:
            moved.append(moved_item)
    if verified.kind == "directory":
        for item in verified.files:
            target = _resolve_payload(root, item.path)
            moved_item = _move_aside(target, stamp=stamp)
            if moved_item is not None:
                moved.append(moved_item)
            _write_payload(target, (verified.source / item.path).read_bytes())
            restored.append(item.path)
    else:
        _write_payload(root / DATABASE_PAYLOAD, verified.source.read_bytes())
        restored.append(DATABASE_PAYLOAD)

    # 复核：写完之后再核一次（D6 的最后一条）。不一致时被替换的旧状态仍以 .pre-restore-* 在盘上。
    _verify_restored(root / DATABASE_PAYLOAD, verified)
    missing = tuple(name for name in verified.vault_refs if not _vault_has(root, name))
    return (
        RestoreReport(
            source=verified.source,
            state_root=root,
            kind=verified.kind,
            schema_version=verified.schema_version,
            payload_count=len(verified.files),
            restored=tuple(restored),
            moved_aside=tuple(moved),
            vault_refs=verified.vault_refs,
            missing_vault_refs=missing,
        ),
        (),
    )


# ---------------------------------------------------------------------------
# 渲染（CLI 只负责打印；文案是英文，见 spec D12）
# ---------------------------------------------------------------------------

_RETAIN_RULE: Final = (
    "Snapshots are never deleted by this tool. A .vN.bak is the only way back from an upgrade: "
    "keep the newest one until the new version has booted once and a verified backup exists."
)


def render_backup(report: BackupReport, *, state_root: Path) -> str:
    """`postel-studio backup` 的输出（稳定、可 grep，数字全部来自本次调用）。"""
    manifest = report.manifest
    lines = [
        "postel-studio backup",
        f"state root: {state_root}",
        f"schema: v{manifest.schema_version}",
        f"backup: {report.directory}",
    ]
    for item in manifest.files:
        lines.append(f"  {item.path}  {item.size} B  sha256 {item.sha256[:16]}...")
    refs = ", ".join(manifest.vault_refs) if manifest.vault_refs else "(none)"
    lines.append(f"  vault entries referenced (names only): {refs}")
    lines.append(f"  omitted: {', '.join(manifest.omitted)}")
    lines.append("")
    lines.append(
        "the backup does not contain secrets: copy vault/ and master.key yourself if you need "
        "the stored tokens back"
    )
    lines.append(_RETAIN_RULE)
    if report.retained:
        for snapshot in report.retained:
            version = f"v{snapshot.version}" if snapshot.version is not None else "unknown version"
            flag = " [incomplete]" if snapshot.incomplete else ""
            lines.append(f"  {snapshot.name:<24} {snapshot.size:>10} B  ({version}){flag}")
            lines.append(f"      {snapshot.keep_reason}")
    else:
        lines.append("  (no .vN.bak snapshots in the state root)")
    return "\n".join(lines)


def render_restore(report: RestoreReport) -> str:
    """`postel-studio restore` 的输出（含「旧状态搬到哪里」与「哪些 vault 条目不在了」）。"""
    lines = [
        "postel-studio restore",
        f"state root: {report.state_root}",
        f"source: {report.source}  ({report.kind} backup, schema v{report.schema_version})",
    ]
    if report.kind == "directory":
        lines.append(
            f"verified: {report.payload_count} payload file(s) match the manifest checksums; "
            "database integrity ok"
        )
    else:
        lines.append("verified: database header, integrity_check and schema version")
    for name in report.restored:
        lines.append(f"restored: {name}")
    for old, new in report.moved_aside:
        lines.append(f"moved aside: {old} -> {new} (nothing was deleted)")
    if report.vault_refs:
        missing = (
            ", ".join(report.missing_vault_refs) if report.missing_vault_refs else "(all present)"
        )
        lines.append(f"vault entries referenced: {', '.join(report.vault_refs)}")
        lines.append(f"vault entries missing locally: {missing}")
        lines.append(
            "the vault is not part of a backup: restore vault/ and master.key yourself, "
            "otherwise the connected account needs re-authorising"
        )
    lines.append(
        "next: run `postel-studio doctor`, then `postel-studio serve`"
        " (an older schema is migrated on the next start and writes a new .vN.bak)"
    )
    return "\n".join(lines)


__all__ = [
    "ACCOUNT_PAYLOAD",
    "BACKUP_ROOT_SUFFIX",
    "DATABASE_PAYLOAD",
    "FORMAT",
    "FORMAT_VERSION",
    "INVALID_REFERENCE",
    "MANIFEST_NAME",
    "OMITTED",
    "TRANSCRIPTS_PAYLOAD_DIR",
    "VAULT_ENTRY_RE",
    "BackupError",
    "BackupReport",
    "Manifest",
    "PayloadFile",
    "RestoreReport",
    "RetainedSnapshot",
    "Verified",
    "create_backup",
    "default_backup_root",
    "kernel_running",
    "render_backup",
    "render_restore",
    "restore_backup",
    "restore_blockers",
    "retention_report",
    "safe_payload_path",
    "vault_references",
    "verify_backup",
]
