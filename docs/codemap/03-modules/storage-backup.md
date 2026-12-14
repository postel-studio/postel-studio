# 03 · storage-backup — `src/postel_studio/storage/backup.py`

> 层 L0（**碰磁盘**）· D05 新增 · 上游：[模块索引](README.md) · 相关：[storage-db](storage-db.md) ·
> [paths](paths.md) · [sessions](sessions.md) · 设计：[18-schema-v8 §6](../../design/18-schema-v8.md#6-migration-plan-v7--v8) ·
> 规格：[D05-backup-restore](../../design/issues/D05-backup-restore.md) ·
> 用户文档：[upgrade-guide](../../upgrade-guide.md)

## 职责

状态根的**备份 / 校验 / 恢复**：把 `state.db`（一致快照）+ `transcripts/*.jsonl` +
`github/account.json` 打进一个带 `manifest.json`（逐文件 `size`/`sha256`）的目录；恢复时**先核完
所有 checksum 与 schema 版本，再动状态根**；并报告 `.vN.bak` 迁移快照的保留状态——**从不删它们**。

**为什么单独一个文件而不是塞进 `db.py`**：`storage/db.py` 在同一波次里被 D02/D03/D04a 反复改
（append-only 的迁移步骤、`SCHEMA_VERSION` 的钉点、反向注入的锚点），而且它的职责是「schema + 迁移」，
不是「把一个目录搬来搬去」。备份要碰的是**整个状态根**（几种不同一致性的文件），与那次并发改动的
交集只有一个常量（`SCHEMA_VERSION`）。

**分层一句话**：L0 的文件层。它只 import 标准库（`sqlite3` / `hashlib` / `json` / `pathlib`）、
`storage.db.SCHEMA_VERSION`、`storage.paths` 的权限常量与原子写、`security.redact.contains_secret`。
`gate-layers.py` 的 `"storage/backup.py"` 条目禁止它认识 `api` / `web` / `gitops` / `remote` /
`runtime` / `agent` / `orchestrator` / `diagnostics` / `memory` 以及 `subprocess` / `socket`——
「备份命令」不该顺带把内核或网络拉起来。

## 状态根里有什么（备份的输入清单是这张表）

| 路径 | 内容 | 进备份？ |
|---|---|---|
| `state.db` (+ `-wal` / `-shm`) | 内核索引（绑定/会话/提交/评审/远程引用） | **是**，快照（WAL 内容已在里面） |
| `transcripts/<thread>.jsonl` | 只追加的消息原文（R06 D4） | **是**，逐字节 |
| `github/account.json` | token-free 账户元数据（G02 D7） | **是** |
| `state.db.vN.bak` / `.tmp` | 迁移快照 | 否（`retention_report` 报告，见 §保留策略） |
| `vault/`（`vault.json` + `master.key`） | 加密后的 token 与主密钥 | **否，永不** |
| `token` / `kernel.lock` / `server.json` / `logs/` / `audit.jsonl` | 进程期凭据、锁、就绪标记、日志、权限审计 | 否 |

`omitted` 这个元组就是这张表的机器版，逐项写进 manifest：备份是**自描述的**，用户能一眼看出
"我的 token 不在这里"。

## 符号表

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `OMITTED` | 69 | 不备份的项（vault/主密钥/令牌/锁/日志/审计/`.vN.bak`/wal/shm） | manifest、`render_backup` |
| `BUSY_TIMEOUT_SECONDS` | 93 | 只读检查的等锁时间（「忙不是坏」） | `_open_quiet` |
| `BackupError` | 96 | 拒绝/失败的唯一异常；`code` 是契约，`message` 可变 | CLI、测试 |
| `PayloadFile` | 106 | 一个载荷文件：相对路径 + 大小 + sha256 | `Manifest`、`Verified` |
| `Manifest` | 115 | `manifest.json` 的解码结果（`payload()` 写回） | `_read_manifest`、`create_backup` |
| `RetainedSnapshot` | 145 | 一个 `.vN.bak`/`.tmp`：名字、大小、版本、是否不完整；`keep_reason` 就是保留策略的人话 | `retention_report`、`render_backup` |
| `BackupReport` | 165 | 一次 `backup` 的结果（目录 + manifest + 保留清单） | CLI、测试 |
| `Verified` | 174 | **已通过校验**的备份（`kind`: `directory` / `raw`） | `restore_backup`、`restore_blockers` |
| `RestoreReport` | 186 | 一次 `restore` 的结果（恢复了什么、旧状态搬去哪、缺哪些 vault 条目） | CLI、测试 |
| `_open_quiet(...)` | 245 | 只读打开一个已有库且**不在旁边留 `-wal`/`-shm`**（`query_only=ON`，不是 `mode=ro`） | 所有校验路径 |
| `_snapshot_database(source, target, *, timeout)` | 284 | 用 `Connection.backup` 拍一致快照：读连接只读、写连接切 `journal_mode=DELETE`、`.tmp` 校验后 rename、返回版本 | `create_backup` |
| `default_backup_root(state_root)` | 330 | 默认目标根：状态根的**兄弟** `<状态根>.backups`（D3） | CLI、测试 |
| `_collect_payloads(state_root)` | 358 | 列出**存在**的载荷（db、排序后的 transcripts、account）；目录/符号链接不复制 | `create_backup` |
| `_safe_reference(name)` | 382 | 一个引用名能不能进 manifest：形状 **且** 不含凭据形态（`contains_secret`） | `vault_references` |
| `vault_references(snapshot)` | 394 | 快照里 `remote_accounts.token_ref` 的**条目名**（老库没有这张表 → 空） | `create_backup` |
| `retention_report(state_root)` | 411 | 列出 `.vN.bak`/`.tmp`（版本、大小、不完整标记）。**只读、不删** | `create_backup`、CLI |
| `create_backup(state_root, *, out, now, timeout)` | 429 | 备份本体：空库/新 schema/落在状态根内都拒；失败删**本次创建**的目录；manifest 最后写 | CLI、测试 |
| `safe_payload_path(raw)` | 545 | **唯一**载荷路径闸门（U26 从 `_safe_relative` 提出来的公开函数）：绝对路径/`..`/反斜杠/NUL/非三种载荷形状一律 `BACKUP_INVALID` | `_read_manifest`、`api/bundle.py` 的归档条目白名单 |
| `_safe_relative(item)` | 533 | manifest 条目的 `path` 字段 → `safe_payload_path`（同一条判据，不再有第二份） | `_read_manifest` |
| `_read_manifest(directory)` | 556 | 读并校验信封（format/format_version/schema_version/files 形状) | `verify_backup` |
| `_verify_files(directory, manifest)` | 617 | 逐文件核 size + sha256（**先验后用**的核心） | `verify_backup` |
| `_verify_database(path, expected_version)` | 634 | 快照：可打开、`integrity_check=ok`、版本等于 manifest、不超内核、有 `repos` 表 | `verify_backup` |
| `_verify_raw_snapshot(path)` | 658 | 裸 `.vN.bak`：SQLite 头 + 完整性 + 是 Postel 库 + 版本不超内核 | `verify_backup` |
| `verify_backup(source)` | 680 | 目录或裸文件 → `Verified`；**只读** | CLI `--check`、`restore_backup` |
| `kernel_running(state_root)` | 720 | `kernel.lock` 里的 pid 还活着吗（复用 `paths.read_lock_pid` / `pid_alive`） | `restore_backup`、`restore_blockers` |
| `restore_blockers(source, *, state_root)` | 735 | `--check` 的人话阻断项（与 `restore` 判据同源） | CLI |
| `_move_aside(path, *, stamp)` | 764 | 把冲突文件 rename 成 `<name>.pre-restore-<stamp>`（`-2` 防撞）。**永不删除** | `restore_backup` |
| `restore_backup(source, *, state_root, force, now, check)` | 824 | 恢复本体：校验 → 阻断项 → 搬开旧状态 → 原子写 → 复核 sha256/integrity | CLI、测试 |
| `render_backup(report, *, state_root)` | 917 | `backup` 的人类可读输出（含 checksum 前缀、omitted、保留策略） | CLI |
| `render_restore(report)` | 948 | `restore` 的输出（含"旧状态搬到哪里"与缺失的 vault 条目） | CLI |
| `FORMAT` / `FORMAT_VERSION` | 47/49 | manifest 的信封标识与版本；更新的 `format_version` 一律 `BACKUP_INCOMPATIBLE` | `_read_manifest`、测试 |
| `MANIFEST_NAME` / `DATABASE_PAYLOAD` / `ACCOUNT_PAYLOAD` | 50/51/59 | 三个载荷文件名（`state.db`、`github/account.json`） | 备份/恢复两侧 |
| `ERR_*`（`BACKUP_EMPTY_STATE` … `RESTORE_VERIFY_FAILED`） | 82-90 | 稳定错误码（07 §1.3 的**非帧**码表） | CLI 的 stderr、测试的断言 |

## 关键决策与理由

### U26：`.postelbundle` 复用的就是这份清单，不是第二套备份

`api/bundle.py` 的 `bundle.export` 直接调 `create_backup` 再把写出来的目录装进 zip
（`state.db` 用 `ZIP_STORED`，文本载荷 `ZIP_DEFLATED`）；`bundle.import` 的预检把 zip 白名单解到
私有临时目录后调**同一个** `verify_backup`，并且要求归档条目集恰好等于
`{manifest.json} ∪ manifest.files`（`verify_backup` 自己不看多余文件）。暂存目录就是一份普通
的 D05 备份目录，由未改动的 `restore_backup` 换入。所以加字段/改清单格式时，导出、预检、暂存
与 CLI restore 四处一起动；`safe_payload_path` 是 restore 与 import 共用的路径判据。

### 为什么数据库快照走 `Connection.backup`，而不是 `shutil.copy`

`state.db` 是 **WAL** 模式：已提交的页可能还在 `-wal` 里，`copyfile` 只拿主文件会丢掉它们；而
`-wal` + 主文件的"两份一起拷"又不是原子的（拷贝期间还在写）。`Connection.backup` 是 SQLite 自己
的一致性拷贝：含 WAL 里已提交的内容、不阻塞写、目标是一个自洽的单文件。迁移快照
（`_write_v8_backup` 等）早就是这个做法，备份沿用它而不是发明第二套。

拷贝完成后目标库切 `journal_mode=DELETE`：备份必须是**一个文件**，否则用户把备份拷到另一台机器时
很容易漏掉 `-wal`，恢复出来的库"少一段"。`_snapshot_database` 还会删掉 staging 旁边可能出现的
`-wal`/`-shm`，再 `0600` + 同目录 rename。

### 为什么只读检查用 `query_only=ON` 而不是 `mode=ro`

实测：URI 的 `mode=ro` 打开一个 **WAL** 库时，SQLite 仍会在库旁边建 `-wal`/`-shm`。那会让
「只读校验」在状态根或备份目录里凭空多出两个文件——`restore` 的「一个字节都不写」承诺、备份目录的
checksum 清单（多出来的文件不在 manifest 里）都会被它破坏。`PRAGMA query_only=ON` 是一个**写不进去
的会话**（普通打开 + 拒绝对数据/结构做任何修改），实测不产生旁路文件。`doctor` 用 `mode=ro`
（S19 D2）是另一回事：它明确允许读，且从不宣称目录不变。

### 为什么备份目录是状态根的**兄弟**，且拒绝 `--out` 落在状态根里

恢复的第一步就是替换状态根的内容。一份放在状态根里的备份会被它自己要防的那一步毁掉——这不是
"不推荐"，是逻辑上不可能完成的任务。所以默认目标是 `<状态根>.backups/<UTC 时间戳>`，且
`BACKUP_INSIDE_STATE_ROOT` 在写任何东西之前拒绝。时间戳同秒撞车加 `-2`/`-3`：**永不覆盖**已有备份
（同 v7/v8/v9 快照的 first-run-wins 纪律）。

### 为什么 manifest 最后写，且它是校验的事实源

`manifest.json` 出现 == 这份备份完整。`restore` 先读它，再逐文件核 `size`/`sha256`，然后才打开
数据库核 `integrity_check` / `user_version` / `repos` 表——**全部通过之后**才动状态根。任何一步失败
都在下笔之前拒绝（`BACKUP_CORRUPT` / `BACKUP_INVALID` / `BACKUP_INCOMPATIBLE`），状态根 file-for-file
不变。这是 D01 D8「报告里的校验和必须可复核」那条纪律的延伸：不能被验证的备份只是装饰。

manifest 里的路径是**本工具写得出的三种形状**（`state.db` / `github/account.json` /
`transcripts/<name>.jsonl`）之一，绝对不是"往状态根里随便写文件"的通道：`../escape`、绝对路径、
反斜杠、重复项、别的形状全部 `BACKUP_INVALID`。这条是恢复路径上最重要的一行。

### 为什么恢复只搬不删

`--force` 时冲突的 `state.db`（连同 `-wal`/`-shm`）与冲突的载荷文件被 rename 成
`<name>.pre-restore-<stamp>`，命令把新名字打印出来。理由有两条：① 09 §5「永不自动删用户文件」对
备份工具最严格——用户正是在"我搞砸了"的时刻使用它；② 错误的回退本身应该可逆。旧的 `-wal`/`-shm`
**必须**跟数据库一起搬走：一个旧的 WAL 留在新库旁边是静默的数据损坏，不是"残留文件"。

### 为什么 `.vN.bak` 只报告、不清理

迁移快照是回退一次升级的**唯一**凭据（没有 down-migration，D01 D9）。自动清理它省下的磁盘空间
（一份库的大小）远小于它可能造成的后果。所以 `retention_report` 只列（名字、大小、版本、
`.tmp` 标记为不完整），`render_backup` 打印每一条的「什么时候可以删」，`rm` 由用户自己执行。
规则本身写在 [upgrade-guide §保留策略](../../upgrade-guide.md#the-vnbak-retention-rule) 与 doc 18 §6.2。

### 为什么恢复也接受裸 `.vN.bak`（`kind="raw"`）

"回退一次升级"若要求用户背一段 `mv`/`cp`/`rm -f` 的咒语，那这段咒语就会在各处（issue、聊天、文档）
长出互相矛盾的版本——D03 spec §7 里那段手写命令就是证据。把裸快照做成 `restore` 的合法输入，等于把
那段咒语变成有校验、有输出、有测试的一条命令：SQLite 头 + `integrity_check` + `repos` 表 +
版本不超内核，就是它的验证。

### 为什么备份的文案是英文

`docs/LANGUAGE.md` 规则 3：新用户表面（本文档引用的命令输出）用英文。老命令（`serve` / `doctor`）
的中文输出不动——它们要整体翻译，不在这一刀里制造第二套双语文案。

## 修改须知

| 你要改… | 还要连带改 |
|---|---|
| 载荷清单（哪些文件进备份） | `OMITTED`、`_collect_payloads`、`_resolve_payload`、`_safe_relative`（三处形状必须一致）、`upgrade-guide` 的表、`manifest` 的 `omitted` 断言 |
| manifest 字段 / `FORMAT_VERSION` | `_read_manifest`、`Manifest.payload`、spec §5、D05 的测试（字段名是契约） |
| 错误码 | 07 §1.3 的**非帧**码表 + `upgrade-guide` §「restore 拒绝什么」+ 测试断言的 `code` |
| 只读打开方式 | `_open_quiet` 的 docstring 与 `test_backup_refuses_a_destination_inside_the_state_root`（它会抓"只读校验留下 `-wal`"） |
| 保留策略 | spec D9、doc 18 §6.2、`RetainedSnapshot.keep_reason`、guide 的保留表 |
| `SCHEMA_VERSION` | 本模块的 `_verify_database` / `_verify_raw_snapshot` 都是"不许超过内核"，跟着 `storage/db.py` 走，无需改 |

**不要**把备份逻辑挪进 `storage/db.py`（并发的 schema 改动正压在那份文件上），**不要**让它 import
`api`/`runtime`（`gate-layers.py` 会红，且 `postel-studio backup` 会为了拷一个文件把内核拉起来），
**不要**把 `mode=ro` 换回 `_open_quiet`（会在备份目录里留下 manifest 没列的文件）。

## 测试

| 测试 | 守什么 |
|---|---|
| `tests/test_backup_restore.py::test_backup_is_a_verified_self_contained_snapshot` | AC1：目录结构、`0600`/`0700`、单文件快照、`integrity_check`、manifest 的 size/sha256 |
| `tests/test_backup_restore.py::test_backup_contains_no_secret_material` | AC2：vault/主密钥/令牌/锁/日志/审计/`.vN.bak` 都不进备份；`token_ref` 里的凭据形态被写成 `<invalid reference>` |
| `tests/test_backup_restore.py::test_backup_of_an_empty_state_root_is_refused_and_writes_nothing` | AC3：`BACKUP_EMPTY_STATE` 且一个文件都不建 |
| `tests/test_backup_restore.py::test_backup_while_a_writer_holds_an_uncommitted_transaction` | AC4：算「已提交」的快照、来源库字节不变 |
| `tests/test_backup_restore.py::test_backup_then_wipe_then_restore_round_trips_every_row` | AC5：清空状态根后恢复，行/ schema / transcript 一致，`doctor` 无 fail，`RepoStore`/`BotStore` 可用 |
| `tests/test_backup_restore.py::test_restore_refuses_a_tampered_transcript` 等 5 条 | AC6：截断/同长度篡改/缺文件/坏 manifest/越界路径，状态根 file-for-file 不变（反向注入 `D05 #1`） |
| `tests/test_backup_restore.py::test_restore_refuses_an_incompatible_backup` / `::test_restore_accepts_an_older_schema_backup_and_the_next_start_migrates_it` | AC7：更新的信封/schema 拒绝；老 schema 接受并在下次启动迁移 |
| `tests/test_backup_restore.py::test_restore_over_an_existing_state_requires_force_and_keeps_the_old_one` | AC8：无 `--force` 拒绝；有则逐个 `.pre-restore-*`，旧的 `-wal` 一起搬走 |
| `tests/test_backup_restore.py::test_restore_refuses_while_the_kernel_is_running` / `::test_restore_check_reports_blockers_without_writing` | AC9：活内核拒绝（反向注入 `D05 #3`）；`--check` 不写任何东西 |
| `tests/test_backup_restore.py::test_a_raw_migration_snapshot_is_restorable` / `::test_a_file_that_is_not_a_postel_snapshot_is_refused` | AC10：裸快照可恢复；非 SQLite / 非 Postel / `.tmp` 拒绝 |
| `tests/test_backup_restore.py::test_a_failed_migration_at_any_version_leaves_a_restorable_snapshot` | AC11：v8/v9/v10 三步各失败一次 → 旧版本、无残留对象、`.vN.bak` 可用 shipped 命令恢复（反向注入 `D05 #2`） |
| `tests/test_backup_restore.py::test_a_newer_schema_is_refused_by_backup_restore_and_the_kernel` | AC12：`doctor` fail + 内核 `SCHEMA_TOO_NEW` + 备份/恢复 `BACKUP_INCOMPATIBLE`，库一个字节没变 |
| `tests/test_backup_restore.py::test_backup_reports_retention_and_never_deletes_a_snapshot` | AC13：`.vN.bak`/`.tmp` 被报告、带策略、不被复制、不被删除 |
| `tests/test_backup_restore.py::test_vault_reference_shape_matches_the_vault` | 防漂：本模块的条目名正则与 `security/vault.py:_ENTRY_NAME_RE` 必须一致 |
| `tests/test_schema_v10.py::test_newer_schema_is_refused_by_doctor_and_left_untouched` | AC12 的另一半：内核 `SchemaTooNewError`（D05 扩展，不重复既有断言） |
| `tests/test_smoke.py`（既有） | CLI 子命令仍能解析（`backup`/`restore` 走函数内 import，`version`/`--help` 不为它加载 sqlite3） |
