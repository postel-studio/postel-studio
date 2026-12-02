# 03 · assets — `src/postel_studio/web/assets.py`

> 层 L4 · 15366 行 · 上游：[模块索引](README.md) · 相关：[03-ui-spec §2/§4.4](../../design/03-ui-spec.md) · [06-pitfalls T8/T9/T27](../06-pitfalls.md)
> ⚠️ **本模块是 Code Map 里覆盖最薄的一块**：JS 的 DOM 行为没有自动化测试。见 §测试。

## 职责

一个 Python 字符串常量（HTML + CSS + 内联 JS），加一个填占位符的函数。
**不引入前端构建链**（S1 禁止事项，D6 不变）。

S4 起主区有「分支」面板（D6 的 DOM 契约）：左栏仓库行可选中（鼠标 + 键盘）→ 发
`repo.branches` → 渲染分支列表 / 空态 / 错误 / 断连回 idle。

S5 起主区还有「差异」面板（D9 的 DOM 契约）：点分支行（鼠标 + 键盘）或手填两个 ref →
发 `repo.diff` → 统计串 + 逐行着色 patch / 截断提示 / 按码映射的错误 / 断连回 idle。
**diff 是不可信文本**（文件名可以是 `<script>`）：进 DOM 一律 `textContent`，全页零 `innerHTML`。

S6 起左栏还有「Bots」区、主区还有只读的「Charter」面板（D8 的 DOM 契约）：点仓库行 →
`bot.list` → 一行一个 Bot（名字 / 权限徽标 / charter 摘要）→ 点 Bot 行（鼠标或 `Enter`）→
`memory.charter.get` → 全文 `<pre>` + 记忆目录绝对路径。**charter 是用户可编辑文本 = 不可信**：
只进 `textContent`，同样零 `innerHTML`。

S18 起每个面板都有**明确的空态**（候选/审计/上下文是新增的三个），错误文案只有一份
（`api/errors.py` 注入）；断线分「连不上」与「连上后掉线」两种说法；L0 Bot 的派活按钮
旁边给出原因；整页颜色收进 `:root` 变量，浅色/暗色两套 token 由 `prefers-color-scheme`
切换（对比度由 `tools/acceptance/s18_states.mjs` 实测）。

U01a 起页面是**聊天优先壳**（D29 原型 = 验收基线）：`<body class="shell">` 是
`grid-template-columns: var(--rail) 1fr`，左栏 `<aside class="rail crail" id="rail">` 三段
（Bots 含分组 / 群聊 / 仓库），主区 `<div id="main-pane" data-view>` 四个视图（empty / bot /
group / repo，repo 的第一个 tab 是 **Bots**）。三段的数据来自 D04 的 `bot.list`（无 repoId →
全局名册）/ `folder.list` / `group.list` / `repo.list`，每段一套 `data-state`
（loading / ready / empty / error / disconnected）；分组折叠是 `.bot-folder.closed` 的类开关，
过渡值逐字抄原型（max-height .22s cubic-bezier(.2,.8,.2,1) + opacity .18s），折叠集合存
`localStorage` 的 `postel.rail.folders`（顺序仍由服务端 `folder.position` 决定）。

**M3 的 12 个面板没有被删**：它们原样留在 `<section id="workbench">` 里（一个标了「内核工作台」
的过渡区），S3–S18 的浏览器脚本按这些 id 点，删掉就是一次功能回归。U02–U07 把它们吸收进
上面的视图，U09 收尾删除。规格 §2 D9 写明了这个裁决与代价。

三段的行都是**原生 `<button>`**（原型 :867 也是 button）：Enter/Space 由平台给，方向键在
`.folder-h` / `.cbot` / `.cgroup` / `.crepo` 之间按文档顺序移动、两端夹住。焦点环用原型的
`--link` 推导（原型是点击稿没有焦点样式），只在 `:focus-visible` 出现。

U01b 起壳的**后半边**也在这份字符串里（规格 `docs/design/issues/U01b-shell-motion.md`）：

- **拖拽 + FLIP**：三种行 `draggable`，落点按行中线算（`dragAfterElement`），每行位移用**内联
  transform** 做 FLIP（`.18s cubic-bezier(.2,.8,.2,1)`，`260ms` 清场）——不是 CSS 类，否则同一段
  动效会有两套实现。跨分组落点发真帧 `bot.update{botId,folderId}` 并重读名册；**没有内核帧**的
  三种移动（同列排序 / 拖出分组 / 群聊与仓库排序）走「如实还原 + toast」，绝不本地假持久化
  （规格 §2 D3 / §7）。
- **键盘替代路径**：`Alt+↑/↓` 列表内、`Alt+Shift+↑/↓` 跨分组，与拖拽共用 `commitRowMove` /
  `playRowFlip`（原型没有键盘路径，这是 U01a「键盘可达」要求的补全）。
- **`+` 菜单**：`#newmenu` 五条（`导入智能体` 是**禁用 + M5 标签**，不是占位 toast），搜索**真的筛**，
  `↑/↓`+`Enter`/`Escape`/外部点击全通。
- **四个居中弹窗**：新建 Bot / 群聊 / 分组 / 添加仓库，共用 `.modal` 语言（`fadeIn` 遮罩 +
  `popIn` 面板）+ Q5 的 ~`140ms` 退出动画 + Q6 的 `✕`/遮罩/`Escape` 三条关闭路径 + 焦点陷阱与归还。
  写动作全部走真帧（`bot.create` / `folder.create` / `group.create` + `group.members.add` /
  `repo.bind`）；D04 没有的字段（`#repo-upstream`）如实说"未发送"。
- **右栏收起**：`.side-toggle` 切 `body.side-hidden`，`#view-bot .rkb` 从 `minmax(0,1fr) 344px`
  收到 `minmax(0,1fr) 0px`（对话列**实测变宽 344px**），面板 `opacity .16s` + `pointer-events:none`；
  状态按界面（bot / code）存 `localStorage["postel.side.hidden"]`，`?side=hidden` 是演示钩子。
- **toast**：`toast(text)` 追加 `div.toast`，`2400ms` 自动移除（`toastIn` 关键帧，见 06 T63）。

## U02 · 会话表面（Bot / 群聊 / 仓库 Bots）

U02 把三个"会话"面收成**一个渲染器**：`chatSurfaces.{bot,group,repo}` 是三个 surface 描述符，
除 DOM 引用与文案外没有别的差别（规格 D1）。数据只走帧，DOM 是 `surface.messages` 的投影。

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `makeSurface(cfg)` | 8314 | surface 描述符工厂（线程 / 空态 / 跳转 / 输入 / 状态 / 草稿 / run 状态） |
| `chatSurfaces` | 8351 | 三个面的唯一实例（`bot` / `group` / `repo`） |
| `resolveThread(surface, done)` | 8378 | 先 `thread.list`，空才 `thread.create`（规格 D3；不 invent 会话） |
| `openChat(kind, targetId, name)` | 8468 | 切换会话的唯一入口（清线程、恢复草稿、更新 placeholder 与「发给谁」） |
| `loadChat` / `loadHistory(surface, beforeSeq)` | 3185 / 3209 | 解析会话 + `thread.messages`（最新一页 / `beforeSeq` 更早一页） |
| `renderMessage(surface, row, atTop)` | 9335 | 消息 + 按日历日的 `.rkb-day`（每个日期只插一次） |
| `isPinned` / `scrollToBottomIfPinned` | 3372 / 3376 | 24px 钉底阈值；不钉底时亮「跳到最新」 |
| `setChatStatus` | 9462 | 胶囊状态文案（表驱动，Q22：**不看名字**） |
| `paintSendIcon` / `syncChatComposer` | 3409 / 3432 | 一圆钮三态 + 断开禁用 + 自动长高（`CHAT_MAX_INPUT`） |
| `sendChatMessage` | 9538 | `thread.send`（群聊/仓库显式点名 `botId`）；失败把文字还回输入框 |
| `stopChatRun` | 9636 | 只发 `thread.interrupt`；「已停止」等 `run.updated` 的终态 |
| `onChatEvent(frame)` | 9666 | `thread.message.*` / `run.*` / `agent.tool.*` / `approval.*` 的分发 |
| `onAssistantDelta` / `flushStreamDeltas` / `finishAssistant` | 9452 / 9521 / 9553 | delta 只入队（`__u08Chunks`），**每帧（rAF）合并写一次**同一个 Text 节点并只钉一次底；done 时用落库正文替换。Q03 之前是每个 delta 写一次 DOM + 读一次 `scrollHeight`（60 KB 的回复 = 8 个 60–70 ms 长任务） |
| `onToolEvent` / `renderDiffCard` | 3685 / 3785 | 工具卡原地累加（按 `callId` 扫 dataset）；差异卡只认真实补丁文本 |
| `renderApproval` / `settleApproval` | 3846 / 3905 | `approval.requested` → 允许/拒绝 → `run.approve`；`approval.resolved` 原地结算 |
| `onRunUpdated` | 10084 | 运行状态机：running/waiting → 终态（含失败/停止/中断三种提示） |
| `resyncChat(surface)` | 10121 | 重连：重订 + `thread.read {afterSeq}` 按 `seq` 幂等合并 |
| `renderBotPanel` / `renderWsPane` / `renderMemPane` / `renderSettingsPane` | 4112 / 4134 / 4209 / 4237 | 右栏六页签（有帧用真数据，没帧说清楚） |
| `renderGroupPill` | 10538 | 群聊头部胶囊 + 信息栏（成员来自 `group.list`，Q21） |
| `window.__u02Drop` / `__u02ThreadId` | 3996 | **验收接缝**：模拟断网 + 暴露当前线程 id（不改产品行为） |

CSS 侧：`.chat-pill` / `.rkb-msg` / `.rkb-act` / `.rkb-diff` / `.rkb-approval` / `.rkb-sys` /
`.rkb-pill` / `.rkb-jump` / `.rkb-tabs` / `.grp-headpill` / `.repo-chat`，逐值抄原型
（`P:541–576`、`P:760–767`、`P:896–901`、`P:941–960`、`P:988–997`）。**U02 的新面单独声明
`box-sizing:border-box`**（原型的全局 reset 本页没有，见 06 T64）。

## U03 · 提及 → marker、排队规则、重试

一个输入条、三种状态（active / deleted / unresolved）、一套 chip。编码是**可见的纯名字 + 不可见
的 `<postel-m-ULID>`**（doc 14 §2，D27）：页面上的 `@` 只是显示，正文里一个 `@` 都没有。
规格：[`docs/design/issues/U03-mentions.md`](../../design/issues/U03-mentions.md)。

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `mentionUlidOf(botId)` / `mentionMarkerFor(botId)` | 5462 / 5467 | `bot_<ULID>` ⇄ `<postel-m-ULID>`（历史 id 没有 ULID → 不可提及） |
| `serializeDraft(text, mentions)` | 8557 | 草稿 → 正文：名字 + marker，锚点升序；前面没空白就补一个（G05 §9.3） |
| `mentionCandidates(surface)` / `mentionCandidateRows` | 5502 / 5537 | 作用域候选（bot=自己+同分组 / group=成员 / repo=仓库 Bot；墓碑不列） |
| `renderMentionPicker` / `closeMentionPicker` | 5577 / 5557 | 面板（`.newmenu` 语言）；空态、历史 id 禁用 + 原因 |
| `mentionTriggerAt` / `syncMentionTrigger` | 5624 / 5633 | `@query` 触发与过滤（`^|空白` 之后才算） |
| `insertMention(surface, bot)` | 8729 | 删掉 `@query`（**绝不发 @**）、锚点定在 `@` 处、10 个上限的诚实拒绝 |
| `renderMentionChips` / `applyCaretDelta` | 5684 / 5718 | 输入条 chip（头像 + 名字 + ×）；锚点跟 caret delta 走（`>` 才平移） |
| `parseBodyParts(raw)` | 5967 | `markers.parse` 的 JS 镜像：围栏/行内代码不透明，位置精确 |
| `paintMentionChip` / `appendBody` | 5889 / 5958 | 三态 chip（active 可点、deleted 灰、unresolved 保留可见名字）；正文渲染 |
| `queueItems` / `renderQueue` | 5981 / 6002 | 排队（FIFO + 位置 chip + `×` 移出）；按会话保留 |
| `enqueueDraft` / `flushQueue` | 6041 / 6067 | 回合中发送 = 排队；终态发队头，停止则 `held`，失败放回队头 |
| `renderRunFailure` / `retryRun` | 6121 / 6139 | 失败卡片 + `run.retry{runId}`（新 run，失败行不动，消息不复制） |

CSS：`.rkb-mentions` / `.rkb-mention` / `.rkb-pick` / `.rkb-mchip` / `.rkb-queue` / `.rkb-fail` /
`.rkb-code`——chip 复用 `.rkb-tag` 的 `border:1px solid currentColor` + 999 圆角，不是第二套
chip 系统（清单 §17 Q10）。验收接缝：`window.__u03LastSend`（只读，浏览器脚本拿它比字节）。

U05 起主区还有**提交页**（规格 `docs/design/issues/U05-submission-page.md`）：它是
「Pull requests」的**子页**（`data-tab="submission"`，不是第 9 个 tab；Pull requests 保持选中），
入口是 PR 列表里的真实提交行（`submission.list`）与 `/?submission=<id>` 深链。一页读七帧：
`submission.get`（头 / 轮次 / 评论 / 策略 / 集成台账）、`submission.diff`（全量 `base..head` 或
某一轮的增量 `previous head..head`）、`workstream.get`（分支与 freshness）、`bot.list`（人名）、
`worktree.get`（工作区状态）、`audit.list`（提交方 Bot 的审计行）、`repo.get`（默认分支 / 策略）。
三条纪律值得记住：

- **全量 / 增量是两个请求参数**：增量带 `roundNo`、全量不带；第 1 轮的增量**就是**全量（V04 的
  语义），页面明说，不摆两个看起来不同其实相同的视图（Q7）。
- **集成拒绝是数据不是错误**：`submission.integrate` 的拒绝走 `ok` + `integrated:false` +
  `refusalCode` + `blockers` + `nextStep`，页面逐条渲染（`MAIN_MOVED` / `NOT_FAST_FORWARD` /
  `PROTECTED_PATH_TOUCHED` / `REVIEWER_IS_WORKER` 各有下一步），不塌成一句通用失败。
- **每个写动作之后都重读**（`u05Reload` → `submission.get` + `submission.diff` + 列表计数），
  没有乐观本地状态；禁用按钮必须同屏写原因（`u05IntegrateReason` → 按钮 `title` + 可见 reason）。

没有帧的地方照旧说「没有」：CI 行写 `—`（本内核不生产 CI），轮次增量没有 per-round stat，
开新一轮的 `submission.resubmit` 只有服务方法没有 RPC 行（07 §4.14.3）——这三条在规格 §5 登记。

## 符号表（U05 · 提交页）

| 符号 | 行 | 做什么 |
|---|---|---|
| `U05_ACTOR` | 7198 | `human:web-ui`：M4 没有人的身份帧，页面如实显示这个字面量 |
| `U05_ROUND_CAP` | 7199 | `10`（doc 19 §3）；到顶后 `ROUNDS_EXCEEDED` 如实上屏 |
| `U05_DIFF_LINE_CAP` | 7200 | `400` 行的渲染上限（内核另有 8 MiB 的 payload 上限） |
| `U05_STATE_LABEL` | 6109 | 七个提交状态 → 页面标签（`open`…`abandoned`） |
| `U05_NEXT_STEP` | 7216 | `nextStep` 闭集 → 中文下一步（rebase / clean / human_review / none） |
| `u05` | 6984 | 一页的全部状态（id / detail / diff / mode / round / bots / outcome / token） |
| `u05Load()` | 7320 | 第一读：get → bot.list → 七个渲染件 → diff / workstream / worktree / audit |
| `u05LoadDiff()` | 7386 | 全量或增量的唯一请求点（`roundNo` 只在 delta 分支出现） |
| `u05RenderDiff()` | 7450 | 真实补丁逐行建节点（add/del/hunk/meta/binary）+ 截断标记 |
| `u05RenderThread()` | 7382 | 轮次 + 评论 + 回复缩进 + 计数 + 轮次上限句 |
| `u05RenderChecks()` | 6987 | 四行检查卡（CI 诚实写「—」；受保护路径/工作区/基线是真值） |
| `u05RenderAudit()` | 7435 | 提交方 Bot 的真实审计行（渲染前脱敏） |
| `u05IntegrateReason()` | 7954 | 集成按钮的禁用原因（唯一来源：按钮 title + 同屏 reason） |
| `u05RenderOutcome()` | 8031 | 集成的成功/拒绝结论（blockers + matchedPaths + nextStep） |
| `u05Decide()` | 8122 | 要求修改 / 拒绝 / 通过（说明必需，随后重读） |
| `u05Integrate()` | 8149 | `submission.integrate`（拒绝不当错误帧处理） |
| `u05Open()` | 6135 | PR 行 / 深链的入口（切到子页并读） |
| `u05EnterPage()` | 6927 | 进页/重连时的读（没有 id 时是诚实空态） |
| `u05Reset()` | 7020 | 换仓库时作废上一单（绝不把 A 仓库的提交画在 B 仓库上） |

## 符号表

| 符号 | 行 | 做什么 |
|---|---|---|
| `HEARTBEAT_INTERVAL_MS` | 49 | `1000`，心跳间隔 |
| `RECONNECT_DELAY_MS` | 50 | `500`，点重连到发起的延迟 |
| `REQUIRED_PARAMS` | 53 | 全部占位符元组（10 个；S18 加 `%%UNKNOWN_CODE_TEXT%%`） |
| `ERROR_TEXT_FALLBACK` | 69 | **绑定表单专用**的兜底（「绑定失败」）；全局码表已搬到 `api/errors.py`（S18 D1） |
| `INDEX_HTML` | 71 | 页面本体（CSS 变量 + 八个面板 + 内联 JS） |
| `error_text_json(error_text)` | 17570 | 把注入的码表序列化成 JS 对象字面量（顺带把 `</` 转义，防 `</script>`） |
| `render_index(...)` | 34 | 填占位符（**新增必填参数** `error_text` / `unknown_code_text`，由 `api/app.py` 注入） |

页面内的 DOM / JS（S3 左栏仓库区）：

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `<section id="repos" data-state="loading">` | 753 | 仓库区；**初始 `loading`** 而不是 ready（D1） |
| `#bind-form` / `#bind-path` / `#bind-button` | 755-758 | 输入框 + 「绑定」按钮（真 `<form>`，回车也能提交） |
| `#repos-error` / `#repo-state` / `#repo-list` / `#repo-empty` | 760-763 | 错误 / 连接状态 / 列表 / 空态 |
| `#status-hint` | 558 | **S18 D6**：断线原因（「内核不可达」/「连接断了」），连上即清 |
| `setState(state, text, hint)` | 12297 | 状态灯 + `#content.stale` + 断线原因 + 转给 `setRepoState` |
| `setRepoState(state, text)` | 12326 | 连接状态 → `#repos` 的 `data-state`（**一次改属性，显隐全交给 CSS**）；非 connected 时把分支/差异面板重置回 idle |
| `errorText(code)` | 12381 | 错误码 → 文案（**不看 message**；绑定表单用） |
| `renderRepos(list)` | 12389 | 一行 = 名称 + 「默认分支 X」；`li` 可选中（`tabindex` / `role=button` / `data-selected`），重建后恢复选中标记；同时把 `defaultBranch` 存进 `repoDefaultBranches` 供差异面板用 |
| `loadRepos()` | 12484 | 连上后发 `repo.list` |
| `#candidate-empty` / `#audit-empty` / `#context-empty` | 674 / 741 / 748 | **S18 D5**：三个面板的空态（只在 `empty` 态出现；idle 说"没选"） |
| `resetAudit(state, text)` / `loadAudit(botId)` | 2499 / 2506 | **S18 D5/D9**：审计的 empty 态；回调修回 `(err, data)` |
| `updateTaskPermissionNote()` | 13404 | **S18 D7**：L0 Bot 派活被拦时同屏给原因（文案取 `ERROR_TEXT.PERMISSION_DENIED`） |
| `UNREACHABLE_TEXT` / `fail(reason)` | 2921 / 2925 | **S18 D6**：连接尝试失败 → 「已断开 · 内核不可达」+ 下一步提示 |
| `submitBind()` | 14786 | 发 `repo.bind`，成功/失败各自收口 |
| `request(method, params, done)` | 14841 | 带回调的帧请求（回调拿 `data` 或**错误码**） |

S4 的分支面板（D6）：

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `<section id="branches" data-state="idle">` | 586 | 主区分支面板，位置在 `#content` 之后；初始 idle |
| `#branches-title` / `#branches-state` / `#branches-error` / `#branch-list` / `#branch-empty` | 587-591 | 标题 / 状态文案 / 错误 / 列表 / 空态（DOM 契约，id 不许改） |
| `BRANCH_ERROR_FALLBACK` | 4396 | 分支面板**自己的**兜底「读取分支列表失败」（不用 `ERROR_TEXT_FALLBACK`） |
| `branchErrorText(code)` | 12500 | 错误码 → 中文；表外走分支自己的兜底 |
| `resetBranches(state, text)` | 12508 | 清空列表 + 回指定 state；断连时 `idle` + 「已断开：分支列表未知」 |
| `applyRepoSelection()` | 12519 | 左边行 `data-selected="true"`（选中标记只在这一个函数里打/清） |
| `renderBranches(list)` | 12534 | 一行 = `.branch-name` / `.branch-sha` / `.branch-upstream`（有才建）/ `.branch-current`（仅当前）；**S5 起每行可点/键盘可达**（`tabIndex` / `role=button` / `data-selected`），重建后恢复选中 |
| `loadBranches()` | 12578 | 发 `repo.branches`；用 `branchRequestToken` 丢弃过期回包 |
| `selectRepo(repoId, name)` | 14760 | 选中仓库：更新选中态 + 标题 + **清空差异面板** + 取分支 |

S5 的差异面板（D9）：

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `<section id="diff" data-state="idle">` | 595 | 主区差异面板，位置在 `#branches` 之后；初始 idle |
| `#diff-title` / `#diff-base` / `#diff-head` / `#diff-compare` / `#diff-state` / `#diff-error` / `#diff-truncated` / `#diff-stat` / `#diff-patch` | 596-607 | 标题 / 两个 ref 输入 + 对比按钮 / 状态文案 / 错误 / 截断提示 / 统计 / patch（DOM 契约，id 不许改） |
| `DIFF_ERROR_FALLBACK` / `DIFF_HINT` | 831-832 | 差异面板自己的兜底「读取差异失败」/ 初始提示文案 |
| `repoDefaultBranches` | 4415 | `repoId → defaultBranch`（点分支行时 base 的来源；`null` = HEAD 游离） |
| `selectedBranchName` | 4416 | 当前点选的分支行（列表重建后恢复 `data-selected`） |
| `diffErrorText(code)` | 12616 | 错误码 → 中文；表外走差异面板自己的兜底 |
| `diffTitleText()` | 12620 | `差异` / `差异 · <repoName>`（`textContent`，不拼 HTML） |
| `clearDiffContent(state, text)` | 12625 | 清空统计/patch/错误/截断 + 回指定 state；`diffRequestToken += 1` 让在途回包作废 |
| `applyBranchSelection()` | 12639 | 分支行 `data-selected` 的唯一打/清点（重建后恢复） |
| `resetDiff(state, text)` | 12652 | 切仓库 / 断连的收口：清分支选中 + `clearDiffContent` |
| `diffLineKind(line)` | 12660 | **按 D9 的顺序**分类：meta（`diff --git`/`index`/mode/`\\`）→ hunk（`@@`）→ meta（`+++ `/`--- `）→ add → del → ctx |
| `renderDiffPatch(patch)` | 12672 | 一行一个 `<div class="diff-line diff-<kind>">`，文本 `textContent`（不可信） |
| `diffStatText(stat)` | 12684 | `<N> 个文件 · +<X> −<Y>`（U+00B7 / U+2212） |
| `requestDiff(base, head)` | 12689 | 发 `repo.diff`；`diffRequestToken` 丢弃过期回包；处理 truncated / 空 patch |
| `selectBranch(name)` | 12728 | 点分支行：填两个输入框；默认分支本身 / 无默认分支 → idle + 文案、**不发请求** |
| `submitDiff()` | 12748 | 手填表单：trim 后为空 → `#diff-error`「请填 base 和 head」、state 不变 |

S6 的 Bots 区与 charter 面板（D8）：

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `<section id="charter" data-state="idle">` | 611 | 主区 charter 面板，位置在 `#diff` 之后；初始 idle |
| `#charter-title` / `#charter-state` / `#charter-error` / `#charter-memory` / `#charter-content` | 612-624 | 标题（`Charter` / `Charter · <bot>`）/ 状态文案 / 错误 / `记忆目录：<绝对路径>` / 全文（**一个 `<pre>` + `textContent`**） |
| `<section id="bots" data-state="idle">` | 712 | 左栏 Bots 区，位置在 `#repos` **之前**（03-ui-spec §2：左栏上 Bot / 下仓库） |
| `#bots-title` / `#bots-state` / `#bots-error` / `#bot-list` / `#bot-empty` | 713-717 | 标题 / 状态文案 / 错误 / 列表 / 空态（DOM 契约，id 不许改） |
| `botsEl` … `charterContent` | 838-848 | 两个面板的元素引用 |
| `BOT_HINT` / `CHARTER_HINT` / `BOT_ERROR_FALLBACK` / `CHARTER_ERROR_FALLBACK` | 851-855 | 提示文案与**各自**的兜底（不用绑定表单那句「绑定失败」） |
| `selectedBotId` / `selectedBotName` / `botRequestToken` / `charterRequestToken` | 856-872 | 选中的 Bot（与 repo 强绑定）+ 两个过期回包拦截器 |
| `botErrorText(code)` / `charterErrorText(code)` | 1564 / 1585 | 按码映射；`charterErrorText` 把 `INVALID_PARAMS` 翻成「找不到这个 Bot」（D6） |
| `charterTitleText()` | 12799 | `Charter` / `Charter · <botName>` |
| `resetBots(state, text)` | 12803 | 清列表 + 回 state；`botRequestToken += 1` 让在途回包作废 |
| `applyBotSelection()` | 12814 | Bot 行 `data-selected` 的唯一打/清点（列表重建后恢复） |
| `renderBots(list)` | 12829 | 一行 = `.bot-name` / `.bot-permission` / `.bot-charter-summary`；`li` 键盘可达；选中的 Bot 消失 → charter 回 idle |
| `loadBots()` | 12900 | 发 `bot.list`；`botRequestToken` 丢弃过期回包 |
| `resetCharter(state, text)` | 12992 | 清记忆目录/全文/错误 + 回 state（切仓库、断连） |
| `loadCharter(botId, botName)` | 13014 | 发 `memory.charter.get`；全文与路径只进 `textContent`（D8/D9） |
| `selectBot(botId, botName)` | 13296 | 选中 Bot → 取 charter |
| `setRepoState` / `renderRepos` / `selectRepo` | 989 / 1041 / 2864 | S6 钩子：断连重置两个面板、仓库列表重建后重取 `bot.list`、切仓库清 charter |

S8 的新建 Bot 表单与 charter 面板的权限下拉（D8）：

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `#bot-new` | 720 | 「新建 Bot」按钮；**只在 `#bots[data-state=ready]` 出现**（CSS 管） |
| `#bot-create-form` / `#bot-create-name` / `#bot-create-permission` | 721-724 | 表单（`hidden` 开关 + `[hidden]{display:none}` 显式规则）与四个选项的下拉 |
| `#bot-create-submit` / `#bot-create-cancel` / `#bot-create-error` | 731-734 | 提交（飞行中 `disabled`）/ 取消 / `role=alert` 的错误行 |
| `#charter-permission-row` / `#charter-permission` | 617 | charter 面板里的权限下拉；同样四个选项，`change` 即提交 |
| `botCreateErrorText(code)` / `permissionErrorText(code)` | 1570 / 1579 | 面板**自己的**码→文案（`ALREADY_EXISTS` / `NOT_SUPPORTED` 不进全局表） |
| `syncBotCreateButton()` | 12931 | 提交按钮的 `disabled` 只看「忙不忙 + 表单开没开」 |
| `openBotCreate()` / `closeBotCreate(silent)` | 1727 / 1738 | 开：清空 + 权限回 L1 + 聚焦名字；关：清空 + **焦点回按钮**（`silent` 不抢焦点） |
| `submitBotCreate()` | 12958 | 发 `bot.create`；成功 → 关表单 + `loadBots()`；失败 → 错误行 + 焦点回名字框 |
| `renderCharterPermission(botId)` | 13010 | 下拉的值只来自 `botPermissions`（`bot.list` 的同一份事实） |
| `submitPermissionChange()` | 13047 | 发 `bot.set_permission`；成功 → 更新徽标（`loadBots`）；失败 → **回滚下拉** + 错误行 |

## 关键决策与理由

### 为什么用 `%%NAME%%` 占位符而不是 `str.format`

页面里全是 CSS/JS 的花括号（`function () { ... }`、`@media { }`）。
`str.format` 要求把所有字面花括号双写成 `{{ }}`，**漏一个就 `KeyError` 或静默错替换**。

用 `str.replace` + `%%NAME%%` 规避。`REQUIRED_PARAMS` + 末尾的 `assert` 保证
「占位符清单」与「替换表」不会漂移。

> `test_render_does_not_confuse_braces_with_placeholders` 与
> `test_parse_page_round_trip` 守着这条。

### 为什么常量在 Python 里定义、再注入 JS

因为测试要断言它们。`%%HEARTBEAT_INTERVAL_MS%%` 让 Python 侧能：

```python
assert HEARTBEAT_INTERVAL_MS + RECONNECT_DELAY_MS < 3000  # 断连预算
```

并且 `test_page_inlines_the_same_constants_it_tests` 断言**页面里出现的数字与 Python 常量一致**
——否则测试测的是「Python 里那个数」，页面里可能是另一个数。

### 断线判定只有两种信号（都必要）

| 信号 | 何时有用 |
|---|---|
| socket 的 `close` / `error` 事件 | 内核优雅退出（SIGTERM）会发关闭帧 |
| 心跳 `system.echo` 到点没回包 | **内核被 SIGKILL 时对端不会发 close 帧**，只有心跳能发现 |

**缺任何一个都会漏判。** 这也是为什么 `system.echo` 这个方法存在——
它是通道自检，不是业务接口（07 §2.1 明确写了「不得给它加业务语义」）。

### 状态机只有一个「向下」出口

```js
function fail() {            // 唯一的「向下」出口：三态里只有已断开是终态
  clearTimers(); socket = null; setState("disconnected", "已断开");
}
```

`setState()` 里统一 `content.classList.toggle("stale", state !== "connected")` ——
**一个出口，不会只加不删**。

### 重连流程（`assets.py:15005`）

```
点按钮 → setState("reconnecting","重连中") → 等 RECONNECT_DELAY_MS
   → freshTicket():
        ① fetch("/api/where")
              - 失败 → throw
              - port !== location.port → throw PORT_CHANGED
        ② fetch("/")  → DOMParser 抠 <meta name="postel-handshake">
   → connect(ticket) → ws.onopen → setState("connected")
   catch → fail() + setNote("内核已换端口或未启动，请从启动它的终端重新打开地址")
```

**不 `location.reload()`** ——端口变了的话重载也还是旧地址，只会骗人。
`test_frontend_reports_port_change_and_does_not_guess` 断言页面里**根本没有** `location.reload()`。

### `ws://` 是硬编码的，没有 `wss://` 分支

内核只绑 `127.0.0.1` 且只讲明文 `ws://`（05 §1.1）。
S2 初版有一个 `location.protocol === "https:"` 的病态分支，**从未被执行过**，
已删除（死代码）。

> 将来做远程访问需要 `wss://` 时，**重新写**，别从 git 历史里捞回那个假分支。

### S3：左栏仓库区 —— 「没连上」与「没有仓库」必须可区分（D1）

```
连上之前 / 断连时：#repos[data-state="loading"|"reconnecting"|"disconnected"]
    → #repo-state 显示「正在加载…」/「正在连接内核…」/「已断开：内核没有连着，仓库列表未知」
    → #repo-list 与 #repo-empty 都隐藏；输入框与按钮禁用
连上只后：        #repos[data-state="ready"]
    → 发 repo.list；**拿到一个（可能为空的）数组** 才允许 `#repo-empty` 出现
```

三条实现细节，改的时候别破坏：

1. **显隐全部由 CSS 的 `#repos[data-state=…]` 规则决定**，JS 只改 `data-state` 这一个属性。
   T8 的教训（`style.display = ""` 回退到 CSS 的 `none`）在需要显隐的元素上一律不适用：
   JS 只动 `hidden` 属性（`#repos-error` / `#repo-empty`），或什么都不动。
   `setState()` 里给重连按钮的那句 `style.display = ... ? "inline-block" : "none"` 是**显式值**，
   是 S2 的写法，保留（T8 的正解）。
2. **空态只在拿到数组后才允许出现**：断连时 `#repo-empty` 必须隐藏——否则用户看到
   「还没有绑定仓库」，那是**撒谎**（D1 的原话：空 与 没连上必须可区分）。
3. **错误按码映射**（`errorText`）：`NOT_A_REPO → "不是 git 仓库"`。不把服务端 `message`
   直接贴到页面上（05 §4.2 的同一精神），表外的码给 `ERROR_TEXT_FALLBACK`。

`repo.bind` 成功后**重读** `repo.list`（而不是把返回值插进列表）：重复绑定靠这条路自然去重，
顺序也由服务端决定（`added_at`）。

### S4：主区分支面板（D6）——「点仓库 → 看到里面有什么」

DOM 契约（**id / `data-state` 值 / 类名都是契约，浏览器验收按这些点**）：

```html
<section id="branches" data-state="idle" aria-live="polite">
  <h2 id="branches-title">分支</h2>
  <p id="branches-state">从左侧选择一个仓库</p>
  <p id="branches-error" role="alert" hidden></p>
  <ul id="branch-list"></ul>
  <p id="branch-empty" hidden>这个仓库还没有任何分支（空仓库）。</p>
</section>
```

| 规则 | 实现 |
|---|---|
| `data-state` 四值 | `idle`（未选/断开）/ `loading` / `ready` / `error`；显隐全由 CSS 规则决定（T8） |
| 标题 | `#branches-title.textContent`：未选「分支」，选中后「分支 · <name>」（**不拼 HTML**） |
| 每行 | `li[data-branch-name]` 含 `.branch-name` / `.branch-sha`（8 位）/ `.branch-current`（文本「当前」，仅当前分支）/ `.branch-upstream`（有 upstream **才创建**，`null` 不建 span） |
| 空仓库 | `ready` + `#branch-empty` 可见 + `#branch-list` 空——不是 error，不是空白 |
| 失败 | `error` + `#branches-error` 显示**按码映射**的中文（复用 `ERROR_TEXT`） |
| 断连 | 回 `idle`、清空列表、`#branches-state` =「已断开：分支列表未知」——不留旧数据装新鲜 |
| 重连 | 选中仓库的 id **保留**；`setState(connected)` → `loadRepos()` → `renderRepos()` 里自动 `loadBranches()` |
| 选中仓库消失 | 回 `idle` 并清空（`renderRepos` 里 `stillListed` 判定） |

四条实现细节，改的时候别破坏：

1. **左栏仓库行是按钮**（D6）：`tabindex="0"` + `role="button"`，`click` 与 `Enter`/`Space`
   都调 `selectRepo()`；`Space` 要 `preventDefault()`（否则页面滚动）。选中标记是
   `data-selected="true"`，样式（绿字 + 左侧竖条）挂在属性上，**不在 JS 里改颜色**。
2. **`renderRepos` 是整体重建的**：重建后必须重新打 `data-selected`（`applyRepoSelection()`），
   否则每次 `repo.list`（绑定/重连）都会把选中样式冲掉——D6 点名要求恢复。
3. **错误兜底分两套**：绑定表单用 `ERROR_TEXT_FALLBACK`（「绑定失败」）；分支面板用
   `BRANCH_ERROR_FALLBACK`（「读取分支列表失败」）。把绑定那句放到分支面板上是错的
   （S4 实施时管理层补的裁决）。两套都**按码**映射，不读服务端 `message`。
4. **过期回包**：`branchRequestToken` 在每次请求 / 重置时 +1，回调里 token 不匹配就丢弃。
   否则"快速点 A→B→A"时 A 的旧回包可能覆盖 B 的结果。

**所有进 DOM 的文本都用 `textContent`**（仓库名/分支名/upstream 是用户数据），全页零
`innerHTML`——`test_page_never_builds_dom_with_innerhtml` 是这条的静态守卫。

### S5：主区差异面板（D9）——「点分支 → 看到 diff」

DOM 契约（**id / `data-state` 值 / 类名都是契约，浏览器验收按这些点**，见
[03-ui-spec §4.4](../../design/03-ui-spec.md)）：

```html
<section id="diff" data-state="idle" aria-live="polite">
  <h2 id="diff-title">差异</h2>
  <form id="diff-form" autocomplete="off">… #diff-base → #diff-head → #diff-compare …</form>
  <p id="diff-state">点左侧分支查看它与默认分支的差异，或在上方填两个 ref</p>
  <p id="diff-error" role="alert" hidden></p>
  <p id="diff-truncated" hidden>已截断：差异太大，只显示前一部分</p>
  <p id="diff-stat" hidden></p>
  <pre id="diff-patch" hidden></pre>
</section>
```

| 规则 | 实现 |
|---|---|
| `data-state` 四值 | `idle`（未选/断开）/ `loading` / `ready` / `error`；**显隐只由 CSS 的 `#diff[data-state=…]` 决定**（T8），JS 只改属性与 `hidden` |
| 标题 | `#diff-title.textContent`：未选仓库「差异」，选中后「差异 · <repoName>」 |
| 统计 | `ready` 时显示 `<N> 个文件 · +<X> −<Y>`（`·` 是 U+00B7、`−` 是 U+2212；**不是** ASCII `-`） |
| patch | `ready` 时显示；`patch === ""` 时 `hidden`（空差异只显示统计）；每行 `<div class="diff-line diff-<kind>">` |
| 行分类顺序 | **D9 的顺序不许改**：先 meta（文件头/元信息）→ hunk → `+++ `/`--- ` 仍算 meta → `+` 算 add → `-` 算 del → 其它 ctx。`+++ b/` 若先判 `+` 会变成绿色新增行（浏览器验收第 2 条专门钉它） |
| 着色 | `.diff-add{color:#3fb950}` / `.diff-del{color:#f85149}` / `.diff-hunk{color:#58a6ff}` / `.diff-meta{color:#8b949e}` / `.diff-ctx{color:inherit}`；`#diff-patch` `max-height:60vh; overflow:auto; white-space:pre-wrap`，**不设固定宽度、不假设中文宽度** |
| 截断 | `#diff-truncated` 由 `truncated === true` 打开；文案就是 HTML 里那句（**不动态拼数字**）；`#diff-patch` 仍是 `patch[:maxChars]`（可能切在行中间） |
| 错误 | `#diff-error` 按**码**映射（复用 `ERROR_TEXT`；兜底是差异面板自己的「读取差异失败」）；`BAD_REF` →「分支或提交不存在」 |
| 点分支 | `selectBranch()`：填 base=仓库 `defaultBranch`、head=该分支；**默认分支本身** → idle +「这是默认分支，选择其它分支查看差异」；`defaultBranch` 为 `null`（游离 HEAD）→ idle +「不知道默认分支（HEAD 未指向分支）…」；**这两种都不发请求** |
| 手填表单 | trim 后任一为空 → `#diff-error`「请填 base 和 head」、`data-state` 保持原样；否则发 `repo.diff` |
| 切仓库 | idle + 清空 patch/stat/error/**分支行选中**，标题跟着仓库名变（`selectRepo` → `resetDiff`） |
| 断连 | idle + 「已断开：差异未知」+ 清空（同 S4 分支面板纪律）；**重连不自动重发 diff**（diff 是查询历史动作，重放会覆盖用户正在看的对比） |
| 快速切换 | `diffRequestToken` 拦住过期回包（同 `branchRequestToken`） |
| 键盘 | 分支行 `tabindex="0"` + `role="button"`，`Enter`/`Space` 与 click 同一条路径（`preventDefault` 防 Space 滚动） |
| 安全 | 全文件 `innerHTML` 零使用（diff / charter 都是不可信文本）；静态测试钉住 |

**为什么 `repoDefaultBranches` 是「按 repoId 的 map」而不是 `selectRepo` 的参数**：S4 的
`renderRepos` → `selectRepo(repoId, repoName)` 回调形状与页面契约断言是既有资产，S5
**不改它**；默认分支在 `renderRepos` 里顺手记进 map，`selectBranch` 再按 `selectedRepoId` 取。

### S6：charter 是不可信文本，两个面板与分支/差异同源

- **全文只进 `<pre>` 的 `textContent`**：charter 是用户可编辑的 Markdown，可能包含任何字符
  （含 `<script>`）。S6 的浏览器验收专门写一段 `<script>` 进 charter 再点开，断言 DOM 里
  **没有 script 元素**。
- **显隐只由 `data-state` + `hidden`**：`#bots` / `#charter` 与 `#branches` / `#diff` 同一套
  CSS 规则，JS 不逐个 `style.display`（T8）。
- **断连清空、重连重放**（D8）：断连时两个面板回 idle 并清空；重连后若 repo 仍选中则重取
  `bot.list`，选中的 Bot 仍存在时把 charter 重放回来（charter 是静态内容，重放不会覆盖
  用户正在看的对比——这一条与 diff 的「不重放」不同）。
- **两个 token**：`botRequestToken` / `charterRequestToken` 各自拦住过期回包（快速切仓库）。

### S8：新建 Bot —— 表单只是一个动作，列表仍是事实源

- **创建成功后不在本地拼列表**：`submitBotCreate` 成功只做两件事——关表单、`loadBots()`。
  排序（`created_at, bot_id`）与徽标的事实源都在服务端，页面只负责显示。
- **改权限也一样**：`bot.set_permission` 成功后 `loadBots()` 刷新徽标，而不是直接改 DOM 文本。
  下拉的值来自 `botPermissions`（`renderBots` 时从 `bot.list` 填），所以两处永远不会说两句话。
- **失败要回滚控件**：`set_permission` 被拒时把下拉拨回服务端仍持有的值。一个"显示成改了、
  其实没改"的控件比一行错误文案更糟。
- **Escape 绑在 `document` 上**（T41）：提交时按钮会被 `disabled`（防连点），"聚焦元素被禁用"
  会把焦点丢回 `body`，绑在 `<form>` 上的 keydown 就再也收不到——真实浏览器验收当场抓到。
- **四个选项就是全部**：`L3`/`L4` 不出现，**也不灰着放**（灰掉会让人以为"以后能开"）。
  `test_page_permission_select_lists_exactly_four_levels` 静态守着两个下拉。

U01a · 聊天优先壳（左栏三段 + 选择模型 + 主区壳）：

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `:root { --rail: 300px; --tr: … }` / `body.shell` | 559-569 | 300px 轨道 + `1fr` 主区；`--tr` 与原型逐字一致 |
| `<aside class="rail crail" id="rail">` | 689 | 左栏容器（品牌块 + `.crail-body`） |
| `#sec-bots` / `#sec-groups` / `#sec-repos` | 700 / 707 / 714 | 三段；**`data-state` 归段所有**，显隐由 `.rail-sec[data-state=…]` 的 CSS 决定（T8） |
| `#rail-bots-list` / `#rail-groups-list` / `#rail-repos-list` | 702 / 709 / 716 | 行容器（只装行，不带状态语义） |
| `#rail-*-state` / `-empty` / `-error` | 703-718 | 每段的「正在加载 / 没有数据 / 读失败」；三段各有自己的兜底文案 |
| `#main-pane[data-view]` + `#view-*` | 723-786 | 主区四视图；JS 只写 `data-view` |
| `#repo-tabs` + `#pg-*` | 764-785 | 仓库视图的 8 个 tab（**Bots 第一且默认**，D14/D20） |
| `<section id="workbench">` | 788 | M3 的 12 个面板原样搬进来的过渡区（规格 D9） |
| `RAIL_STORAGE_KEY` | 4572 | `postel.rail.folders`：折叠集合的唯一键 |
| `railCollapsedIds()` / `isRailFolderCollapsed()` / `setRailFolderCollapsed()` | 1379 / 1420 / 1429 | 读一次、写每次；`localStorage` 不可用降级为全展开 |
| `botColor()` / `makeBotAvatar()` | 1441 / 1450 | Bot 身份色（服务端有 `color` 就用，否则按 id 稳定派生） |
| `setRailState(kind, state, text)` | 4710 | 段状态的**唯一写入口**（只写属性与文案） |
| `resetRail()` | 4736 | 断连收口：三段清空 + 「已断开：…未知」 |
| `makeFolder()` / `renderRailBots()` | 1533 / 1578 | `.bot-folder` 结构、折叠类开关、空分组提示；未分组 Bot 直接排在列表里 |
| `renderRailGroups()` / `renderRailRepos()` | 1605 / 1642 | 群聊（成员数）/ 仓库（Bot 数 + 默认分支，没 Bot 用 `.rt` 字母瓦片） |
| `applyRailSelection()` | 5005 | `.sel` / `aria-current` 的唯一打/清点（列表重建后恢复） |
| `selectRail(kind, id, name)` | 10562 | 选中的唯一入口：切 `data-view`；仓库行额外调 `selectRepo()`（一次选择两个界面） |
| `applyRepoTab(tab)` | 10593 | 仓库视图的 tab 切换（写 `data-tab` + `.on`） |
| `loadRailBots/Folders/Groups/Repos()` / `loadRail()` | 1797-1846 | 四个 list 帧；每段一个 token 丢过期回包 |
| `renderRepos()` 里的 `railRepos = …` | 12389 | 一次 `repo.list`，两处渲染（M3 `#repo-list` + 左栏仓库段） |

## 修改须知

| 如果你要… | 还必须 |
|---|---|
| 加占位符 | `REQUIRED_PARAMS` + `render_index` 的 `values` + `app.index()` 传参 |
| 改 `HEARTBEAT_INTERVAL_MS` 或 `RECONNECT_DELAY_MS` | **会动「≤3 秒变红」的承诺**；`test_frontend_disconnect_budget_constants` 会失败 |
| 加 DOM 元素 | 在真实浏览器里验证（见 §测试）；Web 页面无构建链，无法用 JS 单测 |
| 让页面调新的 HTTP 路由 | 注意 `/api/*` 返回**裸对象**，不套 `{data,seq}` 帧包络 |
| 在页面里放凭据 | **禁止**。只有一次性 ticket，且 60 秒失效 |
| 加左栏分区（Bot 在上 / 仓库在下，03-ui-spec §2） | 现在**只有仓库区**，没有 Bot 区（S3 不做 Bot）；加 Bot 区时 `#repos` 的 `data-state` 机制可以复用 |
| 改 `ERROR_TEXT` | `render_index` 会重新序列化；真实浏览器里验一遍（T9）。S4 补了 `REPO_NOT_BOUND`（S3 漏的），删掉它分支面板会显示「读取分支列表失败」 |
| 改 `#branches` 的 DOM 结构 / `data-state` 语义 / 行内类名 | **D6 是契约**；`node tools/acceptance/s4_branches.mjs` 与 `test_branches.py` 的页面契约用例会红 |
| 改左栏仓库行的交互（选中 / 键盘） | D6：`click` 与 `Enter`/`Space` 都要能选；`renderRepos` 重建后要恢复 `data-selected`；真实浏览器里验一遍 |
| 把分支面板的错误兜底改成 `ERROR_TEXT_FALLBACK` | **禁止**：那句是绑定场景的「绑定失败」（S4 实施裁决） |
| 改 `#diff` 的 DOM 结构 / `data-state` 语义 / 行分类顺序 | **D9 是契约**；`node tools/acceptance/s5_diff.mjs` 与 `test_diff.py` 的页面契约用例会红 |
| 让 diff 文本走 `innerHTML` | **禁止**：diff 是不可信文本（文件名可以是 `<script>`）；`test_page_never_uses_inner_html` 会红（D12 #5 的反向注入靶子） |
| 改 `#diff` 的显隐 | 只许改 CSS 的 `#diff[data-state=…]` 规则与 `hidden` 属性；**禁止**逐个 `style.display`（T8） |
| 改 `ERROR_TEXT` | `render_index` 会重新序列化；真实浏览器里验一遍（T9）。S5 补了 `BAD_REF` / `NOT_SUPPORTED` |
| 让前端直接读 git / 开新 HTTP 路由 | **禁止**（S3 D1）：数据一律走 WS 帧 |

## U04 · 仓库视图（chrome + 七页 + 11 个 Insights 子页）

规格：[`docs/design/issues/U04-repo-views.md`](../../design/issues/U04-repo-views.md)，
收尾（接帧 / 诚实空态 / 单文件视图 / G2）：[`docs/design/issues/U10-closing-sweep.md`](../../design/issues/U10-closing-sweep.md)。

| 符号 | 行 | 做什么 |
|---|---|---|
| `u04Repo` / `u04Tab` / `u04Tokens` | 4832 / 4833 / 4834 | 当前仓库载荷（`repo.get`）、当前页、加载器各自的代次号（U10 起含 issues / actions / file） |
| `u04Code` / `u04Pulls` / `u04Insights` / `u04Security` | 4836 / 4852 / 4860 / 4861 | 页缓存（换仓库时整体重置；U10 起 `u04Code` 还带 `repo.stats` 的窗口/语言/last-touch） |
| `u04Issues` / `u04Actions` / `u04File` | 4847 / 4849 / 4845 | U10：`remote.issue.list` / `task.list` 的游标页 + 单文件视图 |
| `u04RenderChrome()` | 5222 | 面包屑（GitHub 用 `remoteOwner/remoteName`，本地用 `local/<name>`）+ 可见性胶囊 |
| `u04SetTabCount(tab, count)` | 5239 | 计数胶囊的唯一写入口；`count === null` 时**删掉**胶囊。U10：Issues 只在最后一页在屏上时写总数 |
| `u04PageState(page, state)` | 5287 | 每页一个 `data-state`（idle / loading / ready / empty / error / unsupported） |
| `u04Error(page, code, retry)` / `u04ClearError(page)` | 4985 / 5004 | 错误块（按码取文案 + 重试按钮）/ 清空错误块 |
| `u04SafeOriginHref(origin)` | 5717 | **U10 / Q02 G2**：About 的 `href` 只接受 https / http(loopback) / ssh / `git@host:path`，其余返回 `""`（纯文本） |
| `u04RenderAbout()` / `u04RenderLanguages()` | 5426 / 5478 | About：origin 行（安全 href）+ Languages（`repo.stats.languages` 的条形/图例）；GitHub 绑定说「需要本地签出」 |
| `u04OpenFile(path)` / `u04CloseFile()` | 5549 / 5621 | **U10**：`repo.file` 单文件视图（binary / truncated 各有诚实话，正文只进 `textContent`） |
| `u04LastTouchFor(path, isDir)` / `u04RenderStatsNotes()` | 5110 / 5130 | **U10**：逐文件 last-touch（目录取后代最新）+ 有界窗口的诚实话 |
| `u04RenderMarkdown(host, text)` | 5546 | 极小 Markdown 子集渲染器：**只建节点 + `textContent`**，链接不做成 `href`（出口没审过） |
| `u04LoadCode()` | 5343 | `repo.branches → repo.tree → repo.readme → repo.commits → repo.stats` 五级串联，token 拦旧回包；GitHub 绑定跳过 stats |
| `u04LoadIssues(append)` / `u04RenderIssues()` | 6003 / 5970 | **U10**：`remote.issue.list`（state 筛选 + cursor 分页 + 五种 `data-state`）；本地绑定走 `unsupported` |
| `u04LoadActions(append)` / `u04RenderActions()` | 6158 / 6065 | **U10**：`task.list`（标题 = prompt 首行，`#taskId8 · baseRef · bot · 时间 · 耗时`，cursor 分页） |
| `u04LoadPulls()` | 6197 | `candidate.list` → 三种状态计数 + 行；`candidate.updated` 触发刷新 |
| `u04Redact(text)` | 6516 | 渲染前擦绝对路径 / `ghp_…` 凭据（与 `api/errors.message_safe` 同词：`<路径>` / `<凭据>`） |
| `u04LoadSecurity()` / `u04LoadSecurityPolicy()` | 6244 / 6302 | `bot.list {repoId}` × `audit.list {botId}` 合并成审计表；U10：SECURITY.md 与 Security policy 行走 `repo.file` |
| `u04RenderCommitBars()` | 6704 | 52 周柱：优先 `repo.stats.activity` 的周桶，退回逐 commit 分桶；空周 `min-height:2px` |
| `u04LoadInsights()` | 6867 | Pulse / Contributors / Commits / Community 一次填充（U10：数字来自 `repo.stats` 的一次有界读） |
| `u04EnterPage(page)` | 6920 | 切页入口：chrome + 该页自己的读帧；断连恢复后只重取**当前**页 |
| `u04ResetPanels()` | 6996 | 换仓库的整体重置（清缓存 + 让在途回包作废 + 删掉计数胶囊 + 关文件视图） |
| `u04OnConnection(state)` | 7033 | 连到仓库视图的断连横幅；断连时收起骨架（内容保留），恢复后重取当前页 |

**「没有帧」现在只留给真的没有帧的地方**：Projects、Security 的 advisories、Insights 的
overview / dependency graph / forks / usage / perf 写「（无：<frame> 未提供）」；D07 提供过的
Issues / Actions / `repo.stats` / `repo.file` 的占位文案在 U10 全部删除。Forks 是唯一的
**ruled deviation**（`todo` + `gap`）：G01 冻结的 `RemoteAdapter` 没有 `listForks`，页面上写的是
「这个适配器不暴露 fork 列表」并指名接手者，不是「该仓库还没有被 fork」。

## U10 · 收尾波次（接帧 / 左栏收起与断连 / 重放）

| 符号 | 行 | 做什么 |
|---|---|---|
| `RAIL_COLLAPSE_KEY` / `applyRailCollapsed()` / `setRailCollapsed()` | 4122 / 4132 / 4143 | 左栏收起：`body.shell.collapsed` + `--rail-min:64px`，状态存 `localStorage["postel.rail.collapsed"]` |
| `setRailOffline(offline, reason)` | 4737 | 断连行：原因 + 「重连」控件；三段仍 `disconnected`（不是空态） |
| `makeFolder(folder, bots)` | 4826 | 分组头右侧的 `+`：打开新建 Bot 弹窗并带 `folderId`（`bot.create {folderId}`） |
| `openNewBotDialog(folderId)` / `nbFolderId` | 10891 / 10870 | 新建 Bot 弹窗记住目标分组，提交时带上 `folderId` |
| `replayThreadEvents(surface)` / `replayEntry(surface, entry)` | 8949 / 8983 | **U02-S08**：刷新后重放 `thread.events`，工具卡 / 差异卡按事件时间插回（`git.diff` 的 `output` 画真补丁） |
| `renderSettings()` / `saveSettings(patch, done)` | 14825 / 14882 | **U07-S19 拆行后**：`settings.theme` 是服务端外观真值；写失败回滚并报错 |
## 测试

**本模块只被「文本断言」守着**，不是行为断言：

| 测试 | 守什么 |
|---|---|
| `test_page_declares_status_lamp_and_three_states` | 三个 `data-state` + 三个中文字面量 |
| `test_page_has_reconnect_button` | 元素存在 + CSS 缺省 `display:none` |
| `test_page_has_stale_rule_and_toggles_it_on_disconnect` | CSS 规则 + toggle 语句存在 |
| `test_frontend_reports_port_change_and_does_not_guess` | 有 `/api/where`、有 `PORT_CHANGED`、**无** `location.reload()` |
| `test_frontend_still_uses_same_origin_first` | 先 fetch 同源 |
| `test_frontend_disconnect_budget_constants` | 常量之和 < 3000 |
| `test_page_inlines_the_same_constants_it_tests` | 页面里的数字 == Python 常量 |
| `test_render_does_not_confuse_braces_with_placeholders` | 花括号不被误换 |
| `test_parse_page_round_trip` | 渲染往返 |
| `test_page_does_not_carry_the_long_term_token` | 令牌不进页面 |
| `test_unknown_method_is_unknown_method_not_subscribe` | `repo.bind` 不再是"未实现"的反例（S3 已实现） |
| `test_page_declares_diff_panel_dom_contract` | S5 D9 的 `#diff` DOM 契约（id / 初始 state / 条件元素） |
| `test_page_diff_panel_visibility_is_css_driven` | 显隐由 `#diff[data-state=…]` 决定、无 `style.display`（T8） |
| `test_page_diff_error_text_reuses_error_text_with_its_own_fallback` | 按码映射 + 面板自己的兜底（`BAD_REF` / `NOT_SUPPORTED`） |
| `test_page_diff_rows_use_text_content_and_contract_order` | 行分类顺序 + `textContent` |
| `test_page_diff_stat_and_truncation_have_exact_copy` | 统计串的 U+00B7/U+2212 与截断文案 |
| `test_page_diff_branch_rows_are_keyboard_selectable` | 分支行 `tabindex` / `role=button` / Enter-Space 同路径 |
| `test_page_never_uses_inner_html` | 全文件 `innerHTML` 零使用（D10 第 18 行，反向注入 D12 #5 的靶子） |
| `tests/test_bot_charter.py`（页面契约 3 条，S6） | 两个面板的 id/文案/顺序、行结构、charter 只经 `textContent`、零 `innerHTML` |

S3 的页面行为**没有**进 pytest（T9 的老问题，S3 也没解决）。验收 1–4 与 D1 的断连可区分
由 **`tools/acceptance/s3_bind.mjs`** 验：真 Chrome + 真内核 + 读真 DOM，**跳过而不失败**
（没 Chrome/puppeteer 时退出码 0 并说明原因）。它不是 pytest、不进依赖、不跑 CI，
用法见 [tools/acceptance/README.md](../../../tools/acceptance/README.md)。

S5 的差异面板同样只有文本断言；D11 的 10 条（点分支 → ready/stat 逐字/着色行/默认分支/手填/
BAD_REF/截断/XSS/键盘/断连）由 **`tools/acceptance/s5_diff.mjs`** 在真实 Chrome 里跑。

改了左栏的 DOM 结构或数据来源，**必须**重跑它：

```bash
bash scripts/check.sh && node tools/acceptance/s3_bind.mjs
```

### ⚠️ 这些断言证明的是「意图存在」，不是「行为正确」

`'classList.toggle("stale", state !== "connected")' in page` 只能证明**这句话在字符串里**，
不能证明**灯真的会变红**。

**真实行为目前靠人工**：用 Chrome headless + 真内核 + SIGKILL 跑一次，肉眼/脚本读 DOM。
（S2 审核时实测：变红 5~22ms、按钮出现、灰化生效、换端口时文案正确且不跳页。）

**为什么没进 pytest**：需要引入 Node + puppeteer，与「不得引入前端构建链」冲突。
**这是本文件最薄的环节，任何人接手前应知道自己站的地方有多软。**

若将来要自动化，候选路径（未实现，仅供参考）：
1. 允许一个 **dev-only** 的 Node 依赖跑 headless 验收，标记 `@pytest.mark.slow`；
2. 把状态机抽成纯函数（无 DOM 依赖）并在 Python 里用 JS 引擎跑——成本更高；
3. 用 `httpx` + `websockets` 模拟内核被杀，再用静态分析断言状态转移完整——**证明力很弱，不建议**。

### S4 的页面契约与真实浏览器验收

新增的 pytest 用例都在 `tests/test_branches.py`（**文本断言**，只能证明"意图存在"，见上面 T9 的警告）：

| 测试 | 守什么 |
|---|---|
| `test_page_declares_branch_panel_dom_contract` | D6 的 7 个 id / `data-state="idle"` / `role="alert"` / 空态文案 |
| `test_page_branch_panel_visibility_is_css_driven` | `#branches[data-state=…]` 的 CSS 规则 + JS 只改 `dataset.state` |
| `test_page_branch_error_text_has_its_own_fallback` | `REPO_NOT_BOUND` 在 `ERROR_TEXT` 里 + 分支面板用 `BRANCH_ERROR_FALLBACK`（不是「绑定失败」） |
| `test_page_repo_rows_are_keyboard_selectable` | `tabIndex = 0` / `role="button"` / `Enter`+`Space` 的 keydown |
| `test_page_never_builds_dom_with_innerhtml` | 全页没有 `innerHTML`（文本一律 `textContent`） |

真实行为由 **`node tools/acceptance/s4_branches.mjs`** 验（真 Chrome + 真内核 + 真 git：
2 个仓库、点行、读 DOM、CDP 断网看重连；**跳过而不失败**，不进依赖、不进 CI）。
改左栏/分支面板的 DOM、状态机或数据来源，**必须**重跑它：

```bash
bash scripts/check.sh
node tools/acceptance/s4_branches.mjs
```


### 候选详情卡（S11）

`#candidate`（`idle/loading/done/error`）位于 `#task` 之后：分支、`+X −Y`、`仅本地`，
点「查看差异」**复用 `#diff` 面板与 `renderDiffPatch`**，没有第二个 diff 渲染件。
`candidate.proposed` 事件只带 `{candidateId, taskId}`，细节走 `candidate.list`；
选仓库/重连时 `loadLatestCandidate()` 取最近一条，所以刷新后详情还在（页面状态本身不落盘）。
断连、换 Bot、换仓库都重置卡片（同 S10 的 `resetTask` 纪律）。


### 变更收件箱（S12）

`#inbox`（idle/loading/ready/empty/error）位于 `#candidate` 之后；入口是左栏仓库行里的
`.repo-inbox-link`（Q1 D1：不新增第 8 个 tab，v2 的 7 tab 逐字不变）。
筛选 `<select id="inbox-filter">` 的五个值对齐 `REVIEW_STATES` + `all`；筛选走服务端
`candidate.list({repoId, reviewState})`，`inboxRequestToken` 丢弃竞态回包。
相对时间是纯函数 `relativeTime(epochSeconds, nowMs)`（刚刚/分钟/小时/天）。
点行把 `taskId` 交给 S11 的 `loadCandidate()`，**不画第二个详情或 diff 渲染件**。


### 审核按钮（S13）

`#candidate-actions` 含 `#candidate-approve` / `#candidate-reject` / `#candidate-reason`；
终态由 CSS 隐藏，服务端状态机才是真正守门人。按钮按 `botPermissions[selectedBotId]`
给禁用提示（D4：UX hint，不是安全边界；S16 才做服务端强制）。**没有「合并」按钮**。
`#candidate[data-state]` 现在直接取 `reviewState`（local_only/…/rejected），
不再是 S11/S12 的 `done`。订阅 `candidate.updated` 并刷新详情与收件箱。

### S16 · 权限审计面板

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `<section id="audit">` | 738 | 审计面板（只读） |
| `badge.dataset.unavailable` | 1649 / 2489-2490 | ① `renderBots` 里不可授予的级别标「（不可用）」；② `markPermissionUnavailable` 里 FALLBACK 路径同样标 |
| `markPermissionUnavailable(botId)` | 13351 | **D6**：审计里的 `FALLBACK` 把该 Bot 徽标标「（不可用）」（判定在 1955，调用在 1993） |
| `loadAudit(botId)` | 13373 | 发 `audit.list`，逐行 `textContent` 渲染（不用 `innerHTML`）；见 FALLBACK → 标不可用 |

### S17 · 上下文来源清单

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `<section id="context">` | 745 | 注入清单面板（只读，来源 + 层级 + 字节数） |
| `resetContext(state, text)` | 13312 | 断连 / 换 Bot 时清空上下文清单 |
| `loadContext(botId)` | 13319 | 发 `memory.context.preview`，`textContent` 渲染；`truncated` 单列标红，`conflict` 警告 |

## 符号表（U01b · 拖拽 / 菜单 / 弹窗 / 右栏 / toast）

| 符号 | 行 | 做什么 |
|---|---|---|
| `FLIP_EASE` / `FLIP_MS` | 2624 / 2625 | `transform .18s cubic-bezier(.2,.8,.2,1)` / 清理内联样式的 `260ms`（原型逐值） |
| `captureRowPositions()` | 10721 | 抓每一行的 `getBoundingClientRect()`（FLIP 的"首帧"） |
| `playRowFlip(before)` | 10730 | 内联 `transition:none` + 反位位移 → `raf` 里归零 → 260ms 清场 |
| `dragAfterElement(container, y, selector)` | 10759 | 落点：指针在行中线以上就插到它前面（原型 `P:2704–2711`） |
| `updateFolderCounts()` | 10776 | 拖完立刻更新 `.fcnt` 与「空分组」提示（不靠重渲染） |
| `commitRowMove(row, container)` | 10852 | 落点唯一收口：跨分组 → `bot.update` + 延迟重读；其余 → 如实还原 |
| `scheduleRailRevert(kind, message)` | 10711 | 没有内核帧的移动：先让动效跑完，再还原 + 说明 |
| `moveRowWithin(row, dir)` | 10982 | 键盘：列表内上下移动（同一个 `commitRowMove`） |
| `moveRowAcrossFolder(row, dir)` | 10997 | 键盘：跨分组移动（会自动展开目标分组） |
| `railRowClick(kind, id)` | 4821 | 行点击的唯一入口；拖完 300ms 内的 click 不选中（U01b-S11） |
| `toast(text)` | 791 | 追加 `.toast`，2400ms 后移除；只进 `textContent` |
| `filterNewMenu()` | 11078 | `+` 菜单搜索：按子串隐藏条目 + 「没有匹配的条目」 |
| `openNewMenu()` / `closeNewMenu(restoreFocus)` | 3032 / 3040 | 开（清搜索、聚焦输入框）/ 关（还焦点给 `#new-menu`） |
| `openDialog(dlg, field)` | 11174 | 打开：记 invoker、30ms 后聚焦第一个字段 |
| `closeDialog(dlg, restoreFocus)` | 11186 | 关闭：`.closing` 跑 ~140ms 退出动画后 `hidden` + 还焦点 |
| `renderNewBot()` | 11291 | 预览头像：形状类名 + `--av` + mini 形状同色（原型 `P:2245–2253`） |
| `buildMemberPicker(host)` | 11413 | 群聊/仓库弹窗共用的成员选择器（按分组 + 整组三态） |
| `applyGroupVisibility()` | 11521 | 群聊弹窗的筛选 + 「显示已选」叠加过滤 |
| `syncGroupForm()` | 11543 | `(n)` 计数 + `#grp-create` 的 2–10 校验 |
| `SIDE_STORAGE_KEY` | 11739 | `postel.side.hidden`（按界面记的视图偏好） |
| `loadSideState()` | 11742 | 读偏好 + `?side=hidden` 演示钩子 |
| `syncSideToggles()` | 11771 | `.on` / `title` / `aria-expanded` 三处同步（原型 `syncSideToggles`） |
| `applySideState()` | 10622 | 只改 `body.side-hidden` 一个类，显隐交给 CSS |
## U01c · 左栏完整化（顶行 / 状态点 / 计数 / 页脚 / 类型 token）

U00b 把清单里 24 条 `U01a-*` 留成 `todo`：一半是"原型画了、页面没做"，一半是"CSS 在、没有
断言"。U01c 把两边都补上，并把 CSS 那半的断言收进两个共享 harness
（`tools/acceptance/u_tokens.mjs` / `u_motion.mjs`）。改这块之前先读
[`U01c-rail-completeness.md`](../../design/issues/U01c-rail-completeness.md)。

- **顶行换回原型**：`.crail-top`（搜索 / 通知 / `+`，三个 32px `.crail-ibtn`）取代了 U01a 的
  品牌块——原型左栏**没有**品牌。三颗钮都有 `title` **和** `aria-label`（U01a-S27）。
- **搜索真的筛**：`.crail-search` 的输入走 `applyRailFilter()`，按 `.nm` + `.snip`/`.grp` 匹配，
  只改 `data-filtering` / `data-nomatch` 与行的 `hidden`，**不碰 `data-state`**——"筛不到"永远
  不会被渲染成"没有数据"（两根轴互不改写，D3）。
- **通知是真计数**：`candidate.list {repoId, reviewState:"local_only"}` 逐仓库读（帧没有全局
  形式），角标 = 和；任何一个仓库读失败 ⇒ 总数未知 ⇒ **不出数字**（未知不是 0，D2）。同一个
  读数就是仓库行 `.cnt` 的来源。
- **状态点只认帧（Q22）**：`railStatusFor()` 的顺序是 活事件 > `task.latest` > `session.get`
  > 空闲；`run.started` / `run.updated` 的钩子挂在 `onMessage` 的**会话渲染器之前**（否则
  打开着的那一路会认领并 return，左栏就永远看不到那个回合）。摘要第一段就是状态文字
  （不只靠颜色）。**任何从名字推状态的写法都是缺陷**，`tests/test_reverse_checks.py` 的
  U01c #1 守着。
- **时间戳只读 `lastMessageAt`**：`thread.list {limit:100}` 一次取回（已按 desc 排序，每个键
  第一条即最新）；没有会话就留空并在 `title` 里说明为什么，绝不编一个钟点。
- **类型 token**：`--font` / `--cjk` / `--mono` 按原型 `P:11–13` 定义；`body` 用 `--cjk`、
  `body.shell` 用 `--font`（原型 `P:46` / `P:618` 的同一套覆盖）；页面里不再有第二份字面等宽栈。

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `.crail-top` / `#rail-search-btn` / `#rail-notify` / `#new-menu` | 1499-1526 | 顶行三颗 32px 圆钮（原型 `P:1019–1024`） |
| `#rail-search` / `#rail-search-input` | 1527-1531 | 筛选输入（实现出来的面：原型只画了按钮） |
| `#rail-notify-pop` / `#rail-notify-count` | 1533-1537 | 通知浮层与角标 |
| `#new-bot` / `#new-group-inline` / `.rail-empty-act` | 1546-1577 | 每段 `+` 与空态动作（都开 U01b 的四个弹窗） |
| `:root { --font / --cjk / --mono }` | 122-125 | 类型三段（原型 `P:11–13` 逐值） |
| `.cbot .right` / `.rkb-dot` / `.crepo .cnt` | 634-652 | 右列（时间 + 状态点）与待审计胶囊 |
| `railStatusFor(botId)` | 11844 | 状态点的唯一判定（活事件 > 任务 > 会话 > 空闲） |
| `applyRailMeta()` | 11860 | 把状态/时间/计数贴到**已存在的行**上（不重建 DOM） |
| `loadRailMeta()` / `loadRailSessions()` / `railLoadPerBot()` / `loadRailPending()` | 12010-12069 | 三个读：`thread.list`、`session.get`+`task.latest`、`candidate.list` |
| `railNoteRun(topic, data)` | 12099 | `run.started` / `run.updated` → 状态点（含 `runId→botId` 的记忆） |
| `applyRailFilter()` / `setRailFilter()` / `openRailSearch()` / `closeRailSearch()` | 12150-12191 | 筛选与搜索面板 |
| `renderNotifyBody()` / `refreshNotify()` / `setNotifyCount()` / `toggleRailNotify()` | 11971-12045 | 通知浮层与角标 |
| `wireRailPeripherals()`（IIFE） | 12237 | 三个入口 + 搜索/通知的开关接线 |

## U07 · 设置弹窗与主题（`#settings-modal` / `#open-settings` / 三套主题 token）

改这一块之前先读 [`U07-settings.md`](../../design/issues/U07-settings.md)：**五个真设置**各走各的
帧，其余控件一律真 `disabled` + `M5`。两条纪律最容易在这里破：

- **主题只有一个出口**：`localStorage["postel.theme"]`（只存模式 `system/light/dark`）→
  `html[data-theme]`（解析后的 `dark/light`）。浅色 token 因此有**两处**声明——媒体查询那份
  （无 JS 回退，`P:2` 的缺省也是深色，所以写成 `:root:not([data-theme="dark"])`）与
  `[data-theme="light"]` 那份（显式选择）；两份必须逐字节相同，
  `tests/test_u07_settings.py::test_page_theme_tokens_have_the_explicit_override` 守着。
- **首帧不能闪错**：`<head>` 里那段引导脚本带 `type="application/javascript"`。**不要**改成裸
  `<script>`——页面级测试按"第一个不带属性的 `<script>` 开标签"切主脚本块（U01b 的 `_js()`），
  多一个裸开标签会让几十条断言读到引导脚本。
- **服务端是唯一真值**：`settings.set` / `repo.update` 的应答整份替换 `currentSettings` / 那一行；
  失败按码报错并回滚。断连时 `settingsWritable = false` + 「已断开：设置未知」，不静默保留。

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `<meta name="postel-version">` | 81 | 版本号的唯一边界（`#st-version` 与页脚都读它，页面里不写死第二个版本） |
| 主题引导（`<head>` 内的带 `type` 的小脚本） | 83-101 | 首帧就写 `html[data-theme]`；`localStorage` 被禁 → 退 `dark`，绝不抛 |
| `:root[data-theme="light"]` / `@media … :root:not([data-theme="dark"])` | 135 / 143 | 显式选择的 token 与无 JS 回退的 token（两份逐字节相同） |
| `<div class="crail-foot" id="rail-foot">` | 1720 | 左栏页脚：`#rail-me` / `#rail-connect`（M5 禁用）/ `#open-settings` |
| `.st-panel` … `.st-empty` | 1208-1300 | 设置面板的 `st-*` 度量（原型 `P:806–849` 逐值）+ 两个新增控件 `.st-input` / `.st-pre` |
| `<div class="modal" id="settings-modal" hidden>` | 2898 | 7 项导航 + 7 个 `.st-pane` + `#st-note` |
| `THEME_KEY` / `THEME_MODES` / `REPO_POLICY_MAX` | 7186-7188 | `postel.theme` / 三档主题 / 评审策略行上限 20 |
| `systemPrefersDark()` / `resolvedTheme(mode)` / `applyTheme(mode)` | 15090-15101 | 主题的**唯一**写入口（存模式、写解析后的值） |
| `readStoredTheme()` / `bindSystemTheme()`（IIFE） | 7254 / 7264 | 读存储（坏值退 `dark`）/ Q14 的 `matchMedia` change 监听 |
| `setSettingsNote(text, tone)` / `settingsErrorText(code)` | 7288 / 7301 | `#st-note` 的唯一写入口 / 按码取 `ERROR_TEXT` |
| `setSettingsBusy(busy)` | 15178 | 一次一个写帧；断连 / 保存中 → 真控件全禁用 |
| `renderSettings()` | 15200 | 把服务端值摊到控件上（`.on` / `aria-pressed` / `已配置` / 版本号） |
| `loadSettings()` | 15232 | `settings.get`（连上就跑；token 只认最后一次回包） |
| `saveSettings(patch)` | 15256 | `settings.set` 的唯一出口（成功替换、失败回滚） |
| `loadProviders()` | 15288 | U11：`provider.list` 带回提供商/模型/密钥三态与档位，摊进模型面板（不再有第二个 `model.list` 列表） |
| `renderRepoPolicies()` / `loadRepoPolicy()` / `saveRepoPolicy()` | 7474 / 7524 / 7536 | 每仓库一行评审策略（`repo.get` 读、`repo.update` 写） |
| `loadSettingsRepos()` | 15383 | `repo.list` 给计数 + 行，顺带 `worktree.list` 计数 |
| `loadMemoryPane()` / `openCharter()` | 7574 / 7615 | charter 在面板内打开（`memory.charter.get`，只进 `textContent`）+ 注入预算 |
| `loadWorktreeCount(repos)` | 15460 | `worktree.list` 的真工作区个数（0 个也是真话） |
| `showSettingsPane(name)` | 15478 | 切 `.st-pane.on` + `#st-title` / `#st-desc`（原型 `P:2367–2380`） |
| `openSettings()` / `closeSettings(restoreFocus)` | 7687 / 7701 | 复用 U01b 的 `openDialog` / `closeDialog`（~140ms 退出 + 还焦点） |
| Escape/Tab 陷阱（`document` 上的 keydown） | 7713+ | 只在面板开着时接管；可聚焦集合**只算可见节点**（B7 的坑） |

测试与验收：[`tests/test_u07_settings.py`](../../../tests/test_u07_settings.py)（文本契约 + 真帧
round trip）、[`tools/acceptance/u07_settings.mjs`](../../../tools/acceptance/u07_settings.mjs)
（32 项 `CHECK`，真 Chrome + 真内核；缺浏览器则 `SKIP` 并 exit 0）、截图在
[`docs/design/shots/u07/`](../../design/shots/u07/)。

## U06 · 变更收件箱与派活（`#view-inbox` / `#dispatch-modal` / `.icnt`）

改这一块之前先读 [`U06-inbox.md`](../../design/issues/U06-inbox.md)。四条纪律（都是踩过坑写下的）：

- **计数是服务端的，不是数出来的。** 左栏四项 / tab 三项全部来自 `submission.list.counts`
  （未过滤的七状态计数），页面**从不**从 `ix.rows` 数数——行有 100 条上限，一筛选就对不上了。
  反向注入「把 counts 换成从 rows 数」会打红 `test_counts_come_from_submission_list_not_from_rows`。
- **派活的 taskId 只来自 `task.dispatch` 的应答。** 内核没回 id 就报错，页面不铸一个（没有
  `tsk_` 字面量、没有 ULID 生成器）；`task.updated` 只更新那条派活条。失败只进弹窗
  （`dialogError`），不碰行/计数。
- **一个 Bot 同时只有一条活动工作流。** 有活动工作流时默认选它；「自动分配」只给没有工作流的
  Bot。列表没读完（`dispatchWsLoading`）之前派活按钮保持禁用——否则用户会拿 `auto` 撞 `BUSY`。
- **没有维护者就写没有维护者。** `review.start` 之后行上的「下一步」来自 `submission.get.policy`
  （`effective` + `blockers[].code`）；M4 的 `NoMaintainerRoster` 恒为空，所以写
  `NO_REVIEWER` / `由你决定`，绝不编一个 reviewer 名字。

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `#view-inbox[data-state]` | 2799 | 收件箱的顶层视图（`data-view="inbox"`）；显隐只由 `data-state` 决定 |
| `.with-side` / `.side-nav` / `.tabbar`（U06 段） | 1751 | 复制原型的 240px + 1fr，左栏四项 + 说明 + 三格 tabbar |
| `#repo-inbox-link`（`data-inbox`） | 2171 | 仓库 chrome 的收件箱入口；**放在搜索左边**（U04-S02 量搜索贴右） |
| `#dispatch-modal` | 3117 | 派活弹窗（Q9）；`.grp-*` 语言 + U01b 的关闭路径 |
| `var IX_BUCKET` | 94 | 桶 → 状态集合：待审 = open+in_review；进行中 = in_review（子集） |
| `var IX_STATE_LABEL` | 94 | 七个状态的行标签与 `.lbl` 变体 |
| `ixSumCounts(counts, states)` | 13694 | 只从服务端 counts 求和；缺键 = 未知（不是 0） |
| `ixRenderCounts()` | 13717 | 六个 nav 数 + 三个 tab 数的唯一写入口 |
| `ixBuildRow(sub)` | 13906 | 建行（`div[role=button]`：里面还要放按钮，不能嵌套 `<button>`） |
| `ixRenderRows()` | 13985 | 按桶过滤 + 空态（页级空态 vs 筛选空态两句不同的话） |
| `ixEnrichRow(sub, force)` | 14014 | 逐行 `submission.get` 补 stat/轮次/策略（列表行没有 stat 列） |
| `ixRenderDetail(host, id)` | 14076 | 展开详情：轮次/评论/`policy`/交给评审 + 禁止原因 |
| `ixHandoff(submissionId, button, host)` | 14159 | 唯一动作 `review.start`；应答后从服务端重读列表 |
| `ixLoad(expandId)` | 14183 | `submission.list {limit:100}`；counts/rows/空态/截断一次画完 |
| `ixLoadRailCounts()` | 14328 | 每个仓库一次 `submission.list {limit:1}` 只取 counts（未知不画 0） |
| `ixApplyRailBadge(repoId)` | 14277 | `.icnt[data-inbox]` 的唯一写入口（数字/标题/已知未知） |
| `ixOpen(repoId, name)` | 14357 | 入口：选中仓库 → `data-view="inbox"` → 读这一个仓库 |
| `ixOpenDispatch()` | 14492 | 打开弹窗：`bot.list` + `workstream.list`，默认选活动工作流 |
| `ixLoadDispatchWs(botId)` | 14442 | 工作流选择：活动工作流 + auto；加载中禁用派活 |
| `ixDispatch()` | 14526 | 自动分配（需要时）→ `task.dispatch`；taskId 只认应答 |
| `ixOnTaskEvent(data)` | 14519 | `task.updated` 只推动那条派活条 |
| `ixOnConnection(state)` | 14242 | 断连横幅 + 恢复后重读（不白屏） |

测试与验收：[`tests/test_u06_inbox.py`](../../../tests/test_u06_inbox.py)（文本契约 + 两条「页面
不许编数据」的反向注入 + 真帧）、[`tools/acceptance/u06_inbox.mjs`](../../../tools/acceptance/u06_inbox.mjs)
（15 项 `CHECK`）、[`tools/acceptance/u06_dispatch.mjs`](../../../tools/acceptance/u06_dispatch.mjs)
（8 项 `CHECK`，真 provider stub）；截图在 [`docs/design/shots/u06/`](../../design/shots/u06/)。

## U11 · 模型面板（issue #124）

`data-stpane="model"` 是一块**被整块换掉**的面板：U07 的「当前提供商 tag + 提供商自由文本 +
禁用 M5 的『添加模型提供商』+ 主模型自由文本 + 永久空的『已登记』」全部下线，换成 DSH 模型页
的四段结构（`docs/design/prototype/dsh-model-reference/`）。这是**结构**对齐，不是像素对齐。

数据全部来自 D08 的帧：`provider.list`（`providers` + `protocols`）、`provider.create/update/
delete`、`provider.model.create/update/delete`、`provider.models.probe`；选默认模型仍复用 U07 已接的
`settings.set {defaultProvider, defaultModel, defaultReasoning}`，没有新增设置键的入口。三条纪律
写在页面的注释里，也各有一条注入（`tests/test_reverse_checks.py` 的 U11 一节）：

- **协议下拉只有一份来源**：选项由 `provider.list.protocols` 建出来；`protocols` 为空 → 一行错误
  + 提交禁用，页面里**没有**兜底的 `openai_chat`。只有一个协议时仍渲染 `<select>` 但真 `disabled`
  （未来的第二项不用改页面）。
- **密钥只写出站**：页面里没有一处 `.apiKey` 属性读取（帧里也根本没有密钥），密钥输入框只被赋
  `""`（编辑恒空 + 关窗清空），空值**不发**这个键（发空串等于"清空"）。
- **探测的三种结果分开渲染**：有模型 / 成功但 0 个模型 / 失败。失败写内核的错误码 + 码表映射的
  原因，绝不渲染成空列表——空列表是"端点正常但没有模型"，是另一种事实。

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `#st-providers`（`data-source="provider.list"`） | 3897 | 提供商列表卡片；行由真帧渲染，空态/不可用态都说真话 |
| `#st-provider-add`（`.st-dashed`） | 3902 | 参考图 01 的虚线「＋ 添加模型提供商」；帧不可用时真 `disabled` + `title` |
| `#st-default-model` / `#st-default-reasoning` | 3911 | 默认模型 / 推理档位；写 `settings.set`，档位选项来自所选模型自己的 `reasoning` |
| `#provider-modal` | 4089 | 添加/编辑弹窗（参考图 02）；注册在 `DIALOG_IDS` 的 `data-close-provider` |
| `var PROVIDER_PRESETS` | 15460 | 参考图 02 的「第三方模型提供商」页签：**只是预填**，不产生内核语义 |
| `var KEY_STATE_TEXT` | 15449 | `ok` / `missing` / `unreadable` 三态文案（状态点的唯一来源） |
| `renderProviders(err, data)` | 15701 | 列表的唯一渲染入口；`UNKNOWN_METHOD` → 「这个内核还没有 provider 表」 |
| `providerRow(p)` / `providerConfirmRow(p)` | 15743 | 行（名字/点/徽章/编辑/删除）与就地删除确认条（不用 `window.confirm`） |
| `renderDefaultModelSelect()` | 15787 | 提供商 × 模型摊成一个下拉；**配置指向不存在的模型时说出来**，不静默改选 |
| `renderProtocolOptions(selected)` | 15901 | 协议下拉的唯一构建点（D2） |
| `pvModelNode(m, i)` | 16011 | 模型行（参考图 03）：ID/显示名/chefron/删除 + 上下文/最大输出/输入类型/推理开关 |
| `pvLevelRow(i, r, row)` | 16083 | 档位 ↔ API 参数值（参考图 04）；已登记的自定义档位原样保留 |
| `pvValidate()` | 16188 | 客户端先拦：ID 形状、URL、模型 ID 重复、输入类型非空、空数字发 null |
| `pvApplyModels(providerId, done)` | 16274 | 增/删/改模型；一个模型失败就点名说出来，不假装整批成功 |
| `pvProbeSuccess(data)` / `pvProbeFail(code, baseUrl)` | 16398 | 探测的三种结果（0 个模型是成功的一种） |
| `pvDeleteConfirmed(providerId)` | 16460 | 删提供商；`defaultCleared` 为真时说「默认已回退」 |
| `pvWithKey(params, key)` | 16172 | **唯一**把密钥放进请求载荷的地方 |

测试与验收：[`tests/test_u11_model_panel.py`](../../../tests/test_u11_model_panel.py)（15 条文本
契约 + 两条反向注入的靶子）、[`tools/acceptance/u11_model_panel.mjs`](../../../tools/acceptance/u11_model_panel.mjs)
（真 Chrome + 真内核，逐条 `CHECK`）、截图在 [`docs/design/shots/u11/`](../../design/shots/u11/)。
规格：[`docs/design/issues/U11-model-panel.md`](../../design/issues/U11-model-panel.md)。

## U12 · 模型选择（Bot 右栏详情）

改这一块之前先读 [`U12-model-picker.md`](../../design/issues/U12-model-picker.md)：**一个 popover、
一个入口、同一把键**。三条最容易破的契约：

- **输入条旁边没有模型控件**（用户改过口径，规格 §0.1 / Q29）：`.rkb-composer` 只有 `+` / 输入框 /
  发送；没有触发器、没有标签、没有锚在那里的弹层。`u12_model_picker.mjs#composer-has-no-model-control`
  与 `test_page_composer_has_no_model_control` 一起守着，别把它加回来。
- **选择只写 `settings.set`**（`defaultProvider` / `defaultModel` / `defaultReasoning`，即 D08 D5 的
  level 2）。没有 per-thread 覆盖、没有 `localStorage`、没有第二份模型存储——否则设置弹窗、
  右栏和 U11 的模型面板会出现两个"当前模型"。`tests/test_reverse_checks.py` 的 U12 #1 守着。
- **行只来自 `provider.list` 的 `providers[].models`**：缺 `modelId` 的行被跳过，绝不补一个占位 id
  （U12 #2 守着）；`keyState != ok` 的提供商的模型**照列**，但行不可选并写明原因
  （「密钥缺失 · 不能运行」）——选了它就是一条注定 `ADAPTER_UNAVAILABLE` 的默认值。读注册表失败
  用的是 `MP_ERROR_TEXT`（注册表语境），不是共享表里跑那条路的 `ADAPTER_UNAVAILABLE` 文案
  （U11 的 `PROBE_ERROR_TEXT` 是同一个教训）。

另外三条实现细节：popover 是 `position: fixed`（右栏 `.rkb-pane` 有 `overflow:auto`，absolute 会被
裁），锚在**打开它的那一行**上、由 `mpPosition()` 夹进视口；键盘走 combobox + listbox +
`aria-activedescendant`（与 U03 的候选面板同一条路），Esc 关且焦点回那一行；打开时先画缓存再
`mpLoad()` 取真值（`provider.list` + `settings.get`），面板行的值永远来自服务端应答。

| 元素/函数 | 行 | 做什么 |
|---|---|---|
| `.mp-pop` / `#model-picker` / `#model-picker-search` / `#model-picker-list` | 4202-4216 | popover 骨架（搜索框 + listbox + footer），右栏两行共用同一个节点 |
| `.mp-*` / `.rkb-rowbtn` / `.mp-panel-add` | 1368-1467 | 选择器与右栏两行/空态链接的度量（复用 `.rkb-pick` 的圆角/阴影/popIn 语言） |
| `renderSettingsPane(...)` | 10461 | 右栏设置页：`模型` / `推理等级` 两行由 `mpPanelRow()` 建；没有可用提供商时挂 `.mp-panel-add` |
| `MP_TAG_DEFAULT` / `MP_UI` / `MP_ERROR_TEXT` | 16745 起 | `默认` 标记、全部文案与注册表语境的错误文案，文案只在这里 |
| `mpLoad(done)` | 16874 | `provider.list` + `settings.get` 两帧一起取；任一帧发不出去 → `OFFLINE` 当场结算 |
| `mpPanelModelText()` | 16856 | 面板 `模型` 行的唯一画法（读取中/读取失败/还没有提供商/未选择/（Bot 固定）） |
| `mpPanelRow(host, key, kind)` | 16911 | 右栏行工厂（模型 / 推理等级各一次），点击 → `mpOpen` |
| `mpPaintPanelRows()` | 16937 | 两行的值 + `.mp-panel-add` 的显隐（没有可运行提供商时才出现） |
| `mpReasoningLevels()` | 16964 | 档位只取当前模型行 `reasoning` 映射里的 level（D08 D7） |
| `mpModelOption(provider, model)` | 17012 | 一行模型：`role=option` / `aria-selected` / `aria-disabled` + 原因 |
| `mpRenderModels()` | 17101 | 分组渲染（provider 头 + 空组说明 + 搜索过滤 + 空态/错误/加载四态） |
| `mpPosition()` | 17281 | fixed 锚定：贴那一行的上下、视口内夹取 |
| `mpOpen(mode, anchor)` / `mpClose(restoreFocus)` | 17360 / 17385 | 打开（取真值 + 聚焦搜索）/ 关闭（Esc 回那一行；不写任何东西） |
| `mpWrite(patch)` | 17362 | 唯一写入口：`settings.set`；失败/断连留在面板里说实话 |
| `mpOnKeydown(ev)` | 17393 | ↑/↓/Home/End/Enter/Esc（`aria-activedescendant` 跟着走） |
| `wireModelPicker()`（IIFE） | 17426 | 搜索 / 外部点击 / 滚动 / resize 的接线（没有触发器可接） |

## D09 追加（issue #128）：创建弹窗的两个角色预设

`#newbot-modal` 的 `#nb-perm` 从「三档权限」变成「两个角色」：选项、文字与预选**全部**来自
`bot.presets` 帧（`renderNewBotPresets`），页面不再持有 role→permission 的映射；提交只发
`role`。拿不到预设表时提示错误并禁用「创建」，不兜一份写死的组合。左栏行与 Bot 详情面板各
显示一个角色徽标（`roleBadge` / `kvRow(mem, "角色", …)`）。

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `botPresets` / `botPresetsError` | 4633 | `bot.presets` 的本地副本与失败原因（失败=不能创建） | `renderNewBotPresets`、`syncNewBotForm` |
| `loadBotPresets()` | 11803 | 连上时取一次预设表（与名册/分组/仓库一起） | `loadRail` |
| `renderNewBotPresets()` | 11306 | 用帧数据填 `#nb-perm`、恢复已选角色、设预选与 hint | `loadBotPresets`、`openNewBotDialog` |
| `roleBadge(role)` | 4763 | 角色徽标（`manager` / `worker`，用户的原话） | 左栏行 |
