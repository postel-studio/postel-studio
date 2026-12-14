# 03 · native-runs — `src/postel_studio/api/native_runs.py`

> 层 L3（**唯一**允许向上 import 的 L3 文件）· 183 行 · 上游：[模块索引](README.md) · 相关：[D04 规格 §11 U-D04-2](../../design/issues/D04-rpc-core.md)、[U02 规格 §9](../../design/issues/U02-chat.md)、[runtime](runtime.md)

## 职责

D04 的 `RunFactory` 组合根：把一个 `api.runs.RunSpec`（D04 已经解析好的纯数据：Bot、provider /
model、历史、工作区、审批模式）装配成一次真运行所需的运行时对象，交回
`RunsService.execute()` 去驱动、持久化与发布。

**它存在的原因是一处历史缺口**。D04 冻结了 `run_factory: RunFactory | None` 这个接缝，并在
自己的开放项里写明 **U-D04-2「生产 run 接线属于 A01」**；A01 只把 `provider_factory` 接进了
**任务**路径（`runner.NativeSessionFactory`），D04 的这个接缝一直没人填。后果是 shipped 内核
（`postel-studio serve`）里每一次 `thread.send` 都会：

```text
thread.message.created      （用户消息已落库）
run.updated {state:"queued"}
workspace.updated
run.updated {state:"failed", errorCode:"ADAPTER_UNAVAILABLE"}   ← 没有文本、没有工具事件
```

U02 是第一条有用户可见会话的切片，没有这个接线它就无法被验收（"流式文本"没有数据源），
所以接线落在 U02（wave lead 批准，单独一个 commit，边界见规格 §9）。

## 不做什么（同样是契约）

- **不写第二个 store**。R06 的 `SQLiteRunStore` 写的是同一批 `events` / `messages` / `runs` 行；
  两个记录器会让每个事件写两行、`seq` 分配两次。R06 吸收 D04 的状态绑定是 D04 自己的开放项
  **U-D04-1**，不是这一刀能裁的 —— 所以记录器仍然是 D04 的 `ProtocolStore`，本模块只**报告**
  这个冲突（`docs/design/issues/U02-chat.md` §8 第 1 条），不制造它。
- **不调度**。一次 run 按需构建；认领、重试、排队是 R08。
- **不解析凭据**。provider 来自注入的 `provider_factory`（A01 给测试/验收留的缝）或
  `runner.build_provider`（读环境）；两者都不可用时抛 `RunStartError(ADAPTER_UNAVAILABLE)`，
  D04 把 run 落成 `failed` + 该码 —— **绝不编造回答**。
- **不发布事件**。持久化与发布都只属于 `RunsService`（先落库再发布，D19 规则 1）。

## 符号表

| 符号 | 行 | 做什么 |
|---|---|---|
| `ADAPTER_UNAVAILABLE` | 82 | 07 §1.3 已登记的码：这条 run 起不来（与 D04 用同一个） |
| `MSG_NO_PROVIDER` | 84 | 静态文案，不含路径 / 凭据 / 栈 |
| `APPROVAL_TIMEOUT_SECONDS` | 88 | `600.0`：一次 `ask` 最多停 10 分钟（人能答完，worker 线程不会被永久占住） |
| `NativeRunFactory` | 91 | `RunFactory` 的实现；构造参数 `config` / `provider_factory` / `park` / `limits` / `approval_timeout_seconds` / `audit_factory` / `resolver` / `record_model` / `record_input` / **`approval_rules`**（U28） |
| `NativeRunFactory.config` | 140 | 解析后的 `ProviderConfig`（不暴露 secret，`repr=False`） |
| `NativeRunFactory.build(spec)` | 145 | `RunSpec` → `(LoopRuntime, RunRequest)`；真 R04 工具清单、R05 门与 park、A01 的 provider 解析 |
| `NativeRunFactory._custom_rules` | 207 | U28：每次 `build()` 调一次 `approval_rules` 闭包（当前 settings 里的规则）；坏盘值（`ApprovalRulesInvalidError`）→ `RunStartError("INVALID_PARAMS", MSG_APPROVAL_RULES_INVALID)`，**不缓存、不静默忽略** |
| `NativeRunFactory._provider(model)` | 284 | 注入缝优先，其次 `runner.build_provider`；失败如实抛 `RunStartError` |
| `_history(spec)` | 299 | `spec.history` → 运行时消息（丢空正文、只留 user/assistant/system） |

装配出来的对象（都在下游模块里，本模块只负责接线）：

| 组件 | 来自 | 为什么必须是它 |
|---|---|---|
| `LoopRuntime` | R03 `runtime/loop.py` | 真回合循环：流式、工具轮次、恰好一个终态事件 |
| `ToolRegistry` | R04 `runtime/tools/registry.py` | 真工具（`fs.*` / `exec.run` / `git.*`），根固定在 run 的工作区 |
| `RuleApprovalGate` + `approval_path_resolver` | R05 `runtime/approvals.py` | 路径收敛 + 按 Bot 权限/审批模式求值；`confirm` 在决策后重解一次（TOCTOU） |
| `InMemoryApprovalPark` | R05，**由 `app.py` 注入** | `run.approve` 与 run 必须共用同一个 park（一条通道两个方向，D9） |
| `RunAudit` | A01 `runner.py` | 工具调用落 `audit.jsonl`（`audit.list` 读的那份）；失败只记日志、不失败 run |
| `policy_for(permission, approval_mode, custom_rules)` | A01 `runner.py` | 权限阶梯 + 审批模式 + **U28 自定义规则** → 有序的 R05 策略；自定义 deny/ask 收紧内置放行，allow 不覆盖内置拒绝；**未知权限 fail-closed**（`never`，不应用自定义规则） |
| `DEFAULT_LIMITS` | D04 `api/runs.py` | 轮次/令牌/墙钟上限（M1 的数字，R08 再按 Bot 覆盖） |

## 关键决策与理由

### 为什么这个文件在 `api/` 而不是 `runner.py`

`runner.py` 是 L2：它不认识 `api/`（反向 import 会把 C01 消掉的环重新造出来）。而这条接缝
**必须**有人把"api 的 `RunSpec`"翻译成"runtime 的对象"—— 那个翻译点只能在一个既认识
`api.runs.RunSpec`、又认识 runtime 的位置。放在 `api/` 并把它登记成"允许向上 import 的 L3"
（`scripts/gate-layers.py` 的 `api/native_runs.py` 条目写明了理由），比偷偷在 `runner.py` 里
反向 import `api` 更诚实，也比让 `RunsService` 自己 new runtime 更干净（`RunsService` 必须
保持"只编排、不装配"）。

### 为什么注入 park 而不是自己 new 一个

`run.approve` 在 `RunsService.approve` 里对**同一个** `InMemoryApprovalPark` 决策（D04 D9）。
如果 factory 自己 new 一个，ask 会停在一个没人能答的 park 上——UI 上的"允许"会永远超时。
`app.py` 因此传 `park=approval_park`（构造 `RunsService` 用的那一个）。

### 为什么没有 provider 时抛而不是给个空流

一次"没有配置模型"的运行如果流回空文本，UI 会显示一条空消息，用户会以为模型答了"没有内容"。
抛 `RunStartError(ADAPTER_UNAVAILABLE)` 让 run 落成 `failed`，页面把它翻成「没有可用的模型
提供方：检查设置里的 provider / model」（`RUN_ERROR_TEXT`，见 assets 页）—— 这是可行动的。

### 为什么 `audit_factory` 是注入的

验收与测试要在"不写 `audit.jsonl`"的前提下跑同一条路径（临时 HOME 里写也可以，但测试更
愿意断言内存里的 entries）。生产路径用默认值 `RunAudit(bot_id, permission)`。

## 修改须知

| 如果你要… | 还必须 |
|---|---|
| 换 provider 的解析顺序 | A01 的 `build_provider` / `ProviderConfig` 是唯一来源；这里只做"注入缝优先" |
| 加 R06 记录器 | **先让 R06 吸收 D04 的状态绑定（U-D04-1）**，否则同一 run 两个记录器、`seq` 打架 |
| 改审批超时 | `APPROVAL_TIMEOUT_SECONDS` 是**人答题**的上限；改小会让长审批被误判超时（R05 A5） |
| 让它调度/重试 | **不要**：那是 R08；factory 每次只构建一次 |
| 在 `build()` 里写库 | **禁止**：持久化只属于 `RunsService`（先落库再发布，D19 规则 1） |
| 改工具清单 | 清单来自 R04 的 `ToolRegistry.descriptors()`，不在这里硬编码 |

## 测试

| 测试 | 守什么 |
|---|---|
| `tests/test_u02_chat.py::test_u02_native_run_factory_builds_the_real_runtime` | 装配出真 `LoopRuntime` + 真工具 + 请求字段（run/thread/model/历史/策略/工作区） |
| `…::test_u02_native_run_factory_fails_honestly_without_a_provider` | 没凭据 → `RunStartError(ADAPTER_UNAVAILABLE)`，不是空答案 |
| `…::test_u02_shipped_app_streams_text_and_a_tool_card` | **shipped** `create_app()`（不注入 factory）+ 本地真 HTTP/SSE provider → 至少两帧 delta、一条 `thread.message.done`、终态 `done`、答案逐字相等 |
| `…::test_u02_shipped_app_reports_a_run_without_a_provider` | 没有 provider → `failed`，没有 `thread.message.done` |

U28 起 `build()` 的审批策略多一段：`api/app.py` 注入的 `approval_rules` 闭包在**每次 build** 读
`SettingsStore.read()`，所以下一个 run 看到新规则、不用重启；盘上 `approvalRules` 无效时 build 抛
`RunStartError(INVALID_PARAMS)`（`RunsService.execute` 保留这个码与 message，不再压成
`ADAPTER_UNAVAILABLE`）。测试：`tests/test_u28_approval_rules.py`。

端到端那一层由 `tools/acceptance/u02_chat.mjs` 覆盖：它起**真的** `postel-studio serve`（不注入
任何 factory）与一个真 SSE provider 子进程，在真 Chrome 里把工具卡、审批卡、停止、刷新、重连
全都跑一遍（56 条 CHECK）。
