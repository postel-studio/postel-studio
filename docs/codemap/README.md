# 代码地图（Code Map）

> 状态：S2 完成后建立 · 2026-11-26；**2026-12-02 按 M4 / `0.3.0` 重校（Q04）**
> 维护约定：**每个切片合并前更新本目录**，由 `scripts/gate-codemap.sh` 强制检查（见 §维护规则）。

---

## 0. 这是什么（先看这一屏）

`0.3.0` 的 Postel Studio 仍然是**一个进程、一个页面、一条 WebSocket**，但进程里已经有
`src/postel_studio/` 下 **121 个源模块**（`find src/postel_studio -name '*.py' | wc -l` 在
`0.3.0` 上量到 121）：`state.db`（schema **v10**）、只读 + 写面的 git 子进程、**进程内的原生
runtime**（没有 agent 子进程，ACP 在 A01 已删除）、**85 个经 `dispatch()` 的 WS 方法**
（另有 `subscribe` / `thread.subscribe` 两个连接级方法）、**17 个事件 topic**、
3 条 HTTP 路由、远端适配器（GitHub / 离线本地）、AES-256-GCM vault、工作区租约与仓库域
（worktree / workstream / submission / review / integrate）、备份/恢复/迁移快照与 `doctor`。

这份文档给**下一个要改这份代码的人或 Agent**看，回答四个问题：

1. **这个能力在哪个文件里？**（§04 按能力索引）
2. **这个文件为什么长这样？**（§03 逐模块，含「为什么这么写」与被推翻的方案）
3. **我改这里，还会波及什么？**（§05 变更影响矩阵）
4. **哪些地方看起来可以改、其实改了会坏？**（§06 陷阱清单）

**它不是设计文档。** 设计（为什么要有这个产品、协议怎么定、权限怎么切）在
[`docs/design/`](../design/README.md)。**也不是 API 文档**——这里的每个条目都指向源码，
源码的 docstring 才是最新事实，本文负责**索引与因果**。

> 一句话：设计文档说「应该是什么」，代码地图说「现在实际是什么、以及为什么和当初想的不一样」。

### 0.1 从这里到「一次请求怎么走到头」：≤3 跳

| 跳 | 在哪 | 看到什么 |
|---|---|---|
| 0 | 本页 §0 | M4 / `0.3.0` 是什么、五条产品车道、121 个模块的清单 |
| 1 | 本页 §0.4「按目的跳转 → 一个请求怎么走到头」 | 进入 [`01-overview.md`](01-overview.md) |
| 2 | [`01-overview.md`](01-overview.md) §2.3 | 帧往返：浏览器 → 网关 → `dispatch()` → provider → 回帧（HTTP `GET /` 是 §2.1，WS 首连是 §2.2） |

**三跳，不需要中间索引。** 想再往下读，第四跳才是
[`03-modules/protocol.md`](03-modules/protocol.md)（协议词汇、caps、参数校验）。
这两跳的链接与锚点由 `scripts/gate-docs.py` 校验，坏链会让门禁红。

### 0.2 五条产品车道（doc 15 §7 的 A–E；F 已关闭，G 是横切门禁）

| 车道 | 拥有（源码） | 第一站 | 模块页 |
|---|---|---|---|
| **A — runtime** | `runner.py` / `run_spec.py` / `runtime/`（含 `runtime/tools/`）/ `scheduler/` | [`runner`](03-modules/runner.md) | [runtime](03-modules/runtime.md) · [sessions](03-modules/sessions.md) · [scheduler](03-modules/scheduler.md) · [native-runs](03-modules/native-runs.md) · [run-spec](03-modules/run-spec.md) |
| **B — remote** | `remote/` / `remote/github/` / `security/` | [`remote`](03-modules/remote.md) | [github](03-modules/github.md) · [security](03-modules/security.md) · [sync](03-modules/sync.md) |
| **C — data & protocol** | `storage/` / `domain/` / `api/protocol_*.py` / `api/*_rpc.py` / `api/runs.py` / `api/errors.py` | [`storage-db`](03-modules/storage-db.md) | [protocol](03-modules/protocol.md) · [repo-rpc](03-modules/repo-rpc.md) · [task-rpc](03-modules/task-rpc.md) · [audit-rpc](03-modules/audit-rpc.md) · [domain](03-modules/domain.md) · [state](03-modules/state.md) · [storage-backup](03-modules/storage-backup.md) |
| **D — repo domain** | `gitops/` / `*_service.py` / `storage/*_store.py` / `orchestrator.py` | [`repo-service`](03-modules/repo-service.md) | [gitops](03-modules/gitops.md) · [worktree-provider](03-modules/worktree-provider.md) · [worktree-service](03-modules/worktree-service.md) · [worktrees](03-modules/worktrees.md) · [workstreams](03-modules/workstreams.md) · [submissions](03-modules/submissions.md) · [integration](03-modules/integration.md) |
| **E — UI** | `web/assets.py` / `markers/view.py`（服务端组装的 marker 模型） | [`assets`](03-modules/assets.md) | [markers](03-modules/markers.md) · [app](03-modules/app.md) · [gateway](03-modules/gateway.md) · [server](03-modules/server.md) |
| F — ACP removal | 无源码：A01 删除了 `agent/`，帧名与载荷保留 | [`agents`](03-modules/agents.md) | 历史记录：[A01](../design/issues/A01-acp-removal.md) · [A03](../design/issues/A03-acp-doc-sweep.md) |
| G — quality（横切） | `tests/` / `tools/acceptance/` / `scripts/`（门禁、证据、docfix） | [`CONTRIBUTING`](../../CONTRIBUTING.md) | [gate-codemap](../design/issues/C07-gate-and-evidence.md) · [parity gate](../design/issues/U09-parity-gate.md) |

### 0.3 当前模块清单：121 个源文件怎么分

| 区域 | 源文件 | 独立索引行 | 说明 |
|---|---|---|---|
| `postel_studio/`（顶层） | 13 | 13 | CLI、`orchestrator`、`runner`/`run_spec`、五个域服务、`logging`、`diagnostics` |
| `api/` | 23 | 19 | 路由 / 网关 / 帧 / RPC 分组；4 个没有独立行（3 个由 [repo-rpc](03-modules/repo-rpc.md) 覆盖 + `__init__`） |
| `domain/` | 11 | 9 | 纯模型、协议词汇、repo stats；`workstreams` 由 [workstreams](03-modules/workstreams.md) 覆盖 + `__init__` |
| `gitops/` | 6 | 5 | 只读探测、写面、worktree provider、sync、branch advance；`__init__` |
| `markers/` | 8 | 8 | 序列化/解析/信任/墓碑/页面模型 |
| `memory/` | 2 | 1 | 只读上下文注入；`__init__` |
| `remote/` | 7 | 6 | PRP 类型/接口/错误/分页/假适配器/本地 git；`__init__` |
| `remote/github/` | 9 | 8 | 传输/OAuth/适配器/服务/重试/错误/账户/凭据；`__init__` |
| `runtime/` | 15 | 14 | 契约/事件/provider/loop/approval/session/transcript/compaction/…；`__init__` |
| `runtime/tools/` | 9 | 9 | 工具注册表 + 六个工具 + confinement/进程外壳 |
| `scheduler/` | 2 | 2 | 单进程 run 调度 |
| `security/` | 3 | 2 | vault + 脱敏；`__init__` |
| `storage/` | 11 | 9 | db、备份、四个 store、run queue、paths；`__init__` |
| `web/` | 2 | 1 | 页面 + 内联 JS；`__init__` |
| **合计** | **121** | **106** | **105 → 106：Q04 补上 `domain/repo_stats.py` 这一行** |

> C13（M5 / issue #145）把 `web/assets.py` 按截面拆成 `web/assets/` 包（10 个文件，
> `sections.py` 拼回同一个 `INDEX_HTML`）。上表是 **0.3.0** 的数字；页面的当前结构见
> [03-modules/assets.md](03-modules/assets.md)。

**121 = 106 个有独立索引行的文件 + 10 个包 `__init__.py`（纯 re-export/包标记）+ 5 个写在
别的页面里的模块**：

| 没有独立行的真实模块 | 写在哪 |
|---|---|
| `api/protocol_events.py` | [protocol](03-modules/protocol.md) · [repo-rpc](03-modules/repo-rpc.md) |
| `api/worktree_rpc.py` | [repo-rpc](03-modules/repo-rpc.md) · [worktree-service](03-modules/worktree-service.md) |
| `api/submission_rpc.py` | [repo-rpc](03-modules/repo-rpc.md) |
| `domain/workstreams.py` | [workstreams](03-modules/workstreams.md) |
| `storage/workstream_store.py` | [workstreams](03-modules/workstreams.md) |

这 10 个 `__init__.py` 不单列（它们没有行为），但**被 import 的每一个文件**都必须能在上表或
对应页面里找到——新增模块时这一点是硬要求（见 §维护规则）。

### 0.4 按目的跳转

| 我想… | 去 |
|---|---|
| 快速搞清「一个请求怎么走到头」 | [01-overview](01-overview.md) §2（**≤2 跳**，见 §0.1） |
| 加一个新 API 方法 | [04 §加方法](04-capabilities.md#加一个新方法ws-帧) → [05 §改协议](05-change-impact.md) → [protocol](03-modules/protocol.md) |
| 加一个新前端能力 | [03/assets](03-modules/assets.md) → [06 §前端](06-pitfalls/era-1-bootstrap.md#前端) → 跑 `check.sh parity` |
| 修「内核起不来」类问题 | [03/server](03-modules/server.md) → [06 §启动](06-pitfalls/era-1-bootstrap.md#启动与退出) |
| 碰安全相关（令牌/路径/日志） | [05 §安全红线](05-change-impact.md#安全红线改动涉及以下任一必须逐条过) → [06 §安全](06-pitfalls/era-1-bootstrap.md#安全) → [security](03-modules/security.md) |
| 改 schema / 迁移 | [storage-db](03-modules/storage-db.md) → [18](../design/18-schema-v8.md) → [upgrade-guide](../upgrade-guide.md) |
| 接手某个 Issue 前 | [04](04-capabilities.md) + 对应 `docs/design/issues/S<N>.md` / `R<N>.md` / `D<N>.md` / `U<N>.md` |
| 做 U 开头的 UI 切片（U01a/U01b/U01c/U02…U10） | [22 UI 对等清单](../design/22-ui-parity-checklist.md) —— 先看自己切片那几行，每行都写了「必须成立什么」和「用什么证明」；D29 门禁按行判定 |
| 看发布/升级/回滚 | [upgrade-guide](../upgrade-guide.md) → [Q05](../design/issues/Q05-packaging-release.md) |

## 全部模块页（43 个，按车道分组）

不是阅读顺序，是**索引**：需要哪块点哪块。每一页都有「职责 / 文件 / 符号表 / 关键决策 /
修改须知 / 测试」六段（少数页因只有一个文件而合并）。

| 车道 | 模块页 |
|---|---|
| A — runtime | [run-spec](03-modules/run-spec.md) · [runner](03-modules/runner.md) · [runtime](03-modules/runtime.md) · [sessions](03-modules/sessions.md) · [scheduler](03-modules/scheduler.md) · [native-runs](03-modules/native-runs.md) |
| B — remote | [remote](03-modules/remote.md) · [github](03-modules/github.md) · [security](03-modules/security.md) · [sync](03-modules/sync.md) |
| C — data & protocol | [storage-db](03-modules/storage-db.md) · [storage-backup](03-modules/storage-backup.md) · [paths](03-modules/paths.md) · [domain](03-modules/domain.md) · [state](03-modules/state.md) · [protocol](03-modules/protocol.md) · [repo-rpc](03-modules/repo-rpc.md) · [task-rpc](03-modules/task-rpc.md) · [audit-rpc](03-modules/audit-rpc.md) · [frames](03-modules/frames.md) · [errors](03-modules/errors.md) |
| D — repo domain | [gitops](03-modules/gitops.md) · [repo-service](03-modules/repo-service.md) · [worktrees](03-modules/worktrees.md) · [worktree-provider](03-modules/worktree-provider.md) · [worktree-service](03-modules/worktree-service.md) · [workstreams](03-modules/workstreams.md) · [submissions](03-modules/submissions.md) · [integration](03-modules/integration.md) · [orchestrator](03-modules/orchestrator.md) · [candidates](03-modules/candidates.md) · [repository](03-modules/repository.md) |
| E — UI / 其余 | [assets](03-modules/assets.md) · [markers](03-modules/markers.md) · [app](03-modules/app.md) · [gateway](03-modules/gateway.md) · [server](03-modules/server.md) · [entry](03-modules/entry.md) · [agents](03-modules/agents.md) · [bots](03-modules/bots.md) · [logging](03-modules/logging.md) · [diagnostics](03-modules/diagnostics.md) · [memory](03-modules/memory.md) |

> 索引表（带行数与「一句话」）在 [`03-modules/README.md`](03-modules/README.md)，
> **106 行 = 106 个有独立索引行的源文件**；行数由 `docfix tables` 生成。

## 当前覆盖范围（诚实声明）

| 区域 | 状态 | 说明 |
|---|---|---|
| `__init__.py` CLI | ✅ 完整 | `serve` / `doctor` / `version` / `--version` / `backup` / `restore`（Q05 版本槽位） |
| `api/server.py` / `api/app.py` / `api/gateway.py` / `api/frames.py` | ✅ 完整 | 生命周期（C01 迁移→就绪标记）、路由 + 装配、一次性 ticket、帧编解码与 17 个 topic |
| `api/protocol_*` / `*_rpc.py` / `api/runs.py` | ✅ 完整 | 85 个 WS 方法（D04/D04b/D07），caps、错误码、分页、事件发布 |
| `storage/` | ✅ 完整 | `state.db`（v10 迁移链）、`RepoStore`/`BotStore`/…、运行队列、备份/恢复 |
| `gitops/` + `worktree_provider` | ✅ 完整 | 只读探测 + 唯一写面 + 租约/工作区生命周期（含 `reset --hard` 的唯一路径） |
| `domain/` | ✅ 完整 | 纯模型、协议词汇、repo stats、评审/权限闭集（**无 IO**） |
| `markers/` | ✅ 完整 | 序列化/解析/信任/墓碑/页面模型（U08 的服务端唯一出口） |
| `memory/` | ✅ 完整 | 只读上下文注入，不复制 AGENTS.md |
| `runtime/` + `runtime/tools/` | ✅ 完整 | 契约/事件/provider/loop/approvals/sessions/compaction；两条显式 IO 边界（`openai_chat.py`、`tools/`） |
| `scheduler/` + `storage/run_queue.py` | ✅ 完整 | 单进程 claim/七状态机/重启恢复/取消/续跑；SQL 只在 `run_queue` |
| `remote/` + `remote/github/` | ✅ 完整 | PRP seam、离线本地适配器、GitHub 12 读 + 2 写（`submitReview` 是 M5）、错误归一、并发/限流 |
| `security/` | ✅ 完整 | AES-256-GCM vault（keyring/机器绑定 keyfile，fail-closed）+ 唯一脱敏实现 |
| 五个域服务（repo/worktree/workstream/submission/integration/sync） | ✅ 完整 | V01–V08；ff-only 集成、保护路径、提交/评审轮次、远端同步永不 force |
| `web/assets.py` | ⚠️ 部分 | JS 状态机有注释索引；**DOM 行为无单元测试**，由 `check.sh parity`（27 个浏览器脚本 + 260 行清单）证明，见 06 §前端 |
| `tests/` | ⚠️ 部分 | 只索引「哪个测试守哪条约束」，不复述用例；conformance 与 reverse-check 各自有入口 |
| `scripts/`（门禁/证据/docfix） | ✅ 简短 | 每条规则都有失败路径；`evidence.py` 摘要可复跑、`docfix` 生成行号 |
| **尚未存在**（M5 / 延伸） | ⛔ 无 | routines、第三方集成/消息/通话、多空间/组织/计费、移动/桌面壳、生产级 Gitee/GitCode、云沙箱、插件市场、i18n、自动更新、跨重启常驻会话；`submitReview`（U31）、`listForks`（U04-S44）、聊天侧 `approval.requested` producer（U05-S20）、密度/语言/时区设置（U07-S19）——都已在 [15 §4.2](../design/15-build-plan-70.md) 记账 |

## 维护规则（合并前的硬要求）

**这条是门禁，不是建议。** `bash scripts/check.sh codemap`（`scripts/gate-codemap.sh`）
会比对相对 `main` 的改动：**`src/` 或 `tests/` 有改动而本目录零改动时，门禁直接失败**。
本地 `pre-commit` 钩子也跑这一项，CI 同样跑。

> 为什么这么严：这个仓库的代码主要由 Agent 产出、人类审核。没有地图，下一个人
> （或另一个 Agent）只能通读源码才能判断改动，diff 再小也失去意义。

| 你动了什么 | 必须更新 |
|---|---|
| 新增模块 / 新增文件 | 新增 `03-modules/<name>.md`，挂进本页 §0.3 的索引行 + `03-modules/README.md` 的行数表 |
| 新增/删除/重命名公开符号 | 该模块页的「符号表」；**行号跑 `docfix tables` 生成**，不要手改 |
| 改变跨模块调用关系 | `02-layers.md` 的允许边表；违例会被 §02 的可执行检查抓住 |
| 新增路由 / 帧类型 / 错误码 | `01-overview.md` 的请求路径 + `04-capabilities.md` 对应条目 |
| 改安全相关行为（令牌/路径/日志/权限） | 逐条过 `05-change-impact.md` 的安全红线 |
| 修掉一个陷阱 | `06-pitfalls.md` 标「已修 + 怎么修的」，**不要直接删**（下一个人需要知道这里踩过坑） |
| 一条「看起来能改但改了会坏」的事实 | `06-pitfalls.md` 新增一条，这是本目录最大的价值 |
| 纯格式化 / 纯注释错字 | 不需要动地图，PR 描述写一行 `codemap: N/A - <原因>` |

**行号/行数/符号行号列是生成物（C12）。** 三类可推导事实各有生成器，**不手改**：

```bash
uv run python scripts/docfix.py refs     # 行内 `file.py:NNN`：按 docs/codemap/.refs.json 重解析
uv run python scripts/docfix.py tables   # 模块行数表 + 符号表「行」列（按行号排序）
uv run python scripts/docfix.py seed     # 只在「今天数字是对的」的树上重播种
uv run python scripts/docfix.py check    # = gate-docs.py（唯一校验路径）
```

**新引用一律写符号优先的形式**（`` `api/gateway.py::TicketRegistry.issue` ``）：它没有行号可漂，
由 `gate-docs.py` 通过 AST 校验；`docfix refs --expand` 可以给它补一个**生成出来的**定义行。

> **约定：新引用用 `::symbol`；行号是生成的输出，永远不手改。** 手改的行号 `docfix refs` 会覆盖掉，
> 而符号改名时它会**大声失败**（打印文档路径与符号），不会猜一个新位置。

**散文列仍然是手写的**：符号表的「做什么 / 谁在用」、行数表的「一句话」、哪些符号值得列出来——
这些是策展判断，`docfix tables` 一格都不碰。

**本目录变更可随 slice 一起提交**，不单独占 PR（它服务于同一刀的代码）。
> 判断标准：如果一个问题让你花了超过 15 分钟才搞明白，它就该进 `06-pitfalls.md`。

## 与其它文档的关系

| 文档 | 职责 | 何时看 |
|---|---|---|
| [docs/design/](../design/README.md) | 设计决策、需求、协议契约 | 想知道「为什么做这个」 |
| **docs/codemap/（本文）** | 代码现状、依赖、影响面、陷阱 | 想知道「怎么改、改哪里」 |
| [docs/design/15-build-plan-70.md](../design/15-build-plan-70.md) | 切片计划与每一刀的记账（shipped / deferred / not done） | 想知道「下一步做什么 / 这一刀算不算完成」 |
| [docs/design/09-slice-dod.md](../design/09-slice-dod.md) | 每一刀的交付标准（含 M4 校准后的流程） | 提交前 |
| [docs/upgrade-guide.md](../upgrade-guide.md) | 用户侧的备份/升级/恢复/回滚 | 改迁移或发布时 |
| 各模块 docstring | 该文件的一手事实 | 永远以此为准 |
| [CONTRIBUTING.md](../../CONTRIBUTING.md) | 门禁、提交、PR 流程 | 提交前 |

**冲突时的优先级**：源码 docstring > 本目录 > 设计文档。
若发现本目录与源码不符，**以源码为准并修本目录**——文档漂移比没文档更危险。
