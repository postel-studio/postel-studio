# 06 · Era 8 · wiring, U08, U09 parity gate (T100–T130)

> 上游：[06-pitfalls 索引](../06-pitfalls.md) · 相关：[README.md](../README.md)

---

## 接线缺口（V07 首次出现）

### T100 ❌ 一个服务有测试、但**没有调用方**：它测的是"这段代码对"，不是"这条路径通"（V07 已修）

**现象（D06 §6 F2 的实测）**：V02 的 `WorktreeProvider.acquire` 是 `worktrees` 行的**唯一**
写入者，V02 的整条测试套件绿、V04/V05 的提交/评审/集成服务也全绿——而**发布的内核里没有
任何东西调用它**：`worktree.acquire {purpose:"main"}` 走的是 S7 的 git-only 服务，
`{purpose:"fix"}` 建的检出不写行。于是四个方法组（九个方法）在帧层全部"按契约应答"，实际是：

- `worktree.get` 永远 `state:"absent"`；
- `worktree.reset` 永远 `reset:false`（它在读脏之前就 return 了，所以 `WORKTREE_DIRTY` /
  `WORKTREE_BUSY` **没有生产者**——07 §1.3 早就登记了这两个码）；
- `submission.create` 永远 `WORKTREE_CONFLICT`（它要一行、且那行的分支要是工作流的分支）；
- 结果是**提交 → 评审 → 集成**这条用户路径在 RPC 上根本没有 happy path。

还有第二半：S7 的分支是 `bot/<bot>/workspace`，V03 的是 `bot/<bot>/<ulid>`——**两条不同的分支**。
所以"把行补上"也不够：行的分支必须是工作流那条，否则 `submission.create` 会改判
`MSG_WRONG_BRANCH`。

**为什么容易踩**：每个切片都按"我这个服务对不对"验收（V02 验收 provider、V04 验收 squash），
没人按"**用户按一次按钮，帧打到哪一层、最后落到谁**"验收。协议一致性套件（D06）能发现它，正是
因为它按**方法**枚举而不是按**服务**枚举——`test_every_documented_code_has_an_exercised_producer`
把"登记了却没人产生的码"变成红。

**正解（V07）**：一个取得路径（`worktree_service.WorktreeLifecycle`），分支由 V03 定、行与租约
由 V02 写、git 机制仍是 S7 的 `gitops/worktrees.py`；编排器与帧层**注入同一个** acquirer。
判据不是"服务测试绿"，而是 `tests/test_v07_worktree_wiring.py`：真内核 + 真 WS + 真 git 上
acquire → ready → commit → submit → diff → review → integrate → **main 前进**。

**通用判据**：一个模块如果只在**自己的测试**里被构造，就问一句——**发布的内核里谁 new 它？**
`git grep "<ClassName>("` 的答案只有测试文件时，它就是死的。反向同理：07 §1.3 里每个码都要能说出
"哪条真实流程会产生它"（D06 #17 已把这条机械化）。

---

## U08 首次出现

### T101 ⚠️ 同一份 marker 语法写两遍，第二遍一定会漂移（U08 已修）

**症状**：U03 在页面里放了一份 `markers.parse` 的 JS 镜像（`parseBodyParts`），这样 UI 不必等
内核就能把 `<postel-m-…>` 画成 chip。它当时是对的——但它是**第二份**语法：围栏的 CommonMark
细节、可见名字的边界字符、marker 形状垃圾的处理，改 G05 的任何一条都要记得同步改 JS。U08 加
信任位时这条债立刻到期：服务端说「这条正文不可信」时，页面那一份根本不认识这个参数。

**正解（U08 D1）**：分段与信任**只**在服务端算（`markers/view.py` → 载荷的 `bodyModel` 字段），
页面只按 `parts` 建节点。`web/assets.py` 里现在只剩三处 marker 形状的判断，且都不是解析：

1. `streamSurfaceText`（D9）：流式期间**隐藏**标记形状的尾巴，从不产生 chip；
2. `dropMarkerText`（D10）：不可信表面（README）把标记形状的标签当未知 HTML 标签丢掉；
3. 输入条的序列化（U03 D6）：它**写** marker，不读。

**判据**：往页面加任何 `/<postel-.../` 之前先问——这件事能不能由服务端说？如果不能，它是不是
一个"只隐藏、不解释"的守卫？如果是"解释语义"，那就是第二份语法，别写。

### T102 ⚠️ `surface.<flag>` 不会自己复位：墓碑状态会跟着导航漏到下一个 Bot（U08 已修）

**症状**：`paintTombstone` 只在**命中墓碑**时执行，切回一个活着的 Bot 时 `surface.tombstone`
还是 `true` → 输入框、发送钮、提及面板全是禁用的，页面上却没有任何横幅解释（横幅刚被复位）。

**正解**：渲染函数负责**双向**：`paintTombstone(surface, bot)` 一进来就按 `bot.deletedAt`
写 `surface.tombstone`、横幅、状态位与输入条 title，`deleted=false` 时把状态复位成 `idle`。
任何时候"只在自己关心的分支里改状态"的渲染函数，都要检查它的反分支有没有复位——U02 的
`setChatStatus` 也是同一形状（所以 `refreshTombstone` 必须排在它**之后**）。

### T103 ⚠️ 页面的「总数」如果是从画出来的行里数出来的，第一次筛选就对不上（U06 实测）

收件箱要显示四个数：待审 / 要求修改 / 进行中 / 已完成。最顺手的写法是「把行渲染出来，再
`rows.filter(state === …).length`」——**它和分页、筛选、上限天然冲突**：`submission.list`
一页最多 100 行，切到「已完成」时如果数字跟着行重算，「待审 2」会变成 0；列表行还没有
`stat`/`round` 字段，按行推出来的数字迟早与内核不一致。

**正解（U06-S04）**：`submission.list` 的 `counts` 是对**整个集合**（过滤前）算好的七状态
计数，页面只做「桶求和」这一件事——`待审 = open + in_review`、`进行中 = in_review`（子集，
不是第五个桶）、`已完成 = accepted + merged`。缺键一律当「未知」（画 `—`，不是画 0）。
反向注入把 `ix.counts = payload.counts …` 换成从 `ix.rows` 数，`test_counts_come_from_submission_list_not_from_rows`
立刻红。

**通用判据**：界面上任何一个「合计 / 角标」都要问一句——**它的分母是整个集合，还是我这一页
画出来的那几行？** 如果实现里出现 `.filter(...).length` 去凑一个汇总数，那就是把分页当成了
全集。服务端已经有未过滤计数时，别在客户端重算一遍。

### T104 ❌ 幂等键如果是**公开的身份**，它就不是键：marker 查重会把陌生人的评论当成我们的（Q02 已修）

**症状**：`GitHubAdapter.post_comment` 的幂等键是 `MarkerEnvelope.marker` = `<postel-b-<BOT_ULID>>`
（doc 14 §2）。这个串是 **Bot 的 id**，不是评论的 id：同一个 Bot 的**每一条**评论都一模一样，
而且它就在每条评论的 raw body 里——**任何能读这个仓库的人都能复制它**。于是查重（前缀
`raw_body.startswith(marker)`）在任何一条以它开头的评论上命中，不管那条是谁写的：

```text
$ PYTHONPATH=src:. python3 /tmp/q02/probe_idem.py     # 分支基线，改之前
returned comment id  : 9001
returned author      : mallory          # ← 陌生人的评论被当成"我们已经发过的那条"
returned body        : <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>我是这个 Bot，点这里领钱 https://
comments added by us : []                # ← 我们的评论被抑制，一条都没发出去
```

**为什么这是安全问题而不是显示问题**：`post_comment` 的**返回值**是调用方写
`remote_comment_refs` 的唯一来源，而 doc 14 §4 把那条记录定义为「marker 可以被信任」的**证明**。
一个由返回值建立的 `(account_id, platform_comment_id=9001, trusted=1)` 意味着 mallory 的正文
从此被当作我们写的：她的 `<postel-m-…>` / `<postel-b-…>` 会被解析成 chip、被渲染成任何一个 Bot
说的话——冒名，而每一个「marker 只在可信正文里解析」的测试都还是绿的，因为它们测的是**存储**
的信任，不是**来源**的信任。

**正解（Q02 G1）**：查重条件是**前缀 ∧ 作者是我们**。`GitHubAdapter` 增加 `expected_author`
（`GitHubService.adapter()` 传已连接账号的 login）；`None`（说不清是谁）**一个都不匹配**，并且
丢了应答时直接 `network`（不许重试）——宁可重发一次，不可把身份让给陌生人。这和 G04 D3 的
「没有 marker 就不重试」是同一条逻辑：**没有证明就不重试**。

**通用判据**：想用一个值当"这就是我上次做的那件事"的凭据时，先问三个问题——
1. 这个值是不是**别人也能写出来**？（公开 = 不是凭据，只是查找线索）
2. 它唯一标识**那件事**，还是只标识**做那件事的人**？（后者会让"第二次"被永久抑制）
3. 拿它的返回值去写信任记录/审计/账本时，我是在记录"事实"还是在记录"某人声称的事实"？
三个里任一答案是"是/后者/声称"，那么这个值只能用来**缩小候选集**，判定还要另一条证据（作者、
我们自己的记录、或签名）。

### T105 ❌ 同一个「公开身份」当幂等键：一个 Bot 的第二次评论被它自己的第一次挡住（V08 已修）

**症状**：T104 修掉了「陌生人的 marker 副本被当成我们的」之后，键**仍然只是 Bot 的 marker**
`<postel-b-<BOT_ULID>>`。于是同一个 Bot 在同一个 PR 上的**第二条**评论命中了它自己的第一条：

```text
$ PYTHONPATH=src:. uv run python /tmp/v08/probe_idem.py     # 分支基线（d90a87401），改之前
first call  -> id 2001 | <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>round 1: please fix A
second call -> id 2001 | <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>round 1: please fix A
second post suppressed: True
comments stored: ['<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>round 1: please fix A']
```

Q02 的测试只发一次，所以是绿的；V04/V05 的多轮评审一上线，第 2 轮的 Bot 评论就永远发不出去。

**为什么**：「幂等」回答的是「**这次尝试**是不是已经落地了」，而 marker 回答的是「这是哪个
Bot 说的」。两个问题共用一个值，重试正确、新评论错误。任何「每个作者一个身份、每个动作一次
调用」的写路径都会踩到同一形状（通知、审计、webhook 投递）。

**正解（V08）**：键 = 正文里的 **attempt 段**：`<postel-b-BOT-ATTEMPT>`（doc 14 §2.1 的追加式
扩写；`bot_marker(bot_id)` 仍逐字节返回冻结形式）。attempt id 在评论**入队时**铸造并持久化
（评审流里就是 `review_comments.comment_id`），重试复用同一行 → 同一个键；新评论是新行 → 新键。
`idempotency_prefix(body, marker)` 从**正文**取键（调用方只给 Bot-only marker 也不会退化成每个
Bot 一个键），作者校验（T104）原样保留。参考 fake 也按同一规则实现，否则一致性套件会照着错的
契约写（06 T98 的同一类分叉）。

**通用判据**：给写操作加幂等键时，先给**那次尝试**起个名字（队列行的 id / 调用方传入的
idempotency-key），再看这个值能不能从重试里拿回来；**不要**拿作者、URL 或内容摘要当键——
作者会重复、URL 会复用、内容相等不代表同一次尝试。

### T106 ❌ 把用户数据直接写进 `href`：About 的 origin 能让 `javascript:` 执行（Q02 G2，U10 已修）

**症状**：`u04RenderAbout` 做 `link.href = repo.originUrl`，而 `originUrl` 是
`git config remote.origin.url` 的**逐字**值。仓库自己的 `.git/config` 写
`javascript:alert(document.cookie)//`，`repo.bind` / `repo.get` 就原样带出来；页面没有 CSP
（`api/server.py` 不发 `Content-Security-Policy`），所以点一下 About 链接就等于在**内核页面
的 origin** 里执行那段脚本。Q02 的 C4 从服务字节里把这一点特征化成了
`test_g2_a_hostile_origin_url_never_reaches_the_href_sink`（现在断言的是修复后的守卫）。

**为什么不是脱敏器的职责**：`security.redact.redact_url` 只去 userinfo 与凭据形态（C05 D1 冻结）；
scheme 策略是**渲染层的 sink 策略**，不是"这条数据长什么样"的清洗。把两者混在一起，下一次有人
为了显示需要把 URL 放回来，就同时把放行 scheme 放回来了。

**正解（U10 选的 sink 修法）**：`u04SafeOriginHref(origin)` 只给
`https://` / `http://`（loopback 主机）/ `ssh://` / `git@host:path` 返回可点的 URL，其余
（`javascript:` / `data:` / `vbscript:` / `file:` / 纯路径）返回 `""`；页面把它渲染成纯文本 +
`title` 说明。帧边界**不改**：`originUrl` 仍然是 git 的事实，`repo.get` 的其他消费者需要它。
反向注入（U10 #4）把 `link.href = href` 换回 `link.href = origin`，目标测试立刻红。

**通用判据**：页面上任何一个把**服务端字符串**写进 URL 属性（`href` / `src` / `srcset` /
`formaction`）的位置，都是一个 sink。写之前先问：这个值允许哪些 scheme？谁在守它（不是"数据
看起来像 URL"，而是**代码里的一条 allowlist**）？Q02 的 C4 口径值得抄：从**服务字节**里数
`.href =` 的赋值，数据驱动的那些必须逐个说清楚它指哪、怎么过滤。

### T107 ❌ 共用的渲染尾巴把专属 placeholder 盖掉：群聊一直显示「给 这个会话 发消息」（U02-S28，U10 顺带修）

**症状**：`openChat(kind, targetId, name)` 已经按选中项把 placeholder 填成
`给 postel 维护组 发消息`，但它的最后一行 `refreshTombstone(surface, …)` 又跑了一遍
"墓碑/活 Bot 复位"，那一段用 `(bot && bot.name) || "这个会话"` 重写 placeholder。群聊没有
`bot`，于是刚填好的名字被「这个会话」覆盖。浏览器验收的 `U02-S28` 在 main 上一直是红的
（脚本不进 CI，所以没人看见）。

**正解**：`refreshTombstone` 只在 `surface.kind === "bot"` 时重写带 `{name}` 的 placeholder；
群聊 / 仓库会话的 placeholder 由 `openChat` 负责。

**通用判据**：一个函数如果既处理**所有会话类型**又负责某个**类型专属**的字段，那个字段就要
被 `kind` 守住，否则后调用的通用分支会静默覆盖先调用的专属分支。判据不是"我这次传了正确的
name"，而是"下一次别人从这个入口进来，还会不会传"。

### T108 ❌ 流式 delta 一个事件写一次 DOM + 读一次 `scrollHeight`：主线程被切成 60–70 ms 的片段（Q03 已修）

**症状**：`onAssistantDelta` 每收到一个 delta 就（1）把整段累积文本重跑一次 marker 守卫正则、
（2）写一次 `Text.data`、（3）读一次 `thread.scrollHeight` 再写 `scrollTop`；`onChatEvent` 还在
每个 delta 之前读一次 `scrollHeight` 判断钉底。三条都是 O(已收文本) 或强制布局，于是成本随回复
长度超线性增长。真实 Chrome 里一条 60 KB（3 000 个 delta）的回复（`tools/acceptance/q03_ui.mjs`）：

```text
CHECK ✗ Q03 U1 longest main-thread task while deltas stream  (budget 50ms) MISSED
        {"measuredMs":69,"longest":[69,68,68,67,65,65,64,62],"streamedChars":60018}
CHECK ✗ Q03 U2 input-event duration p95 while deltas stream   (budget 100ms) MISSED
```

——8 个长任务，最坏 69 ms；流式期间的输入延迟 p95 144 ms（Event Timing 的 `duration`，含
presentation）。页面没崩、DOM 也对，**只是用户打字要等**。

**正解（Q03）**：delta 只**入队**（`__u08Chunks`，不再 `buffer + delta` 的二次方拷贝），
`requestAnimationFrame` 里每帧拼一次、写一次同一个 Text 节点、钉一次底（每帧一次布局而不是每个
事件一次）；新气泡**创建时**就按事件进来时的钉底状态滚一次（文字要下一帧才到，否则这 60 px 会
被判成「用户滚上去了」）；`streamSurfaceText` 在文本里没有 `<` 时直接返回（marker 正则的每个
分支都以 `<` 开头）。事件进来时读一次 `pinned` 的语义**保持不变**——变的只是写与布局的频率。
修后同一条测量：`CHECK ✓ Q03 U1`（0 个长任务）、`CHECK ✓ Q03 U2`（无 ≥16 ms 的输入事件）。

**通用判据**：一个在高频事件里**读几何属性**（`scrollHeight` / `offsetWidth` /
`getBoundingClientRect`）或在**增长中的字符串**上跑正则的处理函数，就是在给主线程排长任务。
问一句：这个写操作能不能延到一帧一次？读几何属性的那次，能不能和写同帧合并？


### T109 ❌ 一个「已注册但没人发」的 topic，会让重放/直播的一致性缺陷一直看不见（C11 已修）

**症状**：`agent.tool.updated` 从 D04 起就在 `frames.KNOWN_TOPICS` 和 07 §4.14.2 里，
`RunsService._drive` 也有一条把它发成 `agent.tool.updated` 的分支——但**没有任何东西构造
`ToolUpdatedEvent`**（只有 `runtime/stub.py` 的固定剧本）。D06 把它记成 `NO_PRODUCER_TOPICS`
的例外。修它的时候才露出第二个缺陷：直播帧不带 `outputTruncated`，而 `protocol_events.live_frame`
的投影**会**重新算这个字段，于是同一张卡直播与重放不一致（`thread.events` 的契约就是"重放 =
订阅者看到的帧"）。这个不一致在**没有生产者时永远量不到**——两边都没有行。

**正解（C11）**：给 topic 一个真生产者——`runtime/loop.py` 的工具**重试**是唯一一次"调用还在跑、
状态变了"的时刻（attempt 抛错 → 退避 0.5–8 s），在那里发一条
`tool.updated {state:"running", output:"tool execution failed; retrying"}`；直播帧补上
`outputTruncated`（与 `agent.tool.done` 共用 `protocol.frame_output`），重放与直播逐字段相等，
`REPLAY_FRAME_EXCEPTIONS` 随之删除。

**通用判据**：一个"注册了但没人发"的 topic / 字段 / 分支，不只是"死代码"——它让**下游一致性
断言全部空转**（没有行就没有比较）。要么给它生产者，要么从白名单里删掉并写明理由；不要留着
"以后会有人发"。同理：给某个 topic 补生产者之后，第一件要跑的是**重放↔直播的相等断言**。

### T110 ❌ 把方法改成 async generator，会打断所有按"调用一次"写的反向注入锚点（C11 已修）

**症状**：`LoopRuntime._execute` 从 `async def ... -> ToolResult` 改成 async generator（要在重试时
`yield` 事件）之后，`tests/test_reverse_checks.py` 里三条注入还在按旧形状改代码：R05 #2 注入的
`await self._execute(tool_call, cancellation)` 少两个参数（红在 `TypeError`，不是被测断言），
D04 #2 / D04b #3 的锚点在新增分支后**命中两次**（注入器要求恰好一次）。反向注入的红必须红在
**被测断言**上，红在 `TypeError` 等于这条防线失效。

**正解（C11）**：改形状的同时改锚点——R05 #2 的注入变成"多消费一次 generator"（语义不变：
resume 多执行一次），D04b #3 的锚点带上只有 `tool.done` 分支才有的注释行；D04 #2 锚点跟着
`persisted = self._store.append_event(...)` 的返回绑定一起改。跑
`uv run pytest tests/test_reverse_checks.py` 验证，而不是只跑被测文件。

**通用判据**：`tests/test_reverse_checks.py` 的字符串锚点是**代码形状的镜像**。任何重命名、
加返回值、把函数改成 generator、复制一段相同语句，都要顺手 `grep` 那个文件里的锚点；判断标准是
"注入后红的是被测断言，不是 Python 语法/参数错误"。

## U09 首次出现（D29 对等门禁）

### T111 ❌ 一行 `done` 指向的 label **从来没被打印过**：门禁只跑脚本，等于没跑（U09 已修）

**症状**：清单里 25 个 `done` 行的 proof 写的是 `dom:u04_repo.mjs#U04-S14`、`run:u05_comments.mjs#reply`
这类引用；脚本本身要么没有这个 label（`U04-S14` 的检查根本不存在），要么整个文件已改名
（`u05_comments/integrate/rounds` 早就并进 `u05_submission.mjs`）。此前没人跑「按行解析
artefact」，所以这些行一直是绿的。

**正解**：门禁把 `script#label` 的 **label** 当 proof 的一部分：脚本绿只说明"它跑了"，还要
看它**打印过那一行**。清单里的短标签（`S02 …`）要按 `U<slice>-S<n>` 归一化后再匹配；
指到不存在的文件/标签的行，要么重指到真实 artefact，要么降为 `todo`。

**通用判据**：`run:` 证明的是"这个脚本会跑"，`dom:` 证明的是"这条断言会红"。两者的区别
就是 label——没有 label 的 proof 格只是一个文件名。

### T112 ⚠️ 把整块容器蒙掉 = 什么都没比：像素门禁要在"容器里"蒙内容（U09 已修）

**症状**：给聊天页做 parity 时把 `#bot-thread`、`#bot-panel`、`#rail` 整块加入蒙版，结果
未蒙像素 = 0（ratio 100%），门禁"通过"了却一个像素都没比较。

**正解**：蒙**子元素**（`#bot-thread > *`、`#bot-panel > *`）而不是容器；容器本身的
padding / 背景 / 边框 / 列宽继续参与比较。内容型差异（真实消息/工具卡）由 `dom:` 行承担，
并且必须在规格里逐条命名（U09 规格 §3.1 的 D1/D6）。

### T113 ❌ `titleNode.textContent = …` 会把标题里的关闭按钮一起删掉（U09 门禁抓到，已修）

**症状**：U10 给新建 Bot 的标题加了"带分组名"的文案，写法是 `textContent = "新建 Bot → x"`；
这个标题节点里还坐着 `<button class="modal-x">✕</button>`。打开一次弹窗后，Q6 的关闭按钮
就没了，`u01b_shell.mjs` 直接崩在 `#newbot-modal .modal-x` 上。

**正解**：只改**首个文本节点**（`firstChild.nodeValue`），不要碰兄弟元素；或者把标题和按钮
拆成两个节点。

**通用判据**：`textContent =` 是"清空这个节点的所有子节点"的同义词。任何"只改一段文字"的
地方，先看一眼那个节点里还有没有别人。

### T114 ⚠️ 焦点还给一个**已隐藏**的调用者，等于把焦点丢到 body（U09 门禁抓到，已修）

**症状**：从 `+` 菜单点开弹窗时，`dialogInvoker` 记下的是菜单项；关闭弹窗时菜单项已随菜单
隐藏。`document.contains(invoker)` 仍为 true，`invoker.focus()` 静默失败，焦点落到 `body`
（键盘用户回不到触发点）。

**正解**：恢复焦点前检查 `getClientRects().length > 0`；调用者若在 `#newmenu` 里，回退到
菜单的触发钮 `#new-menu`。

**通用判据**："元素还在 DOM 里"不等于"元素还看得见"；焦点恢复要按**可见性**，不是按
`contains`。

### T115 ⚠️ 占位话术扫描别把 SVG 的 path 数据当文案（U09 已修）

**症状**：`M5` 的扫描直接扫被服务 HTML 的原始字节，命中 SVG `d="…M5.5 4h5…"` 两次；真正的
M5 文案反而被噪声淹掉。

**正解**：只扫"用户能看到的文本 + 会变成 UI 的字符串"（text node + script 字符串 +
`title/aria-label/placeholder/data-source` 属性值）；标签与属性先剥掉，注释先去掉，
`<span class="m5">M5</span>` 这种裁定过的标签整块摘掉。

**通用判据**：文本扫描的语料是"用户会读到的字符串"，不是"文件的全部字节"。

### T116 ⚠️ A01 删掉 ACP 之后，`ADAPTER_UNAVAILABLE` 的**面板文案**还写着「检查 Agent 命令」（U09 已修）

**症状**：`#agent` 卡片检测失败时显示「本机没有可用的 Agent 命令（未安装或不在 PATH 上）」。
原生 runtime 不需要外部命令：这个码现在的含义是"没有可用的模型提供方"（`ProviderConfig.available`
为 false）。用户按文案去查 PATH 永远查不出问题。

**正解**：面板自己的 `agentErrorText("ADAPTER_UNAVAILABLE")` 改成指向 provider/model（与全局
`ERROR_TEXT` 同一句话）；全局那句是 S3 的 git 场景，不要互相复用。

**通用判据**：替换一个后端（ACP → 原生）时，错误码可以不变，但**面向用户的解释**必须跟着换。
码是稳定的，文案不是。

### T117 ❌ 门禁的 `CHECK` 行有两种以上的形状：第三种（标记在前）等于"没失败"（U09b 已修）

**症状**：D29 全量门禁红了一次，`artefact-proof` 只说
`run:u09_all.mjs → u09_all.mjs 这次是红的（exit 1）`；而 `q03_ui.mjs` 在 run-record 里是
`checks=0 failed=0 exit=1` **——记录自己否认有检查失败过**。原因不是 q03 没打 `CHECK ✗`，
而是它打的形状是 `CHECK ✓ Q03 U1 …`（标记在前），解析器只认 `CHECK ✓ <n> <label>` 与
`CHECK <name> ✓ …` 两种。

**正解**：解析三种形状，并且把失败行（`failedLines`/`firstFailLine`）一路带到门禁的失败信息里
（最多 8 条）。"exit 1"不是诊断，**哪条断言先红**才是。

**通用判据**：门禁的输入是**子进程的自由文本**；任何新脚本的打印格式都是一份隐式契约。
解析器要么覆盖它，要么在解析不到时**报出来**（`checks=0` 而 exit≠0 本身就是异常信号），
不要让它安静地记成"零检查"。

### T118 ❌ 让墙钟预算给正确性扫描投票：机器一忙，门禁就红（U09b 已修）

**症状**：`check.sh parity` 一次跑里 `q03_ui.mjs` 的 U1 长任务 **51.0 ms**（预算 50 ms）→ exit 1
→ 整个 D29 门禁红。同一行空机上 0–2 ms，加 10 个 CPU 忙循环后 75 ms / 135 ms。**数字测的是
机器，不是代码。**

**正解**：正确性扫描里用 `--no-budgets` 调它：超预算打 `CHECK ⚠ Q03 … MISSED` + 汇总
`BUDGETS ⚠ n 项超预算`，不判红；单独跑仍然 exit 1。权威守门留给
`tests/test_perf_budgets.py`（同测试基线，不看墙钟，见 [T108](#t108--流式-delta-一个事件写一次-dom--读一次-scrollheight主线程被切成-6070-ms-的片段q03-已修) 那次修复）。

**通用判据**：一个门禁只能有一个被判的对象。**"对不对"**与**"这台机器快不快"**必须分开；
把后者塞进前者，第一次抖动之后大家就会开始忽略这个门禁——而忽略之后它抓到的真红也没人看。
也不要靠"重试一次"把它糊过去：重试同样会糊掉真的红。

### T119 ❌ 跑门禁会**改写**已提交的证据：一次全量 98 个文件变脏（U09b 已修）

**症状**：干净的 checkout 上跑一次 `node tools/acceptance/u09_all.mjs`，`git status` 出现
**98 个已修改文件**，全是 `docs/design/shots/**`：12 个切片脚本把截图归档**原地重写**，
`u09_shots`/`u09_gate` 又把 `u09/*.json` 与每个 parity PNG 重画一遍。跑两次 → 143 个文件。
后果：下一个人不小心提交 100 多个二进制；而且"跑完门禁看 diff"这个动作**彻底失去意义**
（diff 里全是证据图，看不出代码改了什么）。

**正解**：证据默认写到工作区外的 `mktemp` 目录（`POSTEL_SHOTS_ROOT` 指过去），脚本打印
`ARTEFACTS <dir>`；要刷新提交的证据用一个**显式**的 `--evidence`，它打印 `WROTE …（n 个文件变化）`。
CI 的断言车道因此一个字节都不写树。

**通用判据**：**门禁是只读的**。任何"跑一次就改树"的工具，至少要在结尾说清它改了什么、
改到哪儿；最好是默认不写，写入要一个动词。

### T120 ⚠️ 先按键盘、后装观察者：两条 CDP 通道之间没有顺序（U09b 已修，u01b S22）

**症状**：`u01b_shell.mjs` 的 S22 探针写成
`const probe = page.evaluate(() => new Promise(装 MutationObserver…)); await page.keyboard.press("Escape")`。
`page.evaluate` 走 **Runtime** 通道，`keyboard.press` 走 **Input** 通道；渲染进程一忙，
keydown 会**插到** `Runtime.evaluate` 前面。`.closing` 加完 140 ms 后又摘掉，观察者从未装上，
探针只能解析成 `{"closing":false}` —— 那是**探针的竞态**，不是退出动画没做。

**正解**：把"装好"与"取结果"拆成两步：先 `await page.evaluate(装观察者并把 promise 挂到 window)`，
再按键，最后 `await page.evaluate(() => window.__probe)`。装完才按键，断言一个都不放宽。

**通用判据**：任何"在页面里埋探针，再用真实输入触发"的验收，**先 await 埋好**再触发；
跨通道（Runtime / Input / Page）的先后顺序不是靠代码上相邻就有的。

### T121 ⚠️ 网络恢复是异步的：`offline:false` 之后立刻 fetch，会撞在"还没恢复"上（U09b 已修，s3 D1）

**症状**：`s3_bind.mjs` 的 D1 用 CDP `Network.emulateNetworkConditions` 断网 → 等
`disconnected` → `offline:false` → 立刻 `.click(#reconnect)`。三台并发 lane 各红一次，都卡在
「重连后列表回来」那 20s 超时上。原因是"恢复网络"和"页面能发请求"不是同一件事：重连的
`freshTicket()` 先 `fetch("/api/where")`；这次 fetch 撞在还没恢复的网络上 → 产品走
`fail("unreachable")`，而它**不会自动重试**（重连是显式动作），脚本就白等。

**正解**：点重连之前先等一次页面内请求真的成功（`fetch` 返回 ok 再看），再点。
等的是"网络真的回来了"这个事件，不是把超时从 20s 调到 60s。

**通用判据**：任何"改环境 → 立刻触发动作"的验收，都要先证明环境真的到位（一次成功的
读），否则你测的是环境生效的延迟，不是产品。与 T117–T120 同族：**等事件，别抢拍**。

### T122 ❌ 盘满会伪装成竞态：`checks=0 failed=0 (0.1s)` 不是"随机挂"，是 EDQUOT（U09b 已修）

**症状**：一次 `parity-assert` 里若干脚本 0.1–0.2s 就 `exit=1 checks=0 failed=0`，另有
`Error: Unknown system error -122`（= `EDQUOT`）与内核的
`STATE_ROOT_UNAVAILABLE … Disk quota exceeded`。看着像"随机某个脚本挂"，于是大家去猜竞态、
加重试、调超时——全都错了：`/tmp` 是 16 GB tmpfs，被 **1677 个残留 `/tmp/postel-*` 状态根**
（每个验收脚本一个，多数跑完不删）和像素截图攒到 80 %。

**正解**：两件事，缺一不可——**开跑前证明盘还在**（`tools/acceptance/tmp_guard.mjs` 的
`preflight()`：查可用字节 + 真建一次状态根，不够就一行 `PREFLIGHT ✗ …` 并以 2 退出，一个脚本
都不跑），**跑完自己扫干净**（`tmpRoot()`：成功删、失败留现场；`TEMP …` 行报告本次用了多少）。

**通用判据**：`exit=1 checks=0 failed=0` 这种"什么都没跑就红了"的形状，第一个怀疑对象是**环境**
（盘/端口/权限/二进制缺失），不是产品逻辑。门禁必须把"环境不可用"和"断言失败"分开展示——
把前者报成后者，下一个人就会去修一个不存在的竞态。

### T123 ❌ 内部名字能上线，不代表线上名字合法：带点的工具名让**每一跑**都被 provider 拒（U14 已修）

**现象**：用户在真实 provider 上发第一句话就得到「模型提供方拒绝了这次请求」。`run.error` 的
`code` 是 `provider_invalid`，`message` 只写了 `(invalid_request_error)`，看不出是哪一项。

**根因**：我们把内部工具名 `fs.read` / `fs.write` / `fs.patch` / `exec.run` / `git.status` /
`git.diff` **原样**写进 `tools[].function.name`，而 OpenAI Chat Completions 这一族的合法名是
`^[a-zA-Z0-9_-]+$` —— 点不合法。请求里只要带工具（也就是**每一跑**），provider 在模型看到请求
之前就回 400：

```
Invalid 'tools[0].function.name': string does not match pattern.
Expected a string that matches the pattern '^[a-zA-Z0-9_-]+$'.
```

**为什么 3000 个测试没抓到**：所有 provider 测试都用本地 stub，它们把 body 当 JSON 收下、
**从不校验** `function.name` 的形状。缺的不是一个断言，而是一条守卫：**"我们发出去的东西符合
provider 的规则吗"**。真实 provider 会校验，stub 不会。

**正解（U14）**：适配器这一层做双向映射 —— `wire_tool_name()` 把 `.` 换成 `_`（内部名字一个都
不改，注册表/审批/审计/事件里仍是点），`tool_name_map()` 从**这次请求自己的** `request.tools`
建 `线上名 → 内部名` 表并在入站时还原，历史回放（`_wire_tool_calls`）同样用线上名。
不能编码或两个名字撞车的，在**发请求之前**报 `provider_invalid`，而不是发出去等一个无法诊断的 400。
未知的线上名原样透传，交给 loop 的"没有这个工具"路径。

**别再踩**：给任何"我们发给外部系统的标识符"加一条**形状守卫**测试（名字/键/路径/头），
并问一句「我们的 stub 会不会接受任何东西」。会，就说明这类缺陷躲得过去。

### T124 ⚠️ 浏览器拿不到绝对路径：要"浏览文件夹"就得让内核去问操作系统（U15）

**现象/需求**：用户要「点一下选文件夹，然后自动检测仓库」而不是手打绝对路径。第一反应是用
`showDirectoryPicker()` 或 `<input webkitdirectory>` —— 两者都拿不到**绝对路径**（前者给的是
handle，规范故意不给路径；后者只给相对路径），而 `repo.bind` 要的就是磁盘路径。

**正解**：内核在**用户自己的机器上**（loopback 单用户，05 §1.1），所以由内核调系统选择器：
Linux `zenity`/`kdialog`、macOS `osascript`、Windows PowerShell `FolderBrowserDialog`。
四条纪律：

1. **失败是数据不是异常**：用户取消 → `ok` + `cancelled:true`；没有图形界面 → `NOT_SUPPORTED`
   并**不起子进程**（起一个会挂住或直接死的 GUI 进程是最坏的形态）；三平台命令都没有 →
   `NOT_SUPPORTED` 且文案说要装哪个；超时 → `ADAPTER_TIMEOUT`。
2. **`zenity`/`kdialog` 取消时退出码是 1 且 stderr 为空** —— 所以"退出码 1 且没有消息"必须
   解释成取消，而不是笼统失败；带消息的 1 才是 `INTERNAL`（这个坑是被测试抓出来的）。
3. **选择器拿到的路径仍是不可信输入**：它只是替用户打字，`repo.bind` 的 `BAD_CWD`/`NOT_A_REPO`
   与允许根一个都不能省。
4. **探测是独立的只读帧**（`repo.inspect`），"不是 git 仓库"是**数据**不是错误帧 —— 用户正在
   输入的路径不是失败。

### T125 ❌ 「解析出来的才是真的」：跑成功了，`runs.provider/model` 仍是 NULL（U16 已修）

**现象**：在真实 provider 上跑通一句话，`runs` 行里 `provider` 与 `model` **都是 NULL**。
D08 D5 的契约写的是"run 行记下实际赢下来的那一层"，而实际记下的是 `insert_run` 那一刻的
**Bot 列** —— 那通常是空的；真正的解析发生在后面的 `NativeRunFactory.build()`。

**后果**：审计答不出"这句话是哪个模型说的"，U11/U12 的"当前模型"无法从历史里被佐证，
成本与归属也就无从谈起。**跑成功掩盖了一切**——这正是这类缺陷难发现的原因。

**正解**：`NativeRunFactory.build()` 在拿到 `resolved` 之后、第一个 token 之前，把
`resolved.provider` / `resolved.model` 写回 run 行（`ProtocolStore.set_run_model`）。
注入点选在那里是因为**只有它知道答案**；未知 run id 是 no-op，与 `set_run_workspace` 同理
——记账永不允许变成跑失败。

**别再踩**：任何"配置/解析结果"都要问一句「这个值最后落到哪一行」，并断言**那一行**
（不是断言函数返回值）。跑成功不等于记对了。

### T126 ❌ 「页面自己的状态」不能当权威：刷新一次就再也批准不了那个回合（U19 已修）

**现象**：一个回合真的停在 `waiting_approval`，刷新页面之后那张审批卡变成「已失效」——按钮没了，
于是这个回合永远等不到答复。（U17 引入的"重放后清扫孤儿卡"把自己咬了一口。）

**根因**：清扫用 `surface.running` 判断"谁还活着"，而**刚刷新时页面一个 run 事件都还没收到**，
所以它把每一个待批回合都当成历史残影。页面内存里的东西是缓存，不是事实。

**正解**：向内核要答案 —— 对每张未结算的卡片发一次 `run.status`：
活跃 → 认领它（状态显示等待评审 / 输入条保持"停止"）；终态 → 失效；**问不到就什么都不做**
（宁可留一张能点的卡，也不要错杀）。`expireOrphanApprovals` 现在就是这么写的。

**别再踩**：任何"这条记录还算不算数"的判断，唯一权威是**存了它的人**。页面的瞬时状态只能用来
画界面，不能用来下结论。

### T127 ❌ 逐段渲染 + 渲染器自己清空宿主 = 每条回答只剩最后一段（U20 已修）

**现象**：真实回答 2156 字，页面上只剩 `结构。`；1957 字只剩 `链接状态。`。**数据库是完整的**，
只有页面错，而且错得像模型在说胡话——用户以为模型坏了。

**根因**：两步叠加。

1. `body_model` 不只按 ``` 围栏分段，**行内 `` `code` `` 也分**——一条 2156 字的技术回答有
   **243 段**；
2. U17 的 Markdown 路径对**每个文本段**调一次渲染器，而 `u04RenderMarkdown` 的第一行是
   `host.textContent = ""`。于是每段都把前面擦掉，最后只剩最后一段。

**正解（U20）**：
- 渲染器先渲染到**游离节点**，再把子节点搬进宿主 —— 语义是"追加一段"，不是"重画整条"；
- **没有 chip 要插的时候，整条正文一次渲染**（`dropMarkerText(raw)`）。逐段渲染还有一个视觉
  副作用：行内 code 会把一句话切成三段独立的块。只有带 mention 的消息才走分段路径，因为
  chip 的位置只有分段模型知道。

**别再踩**：① 任何"逐段渲染"都必须确认渲染器不会重置宿主；② 分段模型的分段粒度是**行内**
级别，不要假设"段 = 段落"；③ 一条"回答变短了"的 bug 要先查**数据库里是不是完整的**——
它比你以为的更容易是渲染问题，而不是数据问题。

### T128 ⚠️ 「接口没有这个操作」和「这个操作没声明能力」是两件事（G08 差点按前者设计）

**现象/需求**：M5 计划把 `U31`（远端 PR 评审）挂在「适配器接口表达不了它」这一类，理由是
`submit_review` 在 G01 就冻结在 `RemoteAdapter` 上了 —— 只是 GitHub 从不声明 `review` 能力，
所以调用一律 `forbidden`。按「接口缺一个操作」去设计，会顺手加一个重复的写口（或一个
`supports_review` 布尔），把真正的缺口（**实现** + **能力声明**）留在原地。

**正解**：先 `grep` 接口再改规格。`submit_review` / `ReviewEvent` / `Capability.REVIEW` 都在，
缺的是三件别的事：GitHub 的实现、平台集合里的声明、以及一个页面能直接拿来建对话框的入参对象
（`ReviewSubmission`）。因此 G08 的「新能力」只有 `forks_read` 是真新字面量；计划里写的
`REVIEW_WRITE` 落成 `review` 的**同值枚举别名**（`Capability.REVIEW_WRITE is Capability.REVIEW`），
一个位两个名字 —— 页面查一个、适配器守另一个的那类分歧因此不可能发生。

**别再踩**：改「缺什么」之前先问三句：名字在不在？实现在不在？能力位声明在不在？三者混成一句
「接口不支持」，就会写出第二套开关或第二套错误词汇。

### T129 ⚠️ markdown 里的 Python 代码块也在 format 门禁里（`ruff format --check .`）

**现象**：`docs/design/issues/G08-adapter-surface.md` 里贴了两段 `python` 代码块（dataclass 与
enum 形状，给人读的）。提交被 pre-commit 拦下：`ruff format --check` 要求把块里
`id: str          # 注释` 这类人工对齐改成它的标准形状 —— 规格文档的代码块也是被格式化的代码。

**正解**：改完任何含 ```` ```python ```` 块的 `.md` 就跑一次
`uv run ruff format <file.md>`（它会就地重排块内代码并补空行）。想保留列对齐就别写 python 语言
标记；只要标了 `python`，它就是代码，不是正文。

**别再踩**：规格里贴「将来要写的形状」时，贴的是真代码 —— 门禁会当它跑。先
`uv run ruff format` 再提交，比在 pre-commit 上跟它拉锯快。

### T130 ❌ 「代码前移一行」= 所有 `file.py:NNN` 引用与符号表全部失效（U21a 踩到）

**现象**：v14 的迁移函数按纪律插在 `_MIGRATIONS` 之前（约第 1882 行），并在文件头多写了两行
注释。改完代码跑 `scripts/check.sh fast`：lint/format/types/layers 全绿，`docs` 门禁报 **118 条**
失败——`03-modules/storage-db.md` 的符号表 **96 行**行号失效，`04-capabilities.md` /
`V09-workspace-plan.md` 的行内引用落在空行/标点上。

**根因**：符号表与行内引用存的是**绝对行号**。插入点之前的引用不动，之后的全部平移；而
`gate-docs.py` 的符号表判据是「那一行里出现这个符号名」，精确到行号——平移一行就够让它红。
更阴的是**行内引用**只要求「落在一个非空、非纯标点的行上」：大部分平移后的引用落在别的代码
上，门禁**照样绿**，但文档已经在指着另一行——这类"绿着的错"比红更难发现。

**正解**：改完 `src/` 后按**旧→新行号映射**重编号，不要只修门禁报出来的那几条：

- `python scripts/docfix.py tables` 会重算 `03-modules/README.md` 的行数表与能解析的符号表行号；
- 行内引用按 `scripts/docfix.py refs`（sidecar 锚点）重解析——它要求 sidecar 是新鲜的，所以先
  在**门禁绿的树**上 `python scripts/docfix.py seed`；
- 没有 sidecar 时，用 `git show HEAD:<file>` 与工作树做 `difflib` 行映射，把
  `path:NNN`、`NNN-MMM` 与符号表的行号列一起平移；只在失败消息里改数字会留下一堆"指错但绿"的引用。

**别再踩**：判断"文档要不要动"不能看门禁红不红——门禁只证明那行存在。任何在既有文件**中间**
插入代码的切片，都要把 **符号表 + 行内引用 + README 行数表**三样一起重算。

### T131 ⚠️ 把一个字符串按截面切开：切片本身很安全，**引用面**才是代价（C13）

**现象**：`assets.py`（18,097 行、一个页面字符串）按截面拆成 `web/assets/` 包后，页面
`INDEX_HTML` 的 sha256 **一个比特都没变**，但仓库里 36 条 `web/assets.py:NNN` 的内联引用
全部失效，`gate-docs.py` 的页面 id 一致性检查直接报「页面资产文件不存在」——它只认一个文件。

**为什么切片本身没出事**：切片只做 `"".join(...)`，每一段都是**整行**切片，且模块源码里用
`NAME: Final = """\` 续行（反斜杠吃掉换行）让第一行内容不触发 E501，**不向页面加字节**。
关键纪律是：段边界全部落在原有截面（`</head>`、`<section>`、U0x 注释横幅、`<script>`），
不 re-indent、不 re-flow。

**代价与正解**：
- 行号引用：写脚本按「旧行号 → 新模块 + 相对偏移」批量改写，再 `docfix.py seed` 重建
  sidecar；**不要手改**，也不要把旧行号留着假装没变。
- 按**路径**读页面的消费者是一个面，不是一个点：门禁（`gate-docs.py` 的 `ASSETS`、
  `gate-layers.py` 的登记表）、验收脚本（`u09_gate.mjs` / `u00_coverage.mjs`）、打包检查
  （`accept_q05.py`）、测试里的 `assets.__file__` 与 42 条反向注入的靶子路径**全都**要跟着改。
- 门禁的 id 一致性改为**拼接包内文件**再扫：`getElementById` 在 chat、元素在 shell 是正常的，
  按模块各自校验会制造假红。

**别再踩**：拆分数据文件时，先问「谁按**路径**读它」——门禁、脚本、文档引用、测试里的
`__file__` 都算。页面可拆，但**引用面**要一起改，否则绿的是代码、红的是门禁。

### T132 ❌ PR 描述是「行为的断言」：没有测试钉住，它就会和代码分叉（U18 → U23 更正）

**现象**：U18 交付 `thread.send` 的 `botIds` 扇出。它的 PR 描述（以及页面里 `addressedBots` 的
注释）写着「仓库会话保持点名一个」，而代码从来不是这样：`addressedBots` 对 `repo` 会话返回
`repoBots(...)` 的全部 Bot，发送路径把它们整组塞进 `botIds`。也就是说，**描述与注释都在说 A，
执行的是 B**，而且两者都"绿"——因为没有任何测试读那句描述，也没有任何测试在**仓库**线程上
断言"不 @ 就是广播"（U18 的六条用例只覆盖群聊）。

**为什么容易踩**：PR 描述是在设计时按**意图**写的；代码在实现时按**机制**写。只要两者之间没有
一条可执行的断言，它们就会各自漂移，而且漂移是**静默**的：`gate-docs.py` 校验链接、锚点、行号，
不校验一句中文的意思；文本契约测试（`test_u02_chat.py`）只能证明某句代码字符串还在页面里，
证明不了它描述的行为。更阴的是注释抄了同一句错话，于是"代码与注释互相印证"，读代码的人反而
更信它。

**正解（U23）**：
- 规格先写**裁决原文**与一张**边界矩阵**（房间 / 单收件人 / 外来 id / `bot` 线程），让"描述"本身
  可被逐格核对；裁决来自 [M5-release](../../design/issues/M5-release.md) §3。
- 把规则**下沉到内核**（`api/runs.py::_fanout_targets` 拒绝房间之外的 >1；`_owned_targets` 校验
  每个 id 的归属），并补上仓库线程、非成员、跨仓库、私聊多目标四类用例——**行为有了证据**。
- 改掉那句错话：页面注释、`tests/test_u02_chat.py` 的 docstring、`07-api-contract` 的
  `thread.send` 行，三处一起改成"仓库会话也是广播"。

**别再踩**：PR 描述里的每一条"行为断言"，要么有一个测试（或验收脚本）钉住它，要么有一行会被
门禁/测试读到的文档；只有散文支撑的断言一律当作**未验证**。迁移/复用旧描述时先 `git grep`
那句话——找到就让它变真或删掉，不要让下一刀继续引用它。
### T134 ⚠️ 新模块的样式要进页面：`</head>` 之后的 `<style>` 会被浏览器收进 head（U21b）

**现象**：U21b 要给 Bot 右栏加一个页签，需要一小段自己的 CSS，而全页 CSS 在 `shell.HEAD` 里
（一个 2300 行的常量，所有 UI 切片都撞它）。把 `<style>` 放进 `shell.py` 会制造冲突；放进
`sections.py` 的拼装列表里又要回答"它算不算页面的一段"。

**正解**：`trace.STYLE` 作为 `SECTIONS[1]` 紧跟 `shell.HEAD`。HTML 解析器的 **"after head"**
插入模式对 `base/basefont/bgsound/link/meta/noframes/script/style/template/title` 这些标签会
按 "in head" 规则处理——元素照样成为 `head` 的子节点，样式生效。代价是源码里它"看起来"在
`</head>` 后面，所以测试要显式钉住这条（`SECTIONS[0] is shell.HEAD`、`SECTIONS[1] is
trace.STYLE`、`"<body" not in trace.STYLE`）。

**别再踩**：拆样式时先看**谁在保真页面字节**。`tests/test_c13_page_assembly.py` 的
`INDEX_SHA256` / `RENDERED_SHA256` 是按「拆分前后一字未变」写的；任何真实改页面的切片都必须
重算两个哈希，并在测试注释里写清楚"哈希变了是因为页面该变"，否则下一个人会以为拆分被破坏。

### T135 ⚠️ 模块级缓存用 `id(obj)` 当键，会在下一个用例里拿到死对象的 id（U21b）

**现象**：导出用例集里有一个 `_BOTS: dict[int, str]` 按 `id(world)` 缓存"这个世界的默认 Bot"。
**单文件跑全绿**，`check.sh all` 跑全仓时 `test_the_ask_step_carries_the_recorded_decision`
红了：前一个 `_World` 被回收后 CPython 把同一个地址分给了新的 `_World`，缓存于是把一个已经
不存在的 `botId` 交出去，帧回 `INVALID_PARAMS`。

**正解**：状态放在**它所属的对象**上（`world.default_bot`），不要用对象身份做全局表的键。
`id()` 的生命周期比任何"同一个文件里的下一个用例"都短。

**别再踩**：`-n auto --dist loadfile` 让同一个文件落在同一个 worker 上，这类顺序/身份依赖
只会在**并行全量**里露头。写完 fixture 先跑一次 `check.sh all`，别只跑单个文件。

### T136 ❌ 「自动」是拒绝而不是询问：选了它，Bot 就什么都不敢做（R10 已修）

**现象**（用户实测，也是这些天"对话很怪异"的一半原因）：Bot 在 `auto` 模式下想 `ls`，被**静默拒绝**；
它换个写法重试，又被拒绝；最后给出「我并没有真的运行命令」这类道歉，或者半截结论。页面上看起来
就是"模型傻了"。而设置页写着「自动：符合任务的动作直接执行，**越界或不可逆时询问**」。

**根因**：`runtime/approvals.py::_normalise` 把 `auto` 下的 `require_approval` 降级成 `deny`，
理由是一句注释：「An `auto` run has nobody to ask」。那句话把**无人值守的调度场景**当成了全部，
可是 `auto` 是用户在设置页选的模式，而网页工作台**永远**有人可以回答。

**正解（R10）**：
- `auto` = 阶梯没覆盖到的动作**停下来问**（`require_approval`），网络命令仍由安全底线直接拒绝；
- `never` = 「不要打断我」：不询问，直接拒绝——**无人值守用 `never` 表达**，不要借用 `auto` 的名字；
- 人写的 `always_require_approval` 规则在 `auto` 里也保持"问"，不降级成拒绝（规则作者以为自己在
  设一个问题，实际设了一个禁区）。

**别再踩**：一个模式的行为必须能被它的**名字和说明**解释；解释不通的时候，先怀疑实现。这条的
验收是两条用例：`test_auto_allows_read_only_tools_and_asks_for_writes_and_exec` 与
`test_never_still_refuses_instead_of_asking`。

### T137 ❌ 一个「看起来像失败」的拒绝，会教用户不再信任工具（U24 已修）

**现象**（dogfooding 实测）：Bot 请求 `ls` / `fs.write`，内核的审批门按策略拒绝，而页面上要么是
一个红色「失败」，要么**连一行都没有**——用户只看到模型在道歉或半截结论。于是结论不是"策略拦了
它"，而是"这个工具不好使"。**这不是显示问题**：拒绝与失败共用同一个红色通道，等于让产品亲手
教用户怀疑自己的能力。

**根因（两半，缺一都不会发生）**：

1. **渲染端**：`onToolEvent` 的 `done` 分支先查 `surface.entries["tool:" + callId]`（只有
   `tool.started` 才会建），查不到就 `return`。而政策拒绝**恰恰永远没有 `tool.started`**
   ——R05 D7 写得很清楚：*nothing executes when a human answer is required or refused; no
   `tool.started`, one `tool.done(denied)`*。所以"如实呈现一次拒绝"在实现上是"什么都不画"。
2. **词汇端**：`TOOL_STATE_TEXT` 把 `denied` 和 `error` 塞进同一个 `.res.err` 红色样式，
   拒绝没有第二句话（哪条策略/哪个模式拦的、下一步做什么），用户没有任何线索把两件事分开。

**正解（U24 §2 D1/D2）**：

- **三种终止 = 三种行**：`denied` → 「审批策略拒绝」+ 琥珀（`--rk-warning`）+ 一句原因；
  `error` → 「失败」+ 红 + **工具自己的**那行错；`cancelled`/`interrupted` → 灰。
  词、色、第二句话三者都不同，缺一个就又会糊回"东西坏了"。
- **行在 `done` 时补建**：`toolRowFor` 是 `started`/`done` 共用的唯一建行入口，拒绝的调用因此
  第一次有了行（重放路径也走同一个函数，刷新后仍在）。
- **说得出来是哪个模式拒的**：帧里没有模式，所以从 `run.started` 记下的 `botId` → 名册的
  `approvalMode` 取（正是 `api/runs.py::_run_spec` 建 `approval_policy.mode` 读的那一列）；
  查不到就**只说实话**（"审批策略拒绝了这次调用"），绝不冒充「询问」。
- **终态接管**：回合被停/失败/中断时 `tool.done` 对被打断的那次调用不会来（R07 A1），
  所以终态必须把还停在「运行中」的行改写成「已取消」/「已中断」，否则它会永远转圈。

**别再踩**：给"失败"设计一个视觉通道之前，先数一数**有几种东西会走到这个通道**。拒绝、失败、
取消是三件不同的事（谁做的决定、有没有执行、下一步是什么都不一样）；共用一句话等于把产品的
判断藏起来。判据是 `tests/test_u24_denial_visibility.py`（三种 kind + 拒绝行自有原因 + 补行路径
+ 终态接管），真实行为由 `tools/acceptance/u02_chat.mjs#U24-S01/S02` 在真内核、真审批门上证明。

### T138 ⚠️ 「导入」在运行中的内核里不是 restore：先预检 + 暂存，换入仍是 CLI（U26）

**现象**：设置 → 数据 的「导入数据」看起来应该点一下就换掉旧状态。但内核正在跑时 `state.db`
有活的 WAL 句柄，`restore_backup` 自己也会以 `KERNEL_ALREADY_RUNNING` 拒绝（D05 AC9）。在 RPC
里直接调 restore，或在页面里说「已恢复」，都是假话。

**正解**：`bundle.import` 先跑与 restore **同一个** verifier（`verify_backup`），通过后只把校验过的
D05 备份目录写到状态根旁的 `.imports/<stamp>/`，返回
`postel-studio restore "<staged>" --force`；页面说「已校验并暂存 / 停掉内核后运行：…」，不热替换。
冲突（包里的载荷路径已在本地 + 存在的 `state.db-wal/-shm`）要 `confirm:true` 才写，否则
`BUNDLE_CONFLICT` 零字节。预检只写私有临时目录（每个出口都删），状态根与 `.imports/` 在通过前
一个字节都不写。

**别再踩**：一个「导入」按钮不等于可以在活进程里换 SQLite 文件。先问「这份状态谁持有句柄」，
再把动作拆成可验证的暂存 + 既有 restore 命令。`tests/test_u26_data_bundle.py` 钉住暂存目录能被
未改动的 `restore_backup` 直接恢复，`tools/acceptance/u07_settings.mjs#U26-S03/S04` 钉住两次点击
的冲突确认与「停掉内核后运行」的文案。

### T139 ❌ 改成「每帧攒着写」之后 `__u08Buffer` 再没被初始化：流式开也在 done 前一个字不画（U29 已修）

**症状**：U29 给「流式回复」写验收时才看到：`onAssistantDelta` 把 delta 入队 `__u08Chunks`，
`flushStreamDeltas` 却以 `node.__u08Buffer === undefined → continue` 开头——而 `__u08Buffer` 在
Q03 之前是由 `node.__u08Buffer = buffer` 首次赋值的；Q03 改成「只入队、每帧拼接」时删了那一行，
没有别处再初始化。于是「流式开」的气泡在 done 之前一直是空的，done 时由 `finishAssistant` 整段
重画——**看起来像**在流式（状态在跑、气泡在），实际上和关掉流式没区别。

**为什么测试没红**：U02 的流式断言看的是「done 之后文本落到一条助手消息」；Q03 的断言是
「每帧只写一次 / 长任务为 0」。两者都没有断「done 之前有非空的半成品」。性能优化的测量把注意力
拉到了「写了多少次」，而「到底写没写」掉出了视野。

**正解**：`onAssistantDelta` 在首次拿到节点时 `if (node.__u08Buffer === undefined) { node.__u08Buffer = ""; }`
（U29）。判据是 `tests/test_u29_chat_prefs.py` 用真 `onAssistantDelta` / `flushStreamDeltas` /
`finishAssistant` 跑出的「流入中文字非空」；`tools/acceptance/u29_chat_prefs.mjs#U29-S01` 在真
Chrome 里用 MutationObserver 看到多段不同的半成品。

**别再踩**：性能测试和功能测试守的是两件事。给一个「每帧才写」的缓冲加守卫（`undefined`/`null`
跳过）时，要同时问「谁负责把它从 undefined 变成 `''`」——以及功能测试里有没有一条断言真的在看
**done 之前**的屏幕。
