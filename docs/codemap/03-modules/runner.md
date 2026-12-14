# `runner.py` — 原生 runtime 的组合根（A01，L2）

> 上游：[03 模块索引](README.md) · 相关：[run-spec](run-spec.md) · [runtime](runtime.md) ·
> [orchestrator](orchestrator.md) · 设计：[16 §1–§4](../../design/16-runtime-design.md) ·
> 规格：[A01](../../design/issues/A01-acp-removal.md)

## 1. 职责

A01 把「派活」从 **ACP 子进程**换成**进程内的 `LoopRuntime`**。本模块就是那次替换的装配点：
给定一个 `RunSpec`，它解析 provider、构造该 run 的 `RunRequest`、把 R04 的 `ToolRegistry`、
R05 的 `RuleApprovalGate`/`InMemoryApprovalPark` 与审计接缝接上，然后把 runtime 的异步事件流
折成 kernel 的同步 `RunOutcome`。

| 关心的事 | 落在哪 |
|---|---|
| provider / 凭据配置 | `ProviderConfig`（环境变量；**boot 不需要 key**）、`build_provider` |
| 历史 bot 的 provider 迁移 | `ProviderConfig.model_for_new_run` → D04a `provider_for_new_run` |
| 权限 × 审批模式 → R05 策略 | `policy_for`（表驱动，A01 D3） |
| 每个 run 的工具面 | `ToolRegistry(worktree, audit=RunAudit, max_output_bytes=limits…)` |
| 审批闸 + parking | `RuleApprovalGate(resolver=approval_path_resolver(workspace))` + `InMemoryApprovalPark` |
| 审计 | `RunAudit`：内存条目 + 既有 `audit.jsonl`（`source="runtime"`） |
| 异步 ↔ 线程 | `NativeSession.prompt()` 在 worker 线程里 `asyncio.run`；`cancel()` 走 `call_soon_threadsafe` |
| 终态映射 | `_outcome_from_terminal`（恰好一个 terminal；未知 → failed+INTERNAL） |

## 2. 符号表（553 行）

| 符号 | 行 | 做什么 |
|---|---|---|
| `API_KEY_FALLBACKS` | 101 | `DEEPSEEK_API_KEY` → `OPENAI_API_KEY`（顺序事实源） |
| `ENV_KEY_NAMES` | 104 | 能供密钥的变量名（按解析顺序）——U24 把它报给 `provider.list`，页面不写第二份名单 |
| `SUPPORTED_PROVIDERS` | 112 | 本刀只接了 `openai_chat`（R02 §7 的另外两个是登记缺口） |
| `DEFAULT_LIMITS` | 115 | 每 run 硬停：12 轮 / 100k token / 600s / 64 KiB 工具输出 |
| `DEFAULT_APPROVAL_TIMEOUT_SECONDS` | 122 | 120s：没有消费者回答 `ask` 时 run 以 cancelled 收场 |
| `NATIVE_CAPABILITIES` | 125 | 工具面承诺（tools=True；其余诚实为 False） |
| `ProviderConfig` | 136 | 冻结配置；`api_key` 是 `repr=False`（秘密不因日志泄漏） |
| `ProviderConfig.from_env` | 152 | 读环境、空白值回退默认；**从不要求 key** |
| `ProviderConfig.available` | 176 | 当前适配器所需的条件是否齐（页面 `agent.list` 用它） |
| `ProviderConfig.model_for_new_run` | 185 | `(provider, model)` 解析：`acp-legacy`/`NULL` → 配置的原生 provider |
| `build_provider` | 198 | 唯一 wire adapter 的构造；缺 key/非法 base_url/未知 provider → `RunStartError` |
| `MSG_APPROVAL_RULES_INVALID` | 259 | U28：坏盘上 `approvalRules` 使 run 在发出事件之前失败（码 `INVALID_PARAMS`）的静态文案 | `NativeSession._custom_rules`、`api/native_runs._custom_rules` |
| `_approval_rule_for` | 262 | U28：一条 `ApprovalRuleSpec` → R05 `ApprovalRule`（allow→always_allow、ask→require_approval、其余 deny） | `policy_for` |
| `policy_for` | 280 | D3 真值表 + **U28 组合顺序**（first match wins）：L0 梯子拒绝 → 自定义 deny → 自定义 ask → 带 `commandPattern` 的 allow → 内置放行 → 不带 `commandPattern` 的 allow → 网络地板 / 模式默认；未知权限仍 `never` 且不应用自定义规则 |
| `limits_for` | 343 | 预留 per-Bot override 的签名（本刀用 `DEFAULT_LIMITS`） |
| `RunAudit` | 362 | R04 `AuditSink`：内存条目 + `audit.jsonl` 行；`record_denial` 覆盖 gate 拒绝 |
| `NativeSession` | 468 | 一次 run 的适配器：构造 seams、驱动 `LoopRuntime`、折终态、跨线程取消；U28：`approval_rules` 闭包在**每次 run**读当前规则，坏值 → `RunStartError(INVALID_PARAMS)` |
| `NativeSession.prompt` | 512 | 无 `cancel` 时 `asyncio.run(_drive())`；`RunStartError` → error outcome |
| `NativeSession.cancel` | 524 | 置标志 + `loop.call_soon_threadsafe(runtime.abort(run_id))` |
| `NativeSessionFactory` | 638 | `SessionFactory` 的生产实现；`provider_factory` 是测试/验收接缝；U28：`approval_rules` 原样传给每个 session（`api/app.py` 注入） |
| `ENV_PROVIDER` / `ENV_MODEL` / `ENV_BASE_URL` / `ENV_API_KEY` | 88-91 | 配置占位符（settings 表落地前的读法） |
| `APPROVAL_MODES` / `PERMISSIONS` | 246/248 | 两个闭集（表外值 fail-closed） |
| `WRITE_TOOLS` / `PUSH_ORIGIN_PATTERN` | 250/254 | L0 的写面；L2 的「显式 push origin」允许 |

## 3. 关键决策与理由

**1. provider 在 run 时构造，不在 boot 时。** doc 16 §4 说凭据由调用方在调用时解析；A01 的验收
要求「没有 key 应用也能起」——把 `OpenAIChatConfig` 的校验放到 `prompt()` 里，boot 只是读配置。
缺 key 的失败码是 `ADAPTER_UNAVAILABLE`（07 §1.3 既有），不是新增码。

**2. `permission` 与 `approval_mode` 是两个正交输入。** 权限是**授权上限**（L0 永远不能写），
审批模式是**怎么执行授权内的动作**（`auto` 直接跑、`ask` 停等、`never` 拒绝）。所以 L1 的写工具
在 `auto` 里允许、在 `ask` 里 park、在 `never` 里 deny；L2 的 `git push origin` 是一条**显式
command 允许**，按 R05 A6 它必须排在兜底 `exec.run` 允许之前（否则网络地板会把兜底允许压回 deny）。

**3. 审计只写真实发生的事实。** 执行过的工具由 R04 registry 调 `RunAudit.record`（ALLOW/error→
DENY），gate 拒绝的工具只有 `tool.done(denied)` 事件可观察，由 `record_denial` 补记。`audit.jsonl`
是 S16 起就存在的真实持久面；DB 的 `audit_log`/`approvals` 表是 R06/R08 的活，本刀不假装它存在
（A01 D7 / §7 的 follow-up）。

**U28（自定义审批规则）：`policy_for` 的第三个参数是 settings 里的规则。** 顺序就是优先级
（详见 [U28](../../design/issues/U28-custom-approval-rules.md) D2 与 `07-api-contract.md` §4.14.9）：
`builtin_deny`（L0 梯子）→ `custom_deny` → `custom_ask` → `explicit_allow`（带 `commandPattern`
的自定义 allow）→ `builtin_allow`（L2 push-origin、`auto` 的 fs/exec）→ `blanket_allow`（其余
自定义 allow）→ 网络地板 / 模式默认。自定义 allow 永远排在内置拒绝之后；自定义 deny / ask 排在
内置放行之前；只有显式 `commandPattern` 的 allow 能开网络；未知 permission 仍 `never` 且**不加**
自定义规则。规则来自注入的 `approval_rules: Callable[[], tuple[ApprovalRuleSpec, ...]]`，在
`NativeSession._drive` 每次 run 调一次（`NativeSessionFactory` 透传，`api/app.py` 用读
`SettingsStore.read()` 的闭包）；坏盘值转成 `RunStartError("INVALID_PARAMS", MSG_APPROVAL_RULES_INVALID)`。

**4. 会话是线程内的一次 `asyncio.run`。** kernel 是线程模型（一任务一 worker），runtime 是 async；
适配器在 worker 线程里自建事件循环，因此 `cancel()` 必须经 `call_soon_threadsafe` 把 abort 投递
回那个循环。取消发生在 `prompt()` 之前时直接返回 cancelled——R03 的 run 还没注册，abort 无处可投。

**5. 终态映射 fail-closed。** `run.done` 只有 `reason=="stop"` 算 `end_turn`；其它 done 原因
（max_turns/max_tokens/wall_clock）意味着任务没做完 → `failed`+`INTERNAL`；`provider_network`
→ `ADAPTER_UNAVAILABLE`，其余 provider 错误 → `INTERNAL`（07 的码表本刀不扩，见 A01 D5）。

## 4. 修改须知

- 加一类 provider：改 `SUPPORTED_PROVIDERS` + `build_provider`，并把能力位从配置里取，不要写死。
- 改 `policy_for` = 改安全边界：同步改 `tests/test_runner.py::test_policy_table` 与 A01 spec 的 D3 表。
- U28 起 `policy_for` 还接收 `custom_rules`：改顺序 = 改安全边界，同步改
  `tests/test_u28_approval_rules.py::test_custom_rules_precedence_document` 与 U28 反向注入 #1/#3。
- 本模块不许 import `api.*` / `web` / `orchestrator` / `candidates` / `diagnostics`（`gate-layers.py`
  用 `_RUNNER_FORBIDDEN`）；它被 `api/app.py` 装配，反向 import 会造环。
- `state_paths.append_audit` 的失败只记 warning、不让 run 失败（审计文件是应用现状面，不是契约面）。

## 5. 测试

| 文件 | 覆盖 |
|---|---|
| `tests/test_runner.py` | 配置/迁移/策略表、FakeProvider 端到端事件流、工具执行与拒绝、park 超时、审计（含文件失败）、取消、缺 executor/park 的 fail-closed、kernel dispatch 走原生会话 |
| `tests/test_a01_no_acp.py` | 运行路径无 ACP import / boot 不加载 ACP / 无凭据可 boot |
| `tests/test_agents_native.py` | `agent.list` / `agent.capabilities` 的原生答案 |
| `tests/test_reverse_checks.py` | A01 #1（ACP 被 import 回运行路径）/ #2（`acp-legacy` 被当活路径）两条注入 |
| `tests/test_u28_approval_rules.py` | U28：`policy_for` 的 6 条优先级后果、`NativeSession` 每次 run 读规则（含坏盘值 `INVALID_PARAMS`） |
