# 03 · integration — 维护者集成：ff-only、受保护路径、原子更新 main（V05）

> Layer **L3**（`integration_service.py` 编排）+ **L0**（`domain/integration.py` 纯 gate 词汇、
> `storage/integration_store.py` 持久化、`gitops/branch_advance.py` git 写面）·
> 447 + 207 + 303 + 786 lines · Upstream: [module index](README.md) · Related:
> [submissions](submissions.md)（V04：提交/轮次/策略 gate —— 本刀复用它的受保护路径匹配器与
> blocker 码）、[worktree-provider](worktree-provider.md)（V02：`release`，脏工作区保留）、
> [workstreams](workstreams.md)（V03：`active → merged`）、[gitops](gitops.md)（`repo.py` 的只读
> 事实：`is_ancestor` / `diff_paths` / `resolve_commit`）、[storage-db](storage-db.md)（v9 `submissions` /
> `workstreams` / `audit_log`）、[19 §4–§5](../../design/19-repo-domain.md)、
> [20 U35/D10](../../design/20-design-freeze.md)、[V05 spec](../../design/issues/V05-integration.md)

## Responsibility

doc 19 §5 的**最后一步**：一个被接受的提交怎样变成新的 `main`。八条 gate 全过才动手，动手只有
一次 CAS：

```
八条 gate（全部求值，不短路） → audit integration.started → update-ref main <head> <old-main>
   → read-tree -u -m <head>（仅当这个检出本来就检出着 main）
   → 读回 main == head → 一个事务：提交 accepted→merged + workstream active→merged + 成功审计行
   → V02 release（清租约、保留脏字节）→ 事件 integration.succeeded
```

任何一步失败 → 记录的回滚（`update-ref main <old-main> <head>` + `read-tree`）→ **断言 main 回到原值**
→ 返回拒绝（`INTEGRATION_BLOCKED` + `blockers`）。`MAIN_MOVED` / `NOT_FAST_FORWARD` 是**数据**：带
`next_step=rebase_and_resubmit`，内核绝不自动 rebase（doc 19 §6、task 5）。

四个文件各管一件事：

- `domain/integration.py`（L0，纯）：八条 gate 的求值（`evaluate_integration_gates` → 冻结的
  `IntegrationVerdict`）、封闭 blocker 码（三个**复用** V04 的 `POLICY_BLOCKER_CODES`，六个是集成
  独有的）、`next_step_for`、`IntegrationRecord`、store Protocol。**无 IO**，受保护路径匹配直接调用
  `domain.submissions.protected_paths_touched`。
- `gitops/branch_advance.py`（L0，git 写）：四条命令——`symbolic-ref`（检出的是哪条分支）、
  `rev-parse --is-bare-repository`、`update-ref <ref> <new> <old>`（**CAS**）、`read-tree (-n) -u -m`。
  没有 `--force`、没有 `merge`、没有 `commit`、没有 `push`：**ff-only 在这里不是一条规则，而是唯一
  可能的形状**（一次 ref 更新）。
- `storage/integration_store.py`（L0，SQLite）：三行审计（`integration.started/succeeded/failed`）
  + 一个事务把提交与 workstream 同时置 `merged`。v10 没有集成列，`integration_sha` 记在审计行的
  payload 上（与 V04 的「每轮 head 记在 audit_log」同一条裁决）；**不改 `storage/db.py`**。
- `integration_service.py`（L3，无框架）：gate 编排、CAS、回滚、状态迁移、释放工作区、事件。
  `submission_service.py` **一个字节没改**——V05 组合 store，不调 V04 的服务。

为什么另起一个 git 写文件而不是扩 `gitops/worktrees.py`：那个文件的允许清单是「Bot 的工作区」，
V05 要动的是「`main`」；两条生命周期放进一个文件，审任何一边都得重读另一边（02-layers §2 记了
这条边）。

## Files

| File | Lines | Content |
|---|---|---|
| `domain/integration.py` | 447 | 07 码常量、`INTEGRATION_BLOCKED`、`SHARED_POLICY_BLOCKERS` / `INTEGRATION_ONLY_BLOCKERS` / `INTEGRATION_BLOCKER_CODES`、`NEXT_*`、`_NEXT_STEPS` / `next_step_for`、`INTEGRATION_GATES`、审计动作名、`IntegrationGate` / `IntegrationBlocker` / `IntegrationVerdict` / `IntegrationRecord`、八个 `_*_gate`、`evaluate_integration_gates`、`IntegrationStateError`、`IntegrationStateStore` Protocol |
| `gitops/branch_advance.py` | 207 | 30s 外壳 + 字面 argv（共用 `repo.git_env`）、`_OBJECT_ID` / `_BRANCH_SAFE`、`GitRefusedError`、`checked_out_branch` / `is_bare_repository` / `advance_branch`（CAS）/ `dry_run_reconcile` / `reconcile_checkout`、`BRANCH_ADVANCE_ERRORS` |
| `storage/integration_store.py` | 303 | `IntegrationStore`：读（`integration_record` / `accepted_decision_actor` / `submission_exists`）+ 写（`record_attempt` / `commit_integration` 一个事务）+ 幂等审计行 |
| `integration_service.py` | 786 | `IntegrationServiceError`（带 `main_before` / `main_after` / `rolled_back`）、六个注入 Protocol、`IntegrateRequest` / `IntegrationOutcome`、`IntegrationService.integrate`（gate → CAS → 回滚 → 状态迁移 → release）/ `get`、`_apply` / `_refuse_after_write` / `_rollback_after_failure` / `_unwind` / `_release` |

## 符号表（`domain/integration.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `INTEGRATION_BLOCKED` | 50 | 本刀**唯一**新增的 07 §1.3 码（409）：拒绝时用它，原因在 `blockers` | `integration_service`、D04b |
| `INVALID_PARAMS` … `INTERNAL` | 52-56 | 复用既有码（入参 / 未绑定 / 状态冲突 / git 缺失 / 超时） | 各入口 |
| `HARD_FAILURE_CODES` | 60 | 「硬失败」的码集合（与拒绝区分） | 测试的对账 |
| `SHARED_POLICY_BLOCKERS` | 76 | `MAIN_MOVED` / `PROTECTED_PATH_TOUCHED` / `REVIEWER_IS_WORKER`——**V04 的**三个码（模块级断言它们属于 `POLICY_BLOCKER_CODES`） | 两个 gate、U05 |
| `INTEGRATION_ONLY_BLOCKERS` | 81 | 六个集成独有码（`NOT_FAST_FORWARD` / `SUBMISSION_NOT_ACCEPTED` / `ALREADY_MERGED` / `WORKSTREAM_NOT_ACTIVE` / `EMPTY_DIFF` / `CHECKOUT_DIRTY`） | gate、`next_step` |
| `INTEGRATION_BLOCKER_CODES` | 93 | 封闭全集（两个 set 的并） | 断言与 D04b 的文案 |
| `NEXT_*` / `next_step_for()` | 99-104 / 213 | 下一步动作（`rebase_and_resubmit` / `clean_checkout` / `human_review` / `none`）；`MAIN_MOVED` 与 `NOT_FAST_FORWARD` 都是 rebase | `IntegrationOutcome.next_step`、U05 |
| `INTEGRATION_GATES` | 118 | 八条 gate 的**文档顺序**（U05 的 checks card） | 求值、测试 |
| `AUDIT_INTEGRATION_*` | 131-133 | 三个审计动作名（doc 19 §7 的事件名同字） | store / service |
| `IntegrationGate` / `IntegrationBlocker` / `IntegrationVerdict` | 144/153/161 | 冻结的求值结果：每条 gate 的 `ok`+`detail`、每个 blocker 的码+细节、`ok` / `gate()` / `blocker_codes()` / `next_step()` | service、U05、D04b |
| `IntegrationRecord` | 190 | 一次成功集成的账（`integration_sha` **就是**提交 head；`main_before`/`main_after`） | `get`、第二次点击 |
| `evaluate_integration_gates()` | 321 | 八条 gate 全部求值（不短路），返回 blocker 与命中路径 | `IntegrationService.integrate` |
| `IntegrationStateError` | 370 | store 的类型化失败（码是契约） | store → service |
| `IntegrationStateStore` | 383 | 持久化 Protocol（读 3 + 写 2） | `IntegrationService.__init__` |

## 符号表（`gitops/branch_advance.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `BRANCH_TIMEOUT_SECONDS` | 57 | 30s：与 `worktrees.py` 同口径（检出整棵树不是毫秒级） | `_run` |
| `_OBJECT_ID` / `_BRANCH_SAFE` | 61/65 | 只收 40/64 位小写 hex 与分支形状；**从不缩写**、从不接受 ref 名当提交 | 两个 `_check_*` |
| `GitRefusedError` | 68 | git 拒绝（非零退出，文案是我们自己的，不解析 stderr） | service 的三处捕获 |
| `checked_out_branch()` / `is_bare_repository()` | 116/131 | 「这个检出有没有检出默认分支」的两个只读事实 | `_checkout_check` |
| `advance_branch()` | 138 | **CAS**：`update-ref refs/heads/<b> <new> <old>`——doc 19 §5 的「never force」在这里是一条命令的形状 | `_apply` / `_unwind` / 测试 |
| `dry_run_reconcile()` | 161 | `read-tree -n -u -m`：**写前**回答「检出会不会接受这次更新」（脏检出在这里就被挡下） | `integrate` 的预检 |
| `reconcile_checkout()` | 174 | `read-tree -u -m`：让检出跟上 ref；有本地改动就**拒绝**（不覆盖） | `_apply` / `_unwind` |
| `BRANCH_ADVANCE_ERRORS` | 191 | 三个可翻译异常（缺 git / 超时 / 拒绝） | `_checkout_check` |

## 符号表（`storage/integration_store.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `AUDIT_INTEGRATION_FAILED` / `_AUDIT_ACTIONS` | 56/57 | 失败动作名 + 允许 `record_attempt` 的两个动作（成功只由事务写） | `record_attempt` |
| `_MSG_*` | 62-65 | 固定文案：不含路径 / 用户输入 / SQL（05 §4.2） | 所有拒绝路径 |
| `IntegrationStore` | 68 | 自有连接 + 锁；三行审计与状态迁移的唯一写边界 | service、测试 |
| `integration_record()` | 90 | 从审计行读回一次成功集成（v10 没有列，spec D5） | `IntegrationService.get` / 第二次点击 |
| `accepted_decision_actor()` | 133 | 接受决策的 actor（doc 20 U35 的第二半：不得自批） | `distinct_maintainer` gate |
| `submission_exists()` | 154 | store 侧的廉价存在性探针 | 测试 |
| `record_attempt()` | 163 | 幂等写一行 `integration.started/failed`（同一 key 不会写两次） | `_apply` / `_fail` |
| `commit_integration()` | 189 | **一个事务**：两个条件 UPDATE（`accepted→merged` / `active→merged`）+ 成功审计行；任一不成立就整体回滚 | `_apply` |

## 符号表（`integration_service.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `_ACTOR_MAX_LENGTH` / `MSG_*` | 75-92 | 入参形状与固定文案（无路径、无用户串、无 git 本地化输出） | 各入口 |
| `IntegrationServiceError` | 95 | 类型化硬失败：码 + `main_before`/`main_after`/`rolled_back`（「没动」可从异常本身断言） | D04b、测试 |
| `SubmissionFactsSource` … `WorktreeReleaseSource` | 121-148 | 六个注入面（V04 的 store、V03 的 store、V01 的 repo/policy、V02 的 `release`） | 构造注入 |
| `IntegrateRequest` / `IntegrationOutcome` | 152/168 | 入参与冻结结果（拒绝与成功同一个形状；`blocker_codes()`） | D04b、U05 |
| `IntegrationService` | 205 | 门面；注入 store / 五个读面 / release seam / clock / emit | D04b、测试 |
| `integrate()` | 241 | 校验 → 八条 gate → 检出预检 → `_apply`；拒绝返回 outcome，不走异常 | D04b、U05 |
| `_apply()` | 342 | audit → CAS → read-tree → 读回 → 一个事务 → release → 事件；每条失败路径都有归位 | `integrate` |
| `_refuse_after_write()` / `_rollback_after_failure()` / `_unwind()` | 491/526/544 | 写后失败的三段式：回滚 ref、回滚检出、证明 main 回到原值 | `_apply` |
| `_release()` | 569 | V02 `release`（保留脏字节）；失败只报告，**绝不**为此重写 main | `_apply` |
| `_require_repo()` / `_main_head()` / `_is_ancestor()` / `_diff_paths()` / `_checkout_check()` / `_merged_sha()` | 580-643 | git / 行的只读事实（全部经 `gitops`，没有第二套实现） | `integrate` |
| `_with_blocker()` / `_refuse()` / `_fail()` / `_outcome()` | 671-732 | 结果拼装与审计/事件（只有 id 与 sha，从不带路径） | `integrate` / `_apply` |

## 不变量（改这里之前先读）

1. **`main` 只有在 CAS 成功之后才会变**；CAS 之后任何失败都必须走 `_unwind`，并且**读回**证明
   `main == main_before`。删掉 `_unwind` 的调用 = 允许半更新的默认分支（反向注入 V05 #2）。
2. **`update-ref` 必须带旧值**。去掉它，并发集成会静默覆盖赢家的提交（反向注入 V05 #3）。
3. **受保护路径在集成路径上只判一次**（`_protected_gate`）；V04 的策略求值不在这条路上，D04b 也
   不重复判。短路它，受保护路径就随 ff-only 进 main（反向注入 V05 #1）。
4. **`read-tree` 而不是 `reset --hard` / `checkout -f`**：本地改动优先，拒绝而不是覆盖（doc 20 D10）。
5. **`integration_sha == submission.head_sha`**：ff-only 没有第三个提交（spec D5 有断言）。若将来
   改成 squash 集成，这个字段必须换名字，不能悄悄换语义。
6. **状态迁移的一个事务**：提交与 workstream 只有两种结局（都 merged 或都没动）。分成两个事务会
   留下「提交 merged、workstream 还 active」这种永久不一致（V03 拒绝 abandon `merged`）。
