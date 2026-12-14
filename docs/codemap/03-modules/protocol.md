# 03 · protocol — D04 RPC core（帧方法 / 事件 / caps / 错误码）

> 层 L0–L3（见每个文件的层注册）· 上游：[模块索引](README.md) · 相关：[gateway](gateway.md) · [frames](frames.md) · [errors](errors.md) · [07 §4.14](../../design/07-api-contract.md#414-d04-rpc-core方法--事件--caps全部为新增行) · [D04 spec](../../design/issues/D04-rpc-core.md)

## 职责

D04 的协议核心：把 doc 18 §5 里**已有服务支撑**的那一半方法接上 WS 帧，并把一条真实 run 的
运行时事件落库、映射成事件 topic 发出去。七个文件、一条纪律——**handler 只吃 `dict`、吐
`dict`/`list[dict]`，码只从 07 §1.3 出**：

1. 纯协议词汇（caps / 参数校验 / payload 形状 / settings 合并）在 `domain/protocol.py`；
   **U27** 的两个 settings 键（`localIdentity` / `checkoutLimit`）也只在这里写规则：
   `valid_local_identity_name` / `valid_local_identity_color` / `valid_checkout_limit` 被
   `merge_settings`（写）与 `settings_from_mapping`（读、逐字段 fail-soft）共用一份；
2. 只有 D01/D03 建好、但**还没有 store**的那几张表的读写绑定在 `api/protocol_store.py`
   （spec §1.1 U-D04-1：R06 会把它吸收进 `storage/`）；
3. 载荷构造、错误翻译各一个小文件（`protocol_payload.py` / `protocol_errors.py`）；
4. handler 按领域分三块：`protocol_rpc.py`（bots/folders/groups/threads/settings/models）、
   `runs.py`（run 编排 + 事件桥）、`repo_rpc.py` / `remote_rpc.py`（V01/G02/G04 之上海一层）。

`worktree.get/reset`、`workstream.*`、`submission.*`、`review.*` **故意不注册**（D04b，V02–V05
未建）；它们回 `UNKNOWN_METHOD`，不是"未支持"的假成功。

## 符号表（`domain/protocol.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `APPROVAL_RULE_EFFECTS` | 140 | U28：`allow / deny / ask`（引擎 vocabulary 是 `always_allow / require_approval / deny`） | `parse_approval_rules` |
| `APPROVAL_RULE_CATEGORIES` | 141 | U28：`fs / exec / git` 闭集 | `parse_approval_rules` |
| `APPROVAL_RULES_MAX` | 142 | U28：最多 50 条规则 | `parse_approval_rules` |
| `ApprovalRulesInvalidError` | 151 | U28：盘上 `approvalRules` 无效；`approval_rules_for_run` 抛它，run 以 `INVALID_PARAMS` 失败 | `runner`、`api/native_runs` |
| `ApprovalRuleSpec` | 160 | U28：一条自定义审批规则（`effect` + 四个匹配器，纯 L0 数据） | `parse_approval_rules`、`runner._approval_rule_for` |
| `require_permission` | 534 | `L3/L4` → `NOT_SUPPORTED`，其它非法 → `INVALID_PARAMS` | bots handler |
| `bounded_bytes` | 618 | UTF-8 安全截断 + `TRUNCATION_MARKER` | 工具输出事件、README |
| `parse_approval_rules` | 962 | U28：`approvalRules` 的唯一校验器（读写共用、all-or-nothing） | `settings_from_mapping`、`merge_settings`、测试 |
| `approval_rules_for_run` | 983 | U28：下一个 run 的自定义规则；带错误时抛错（不静默忽略） | `api/app.py` 的闭包 |
| `PAGE_SIZE_MAX` / `MESSAGE_MAX_CHARS` / `MENTIONS_MAX` | 42/47/54 | D04 冻结的 caps：页 100、正文 200k 字符、mention 10 | 全部 handler、契约测试 |
| `TOOL_OUTPUT_MAX_BYTES` / `TREE_MAX_ENTRIES` / `README_MAX_BYTES` | 58/68/69 | 工具输出 1 MiB、tree 1000 项、README 256 KiB | 事件映射、`repo.*` |
| `THREAD_KINDS` / `RUN_STATES` / `RUN_ACTIVE` / `APPROVAL_MODES` / `SETTINGS_KEYS` | 115/123/126/130/140 | 四个闭集（与 D01/D03 的 CHECK 对齐）+ settings 键 | store、handler |
| `ProtocolError` / `invalid()` / `unsupported()` | 198/211/216 | 纯层拒绝：带 07 §1.3 码，不 import 帧层 | 所有校验函数 |
| `require_id` / `require_text` / `require_list_of_ids` / `page_size` | 125/143/170/202 | 参数形状与 caps（**越界报错不夹紧**；lone surrogate 挡掉） | handler |
| `require_ref` / `require_thread_kind` / `thread_target` | 218/229/237 | ref 形状（复用 `domain.models.ref_name_ok`）、线程 kind、三选一目标 | threads/repo handler |
| `BOT_PAYLOAD_FIELDS` / `bot_payload` | 325/341 | v10 Bot 载荷（恰好 12 字段） | `protocol_rpc` |
| `REPO_PAYLOAD_FIELDS` / `repo_payload` | 360/380 | D04 repo 载荷（16 字段，含能力位） | `repo_rpc` |
| `Settings` / `DEFAULT_SETTINGS` / `settings_from_mapping` / `merge_settings` | 745/807/937/981 | settings 值 + 读时 fail-soft + 写时严格（U28：`approvalRules` 写时严格校验；坏盘值读成 `approvalRules_error` 而不是空列表）；**U29**：`chatPreferences` 四键（`streamReplies` 默认开 / `autoLoadImages` 默认关），`CHAT_PREFERENCE_KEYS` 是写路径的闭集 | `protocol_rpc.SettingsService` |
| `valid_local_identity_name` | — | U27：本机身份名称（1–32 字符、strip 后非空、无首尾空白、无 `Cc` 控制字符） | `merge_settings`、`settings_from_mapping` |
| `valid_local_identity_color` | — | U27：`#RRGGBB` 格式白名单（大小写原样保留） | `merge_settings`、`settings_from_mapping` |
| `valid_checkout_limit` | — | U27：真实整数 1–64（显式拒绝 `bool` / 浮点 / 字符串 / `None`） | `merge_settings`、`settings_from_mapping` |
| `LOCAL_IDENTITY_KEYS` / `DEFAULT_LOCAL_IDENTITY_NAME` / `DEFAULT_LOCAL_IDENTITY_COLOR` / `LOCAL_IDENTITY_NAME_MAX_CHARS` / `LOCAL_IDENTITY_COLOR_RE` / `CHECKOUT_LIMIT_MIN` / `CHECKOUT_LIMIT_MAX` / `DEFAULT_CHECKOUT_LIMIT` | — | U27：闭集/默认/范围各一份（默认 `local` / `#3ec5a8` / `checkoutLimit` 8、范围 1–64） | `Settings`、校验、页面、契约测试 |

## 符号表（`api/protocol_store.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `StoreStateError` | 76 | 写边界拒绝（带码；网关按已登记码转发） | `transition_run` |
| `new_message_id` | 263 | 助手消息 id（流式 delta 与最终行共用） | `runs` || `ProtocolStore` | 484 | 锁 + 一条 SQLite 连接；**只写** D04 拥有的表 | 全部 D04 handler || `ProtocolStore.insert_message` | 750 | 线程内 `MAX(seq)+1` 落消息（唯一索引兜底） | threads / runs || `ProtocolStore.insert_run` | 830 | 插 `queued` run；`runs_active_per_bot` 撞上 → `RUN_BUSY` | runs || `ProtocolStore.transition_run` | 881 | 唯一迁移入口：表里没有的边直接拒绝（终态封死） | runs || `ProtocolStore.append_event` | 1219 | 运行时事件在线程内下一个 `seq` 落库（**发布之前**） | runs `_drive` || `ProtocolStore.list_events` | 1261 | 按线程读回（测试的事件顺序证据 / R06 重放） | 测试、R06 || `ProtocolStore.update_bot_profile` | 1273 | 只写 `bots` 的 7 个可变列（改名走 `BotStore.rename`） | bots handler |
| `ProtocolStore.delete_remote_account` | 1363 | 断开连接时删账户镜像行（不删 `remote_accounts` 以外任何东西） | `remote_rpc` |
| `FolderRow` / `GroupRow` / `ThreadRow` / `MessageRow` | 91/99/108/122 | 四张表的行视图 | payload / handler |
| `RunRow` / `EventRow` / `SessionRow` / `UsageRow` | 135/150/161/173 | 运行时行视图 | runs / session |
| `ProtocolStore.insert_approval` / `decide_approval` | 911/931 | parked ask 的落库（id 用 R05 的确定性 id）与决策回写（`decision`/`decided_at`/`decided_by`） | runs |
| `ProtocolStore.ensure_session` / `set_session_state` | 982/1001 | run 起时惰性建 session、终态置 idle | runs |
| `SettingsStore` / `SettingsStore.read` / `SettingsStore.write` | 1044/1054/1063 | `<状态根>/settings.json`（0600 原子写；坏文件退默认） | settings handler |

## 符号表（`api/protocol_payload.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `FOLDER_FIELDS` / `GROUP_FIELDS` / `THREAD_FIELDS` / `MESSAGE_FIELDS` | 24/25/26/38 | 载荷字段表（契约测试断言"不多不少"） | 测试、handler |
| `RUN_FIELDS` / `SESSION_FIELDS` | 49/63 | run/session 字段表（可选字段按 07 §4.3 缺省不出现） | 测试、runs |
| `folder_payload` / `group_payload` / `thread_payload` / `message_payload` | 75/84/94/109 | 行 → camelCase | handler |
| `run_payload` / `session_payload` | 123/159 | run（含 usage 汇总）/ session 载荷 | runs / threads |

## 符号表（`api/protocol_errors.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `protocol_error_to_frame` | 22 | `ProtocolError` → `FrameError`（同码同文案） | `guard` |
| `guard` / `guarded` | 27/40 | 方法级 / 类级装饰器：D04 service 的公开方法统一翻帧错误 | 五个 D04 service 类 |

## 符号表（`api/protocol_rpc.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `THREAD_TOPICS` | 59 | `thread.subscribe` 的会话级 topic 集合 | gateway 特判 |
| `BotsService` | 87 | bot 的兼容铰链：`repoId` → 已发布 M3 路径；无 → v10 全局身份 | providers |
| `BotsService.create` | 130 | 全局创建走 `BotStore.create`（`bot_<ULID>`、判完再写） | 帧 |
| `BotsService.update` | 185 | rename 走 `BotStore.rename`，其余列走 `update_bot_profile` | 帧 |
| `BotsService.delete` | 231 | tombstone + 注入的 `cancel_for_bot`（M3 task + 原生 run） | 帧 |
| `ThreadsService` | 477 | thread CRUD、两个方向的分页、`thread.subscribe` 的校验 | 帧 |
| `FoldersService` / `FoldersService.delete` | 233/260 | `bot_folders`；删文件夹后 Bot 由 FK 自动解绑（不删 Bot） | 帧 |
| `GroupsService` / `GroupsService.add_members` | 267/305 | `chat_groups` + 成员（幂等加/删）；有会话时拒绝删除 | 帧 |
| `SettingsService` / `ModelsService` | 350/370 | settings 文件 / `model.list`（无配置回 `[]`） | 帧 |
| `ThreadsService.messages` / `ThreadsService.read` | 449/462 | 向后 / 向前分页（caps 生效） | 帧 |

## 符号表（`api/runs.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `SubmissionLink` | 201 | **U05-S20**：组合根注入的 `(repoId, botId) → submissionId` 读；审批卡载荷的提交上下文只从它来（没 wiring = 永远 `null`，不猜） | `RunsService` |
| `RunsService` | 228 | `run.*` / `session.get` / `thread.send` / `thread.interrupt` / `run.approve` | providers |
| `RunsService.approve` | 334 | 帧 → R05 park 的决策：校验、跨线程 decide、落 `approvals`、发 `approval.resolved`、`waiting_approval→running` | 帧 |
| `RunsService._decide` | 397 | 在**迭代中的 loop** 上调度 `park.decide_by_id`，网关线程等结果（future 不跨线程 set） | `approve` |
| `RunsService.session_get` | 437 | 最新 session 行；**未知 `threadId` → `INVALID_PARAMS`**（C11 / 07 §1.2），已知会话无 session 行仍回 `null` | 帧 |
| `RunsService.send` | 453 | 落用户消息 + `queued` run，立即应答，后台执行 | 帧 |
| `RunsService.execute` | 610 | worker：迁移 `running`、建 session、发 `workspace.updated`、建 runtime | 线程 |
| `RunsService._drive` | 667 | **先落事件行再发布**；`ask` → `waiting_approval` + `approval.requested`；`run.started.createdAt` 取**事件行**的时钟（C11：直播与重放同一个值，D06 F4）；恰好一个终态 | `execute` |
| `RunsService._submission_id_for` | 884 | **U05-S20**：审批时这个 run 已有的活跃提交 id；没有 repo 不查、查失败按 `null`（绝不给卡片造一个 id） | `_drive` |
| `RunsService._finish` | 901 | 助手消息 + usage + 终态迁移 + 丢弃本 run 的 pending ask + 幂等 terminal `run.updated` | `_drive` |
| `RunsService._fail_run` | 975 | 运行时没起来（无 provider / 工厂失败）也留下 `run.error` 事件并诚实失败 | `execute` |
| `RunsService._cancel` | 992 | `queued` 同步迁移；`running`/parked 通过迭代中的 loop 调 `runtime.abort`（协作式，R05 的 park 随之失败） | cancel / interrupt |
| `RunsService._spec_for` | 1006 | 解析 Bot、provider/model（D04a 映射）、charter、历史、工作区、R05 的 park | `execute` |
| `DEFAULT_LIMITS` / `HISTORY_LIMIT` | 92/101 | 一次 run 的硬上限（M1 数字）与回放历史条数 | `_spec_for` |
| `EventPublisher` / `NullPublisher` | 131/139 | hub 的发布面（`EventHub` 结构满足）+ 无 hub 时静默 | `RunsService` |
| `RunSpec` / `RunFactory` | 147/182 | 组合根注入的 run 组装接缝（A01 生产实现；测试注入 fake provider）；`RunSpec.park` 把 R05 的 park 交给 loop | `app.create_app` |

## 符号表（`api/repo_rpc.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `project_service_error` | 74 | V01 的类型化错误 → 帧码（**不新增码**；auth 保留给 remote 层） | 全部方法 |
| `project_review_error` | 79 | **U31**：远端写的投影——`auth` → `REMOTE_AUTH`，其余原样 | `RepoRpc.submit_review` |
| `declared_capabilities` | 92 | 声明的适配器能力位（GitHub = read+comment+pull_request；本地 = read） | `repo.get` |
| `RepoRpc` | 121 | `repo.get/tree/readme/commits/update/unbind` + `repo.bind` 的 `remoteKind` 分支 | providers |
| `RepoRpc.bind` | 180 | 缺省 `remoteKind` 走 M3（原样）；`local` 可带 policy；`github` 走 V01 validate-first | 帧 |
| `RepoRpc.forks` | 241 | **U04-S44**：`repo.forks {{repoId, cursor?}}`——G08 的第一个可选读；`capability` 可空，`null` = 这次读没有发生 | 帧 |
| `RepoRpc.update` | 328 | 只写显式给的 policy/paths（rebind 不重置用户配置） | 帧 |
| `RepoRpc.unbind` | 346 | 先 `_require` 判存在：**未知 id → `REPO_NOT_BOUND`**（C11 / 07 §1.2；service 的 `removed=false` 幂等仍是 V01 D6 的 service 契约） | 帧 |
| `RepoRpc.submit_review` | 361 | **U31**：`repo.review.submit`——人写的远端评审，正文逐字上送、不加 marker；能力门在 service 里 | 帧 |
| `RepoRpc.tree` / `RepoRpc.commits` | 208/228 | 经 V01 读，tree 截 1000 项、commits 用 G01 cursor | 帧 |
| `RepoRpc.file` / `RepoRpc.stats` | 267/296 | D07 的读帧：一个文件（文本/二进制/截断）与 Insights 的有界数字 | 帧 |

## 符号表（`api/remote_rpc.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `NO_MARKER` | 84 | 人类评论的空 marker（正文逐字入库，不注入 bot marker） | `comment_post` |
| `RemoteAccountsService` | 100 | 账户列表 / 连接 / 断开（G02 服务 + D04a 账户 store 镜像） | providers |
| `RemoteAccountsService.connect` | 123 | `connect_with_pat` 校验 PAT → 镜像 token-free JSON → 回行 | 帧 |
| `RemoteAccountsService.disconnect` | 135 | G02 擦除 vault + 账户文件，同时删 DB 镜像行 | 帧 |
| `RemoteService` | 172 | PR 列表/单条/创建 + 评论（全部经 V01 的 PRP 路径） | providers |
| `RemoteService.pr_create` / `comment_post` | 193/208 | 能力门在适配器里；成功后发 `remote.pr.created` / `remote.comment.created` | 帧 |
| `project_remote_error` / `project_service_error` | 253/261 | PRP `auth` → **`REMOTE_AUTH`**（D04 新码），其余沿用 G01 投影 | 全部 remote handler |

## 关键决策与理由

### handler 不 import 网关，纯层不发帧错误

`domain/protocol.py` 是 L0：它不能 import `api/frames`，所以拒绝时带 `code`/`message` 的
`ProtocolError`；`api/protocol_errors.guarded` 在 D04 的 service 类上统一翻成 `FrameError`。
网关另有一条**只认已登记码**的转发路径（`_documented_error`）兜住 store 的 `StoreStateError`。
两条路径都只允许 `api/errors.DOCUMENTED_CODES` 里的码——往 `src/` 里塞新码仍然过不了契约测试。

### 为什么 D04 自己写了状态绑定（U-D04-1）

D01/D03 建了 folders/groups/threads/messages/runs/events/sessions 七张表，但**没有任何
store**（R06 的 `RunStore` 接缝还在飞，`storage/` 不在 D04 写域内）。协议不能等：`thread.*`
和 `run.*` 是 U02 的地基。所以 D04 在 `api/protocol_store.py` 里用同一套 `open_state_db`、
同一把锁、同一个「`MAX(seq)+1` 落库」写这些表，并**只写 D04 拥有的表**（不碰 tasks /
candidates / worktrees / submissions / review）。R06 合入后把这个绑定搬到 `storage/`，
handler 侧协议不变。

### 未知 id 是错误，不是「空操作」（C11 / D06 F5）

`repo.get` 回 `REPO_NOT_BOUND`、`thread.get` 回 `INVALID_PARAMS`，而 `repo.unbind` 曾回
`ok {removed:false}`、`session.get` 曾回 `ok null`——同一个问题两种答案，客户端只能背表。C11 把
规则写进 07 §1.2（**点名了不存在的 id → 该模块已登记的 not-found 码**），并在**帧层**落实这两处：

- `RepoRpc.unbind` 先 `_require(params)`；`RepoService.unbind` 的幂等仍是 service 契约（V01 D6），
  别把它挪到帧层来"修"这个问题；
- `RunsService.session_get` 先 `get_thread`；**已知**会话没有 session 行仍回 `null`（D04 A8：不捏造行）。

### 事件顺序是两条硬规则，不是注释

1. **先落库再发布**：`_drive` 对每个运行时事件先 `append_event`（线程内 `seq` 由 store 在
   写锁里发），再 `_publish` 映射后的 topic。客户端收到门铃时，事件行一定已经存在
   （反向注入 D04 #2）。
2. **恰好一个终态**：只有 `_drive` 的终态分支调 `_finish`，且 `transition_run` 的迁移表把
   终态封死；没有终态的流按 `failed` + `INTERNAL` 记账，绝不默认"成功"。

### `agent.tool.updated` 的生产者是 loop 的重试（C11 / D06 F3）

`_drive` 早就有一条会把 `ToolUpdatedEvent` 发成 `agent.tool.updated` 的分支，但**没有任何东西构造
这个事件**（只有 `runtime/stub.py` 的固定剧本），于是订阅者永远等不到。C11 在 `runtime/loop.py`
的重试处补上生产者：一次 attempt 抛错、调用还在跑、接着要等 0.5–8 s 的退避——这段窗口里卡片只会
写「运行中」，而 `tool.updated` 正是为这种进度而生。帧新增 `outputTruncated`（与 `agent.tool.done`
同一个 `protocol.frame_output`），否则重放帧比直播帧多一个字段。

契约测试因此把 `NO_PRODUCER_TOPICS` 改名为 `UNPROVOKED_TOPICS`：它现在声明的是"生产者存在，但
这条 conformance 剧本触发不到"（组合根没有 executor 接缝），并点名证明它的测试。**别把它改回
"没有生产者"**——那会让下一刀又把它当死 topic。

### `run.approve` 是 R05 park 的**帧侧接线**，不是第二套审批

R05 已合入：`LoopRuntime(provider, gate=RuleApprovalGate(), park=InMemoryApprovalPark())` 在
`require_approval` 时自己发 `ask` 并 await park。D04 只做三件事，且都在 `api/` 这一层：

1. `api/app.py` 建**一个** park，同时注入 `RunsService`（决策侧）与 `RunSpec.park`（等待侧）；
2. `_drive` 看到 `ask` 时把 run 迁到 `waiting_approval`、落 `approvals` 行、发 `approval.requested`；
3. `run.approve` 校验参数/归属，**在迭代中的 event loop 上**调 `park.decide_by_id`（跨线程
   set asyncio future 不安全），落决策、发 `approval.resolved`、迁回 `running`。

所以「恢复恰好一次」「未知/过期/二次决策拒绝」都由 R05 的 park 语义保证；D04 不复制规则表，
也不在帧层重算 allow/deny。parked 时 abort 走 `runtime.abort` → park 失败 pending ask →
`run.cancelled`，迟到的 `run.approve` 回 `INVALID_PARAMS`。

### `thread.send` 立即应答，run 在后台跑

与 S10 的 `task.dispatch` 同一形状：帧先回 `{message, run(queued)}`，慢活（建 runtime、
调 provider）在 worker 线程。忙判据是**数据级**的：`runs_active_per_bot` 部分唯一索引，
handler 的预检查只是省一次写。取消是**协作式**的（`runtime.abort` 在迭代中的 loop 上调度），
所以 `run.cancel` 对 running 回的是当前 `running` 载荷，终态稍后由 `run.cancelled` 落下。

### 兼容铰链：`repoId` 决定走 M3 还是 D04

`bot.list`/`bot.create` 带 `repoId` 时**原样**调用 S6/S8 的 `BotService`（载荷字段一个都不改，
S6/S8 的测试继续守着）；不带时走 D04a 的全局身份。`repo.bind` 同理：没有 `remoteKind` 就是
S3 的五字段载荷。这样 D04 不重写已发布契约，只**加**新方法/新路径。

## 修改须知

| 你动了什么 | 必须连带检查 |
|---|---|
| caps 数字（`domain/protocol.py`） | 07 §4.14 的 caps 段、`04-capabilities` 的条目、`tests/test_domain_protocol.py`、反向注入 D04 #1 |
| 事件 topic 名 | `api/frames.py:KNOWN_TOPICS`（唯一白名单）、07 §3/§4.14、`tests/test_rpc_threads_runs.py` 的顺序断言、D04 spec D12；`agent.tool.updated` 的生产者在 `runtime/loop.py` 的重试处（C11） |
| 运行时事件的映射 | `RunsService._drive`；顺序测试 + 反向注入 D04 #2；`events` 表的 type 列是 R06 重放的输入 |
| `transition_run` 的迁移表 | D01 的 `runs.state` CHECK、`_finish` 的唯一终态、`tests/test_rpc_threads_runs.py::test_run_cancel_queued_and_terminal` |
| 新增 RPC 方法 | gateway `Providers` + `dispatch` + `app.create_app` 注入 + 07 §4.14 + codemap 本页；**deferred 组不要加占位**；**D06 的一致性套件会当场变红**，直到 `tests/protocol_cases.py` 里加了它的合法用例（见下节） |
| `api/protocol_store.py` 的 SQL | 07 §1.3 码、`tests/test_rpc_*`、R06 的吸收计划（U-D04-1）；不要写别的服务拥有的表 |
| `REMOTE_AUTH` 投影 | 07 §1.3 表 + `api/errors.ERROR_TEXT` + `tests/test_rpc_caps_errors.py`；G01 的 `APP_ERROR_CODE` **不**改（U-D04-4） |

## D06 协议一致性套件（`tests/test_protocol_conformance.py`）

D04/D04b 的**表面**由 D06 守住，它不重写上面那些按组用例：方法清单、错误码表、topic 白名单都
是**派生**出来的（AST 扫 `api/gateway.py`、解析 07 的表、扫 `publish()` 调用点），所以下面这些
改动**不需要人去记得加测试**——套件自己会红：

| 你动了什么 | D06 会怎么红 | 怎么修 |
|---|---|---|
| 加/删/改名一个 `dispatch` 分支 | `test_every_routed_method_is_documented` / `test_every_method_has_a_conformance_case` | 07 登记 + `tests/protocol_cases.py` 加一条 `Case`（形状写 07 的字段） |
| 07 加一行方法但没实现 | `test_every_documented_method_is_routed_or_declared_not_implemented` | 加路由，或加进 `NOT_IMPLEMENTED`（并有一条 `UNKNOWN_METHOD` 拒绝用例） |
| 改 caps 数字 | `test_caps_are_enforced_at_the_contract_limits`（按边界探，不看常量） | 同步 07 §4.14 caps 段 |
| `publish()` 一个新 topic 名 | `test_no_publish_call_site_uses_an_unregistered_topic` | 先加 `frames.KNOWN_TOPICS` + 07 §4.14.2 |
| 注册一个没人发布的 topic | `test_every_registered_topic_is_emitted_and_received` | 接上发布点，或写进 `NO_PRODUCER_TOPICS`（带理由，会 stale-fail） |
| 发一个 07 表外的错误码 | `test_observed_error_codes_are_all_registered` | 先改 07 §1.3 + `api/errors.ERROR_TEXT`（S3 D6） |
| 改一个载荷字段 | `test_method_cases_return_the_documented_payload`（字段集/嵌套对象） | 改 07 的字段表（`exact=True` 的载荷多一个键也算破坏契约） |
| 改 `thread.events` 的重放投影 | `test_thread_events_replay_matches_the_live_subscriber`（泛型比对，不按事件类型分支） | `api/protocol_events.py` 的投影必须仍等于 live 帧 |
| 审批卡载荷加提交上下文（**U05-S20**） | `test_u05s20_approval_link.py`（三态 / 持久化 / 旧行 nulls）+ `u05_submission.mjs#from-chat` | 持久化 `ask` 行多 `repo_id` / `submission_id` 两键，`live_frame` 从行里读回同值；07 §4.14.2 的 topic 表同步 |

契约来源与例外表都在 `tests/protocol_contract.py`（派生 + `NO_PRODUCER` / `NO_PRODUCER_TOPICS`
/ `ROUTED_OUTSIDE_07` / `REPLAY_FRAME_EXCEPTIONS` 四张声明表）。**声明表是负债：被声明的东西一旦
真的出现（或声明的字段不见了），套件同样红**——这不是"跳过"，是"记账"。

## 测试

| 测试 | 守什么 |
|---|---|
| `tests/test_domain_protocol.py` | caps 数字、校验边界、payload 字段表、settings 合并 |
| `tests/test_rpc_bots_folders_groups.py` | bot 兼容铰链、v10 身份、folder/group CRUD、tombstone、删除编排 |
| `tests/test_rpc_threads_runs.py` | 事件顺序 / 先落库后发布 / RUN_BUSY / caps / 协作式取消 / retry / **真 R05 gate+park 的审批四例（allow 恢复一次、deny 继续、未知/过期/错 run/二次决策拒绝、park 中 abort）** / 真 R03+R04 工具回环 |
| `tests/test_rpc_repo_remote.py` | repo 读与 caps、remoteKind、repo.update 不重置、G02/G04 真实 loopback 写、本地写拒绝 |
| `tests/test_rpc_caps_errors.py` | 07 表 ↔ `ERROR_TEXT` ↔ src 字面量三方对账、deferred 组 `UNKNOWN_METHOD`、真内核 WS 端到端事件 |

## D09 追加（`domain/protocol.py`，issue #128）：`role` 字段与 `bot.presets`

`BOT_PAYLOAD_FIELDS` 追加第 13 个字段 `role`（纯追加：前 12 个含义与顺序不动）。
`bot_presets_payload()` 输出 `{presets: [{role, label, hint, permission, default}]}`——创建
弹窗的唯一选项来源；`optional_bot_role` 校验入站角色（纯判定，不认识就 `INVALID_PARAMS`）。

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `BOT_PRESET_FIELDS` | 680 | `bot.presets` 单项的字段清单（契约测试按它断言精确集合） | `bot_presets_payload`、conformance |
| `bot_presets_payload()` | 689 | 预设表 → 帧载荷（`BOT_PRESETS` 的唯一投影） | `BotsService.presets` |
| `optional_bot_role(params, field="role")` | 709 | 可选 role → `str \ | None`；给了非法值 → `INVALID_PARAMS` | `BotsService.create/update`、`api/bots.py` |

## U28 追加（issue #167）：`approvalRules`

- `SETTINGS_KEYS` 多了 `approvalRules`；`Settings.approval_rules` / `approval_rules_error` 是它的
  两个字段。`to_payload()` 把错误作为只读 `approvalRulesError` 发给页面；`to_storage()` 把它去掉
  （不落盘）。
- `parse_approval_rules` 是唯一校验器（读写共用）。写路径（`merge_settings`）违规 →
  `INVALID_PARAMS` 且整组不生效；读路径（`settings_from_mapping`）违规 → 规则为空 **且**
  `approval_rules_error` 有值（all-or-nothing，不部分应用）。盘上有错误时，不带 `approvalRules`
  的 `settings.set` 被拒——坏值不能被别的写悄悄抹掉；合法数组（含 `[]`）清错。
- `approval_rules_for_run` 在错误时抛 `ApprovalRulesInvalidError`；`runner` / `api/native_runs`
  把它变成 run 的 `INVALID_PARAMS` 失败。消费顺序见 `runner.policy_for` 与 07 §4.14.9。
- 详见 [U28 规格](../../design/issues/U28-custom-approval-rules.md)。
