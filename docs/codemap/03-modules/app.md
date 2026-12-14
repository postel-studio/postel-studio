# 03 · app — `src/postel_studio/api/app.py`

> 层 L3 · 161 行 · 上游：[模块索引](README.md) · 相关：[repository](repository.md) · [storage-db](storage-db.md)

## 职责

路由表。构造 FastAPI 应用，挂 3 个 HTTP 路由，并把网关挂上去。

S3 起这里还负责**构造并注入**业务能力：`RepoStore` + `RepositoryService`（S6 再加
`BotStore` + `BotService`，S7 再加 `WorktreeService`）→ `gateway.Providers`。
**加了仓库能力，但一个 HTTP 路由都没加**（S3 D1：`repo.*` 只走 WS 帧）。

## 符号表

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `API_VERSION` | 93 | `"1"`，协议版本 | `server._run` 写进 server.json；`test_server_boot.py` |
| `health()` | 96 | 内核存活应答 dict | `/api/health`、网关 `system.health`、测试 |
| `create_app(ws_path, host, port)` | 107 | 构造应用 + 构造 store/service 并注入网关（A01 + D04 的构造参数） | `server._run`、`test_gateway_inprocess.py` |
| （局部）`store = RepoStore()` | 64 | 打开 `state.db`（状态根下） | 注入链的起点 |
| （局部）`repositories = RepositoryService(store)` | 65 | `repo.bind` / `repo.list` / `repo.branches` / `repo.diff` 的实现 | `gateway.Providers` |
| （局部）`bot_store = BotStore()` / `bots = BotService(bot_store, store, protocol_store)` | 118/123 | S6：`bot.list` / `memory.charter.get` 的实现（charter 在状态根的文件里）。S7 起这一个 `BotStore` 同时给 `WorktreeService` 用；S8 的 `bot.create` / `bot.set_permission` 也在同一个 service 上。U10 起第三个参数是 D04a 的分组 store：`bot.create {folderId}` 用它判分组存在并写入（additive 入参） | `gateway.Providers` |
| （局部）`worktrees = WorktreeService(store, bot_store)` | 72 | S7：`worktree.acquire` / `list` / `release` 的实现（**不落库**，事实源是 git） | `gateway.Providers` |
| （局部）`worktree_provider = WorktreeProvider(..., checkout_limit=lambda: settings_store.read().checkout_limit)` | — | **U27**：全局 checkout 上限注入的唯一构造点。`worktree_store` 的活行由 provider 数；上限每次新建时从 `settings_store.read()` 现读，`settings.set {checkoutLimit}` 下一次分配生效。`worktree_rpc` / 编排器 / `workspace_runtime` 用的是同一个 provider 实例 | `worktree_rpc`、`workspace_runtime`、`orchestrator` |
| （局部）`close_stores()` | 86 | **S15/U10**：`app.state.close_stores`——先 `orchestrator.wait_idle()` 再逐个关闭 5 个 store；`server._run` 的 `finally` 调用（lifespan=off，不能用 on_event） | `server._run` |
| `gateway.Providers(…)`（113 个注入字段；D04 加了 40 个 RPC provider，U22 加了 `bot_import_inspect` / `bot_import`，U25 加了 `app_pair`，U30 加了 `app_update_check`，U26 加了 `bundle_export` / `bundle_import_inspect` / `bundle_import`） | 526 | 注入给网关（**唯一**构造点；S8 加了 `bot_create` / `bot_set_permission` 两个） | `gateway.install` |

### D04 追加的构造（RPC 核心）

`create_app` 多了五个可注入参数（组合根接缝）：`run_factory`（A01 生产实现；D04 测试注入真
`LoopRuntime` + R02 fake provider）、`spawn`（执行器线程；测试可同步）、`github_factory`（G02
服务；测试注入 loopback fake transport）、`provider_registry`（`model.list`）、
`approval_park`（R05 的一次性 park；同一个实例既交给 loop 等待、又交给 `run.approve` 决策）。另外构造
`ProtocolStore` / `SettingsStore` / `RepoBindingStore`（+ V01 `RepoService`）/ `RemoteAccountStore`
（启动时跑 D04a 的账户镜像迁移）/ 八个 D04 service，全部经 `gateway.Providers` 注入；
`cancel_bot_work()` 是 `bot.delete` 的「停止在飞工作」组合（M3 task + 原生 run）。
`close_stores()` 的清单同步加上 D04 的三个新 store。

**U30**：`create_app` 多一个可选的 `update_fetcher` 组合根接缝；`update =
UpdateService(update_fetcher)` 把 `update.check` 注入 `gateway.Providers.app_update_check`。
默认 fetcher 就是 `fetch_latest_release()` 的一次 PyPI GET —— 只有页面发 `app.update.check`
才调用；协议一致性测试注入一个返回运行版本的 fetcher，所以测试不碰真网。更新检查不落库、
不写 settings，也不改变 `close_stores()` 的清单。

**U26**：`create_app()` 里构造一个 `BundleService(state_root())`（`api/bundle.py`），把
`export` / `inspect_import` / `import_bundle` 三个方法注入 `Providers`。它只拿状态根，不拿任何
store：导出走 `storage.backup.create_backup`，预检走 `verify_backup`，暂存写到状态根旁的
`.imports/`——不碰运行中的 `state.db`（换入仍是 `postel-studio restore`）。

**U05-S20**：`RunsService` 多一个 `submission_link`（`(repoId, botId) → 活跃提交 id`），用与
`workspace_runtime` 同一套**晚绑定闭包**注入（`resolve_submission`）；真正实现
`find_active_submission`（`workstream_service.active_for` + `submission_service.active_for_workstream`）
在 M4 段装配完之后才赋值。审批卡的提交上下文因此来自 `submission.create` 会用的同一条工作流，
不预分配 id（没有活跃提交就是 `null`）。

**U27**：`WorktreeProvider` 多一个注入的 `checkout_limit`（`Callable[[], int]`）——组合根绑成
`lambda: settings_store.read().checkout_limit`，是**全局 checkout 上限**唯一的装配点（provider
本身不认识 settings/domain，层禁边保持不变）。每次 `_add_checkout` 现读，所以设置一改下一次
分配就换上限，不需要重启；测试/直连构造不传时无上限。

### 三个路由

| 路由 | 行 | 认证 | 返回 |
|---|---|---|---|
| `GET /` | 99 | 无 | HTML（每次渲染签发新 ticket） |
| `GET /api/health` | 116 | 无 | `{status, version, apiVersion, stateRoot, pid}` |
| `GET /api/where` | 120 | 无 | `{host, port, wsPath, pid}` |
| `WS /gateway/<sha16>` | 130（由 `gateway.install` 挂） | ticket | 帧（`system.*` / `repo.*`） |

**S3~S8 都没有加路由。** `repo.*` / `bot.*` / `worktree.*` 全走 WS，`/api/repos` 是 404
（`test_bind.py::test_no_http_route_for_repositories` 守着）。

## 关键决策与理由

### 为什么 `/` 每次请求都重新渲染

S1 时页面是**常量**，只构造一次，避免每请求拼接。S2 起必须变：每次渲染要签发一个
**一次性 handshake ticket**。所以 `index()` 现在是函数而不是预渲染字符串。

**代价**：每个 `GET /` 会往 `TicketRegistry` 里塞一个 ticket（60 秒后过期）。
**不要**把这个渲染结果缓存起来——缓存会让所有客户端共用同一个 ticket，第二次连就 403。

### `health()` 是同步函数，且被两处共用

- `/api/health`（HTTP）
- 网关 `system.health`（帧）

网关要调用它，但 `gateway.py` **不能 import `app.py`**（会成环）。解决方式：
`app.py` 把 `health` 作为 `Providers(health=health)` **注入**给网关。

> S2 初版是让 `gateway.py` 在函数体内 import `app.health`。实测那个环确实存在，
> 但**环是因为分层错了**，正确做法是注入。见 [02-layers §3](../02-layers.md#3-同层-import-的唯一例外)。

### S3：store 与 gitops 在 `create_app` 里构造、经 `Providers` 注入

```python
# api/app.py:64-65 —— 状态根下的库 + 业务对象
store = RepoStore()
repositories = RepositoryService(store)
# api/app.py:130-134 —— 注入给网关（唯一构造 Providers 的地方）
gateway.install(
    app,
    ws_path,
    tickets,
    gateway.Providers(
        health=health,
        repo_bind=repositories.bind,
        repo_list=repositories.list,
        repo_branches=repositories.branches,  # S4
        repo_diff=repositories.diff,  # S5
    ),
)
```

- **为什么在这里**：`app` 是"知道全部能力"的装配点。`gateway` 不知道仓库存在，
  `repository` 不知道 WebSocket 存在，`db` 不知道帧存在——三条向下 import 边，没有环。
- **为什么不给网关传 `RepoStore`**：网关只需要"方法 → 函数"，传库会让它认识存储层，
  下一个切片又会往里塞业务。**只注入行为，不注入数据源。**
- **S4 只加了一个注入字段**（`repo_branches=repositories.branches`）、**S5 也只加一个**
  （`repo_diff=repositories.diff`）、**S6 加了两个**（`bot_list` / `memory_charter_get`）：
  没有新路由、没有新依赖（`BotStore` 与 `RepoStore` 打开同一份 `state.db`）。
- **已收口（S15/U10）**：`app.state.close_stores` 由 `server._run` 的 `finally` 调用——先 `orchestrator.wait_idle()`
  等 worker 退尽，再逐个关闭 5 个 store；进程退出不再只靠 OS 回收。S3 时这条纪律是破的（记在
  [06 §已知未决](../06-pitfalls/era-4-sessions.md#已知未决问题) U10）；S15 补上后 U10 收口。

### 为什么 `docs_url=None, redoc_url=None, openapi_url=None`

不暴露 `/docs`、`/redoc`、`/openapi.json`。本地工具不需要，且少三条未受保护的路径。
**加路由时不要顺手把 openapi 打开。**

### `/api/where` 为什么存在，以及为什么不读 `server.json`

浏览器读不到文件系统，所以内核必须**自己说出来**它绑在哪。
但**不能读文件**——`server.json` 可能已被下一个内核实例覆盖、或已删除。
所以 `host`/`port` 由 `server._run` 在 `create_app(ws_path, host=host, port=port)` 时**注入**。

`test_where_reports_this_kernels_real_binding` 专门**删掉 server.json 之后**再问一次，
两次结果相等——这是「不读文件」的证据，不是注释。

### 响应形状不一致（有意）

| 路由 | 形状 |
|---|---|
| `/api/health`、`/api/where` | **裸对象** `{...}` |
| WS 帧 `res` | 包络 `{data, seq}`（07 §1.2） |

**HTTP 路由用 HTTP 形状，WS 帧用帧形状。** 这个边界曾被写错：S2 初版前端按
`frame.data` 读 `/api/where`，导致**同端口重连也失败**，浏览器实测才发现。

> 结论：看到「不一致」先确认是不是有意的边界，别急着统一。**但新增 HTTP 路由时，
> 保持裸对象，别再引入第三种形状。**

## 修改须知

| 如果你要… | 还必须 |
|---|---|
| 加 HTTP 路由 | 需要认证吗？本地无认证是**有意的**（05 §1.3），但别回显敏感值 |
| 加 WS 方法 | **不要在 app.py 加**，去 `gateway.dispatch()` + `Providers` 加字段 + 在这里注入（S6 的 `bot.*` 就是这么接的） |
| 加 HTTP 路由 | **先问是不是该走 WS**（S3 D1）。仓库/任务这类业务数据一律走帧，HTTP 只服务页面与 `where`/`health` |
| 改 store 的构造位置 | 它决定了 `state.db` 落在哪个状态根；测试靠 `POSTEL_HOME` 隔离，别把路径写死 |
| 改 `health()` 字段 | `07-api-contract §2.1` + `test_gateway.py::test_health_roundtrip_matches_http_health` |
| 改 `API_VERSION` | 只有**破坏性**协议变更才改（07 §5）；改前先看客户端不匹配的处理 |
| 让 app 依赖更多 gateway 内部 | 走注入，别反向 |

## 测试

| 测试 | 守什么 |
|---|---|
| `test_page_shows_version_and_state_root` | `/` 内容 |
| `test_health_payload_contains_version_and_state_root` | `health()` 字段 |
| `test_gateway_inprocess.py::test_where_reports_this_kernels_real_binding` | `/api/where` 不读文件 |
| `test_gateway.py::test_page_carries_handshake_ticket_meta` | 页面里有 ticket meta |
| `test_gateway.py::test_page_does_not_carry_the_long_term_token` | 令牌不进页面 |
| `tests/test_bind.py::test_websocket_bind_then_list_returns_the_repo` | 注入链真的通了（端到端） |
| `tests/test_bind.py::test_no_http_route_for_repositories` | 没长出 `/api/repos` |
| `tests/test_bot_charter.py::test_ws_bot_frames_match_service` | S6 的注入链真的通了（真内核 + 真 WS 帧） |


### S11 候选装配

`CandidateStore` + `CandidateService(store, candidates)` 构造后：
① 作为 `CandidateMaker` 注入 `Orchestrator`（成功路径看磁盘、固化候选）；
② `candidates.list` 注入 `gateway.Providers.candidate_list`（单条详情）。
与 S10 同一纪律：业务能力都在 L3，`app` 只装配，不写业务逻辑。
