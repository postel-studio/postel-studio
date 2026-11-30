# 02 · 架构

> 状态：讨论定稿 v1 · 2026-11-26（§1/§2/§3/§6 于 A03 更新为**原生 runtime**）
> 上游：[01-requirements.md](01-requirements.md)
> 通信契约见 [02b-protocol.md](02b-protocol.md)
>
> **A03 说明**：本文原稿把「内核 ↔ Agent」定为 ACP over stdio（外接 `opencode acp` 子进程）。
> A01 删除了那条线：现在一次任务在**本进程内**由 `runtime/loop.py` 的 `LoopRuntime` 执行，
> 装配在 `runner.py`（组合根）。历史裁决见 [A01](issues/A01-acp-removal.md) 与
> [12 §D16](12-rakazo-borrowing.md)；本文 §1/§2/§3/§6 已按现状改写。

---

## 1. 进程模型

```
┌────────────────────────────────────────────────┐
│ GUI（Web UI，后补 Tauri 壳）                     │
└───────────────┬────────────────────────────────┘
                │ WebSocket（gateway）
┌───────────────▼────────────────────────────────┐
│ 编排内核（常驻进程，单进程）                        │
│  · 仓库 / worktree / 候选变更 / 收件箱 / 权限      │
│  · 原生 runtime：LoopRuntime + provider 适配器     │
│    + ToolRegistry + 审批闸（同进程、同 worktree）  │
│  · 记忆空间（仓库外）                              │
└──────────────────┬─────────────────────────────┘
                   │ HTTPS（只有 provider 出网：runtime/openai_chat.py）
┌──────────────────▼─────────────────────────────┐
│ 模型 provider（OpenAI Chat Completions 兼容端点）  │
│ https://api.deepseek.com 等                      │
└────────────────────────────────────────────────┘
```

**为什么内核必须常驻独立进程**：GUI 只是内核的一个客户端，窗口一关 Bot 不能死。agent 虽然不再是
外部子进程（A01 之后 runtime 跑在内核里），这条仍然成立——GUI 关闭时任务、worktree 租约、事件流
都得继续；将来 CLI / 远程客户端接同一套接口。

> **没有 agent 子进程**：没有可拉起的 `opencode acp`，也没有握手。任务 = 一次 `RunSpec` →
> `NativeSession` → `LoopRuntime` run；工具在 `ToolRegistry` 里执行，审批由
> `RuleApprovalGate`/`InMemoryApprovalPark` 裁决（见 [runner 模块页](../codemap/03-modules/runner.md)）。

## 2. 模块划分（Cordis 风格）

内核按 Cordis 的 **Service / Context / 生命周期**组织：注册项属于某个 context，卸载即回收。

| 模块 | 公开 Service | 职责 | 依赖 |
|---|---|---|---|
| `repo` | `repo.bind`, `repo.list`, `repo.branches` | 本地仓库绑定与 git 只读访问 | git |
| `worktree` | `worktree.acquire`, `worktree.release`, `worktree.list` | 每 Bot 一个常驻 worktree + 串行队列 | repo |
| `agent` | `agent.list`, `agent.capabilities` | 通道可见性：一条 `native` 通道，答案来自配置（**不起进程**） | runner |
| `runtime` | （进程内，无 RPC） | 原生 runtime：turn loop / 工具 / 审批 / 会话与 transcript | 无（纯，依赖全部注入） |
| `runner` | （进程内，无 RPC） | 组合根：per-run 装配 provider / `ToolRegistry` / 审批闸 / 审计 | runtime |
| `task` | `task.dispatch`, `task.cancel`, `task.status` | 派活、状态机、触发源去重 | runner, worktree |
| `candidate` | `candidate.propose`, `candidate.push`, `candidate.review` | 候选变更与渐进出口 | worktree, repo |
| `memory` | `memory.charter`, `memory.experience`, `memory.injectContext` | 记忆四层与上下文注入 | — |
| `permission` | `permission.check` | 权限分级判定 | memory, candidate |
| `gitapi` | （可选）`push`, `pr.open` | 远端出口；第一版仅本仓库 | candidate |

**约束**：

- 模块之间只通过 Service 调用，不直接 import 彼此内部。
- 每个注册项持有 disposer，卸载模块时回收全部副作用。
- `agent` 的接口是**唯一**的接入抽象；内核不得出现 `if kind == "<某产品>"` 这类分支。
  原生 runtime 只有一条 provider 实现（`openai_chat`）：新增 provider 改
  `runner.SUPPORTED_PROVIDERS` + `build_provider`，不是往网关里加 if。

## 3. 统一 Bot 运行时接口

原生 runtime 对内核暴露的形状（权威定义在 doc [16 §1](16-runtime-design.md)，代码在
`runtime/contract.py` / `runtime/events.py`）：

```
run(RunRequest) -> AsyncIterator[AgentRuntimeEvent]:
    run.started / turn.started
    text.delta / thinking.delta / text.done
    tool.started / tool.done(state=ok|error|denied)   # 审批闸门的判定点
    ask / usage / checkpoint / subagent
    run.done(reason) | run.error(code)                # 恰好一个终态
abort(run_id) -> None                                 # 跨线程投递，不杀进程
```

- 能力位**必须来自真实配置**（`runner.NATIVE_CAPABILITIES` + `runtime/registry.py` 的
  `ModelDescriptor.capabilities`），不得在页面或网关里硬编码。
- 缺失能力必须显式出现在 `unsupported`，编排据此降级（例如 provider 不支持并行工具调用就串行发），
  而不是假装支持。
- kernel 与 runtime 之间只有 `run_spec.py` 的纯词汇（`RunSpec` / `RunOutcome` / `AgentSession` /
  `SessionFactory`）：orchestrator 不认识 provider，也不认识任何 agent 产品名。

## 4. 工作区隔离

**策略：每 Bot 常驻 worktree + 内部串行队列。** 同一 Bot 同时只能跑一个任务。

- worktree 从默认分支创建，路径 `~/.postel/worktrees/<repo-id>/<bot>/`。
- Agent 的 `cwd` 被强制为该 worktree。
- Agent 会话结束后必须检查（见 01 §6.5）：是否切了分支、是否有多余 commit、是否有越界写。
- 最终 commit 由内核在受控分支上做**唯一一次**。

## 5. 记忆与上下文注入

```
~/.postel/bots/<repo-id>/<bot>/
  charter.md        ① 宪法层（人编辑）
  memory/           ③ 经验层
  sessions/         ④ 短期层
```

② 规范层**不复制**：任务启动时从仓库实时读取 `AGENTS.md` / `README.md` 及各层 `AGENTS.md`，拼成分层上下文。

**注入可见性**：GUI 必须能展示本次任务注入了哪些上下文（来源文件 + 命中层级），这是可审计的前提。

**冲突规则**：仓库层优先；Bot 级只能加严；冲突即阻断。

## 6. 接入层

### 6.1 原生 runtime（A01 之后唯一的一条）

- **没有可拉起的 Agent 命令**：`agent/`（stdio JSON-RPC 客户端、握手、通道登记）已在 A01 删除。
- 一次 run 的装配在 `runner.py`：provider（`ProviderConfig.from_env` → `build_provider`）+
  `ToolRegistry`（root 到这次 run 的 worktree）+ `RuleApprovalGate`/`InMemoryApprovalPark` +
  `RunAudit`，然后交给 `LoopRuntime`。
- 终止语义：`run.done(reason="stop")` → `end_turn`；`max_turns`/`max_tokens`/`wall_clock` →
  `failed`+`INTERNAL`；`run.cancelled` → `cancelled`；`run.error` → `failed` + 07 §1.3 的既有码。
- provider 只支持 OpenAI Chat Completions 兼容协议（`runtime/openai_chat.py`，唯一的网络适配器）；
  Anthropic Messages / OpenAI Responses 仍是登记缺口（doc 16 §4）。

### 6.2 外接 Agent（历史路线，未落地）

- 原稿的两条外接通道——ACP stdio（`opencode acp`）与 Node PI 运行时（`pi-coding-agent` SDK）——
  都没有进入产品路径：ACP 线在 A01 被删除（[A01](issues/A01-acp-removal.md)），PI 线从未实现。
- 记录保留的原因：将来若要做「注册表式外接 Agent」，它必须重新走一遍**权限闸门在 `tool_call`
  处阻断**的验证；验证通过前不得在文档或 UI 里宣称已支持（01 §6.2 的原则不变）。

## 7. 数据落盘

| 数据 | 位置 | 说明 |
|---|---|---|
| 仓库绑定 / 任务 / 候选 | `state.db`（SQLite） | 只存绑定与元数据 |
| worktree | `~/.postel/worktrees/` | 真正的文件，人可直接查看 |
| Bot 记忆 | `~/.postel/bots/` | 与仓库完全分离 |
| 服务器地址 | `~/.postel/server.json` | 供客户端发现端口，权限 600 |
| 日志 | `~/.postel/logs/` | `kernel.log` / `doctor.log`，1 MiB × 3 轮转（S19） |

## 8. 范围外（MVP 不做）

- 自研 Agent 内核与模型；
- 远程沙箱实现（仅留接口）；
- 跨仓库 PR、合并；
- 多 Git 平台。

## 9. 已知技术债务与风险

| 项 | 说明 |
|---|---|
| Pi 上游变动 | 包已迁移 scope，API 面可能再变；必须钉版本并保留升级闸门 |
| 双运行时 | Node + 内核两套语言，构建与调试复杂度上升 |
| Agent 产出边界 | 模型只会「写完文件」，没有「我要提交了」的语义；提交与候选边界仍必须由内核兜底（原生 runtime 下这条不变，见 01 §6.5） |
| 单 provider | 只接了 OpenAI Chat Completions 兼容协议；换生态要新增适配器（doc 16 §4） |
| 拦截有效性 | `tool_call` 阻断需实测；无效则 PI 不得获得写权限 |