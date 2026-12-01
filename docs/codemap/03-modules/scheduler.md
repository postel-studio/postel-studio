# 03 · scheduler — `src/postel_studio/scheduler/` + `storage/run_queue.py`

> 层：`scheduler/` L1（策略层）· `storage/run_queue.py` L0（唯一 SQL 写入口）· R08 新增 ·
> 上游：[模块索引](README.md) · 相关：[02-layers §2/§4](../02-layers.md) ·
> 设计：[16-runtime-design](../../design/16-runtime-design.md) §7/§10 ·
> 规格：[R08-scheduler](../../design/issues/R08-scheduler.md)

## 职责

**单进程 run 调度**：把「一次运行」变成一行可被**恰好认领一次**的 `runs` 记录，维护
`queued → running → waiting_approval → running → done | failed | cancelled | interrupted`
状态机，重启时把所有在飞行中的行（`running`/`waiting_approval`）标成 `interrupted` 并写审计原因
（绝不重新派发），把可恢复的行以**新 run** 的形式从上次 checkpoint 续跑，并提供每种状态下的
取消（`queued` 直接落终态；`running`/`waiting_approval` 先调用注入的 abort 接缝——组合根把它绑到
`LoopRuntime.abort`，后者同时关闭 R05 的 park）。

这一层里**没有**的东西同样重要（doc 16 §7 的冻结简化，R08 D3）：没有 lease、没有过期回收器、
没有 fence token、没有多进程协调。互斥完全由「一条 `UPDATE … WHERE state = 'queued'`」承担；
**一个 `state.db` 只允许一个内核**——第二个内核会把第一个的在飞 run 当成"重启遗留"标成
`interrupted`（那正是 D6 定义的重启语义）。

设计文档：[16-runtime-design](../../design/16-runtime-design.md) 说应该是什么；
这里说现在实际是什么。两处最容易搞反的事实：

1. **SQL 不在 `scheduler/`**。`scheduler/runs.py` 不 import `sqlite3`（`scripts/gate-layers.py`
   与 `tests/test_scheduler_purity.py` 双锁），策略可以脱离数据库单独断言；所有 SQL 在
   `storage/run_queue.py` 一个文件里。
2. **checkpoint 负载是不透明 JSON**。R08 只把它写进/读回 `runs.checkpoint_json`；
   负载 schema 是 R06 的 `runtime/store.py::Checkpoint`（`to_json()`/`from_json()`），
   `resume()` 只是原样复制，不解释内容（R08 D5）。

**R06 合入后的接缝**（本刀开始时 `feat/r06-sessions` 尚未合并；R06 在 R08 进行中合入 main
（`bda4533`），本分支随后 rebase 到它上面。状态词表已直接 import R06 的 `runtime/store.py`，
不再保留第二份）：R06 的
`SQLiteRunStore.start_run`/`finish_run` 应改为委托本层的 `submit`/`claim`/`finish`，
`SessionRunner` 调 `RunScheduler.save_checkpoint(run_id, checkpoint.to_json())`，
本层 `resume()` 把 `checkpoint_json` 交给 `Checkpoint.from_json()` 还原。两侧的
`RunState` / `ACTIVE_RUN_STATES` / `TERMINAL_RUN_STATES` 取值**逐字相同**，合并时是「改成 import」
而不是「写映射表」。

## 文件

| 文件 | 行数 | 内容 |
|---|---|---|
| `scheduler/__init__.py` | 71 | 包公开面（只 re-export `scheduler.runs`；不自己算任何东西） |
| `scheduler/runs.py` | 639 | **策略层**：状态词汇/边表、`RunScheduler`（submit/claim/dispatch/park/finish/cancel/recover/resume/checkpoint）、`RunRecord`/`RecoveryReport`、注入接缝 `Dispatch`/`Abort` |
| `storage/run_queue.py` | 532 | **唯一 SQL 写入口**：`runs` 队列（claim/transition/checkpoint/恢复）、`audit_log` 原因行、`bots.deleted_at` 可派发判定；`RunQueueStore`/`RunRow`/类型化存储错误 |

## 符号表

### `scheduler/runs.py`（639 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `ACTIVE_RUN_STATES` | 42 | import 自 R06：`queued/running/waiting_approval`（D01 部分唯一索引判据） | `active()`、BUSY |
| `TERMINAL_RUN_STATES` | 43 | import 自 R06：四个终态（终态封死） | `finish`/`cancel`/测试 |
| `RunState` | 44 | **import 自 R06 的 `runtime/store.py`**（七状态 Literal）；R08 不再保留第二份词表 | 全层 |
| `RUN_STATES` | 64 | `ACTIVE + TERMINAL` = doc 16 §7 顺序的七状态 | 状态校验、测试 |
| `IN_FLIGHT_RUN_STATES` | 67 | `running/waiting_approval`：重启恢复集合（parked 也算在飞） | `recover_after_restart` |
| `RUN_TRANSITIONS` | 70 | **冻结的边表**（D2）；终态无出边 | `transition_ok`、所有状态写入 |
| `BUSY` | 81 | 07 §1.3 已登记的码（本刀**不新增**码） | `submit` 的 `StateError` |
| `RUN_BUSY_MESSAGE` | 82 | BUSY 的日志文案（不进帧；帧文案在 `api/errors.py`） | `submit` |
| `DEFAULT_RESTART_REASON` | 85 | 重启恢复写进 `audit_log` 的静态原因 | `recover_after_restart` |
| `DISPATCH_RETURNED_REASON` | 86 | 派发器提前返回（没走到终态）的审计原因 | `dispatch` |
| `TERMINAL_EVENT_STATES` | 89 | 事件类型 → 终态（`run.done/run.error/run.cancelled`） | 组合根的消费者 |
| `Dispatch` | 95 | 注入的派发器：同步、必须跑到终态 | `dispatch`、组合根 |
| `Abort` | 96 | 注入的取消接缝（组合根绑 `LoopRuntime.abort`） | `cancel` |
| `transition_ok` | 99 | 边表查询（纯函数） | 全层、测试 |
| `is_active` | 104 | 是否 D01 的活跃态 | `RunRecord.active`、`dispatch` |
| `is_terminal` | 109 | 是否终态 | `RunRecord.terminal`、`cancel` |
| `SchedulerError` | 119 | 本层错误基类（**不是** 07 §1.3 帧码） | 全层 |
| `RunNotFoundError` | 123 | 没有这条 run 行 | `require`/`cancel` |
| `IllegalTransitionError` | 127 | 边表之外的迁移 / 另一个终态已赢 | `_transition`/`finish`/`cancel` |
| `RunNotResumableError` | 131 | 状态不可恢复或没有 checkpoint | `resume` |
| `RunRecord` | 141 | 一行 `runs` 的公开视图（`checkpoint_json` 保持原文） | 全层、组合根、测试 |
| `RecoveryReport` | 174 | 一次重启恢复做了什么（interrupted + 保持 queued 的行 + 理由） | 组合根、测试 |
| `RunScheduler` | 224 | 调度器本体（无内部可变状态 = 重启就是换一个实例） | 组合根 |
| `submit` | 267 | 入队 `queued`；Bot 不存在/已删 → `INVALID_PARAMS`，撞活跃索引 → `BUSY` | 组合根（R06 `start_run` 的未来调用方） |
| `claim` | 328 | 事务性认领 `queued → running`；Bot 已 tombstone 的排队行**落 cancelled**（绝不 queued 永久） | 单 worker 循环 |
| `claim_next` | 353 | FIFO 取最旧的 queued（可限定 Bot） | 单 worker 循环 |
| `dispatch` | 369 | claim + 同步跑 `worker`；worker 抛异常/提前返回 → `failed`/`INTERNAL` + 审计 + 抛出 | 组合根 |
| `park` | 412 | `running → waiting_approval`（loop 发了 `ask`） | 事件消费者 |
| `unpark` | 419 | `waiting_approval → running`（审批通过）；queued 不能走这里 | 审批服务 |
| `finish` | 435 | 活跃态 → 终态；**同终态幂等**、异终态拒绝（先到者赢） | 事件消费者 |
| `cancel` | 499 | 每种状态的取消；在飞态先调 abort 接缝，abort 抛错则**不改状态** | 组合根/UI 的 `run.cancel` |
| `recover_after_restart` | 541 | 启动时把在飞行标 interrupted + 写原因；queued 保持可派发 | 组合根（A01/U 的 boot） |
| `save_checkpoint` | 557 | 活跃态写不透明 checkpoint（R06 负载槽） | R06 `SessionRunner` |
| `checkpoint` | 575 | 读回 checkpoint；坏 JSON 拒绝，绝不半恢复 | `resume`、R06 |
| `resume` | 588 | 从终态 interrupted/cancelled + checkpoint 起一个**新** queued run（`origin="resume"`、`parent_run_id`） | 组合根/`run.retry` |

### `storage/run_queue.py`（532 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `RUN_COLUMNS` | 47 | v8 `runs` 全列（显式列名，防新列静默进解码器） | 所有 SQL/解码 |
| `_ACTIVE_SQL` | 66 | `('queued','running','waiting_approval')`：与 D01 索引同口径 | `active`/`save_checkpoint` |
| `_IN_FLIGHT_SQL` | 68 | `('running','waiting_approval')`：重启恢复只处理这两个状态 | `interrupt_in_flight`（反向注入 R08 #2 的锚点） |
| `BOT_UNAVAILABLE_REASON` | 70 | 「Bot 在派发前被删」的静态审计原因（不是错误） | `cancel_if_bot_unavailable` |
| `RunQueueError` | 73 | 存储层错误基类（无帧码） | 本文件/调度器 |
| `RunQueueLockedError` | 77 | 写锁超时（可重试）；**不改任何状态** | 调用方重试 |
| `ActiveRunExistsError` | 81 | D01 部分唯一索引拒绝第二个活跃 run | `submit` → `BUSY` |
| `DuplicateRunIdError` | 85 | 主键冲突（调用方 bug / ULID 碰撞） | `submit` → `INVALID_PARAMS` |
| `UnknownRunTargetError` | 89 | 外键失败（thread/bot 不存在） | `submit` → `INVALID_PARAMS` |
| `RunRow` | 94 | 一行 `runs`（解码后） | `RunScheduler` |
| `RunQueueStore` | 175 | 唯一 SQL 写入口；`isolation_level=None` 显式事务 | `RunScheduler` |
| `get` | 274 | 按主键读 | `RunScheduler.get` |
| `list_in` | 280 | 按状态读（老到新） | 恢复报告 |
| `active` | 292 | D01 口径的活跃行 | 测试/诊断 |
| `oldest_queued` | 300 | FIFO 队头 | `claim_next` |
| `bot_available` | 315 | `bots` 行存在且 `deleted_at IS NULL` | `submit`/`claim` 守卫 |
| `insert` | 325 | 插入 `queued`（唯一入队状态）；IntegrityError 命名成类型化错误 | `submit`/`resume` |
| `claim` | 370 | **一条 CAS `UPDATE`**：`queued→running` + Bot 可派发 `EXISTS`；事务内读回 | 单 worker 循环（反向注入 R08 #1 的锚点） |
| `transition` | 393 | CAS 迁移（显式 `from_states`），可在**同一事务**写审计原因 | `RunScheduler._transition`/`_fail_dispatch` |
| `save_checkpoint` | 442 | 只对活跃态写 `checkpoint_json`（不透明） | `RunScheduler.save_checkpoint` |
| `cancel_if_bot_unavailable` | 457 | 把「Bot 已删」的 queued 行落 `cancelled` + 审计；`NOT EXISTS` 守卫防误杀 | `claim` 的兜底 |
| `interrupt_in_flight` | 485 | 一个 `BEGIN IMMEDIATE` 里把在飞行标 interrupted + 每行一条原因审计；可重入 | `recover_after_restart` |
| `audit` | 524 | 幂等审计行（`audit_id = action:subject`） | 调度器失败路径 |
| `new_run_id` | 530 | `run_` + ULID（全局 id 形状，与 D04a 一致） | `RunScheduler.submit` |

### `scheduler/__init__.py`（71 行）

只 re-export `scheduler.runs` 的公开面；**不要**在这里加 `from postel_studio.storage import db`
之类的便利导入——`__init__` 一旦开始装配 store，`import postel_studio.scheduler` 就会连带
迁移数据库，与 `R05` 的「导入包不打开 `state.db`」是同一条纪律。

## 关键决策与理由

1. **claim 是「一条 UPDATE」，不是「读队列再更新」**（R08 D3）。Python `sqlite3` 的第一条 DML
   会开 **DEFERRED** 事务：`SELECT` 拿到读锁后再 `UPDATE` 要升级写锁，而 SQLite 的 busy handler
   **不重试升级**——第二个 claimer 收到的是 `SQLITE_BUSY` 而不是"你输了"，并且重试语义变得
   不可预测。写成单条 `UPDATE … WHERE state = 'queued'`，SQLite 串行化写者：恰好一个连接匹配
   到行。`storage/run_queue.py` 因此设 `isolation_level=None`：单条写立即提交，多语句恢复显式
   `BEGIN IMMEDIATE`。反向注入 R08 #1 把 `state='queued'` 放宽成 `IN ('queued','running')`，
   8 个真线程的目标测试立刻变红（双重派发）。
2. **两道锁 + 一个已登记的码**（R08 D4）。`submit` 先查 Bot 可派发（`INVALID_PARAMS`），插入时
   D01 的部分唯一索引是数据级后备；竞态输家被 store 命名成 `ActiveRunExistsError`，调度器翻成
   `StateError("BUSY", …)`——与 S10 的 `tasks_active_per_bot` 同一形状。本刀**不新增错误码**。
3. **`interrupted` 是终态，且只能由恢复产生**（R08 D6）。claim 只认 `state='queued'`，所以
   interrupted 行从构造上就不可派发；恢复在一个事务里转状态 + 写 `audit_log` 原因，二次调用是
   空操作。`audit_log` 是本仓库**已存在**的表，拿它存"为什么终态"而不是给 `runs` 加列（v8 是
   冻结历史）。
4. **取消先委托 abort，再落终态；abort 失败不改状态**（R08 D7）。`queued` 不需要 abort（没
   worker）；`running`/`waiting_approval` 先调注入接缝（组合根绑 `LoopRuntime.abort`，它置
   取消 token **并** `park.cancel_run`，所以 parked run 会被唤醒）。若 abort 抛错就原样抛出、
   状态不动——「记了 cancelled 但 worker 没被通知」正是本刀要消灭的假状态。loop 随后的终态迁移
   与用户取消竞争时，同终态幂等、异终态拒绝（先到者赢）。
5. **resume = 新 run，旧行留作历史**（R08 D8）。doc 16 §3 的「cancelled 只能从 checkpoint 重启」
   落在数据上就是：新行 `origin='resume'` + `parent_run_id` + 复制 `checkpoint_json`；源行永远
   不被改写。没有 checkpoint 就 `RunNotResumable`（用户重试）。
6. **诚实失败**（R08 D9）：派发器抛异常 → `failed`/`INTERNAL` + `run.dispatch_failed` 审计；
   派发器还没到终态就返回 → 同样落 `failed` 再抛 `SchedulerError`（契约违约要响）；Bot 被
   tombstone 的排队行 → `cancelled` + `run.cancelled` 审计（删除是用户的**意图**，不是错误，
   所以没有 error_code）；数据库被锁 → `RunQueueLockedError`，什么都不改。没有任何一条真的
   "静默留在活跃态"。

## 修改须知

- **别在 `scheduler/runs.py` 里写 SQL**。策略/存储的分界是可执行检查（`test_scheduler_purity.py`
  连 SQL 关键字都查）；要加一个读写，就去 `storage/run_queue.py` 加一个方法。
- **状态机只改 `RUN_TRANSITIONS` + 规格 + 测试三处**；`_transition` 的 `from_states` 必须来自
  当前行状态，别把它写成"任意活跃态"——那会把 CAS 变成盲写。
- **别把 claim 改成 SELECT 再 UPDATE**（见关键决策 1）。要"先看再做"就先在 SQL 里表达。
- **别把恢复集合放宽/收窄**：`waiting_approval` 是在飞的（有 worker 在等），重启后必须
  interrupted；`queued` 没有 worker，重启后必须仍然可派发。反向注入 R08 #2 锁这一条。
- **不要给 `runs` 加列**（v8 迁移是冻结历史；要存新事实先问数据车道）。"为什么"进
  `audit_log` 的 payload。
- **不要在这里 import runtime 的实现**：`abort` 与派发器都是注入的；本层只 import
  `runtime.contract` 的类型（`RunOrigin`），`gate-Layers` 的 `_SCHEDULER_FORBIDDEN` 是机械版本。
- **R06 合并时**按上文接缝改委托，不要留下两套 `start_run`/`finish_run` 同时写 `runs`。

## 测试

| 测试 | 守什么 |
|---|---|
| `tests/test_scheduler_runs.py` | 27 条边界：8 线程并发 claim/派发/提交、BUSY 双锁、边表、七状态重启矩阵、checkpoint/resume、每种状态 cancel、tombstone Bot、DB 锁、stale running、dispatch 崩溃、FIFO |
| `tests/test_scheduler_cancel_loop.py` | 真 `LoopRuntime` + 真 `InMemoryApprovalPark`：parked run 从另一线程 cancel → 恰好一个 `run.cancelled("aborted")`、工具未执行；对照用例 allow 后 `waiting_approval→running→done` |
| `tests/test_scheduler_purity.py` | 层纪律的第二把锁（AST 解析 + "策略层不许有 SQL 关键字"） |
| `tests/test_reverse_checks.py` | R08 #1（claim 丢 CAS 守卫 → 并发 claim 测试红）、R08 #2（恢复只处理 running → 重启矩阵测试红） |
