# 03 · runtime — `src/postel_studio/runtime/`

> 层 L0（**纯数据 + 一条显式 IO 边界**）· R01/R02 新增 · 上游：[模块索引](README.md) ·
> 相关：[02-layers §4](../02-layers.md) · 设计：[16-runtime-design](../../design/16-runtime-design.md) ·
> 规格：[R01-runtime-contracts](../../design/issues/R01-runtime-contracts.md) ·
> [R02-provider-seam](../../design/issues/R02-provider-seam.md)

## 职责

内核**原生 runtime**（去 ACP 之后的那条线）的**契约层 + provider 接缝**：运行请求长什么样、
一次运行会吐出哪些事件、provider 能力/分片/错误用什么形状表达，以及一个确定性 stub runtime
（R01）和一个确定性 fake provider（R02）——它们是后续每一刀（R03–R09）的参照物。

这里**没有** turn loop（R03）、工具执行（R04）、审批判定（R05）、持久化和调度（R06/R08）。
那些组件由调用方**注入**：doc 16 §1 要求 runtime 不直接碰网络、GitHub 或数据库，所以依赖只能
从外面进来。R02 只开了一个窄口：`openai_chat.py` 是**唯一**允许 import 网络栈的 runtime 文件，
并且它仍然不许 import 任何上层。

**为什么先做 R01**：M1 的用户可见链路（Bot 流式回答 → 工具卡片 → 停止）在实现之前先需要一个
「一次运行 = 一串带 id 的 typed event」的共同语言；没有它，store、UI 和一致性测试会各自发明
事件形状，第三次改动就要改三处。

**为什么 R02 是 provider 而不是直接接真实 API**：R03 的 turn loop 需要「可重放的模型流」才能
被测。R02 先把 **fake provider（纯数据脚本）** 和 **一个真实 wire adapter** 同时立起来，并用
真实本地 HTTP server 证明 SSE 解析/错误归一，这样 R03/R09 的实现不必依赖第三方网络。

## 文件

| 文件 | 行数 | 内容 |
|---|---|---|
| `__init__.py` | 174 | 包入口：re-export 纯契约与 provider 接缝（**不** re-export wire adapter，见 D8） |
| `events.py` | 339 | 事件联合：`RuntimeEvent` 基类 + 17 个变体 + `EVENT_TYPES` 注册表 + JSON 编解码 |
| `contract.py` | 144 | `RunRequest` 及请求内的全部类型 + `AgentRuntime` Protocol |
| `providers.py` | 246 | provider 接缝：能力位、`ProviderRequest`、5 种 `ProviderChunk`、tool-call 组装、`ProviderError`、`ModelProvider` Protocol |
| `registry.py` | 183 | 配置声明的模型表：`ModelDescriptor` / `ModelCost` / `ProviderRegistry`（无网络、无数据库、无凭据） |
| `fake.py` | 175 | 确定性 `FakeProvider`：脚本化 chunk 流 + 五种错误注入 + 能力诚实校验 |
| `openai_chat.py` | 524 | **唯一 IO 文件**：OpenAI Chat Completions SSE 适配器 + 错误归一（stdlib HTTP） |
| `stub.py` | 217 | `StubRuntime`：确定性事件脚本 + 协作式 abort（R01 的真实实现） |

## 符号表

### `events.py`（339 行）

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
| `RunStartedEvent` … `RunCancelledEvent` | 79–232 | 17 个变体，一个 `type` 字符串一个类；字段与 doc 16 §2 逐项对应 | 全部下游 |
| `AgentRuntimeEvent` | 239 | 联合别名（PEP 695 `type`），`isinstance` 可收窄 | `AgentRuntime.run` 的返回、测试 |
| `EVENT_TYPES` | 262 | **封闭注册表**：`type` → 类；新增变体必须同时改这里、规格和测试 | 编解码、`test_runtime_events` |
| `event_to_dict` | 283 | 事件 → JSON-native dict（`{"type": …, **fields}`） | R06 落库、WS 帧 |
| `event_from_dict` | 317 | dict → 事件；未知 `type` 拒绝、未知**字段**忽略（additive-only） | R06 回放、测试 |

### `contract.py`（144 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `RunOrigin` | 24 | `user/routine/review/resume`：这次运行为什么被发起 | `RunRequest.origin`、R08 |
| `MessageRole` | 25 | `system/user/assistant/tool`：provider-neutral 的角色 | `Message`、`ProviderRequest.messages` |
| `ApprovalMode` | 26 | `never/auto/ask`：审批模式 | `ApprovalPolicy`、R05 |
| `ApprovalEffect` | 27 | `always_allow/require_approval/deny`：单条规则的裁决 | `ApprovalRule`、R05 |
| `ModelRef` | 31 | `provider` + `model_id`（doc 16 §1 的 `model` 对） | `RunRequest.model`、R02 注册表 |
| `Message` | 39 | 一条历史消息（含可选 `tool_call_id` / `name`） | `RunRequest.messages`、R02 适配器 |
| `ToolDescriptor` | 49 | 工具描述九字段（doc 16 §5）；**执行**是 R04 | `RunRequest.tools`、R02 工具 schema |
| `Limits` | 64 | 硬停：轮数/token/墙钟/工具输出字节 + `max_subagent_depth`（U33） | `RunRequest.limits`、R03/R08 |
| `ApprovalRule` | 78 | 一条审批规则（tool/category/path glob/命令模式 + effect）；匹配是 R05 | `ApprovalPolicy.rules` |
| `ApprovalPolicy` | 89 | 模式 + 有序规则元组 | `RunRequest.approval_policy` |
| `WorkspaceRef` | 97 | worktree 路径 + 分支（运行被限制在这里，doc 16 §8） | `RunRequest.workspace`、R04 |
| `McpSessionRef` | 105 | 回环 MCP 会话端点（doc 17 §5）；`None` 表示这次运行没有 MCP | `RunRequest.mcp_session` |
| `RunRequest` | 112 | 一次运行的全部输入（doc 16 §1 的字段表） | `AgentRuntime.run`、R08 |
| `AgentRuntime` | 129 | Protocol：`run()` 返回 async iterator + `abort()`（D1） | `StubRuntime`、R03–R09 |
| `AgentRuntime.run` | 138 | **同步**方法返回 `AsyncIterator[AgentRuntimeEvent]`（doc 16 §1 的字面签名） | 调用方、stub |
| `AgentRuntime.abort` | 142 | `async` 方法；协作式取消（D8） | 调用方、stub |

### `providers.py`（246 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `ProviderErrorCode` | 35 | doc 16 §4 的五种归一错误码（`Literal`；与 `PROVIDER_ERROR_CODES` 逐项相等） | `ProviderError`、R03 的错误映射 |
| `ProviderCapabilities` | 45 | 六个能力位，frozen（R01 冻结，R02 由注册表/适配器如实转述） | 注册表、适配器、R03 的工具注入判定 |
| `ProviderRequest` | 61 | 一次 provider 调用的全部输入（model / system prompt / messages / tools） | `ModelProvider.stream`、R03 |
| `TextChunk` | 76 | 一个 assistant 文本增量（`delta`） | R03 转 `text.delta` |
| `ThinkingChunk` | 83 | 一个 reasoning 增量（`delta`，provider-gated） | R03 转 `thinking.delta` |
| `ToolCallChunk` | 90 | 一个 tool-call 片段（`index` / 可选 `id`/`name` / `arguments_delta`） | `assemble_tool_calls`、R04 |
| `UsageChunk` | 105 | provider 报的 token 账（可以出现在 finish 之后，D3） | R03 的 `usage`/`turn.done` |
| `FinishChunk` | 112 | 流结束标记，归一到 R01 的 `FinishReason`（D3） | R03 的 round 边界 |
| `ProviderChunk` | 118 | 5 种归一 chunk 的封闭联合（D2） | 所有适配器/消费者 |
| `AssembledToolCall` | 122 | 由片段拼出来的完整工具调用（`index`/`id`/`name`/`arguments`） | R04 的 `tool.started` |
| `ProviderError` | 131 | **唯一** provider 失败异常：`code` + 安全 `message` + 可选 `status_code` | 适配器抛、R03 映射、测试 |
| `normalise_finish_reason` | 163 | wire finish reason → `FinishReason`；未知值回 `error`，绝不伪造 `stop` | 适配器、测试 |
| `assemble_tool_calls` | 182 | 按 `index` 拼装片段：参数拼接、id/name 首次非空胜出、按 index 排序（D4） | R03/R04、测试 |
| `ModelProvider` | 231 | Protocol：`capabilities`（只读属性）+ `stream(request) -> AsyncIterator[ProviderChunk]`（D1） | fake、wire adapter、R03 |

### `registry.py`（183 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `ModelCost` | 31 | 每百万 token 的输入/输出/缓存命中价格（R07 记账用） | `ModelDescriptor.cost` |
| `ModelDescriptor` | 40 | 一个配置声明的 provider/model 配对（context、能力位、cost） | 注册表、组合根 |
| `ModelDescriptor.capabilities` | 59 | 把描述符翻译成 `ProviderCapabilities`（能力诚实 D6 的唯一出处） | 注册表、适配器配置 |
| `ModelDescriptor.from_mapping` | 71 | 从一行配置构造描述符（校验类型；未知键忽略 → 凭据不会进注册表） | `ProviderRegistry.from_mappings` |
| `UnknownModelError` | 94 | 未配置的配对：`LookupError`，带 provider/model 属性 | `ProviderRegistry.resolve` |
| `ProviderRegistry` | 103 | 配置声明的模型表；构造不碰网络/数据库（D9） | 组合根、R03 |
| `ProviderRegistry.from_mappings` | 118 | 从配置行列表构造 | 配置装载器 |
| `ProviderRegistry.descriptors` | 123 | 全部描述符（配置顺序） | 诊断、测试 |
| `ProviderRegistry.resolve` | 127 | `ModelRef` → 描述符；未配置抛 `UnknownModelError` | R03 |
| `ProviderRegistry.capabilities` | 134 | `ModelRef` → `ProviderCapabilities` | R03、能力展示 |

### `fake.py`（175 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `FAKE_PROVIDER` | 39 | provider id：`"fake"` | 测试、R09 |
| `FAKE_ERROR_MESSAGE` | 40 | 脚本化错误的固定安全文案 | 测试断言 |
| `DEFAULT_CAPABILITIES` | 41 | 全开能力（tools/parallel/reasoning，context 128k） | 默认 `FakeProvider` |
| `FakeStep` | 51 | 脚本一步：chunk 或要抛的 `ProviderError` | `FakeProvider.script` |
| `FakeProvider` | 55 | 确定性 provider：脚本是数据，无时钟/随机/IO（D7） | R03/R09 的一致性测试 |
| `FakeProvider.__post_init__` | 61 | 能力诚实校验：脚本不得与声明的能力位矛盾（D6） | 构造时 |
| `FakeProvider.stream` | 64 | 依次 yield 脚本 chunk；遇到 `ProviderError` 就地抛出 | `ModelProvider` 消费者 |
| `canonical_script` | 76 | text + thinking + usage + finish（doc 16 §10 的 R02 验收流） | 测试、R09 |
| `empty_stream_script` | 87 | 只有 finish 的空补全（仍是良构流，D3） | 测试 |
| `error_script` | 92 | 首块前失败，指定归一错误码 | 错误注入测试、R09 |
| `partial_then_error_script` | 97 | 先出一个 text 增量再失败（中途失败路径） | 测试 |
| `tool_call_script` | 102 | 一个 tool call，`arguments` 被切成多段 delta | 测试、R09 |
| `parallel_tool_call_script` | 120 | 多个 tool call 的片段按 index 交错 | 测试、R09 |

### `openai_chat.py`（524 行）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `OPENAI_CHAT_PATH` | 53 | `"/chat/completions"`：这个适配器唯一允许的端点 | `endpoint_for`、测试 |
| `DEFAULT_TIMEOUT_SECONDS` | 54 | 默认 HTTP 超时 30s | `OpenAIChatConfig` |
| `USER_AGENT` | 55 | 请求 UA（不含密钥） | `_open` |
| `_SAFE_TOKEN` | 59 | 允许进入错误消息的 provider token 白名单正则（D5） | `_safe_token` |
| `_STATUS_MESSAGES` | 62 | 每种归一码的静态安全文案（从不用响应体拼消息） | `_http_error`、`_error_from_object` |
| `_ERROR_HINTS` | 71 | provider 错误 token → 归一码的映射表 | `_error_code_from_detail` |
| `OpenAIChatConfig` | 89 | base_url + api_key（`repr=False`）+ model id + 能力位 + 超时（D9） | 组合根、测试 |
| `OpenAIChatConfig.__post_init__` | 102 | 构造期校验 URL/scheme/key/model/timeout，不碰网络 | 构造时 |
| `endpoint_for` | 113 | base_url → `/chat/completions`（去重尾斜杠） | `OpenAIChatProvider.__init__`、测试 |
| `OpenAIChatProvider` | 118 | Chat Completions 的 `ModelProvider` 实现（`provider="openai_chat"`） | R03、组合根 |
| `OpenAIChatProvider.stream` | 134 | **同步**校验 model 绑定后返回 async iterator（D1/D6） | R03 |
| `OpenAIChatProvider._stream` | 145 | POST + 状态/传输错误归一 + SSE 读取；`finally` 关响应 | 自身 |
| `OpenAIChatProvider._open` | 170 | blocking `urlopen`（在 worker 线程里跑），带 Bearer 头与超时 | `_stream` |
| `OpenAIChatProvider._read_chunks` | 182 | SSE 行循环：D3 的 finish/usage 不变量、无 finish/空 body 报错 | `_stream` |
| `_Done` / `_SSE_DONE` | 234 | `[DONE]` 哨兵（identity 比较） | `_parse_sse_line` |
| `_wire_body` | 241 | 归一请求 → Chat Completions body（`stream: true`，有工具才带 tools） | `_stream`、测试 |
| `_wire_messages` | 254 | system prompt 置顶 + provider-neutral 消息映射（含 `tool_call_id`/`name`） | `_wire_body` |
| `_wire_tools` | 269 | `ToolDescriptor` → OpenAI function schema | `_wire_body` |
| `_parse_sse_line` | 284 | 一行 SSE → payload / `[DONE]` / 忽略；坏 JSON 抛 `provider_invalid` | `_read_chunks` |
| `_chunks_from_payload` | 303 | 一个 SSE payload → 归一 chunk（choices/delta/usage/流内 error） | `_read_chunks` |
| `_chunks_from_delta` | 331 | delta → text / thinking / tool-call 片段 | `_chunks_from_payload` |
| `_tool_call_chunk` | 353 | wire tool_calls 条目 → `ToolCallChunk` | `_chunks_from_delta` |
| `_usage_from_payload` | 374 | wire usage → R01 `Usage`（含 `cached_tokens`） | `_chunks_from_payload` |
| `_http_error` | 394 | HTTP status + body → 安全的归一 `ProviderError`（D5） | `_stream`、测试 |
| `_normalise_status` | 405 | 状态码 + provider token → 归一码（D5 表） | `_http_error` |
| `_error_from_object` | 423 | 流内 `{"error": …}` → 归一错误 | `_chunks_from_payload` |
| `_error_code_from_detail` | 433 | 安全 token → 归一码（context/rate/auth/network 提示） | 状态/流内错误映射 |
| `_error_detail` | 442 | 只从 `error.code` / `error.type` 提取**整个**安全 token（绝不取 `error.message`） | 错误映射 |
| `_safe_token` | 458 | 白名单校验：只放行 `[a-z0-9_.-]{1,64}` | `_error_detail` |
| `_json_object_or_none` | 465 | 错误响应体 → JSON object（失败则 `None`，不影响状态映射） | `_http_error` |
| `_read_http_error` | 475 | 读 `HTTPError` 的 body 用于状态/细节映射；读失败退化为空 | `_stream` |
| `_as_object` / `_as_list` / `_text_or_none` / `_arguments_delta` / `_int_field` | 483–511 | 容错解析器：形状不对一律 `provider_invalid`（不猜） | `_chunks_from_payload` 等 |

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

## 修改须知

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
  改 `events.py` / `contract.py` / `providers.py` / `registry.py` / `fake.py` / `openai_chat.py` /
  `stub.py` 后按行号回填本页，否则 `check.sh docs` 直接红。
- **序列化只走 `event_to_dict` / `event_from_dict`**：R06 的 `events` 行、WS 帧都从这里出。
- **分层**：`gate-layers.py` 里纯 runtime 文件共用 `_RUNTIME_PURE_FORBIDDEN`（禁上层、框架、
  网络、`openai_chat`），`runtime/openai_chat.py` 用 `_RUNTIME_FORBIDDEN`（允许网络、仍禁上层）。
  R03 想注入 provider 时，**由调用方**（`app`/调度器）注入，不是 runtime 反向 import。
- **`abort()` 只对「已 `run()` 且未结束」的 id 生效**：token 在 `run()` 返回前登记，在迭代器
  `finally` 里注销。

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
| [`tests/test_runtime_purity.py`](../../../tests/test_runtime_purity.py) | 纯模块 AST 无 IO/网络/上层；唯一网络文件是 `openai_chat.py`；包导入不加载适配器；gate-layers 逐文件登记 |
| [`tests/test_bind.py::test_git_subprocess_shell_is_disabled`](../../../tests/test_bind.py) | 全包文本扫描：runtime 里不能出现子进程字面量（R01 踩坑） |
| [`tests/provider_util.py`](../../../tests/provider_util.py) | 共享 `ProviderRequest` / drain 辅助（非测试文件） |
| [`tests/openai_stub.py`](../../../tests/openai_stub.py) | 真实 `http.server` stub（非测试文件）：记录请求、脚本化状态/body/流式 chunk/延迟 |

反向验证（09 §2.1）：[`tests/test_reverse_checks.py`](../../../tests/test_reverse_checks.py) 的
`R01 #1–#4` 与 `R02 #1–#5` —— 取消被吞掉、id 写死、注册表缺变体、未知 type 降级、错误码归一错、
能力位写死、tool-call 参数覆盖、响应体进错误消息、fake 不校验能力位，各自必须让上面某条测试变红。
