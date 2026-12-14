# 01 · 系统全景

> 上游：[README.md](README.md) · 相关：[02-layers](02-layers.md) · [03/server](03-modules/server.md) · [03/protocol](03-modules/protocol.md)
>
> 本页按 **M4 / `0.5.0`**（schema v14）校准（Q04 / U16）：上一版停在 M3 的发布（S20，schema v7），把 D04b、原生
> runtime 的接线、真实审批、topic 与调度都列成了「还没有」。

---

## 1. 现在系统里有什么

`0.4.4` 的 Postel Studio 仍然是**一个进程、一个页面、一条 WebSocket**，但进程里已经有：

- `src/postel_studio/` 下 **121 个源模块**（`find src/postel_studio -name '*.py' | wc -l`）；
- `state.db`（**schema v11**：repos/bots/providers/provider_models/threads/runs/events/tool_calls/approvals/sessions/
  transcripts/usage/repos 域/worktrees/…/remote_accounts/remote_comment_refs 等）；
- **进程内的原生 runtime**：一次 run = 一个 `runtime.loop.LoopRuntime`，没有 agent 子进程
  （A01 删除了 ACP；`agent.*` 帧仍由原生 runtime 回答）；
- `runtime/tools/` 的工具在**工作区**里跑，审批经 `runtime.approvals` + `runner.policy_for`；
- **85 个经 `dispatch()` 的 WS 方法** + `subscribe` / `thread.subscribe` 两个连接级方法，
  **17 个事件 topic**（`api/frames.py::KNOWN_TOPICS`）；
- 3 条 HTTP 路由（`/`、`/api/health`、`/api/where`）；
- 远端适配器：GitHub（13 读，含可选读 fork 列表；+ 评论/PR/评审写）与离线本地 git 适配器（只读，
  可选读与写一律 `forbidden`）；AES-256-GCM vault；
- 仓库域：worktree 租约、workstream、submission/review 轮次、ff-only 集成、远端同步；
- 备份/恢复、`.vN.bak` 迁移快照、只读 `doctor`、轮转日志。

启动顺序仍是 S3 的形状，被三次改动动过：S19 把整段建设期放进 `try` 并接日志 handler，
S20 让网关 handler 跑进线程池，**C01 把就绪标记挪到迁移之后**（⑤⑥ 的顺序是硬约束，理由见
[03/server §启动七步](03-modules/server.md#顺序是有讲究的启动七步不能换) 与 06 T60）。

```
┌──────────────────────────────────────────────────────────────────────┐
│  单进程：postel-studio serve                        （前台，Ctrl+C 停） │
│                                                                      │
│  主线程 ────────────────────────────────────────────────────────────  │
│   ⓪ 删掉上一轮 SIGKILL 残留的 server.json（看见文件=内核可用）        │
│   ① 抢锁 kernel.lock（O_EXCL 原子）                                  │
│   ② bind(127.0.0.1, 0) → 内核自行选端口                              │
│   ③ 装信号处理器（SIGTERM/SIGINT）  ← 必须早于 ⑥                    │
│   ④ 写 token 文件                                                    │
│   ⑤ create_app()：各 store 构造 → migrate(state.db) 提交             │
│        ← 必须早于 ⑥（C01：SIGKILL 落在这条窗口里会留下半套 schema）  │
│   ⑥ 写 server.json（token 只放指纹；看见它 = 库已当前 + 正在听）      │
│   ⑦ uvicorn.run(sockets=[已监听的 sock])                            │
│        └─ asyncio 事件循环                                           │
│             ├─ HTTP: GET /            → 页面（每次签发一次性 ticket） │
│             ├─ HTTP: GET /api/health  → 版本/状态根                   │
│             ├─ HTTP: GET /api/where   → 本进程真实绑定                │
│             └─ WS  : /gateway/<sha16> → 帧往返（85 个方法）           │
│                   ├─ 连接级：subscribe / thread.subscribe            │
│                   ├─ 业务：dispatch() → Providers → store/service    │
│                   └─ 事件：EventHub → 每连接队列 → event 帧           │
│   ⑧ finally：等 worker 收场 → 关 store 连接 → 删 server.json/token│
│        （返回 serve() 的 finally 再删 kernel.lock）                  │
└──────────────────────────────────────────────────────────────────────┘
                               ▲
                               │ 用户点开终端里打印的 http://127.0.0.1:PORT
                               │
               ┌───────────────┴────────────────┐
               │ 浏览器（页面内联 JS，无构建链）  │
               │  · 取页面 → meta 里拿到 ticket  │
               │  · new WebSocket(...?ticket=)  │
               │  · 心跳 system.echo 判活       │
               │  · 断开 → 变红 + 灰化 + 重连   │
               │  · 左栏：Bots / 群聊 / 仓库    │
               │  · 仓库视图 8 个 tab + 聊天页   │
               └────────────────────────────────┘
```

网关路径 `wsPath` 由**状态根**的 sha256 前 16 位派生（`api/server.py::gateway_path`）：重启后
不变，旧页面拿旧路径仍连得上；真正的凭据是页面里的一次性 ticket。

## 2. 一次完整请求的路径

### 2.1 HTTP `GET /`（页面）

```
浏览器 → uvicorn → app.index()                      api/app.py::create_app（内的 index）
                      └─ gateway.TicketRegistry.issue()   api/gateway.py::TicketRegistry.issue
                      └─ render_index(version=..., ticket=..., ws_path=..., error_text=...)
                              web/assets.py::render_index
                   ← HTML（含 <meta name="postel-handshake">）
```

**每次渲染都签发一个新 ticket**（60 秒、用后即删）。页面里没有连接令牌，只有这个 ticket；
`ERROR_TEXT` 也由服务端注入（页面不保留第二份）。

### 2.2 WebSocket 首连

```
浏览器 → new WebSocket("ws://127.0.0.1:PORT/gateway/<sha16>?ticket=XXX")
       → uvicorn WS 握手 → gateway.handler(ws)                api/gateway.py::install
            ① tickets.consume(ticket) ── 失败 → ws.close(1008)（未 accept，客户端见 HTTP 403）
            ② ws.accept()
            ③ 登记到 _ACTIVE → finally 里删                （D5，可观测点）
            ④ 建本连接的 send 锁 + 事件队列 + pump 协程
            ⑤ 循环 receive_text()
```

先校验后 `accept()` 是契约：拒绝发生在握手阶段（uvicorn 翻成 HTTP 403），不是先连上再关。
**ticket 从不进日志**——日志只记「有没有」。

### 2.3 一次帧往返（`system.echo` 与业务方法）

```
浏览器  socket.send({type:req, id:"c1", method:"repo.bind", params:{...}})
   │
   ▼
gateway.handler
   ├─ len(text.encode()) > MAX_FRAME_BYTES ?   → close(4002)，不回首包
   ├─ frames.decode_incoming(text)              → ReqFrame 或 FrameError
   │     · FrameError 且 reply_id is None → 记日志 + 忽略，不断连
   │     · FrameError 且有 reply_id      → 回 ok:false 帧
   ├─ 连接级方法（不进 dispatch）
   │     · subscribe：替换本连接的 topic 集合（D11）
   │     · thread.subscribe：由 protocol 层算该线程的 topic 集合（D04b）
   ├─ asyncio.to_thread(dispatch, method, params, providers)   ← 不阻塞事件循环
   │     · system.echo / system.health
   │     · repo.*：bind/list/branches/diff/get/tree/file/readme/commits/stats/update/unbind
   │     · bot.* / folder.* / group.* / thread.* / run.* / model.* / settings.*
   │     · worktree.* / workstream.* / submission.* / review.*（D04b）
   │     · remote.*（account / pr / issue / comment）
   │     · task.* / audit.list / candidate.* / memory.* / session.get / agent.*
   │     · app.pair（本机配对） / app.update.check（U30：一次显式的 PyPI 读取，无事件、无轮询）
   │     · 其它 → raise FrameError(UNKNOWN_METHOD)
   ├─ 未预期异常 → 稳定码 INTERNAL（细节只进本地日志）；带码拒绝按码回
   └─ state.take_seq() → frames.encode_response(id, seq, data)
   ▼
浏览器  socket.onmessage → JSON.parse → 按 id 派发（心跳 id 只用来判活）
```

**事件**走另一条路：业务/编排器在线程里发布到 `orchestrator.EventHub`，hub 把
`(topic, payload)` 塞进每条订阅连接自己的队列，pump 协程用同一条 send 锁发
`frames.encode_event(topic, seq, data)`。`seq` 仍是每连接从 1 开始（D4），不是全局序号。

### 2.4 断连与重连

```
内核被杀 → 浏览器心跳失败（HEARTBEAT_INTERVAL_MS 内没回）
   → fail() → setState("disconnected","已断开")
             → 显示「重连」按钮
             → #content 加 .stale（灰化 + "数据已过期" 角标）
   → 用户点按钮 → reconnect()
       → freshTicket():
           fetch("/api/where") → 若 port != location.port → throw PORT_CHANGED
           fetch("/")         → 抠 meta ticket
       → connect(ticket) → ws.onopen → setState("connected")
```

### 2.5 `repo.bind` 的完整路径（S3 起；D04 之后仍走同一条）

```
浏览器 左栏「绑定」按钮 → request("repo.bind", {path})
   │
   ▼
gateway.dispatch → providers.repo_bind → RepositoryService.bind
   ├─ 参数校验                        非字符串/空 → INVALID_PARAMS
   ├─ Path(raw).is_absolute()         相对 / ~ → BAD_CWD
   ├─ Path(raw).resolve()             消 .. 与符号链接（D4）
   ├─ 找仓库根                        目标/.git? 裸仓库? 逐级向上? 否则 NOT_A_REPO
   │     └─ 子目录校正：/x/proj/src → /x/proj（D2）
   ├─ gitops.repo.origin_url / default_branch
   ├─ domain.models.repo_id(path)     sha256(绝对路径)[:12]，写后永不更新（S3.5 D1）
   ├─ domain.models.origin_hash(origin) 只识别"同一远端"（S3.5 D2）
   └─ storage.db.RepoStore.upsert     同路径不产生第二行；**不改写已有 repo_id**
   ▼
浏览器  重读 repo.list → 左栏一行「名称 / 默认分支」
```

**这条路径上有三处"看起来对"**：git 的 discover（T25）、`ON CONFLICT` 的次级唯一键（T26）、
断连时的空列表（T27）——都记在 06，都是实测踩出来的。

### 2.6 断连时左栏怎么变（D1 的可观测后果）

```
fail()（唯一向下出口）→ setState("disconnected","已断开")
   ├─ 右上角灯变红、#content 灰化（S2）
   └─ #repos[data-state="disconnected"]
         ├─ #repo-state：「已断开：内核没有连着，仓库列表未知」
         ├─ #repo-list 与 #repo-empty 都 **隐藏**（空 ≠ 没连上）
         └─ 输入框与按钮禁用
重连成功 → setState("connected") → #repos[data-state="ready"] → loadRepos()
```

## 3. 关键数字（改这些要连带看别处）

| 常量 | 值 | 位置 | 为什么 |
|---|---|---|---|
| `MAX_FRAME_BYTES` | 1 MiB | `api/frames.py::MAX_FRAME_BYTES` | 02b §5 / 05 §3.1 |
| `MAX_ID_LENGTH` | 128 | `api/frames.py::MAX_ID_LENGTH` | 05 §3.1 |
| `TICKET_TTL_SECONDS` | 60.0 | `api/gateway.py::TICKET_TTL_SECONDS` | 一次性握手票有效期 |
| `CLOSE_FRAME_INVALID` | 4002 | `api/gateway.py::CLOSE_FRAME_INVALID` | 帧层违规的关闭码 |
| `GRACE_SECONDS` | 5 | `api/server.py::GRACE_SECONDS` | uvicorn 优雅关闭上限 |
| `BUILD_SETTLE_SECONDS` | 0.2 | `api/server.py::BUILD_SETTLE_SECONDS` | 建设期收到停止信号的等待 |
| `LISTEN_BACKLOG` | 2048 | `api/server.py::LISTEN_BACKLOG` | bind backlog |
| `HEARTBEAT_INTERVAL_MS` | 1000 | `web/assets.py::HEARTBEAT_INTERVAL_MS` | 心跳间隔（Python 常量，注入页面 JS） |
| `RECONNECT_DELAY_MS` | 500 | `web/assets.py::RECONNECT_DELAY_MS` | 点重连后取票的延迟 |
| `CONNECT_TIMEOUT_MS` | 2000 | `web/assets.py`（页面 JS 内硬编码） | 握手超时，也算失败；见 [03/assets](03-modules/assets.md) |
| `DIR_MODE` / `FILE_MODE` | `0700` / `0600` | `storage/paths.py::DIR_MODE` / `::FILE_MODE` | 05 §4.1 |
| `GIT_TIMEOUT_SECONDS` | 5.0 | `gitops/repo.py::GIT_TIMEOUT_SECONDS` | D5：git 卡住不能拖住网关 |
| `SCHEMA_VERSION` | 11 | `storage/db.py::SCHEMA_VERSION` | 见下 |
| `BOT_NAME_RE` | `^[a-z][a-z0-9-]{0,31}$` | `domain/models.py::BOT_NAME_RE` | Bot 名字白名单（进路径前必须过） |
| `SUMMARY_MAX_CHARS` | 80 | `api/bots.py::SUMMARY_MAX_CHARS` | charter 摘要按字符截断（加 `…`） |
| `REPO_ID_LENGTH` | 12 | `domain/models.py::REPO_ID_LENGTH` | 06 §2.1 / 07 §4.1 |
| `PAGE_SIZE_MAX` / `PAGE_SIZE_DEFAULT` | 100 / 50 | `domain/protocol.py::PAGE_SIZE_MAX` / `::PAGE_SIZE_DEFAULT` | D04 caps：越界报错不夹紧 |
| `MESSAGE_MAX_CHARS` | 200 000 | `domain/protocol.py::MESSAGE_MAX_CHARS` | `thread.send` / `remote.comment.post` 正文 |
| `MENTIONS_MAX` | 10 | `domain/protocol.py::MENTIONS_MAX` | 每条消息的 mention 数 |
| `TOOL_OUTPUT_MAX_BYTES` | 1 MiB | `domain/protocol.py::TOOL_OUTPUT_MAX_BYTES` | 单次工具输出（超出带标记截断） |
| `TREE_MAX_ENTRIES` / `README_MAX_BYTES` | 1000 / 256 KiB | `domain/protocol.py::TREE_MAX_ENTRIES` / `::README_MAX_BYTES` | `repo.tree` / `repo.readme` 截断上限 |
| `FILE_MAX_BYTES` | 512 KiB | `domain/protocol.py::FILE_MAX_BYTES` | `repo.file` 的文本（帧信封装不下 1 MiB 文本） |
| `STATS_WINDOW_COMMITS` | 200 | `domain/protocol.py::STATS_WINDOW_COMMITS` | `repo.stats` 的有界走查；`window` 把窗口写进载荷 |
| `KNOWN_TOPICS` | 17 个名字的封闭元组 | `api/frames.py::KNOWN_TOPICS` | 订阅与发布的唯一白名单 |
| `ERROR_TEXT` | 07 §1.3 的全部帧错误码 | `api/errors.py::ERROR_TEXT` | 页面文案的唯一来源；表外的码不贴服务端原文 |

> `HEARTBEAT_INTERVAL_MS + RECONNECT_DELAY_MS < 3000` 是被测试断言的关系
> （S2 验收：断连 ≤3 秒可见）。改心跳间隔会连带打破这个预算。

**schema 版本史**（`storage/db.py::_MIGRATIONS`，每一步一个事务、写前 `.vN.bak`）：
v1 = S3 只有 `repos`，v2 = S3.5 加 `origin_hash`，v3 = S6 加 `bots`，v4 = S10 加 `tasks` /
`worktree_leases`，v5 = S11 加 `candidates`，v6 = S13 加 `reject_reason`，v7 = #38 删
`bots.charter_rev`，v8 = D01 会话/运行时表 + `tasks.thread_id`，v9 = D02 仓库域六表 +
`repos` 八列 + `candidates → submissions`，v10 = D03 `bots` 重建（全局身份 + 墓碑）+
`remote_accounts` / `remote_comment_refs`，**v11 = D08 模型提供商 / 模型（`providers` /
`provider_models`，密钥只存 vault 引用）**。v7 → v11 的升级、回滚与不可逆项见
[`upgrade-guide.md`](../upgrade-guide.md)。

## 4. 状态根长什么样

`$POSTEL_HOME`（缺省 `~/.postel`），目录 `0700`：

| 路径 | 所有者 | 生命周期 | 权限 | 内容 |
|---|---|---|---|---|
| `kernel.lock` | 内核 | 进程存活期间 | 0600 | `{pid, version}` |
| `server.json` | 内核 | 进程存活期间 | 0600 | 见下；**出现 = 库已是当前版本 + 正在听**（C01） |
| `token` | 内核 | 进程存活期间 | 0600 | 32 字节 hex 明文（给 CLI/测试用；页面用 ticket） |
| `state.db` | 内核 | **长期**（用户数据） | 0600 | SQLite（WAL：另有 `-wal` / `-shm`），schema v11 |
| `state.db.vN.bak` | 迁移 | 长期（升级还原点） | 0600 | 每一步迁移前的快照；**先到先得，永不覆盖**；不进备份 |
| `transcripts/<thread>.jsonl` | runtime | **长期**（用户数据） | 0600 | 只追加的消息原文（R06），先于索引行落盘 |
| `bots/<repo>/<name>/` | 内核 | **长期**（用户数据） | 目录链 0700 / 文件 0600 | Bot 的记忆空间；**只在状态根下，绝不写进用户仓库** |
| `worktrees/<repo>/<bot>/` | 内核 | 随租约 | 0700 | Bot 的 git 工作区（V02/V07）；dirty 状态保留 |
| `logs/kernel.log` / `logs/doctor.log` | 内核 / CLI | 轮转 | 0600 | 1 MiB × 3 轮转；凭据脱敏 |
| `audit.jsonl` | 内核 | 长期 | 0600 | 权限裁决 + 工具调用审计（`audit.list` 读它） |
| `settings.json` | 内核 | 长期 | 0600 | 服务端设置（theme / provider / approval 等） |
| `vault/vault.json` | 内核 | 长期 | 0600 | AES-256-GCM 加密的凭据条目 |
| `vault/master.key` | 内核 | 长期 | 0600 | 机器绑定 keyfile fallback（keyring 优先） |
| `github/account.json` | G02/D04a | 长期 | 0600 | token-free 的三态账户元数据（token 在 vault） |

**`server.json` 字段**（`api/server.py::_run` 写入）：

```jsonc
{
  "host": "127.0.0.1",
  "port": 43813,          // 内核自行分配，每次启动可能不同
  "pid": 12345,
  "apiVersion": "1",      // 破坏性协议变更时递增
  "version": "0.5.0",     // 与 --version / pyproject.toml / __version__ 同一个数（Q05）
  "stateRoot": "/home/u/.postel",
  "wsPath": "/gateway/aeddb9231080161f",   // 状态根 sha256 前 16 位，重启不变
  "tokenFingerprint": "<sha256 of token>"  // 只放指纹，不放令牌本体
}
```

**`server.json` 的出现时机是契约，不是实现细节（C01）。** 它只在 `create_app()`（各 store
构造 → `migrate(state.db)` 提交）**返回之后**才写：客户端拿它当「内核可用」的唯一信号，而
`state.db` 的迁移恰好发生在 `create_app()` 里。反过来写（先标记、后迁移）会留一条「标记已在、
schema 还没迁完」的窗口——在窗口里 SIGKILL，下一任内核会读到半套 schema（CI 实测
`no such table: worktree_leases`）→ 06 T60、[C01](../design/issues/C01-kernel-readiness-order.md)。

**除 `state.db` / `transcripts/` / `bots/` / `worktrees/` / `vault/` / `github/` / 日志审计外，
进程文件在正常退出时删除；SIGKILL 时残留，下次启动覆盖锁与 server.json。**
备份包含 `state.db` + `transcripts/` + `github/account.json`，**不含** vault / token / 快照 /
日志 / 审计（见 [`upgrade-guide.md`](../upgrade-guide.md) 的表）。

## 5. 现在还没有的东西（别去猜）

| 还没有 | 计划 | 影响 |
|---|---|---|
| routines、第三方集成/消息/通话、多空间/组织/计费 | 明确不在 70–80%（15 §1.2），E8 stretch | 架构留了事件/适配器接缝，但**没有**实现 |
| 移动/桌面壳、i18n、自动更新、跨重启常驻会话 | 同上 | 页面是单页内联 JS，无构建链 |
| 外部 MCP 客户端的 OAuth（U32） | M5 | 只有本机 bearer token 的内置 loopback MCP |
| `submitReview`（在远端 approve/request changes，U31） | M5 · **G08 已落地** | 接口与 GitHub 实现已就绪（`submitReview(number, ReviewSubmission)` + `review` 能力）；M5 的 U31 只做页面与 RPC 接线 |
| `listForks`（U04-S44） | M5 · **G08 + U04-S44 已落地** | 接口、GitHub 实现与 `repo.forks` 帧都就绪；Insights → Forks 画真实列表，本地绑定如实说「这个适配器不暴露 fork 列表」 |
| 聊天侧 `approval.requested` producer（U05-S20） | M5（U05 的后续） | 审批卡不能一键跳到提交页；页面本身已存在 |
| 密度 / 语言 / 时区 / 聊天偏好设置（U07-S19） | M5 | 控件存在但禁用并带 `M5` 标签，**不是**静默 no-op |
| 生产级 Gitee/GitCode 适配器 | 新适配器 = 实现 15 个操作 + 过 conformance（[21](../design/21-prp-adapter-seam.md)） | seam 在，只有 GitHub + 本地两个实现 |
| 订阅一个**不存在的** topic、未知方法 | — | 前者 `INVALID_PARAMS`，后者 `UNKNOWN_METHOD`；**没有占位 handler** |

**已经不在的东西**（别再按旧地图找）：ACP 客户端/`agent/` 子进程（A01 删除）、
`candidates` 作为评审单位（v9 起 `submissions` 是单位，`candidates` 只作历史兼容读）、
`bot.set_permission` 之外的第二套权限真值表（`domain/permission.py` 已无调用方）。

## 6. 读代码的最短路径

建议按这个顺序读，约 30–40 分钟能抓住主路径（行数会漂，这里不写行数；用 `wc -l` 或
`docfix tables` 看当前值）：

1. `src/postel_studio/__init__.py` — CLI 形状（`serve` / `doctor` / `version` / `backup` / `restore`）
2. `src/postel_studio/storage/paths.py` — 状态根、锁、原子写、权限、Bot 记忆空间、工作区目录
3. `src/postel_studio/api/server.py` — 生命周期；**先读模块 docstring 的启动七步**
4. `src/postel_studio/api/app.py` — 路由表 + 组合根（store/service/runtime/remote 全在这里装配）
5. `src/postel_studio/api/gateway.py` — ticket、帧分派、连接级方法、线程池、事件泵
6. `src/postel_studio/api/frames.py` — 纯函数，最好读（请求/响应/事件/错误 + topic 白名单）
7. `src/postel_studio/domain/models.py` — 纯函数：id / origin_hash / 名字 / 权限 / 状态机
8. `src/postel_studio/storage/db.py` — schema v11 迁移链 + `RepoStore` / `BotStore` / `ProviderStore` / …
9. `src/postel_studio/gitops/repo.py` — **先读模块 docstring 的三条硬约束**（只读探测）
10. `src/postel_studio/api/protocol_rpc.py` — RPC 核心的载荷与校验（D04）
11. `src/postel_studio/runner.py` + `runtime/loop.py` — 原生 runtime 的组合根与 turn loop
12. `src/postel_studio/worktree_service.py` / `submission_service.py` / `integration_service.py` — 仓库域主路径
13. `src/postel_studio/remote/adapter.py` + `remote/github/adapter.py` — PRP seam 与真适配器
14. `src/postel_studio/web/assets.py` — 页面 + 内联 JS（JS 从 `<script>` 开始看）
15. `tests/test_bind.py` — 一条真实的端到端：真实 git + 真实 SQLite + 真实 WebSocket
16. `tests/test_gateway_inprocess.py` — 看一个「真端口真连接」的测试怎么写
17. `tests/test_reverse_checks.py` — 反向验证（注入缺陷 → 已存在测试必须红），**先读文件头**
