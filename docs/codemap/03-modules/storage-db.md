# 03 · storage-db — `src/postel_studio/storage/db.py`

> 层 L0（**碰磁盘**）· 2157 行 · 上游：[模块索引](README.md) · 相关：[06-data-model §2.1/§7](../../design/06-data-model.md) · [05-security §4.1](../../design/05-security.md) · [18-schema-v8 §3.1/§4/§6](../../design/18-schema-v8.md)

## 职责

内核的本地状态库 `state.db`：连接、**schema 版本与迁移**、v7 的业务表读写——
`repos`（S3）、`bots`（S6）、`tasks` 与 `worktree_leases`（S10）、`candidates`（S11）——
**v8（D01）新增的会话/运行时十二张表**（`bot_folders` / `chat_groups` /
`chat_group_members` / `threads` / `messages` / `runs` / `events` / `approvals` /
`tool_calls` / `sessions` / `usage` / `audit_log`）——以及 **v9（D02）的仓库域**：
`repos` 的八列远程/评审策略 + `worktrees` / `workstreams` / `submissions` /
`review_rounds` / `review_comments` / `review_decisions`——以及 **v10（D03）的全局身份与远程**：
`bots` 重建成全局身份（`origin_repo_id` / `folder_id` / `color` / `avatar_seed` / `provider` /
`model` / `approval_mode` / `deleted_at` 墓碑 + 大小写不敏感全局唯一名）与 `remote_accounts` /
`remote_comment_refs`。

- **只写在状态根**（`~/.postel/state.db`，`POSTEL_HOME` 覆盖）。**绝不**写进用户仓库（S3 禁止事项）。
- S10 的 `tasks.candidate_id` 列**先建、恒 NULL**（S11 才有值）——建表时就把列占住，S11 不用再迁移。
- v8 的十二张表由 D01 一次建齐（doc 18 §3.1）；v9 的仓库域由 D02 追加（doc 18
  §2.1/§2.3/§3.2 + doc 19 的状态机）；v10 由 D03 追加（doc 18 §2.2/§3.3）：`bots` 是**重建**，
  不是新建——它有十二张子表，重建必须在事务外关外键（见下面的 v10 小节）。
- 用**标准库 `sqlite3`**，不引入 ORM / 迁移框架（S3 DoD：不新增依赖）。

文件名的事实源在 `storage/paths.py:31/67`（`STATE_DB_FILE` / `state_db_file()`），本模块只是消费者。
迁移备份文件名（`state.db.v7.bak` / `state.db.v8.bak` / `state.db.v9.bak`）由本模块自己的
`_V8_BACKUP_SUFFIX` / `_V9_BACKUP_SUFFIX` / `_V10_BACKUP_SUFFIX` 拼出——它们是迁移产物，
不属于状态根布局。

## 符号表

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `SCHEMA_VERSION` | 100 | `12`（v1 = S3 初始 … v7 = #38 删 `bots.charter_rev`、v8 = D01 会话/运行时、v9 = D02 仓库领域、v10 = D03 全局身份、v11 = D08 providers、**v12 = D09 `bots.role`**） | `migrate`、`diagnostics`、`storage/backup`、测试 |
| `Migration`（type alias） | 69 | 迁移步骤类型：历史版本是 SQL 字符串；需要自管事务/可重入的版本（v7/v8）是函数 | 内部、测试 |
| `_drop_bots_charter_rev(conn)` | 107 | **v7**：可重入的**表重建**删掉 `bots.charter_rev`（`CREATE bots_v7` + 显式列 `INSERT … SELECT` + `DROP TABLE` + `RENAME`；`PRAGMA foreign_keys=OFF` 在**事务外**，否则 `tasks.bot_id` 的 `ON DELETE CASCADE` 会把子行删光；COMMIT 前 `PRAGMA foreign_key_check`；列已不在 → 直接返回） | `_MIGRATIONS` |
| `_V8_TABLES` | 179 | v8 十二张表名（**唯一清单**：可重入判断、外键校验、`foreign_key_check` 全从它派生） | `_v8_postcondition_met`、`_migrate_to_v8` |
| `_V8_INDICES` | 194 | v8 的七个索引名（同上，只写一份） | 同上 |
| `_V8_DDL` | 206 | 建表/建索引的 DDL 元组（**一条语句一项**：`executescript` 执行前会隐式 commit，事务内只能逐条 `execute`） | `_migrate_to_v8` |
| `_V8_AUDIT_ID` / `_V8_BACKUP_SUFFIX` / `_USER_DATA_TABLES` | 326/327/330 | 迁移报告行 id / 备份后缀 `.v7.bak` / 判断"有没有值得备份的用户数据"的五张 v7 表 | `_write_v8_backup`、`_migrate_to_v8` |
| `_table_names()` / `_index_names()` / `_table_columns()` | 333/340/347 | `sqlite_master` / `PRAGMA table_info` 的三只小读口（表名只能来自本模块常量） | `_v8_*`、`_migrate_to_v8` |
| `_v8_postcondition_met(conn)` | 387 | **可重入判据**：十二表 + 七索引 + `tasks.thread_id` 全在 → 本步直接返回（SIGKILL 落在 DDL 提交与版本写入之间时靠它） | `_migrate_to_v8` |
| `_v8_has_user_data(conn)` | 401 | v7 里有没有用户数据（没有就不写 `.bak`：全新库留备份只是垃圾文件） | `_write_v8_backup` |
| `_v8_backup_path(conn)` | 416 | `<state.db>.v7.bak` 的路径；内存库返回 `None` | `_write_v8_backup` |
| `_write_v8_backup(conn)` | 426 | **D7**：SQLite 备份 API 复制 v7 库到 `.v7.bak.tmp` → `0600` → rename；**已存在不覆盖**（first run wins：崩溃重跑时覆盖会拿已迁移的库替掉唯一还原点） | `_migrate_to_v8` |
| `_v8_foreign_keys_resolve(conn)` | 459 | **D8**：每条 FK 的父表必须存在。`PRAGMA foreign_key_check` 对空子表是**空操作**（实测父表缺失也返回零行），所以"父表忘了建"只能自己核 | `_migrate_to_v8` |
| `_migrate_to_v8(conn)` | 477 | **v8**：函数式迁移（自管 `BEGIN IMMEDIATE` / `COMMIT` / 失败 `ROLLBACK`）：建十二表七索引 + `tasks.thread_id`、校验外键、写 `audit_log` 迁移报告；失败整体回滚，库停在 v7 | `_MIGRATIONS` |
| `_COLUMNS` | 2158 | 读路径的列清单（**只写一份**，四处 SELECT 共用） | `list` / `get` / `upsert` |
| `state_db_path()` | 2161 | `state.db` 的路径（不创建） | `RepoStore.path`、测试 |
| `_connect(path)` | 2166 | 打开连接 + `row_factory` + `foreign_keys=ON` + `journal_mode=WAL`；**D05 起先拒绝比内核新的 schema**（`SchemaTooNewError`，在 WAL PRAGMA 之前） | `open_state_db` |
| `SchemaTooNewError` | 2183 | **D05**：`user_version > SCHEMA_VERSION` 的库拒绝打开（`code = "SCHEMA_TOO_NEW"`，继承 `sqlite3.DatabaseError`） | `_connect` / `migrate`、CLI 的 stderr、`tests/test_backup_restore.py` |
| `migrate(conn, *, path_for_chmod)` | 2212 | 按 `PRAGMA user_version` 逐版升级，每版一个事务；SQL 步骤走 `executescript`、函数步骤直接调用；顺手收紧 `0600`；**S17 幂等兜底只对 SQL 步骤生效**：函数步骤自管事务，抛错即已回滚，吞掉它会把半套 schema 标成迁移完成（D01 起）；**D05 起先拒绝新 schema**（判据在 chmod 之前，库一个字节不动） | `open_state_db` |
| `open_state_db(path=None)` | 2257 | 建目录 → 打开 → 迁移；失败关连接再抛 | `RepoStore` |
| `RepoStore` | 2273 | `repos` 表的读写门面（带锁） | `api/app.py`、`api/repository.py` |
| `RepoStore.__init__(path=None)` | 2197 | 打开库；`path=None` 表示用状态根 | `app.create_app` |
| `RepoStore.path`（property） | 1516 | 这份 store 打开的库文件路径（只读） | 测试 |
| `RepoStore.close()` / `RepoStore.__enter__()` / `RepoStore.__exit__()` | 1502/1507/1510 | 关闭；`with` 支持 | 测试、server 收场 |
| `RepoStore.list()` | 2304 | 全部仓库，`ORDER BY added_at, repo_id`（**输出确定**） | `repo.list` |
| `RepoStore.get(repo_id)` | 2312 | 按 id 取，没有给 `None` | `repo.get`（S4 入口） |
| `RepoStore.upsert(repo)` | 2322 | 绑定写库：同路径**不产生第二行**，且**不改写已有 `repo_id`**；返回落库后的记录 | `repo.bind` |
| `_row_to_repo(row)` | 2394 | `sqlite3.Row` → `Repo`，类型收敛只在这一处 | 内部 |
| `open_store(path=None)` | 2414 | `with` 版工厂（异常路径也关连接） | 暂无生产调用方（测试与将来的 CLI） |
| `_BOT_COLUMNS` | 2427 | `bots` 的列清单（同 `_COLUMNS` 的理由：只写一份）。v7 起不含 `charter_rev`；**v10 起是全局身份形状**（`origin_repo_id` / `provider`，没有 `repo_id` / `agent_kind`） | `BotStore` |
| `BotStore` | 2446 | `bots` 表的读写门面（带锁，v10 起是全局身份表）：M3 面 `list_for_repo` / `get` / `insert` / `set_permission` / `tombstone`，**D04a 全局面** `create` / `get_global` / `find_by_name` / `list_global` / `rename` / `restore`；`_row_to_bot` 映射回 M3 `Bot`，`_row_to_identity` 给出 v10 的 `BotIdentity`（D9 / D04a） | `api/app.py`、`api/bots.py`、D04 |
| `BotStore.list_for_repo(repo_id, *, include_deleted=False)` | 2480 | 某仓库（按 legacy `origin_repo_id`）的 Bot，默认**排除墓碑**（doc 14 §5.4），`ORDER BY created_at, bot_id` | `bot.list` |
| `BotStore.get(bot_id)` | 2312 | 按主键取（**包含墓碑**：渲染器/历史按 id 解析身份），没有给 `None` | `memory.charter.get`、`orchestrator._channel_for` |
| `_V12_TABLES` / `_V12_COLUMNS` / `_V12_DDL` / `_V12_AUDIT_ID` / `_V12_BACKUP_SUFFIX` | 1480-1489 | **D09**：`ALTER TABLE bots ADD COLUMN role TEXT NOT NULL DEFAULT 'worker' CHECK (role IN ('manager','worker'))`；只加一列、不重建表 | `_migrate_to_v12`、测试 |
| `_v12_postcondition_met` / `_write_v12_backup` / `_migrate_to_v12` | 1492/1508/1538 | **v12**：函数式迁移（自管事务、可重入、写前备份 `.v11.bak`、闭集 CHECK、一条 `schema.migrate.v12` 报告） | `_MIGRATIONS` |
| `BotStore.insert(bot, *, role=…)` | 2502 | 插入一行：`repo_id`→`origin_repo_id`、`agent_kind`→`provider`；**D09** 的 `role` 是额外参数（M3 实体不携带第二根轴），写前过 `require_bot_role`；重复主键 / 全局重名（`bots_name_nocase`）抛 `IntegrityError`（**不静默覆盖**） | `api/bots.py:create`（S8 起；S6 的播种已删） |
| `BotStore.set_permission(bot_id, permission)` | 2528 | **S8**：只改 `permission` 一列并回读；行不存在 → `None`（码由调用方翻） | `bot.set_permission` |
| `BotStore.tombstone(bot_id, *, at=None)` | 2553 | **D03**：软删除（只写 `deleted_at`，幂等，第一次时间戳胜出）；行与历史保留，名册排除、名字不释放 | D04 的 `bot.delete`（本刀只做 schema 语义） |
| `insert_global_bot(bot_id, name, …)` | 4214 | **U22**：`bots` 的第三个写入口（**行最后**的导入）：调用方先发 id、先写记忆空间与 charter；这里在 `BEGIN IMMEDIATE` 里做全局撞名预检查 + 插入，短连接、失败回滚、不碰文件系统 | `api/import_rpc.py`（`bot.import`） |
| `_row_to_bot(row)` | 2764 | `sqlite3.Row` → `Bot`（类型收敛只在这一处）：`origin_repo_id`→`repo_id`、`provider`→`agent_kind` | 内部 |
| `TaskStore` | 2798 | **S10**：`tasks` 表的读写门面（带锁）：`insert` / `get` / `active_for_bot` / `latest_for_bot` / `transition` / `mark_interrupted` | `orchestrator.py`、`api/app.py` |
| `TaskStore.insert(task)` | 2502 | 插入 queued 行；撞 `tasks_active_per_bot` 索引抛 `IntegrityError`（BUSY 的**数据级后备锁**，D5） | `orchestrator.dispatch` |
| `TaskStore.get(task_id)` | 2312 | 按主键取，没有给 `None` | `orchestrator.status` / `cancel` / `_finish` |
| `TaskStore.active_for_bot(bot_id)` | 2851 | 该 Bot 的活跃任务（`state IN ('queued','running')`），没有给 `None` | `orchestrator.dispatch` 的 BUSY 预检 |
| `TaskStore.latest_for_bot(bot_id)` | 2861 | **S15 D8**：该 Bot 最近一条任务（含终态），`ORDER BY created_at DESC, task_id DESC LIMIT 1`；页面重连恢复中断态 | `orchestrator.latest` |
| `TaskStore.transition(task_id, state, error_code=None)` | 2874 | **唯一的迁移入口**（D6）：`UPDATE … WHERE state=<from>` 原子完成，竞态输家拿 `None`；非法迁移直接 `ValueError`（状态机是表的守卫，先于 SQL） | `orchestrator` 全部状态变化 |
| `TaskStore.mark_interrupted()` | 2968 | **S10 D7**：把库里遗留的活跃任务（queued + running）标 `interrupted`；返回行数。构造 `Orchestrator` 时调一次 | `Orchestrator.__init__`（重启记账） |
| `LEASE_RECLAIMED_ACTION` / `LEASE_RECLAIMED_REASON` | 2012/2013 | **C03**：启动期回收的审计动作名 `lease.reclaimed` 与持久化原因（静态串，绝不带异常文案） | `LeaseStore.release_orphans`、`orchestrator` |
| `LeaseStore` | 2985 | **S10**：`worktree_leases` 表的读写门面：`insert` / `active_for_task` / `release` / `release_orphans` | `orchestrator._run`、`Orchestrator.__init__` |
| `LeaseStore.insert(lease)` | 2502 | 插入租约；撞 `leases_active_per_bot` 索引抛 `IntegrityError`（每 Bot 活跃租约唯一） | `orchestrator._insert_lease` |
| `LeaseStore.active_for_task(task_id)` | 3023 | 只读：这个任务的租约还活跃吗（测试轮询用） | `orchestrator`、测试 |
| `LeaseStore.release(task_id)` | 3051 | `released_at = now`（只对活跃行）；返回是否真的释放了 | `orchestrator._run` 的 `finally` |
| `LeaseStore.release_orphans()` | 3061 | **C03 D1**：启动期释放**全部**活跃租约并逐条写 `lease.reclaimed` 审计行；幂等（第二次零行零审计）。**它不知道谁是孤儿**——"我拥有内核锁"由调用方证明，判据在 `storage.paths.owns_state_root()` | `Orchestrator.__init__`（锁在手时） |
| `_row_to_task(row)` / `_row_to_lease(row)` | 2282/2308 | `sqlite3.Row` → `Task` / `WorktreeLease`（类型收敛只在这一处） | 内部 |
| `_CANDIDATE_COLUMNS` / `_candidate_join_columns()` | 2325/2331 | 候选的列清单 + join 版（同 `_COLUMNS` 的理由：只写一份） | `CandidateStore` |
| `CandidateStore` | 3185 | `candidates` 表的读写门面（S11，带锁） | `api/app.py`、`orchestrator` |
| `CandidateStore.insert(candidate)` | 2502 | 插入候选；重复 `candidate_id` / `task_id` / `branch` 抛 `IntegrityError` | `orchestrator._run` |
| `CandidateStore.get(candidate_id)` | 2312 | 按主键取，没有给 `None` | `candidate.get` |
| `CandidateStore.for_task(task_id)` | 3241 | 一个任务的候选（`task_id UNIQUE`） | `candidate.get` |
| `CandidateStore.list_for_repo(repo_id, …)` | 2480 | 某仓库的候选，`tasks → bots` join 出 `repo_id`；`ORDER BY created_at DESC` | `candidate.list` |
| `CandidateStore.transition(candidate_id, target, …)` | 2874 | **S13 D3**：原子迁移 `review_state`（`UPDATE … WHERE review_state=<from>`），竞态输家回 `None` | `review.*` |
| `CandidateStore.discard(candidate_id)` | 3310 | 只补偿删**本 worker 刚插入**的行（不做通用删除 API） | `orchestrator._run` |
| `_row_to_candidate(row)` | 3322 | `sqlite3.Row` → `Candidate`（类型收敛只在这一处） | 内部 |
| `_V9_TABLES` | 546 | v9 六张表名（**唯一清单**：可重入判断、外键校验、`foreign_key_check` 全从它派生） | `_v9_postcondition_met`、`_migrate_to_v9` |
| `_V9_INDICES` | 555 | v9 的十个索引名（同上，只写一份；含两条部分唯一索引与候选一对一） | 同上 |
| `_V9_REPOS_COLUMNS` | 572 | `repos` 在 v9 补的八列（doc 18 §2.1；后置条件的一部分） | `_v9_postcondition_met`、`_migrate_to_v9` |
| `_V9_REPOS_DDL` | 583 | `ALTER TABLE repos ADD COLUMN` 八条（只加列不重建；老行吃默认值） | `_migrate_to_v9` |
| `_V9_TABLE_DDL` | 601 | v9 六张表的 DDL（一条语句一项；含 worktree lease 耦合 CHECK 与状态闭集） | `_migrate_to_v9` |
| `_V9_INDEX_DDL` | 688 | v9 十个索引的 `CREATE` 语句（唯一性写成**具名**唯一索引） | `_migrate_to_v9` |
| `_V9_AUDIT_ID` / `_V9_BACKUP_SUFFIX` | 674/675 | 迁移报告行 id `schema.migrate.v9` / 备份后缀 `.v8.bak` | `_write_v9_backup`、`_migrate_to_v9` |
| `_V9_CANDIDATE_STATE_MAP` | 716 | doc 18 §2.3 + M3 实有 `REVIEW_STATES` 的**并集**映射（未知值 → `abandoned` 并记进报告） | `_V9_CANDIDATE_COPY_SQL`、`_v9_copy_candidates` |
| `_V9_CANDIDATE_COPY_SQL` | 728 | 候选复制 SQL；CASE 分支由映射表生成（一份事实源） | `_v9_copy_candidates` |
| `_v9_postcondition_met(conn)` | 744 | **可重入判据**：六表 + 十索引 + `repos` 八列全在 → 本步直接返回 | `_migrate_to_v9` |
| `_v9_backup_path(conn)` | 769 | `<state.db>.v8.bak` 的路径；内存库返回 `None` | `_write_v9_backup` |
| `_write_v9_backup(conn)` | 779 | v9 写前备份（复用 v8 的 D7 纪律：SQLite 备份 API、`.tmp`+rename、`0600`、已存在不覆盖、无用户数据不写） | `_migrate_to_v9` |
| `_v9_foreign_keys_resolve(conn)` | 809 | 结构校验：v9 每条 FK 的父表必须存在（`foreign_key_check` 对空子表是空操作） | `_migrate_to_v9` |
| `_v9_copy_candidates(conn)` | 826 | doc 18 §2.3：`candidates → submissions` 复制 + **不丢行**计数守卫 + 报告摘要（`copied`/`by_state`/`unmapped`） | `_migrate_to_v9` |
| `_migrate_to_v9(conn)` | 846 | **v9**：函数式迁移（自管 `BEGIN IMMEDIATE`/`COMMIT`/失败 `ROLLBACK`）：`repos` 八列 + 六表 + 十索引 + 候选复制 + 外键两道校验 + `audit_log` 报告；失败整体回滚，库停在 v8 | `_MIGRATIONS` |
| `_V10_TABLES` | 923 | v10 两张远程/身份表名（唯一清单：可重入判断、外键校验从它派生） | `_v10_postcondition_met`、`_migrate_to_v10` |
| `_V10_INDICES` | 928 | v10 的七个索引名（bots 全局名/墓碑/legacy 读路径 + 远程账号唯一对/评论 id/会话 lookup） | `_v10_postcondition_met`、`_migrate_to_v10` |
| `_V10_BOTS_COLUMNS` / `_V9_BOTS_LEGACY_COLUMNS` | 894/908 | doc 18 §2.2 的完整列集 / v9 旧列（`repo_id`、`agent_kind`）：后置条件要求"新列全在且旧列已不在" | `_v10_postcondition_met` |
| `_V10_BOTS_DDL` | 958 | 全局身份表的重建 DDL（12 列 + `approval_mode` 闭集 CHECK） | `_v10_rebuild_bots` |
| `_V10_REMOTE_DDL` | 980 | doc 18 §3.3 的两张表 DDL（`token_ref` 是 vault 引用，不是密钥） | `_migrate_to_v10` |
| `_V10_BOTS_INDEX_DDL` / `_V10_REMOTE_INDEX_DDL` | 967/972 | 七个索引的 `CREATE`（唯一性一律具名） | `_migrate_to_v10` |
| `_V10_BOT_CHILD_TABLES` | 1029 | 十二张直接引用 `bots(bot_id)` 的子表（重建前后逐表数行 = FK 存活守卫） | `_v10_bot_child_counts` |
| `_V10_AUDIT_ID` / `_V10_BACKUP_SUFFIX` | 998/999 | 迁移报告行 id `schema.migrate.v10` / 备份后缀 `.v9.bak` | `_write_v10_backup`、`_migrate_to_v10` |
| `_v10_postcondition_met(conn)` | 1053 | **可重入判据**：两表 + 七索引在，且 `bots` 新列全在、旧列已不在 | `_migrate_to_v10` |
| `_v10_backup_path(conn)` | 1070 | `<state.db>.v9.bak` 的路径；内存库返回 `None` | `_write_v10_backup` |
| `_write_v10_backup(conn)` | 1080 | v10 写前备份（复刻 v8/v9：SQLite 备份 API、`.tmp`+rename、`0600`、已存在不覆盖、无用户数据不写） | `_migrate_to_v10` |
| `_v10_bot_child_counts(conn)` | 1111 | 每张 bots 子表的行数（表名只来自 `_V10_BOT_CHILD_TABLES`） | `_migrate_to_v10` |
| `_v10_plan_bots(conn)` | 1119 | 读 v9 `bots`，按 `created_at, bot_id` 去重命名（`casefold`）、折叠 `agent_kind`、产出落库计划与报告清单 | `_v10_rebuild_bots` |
| `_v10_rebuild_bots(conn)` | 1169 | **表重建**：`CREATE bots_v10` → 显式列复制 → `DROP TABLE bots` → `RENAME` → 建索引（调用方必须已在事务外关外键） | `_migrate_to_v10` |
| `_v10_foreign_keys_resolve(conn)` | 1193 | 结构校验：`bots` 与 v10 新表每条 FK 的父表必须存在（`foreign_key_check` 对空子表是空操作） | `_migrate_to_v10` |
| `_migrate_to_v10(conn)` | 1211 | **v10**：函数式迁移（事务外关外键 + 自管 `BEGIN IMMEDIATE`/`COMMIT`/失败 `ROLLBACK`）：重建 `bots` + 两表 + 七索引 + 子表行数守卫 + 两道外键校验 + `audit_log` 报告；失败整体回滚，库停在 v9 | `_MIGRATIONS` |
| `_MIGRATIONS` | 2031 | 迁移步骤元组，**索引 = 版本号**，只往后 append（v8 起新版本一律追加，不改历史） | `migrate` |
| `_GLOBAL_BOT_COLUMNS` / `INTERNAL` | 1660/1666 | D04a：`BotIdentity` 的列清单（12 列）/ 07 §1.3 的 `INTERNAL`（预检查后的约束违规 = 缺陷，不是用户错误） | `BotStore` 全局面 |
| `BotStore.get_global(bot_id)` | 2582 | 按 id 取 v10 身份，**包含墓碑** | D04、渲染器身份解析 |
| `BotStore.find_by_name(name, *, include_deleted=True)` | 2590 | 全局大小写不敏感名字查找；默认包含墓碑（撞名预检查必须看到被删名字） | `create` / `rename` 预检查、D04 |
| `BotStore.list_global(*, include_deleted=False)` | 2605 | 全局名册（默认排除墓碑）/ 历史全量，`ORDER BY created_at, bot_id` | D04 的 `bot.list` |
| `BotStore.create(name, *, permission="L1", …)` | 2613 | **D04a D1/D2**：发 `bot_<ULID>` → 写锁内全局撞名预检查（`ALREADY_EXISTS`）→ 记忆目录 → INSERT；权限走 M4 create 闭集；预检查之后的 `IntegrityError` 报 `INTERNAL` | D04 的 `bot.create`（M3 handler 暂未切换） |
| `BotStore.rename(bot_id, new_name)` | 2688 | **D04a D3**：改名保 id（历史 marker 不变）；全局撞名 `ALREADY_EXISTS`；墓碑 `INVALID_PARAMS`；同名幂等 | D04 的 `bot.update` |
| `BotStore.restore(bot_id)` | 2722 | **D04a D3**：只清 `deleted_at`（不改名/颜色）；名字因墓碑仍占着唯一索引而不会冲突；幂等 | D04 的 `bot.restore` |
| `_row_to_identity(row)` | 2738 | `sqlite3.Row` → `BotIdentity`（v10 12 列的类型收敛） | 内部 |
| `LEGACY_GITHUB_PLATFORM` / `GITHUB_ACCESS_TOKEN_REF` / `LEGACY_ACCOUNT_*` | 2436/2438/2443 | **D04a D5**：`github` / vault 条目名 `github.access_token` / 迁移结果闭集字面量 | `RemoteAccountStore`、D04/G02 后续切片 |
| `LegacyAccountError` / `LegacyAccountMigration` | 2450/2459 | 坏文件 fail-closed（不写库、不重置）/ 一次迁移的结果（`absent`/`disconnected`/`created`/`updated`/`unchanged`） | 启动迁移调用方 |
| `RemoteAccount` | 3393 | `remote_accounts` 一行（**不含秘密**，`token_ref` 是 vault 条目名） | D04 的 `remote.account.list` |
| `_legacy_account_id(platform, login)` / `_validate_legacy_account(payload)` / `_read_legacy_account_file(path)` | 2490/2501/2544 | 确定性账户 id（幂等）/ 与 G02 `from_payload` 同规则的严格解析 / 信封读取（`None` = 显式未连接） | `migrate_legacy_github_account` |
| `RemoteAccountStore` | 3482 | `remote_accounts` 读写门面 + 启动迁移（自开连接、一把锁） | D04、G02 后续切片 |
| `RemoteAccountStore.migrate_legacy_github_account(account_file)` | 3529 | **D04a AC8/AC9**：G02 token-free JSON → 一行镜像（幂等；token 字节不经过；文件不动；坏文件 `LegacyAccountError` 且一行不写） | D04 的启动装配（本刀不改 `api/`/`remote/`） |
| `_row_to_remote_account(row)` | 3617 | `sqlite3.Row` → `RemoteAccount`（`scopes` JSON → tuple） | 内部 |
| `DECISION_ID_PREFIX` / `_ROUND_COLUMNS` / `_REVIEW_DECISION_COLUMNS` | 2734/2736/2739 | 决策 id 前缀 `dec_` + 两张表的列清单（只写一份） | `ReviewStore` |
| `ReviewStore` | 3701 | **D04a D6**：`review_rounds`/`review_decisions` 的最小写边界（写时校验两个闭集） | D04 的 `review.start/decide`、V04 |
| `ReviewStore.get_round(round_id)` / `list_rounds(submission_id)` | 2798/2805 | 读一轮 / 一条提交的全部轮次（按 `round_no`） | V04、U05 |
| `ReviewStore.open_round(round_id, submission_id, *, round_no=1, …)` | 3739 | 开 `state='open'` 轮次：`round_no>=1`、id/`(submission, round_no)` 重复 → `ALREADY_EXISTS`、提交不存在 → `INVALID_PARAMS` | D04 的 `review.start` |
| `ReviewStore.decide(round_id, decision, *, decided_by, …)` | 3797 | **同事务**写 `review_decisions` + 把轮次置 `decided`（带 `decision`/`finished_at`）；非法 decision / 已决策 / 非 open → `INVALID_PARAMS` | D04 的 `review.decide`、V04 |
| `ReviewStore.abandon_round(round_id, *, at=None)` | 3852 | `open → abandoned`（提交放弃/合并而轮次未决策）；已放弃幂等，已决策 → `INVALID_PARAMS` | V04 |
| `ReviewStore.list_decisions(round_id)` | 3877 | 一轮的决策行（0 或 1 条） | V04、U05 |
| `_row_to_review_round(row)` / `_row_to_review_decision(row)` | 2964/2987 | 两张评审表的类型收敛 | 内部 |

## 关键决策与理由

### schema 演进：v1 → v2（S3.5）→ v3（S6）→ v4（S10）→ v5（S11）→ v6（S13）→ v7（#38）→ v8（D01）→ v9（D02）→ v10（D03）

```sql
-- v1（S3）
CREATE TABLE repos (
    repo_id        TEXT PRIMARY KEY,   -- S3: sha256(origin URL | path)；S3.5 起: sha256(path)
    path           TEXT NOT NULL UNIQUE,
    origin_url     TEXT,
    default_branch TEXT,
    added_at       REAL NOT NULL
);
-- v2（S3.5，只加一列；**不重写任何已有 repo_id**）
ALTER TABLE repos ADD COLUMN origin_hash TEXT;
```

- `path UNIQUE` 是**验收 4**（重复绑定不产生重复行）的落点，不是可选项。
- `origin_url` / `default_branch` 允许 `NULL`：无 origin 是常态；裸仓库的 HEAD 可能探测不到。
- `origin_hash` 允许 `NULL`：没 origin 的行就是 NULL；老行（v1 绑的）迁移**不回填**。
  它**不参与任何主键/外键**，只用于识别"这两个绑定是不是同一个远端仓库"。
- 没有 `name` 列：06 §2.1 就没有，`name` 由 `Repo.name` 从路径派生。

```sql
-- v3（S6 D7，只加表、**不动 repos**）
CREATE TABLE bots (
    bot_id      TEXT PRIMARY KEY,          -- {repo_id}/{name}（06 §2.2）
    repo_id     TEXT NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    permission  TEXT NOT NULL DEFAULT 'L1',
    agent_kind  TEXT,                      -- NULL = 未选择（M1 就是 NULL）
    charter_rev INTEGER NOT NULL DEFAULT 0,-- v3 先建列；**v7 已删**（#38，D5 文件才是事实源）
    created_at  REAL NOT NULL,
    UNIQUE (repo_id, name)
);
```

- `charter_rev` 是 v3 的**派生死快照**：charter 正文的事实源是文件（D5），载荷里的 `charterRev`
  一直由 `api/bots.py` 现场按内容算。它只在创建时写过一次、**从无读路径**，所以在
  **v7 被删掉**（#38 / 06-pitfalls U17②）——留着一个会过期又没人读的列，只会让下一个读到它的人
  拿到旧值。上一行 DDL 保留 v3 的历史原样，方便对照老库。
- `UNIQUE (repo_id, name)` 是 06 §2.2「同一 repo 下 name 唯一」的落点；`bot_id` 是复合主键，
  **天然按仓库隔离**。
- 迁移只 `CREATE TABLE`，老库（v2）升级后 `repos` 数据原样还在（D11 #12 的真库测试）。

```sql
-- v4（S10 D5，一次建齐两表 + 两个部分唯一索引）
CREATE TABLE tasks (
    task_id      TEXT PRIMARY KEY,
    bot_id       TEXT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
    trigger      TEXT NOT NULL,
    trigger_key  TEXT,
    prompt       TEXT NOT NULL,
    base_ref     TEXT,
    state        TEXT NOT NULL,
    candidate_id TEXT,              -- 先建、S10 恒 NULL（S11 才有值）
    error_code   TEXT,
    created_at   REAL NOT NULL,
    started_at   REAL,
    ended_at     REAL
);
CREATE UNIQUE INDEX tasks_active_per_bot ON tasks (bot_id) WHERE state IN ('queued', 'running');
CREATE UNIQUE INDEX tasks_trigger_key   ON tasks (bot_id, trigger, trigger_key) WHERE trigger_key IS NOT NULL;
CREATE TABLE worktree_leases (
    lease_id    TEXT PRIMARY KEY,
    bot_id      TEXT NOT NULL REFERENCES bots(bot_id) ON DELETE CASCADE,
    task_id     TEXT NOT NULL UNIQUE REFERENCES tasks(task_id) ON DELETE CASCADE,
    path        TEXT NOT NULL,
    created_at  REAL NOT NULL,
    released_at REAL
);
CREATE UNIQUE INDEX leases_active_per_bot ON worktree_leases (bot_id) WHERE released_at IS NULL;
```

- **两个部分唯一索引是 BUSY 的数据级后备锁**（S10 D5）：orchestrator 的「查活跃 → 插入」
  是两步，两个并发 dispatch 都可能通过检查；`tasks_active_per_bot` 让第二个 `INSERT`
  当场抛 `IntegrityError` → `BUSY`。检查只是**提前给出友好错误**，正确性靠索引。
  反向锁：`tests/test_reverse_checks.py` 的 S10 #2（**组合注入**：删掉 orchestrator 的
  活跃检查 + 删掉索引，BUSY 测试必须红——实测只删检查时索引会兜住，测试保持绿，所以注入必须两处一起）。
- `candidate_id` 先建列：S11 加列又是一版迁移，能占住就占住；恒 `NULL` 不撒谎。
- `leases_active_per_bot` 照 06 §2.5 原文：一个 Bot 同时最多一个活跃工作区租约。

### `TaskStore.transition` 必须同时拿锁**和**连接（T44 的实测教训）

第一版只写了 `with self._lock`，忘了 `self._conn`——`UPDATE` 开的写事务**永不提交**，
其它连接的任何写操作都 `database is locked`。症状极隐蔽：测试单跑全绿、真实服务里
第一个任务之后所有写都冻住。修法是 `with self._lock, self._conn:`（连接的 with 语义
= 提交/回滚事务）。**通用**：sqlite3 的 `Connection` 上下文管理器管事务，不管连接的
生命周期；手写锁管并发，也**替代不了**事务边界。

**v2 迁移的措辞**：`_MIGRATIONS` 只 append 一条 `ALTER TABLE`（v7 的表重建是函数式步骤，同理只 append）。**不要**在这里加
`UPDATE repos SET repo_id = …`——D3 明确不重写历史 id（详见 08 §3）。

### `upsert` 不用单条 `INSERT … ON CONFLICT`（**被推翻的方案**）

第一版写的是：

```sql
INSERT … ON CONFLICT(repo_id) DO UPDATE SET path=… 
        ON CONFLICT(path)  DO UPDATE SET origin_url=…
```

**实测它不更新 `repo_id`**（06-pitfalls T26）：SQLite 的 upsert 遇到次级唯一键冲突时只执行
`DO UPDATE SET` 里列出的列，让 `repo_id` 保持旧值。后果是"仓库加了 origin 之后重绑"——
id 变成 URL 哈希了，但库里仍是路径哈希，**界面与本刀算出的 id 对不上**（测试
`test_rebinding_after_origin_added_updates_the_row` 当场抓到）。

现版本是一个事务里的三步：按 `path` 命中 → `UPDATE`（**不含 `repo_id`**，S3.5 D1）；
否则按 `repo_id` 命中 → `UPDATE`（含 `path`，仓库移动/改名）；都没有 → `INSERT`。

> **S3.5 改了这一条**：S3 时代"含 `repo_id`"，因为那时 id 依赖 origin、靠这步追平；现在
> id 只看路径、写后不变，**再写它就是 U9 缺陷本身**（加 remote → id 变）。
> 只改 SQL 不改参数元组会红在 `ProgrammingError` 上，见 `tests/test_reverse_checks.py`
> 的 `_RUNTIME_BREAKAGES` 与 06-pitfalls T32。

### `PRAGMA user_version` 迁移：只增不减、可重入

06 §7 的约定。`_MIGRATIONS` 是元组，新增一版就是往尾部 append 一段 DDL（或一个**可重入的**
Python 迁移函数，如 v7 的表重建——它自己管事务与连接级 PRAGMA：`BEGIN IMMEDIATE`、事务外
`foreign_keys=OFF`）；**不要改历史条目**
（已有用户的库不会重跑旧版本，改了等于对老库撒谎）。函数式步骤**必须自己幂等**，并自己管事务/连接级 PRAGMA（如 v7 的 `BEGIN IMMEDIATE` +
`PRAGMA foreign_keys`）：`migrate()` 的「对象已存在」兜底只覆盖 SQL 步骤，函数步骤重复执行
不能抛错（SIGKILL 可能落在步骤提交与 `user_version` 推进之间）。

### 并发：一把 `threading.Lock` + `check_same_thread=False`

网关的 `dispatch()` 跑在 uvicorn 的线程池里（同步函数），多个 `repo.*` 请求可能并发。
`sqlite3` 的 `threadsafety=3` 允许跨线程用同一个连接，但**并发**访问必须串行化 → 每个公开
方法都在锁里。这把锁只保护**本连接**，不做跨进程互斥（单实例由 `kernel.lock` 保证）。

### 权限：`0600` + 目录 `0700`

05 §4.1。`sqlite3.connect` 建出来的文件受 umask 影响（可能是 `0644`），所以 `migrate()` 在
第一次打开后显式收紧。测试 `test_data_survives_reopening_the_store` 断言 `0600`。
`journal_mode=WAL` 会额外产生 `state.db-wal` / `state.db-shm`——它们是库的一部分，不单独登记。

### 为什么没有 `repo.unbind` 的实现

07 §2.2 有 `repo.unbind` 方法，但 **S3 的验收与涉及文件表里都没有它**，且 06 §5「永不自动删除
用户文件」的精神同样适用于绑定关系（删一行 = 用户要重新粘一次路径）。S3 **不做**，留给需要的切片。
`RepoStore` 因此只有 `list` / `get` / `upsert` 三个动作。

### v9（D02）：仓库/工作区/工作流/提交/评审（追加的第二个函数式迁移）

权威 DDL 在 [18-schema-v8 §2.1/§2.3/§3.2/§4](../../design/18-schema-v8.md) 与
[D02 spec §5](../../design/issues/D02-repo-schema.md)；本节只记「为什么长这样」与坑。

**建哪些对象**：`ALTER TABLE repos ADD COLUMN` × 8（`remote_kind` / `remote_owner` /
`remote_name` / `remote_id` / `default_remote_branch` / `review_policy` /
`protected_paths_json` / `updated_at`，只加列不重建），六张表 `worktrees` /
`workstreams` / `submissions` / `review_rounds` / `review_comments` / `review_decisions`，
十个索引，以及 doc 18 §2.3 的 `candidates → submissions` 复制。v8 步骤是历史，
**一个字符都不改**（D01 的反向注入锚点钉在那段源码上）。

```python
def _migrate_to_v9(conn):
    if _v9_postcondition_met(conn):                     # 可重入：对象全在 → 直接返回
        return
    backup = _write_v9_backup(conn)                     # 事务外：.v8.bak（first run wins / 0600）
    conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in _V9_REPOS_DDL: conn.execute(statement)
        for statement in _V9_TABLE_DDL: conn.execute(statement)
        for statement in _V9_INDEX_DDL: conn.execute(statement)
        candidates = _v9_copy_candidates(conn)          # doc 18 §2.3（不丢行：计数守卫）
        _v9_foreign_keys_resolve(conn)                  # 结构校验（空子表让 pragma 变哑）
        ... PRAGMA foreign_key_check ...
        ... INSERT INTO audit_log（表/索引/列/候选复制/备份 sha256+size）...
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK"); raise                 # 库停在 v8，异常原样抛（AC4）
```

- **为什么又追加一版而不是扩 v8**：D01 Q2 的裁决（D02 spec D2）——v8 已合并、即历史；
  D01=v8 / D02=v9 / D03=v10，M4 终版 = 10。扩历史步骤会改掉已发布用户的版本语义，
  也会拆掉 D01 的反向注入锚点。
- **doc 19 的状态机约束：能在 SQLite 里表达的都表达了**（D02 spec D4）：
  - `worktrees.state` 闭集 + `CHECK ((state = 'leased') = (lease_run_id IS NOT NULL))`
    ——「run 持有 lease、release 必须清掉」是**单行**不变量，CHECK 能管；
  - `worktrees_active_lease_per_bot`（部分唯一索引，`WHERE state = 'leased'`）= 每 Bot
    至多一条活跃 lease（与 D01 的 `runs_active_per_bot` 同一手法：状态字符串必须精确匹配，
    所以 state 必须是**闭集 CHECK**）；
  - `workstreams_repo_branch` 唯一 = 分支按仓库只分配一次（abandoned/merged 也占着分支）；
  - `submissions_active_per_workstream`（部分唯一，含 `changes_requested`）= 一个 workstream
    同时只有一条活跃提交；历史候选的 `workstream_id IS NULL` 由 NULL-distinct 天然豁免；
  - `submissions.head_sha`/`base_sha`/`workstreams.base_sha` `NOT NULL` = **ff-only 前置数据**
    不可缺失（说不清 base/head 的提交永远过不了 `git merge --ff-only`）；
  - `review_rounds.round_no >= 1` + `UNIQUE(submission_id, round_no)` = 轮次 1 起、按提交唯一。
- **表达不了的（别硬塞进 CHECK）**：状态**迁移合法性**（`active→…`、`open→…`）要读旧值，
  CHECK 只看新行 → 由 V02–V05 的写路径守；10 轮上限有显式人工 override（doc 19 §3）→ 不是
  CHECK；blocking 注释 / 受保护路径 / main 是否祖先都要算 git 或跨行 → V04/V05。
  `review_rounds.state` / `review_decisions.decision` 等 doc 18 没给闭集的列**不加 CHECK**，
  留给 D04 定协议词汇表（与 D01 D3 同一原则）。
- **`candidates → submissions` 的坑（实测）**：doc 18 §2.3 写的映射键是
  `proposed|pending|approved|rejected|merged`，而 M3 真实写入的是
  `local_only|pushed|pr_open|approved|rejected`（`domain/models.py:478`）。只按文档映射会让
  每个真实候选没有状态 → 取**并集**，两者都没有的值落 `abandoned` 并记进报告 `unmapped`
  （原始值仍在没被改动的 `candidates` 行里）。`submission_id = 'legacy:<candidate_id>'`，
  与将来的 ULID 分命名空间；一对一由 `submissions_legacy_candidate` 部分唯一索引钉住。
- **`protected_paths_json` 不做 `json_valid` CHECK**：JSON1 只在 SQLite ≥3.38 内建，本仓库只
  承诺 ≥3.15（D01 D6 的可移植性理由）；`[]` 的"默认受保护路径"由读路径负责（V01）。
- **迁移报告**：`audit_id='schema.migrate.v9'`，payload 带表/索引/`repos_columns`/候选复制
  （`copied`/`by_state`/`unmapped`）/备份 sha256+size。v8 库升上来后 `audit_log` 里是**两行**
  （v8 + v9），所以 D01 的旧测试改成按 `audit_id` 取报告，而不是 `COUNT(*) == 1`。
- **反向注入**：`D02 #1` 拆 worktree lease 耦合 CHECK、`D02 #2` 不建
  `submissions_active_per_workstream`、`D02 #3` 跳过候选复制——分别指向
  `tests/test_schema_v9.py` 的三条具名用例。

### v10（D03）：`bots` 全局身份重建 + 墓碑 + 远程/身份表（追加的第三个函数式迁移）

权威 DDL 在 [18-schema-v8 §2.2/§3.3/§4](../../design/18-schema-v8.md) 与
[D03 spec §5](../../design/issues/D03-bots-remote-schema.md)；本节只记「为什么长这样」与坑。

**建哪些对象**：`bots` **重建**（12 列：`bot_id` / `name` / `folder_id` / `origin_repo_id` /
`color` / `avatar_seed` / `provider` / `model` / `permission` / `approval_mode` / `deleted_at` /
`created_at`），七个索引，`remote_accounts` / `remote_comment_refs` 两张 §3.3 表。

```python
def _migrate_to_v10(conn):
    if _v10_postcondition_met(conn):                    # 可重入：新列全在且旧列已不在
        return
    backup = _write_v10_backup(conn)                    # 事务外：.v9.bak（first run wins / 0600）
    incoming = PRAGMA foreign_keys                      # 记住调用方的姿态
    conn.execute("PRAGMA foreign_keys=OFF")             # **必须在 BEGIN 之前**（事务内是 no-op）
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            counts = _v10_bot_child_counts(conn)        # 十二张子表的行数（重建前）
            _v10_rebuild_bots(conn)                      # 建新表→复制→DROP→RENAME→索引
            ... 建两张远程表 + 四个索引 ...
            assert _v10_bot_child_counts(conn) == counts  # 子表行数守卫：吃掉了就回滚
            _v10_foreign_keys_resolve(conn)             # 结构 FK（空子表让 pragma 变哑）
            ... PRAGMA foreign_key_check ...
            ... INSERT INTO audit_log（改名清单/折叠清单/子表行数/备份 sha256+size）...
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK"); raise             # 库停在 v9，异常原样抛（AC4）
    finally:
        conn.execute(f"PRAGMA foreign_keys={incoming}")  # 恢复了原值；测试断言它仍生效
```

- **为什么又追加一版**：D01 Q2 裁决（D03 spec D1）——v8/v9 已合并即历史；D03 = v10，M4 终版 = 10。
- **事务外关外键是这个迁移的唯一难点**：`bots` 是**十二张**子表的父表（v7 的 `tasks` /
  `worktree_leases`，v8 的 `chat_group_members` / `threads` / `messages` / `runs` / `sessions`，
  v9 的 `worktrees` / `workstreams` / `submissions` / `review_rounds` / `review_comments`）。
  `DROP TABLE bots` 在强制外键时会跑隐式 DELETE：有 `ON DELETE CASCADE` 的子行被删光，
  没有动作的子表（`threads` 等）直接让 DROP 报错。`PRAGMA foreign_keys` 在事务内是 no-op，
  所以必须在 `BEGIN` 之前关、在 `finally` 里恢复（v7 的同一手法，#38 #1 的教训）。
- **重建而不是 `ALTER TABLE`**：列集变了（删 `repo_id` / `agent_kind`），而 `DROP COLUMN` 要
  SQLite ≥ 3.35（本仓库只承诺 ≥ 3.15，D01 D6）。顺序是 `CREATE bots_v10` → **显式列**复制 →
  `DROP TABLE bots` → `RENAME`：子表的外键子句写的是 `bots`，`RENAME` 之后自然指向新表
  （实测 `PRAGMA foreign_key_list` 不变）。
- **行数守卫 + `PRAGMA foreign_key_check`**：重建前后逐表数行（`_V10_BOT_CHILD_TABLES`），
  不同就 `IntegrityError` 回滚；提交前再全库跑一次 FK 检查。这是「历史一行没丢」的**可执行**
  证明，不是注释承诺。
- **名字去重是 Python 不是 SQL**：v9 的 `UNIQUE(repo_id, name)` 允许跨仓库同名，v10 的
  `bots_name_nocase` 是全局大小写不敏感唯一。迁移按 `ORDER BY created_at, bot_id` 逐行挑名，
  已用集合用 `casefold()` 比较，冲突时在原名字后加 ` (2)`、` (3)`…（会跳过字面就叫
  `builder (2)` 的老行）；改名清单按 `bot_id` 排序写进报告。同一条 SQL 表达不了这个贪心过程，
  别把它"优化"回 `INSERT ... SELECT`。
- **`agent_kind` 折叠**：老的非 NULL 值 → `provider='acp-legacy'`、`model=NULL`（doc 18 §2.2
  "readable history only"）；原始值记进报告的 `agent_kind_folded`（新形状里没有它的位置，
  报告是它唯一还能被审计的地方）。
- **墓碑（doc 14 §5）**：`deleted_at` 可空；名册读路径（`list_for_repo` 默认）排除它，身份
  查询（`get`）**包含**它——渲染器要按 id 解析已删除 Bot。名字不因墓碑释放（唯一索引仍占着，
  doc 14 §5.1 "no id reuse"）；硬删被外键挡住，删除只有墓碑这一条路。
- **远程/身份（doc 18 §3.3）**：`remote_accounts.token_ref` 是**指向 G02 vault 的引用**，不是
  密钥；本模块不校验它的格式，也不给任何"密钥列"留位置（D03 spec D10）。`trusted` 是 0/1
  布尔位（doc 14 的信任标志），`account_id` 是唯一键列所以 NOT NULL。
- **M3 读路径的映射（D9，`api/` 不改）**：`Bot` 实体还是 `repo_id` + `agent_kind`，`BotStore`
  把 `origin_repo_id` / `provider` 映射过去；`CandidateStore.list_for_repo` 的 join 也改读
  `b.origin_repo_id`。全局重名使 M3 `bot.create` 跨仓库同名变成 `ALREADY_EXISTS`（D03 spec
  §11 记了残留的"先建记忆目录再插入失败"的小坑，D04 的全局建 Bot 会重做这一段）。
- **反向注入**：`D03 #1` 拆掉名册的 `deleted_at IS NULL` 过滤；`D03 #2` 拆掉重建前
  `PRAGMA foreign_keys=OFF`——分别指向 `tests/test_schema_v10.py` 的两条具名用例。

### D04a：状态归一化（v10 之后，**不改 schema**）

D03 把六个状态裁决留给 D04，D04a 只加域常量 / store 读写的面 / 纯路径推导，**schema 仍是
v10**（18 §6.1：终版 = 10；没有重建、没有新列、没有 v11）。三条 store 面与一条启动迁移：

- **全局 Bot 身份（`BotStore` 全局面）**：新 Bot 发 `bot_<ULID>`；`create` 的顺序是
  「形状 → 权限 → **写锁内全局撞名预检查** → 记忆目录 → INSERT」。预检查在 `BEGIN IMMEDIATE`
  里、且在目录之前，所以撞名被拒时**一个字节的副作用都没有**（D03 Q1 的结案），预检查之后的
  `IntegrityError` 按 `INTERNAL` 报（约束违规是缺陷，不是用户错误）。`rename` 保 id（历史
  marker 不变）、墓碑不允许改名；`restore` 只清 `deleted_at`；**没有 purge API**（硬删是未来
  显式工具，本仓库只有一个删除路径：墓碑）。
- **`BotIdentity` 与 M3 `Bot` 并存**：`_row_to_identity` 给出 v10 的 12 列视图（D04 序列化），
  `_row_to_bot` 继续把同一行映射回 M3 形状（`origin_repo_id`/`provider`）。两套投影、同一张表，
  不存在第二份事实源；本刀**不动** M3 的 `api/bots.py`。
- **远程账户镜像（`RemoteAccountStore`）**：G02 的 token-free `account.json` → `remote_accounts`
  一行；`token_ref` 是**vault 条目名** `github.access_token`（D04a D5），token 字节不经过这段
  代码；`account_id` 由 `(platform, login.casefold())` 确定性派生，所以重复启动是 `unchanged`
  no-op；文件**不删不改**（回滚材料）。坏/半截文件 → `LegacyAccountError` 且一行不写
  （G02 D7 的 fail-closed）。`storage/` 不 import `remote/`（02-layers 只向下），所以 JSON 形状
  按 G02 `from_payload` 的同一规则在这里独立解析——测试用 G02 真实的 `AccountStore.save` 写盘
  来证明两份实现没漂。
- **评审词汇表写边界（`ReviewStore`）**：`review_rounds.state ∈ {open,decided,abandoned}`、
  `review_decisions.decision ∈ {accepted,changes_requested,rejected}`（18 §3.2 amendment）。
  两个列**仍然没有 DB CHECK**（D02 D3：迁移不是发明枚举的地方），所以 `open_round` / `decide` /
  `abandon_round` 在 INSERT 之前用 `domain/state.py` 的判定拒绝非法值（`INVALID_PARAMS`）、
  拒绝非法迁移与一轮两次决策；`decide` 在同一事务里写决策行 + 把轮次置 `decided`。
- **反向注入**：`D04a #1` 拆掉 `create` 的全局撞名预检查（副作用 + 错误码一起红）；
  `D04a #2` 让迁移把账户 JSON 里 token 形态的字段当 `token_ref` 落库（原始字节搜索红）。


## 修改须知

| 如果你要… | 还波及 |
|---|---|
| 加表 / 改列 | `_MIGRATIONS` **append** 一步 + `SCHEMA_VERSION` +1 + `_COLUMNS`（若新列要读）；**必须**补一条"手工建旧库 → migrate → 断言数据未变"的真库测试（v2/v3/v4/v6→v7/v7→v8 就是这么测的）。删列/重建这类 SQLite 没有 `IF EXISTS` 的步骤写成**可重入函数**，并配「版本落后时重开库」用例；**动 `bots` 表的重建必须事务外关外键**（否则 `tasks` 的 CASCADE 子行被删光） |
| 加 v8 及之后的表 | 照 `_migrate_to_v8`/`_migrate_to_v9` 的形状（D01 spec D6/D8、D02 spec D5）：先查后置条件（可重入）→ 备份 → 自管 `BEGIN IMMEDIATE`/`COMMIT`（`executescript` **不是**原子的）→ 父表存在性校验 + `PRAGMA foreign_key_check` → 写 `audit_log` 报告 → COMMIT；失败 `ROLLBACK` 原样抛。表/索引只加进 `_Vn_TABLES`/`_Vn_INDICES`/`_Vn_DDL` 一处，**旧的 `_V8_*` 不再动** |
| 加 v9 及之后的表 | 追加 `_MIGRATIONS` 一步 + `SCHEMA_VERSION` +1（D02 起）：D01 Q2 裁决 D01=v8/D02=v9/D03=v10，**不改历史步骤**。新步骤复制 v10 的六件套（后置条件/备份/事务/结构 FK/报告/测试），并给每条硬约束配反向注入 |
| 改 `bots` 表 / 它的读路径 | doc 18 §2.2、D03 spec D2/D5/D9、`tests/test_schema_v10.py`；**重建有十二张子表的表必须事务外关外键**（否则 CASCADE 子行被删光 / DROP 直接报错），见 v10 小节；`api/` 仍按 `origin_repo_id` 读（D04 换全局 API） |
| 把 `repo_id` / `agent_kind` 加回 `bots` | **禁止**：v10 起 `origin_repo_id` 是 legacy 提示、`agent_kind` 折叠进 `provider`；名字是全局大小写不敏感唯一（`bots_name_nocase`） |
| 给远程账号加一列"存 token" | **禁止**（doc 18 §3.3 / D03 spec D10）：密钥只进 G02 的 vault，`token_ref` 是引用；D03 的用例扫列名，`tests/test_schema_v10.py::test_remote_accounts_need_no_secret_material` 守这条 |
| 改墓碑语义 | doc 14 §5 + D03 spec D9：名册排除、`get` 包含、名字不释放、硬删被 FK 挡住；反向注入 `D03 #1` 守着 |
| 改 `candidates → submissions` 映射 | D02 spec D6：doc 18 §2.3 的词表与 M3 实有的 `REVIEW_STATES` 不一致，现实现取并集；改映射要同时改 `_V9_CANDIDATE_STATE_MAP`、`tests/test_schema_v9.py` 的 `CANDIDATE_STATE_MAP` 与 spec §4 D6，并确认 `unmapped` 仍进报告 |
| 改 `repos` 远程列 | V01 起读路径要用它们（`remote_kind` / `review_policy` / `protected_paths_json`）：列在 v9 已建好但 `_COLUMNS`/`Repo` 还没读它们——加读取时改 `_COLUMNS` + `_row_to_repo` + 各处 SELECT（一次改齐）；`protected_paths_json` 的 `[]` 语义在读路径实现 |
| 让 `migrate()` 重新吞掉函数步骤的 `OperationalError` | **禁止**（D01）：函数步骤抛错 = 已回滚，吞掉它并推进 `user_version` 会把半套 schema 标成迁移完成；反向注入 `D01 #3` 守这条 |
| 改备份文件名 / 覆盖策略 | 05 §4.1（备份含全部用户数据，必须 0600）；D01 AC6：`.v7.bak` **已存在永不覆盖**（崩溃重跑时覆盖会毁掉唯一还原点） |
| 改 `bots` 表 | `api/bots.py` 的 8 字段载荷 + `tests/test_bot_charter.py` + 06 §2.2；**不要**再往表里放 charter 的派生值（`charterRev` 现场算，D5） |
| 改 `tasks` / `worktree_leases` | 06 §2.3 / §2.5 + `orchestrator.py` + `tests/test_dispatch.py`；状态机的事实源在 `domain/models.py` 的 `TASK_TRANSITIONS` |
| 改 `upsert` 的冲突规则 | 验收 4（重复绑定一行）+ `test_rebinding_*` + `test_double_bind_is_idempotent_row_and_id` |
| 把 `repo_id` 加回规则 1 的 `SET` | **禁止**（S3.5 D1 / U9）；反向锁是 `test_each_half_of_u9_alone_*` + 组合注入 |
| 换回 `INSERT … ON CONFLICT` | **不要**，见 T26：它不会更新次级唯一键对应的列 |
| 让 `state.db` 落在别处（例如仓库里） | **禁止**（S3 禁止事项）；文件名的事实源在 `paths.py` |
| 引入 SQLAlchemy / alembic | **禁止**（S3 DoD：不新增依赖） |
| 把 `sqlite3.Row` 漏到本模块以外 | **不要**：类型收敛在 `_row_to_repo`，帧层只该看到 `Repo` |
| 在 `transition` 之外写 `state` 列 | **禁止**（S10 D6）：状态机迁移必须原子，竞态输家拿 `None` 而不是覆盖 |

| `BotStore.create` 的**判序**（形状 → 权限 → 全局撞名 → 目录 → INSERT） | D04a D2、`tests/test_bot_identity.py::test_duplicate_global_name_is_refused_before_any_side_effect`、反向注入 `D04a #1`、D03 Q1 | 被拒绝的创建开始留下行或记忆目录（"什么都没创建"变成假话），撞名退化成 `INTERNAL` |
| `BotStore.rename` / `restore` / 墓碑读路径 | D04a D3、doc 14 §5、`tests/test_bot_identity.py::test_rename_*` / `::test_tombstone_*` | 改名换 id（历史 marker 断链）/ 墓碑会被改名（历史里"当时的样子"被抹掉）/ restore 复活成一个新身份 |
| `storage/db.py:GITHUB_ACCESS_TOKEN_REF` / `migrate_legacy_github_account` | D04a D5、18 §3.3 amendment、`tests/test_remote_accounts.py`、反向注入 `D04a #2` | **token 或任何凭据落进 SQLite**（17 §8 / 05 §3.1）；重复启动重复插行；坏文件被静默重置（用户莫名登出） |
| `ReviewStore` 的写入口与 `domain/state.py` 的两个闭集 | D04a D6、18 §3.2 amendment、V04/D04、`tests/test_review_vocabulary.py` | 评审把自由文本写进 `state`/`decision`，后续 V04 的流程与 UI 只能靠猜；一轮两次决策 |
| `storage/paths.bot_memory_dir_for_id` / `worktree_dir_for_bot` / `remove_memory_space_for_id` | D04a D1、D03 Q2、`tests/test_bot_identity.py` 的路径用例 | `repo_id=""` 拼进路径 → `bots//<name>`（charter 静默搬家）/ 恶意 id 拼出越界路径 / 回滚删掉用户内容 |

## 测试

| 测试 | 守什么 |
|---|---|
| `tests/test_bind.py::test_data_survives_reopening_the_store` | 真文件持久化 + `0600` |
| `tests/test_bind.py::test_schema_is_versioned_and_migration_is_reentrant` | `user_version` + 重复 migrate |
| `tests/test_bind.py::test_rebinding_same_path_yields_same_id_and_single_row` | 验收 4（含直接 `SELECT COUNT(*)`） |
| `tests/test_bind.py::test_v1_database_upgrades_to_v2_without_rewriting_any_repo_id` | **真库迁移**（v1 DDL 手工建库 → migrate → id 一个没变、`user_version=SCHEMA_VERSION`；S3.5 时是 2，S6 起 3） |
| `tests/test_bind.py::test_migration_is_reentrant_and_a_second_open_changes_nothing` | 迁移可重入（内容摘要相同） |
| `tests/test_bind.py::test_binding_an_existing_v1_row_keeps_its_legacy_id` | D3 的留痕：老行 id 不被下一次 bind 改写 |
| `tests/test_bind.py::test_rebinding_after_origin_added_updates_the_row` | D1 回归锁（id **不**被更新） |
| `tests/test_bind.py::test_bind_writes_nothing_into_the_user_repository` | 只写状态根 |
| `tests/test_bind.py::test_list_returns_array_payload_with_camel_case_keys` | 落盘 `snake_case` / 帧层 `camelCase` |
| `tests/test_bot_charter.py::test_v2_database_upgrades_to_v3_and_keeps_repos` | S6 D11 #12：真库 v2→v3，repos 行原样 |
| `tests/test_bot_charter.py::test_v6_database_upgrades_to_v7_and_drops_the_dead_charter_rev_column` | **#38**：手工建 v6 库（带 `charter_rev=12345` 与一条 task）→ migrate → 列没了、bot 行原样、**task 行还在**（证明事务外关了外键）、`foreign_keys` 恢复为 ON 且仍生效、载荷 `charterRev` 仍 == `charter_rev(content)`；版本退回 6 再开（SIGKILL 落点）必须仍成功 |
| `tests/test_reverse_checks.py` 的 `#38 #1` | 反向锁：拆掉事务外关外键（`PRAGMA foreign_keys=OFF`）→ 上面那条必须红（`tasks` 的 CASCADE 子行被删光，数据丢失） |
| `tests/test_dispatch.py::test_illegal_transitions_are_refused` | S10 D6：状态机表拒绝非法迁移 |
| `tests/test_dispatch.py::test_taskstore_transition_loses_race_returns_none` | T44 的镜像：transition 原子、竞态输家拿 `None` |
| `tests/test_dispatch.py::test_restart_marks_running_and_queued_interrupted` | D7：重启把遗留活跃任务标 `interrupted` |
| `tests/test_dispatch.py::test_second_dispatch_while_active_is_busy` | D5：BUSY（索引兜底，反向注入 S10 #2） |
| `tests/test_schema_v8.py::test_v7_database_upgrades_to_v8_and_keeps_every_row` | **D01 AC1**：真 v7 库（`_MIGRATIONS[:7]` 回放）→ v8，五张旧表逐行不变、`tasks.thread_id` 为 NULL、`bots` 仍是 v7 形状 |
| `tests/test_schema_v8.py::test_fresh_database_is_created_at_v8_with_all_runtime_tables` | **AC2**：全新库直接 v8（十二表七索引）、无 `.bak`、迁移报告 `backup=None` |
| `tests/test_schema_v8.py::test_reopening_a_v8_database_is_a_no_op` | **AC3**：重开不改 schema/行、不写第二条报告 |
| `tests/test_schema_v8.py::test_failed_v8_step_leaves_the_v7_database_unchanged` | **AC4**：DDL 失败 → 版本 7、无残留表、旧行不变、异常抛出；修好后可重试（反向注入 `D01 #3`） |
| `tests/test_schema_v8.py::test_crash_between_v8_commit_and_version_write_is_reentrant` | **AC5**：DDL 已提交但版本仍是 7 → 重开成功、备份不被覆盖 |
| `tests/test_schema_v8.py::test_upgrade_leaves_a_restorable_v7_backup_with_a_checksum_report` | **AC6**：`.v7.bak` 是**可打开的真实 v7 库**（逐行等于迁移前）、0600、报告里的 sha256/size 与文件一致（= 回滚可用） |
| `tests/test_schema_v8.py::test_thread_requires_exactly_one_target` / `::test_one_active_run_per_bot` / `::test_message_and_event_sequences_and_tool_calls_are_unique` | **AC7**：exactly-one-target、kind/author_kind/run.state 的 CHECK、每 Bot 一个活跃 run、每线程唯一 seq、每 run 唯一 call（反向注入 `D01 #1`/`#2`） |
| `tests/test_schema_v8.py::test_foreign_keys_are_enforced` | **AC7/D4**：子行必须有父行；被 `threads` 引用的 Bot **删不掉**（one-target 排除了 SET NULL） |
| `tests/test_schema_v8.py::test_newer_schema_is_refused_by_doctor_and_left_untouched` | **AC8**：`user_version>8` → `doctor` fail 且库文件一个字节没变（降级拒绝，不是"试试看"） |
| `tests/test_schema_v9.py::test_v8_database_upgrades_to_v9_and_keeps_every_row` | **D02 AC1**：真 v8 库（`_MIGRATIONS[:8]` 回放 + 种 v7/v8 行）→ v9，五张 v7 表与四张 v8 表逐行不变、`repos` 八列吃默认值、`candidates` 原样、`audit_log` 两行报告 |
| `tests/test_schema_v9.py::test_fresh_database_is_created_at_v9_with_all_repo_tables` | **AC2**：全新库直接 v9（六表十索引八列）、无 `.bak`、v9 报告 `backup=None` |
| `tests/test_schema_v9.py::test_reopening_a_v9_database_is_a_no_op` | **AC3**：重开不改 schema/行、不重写报告、**不重复复制候选** |
| `tests/test_schema_v9.py::test_failed_v9_step_leaves_the_v8_database_unchanged` | **AC4**：冲突表让 DDL 失败 → 版本 8、无残留表/列、旧行不变、`.v8.bak` 已在、异常抛出；修好后可重试 |
| `tests/test_schema_v9.py::test_crash_between_v9_commit_and_version_write_is_reentrant` | **AC5**：DDL 已提交但版本仍是 8 → 重开成功、备份不被覆盖、候选不重复复制 |
| `tests/test_schema_v9.py::test_upgrade_leaves_a_restorable_v8_backup_with_a_checksum_report` | **AC6**：`.v8.bak` 是**可打开的真实 v8 库**（逐行等于升级前、且**没有** `submissions` 表）、0600、报告 sha256/size 与文件一致 |
| `tests/test_schema_v9.py::test_worktree_states_and_leases_are_constrained` | **AC7**：worktree 状态闭集、`leased` 必须有 run、非 leased 不许留 lease、每 Bot 一条活跃 lease、每 `(repo,bot)` 一个 worktree（反向注入 `D02 #1`） |
| `tests/test_schema_v9.py::test_workstream_branch_collision_is_refused` | **AC8**：workstream 状态闭集、分支按仓库唯一（含 abandoned/merged）、`base_sha` 必填 |
| `tests/test_schema_v9.py::test_submission_states_ff_only_data_and_active_uniqueness` | **AC9**：提交七态闭集、ff-only 前置数据（head/base）不可为 NULL、每 workstream 一条活跃提交、历史 NULL-workstream 豁免、legacy 一对一（反向注入 `D02 #2`） |
| `tests/test_schema_v9.py::test_review_round_ordering_and_decisions_are_constrained` | **AC10**：轮次 1 起、`(submission, round_no)` 唯一、评论/决定必须有轮次、`decision`/`decided_by` 必填 |
| `tests/test_schema_v9.py::test_repos_remote_columns_get_defaults_and_enums` | **AC11**：`remote_kind`/`review_policy` 闭集、老行默认值 `local`/`auto`/`[]` |
| `tests/test_schema_v9.py::test_candidates_are_copied_into_submissions_with_mapped_states` | **AC12**：六种候选状态逐一映射、`legacy:` id 命名空间、title/created_at 保留、未映射值 → `abandoned` 且进报告、`candidates` 原样、一对一索引（反向注入 `D02 #3`） |
| `tests/test_schema_v9.py::test_repo_domain_indices_exist_and_are_used` | **AC13**：十个索引存在、部分/唯一定义从 `sqlite_master` 读回、`EXPLAIN QUERY PLAN` 证明六条访问路径真的走索引 |
| `tests/test_schema_v9.py::test_newer_schema_is_refused_by_doctor_and_left_untouched` | **AC14**：`user_version=10` → `doctor` fail 且库文件一个字节没变 |
| `tests/test_reverse_checks.py` 的 `D02 #1..#3` | 反向锁：拆 lease 耦合 CHECK / 不建活跃提交唯一索引 / 跳过候选复制 → 对应具名用例必须红在断言上 |
| `tests/test_schema_v10.py::test_v9_database_upgrades_to_v10_and_keeps_every_row` | **D03 AC1**：真 v9 库（`_MIGRATIONS[:9]` 回放 + 十二张子表各一行）→ v10，子表/历史/其它域逐行不变、`bots` 12 列新形状、旧列消失、四条 Bot 的身份/权限/创建时间/`origin_repo_id` 保留、`agent_kind` 折叠、三行报告 |
| `tests/test_schema_v10.py::test_fresh_database_is_created_at_v10_with_identity_and_remote_tables` | **AC2**：全新库直接 v10（12 列 + 两表 + 七索引）、默认色/审批模式、`approval_mode` 闭集、报告 `backup=None` |
| `tests/test_schema_v10.py::test_reopening_a_v10_database_is_a_no_op` | **AC3**：重开不改 schema/行、不重命名第二次、不写第二条报告 |
| `tests/test_schema_v10.py::test_failed_v10_step_leaves_the_v9_database_unchanged` | **AC4**：冲突表让 DDL 失败 → 版本 9、`bots` 仍 v9 形状（重建一并回滚）、子行/其它域不变、`.v9.bak` 已在；修好后重试成功 |
| `tests/test_schema_v10.py::test_crash_between_v10_commit_and_version_write_is_reentrant` | **AC5**：DDL 已提交但版本仍是 9 → 重开成功、不二次改名、备份不被覆盖 |
| `tests/test_schema_v10.py::test_upgrade_leaves_a_restorable_v9_backup_with_a_checksum_report` | **AC6**：`.v9.bak` 是**可打开的真实 v9 库**（旧 bots 形状、无远程表、逐行等于升级前）、0600、报告 sha256/size 与文件一致 |
| `tests/test_schema_v10.py::test_duplicate_bot_names_are_renamed_deterministically_and_reported` | **AC7**：跨仓库同名/大小写同名/字面后缀三条边界 → 确定性改名（`builder`、`builder (3)`、`Builder (4)`），报告列出；`bots_name_nocase` 拒绝 `builder`/`Builder`/`BUILDER`；两次迁移结果一致 |
| `tests/test_schema_v10.py::test_tombstoned_bots_are_hidden_from_the_roster_but_kept_for_history` | **AC8**：墓碑幂等、名册排除/`get` 包含、历史消息可读、名字不释放、硬删被 FK 挡住、`bots_deleted_at` 索引、文件夹 FK 的 SET NULL（反向注入 `D03 #1`） |
| `tests/test_schema_v10.py::test_child_rows_survive_the_bots_rebuild` | **AC9**：十二张子表逐行不变、`PRAGMA foreign_key_check` 干净、子表行数守卫进报告、`foreign_keys` 恢复且仍生效（反向注入 `D03 #2`） |
| `tests/test_schema_v10.py::test_deleting_a_repo_keeps_global_bots` | **AC10**：删 `repos` 行 → Bot 保留、`origin_repo_id` 变 NULL（M3 的级联已去掉） |
| `tests/test_schema_v10.py::test_remote_accounts_and_comment_refs_are_constrained` | **AC11**：`UNIQUE(platform, login)`、`UNIQUE(account_id, platform_comment_id)`、FK、`trusted` 0/1、必填列 |
| `tests/test_schema_v10.py::test_remote_accounts_need_no_secret_material` | **AC12**：列名扫描只允许 `token_ref`；引用值原样落库；没有 `remote_tokens`/密钥列（D10） |
| `tests/test_schema_v10.py::test_identity_indices_exist_and_are_used` | **AC13**：七个索引存在、NOCASE/UNIQUE 定义读回、七条访问路径的 `EXPLAIN QUERY PLAN` 真的用索引 |
| `tests/test_schema_v10.py::test_migration_report_records_bots_and_backup` | **AC14**：唯一的 v10 报告行含改名/折叠/子表行数/备份校验和 |
| `tests/test_schema_v10.py::test_newer_schema_is_refused_by_doctor_and_left_untouched` | **AC15**：`user_version=11` → `doctor` fail 且库文件一字节没动 |
| `tests/test_reverse_checks.py` 的 `D03 #1..#2` | 反向锁：名册不再排除墓碑 / 重建不关外键 → 对应具名用例必须红在断言上 |

| `tests/test_bot_identity.py` | **D04a AC1–AC7**：全局 id + 记忆空间、legacy id/路径原样、坏 id 哈希（不空段）、撞名预检查先于副作用（含墓碑占名/大小写）、name/permission 先于文件系统、墓碑名册/历史、rename/restore、无硬删、provider 读时映射不重写历史 |
| `tests/test_remote_accounts.py` | **D04a AC8–AC10**：G02 真 `AccountStore.save` 写出的 JSON → 一行镜像、幂等、更新、双账号、absent/disconnected/corrupt/partial、`token_ref` = vault 条目名、token 字节不在 DB/库文件里 |
| `tests/test_review_vocabulary.py` | **D04a AC11**：两个闭集与迁移表、跨列一致性、非法值在 INSERT 前拒绝且不留行、一轮一次决策、`decide` 原子写两行、DB 无 CHECK 的实证 |
| `tests/test_permission_write.py` | **D04a AC12**：M4 create 闭集 `L1|L2|L2+`、update 加 `L0`、`L3/L4`→`NOT_SUPPORTED`、未知→`INVALID_PARAMS`、拒绝时不写库、`bots.permission` 无 CHECK |
| `tests/test_reverse_checks.py` 的 `D04a #1..#2` | 反向锁：拆全局撞名预检查 / 让账户迁移把 token 字段当 `token_ref` → 对应具名用例必须红在断言上 |

### v5（S11）：候选表与 CandidateStore

```sql
CREATE TABLE candidates (
    candidate_id TEXT PRIMARY KEY, task_id TEXT NOT NULL UNIQUE REFERENCES tasks(task_id) ON DELETE CASCADE,
    branch TEXT NOT NULL UNIQUE, base_sha TEXT NOT NULL, head_sha TEXT NOT NULL,
    files_changed INTEGER NOT NULL, insertions INTEGER NOT NULL, deletions INTEGER NOT NULL,
    review_state TEXT NOT NULL, remote TEXT, target TEXT, created_at REAL NOT NULL
);
CREATE INDEX candidates_review_created ON candidates (review_state, created_at DESC);
```

- `tasks.candidate_id` **v4 就建好了**，v5 只补表；`task_id` UNIQUE = 一任务至多一条候选。
- `repo_id` 不冗余存：列表按 `tasks → bots` join 得到（06 §2.4 没有这一列）。
- diff 文本与 stat **不落库**（06 §8）：三个数字只是显示/排序快照。
- `CandidateStore.insert` / `get` / `for_task` / `list_for_repo` / `discard`：写路径必须
  `with self._lock, self._conn`（T44）；`discard` 只补偿删本 worker 刚插入的行，
  不做通用删除 API（06 §2.4：候选一旦被人看见就不该被内核删）。


### v6（S13）：拒绝理由 + 原子迁移

```sql
ALTER TABLE candidates ADD COLUMN reject_reason TEXT;
```

`CandidateStore.transition(candidate_id, target, *, reject_reason=None)`：
`UPDATE … SET review_state = ?, reject_reason = ? WHERE candidate_id = ? AND review_state = ?`，
与 `TaskStore.transition` 同一纪律（T44：锁 + 连接一起拿）；竞态输家回 `None`，
不覆盖赢家写入的理由。

### v7（#38）：删掉死列 `bots.charter_rev`（可重入的**表重建**）

```python
def _drop_bots_charter_rev(conn: sqlite3.Connection) -> None:
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(bots)")}
    if "charter_rev" not in columns:
        return                      # 可重入：SIGKILL 落在提交与 user_version 之间时重跑是 no-op
    foreign_keys = int(conn.execute("PRAGMA foreign_keys").fetchone()[0])
    conn.execute("PRAGMA foreign_keys=OFF")   # 必须在事务外；否则 DROP TABLE 会级联删 tasks
    try:
        conn.execute("BEGIN IMMEDIATE")
        ... CREATE bots_v7 / INSERT … SELECT 显式列 / DROP TABLE bots / RENAME ...
        ... PRAGMA foreign_key_check 通过 ...
        conn.execute("COMMIT")
    finally:
        conn.execute(f"PRAGMA foreign_keys={foreign_keys}")
```

- **为什么表重建而不是 `ALTER TABLE … DROP COLUMN`**：`DROP COLUMN` 需要 **SQLite ≥ 3.35**，
  而本仓库只要求 Python ≥ 3.12；Linux 的 CPython 链接**系统** libsqlite3（Debian 11 = 3.34、
  Ubuntu 20.04 = 3.31），在那种机器上删列会抛错 → 内核直接起不来。表重建只用
  `CREATE` / `INSERT … SELECT` / `DROP TABLE` / `RENAME`，Python 3.12 支持的所有 SQLite
  （≥ 3.15.2）都有，**没有版本边界**。
- **两个必须处理的坑**：① `DROP TABLE bots` 在 `foreign_keys=ON` 时会先跑隐式 DELETE，
  `tasks.bot_id` 的 `ON DELETE CASCADE` 会把任务删光 → 事务外 `PRAGMA foreign_keys=OFF`，
  `PRAGMA foreign_key_check` 通过后再恢复；② `INSERT … SELECT *` 会把要删的列也带过来，
  复制必须写全列名。反向注入 `#38 #1` 就是拆掉「事务外关外键」这一半（任务行必须还在）。
- **为什么是第一个函数式迁移**：它要自己管事务边界（`BEGIN IMMEDIATE` / `COMMIT`）与连接级
  PRAGMA；SQL 字符串步骤给不了这个控制。`migrate()` 对函数步骤只负责推进 `user_version`。
  **v8 起**这条收紧：函数步骤抛错时 `migrate()` **原样抛出**，不再套用 SQL 步骤的
  「对象已存在 → 推进版本」兜底（函数步骤自己已回滚，吞掉会把半套 schema 标成完成）。
- **为什么删而不是维护**：见 06 §7 的例外说明与 06-pitfalls U17②。一句话：这一列只写一次、
  从无读路径，D5 的文件事实源已经让 `charterRev` 随时可算；实现 S22 的 `charter.set` 去维护它，
  等于在没有编辑 UI 时先开写接口，且维护的仍是第二事实源。

### v8（D01）：会话/运行时十二张表（函数式迁移 + 备份 + 迁移报告）

权威 DDL 在 [18-schema-v8 §3.1/§4](../../design/18-schema-v8.md) 与
[D01 spec §5](../../design/issues/D01-schema-v8.md)；本节只记「为什么长这样」与坑。

**建哪些表**：`bot_folders` / `chat_groups` / `chat_group_members` / `threads` / `messages` /
`runs` / `events` / `approvals` / `tool_calls` / `sessions` / `usage` / `audit_log`，外加
`ALTER TABLE tasks ADD COLUMN thread_id`。`bot_folders` / `chat_groups` 由 D01 建（不是 D03）：
`threads.group_id` 是外键，**父表不存在时写入会报 `no such table`**，而
`PRAGMA foreign_key_check` 对空子表查不出来（实测）——所以父表必须与本切片同一步建。

```python
def _migrate_to_v8(conn):
    if _v8_postcondition_met(conn):        # 可重入：对象全在 → 直接返回（SIGKILL 落点）
        return
    backup = _write_v8_backup(conn)        # 事务外：SQLite 备份 API → .v7.bak.tmp → 0600 → rename
    conn.execute("BEGIN IMMEDIATE")        # 自管事务：sqlite3 的 legacy 模式对 DDL 不自动开事务
    try:
        for statement in _V8_DDL: conn.execute(statement)   # 一条语句一项（executescript 会先提交）
        ... tasks.thread_id / _v8_foreign_keys_resolve / PRAGMA foreign_key_check ...
        ... INSERT INTO audit_log（备份 sha256+size、表清单）...
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK"); raise   # 库停在 v7，异常原样抛（AC4）
```

- **为什么是函数步骤而不是 SQL 字符串**：Python `sqlite3` 的 legacy 事务模式**只对 DML** 自动开
  事务；DDL 逐条 `execute` 会一条一条自动提交，`executescript` 更是在执行前先隐式 commit。
  v8 有十二张表七个索引，失败一半就是半套 schema——而 `migrate()` 旧的「对象已存在 → 推进版本」
  兜底会把这种半成品误读成「这一步做完了」。所以自己 `BEGIN IMMEDIATE`，并把那条兜底收窄到
  只对 SQL 步骤生效。
- **可重入的判据是「后置条件」而不是「撞 already exists 就当成功」**：`_v8_postcondition_met`
  检查十二表 + 七索引 + `tasks.thread_id` 全在。只有它能区分「DDL 已提交、版本号没来得及写」
  （返回即可）与「库里有残留对象」（让 DDL 报错回滚）。
- **备份（D7）**：`state.db.v7.bak`，SQLite 备份 API（WAL 里已提交的内容也在内）、`.tmp` + rename
  保证不出现半截文件、`0600`（含全部用户数据，05 §4.1）、**已存在永不覆盖**（崩溃重跑时覆盖
  会拿已迁移的库替掉唯一还原点）、没有用户数据时不写（全新库不该出现 `.bak` 垃圾）。
- **外键两道校验（D8）**：① 结构上逐条 `PRAGMA foreign_key_list` 核父表存在——`foreign_key_check`
  对空子表是空操作，父表缺失它**也返回零行**（实测），所以这条不能省；②
  `PRAGMA foreign_key_check` 全库跑一遍，挡住带病的老库被带进 v8。
- **迁移报告**：成功后在 `audit_log` 写一行（`action='schema.migrate'`、`subject='v7->v8'`、
  `payload_json` 含备份 sha256/size 与表清单）。报告里的校验和是**可复核**的：测试会重新算文件
  的 sha256 与它对比。
- **降级**：没有 down-migration（06 §7 只增不减）。`doctor` 对 `user_version > SCHEMA_VERSION`
  给 `fail`，库一个字节都不动；唯一回退路径是停内核后把 `.v7.bak` 拷回 `state.db`
  （D01 spec §6）——所以 AC6 要证明备份**是可打开的真实 v7 库**，而不只是"文件存在"。
- **D02/D03 的边界**：`repos` 远程列、`worktrees`/`workstreams`/`submissions`/review、
  `candidates → submissions` 由 **D02 追加成 v9**（下一节）；`bots` 重建（全局身份、`folder_id`、
  `deleted_at`）与远程/身份表属于 D03（v10）；`settings` 与 RPC/事件属于 D04。**不要**在 D01 的
  `_V8_DDL` 里顺手建它们——v8 步骤是历史，一个字符都不改。
- **反向注入**：`D01 #1` 拆掉 `runs_active_per_bot`（并发派活保险丝）、`D01 #2` 拆掉
  `threads` 的 exactly-one-target CHECK、`D01 #3` 让 `migrate()` 吞掉函数步骤失败（半套 schema
  被标成迁移完成）——三条都指向 `tests/test_schema_v8.py` 的具名用例。
