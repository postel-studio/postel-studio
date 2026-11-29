# 03 · runtime — `src/postel_studio/runtime/`

> 层 L0（**纯数据，无 IO**）· R01 新增 · 上游：[模块索引](README.md) · 相关：[02-layers §4](../02-layers.md) ·
> 设计：[16-runtime-design](../../design/16-runtime-design.md) · 规格：[R01-runtime-contracts](../../design/issues/R01-runtime-contracts.md)

## 职责

内核**原生 runtime**（去 ACP 之后的那条线）的**契约层**：运行请求长什么样、一次运行会吐出哪些
事件、provider 能力用什么形状表达，以及一个确定性的 stub runtime——它就是这个契约的第一份真实
实现，R02 起的每一刀都拿它当参照物。

这里**没有** provider 协议/网络适配器（R02）、turn loop（R03）、工具执行（R04）、审批判定（R05）、
持久化（R06）和调度（R08）。那些组件由调用方**注入**：doc 16 §1 要求 runtime 不直接碰网络、
GitHub 或数据库，所以依赖只能从外面进来。R01 先把接缝冻住，后面每刀只填自己那一格。

**为什么先做这一刀**：M1 的用户可见链路（Bot 流式回答 → 工具卡片 → 停止）在实现之前先需要一个
「一次运行 = 一串带 id 的 typed event」的共同语言；没有它，store、UI 和一致性测试会各自发明
事件形状，第三次改动就要改三处。

## 文件

| 文件 | 行数 | 内容 |
|---|---|---|
| `__init__.py` | 112 | 包入口：只 re-export 契约（无逻辑；docstring 声明本包「纯数据」） |
| `events.py` | 339 | 事件联合：`RuntimeEvent` 基类 + 17 个变体 + `EVENT_TYPES` 注册表 + JSON 编解码 |
| `contract.py` | 144 | `RunRequest` 及请求内的全部类型 + `AgentRuntime` Protocol |
| `providers.py` | 26 | `ProviderCapabilities`（doc 16 §4 的六个能力位；适配器是 R02） |
| `stub.py` | 217 | `StubRuntime`：确定性事件脚本 + 协作式 abort（真实实现，不是 mock） |

## 符号表

### `events.py`（339 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `ToolState` | 28 | `running/ok/error/denied`：工具生命周期状态 | `tool.*` 变体、R04 |
| `FinishReason` | 29 | provider 无关的结束原因（适配器归一化到这里） | `turn.done`、R03 |
| `Risk` | 30 | `low/medium/high`：审批展示用的风险档 | `ask`、工具描述、R05 |
| `RunDoneReason` | 31 | `stop/max_turns/max_tokens/wall_clock`：正常终止的四种原因 | `run.done`、R03 |
| `PROVIDER_ERROR_CODES` | 35 | doc 16 §4 的错误归一命名空间（**不是** 07 §1.3 的帧错误码） | `run.error` 的 `code`、R03 |
| `EventDecodeError` | 44 | 载荷解不出来的唯一错误类型 | `event_from_dict`、R06 的读路径 |
| `Usage` | 49 | 一轮的 token 账（`turn.done.usage` 的嵌套类型） | `TurnDoneEvent`、R07 |
| `RuntimeEvent` | 59 | 基类：`run_id` + `thread_id` 两个字段（D2） | 所有变体 |
| `type` | 68 | 只读 property：返回 `EVENT_TYPE`（doc 16 §2 的判别字符串） | store / WS / UI 的 pattern match |
| `RunStartedEvent` … `RunCancelledEvent` | 79–232 | 17 个变体，一个 `type` 字符串一个类；字段与 doc 16 §2 逐项对应 | 全部下游 |
| `AgentRuntimeEvent` | 239 | 联合别名（PEP 695 `type`），`isinstance` 可收窄 | `AgentRuntime.run` 的返回、测试 |
| `EVENT_TYPES` | 262 | **封闭注册表**：`type` → 类；新增变体必须同时改这里、规格和测试 | 编解码、`test_runtime_events` |
| `event_to_dict` | 283 | 事件 → JSON-native dict（`{"type": …, **fields}`） | R06 落库、WS 帧 |
| `event_from_dict` | 317 | dict → 事件；未知 `type` 拒绝、未知**字段**忽略（additive-only） | R06 回放、测试 |

### `contract.py`（144 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `RunOrigin` | 24 | `user/routine/review/resume`：这次运行为什么被发起 | `RunRequest.origin`、R08 |
| `MessageRole` | 25 | `system/user/assistant/tool`：provider-neutral 的角色 | `Message` |
| `ApprovalMode` | 26 | `never/auto/ask`：审批模式 | `ApprovalPolicy`、R05 |
| `ApprovalEffect` | 27 | `always_allow/require_approval/deny`：单条规则的裁决 | `ApprovalRule`、R05 |
| `ModelRef` | 31 | `provider` + `model_id`（doc 16 §1 的 `model` 对） | `RunRequest.model`、R02 注册表 |
| `Message` | 39 | 一条历史消息（含可选 `tool_call_id` / `name`） | `RunRequest.messages`、R06 |
| `ToolDescriptor` | 49 | 工具描述九字段（doc 16 §5）；**执行**是 R04 | `RunRequest.tools`、R04 |
| `Limits` | 64 | 硬停：轮数/token/墙钟/工具输出字节 + `max_subagent_depth`（U33） | `RunRequest.limits`、R03/R08 |
| `ApprovalRule` | 78 | 一条审批规则（tool/category/path glob/命令模式 + effect）；匹配是 R05 | `ApprovalPolicy.rules` |
| `ApprovalPolicy` | 89 | 模式 + 有序规则元组 | `RunRequest.approval_policy` |
| `WorkspaceRef` | 97 | worktree 路径 + 分支（运行被限制在这里，doc 16 §8） | `RunRequest.workspace`、R04 |
| `McpSessionRef` | 105 | 回环 MCP 会话端点（doc 17 §5）；`None` 表示这次运行没有 MCP | `RunRequest.mcp_session` |
| `RunRequest` | 112 | 一次运行的全部输入（doc 16 §1 的字段表） | `AgentRuntime.run`、R08 |
| `AgentRuntime` | 129 | Protocol：`run()` 返回 async iterator + `abort()`（D1） | `StubRuntime`、R02–R09 |
| `AgentRuntime.run` | 138 | **同步**方法返回 `AsyncIterator[AgentRuntimeEvent]`（doc 16 §1 的字面签名） | 调用方、stub |
| `AgentRuntime.abort` | 142 | `async` 方法；协作式取消（D8） | 调用方、stub |

### `providers.py`（26 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `ProviderCapabilities` | 14 | 六个能力位（`tools` / `parallel_tool_calls` / `reasoning` / `images` / `max_context` / `streaming`），frozen | R02 的探针结果、R03 的工具注入判定 |

### `stub.py`（217 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `StubTerminal` | 49 | `done` / `error`：stub 的两种正常终止路径（`cancelled` 只由 abort 产生） | `StubRuntime` 构造 |
| `STUB_ERROR_CODE` | 53 | `provider_invalid`：`run.error` 用的归一码（测试断言它属于 `PROVIDER_ERROR_CODES`） | 测试、R02 的参照 |
| `STUB_*`（其余常量） | 54–60 | 确定性脚本里的工具名/调用 id/子 Bot 名/文本——测试对着命名事实断言，而不是重敲字面量 | `StubRuntime._script`、测试 |
| `_cancelled` | 63 | 把「被 abort」翻译成 `RunCancelledEvent(reason="aborted")` 的位置 | `_stream` |
| `StubRuntime` | 71 | 契约的真实实现：确定性脚本 + 协作式取消 | 测试、R02–R09 |
| `StubRuntime.__init__` | 74 | 只接受 `terminal=`；无 IO、无依赖注入 | 测试 |
| `StubRuntime.run` | 80 | **同步**创建迭代器，并**立刻**登记取消 token（这样 `run()` 之后、首个事件之前 abort 也不丢） | 契约测试、调用方 |
| `StubRuntime.abort` | 88 | 置位 token；未知/已结束的 run id 是 no-op（D8） | 契约测试、调用方 |
| `StubRuntime._stream` | 94 | async generator：脚本 → 每个事件边界检查 token → 终态事件；`finally` 里注销 token | `run` |
| `StubRuntime._terminal_event` | 110 | `done` → `run.done(reason="stop")`；`error` → `run.error(code=STUB_ERROR_CODE)` | `_stream` |
| `StubRuntime._script` | 124 | 规范脚本：**全部值由请求推导**（含 `child_run_id = f"{run_id}.1"`），cap<1 时不出 subagent 对 | `_stream`、确定性测试 |

## 关键决策与理由

**1. 事件是「封闭注册表 + 联合别名」，不是裸 dict（D3）。** 下游要 `isinstance` 收窄、
要 mypy 检查字段名；dict 让这三件事全部退化成 `get("…")`。代价是新增变体必须同时改
`EVENT_TYPES`、规格和 `tests/test_runtime_events.py` 的 `DOCUMENTED_EVENT_TYPES`——这正是想要
的摩擦（反向注入 R01 #3 把 `checkpoint` 从注册表里拿掉，测试必须红）。

**2. 每个事件带 `run_id` + `thread_id`，但**不**带 `seq`（D2）。** doc 16 §2 让 store 分配
`seq`：运行时事件是「载荷」，按线程排序是存储的职责。带 `seq` 会让同一个事件在重放/补写时
出现两个序号事实源。

**3. `AgentRuntime` 是 Protocol，`run()` 是同步方法（D1）。** 同步返回迭代器意味着「构造这次
运行」不会异步失败，调用方可以在第一个事件前 tee/wrap（R06 的 store、R08 的调度都要包一层）；
反过来写成 `async def run()` 只会让包装者多一层 `await`。用 ABC 则逼所有假实现继承，测试和
装饰器都更难受。

**4. 未知 `type` 拒绝，未知**字段**忽略（D4）。** doc 16 §2 的 additive-only 说的是「加字段」：
老消费者看到新字段要忽略。但它没说「未知事件类型」也能放过——把未知事件静默解成
`run.started`，transcript 里就多了一条伪造事件（反向注入 R01 #4 守这条）。

**5. abort 是协作式、幂等、no-op-safe（D8）。** 取消不能从另一个 task 里把迭代器掐死：那会
留下半条工具结果（doc 16 §3：transcript 必须一致）。所以 token 只置位，迭代器在**事件边界**
收尾并发 `run.cancelled`。`run()` 里就登记 token（不是等第一次 `anext()`）——否则「刚 `run()`
就取消」会静默丢失，调度器重启路径上正好有这一刻。

**6. stub 是真实实现，不是 mock（R01-A5/D10）。** 它的每个值都从 `RunRequest` 推导，无时钟、
无随机、无 IO，所以「同一请求两次运行的事件序列逐字节相同」可被断言。R02 的 fake provider 和
R09 的一致性套件都依赖这个性质；一个带随机/时间戳的 stub 会把 flaky 传染给后面所有刀。

**7. U33 在契约里结案（D6）。** `Limits.max_subagent_depth` 默认 1：doc 20 §2 把「子代理深度」
记成 R01 到期；doc 16 §11 说「暴露但限制一层」。字段放 `Limits` 而不是另开配置，是因为它是
一次运行的硬停之一（和轮数/token/墙钟同类）。stub 是第一个实现：cap<1 时不出 `subagent.*` 对。

## 修改须知

- **新增一个事件变体 = 三处同步**：`EVENT_TYPES`（`events.py`）+ 规格
  [R01](../../design/issues/R01-runtime-contracts.md) + `tests/test_runtime_events.py` 的
  `DOCUMENTED_EVENT_TYPES`。漏任何一处，`test_union_covers_every_documented_event_type` 会红
  （这是故意的，见 D3）。
- **不要在 `runtime/*.py` 的注释/字符串里出现 `subprocess` 这个字面量**：
  `tests/test_bind.py::test_git_subprocess_shell_is_disabled` 会**按文本**扫整个包，
  发现除白名单外的文件提到它就失败。想表达「不起子进程」就写「process spawning」。
  （R01 实测踩到：`__init__.py` 的 docstring 里提到它，S5 的守卫变红。）
- **本页符号表的行号是门禁校验的**：`scripts/gate-docs.py` 要求「符号真的出现在所标行」。
  改 `events.py` / `contract.py` / `stub.py` 后按行号回填本页，否则 `check.sh docs` 直接红。
- **序列化只走 `event_to_dict` / `event_from_dict`**：R06 的 `events` 行、WS 帧都从这里出。
  绕过它们自己拼 dict，等于把 additive-only 的兼容承诺拆成两套。
- **分层**：`gate-layers.py` 里 5 个文件共用 `_RUNTIME_FORBIDDEN`（禁 `api` / `web` /
  `storage` / `gitops` / `agent` / `orchestrator` / `candidates` / `diagnostics` + 框架）。
  R02 想注入 provider 时，**由调用方**（将来的 `app`/调度器）注入，不是 runtime 反向 import。
- **`abort()` 只对「已 `run()` 且未结束」的 id 生效**：token 在 `run()` 返回前登记，
  在迭代器 `finally` 里注销。别把注销提前到终态事件之前——那样终态后调 abort 会抛错。

## 测试

| 测试文件 | 守什么 |
|---|---|
| [`tests/test_runtime_events.py`](../../../tests/test_runtime_events.py) | 注册表 == doc 16 §2 的 17 个 type；id 传播；编解码往返 / JSON 可序列化 / 未知 type 拒绝 / 未知字段忽略 / 缺字段拒绝；`assert_type` 收窄 |
| [`tests/test_runtime_stub.py`](../../../tests/test_runtime_stub.py) | 三条终态路径合起来覆盖全部变体；确定性；abort（首个事件前/中途/幂等/未知 id）；U33 深度 cap；协议静态兼容 + 通过协议调用 |
| [`tests/test_runtime_contract.py`](../../../tests/test_runtime_contract.py) | 请求默认值（origin/mcp/规则/深度）、可选字段可表达、U33 默认 1、能力位完整、全部契约类型 frozen |
| [`tests/runtime_util.py`](../../../tests/runtime_util.py) | 共享 `RunRequest` 工厂（非测试文件）：契约字段变动时只改一处 |

反向验证（09 §2.1）：[`tests/test_reverse_checks.py`](../../../tests/test_reverse_checks.py) 的
`R01 #1–#4` —— 取消被吞掉、id 写死、注册表缺变体、未知 type 降级，各自必须让上面某条测试变红。
