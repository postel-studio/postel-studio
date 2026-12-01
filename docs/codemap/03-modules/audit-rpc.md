# 03 · audit_rpc — `audit.list`（作用域 + 分页的审计读）

> Layer **L3** · `api/audit_rpc.py` · Upstream: [module index](README.md) · Related:
> [paths](paths.md)（`audit.jsonl` 的位置与写入）、[runner](runner.md)（`RunAudit` 写工具行）、
> [orchestrator](orchestrator.md)（S16 的权限行读投影）、[storage-db](storage-db.md)（Bot → 仓库的
> join）、[07 §2.6 / §4.14.4](../../design/07-api-contract.md)、[D07 spec](../../design/issues/D07-read-frames.md)

## 为什么有这一页

审计是**一个文件**（`<状态根>/audit.jsonl`）和**两个生产者**：S16 的权限门与
`runner.RunAudit` 的工具调用。S16 的 `audit.list` 只能按 `botId` 过滤、一次返回全部行，于是
U04 的安全页要自己 `bot.list {repoId}` 再逐 Bot 读一遍，而提交页的审计卡没有分页可用。

D07 给同一帧加了 `repoId` / `afterSeq` / `limit`，返回形状**仍是 `audit[]`**（S16 已发布，改成
对象会打断唯一在用的消费者），每行多一个 `seq` 字段。

## 三个关键决定

1. **`seq` 是文件的 1 基行号**，不是过滤后的下标。`audit.jsonl` 是 `O_APPEND` 追加的，所以行号
   单调且稳定：`afterSeq` 因此是**键集游标**，而不是「读的时候会随新行下移的 offset」。
   坏行被跳过会留下**空洞**——这是诚实的描述（"这一行不是一条记录"），而不是把后面的行往前挪。
2. **存储层原样返回**，只加 `seq`。运行时的行本来就比 07 §2.6 记的七字段多
   （`tool` / `callId` / `argsHash` / `resultBytes` / `durationMs`），它们原样到达页面；这一层
   不做白名单裁剪（裁掉就等于页面读不到证据）。
3. **这里不脱敏**。生产者按构造就不写参数与密钥（`argsHash` 是参数的哈希，`resource` 是工具名或
   路径），所以 U04-S40 的 denylist 留在展示层——把脱敏放进读路径会让"审计原样"这条承诺失真。

## 一次分页读只读一页（C11 修的点）

Q03 量到 100 000 行日志上 `audit.list {limit:50}` 的 p95 是 **442 ms**（预算 250 ms），原因是
`list` 先 `read_text` 再 `splitlines` 再逐行 `json.loads`，最后才按 `afterSeq`/`limit` 过滤——
一整页的开销与文件长度成正比。C11 改成**流式**：`Path.open` → `enumerate` → 凑够 `limit` 就
`break`（`closing` 负责关文件），实测 **0.5 ms p50 / 0.7 ms p95**。

两个边界仍然照旧，别在"优化"里改掉：

- **`seq` 还是物理行号**：流式读法尤其容易滑回"过滤后的下标"，那样坏行之后的所有游标都会前移。
  `tests/test_reverse_checks.py` 的 D07 #3 注入守这条；C11 的注入守"不要又读全文件"。
- **深处的一页仍是前向扫描**：`afterSeq=99000` 要读到第 99000 行才凑够 50 行——这是"行号游标"
  的固有代价，不是 bug。文件是 `O_APPEND` 的，没有索引；要更快的深页只能加索引（换契约）。

## 为什么不复用 `paths.read_audit`

`read_audit` 的回答是「这个 Bot 的行」（给 S16 的面板用），它**故意丢掉**行号（跳过坏行后按列表
返回）。这一帧要的正是行号，而 `enumerate` 一个已过滤的列表**恰好丢掉**坏行之前的偏移。所以这里
有第二个读者，只读同一个文件、同一个位置来源（`paths.audit_file()`）：一个问题一个读者，
比让一个函数同时对外提供两种语义更不容易撒谎。

## 符号表（`api/audit_rpc.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `LineReader` | 59 | 注入的读文件形状（路径 → 文本**流**或 `None`）；测试据此不碰真状态根 | `AuditService.__init__` |
| `_open_lines()` | 66 | 生产读法：`Path.open` 返回流；没有文件 = 空列表（新状态根的正常状态），其它 `OSError` 变成 `INTERNAL` | `AuditService.list` |
| `_rows()` | 74 | **惰性**逐行解析，坏行跳过但**保留物理行号**；调用方提前 `break` 就停止读文件（C11 / Q03-U1） | `list` |
| `AuditService` | 95 | `audit.list` 的 handler：作用域解析、Bot → 仓库 join、游标与上限 | `api/app.py` 的 providers |
| `AuditService.list()` | 111 | 过滤顺序：`botId` → 仓库 Bot 集合 → `afterSeq`（排他）→ `limit`，**凑够 `limit` 立刻停** | 帧 |

## 改这里要连带看什么

- **`api/app.py` 的 `audit_list=`**：S16 曾接 `orchestrator.audit_list`。那一份仍按 `botId` 读同一
  文件；两条读路径若对「行是什么」产生分歧，页面的两张表就会对不上——改这里要想清楚谁是权威。
- **`runner.RunAudit`**（`runner.py`）：行的字段由它写。加字段不用改这一层（原样透传），但
  `tests/test_rpc_read_frames.py` 有一条断言「运行时的额外字段原样出现」。
- **`storage/paths.append_audit`**：`O_APPEND` 是 `seq` 单调的前提。改成重写文件就破坏本帧的
  游标契约（反向注入 D07 #3 守的就是这条）。
