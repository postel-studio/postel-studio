# 06 · Era 7 · gates, redaction, protocol, repo views (C07–C09, D04b, U04)

> 上游：[06-pitfalls 索引](../06-pitfalls.md) · 相关：[README.md](../README.md)

---

## 门禁与证据（C07 首次出现）

### T84 ⚠️ `pytest -q` 写进 registry 会变成 `-qq`，计数行直接消失（C07 实测）

**现象**：给 `scripts/evidence.py` 的 registry 写了一条 `uv run pytest … -q`，摘要里只剩下
`[1/1] slice-tests — PASS`，**一行数都没有**。断言过、命令都跑绿了，digest 却是空转的。

**原因**：`pyproject.toml` 的 `[[tool.pytest.ini_options]] addopts` 已经带了 `-q`。pytest 的
verbosity 是**累减**的：`-q -q` = `-qq`，`-qq` 下它连最后的 `N passed in …` 都不打印
（只留进度点）。于是"摘要只保留判定行"这个设计拿到了一段没有任何判定行的输出，摘要稳定、
可复现、**且毫无信息**——这正是它要防的那类假绿。

**正解（C07）**：`resolve_argv` 遇到 pytest 参数里有 `-q` / `--quiet` 时**直接报 registry 错**
（退出码 2），而不是让它跑出一个空摘要。**别再踩**：任何"从工具输出里抠判定"的脚本，都要先问
「安静模式下这条输出还在吗」——`-qq` / `--quiet` / `-p no:terminal` 都能让判定行消失，而脚本不会
报错，只会忠实地摘出一个空串。

### T85 ⚠️ 摘要归一化要按「同一棵树上会变的东西」列清单，而不是按"看着像噪音"删

**现象**：第一版 `evidence.py` 把 `\d+\.\d+s` 归一化成 `<t>`，但 pytest 的时间是
`21 passed in 6.23s`——时钟被吃掉、计数留着，看起来对了。换一棵树重跑，摘要却变了：docs 门禁
那行带着 `md 文件 134 / 链接 838` 这类**每次都会漂的计数**（文档数一变就变），`Total coverage:`
百分比同理。它们不是噪音，是**会在同一棵树上变的东西**。

**正解**：归一化清单按「什么会在同一棵树上变」枚举——计时、`(0:05:00)` 时钟、pid、ULID、
长 hex、ISO 时间、临时路径（`/tmp/…`、`/home/…`）、临时端口、覆盖率百分比、门禁的明细计数。
**收尾验证不是看输出"像不像"，而是连跑两次 `diff`**（`evidence.py --selftest` 把这条固化了：
同一 registry 跑两次必须逐字节相同，改一个计数必须不同）。

## 帧 message 的脱敏（C08 首次出现）

### T86 ❌ 帧 `message` 的两道脱敏不是可以互换的：路径规则"顺手擦掉 URL"是巧合，查询参数从来没被擦过（C08 已修）

**现象**：`api/errors.message_safe` 是第三份脱敏实现（前两份：`security.redact` 的形态层、
`logging.redact` 的日志层）。它擦绝对路径/堆栈，于是 `https://alice:s3cret@host/x` 的密码"消失"
了——**因为 `https://` 里的 `//` 被 POSIX 绝对路径规则当成了路径开头**。C05 §7 已经把这件事写成
"如果那条规则以后收窄成'路径存在才擦'，#13 就变成泄漏"，但没人给它补一道真正的 URL 规则。

同一个洞还有另一半，**今天就漏**：`security.redact` 早就管着 `access_token=` / `refresh_token=`
这类查询参数，而 `message_safe` 的赋值正则要求关键字前有单词边界、`_` 是单词字符，所以
`access_token=abc123` 从来匹配不上——帧 `error.message` 里那些值原样发给客户端（进 devtools、
进用户贴的截图）。

**为什么容易踩**：路径规则**看起来**已经覆盖了 URL，而它覆盖的只是恰好含 `//` 的那一半；一个
"URL 不含路径"或"规则被收窄"的输入就绕过去了。而"两道都留着、顺序固定"看起来像冗余，正是下
一个想"简化"的人会删的那一行。

**正解（C08 D2）**：`message_safe` 的顺序是
堆栈尾巴 → `File "…"` → `~/`/盘符/POSIX 路径 → 自有凭据形态 → **`security.redact.redact_url`**。
两道**各守一类、都不可删**：

- 只跑 `redact_url` → 帧里开始出现 `/home/<user>/…` 与堆栈（05 §4.2 红线）；
- 只留路径那道 → userinfo 的消失依赖"路径规则不被收窄"，且查询参数凭据直接裸奔；
- 顺序反过来/交换 → "哪一道负责什么"说不清，且 URL 规则会去处理已经被擦成 `https:/<路径>` 的残句。

**别再踩**：三条通用。

1. **"看起来已经擦掉了"要问一句怎么擦的。** 安全性来自一条**为它写的**规则，不是来自另一条
   规则的副作用；副作用会被下一次重构悄悄收走，而测试只断言"字符串里没有密码"时不会红。
2. **一个出口上的多种凭据形态要能枚举。** URL 里能带的至少有三类：userinfo、查询参数、
   path 里的 token。`security.redact` 的模块 docstring 列了它管哪几类——新出口接上去之前先对照
   一遍，别假设"凭据都在 header 里"。
3. **反向注入要钉"这一步真的被调用"**。`C08 #1` 把 `text = redact_url(text)` 换成
   `text = text`，要求 `test_frame_error_message_hides_a_secret_query_parameter` 变红；只测
   `redact_url` 本身（C05 #1 那条）证明不了调用方有没有接线。

**顺带一条（C08 实测）**：把共享 `redact` 拉进帧 message 意味着**它的形态集合也一起进来**，
包括"裸 40 位十六进制 = OAuth token"。于是引用 commit sha 的帧 message 会印成 `***`
（实测：`message_safe("commit <40hex> is not an ancestor")` → `commit *** is not an ancestor`）。
今天没有任何帧 message 引用 sha（都只是静态文案或数字/字段名），所以这条**现在没有代价**；
但将来若真要把 sha 放进错误文案，得先决定它值不值得——这正是 `logging.redact` 保留自己那份
形态集合的理由（C05 D3）：日志的读者要 sha，帧的读者不该看到别人的路径。方向可以不同，
**理由必须写下来**，否则下一个人只会看到一行"多余的脱敏"然后删掉它。
## 协议扩展（D04b 首次出现）

### T87 ⚠️ 把「拒绝」当错误帧发出去，动作数据就丢了（D04b 实测）

**现象**：`submission.integrate` 的拒绝（main 已动 / 不能 ff / 受保护路径 / 作者即评审）如果
用 `FrameError` 回，客户端只收到 `{code, message}`（07 §1.2 的包络没有 data 槽），于是
`blockers`、`matchedPaths`、`nextStep` 全没了——而 doc 19 §5 恰恰要求 worker 据此 rebase 并开
新的一轮。用户看到"集成失败"，却不知道下一步做什么。

**为什么容易踩**：错误包络是**全局**契约，"失败就该用错误码"在语法上完全说得通；而"这个失败
是可操作的状态、不是异常"是**领域**判断，只有读 service 的返回值类型
（`IntegrationOutcome.blockers` / `next_step`）才看得出来。

**正解**：拒绝走 `ok:true` + `integrated:false` + `refusalCode:"INTEGRATION_BLOCKED"` + 数据
（D04b D9 / spec §9 Q2）。错误帧只留给"世界不对劲"（未知提交、仓库不可用、回滚无法证明）。
同样的形状在 V05 的 service 里本来就有——`IntegrationOutcome` 把拒绝与成功做成了同一个类型，
帧层照着它的形状发就对了。**别**给 07 §1.2 加 data 槽来"顺便修好它"：那会动每一帧的形状。

### T88 ⚠️ 同一件事的两种「脏」定义会让两处拒绝说不同的话（D04b 实测）

**现象**：`worktree.reset` 要判断"这个检出有未提交的改动吗"。最自然的写法是顺手跑一次
`git status --porcelain` 并解析——但那正是 S7 的 `gitops.worktrees.is_dirty` 在做的事。两份
解析会在边界上分叉（未跟踪文件算不算、`status` 非零退出算什么），于是同一个工作区在
`worktree.release` 眼里是脏的、在 `worktree.reset` 眼里是干净的。

**正解**：复用 `gitops.worktrees.is_dirty`（D04b 的 `_is_dirty` 只多做两件事：路径为空/目录
不在时返回 `False`，因为"没有东西可丢"不等于"脏"）。**别**在 handler 里再写一次 git 调用：
handler 层一次 `git` 都不该跑，脏的定义只有一份。

### T89 ⚠️ 帧上限与运行上限是两个数，只截一个会让"截断"看不见（D04b 实测）

**现象**：`agent.tool.done` 的 `output` 有两条上限——run 的
`limits.max_tool_output_bytes`（≤ 1 MiB，R03 的 loop 截）与帧的 64 KiB（D04b 截）。
只做前者，一帧可能撞上 02b §5 的 1 MiB 包络；只做后者，loop 已经截掉的尾巴在帧里看起来
是"完整的"——客户端会把半个补丁当成整个补丁显示。

**正解**：`domain.protocol.frame_output()` 一次回答两件事：按帧上限切、并且
`truncated = 切了 or 已经带截断标记`。live 路径与 `thread.events` 的重放路径都调它同一个函数
（D04b 反向注入 #3 把 live 那半拆掉，目标测试立刻红）。**别**给两条路径各写一份截断逻辑：
重放与实时必须逐字节一致，否则刷新前后两张卡长得不一样。

## 并发测试的闸门（C04b 首次出现）

### T90 ❌ 闸门不是「条件副作用碰巧触发」：`armed` 由竞态结果决定，worker 抢先认领它就永远不亮（C04b 已修）

**现象**：C04 的回归测试要制造「`cancel` 读到 `queued`、worker 在同一窗口里认领」这一格。它
`start()` 取消线程后等 `ClaimRacingTaskStore.armed`——而那个事件只在 `transition` 里
`current.state == "queued"` 时才置位。于是它测的其实是**竞态恰好倒向测试这边**，不是**竞态被
安排成这样**：worker 若抢在 cancel 的读之前认领，cancel 走 running 分支、根本不进 queued 迁移，
`armed` 永不置位；若抢在 guard 的那次**重读**之前认领，guard 也是 False，同样不置位（而迁移
照样在合法边 `running → cancelled` 上成功——产品是对的，只有见证瞎了）。两种都会让测试在
30 秒后红在「前提没成立」，而 worker 同时卡在 `snapshot_base` 的闸门上等一个永远不会来的
`resume`：两边互相等对方，看日志像死锁。

**为什么容易踩**：这种见证看起来"只是加了个 Event"，工程师心里的模型是「我在观察竞态」。但
观察者本身也是有条件的：**只有竞态倒向你，你才看得见它**——最需要它的那 1/6 次恰好看不见。
它在空载机器上几乎 100% 绿（cancel 线程 `start()` 后立刻被调度），在 xdist `-n auto` 抢 CPU
时才会红，于是被当成"又一个 flake"重跑掉了（06 T23 的同一个坑，换了一层）。

**正解（C04b）**：

1. **按住所声称的那一方。** 要断言"cancel 读到 `queued`"，就必须让 worker **不能**先认领：
   给 `FakeAcquirer` 一个 gate，把 worker 按在认领之前，`entered` 证明它到了那一步。
2. **见证要无条件。** `entered_transition` 只要 cancel 真进了迁移就置位，不看行是什么状态；
   它读到什么记进 `states_seen`，让用例**断言** `states_seen == ["queued"]`，而不是靠某个
   可能不触发的副作用事件去推断。
3. **用**后**一个闸门证明这一格发生了。** `GatedCandidateMaker.claimed` 在 `queued→running`
   之后（`snapshot_base`），它是"认领确实发生过"的证据；最终断言仍然要求 `snapshot_calls == 1`
   与 `session.cancel()` 送达——接受两格不等于放弃断言。
4. **先记账，后置事件。** 第一版把 `states_seen.append(...)` 放在 `set()` 之后，被唤醒的用例
   读到了空列表（`assert [] == ['queued']`，本刀自己 5 次里红 1 次）。Event 是"我此刻的状态
   已经就绪"的承诺，不是"你待会儿再看"的提示——**同一个 bug 的下一层**。

**通用判据**：一个 Event 能不能当闸门，问两句——「它是不是**无条件**置位？」「它置位时，我要
断言的那个事实是不是**已经写好了**？」任一为否，它就不是闸门，是抽奖。
## 仓库视图（U04 首次出现）

### T91 ⚠️ `.name-cell{text-overflow:ellipsis}` 在 `table-layout:auto` 下不生效：一个长文件名会把整张表撑出网格列

**现象（U04 实测，真实浏览器截图）**：Code 页的 `.files` 表用 `width:100%` + `table-layout:auto`
（浏览器的默认值）。一个 120 字符的文件名不会省略——它把 `<td>` 撑到 900px 宽，整张表冲出自己的
网格列，压在右栏 About 上面。`getComputedStyle(td).textOverflow` 仍然是 `"ellipsis"`：
**样式属性在、效果不在**。这类缺陷任何文本断言都抓不到，只能靠「看一眼渲染结果」。

**为什么**：`table-layout:auto` 的列宽由内容决定，`text-overflow` 只对**已经被约束**的盒子生效。
`overflow:hidden` 同理：没有 `table-layout:fixed`（或显式的 `max-width`），表格会先长到内容宽度。

**已修（U04）**：`.files` 加 `table-layout:fixed`，`.files td,th` 加 `overflow:hidden`，
尺寸列 `width:110px` 固定。`tools/acceptance/u04_repo.mjs#U04-S22` 断言的是
`nameWidth <= rowWidth`，也就是**几何**而不是样式名。

**别再踩**：
1. 截断类断言要量**宽度**，别断言 `text-overflow` 的值——那是「声明存在」，不是「效果发生」。
2. 表格 + 省略号 = 三件套：`table-layout:fixed`、`overflow:hidden`、一个确定的列宽。
3. 截图别只截顶部：这个缺陷在首屏下方 200px 处，按区域裁剪才看得见。

### T92 ⚠️ 验收脚本自己起的子进程不继承你给内核设的环境：seed 会写到真实 `~/.postel`

**现象（U04 实测，本刀自己踩的）**：`u04_repo.mjs` 给内核传了
`env: {POSTEL_HOME: <临时目录>, HOME: <临时目录>}`，但 `execFileP(PYTHON, [u04_seed.py, …])`
**只传了 cwd**。`postel_studio.storage.paths.state_root()` 于是读到真实的 `~/.postel`：
种子把三个 Bot 目录与两行审计写进了开发机的真实状态根（还带了一条 `/home/seed/.ssh/id_rsa`
与一条 `ghp_…` 的假数据）。

**为什么**：`spawn`/`execFile` 的默认环境是**父进程的环境**，不是「刚才那个子进程的」环境。
把 `env` 写在内核那一次调用上，对第二次调用没有任何影响——而这正是 06-pitfalls T18 那条
「验收绝不碰真实 `~/.postel`」最容易破的方式：你以为传了，其实只传了一半。

**已修（U04）**：`seed()` 也传 `env: {…process.env, POSTEL_HOME: stateHome, HOME: stateHome}`；
清理时把这次误写进 `~/.postel` 的 Bot 目录与 `audit.jsonl` 删掉（只删这次种下的三个 id）。

**别再踩**：
1. **每一条**起子进程的地方都显式传 `POSTEL_HOME`，包括 seed / 迁移 / doctor 这些「只读」脚本
   （它们会开 `state.db`，而 `RepoStore()` 会顺手迁移）。
2. 写完验收脚本先看一遍 `~/.postel` 的 `mtime`，再开始跑。
3. 种子里的假凭据只写进**临时**状态根；跑完 `grep -r ghp_ /tmp/postel-*` 应是空。

### T93 ⚠️ 「未提供帧」与「零条」是两句话：页面必须让用户分得清

**现象（U04 的设计约束，不是 bug）**：Issues / Actions / Projects / Insights 的多个子页在原型里
有完整的数据面（3 条 PR、3 条运行、11 个子页的图），但本内核**没有**这些读帧
（`remote.issue.list`、per-repo run 列表、`repo.stats`、fork/advisory/dependency 读）。
最省事的做法是摆一个「空态」，但那等于替一个我们读不到的远端断言「没有」——Q15/Q16/Q17 明令禁止。

**口径（U04 §2 D5）**：页面写「读不到 / 未提供」时点名缺的那一帧（`（无：remote.issue.list 未提供）`）
与它的归属（D04b / M5）；只有帧存在且**真的返回 0 条**时才用原型那句空态文案
（`No submissions yet`）。`data-source` 的两种形态因此也是两种：
`repo.tree`（真帧）与 `（无：<frame> 未提供）`（缺帧）。

**别再踩**：
1. 写空态之前先问「我读到了 0 条，还是我根本读不到？」——答案不同，文案必须不同。
2. 缺帧的页面别摆「0」：`U04-S05` 要求没有真源就不画计数胶囊（`u04SetTabCount(tab, null)` 会删掉它）。
3. 缺帧的说明里**点名**帧名与归属，方便下一个人接手时找到该补的那一刀。

### T94 ⚠️ 发送与停止是**同一颗钮**：把「有排队消息」算进 `hasText` 会把停止钮吃掉（U03 浏览器实测）

**现象**：U03 给输入条加了排队规则（回合进行中发送 = 排队）。为了让「空输入条 + 有排队消息」
时发送钮可点，我把排队条数也算进 `hasText`（那颗圆钮的「有内容 = 发送 / 无内容 + 回合中 = 停止」
判据）。结果：回合进行中**只要排了一条消息**，圆钮就从「停止」变回「发送」——用户再也停不下
这一回合；点下去还会把队头发出去。浏览器验收的 `U03-S10` 当场抓到这个（status 从 cancelled
变成 idle，排队消息提前落库）。

**正解**：两个判据要分开——`isStop` 只看**草稿**（文字 + chip），`hasQueue` 只进
`send.disabled` 的「空闲时可点」那一项。排队消息不是草稿：它不该让圆钮离开停止态。
反向验证的教训同源：这个洞文本断言抓不到（表达式看着对），只有真浏览器里按一次才知道。

### T95 ⚠️ 验收脚本里 `querySelectorAll` 是静态快照，点完一行剩下的都是分离节点（U03 实测）

**现象**：U03 要「把 10 个 chip 都移除」，写成
`querySelectorAll("#rkc-mentions .rkb-mention .x").forEach((x) => x.click())`。点第一个 `×`
会重画整行（`renderMentionChips` 清空重建），后面 9 个节点已经从 DOM 上摘掉，`click()` 照样
触发监听器、但闭包里捕获的 index 已经过期——实测移除了 5 个（偶数位），剩下 6 个留在草稿里，
把后续 round-trip 的字节默默污染了。

**正解**：循环里**每次重新查询**（`while (document.querySelector("…")) { ….click() }`）。
同一条纪律适用于任何「点一下就重建列表」的控件：静态 NodeList 不是快照证据，是过期引用。

### T96 ⚠️ 提及的锚点跟文本编辑走，`>=` 会让锚点被自己的输入一路推着走（U03 实测）

**现象**：composer 用一个偏移量记住「这条提及插在正文的第几个字符」。输入时按 caret delta
调整锚点，第一版写成 `anchor >= editStart`。结果是**在锚点上打字也会移动锚点**：用户插了提及
再接着打字，锚点跟着光标跑到行尾，最终正文变成 `请  看一下这个提交。 Reviewer<marker>`——
提及落到了句子后面。浏览器验收的 `U03-S03 serialize` 抓到了它（期望 `请 Reviewer<marker> 看一下…`）。

**正解**：插入时只有 `anchor > editStart` 才平移（正好在锚点上的输入不移动提及）；删除时
`anchor >= removedEnd` 平移、落在被删区间里的夹到 `editStart`。`markers.parse` 的可见名字是
「`<` 前那段连续非空白」，所以锚点偏一位就会改变可见名字——这不是排版问题，是字节问题。

### T97 ⚠️ 拿原型的**渲染结果**当像素基线之前，先看它自己的 DOM 伪影（U01c 实测）

**现象**：左栏与冻结原型逐像素比对时，明明每个选择器都逐值抄了，diff 却高达 11%。查下来
三件事都不在产品代码里：(a) 原型 `#bots-list` 末尾挂着一个空的 `<div class="bot-folder"
id="new-folders">`，它的 `gap:2px` 把后面两段整体推下 2px；(b) 原型 `.crepo .grp` 这条选择器
**匹配不到**它的 markup（仓库行用的是 `.snip`），于是仓库副标题按 14px/21px 渲染、行高 56 而
不是声明的 51；(c) 原型 mock 的第一行带着 `.sel`，而页面加载后没有选中项。

**正解**：比对前先把两边放进**同一个状态**（点一下第一行），把**数据文本**蒙掉，再按**段**
做 ±2px 的对齐搜索，并要求每段的差异都在各自阈值内；同时单独断言与配色无关的**几何**
（轨道宽、顶行高、段头高、行高、页脚高、段位置）。伪影要写进规格而不是"调阈值调到绿"——
U01c 把三处都记在 §4.3 里，`:root` 的配色差异（本页有自己的 token 表）也如实列出。

### T98 ⚠️ 内核启动恢复会把"正在跑"的种子状态改掉（U01c 实测）

**现象**：验收脚本在起内核**之前**把 `sessions.state` 写成 `active`、插一条 `queued` 任务，
页面起来后状态点却全是 idle：S15 的启动恢复把上次连接遗留的 active 会话置 idle、queued 任务
置 `interrupted`——这是**正确**的产品语义（重启后没有回合还在跑），错的只是种子的时序。

**正解**：「正在跑 / 在排队」只能在**内核启动之后**写（那就是真回合发生时内核自己写的那两行：
`ensure_session` + `set_session_state("active")`，以及 `tasks.insert(queued)`）。U01c 的
`u01c_seed.py --mark-live` 就是这个"启动后补一笔"的入口；页面重连后由 `run.updated` /
`session.get` 读到同一份状态。

## 并行测试的时序假设（C09 首次出现）

### T99 ❌ 「见到终态就 break，再断言应答」不拥有到达顺序；清理步也不是断言（C09 已修）

**现象（两条，同一个根）**：C07 把测试门改成并行后，两个一直"绿着"的用例开始偶发红。

1. `tests/test_rpc_caps_errors.py::test_real_kernel_ws_end_to_end_run_events_and_caps`：读帧循环
   见到 `run.updated{state:"done"}` 就 `break`，循环**之后**才 `assert sent["ok"]`。负载高时
   `thread.send` 的 `res`（id `t2`）晚于终态事件到达，`sent` 还是 `{}` → `KeyError: 'ok'`。
   空闲机器上 0/203，8 条并发 lane（16 个 pytest 进程 / 12 核）下 **4/80**。
2. `tests/test_recovery.py::test_rerun_creates_new_task_id`：T44 的清理步 `orch.cancel(...)` 落在
   worker 已经收场的任务上，产品按 07 §4.3 拒答 `INVALID_PARAMS`「任务已结束，不能再取消」。
   空闲 2/150，饱和下 **36/80**（36 条全是这一句，`orchestrator.py:314`）。

**为什么容易踩**：

- 读帧循环看起来是"事件驱动"，工程师脑子里的模型是「我读到哪就是到哪」。但网关里 `res` 由
  接收循环发、`evt` 由事件泵发，两者只靠 `send_lock` 串行化（`api/gateway.py:546`）；
  `thread.send` 在 run **入队**时就应答（`api/runs.py:413`），run 在别的线程里跑。所以
  `res` 与 `run.updated{done}` 的先后是**调度结果**，不是协议承诺——02b §2.2 只保证 `evt` 的
  `seq` 递增。`break` 是循环自己的决定；它一旦停下，就没有资格断言还在路上的那一帧。
- 清理步更容易骗人：它不在断言区、读起来"只是收尸"，于是被写成 dispatch → cancel 的**顺序
  调用**。产品在这里是对的（终态任务不可取消），红的是测试对状态的**过期观察**。

**正解（C09）**：

1. **按条件收集，不按位置 break。** 一个总期限、两个独立谓词：`while not (sent and terminal)`，
   两个都拿到才停；超时后 `assert sent` / `assert terminal` 各说各的缺了哪一帧。到达顺序再也
   不能决定结果，超时也不再伪装成 `KeyError`。
2. **清理步只容忍有据可依的那一格。** `except frames.FrameError` 里先
   `if exc.code != INVALID_PARAMS: raise`，再断言行**确实**在 `TASK_TERMINAL`——这样"任务已
   结束"是理由，"id 打错 / 行没了 / 别的码"仍然红。裸 `except FrameError: pass` 会把真正的
   回归一起吞掉。
3. **把真正要断言的事实写回去。** 重跑用例补上"新任务终态 + 旧任务仍是 `interrupted`"，
   帧用例保留 `topics` 与 `seq` 递增断言——放宽**时序**不等于放宽**断言**。

**通用判据**：一个测试如果"见到某个终态事件就停"，就问一句——**它接下来断言的那一帧，是不是
也可能排在这个终态之后？** 能，就不能靠 break 的位置，只能靠条件 + 总期限。第二条：**清理步
也是断言**——它触发的每个错误码都要问「这是产品在说'状态已经变了'，还是测试在说'我读错了'」。
