# `run_spec.py` — kernel ⇄ 原生 runtime 的接缝（A01，L1 纯数据）

> 上游：[03 模块索引](README.md) · 相关：[runner](runner.md) · [orchestrator](orchestrator.md) ·
> 设计：[16 §1](../../design/16-runtime-design.md) · 规格：[A01](../../design/issues/A01-acp-removal.md)

## 1. 职责

A01 删掉了 ACP 会话工厂：内核不再「起一个子进程、和它说话」，而是把一次任务交给进程内的
`LoopRuntime`。本模块是两边相遇的**词汇表**——纯数据 + 三个 Protocol，没有任何 IO：

| 类型 | 是什么 |
|---|---|
| `RunSpec` | kernel 对一次 run 的完整描述：`run_id` / `thread_id` / `bot_id` / `workspace` / `prompt` / **存储的** `provider`+`model` / `permission` / `approval_mode` |
| `RunOutcome` | 会话把事件流折成的结果：闭集 `stop_reason`（`end_turn｜cancelled｜error`）+ `text` + `error_code` + 完整事件流 |
| `AgentSession` | 一次 run 的句柄：`prompt()`（阻塞到终态）/ `cancel()`（跨线程）/ `close()`（幂等） |
| `SessionFactory` | 注入给 `Orchestrator` 的工厂：`RunSpec → AgentSession`；生产实现是 `runner.NativeSessionFactory` |
| `RunStartError` | 预检失败（缺适配器 / 缺凭据 / 没有模型 id），带 07 §1.3 的既有码 |
| `unconfigured_session` | 没有注入工厂时的 fail-closed 默认值（不联网、不起进程） |

## 2. 符号表（159 行）

| 符号 | 行 | 做什么 |
|---|---|---|
| `END_TURN` / `CANCELLED` / `ERROR` | 27-29 | 会话结果的闭集；`RunOutcome` 构造时拒绝其它值 |
| `STOP_REASONS` | 30 | 上面三个的元组（orchestrator 只映射这三种） |
| `RunSpec` | 34 | 冻结的 run 描述（`stored_provider`/`stored_model` 是**存储值**，由组合根解析） |
| `RunOutcome` | 61 | 冻结的结果 + `__post_init__` 的闭集校验（error 必须带码） |
| `AgentSession` | 82 | `prompt` / `cancel` / `close` 的 Protocol |
| `SessionFactory` | 103 | `__call__(spec) -> AgentSession` 的 Protocol |
| `RunStartError` | 109 | 带 `code` + `message` 的预检异常（07 §1.3 既有码） |
| `_UnconfiguredSession` | 122 | 默认工厂的实现：`prompt()` 抛 `ADAPTER_UNAVAILABLE` |
| `unconfigured_session` | 142 | 默认 `SessionFactory`（测试里直接建 `Orchestrator` 时不联网） |
| `events_of` | 147 | `RunOutcome` → 事件流的只读助手 |

## 3. 关键决策与理由

**1. 为什么不让 `orchestrator.py` 直接 import `LoopRuntime`。** orchestrator 是 L3 workflow
handler，章程是「只向下、不 import 同层 handler」，而 runtime 的装配（provider 凭据、工具注册表、
审批门、审计）是组合根的活。一个纯数据接缝让两边各自可测：orchestrator 用假会话测调度/状态机，
`runner` 用假 provider 测 runtime 装配。

**2. `stop_reason` 是闭集，不是自由字符串。** ACP 时代 `stopReason` 是外部进程给的字符串，
orchestrator 必须自己 fail-closed 映射未知值（S10 D9）。现在接缝在本仓库里，表外的值**构造不出来**
（`RunOutcome.__post_init__` 抛 `ValueError`），比运行时兜底更强；orchestrator 仍保留一条
「拿到表外对象 → failed+INTERNAL」的兜底（防御注入的会话）。

**3. `RunSpec` 带的是**存储值**，不是解析结果。** D04a 的 `provider_for_new_run` 规则（`acp-legacy`
是历史值）属于组合根，不属于 kernel：kernel 只如实转交 `bots` 行的两列，解析与失败码在
`runner.ProviderConfig.model_for_new_run` 一处完成（A01 D5）。

## 4. 修改须知

- 给 `RunSpec` 加字段 = 改 kernel 与组合根之间的契约：同步改 `Orchestrator._run_spec`、
  `runner.NativeSessionFactory`，并在 A01 类规格里记一条裁决。
- 本模块禁止 import 任何上层（`scripts/gate-layers.py` 用 `_RUN_SPEC_FORBIDDEN`，与 runtime 纯文件
  同一份事实源）。
- 不要在这里做 provider 解析或读环境变量：那是 `runner.py` 的职责。

## 5. 测试

| 文件 | 覆盖 |
|---|---|
| `tests/test_dispatch.py` | 假工厂收到的 `RunSpec`（工作区/run_id/权限/审批模式/存储值）、表外结果 fail-closed |
| `tests/test_runner.py` | `RunOutcome` 闭集校验、`provider_for_new_run` 消费 |
