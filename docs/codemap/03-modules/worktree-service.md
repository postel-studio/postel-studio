# 03 · worktree-service — 一个工作区取得路径（V07）

> Layer **L3**（`worktree_service.py` 编排）· 370 lines · Upstream: [module index](README.md) ·
> Related: [worktree-provider](worktree-provider.md)（V02：行/租约/reset 的唯一实现）、
> [workstreams](workstreams.md)（V03：分支与 base 的唯一分配者）、
> [worktrees](worktrees.md)（S7：`list`/`release` 的 git 面）、
> [repo-rpc](repo-rpc.md)（`worktree.acquire` 的帧入口）、
> [19 §1](../../design/19-repo-domain.md)、[V07 spec](../../design/issues/V07-worktree-wiring.md)

## Responsibility

D06 §6 **F2** 之前内核有两条并行的"取得工作区"：S7 的 `WorktreeService`（只在
`bot/<bot>/workspace` 上建检出、**不落库**）与 V02 的 `WorktreeProvider`（doc 19 §1 的完整生命
周期：行、租约、reset，但**没人调用**），而 V03 记的是 `bot/<bot-slug>/<ulid>`——两条分支方案。
结果是 `worktree.get` 永远 `absent`、`worktree.reset` 永远是空操作、`submission.create` 永远
`WORKTREE_CONFLICT`：V04/V05 的服务全绿，用户路径是死的。

本模块是那条**唯一**的取得路径，负责四件事：

1. **哪条分支** —— 当前 active workstream（V03）说了算；没有就**按需分配**一条（
   `worktree.acquire` = "给这个 Bot 一个工作区"）。装配 `AcquireRequest` 的是 V03 自己的
   `acquire_request`，这里不重拼 `(branch, base, token)`。
2. **哪个 base** —— `baseRef`（S7 的冻结参数）在这里过 S5 的唯一 ref→sha 入口，然后**作为分配
   的 base**；重复 acquire 时记录里的 base 说话（与 V03 的幂等 allocate 同一条规则）。
3. **哪个检出** —— V02 的 provider 在 `<worktrees_root>/<repo>/<bot-token>` 建/采纳/复用并写行。
4. **两次就地搬家** —— 都是 `gitops.worktrees.checkout_branch` 一条命令：把 S7 占位分支上的旧
   检出换到工作流分支（D4，升级兼容），以及把行交给**当前**工作流（D6，集成之后的下一次派活）。

为什么是独立模块而不是塞进 `api/worktree_rpc.py`：编排器（S10）在 worker 线程里用同一条路径，
而它**不许 import `api/*`**（D13 的环规则）。`TaskWorkspaceAcquirer` 就是那条 `dict → dict` 接缝
（Protocol 要求对象，裸 bound method 不满足 mypy）。

## 符号表（`worktree_service.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `WORKTREE_BUSY` | 93 | doc 19 §1 的租约码；provider 报粗粒度的 `BUSY`，这里是唯一映射点 | `acquire` / 测 |
| `WorktreeLifecycleError` | 120 | `code`（契约）+ `message`（日志/测试），不带路径/用户串 | 帧层 |
| `AcquiredWorkspace` | 133 | 行 + 工作流 + git 的 HEAD（`headSha` 从 git 读，不从行读） | `worktree.acquire` |
| `WorktreeLifecycle` | 149 | 门面；注入 provider / workstreams / repos | `api/worktree_rpc.py` |
| `acquire()` | 169 | 顺序即契约：base 形状→commit、runId 形状、工作流、行对齐、迁移、V02 | 帧层 |
| `_resolved_base()` | 356 | `baseRef` → commit（S5 的唯一入口），失败 `BAD_BASE_REF` | `acquire` |
| `_checked_run_id()` | 375 | 租约的 run id（存在性由 store 的 FK 兜底） | `acquire` |
| `_workstream_for()` | 383 | active 工作流或按需分配；记录的 base 优先 | `acquire` |
| `_align_row_with_workstream()` | 402 | D6：行指向的是本 Bot 的旧工作流分支时才交给新工作流 | `acquire` |
| `_adopt_legacy_checkout()` | 445 | D4：S7 占位分支的旧检出换到工作流分支（脏则冲突，字节不动） | `acquire` |
| `_head_of()` | 488 | 检出当前 HEAD（问 git 的 `checkouts()`，不信任行） | `acquire` |
| `snapshot()` | 501 | 行（给"先分类再动作"的调用方，如 `reset`） | 帧层 |
| `_translated()` | 507 | V02 的粗码 → 07 的冻结名（`BUSY` → `WORKTREE_BUSY`） | 全模块 |
| `create()`（V09） | 283 | `worktree.create` 的那一半：在当前工作流分支上铸造/复用一个检出，**不移动指针**；同仓第二个检出拿 `<token>-wt-<n>` | `api/worktree_rpc.py` |
| `_select_for_branch()`（V09） | 198 | `acquire` 的选择器：分支已有行 → 复用它；主检出在**活**分支上 → 另铸一个（不偷别的工作流的检出）；否则走 V02 的 `acquire` | `acquire` |
| `_ensure_checkout()`（V09） | 343 | 行在、目录不在时按记录的叶子重建（B12/B18 的自愈），主检出仍归 V02 的 `acquire` 管 | `acquire` / `create` |
| `WorkspaceLifecycle`（V09） | 691 | 指针门面：`selection` / `list_entries` / `move` / `resolve_for_run` / `release_for_run` / `grant`；注入 provider + `WorkspaceStore` + 可选任务租约读面 | `api/workspace_rpc.py`、`api/runs.py`、`orchestrator.py`、`api/app.py` |
| `WorkspaceLifecycle.move()`（V09） | 648 | 顺序即契约：本 Bot 的检出 → 目标未被别的 run 租 → 无 M3 任务租约 → 有授权 → 原地不动是 no-op → 源检出尽力 checkpoint → 指针 + 移动史一个事务 | 帧层 |
| `WorkspaceLifecycle.resolve_for_run()`（V09） | 731 | run 开始读指针：无授权 `PERMISSION_DENIED`、任务租约/别的 run `WORKTREE_BUSY`，然后为这次 run 取得租约 | `api/runs.py` |
| `MovedWorkspace`（V09） | 629 | 一次移动的可核对结果：`moved` / `reason` / `from` / `to` / `checkpoint` / `checkpoint_error` / `level` / `grant` | 帧层 |
| `TaskLeaseSource`（V09） | 659 | 另一个租约命名空间的只读接缝（`LeaseStore.active_for_bot` 结构化满足） | `WorkspaceLifecycle` |
| `TaskWorkspaceAcquirer` | 828 | 编排器的 `WorktreeAcquirer` 接缝（同一路径，`FrameError` 码透传） | `api/app.py` |
| `_placeholders()` | 845 | `bot/<token>/workspace` / `bot/<name>/workspace` 两个候选 | `_adopt_legacy_checkout` |
| `WORKTREE_CONFLICT` / `BAD_BASE_REF` / `INVALID_PARAMS` … | 74-81 | 只暴露 07 §1.3 已登记的码 | 帧层 |
| `_LEGACY_SEGMENT_RE` / `_RUN_ID_MAX_LENGTH` | 85-87 | 占位分支段形状 / run id 上限 | `_placeholders` / `_checked_run_id` |

## 为什么这么写（被推翻的方案）

- **没让 S7 的 `WorktreeService` 顺手写行**：S7 的裁决就是"git + 文件系统是事实源、**不落库**"
  （D4）。第二个写 `worktrees` 的人正是 V02 要消掉的东西，而且行里的分支还会是占位名——
  `submission.create` 依旧 `MSG_WRONG_BRANCH`（V07 A1/A2）。
- **没在提交侧适配占位分支**：那样 squash / 集成的 CAS / 轮次重放会指向 V03 从没记过的 ref，
  `workstream.get` 的 `branch` 与检出永久不一致（A3）。
- **没让 `acquire` 在"没有工作流"时拒**：M1–M3 的用户路径是"建 Bot → 分配工作区 → 派活"，
  中间没有单独的 `workstream.allocate` 点击。V03 的 allocate 是幂等且**零 git 写**的
  （V03 D3），所以按需分配不引入新的失败面。
- **没让重复 acquire 改写 base**：记录里的 base 说话（V03 D4 的幂等），`baseRef` 只在**分配**时
  生效；否则一个已存在的检出会被"下一个人给的 ref"悄悄重新定基。
- **D6 的 hand-off 只认本 Bot 自己的工作流**：行指向别处时保持 V02 的 `MSG_STALE_RECORD` 冲突
  ——那是给人看的，不是给这层静默重写的。

## 改哪里、连带查什么

| 想改 | 必须一并改/查 |
|---|---|
| `worktree.acquire` 的分支来源 | doc 19 §1/§2 + V03 的 `acquire_request` + `test_v07_acquire_is_idempotent_on_one_checkout_and_one_branch`；分支名不在这一层拼 |
| `baseRef` 的语义 | S5 D2 的 `resolve_commit` + V03 `AllocationRequest.base_sha` + 07 §2.8 + `test_v07_base_ref_seeds_the_workstream_base` |
| 租约（`runId`） | doc 19 §1 + `worktrees.lease_run_id` 的 FK（只能是 `runs` 行）+ 07 §1.3 的 `WORKTREE_BUSY` + `test_v07_busy_lease_blocks_acquire_and_reset` |
| 加/删那次迁移 | V07 D4（升级兼容）+ `gitops.worktrees.checkout_branch` + `test_v07_legacy_placeholder_checkout_is_adopted`；**绝不** reset/stash 用户的工作 |
| 加/删那次 hand-off | V07 D6 + `WorktreeProvider.rebranch` + `storage.worktree_store.retarget` + `test_v07_after_integration_the_next_workstream_reuses_the_checkout`；脏树必须继续拒（`WORKTREE_CONFLICT`） |
| 让编排器绕开这一层 | S10 D13（编排器不 import `api/*`）+ `api/app.py` 的 `TaskWorkspaceAcquirer` + `test_v07_dispatch_uses_the_same_worktree_path` |
| 错误码 | 07 §1.3 表（**不许新增**）+ `tests/test_states.py::test_no_undocumented_code_is_used` |

## 测试

- `tests/test_v07_worktree_wiring.py`（10 个用例，真内核 + 真 WS + 真 git + 真 SQLite）：提交→评审→
  集成全链路、幂等取得、D4 迁移、三个 worktree 码的真实生产者、编排器同路径、baseRef、D6 hand-off。
- `tests/test_protocol_conformance.py`（D06）：`WORKTREE_BUSY` / `WORKTREE_DIRTY` 不再声明为
  "没有生产者"，并在同一份 WS 场景里被真实流程产生。
- 层门禁：`scripts/gate-layers.py` 的 `worktree_service.py` 登记（禁 api/web/runtime/orchestrator/
  框架/子进程；放行 `gitops.worktrees` 的唯一原因是 D4/D6 的那条 checkout）。
