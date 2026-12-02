# 03 · workspaces — `src/postel_studio/domain/workspaces.py`

> 层 L0 · 116 行 · 上游：[模块索引](README.md) · 规格：[V09-workspace-plan](../../design/issues/V09-workspace-plan.md)

## 职责

V09（issue #127）把两个概念拆开之后的**纯词汇**：`worktree` 是一个 Bot 拥有的一个真实检出
（N 个、可跨仓库），`workspace` 是它**此刻站在哪里**（一个、会移动）。这一层回答三个问题，且
不碰任何 IO——没有 SQLite、没有路径、没有 git、没有事件：

1. **在哪** —— `WorkspaceSelection`（指针解析出来的结果）与 `WorkspaceEntry`（面板/`workspace.list`
   的一条检出）；
2. **能在那里做什么** —— `effective_permission(ladder, grant)` = 阶梯与每仓库授权的较小者，整刀
   的安全边界（V09 §2 D5）；两端任一解析不出来就 `None`（fail closed）；
3. **这次移动记什么** —— `MOVE_REASONS` 闭集与 `actor` 词表（`human` / `kernel` / `bot:<id>`）。

它存在的理由是分层：移动服务（`worktree_service.py`）、chat 组合根（`api/runs.py`）与任务
run-spec（`orchestrator.py`）都要同一组答案，而三者都不能 import 另一个 L3 handler；L0 是它们
可以合法碰头的地方。

## 符号表

| 符号 | 行 | 做什么 |
|---|---|---|
| `MOVE_REASONS` | 30 | `workspace_moves.reason` 的闭集（`run_start` / `tool` / `dispatch` / `human` / `recovery`），与 v13 DDL 的 `CHECK` 同一份事实 |
| `ACTOR_HUMAN` / `ACTOR_KERNEL` | 40 | 审计 actor 的两个固定值；`bot:<id>` 由 `actor_bot` 生成（V10 的模型侧移动用） |
| `actor_bot(bot_id)` | 44 | `"bot:<botId>"`——"这个 Bot 自己的动作"，V09 不产生它 |
| `effective_permission(ladder, grant)` | 49 | `min(阶梯, 授权)`；无法解析 → `None`（失败即收紧）。移动**永不**抬高权限 |
| `WorkspaceSelection` | 68 | 一次 run 需要的全部：`worktree_id` / `repo_id` / `path` / `branch` / `memory_path` / `level` / `grant`；`worktree_id is None` = 记忆目录 |
| `WorkspaceEntry` | 94 | `workspace.list` 的一条：状态、脏、租约、是否当前、授权上限 |
| `WorkspaceSelection.in_worktree` | 88 | `worktree_id is not None` 的语义名（读代码时不用猜） |

## 关键决策与理由

### 为什么 `effective_permission` 是纯函数，而不是服务里的一个查询

V09 §2 D5 是整刀的安全边界：一个 L2 的 Bot 在别的仓库只有 L1 时，**不能**推 origin。把它写成
纯函数意味着它可以在没有数据库、没有仓库、没有 run 的测试里逐格断言（`test_v09_effective_level_is_the_min_of_ladder_and_the_grant`），
而调用方只负责把两端的真实值取来。`None` 不是"没有限制"，是"没有权限"——调用方必须当成拒绝。

### 为什么 `memory_path` 在 selection 里

Q1 的裁决让记忆按 `(bot, repo)` 分：站在检出里时 run 的记忆目录是
`<bot home>/repos/<repo-id>/`，没有指针时是 `<bot home>`（今天的行为）。它是 run 构造的输入，
不是移动的副产品，所以和"在哪"放在同一张票上传递。注意 charter **不**在这里——它是身份，
永远在 bot 级目录（见 `storage/paths.py` 与 V09 §11.1）。

## 修改须知

- 加一个 reason / actor：同时改 v13 DDL 的 `CHECK`（`storage/db.py::_V13_DDL`）——两处是同一份
  事实，第二个真相会让"记下来的移动"与"能记的移动"漂移。
- `effective_permission` 的任何行为变化都是安全变更：默认方向只能是**更严**。
- 这一层不许 import `storage` / `gitops` / `api`（层门禁盯着）；需要新数据就让调用方传进来。

## 测试

`tests/test_v09_workspace.py`（`effective_permission` 的四格 + 失败格、selection 的 level/memory
断言）与 `tests/test_schema_v13.py`（`MOVE_REASONS` 的闭集在数据库里也是真的）。
