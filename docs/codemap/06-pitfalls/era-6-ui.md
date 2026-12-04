# 06 · Era 6 · UI interaction, cancel, theme, credential exit (U01b–U07, C04–C05)

> 上游：[06-pitfalls 索引](../06-pitfalls.md) · 相关：[README.md](../README.md)

---

## 前端交互（U01b 首次出现）

### T63 ❌ `transform:translateX(-50%)` 与 `animation ... both` 的 `transform:none` 互相打架（U01b 已处理）

**现象**：原型 `P:949` 的 toast 靠 `left:50%; transform:translateX(-50%)` 居中，`P:994` 又给它
`animation: slideUp .2s ease both`，而 `slideUp` 的末帧是 `transform:none`。`both` 会把末帧的
样式**留在元素上**，于是动画一结束居中位移就被抹掉：toast 的左边缘停在视口中线，看起来是
「偏右半个宽度」。原型自己就是这样（静态截图里看不出来，因为它只在 2.4 秒里出现）。

**为什么容易踩**：`animation-fill-mode: both` 的语义是"两端都保留"，但保留的是**整套** transform，
不是"只保留这一条位移"。任何"元素本身靠 transform 定位 + keyframes 里写 transform"的组合都会中招。

**正解（U01b）**：给 toast 单独一条 `toastIn` 关键帧，把 `-50%` 写进**每一帧**
（`translate(-50%,10px) → translate(-50%,0)`），时长/缓动与原型一致（`.2s ease`）。断言方式：
浏览器里量 `rect.left + rect.width/2` 与 `innerWidth/2` 的差 ≤1px（`u01b_shell.mjs#toast`）。
**不要**改成 `margin-left` 或 `inset-inline`——那是另一套居中实现，两套会各自漂。

### T64 ⚠️ 原型的全局 `*{box-sizing:border-box}` 不能被忘掉：几何断言会差 padding+border（U01b 实测）

**现象**：原型 `P:44` 有 `*{box-sizing:border-box}`。产品页（U01a 起）没有那套全局 reset，
于是把原型的 `width:270px; padding:8px` 直接抄过来时，量出来是 **288px**（content-box 的行为），
`width:460px` 的弹窗量成 462px。UI 看起来没问题，`dom:` 行按原型数值断言就会红。

**为什么容易踩**：视觉上"差不多"，只有逐值量宽度时才暴露；而 D29 的验收恰恰要求逐值。

**正解**：U01b 把新面（`.newmenu*` / `.modal*` / `.toast` / `.rkb-panel` / `.repo-layout*`）
单独声明成 `border-box`，并写清为什么不动全局（U01a 的既有规则按 content-box 写的宽度语义，
一刀改全局会牵动已验收的左栏）。**新增面时先问一句「原型的这个数值是在哪种盒模型下量的」。**

### T65 ⚠️ 同一个 `id` 在两个界面各有一份 → 第二份永远拿不到（U01b 实测）

**现象**：原型里群聊视图的标题和"新建群聊"弹窗的名字输入**共用** `#grp-name`（`P:1848` 与群聊
头部）。照抄进产品页后，`document.getElementById("grp-name")` 只返回**先出现**的那个（视图头部），
弹窗的输入框永远拿不到焦点、`maxlength` 断言也量错元素。

**为什么容易踩**：静态 HTML 里两个 `id` 同值不会报错，CSS 仍按 class 生效，只有 JS 取元素时才
静默走偏。

**正解**：弹窗里的那份叫 `#grp-name-input`（并在注释里写明为什么改名），视图头部保留 `#grp-name`
（U01a 的验收脚本按它读）。**照抄原型 markup 时先 grep 一遍 id 是否已存在。**

### T73 ⚠️ 同一个 `+`，在 fetch 侧是必需、在 push 侧是 force（V06 实测）

**现象**：`git fetch <url> +refs/heads/b:refs/remotes/origin/b` 里那个 `+` 是「允许跟踪 ref 跟进
远端改写」，没有它，远端 rebase 过的分支 fetch 会报 `[rejected] (non-fast-forward)`；而
`git push <url> +refs/heads/b:refs/heads/b` 里的 `+` 是 **refspec 级 force**，会覆盖别人的提交。

**为什么容易踩**：两处语法完全一样，代码里又是相邻的两个 builder。V06 第一版把 `+` 写在
`fetch_refspecs` 里、又让 `push_argv` 复用同一个「加前缀」的小函数——`test_push_never_builds_a_force_command`
当场红。

**正解（V06）**：`fetch_refspecs` 自己拼 `+`（并注释说明它不是 force-push），`push_argv` **不带**
任何前缀，`assert_push_is_safe` 在运行前把任何以 `+` 开头的 argv 项当 force 拒掉。
`test_push_module_has_no_force_token` 用 AST 检查**可执行字符串常量**，`+` 只允许出现在
`fetch_refspecs`、`push_argv`、`assert_push_is_safe`、`parse_push_report`（读 git 的 `+` 旗标）里。

**别**为了"复用"把两个 builder 合并成一个带参数的函数：force 与 follow 是两个语义，合并那天
就只剩一个布尔量在决定「这次推送会不会覆盖别人的历史」。

### T74 ⚠️ 子进程环境的 `GIT_CONFIG_VALUE_n` 对**同一个用户**是可读的（V06 安全边界，别夸大）

**现象**：把 `Authorization: Basic …` 放进 `GIT_CONFIG_VALUE_0` 交给 `git` 子进程，token 不出现在
argv（`ps -o args` / `/proc/<pid>/cmdline` 看不到），这是相对 `-c http.…extraHeader=…` 的真实改进。
但 **`/proc/<pid>/environ` 同一用户可读**——子进程存活期间，本机同账号的进程能读到那个值。

**为什么必须写明**：说成"token 不可见"是**错的**，而错的威胁模型比没有威胁模型更危险（下一个
人会据此省掉别的防线）。

**事实（V06 的立场）**：这挡的是**进程列表 / 日志 / 崩溃报告 / shell history / 提交进仓库的
`.git/config`**，不是本机同账号的取证能力——同账号能读进程内存、能读 vault keyfile，安全边界本来
就不在那里。真正的边界是：① token 只来自 G02 的 vault（唯一一条路，`sync_service` 的层登记连
`postel_studio.remote.*` 都禁了）；② 环境只允许加 `GIT_CONFIG_COUNT/KEY_n/VALUE_n`（设不了
`GIT_DIR`/`GIT_ASKPASS`/`http.proxy`），值必须单行；③ 每条网络命令带 `-c credential.helper=`，
本地 helper 不能替我们认证；④ 远端 URL 出结果前过 `security/redact.redact`（C05 起是
`redact_url`，因为它还要丢 URL userinfo——见 T83）。

### T75 ⚠️ 用 id 拼 CSS 选择器会静默返回 `null`：R05 的 `approvalId` 里带 `/`（U02 实测）

**现象**：R05 的 approval id 形状是 `"<runId>/<callId>"`（`approval_id_for`）。把它拼进
`querySelector('.rkb-approval[data-approval="' + id + '"]')` 时，`/` 让选择器语法报错或匹配不到，
`querySelector` 返回 `null`；下一句 `card.querySelector(...)` 当场
`TypeError: Cannot read properties of null`。浏览器验收里它表现为「审批卡点不动」，
而 `PAGEERROR` 只在控制台里——只看超时消息会误判成"后端没回包"。

**为什么容易踩**：`runId` / `messageId` 是 ULID（安全），`approvalId` / `callId` 却带分隔符；
"大多数 id 都能拼"让人以为全部都能拼。

**正解**：按 `dataset` 扫一遍（`findByData(host, key, value, selector)`），不拼选择器；
确需拼时用 `CSS.escape`。验收脚本第一版就把这条当成超时查了半天——**先看 `PAGEERROR`**。

### T76 ⚠️ `hidden` 属性在 SVG 上不生效（U02 实测）

**现象**：发送钮要在"发送/停止"两个 10~15px 图标之间切换，用的是两个常驻 `<svg>` +
`hidden`。`svg.hidden = true` 在 SVG 元素上**不是** HTML 的反射属性：它只加了一个 JS 对象属性，
CSS 没有规则理会，两块图标于是同时画出来（截图里按钮里挤着箭头和方块）。

**为什么容易踩**：`display:grid` 的容器里两块 svg 叠在一起，看起来像"图标画错了"，而不像
"hidden 没生效"。

**正解**：用 `setAttribute("hidden", "")` / `removeAttribute("hidden")` 显式增删**属性**，
并补一条 `svg[hidden]{display:none}`；断言读"当前 display 不为 none 的那一块"的 `data-icon`
（`u02_chat.mjs` 的 `U02-S16`）。**不要**改成替换 `innerHTML`——那会破零注入（U01b-S29）。

### T77 ⚠️ 群聊/仓库线程的 `thread.send` 必须点名 `botId`（U02 实测）

**现象**：`RunsService._responding_bot` 对非 `bot` 线程要求调用方给 `params.botId`，
不给就是 `INVALID_PARAMS`。UI 若"悄悄发给第一个人"，用户会以为发给了整个群。

**正解**：`addressedBot(surface)` 取群聊的**第一个真实成员**（或仓库的第一个 Bot），
把 `botId` 显式发出去，并在输入条上写「发给 <名字>」（`updateRouteLabel`）。群聊没有成员时
输入框禁用并说明原因——**不**静默降级成私聊，那是另一种撒谎。

### T78 ⚠️ run 的 `errorCode` 不是帧错误码：拿 `ERROR_TEXT` 翻会答「未登记的错误码」（U02 实测）

**现象**：`run.updated` 的 `errorCode` 来自 doc 16 §4 的 provider 命名空间
（`provider_network` / `ADAPTER_UNAVAILABLE` / `INTERNAL` …），而页面里那张表是 07 §1.3 的
**帧**错误码（`INVALID_PARAMS` / `REPO_NOT_BOUND` …）。用同一张表翻译 provider 码，用户会看到
「内核返回了未登记的错误码」——把一条正常的能力缺口报成内核 bug。

**正解**：页面另立 `RUN_ERROR_TEXT`（只服务 run 终态），表外码显示「错误码 X」而不是假装认识它。
反向断言：`test_u02_chat.py` 检查 `provider_network` **不在** `errors.ERROR_TEXT` 里。

## 并发与取消（C04 首次出现）

### T79 ❌ 迁移是「一次 CAS」不等于「你读到的那一格没变」：`task.cancel` 会答应取消、而 worker 照样把 prompt 跑完（C04 已修）

**现象**：`Orchestrator.cancel` 先 `_require_task()` 读行，再 `TaskStore.transition(cancelled)`。
`transition` 确实是一条 `UPDATE … WHERE state = <读到的值>`，看起来"输了竞态就回 `None`"。
但读与写之间 worker 可以执行 `queued → running`，于是那条 UPDATE 命中的是 `running` 行——
而 `running → cancelled` **是合法边**，迁移于是**成功**。结果：应答 `cancelled`、行变终态、
`transition` 没有任何一处返回 `None`，而 worker 早已过了自己的那次认领，**没有任何人告诉它停下**。
它建会话、把整个 prompt 跑完；`_finish` 最后输掉竞态、回读已终态的行，谎就圆满了。实测
（barrier 复现，非 sleep）：取消应答 `cancelled` 之后，工作区里多出一个文件、`session.cancel()`
从未被调用。

**为什么容易踩**：`transition` 的 docstring 与 D6 都在说"竞态输家拿 `None`"，读起来像是"cancel
与 worker 只会有一个赢"。实际上 `None` 只覆盖"行在**写的那一刻**不是我读到的那个非终态"以及
"目标是终态"两类；`running → cancelled` 是**允许**的边，所以这一类竞态根本不产生 `None`。
同一形状在别处也成立：任何"先读状态、再按状态选一条路径"的调用方，都要问一句「这条迁移会不会
因为我读到的状态变了而**换了一条合法边**、从而悄悄成功」。

**正解（C04）**：不要新增列，也不要新增 store API——行自己带着证据。`started_at` 只在
`queued → running` 写（`TaskStore.transition`），所以"迁移后是 `cancelled` 且 `started_at` 非空"
**就是**"迁移前已被认领"。queued 分支据此把取消投给会话（`_request_session_cancel`），与
running 分支共用同一个投递点：会话存在就 `session.cancel()`，不存在就记 `_cancel_requested`，
两步都在 `_sessions_lock` 里——与 worker 的「登记会话 + 读记号」互斥，因此不存在"双方都以为
对方会做"的窗口（这就是 D10 的 pre-session 窗口为什么必须和它同一把锁）。

**别再踩**（三条通用）：

- **"原子迁移"只保护写，不保护你的读。** 先读状态、再按状态分支的路径，要么把状态作为
  迁移的前置条件传进去（`from_state` CAS，本刀记为命名缺口），要么用行里的**副作用列**
  （这里是 `started_at`）证明"读完之后它确实变过"。
- **取消/中止类动作要投递，不要只记账。** 把行改成终态**不是**停止工作；工作线程在另一条
  路径上，只有显式的取消通道（这里是 `_cancel_requested` + `session.cancel()`）才会停它。
- **flaky 测试先问「前提是时序吗」。** 这条测试红了 1/2313 次，而它守的两半里有一半是假绿：
  "queued 取消"在真实机器上根本不能靠 dispatch 之后立刻 cancel 复现。修法不是重跑，而是用
  已有的两个接缝（`WorktreeAcquirer` / `CandidateMaker`）把 worker 按在确定的格子上——
  顺带就暴露了上面那个真 bug。
- **闸门要一次只放一个人，否则"确定"只在你的机器上成立。** 第一版回归测试把 worker 的闸门
  与 cancel 线程**同时**放行，然后断言"取消经 `_cancel_requested` 送达"。这在本地是绿的、
  在 CI 上却让反向注入 #2 变绿：worker 若先抢到 `_sessions_lock` 注册了会话，cancel 就改走
  `session.cancel()` 这条**另一条**投递路径，注入 #2 打不到它。闸门的纪律是「**先让被测者
  走完，再放行另一方**」：`cancel_thread.join()` 之后才 `resume.set()`，"会话还没建好"才是
  确定的格子。用 interleaving 做断言时，**两个线程各自被谁按着**要写清楚，不能靠调度运气。

## 前端主题与焦点陷阱（U07 首次出现）

### T80 ⚠️ 在 `<head>` 里加第二个「裸」`<script>` 会让整页的 JS 断言读到引导脚本（U07 实测）

**现象**：U07 的主题要在首帧生效，只能在 `<head>` 里加一段同步脚本。加完 `test_states.py` /
`test_rail_shell.py` / `test_u01b_shell.py` 里几十条断言集体变红，报的都是"页面里找不到
`function closeDialog`"之类，看起来像"代码被删了"。真正的原因是这些用例切主脚本块的方式是
`page.index("<script>")` —— 拿**第一个不带属性的 `<script>` 开标签**；新加的引导脚本排在前面，
于是"主脚本"变成了那三段引导代码。

**为什么容易踩**：红的是**别人的**测试，而且报的是缺失符号（"被删了"）而不是"切错了块"。
`<script>` 在 HTML 里用 `async`/`defer`/`type="module"` 都能保持语义，但只有**显式写出 `type`**
才能让那条 `index("<script>")` 的切法继续命中主脚本。

**正解**：引导脚本写成 `<script type="application/javascript">`（`web/assets/shell.py:31`）。不写
`type` 的缺省值是 `text/javascript`，所以显式写 `application/javascript` 既改变语义为零，
又让"第一个裸开标签 = 主脚本"这条既有约定继续成立。**别**去改那几十条测试的切法——它们守着
U01a/U01b 的全部断言，改切法等于是把一整批验收的门槛挪了。

### T81 ⚠️ 焦点陷阱的 `querySelectorAll` 会把 `display:none` 面板里的控件也算进去（U07 实测）

**现象**：设置弹窗有 7 个面板，非活动的那些是 `display:none`。Tab 陷阱按
`panel.querySelectorAll('button:not([disabled]), …')` 取"可聚焦集合"，拿首尾两个夹住焦点。
`display:none` 的元素**不在 Tab 序里**，却被 `querySelectorAll` 选中——于是 `last` 指向一个
看不见的按钮，"在最后一个上按 Tab 就绕回第一个"这条永远不触发，焦点从最后一个**可见**控件
直接溜到浏览器 chrome、再回到页面顶部的左栏。静默失败：不报错、只是键盘用户走丢了。

**正解**：取完集合再按"真的占位置"过滤一遍——`el.getClientRects().length > 0`
（`assets.py` 里那段 Tab 陷阱的 `getClientRects()` 过滤——**不写行号**：它在大字符串中间，
行号会随任何插入漂移，而这里要的是「过滤器存在」这件事）。断言不要读"陷阱代码里有没有过滤"
（那就成了抄代码），要读**行为**：
`u07_settings.mjs` 的 B7 连按 26 次 Tab，断言每一次 `document.activeElement` 都在面板内、
且 `disabled === false`。改坏过滤器这条当场红。

**顺带一条**：`page.keyboard.press("Shift+Tab")` 在 puppeteer 里不是合法键名（`Unknown key`），
要 `keyboard.down("Shift")` + `press("Tab")` + `keyboard.up("Shift")`。

### T82 ⚠️ CSS 隐藏的按钮在真浏览器里"点不到"：`page.click()` 报 `Node is either not clickable`（U07 实测）

**现象**：断连恢复后要按页面上的「重连」按钮回连，脚本写 `await page.click("#reconnect")`，
崩在 `Node is either not clickable or not an Element`。原因不是选择器错，而是 `#reconnect`
在 `connected` 态**是 CSS 隐藏的**（S18 的原型行为），元素存在、`getBoundingClientRect()` 全 0。

**正解**：这类"只在某个状态下可见"的控件按**它的语义**触发——`page.evaluate(() =>
document.getElementById("reconnect").click())` 走的是真的 DOM click 事件、真的 handler，
只是绕开了"必须算出一个可点的像素"。反过来说：**能用 `page.click()` 的才是用户真能点的**，
所以凡是断言"用户点得到"的行（U07 的 7 项导航、三段审批、评审策略、`✕`）都必须用真鼠标，
不能偷偷换成 DOM click。两者混用等于把"看得见"与"接得上"混为一谈。

## 凭据出口（C05 首次出现）

### T83 ❌ 形状脱敏看不见 URL userinfo：`user:password@host` 会一路进日志、帧与 manifest（C05 已修）

**现象**：`https://alice:s3cret@github.com/o/r.git` 在 `origin/main`（`8d1288e`）上原样出现在五个
出口：kernel 日志、`doctor` 的输出行、GitHub adapter 的错误详情、D04 的 `repo.get` 载荷、M3 的
`repo.bind` 载荷。`security.redact.contains_secret()` 对它的回答是 **False**——而这**不是**
`contains_secret` 的缺陷。

**原因（两半，缺一不可）**：① 共享脱敏器匹配的是凭据**形状**（`ghp_…` / `Bearer` / query 参数），
普通密码没有任何形状；② 它是对的——它是**文本**脱敏器，无法知道手里这串是不是 URL，猜「这段像
URL 密码」会把普通句子（`alice:s3cret@host` 是合法的一行字）改坏。所以规则只能放在**知道那是
URL** 的调用点上，而 V06 只给自己那一处加了（`sync_service.scrub_remote_url`），于是规则存在
一份、其它出口全裸。

**已修（C05）**：`security/redact.py` 加 `strip_url_userinfo`（唯一实现：把每个
`scheme://authority` 里最后一个 `@` 之前的 userinfo 整体丢掉）+ `redact_url`（先 `redact`
再丢 userinfo）。
出口全部接线：`remote/github/{errors,service}`、`sync_service.scrub_remote_url`（改为委托）、
`remote/github/git_credentials.http_scope`、`logging.redact`（最后一步）、`diagnostics.check_agent`、
`domain/protocol.repo_payload`、`api/repository._split`。反向注入：把 `redact_url` 退回 `redact`
→ `tests/test_url_redaction.py` 的两条用例必须红（`test_reverse_checks.py` C05 #1/#2）。

**别再踩**：
1. **在出口擦，别在落库处擦**。`repos.origin_url` 存的就是 git 报的原始值；在
   `gitops.origin_url()` 或写库前脱敏会让绑定变成**有损**的，而 `RepoService.update()` 会把
   `bound.repo` 原样写回——一个显示问题就变成数据损坏（C05 D2）。
2. **别打码**。`alice:***@host` 仍然告诉读者「这里有密码、多长、在哪」；整体丢掉，URL 依然可读。
3. **别把日志整个换成共享 `redact`**。它把裸 40-hex 当 token，而日志会印 commit sha；日志的
   形状集合是 S19 D5 定的另一份，只共享 userinfo 这一条规则（C05 D3）。
4. **一条规则只能有一份实现**。同一个 `rsplit("@", 1)` 在本仓只允许出现在 `security/redact.py`；
   `test_the_userinfo_strip_is_implemented_exactly_once` 用 AST 级别的字符串扫描守着——第二份
   刚被提出来的形态正是这个缺陷的起点。
5. **`__repr__` 也是出口**。`_Channel` 的 dataclass `repr` 会把 `GIT_CONFIG_VALUE_0`
   （`Authorization: Basic …`，那串 base64 就是凭据）印出来；C05 给它写了显式的安全 `__repr__`。
   新加持有凭据的值对象时，先问「默认 `repr` 会印什么」。
