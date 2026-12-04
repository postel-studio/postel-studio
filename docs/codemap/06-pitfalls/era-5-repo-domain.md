# 06 · Era 5 · review, restart, integration, docs (V04–V05, C03, A03)

> 上游：[06-pitfalls 索引](../06-pitfalls.md) · 相关：[README.md](../README.md)

---

## 提交与评审（V04 首次出现）

### T67 ❌ 每轮增量用三点 `a...b` 会把「上次评审过的改动」再报一遍

V04 的「第 N 轮增量」语义是**上一次评审的 head → 这一次的 head**。第一版直接复用了 S5 的
`gitops.diff_stat/diff_patch`，它们是三点语义（`a...b` = 共同祖先 → head）。于是第 2 轮的 delta
里出现了第 1 轮的**全部**改动——因为两个被 squash 过的 head 都挂在同一个 base 上，共同祖先就是
base。实测（`tests/test_submissions.py::test_changes_requested_opens_the_next_round` 第一版红在
`files_changed == 2`，期望 1）。

**修法**：`diff_stat` / `diff_patch` / `diff_paths` 加 `three_dot` 开关（默认 `True` 保持 S5 行为
不变），V04 的三个调用点全部传 `False`（显式 `a..b`）。S5 的两个调用方一个字节没改。

**别再踩**：三点与两点不是"风格"差别——前者回答「相对共同祖先改了什么」，后者回答「这两个提交
之间改了什么」。凡是把两次快照对比给用户看的地方（每轮增量、两次候选之间），要的是后者。

### T68 ❌ `review_rounds` 没有 `head_sha` 列：靠"第 N 个提交"推轮次在 rebase 之后是错的

doc 19 §3 要求按轮次给增量，但 D02 冻结的 `review_rounds`（18 §3.2）只有 `round_no` / `state` /
`decision`，**没有** head。第一反应是「squash 之后每个 round 对应一个提交，取第 N 个」——这在工作区
rebase 到新 main 之后就不成立了（base 换了，提交链重新开始），于是第 2 轮会指向第 1 轮的头。

**修法**（V04 spec D6/Q3）：每次开轮写一条 `audit_log`（`review.round_started:<round_id>`，
payload 带 `headSha`/`baseSha`/`stat`），`diff()` 读台账；台账缺行时**如实回 `available=False`**，
绝不猜。这是"历史事实"而不是 schema 变更，v10 不动；将来加列时把台账搬上行走即可（Q3）。

**别再踩**：当一条"可从别处推出"的数据其实需要历史时，先问「历史被改写（rebase/force-push）之后
还推得出来吗」。推不出来就记下来，哪怕记在审计表里。

### T69 ❌ 「一次决策」是两个写：只关轮次不动提交，会让同一提交永远停在 `in_review`

D04a 的 `ReviewStore.decide()` 只签 `review_rounds` + `review_decisions`（它不知道 submission 的
状态机）。V04 第一版想"复用"，结果是 `decide` 之后轮次已 `decided`、提交还 `in_review`：U05 的决策
按钮仍然亮着，第二次点击只会红在「没有开着的轮次」上。反过来先动提交再关轮次，中间崩一次就留下
「提交 accepted、轮次 open」——两种半状态都会让页面说谎。

**修法**：V04 的 store 在自己的一条连接上把「决策行 + 轮次 decided + 提交迁移」放进**同一个**
`BEGIN IMMEDIATE` 事务；词汇仍共用 `domain/state.py`（`test_review_vocabulary_parity_with_review_store`
证明两边对非法值的答案一致）。D04 的 `review.start/decide` 继续走 `ReviewStore`，D04b 需要"决策并
推动提交"时调 V04 的服务（spec Q2）。

**别再踩**：跨两张表的一次业务动作，如果只能分成两次提交，就要问「第一次成功第二次失败之后，谁
能看出这是半状态、怎么修」。答不上来就别拆。

## 重启记账（C03 补全 S10 D7）

### T70 ❌ 重启只标任务、不回收租约：下一次派活死在线程里，任务永远「排队中」（C03 已修）

S10 的 D7 在 `Orchestrator.__init__` 里把上一任内核的 `queued` / `running` 任务标
`interrupted`，看起来"重启恢复做完了"。但同一个 worker 在 `finally` 里还持有一条
`worktree_leases` 行（`released_at IS NULL` 就是"活跃"，06 §2.5），`SIGKILL` 让那次 `finally`
永远不执行。于是启动后库里同时有「终态任务」与「活跃租约」，下一次 `task.dispatch` 为同一个
Bot 插进第二条活跃租约 → 撞 `leases_active_per_bot` **部分唯一索引** → worker 线程抛
`IntegrityError` 死掉。

真正的坑在**第二步**：那个异常本应把任务标 `failed`，可是 `queued → failed` 不在
`TASK_TRANSITIONS` 里，`_finish` 拿到的 `transition()` 返回 `None`，于是它按"竞态输家"的语义
**回读**了那条还没变的 `queued` 行并当成结果发布。用户看到的是：帧回 `queued`、页面显示「排队中」、
然后**永远**是「排队中」，这个 Bot 之后每次派活都 `BUSY`，内核日志里一行错误都没有（异常随
线程一起消失，只有 `logger` 没接住的栈）。A02 的 M3 验收最初就是这样挂了 120 秒。

**修法**（三件事缺一不可）：

1. **回收租约**，判据只有内核锁：`storage.paths.owns_state_root()`（锁里的 pid == 本进程）。
   `worktree_leases` 没有 pid 列且 v10 冻结，而 `kill(pid, 0)` 在 SIGKILL 之后会被 **pid 复用**
   骗过——锁不会。回收与普通 `release` 同构：只写 `released_at`，不删行、不碰工作区、不 reset
   脏改动（19 §1 / D10），每条写一行 `lease.reclaimed` 审计（id 就是幂等键）。
2. **补一条状态边** `queued → failed`：帧已经回了 `queued`，开跑之前失败时唯一的实话是
   `failed` + 稳定码。**顺带把租约冲突翻成 `BUSY`**（07 §1.3 已登记），不要让它漏成 `INTERNAL`
   ——前者让用户"等一等"，后者让用户"去报障"。
3. **把失败留在日志里**：`except Exception` 分支先 `logger.warning`（只打异常**类型**，文案可能
   带用户路径）再终态化。任务行是用户看不见的证据，内核日志才是报障时会被要的那份。

**别再踩**（三条通用）：

- **"重启恢复"是对一个状态的记账，不是对一张表的记账。** 每次给某个状态加 `interrupted` /
  `failed` 的自动迁移，都要问：**同一个 worker 还持有别的东西吗**？租约、临时目录、锁文件、
  子进程句柄——它们不会因为任务变终态而自己消失。
- **`transition()` 返回 `None` 有两种含义**（"非法迁移"与"输了竞态"），而 `_finish` 只处理了
  后者。给状态机加一条禁止边时，顺手看一眼调用方会不会把它当成"别人先动了"。
- **启动期回收必须"有资格"才做。** 无条件回收会把另一个**活着的**内核正在用的租约当孤儿放掉
  ——那比不回收更糟（两个 worker 抢同一个工作区）。资格判定放在启动期的锁上，是这一刀唯一
  便宜且不可伪造的判据；反向注入 C03 #1 拆掉它，目标测试立刻红。

防线：`tests/test_lease_reclaim.py`（回收 / 活租约不动 / 幂等 / 真内核 SIGKILL 后重派活能走完）、
`tests/test_dispatch.py` 的两条可见性用例、反向注入 C03 #1–#3。
## 集成（V05 首次出现）

### T71 ⚠️ 改 `main` 是「一次 CAS」，不是「检出 + 合并」：`read-tree` 会拒绝，`reset --hard` 会吃人（V05 实测）

**现象**：V05 的第一版实现想走「`git merge --ff-only` 要求检出站在 `main` 上」这条路。实测两个
坑：(a) 用户的主工作区可能检出在别的分支、游离 HEAD，甚至仓库是**裸**的（V02 的 worktree 也是从
裸仓库建的，实测可以）；(b) 让检出跟上新 head 的顺手写法是 `git reset --hard` / `checkout -f`，
那会**删掉**用户没提交的改动——doc 20 D10 明令禁止。

**为什么容易踩**：`update-ref` 只动 ref，不动索引与工作区；这时 `git status` 会把「新提交里的文件」
显示成**待删除**（实测 `D  f.txt`），看起来像坏事，其实是索引还停在旧 tree。

**正解（V05）**：CAS `update-ref refs/heads/<b> <new> <old>` 之后，用
`read-tree -n -u -m <new>`（先干跑）与 `read-tree -u -m <new>`（再真跑）让索引/工作区跟上：有本地
改动时它**拒绝**而不是覆盖（实测 `error: Entry 'x' not uptodate. Cannot merge.` /
`Untracked working tree file 'y' would be overwritten by merge.`），正好把 D10 变成 git 自己的
语义。只在「这个检出本来就检出着默认分支且不是裸仓库」时才做，否则跳过并在结果里写
`reconciled=False`。

### T72 ⚠️ 受保护路径要按**最终 diff** 判，而 rebase 过的提交会改变这个 diff（V05 实测）

**现象**：V04 的提交记录 `base_sha`（分支起点）与 `head_sha`（squash 后的提交）。评审人看的是
`base..head`。但 worker 可能已经 rebase 到新的 `main`：这时 `base..head` 里**包含 main 自己的提交**，
于是「main 上本来就有的 `.github/workflows/ci.yml`」会把这条提交判成「碰了受保护路径」，而
main 早在别处就集成过它了。

**为什么容易踩**：它只在"rebase 过 + main 上恰好有受保护路径改动"时出现，而这两件事都很常见；
按 `base..head` 判看起来"更严格"，实际是**误伤**，而误伤会被人当成"门禁坏了"绕过。

**正解（V05）**：gate 读**最终 diff**——可 ff 时是 `main..head`（`update-ref` 真正要带进 main 的
那一组改动），不可 ff 时退回评审的 `base..head`（这时无从谈"最终"，宁可严）。两边都用
`--no-renames`，所以「重命名到 `LICENSE`」会显示成一删一增，两侧名字都进匹配（`test_protected_path_via_rename_is_caught`）。
另有 `test_store_failure_after_the_ref_update_rolls_main_back` 证明写后失败会回到原值。

## 一条通用教训（如果只能记住一句）

> **「让它看起来对」比「让它对」容易得多。**
>
> S1 退回的两处（硬编码版本号 + 引用不存在的属性）与 S2 退回的三处
> （端口/路径设计与契约冲突、ticket 泄进日志、函数内 import 绕环），
> **全都是"看起来是对的"**：注释说得通、代码能跑、测试能过。
>
> S3 的三条（T25/T26/T27）同一类：git 的 discover "看起来像在问是不是仓库"、
> `ON CONFLICT` "看起来像 upsert"、断连时的空列表 "看起来像没有仓库"。
> **三条都是先写对、后由测试或真浏览器抓出来的**——不是靠读代码发现的。
>
> 区分二者的唯一办法是**独立验证**：跑真实输出、读依赖源码、删掉前提再看行为。
> 这也是审核者不能采信实现者自检报告的原因。

## 文档与代码地图（A03 新增）

### T64 ❌ 删掉一条运行路径后，**文档仍在描述它**——读者会照着文档去找不存在的代码（A03 已处理）

**现象**：A01 删除了 `src/postel_studio/agent/`（ACP 客户端、握手、通道登记），`src/` 侧的
AST 断言与反向注入立刻变红、修绿；但 `docs/` 里仍有 **240+ 行**用现在时描述 ACP：
`07 §4.11` 的 `agentKind: "acp-stdio"` 示例、`02b §1` 的「必须保持 ACP over stdio」、
`02 §6.1` 的「拉起任意 stdio ACP 命令」、`03-ui-spec §4.5` 的「握手（最多 30 秒）」、
`01 §6` 的「两条通道」。**代码门禁全绿，文档全在撒谎。**

**为什么门禁抓不到**：`gate-docs.py` 只校验机械关系（链接存在、锚点在、行号不越界、行数表对、
符号出现在引用的那一行），它明确不判「说的对不对」（U8）。删代码的门禁（`gate-codemap.sh`）
只要求「`src/` 变了 `docs/codemap/` 也变」，不要求「变对了」。

**成本**：下一个接手的人（或 Agent）按 `07 §4.11` 实现 `agent.capabilities`，会去做一次子进程
握手；按 `02b §4` 实现协议，会去接一条已经不存在的标准。这类错误**测试不会红**。

**正解（A03 的做法）**：
1. **分类，不是统一删**：每个命中分三类——(a) 日期化的决策记录/已交付切片记录，保留但加
   「A03 历史标记」横幅或在行内加「（历史：A01 已移除）」；(b) 现在时描述 ACP 为活路径的，
   改写成真实的组合根（`runner.py` + `runtime/loop.py`）；(c) 合法的数据值（`acp-legacy`）
   与测试/验收夹具，保留并解释。
2. **给一条可重跑的 grep**，而不是「我看过了」：A03 spec §4 的三条命令分别证明「没有散文把
   ACP 当现状」「日期化记录都带了横幅」「被删的模块页没有回到地图里」。
3. **地图侧只增不改**：`05-change-impact` 加一行（「文档仍说 ACP 是活路径」的连带检查），
   `06` 加这一条；历史台账（U 表、T42/T60）**不重写**。

**通用**：删除类改动的验收 = 代码侧机械断言（A01 的 AST + 反向注入）+ **文档侧可重跑的分类
grep**（A03）。少任何一半，「删干净了」都只是感觉。
