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
from pathlib import Path
from typing import Final

from postel_studio.domain.models import (
    TASK_TERMINAL,
    Bot,
    Candidate,
    Repo,
    Task,
    WorktreeLease,
    task_transition_ok,
)
from postel_studio.storage.paths import _chmod, ensure_state_root, state_db_file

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
# D01 Q2 的裁决：v8 步骤是历史、**不再编辑**；v9 往后追加（D03 = v10，M4 终版 = 10）。
SCHEMA_VERSION: Final = 10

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
    """
    if not set(_V9_TABLES) <= _table_names(conn):
        return False
    if not set(_V9_INDICES) <= _index_names(conn):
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
    """
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")  # 06 §4：外键强制（本刀的表还没有外键，先立规矩）
    conn.execute("PRAGMA journal_mode=WAL")  # 读不阻塞写；单机本地库收益最大
    return conn


def migrate(conn: sqlite3.Connection, *, path_for_chmod: Path | None = None) -> None:
    """把库升到 `SCHEMA_VERSION`，每一步一个事务。**可重入**：版本够高就什么都不做。

    文件权限在**第一次**创建后收紧一次（`0600`）：`sqlite3.connect` 建出来的文件受 umask
    影响，可能是 `0644`；而 `state.db` 里将来会有用户仓库路径，不该让同组可读。
    """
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

    def insert(self, bot: Bot) -> Bot:
        """插入一个新 Bot 并返回落库后的记录（成功返回入参；失败抛异常）。

        写入 `origin_repo_id = bot.repo_id`、`provider = bot.agent_kind`（D9 的映射）。`name` 的
        全局唯一由 `bots_name_nocase` 兜底——跨仓库同名是**全局撞名**，抛 `IntegrityError`。
        """
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT INTO bots ({_BOT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    bot.bot_id,
                    bot.repo_id,
                    bot.name,
                    bot.permission,
                    bot.agent_kind,
                    bot.created_at,
                ),
            )
        return bot

    def set_permission(self, bot_id: str, permission: str) -> Bot | None:
        """改一个 Bot 的权限并返回落库后的记录；`bot_id` 不存在返回 `None`（S8 D1）。

        只动 `permission` 一列：`bot_id` / `repo_id` / `name` 是身份；charter 正文在文件里，
        这里一个字节都不碰（D5）。"行不存在"由**调用方**翻成码——store 不认识 07 §1.3。

        `rowcount` 在 SQLite 里是"匹配到的行数"，不是"值真的变了"：写成同一个值也返回 1。
        调用方自己在写之前挡掉 no-op（`api/bots.py` 的做法），这里不做无谓的判断。
        """
        with self._lock, self._conn:
            updated = self._conn.execute(
                "UPDATE bots SET permission = ? WHERE bot_id = ?", (permission, bot_id)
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

    def release(self, task_id: str) -> bool:
        """按任务释放活跃租约（`released_at` 落当前时刻）。没有活跃租约回 `False`。"""
        with self._lock, self._conn:
            updated = self._conn.execute(
                "UPDATE worktree_leases SET released_at = ?"
                " WHERE task_id = ? AND released_at IS NULL",
                (time.time(), task_id),
            )
        return updated.rowcount > 0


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
