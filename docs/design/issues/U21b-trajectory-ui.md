# U21b · 轨迹界面 + JSONL 导出（`thinking` 第一次可见）

- **里程碑** M5 · **切片** U21b（界面；底座是 U21a） · **Issue** [#145](https://github.com/postel-studio/postel-studio/issues/145)
- **基线** `main = 222a21417`（schema **v14**） · **分支** `feat/u21b-trajectory-ui`
- **上游**：[M5-release](M5-release.md) §7；[U21a-trajectory](U21a-trajectory.md)（两帧的形状、`input: null`
  的含义、`thinking.delta` 是自己的步骤种类）；[22-ui-parity-checklist](../22-ui-parity-checklist.md) §20/§21
  （行怎么写：值有出处、失败说真话、颜色来自 token）；C13 之后页面由 `web/assets/` 拼出来
  （[assets](../../codemap/03-modules/assets.md)）
- **下游**：无（本条是轨迹线的最后一片）。
- **写范围**：**新增** `web/assets/trace.py`、扩展 `api/trajectory_rpc.py`、`web/assets/sections.py`（挂一段）；
  `web/assets/chat.py` **只加**第六个 tab、它的空 pane 和一个 `case`；`tests/`、`docs/`。
  **不碰** `api/runs.py`、`remote/**`、`storage/**`、`repo.py`、`submission.py`、`settings.py`。

## 0. 为什么要这一片

U21a 造好了底座，但**一个字都还没被人看见**。按 `b69d4d4c1` 的实测：

| 事实 | 数 | 今天的页面 |
|---|---|---|
| `text.delta` 事件 | 2 748 行 | 只显示**拼好的回答**（会话流），看不出分几片 |
| `thinking.delta` 事件 | 1 304 行 | **0 行可见**：产品里没有任何地方展示过推理 |
| `run_inputs` 快照 | 每 run 一行 | 只有 RPC，没有界面 |
| `tool.*` / `ask` / `usage` | 每个 run 若干 | 会话流里有工具卡/审批卡，但**没有按 run 归拢**的证据视图 |

所以这一片的验收不是"多一个页签"，而是三句话：**看得到它看到了什么**（`model.request`）、
**看得到它在想什么**（`thinking.delta`）、**看得到它做了多少**（工具/usage/步数），
而且这三句话都能**导出成一份能被脚本读的文件**。

## 1. 界面：Bot 右栏的第六个页签 `轨迹`

位置：`#bot-tabs` 里 `工作区 / 提交 / 记忆 / 例程 / 应用 / 设置` 之后追加 `轨迹`（`data-rtab="trace"`，
pane 为 `#rp-trace`）。**只加一个页签、一个空 pane、一个 `case`**——chat.py 里另外三个东西
（`addressedBots` / `updateRouteLabel` / `mentionCandidates`）正被 U23 重写，本片不碰。

布局（上下两段，都在同一个 `.rkb-pane` 里）：

```text
┌ 轨迹 ─────────────────────────────── [导出 JSONL] ┐
│ 回合                                               │
│  完成 · gpt-4o · 120+45 tok · 18 步 · 3 分钟前      │  ← 行（可点，选中高亮）
│  失败 · gpt-4o · 0 tok · 4 步 · 2 小时前            │
│  [载入更早的回合]                                   │  ← 只在 nextCursor 非 null 时出现
├ 这次运行看到了什么 ────────────────────────────────┤
│ provider openai_chat · model gpt-4o · 工具 13 · 历史 3 │  ← model.request（快照投影）
│ ▸ 第 1 轮                                          │  ← 每个 turn.started 一个分组
│   ▸ 思考（1 304 字）                                │  ← thinking.delta 合并成一行，默认收起
│   回答（前 200 字…） ▸                              │  ← text.delta 合并成一行
│   工具 fs.read ✓ · 第一行结果                       │
│   审批 允许执行 exec.run？ · 已允许                 │
│   用量 120 / 45 / 0                                 │
└───────────────────────────────────────────────────┘
```

三条硬约束：

1. **每个 step 一行，一种 kind 一种画法**（§2 的表）。不在表里的 kind **也要出现**，用它的
   `type` 当标题（§3）。
2. **数据只走帧**：`trajectory.list` / `trajectory.get` / `trajectory.export`。页面不拼流程、
   不猜步骤、不从会话流里偷内容。
3. **显隐只由属性决定**：收起/展开用原生 `<details>`/`<summary>`（浏览器给键盘与可访问性），
   JS 只写 `open`；没有第二份"展开状态"。

## 2. 每种 step kind 渲染成什么

`steps` 的来源是 U21a §4.2：**持久化事件原样回放** + 两种 `synthetic: true` 的合成步骤。

| `type` | 行标题 | 行内容 | 默认 | 数据出处 |
|---|---|---|---|---|
| `model.request`（合成） | `这次运行看到了什么` | provider / model / 工具数 / 历史条数 | 展开 | `payload.{provider,model,toolCount,historyCount}`（快照投影） |
| `model.response`（合成） | `第 N 轮回答` | 完成字符数 / `finishReason` / usage（无 usage 时显示 `—`） | 展开 | `payload.{turn,completionChars,finishReason,usage}` |
| `text.delta` 连续段 | `回答` | 拼起来的全文；收起时前 **200 字**，展开看全文；副标题写「N 片」 | 展开（截断 200 字） | `payload.delta` 顺序拼接；若同段里有 `text.done`，用它的 `text`（更可靠） |
| `thinking.delta` 连续段 | `思考` | 拼起来的推理全文，副标题写「N 片 · M 字」 | **收起** | `payload.delta` 顺序拼接 |
| `tool.started` | 工具名 + 状态 | 入参第一行（截 120 字） | 展开 | `payload.{name,state,input}` |
| `tool.done` | 工具名 + `✓`/`✗` | 结果第一行（`output` 优先，其次 `result`；截 120 字） | 展开 | `payload.{name,state,output,result}` |
| `tool.updated` | 工具名 + `进展` | `payload.output` 第一行 | 展开 | `payload.output` |
| `ask` | `审批` | 问题全文 + 工具 + `risk` + `approvalId` + **决定**（有就写 `已允许`/`已拒绝` + 人 + 时间，没有就写「还没有决定」） | 展开 | `payload.{question,tool,risk,approval_id}` + `step.approval`（§4） |
| `usage` | `用量` | prompt / completion / cached（有 cost 才显示） | 展开 | `payload.{prompt_tokens,completion_tokens,cached_tokens}` |
| `run.started` | `开始运行` | provider / model | 展开 | 通用渲染器（`type` + 载荷 JSON） |
| `turn.started` | 分组标题 `第 N 轮` | — | 展开 | `payload.index` |
| `turn.done` | `第 N 轮结束` | `finish_reason` | 展开 | 通用渲染器 |
| `checkpoint` / `subagent.*` / `run.done` / `run.error` / `run.cancelled` | 通用行 | `type` 当标题 + 载荷 JSON 首行 | 展开 | 通用渲染器 |
| **表外的任何 `type`** | **它的 `type` 原文** | 载荷 JSON 首行（`<pre>`，`textContent`） | 展开 | 通用渲染器（§3） |

`at` 不进每一行（一秒里几十行，时间戳是噪音）；分组标题上有相对时间。

## 3. 未知步骤：出现，不吞

通用渲染器 `trGenericRow(step)` 是本页的**兜底而不是例外**：

- 标题 = `String(step.type || "?")`（原样，不翻译、不美化）；
- 正文 = `JSON.stringify(step.payload)` 的首行（最多 400 字），全文进一个 `<pre>`；
- 行上带 `data-step-type`，`synthetic` 的步骤多一个 `合成` 徽章。

这条是**反向**要求：页面里**没有**一条"不认识就 `return` / `continue`"的路径。`TRACE_STEP_KINDS`
列出本页认识的 kind，`tests/test_u21b_trajectory.py` 把它和 Python 的
`postel_studio.runtime.events.EVENT_TYPES` + 两个合成 kind 对表——内核加一种事件而页面没表态，
测试就红（不是"加载时静默跳过"）。

## 4. `trajectory.get` 的一处增量：`ask` 的决定

审批决定**不在 `events` 里**：`run.approve` 把结果写进 `approvals` 表并发布 `approval.resolved`
（`api/runs.py::RunsService.approve`），事件流里只有那条 `ask`。所以 U21b 给 `trajectory.get`
加一个**附加**字段：

```jsonc
{"seq": 7, "at": 1767000000.9, "type": "ask",
 "payload": {"type": "ask", "call_id": "call_1", "question": "允许运行 exec.run 吗？",
             "tool": "exec.run", "risk": "high", "approval_id": "apr_…"},
 "approval": {"approvalId": "apr_…", "decision": "allow", "decidedAt": 1767000001.2,
              "decidedBy": "user"}}          // 没有被决定过 → null
```

- 只在 `ask` 步骤上出现；键 `approval` 是**步骤级**的（不是 `payload` 级）：`payload` 依旧是
  `events.payload_json` 的原样回放，U21a §4.2 的"不重编码持久化事件"一个字没动。
- `decision` 为 `null` 有两种原因（还没人答 / 行被删），页面写「还没有决定」——**不猜**。
- 没有 `approval_id` 的老 `ask`（R05 之前）**不加**这个键，页面同样写「还没有决定」。

## 5. 导出：`trajectory.export {botId, from?, to?, limit?}`

返回 `{jsonl, runs, bytes, truncated, omitted}` —— **正文，不是路径**（§6 的拒绝项）。没有新 topic、
没有新错误码（只用 `INVALID_PARAMS`），也没有任何写路径。

### 5.1 行格式（JSONL，一行一个 JSON 对象）

第一行是 header，之后每个 run 一行 `run`，再之后**一步一行** `step`；被截断时最后多一行 `truncated`。
所有行都有 `kind`，同一份文件里 `kind` 只有这四种。样例（字段名与 `07 §4.16` 一致）：

```json
{"kind":"header","schema":"postel.trajectory/1","dbSchema":14,"botId":"bot_01J8Z3K4M5N6P7Q8R9S0T1V2W3","botName":"builder","from":1767000000.0,"to":1767000600.0,"exportedAt":1767000700.5,"runs":2}
{"kind":"run","runId":"run_01J8Z…","botId":"bot_01J8Z…","threadId":"thr_01J8Z…","threadKind":"bot","state":"done","createdAt":1767000000.05,"startedAt":1767000000.1,"provider":"openai_chat","model":"gpt-4o","usage":{"promptTokens":120,"completionTokens":45,"cachedTokens":0},"stepCount":18,"input":{"system_prompt":"You are builder, …","history":{"count":3,"chars":1180},"tools":[{"name":"fs.read","schema_bytes":412}],"provider":"openai_chat","model":"gpt-4o","created_at":1767000000.123}}
{"kind":"step","runId":"run_01J8Z…","seq":null,"at":1767000000.1,"type":"model.request","synthetic":true,"payload":{"provider":"openai_chat","model":"gpt-4o","toolCount":13,"historyCount":3}}
{"kind":"step","runId":"run_01J8Z…","seq":2,"at":1767000000.3,"type":"thinking.delta","payload":{"type":"thinking.delta","delta":"先看仓库…"}}
{"kind":"step","runId":"run_01J8Z…","seq":9,"at":1767000001.0,"type":"turn.done","payload":{"type":"turn.done","index":0,"finish_reason":"stop","usage":{"prompt_tokens":120,"completion_tokens":45}}}
{"kind":"truncated","omitted":{"runs":0,"steps":37},"maxBytes":5242880,"runs":2,"steps":5}
```

- **`header` 恰好一行**在最前：`botId` / `botName` / `from` / `to`（没传就是 `null`）/ 导出时刻 /
  `schema`（本文件格式，`postel.trajectory/1`）/ `dbSchema`（库的 schema 版本）/ `runs`（本文件里的
  run 数）。**没有** `system_prompt`：一条 header 装不下一场多 run 的导出（§6 的第二个拒绝项）。
- **`run` 行**带这次运行的**输入快照**（`input` 是 U21a §1.1 的快照对象，老 run 是 `null`）。
  `stepCount` 与 `trajectory.list` 同值，方便脚本对账。
- **`step` 行** = `trajectory.get` 的同一条步骤 + 它属于哪个 `runId`；`payload` 原样（含 `type`），
  `synthetic` 只在合成步骤上出现（与 `get` 一致：持久化步骤没有这个键）。
- `seq` 为 `null` = 合成本（没有行）；**脚本据此能区分"内核发的" 与 "帧投影出来的"**。
- `truncated` 行只在 `truncated: true` 时出现，是文件里的**显式记账**（§5.3）。

### 5.2 时间窗与上限

| 参数 | 含义 | 缺省 | 越界 |
|---|---|---|---|
| `botId` | 必填，未知 → `INVALID_PARAMS` | — | — |
| `from` | `runs.created_at >= from`（含），秒（浮点或整数） | 无下界 | 非数值 / 非有限 → `INVALID_PARAMS` |
| `to` | `runs.created_at <= to`（含） | 无上界 | 同上；`from > to` → `INVALID_PARAMS` |
| `limit` | 最多导出几个 **run**（最新在前） | **20** | `page_size` 的同一套 cap：1–100，越界报错不夹紧 |

用 `created_at` 而不是 `started_at`：后者可为 `null`（排队中被取消的 run），而时间窗不能一半
比较一半忽略。`from`/`to` 都是**闭区间**：导出 `[from, to]` 的那一段，边界包含在内。

### 5.3 截断规则（5 MiB，带账）

- **上限**：`jsonl` 的 UTF-8 字节数 ≤ **5 242 880**（5 MiB）。按**行**累加，一行放不下就停在该行之前
  ——绝不写半行（半行不是 JSON，脚本 `json.loads` 会炸）。
- 触顶时：`truncated: true`，`omitted` 给出**能数出来的数**：
  - `omitted.steps` = 已取到但没写进去的步骤数（当前 run 剩下的 + 后续 run 的 `stepCount` 之和）；
  - `omitted.runs` = `limit`／窗口之外还有 run 时为 **`null`**（"还有，但没数"）——
    数不出来的话**不编**；`has_more` 为真就一定是 `null`，为假就一定是 `0`。
- 文件末尾追加一行 `{"kind":"truncated", …}`，与应答同账；`runs` / `steps` 是**已经写进去的**数。
- 截断永远不是 `false` 的谎言：`truncated: false` 时 `omitted == {"runs": 0, "steps": 0}`，
  并且**没有** `truncated` 行。

### 5.4 页面的下载

面板上的 `导出 JSONL` 按钮：`trajectory.export {botId}` → 用返回的 `jsonl` 造 `Blob`
（`type: "application/x-ndjson"`）+ 一个临时 `<a download>` 点一下，然后 `revokeObjectURL`。
文件名 `trajectory-<botName>-<from>-<to>.jsonl`，缺省时间窗写 `all`：`trajectory-builder-all-all.jsonl`。
**页面不写文件、不要求任何新权限**（浏览器只负责把用户要的那份文本落到下载目录）。
`truncated: true` 时 toast 说「导出被截断：省略 N 步」（`omitted.runs` 为 `null` 时补一句
「还有更早的回合没进去」）——截断**必须**在用户看得见的地方说一次。

## 6. 被拒绝的方案（以及为什么）

| 方案 | 为什么不做 |
|---|---|
| **把 JSONL 写成 state root 下的文件**（`~/.postel/exports/…`），应答只回路径 | ① **新写面**：多加一条能写用户磁盘的路径，就要回答"谁能写、写到哪、怎么清理、路径穿越怎么办"，而这一切的收益只是省一次 Blob 构造；② **新权限问题**：state root 是内核的私有目录，导出的文件却应该落在用户挑的地方——绕一圈还是要用户选目录（U15 的 chooser 是另一条 RPC），于是"导出"变成两步且中途可能失败出孤儿文件；③ **测试要碰文件系统**，"导出内容对不对"这种纯函数问题被降级成"文件在不在"；④ 同一份字节走 WebSocket 一次就到浏览器，没有任何一步需要落盘。**结论：应答里带正文。** |
| **把输入快照塞进唯一的 header 行**（M5 §7 的一句话写法） | M5 §7 写"第一行 header（输入快照）"时假设的是**一次导出一个 run**。本帧按 Bot 导出（多 run、时间窗），一个 header 装不下 N 份快照；塞成数组则"一行一步"的第二个承诺（脚本逐行 `json.loads` 后按 `kind` 分派）就失效。**结论：header 只写全局事实，快照跟着每个 `run` 行走。** |
| **在页面里拼 JSONL**（`get` 拉一遍，前端自己序列化） | 那页面就有了第二份导出格式的实现，改一次契约要改两处；而"5 MiB 上限 + 截断记账"只能在有一个权威实现的地方做对。 |
| **给 `thinking.delta` 单独再加一个读帧**（`trajectory.thinking`） | U21a 已经让 `thinking.delta` 成为 `steps` 里自己的 kind（§4.2），再来一帧就是同一份数据的两条路径，还得回答"两条不同步怎么办"。 |
| **不认识的步骤静默跳过** | 那正是"内核发了、产品看不见"的第 1 304 行事故的重演。表外的 kind 用 `type` 原文渲染（§3），并有一条对表测试钉住它。 |

## 7. 诚实态（每一条都要能指着屏幕念出来）

| 场景 | 页面说的是什么 | 出处 |
|---|---|---|
| 内核不可达 | `内核未连接`：面板顶部一行 + 禁用导出 | `socket` 状态（与其它面板同源） |
| `trajectory.list` 报错 | 错误码映射后的中文（`errorText`），**不是**空列表 | 帧的 `code` |
| 这个 Bot 一个回合都没有 | `这个 Bot 还没有回合`（+ 一句"发一条消息之后，这里会出现它看到了什么"） | `runs == []` 且无错误 |
| 选中 run 的 `input` 是 `null` | `这次运行没有输入快照（v14 之前的运行）`；步骤照常画完 | `input === null` |
| 选中 run 的步骤为空且没有快照 | `这次运行没有留下步骤`（不是空白面板） | `steps == []` |
| `trajectory.get` 报错 | 该 run 的错误文案 + 时间线位置留一行 | 帧的 `code` |
| 载入更早的回合失败 | 行内一行错误 + `重试`（列表里的旧行**保留**，不装新鲜） | `nextCursor` + 帧的 `code` |
| 导出被截断 | toast：`导出被截断：省略 N 步`（`runs` 为 `null` 时再补「还有更早的回合没进去」） | 应答的 `truncated` / `omitted` |
| 导出报错 | toast：错误码映射后的中文；**不**触发下载 | 帧的 `code` |

## 8. 明确不做

- 轨迹的**保留策略**（`run_inputs` 随 run 级联；今天没有删 run 的路径）。
- 搜索 / 按步骤类型筛选 / 步骤里跳转到会话（会话流仍是另一套投影）。
- 跨 Bot 的全局轨迹、按仓库作用域的轨迹（U21a §2 的裁决）。
- 在 `run` 行之外再给每个 run 头写一次快照大小 / 工具全表（快照本身就有）。
- 导出成 zip / 压缩 / 多文件（一份 JSONL 就是分析脚本要的全部）。

## 9. 开放问题

1. `omitted.runs` 在 `has_more` 时为 `null`（"还有，但没数"）。要在界面上把它变成精确数字，
   需要一条 `COUNT(*)` 或者"再翻一页数一数"；两个都让导出变成两次查询。今天选诚实而不是精确。
2. 步骤时间线按 `turn.started` 分组；一个 run 里**没有** `turn.started`（很老的 run / 立即失败的
   run）时全部落进 `运行开始时` 一组——这不是"伪造一轮"，只是不在一个不存在的回合里画步骤。
3. `thinking` 的默认收起是**长度无关**的（推理动辄上万字）。如果以后要给"短推理直接展开"的偏好，
   那是设置项（U07 的 surface），不在本片。