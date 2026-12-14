# 04 · 按能力反查代码

> 上游：[README.md](README.md) · 相关：[05-change-impact](05-change-impact.md)

**用途**：当你只知道「用户能做什么」，想知道「代码在哪」时看这一页。

---

## 1. 已实现的能力（S1、S2）

### C1 · 打开页面看到内核存活

| 项 | 位置 |
|---|---|
| 用户路径 | 终端打印 `http://127.0.0.1:PORT` → 浏览器打开 |
| 打印地址 | `api/server.py:308`（`_run` 里那几行 `print`；**只在就绪之后**打印） |
| 就绪信号 | `server.json` 只在 `create_app()`（内含 `state.db` 迁移）**返回之后**才写（C01；06 T60）：看见文件 = 库已是当前 schema + 正在听 |
| 渲染页面 | web/assets/inbox.py:1222 `render_index()` |
| 路由 | `api/app.py:480` `GET /` |
| 由谁守住 | `test_server_boot.py::test_stdout_prints_clickable_loopback_url`、`::test_page_shows_version_and_state_root`、`::test_readiness_marker_waits_for_schema_migration`、`::test_readiness_marker_is_published_after_create_app` |

### C2 · 单实例保护（不重复启动）

| 项 | 位置 |
|---|---|
| 用户路径 | 已有一个内核时再启动 → 退出码 1 + `KERNEL_ALREADY_RUNNING` |
| 抢锁 | `storage/paths.py:237` `acquire_lock()` |
| 判定存活 | `storage/paths.py:206` `pid_alive()` |
| 由谁守住 | `test_server_boot.py::test_refuses_to_start_when_lock_pid_is_alive`、`::test_overwrites_stale_lock_when_pid_is_dead`、`::test_garbage_lock_is_treated_as_stale` |

### C3 · 优雅退出且不留残骸

| 项 | 位置 |
|---|---|
| 用户路径 | `Ctrl+C` 或 `kill` → 进程退出、三个文件全删 |
| 信号处理器 | `api/server.py:207` `_install_signal_handlers()` |
| 收场 | `api/server.py:337`（`_run` 的 `finally`） |
| 建设期竞态保护 | `api/server.py:70-71` `_BUILDING` / `_STOP` |
| 由谁守住 | `test_server_boot.py::test_sigterm_deletes_server_json_and_leaves_no_process`、`::test_sigint_...` |

### C4 · 页面显示连接状态（三态）

| 项 | 位置 |
|---|---|
| 用户路径 | 右上角状态灯：已连接 / 已断开 / 重连中 |
| DOM | `web/assets.py` 里 `id="status"`、`id="status-text"` |
| 状态切换 | `web/assets/motion.py:1822` `setState()` |
| 由谁守住 | `test_gateway.py::test_page_declares_status_lamp_and_three_states`（**文本断言**） |

### C5 · 断连 ≤3 秒可见 + 灰化 + 重连按钮

| 项 | 位置 |
|---|---|
| 心跳判活 | `web/assets/boot.py:350` `startHeartbeat()` |
| 唯一向下出口 | `web/assets/boot.py:260` `fail()` |
| 灰化规则 | `web/assets/shell.py:116-118` `#content.stale` / `::after` |
| 按钮显示 | `setState()` 里 `button.style.display = ...` |
| 由谁守住 | `test_gateway.py::test_server_cleans_up_connection_after_client_disconnect`（**后端侧**）、`::test_page_has_stale_rule_and_toggles_it_on_disconnect`（**文本**） |
| ⚠️ 真实 DOM 行为 | **无自动化测试**，靠人工浏览器验证 |

### C6 · 点重连恢复（端口未变时）

| 项 | 位置 |
|---|---|
| 重连入口 | `web/assets/boot.py:419` `reconnect()` |
| 取新票 | `web/assets/boot.py:338` `freshTicket()` |
| 端口校验 | `web/assets/inbox.py:1093` `PORT_CHANGED` |
| 建连 | `web/assets/boot.py:371` `connect()` |
| 由谁守住 | `test_gateway.py::test_reconnect_after_disconnect_works_without_restart`（网关侧）、`::test_frontend_reports_port_change_and_does_not_guess`（文本） |
| ⚠️ 边界 | **端口变了无法自动恢复**（D7），页面会明确告知 |

### C7 · 帧往返（`system.echo`）

| 项 | 位置 |
|---|---|
| 用户路径 | 无 UI 入口；是通道自检与心跳的基础 |
| 方法表 | `api/gateway.py:157` `dispatch()` |
| 契约行 | `docs/design/07-api-contract.md` §2.1（C11 补上：此前只在代码地图里，D06 F1 报出） |
| 编解码 | `api/frames.py:83` / `:124` |
| 由谁守住 | `test_gateway.py::test_echo_roundtrip_returns_data_and_seq`、`test_frames.py`（18 例）、`test_protocol_conformance.py::test_every_routed_method_is_documented`（不再有 `ROUTED_OUTSIDE_07` 例外） |

### C8 · 连接认证（一次性 ticket）

| 项 | 位置 |
|---|---|
| 签发 | api/gateway.py:60 `TicketRegistry.issue()`（在 `app.index()` 里调用） |
| 消费 | `api/gateway.py:69` `consume()` |
| 页面注入 | `web/assets.py` 的 `<meta name="postel-handshake">` |
| 拒绝握手 | `api/gateway.py:575` → HTTP 403 |
| 由谁守住 | `test_gateway.py::test_ticket_is_single_use`、`::test_missing_ticket_is_rejected_with_403`、`::test_forged_ticket_is_rejected_with_403` |

### C9 · 内核告知自己的位置（`/api/where`）

| 项 | 位置 |
|---|---|
| 路由 | `api/app.py:480` |
| 数据来源 | `create_app(ws_path, host=, port=)` 注入的**本进程真实绑定** |
| 由谁守住 | `test_gateway_inprocess.py::test_where_reports_this_kernels_real_binding`（删掉 server.json 后仍答同样值） |

### C10 · 凭据不进日志 / 不进页面

| 项 | 位置 |
|---|---|
| WS 访问日志脱敏 | `api/server.py:124` `_WsQueryRedactor` |
| 内核 logger 挂载 | `api/server.py:142` `log_config()` |
| token 不进 server.json | `api/server.py:304`（只放 `tokenFingerprint`） |
| 由谁守住 | `test_gateway.py::test_ticket_never_reaches_kernel_logs`、`::test_page_does_not_carry_the_long_term_token`、`test_server_boot.py::test_server_json_does_not_carry_secrets_or_token` |

### C11 · 绑定本地仓库（`repo.bind`）—— S3

| 项 | 位置 |
|---|---|
| 用户路径 | 左栏输入框粘绝对路径 → 点「绑定」→ 左栏出现「名称 / 默认分支」 |
| 前端入口 | `web/assets/inbox.py:1236` `submitBind()`（真 `<form>`，回车也可） |
| 方法表 | `api/gateway.py:163` `dispatch()` 的 `repo.bind` 分支 |
| 业务编排 | api/repository.py:205 `RepositoryService.bind()` |
| 路径校验 | 相对 → `BAD_CWD`；`resolve()`（`api/repository.py` 的 `bind`） |
| **`.git` 判定** | api/repository.py:123 `_inside_git_dir(root, target)`（T29/T31：看**相对仓库根**的那一段；粘 `.git` / `.git/objects` → `NOT_A_REPO`，但父目录叫 `.git` 的合法仓库照绑） |
| **子目录校正** | `api/repository.py:_bindable_root()`（D2，见 06 T25） |
| 探测 | gitops/repo.py:275 `origin_url()`、`:289` `default_branch()` |
| id | `domain/models.py:127` `repo_id(path)`——**只看路径**，写后永不更新（S3.5 D1，U9 已结案） |
| origin 识别 | `domain/models.py:114` `origin_hash()` → `repos.origin_hash`（D2；帧层**不暴露**） |
| 落库 | `storage/db.py:2322` `RepoStore.upsert()`（同路径不产第二行；`repo_id` 只 INSERT 时写） |
| 由谁守住 | `tests/test_bind.py`：**52 个 `def test_` → 59 个用例**（参数化展开），真实 git + 真 SQLite；S3.5 加的稳定性/迁移用例见 `storage-db.md`；端到端 `test_websocket_bind_then_list_returns_the_repo` |
| ⚠️ UI 行为 | pytest 里只有文本断言；验收 1–4 由 `node tools/acceptance/s3_bind.mjs` 在真实 Chrome 里跑（T9） |

### C12 · 左栏仓库列表（`repo.list`）

| 项 | 位置 |
|---|---|
| 用户路径 | 页面加载 / 重连成功后自动拉一次 |
| 前端 | `web/assets/motion.py:2009` `loadRepos()` → `:12668` `renderRepos()` |
| 方法表 | `api/gateway.py:165` |
| 业务 | api/repository.py:201 `RepositoryService.list()` |
| 读库 | `storage/db.py:1864` `RepoStore.list()`（`ORDER BY added_at, repo_id`） |
| 由谁守住 | `test_bind.py::test_list_returns_array_payload_with_camel_case_keys`、`::test_data_survives_reopening_the_store` |

### C13 · 「没连上」与「没有仓库」可区分（D1）

| 项 | 位置 |
|---|---|
| 用户路径 | 内核不在 / 断连时，左栏仓库区显示「已断开：内核没有连着，仓库列表未知」，**不显示**空态 |
| 状态源 | `web/assets/motion.py:1851` `setRepoState()` → `#repos[data-state]` |
| 显隐规则 | `web/assets.py` 里 `#repos[data-state=…]` / `.rail-sec[data-state=…]` 的 CSS（**不是** JS 逐个开关，见 06 T8/T27） |
| 由谁守住 | `tools/acceptance/s3_bind.mjs` 的 `CHECK D1 …` 四行（CDP 断网 → 读 DOM → 恢复 → 点重连，见 06 T27） |

### C14 · 点仓库 → 看到分支列表（`repo.branches`）—— S4

| 项 | 位置 |
|---|---|
| 用户路径 | 点左栏仓库行（鼠标，或聚焦后 `Enter`/`Space`）→ 主区分支面板列出该仓库的**本地**分支：当前分支带「当前」徽章、每个 8 位 sha、有 upstream 才显示 |
| 前端入口 | `web/assets/inbox.py:1210` `selectRepo()` → `:13067` `loadBranches()` → `:13023` `renderBranches()`；断连/切换的收口是 `:3417` `resetBranches()` |
| DOM 契约 | `#branches[data-state]`（idle/loading/ready/error）+ `#branches-title` / `#branch-list` / `#branch-empty` / `#branches-error`（D6） |
| 方法表 | `api/gateway.py:167` `dispatch()` 的 `repo.branches` 分支 |
| 业务编排 | api/repository.py:269 `RepositoryService.branches()`；`repoId` → 允许根走 `:250` `_require_repo()`（与 `get()` / `diff()` 共用） |
| 探测 | gitops/repo.py:308 `list_branches()`：一次 `for-each-ref refs/heads/`、`%00` 分隔四字段（D2/D3） |
| 三态 | `list`（空 = 空仓库，**成功**）/ `None`（不是仓库/路径没了 → `REPO_NOT_BOUND`）/ 抛 `GitUnavailableError`·`GitTimeoutError`（D4/D5） |
| 载荷 | `{name, sha(8 位), isCurrent, upstream}` 四字段（D1）；截 8 位发生在 `api/repository.py` 边界 |
| 由谁守住 | `tests/test_branches.py` **23 个用例**（真 git + 真 SQLite + 真 WS 帧，零 mock 解析）：D7 第 1–10 行 + 页面契约 5 条 |
| ⚠️ UI 行为 | pytest 里只有文本断言；验收 1–5 与 D6 由 `node tools/acceptance/s4_branches.mjs` 在真实 Chrome 里跑（T9） |

### C15 · 点分支 → 看到 diff（`repo.diff`）—— S5

| 项 | 位置 |
|---|---|
| 用户路径 | 点主区分支行（鼠标，或聚焦后 `Enter`/`Space`）→ 该分支与**默认分支**的差异：`N 个文件 · +X −Y` 统计 + 逐行着色的 patch；也可在 `#diff` 面板手填两个 ref 对比 |
| 前端入口 | `web/assets.py` 的 `#diff` 面板：`selectBranch()` / `submitDiff()` / `requestDiff()`；断连/切仓库收口是 `resetDiff()` |
| DOM 契约 | `#diff[data-state]`（idle/loading/ready/error）+ `#diff-title` / `#diff-base` / `#diff-head` / `#diff-stat` / `#diff-patch` / `#diff-truncated` / `#diff-error`（S5 D9） |
| 方法表 | `api/gateway.py:169` `dispatch()` 的 `repo.diff` 分支 |
| 业务编排 | `api/repository.py:317` `RepositoryService.diff()`：形状 → 路径存活 → 解析 ref → stat/patch → 截断 + camelCase（D7 的顺序就是契约） |
| 探测（L0） | gitops/repo.py:364 `resolve_commit()`（唯一把用户 ref 送进 git 的地方，D2）、`:477` `diff_stat()`、`:518` `diff_patch()` |
| 三点语义 | `base...head`（共同祖先 → head）：只报 head 改了什么，不把 base 在分支点之后的提交算进来（D1） |
| 确定性 | `DIFF_FLAGS`（`--no-color` / `--no-ext-diff` / `--no-textconv` / `--no-renames` / `--unified=3`）+ `-c core.quotePath=false`：用户配置改不动输出（D4，T34） |
| 截断 | `maxChars ∈ [1000, 200000]`、缺省 100k、**越界报错不夹紧**；`truncated` 只影响 patch，`stat` 描述完整差异（D6） |
| 错误码 | `INVALID_PARAMS` / `REPO_NOT_BOUND`（含路径没了，先于 ref 判）/ `BAD_REF`（解析不到、无共同祖先）/ `ADAPTER_UNAVAILABLE` / `INTERNAL` / `NOT_SUPPORTED`（非 UTF-8 ref 名）—— 07 §1.3 既有码，**一个不新增**（D7） |
| 由谁守住 | `tests/test_diff.py` **47 个用例**（真 git + 真 SQLite + 真 WS 帧）：D10 第 1–21 行 + 页面契约 7 条；反向注入 5 条在 `tests/test_reverse_checks.py` |
| ⚠️ UI 行为 | pytest 里只有文本断言；D11 的 10 条由 `node tools/acceptance/s5_diff.mjs` 在真实 Chrome 里跑（T9） |

### C16 · 左栏看到 Bot 与它的 charter（`bot.list` / `memory.charter.get`）—— S6

| 项 | 位置 |
|---|---|
| 用户路径 | 左栏「Bots」区在选中仓库后列出该仓库的 Bot（名字 / 权限徽标 / 职责摘要）→ 点它（鼠标或 `Enter`）→ 主区「Charter」面板显示 charter 全文与记忆目录**绝对路径**。S6 时这里的 `builder` 是内核播种的；**S8 起由人新建**（C18） |
| 前端入口 | `web/assets.py` 的 `#bots` / `#charter` 面板：`loadBots()` / `selectBot()` / `loadCharter()`；断连 / 切仓库的收口是 `resetBots()` / `resetCharter()` |
| DOM 契约 | `#bots[data-state]` / `#charter[data-state]` + `li[data-bot-id]` / `.bot-name` / `.bot-permission` / `.bot-charter-summary` / `#charter-memory` / `#charter-content`（S6 D8） |
| 方法表 | `api/gateway.py:171` `bot.list` / `api/gateway.py:177` `memory.charter.get` |
| 业务编排 | `api/bots.py:115` `BotService`：摘要五条与 `charterRev`（D5）、错误码（D6）。**S8 删掉了惰性播种**——`bot.list` 现在是纯读（C18） |
| 数据 | `storage/db.py:2148` `BotStore`（v3 的 `bots` 表；v7 删了 `charter_rev`，#38）；charter **正文在文件**：`storage/paths.py:310` `ensure_memory_space` / `storage/paths.py:329` `read_charter` |
| 安全 | 记忆目录 `<状态根>/bots/<repo_id>/<name>/`：目录 `0700`、`charter.md` `0600`（D3 / T38）；名字白名单 + resolve 越界断言 |
| 错误码 | `INVALID_PARAMS`（repoId / botId 形状错、botId 查不到）/ `REPO_NOT_BOUND`（repoId 查不到）/ `INTERNAL`（记忆目录读写失败）——07 §1.3 既有码，**一个不新增** |
| 由谁守住 | `tests/test_bot_charter.py`（真 SQLite + 真文件 + 真 WS 帧）：D11 第 1–14 行；反向注入 5 条在 `tests/test_reverse_checks.py`。S8 把「首次列表即播种」那条改写成「先建后读」 |
| M1 收口 | `scripts/accept_m1.py` 一条命令跑通 S1–S6 + 家具 + **R1/R2**（真内核 / 真 git / 真 WS / 假 provider，零凭据）：R1 断言流式 `text.delta`、一次 `tool.started`/`tool.done(ok)` 的文件真的落在**分配的工作区**里、审计 `source=runtime`；R2 断言 `task.cancel` → `cancelled` 且不再问模型。由 `tests/test_accept_m1.py` 子进程验收 |
| ⚠️ UI 行为 | pytest 里只有文本断言；D8 的 DOM 行为由 `node tools/acceptance/s6_bots.mjs` 在真实 Chrome 里跑（T9） |

### C17 · 分配 / 回收工作区（`worktree.acquire` / `list` / `release`）—— S7

| 项 | 位置 |
|---|---|
| 用户路径 | 选中仓库 → 在基础分支输入框（预填默认分支）点「分配工作区」→ 页面显示**路径 / 分支 / Bot**，磁盘上真有那个 worktree → 点「回收工作区」→ 目录消失、`git worktree list` 里不再出现（分支保留） |
| 前端入口 | `web/assets.py` 的 `#workspace` 卡片：`loadWorkspace()` / `submitWorkspace()` / `releaseWorkspace()`；断连 / 切仓库的收口是 `resetWorkspace()` |
| DOM 契约 | `#workspace[data-state]` + `#workspace-form` / `#workspace-base` / `#workspace-acquire` / `#workspace-bot` / `#workspace-path` / `#workspace-branch` / `#workspace-release` / `#workspace-empty` / `#workspace-error`（S7 D9） |
| 方法表 | `api/gateway.py:291` 的 `worktree.acquire` / `worktree.list` / `worktree.release` 三个分支 |
| 业务编排 | `api/worktrees.py:77` `WorktreeService`：复用/修复/创建状态机（D7）、Bot 归属校验、错误码（D6）——**不落库**（D4） |
| 写面（L0） | `gitops/worktrees.py:141` `add_worktree` / `:168` `remove_worktree` / `:177` `prune_worktrees`——**S7 起内核唯一会写用户仓库的地方**，允许清单见 S7 D5；V04 在同一允许清单上加 `:256` `squash_branch`（`commit-tree` + CAS `update-ref`，提交压成一个 commit） |
| 路径 | `storage/paths.py:352` `worktree_dir()` / `:360` `ensure_worktree_parent()`：`<状态根>/worktrees/<repo_id>/<bot>/`，白名单 + resolve 越界断言（D2） |
| 错误码 | `INVALID_PARAMS` / `REPO_NOT_BOUND` / `BAD_BASE_REF`（既有）+ **`WORKTREE_CONFLICT`（S7 新增）** / `ADAPTER_UNAVAILABLE` / `INTERNAL` / `NOT_SUPPORTED`（07 §1.3） |
| 安全 | 工作区只在状态根下（绝不在用户仓库工作目录里）；**不 `--force`**、不删分支、不 reset；脏工作区回收被拒且文件原样保留（D5） |
| 由谁守住 | `tests/test_worktree.py` **35 个用例**（真 git + 真 SQLite + 真目录）；反向注入 4 条在 `tests/test_reverse_checks.py`（S7 #1–#4） |
| ⚠️ UI 行为 | pytest 里只有文本断言；D9 的 DOM 行为由 `node tools/acceptance/s7_worktree.mjs` 在真实 Chrome 里跑（T9） |

### C18 · 人建一个 Bot，并定它的权限（`bot.create` / `bot.set_permission`）—— S8

| 项 | 位置 |
|---|---|
| 用户路径 | 左栏「新建 Bot」→ 填名字、选权限（L0/L1/L2/L2+）→ 它出现在 Bots 区、徽标就是选的级别 → 刷新后仍在 → 点开它，在 charter 面板里改权限，左栏徽标跟着变 |
| 前端入口 | `web/assets.py` 的 `#bot-new` / `#bot-create-form` 与 `#charter-permission`：`openBotCreate()` / `submitBotCreate()` / `submitPermissionChange()` |
| DOM 契约 | `#bot-create-name` / `#bot-create-permission` / `#bot-create-submit` / `#bot-create-cancel` / `#bot-create-error` / `#charter-permission`（S8 D8）；两个下拉**都只有四个选项**，`L3`/`L4` 连灰掉都不出现 |
| 方法表 | `api/gateway.py:173` `bot.create` / `api/gateway.py:175` `bot.set_permission` |
| 业务编排 | `api/bots.py:131` `BotService.create`（七步、先判后写）/ `api/bots.py:169` `BotService.set_permission` |
| 数据 | `storage/db.py:2234` `BotStore.set_permission`；**无迁移**（`bots` 表 v3 已在）；权限阶梯在 `domain/models.py:145` `Permission` |
| 安全 | 名字白名单（06 §2.2）在**碰磁盘之前**判；错误文案是常量、不回显输入（05 §4.2）；权限只能由人发起（05 §2.3），而「人」就是这条 WS 入口 |
| 错误码 | `ALREADY_EXISTS`（**S8 新增**，409，撞名）/ `NOT_SUPPORTED`（L3/L4、`agentKind` 给名字）/ `INVALID_PARAMS` / `REPO_NOT_BOUND` / `INTERNAL` |
| 由谁守住 | `tests/test_bot_create.py`（真 SQLite + 真文件 + 真 WS 帧，56 个用例）；4 条反向注入（白名单 / 可授予集合 / 默认 L1 / 播种复活） |
| ⚠️ UI 行为 | `node tools/acceptance/s8_create_bot.mjs` 在真实 Chrome 里跑：空态 → 表单 → 建 → 非法名字 → 撞名 → Escape → 回车 → 刷新 → 改权限（T9 的同一课） |
| 未做 | **权限尚未被强制执行**（S16 的权限门）；`agentKind` 只收 `null`（S9 才验证通道）；改名 / 删除是后续切片 |

### C19 · 点「检测 Agent」→ 看到原生 runtime 的通道与能力清单（`agent.list` / `agent.capabilities`）—— S9 / A01 改写

| | |
|---|---|
| 用户路径 | 主区顶部点「检测 Agent」→ 显示 `通道：native`、`Agent：Postel native runtime <版本>`、`protocolVersion：native/1`、实测耗时、以及能力 flag；没配模型凭据时显示可重试的错误（`ADAPTER_UNAVAILABLE`）。**不再有 30 秒握手等待**：A01 删掉了 ACP 子进程 |
| 前端入口 | `web/assets.py` 的 `#agent` 卡片：`detectAgent()`（:2600）/ `renderAgent()`（:2563）/ `resetAgent()`（:2553）/ `agentErrorText()`（:2543）——A01 不改页面（帧名/字段名保持） |
| DOM 契约 | `#agent[data-state]`（idle/loading/ready/error）+ `#agent-state` / `#agent-detect` / `#agent-error` / `#agent-detail` / `#agent-kind` / `#agent-version` / `#agent-protocol` / `#agent-elapsed` / `#agent-flags`（S9 D9）；卡片在 `#branches` **之前** |
| 方法表 | `api/gateway.py:305` `agent.list` / `api/gateway.py:307` `agent.capabilities`（**帧名未变**） |
| 业务编排 | `api/agents.py:60` `AgentsService`：`list`（:66，一条 `native` 通道 + 配置事实）/ `capabilities`（:76，不握手、不联网） |
| 组合根（L2） | `runner.py:136` `ProviderConfig`（环境变量读法，缺凭据不失败）/ `runner.py:198` `build_provider`（run 时才构造） |
| 能力从哪来 | **配置 + 注册表**：`NATIVE_CAPABILITIES`（tools/streaming）与 `ProviderConfig`；不再解析外部应答，因此不存在「空对象当不支持」的摊平陷阱（T42 的历史） |
| 安全 | 帧里给 `target` 一律 `NOT_SUPPORTED`（不许指定可执行文件，S9 D5 在原生下更该守）；本模块只读 `ProviderConfig.available`，**不读 secret** |
| 错误码 | `ADAPTER_UNAVAILABLE`（未配置凭据）/ `INVALID_PARAMS` / `NOT_SUPPORTED`——**一个不新增**；`ADAPTER_TIMEOUT` 不再是本面板的答案 |
| 由谁守住 | `tests/test_agents_native.py`（载荷/缺凭据/非法 agentKind/target）+ `tests/test_a01_no_acp.py`（boot 后 `sys.modules` 无 ACP） |
| ⚠️ UI 行为 | `node tools/acceptance/s9_agent.mjs` 等浏览器脚本**仍按 ACP 写**（`command -v opencode`、`agent_env.py` 的凭据快照、`acp-stdio` 断言），A01 之后它们没有消费方——重写是 U lane 的活，状态记在 `tools/acceptance/README.md` 与 A02 spec §7 |
| 未做 | 不建会话、不发 prompt；`bot.agentKind` 仍不可写；检测结果不落库（D12） |

### C20 · 聊天优先壳的左栏三段（`bot.list` / `folder.list` / `group.list` / `repo.list`）—— U01a

| 项 | 位置 |
|---|---|
| 用户路径 | 打开页面：左栏三段（Bots 按分组折叠 / 群聊 / 仓库）显示真实数据；点行驱动主区；分组折叠状态跨刷新保留 |
| 前端 | `web/assets/motion.py:1293` `loadRail()` → `:4783` `setRailState()` → `:4962` `renderRailBots()` / `:4995` `renderRailGroups()` / `:4683` `renderRailRepos()` |
| 折叠 | `.bot-folder.closed` 类开关 + `web/assets/shell.py:2822` `setRailFolderCollapsed()` → `localStorage["postel.rail.folders"]`；顺序由 `folder.list` 的 `position` 决定 |
| 四态 | 每段 `data-state ∈ loading/ready/empty/error/disconnected`；显隐由 `.rail-sec[data-state=…]` 的 CSS 决定（T8）；断连走 `:1797` `resetRail()` |
| 方法表 | `api/gateway.py:285` `repo.list` / `:284` `bot.list` / `:336` `folder.list` / `:344` `group.list`；U22 的 `bot.import*` 紧随 `bot.delete` |
| 由谁守住 | `tests/test_rail_shell.py`（文本契约）；**真实行为**由 `node tools/acceptance/u01a_shell.mjs` 在真 Chrome 里跑（50 项 CHECK，含真 SIGKILL 断连与刷新后折叠状态） |
| 过渡区 | M3 的 12 个面板原样留在 `<section id="workbench">`；U02–U07 吸收、U09 删除（规格 D9） |

### C21 · 聊天优先壳的后半边（拖拽 / 菜单 / 弹窗 / 右栏收起 / toast）—— U01b

| 项 | 位置 |
|---|---|
| 用户路径 | 把 Bot 从一个分组拖到另一个（FLIP 动效 + 计数 + 刷新后仍在）；`+` 菜单五条（导入是禁用的 M5）；四个居中创建弹窗（真帧创建）；右栏收起后对话列变宽；toast 2.4s 消失 |
| 拖拽 | `web/assets/motion.py:84` `dragAfterElement()` + `:10819` `playRowFlip()`（内联 FLIP，`.18s`/`260ms`）+ `:10941` `commitRowMove()`（唯一写口） |
| 持久化 | 跨分组 → 帧 `bot.update{botId,folderId}` → 延迟重读 `bot.list`；**没有帧**的三种移动（同列排序 / 拖出分组 / 群聊与仓库排序）→ `:2163` `scheduleRailRevert()` 还原 + toast（规格 §2 D3 / §8 的 D04 缺口） |
| 键盘 | `:2434` `moveRowWithin()` / `:2449` `moveRowAcrossFolder()`（`Alt+↑/↓`、`Alt+Shift+↑/↓`），与拖拽共用同一套 FLIP 与提交口 |
| `+` 菜单 | `#newmenu`（`:2530` `filterNewMenu()` 真筛）+ `:2545` `openNewMenu()` / `:2553` `closeNewMenu()`；`导入智能体` = `disabled` + `M5`（Q12） |
| 弹窗 | `:2624` `openDialog()` / `:2636` `closeDialog()`（`popOut .14s`，Q5）；三个真帧创建：`bot.create` / `folder.create` / `group.create`+`group.members.add` / `repo.bind` |
| 右栏 | `:3161` `applySideState()` 只写 `body.side-hidden`；`:3149` `syncSideToggles()` 同步 `.on`/`title`；状态存 `localStorage["postel.side.hidden"]`（按界面） |
| 由谁守住 | `tests/test_u01b_shell.py`（文本契约 + 真帧往返）；**真实行为**由 `node tools/acceptance/u01b_shell.mjs` 在真 Chrome 里用真鼠标跑（106 项 CHECK：FLIP 首末帧、实测对话列变宽 344px、弹窗居中 ±1px、toast 2.4s） |

### C22 · 设置弹窗：五个真设置 + `M5` 禁用其余 + 活的 `system` 主题 —— U07

| 项 | 位置 |
|---|---|
| 用户路径 | 左栏页脚齿轮 → 居中 7 面板设置；改提供商/模型、审批模式、每个仓库的评审策略、看记忆与工作区事实、切外观；刷新后仍在 |
| 入口 | `web/assets/shell.py:1899` `#open-settings`（**唯一**入口，U07-S21）；面板 `:2032` `#settings-modal` |
| 服务端持久化 | 提供商/模型/审批 → `settings.set{defaultProvider, defaultModel, defaultApprovalMode}`（`api/protocol_rpc.py:386`，落 `<状态根>/settings.json`，D17）；评审策略 → `repo.update{repoId, reviewPolicy}`（`api/repo_rpc.py:121`，`repos` 列） |
| 只读事实 | 记忆 = `bot.list` + `memory.charter.get`（`:7615` `openCharter()`，只进 `textContent`）+ `memory.context.preview` 预算（分母 64 KiB，`memory/inject.py`）；工作区 = `worktree.list` 计数 + 注入的真实状态根 |
| 主题 | `web/assets/settings.py:1033` `applyTheme()`（存模式 → 写 `html[data-theme]`）+ `:7264` `bindSystemTheme()`（Q14：`matchMedia` change 监听，OS 一翻当场重画）+ `<head>` 引导（`:91-101`，首帧不闪错） |
| `M5` | 流式回复 / 自动加载网络图片：**真 `disabled` + `M5` 标签**，无 handler、Tab 跳过（U07-S18/S22/S23/S24）。（侧栏密度、语言、时区、四个聊天开关已由 U07-S19 接线；**连接应用**由 **U25** 接线：`app.pair` + 弹窗，不再是 M5 项；**检查更新**由 **U30** 接线：`app.update.check` + 三态结果，不再是 M5 项；**自定义审批规则**由 **U28** 接线：`approvalRules` + 规则编辑器，不再是 M5 项；**本机身份**与 **checkout 上限**由 **U27** 接线：`settings.set {localIdentity}` / `{checkoutLimit}` + 真编辑器，不再有 `st-tag m5`，见 C83；**导出 / 导入**由 **U26** 接线：`bundle.export` / `bundle.import.inspect` / `bundle.import` + 数据段的真按钮，不再是 M5 项。） |
| 会话纪律 | `settingsWritable` 只在连上且拿到 `settings.get` 后为真；断连 → 「已断开：设置未知」+ 全禁用（不静默保留）；写帧一次一个，失败按码回滚（`:14886` `saveSettings()`） |
| 缺的键 | `SETTINGS_KEYS` 只有三个（`domain/protocol.py:82`）：外观/密度/语言/时区/聊天偏好**没有服务端键** → 外观走 `localStorage["postel.theme"]`（原型同款），其余 M5；Q24 记录缺口 |
| 由谁守住 | `tests/test_u07_settings.py`（文本契约 + 真帧 round trip + 坏文件退默认）；**真实行为**由 `node tools/acceptance/u07_settings.mjs` 在真 Chrome 里跑（32 项 CHECK：两档视口居中、7 项导航、控件度量、system 跟着 emulatedMediaFeatures 当场变、两套对比度、真 disabled、刷新后仍在、断连=未知、三条关闭路径、纯键盘）；反向注入 U07 #1/#2 |

### C23 · 检查更新：一次显式的 PyPI 读取，三态如实 —— U30

| 项 | 位置 |
|---|---|
| 用户路径 | 设置 → 更新 → 点「检查更新」→「有新版 x.y.z」+ `uv tool install --upgrade postel-studio`，或「已是最新」，或「查不到：…（原因）」 |
| 帧 | `app.update.check`（07 §4.14.8）：无参数；`{state, currentVersion, latestVersion, upgradeCommand, reason}` |
| 实现 | `api/update_rpc.py::UpdateService.check` / `fetch_latest_release`：一次 GET `UPDATE_RELEASE_URL`（PyPI JSON 的 `info.version`）；`POSTEL_UPDATE_URL` 仅从进程环境覆盖；`gateway.Providers.app_update_check` ← `api/app.py` 注入 |
| 页面 | `web/assets/settings.py` `UPDATE_SCRIPT`：`#st-update-check`（`data-wired="update"`）只在 click 时发一次帧；结果 `#st-update-result`（`role=status` / `data-state`）；命令 `#st-update-command` 只显示、不执行；没有定时器、没有加载即查；在途按钮禁用 + `updateChecking` 守卫 |
| 诚实 | 只有 `update-available` / `up-to-date` / `unknown`；`unknown` 的 `reason` 闭集 `offline` / `timeout` / `blocked` / `http-error` / `malformed`。只有确认的 `up-to-date` 才写「已是最新」；其余一律「查不到」 |
| 日志 | 只写 `scheme://host:port/path`（`safe_target`）：query / fragment / userinfo 不进日志；失败行只带 reason |
| 由谁守住 | `tests/test_u30_update_check.py`（服务 / 本地 HTTP 桩 / caplog / 真内核 opt-in / node 探针）· `tests/protocol_cases.py`（`app.update.check`）· `tests/test_protocol_conformance.py`（注入 fetcher，不碰真网）· `tools/acceptance/u07_settings.mjs#U30-S01`（本地发布源桩）；反向注入 U30 #1–#4 |

### C24 · 导出 / 导入：可校验的状态包（`bundle.export` / `bundle.import.inspect` / `bundle.import`）—— U26

| 项 | 位置 |
|---|---|
| 用户路径 | 设置 → 通用 → 数据：导出数据把当前状态根打成 `.postelbundle`；导入数据先预检（版本 / schema / 校验和 / 冲突），冲突需二次确认，通过后暂存一份 D05 备份并给出 `postel-studio restore` 命令 |
| 导出 | `api/bundle.py::BundleService.export` → `storage.backup.create_backup` → zip（`manifest.json` + `manifest.files`）；默认 `<state-root>.bundles/<UTC>.postelbundle`，撞名 `-2`，目标存在 / 在状态根里 / 相对路径都拒 |
| 预检 | `BundleService.inspect_import`：白名单解包（`storage.backup.safe_payload_path`）→ `verify_backup` → 条目集 == manifest → `_conflicts`；内容问题以 `valid:false` + `code` + `reason` 返回（`BUNDLE_INVALID` / `BUNDLE_CORRUPT` / `BUNDLE_INCOMPATIBLE`） |
| 导入 | `BundleService.import_bundle`：重跑预检；冲突没 `confirm:true` → `BUNDLE_CONFLICT` 零写入；通过后写 `<state-root>.imports/<stamp>/`（manifest 最后），返回 `nextCommand`；**不热替换活的 state.db**（D05 D1） |
| 页面 | `web/assets/settings.py` 数据段：`#st-data-export(-path)` / `#st-data-import(-path)` / `#st-data-note`（`data-state`）；旧 M5 标签摘掉 |
| 由谁守住 | `tests/test_u26_data_bundle.py`（真 SQLite + 真 zip + 攻击 / 上限 / 零字节）、`tests/test_protocol_conformance.py`（三帧形状 + 拒绝）、`tests/reverse_checks/protocol.py` 的 U26 #1–#4、`tools/acceptance/u07_settings.mjs#U26-S01…S05`；规格 `docs/design/issues/U26-data-bundle.md` |

### M2 收口 · 派活 → 候选 → 批准一条命令验收（S14 / A02 重写）

> **A02 已改写完毕**：这个脚本不再是 ACP 时代的那份。内核由 `scripts/accept_kernel.py` 起
> （产品自己的 `serve()`，只注入模型 seam），模型由 plan 驱动的 R02 `FakeProvider` 回答，
> **不需要 `opencode`、不需要任何凭据、不联网**。A03 加的「现状标注」在这里失效了，留作历史。

| | |
|---|---|
| 验收入口 | `uv run python scripts/accept_m2.py`：真内核子进程 + 真 WS，十步 `✓ <step> (<sec>s)`；成功 `M2 OK (10/10 steps)`，失败 `M2 FAILED at <step>` + 非零退出 |
| 十步 | 建临时仓库 → `repo.bind` → `bot.create` → `worktree.acquire` → `agent.list`/`agent.capabilities`（**原生通道**）→ `task.dispatch` → `task.status` 等终态 → `candidate.list` 见候选 → `repo.diff(base=baseSha,head=headSha)` 非空且内容就是工具写的那一行 → `candidate.approve` 后复读 `reviewState == approved` |
| 模型（A02 D1/D3） | 内核由 `scripts/accept_kernel.py` 起（产品自己的 `api.server.serve()`，只注入 `create_app(provider_factory=…)`）；模型脚本是 plan JSON（`POSTEL_ACCEPT_PLAN`），每轮由 R02 的 `FakeProvider` 执行，事件流与模型轮次写进 `POSTEL_ACCEPT_TRACE`。**没有凭据、不联网**：真实 key 变量从子进程环境移除，base URL 指向关闭端口 `http://127.0.0.1:9/v1` |
| 证据 | 派活那一步同时断言：候选里 1 个文件、diff 里是工具写的内容、审计有 `fs.write` 的 `ALLOW` 行且 `source="runtime"`、trace 里这次运行的模型轮次全是假 provider 服务 |
| 真模型（A02 A02-A5） | `POSTEL_ACCEPT_REAL_MODEL=1` 时额外跑一轮**不注入任何 seam** 的 `postel-studio serve`；没开 → `SKIP 真模型: <原因>` + `跳过 1 项：真模型`，**绝不算通过**；开了但没凭据/跑不通 → `M2 FAILED` |
| 清理（D6） | `worktree.release` + 内核 SIGTERM→SIGKILL + 删临时目录；验证无残留进程与目录，失败计入 `M2 FAILED at 清理` |
| 由谁守住 | `tests/test_accept_m2.py`：子进程真跑（绿 / 零凭据 / 单步失败 / 不碰真实 HOME / 清理 / 静态契约）；`scripts/accept_m2.py` 每步自带断言 |
| 边界 | `src/` 零改动（A02 只改 `scripts/` 与 `tests/`）；不新增帧方法、错误码、依赖 |

### M3 收口 · 重启恢复 / 越权拦截 / 上下文 / 空态 / doctor（S20 / A02 重写）

| | |
|---|---|
| 验收入口 | `uv run python scripts/accept_m3.py`：五步 `✓ <step> (<N>s)`，成功 `M3 OK (5/5 steps)` |
| 重启恢复（A02-A4） | **真的在跑**：第一任内核上派一条 plan=hold 的任务，等它进 `running`、假 provider 真的开始 hold，再 `SIGKILL`；第二任内核启动后该任务必须 `interrupted`，而种子里的 `succeeded` 行不许被改名（候选仍在）。S20 之前这一步只种行，只证明迁移不证明重启 |
| 越权拦截（A02-A4） | 门是**按调用**判的：模型先发 `exec.run(["git","push","origin","main"])`（`DENY`，bare remote 0 refs、审计 `DENY` + `source=runtime`、call id 对得上），再发 `exec.run(["touch","sentinel.txt"])`（`ALLOW`，哨兵真的出现）。用**另一个** Bot：崩溃那一轮还留着活跃租约（回收是 R08 的事） |
| 其它三步 | 上下文 `memory.context.preview` 只读（preview 前后仓库字节不变）；空态/错误帧脱敏；`doctor` 九项 + 新状态根跑完仍不存在 |
| 由谁守住 | `tests/test_accept_m3.py`（真跑 + 失败语义 + 静态契约）；`tests/test_accept_native.py` 验 launcher 本身（plan 坏掉先报错、离线跑通、取消语义） |
| 边界 | `src/` 零改动；PLAYWRIGHT 无关（不吃浏览器） |

### Q05 收口 · 发布物验收（`0.3.0` / schema v10；`0.4.0` / schema v13 见 §U16）

| | |
|---|---|
| 验收入口 | `uv run python scripts/accept_q05.py`：18 条 `CHECK ✓ <id>`，成功 `Q05 OK (18/18 checks)`；`scripts/evidence.py q05` 是它的登记条目 |
| 干净安装 | 真 `uv build` → **干净 venv** 装 wheel → 只用装好的 CLI（`cwd` 在 checkout 之外、`PYTHONPATH` 已剥、临时 `POSTEL_HOME`）。`--version` / `version` / `uvx --from <wheel>` 三条探针都必须是同一个号 |
| wheel manifest | required 由**源码树推导**（`src/postel_studio/**/*.py` 与 wheel 里的模块集双向相等），forbidden 是 `tests/ docs/ scripts/ tools/ .github/ __pycache__ *.pyc`；`tests/test_q05_packaging.py` 从另一条路径验同一批规则（不进 venv、直接读 zip） |
| 版本一致性 | 两个事实（`pyproject.toml:version`、包根 `__version__`）+ 每个"当前版本槽位"（页面 meta/页脚/设置面板、README 状态行与启动 banner、`01-overview` 的 `server.json` 样例）；`tests/test_q05_version.py` 还拒收任何历史清单之外的 `vX.Y.Z`。反向注入 Q05 #1–#3 |
| 升级矩阵 | 用**装好的内核**去开 v7 / v8 / v9 三个旧状态根（由 shipped 的 `_MIGRATIONS` 前缀造出来，即 0.2.0 跑过的那些语句），断言 `.v7/.v8/.v9.bak` 出现、`user_version=10`、repo/bot/thread/run/submission 仍可读；v9 快照还能 `restore --force` 回滚 |
| 备份/恢复 | `backup` → 复制 `vault/`+`master.key` → `rm -rf` 状态根 → `restore` → 内核起、页面出、`doctor` 0 fail；**令牌仍可用**（`git_credential()` 解回同一个 secret，不是"那一行还在"） |
| 失败即停 | `STATE_ROOT_UNAVAILABLE`（`POSTEL_HOME` 是普通文件 / 父目录是文件 / 父目录只读）、`BACKUP_CORRUPT`、`BACKUP_EMPTY_STATE`、`BACKUP_INSIDE_STATE_ROOT`：非零退出 + 指名路径 + 不留 `server.json`（不半启动） |

---

## 2. 常见任务 → 文件

### 加一个新方法（WS 帧）

```
① api/frames.py            不一定要动（帧形状已够用）
② api/gateway.py:152       dispatch() 加一个分支（**别把业务写进来**，转手给 handler 模块）
③ docs/design/07-api-contract.md §2   登记方法签名
④ tests/test_gateway.py    加一个往返用例 + 一个反例（坏参数 → INVALID_PARAMS）
⑤ 若错误码是新的          frames.py 常量 + 07 §1.3 表（**S3 D6：不许新造码**，先改表）
⑥ 把该方法的 matcher 从 tests/test_gateway.py::test_unknown_method_is_unknown_method_not_subscribe
                           的反例清单里**拿掉**（S3 实现 repo.bind 时踩过；S6 的 bot.list 同）
⑥b D06 的一致性套件会在你加完路由后立刻变红：tests/protocol_cases.py 里给这个新方法补一条
   Case（字段按 07 写，`exact=True` 表示契约冻结了键集）——这条不是可选的，它是"新方法必须
   自带一致性证据"的执行处（见 [03 protocol](03-modules/protocol.md#d06-协议一致性套件tests_test_protocol_conformancepy)）
⑦ 若属于新的一族（如 S6 的 bot.* / memory.*）：新开 L3 handler 模块 + LAYERS 登记 +
                           02-layers 层表 + Providers 注入（照 api/bots.py 抄）
```

**注意**：方法多到 6~8 个时 `dispatch()` 的 `if` 链该改注册表，但现在别提前抽象。

### 加一个 HTTP 路由

```
① api/app.py              加 @app.get(...)
② 决定要不要认证          本地一律不要（05 §1.3），但别回显敏感值
③ 返回形状                裸对象，**不套 {data,seq}**
④ 若前端要用              改 web/assets.py + 在真浏览器里验证
```

### 加一个前端状态或按钮

```
① web/assets.py           DOM + CSS + JS
② 若新增常量              放 Python 侧（可被测试断言），用 %%NAME%% 注入
③ tests/test_gateway.py   文本断言（只能证明意图）
④ 必须                   在真实浏览器里跑一遍并记录结果
```

### 加一个状态文件

```
① storage/paths.py        路径函数 + 写/读/删 + 模块级文件名常量（唯一事实源）
② 05-security §4.1        权限表登记
③ tests/                  权限断言（0600）
④ api/server.py           在 _run 的 finally 里清理（用户数据不清理，见 state.db）
⑤ docs/codemap/01-overview.md §4 的状态根表
```

### 加一张表 / 加一列（S3 起，v8 起是函数步骤）

```
① storage/db.py           _MIGRATIONS **append** 一步 + SCHEMA_VERSION +1（不改历史条目）
② 加表 = **函数式**迁移    D01 起用 _migrate_to_v8 的形状：先查后置条件（可重入）→ 备份 →
                          自管 BEGIN IMMEDIATE/COMMIT（executescript 不是原子的）→ 外键校验
                          → 写 audit_log 迁移报告 → COMMIT；失败 ROLLBACK 原样抛
③ 索引/表清单只写一份      _V8_TABLES / _V8_INDICES / _V8_DDL 三份元组派生全部判断
④ _row_to_repo / 新映射    类型收敛只在这里，别让 sqlite3.Row 漏出去
⑤ 06-data-model §2 的表   snake_case 落盘、camelCase 帧层，转换只在 api/* 的边界
⑥ 写入语义                先写 Clear 的 SQL（UPDATE / INSERT 三步），别用 ON CONFLICT 猜（T26）
⑦ 真库迁移测试            手工建旧库 → migrate → 断言行一个没变；再补"版本落后重开"用例
```

### 加一个 git 探测

```
① gitops/repo.py          用 run_git()（字面数组/无 shell/超时/显式 root=）
② **不要**自己 subprocess.run —— 允许根（D4）只有一处实现
③ 用 `rev-parse --show-toplevel` 判"是不是仓库"？**别**，读 06 T25
④ tests/test_bind.py      真实 git init 的临时仓库，不 mock
```

### 改启动顺序 / 信号处理

```
① 先读 docs/codemap/03-modules/server.md §「顺序是有讲究的」
② 再读 docs/design/issues/S1-kernel-visible.md（那个竞态的故事）
③ 就绪标记的位置改不得：C01（`docs/design/issues/C01-kernel-readiness-order.md`）把它钉在
   `create_app()` 之后，06 T60 是同一条约束的陷阱记录
④ 跑 test_server_boot.py 全部 21 个
```

---

## 3. 尚未实现（S3+）

| Issue | 用户看到什么 | 会新增的东西 | 影响本目录 |
|---|---|---|---|
| ~~S3~~ | **已完成（复审通过）**：填仓库路径 → 左栏出现仓库 | `gitops/`、`storage/db.py`、`domain/`、`api/repository.py`、`tools/acceptance/` | 新增 4 页模块页；**L0 第一次碰子进程与 SQLite**；逼出 T25/T26/T27/T29/T30 |
| S3 遗留 | `repo.unbind` / `repo.list` 之外的 `REPO_NOT_BOUND` 帧方法入口 | — | 见 06 U9（`repo_id` 已稳定）、U10（store 不关）、U14（移动仓库产生两行） |
| ~~S4~~ | **已完成**：点仓库行 → 主区分支面板列出本地分支（当前徽章 / 8 位 sha / upstream） | `gitops.BranchInfo` + `list_branches`；`api/repository.branches`；前端 `#branches` | 新增 C14；`for-each-ref` 的 ref 解析首次出现，逼出 **T33** |
| ~~S5~~ | **已完成**：点分支 → 统计 + 着色 patch（截断不静默丢、非法 ref 可读、键盘可达） | `gitops.resolve_commit`/`diff_stat`/`diff_patch`；`api/repository.diff`；前端 `#diff` | 新增 C15；**第一次把用户 ref 送进 git**，裁决 U15（T34/T35/T36） |
| ~~S6~~ | **已完成**：左栏 Bots 区 + 主区只读 charter 面板（M1 一条命令复现 S1–S6） | `api/bots.py`、`bots` 表（v3）、paths 的记忆空间；前端 `#bots`/`#charter`；`scripts/accept_m1.py` | 新增 C16；逼出 **T38**（umask 权限）与 **U17**（`bot.list` 惰性播种 / `charter_rev` 未维护） |
| ~~S7~~ | **已完成**：分配 / 复用 / 回收一个真 worktree（脏工作区回收被拒、分支保留） | `gitops/worktrees.py`（**第一个写面**）、`api/worktrees.py`、前端 `#workspace`；`tools/acceptance/s7_worktree.mjs` | 新增 C17；内核第一次写用户仓库 → 逼出 **T40**（sha 交给 `worktree add` 会游离 HEAD） |
| ~~S8~~ | **已完成**：新建 Bot（名字 + 权限），刷新后仍在，事后能改权限 | `domain.Permission`、`BotStore.set_permission`、`api/bots.py` 的 `create` / `set_permission`、前端新建表单 + charter 权限下拉 | 新增 C18；**删掉惰性播种**（U17 第一半结案）→ 逼出 **T41**（`disabled` 抢走焦点，form 上的 Escape 失联） |
| S9 | 检测 Agent | `agent/`（ACP 握手） | **A01 改写**：`agent/` 已删除，`agent.list`/`agent.capabilities` 由原生 runtime 回答（C19） |
| V02 | **服务层已完成，RPC 未接**：doc-19 工作区生命周期（acquire/release/reset、dirty/WIP、fix checkout 上限）——`worktree.*` 帧由 D04b 暴露，页面由 U06/U09 做 | `gitops/worktree_provider.py`、`storage/worktree_store.py`（新 `worktrees` 行写边界） | 新增 [worktree-provider](03-modules/worktree-provider.md) 模块页；**唯一允许 `reset --hard` 的地方**（confirm 门控 + WIP 先落盘 + 审计） |
| V03 | **服务层已完成，RPC 未接**：一个 Bot 在一个仓库里拿到**一条**分支（`bot/<bot-slug>/<ulid>`，从记录的默认分支 head 切出），`abandon` 之后分支/提交都还在，主分支动没动以数据形式上报——`workstream.*` 帧由 D04b 暴露，Inbox 由 U06 做 | `domain/workstreams.py`、`storage/workstream_store.py`（新 `workstreams` 行写边界）、`workstream_service.py`；与 V02 的接线只经 `acquire_request()` 与 `leased_for_bot` | 新增 [workstreams](03-modules/workstreams.md) 模块页；**一条活跃 workstream 的规则只能靠 store 的 `BEGIN IMMEDIATE`**（v10 没有对应索引，spec D6/Q2）；`main_moved` 是**数据**，不 rebase |
| V04 | **服务层已完成，RPC 未接**：Bot 的 workstream 交给人评审——WIP 被压成**一个**提交（父提交是记录的 base）、第 1 轮立刻可评；`changes_requested` 之后的新提交开第 N+1 轮，十轮封顶（`rejected` + `ROUNDS_EXCEEDED`，可带审计覆盖）；评审策略以数据回答「为什么不能自动接受」（四条 gate + blocker 码）——`submission.*` / `review.*` 帧由 D04b 暴露，页面由 U05 做，集成由 V05 做 | `domain/submissions.py`、`storage/submission_store.py`（四张表的流程写边界）、`submission_service.py`；git 写只经 `gitops/worktrees.squash_branch`（`commit-tree` + CAS `update-ref`） | 新增 [submissions](03-modules/submissions.md) 模块页；**十轮上限只存在于 store**（v10 没有 round_no 约束）且活跃提交有**两道锁**（store 预检查 + D02 部分唯一索引）；每轮 head 记在 `audit_log`（v10 没有那一列）；每轮增量用两点 `prev..head` |
| V05 | **服务层已完成，RPC 未接**：维护者把 `accepted` 的提交 ff-only 集成进默认分支——八条 gate（`accepted` / workstream `active` / 作者≠评审 U35 / 调用方的 main 预告 / base 仍被 main 包含 / 非空 diff / 可 ff / 最终 diff 无受保护路径）全过才动手；一次 CAS `update-ref`（无 force、无 merge commit），写后任何失败都回滚并**证明** main 回到原值；之后提交与 workstream 在**一个事务**里置 `merged`、V02 释放工作区（脏字节保留）、事件 `integration.started/succeeded/failed`。`MAIN_MOVED` / `NOT_FAST_FORWARD` 带 `next_step=rebase_and_resubmit`（内核不自动 rebase）。`submission.integrate` 帧由 D04b 暴露，按钮由 U05 做 | `integration_service.py`、`storage/integration_store.py`、`domain/integration.py`、`gitops/branch_advance.py`（第二条 git 写面：CAS `update-ref` + `read-tree`） | 新增 [integration](03-modules/integration.md) 模块页；**`integration_sha` 记在审计行**（v10 没有列）；八条 gate 全部求值不短路；受保护路径匹配与三个 blocker 码**复用** V04 |
| S10 | 派活跑起来 | 任务状态机、流式输出 | `dispatch()` 会明显变长 |
| S11 | 收件箱出现候选 | diff → candidate | |
| S12 | 收件箱列表 | 前端大幅扩张 | `assets.py` 会超 400 行 → **考虑拆文件** |
| S13 | 批准/拒绝 | 审核状态机 | |
| ~~S14~~ | **已完成**：派活→候选→批准一条命令真跑（真 Agent / 真内核 / 真 git） | `scripts/accept_m2.py`、`tests/test_accept_m2.py`；无 `src/` 改动 | 新增 M2 收口；沿用 U21 快照方案（S13 已收口） |
| S15 | **规格已定（代码中）**：后端恢复在 S10 已落地；S15 补 UI `interrupted` 态 + 重跑按钮、真重启端到端测试；U10 收口、U1/U20 顺延 | `web/assets.py`、`api/server.py`、`tests/test_recovery.py`、`tools/acceptance/s15_recovery.mjs` | 后端零重写（预算纪律）；U20 顺延 S16 与权限门一并裁决 |
| S16 | ~~opencode v2 `permissions` 执行前真阻断~~ → **A01 改写**：权限 × 审批模式在**原生 runtime** 里由 R05 的 `RuleApprovalGate` 执行（L0 只读 / `ask` 停等 / 网络地板）；`agent/gate.py` 与 `tests/test_permission_gate.py` 随 ACP 删除 | `runner.policy_for`、`runtime/approvals.py`、`orchestrator.py`、`tests/test_runner.py` | 不靠 prompt 约束；缺 executor/park fail-closed；工具调用/拒绝都写 `source=runtime` 审计（A01 D7） |
| S17 | 上下文可见 | 记忆注入：`memory/inject.py` 实时读 AGENTS.md/README.md/charter（不复制）+ 预览 `memory.context.preview` + 派活前冲突阻断 | `tests/test_injection.py` |
| ~~S18~~ | **已完成**：八个面板各有空态；错误码 → 文案单源（`api/errors.py`）+ 帧 message 脱敏；断线分「内核不可达 / 连接断了」；L0 派活同屏给原因；浅/暗两套 token | `api/errors.py`、`web/assets.py`、`tests/test_states.py`、`tools/acceptance/s18_states.mjs` | 补登记 `FRAME_TOO_LARGE`；顺手修 S16 的 `loadAudit` 回调形状；U16 豁免到期改 S20 |
| ~~S19~~ | **已完成**：`postel-studio doctor` 九项只读自检（状态根/内核/端口/数据库/仓库/git/Agent/日志/`.env`），每项 `ok/warn/fail` + 一句修复建议；日志落 `~/.postel/logs/`（1 MiB × 3、`0600`、凭据脱敏） | `diagnostics.py`、`logging.py`、`storage/paths.py`、`api/server.py`、`tests/test_doctor.py` | `fail` 才影响退出码（库被锁是 `warn`）；日志建不出来只警告、内核照起；U13/U14 兑付成「仓库」那一项；U16 仍到 S20 |
| ~~S20~~ | **已完成**：`scripts/accept_m3.py` 一条命令复现五项（重启恢复/越权拦截/上下文可见/空态错误态/doctor）；版本 `0.2.0`（`pyproject` ↔ `__init__` 由测试对账）；顺手收口 U16（diff 内核侧 8 MiB 字节上限）与 U20（handler 跑线程池） | `scripts/accept_m3.py`、`tests/test_accept_m3.py`、`gitops/repo.py`、`api/gateway.py` | tag 与 PyPI 发布是不可逆外部动作，留给人工确认（`publish.yml` 由 tag 触发） |

> **规则**：每个 Issue 完成时，本目录必须同步更新（见 [README §维护规则](README.md#维护规则合并前的硬要求)）。


### S12 收件箱能力

`变更收件箱`入口挂在左栏仓库条目下（Q1 裁决 ②），列表显示标题/Bot/状态标签/
`+/−`/相对时间，0 条显示「暂无待审变更」。状态筛选的五个值与 06 §3.2 的
`REVIEW_STATES` 一一对应；审批动作（批准/拒绝/推送/开 PR）仍属 S13，本刀只做读。

### D04 RPC 核心能力

D04 把「已有服务支撑」的协议面接上 WS 帧；每个能力都有一页契约（07 §4.14）和一组契约测试。
deferred 组（`worktree.get/reset`、`workstream.*`、`submission.*`、`review.*`）当时**故意不注册**
（D04b 那一刀补上，见下表 C54–C60）；未注册的方法回 `UNKNOWN_METHOD` 而不是假成功。

| # | 用户能做什么（通过帧） | 位置 | 由谁守住 |
|---|---|---|---|
| C41 | 列出/新建/改名/删除 Bot（全局身份；带 `repoId` 时仍是 M3 载荷） | `api/protocol_rpc.py:87`、`api/protocol_store.py:1191` | `tests/test_rpc_bots_folders_groups.py` |
| C42 | 管理文件夹与群聊（含成员增删；有会话的群聊拒绝删除） | `api/protocol_rpc.py:263`、`api/protocol_rpc.py:297` | 同上 |
| C43 | 建会话、翻历史（向后）、增量读（向前） | `api/protocol_rpc.py:452`、`api/protocol_store.py:730` | `tests/test_rpc_threads_runs.py` |
| C44 | 发消息 → 助手事件流（`thread.message.*` / `run.*` / `agent.tool.*`），同一 Bot 同时只能一个 run | `api/runs.py:387`、`api/runs.py:525` | `tests/test_rpc_threads_runs.py::test_real_run_emits_the_documented_event_sequence` |
| C45 | 停止正在回答的消息 / 取消 / 重试 run | `api/runs.py:294`、`api/runs.py:302`、`api/runs.py:585` | 同上（含真 R03 协作式取消） |
| C46 | 查看会话 session、已配置模型表 | `api/runs.py:453`、`api/protocol_rpc.py:420` | 同上 |
| C47 | 查看仓库绑定详情 / tree / README / commits / 改评审策略 / 解绑 | `api/repo_rpc.py:121` | `tests/test_rpc_repo_remote.py` |
| C48 | 连接/断开 GitHub 账号、列 PR/看单条/开 PR、发评论 | `api/remote_rpc.py:92`、`api/remote_rpc.py:172` | 同上（real loopback fake server）+ `tests/test_rpc_caps_errors.py`（能力门） |
| C49 | 读/改 settings（provider/model/approval 默认值） | `api/protocol_rpc.py:386`、`api/protocol_store.py:1250` | `tests/test_rpc_caps_errors.py` |
| C50 | 订阅会话事件（连接级 `thread.subscribe`） | `api/gateway.py:52`、`api/protocol_rpc.py:521` | `tests/test_rpc_caps_errors.py::test_thread_subscribe_replaces_the_connection_topics` |
| C51 | caps 强制执行：页/正文/mention/tool 输出/tree/README 上限；不支持的操作回已登记码 | `domain/protocol.py:43`、`domain/protocol.py:601` | 反向注入 D04 #1 + `tests/test_rpc_caps_errors.py::test_caps_are_enforced_not_advertised` |
| C52 | 事件「先落库后发布」+ 恰好一个终态 | `api/runs.py:525`、`api/protocol_store.py:935` | 反向注入 D04 #2 + 顺序用例 |
| C53 | 审批：收到 `ask` → 选择 allow/deny → 工具恰好执行一次（或继续）→ 迟/错/二次决策被拒 | `api/runs.py:334`、`api/runs.py:607`、`api/app.py:177` | `tests/test_rpc_threads_runs.py` 的 park 四例（真 R05 `RuleApprovalGate` + `InMemoryApprovalPark`） |

### D07 读帧能力（仓库视图缺的那几帧）

五个读帧，每个都有一行契约（07 §4.14.4）、一条 caps 和一组真实内核上的用例。它们的共同点：
**服务层早就存在，缺的只是帧**——所以这一刀没有新依赖、没有新码、没有新 topic。

| # | 用户能做什么（通过帧） | 位置 | 由谁守住 |
|---|---|---|---|
| C77 | 打开一个文件：文本（≤ 1 MiB，截断带标记）、二进制（`binary:true` 而不是异常）、超限文件给前 1 MiB | `api/repo_rpc.py:226`、`repo_service.py:517` | `tests/test_rpc_read_frames.py` + D06 一致性用例与 caps |
| C78 | Insights 的真实数字：commit 数、窗口内贡献者、首/末提交时间、每周活动、每文件改动数、每文件最后一次提交、语言占比 | `api/repo_rpc.py:263`、`repo_service.py:693` | 同上（含空仓库 / 1 个 commit / 超窗口 / 超 100 文件 / GitHub 绑定 `NOT_SUPPORTED`） |
| C79 | Issues 列出远端真实 issue，按 `state` 过滤、`cursor` 翻页；本地仓库是诚实的空页而不是错误 | `api/remote_rpc.py:186`、`repo_service.py:466` | 同上（真 loopback fake server 两页 + 本地仓空页）+ D06 用例 |
| C80 | Actions 列出本仓库的真实运行（状态/Bot/起止/时长），键集分页、按 `state` 过滤，没有样例行 | `api/task_rpc.py:70`、`storage/db.py:2641` | 同上（真 orchestrator 产出的 task 行） |
| C81 | 提交页/安全页读审计行：`repoId` 作用域、`afterSeq` 分页、`seq` 是文件的 1 基行号（append-only 所以单调）；**流式读、凑够 `limit` 就停**（C11：442 ms → 0.7 ms p95，Q03-U1） | `api/audit_rpc.py:111` | 同上 + 反向注入 D07 #3、C11 #1 |
| C82 | Insights → Forks：G08 的可选读 `listForks` 接成 `repo.forks`（`capability` 一个可空字符串区分「不支持」与「支持但为空」）；本地绑定不调适配器、不启 git | `api/repo_rpc.py:241`、`repo_service.py:790` | 本地三态 / fake 三条与翻页 / 未知 id `REPO_NOT_BOUND` / D06 用例 |

D07 明确**不**提供：fork 列表、依赖/漏洞告警（`RemoteAdapter` 没有这些操作，G01 冻结的 15 个里
没有它们），所以安全页的质量清单只有 `SECURITY.md`（`repo.file`）来自真数据，其余如实写「这个
适配器不暴露」。记录在 [D07 规格](../design/issues/D07-read-frames.md) §8。

### D04b 仓库域能力

D04 留下的四个方法组 + 两个协议缺口（U02 §8.1/§8.3、U07 §7.1/§7.2）。每个方法都由**真 service**
回答，没有占位 handler（反向注入 D04b #2 把 `submission.list` 换成空页，目标测试立刻红）。

| # | 用户能做什么（通过帧） | 位置 | 由谁守住 |
|---|---|---|---|
| C54 | 刷新后恢复**工具卡/审批卡/run 历史**：按 `seq` 分页读落库的运行时事件 | `api/protocol_rpc.py:539`、`api/protocol_events.py:36`、`api/protocol_store.py:1118` | `tests/test_d04b_events_tools.py`（含删行即消失、未发布类型 `topic:null`）；反向注入 D04b #1 |
| C55 | 工具的真实输出随 `agent.tool.done` 到达（64 KiB + 截断标记），diff 卡能画真补丁 | `api/runs.py:607`、`domain/protocol.py:56`、`runtime/events.py:153` | 反向注入 D04b #3；`tests/test_d04b_events_tools.py::test_git_diff_tool_output_is_a_real_patch` |
| C56 | 看/重置一个 Bot 的工作区：M4 生命周期行 + 真实检出；`reset` 先分类（leased / dirty / clean） | `api/worktree_rpc.py:132`、`:291` | `tests/test_d04b_rpc_groups.py`（真 git）；反向注入 D04b #4 |
| C57 | 分配工作流的分支、列/取/放弃；Inbox 的「main 已动」标记来自 freshness | `api/worktree_rpc.py:362`（`WorkstreamRpc`） | 同上（`test_workstream_*`） |
| C58 | 建 workstream 的第二个（fix）检出；超过上限是 `WORKTREE_LIMIT` | `api/worktree_rpc.py:215` | 同上（`test_worktree_acquire_fix_checkout_and_the_limit`） |
| C59 | 提交/看提交（轮次、评论、diff 增量）、评审开始/评论/决策（**移状态**，不只关轮次） | `api/submission_rpc.py:92`…`:210` | 同上（`test_submission_*` / `test_review_*`） |
| C60 | 集成到 main（ff-only）：成功给 sha、拒绝给 `blockers`/`nextStep`（拒绝是结果不是错误帧） | `api/submission_rpc.py:243` | 同上（`test_submission_integrate_*`） |
| C60b | **分配一个工作区就能提交**：`worktree.acquire` 写 M4 行、在**工作流分支**上检出，于是 `get` = ready、`reset` 真的会 reset、`submission.create` 不再 `WORKTREE_CONFLICT`；租约由 `runId` 取得/`release` 交还 | `worktree_service.py::WorktreeLifecycle`、`api/worktree_rpc.py:227` | `tests/test_v07_worktree_wiring.py`（真内核 + 真 WS + 真 git）；D06 的一致性场景 |
| C60a | `defaultApprovalMode` 有消费者：新建 Bot 继承它，run 的 `approval_policy.mode` 用它 | `api/protocol_rpc.py:151`、`:183` | `tests/test_d04b_events_tools.py::test_the_approval_default_reaches_a_run` |
| C60b | 外观（`theme`）服务端持久化：`settings.get/set` 的第四个键，`null` = 没选过 | `domain/protocol.py:582`、`api/protocol_rpc.py:420` | `tests/test_d04b_events_tools.py::test_settings_theme_round_trips_and_validates`；`tests/test_u07_settings.py`（真帧往返） |

### U02 会话表面能力

聊天优先壳的「会话」面（清单 §7 的 40 行）：一个渲染器服务三种会话，数据只走 D04 的帧。

| # | 用户能做什么 | 位置 | 由谁守住 |
|---|---|---|---|
| C61 | 打开 Bot 的对话：状态胶囊（运行中 / 等待评审 / 空闲 / 已停止 / 运行失败，**来自 run 状态**）、按日分隔的历史、用户气泡与助手消息 | `web/assets/chat.py:306`（`chatSurfaces`）、`:8195`（`openChat`）、`:9057`（`renderMessage`）、`:9184`（`setChatStatus`） | `tests/test_u02_chat.py` 的页面契约 9 条；浏览器 `u02_chat.mjs` 的 `U02-S01…S05/S18/S23` |
| C62 | 发一条消息，看它流式回来（token 追加到一个文本节点，不重排、不重播动画），工具调用以卡片原地累加 | `web/assets/chat.py:1563`（`sendChatMessage`）、`:9439`（`onAssistantDelta`）、`:9513`（`onToolEvent`） | `u02_chat.mjs` 的 `U02-S11/S07`；`tests/test_u02_chat.py::test_page_streaming_appends_to_one_text_node` |
| C63 | 停止正在回答的回合：按钮变「停止」→ `thread.interrupt` → **等内核终态**才写「已停止当前回合」 | `web/assets/repo.py:1834`、`:3390` | 反向注入 **U02 #1**；`u02_chat.mjs` 的 `U02-S16/S17`；`tests/test_u02_chat.py::test_page_stop_waits_for_the_terminal_run_state` |
| C64 | 审批卡：运行时 `ask` 到达后允许/拒绝 → `run.approve`，卡片原地结算（不重画线程） | `web/assets/chat.py:1917`、`:9625` | `u02_chat.mjs` 的 `U02-S09`；`tests/test_rpc_threads_runs.py` 的 park 用例（帧层） |
| C65 | 群聊：多 Bot 各自的名称颜色（成员来自 `group.list`，Q21）、信息栏、输入条明示「发给 <名字>」 | `web/assets/chat.py:1193`、`:9793`（`addressedBot`） | `u02_chat.mjs` 的 `U02-S24…S29`；`tests/test_u02_chat.py` 的 `…_repo_and_group_address_a_real_bot` |
| C66 | 仓库 Bots tab：仓库作用域的会话（切换仓库换会话、消息不串），Bots 是默认 tab | `web/assets/chat.py:3142`、`:9331`；`applyRepoTab` | `u02_chat.mjs` 的 `U02-S30…S33`；`tests/test_u02_chat.py::test_u02_repo_threads_are_scoped_over_ws` |
| C67 | 刷新保住历史（`thread.messages`）；断线重连按 `seq` 补齐，不重复不跳号 | `web/assets/chat.py:1132`（`loadHistory`）、`:10233`（`resyncChat`） | 反向注入 **U02 #2**；`u02_chat.mjs` 的 `U02-S19` 与断连段；`tests/test_u02_chat.py::test_page_reconnect_merge_is_idempotent` |
| C68 | 右栏六页签：工作区/会话/权限用真帧（`worktree.list` / `memory.charter.get` / `repo.get` / `session.get`），没有帧的（提交/例程）如实说没有 | `web/assets/chat.py:2398` | `u02_chat.mjs` 的页签段；`tests/test_u02_chat.py::test_page_history_and_panel_contract` |
| C69 | **shipped 内核真的会流**：`thread.send` → 真 provider → `thread.message.delta` / `done` / `run.updated{done}`（补 D04 的 U-D04-2 接线） | `api/native_runs.py:91`、`api/app.py` 的组合根一行 | `tests/test_u02_chat.py::test_u02_shipped_app_streams_text_and_a_tool_card`（不注入 factory）+ 浏览器验收（真 SSE provider） |
| C70 | 仓库 chrome：`owner / repo` 面包屑 + 8 个 tab（Bots 第一），计数胶囊**只在真源存在时**追加 | `web/assets/repo.py:882`（`u04RenderChrome`）、`:4941`（`u04SetTabCount`） | `u04_repo.mjs` 的 `U04-S02…S06`；`tests/test_u04_repo_views.py::test_tab_counts_are_appended_only_when_a_source_exists` |
| C71 | Code 页：ref 选择器（`repo.branches`）、递归树（`repo.tree`，目录先、截断行）、README（`repo.readme`，建节点渲染）、提交统计行（`repo.commits`）、About（`repo.get`） | `web/assets/repo.py:1595`（`u04LoadCode`）、`:5246`（`u04RenderMarkdown`） | `u04_repo.mjs` 的 `U04-S15…S22` 与 B1–B4 边界；`tests/test_u04_repo_views.py::test_the_frames_this_page_reads_exist_and_carry_the_fields_it_uses` |
| C72 | Pull requests = 本地提交（`candidate.list`）：三种状态计数、状态页签 / Bot 筛选、真实增删、`candidate.updated` 即时刷新 | `web/assets/repo.py:1874`（`u04LoadPulls`）、`:4941` | `u04_repo.mjs` 的 `U04-S26…S33`；反向注入 **U04 #1** |
| C73 | Security：`bot.list {repoId}` × `audit.list {botId}` 合并，渲染前脱敏（路径 / 凭据） | `web/assets/repo.py:2277`（`u04LoadSecurity`）、`:6236`（`u04Redact`） | `u04_repo.mjs` 的 `U04-S38…S40`；反向注入 **U04 #3**；`tests/test_u04_repo_views.py::test_audit_rows_are_redacted_before_rendering` |
| C74 | Insights：11 个子页；Pulse / Contributors / Commits（52 周柱）由 `repo.commits` 计算，缺帧的子页写「未提供」 | `web/assets/repo.py:2533`（`u04LoadInsights`）、`:6402`（`u04RenderCommitBars`） | `u04_repo.mjs` 的 `U04-S41…S46`；反向注入 **U04 #2** |
| C75 | 诚实空态与能力：缺帧写「（无：<frame> 未提供）」、写动作禁用且同屏给原因 | `web/assets/repo.py:2586`（`u04EnterPage`）与七个页面根 | `u04_repo.mjs` 的 `U04-S13/S23/S36`；`tests/test_u04_repo_views.py` 的页面契约 5 条 |
| C76 | Bot 正文里的 marker 渲染成身份 chip（active / 墓碑 / 未解析三态），不可信正文的 marker 不画 chip；删除 Bot 后历史仍可读、页面转只读 | `markers/view.py:161`（`page_models`）、`api/protocol_payload.py:117`（`message_payload`）、`web/assets/chat.py:950`（`renderBodyModel`） | `tests/test_markers_view.py`、`tests/test_u08_marker_payload.py`、`tools/acceptance/u08_markers.mjs`（18 CHECK） |
| C83 | **U27**：本机身份可改名/换颜色（`settings.localIdentity` 落 `settings.json`，刷新后 `#st-identity` + 色点仍是它）；checkout 上限是真值——`settings.checkoutLimit`（1–64，默认 8）被 `worktree.acquire` / `worktree.create` / fix 的新建消费，达到就 `WORKTREE_LIMIT` 且消息写出上限数字；调高后下一次分配生效，复用不受限 | `web/assets/settings.py::SCRIPT`、`domain/protocol.py::merge_settings`、`gitops/worktree_provider.py::WorktreeProvider._add_checkout`、`api/app.py`（`checkout_limit=lambda: settings_store.read().checkout_limit`） | `tests/test_u27_local_account_checkout_cap.py`；`tools/acceptance/u07_settings.mjs#U27-identity` / `#U27-checkout-cap`；07 §4.14.10 |
