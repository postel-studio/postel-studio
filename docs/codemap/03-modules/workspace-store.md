# 03 · workspace_store — `src/postel_studio/storage/workspace_store.py`

> 层 L0 · 323 行 · 上游：[模块索引](README.md) · 规格：[V09-workspace-plan](../../design/issues/V09-workspace-plan.md)

## 职责

V09（issue #127）三张 v13 表的**唯一写边界**（自有文件，不动 `storage/db.py` 的迁移机制）：

| 表 | 一句话 | 不变量 |
|---|---|---|
| `workspaces` | 指针：这个 Bot 现在站在哪个检出 | 一个 Bot 至多一行；`UNIQUE(worktree_id)` 说两个 Bot 不站在同一个检出里；**没有行 = 记忆目录**（用 `DELETE` 表示，不用 NULL 列） |
| `workspace_moves` | 只追加的移动史 | 只有 `move()` 写它，而且与指针更新**同一个事务**——"记了没生效"或"生效了没记"是审计唯一不能有的状态 |
| `bot_repo_grants` | 每 `(bot, repo)` 的权限上限 | **fail-closed**：`grant_for` 只答具体上限或 `None`，没有"缺省=全权"的读法 |

DDL、`CHECK` 与唯一索引都在 `storage/db.py::_V13_DDL` 冻结，这里**不重复声明**。

## 符号表

| 符号 | 行 | 做什么 |
|---|---|---|
| `GRANT_LEVELS` | 38 | `L0 / L1 / L2 / L2+`（与 `domain.models.Permission` 同四个值，这里只做**上限字符串**的校验，不排大小） |
| `MSG_GRANT_INVALID` / `MSG_REASON_INVALID` / `MSG_ACTOR_INVALID` | 45 | 固定文案（不含用户输入，05 §4.2） |
| `WorkspacePointer` | 51 | `{bot_id, worktree_id, updated_at}`——指针行 |
| `WorkspaceMove` | 60 | 一条移动史：`move_id / bot_id / run_id / from / to / reason / actor / at` |
| `RepoGrant` | 74 | 一条授权：`{bot_id, repo_id, max_permission, granted_at, granted_by}` |
| `WorkspaceStore.current(bot_id)` | 154 | 指针或 `None`（= 记忆目录） |
| `WorkspaceStore.pointer_for_worktree(id)` | 169 | 谁站在这个检出里（`UNIQUE(worktree_id)` 让它是 0..1） |
| `WorkspaceStore.moves(bot_id, limit=)` | 185 | 移动史，最新在前、有上限 |
| `WorkspaceStore.move(...)` | 195 | **唯一**的指针写路径：插入移动史 + upsert 指针，一个事务；父行缺失由外键在写盘前拒绝 |
| `WorkspaceStore.clear_pointer(bot_id)` | 250 | 删指针（回到记忆目录），返回是否真的删了 |
| `WorkspaceStore.grant_for(bot_id, repo_id)` | 257 | 上限或 `None`（= 到不了），永不"默认全权" |
| `WorkspaceStore.grants_for_bot(bot_id)` | 267 | 一个 Bot 的全部授权（面板列表） |
| `WorkspaceStore.level_for(bot_id, repo_id, ladder)` | 277 | `min(ladder, grant)`，没有授权 → `None` |
| `WorkspaceStore.set_grant(...)` | 284 | 建/换上限；`granted_by` 由调用方给（`human` / `migration:v13`）。**没有**模型可达的写入口 |
| `WorkspaceStore.close/__enter__/__exit__` | 139 | 连接生命周期（幂等） |

## 关键决策与理由

### 为什么指针与移动史必须一个事务

`move()` 是两张表唯一的写入口。把"先写指针、再记日志"分开，崩溃窗口里就会出现"Bot 站在 B，
但没人记得它去过 B"——而 V09 §2 D1 选指针表的**另一半**理由正是可审计。外键在写盘前拒绝不存在的
bot / worktree / run，所以一次被拒的移动连日志行都不会留下。

### 为什么 `grant_for` 不返回"缺省上限"

`bot_repo_grants` 是 fail-closed 的：**没有行 = 没有权限**。如果这里返回一个缺省（比如 Bot 自己
的阶梯），移动就会在授权被删掉之后继续工作，"授权"变成一个只影响文案的装饰。缺省的语义只能由
调用方显式决定（`WorkspaceLifecycle.selection` 在无行时抛 `PERMISSION_DENIED`）。

### 为什么不在这个文件里写 DDL

与 V02/V03 同一条纪律：`storage/db.py` 是迁移机制的唯一作者，其它 storage 文件只实现**一个表族**
的读写。v13 的 DDL、闭集与索引名在那边冻结，测试也从设计文档抄名字（而不是 import 这里的常量），
两处漂移才会被发现。

## 修改须知

- 加列/改约束：改 `storage/db.py::_V13_DDL` 并追加一个版本步（D01–D03 的 append-only 规则），
  **不要**直接改这里去绕开它。
- `move()` 的签名是服务层与审计的契约：新字段（例如 V10 的 `policyBefore/After`）要同时出现在
  DDL 与这里，且旧行必须仍然可读。
- 授权撤销没有实现：表里没有墓碑列；现在的答案是"删行即无权限"，产品语义待定（V09 §11.10）。

## 测试

`tests/test_schema_v13.py`（DDL、闭集、级联、回填）与 `tests/test_v09_workspace.py`（`move()` 的
事务语义、`level_for` 的失败即收紧、授权缺失 → `PERMISSION_DENIED`）。
