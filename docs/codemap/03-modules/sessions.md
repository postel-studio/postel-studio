# 03 · sessions — 运行时持久化（`runtime/{store,transcript,compaction,session}.py` + `storage/run_store.py`）

> 层 L0（四个**纯模块** + **一个显式 IO 边界** `storage/run_store.py`）· R06 新增 ·
> 上游：[模块索引](README.md) · 相关：[02-layers](../02-layers.md) · [runtime](runtime.md) ·
> 设计：[16-runtime-design](../../design/16-runtime-design.md) §6/§7 ·
> schema：[18-schema-v8](../../design/18-schema-v8.md) §3.1/§4 ·
> 规格：[R06-sessions](../../design/issues/R06-sessions.md)

## 职责

把「一次运行 = 一串事件」变成**可重开的会话**：事件 / 消息 / usage / checkpoint 落进 `state.db`
（D01 的 v8 表，**不加 schema**），消息同时追加到 `<状态根>/transcripts/<thread_id>.jsonl`；重启后
从最后一个 checkpoint 续跑；中断的 run 恢复成 `interrupted`（绝不假装成功）并且**不重放半截工具
结果**；超预算的历史压成一条有界摘要（原文一个字都不改）。

**为什么单独一页而不是塞回 `runtime.md`**：R06 有五个文件、一条新的跨层边
（`storage/run_store.py → runtime`）和一个新的存储格式（JSONL transcript），`runtime.md` 已经
覆盖 R01–R04 的契约/provider/loop/tools；混在一起会让「哪里是纯的、哪里碰 SQLite」重新变成
需要通读才能回答的问题。

**分层一句话**：`runtime/` 的四个新文件是**纯的**（R06 D14：不 import `sqlite3`、`pathlib`、
`os`、网络与任何上层），它们只认 `RunStore` Protocol；**只有 `storage/run_store.py` 碰磁盘**，
且它是 `runtime/` 的下游（`runtime` 不反向 import `storage`，无环）。

## 文件

| 文件 | 行数 | 内容 |
|---|---|---|
| `runtime/store.py` | 672 | seam：冻结值对象（`StoredEvent` / `StoredMessage` / `Checkpoint` / `CompactionRecord` / `ThreadSnapshot` / `TranscriptReload` / `RecoveryReport` …）+ `RunStore` Protocol + 类型化失败 + 消息 JSON 编解码/键派生 |
| `runtime/transcript.py` | 364 | JSONL 行格式（`encode_record`）+ 容错读（`decode_bytes`：撕裂尾行/坏行隔离、前缀、异常 token）+ 与索引比对（`compare_with_index`）+ 事件→消息投影（`MessageProjector`） |
| `runtime/compaction.py` | 422 | 确定性压缩规划：先截工具输出、再把旧轮次换成一条有界摘要、最后才报 `fits=False`；`HeuristicTokenEstimator` / `ExtractiveSummarizer` 是默认注入实现 |
| `runtime/session.py` | 449 | 会话生命周期（create/close/activate）+ 记录 tee（`RecordedRun`，先落库再 yield）+ checkpoint 策略 + `resume()`（恢复孤儿 run → 锚点前缀 → 压缩后的 prompt） |
| `storage/run_store.py` | 1016 | **唯一的 IO 实现**：`state.db` 索引（`seq` 事务内分配、确定 id 幂等）+ JSONL 追加（先写原文、再写索引、撕裂尾行修复）+ `recover()` 对账 |

## 符号表（`runtime/store.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `StoreError` | 54 | 持久化失败的基类（R06 D11：不新增 07 §1.3 帧错误码，因为这一刀没有对外表面） | 存储实现、`SessionRunner`、测试的故障注入 |
| `SeqConflictError` | 58 | 重试耗尽仍拿不到 per-thread `seq` | `append_event` / `append_message` |
| `SessionNotFoundError` | 62 | 线程没有 session | `append_message`、`resume` |
| `SessionClosedError` | 66 | session 已关闭（关闭是终态，R06 D6） | `activate_session`、`resume` |
| `RunNotFoundError` | 70 | `finish_run` 找不到 run 行 | `finish_run` |
| `CheckpointMismatchError` | 74 | checkpoint 与库里的消息/run 对不上 → **拒绝续跑**而不是猜（R06-A10） | `resume` |
| `UsageTotals` | 94 | checkpoint 里的累计 token 账（`add` 把一轮 usage 加进来） | `Checkpoint.usage`、`RunOutcome` |
| `StoredEvent` | 140 | 一条 events 行：事件 + per-thread `seq` | 读路径、`Recorder` |
| `StoredMessage` | 156 | 一条 messages 行（也是 JSONL 行的语义模型：`seq`/`message_id`/`run_id`/`Message`） | transcript 编解码、compaction、resume |
| `StoredUsage` | 176 | 一条 usage 行（`cost_micros` 由 `cost_estimate` 换算） | `append_usage` |
| `RunRecord` | 187 | `runs` 行，含 `active` 判据 | `recover`、`ResumePlan.interrupted` |
| `RunStart` | 208 | 记录器注册 run 时知道的全部（origin/provider/model/workspace） | `SessionRunner.record_run` |
| `WorkspaceSnapshot` | 222 | checkpoint 记的 worktree 事实（真实状态机是 R08 的） | `SessionRunner` 构造参数 |
| `CompactionRecord` | 230 | 压缩的**持久化证据**：摘要、被丢弃/保留的 `seq`、预算、估算、工具截断数 | `Checkpoint.compaction`、`resume` 测试 |
| `Checkpoint` | 287 | 可续跑锚点：`message_seq`/`event_seq`/`turn_index`/usage/worktree/压缩记录 + JSON 往返 | 记录器、`resume`、`sessions.last_checkpoint_json` |
| `SessionRecord` | 349 | `sessions` 行 + 材料化的 `last_checkpoint` | 生命周期、`resume` |
| `QuarantinedLine` | 363 | 被隔离的 transcript 行（只记行号/原因/长度，**不回显内容**） | `TranscriptReload`、`RecoveryReport` |
| `TranscriptReload` | 372 | 容错读结果：`records`（全部可解码行）/`prefix_records`（首个坏行之前）/`torn_tail`/异常 token/`consistent` | `reload_transcript`、测试 |
| `ThreadSnapshot` | 397 | 一个线程的全部已解码状态（session/runs/events/messages/checkpoint/transcript） | `read_thread`、`resume` |
| `RecoveryReport` | 417 | `recover()` 改了什么、哪些可信：恢复的 run、healed 行数、隔离行、`unanchored` 消息、异常 token | 启动恢复、`resume` |
| `message_to_json` | 443 | provider-neutral `Message` → 冻结 JSON 形状（索引与 JSONL 共用） | transcript、存储实现 |
| `message_from_json` | 457 | JSON → `Message`；坏形状返回 `None`（读路径隔离，不崩） | transcript、存储实现 |
| `build_message` | 497 | 从解码原语构造 `Message`（让 mypy strict 不靠 `cast`） | 两处解码 |
| `derive_row_id` | 524 | `key` → 确定性行 id（重放幂等的根据，R06 D3） | 存储实现 |
| `RunStore` | 559 | **注入的持久化 seam**（13 个方法，见下） | `SessionRunner`、测试的包装 store |

`RunStore` 方法（同一文件，行号是定义行）：`create_session` 568、`get_session` 572、
`close_session` 576、`activate_session` 580、`read_thread` 584、`reload_transcript` 588、
`start_run` 592、`finish_run` 596、`append_event` 602、`append_message` 606、`append_usage` 617、
`save_checkpoint` 628、`recover` 632、`close` 636。

## 符号表（`runtime/transcript.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `TranscriptRead` | 61 | 纯解码结果：记录、前缀、隔离行、`torn_tail`、`complete_prefix_bytes`（只允许截到这里） | `decode_bytes`、存储实现 |
| `encode_record` | 77 | `StoredMessage` → 一行 JSONL（含 `\n`）；形状由测试钉死 | 存储实现的追加 |
| `decode_line` | 96 | 一行 → 记录 / 隔离（`invalid_json` / `invalid_shape`） | `decode_bytes`、测试 |
| `record_from_payload` | 112 | 一个 JSON 对象 → `StoredMessage`（校验 `seq`/`message_id`/`thread_id`/形状） | `decode_line`、解码容错测试 |
| `decode_bytes` | 144 | 整文件容错读：只有以 `\n` 结尾的行才是完整行；撕裂尾行隔离；坏行仍报前缀；`seq` 跳号报 token | 存储实现 |
| `compare_with_index` | 215 | 纯读结果 ↔ 索引消息比对 → `TranscriptReload`（`missing_from_index` / `missing_from_transcript` / `index_order_mismatch`） | `reload_transcript` |
| `PendingMessage` | 258 | 一条可落库的投影消息 | `MessageProjector.feed/flush` |
| `MessageProjector` | 264 | 事件 → 消息的**纯状态机**（镜像 loop 自己的历史构造；撕裂的 tool call 不落成消息） | 记录器 |

`MessageProjector.feed` 280、`MessageProjector.flush` 312。

## 符号表（`runtime/compaction.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `TokenEstimator` | 46 | 可注入的 token 估算（默认不引 tokenizer 依赖：09 §2.3） | `compact` |
| `HeuristicTokenEstimator` | 59 | 确定性估算：UTF-8 字节 / 3 + 每消息框架开销 | `SessionRunner` 默认、测试 |
| `Summarizer` | 81 | 摘要接缝（模型摘要将来从这里注入） | `compact` |
| `ExtractiveSummarizer` | 91 | 确定性有界摘要：先记总数/`seq` 区间/角色直方图，再逐条截断——**任何情况下都记全量账** | `compact` 默认、测试 |
| `CompactionPlan` | 153 | 该发什么 + 证据：`prompt` / `retained` / `dropped` / `summary` / `estimated_tokens` / `fits` / `reasons`；`record()` 转持久化证据 | `SessionRunner.resume`、`record_run(compaction=…)` |
| `turn_groups` | 209 | 只按 `user` 消息切轮次（保证 assistant `tool_calls` 与它的 tool 结果同组） | `compact`、测试 |
| `compact` | 229 | 规划本体：已装下→不动；否则先截工具输出；再丢最旧轮次换摘要（保留最近 N 轮 + 最后轮 + 全部 system 历史）；装不下就 `fits=False` | `SessionRunner.resume` |

## 符号表（`runtime/session.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `RunOutcome` | 79 | 记录完一次运行的结果：run 行、终态事件、累计 usage、事件/消息数、终态 checkpoint | `RecordedRun.outcome` |
| `ResumePlan` | 91 | 续跑计划：session、checkpoint、`anchored`、`history`（锚点前缀）、`prompt`（压缩后）、`compaction`、`interrupted`、`unanchored`、恢复报告 | 调用方（未来的 app/R08） |
| `RecordedRun` | 112 | **透明 tee**：先落库再 yield 每个事件；提前 `aclose()` = 模拟崩溃（run 留在 `running`，不写假终态） | 调用方、崩溃测试 |
| `SessionRunner` | 244 | 生命周期 + 记录 + 续跑的门面：`create_session` / `close_session` / `append_message`（调用方落用户消息）/ `recover` / `resume` / `record_run` | 调用方、测试 |

`SessionRunner` 方法行号：`create_session` 277、`close_session` 281、`append_message` 285、
`recover` 301、`resume` 307、`record_run` 382（`store` 属性 264、`clock` 268、`workspace` 272）。

## 符号表（`storage/run_store.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `SQLiteRunStore` | 97 | `RunStore` 的真实实现：`open_state_db` 的连接/迁移 + 显式事务（`BEGIN IMMEDIATE`）+ JSONL 追加 | 组合根、R06 测试 |
| `close` | 126 | 关连接（文件仍可被下一个进程读） | 调用方、测试 |
| `read_thread` | 219 | 读整个线程（含 transcript 对账） | `SessionRunner.resume` |
| `reload_transcript` | 237 | 读 JSONL（缺失文件按空+异常报告）+ 与索引比对 | 测试、恢复 |
| `start_run` | 264 | 注册 run（`running`，幂等） | 记录器 |
| `finish_run` | 295 | 只接受终态；重复同态幂等、不同态拒绝 | 记录器、恢复 |
| `append_event` | 322 | 事务内分配 per-thread `seq`（唯一索引兜底 + 有界重试）+ 确定 id 幂等 | 记录器 |
| `append_message` | 360 | **先追加 JSONL（已知 `seq`）再写索引**；失败回滚时把文件截回原偏移 | 记录器、调用方 |
| `append_usage` | 439 | 一轮 usage 一行（幂等） | 记录器 |
| `save_checkpoint` | 482 | 追加 `checkpoint` 审计事件 + 材料化到 `runs.checkpoint_json` / `sessions.last_checkpoint_json`（高水位决定新旧） | 记录器 |
| `recover` | 558 | 对账 transcript（heal 缺失索引行 / 截断撕裂尾行）+ 孤儿 `running` run → `interrupted`（有终态事件则按终态）+ 报告 `unanchored` | 启动恢复、`resume` |

## 关键决策与理由

**1. 运行时仍然「不碰 DB」——DB 能力只在一个登记过的文件里（R06 D1/D14）。**
`runtime/store.py` 只有 Protocol 与冻结值对象；`scripts/gate-layers.py` 给四个新文件用
`_RUNTIME_PURE_FORBIDDEN`，给 `storage/run_store.py` 一份单独的禁止表（放行
`sqlite3`/`pathlib`/`os`，禁上层/网络/子进程）。`tests/test_runtime_purity.py` 把四个文件加进
`PURE_MODULES`，并继续证明 `import postel_studio.runtime` 不拉起任何 IO 模块。
**为什么不是改 `storage/db.py`**：D01 的 v8 表是冻结历史，另一个切片正在并发改那个文件；
V01 已经为同样的理由建了 `storage/repo_bindings.py`（同一条先例）。

**2. `seq` 属于 store，`key` 属于调用方（R06 D2/D3）。** 事件/消息各有 per-thread 计数器
（D01 的两个 unique index），在 `BEGIN IMMEDIATE` 里 `MAX(seq)+1` 分配；调用方只给稳定的
幂等键（记录器用自己的事件流位置 `run-1:e7` / `run-1:m3`），store 用它派生确定行 id
（`sha256(thread|key)`）。重放同一段事件流因此**不重复、不换 seq**——这就是「幂等重放」的实现，
不需要第二张「已写过」表。

**3. 先写原始证据、再写索引（R06 D4）。** 一条消息先追加 JSONL（`O_APPEND` + 单 `write` +
`fsync`，0600），再在同一事务里写 `messages` 行；崩在两者之间留下的「完整 transcript 行 + 缺索引」
由 `recover()` 用行里的 `seq`/`message_id` 幂等补回。反过来（索引有、文件没有）不自动重写文件——
JSONL 是 append-only，缺失会如实报 `missing_from_transcript`，绝不用半截重写掩盖。

**4. 撕裂尾行是「没写完」，不是「一条坏消息」（R06-A6）。** 只有以 `\n` 结尾的行才算完整；
`decode_bytes` 把非换行结尾的残片隔离成 `incomplete_trailing_line` 并给出
`complete_prefix_bytes`，`recover()` 只截到这里（之后的追加才不会和残片粘成一行）。
中间位置的坏行**不修**：报 `invalid_json` + 前缀，文件字节不动（测试钉住「文件没被改写」）。

**5. 消息投影只在轮次边界 flush（R06 D5/D12）。** `MessageProjector` 在一轮里缓冲 assistant 文本与
**已完成**的 tool call，在下一个 `turn.started`（或终态事件）时按 loop 自己的顺序吐出
`assistant(content + tool_calls)` + 每个 `tool` 消息；`tool.started` 之后没有 `tool.done` 的调用
**永远不落成消息**（撕裂的 run 因此不会把半截工具结果写进历史）。消息只在边界落库，崩溃最多
丢一个未 flush 的轮次——它本来就不该算完成。

**6. checkpoint 是「能写到哪」的唯一判据（R06 D7）。** 记录器在 run 开始（`run-start`）、每个轮次
边界（`turn`）、终态（`terminal`）各写一个 checkpoint；`resume()` 的历史 = `seq <= checkpoint.message_seq`
的消息。于是「消息写进去了但 checkpoint 没写成」的崩溃窗口只会留下 `unanchored` 尾巴：**保留在
transcript 里、报告出来、绝不重放**（反向注入 R06 #1 守这条）。

**7. 恢复不撒谎（R06-A5/D8）。** `recover()` 把孤儿 `running` run 标成 `interrupted`
（`error_code='interrupted'`），但**如果 events 里已经有终态事件**，就按那个终态收尾并报
`finished_from_terminal_event`——事件是事实，run 行只是索引。它幂等：第二次跑什么都不改。
反向注入 R06 #3 把 `interrupted` 改成 `done`，崩溃测试必须红。

**8. 压缩只改「下一次发什么」，不改历史（R06 D9/D10）。** 顺序写死：已装下→不动；否则**先截工具
输出**（共享 `loop.TRUNCATION_MARKER`）；再丢掉最旧轮次换成一条 `system` 摘要消息；只有连
「system prompt + 最后轮（工具输出已截到地板）」都装不下才 `fits=False` 并报告溢出。切分只在
`user` 消息处，system 历史消息永远保留，所以 assistant `tool_calls` 与它的 tool 结果不会被拆开。
`dropped_seqs ∪ retained_seqs` **等于全部消息**且不重叠——「没有静默丢历史」是可断言的集合等式；
摘要头部永远记总数/区间/角色直方图，即便逐条行被截断。原文留在 DB + transcript 里，`record()`
只把摘要写进 run-start checkpoint（doc 16 §6「persisted as a summary message」按「摘要进入**发送的
prompt** + 持久化成 checkpoint 记录」实现：往 `messages` 表写合成行会破坏「重载 == 存储」）。

**9. 续跑拒绝猜（R06-A10）。** checkpoint 的 `message_seq` 大于实际消息数、或它指向的 run 不存在
→ `CheckpointMismatchError`，不返回计划。没有 checkpoint 的空会话返回 `anchored=False` + 空历史
（诚实的「从头开始」），而不是一个空的历史成功。

**10. 持久化失败必须炸（R06-A12）。** 记录器不吞存储异常：一个没落库的 run 不许看起来成功。
反向注入之外，`test_store_failure_propagates_out_of_the_recorder` 用真实 store 的故障包装验证
异常上浮且 run 留在 `running`（随后被 `recover` 收成 `interrupted`）。

## 修改须知

- **加一个 `RunStore` 方法 = 同时改 Protocol + `SQLiteRunStore` + 记录器/测试**：Protocol 在
  `runtime/store.py`，实现只在 `storage/run_store.py`。别把 SQL 写进 `runtime/`（gate-layers +
  `tests/test_runtime_purity.py` 双杀）。
- **`seq` 只能由 store 分配**：`append_*` 的 `key` 是幂等键、不是序号；把调用方的序号当 `seq`
  会让重放换 seq，直接破坏「重放幂等」与 D01 的唯一索引语义。
- **JSONL 行格式是冻结契约**：加字段必须同时改 `encode_record`/`record_from_payload`、规格
  [R06 D4](../../design/issues/R06-sessions.md) 与 `tests/test_runtime_transcript.py` 的格式用例；
  改动会破坏「重载 == 存储」。
- **不要「顺手修」中间位置的坏行**：transcript 是 append-only 证据；坏行只隔离并报告
  （`test_mid_file_corruption_is_reported_and_not_rewritten` 钉住文件字节不变）。撕裂尾行是唯一
  允许截断的东西（它从来不是一条记录）。
- **`messages` 表没有 `run_id` 列**（v8 在 runtime 之前就定了）：run id 随消息一起放进
  `content_json`（`_encode_content`），别去加列——schema 版本是冻结历史（见 06 T46）。
- **checkpoint 的新旧由高水位（`message_seq`/`event_seq`）决定，不是墙钟**：两次不同进程的时钟
  不可比；`created_at` 只做最后的 tie-break。改成纯时间比较会让「重启后续跑」把 checkpoint 退回
  旧值（本地实测过：第二个进程的时钟从 1000 重新开始）。
- **终态只能从 events 推**：给 `recover()` 加分支前先问「这个状态有没有事件证据」；把
  `running` 直接标 `done` 就是假成功（反向注入 R06 #3）。
- **压缩不许碰存储**：`compact()` 只接收 `StoredMessage`、只返回计划；要「持久化摘要」就放进
  checkpoint（`CompactionRecord`），永远不要往 `messages` 表写合成消息（会破坏 A3 的相等性）。
- **工具输出截断共用 `loop.TRUNCATION_MARKER`**：压缩、loop 回灌、工具箱三处必须同一个标记，
  否则模型/测试分不清「截断」与「短内容」。
- **改 `storage/run_store.py` 的文件写路径 = 过 05 §安全红线**：transcript 目录 0700、文件 0600，
  内容含用户消息；路径由 `thread_id` 拼，必须过字符白名单（`_transcript_path` 已拒绝 `/`、`\`、
  NUL、换行）。
- **本页符号表的行号是门禁校验的**（`scripts/gate-docs.py`）：改这几个文件后按行号回填，否则
  `check.sh docs` 直接红。

## 测试

| 测试文件 | 守什么 |
|---|---|
| [`tests/test_runtime_run_store.py`](../../../tests/test_runtime_run_store.py) | **真实临时 SQLite + JSONL**：per-thread `seq` 唯一/并发无丢/唯一索引拒绝重复、事件重载逐字、run 状态跟终态、重载 == 存储、空会话/幂等 create/关闭、撕裂尾行隔离+下次追加自愈、中间坏行只报告不改写、`recover` 补索引行（幂等）、checkpoint 材料化（高水位不回退）、usage 幂等、孤儿 run → `interrupted`、终态事件收尾、**第二进程重启**重载/续跑、checkpoint 超前/run 丢失被拒 |
| [`tests/test_runtime_sessions.py`](../../../tests/test_runtime_sessions.py) | 记录一次真实 loop run 的 events/messages/usage/checkpoints；tee 透明；**重启续跑**（新连接新 runner，续跑的 `ProviderRequest.messages` == 锚点历史 + 新用户消息）；append-only 字节前缀；崩溃在 tool 轮 → `interrupted` 且无 tool 消息/不重放；陈旧 checkpoint → `unanchored` 排除；压缩在 run-start checkpoint 里被记录且原文不变；压缩跨重启确定；存储故障上浮 |
| [`tests/test_runtime_transcript.py`](../../../tests/test_runtime_transcript.py) | JSONL 行格式冻结、往返、撕裂/坏行/异线程/跳号/未知字段、投影顺序与「撕裂 tool call 不落消息」 |
| [`tests/test_runtime_compaction.py`](../../../tests/test_runtime_compaction.py) | 装得下就不动、边界精确、超预算结果在预算内且摘要覆盖全部丢弃消息、确定性、工具输出先截（共享标记）、单轮过大、地板溢出如实报告、tool 对永不拆散、system 历史保留、摘要上界 |
| [`tests/test_runtime_purity.py`](../../../tests/test_runtime_purity.py) | 四个新文件被分类为纯模块；`runtime` 包导入不拉起 IO |
| [`scripts/gate-layers.py`](../../../scripts/gate-layers.py) | 四个纯文件 + `storage/run_store.py` 的禁止前缀（`_RUNTIME_PURE_FORBIDDEN` / `_RUNTIME_STORE_FORBIDDEN`） |

反向验证（09 §2.1）：`tests/test_reverse_checks.py` 的 `R06 #1–#4` —— 续跑无视 checkpoint 重放
未锚定尾巴、压缩丢旧轮次却不写摘要、恢复把中途死掉的 run 标成 `done`、transcript 撕裂尾行直接抛异常，
各自必须让上面某条测试变红。
