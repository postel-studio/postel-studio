"""`state.db`：内核持有的本地状态（S3 第一次出现用户数据）。

三件事在这里落地：

1. **位置**：只在状态根下（`~/.postel/state.db`，`POSTEL_HOME` 覆盖），**绝不**写进用户仓库
   （S3 禁止事项）。路径由 `storage/paths.py` 的唯一事实源 `state_root()` 决定，本模块不自己拼。
2. **schema 版本**：`PRAGMA user_version`（06-data-model §7），迁移函数**只增不减**、可重入。
   建表要**到期才建**（建错的表比没有表更难改回来），但一旦建就是契约：v8 = D01 的会话/运行时
   表（doc 18 §3.1），v9 = D02 的仓库/工作区/工作流/提交/评审表（doc 18 §2.1/§2.3/§3.2），
   v10 = D03 的全局身份（`bots` 重建 + 墓碑）与远程/身份表（doc 18 §2.2/§3.3，M4 终版）。
3. **权限**：文件 `0600`、所在目录 `0700`（05-security §4.1 与 paths 的约定一致）。

为什么用标准库 `sqlite3` 而不是 ORM / 迁移框架：S3 的禁止事项明确不许新增依赖
（DoD：「SQLite 用标准库 `sqlite3`，不引入 SQLAlchemy」）。表结构只有一张，手写 DDL 比
引入一套 alembic 式的机器更可审计。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from postel_studio.domain.models import (
    BOT_ROLE_DEFAULT,
    TASK_TERMINAL,
    Bot,
    Candidate,
    Repo,
    Task,
    WorktreeLease,
    bot_name_ok,
    task_transition_ok,
)
from postel_studio.domain.state import (
    ALREADY_EXISTS,
    INVALID_PARAMS,
    BotIdentity,
    StateError,
    new_bot_id,
    require_bot_role,
    require_permission,
    review_decision_error_code,
    review_round_consistency_error_code,
    review_round_transition_ok,
)
from postel_studio.storage.paths import (
    _chmod,
    ensure_memory_space_for_id,
    ensure_state_root,
    remove_memory_space_for_id,
    state_db_file,
)

# 06-data-model §7：user_version 是 schema 版本。
# v1 = S3 的初始 schema（只有 repos）；v2 = S3.5 加的 `origin_hash`（D2）；
# v3 = S6 加的 `bots` 表（D7：只加表、不动 repos）；v4 = S10 加 `tasks` + `worktree_leases`
# （06 §2.3 / §2.5，S7 裁决的"到期一起建"）；v5 = S11 加 `candidates`
# （06 §2.4：`tasks.candidate_id` 列已在 v4 建好，只需补表）；
# v6 = S13 给 `candidates` 加 `reject_reason` 列（拒绝理由落库，D2）。
# v7 = 结 #38 / U17②：删掉 `bots.charter_rev` 这个死列。它是 v3 建表时的派生死快照
# （D5：charter 正文的事实源是 `charter.md`，载荷的 `charterRev` 一直现场按内容算），
# v3–v6 只在创建时写过一次、**没有任何读路径**。留着一个会过期、又没人读的列就是下一个人
# 读到旧值的坑；删掉比"维护它"（S22 的 `charter.set`，本刀不实现）更小更安全。
# 06 §7 的「只增不减」针对的是**丢掉用户数据**；这一列只存派生的创建时快照，没有可丢的数据，
# 所以这是 §7 的一次显式例外，理由记在 06 §7 与 06-pitfalls U17②。
# v8 = D01：会话 / 运行时十二张表（doc 18 §3.1）一次建齐，`tasks` 补 `thread_id`；
# 同时把 v7 库备份成 `state.db.v7.bak` 并写一条迁移报告（`_migrate_to_v8`）。
# v9 = D02：仓库领域（doc 18 §2.1/§2.3/§3.2）——`repos` 补八列远程/评审策略、六张
# worktrees/workstreams/submissions/review 表 + 十个索引，并把历史 `candidates` 复制成
# `submissions`；同时把 v8 库备份成 `state.db.v8.bak`（`_migrate_to_v9`）。
# v10 = D03：身份 / 远程（doc 18 §2.2/§3.3）——`bots` **重建**成全局身份（解绑仓库、
# `origin_repo_id` 仅作遗留提示、`folder_id`、颜色/头像/provider/model、`approval_mode`、
# 大小写不敏感全局唯一名字、`deleted_at` 墓碑），并建 `remote_accounts` /
# `remote_comment_refs` 两张远程/身份表；重建期间在事务外关外键（否则子表被级联删光），
# 提交前用子表行数守卫 + `PRAGMA foreign_key_check` 证明历史一行没丢；同时把 v9 库备份成
# `state.db.v9.bak`（`_migrate_to_v10`）。
# v11 = D08（issue #124）：模型提供商 / 模型（`providers` / `provider_models`）。只**加表**，
# 没有形状变更、没有数据搬运；`providers.api_key_ref` 是 vault 条目名而不是密钥本身
# （与 D03 的 `remote_accounts.token_ref` 同一条纪律），v10 库先备份成 `state.db.v10.bak`。
# v12 = D09（issue #128）：`bots` 加 `role` 列（`manager` / `worker`），与 `permission` **正交**
# （D1）。只加一列，不重建表：`ALTER TABLE … ADD COLUMN … CHECK` 在这里足够，重建会让十二张
# 子表的外键一起停摆却没有数据要搬。v11 库先备份成 `state.db.v11.bak`。
# v13 = V09（issue #127）：workspace/worktree 拆开——`workspaces`（指针）、`workspace_moves`
# （只追加的移动史）、`bot_repo_grants`（每 `(bot, repo)` 的权限上限）；丢掉
# `worktrees_repo_bot`，换成 git 真正强制的两条事实（`(repo_id, branch)` 与 `path` 唯一）；
# `runs` 加 `workspace_worktree_id`（这次运行实际站在哪个检出里）。v12 库先备份成
# `state.db.v12.bak`；三条新表 + 一次 `ALTER` + 三个索引，没有表重建。
# v14 = U21a（issue #145）：轨迹底座——`run_inputs`（一次运行**看到**什么的快照，一 run 一行、
# 只写一次）。只加一张表，`runs` 一个字不改。v13 库先备份成 `state.db.v13.bak`。
# D01 Q2 的裁决：v8 步骤是历史、**不再编辑**；v9 往后追加（D03 = v10，D08 = v11，D09 = v12，
# V09 = v13，U21a = v14）。
SCHEMA_VERSION: Final = 14

# 迁移步骤：历史版本逐字保留为 SQL 字符串；需要「先看状态再决定 / 自己管事务」的版本（v7）
# 是 Python 函数（可重入，理由见 `_drop_bots_charter_rev`）。
type Migration = str | Callable[[sqlite3.Connection], None]


def _drop_bots_charter_rev(conn: sqlite3.Connection) -> None:
    """v7：删掉 `bots.charter_rev`（U17②）。**可重入**：列已不在就什么都不做。

    为什么不用 `ALTER TABLE bots DROP COLUMN`：那要 **SQLite ≥ 3.35**，而本仓库只要求
    Python ≥ 3.12——Linux 的 CPython 链接的是**系统** libsqlite3（Debian 11 = 3.34、
    Ubuntu 20.04 = 3.31），在那类机器上删列会抛错，内核直接起不来。这里改用**表重建**
    （`CREATE` + `INSERT … SELECT` + `DROP TABLE` + `RENAME`），这几条语句在 Python 3.12
    支持的所有 SQLite（≥ 3.15.2）上都成立，没有版本边界。

    表重建有两个必须处理的坑：

    1. **外键**：`DROP TABLE bots` 在 `foreign_keys=ON` 时会先跑隐式 DELETE，
       `tasks.bot_id` 的 `ON DELETE CASCADE` 会把任务行一起删光。所以事务外先
       `PRAGMA foreign_keys=OFF`，重建 + `PRAGMA foreign_key_check` 通过后再恢复原值。
    2. **显式列名**：`INSERT … SELECT *` 会把要删的 `charter_rev` 也带过来（列数对不上）。
       复制必须写全列名，这也是新表与旧表的唯一差异。

    可重入：`PRAGMA table_info` 先看列在不在；不在就返回（SIGKILL 落在「重建已提交」与
    「`user_version` 推进」之间时，下一任连接会带旧版本号重跑这一步）。
    """
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(bots)")}
    if "charter_rev" not in columns:
        return
    foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                """
                CREATE TABLE bots_v7 (
                    bot_id      TEXT PRIMARY KEY,
                    repo_id     TEXT NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
                    name        TEXT NOT NULL,
                    permission  TEXT NOT NULL DEFAULT 'L1',
                    agent_kind  TEXT,
                    created_at  REAL NOT NULL,
                    UNIQUE (repo_id, name)
                )
                """
            )
            conn.execute(
                "INSERT INTO bots_v7"
                " (bot_id, repo_id, name, permission, agent_kind, created_at)"
                " SELECT bot_id, repo_id, name, permission, agent_kind, created_at FROM bots"
            )
            conn.execute("DROP TABLE bots")
            conn.execute("ALTER TABLE bots_v7 RENAME TO bots")
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:  # 重建前后数据必须仍然自洽；不自洽就整体回滚
                raise sqlite3.IntegrityError(f"v7 表重建后外键校验失败：{violations[:3]}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.execute(f"PRAGMA foreign_keys={foreign_keys}")


# ---------------------------------------------------------------------------
# v8（D01）：会话 / 运行时表（docs/design/18-schema-v8.md §3.1 + §4）
# ---------------------------------------------------------------------------
#
# v8 是**函数式**迁移（自管事务），不是 SQL 字符串步骤：见 `_migrate_to_v8` 的 docstring。
# 迁移语义的完整契约（备份、报告、回滚、降级拒绝）在 docs/design/issues/D01-schema-v8.md。

# 对象清单只写一份：可重入判断、外键校验、`PRAGMA foreign_key_check` 都从这几份元组派生，
# 不会出现"清单里有、DDL 里没有"的漂移。
#
# 建表顺序 = 父表在前。`approvals.tool_call_id → tool_calls` 与 `tool_calls.approval_id →
# approvals` 是一对循环外键，必然留一个前向引用；SQLite 建表时**不**校验父表是否存在
# （实测），所以真正的守卫是 `_v8_foreign_keys_resolve`。
_V8_TABLES: Final = (
    "bot_folders",
    "chat_groups",
    "chat_group_members",
    "threads",
    "messages",
    "runs",
    "events",
    "approvals",
    "tool_calls",
    "sessions",
    "usage",
    "audit_log",
)

_V8_INDICES: Final = (
    "threads_kind_last_message",
    "messages_thread_seq",
    "events_thread_seq",
    "events_run",
    "runs_state",
    "runs_active_per_bot",
    "tool_calls_run_call",
)

# 一条语句一项：`conn.executescript` 会先隐式 commit（见 `_migrate_to_v8` 的 docstring），
# 事务内只能逐条 `execute`。
_V8_DDL: Final[tuple[str, ...]] = (
    """
    CREATE TABLE bot_folders (
        bot_folder_id TEXT PRIMARY KEY,
        name          TEXT NOT NULL,
        position      INTEGER NOT NULL DEFAULT 0,
        created_at    REAL NOT NULL
    )
    """,
    """
    CREATE TABLE chat_groups (
        chat_group_id TEXT PRIMARY KEY,
        name          TEXT NOT NULL,
        created_at    REAL NOT NULL,
        updated_at    REAL NOT NULL
    )
    """,
    """
    CREATE TABLE chat_group_members (
        chat_group_id TEXT NOT NULL REFERENCES chat_groups(chat_group_id) ON DELETE CASCADE,
        bot_id        TEXT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
        position      INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (chat_group_id, bot_id)
    )
    """,
    """
    CREATE TABLE threads (
        thread_id       TEXT PRIMARY KEY,
        kind            TEXT NOT NULL CHECK (kind IN ('bot', 'group', 'repo')),
        bot_id          TEXT REFERENCES bots(bot_id),
        group_id        TEXT REFERENCES chat_groups(chat_group_id),
        repo_id         TEXT REFERENCES repos(repo_id),
        title           TEXT,
        created_at      REAL NOT NULL,
        updated_at      REAL NOT NULL,
        last_message_at REAL,
        CHECK ((bot_id IS NOT NULL) + (group_id IS NOT NULL) + (repo_id IS NOT NULL) = 1)
    )
    """,
    """
    CREATE TABLE messages (
        message_id   TEXT PRIMARY KEY,
        thread_id    TEXT NOT NULL REFERENCES threads(thread_id),
        seq          INTEGER NOT NULL,
        role         TEXT NOT NULL,
        author_kind  TEXT NOT NULL CHECK (author_kind IN ('user', 'bot', 'system')),
        bot_id       TEXT REFERENCES bots(bot_id),
        body         TEXT NOT NULL,
        content_json TEXT,
        created_at   REAL NOT NULL
    )
    """,
    """
    CREATE TABLE runs (
        run_id          TEXT PRIMARY KEY,
        thread_id       TEXT NOT NULL REFERENCES threads(thread_id),
        bot_id          TEXT NOT NULL REFERENCES bots(bot_id),
        state           TEXT NOT NULL CHECK (state IN ('queued', 'running', 'waiting_approval',
                                                       'done', 'failed', 'cancelled',
                                                       'interrupted')),
        origin          TEXT NOT NULL,
        provider        TEXT,
        model           TEXT,
        parent_run_id   TEXT REFERENCES runs(run_id),
        checkpoint_json TEXT,
        error_code      TEXT,
        created_at      REAL NOT NULL,
        started_at      REAL,
        finished_at     REAL
    )
    """,
    """
    CREATE TABLE events (
        event_id     TEXT PRIMARY KEY,
        thread_id    TEXT NOT NULL REFERENCES threads(thread_id),
        seq          INTEGER NOT NULL,
        run_id       TEXT REFERENCES runs(run_id),
        type         TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        created_at   REAL NOT NULL
    )
    """,
    """
    CREATE TABLE approvals (
        approval_id  TEXT PRIMARY KEY,
        run_id       TEXT NOT NULL REFERENCES runs(run_id),
        tool_call_id TEXT REFERENCES tool_calls(tool_call_id),
        mode         TEXT,
        decision     TEXT,
        rule_id      TEXT,
        requested_at REAL NOT NULL,
        decided_at   REAL,
        decided_by   TEXT
    )
    """,
    """
    CREATE TABLE tool_calls (
        tool_call_id TEXT PRIMARY KEY,
        run_id       TEXT NOT NULL REFERENCES runs(run_id),
        call_id      TEXT NOT NULL,
        name         TEXT NOT NULL,
        input_json   TEXT NOT NULL,
        result_json  TEXT,
        state        TEXT NOT NULL,
        approval_id  TEXT REFERENCES approvals(approval_id),
        started_at   REAL,
        finished_at  REAL,
        output_bytes INTEGER
    )
    """,
    """
    CREATE TABLE sessions (
        session_id           TEXT PRIMARY KEY,
        thread_id            TEXT NOT NULL REFERENCES threads(thread_id),
        bot_id               TEXT NOT NULL REFERENCES bots(bot_id),
        state                TEXT,
        transcript_path      TEXT,
        last_checkpoint_json TEXT,
        created_at           REAL NOT NULL,
        updated_at           REAL NOT NULL
    )
    """,
    """
    CREATE TABLE usage (
        usage_id          TEXT PRIMARY KEY,
        run_id            TEXT NOT NULL REFERENCES runs(run_id),
        prompt_tokens     INTEGER NOT NULL DEFAULT 0,
        completion_tokens INTEGER NOT NULL DEFAULT 0,
        cached_tokens     INTEGER NOT NULL DEFAULT 0,
        cost_micros       INTEGER NOT NULL DEFAULT 0,
        created_at        REAL NOT NULL
    )
    """,
    """
    CREATE TABLE audit_log (
        audit_id     TEXT PRIMARY KEY,
        actor        TEXT NOT NULL,
        action       TEXT NOT NULL,
        subject      TEXT,
        payload_json TEXT,
        created_at   REAL NOT NULL
    )
    """,
    # 索引清单（doc 18 §4 中属于本切片的部分）。唯一性写成**具名**唯一索引而不是匿名表约束：
    # 测试与后续切片要能按名字引用它。
    "CREATE INDEX threads_kind_last_message ON threads (kind, last_message_at DESC)",
    "CREATE UNIQUE INDEX messages_thread_seq ON messages (thread_id, seq)",
    "CREATE UNIQUE INDEX events_thread_seq ON events (thread_id, seq)",
    "CREATE INDEX events_run ON events (run_id)",
    "CREATE INDEX runs_state ON runs (state)",
    "CREATE UNIQUE INDEX runs_active_per_bot ON runs (bot_id)"
    " WHERE state IN ('queued', 'running', 'waiting_approval')",
    "CREATE UNIQUE INDEX tool_calls_run_call ON tool_calls (run_id, call_id)",
)

_V8_AUDIT_ID: Final = "schema.migrate.v8"
_V8_BACKUP_SUFFIX: Final = ".v7.bak"
# 有数据才值得备份：全新库 / 从没绑过仓库的库没有可丢的行，留一份 `.bak` 只是垃圾文件，
# 还会让"全新安装只有一个 state.db"这件事变得不成立。
_USER_DATA_TABLES: Final = ("repos", "bots", "tasks", "worktree_leases", "candidates")


def _table_names(conn: sqlite3.Connection) -> set[str]:
    """库里现有的表名（`sqlite_master`，不含 `sqlite_*` 内部表）。"""
    return {
        str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _index_names(conn: sqlite3.Connection) -> set[str]:
    """库里现有的索引名（`sqlite_master`）。"""
    return {
        str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
    }


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """一张表的列名。`table` 必须是本模块的常量，别把外部输入拼进来。"""
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def _v8_postcondition_met(conn: sqlite3.Connection) -> bool:
    """v8 步骤的**后置条件**：十二张表 + 七个索引 + `tasks.thread_id` 全在。

    可重入判据用它而不是"撞 already exists 就当成功"：SIGKILL 落在 DDL 提交与
    `user_version` 推进之间时，对象全在、版本号还是 7，下一任连接会重跑本步。
    只认后置条件，才能区分"这一步真的做完了"（返回）与"库里有个残留对象"（让 DDL 报错回滚）。
    """
    if not set(_V8_TABLES) <= _table_names(conn):
        return False
    if not set(_V8_INDICES) <= _index_names(conn):
        return False
    return "thread_id" in _table_columns(conn, "tasks")


def _v8_has_user_data(conn: sqlite3.Connection) -> bool:
    """v7 里有没有**用户数据**（决定要不要留 v7 备份）。

    备份的意义是"迁移把库弄坏时还能回去"。一个从没绑过仓库的库没有可回去的东西；
    全新安装更不需要 `.bak`。
    """
    tables = _table_names(conn)
    for table in _USER_DATA_TABLES:
        if table not in tables:
            continue
        if conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None:
            return True
    return False


def _v8_backup_path(conn: sqlite3.Connection) -> Path | None:
    """v8 备份文件路径（`<state.db>.v7.bak`）；内存库没有可备份的文件，返回 `None`。"""
    row = conn.execute("PRAGMA database_list").fetchone()
    database = str(row[2]) if row is not None else ""
    if not database:
        return None
    source = Path(database)
    return source.with_name(source.name + _V8_BACKUP_SUFFIX)


def _write_v8_backup(conn: sqlite3.Connection) -> dict[str, object] | None:
    """D7：v8 DDL 之前把 v7 库复制成 `<state.db>.v7.bak`，返回写进迁移报告的元数据。

    三条纪律：

    1. **first run wins**：已存在的 `.bak` 永不覆盖。D6 的崩溃窗口会在 DDL 提交之后重跑
       本步；那时覆盖就等于拿一份已迁移的库替掉唯一的 v7 还原点。
    2. **原子**：先写 `.v7.bak.tmp` 再同目录 rename —— 崩溃不会留下一个"看起来能用的"
       半截备份。
    3. **权限 0600**：备份和 `state.db` 一样含用户数据（05 §4.1）。

    走 SQLite 备份 API（`Connection.backup`）而不是 `shutil.copy`：WAL 模式下已提交但还在
    `-wal` 里的内容也在备份内，且不需要停写。
    """
    target = _v8_backup_path(conn)
    if target is None or target.exists() or not _v8_has_user_data(conn):
        return None
    staging = target.with_name(target.name + ".tmp")
    staging.unlink(missing_ok=True)  # 上次崩溃留下的半截文件不可信
    destination = sqlite3.connect(staging)
    try:
        conn.backup(destination)
    finally:
        destination.close()
    _chmod(staging, 0o600)
    staging.replace(target)  # 同目录 rename：读到的永远是完整文件
    return {
        "path": target.name,
        "size": target.stat().st_size,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
    }


def _v8_foreign_keys_resolve(conn: sqlite3.Connection) -> None:
    """D8：v8 表声明的每条外键，其父表必须真实存在；否则 `IntegrityError`。

    为什么不能只靠 `PRAGMA foreign_key_check`：它对**空**子表什么都查不出来——实测父表
    根本不存在时也返回零行。迁移刚建完的新表全是空的，所以"父表忘了建"（例如后续切片
    在 `_V8_DDL` 里加了子表却漏了父表）只能按 `foreign_key_list` 逐条核。
    """
    tables = _table_names(conn)
    missing: list[str] = []
    for table in _V8_TABLES:
        for row in conn.execute(f"PRAGMA foreign_key_list({table})"):
            parent = str(row[2])
            if parent not in tables:
                missing.append(f"{table} -> {parent}")
    if missing:
        raise sqlite3.IntegrityError(f"v8 migration 引用了不存在的表：{sorted(missing)}")


def _migrate_to_v8(conn: sqlite3.Connection) -> None:
    """v8（D01）：一次建齐会话/运行时表（doc 18 §3.1）+ `tasks.thread_id`。

    **可重入**：先看后置条件（`_v8_postcondition_met`），全在就直接返回。

    **原子**：自己 `BEGIN IMMEDIATE` / `COMMIT` / 失败 `ROLLBACK`。为什么不能交给
    `migrate()` 的 `with conn` + `executescript`：Python sqlite3 的 legacy 事务模式**只对
    DML** 自动开事务，DDL 是自动提交的——`CREATE TABLE` 逐条 execute 会一条一条落盘；
    而 `executescript` 更干脆，执行前先隐式 commit。v8 有十二张表七个索引，失败一半就是
    半套 schema，还会被 `migrate()` 的"对象已存在"兜底误读成"这一步做完了"。

    **失败即回滚**：任何一步抛错都 ROLLBACK 再原样抛出，库停在 v7（AC4）。备份在事务外
    先写，所以即使本步失败，D7 的还原点也已经在了。

    **迁移报告**：成功后写一条 `audit_log`（D8）——备份的大小/校验和、建了哪些表。
    """
    if _v8_postcondition_met(conn):
        return
    backup = _write_v8_backup(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in _V8_DDL:
            conn.execute(statement)
        # 历史 dispatch 没有会话可指；不编造一个，留 NULL（D01 spec §5）。
        if "thread_id" not in _table_columns(conn, "tasks"):
            conn.execute(
                "ALTER TABLE tasks ADD COLUMN thread_id TEXT REFERENCES threads(thread_id)"
            )
        _v8_foreign_keys_resolve(conn)
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise sqlite3.IntegrityError(
                f"v8 迁移后外键校验失败：{[tuple(row) for row in violations[:3]]}"
            )
        conn.execute(
            "INSERT INTO audit_log (audit_id, actor, action, subject, payload_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                _V8_AUDIT_ID,
                "migration",
                "schema.migrate",
                "v7->v8",
                json.dumps(
                    {
                        "from_version": 7,
                        "to_version": 8,
                        "tables": list(_V8_TABLES),
                        "backup": backup,
                    },
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------------------
# v9（D02）：仓库 / 工作区 / 工作流 / 提交 / 评审（doc 18 §2.1/§2.3/§3.2）
# ---------------------------------------------------------------------------
#
# 契约在 docs/design/issues/D02-repo-schema.md；迁移机制逐步复刻 v8（函数步骤、自管事务、
# 后置条件可重入、写前备份、外键两道校验、audit_log 迁移报告），理由见 `_migrate_to_v9`。
# v8 步骤是历史，**一个字符都不改**：D01 的反向注入锚点就钉在那段源码上。
#
# 对象清单只写一份：可重入判断、外键校验、`PRAGMA foreign_key_check` 都从这几份元组派生。
_V9_TABLES: Final = (
    "worktrees",
    "workstreams",
    "submissions",
    "review_rounds",
    "review_comments",
    "review_decisions",
)

_V9_INDICES: Final = (
    "worktrees_repo_bot",
    "worktrees_lease_run",
    "worktrees_active_lease_per_bot",
    "workstreams_repo_branch",
    "submissions_repo_state_updated",
    "submissions_active_per_workstream",
    "submissions_legacy_candidate",
    "review_rounds_submission_round",
    "review_comments_round",
    "review_decisions_round",
)

# doc 18 §2.1 的八列。`repos` 只加列、不重建：老行由默认值补齐（remote_kind='local'、
# review_policy='auto'、protected_paths_json='[]'），`updated_at` 保持 NULL（没发生过更新）。
# `review_policy` 的三值来自 doc 19 §4 的模式表；`protected_paths_json` **不**做 json_valid
# CHECK（JSON1 只在 SQLite ≥3.38 内建，本仓库只承诺 ≥3.15 的可移植性）。
_V9_REPOS_COLUMNS: Final = (
    "remote_kind",
    "remote_owner",
    "remote_name",
    "remote_id",
    "default_remote_branch",
    "review_policy",
    "protected_paths_json",
    "updated_at",
)

_V9_REPOS_DDL: Final[tuple[str, ...]] = (
    "ALTER TABLE repos ADD COLUMN remote_kind TEXT NOT NULL DEFAULT 'local'"
    " CHECK (remote_kind IN ('local', 'github'))",
    "ALTER TABLE repos ADD COLUMN remote_owner TEXT",
    "ALTER TABLE repos ADD COLUMN remote_name TEXT",
    "ALTER TABLE repos ADD COLUMN remote_id TEXT",
    "ALTER TABLE repos ADD COLUMN default_remote_branch TEXT",
    "ALTER TABLE repos ADD COLUMN review_policy TEXT NOT NULL DEFAULT 'auto'"
    " CHECK (review_policy IN ('auto', 'assisted', 'manual'))",
    "ALTER TABLE repos ADD COLUMN protected_paths_json TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE repos ADD COLUMN updated_at REAL",
)

# 建表顺序 = 父表在前。`worktrees.lease_run_id` 指向 v8 的 `runs`（v9 开始时已存在）。
# 两条 `CHECK` 是 doc 19 的状态机约束：state 闭集 + "leased 状态必须带着 lease_run_id"
# （a run holds the lease；release 必须清掉它，否则就是非法状态）。
# 键列 NOT NULL：doc 18 声明了 UNIQUE(repo_id, bot_id) / UNIQUE(repo_id, branch)，而 SQLite
# 把 NULL 当互不相等——可空的键列会让这条唯一性名存实亡。
_V9_TABLE_DDL: Final[tuple[str, ...]] = (
    """
    CREATE TABLE worktrees (
        worktree_id  TEXT PRIMARY KEY,
        repo_id      TEXT NOT NULL REFERENCES repos(repo_id),
        bot_id       TEXT NOT NULL REFERENCES bots(bot_id),
        path         TEXT NOT NULL,
        branch       TEXT,
        base_sha     TEXT,
        state        TEXT NOT NULL CHECK (state IN (
                         'absent', 'ready', 'dirty', 'leased', 'released')),
        lease_run_id TEXT REFERENCES runs(run_id),
        created_at   REAL NOT NULL,
        updated_at   REAL NOT NULL,
        CHECK ((state = 'leased') = (lease_run_id IS NOT NULL))
    )
    """,
    """
    CREATE TABLE workstreams (
        workstream_id TEXT PRIMARY KEY,
        repo_id       TEXT NOT NULL REFERENCES repos(repo_id),
        bot_id        TEXT NOT NULL REFERENCES bots(bot_id),
        branch        TEXT NOT NULL,
        base_sha      TEXT NOT NULL,
        state         TEXT NOT NULL CHECK (state IN ('active', 'abandoned', 'merged')),
        created_at    REAL NOT NULL,
        updated_at    REAL NOT NULL
    )
    """,
    """
    CREATE TABLE submissions (
        submission_id       TEXT PRIMARY KEY,
        repo_id             TEXT REFERENCES repos(repo_id),
        workstream_id       TEXT REFERENCES workstreams(workstream_id),
        bot_id              TEXT REFERENCES bots(bot_id),
        head_sha            TEXT NOT NULL,
        base_sha            TEXT NOT NULL,
        title               TEXT NOT NULL,
        body                TEXT,
        state               TEXT NOT NULL CHECK (state IN (
                                'open', 'in_review', 'changes_requested', 'accepted',
                                'merged', 'rejected', 'abandoned')),
        legacy_candidate_id TEXT,
        created_at          REAL NOT NULL,
        updated_at          REAL NOT NULL
    )
    """,
    """
    CREATE TABLE review_rounds (
        round_id        TEXT PRIMARY KEY,
        submission_id   TEXT NOT NULL REFERENCES submissions(submission_id),
        round_no        INTEGER NOT NULL CHECK (round_no >= 1),
        state           TEXT NOT NULL,
        reviewer_bot_id TEXT REFERENCES bots(bot_id),
        started_at      REAL,
        finished_at     REAL,
        decision        TEXT,
        UNIQUE (submission_id, round_no)
    )
    """,
    """
    CREATE TABLE review_comments (
        comment_id  TEXT PRIMARY KEY,
        round_id    TEXT NOT NULL REFERENCES review_rounds(round_id),
        path        TEXT,
        line        INTEGER,
        body        TEXT NOT NULL,
        author_kind TEXT NOT NULL,
        bot_id      TEXT REFERENCES bots(bot_id),
        severity    TEXT,
        created_at  REAL NOT NULL
    )
    """,
    """
    CREATE TABLE review_decisions (
        decision_id TEXT PRIMARY KEY,
        round_id    TEXT NOT NULL REFERENCES review_rounds(round_id),
        decision    TEXT NOT NULL,
        body        TEXT,
        decided_by  TEXT NOT NULL,
        created_at  REAL NOT NULL
    )
    """,
)

# doc 18 §4 的"最小索引" + doc 19 状态机的两条部分唯一索引 + 候选一对一 + 评审子查询。
# 唯一性写成**具名**唯一索引（D01 D5）：测试与后续切片要能按名字引用。
_V9_INDEX_DDL: Final[tuple[str, ...]] = (
    "CREATE UNIQUE INDEX worktrees_repo_bot ON worktrees (repo_id, bot_id)",
    "CREATE INDEX worktrees_lease_run ON worktrees (lease_run_id)",
    # doc 19 §1：一个 Bot 同时只持有一条 lease（并按状态字符串精确匹配，同 D01 D4）。
    "CREATE UNIQUE INDEX worktrees_active_lease_per_bot ON worktrees (bot_id)"
    " WHERE state = 'leased'",
    "CREATE UNIQUE INDEX workstreams_repo_branch ON workstreams (repo_id, branch)",
    "CREATE INDEX submissions_repo_state_updated ON submissions (repo_id, state, updated_at DESC)",
    # doc 19 §3：一个 workstream 同时只有一条"活跃"提交。`changes_requested` 也算活跃——
    # 同一条提交带着新一轮继续走，不是换一条新提交。历史候选的 workstream_id 是 NULL，
    # 由 SQLite 的 NULL-distinct 天然豁免。
    "CREATE UNIQUE INDEX submissions_active_per_workstream ON submissions (workstream_id)"
    " WHERE state IN ('open', 'in_review', 'changes_requested')",
    # doc 18 §2.3：一条历史候选只对应一条 submission（复制永远不可能重复/丢行）。
    "CREATE UNIQUE INDEX submissions_legacy_candidate ON submissions (legacy_candidate_id)"
    " WHERE legacy_candidate_id IS NOT NULL",
    "CREATE UNIQUE INDEX review_rounds_submission_round ON review_rounds (submission_id, round_no)",
    "CREATE INDEX review_comments_round ON review_comments (round_id)",
    "CREATE INDEX review_decisions_round ON review_decisions (round_id)",
)

_V9_AUDIT_ID: Final = "schema.migrate.v9"
_V9_BACKUP_SUFFIX: Final = ".v8.bak"

# doc 18 §2.3 的映射 **并集**：doc 只写了 proposed/pending/approved/rejected/merged，
# 而 M3 实际写的是 REVIEW_STATES（local_only|pushed|pr_open|approved|rejected，见
# domain/models.py）。只按 doc 18 映射会让每一个真实的 local_only 候选没有状态，所以取并集；
# 真出现两者都没有的状态 → 'abandoned'（不是活跃提交），并把值记进迁移报告的 `unmapped`。
_V9_CANDIDATE_STATE_MAP: Final[dict[str, str]] = {
    "proposed": "open",
    "pending": "open",
    "local_only": "open",
    "pushed": "open",
    "pr_open": "in_review",
    "approved": "accepted",
    "rejected": "rejected",
    "merged": "merged",
}

# CASE 分支由映射表生成（一份事实源）：手写 SQL 与 Python 映射漂移的话，只有测试能发现。
_V9_CANDIDATE_COPY_SQL: Final = (
    "INSERT INTO submissions"
    " (submission_id, repo_id, workstream_id, bot_id, head_sha, base_sha, title, body,"
    "  state, legacy_candidate_id, created_at, updated_at)"
    " SELECT 'legacy:' || c.candidate_id, b.repo_id, NULL, t.bot_id, c.head_sha, c.base_sha,"
    " c.branch, NULL, CASE c.review_state"
    + "".join(
        f" WHEN '{source}' THEN '{target}'" for source, target in _V9_CANDIDATE_STATE_MAP.items()
    )
    + " ELSE 'abandoned' END, c.candidate_id, c.created_at, c.created_at"
    " FROM candidates AS c"
    " JOIN tasks AS t ON t.task_id = c.task_id"
    " JOIN bots AS b ON b.bot_id = t.bot_id"
)


def _v9_postcondition_met(conn: sqlite3.Connection) -> bool:
    """v9 步骤的**后置条件**：六张表 + 十个索引 + `repos` 的八列全在。

    可重入判据（同 v8）：SIGKILL 落在 DDL 提交与 `user_version` 推进之间时，对象全在、
    版本号还是 8，下一任连接会重跑本步——只认后置条件才能区分"这一步真的做完了"与
    "库里有个残留对象"（后者应让 DDL 报错并整体回滚）。

    **v13 让一个 v9 对象合法地消失**（issue #127 D6）：`worktrees_repo_bot` 被
    `worktrees_repo_branch` + `worktrees_path` 取代（一个 Bot 可以拥有 N 个检出）。这不是
    v9 的 DDL 变化——v9 的建表语句一个字符都没动——而是**同一个状态在新版本里的形状**。所以
    判据接受"旧索引在 **或** 它的 v13 后继在"：否则把一个 v13 库的 `user_version` 拨回 v8
    （SIGKILL 回放的代理）重开时，这一步会重跑 v9 的 `ALTER TABLE` 并撞
    `duplicate column name`，把一个合法的旧版本标记误判成损坏。
    """
    if not set(_V9_TABLES) <= _table_names(conn):
        return False
    indices = _index_names(conn)
    required = set(_V9_INDICES) - {"worktrees_repo_bot"}
    if not required <= indices:
        return False
    if "worktrees_repo_bot" not in indices and "worktrees_repo_branch" not in indices:
        return False
    return set(_V9_REPOS_COLUMNS) <= _table_columns(conn, "repos")


def _v9_backup_path(conn: sqlite3.Connection) -> Path | None:
    """v9 备份文件路径（`<state.db>.v8.bak`）；内存库没有可备份的文件，返回 `None`。"""
    row = conn.execute("PRAGMA database_list").fetchone()
    database = str(row[2]) if row is not None else ""
    if not database:
        return None
    source = Path(database)
    return source.with_name(source.name + _V9_BACKUP_SUFFIX)


def _write_v9_backup(conn: sqlite3.Connection) -> dict[str, object] | None:
    """v9 DDL 之前把库复制成 `<state.db>.v8.bak`，返回写进迁移报告的元数据。

    机制逐条复刻 v8 的 D7：**first run wins**（崩溃重跑时覆盖会把唯一的 v8 还原点换成
    已迁移的库）、**原子**（`.tmp` + 同目录 rename）、**0600**（含全部用户数据）、
    **没有用户数据就不写**（全新安装不该出现 `.bak` 垃圾）、走 SQLite 备份 API 而不是
    `shutil.copy`（WAL 里已提交的内容也在内）。

    "有没有用户数据"直接复用 `_v8_has_user_data`：这个定义与版本无关——它就是 v8 之前那五张
    存用户数据的表；v9 开始前 v8 的表同样由迁移写入过，不需要单独算。
    """
    target = _v9_backup_path(conn)
    if target is None or target.exists() or not _v8_has_user_data(conn):
        return None
    staging = target.with_name(target.name + ".tmp")
    staging.unlink(missing_ok=True)  # 上次崩溃留下的半截文件不可信
    destination = sqlite3.connect(staging)
    try:
        conn.backup(destination)
    finally:
        destination.close()
    _chmod(staging, 0o600)
    staging.replace(target)
    return {
        "path": target.name,
        "size": target.stat().st_size,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
    }


def _v9_foreign_keys_resolve(conn: sqlite3.Connection) -> None:
    """v9 表声明的每条外键，其父表必须真实存在；否则 `IntegrityError`。

    `PRAGMA foreign_key_check` 对**空**子表什么都查不出来（实测父表缺失也返回零行），
    而 v9 刚建的表在复制候选之前可能是空的——"父表忘了建"只能按 `foreign_key_list` 逐条核。
    """
    tables = _table_names(conn)
    missing: list[str] = []
    for table in _V9_TABLES:
        for row in conn.execute(f"PRAGMA foreign_key_list({table})"):
            parent = str(row[2])
            if parent not in tables:
                missing.append(f"{table} -> {parent}")
    if missing:
        raise sqlite3.IntegrityError(f"v9 migration 引用了不存在的表：{sorted(missing)}")


def _v9_copy_candidates(conn: sqlite3.Connection) -> dict[str, object]:
    """doc 18 §2.3：把历史 `candidates` 复制成 `submissions`，返回写进报告的结果摘要。

    **不丢行**：复制后 `submissions` 的行数必须等于 `candidates` 的行数（表是本次事务刚建的，
    所以这个计数就是复制出来的行数）。`candidates` 表本身不动——doc 18 §2.3 把它冻结成只读
    历史，真正的原始状态永远还能从那张表读回来。
    """
    source_rows = conn.execute(
        "SELECT review_state, COUNT(*) FROM candidates GROUP BY review_state"
    ).fetchall()
    by_state = {str(state): int(count) for state, count in source_rows}
    unmapped = sorted(state for state in by_state if state not in _V9_CANDIDATE_STATE_MAP)
    expected = sum(by_state.values())
    conn.execute(_V9_CANDIDATE_COPY_SQL)
    copied = int(conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0])
    if copied != expected:  # 复制的 join 丢行 = 迁移把历史吃掉了，宁可失败也不静默
        raise sqlite3.IntegrityError(f"v9 候选复制丢行：candidates={expected} submissions={copied}")
    return {"copied": copied, "by_state": by_state, "unmapped": unmapped}


def _migrate_to_v9(conn: sqlite3.Connection) -> None:
    """v9（D02）：仓库/工作区/工作流/提交/评审（doc 18 §2.1/§2.3/§3.2）。

    **可重入**：先看后置条件（`_v9_postcondition_met`），全在就直接返回。v8 步骤是历史、
    不在这里重跑，也不修改它一个字符（D02 spec D2）。

    **原子**：自己 `BEGIN IMMEDIATE` / `COMMIT` / 失败 `ROLLBACK`。SQLite 的 DDL 在 Python
    sqlite3 的 legacy 事务模式下是自动提交的，六张表 + 十个索引 + 八条 `ALTER TABLE` 失败一半
    就是半套 schema；而这个半成品还会被 `migrate()` 的"对象已存在"兜底误读成"这一步做完了"。

    **失败即回滚**：任何一步抛错都 ROLLBACK 再原样抛出，库停在 v8 且用户数据完好（AC4）。
    备份在事务外先写，所以即使本步失败，`.v8.bak` 还原点也已经在了。

    **迁移报告**：成功后写一条 `audit_log`（备份 sha256/size、表/索引/列清单、候选复制结果）。
    """
    if _v9_postcondition_met(conn):
        return
    backup = _write_v9_backup(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in _V9_REPOS_DDL:
            conn.execute(statement)
        for statement in _V9_TABLE_DDL:
            conn.execute(statement)
        for statement in _V9_INDEX_DDL:
            conn.execute(statement)
        candidates = _v9_copy_candidates(conn)
        _v9_foreign_keys_resolve(conn)
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise sqlite3.IntegrityError(
                f"v9 迁移后外键校验失败：{[tuple(row) for row in violations[:3]]}"
            )
        conn.execute(
            "INSERT INTO audit_log (audit_id, actor, action, subject, payload_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                _V9_AUDIT_ID,
                "migration",
                "schema.migrate",
                "v8->v9",
                json.dumps(
                    {
                        "from_version": 8,
                        "to_version": 9,
                        "tables": list(_V9_TABLES),
                        "indices": list(_V9_INDICES),
                        "repos_columns": list(_V9_REPOS_COLUMNS),
                        "candidates": candidates,
                        "backup": backup,
                    },
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------------------
# v10（D03）：全局身份（`bots` 重建 + 墓碑）与远程/身份表（doc 18 §2.2/§3.3）
# ---------------------------------------------------------------------------
#
# 契约在 docs/design/issues/D03-bots-remote-schema.md；机制逐步复刻 v9（函数步骤、自管事务、
# 后置条件可重入、写前备份、外键两道校验、audit_log 报告）。v8/v9 步骤是历史，一个字符都不改。
#
# 和 v8/v9 唯一的结构性差别：**v10 重建一张有十二个子表的表**。外键必须在事务外关掉
# （`PRAGMA foreign_keys` 在事务内是 no-op），否则 `DROP TABLE bots` 的隐式 DELETE 会级联删掉
# `tasks` / `worktree_leases` / `chat_group_members`，并在没有 ON DELETE 动作的
# `threads`/`messages`/`runs`/`sessions`/… 上直接报错。重建后再用「子表行数守卫 +
# `PRAGMA foreign_key_check`」证明历史一行没丢——半套 schema 不允许被标成迁移完成。
#
# 对象清单只写一份：可重入判断、外键校验都从这几份元组派生。

_V10_TABLES: Final = (
    "remote_accounts",
    "remote_comment_refs",
)

_V10_INDICES: Final = (
    "bots_name_nocase",
    "bots_deleted_at",
    "bots_origin_repo",
    "remote_accounts_platform_login",
    "remote_comment_refs_account_comment",
    "remote_comment_refs_platform_comment",
    "remote_comment_refs_thread",
)

# doc 18 §2.2 的完整列集：后置条件要求「全在 **且** v9 的 repo_id/agent_kind 已不在」。
# 只看「新列在」会把一张两套列并存的半重建表误读成「这一步做完了」。
_V10_BOTS_COLUMNS: Final = (
    "bot_id",
    "name",
    "folder_id",
    "origin_repo_id",
    "color",
    "avatar_seed",
    "provider",
    "model",
    "permission",
    "approval_mode",
    "deleted_at",
    "created_at",
)
_V9_BOTS_LEGACY_COLUMNS: Final = ("repo_id", "agent_kind")

# doc 18 §2.2 原文的列顺序与默认值。`approval_mode` 是唯一新增 CHECK——doc 18 明写了
# `never|auto|ask` 这个闭集；`permission` 与 v3 一样不在 DB 层设枚举（权限阶梯在 domain）。
_V10_BOTS_DDL: Final = """
    CREATE TABLE bots_v10 (
        bot_id         TEXT PRIMARY KEY,
        name           TEXT NOT NULL,
        folder_id      TEXT REFERENCES bot_folders(bot_folder_id) ON DELETE SET NULL,
        origin_repo_id TEXT REFERENCES repos(repo_id) ON DELETE SET NULL,
        color          TEXT NOT NULL DEFAULT '#6A6BF5',
        avatar_seed    TEXT,
        provider       TEXT,
        model          TEXT,
        permission     TEXT NOT NULL DEFAULT 'L1',
        approval_mode  TEXT NOT NULL DEFAULT 'ask'
                       CHECK (approval_mode IN ('never', 'auto', 'ask')),
        deleted_at     REAL,
        created_at     REAL NOT NULL
    )
"""

# doc 18 §3.3。`token_ref` 是**指向 G02 vault 的引用**，不是密钥本身（doc 18 原文：
# "Secrets themselves never live in SQLite rows"）；本模块不认识 vault 的格式，也不校验它。
# `account_id` 是 `UNIQUE(account_id, platform_comment_id)` 的键列 → NOT NULL，否则 SQLite 的
# NULL-distinct 会让这条唯一性名存实亡（同 D02 D3 的裁决）。
_V10_REMOTE_DDL: Final[tuple[str, ...]] = (
    """
    CREATE TABLE remote_accounts (
        account_id   TEXT PRIMARY KEY,
        platform     TEXT NOT NULL,
        login        TEXT NOT NULL,
        display_name TEXT,
        avatar_url   TEXT,
        scopes       TEXT,
        token_ref    TEXT NOT NULL,
        created_at   REAL NOT NULL,
        last_used_at REAL
    )
    """,
    """
    CREATE TABLE remote_comment_refs (
        ref_id              TEXT PRIMARY KEY,
        account_id          TEXT NOT NULL REFERENCES remote_accounts(account_id),
        repo_id             TEXT REFERENCES repos(repo_id),
        platform_comment_id TEXT NOT NULL,
        thread_id           TEXT REFERENCES threads(thread_id),
        run_id              TEXT REFERENCES runs(run_id),
        body_hash           TEXT NOT NULL,
        trusted             INTEGER NOT NULL DEFAULT 0 CHECK (trusted IN (0, 1)),
        created_at          REAL NOT NULL
    )
    """,
)

# doc 18 §2.2/§3.3/§4 的最小索引 + 两条真有访问路径的子列索引（D02 D7 的同一理由）：
# `bots_origin_repo` 是 M3 仓库视图（`BotStore.list_for_repo` → `CandidateStore` 的 join）的
# 读路径；`remote_comment_refs_thread` 是渲染器按会话批量取 marker 引用的路径。唯一性一律
# 写成**具名**唯一索引（D01 D5），测试与后续切片按名字引用。
_V10_BOTS_INDEX_DDL: Final[tuple[str, ...]] = (
    "CREATE UNIQUE INDEX bots_name_nocase ON bots (name COLLATE NOCASE)",
    "CREATE INDEX bots_deleted_at ON bots (deleted_at)",
    "CREATE INDEX bots_origin_repo ON bots (origin_repo_id)",
)
_V10_REMOTE_INDEX_DDL: Final[tuple[str, ...]] = (
    "CREATE UNIQUE INDEX remote_accounts_platform_login ON remote_accounts (platform, login)",
    "CREATE UNIQUE INDEX remote_comment_refs_account_comment"
    " ON remote_comment_refs (account_id, platform_comment_id)",
    "CREATE INDEX remote_comment_refs_platform_comment"
    " ON remote_comment_refs (platform_comment_id)",
    "CREATE INDEX remote_comment_refs_thread ON remote_comment_refs (thread_id)",
)

# 每一张直接引用 `bots(bot_id)` 的子表。重建前后逐表数行：行数变了 = 重建吃掉了历史，
# 整个步骤回滚（这是 v10 的「外键没被级联删光」的**可执行**证明，不是靠注释保证）。
_V10_BOT_CHILD_TABLES: Final = (
    "tasks",
    "worktree_leases",
    "chat_group_members",
    "threads",
    "messages",
    "runs",
    "sessions",
    "worktrees",
    "workstreams",
    "submissions",
    "review_rounds",
    "review_comments",
)

_V10_AUDIT_ID: Final = "schema.migrate.v10"
_V10_BACKUP_SUFFIX: Final = ".v9.bak"

# 落库计划：bot_id / 去重后的 name / origin_repo_id / provider / permission / created_at。
# 其余列（folder_id / avatar_seed / model / color / approval_mode / deleted_at）由 DDL 默认值
# 或 NULL 补齐——迁移不发明颜色、头像、文件夹或墓碑。
type _V10BotRow = tuple[str, str, str, str | None, str, float]


def _v10_postcondition_met(conn: sqlite3.Connection) -> bool:
    """v10 步骤的**后置条件**：两张远程表 + 七个索引在，且 `bots` 是 v10 形状。

    「v10 形状」= 新的十二列全在 **并且** v9 的 `repo_id`/`agent_kind` 已不在。只查前者会把
    一张列并存的半重建表（崩溃窗口里的残留）误判成完成；只查后者会把一节只建了远程表的
    半成品放过去。
    """
    if not set(_V10_TABLES) <= _table_names(conn):
        return False
    if not set(_V10_INDICES) <= _index_names(conn):
        return False
    columns = _table_columns(conn, "bots")
    if not set(_V10_BOTS_COLUMNS) <= columns:
        return False
    return set(_V9_BOTS_LEGACY_COLUMNS).isdisjoint(columns)


def _v10_backup_path(conn: sqlite3.Connection) -> Path | None:
    """v10 备份文件路径（`<state.db>.v9.bak`）；内存库没有可备份的文件，返回 `None`。"""
    row = conn.execute("PRAGMA database_list").fetchone()
    database = str(row[2]) if row is not None else ""
    if not database:
        return None
    source = Path(database)
    return source.with_name(source.name + _V10_BACKUP_SUFFIX)


def _write_v10_backup(conn: sqlite3.Connection) -> dict[str, object] | None:
    """v10 DDL 之前把库复制成 `<state.db>.v9.bak`，返回写进迁移报告的元数据。

    机制逐条复刻 v8/v9：**first run wins**（崩溃重跑时覆盖会把唯一的 v9 还原点换成已迁移的
    库）、**原子**（`.tmp` + 同目录 rename）、**0600**（含全部用户数据，05 §4.1）、
    **没有用户数据就不写**（全新安装不该出现 `.bak` 垃圾）、走 SQLite 备份 API 而不是
    `shutil.copy`（WAL 里已提交的内容也在内）。

    "有没有用户数据"复用 `_v8_has_user_data`：它问的是那五张 v7 用户表——v8/v9 的用户数据
    （会话、提交、评审）全部都挂在它们下面（没有仓库/Bot 就没有会话或提交），所以这个判据与
    版本无关（D02 已按同一条理由复用它）。
    """
    target = _v10_backup_path(conn)
    if target is None or target.exists() or not _v8_has_user_data(conn):
        return None
    staging = target.with_name(target.name + ".tmp")
    staging.unlink(missing_ok=True)  # 上次崩溃留下的半截文件不可信
    destination = sqlite3.connect(staging)
    try:
        conn.backup(destination)
    finally:
        destination.close()
    _chmod(staging, 0o600)
    staging.replace(target)
    return {
        "path": target.name,
        "size": target.stat().st_size,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
    }


def _v10_bot_child_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """每张 bots 子表的行数（表名只来自 `_V10_BOT_CHILD_TABLES`）。"""
    return {
        table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in _V10_BOT_CHILD_TABLES
    }


def _v10_plan_bots(
    conn: sqlite3.Connection,
) -> tuple[list[_V10BotRow], list[dict[str, str]], list[dict[str, str]]]:
    """读出 v9 的 bots 行，产出 v10 落库计划 + 改名清单 + `agent_kind` 折叠清单（D4/D5）。

    顺序是契约：`ORDER BY created_at, bot_id`——最早创建的 Bot 保留原名，其余同名者按
    `name (2)`、`name (3)`… 依次改名。比较用 Python `casefold()`（比 SQLite NOCASE 的 ASCII
    折叠更严格），"已用集合"里同时有生成名，所以生成的后缀永远不会撞上已存在的老名字
    （例如库里本来就有一条字面叫 `builder (2)` 的行）。两份清单都按 `bot_id` 排序，报告可重放。
    """
    rows = conn.execute(
        "SELECT bot_id, repo_id, name, permission, agent_kind, created_at FROM bots"
        " ORDER BY created_at, bot_id"
    ).fetchall()
    used: set[str] = set()
    plan: list[_V10BotRow] = []
    renamed: list[dict[str, str]] = []
    folded: list[dict[str, str]] = []
    for row in rows:
        bot_id = str(row["bot_id"])
        old_name = str(row["name"])
        name = old_name
        suffix = 2
        while name.casefold() in used:
            name = f"{old_name} ({suffix})"
            suffix += 1
        used.add(name.casefold())
        if name != old_name:
            renamed.append({"bot_id": bot_id, "from": old_name, "to": name})
        agent_kind = row["agent_kind"]
        provider = "acp-legacy" if isinstance(agent_kind, str) else None
        if provider is not None:
            folded.append({"bot_id": bot_id, "agent_kind": str(agent_kind)})
        created_at = row["created_at"]
        assert isinstance(created_at, int | float) and not isinstance(created_at, bool)
        plan.append(
            (
                bot_id,
                name,
                str(row["repo_id"]),
                provider,
                str(row["permission"]),
                float(created_at),
            )
        )
    renamed.sort(key=lambda item: item["bot_id"])
    folded.sort(key=lambda item: item["bot_id"])
    return plan, renamed, folded


def _v10_rebuild_bots(
    conn: sqlite3.Connection,
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """doc 18 §2.2 的表重建（D3）：建新表 → 显式列复制 → DROP → RENAME → 建索引。

    **调用方必须已经在事务外 `PRAGMA foreign_keys=OFF`**：`DROP TABLE bots` 在强制外键时会跑
    隐式 DELETE，把 `tasks`/`worktree_leases`/`chat_group_members` 级联删光（#38 #1 的教训），
    并在 `threads`/`messages`/… 上直接报错。重建完成后子表的外键子句仍写 `bots`，`RENAME`
    之后自然指向新表（实测 `PRAGMA foreign_key_list` 不变）。
    """
    plan, renamed, folded = _v10_plan_bots(conn)
    conn.execute(_V10_BOTS_DDL)
    conn.executemany(
        "INSERT INTO bots_v10 (bot_id, name, origin_repo_id, provider, permission, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        plan,
    )
    conn.execute("DROP TABLE bots")
    conn.execute("ALTER TABLE bots_v10 RENAME TO bots")
    for statement in _V10_BOTS_INDEX_DDL:
        conn.execute(statement)
    return renamed, folded


def _v10_foreign_keys_resolve(conn: sqlite3.Connection) -> None:
    """`bots` 与 v10 新表声明的每条外键，其父表必须真实存在；否则 `IntegrityError`。

    `PRAGMA foreign_key_check` 对**空**子表什么都查不出来（实测父表缺失也返回零行），而
    `remote_accounts`/`remote_comment_refs` 刚建时是空的——"父表忘了建"只能按
    `foreign_key_list` 逐条核。
    """
    tables = _table_names(conn)
    missing: list[str] = []
    for table in ("bots", *_V10_TABLES):
        for row in conn.execute(f"PRAGMA foreign_key_list({table})"):
            parent = str(row[2])
            if parent not in tables:
                missing.append(f"{table} -> {parent}")
    if missing:
        raise sqlite3.IntegrityError(f"v10 migration 引用了不存在的表：{sorted(missing)}")


def _migrate_to_v10(conn: sqlite3.Connection) -> None:
    """v10（D03）：`bots` 全局身份重建 + 墓碑 + 远程/身份表（doc 18 §2.2/§3.3）。

    **可重入**：先看后置条件（`_v10_postcondition_met`），已完成就直接返回。v8/v9 步骤是
    历史、不在这里重跑，也不修改它们一个字符。

    **原子**：自己 `BEGIN IMMEDIATE` / `COMMIT` / 失败 `ROLLBACK`。注意 `PRAGMA foreign_keys`
    必须在 **BEGIN 之前**关掉再进事务——这个 pragma 在事务内是 no-op；恢复原值放在 `finally`，
    失败回滚后调用方的连接仍是"外键强制"的安全姿态。

    **失败即回滚**：任何一步（含子表行数守卫、外键检查、唯一索引冲突）抛错都 ROLLBACK 再原样
    抛出，库停在 v9 且 `bots` 还是 v9 形状（AC4）。备份在事务外先写，`.v9.bak` 还原点已经在了。

    **迁移报告**：成功后写一条 `audit_log`（Bot 总数、改名清单、`agent_kind` 折叠清单、墓碑数、
    子表行数守卫结果、备份 sha256/size）。
    """
    if _v10_postcondition_met(conn):
        return
    backup = _write_v10_backup(conn)
    incoming_foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            child_rows = _v10_bot_child_counts(conn)
            renamed, folded = _v10_rebuild_bots(conn)
            for statement in _V10_REMOTE_DDL:
                conn.execute(statement)
            for statement in _V10_REMOTE_INDEX_DDL:
                conn.execute(statement)
            after = _v10_bot_child_counts(conn)
            if after != child_rows:  # 重建吃掉了子行 = 历史没了，宁可失败也不提交
                lost = {
                    table: (child_rows[table], after[table])
                    for table in child_rows
                    if child_rows[table] != after[table]
                }
                raise sqlite3.IntegrityError(f"v10 bots 重建丢了子表行（before, after）：{lost}")
            _v10_foreign_keys_resolve(conn)
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise sqlite3.IntegrityError(
                    f"v10 迁移后外键校验失败：{[tuple(row) for row in violations[:3]]}"
                )
            total = int(conn.execute("SELECT COUNT(*) FROM bots").fetchone()[0])
            tombstones = int(
                conn.execute("SELECT COUNT(*) FROM bots WHERE deleted_at IS NOT NULL").fetchone()[0]
            )
            conn.execute(
                "INSERT INTO audit_log (audit_id, actor, action, subject, payload_json, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    _V10_AUDIT_ID,
                    "migration",
                    "schema.migrate",
                    "v9->v10",
                    json.dumps(
                        {
                            "from_version": 9,
                            "to_version": 10,
                            "tables": ["bots", *_V10_TABLES],
                            "indices": list(_V10_INDICES),
                            "bots": {
                                "total": total,
                                "renamed": renamed,
                                "agent_kind_folded": folded,
                                "tombstoned": tombstones,
                            },
                            "child_rows": child_rows,
                            "backup": backup,
                        },
                        sort_keys=True,
                    ),
                    time.time(),
                ),
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.execute(f"PRAGMA foreign_keys={incoming_foreign_keys}")


# ---------------------------------------------------------------------------
# v11（D08）：模型提供商 / 模型（`providers` / `provider_models`）
# ---------------------------------------------------------------------------
#
# 契约在 docs/design/issues/D08-provider-models.md；机制逐步复刻 v10（函数步骤、自管事务、
# 后置条件可重入、写前备份、外键两道校验、`audit_log` 报告）。与 v10 的结构性差别只有两点：
#
# 1. **只加表**：没有重建、没有数据搬运，所以不需要在事务外关外键，也不需要子表行数守卫；
# 2. **没有明文密钥列**：`providers.api_key_ref` 是指向 `security/vault.py` 的条目名
#    （与 D03 的 `remote_accounts.token_ref` 同一裁决）；本模块不认识 vault 的格式，也不校验它。
#
# 对象清单只写一份：可重入判断与外键校验都从这几份元组派生。

_V11_TABLES: Final = (
    "providers",
    "provider_models",
)
# `provider_models` 的复合主键就是它唯一的访问路径（按 provider 分组读），v11 不发明多余索引。
_V11_INDICES: Final[tuple[str, ...]] = ()

_V11_PROVIDER_COLUMNS: Final = (
    "provider_id",
    "display_name",
    "protocol",
    "base_url",
    "api_key_ref",
    "created_at",
    "updated_at",
)
_V11_MODEL_COLUMNS: Final = (
    "provider_id",
    "model_id",
    "display_name",
    "context_window",
    "max_output_tokens",
    "input_types",
    "reasoning",
    "created_at",
)

_V11_DDL: Final[tuple[str, ...]] = (
    """
    CREATE TABLE providers (
        provider_id  TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        protocol     TEXT NOT NULL,
        base_url     TEXT NOT NULL,
        api_key_ref  TEXT NOT NULL,
        created_at   REAL NOT NULL,
        updated_at   REAL NOT NULL
    )
    """,
    """
    CREATE TABLE provider_models (
        provider_id       TEXT NOT NULL REFERENCES providers(provider_id) ON DELETE CASCADE,
        model_id          TEXT NOT NULL,
        display_name      TEXT,
        context_window    INTEGER,
        max_output_tokens INTEGER,
        input_types       TEXT NOT NULL DEFAULT '["text"]',
        reasoning         TEXT,
        created_at        REAL NOT NULL,
        PRIMARY KEY (provider_id, model_id)
    )
    """,
)

_V11_AUDIT_ID: Final = "schema.migrate.v11"
_V11_BACKUP_SUFFIX: Final = ".v10.bak"


def _v11_postcondition_met(conn: sqlite3.Connection) -> bool:
    """v11 步骤的**后置条件**：两张表都在，且列集与 DDL 一致。

    只查"表名在"会把一张半建的残留表误判成完成；列集一起查，崩溃窗口里的残片会让这一步
    **失败并回滚**，而不是被当成"已经迁移过"。
    """
    tables = _table_names(conn)
    if not set(_V11_TABLES) <= tables:
        return False
    if not set(_V11_INDICES) <= _index_names(conn):
        return False
    return set(_V11_PROVIDER_COLUMNS) <= _table_columns(conn, "providers") and set(
        _V11_MODEL_COLUMNS
    ) <= _table_columns(conn, "provider_models")


def _v11_backup_path(conn: sqlite3.Connection) -> Path | None:
    """v11 备份文件路径（`<state.db>.v10.bak`）；内存库没有可备份的文件，返回 `None`。"""
    row = conn.execute("PRAGMA database_list").fetchone()
    database = str(row[2]) if row is not None else ""
    if not database:
        return None
    source = Path(database)
    return source.with_name(source.name + _V11_BACKUP_SUFFIX)


def _write_v11_backup(conn: sqlite3.Connection) -> dict[str, object] | None:
    """v11 DDL 之前把库复制成 `<state.db>.v10.bak`，返回写进迁移报告的元数据。

    机制逐条复刻 v10（D03 D7）：**first run wins**（崩溃重跑时覆盖会把唯一的 v10 还原点换成
    已迁移的库）、**原子**（`.tmp` + 同目录 rename）、**0600**、**没有用户数据就不写**
    （全新安装不该出现 `.bak` 垃圾）、走 SQLite 备份 API（WAL 里已提交的内容也在内）。
    """
    target = _v11_backup_path(conn)
    if target is None or target.exists() or not _v8_has_user_data(conn):
        return None
    staging = target.with_name(target.name + ".tmp")
    staging.unlink(missing_ok=True)  # 上次崩溃留下的半截文件不可信
    destination = sqlite3.connect(staging)
    try:
        conn.backup(destination)
    finally:
        destination.close()
    _chmod(staging, 0o600)
    staging.replace(target)
    return {
        "path": target.name,
        "size": target.stat().st_size,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
    }


def _v11_foreign_keys_resolve(conn: sqlite3.Connection) -> None:
    """v11 新表声明的每条外键，其父表必须真实存在；否则 `IntegrityError`。

    与 v10 同一条理由：`PRAGMA foreign_key_check` 对**空**子表什么都查不出来，而
    `provider_models` 刚建时是空的——"父表忘了建"只能按 `foreign_key_list` 逐条核。
    """
    tables = _table_names(conn)
    missing: list[str] = []
    for table in _V11_TABLES:
        for row in conn.execute(f"PRAGMA foreign_key_list({table})"):
            parent = str(row[2])
            if parent not in tables:
                missing.append(f"{table} -> {parent}")
    if missing:
        raise sqlite3.IntegrityError(f"v11 migration 引用了不存在的表：{sorted(missing)}")


def _migrate_to_v11(conn: sqlite3.Connection) -> None:
    """v11（D08）：`providers` / `provider_models`（issue #124 的持久化半边）。

    **可重入**：先看后置条件（`_v11_postcondition_met`），已完成就直接返回。v1–v10 步骤是
    历史、一个字符都不改。

    **原子**：自己 `BEGIN IMMEDIATE` / `COMMIT` / 失败 `ROLLBACK`。失败时库停在 v10、一张 v11
    表都不存在，`.v10.bak` 还原点已经先写好；错误原样抛出（内核不在半套 schema 上启动）。

    **迁移报告**：成功后写一条 `audit_log`（版本、表、索引、备份 sha256/size）；重开不再写第二条。
    """
    if _v11_postcondition_met(conn):
        return
    backup = _write_v11_backup(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in _V11_DDL:
            conn.execute(statement)
        _v11_foreign_keys_resolve(conn)
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise sqlite3.IntegrityError(
                f"v11 迁移后外键校验失败：{[tuple(row) for row in violations[:3]]}"
            )
        conn.execute(
            "INSERT INTO audit_log (audit_id, actor, action, subject, payload_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                _V11_AUDIT_ID,
                "migration",
                "schema.migrate",
                "v10->v11",
                json.dumps(
                    {
                        "from_version": 10,
                        "to_version": 11,
                        "tables": list(_V11_TABLES),
                        "indices": list(_V11_INDICES),
                        "backup": backup,
                    },
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------------------
# v12（D09）：`bots.role`（manager / worker，与 permission 正交）
# ---------------------------------------------------------------------------
#
# 契约在 docs/design/issues/D09-bot-roles.md §6。机制逐步复刻 v11（函数步骤、自管事务、
# 后置条件可重入、写前备份、外键校验、`audit_log` 报告）。与 v11 的差别只有一处：
# v11 加的是两张新表，v12 加的是**一张已有表的一列**——所以这里用 `ALTER TABLE … ADD COLUMN`，
# 不做 D03 式重建（重建要为十二张子表停外键，而这次没有任何数据要搬）。
#
# `CHECK (role IN ('manager', 'worker'))` 是**闭集**，不是注释：迁移测试会插一个 `'boss'` 并
# 期待 `sqlite3.IntegrityError`。`NOT NULL DEFAULT 'worker'` 同时承担 D4 的**回填**：既有行读
# 回来就是 `worker`，报告里记的 bot 数就是回填行数。

_V12_TABLES: Final = ("bots",)
_V12_COLUMNS: Final = ("role",)

_V12_DDL: Final[tuple[str, ...]] = (
    "ALTER TABLE bots ADD COLUMN role TEXT NOT NULL DEFAULT 'worker'"
    " CHECK (role IN ('manager', 'worker'))",
)

_V12_AUDIT_ID: Final = "schema.migrate.v12"
_V12_BACKUP_SUFFIX: Final = ".v11.bak"


def _v12_postcondition_met(conn: sqlite3.Connection) -> bool:
    """v12 步骤的**后置条件**：`bots.role` 这一列在，且是 v12 的那一列。

    只查列名会把"某个历史版本恰好叫 role 的另一列"误判成完成；形状一起查（`NOT NULL`），
    崩溃窗口里的残片会让这一步失败并回滚，而不是被当成"已经迁移过"。
    """
    columns = {str(row[1]): row for row in conn.execute("PRAGMA table_info(bots)")}
    row = columns.get("role")
    return row is not None and int(row[3]) == 1  # notnull


def _v12_backup_path(conn: sqlite3.Connection) -> Path | None:
    """v12 备份文件路径（`<state.db>.v11.bak`）；内存库没有可备份的文件，返回 `None`。"""
    row = conn.execute("PRAGMA database_list").fetchone()
    database = str(row[2]) if row is not None else ""
    if not database:
        return None
    source = Path(database)
    return source.with_name(source.name + _V12_BACKUP_SUFFIX)


def _write_v12_backup(conn: sqlite3.Connection) -> dict[str, object] | None:
    """v12 DDL 之前把库复制成 `<state.db>.v11.bak`，返回写进迁移报告的元数据。

    机制逐条复刻 v11（D03 D7 / D08）：**first run wins**、**原子**（`.tmp` + 同目录 rename）、
    **0600**、**没有用户数据就不写**、走 SQLite 备份 API（WAL 里已提交的内容也在内）。
    """
    target = _v12_backup_path(conn)
    if target is None or target.exists() or not _v8_has_user_data(conn):
        return None
    staging = target.with_name(target.name + ".tmp")
    staging.unlink(missing_ok=True)  # 上次崩溃留下的半截文件不可信
    destination = sqlite3.connect(staging)
    try:
        conn.backup(destination)
    finally:
        destination.close()
    _chmod(staging, 0o600)
    staging.replace(target)
    return {
        "path": target.name,
        "size": target.stat().st_size,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
    }


def _migrate_to_v12(conn: sqlite3.Connection) -> None:
    """v12（D09）：`ALTER TABLE bots ADD COLUMN role …`（issue #128）。

    **可重入**：先看后置条件（`_v12_postcondition_met`），已完成就直接返回。v1–v11 步骤是
    历史、一个字符都不改。

    **原子**：自己 `BEGIN IMMEDIATE` / `COMMIT` / 失败 `ROLLBACK`。失败时库停在 v11、`bots`
    没有 `role` 列，`.v11.bak` 还原点已经先写好；错误原样抛出（内核不在半套 schema 上启动）。

    **迁移报告**：成功后写一条 `audit_log`（版本、表、列、回填的 bot 数、备份 sha256/size）；
    重开不再写第二条。
    """
    if _v12_postcondition_met(conn):
        return
    backup = _write_v12_backup(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in _V12_DDL:
            conn.execute(statement)
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise sqlite3.IntegrityError(
                f"v12 迁移后外键校验失败：{[tuple(row) for row in violations[:3]]}"
            )
        backfilled = int(conn.execute("SELECT COUNT(*) FROM bots").fetchone()[0])
        conn.execute(
            "INSERT INTO audit_log (audit_id, actor, action, subject, payload_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                _V12_AUDIT_ID,
                "migration",
                "schema.migrate",
                "v11->v12",
                json.dumps(
                    {
                        "from_version": 11,
                        "to_version": 12,
                        "tables": list(_V12_TABLES),
                        "columns": list(_V12_COLUMNS),
                        "bots": backfilled,
                        "backup": backup,
                    },
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------------------
# v13（V09, issue #127）：workspace / worktree 拆开
# ---------------------------------------------------------------------------
#
# 契约在 docs/design/issues/V09-workspace-plan.md（§2 D7 是权威 DDL），实现记录在同文档
# §11 "Implementation"。机制逐步复刻 v11/v12（函数步骤、自管事务、对象级可重入、写前备份、
# 外键校验、`audit_log` 报告）。两处与 v11 不同的地方，都写清楚了理由：
#
# 1. **对象级可重入**（不是"整步一次性"）。这一步既有 `CREATE`、又有 `DROP INDEX`、还有
#    `ALTER TABLE`，SIGKILL 可能落在任意一句之后。所以每一句都先看对象在不在再执行：
#    半套 schema 的残片会被**补齐**，而不是撞 "already exists" 让内核起不来。
# 2. **回填不是可选的**。`bot_repo_grants` 是"没有行 = 没有权限"的表（fail-closed）：不回填，
#    升级后每一个既有检出都会在 run 开始时被 `PERMISSION_DENIED` 挡住。回填的行
#    `granted_by='migration:v13'`，且只覆盖历史已经证明过的 `(bot, repo)` 对。

_V13_TABLES: Final = ("workspaces", "workspace_moves", "bot_repo_grants")
_V13_INDICES: Final = (
    "workspace_moves_bot_at",
    "workspace_moves_run",
    "worktrees_repo_branch",
    "worktrees_path",
)
#: 本步骤**删掉**的索引（唯一的单向门：一旦有 Bot 拥有第二个检出，重建它会失败）。
_V13_DROPPED_INDEX: Final = "worktrees_repo_bot"
_V13_RUNS_COLUMN: Final = "workspace_worktree_id"

_V13_DDL: Final[tuple[str, ...]] = (
    # 1. 指针：一个 Bot 一行；**没有行 = 记忆目录**（今天的行为，一字未改）。
    """
    CREATE TABLE workspaces (
        bot_id      TEXT PRIMARY KEY REFERENCES bots(bot_id) ON DELETE CASCADE,
        worktree_id TEXT NOT NULL UNIQUE REFERENCES worktrees(worktree_id) ON DELETE CASCADE,
        updated_at  REAL NOT NULL
    )
    """,
    # 2. 只追加的移动史：指针答"现在在哪"，这张表答"那时在哪、谁挪的、为什么"。
    """
    CREATE TABLE workspace_moves (
        move_id          TEXT PRIMARY KEY,
        bot_id           TEXT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
        run_id           TEXT REFERENCES runs(run_id) ON DELETE SET NULL,
        from_worktree_id TEXT REFERENCES worktrees(worktree_id) ON DELETE SET NULL,
        to_worktree_id   TEXT NOT NULL REFERENCES worktrees(worktree_id) ON DELETE CASCADE,
        reason           TEXT NOT NULL CHECK (reason IN (
                             'run_start', 'tool', 'dispatch', 'human', 'recovery')),
        actor            TEXT NOT NULL,
        at               REAL NOT NULL
    )
    """,
    "CREATE INDEX workspace_moves_bot_at ON workspace_moves (bot_id, at DESC)",
    "CREATE INDEX workspace_moves_run ON workspace_moves (run_id)",
    # 3. 每 `(bot, repo)` 的权限上限（D5）：没有行 = 到不了这个仓库，与阶梯无关。
    """
    CREATE TABLE bot_repo_grants (
        bot_id         TEXT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
        repo_id        TEXT NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
        max_permission TEXT NOT NULL CHECK (max_permission IN ('L0', 'L1', 'L2', 'L2+')),
        granted_at     REAL NOT NULL,
        granted_by     TEXT NOT NULL,
        PRIMARY KEY (bot_id, repo_id)
    )
    """,
    # 4. `worktrees_repo_bot` 换成 git 已经强制的两条事实（D6）。
    "DROP INDEX worktrees_repo_bot",
    "CREATE UNIQUE INDEX worktrees_repo_branch ON worktrees (repo_id, branch)"
    " WHERE branch IS NOT NULL",
    "CREATE UNIQUE INDEX worktrees_path ON worktrees (path)",
    # 5. 运行记录它实际用的工作区（D10 #3）。
    "ALTER TABLE runs ADD COLUMN workspace_worktree_id TEXT"
    " REFERENCES worktrees(worktree_id) ON DELETE SET NULL",
)

#: 回填的迁移报告里用的授权来源；可读性 > 长度（DDL 没有 CHECK，值由本人写死）。
_V13_GRANTOR: Final = "migration:v13"

#: 回填 SQL：历史已经证明过的 `(repo, *bot*)` 对。`UNION` 天然去重；`INSERT OR IGNORE` 让
#: 重跑幂等。`max_permission` 取 `min(bots.permission, 'L2+')`——阶梯之外的存值（残缺/历史）
#: 一律回填成 `L0`（fail closed），而不是被 CHECK 拒绝让迁移失败。
_V13_GRANT_BACKFILL: Final = """
    INSERT OR IGNORE INTO bot_repo_grants
        (bot_id, repo_id, max_permission, granted_at, granted_by)
    SELECT b.bot_id,
           pairs.repo_id,
           CASE WHEN b.permission IN ('L0', 'L1', 'L2', 'L2+')
                THEN b.permission ELSE 'L0' END,
           ?,
           ?
    FROM (
        SELECT repo_id, bot_id FROM worktrees
        UNION
        SELECT repo_id, bot_id FROM workstreams
        UNION
        SELECT origin_repo_id AS repo_id, bot_id FROM bots WHERE origin_repo_id IS NOT NULL
    ) AS pairs
    JOIN bots AS b ON b.bot_id = pairs.bot_id
    JOIN repos AS r ON r.repo_id = pairs.repo_id
"""

_V13_AUDIT_ID: Final = "schema.migrate.v13"
_V13_BACKUP_SUFFIX: Final = ".v12.bak"


def _v13_postcondition_met(conn: sqlite3.Connection) -> bool:
    """v13 步骤的**后置条件**：三张表 + 四个索引 + `runs` 的新列都在，旧索引已不在。

    只查表名会把半套 schema 当成完成；索引与列一起查，残片会让这一步失败并回滚，而不是被
    推进版本号。
    """
    if not set(_V13_TABLES) <= _table_names(conn):
        return False
    indices = _index_names(conn)
    if not set(_V13_INDICES) <= indices:
        return False
    if _V13_DROPPED_INDEX in indices:
        return False
    if _V13_RUNS_COLUMN not in _table_columns(conn, "runs"):
        return False
    # 列在还不够：`ALTER TABLE` 的 REFERENCES 声明也要在（`ON DELETE SET NULL` 是契约的
    # 一半：删掉一个检出不该把运行史一起删掉）。
    return any(
        str(row[3]) == _V13_RUNS_COLUMN and str(row[2]) == "worktrees"
        for row in conn.execute("PRAGMA foreign_key_list(runs)")
    )


def _v13_backup_path(conn: sqlite3.Connection) -> Path | None:
    """v13 备份文件路径（`<state.db>.v12.bak`）；内存库没有可备份的文件，返回 `None`。"""
    row = conn.execute("PRAGMA database_list").fetchone()
    database = str(row[2]) if row is not None else ""
    if not database:
        return None
    source = Path(database)
    return source.with_name(source.name + _V13_BACKUP_SUFFIX)


def _write_v13_backup(conn: sqlite3.Connection) -> dict[str, object] | None:
    """v13 DDL 之前把库复制成 `<state.db>.v12.bak`，返回写进迁移报告的元数据。

    **first run wins**、**原子**（`.tmp` + 同目录 rename）、**0600**、**没有用户数据就不写**、
    走 SQLite 备份 API——与 v10/v11/v12 逐条相同。
    """
    target = _v13_backup_path(conn)
    if target is None or target.exists() or not _v8_has_user_data(conn):
        return None
    staging = target.with_name(target.name + ".tmp")
    staging.unlink(missing_ok=True)
    destination = sqlite3.connect(staging)
    try:
        conn.backup(destination)
    finally:
        destination.close()
    _chmod(staging, 0o600)
    staging.replace(target)
    return {
        "path": target.name,
        "size": target.stat().st_size,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
    }


def _v13_apply_object_level(conn: sqlite3.Connection) -> None:
    """按**对象**执行 DDL：每一个对象先看存在性再动，所以半套 schema 的残片会被补齐。

    这不是"重试就能过"的乐观写法：每个分支关心的都是**一个具名对象**，而 postcondition 检查的
    正是同一组名字，两条判据不会漂移。
    """
    tables = _table_names(conn)
    indices = _index_names(conn)
    columns = _table_columns(conn, "runs")
    for index, statement in enumerate(_V13_DDL):
        if index == 0 and "workspaces" in tables:
            continue
        if index == 1 and "workspace_moves" in tables:
            continue
        if index == 2 and "workspace_moves_bot_at" in indices:
            continue
        if index == 3 and "workspace_moves_run" in indices:
            continue
        if index == 4 and "bot_repo_grants" in tables:
            continue
        if index == 5 and _V13_DROPPED_INDEX not in indices:
            continue
        if index == 6 and "worktrees_repo_branch" in indices:
            continue
        if index == 7 and "worktrees_path" in indices:
            continue
        if index == 8 and _V13_RUNS_COLUMN in columns:
            continue
        conn.execute(statement)


def _v13_foreign_keys_resolve(conn: sqlite3.Connection) -> None:
    """v13 新表 / 新列的每条外键，其父表必须真实存在；否则 `IntegrityError`。

    `PRAGMA foreign_key_check` 对**空**子表什么都查不出来，所以父表存在性单独核。
    """
    tables = _table_names(conn)
    missing: list[str] = []
    for table in (*_V13_TABLES, "runs"):
        for row in conn.execute(f"PRAGMA foreign_key_list({table})"):
            parent = str(row[2])
            if parent not in tables:
                missing.append(f"{table} -> {parent}")
    if missing:
        raise sqlite3.IntegrityError(f"v13 迁移引用了不存在的表：{sorted(set(missing))}")


def _migrate_to_v13(conn: sqlite3.Connection) -> None:
    """v13（V09, issue #127）：workspace 指针 / 移动史 / 每仓库授权 / N 检出 / 运行的工作区。

    **可重入**：先看后置条件，已完成就直接返回；没完成时按对象补齐（见 `_v13_apply_object_level`）。
    v1–v12 步骤是历史、一个字符都不改。

    **原子**：自己 `BEGIN IMMEDIATE` / `COMMIT` / 失败 `ROLLBACK`。失败时库停在 v12（旧索引还在、
    新对象不在），`.v12.bak` 还原点已经先写好；错误原样抛出。

    **回填**（D7.2 step 3）：历史证明过的 `(bot, repo)` 对按 Bot 的阶梯回填授权，`granted_by`
    是 `migration:v13`。这一步与建表同一个事务：一个没有授权的 v13 库等于把所有既有检出锁死。

    **迁移报告**：成功后写一条 `audit_log`（版本、表、索引、丢掉的索引、回填数、备份
    sha256/size）；重开不再写第二条。
    """
    if _v13_postcondition_met(conn):
        return
    backup = _write_v13_backup(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        _v13_apply_object_level(conn)
        _v13_foreign_keys_resolve(conn)
        now = time.time()
        before = int(conn.execute("SELECT COUNT(*) FROM bot_repo_grants").fetchone()[0])
        conn.execute(_V13_GRANT_BACKFILL, (now, _V13_GRANTOR))
        after = int(conn.execute("SELECT COUNT(*) FROM bot_repo_grants").fetchone()[0])
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise sqlite3.IntegrityError(
                f"v13 迁移后外键校验失败：{[tuple(row) for row in violations[:3]]}"
            )
        counts = {
            table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in _V13_TABLES
        }
        conn.execute(
            "INSERT INTO audit_log (audit_id, actor, action, subject, payload_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                _V13_AUDIT_ID,
                "migration",
                "schema.migrate",
                "v12->v13",
                json.dumps(
                    {
                        "from_version": 12,
                        "to_version": 13,
                        "tables": list(_V13_TABLES),
                        "indices": list(_V13_INDICES),
                        "dropped_indices": [_V13_DROPPED_INDEX],
                        "runs_column": _V13_RUNS_COLUMN,
                        "rows": counts,
                        "grants_backfilled": after - before,
                        "backup": backup,
                    },
                    sort_keys=True,
                ),
                now,
            ),
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# v14（U21a, issue #145）：轨迹底座。只加一张 `run_inputs`——一次运行**看到**什么
# （system_prompt / 历史切片 / 工具清单与 schema 字节数 / 解析后的端点与限额 / 审批策略 /
# 工作区 / Bot 身份）按 run 存一行，只写一次。`runs` 一个字不改：运行状态会迁移，快照不会。
# 机制逐步复刻 v11/v12/v13（函数步骤、自管事务、表级可重入、写前备份 v13 库、外键校验、
# `audit_log` 报告）。只有一句 DDL，所以对象级可重入 = 表在不在。
# ---------------------------------------------------------------------------

_V14_TABLE: Final = "run_inputs"
_V14_COLUMNS: Final = ("run_id", "snapshot_json", "created_at")
_V14_DDL: Final = f"""
    CREATE TABLE {_V14_TABLE} (
        run_id        TEXT PRIMARY KEY REFERENCES runs(run_id) ON DELETE CASCADE,
        snapshot_json TEXT NOT NULL,
        created_at    REAL NOT NULL
    )
    """

_V14_AUDIT_ID: Final = "schema.migrate.v14"
_V14_BACKUP_SUFFIX: Final = ".v13.bak"


def _v14_postcondition_met(conn: sqlite3.Connection) -> bool:
    """v14 步骤的**后置条件**：表 + 三列 + 指向 `runs` 的外键都在。

    只查表名会把半套 schema 当成完成（表建出来但列缺一个，读路径会在第一次写入时炸）；
    列与外键一起查，残片会让这一步失败并回滚，而不是被推进版本号。
    """
    if _V14_TABLE not in _table_names(conn):
        return False
    if set(_V14_COLUMNS) != _table_columns(conn, _V14_TABLE):
        return False
    # 外键是契约的一半：没有它，删 run 会留下孤儿行；`ON DELETE CASCADE` 只在删除时兑现，
    # 所以这里读 `PRAGMA foreign_key_list` 而不是等一条删除来证明。
    return any(
        str(row[3]) == "run_id" and str(row[2]) == "runs" and str(row[6]).upper() == "CASCADE"
        for row in conn.execute(f"PRAGMA foreign_key_list({_V14_TABLE})")
    )


def _v14_backup_path(conn: sqlite3.Connection) -> Path | None:
    """v14 备份文件路径（`<state.db>.v13.bak`）；内存库没有可备份的文件，返回 `None`。"""
    row = conn.execute("PRAGMA database_list").fetchone()
    database = str(row[2]) if row is not None else ""
    if not database:
        return None
    source = Path(database)
    return source.with_name(source.name + _V14_BACKUP_SUFFIX)


def _write_v14_backup(conn: sqlite3.Connection) -> dict[str, object] | None:
    """v14 DDL 之前把库复制成 `<state.db>.v13.bak`，返回写进迁移报告的元数据。

    **first run wins**、**原子**（`.tmp` + 同目录 rename）、**0600**、**没有用户数据就不写**、
    走 SQLite 备份 API——与 v10/v11/v12/v13 逐条相同。
    """
    target = _v14_backup_path(conn)
    if target is None or target.exists() or not _v8_has_user_data(conn):
        return None
    staging = target.with_name(target.name + ".tmp")
    staging.unlink(missing_ok=True)
    destination = sqlite3.connect(staging)
    try:
        conn.backup(destination)
    finally:
        destination.close()
    _chmod(staging, 0o600)
    staging.replace(target)
    return {
        "path": target.name,
        "size": target.stat().st_size,
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
    }


def _v14_foreign_keys_resolve(conn: sqlite3.Connection) -> None:
    """v14 新表的每条外键，其父表必须真实存在；否则 `IntegrityError`。

    `PRAGMA foreign_key_check` 对**空**子表什么都查不出来，所以父表存在性单独核。
    """
    tables = _table_names(conn)
    missing = [
        f"{_V14_TABLE} -> {row[2]!s}"
        for row in conn.execute(f"PRAGMA foreign_key_list({_V14_TABLE})")
        if str(row[2]) not in tables
    ]
    if missing:
        raise sqlite3.IntegrityError(f"v14 迁移引用了不存在的表：{sorted(set(missing))}")


def _migrate_to_v14(conn: sqlite3.Connection) -> None:
    """v14（U21a, issue #145）：轨迹快照 `run_inputs`。

    **可重入**：先看后置条件，已完成就直接返回；没完成时表不在就建（一句 DDL 本身就是原子的，
    所以"半套表"不存在）。v1–v13 步骤是历史、一个字符都不改。

    **原子**：自己 `BEGIN IMMEDIATE` / `COMMIT` / 失败 `ROLLBACK`。失败时库停在 v13（新表不在），
    `.v13.bak` 还原点已经先写好；错误原样抛出。

    **迁移报告**：成功后写一条 `audit_log`（版本、表、列、外键、备份 sha256/size）；重开不再写
    第二条。这一步**没有回填**：历史 run 没有快照，读路径诚实地答 `input: null`（U21a §4.2），
    不编造一个"当时大概发了什么"。
    """
    if _v14_postcondition_met(conn):
        return
    backup = _write_v14_backup(conn)
    conn.execute("BEGIN IMMEDIATE")
    try:
        if _V14_TABLE not in _table_names(conn):
            conn.execute(_V14_DDL)
        _v14_foreign_keys_resolve(conn)
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise sqlite3.IntegrityError(
                f"v14 迁移后外键校验失败：{[tuple(row) for row in violations[:3]]}"
            )
        conn.execute(
            "INSERT INTO audit_log (audit_id, actor, action, subject, payload_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                _V14_AUDIT_ID,
                "migration",
                "schema.migrate",
                "v13->v14",
                json.dumps(
                    {
                        "from_version": 13,
                        "to_version": 14,
                        "tables": [_V14_TABLE],
                        "columns": list(_V14_COLUMNS),
                        "backup": backup,
                    },
                    sort_keys=True,
                ),
                time.time(),
            ),
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------------------
# 迁移（每个版本一个函数，索引即版本号；新增版本=往后 append，不改历史）
# ---------------------------------------------------------------------------

# v1：只有 repos（06-data-model §2.1）。`repo_id` 是主键，`path` 唯一（同一路径不能绑两次），
# `default_branch` / `origin_url` 允许 NULL（裸仓库的 HEAD 可能探测不到；没有 origin 是常态）。
_MIGRATIONS: Final[tuple[Migration, ...]] = (
    """
    CREATE TABLE repos (
        repo_id        TEXT PRIMARY KEY,
        path           TEXT NOT NULL UNIQUE,
        origin_url     TEXT,
        default_branch TEXT,
        added_at       REAL NOT NULL
    );
    """,
    # v2（S3.5 D2/D3）：**只加一列**，不重写任何已有 `repo_id`。`origin_hash` 允许 NULL
    # （没 origin 的行就是 NULL；它不参与主键，老行没有它不影响任何查询）。
    # 老行**不回填**：D2 理论上允许从 `origin_url` 回填，但那要在迁移里再实现一遍 URL 归一化，
    # 收益只是让"去重提示"多覆盖几条历史记录，风险是迁移本身出错。要做请单独一刀，
    # 且**只碰 `origin_hash`，不碰 `repo_id`**（D3）。
    """
    ALTER TABLE repos ADD COLUMN origin_hash TEXT;
    """,
    # v3（S6 D7）：**只加 `bots` 表，不动 `repos`**。`charter_rev` 先建列但 M1 不维护它
    # （D5：charter 正文的事实源是文件；写路径是 S22 的 charter.set）。外键照 06 §2.2：
    # Bot 随仓库删除级联（记忆目录不删，保留可审计——06 §2.2 的不变量）。
    # **S22 从未实现，这一列在 v7 被删**（#38 / U17②）：见 `_drop_bots_charter_rev`。
    """
    CREATE TABLE bots (
        bot_id      TEXT PRIMARY KEY,
        repo_id     TEXT NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
        name        TEXT NOT NULL,
        permission  TEXT NOT NULL DEFAULT 'L1',
        agent_kind  TEXT,
        charter_rev INTEGER NOT NULL DEFAULT 0,
        created_at  REAL NOT NULL,
        UNIQUE (repo_id, name)
    );
    """,
    # v4（S10 D5）：`tasks`（06 §2.3）与 `worktree_leases`（06 §2.5）一次建齐。
    # `candidate_id` 列先建、S10 恒 NULL（S11 才有值）；`trigger_key` 的唯一约束以部分
    # 索引表达（06 §2.3 不变量："同一事件的重复触发在此去重"）。
    # **两个 BUSY 后备锁**（S10 D5）：tasks 的部分唯一索引把"活跃任务每 Bot 至多一条"
    # 钉在数据层——检查-再插入的竞态即使发生在 orchestrator 的检查之后也会被这条索引拦住；
    # leases 的部分唯一索引照 06 §2.5 原文。SQLite 的部分索引 WHERE 支持任意表达式。
    """
    CREATE TABLE tasks (
        task_id      TEXT PRIMARY KEY,
        bot_id       TEXT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
        trigger      TEXT NOT NULL,
        trigger_key  TEXT,
        prompt       TEXT NOT NULL,
        base_ref     TEXT,
        state        TEXT NOT NULL,
        candidate_id TEXT,
        error_code   TEXT,
        created_at   REAL NOT NULL,
        started_at   REAL,
        ended_at     REAL
    );
    CREATE UNIQUE INDEX tasks_active_per_bot ON tasks (bot_id) WHERE state IN ('queued', 'running');
    CREATE UNIQUE INDEX tasks_trigger_key ON tasks (bot_id, trigger, trigger_key)
        WHERE trigger_key IS NOT NULL;
    CREATE TABLE worktree_leases (
        lease_id    TEXT PRIMARY KEY,
        bot_id      TEXT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
        task_id     TEXT NOT NULL UNIQUE REFERENCES tasks(task_id) ON DELETE CASCADE,
        path        TEXT NOT NULL,
        created_at  REAL NOT NULL,
        released_at REAL
    );
    CREATE UNIQUE INDEX leases_active_per_bot ON worktree_leases (bot_id) WHERE released_at IS NULL;
    """,
    # v5（S11 D7）：候选表。`task_id` UNIQUE = 一任务至多一条候选（06 §4）；
    # `branch` UNIQUE 是"候选身份"的数据级保护（ULID 前缀撞车时宁可拒绝，不静默覆盖）。
    # `repo_id` **不冗余存**：列表按 tasks→bots join 出来（06 §2.4 的字段表没有这一列）。
    # diff 全文/stat 文本不进库（06 §8）：这里的三个数字只是冗余的排序/显示快照。
    """
    CREATE TABLE candidates (
        candidate_id  TEXT PRIMARY KEY,
        task_id       TEXT NOT NULL UNIQUE REFERENCES tasks(task_id) ON DELETE CASCADE,
        branch        TEXT NOT NULL UNIQUE,
        base_sha      TEXT NOT NULL,
        head_sha      TEXT NOT NULL,
        files_changed INTEGER NOT NULL,
        insertions    INTEGER NOT NULL,
        deletions     INTEGER NOT NULL,
        review_state  TEXT NOT NULL,
        remote        TEXT,
        target        TEXT,
        created_at    REAL NOT NULL
    );
    CREATE INDEX candidates_review_created ON candidates (review_state, created_at DESC);
    """,
    # v6（S13 D2）：拒绝理由落库。只加一列，不动任何历史数据。
    """
    ALTER TABLE candidates ADD COLUMN reject_reason TEXT;
    """,
    # v7（#38 / U17②）：删掉 `bots.charter_rev` 死列。**函数式**迁移（可重入，理由见
    # `_drop_bots_charter_rev`）；历史条目一个都没改。
    _drop_bots_charter_rev,
    # v8（D01）：会话/运行时十二张表 + `tasks.thread_id`。**函数式**迁移：自管事务才能
    # 一条 DDL 失败就整体回滚（理由见 `_migrate_to_v8`）；同时备份 v7 库、写迁移报告。
    _migrate_to_v8,
    # v9（D02）：仓库领域（`repos` 八列 + 六张仓库/工作区/提交/评审表 + 十个索引 +
    # `candidates → submissions` 复制）。同样是函数式迁移：自管事务、可重入、写前备份 v8 库、
    # 外键两道校验、写迁移报告（理由见 `_migrate_to_v9`）；v8 步骤一个字符都不改。
    _migrate_to_v9,
    # v10（D03）：`bots` 重建（全局身份 + 墓碑 + 名字去重报告）+ `remote_accounts` /
    # `remote_comment_refs`。函数式迁移：事务外关外键才能重建有十二个子表的 bots；子表行数
    # 守卫 + `PRAGMA foreign_key_check` 证明历史一行没丢；写前备份 v9 库
    # （理由见 `_migrate_to_v10`）。
    _migrate_to_v10,
    # v11（D08）：模型提供商 / 模型。函数式迁移：自管事务、可重入、写前备份 v10 库、
    # 外键两道校验、写迁移报告（理由见 `_migrate_to_v11`）；只加表，不改任何历史对象。
    _migrate_to_v11,
    # v12（D09）：`bots.role`（manager / worker）。函数式迁移：自管事务、可重入、写前备份
    # v11 库、闭集 CHECK、写迁移报告（理由见 `_migrate_to_v12`）；只加一列，不重建表。
    _migrate_to_v12,
    # v13（V09, issue #127）：workspace 指针 / 移动史 / 每仓库授权 / N 检出 / 运行的工作区。
    # 函数式迁移：对象级可重入、自管事务、写前备份 v12 库、回填授权、外键两道校验、
    # 写迁移报告（理由见 `_migrate_to_v13`）。这是第一个**删掉**一个索引的步骤。
    _migrate_to_v13,
    # v14（U21a, issue #145）：轨迹快照 `run_inputs`。函数式迁移：表级可重入、自管事务、
    # 写前备份 v13 库、外键两道校验、写迁移报告（理由见 `_migrate_to_v14`）；只加一张表，
    # 没有回填（历史 run 诚实地答 `input: null`）。
    _migrate_to_v14,
)


# 读路径的列清单只写一份：`repos` 的列一变（v2 加了 `origin_hash`），四处 SELECT 一起改
# 才不会有"某处少读一列、静默变成 None"的漏洞。`_row_to_repo` 依赖这里面每一列都存在。
_COLUMNS: Final = "repo_id, path, origin_url, default_branch, added_at, origin_hash"


def state_db_path() -> Path:
    """`state.db` 的路径（**不创建**）。文件名的事实源是 `storage/paths.py`。"""
    return state_db_file()


def _connect(path: Path) -> sqlite3.Connection:
    """打开连接并把库放进已知的安全姿态。**调用方负责关闭。**

    `check_same_thread=False` + `RepositoryStore` 里的锁：网关每个请求都可能在线程池里跑，
    连接跨线程用是 sqlite3 允许的（`threadsafety=3`），但**并发**访问仍要串行化。

    **D05：比内核新的库在这里就拒绝**（`SchemaTooNewError`），而且是在 `journal_mode=WAL`
    之前——那句 PRAGMA 会改写库文件头，一个"只想看一眼"的旧内核不该留下任何痕迹。
    """
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")  # 06 §4：外键强制（本刀的表还没有外键，先立规矩）
    _refuse_newer_schema(int(conn.execute("PRAGMA user_version").fetchone()[0]))
    conn.execute("PRAGMA journal_mode=WAL")  # 读不阻塞写；单机本地库收益最大
    return conn


class SchemaTooNewError(sqlite3.DatabaseError):
    """`state.db` 的 schema 版本比这个内核认识的新：**拒绝打开**，绝不当成旧库去迁移。

    为什么必须是异常而不是"版本够高就什么都不做"：`migrate()` 只在 `user_version` **低于**
    当前版本时才有事做，所以一个未来版本的库会被**原样打开并开始读写**——旧代码按旧形状读写
    一份新形状的数据，后果是静默的数据损坏，而且没有任何日志会承认它发生过。降级不存在
    （D01 D9），唯一诚实的答案是拒绝 + 让用户升级。

    继承 `sqlite3.DatabaseError`：既有的 `except sqlite3.DatabaseError`（如
    `open_state_db` 的清理路径）不需要改；`code` 是稳定错误码（07 §1.3 非帧码表）。
    """

    code: Final = "SCHEMA_TOO_NEW"

    def __init__(self, found: int, supported: int) -> None:
        super().__init__(
            f"state.db is schema v{found} but this kernel knows v{supported};"
            " upgrade postel-studio (old code must not write a newer database)"
        )
        self.found = found
        self.supported = supported


def _refuse_newer_schema(current: int) -> None:
    """`user_version > SCHEMA_VERSION` → `SchemaTooNewError`（D05 D10 的唯一判据）。"""
    if current > SCHEMA_VERSION:
        raise SchemaTooNewError(current, SCHEMA_VERSION)


def migrate(conn: sqlite3.Connection, *, path_for_chmod: Path | None = None) -> None:
    """把库升到 `SCHEMA_VERSION`，每一步一个事务。**可重入**：版本够高就什么都不做。

    文件权限在**第一次**创建后收紧一次（`0600`）：`sqlite3.connect` 建出来的文件受 umask
    影响，可能是 `0644`；而 `state.db` 里将来会有用户仓库路径，不该让同组可读。

    **比当前版本新的库直接拒绝**（`SchemaTooNewError`，D05 D10）：没有 down-migration，
    旧代码去打开一个未来格式的库只会静默损坏它。判据在 chmod 之前，库文件因此一个字节都不动。
    """
    _refuse_newer_schema(int(conn.execute("PRAGMA user_version").fetchone()[0]))
    if path_for_chmod is not None and path_for_chmod.exists():
        _chmod(path_for_chmod, 0o600)
    current = int(conn.execute("PRAGMA user_version").fetchone()[0])
    for version in range(current, len(_MIGRATIONS)):
        step = _MIGRATIONS[version]
        with conn:  # 一个 with = 一个事务：迁移失败整体回滚，不会留下半张表
            try:
                if isinstance(step, str):
                    conn.executescript(step)
                else:  # v7+ 的 Python 迁移步骤自己保证可重入（SQLite 没有 DROP COLUMN IF EXISTS）
                    step(conn)
            except sqlite3.OperationalError as exc:
                # 内核 SIGKILL 落在 executescript（隐式 commit）与 user_version 写入之间，
                # 会让下一任连接看到「这一步的对象已在、版本号还停在这一步」。对象已存在
                # 说明这一步其实做完了：推进版本、继续下一步，而不是撞「already exists」
                # 让任务失败（CI 实测的 table candidates already exists flake）。
                # 「对象已存在」有 table / column / index 三种形状；其它错误照常抛。
                if not isinstance(step, str):
                    # 函数步骤（v7/v8）自己管事务：它抛错 = 已经 ROLLBACK 过，
                    # "对象已存在"只可能是库里有残留对象，不可能是"这一步做完了"。
                    # 在这里吞掉并推进 user_version 会把半套 schema 标成迁移完成。
                    raise
                message = str(exc).lower()
                already = (
                    "already exists" in message
                    or "duplicate column name" in message
                    or "duplicate index" in message
                )
                advanced = int(conn.execute("PRAGMA user_version").fetchone()[0])
                if not already or advanced < version:
                    raise
            # 正常迁移与「对象已在」两条路径都在这里推进版本。
            conn.execute(f"PRAGMA user_version={version + 1}")


def open_state_db(path: Path | None = None) -> sqlite3.Connection:
    """创建目录、打开（必要时创建+迁移）`state.db`，返回连接。"""
    target = path or state_db_file()
    if path is None:
        ensure_state_root()  # 0700；只在用默认位置时管，测试传入的路径由调用方负责
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
    conn = _connect(target)
    try:
        migrate(conn, path_for_chmod=target)
    except BaseException:
        conn.close()
        raise
    return conn


class RepoStore:
    """`repos` 表的读写（S3 唯一一张表）。

    只暴露两个动作：`upsert`（绑定，**重复绑定不产生第二行**）与 `list`。
    解绑（`repo.unbind`）与删除数据不在本刀范围内——09 §5「永不自动删除用户文件」的
    精神同样适用于绑定关系，且 S3 的方法清单里没有它。
    """

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._conn = open_state_db(path)
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        """这份 store 打开的库文件（只读；测试与将来的 `doctor` 要指给人看）。"""
        return state_db_path() if self._path is None else self._path

    # -- 生命周期 ----------------------------------------------------------
    def close(self) -> None:
        """关闭连接（`ContextManager` 退出时也走这里）。幂等。"""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> RepoStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- 读 -----------------------------------------------------------------
    def list(self) -> list[Repo]:
        """全部已绑定仓库，按绑定时间稳定排序（同毫秒时按 `repo_id`，保证输出确定）。"""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_COLUMNS} FROM repos ORDER BY added_at, repo_id"
            ).fetchall()
        return [_row_to_repo(row) for row in rows]

    def get(self, repo_id: str) -> Repo | None:
        """按 id 取；不存在返回 `None`（帧层翻成 `REPO_NOT_BOUND`）。"""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_COLUMNS} FROM repos WHERE repo_id = ?",
                (repo_id,),
            ).fetchone()
        return None if row is None else _row_to_repo(row)

    # -- 写 -----------------------------------------------------------------
    def upsert(self, repo: Repo) -> Repo:
        """写入一条绑定并返回**落库后的**记录。

        「同一路径不产生第二行」是验收 4。三条规则都在这里，**不要**换回单条
        `INSERT … ON CONFLICT`——见下面被推翻的方案。

        1. 按 `path`（唯一键）找一行：有就 **UPDATE**——但 **`repo_id` 不在 SET 里**（S3.5 D1）。
        2. 没有 `path` 行，但 `repo_id` 已存在（仓库被移动/改名）：**UPDATE** 那行的 `path`
           与 origin 字段；`repo_id` 同样是**身份**，不是可变字段，所以也不改。
        3. 都没有：INSERT——这是 `repo_id` **唯一**会被写入的时刻（D1 的"一次性计算"）。

        **为什么规则 1 必须去掉 `repo_id`**（06-pitfalls T26 的续集）：S3 时代这里会更新
        `repo_id`，于是"给仓库加个 remote 再重绑"就让同一行换了一个主键——`bot_id`、
        `~/.postel/bots/<旧id>/` 之类的引用全部失效。现在 `repo_id` 由**路径**决定且写后不变，
        origin 的变化只落在 `origin_url` / `origin_hash`（都是展示/识别字段）。
        """
        with self._lock, self._conn:  # `with conn` = 一个事务：UPDATE + 回读不会读到别人的中间态
            row = self._conn.execute(
                "SELECT repo_id FROM repos WHERE path = ?", (repo.path,)
            ).fetchone()
            if row is not None:
                # D1：**不更新 `repo_id`**。原 id 保留，即使调用方算出的 id 与它不同
                # （v1 时代绑定的老行，其 id 可能是 URL 哈希——D3 明确不回写）。
                self._conn.execute(
                    "UPDATE repos SET origin_url = ?, origin_hash = ?, default_branch = ?,"
                    " added_at = ? WHERE path = ?",
                    (
                        repo.origin_url,
                        repo.origin_hash,
                        repo.default_branch,
                        repo.added_at,
                        repo.path,
                    ),
                )
            elif self._conn.execute(
                "SELECT 1 FROM repos WHERE repo_id = ?", (repo.repo_id,)
            ).fetchone():
                self._conn.execute(
                    "UPDATE repos SET path = ?, origin_url = ?, origin_hash = ?,"
                    " default_branch = ?, added_at = ? WHERE repo_id = ?",
                    (
                        repo.path,
                        repo.origin_url,
                        repo.origin_hash,
                        repo.default_branch,
                        repo.added_at,
                        repo.repo_id,
                    ),
                )
            else:
                self._conn.execute(
                    "INSERT INTO repos"
                    " (repo_id, path, origin_url, default_branch, added_at, origin_hash)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        repo.repo_id,
                        repo.path,
                        repo.origin_url,
                        repo.default_branch,
                        repo.added_at,
                        repo.origin_hash,
                    ),
                )
            stored = self._conn.execute(
                f"SELECT {_COLUMNS} FROM repos WHERE path = ?",
                (repo.path,),
            ).fetchone()
        if stored is None:  # pragma: no cover - 只有 SQL 写错才走得到
            raise RuntimeError("upsert 之后读不回这一行")
        return _row_to_repo(stored)


def _row_to_repo(row: sqlite3.Row) -> Repo:
    """`sqlite3.Row` → `Repo`。类型收敛集中在这里，别处不再直接碰 Row。"""
    raw_id = str(row["repo_id"])
    raw_path = str(row["path"])
    raw_origin = row["origin_url"]
    raw_branch = row["default_branch"]
    raw_hash = row["origin_hash"]
    raw_added = row["added_at"]
    assert isinstance(raw_added, int | float) and not isinstance(raw_added, bool)
    return Repo(
        repo_id=raw_id,
        path=raw_path,
        origin_url=str(raw_origin) if isinstance(raw_origin, str) else None,
        default_branch=str(raw_branch) if isinstance(raw_branch, str) else None,
        added_at=float(raw_added),
        origin_hash=str(raw_hash) if isinstance(raw_hash, str) else None,
    )


@contextmanager
def open_store(path: Path | None = None) -> Iterator[RepoStore]:
    """`with open_store() as store:` —— 异常路径也会关连接。"""
    store = RepoStore(path)
    try:
        yield store
    finally:
        store.close()


# `bots` 的列清单只写一份（同 `_COLUMNS` 的理由：一处改、处处一致）。
# v7（#38）删掉了 `charter_rev`；v10（D03）把表重建为**全局身份**：`repo_id` 变成 legacy 提示
# `origin_repo_id`，`agent_kind` 折叠进 `provider`/`model`。`BotStore` 负责把新形状映射回 M3 的
# `Bot` 实体（D9：api/ 不在本刀范围内，仓库视图仍按 `origin_repo_id` 读）。
_BOT_COLUMNS: Final = "bot_id, origin_repo_id, name, permission, provider, created_at"

#: D04a：v10 全局身份视图的列清单（`BotIdentity`）。M3 的 `_BOT_COLUMNS` 继续服务旧实体，
#: 两者是**同一行**的两种投影——不是两张表，所以不存在漂移风险，只有"谁需要哪些列"。
#: D09（v12）追加 `role`：第二根轴，与 `permission` 并列而不是替换它（D1）。
_GLOBAL_BOT_COLUMNS: Final = (
    "bot_id, name, color, avatar_seed, provider, model, permission, approval_mode,"
    " origin_repo_id, folder_id, deleted_at, created_at, role"
)

# 07 §1.3 的 `INTERNAL`：约束被违反（预检查之后的 IntegrityError）= 代码缺陷，不是用户错误。
INTERNAL: Final = "INTERNAL"

MSG_BOT_NAME_INVALID: Final = "Bot 名字形状不合法"
MSG_BOT_NAME_TAKEN: Final = "已有同名 Bot（全局大小写不敏感唯一）"
MSG_BOT_INSERT_CONSTRAINT: Final = "Bot 写入违反数据库约束"
MSG_TOMBSTONED_IMMUTABLE: Final = "已墓碑化的 Bot 不能改名"


class BotStore:
    """`bots` 表的读写（S6 v3 新增，v10 起是全局身份表）。与 `RepoStore` 同款：自开关连接、
    一把锁串行化。

    **形状映射（D9）**：实体 `Bot` 还是 M3 的样子（`repo_id` + `agent_kind`），映射在
    `_row_to_bot` / `insert` 一处完成：

    | `Bot` 字段 | v10 列 | 说明 |
    |---|---|---|
    | `repo_id` | `origin_repo_id` | legacy 提示；没有时读成 `""`（仓库视图看不到它） |
    | `agent_kind` | `provider` | M3 API 只建得出 `None`；历史 bot 读到 `'acp-legacy'` |

    `list_for_repo` 默认排除墓碑（doc 14 §5.4：名册不含已删除的 Bot）；`get` 故意**包含**墓碑
    （渲染器/历史按 id 解析身份时必须还能拿到它）。

    `insert` 不吞 `sqlite3.IntegrityError`：重复主键 / 重名（v10 起是**全局**大小写不敏感唯一，
    `bots_name_nocase`）是**调用方**该显式处理的错，静默覆盖会让"D2 只播种一次"失去证据。
    """

    def __init__(self, path: Path | None = None) -> None:
        self._conn = open_state_db(path)
        self._lock = threading.Lock()

    def close(self) -> None:
        """关闭连接（`with` 退出时也走这里）。幂等。"""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> BotStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def list_for_repo(self, repo_id: str, *, include_deleted: bool = False) -> list[Bot]:
        """某个仓库（按 legacy `origin_repo_id`）的全部 Bot，按 `created_at, bot_id` 排序。

        `include_deleted=False`（默认）是**名册**语义：墓碑被排除（doc 14 §5.4）。要看历史里
        已删除的 Bot，用 `get`（它按 id 查、永远包含墓碑）或显式传 `include_deleted=True`。
        """
        sql = f"SELECT {_BOT_COLUMNS} FROM bots WHERE origin_repo_id = ?"
        if not include_deleted:
            sql += " AND deleted_at IS NULL"
        sql += " ORDER BY created_at, bot_id"
        with self._lock:
            rows = self._conn.execute(sql, (repo_id,)).fetchall()
        return [_row_to_bot(row) for row in rows]

    def get(self, bot_id: str) -> Bot | None:
        """按复合主键取；不存在返回 `None`（帧层翻成 `INVALID_PARAMS`，D6）。"""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_BOT_COLUMNS} FROM bots WHERE bot_id = ?", (bot_id,)
            ).fetchone()
        return None if row is None else _row_to_bot(row)

    def insert(self, bot: Bot, *, role: object = BOT_ROLE_DEFAULT.value) -> Bot:
        """插入一个新 Bot 并返回落库后的记录（成功返回入参；失败抛异常）。

        写入 `origin_repo_id = bot.repo_id`、`provider = bot.agent_kind`（D9 的映射）。`name` 的
        全局唯一由 `bots_name_nocase` 兜底——跨仓库同名是**全局撞名**，抛 `IntegrityError`。

        D09：`role` 走**额外参数**而不是 `Bot` 的字段——M3 实体不认识第二根轴（D9 的映射表不
        变），但这一行仍然要落 role。写前过 `require_bot_role`，所以没有第二条写路径能把域
        不认识的值写进 `bots.role`。
        """
        writable_role = require_bot_role(role)
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT INTO bots ({_BOT_COLUMNS}, role) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    bot.bot_id,
                    bot.repo_id,
                    bot.name,
                    bot.permission,
                    bot.agent_kind,
                    bot.created_at,
                    writable_role,
                ),
            )
        return bot

    def set_permission(self, bot_id: str, permission: str) -> Bot | None:
        """改一个 Bot 的权限并返回落库后的记录；`bot_id` 不存在返回 `None`（S8 D1）。

        只动 `permission` 一列：`bot_id` / `repo_id` / `name` 是身份；charter 正文在文件里，
        这里一个字节都不碰（D5）。"行不存在"由**调用方**翻成码——store 只认 `StateError` 的码。

        `rowcount` 在 SQLite 里是"匹配到的行数"，不是"值真的变了"：写成同一个值也返回 1。
        调用方自己在写之前挡掉 no-op（`api/bots.py` 的做法），这里不做无谓的判断。

        **D04a**：写之前过一遍 M4 的 update 闭集（`L0|L1|L2|L2+`；`L3/L4` → `NOT_SUPPORTED`，
        其它 → `INVALID_PARAMS`）。M3 的 `api/bots.py` 原本就在 handler 里挡，加在 store 只是把
        "唯一写入口"也钉住；合法值的行为一个字节没变。
        """
        writable = require_permission(permission, creating=False)
        with self._lock, self._conn:
            updated = self._conn.execute(
                "UPDATE bots SET permission = ? WHERE bot_id = ?", (writable, bot_id)
            ).rowcount
            if updated == 0:
                return None
            row = self._conn.execute(
                f"SELECT {_BOT_COLUMNS} FROM bots WHERE bot_id = ?", (bot_id,)
            ).fetchone()
        return None if row is None else _row_to_bot(row)

    def tombstone(self, bot_id: str, *, at: float | None = None) -> Bot | None:
        """**软删除**一个 Bot（doc 14 §5.2 的 `deleted` 态）：只写 `deleted_at`，不删行。

        历史（`threads`/`messages`/`runs`/`sessions` 等）仍指向这一行，所以身份必须留着——
        `get` 继续能拿到它，名册与派活读路径排除它（doc 14 §5.4）。名字**不会**因此释放：
        `bots_name_nocase` 仍然占着它，重新建同名是撞名而不是"复活"旧 id（doc 14 §5.1 第 4 条）。

        **幂等**：已经墓碑化的行保留第一次的时间戳（`WHERE deleted_at IS NULL`），不覆盖。
        返回落库后的记录；`bot_id` 不存在返回 `None`（码由调用方翻）。

        这里**只**做 tombstone（D03 的 schema 语义）。doc 14 §5.3 的"取消活跃 run / 放弃
        submissions / 释放工作区 / 写审计"是 D04 的 `bot.delete` 编排，不在 store 里假装完成。
        """
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE bots SET deleted_at = ? WHERE bot_id = ? AND deleted_at IS NULL",
                (time.time() if at is None else at, bot_id),
            )
            row = self._conn.execute(
                f"SELECT {_BOT_COLUMNS} FROM bots WHERE bot_id = ?", (bot_id,)
            ).fetchone()
        return None if row is None else _row_to_bot(row)

    # -- D04a：全局身份（v10 形状）的读写面 ---------------------------------
    #
    # 为什么在 `BotStore` 上另开一组方法而不是改 `Bot` 实体：`Bot` 是冻结的 M3 形状，`api/`、
    # `orchestrator.py`、记忆空间还在读它（D03 D9）。`BotIdentity` 是同一行的 v10 投影，
    # D04 的 `bot.list/get/create/update` 用这一组；两组方法共享同一张表，不存在第二份事实源。

    def get_global(self, bot_id: str) -> BotIdentity | None:
        """按 id 取全局身份——**包含墓碑**（渲染器/历史按 id 解析身份时必须还能拿到它）。"""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_GLOBAL_BOT_COLUMNS} FROM bots WHERE bot_id = ?", (bot_id,)
            ).fetchone()
        return None if row is None else _row_to_identity(row)

    def find_by_name(self, name: str, *, include_deleted: bool = True) -> BotIdentity | None:
        """按名字取（大小写不敏感）；`include_deleted=False` 是名册语义（墓碑不算）。

        撞名预检查必须用 `include_deleted=True`：`bots_name_nocase` 不区分墓碑，名字被删掉的
        Bot 继续占着（doc 14 §5.1 第 4 条：删掉不释放名字，重名是撞名而不是复活旧 id）。
        """
        tombstone_filter = "" if include_deleted else " AND deleted_at IS NULL"
        sql = (
            f"SELECT {_GLOBAL_BOT_COLUMNS} FROM bots"
            f" WHERE name = ? COLLATE NOCASE{tombstone_filter}"
        )
        with self._lock:
            row = self._conn.execute(sql, (name,)).fetchone()
        return None if row is None else _row_to_identity(row)

    def list_global(self, *, include_deleted: bool = False) -> list[BotIdentity]:
        """全局名册（默认排除墓碑）或历史全量（`include_deleted=True`），按创建顺序稳定排序。"""
        where = "" if include_deleted else " WHERE deleted_at IS NULL"
        sql = f"SELECT {_GLOBAL_BOT_COLUMNS} FROM bots{where} ORDER BY created_at, bot_id"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [_row_to_identity(row) for row in rows]

    def create(
        self,
        name: str,
        *,
        permission: object = "L1",
        role: object = BOT_ROLE_DEFAULT.value,
        provider: str | None = None,
        model: str | None = None,
        origin_repo_id: str | None = None,
        folder_id: str | None = None,
        avatar_seed: str | None = None,
        created_at: float | None = None,
    ) -> BotIdentity:
        """创建一个全局 Bot：发 `bot_<ULID>`、建记忆空间、落一行（D04a D1/D2）。

        **判完再写，且名字的全局唯一在写锁内预检查**（D03 Q1 的结案）：预检查与插入在同一个
        `BEGIN IMMEDIATE` 事务里，单写者语义保证两者不会交错；预检查先于记忆目录，所以撞名被拒
        时文件系统**一个字节都没动**。预检查之后的 `IntegrityError` 只可能是代码/约束缺陷，
        按 `INTERNAL` 报（不把它伪装成用户错误）。

        参数 `folder_id` / `origin_repo_id` 由调用方显式给；不存在的 FK 由数据库拒绝
        （`INTEGRITY` → `INTERNAL`），D04 在更上层把"仓库/目录不存在"翻成它自己的码。
        """
        if not isinstance(name, str) or not bot_name_ok(name):
            raise StateError(INVALID_PARAMS, MSG_BOT_NAME_INVALID)
        writable = require_permission(permission, creating=True)
        writable_role = require_bot_role(role)
        bot_id = new_bot_id()
        stamp = time.time() if created_at is None else created_at
        with self._lock:
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                clash = self._conn.execute(
                    "SELECT bot_id FROM bots WHERE name = ? COLLATE NOCASE", (name,)
                ).fetchone()
                if clash is not None:
                    raise StateError(ALREADY_EXISTS, MSG_BOT_NAME_TAKEN)
                # 目录在预检查之后、插入之前：拒绝发生在任何副作用之前；插入失败则回滚并清掉。
                ensure_memory_space_for_id(bot_id, name)
                self._conn.execute(
                    "INSERT INTO bots"
                    " (bot_id, name, permission, role, provider, model, origin_repo_id, folder_id,"
                    "  avatar_seed, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        bot_id,
                        name,
                        writable,
                        writable_role,
                        provider,
                        model,
                        origin_repo_id,
                        folder_id,
                        avatar_seed,
                        stamp,
                    ),
                )
                self._conn.commit()
            except StateError:
                self._conn.rollback()
                raise
            except sqlite3.IntegrityError as exc:
                self._conn.rollback()
                remove_memory_space_for_id(bot_id)
                raise StateError(INTERNAL, MSG_BOT_INSERT_CONSTRAINT) from exc
            except BaseException:
                self._conn.rollback()
                remove_memory_space_for_id(bot_id)
                raise
            row = self._conn.execute(
                f"SELECT {_GLOBAL_BOT_COLUMNS} FROM bots WHERE bot_id = ?", (bot_id,)
            ).fetchone()
        assert row is not None  # 刚提交的行；读不到 = 连接坏了
        return _row_to_identity(row)

    def rename(self, bot_id: str, new_name: str) -> BotIdentity | None:
        """改名（**id 不变**）：保留历史 marker 的指向，全局撞名 `ALREADY_EXISTS`。

        - 形状非法 → `INVALID_PARAMS`（先于任何写）；
        - 不存在 → `None`（码由调用方翻）；
        - 已墓碑化 → `INVALID_PARAMS`：doc 14 §5.1 要求历史里的删除 Bot 保持"它当时的样子"；
        - 同名 → 幂等返回当前行，不制造一次无意义的写。
        """
        if not isinstance(new_name, str) or not bot_name_ok(new_name):
            raise StateError(INVALID_PARAMS, MSG_BOT_NAME_INVALID)
        with self._lock, self._conn:
            row = self._conn.execute(
                f"SELECT {_GLOBAL_BOT_COLUMNS} FROM bots WHERE bot_id = ?", (bot_id,)
            ).fetchone()
            if row is None:
                return None
            current = _row_to_identity(row)
            if current.deleted:
                raise StateError(INVALID_PARAMS, MSG_TOMBSTONED_IMMUTABLE)
            if current.name == new_name:
                return current
            clash = self._conn.execute(
                "SELECT bot_id FROM bots WHERE name = ? COLLATE NOCASE AND bot_id <> ?",
                (new_name, bot_id),
            ).fetchone()
            if clash is not None:
                raise StateError(ALREADY_EXISTS, MSG_BOT_NAME_TAKEN)
            self._conn.execute("UPDATE bots SET name = ? WHERE bot_id = ?", (new_name, bot_id))
            updated = self._conn.execute(
                f"SELECT {_GLOBAL_BOT_COLUMNS} FROM bots WHERE bot_id = ?", (bot_id,)
            ).fetchone()
        assert updated is not None
        return _row_to_identity(updated)

    def restore(self, bot_id: str) -> BotIdentity | None:
        """撤销墓碑（只清 `deleted_at`，不改名、不改颜色——历史身份必须原样回来）。

        名字不会在此期间被别人占走：墓碑行仍持有 `bots_name_nocase`（D03 AC8）。幂等。
        """
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE bots SET deleted_at = NULL WHERE bot_id = ? AND deleted_at IS NOT NULL",
                (bot_id,),
            )
            row = self._conn.execute(
                f"SELECT {_GLOBAL_BOT_COLUMNS} FROM bots WHERE bot_id = ?", (bot_id,)
            ).fetchone()
        return None if row is None else _row_to_identity(row)


def _row_to_identity(row: sqlite3.Row) -> BotIdentity:
    """`sqlite3.Row` → `BotIdentity`；类型收敛集中在这里（与 `_row_to_bot` 同一纪律）。"""
    raw_created = row["created_at"]
    raw_deleted = row["deleted_at"]
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    if raw_deleted is not None:
        assert isinstance(raw_deleted, int | float) and not isinstance(raw_deleted, bool)
    return BotIdentity(
        bot_id=str(row["bot_id"]),
        name=str(row["name"]),
        permission=str(row["permission"]),
        created_at=float(raw_created),
        color=str(row["color"]),
        avatar_seed=str(row["avatar_seed"]) if isinstance(row["avatar_seed"], str) else None,
        provider=str(row["provider"]) if isinstance(row["provider"], str) else None,
        model=str(row["model"]) if isinstance(row["model"], str) else None,
        approval_mode=str(row["approval_mode"]),
        origin_repo_id=(
            str(row["origin_repo_id"]) if isinstance(row["origin_repo_id"], str) else None
        ),
        folder_id=str(row["folder_id"]) if isinstance(row["folder_id"], str) else None,
        deleted_at=float(raw_deleted) if raw_deleted is not None else None,
        role=str(row["role"]),
    )


def _row_to_bot(row: sqlite3.Row) -> Bot:
    """`sqlite3.Row` → `Bot`。类型收敛集中在这里，别处不再直接碰 Row。

    v10 的形状映射（D9）：`origin_repo_id` → `Bot.repo_id`（没有时读成 `""`——仓库/派活视图
    本来就不会遍历一个没有 origin 的 Bot，把它读成空串比抛错更符合"历史仍在、上下文已失"），
    `provider` → `Bot.agent_kind`（M3 创建的 Bot 两列都是 NULL，历史 bot 是 `'acp-legacy'`）。
    """
    raw_created = row["created_at"]
    raw_repo = row["origin_repo_id"]
    raw_agent = row["provider"]
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    return Bot(
        bot_id=str(row["bot_id"]),
        repo_id=str(raw_repo) if isinstance(raw_repo, str) else "",
        name=str(row["name"]),
        permission=str(row["permission"]),
        agent_kind=str(raw_agent) if isinstance(raw_agent, str) else None,
        created_at=float(raw_created),
    )


# `tasks` 的列清单只写一份（同 `_COLUMNS` 的理由）。
_TASK_COLUMNS: Final = (
    "task_id, bot_id, trigger, trigger_key, prompt, base_ref, state,"
    " candidate_id, error_code, created_at, started_at, ended_at"
)
# `worktree_leases` 同上。
_LEASE_COLUMNS: Final = "lease_id, bot_id, task_id, path, created_at, released_at"
#: C03 D1c：启动期回收的审计动作名（`audit_log.action`）与持久化原因。
#: 静态字符串，绝不带异常文案——审计行是给人看的面板数据，不是堆栈。
LEASE_RECLAIMED_ACTION: Final = "lease.reclaimed"
LEASE_RECLAIMED_REASON: Final = "kernel restart: the worker that held the lease is gone"


class TaskStore:
    """`tasks` 表的读写（S10 v4 新增）。锁与连接纪律同 `RepoStore` / `BotStore`。

    状态机的**唯一写入口**是 `transition`（S10 D6）：它做一次原子的
    `UPDATE ... WHERE state = <from>`，迁移表校验交给 domain（`task_transition_ok`）——
    store 不重复排布允许边，但它保证"读-判-写"三步不会被打断。
    """

    def __init__(self, path: Path | None = None) -> None:
        self._conn = open_state_db(path)
        self._lock = threading.Lock()

    def close(self) -> None:
        """关闭连接（`with` 退出时也走这里）。幂等。"""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> TaskStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def insert(self, task: Task) -> None:
        """插入一个 `queued` 任务。活跃索引撞上（`BUSY` 竞态的后备锁）抛
        `sqlite3.IntegrityError`，由调用方翻成码——store 不认识 07 §1.3。"""
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT INTO tasks ({_TASK_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    task.task_id,
                    task.bot_id,
                    task.trigger,
                    task.trigger_key,
                    task.prompt,
                    task.base_ref,
                    task.state,
                    task.candidate_id,
                    task.error_code,
                    task.created_at,
                    task.started_at,
                    task.ended_at,
                ),
            )

    def get(self, task_id: str) -> Task | None:
        """按主键取；不存在返回 `None`（帧层翻码）。"""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_TASK_COLUMNS} FROM tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
        return None if row is None else _row_to_task(row)

    def active_for_bot(self, bot_id: str) -> Task | None:
        """这个 Bot 的活跃任务（`queued` / `running`）；没有就是 `None`（`BUSY` 的判据）。"""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_TASK_COLUMNS} FROM tasks WHERE bot_id = ?"
                " AND state IN ('queued', 'running')",
                (bot_id,),
            ).fetchone()
        return None if row is None else _row_to_task(row)

    def latest_for_bot(self, bot_id: str) -> Task | None:
        """S15：这个 Bot 最近一条任务（含终态），供页面重连后恢复中断态。

        `created_at DESC, task_id DESC`：两条任务落在同一毫秒时也有确定顺序（id 作第二排序键）。
        """
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_TASK_COLUMNS} FROM tasks WHERE bot_id = ?"
                " ORDER BY created_at DESC, task_id DESC LIMIT 1",
                (bot_id,),
            ).fetchone()
        return None if row is None else _row_to_task(row)

    def transition(
        self,
        task_id: str,
        to_state: str,
        *,
        error_code: str | None = None,
        candidate_id: str | None = None,
    ) -> Task | None:
        """`current → to_state` 的一次**原子**迁移（S10 D6）。

        读出当前行 → domain 校验迁移边 → `UPDATE ... WHERE state = <当前值>`。行不存在、
        迁移非法、或 `WHERE` 没命中（竞态里别人先动了）都返回 `None`——调用方必须把
        `None` 当作"已是终态"处理，而不是重试。时间戳在这里落：`started_at` 只在
        `queued→running` 写，`ended_at` 只在进终态写，调用方不用管。

        `with self._lock, self._conn`：**必须**把连接也放进 with——sqlite3 的隐式事务
        只会由显式 commit / `with conn` 退出收尾；只拿锁不拿连接，UPDATE 开着的写事务
        会一直堵住其它连接的写（实测复现：下一个 store 的任何写都 `database is locked`）。
        """
        with self._lock, self._conn:
            row = self._conn.execute(
                f"SELECT {_TASK_COLUMNS} FROM tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            if row is None:
                return None
            task = _row_to_task(row)
            if not task_transition_ok(task.state, to_state):
                return None
            now = time.time()
            started = now if (task.state, to_state) == ("queued", "running") else task.started_at
            ended = now if to_state in TASK_TERMINAL else task.ended_at
            candidate = candidate_id if candidate_id is not None else task.candidate_id
            updated = self._conn.execute(
                "UPDATE tasks SET state = ?, error_code = ?, candidate_id = ?,"
                " started_at = ?, ended_at = ? WHERE task_id = ? AND state = ?",
                (to_state, error_code, candidate, started, ended, task_id, task.state),
            )
            if updated.rowcount == 0:  # pragma: no cover - 锁内的竞态在单进程里不可达
                return None
            row2 = self._conn.execute(
                f"SELECT {_TASK_COLUMNS} FROM tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
        return None if row2 is None else _row_to_task(row2)

    def list_page(
        self,
        *,
        repo_id: str | None = None,
        bot_id: str | None = None,
        state: str | None = None,
        before: tuple[float, str] | None = None,
        limit: int = 50,
    ) -> tuple[list[Task], bool]:
        """D07: one **keyset** page of `tasks`, newest first — the read behind `task.list`.

        Read-only and additive: no DDL, no change to any shipped method. The SQL lives here
        because the store owns the schema (the layering rule that keeps `api/` free of queries);
        the *policy* (which scopes are legal, what a bad `state` is, the page cap) stays in
        `domain/protocol.py` and the handler.

        `repo_id` scopes through the Bot that dispatched the task (`tasks` has no `repo_id` column,
        doc 18 §2.3): the same join `BotStore.list_for_repo` implies. `bot_id` scopes directly.
        Both may be given; both must be absent for an unscoped page.

        `before` is the keyset `(created_at, task_id)` of the **last row of the previous page**
        — strictly "older than this pair", which is why two tasks written in the same millisecond
        still have exactly one order (`task_id` breaks the tie, the same rule
        `latest_for_bot` uses). The returned bool is "there is at least one more row".
        """
        with self._lock:
            clauses: list[str] = []
            params: list[object] = []
            if repo_id is not None:
                clauses.append("bot_id IN (SELECT bot_id FROM bots WHERE origin_repo_id = ?)")
                params.append(repo_id)
            if bot_id is not None:
                clauses.append("bot_id = ?")
                params.append(bot_id)
            if state is not None:
                clauses.append("state = ?")
                params.append(state)
            if before is not None:
                clauses.append("(created_at < ? OR (created_at = ? AND task_id < ?))")
                params.extend((before[0], before[0], before[1]))
            where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
            # One extra row tells us whether another page exists without a second COUNT query.
            rows = self._conn.execute(
                f"SELECT {_TASK_COLUMNS} FROM tasks{where}"
                " ORDER BY created_at DESC, task_id DESC LIMIT ?",
                (*params, limit + 1),
            ).fetchall()
        tasks = [_row_to_task(row) for row in rows[:limit]]
        return tasks, len(rows) > limit

    def mark_interrupted(self) -> int:
        """内核重启的记账（S10 D7）：`queued` / `running` 全部标 `interrupted`。

        返回标掉的行数（可观测）。这是**唯一**绕开 `transition` 的写路径——重启时读-
        判-写逐行做会在锁外留窗口，而"全部标掉"本身是一条原子的批量 UPDATE，
        语义等价于对每行跑一次 `transition`（两条边都在迁移表里）。
        """
        with self._lock, self._conn:
            now = time.time()
            cursor = self._conn.execute(
                "UPDATE tasks SET state = 'interrupted', ended_at = ?"
                " WHERE state IN ('queued', 'running')",
                (now,),
            )
        return cursor.rowcount


class LeaseStore:
    """`worktree_leases` 表的读写（S10 v4 新增，06 §2.5）。

    每个任务恰好一条租约（`task_id UNIQUE`）；活跃租约每 Bot 至多一条（部分唯一索引，
    违反抛 `IntegrityError`）。租约**不**代替 orchestrator 持有路径——路径的事实源仍是
    git 与文件系统（S7 D4 的原则不变），租约回答的只是"这个 Bot 现在占用着哪个工作区"。
    """

    def __init__(self, path: Path | None = None) -> None:
        self._conn = open_state_db(path)
        self._lock = threading.Lock()

    def close(self) -> None:
        """关闭连接（`with` 退出时也走这里）。幂等。"""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> LeaseStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def insert(self, lease: WorktreeLease) -> None:
        """登记一条租约。活跃索引撞上（同 Bot 双任务竞态）抛 `IntegrityError`。"""
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT INTO worktree_leases ({_LEASE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    lease.lease_id,
                    lease.bot_id,
                    lease.task_id,
                    lease.path,
                    lease.created_at,
                    lease.released_at,
                ),
            )

    def active_for_task(self, task_id: str) -> WorktreeLease | None:
        """这个任务的**活跃**租约；已释放或没有就是 `None`（只读，观测用）。"""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_LEASE_COLUMNS} FROM worktree_leases"
                " WHERE task_id = ? AND released_at IS NULL",
                (task_id,),
            ).fetchone()
        return None if row is None else _row_to_lease(row)

    def active_for_bot(self, bot_id: str) -> WorktreeLease | None:
        """这个 Bot 的**活跃**任务租约；没有就是 `None`（只读）。

        V09（issue #127）：`worktrees.lease_run_id` 与这张表是**两个**租约命名空间，而
        `runs_active_per_bot` 与 `tasks_active_per_bot` 是两条独立的索引——同一个 Bot 完全可以
        同时有一个活跃会话 run 和一个活跃任务。这两个租约都不能同时占住同一个检出，所以
        工作区移动与 run 开始都要能问一句"这个 Bot 有活跃任务租约吗"。活跃租约每 Bot 至多一条
        （`leases_active_per_bot`），因此这里最多返回一行。
        """
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_LEASE_COLUMNS} FROM worktree_leases"
                " WHERE bot_id = ? AND released_at IS NULL"
                " ORDER BY created_at DESC LIMIT 1",
                (bot_id,),
            ).fetchone()
        return None if row is None else _row_to_lease(row)

    def release(self, task_id: str) -> bool:
        """按任务释放活跃租约（`released_at` 落当前时刻）。没有活跃租约回 `False`。"""
        with self._lock, self._conn:
            updated = self._conn.execute(
                "UPDATE worktree_leases SET released_at = ?"
                " WHERE task_id = ? AND released_at IS NULL",
                (time.time(), task_id),
            )
        return updated.rowcount > 0

    def release_orphans(self) -> list[WorktreeLease]:
        """启动期回收：释放**全部**活跃租约，返回被释放的行（C03 D1）。

        **本方法不知道谁是孤儿。** 它只回答一件事：调用者已经证明自己拥有这个状态根
        （`storage.paths.owns_state_root()` 为真，即 `kernel.lock` 里写着本进程的 pid），
        因此库里每一条 `released_at IS NULL` 的行都属于一个**已经消失的**内核——worker 线程
        随进程一起没了，`_run` 的 `finally` 没有机会跑。判据放在调用方而不是这里，是因为
        "我是不是唯一的内核"只有锁能回答，而锁是 `storage.paths` 的 IO，不该漏进 store。

        三条纪律（D1b/D1c）：

        - **与普通 `release` 完全同构**：只写 `released_at`，不删行（06 §2.5 的审计轨迹）、
          不碰工作区目录、不跑 git、不 reset 脏改动（19 §1 / D10：用户文件一个都不动）；
        - **幂等**：第二次启动时没有活跃行，一条 UPDATE 命中零行，一次审计也不写；
        - **有账**：每条回收写一行 `audit_log`（`lease.reclaimed`，id 是
          `lease.reclaimed:<lease_id>`，`INSERT OR IGNORE`），与迁移/R08 的重启记账同一形状——
          时间戳不是幂等键，id 才是。
        """
        with self._lock, self._conn:
            rows = self._conn.execute(
                f"SELECT {_LEASE_COLUMNS} FROM worktree_leases"
                " WHERE released_at IS NULL ORDER BY created_at, lease_id"
            ).fetchall()
            if not rows:
                return []
            now = time.time()
            released: list[WorktreeLease] = []
            for row in rows:
                lease = _row_to_lease(row)
                updated = self._conn.execute(
                    "UPDATE worktree_leases SET released_at = ?"
                    " WHERE lease_id = ? AND released_at IS NULL",
                    (now, lease.lease_id),
                )
                if updated.rowcount != 1:  # pragma: no cover - 锁内的竞态在单内核里不可达
                    continue
                self._conn.execute(
                    "INSERT OR IGNORE INTO audit_log"
                    " (audit_id, actor, action, subject, payload_json, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        f"{LEASE_RECLAIMED_ACTION}:{lease.lease_id}",
                        "kernel",
                        LEASE_RECLAIMED_ACTION,
                        lease.lease_id,
                        json.dumps(
                            {
                                "botId": lease.bot_id,
                                "taskId": lease.task_id,
                                "path": lease.path,
                                "reason": LEASE_RECLAIMED_REASON,
                            },
                            ensure_ascii=False,
                            sort_keys=True,
                        ),
                        now,
                    ),
                )
                released.append(
                    WorktreeLease(
                        lease_id=lease.lease_id,
                        bot_id=lease.bot_id,
                        task_id=lease.task_id,
                        path=lease.path,
                        created_at=lease.created_at,
                        released_at=now,
                    )
                )
        return released


def _row_to_task(row: sqlite3.Row) -> Task:
    """`sqlite3.Row` → `Task`。类型收敛集中在这里。"""
    raw_key = row["trigger_key"]
    raw_base = row["base_ref"]
    raw_candidate = row["candidate_id"]
    raw_error = row["error_code"]
    raw_created = row["created_at"]
    raw_started = row["started_at"]
    raw_ended = row["ended_at"]
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    return Task(
        task_id=str(row["task_id"]),
        bot_id=str(row["bot_id"]),
        trigger=str(row["trigger"]),
        trigger_key=str(raw_key) if isinstance(raw_key, str) else None,
        prompt=str(row["prompt"]),
        base_ref=str(raw_base) if isinstance(raw_base, str) else None,
        state=str(row["state"]),
        candidate_id=str(raw_candidate) if isinstance(raw_candidate, str) else None,
        error_code=str(raw_error) if isinstance(raw_error, str) else None,
        created_at=float(raw_created),
        started_at=float(raw_started) if isinstance(raw_started, int | float) else None,
        ended_at=float(raw_ended) if isinstance(raw_ended, int | float) else None,
    )


def _row_to_lease(row: sqlite3.Row) -> WorktreeLease:
    """`sqlite3.Row` → `WorktreeLease`。类型收敛集中在这里（同 `_row_to_task`）。"""
    raw_created = row["created_at"]
    raw_released = row["released_at"]
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    return WorktreeLease(
        lease_id=str(row["lease_id"]),
        bot_id=str(row["bot_id"]),
        task_id=str(row["task_id"]),
        path=str(row["path"]),
        created_at=float(raw_created),
        released_at=float(raw_released) if isinstance(raw_released, int | float) else None,
    )


# 候选的读路径列清单（同 `_COLUMNS` 的理由：只写一份）。join 查询用 `c.` 前缀，
# 由 `_candidate_join_columns()` 从这份清单生成，避免两处漂移。
_CANDIDATE_COLUMNS: Final = (
    "candidate_id, task_id, branch, base_sha, head_sha, files_changed,"
    " insertions, deletions, review_state, remote, target, created_at, reject_reason"
)


def _candidate_join_columns() -> str:
    return ", ".join(f"c.{column}" for column in _CANDIDATE_COLUMNS.split(", "))


class CandidateStore:
    """`candidates` 表的读写门面（S11，带锁）。

    与 `TaskStore` 一样：读只拿 `_lock`，写**必须** `with self._lock, self._conn`
    （T44：只拿锁会让隐式写事务永不提交，堵死其它连接）。
    """

    def __init__(self, path: Path | None = None) -> None:
        self._conn = open_state_db(path)
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return Path(self._conn.execute("PRAGMA database_list").fetchone()[2])

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> CandidateStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def insert(self, candidate: Candidate) -> None:
        """插入一行；重复 `candidate_id` / `task_id` / `branch` 抛 `IntegrityError`。"""
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO candidates ("
                f"{_CANDIDATE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    candidate.candidate_id,
                    candidate.task_id,
                    candidate.branch,
                    candidate.base_sha,
                    candidate.head_sha,
                    candidate.files_changed,
                    candidate.insertions,
                    candidate.deletions,
                    candidate.review_state,
                    candidate.remote,
                    candidate.target,
                    candidate.created_at,
                    candidate.reject_reason,
                ),
            )

    def get(self, candidate_id: str) -> Candidate | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_CANDIDATE_COLUMNS} FROM candidates WHERE candidate_id = ?",
                (candidate_id,),
            ).fetchone()
        return None if row is None else _row_to_candidate(row)

    def for_task(self, task_id: str) -> Candidate | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_CANDIDATE_COLUMNS} FROM candidates WHERE task_id = ?", (task_id,)
            ).fetchone()
        return None if row is None else _row_to_candidate(row)

    def list_for_repo(
        self,
        repo_id: str,
        *,
        review_state: str | None = None,
        task_id: str | None = None,
        limit: int = 100,
    ) -> list[Candidate]:
        """这个仓库的候选，按 `created_at DESC`（S12 收件箱按这个顺序）。

        `repo_id` 经 `tasks → bots` join 得到——候选表不冗余存 repo_id（06 §2.4）。
        `task_id` 是 S11 单条详情卡的窄读；`review_state` 是 06 §3.2 的筛选项。
        """
        sql = (
            f"SELECT {_candidate_join_columns()} FROM candidates c"
            " JOIN tasks t ON t.task_id = c.task_id"
            " JOIN bots b ON b.bot_id = t.bot_id"
            " WHERE b.origin_repo_id = ?"
        )
        params: list[object] = [repo_id]
        if review_state is not None:
            sql += " AND c.review_state = ?"
            params.append(review_state)
        if task_id is not None:
            sql += " AND c.task_id = ?"
            params.append(task_id)
        sql += " ORDER BY c.created_at DESC, c.candidate_id LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_row_to_candidate(row) for row in rows]

    def transition(
        self, candidate_id: str, target: str, *, reject_reason: str | None = None
    ) -> Candidate | None:
        """S13 D3：原子迁移 `review_state`，输掉竞态回 `None`。

        `UPDATE … WHERE review_state = <from>`：from 由内存里的当前行给出，但**真正的
        门是 WHERE**——两个 approve 同时到时只有一个 UPDATE 命中（T44：锁 + 连接必须
        一起拿，否则隐式事务不提交）。理由只在 reject 时写，随状态一起提交。
        """
        from postel_studio.domain.models import review_transition_ok

        with self._lock:
            row = self._conn.execute(
                "SELECT review_state FROM candidates WHERE candidate_id = ?", (candidate_id,)
            ).fetchone()
        if row is None:
            return None
        current = str(row["review_state"])
        if not review_transition_ok(current, target):
            return None
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "UPDATE candidates SET review_state = ?, reject_reason = ?"
                " WHERE candidate_id = ? AND review_state = ?",
                (target, reject_reason, candidate_id, current),
            )
        if cursor.rowcount == 0:
            return None  # 竞态输家：别人先改了状态
        return self.get(candidate_id)

    def discard(self, candidate_id: str) -> bool:
        """补偿删除**本 worker 刚插入**的候选（S11 D6：transition 输掉 cancel 竞态时）。

        不做通用删除 API：候选一旦被人看见就不该被内核删掉（06 §2.4：拒绝也留痕）。
        """
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "DELETE FROM candidates WHERE candidate_id = ?", (candidate_id,)
            )
        return cursor.rowcount > 0


def _row_to_candidate(row: sqlite3.Row) -> Candidate:
    """`sqlite3.Row` → `Candidate`。类型收敛集中在这里（同 `_row_to_task`）。"""
    raw_created = row["created_at"]
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    return Candidate(
        candidate_id=str(row["candidate_id"]),
        task_id=str(row["task_id"]),
        branch=str(row["branch"]),
        base_sha=str(row["base_sha"]),
        head_sha=str(row["head_sha"]),
        files_changed=int(row["files_changed"]),
        insertions=int(row["insertions"]),
        deletions=int(row["deletions"]),
        review_state=str(row["review_state"]),
        remote=str(row["remote"]) if row["remote"] is not None else None,
        target=str(row["target"]) if row["target"] is not None else None,
        created_at=float(raw_created),
        reject_reason=(str(row["reject_reason"]) if row["reject_reason"] is not None else None),
    )


# ---------------------------------------------------------------------------
# D04a · 远程账户镜像：G02 的 token-free `account.json` → v10 `remote_accounts`
#
# 为什么是"镜像"而不是"切表"：G02 的账户文件目前仍是运行期事实源（`remote/github/service.py`
# 读它），本刀只把同一份非机密元数据写进 doc 18 §3.3 的表，让 D04 的 `remote.account.list`
# 有库可读；文件**不删不改**，它是回滚材料。因此：
#
# 1. **JSON 形状是契约，不是 import**：`storage/` 不许 import `remote/`（02-layers 只向下），
#    所以这里按 G02 `GitHubAccount.from_payload` 的同一份规则独立解析，并由测试用 G02 的真实
#    `AccountStore.save` 写盘来证明两份实现没有漂移。
# 2. **token 永远不进来**：迁移只读非机密字段，`token_ref` 写的是 vault 条目名本身
#    （`github.access_token`），是 D04a D5 的契约。库里的字节不含任何秘密。
# 3. **幂等**：`account_id` 由 `(platform, login)` 确定性派生，重复启动的第二遍是 no-op；
#    `UNIQUE(platform, login)` 是最后的保险丝。
# ---------------------------------------------------------------------------

#: `remote_accounts.platform` 的 GitHub 取值。
LEGACY_GITHUB_PLATFORM: Final = "github"
#: G02 vault 里访问令牌的条目名（`security/vault.py:Vault.get` 接受的 key）。这就是 `token_ref`。
GITHUB_ACCESS_TOKEN_REF: Final = "github.access_token"
#: G02 账户文件的信封版本（`remote/github/account.py:ACCOUNT_VERSION`）。
_LEGACY_ACCOUNT_VERSION: Final = 1

# 迁移结果的状态字面量（D04/D05 按字面量断言，不按 message）。
LEGACY_ACCOUNT_ABSENT: Final = "absent"
LEGACY_ACCOUNT_DISCONNECTED: Final = "disconnected"
LEGACY_ACCOUNT_CREATED: Final = "created"
LEGACY_ACCOUNT_UPDATED: Final = "updated"
LEGACY_ACCOUNT_UNCHANGED: Final = "unchanged"


class LegacyAccountError(RuntimeError):
    """G02 账户文件不可信（坏 JSON / 版本不对 / 字段坏）——fail-closed，**不写库、不重置**。

    与 G02 `AccountStoreError` 同一裁决（G02 D7）：静默把用户登出不解释，比一条明确错误更难
    善后。消息里不带文件内容（可能含登录名以外的意外数据，05 §4.2 同理）。
    """


@dataclass(frozen=True, slots=True)
class LegacyAccountMigration:
    """一次启动迁移的结果。`status` 是闭集字面量；`detail` 只用于日志/doctor。"""

    status: str
    account_id: str | None = None
    login: str | None = None
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class RemoteAccount:
    """`remote_accounts` 的一行（**不含秘密**：`token_ref` 是 vault 条目名）。"""

    account_id: str
    platform: str
    login: str
    display_name: str | None
    avatar_url: str | None
    scopes: tuple[str, ...]
    token_ref: str
    created_at: float
    last_used_at: float | None


_REMOTE_ACCOUNT_COLUMNS: Final = (
    "account_id, platform, login, display_name, avatar_url, scopes, token_ref,"
    " created_at, last_used_at"
)
_GITHUB_LOGIN_MAX: Final = 200


def _legacy_account_id(platform: str, login: str) -> str:
    """确定性账户 id（D04a D5）：同一 `(platform, login)` 永远得到同一个 id，迁移因此幂等。

    `login` 是大小写不敏感的平台标识（GitHub 的 login 不区分大小写），所以先 `casefold` 再哈希：
    否则 `Builder` 与 `builder` 会拿到两个 id，而 `UNIQUE(platform, login)` 又会拒绝第二行，
    结果是"迁移在同一份数据上时好时坏"。行里仍存原始 login（用于展示）。
    """
    digest = hashlib.sha256(f"{platform}\x00{login.casefold()}".encode()).hexdigest()
    return f"acct_{digest[:24]}"


def _validate_legacy_account(payload: object) -> dict[str, object]:
    """严格解析 G02 `GitHubAccount.to_payload()` 的形状；任何异常都是 `LegacyAccountError`。

    规则逐条对齐 `remote/github/account.py:GitHubAccount.from_payload`（不 import，理由见
    本节开头的第 1 条）：login 非空 str；platform_id/display_name/client_id 可空但必须是 str；
    scopes 是 str 列表；auth_kind 是已知枚举；connected_at 是数值；expires_at 可空但必须是数值。
    """
    if not isinstance(payload, dict):
        raise LegacyAccountError("账户条目不是对象")
    login = payload.get("login")
    platform_id = payload.get("platform_id")
    display_name = payload.get("display_name")
    scopes = payload.get("scopes")
    auth_kind = payload.get("auth_kind")
    connected_at = payload.get("connected_at")
    expires_at = payload.get("expires_at")
    client_id = payload.get("client_id")
    if not isinstance(login, str) or not login or len(login) > _GITHUB_LOGIN_MAX:
        raise LegacyAccountError("账户条目缺少合法 login")
    if platform_id is not None and not isinstance(platform_id, str):
        raise LegacyAccountError("账户条目的 platform_id 形状不对")
    if display_name is not None and not isinstance(display_name, str):
        raise LegacyAccountError("账户条目的 display_name 形状不对")
    if not isinstance(scopes, list) or not all(isinstance(item, str) for item in scopes):
        raise LegacyAccountError("账户条目的 scopes 形状不对")
    if not isinstance(auth_kind, str) or auth_kind not in ("oauth", "pat"):
        raise LegacyAccountError("账户条目的 auth_kind 未知")
    if isinstance(connected_at, bool) or not isinstance(connected_at, int | float):
        raise LegacyAccountError("账户条目的 connected_at 形状不对")
    if expires_at is not None and (
        isinstance(expires_at, bool) or not isinstance(expires_at, int | float)
    ):
        raise LegacyAccountError("账户条目的 expires_at 形状不对")
    if client_id is not None and not isinstance(client_id, str):
        raise LegacyAccountError("账户条目的 client_id 形状不对")
    return {
        "login": login,
        "display_name": display_name or login,
        "scopes": tuple(scopes),
        "connected_at": float(connected_at),
    }


def _read_legacy_account_file(path: Path) -> dict[str, object] | None:
    """读 G02 账户文件；`None` 表示显式的"未连接"信封（不是错误）。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LegacyAccountError("账户文件不可读或不是合法 JSON；拒绝静默重置") from exc
    if not isinstance(raw, dict) or raw.get("version") != _LEGACY_ACCOUNT_VERSION:
        raise LegacyAccountError(f"账户文件信封版本不是 {_LEGACY_ACCOUNT_VERSION}；拒绝静默迁移")
    account = raw.get("account")
    if account is None:
        return None
    return _validate_legacy_account(account)


class RemoteAccountStore:
    """`remote_accounts` 的读写 + 一次性启动迁移（D04a AC8/AC9/AC10）。

    与其它 store 同款：自开连接、一把锁串行化；schema 迁移在 `open_state_db` 里完成（v10，
    本刀**不**改 schema）。
    """

    def __init__(self, path: Path | None = None) -> None:
        self._conn = open_state_db(path)
        self._lock = threading.Lock()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> RemoteAccountStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def get(self, account_id: str) -> RemoteAccount | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_REMOTE_ACCOUNT_COLUMNS} FROM remote_accounts WHERE account_id = ?",
                (account_id,),
            ).fetchone()
        return None if row is None else _row_to_remote_account(row)

    def find(self, platform: str, login: str) -> RemoteAccount | None:
        """按 `(platform, login)` 取——大小写不敏感，因为 GitHub login 本身不区分大小写。"""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_REMOTE_ACCOUNT_COLUMNS} FROM remote_accounts"
                " WHERE platform = ? AND login = ? COLLATE NOCASE",
                (platform, login),
            ).fetchone()
        return None if row is None else _row_to_remote_account(row)

    def list(self) -> list[RemoteAccount]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_REMOTE_ACCOUNT_COLUMNS} FROM remote_accounts"
                " ORDER BY platform, login COLLATE NOCASE"
            ).fetchall()
        return [_row_to_remote_account(row) for row in rows]

    def migrate_legacy_github_account(self, account_file: Path) -> LegacyAccountMigration:
        """把 G02 的 `account.json` 镜像进 `remote_accounts`（幂等；文件不动）。

        - 文件不存在 → `absent`（新装/从未连接；不是错误）；
        - 信封里 `account: null` → `disconnected`（**不删**既有行：断开连接是 D04 的 RPC，
          迁移不替用户做决定）；
        - 坏文件 → `LegacyAccountError`，**一行不写**（G02 D7 的 fail-closed）；
        - 已有同一 `(platform, login)` → 字段相同是 `unchanged`，不同则 `updated`；
        - 否则 `created`。`token_ref` 永远是 vault 条目名，令牌字节不经过这个函数。
        """
        path = Path(account_file)
        if not path.is_file():
            return LegacyAccountMigration(status=LEGACY_ACCOUNT_ABSENT)
        account = _read_legacy_account_file(path)
        if account is None:
            return LegacyAccountMigration(
                status=LEGACY_ACCOUNT_DISCONNECTED, detail="信封里没有账户"
            )
        login = str(account["login"])
        display_name = str(account["display_name"])
        scopes = account["scopes"]
        assert isinstance(scopes, tuple)
        scopes_json = json.dumps(
            list(scopes), ensure_ascii=False, separators=(",", ":"), sort_keys=False
        )
        raw_connected_at = account["connected_at"]
        assert isinstance(raw_connected_at, int | float) and not isinstance(raw_connected_at, bool)
        connected_at = float(raw_connected_at)
        account_id = _legacy_account_id(LEGACY_GITHUB_PLATFORM, login)
        with self._lock, self._conn:
            row = self._conn.execute(
                f"SELECT {_REMOTE_ACCOUNT_COLUMNS} FROM remote_accounts"
                " WHERE platform = ? AND login = ? COLLATE NOCASE",
                (LEGACY_GITHUB_PLATFORM, login),
            ).fetchone()
            if row is not None:
                existing = _row_to_remote_account(row)
                same = (
                    existing.display_name == display_name
                    and existing.scopes == tuple(scopes)
                    and existing.token_ref == GITHUB_ACCESS_TOKEN_REF
                    and existing.created_at == connected_at
                )
                if same:
                    return LegacyAccountMigration(
                        status=LEGACY_ACCOUNT_UNCHANGED,
                        account_id=existing.account_id,
                        login=existing.login,
                    )
                # 不重写 `account_id`：它是 `remote_comment_refs.account_id` 的父键，身份一旦
                # 落库就稳定（与 Bot id 同一条纪律——opaque 且永不重用）。
                self._conn.execute(
                    "UPDATE remote_accounts"
                    " SET display_name = ?, scopes = ?, token_ref = ?, created_at = ?"
                    " WHERE account_id = ?",
                    (
                        display_name,
                        scopes_json,
                        GITHUB_ACCESS_TOKEN_REF,
                        connected_at,
                        existing.account_id,
                    ),
                )
                return LegacyAccountMigration(
                    status=LEGACY_ACCOUNT_UPDATED,
                    account_id=existing.account_id,
                    login=existing.login,
                )
            self._conn.execute(
                f"INSERT INTO remote_accounts ({_REMOTE_ACCOUNT_COLUMNS})"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    account_id,
                    LEGACY_GITHUB_PLATFORM,
                    login,
                    display_name,
                    None,  # avatar_url：token-free JSON 里没有
                    scopes_json,
                    GITHUB_ACCESS_TOKEN_REF,
                    connected_at,
                    None,  # last_used_at：迁移不能凭空造一次"使用"
                ),
            )
        return LegacyAccountMigration(
            status=LEGACY_ACCOUNT_CREATED, account_id=account_id, login=login
        )


def _row_to_remote_account(row: sqlite3.Row) -> RemoteAccount:
    """`sqlite3.Row` → `RemoteAccount`；`scopes` 列是 JSON 数组文本（坏数据退化为空元组）。"""
    raw_created = row["created_at"]
    raw_used = row["last_used_at"]
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    if raw_used is not None:
        assert isinstance(raw_used, int | float) and not isinstance(raw_used, bool)
    raw_scopes = row["scopes"]
    scopes: tuple[str, ...] = ()
    if isinstance(raw_scopes, str):
        try:
            parsed = json.loads(raw_scopes)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            scopes = tuple(item for item in parsed if isinstance(item, str))
    return RemoteAccount(
        account_id=str(row["account_id"]),
        platform=str(row["platform"]),
        login=str(row["login"]),
        display_name=str(row["display_name"]) if isinstance(row["display_name"], str) else None,
        avatar_url=str(row["avatar_url"]) if isinstance(row["avatar_url"], str) else None,
        scopes=scopes,
        token_ref=str(row["token_ref"]),
        created_at=float(raw_created),
        last_used_at=float(raw_used) if raw_used is not None else None,
    )


# ---------------------------------------------------------------------------
# D04a · 评审轮次的写边界（doc 18 §3.2 amendment / D04a D6）
#
# `review_rounds.state` 与 `review_decisions.decision` 在 DB 层没有 CHECK（D02 D3：迁移不是
# 发明枚举的地方）。D04a 把闭集放进 `domain/state.py`，并由这个 store 做**写时校验**：
# 非法值在 INSERT 之前就被 `INVALID_PARAMS` 拒绝；轮次迁移、单次决策、`state='decided'` 与
# `decision/finished_at` 的跨列一致性也在这里守。V04 的评审流程与 D04 的 `review.decide`
# RPC 调这里（或至少调同一组 domain 判定），不另造词汇表。
# ---------------------------------------------------------------------------

#: 决策行的 id 前缀（与 `bot_` 同级：opaque、永不重用）。调用方可以自己给 round_id；
#: 决策 id 由本 store 发，因为 `review_decisions` 没有外部可见的"创建决策"入参。
DECISION_ID_PREFIX: Final = "dec_"

_ROUND_COLUMNS: Final = (
    "round_id, submission_id, round_no, state, reviewer_bot_id, started_at, finished_at, decision"
)
_REVIEW_DECISION_COLUMNS: Final = "decision_id, round_id, decision, body, decided_by, created_at"

MSG_ROUND_STATE_INVALID: Final = "评审轮次状态不合法"
MSG_ROUND_TRANSITION_INVALID: Final = "评审轮次状态迁移不合法"
MSG_ROUND_NOT_FOUND: Final = "评审轮次不存在"
MSG_ROUND_EXISTS: Final = "评审轮次已存在"
MSG_ROUND_SUBMISSION_MISSING: Final = "提交不存在"
MSG_ROUND_ALREADY_DECIDED: Final = "评审轮次已经决策"
MSG_DECISION_INVALID: Final = "评审结论不合法"
MSG_DECISION_AUTHOR_INVALID: Final = "决策人不能为空"


@dataclass(frozen=True, slots=True)
class ReviewRound:
    """`review_rounds` 的一行。`decision`/`finished_at` 只在 `state='decided'` 时有值。"""

    round_id: str
    submission_id: str
    round_no: int
    state: str
    reviewer_bot_id: str | None
    started_at: float | None
    finished_at: float | None
    decision: str | None


@dataclass(frozen=True, slots=True)
class ReviewDecisionRecord:
    """`review_decisions` 的一行（一次决策的审计痕迹，附在轮次上）。"""

    decision_id: str
    round_id: str
    decision: str
    body: str | None
    decided_by: str
    created_at: float


class ReviewStore:
    """`review_rounds` / `review_decisions` 的最小写边界（D04a AC11）。

    只有"开轮次 / 决策 / 放弃"三个动作：轮次上限（10）、`MAIN_MOVED` 的过期轮、
    submission 状态迁移与事件都是 V04/D04 的流程，不在 store 里假装完成。
    """

    def __init__(self, path: Path | None = None) -> None:
        self._conn = open_state_db(path)
        self._lock = threading.Lock()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> ReviewStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def get_round(self, round_id: str) -> ReviewRound | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_ROUND_COLUMNS} FROM review_rounds WHERE round_id = ?", (round_id,)
            ).fetchone()
        return None if row is None else _row_to_review_round(row)

    def list_rounds(self, submission_id: str) -> list[ReviewRound]:
        """一条提交的全部轮次，按 `round_no` 升序（评审页面按它渲染时间线）。"""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_ROUND_COLUMNS} FROM review_rounds WHERE submission_id = ?"
                " ORDER BY round_no",
                (submission_id,),
            ).fetchall()
        return [_row_to_review_round(row) for row in rows]

    def open_round(
        self,
        round_id: str,
        submission_id: str,
        *,
        round_no: int = 1,
        reviewer_bot_id: str | None = None,
        started_at: float | None = None,
    ) -> ReviewRound:
        """开一个 `state='open'` 的轮次（doc 19 §3：round 1 在提交时开）。

        非法入参（`round_no < 1`、空 id）→ `INVALID_PARAMS`；轮次 id 或
        `(submission_id, round_no)` 已存在 → `ALREADY_EXISTS`；提交不存在 → `INVALID_PARAMS`。
        全部预检查在插入之前，失败不留行。
        """
        if not isinstance(round_id, str) or not round_id:
            raise StateError(INVALID_PARAMS, "round id 不能为空")
        if not isinstance(submission_id, str) or not submission_id:
            raise StateError(INVALID_PARAMS, "submission id 不能为空")
        if isinstance(round_no, bool) or not isinstance(round_no, int) or round_no < 1:
            raise StateError(INVALID_PARAMS, "round_no 必须是 >=1 的整数")
        state_code = review_round_consistency_error_code("open", None)
        assert state_code is None  # 常量自检：`open` 是合法初始态
        stamp = time.time() if started_at is None else started_at
        with self._lock, self._conn:
            if (
                self._conn.execute(
                    "SELECT 1 FROM review_rounds WHERE round_id = ?", (round_id,)
                ).fetchone()
                is not None
            ):
                raise StateError(ALREADY_EXISTS, MSG_ROUND_EXISTS)
            if (
                self._conn.execute(
                    "SELECT 1 FROM review_rounds WHERE submission_id = ? AND round_no = ?",
                    (submission_id, round_no),
                ).fetchone()
                is not None
            ):
                raise StateError(ALREADY_EXISTS, MSG_ROUND_EXISTS)
            if (
                self._conn.execute(
                    "SELECT 1 FROM submissions WHERE submission_id = ?", (submission_id,)
                ).fetchone()
                is None
            ):
                raise StateError(INVALID_PARAMS, MSG_ROUND_SUBMISSION_MISSING)
            self._conn.execute(
                f"INSERT INTO review_rounds ({_ROUND_COLUMNS})"
                " VALUES (?, ?, ?, 'open', ?, ?, NULL, NULL)",
                (round_id, submission_id, round_no, reviewer_bot_id, stamp),
            )
            row = self._conn.execute(
                f"SELECT {_ROUND_COLUMNS} FROM review_rounds WHERE round_id = ?", (round_id,)
            ).fetchone()
        assert row is not None
        return _row_to_review_round(row)

    def decide(
        self,
        round_id: str,
        decision: str,
        *,
        decided_by: str,
        body: str | None = None,
        at: float | None = None,
    ) -> ReviewRound:
        """记录决策：`open → decided` + 一条 `review_decisions` 行（同一事务）。

        - 非法 `decision` → `INVALID_PARAMS`（闭集来自 `domain/state.py`）；
        - 轮次不存在 / 非 `open`（已决策 / 已放弃）→ `INVALID_PARAMS`；
        - 已有一条决策行 → `INVALID_PARAMS`（一轮只能决策一次）；
        - `decided_by` 为空 → `INVALID_PARAMS`。失败时两行都不写。
        """
        decision_code = review_decision_error_code(decision)
        if decision_code is not None:
            raise StateError(decision_code, MSG_DECISION_INVALID)
        if not isinstance(decided_by, str) or not decided_by.strip():
            raise StateError(INVALID_PARAMS, MSG_DECISION_AUTHOR_INVALID)
        stamp = time.time() if at is None else at
        decision_id = DECISION_ID_PREFIX + new_bot_id()[len("bot_") :]
        with self._lock, self._conn:
            row = self._conn.execute(
                f"SELECT {_ROUND_COLUMNS} FROM review_rounds WHERE round_id = ?", (round_id,)
            ).fetchone()
            if row is None:
                raise StateError(INVALID_PARAMS, MSG_ROUND_NOT_FOUND)
            current = _row_to_review_round(row)
            if not review_round_transition_ok(current.state, "decided"):
                raise StateError(INVALID_PARAMS, MSG_ROUND_TRANSITION_INVALID)
            if (
                self._conn.execute(
                    "SELECT 1 FROM review_decisions WHERE round_id = ?", (round_id,)
                ).fetchone()
                is not None
            ):
                raise StateError(INVALID_PARAMS, MSG_ROUND_ALREADY_DECIDED)
            self._conn.execute(
                f"INSERT INTO review_decisions ({_REVIEW_DECISION_COLUMNS})"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (decision_id, round_id, decision, body, decided_by, stamp),
            )
            self._conn.execute(
                "UPDATE review_rounds SET state = 'decided', decision = ?, finished_at = ?"
                " WHERE round_id = ? AND state = 'open'",
                (decision, stamp, round_id),
            )
            updated = self._conn.execute(
                f"SELECT {_ROUND_COLUMNS} FROM review_rounds WHERE round_id = ?", (round_id,)
            ).fetchone()
        assert updated is not None
        return _row_to_review_round(updated)

    def abandon_round(self, round_id: str, *, at: float | None = None) -> ReviewRound:
        """`open → abandoned`（提交被放弃/合并、而轮次尚未决策时）。已放弃是幂等的。"""
        stamp = time.time() if at is None else at
        with self._lock, self._conn:
            row = self._conn.execute(
                f"SELECT {_ROUND_COLUMNS} FROM review_rounds WHERE round_id = ?", (round_id,)
            ).fetchone()
            if row is None:
                raise StateError(INVALID_PARAMS, MSG_ROUND_NOT_FOUND)
            current = _row_to_review_round(row)
            if current.state == "abandoned":
                return current
            if not review_round_transition_ok(current.state, "abandoned"):
                raise StateError(INVALID_PARAMS, MSG_ROUND_TRANSITION_INVALID)
            self._conn.execute(
                "UPDATE review_rounds SET state = 'abandoned', finished_at = ?"
                " WHERE round_id = ? AND state = 'open'",
                (stamp, round_id),
            )
            updated = self._conn.execute(
                f"SELECT {_ROUND_COLUMNS} FROM review_rounds WHERE round_id = ?", (round_id,)
            ).fetchone()
        assert updated is not None
        return _row_to_review_round(updated)

    def list_decisions(self, round_id: str) -> list[ReviewDecisionRecord]:
        """一轮的决策行（正常 0 或 1 条；历史坏数据也不在这里清洗）。"""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_REVIEW_DECISION_COLUMNS} FROM review_decisions WHERE round_id = ?"
                " ORDER BY created_at, decision_id",
                (round_id,),
            ).fetchall()
        return [_row_to_review_decision(row) for row in rows]


def _row_to_review_round(row: sqlite3.Row) -> ReviewRound:
    raw_no = row["round_no"]
    assert isinstance(raw_no, int) and not isinstance(raw_no, bool)
    raw_started = row["started_at"]
    raw_finished = row["finished_at"]
    if raw_started is not None:
        assert isinstance(raw_started, int | float) and not isinstance(raw_started, bool)
    if raw_finished is not None:
        assert isinstance(raw_finished, int | float) and not isinstance(raw_finished, bool)
    return ReviewRound(
        round_id=str(row["round_id"]),
        submission_id=str(row["submission_id"]),
        round_no=int(raw_no),
        state=str(row["state"]),
        reviewer_bot_id=(
            str(row["reviewer_bot_id"]) if isinstance(row["reviewer_bot_id"], str) else None
        ),
        started_at=float(raw_started) if raw_started is not None else None,
        finished_at=float(raw_finished) if raw_finished is not None else None,
        decision=str(row["decision"]) if isinstance(row["decision"], str) else None,
    )


def _row_to_review_decision(row: sqlite3.Row) -> ReviewDecisionRecord:
    raw_created = row["created_at"]
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    return ReviewDecisionRecord(
        decision_id=str(row["decision_id"]),
        round_id=str(row["round_id"]),
        decision=str(row["decision"]),
        body=str(row["body"]) if isinstance(row["body"], str) else None,
        decided_by=str(row["decided_by"]),
        created_at=float(raw_created),
    )


# ---------------------------------------------------------------------------
# D08 · 模型提供商 / 模型（schema v11，issue #124）
#
# 这一层只做**行读写**：校验（id / URL / 协议 / 枚举 / JSON 形状）在 `domain/providers.py`，
# 密钥在 `security/vault.py`，编排在 `provider_service.py`。表里永远没有明文密钥：
# `api_key_ref` 是 vault 条目名。`reasoning` / `input_types` 用标准库 `json` 存文本——
# 它们是随模型行一起读写的短小有序值列表，不假设 SQLite 编了 JSON1。
# ---------------------------------------------------------------------------

_PROVIDER_COLUMNS: Final = (
    "provider_id, display_name, protocol, base_url, api_key_ref, created_at, updated_at"
)
_PROVIDER_MODEL_COLUMNS: Final = (
    "provider_id, model_id, display_name, context_window, max_output_tokens,"
    " input_types, reasoning, created_at"
)


@dataclass(frozen=True, slots=True)
class Provider:
    """`providers` 的一行。`api_key_ref` 是 vault 条目名，**不是**密钥。"""

    provider_id: str
    display_name: str
    protocol: str
    base_url: str
    api_key_ref: str
    created_at: float
    updated_at: float


@dataclass(frozen=True, slots=True)
class ProviderModel:
    """`provider_models` 的一行。`reasoning` 是**有序**的 `(档位, API 参数值)` 对。"""

    provider_id: str
    model_id: str
    display_name: str | None
    context_window: int | None
    max_output_tokens: int | None
    input_types: tuple[str, ...]
    reasoning: tuple[tuple[str, str], ...] | None
    created_at: float


def _encode_input_types(values: tuple[str, ...]) -> str:
    return json.dumps(list(values), ensure_ascii=False, separators=(",", ":"))


def _decode_input_types(raw: object) -> tuple[str, ...]:
    """坏 JSON 不是"清理数据"的理由：读成空元组会让页面显示"没有输入类型"，宁可保持原样。"""
    if not isinstance(raw, str):
        return ()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return ()
    if not isinstance(parsed, list):
        return ()
    return tuple(item for item in parsed if isinstance(item, str))


def _encode_reasoning(pairs: tuple[tuple[str, str], ...] | None) -> str | None:
    if pairs is None:
        return None
    return json.dumps(
        [{"level": level, "apiValue": value} for level, value in pairs],
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _decode_reasoning(raw: object) -> tuple[tuple[str, str], ...] | None:
    if not isinstance(raw, str):
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, list):
        return None
    pairs: list[tuple[str, str]] = []
    for item in parsed:
        if not isinstance(item, dict):
            return None
        level = item.get("level")
        value = item.get("apiValue")
        if not isinstance(level, str) or not isinstance(value, str):
            return None
        pairs.append((level, value))
    return tuple(pairs)


def _row_to_provider(row: sqlite3.Row) -> Provider:
    raw_created = row["created_at"]
    raw_updated = row["updated_at"]
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    assert isinstance(raw_updated, int | float) and not isinstance(raw_updated, bool)
    return Provider(
        provider_id=str(row["provider_id"]),
        display_name=str(row["display_name"]),
        protocol=str(row["protocol"]),
        base_url=str(row["base_url"]),
        api_key_ref=str(row["api_key_ref"]),
        created_at=float(raw_created),
        updated_at=float(raw_updated),
    )


def _row_to_provider_model(row: sqlite3.Row) -> ProviderModel:
    raw_context = row["context_window"]
    raw_output = row["max_output_tokens"]
    if raw_context is not None:
        assert isinstance(raw_context, int) and not isinstance(raw_context, bool)
    if raw_output is not None:
        assert isinstance(raw_output, int) and not isinstance(raw_output, bool)
    raw_created = row["created_at"]
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    return ProviderModel(
        provider_id=str(row["provider_id"]),
        model_id=str(row["model_id"]),
        display_name=str(row["display_name"]) if isinstance(row["display_name"], str) else None,
        context_window=int(raw_context) if raw_context is not None else None,
        max_output_tokens=int(raw_output) if raw_output is not None else None,
        input_types=_decode_input_types(row["input_types"]),
        reasoning=_decode_reasoning(row["reasoning"]),
        created_at=float(raw_created),
    )


class ProviderStore:
    """`providers` / `provider_models` 的读写（D08）。与其它 store 同款：自开连接、一把锁。

    schema 由 `open_state_db` 迁移到 v11；写操作各自一个事务（`with self._conn`）。行校验不
    在这里：store 只保证"写进去的字符串就是读出来的字符串"，调用方负责合法值。
    """

    def __init__(self, path: Path | None = None) -> None:
        self._conn = open_state_db(path)
        self._lock = threading.Lock()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> ProviderStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- providers -----------------------------------------------------------------------------
    def list_providers(self) -> list[Provider]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_PROVIDER_COLUMNS} FROM providers ORDER BY created_at, provider_id"
            ).fetchall()
        return [_row_to_provider(row) for row in rows]

    def get_provider(self, provider_id: str) -> Provider | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_PROVIDER_COLUMNS} FROM providers WHERE provider_id = ?",
                (provider_id,),
            ).fetchone()
        return None if row is None else _row_to_provider(row)

    def insert_provider(self, provider: Provider) -> Provider:
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT INTO providers ({_PROVIDER_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    provider.provider_id,
                    provider.display_name,
                    provider.protocol,
                    provider.base_url,
                    provider.api_key_ref,
                    provider.created_at,
                    provider.updated_at,
                ),
            )
        return provider

    def update_provider(self, provider: Provider) -> None:
        """整行重写（值全部来自调用方已经合并好的行）。返回行数由调用方用 `get` 复核。"""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE providers SET display_name = ?, protocol = ?, base_url = ?,"
                " api_key_ref = ?, updated_at = ? WHERE provider_id = ?",
                (
                    provider.display_name,
                    provider.protocol,
                    provider.base_url,
                    provider.api_key_ref,
                    provider.updated_at,
                    provider.provider_id,
                ),
            )

    def delete_provider(self, provider_id: str) -> bool:
        """删一行；`provider_models` 由 `ON DELETE CASCADE` 一起走（不在 Python 里循环）。"""
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "DELETE FROM providers WHERE provider_id = ?", (provider_id,)
            )
        return cursor.rowcount > 0

    # -- models --------------------------------------------------------------------------------
    def list_models(self, provider_id: str | None = None) -> list[ProviderModel]:
        with self._lock:
            if provider_id is None:
                rows = self._conn.execute(
                    f"SELECT {_PROVIDER_MODEL_COLUMNS} FROM provider_models"
                    " ORDER BY provider_id, model_id"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    f"SELECT {_PROVIDER_MODEL_COLUMNS} FROM provider_models"
                    " WHERE provider_id = ? ORDER BY model_id",
                    (provider_id,),
                ).fetchall()
        return [_row_to_provider_model(row) for row in rows]

    def get_model(self, provider_id: str, model_id: str) -> ProviderModel | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_PROVIDER_MODEL_COLUMNS} FROM provider_models"
                " WHERE provider_id = ? AND model_id = ?",
                (provider_id, model_id),
            ).fetchone()
        return None if row is None else _row_to_provider_model(row)

    def insert_model(self, model: ProviderModel) -> ProviderModel:
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT INTO provider_models ({_PROVIDER_MODEL_COLUMNS})"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    model.provider_id,
                    model.model_id,
                    model.display_name,
                    model.context_window,
                    model.max_output_tokens,
                    _encode_input_types(model.input_types),
                    _encode_reasoning(model.reasoning),
                    model.created_at,
                ),
            )
        return model

    def update_model(self, model: ProviderModel) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE provider_models SET display_name = ?, context_window = ?,"
                " max_output_tokens = ?, input_types = ?, reasoning = ?"
                " WHERE provider_id = ? AND model_id = ?",
                (
                    model.display_name,
                    model.context_window,
                    model.max_output_tokens,
                    _encode_input_types(model.input_types),
                    _encode_reasoning(model.reasoning),
                    model.provider_id,
                    model.model_id,
                ),
            )

    def delete_model(self, provider_id: str, model_id: str) -> bool:
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "DELETE FROM provider_models WHERE provider_id = ? AND model_id = ?",
                (provider_id, model_id),
            )
        return cursor.rowcount > 0


# ---------------------------------------------------------------------------
# U22 · 导入智能体：「行最后」的插入口
# ---------------------------------------------------------------------------
#
# 为什么是模块函数而不是 `BotStore` 的第 N 个方法：导入的顺序是「先建记忆空间、把 charter
# 写进去，**最后**才落行」（规格 U22 D4）。`BotStore.create` 自己发 id、自己建目录，用不上；
# 而把方法塞进 `BotStore` 又会让后面所有符号的行号在代码地图里整体漂移。这个入口只被
# `api/import_rpc.py` 调用（一次人工导入 = 一次调用），所以开一条**短连接**、用
# `BEGIN IMMEDIATE` 把撞名预检查与插入放在同一个写事务里就够了，不需要再维护一把长驻锁。

MSG_IMPORT_ID_INVALID: Final = "导入的 Bot id 形状不合法"
MSG_IMPORT_APPROVAL_INVALID: Final = "approval_mode 只能是 never / auto / ask"


def insert_global_bot(
    bot_id: str,
    name: str,
    *,
    permission: object = "L1",
    role: object = BOT_ROLE_DEFAULT.value,
    approval_mode: str = "ask",
    created_at: float | None = None,
    path: Path | None = None,
) -> BotIdentity:
    """插入一条**已经定好 id** 的全局 Bot 行（U22）；记忆空间由调用方在调用前建好。

    与 :meth:`BotStore.create` 的三条语义相同：入参闭集校验、写锁内的**全局撞名预检查**、
    冲突/约束失败一律回滚且**不碰文件系统**。区别只有两条：id 是调用方用
    `domain.state.new_bot_id` 发的；记忆空间（含 charter）由调用方先写好——所以这一行落下
    时，Bot 已经是完整的，失败则行与目录都不会留下（规格 U22 §2 D4）。
    """
    from postel_studio.domain.state import is_global_bot_id

    if not isinstance(bot_id, str) or not is_global_bot_id(bot_id):
        raise StateError(INVALID_PARAMS, MSG_IMPORT_ID_INVALID)
    if not isinstance(name, str) or not bot_name_ok(name):
        raise StateError(INVALID_PARAMS, MSG_BOT_NAME_INVALID)
    if approval_mode not in {"never", "auto", "ask"}:
        raise StateError(INVALID_PARAMS, MSG_IMPORT_APPROVAL_INVALID)
    writable = require_permission(permission, creating=True)
    writable_role = require_bot_role(role)
    stamp = time.time() if created_at is None else created_at
    conn = open_state_db(path)
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
            clash = conn.execute(
                "SELECT bot_id FROM bots WHERE name = ? COLLATE NOCASE", (name,)
            ).fetchone()
            if clash is not None:
                raise StateError(ALREADY_EXISTS, MSG_BOT_NAME_TAKEN)
            conn.execute(
                "INSERT INTO bots"
                " (bot_id, name, origin_repo_id, permission, role, approval_mode, created_at)"
                " VALUES (?, ?, NULL, ?, ?, ?, ?)",
                (bot_id, name, writable, writable_role, approval_mode, stamp),
            )
            conn.commit()
        except StateError:
            conn.rollback()
            raise
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            raise StateError(INTERNAL, MSG_BOT_INSERT_CONSTRAINT) from exc
        except BaseException:
            conn.rollback()
            raise
        row = conn.execute(
            f"SELECT {_GLOBAL_BOT_COLUMNS} FROM bots WHERE bot_id = ?", (bot_id,)
        ).fetchone()
    finally:
        conn.close()
    assert row is not None  # 刚提交的行；读不到 = 连接坏了
    return _row_to_identity(row)
