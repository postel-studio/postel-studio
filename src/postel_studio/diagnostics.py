"""`postel-studio doctor`：一条命令说清「这台机器上哪里出了问题」（S19）。

**只读**（S19 D2）。这一句不是形容词，是下面这份矩阵：

| 路径 | 允许做什么 |
|---|---|
| `state.db` | `file:…?mode=ro` 只读打开 + `PRAGMA user_version`；可写性只查权限位，不写探针 |
| `server.json` / `kernel.lock` / `token` | 只读（坏 JSON 按「没有」处理，复用 `paths` 的读函数） |
| `bots/` | 完全不碰 |
| `worktrees/` | 只枚举**目录名**（不读里面任何文件），用来数孤儿目录（06 U14 的到期兑付） |
| `logs/doctor.log` | 唯一的写入：一行摘要，且仅当状态根已存在 |
| 状态根本身 | **绝不创建**（不存在就连 `logs/` 也不建，日志只去 stderr） |

九项检查的顺序与判据是规格里的 D1（`docs/design/issues/S19-doctor.md`），改判据先改规格。
`fail` 只表示「这台机器上有东西坏了」——内核没跑是 `warn`，否则全新安装第一次跑就报错退出。
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import socket
import sqlite3
import stat
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, TextIO

from postel_studio import __version__
from postel_studio import logging as log_sink
from postel_studio.domain.protocol import Settings, settings_from_mapping
from postel_studio.gitops import repo as gitops
from postel_studio.runner import (
    API_KEY_FALLBACKS,
    ENV_API_KEY,
    ENV_BASE_URL,
    ENV_MODEL,
    ENV_PROVIDER,
    ProviderConfig,
)
from postel_studio.security.redact import redact_url
from postel_studio.security.vault import Vault, VaultError
from postel_studio.storage import db as state_db
from postel_studio.storage import paths

OK: Final = "ok"
WARN: Final = "warn"
FAIL: Final = "fail"
SYMBOL: Final = {OK: "✓", WARN: "⚠", FAIL: "✗"}

# `port` 只连回环（05 §1.1）；0.3 秒足够本机握手，也不再等一个已经死掉的内核。
SOCKET_TIMEOUT_SECONDS: Final = 0.3
# `git --version` 正常在毫秒级；3 秒只可能是「卡住了」（同 `gitops.GIT_TIMEOUT_SECONDS` 的算法）。
GIT_VERSION_TIMEOUT_SECONDS: Final = 3.0
LOG_NAME: Final = "doctor.log"
LOOPBACK_HOSTS: Final = frozenset({"127.0.0.1", "::1", "localhost"})


@dataclass(frozen=True)
class Check:
    """一项检查的结果。`fix` 只在非 `ok` 时有意义（D1：每项给一句修复建议）。"""

    key: str
    title: str
    status: str
    detail: str
    fix: str = ""


def _readable_mode(path: Path) -> str:
    """`0700` 这样的四位八进制；非 POSIX 平台不判权限位（`chmod` 语义不同）。"""
    if os.name != "posix":
        return "（不判权限位）"
    return f"{stat.S_IMODE(path.stat().st_mode):04o}"


def _human_size(size: int) -> str:
    """日志目录的体量：只给到 KiB，再精确也没人用。"""
    return f"{size / 1024:.0f} KiB" if size >= 1024 else f"{size} B"


def _is_busy(exc: sqlite3.Error) -> bool:
    """写事务把读者挡在门外（`database is locked` / `database is busy`）。

    这是「忙」不是「坏」：两条检查都必须把它报成 `warn` 且**不给**删库建议。
    """
    message = str(exc).lower()
    return "locked" in message or "busy" in message


def _read_only(path: Path) -> sqlite3.Connection:
    """以 `mode=ro` 打开状态库。

    **不要换成 `storage.db.RepoStore`**：它构造时走 `open_state_db` → `mkdir` + `migrate`，
    也就是「顺手把库升级到最新 schema」。`doctor` 一旦这么做，"运行前后 `state.db` 不变"
    这条承诺就没了——而且升级动作发生在用户只想看一眼的时候（S19 D2）。
    """
    return sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=1.0)


# ---------------------------------------------------------------------------
# 1. 状态根
# ---------------------------------------------------------------------------


def check_state() -> Check:
    """`POSTEL_HOME` 解析到哪、在不在、是不是只有自己能看（05 §4.1）。"""
    root = paths.state_root()
    if not root.exists():
        return Check(
            "state",
            "状态根",
            WARN,
            f"{root} 还不存在（内核还没跑过）",
            "跑一次 postel-studio serve，它会创建并收紧到 0700",
        )
    if not root.is_dir():
        return Check(
            "state",
            "状态根",
            FAIL,
            f"{root} 存在但不是目录",
            "把这条路挪走，或把 POSTEL_HOME 指到一个目录",
        )
    mode = _readable_mode(root)
    bits = stat.S_IMODE(root.stat().st_mode)
    if os.name == "posix" and bits & 0o077:
        return Check(
            "state",
            "状态根",
            WARN,
            f"{root}（权限 {mode}，组或其他用户可读）",
            f"chmod 700 {root}",
        )
    if os.name == "posix" and (bits & 0o700) != 0o700:
        # 0500 / 0300 这类「没有组外权限、但自己也不够」的根：D1 的 ok 列要求 `0700`，
        # 少一个位内核就建不了 state.db / logs（绑定与派活全失败），必须 warning。
        return Check(
            "state",
            "状态根",
            WARN,
            f"{root}（权限 {mode}，自己缺读/写/进入权限）",
            f"chmod 700 {root}",
        )
    return Check("state", "状态根", OK, f"{root}（权限 {mode}）")


# ---------------------------------------------------------------------------
# 2. 内核 / 3. 端口
# ---------------------------------------------------------------------------


def check_kernel() -> Check:
    """锁里的 pid 还在不在。`server.json` 只用来交叉核对「同一个进程」。"""
    lock = paths.lock_file()
    pid = paths.read_lock_pid(lock)
    info = paths.read_server_info()
    if pid is None:
        if lock.exists():
            return Check(
                "kernel",
                "内核",
                WARN,
                "锁文件读不懂（不是 JSON 或没有 pid）",
                f"删掉 {lock} 再启动内核",
            )
        return Check(
            "kernel", "内核", WARN, "未运行（没有 kernel.lock）", "跑 postel-studio serve 启动它"
        )
    if not paths.pid_alive(pid):
        return Check(
            "kernel",
            "内核",
            WARN,
            f"陈旧锁：pid {pid} 已不存在",
            "不用管：下次 serve 会原子覆盖这个锁",
        )
    if info.get("pid") != pid:
        return Check(
            "kernel",
            "内核",
            WARN,
            f"pid {pid} 存活，但没有与它匹配的 server.json",
            "可能正在启动，也可能上次异常退出；重启内核可复原",
        )
    return Check("kernel", "内核", OK, f"pid {pid} 存活（v{info.get('version', '?')}）")


def _dial(host: str, port: int) -> bool:
    """只连回环、只等 0.3 秒。不解析 DNS、不出网（验收 6）。"""
    try:
        with socket.create_connection((host, port), timeout=SOCKET_TIMEOUT_SECONDS):
            return True
    except OSError:
        return False


def check_port() -> Check:
    """`server.json` 说的端口现在能不能连上——这是「内核真的在听」的唯一证据。"""
    info = paths.read_server_info()
    if not info:
        if paths.server_file().exists():
            return Check(
                "port",
                "端口",
                WARN,
                "server.json 读不懂",
                f"删掉 {paths.server_file()} 后重启内核",
            )
        return Check(
            "port", "端口", WARN, "没有 server.json（内核未运行）", "跑 postel-studio serve 启动它"
        )
    host, port = info.get("host"), info.get("port")
    if not isinstance(host, str) or not isinstance(port, int) or isinstance(port, bool):
        return Check(
            "port",
            "端口",
            WARN,
            "server.json 里的 host / port 不合法",
            f"删掉 {paths.server_file()} 后重启内核",
        )
    if host not in LOOPBACK_HOSTS:
        # 05 §1.1：内核只绑回环。别处的值不可能是我们写的，也不该被拨号。
        return Check(
            "port",
            "端口",
            FAIL,
            f"server.json 里的 host 是 {host}，不是回环地址",
            f"删掉 {paths.server_file()} 后重启内核（内核只绑 127.0.0.1）",
        )
    if _dial(host, port):
        return Check("port", "端口", OK, f"{host}:{port} 可连接")
    return Check(
        "port",
        "端口",
        FAIL,
        f"{host}:{port} 连不上（server.json 还在，说明内核没清场就没了）",
        "重启内核；页面上的「重连」救不回一个已经退出的进程",
    )


# ---------------------------------------------------------------------------
# 4. SQLite
# ---------------------------------------------------------------------------


def check_db() -> Check:
    """只读打开 + 版本核对 + 可写的前置条件。

    「SQLite 可写」在这里拆成两件事回答：文件与目录的 `W_OK`（建 journal / wal 的前提），
    以及版本是否被这个代码认得。真去写一次就等于改了用户数据，与 D2 冲突。
    """
    path = paths.state_db_file()
    if not path.exists():
        return Check(
            "db",
            "数据库",
            WARN,
            f"{path} 还不存在（绑定第一个仓库时创建）",
            "不用管：在页面里绑定一个仓库就会建库",
        )
    try:
        with contextlib.closing(_read_only(path)) as conn:
            row = conn.execute("PRAGMA user_version").fetchone()
    except sqlite3.Error as exc:
        if _is_busy(exc):
            # 内核正在写（迁移 / 派活）时读者会被挡在锁外。这时**不能**给「删掉 state.db」
            # 的建议：库是好的，只是忙。D1 的 fail 只留给「真的打不开」。
            return Check(
                "db",
                "数据库",
                WARN,
                f"state.db 正被占用（{exc.__class__.__name__}），这次没读到版本",
                "不用管：等内核空闲再跑一次；不要删 state.db（数据是好的）",
            )
        return Check(
            "db",
            "数据库",
            FAIL,
            f"打不开 state.db（{exc.__class__.__name__}）",
            f"备份后删掉 {path}（会丢绑定关系与 Bot 状态）再重绑仓库",
        )
    version = row[0] if row else 0
    writable = os.access(path, os.W_OK) and os.access(path.parent, os.W_OK)
    detail = f"{path.name} schema v{version}，{'可写' if writable else '不可写'}"
    if version > state_db.SCHEMA_VERSION:
        return Check(
            "db",
            "数据库",
            FAIL,
            f"schema v{version} 比这个内核认识的 v{state_db.SCHEMA_VERSION} 新",
            "升级 postel-studio：旧代码不会去动一个更新格式的库",
        )
    if not writable:
        return Check(
            "db",
            "数据库",
            FAIL,
            f"{detail}（绑定与派活都会失败）",
            f"chmod 600 {path}；目录也要可写（journal / wal 建在同目录）",
        )
    if version < state_db.SCHEMA_VERSION:
        return Check(
            "db",
            "数据库",
            WARN,
            detail,
            "不用管：下次启动内核会自动迁移到最新版本",
        )
    return Check("db", "数据库", OK, detail)


# ---------------------------------------------------------------------------
# 5. 已绑定的仓库（U13 / U14 的到期兑付）
# ---------------------------------------------------------------------------


def _orphan_worktree_dirs(repo_ids: set[str]) -> list[Path]:
    """`worktrees/` 下不再属于任何仓库的目录（只读目录名，`worktrees/<repo_id>/<bot>`）。"""
    root = paths.worktrees_root()
    if not root.is_dir():
        return []
    try:
        return sorted(p for p in root.iterdir() if p.is_dir() and p.name not in repo_ids)
    except OSError:
        return []


def check_repos() -> Check:
    """绑定关系还对不对得上磁盘。

    这是两条到期未决项的兑付，`doctor` 能做的只是**如实报告**（修它们各自有别的路）：

    - **U13**：绑定的路径是 git **链接工作区**（或子模块）时，`.git` 是文件，左栏的
      「默认分支」显示的是那条工作区自己的分支，不是主仓库的；
    - **U14**：仓库移动后重绑会留下指向旧路径的行（`repo_id` 是路径哈希，`upsert` 认不回来）。

    只读：一次 `SELECT` + 每个 path 一次 `stat` + `worktrees/` 的目录名枚举。
    """
    db_path = paths.state_db_file()
    if not db_path.exists():
        return Check(
            "repos", "仓库", WARN, "还没有状态库：一个仓库都没绑过", "在页面左栏绑定一个仓库"
        )
    try:
        with contextlib.closing(_read_only(db_path)) as conn:
            rows = [
                (str(row[0]), str(row[1]))
                for row in conn.execute("SELECT repo_id, path FROM repos")
            ]
    except sqlite3.Error as exc:
        if _is_busy(exc):
            # 与 `check_db` 同一条纪律：忙不是坏。这里若报 fail，一次「内核正在派活」
            # 就会让 doctor 退出 1，而 D1 的 fail 只留给「真的读不出来」。
            return Check(
                "repos",
                "仓库",
                WARN,
                "state.db 正被内核占用，这次没读到绑定关系",
                "不用管：等内核空闲再跑一次；不要删 state.db",
            )
        return Check(
            "repos",
            "仓库",
            FAIL,
            f"读不出绑定关系（{exc.__class__.__name__}）",
            "先修「数据库」那一项：表都读不出来",
        )
    if not rows:
        return Check("repos", "仓库", WARN, "一个仓库都没绑", "在页面左栏绑定一个仓库")
    missing = [path for _, path in rows if not Path(path).exists()]
    # `.git` 是**文件**的两种可能：git 链接工作区（`git worktree add`）、子模块。两者绑成
    # 独立仓库都会让「默认分支 / 提交」指向它自己那一层，所以同一条提醒（U13）。
    pointers = [path for _, path in rows if (Path(path) / ".git").is_file()]
    orphans = _orphan_worktree_dirs({repo_id for repo_id, _ in rows})

    detail = f"{len(rows)} 个已绑定"
    fixes: list[str] = []
    if missing:
        detail += f"，{len(missing)} 个路径已不存在（{missing[0]}）"
        fixes.append("移动过的仓库重新绑到新路径；旧行删不掉（06 U14），先忽略")
    if pointers:
        detail += f"，{len(pointers)} 个的 .git 是文件（链接工作区或子模块）"
        fixes.append("链接工作区别当独立仓库绑（06 U13）；子模块请绑它所在的主仓库")
    if orphans:
        detail += f"，{len(orphans)} 个孤儿工作区目录"
        fixes.append(f"这些目录不再属于任何仓库，可手动删（09 §5 不自动删）：{orphans[0]}")
    if not fixes:
        return Check("repos", "仓库", OK, detail)
    return Check("repos", "仓库", WARN, detail, "；".join(fixes))


# ---------------------------------------------------------------------------
# 6. git
# ---------------------------------------------------------------------------


def check_git() -> Check:
    """`git --version`：字面数组、无 shell、有超时、清掉 `GIT_DIR` 这类注入（05 §3.3）。"""
    try:
        executable = gitops.git_executable()
    except gitops.GitUnavailableError:
        return Check(
            "git", "git", FAIL, "PATH 上找不到 git", "装上 git：绑定仓库、派活、候选都依赖它"
        )
    try:
        done = subprocess.run(
            [executable, "--version"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=GIT_VERSION_TIMEOUT_SECONDS,
            env=gitops.git_env(),
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return Check(
            "git",
            "git",
            FAIL,
            f"{executable} --version 超时",
            "检查这个 git 是不是被网络盘或安全软件卡住了",
        )
    except OSError as exc:
        return Check(
            "git",
            "git",
            FAIL,
            f"{executable} 起不来（{exc.__class__.__name__}）",
            "确认它是可执行文件",
        )
    if done.returncode != 0:
        return Check(
            "git",
            "git",
            FAIL,
            f"{executable} --version 退出码 {done.returncode}",
            "跑一次 git --version 看它自己的报错",
        )
    return Check("git", "git", OK, f"{executable}（{(done.stdout or '').strip()}）")


# ---------------------------------------------------------------------------
# 7. Agent
# ---------------------------------------------------------------------------


def check_agent() -> Check:
    """原生 runtime 的配置探测（A01 D8）。

    不握手、不联网、不起进程：`doctor` 必须秒回。A01 之前这里查的是 ACP 可执行文件在不在
    `PATH` 上；现在 native runtime 没有外部可执行文件，问题变成「有没有配好 provider 凭据」。
    缺凭据是 WARN（内核照起，只有聊天/派活用不了），不是 FAIL。
    """
    config = ProviderConfig.from_env()
    rows = _read_only_providers()
    settings = _read_only_settings()
    if rows:
        # D08 D6: a vaulted provider is a kernel-level fact even when the env is empty. Prefer the
        # user's default; otherwise the first registered one (the list is ordered by creation).
        ordered = sorted(rows, key=lambda row: 0 if row[0] == settings.default_provider else 1)
        unreadable = 0
        for provider_id, base_url, key_ref in ordered:
            state = _vault_key_state(key_ref)
            if state == "unreadable":
                unreadable += 1
                continue
            if state != "ok":
                continue
            model = settings.default_model if provider_id == settings.default_provider else None
            if model:
                return Check(
                    "agent",
                    "原生 runtime",
                    OK,
                    f"{provider_id}/{model}（{redact_url(base_url)}）凭据已配置（本地 vault）",
                )
            return Check(
                "agent",
                "原生 runtime",
                WARN,
                f"模型提供商 {provider_id} 已登记且密钥可读，但还没有选默认模型",
                "到 设置 → 模型 选一个默认模型（或给每个 Bot 指定模型）",
            )
        if config.available:
            return Check(
                "agent",
                "原生 runtime",
                OK,
                f"{config.provider}/{config.model}（{redact_url(config.base_url)}）凭据已配置（环境变量）",
            )
        state = "unreadable" if unreadable else "missing"
        return Check(
            "agent",
            "原生 runtime",
            WARN,
            f"{len(rows)} 个模型提供商已登记，但密钥读不出来（{state}）",
            "到 设置 → 模型 重新填一次 API 密钥（密钥只存在本地 vault 里）",
        )
    if config.available:
        # C05: the base URL is user-supplied (`POSTEL_BASE_URL`) and a proxy URL can carry a
        # `user:password@` userinfo. This line goes to the terminal **and** into `logs/doctor.log`,
        # so it is one of the egress points the shared URL rule has to cover.
        return Check(
            "agent",
            "原生 runtime",
            OK,
            f"{config.provider}/{config.model}（{redact_url(config.base_url)}）凭据已配置",
        )
    names = "、".join((ENV_API_KEY, *API_KEY_FALLBACKS))
    return Check(
        "agent",
        "原生 runtime",
        WARN,
        f"未配置模型凭据（{names}）",
        f"设置 {names} 之一；再按需覆盖 {ENV_PROVIDER} / {ENV_MODEL} / {ENV_BASE_URL}",
    )


def _read_only_providers() -> list[tuple[str, str, str]]:
    """`providers` rows from a **read-only** connection (D08 D6; never migrates).

    A pre-v11 database has no `providers` table: `doctor` answers with the environment exactly
    as before, instead of upgrading a database the user only asked us to inspect (S19 D2).
    """
    path = paths.state_db_file()
    if not path.exists():
        return []
    try:
        with contextlib.closing(_read_only(path)) as conn:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version < state_db.SCHEMA_VERSION:
                return []
            tables = {
                str(row[0])
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            if "providers" not in tables:
                return []
            return [
                (str(row[0]), str(row[1]), str(row[2]))
                for row in conn.execute(
                    "SELECT provider_id, base_url, api_key_ref FROM providers"
                    " ORDER BY created_at, provider_id"
                )
            ]
    except (sqlite3.Error, OSError):
        # A busy/corrupt database is `check_db`'s finding; the agent check must stay read-only and
        # silent here rather than report a second, confusing failure.
        return []


def _read_only_settings() -> Settings:
    """`settings.json` via the pure fail-soft parser (no write, no store construction)."""
    try:
        raw = json.loads((paths.state_root() / "settings.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raw = {}
    return settings_from_mapping(raw if isinstance(raw, dict) else {})


def _vault_key_state(key_ref: str) -> str:
    """`ok` / `missing` / `unreadable` — never the value (D3). Never creates a vault."""
    vault_file = paths.vault_dir() / "vault.json"
    if not vault_file.exists():
        return "missing"
    try:
        value = Vault(paths.vault_dir()).get(key_ref)
    except (VaultError, OSError):
        return "unreadable"
    return "ok" if value is not None else "missing"


# ---------------------------------------------------------------------------
# 8. 日志目录 / 9. .env 权限
# ---------------------------------------------------------------------------


def _log_files(directory: Path) -> tuple[int, int]:
    """`logs/` 下的文件数与总字节。轮转会在枚举与 `stat` 之间换文件，`OSError` 跳过。"""
    count = total = 0
    for path in directory.iterdir():
        try:
            if path.is_file():
                count += 1
                total += path.stat().st_size
        except OSError:
            continue
    return count, total


def check_logs() -> Check:
    """目录在不在、写不写得动。`0600` 的文件权限由 `logging.open_log` 保证，这里只看目录。"""
    directory = paths.logs_dir()
    if not directory.exists():
        # 两种「不存在」的下一步完全不同（D2：doctor 绝不建状态根）：
        #   状态根在   → 本次运行结束时 `_log_run` 会建出 logs/，可以承诺「这一行写完就有」；
        #   状态根不在 → `_log_run` 直接返回，什么都不会建，别给一个不会发生的承诺。
        if not paths.state_root().is_dir():
            return Check(
                "logs",
                "日志",
                WARN,
                f"{directory} 还不存在（状态根还没建）",
                "跑一次 postel-studio serve：它会建状态根与 logs/（doctor 自己不建）",
            )
        return Check(
            "logs",
            "日志",
            WARN,
            f"{directory} 还不存在（本次运行结束时创建）",
            "不用管：这一行写完它就有了",
        )
    if not directory.is_dir():
        return Check("logs", "日志", FAIL, f"{directory} 不是目录", "把这条路挪走")
    if not os.access(directory, os.W_OK):
        return Check(
            "logs",
            "日志",
            FAIL,
            f"{directory} 不可写（内核会退化到只写 stderr）",
            f"chmod 700 {directory}",
        )
    count, size = _log_files(directory)
    return Check("logs", "日志", OK, f"{directory}（{count} 个文件，{_human_size(size)}）")


def check_env() -> Check:
    """当前工作目录的 `.env` 是否对组 / 其他用户可读（05 §4.2 要求 doctor 必须报警）。"""
    env_file = Path.cwd() / ".env"
    if not env_file.exists():
        return Check("env", ".env 权限", OK, "当前目录没有 .env")
    if os.name != "posix":
        return Check("env", ".env 权限", OK, "Windows 上不判权限位")
    mode = stat.S_IMODE(env_file.stat().st_mode)
    if mode & 0o077:
        return Check(
            "env",
            ".env 权限",
            WARN,
            f".env 权限 {mode:04o}（组或其他用户可读）",
            "chmod 600 .env",
        )
    return Check("env", ".env 权限", OK, f".env 权限 {mode:04o}")


CHECKS: Final[tuple[Callable[[], Check], ...]] = (
    check_state,
    check_kernel,
    check_port,
    check_db,
    check_repos,
    check_git,
    check_agent,
    check_logs,
    check_env,
)


# ---------------------------------------------------------------------------
# 渲染与入口
# ---------------------------------------------------------------------------


def render(checks: Sequence[Check], root: Path) -> str:
    """人读的输出。状态词（ok/warn/fail）逐行印出来，脚本也能 grep。"""
    lines = [f"postel-studio doctor {__version__}", f"状态根：{root}"]
    for check in checks:
        lines.append(f"  {SYMBOL[check.status]} {check.status:<4} · {check.title} — {check.detail}")
        if check.status != OK:
            lines.append(f"          修复：{check.fix}")
    counts = {status: sum(1 for c in checks if c.status == status) for status in (OK, WARN, FAIL)}
    lines.append("")
    lines.append(f"{counts[OK]} 项 ok · {counts[WARN]} 项 warn · {counts[FAIL]} 项 fail")
    if counts[FAIL]:
        lines.append("有 fail 项：先修它们，否则内核起不来或关键功能不可用。")
    return "\n".join(lines)


def _summary(checks: Sequence[Check]) -> str:
    counts = {status: sum(1 for c in checks if c.status == status) for status in (OK, WARN, FAIL)}
    return f"{len(checks)} 项（{counts[OK]} ok / {counts[WARN]} warn / {counts[FAIL]} fail）"


def _log_run(checks: Sequence[Check], root: Path) -> None:
    """D2 允许的唯一写入：一行摘要，且**仅当状态根已存在**。

    直接 `handler.handle(record)` 而不是走 logger：不想为了写一行而改全局 logger 的级别 /
    传播设置（`entry.md` 的纪律：子命令不要引入模块级可变状态）。
    """
    if not root.is_dir():
        return
    try:
        handler = log_sink.open_log(paths.logs_dir() / LOG_NAME)
    except OSError as exc:
        print(f"（日志不可用：{exc.__class__.__name__}，只写终端）", file=sys.stderr)
        return
    record = logging.LogRecord(
        name="postel_studio.doctor",
        level=logging.INFO,
        pathname=__file__,
        lineno=0,
        msg=f"doctor: {_summary(checks)}",
        args=(),
        exc_info=None,
    )
    try:
        handler.handle(record)
    finally:
        handler.close()


def collect() -> list[Check]:
    """跑完全部检查。单项异常不许拖垮整条命令：那是诊断工具，崩了就没得诊断。"""
    results: list[Check] = []
    for check in CHECKS:
        try:
            results.append(check())
        except Exception as exc:
            results.append(
                Check(
                    check.__name__.removeprefix("check_"),
                    check.__name__.removeprefix("check_"),
                    FAIL,
                    f"这项检查自己抛了 {exc.__class__.__name__}",
                    "把这一行贴进 issue：这是 doctor 的 bug",
                )
            )
    return results


def run(*, stream: TextIO | None = None) -> int:
    """打印 + 落一行日志，返回退出码（D3：只看 fail）。"""
    checks = collect()
    root = paths.state_root()
    print(render(checks, root), file=stream if stream is not None else sys.stdout)
    _log_run(checks, root)
    return 1 if any(c.status == FAIL for c in checks) else 0
