# 03 · workstreams — 分支分配与 Bot 派活（V03）

> Layer **L3**（`workstream_service.py` 编排）+ **L0**（`domain/workstreams.py` 纯词汇、
> `storage/workstream_store.py` 持久化）· 292 + 335 + 586 lines · Upstream:
> [module index](README.md) · Related:
> [worktree-provider](worktree-provider.md)（V02：分支的唯一创建者 + 租约）、
> [storage-db](storage-db.md)（v9 `workstreams` 表 / CHECK / `workstreams_repo_branch`）、
> [state](state.md)（D04a 的 id 派生 token）、[gitops](gitops.md)（只读探测：`resolve_commit` /
> `run_git`）、[19 §2](../../design/19-repo-domain.md)、[18 §3.2](../../design/18-schema-v8.md)、
> [V03 spec](../../design/issues/V03-workstreams.md)

## Responsibility

doc 19 §2 的 workstream：一个 `(repo, bot)` 在某个仓库里**只有一条**活跃分支
`bot/<bot-slug>/<ulid>`，从默认分支的某个 `base_sha` 切出；`abandon` 之后分支与提交都留着；
主分支动过没有，以**数据**形式交给 V04/V05（不自动 rebase）。三个文件各管一件事：

- `domain/workstreams.py`（L0，纯）：分支名策略（`workstream_branch`）、id 形状与大小写归一
  （`normalize_workstream_id`）、状态机（`WORKSTREAM_TRANSITIONS`）、行值类型
  `WorkstreamRecord`、store Protocol、类型化 `WorkstreamStateError`。**无 IO**：不碰 SQLite、
  路径、子进程，连 `pathlib` 都不需要。
- `storage/workstream_store.py`（L0，SQLite）：只写 `workstreams` 一张表。一个 `(repo, bot)`
  只有一条活跃 workstream 的**预检查 + INSERT 在同一个 `BEGIN IMMEDIATE` 里**（v10 没有对应的
  部分唯一索引，见 spec D6/Q2）、`workstreams_repo_branch` 冲突映射成 `WORKTREE_CONFLICT`、
  `abandon` 写成 `UPDATE … WHERE state = 'active'`（并发下只有一个赢家）。**不改
  `storage/db.py`**，schema 仍是 v10。
- `workstream_service.py`（L3，无框架）：`allocate` / `abandon` / 查询 / `freshness` /
  `acquire_request`。git **只读**（`gitops.resolve_commit`、`gitops.run_git` 的
  `merge-base --is-ancestor`）；错误投影到 07 §1.3 的既有码；**不 import `api`**（D04b 接帧）。

为什么另起三个文件而不是扩 `models.py` / `storage/db.py` / V02 的 provider：

- **分支名是契约**，出现在 store、service、测试与（将来的）D04b 四处；一个 builder
  （`workstream_branch`）才能保证它们不各拼一遍。
- **`storage/db.py` 正被别的 lane-D 切片改**，而 V03 只要一张表。Protocol 放在 `domain/`
  （L0、纯）而不是 service：这样 store 只依赖**下层**，不需要 V02 那条 `storage → gitops`
  的同层例外（gate-layers 里两个文件的登记就能看出这个差别）。
- **V02 是唯一的分支创建者**。`allocate` 只记录 `(branch, base_sha)`，不跑 `git worktree add`：
  分支由 V02 的 `acquire` 在第一次检出时创建，于是「分支从哪个 base 切出」只有一个执行点。

## Files

| File | Lines | Content |
|---|---|---|
| `domain/workstreams.py` | 292 | 错误码常量、`WORKSTREAM_ID_PREFIX` / `WORKSTREAM_ULID_LENGTH`、`BRANCH_PREFIX`、三个正则、`WORKSTREAM_STATES` / `WORKSTREAM_TRANSITIONS`、`new_workstream_id` / `is_workstream_id` / `normalize_workstream_id` / `workstream_ulid` / `workstream_transition_ok` / `bot_slug` / `workstream_branch` / `is_workstream_branch`、`WorkstreamStateError`、`WorkstreamRecord` / `BotFacts` / `WorkstreamAbandonment`、`WorkstreamStateStore` Protocol |
| `storage/workstream_store.py` | 335 | `WorkstreamStore`：get/list_for_repo/list_for_bot/active_for/active_for_bot/bot_facts/bot_for_run/insert/abandon；`_integrity_code` 把索引冲突翻成冻结码；父行预检查 |
| `workstream_service.py` | 586 | `WorkstreamService`：allocate（D4 的 A–H）、abandon（D7）、五个查询、`freshness` / `freshness_for_repo`（D5）、`acquire_request`（D9）；`RepoFactsSource` / `WorktreeLeaseSource` 两个 Protocol |

## 符号表（`domain/workstreams.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `BRANCH_PREFIX` | 60 | doc 19 §2 的 `bot` 命名空间（`gitops/worktrees.py` 的同一常量按分层规则另存一份） | `workstream_branch` |
| `_ULID_BODY_RE` | 64 | Crockford 26 字符，**接受大小写**（小写由 `normalize_workstream_id` 归一到存储形） | `is_workstream_id` |
| `_BOT_SLUG_RE` | 66 | D04a `bot_path_token` 的形状（进分支名前再断言一次） | `bot_slug` |
| `_BRANCH_RE` | 68 | 整条分支名的白名单（前缀 + slug + 小写 ULID） | `workstream_branch` / `is_workstream_branch` |
| `WORKSTREAM_STATES` | 71 | v9 CHECK 的三个值 | store 的写前校验 |
| `WORKSTREAM_TRANSITIONS` | 75 | `active → abandoned \| merged`，两者均终态 | `workstream_transition_ok`、service 的 abandon |
| `new_workstream_id()` | 87 | `ws_` + ULID；`now_ms` / `randomness` 是测试注入口 | service 的默认 id 工厂 |
| `is_workstream_id()` | 96 | 形状判定（不抛、不拼文案） | `normalize_workstream_id`、service 的入参校验 |
| `normalize_workstream_id()` | 109 | 大小写归一到 `ws_` + 大写体；非法返回 `None`（**防两行**） | service 的所有 id 入口 |
| `workstream_ulid()` | 121 | 分支里那 26 个字符（小写） | `workstream_branch` |
| `workstream_transition_ok()` | 129 | 迁移表判定；未知状态 fail closed | service 的 `abandon` |
| `bot_slug()` | 141 | **id 派生**的 slug（`bot_path_token` 小写），不是 Bot 名 | `workstream_branch` |
| `workstream_branch()` | 154 | `bot/<slug>/<ulid>` 的**唯一** builder（V02 用它建 ref） | service、V02 的 `acquire`、测试 |
| `is_workstream_branch()` | 171 | 形状判定（测试与将来的 D04b 校验） | 测试 |
| `WorkstreamStateError` | 181 | store 层拒绝写入时抛的码（service 原样转成自己的异常） | store → service |
| `WorkstreamRecord` | 195 | 一行 `workstreams` 的不可变快照（八字段） | store / service / D04b |
| `BotFacts` | 209 | `(bot_id, deleted)`：派活只需要「存在且没被墓碑化」 | service 的 Bot 检查 |
| `WorkstreamAbandonment` | 217 | `(record, changed)`：`changed=False` = 幂等重试 | store → service |
| `WorkstreamStateStore` | 224 | 持久化 Protocol（9 个方法） | `WorkstreamService.__init__` |
| `INVALID_PARAMS` … `INTERNAL` | 36-43 | 本刀**可能**发出的 07 §1.3 码（不加新码，spec D8） | store / service / 测试 |
| `WORKSTREAM_ID_PREFIX` / `WORKSTREAM_ULID_LENGTH` / `WORKSTREAM_ID_LENGTH` | 50-56 | `ws_` + ULID（与 `wt_` / `cand_` 同一种行前缀） | `new_workstream_id`、`is_workstream_id` |
| `ACTIVE` / `ABANDONED` / `MERGED` | 82-84 | 三个状态名（避免字符串散落） | store / service |

## 符号表（`storage/workstream_store.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `_COLUMNS` | 57 | doc 18 §3.2 的八列，读顺序的唯一来源 | 全部 SELECT |
| `_row_to_record()` | 69 | 行 → `WorkstreamRecord`，状态闭集再断言一次 | 全部读路径 |
| `_integrity_code()` | 86 | 索引冲突 → 冻结码：`workstreams.branch` → `WORKTREE_CONFLICT`，外键 → `REPO_NOT_BOUND`（实测那条消息带 `repo_id`，所以按 **branch** 判） | `insert` |
| `WorkstreamStore` | 103 | 自有 SQLite 连接 + 锁；`workstreams` 的唯一写边界 | service、测试 |
| `insert()` | 211 | **`BEGIN IMMEDIATE` 里**预检查 + INSERT：一个 Bot 一条活跃 → `BUSY`；分支重复 → `WORKTREE_CONFLICT` | service 的 `allocate` |
| `abandon()` | 261 | `UPDATE … WHERE state = 'active'`；`merged` 拒绝、已 abandon 幂等 | service 的 `abandon` |
| `_has_active()` | 313 | D6 的唯一执行点（反向注入 V03 #1 的锚点） | `insert` |
| `_MSG_*` | 60-66 | 固定文案：不含路径 / 用户输入 / SQL（05 §4.2） | 所有拒绝路径 |
| `get()` / `list_for_repo()` / `list_for_bot()` | 138-157 | 按 id / repo / Bot 读（稳定排序） | service 的查询 |
| `active_for()` / `active_for_bot()` | 167-177 | `(repo, bot)` 的活跃行 / Bot 最近更新的活跃行 | service 的 D4-G、`resolve_branch_for_run` |
| `bot_facts()` / `bot_for_run()` | 187-198 | Bot 是否存在/墓碑化；run 属于哪个 Bot | service 的派活检查 |

## 符号表（`workstream_service.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `_REPO_ID_RE` | 65 | 12 位小写 hex（与路径派生同一条 06 §2.1 规则） | `_checked_repo_id` |
| `_RUN_ID_MAX_LENGTH` | 71 | run id 的长度上限（形状由 V02 的 provider 再校验） | `resolve_branch_for_run` / `acquire_request` |
| `WorkstreamServiceError` | 95 | 类型化失败：`code` 是契约 | D04b、测试 |
| `RepoFactsSource` | 108 | 服务需要的 repo 读面（`RepoStore.get` 结构性满足） | 构造注入 |
| `WorktreeLeaseSource` | 114 | 服务需要的 V02 租约查询（`WorktreeStore.leased_for_bot` 结构性满足） | 构造注入、`abandon` |
| `AbandonResult` | 154 | `(record, changed)` | D04b |
| `WorkstreamFreshness` | 162 | `default_branch` / `head_sha` / `base_sha` / `main_moved` / `main_advanced` / `checked`（D5 的真值表） | V04/V05、U06 |
| `WorkstreamService` | 186 | 门面；注入 store / repos / worktrees / clock / emit / id_factory | D04b、测试 |
| `resolve_branch_for_run()` | 233 | 一次 run 应该在哪条分支上干活（`None` 是正常答案） | V04 的派活链路 |
| `allocate()` | 248 | 分支分配（spec D4 的 A–H）：先 identity、再 git 探测、最后落行 | D04b、V04 |
| `_reallocate()` | 310 | 行已存在的一半（同 base 幂等；不同 base / 别人的 id → 冲突） | `allocate` |
| `abandon()` | 332 | `active → abandoned`；租约在则 `BUSY`；**零 git 写**（反向注入 V03 #2 的锚点） | D04b |
| `acquire_request()` | 443 | 组装 V02 的 `AcquireRequest`（branch / base / token 的唯一装配点，D9） | 派活链路、测试 |
| `_require_repo()` | 515 | 行存在 + 路径仍是可用仓库（T25 的判据），否则 `REPO_NOT_BOUND` | allocate / freshness / acquire_request |
| `_default_branch_base()` | 531 | **记录的**默认分支的 head 作为 base（不是 HEAD，spec D3） | `allocate` |
| `_resolve_branch_head()` | 540 | `refs/heads/<branch>` → commit（S5 的唯一 ref→id 入口） | base / 分支探测 |
| `_branch_contains_base()` | 555 | 已存在的分支是否已经包含 base（D4 的 B/C 行） | `allocate` |
| `_is_ancestor()` | 564 | `merge-base --is-ancestor`：**只看退出码**（0/1/≥2 → True/False/None） | 分支采纳与 `freshness` |
| `_emit()` | 581 | 注入的事件 sink（只带 id / 分支 / sha，绝不带路径） | `allocate` / `abandon` |
| `MSG_*` | 72-89 | 常量文案：无路径、无用户串、无 git 本地化输出 | 所有错误 |
| `AllocationRequest` / `AllocationResult` | 123 / 132 | 入参（`workstream_id` 是幂等键）/ 结果（`created`、`branch_existed`） | D04b |
| `get()` / `list_for_repo()` / `list_for_bot()` / `active_for()` | 200-217 | 查询（非法 id → `None`；非法 repo id → `INVALID_PARAMS`） | D04b、U06 |
| `freshness()` / `freshness_for_repo()` | 354 / 359 | 主分支动没动（**只读**，不 rebase） | V04/V05、U06 |

## 为什么这么写（被推翻的方案）

- **没让 `allocate` 去建分支**：分支的创建是 `git worktree add -b` 的副产物，而那是 V02 的写面
  （S7 D5 / T40：把 sha 交给 `worktree add` 会游离 HEAD）。V03 若自己 `git branch`，就会出现
  「分支已存在、checkout 却检不出它」的第二条路径。所以 `allocate` 只**记录**，V02 只**创建**，
  `base_sha` 让两边对得上（`acquire_request` 是唯一装配点）。
- **没把 `main_moved` 定义成 `head != base`**：那样「主分支往前走了一格」会被报成「主分支被改写」。
  spec D5 拆成两个布尔量（`main_moved` = 不再包含 base；`main_advanced` = head 不是 base），
  V05 的 ff-only 集成需要后者。Q1 把这个定义交给 wave lead 复核。
- **没在 `allocate` 里自动 rebase**：doc 19 §2 的 rebase 流程属于 V04/V05（WIP checkpoint 先行）。
  V03 只回答「主分支动没动」，并且 `freshness` 的失败方向是 `checked=False`（**不假装没动**）。
- **没把「一个 Bot 一条活跃 workstream」写进 SQL**：v10 是 M4 的终版 schema，D02 的索引集冻结，
  没有 `(repo_id, bot_id) WHERE state='active'` 的部分唯一索引。所以这条规则是 store 的
  `BEGIN IMMEDIATE` 预检查（与 `BotStore.create` 的全局撞名同一种单写者手法），并且在 spec
  B24 / `test_database_alone_does_not_block_two_active_workstreams` 里**明说**：绕过 store 的
  原始 SQL 能插进去。Q2 是把它搬进 schema 的迁移。
- **没让 service 读 `worktrees` 表**：租约是 V02 的规则。service 只通过
  `WorktreeLeaseSource`（`leased_for_bot`）问一句「有没有 run 占着」，不复制租约判定、不释放
  租约、不碰 checkout。
- **abandon 时脏工作区不拦**：脏不是「有人正在用」，租约才是。doc 19 §1 的 WIP/reset 规则属于
  V02；V03 的 abandon 只做账，未提交的字节一个不动（`test_abandon_keeps_a_dirty_checkout`）。

## 改哪里、连带查什么

| 想改 | 必须一并改/查 |
|---|---|
| 分支名（前缀 / slug / ULID 位置） | doc 19 §2 + `domain/workstreams.workstream_branch` + `BRANCH_PREFIX` 的另一份（`gitops/worktrees.py`）+ V02 的 `_BRANCH_RE` 形状 + `test_branch_format_matches_the_documented_policy` |
| 一个 Bot 一条活跃 workstream | spec D6/Q2 + `WorkstreamStore.insert` 的 `BEGIN IMMEDIATE` + 反向注入 V03 #1 + `test_database_alone_does_not_block_two_active_workstreams`（它记录 **DB 本身不拦** 这个事实） |
| `abandon` 的语义 | doc 19 §2「abandoned keeps the branch」+ 反向注入 V03 #2 + `test_abandon_keeps_the_branch_and_the_commits`；**任何 git 写都要先改 doc 19** |
| `main_moved` / `main_advanced` 的定义 | spec D5 的真值表 + Q1 + `_is_ancestor`（只看退出码）+ V05 的 ff-only 前置条件（doc 19 §5） |
| base 的来源 | spec D3（**记录的**默认分支，不是 HEAD）+ `_default_branch_base` + `test_allocate_uses_the_default_branch_when_head_is_detached`；空仓库必须是 `BAD_BASE_REF` 而不是编一个 sha |
| 错误码 | 07 §1.3 表（**不许新增**）+ spec D8 的映射表 + `tests/test_states.py::test_no_undocumented_code_is_used`（它扫描 `NAME: Final = "NAME"` 常量） |
| `workstreams` 表的列 | `storage/db.py` 的 v9 DDL（D02 拥有）+ `_COLUMNS` + `WorkstreamRecord` + 本页行数表 |
| 接 RPC（D04b） | `WorkstreamServiceError.code` 原样作 `error.code`；`allocate` 的幂等键 `workstreamId` 必须让客户端能看到（否则重试会撞 `BUSY`）；`freshness` 的两个布尔量要一起暴露（Q1） |
| 与 V02 的接线 | `acquire_request()` 是唯一装配点；租约只经 `WorktreeLeaseSource` 问；V03 不创建/不释放租约 |

## 测试

- `tests/test_workstreams.py`（42 个用例，真 git + 真 SQLite + V02 的真 provider）：spec §4 的
  B1–B39 边界矩阵与 §5 的 A1–A27 验收映射逐条落地。
- 反向注入：`tests/test_reverse_checks.py` 的 V03 #1（store 不预检查 → 一个 Bot 两条活跃
  workstream）/ V03 #2（abandon 顺手删分支 → 提交不可达）。
- 层门禁：`scripts/gate-layers.py` 的三个登记（`domain/workstreams.py`、`storage/workstream_store.py`、
  `workstream_service.py`）；`bash scripts/check.sh layers`。
