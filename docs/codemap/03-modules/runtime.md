# 03 · runtime — `src/postel_studio/runtime/`

> 层 L0（**纯数据 + 两条显式 IO 边界**：wire adapter 与 tools 子包）· R01–R07 新增 ·
> 上游：[模块索引](README.md) · 相关：[02-layers §4](../02-layers.md) ·
> 设计：[16-runtime-design](../../design/16-runtime-design.md) ·
> 规格：[R01-runtime-contracts](../../design/issues/R01-runtime-contracts.md) ·
> [R02-provider-seam](../../design/issues/R02-provider-seam.md) ·
> [R03-turn-loop](../../design/issues/R03-turn-loop.md) ·
> [R04-tools](../../design/issues/R04-tools.md) ·
> [R05-approvals](../../design/issues/R05-approvals.md) ·
> [R06-sessions](../../design/issues/R06-sessions.md)（R06 的四个纯模块与唯一 IO 实现单列在
> [sessions](sessions.md)） ·
> [R07-interrupt-retry-usage](../../design/issues/R07-interrupt-retry-usage.md)

## 职责

内核**原生 runtime**（历史：A01 去掉 ACP 之后的那条线）的**契约层 + provider 接缝 + turn loop**：运行请求
长什么样、一次运行会吐出哪些事件、provider 能力/分片/错误用什么形状表达（R01/R02），以及
**一次真实运行怎么循环**（R03：streaming 转发、tool call 组装/执行/回灌、终止与限额）——确定性
stub runtime 与确定性 fake provider 是它的参照物，`LoopRuntime` 是第一个真实实现。

**R06 的会话层**（`store.py` / `transcript.py` / `compaction.py` / `session.py`）同样是纯模块，
单列在 [sessions](sessions.md)：它们的唯一 IO 实现是 `storage/run_store.py`，本包不 import 它。

**工具执行**（R04）也进了本包，但只在一个显式 IO 边界里：`tools/` 子包实现 R03 的
`ToolExecutor` 接缝（六个 M1 原生工具 + worktree confinement + 审计接缝）。它和 `openai_chat.py`
是同一条纪律的两个例外——**能力只在登记过的文件里**：`runtime/__init__.py` 不 import 它，
组合根显式 `import postel_studio.runtime.tools`；`scripts/gate-layers.py` 的
`_RUNTIME_TOOLS_FORBIDDEN` 放行 `pathlib`/`os`/`subprocess`，同时仍然禁止上层、框架、sqlite 与
整条网络栈。审批**判定**在 R05 落进了同一个包，但同样是纯的：`approvals.py` 只做判定、parking 和决策数据，
路径解析（R04 的 `resolve_workspace_path`）、决策落库（R06/R08 的 `approvals` 表）都由**外面注入**；
`LoopRuntime(provider, executor=…, gate=…, park=…, clock=…)` 就是把这条纪律落成构造参数——loop
自己不知道任何具体 provider、工具或审批实现，审批的 `ask` 事件归 loop、等待归 park。R07 把**中断**、
**重试**与 **usage 记账** 也放进同一个 loop：每次 in-flight await 都与 run 的取消事件赛跑（取消的是
调用本身，不只是置一个 flag），`runtime/retry.py` 是纯算术的重试策略（sleep/rand 注入），usage 按
「完成的 model round」累计一次、并在 error/cancel 终态前补一张累计快照。持久化与调度（R06/R08）、
conformance（R09）仍然不在本包：**R09 是测试级的单一 runner**，见下面
[§R09](#r09--runtime-一致性套件测试级)。

**为什么先做 R01**：M1 的用户可见链路（Bot 流式回答 → 工具卡片 → 停止）在实现之前先需要一个
「一次运行 = 一串带 id 的 typed event」的共同语言；没有它，store、UI 和一致性测试会各自发明
事件形状，第三次改动就要改三处。

**为什么 R02 是 provider 而不是直接接真实 API**：R03 的 turn loop 需要「可重放的模型流」才能
被测。R02 先把 **fake provider（纯数据脚本）** 和 **一个真实 wire adapter** 同时立起来，并用
真实本地 HTTP server 证明 SSE 解析/错误归一，这样 R03/R09 的实现不必依赖第三方网络。

## 文件

| 文件 | 行数 | 内容 |
|---|---|---|
| `__init__.py` | 366 | 包入口：re-export 纯契约、provider 接缝、loop 接缝、R05 审批接缝与 R06 的会话/压缩/存储 seam（**不** re-export wire adapter，见 D8；也**不** re-export `storage/run_store.py`） |
| `__init__.py` | 374 | 包入口：re-export 纯契约、provider 接缝、loop 接缝、R05 审批接缝、R06 会话/压缩/存储 seam 与 R07 的 `RetryPolicy`（**不** re-export wire adapter，见 D8；也**不** re-export `storage/run_store.py`） |
| `events.py` | 345 | 事件联合：`RuntimeEvent` 基类 + 17 个变体 + `EVENT_TYPES` 注册表 + JSON 编解码 |
| `contract.py` | 169 | `RunRequest` 及请求内的全部类型 + `Message.tool_calls`（R03）+ `AgentRuntime` Protocol |
| `providers.py` | 246 | provider 接缝：能力位、`ProviderRequest`、5 种 `ProviderChunk`、tool-call 组装、`ProviderError`、`ModelProvider` Protocol |
| `registry.py` | 183 | 配置声明的模型表：`ModelDescriptor` / `ModelCost` / `ProviderRegistry`（无网络、无数据库、无凭据） |
| `fake.py` | 175 | 确定性 `FakeProvider`：脚本化 chunk 流 + 五种错误注入 + 能力诚实校验 |
| `loop.py` | 1015 | **R03 turn loop + R05 ask/park + R07 中断/重试/usage**：streaming → 事件、tool call 组装/审批/执行/回灌、finish/limit 映射、恰好一个终态；in-flight await 与取消事件赛跑，provider/tool 的有界重试，按 round 记账（纯：只注入 provider/executor/gate/park/clock/retry/sleep/rand/cost） |
| `retry.py` | 127 | **R07 重试算术**：`RetryPolicy`（attempt 预算、jittered exponential backoff）+ 可重试 provider 码集合；纯算术，sleep/rand 由 loop 注入（纯） |
| `approvals.py` | 694 | **R05 审批**：`never/auto/ask` + 有序规则（tool/category/path-glob/command-pattern）+ 内建网络/危险命令类、`InMemoryApprovalPark`（一次性决策通道）、冻结的 `ApprovalDecision` + `ApprovalStore` 接缝（纯） |
| `openai_chat.py` | 543 | **唯一 IO 文件**：OpenAI Chat Completions SSE 适配器 + 错误归一 + assistant `tool_calls` 历史回放（stdlib HTTP） |
| `stub.py` | 217 | `StubRuntime`：确定性事件脚本 + 协作式 abort（R01 的真实实现） |
| `tools/__init__.py` | 72 | **R04 子包入口**：re-export 注册表/描述符/审计接缝与错误词表（**不被** `runtime/__init__.py` import） |
| `tools/types.py` | 126 | 工具共享值类型：`ToolContext` / `ToolOutput` / `ToolError` / `AuditEntry` / `AuditSink` + 封闭错误码表 |
| `tools/schema.py` | 216 | 真正被执行的 JSON-Schema 子集：注册时拒绝不支持的 keyword，校验消息只报字段路径与期望类型 |
| `tools/workspace.py` | 143 | **worktree confinement**：`resolve_workspace_path`（拒绝绝对/`..`/NUL，`realpath` 后必须仍在根内）+ 有上限读 + 原子写 |
| `tools/process.py` | 144 | **唯一的进程外壳**：字面 argv、`shell=False`、Timer 超时、边读边卡字节、加固环境（无 `HOME`） |
| `tools/fs.py` | 92 | `fs.read` / `fs.write` / `fs.patch`（**精确替换**，非 unified diff）三个 handler |
| `tools/exec.py` | 112 | `exec.run` handler + 可执行文件 deny-list + 超时只能缩短描述符上限 |
| `tools/git.py` | 82 | 只读 `git.status` / `git.diff`（flag 钉死、`--` 分隔路径、stderr 丢弃） |
| `tools/registry.py` | 423 | **`ToolRegistry`**：描述符表、schema 校验、线程池执行、双向截断、每调用一条审计 |

## 符号表

### `events.py`（345 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `ToolState` | 28 | `running/ok/error/denied`：工具生命周期状态 | `tool.*` 变体、R04 |
| `FinishReason` | 29 | provider 无关的结束原因（适配器归一化到这里） | `turn.done`、R03、`providers.FinishChunk` |
| `Risk` | 30 | `low/medium/high`：审批展示用的风险档 | `ask`、工具描述、R05 |
| `RunDoneReason` | 31 | `stop/max_turns/max_tokens/wall_clock`：正常终止的四种原因 | `run.done`、R03 |
| `PROVIDER_ERROR_CODES` | 35 | doc 16 §4 的错误归一命名空间（**不是** 07 §1.3 的帧错误码） | `run.error` 的 `code`、`ProviderErrorCode` |
| `EventDecodeError` | 44 | 载荷解不出来的唯一错误类型 | `event_from_dict`、R06 的读路径 |
| `Usage` | 49 | 一轮的 token 账（`turn.done.usage` 与 `UsageChunk` 共用） | `TurnDoneEvent`、`UsageChunk`、R07 |
| `RuntimeEvent` | 59 | 基类：`run_id` + `thread_id` 两个字段（D2） | 所有变体 |
| `type` | 68 | 只读 property：返回 `EVENT_TYPE`（doc 16 §2 的判别字符串） | store / WS / UI 的 pattern match |
| `AskEvent` | 172 | R05：`call_id`/`question`/`tool`/`risk` + **`approval_id`**（默认 `""`，additive）；loop 发出后停车 | U 车道、R05 park |
| `AgentRuntimeEvent` | 253 | 联合别名（PEP 695 `type`），`isinstance` 可收窄 | `AgentRuntime.run` 的返回、测试 |
| `EVENT_TYPES` | 276 | **封闭注册表**：`type` → 类；新增变体必须同时改这里、规格和测试 | 编解码、`test_runtime_events` |
| `event_to_dict` | 297 | 事件 → JSON-native dict（`{"type": …, **fields}`） | R06 落库、WS 帧 |
| `event_from_dict` | 331 | dict → 事件；未知 `type` 拒绝、未知**字段**忽略（additive-only） | R06 回放、测试 |
| `RunStartedEvent` … `RunCancelledEvent` | 79–244 | 17 个变体，一个 `type` 字符串一个类；字段与 doc 16 §2 逐项对应（R05 给 `ask` 加了 additive `approval_id`） | 全部下游 |

### `contract.py`（169 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `RunOrigin` | 28 | `user/routine/review/resume`：这次运行为什么被发起 | `RunRequest.origin`、R08 |
| `MessageRole` | 29 | `system/user/assistant/tool`：provider-neutral 的角色 | `Message`、`ProviderRequest.messages` |
| `ApprovalMode` | 30 | `never/auto/ask`：审批模式 | `ApprovalPolicy`、R05 |
| `ApprovalEffect` | 31 | `always_allow/require_approval/deny`：单条规则的裁决 | `ApprovalRule`、R05、`LoopRuntime` 的 `ApprovalGate` 返回类型 |
| `ModelRef` | 35 | `provider` + `model_id`（doc 16 §1 的 `model` 对） | `RunRequest.model`、R02 注册表 |
| `ToolCallRef` | 43 | **R03 新增**：assistant 消息里的一个 tool call（`id` / `name` / `arguments` **原文**） | `Message.tool_calls`、`assemble_tool_calls` 的回灌 |
| `Message` | 57 | 一条历史消息（`tool_call_id` / `name` / **`tool_calls`**：R03 additive 字段，默认 `()`） | `RunRequest.messages`、R02 适配器、R03 历史回灌 |
| `ToolDescriptor` | 74 | 工具描述九字段（doc 16 §5）；**执行**是 R04 | `RunRequest.tools`、R02 工具 schema、`loop.ToolCall.tool` |
| `Limits` | 89 | 硬停：轮数/token/墙钟/工具输出字节 + `max_subagent_depth`（U33） | `RunRequest.limits`、R03 loop、R08 |
| `ApprovalRule` | 103 | 一条审批规则（tool/category/path glob/命令模式 + effect）；匹配是 R05 | `ApprovalPolicy.rules` |
| `ApprovalPolicy` | 114 | 模式 + 有序规则元组 | `RunRequest.approval_policy`、`loop.ApprovalGate.check(...)` |
| `WorkspaceRef` | 122 | worktree 路径 + 分支（运行被限制在这里，doc 16 §8） | `RunRequest.workspace`、R04 |
| `McpSessionRef` | 130 | 回环 MCP 会话端点（doc 17 §5）；`None` 表示这次运行没有 MCP | `RunRequest.mcp_session` |
| `RunRequest` | 137 | 一次运行的全部输入（doc 16 §1 的字段表） | `AgentRuntime.run`、R03 loop、R08 |
| `AgentRuntime` | 157 | Protocol：`run()` 返回 async iterator + `abort()`（D1） | `StubRuntime`、`LoopRuntime`、R03–R09 |
| `AgentRuntime.run` | 166 | **同步**方法返回 `AsyncIterator[AgentRuntimeEvent]`（doc 16 §1 的字面签名） | 调用方、stub、loop |
| `AgentRuntime.abort` | 170 | `async` 方法；协作式取消（D8） | 调用方、stub、loop |

### `providers.py`（246 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `ProviderErrorCode` | 485 | doc 16 §4 的五种归一错误码（`Literal`；与 `PROVIDER_ERROR_CODES` 逐项相等） | `ProviderError`、R03 的错误映射 |
| `ProviderCapabilities` | 45 | 六个能力位，frozen（R01 冻结，R02 由注册表/适配器如实转述） | 注册表、适配器、R03 的工具注入判定 |
| `ProviderRequest` | 61 | 一次 provider 调用的全部输入（model / system prompt / messages / tools） | `ModelProvider.stream`、R03 |
| `TextChunk` | 76 | 一个 assistant 文本增量（`delta`） | R03 转 `text.delta` |
| `ThinkingChunk` | 83 | 一个 reasoning 增量（`delta`，provider-gated） | R03 转 `thinking.delta` |
| `ToolCallChunk` | 429 | 一个 tool-call 片段（`index` / 可选 `id`/`name` / `arguments_delta`） | `assemble_tool_calls`、R04 |
| `UsageChunk` | 105 | provider 报的 token 账（可以出现在 finish 之后，D3） | R03 的 `usage`/`turn.done` |
| `FinishChunk` | 112 | 流结束标记，归一到 R01 的 `FinishReason`（D3） | R03 的 round 边界 |
| `ProviderChunk` | 118 | 5 种归一 chunk 的封闭联合（D2） | 所有适配器/消费者 |
| `AssembledToolCall` | 122 | 由片段拼出来的完整工具调用（`index`/`id`/`name`/`arguments`） | R04 的 `tool.started` |
| `ProviderError` | 474 | **唯一** provider 失败异常：`code` + 安全 `message` + 可选 `status_code` | 适配器抛、R03 映射、测试 |
| `normalise_finish_reason` | 163 | wire finish reason → `FinishReason`；未知值回 `error`，绝不伪造 `stop` | 适配器、测试 |
| `assemble_tool_calls` | 182 | 按 `index` 拼装片段：参数拼接、id/name 首次非空胜出、按 index 排序（D4） | R03/R04、测试 |
| `ModelProvider` | 231 | Protocol：`capabilities`（只读属性）+ `stream(request) -> AsyncIterator[ProviderChunk]`（D1） | fake、wire adapter、R03 |

### `registry.py`（183 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `ModelCost` | 31 | 每百万 token 的输入/输出/缓存命中价格（R07 记账用） | `ModelDescriptor.cost` |
| `ModelDescriptor` | 40 | 一个配置声明的 provider/model 配对（context、能力位、cost） | 注册表、组合根 |
| `ModelDescriptor.capabilities` | 139 | 把描述符翻译成 `ProviderCapabilities`（能力诚实 D6 的唯一出处） | 注册表、适配器配置 |
| `ModelDescriptor.from_mapping` | 71 | 从一行配置构造描述符（校验类型；未知键忽略 → 凭据不会进注册表） | `ProviderRegistry.from_mappings` |
| `UnknownModelError` | 94 | 未配置的配对：`LookupError`，带 provider/model 属性 | `ProviderRegistry.resolve` |
| `ProviderRegistry` | 103 | 配置声明的模型表；构造不碰网络/数据库（D9） | 组合根、R03 |
| `ProviderRegistry.from_mappings` | 118 | 从配置行列表构造 | 配置装载器 |
| `ProviderRegistry.descriptors` | 123 | 全部描述符（配置顺序） | 诊断、测试 |
| `ProviderRegistry.resolve` | 127 | `ModelRef` → 描述符；未配置抛 `UnknownModelError` | R03 |
| `ProviderRegistry.capabilities` | 139 | `ModelRef` → `ProviderCapabilities` | R03、能力展示 |

### `fake.py`（175 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `FAKE_PROVIDER` | 39 | provider id：`"fake"` | 测试、R09 |
| `FAKE_ERROR_MESSAGE` | 40 | 脚本化错误的固定安全文案 | 测试断言 |
| `DEFAULT_CAPABILITIES` | 41 | 全开能力（tools/parallel/reasoning，context 128k） | 默认 `FakeProvider` |
| `FakeStep` | 51 | 脚本一步：chunk 或要抛的 `ProviderError` | `FakeProvider.script` |
| `FakeProvider` | 55 | 确定性 provider：脚本是数据，无时钟/随机/IO（D7） | R03/R09 的一致性测试 |
| `FakeProvider.__post_init__` | 142 | 能力诚实校验：脚本不得与声明的能力位矛盾（D6） | 构造时 |
| `FakeProvider.stream` | 174 | 依次 yield 脚本 chunk；遇到 `ProviderError` 就地抛出 | `ModelProvider` 消费者 |
| `canonical_script` | 76 | text + thinking + usage + finish（doc 16 §10 的 R02 验收流） | 测试、R09 |
| `empty_stream_script` | 87 | 只有 finish 的空补全（仍是良构流，D3） | 测试 |
| `error_script` | 92 | 首块前失败，指定归一错误码 | 错误注入测试、R09 |
| `partial_then_error_script` | 97 | 先出一个 text 增量再失败（中途失败路径） | 测试 |
| `tool_call_script` | 102 | 一个 tool call，`arguments` 被切成多段 delta | 测试、R09 |
| `parallel_tool_call_script` | 120 | 多个 tool call 的片段按 index 交错 | 测试、R09 |

### `openai_chat.py`（543 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `OPENAI_CHAT_PATH` | 53 | `"/chat/completions"`：这个适配器唯一允许的端点 | `endpoint_for`、测试 |
| `DEFAULT_TIMEOUT_SECONDS` | 54 | 默认 HTTP 超时 30s | `OpenAIChatConfig` |
| `USER_AGENT` | 55 | 请求 UA（不含密钥） | `_open` |
| `_SAFE_TOKEN` | 59 | 允许进入错误消息的 provider token 白名单正则（D5） | `_safe_token` |
| `_WIRE_TOOL_NAME` | 65 | provider 对 `function.name` 的命名规则（`^[a-zA-Z0-9_-]{1,64}$`）；我们内部名带点，**不能**原样上线 | `tool_name_map` |
| `wire_tool_name` | 68 | 内部工具名 → 线上名（`.` → `_`）；U14 | `_wire_tools`、`_wire_tool_calls`、`tool_name_map` |
| `tool_name_map` | 77 | 一次请求的 `线上名 → 内部名` 表；校验合法性与单射，不合法**发请求前**就报错 | `_stream`、`_read_chunks` |
| `_STATUS_MESSAGES` | 102 | 每种归一码的静态安全文案（从不用响应体拼消息） | `_http_error`、`_error_from_object` |
| `_ERROR_HINTS` | 111 | provider 错误 token → 归一码的映射表 | `_error_code_from_detail` |
| `OpenAIChatConfig` | 129 | base_url + api_key（`repr=False`）+ model id + 能力位 + 超时（D9） | 组合根、测试 |
| `OpenAIChatConfig.__post_init__` | 142 | 构造期校验 URL/scheme/key/model/timeout，不碰网络 | 构造时 |
| `endpoint_for` | 153 | base_url → `/chat/completions`（去重尾斜杠） | `OpenAIChatProvider.__init__`、测试 |
| `OpenAIChatProvider` | 158 | Chat Completions 的 `ModelProvider` 实现（`provider="openai_chat"`） | R03 loop、组合根 |
| `OpenAIChatProvider.stream` | 174 | **同步**校验 model 绑定后返回 async iterator（D1/D6） | R03 loop |
| `OpenAIChatProvider._stream` | 185 | POST + 状态/传输错误归一 + SSE 读取；`finally` 关响应 | 自身 |
| `OpenAIChatProvider._open` | 210 | blocking `urlopen`（在 worker 线程里跑），带 Bearer 头与超时 | `_stream` |
| `OpenAIChatProvider._read_chunks` | 222 | SSE 行循环：D3 的 finish/usage 不变量、无 finish/空 body 报错 | `_stream` |
| `_wire_body` | 281 | 归一请求 → Chat Completions body（`stream: true`，有工具才带 tools） | `_stream`、测试 |
| `_wire_messages` | 299 | system prompt 置顶 + provider-neutral 消息映射（含 `tool_call_id`/`name`/`tool_calls`） | `_wire_body` |
| `_wire_tools` | 316 | `ToolDescriptor` → OpenAI function schema | `_wire_body` |
| `_wire_tool_calls` | 335 | **R03**：assistant 历史里的 `ToolCallRef` → wire `tool_calls`（arguments 原文回放） | `_wire_messages` |
| `_parse_sse_line` | 352 | 一行 SSE → payload / `[DONE]` / 忽略；坏 JSON 抛 `provider_invalid` | `_read_chunks` |
| `_chunks_from_payload` | 371 | 一个 SSE payload → 归一 chunk（choices/delta/usage/流内 error） | `_read_chunks` |
| `_chunks_from_delta` | 405 | delta → text / thinking / tool-call 片段 | `_chunks_from_payload` |
| `_tool_call_chunk` | 429 | wire tool_calls 条目 → `ToolCallChunk` | `_chunks_from_delta` |
| `_usage_from_payload` | 454 | wire usage → R01 `Usage`（含 `cached_tokens`） | `_chunks_from_payload` |
| `_http_error` | 474 | HTTP status + body → 安全的归一 `ProviderError`（D5） | `_stream`、测试 |
| `_normalise_status` | 485 | 状态码 + provider token → 归一码（D5 表） | `_http_error` |
| `_error_from_object` | 503 | 流内 `{"error": …}` → 归一错误 | `_chunks_from_payload` |
| `_error_code_from_detail` | 513 | 安全 token → 归一码（context/rate/auth/network 提示） | 状态/流内错误映射 |
| `_error_detail` | 522 | 只从 `error.code` / `error.type` 提取**整个**安全 token（绝不取 `error.message`） | 错误映射 |
| `_safe_token` | 538 | 白名单校验：只放行 `[a-z0-9_.-]{1,64}` | `_error_detail` |
| `_json_object_or_none` | 545 | 错误响应体 → JSON object（失败则 `None`，不影响状态映射） | `_http_error` |
| `_read_http_error` | 555 | 读 `HTTPError` 的 body 用于状态/细节映射；读失败退化为空 | `_stream` |
| `_Done` / `_SSE_DONE` | 274 | `[DONE]` 哨兵（identity 比较） | `_parse_sse_line` |
| `_as_object` / `_as_list` / `_text_or_none` / `_arguments_delta` / `_int_field` | 502–530 | 容错解析器：形状不对一律 `provider_invalid`（不猜） | `_chunks_from_payload` 等 |

### `loop.py`（1015 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `TRUNCATION_MARKER` | 123 | 工具输出超 `max_tool_output_bytes` 时追加的标记（不静默丢数据） | `_truncate`、R04 registry、测试断言 |
| `INVALID_ARGUMENTS_MESSAGE` | 125 | 参数不是 JSON object 时回灌给模型的静态文案 | `_turn_loop` |
| `NO_EXECUTOR_MESSAGE` | 126 | 没注入 executor 时回灌的静态文案（**绝不执行**） | `_execute` |
| `DENIED_MESSAGE` | 127 | 审批拒绝时回灌的静态文案（**绝不执行**） | `_turn_loop` |
| `FAILED_MESSAGE` | 128 | executor 抛异常（重试耗尽后）回灌的静态文案 | `_execute` |
| `PROVIDER_TIMEOUT_MESSAGE` | 135 | **R07**：seam 抛裸 `TimeoutError` 时归一成 `provider_network` 的安全文案 | `_normalise_provider_failure`、测试 |
| `_TERMINAL_FINISH` | 138 | `error` / `cancelled` 两种 finish 直接终止 | `_turn_loop` |
| `ToolOutcome` | 140 | `ok` / `error`：工具终态（`denied` 只由 loop 产生） | `ToolResult`、R04 |
| `ToolCall` | 144 | 一个组装好、待审批/执行的调用（`call_id`/`name`/`arguments` 原文/`input` 解析对象/`tool` 描述符） | `ToolExecutor.execute`、`ApprovalGate.check`、R05 |
| `ToolResult` | 161 | executor 的返回值：回灌 `content` + `state(ok/error)` + `result` 结构化载荷 | `_turn_loop`、R04 |
| `ToolExecutor` | 175 | **执行接缝**（Protocol）：`async execute(call) -> ToolResult`；真实注册表是 R04 | 组合根注入 |
| `ApprovalGate` | 189 | **审批接缝**（Protocol）：`async check(call, policy) -> ApprovalEffect`；真实判定是 R05 的 `RuleApprovalGate` | 组合根注入 |
| `_AbortedError` | 203 | **R07**：内部取消信号（in-flight await 被取消）；只在 `_turn_loop` 映射成终态，绝不外泄 | `_stream_round`、`_execute`、`_turn_loop` |
| `_Cancellation` | 213 | **R07**：一次运行的取消令牌 = flag（R03 的边界检查读它）+ `asyncio.Event`（in-flight await 赛跑它） | `LoopRuntime._runs`、`_race_cancellation` |
| `_UsageTotals` | 230 | **R07**：run 的已提交账（只来自完成的 round）：prompt/completion/cached + 累计 cost | `_turn_loop`、`_usage_event` |
| `_TurnAccumulator` | 253 | 一轮流式 chunk 的可变累加器（text / chunks / usage / finish_reason / finished / **relayed**） | `_stream_turn`、`_stream_round` |
| `_RoundOutcome` | 267 | **R07**：`_stream_round` 把完成的 round 放这里（async generator 不能 return 值） | `_turn_loop`、`_stream_round` |
| `LoopRuntime` | 274 | **真实 turn loop**：构造注入 provider/executor/gate/park/clock + R07 的 retry/sleep/rand/cost | 组合根、测试 |
| `LoopRuntime.__init__` | 290 | 只接受注入的依赖；`cost` 是调用方解析好的 `ModelCost`（loop 不查价格） | 组合根、测试 |
| `LoopRuntime.run` | 317 | **同步**登记取消 token（防「`run()` 后、首事件前 abort」丢失）并返回迭代器 | 调用方、R08 |
| `LoopRuntime.abort` | 325 | 置位 flag + 唤醒 in-flight await（R07）；同时 `park.cancel_run` 唤醒 parked ask；未知/已结束 run 是 no-op | 调用方、R07、R05 |
| `LoopRuntime._drive` | 340 | 转发 `_turn_loop` 的事件；`finally` 里 `park.close_run` + 注销 run 登记 | `run` |
| `LoopRuntime._turn_loop` | 353 | **算法本体**：limit 检查 → 一轮 streaming（含重试）→ 终态判定/tool 轮；R05 的 ask/park 分支；**唯一** yield 终态的地方 | `_drive` |
| `LoopRuntime._stream_round` | 595 | **R07**：一轮的 streaming + 重试循环（安全边界判定、退避、终态映射） | `_turn_loop` |
| `LoopRuntime._stream_turn` | 650 | 调 `provider.stream()`，按 wire 顺序转发 delta；finish 之后的内容/重复 finish/无 finish 一律抛 `ProviderError`；每个 chunk 走取消赛跑 | `_stream_round` |
| `LoopRuntime._next_chunk` | 709 | **R07**：一个 provider chunk 的取消赛跑；`None` = 流结束 | `_stream_turn` |
| `LoopRuntime._race_cancellation` | 718 | **R07**：把一个 in-flight await 与取消事件赛跑；取消时 cancel + await work（让 provider 生成器的 finally 跑） | `_next_chunk`、`_execute`、`_sleep_cancellable` |
| `LoopRuntime._sleep_cancellable` | 751 | **R07**：可被 abort 打断的退避 sleep（注入的 sleep seam） | `_stream_round`、`_execute` |
| `LoopRuntime._should_retry_provider` | 755 | **R07**：重试安全边界——本次运行没执行过工具、本次尝试没 relay 内容、预算还在 | `_stream_round` |
| `LoopRuntime._should_retry_tool` | 769 | **R07**：工具重试只对 `idempotent` 描述符开放 | `_execute` |
| `LoopRuntime._interrupted` | 776 | **R07**：中断终态的唯一出口——先补累计 usage 快照，再 `run.cancelled(reason)` | `_turn_loop`、`_stream_round` |
| `LoopRuntime._usage_snapshot` | 790 | **R07**：error/cancel 前的累计 usage（有账才发），避免终态丢账 | `_interrupted`、错误分支 |
| `LoopRuntime._round_usage` | 796 | **R07**：一轮的 usage + 该轮 cost estimate（`turn.done.usage`） | `_turn_loop` |
| `LoopRuntime._cost_estimate` | 805 | **R07**：由注入的 `ModelCost` 算 USD（cached 价缺省回退 input 价） | `_round_usage` |
| `LoopRuntime._approval` | 824 | 问 gate；**gate 缺失或抛异常一律 deny**（fail closed） | `_turn_loop` |
| `LoopRuntime._execute` | 833 | 执行一条已批准调用：in-flight 可取消 + 有界、opt-in 的工具重试；工具失败始终是结果不是崩溃 | `_turn_loop` |
| `_usage_event` | 895 | **R07**：累计 `usage` 事件工厂（供 round 边界与终态快照共用） | `_turn_loop`、`_usage_snapshot` |
| `_normalise_provider_failure` | 907 | **R07**：`ProviderError` 原样、裸 `TimeoutError` → `provider_network` | `_stream_round` |
| `_close_awaitable` | 918 | **R07**：提前 abort 时关闭还没 await 的 coroutine，避免告警 | `_race_cancellation` |
| `_default_sleep` | 924 | **R07**：生产用的 `asyncio.sleep` 包装；测试注入 recorder | `LoopRuntime.__init__` |
| `_approval_request` | 929 | R05：为一条待审批调用构造 `ApprovalRequest`（risk 取描述符；subject 来自 `ApprovalDescriber`，失败即 None） | `_turn_loop` 的 ask 分支 |
| `_confirmed` | 959 | R05：决策后重解析路径（TOCTOU）；无 `ApprovalDescriber` 的 gate 跳过，抛异常即 deny | `_turn_loop` 的 allow 分支 |
| `_reject_after_finish` | 973 | finish 之后又来的 text/thinking/tool-call 片段 → `provider_invalid` | `_stream_turn` |
| `_tool_done` | 979 | 构造一条 `tool.done`（ok/error/denied）的工厂 | `_turn_loop` |
| `_prepare_call` | 1004 | 组装好的调用 → `ToolCall`；空参数串 = `{}`，非 JSON object = `None` | `_turn_loop` |
| `_truncate` | 1031 | 回灌内容按 UTF-8 字节截到 `max_tool_output_bytes` + 标记 | `_turn_loop` |
| `_done` | 1040 | 普通终态事件工厂（`stop/max_turns/max_tokens/wall_clock`） | `_turn_loop` |
| `_error` | 1045 | 失败终态事件工厂（归一 `provider_*` 码 + 安全文案） | `_turn_loop`、`_stream_round` |
| `_cancelled` | 1055 | 取消终态事件工厂（`aborted` / `provider` / R05 的 `approval_timeout`） | `_interrupted` |

### `retry.py`（127 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `PROVIDER_MAX_ATTEMPTS` | 38 | 最多 3 次 provider 尝试（首次 + 最多 2 次重试；与 G04 的 `MAX_ATTEMPTS=3` 同口径） | `RetryPolicy` |
| `TOOL_MAX_ATTEMPTS` | 41 | 工具最多尝试 2 次，且只对 `idempotent` 描述符 | `RetryPolicy` |
| `BASE_DELAY_SECONDS` | 44 | 指数退避起点 0.5s | `RetryPolicy` |
| `MAX_DELAY_SECONDS` | 47 | 单次退避上限 8s（wall-clock 不被重试无限拖住） | `RetryPolicy` |
| `JITTER_FRACTION` | 50 | 正 jitter 比例 0.25（只会推迟、不会提前） | `RetryPolicy` |
| `RETRYABLE_PROVIDER_CODES` | 55 | doc 16 §3 的可重试集合：`provider_rate_limit` / `provider_network` | `RetryPolicy`、测试 |
| `RetryPolicy` | 61 | **冻结的重试策略**：预算 + 退避；构造期拒绝不可实现的策略 | `LoopRuntime(retry=…)`、测试 |
| `RetryPolicy.__post_init__` | 142 | 构造期校验（attempt ≥ 1、delay > 0、max ≥ base、jitter ∈ [0,1]） | 构造时 |
| `RetryPolicy.should_retry_provider` | 86 | 码在可重试集合内且预算未耗尽 | `LoopRuntime._should_retry_provider` |
| `RetryPolicy.should_retry_tool` | 96 | 工具预算未耗尽（调用方还要查 `idempotent`） | `LoopRuntime._should_retry_tool` |
| `RetryPolicy.delay` | 106 | `min(max, base·2^(n-1))` + 正 jitter 再封顶 | `_stream_round`、`_execute` |

### `approvals.py`（694 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `ApprovalDecisionKind` | 54 | `allow/deny`：决策档（不是 07 帧错误码） | `ApprovalDecision` |
| `ApprovalScope` | 55 | `once/run`：一次 / 「本次运行内总是允许这个工具」 | `ApprovalDecision.scope`、loop 的 run_allows |
| `READ_ONLY_RISK` | 63 | `low`：只读工具的代理判断（R04 D3 的只读三件套是 low） | `_network_or_mode_default` |
| `APPROVAL_ID_SEPARATOR` | 67 | `f"{run_id}/{call_id}"` 的分隔符：确定性 approval id | `approval_id_for`、测试 |
| `DANGEROUS_EXECUTABLES` | 73 | 危险命令**硬底线**（镜像 R04 的 deny-list，测试断言两者相等） | `is_dangerous_command`、R04 对照 |
| `NETWORK_CLIENT_PATTERN` | 100 | 网络客户端类（curl/wget/nc/ssh/scp/…） | `is_network_command` |
| `GIT_NETWORK_PATTERN` | 105 | git 网络动词类（push/fetch/pull/clone/…） | `is_network_command` |
| `PACKAGE_INSTALL_PATTERN` | 109 | 包管理器联网安装类（pip/uv/npm/…） | `is_network_command` |
| `NETWORK_COMMAND_PATTERNS` | 113 | 三个网络类的编译表 | `is_network_command`、测试 |
| `PATH_ARGUMENT_BY_CATEGORY` | 121 | 每类描述符哪个参数是路径（fs→`path` / exec→`cwd` / git→`path`） | `_path_argument` |
| `ApprovalError` | 131 | 审批通道错误基类（不是 07 帧错误码） | 三个子类 |
| `UnknownApprovalError` | 135 | 未知/已决策/已消费/过期的 ask | park、loop 测试 |
| `ApprovalTimeoutError` | 139 | parking 超时（loop 变成 `run.cancelled("approval_timeout")`） | park、loop |
| `ApprovalAbortedError` | 143 | parked 期间 abort（loop 变成 `run.cancelled("aborted")`） | park、loop |
| `ApprovalRequest` | 148 | 一条 parked ask（id/run/call/tool/risk/question/mode/subject） | loop 的 ask 分支、park |
| `ApprovalDecision` | 168 | **冻结**决策：D01 `approvals` 行 + `scope`；`to_row()` 给出列名 | R06/R08 落库、测试 |
| `ApprovalDecision.to_row` | 190 | 决策 → `approvals` 列映射（doc 18 §3.1） | R06/R08 |
| `ApprovalStore` | 205 | **决策落库接缝**（async `record`）；抛异常 = 不批准（fail closed） | 组合根注入、测试 |
| `ApprovalPark` | 218 | **parking 接缝**（Protocol）：request/wait/cancel_run/close_run | `LoopRuntime(park=…)` |
| `ToolCallView` | 244 | 本次不 import `loop.py` 的结构视图（只读 property，冻结 dataclass 可满足） | `RuleApprovalGate` 参数类型 |
| `PathResolver` | 266 | `(raw) -> 相对路径 | None`；组合根绑到 R04 的 `resolve_workspace_path` | `RuleApprovalGate(resolver=…)` |
| `ApprovalDescriber` | 277 | R05 可选伴生接缝：`approval_subject` + `confirm`（决策后重校验/TOCTOU） | loop 的 ask/allow 分支 |
| `approval_id_for` | 293 | 确定性 approval id | loop、park、测试 |
| `approval_question` | 298 | 静态问题（只有工具名 + risk，绝不回显参数/路径） | loop 的 ask 事件 |
| `command_signature` | 303 | exec 调用的字面 argv 签名（`" ".join(argv)`） | 网络类、`command_pattern` |
| `executable_name` | 316 | `argv[0]` 的 basename（危险命令底线用） | `is_dangerous_command` |
| `is_dangerous_command` | 327 | 危险命令硬底线判定 | `RuleApprovalGate.evaluate` |
| `is_network_command` | 333 | 网络类判定（三个 pattern 的并） | `RuleApprovalGate.evaluate` |
| `RuleApprovalGate` | 341 | **真实 ApprovalGate**：R05 D2 的判定算法（无状态；policy 随请求传） | `LoopRuntime(gate=…)`、测试 |
| `RuleApprovalGate.__init__` | 350 | 唯一构造状态：注入的 `PathResolver` | 组合根 |
| `RuleApprovalGate.check` | 353 | R03 接缝的 async 包装（`evaluate` 的薄壳） | `LoopRuntime._approval` |
| `RuleApprovalGate.evaluate` | 357 | 纯判定算法：硬底线 → 有序规则 → 网络类 → 模式默认 → fail-closed 归一 | `check`、单测 |
| `RuleApprovalGate.approval_subject` | 391 | 解析调用携带的路径（填 `ApprovalRequest.subject`） | loop 的 `_approval_request` |
| `RuleApprovalGate.confirm` | 398 | 决策后重解析并比较（路径变了 → False = 不执行） | loop 的 `_confirmed` |
| `RuleApprovalGate._subject_and_state` | 404 | 路径解析；解析失败/无 resolver 且有路径规则 → 交给调用方 deny | `evaluate` |
| `RuleApprovalGate._rule_matches` | 417 | 一条规则的四个 selector AND；非法正则 → `_INVALID` | `evaluate` |
| `_Pending` | 449 | 一条 parked ask：request + future + decision（一次性） | `InMemoryApprovalPark` |
| `InMemoryApprovalPark` | 457 | **一次性 parking 通道**：request → ask → decide → wait；重复/未知=显式错误 | 组合根、测试 |
| `InMemoryApprovalPark.__init__` | 468 | 注入 timeout / clock / store（决策落库） | 组合根 |
| `InMemoryApprovalPark.pending_ids` | 484 | 当前 parked 的 id（测试/诊断） | 测试 |
| `InMemoryApprovalPark.request` | 488 | 登记一条 pending ask（emit `ask` 之前） | loop 的 ask 分支 |
| `InMemoryApprovalPark.wait` | 495 | 等决策并消费 ask；超时 → `ApprovalTimeoutError` | loop 的 ask 分支 |
| `InMemoryApprovalPark.decide` | 513 | 按 (run_id, call_id) 回答；`allow/scope/decided_by/rule_id` | 调用方 / U 车道 |
| `InMemoryApprovalPark.decide_by_id` | 532 | 按 approval_id 回答；未知/已决策/已消费 → `UnknownApprovalError` | `decide`、测试 |
| `InMemoryApprovalPark.cancel_run` | 573 | abort：所有 pending ask → `ApprovalAbortedError` | `LoopRuntime.abort` |
| `InMemoryApprovalPark.close_run` | 582 | run 结束：丢掉 pending ask（迟到决策变显式错误） | `LoopRuntime._drive` |
| `ApprovalRuleLike` | 598 | `ApprovalRule` 的别名（规则只用到四个 selector + effect） | `_rule_matches` |
| `_consume_exception` | 601 | 取走 future 异常，避免废弃 ask 在 GC 时告警 | park 的异常路径 |
| `_arguments_of` | 607 | 调用的参数 mapping（防御：坏形状 → `{}`） | `evaluate` |
| `_path_argument` | 613 | 按 category 取路径参数 | `evaluate`、`approval_subject` |
| `_explicit_command_allow` | 624 | 显式命令级 allow（带 `command_pattern`）才能放行网络类 | `evaluate` |
| `_network_or_mode_default` | 633 | 网络类兜底 + 模式默认 | `evaluate` |
| `_normalise` | 656 | fail-closed 模式归一（never→deny、auto 的 ask→deny） | `evaluate` |

### `stub.py`（217 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `StubTerminal` | 49 | `done` / `error`：stub 的两种正常终止路径（`cancelled` 只由 abort 产生） | `StubRuntime` 构造 |
| `STUB_ERROR_CODE` | 53 | `provider_invalid`：`run.error` 用的归一码（测试断言它属于 `PROVIDER_ERROR_CODES`） | 测试、R02 的参照 |
| `_cancelled` | 63 | 把「被 abort」翻译成 `RunCancelledEvent(reason="aborted")` 的位置 | `_stream` |
| `StubRuntime` | 71 | 契约的真实实现：确定性脚本 + 协作式取消 | 测试、R02–R09 |
| `StubRuntime.__init__` | 74 | 只接受 `terminal=`；无 IO、无依赖注入 | 测试 |
| `StubRuntime.run` | 80 | **同步**创建迭代器，并**立刻**登记取消 token（这样 `run()` 之后、首个事件之前 abort 也不丢） | 契约测试、调用方 |
| `StubRuntime.abort` | 88 | 置位 token；未知/已结束的 run id 是 no-op（D8） | 契约测试、调用方 |
| `StubRuntime._stream` | 94 | async generator：脚本 → 每个事件边界检查 token → 终态事件；`finally` 里注销 token | `run` |
| `StubRuntime._terminal_event` | 110 | `done` → `run.done(reason="stop")`；`error` → `run.error(code=STUB_ERROR_CODE)` | `_stream` |
| `StubRuntime._script` | 124 | 规范脚本：**全部值由请求推导**（含 `child_run_id = f"{run_id}.1"`），cap<1 时不出 subagent 对 | `_stream`、确定性测试 |
| `STUB_*`（其余常量） | 54–60 | 确定性脚本里的工具名/调用 id/子 Bot 名/文本——测试对着命名事实断言，而不是重敲字面量 | `StubRuntime._script`、测试 |

### `tools/types.py`（126 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `TOOL_ERROR_CODES` | 24 | 封闭错误词表（15 个 token，**不是** 07 §1.3 帧错误码） | `ToolRegistry` 的错误结果、测试断言 |
| `ToolError` | 45 | handler 的失败类型：`code` + 安全文案 + 可选 `detail`/`extra`；registry 翻成 error 结果 | 全部 handler、`registry.execute` |
| `ToolContext` | 70 | 一次调用的上下文：已解析的根、**有效**输出上限、描述符超时 | handler、`registry.execute` |
| `ToolOutput` | 84 | handler 的成功返回（`content` / `result` / `state`） | 全部 handler |
| `AuditEntry` | 93 | 一条审计记录（kind/tool/call_id/args_hash/state/result_bytes/truncated/duration_ms） | `AuditSink`、R06/R08 |
| `AuditSink` | 106 | 注入的审计接缝（async `record`）；DB 落在 R06/R08 | 组合根、测试的 `RecordingSink` |

### `tools/schema.py`（216 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `SUPPORTED_KEYWORDS` | 24 | 唯一支持的 schema 词表（`type`/`properties`/`required`/`additionalProperties`/`enum`/`minLength`/`maxLength`/`minimum`/`maximum`/`items`） | `check_schema`、规格 R04 D4 |
| `ToolSchemaError` | 43 | 描述符 schema 越界（注册期错误，不是工具调用错误） | `ToolRegistry.__init__` |
| `check_schema` | 47 | 注册时拒绝不支持的 keyword / 非 object 根 / `required` 不在 `properties` | `ToolRegistry.__init__` |
| `validate_arguments` | 52 | 按子集校验一次调用的入参；只报字段路径与期望类型，永不回显值 | `registry.execute` |

### `tools/workspace.py`（143 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `resolve_workspace_path` | 32 | 先语法拒绝（绝对/`..`/NUL/非字符串），再 `realpath`，最后必须仍在解析后的根内；返回（绝对路径, 相对路径） | 全部文件/exec/git handler |
| `read_text_capped` | 58 | 按字节上限读文本：NUL 或坏 UTF-8 → `binary_file`；多字节被截断时只丢掉不完整字符 | `fs.read`/`fs.patch` |
| `is_binary_file` | 86 | 前 8192 字节有 NUL 即视为二进制 | `fs.write` 拒绝覆盖二进制 |
| `write_text_atomic` | 92 | 同目录临时文件 + `Path.replace`，失败不留半文件 | `fs.write`/`fs.patch` |
| `approval_path_resolver` | 115 | **R05**：把 R04 的 confinement 绑成 `approvals.py` 的纯 `PathResolver`（组合根的接线点） | 组合根、R05 测试 |

### `tools/process.py`（144 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `ENV_ALLOWLIST` | 31 | 子进程只继承这些变量（PATH/locale/TZ/git identity）+ 强制的 `GIT_*` 加固 | `clean_environment` |
| `clean_environment` | 62 | 构造子进程环境：**无 `HOME`**、无 app secret、`GIT_CEILING_DIRECTORIES` 钉在根之上 | `run_process` |
| `run_process` | 71 | 唯一进程外壳：字面 argv、`shell=False`、Timer 超时杀进程、边读边卡字节、返回 `ProcessOutput` | `exec.run`、`git.status`/`git.diff` |

### `tools/fs.py`（92 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `read` | 24 | `fs.read`：文本 + 上限截断（截断由 registry 打标记） | `NATIVE_TOOLS` |
| `write` | 42 | `fs.write`：原子写、父目录、拒绝覆盖二进制、按上限拒收内容 | `NATIVE_TOOLS` |
| `patch` | 60 | `fs.patch`：`old` 必须**恰好出现一次**；0 次 = `patch_mismatch`，多次 = `patch_ambiguous` | `NATIVE_TOOLS` |

### `tools/exec.py`（112 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `DENIED_EXECUTABLES` | 24 | 按 basename 拒绝的提权/主机级命令（backstop，真正的边界是 R05） | `run` |
| `run` | 51 | `exec.run`：argv 校验、cwd confinement、超时取描述符上限、非零退出仍是结果 | `NATIVE_TOOLS` |

### `tools/git.py`（82 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `GIT_STATUS_ARGV` | 22 | 只读 status 的字面 argv（`--porcelain=v1 --branch`） | `status` |
| `GIT_DIFF_ARGV` | 25 | `-c core.quotePath=false diff`（config 必须在子命令前） | `diff` |
| `GIT_DIFF_FLAGS` | 27 | 钉死颜色/外置 diff/textconv/rename/context 的 flag 组 | `diff` |
| `status` | 474 | `git.status` handler | `NATIVE_TOOLS` |
| `diff` | 48 | `git.diff` handler（`--cached`、`-- <path>`） | `NATIVE_TOOLS` |

### `tools/registry.py`（423 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `DEFAULT_MAX_OUTPUT_BYTES` | 45 | 未从 `RunRequest.limits` 绑定时（例如纯单测）的默认上限 | `ToolRegistry.__init__` |
| `NATIVE_TOOL_NAMES` | 46 | 六个工具名的封闭集合（与 `NATIVE_TOOLS` 交叉断言） | `ToolRegistry.__init__`、测试 |
| `FS_READ_SCHEMA` … `GIT_DIFF_SCHEMA` | 54–96 | 六份描述符 schema（只用 `schema.py` 支持的子集，全部 `additionalProperties: false`） | `NATIVE_TOOLS` |
| `type ToolHandler` | 106 | handler 签名：`(arguments, context) -> ToolOutput`（同步，由 registry 丢线程池） | `_NativeTool` |
| `NATIVE_TOOLS` | 142 | **描述符表**（name/category/risk/idempotent/timeout/max_output_bytes/source=native） | `descriptors()`、规格 R04 D3 |
| `ToolRegistry` | 224 | R03 `ToolExecutor` 的真实实现：绑定 worktree、校验、执行、截断、审计、永不抛异常 | 组合根注入 `LoopRuntime(executor=…)` |
| `ToolRegistry.from_request` | 254 | 从 `RunRequest` 绑定根与 `limits.max_tool_output_bytes`（R05/R08 的组合根用） | 组合根 |
| `ToolRegistry.execute` | 276 | 一次调用：unknown/schema→error 结果；handler 在线程池跑；任何异常→`tool_failed` | `LoopRuntime` |
| `cap_content` | 388 | 按 UTF-8 字节截断 + `TRUNCATION_MARKER`（与 loop 同一标记） | `ToolRegistry._finish`、测试 |
| `arguments_hash` | 400 | 规范 JSON 的 SHA-256（审计只存摘要，不存参数原文） | `ToolRegistry._finish` |

## 关键决策与理由

**1. 事件是「封闭注册表 + 联合别名」，不是裸 dict（R01 D3）。** 下游要 `isinstance` 收窄、
要 mypy 检查字段名；dict 让这三件事全部退化成 `get("…")`。代价是新增变体必须同时改
`EVENT_TYPES`、规格和 `tests/test_runtime_events.py` 的 `DOCUMENTED_EVENT_TYPES`——这正是想要
的摩擦（反向注入 R01 #3 把 `checkpoint` 从注册表里拿掉，测试必须红）。

**2. 每个事件带 `run_id` + `thread_id`，但**不**带 `seq`（R01 D2）。** doc 16 §2 让 store 分配
`seq`：运行时事件是「载荷」，按线程排序是存储的职责。

**3. `AgentRuntime` 是 Protocol，`run()` 是同步方法（R01 D1）。** 同步返回迭代器意味着「构造这次
运行」不会异步失败，调用方可以在第一个事件前 tee/wrap。

**4. provider 接缝沿用同一形状（R02 D1/D2）。** `ModelProvider.stream()` 也是「同步返回
async iterator」，chunk 是 frozen dataclass 的封闭联合；`text`/`thinking` 的字段名就是
`delta`，与 `text.delta`/`thinking.delta` 同词。这样 R03 的 turn loop 只是把 chunk 翻译成
事件，不需要第二套词表。

**5. finish 之后允许 usage（R02 D3）。** OpenAI 的 `stream_options.include_usage` 把 usage 放在
**带 `finish_reason` 的那一块之后**；把 finish 当「最后一块」会静默丢账。适配器的规则是：
finish 恰好一次、是最后一个**内容**块；usage 可以在前也可以在后；无 finish 的流是
`provider_invalid`——绝不替 provider 编一个 `stop`。

**6. tool-call 片段按 index 拼，参数拼、id/name 首次非空胜出（R02 D4）。** 片段语义必须写死：
参数用「覆盖」只留最后一段 JSON（反向注入 R02 #3 守这条），而 id/name 若重复追加会变成
`call_acall_a`。拼不齐的调用是 `provider_invalid`——伪造 id 会让假工具结果看起来像真的。

**7. 能力是**数据**，不是 provider 名字的函数（R02 D6）。** `ModelDescriptor.capabilities` 是
唯一翻译点；适配器只转述调用方给的 `ProviderCapabilities`，不探测不猜。fake provider 反向也
不撒谎：脚本与能力位矛盾时构造即失败。反向注入 R02 #2 守「能力位写死」。

**8. 只有 `openai_chat.py` 碰网络（R02 D8）。** 纯模块（含 `__init__.py`）在
`scripts/gate-layers.py` 里额外禁掉 `socket/ssl/http/urllib/...` **和** import `openai_chat`；
`tests/test_runtime_purity.py` 用 AST 再锁一遍「唯一 IO 文件」。`import postel_studio.runtime`
不会把 HTTP 栈拖进只想要契约的进程。

**9. 错误只有一个异常类型 + 五种码 + 安全文案（R02 D5）。** 码是类型字段而不是消息前缀；
消息是静态短语 + 至多一个白名单 provider token；**响应体与 `error.message` 永不进消息**
（反向注入 R02 #4 守这条）。HTTP 状态另存 `status_code`，密钥从不进任何字符串。

**10. fake 是真实实现，不是 mock（R01 D10 / R02 D7）。** 它的每个值都从脚本推导，无时钟、
无随机、无 IO，所以「同一脚本两次运行 chunk 序列相等」可被断言；R03/R09 的 conformance 套件
因此不需要网络。它也是 R02 错误注入（五种 `provider_*`）的载体。

**11. U33 在契约里结案（R01 D6）。** `Limits.max_subagent_depth` 默认 1；stub cap<1 时不出
`subagent.*` 对。

**12. turn loop 只在 `_turn_loop` 里 yield 终态，而且每条终态分支都 `return`（R03 D6/A4）。**
这是本包最容易被「加一行」破坏的不变量：`yield run.done(...)` 后面忘 `return` 就会进入下一轮、
再吐一个终态；消费者（store、UI）会看到一次运行结束两次。辅助函数（`_stream_turn`）发现异常时
**抛 `ProviderError`**，由 `_turn_loop` 统一映射成 `run.error`——错误映射因此只有一个出口。
反向注入 R03 #1 往 stop 路径塞第二个 `run.done`，`test_every_scenario_emits_exactly_one_terminal_event`
必须红。

**13. provider 错误保留自己的码，其它情况才用 `provider_invalid`（R03 D7）。**
`except ProviderError` 分支原样转 `error.code`/`error.message`（绝不降级成 `run.done`）；
provider 抛非 `ProviderError`（违背接缝）、finish 缺失/重复、finish 之后又出内容、
`tool_calls` finish 却没有调用，一律 `provider_invalid` + 静态文案。反向注入 R03 #2 把前者改成
`run.done`，`test_provider_error_before_first_chunk_is_a_normalised_run_error` 必须红。

**14. `Message.tool_calls` 是 R03 的 additive 扩展，adapter 回放参数原文（R03 D3/A6）。**
R01 的 `Message` 无法表达「assistant 消息带着它发起的调用」，多轮工具历史因此回放不了（R02 的
named gap）。R03 加 `ToolCallRef(id, name, arguments)` + `Message.tool_calls=()`；`arguments` 是
**字符串原文**，不重新序列化（重编码会改变字节，部分 provider 会拒绝不匹配的调用）。
反向注入 R03 #3 在历史里丢掉 `tool_calls`，`test_tool_history_is_replayed_to_the_next_round` 必须红。

**15. 审批与执行都 fail closed（R03 D4/D5）。** `ApprovalGate` 返回 R01 的 `ApprovalEffect`：
只有 `always_allow` 执行；`deny`、`require_approval`、**gate 缺失**、**gate 抛异常**一律不执行
（`require_approval` 的 parking 是 R05）。executor 缺失/抛异常/参数不是 JSON object 都变成
「error 的 tool 结果回灌给模型」，既不执行也不静默丢弃。工具失败是数据，不是崩溃。

**16. tools 是 runtime 的**第二个显式 IO 边界**，不是把 runtime 变脏（R04 D1）。** 工具必须碰文件
和进程，所以 `runtime/tools/` 是登记过的例外：gate-layers 用 `_RUNTIME_TOOLS_FORBIDDEN` 放行
`pathlib`/`os`/`subprocess`，同时禁掉上层、框架、`sqlite3` 与整条网络栈；`runtime/__init__.py`
**不** import 它（`test_package_import_does_not_load_the_tools_package` 用子进程探针证明），
`scripts/gate-layers.py` 逐文件登记，`tests/test_runtime_purity.py` 是第二道锁。唯一提到
`subprocess` 字面量的 runtime 文件是 `tools/process.py`（`tests/test_bind.py` 的全包文本扫描 +
等价强度 AST 断言守着它）。

**17. confinement 是“先拒绝、再 realpath、后包含”，不是字符串前缀比较（R04 D5）。**
`resolve_workspace_path` 先语法拒绝（绝对路径、`..`、NUL、非字符串），再 `Path.resolve()`
（真 realpath），最后 `is_relative_to(root.resolve())`——所以根内一个指向根外的符号链接会被拒，
而“文本上看起来在根内”不够。拒绝消息是静态短语，不回显路径（05 §4.2），审计只存 hash。
**TOCTOU 是已知缺口**（resolve 与 open 之间被换掉）；M1 的缓解是 R05 审批，修法是
`O_NOFOLLOW`/`dir_fd`。反向注入 R04 #1 去掉 containment 检查，`test_symlink_escape_is_rejected`
必须红。

**18. 工具失败是数据，审计失败也是（R04 D10/D11）。** `execute` 的每条路径（unknown、schema
违规、路径逃逸、handler 抛异常、超时、输出超限）都返回 `error` 的 `ToolResult`，错误 token 来自
`types.TOOL_ERROR_CODES` 的封闭词表；任何 handler 异常都被翻成 `tool_failed`，绝不逃到 loop。
审计接缝每处理一次调用写一条记录（**包括被拒的调用**——逃逸尝试不留痕正是审计要防的），
`sink.record` 自己抛异常时调用变成 `audit_unavailable` 的 error 结果。反向注入 R04 #2 删掉
`await self._audit.record(entry)`，`test_each_handled_call_emits_exactly_one_audit_record` 必须红。

**19. `fs.patch` 是精确替换，不是 unified diff（R04 D7）。** unified diff 要 fuzzy apply 才能
好用，而 fuzzy 就是“静默改错位置”；严格 apply 又要外置 `patch` 二进制（新依赖 + 新的进程
边界）。精确替换的对错只有一句话可以判定（`old` 恰好出现一次），失败态明确
（`patch_mismatch` / `patch_ambiguous`），而且没有依赖。代价是模型必须给足上下文——错误消息
直接这么说。

**20. 审批是「有序规则 + 硬底线」，不是「最具体规则胜」（R05 D2/D4）。** `RuleApprovalGate.evaluate`
的顺序写死：未知工具 → 危险命令硬底线 → 路径逃逸 → 有序规则（**先命中先赢**，四个 selector
AND）→ 内建网络类 → 模式默认 → fail-closed 归一。两个不对称是刻意的：网络类可以被**带
`command_pattern` 的显式 allow** 放行（"network unless allowed"），危险命令类谁都不能放行（R04
在执行层也会拒，批准它只是演戏）。"最具体规则优先"会让 operator 无法控制顺序，所以不采用；
`rule-<index>` 之外的模式默认 `rule_id=None`。

**21. ask 是 loop 与 park 的分工，R03 的接缝形状没变（R05 D6/D7）。** `ApprovalGate.check` 仍然只
返回 `ApprovalEffect`；`require_approval` 时 loop 先 `park.request` + emit `ask`，再 `await
park.wait`。`InMemoryApprovalPark` 的 future 一次性消费：`decide` 只能成功一次，`wait` 只能返回
一次，第二次决策/未知 id/迟到决策都是 `UnknownApprovalError`——「resume exactly once」因此是机械
的而不是注释。没有 park 注入时保持 R03 D5：`require_approval` = deny（反向注入 R05 #2 往 resume
路径塞一次多执行，`test_ask_parks_and_allow_resumes_exactly_once` 必须红）。

**22. 拒绝路径必须先于执行（R05 A9；反向注入 R05 #1）。** `deny` / 无 park 的
`require_approval` / 被拒绝的决策只产出**一条** `tool.done(denied)`（没有 `tool.started`），并把
拒绝文案回灌给模型；executor 一次都不许被调用（真实 registry 的审计 sink 为空是测试的证据）。
反向注入 R05 #1 短路 `if effect != "always_allow":`，目标测试必须看到被拒的写文件真的落盘。

**23. 路径规则匹配「解析后的相对路径」，并在决策后再校验一次（R05 D5/D10）。** `approvals.py` 不
碰 `pathlib`（纯），所以组合根把 R04 的 `resolve_workspace_path` 经
`tools.workspace.approval_path_resolver` 注入成 `PathResolver`；`..`/绝对路径/根外符号链接解析成
`None`，**在规则之前**就 deny（任何 allow 规则都捞不回来）。人在 parked 期间换了符号链接时，loop
在 allow 决策后用 `ApprovalDescriber.confirm` 重解析，subject 变了 = deny 且不执行。残余窗口
（confirm 到 registry open 之间）仍是 realpath 级，`O_NOFOLLOW`/`dir_fd` 留给后续切片。

**24. 中断是「取消 in-flight await」，不是「置一个 flag 等边界」（R07 D1）。** R03 的协作式 abort
只在轮与轮之间生效；R07 让 `abort()` 同时置 flag 与 `asyncio.Event`，`_race_cancellation` 把每个
in-flight await（provider 分片、工具执行、退避 sleep）与事件赛跑，事件先到就 cancel 该 task 并 await
它——provider 的 async generator 因此收到 `CancelledError`、`finally` 关掉连接。取消在第一 token 前、
流中途、工具执行中、parked ask 上都成立；被中断的 round 不发 `text.done`/`turn.done`，被中断的工具
不发 `tool.done`、不回灌 tool 消息（transcript 里没有半截工具结果）。反向注入 R07 #1 让竞争原语不再
取消 work task，`test_interrupt_ends_within_one_turn_with_one_terminal` 必须红。

**25. 重试的安全边界是「副作用 + 已 relay 内容」，不是错误码本身（R07 D3/D4/D9）。** 只有
`provider_rate_limit`/`provider_network`/裸 `TimeoutError` 可重试；且必须满足「本次运行还没执行过
任何工具」与「本次尝试没向消费者 relay 过 text/thinking」。工具重试更窄：只有 `ToolDescriptor.idempotent`
且 executor **抛异常**（接缝故障）才重试一次；工具自己返回的 `state="error"` 是确定性数据，直接回灌。
退避用 G04 同款公式（指数 + 正 jitter + 上限），sleep/rand 注入，测试断言精确的 delay 列表而不是
「等了一会儿」。反向注入 R07 #2 删掉「已执行工具」护栏，`test_retry_is_disabled_after_a_tool_call_executed`
必须红。

**26. usage 只按「完成的 model round」记一次，终态前补累计快照（R07 D6/D7/D8）。** 每轮 provider 报的
usage 在 round 边界提交一次（`turn.done.usage` = 本轮，`usage` = 累计）；被重试的尝试整轮丢弃（重试
取代该轮，绝不双计）。error/cancel 终态前若已有账，补一张累计 `usage` 快照，保证消费者在终态前看到
记账。cost 只来自调用方注入的 `ModelCost`（loop 不查价格、不臆造价）；未注入时 `cost_estimate=None`
（R03 行为不变）。

## 修改须知

- **加一个原生工具 = 描述符 + schema + handler + 三处测试（R04）**：在 `NATIVE_TOOLS` 里登记
  （name/category/risk/idempotent/timeout_ms/max_output_bytes）、schema 只用 `schema.py` 支持的
  keyword、handler 写进 `fs.py`/`exec.py`/`git.py`、并把名字加进 `NATIVE_TOOL_NAMES`（构造时会
  交叉断言）。路径一律先过 `resolve_workspace_path`，命令一律走 `run_process`——不要自己
  `open()` 或 `subprocess`（gate-layers 与 `test_bind` 都会红）。
- **不要在 `runtime/tools/` 里 import 上层 / 网络 / `sqlite3`**：`_RUNTIME_TOOLS_FORBIDDEN` 已禁；
  需要持久化审计就注入 `AuditSink`（R06/R08 接线），不要在 registry 里写库。
- **`runtime/__init__.py` 不许 import `runtime.tools`**：`import postel_studio.runtime` 必须不把
  文件/进程能力拖进进程（`test_package_import_does_not_load_the_tools_package` 用子进程探针证明）。
- **改截断逻辑 = 同时改 loop 与 registry 的标记**：两边都用 `loop.TRUNCATION_MARKER`；handler
  **不要**自己拼标记，把 `result["truncated"]` 交给 `registry._finish` 统一加（否则会出现两个
  标记，`test_multibyte_text_is_truncated_on_a_character_boundary` 会红）。
- **改 `resolve_workspace_path` = 同时改 R04 D5 与反向注入 R04 #1**：拒绝条件只有“语法拒绝 +
  realpath containment”两道，少一道就有逃逸面；测试同时覆盖 `..`、绝对路径、根外符号链接。
- **改审计字段 = 改规格 R04 D10 与 R06/R08 的落库**：`AuditEntry` 是 future `audit_log` 行的
  payload；只存 `args_hash`，**永远不要**把参数、文件内容或路径塞进去（反向注入 R04 #2 守“必须
  有记录”，`test_audit_record_hashes_the_arguments_and_never_stores_their_text` 守“只存摘要”）。
- **`tools/process.py` 是唯一进程外壳**：改超时/环境/读取循环时，先看 `tests/test_bind.py` 的
  R04 段（Popen + Timer + 非字面量间隔）与 `tests/test_runtime_tools_process.py` 的真实进程用例。
- **新增一个事件变体 = 三处同步**：`EVENT_TYPES`（`events.py`）+ 规格
  [R01](../../design/issues/R01-runtime-contracts.md) + `tests/test_runtime_events.py` 的
  `DOCUMENTED_EVENT_TYPES`。漏任何一处，`test_union_covers_every_documented_event_type` 会红。
- **新增一个 chunk 种类 = 同步 `ProviderChunk` 联合 + 规格
  [R02](../../design/issues/R02-provider-seam.md) + `test_runtime_providers.py` 的类型断言。**
  伪造 `stop`、把 usage 当内容、或者让 finish 出现两次，都会被 `_read_chunks` 的 D3 不变量拒绝。
- **改错误归一表 = 同时改 R02 规格 §D5 的表与反向注入 R02 #1**：401/403 必须是 `provider_auth`，
  429 必须是 `provider_rate_limit`，5xx/timeout 必须是 `provider_network`，404/空 body/坏 SSE
  必须是 `provider_invalid`。R03 会按码决定重试与用户提示。
- **不要在 `openai_chat.py` 里拼响应体进消息**：`_error_detail` 只从 `error.code`/`error.type`
  取**整段**白名单 token；`error.message` 往往回显请求内容（甚至密钥）。反向注入 R02 #4 守这条。
- **网络能力只存在于 `openai_chat.py`**：纯模块 import `urllib/http/socket` 会被
  `tests/test_runtime_purity.py` 与 gate-layers 双杀；`runtime/__init__.py` 不许 import
  `openai_chat`（否则包导入就把 HTTP 栈拖进来）。
- **`assemble_tool_calls` 的键是 provider `index`**：不要用 `id` 当键（并行调用时 id 出现在不同
  片段），也不要按到达顺序输出（要按 index 排序，R04 的调用卡片顺序才稳定）。
- **不要在 `runtime/*.py` 的注释/字符串里出现 `subprocess` 这个字面量**：
  `tests/test_bind.py::test_git_subprocess_shell_is_disabled` 会**按文本**扫整个包，
  发现除白名单外的文件提到它就失败。想表达「不起子进程」就写「process spawning」。
  （R01 实测踩到；R02 的 wire adapter 用 `urllib`，不涉及子进程。）
- **本页符号表的行号是门禁校验的**：`scripts/gate-docs.py` 要求「符号真的出现在所标行」。
  改 `events.py` / `contract.py` / `providers.py` / `registry.py` / `fake.py` / `loop.py` /
  `openai_chat.py` / `stub.py` 后按行号回填本页，否则 `check.sh docs` 直接红。
- **序列化只走 `event_to_dict` / `event_from_dict`**：R06 的 `events` 行、WS 帧都从这里出。
- **分层**：`gate-layers.py` 里纯 runtime 文件共用 `_RUNTIME_PURE_FORBIDDEN`（禁上层、框架、
  网络、`openai_chat`），`runtime/openai_chat.py` 用 `_RUNTIME_FORBIDDEN`（允许网络、仍禁上层）。
  R03 想注入 provider 时，**由调用方**（`app`/调度器）注入，不是 runtime 反向 import。
- **`abort()` 只对「已 `run()` 且未结束」的 id 生效**：token 在 `run()` 返回前登记，在迭代器
  `finally` 里注销。
- **只在 `_turn_loop` 里写终态 `yield`，且每条后面必须 `return`**：别的函数想终止运行就
  `raise ProviderError`；在辅助生成器里直接 `yield run.done` 会绕过「恰好一个终态」的纪律
  （反向注入 R03 #1）。新增一条终止路径时，把场景加进 `test_every_scenario_emits_exactly_one_terminal_event`。
- **provider 错误分支不许改成 `run.done` 或 `pass`**：`run.error.code` 是 R07 重试/R05 提示的输入，
  吞掉一个 `provider_rate_limit` 等于把可重试错误变成"正常结束"（反向注入 R03 #2）。
- **改 `loop.py` 的 tool 历史回灌 = 同时改 R03 规格 D3 与 `Message`/`ToolCallRef`**：
  assistant 消息必须带 `tool_calls`、每个调用必须有对应的 `tool` 消息（`tool_call_id` 对齐），
  否则第二次请求在真实 provider 上会 400（反向注入 R03 #3）。
- **`ToolExecutor` / `ApprovalGate` 是注入的**：不要在 `loop.py` 里 import R04 的注册表或 R05 的
  判定，也不要在 runtime 里反向 import 上层；组合根负责构造与注入。
- **改判定语义 = 同时改 R05 规格 D2/D3/R05 的边界矩阵**：顺序（硬底线 → 规则 → 网络类 → 模式默认）
  是契约，不是实现细节；`tests/test_runtime_approvals.py` 的模式/规则/网络/路径用例逐条对着规格。
  网络类是 deny-list 不是沙箱（不解析 shell），这条在规格里明写，别在代码注释里升级成安全承诺。
- **危险命令底线与 R04 的 deny-list 必须一致**：`DANGEROUS_EXECUTABLES` 是 R04
  `tools/exec.py:DENIED_EXECUTABLES` 的镜像，`test_the_dangerous_class_mirrors_the_r04_deny_list`
  断言两者相等；改一边必须改另一边（两个来源就是两条真相）。
- **`approvals.py` 不许 import `runtime.tools`**：那会把文件/进程能力拖进 `import
  postel_studio.runtime`（D1）。路径解析走注入的 `PathResolver`；决策落库走注入的
  `ApprovalStore`（R06/R08 接线）。
- **parking 是一次性通道**：`InMemoryApprovalPark` 的 `decide`/`wait` 每个 ask 只许成功一次；
  改它之前先跑 `test_a_second_decision_for_the_same_ask_is_an_explicit_error` 与反向注入 R05 #2。
  loop 的 `_drive` finally 必须 `park.close_run`，否则 parked ask 会活过它的 run。
- **给 `ask` 加字段 = 同时改事件联合的 additive 约定**：R05 加的是 `approval_id: str = ""`（默认值
  让旧构造与 additive-only 消费者不受影响）；如果将来要加非默认字段，先改规格与
  `tests/test_runtime_events.py`。
- **limit 检查在**每轮开头**，顺序是 wall clock → tokens → turns**（R03 D8）：想让「最后一轮正常
  stop」的用户看到 `stop` 而不是 `max_turns`，就别把检查挪到轮末。
- **本页符号表的行号是门禁校验的**：改 `loop.py` / `contract.py` / `openai_chat.py` 后按行号回填
  本页（`scripts/gate-docs.py` 要求符号真的出现在所标行）。

- **改 `_turn_loop` 的 tool/ask 分支缩进 = 同步检查反向注入的锚点**：`tests/test_reverse_checks.py`
  的 R03/R05 注入点用「缩进敏感的整段文本」定位（`\n` + 精确前导空格）。R07 用 `try:` 把
  `for call in calls` 包起来之后，R05 #2 的锚点整体 +4 空格、它注入的 `_execute` 调用也要多带
  `cancellation` 参数（否则注入会红在 `TypeError` 上，`_RUNTIME_BREAKAGES` 会把那次「红」判成无效）。
  改这一块的缩进后先跑 `uv run pytest tests/test_reverse_checks.py -k "R03 or R05 or R07"`。

- **改中断语义 = 同时改 R07 规格 D1/D2 与反向注入 R07 #1**：in-flight 取消只有一个实现点
  （`_race_cancellation`），新增 await 时先问「它会不会阻塞一个 turn」，会就包进来。注意取消的是
  **await**：`ToolRegistry` 的 handler 跑在线程池里，取消只会让 loop 立刻结束，子进程/线程会跑到自己的
  超时（spec §7 的 named gap），所以「被中断的调用没有 audit 行」是已知取舍，不是 bug。
- **改重试策略 = 同时改 `retry.py` 的冻结策略与 R07 规格 D3/D5**：重试不是「错误码 → 重试」这么简单，
  两条安全边界（已执行工具、已 relay 内容）与预算缺一不可；`sleep`/`rand` 必须保持可注入，否则退避
  只能靠真实睡眠来测。工具重试只对 `idempotent` 描述符、且只在 executor **抛异常**时发生。
- **改 usage 记账 = 同时改 R07 规格 D6–D8 与 `tests/test_runtime_usage.py`**：`usage` 是累计值、
  `turn.done.usage` 是本轮值；被重试的尝试不计账；error/cancel 终态前必须补快照（否则「中断的 run
  没有 token 账」）。cost 只能来自注入的 `ModelCost`，不得在 loop 里查价格/写死价格。
- **`runtime/retry.py` 是纯算术**：只 import 标准库 `random` 与 provider 错误码；gate-layers 登记为
  `_RUNTIME_PURE_FORBIDDEN`，别把 asyncio/时钟/IO 拖进去（sleep 由 loop 注入）。

## R09 · runtime 一致性套件（测试级）

R09 不加生产代码，只加**一个 runner + 一张 case 表 + 一份报告**，回答「跨切片」的问题：把
`tests/test_r09_runtime_conformance.py` 的 26 个 case 通过**同一个**参数化 provider 驱动
`LoopRuntime`，断言各切片测试各自只检查一半的不变量（恰好一个终态、approval 恰好执行一次、
中断、usage 只记一次、错误归一）。规格（含 case 表、排除项与发现）在
[R09-runtime-conformance](../../design/issues/R09-runtime-conformance.md)。

| 部件 | 是什么 |
|---|---|
| `ConformanceProvider` | 每轮一条 `FakeProvider` 脚本、记录每个 `ProviderRequest`、可选 hold 点（中断用），`closed` 由生成器 `finally` 置位（证明取消后流被释放） |
| `RecordingExecutor` | 真的 `ToolExecutor` 接缝：数**执行体**次数（不是数事件），可抛异常/阻塞，用来证明「恰好一次」与「中断后不再执行」 |
| `RunDriver` | 把 run 放到 task 里，让消费者在 run 停住时 `ask` 决策或 `abort`（普通 `async for` 表达不了这两件事） |
| `CASES` / `run_cases` | 有限枚举的 case 表（7 个 family）；runner **不 fail-fast**，逐条记 verdict |
| `Report.table()` | 模块结束时打印的 check list：一行一个 case + `passed/expected-failure/failed` 汇总（D06 式的报告） |

两条纪律值得记住：

1. **expected failure 是表里声明的**（`Case.expected_failure`），不是 pytest marker：一条预期失败
   突然变绿同样是失败（「finding 过期了」），未声明的失败也必须红——与 D06 的 skip contract 同构。
2. **只断言合同、不修实现**。本切片发现两处 named gap（F1 provider usage 的 `cached_tokens` 不校验；
   F2 turn loop 没有 context/history 增长规则，压缩是调用方 R06 的规则），都写进规格 §5，
   由 `usage/cached-exceeds-prompt`（XFAIL）与 `context/loop-has-no-compaction`（pins 现状）固定；
   改 runtime 不是 R09 的写范围。

## 测试

| 测试文件 | 守什么 |
|---|---|
| [`tests/test_runtime_events.py`](../../../tests/test_runtime_events.py) | 注册表 == doc 16 §2 的 17 个 type；id 传播；编解码往返 / JSON 可序列化 / 未知 type 拒绝 / 未知字段忽略 / 缺字段拒绝；`assert_type` 收窄 |
| [`tests/test_runtime_stub.py`](../../../tests/test_runtime_stub.py) | 三条终态路径合起来覆盖全部变体；确定性；abort（首个事件前/中途/幂等/未知 id）；U33 深度 cap；协议静态兼容 + 通过协议调用 |
| [`tests/test_runtime_contract.py`](../../../tests/test_runtime_contract.py) | 请求默认值、可选字段、U33 默认 1、能力位完整、全部契约类型 frozen |
| [`tests/test_runtime_providers.py`](../../../tests/test_runtime_providers.py) | 5 种 chunk 的字段名/frozen；`ProviderErrorCode` == 事件命名空间；finish 归一；tool-call 拼装（split/parallel/首胜/冲突/缺失）；协议静态兼容 |
| [`tests/test_runtime_registry.py`](../../../tests/test_runtime_registry.py) | 描述符 → 能力位（同 provider 不同模型不同能力）；未知模型；重复描述符；config 行校验；cost；无 secret 字段/repr |
| [`tests/test_runtime_fake.py`](../../../tests/test_runtime_fake.py) | 规范脚本 text+thinking+usage；确定性；空流；split/parallel tool call；五种错误注入 + 中途失败；能力诚实（四种矛盾脚本）；脚本不可变 |
| [`tests/test_runtime_openai_chat.py`](../../../tests/test_runtime_openai_chat.py) | **真实本地 HTTP server**：请求路径/头/body；text/thinking/tool/parallel/usage（含 finish 后 usage）；状态码表；连接/读超时；坏 SSE/空 body/无 finish/重复 finish；密钥不外泄；config 校验 |
| [`tests/test_runtime_loop.py`](../../../tests/test_runtime_loop.py) | loop 三种验收路径（真实 fake provider + 真实 in-test executor）：per-turn 事件顺序；provider 错误（五种码/中途/异常）归一；空流/无 finish/重复 finish/finish 后内容；tool round trip（历史回灌、并行顺序、无参数、坏 JSON、executor 异常、截断）；approval fail closed（deny/require_approval/缺失/抛异常）；limit（turns/tokens/wall clock）；abort；恰好一个终态 |
| [`tests/test_runtime_retry.py`](../../../tests/test_runtime_retry.py) | **R07 重试**：429/网络/裸 timeout 重试→成功、重试耗尽暴露归一错误、auth/context/invalid/非 ProviderError 不重试、流中途失败不重试、**工具执行后不重试**、被重试尝试不计 usage、退避公式/jitter/上限（注入 sleep 断言精确列表）、策略构造期校验、idempotent 工具（executor 抛异常）重试一次 / 非 idempotent 不重试 / 耗尽变一条 error 结果 / 返回 error 结果不重试 / 未知工具与 denied 不重试 |
| [`tests/test_runtime_usage.py`](../../../tests/test_runtime_usage.py) | **R07 usage**：本轮 vs 累计、跨轮累计、注入 `ModelCost` 的 cost、cached 价与回退、未注入价则 `None`、error/interrupt 终态前的累计快照（finish error / tool_calls 无 call / seam 违约三种出口）、重试尝试不双计 |
| [`tests/test_runtime_interrupt.py`](../../../tests/test_runtime_interrupt.py) | **R07 中断**：第一 token 前 / 流中途 / 工具执行中 / 退避中 / parked ask 上 abort 都一个 turn 内结束且恰好一个 `run.cancelled`；provider 生成器被关闭；parked ask 关闭后不可再答；`tool.done` 之后/并行调用的第二个调用之前 abort 不再进入下一轮；真实 `exec.run` 子进程运行中被 abort（run 立即结束，子进程由 R04 超时约束） |
| [`tests/test_runtime_loop_wire.py`](../../../tests/test_runtime_loop_wire.py) | **真实本地 HTTP server** + R02 适配器驱动 loop：单词 prompt 事件顺序；两轮 tool round trip 的第二个请求 body 带 assistant `tool_calls` + tool 结果；429 经 loop 变一个 `run.error` |
| [`tests/test_runtime_tools.py`](../../../tests/test_runtime_tools.py) | **R04 工具层**：注册表/描述符元数据；JSON-Schema 子集（注册期拒绝 + 违规只报字段）；`fs.read`/`fs.write`/`fs.patch`（二进制、上限、精确替换的 mismatch/ambiguous、原子写）；worktree confinement（`..`/绝对/根外符号链接/根内符号链接/NUL）；截断（UTF-8 边界、描述符上限优先）；审计（每调用一条、被拒也记、只存 hash、sink 失败） |
| [`tests/test_runtime_tools_process.py`](../../../tests/test_runtime_tools_process.py) | **R04 真实进程/仓库**：`exec.run`（exit code、超时杀进程、输出上限杀进程、环境擦洗含无 `HOME`、deny-list、坏 argv、cwd 逃逸、字面 argv 无 shell）；`git.status`/`git.diff`（干净/脏/暂存/空仓库/非仓库/路径过滤/只读不改树） |
| [`tests/test_runtime_tools_loop.py`](../../../tests/test_runtime_tools_loop.py) | **R04 端到端**：真实临时 worktree + `LoopRuntime` + `ToolRegistry`：`tool.started`/`tool.done`、内容回灌到第二轮 `ProviderRequest`、逃逸调用变 error 且 loop 继续、恰好一个终态、两次工具调用的审计 |
| [`tests/test_runtime_approvals.py`](../../../tests/test_runtime_approvals.py) | **R05 判定/通道**：三种模式 × 只读/写/exec、有序规则（first-match、AND、非法正则）、路径 glob（解析后相对路径、`..`/绝对/符号链接逃逸、大小写与 `*` 跨目录、无 resolver 时 fail closed）、网络三类的 never/auto/ask、危险命令硬底线（与 R04 deny-list 相等）、冻结决策 + `to_row` + store 接缝、parking 的一次性/未知/过期/超时/abort |
| [`tests/test_runtime_approvals_loop.py`](../../../tests/test_runtime_approvals_loop.py) | **R05 端到端**：真实临时 worktree + `LoopRuntime` + `ToolRegistry` + `RuleApprovalGate` + `InMemoryApprovalPark`：deny 永不执行（审计为空/文件不存在）、auto 只读放行、ask→allow 只执行一次、ask→deny 回灌并继续、`scope=run` 抑制第二次 ask、无 park 保持 R03 fail-closed、parked abort/timeout 各一个终态、parked 期间换符号链接被 TOCTOU 拦住、网络命令在自动模式被拒、决策落 store |
| [`tests/runtime_tools_util.py`](../../../tests/runtime_tools_util.py) | R04 测试脚手架（非测试文件）：真实临时 worktree / `git init` 仓库、`RecordingSink`/`FailingSink`、脚本化 provider 序列 |
| [`tests/test_runtime_purity.py`](../../../tests/test_runtime_purity.py) | 纯模块 AST 无 IO/网络/上层；唯一网络文件是 `openai_chat.py`；包导入不加载适配器；gate-layers 逐文件登记 |
| [`tests/test_r09_runtime_conformance.py`](../../../tests/test_r09_runtime_conformance.py) | **R09 一致性套件**：一个参数化 fake provider + 一张 26 条的 case 表（turn / tool / approval / interrupt / context / usage / failure）+ 一个不 fail-fast 的 runner；断言跨切片不变量（恰好一个终态及其 15 分支矩阵、tool 结果回灌下一轮历史、approval 恰好执行一次与二次决策/跨 run 拒绝、中断一个 turn 内结束且不再执行工具、压缩无损/loop 无 context 规则、usage 按轮求和且重试不双计、五种 provider 错误归一 + 已流出文本保留）；模块结束打印 check-list 报告 |
| [`tests/test_bind.py::test_git_subprocess_shell_is_disabled`](../../../tests/test_bind.py) | 全包文本扫描：runtime 里不能出现子进程字面量（R01 踩坑） |
| [`tests/provider_util.py`](../../../tests/provider_util.py) | 共享 `ProviderRequest` / drain 辅助（非测试文件） |
| [`tests/openai_stub.py`](../../../tests/openai_stub.py) | 真实 `http.server` stub（非测试文件）：记录请求、脚本化状态/body/流式 chunk/延迟 |

反向验证（09 §2.1）：[`tests/test_reverse_checks.py`](../../../tests/test_reverse_checks.py) 的
`R01 #1–#4`、`R02 #1–#5`、`R03 #1–#3`、`R04 #1–#2` 与 `R05 #1–#2` —— 取消被吞掉、id 写死、注册表
缺变体、未知 type 降级、错误码归一错、能力位写死、tool-call 参数覆盖、响应体进错误消息、fake 不
校验能力位、**终态重复 / provider 错误被吞 / assistant 历史丢 tool_calls / 符号链接逃逸不再被拒 /
工具调用不留审计 / 拒绝分支被短路（denied 真的执行） / resume 重复执行（ask 恢复后跑两次）**，
以及**中断不再打断 in-flight 调用 / 工具执行后仍重试 provider**，各自必须让上面某条测试变红。
