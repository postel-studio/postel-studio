# 06 · Era 3 · dispatch, data layer, remote, markers (S10, D01, G02–G06)

> 上游：[06-pitfalls 索引](../06-pitfalls.md) · 相关：[README.md](../README.md)

---

## 派活与编排（S10 首次出现）

### T44 ❌ `transition` 只拿了线程锁、没拿连接 → UPDATE 的写事务永不提交，堵死所有写（已修）

症状极其隐蔽：单测全绿，真实服务里**第一个任务之后**所有写操作 `database is locked`。
定位过程用了逐步 label：把疑点从 orchestrator 缩到 `TaskStore.transition`，再在方法里
插 `self._conn.in_transaction` 检查——发现方法返回后连接**仍在事务里**。

根因：第一版只写了 `with self._lock`（保护并发），没写 `with self._conn`（提交事务）。
`sqlite3` 的 `Connection` 上下文管理器的语义是**事务边界**（退出时 commit/rollback），
不是连接开关；UPDATE 一执行就隐式开写事务，不提交就一直持着写锁，把其它连接全部堵死。
修法一行：`with self._lock, self._conn:`。

**为什么单测没抓到**：测试各自用临时库、每个连接用完即弃，锁死的连接随测试结束消失；
只有「同一个库被多个连接长期共享」的真实形状才会暴露。

**通用**：手写锁管并发，事务边界管持久化——**二者替代不了对方**。任何「拿了锁就完事」
的写方法都要问一句：事务谁提交？防线：`tests/test_dispatch.py` 的 race 测试与
`mark_interrupted` 后的读回断言；教训记录在 [storage-db §transition](../03-modules/storage-db.md) 与
[06-data-model §7](../../design/06-data-model.md)。

### T45 ⚠️ 反向注入要打**组合拳**：单删一道防线时，下一道会兜住（S10 踩到）

S10 的 BUSY 有两道防线：orchestrator 的活跃预检 + `tasks_active_per_bot` 部分唯一索引
（D5 的设计：检查给友好错误，正确性靠索引）。第一版反向注入只删预检——
**测试保持绿**，因为 `IntegrityError` 照样被翻成 `BUSY`，注入看起来「没生效」。

这不是注入失败，是防线冗余按设计工作。正解：注入必须**同时**删预检 + 删索引
（`_RUNTIME_BREAKAGES` 里的 S10 #2 是一条组合项），BUSY 测试才会红。

**通用**：给「多层防御」写反向锁时，先画清楚每层**单独**被拆后行为如何变化——
如果删掉一层行为不变，那层就不该单独注入；如果删掉全部行为才变，注入就是组合项。
「注入了但测试还绿」要先怀疑防线冗余，再怀疑注入没打中被测代码（T30 的教训）。

### T46 ❌ ULID 的**前缀**不能当短 id：同毫秒必然撞车（S11 实测）

候选分支名第一版用 `task_id[:8].lower()`。实测两个连续派活的任务 ID 是
`01M8E3EYAZ10VYDVQ...` 与 `01M8E3EYAZ10VYDVQ...`——同毫秒时前 40 位全是时间戳，
前缀**必然**相同，第二个任务直接 `failed` + `INTERNAL`「候选分支已存在：
bot/builder/01m8e3ey」。

**正解**：取 ULID 的**随机尾部** 8 位（`task_id[-8:]`），同毫秒碰撞概率 2^-40。
防线：`test_candidate_branch_name_is_predictable_and_sanitized` + 反向注入 S11 #1。
**通用**：给 ULID/时间戳 id 取"短 id"时先问：截的是时间段还是随机段？截时间段等于
把"同一毫秒"变成确定性碰撞。

### T47 ⚠️  redundant defence 的反向注入要拆到最后一道（S11）

S11 的"无事可做"有三道守卫（commit 前、commit 后、`diff_stat == 0`）。反向注入第一版只拆
第一道——测试仍绿；拆前两道——仍绿，第三道兜住；**三道全拆**才红。
这是 T45（BUSY 双锁）的同一教训第二次出现，已把 S11 #3 登记成组合注入。
**通用**：写注入前先数一数代码里有几道等价守卫；"注入了但绿"先怀疑冗余，再怀疑注入没打中。

### T49 ⚠️ 改 `data-state` 取值要同步所有验收脚本（S13 实测）

`#candidate[data-state]` 从 S11/S12 的 `done` 改成 S13 的 `reviewState` 后，s11/s12
验收脚本里 `=== "done"` 的等待条件永远不满足（CHECK 6 / CHECK 15 超时）。
**通用**：`data-state` 是 DOM 契约，和 id 一样要全仓 grep 所有断言；前端改它的取值集合时，
把 `tools/acceptance/*.mjs` 当作消费者同步更新，并在 spec 里显式记录破坏性变更。

### T48 ⚠️ 验收脚本的 check(ok, label) 参数顺序写反 → 全程假绿（S13 实测）

`s12_inbox.mjs` 的调用写成 `check("标签", 布尔表达式)`，而 `check(ok, label, detail)`
把第一个参数当布尔——标签是非空字符串（truthy），于是**每条检查都 ✓**，布尔表达式
被打印成 `true`/`false` 当标签。直到 `CHECK ✓ 10 false` 才暴露。

**正解**：`check()` 同时兼容两种顺序（`typeof a === "string" ? b : a`），并把 s12/s13
两个脚本都修好重跑；修后 s12 仍 17/17 真绿、s13 暴露出一条真实失败（默认列表未隐藏
rejected），修正后 14/14。**通用**：验收脚本的 `✓` 也要反向注入一次——故意让一条检查失败，
确认计数真的加了；否则"全绿"可能只是断言没接上。

## 数据层（D01 首次出现）

### T50 ❌ `sqlite3` 的 legacy 模式**不对 DDL 开事务**：`executescript` 与逐条 `CREATE` 都不是原子的（D01 已处理）

**现象**：给 `_MIGRATIONS` 加"一次建十二张表"的迁移，任何一条 DDL 中途失败（或进程被杀），
库里都会留下**半套 schema**，而版本号的推进逻辑可能把它当成"这一步做完了"。

**原因**（两个叠在一起）：

1. Python `sqlite3` 的隐式事务（`isolation_level` 默认 legacy）**只在 DML 前**自动 `BEGIN`；
   `CREATE TABLE` 是 DDL，逐条 `conn.execute` 就是逐条自动提交——`with conn:` 兜不住它。
2. `conn.executescript()` 更干脆：执行前先隐式 commit 打开中的事务，脚本本身也不包事务。

**正解**（D01 的 `_migrate_to_v8`）：函数式迁移里自己 `BEGIN IMMEDIATE` … `COMMIT`，失败
`ROLLBACK` 后原样抛出；DDL 元组**一条语句一项**（`conn.execute` 不能一次跑多条）。
并把 `migrate()` 的"对象已存在 → 推进版本"兜底**收窄到 SQL 字符串步骤**：函数步骤抛错 = 已回滚，
再吞掉就等于给半套 schema 盖章。真库证据：`tests/test_schema_v8.py::test_failed_v8_step_leaves_the_v7_database_unchanged`。

### T51 ❌ `PRAGMA foreign_key_check` 对**空子表**不检查父表是否存在（父表缺失也返回零行）（D01 已处理）

**现象**：迁移把子表建在父表之前/漏建父表，`PRAGMA foreign_key_check` 却返回零行，迁移"校验通过"；
等到第一条写入才 `no such table: main.<parent>`——错误离现场很远。

**原因**：SQLite 建表时允许 FK 指向不存在的表（这也是循环外键能建出来的原因），而
`foreign_key_check` 只逐行比对**已有数据**；空子表没有任何行可比。实测：父表不存在时它返回 `[]`。

**正解**（D01 的 `_v8_foreign_keys_resolve`）：迁移里逐张表跑 `PRAGMA foreign_key_list(<table>)`，
断言每个 `row[2]`（父表名）都在 `sqlite_master` 里；再跑全库 `foreign_key_check` 查行级违规。
真库证据：`tests/test_schema_v8.py` 的迁移用例（建表顺序 + AC4 回滚）。

## 远端与凭据（G02 首次出现）

### T52 ⚠️ 40-hex commit sha 与 classic OAuth access token **同形**（G02 已接受这个取舍）

经典 GitHub OAuth access token 是 40 位十六进制，commit sha 也是。`security/redact.py` 把 40-hex
一律当 token 擦掉，所以错误消息里出现 commit sha 时也会变成 `***`。这不是 bug，是刻意的
「宁可误伤 sha 也不放过 token」（G02 D5）：两者的区分在密码学上不存在，任何「只在 token 上下文里
才擦」的规则都会漏掉 `print(token)` 这种最危险的形态。

**症状**：live smoke 把最新 commit sha 放进 summary 再用 `contains_secret()` 断言时失败（实测
`contains_secret('{"latest_commit": "a1a4f0d1…"}') == True`）。**处理**：live smoke 把 sha 从
「必须无 token 形态」的 blob 里移出，但每个字段仍单独断言真实 token 不出现。
**不要**为了少擦几个 sha 去放宽 `_TOKEN_PATTERNS`——先读 G02 D5 与 `tests/test_security_redact.py`。

### T53 ❌ 翻页后再过滤时，cursor 的 offset 必须按 **raw** 条目前进（G02 已修）

`list_issues` 先按 GitHub 的 `page` 取一页，再**在本地过滤掉 PR**（GitHub 的 issue 列表包含 PR）。
G02 第一版用 `offset + len(filtered_items)` 生成 next cursor：某页 2 条里 1 条是 PR 时 offset 只前进
1，下一页又被算回第 1 页 → 实测得到 `[3, 3, 4]`（issue 3 出现两次）。

**修法**：`_page(..., advanced=len(raw_items))`——分页 offset 描述的是「平台消费了多少条」，不是
「过滤后剩多少条」。新适配器只要做「翻页后过滤」就必须同样处理，否则就会静默重复/丢行。
测试：`tests/test_github_adapter.py::test_list_issues_excludes_pull_requests_and_keeps_labels`。

### T54 ❌ `urllib` 的 `HTTPError` **本身是 response**，不是裸异常（G02 已处理）

`urllib.request.urlopen` 对 4xx/5xx 抛 `HTTPError`，而它带着 status/headers/body。如果先
`except URLError` 把它当连接失败，G02 的 7 类错误就会退化成只剩 `network`——401 分不出
「token 失效」、403 分不出「没权限 / 主限流 / 次限流」，`retry_after` 也拿不到。
**修法**：`transport.py` 先 `except HTTPError` 把 body 读出来返回 `HttpResponse`，只有「没有应答」
才抛 `TransportError`。测试：`tests/test_github_transport.py::test_4xx_is_a_response_not_an_exception`。

### T55 ⚠️ OAuth loopback 回调页**不能回显 code/state**（G02 已处理）

授权码是一次性凭据；如果回调响应页把它回显出来，浏览器历史、截图、代理日志都会变成凭据泄漏面。
`LoopbackCallback` 的响应是固定 HTML，且 `log_message` 被覆盖成不打印 query string（query 里就有
code）。新增回调端点时照抄这两条。

### T63 ❌ ETag 缓存拿 **304 的缓存 header** 决定「列表到此结束」→ 追加的评论被静默吞掉（C02 已修）

**现象**：同一个 adapter 实例先 `list_comments`、再有人在末尾追加一条评论、再读一次——新评论不
见了。`_find_comment_by_marker` 因此查不到自己刚发的评论，G04 的「丢应答 → 查重再发」路径会**重复
发帖**。G07 conformance 的 Q6 记录了这个洞（它读回写用新实例、发到有一页余量的线程，所以没被判红）。

**原因**：`_json` 把 `(etag, payload, headers)` 整体缓存，304 时把**缓存的 header 一起返回**；
`_json_all` / `_page` 用这些 header 里的 `Link` 决定要不要继续翻页。评论是 oldest-first，追加不改变
第一页 body → ETag 命中 304 → 缓存的「没有下一页」被当成事实 → 旧最后一页之后的条目不出现。而
GitHub 的 304 **不带 `Link`**（[SO #18489441](https://stackoverflow.com/questions/18489441/conditional-requests-with-paging-when-using-the-github-api)、
[community #24687](https://github.com/orgs/community/discussions/24687)、qwen-code 的条件请求设计笔记），
所以 304 本身也证明不了「列表结束」。

**修法（C02 D1）**：缓存只能替 **body** 作证，不能替「列表结束」作证。分页读
（`_json(..., paginated=True)`）对「缓存里没有 `rel="next"` 的页」**不发 `If-None-Match`**，用一次
活的 200 拿 `Link`；缓存里**有** next 的页继续走 304——跟上它只可能多读，不可能少读。代价是重复读
未变化的评论线程会重新拉它的最后一页（单页线程 = 每次都拉），这是 oldest-first 列表 + 304 无 `Link`
下能发现追加的最小代价。

**测试**：`tests/test_github_adapter.py::test_etag_cache_does_not_hide_a_comment_that_opens_a_new_page`、
`::test_etag_cache_still_revalidates_only_the_terminal_page`；写面
`tests/test_github_write.py::test_post_comment_marker_lookup_sees_a_comment_that_opened_a_new_page`；
反向注入 `tests/test_reverse_checks.py` 的 C02 条目。

**别再踩**：别把「合并 304 的新 header」当修法——GitHub 的 304 根本没有 `Link`，那等于没修。测试夹具
`tests/fixtures/loopback.py` 的 304 现在也只回 `ETag`（夹具比 GitHub「更友好」会让错修法通过）。
## 远端兼容层（G06 首次出现）

### T56 ⚠️ 读 git 的四个「看起来对、解析出来是错的」形状（G06 已处理）

G06 的本地适配器不重新实现 git，只解析 CLI 输出。四处形状是实测踩出来的，改这一段前先读：

1. **`git log --format` 不能按行切**：`%B`（原始 message）本身含换行，按行切会把多行提交
   消息切成两条记录。正解：字段之间、**记录末尾**都用 `\0`（`_LOG_FORMAT` 最后是 `%x00`），
   按 NUL 分块、每 6 块一条记录；记录之间的那个 `\n` 落在下一块的**开头**，要
   `removeprefix("\n")`。`--allow-empty-message` 造出的空消息也不会与分隔符混淆。
2. **`ls-tree -r` 不含目录项**：G01 D6 要的是「递归扁平列表，目录和它的子项都是条目」，
   `-r` 只给 blob/gitlink。必须 `-r -t`；要 size 再加 `-l`（tree/gitlink 是 `-` → `None`）；
   非 ASCII 路径必须 `-z`，否则 `core.quotePath` 会把 `中文.md` 输出成 `"\344\270..."`，
   适配器就会报告一个不存在的路径。字段顺序是 `mode type sha size<TAB>path`，size 右对齐。
3. **`cat-file blob <rev>:<path>` 对目录/gitlink/不存在一律非零**，但**先量尺寸再读**要两条
   命令（`cat-file -s` 能取对象大小、`cat-file blob` 才拒非 blob）。想只起一次进程用
   `cat-file --batch`，但那要自己管超时——本刀选了两次 `subprocess.run`（各自 5s 超时）。
4. **测试夹具里 `git add -A` 会把已登记的 gitlink 删掉**：先 `update-index --add --cacheinfo
   160000,<sha>,vendor/lib` 再 `git add -A`，后者看到工作区没有 `vendor/lib`，就把 index 里的
   子模块条目 stage 成删除。要造「树里有子模块」的仓库，`update-index` 必须放在最后一次
   `git add -A` 之后。实测就是这样丢了一个 commit 的 gitlink（`test_get_tree_is_flat_*` 才发现）。

**顺带的两条**：裸仓库没有工作区，探测顺序必须是 `--is-inside-work-tree` →
`--is-bare-repository` → `--absolute-git-dir`（`.git` 目录两者都是 false，要拒绝）；游离 HEAD
时 `symbolic-ref` 退出码是 1 而不是空串，`default_branch` 的兜底要按退出码判（G06 D3）。

### T57 ❌ 评论按 marker 「查重」用子串会把围栏里的引用当成已发过（G04 已处理）

GitHub 的 issue comment 没有幂等键，G04 用正文里的 bot marker 当身份：POST 之前先查有没有
`raw_body` 以该 marker 开头的评论。第一版很自然写成 `marker in comment.raw_body`——**那是个坑**：
doc 14 §3 说 marker 在围栏/行内代码里是**字面文本**，于是「别人在代码块里引用我们的 marker」
（一句解释、一个示例）会被当成「这条已经发过了」，`post_comment` 直接返回那条别人的评论，
真正的评论永远发不出去，而且**测试全绿**（happy path 里没有这种评论）。
**修法**：查重是**前缀身份**——`raw_body.startswith(marker)`，与 doc 14「Bot 正文以恰好一个 bot
marker 开头」的契约一致。测试：`tests/test_github_write.py::test_post_comment_marker_inside_a_fence_is_not_an_idempotency_key`
（预置一条「围栏里引用 marker」的评论 → 仍必须 POST 且返回新 id）。反向注入 G04 #1 打的是同一片
代码的字节完整性（body 归一化 → 逐字节测试红），两条合起来才守住「marker 是身份、不是文本」。
**别再踩**：凡是「在正文里找一段特殊文本」的判定，先问「这段文本在正文里合法出现的所有位置」——
身份类标记只在**约定位置**（开头）才有身份含义。

## 远端标记（G05 首次出现）

### T58 ❌ 在正文里「找 marker」必须跳过围栏/行内代码：位置和上下文都是语义

doc 14 §3 说得很清楚：marker 在 fenced code / inline code 里是**字面文本**。G05 的解析器因此
先切出代码段（围栏整块、连反引号一起；行内 span 按等长反引号配对），再扫 marker，代码段原样
输出。反例很朴素：有人在一段示例里写 `<postel-m-…>`，如果解析器按整串扫，它就会变成一条活的
mention——UI 里凭空多出一个 chip，信任判定若也写错，还能被当成身份。

**与 G04 T57 是同一类坑的两面**：G04 的写面查重必须**只看前缀**（`startswith`），G05 的读面
解析必须**跳过代码**。验收：`tests/test_markers.py::test_a_marker_inside_a_fenced_block_is_literal_text`、
`::test_an_unclosed_fence_makes_the_rest_literal`、`::test_a_marker_inside_inline_code_is_literal_text`，
反向注入 G05 #2（拆掉围栏识别 → 第一条必须红）。

**别再踩**：判断"这段特殊文本有没有身份含义"要两个条件——**位置**（开头的 bot 标记 / 名字后紧邻
的 mention 标记）与**上下文**（不在代码里）。缺任何一个都会把引用变成声明。

### T59 ❌ 「可见名字 + 隐形标记」靠位置约定，序列化器必须拒绝不可逆的组合

doc 14 §2 的 mention 编码是「可见名紧贴 `<postel-m-…>`」。解析器只能按位置反推可见名：marker 前
**连续非空白**的一段（`<`/`>`/反引号也是硬边界）。第一版如果允许 `Text("请") +
Mention("Reviewer")`，序列化出来是 `请Reviewer<postel-m-…>`，解析器会把 `请Reviewer` 整段当成
可见名——round-trip 有损，而 bug 藏在"看起来正常"的正文里。

**修法（G05 D3）**：序列化器拒绝三类不可逆文档——mention 粘在普通文本后（名字会吞前文）、
可见名含空白/`@`/`<`/`>`/反引号、明文里出现 marker 形状 token；渲染后再用
`parse_body(..., honoured=True)` 把正文解析回来逐段比对，对不上就 `ValueError`。这样
"serialize → parse 保真"是**输出的结构性质**，不依赖测试记得覆盖。

**别再踩**：设计"可见快照 + 隐形 id"这类编码时，先写解析器的边界规则，再让序列化器**拒绝**自己
解析不回来的输入；"用转义（HTML entity / 零宽字符）修一修"会改远端正文，直接违反 G04 的逐字节
契约。

### T60 ⚠️ 左栏的 `data-state` 要挂在**段**上，不是挂在那份列表上（U01a 实测）

第一版把 `data-state` 写在 `#bots-list` 上（同 `#repo-list` 的旧形状）。两条立刻出问题：

1. **"断连要清空行"与"段要显示状态"抢同一个元素**：清空 `#bots-list` 的行之后，`data-state`
   还在它身上，CSS 只能靠 `[data-state] .rail-list` 这种自指选择器表达，规则越写越绕；
2. 真实浏览器验收当场抓到第二层：`renderRepos()` 在「没选仓库」时**提前 return**，而左栏
   仓库段的赋值写在了 return 之后 —— 绑定成功后左栏仓库段一直停在「正在读取仓库…」。
   这正是 T8 的同一类：**状态与数据放在同一条代码路径上，早退就把其中一半漏掉**。

**正解**：`<section class="rail-sec" data-state>` 拥有状态，`#rail-*-list` 只是行容器；
CSS 用 `.rail-sec[data-state=…] .rail-list { display:none }`；`repo.list` 的响应在
`renderRepos()` 的**早退之前**就喂给左栏（一次请求，两处渲染）。

**别再踩**：给"某个区域"加状态机时，先问「谁拥有状态」——拥有状态的元素不该同时是数据的容器。
