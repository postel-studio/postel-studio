# 03 · sync — 远端同步（V06）

> Layer **L3**（`sync_service.py` 编排）+ **L0**（`domain/sync.py` 纯词汇、`gitops/sync.py` 网络
> git 面、`remote/github/git_credentials.py` 凭证投影）· 250 + 400 + 780 + 213 lines · Upstream:
> [module index](README.md) · Related: [gitops](gitops.md)（只读探测 + 写面）、
> [github](github.md)（G02 auth/vault + 本次新增的 `git_credential`）、
> [workstreams](workstreams.md)（V03：分支与 base）、
> [repo-service](repo-service.md)（V01：`origin_url` / `default_branch` 的来源）、
> [security](security.md)（唯一脱敏实现）、[19 §6](../../design/19-repo-domain.md)、
> [17 §4](../../design/17-remote-protocol.md)、[V06 spec](../../design/issues/V06-remote-sync.md)

## Responsibility

doc 19 §6 的远端同步：把一条 workstream 分支**推**上去、把远端的新提交**取**回来、把两者之间的
关系（一致 / 该更新 / 分叉 / 远端已删 / 没权限 / 连不上 / 没有远端）以**数据**形式交给页面。四个
文件各管一件事，分界是可执行的（见下）：

- `domain/sync.py`（L0，纯）：`SyncState` 的**闭集**（11 个 `snake_case` 值，将来是帧里的字符串）、
  每个状态一句**固定文案**（`STATE_MESSAGES`，不插值任何用户数据）、三个冻结结果
  （`BranchSync` / `FetchResult` / `PushResult`）、四个纯判定（`is_default_branch` /
  `is_diverged` / `is_push_ready` / `aggregate_state`）。**无 IO**：不碰 SQLite、路径、子进程。
- `gitops/sync.py`（L0，**起子进程 + 网络**）：`ls-remote --symref` 探测、`fetch`（显式 refspec）、
  `push --porcelain`。字面 argv、`shell=False`、30s 超时、复用 `gitops/repo.py` 的 `git_env()`
  与 `git_executable()`；每条命令带 `-c credential.helper=`（不让本地 helper 冒充我们的凭证）；
  `PUSH_FLAGS` **不含**任何 force 旗标，refspec 不带 `+`，`assert_push_is_safe` 是第二把锁。
- `sync_service.py`（L3，无框架）：`fetch` / `push` / `remote_url`。前置条件 A–L（spec §3 表）、
  **默认分支守卫在联网前与探测后各判一次**、divergence / remote-gone / auth / unreachable 全部作
  `SyncState` 返回、事件只带 id/sha/state。**不 import `api`**（D04b 接帧）。
- `remote/github/git_credentials.py`（L1，纯）：G02 的 vault token 投影成 git 的
  `http.<url>.extraHeader` **子进程环境**，以及 `connected / needs_auth / not_required` 三态判定与
  「失败是 AUTH 还是 UNREACHABLE」的分类（走 G02 自己的 7 类 taxonomy，**绝不解** git 的本地化
  stderr）。

为什么另起四个文件，而不是往 `repo_service.py` / `gitops/repo.py` / `remote/github/service.py` 里塞：

- **网络 git 是新的一类能力**。`gitops/repo.py` 的五条硬约束之一是「只读、不联网」，
  `remote/local.py` 的白名单显式禁止 `fetch`/`push`/`ls-remote`——把 push 塞进任一处就等于拆掉
  那条约束。另起文件后，`gate-layers.py` 可以给这一个文件单独登记「禁上层 / 禁 SQLite / 禁
  PRP 包」，而 `repo.py` 的登记一字不改。
- **状态必须是闭集**。它们会以字符串进帧（D04b）、进事件、进页面；一个 builder 才能保证三处不
  各拼一遍，也才能让「11 个值都不许改名」成为一条可断言的事实（`test_state_vocabulary_is_closed_and_snake_case`）。
- **凭证只有一条路**。`git_credential()` 是加在 G02 服务上的一个**方法**（走同一条
  `_token_for_request()`，含到期刷新），`git_credentials.py` 只做「哪个 config key + 怎么分类」。
  token 因此不进 argv、不进文件、不进日志——只有子进程环境。`gate-layers.py` 的
  `sync_service.py` 登记里有意思的一点：它**禁** `postel_studio.remote.*`（唯一放行 `remote.errors`
  这个值模块），所以 service 连「顺手拿一下 token」都做不到。

## Files

| File | Lines | Content |
|---|---|---|
| `domain/sync.py` | 250 | `SyncState` / `AuthAvailability`、`STATE_MESSAGES` / `STATE_PRECEDENCE`、四个前缀常量、`BranchSync` / `FetchResult` / `PushResult`、`short_branch` / `is_default_branch` / `is_diverged` / `is_push_ready` / `aggregate_state` |
| `gitops/sync.py` | 400 | `SYNC_TIMEOUT_SECONDS` / `FETCH_FLAGS` / `PUSH_FLAGS` / `FORBIDDEN_PUSH_TOKENS`、`RemoteRefs` / `PushReport`、`remote_refs` / `fetch_refspecs` / `fetch_refs` / `push_argv` / `assert_push_is_safe` / `parse_push_report` / `push_ref`、`branch_tip` / `tracking_tip` / `is_dirty` |
| `sync_service.py` | 780 | `SyncServiceError`、四个注入 Protocol（`RepoFactsSource` / `RepoPolicySource` / `WorkstreamFactsSource` / `RemoteAuthSource`）、`_Channel`、`SyncService.fetch` / `push` / `remote_url`、`_default_branch_state`（两处共用的守卫） |
| `remote/github/git_credentials.py` | 213 | `AVAILABILITY_VALUES`、`HEADER_PREFIX` / `TOKEN_USERNAME` / `HEADER_CONFIG_KEY`、`GitCredentialLike` / `GitHubServiceLike`（Protocol，避免与 `service.py` 循环 import）、`is_http_url` / `http_scope` / `config_key_for` / `header_env`、`GitHubCredentials` |

## 符号表（`domain/sync.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `SyncState` | 33 | 11 个状态的闭集（`snake_case`）：`UP_TO_DATE` / `UPDATED` / `PUSHED` / `NO_COMMITS` / `DIVERGED` / `REMOTE_GONE` / `BRANCH_MISSING` / `DEFAULT_BRANCH` / `AUTH` / `UNREACHABLE` / `NO_REMOTE` | service、D04b 帧、U05/U06 |
| `AuthAvailability` | 64 | 凭证三态 + `UNKNOWN`（局部路径 / ssh / 网络坏掉时**诚实**的第三答案） | service 的 `_channel` |
| `STATE_MESSAGES` | 79 | 每状态一句固定文案；**不插值**任何路径/URL/分支名（05 §4.2） | 页面直接渲染 |
| `STATE_PRECEDENCE` | 95 | 多分支汇总时的优先级（AUTH > UNREACHABLE > … > UP_TO_DATE） | `aggregate_state` |
| `HEADS_PREFIX` / `TRACKING_PREFIX` / `REMOTE_NAME` / `HTTP_PREFIXES` | 107-113 | `refs/heads/`、`refs/remotes/origin/`、`origin`（D7 单一命名空间）、`https://`/`http://` | 本包与 `gitops/sync.py` |
| `BranchSync` | 117 | 一条分支的事实：`state` + 两个 sha + 两个计数 + 是否曾存在 + 是否默认分支 | `FetchResult`、页面 |
| `FetchResult` | 137 | 一次 fetch 的整体状态 + 默认分支 + （可选）workstream 分支 + 脱敏后的 URL | `SyncService.fetch` |
| `PushResult` | 155 | 一次 push 的结论：`pushed` / `pr_ready` / `dirty` / 前后 sha / 两侧计数 | `SyncService.push` |
| `short_branch(value)` | 181 | `refs/heads/x` → `x`（`None` 保持 `None`） | 判定与结果 |
| `is_default_branch(branch, *defaults)` | 188 | 空/未知分支名 **fail-closed 返回 True**（代价不对称：猜错就是推 `main`） | service 的两处守卫 |
| `is_diverged(local_only, remote_only)` | 206 | 两侧都有对方没有的提交 | 结果投影 |
| `is_push_ready(*, local_sha, remote_sha, branch)` | 211 | 远端正好在我们这个提交上、且不是默认分支 ⇒ 可以开 PR | `PushResult.pr_ready` |
| `aggregate_state(states)` | 221 | 一次 fetch 报一个总状态（空输入 = `UP_TO_DATE`，不发明第 12 个值） | `fetch` |

## 符号表（`gitops/sync.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `SYNC_TIMEOUT_SECONDS` | 57 | `30.0`：网络命令的上限（读面 5s、写面 30s 的中间档） | `_run_sync` |
| `FETCH_FLAGS` | 62 | `--no-tags --no-recurse-submodules`：不取 tag、不递归子模块（第二个未授权的网络目标） | `fetch_refs` |
| `PUSH_FLAGS` | 67 | `--porcelain --no-follow-tags --no-recurse-submodules`；**没有** force/mirror/delete/prune | `push_argv` |
| `FORBIDDEN_PUSH_TOKENS` | 71 | `--force` / `-f` / `--force-with-lease` / `--mirror` / `--delete` / `--prune` / `+` | `assert_push_is_safe`、测试 |
| `_CREDENTIAL_ENV_KEYS` | 78 | 凭证来源**只许**加 `GIT_CONFIG_COUNT/KEY_n/VALUE_n`（不许 `GIT_DIR`/`GIT_ASKPASS`/`http.proxy`） | `_credential_environment` |
| `_NO_HELPER` | 81 | `-c credential.helper=`：本地 helper 不许替我们认证（第二条 token 路径） | `_run_sync` |
| `SyncCommandError` | 89 | 构造命令时内核自己派生的值形状不对（代码缺陷，不含用户数据） | `sync_service` 翻成 `INVALID_PARAMS` |
| `RemoteRefs` | 98 | `refs`（短名 → 完整 sha）+ `default_branch`（远端自己答的 symref） | `remote_refs` |
| `PushReport` | 112 | porcelain 的五种旗标：`new_branch` / `up_to_date` / `rejected` / `forced` / `ref` | `push_ref`、service |
| `_credential_environment(extra)` | 146 | 加固环境 + 凭证三元组；键白名单 + 值单行 + `COUNT` 自洽检查 | `_run_sync` |
| `_run_sync(args, *, root, env)` | 177 | 唯一子进程外壳：`[git, -C root, -c credential.helper=, *args]`、`shell=False`、超时、`stdin=DEVNULL`、stderr 丢弃 | 四条命令 |
| `remote_refs(root, url, refs, *, env)` | 210 | `ls-remote --symref`（一次调用答四问：通不通 / 有哪些 ref / 指向哪 / 远端默认分支）；失败 `None` | `sync_service._probe` |
| `fetch_refspecs(branches)` | 251 | `+refs/heads/<b>:refs/remotes/origin/<b>`（`+` 在 **fetch** 侧是跟踪 ref 跟进远端改写，不是 force-push） | `fetch_refs` |
| `fetch_refs(root, url, refspecs, *, env)` | 263 | 真 `git fetch`；只 fetch 探测到的 ref（取不存在的 ref 是 exit 128） | `sync_service._fetch_refs` |
| `push_argv(url, branch, *, dst)` | 279 | 拼 push argv 的**唯一**地方（纯函数，测试可逐字断言） | `push_ref`、测试 |
| `assert_push_is_safe(argv)` | 293 | 运行前的第二把锁：argv 里出现任何 force token（含 `+` 前缀）即拒 | `push_ref` |
| `parse_push_report(output)` | 305 | 按 `--porcelain` 的 **flag 字段**解析（不解析本地化 summary） | `push_ref` |
| `push_ref(root, url, branch, *, env)` | 331 | 真 `git push`；拒绝是 `PushReport(rejected=True)`（答案，不是异常） | `sync_service._push_ref` |
| `tracking_tip(root, branch)` | 348 | `refs/remotes/origin/<b>` 的 tip（`REMOTE_GONE` 的"曾经存在"证据） | `sync_service._safe_tracking` |
| `branch_tip(root, branch)` | 360 | 本地分支 tip，分支不存在 ⇒ `None` | `sync_service._safe_tip` |
| `is_dirty(root)` | 368 | `status --porcelain -uall` 非空（与 V02 同一规则，但走只读外壳） | `PushResult.dirty` |

## 符号表（`sync_service.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `SyncServiceError` | 83 | 类型化失败，`code` **只**取 07 §1.3 已登记的码（本刀不新增码，spec D5） | D04b 帧层 |
| `RepoFactsSource` | 96 | 本刀要的仓库读面（`get(repo_id)`）；`RepoStore` 直接满足 | `SyncService` |
| `RepoPolicySource` | 102 | V01 binding 读面：`remote_kind` + owner/name + 记录的远端默认分支 | `SyncService` |
| `WorkstreamFactsSource` | 108 | V03 的 workstream 读面：分支名 + 记录的 `base_sha` | `SyncService` |
| `RemoteAuthSource` | 114 | 凭证边界的三个问题：`availability` / `credential` / `classify_failure`（**唯一**由 G02 实现的缝） | `SyncService` |
| `_Channel` | 130 | 解析后的远端通道：URL + 子进程环境 + 阻断状态（`AUTH` 时一个 git 命令都不跑） | `_fetch` / `_push` |
| `SyncService` | 143 | `fetch` / `push` / `remote_url`；构造注入 repos / bindings / workstreams / auth / clock / emit | D04b/U05 |
| `remote_url(repo_id)` | 169 | 面板的「远端」行：`origin` 优先，其次 GitHub binding；**脱敏后**返回 | U05/U06 |
| `fetch(repo_id, *, workstream_id)` | 175 | 刷新 `refs/remotes/origin/*`，报默认分支 + workstream 分支；**不动工作树** | D04b |
| `push(repo_id, *, workstream_id)` | 367 | 前置条件 A–L，永不 force，永不推默认分支；结果里带 PR 就绪度 | D04b/U05 |
| `_default_branch_state` | 527 | 默认分支守卫的**唯一实现**，联网前（记录的默认）+ 探测后（远端答的默认）各调一次 | `_push` 的 E / J |

## 符号表（`remote/github/git_credentials.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `AVAILABILITY_VALUES` | 53 | 与 `domain.sync.AuthAvailability` 逐值相等（测试做等价性断言，避免两边漂移） | `GitHubCredentials`、测试 |
| `HEADER_PREFIX` / `TOKEN_USERNAME` / `HEADER_CONFIG_KEY` | 59-64 | `Authorization: Basic `、`x-access-token`、`http.<url>.extraHeader`（URL 限定，不用全局头） | `header_env` |
| `GitCredentialLike` / `GitHubServiceLike` | 71/78 | G02 服务的结构性 Protocol：本模块**不** import `service.py`（那会成环） | `GitHubCredentials` |
| `is_http_url(url)` | 88 | 只有 `http(s)://` 才谈凭证；局部路径 / `file://` / `ssh://` / `git@host:path` 一律 `not_required` | `GitHubCredentials` |
| `http_scope(url)` | 98 | `scheme://host[:port]/path`，**丢掉** URL 里的 user/password（那是第二条 token 路） | `config_key_for` |
| `config_key_for(url)` | 119 | `http.<scope>.extraHeader` | G02 `git_credential` |
| `header_env(config_key, token)` | 124 | `GIT_CONFIG_COUNT/KEY_0/VALUE_0` 三元组；token 含换行 ⇒ `ValueError`（不静默 strip） | G02 `git_credential` |
| `GitHubCredentials` | 144 | `availability` / `credential` / `classify_failure`：只问 G02，不看 git 的文案 | `sync_service` 的注入 |
