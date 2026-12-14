# 03 · worktree-provider — Bot 工作区生命周期（V02）

> Layer **L0**（`gitops/worktree_provider.py` 生命周期 + git 子进程；
> `storage/worktree_store.py` `worktrees` 行）· 1056 + 311 lines · Upstream:
> [module index](README.md) · Related: [gitops](gitops.md)（只读探测 + S7/S11 写面）,
> [storage-db](storage-db.md)（v9 `worktrees` 表、CHECK、D02 索引）,
> [paths](paths.md)（`worktree_dir_for_bot`：id 派生路径）,
> [domain](domain.md)（`Repo` / `Bot` 实体）,
> [19 §1](../../design/19-repo-domain.md)（状态机权威）,
> [18 §3.2](../../design/18-schema-v8.md)（表）,
> [V02 spec](../../design/issues/V02-worktrees.md)

## Responsibility

doc 19 §1 的 `absent → ready(clean|dirty) → leased → ready` 生命周期，落在**真 git worktree** 与
v9 `worktrees` 行上。两个文件各管一件、边界不重叠：

- `gitops/worktree_provider.py`（L0，git + 文件系统）：布局校验、`acquire`（创建 / 收养 / 复用 /
  租约）、`release`、`checkpoint`（本地 `wip(...)` 提交）、`reset`（显式确认 + 先 checkpoint 再
  hard reset）、修复 checkout 上限（main + 1）。它**不 import `storage`**，DB 由构造注入的
  `WorktreeStateStore` Protocol 承担。
  **U27**：它还持有全局 `checkoutLimit` 的消费点 —— `_add_checkout`（唯一运行
  `git worktree add` 的地方）在任何 git 写之前数「活着的托管 checkout」（`list_all()` 的行 +
  目录存在），到上限就 `WORKTREE_LIMIT`。上限是构造时注入的 `checkout_limit` 可调用对象，
  由 `api/app.py` 装配成 `lambda: settings_store.read().checkout_limit` —— 每次新建现读，
  所以 `settings.set {checkoutLimit}` 下一次分配就生效。`workstream.allocate` 不建 checkout，
  不消费它。
- `storage/worktree_store.py`（L0，SQLite）：只写 `worktrees` 一张表。租约耦合
  （`state='leased'` ⇔ `lease_run_id`）、一个 Bot 同时只有一条活跃租约（D02 部分唯一索引）、
  claim 幂等、父行（repo/bot/run）预检查都在这里；**不改 `storage/db.py`**。

为什么另起一个模块而不是扩 `gitops/worktrees.py`：那个模块的契约白纸黑字禁止
`--force` 与 `reset --hard`（S7 D5 / S11 D5），而 V02 的 `reset` 必须有且只有一处 destructive
路径。把危险能力放进新文件、用 `confirm` 参数与审计事件围起来，比放宽一个三个切片依赖的契约安全。

## Files

| File | Lines | Content |
|---|---|---|
| `gitops/worktree_provider.py` | 1056 | 布局/路径断言、`WorktreeProvider`（acquire/release/checkpoint/reset/checkouts/acquire_fix_checkout）、错误码常量、类型化结果、`WorktreeStateStore` Protocol、唯一 git 外壳 `_run` |
| `storage/worktree_store.py` | 311 | `WorktreeStore`：get/list/leased_for_bot/insert/claim/release/set_state；`worktrees` 行 ↔ `WorktreeRecord`；DB 完整性冲突 → provider 词汇 |

## 符号表（`gitops/worktree_provider.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `WORKTREE_STATES` | 104 | v9 `worktrees.state` 的五个值（D02 CHECK 的同一份词汇） | store 的写前校验 |
| `_COMMIT_CONFIG` | 165 | 内核提交身份 + `commit.gpgsign=false`（用户的 git 配置不能改结果） | `_commit_checkpoint` |
| `WorktreeProviderError` | 185 | 类型化失败：`code` 是契约 | D04b、测试 |
| `WorktreeStateError` | 194 | store 层拒绝写入时抛的同一套码；provider 原样翻成自己的异常 | `WorktreeStore` |
| `WorktreeRecord` | 220 | 一行 `worktrees` 的不可变快照（十个字段） | store / provider / D04b |
| `AcquireRequest` | 236 | acquire 的入参（ids、`bot_token`、repo 根、base sha、branch、run） | 调用方（未来的 D04b） |
| `WorktreeStateStore` | 315 | 持久化 Protocol（七个方法）；实现见 `storage/worktree_store.py` | `WorktreeProvider.__init__` |
| `release()` | 356 | 清租约；**零 git 写**；脏仍是脏 | D04b |
| `WorktreeProvider` | 430 | 生命周期门面；注入 store/root/clock/emit | D04b |
| `layout_path()` | 494 | `<root>/<repo-id>/<bot-token>`，含 symlink/包含断言（不创建任何东西） | acquire、测试、D04b |
| `_canonical_root()` | 510 | 拒绝非绝对 / symlink / 非目录的 worktrees 根 | `layout_path` |
| `_layout_under()` | 519 | 路径形状 + `resolved != root/repo/token` 的双重断言（反向注入 V02 #2 的锚点） | `layout_path`、fix checkout |
| `_run()` | 616 | **唯一 git 外壳**：字面 argv、`shell=False`、30s、`git_env()`、`stdin=DEVNULL` | 全部 git 调用 |
| `_checkout_state()` | 655 | dirty 的唯一判定（`status --porcelain` 非空；反向注入 V02 #1 的锚点） | acquire / release |
| `_verify_base_sha()` | 686 | base 必须是真实 commit 的完整 object id（`cat-file -e <sha>^{commit}`） | acquire、fix checkout |
| `acquire()` | 1093 | 创建/收养/复用 + 租约；崩溃窗口按 D11 处理 | D04b |
| `_acquire_existing()` | 1148 | 行已存在的一半：租约占用 → `BUSY`；缺目录 → 重建 | `acquire` |
| `_adopt()` | 1207 | 把磁盘上已有的 checkout 落成一行（创建或崩溃收养） | `acquire` |
| `checkpoint()` | 1343 | 本地 `wip(<task>): checkpoint`；clean 时 no-op | run / D04b |
| `reset()` | 1411 | 唯一 destructive 路径：confirm 检查 → WIP checkpoint → hard reset → 审计 | D04b |
| `acquire_fix_checkout()` | 1556 | main + 1 fix 的第二个 checkout（git 注册表计数，`WORKTREE_CONFLICT`） | V04/D04b |
| `layout_path_for()`（V09） | 499 | `<root>/<repo>/<leaf>`：主检出的 `layout_path` 不变，新增 `<token>-wt-<n>` / `<token>-fix-<n>` 叶子 | `create_checkout` / `acquire_fix_checkout` |
| `create_checkout()`（V09） | 832 | 铸造**一个额外**检出（下一个空闲 `-wt-<n>`），写行；目录/注册被占 → 换下一个 n，从不删别人的东西 | `WorktreeLifecycle.create` |
| `reselect()`（V09） | 905 | 重新选中**一个已有**检出：真实状态、可选租约、同样的 `workspace.acquired`/`dirty` 事件 | `acquire` / `create` |
| `claim_worktree()` / `release_worktree()`（V09） | 976 / 1017 | 按 id 取/还租约（`worktrees_active_lease_per_bot` 仍是"每 Bot 一条"） | 服务层 |
| `checkpoint_worktree()`（V09） | 1372 | 按 id 做 `wip(<task>): checkpoint`（移动时对**源**检出用） | `WorkspaceLifecycle.move` |
| `recreate_checkout()`（V09） | 1006 | 检出消失时按记录的叶子/分支/base 重建（B12/B18），有内容就 `WORKTREE_CONFLICT` | `WorktreeLifecycle._ensure_checkout` |
| `reclaim_stale_leases()`（V09） | 1053 | 启动期清掉"run 已不在跑"的租约，状态以 git 为准；否则崩溃的 chat run 会永久占住检出 | `api/app.py` |
| `WORKTREE_LIMIT`（U27） | — | 07 §1.3 的 429：全局 `checkoutLimit` 达到时的码（D04b 的 per-workstream fix 上限已用同一个码） | `_check_checkout_limit` → `WorktreeLifecycle._translated` → 帧 |
| `MSG_CHECKOUT_LIMIT`（U27） | — | 全局上限的固定文案模板，`.format(limit=…)` 让消息**写出配置的那个数字** | `_check_checkout_limit` |
| `live_checkout_count()`（U27） | — | 状态根里活着的托管 checkout 数：state ∉ {absent, released} 且记录目录存在（D4）；不含用户主工作树 | `_check_checkout_limit`、测试 |
| `_record_is_live()`（U27） | — | 单行的存活判据（state + `Path.is_dir()`） | `live_checkout_count` |
| `_check_checkout_limit()`（U27） | — | 读注入的上限（`None` = 直连单测无上限），`live >= limit` → `WORKTREE_LIMIT`；在 `_add_checkout` 的**第一行** | `_add_checkout` |
| `_add_checkout()`（U27 起带闸） | — | 唯一 `git worktree add`：先过全局上限，再查分支占用；主 acquire / `create_checkout` / `acquire_fix_checkout` / `recreate_checkout` 全走它，所以没有绕过的分配帧 | `acquire`、`create_checkout`、`recreate_checkout`、`acquire_fix_checkout` |
| `INVALID_PARAMS` / `BUSY` / `WORKTREE_CONFLICT` / `ADAPTER_UNAVAILABLE` | 78-90 | 错误码常量：**只用 07 §1.3 已登记的码**（V02 D9/Q2：doc-19 的冻结名由 D04b 登记，V02 映射到 `BUSY` / `WORKTREE_CONFLICT`） | `WorktreeProviderError`、D04b 的 RPC 映射、测试 |
| `MSG_*` | 98-118 | 固定文案：不含路径/用户输入/git 本地化输出（05 §4.2） | 所有错误路径 |
| `_REPO_ID_RE` / `_BOT_TOKEN_RE` / `_OBJECT_ID_RE` / `_BRANCH_RE` / `_TASK_RE` | 125-137 | 进路径或 argv 前的形状白名单 | `layout_path` / `acquire` / `checkpoint` |
| `AcquireResult` / `ReleaseResult` / `CheckpointResult` / `ResetResult` | 226-257 | 类型化结果（`reused`/`created`/`dirty`/`wip_commit`/discarded hash） | 调用方、测试 |
| `CheckoutEntry` / `FixCheckoutResult` | 260-280 | git 注册表里的 checkout（main/fix）与 fix checkout 结果 | Workspace 面板（U06） |

## 符号表（`storage/worktree_store.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `_COLUMNS` | 60 | doc 18 §3.2 的十列，读顺序的唯一来源 | 全部 SELECT |
| `_integrity_code()` | 94 | SQLite 冲突 → provider 词汇（`worktrees.bot_id` 唯一索引 → `BUSY`） | `insert` / `claim` |
| `WorktreeStore` | 108 | 自有 SQLite 连接 + 锁；`worktrees` 的唯一写边界 | `WorktreeProvider`、测试 |
| `insert()` | 240 | 新行：state 闭集 + 租约耦合先校验，父行（repo/bot/run）先查；失败不留行 | `_adopt` |
| `claim()` | 288 | ready/dirty/absent → `leased`；同一 run 幂等；另一个 run → `BUSY` | `acquire` |
| `release()` | 309 | 一次 UPDATE 同时清 `state` 与 `lease_run_id`（D02 CHECK 的两半） | `release` |
| `set_state()` | 329 | 非租约态写入；`leased` 在这里被拒绝（只能走 claim/release） | acquire/checkpoint/reset |
| `get()` / `list_for_repo()` / `leased_for_bot()` | 139-157 | 按 v9 唯一键 / repo / 活跃租约读行 | provider 的读路径 |
| `list_all()`（U27） | — | 整个 `worktrees` 表（跨 repo / Bot，按 `created_at, worktree_id` 稳定排序）——只读；U27 的全局上限计数来源 | `WorktreeProvider.live_checkout_count` |

## 为什么这么写（被推翻的方案）

- **没把 `WorktreeStore` 塞进 `storage/db.py`**：那一层同时被别的 lane-D 切片改，而且 V02 只需要
  一张表。新 store 复用 `open_state_db` 的迁移结果，不改 D02 的 DDL/索引——schema 的唯一事实源
  仍在 `db.py`。
- **没让 provider 直接调用 `storage.paths`**：gitops 不认识 storage（否则会出现
  `gitops → storage` 的反向边）。根与路径由调用方注入/传入形状，provider 自己再断言一次
  「解析后的路径 = `<root>/<repo>/<token>`」；`layout_path()` 与 `storage.paths.worktree_dir_for_bot`
  的一致性由测试对账（`test_provider_layout_agrees_with_storage_paths`）。
- **dirty 不落库**：`worktrees.state` 是生命周期（leased 时无法同时表达 dirty）。dirty 永远从
  `git status --porcelain` 现算；行里的 `ready/dirty` 只是「非租约态下最后一次算出的答案」。
- **fix checkout 不是行**：v9 的 `UNIQUE(repo_id, bot_id)` 表示不了同一 Bot 的第二个 checkout
  （D02 冻结）。所以第二个 checkout 只在 git 注册表里，数量用分支前缀数出来（spec D8/Q1）。
- **审计 sink 注入而不是写 `audit.jsonl`**：`storage.paths.append_audit` 是 storage 能力；
  gitops 直接写文件会破坏「gitops 不碰状态根文件」的边界。事件/审计 payload 只带 id、分支、
  计数与 sha256——测试扫描过它们不含绝对路径（05 §4.2）。
- **不加静默清理**：没有 `--force`、没有 `clean -x`、没有 `worktree prune` 之外的删除；唯一删目录的
  地方是「本次调用刚创建、且行插入被拒」的回滚（`_rollback_created_checkout`）。

## 改哪里、连带查什么

| 想改 | 必须一并改/查 |
|---|---|
| `acquire` 的状态迁移 | doc 19 §1 + D02 的 CHECK/部分唯一索引 + V02 spec D3/D4 + `test_acquire_*` / `test_second_acquire_*` |
| `reset` 的破坏性 | doc 19 §1「explicit reset」+ doc 11 D11「只在 Bot 自己 checkout」+ 反向注入 V02 #1 的邻居；确认 WIP 先于 hard reset |
| dirty 判定 | `_checkout_state` 是唯一入口；反向注入 V02 #1 钉住它；`release` 只读不写（05 §4 红线） |
| 布局 / 路径 | `storage.paths.worktree_dir_for_bot`（D04a）+ `layout_path` 的双重断言 + 反向注入 V02 #2 + 05 §3.2 路径红线 |
| 租约 | D02 的两个约束 + `WorktreeStore.claim/release` + D04b 的错误码登记（`BUSY` 不在 07 表里是**故意**） |
| `worktrees` 表的列 | `storage/db.py` 的 v9 DDL（D02 拥有）+ `_COLUMNS` + `WorktreeRecord` + 本页 |
| 接 RPC（D04b） | 帧参数只传 id + 已解析的 base sha；`WorktreeProviderError.code` 原样作 `error.code`；07 §1.3 补三行 + `ERROR_TEXT` |
| 全局 checkout 上限（U27） | **只在 `_add_checkout` 里加闸**（复用/收养/领租约/retarget 不经过它）；计数口径 = D4（活行 + 目录存在）；上限从构造注入的 `checkout_limit` 现读（`app.py` 绑 `settings_store.read().checkout_limit`）；新加 mint 路径时确认它最终仍调 `_add_checkout`；07 §1.3 / §4.14.10 / `tests/test_u27_local_account_checkout_cap.py` |

## 陷阱

- **一个 Bot 同时只有一条运行中的 `runs` 行**（D01 的 `runs_active_per_bot` 部分唯一索引）。
  写测试给同一 Bot 造两条 `running` run 会撞索引；第二条用终态（`done`）——V02 的租约测试就吃过
  这一口。
- **类里有 `def list()` 时，类体内的 `list[...]` 注解会被 mypy 解析成那个方法**（`valid-type`）。
  `WorktreeRecords` / `CheckoutEntries` 两个模块级别名就是为此存在的；新增返回列表的公开方法时
  用别名，别把方法改名成非 `list` 的另一个词（D04b 的 RPC 名是 `worktree.list`）。
- **`git worktree list --porcelain` 的中文 `prunable` 行**：判定只认字段前缀（`gitops/worktrees.py`
  纪律 3），本模块沿用 `WorktreeEntry`，不解析 git 文案。
- **`list_worktrees` 的路径比较要 `resolve()` 两边**：`/tmp` 之类在有的机器上是 symlink，字面
  比较会把「自己的 checkout」判成别人的。
- **`remove_worktree` 拒绝脏 checkout 是特性不是 bug**（S7 纪律 1）：V02 只在刚创建、还没写东西的
  回滚路径上调用它，静默失败也只会留下一个空目录。
