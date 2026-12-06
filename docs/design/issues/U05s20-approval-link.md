# U05-S20 · 从聊天审批卡一键进提交页

- **Milestone** M5 · **Slice** U05-S20（issue #145 最后一行 `todo`）· **Timeline**
  tree `tree-bc46d358dd66ab7b`, task `w3-u05s20`
- **Branch** `feat/u05s20-approval-link` · **Base** `main` `1190a003c`
- **上游**：[U05-submission-page](U05-submission-page.md)（页面、`?submission=<id>` 深链、S06 的
  真实差异、§5「缺失的帧」第 2 条）、[D04b](D04b-rpc-groups.md)（`approval.requested` /
  `approval.resolved` 的帧与重放形状）、[R05](R05-approvals.md)（`ApprovalRequest` 与
  `run.approve`，**运行期**的审批）、[U02](U02-chat.md)（审批卡样式与
  `renderApproval` / `settleApproval`）、[V04 / V07](V04-submission-review.md)（提交是
  **工作流**的对象，`submission.create` 由 Bot 自己发起）。
- **下游消费者**：聊天页面（`web/assets/chat.py` 的 `renderApproval` 与一个导航助手）与
  提交页（继续只认 `u05Open(submissionId)`，不新增第二套导航）。
- **清单行**：`docs/design/22-ui-parity-checklist.md` 的 `U05-S20`（本行翻 `done`）。

## 0. 为什么这一刀存在

提交页在 M4/M5 里已经完整（轮次、评论、决策、集成、真实的拒绝码），但**聊天里的审批卡**没有
任何入口通向它：用户在一个 Bot 的对话里看到「待批」，批准之后只能自己想起来去左栏点仓库、
再点 Pull requests、再找那一行。更糟的是，聊天里的卡和提交页可能指的是**不同的提交**——
卡上写着某一次运行，用户却在列表里点了另一行。

这一刀补三件事，并且只补这三件：

1. **生产者**：`approval.requested` 携带它**真的知道**的提交上下文（`repoId`，以及运行
   发生时该 Bot 的活跃工作流上**已经存在**的 `submissionId`）。
2. **卡片**：有 `submissionId` → 「查看提交」直接进那一单；只有 `repoId` → 「查看提交列表」
   进这个仓库的 Pull requests；两者都没有（记忆目录里的 Bot 对话）→ **不给按钮**。
3. **导航**：复用页面已有的 `u05Open(id)` / `applyRepoTab("pulls")`，不发明第二套路由。

## 1. 运行到底知道什么（先看事实，再决定字段）

提交**不是**运行创建的。`submission.create {workstreamId, title}` 是 Bot 的帧：它把 Bot 工作流
分支上的提交压成一个 squash 提交，然后开第 1 轮（V04 D1）。一次 run 在执行审批门时，可能

- 还没提交过任何东西（第一次干完活才 `submission.create`）：**没有**提交 id 可言；
- 正在改一张**已经存在**的提交（上一轮 `changes_requested`，Bot 在新 run 里补完再
  `submission.resubmit`，开的是同一单的第 k+1 轮）：这时确实有一单。

所以字段不能凭愿望写。运行期**真的能回答**的两件事是：

| 事实 | 来源 | 什么情况下没有 |
|---|---|---|
| `repoId` | `RunSpec.workspace_repo_id`（run 开始时解析到的工作区指针） | Bot 站在记忆目录（`worktreeId is None`）→ `null` |
| `submissionId` | 该 `(repoId, botId)` 的**活跃工作流**上的**活跃提交**（`open / in_review / changes_requested`） | 没工作流、没提交、提交已 `accepted / merged / rejected / abandoned` → `null` |

「活跃工作流」就是 `submission.create` 会用的那一条：`workstreams` 对 `(repo, bot)` 只有一个
`active` 行（V03 的不变量），`submissions` 对一条工作流只有一个活跃提交（V02 的部分唯一索引）。
查询因此是两跳、且都是**单行**：

```
(repoId, botId) --WorkstreamStore.active_for--> workstreamId --SubmissionStore.active_for_workstream--> submissionId
```

**被否决的方案：先造一个 id。** 给「这次 run 将要创建的提交」预分配 `sub_…` 会让卡片指向一行
尚不存在的记录；用户点进去看到「读取失败」，而提交成功后又变成另一张卡。运行不知道未来的 id，
就不写未来的 id。

**被否决的方案：字段永远 `null`。** 那是一个装着 `null` 的谎言：本刀之后仍有真实场景
（改稿 / 重开一轮）里卡片能直接进那一单，一个恒空字段等于把这条路径关掉还假装留着。

### 1.1 载荷增量（`approval.requested`）

| 字段 | 类型 | 何时有值 | 说明 |
|---|---|---|---|
| `repoId` | `str \| null` | run 在有仓库的检出里 | 与 `workspace.updated.repoId` 同源（同一个 `RunSpec.workspace_repo_id`） |
| `submissionId` | `str \| null` | 审批发生时该 Bot 的活跃工作流上已有活跃提交 | 不预分配；**没有就是 `null`** |

两个字段**总是出现**（值为 `null` 时也出现），这样客户端不必区分「旧内核没这个字段」与
「这次真的没有」。它们同时写进**持久化的 `ask` 事件**（`repo_id` / `submission_id`），
`api/protocol_events.live_frame` 从行里读回同样的两个值——直播帧与 `thread.events` 重放帧
**逐字段相等**，刷新后卡片上的入口不会消失（C11 的同一条纪律：重放不合成字段）。

## 2. 卡片的三种状态（逐字文案）

卡片比原型 `P:1121–1127` 的「提交评审卡」少两样东西（那是 `submission.review` 的对象，
聊天侧没有生产者），但**入口**是同一句 `查看提交`。

| 载荷 | 动作按钮 | 文案 | `data-approval-target` | 点击后 |
|---|---|---|---|---|
| 有 `submissionId` | `.rkb-pillbtn` | `查看提交` | `submission:<id>` | 选中该仓库 → `u05Open(<id>)` → 提交页 `data-tab="submission"` 上渲染**这一单** |
| 只有 `repoId` | `.rkb-pillbtn` | `查看提交列表` | `repo:<id>` | 选中该仓库 → `applyRepoTab("pulls")`（Pull requests 列表） |
| 两者都没有 | **不渲染任何按钮** | — | 属性不存在 | —（`rkb-approval` 卡照常可批准/拒绝） |

生产者保证 `submissionId` 必有 `repoId`（同一个 run 的同一个检出，§1）。万一载荷只有 id 没有
repo（旧数据、手工帧），卡片同样**不画按钮**：导航的第一步是「选中仓库」，没有 repo 就无从
选中——画一个点了只能 toast 的按钮，就是死按钮。

按钮的位置是 `.acts` 的第一个（`允许` 仍是 primary，`拒绝` 仍被 spacer 推到右边）；**决策
之后它不消失**——`settleApproval` 只收走三颗决策按钮，入口仍然可点（否则「已允许」的卡就再也
进不去它说的那一单）。

### 2.1 卡片必须说清自己批的是哪件事

审批（`run.approve`）批的是**这次工具调用**；提交的**评审结论**是另一张表、另一个人（或
Bot）、另一个动作。卡片不能把两者画成同一件事，所以带提交上下文的卡多一行 `.meta`：

- 有 `submissionId`：`这是工具调用的审批；提交 #<id 前 6 位> 的评审结论在提交页。`
- 只有 `repoId`：`这是工具调用的审批；这个仓库的提交列表在 Pull requests。`
- 两者都没有：不加这一行（没有提交可指，多说一句就是噪音）。

### 2.2 两个「决定」是不同的两件事（必须写下来）

| | 审批（approval） | 评审（review） |
|---|---|---|
| 回答的问题 | 这次工具调用能不能执行？ | 这次提交能不能收？ |
| 写入 | `approvals` 行（`decision: allow / deny`，`decided_by`） | `review_rounds.decision` + `submissions.state`（`accepted / changes_requested / rejected`） |
| 谁写 | 人（`run.approve`），或 `auto` 策略 | `review.decide` 的调用者（人 `human:web-ui` 或评审 Bot） |
| 页面上 | 卡片上的 `已允许 / 已拒绝` | 提交页评审线程里的决定标签 |
| 能推出另一件吗 | **不能**：允许写文件 ≠ 通过评审；拒绝一次工具调用也不让提交变成 `rejected` | **不能**：评审通过 ≠ 任何一次工具调用被允许 |

所以「两个界面从不互相矛盾」的准确说法是：**它们不会对同一件事给出两个答案**——卡片只报
审批，页面只报评审，各自带自己的来源与措辞。验收里同时断言：卡片 `已允许` 时，提交页的线程
仍然显示那一单**真实的**评审状态（例如 `待审`），两张面各自说真话。

## 3. 导航：只复用页面已有的入口

页面没有 URL 路由（tab 状态在内存里，只有冷启动读 `?page=` / `?submission=`）。因此按钮的
点击走已有的三步，不新增 hash / history：

1. 左栏仓库行（`#rail-repos-list .crepo[data-rail-repo-id=…]`）的 `click` → `selectRail("repo", id)`
   —— 这是「选中一个仓库」的唯一入口（同时把主区切到 `view-repo`）；
2. `u05Open(submissionId)` → `applyRepoTab("submission")` / `u05EnterPage()` —— 提交页已有的
   打开函数（深链 `?submission=<id>` 用的也是它）；
3. 仓库级入口用 `applyRepoTab("pulls")` —— Pull requests 列表本来就是提交行的列表（U05 §2 D1）。

**被否决的方案：`window.location = "/?submission=…"`。** 整页重载会丢掉线程的流式状态与未发出
的草稿；深链是**冷启动**的入口，不是卡片的入口。**也被否决：** 自己拼一个
`#/submission/<id>` hash 路由——页面没有 hash 路由，加一个就是第二套导航机制。

仓库不在左栏名册（理论上不该发生：id 来自 run 的真实工作区）时，助手给出 toast
`这个仓库不在左栏名册里，提交页打不开`，而不是静默什么都不做。

## 4. 验收 / 测试映射

| 断言的 | 在哪 |
|---|---|
| 生产者三种情形：有提交 / 只有仓库 / 都没有（记忆目录）→ 字段值与 `null` | `tests/test_u05s20_approval_link.py`（真 `RunsService` + 注入的假 `RunFactory` 与假 `submission_link`） |
| 持久化 `ask` 事件带 `repo_id` / `submission_id`，`thread.events` 的 `frame` 与直播帧逐字段相等（刷新不丢入口） | 同上（真 store + `event_entry`） |
| 卡片三态：`submission:` 入口 / `repo:` 入口 / **没有按钮**；`submissionId: null` 永不渲染提交链接 | 同上（`web/assets/chat.py` 的文本契约，与 U02 的页面契约同一套办法） |
| 真实浏览器：真实审批卡（真 provider stub）→ 点「查看提交」→ 提交页 `data-tab=submission` 且 `#sub-no` 的 `title` **等于** run 对应的 `submissionId`；`已允许` 之后入口仍在；仓库级入口进 Pull requests 列表；只有 `repoId` 时不出现 `submission:` 链接 | `tools/acceptance/u05_submission.mjs` 的 `from-chat` 段（清单 proof `run:u05_submission.mjs#from-chat`） |
| 提交页仍按 `?submission=<id>` 冷启动、按 id 渲染 | 既有的 U05-S01…S19 段（不动） |

证据截图：`docs/design/shots/u05/10-from-chat-card.png`（真审批卡上的 `查看提交` 与那句「这是
工具调用的审批」）、`docs/design/shots/u05/11-from-chat-submission.png`（点进去落在
`chat entry #01M96M`，页面仍显示它自己的 `待审`）。

## 5. 已知边界（如实写，不吸收）

| # | 边界 | 为什么可以这样 |
|---|---|---|
| 1 | 运行**将要创建**的提交 id 在审批时不存在，卡片只能给仓库级入口 | 见 §1「先造一个 id」被否决；提交创建后，列表里就是真实的一行 |
| 2 | `submissionId` 的解析是 `(repoId, botId)` 的**活跃工作流**上的活跃提交，不是「这个检出上的一切」 | 工作流是提交的父对象（`submission.create` 的参数就是 `workstreamId`）；同一 `(repo, bot)` 的活跃工作流按 V03 是单行 |
| 3 | 记忆目录里的 Bot 对话永远没有入口 | 没有仓库就没有提交页可进；按钮会是一个死链接，本刀明确不画 |
| 4 | 重放依赖**持久化的事件载荷** | 旧内核写下的 `ask` 事件没有这两个键 → 重放帧给 `null` → 卡片无入口；不拿运行时的当前状态去补造历史 |
