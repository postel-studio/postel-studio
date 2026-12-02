# U14 · 工具名在线上必须是不带点的那一份：否则每一跑都被 provider 拒绝

- **类型** bug fix（协议/线形） · **大小** S · **分支** `fix/u14-tool-wire-names`
- **发现方式** 用户在真实 provider 上跑第一次对话：`运行失败：模型提供方拒绝了这次请求`
- **写范围** `src/postel_studio/runtime/openai_chat.py`、`tests/test_tool_wire_names.py`、
  `tests/test_runtime_openai_chat.py`、`tests/test_runtime_loop_wire.py`、`docs/codemap/`

## 0. 一句话

我们把内部工具名 `fs.read` / `exec.run` / `git.diff` **原样**写进了 OpenAI Chat Completions 的
`tools[].function.name`，而这一族 provider 的合法名是 `^[a-zA-Z0-9_-]+$`——**点不合法**。于是只要
请求里带工具（也就是每一跑），provider 就在模型看到请求之前回 400，用户看到的是
「模型提供方拒绝了这次请求」。

## 1. 复现（真实端点，逐字引用）

用户的 `~/.postel` 里有：provider `deepseek`，`base_url=https://api.deepseek.com/v1`，
`defaultModel=deepseek-flash`，`defaultReasoning=medium`。三轮对话全部失败：

```
run.error | {"code":"provider_invalid","message":"provider rejected the request (invalid_request_error)"}
```

逐个排除（全部用**用户自己的** vault 密钥，脚本只打印状态与 provider 的 message，从不打印密钥）：

| 试验 | 结果 |
|---|---|
| 只发 `{model, messages, max_tokens}`，非流式 | **200 OK** |
| 加 `stream: true` | **200 OK** |
| 加 `reasoning_effort: "medium"`（D08 D7 发的那个值） | **200 OK** |
| 加**一个**手写的最简 tool schema | **200 OK** |
| 用**内核真实的六个工具描述**（`ToolRegistry.descriptors()` → `_wire_tools`） | **HTTP 400** |

400 的原文（这一次拿到了，因为它是 `invalid_request_error` 的 message）：

```
Invalid 'tools[0].function.name': string does not match pattern.
Expected a string that matches the pattern '^[a-zA-Z0-9_-]+$'.
```

`tools[0].function.name` 就是 `fs.read`。

### 为什么 3000 个测试没抓到

我们所有 provider 相关的测试都用**本地 stub**（`tests/stubs`、`tools/acceptance/*_provider_stub.py`），
它们把 body 当 JSON 收下、从不校验 `function.name` 的形状。真实 provider 会校验，而**没有任何
测试断言过"我们发出去的工具名符合 provider 的命名规则"**——这是缺一条守卫，不是偶发。

## 2. 裁决

### D1 · 线上名 = 内部名把 `.` 换成 `_`，只在适配器这一层

`wire_tool_name("fs.read") == "fs_read"`。内部名字**一个都不改**：`fs.read` 是注册表、审批策略、
审计、模型工具卡、pitfall 里的名字，改它会波及十几处；而"线上怎么写"本来就是适配器的职责
（和 `_wire_messages` 同一处）。

### D2 · 反向映射是**必需的一半**，不是可选

模型回来的是 `fs_read`，而内核要按 `fs.read` 查工具。所以 `_chunks_from_payload` /
`_chunks_from_delta` / `_tool_call_chunk` 都接收一张 `wire → internal` 的表，在**进入运行时之前**
换回来。因此 `runtime/loop.py`、审批、审计、事件里永远看不到线形拼写。

映射表从**这次请求自己的** `request.tools` 构建（`tool_name_map()`），不是全局常量——这样
"这次能调哪些工具"与"这次怎么叫它们"永远同源。

### D3 · 不能编码的名字**在发请求之前**就报错，而不是发出去等 400

- `tool_name_map()` 校验每个线形名匹配 `^[a-zA-Z0-9_-]{1,64}$`；
- 校验**单射**：两个内部名映射到同一个线形名 → `provider_invalid`，并指出是哪两个。

理由：这是一个**本地**错误（我们的命名），让它变成一次网络往返 + 一个无法诊断的 400 是最坏的形态。

### D4 · 未知的线形名原样透传

`names.get(name, name)`：模型幻觉出一个没注册的工具名时，保持原样交给 loop 的"没有这个工具"
路径处理——那条路径已经能给出诚实答复。**不做**"猜一个最像的"，也不静默丢弃。

### D5 · 历史回放也要用线形名

`_wire_tool_calls()`（把上一轮 assistant 的 tool_calls 重放进下一次请求）同样走 `wire_tool_name`。
否则第二轮请求里会出现点，而第一轮没有——同一段对话在两次请求里的工具名不一致，provider 的反应
不可预期（更糟：它可能只在第二轮失败）。

### D6 · 加一条**守门测试**，把这类缺陷挡在 CI 里

新测试文件 `tests/test_tool_wire_names.py`：

1. **注册表里每一个工具**的线形名都匹配 `^[a-zA-Z0-9_-]{1,64}$`（就是这条守卫缺失导致本 bug）；
2. 线形名**单射**，且 `tool_name_map()` 的逆映射能还原成原来的内部名；
3. `_wire_tools()` 发出的 `function.name` 全部合法；
4. `_wire_tool_calls()`（历史回放）发出的名字全部合法；
5. **真 round-trip**：SSE 里出现 `fs_read` 的分片 → 组装出的 `ToolCallChunk.name == "fs.read"`；
6. 未知线形名透传。

## 3. 边界矩阵

| 情形 | 期望 |
|---|---|
| 内部名含一个点（今天的全部六个工具） | 线上 `_`，回来还原成 `.` |
| 内部名不含点（未来的 `shell` 之类） | 线上同名，还原同名 |
| 两个内部名映射到同一线形名 | 发请求前 `provider_invalid`，报文里指出两个名字 |
| 名字超 64 字符或含非法字符 | 发请求前 `provider_invalid` |
| 模型回一个没注册的线形名 | 原样交给 loop，"没有这个工具"诚实失败 |
| 历史回放（第二轮请求） | 线形名一致 |
| 本地 stub / 测试 provider | 无需改动（它们不校验名字） |

## 4. 验收 → 测试

| # | 验收 | 测试 |
|---|---|---|
| 1 | 六个工具的线形名全部合法 | `test_every_registered_tool_has_a_provider_safe_wire_name` |
| 2 | 单射 + 可逆 | `test_wire_names_are_injective_and_reversible` |
| 3 | 出站 body 的名字合法 | `test_wire_tools_emit_provider_safe_names` |
| 4 | 历史回放的名字合法 | `test_wire_tool_calls_emit_provider_safe_names` |
| 5 | 入站 round-trip | `test_a_streamed_wire_name_comes_back_as_the_internal_name` |
| 6 | 未知名字透传 | `test_an_unknown_wire_name_is_passed_through_unchanged` |
| 7 | 真实端点 200（人工，记录在 §5） | 见下 |

## 5. 可执行证据

修完用**内核自己的** `_wire_tools(registry.descriptors())` 打真实端点：

```text
wire names: ['fs_read', 'fs_write', 'fs_patch', 'exec_run', 'git_status', 'git_diff']
after fix -> HTTP 200 OK
```

修之前同一段脚本是 `HTTP 400 | invalid_request_error | Invalid 'tools[0].function.name'`。

## 6. 代码地图

`03-modules/runtime.md`（或同类页面）的符号表加上 `wire_tool_name` / `tool_name_map`，并记一条
pitfall：**"内部名字能上线，不代表线上名字合法"** —— provider 会校验 `function.name` 的形状，
而我们所有 stub 都不会。

## 7. 非目标

- 不改内部工具名（D1）；
- 不引入第二个线形编码方案（如 `fs-read`）：`_` 已经是 provider 规则允许的、且我们的名字里没有
  `_`，单射成立并由 D3 的断言守着；
- 不改 R02 的错误分类（本次只是把**名字**发对）；"provider 的 message 是否该进错误文案"是另一个
  议题，记在 §8。

## 8. 未决 / 后续

1. **诊断性**：`_error_detail()` 只取 `error.code` / `error.type`，故意忽略 `error.message`
   （怕回显请求数据）。本次能定位是因为 400 的 message 恰好是安全的一句话，但**用户看不到它**。
   后续可考虑：给 `provider.test`（试跑一次）这类**用户主动触发**的动作放行经过 `message_safe`
   的 message，让"配错了"变成界面上的两秒自检。本片不做。
2. 本地 stub 不校验名字 → 这类缺陷仍可能以别的形状出现。§D6 的守卫覆盖了"我们发什么"，
   但"stub 该不该更严格"是测试基建的事，记一笔。