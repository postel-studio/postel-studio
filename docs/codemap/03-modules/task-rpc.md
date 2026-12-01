# 03 · task_rpc — `task.list`（Actions 页的读）

> Layer **L3** · `api/task_rpc.py` · Upstream: [module index](README.md) · Related:
> [orchestrator](orchestrator.md)（`task.dispatch/status/latest/cancel` 的写与单条读）、
> [storage-db](storage-db.md)（`tasks` 表 + `TaskStore.list_page`）、
> [protocol](protocol.md)（`require_task_state` / `page_size` / `TASK_STATES`）、
> [07 §2.4 / §4.14.4](../../design/07-api-contract.md)、[D07 spec](../../design/issues/D07-read-frames.md)

## 为什么有这一页

`task.list` 从 S10 起就写在 07 §2.4 的表里，状态是「未实现（`UNKNOWN_METHOD`）」。当时的理由
成立：唯一消费者是「选中 Bot 最近一条任务」（`task.latest`）。Actions 页是第一个需要**列表**
的消费者，而按 Q15 它不能摆原型那三行样例行——于是要么加这一帧，要么那一页永远是「没有帧」。

这一刀与 orchestrator 的分工是刻意的：

- **写与单条读**留在 orchestrator（`dispatch` / `status` / `latest` / `cancel`，它持有 worker 线程
  与 `EventBus`）；
- **列表读**在这里：它只要 store 的两张表（`tasks` + `bots`）和一次键集查询，不需要租约、会话或
  工作区。让 orchestrator 长出列表会把它变成「什么都懂」的类，也让这一页的读路径依赖 worker。

## 三条纪律

1. **作用域恰好一个**：`repoId` 或 `botId`，都给或都不给都是 `INVALID_PARAMS`。`repoId` 经过
   `bots.origin_repo_id` 的 join（`tasks` 表没有 `repo_id` 列，doc 18 §2.3），这正是
   `BotStore.list_for_repo` 表达的那条关系；`botId` 直接命中。
2. **键集分页，不是 offset**：游标是上一页最后一行的 `(created_at, task_id)`（base64url），
   同一毫秒写入的两条任务靠 `task_id` 定序——与 `latest_for_bot` 的排序键一致。offset 分页会在
   「翻页时有新任务落库」时让窗口整体下移，读到重复或漏掉一行。
3. **载荷与 `task.status` 同形**，只多两个字段：`repoId`（这一页的行属于哪个仓库，`null` 表示
   这个 Bot 没有 origin 仓库）与 `durationMs`（`endedAt - startedAt`，未结束为 `null`）。第二套
   形状会让两个界面对同一行给出不同说法。

## 符号表（`api/task_rpc.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `TaskListStore` | 51 | 这一层需要的 store 形状（`list_page`）；测试可以传真 `TaskStore` | `TaskListService.__init__` |
| `TaskListService` | 66 | `task.list` 的 handler：作用域校验、仓库/Bot 存在性、游标编解码、载荷映射 | `api/app.py` 的 providers |
| `TaskListService.list()` | 74 | 一次调用 = 一次 store 查询；`REPO_NOT_BOUND` / `INVALID_PARAMS` 的分工在这里 | 帧 |
| `TaskListService._repo_of()` | 103 | 一页内每个 Bot 只查一次（≤ limit 次），给行补 `repoId` | `list` |
| `_task_payload()` | 112 | 行 → 帧载荷；`durationMs` 只在两端都有时间戳时出现 | `list` |
| `_encode_cursor()` / `_decode_cursor()` | 149 / 154 | `(created_at, task_id)` ↔ base64url；解码失败**不抛**，由边界翻码 | `list` |

## 改这里要连带看什么

- **`TaskStore.list_page`**（`storage/db.py`）：SQL 在 store 里，这一层不写查询。要改排序键，
  两边一起改，否则游标语义与 `ORDER BY` 会不一致（第一页重复/跳行）。
- **`protocol.TASK_STATES`**：`state` 过滤的闭集。加一个状态要同时改 S10 的迁移表与这里。
- **`Orchestrator._payload`**：`task.status` 的载荷是它拼的。字段一改，两处必须一起动
  （D06 一致性套件会发现形状分歧，但发现得晚——不如改的时候就想起来）。
- **`tests/test_rpc_read_frames.py`**：分页边界（两页无重叠无缺口）、空仓库、`repoId:null`。
