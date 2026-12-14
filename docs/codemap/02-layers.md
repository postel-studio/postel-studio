# 02 · 分层与依赖规则

> 上游：[README.md](README.md) · 相关：[01-overview](01-overview.md) · [06-pitfalls](06-pitfalls.md)

---

## 1. 五层，自下而上

```
  ┌─────────────────────────────────────────────┐
  │ L4  web/assets.py     页面 + 内联 JS          │  唯一允许「面向用户」的字符串
  ├─────────────────────────────────────────────┤
  │ L3  api/gateway.py    协议与认证              │
  │     api/app.py        路由表 + 装配           │
  │     api/repository.py 仓库业务编排（S3）      │  不碰 fastapi
  │     repo_service.py   仓库读服务（V01）        │  不碰 api/web；D04 才接帧
  │     api/bots.py       Bot 与 charter 编排（S6）│  不碰 fastapi
  │     api/worktrees.py  工作区编排（S7）        │  不碰 fastapi
  │     api/agents.py     Agent 通道编排（S9/A01）│  不碰 fastapi（原生 runtime 回答）
  │     api/native_runs.py D04 RunFactory 生产接线（U02）│  **唯一**允许向上 import 的 L3：装配 runtime
  │     runner.py         原生 runtime 组合根（A01）│  不碰 api/web，不 import 同层 handler
  │     orchestrator.py   派活编排 + EventHub（S10）│  不碰 fastapi、不 import 同层 handler
  │     diagnostics.py    doctor 的九项自检（S19） │  CLI 面：不碰 api / web
  ├─────────────────────────────────────────────┤
  │ L2  api/server.py     进程生命周期            │  唯一拥有 socket / 信号
  │     remote/github/service.py GitHub 服务面（G02）│  唯一碰 storage.paths 的 GitHub 模块
  ├─────────────────────────────────────────────┤
  │ L1  api/frames.py     纯数据变换              │  无 IO、无 async、无框架
  │     run_spec.py       kernel⇄runtime 接缝（A01）│  纯数据 + Protocol，无 IO
  │     remote/adapter.py PRP 接口 Protocol（G01）│  纯类型，不碰 IO
  │     remote/fake.py    内存假适配器（G01）     │  契约测试的对照实现
  │     remote/github/adapter.py GitHub 读适配器（G02）│  不 import 网络，Transport 注入
  │     remote/github/errors.py 状态→7 类错误（G02）│  纯映射，不碰网络
  │     remote/local.py  离线本地 git 适配器（G06）│  remote/ 唯一的子进程例外：只跑本地只读 git
  │     scheduler/runs.py 单进程 run 调度（R08）   │  策略层：claim/状态机/重启恢复；不碰 SQLite
  ├─────────────────────────────────────────────┤
  │ L0  markers/*.py     标记序列化/解析/信任/墓碑渲染（G05）│  纯契约（store.py 是唯一的存储边界）
  │ L0  gitops/repo.py    git 只读探测（S3）      │  
  │     gitops/worktrees.py git 写面（S7 三条 + S11 三条）│  唯一改 .git/worktrees 的地方
  │     gitops/worktree_provider.py 工作区生命周期（V02）│  acquire/release/reset + dirty/WIP
  │     logging.py        日志轮转 + 脱敏（S19）  │  不知道状态根在哪（目录由调用方传）
  │     storage/db.py     state.db（S3）          │  唯一碰 SQLite 的地方
  │     storage/run_queue.py runs 队列 SQL（R08） │  runs 的唯一写入口：claim/CAS/恢复/审计
  │     storage/repo_bindings.py repos 远端列（V01）│  复用 RepoStore 写基础身份
  │     storage/worktree_store.py worktrees 行（V02）│  自有连接；只写 v9 worktrees 表
  │     storage/paths.py  文件系统                │  状态根/锁/原子写
  │     remote/types.py   PRP 归一化类型（G01）   │  无 IO、无包内依赖
  │     remote/errors.py  7 类错误 + 码投影（G01）│  无 IO、无包内依赖
  │     remote/pagination.py cursor/分页（G01）   │  无 IO
  │     remote/github/transport.py HTTP 外壳（G02）│  唯一 urllib/socket；4xx/5xx 是响应
  │     remote/github/oauth.py PKCE/loopback（G02）│  唯一的 loopback http.server
  │     remote/github/account.py 账户状态（G02）  │  token-free JSON，原子 0600
  │     remote/github/retry.py  写面重试策略（G04）│  纯算术：次数/Retry-After/抖动，无 IO
  │     security/redact.py  凭据脱敏（G02/C05）   │  纯 `re`：形状层 + URL userinfo 层
  │     security/vault.py   AES-256-GCM vault（G02）│  cryptography + 本地文件，无网络
  │     domain/models.py  实体与纯派生（S3）      │  无 IO
  │     domain/repos.py   仓库域词汇/结果（V01）  │  无 IO
  │     domain/state.py  D04a 状态裁决（纯函数）  │  无 IO
  │     runtime/         原生 runtime（R01–R05）  │  纯数据 + 两条显式 IO 边界（openai_chat/tools）
  │     __init__.py       CLI 入口                │
  └─────────────────────────────────────────────┘
```

**S3 新增三块**：`gitops/`（子进程）、`storage/db.py`（SQLite）、`domain/`（纯模型），
以及 L3 的 `api/repository.py`（业务编排）。它们都是**新层，遵守同一张表**。
**S6 只加了同层的一个新模块**：`api/bots.py`（L3，与 repository 同款：不碰 fastapi）。
**S7 加了两个**：`api/worktrees.py`（L3，同款）与 `gitops/worktrees.py`（L0，**写面**——S7 起
内核第一次改用户的仓库，允许清单见 [S7 D5](../design/issues/S7-worktree-visible.md)）。
S7 还顺手把两条**共享判定**下沉了一层：`ref_name_ok`（→ `domain`）与 `is_usable_repo`（→ `gitops`），
就是为了不让 L3 之间互相 import（见 §3）。
**S9 加了三个**（**历史**，见 A03 标注）：`agent/acp_client.py` 与 `agent/registry.py`
（L0，ACP 子进程线），以及 `api/agents.py`（L3，同款 handler）。**A01 把前两个整体删除**
（`agent/` 包不再存在；没有 agent 子进程，也没有握手），
`api/agents.py` 保留帧名与载荷、改由原生 runtime 回答（D7）——**删除的模块名仍留在各层的
forbidden 列表里**，作为「不许复活」的绊线。
**S10 加了一个**：`orchestrator.py`（L3，同款纪律）。它 Down-import `storage/` / `domain/` /
`frames` 与 **A01 的纯接缝 `run_spec`**，但**不 import 任何同层 handler**（D13）：需要
`WorktreeService` 或 runtime 会话时由 `app` 装配注入（`WorktreeAcquirer` / `SessionFactory`
Protocol），环靠构造消掉——与 §3 的注入纪律同一条路，只是这次连「同层」都没有例外。

**S19 加了两个**：`logging.py`（L0，**所有层的下游**——它连 `storage/paths.py` 都不 import，
目录与文件名由调用方传进来；两个权限常量与 `paths.py` 各一份，靠测试对账防漂）与
`diagnostics.py`（L3 的 CLI 面：`doctor` 只向下读 `storage/` + `gitops/` + `runner` 的
`ProviderConfig`（A01：不再探测 ACP 可执行文件）+ `logging`，**不碰任何 `api/*` handler**，
也不许把 CLI 逻辑塞进网关）。

**R01 加了四个源文件**：`runtime/` 下的 `events.py`（事件联合 + 编解码）、`contract.py`
（`RunRequest` + `AgentRuntime` Protocol）、`providers.py`（能力数据）、`stub.py`（确定性实现）。
这一层是 M4 原生 runtime 的地基，**纯数据、无 IO**：provider / store / tool / approval 都要由
调用方注入（R02+），正是 doc 16 §1「runtime 不直接碰网络、GitHub 或 DB」的机械版本。它对外
**零依赖**——包内只有 `contract → events`、`stub → contract/events` 两条边，所以事件联合可以
在没有网络、没有数据库、没有子进程的进程里被逐字段断言。

**G01 加了一个包、五个文件**：`remote/`（PRP，远端兼容层）。它是**自成一体的叶子包**：
`types.py` / `errors.py` / `pagination.py` 是 L0（纯数据；前两个连 `postel_studio` 都不 import），
`adapter.py` / `fake.py` 是 L1（只向下依赖同包 L0）。本刀**没有调用方**——G02 起由 L3 的装配层
经 `RemoteAdapter` 调用，边那时才出现；`remote/` 里的任何文件都**不许**反向 import 上层包，也不碰
框架/子进程/SQLite/socket（脚本里的 `_PRP_LEAF_FORBIDDEN` / `_PRP_PURE_FORBIDDEN` 是这条的事实源）。

**R03 加了一个纯文件**：`runtime/loop.py`——真实的 turn loop。它通过构造注入
`ModelProvider` / `ToolExecutor` / `ApprovalGate` / `clock`，自己不 import 任何 provider、工具、
审批或网络实现，所以仍是 L0 纯模块（`_RUNTIME_PURE_FORBIDDEN`）；包内边只有
`loop → contract/events/providers`。`Message` 在 `contract.py` 里被**加法扩展**
（`tool_calls`，默认 `()`），`openai_chat.py` 相应地把 assistant 历史里的 `tool_calls` 回放到
wire——这是 R03 唯一的跨文件契约改动（事件联合未变）。

**R04 加了一个子包、九个文件**：`runtime/tools/`。工具必须碰文件与进程，所以它是 runtime 的
**第二个显式 IO 边界**（第一个是 `openai_chat.py` 的网络）：`workspace.py`（confinement + 文件
IO）、`process.py`（唯一进程外壳）用到 `pathlib` / `os` / `subprocess`，其余文件只做数据与校验。
纪律和网络那条一模一样——**能力只存在于登记过的文件**：`gate-layers.py` 用
`_RUNTIME_TOOLS_FORBIDDEN` 放行三种 IO 能力，同时禁上层/框架/`sqlite3`/整条网络栈；
`schema.py` 额外用 `_RUNTIME_TOOLS_PURE_FORBIDDEN`（连 pathlib 都不碰）；`runtime/__init__.py`
**不** import 这个子包，组合根显式 `import postel_studio.runtime.tools`；
`tests/test_runtime_purity.py` 用子进程探针证明「导入 runtime ≠ 拖进文件/进程能力」。
包内边只有 `tools/* → runtime.loop/contract/events`（下），没有反向边——`loop.py` 依旧不知道
具体工具，R03 的注入接缝没有被破坏。

**R05 加了一个纯文件**：`runtime/approvals.py`——权限判定 + parking 通道。它不碰文件/进程/网络/
数据库：路径解析是注入的 `PathResolver`（组合根用 R04 的 `resolve_workspace_path` 经
`tools/workspace.py:approval_path_resolver` 绑出来），决策落库是注入的 `ApprovalStore`（R06/R08
的 `approvals` 表），时钟/超时是 park 的构造参数。包内边因此是 `loop → approvals → contract/events`
（下）——`approvals.py` **不 import** `loop.py`（用 `ToolCallView` 结构视图）也**不 import**
`runtime.tools`（那会把 IO 能力拖进 `import postel_studio.runtime`）；`gate-layers.py` 把它登记进
`_RUNTIME_PURE_FORBIDDEN`，`tests/test_runtime_purity.py` 把它归入纯模块。

**R02 加了三个纯文件 + 一个 IO 文件**：`providers.py` 扩成完整 provider 接缝（chunk 联合、
tool-call 组装、`ProviderError`、`ModelProvider` Protocol），新增 `registry.py`（配置声明的模型表，
无网络无凭据）与 `fake.py`（确定性 fake provider）；包内边仍是向下/同层：`registry → providers`、
`fake → providers/events`、`openai_chat → providers/contract/events`。**`openai_chat.py` 是
runtime 里唯一允许 import 网络栈的文件**（`urllib`/`http.client`），其余文件在
`scripts/gate-layers.py` 里额外禁掉网络模块与 `openai_chat` 自身——「网络能力只存在于一个
登记过的文件」由门禁 + `tests/test_runtime_purity.py` 双锁。

**G02 加了两个包、十个文件**：`security/`（`redact.py` 纯正则 + `vault.py` AES-256-GCM 加密存储）
与 `remote/github/`（transport / errors / adapter / oauth / account / service，外加两个 `__init__`）。
**G04 只加了同层的一个新模块**：`remote/github/retry.py`（L0，写面重试/限流策略，纯算术）。
G01 的「IO 自由」没有被放宽——网络**只**出现在 `remote/github/transport.py`（`urllib`/`socket`）与
`remote/github/oauth.py`（loopback `http.server`）两个文件；`adapter.py` 拿注入的 `Transport`，
`service.py` 连 `urllib` 都不 import。`security/vault.py` 是 L0：碰 `cryptography` 与本地文件，
但不知道状态根在哪（目录注入，和 `logging.py` 同款），也不碰任何上层包或网络。
**G05 加了一个纯包、七个文件**：`markers/`（doc 14 的执行形态）。五个纯文件
（`tokens` / `serializer` / `parser` / `trust` / `render`）只依赖标准库与同包模块——U03 的 composer
与 U08 的渲染器都要 import 它，不能因为一个 regex 把 SQLite/远端栈拉进来；`store.py` 是这个包
**唯一**的存储边界（读 D03 的 `remote_comment_refs` trust 位与 `bots` 墓碑身份，写 ref 一行）。
`__init__.py` 故意不导出 `store`，所以 `import postel_studio.markers` 不会打开 `state.db`。
这条纪律由 `scripts/gate-layers.py` 的两档登记（`_MARKERS_PURE_FORBIDDEN` /
`_MARKERS_STORE_FORBIDDEN`）执行：解析/序列化不认识 PRP、页面或框架，marker 的身份语义也不会
把 G04 的逐字节写面又变成"第二份 Markdown 实现"。

**G06 又加了一个源文件**：`remote/local.py`（离线本地 git 适配器）。它是 `remote/` 里
**唯一**允许起子进程的文件：`subprocess.run` 是字面数组、`shell=False`、5 秒超时、子进程环境
剔除 `GIT_DIR` 等继承变量，且子命令白名单只含只读本地命令（G06 D13）。它**不 import
`postel_studio.gitops`**——PRP 包要自成一体的 seam（G02 的远端适配器与它同包，用不到内核的 git
层），所以 G01 D13 的「IO 自由」对另外六个文件继续成立，对这一处是**登记过的例外**：
`scripts/gate-layers.py` 用第三档 `_PRP_LOCAL_FORBIDDEN` 表达（放行 `subprocess`/`pathlib`，
显式禁止 socket/urllib/http 等网络模块）。

**G07 没有加源文件**：adapter conformance runner 放在 `tests/conformance/`（数据模型、12 项检查表、
runner、三个已交付适配器的 profile、六个"说谎适配器"双）。它是**测试层**代码，不是产品模块——因此
层表、wheel 面与 `scripts/gate-layers.py` 都不动（09 §2.1 的反向注入也只打 `src/`，G07 的两条注入
因此打在 fake 适配器上，证明 conformance 会拒绝说谎/改写 marker 的真实现）。它只 import 已有的
`remote/` 实现（fake / github / local）与测试夹具，把 G01–G06 已经各自写过的同一批契约断言组合成
**跨适配器**套件；新平台只需加一个 `AdapterProfile`，不加检查分支（见
[21-prp-adapter-seam](../design/21-prp-adapter-seam.md)）。

**V01 加了三个文件**：`domain/repos.py`（仓库域词汇：`remote_kind` / `review_policy` / 
`BoundRepo`，L0 纯数据）、`storage/repo_bindings.py`（`repos` 的 v9 远端/评审八列 + 安全删行，
L0；**基础身份仍由 `RepoStore` 写**，见 V01 D1——为什么不是往 `storage/db.py` 里加：那一层
正在被 D04a 改）与 `repo_service.py`（L3 编排：bind/list/unbind + 经 PRP 适配器读代码）。它
是 D04 RPC 与 U04 页面的入口，**不 import `api`**：错误是类型化的 `RepoServiceError`，帧由
D04 接；网络能力留在 `remote/github/` 里，service 不直接发请求。
**D04a 加了一个 L0 纯模块**：`domain/state.py`（全局 Bot id / marker body / review +
permission 写闭集 / provider 读时映射）。它与 `models.py` 同层、同纪律——不碰 SQLite、
路径、子进程或任何上层包；被 `storage/db.py` 与 `storage/paths.py` 向下引用，
`domain/models.py` 一个字节没动。它的判定返回 **07 §1.3 已登记的码**（或 `None`），
`storage/` 把它包成 `StateError`，`api/` 再翻成帧错误——码只在 domain 回答一次，三层不各写一遍。

**V02 加了两个文件**：`gitops/worktree_provider.py`（doc-19 工作区生命周期：acquire/release/
reset、dirty/WIP、fix checkout 上限；**gitops 里第二个写面**，仅它允许 `reset --hard`，且只在
`confirm=True` 且 lease 空闲时）与 `storage/worktree_store.py`（`worktrees` 行的唯一写边界：
租约耦合、一个 Bot 一条活跃租约、claim 幂等；**不改 `storage/db.py`**——D02 的 DDL/索引仍是唯一
schema 事实源）。**这是全仓库唯一一条 `storage → gitops.*` 的边**：store 要实现 provider 的
Protocol 并返回它的 `WorktreeRecord`，所以只放行 `postel_studio.gitops.worktree_provider` 这个
**值/接缝模块**，git 子进程模块（`gitops.repo` / `gitops.worktrees`）在 `LAYERS` 里对它仍然禁止；
反方向（provider → storage）不存在。
**V03 加了三个文件**：`domain/workstreams.py`（分支策略 `bot/<bot-slug>/<ulid>`、id 大小写归一、
`active → abandoned | merged` 状态机、行值类型与 store Protocol；**L0 纯模块**，不碰 SQLite/路径/
子进程）、`storage/workstream_store.py`（`workstreams` 行的唯一写边界：一个 `(repo, bot)` 一条活跃
的 `BEGIN IMMEDIATE` 预检查、`workstreams_repo_branch` 冲突投影、`abandon` 条件 UPDATE；**不改
`storage/db.py`**，schema 仍 v10）与 `workstream_service.py`（L3：allocate/abandon/查询/`main_moved`
新鲜度 + V02 `AcquireRequest` 装配）。与 V02 的差别值得记一笔：V03 的 Protocol 放在 **L0 的
`domain/`**，所以 `storage/workstream_store.py` 只依赖**下层**，`LAYERS` 里给它的是「禁 gitops /
storage 上层 / 子进程」，**没有** V02 那条 `storage → gitops` 的 peer 例外；service 对 git 只有
**只读**边（`gitops/repo.py` 的 `resolve_commit` / `run_git`），写面仍只在 V02。
**V04 加了三个文件、一条新的 L3 → git 写边**：`domain/submissions.py`（提交/轮次词汇：七状态
状态机、`ROUND_CAP`、评论闭集、受保护路径匹配、评审策略的四个 gate 与 blocker 码；**L0 纯模块**）、
`storage/submission_store.py`（`submissions` + 评审流程的写边界：一次决策同时关轮次与动提交、
轮次编号在写事务里算、十轮上限、轮次 head 与上限覆盖写进 `audit_log`；**不改 `storage/db.py`**，
schema 仍 v10）与 `submission_service.py`（L3：提交即 squash、`start_review`/`comment`/`decide`/
`resubmit`/`abandon`、策略与 diff）。两条边与 V03 的差别：`submission_service` **有**一条到
`gitops/worktrees.py` 的**写**边（`squash_branch` 的 `commit-tree` + CAS `update-ref`——提交要
把 WIP 压成一个提交，而这是唯一声明的 git 写面）；`storage/submission_store.py` 与 V03 的 store
同款，只依赖**下层**的纯 domain，没有 V02 那条 peer 例外。与 D04a 的 `ReviewStore` 的分工：它
仍是 D04 `review.start/decide` 的轮次写边界，V04 的流程写（关轮次 + 动提交同事务）另起文件，
两边共用 `domain/state.py` 的同一组闭集判定（`tests/test_submissions.py` 有等价性测试）。
**V05 加了四个文件、第二条 git 写边**：`domain/integration.py`（集成 gate 词汇：八条 gate 的值类型、
封闭的 blocker 码、`IntegrationRecord`、store Protocol；**L0 纯模块**，复用 V04 的受保护路径匹配器与
三个共享 blocker 码，不自造第二套）、`gitops/branch_advance.py`（**第二个**登记的 git 写面：CAS
`update-ref` + `read-tree -u -m` 让检出跟上；没有 `--force`、没有 merge、没有 push）、
`storage/integration_store.py`（三行审计 + 「提交 merged / workstream merged」的**一个**事务；不改
`storage/db.py`，schema 仍 v10）与 `integration_service.py`（L3：八条 gate → CAS → 回滚 → 一次性状态
迁移 → V02 释放工作区）。两条边与 V04 的差别：`integration_service` 的 git **写**边指向
`gitops/branch_advance.py`（而不是 `worktrees.py`——一个文件只管一条生命周期），并且它**不**改
`submission_service.py` 一个字节（V04 的契约原样保留）；`storage/integration_store.py` 与 V03/V04 的
store 同款，只依赖**下层**的纯 domain。
**V06 加了四个文件、一条新的「L3 → 网络 git」边**：`domain/sync.py`（远端同步词汇：11 个状态的
闭集、每状态一句固定文案、三个冻结结果、四个纯判定；**L0 纯模块**）、`gitops/sync.py`（**唯一**
网络 git 面：`ls-remote` 探测、`fetch` 显式 refspec、`push --porcelain`；字面 argv + `shell=False`
+ 30s 超时 + `-c credential.helper=`，`PUSH_FLAGS` **没有任何 force 旗标**）、`sync_service.py`
（L3：`fetch`/`push`/`remote_url`，前置条件 A–L、默认分支守卫在联网前与探测后各一次、远端结论一律
作 `SyncState` 返回）、`remote/github/git_credentials.py`（L1 纯：G02 vault token → git 的
`http.<url>.extraHeader` **子进程环境**，以及 `connected/needs_auth/not_required` 三态与「AUTH 还是
UNREACHABLE」的分类）。三条与邻居的差别值得记一笔：(1) `gitops/sync.py` 是**第一个既起子进程又联网**
的内核模块，所以 `gate-layers.py` 给它单列一条登记，除 `repo.py`/`worktrees.py` 同款禁止项外还禁
PRP 包与 `http.server`/`httpx`/`requests`/`aiohttp`——网络只经 git 二进制，不经 Python 栈；
(2) `sync_service.py` 的登记**禁** `postel_studio.remote.*`（只放行 `remote.errors` 这个值模块），
所以 service 连「顺手读一下 vault」都做不到，token 只能由注入的 `RemoteAuthSource` 给；
(3) `remote/local.py` 的 `_NETWORK_SUBCOMMANDS` 黑名单（fetch/push/ls-remote）**一字未改**——V06 的
网络命令在另一个文件里，G06 的只读白名单因此保持为「只读」。
**R06 加了五个文件、一条新的跨层边**：`runtime/{store,transcript,compaction,session}.py` 是
L0 纯模块（`_RUNTIME_PURE_FORBIDDEN`：不 import sqlite3/pathlib/os/网络/上层，只认 `RunStore`
Protocol），`storage/run_store.py` 是它们**唯一**的 IO 实现（`_RUNTIME_STORE_FORBIDDEN`：放行
`sqlite3`/`pathlib`/`os`，禁上层/网络/子进程）。方向是 `storage/run_store → runtime`（要 seam 的
值对象与事件编解码），**runtime 不反向 import storage**——D01 的 v8 表是冻结历史，所以新实现
单独成文件而不是改 `storage/db.py`（与 V01 的 `repo_bindings.py` 同一条先例）。
**R08 加了两个文件**：`scheduler/runs.py`（L1 策略层：七状态机、事务 claim、restart→interrupted、
每种状态的 cancel、resume from checkpoint）与 `storage/run_queue.py`（L0：R08 的 `runs` 队列 SQL 写入口：claim/CAS/恢复/审计）。
分界是**可执行**的：`scripts/gate-layers.py` 的 `_SCHEDULER_FORBIDDEN` 让 `scheduler/` 连 `sqlite3`
都不许 import，SQL 只在 `storage/run_queue.py`；`tests/test_scheduler_purity.py` 是第二把锁（AST +
策略层里不许出现 SQL 关键字）。`scheduler → storage/run_queue` 是向下边；`scheduler` 对 runtime
只 import `contract.RunOrigin` 这个类型，`abort` 与派发器都由组合根注入（不在本层 import
`loop`/`approvals` 实现）。`storage/run_queue.py` 与 `storage/db.py` 同为 L0，唯一的跨表读是
`bots.deleted_at`——「Bot 已删除的排队 run 不得派发」的唯一守卫。

> **R06 合入后的已知接缝**：`storage/run_store.py`（R06）也会写 `runs`（`start_run` /
> `finish_run` / `save_checkpoint`），与本层的 `run_queue` 是**两个 run 写入者**。两边对
> `RunState` 的词表已经统一（R08 直接 import `runtime/store.py` 的 `RunState` /
> `ACTIVE_RUN_STATES` / `TERMINAL_RUN_STATES`），但 run 生命周期仍应由调度器收敛；
> A01 组合根接上后把 R06 的 `start_run`/`finish_run` 改成委托本层就是收口动作（见
> [scheduler.md](03-modules/scheduler.md) 的「R06 合入后的接缝」）。在那之前没有运行路径
> 同时用两者（A01 未接），所以这是**待收口的接缝**，不是活的双写。

**规则一句话：只能向下 import，不能向上；同层之间尽量不 import（唯一例外见 §3）。**

## 2. 当前真实的 import 边

```mermaid
graph TD
    CLI["__init__.py<br/>CLI 入口"]
    SRV["api/server.py<br/>生命周期"]
    APP["api/app.py<br/>路由表 + 装配"]
    GW["api/gateway.py<br/>网关"]
    FR["api/frames.py<br/>帧编解码"]
    RS["api/repository.py<br/>仓库业务编排"]
    BT["api/bots.py<br/>Bot 与 charter（S6）"]
    WT["api/worktrees.py<br/>工作区编排（S7）"]
    AGT["api/agents.py<br/>Agent 通道编排（S9）"]
    ORC["orchestrator.py<br/>派活编排 + EventHub（S10）"]
    CAN["candidates.py<br/>候选固化 + 列表（S11）"]
    AS["web/assets.py<br/>页面"]
    DB["storage/db.py<br/>state.db"]
    PA["storage/paths.py<br/>状态根/文件 IO"]
    GO["gitops/repo.py<br/>git 只读探测"]
    GW2["gitops/worktrees.py<br/>git 写面（S7）"]
    RUN["runner.py<br/>原生 runtime 组合根（A01）"]
    RSP["run_spec.py<br/>kernel⇄runtime 接缝（A01）"]
    DM["domain/models.py<br/>实体与纯派生"]
    LOG["logging.py<br/>日志轮转 + 脱敏（S19）"]
    DOC["diagnostics.py<br/>doctor 自检（S19）"]
    RSV["repo_service.py<br/>仓库读服务（V01）"]
    STR["storage/repo_bindings.py<br/>repos 远端列（V01）"]
    DMR["domain/repos.py<br/>仓库域词汇（V01）"]
    SCH["scheduler/runs.py<br/>单进程 run 调度（R08）"]
    RQ["storage/run_queue.py<br/>runs 队列 SQL（R08）"]

    CLI -->|"函数内 import<br/>(懒加载)"| SRV
    CLI -->|"函数内 import"| PA
    SRV --> APP
    SRV --> GW
    SRV --> PA
    APP --> GW
    APP --> PA
    APP --> AS
    APP -->|"构造 store/service<br/>并注入 Providers"| RS
    APP -->|"构造 RepoStore"| DB
    GW --> FR
    RS -->|"API 侧向下到 L1"| FR
    RS --> DB
    RS --> GO
    RS --> DM
    BT --> DB
    BT --> PA
    BT --> DM
    BT --> FR
    APP -->|"构造 WorktreeService"| WT
    WT --> DB
    WT --> GO
    WT --> DM
    WT --> FR
    WT --> GW2
    APP -->|"构造 AgentsService"| AGT
    AGT --> RUN
    AGT --> FR
    APP -->|"构造 Orchestrator<br/>并注入 WorktreeService"| ORC
    APP -->|"构造 NativeSessionFactory<br/>并注入 Orchestrator"| RUN
    RUN --> RSP
    ORC -->|"RunSpec → AgentSession"| RSP
    ORC --> DB
    ORC --> DM
    ORC --> FR
    APP -->|"构造 CandidateService<br/>注入 CandidateMaker"| CAN
    CAN --> DB
    CAN --> GW2
    CAN --> DM
    CAN --> FR
    DB --> PA
    DB --> DM
    PA -.->|"函数内 import<br/>(版本号)"| CLI
    CLI -->|"函数内 import<br/>(懒加载)"| DOC
    DOC --> PA
    DOC --> DB
    DOC --> GO
    DOC --> RUN
    DOC --> LOG
    SRV --> LOG
    RSV --> STR
    STR --> DB
    STR --> DM
    STR --> DMR
    RSV --> GO
    RSV --> DM
    RSV --> DMR
    RSV -->|"本地适配器<br/>GitHub 服务面"| REM["remote/（PRP）"]
    RST["storage/run_store.py<br/>运行时持久化（R06）"]
    RTS["runtime/{store,transcript,<br/>compaction,session}.py（R06 纯）"]
    RST -->|"复用连接/迁移"| DB
    RST -->|"状态根下 transcripts/"| PA
    RST -->|"seam 值对象 + 事件编解码"| RTS
    SCH --> RQ
    RQ --> DB
    RQ --> DM
    SCH -->|"仅类型：RunOrigin"| RT["runtime/contract.py<br/>RunRequest 类型（R01）"]
```

| 边 | 为什么存在 | 能不能删 |
|---|---|---|
| `CLI → server`（函数内） | 让 `--help` / `version` 不必加载 fastapi/uvicorn | **别删**：删了 `version` 子命令会变慢并引入可选依赖 |
| `CLI → paths`（函数内） | 捕获 `KernelBootError` | 同上 |
| `server → app` | 起 uvicorn 要 app | 否 |
| `server → gateway` | 要 `GATEWAY_PATH` 常量 | 否 |
| `server → paths` | 所有文件操作 | 否 |
| `app → gateway` | 挂载网关 | 否 |
| `app → paths` | `state_root()` 渲染页面 | 否 |
| `app → assets` | 渲染页面 | 否 |
| `gateway → frames` | 帧编解码 | 否 |
| `CLI → diagnostics`（S19，函数内） | 同 `serve`：`version` / `--help` 不该为 doctor 加载 sqlite3 / socket / gitops | **别删** |
| `diagnostics → paths` / `db` / `gitops`（S19） | 九项检查各自要读的那一层（只读） | 否 |
| `diagnostics → runner`（A01） | `agent` 检查读 `ProviderConfig.from_env()`（不联网、不起进程） | 否 |
| `diagnostics → logging`（S19） | 写 `logs/doctor.log` 的那一行 | 否 |
| `server → logging`（S19） | 轮转文件 handler 与脱敏 formatter | 否 |
| `repo_service → storage/repo_bindings`（V01） | 落库/读回 `repos` 的远端列（基础身份仍走 `RepoStore`） | 否 |
| `repo_service → gitops`（V01） | 绑定时的根校正/默认分支、本地读前的 `is_usable_repo`（T25） | 否 |
| `repo_service → domain/models + domain/repos`（V01） | `Repo` 实体、`repo_id`、`remote_kind`/`review_policy` 词汇 | 否 |
| `repo_service → remote`（V01） | 本地适配器（G06）与 G02 `open_github_service`；**读操作全部转发，不自己实现** | 否 |
| `storage/repo_bindings → db + domain`（V01） | 复用 `RepoStore` 的基础身份写入 + 纯词汇/`BoundRepo` | 否 |
| `worktree_provider → gitops/repo + gitops/worktrees`（V02） | 复用 `git_env`/`git_executable`/异常族与 `add/remove/prune/list`——环境与写面事实源只许一份 | 否 |
| `storage/worktree_store → gitops/worktree_provider`（V02） | **同层 peer 的唯一例外**：store 实现 provider 的 `WorktreeStateStore` Protocol、返回 `WorktreeRecord`；gitops 永不反向 import storage | 否 |
| `workstream_service → domain/workstreams + storage 层 + gitops 只读`（V03） | L3 只向下：分支策略/状态机在纯 domain，行经注入的 `WorkstreamStateStore`，git 只经 `gitops/repo.py` 的只读外壳（`resolve_commit` / `merge-base --is-ancestor`）；**不 import api/web**（D04b 才接帧） | 否 |
| `storage/workstream_store → domain/workstreams`（V03） | 下行边（不是 peer）：store 实现的是 L0 纯 Protocol，返回 `WorkstreamRecord`。V02 那条 `storage → gitops` 例外因此**没有**在 V03 重演 | 否 |
| `workstream_service ⇒ WorkstreamStateStore / RepoFactsSource / WorktreeLeaseSource`（V03，注入） | store、repo 读面与 V02 的租约查询全部由构造注入：service 既不 import `storage/worktree_store.py`，也不复制 V02 的租约规则 | — |
| `worktree_service → domain + V02 值类型 + V03 服务 + gitops/{repo,worktrees}`（V07） | L3 只向下：分支/base 由 V03 装配（`acquire_request`）、行与租约由 V02 写、git 读写只经 `gitops`（写只有 `checkout_branch` 这一条，用于两次就地搬家）；**不 import api/web**，也不自己起子进程（`subprocess` 在 `LAYERS` 里对它禁止）。`worktree_service → workstream_service` 是**同层服务**的组合（不是 handler），方向单一、无环 | 否 |
| `worktree_service → storage/workspace_store + storage/paths`（V09） | 指针/移动史/授权的写入口与记忆目录的路径派生。两者都是 **L0 下行边**（不是 peer 例外）：`WorkspaceStore` 是注入的构造参数，service 不 import provider 实现；`bot_repo_memory_dir_for_id` 只是路径事实源 | 否 |
| `storage/workspace_store → domain/workspaces + db`（V09） | 下行边：store 用 `domain/workspaces.effective_permission` 与移动闭集，不自己排第二份阶梯；DDL 在 `db.py`，这里只做三张表的读写 | 否 |
| `api/workspace_rpc → worktree_service + storage/db + domain`（V09） | L3 handler 的常规下行边：服务的错误码与值类型、Bot 行的阶梯、帧参数校验；**不 import 同层 handler / gitops / 框架** | 否 |
| `runs/orchestrator ⇒ workspace resolver`（V09，注入） | chat 与任务两个组合根都**不** import 移动服务：它们拿到的是 `(botId, ladder[, runId]) → WorkspaceSelection` 的可调用注入（app 装配），所以 L3 之间没有新边 | — |
| `worktree_provider ⇒ WorktreeStateStore`（V02，注入） | provider 不 import storage：store 由构造注入（与 R01/R03 的 provider/executor 注入同款） | — |
| `submission_service → domain/submissions + storage 层 + gitops`（V04） | L3 只向下：状态机/上限/受保护路径/策略求值在纯 domain，行经注入的 `SubmissionStateStore`，git 读经 `gitops/repo.py`、**写只经 `gitops/worktrees.squash_branch`**；**不 import api/web**（D04b 才接帧） | 否 |
| `storage/submission_store → domain/submissions + domain/state`（V04） | 下行边：store 实现 L0 纯 Protocol 并复用 D04a 的两个评审闭集判定（不自造第二份词汇） | 否 |
| `submission_service ⇒ SubmissionStateStore / WorkstreamFactsSource / WorktreeFactsSource / RepoFactsSource / RepoPolicySource / ReviewerSource`（V04，注入） | store、V03 的工作流读面、V02 的 worktree 读面、V01 的 repo/policy 读面与维护者名册全部由构造注入；service 不 import 任何 store 模块，也不自己猜 reviewer | — |
| `integration_service → domain/integration + storage 层 + gitops`（V05） | L3 只向下：八条 gate 在纯 domain，行经注入的 `IntegrationStateStore`，git 读经 `gitops/repo.py`、**写只经 `gitops/branch_advance.py`**（CAS + read-tree），V02 的 `release` 经注入的 seam（不 import provider 实现）；**不 import api/web** | 否 |
| `storage/integration_store → domain/integration`（V05） | 下行边：store 实现 L0 纯 Protocol 并返回 `IntegrationRecord`，没有 V02 那条 peer 例外 | 否 |
| `integration_service ⇒ IntegrationStateStore / SubmissionFactsSource / WorkstreamFactsSource / RepoFactsSource / RepoPolicySource / WorktreeReleaseSource`（V05，注入） | 六个读/写面全部由构造注入：service 不 import 任何 store 模块，不自己猜 protected paths，也不自己实现 release | — |
| `integration_service → submission_service` | **不存在**：V05 组合 store 而不调用 V04 的服务（V04 的 `merged` 仍只有这里能到达） | — |
| `gitops/branch_advance ← integration_service`（V05） | 唯一的调用方；它不认识 domain/storage（`LAYERS` 里对这三层禁止），只认 `git_env`/异常族 | 否 |
| `sync_service → domain/sync + gitops/{repo,sync} + domain 词汇`（V06） | L3 只向下：状态/文案/结果值在纯 domain，git 读经 `gitops/repo.py`、**网络只经 `gitops/sync.py`**（argv 在那里拼，凭证只以子进程环境进来）；**不 import api/web**（D04b 才接帧），也**不 import `postel_studio.remote.*`**（凭证由注入的 `RemoteAuthSource` 提供） | 否 |
| `sync_service ⇒ RepoFactsSource / RepoPolicySource / WorkstreamFactsSource / RemoteAuthSource`（V06，注入） | 仓库行、V01 binding、V03 workstream 与 G02 凭证全部由构造注入：service 不 import 任何 store/service 模块，也不自己读 vault | — |
| `gitops/sync.py → domain/sync + gitops/repo`（V06） | 复用 `HEADS_PREFIX`/`TRACKING_PREFIX` 与 `run_git`/`git_env`/`git_executable`/异常族——环境与「怎么起 git」只有一份事实源 | 否 |
| `remote/github/git_credentials → remote/errors`（V06） | 只 import G01 的 7 类错误值来分类失败；**不** import `service.py`（那会成环，靠两个 Protocol 结构对接），也**不** import `urllib`（URL 解析在本文件里只有 `scheme://[user@]host/path` 这一种语法） | 否 |
| `remote/github/service → git_credentials`（V06，函数内） | `git_credential()` 用 `header_env` 造三元组；函数内 import 是为了避开与上面那条边组成的**加载期环** | **别删**：改成模块级 import 会在 `open_github_service` 时就 ImportError |
| `storage/run_store → db + paths`（R06） | 复用 `open_state_db` 的连接/迁移（**不加 schema**）+ 状态根下的 transcript 目录 | 否 |
| `storage/run_store → runtime/{store,events,contract,transcript}`（R06） | seam 的冻结值对象、事件编解码与 JSONL 编解码；runtime **不**反向 import storage | 否 |
| `runtime/{store,transcript,compaction,session} → runtime 纯模块`（R06） | 只依赖契约/事件/loop 常量与彼此；IO 全部走注入的 `RunStore` | 否 |
| `paths → __version__`（函数内） | 锁文件要写版本号 | **别删**：版本号只允许一个事实源（包根） |
| `app → repository`（S3） | 构造 `RepositoryService` 注入网关 | 否 |
| `app → db`（S3） | 构造 `RepoStore`（`state.db` 在状态根） | 否 |
| `repository → db`（S3） | 落库 | 否 |
| `repository → gitops`（S3） | 探测仓库 | 否 |
| `repository → domain`（S3） | `Repo` 与 `repo_id` | 否 |
| `repository → frames`（S3） | 抛 `FrameError`（纯数据错误类型） | 否 |
| `db → paths`（S3） | 取 `state.db` 路径（唯一事实源） | 否 |
| `db → domain`（S3） | 行 ↔ `Repo` / `Bot` | 否 |
| `app → bots`（S6） | 构造 `BotStore` + `BotService` 注入网关 | 否 |
| `bots → db`（S6） | `BotStore` 读写 `bots` 表 | 否 |
| `bots → paths`（S6） | 记忆空间（`ensure_memory_space` / `read_charter`）、`memoryPath` | 否 |
| `bots → domain`（S6） | `Bot` / `bot_id` / 权限默认值 | 否 |
| `bots → frames`（S6） | 抛 `FrameError`（与 repository 同款） | 否 |
| `app → worktrees`（S7） | 构造 `WorktreeService` 注入网关 | 否 |
| `worktrees → db`（S7） | 两个 store：`repoId` 存不存在、`botId` 属不属于这个仓库 | 否 |
| `worktrees → gitops`（S7） | `is_usable_repo`（T25）+ 写面 `add/remove/prune` | 否 |
| `worktrees → domain`（S7） | `bot_id` / `bot_name_ok` / `ref_name_ok` | 否 |
| `worktrees → frames`（S7） | 抛 `FrameError` | 否 |
| `gitops/worktrees → gitops/repo`（S7） | 复用 `git_env` / `git_executable` / 三个异常（**环境只许一份**） | 否 |
| `app → agents`（S9） | 构造 `AgentsService(config)` 注入网关（A01：配置来自 `runner.ProviderConfig`） | 否 |
| `app → runner`（A01） | 构造 `NativeSessionFactory`（provider/凭据/策略/审计的装配点） | 否 |
| `agents → runner`（A01） | 读 `ProviderConfig` 与能力位（不握手、不联网） | 否 |
| `runner → run_spec` / `runtime` / `runtime.tools` / `runtime.openai_chat`（A01） | 构造一次 run 的 provider、registry、gate、park、audit，并把事件流折成 `RunOutcome` | 否 |
| `runner → domain/state`（A01） | D04a `provider_for_new_run`（`acp-legacy` 读时映射） | 否 |
| `runner → domain/providers`（D08） | `ProviderResolver` 的值类型（`ResolvedProvider` / `ProviderAvailability` / `ProviderUnavailableError`）；解析器本身由 app 注入，runner 不认识 store | 否 |
| `provider_service → storage.db + security.vault + domain.providers + runner.ProviderConfig`（D08，L2） | 注册表编排：`ProviderStore` 读写、vault 密钥状态、`GET /models` 探针、Bot → 默认 → 环境解析 | 否 |
| `app → provider_service`（D08） | 构造 `ProviderService`（同一 vault 目录、同一 settings 文件），注入 `NativeSessionFactory` / `NativeRunFactory` / `RunsService` / `AgentsService` | 否 |
| `app → api/provider_rpc`（D08） | 八个 `provider.*` 帧的薄 handler，经 `Providers` 注入网关 | 否 |
| `api/runs → runner.ProviderResolver`（D08） | `_spec_for` 的早失败走同一解析器（会话路径与任务路径同序） | 否 |
| `runner → storage/paths`（A01） | 追加既有 `audit.jsonl` 行（`source="runtime"`） | 否 |
| `app → native_runs`（U02） | 构造 `NativeRunFactory`（`provider_factory` + 共享的 `InMemoryApprovalPark`），只在没有人注入 `run_factory` 时生效：它是 D04 的 U-D04-2 缺口，见 [U02 规格 §9](../design/issues/U02-chat.md) | 这是**向上**的一条边（L3 → L2 组合根），在 `scripts/gate-layers.py` 的 `api/native_runs.py` 条目里登记了理由 |
| `agents → frames`（S9） | 抛 `FrameError`（与 repository / bots / worktrees 同款） | 否 |
| `app → orchestrator`（S10） | 构造 `Orchestrator`（TaskStore/LeaseStore/EventHub + `WorktreeService` + A01 的 `SessionFactory` 注入） | 否 |
| `orchestrator → db`（S10） | `TaskStore` / `LeaseStore` / `BotStore` 读写 | 否 |
| `orchestrator → run_spec`（A01） | 构造 `RunSpec`、调 `AgentSession.prompt()`；不认识 provider/ACP | 否 |
| `orchestrator → domain`（S10） | `Task` / `WorktreeLease` / `ulid` / `prompt_ok` / 状态机 / `permission_covers` | 否 |
| `orchestrator → frames`（S10） | 抛 `FrameError`（同款） | 否 |
| `security/__init__ → security.{redact,vault}`（G02） | 包公开面 re-export | 否 |
| `markers/* → 标准库/同包`（G05，L0 纯） | 标记方言、序列化、解析、信任判定、三态渲染；五个纯文件不认识其它 `postel_studio` 包 | 否 |
| `markers/store.py → storage.db`（G05，L1） | 唯一的存储边界：读 `remote_comment_refs` 的 trust 位与 `bots` 的墓碑身份；写 ref 一行 | 否 |
| **`markers → remote/api/web/...`** | **不存在，也不许有**（G05 D1）：标记是应用域契约；PRP 的正文必须保持逐字节透明（G01/G02/G04） | — |
| `scheduler → storage/run_queue + domain/state`（R08） | run 生命周期编排（claim/cancel/恢复/恢复）；SQL 全在 `storage/run_queue.py` | 否 |
| `storage/run_queue → storage/db + storage/paths + domain/models`（R08） | 复用 `open_state_db`、状态库路径、ULID；`runs` 的唯一写入口 | 否 |
| `scheduler → runtime.contract`（R08） | 只取 `RunOrigin` 类型；`abort`/派发器由组合根注入，不 import loop/approvals 实现 | 否 |
| `remote/github/errors → remote.errors + security.redact`（G02） | 7 类错误 + 边界脱敏；adapter 与 OAuth 共用 | 否 |
| `security/redact → 无`（L0 叶子） | 纯 `re`：**允许**被任何层向下 import，它自己不 import 任何 `postel_studio` 包 | — |
| `remote/github/{errors,service} → security.redact.redact_url`（C05） | 错误详情与 service 边界走 URL 规则；`service` 还有第二个漏斗，不依赖内层是否已擦 | 否 |
| `sync_service → security.redact.redact_url`（C05） | `scrub_remote_url` 变成委托（唯一实现），`_Channel.__repr__` 也擦 URL | 否 |
| `remote/github/git_credentials → security.redact.strip_url_userinfo`（C05） | `http_scope` 的 userinfo 丢弃是共享规则，不是第二份 | 否 |
| `logging → security.redact.strip_url_userinfo`（C05） | 日志行的 URL userinfo 走共享实现；**不**换整个 `redact`（40-hex 会误伤 sha） | 否 |
| `diagnostics / domain/protocol / api/repository → security.redact.redact_url`（C05） | 三个出口：doctor 的 base URL、两个 repo 载荷的 `originUrl` | 否 |
| `api/errors → security.redact.redact_url`（C08） | 帧 `message` 的最后一道：userinfo 丢掉 + 查询参数凭据；**不**替换该模块的路径/堆栈规则（两道各守一类，见 [errors](03-modules/errors.md) 与 06 T86） | 否 |
| `remote/github/adapter → remote.{adapter,errors,pagination,types}`（G02） | PRP 类型、错误、cursor 契约 | 否 |
| `remote/github/adapter → remote/github.{transport,errors}`（G02） | `Transport` 注入 + 共享状态映射；**不** import `urllib` | 否 |
| `remote/github/oauth → remote/github.{transport,errors}`（G02） | OAuth HTTP 走同一个 transport / 同一个状态映射 | 否 |
| `remote/github/account → security.vault`（G02） | 复用 `write_atomic_private`（0600 原子写） | 否 |
| `remote/github/adapter → remote/github.retry`（G04） | 写面只读 `RetryPolicy` 的算术（次数/退避）；retry 不反向 import adapter | 否 |
| `remote/github/service → remote/github.retry`（G04） | 构造 adapter 时注入策略（以及记录 sleep 的测试替身） | 否 |
| `remote/github/service → security.vault + remote/github/* + storage.paths`（G02） | 门面：vault、OAuth、账户状态、adapter、默认工厂 | 否 |
| **`remote/github/adapter → urllib/socket/http`** | **不存在，也不许有**（D1）：网络只在 transport/oauth，adapter 用注入的 `Transport` | — |
| **`security/vault → 任何 postel_studio 包`** | **不存在，也不许有**：它连状态根都不知道，目录由调用方传 | — |
| **`orchestrator → worktrees`** | **不存在，也不许有**（D13）：只持有 `WorktreeAcquirer` Protocol，实例由 `app` 注入 | — |
| **`gateway → repository`** | **不存在，也不许有**：网关只收到 `Providers` 里的两个函数 | — |

### 2.0 S3 的分层要点：`repository` 在 L3，但它不认识 fastapi

`api/repository.py` 与 `gateway` / `app` 同层（L3），但**只向下**依赖 `frames` / `db` /
`gitops` / `domain`，**不 import fastapi**。它连"帧"也只用 `frames.FrameError` 这个纯数据类型。
方向是：`app → repository`（装配），`gateway → Providers → repository.bind`（注入的函数）。
**`gateway` 不 import `repository`**，与 S2 那条 `gateway ∦ app` 是同一套理由。

### 2.1 两处「函数内 import」的理由**不同**，不要混为一谈

这是最容易搞错的地方，S2 审核时踩过一次：

| 位置 | 理由 | 是否伪善 |
|---|---|---|
| `__init__.py:53` | **懒加载**：CLI 的 `version`/`--help` 不想拖起 fastapi | 正当 |
| `paths.py:229` | **避免重复定义版本号**：`__version__` 只在包根定义一次；模块级 import 会成环（包根 → server → app → ... → paths） | 正当 |
| ~~`gateway.py:90`~~ | ~~「避免 import 环」~~ S2 初版。**环是真的，但不该绕开**：用 `Providers` 注入消除 | **已修**（R3） |

**判断标准**：函数内 import 只有在「为了性能/懒加载」或「为了单一事实源」时才正当。
**为了绕开循环依赖不正当**——循环依赖说明分层错了，应该改结构（S2 就是这么修的）。

**D04 加了八个源文件**：`domain/protocol.py`（L0 纯协议词汇）、`api/protocol_store.py`（D04
状态绑定，L0 形状但住在 `api/`——U-D04-1：R06 会搬进 `storage/`，只写 D04 拥有的表）、
`api/protocol_payload.py` / `api/protocol_errors.py`（纯/近纯小工具）、以及四个 L3 handler：
`api/protocol_rpc.py` / `api/runs.py` / `api/repo_rpc.py` / `api/remote_rpc.py`。handler 的纪律
与既有 `api/*` 相同：只向下、不反向 import `app`/`gateway`/`server`、不碰 `web`、不 import 同层
其它 handler；`runs.py` 是唯一允许 import `runtime/` 的 handler（run 编排就是它）。八个模块全部
在 `scripts/gate-layers.py` 登记。

**U26 加了一个 L3 handler**：`api/bundle.py`（`BundleService`：`bundle.export` /
`bundle.import.inspect` / `bundle.import`）。它只向下依赖 `storage.backup`（D05 的
`create_backup` / `verify_backup` / `safe_payload_path`）、`storage.paths`（权限/原子写）、
`domain.protocol` 的参数校验与 `api.frames` 的纯错误类型；**不**反向 import
`api/app` / `gateway` / `server` / 同层 handler / `web` / `orchestrator` / `gitops`，也不起
子进程或直接开网络（登记在 `scripts/layer_tables/l3_protocol.py` 的 `"api/bundle.py"`）。
它写包文件与自己选的状态根旁暂存目录，**不碰运行中的 `state.db`**——换入仍只经既有
`storage.backup.restore_backup` 的 CLI 路径。

## 3. 同层 import 的唯一例外

`api/app.py` 与 `api/gateway.py` 是同层，但 `app` 必须 import `gateway`（挂载网关）。
为了不让反向也成立（那会成环），**`gateway` 不 import `app`**，而是由 `app` 把 `health`
作为 `Providers` 注入：

```python
# app.py:128
gateway.install(app, ws_path, tickets, gateway.Providers(health=health))
```

**新代码若要跨同层调用，用同样的注入方式，不要反向 import。**

## 4. 可执行检查

规则不落成检查就会腐烂——**S4.5 起它不再是文档片段，已经进门禁**：`scripts/gate-layers.py`
（`bash scripts/check.sh layers`，CI 也跑）把下表编码成机器可查的规则。

| 模块 | 不许 import |
|---|---|
| `storage/paths.py`、`storage/db.py` | `api` / `web` / `gitops` |
| `domain/models.py` | `api` / `web` / `gitops` / `storage` |
| `gitops/repo.py` | `api` / `web` / `storage` / `domain` |
| `run_spec.py`（A01，L1 纯接缝） | `api` / `web` / `storage` / `gitops` / `orchestrator` / `candidates` / `diagnostics` + 框架 / 子进程 / `sqlite3` / 网络栈（与 runtime 纯文件共用 `_RUNTIME_PURE_FORBIDDEN`） |
| `domain/providers.py`（D08，L0） | `api` / `web` / `storage` / `security` / `runtime` / `remote` / `gitops` / `agent` + `sqlite3` / `socket` / `http` / `urllib.request` / `urllib.error`；**允许** `urllib.parse`（纯解析） |
| `provider_service.py`（D08，L2） | `api` / `web` / `orchestrator` / `candidates` / `diagnostics` / `gitops` / `remote` / `agent` + 框架——被 app 装配；网络只到 `urllib.request` 的 `/models` |
| `api/provider_rpc.py`（D08，L3） | `app` / `gateway` / `server` / `repository` / 同层 handler / `web` / `orchestrator` / `candidates` / `gitops` + 框架 |
| `runner.py`（A01，L2 组合根） | `api` / `web` / `orchestrator` / `candidates` / `diagnostics` + 框架——被 `api/app.py` 装配，反向即环；**允许** `runtime`（含 `openai_chat`/`tools`）、`domain.state`、`storage.paths` |
| `api/frames.py`（L1，纯数据变换） | 上面全部 + `fastapi` / `starlette` / `uvicorn` / `websockets` / `subprocess` / `sqlite3` |
| `api/errors.py`（S18，L1） | 任何上层（`app` / `gateway` / handler / `web` / `storage` / `gitops` / `domain`）与框架——页面靠 `render_index` 注入拿表；**允许**向下 import `security.redact.redact_url`（C08：帧 message 的 URL 规则） |
| `logging.py`（S19，L0） | 任何包内模块（含 `diagnostics`）：它不知道状态根在哪，目录由调用方传 |
| `runtime/*.py`（R01–R03/R05，L0 纯契约/接缝/loop/审批） | `api` / `web` / `storage` / `gitops` / `agent` / `orchestrator` / `candidates` / `diagnostics` + `fastapi` / `starlette` / `uvicorn` / `subprocess` / `sqlite3`（9 个纯文件共用 `_RUNTIME_PURE_FORBIDDEN`，其中还禁 `socket/ssl/http/urllib/...` 与 `openai_chat`；`runtime/openai_chat.py` 单独登记为唯一允许网络的例外；`runtime/approvals.py` 也在纯文件里——解析器/store 都注入） |
| `runtime/tools/*.py`（R04，L0，第二个显式 IO 边界；`workspace.py` 另提供 R05 的 `approval_path_resolver` 接线助手） | 上层（`api`/`web`/`storage`/`gitops`/`agent`/`orchestrator`/`candidates`/`diagnostics`/`memory`/`remote`/`security`）+ 框架 + `sqlite3` + **整条网络栈**（`socket`/`ssl`/`http`/`urllib`/`httpx`/`requests`/`aiohttp`/`websockets`）+ `openai_chat`；**允许** `pathlib`/`os`/`subprocess`/`tempfile`（`schema.py` 例外：用 `_RUNTIME_TOOLS_PURE_FORBIDDEN`，连 `pathlib`/`os`/`subprocess`/`tempfile` 都不许碰） |
| `diagnostics.py`（S19，CLI 面） | `api`（全部）/ `web` / `orchestrator` / `candidates` + 框架——CLI 不许复用 handler 的判定 |
| `api/server.py`（L2） | `repository` / `web` / `storage.db` |
| `api/app.py` | `api/server.py`（反向会成环） |
| `api/gateway.py` | `api/app.py`（T14：能力靠 `Providers` 注入）/ `api/server.py` / `repository` / `web` / `storage` / `gitops` / `domain` |
| `api/repository.py` | `app` / `gateway` / `server` / `web` / `fastapi` / `starlette` / `uvicorn` |
| `api/bots.py`（S6，L3） | `web`（被 app 装配、被 gateway 注入调用；碰页面就是反向） |
| `api/agents.py`（S9/A01，L3） | `web` + 同层其它 handler（`app` / `gateway` / `server` / `repository` / `bots` / `worktrees`） |
| `candidates.py`（S11，L3） | `web` + 同层**全部** handler（含 `orchestrator`）——`CandidateMaker` Protocol 注入（D13） |
| `orchestrator.py`（S10，L3） | `web` + 同层**全部** handler（`app` / `gateway` / `server` / `repository` / `bots` / `worktrees` / `agents`）——`WorktreeService` 靠 `WorktreeAcquirer` Protocol 注入（D13） |
| `scheduler/*.py`（R08，L1 策略层） | `api` / `web` / `gitops` / `agent` / `orchestrator` / `candidates` / `diagnostics` / `memory` / `remote` / `security` + `sqlite3` / `subprocess`——SQL 只在 `storage/run_queue.py`（`_SCHEDULER_FORBIDDEN`）；`tests/test_scheduler_purity.py` 还禁止策略层出现 SQL 关键字 |
| `storage/run_queue.py`（R08，L0，`runs` 唯一写入口） | `api` / `web` / `gitops` / `runtime` / `agent` / `orchestrator` / `candidates` / `diagnostics` / `memory` / `remote` / `security` + `subprocess`（`_RUN_QUEUE_FORBIDDEN`） |
| `remote/types.py`、`remote/errors.py`（G01，L0） | **任何** `postel_studio` 包（含 remote 自己）+ 框架 + IO 模块——纯数据才能被一行断言验证 |
| `remote/pagination.py`、`remote/adapter.py`、`remote/fake.py`（G01，L0/L1） | `postel_studio` 的其它包（`api` / `web` / `storage` / `gitops` / `domain` / `agent` / …）+ 框架 + IO 模块；只许向下依赖 `remote.{types,errors,pagination}` |
| `security/redact.py`（G02，L0） | **任何** `postel_studio` 包 + 框架 + `subprocess`/`sqlite3`/`socket`/`pathlib`/`os`/`io`——纯正则才能被一行断言验证 |
| `security/vault.py`（G02，L0） | **任何** `postel_studio` 包 + 框架 + `subprocess`/`sqlite3`/`socket`/`http`/`urllib`——本地加密存储不该顺带拉起网络栈 |
| `security/__init__.py`（G02） | `api` / `web` / `storage` / `gitops` / `domain` / `agent` / `remote` / `runtime` + 框架 |
| `remote/github/transport.py`（G02） | **任何** `postel_studio` 包 + 框架 + `subprocess`/`sqlite3`——唯一的 stdlib HTTP 外壳 |
| `remote/github/{adapter,errors,account}.py`（G02，L1/L0） | GitHub 包以外的上层 + 框架 + `subprocess`/`sqlite3` + `urllib`/`socket`/`http`/`ssl`——网络只许在 transport/oauth |
| `remote/github/retry.py`（G04，L0） | **任何** `postel_studio` 包 + 框架 + `subprocess`/`sqlite3` + `socket`/`urllib`/`http`/`ssl`/`pathlib`/`os`/`io`——重试算术不碰时钟、网络与文件；sleep/rand 由 adapter 注入 |
| `remote/github/oauth.py`（G02，L0） | `api` / `web` / `storage` / `gitops` / `domain` / `agent` / `orchestrator` / … + 框架；允许 `http.server`/`urllib`（loopback 回调是它的职责） |
| `remote/github/service.py`（G02，L2） | `api` / `web` / `gitops` / `domain` / `agent` / … + `storage.db` + 框架 + `urllib`/`socket`——只允许 `storage.paths`（默认工厂） |
| `remote/github/__init__.py`（G02） | `api` / `web` / `storage` / `gitops` / … + 框架 |
| `remote/local.py`（G06，L1-git） | 其它包 + 框架 + `sqlite3` + **网络模块**（`socket` / `ssl` / `urllib` / `http` / `httpx` / `requests` / `aiohttp`）；**允许** `subprocess` / `pathlib`（它就是本地 git 子进程边界）+ `remote.{types,errors,pagination,adapter}` |
| `domain/repos.py`（V01，L0） | `api` / `web` / `gitops` / `storage` / `remote`——与 `models.py` 同款纯词汇 |
| `storage/repo_bindings.py`（V01，L0） | `api` / `web` / `gitops` / `remote` / `agent` / `runtime` / `orchestrator` / `candidates` / `diagnostics` + `subprocess` |
| `gitops/worktree_provider.py`（V02，L0） | `api` / `web` / `storage` / `domain` / `remote` + 整条网络栈（`socket`/`ssl`/`urllib`/`http`/`httpx`/`requests`/`aiohttp`）——无网络是门禁可查的边，不是口号 |
| `gitops/branch_advance.py`（V05，L0） | `api` / `web` / `storage` / `domain` / `remote` + 网络栈（`socket`/`ssl`/`urllib`/`http`/`httpx`/`requests`/`aiohttp`）——它只跑四条本地 git 命令，转发网络不是它的能力 |
| `domain/integration.py`（V05，L0） | `api` / `web` / `storage` / `remote` + `subprocess` / `sqlite3`（纯 gate 求值；`gitops` 只允许值模块，因为它要 import V04 的匹配器而非 git） |
| `storage/integration_store.py`（V05，L0） | `api` / `web` / `gitops` / `remote` + `subprocess` / `socket`（SQLite + 纯 domain） |
| `integration_service.py`（V05，L3） | `api` / `web` / `runtime` / `orchestrator` / `candidates` / `diagnostics` + 框架 / `subprocess` / `sqlite3` / `socket`（与 `submission_service.py` 同一款） |
| `storage/workspace_store.py`（V09，L0） | `api` / `web` / `gitops` / `remote` / `agent` / `runtime` / `orchestrator` / `candidates` / `diagnostics` + `subprocess` / `socket`——SQLite + 纯 domain（移动的 git 检查在 L3 的服务里） |
| `domain/workspaces.py`（V09，L0） | `api` / `web` / `gitops` / `storage` / `agent` / `remote`——与 `state.py` 同款纯词汇 |
| `api/workspace_rpc.py`（V09，L3） | `api`（同层 handler）/ `web` / `gitops` / `runtime` / `orchestrator` / `candidates` + 框架——只向下（domain/storage/service 值类型） |
| `storage/worktree_store.py`（V02，L0） | `api` / `web` / `gitops.repo` / `gitops.worktrees` / `remote` / `agent` / `runtime` / `orchestrator` + `subprocess` / `socket`——只允许 provider 的**值类型/Protocol**（见上） |
| `storage/run_store.py`（R06，L0，唯一 IO 实现） | `api` / `web` / `gitops` / `agent` / `orchestrator` / `candidates` / `diagnostics` / `remote` / `memory` / `security` + 框架 + `subprocess` + **整条网络栈**；**允许** `sqlite3`/`pathlib`/`os` 与纯 `runtime` 类型 |
| `runtime/{store,transcript,compaction,session}.py`（R06，L0 纯） | `api` / `web` / `storage` / `gitops` / `agent` / `orchestrator` / `candidates` / `diagnostics` + 框架 + `subprocess`/`sqlite3` + 网络栈 + `openai_chat`（与 R01–R03 共用 `_RUNTIME_PURE_FORBIDDEN`） |
| `repo_service.py`（V01，L3） | `api`（全部，含 `frames`——D04 才接帧）/ `web` / `runtime` / 同层编排 + 框架 + `subprocess` / `sqlite3` / `socket` / `urllib` / `http` |
| `markers/{tokens,serializer,parser,trust,render}.py`（G05，L0 纯） | **任何**其它 `postel_studio` 包 + 框架 + `subprocess`/`sqlite3` + 网络模块 + `pathlib`——composer 与渲染器都要 import 它，拉起 IO 就把纯契约变重 |
| `markers/store.py`（G05，L1） | `api`/`web`/`gitops`/`domain`/`agent`/`remote`/`runtime`/… + 框架 + 网络模块 + `subprocess`——只允许 D03 的两张表（`remote_comment_refs` / `bots`） |
| `web/assets.py`（L4） | `api`（被 app import，反向即环） |
| `web/assets/`、`web/walltime.py`（L4，C13/U07-S19） | `api`（反向即环）。允许：标准库、同包、**向下**的 `domain` 纯词汇——`assets/__init__.py` 读 `domain.protocol` 的四个偏好常量/闭集，让默认值与校验只有一份（U07-S19） |

两条比旧片段更严的地方：

1. **`import x` 与 `from x import y` 都查**，且 `from postel_studio.api import app` 会展开成
   `postel_studio.api.app` 再比对——只比对 `node.module` 会漏掉这条最常见的越界写法。
2. **新模块必须登记层**：`src/postel_studio/` 下新增任何 `.py` 而没在
   `scripts/gate-layers.py` 的 `LAYERS` 里登记，门禁直接失败（不登记 = 没有规则）。

**A01 的绊线**：被删除的 `agent/` 包仍留在各层的 forbidden 列表里（`_RUNTIME_FORBIDDEN` /
`_RUNNER_FORBIDDEN` 等）——「已经没有这个模块」和「不许把它 import 回来」是两件事，
`tests/test_a01_no_acp.py` 用 AST 断言后者。

**注意**：`paths → __version__` 那条是**故意允许**的（`__version__` 是包级常量而不是一层），
所以不在任何 forbiddin 列表里。

文档里的旧片段已退役（留着会被误当成"已经在跑"）。改层规则时改脚本，别改这里。

## 5. 未来会新增的层（S3+）

按 `docs/design/02-architecture.md` §2，后续会出现这些 Service。**它们各自成层，
且必须遵守「只能向下」**：

| 未来模块 | 归属层 | 会被谁调用 |
|---|---|---|
| ~~`git/`~~ → **已出现**：`gitops/`（S3） | L0（碰磁盘/子进程） | `api/repository.py` |
| ~~`store/`~~ → **已出现**：`storage/db.py`（S3，**有意不叫 `store/`**：`RepoStore` 是类名，包名会让"store 模块"和"store 对象"混淆） | L0 | `api/app.py`、`api/repository.py` |
| ~~后续 bot 表~~ → **已出现**（S6）：`bots` | `storage/db.py` 的 `_MIGRATIONS` v3 | `api/bots.py` |
| ~~后续 task/candidate 表~~ → **已出现**：`tasks` + `worktree_leases`（S10 v4）、`candidates`（S11 v5） | 加到 `storage/db.py` 的 `_MIGRATIONS` | `orchestrator.py` / `candidates.py` |
| ~~`agent/`（ACP 客户端、子进程）~~ → **出现过（S9）又删除（A01）**：`agent/acp_client.py` / `registry.py` / `gate.py` 已不在树里；kernel 改走 `run_spec`（L1 接缝）+ `runner`（L2 组合根）+ `runtime/` | — | — |
| `permission/`（纯函数判定） | L1（**无 IO**） | 执行前 |
| ~~`memory/`（charter 与上下文注入）~~ → **S6 拆成两处**：charter 文件 IO 在 `storage/paths.py`（L0）、编排在 `api/bots.py`（L3）。**S17 新增 `memory/inject.py`**（只读上下文装配：实时读 AGENTS.md/README.md/charter，不复制；冲突/预算判定）——与 S6 的「charter IO 在 paths」不冲突：paths 只管 charter 文件，inject 管仓库规范层的只读装配 | L0（只读 IO + 纯函数，禁 import api/web/gitops/agent） | `storage/paths.py`、`api/bots.py`、`orchestrator.py` |
| ~~`runtime/`~~ → **已出现（R01–R05）**：`events.py` 事件联合 + `contract.py` 请求/接口契约（含 R03 `tool_calls`）+ `providers.py` provider 接缝 + `registry.py` 模型表 + `fake.py` 假 provider + `stub.py` 确定性实现 + **`loop.py` 真实 turn loop（R03，R05 加 ask/park）** + `openai_chat.py` 唯一网络适配器 + **`tools/` 子包（R04，第二个显式 IO 边界）** + **`approvals.py`（R05 权限判定/parking/决策，纯）** | L0（纯数据 + 两条显式 IO 边界） | 测试与后续 runtime 切片（R06–R09）；由未来的 `app`/调度器注入 provider/executor/gate/park/store |
| ~~`security/`~~ → **已出现（G02）**：`redact.py`（纯脱敏）+ `vault.py`（AES-256-GCM，keyring/机器绑定 keyfile） | L0（本地文件 IO + crypto，无网络） | `remote/github/service.py`、将来的设置页 |
| 新的 `api/*.py` handler 模块 | L3 | app/gateway |

**关键约束（来自 05-security）**：`permission/` 必须是**纯函数、无 IO**，且判定发生在执行之前。
这意味着它**不能** import `agent/` 或 `git/`。若将来它需要读 Bot 权限，权限数据应作为参数传入。

## 6. 禁止事项

- **禁止** `web/` import 任何 `api/` 代码——页面只拿字符串，不知道后端结构。
- **禁止** `api/frames.py` import 任何框架（fastapi/starlette/uvicorn）。它是纯函数模块，
  这条保证了帧编解码的单元测试不需要起服务。
- **禁止** 让 `storage/paths.py` 判断进程存活或处理信号（那是 `api/server.py` 的职责）。
  这条是为了让 paths 的所有函数都能被安全地单元测试。
- **禁止**在 `gateway.dispatch()` 里写 `if agent == "<某产品>"` 这类具体 Agent 分支
  （04-task-breakdown §6 全局禁令）。A01 之后原生 runtime 只有一条 provider 实现，扩张
  provider 面改 `runner.SUPPORTED_PROVIDERS` + `build_provider`，不在网关里加 if。
- **禁止** `api/repository.py` import fastapi / starlette / uvicorn（S3 涉及文件表的要求）。
- **禁止** `api/bots.py` import `web`（S6 的 `LAYERS` 登记只有这一条禁令）：页面由 `app` 渲染，
  业务编排不产出任何面向用户的 HTML。
- **禁止** `domain/` 碰 IO（不 `open`、不 `subprocess`、不 `sqlite3`）：它无依赖才能被一行断言。
- **禁止** 在 `gitops/` 与 `remote/local.py` 之外再写 `subprocess.run([... "git" ...])`：内核侧的
  允许根（D4）只有 `gitops/` 一处实现；PRP 侧只有 `remote/local.py` 一处（G06 D1，且受
  `tests/test_bind.py::test_git_subprocess_shell_is_disabled` 的 AST 断言与子命令白名单约束）。
  新增第三处要同时改本表、`scripts/gate-layers.py` 与该守卫的白名单。
