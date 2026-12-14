# 03 · 模块索引

> 上游：[README.md](../README.md) · 相关：[02-layers](../02-layers.md)

按依赖方向从下往上读。

| 层 | 模块页 | 源文件 | 行数 | 一句话 |
|---|---|---|---|---|
| L0 | [entry](entry.md) | `src/postel_studio/__init__.py` | 160 | CLI 入口，解析 `serve` / `doctor` / `version` / `backup` / `restore` |
| L0 | [paths](paths.md) | `src/postel_studio/storage/paths.py` | 537 | 状态根、锁、原子写、权限、Bot 记忆空间（S6/D04a id 派生）、工作区目录（S7）、日志目录（S19）；C03 加 `owns_state_root()`（启动期回收的资格判据） |
| L0 | [domain](domain.md) | `src/postel_studio/domain/models.py` | 568 | `Repo` / `Bot` / `Task` 实体、origin 归一化、`repo_id`、权限阶梯、任务状态机与 ULID（S8/S10）（**无 IO**） |
| L0 | [submissions](submissions.md) | `src/postel_studio/domain/submissions.py` | 794 | V04：提交/评审轮次词汇（状态机、轮次上限）、评论闭集、受保护路径匹配、评审策略求值（**无 IO**） |
| L0 | [state](state.md) | `src/postel_studio/domain/state.py` | 396 | D04a：全局 Bot id / marker body / 写词汇表（review + permission）/ provider 读时映射（**无 IO**） |
| L0 | [gitops](gitops.md) | `src/postel_studio/gitops/repo.py` | 935 | git **只读**探测（子进程，含 S4 分支列表 + S5 diff + V04 的 `diff_paths`/`is_ancestor`） |
| L0 | [gitops](gitops.md) | `src/postel_studio/gitops/worktrees.py` | 350 | git **写**操作（S7）：`worktree add` / `remove` / `prune` + V04 `squash_branch`（`commit-tree` + CAS `update-ref`）+ V07 `checkout_branch`（占位分支换到工作流分支，见 V07 D4）——写面只有这一处 |
| L0 | [sync](sync.md) | `src/postel_studio/gitops/sync.py` | 400 | V06：**唯一**网络 git 面（`ls-remote` 探测 / `fetch` / `push --porcelain`），字面 argv + 无 force 旗标 + 凭证只进子进程环境 |
| L0 | [worktree-provider](worktree-provider.md) | `src/postel_studio/gitops/worktree_provider.py` | 1654 | V02：doc-19 工作区生命周期（acquire/release/reset、dirty/WIP、fix checkout 上限）+ 唯一 `reset --hard` 路径 |
| L0 | [workspace-store](workspace-store.md) | `src/postel_studio/storage/workspace_store.py` | 323 | V09：`workspaces` 指针 / `workspace_moves` 移动史 / `bot_repo_grants` 授权的唯一写边界（指针与移动史一个事务；授权 fail-closed；不改 `storage/db.py`） |
| L0 | [worktree-provider](worktree-provider.md) | `src/postel_studio/storage/worktree_store.py` | 507 | V02：`worktrees` 行的唯一写边界（租约耦合、一个 Bot 一条活跃租约、claim 幂等；不改 `storage/db.py`） |
| L0 | [workspaces](workspaces.md) | `src/postel_studio/domain/workspaces.py` | 116 | V09：workspace/worktree 拆分的纯词汇——`min(阶梯, 授权)`、移动闭集、`WorkspaceSelection`（**无 IO**） |
| L0 | [domain](domain.md) | `src/postel_studio/domain/permission.py` | 77 | S16：权限级别 → opencode 工具规则（纯函数，fail-closed）——⚠️ **A01 起无调用方**（原生真值表在 `runner.policy_for`） |
| L0 | [repo-service](repo-service.md) | `src/postel_studio/domain/repos.py` | 190 | V01：仓库域词汇（`remote_kind` / `review_policy`）+ `BoundRepo` 类型化结果 + 受保护路径默认值（**无 IO**） |
| L0 | [domain](domain.md) | `src/postel_studio/domain/repo_stats.py` | 326 | D07：`repo.stats` 的纯算术（git 走查输出 → 数字；窗口显式、缺省即缺失，**无 IO**） |
| L0 | [memory](memory.md) | `src/postel_studio/memory/inject.py` | 263 | S17：实时读取 AGENTS.md/README.md/charter 的分层上下文（只读，不复制）+ 冲突/预算判定 |
| L1 | [run-spec](run-spec.md) | `src/postel_studio/run_spec.py` | 164 | A01：kernel ⇄ 原生 runtime 的纯接缝（`RunSpec` / `RunOutcome` / `SessionFactory` Protocol；**无 IO**） |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/events.py` | 353 | R01：事件联合（17 个变体）+ `EVENT_TYPES` 封闭注册表 + JSON 编解码 |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/contract.py` | 172 | R01/R03：`RunRequest` 及请求内类型 + `Message.tool_calls`（additive）+ `AgentRuntime` Protocol（`run()` / `abort()`） |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/providers.py` | 250 | R01/R02：能力位 + 5 种归一 chunk + tool-call 组装 + `ModelProvider` Protocol |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/registry.py` | 183 | R02：配置声明的模型表（`ModelDescriptor` / `Cost` / `ProviderRegistry`，无网络无凭据） |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/fake.py` | 175 | R02：确定性 `FakeProvider`（脚本化 chunk 流 + 五种错误注入 + 能力诚实） |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/loop.py` | 1074 | R03/R05/R07：turn loop——streaming→事件、tool call 组装/审批/执行/回灌、finish/limit 映射、恰好一个终态 + 中断/重试/usage 记账（纯：依赖全部注入） |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/retry.py` | 127 | R07：重试算术——attempt 预算 + jittered exponential backoff + 可重试 provider 码（纯：sleep/rand 注入） |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/approvals.py` | 704 | R05：权限判定（never/auto/ask + 有序规则 + 路径/网络/危险命令类）+ ask parking 通道 + 可持久化决策/store 接缝（纯：解析器与 store 都注入） |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/openai_chat.py` | 604 | R02/R03：**唯一 IO 文件**——OpenAI Chat Completions SSE 适配器 + 错误归一 + assistant `tool_calls` 历史回放（stdlib HTTP） |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/stub.py` | 217 | R01：确定性 `StubRuntime`——契约的真实实现（事件脚本 + 协作式 abort） |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/tools/__init__.py` | 72 | R04：工具子包入口（**不被** `runtime/__init__.py` import）——第二个显式 IO 边界的门把手 |
| L0 | [sessions](sessions.md) | `src/postel_studio/runtime/store.py` | 672 | R06：持久化 seam——冻结值对象 + `RunStore` Protocol + 类型化失败 |
| L0 | [sessions](sessions.md) | `src/postel_studio/runtime/transcript.py` | 364 | R06：JSONL 行格式 + 容错读（撕裂尾行/坏行隔离）+ 事件→消息投影 |
| L0 | [sessions](sessions.md) | `src/postel_studio/runtime/compaction.py` | 422 | R06：确定性压缩规划（先截工具输出、旧轮次→有界摘要、如实报 `fits=False`） |
| L0 | [sessions](sessions.md) | `src/postel_studio/runtime/session.py` | 449 | R06：会话生命周期 + 记录 tee + checkpoint 续跑 |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/tools/types.py` | 126 | R04：工具共享值类型 + `AuditSink` 接缝 + 封闭错误 token 表 |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/tools/schema.py` | 216 | R04：**真正被执行的** JSON-Schema 子集（注册期拒绝不支持的 keyword，纯函数） |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/tools/workspace.py` | 143 | R04：worktree confinement（`..`/绝对/符号链接逃逸拒绝）+ 有上限读 + 原子写 |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/tools/process.py` | 144 | R04：**唯一进程外壳**——字面 argv、`shell=False`、Timer 超时、边读边卡字节、加固环境 |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/tools/fs.py` | 92 | R04：`fs.read`/`fs.write`/`fs.patch`（精确替换）handler |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/tools/exec.py` | 112 | R04：`exec.run` handler + 可执行文件 deny-list |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/tools/git.py` | 82 | R04：只读 `git.status`/`git.diff`（flag 钉死、`--` 分隔路径、无网络） |
| L0 | [runtime](runtime.md) | `src/postel_studio/runtime/tools/registry.py` | 423 | R04：`ToolRegistry`——描述符表、schema 校验、线程池执行、截断、每调用一条审计 |
| L0 | [scheduler](scheduler.md) | `src/postel_studio/storage/run_queue.py` | 532 | R08：`runs` 队列的唯一 SQL 写入口（事务 claim、CAS 迁移、重启恢复 + 原因审计、tombstone Bot 兜底；读 `bots.deleted_at`） |
| L1 | [scheduler](scheduler.md) | `src/postel_studio/scheduler/runs.py` | 639 | R08：单进程 run 调度策略（七状态机、claim/dispatch、per-M4 one-active-run-per-Bot 的 `BUSY`、restart→interrupted、cancel 委托 abort、resume 从 checkpoint；**不碰 SQLite**） |
| L1 | [scheduler](scheduler.md) | `src/postel_studio/scheduler/__init__.py` | 71 | R08：调度包公开面（只 re-export；不装配 store） |
| L0 | [remote](remote.md) | `src/postel_studio/remote/types.py` | 331 | G01：PRP 归一化类型（17 §2 的 13 个类型 + 4 个登记形状 + 7 个枚举，**无 IO**） |
| L0 | [remote](remote.md) | `src/postel_studio/remote/errors.py` | 139 | G01：7 类错误分类（封闭）+ 到 07 §1.3 的非单射投影 + `retry_after` 不变量 |
| L0 | [remote](remote.md) | `src/postel_studio/remote/pagination.py` | 135 | G01：不透明 cursor 编解码 + 查询绑定 + `page_of` 切片 |
| L1 | [remote](remote.md) | `src/postel_studio/remote/adapter.py` | 260 | G01：`RemoteAdapter` Protocol（13 读，含 1 个可选读 + 3 写）+ capability 门控 |
| L1 | [remote](remote.md) | `src/postel_studio/remote/fake.py` | 672 | G01：确定性内存假适配器 + 夹具 + 故障注入（G06/G07 conformance 起点） |
| L0 | [security](security.md) | `src/postel_studio/security/redact.py` | 145 | G02：唯一的凭据脱敏实现（纯正则，无 IO） |
| L0 | [security](security.md) | `src/postel_studio/security/vault.py` | 572 | G02：AES-256-GCM vault + keyring/机器绑定 keyfile + fail-closed |
| L0 | [markers](markers.md) | `src/postel_studio/markers/tokens.py` | 145 | G05：ULID 基元 + `<postel-b-ULID>` / `<postel-m-ULID>` 标记语法（纯） |
| L0 | [markers](markers.md) | `src/postel_studio/markers/serializer.py` | 246 | G05：`MessageDoc` → 原始正文；bot 标记首字节、mention 编码、拒绝不可逆文档 |
| L0 | [markers](markers.md) | `src/postel_studio/markers/parser.py` | 277 | G05：正文 → text/mention/code 分段；围栏与行内代码不透明；位置精确 |
| L0 | [markers](markers.md) | `src/postel_studio/markers/trust.py` | 62 | G05：注入式信任边界——只有 `remote_comment_refs.trusted=1` 的评论采信 marker |
| L0 | [markers](markers.md) | `src/postel_studio/markers/render.py` | 162 | G05：active/deleted/unresolved 三态渲染模型（不含用户文案） |
| L0 | [markers](markers.md) | `src/postel_studio/markers/view.py` | 196 | U08：页面用的渲染模型（`{trusted, bot, parts}`）——唯一出口，页面不再自己解析 marker |
| L0 | [markers](markers.md) | `src/postel_studio/markers/__init__.py` | 140 | G05：纯公开面（`__all__`；故意不导出 store，避免拉起 SQLite） |
| L1 | [github](github.md) | `src/postel_studio/remote/github/transport.py` | 207 | G02：唯一 urllib transport（4xx/5xx 是响应，超时才是异常） |
| L1 | [github](github.md) | `src/postel_studio/remote/github/errors.py` | 150 | G02：GitHub 状态 → 7 类 PRP 错误 + `retry_after` + 错误体脱敏 |
| L1 | [github](github.md) | `src/postel_studio/remote/github/adapter.py` | 1182 | G02/G04：GitHub `RemoteAdapter`——13 读（cursor/ETag；含可选读 forks）+ `GitHubAdapter` 3 写（marker 幂等、限流重试、评审提交） |
| L0 | [github](github.md) | `src/postel_studio/remote/github/retry.py` | 109 | G04：写面 `RetryPolicy`——有界次数、`Retry-After`、加性抖动、指数退避（纯算术，无 IO） |
| L0 | [github](github.md) | `src/postel_studio/remote/github/oauth.py` | 674 | G02：PKCE loopback + device flow + refresh + `GET /user` 校验 |
| L0 | [github](github.md) | `src/postel_studio/remote/github/account.py` | 215 | G02：token-free 三态账户 JSON（D03 前的临时落点） |
| L2 | [github](github.md) | `src/postel_studio/remote/github/service.py` | 746 | G02/G04：auth + read + write 门面（401 刷新一次重放、边界脱敏；V06 加 `git_credential()`） |
| L1 | [sync](sync.md) | `src/postel_studio/remote/github/git_credentials.py` | 217 | V06：G02 vault → git 子进程的 HTTP 头（URL scope）+ `connected/needs_auth/not_required` 判定（纯，可脱网测） |
| L1 | [remote](remote.md) | `src/postel_studio/remote/local.py` | 765 | G06：离线本地 git 适配器（真实 `git` 子进程；`remote/` 里唯一的 IO 例外，只跑本地只读子命令） |
| L0 | [logging](logging.md) | `src/postel_studio/logging.py` | 147 | S19：日志按大小轮转（1 MiB × 3，新文件仍 0600）+ 凭据脱敏（定长替换 = 长度泛化） |
| L0 | [storage-backup](storage-backup.md) | `src/postel_studio/storage/backup.py` | 1022 | 状态根的备份/校验/恢复（D05）：SQLite 备份 API 快照 + 逐文件 checksum manifest + 先验后用 + 旧状态搬开不删 + `.vN.bak` 保留报告 |
| L0 | [storage-db](storage-db.md) | `src/postel_studio/storage/db.py` | 4273 | `state.db`、schema 迁移（v8：会话/运行时表；v9：仓库域 + `candidates → submissions`；v10：`bots` 全局身份重建 + 墓碑 + 远程/身份表；失败回滚 + 写前备份 + 迁移报告）、`RepoStore` / `BotStore`（M3 形状 + D04a 全局身份面）/ `TaskStore` / `LeaseStore` / `CandidateStore` / `RemoteAccountStore` / `ReviewStore` |
| L0 | [repo-service](repo-service.md) | `src/postel_studio/storage/repo_bindings.py` | 306 | V01：`repos` v9 远端/评审八列 + 安全删行（引用方表由 `PRAGMA foreign_key_list` 发现，拒绝而非级联删） |
| L0 | [sessions](sessions.md) | `src/postel_studio/storage/run_store.py` | 1016 | R06：运行时持久化的唯一 IO 实现（`state.db` 索引：事务内分配 `seq` + 确定 id 幂等；JSONL 追加/撕裂修复/与索引对账） |
| L1 | [markers](markers.md) | `src/postel_studio/markers/store.py` | 142 | G05：marker 包唯一的存储边界（D03 两张表：读 `remote_comment_refs`/`bots`，写 ref 一行，不碰远端历史） |
| L2 | [server](server.md) | `src/postel_studio/api/server.py` | 348 | 进程生命周期、信号、日志（S19：轮转文件 handler + 建设期 EINTR 收口；#38：SIGKILL 后同端口可复用；C01：就绪标记只在 `state.db` 迁移之后发布） |
| L3 | [app](app.md) | `src/postel_studio/api/app.py` | 643 | 路由表（3 个 HTTP 路由 + 网关挂载）+ 构造 store/service/编排器并注入（A01 注入 `NativeSessionFactory`/runtime；D04 注入 ProtocolStore/RunsService/remote 服务与 R05 park） |
| L3 | [native-runs](native-runs.md) | `src/postel_studio/api/native_runs.py` | 338 | U02：D04 `RunFactory` 的生产接线（`RunSpec` → 真 `LoopRuntime` + R04 工具 + R05 门/park + A01 provider；**只装配，不落库、不发布**） |
| L3 | [gateway](gateway.md) | `src/postel_studio/api/gateway.py` | 722 | WS 认证与帧分派（103 个业务方法 + 2 个系统口；D04 加 42 个；U21a 加 2 个轨迹读帧，U21b 加 1 个导出帧；U25 加 `app.pair`，U30 加 `app.update.check`）+ `subscribe` / `thread.subscribe` 连接级特判与事件泵（S10/D04） |
| L3 | [update-rpc](update-rpc.md) | `src/postel_studio/api/update_rpc.py` | 320 | U30：`app.update.check` —— 显式一次的 PyPI 读取；SemVer 2.0.0 比较；三态（有新版 / 已是最新 / 查不到 + 闭集 reason）；日志只写 scheme/host/path |
| L3 | [repository](repository.md) | `src/postel_studio/api/repository.py` | 383 | `repo.bind` / `repo.list` / `repo.branches` / `repo.diff` 的业务编排（**不碰 fastapi**） |
| L3 | [roles](roles.md) | `src/postel_studio/api/roles.py` | 61 | D09：`require_manager(actor)` 接缝——本地人=manager，Bot actor 的 `role` 决定；拒绝用 `PERMISSION_DENIED`，失败即收紧 |
| L3 | [bots](bots.md) | `src/postel_studio/api/bots.py` | 404 | `bot.list` / `bot.create` / `bot.set_permission` / `memory.charter.get` 的业务编排（判完再写 + charter 摘要/rev，**不碰 fastapi**） |
| L3 | [worktrees](worktrees.md) | `src/postel_studio/api/worktrees.py` | 300 | `worktree.acquire` / `list` / `release` 的业务编排（复用/回收状态机，**不落库**） |
| L3 | [agents](agents.md) | `src/postel_studio/api/agents.py` | 115 | `agent.list` / `agent.capabilities` 的业务编排（A01：原生 runtime 回答，不起子进程） |
| L3 | [diagnostics](diagnostics.md) | `src/postel_studio/diagnostics.py` | 743 | S19：`doctor` 的九项只读自检（含绑定关系）+ 渲染 + 一行日志（**不碰 api/web**） |
| L3 | [candidates](candidates.md) | `src/postel_studio/candidates.py` | 205 | 候选固化（commit/分支/落库）与 `candidate.list`（S11，**不 import 同层 handler**） |
| L2 | [runner](runner.md) | `src/postel_studio/runner.py` | 705 | A01：原生 runtime 组合根（provider 配置/迁移、权限×审批→R05 策略、工具/审批/审计装配、`NativeSession` 事件流→`RunOutcome`） |
| L3 | [orchestrator](orchestrator.md) | `src/postel_studio/orchestrator.py` | 567 | `task.dispatch` / `status` / `latest` / `cancel` 的编排：worker 线程一任务一线程、`EventHub` 事件桥（S10，**不 import 同层 handler**）；C03：启动期回收陈旧租约（锁在手才做） |
| L0 | [submissions](submissions.md) | `src/postel_studio/storage/submission_store.py` | 995 | V04：`submissions` + 评审流程写边界（一轮一次决策与提交状态同事务、十轮上限、审计台账；不改 `storage/db.py`） |
| L0 | [integration](integration.md) | `src/postel_studio/domain/integration.py` | 447 | V05：集成 gate 词汇（八条 gate 的值类型、封闭 blocker 码、`IntegrationRecord`、store Protocol），复用 V04 的受保护路径匹配器（**无 IO**） |
| L0 | [integration](integration.md) | `src/postel_studio/gitops/branch_advance.py` | 207 | V05：**第二个** git 写面——CAS `update-ref` 前进默认分支 + `read-tree` 让检出跟上（无 `--force` / 无 merge / 无 push） |
| L0 | [integration](integration.md) | `src/postel_studio/storage/integration_store.py` | 304 | V05：三行集成审计 + 「提交 merged / workstream merged」的**一个**事务（不改 `storage/db.py`，schema 仍 v10） |
| L3 | [import-agent](import-agent.md) | `src/postel_studio/importer.py` | 228 | U22：导入源读取（charter.md / AGENTS.md、256 KiB 上限、UTF-8 拒绝）+ 名字推导/撞名后缀（**只读**，不写盘） |
| L3 | [import-agent](import-agent.md) | `src/postel_studio/api/import_rpc.py` | 145 | U22：`bot.import.inspect` / `bot.import` —— 行最后的 all-or-nothing 导入（记忆空间 → charter → 行；失败删树） |
| L3 | [bundle](bundle.md) | `src/postel_studio/api/bundle.py` | 558 | U26：`bundle.export`（D05 备份装进 `.postelbundle` zip）/ `bundle.import.inspect`（结构化预检，零写入）/ `bundle.import`（预检通过后暂存 D05 目录 + restore 命令；不热替换活的 state.db） |
| L3 | [submissions](submissions.md) | `src/postel_studio/submission_service.py` | 1035 | V04：提交即 squash、轮次/上限/评论/决策、评审策略四条 gate、提交 diff 与每轮增量（**不碰 api/web**，D04b 才接帧） |
| L3 | [integration](integration.md) | `src/postel_studio/integration_service.py` | 786 | V05：维护者集成（八条 gate → CAS 前进 main → 失败回滚 → 一次性状态迁移 → V02 释放工作区），事件 `integration.started/succeeded/failed`（**不碰 api/web**） |
| L3 | [sync](sync.md) | `src/postel_studio/sync_service.py` | 817 | V06：`fetch` / `push`——前置条件 A–L、默认分支双时刻守卫、divergence/remote-gone/auth 一律作**数据**返回、事件只带 id/sha/state（**不碰 api/web**） |
| L0 | [sync](sync.md) | `src/postel_studio/domain/sync.py` | 250 | V06：remote-sync 词汇——11 个状态的闭集 + 每状态固定文案 + `BranchSync`/`FetchResult`/`PushResult` 三个冻结结果 + 三个纯判定（**无 IO**） |
| L0 | [trajectory](trajectory.md) | `src/postel_studio/domain/trajectory.py` | 228 | U21a：轨迹快照的纯构造/编码（§1.1 形状、端点只留 scheme+host+path、256 KiB 截断与显式标记；**无 IO**） |
| L3 | [workstreams](workstreams.md) | `src/postel_studio/workstream_service.py` | 604 | V03：分支分配（幂等 + 冲突码）、`abandon`（保分支）、查询、`main_moved`/`main_advanced` 新鲜度（数据，不 rebase）、V02 `AcquireRequest` 装配（**不碰 api/web**，D04b 才接帧） |
| L3 | [worktree-service](worktree-service.md) | `src/postel_studio/worktree_service.py` | 870 | V07：**一个**工作区取得路径——V03 的工作流分支 + V02 的行/租约 + S7 的 git 面；含两次就地搬家（占位分支迁移 D4、集成后交给新工作流 D6）（**不碰 api/web**） |
| L3 | [repo-service](repo-service.md) | `src/postel_studio/repo_service.py` | 1032 | V01：仓库 bind/list/unbind + 经 PRP 适配器读 refs/tree/README/file/commits（类型化错误投影到 07 §1.3，**不碰 api/web**，D04 才接帧） |
| L1 | [frames](frames.md) | `src/postel_studio/api/frames.py` | 165 | 帧编解码 + topic 白名单，纯函数（S18：`encode_error` 出口脱敏） |
| L1 | [errors](errors.md) | `src/postel_studio/api/errors.py` | 148 | S18：错误码 → 用户文案的**唯一**来源 + `message` 脱敏（页面靠注入拿表） |
| L4 | [assets](assets.md) | `src/postel_studio/web/assets/__init__.py` | 198 | C13：页面包的公开面——`render_index` 填 10 个占位符 + `error_text_json` + 断线预算常量；调用方 import 路径不变 |
| L4 | [assets](assets.md) | `src/postel_studio/web/assets/sections.py` | 69 | C13：**唯一装配点**——`SECTIONS`（24 段，页面字节顺序）+ `INDEX_HTML = "".join(SECTIONS)`；U21b 加 `trace`，U24 加 `chat.STYLE`，U22 加 `importer` 的三段 |
| L4 | [assets-shell](assets-shell.md) | `src/postel_studio/web/assets/shell.py` | 3267 | C13：壳——`<!doctype>`/`<head>`/CSS/token、左栏、主区网格、内核工作台、左栏渲染脚本 |
| L4 | [assets-chat](assets-chat.md) | `src/postel_studio/web/assets/chat.py` | 3184 | C13：会话表面——Bot 对话/群聊/仓库 Bots tab 的 HTML + U02 渲染器 + U03 提及 + U24 工具行 |

| L4 | [assets-repo](assets-repo.md) | `src/postel_studio/web/assets/repo.py` | 3059 | C13：仓库视图——chrome、八页 + Insights 的 HTML + U04 `u04*` 脚本 |
| L4 | [assets-inbox](assets-inbox.md) | `src/postel_studio/web/assets/inbox.py` | 1274 | C13：U06 变更收件箱——HTML + `ix*` 脚本（计数只来自服务端） |
| L4 | [assets-settings](assets-settings.md) | `src/postel_studio/web/assets/settings.py` | 4132 | C13：设置与创建面——四个创建弹窗/派活/设置/提供商弹窗 + U07/U11/U12 脚本 |
| L4 | [assets-settings](assets-settings.md) | `src/postel_studio/web/walltime.py` | 66 | U07-S19：设置面板的日期/时间格式（纯函数，显式 epoch；locale 只选 pattern，不翻译界面） |
| L4 | [assets-submission](assets-submission.md) | `src/postel_studio/web/assets/submission.py` | 1300 | C13：U05 提交页脚本（一个提交页 = `submission.get` 的一次投影，写后重读） |
| L4 | [assets-motion](assets-motion.md) | `src/postel_studio/web/assets/motion.py` | 3154 | C13：U01b 壳动效（拖拽/FLIP/菜单/弹窗/右栏/toast）+ U01c 左栏元数据（状态点/计数/搜索/通知） |
| L4 | [assets-boot](assets-boot.md) | `src/postel_studio/web/assets/boot.py` | 484 | C13：主脚本引导段 + 传输层（`send`/`request`/`connect`/`fail`）+ 收尾；三段在页面上不相邻 |
| L4 | [assets-trace](assets-trace.md) | `src/postel_studio/web/assets/trace.py` | 798 | U21b：轨迹面板——回合列表 + 逐步骤时间线（`thinking` 第一次可见）+ JSONL 导出（只读帧，不落盘） |
| L4 | [import-agent](import-agent.md) | `src/postel_studio/web/assets/importer.py` | 253 | U22：导入智能体弹窗（源路径/文件/最终名字/体积/预览/固定 worker·L1 + 取消/导入；`bot.import.inspect` 去抖） |

| L0 | [protocol](protocol.md) | `src/postel_studio/domain/protocol.py` | 1316 | D04：协议词汇——caps、参数校验、Bot/Repo 载荷、settings 合并（**无 IO**） |
| L0 | [protocol](protocol.md) | `src/postel_studio/api/protocol_store.py` | 1427 | D04：D01/D03 七张表的绑定（folders/groups/threads/messages/runs/events/sessions + settings 文件；U-D04-1，R06 将吸收）；U21a 加 `run_inputs` 的写一次/读口与 `trajectory.list` 的聚合查询；U21b 加 `approvals_for_run`（`ask` 的决定）与轨迹查询的闭区间时间窗 |
| L0 | [protocol](protocol.md) | `src/postel_studio/api/protocol_payload.py` | 214 | D04：camelCase 载荷构造 + 字段表（契约测试断言"不多不少"） |
| L1 | [protocol](protocol.md) | `src/postel_studio/api/protocol_errors.py` | 57 | D04：`ProtocolError` → 帧错误的类装饰器（纯层拒绝统一翻译） |
| L3 | [protocol](protocol.md) | `src/postel_studio/api/protocol_rpc.py` | 634 | D04：bots/folders/groups/threads/settings/models 的 handler（bot 兼容铰链） |
| L3 | [protocol](protocol.md) | `src/postel_studio/api/runs.py` | 1187 | D04：run 编排 + 事件桥——先落库再发布、恰好一个终态、协作式取消 |
| L3 | [protocol](protocol.md) | `src/postel_studio/api/repo_rpc.py` | 529 | D04：`repo.get/tree/readme/commits/update/unbind` + `repo.bind` 的 `remoteKind` 分支 |
| L3 | [task-rpc](task-rpc.md) | `src/postel_studio/api/task_rpc.py` | 161 | D07：`task.list`——`repoId`/`botId` 二选一作用域 + 键集分页 + 与 `task.status` 同形的载荷（多 `repoId`/`durationMs`） |
| L3 | [audit-rpc](audit-rpc.md) | `src/postel_studio/api/audit_rpc.py` | 147 | D07：`audit.list` 的 `repoId` 作用域与 `afterSeq` 行号游标，存储行原样返回（只加 `seq`） |
| L3 | [trajectory](trajectory.md) | `src/postel_studio/api/trajectory_rpc.py` | 523 | U21a：`trajectory.list/get`（keyset 分页、合成 `model.request`/`model.response` 步骤；只读，不发布）；U21b：`ask` 步骤附着 `approvals` 的决定 + `trajectory.export`（5 MiB 有界 JSONL 正文，截断带账） |
| L3 | [protocol](protocol.md) | `src/postel_studio/api/remote_rpc.py` | 378 | D04：账户列表/连接/断开 + PR 列表/单条/创建 + 评论（G02/G04 之上一薄层） |

**必须有但我还没单列的**（内容已在别处）：

| 项 | 在哪 | 说明 |
|---|---|---|
| `scripts/check.sh` | [05-change-impact §门禁](../05-change-impact.md#门禁) | 唯一质量门禁入口 |
| `tests/` 各文件 | [04-capabilities](../04-capabilities.md) 的「由谁守住」列 | 按能力反查测试 |
| `pyproject.toml` | [CONTRIBUTING.md](../../../CONTRIBUTING.md) | 依赖与全部工具配置 |

每个模块页的统一结构：

1. **职责** — 一句话
2. **符号表** — 公开函数/类/常量：做什么、谁在用
3. **关键决策与理由** — 为什么这么写（含被推翻的方案）
4. **修改须知** — 改它会波及什么
5. **测试** — 哪个测试文件守着它
