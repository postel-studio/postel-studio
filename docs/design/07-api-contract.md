# 07 · 接口契约

> 状态：定稿 v1 · 2026-11-26
> 上游：[02b-protocol.md](02b-protocol.md)（帧层）、[06-data-model.md](06-data-model.md)（实体）
> 分工：**02b 定义帧长什么样，本文定义每个方法收什么发什么。**

---

## 1. 通用约定

### 1.1 调用形式（回顾 02b §2）

```json
{"type":"req","id":"c1","method":"repo.branches","params":{"repoId":"adec6540a725"}}
{"type":"res","id":"c1","ok":true,"result":{...}}
{"type":"res","id":"c1","ok":false,"error":{"code":"REPO_NOT_BOUND","message":"...","field":"repoId"}}
```

### 1.2 响应包络

所有 `result` 统一为：

| 字段 | 类型 | 说明 |
|---|---|---|
| `data` | object \| array | 实际载荷 |
| `seq` | number | 该响应对应的内核状态序号，客户端用于判断是否已过期 |

#### 未知 id 的约定（C11 定；D06 F5 的收敛）

一个请求**点名了一个不存在的 id**（未绑定 / 已删除 / 从未创建），回答是**该模块已登记的
not-found 码**，不是 `ok` + `null`/`false`：

| id 属于 | 码 | 例 |
|---|---|---|
| 仓库（`repoId`） | `REPO_NOT_BOUND` | `repo.get` / `repo.unbind` / `repo.tree` / `audit.list {repoId}` |
| 其它实体（`threadId` / `botId` / `runId` / `folderId` / `groupId` / `submissionId` / …） | `INVALID_PARAMS` | `thread.get` / `session.get` / `bot.get` / `run.status` |

两个「看起来像未知 id」但其实不是的情况，回答仍是 `ok`，因为它们描述的是**存在实体的一个状态**：

- 存在的会话**还没有** session 行 → `session.get` 回 `null`（D04 A8：不捏造行）；
- 存在的仓库被解除绑定后**再** `repo.unbind` → 第二个请求里的 id 已经不存在，因此走本规则回
  `REPO_NOT_BOUND`，而 `RepoService.unbind` 自身的 `removed=false` 幂等语义不变（V01 D6：那是
  **service** 契约，不是帧契约）。

**为什么是规则而不是逐方法判断**：D06 F5 发现 `repo.unbind` / `session.get` 回 `ok`、
`repo.get` / `thread.get` 回错误，同一个问题两种答案，客户端只能背表。收敛到一条规则后，下一个
方法不必猜。`ok + {removed:false}` 与 `ok + null` 不再表示「你不知道这个 id」。

### 1.3 错误码

**错误码是稳定契约**，文案可以改，码不能改。`message` 只用于日志与调试，**不得**作为条件判断依据。

| 码 | HTTP 类比 | 含义 | 是否可重试 |
|---|---|---|---|
| `INVALID_PARAMS` | 400 | 参数缺失、类型错、越界 | 修正后可 |
| `FRAME_TOO_LARGE` | 413 | 单帧超过 1 MiB（S18 补登记：`frames.py` 自 S2 起就在用，此前漏在表外） | 否 |
| `UNKNOWN_METHOD` | 404 | 方法不存在 | 否 |
| `NOT_A_REPO` | 400 | 路径不是 git 仓库 | 否 |
| `REPO_NOT_BOUND` | 404 | repoId 不存在 | 否 |
| `BAD_REF` | 422 | 分支/提交不存在 | 否 |
| `BAD_BASE_REF` | 422 | worktree 基础分支无效 | 否 |
| `BAD_CWD` | 400 | 相对路径（要求绝对） | 修正后可 |
| `PATH_OUTSIDE_ROOT` | 403 | 路径越出允许根 | 否 |
| `PERMISSION_DENIED` | 403 | 权限不足 | 否 |
| `NOT_SUPPORTED` | 400 | 第一版不支持（如 L3/L4；S5 起也用于「仓库含非 UTF-8 的 ref 名」） | 否 |
| `WORKTREE_CONFLICT` | 409 | 工作区目录被占用 / 里面有未提交的改动 / 分支被别的 worktree 占着（S7 新增） | 人工处理后可 |
| `ALREADY_EXISTS` | 409 | 要创建的东西已经存在（S8 新增：同一个仓库里已有同名 Bot） | 换个名字后可 |
| `ADAPTER_UNAVAILABLE` | 503 | 模型适配器不可用：缺适配器、缺凭据，或 provider 传输失败（A01 之后不再指「Agent 命令起不来」） | 可 |
| `ADAPTER_TIMEOUT` | 504 | 模型适配器超时：ACP 时代指 30 秒握手上限；**D08 起由 `provider.models.probe` 的 10 秒 `/models` 预算真实产生** | 可 |
| `CONTEXT_CONFLICT` | 409 | 规范冲突，阻断任务 | 人工解决后 |
| `SCOPE_VIOLATION` | 409 | 会话越界（切分支/越界写） | 人工评估后 |
| `BUSY` | 429 | 该 Bot 已有任务在跑 | 稍后 |
| `RUN_BUSY` | 429 | 该 Bot 已有活跃 run（会话回答中）；D04 新增，与 `BUSY` 分开是因为 UI 文案不同 | 稍后 |
| `INTEGRATION_BLOCKED` | 409 | 集成被 gate 拒绝（V05 新增）：提交不是 `accepted` / `main` 已动 / 不能 ff / 受保护路径 / 作者即评审。**可行动的原因在 `blockers`**（`MAIN_MOVED` / `NOT_FAST_FORWARD` / `PROTECTED_PATH_TOUCHED` / …），它们是策略数据不是错误码 | rebase + 新轮次 / 人工评审后可 |
| `WORKTREE_BUSY` | 429 | 该 Bot 的工作区租约被一个 run 持有（D04b 新增；doc 19 §1 的名字）：`worktree.acquire` / `worktree.reset` 在租约未释放时拒绝，什么都不写 | 等 run 结束或先释放后可 |
| `WORKTREE_DIRTY` | 409 | 工作区有未提交改动而调用方没给 `confirm:true`（D04b 新增；doc 19 §1 的显式 reset）：丢弃前必须明说要丢，盘上的字节不动 | 加 `confirm:true`（先 checkpoint）后可 |
| `WORKTREE_LIMIT` | 429 | 检出数到了上限。两个生产者：① doc 19 §1 的每个 workstream 最多 2 个检出（主 + 一个 fix；D04b 新增）；② **U27** 的本机全局 `checkoutLimit`（默认 8，1–64）：状态根里存活的托管 Bot checkout 达到这个数时，`worktree.acquire` / `worktree.create` / fix 检出的**新建**被拒（复用/领租约不算）。帧错误的 `message` 会写出配置的那个上限数字 | 回收/释放一个 checkout，或在 设置 → 工作区 调高 checkout 上限（下一次分配就生效） |
| `REMOTE_AUTH` | 401 | 远程账号缺失/过期/无效（连接失败，或远程操作需要重新授权）；D04 新增 | 重新连接账号后 |
| `PROVIDER_AUTH` | 401 | 模型提供方拒绝了密钥（探测 `/models` 收到 401/403，或本地 vault 里的密钥解不开）；**D08 新增** | 到 设置 → 模型 重新填一次密钥 |
| `BUNDLE_INVALID` | 400 | 数据包不可读 / 清单不合法 / 归档路径或条目不在白名单 / 大小上限 / 导出路径是相对路径或落在状态根里；**U26 新增** | 换一份本工具导出的包，或修好路径 |
| `BUNDLE_CORRUPT` | 422 | 数据包的声明的载荷缺失、大小或 sha256 不符、CRC 失败、数据库 `integrity_check` 失败；**U26 新增** | 换一份没被改过的包 |
| `BUNDLE_INCOMPATIBLE` | 422 | 数据包的 `format_version` 或数据库 `user_version` 比这个内核认识的新；**U26 新增**（旧的 schema 仍接受，下一次启动迁移） | 升级 postel-studio 后 |
| `BUNDLE_CONFLICT` | 409 | 导入时状态根已有会被替换的数据而没给 `confirm:true`；或导出目标已存在；**U26 新增**（前者确认后可，后者换路径） | 确认 / 换路径后可 |
| `INTERNAL` | 500 | 未预期错误 | 可，需报障 |

#### 进程启动错误码（非协议帧，由 CLI 输出到 stderr）

这些错误发生在内核尚未监听时，因此不经过 WebSocket 帧，而由 `serve` 子命令打印到 stderr 并以退出码
`1`（参数类错误为 `2`）结束。**码名同样稳定**。

| 码 | 退出码 | 含义 | 是否可重试 |
|---|---|---|---|
| `KERNEL_ALREADY_RUNNING` | 1 | 已有存活内核持有锁；需 `--force` 才能接管 | 先停旧内核 |
| `LISTEN_FAILED` | 1 | 指定端口无法监听 | 换端口 |
| `PORT_INVALID` | 1 | `--port` 超出 `0..65535` | 修正参数 |
| `HOST_NOT_ALLOWED` | 2 | `--host` 不是 `127.0.0.1`（硬约束，见 05 §1.1） | 不可绕过 |
| `STATE_ROOT_UNAVAILABLE` | 1 | 状态根无法创建/写入（`POSTEL_HOME` 指向普通文件、父目录是文件、父目录只读…）；Q05 新增，取代裸 traceback | 修好路径/权限后 |

#### 备份 / 恢复与 schema 版本错误码（非协议帧，由 CLI 输出到 stderr）

D05 的 `backup` / `restore` 与内核的 schema 版本判定同样不经 WebSocket 帧：它们发生在内核
**之前**（备份一个从未启动过的状态根）或**之后**（从一个备份恢复）。码名稳定、退出码 `1`，
**不进** `api/errors.ERROR_TEXT`（那是帧码 → 页面文案的表；CLI 码放进去会让
`tests/test_states.py::test_no_undocumented_code_has_text` 失败）。

| 码 | 退出码 | 含义 | 是否可重试 |
|---|---|---|---|
| `SCHEMA_TOO_NEW` | 1 | `state.db` 的 schema 版本比这个内核认识的新：拒绝打开（绝不向下迁移） | 升级 postel-studio |
| `BACKUP_EMPTY_STATE` | 1 | 状态根里没有 `state.db`，没有可备份的东西 | 先启动一次内核 |
| `BACKUP_INSIDE_STATE_ROOT` | 1 | `--out` 落在状态根里：恢复会毁掉这份备份 | 换目标目录 |
| `BACKUP_INVALID` | 1 | 不是本工具的备份 / manifest 坏 / 路径越界 / 不是 Postel 库 | 否 |
| `BACKUP_CORRUPT` | 1 | 载荷文件缺失、大小或 sha256 不匹配、`integrity_check` 失败 | 换一份备份 |
| `BACKUP_INCOMPATIBLE` | 1 | 备份的 format 或 schema 版本比这个内核新 | 升级 postel-studio |
| `BACKUP_FAILED` | 1 | 快照/备份过程本身失败（磁盘、锁、拷贝错误） | 修好后可 |
| `RESTORE_TARGET_EXISTS` | 1 | 状态根已有内容且没给 `--force` | 加 `--force`（旧状态被搬开，不删除） |
| `RESTORE_VERIFY_FAILED` | 1 | 恢复后复核不一致（sha256 / `integrity_check`）；被替换的旧状态仍在 `.pre-restore-*` | 检查磁盘后重试 |

**禁止**新增未登记的错误码；新增必须同时更新本表与 `errors` 映射。

### 1.4 命名

`<模块>.<动作>`。**禁止**方法名含具体 Agent 的实现名（`<agent-product>.run` 这类是错的：通道是接缝，不是产品）。

---

## 2. 方法清单

### 2.1 系统

| 方法 | 说明 |
|---|---|
| `system.echo` | **通道自检**（S2，C11 补登记）：把 `params` 原样放进 `result.data`、补一个 `seq`，不读不写任何状态、**不得**有业务语义。它是 S2 起就在 `api/gateway.py` 路由表里的方法，此前只写在代码地图（C7）里、漏在本表外；D06 F1 报出，C11 补上这一行（**只加行**，行为未改动）。 |
| `system.health` | 内核存活、版本、`apiVersion`、状态根 |
| `subscribe` | **连接级**方法（S10）：订阅 topic、随连接注销；实现名**没有** `system.` 前缀（02b §2.3：连接级与请求级不同类） |

### 2.2 仓库

| 方法 | 参数 | 返回 |
|---|---|---|
| `repo.inspect` | `path` | `{exists, isRepo, root, name, originUrl, defaultBranch, alreadyBound, reason}`（U15 D2：只读探测；**"不是仓库"是 ok 数据**，不是错误帧） |
| `repo.pick` | — | `{path, cancelled}`（U15 D1：内核调系统文件夹选择器；取消是 `ok`+`cancelled:true`，无图形界面是 `NOT_SUPPORTED`） |
| `repo.bind` | `path` | `repo` |
| `repo.unbind` | `repoId` | `{removed:bool}`（C11：未绑定的 id → `REPO_NOT_BOUND`，§1.2 的未知 id 规则） |
| `repo.list` | — | `repo[]` |
| `repo.branches` | `repoId` | `branch[]` |
| `repo.diff` | `repoId, base, head, maxChars?` | `{stat, patch, truncated}` |

### 2.3 Bot

| 方法 | 参数 | 返回 |
|---|---|---|
| `bot.list` | `repoId` | `bot[]` |
| `bot.create` | `repoId, name, permission?, agentKind?` | `bot`（S8：`agentKind` 只收缺省/`null`，见 §4.10） |
| `bot.set_permission` | `botId, permission` | `bot` |
| `bot.delete` | `botId` | `{removed:bool}` |

### 2.4 任务

> **S10 实现了前三行**（`task.dispatch` / `task.cancel` / `task.status`）；S15 加了
> `task.latest`（单条、只读，供重连恢复中断态）；**D07 补上 `task.list`**（Actions 页要的是
> 整个仓库的运行列表，单条读不够；键集分页、真实 `tasks` 行、无样例）。

| 方法 | 参数 | 返回 | 状态 |
|---|---|---|---|
| `task.dispatch` | `botId, prompt, baseRef?` | `task`（queued 载荷） | ✅ §4.3（S10） |
| `task.cancel` | `taskId` | `task` | ✅ §4.3（S10，running 时异步生效） |
| `task.status` | `taskId` | `task` | ✅ §4.3（S10） |
| `task.latest` | `botId` | `task` 或 `null` | ✅ S15（D8：重连恢复中断态；只查最近一条，非全列表） |
| `task.list` | `repoId` **或** `botId`（恰好一个）, `state?`, `cursor?`, `limit?` | `{tasks, nextCursor}` | ✅ §4.14.4（D07） |

### 2.6 权限审计（S16）

| 方法 | 参数 | 返回 | 说明 |
|---|---|---|---|
| `audit.list` | `botId?`, `repoId?`, `afterSeq?`, `limit?` | `audit[]` | 只读 `<状态根>/audit.jsonl`；每行 `{at, botId, permission, action, resource, effect, source}` + `seq`（D07 追加的行号，兼作 `afterSeq` 游标），不含 key / prompt |


### 2.5 候选变更

| 方法 | 参数 | 返回 |
|---|---|---|
| `candidate.list` | `repoId, taskId?, reviewState?` | `candidate[]`（S11：repoId 必需，见 §4.12） |
| `candidate.approve` | `candidateId` | `candidate` |
| `candidate.reject` | `candidateId, reason?` | `candidate` |
| `candidate.push` | `candidateId` | `candidate` |
| `candidate.open_pr` | `candidateId` | `candidate` |

### 2.6 记忆

| 方法 | 参数 | 返回 |
|---|---|---|
| `memory.charter.get` | `botId` | `{content, rev}` |
| `memory.charter.set` | `botId, content, expectedRev` | `{rev}` |
| `memory.context.preview` | `botId` | `{sources:[{path,level,bytes,truncated,injectedBytes}], totalBytes, omittedBytes, conflict}`（S17：`truncated`/`injectedBytes` 标超限整条跳过，`omittedBytes` 是省略的字节，`conflict=true` 表示派活将被 `CONTEXT_CONFLICT` 阻断；预览本身只读、不抛错） |

### 2.7 接入

| 方法 | 参数 | 返回 |
|---|---|---|
| `agent.list` | — | `agent[]`（已注册通道 + 能力） |
| `agent.capabilities` | `agentKind, target?` | `{flags, unsupported}` |
| `permission.check` | `botId, need` | `{allowed, reason?}` |

### 2.8 工作区

> S7 新增，**V07 修订**。工作区 = 一个真实的 `git worktree`，目录在
> `<状态根>/worktrees/<repoId>/<botToken>/`。`list` 的事实源仍是 `git worktree list` 与目录本身
> （06 §2.5）；`acquire` 自 V07 起同时写 **M4 的 `worktrees` 行**（V02）并在 **V03 分配的分支**上
> 检出，否则提交链（V04/V05）永远拿不到工作区（D06 §6 F2）。

| 方法 | 参数 | 返回 |
|---|---|---|
| `worktree.acquire` | `repoId, botId, baseRef?, purpose?, runId?` | `worktree`（幂等：已有则复用，`reused: true`） |
| `worktree.create` | `repoId, botId, baseRef?, runId?` | `worktree` + `created: bool`（**V09**：只铸造检出，**不移动**工作区） |
| `worktree.get` | `repoId, botId, worktreeId?` | `worktreeDetail`（§4.14.3；**V09** 起可按 id 指名一个检出） |
| `worktree.reset` | `repoId, botId, confirm, task?, worktreeId?` | `{repoId, botId, reset, discardedFiles, discardedDiffSha256, wipCommit}` |
| `worktree.list` | `repoId` | `worktree[]`（不含 `reused`） |
| `worktree.release` | `repoId, botId, worktreeId?` | `{removed: bool, path, released: bool}`（**不删分支**） |

`worktree` 载荷（七个冻结字段 + **V09 的 `worktreeId`**）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `repoId` | string | 12 位 hex |
| `botId` | string | `{repoId}/{name}` |
| `botName` | string | **V09 起是 Bot 的名字**（此前回显目录末段，而末段是路径 token，不是名字） |
| `path` | string | 绝对路径，在 `worktrees` 根之下 |
| `branch` | string | **V07 起** `bot/<botSlug>/<workstream-ulid>`（V03 分配的那条；`main` 与 `fix` 之外没有别的分支方案） |
| `headSha` | string | 8 位小写 hex（边界格式化，同 §4.5） |
| `reused` | bool | 仅 `acquire` 有；`true` = 这次没有创建检出（目录本来就在） |
| `worktreeId` | string | **V09**：`worktrees` 行的 id。一个 Bot 可以拥有多个（跨仓库）检出，七个冻结字段已不足以指名一行 |

### 2.9 工作区指针（V09）

> issue #127 把两个概念拆开：**worktree** = 一个 Bot 拥有的一个真实检出（N 个，可跨仓库）；
> **workspace** = 它**此刻站在哪里**，也就是工具被关在的那个根（恰好一个，会移动）。
> 规划与十项决策见 [V09-workspace-plan](issues/V09-workspace-plan.md)。**V09 没有模型可调的移动**
> ——移动是人的动作（面板 / 调用方），模型侧的移动是 V10。

| 方法 | 参数 | 返回 |
|---|---|---|
| `workspace.get` | `botId` | `workspace`（没有指针行 = 记忆目录：`kind:"memory"`） |
| `workspace.list` | `botId` | `workspaceEntry[]`（这个 Bot 的全部检出，跨仓库） |
| `workspace.use` | `botId, worktreeId, runId?` | `{botId, moved, reason, from, to, checkpoint, effectivePermission, grant}` |
| `workspace.grant` | `botId, repoId, maxPermission` | `{botId, repoId, maxPermission, grantedAt, grantedBy}`（**人的**动作；不是模型工具） |

`workspace` 载荷：`{botId, worktreeId|null, repoId, path, branch, kind:"memory"|"worktree", grant:{repoId, level, effective}|null}`。
`workspaceEntry`：`{worktreeId, repoId, branch, path, state, dirty, leased, current, grant}`。

- **权限**：能站在某个仓库里的级别是 `min(bot.permission, bot_repo_grants.max_permission)`；没有授权行
  = **到不了**（`PERMISSION_DENIED`，什么都不写）。授权入口只有**人/调用方**的三个：`workspace.grant`、
  `bot.create {repoId}`、以及为这对 `(bot, repo)` 取一个检出（`worktree.create` / `worktree.acquire`，
  没有授权时按 Bot 的阶梯写一条）——模型在 V09 没有任何可达入口。完整理由见 V09 §2 D5。
- **移动的前置条件**（顺序即契约）：id 必须是这个 Bot 的检出（`INVALID_PARAMS`）→ 目标不能被别的 run
  租着（`WORKTREE_BUSY`）→ 不能有活跃的 M3 任务租约占着这个 Bot 的工作区（`WORKTREE_BUSY`）→ 目标仓库
  必须有授权（`PERMISSION_DENIED`）→ 原地不动是 no-op（`moved:false`）→ 源检出尽力 checkpoint
  （`wip(workspace-move): checkpoint`，失败也照移）→ 指针 + `workspace_moves` 行一个事务。

---

## 3. 事件（订阅推送）

| topic | 触发 | 载荷 |
|---|---|---|
| `repo.updated` | 绑定/解绑 | `{repoId}` |
| `task.updated` | 状态迁移 | `{taskId, state, errorCode?}` |
| `task.output` | 会话流式 | `{taskId, kind, chunk}` |
| `candidate.proposed` | 新候选 | `{candidateId, taskId}` |
| `candidate.updated` | 审核状态变化 | `{candidateId, reviewState}` |
| `agent.status` | 通道上下线 | `{agentKind, available}` |

**节流**：`task.output` 按 100ms 或 4 KiB 聚合推送，**不逐 token 转发**（02b §5）。

---

## 4. 关键请求/响应示例

### 4.1 `repo.bind`

```json
// 请求
{"type":"req","id":"c1","method":"repo.bind","params":{"path":"/home/u/proj"}}
// 成功
{"type":"res","id":"c1","ok":true,
 "result":{"data":{"repoId":"adec6540a725","name":"proj",
                   "defaultBranch":"main","originUrl":"https://github.com/o/proj","isDirty":true},
           "seq":12}}
// 失败
{"type":"res","id":"c1","ok":false,
 "error":{"code":"NOT_A_REPO","message":"路径不是 git 仓库","field":"path"}}
```

> **`repoId` 是稳定的**（S3.5 D1，见 [08-repo-id-stability.md](08-repo-id-stability.md)）：
> 仍是 12 位十六进制，由**第一次绑定的绝对路径**决定，写入后**永不改变**——加/改/删 remote、
> 重绑同一路径都不会让它变。客户端可以把它当长期缓存的身份用（`bot_id`、分支列表都挂在它上面）。
> 唯一会变的情形是仓库被移动到新路径。

### 4.2 `repo.diff`（简例；完整契约见 §4.6）

```json
{"type":"req","id":"c2","method":"repo.diff",
 "params":{"repoId":"adec6540a725","base":"main","head":"feature"}}
{"type":"res","id":"c2","ok":true,
 "result":{"data":{"stat":{"filesChanged":1,"insertions":2,"deletions":1},
                   "patch":"diff --git ...","truncated":false},"seq":12}}
```

**注意**：字段名用 `camelCase`（帧层统一），数据模型文档用 `snake_case`（落盘统一）。**转换发生在边界，内部不混用。**

### 4.3 `task.dispatch` / `task.status` / `task.cancel`（S10：派活 → 状态变绿 → 磁盘上真有改动）

`task.dispatch` **立即应答**：帧回 `queued`，全部慢活（建工作区、起 Agent 会话、等 prompt）
在内核侧的 worker 线程里跑。状态变化经 `subscribe` 订阅的 `task.updated` 事件推送（本节末尾）。

```json
{"type":"req","id":"c3","method":"task.dispatch",
 "params":{"botId":"adec6540a725/builder","prompt":"补 README 英文版"}}
{"type":"res","id":"c3","ok":true,
 "result":{"data":{"taskId":"01JC5...","state":"queued","botId":"adec6540a725/builder"},"seq":15}}
```

`task.status` / `task.cancel` 回**任务载荷**（S10 的 `orchestrator._payload`，恰好 7+3 字段）：

| 字段 | 类型 | 说明 |
|---|---|---|
| `taskId` | string | ULID（26 字符，时间有序） |
| `botId` | string | 复合键 |
| `state` | string | `queued` / `running` / `succeeded` / `failed` / `cancelled` / `interrupted` |
| `prompt` | string | 原文回显 |
| `baseRef` | string \| null | 派活时给的基分支 |
| `createdAt` | number | epoch 秒 |
| `startedAt` / `endedAt` / `errorCode` | number / number / string | 各自非 `null` 时才出现（**不给 null 占位**） |

生命周期（06 §3.1 状态机，`TaskStore.transition` 是唯一迁移入口）：

```
queued ──worker──▶ running ──stopReason──▶ succeeded | failed | cancelled
   ├──cancel──▶ cancelled        内核重启：活跃行全部标 interrupted
   └──fail────▶ failed            （worker 在开跑之前就失败：C03）
```

`queued → failed` 只在**开跑之前**发生的失败上使用（取工作区被拒 `WORKTREE_CONFLICT`、
租约冲突 `BUSY`）；帧早已回了 `queued`，把这条失败记在任务上是唯一的实话——没有它，任务
会永远停在"排队中"，而这个 Bot 之后每次派活都会是 `BUSY`。终态一律带 `errorCode`
（[C03](issues/C03-lease-reclaim.md) D2）。

**`stopReason` → 状态的映射 fail-closed（D9）**：`end_turn` → `succeeded`（**不代表磁盘上有
改动**——候选变更从磁盘看，S11 的事）、`cancelled` → `cancelled`、其余一律 `failed` +
`INTERNAL`。

取消的两条路径形状不同（原生 runtime 之后仍是这样，只是投递机制变了）：

| 任务状态 | `task.cancel` 做什么 | 返回 |
|---|---|---|
| `queued` | 直接迁移到 `cancelled`，worker 稍后醒来发现终态就退出（**零副作用**）。**C04**：若迁移**之前** worker 已认领过这一行（`started_at` 非空——它是 `queued→running` 唯一的写入方），迁移走的是合法边 `running → cancelled`，此时还**必须**把取消投给会话，否则行终态了而 agent 仍在跑；投递与否不改变应答 | `cancelled` 载荷 |
| `running` | 调 `AgentSession.cancel()`：置标志 + 经 `loop.call_soon_threadsafe` 把 `LoopRuntime.abort(run_id)` 投回该 run 的事件循环；迁移**交给** `prompt()` 的应答（`run.cancelled` → `stopReason: "cancelled"`） | `running` 载荷（取消是异步完成的） |
| 终态 | 不做任何事 | `INVALID_PARAMS`「任务已结束，不能再取消」 |

> **C04 的语义边界**：`cancelled` 应答保证的是「任务终态 + worker 已被通知停下」，**不是**
> 「工作区一个字节都没动过」。已经越过 `queued→running` 的 worker 可能已经建了工作区、
> 插过又释放了租约；停在 prompt 里的那次运行按 D10 的既有口径在一个 turn 内收尾。所以
> 「零副作用」只属于**真的**在认领之前被取消的那一格——测试用 barrier 把它固定住，而不是
> 靠 dispatch 之后立刻 cancel 的时序去赌（[C04](issues/C04-cancel-race.md) §2/§3）。

> **A01 之后**：取消不再跨进程（没有 `session/cancel` 通知可发），也不再有不走事件循环的
> 历史的 `AcpTimeoutError`/`AcpProtocolError` 分支。实现在 `runner.NativeSession.cancel`
> （跨线程投递）与 `run_spec.AgentSession`（接缝）。

错误码（S10 的完整表）：

| 情形 | 码 |
|---|---|
| `botId` / `taskId` 缺失、非字符串、查无此行 | `INVALID_PARAMS` |
| `prompt` 空 / 超 32 KiB（**按 UTF-8 字节**） | `INVALID_PARAMS` |
| `baseRef` 不合法（`ref_name_ok` 的六条形状） | `INVALID_PARAMS` |
| Bot 是 L0 | `PERMISSION_DENIED`（**判定先于一切执行**，D4） |
| 该 Bot 已有活跃任务（queued/running） | `BUSY`（数据级兜底：`tasks_active_per_bot` 部分唯一索引） |
| 模型 provider 不可用 / 传输失败 / 其它 provider 错误 | `ADAPTER_UNAVAILABLE`（缺适配器、缺凭据、`provider_network`）/ `INTERNAL`（其余）（落 `failed` + `errorCode`，不回帧——任务已经发生了） |
| 未知 `stopReason` | `failed` + `INTERNAL`（fail-closed，不猜） |

> **设计取舍**：`BUSY` 而不是自动排队。自动排队会让调用方无法知道何时真正开始；
> 排队由客户端重试或 UI 明确显示「已排队」实现。**两条路都可以，但必须选一条并保持一致**——MVP 选 `BUSY`。

**订阅与事件（S10 D11）**：`subscribe` 是**连接级**方法（不在方法表里，重复调用 = 整体替换）：

```json
{"type":"req","id":"c9","method":"subscribe","params":{"topics":["task.updated"]}}
{"type":"res","id":"c9","ok":true,"result":{"data":{"topics":["task.updated"]},"seq":9}}
{"type":"evt","seq":10,"topic":"task.updated","data":{"taskId":"01JC5...","state":"running"}}
```

- topic 白名单 = `task.updated`（S10 只有一个；07 §3 的其它 topic 仍是后续切片）；
- 白名单外 / 空数组 → `INVALID_PARAMS`（拼错名字当场报错，不静默吞掉）；
- `evt` 的 `seq` 与 `res` 共用同一连接计数器（客户端丢帧检测跨帧连续）；
- 订阅**随连接死**：断开即注销，内核不保存任何订阅状态（02b §2.3）；
- `task.updated` 载荷恰好 `{taskId, state, errorCode?}`——**不是**完整任务载荷，
  要细节就发 `task.status`（07 §3 表的既有约定）。

### 4.4 `permission.check`

```json
{"type":"req","id":"c4","method":"permission.check",
 "params":{"botId":"adec6540a725/builder","need":"push"}}
{"type":"res","id":"c4","ok":true,
 "result":{"data":{"allowed":false,"reason":"需要 L2，当前 L1"},"seq":15}}
```

### 4.5 `repo.branches`（S4）

```json
// 请求：参数只有 repoId（没有 ref / pathspec；切分支与 diff 是之后的切片）
{"type":"req","id":"c5","method":"repo.branches","params":{"repoId":"adec6540a725"}}
// 成功：data 是**数组**，按 refname 字典序；空数组 = 空仓库，是成功
{"type":"res","id":"c5","ok":true,
 "result":{"data":[{"name":"feature","sha":"c7a21ad7","isCurrent":false,"upstream":null},
                   {"name":"main","sha":"c7a21ad7","isCurrent":true,"upstream":"origin/main"}],
           "seq":16}}
// 失败：repoId 查不到 / 绑定的路径已不是 git 仓库（目录或 .git 被删）
{"type":"res","id":"c5","ok":false,
 "error":{"code":"REPO_NOT_BOUND","message":"仓库路径已不存在"}}
```

`branch` 载荷字段（**不多不少四个**）：

| 字段 | 类型 | 规则 |
|---|---|---|
| `name` | string | 去掉 `refs/heads/` 的短名；带 `/` 的原样保留（`feat/x`） |
| `sha` | string | **8 位**小写十六进制（git 给 40 位；截断发生在内核的边界层，客户端只拿 8 位） |
| `isCurrent` | boolean | `HEAD` 指向它才为 `true`；**游离 HEAD 时全部 `false`** |
| `upstream` | string \| null | `%(upstream:short)`；没有 upstream 时是 **`null`**，不是 `""` |

顺序与范围：

- 顺序固定为 refname 字典序（`for-each-ref` 的缺省），**不**把当前分支提到最前——稳定顺序才能被客户端/测试断言。
- 只列**本地**分支（`refs/heads/`）。remote-tracking（`origin/main`）**不会**出现：它是别名不是分支，混进来会让"共几个分支"与"当前分支"同时失真。

错误码（**不许新增码**，07 §1.3 的既有六码之内）：

| 情形 | 码 | 可重试 |
|---|---|---|
| `repoId` 缺失 / 不是非空字符串 | `INVALID_PARAMS` | 修正后 |
| `repoId` 查不到 | `REPO_NOT_BOUND` | 否 |
| 绑定的路径已不是 git 仓库（目录 / `.git` 被删） | `REPO_NOT_BOUND` | 否 |
| `git` 不存在 | `ADAPTER_UNAVAILABLE` | 是 |
| `git` 超时 | `INTERNAL` | 是 |
| 空仓库（0 提交） | **成功**，`data: []` | — |

> 「路径已不存在」用 `REPO_NOT_BOUND` 而不是 `INTERNAL`：码表不许扩，而 `INTERNAL` 会把
> 「用户删了仓库」这种**正常处境**报成"未预期错误需报障"（S4 D5 的裁决）。
>
> 分支列表**不落库**（[06-data-model §8](06-data-model.md)）：每次按需从 git 读，
> 所以用户 `git switch` 之后刷新页面就能看到，不存在"缓存过期"这一类问题。

---

### 4.6 `repo.diff`（S5：点分支 → 看到 diff）

```json
// 请求：base / head 是任意可解析成 commit 的 ref 名（分支、tag、提交号都行）
{"type":"req","id":"c6","method":"repo.diff",
 "params":{"repoId":"adec6540a725","base":"main","head":"feature","maxChars":100000}}
// 成功：data 是**对象**；stat 描述完整差异，patch 可能被 maxChars 截断
{"type":"res","id":"c6","ok":true,
 "result":{"data":{"stat":{"filesChanged":2,"insertions":3,"deletions":1},
                   "patch":"diff --git a/f.txt b/f.txt\nindex 4cb29ea..6addb9b 100644\n...",
                   "truncated":false},
           "seq":17}}
// 失败：ref 不存在 / 不是 commit / 两个 ref 没有共同祖先
{"type":"res","id":"c6","ok":false,
 "error":{"code":"BAD_REF","message":"分支或提交不存在","field":"head"}}
```

**语义一句话**：三点 `base...head`（共同祖先 → head）——报的是"head 相对共同祖先改了什么"，
**不**把 base 在分支点之后自己的提交算进来（两点语义会；S5 D1）。

`data` 载荷（**不多不少三个字段**）：

| 字段 | 类型 | 规则 |
|---|---|---|
| `stat` | object | `{filesChanged, insertions, deletions}`，三个非负整数。`filesChanged` 是 git numstat **记录数**（含二进制、gitlink、纯 mode 变更）；插入/删除是各行数值求和（二进制的 `-` 记 0）。**不受截断影响**——统计描述完整差异 |
| `patch` | string | 完整 patch 文本（可能为 `""`：base 与 head 同一 commit 是**成功**，不是错误）。超过 `maxChars` 时按**字符**切（允许切在行中间），不静默丢内容：`truncated` 会告诉客户端 |
| `truncated` | boolean | `len(完整 patch) > maxChars`；只影响 `patch`，**不影响** `stat` |

`maxChars` 规则（S5 D6）：

| 项 | 值 / 规则 |
|---|---|
| 缺省 | `100000` |
| 合法区间 | `[1000, 200000]` |
| 类型 | 必须是 `int` 且**不是 `bool`**（`True` 是 `int` 子类，`isinstance(True, int)` 为真） |
| 越界 | `INVALID_PARAMS`（**不夹紧**：夹紧会让调用方以为拿到了它要的长度） |

错误码（**不许新增码**，07 §1.3 的既有码之内；顺序 = 参数形状 → 资源存在 → ref → 语义）：

| 情形 | 码 |
|---|---|
| `repoId` 缺失 / 非字符串 / 空 | `INVALID_PARAMS` |
| `repoId` 查不到 | `REPO_NOT_BOUND` |
| `base`/`head` 缺失 / 非字符串 / 空 / 超长 / 控制字符 / lone surrogate / `-` 开头 | `INVALID_PARAMS` |
| 仓库路径已不存在（目录或 `.git` 被删）**先于 ref 判** | `REPO_NOT_BOUND` |
| ref 解析不到（不存在 / 不是 commit，例如 tree id） | `BAD_REF` |
| 两个 ref 没有共同祖先（三点没有 merge base） | `BAD_REF`（文案「两个 ref 没有共同祖先，无法比较」） |
| `git` 不存在 | `ADAPTER_UNAVAILABLE` |
| `git` 超时 | `INTERNAL`（同 S3 D6，S19 的 doctor 再细化） |
| 仓库含非 UTF-8 的 ref 名（S5 D3.2 / U15） | `NOT_SUPPORTED` |
| 成功（含空差异） | `ok: true` |

> **不落库、不缓存**（[06-data-model §8](06-data-model.md)）：每次按需从 git 读。
> 缓存会让「用户刚 `git commit` 完」看到旧 diff，比慢更糟。
>
> **只到 `<a>...<b>`**：不支持 pathspec（`-- path`）、不开 rename 检测（重命名 = 一删一增）、
> 不做语法高亮（只按行着色，前端的事）。


### 4.7 `bot.list`（S6：左栏的 Bot）

```json
// 请求：repoId 是已绑定仓库的 12 位 id
{"type":"req","id":"c7","method":"bot.list","params":{"repoId":"adec6540a725"}}
// 成功：data 是**数组**；M1 每个仓库恰好一个预置 Bot（第一次 bot.list 时惰性播种）
{"type":"res","id":"c7","ok":true,
 "result":{"data":[{"botId":"adec6540a725/builder","repoId":"adec6540a725","name":"builder",
                    "permission":"L1","agentKind":null,"charterRev":3254720643,
                    "charterSummary":"尚未填写职责",
                    "memoryPath":"/home/u/.postel/bots/adec6540a725/builder"}],
           "seq":18}}
```

`bot` 载荷（**恰好 8 个字段，不多不少**，S6 D1）：

| 字段 | 类型 | 规则 |
|---|---|---|
| `botId` | string | `{repoId}/{name}`（06 §2.2 的复合主键） |
| `repoId` | string | 12 位 hex |
| `name` | string | 06 §2.2 白名单 `^[a-z][a-z0-9-]{0,31}$` |
| `permission` | string | `L0` / `L1` / `L2` / `L2+` 之一；新建默认 `L1`（S8 D2） |
| `agentKind` | string \| **null** | M1 是 **`null`（未选择）**：S9 之前没有任何通道被验证过，编一个适配器名等于宣称"已支持"（04 §6 禁止） |
| `charterRev` | number | 见 §4.8：`int(sha256(charter 内容)[:8], 16)` |
| `charterSummary` | string | charter 第一个正文段落的摘要（>80 字符截断加 `…`）；没有正文时 `"尚未填写职责"` |
| `memoryPath` | string | **绝对路径**：`<状态根>/bots/<repoId>/<name>`（不伪装 `~`，S6 D9） |

**S8 起这是纯读**：M1 的"惰性播种"（一个读方法会落一行）已删除（S8 D7，U17 的第一半）。
一个 Bot 都没有的仓库回空数组 `[]`，**不落行、不建目录**——创建是人的动作（§4.10 的
`bot.create`）。页面据此显示「这个仓库还没有 Bot。」+「新建 Bot」。

错误码（**不许新增码**，07 §1.3 之内）：

| 情形 | 码 |
|---|---|
| `repoId` 缺失 / 非字符串 / 空 | `INVALID_PARAMS` |
| `repoId` 查不到 | `REPO_NOT_BOUND` |
| 记忆目录 / charter 读失败（权限、磁盘满） | `INTERNAL` |

> **不探测仓库路径是否还在**：Bot 元数据在 `state.db`、charter 在状态根，与仓库目录是否存在
> 无关——仓库被删了，仍应能读到它给 Bot 写的 charter（审计材料）。只有 `repoId` 查不到才报
> `REPO_NOT_BOUND`。

### 4.8 `memory.charter.get`（S6：charter 全文）

```json
{"type":"req","id":"c8","method":"memory.charter.get","params":{"botId":"adec6540a725/builder"}}
{"type":"res","id":"c8","ok":true,
 "result":{"data":{"content":"# builder\n\n## 身份\n\n…","rev":3254720643},"seq":19}}
```

`data` 载荷（**恰好两个字段**）：

| 字段 | 类型 | 规则 |
|---|---|---|
| `content` | string | charter 全文（可能是空串；M1 的播种会先写入空白骨架） |
| `rev` | number | `int(sha256(content.encode("utf-8")).hexdigest()[:8], 16)`——整数、随内容变、无状态 |

**内容的事实源是文件**（`<状态根>/bots/<repoId>/<name>/charter.md`，权限 `0600`），**不落库**
（06 §8）。`rev` 永远由这次读到的 `content` 现场算，不从 DB 读快照——`bots.charter_rev` 列已在
schema v7 删除（#38 / 06 U17②）；`memory.charter.set`（S22）尚未实现，`rev` 的并发编辑语义
（`expectedRev`）随那一刀一起裁决。
目录缺失时自愈（缺什么建什么）；**已存在的 charter 绝不覆盖**（用户编辑不可丢）。读失败
（权限 / 磁盘）→ `INTERNAL`。

错误码：

| 情形 | 码 |
|---|---|
| `botId` 缺失 / 非字符串 | `INVALID_PARAMS` |
| `botId` 格式合法但查不到（含路径穿越企图） | `INVALID_PARAMS`（文案「找不到这个 Bot」；07 §1.3 没有更贴的码，M1 不擅自扩码表） |
| charter 读失败（权限、磁盘满） | `INTERNAL` |

### 4.9 `worktree.acquire` / `list` / `release`（S7：分配工作区）

```json
{"type":"req","id":"c9","method":"worktree.acquire",
 "params":{"repoId":"adec6540a725","botId":"adec6540a725/builder","baseRef":"main"}}
{"type":"res","id":"c9","ok":true,"result":{"seq":9,"data":{
  "repoId":"adec6540a725","botId":"adec6540a725/builder","botName":"builder",
  "path":"/home/u/.postel/worktrees/adec6540a725/builder",
  "branch":"bot/builder/workspace","headSha":"91a5baa7","reused":false}}}
```

`baseRef` 缺省用 `repo.defaultBranch`；`reused: true` 表示这次只读、没有任何写操作。回收：

```json
{"type":"req","id":"c10","method":"worktree.release",
 "params":{"repoId":"adec6540a725","botId":"adec6540a725/builder"}}
{"type":"res","id":"c10","ok":true,"result":{"seq":10,"data":{
  "removed":true,"path":"/home/u/.postel/worktrees/adec6540a725/builder"}}}
```

`removed: false` 只出现在"本来就没有工作区"（重复回收不是错误）。错误码：

| 情形 | 码 |
|---|---|
| `repoId` / `botId` 缺失或类型错 / `botId` 查不到或属于别的仓库 | `INVALID_PARAMS` |
| `repoId` 查不到；仓库路径被删 / `.git` 被删 | `REPO_NOT_BOUND` |
| `baseRef` 形状不合法；没有默认分支又没给 `baseRef` | `INVALID_PARAMS` |
| `baseRef` 解析不到（含 0 提交的空仓库） | `BAD_BASE_REF` |
| 目录被占用 / 工作区脏（回收会丢东西）/ 分支被别的 worktree 占着 | `WORKTREE_CONFLICT`（**S7 新增码**） |
| git 不存在 | `ADAPTER_UNAVAILABLE` |
| git 超时 / `worktree add` 或 `remove` 因其它原因被拒 | `INTERNAL` |
| 仓库含非 UTF-8 的 ref 名 | `NOT_SUPPORTED` |

---

### 4.10 `bot.create` / `bot.set_permission`（S8：人建 Bot、人改权限）

```json
{"type":"req","id":"c11","method":"bot.create",
 "params":{"repoId":"adec6540a725","name":"qa-1","permission":"L2"}}
{"type":"res","id":"c11","ok":true,"result":{"seq":11,"data":{
  "botId":"adec6540a725/qa-1","repoId":"adec6540a725","name":"qa-1",
  "permission":"L2","agentKind":null,"charterRev":1525472935,
  "charterSummary":"尚未填写职责",
  "memoryPath":"/home/u/.postel/bots/adec6540a725/qa-1"}}}
```

返回的就是 §4.7 的 `bot` 载荷（**同样八个字段**）。建 Bot 同时建出记忆空间
（`<状态根>/bots/<repoId>/<name>/` + `charter.md` 模板 + `memory/` + `sessions/`，0700/0600）；
已有 `charter.md` 绝不覆盖。

`permission` 五条规则（S8 D2）：

| 入站 | 结果 |
|---|---|
| 缺字段 / `null` | 默认 **`L1`**（05 §2.2「新建 Bot」） |
| `L0` / `L1` / `L2` / `L2+` | 接受，落库并回载荷 |
| `L3` / `L4` | `NOT_SUPPORTED`——认识这两个名字，第一版不授予 |
| 其它（`L9` / `l1` / `""` / 数字） | `INVALID_PARAMS` |

`L3`（跨仓库 PR）与 `L4`（合并）**不在** `L0 < L1 < L2 < L2+` 这根梯子上（01 §4：不同维度），
所以"持 `L2+`"不蕴含"能对上游开 PR"。

改权限：

```json
{"type":"req","id":"c12","method":"bot.set_permission",
 "params":{"botId":"adec6540a725/qa-1","permission":"L1"}}
{"type":"res","id":"c12","ok":true,"result":{"seq":12,"data":{ …同上八字段，permission 为 "L1" }}}
```

`permission` 是**必填**（改权限没有"默认值"）；写成当前值也成功（幂等，不产生无意义的写）。

错误码：

| 情形 | 码 |
|---|---|
| `repoId` 缺失 / 非字符串 / 空 | `INVALID_PARAMS` |
| `repoId` 查不到 | `REPO_NOT_BOUND` |
| `name` 不在 06 §2.2 白名单（`^[a-z][a-z0-9-]{0,31}$`）或不是字符串 | `INVALID_PARAMS` |
| 同一仓库已有同名 Bot | `ALREADY_EXISTS`（**S8 新增码**，409） |
| `permission` 是 `L3` / `L4` | `NOT_SUPPORTED` |
| `permission` 是别的字符串或非字符串（**改权限时**缺字段 / `null` 也在此列） | `INVALID_PARAMS` |
| `agentKind` 给了字符串（S9 之前没有任何通道被验证过） | `NOT_SUPPORTED` |
| `agentKind` 给了非字符串的非 null 值 | `INVALID_PARAMS` |
| `botId` 缺失 / 非字符串 / 查不到 | `INVALID_PARAMS` |
| 记忆目录 / charter 读写失败（权限、磁盘满） | `INTERNAL` |

两条如实说明：

1. **权限只被存下来、显示出来，尚未被强制执行**——执行在 S16（权限门）。在此之前，
   `permission` 的价值是"人第一次能看见并修改它"，不是"它挡住了什么"。
2. **`bot.create` 不检查仓库路径是否还在**：它只写状态根、不读 git（S8 D9）。仓库回到原路径
   时 `repo_id` 不变，这一行就能重新用。

### 4.11 `agent.list` / `agent.capabilities`（S9 起；A01 起由**原生 runtime**回答）

> **现行为（A01 之后）**：没有子进程、没有握手、没有 `POSTEL_ACP_COMMAND`。这两个帧名与载荷
> 字段是 S9 定下的页面契约，A01 把答案换成了进程内的原生 runtime（[A01 D7](issues/A01-acp-removal.md)）。
> 实现：`api/agents.py` 的 `AgentsService`（配置来自 `runner.ProviderConfig`）。

`agent.list` 与 `agent.capabilities` 都**不起进程、不联网**：前者回答登记了几条通道，后者回答
配置的 provider/model 能力与版本。耗时是一次函数调用的真实耗时（微秒级），因此**没有超时码**。

```json
{"type":"req","id":"c13","method":"agent.list","params":{}}
{"type":"res","id":"c13","ok":true,"result":{"seq":13,"data":[
  {"agentKind":"native","command":[],"available":true}]}}
```

```json
{"type":"req","id":"c14","method":"agent.capabilities","params":{"agentKind":"native"}}
{"type":"res","id":"c14","ok":true,"result":{"seq":14,"data":{
  "agentKind":"native","available":true,"protocolVersion":"native/1",
  "agentName":"Postel native runtime","agentVersion":"0.3.0",
  "flags":["streaming","tools","approvals"],
  "unsupported":[],"elapsedMs":0}}}
```

`agent.list` 的条目：

| 字段 | 类型 | 说明 |
|---|---|---|
| `agentKind` | string | 通道 id，恒为 `native`（描述**接缝**不描述产品，S9 D1 的原话仍然成立） |
| `command` | string[] | 恒为 `[]`：原生 runtime 不是可执行文件，没有命令可拉起 |
| `available` | bool | `runner.ProviderConfig.available`：**配置事实**（provider 受支持 + model + base URL + 凭据齐），不是「装没装某个程序」 |

`agent.capabilities` 的载荷：

| 字段 | 类型 | 说明 |
|---|---|---|
| `agentKind` / `available` | string / bool | 成功时 `available` 恒为 `true` |
| `protocolVersion` | string | `"native/1"`（**不是**协商出来的协议号：本接缝不跨进程，没有可协商的对端） |
| `agentName` / `agentVersion` | string | `"Postel native runtime"` + 内核版本（`postel_studio.__version__`） |
| `flags` | string[] | 由**配置**派生：`streaming` 恒有；`tools` 来自 `runner.NATIVE_CAPABILITIES`；配了 model 才有 `approvals` |
| `unsupported` | string[] | 恒为 `[]`（参数里没有「请求某能力」的入口） |
| `elapsedMs` | int | 这次调用的真实耗时（不握手，所以是 0 或个位数） |

错误码：

| 情形 | 码 |
|---|---|
| `agentKind` 缺失 / 非字符串 / 空 / 不是 `native` | `INVALID_PARAMS` |
| `target` 非 null（S9 保留字：帧里指定可执行文件） | `NOT_SUPPORTED`（原生 runtime 下这条门更要守） |
| 没有可用的模型凭据 | `ADAPTER_UNAVAILABLE`（页面已有文案，可重试） |

三条如实说明：

1. **`ADAPTER_TIMEOUT` 不再是本面板的答案。** 没有对端就没有「等应答超时」；这个码留在
   §1.3 表里是因为它是稳定契约（历史客户端仍可能按它渲染），但本帧不再产生它。
2. **`agent.list` 的 `available` 仍然只是配置事实。** 凭据齐也可能被对端拒绝（401/429），
   那是**一次 run** 的失败（`failed` + `ADAPTER_UNAVAILABLE`/`INTERNAL`），不是检测面板能预言的。
3. **`bot.agentKind` 仍不可写**：没有选通道的 UI，`bot.create` 继续拒绝非 null 的 `agentKind`
   （U18，S10 已裁决缺省通道；原生下只有一条通道，选择器仍然没有用户路径）。

### 4.11a 历史：S9 的 ACP 握手（已删除，A01）

A01 之前本节写的是「`agent.capabilities` 起一个子进程、发一次 `initialize`、读一行、把进程回收」，
载荷是 `agentKind: "acp-stdio"` + `command: ["opencode","acp"]` + 摊平出来的 `flags`，错误码里有
历史码 `ADAPTER_TIMEOUT`（30 秒）与 `POSTEL_ACP_COMMAND` 的 fail-closed。这段记录保留在
[S9 规格](issues/S9-agent-detect.md) 与 [A01 §6](issues/A01-acp-removal.md) 里：契约的**形状**
（两个帧、字段名）没变，变的是答案来自谁。

### 4.12 `candidate.list`（S11：任务成功后的一条候选详情）

`candidate.list` 是 S11 唯一新增的帧方法；S12 的收件箱列表也用它（按 `repoId` 取多条，
后端按 `created_at DESC` 排）。`taskId` 是详情卡的单行读，`reviewState` 是 06 §3.2 的筛选。

```json
{"type":"req","id":"c20","method":"candidate.list",
 "params":{"repoId":"adec6540a725","taskId":"01J..."}}
{"type":"res","id":"c20","ok":true,"result":{"seq":20,"data":[{
  "candidateId":"cand_01J...","taskId":"01J...","botName":"builder",
  "branch":"bot/builder/mym4tc1e","baseSha":"02c9...","headSha":"96fb...",
  "filesChanged":1,"insertions":1,"deletions":0,"reviewState":"local_only",
  "remote":null,"target":null,"createdAt":1795760000.0}]}}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `candidateId` | string | `cand_` + ULID |
| `taskId` / `botName` | string | 派生自任务/分支，候选表不冗余存 bot/repo |
| `branch` | string | `bot/<bot>/<ULID 随机尾部 8 位>`（S11 D1，见 issue §8 的撞车实测） |
| `baseSha` / `headSha` | string | 40 位 commit id；base 是**任务开始时的工作区 HEAD**，不是派活的 baseRef（D2） |
| `filesChanged` / `insertions` / `deletions` | int | 来自 `git diff --numstat`，与 S5 的 `repo.diff.stat` 同口径；**不是**缓存的 diff 文本 |
| `reviewState` | string | S11 恒 `local_only`（06 §3.2 的其余状态由 S13 写入） |
| `remote` / `target` | string \| null | `local_only` 时为 `null` |
| `createdAt` | number | epoch 秒 |

错误码：`repoId` 缺失/非字符串 → `INVALID_PARAMS`；仓库未绑定 → `REPO_NOT_BOUND`；
`taskId` / `reviewState` 形状不对 → `INVALID_PARAMS`。

**diff 从哪来**：载荷里没有 patch。页面拿 `baseSha` / `headSha` 再发 `repo.diff`（§4.6），
因此 diff 与 S5 的渲染件逐字一致，也遵守 06 §8「diff 不落库、不缓存」。

**事件**：任务成功后内核发 `candidate.proposed`（`{candidateId, taskId}`），细节由客户端
再发一次 `candidate.list` 取（03 §3 的载荷约定）。



---

### 4.13 `candidate.approve` / `candidate.reject`（S13：人的决定）

```json
{"type":"req","id":"r1","method":"candidate.approve","params":{"candidateId":"cand_01J..."}}
{"type":"res","id":"r1","ok":true,"result":{"seq":22,"data":{/* candidate，reviewState=approved */}}}

{"type":"req","id":"r2","method":"candidate.reject",
 "params":{"candidateId":"cand_01J...","reason":"改动没过测试"}}
{"type":"res","id":"r2","ok":true,"result":{"seq":23,"data":{/* candidate，reviewState=rejected，rejectReason 已填 */}}}
```

| 规则 | 说明 |
|---|---|
| 状态机 | `REVIEW_TRANSITIONS`（06 §3.2）：`local_only → approved` 合法；`rejected → approved`、`approved → *`、`→ merged` 均非法 |
| 理由 | `reason` 可选，trim 后 UTF-8 字节上限 2000（S13 D2）；落 `candidates.reject_reason` 列，随状态原子更新 |
| 竞态 | 两个请求同时改一行：`UPDATE … WHERE review_state = <from>` 只有一个命中，输家 `INVALID_PARAMS`（不覆盖赢家理由） |
| 事件 | 成功后 `candidate.updated`，载荷 `{candidateId, reviewState}`（07 §3 早已登记） |
| 错误码 | `candidateId` 缺失/不存在/状态非法/理由过长 → `INVALID_PARAMS`（既有码，无新增） |
| 权限 | 服务端在 S16 才强制；S13 的 UI 禁用只是提示（03 §4.7），不能当安全边界 |
| 不做 | `push` / `open_pr` 属 S16；**永不提供合并** |

---

## 4.14 D04 RPC core（方法 / 事件 / caps，全部为新增行）

> 本节的正文由 D04 追加；上文 §1–§4 的原文未改动。命名与包络沿用 §1，字段 `camelCase`，
> 数据模型层仍是 `snake_case`。错误码只用 §1.3 表内的（D04 只新增 `RUN_BUSY` / `REMOTE_AUTH`）。

### 4.14.1 方法

| 组 | 方法 | 参数 | 返回 |
|---|---|---|---|
| bots | `bot.list` | `repoId?`（给了走 S6 载荷，没给走全局名册） | `bot[]` |
| | `bot.get` | `botId` | `bot`（v10，含 `deletedAt`） |
| | `bot.presets` | — | `{presets: [{role, label, hint, permission, default}]}`（D09：创建界面的两个角色预设，服务端唯一事实源） |
| | `bot.create` | `repoId?`（给了走 S8；没给走全局）、`name`、`role?`（`manager`/`worker`，D09）、`permission?`、`approvalMode?`、`color?`、`avatarSeed?`、`provider?`、`model?`、`originRepoId?`、`folderId?` | `bot` |
| | `bot.update` | `botId` + 可选 `name`/`role`/`permission`/`color`/`avatarSeed`/`provider`/`model`/`approvalMode`/`folderId` | `bot` |
| | `bot.delete` | `botId` | `{removed, botId, deletedAt, cancelledTaskIds}` |
| | `bot.import.inspect` | `path`（本地目录绝对路径或 `~` 开头） | `{path, file, name, nameBase, collision, charterBytes, preview, permission, role, maxCharterBytes}`（U22：只读预览；读的是该目录的 `charter.md`，没有时 `AGENTS.md`；`name` 是**已解析撞名**的最终名） |
| | `bot.import` | `path` | `bot`（v10，与 `bot.create` 同载荷；U22：永远 `worker`/`L1`，`defaultApprovalMode` 继承设置；行最后落库，失败不留 Bot） |
| folders | `folder.list` | — | `folder[]` |
| | `folder.create` | `name`, `position?` | `folder` |
| | `folder.rename` | `folderId, name` | `folder` |
| | `folder.delete` | `folderId` | `{removed, folderId}` |
| groups | `group.list` / `group.get` | — / `groupId` | `group[]` / `group` |
| | `group.create` / `group.update` / `group.delete` | `name` / `groupId, name` / `groupId` | `group` / `group` / `{removed, groupId}` |
| | `group.members.add` / `group.members.remove` | `groupId, botIds` | `group` |
| threads | `thread.list` | `kind?`, `botId?`, `groupId?`, `repoId?`, `limit?` | `thread[]` |
| | `thread.get` / `thread.create` | `threadId` / `kind` + 目标 + `title?` | `thread` |
| | `thread.messages` | `threadId, beforeSeq?, limit?` | `{messages, hasMore, nextBefore}` |
| | `thread.read` | `threadId, afterSeq?, limit?` | `{messages, hasMore, nextAfter}` |
| | `thread.send` | `threadId, body, mentions?, botId, botIds?`（U18：`botIds` 是一条消息派给谁；`bot` 线程忽略它。U23：`botIds` 去重后 **>1 只允许 `group` / `repo` 线程**，其余表面 `PERMISSION_DENIED`；每个 id 必须属于该会话——群成员 / 该仓库的 Bot（`origin_repo_id`），外来 id `PERMISSION_DENIED` 且不落任何行） | `{message, run, runs}`（`run` = 第一个，兼容老客户端；`runs` = 这一条派出去的每个回合） |
| | `thread.interrupt` | `threadId` | `{threadId, runId, interrupted}` |
| | `thread.subscribe` | **连接级**（不进方法表）：`threadId` | `{threadId, topics}` |
| runtime | `run.status` / `run.cancel` / `run.retry` | `runId` | `run` / `run` / `{run}` |
| | `run.approve` | `runId, approvalId, decision`(`allow`/`deny`), `scope?`(`once`/`run`) | `{approvalId, runId, threadId, decision, scope, decidedAt, decidedBy}`；未知/过期/已处理/别的 run 的审批 → `INVALID_PARAMS`（park 的一次性语义；R05 已合入，D04 只做帧↔park 的接线） |
| | `session.get` | `threadId, botId?` | `session` 或 `null`（C11：未知 `threadId` → `INVALID_PARAMS`；已知会话无 session 行仍是 `null`） |
| | `model.list` | — | `model[]` |
| repos | `repo.get` | `repoId` | `repo`（v10 绑定载荷） |
| | `repo.bind` | `path`, `remoteKind?`(`local`/`github`), `reviewPolicy?` | `repo`（给 `remoteKind` 时是 v10 载荷；缺省保持 S3 五字段载荷） |
| | `repo.unbind` / `repo.update` | `repoId` / `repoId` + `reviewPolicy?`/`protectedPaths?` | `{removed, repoId}`（未知 id → `REPO_NOT_BOUND`，§1.2）/ `repo` |
| | `repo.tree` / `repo.readme` / `repo.commits` | `repoId, ref?` / 同 / `repoId, ref?, cursor?` | `{entries, truncated}` / `readme|null` / `{commits, nextCursor}` |
| remote | `remote.account.list` | — | `account[]` |
| | `remote.account.connect` | `token` | `account`（token 永不回显） |
| | `remote.account.disconnect` | — | `{connected:false, disconnected:N}` |
| | `remote.pr.list` / `remote.pr.get` / `remote.pr.create` | `repoId, state?, cursor?` / `repoId, number` / `repoId, head, base, title, body?, draft?` | `{pullRequests, nextCursor}` / `pr` / `pr` |
| | `remote.comment.post` | `repoId, number, body` | `comment`（正文逐字入库） |
| settings | `settings.get` / `settings.set` | — / 部分对象 | `settings` |

`bot`（v10，13 字段）：`botId, name, permission, color, avatarSeed, provider, model,
approvalMode, folderId, originRepoId, deletedAt, createdAt, role`（`role` 是 D09 追加的**第 13
个**字段；前 12 个的含义与顺序未变）。`bot.presets` 的每一项：`role, label, hint, permission,
default`——`role`/`permission` 是展开后的两根轴，`label`/`hint` 是弹窗文字，`default` 标记
预选（今天是 `worker`）。
`folder`：`folderId, name, position, createdAt`。`group`：`groupId, name, memberIds, createdAt,
updatedAt`。`thread`：`threadId, kind, botId, groupId, repoId, title, createdAt, updatedAt,
lastMessageAt, lastSeq`。`message`：`messageId, threadId, seq, role, authorKind, botId, body,
content, bodyModel, createdAt`。`run`：`runId, threadId, botId, state, origin, provider, model, errorCode?,
createdAt, startedAt?, finishedAt?, usage?`。`session`：`sessionId, threadId, botId, state,
transcriptPath, lastCheckpoint, createdAt, updatedAt`。`repo`（v10）：`repoId, name, path,
originUrl, defaultBranch, remoteKind, remoteOwner, remoteName, remoteId, defaultRemoteBranch,
defaultRef, reviewPolicy, protectedPaths, capabilities, addedAt, updatedAt`。`pr`：`repoId, number,
title, body, state, draft, head, base, author, createdAt, updatedAt`（PRP 无法表达 `merged`，
G01 D10/Q2，故不发明该字段）。`account`：`accountId, platform, login, displayName, avatarUrl,
scopes, connected, connectedAt, lastUsedAt`（绝不含 `token_ref`）。`model`：`provider, modelId,
maxContext, tools, parallelToolCalls, reasoning, images, streaming, cost?`。`settings`：
`defaultProvider, defaultModel, defaultApprovalMode, theme, defaultReasoning, density, locale,
timezone, chatPreferences, approvalRules, localIdentity, checkoutLimit`（`approvalRules` U28 追加；
`localIdentity` / `checkoutLimit` U27 追加，见 §4.14.9 / §4.14.10；盘上规则无效时读载荷另带
只读的 `approvalRulesError`）。

`message.bodyModel`（U08 追加，additive）：服务端合成的渲染模型 ——
`{trusted, bot, parts}`，`bot` 是 `{botId, name, state}`（或 `null`），`parts[]` 是
`{kind: text|code|mention, …}`；`mention` 带 `botId, name, state, actionable, trusted`。
页面按它渲染，**不再**自己解析 marker（[doc 14](../design/14-agent-comment-markers.md) §4–§5；
冻结决策见 [`U08-marker-rendering.md`](issues/U08-marker-rendering.md) D1/D2）。它在消息载荷里是
**第 10 个字段**，其余九个字段的含义与顺序未变；`trusted: false` 的正文里不存在 `mention` 段。

**caps**（D04 冻结）：page ≤ 100（越界报错不夹紧）、message body ≤ 200 000 字符、每条消息
mentions ≤ 10、单次 tool 输出 ≤ 1 MiB（超出带标记截断）、`repo.tree` ≤ 1000 项、
`repo.readme` ≤ 256 KiB、`repo.commits` 每页 ≤ 100。不支持的适配器操作返回已登记的码
（本地仓库的 PR 写 = `PERMISSION_DENIED`，未连接账号 = `REMOTE_AUTH`），绝无静默成功。

### 4.14.2 事件（新增 topic）

| topic | 触发 | 载荷 |
|---|---|---|
| `run.started` | run 开始执行 | `{runId, threadId, botId, state, provider, model, createdAt}` |
| `run.updated` | run 状态迁移（含终态） | `{runId, threadId, state, errorCode?}` |
| `thread.message.created` | **用户**消息落库 | `{threadId, message}` |
| `thread.message.delta` | 助手流式文本 | `{threadId, runId, messageId, delta}` |
| `thread.message.done` | 助手消息完成并落库 | `{threadId, runId, message}` |
| `agent.tool.started` / `agent.tool.updated` / `agent.tool.done` | 运行时 tool 事件（updated 在**重试**时发一次：C11；方法表的解析器把本表第 2 列当方法名，所以这一格不加反引号） | `{threadId, runId, callId, name, state, input/output/result?}` |
| `approval.requested` | 运行时 `ask` | `{threadId, runId, approvalId, callId, question, tool, risk, repoId, submissionId}`（后两个字段 **U05-S20**：run 所在的仓库与**审批发生时**已存在的活跃提交；记忆目录的 run 或还没提交过东西的 run 是 `null`） |
| `approval.resolved` | 一个 parked ask 被决策 | `{threadId, runId, approvalId, decision, scope}` |
| `workspace.updated` | run 解析出自己的工作区 | `{threadId, runId, path, branch, worktreeId, repoId}`（后两个字段 **V09**；`worktreeId:null` = 记忆目录） |
| `workspace.acquired` | 一次取得/铸造/重选检出（V02 起就有的事件，**V09** 才有 sink） | `{worktreeId, repoId, botId, branch, state, runId, reused, created, dirty}` |
| `workspace.released` | 租约交还（run 终态、`worktree.release`、启动期回收） | `{worktreeId, repoId, botId, branch, state, dirty, reclaimed?}` |
| `workspace.reset` | 显式 reset（先 checkpoint 后硬重置） | `{worktreeId, repoId, botId, branch, headSha, discardedFiles, discardedDiffSha256, wipCommit}` |
| `workspace.dirty` | 取得时检出是脏的 | `{worktreeId, repoId, botId}` |
| `workspace.moved` | 工作区指针变了（**V09**） | `{botId, moveId, fromWorktreeId, toWorktreeId, reason, actor, checkpoint?}` |
| `remote.account.updated` | 连接/断开 | `{platform, login, connected}` |
| `remote.pr.created` / `remote.comment.created` | 远程写成功 | `{repoId, number}` / `{repoId, number, commentId}` |

每个运行时事件**先落 `events` 表（线程内 `seq` 严格递增）再发布**；`evt.seq` 仍是 02b 的连接级
计数器，两者不同。`thread.subscribe` 把本连接的订阅替换为该会话的 topic 集合
（`thread.message.*` / `run.*` / `agent.tool.*` / `approval.*` / `workspace.updated`）。

### 4.14.3 D04b 追加：deferred 四组 + `thread.events` + 两个 settings 消费者（全部为新增行）

> 本节的正文由 D04b 追加；§1–§4、§4.14.1（除下方两行**追加说明**）与 §4.14.2 的原文未改动。
> 命名与包络沿用 §1，字段 `camelCase`，数据模型层仍是 `snake_case`。错误码只用 §1.3 表内的
> （D04b 只新增 `WORKTREE_BUSY` / `WORKTREE_DIRTY` / `WORKTREE_LIMIT`，见 §1.3 表）。

#### 方法

| 组 | 方法 | 参数 | 返回 |
|---|---|---|---|
| threads | `thread.events` | `threadId, afterSeq?, limit?` | `{events, hasMore, nextAfter}` |
| worktrees | `worktree.get` | `repoId, botId` | `worktreeDetail` |
| | `worktree.reset` | `repoId, botId, confirm, task?` | `{repoId, botId, reset, discardedFiles, discardedDiffSha256, wipCommit}` |
| | `worktree.acquire`（**同一方法新增两个参数**） | `repoId, botId, baseRef?, purpose?`(`main`/`fix`), `runId?` | `main` → `worktree`（V02 的行 + V03 的分支，见 §2.8）；`fix` → `{repoId, botId, purpose, path, branch, baseSha, index}` |
| | `worktree.release` | `repoId, botId` | `{removed, path, released}`：行被租约持有时只清租约（`removed:false`，盘上字节不动），否则按 S7 回收 |
| workstreams | `workstream.list` | `repoId` **或** `botId`（恰好一个） | `workstream[]` |
| | `workstream.get` | `workstreamId` | `workstream` |
| | `workstream.allocate` | `repoId, botId, workstreamId?` | `workstream` + `{created, branchExisted}` |
| | `workstream.abandon` | `workstreamId` | `workstream` + `{changed}` |
| submissions | `submission.list` | `repoId, state?, limit?` | `{submissions, counts}` |
| | `submission.get` | `submissionId` | `{submission, rounds, comments, stat, policy, integration}` |
| | `submission.create` | `workstreamId, title, body?` | `submission` + `{round, stat, squashed}` |
| | `submission.diff` | `submissionId, roundNo?, maxBytes?` | `{submissionId, roundNo, baseSha, headSha, stat, patch, truncated, available, reason}` |
| review | `review.start` | `submissionId, reviewerBotId?` | `submission` |
| | `review.comment` | `submissionId, body, authorKind, roundNo?, path?, line?, botId?, severity?` | `comment` + `{roundNo}` |
| | `review.decide` | `submissionId, decision, decidedBy, body?` | `submission` + `{round, decision, decidedBy}` |
| integration | `submission.integrate` | `submissionId, integratedBy, expectedMainSha?` | `integrationOutcome` |

`event`（`thread.events` 的条目）：`seq, type, runId, topic, payload, frame, createdAt`。`payload`
是 `events` 行里那份对象**原样**（`snake_case`，doc 16 §2 的事件字典）；`topic`/`frame` 是
live 订阅者当时看到的那一帧（`run.started` / `agent.tool.started|updated|done` /
`approval.requested` / 三个终态 → `run.updated`），其余事件类型两者都是 `null`。`text.delta` /
`text.done` **有** topic 但**不**投影：它们的 live 载荷带执行器现场铸的 `messageId`，事件里没有
（猜一个比缺一条更糟）；消息本身从 `thread.messages` / `thread.read` 读。

`worktreeDetail`：`repoId, botId, worktreeId, path, branch, baseSha, state, leaseRunId, createdAt,
updatedAt, dirty, checkouts[{path, branch, headSha, tracked, name}]`。没有行时 `state:"absent"`、
`worktreeId:null`（**不是**错误）；`state` 是 doc 18 的闭集 `absent|ready|dirty|leased|released`。
注意它与 §2.8 的 `worktree`（S7 的七字段 git 派生载荷）**不是**同一形状，两个问题两个形状
（"本内核在这个仓库有哪些检出" vs "这个 Bot 的工作区处于 M4 生命周期哪一格"）。

`workstream`：`workstreamId, repoId, botId, branch, baseSha, state, createdAt, updatedAt,
freshness{defaultBranch, headSha, mainMoved, mainAdvanced, checked}`。`checked:false` 时两个布尔量
**没有意义**（git 答不上来），客户端不得据此显示「main 已动」。

`submission`：`submissionId, repoId, workstreamId, botId, title, body, state, headSha, baseSha,
createdAt, updatedAt`（`state ∈ open|in_review|changes_requested|accepted|merged|rejected|abandoned`）。
`round`：`roundId, roundNo, state, reviewerBotId, startedAt, finishedAt, decision, headSha, baseSha`。
`comment`：`commentId, roundId, path, line, body, authorKind, botId, severity, createdAt`。
`stat`：`{filesChanged, insertions, deletions}`（快照，不是实时读）。`counts` 是**未过滤**的
per-state 计数（U06 的四个数不能与行对不上）。`policy`：
`{configured, effective, autoAllowed, reviewerBotId, gates[{name, ok, detail}], blockers[{code,
detail}]}`（V04 的 `AutoAcceptance`）。`integration`：V05 台账行或 `null`。

`integrationOutcome`：`integrated, submissionId, repoId, workstreamId, integrationSha, mainBefore,
mainAfter, blockers[{code, detail}], matchedPaths, nextStep, refusalCode, reconciled,
worktreeReleased, worktreeDirty, gates[{name, ok, detail}]`。**拒绝也是 `ok` 应答**：
`integrated:false` + `refusalCode:"INTEGRATION_BLOCKED"`，`blockers` 里的 `MAIN_MOVED` /
`NOT_FAST_FORWARD` / `PROTECTED_PATH_TOUCHED` / `REVIEWER_IS_WORKER` 等是**策略数据不是错误码**
（V05 D4/Q1），`nextStep` 是下一步动作。理由：§1.2 的错误包络没有 data 槽，把它当错误帧发就丢了
这三个字段（D04b D9）。

#### 对既有行的追加说明（不改原行语义）

- `settings`：载荷从三个键变成**四个**，新增 `theme`（`system|light|dark|null`；`null` = 没选过，
  与「选了跟随系统」不同）。`defaultApprovalMode` 有了消费者：`bot.create` 不带 `approvalMode`
  时继承它（`bots.approval_mode` 是 `NOT NULL` + 闭集 CHECK，不存在"Bot 没有值"这种状态，所以
  继承点是创建时而不是 `runs._spec_for` 的兜底）。
- `agent.tool.updated`：载荷新增 `output`（进度文本）与 `outputTruncated`，与 `agent.tool.done`
  用**同一个** `domain.protocol.frame_output`（同一 64 KiB 上限、同一 `TRUNCATION_MARKER`）。
  C11 追加的理由是重放一致性：`thread.events` 的投影本来就会重新算 `outputTruncated`，直播帧
  不带头时同一张卡重载前后不等——字段缺失只在"第一次真的有生产者"时才看得见（C11 / D06 F3）。
- `agent.tool.done`：载荷新增 `output`（工具的真实文本输出 = `ToolResult.content`）与
  `outputTruncated`。`output` 按 **64 KiB** 截断（`TOOL_OUTPUT_FRAME_MAX_BYTES`）并追加
  `TRUNCATION_MARKER`；`outputTruncated` 同时覆盖"loop 的 1 MiB 上限截过"与"帧上限截过"两件事
  （`domain.protocol.frame_output`）。`result`/`state`/`callId` 不变。
- **`worktree.acquire` 的 `branch` 与 `reused`**（V07）：`branch` 从 S7 的占位名
  `bot/<bot>/workspace` 变成 **V03 分配的工作流分支** `bot/<botSlug>/<workstream-ulid>`，`reused`
  的含义收窄成「这次没有创建检出（目录本来就在）」。七字段集合不变。`runId` 是**加法参数**：给
  一个真实的 `runs.runId` 就把 `worktrees` 行租给这个 run（doc 19 §1 的 lease），第二个
  `acquire` / 任何 `reset` 都会拿到 `WORKTREE_BUSY`。
- **`worktree.release` 的 `released`**（V07）：新增字段（§5 允许）。行被租约持有时 release 只清
  租约、保留目录（doc 19 §1 的 release 语义；拒绝会造成「唯一的解锁动作被锁住」的死结）；
  没有租约时行为与 S7 一致（返回 `removed`），行随后被刷成真实状态。
- **没有新 topic**：V02–V05 的 doc 19 §7 事件名（`submission.created` / `workspace.reset` / …）
  **没有**进 §4.14.2 的表，也没有进 `frames.KNOWN_TOPICS`——订阅白名单里没有的名字发布了也没人
  收得到。动作结果走应答载荷（D04b D12）。

#### 错误码

| 情形 | 码 |
|---|---|
| `thread.events`：`threadId` 缺失/形状错、`afterSeq` 负数/布尔/字符串、`limit` 越界 | `INVALID_PARAMS` |
| `worktree.get`：`repoId` 缺失 → `INVALID_PARAMS`；查不到 → `REPO_NOT_BOUND`；`botId` 缺失/不存在/已删除 → `INVALID_PARAMS` | 同左 |
| `worktree.reset`：行被租约持有 | `WORKTREE_BUSY`（**D04b 新增**） |
| `worktree.reset`：检出脏且 `confirm` 不是 `true` | `WORKTREE_DIRTY`（**D04b 新增**） |
| `worktree.reset`：检出干净且 `confirm` 不是 `true`；`confirm` 不是布尔 | `INVALID_PARAMS` |
| `worktree.acquire`：行被别的 run 的租约持有 | `WORKTREE_BUSY`（**V07 起 `acquire` 也是它的生产者**） |
| `worktree.acquire {runId}`：`runId` 不是字符串 / 没有这条 run | `INVALID_PARAMS` |
| `worktree.acquire {purpose:"fix"}`：已有 fix 检出 | `WORKTREE_LIMIT`（**D04b 新增**） |
| `worktree.acquire {purpose:"fix"}`：Bot 在该仓库没有 active 工作流；`purpose` 不在闭集 | `INVALID_PARAMS` |
| `worktree.acquire`：检出脏且要把它交给新的工作流（V07 的 workstream hand-off） | `WORKTREE_CONFLICT`（盘上字节不动） |
| `workstream.*`：V03 的 `INVALID_PARAMS` / `REPO_NOT_BOUND` / `BAD_BASE_REF` / `WORKTREE_CONFLICT` / `BUSY` 原样转发；`list` 两个 scope 都给或都不给 | 同左 / `INVALID_PARAMS` |
| `submission.*` / `review.*`：V04 的 `INVALID_PARAMS` / `WORKTREE_CONFLICT` / `BUSY` 原样转发；`state`/`decision` 不在闭集、`decidedBy` 为空 | 同左 / `INVALID_PARAMS` |
| `submission.integrate`：gate 拒绝（含 `MAIN_MOVED` / 不能 ff / 受保护路径 / 作者即评审 / 已合并） | **不是错误帧**：`ok` + `integrated:false` + `refusalCode:"INTEGRATION_BLOCKED"` |
| `submission.integrate`：未知提交 / 不可用仓库 / git 缺失 / 回滚无法证明 | `INVALID_PARAMS` / `REPO_NOT_BOUND` / `ADAPTER_UNAVAILABLE` / `INTERNAL` |

#### caps（D04b 追加）

`thread.events` 的 `limit` 同 §4.14.1（≤ 100，越界报错不夹紧）；单条 tool 输出的**帧**载荷
≤ 64 KiB（截断带标记）；`submission.diff` 的 `patch` 默认 ≤ 8 MiB（`gitops.DIFF_MAX_BYTES`），
`maxBytes` 越界或非正整数是 `INVALID_PARAMS`（不夹紧）。

### 4.14.4 D07 追加：仓库视图缺的五个读帧（全部为新增行）

> 本节的正文由 D07 追加；§1–§4、§4.14.1/§4.14.2/§4.14.3 的原文未改动（§2.4 与 §2.6 的两行状态
> 随本刀更新，见下）。命名与包络沿用 §1，字段 `camelCase`。**没有新错误码**：只用 §1.3 表内
> 的 `INVALID_PARAMS` / `REPO_NOT_BOUND` / `BAD_REF` / `NOT_SUPPORTED` / `REMOTE_AUTH` /
> `ADAPTER_UNAVAILABLE` / `INTERNAL`。规格与逐行禁/允表见
> [D07-read-frames](issues/D07-read-frames.md)。

#### 方法

| 组 | 方法 | 参数 | 返回 |
|---|---|---|---|
| repos | `repo.file` | `repoId, ref?, path` | `fileView` |
| | `repo.stats` | `repoId, ref?` | `stats`（**本地绑定**；GitHub 绑定 → `NOT_SUPPORTED`） |
| remote | `remote.issue.list` | `repoId, state?`(`open`/`closed`), `cursor?` | `{issues, nextCursor}` |
| tasks | `task.list` | `repoId` **或** `botId`（恰好一个）, `state?`, `cursor?`, `limit?` | `{tasks, nextCursor}` |
| audit | `audit.list`（**同一方法新增三个参数**） | `repoId?`, `botId?`, `afterSeq?`, `limit?` | `audit[]`（每行多一个 `seq`） |

`fileView`：`path, ref, size, text, bytes, truncated, binary, encoding`。`path` 是仓库相对路径，
`ref` 是实际读取的 ref（缺省时是绑定的默认 ref），`size` 是 blob 在**该 ref** 上的字节数
（适配器答不出时为 `null`），`bytes` 是 `text` 的 UTF-8 字节数，`truncated` 表示在
`FILE_MAX_BYTES`（1 MiB）处截断，`binary` 表示内容不是 UTF-8 文本（此时 `text` 为空串），
`encoding` 是 `utf-8` 或 `binary`。**二进制不是错误帧**：这一行是真实存在的文件，页面要能显示
「二进制，N 字节」。

`stats`：`ref, commits, contributors, firstCommitAt, lastCommitAt,
window{commits, truncated}, activity[{week, commits}], files[{path, changes, insertions, deletions}],
filesTruncated, lastTouched{<path>:{sha, author, at}}, lastTouchedTruncated,
languages[{name, files, bytes}], languagesTruncated`。

- `commits` 是**精确值**（`git rev-list --count`）；其余全部来自一次**有界遍历**
  （`STATS_WINDOW_COMMITS` = 200 个 commit），`window` 说明这次遍历覆盖了多少、历史是否更长。
  `contributors` 因此是「窗口内的身份数」——页面必须照这个措辞标注，不许当成全量。
- `activity` 是 ≤ 52 个自然周桶（周一是桶键，`YYYY-MM-DD`），由每个 commit 的 `%aI` 决定；
  `files` 是 ≤ 100 行（按 `changes` 降序、path 升序），`changes` 是窗口内改动该文件的 commit 数，
  `insertions`/`deletions` 是 `--numstat` 求和（二进制触达按 0 计，git 报 `-`）。
- `lastTouched` 是窗口内每个路径**最后一次**被改的 commit（`sha` 8 位、`author`、`at`），
  最多 500 个路径、新→旧保留；窗口外的路径**不在表里**（缺失即未知，不拿旧 commit 冒充）。
- `languages` 由该 ref 的受跟踪文件按扩展名归并（`git ls-tree -r -l`），≤ 12 项、按字节降序；
  未知扩展名归 `Other`。
- **GitHub 绑定回 `NOT_SUPPORTED`**：本地检出的 git 不是远端的历史，用同一句「commits」回答
  另一个问题会撒谎。远端统计需要 G01 没有的贡献者/语言操作。

`issue`：`number, title, body, state, labels, author`。`body` 按 `ISSUE_BODY_MAX_BYTES`（64 KiB）
截断并带 `TRUNCATION_MARKER`；`labels` 取前 `ISSUES_LABELS_MAX`（50）项；`author` 是登录名
（与 `pr.author` 同口径）。**本地绑定回空页**（`{issues: [], nextCursor: null}`）：G06 D11 的语义
是「本地检出真的没有 issue 追踪」，这是结果不是能力拒绝；能力区分看 `repo.get.remoteKind`。

`task`（`task.list` 的行，与 §2.4 的 `task` 同形）：`taskId, repoId, botId, state, prompt,
baseRef, createdAt, startedAt, endedAt, durationMs, errorCode, candidateId`。`repoId` 是这个 Bot 的
origin 仓库（`tasks` 表没有 `repo_id` 列，doc 18 §2.3），没有 origin 时为 `null`；`durationMs` 是
`endedAt - startedAt` 的毫秒数，两端都还没落时是 `null`。

`audit`（`audit.list` 的行）：存储对象**原样** + `seq`。`seq` 是该行在 `<状态根>/audit.jsonl` 里的
**1 基行号**——文件是 `O_APPEND` 追加的，所以它单调且稳定，这让 `afterSeq` 成为键集游标而不是
会随新行下移的 offset。`repoId` 按该仓库的 Bot 过滤（含墓碑：已删 Bot 的审计是历史）；
`botId` 按行自己的 `botId` 过滤；两者同时给时同时生效。行按文件顺序（旧→新）返回，短页即末页。

#### caps（D07 追加）

`repo.file` 的 `text` ≤ **1 MiB**（`FILE_MAX_BYTES`，超出截断并置 `truncated`），`path` ≤ 1024
字符且必须是仓库相对路径；`repo.stats` 的遍历 `window.commits` ≤ 200、`activity` ≤ 52 周、
`files` ≤ 100、`lastTouched` ≤ 500 路径、`languages` ≤ 12；`remote.issue.list` 每条 `body` ≤ 64 KiB、
`labels` ≤ 50、`cursor` ≤ 4096 字符；`task.list` / `audit.list` 的 `limit` ∈ 1..100（缺省 50，
**越界报错不夹紧**，与 §4.14.1 同一条纪律）。

#### 错误码

| 情形 | 码 |
|---|---|
| `repo.file`：`path` 缺失/不是字符串/绝对路径/含 `..`、`.`、反斜杠、控制字符/超长 | `INVALID_PARAMS` |
| `repo.file`：路径在该 ref 上不存在，或该路径是目录 | `INVALID_PARAMS` |
| `repo.file`：`ref` 不存在（含空仓库没有任何 ref） | `BAD_REF` |
| `repo.stats` / `repo.file`：`repoId` 未绑定 | `REPO_NOT_BOUND` |
| `repo.stats`：`ref` 不存在 | `BAD_REF` |
| `repo.stats`：GitHub 绑定 | `NOT_SUPPORTED` |
| `repo.file` / `repo.stats`：git 不可用 / 超时 / 输出非 UTF-8 | `ADAPTER_UNAVAILABLE` / `INTERNAL` / `NOT_SUPPORTED` |
| `remote.issue.list`：`state` 不在闭集、`cursor` 越界或不属于该查询 | `INVALID_PARAMS` |
| `remote.issue.list`：`repoId` 未绑定 / 账号未连接或凭据失效 | `REPO_NOT_BOUND` / `REMOTE_AUTH` |
| `task.list`：`repoId` 与 `botId` 同时给或都不给、`state` 不在闭集、`cursor` 不合法 | `INVALID_PARAMS` |
| `task.list`：`repoId` 未绑定 / `botId` 不存在 | `REPO_NOT_BOUND` / `INVALID_PARAMS` |
| `audit.list`：`botId` 不是字符串、`afterSeq` 负数/布尔/字符串、`limit` 越界 | `INVALID_PARAMS` |
| `audit.list`：`repoId` 未绑定 | `REPO_NOT_BOUND` |
| `audit.list`：审计文件存在但读不出来 | `INTERNAL` |

### 4.14.5 U04-S44 追加：`repo.forks`（G08 的第一个可选读，新增行）

> 本节的正文由 U04-S44 追加；§1–§4、§4.14.1–§4.14.4 的原文未改动。命名与包络沿用 §1，
> 字段 `camelCase`。**没有新错误码、没有新事件、没有 schema 变更**：G08 已把 `list_forks`
> 与 `Capability.FORKS_READ`（`forks_read`）加进适配器面，这一节只把它接成页面能读的帧。
> 规格与决议见 [U04s44-forks](issues/U04s44-forks.md)。

#### 方法

| 组 | 方法 | 参数 | 返回 |
|---|---|---|---|
| repos | `repo.forks` | `repoId, cursor?` | `{forks, nextCursor, capability}` |

`fork`：`id, owner, name, url, createdAt` —— G08 `ForkSummary` 的五个字段（**恰好**五个；`node_id`
/ `forks_count` / `parent` / `permissions` 是平台载荷，不进协议）。`id` 是 **fork 仓库**的平台 id
（不透明，绝不解析）；`owner` 是 fork 所有者的登录名；`name` 是 fork 的仓库名；`url` 是适配器
给的规范网页地址（**原样转发**，渲染层负责只把可打开的地址写进 `href`）；`createdAt` 是
ISO-8601 UTC。

`capability`：**授权这次读的能力位**（今天的唯一值是 `"forks_read"`），或 `null`。`null` 表示
这个绑定**没有声明**该能力，于是这次读**没有发生**：适配器没被调用（本地绑定不起 git 子进程，
GitHub 绑定不发 HTTP），`forks: []` 因此不是「该仓库没有 fork」的断言。页面靠这一个可空字符串
区分「不支持」与「支持但为空」——**不是**「空列表 + 一个布尔」，两个信号会互相矛盾
（见本节开头的规格链接 §1 D1）。

`nextCursor`：不透明 base64url，`null` = 末页；与 `repo.commits` 同形（G01 D8）。游标**属于该
查询**，外来游标是 `INVALID_PARAMS`。

#### caps（U04-S44 追加）

`cursor` ≤ 4096 字符；每页条数由适配器决定（GitHub 用其 `per_page`，fake 用 fixture 的页大小
2），帧**不夹紧、不补页**。不设「最多 N 个 fork」的总量上限：fork 列表是分页的，第一页就是
第一页。

#### 错误码

| 情形 | 码 |
|---|---|
| `repo.forks`：`repoId` 缺失/不是字符串，或 `cursor` 越界 | `INVALID_PARAMS` |
| `repo.forks`：`cursor` 不属于该查询（`conflict`） | `INVALID_PARAMS` |
| `repo.forks`：`repoId` 未绑定，或本地路径已不可用 | `REPO_NOT_BOUND` |
| `repo.forks`：声明了 `forks_read` 但适配器拒绝 / 远端 403 | `PERMISSION_DENIED` |
| `repo.forks`：远端 404 / 凭据失效 / 限流 / 网络 / 载荷坏 | `REPO_NOT_BOUND` / `REMOTE_AUTH` / `BUSY` / `ADAPTER_UNAVAILABLE` / `INTERNAL`（G01 既有投影） |

### 4.14.6 U31 追加：远端 PR 评审（全部为新增行）

> 本节的正文由 U31 追加；§1–§4、§4.14.1–§4.14.4 与 §4.14.5 的原文未改动。命名与包络沿用 §1，
> 字段 `camelCase`。**没有新错误码**：只用 §1.3 表内的 `INVALID_PARAMS` / `REPO_NOT_BOUND` /
> `PERMISSION_DENIED` / `REMOTE_AUTH` / `ALREADY_EXISTS` / `BUSY` / `ADAPTER_UNAVAILABLE` /
> `INTERNAL`。规格与逐条决议见 [`U31-submit-review.md`](issues/U31-submit-review.md)。

#### 方法

| 组 | 方法 | 参数 | 返回 |
|---|---|---|---|
| repos | `repo.review.submit` | `repoId`, `number`, `event`(`approve`/`request_changes`/`comment`), `body?` | `review` |

`review`：`repoId, number, reviewId, state, author, body, submittedAt`（**恰好七个字段**）。
`state` 是 PRP 的归一化值（`approved` / `changes_requested` / `commented` / `pending` /
`dismissed`），不是平台的 `APPROVED` 字面量；`author` 是登录名（与 `pr.author` 同口径）；
`body` 是适配器返回的**归一化正文**（对 fake 就是逐字回显）。**没有 `url` 字段**：PRP 的 `Review`
没有 url（17 §2），页面只报 `state` + `reviewId`；将来给 `Review` 加 url 时这里是**新增**字段。

正文是**用户文本**：`body` 逐字上送（不 trim、不转义、不加 marker）；Bot 的隐形 marker 由**调用方**
决定（G08 D6），而这是一个**人的**远端评审，调用方不加任何 marker（不是 Bot 的动作，U31 D4）。
`request_changes` / `comment` 必须带非空 `body`（不可执行的评审在帧边界就被拒）；`approve` 的
`body` 可省（缺省按空串上送）。**本地绑定没有 `review` 能力** → `PERMISSION_DENIED`，任何请求都
不会发出（G08 D7）。

#### caps（U31 追加）

`body` ≤ 200 000 字符（`MESSAGE_MAX_CHARS`，与 `remote.comment.post` 同一上限；超出报错不截断）。
`number` 是正整数；`event` 是闭集。

#### 错误码

| 情形 | 码 |
|---|---|
| `repo.review.submit`：`repoId` 未绑定 | `REPO_NOT_BOUND` |
| `repo.review.submit`：`number` 不是正整数、`event` 不在闭集、`body` 空/超长/不是文本 | `INVALID_PARAMS` |
| `repo.review.submit`：`request_changes` / `comment` 没有正文 | `INVALID_PARAMS` |
| `repo.review.submit`：适配器不声明 `review`（本地绑定，或未实现该写的适配器） | `PERMISSION_DENIED`（**在任何请求之前**） |
| `repo.review.submit`：凭据被拒（401） | `REMOTE_AUTH`（下一步是「重新授权」） |
| `repo.review.submit`：PR 不存在（404） | `REPO_NOT_BOUND` |
| `repo.review.submit`：重复/非法评审（409/422） | `ALREADY_EXISTS` |
| `repo.review.submit`：限流（429） | `BUSY`（适配器已按既有预算重试） |
| `repo.review.submit`：没有应答 | `ADAPTER_UNAVAILABLE`（评审**可能已经落库**：刷新评审列表，不自动重试） |
| `repo.review.submit`：平台载荷不合法 | `INTERNAL` |



### 4.15 D08 追加：模型提供商 / 模型（schema v11，issue #124）

> 本节的正文由 D08 追加；§1–§4、§4.14 的原文未改动（§1.3 只**新增**一行 `PROVIDER_AUTH`）。
> 命名与包络沿用 §1，字段 `camelCase`，数据模型层仍是 `snake_case`。规格与决议见
> [`D08-provider-models.md`](issues/D08-provider-models.md)。

设置 → 模型 面板的持久化半边：提供商（base URL + 协议 + vault 里的密钥引用）与模型
（上下文窗口 / 最大输出 / 输入类型 / 推理档位映射）。**密钥永不出现在任何帧里**：读载荷只有
三个派生状态，永远没有值、掩码或 vault 引用名。

#### 方法

| 组 | 方法 | 参数 | 返回 |
|---|---|---|---|
| providers | `provider.list` | — | `{providers: provider[], protocols: string[], environment: providerEnvironment}` |
| | `provider.create` | `providerId, displayName, protocol, baseUrl, apiKey` | `provider` |
| | `provider.update` | `providerId` + 可选 `displayName` / `protocol` / `baseUrl` / `apiKey` / `clearApiKey` | `provider` |
| | `provider.delete` | `providerId` | `{removed, providerId, modelsRemoved, vaultCleared, defaultCleared}` |
| | `provider.model.create` | `providerId, modelId, displayName?, contextWindow?, maxOutputTokens?, inputTypes?, reasoning?` | `providerModel` |
| | `provider.model.update` | `providerId, modelId` + 同上的可选字段（`reasoning:null` 关闭开关） | `providerModel` |
| | `provider.model.delete` | `providerId, modelId` | `{removed, providerId, modelId}` |
| | `provider.models.probe` | `providerId?` 和/或 `baseUrl?` + `apiKey?` | `{models: probeModel[], count, baseUrl}` |

`provider`：`providerId, displayName, protocol, baseUrl, configured, keyState, keyDetail,
isCustom, isDefault, defaultModel, modelCount, models, createdAt, updatedAt`。

- `protocols` 是**运行时真能说的协议集合**（`runner.SUPPORTED_PROVIDERS` → `domain.providers.
  PROVIDER_PROTOCOLS`，当前只有 `["openai_chat"]`）。页面下拉只能列它，不许在页面里硬编码第二份。
- `configured` = "vault 能解出 `api_key_ref`"，不是"行里有个字符串"。`keyState ∈
  {ok, missing, unreadable}`：`missing` = 没有该条目；`unreadable` = 条目在但解不开（主密钥不对 /
  信封损坏）。后两者都是 `configured:false`，但 `keyState` 可区分，`keyDetail` 给出错误类名。
- `isCustom` 当前恒为 `true`（所有 provider 都是用户建的）；`isDefault` = `settings.defaultProvider`
  等于本行；`defaultModel` 只在本行是默认 provider 时有值。
- `models` 内联在 provider 里（列表很小，见 §4.15 caps）。

`providerModel`：`modelId, displayName, contextWindow, maxOutputTokens, inputTypes, reasoning,
createdAt`。`inputTypes` 是非空的 `["text","image"]` 子集且必须含 `text`；`reasoning` 是 `null`
（推理等级开关关闭）或**有序**的 `[{level, apiValue}]`（默认 `off/low/medium/high`，可增删，
level 唯一）。`contextWindow` / `maxOutputTokens` 是正整数或 `null`。

`providerEnvironment`（**U24 追加**，只读）：`configured, provider, model, host, keyPresent,
keySource, names, fallbacks`。它把 §4.15 「运行期解析顺序」的**第三级**报出来——`configured` 就是
`runner.ProviderConfig.available` 同一个判据，所以面板不会把一跑用不了的端点说成可用；`host`
只有 `host[:port]`（`POSTEL_BASE_URL` 可能带 `user:password@`，C05 的同一条 URL 规则）；
`keyPresent` 是布尔值，`keySource` 是**提供密钥的变量名**（`POSTEL_API_KEY` /
`DEEPSEEK_API_KEY` / `OPENAI_API_KEY`），`names` 是完整的解析顺序。**密钥本身永不出现**——
这个字段没有任何形式的值、掩码或前缀。它是投影，不是一行 provider：`providers` 里永远不会因为它
多出一行，`provider.delete` 也删不掉它（[U24](issues/U24-denial-visibility.md) §2 D4/D5）。

`probeModel`：`modelId, displayName, ownedBy`。`provider.models.probe` 真的发
`GET {baseUrl}/models`（10 秒预算、标准库 `urllib`、`Authorization: Bearer <key>`）：
**端点返回空列表是成功**（`models:[], count:0`），所有失败都是错误帧，绝不用空列表假装成功。

#### 默认 provider/model 的选择

不新增方法：复用已发布的 `settings.set {defaultProvider, defaultModel}`（U07 的模型面板已经
在用它），D08 给这两个键加了**中间层消费者**（见下）。`provider.delete` 删掉的若是默认 provider，
服务端清空 `defaultProvider`/`defaultModel` 并回 `defaultCleared:true`。

#### 运行期解析顺序（D08 D5，会话 run 与 Bot 任务同一套）

1. **Bot 列**（`bots.provider` / `bots.model`，D04a D4；`acp-legacy` 与 `NULL` 不是提示）；
2. **用户选的默认**（`settings.defaultProvider` / `settings.defaultModel`）；
3. **环境变量**（`POSTEL_PROVIDER` / `POSTEL_MODEL` / `POSTEL_BASE_URL` / `POSTEL_API_KEY` 与
   DeepSeek/OpenAI 两个 key 回退）。

命中的提示若是已登记 provider，则协议/base URL 来自行、密钥来自 vault；若是运行时支持的协议名
（历史 `openai_chat` 写法），则 base URL/key 来自环境。一个解析不了的提示**回落到下一层**；
三层都不行时 run 在**任何网络调用之前**以 `ADAPTER_UNAVAILABLE` 失败，消息区分"什么都没配"、
"登记了但密钥读不出来"、"登记了但没选模型"。

`settings` 载荷因此是**五个键**：新增 `defaultReasoning`（`off|low|medium|high` 或 `null`）。
它按命中模型的 `reasoning` 映射成 `reasoning_effort`，写进出站 Chat Completions 请求体；
没选档位 / 模型没有映射 / 映射里没有该档位 → 请求里**没有**这个字段（不猜相邻档位）。

#### 错误码

| 情形 | 码 |
|---|---|
| `provider.create`：`providerId` 形状不对 / `baseUrl` 不是 http(s) 或带 userinfo / 密钥为空 / `displayName` 为空 | `INVALID_PARAMS` |
| `provider.create`：`providerId` 已存在 | `ALREADY_EXISTS` |
| `provider.create` / `provider.update`：协议不在 `protocols` 里 | `NOT_SUPPORTED` |
| `provider.update` / `provider.delete`：未知 `providerId`；`clearApiKey` 与 `apiKey` 同时给 | `INVALID_PARAMS` |
| `provider.create`：vault 写入失败（行会回滚） | `INTERNAL` |
| `provider.model.create`：未知 provider / 数字或 `inputTypes`/`reasoning` 形状不对 | `INVALID_PARAMS` |
| `provider.model.create`：`(providerId, modelId)` 已存在 | `ALREADY_EXISTS` |
| `provider.model.update` / `provider.model.delete`：未知模型 | `INVALID_PARAMS` |
| `provider.models.probe`：既没有 `providerId` 也没有 `baseUrl`+`apiKey`；未知 provider | `INVALID_PARAMS` |
| `provider.models.probe`：端点 401/403，或 vault 里的密钥解不开 | `PROVIDER_AUTH`（**D08 新增**） |
| `provider.models.probe`：DNS/TLS/连接失败、非 JSON、4xx（非 401/403）、5xx | `ADAPTER_UNAVAILABLE`（消息带真实状态/原因，不回显响应体） |
| `provider.models.probe`：超过 10 秒 | `ADAPTER_TIMEOUT` |
| `provider.models.probe`：协议不在 `protocols` 里 | `NOT_SUPPORTED` |

#### caps（D08 追加）

`displayName` ≤ 120 字符；`baseUrl` ≤ 2048 字符；`modelId` ≤ 200 字符；`reasoning` ≤ 16 个档位，
每个 `apiValue` ≤ 128 字符；`provider.list` 一次返回全部 provider 与其 model（手填列表，量级小；
分页的 `provider.model.list` 可作为加法字段后补）。探针响应 ≤ 2 MiB，超出按
`ADAPTER_UNAVAILABLE` 拒绝（不截断成"零个模型"）。

### 4.16 U21a 追加：轨迹（schema v14，issue #145）

> 本节由 U21a 追加；§1–§4.15 原文未改动。两个**只读**帧：`run_inputs`（一次运行**看到**什么的
> 快照，一 run 一行、只写一次）与 `runs`/`events`。没有新 topic、没有新错误码（只用 §1.3 的
> `INVALID_PARAMS`），也没有任何写路径。规格见 [U21a-trajectory](issues/U21a-trajectory.md)。

#### 方法

| 组 | 方法 | 参数 | 返回 |
|---|---|---|---|
| runtime | `trajectory.list` | `botId`, `limit?`, `cursor?` | `{runs, nextCursor}`（最新在前） |
| | `trajectory.get` | `runId` | `{runId, botId, threadId, state, input, steps}` |
| | `trajectory.export` | `botId`, `from?`, `to?`, `limit?` | `{jsonl, runs, bytes, truncated, omitted}` |

`trajectoryRun`：`runId, threadId, threadKind, state, startedAt, provider, model, promptTokens,
completionTokens, cachedTokens, stepCount`——十二个字段**恒在**（`startedAt` 可为 `null`：排队中
被取消的 run；`provider`/`model` 可为 `null`）。`threadKind ∈ {bot, group, repo}`：群聊/仓库会话
的 run 也是这个 Bot 的轨迹。`stepCount` 是派生值，**等于** `trajectory.get` 返回的 `steps` 长度
（持久化事件数 + `turn.done` 数 + 有快照时的 1 个 `model.request`）。

`trajectoryDetail`：`input` 是 §1.1 的快照对象，或 `null`（v14 之前的历史 run / 没走到运行期的
run：**绝不编造**）。`steps` 是有序数组，每项 `{seq, at, type, payload}`，另有两种带
`synthetic: true`、`seq: null` 的**合成步骤**：

- `model.request`（只在有快照时出现，位于最前）：`payload = {provider, model, toolCount,
  historyCount}`；
- `model.response`（每个 `turn.done` 之后一个）：`payload = {turn, completionChars, finishReason,
  usage}`，`usage` 是 `{promptTokens, completionTokens, cachedTokens}` 或 `null`（没有 usage 行时
  不是 0）。

持久化事件原样回放（`payload` 是 `events.payload_json` 解出来的对象，含 `type`/`run_id`/
`thread_id`），**`thinking.delta` 就是它自己的 `type`**，`payload.delta` 是那段推理——页面不需要
第二个读帧。

**U21b 追加**：带 `approval_id` 的 `ask` 步骤多一个**步骤级**（不是 `payload` 级）的
`approval`：`{approvalId, decision, decidedAt, decidedBy}`。决定不在 `events` 里（`run.approve`
写 `approvals` 行并发布 `approval.resolved`），所以它是**附在事件旁边的一条库行**，而不是一个
合成的步骤；没有人答过时三个字段是 `null`。R05 之前没有 `approval_id` 的老 `ask` 不加这个键。

#### `trajectory.export`（U21b 追加，只读）

把同一条时间线导出成 **JSONL 正文**（不是文件路径：不落盘、不开新写面、不要新权限）。
一行一个 JSON 对象，`kind` 只有四种：`header`（恰好一行，最前：`schema` / `dbSchema` / `botId` /
`botName` / `from` / `to` / `exportedAt` / `runs`）、`run`（每个 run 一行，带该 run 的 `input`
快照）、`step`（**一步一行**，带 `runId` + `seq`/`at`/`type`/`payload`，合成步骤带 `synthetic`）、
`truncated`（只在被截断时出现，写在最后，带 `omitted`）。

`from`/`to` 是**闭区间**、按 `runs.created_at` 比较，缺省无界；`limit` 是**run** 的上限，
缺省 20、1–100（与上面的 `page_size` 同一套 cap）。`bytes` 是 `jsonl` 的 UTF-8 字节数，
**上限 5 242 880**（5 MiB）：按整行累加，触顶就停在那一行之前（绝不写半行），并回
`truncated: true` + `omitted: {runs, steps}`——`omitted.steps` 是能数出来的缺少数，
`omitted.runs` 在"还有下一页但没数"时是 **`null`**（不是 0），不截断时两者都是 0。

#### cursor 与 caps

`cursor` 与 `repo.commits` 同形：**不透明** base64url 字符串，响应带 `nextCursor`（`null` = 末页）；
分片语义是 keyset（`(created_at, run_id)`，绑定 `botId`），所以新的 run 落到头部不会让第二页重复
第一页的行。`limit` 缺省 50、上限 100（越界报错不夹紧）。

#### 错误码

| 情形 | 码 |
|---|---|
| `trajectory.list`：未知 `botId`；`limit` 越界/非整数；cursor 不是本帧产出的（或属于另一个 Bot） | `INVALID_PARAMS` |
| `trajectory.get`：未知 `runId` | `INVALID_PARAMS` |
| `trajectory.export`：未知 `botId`；`from`/`to` 不是有限数值或 `from > to`；`limit` 越界 | `INVALID_PARAMS` |

一个**存在但没有快照**的 run 是 `ok` + `input: null`——那是状态，不是未知 id。

### 4.14.7 U25 追加：连接应用（本机配对，一行新增方法）

> 本节由 U25 追加；§1–§4 与 §4.14.1–§4.14.6 的原文未改动。规格：[`U25-connect-app.md`](issues/U25-connect-app.md)。

| 组 | 方法 | 参数 | 返回 |
|---|---|---|---|
| app | `app.pair` | —（**不接受任何参数**） | `{wsPath, pairingCode, ttlSeconds}` |

**它回答什么**：另一个**本机**客户端（桌面外壳、编辑器插件）要接上这个内核，需要网关路径与一张
一次性握手票。两者都只有内核知道（票在 `TicketRegistry` 里，页面拼不出来）。

**它不回答什么**：没有对端身份（签了也没有可核的对端）、没有 URL（页面用 `location.origin` 拼）、
没有长期令牌、没有 OAuth。票**一次性**、`ttlSeconds`（60 秒）后过期，`consume` 一次即作废；票
不写日志、不进事件、不进 `server.json`。远程客户端接入（OAuth）是 **U32**，因为不存在非本机客户端。

| 情形 | 码 |
|---|---|
| 内核没有握手票登记表（构造错误，非用户输入） | `INTERNAL` |

### 4.14.8 U30 追加：检查更新（一行新增方法，一次显式的 PyPI 读取）

> 本节由 U30 追加；§1–§4 与 §4.14.1–§4.14.7 的原文未改动。规格：[`U30-check-update.md`](issues/U30-check-update.md)。

| 组 | 方法 | 参数 | 返回 |
|---|---|---|---|
| app | `app.update.check` | —（**不接受任何参数**；多余键忽略） | `{state, currentVersion, latestVersion, upgradeCommand, reason}` |

**它回答什么**：用户在设置 → 更新点一次「检查更新」时，内核向 PyPI 的 JSON 投影
（`https://pypi.org/pypi/postel-studio/json`，取 `info.name == "postel-studio"` 的
`info.version`）发**一次** HTTPS GET，再把发布版本与运行版本（`postel_studio.__version__`）
按 SemVer 2.0.0 比较（含 prerelease 优先级；build metadata 忽略）。

| `state` | 何时 | 其余字段 |
|---|---|---|
| `update-available` | `latest > current` | `latestVersion` 是规范化后的 SemVer；`upgradeCommand` = `uv tool install --upgrade postel-studio`；`reason` = null |
| `up-to-date` | `latest <= current`；或没有可比较的新版本 | `latestVersion` 是确认到的发布版本；`upgradeCommand` = null；`reason` = null |
| `unknown` | 查不到（**不是**「已是最新」） | `latestVersion` = null；`upgradeCommand` = null；`reason` 是下表闭集之一 |

| `reason` | 情形 |
|---|---|
| `offline` | DNS 失败 / 连接被拒 / 其它传输层失败 |
| `timeout` | 超时内没有应答（`UPDATE_TIMEOUT_SECONDS` = 8 s） |
| `blocked` | HTTP 403 / 407 / 429 / 451；连接 reset / aborted；TLS 错误；HTTP 协议错误 |
| `http-error` | 其它非 2xx 状态 |
| `malformed` | 不是 JSON、不是对象、`info` 的 `name` 字段不是 `postel-studio`、版本缺失/不是字符串/不是 SemVer、响应超过 2 MiB |

**它不做什么**：没有参数、没有事件 topic、没有定时器/轮询/打开页面就查；一次调用只发一次
请求，不重试；不下载、不安装、不落盘（没有 settings 写）；不把 URL 或 query 写进日志（只写
`scheme://host:port/path`）。**查不到是 `ok: true` + `state: "unknown"`**，不是错误码；意外的
内部失败照常是 `INTERNAL`。

**测试 / 镜像接缝**：内核进程环境变量 `POSTEL_UPDATE_URL` 可覆盖来源 URL（缺省是上面的 PyPI
地址）；它只从进程环境读，**从不从帧参数或页面读**。日志只记录脱敏后的目标
（scheme / host / path），不含 query、fragment 或 userinfo。

---

### 4.14.9 U28 追加：自定义审批规则（`settings` 的一个键 + 一个只读字段，无新方法）

规格：[`U28-custom-approval-rules.md`](issues/U28-custom-approval-rules.md)。不新增方法 / 事件 /
错误码：复用 `settings.get` / `settings.set` 与已登记的 `INVALID_PARAMS`。

- **请求**：`settings.set {approvalRules: [...]}`（键进 `SETTINGS_KEYS`）。数组最多 **50** 条，
  **整组替换**（`[]` 清空；`null` 不接受；没有按 id 的单条接口）。一条规则：
  `{effect, tool?, category?, pathGlob?, commandPattern?}`：
  - `effect` 必填：`allow | deny | ask`（映射到 R05 的 `always_allow | require_approval | deny`）；
  - 四个匹配器**至少一个**，给出的非 `null` 字段 **AND**（R05 D4 的语义）：`tool` 精确工具名
    （`[A-Za-z][A-Za-z0-9_.-]*`，≤ 80 字符）、`category` ∈ `fs | exec | git`、`pathGlob` 在**解析后的
    相对路径**上做 `fnmatchcase`、`commandPattern` 在字面 argv 签名上做 `re.search`（**写时**编译，
    坏正则 → `INVALID_PARAMS`）；`pathGlob` / `commandPattern` ≤ 240 字符、无控制字符；
  - **未知字段拒绝**（拼错的键不许悄悄无效）。
- **响应**：`settings` 载荷新增 **`approvalRules`**（数组；默认 `[]`；每条五字段齐全，缺省为
  `null`）。当盘上的 `approvalRules` 无效时，载荷另外带**只读派生**字段
  **`approvalRulesError`**（字符串；有效时不出现）。它不落盘（`Settings.to_storage()` 去掉它），
  也不是 `settings.set` 的合法键。
- **写拒绝**：schema 违规 → `INVALID_PARAMS`，整组不生效、`settings.json` 不写。盘上已有无效规则
  时，不带 `approvalRules` 的 `settings.set` 同样 `INVALID_PARAMS`（不能被无关的写悄悄抹掉）；
  一个合法数组（含 `[]`）替换它并清错。读路径是 all-or-nothing：一条坏规则使整组无效，不会只应用
  前几条。
- **消费（下一个 run 生效）**：`runner.policy_for(permission, approval_mode, custom_rules)` 把
  自定义规则按固定顺序拼进 `ApprovalPolicy.rules`（仍是 R05 A2 的 first match wins，没有新的求值
  分支）：**L0 梯子拒绝 → 自定义 `deny` → 自定义 `ask` → 带 `commandPattern` 的自定义 `allow` →
  内置放行（L2 `git push origin`、`auto` 的 `fs`/`exec.run`）→ 不带 `commandPattern` 的自定义
  `allow` → 网络地板 / 模式默认**。门自己的硬底线（未知工具、危险命令、越界/不可解析路径）在
  任何规则之前。因此自定义 `allow` 不能覆盖内置拒绝；自定义 `deny` / `ask` 能收紧内置放行；
  不带 `commandPattern` 的「允许」不打开网络出口，带显式 `commandPattern` 的才打开（R05 A6）；
  未知 permission 仍回 `never` 且不应用自定义规则。
  `api/app.py` 用一个闭包在**每次 run 构造时**调 `SettingsStore.read()`（`NativeRunFactory.build`
  与 `NativeSession._drive` 两条路都注入），所以规则在**下一次 run** 生效——不需要重启进程。
  盘上规则无效时，run 在发出任何事件之前失败：`errorCode: "INVALID_PARAMS"`，
  `run.error.message` 说明是审批规则无效（`runner.MSG_APPROVAL_RULES_INVALID`）。
- **受保护路径**：审批门没有受保护路径清单；受保护路径是仓库集成门禁的输入（V04/V05 的
  `PROTECTED_PATH_TOUCHED`），不随审批规则改变。自定义审批规则只决定工具调用是否执行，不能让
  命中受保护路径的提交自动集成。审批面板的「受保护路径」行改写为写明这个真实执行点
  （`集成时人工`），不再声称审批门「永远询问」。

### 4.14.10 U27 追加：本机账户 + checkout 上限（两个 settings 键 + `WORKTREE_LIMIT` 的第二个生产者）

> 本节由 U27 追加；§1–§4 与 §4.14.1–§4.14.7 的既有行语义未变（§1.3 的 `WORKTREE_LIMIT` 行与
> §4.14.1 的 `settings` 字段表补了本节的字段）。规格：
> [`U27-local-account-checkout-cap.md`](issues/U27-local-account-checkout-cap.md)。

**没有新方法、没有新错误码。** `settings.get` / `settings.set` 的载荷多两个键：

| 键 | 类型 / 默认 | 写路径（`settings.set`，`INVALID_PARAMS`） | 读路径（手改坏文件） |
|---|---|---|---|
| `localIdentity` | `{name, color}`；默认 `{"name":"local","color":"#3ec5a8"}` | 必须是对象且**恰好** `name` + `color` 两键；`name` 为 1–32 字符、非空、无首尾空白、无 Unicode 控制字符（`Cc`）；`color` 匹配 `^#[0-9A-Fa-f]{6}$`（格式白名单，大小写原样保存）。不 trim、不换大小写、不夹紧 | 逐字段回默认：坏 `name` → `local`，坏 `color` → `#3ec5a8` |
| `checkoutLimit` | JSON 整数，**1–64**，默认 **8** | 只接受真正的 JSON 整数（`bool` / 浮点 / 字符串 / `null` 全部拒），且 `1 ≤ n ≤ 64`；越界报错不夹紧，消息写出 `1 到 64`。失败一次写都不落 | 非法值 → 默认 8 |

`localIdentity` 只存在 `<状态根>/settings.json` 里——没有远端账户、没有新文件、没有 schema 变更
（`SettingsStore` 的 0600 原子写原样复用）。页面把 `name` 渲染进 `#st-identity`、`color` 渲染成
色点，并在每次 `settings.get` 后重画（刷新后仍是它）。

**`checkoutLimit` 是什么的界。** 它是**整个状态根**里「存活的托管 Bot checkout」总数的上限：
`worktrees` 表里每个 checkout 一行（主检出、`<token>-wt-<n>` 追加检出、`<token>-fix-<n>` 修复检出
都算），行状态不是 `absent` / `released` 且记录目录仍在磁盘上就计入。**不计**用户自己的主工作树 /
绑定的仓库目录。已解绑仓库或已删除 Bot 留下的活目录**计入**（还占着盘）。它与 `工作区` 面板上面的
「当前工作区」**不是同一个数**：后者仍是既有 S7 `worktree.list`（已绑定仓库里 git 注册且目录存在
的条目）；没有行的旧检出被它列出但不被上限计入，已解绑仓库的残留则相反。两个口径各自不变。

**消费点。** 唯一跑 `git worktree add` 的地方是 `WorktreeProvider._add_checkout`（主检出 acquire、
`create_checkout`、`acquire_fix_checkout`、重建都走它）。它在任何 git 写之前数上面那些活行：
`live >= limit` 就抛 `WORKTREE_LIMIT`，消息含配置的上限数字（
`checkout limit <n> reached; release a checkout or raise the checkout limit in Settings`）。
**只有新建**受检：复用 / 收养已在盘上的目录 / 领租约 / 重定分支不受该设置限制；把上限调到低于当前
存量是允许的（不删任何现有 checkout，只挡住下一次新建）；用 `settings.set` 调高后**下一次**分配就
生效（上限是每次新建时读的 settings 值，不走缓存、不需重启）。
`workstream.allocate` 只登记分支与基线、不创建 checkout，因此**不消费**这个上限；issue 里写的
`worktree.allocate` 在本树不存在，指的是分配路径 —— 即上面这三个帧。

| 情形 | 码 |
|---|---|
| `settings.set`：`localIdentity` 形状/字段非法、`checkoutLimit` 非整数或越界 | `INVALID_PARAMS`（静态消息，不回显用户输入） |
| `worktree.acquire` / `worktree.create` / fix 检出新建时活 checkout 数 ≥ `checkoutLimit` | `WORKTREE_LIMIT`（消息含上限数字；不写目录、不写 git 注册、不写行） |
| 复用 / 收养 / `workstream.allocate` / `workspace.use` 在上限处 | 不是错误，照常允许（不新建） |
### 4.14.11 U26 追加：导出 / 导入（可校验数据包，三行新增方法）

> 本节由 U26 追加（issue #167）；§1–§4 与 §4.14.1–§4.14.7 的原文未改动。规格：
> [`U26-data-bundle.md`](issues/U26-data-bundle.md)。

| 组 | 方法 | 参数 | 返回 |
|---|---|---|---|
| data | `bundle.export` | `path?`（绝对文件路径；缺省 = 状态根旁 `.bundles/<UTC>`） | `{path, bytes, sha256, format, formatVersion, schemaVersion, appVersion, createdAt, files, vaultRefs, omitted}` |
| | `bundle.import.inspect` | `path` | `{valid, code, reason, schemaVersion, appVersion, createdAt, files, vaultRefs, omitted, conflicts, kernelRunning, needsConfirm}` |
| | `bundle.import` | `path`, `confirm?`（默认 `false`） | `{path, schemaVersion, files, vaultRefs, conflicts, kernelRunning, nextCommand}` |

`files` 是 `[{path,size,sha256}]`（D05 manifest 的 `files` 原样）；`vaultRefs` 只有条目名，
`omitted` 是 D05 的固定清单。`.postelbundle` 是一个 ZIP：`manifest.json`（**就是** D05 的
`postel-state-backup` v1，不是第二份清单）+ `state.db` + 存在的 `transcripts/*.jsonl` +
存在的 `github/account.json`，**没有别的条目**。导出 = `storage.backup.create_backup` 的快照/
清单/校验和原样装进 zip；导入预检的最后一步 = `storage.backup.verify_backup`（同一套
manifest / 大小 / sha256 / SQLite `integrity_check` / schema ≤ `SCHEMA_VERSION` 判定）。

**导出**：`path` 缺省时写 `<state-root>.bundles/<UTC stamp>.postelbundle`（撞名 `-2`/`-3`…，
永不覆盖）；显式目标必须绝对、不在状态根里、不存在（存在/悬空符号链接 → `BUNDLE_CONFLICT`）。
先写同目录私有临时文件再 `os.replace`。`sha256`/`bytes` 是**包文件**的；`format` 是清单的
`format`（`postel-state-backup`），`formatVersion` 是清单的 `format_version`。包**不含**
vault、master.key、token、lock、server.json、logs、audit.jsonl、`.vN.bak`、`state.db-wal/-shm`。

**预检**（`inspect` 与 `import` 同一条路）：路径必须绝对且是存在的普通文件；ZIP 可读；
条目数 ≤ 4096、无重名、无目录、无符号链接/非普通文件、无加密；条目名只能是 `manifest.json`
或 `backup.safe_payload_path` 接受的三种载荷形状（无 `..`/绝对路径/反斜杠/NUL）；单条声明
≤ 256 MiB、总和 ≤ 512 MiB、包文件 ≤ 512 MiB、清单 ≤ 1 MiB、声明 ≥ 8 MiB 的条目压缩比
≤ 50×；用流式读核实际字节与清单（CRC 坏 = `BUNDLE_CORRUPT`）；解到私有临时目录后
`verify_backup`；归档条目集恰好等于 `{manifest.json} ∪ manifest.files`。提前把校验与解包
分开：任何失败都只碰私有临时目录（随即删除），**状态根与 `.imports/` 零写入**。

`inspect` 对内容问题返回 `ok:true` 的数据：`valid:false` + `code` ∈
{`BUNDLE_INVALID`, `BUNDLE_CORRUPT`, `BUNDLE_INCOMPATIBLE`} + `reason`（短句；有效时为 `""`），
其余列表为空、`needsConfirm:false`。`path` 缺失/为空/非字符串/超长是 `INVALID_PARAMS`。
`conflicts` 是排序后的：包里会在本地已存在的载荷路径 + 存在的 `state.db-wal`/`-shm`
（正是既有 restore 会搬开的文件）；`needsConfirm = valid && conflicts.length > 0`；
`kernelRunning` 来自 `backup.kernel_running(state_root)`。

**导入**：先重跑完整预检（不信任之前的 `inspect`）。`confirm` 是严格布尔（`0`/`1` 是
`INVALID_PARAMS`）。预检失败 → `FrameError(code, reason)`，零写入；有效但 `conflicts` 非空且
`confirm` 不是 `true` → `BUNDLE_CONFLICT`，零写入；否则把校验过的备份目录写到
`<state-root>.imports/<UTC stamp>/`（撞名 `-2`/`-3`…；载荷先写、`manifest.json` 最后写；
失败删本次目录）并返回上面的载荷。`nextCommand` 是
`postel-studio restore "<staged>"`，**仅当** `conflicts` 非空时追加 ` --force`。
**导入不替换运行中的状态根**（D05 D1：活内核有 WAL 句柄，`restore_backup` 也拒绝
`KERNEL_ALREADY_RUNNING`）；用户在停掉内核后运行该命令，既有 restore 把旧载荷搬到
`.pre-restore-*`（永不删除）。`path` 参数缺失/非字符串/超长是 `INVALID_PARAMS`。

| 情形 | 码 |
|---|---|
| `bundle.export`：`path` 相对 / 在状态根里 / 状态根没有 `state.db` / 清单或包不合法 | `BUNDLE_INVALID` |
| `bundle.export`：目标已存在（含悬空符号链接）；`bundle.import`：冲突且没确认 | `BUNDLE_CONFLICT` |
| `bundle.export`：当前 `state.db` 的 schema 比内核新 | `BUNDLE_INCOMPATIBLE` |
| `bundle.export` / `bundle.import`：`path` 不是字符串/为空/超长，`confirm` 不是布尔 | `INVALID_PARAMS` |
| 预检：不是 ZIP / 条目或清单不合法 / 额外或未知条目 / 超过大小上限 / 相对路径 | `BUNDLE_INVALID` |
| 预检：载荷缺失、大小或 sha256 不符、CRC 坏、数据库读不了或 `integrity_check` 失败 | `BUNDLE_CORRUPT` |
| 预检：`format_version` 或数据库 `user_version` 比 `SCHEMA_VERSION` 新 | `BUNDLE_INCOMPATIBLE` |
| 导出快照/写盘等未预期失败 | `INTERNAL` |

### 4.14.12 U29 追加：聊天偏好两键（`chatPreferences` 四键，无新方法 / 无新 topic）

> 本节由 U29 追加；§1–§4 与 §4.14.1–§4.14.11 的原文未改动。规格：
> [`U29-chat-prefs.md`](issues/U29-chat-prefs.md)。**没有新增方法、没有新增 topic、没有新增错误码。**

`settings` 的 `chatPreferences` 对象（U07-S19 的两个键）扩为四个键，仍是**一个对象**、整份替换
（[U07-S19 D1](issues/U07s19-settings-keys.md) 的形状不变）：

| 键 | 类型 | 缺省 | 消费方 |
|---|---|---|---|
| `enterToSend` | bool | `true` | 页面：Enter 发送 / 换行（U07-S19） |
| `showToolActivity` | bool | `true` | 页面：关掉隐藏 `.rkb-act`（U07-S19） |
| `streamReplies` | bool | `true` | 页面：`true` = 现有逐 delta 流式；`false` = delta 不画，`thread.message.done` 时一次画出完整回答（U29） |
| `autoLoadImages` | bool | `false` | 页面：`true` 时 Markdown `![alt](https://…)` 显示域名占位符、点击才加载；`false` 时只显示「网络图片已关闭」的占位符（U29） |

- **写**：`settings.set {chatPreferences}` 必须恰好包含这四个键、每个值都是布尔值；否则
  `INVALID_PARAMS`（可读文案），一个字节都不写。0.5.0 的两键对象在写路径被拒——页面总是整份发。
- **读**：`settings_from_mapping` 仍逐字段 fail-soft：缺键 / 坏类型回各自的缺省，未知键忽略；
  0.5.0 写下的两键文件读出 `streamReplies:true`、`autoLoadImages:false`。
- **首帧**：`<html data-chat-stream="on|off" data-chat-images="on|off">` 由 `render_index` 从同一个
  `SettingsStore.read()` 写（与 U07-S19 的 `data-chat-enter` / `data-tool-activity` 同一套）。
  之后由 `settings.applyChatPreferences` 跟 `settings.set` 的应答同步；截图 / 重载不会闪回旧值。
- **网络图片只在页面侧执行，内核不 fetch**：只接受字面 `https://` + 公网主机；`data:`、
  `javascript:` 等其它 scheme、带 userinfo 的 URL、回环 / 私网 / 链路本地 / 保留 IP、
  IPv4-mapped IPv6 与 `localhost` / `.local` / 单标签内网名一律不加载，**与开关无关**。
  开关打开时也不预加载：点击后才建 `<img>`，带 `referrerpolicy="no-referrer"`。
- 无新错误码；非法的 `chatPreferences` 仍用 `INVALID_PARAMS`（§1.3）。

---

## 5. 兼容与演进

| 变更 | 要求 |
|---|---|
| 新增字段 | 允许，客户端忽略未知字段 |
| 新增方法 | 允许 |
| 改字段名/类型 | **破坏性**：必须升 `apiVersion` |
| 删除方法 | **破坏性** |
| 新增错误码 | 允许但要登记本表 |
| 改错误码文案 | 允许 |

`server.json` 中携带 `apiVersion`；客户端不匹配时拒绝连接并提示升级（02b §6）。

---

## 6. 禁止事项

- **禁止**在帧中传凭据（02b §7）。
- **禁止**用错误文案判断分支逻辑。
- **禁止**方法名含 Agent 名。
- **禁止**返回解析后的绝对路径给越权请求（05 §3.2）。
- **禁止**让 Agent 直接连接本接口（只能走代理通道）。
