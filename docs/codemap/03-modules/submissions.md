# 03 · submissions — 提交、评审轮次与评审策略（V04）

> Layer **L3**（`submission_service.py` 编排）+ **L0**（`domain/submissions.py` 纯词汇、
> `storage/submission_store.py` 持久化）· 794 + 995 + 1035 lines · Upstream:
> [module index](README.md) · Related:
> [workstreams](workstreams.md)（V03：分支与被派活的 Bot）、
> [worktree-provider](worktree-provider.md)（V02：检出目录、`checkpoint`、租约）、
> [storage-db](storage-db.md)（D02 的 v9 四张表 / 部分唯一索引 / `ReviewStore`）、
> [state](state.md)（D04a 的两个评审闭集）、
> [gitops](gitops.md)（`diff_stat` / `diff_patch` / `diff_paths` / `is_ancestor` /
> `squash_branch`）、[19 §3–§4](../../design/19-repo-domain.md)、
> [18 §3.2](../../design/18-schema-v8.md)、[V04 spec](../../design/issues/V04-submission-review.md)

## Responsibility

doc 19 §3 的提交与评审轮次：一个 workstream 的 WIP 被压成**一个**提交（父提交是记录的 base），
记下 `head_sha` / `base_sha` / diff 统计快照，`state=open` 并开第 1 轮；评审人评论、决策
（`accepted` / `changes_requested` / `rejected`）关掉当前轮并推动提交的状态机；`changes_requested`
之后的新提交开第 `round_no + 1` 轮，十轮封顶（超了就是 `rejected` + `ROUNDS_EXCEEDED`，可带审计覆盖）。
doc 19 §4 的评审策略以**数据**形式回答「为什么不能自动接受」：worker 权限 ≤ L1、没有碰受保护路径、
已有评审决策、base 之后 main 没动——四条 gate 各自的 `ok`/`detail` 与封闭的 blocker 码。**不集成**
（V05 的 ff-only 合并、`MAIN_MOVED` 拦截、revert 都不在这里）。

三个文件各管一件事：

- `domain/submissions.py`（L0，纯）：七状态与迁移表、`ROUND_CAP` / `ROUNDS_EXCEEDED`、评论闭集
  （`author_kind` / `severity`）与「`line` 必须带 `path`、`path` 必须在仓库内」、受保护路径匹配器、
  `evaluate_review_policy`（四条 gate → `AutoAcceptance`）、行值类型与 store Protocol。**无 IO**。
- `storage/submission_store.py`（L0，SQLite）：`submissions` + 评审**流程**写。一次决策 = 决策行 +
  轮次 `decided` + 提交迁移，**同一个事务**；轮次编号在写事务里算（`MAX(round_no)+1`）；十轮上限在
  任何写之前判；轮次的 head 与上限覆盖写进 `audit_log`（v10 没有这两列，spec D6/Q3）。
  **不改 `storage/db.py`**，schema 仍是 v10。
- `submission_service.py`（L3，无框架）：`submit` / `start_review` / `comment` / `decide` /
  `resubmit` / `abandon` / `abandon_for_workstream` / `policy` / `detail` / `diff`。git 读经
  `gitops/repo.py`，**写只经** `gitops/worktrees.squash_branch`；错误投影到 07 §1.3 的既有码；
  **不 import `api`**（D04b 接帧）。

为什么另起三个文件而不是扩 `candidates.py` / `storage/db.py` / D04a 的 `ReviewStore`：

- **候选（S11）是 M3 的旧模型**：一条候选对应一次任务、没有轮次、没有评审策略。V04 的对象是
  「一个 workstream 的一条评审请求」，状态机与轮次都是新的；`submissions` 表已经由 D02 建好
  （历史候选在迁移里被复制成 `submission_id='legacy:<id>'` 的行，`workstream_id` 为 NULL）。
- **一次决策必须同时关轮次与动提交**（doc 19 §3）。`ReviewStore`（D04a）有自己的连接、只签轮次；
  组合它会把「关轮次」和「动提交」拆成两个事务，`decide` 重放就会出现「轮次已 decided、提交还在
  in_review」。所以流程写在本模块，但**词汇不复制**：两边都调 `domain/state.py` 的同一组判定，
  `tests/test_submissions.py::test_review_vocabulary_parity_with_review_store` 证明非法值两边都拒。
- **`storage/db.py` 正被别的 lane-D 切片改**，而 V04 只要四张表 + 一行审计。

## Files

| File | Lines | Content |
|---|---|---|
| `domain/submissions.py` | 794 | 07 §1.3 码常量、`SUBMISSION_ID_PREFIX`/长度、`SUBMISSION_STATES`/`_ACTIVE`/`_DECIDABLE`/`_TERMINAL`/`SUBMISSION_TRANSITIONS`、`ROUND_CAP`/`ROUNDS_EXCEEDED`、`REVIEW_AUTHOR_KINDS`/`REVIEW_SEVERITIES`/上限、`_SAFE_PATH_RE`、`review_comment_error_code`/`title_error_code`/`body_error_code`、`protected_path_matches`/`protected_paths_touched`（`_glob_to_regex`）、`POLICY_GATES`/`POLICY_BLOCKER_CODES`、`PolicyGate`/`PolicyBlocker`/`AutoAcceptance`、`evaluate_review_policy`、行值类型（`SubmissionRecord`/`RoundRecord`/`CommentRecord`/`BotRecord`/`SubmissionStats`/`RoundOpenOutcome`）、`SubmissionStateError`、`SubmissionStateStore` Protocol |
| `storage/submission_store.py` | 995 | `SubmissionStore`：读（get/list/active/bot_facts/rounds/open_rounds/cap_reached/stats/comments/decisions/latest_decision）+ 写（insert/start_review/decide/add_comment/try_open_round/reject_for_round_cap/record_cap_override/abandonment）+ 审计台账（`_write_round_ledger`/`_audit`/`_ledger_*`）+ `_integrity_code` 冲突投影 |
| `submission_service.py` | 1035 | `SubmissionService`（submit/start_review/comment/decide/resubmit/abandon/abandon_for_workstream/get/list/active/rounds/detail/policy/diff）+ 六个注入 Protocol（`RepoFactsSource`/`RepoPolicySource`/`WorkstreamFactsSource`/`WorktreeFactsSource`/`ReviewerSource`）+ 冻结结果类型（`SubmitRequest`/`SubmitResult`/`DecisionResult`/`CommentResult`/`SubmissionDiff`/`SubmissionDetail`） |

## 符号表（`domain/submissions.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `SUBMISSION_STATES` | 96 | v9 `submissions.state` CHECK 的七个值 | store 的写前校验 |
| `SUBMISSION_TRANSITIONS` | 128 | doc 19 §3 的唯一迁移表（`accepted → merged` 只属于 V05） | `submission_transition_ok` |
| `review_comment_error_code()` | 201 | 评论的可写性（body/author/severity/`line` 需要 `path`/路径必须在仓库内） | service 的 `comment` |
| `evaluate_review_policy()` | 431 | 四条 gate + 文档化的降级（`auto` → `assisted`/`manual`）+ blocker 列表 | `submission_service._policy_for` |
| `RoundOpenOutcome` | 615 | `(round, cap_reached, round_no)`：上限拒绝时**什么都没写** | service 的 `resubmit` |
| `SubmissionStateStore` | 630 | 持久化 Protocol（读 11 + 写 9） | `SubmissionService.__init__` |
| `INVALID_PARAMS` … `INTERNAL` | 46-53 | 本刀**可能**发出的 07 §1.3 码（不加新码） | store / service / 测试 |
| `SUBMISSION_ID_PREFIX` / `SUBMISSION_ID_LENGTH` | 60-62 | `sub_` + ULID（与 `ws_`/`wt_`/`cand_` 同一种行前缀） | id 工厂与校验 |
| `new_submission_id()` / `is_submission_id()` / `normalize_submission_id()` | 69-83 | 生成、形状判定、大小写归一（防两行） | service 的 id 入口 |
| `SUBMISSION_ACTIVE` / `SUBMISSION_DECIDABLE` / `SUBMISSION_TERMINAL` | 108-114 | 「活跃 = 一 workstream 一条」（D02 部分唯一索引的集合）/ 可决策的两态 / 三个终态 | store / service / U05 |
| `ROUND_CAP` / `ROUNDS_EXCEEDED` | 139-144 | 十轮上限与其原因字符串（**策略数据**，不是 07 码） | store 的上限判定、D04b 的文案 |
| `submission_transition_ok()` / `round_cap_reached()` | 153-166 | 迁移判定（未知状态 fail closed）/ 「下一轮会超上限吗」 | store 的写前检查 |
| `REVIEW_AUTHOR_KINDS` / `REVIEW_SEVERITIES` / `BLOCKING` | 177-182 | `review_comments` 的两个闭集（`blocking` 是 V05 唯一会因此拒绝集成的值） | `review_comment_error_code`、V05 |
| `protected_path_matches()` / `protected_paths_touched()` | 301/315 | doc 19 §4 的 glob 匹配（`**`/`*`/`?`，无通配的目录名递归匹配）与「哪些改动路径命中了」 | 策略 gate、V05 |
| `POLICY_GATES` / `POLICY_BLOCKER_CODES` | 351/337 | 四条 gate 的名字（文档顺序）与封闭的 blocker 码 | `evaluate_review_policy`、U05 |
| `PolicyGate` / `PolicyBlocker` / `AutoAcceptance` | 363/372/380 | 冻结的求值结果：每条 gate 的 `ok`+`detail`、每个 blocker 的码+细节、`effective`/`auto_allowed` | service 的 `policy`、U05/V05 |
| `SubmissionRecord` / `RoundRecord` / `CommentRecord` / `BotRecord` | 535-593 | 四张表（+审计补的 head）的不可变快照 | store / service / D04b |

## 符号表（`storage/submission_store.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `_integrity_code()` | 180 | SQLite 冲突 → 冻结码（`submissions.workstream_id` → `BUSY`） | `insert` / `add_comment` |
| `SubmissionStore` | 198 | 自有连接 + 锁；四张表的唯一写边界 | service、测试 |
| `insert()` | 362 | **`BEGIN IMMEDIATE` 里**预检查 + INSERT 提交与第 1 轮 + 台账 | `submit` |
| `try_open_round()` | 441 | 在写事务里算轮号：超上限就什么都不写（`cap_reached=True`）；否则开轮 + 提交 → `in_review` | `resubmit` |
| `reject_for_round_cap()` | 513 | 上限命中：`rejected` + 审计行（`reason=ROUNDS_EXCEEDED`） | `resubmit` |
| `record_cap_override()` | 557 | 覆盖上限的审计行（actor + reason，幂等） | `resubmit(override_cap=True)` |
| `start_review()` | 575 | `open → in_review`（幂等），记 reviewer 到**开着的轮次** | `start_review` |
| `decide()` | 620 | 决策行 + 轮次 `decided` + 提交迁移，**同一事务**；非 `open|in_review` / 无开着的轮 → 拒 | `decide` |
| `add_comment()` | 703 | 只往**开着的轮次**追加评论（按 `round_no` 指定别的轮也必须是开着的） | `comment` |
| `abandonment()` | 764 | `active → abandoned` + 开着轮次 `abandoned`（条件 UPDATE，幂等） | `abandon` |
| `_SUBMISSION_COLUMNS` / `_ROUND_COLUMNS` / `_COMMENT_COLUMNS` | 71-78 | doc 18 §3.2 的列清单（读顺序的唯一来源） | 全部 SELECT |
| `AUDIT_ROUND_STARTED` / `AUDIT_ROUND_CAP_OVERRIDE` / `AUDIT_SUBMISSION_REJECTED` | 85-87 | 三个审计动作名（spec D6/D7） | 台账读写 |
| `_MSG_*` | 90-100 | 固定文案：不含路径 / 用户输入 / SQL（05 §4.2） | 所有拒绝路径 |
| `get()` / `list_for_repo()` / `active_for_workstream()` / `bot_facts()` | 237-263 | 读提交、按仓库列、活跃提交、Bot 的三件事 | service 的查询与策略 |
| `rounds()` / `open_rounds()` / `cap_reached()` / `stats()` | 277-318 | 轮次（含台账 head）、开着的轮次、上限、统计快照 | `policy`/`detail`/`diff`/`resubmit` |
| `comments()` / `decisions()` / `latest_decision()` | 324-352 | 一轮的评论/决策、最近一次决策（gate 的输入） | `detail` / `policy` |
| `_write_round_ledger()` / `_audit()` / `_ledger_heads()` / `_ledger_stats()` | 858-970 | 审计台账的写与读（v10 没有 per-round head 列，spec D6） | `rounds`/`stats`/`diff` |

## 符号表（`submission_service.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `SubmissionServiceError` | 126 | 类型化失败：`code` 是契约 | D04b、测试 |
| `SubmissionService` | 248 | 门面；注入 store / 五个读面 / clock / emit / id 工厂 | D04b、测试 |
| `submit()` | 319 | 校验 → 压成一个提交 → 落行 + 开第 1 轮 + 两个事件 | D04b、U06 |
| `resubmit()` | 523 | 新 head → 第 N+1 轮；上限命中 → `rejected` + `ROUNDS_EXCEEDED`；覆盖需理由 + actor | D04b、U05 |
| `diff()` | 693 | 全量 `base..head` 或第 N 轮 `previous..head`（走 `gitops`，无第二套实现） | U05 |
| `_REPO_ID_RE` / `_BOT_ID_MAX_LENGTH` / `COMMIT_SUBJECT` / `DEFAULT_DIFF_BYTES` | 87-94 | 入参形状、squash 的提交信息（内核生成，无用户文案）、patch 字节上限 | 各入口 |
| `MSG_*` | 98-123 | 常量文案：无路径、无用户串、无 git 本地化输出 | 所有错误 |
| `RepoFactsSource` / `RepoPolicySource` / `WorkstreamFactsSource` / `WorktreeFactsSource` / `ReviewerSource` | 139-172 | 五条注入读面（`RepoStore`/`RepoBindingStore`/`WorkstreamStore`/`WorktreeStore` 结构性满足；reviewer 由调用方给） | 构造注入 |
| `SubmitRequest` / `SubmitResult` / `DecisionResult` / `CommentResult` | 176-205 | 入参与冻结结果 | D04b |
| `SubmissionDiff` / `SubmissionDetail` | 213/238 | U05 渲染用的 diff（全量 / 每轮增量 / `available=False` 的原因）与一页详情 | U05 / D04b |
| `start_review()` / `comment()` / `decide()` | 395/424/479 | `review.start` / 评论 / 决策（决策前拒绝「workstream 已被 abandon」的情形） | D04b、U05 |
| `abandon()` / `abandon_for_workstream()` | 604/622 | 放弃提交（关开着轮次）/ V03 的接入点 | D04b、V03 |
| `policy()` / `detail()` | 628/303 | 四条 gate + 生效模式 / 一页所需的全部数据 | U05、V05 |
| `_policy_for()` / `_maintainer()` / `_changed_paths()` / `_main_head()` | 632-681 | 策略求值要读的四个事实（reviewer 名册、改动路径、main 的 head） | `policy` |
| `_prepare_head()` / `_prepare_resubmission()` / `_squash()` | 800-842 | 检出校验 + squash（base 是否保留/采纳的判定在 `_prepare_resubmission`） | `submit`/`resubmit` |
| `_checkout_of()` / `_head_of_checkout()` / `_stat()` / `_is_ancestor()` | 862-897 | 检出目录、HEAD、统计、祖先判定（都经 `gitops`/`gitops.worktrees`） | 三个提交入口 |

## 为什么这么写（被推翻的方案）

**1. 为什么不是 `ReviewStore` 加几个方法。** 见上：一次决策 = 轮次 + 提交两个写，必须同事务；两个
连接做不到。分工写在 [02-layers](../02-layers.md) 的边上，等价性由 parity 测试守。

**2. 为什么 squash 用 `commit-tree` + `update-ref`，而不是 `rebase -i` / `reset --soft`。**
`rebase -i` 要交互或 `GIT_SEQUENCE_EDITOR`，`reset --soft` 会动工作区与索引，两者都比"读 tree、
造一个父提交是 base 的新提交、CAS 移动 ref"危险得多。CAS（`update-ref <new> <old>`）还顺手挡住了
「压的过程中别人又提交了」：ref 已经不是读到的那个值，git 直接拒绝，服务翻成 `WORKTREE_CONFLICT`。
代价是**WIP 提交的 message 丢了**——这正是 doc 19 §1/§3 要的（WIP 是本地临时提交），文件一个都没丢
（测试对比 tree）。

**3. 为什么每轮增量用两点 `prev..head` 而不是 S5 默认的三点 `a...b`。** S5 的 `a...b` 是「共同祖先
→ head」：两个提交各有历史时（第一轮 head 与第二轮 head 都挂在同一个 base 上），三点会把**两个 head
之间**的差异算成「base 祖先 → 新 head」，于是第 2 轮的 delta 里出现第 1 轮的全部改动——实测过
（`test_changes_requested_opens_the_next_round` 的第一版就是这么红的）。所以 `diff_*` 加了
`three_dot` 开关，V04 一律传 `False`；S5 的两个调用方行为一个字节没变。

**4. 为什么轮次 head 记在 `audit_log` 而不是加一列。** v10 冻结，`review_rounds` 没有 `head_sha`；
「按提交链推第 N 轮」在 rebase 之后不成立（base 换了）。台账是最小侵入且幂等的（`INSERT OR IGNORE`
+ 确定性 `audit_id`），缺失时 `diff()` 诚实回 `available=False`，Q3 记了将来加列的选项。

**5. 为什么受保护路径命中是 `assisted` 而不是 `manual`。** doc 19 §4 的表写 `manual`、紧接着的正文
写「auto falls back to assisted when a path matches」。两句都要满足的读法是：**模式**降级到
`assisted`，而**路径 gate** 在任何模式下都阻断自动集成（U05-S17 明确要求「每种模式都不可集成」）。
本刀按正文实现并把这条裁决记进 spec D5/Q4，等 wave lead 确认。

**6. 为什么 reviewer 是注入的。** V04 没有维护者名册（Bot 只在 `bots` 表里、没有"谁会 review"的
字段），自己按仓库猜一个 Bot 当 reviewer 会把策略结论变成编造。`ReviewerSource` 把这一读面交给
调用方（D04b/U09 接真名册），没给就是 `NO_REVIEWER` + `manual`——失败即收紧。

## 被删掉/退回去的方案

- **「提交即 `in_review`」**：doc 19 §3 的状态图里 `open --review.start--> in_review` 是一条独立边，
  而任务要求「submit … `state=open`」。折中是：提交后提交行是 `open`、**第 1 轮已经开着**，所以决策
  不需要先 `start_review`；`start_review` 只是把提交行推到 `in_review` 并记 reviewer（幂等）。
- **「一轮多决策」**：doc 19 §3 的每条边都是一次决策；多轮才有多个决策。store 在写事务里拒绝
  「提交已 `accepted`/`rejected` 还想再决策」。
- **「`line` 可以没有 `path`」**：那样 U05 会把评论渲染在错的 hunk 上，比不显示更糟，直接拒。

## 测试

| 测试 | 守什么 |
|---|---|
| `tests/test_submissions.py`（57 条，真 git + 真 SQLite + V02 provider + V03 service） | §4 边界矩阵 B1–B46 与 §5 验收 A1–A32 |
| `tests/test_reverse_checks.py` 的 `V04 #1`（组合）+ `V04 #2` | 「一个 workstream 一条活跃提交」（两道锁一起拆才红）/ 十轮上限（SQLite 没有上限，store 是唯一守卫） |
| `tests/test_review_vocabulary.py`（D04a 既有） | `ReviewStore` 的两个闭集——V04 与它共用判定（parity 测试） |

## 改动影响

改这个模块要连带看：

- **`gitops/repo.py` 的 diff 家族**：`three_dot` 是**语义开关**，V04 的三个调用点全部传 `False`；
  换回默认会让每轮增量变成"全量"。
- **`gitops/worktrees.squash_branch`**：这是本刀唯一的 git 写。它拒绝非对象 id、非安全分支名；
  改它要重跑 `tests/test_workstreams.py`（V03 也走同一个写面模块）与 `test_submissions.py`。
- **`storage/db.py` 的 `submissions_active_per_workstream`**：V04 的一道锁。删/改它必须同时改
  `SubmissionStore.insert` 的预检查，否则会退化成单锁（反向注入 V04 #1 就是这条）。
- **`domain/state.py` 的评审闭集**：V04 的 store 与 D04a 的 `ReviewStore` 都调它；改词汇要同时改
  两处调用与 parity 测试。
- **`repos.review_policy` / `protected_paths_json`**：策略 gate 的输入，来自 V01 的
  `RepoBindingStore`；`'[]'` → 默认列表的规则在 `domain/repos.resolve_protected_paths`，别在这里重写。
- **D04b**：`submission.*` / `review.*` 帧、camelCase 载荷、`ERROR_TEXT` 行都还没做；本刀只有类型化
  错误与事件名。
