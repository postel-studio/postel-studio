# U21a · 轨迹底座：`run_inputs`（schema v14）+ 记录器 + `trajectory.list/get`

- **里程碑** M5 · **切片** U21a（内核；界面是 U21b） · **Issue** [#145](https://github.com/postel-studio/postel-studio/issues/145)
- **基线** `main = b69d4d4c1`（`0.4.3`，schema v13） · **分支** `feat/u21a-trajectory`
- **上游**：M5-release（`docs/m5-plan` 分支）§7 第 1 行；[18-schema-v8](../18-schema-v8.md) §3/§6（迁移纪律）；[D09](D09-bot-roles.md) §6（v12 是最近的一步迁移模板）；[V09](V09-workspace-plan.md) §11.2（v13）；[07-api-contract](../07-api-contract.md) §1.2/§1.3
- **下游**：U21b（页面 + JSONL 导出 + `thinking` 可见）读本切片的两帧；U05-S20 的审批卡可能复用 `trajectory.get` 的步骤列。
- **写范围**：`storage/ domain/ api/` + 契约文档 + 测试。**不碰** `web/**`、`remote/**`。

## 0. 为什么要这个底座

按 `b69d4d4c1` 的实测（数出来的，不是概括）：

| 事实 | 位置 |
|---|---|
| `events` 表存了模型**说过**的东西：`text.delta` 2748 行、`thinking.delta` 1304 行、`tool.*`、`ask`、`usage` | `events` 全表统计 |
| 一次运行**看到**的东西——`_system_prompt`（charter + 静态框）、历史切片、工具清单、解析出的端点与限额——在 `_spec_for` / `NativeRunFactory.build` 里**算完就丢** | `api/runs.py::_spec_for`、`api/native_runs.py::build` |
| `runs` 行只有 `provider`/`model`（U16 的 `record_model` 写的），**没有**提示词、工具、端点、审批策略 | `storage/db.py` v10 的 `runs` |

所以今天能看一场对话，却答不了「它**为什么**这么答」。用户要的是 DSH 式的**轨迹**：按 Bot
可导出、够分析用。群聊/仓库会话的消息也是**这个 Bot 轨迹的输入**（`_history(thread_id)` 本来
就按线程取，不区分 `bot|group|repo`），这一点不需要新代码，但要在契约里写明。

## 1. 存什么：`run_inputs`（一行一 run，只写一次）

```sql
CREATE TABLE run_inputs (
    run_id        TEXT PRIMARY KEY REFERENCES runs(run_id) ON DELETE CASCADE,
    snapshot_json TEXT NOT NULL,
    created_at    REAL NOT NULL
)
```

- **一 run 一行**：`run_id` 就是主键；写完不再改（`INSERT … ON CONFLICT DO NOTHING`），
  没有 UPDATE 路径。
- **`runs` 一个字不动**：不加列、不重建。v14 只加这一张表，因为"运行看到什么"是一次性快照，
  与可变的运行状态是两种生命周期；塞进 `runs` 会让每一次状态迁移都可能顺手改掉证据。
- **`ON DELETE CASCADE`**：删 run 的路径（今天没有，将来有）不会留下孤儿行。反方向不成立：
  删掉快照不会删除 run（没有反向触发器）。

### 1.1 快照的字段（`snapshot_json` 的形状）

```jsonc
{
  "system_prompt": "You are <name>, a Postel Studio Bot. …\n\n<charter.md 全文>",
  "history": {"count": 3, "chars": 1180},          // 实际送进模型的那份（已过滤空消息）
  "tools": [{"name": "fs.read", "schema_bytes": 412}, …],
  "provider": "openai_chat",                        // 记进 runs.provider 的那个身份
  "protocol": "openai_chat",                        // 适配器要说的协议（两者今天相等）
  "model": "gpt-4o",
  "base_url_host": "https://api.example.com/v1",    // scheme+host+path，无 query/userinfo
  "reasoning_effort": "high",                       // 没解析到就是 null
  "limits": {
    "max_turns": 50,
    "max_tokens": 100000,
    "max_wall_seconds": 600.0,
    "max_tool_output_bytes": 1048576
  },
  "approval_policy": {                              // R05 真正收到的策略，不是模式字符串
    "mode": "ask",
    "rules": [{"tool": "exec.run", "category": null, "path_glob": null,
               "command_pattern": null, "effect": "require_approval"}]
  },
  "workspace": {"path": "~/.postel/bots/…", "branch": "memory", "worktree_id": null},
  "bot": {"botId": "bot_…", "name": "builder", "role": "worker", "permission": "L1"},
  "created_at": 1767000000.123
}
```

规则：

- **键序固定、内容确定**：`json.dumps(..., ensure_ascii=False, sort_keys=True, separators=(",", ":"))`，
  同一个输入产生逐字节相同的快照（测试可断言）。
- `tools` 按 `ToolRegistry.descriptors()` 的稳定顺序；`schema_bytes` 是 `input_schema` 按同一
  序列化规则的 UTF-8 字节数——**只存尺寸，不存 schema 正文**（见 §2）。
- `history.chars` 是实际消息正文的字符数之和（不重复计算被过滤掉的空消息）。
- `workspace.path` 是这次运行真正站着的地方；`worktree_id` 为 `null` 表示记忆目录。
- `bot` 的四个字段来自解析后的身份：`permission` 是**生效**级别（V09 之后是
  `min(阶梯, 仓库授权)`），不是 Bot 行上的原值。

### 1.2 写在哪、什么时候写

- 组装点：`api/native_runs.py::NativeRunFactory.build`。它是**唯一**同时知道解析后的
  provider/protocol/model/base_url/reasoning_effort、实际 `RunRequest`（system_prompt、messages、
  tools、limits、approval_policy、workspace）的地方。U16 的 `record_model` 已经证明这个接缝的
  形状，本切片照抄：注入一个 `record_input: Callable[[str, str], None]`，`api/app.py` 接
  `protocol_store.record_run_input`。
- 顺序：provider 建好、registry 建好、`request` 组装好之后，**在返回之前**写一次。一个连
  provider 都建不起来的运行（`ADAPTER_UNAVAILABLE`）**没有快照**——没有请求被发出，没有可解释
  的"它看到了什么"；它的轨迹是 `input: null` + 一条 `run.error`。
- 写失败不等于运行失败：未知 `run_id` 是 no-op（与 `set_run_model` 同一条纪律）。真正的库错误
  照常抛出——**不能**把"证据写丢了"伪装成成功。

## 2. 故意**不**存什么

| 不存 | 为什么 |
|---|---|
| 每次 HTTP 调用的请求/响应正文 | 那是传输层日志，不是"运行看到了什么"；存了会把轨迹变成一份可能含提示词注入的原文副本，且体积无界。轨迹的 `steps` 保留事件（模型输出、工具入参/结果、usage），足够回答"为什么"。 |
| API key / `Authorization` 头 | 快照里根本没有这个字段；`ResolvedProvider.api_key` 被刻意排除。函数只接收 `base_url`，不接收 key。 |
| 带 query 的完整 `base_url` | 有些兼容端点把 `?api-version=`、甚至临时 token 放在 query 里。`base_url_host` 先过 `security.redact.redact_url`（掉 userinfo、把凭据参数变 `***`），再用 `urlsplit` 只保留 `scheme://host[:port]/path`，query/fragment 整段丢弃。 |
| 提供商原始响应 JSON / SSE 分片 | 与"每次 HTTP 正文"同一理由；且各家字段不同，存下来是一条无法归一化的尾巴。 |
| 工具 JSON Schema 全文 | 13 个原生工具的 schema 是**代码里的常量**（`runtime/tools/*`），按名字 + 字节数即可定位；存全文只会让每个 run 重复几 KB，且 schema 一变历史快照就与代码对不上（快照应记录"当时发了多大的描述"，不是"当时的 schema 原文"）。 |
| 其他 Bot 的轨迹 / 全局运行史 | `trajectory.list` 按 `botId` 限定；没有"全库轨迹"帧。 |

## 3. 截断规则（256 KiB，带显式标记）

- **上限**：序列化后的 UTF-8 字节数 ≤ **262 144**（256 KiB）。
- **先截 `system_prompt`**：它是最可能无界的字段（charter 是用户写的文件）。按字符二分，找到
  能塞进上限的最长前缀；**不做字符集猜测**（`ensure_ascii=False` 下 `str` 切片是安全的，
  截断点永远不会落在半个标量上）。
- **标记**：一旦截断，快照里出现 `"truncated": ["system_prompt"]`。这是**显式**的：一个悄悄
  说自己完整的快照比一个承认被截断的快照更糟——分析者会把"模型没看到 charter 后半段"误读成
  "charter 就这么多"。
- **兜底**：截光 `system_prompt` 后仍然超限（结构上不可能：其余字段全部有界），才把 `tools`
  清成 `[]` 并把 `"tools"` 加进 `truncated`；再超限就抛错，绝不写一条"看起来完整"的假快照。
- 未截断时**没有** `truncated` 键——契约是"出现即被截"，不是"永远有个空数组"。

## 4. 读帧（新增、只读；没有任何写路径）

### 4.1 `trajectory.list {botId, limit?, cursor?}`

```jsonc
{
  "runs": [
    {"runId": "run_…", "threadId": "thr_…", "threadKind": "bot",
     "state": "done", "startedAt": 1767000000.1, "provider": "openai_chat",
     "model": "gpt-4o", "promptTokens": 120, "completionTokens": 45, "cachedTokens": 0,
     "stepCount": 18}
  ],
  "nextCursor": "dTIxYQ…"      // null = 没有下一页
}
```

- **最新在前**：按 `(runs.created_at DESC, runs.run_id DESC)`。用 `created_at` 而不是
  `started_at`：`started_at` 可空（排队中被取消的 run），而分页键不能可空。
- `threadKind` 来自 `threads.kind`（`bot|group|repo`）——群聊/仓库会话的 run 也是这个 Bot 的
  轨迹，页面据此分组。
- `promptTokens`/`completionTokens`/`cachedTokens` 是该 run `usage` 行的**求和**（与
  `run.status` 同源，没有 usage 行就是 0）。
- `stepCount` = `trajectory.get` 会返回的 `steps` 长度：持久化事件数 + `turn.done` 数 +
  （有快照时 1）。它是**派生**值，不落库。
- `limit` 缺省 50、上限 100（`07 §4.14.1` 的通用分页 cap）；`limit=0`/`>100` 是
  `INVALID_PARAMS`。
- 未知 `botId` → `INVALID_PARAMS`（07 §1.2 的"未知 id"规则，不返回空数组假装这个 Bot 没跑过）。

### 4.2 `trajectory.get {runId}`

```jsonc
{
  "runId": "run_…", "botId": "bot_…", "threadId": "thr_…", "state": "done",
  "input": { …§1.1 的快照… },       // 老 run 没有 run_inputs 行 → null，绝不编造
  "steps": [
    {"seq": null, "at": 1767000000.1, "type": "model.request", "synthetic": true,
     "payload": {"provider": "openai_chat", "model": "gpt-4o",
                 "toolCount": 13, "historyCount": 3}},
    {"seq": 1, "at": 1767000000.2, "type": "run.started",
     "payload": {"type": "run.started", "run_id": "run_…", "thread_id": "thr_…", …}},
    {"seq": 2, "at": 1767000000.3, "type": "thinking.delta",
     "payload": {"type": "thinking.delta", "delta": "…"}},
    …
    {"seq": 9, "at": 1767000001.0, "type": "turn.done",
     "payload": {"type": "turn.done", "index": 0, "finish_reason": "stop", "usage": {…}}},
    {"seq": null, "at": 1767000001.0, "type": "model.response", "synthetic": true,
     "payload": {"turn": 0, "completionChars": 210, "finishReason": "stop",
                 "usage": {"promptTokens": 120, "completionTokens": 45, "cachedTokens": 0}}}
  ]
}
```

- `steps` = **持久化的 `events` 行**（按 `seq` 升序，payload 原样回放，不重编码）+ **两种合成步骤**。
  合成步骤带 `"synthetic": true` 且 `seq: null`：它们没有行号，因为**根本没有行**——
  把推断出来的东西伪装成持久化事件正是本切片要避免的那类谎。
- `model.request`：只在有快照时出现，位置在最前（它是这次运行的**输入**）；值是快照的投影
  （provider/model/toolCount/historyCount）。
- `model.response`：每个 `turn.done` 之后一个，指同一 `at`；`completionChars` 是该轮
  `turn.started → turn.done` 之间 `text.delta` 的字符数（不含 `thinking.delta`），
  `usage` 取自 `turn.done.usage`（没有就是 `null`，不是 0）。
- **`thinking` 就是自己的步骤种类**：`thinking.delta` 事件原样出现在 `steps` 里，`type` 为
  `"thinking.delta"`，`payload.delta` 是那段推理。U21b 直接渲染，不需要第二个读帧。
- 未知 `runId` → `INVALID_PARAMS`（不是 `null`：一个不存在的 run 与一个存在但没有输入的 run
  是两件事，后者才答 `input: null`）。

## 5. 两个必须做的决定

### D1 — 快照在 `NativeRunFactory.build` 里写，而不是在 `RunsService._spec_for` 里写

`_spec_for` 知道 Bot、历史、charter 和 workspace，但**不知道**最终解析到哪个端点、协议、推理
档位，也不知道 `ToolRegistry` 实际给出什么（那是 `build` 里才建出来的）。反过来，`build` 是
`RunRequest` 的组装点，`request` 的每个字段就是"模型看到的东西"——快照只需要投影 `request` +
resolved 的身份。在 `_spec_for` 写会得到一个**看起来**完整、实际缺了三个解析结果的快照：
最糟的一种错误，因为分析者无法从快照本身看出它缺了什么。

代价：`RunSpec` 需要带 `bot_role`（`_spec_for` 是唯一知道 `bot.role` 的地方）。这是给纯数据
对象加一个带默认值的字段，不改变任何既有构造点。

### D2 — cursor 用 **keyset**（`created_at, run_id`），响应形状照 `repo.commits`

`repo.commits` 的响应形状是 `{commits: [...], nextCursor: null|string}`，cursor 是**不透明**
的 base64url，非法 cursor 是 `INVALID_PARAMS`。本帧照抄这个**形状**（`{runs, nextCursor}`）——
返回值不能是裸数组，否则没法携带 cursor。

但**分片语义**取 `task.list` 的 keyset 而不是 offset：轨迹表是**活**的（新的 run 一直落在头部），
offset 分页会让第二页重复第一页的行。cursor 里带 `botId`（绑定查询：拿 A 的 cursor 查 B 是
`INVALID_PARAMS`，不会静默给一个错误窗口）+ 上一页最后一行的 `(created_at, run_id)`。

## 6. schema v14（append-only）

### 6.1 这一步

- `SCHEMA_VERSION = 14`；`_MIGRATIONS[13] = _migrate_to_v14`；v1–v13 一个字符不改。
- 只 `CREATE TABLE run_inputs`，不重建任何表、不加任何列、不删任何索引。
- 纪律逐条照 v11/v12/v13：写前备份 `<state.db>.v13.bak`（first-run-wins、原子、`0600`、
  没有用户数据就不写）、自管 `BEGIN IMMEDIATE` / `COMMIT` / `ROLLBACK`、**对象级可重入**
  后置条件（表 + 三列 + 指向 `runs` 的外键都在 ⇒ 完成）、`PRAGMA foreign_key_check` 与父表
  存在性两道校验、成功后恰好一条 `audit_log`（`schema.migrate.v14`，subject `v13->v14`）。

### 6.2 验收

一条真的 v13 库（用**已发布的迁移代码** `_MIGRATIONS[:13]` 重放出来，再按真实形状种行、
戳 `user_version=13`）升级后：`user_version=14`、历史行一行不少、`run_inputs` 可读写、
`.v13.bak` 存在且有 sha256、重开不再写第二条报告、SIGKILL 窗口（表已建、版本仍旧）可重入、
干净安装直接是 v14 且没有 `.bak`。

## 7. 协议契约与一致性

- `07-api-contract.md` 加 **§4.16**：两张帧的表 + 载荷 + 错误码（`INVALID_PARAMS`，无新码）。
- `tests/protocol_cases.py` 加两个 valid case（`trajectory.list` 带 limit=1 拿 cursor 再续一页、
  `trajectory.get`）和一个 refusal（未知 runId）；`tests/test_protocol_conformance.py` 的
  "路由表最后一行"断言随新组一起更新。
- 没有新 topic、没有新事件：本切片**只读**，不发布任何东西。

## 8. 明确不做（留给 U21b / 以后）

- 页面、JSONL 导出、`thinking` 的渲染样式。
- 轨迹保留策略/清理（`run_inputs` 随 run 级联，今天没有删 run 的路径）。
- 每次调用的 HTTP 正文、提供商原始响应、工具 schema 全文（§2）。
- 跨 Bot 的全局轨迹、按仓库作用域的轨迹。

## 9. 开放问题

1. `trajectory.list` 的 `stepCount` 是否该把合成步骤算进去？本切片**算**了（等于
   `len(steps)`），因为页面上"几步"和点开后的条数不一致会被当成 bug。若 U21b 只想显示持久化
   事件数，改的是投影而不是存储。
2. `model.response` 的 `completionChars` 用字符而不是 token：token 只有提供商侧知道，而
   `usage` 已经是提供商给的数；混用两种单位会让"这一步产出多少"不可比。