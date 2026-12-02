# tools/acceptance — 真实浏览器验收脚本

> 不是 pytest，**不进项目依赖**，**不参与 CI**。它的存在是为了补 `tests/` 补不了的那一块：
> 前端 DOM 的真实行为（[06-pitfalls T9](../../docs/codemap/06-pitfalls.md)）。

## 为什么需要它

`tests/test_bind.py` 能证明接口行为（真实 git + 真 SQLite + 真 WebSocket），但**不能证明**
「左栏真的出现了仓库行」「断连时真的显示『已断开』而不是空列表」。pytest 里没有浏览器。
S3 实施期间这两条只能靠手工点；手工点 = 不可复现 = 下一个人不会做。所以把它落成脚本。

它**不**替代 pytest：断言都在 pytest 里（可 CI、可反向验证），这里只验"眼睛能看到的那一层"。

## 两族验收脚本，别混着读（A02）

仓库里有**两族**验收，前置条件和可信度来源完全不同：

| 族 | 文件 | 跑什么 | 需要什么 |
|---|---|---|---|
| **协议/端到端验收**（Python，**进 CI**） | `scripts/accept_m1.py` / `accept_m2.py` / `accept_m3.py`（共用 `scripts/accept_common.py`，内核由 `scripts/accept_kernel.py` 起） | 真内核子进程 + 真 WS 帧 + 真 git + 真工作区；模型由 plan 驱动的 R02 `FakeProvider` 回答 | 只要 `uv sync`。**没有凭据、不联网、不需要 opencode**。真模型那一步是 `POSTEL_ACCEPT_REAL_MODEL=1` 的 opt-in，没开就 `SKIP 真模型: <原因>` |
| **浏览器验收**（Node，**不进 CI**） | 本目录的 `s*.mjs` | 真 Chrome + 真内核，点真按钮、读真 DOM、截图 | `uv sync` + Chrome + `puppeteer-core` |

A02（`docs/design/issues/A02-acceptance-native.md`）只重写了第一族：A01 删掉 ACP 之后，
`accept_m1/2/3` 原本要"装 opencode + 快照 opencode 凭据库"才跑得起来，那条路已经没有消费方了。
第一族现在的口径是「**零凭据、零网络，仍然是真内核**」。

**已知状态（U09 收尾时重新核对过，不再是"待重写"）**：A02 §7 说过 `s9`–`s13` 仍按 ACP 时代写。
U09 把每条脚本**对着当前页面逐个核对**（`#id` / 帧是否还在），结论分两类：

- **重基线（保留）**：`s9_agent.mjs` 的 Agent 通道卡片还在页面上（`#agent`），A01 之后是原生
  runtime——正例改成配置 provider（`native` / `native/1` / `streaming,tools,approvals`），负例改成
  "没配 provider → `ADAPTER_UNAVAILABLE`"；`s6_bots.mjs` 按 D03 的**全局 Bot 名**改用
  `builder-two`；`s7_worktree.mjs` 按 D04a/V02 的分支形状 `bot/<bot>/<ULID>` 断言；
  `s18_states.mjs` 按 U07 的主题单一出口（`localStorage["postel.theme"]`）切浅色。
- **退役（不假装绿）**：`s10_dispatch` / `s11_candidate` / `s12_inbox` / `s13_review` 驱动的是
  M2/M3 **workbench** 的派活→候选→评审闭环；选中仓库后 `#workbench` 被 M4 壳隐藏，且该闭环
  依赖 A01 已删掉的 ACP agent 去改工作区。它们的证明由 `u06_dispatch` / `u06_inbox` /
  `u05_submission` 接手。脚本移到 [`retired/`](retired/README.md)，逐条写明原因与替代脚本。

`s3`–`s8`、`s15`、`s17`、`s18`、`q03_ui` 与 ACP 无关，U09 门禁每次都会跑它们。

## 怎么跑

前置（一次）：

```bash
# 1) 项目本身能跑
uv sync

# 2) 本机有 Chrome（任意一个路径都行，二选一）
google-chrome --version
# 或    POSTEL_CHROME=/path/to/chrome node tools/acceptance/s3_bind.mjs

# 3) 有 puppeteer-core（**不用**装进项目；全局装即可）
npm install -g puppeteer-core          # 或任意能让 node 解析到它的位置
```

运行：

```bash
bash scripts/check.sh                  # 先保证代码是绿的（门禁全过再跑验收）
node tools/acceptance/u00_coverage.mjs # U00：对等清单自身的 8 项覆盖率门禁（只要 node，
                                       #      U09 的第一道门——清单/原型/页面对不上时先在这里红）
node tools/acceptance/s3_bind.mjs      # S3：绑定仓库 → 左栏出现
node tools/acceptance/s4_branches.mjs  # S4：点仓库行 → 主区出现分支列表
node tools/acceptance/s5_diff.mjs      # S5：点分支行 → 主区出现统计 + 着色 diff
node tools/acceptance/s6_bots.mjs      # S6：左栏出现 Bot → 点开看 charter 全文与记忆目录
node tools/acceptance/s7_worktree.mjs  # S7：分配工作区 → 磁盘上真有 worktree → 回收
node tools/acceptance/s8_create_bot.mjs  # S8：新建 Bot → 左栏出现 → 刷新仍在 → 改权限
```

脚本自己会做这些事，**不碰你的真实 `~/.postel`**（06-pitfalls T18）：

1. 在系统临时目录建一个独立工作区（`/tmp/postel-s3-acceptance-XXXX`）；
2. 用真实 `git init` + 一次提交造一个 demo 仓库；
3. 用 `POSTEL_HOME=<临时目录>` 起一个真内核（`postel-studio serve --port 0`）；
4. 用 Chrome（headless）打开内核打印的地址，**点真按钮、读真 DOM**；
5. 跑验收 1–4、D1、验收 5 的落盘部分；
6. 退出时收掉内核，把截图、内核日志留在那个临时目录里并在结尾打印路径。

它断言的东西与 S3 验收标准的对应关系：

| 输出行 | 对应 |
|---|---|
| `CHECK 1 绑定后左栏出现仓库` / `显示名称与默认分支` | 验收 1 |
| `CHECK 2 非仓库显示可读错误` / `错误后列表不变` | 验收 2 |
| `CHECK 3 刷新后仍在` | 验收 3 |
| `CHECK 4 重复绑定仍一行` | 验收 4 |
| `CHECK 5 state.db 里是仓库根` / `没往用户仓库里写东西` | 验收 5（`state.db` 位置 + 仓库零改动） |
| `CHECK D1 …`（4 行） | D1：断连时「没连上」与「没有仓库」可区分 |
| 末尾那条 `ticket` 检查 | 05 §4.1（连 05 §7 的第 3 条：新增日志不回显敏感值） |

## 退出码

| 码 | 含义 |
|---|---|
| `0` | 全部通过；**或**环境不具备而跳过（第一行会打印 `SKIP 浏览器验收未运行：<原因>`） |
| `1` | 有断言失败（输出 `CHECK ✗ …`，并保留现场） |

**跳过不是失败**：没装 Chrome、没装 puppeteer-core、或没跑过 `uv sync` 都打印原因并以 0 退出。
这样它可以在任何机器上被"跑一下试试"，而不会在 CI 或别人的机器上制造假红。

## 它**不**覆盖什么（别拿它当地图用）

- 多浏览器 / 多标签 / 不同缩放；
- `localhost:` 打开（[06 U4](../../docs/codemap/06-pitfalls.md)）；
- 内核换端口后的重连路径（S3 没动它，S2 的 `test_gateway.py` 各有覆盖）；
- 视觉/对比度（那要看截图，脚本只读 DOM 状态）。

## S4 那份（`s4_branches.mjs`）

同一个骨架，验「点左栏仓库行 → 主区分支面板出现」：

1. 在临时工作区建**两个真仓库**：一个有 `main` + `feature` 且 `main` 带 upstream
   （真 `git init --bare` remote + `push -u`），一个是 `git init` 之后**不 commit** 的空仓库；
2. 真内核 + 真 Chrome，填路径绑定两个仓库；
3. **点仓库行**（鼠标）→ 断言分支列表出现、`main` 有「当前」徽章、8 位 sha、
   upstream 只在有 upstream 的分支上出现；
4. 切到空仓库 → `data-state=ready` + 空态文案（不是错误、不是空白）；
5. 期间真的 `git branch hotfix`，再切回来 → 列表**刷新**（出现 `hotfix`）；
6. 键盘：`Enter` 选空仓库、`Space` 切回来；
7. CDP 断网 → 面板回 `idle` + 「已断开：分支列表未知」+ 列表清空；恢复网络点「重连」→
   自动重取（选中仓库还在）；
8. **错误态**：删掉已绑定仓库的目录再点那一行 → `repo.branches` 回 `REPO_NOT_BOUND` →
   `data-state="error"` + 按**码**映射的「仓库未绑定或已不存在」（不是绑定表单的「绑定失败」）；
   再点另一个仓库能恢复（错误不是终态）。

截图与内核日志落在 `/tmp/postel-s4-acceptance-XXXX/`（结尾打印路径）。

| 输出行 | 对应 |
|---|---|
| `CHECK 1 …`（分支出现 / 顺序 / 标题） | S4 验收 1 |
| `CHECK 2 main 是当前（有「当前」徽章）` | S4 验收 2 |
| `CHECK 3 短 sha 是 8 位小写 hex` | S4 验收 3 |
| `CHECK 4 空仓库 data-state=ready` / `显示空态文案` | S4 验收 4 |
| `CHECK 5 切回后列表刷新（出现新分支 hotfix）` | S4 验收 5 |
| `CHECK D6 …`（初始 idle / role+tabindex / upstream / 选中态 / 键盘 / 断连清空 / 重连重取） | D6 的 DOM 契约 |
| `CHECK D6 删除仓库后点它 → data-state=error` / `按码映射文案` / `不是「绑定失败」` / `错误后可切到其它仓库恢复` | D6 的失败态（`REPO_NOT_BOUND` 的文案映射 + 错误不是终态） |

## S5 那份（`s5_diff.mjs`）

同一个骨架，验「点分支 → 看到 diff」（D11 的 10 条）：

1. 在临时工作区建**四个真仓库**：`demo-main`（main 在分支点后又提交了 `m.txt`，用来钉三点语义）、
   `demo-big`（feature 新增 5001 行 → patch > 缺省 `maxChars`，验截断）、`demo-xss`（feature
   新增文件名 `x<script>alert(1)<script>.txt`，验不可信文本）、`demo-detached`（游离 HEAD，
   验「不知道默认分支」时不发请求）；
2. 真内核 + 真 Chrome，填路径绑定四个仓库 → 点 `demo-main` 的仓库行 → 点 `feature` 分支行；
3. 断言 `#diff[data-state=ready]`、`#diff-stat` **逐字**等于 `2 个文件 · +3 −1`
   （`·` 是 U+00B7、`−` 是 U+2212，不是 ASCII 连字符）、两个输入框被填成 main/feature；
4. 着色：`.diff-add` / `.diff-del` / `.diff-hunk` 各 ≥1；`+++ b/` 那行的 class 是
   `diff-meta` **而不是** `diff-add`（D9 的分类顺序）；
5. 点**默认分支本身** → 回 `idle` + 「这是默认分支，选择其它分支查看差异」，且不发请求；
6. 手填 `main` / `feature` 点「对比」→ `ready` + stat 正确；
7. 键盘：聚焦分支行 + `Enter` → `ready`（与 click 同一条路径）；
8. 手填不存在的 ref → `error` + 文案「分支或提交不存在」（`ERROR_TEXT.BAD_REF`）；
9. XSS：`document.querySelector("#diff-patch script")` 为 `null`，且文件名作为**字面文本**
   出现在 `#diff-patch.textContent` 里；
10. 大 diff → `#diff-truncated` 可见、文案逐字匹配、`#diff-patch` 非空（渲染成行）；
11. 表单空值（trim 后任一为空）→ `#diff-error`「请填 base 和 head」且 `data-state` 保持原样；
12. 游离 HEAD 的仓库点分支 → `idle` + 「不知道默认分支（HEAD 未指向分支），请在上方填两个 ref」，
    且不发请求（stat/patch 不出现）；
13. **真的 SIGKILL 内核** → `#diff` 回 `idle` + 「已断开：差异未知」+ 清空 patch/stat。

截图与内核日志落在 `/tmp/postel-s5-acceptance-XXXX/`（结尾打印路径）。脚本还会顺带检查：
内核日志里没有未脱敏的 ticket、内核没有往三个用户仓库里写东西。

| 输出行 | 对应 |
|---|---|
| `CHECK 1 …`（ready / stat 逐字 / 输入框 / 标题 / 选中） | S5 验收 1 |
| `CHECK 2 …`（add/del/hunk ≥1、`+++ b/` 是 meta） | S5 验收 2（D9 分类顺序） |
| `CHECK 3 …`（默认分支 → idle + 文案 + 不发请求） | S5 验收 3 的默认分支分支 |
| `CHECK 4 手填两个 ref 对比` | S5 验收 3（手填） |
| `CHECK 5 …`（BAD_REF 可读文案、不是空白） | S5 验收 5 |
| `CHECK 6 …`（截断可见 + 文案逐字 + patch 非空 + stat 不受截断影响） | S5 验收 4 |
| `CHECK 7 …`（script 元素为 null + 字面文本在 textContent） | S5 验收 3 的 XSS 纪律（D10 第 18 行） |
| `CHECK 8 …`（聚焦 + Enter → ready） | S5 验收 7 |
| `CHECK 9 …`（中文文件名/内容可读） | S5 验收 3 的中文内容用例（D9） |
| `CHECK D9 空表单 …`（「请填 base 和 head」+ state 不变） | D9 交互表（表单空值） |
| `CHECK D9 游离 HEAD …`（idle +「不知道默认分支」+ 不发请求） | D9 交互表（defaultBranch=null） |
| `CHECK 10 …`（SIGKILL → idle + 「已断开：差异未知」+ 清空） | S5 验收 6 |
| 末尾 ticket / 仓库零改动检查 | 05 §4.1（S2 回归点）、S3 验收 5 的同一纪律 |

## S6 · 左栏 Bot 与它的 charter（`s6_bots.mjs`）

真 Chrome + 真内核 + 两个真仓库，覆盖 S6 的 D8 DOM 契约：

| 输出行 | 对应 |
|---|---|
| `S6 初始 #bots 是 idle …` / `初始 #charter …` / `初始 bot-list 为空` | 没选仓库不是「这个仓库没有 Bot」 |
| `1 恰好 1 行 Bot 且是 builder` / `权限徽标 L1` / `摘要「尚未填写职责」` | 验收 1/2（名单 + 权限 + 摘要） |
| `1 Bot 行键盘可达（role=button + tabindex=0）` | D8 键盘可达 |
| `3 记忆目录 = 「记忆目录：<状态根>/bots/<repoId>/builder」` | 验收 3 + D9（绝对路径，不伪装 `~`） |
| `3 charter 全文含「# builder」与「## 职责」` / `全文是一个 <pre>` | 验收 3（只读全文） |
| `4 切仓库 → #charter 回 idle、全文与记忆目录清空` | D8（切仓库清空，不留旧 charter） |
| `5 聚焦 Bot 行 + Enter → #charter ready` | D8（键盘与 click 同一条路径） |
| `6 charter 里的 <script> 不生成 script 元素` | 不可信文本：charter 只进 `textContent` |
| `7 断连前无 console 错误、无未捕获异常` | 页面无 JS 错误 |
| `8 断连 → …`（4 行） | D8（断连回 idle 并清空、`已断开：Bot 列表未知`） |

脚本还会检查：内核日志里没有未脱敏的 ticket（05 §4.1）、两个用户仓库零改动（记忆只在
状态根下）。截图与内核日志落在 `/tmp/postel-s6-acceptance-XXXX/`（结尾打印路径）。

## S7 · 分配 / 回收工作区（`s7_worktree.mjs`）

真 Chrome + 真内核 + 两个真仓库。除了读 DOM，它还用 Node 的 `fs` 与真 `git` 核对**磁盘与
git 的事实**（页面说"路径是 X"，脚本就去 `existsSync(X)` 并 `git worktree list`）：

| 输出行 | 对应 |
|---|---|
| `1 初始 #workspace 是 idle …` / `不显示路径、分配不可点` | D9（没选仓库之前不说"这个仓库还没有工作区"） |
| `2 选仓库后 ready + 空态文案` / `预填默认分支` / `Bot：builder` / `分配可点` | D9 + 验收 2 的前置 |
| `3 页面显示路径` / `3 页面显示分支` / `3 磁盘上真有这个目录` / `3 git worktree list 里有它` / `3 不在用户仓库工作目录里` | **验收 1 + 2**（页面与磁盘与 git 三处对得上） |
| `4 第二次点击仍是同一路径` / `4 git 里仍只有一条记录` | **验收 3**（复用，不重复创建） |
| `5 脏工作区回收 → error + 可读文案` / `5 目录与未提交的文件都还在` | D5/D6（不 `--force`，不丢用户数据） |
| `5 干净后回收 → 目录消失` / `5 git 里不再有它` / `5 分支保留` | **验收 4**（回收不删分支） |
| `6 不存在的 baseRef → 可读错误` / `6 没有留下半个目录` | **验收 5**（`BAD_BASE_REF`） |
| `7 回车也能分配` | D9（真 `<form>`：回车与点按钮同一条路径） |
| `8 断连 → idle + 「已断开：工作区未知」+ 清空` | D9 的断连纪律（不留旧路径装新鲜） |
| `9 全程无 console 错误` + 末尾的"两个仓库零改动" | T9 的补充 + S3 验收 5 的同一纪律 |

脚本还会打印状态根下 `worktrees/` 的真实内容（`状态根下的 worktrees：["<repoId>"]`），
截图与内核日志落在 `/tmp/postel-s7-acceptance-XXXX/`。

## S8 · 新建 Bot / 改权限（`s8_create_bot.mjs`）

真 Chrome + 真内核 + 一个真仓库。除了读 DOM，它还用 Node 的 `fs` 核对**磁盘事实**
（页面说"建好了"，脚本就去 `readdir` 记忆目录并 `stat` 权限位）：

| 输出行 | 对应 |
|---|---|
| `0 初始 #bots 是 idle …` / `「新建 Bot」不可见` / `表单是收起的` / `权限下拉不可见` | D8（没选仓库之前不装作能建） |
| `1 空仓库 → ready + 空列表 + 「这个仓库还没有 Bot。」` / `「新建 Bot」出现` / `工作区卡片指向那个动作` | 验收 1 的前置 + S8 D7（空列表是真实状态） |
| `2 表单出现` / `名字框拿到焦点` / `默认选中 L1` / `下拉恰好 L0/L1/L2/L2+` / `标签可读` | 验收 3 + 4 + D8 |
| `3 表单收起` / `左栏出现 builder` / `徽标 L2` / `摘要` / `#bot-empty 隐藏` / `磁盘上真有记忆目录` / `0700+0600` | **验收 1 + 5** |
| `4 非法名字 → 说出规则` / `表单还在、值还留着` / `仍然 1 行` | **验收 2**（且什么都没建） |
| `5 同名再建 → 「已经有叫这个名字的 Bot」` / `仍然 1 行` | `ALREADY_EXISTS` 的可见形态 |
| `6 Escape 收起表单` / `焦点回按钮` / `错误清掉` | D8（这条抓到过 T41） |
| `7 回车也能创建` / `第二个 Bot 用默认 L1` | 真 `<form>`：回车与点按钮同一条路径 |
| `8 刷新后回 idle` / `重新选中仓库后两个都在` / `徽标还是原样` | **验收 6**（持久化的真凭据） |
| `9 charter ready` / `权限下拉显示当前级别` / `改成 L1 → 左栏徽标跟着变` / `面板没被打回 loading` | **验收 7** + 「一处事实源」 |
| `10 全程无 console 错误` / `无未捕获异常` | T9 的补充 |

脚本还会打印状态根下 `bots/` 的真实内容，截图与内核日志落在
`/tmp/postel-s8-acceptance-XXXX/`。

## U00 · 对等清单覆盖率门禁（`u00_coverage.mjs`）—— **U09 的第一道门**

`docs/design/22-ui-parity-checklist.md` 是 D29 的验收门禁（260 行）。这个脚本是那份清单
自己的门禁：清单里每条 `U00-*` 元行的 Proof 都写着 `run:u00_coverage.mjs#…`，而在此之前
那个文件不存在——「清单覆盖了原型」只是文档里的一句话，不能变红。

**它不需要 Chrome、不需要内核、不需要 puppeteer-core**，只要 node ≥ 18。所以它可以比
`u09_all.mjs` 更早跑：清单/原型/页面三者对不上时，先在这里红，不用等浏览器。

```bash
node tools/acceptance/u00_coverage.mjs            # 八项检查，全过才 exit 0
node tools/acceptance/u00_coverage.mjs --selftest # 反向验证：种 8 个违规，逐个必须变红
```

| 输出行（`CHECK <name>`） | 守的是什么 | 规格 |
|---|---|---|
| `surface-coverage` | §2.1 的 24 个 surface 每个都被 ≥1 行引用（锚点或 `P:` 区间） | U00-S01 |
| `motion-coverage` | 原型里每条 `transition:`/`animation:`/`@keyframes` 与 JS 的 FLIP 都被 §2.3 覆盖，且覆盖条目引用的行 id 存在 | U00-S02 |
| `cite-range` | 每个 `P:<n>` 在 `1..2813` 内、首行非空、区间不倒序 | U00-S03 |
| `counts` | §1 汇总表（含 `**Total**`）与表格里实际的行数/状态数逐格相等 | U00-S04 |
| `row-shape` | 260 行的 id 形状 / surface 词表 / proof 前缀 / status 词表 / id 不重复 / `n/a` 要写理由 | U00-S05 |
| `slice-prefix` | 行 id 前缀 = 它所在 `## N. Uxx` 小节 | U00-S06 |
| `dormant-verdicts` | §3 每条死代码都有裁决，裁决里引用的行 id 存在，`implement` 必须点出实现它的行 | U00-S07 |
| `id-reachability` | 被服务页面 `getElementById` / CSS `#id` 与 `id=` 零漏；冻结原型只许漏文档登记的 2 处（`collapse`、`#side-toggle`） | U00-S09 |

退出码：`0` = 八项全过（或冻结原型缺失 → 依赖它的三项打印 `SKIP …` 并 exit 0，理由同本文件
§退出码）；`1` = 有检查红（逐条打印肇事行）；`2` = 用法错误 / 清单或页面文件缺失。

**`--selftest` 是门禁的一部分，不是演示**：它复制清单/原型/页面到临时目录，先断言基线
8/8 绿，再为每项检查种**恰好一个**违规，要求**只有那一项**变红。基线不绿、某个种子没被抓住、
或种子连带把别的检查弄红，都会 exit 1——一个没被反向验证过的检查只是装饰品
（[06 T23/T30](../../docs/codemap/06-pitfalls.md)）。

**它不覆盖什么**：清单里「What must be true」的文字是否**说得对**（那是 review 的事）；
`shot:` 行的像素对照（`u09_shots.mjs`）；`dom:` 行引用的脚本是否真的通过（`u09_all.mjs`）。
它只回答「清单自己没有漂」：覆盖、引用、计数、形状、前缀、裁决、id 可达。

## U01b · 壳的后半边：拖拽 / `+` 菜单 / 创建弹窗 / 右栏收起 / toast（`u01b_shell.mjs`）

真 Chrome + 真内核 + **真鼠标**（`mouse.down` → 分步 `move` → `up`，走的是浏览器的 HTML5
拖放事件流，不是 `dispatchEvent` 假造的）。数据由 `u01b_seed.py` 用生产 store 造
（3 个分组含一个空分组 / 1 个未分组 Bot / 1 个群聊 / 1 个仓库），另有一个真 `repo.bind` 帧。

| 输出行（`CHECK n Sxx …`） | 对应 |
|---|---|
| `S01/S02/S10` 跨分组拖拽 → 计数 → 刷新后仍在 | 规格 D3「拖拽真的落库」（`bot.update`），不是 DOM 假状态 |
| `S04` 首帧 `translate(dx,dy)` + `transition:none` → 次帧归零 + `.18s cubic-bezier(.2,.8,.2,1)` → 500ms 后内联样式清空 | FLIP 的**首帧/末帧**，逐值对原型 `P:2719–2741` |
| `S03` 拖到折叠分组上 → 自动展开；落进空分组 → 计数 1、`空分组` 提示消失 | 边界 B3 |
| `S05/S06/S08/S09/S11` `.dragging` / `.drop-hover` / `grabbing` / 跨类型拒绝 / 拖完不改选中 | 原型 `P:981–984`、`P:2796–2805` |
| `S12` `Alt+↑` 立即挪行 + 页面自己的 FLIP；没有帧的排序如实还原 + toast | 键盘替代路径（原型没有，规格 D3 说明为什么只还原） |
| `S13–S18` 菜单开关/五条文案与字形/几何/`popIn .16s`/搜索过滤/`导入智能体` 禁用 + `M5` | Q4 / Q12 的用户裁决 |
| `S19–S23` 两档视口下居中 ±1px、三档宽度、`fadeIn`/`popIn`、`popOut .14s` 退出、三条关闭路径、焦点陷阱与归还 | Q5 / Q6 的用户裁决 |
| `S24/S30` 群聊校验（2–10）、筛选、「显示已选」 | Q6 |
| `S25/S26/S27/S28/S29` 群聊/分组/仓库/Bot 四个创建面走真帧；`<img src=x onerror=…>` 是字面量 | 规格 D5 + doc 11 §12 |
| `S31–S35` 右栏收起 → 对话列**实测**变宽 344px、Code 页 About 消失、刷新保持、`?side=hidden`、死规则不在 | D21 / D29 的验收修正 |
| `S36` toast 底部居中（±1px）、`toastIn .2s`、2400ms 消失、多条各自计时 | 原型 `P:949/:994`（偏差见 06 T63） |
| 末尾 | 全程无 console 错误 / 无未捕获异常；SIGKILL 后三段回 `disconnected` 且无残留拖拽态 |

截图归档到 `docs/design/shots/u01b/`（10 张），现场（截图 + 内核日志）留在
`/tmp/postel-u01b-acceptance-XXXX/`。

**它不覆盖什么**：多浏览器/多标签、不同 DPR 的像素级对比（那是 U09 的截图 diff）、
「按真实排行顺序拖到任意位置并持久化」——D04 没有 per-row position 帧（规格 §8 登记）。

## U02 · 会话表面：流式 / 工具卡 / 审批卡 / 停止 / 历史 / 群聊 / 仓库 Bots / 右栏（`u02_chat.mjs`）

真 Chrome + **真的 `postel-studio serve`**（不注入任何 factory —— U02 把 D04 的 `RunFactory`
生产接线补上了，见 `docs/design/issues/U02-chat.md` §9）+ 一个**真的本地 HTTP/SSE provider**
（`u02_provider_stub.py`：内核用自己的 `openai_chat` 适配器连它，解析它写的 SSE 字节）。
数据由 `u02_seed.py` 用生产 store 造：2 个分组 / 4 个 Bot（各自身份色）/ 1 个群聊（2 成员）/
2 个仓库 / 三条真实会话（bot 病史、群聊两条不同 Bot、两个仓库各一条）。

| 输出行（`CHECK n U02-Sxx …`） | 对应 |
|---|---|
| `S01/S02/S23/S34/S35/S36/S37` | Bot 页是聊天优先列、居中状态胶囊（22×22 头像 + popIn .22s）、输入条胶囊几何、`+` 禁用 + 原因、发送钮按压值、`aria-live` |
| `S04/S05/S06/S12` | 消息/气泡/内联 `code` 的逐值样式；消息**没有**入场动画 |
| `S03/S19` | 每个日历日**一条**分隔条且排在当天第一条消息前；刷新后条数不变、无重复 `messageId` |
| `S14/S15/S39` | 回车发送（气泡 + 清空 + 运行中）、Shift+Enter 换行、空回车不发、长输入有界后内部滚动 |
| `S11/S07` | 流式落在**一条**助手消息；工具卡同一张卡原地累加（`fs.write` → `git.diff` 两行都完成） |
| `S09/S18` | 审批卡（标签 + 15px/600 标题 + meta + 两个动作）→ 点「允许」→ `run.approve` → 卡片原地结算；等待时状态文案 = 等待评审 |
| `S16/S17` | 一圆钮三态（发送 / 停止 / 禁用，只有一颗图标可见）；停止 → 内核终态 → 「已停止当前回合 · 工作流与排队消息保留」 |
| `S21` | provider 中途失败 → 状态「运行失败」+ 映射后的文案，没有栈、没有绝对路径 |
| `S22` | 3000 字消息在 620px 内换行、页面无横向溢出；200+ 行工具结果有「已截断」标记 |
| `S13` | 滚上去后新内容不拽底并出现「跳到最新」，点它回到底部；贴底时保持钉底 |
| `S38` | 草稿按会话保存（切走再切回还在） |
| `S24–S29` | 群聊：`.grp-headpill`（34×26 里两张 22×22）、多 Bot 各自名字颜色（成员来自 `group.list`）、`群聊 · n 个成员`、信息栏取代 Bot 右栏、placeholder、输入条「发给 <名字>」 |
| `S30–S33` | 仓库 Bots tab：`.repo-chat` + headpill（仓库名 · 路径 · 分支）、padding 0、默认 tab = Bots、切仓库换会话（消息不串） |
| 断连段 | 掐断 WS → 状态「已断开」、输入条与发送钮禁用；重连后 `thread.read {afterSeq}` 补齐断线期间那条，**不重复**、分隔条仍是一条 |
| 末尾 | 页面无 `onerror=` 注入痕迹；全程无 JS 运行时错误 |

截图归档到 `docs/design/shots/u02/`（14 张），现场（截图 + 内核/stub 日志）留在
`/tmp/postel-u02-acceptance-XXXX/`。

**它不覆盖什么**：多浏览器/多标签、不同 DPR 的像素对比（U09 的截图 diff）、刷新后工具卡的重建
（`thread.messages` 不返回运行事件，规格 §8 第 1 条把 `thread.events` 记在 D04b）、真实的第三方
模型（stub 是本地真 HTTP，不是真实模型服务）。

## U04 · 仓库视图：chrome / Code / PRs / Issues / Actions / Projects / Security / Insights（`u04_repo.mjs`）

真 Chrome + **真的 `postel-studio serve`**，数据由 `u04_seed.py` 用生产 store 造：
六个**真 git 仓库**（正常 / 空仓库 / 无 README / 1100 文件 / 带二进制 / 第二个仓库）、
四个 Bot、四条真实候选（三种评审状态）、两行审计（一条含 `/home/seed/.ssh/id_rsa`、
一条含 `ghp_…`，用来证明渲染层脱敏）。

| 输出行（`CHECK n U04-Sxx …`） | 对应 |
|---|---|
| `S01–S05` | 选中仓库 → repo 视图；`.gtop` 24×24 瓦片 / 15px 面包屑 / 无下边框 / 搜索右对齐；8 个 tab 44px/13px/`0 10px`/gap 6；计数胶囊只在真源存在时出现（Issues 没有） |
| `S08` | ←/→ 在 tablist 里焦点与选中一起动、Home 回第一个、`?page=insights` 深链 |
| `S15/S17/S18/S22` | Code：ref = 真实分支、统计行 = 真 commit（7 位 sha + 相对时间）、目录先于文件、unicode 与 120 字符名省略且不撑破行、README 的 h1/pre/blockquote/li/strong 全渲染、`h1 = 32px` |
| `S09/S10/S11` | 两列 → 收起变单列；请求在途显示骨架；断连时重试仍如实说断开 |
| `S20/S21` | About：描述 / Contributors 来自真帧，语言块如实写「repo.stats 未提供」；`upstream 未配置` 不猜 fork |
| `S26–S33` | PR 页：两列（240px + 1fr）、`local · not pushed`、New 禁用 + 原因、三状态计数 = 真候选、行显示分支/Bot/→ main/`+48 −12`、状态页签真的筛、`background .12s linear` |
| `S23/S25` | Issues：没有 `remote.issue.list` 帧 → 明说读不到（不写「没有 issue」）、能力行 = `repo.get.capabilities` |
| `S34/S36` | Actions：**零**样例行（Q15）、计数 0、说明按仓库列举的帧不存在 |
| `S37` | Projects：参照空态 + 「不伪造项目数据」 |
| `S38–S40` | Security：两列（1fr + 300px）、四项质量行一律「—」、审计行 `<路径>` / `<凭据>` 脱敏、DENY 计数进 tab |
| `S41–S46` | Insights：11 子页顺序固定、52 根柱（真提交分桶，空周 2px）、Pulse commit/作者数真实且 PR/issue 为「—」、Community 由真树判定、缺帧子页如实说明 |
| `S47` | 列表行 `background .12s linear` |
| B1–B4 | 空仓库 / 无 README / >1000 项截断行 / 二进制文件——四种边界都不报错、不假装 |
| B6/B7 | 远程绑定无账号 → 注册过的错误码（不假装成功）；杀内核 → 横幅出现、内容保留、tab 仍可点 |
| B8 / B9 | **反向**：本地 PR 页没有远程 PR 痕迹、写按钮无一可点；快速切页不会把 Code 的内容画到 Insights 上 |
| 末尾 | 七个数据页 34 个 `data-source`；全程无 JS 脚本错误（断连探针造成的网络错误除外） |

截图归档到 `docs/design/shots/u04/`（11 张），现场（截图 + 内核日志）留在
`/tmp/postel-u04-acceptance-XXXX/`。

**它不覆盖什么**：多浏览器 / 多标签、不同 DPR 的像素对比（U09 的截图 diff）、真实 GitHub 仓库
（`repo.bind remoteKind=github` 需要账号；B6 只证明「没账号时如实报错」）、提交详情页（U05）。

## U09 · D29 对等门禁（`u09_gate.mjs` + `u09_all.mjs` + `u09_shots.mjs` + `u09_motion.mjs` + `u09_keyboard.mjs`）

清单 [`22-ui-parity-checklist.md`](../../docs/design/22-ui-parity-checklist.md) §14 的 12 行
（U09-S01…S12）由**一条命令**证明：

```bash
bash scripts/check.sh parity         # 全量：28 个验收脚本 + artefact 反推 + 截图 parity + motion + 键盘
bash scripts/check.sh parity-assert  # CI 那道：29 个脚本 + motion + 键盘 + 静态门禁（不跑像素）
node tools/acceptance/u09_gate.mjs --static   # 无浏览器：S03/S04/S09/S10/S12（CI 可跑）
node tools/acceptance/u09_gate.mjs --selftest # 种 3 个缺陷，逐个必须变红
```

`parity-assert` 在 CI 的 `ui-assertions` job 里跑（装 Chrome + puppeteer-core）；像素那半留在
本地 opt-in：字体/DPR 不同会让 diff 变得不可复现。浏览器验收不进 CI 就会腐烂——U09 接手时
main 上 32 条脚本已有 11 条红，这个 job 就是防止它再发生。

**两条 U09b 口径**（[`U09b-gate-reliability.md`](../../docs/design/issues/U09b-gate-reliability.md)）：

1. **`q03_ui` 在扫描里带 `--no-budgets`**。50 ms 长任务预算是墙钟测量，机器一忙就红；扫描是
   **正确性**门，所以超预算只打 `CHECK ⚠ Q03 … MISSED` 与 `BUDGETS ⚠ n 项超预算`，不判红。
   单独 `node tools/acceptance/q03_ui.mjs` 仍然是超预算 exit 1；权威性能守门是
   `tests/test_perf_budgets.py`（同测试基线，不看墙钟），在 `check.sh all` 里。
2. **跑门禁不改写工作区**。截图归档与证据 JSON 默认写到 `mktemp` 目录（脚本会打印路径）；
   要刷新仓库里已提交的证据，加 `--evidence`（`bash scripts/check.sh parity --evidence`），
   它会打印 `WROTE …` 行说明写了什么。所以 `git status` 在一次门禁运行之后仍然是干净的。

它**不进** `check.sh fast` / `all`：全量门禁要 Chrome，跑一次是分钟级。**跳过不是失败**：
缺 node / Chrome / puppeteer-core / `uv sync` 时，脚本打印 `SKIP 浏览器门禁未运行：<原因>`
并以 0 退出；静态部分仍然照跑。

| 命令 | 证明什么 | 退出码 |
|---|---|---|
| `u09_gate.mjs --static` | 每行状态能从 artefact 反推（`dom:`/`run:`/`css:` 的脚本与 label、`test:` 的测试节点、`shot:` 的图片）；占位话术与原型 mock 字符串的扫描；§1 计数与两个允许 gap | 0 全绿 / 1 有红 |
| `u09_gate.mjs` | 上面的全部 + `u09_all.mjs`（全部切片脚本，含 U12）+ 截图 parity + reduced motion + 键盘路径 | 同上 |
| `u09_all.mjs` | 每个切片的验收脚本逐个跑；一个红不提前退出，最后一次列出全部失败；`--record` 落 run-record，`--summary` 落机读汇总（`/tmp` 或 `docs/design/shots/u09/all-scripts.json`），`--evidence` 把截图写回仓库 | 0 / 1 |
| `u09_shots.mjs` | 每个 `shot:` 表面在 1440×900 与 1280×800（rail 另加 light）上，冻结原型 vs 真页面的逐像素差 ≤ **0.5%**；`--evidence` 时更新 `docs/design/shots/u09/parity.json` 与 `docs/design/shots/parity/<viewport>/<theme>/<surface>.png` | 0 / 1 |
| `u09_motion.mjs` | 17 条动效行在 `prefers-reduced-motion: reduce` 下**真的触发一次**：过渡/动画 ≤0.01ms 且状态仍改变 | 0 / 1 |
| `u09_keyboard.mjs` | 纯键盘走左栏、`+` 菜单、弹窗（焦点夹住）、设置、8 个 repo tab；记录焦点路径与环 | 0 / 1 |

**方法与阈值**（详见 [`docs/design/issues/U09-parity-gate.md`](../../docs/design/issues/U09-parity-gate.md) §3）：
同一次 Chrome 启动、同视口、DPR=2、同字体；文字/图标/头像/输入框与"数据区域"按**命名偏差**
蒙掉（每条都带裁定引用），其余像素逐点比较（`|ΔR|+|ΔG|+|ΔB| > 24`，3×3 邻域，±2 CSS px 对齐），
阈值 0.5%。**阈值不因某张图过不去而上调**——要么修版式，要么在规格里新增一条命名偏差。

`u09_gate.mjs` 的 `--selftest` 与 `tests/test_u09_parity_gate.py` 一起证明它能红：行翻 done
但 artefact 不可解析、截图被删、mock 字符串/占位话术进入被服务字节，各自打红对应检查。
