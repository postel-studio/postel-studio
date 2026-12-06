# trajectory — 轨迹底座与导出：`run_inputs` 快照、记录器、`trajectory.list/get/export`（U21a/U21b）

> 层 L0（`domain/trajectory.py`，**无 IO**）+ L3（`api/trajectory_rpc.py`，`dict in → dict out`）·
> 上游：[模块索引](README.md) · 相关：[protocol-store](protocol.md)（`run_inputs` / `runs` /
> `events` 的读写）· [native-runs](native-runs.md)（快照在 `build` 里写）· [protocol](protocol.md)（`RunSpec`
> 的 `bot_role`）· [storage-db](storage-db.md)（schema v14 迁移）·
> 契约：[07 §4.16](../../design/07-api-contract.md) · 规格：[U21a-trajectory](../../design/issues/U21a-trajectory.md)

## 为什么有这一页

`events` 存的是模型**说过**什么（`text.delta` / `thinking.delta` / `tool.*` / `ask` / `usage`）；
一次运行**看到**什么——系统提示词、历史切片、工具清单、解析出的端点与限额、审批策略、工作区、
Bot 身份——在 `RunsService._spec_for` 与 `NativeRunFactory.build` 里算完就丢。于是能看一场对话，
却答不了「它为什么这么答」。这一刀把"看到的东西"变成一行证据（`run_inputs`），再给两个**只读**
帧把它和事件按时间拼回去。群聊/仓库会话的消息也是这个 Bot 轨迹的输入（`_history(thread_id)` 不分
线程种类），页面用 `threadKind` 分组。

## 三条纪律

1. **只写一次**：`INSERT … ON CONFLICT(run_id) DO NOTHING`。重跑工厂不会改写第一次的证据；未知
   run 是 no-op（记账不能把运行弄失败），真正的库错误照常抛出（证据丢了不能伪装成功）。
2. **不编造**：v14 之前的历史 run 没有 `run_inputs` 行，帧答 `input: null`，而且**不合成**
   `model.request`；合成步骤一律 `synthetic: true` + `seq: null`（它们没有行）。
3. **先截提示词、再留标记**：序列化 ≤ 256 KiB；截了 `system_prompt` 就写
   `truncated: ["system_prompt"]`。一个悄悄说自己完整的快照比一个承认被截断的更糟。

## 符号表（`domain/trajectory.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `SNAPSHOT_MAX_BYTES` | 33 | 序列化上限 256 KiB（UTF-8 字节，`07 §4.16` 的 caps） | `encode_run_snapshot`、测试 |
| `base_url_host(raw)` | 48 | `scheme://host[:port]/path`：先过 `security.redact.redact_url`（掉 userinfo、凭据参数变 `***`），再用 `urlsplit` 丢掉 query/fragment；不是 URL 就答 `""` | `build_run_snapshot` |
| `build_run_snapshot(…)` | 80 | 纯构造 §1.1 的字典（全关键字参数：签名里**没有** `api_key`，密钥进不来） | `NativeRunFactory._record_snapshot`、测试 |
| `encode_run_snapshot(snapshot, *, max_bytes=…)` | 149 | 确定性序列化 + 截断：先按字符二分截 `system_prompt`，再兜底清 `tools`，仍超限抛错 | 同上 |
| `decode_run_snapshot(json)` | 207 | 存回来的行 → dict；不是 JSON 对象就 `None`（不修复、不合成） | `TrajectoryService.get` |
| `TRUNCATED_SYSTEM_PROMPT` / `TRUNCATED_TOOLS` | 37/38 | 截断标记的闭集（消费者按它分支，不许自造 token） | `encode_run_snapshot` |

## 符号表（`api/trajectory_rpc.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `_CURSOR_HEAD` | 59 | cursor 的命名空间 + 版本（`u21a/1`），格式变了旧 cursor 自然失效 | 编解码 |
| `build_steps(snapshot, events, *, started_at, created_at, approvals=())` | 292 | 有序 `steps`：`model.request`（有快照才出现）+ 持久化事件原样回放 + 每个 `turn.done` 后的 `model.response`；`thinking.delta` 就是自己的 kind；U21b：带 `approval_id` 的 `ask` 附一个**步骤级** `approval`（决定来自 `approvals` 行） | `TrajectoryService.get/export`、测试 |
| `TrajectoryService` | 360 | 三个只读 handler（注入 `ProtocolStore` + `BotStore`） | `api/app.py` 的 providers |
| `TrajectoryService.list()` | 367 | `trajectory.list`：`BotStore.get` 存在性（含墓碑）→ keyset 一页 → `nextCursor` | 帧 |
| `TrajectoryService.get()` | 384 | `trajectory.get`：快照（或 `null`）+ 事件 + 决定 → `build_steps` | 帧 |
| `TrajectoryService.export()` | 408 | `trajectory.export`：闭区间时间窗 → 每个 run 的快照与步骤 → **5 MiB 有界的 JSONL 正文** + `omitted` 记账；不写盘 | 帧（U21b 的页面把它变成 Blob 下载） |
| `EXPORT_SCHEMA` / `EXPORT_MAX_BYTES` / `EXPORT_DEFAULT_RUNS` | 63/66/69 | 文件格式串 `postel.trajectory/1` / 5 MiB 上限 / 缺省 20 个 run | `TrajectoryService.export`、页面文案 |
| `_export_header(…)` | 215 | 唯一一行 header（bot / 时间窗 / `schema` / `dbSchema` / run 数）；在正文被切之后序列化，因为那个数是被切出来的 | `TrajectoryService.export` |
| `_jsonl_line(…)` / `_run_line(…)` / `_step_line(…)` | 162/168/193 | 一行 = 一个 JSON 对象（`kind` 是 `header`/`run`/`step`/`truncated`） | `TrajectoryService.export` |
| `MSG_BOT_NOT_FOUND` / `MSG_RUN_NOT_FOUND` / `MSG_INVALID_CURSOR` / `MSG_INVALID_TIME` | 51/52/55/54 | 四句静态文案（不含用户输入，`05 §4.2`） | `TrajectoryService` |
| `_encode_cursor(bot_id, row)` / `_decode_cursor(cursor, bot_id)` | 61/67 | 不透明 base64url：`(created_at, run_id)` 绑定 `botId`；非法/异主 → `None` → `INVALID_PARAMS` | `TrajectoryService.list` |

## 关键决策与理由

1. **快照写在 `NativeRunFactory.build`，不在 `_spec_for`。** 后者知道 Bot/历史/workspace，但不知道
   最终解析到哪个端点、协议、推理档位，也不知道 `ToolRegistry` 给出什么；在 `_spec_for` 写会得到
   一个"看起来完整、实际缺三个解析结果"的快照。代价：`RunSpec` 多一个带默认值的 `bot_role`。
2. **cursor 是 keyset + `repo.commits` 的响应形状。** `{runs, nextCursor}` 能携带游标（裸数组不能）；
   语义取 `task.list` 的 `(created_at, run_id)` keyset——轨迹表在头部增长，offset 会让第二页重复第一页。
3. **`stepCount` 是派生的，等于 `get` 的 `steps` 长度。** 页面上"N 步"与点开后的条数不一致会被当成
   bug；它不落库，所以没有第二份真相。