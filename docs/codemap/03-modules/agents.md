# `api/agents.py` — Agent 通道的可见性入口（S9；A01 起原生 runtime 回答）

> 上游：[03 模块索引](README.md) · 相关：[runner](../03-modules/runner.md) · [run-spec](run-spec.md) ·
> 契约：[07 §4.11](../../design/07-api-contract.md) · 规格：[A01](../../design/issues/A01-acp-removal.md)

## 1. 职责

`agent.list` 与 `agent.capabilities` 的业务编排。A01 删掉了 ACP 客户端与子进程握手，但**帧名与
载荷字段保持不变**（页面不改也能工作）：两个方法改由进程内的原生 runtime 回答。

| 方法 | 成本 | 做什么 |
|---|---|---|
| `agent.list` | 微秒 | 一条 `native` 通道；`available` 是**配置事实**（有没有模型凭据） |
| `agent.capabilities` | 微秒 | 已配置 provider/model 的能力与版本；不握手、不起进程、不联网 |

## 2. 符号表（103 行）

| 符号 | 行 | 做什么 |
|---|---|---|
| `INVALID_PARAMS` 等四个码 | 23-26 | `07 §1.3` 的既有码，本刀**一个不新增** |
| `NATIVE_AGENT_KIND` | 29 | 唯一通道 id：`"native"`（历史的 `acp-stdio` 行不再解析） |
| `NATIVE_PROTOCOL_VERSION` / `NATIVE_AGENT_NAME` | 31/32 | 页面展示用的自述（不是协商出来的协议） |
| `MSG_RUNTIME_NOT_CONFIGURED` | 37 | 缺凭据时的提示（点名三个环境变量，不含任何 secret） |
| `AgentPayloads` | 43 | `list[dict]` 的别名（`list` 方法名会遮蔽内建 `list[...]`，`bots.py` 同一处教训） |
| `_fail` | 46 | 构造 `FrameError` |
| `_flags(config)` | 50 | 页面 `#agent-flags` 的扁平字符串列表 |
| `AgentsService.__init__` | 63 | 注入 `ProviderConfig`（测试传固定配置，不读环境） |
| `AgentsService.list` | 78 | 回 `[{agentKind, command, available}]` |
| `AgentsService.capabilities` | 88 | 判 `agentKind` → 判 `target` → 判凭据 → 回载荷 |
| `_require_channel` | 110 | 缺 / 非字符串 / 非 `native` → `INVALID_PARAMS` |

## 3. 关键决策与理由

**1. 帧名与载荷字段不动。** A01 的范围不含 UI；页面（`web/assets.py`）问的是同一对方法、读的是
同一组键。换字段会让 A01 悄悄变成前端改动，也会让 A01 的 diff 里混进 UI 变更。

**2. `available` 不再等于「可执行文件在 PATH 上」。** 原生 runtime 没有外部可执行文件，可观测的
事实变成「provider 凭据配好了没有」。缺凭据时 `list` 报 `available: false`、`capabilities` 抛
`ADAPTER_UNAVAILABLE`——都是页面已有文案的码。

**3. `capabilities` 不再有超时分支。** 没有握手就没有 30 秒等待，`elapsedMs` 是真实（微秒级）
耗时；`ADAPTER_TIMEOUT` 不再是这个面板的答案（沿用会撒谎）。

**4. `target` 仍是 `NOT_SUPPORTED`（S9 D5）。** 帧里指定可执行文件等于任意代码执行；原生 runtime
下这条门更该守（A01 D7）。

## 4. 修改须知

- 本模块不碰 fastapi、不 import `web/`，与其它 L3 handler 同款（`gate-layers.py` 有登记）。
- 加通道 = 往 `NATIVE_AGENT_KIND` 之外加数据并同步页面契约；不要在 `capabilities` 里加 `if`。
- 这里**不许**读 secret 本身：只读 `ProviderConfig.available`（组合根已经决定好）。

## 5. 测试

| 文件 | 覆盖 |
|---|---|
| `tests/test_agents_native.py` | 通道载荷、缺凭据码、`agentKind` 三条非法输入、`target` 拒绝 |
| `tests/test_a01_no_acp.py` | boot 后 `sys.modules` 无 ACP、`agent/` 包不存在 |
