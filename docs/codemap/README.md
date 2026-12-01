# 代码地图（Code Map）

> 状态：S2 完成后建立 · 2026-11-26
> 维护约定：**每个切片合并前更新本目录**，由 `scripts/gate-codemap.sh` 强制检查（见 §维护规则）。

---

## 这份文档是给谁看的

给**下一个要改这份代码的人或 Agent**看。它回答四个问题：

1. **这个能力在哪个文件里？**（§04 按能力索引）
2. **这个文件为什么长这样？**（§03 逐模块，含「为什么这么写」与被推翻的方案）
3. **我改这里，还会波及什么？**（§05 变更影响矩阵）
4. **哪些地方看起来可以改、其实改了会坏？**（§06 陷阱清单）

**它不是设计文档。** 设计（为什么要有这个产品、协议怎么定、权限怎么切）在
[`docs/design/`](../design/README.md)。**也不是 API 文档**——这里的每个条目都指向源码，
源码的 docstring 才是最新事实，本文负责**索引与因果**。

> 一句话：设计文档说「应该是什么」，代码地图说「现在实际是什么、以及为什么和当初想的不一样」。

## 阅读顺序（自上而下）

```
README.md            ← 你在读的索引页；先看这一页决定往下看哪几节
   │
   ├─ 01-overview.md      系统全景：进程/线程/连接、一次请求的完整路径
   ├─ 02-layers.md        分层与依赖规则：谁能 import 谁（含可执行检查）
   ├─ 03-modules/         逐模块：职责、关键决策、被推翻的方案
   │     ├─ entry.md          └ __init__.py（CLI 入口）
   │     ├─ server.md         └ api/server.py（生命周期/信号/日志）
   │     ├─ app.md            └ api/app.py（路由表 + 装配）
   │     ├─ gateway.md        └ api/gateway.py（WS 网关）
   │     ├─ repository.md     └ api/repository.py（repo.* 业务编排）
   │     ├─ frames.md         └ api/frames.py（帧编解码）
   │     ├─ domain.md         └ domain/models.py（Repo 实体/repo_id）
   │     ├─ gitops.md         └ gitops/repo.py（git 子进程）
   │     ├─ storage-db.md     └ storage/db.py（state.db）
   │     ├─ storage-backup.md └ storage/backup.py（D05 状态根备份/恢复/迁移快照保留）
   │     ├─ paths.md          └ storage/paths.py（状态根/文件 IO）
   │     ├─ memory.md         └ memory/inject.py（S17 上下文注入，只读）
   │     ├─ run-spec.md       └ run_spec.py（A01 纯接缝：`RunSpec`/`RunOutcome`/`SessionFactory`，无 IO）
   │     ├─ runner.md         └ runner.py（A01 原生 runtime 组合根：provider/策略/工具/审批/审计装配）
   │     ├─ runtime.md        └ runtime/（R01–R03 契约/事件/provider/loop + R04 工具子包 + R05 审批判定/parking：两条显式 IO 边界）
   │     ├─ sessions.md       └ runtime/{store,transcript,compaction,session}.py + storage/run_store.py（R06 会话/transcript/压缩/续跑：四个纯模块 + 唯一 IO 边界）
   │     ├─ scheduler.md      └ scheduler/ + storage/run_queue.py（R08 单进程 run 调度：claim/状态机/重启恢复/取消/恢复）
   │     ├─ remote.md         └ remote/（G01 PRP 类型/接口/错误/分页/假适配器 + G06 离线本地 git 适配器）
   │     ├─ github.md         └ remote/github/（G02 传输/OAuth/读适配器/服务面）
   │     ├─ security.md       └ security/（G02 vault + 凭据脱敏）
   │     ├─ repo-service.md   └ repo_service.py + storage/repo_bindings.py + domain/repos.py（V01 仓库 bind/list/读）
   │     ├─ worktree-provider.md └ gitops/worktree_provider.py + storage/worktree_store.py（V02 工作区生命周期：acquire/release/reset、dirty/WIP）
   │     ├─ workstreams.md     └ workstream_service.py + storage/workstream_store.py + domain/workstreams.py（V03 分支分配/派活/abandon/main_moved）
   │     ├─ worktree-service.md └ worktree_service.py（V07 一个工作区取得路径：工作流分支 + V02 行/租约 + 占位分支迁移/集成后 hand-off）
   │     ├─ submissions.md     └ submission_service.py + storage/submission_store.py + domain/submissions.py（V04 提交 squash/评审轮次/策略 gate/diff）
   │     ├─ integration.md     └ integration_service.py + storage/integration_store.py + domain/integration.py + gitops/branch_advance.py（V05 ff-only 集成：八条 gate、CAS 前进 main、失败回滚、释放工作区）
   │     ├─ sync.md            └ sync_service.py + gitops/sync.py + domain/sync.py + remote/github/git_credentials.py（V06 远端同步：fetch/push、分叉/远端已删/凭证状态、永不 force）
   │     ├─ protocol.md      └ api/protocol_*.py + api/runs.py + api/repo_rpc.py + api/remote_rpc.py（D04 RPC 核心：方法/事件/caps/错误码）
   │     ├─ repo-rpc.md      └ api/protocol_events.py + api/worktree_rpc.py + api/submission_rpc.py（D04b：worktree/workstream/submission/review + thread.events）
   │     ├─ task-rpc.md      └ api/task_rpc.py（D07：`task.list`——Actions 页的键集分页读）
   │     ├─ audit-rpc.md     └ api/audit_rpc.py（D07：`audit.list` 的作用域 + `afterSeq` 分页）
   │     ├─ markers.md        └ markers/（G05 标记序列化/解析/信任边界 + 墓碑渲染）
   │     └─ assets.md         └ web/assets.py（页面与前端逻辑）
   ├─ 04-capabilities.md  按用户可见能力反查代码位置
   ├─ 05-change-impact.md 改动影响矩阵：改 X 要连带检查 Y
   └─ 06-pitfalls.md      陷阱清单：看起来能改、改了会坏的地方
```

**按目的跳转：**

| 我想… | 去 |
|---|---|
| 快速搞清「一个请求怎么走到头」 | [01-overview](01-overview.md) |
| 加一个新 API 方法 | [04 §加方法](04-capabilities.md#加一个新方法ws-帧) → [05 §改协议](05-change-impact.md) |
| 加一个新前端能力 | [03/assets](03-modules/assets.md) → [06 §前端](06-pitfalls.md#前端) |
| 修「内核起不来」类问题 | [03/server](03-modules/server.md) → [06 §启动](06-pitfalls.md#启动与退出) |
| 碰安全相关（令牌/路径/日志） | [05 §安全红线](05-change-impact.md#安全红线改动涉及以下任一必须逐条过) → [06 §安全](06-pitfalls.md#安全) |
| 接手某个 Issue 前 | [04](04-capabilities.md) + 对应 `docs/design/issues/S<N>.md` |
| 做 U 开头的 UI 切片（U01a/U01b/U02…U09） | [22 UI 对等清单](../design/22-ui-parity-checklist.md) —— 先看自己切片那几行，每行都写了「必须成立什么」和「用什么证明」；D29 门禁按行判定 |

## 当前覆盖范围（诚实声明）

| 区域 | 状态 | 说明 |
|---|---|---|
| `__init__.py` CLI | ✅ 完整 | |
| `api/server.py` | ✅ 完整 | 含信号竞态、日志可见性两处非显然逻辑 |
| `api/app.py` / `api/gateway.py` / `api/frames.py` | ✅ 完整 | |
| `storage/paths.py` | ✅ 完整 | |
| `storage/db.py` | ✅ 完整 | S3 新增；只有一张表，迁移机制已立 |
| `gitops/` | ✅ 完整 | S3 新增；只读探测 + 子进程外壳 |
| `domain/` | ✅ 完整 | S3 新增；无 IO，纯函数 |
| `memory/` | ✅ 完整 | S17 新增；只读上下文注入，不复制 AGENTS.md |
| `run_spec.py` + `runner.py` | ✅ 完整 | A01 新增；`run_spec` 是 kernel⇄runtime 的纯接缝（无 IO），`runner` 是原生 runtime 的组合根（provider 配置/迁移、权限×审批→R05 策略、工具/审批/审计装配、`NativeSession` 事件流→`RunOutcome`、跨线程取消）。**没有 agent 子进程**：ACP 客户端随 `agent/` 一起删除 |
| `runtime/` | ✅ 完整 | R01–R03 新增；契约/事件/provider 接缝/turn loop（纯）+ 唯一网络适配器 `openai_chat.py`；R04 加 `tools/` 子包（第二个显式 IO 边界：worktree confinement + 六个原生工具 + 审计接缝）；R05 加 `approvals.py`（纯：never/auto/ask + 有序规则 + ask parking + 可持久化决策；解析器/store 注入） |
| `scheduler/` + `storage/run_queue.py` | ✅ 完整 | R08 新增；单进程 run 调度（事务 claim、七状态机、restart→interrupted + 审计原因、每种状态 cancel、resume from checkpoint、BUSY 双锁）；SQL 只在 `storage/run_queue.py`，调度策略不碰 `sqlite3` |
| `remote/` | ✅ 完整 | G01 新增（M3 车道 B）；PRP seam：类型/接口/错误/分页 + 假适配器，**无 IO**；G06 加离线本地 git 适配器（`remote/local.py`，唯一的 `git` 子进程例外，另外六个文件仍无 IO）；G02 的真适配器在 `remote/github/`（网络只在该子包）；G07 的跨适配器 conformance 在 `tests/conformance/`（测试层，无源文件/层边） |
| `security/` | ✅ 完整 | G02 新增（M3 车道 B）；AES-256-GCM vault（keyring/机器绑定 keyfile、fail-closed）+ 唯一凭据脱敏；token 永不出边界 |
| `api/repository.py` | ✅ 完整 | S3 新增；两个方法 |
| `sync_service.py` + `gitops/sync.py` + `domain/sync.py` + `remote/github/git_credentials.py` | ✅ 完整 | V06 新增；远端同步（fetch/push）：远端结果是**数据**（11 个状态），网络 git 只在 `gitops/sync.py`（字面 argv、无 force 旗标、凭证只进子进程环境），永不推默认分支；D04b 才接帧、U05/U06 才做按钮 |
| `repo_service.py` + `storage/repo_bindings.py` + `domain/repos.py` | ✅ 完整 | V01 新增；仓库 bind/list/unbind + 经 PRP 适配器读代码（类型化错误；D04 才接帧、U04 才做页面） |
| `web/assets.py` | ⚠️ 部分 | JS 状态机有注释索引；**DOM 行为无自动化测试**，见 06 §前端（S3 的左栏同样只靠文本断言 + 人工浏览器） |
| `tests/` | ⚠️ 部分 | 只索引「哪个测试守哪条约束」，不复述用例；例外是 G07 的 `tests/conformance/`（一个可复用 runner + profile 描述符，属测试层工具而非某个用例，见 [remote.md](03-modules/remote.md)） |
| `scripts/check.sh` | ✅ 简短 | 门禁入口（`fast` / `all` / 单项 / `build`），规则见 [05 §门禁](05-change-impact.md#门禁) |
| `scripts/evidence.py` + `scripts/evidence/*.toml` | ✅ 简短 | 切片证据的可复跑入口（C07）：跑声明好的命令、打印归一化摘要 + digest；改它必须重跑 `--selftest`，见 [05 §证据](05-change-impact.md#证据scriptsevidencepyc07) |
| `scripts/gate-codemap.sh` + `scripts/hooks/pre-commit` | ✅ 简短 | 本目录的**强制执行者**；改它必须同时跑 `tests/test_gate_codemap.py` |
| D04 协议核心 | ✅ 完整 | bots/folders/groups/threads/runs/repos/remote/settings 的帧方法 + 事件 topic + caps + 两个新码 |
| D04b 仓库域 | ✅ 完整 | `thread.events`、`worktree.get/reset`（+ `acquire{purpose:fix}`）、`workstream.*`、`submission.*`、`review.*`、`submission.integrate`；三个新码 `WORKTREE_BUSY/DIRTY/LIMIT`；`agent.tool.done.output`；`settings.theme` 与 `defaultApprovalMode` 的消费者（见 [repo-rpc](03-modules/repo-rpc.md)） |
| **尚未存在**：订阅流式输出、设置表 | ⛔ 无 | SQLite / git 已在 S3 出现；ACP 在 A01 被删除（`run_spec`/`runner` 取代）；**任务调度在 R08 已落地**；**新模块必须同时新增本目录对应条目** |

## 维护规则（合并前的硬要求）

**这条是门禁，不是建议。** `bash scripts/check.sh codemap`（`scripts/gate-codemap.sh`）
会比对相对 `main` 的改动：**`src/` 或 `tests/` 有改动而本目录零改动时，门禁直接失败**。
本地 `pre-commit` 钩子也跑这一项，CI 同样跑。

> 为什么这么严：这个仓库的代码主要由 Agent 产出、人类审核。没有地图，下一个人
> （或下一个 Agent）只能通读源码才能判断改动，diff 再小也失去意义。

| 你动了什么 | 必须更新 |
|---|---|
| 新增模块 / 新增文件 | 新增 `03-modules/<name>.md`，并在 §阅读顺序的树里挂上 |
| 新增/删除/重命名公开符号 | 该模块页的「符号表」**行号** |
| 改变跨模块调用关系 | `02-layers.md` 的允许边表；违例会被 §02 的可执行检查抓住 |
| 新增路由 / 帧类型 / 错误码 | `01-overview.md` 的请求路径 + `04-capabilities.md` 对应条目 |
| 改安全相关行为（令牌/路径/日志/权限） | 逐条过 `05-change-impact.md` 的安全红线 |
| 修掉一个陷阱 | `06-pitfalls.md` 标「已修 + 怎么修的」，**不要直接删**（下一个人需要知道这里踩过坑） |
| 一条「看起来能改但改了会坏」的事实 | `06-pitfalls.md` 新增一条，这是本目录最大的价值 |
| 纯格式化 / 纯注释错字 | 不需要动地图，PR 描述写一行 `codemap: N/A - <原因>` |

**行号是本目录最脆弱的部分。** `docs` 门禁（S4.5，`scripts/gate-docs.py`）能自动查的是
**markdown 链接里的行号表达式**（`…md#L24-L30` 越界）与**模块行数表**；
而 `03-modules/*.md` 里大量 `文件:行号` 是**反引号文本、不是链接**，仍然只能手工核对。
挪动一个被索引的符号就得改那个数字——行号错了，地图就在撒谎，而撒谎的地图比没有地图更危险。
把 `文件:行号` 写成 markdown 链接（`[…](…py#L24)`）就能被门禁覆盖，是新写的首选形式。

本目录变更可随 slice 一起提交，**不单独占 PR**（它服务于同一刀的代码）。

> 判断标准：如果一个问题让你花了超过 15 分钟才搞明白，它就该进 `06-pitfalls.md`。

## 与其它文档的关系

| 文档 | 职责 | 何时看 |
|---|---|---|
| [docs/design/](../design/README.md) | 设计决策、需求、协议契约 | 想知道「为什么做这个」 |
| **docs/codemap/（本文）** | 代码现状、依赖、影响面、陷阱 | 想知道「怎么改、改哪里」 |
| `docs/design/04-task-breakdown.md` | 切片计划 S1~S20 | 想知道「下一步做什么」 |
| 各模块 docstring | 该文件的一手事实 | 永远以此为准 |
| [CONTRIBUTING.md](../../CONTRIBUTING.md) | 门禁、提交、PR 流程 | 提交前 |

**冲突时的优先级**：源码 docstring > 本目录 > 设计文档。
若发现本目录与源码不符，**以源码为准并修本目录**——文档漂移比没文档更危险。
