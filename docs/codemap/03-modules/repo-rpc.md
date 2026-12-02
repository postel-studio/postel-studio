# 03 · repo-rpc — D04b 的 M4 仓库域 handler（worktree / workstream / submission / review）

> Layer **L3**（`api/worktree_rpc.py` + `api/submission_rpc.py`，只做参数↔端口与载荷）+
> 一个纯投影模块（`api/protocol_events.py`）· 413 + 445 + 145 lines ·
> Upstream: [module index](README.md) · Related:
> [protocol](protocol.md)（D04 的 RPC 核心与本刀的 `thread.events`）、
> [worktree-provider](worktree-provider.md)（V02：acquire/release/reset/checkpoint、fix 检出）、
> [workstreams](workstreams.md)（V03：分支分配与 freshness）、
> [submissions](submissions.md)（V04：提交 squash、轮次、评审策略）、
> [integration](integration.md)（V05：八条 gate、ff-only、回滚）、
> [07 §4.14.3](../../design/07-api-contract.md)、[19](../../design/19-repo-domain.md)、
> [D04b spec](../../design/issues/D04b-rpc-groups.md)

## Responsibility

D04 把四个方法组留成 `UNKNOWN_METHOD`，因为 V02–V05 当时还不存在
([D04 §4](../../design/issues/D04-rpc-core.md#4-deferred-to-d04b-explicit-list))。V02–V05
合并后本刀把它们接上，**并补两件协议缺口**（U02 §8.1/§8.3、U07 §7.1/§7.2）：

1. **`thread.events`**（`api/protocol_rpc.py:539` 的 handler + `api/protocol_events.py`）——
   按 `seq` 升序分页读 D01 的 `events` 表，每条带**落库的 payload**（原样）与一个 live-frame
   投影（`topic`/`frame`，没有对应 topic 的事件是 `null`）。刷新后工具卡/审批卡/run 历史靠它恢复。
2. **`agent.tool.done.output`**（`runtime/events.py` 的 `ToolDoneEvent.output` +
   `api/runs.py` 的发布点）——工具的真实文本输出随终态事件一起走，64 KiB 上限 + 截断标记，
   这样 U02 的 diff 卡画的是真补丁而不是编的。
3. **`worktree.get/reset` + `acquire{purpose:"fix"}`**（`api/worktree_rpc.py`）——V02 的 M4
   生命周期行 + 真实 git 检出；`reset` 是唯一破坏性动作，先分类事实再动手。
4. **`workstream.list/get/allocate/abandon`**（同文件）——V03 服务原样 + doc 19 §2 的 freshness。
5. **`submission.list/get/create/diff`、`review.start/comment/decide`、
   `submission.integrate`**（`api/submission_rpc.py`）——V04 的流程服务（不是 D04a 的
   round-only `ReviewStore`）与 V05 的集成。
6. **两个 settings 消费者**：`bot.create` 继承 `settings.defaultApprovalMode`
   （`api/protocol_rpc.py` 的 `_default_approval_mode`），`theme` 进 `SETTINGS_KEYS`。

为什么 handler 分成两个模块而不是继续堆进 `protocol_rpc.py`：那个模块是 bots/folders/groups/
threads/settings/models 的**兼容铰链**（带 `repoId` 走 M3、不带走 v10），已经 558 行；本刀
新增的 15 个方法全部属于**仓库域**（worktree/workstream/submission/review），与聊天/名册没有
共享状态，放一起会让"改哪一处"变得难判断。两个新模块的层纪律与既有 handler 完全相同：只向下。

## Files

| File | Lines | Content |
|---|---|---|
| `api/protocol_events.py` | 145 | `event_entry` / `live_frame` / `live_topic` + `_TERMINAL_STATES` / `_TOPICS`（事件类型 → live topic 的唯一映射）；`_capped` 复用 `domain.protocol.frame_output` |
| `api/worktree_rpc.py` | 413 | `WorktreeRpc`（get / acquire / reset / release / list）、`WorkstreamRpc`（list / get / allocate / abandon）、`LegacyWorktreeApi` Protocol、`_is_dirty` / `_checkout_payload` / `_freshness_payload`、`WORKTREE_BUSY/DIRTY/LIMIT` 常量 |
| `api/submission_rpc.py` | 445 | `SubmissionRpc`（list / get / diff / create / start / comment / decide）、`IntegrationRpc`（integrate）、`NoMaintainerRoster`（M4 的生产 reviewer 接缝）、8 个载荷构造函数 |

## 符号表（`api/worktree_rpc.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `PURPOSES` | 87 | `acquire` 的 `purpose` 闭集（`main`/`fix`） | `WorktreeRpc.acquire` |
| `WorktreeRpc` | 109 | `worktree.get/reset` + `purpose:"fix"` 的 acquire；`list/release` 委托 S7 | `api/app.py` 的 `Providers` |
| `WorktreeRpc.get` | 140 | 行 + `checkouts()` + git 的 dirty 判定；无行 = `state:"absent"` | `worktree.get` |
| `WorktreeRpc.acquire` | 176 | `purpose` 缺省/main 走 S7（字节一致），`fix` 走 `_acquire_fix` | `worktree.acquire` |
| `WorktreeRpc._acquire_fix` | 273 | 计数 fix 检出 → `WORKTREE_LIMIT`，否则 V02 `acquire_fix_checkout` | 上一行 |
| `WorktreeRpc.reset` | 351 | 先分类（无行/leased/dirty/clean）再调 V02 的唯一 `reset --hard` | `worktree.reset` |
| `WorkstreamRpc` | 477 | `workstream.list/get/allocate/abandon`，载荷 = 行 + freshness | `api/app.py` |
| `WorkstreamRpc.list` | 484 | 恰好一个 `repoId` 或 `botId`（两个/零个都 `INVALID_PARAMS`） | `workstream.list` |
| `WorkstreamRpc.allocate` | 507 | V03 的幂等分配 + `created` / `branchExisted` | `workstream.allocate` |
| `WorkstreamRpc.abandon` | 523 | V03 的 abandon（保分支）+ `changed` | `workstream.abandon` |
| `_is_dirty` | 572 | `git status --porcelain` 的唯一实现（`gitops.worktrees.is_dirty`），目录不在 = 不脏 | `get` / `reset` |
| `WORKTREE_BUSY` / `WORKTREE_DIRTY` / `WORKTREE_LIMIT` | 44-49 | doc 19 §1 的三个冻结码（本刀在 07 §1.3 + `ERROR_TEXT` 登记） | `reset` / `_acquire_fix` |

## 符号表（`api/submission_rpc.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `STATE_FILTERS` | 71 | `submission.list` 的 `state` 闭集（= D02 的七状态） | `SubmissionRpc.list` |
| `SubmissionRpc` | 82 | `submission.*` + `review.*` 的 handler（V04 流程服务） | `api/app.py` |
| `SubmissionRpc.list` | 92 | 真行 + **未过滤**的 `counts`（U06-S04 的四个数） | `submission.list` |
| `SubmissionRpc.get` | 117 | `detail()` + V05 的 integration 台账行 | `submission.get` |
| `SubmissionRpc.diff` | 126 | 全量 `base..head` 或某轮的 `prev..head` 增量 | `submission.diff` |
| `SubmissionRpc.create` | 150 | V04 `submit`（squash + 开第 1 轮） | `submission.create` |
| `SubmissionRpc.start` | 167 | `open → in_review`（幂等） | `review.start` |
| `SubmissionRpc.comment` | 177 | V04 的评论校验（body/authorKind/severity/path/line） | `review.comment` |
| `SubmissionRpc.decide` | 210 | **流程**决策：关轮次 + 动提交（一个事务） | `review.decide` |
| `IntegrationRpc.integrate` | 243 | V05 `integrate`；拒绝是**结果**（`refusalCode` + blockers） | `submission.integrate` |
| `NoMaintainerRoster` | 263 | M4 的生产 `ReviewerSource`：没有维护者就答"没有"（`NO_REVIEWER` → `manual`） | `api/app.py` 的组合根 |
| `outcome_payload` | 394 | V05 的冻结 outcome → 帧载荷（含 `gates`/`blockers`/`nextStep`） | `IntegrationRpc.integrate` |

## 关键决策与理由

**1 · `thread.events` 的两层载荷（`payload` + `topic`/`frame`）。** 刷新后要重建卡片，客户端
需要的是**订阅时看到的那一帧**；而"这一帧是不是真的发生过"只能靠落库的 payload 证明。所以每
条事件同时给：原样 payload（唯一事实源）+ 投影（方便渲染）。投影**只从 payload 读**，不发明
字段（反向注入 D04b #1 把 payload 换成合成对象，目标测试立刻红）。`text.delta`/`text.done`
有 live topic 但**故意不投影**：它们的 live 载荷里有执行器现场铸的 `messageId`，运行时事件里
没有——猜一个 id 比缺这一条更糟（消息本身从 `thread.messages` 读）。

**2 · 工具输出为什么是 64 KiB 而不是 1 MiB。** 一帧要放进 02b §5 的 1 MiB 包络（还有
addressing/result 字段）；64 KiB 已经是 R04 默认单调用上限（`DEFAULT_MAX_OUTPUT_BYTES`）的
四倍。截断用 `TRUNCATION_MARKER` 标出来，且 `outputTruncated` 把"loop 已截"和"帧又截"两件事
合并成同一个布尔（`domain.protocol.frame_output`）——客户端不该区分是谁截的，只该知道"这不是全部"。

**3 · `worktree.get` 与 `worktree.list` 是两个形状。** `list` 是 S7 的 git 派生载荷（07 §2.8
冻结七字段），`get` 是 M4 生命周期行（`state`/`leaseRunId`/`baseSha`）+ 真实检出。合并会破坏
已发布的载荷契约；两个形状对应两个问题："这个仓库下本内核有哪些检出（git）"与"这个 Bot 的
工作区现在处于生命周期哪一格（行 + git）"。

**4 · `reset` 先分类再动手。** V02 的拒绝是粗粒度的（`BUSY` 覆盖租约，`WORKTREE_CONFLICT`
同时覆盖"脏但没确认"和"目标被占"）。frame 层先读三件事实（有行吗 / leased 吗 / git 说脏吗）
再答**名字对得上**的码：`WORKTREE_BUSY` / `WORKTREE_DIRTY` / `INVALID_PARAMS`。用户因此拿到
正确的下一步（等 run 结束 / 确认丢弃 / 补参数），而不是统一的"有冲突"。破坏性实现仍然只有
V02 一处（checkpoint → hard reset），本模块一次 `git` 都不跑（dirty 走
`gitops.worktrees.is_dirty`，与 S7 同一个实现）。

**5 · `review.decide` 走 V04 的流程服务。** `ReviewStore`（D04a）只签轮次；一帧只关轮次、
不动提交，U05 就会显示"已决策但还在 in_review"。`SubmissionService.decide` 在一个事务里
关轮次 + 移状态，`review.decide` 只调它（V04 Q2 的裁决；目标测试同时断言**帧**与**库行**）。

**6 · 集成拒绝是结果，不是错误帧。** 07 §1.2 的错误包络只有 `{code, message}`，没有 data 槽；
把拒绝当错误帧发出去，`blockers`/`matchedPaths`/`nextStep` 就丢了——而 doc 19 §5 要求 worker
据此 rebase + 开新轮。所以 `integrated:false` 走 `ok`，`refusalCode:"INTEGRATION_BLOCKED"` 与
数据一起回来；只有"世界不对劲"（未知提交、仓库不可用、回滚无法证明）才抛错误帧。

**7 · 生产不接 emit（D12）。** V02–V05 都收 `emit` 回调并发 doc 19 §7 的事件名。这些名字
**不在** `frames.KNOWN_TOPICS` 里——发出去没人订阅得到，是死面。本刀因此不注入 sink：动作
结果走应答。将来注册 topic 的那一刀只需把 hub 适配器传给同一批构造函数。

**8 · 生产没有维护者 Bot（D04b Q4）。** M4 没有"评审人分配"字段（doc 19 §9 的未决项），所以
`NoMaintainerRoster` 一律答"没有"：策略记录报 `NO_REVIEWER` 并强制 `effective:"manual"`。
它**不**从名册里挑一个（挑"第二个 Bot"等于伪造一个没人授予的权限）。

## 修改须知

- **加方法**：`api/gateway.py` 的 `Providers` 加字段 + `dispatch()` 加一行；`api/app.py` 注入。
  不要往 `protocol_rpc.py` 里塞仓库域方法（见上文分层理由）。
- **改 `worktree.list/acquire/release` 的载荷**：那是 S7 的冻结契约（07 §2.8 恰好七字段），
  `tests/test_worktree.py` 逐字段断言。要加事实就加在 `worktree.get`。
- **动 `_is_dirty`**：它和 S7 的回收判定必须一致（同一个 `is_dirty`）；自己写一份
  `git status` 解析会在 S7 与 D04b 之间制造第二种"脏"的定义。
- **动 `ToolDoneEvent`**：`runtime/events.py` 是 R01 的封闭注册表，加字段必须同步
  `docs/design/16-runtime-design.md` §2 与 `tests/test_runtime_events.py`（本刀加 `output` 时
  两边都改了；旧 payload 仍能解码 = `output=""`）。
- **动 `thread.events` 的条目键集**：客户端按 `topic` 分派、按 `payload` 读事实；
  `tests/test_d04b_events_tools.py::test_event_entry_shape_is_frozen` 断言键集。
- **想接 emit**：先把事件名加进 `frames.KNOWN_TOPICS` 与 07 §4.14.2 的表，再把 hub 适配器传给
  `WorkstreamService` / `SubmissionService` / `IntegrationService` / `WorktreeProvider` 的构造。

## 测试

| 文件 | 守什么 |
|---|---|
| `tests/test_d04b_events_tools.py` | `thread.events` 读落库行、分页、未发布类型、删行即消失；工具输出上限与标记；真 `git.diff` 补丁；`agent.tool.done` 的 live 与 replay 逐字段一致；`defaultApprovalMode` 继承并到达 run；`theme` 往返与坏文件降级 |
| `tests/test_d04b_rpc_groups.py` | `worktree.get/reset/acquire(purpose:fix)`、`workstream.*`、`submission.*`、`review.*`、`submission.integrate` 的真 git/真 SQLite 行为与边界；三个新码真的被产出 |
| `tests/test_reverse_checks.py` | 反向注入 `D04b #1..#4`（合成 payload / 占位空页 / 不截断 / 错误的码） |

## D09 追加（issue #128）：bind / unbind 的角色门

`RepoRpc` 的构造函数多一个关键词参数 `bots`（`BotRoleLookup`）。`bind(params, *, actor=None)`
与 `unbind(params, *, actor=None)` 在碰 service/legacy 之前先过 `require_manager(actor)`：
`actor=<worker botId>` → `PERMISSION_DENIED`，且**不产生任何绑定副作用**；`actor=None`（本地人）
与 manager Bot 放行，既有行为不变。
