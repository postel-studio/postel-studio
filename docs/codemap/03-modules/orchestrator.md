# orchestrator.py — 派活编排（S10，L3 纪律）

`src/postel_studio/orchestrator.py`（539 行）· 依赖：A01 的 `run_spec`（纯接缝）、`storage/db`、`domain`、`api/frames` —— **不 import 任何同层 handler**（S10 D13）。`WorktreeService` 由 `app.py` 装配时注入（`WorktreeAcquirer` Protocol），环靠构造消掉而不是靠豁免。

## 为什么有这个模块

`02-architecture §2` 的 `task` Service：派活、状态机、去重。它不能是普通 L3 handler，因为
它**活得比一帧久**——dispatch 的应答是毫秒级的"已排队"，真正的工作发生在 worker 线程里
（S10 D1/D2，也是 U19 的收口：当时的 ACP 调用从此不在事件循环上——A01 之后连子进程都没了，历史记录）。

## 结构

| 符号 | 行 | 职责 |
|---|---|---|
| `EventHub` | 90 | 线程安全 pub/sub：`subscribe` / `replace` / `unsubscribe` / `publish`。工作线程经 `loop.call_soon_threadsafe` 投递（`asyncio.Queue` 本身不是线程安全的，D11） |
| `Orchestrator` | 150 | 五个帧方法（`dispatch` / `status` / `latest` / `audit_list` / `cancel`）+ worker。S17：`CONTEXT_CONFLICT` 常量 + 冲突终态化。构造时两件重启记账：**C03** 先 `release_orphans()`（仅在 `owns_state_root()` 时），再 `mark_interrupted()`（D7） |
| `reclaimed_leases`（property） | 206 | **C03**：这次启动回收了哪些租约（只读可观测；明细在 `audit_log` 的 `lease.reclaimed`） |
| `dispatch` | 211 | 校验（prompt ≤ 32 KiB、baseRef 形状）→ `permission_covers(bot, L1)` → 活跃检查 → 建行 → 起线程（线程登记进 `_workers`）。`insert` 撞索引是 BUSY 的数据级后备（D5） |
| `wait_idle(timeout)` | 254 | join 全部活着的 worker（测试收场与 S15 优雅停机共用；worker 自己在 finally 末尾把自己从登记表摘除） |
| `status` | 268 | 按 id 取任务载荷 |
| `latest` | 273 | **S15 D8**：某 Bot 最近一条任务（含终态），`task.latest` 帧入口；没有回 `None` |
| `audit_list` | 283 | **S16**：只读权限审计（可选 `botId`） | `audit.list` 帧 |
| `cancel` | 290 | queued 直接迁移；running 发会话取消并把迁移交给 worker（D10）；终态 → `INVALID_PARAMS`。**C04**：queued 分支若在 `started_at` 上看到「迁移前已被认领」，也要把取消投给 worker（`transition` 只对**写**是原子的，不是对调用方读到的那一格） |
| `_request_session_cancel(task_id)` | 316 | **C04**：两条取消路径共用的投递点——会话存在就 `session.cancel()`，不存在就记 `_cancel_requested`（全在 `_sessions_lock` 里，与 worker 的「登记会话 + 读记号」互斥） |
| `_run` | 331 | 一任务一线程：取工作区 → 建租约（`_insert_lease`）→ `queued→running` → **S17 上下文装配（冲突 → `failed`/`CONTEXT_CONFLICT`）** → **A01：`RunSpec` → 注入工厂 → `AgentSession.prompt()`** → 终态映射 → finally（回收会话、释放租约、摘除线程登记）。**C03**：`except Exception` 先 `logger.warning`（只打类型）再终态化 |
| `_insert_lease(task, path)` | 404 | **C03 D2**：登记租约；撞 `leases_active_per_bot` → `BUSY`（07 §1.3 已登记），不把 `IntegrityError` 漏成 `INTERNAL` |
| `_run_spec` | 426 | **A01**：任务 + `Bot` 的 M3 权限 + `BotStore.get_global` 的 v10 存储 provider/model/审批模式 → `run_spec.RunSpec`（历史值只读转交） |

### A01：会话接缝从 ACP 换成原生 runtime

`SessionFactory` / `SessionOutcome` / `audit_tool_calls`（历史：ACP 的 `tool_call_update` 词汇）随
`agent/` 一起删除。现在 `_run` 只做四件事：构造 `run_spec.RunSpec`（工作区、提示词、存储的
provider/model、权限、审批模式）→ 调注入的 `SessionFactory` → `session.prompt()` 拿
`RunOutcome`（`end_turn`/`cancelled`/`error` 的闭集）→ 迁移终态。工具调用的审计不再由编排器
拼历史的 ACP update，而是 runtime 的 `AuditSink`（`runner.RunAudit`）在工具执行/被拒时写
`source=runtime` 的行（A01 D7）。`audit.list` 仍读同一份 `audit.jsonl`。

### C03：启动期的租约回收（`owns_state_root()` 是唯一判据）

`worktree_leases` 没有 pid 列且 v10 已冻结，`kill(pid, 0)` 在 SIGKILL 之后又会被 **pid 复用**
骗过。所以"这条租约是不是孤儿"不在行内判定，而是在**启动期**判定，判据只有内核锁：
`serve()` 抢到锁之后才 `create_app()`，于是"锁里的 pid 是我"等价于"上一任内核已经不在了，
我是唯一能写这份 `state.db` 的人"。`Orchestrator.__init__` 因此先 `release_orphans()`（只在
`owns_state_root()` 为真时）、再 `mark_interrupted()`——**顺序不能换**，否则中间态的库会同时
有"活跃租约 + 终态任务"，而那条活跃租约正是下一刀 `dispatch` 撞 `leases_active_per_bot` 的原因。

回收与普通 `release` 完全同构：只写 `released_at`，不删行、不碰工作区、不 reset 脏改动
（19 §1 / D10），每条写一行 `lease.reclaimed` 审计（id = `lease.reclaimed:<lease_id>`，
`INSERT OR IGNORE` 就是幂等键）。同一次改动补上的第二条是 `queued → failed`：worker 在开跑
之前失败（取工作区被拒、租约冲突）时，任务必须如实变 `failed` + 稳定码，否则它会永远停在
"排队中"、这个 Bot 之后每次派活都 `BUSY`（[C03](../../design/issues/C03-lease-reclaim.md)）。

## 三条容易改坏的红线

1. **`_run` 的任何异常都要终态化**（D15）。任务已经发生了，把 worker 的异常静默吞掉等于
   任务永远悬在 `running`——重启后被标 `interrupted`，但那是对"进程死了"的记账，不是对
   "worker 崩了"的记账。`except Exception` 在这里是**故意的** fail-closed。
2. **`_publish` 不许在 finally 里做**。publish 自己抛错（loop 已死等）会让正在展开的栈
   再叠一层；终态发布放在 `_run` 的 try 之后（emit 是尽力语义，网关断连的连接由网关自己清理）。
3. **取消的投递不能依赖「我读到的那一格还成立」**（C04 / 06-pitfalls T79）。`transition`
   的原子性只覆盖 `UPDATE … WHERE state=<from>`；worker 可以在 `cancel` 的读与写之间认领
   行，于是 `running → cancelled` 这条**合法边**会成功——行终态、应答 `cancelled`，而 worker
   已经过了自己的认领，没人叫它停下。判据是行自己的证据：`started_at` 只在
   `queued→running` 写，非空即"迁移前已被认领"，必须走 `_request_session_cancel`。
   两条取消路径共用那一个投递函数，是因为「会话在不在」与「记号有没有人读」必须在
   `_sessions_lock` 下同进同出，否则又会多出一个双方都以为对方会做的窗口。

## 与网关的边界

`subscribe` 是连接级方法，**不进本模块**也不进 `dispatch()`——它需要连接自己的队列与事件
循环，所以住在 `api/gateway.py` 里特判；topic 白名单的唯一事实源是 `api/frames.py` 的
`KNOWN_TOPICS`（L1），网关校验入参、本模块发布，两边读同一份。


### S11 候选接缝

构造参数新增 `candidates: CandidateMaker`（Protocol，不 import `candidates.py`）。
worker 在会话**之前**用 `snapshot_base(path)` 记下工作区 HEAD（D2），
`end_turn` 成功后走 `_succeed_with_candidate()`：无改动照旧 `succeeded`；有改动则候选行
先插、终态迁移带 `candidate_id` 后做，输掉 cancel 竞态就 `discard()` 刚插入的行（D6）；
迁移赢了才发 `candidate.proposed`。`task.status` 载荷多一个可选 `candidateId`。
