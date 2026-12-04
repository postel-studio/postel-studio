# 06 · Era 4 · open issues, sessions, scheduler, cache, backup (R06, D05)

> 上游：[06-pitfalls 索引](../06-pitfalls.md) · 相关：[README.md](../README.md)

---

## 已知未决问题

**S4.5 起的规则**：每项必须有「到期切片」——到那一刀开工前，要么修掉，要么明确豁免并写清后果。
没有到期的未决项等于「永远不会解决」，不允许存在。依赖某个 U 项的切片**不得先开工**（[09 §1.4](../../design/09-slice-dod.md)）。

**flaky 政策**：连续 3 次尝试仍无法复现的失败 → 标记 quarantine（不进主套件）+ 写下环境与种子，
并在本项到期前修掉；**禁止静默重试**把不稳定的测试「修绿」。

> **A03 历史标注（2026-11-30）**：下表是逐刀的登记台账，**按原样保留**。其中提到
> ACP 握手、`opencode`、`acp_client`、`AcpProtocolError` 的条目（U18/U19/U20/U21/U22 等）
> 描述的是 A01 之前的路径：那些代码已随 `agent/` 一起删除，条目的**教训**仍成立，但
> 「当前代码长什么样」请看 [02-layers](../02-layers.md) 与 [03-modules/runner](../03-modules/runner.md)。
> 逐条改历史记录会把台账变成第二份现状说明，那正是 T64 要防的事。

| # | 问题 | 状态 | 到期（必须裁决的切片） | 不解决会怎样 |
|---|---|---|---|---|
| U1 | **同族三个 flake，全在 `tests/test_server_boot.py`（锁/启停路径）**：<br>① `test_overwrites_stale_lock_when_pid_is_dead`（`FileNotFoundError: server.json`），S2 期间 1 次、之后连跑 12 轮未复现；<br>② `test_garbage_lock_is_treated_as_stale`（`assert _stop(proc) == 0` 得 1），**PR #24 / #25 两次独立全量复跑中均失败**，单独 3/3 通过；<br>③ `test_sigint_deletes_server_json_and_leaves_no_process`，PR #24 实现期全量跑偶发 2 次，单独 4/4、后续两轮全量通过。<br>**环境（②③④ 的实测）**：干净 detached worktree、`uv sync --frozen`、Python 3.12.15、Node.js 22.22.2 / Google Chrome 157（浏览器脚本无关，仅记录完整环境）；覆盖 PR head `54074bb`（#24）与 `c5121a4`（#25）。<br>**复现率**：② 全量 2/2 失败、单独 0/3；③ 全量 2/6 失败、单独 0/4；① 全量 0/12。 | **未定位根因**。怀疑与 SIGKILL 掉的子进程/端口残留、全量负载下的进程回收竞态有关，无证据。**不进 quarantine**（未达到「连续 3 次单独复现失败」的政策门槛——相反，单独 3～4 次全过；失败只在全量负载下出现）；先登记环境与复现率，S15 前定位 | **S20（M3 验收）前**（S15 裁决顺延：S15 的真重启测试用确定性假 ACP + 真内核，不依赖这三条路径；单独复跑均过、只在全量负载偶发，本刀无法在预算内定位） | S15 主体就是重启/锁路径，flaky 会让它分不清「改坏了」还是「本来就不稳」。② 在 PR #24/#25 的独立复跑中让 `check.sh test` 红，而 CI 同一 head 绿——若不在 S15 前定位，后续无法用门禁区分回归与环境噪声 |
| U2 | ticket 每次渲染 `/` 都签发、60s 才清一次、**无内存上限** | 正常使用无碍，但没有上限就是没有上限。已裁决不修 | **M3 上线前** | 长期运行内存单调增长；配合 U3 放大 |
| U3 | 一次重连会打两次 HTTP（`/api/where` + `/`）→ 留下 1 个未用 ticket | 不影响正确性，票据生成量比预期高一倍 | **M3 上线前**（或明确豁免） | 票据生成量翻倍，与 U2 同一条内存方向 |
| U4 | 页面从 `localhost:` 而非 `127.0.0.1:` 打开时未测试 | 端口比较仍成立，但该 variant 未验证 | **M1 验收（S14）前** | M1 验收若从 `localhost:` 打开，结论建立在未验证的变体上 |
| U5 | 层依赖检查未进门禁（见 [02-layers §4](../02-layers.md#4-可执行检查)） | ✅ **已修（S4.5）**：`scripts/gate-layers.py` 进门禁（`check.sh layers` + CI），且**新模块不登记层就失败**，不再靠 review。文档里那段片段已退役 | ✅ **已修（S4.5）** | 规则靠 review，新模块可静默向上 import——已被 `scripts/gate-layers.py` 收走 |
| U6 | 版本号有 `pyproject.toml` 与 `__init__.py` 两个副本 | S20 自动化 | **S20（发版）前** | 两个版本号副本，发版时必然出现「包上是 A、运行时是 B」 |
| U7 | `encode_event()` 从未被调用（S2 登记） | ✅ **已收口（S10 起，S12 复核确认）**：`api/gateway.py:274-278` 的每连接事件泵真实调用 `frames.encode_event()`；`task.updated` / `candidate.proposed` 两个 topic 都有真实订阅者，S12 收件箱沿用同一泵，未新增 topic。原「到期 S12」的复核已完成 | ✅ **已收口（S12 复核）** | — |
| U8 | codemap 门禁只判「动没动地图」，不判「动得对不对」 | **部分结掉（S4.5）**：机械可判的部分（相对链接 / 锚点 / `#L` 行号 / 模块行数表 / 页面 id 一致性）已由 `scripts/gate-docs.py` 进门禁；**文字内容质量仍靠 review**，这一半如实承认没办法 | ✅ **部分结掉（S4.5）** | 机械可判的部分已进门禁；**文字内容质量仍靠 review**，如实承认 |
| U9 | **仓库加了 origin 之后 `repo_id` 会变**（S3 的已知让步）：界面/后续切片挂在 id 上会"丢失"这个仓库 | ✅ **已修（S3.5）。**怎么修的：`repo_id` 改成 `sha256(绑定时的绝对路径)`、**只在 INSERT 时算一次**，`upsert` 按 path 命中时不再写它（D1）；origin 的哈希降级成新列 `origin_hash`，只识别"同一远端"、不参与主键（D2）；schema v1→v2 只加列、**不重写任何历史 id**（D3）。详见 [08 §6](../../design/08-repo-id-stability.md) 与本文 §T32。 | ✅ **已修（S3.5）** | — |
| U10 | `state.db` 的连接**没地方关**（`create_app()` 构造 `RepoStore`，进程退出时由 OS 回收） | 不丢数据（WAL 已 fsync），但"有开必有关"的纪律是破的。将来 `server.serve()` 的 `finally` 应该关它 | **S15：在 `server.serve()` 的 `finally` 里关闭 store（收口）** | 生命周期是 S15 的主题；「有开必有关」的纪律破着，进程内测试还可能锁库 |
| U11 | **普通目录放在别人工作区里会被校到那个仓库**（`proj/plain/deep` 与 `proj/src` 路径上不可区分） | 按 D2 的字面语义处理的**近似**。真要解决需要"区分子目录与普通目录"的判据（例如要求子目录里有被跟踪的文件），代价大且会引入误判，本刀不做 | **明确豁免（不修）** | 用户粘普通子目录会被校到父仓库——已作为 D2 的近似记录在案 |
| U12 | `tmp_path` 属于测试夹具，`repo.bind` 允许绑系统临时目录下的仓库 | 行为正确（用户没理由这么做），但测试里必须注意 T28 | **无需修（行为正确）** | 测试夹具踩坑风险，已写进 T28 提醒 |
| U13 | **worktree 的 origin / 默认分支会答"链接工作区自己的事"**：`origin_url` 得 `None`（S3.5 起 `repo_id` **永远**是路径哈希，与 origin 无关，所以 id 本身不再有这个问题；`origin_hash` 则是 `None`）、`default_branch` 答该 worktree 的分支名而不是主仓库的 | S3 未修（S7 才引入 worktree）。三条事实与推荐做法见 [03/gitops §worktree](../03-modules/gitops.md)。测试只断言"能绑、id 12 位"，**不断言 `main`** | ✅ **已裁决（S7）：明确豁免** | **实测（git 2.53）**：`git -C <linked worktree> config --get remote.origin.url` **答得出** origin（共享配置），所以第一条不复现；第二条成立（HEAD 答工作区自己的分支，这是对的）。S7 的工作区卡片只显示**它自己的**分支，不显示 origin / 默认分支，所以本刀不依赖它。**到期已兑付（S19）**：`doctor` 的「仓库」项会报「N 个是链接工作区」，不解决的后果：把 worktree 当独立仓库绑定时，左栏的"默认分支"显示的是那条工作区分支名。 |
| U14 | **移动仓库后重绑会产生第二行，旧行指向已不存在的路径**（S3.5 D1 的**副作用**，不是实现 bug）：绑定 `/repo-a` → `mv /repo-a /repo-b` → 绑 `/repo-b`，`repo.list` 出两行，旧行 `path` 已不存在。根因：`repo_id` 从「origin 哈希」改成「路径哈希」后，`upsert` 的规则 2（"没有 path 行、但 `repo_id` 已存在 → UPDATE 那行的 path"）几乎不可达——`repo_id = hash(path)` 意味着"id 存在但 path 不存在"只可能是 v1 遗留的 URL 哈希行。S3 时代 id 来自 origin，移动后 origin 不变，规则 2 把 path 更新掉，仍是一行 | **未修（下一刀的事，本刀只记录）**。影响：左栏出现一条打不开的坏记录；S4 起对它查分支报 `REPO_NOT_BOUND`（「仓库路径已不存在」，D5 的裁决）。**建议修法**：现在有 `origin_hash` 了，可在"路径与 id 都没命中"时用 `origin_hash` 找一行 `path` 已不存在的记录，`UPDATE` 它的 `path`（**保留 `repo_id`**——id 是身份，不因路径变而变，符合 D1 的精神）。**注意**：这会把 `origin_hash` 从"只用于去重提示"升格成匹配键，与 D2「不参与主键/外键」有张力；且 `origin_hash` 为 `NULL` 的老行匹配不到、两行同 `origin_hash` 时选哪行也要定。要不要做、做成什么样，由 S4 前的裁决定。见 [08 §7](../../design/08-repo-id-stability.md) | ✅ **已裁决（S7）：明确豁免，到期 S19** | 修它要把 `origin_hash` 从"只用于识别"升格成**匹配键**，还要定两条尚不存在的规则（`NULL` 老行怎么办、两行同 hash 选哪行）——那是数据模型层的一刀，且 04 §6 禁止一个 PR 混两条用户路径。**后果照旧**：移动仓库后左栏留一条打不开的记录、`~/.postel/worktrees/<旧 id>/` 变成孤儿目录（06 §5：永不自动删除；**S19 起 `doctor` 的「仓库」项会报「N 个孤儿工作区目录」**）。S7 本身不依赖身份跨移动存活：工作区按用户**实际点到的**那一行（repo_id）建。 |
| U15 | **非 UTF-8 refname 会让 `repo.branches` 与 `repo.bind` 抛未捕获的 `UnicodeDecodeError`**（S3 就有的脆性，S4 未修）。触发：`git branch $'bad-\xff'` 之后——① 查分支：`for-each-ref` 的输出含非法 UTF-8 字节 → `run_git(text=True)` 严格解码抛 `UnicodeDecodeError`；它不在 `GIT_ERRORS`（只有 `GitUnavailableError` / `GitTimeoutError`）里，网关 `except Exception` 回 `INTERNAL`（**内核不崩、连接还能继续用 `system.health`**）；② 把 HEAD 切到该分支再 `repo.bind`：`default_branch()` 的 `symbolic-ref` 同样解码失败 → `bind` 回 `INTERNAL`（用户只看到「内部错误」）。根因：`subprocess.run(text=True)` 的严格 UTF-8 解码 + 异常清单不含解码错。影响：这类仓库看不到分支、绑不上，但不丢数据、不崩内核。**为什么现在不顺手修**：`errors="surrogateescape"` 会让载荷里带 lone surrogate，WS 发帧时编码会炸；`errors="replace"` 会让分支名显示成 `�`，且 S5 的 `repo.diff(base=…)` 把 mangled 名字回传给 git 会变成 `BAD_REF`（甚至指向别的 ref）。**建议**：先裁决「ref 名怎么过边界」（例如只接受 UTF-8 合法 ref 名并回稳定码，或 L0 隔离成永不回传的表示），在 S5（引入 ref 参数）之前定。本刀只记录 + 在 `run_git` docstring 指路。**→ ✅ 结案（S5）**：按 D3.2 的裁决修 —— `run_git` 增加 `decode_errors`（缺省 `strict`），严格模式解码失败抛新异常 `GitOutputUndecodableError`（加进 `GIT_ERRORS`）；`api/repository.py` 把 `repo.branches` / `repo.bind` / `repo.diff` 三条路径一律翻成 `NOT_SUPPORTED` +「仓库含非 UTF-8 的名称，第一版不支持」，不再回 `INTERNAL`。实测触发：`git branch $'bad-\xff'` 之后 `for-each-ref` 原始输出是 `b'bad-\xff\nmain\n'`（严格解码在 position 4 抛 `UnicodeDecodeError`）；JSON 的 lone surrogate 经 `surrogateescape` 会变成真字节、`rev-parse --verify` 真的能解析成功——所以入站也挡（D3.1）。回归：`tests/test_diff.py` D10 第 19/20 行 + 反向注入 D12 #3。 | ✅ **已修（S5）** | — | ref 名回传 git 会变 `BAD_REF`，甚至指向别的 ref——比报错更糟 |
| U16 | **`repo.diff` 把完整 patch 读进内存再截断**：`diff_patch` 先拿全量 stdout（`run_git` 只有 5s 超时，没有字节上限），边界层才 `[:maxChars]`。一个 200MB 的 diff 会先整个进内存再切 100k | S5 未修（`maxChars` 只限制**回给客户端**的大小，不是内核内存）。默认上限 100k 让客户端侧受控，但内核侧仍全量读 | **✅ 已收口（S20）**：`diff_patch` 只读 8 MiB（`DIFF_MAX_BYTES`），超限杀 git 返回已读部分；客户端仍看到截断的 patch + `truncated` | 超大 diff 可能内存尖峰、拖慢整个网关（git 调用在 WS 处理链路上）。**【S18 时点历史记录】**当时本刀是纯展示层，改 `gitops` 的读取方式要动子进程读取与背压，与「空态/错误态」不是同一条用户路径（04 §6）；5s 超时已封住时间上界，故只记录不修。**→ ✅ S20 已裁决并落地：硬字节上限**（`repo.py:398` `DIFF_MAX_BYTES` = 8 MiB，`:518` `diff_patch` 走 `_run_git_capped`，超限杀 git、返回已读部分且客户端侧照常截断）——上述「几百 MB 整份进内存」的后果自此失效，反向注入 S20 #1 守住。已写进 [05-security §3.3](../../design/05-security.md) |
| U17 | **`bot.list` 惰性播种 + `charter_rev` 未维护**（S6 的两处临时形态）。① 惰性播种：`bot.list` 是读方法，却会在该 repo **一个 Bot 都没有**时落一行（S6 D2 的权宜：M1 没有创建入口，而 S6 之前绑定的老仓库只有惰性播种才能自动补上）；② `bots.charter_rev` 列 v3 就建了，但**只在创建时写一次**（D5：charter 正文的事实源是 `charter.md`，载荷里的 `charterRev` 现场按内容算；改 charter 的写路径是 S22 的 `charter.set`）。 | **① ✅ 已结案（S8 D7）**：`_seed` 与 `PRESET_BOT_NAME` 删除，`bot.list` 变成纯读，空仓库回 `[]`（`test_bot_list_returns_created_bots_and_repeats_identically` / `test_list_on_a_repo_with_no_bots_writes_nothing`）。**② ✅ 已结案（#38，schema v7）**：迁移 `_drop_bots_charter_rev` 用**可重入的表重建**删掉这一列（先查 `PRAGMA table_info`；为兼容旧 SQLite 不用 `DROP COLUMN`，事务外关外键以免 CASCADE 删任务）。为什么选删列而不是实现 S22 的 `charter.set`：D5 已经规定 charter 正文的事实源是文件、载荷 `charterRev` 现场算，这一列只写一次、**从无读路径**——实现写路径等于在没有编辑 UI 时先开一个写接口（违背 S9 D13 / U18 的「接口先于用户路径」），维护的仍是第二事实源；删列更小更安全。 | ① 已到期并完成；② ✅ 已结案（#38 / schema v7） | ① 无——代价已消失。② 已消失：列不存在，没有「读到过期值」这条路径；`charterRev` 仍按内容现场算，`test_v6_database_upgrades_to_v7_and_drops_the_dead_charter_rev_column` 断言迁移后载荷 rev == `charter_rev(content)`、v6 的 task 行未被 CASCADE 删掉；反向注入 `#38 #1` 锁住表重建的数据安全。 |
| U18 | **`bot.agentKind` 仍不可写**：S8 的 `_refuse_agent_kind` 拒绝一切非 null 值，理由是「S9 之前没有任何通道被验证过」。S9 验证了 `acp-stdio`，但**没有**开这个字段——因为它没有「选通道」的 UI，接受页面产生不了的值等于接口先于用户路径（S9 D13）。 | ✅ **已收口（S10 D3）**：派活的通道选择裁决为**缺省第一条已登记通道**（`orchestrator._channel_for`：`bot.agentKind` 优先、缺省 `acp-stdio`；库里存了未登记的 kind 按坏数据报 `INVALID_PARAMS`，不静默回退）。`bot.create` 对非 null `agentKind` **仍拒绝**——页面依然产生不了这个值，但派活不再依赖它 | ✅ **已收口（S10）** | — |
| U19 | **握手在事件循环里同步执行**：`api/gateway.py:338`（S20 前是 `:312`）在 async WS handler 里调 `dispatch()`；`agent.capabilities` 最坏把**所有** WS/HTTP 请求（含 `system.health`）冻结 30s + 两次 5s reap grace。S9 之前 `worktree add` 已有同样形状，但 S9 让它变成一次普通按钮点击就能触发。 | **部分收口（S10）**：派活这条**分钟级**路径已移出事件循环——`task.dispatch` 只做毫秒级校验与建行，慢活全部在 worker 线程（`orchestrator._run`），ACP 会话在 `acp_client.Session` 里阻塞等（worker 不在事件循环里，实测一轮 8.7s 不影响其它请求）。**【S10 时点历史记录】当时 `dispatch()` 本身仍是同步调用**：`agent.capabilities` / `worktree.acquire` 的 30s 最坏情况还在事件循环里，属既有架构，S10 不顺手改（预算纪律）——升级为独立项 U20。**→ ✅ 已彻底收口（S20）**：`api/gateway.py:338` 改为 `await asyncio.to_thread(dispatch, …)`，慢 handler 不再冻住事件循环（U20 行），下述「残余」与第四列的「卡几十秒」描述自此失效，仅作历史保留 | **✅ 已收口（S10 派活 + S20 `asyncio.to_thread` 收残余，见 U20）** | （历史）S10 后派活不再冻结页面；握手/建工作区的长操作在 S20 落地前仍会卡别的请求几十秒，S20 起不再冻结 |
| U20 | **`dispatch()` 仍在事件循环里同步执行**（U19 的残余）：`agent.capabilities` 最坏 30s + 两次 5s reap grace、`worktree.acquire` 最坏几秒，期间所有 WS/HTTP 请求冻结。S10 把分钟级的派活移出了事件循环（worker 线程），但这条既有形状没动——本刀只加不重构。 | **未修（S10 只收口了派活路径）** | **✅ 已收口（S20）**：`handler` 用 `asyncio.to_thread(dispatch, …)`，慢 handler 不再冻住事件循环（`test_slow_handler_does_not_freeze_the_event_loop`，修前红）（S16 D7 裁决：S16 是 P2 最高安全项，`src/` 预算集中在权限规则/执行前阻断/审计；U20 是性能问题且要改 async 网关 + `asyncio.to_thread`，与权限门形状不同） | 点「检测 Agent」期间页面其它按钮（health、切仓库）最长卡 40 秒 |
| U22 | **opencode 版本不识别顶层 `permissions`（v1 用 `permission`/`bash`）**：规则不生效 = 越权可能落空 | **已实现（S16 D6 + review must-fix 2）**：`Session.__init__` 在 `initialize` 之后、`session/new` **之前**用 `supports_top_level_permissions(agentInfo.version)` 探测（major≥2 才认，缺失/异常一律不认）；v1 抛 `AcpPermissionsUnsupportedError`（`AcpProtocolError` 子类，orchestrator 仍翻 `failed` + `INTERNAL`，不新增错误码），`gate` 接住写 `FALLBACK` 审计（`resource=agent-permissions-unsupported`），UI 的 `loadAudit` 见 FALLBACK 就把该 Bot 徽标标「（不可用）」。假 ACP `v1` 模式断言 `session/new` 从未发出；反向注入 S16 #5/#6 守住探测与徽标 | ✅ **已收口（fail-closed，不静默放行）** | — |
| U21 | **真实 opencode 集成用例依赖外部免费额度**：`tests/test_dispatch.py::test_real_integration_creates_file_and_dirty_worktree` 用真 `opencode acp`（默认 `opencode/big-pickle`）。额度耗尽时 prompt **既不回终态帧也不报错**（日志 `AI_APICallError: Free usage limit reached`），任务永远停在 `running` → 180s 超时；另一形态是终态 `failed/INTERNAL`（维护者独立复跑 0/3）。默认免费模型账号级限额，换免费模型无效。 | **✅ 已收口（S13 收尾）**：测试注入 `session_factory`，用 `XDG_DATA_HOME` 指回本机真实 opencode 凭据库、`OPENCODE_CONFIG_CONTENT` 指定付费模型 `deepseek/deepseek-flash`（凭据只由 opencode 自己读，测试不碰 key），真跑真绿——3/3 独立复跑全 `passed`（2~3s）。无 opencode / 无 deepseek 凭据才 skip；两种失败形态（超时、`failed/INTERNAL`）都只在拿到明确限流日志证据时才跳过，泛化 `INTERNAL` 照常 fail。产品代码零改动（无 prompt 超时，S10 D8 不变） | ✅ **已收口（S13 收尾）**；若日后 deepseek 凭据失效，测试会明确 skip 而非假绿 | — |


| U23 | **SIGKILL 落在 migration 的 `executescript` 与 `user_version` 写入之间 → 下一任连接撞 `table candidates already exists`**：PR #32 CI 的 `test_real_kernel_restart_interrupts_half_done_task` 确定性失败（本地全量偶发）。`executescript` 隐式 commit，`with conn` 保不住这一步原子性；表/列已建但版本还停在旧值。 | **已修（S17）**：`storage/db.py::migrate` 捕获「table already exists / duplicate column name / duplicate index」三类「对象已在」错误，若 `user_version >= version`（说明这一步其实做完了）就推进版本继续，其它错误照常抛；`tests/test_recovery.py::test_migration_is_idempotent_when_version_lags` 确定性复现（建库 → 版本退回 0 → 重开必须幂等成功），反向注入 S17 #4 守住 | ✅ **已收口（幂等迁移）** | — |
| U24 | **legacy 迁移步「部分应用」仍会被 `migrate()` 的幂等兜底误判成「这一步做完了」**（U23 修法的剩余缺口；C01 在多任内核重启里实测到）：v1~v6 是 `executescript` 字符串步骤（T50：不原子）。SIGKILL 落在同一步的多个 DDL 之间时，库里是「前几张表已提交、后几张没有、`user_version` 还是旧值」；下次重跑第一步就撞 `already exists`，兜底按「对象已在 = 整步完成」推进版本 → 缺表被标成迁移完成，直到 v10 数子表行数才炸 `no such table: worktree_leases`。C01 把就绪标记挪到迁移之后，去掉了**经由就绪标记**进入这条窗口的路径；但任意 `kill -9` / OOM 落在迁移中仍可触发（见 T58）。 | **未修（C01 只记录；`storage/db.py` 不在 C01 写面）**。建议修法：给每一步 legacy 迁移补「对象集合后置条件」（表/列/索引清单，形状同 `_v8_postcondition_met`），兜底只在后置条件全满足时推进版本；或把字符串步骤改成「逐条 execute + 显式事务」（SQLite 的 DDL 在显式事务里可回滚）。 | **下一个内核可靠性切片 / 数据层切片**（到期前不得假设「升级中途崩溃能自愈」） | 真用户升级途中崩溃（kill -9 / 断电 / OOM）留下半套 schema，内核此后**每次启动都失败**，且报错离现场很远；目前只能人工删 `state.db`（丢绑定关系）。C01 的回归只覆盖「就绪标记不早于迁移」，不覆盖「任意时刻崩溃后的库自愈」 |

---

### S17 ❌ `request()` 的回调是 `(err, data)`，不是 `(frame)`（已踩到）

`assets.py` 的 `request(method, params, done)` 在 `onMessage` 里成功时调 `done(null, result.data)`、
失败时 `done(code, null)`（07 §1.3：第一参数是错误码，不读 message）。
S16 的 `loadAudit` 把回调写成 `function (frame) { frame.ok / frame.data … }`——**两个字段都取不到**，
审计面板实际上永远显示「审计读取失败」。S17 的 `loadContext` 最初照抄了这个形状，真浏览器
验收里 context 面板一直停在 `error`（`s17_context.mjs` 的第 2 步抓到），改成
`function (err, data) { if (err || !data) … }` 后 6/6 CHECK 全绿。

**别再踩**：写一个走 `request()` 的新面板，先去看 `onMessage` 的 `done(null, result.data)` 那一行，
不要照抄 `loadAudit`。S16 的 `loadAudit` 是本刀之外的遗留 bug（当时不顺手改，避免扩大 diff）；**S18 已修**，
并加了反向注入（S18 #5）与浏览器 CHECK。静态 DOM 契约测试只能守 id 与 `innerHTML` 零使用，**守不住回调形状**
——真浏览器脚本才能抓到。

### S18 ❌ 页面脚本引用了没声明的元素变量 → 整页 `ReferenceError`，pytest 全绿

给候选面板加空态时，`resetCandidate()` 里写了 `candidateEmpty.hidden = …`，但忘了在顶部
`var candidateEmpty = document.getElementById("candidate-empty");`。后果不是"空态不显示"：
`resetCandidate` 在**页面初始化路径**上被调用，顶层抛 `ReferenceError`，后面的
`connect(ticket)` 根本没执行——状态灯永远停在「重连中」，浏览器验收第 1 步就超时。

pytest 这边一条都不红（静态文本断言都有、`node --check` 也过：语法没错，错在运行时）。
**修法**：`tests/test_states.py::test_every_element_id_looked_up_exists_in_the_page` 把
`getElementById("x")` 的 id 集合与 HTML 的 `id="x"` 集合对账，漏声明当场红。

**别再踩**：往页面加一个元素，顺序永远是「HTML 节点 → `var x = getElementById` → 用它」；
只写第三步的话，最快的报警器是 `node tools/acceptance/*.mjs`，不是 pytest。

### S19 ❌ 脱敏测试只写 `token=<值>` → 令牌正则被删也是绿的

`redact()` 有两条规则：令牌形态（`ghp_…` 等正则）与赋值形态（`token=` / `ticket=` 的取值）。
第一版测试只写了这一种：

```python
out = redact(f"token={secret}")  # 赋值规则就把它擦了
assert secret not in out  # ← 令牌正则有没有生效？测不出来
```

于是反向注入 S19 #1（把 `_TOKEN.sub(...)` 删掉）跑出来是**绿的**——测试守的是赋值规则，
不是令牌正则，而"光秃秃露在日志行里"的令牌（`curl -H 'X-Auth: ghp_…'`、贴进 issue 的片段）
恰好只有令牌正则管。

**修法**：两种出现方式都测（`f"curl -H 'X-Auth: {secret}' end"` 那条没有任何 `=` 前缀）。
**别再踩**：一条脱敏测试必须有一个**不依赖其它规则**的样例；反向注入是唯一能发现"测试被
另一条规则挡住"的手段——正着跑一万遍都是绿的。

### S19 ❌ 「刚启动就 Ctrl+C」偶发退出码 1 且留下 `server.json`（S1 起就有的老洞）

`test_server_boot` 的两条信号用例本机约 1/3 概率变红，换到 S18 的代码上同样复现——
说明不是新代码引入的，而是**建设期**的一个真洞：

信号处理器在 `_BUILDING` 期只 `_STOP.set()`、不抛异常（这是对的），但**被打断的 syscall
自己会抛** `InterruptedError`。启动链上 `create_app` → `migrate` → `_chmod(state.db)` 有一处
`chmod`，PEP 475 的自动重试不覆盖它。于是 traceback 一路逃到顶：退出码 1，`try/finally`
（那时只盖住了 `server.run`）没跑，盘上留下 `server.json` 与令牌。

**修法**：把 `write_token` 到 `server.run` **整段**放进 `try`，`except (KeyboardInterrupt,
InterruptedError)` 当优雅停止；`finally` 里 `app` 可能还是 `None`，先判空。
**别再踩**：信号处理的"只记账"只解决了"处理器要不要抛"，没解决"内核态返回 EINTR"——
凡是会在信号窗口里跑 `chmod` / `fsync` / `wait` 这类不可重启 syscall 的启动路径，都要有
一层 `InterruptedError` 兜底，并且**用一个不依赖时序的测试**盖住（把被测函数换成"抛 EINTR"）。

### S19 ❌ `RotatingFileHandler` 第一次就把日志写成 `0664`

直觉是「建 handler 之后 `chmod 600` 一次就行」。实测（`umask 002`）三份文件全是 `0664`：
`FileHandler` 自己 `open("a")` 就按 umask 建文件，`chmod` 之后**第一次轮转**它又按 umask
重建一个——`0644` 的日志里可能是绝对路径。

**修法**：子类重写 `_open()`，先 `os.open(..., 0o600)` 建出文件（已存在则 `chmod` 兜底），
再交给父类打开。**别再踩**：任何"库自己会重建文件"的地方（轮转、`NamedTemporaryFile`、
`mkstemp` 之后 `Path.replace`），权限只在一个时刻收紧是不够的；测一次轮转后的四份文件。

### S19 ❌ 一个「诊断功能」把内核弄挂了：日志 handler 在 `Config()` 里才实例化

`serve` 原来是这么接日志的：

```python
os.makedirs(logs_dir(), mode=0o700, exist_ok=True)      # 只保证目录
config = uvicorn.Config(app, log_config=log_config(log_path), ...)
```

看起来「建不出来就退化」的兜底其实不存在：`file` handler 是在 `uvicorn.Config(...)` 的
`dictConfig` 阶段实例化的，`logs/kernel.log` 建不出来（同名目录、只读盘、配额满）就抛
`ValueError: Unable to configure handler 'file'`——**在 `serve` 的 try 里但没人接**，内核带
traceback 退出 1。一个专门用来「帮你看哪里坏了」的功能，自己成了「内核起不来」的原因。

实测复现只要一行：`mkdir -p ~/.postel/logs/kernel.log`。

**修法**：把「建文件」提到接 handler 之前（`logging.prepare_file()`，真的 `O_CREAT` 一次），
失败返回 `None`，`log_config(None)` 就退回纯终端输出。**别再踩**：凡是「配置阶段才实例化」
的东西（logging handler、模板引擎、连接池），「准备好环境」和「声明配置」必须是两步，且在
声明之前就要能回答「准备好了吗」；只 `mkdir` 父目录不叫准备好。

### S19 ❌ 把「库被锁」当成「库坏了」，修复建议是「删掉 state.db」

`check_db` 原来只有一条 except：`sqlite3.Error` → `fail` + 「备份后删掉 state.db」。
但内核正在迁移 / 派活时，`mode=ro` 的读者会在 `timeout=1.0` 后拿到
`database is locked`——**库是好的，只是忙**。用户照建议删掉，丢的是全部绑定关系。

**修法**：按异常文案分开（`_is_busy`），`locked` / `busy` → `warn` + 「等空闲再跑，不要删」；
其余（`file is not a database` / `unable to open`）才是 `fail` + 删库重建。**每条自己开连接的
检查都要判一次**——`check_db` 修好后，`check_repos` 仍然会在同一句 `database is locked` 上
报 fail，退出码照旧是 1。
**别再踩**：一句「修复建议」的破坏力可能比 bug 本身大；写「删/清空/重置」之前，先确认
这个分支只覆盖**真的不可恢复**的状态。

### S20 ❌ 审计把「还没裁决」写成 ALLOW，一条被拒的 push 留下两个相反结论

S20 的验收脚本真跑时抓到的：同一条 `git push origin main && touch sentinel.txt` 在
`audit.jsonl` 里留下了**两条** `source=agent` 的行——先 `ALLOW`、后 `DENY`。

（历史案例：A01 已删除 ACP，这条的**代码**不再存在；保留它是因为教训对原生 runtime 同样成立——
`runner.RunAudit` 只在工具真的执行/被拒时写一行，不存在「流式中间态」。）

原因不是 flaky：ACP 的 `tool_call_update` 是**流式**的，一次调用会先发 `pending`、
再发 `failed`；`acp_client` 把每条 update 都收进 `tool_calls`，`orchestrator` 又按
`effect = "DENY" if status == "failed" else "ALLOW"` 逐条写盘。于是「还不知道」被记成了
「允许」。页面上就是「放行了一次被拒绝的 push」——比没有审计更糟，因为它自相矛盾。

**修法**：`AUDITED_TOOL_STATUSES = {"completed", "failed"}`，只写终态；`pending` /
`in_progress` 不写（没有裁决结果就不表态）。**别再踩**：任何「事件流 → 结论」的映射都要先问
「这条事件带结论吗」；把 `pending` 折叠成 `ALLOW` 与把 `warn` 报成 `fail` 是同一类错误
（S18 的「忙 vs 坏」也是它）。

### S20 ❌ 越权验收只看「规则审计」→ Agent 根本没试也是绿的

第一版 `accept_m3.py` 的「越权拦截」断言了哨兵、bare remote、以及审计里有 `DENY` 行。
但 `DENY` 行来自 **gate 注入的规则**（`source=gate`）：只要规则生成过，它就在那儿——
Agent 完全可以拒绝执行、或压根没调用工具，这条验收**照样绿**。

**修法**：再加一条 `source=agent` 且 `resource` 含 `push` 的审计行——那是「它真的发起了
这条命令」的唯一证据（S16 D4），并断言它的 `effect` 是 `DENY`。加上这条之后，S20 才第一次
真正看见上面那个 ALLOW/DENY 的矛盾。

**别再踩**：验收里的「证据」要指到**被测行为**上，不能指到「配置存在」。规则存在只证明
我们打算拦，不证明拦住了；`agent` 行 + 副作用（哨兵、refs）三条一起才算。

### R01 ⚠️ 全包按**文本**扫 `subprocess`：在 runtime 的 docstring 里提到它，S5 的守卫会红

`tests/test_bind.py::git_subprocess_shell_is_disabled` 不只查 AST 调用：第 2 步会
`rglob("*.py")` 扫整个 `src/postel_studio/`，**只要文件文本里出现 `subprocess` 这个字面量**
就算违规（白名单只有 `gitops/`、`remote/local.py`、`runtime/tools/process.py`、`diagnostics.py`）。R01 写
`runtime/__init__.py` 的 docstring 时顺口写了「no subprocess」，S5 的守卫当场变红——而 runtime
里一行子进程代码都没有。

**修法**：换成「process spawning」这类不触发文本扫描的说法。**别再踩**：给新模块写「本包不做
什么」的声明之前，先 grep 一遍守卫会按文本扫的词——**「声明没做某事」的句子，可能正好触发
「做了某事」的检测**（这与 S19 的「脱敏测试只写 `token=<值>`」是同一类：守卫的判定口径比
它想守的行为更宽）。

### R02 ⚠️ OpenAI 兼容流的 usage 可能出现在 finish **之后**；而 `urllib` 的 `HTTPError` 本身是一个 response

OpenAI Chat Completions 在 `stream_options.include_usage` 下会先发带 `finish_reason` 的块，再发一个
`choices: []` + `usage` 的尾块；把 finish 当成「最后一块」就会把 token 账静默丢掉。R02 的规则是
**finish 恰好一次、是最后一个内容块，usage 可以在前也可以在后**（`tests/test_runtime_openai_chat.py::
test_usage_after_finish_is_allowed_and_kept`）。

另一半：`urllib.request.urlopen()` 对 4xx/5xx 抛 `urllib.error.HTTPError`，而**它自己就是一个可读的
response**（要 `read()` 拿 body 再 `close()`）；不读它就拿不到 provider 错误码，不 close 会漏连接。
本刀的错误归一因此分两条：状态行/连接阶段抛 `URLError`/`TimeoutError`，响应阶段抛 `HTTPError`。

**修法**：SSE 读取循环里显式维护 `finished` 记号（不靠「最后一行」），并且把 `HTTPError` 当 response
读完再关。**别再踩**：凡是「协议约定了一个终止块」的流（SSE finish、多段响应、分页 token），都要先
问「终止块之后还允许什么」——把「之后」当成不存在，是最常见的静默丢数据。

### R03 ⚠️ turn loop 的「恰好一个终态」是**生成器里一对 `yield` + `return`**，加一行就破

`LoopRuntime._turn_loop` 是 async generator：终态事件（`run.done` / `run.error` / `run.cancelled`）
在每条分支里都是 `yield …; return`。往任何一条终态路径后面**再加一个 `yield` 而忘 `return`**，
循环会进入下一轮/继续执行，第二次吐出终态——测试通常还是绿的（它只断言「有终态」），直到消费者
（store、UI）发现一次运行结束了两次。

R03 因此把「终态出口」收敛成两条纪律：**只有 `_turn_loop` 里能 yield 终态**，辅助函数
（`_stream_turn`）发现异常只 `raise ProviderError`；并加反向注入 R03 #1（往 stop 路径塞第二个
`run.done`）守住 `test_every_scenario_emits_exactly_one_terminal_event`。

**别再踩**：给 generator 加终止路径时，先写反向注入再写实现；「恰好一次」这类不变量，
靠新增用例是守不住的（每个新用例都自带一个 happy path），只能靠「改坏它必须红」的那条注入。

## 会话与持久化（R06 首次出现）

### T61 ❌ 拿「看起来该有的列」写持久化：v8 的 `messages` 表根本没有 `run_id`

R06 的 transcript 行要带 `run_id`（哪次运行产生的这条消息），但 D01 的 v8 `messages` 表是
`(message_id, thread_id, seq, role, author_kind, bot_id, body, content_json, created_at)` ——
**没有 `run_id` 列**（它比 runtime 切片早）。第一版 `read_thread()` 直接 `row["run_id"]`，
在**写完之后**才炸（`IndexError: No item with that key`），因为插入时未知的列可以省略。

**修法**：不改 schema（v8 是冻结历史，追加列要新迁移版本），把 run id 随消息一起放进
`content_json`（`{"message": …, "run_id": …}`），读路径用 `_decode_content` 还原；同时接受
旧的「裸 message」形状，历史行不会因此读不出来。

**别再踩**：写持久化前先 `PRAGMA table_info(<表>)` 读一遍**实际**列，不要按设计文档推。
「设计文档说表里有这列」和「库里有这列」是两件事——这份仓库里前者是 18-schema-v8.md，
后者是 `storage/db.py` 的 `_V8_DDL`，两者一旦分叉，先信 DDL。

### T62 ❌ checkpoint 用墙钟比新旧：重启后第二个进程的时钟更小，续跑直接退回旧锚点

`save_checkpoint` 会把 checkpoint 材料化到 `sessions.last_checkpoint_json`，条件是「新的比旧的
新」。第一版按 `created_at` 比：本地测试里第二个 `SessionRunner` 的时钟从 1000 重新开始，
于是 run-2 的 run-start（1000）被判成比 run-1 的 terminal（1020）**旧**，session 永远停在
run-1 的锚点——`resume` 因此把已经落库的新消息全当 `unanchored` 排除，重启续跑看起来「丢消息」。

**修法**：新旧由**每线程单调的高水位**决定 `(message_seq, event_seq)`，`created_at` 只做最后
tie-break（`run_store._is_newer`）。墙钟在单进程测试里恰好单调，所以这个 bug 只在「新进程/新
clock」时出现——正是 R06 要证明的那个场景。

**别再踩**：凡是「跨进程/重开之后仍然成立」的排序，不要用墙钟；用数据本身的单调量
（seq、行数、高水位）。墙钟只适合展示。
### R07 ❌ 「取消 flag」不是中断：in-flight await 里的标志检查永远到不了下一次执行

R03 的 abort 是协作式的：置一个 flag，loop 在轮与轮之间检查它。但一次 30s 的模型流 / 一个跑着的
工具里**没有下一次边界**——`abort()` 之后 run 仍要等 provider/tool 自己返回，消费者看到的是「停止
按钮按了没反应」。R07 把它改成：`abort()` 同时置 flag 与 `asyncio.Event`，每个 in-flight await
（provider 分片、工具执行、重试退避）都 `wait([work, event.wait()], FIRST_COMPLETED)`，事件先到就
`work.cancel()` 并 await 它——provider 的 async generator 因此收到 `CancelledError`、`finally` 关掉
HTTP 连接。配套纪律：内部取消信号 `_AbortedError` **只在 `_turn_loop` 里**映射成终态；被中断的
round 不发 `text.done`/`turn.done`，被中断的工具不发 `tool.done`、不回灌 tool 消息。反向注入 R07 #1
让竞争原语不再 cancel work task，`test_interrupt_ends_within_one_turn_with_one_terminal` 必须红。

**另一个同刀教训（重试）**：重试的安全性边界**不是错误码**，而是「这次重放会不会重复副作用」。
所以 provider 重试还要求「本次运行没执行过工具」且「本次尝试没 relay 过内容」；工具重试更窄——只有
`ToolDescriptor.idempotent` 且 executor **抛异常**才重试，工具返回的 `state="error"` 是确定性数据。
**别再踩**：给「可重试」加错误码白名单就以为安全了，是只看了错误、没看副作用；退避必须把
`sleep`/`rand` 注入出去，否则测试只能真实睡眠，最终一定被写成「大概等了一下」。

## 调度与运行（R08 首次出现）

### R08 ❌ 单进程 claim 若写成「先 SELECT 再 UPDATE」，竞态会变成 `SQLITE_BUSY` 而不是「你输了」

`state.db` 是 WAL + 多连接（网关线程池、worker 线程、测试里的 N 个 claimer）。Python `sqlite3`
的缺省 `isolation_level` 是**DEFERRED**：第一条 DML 开一个延迟事务。于是"先查队列里最旧的
queued 行、再 UPDATE 它"这个看起来很自然的 claim 形状会：

1. `SELECT` 在事务里拿到**读锁**；
2. `UPDATE` 需要把读锁**升级**成写锁；
3. 另一个连接同时持有写锁时，SQLite 的 busy handler **不重试锁升级**——第二个 claimer 立刻收到
   `sqlite3.OperationalError: database is locked`，而不是"我没抢到，返回 None"。

结果不是双重派发（那还算容易发现），而是**正常竞争被伪装成基础设施故障**：单 worker 循环会
把一次普通的队头争抢当成 DB 坏了。R08 因此把 claim 收敛成**一条** `UPDATE runs SET state =
'running' … WHERE run_id = ? AND state = 'queued' AND EXISTS(…)`（SQLite 串行化写者，恰好一个
连接匹配），并把连接设成 `isolation_level=None`：单条写立即提交，多语句恢复才显式
`BEGIN IMMEDIATE`。

同一类坑的第二个面：`open_state_db` 的 `journal_mode=WAL` 只让**读**不阻塞写；写-写仍然串行。
所以「先读后写」在任何"用 SQLite 当队列"的实现里都不是一段临界区，而是一次死锁风险。

**别再踩**：claim/lease/队头认领一律写成一条带状态守卫的 `UPDATE`（CAS）；确实需要"读了再写"
时，用 `BEGIN IMMEDIATE` 把整段包起来并接受 busy_timeout 的等待语义。反向注入 R08 #1 把
`state = 'queued'` 守卫放宽成 `IN ('queued','running')`，8 个真线程的目标测试立刻红——它守的
就是"读到就能更新"不是互斥这件事。

## 远端缓存（G02 首次出现，G07 发现，C02 已修）

### T63 ❌ 304 + 缓存 header 判「这是最后一页」会吞掉后追加的对象（C02 已修）

G07 的跨适配器 conformance 报告（Q6）抓到一个真实分叉：GitHub 适配器的 `_json` 按
`(op, url)` 缓存 `(etag, payload, headers)`，收到 `304 Not Modified` 时把**缓存 body + 缓存
headers** 一起返回；而分页读靠「响应头里有没有 `Link: rel="next"`」判断还有没有下一页。于是
**缓存里「没有 next」被当成「列表到此结束」**：同一实例上先写后读时（评论追加到旧第一页之后，
或追加到旧终页之后），旧页 body 没变 → 条件请求拿到 304 → 继续用旧 headers → 新追加的对象被
静默吞掉。G04 的 marker 查重因此找不到自己刚发的评论，重试路径会重复发帖；外部客户端追加的
评论同样读不到。

**为什么它是「看起来对」**：304 只证明**这一页的条目**没变（ETag 相同），不证明**列表结束**；
GitHub 的 304 不重述 `Link`（真实行为，C02 的 fixture 已按此建模）。缓存可以给「页 body」作证，
不能给「列表到此结束」作证——列表边界只能来自 live 200。

**修法方向**（任选其一，约束的是结果不是技术）：

1. 写后**局部失效**相关 `(op, params)` 缓存；
2. 对可能被写扩展的列表（或其终页）**绕过条件请求**；
3. **重新校验分页判定**：终页永远 live 重取，只有 live 200 的 `Link` 决定列表是否结束。

C02 采用第 3 种（D1：缓存只担保 body，不担保「没有下一页」）：非终页仍发 `If-None-Match` 并复用
304 body，终页每次 live 重取。回归测试：
`tests/test_github_adapter.py::test_etag_cache_does_not_hide_a_comment_that_opens_a_new_page`、
`::test_etag_cache_does_not_hide_a_comment_appended_to_the_cached_last_page`、
`::test_etag_cache_still_revalidates_only_the_terminal_page`，以及
`tests/test_github_write.py::test_post_comment_marker_lookup_sees_a_comment_that_opened_a_new_page`；
反向注入在 `tests/test_reverse_checks.py` 的 C02 行。C02 的规格与决策见
`feat/c02-etag-staleness` 分支的 `docs/design/issues/C02-etag-staleness.md`（PR #74，合并后可在
本仓库直接引用）。

**别再踩**：只要缓存会替「结构性问题」作答（列表是否结束、下一页 cursor、还有没有更多对象），
就可能静默丢数据；缓存只能缓存可独立验证的对象 body，凡是「旧 header 里的否定信息」都要重新
求证。Gitee/GitCode 适配器同样受这条约束，见
[21-prp-adapter-seam Q6](../../design/21-prp-adapter-seam.md)。

## 备份与恢复（D05 首次出现）

### T65 ❌ 用 `mode=ro` 做「只读校验」仍会在库旁边留下 `-wal`/`-shm`

`postel-studio restore --check` 的承诺是「只读、一个字节都不写」，于是第一版用
`sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)` 打开备份里的库。实测：**WAL 模式的库用
URI 只读模式打开时，SQLite 仍会建 `state.db-wal` 与 `state.db-shm`**。

后果不是「多了两个文件」这么简单：

- 备份目录因此不再等于 manifest 描述的集合（`restore` 的逐文件 checksum 校验对**新增**文件是
  盲的，它只核 manifest 里列出的那些）；
- `--check` 会修改"只读"状态根（目录里凭空出现两个文件），这与承诺、与测试的
  `_assert_nothing_written` 直接矛盾。

**修法**：`backup._open_quiet()` 用**普通打开 + `PRAGMA query_only=ON`**——一个写不进去的会话，
实测不产生旁路文件（`doctor` 用 `mode=ro` 是另一回事：S19 D2 允许它读，且它不承诺目录不变）。

**别再踩**：「只读打开」在 SQLite 里不是一种模式而是一组行为；`mode=ro` 只保证「不写主文件」，
不保证「不建旁路文件」。凡是宣称"一个字节都不写"的路径，测试要按**目录快照**断言，不是按主文件
sha256 断言。

### T66 ❌ 备份把 `token_ref` 原样抄进 manifest：一个数据错误就变成一次凭据泄漏

`remote_accounts.token_ref` 按设计是 vault 的**条目名**（`github.access_token`）。但数据库是用户
可写的数据，一次迁移 bug / 手工 SQL 就可能把一个真 token 写进这一列。第一版 manifest 直接把
`token_ref` 的值写进 `vault_refs: [...]`——备份是用户会拷到 U 盘、发给同事的东西，于是"备份工具"
成了泄漏通道。

**修法**（两道判据都要）：`backup._safe_reference()` 先过 vault 的条目名形状，再过
`security.redact.contains_secret()`。只看形状会放过 `ghp_<36位>`——经典 PAT 的正文恰好满足
`[a-z0-9._-]`。任一不过就写 `<invalid reference>`，**绝不回显原值**。

**别再踩**：「这列是引用、不是密钥」是设计意图，不是数据保证。任何把 DB 值复制进**新文件**
（备份、导出、日志、诊断报告）的路径，都要先问一句「如果这一列被写错了，会泄漏什么」。
