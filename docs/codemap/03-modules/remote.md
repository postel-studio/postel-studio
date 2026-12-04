# 03 · remote — `src/postel_studio/remote/`

> Layer L0 (types/errors/pagination, pure data) + L1 (interface/fake) + L1-git (local adapter, the
> package's one subprocess boundary) · 2419 lines ·
> Upstream: [module index](README.md) · Related:
> [17-remote-protocol](../../design/17-remote-protocol.md),
> [07 §1.3](../../design/07-api-contract.md), [15 §3.2](../../design/15-build-plan-70.md),
> [G01 spec](../../design/issues/G01-prp-adapter.md),
> [G06 spec](../../design/issues/G06-local-adapter.md)

## Responsibility

The **PRP seam** (doc 17 §1): the app core only ever talks to normalised domain types and operations,
and every remote platform (GitHub today, the local adapter, future Gitee/GitCode) is an
implementation of the same interface. G01 built the seam itself — types, interface, error taxonomy,
pagination, and a deterministic fake adapter with its contract suite. G06 added the first **real**
adapter: the offline local git adapter, backed by the real `git` executable. A caller arrives with
G02 (the GitHub service) and V01 (repo reads). G07 adds the missing cross-adapter gate: one reusable
conformance suite in `tests/conformance/` runs the same PRP checks against the fake, local and
GitHub adapters, with documented exceptions encoded as profile data (local = read-only; GitHub's
`review` exception is **retired by G08**, which implements the review write). G08 also adds the
seam's one *optional read* (`list_forks`, gated on `forks_read`) — the M5 pages U31 and U04-S44 are
the callers. It is **test-level** code — no source module, no layer edge, no `gate-layers.py`
change — and the Gitee/GitCode seam is design-only
([21-prp-adapter-seam](../../design/21-prp-adapter-seam.md)).

Six of the seven files are IO-free (no network, no filesystem, no SQLite, no process); the contract
test `test_remote_package_has_no_io_imports` AST-scans **those six** and fails on an IO import. The
seventh, `local.py`, is the deliberate exception (G06 D1): it spawns `git` as a subprocess, because
reading a repository through the real executable is the whole point of the local adapter. Its own
guard is `tests/test_bind.py::test_git_subprocess_shell_is_disabled` (literal argv, `shell=False`,
timeout) plus the local-only subcommand allowlist and the environment hardening in G06 D13. G02
introduces network in a *new* module and re-decides the layer table rather than loosening this one.

## Files

| File | Lines | Content |
|---|---|---|
| `__init__.py` | 125 | public surface re-exports (types, errors, pagination, interface, `LocalGitAdapter`); the fake stays in its module |
| `types.py` | 331 | the 13 doc-17 §2 types + the 4 registered extra shapes + 7 enums; frozen dataclasses, `slots` |
| `errors.py` | 139 | `RemoteErrorKind` (closed 7-kind taxonomy), `RemoteError`, and the 07 §1.3 projection |
| `pagination.py` | 135 | opaque cursor codec, query fingerprint (cursor↔query binding), `page_of` slicing |
| `adapter.py` | 260 | `RemoteAdapter` Protocol (13 read — one of them optional — + 3 write ops), `READ_OPS`/`WRITE_OPS`/`OPTIONAL_READ_OPS`, `require_capability` |
| `fake.py` | 672 | deterministic in-memory adapter + `FakeDataset.demo()`/`.empty()` fixtures + fault injection |
| `local.py` | 757 | G06 offline local git adapter: real `git` subprocesses, read-only, local-only subcommand allowlist (the package's one IO exception) |

## 符号表（`remote/types.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `Capability` | 29 | `StrEnum`：`read` / `comment` / `pull_request` / `review` / `forks_read`；`REVIEW_WRITE` 是 `review` 的**同值别名**（G08 D4：一个位两个名字，页面与适配器不会各查一个） | `capabilities()`、`require_capability`、页面隐藏不支持 tab（G02+） |
| `Capabilities` | 54 | `frozenset[Capability]` 类型别名 | `RepoRef.capabilities`、adapter |
| `READ_ONLY_CAPABILITIES` | 57 | `{read}`：只读适配器的最小承诺，也是 `forbidden` 场景的夹具 | 契约测试、G06 |
| `RefKind` | 60 | `branch` / `tag` | `Ref.kind` |
| `TreeEntryType` | 67 | `blob` / `tree` / `commit`（git tree entry 三类） | `TreeEntry.type` |
| `PullRequestState` | 75 | `open` / `closed`；**没有 `merged`**（17 §2 无该字段，改 17 才加） | `PullRequest.state`、列表过滤 |
| `IssueState` | 86 | `open` / `closed` | `Issue.state`、列表过滤 |
| `ReviewState` | 93 | `approved` / `changes_requested` / `commented` / `pending` / `dismissed` | `Review.state` |
| `ReviewEvent` | 103 | `approve` / `request_changes` / `comment`：`submitReview` 的入参 | `submit_review` |
| `Actor` | 112 | `platform_id` / `login` / `display_name`；身份是 `platform_id`（D5） | 所有带作者的实体 |
| `RepoRef` | 121 | 已绑定远端仓库：`id` / `owner` / `name` / `default_branch` / `private` / `capabilities` | `get_repo`、装配层 |
| `Ref` | 133 | 分支或 tag：`name` / `sha` / `kind` | `list_refs` |
| `TreeEntry` | 142 | 递归扁平树的一项：`path` / `mode` / `type` / `size` / `sha`；目录 `size=None`（D6） | `get_tree` |
| `Commit` | 158 | `sha` / `parents` / `author` / `message` / `date`（17 里叫 `Commit`，15 §3.2 的 `CommitSummary` 作废） | `list_commits` |
| `Readme` | 169 | `path` / `text`：原始 Markdown，不渲染 | `get_readme` |
| `FileContent` | 177 | `path` / `text`：17 §2 没给 `getFile` 返回类型，G01 登记（D2，Q1 可能合并进 `Readme`） | `get_file` |
| `ForkSummary` | 188 | `id` / `owner` / `name` / `url` / `created_at`：fork 的**仓库**身份（G08 D2；不是 GitHub 的 fork 载荷，`node_id`/`parent`/`permissions` 不进 PRP） | `list_forks` |
| `PullRequest` | 205 | `number` / `title` / `body` / `state` / `draft` / `head` / `base` / `author` / `created_at` / `updated_at` | `list_pull_requests`、`get_pull_request`、`create_pull_request` |
| `Review` | 225 | `id` / `state` / `body` / `author` / `submitted_at` | `list_reviews`、`submit_review` |
| `Issue` | 236 | `number` / `title` / `body` / `state` / `labels` / `author` | `list_issues`、`get_issue` |
| `Comment` | 248 | `id` / `raw_body` / `author` / `created_at`：**只存一个 body 字段**，原样不渲染（D3） | `list_comments`、`post_comment` |
| `body` | 262 | property： `Comment` 的只读别名 → `raw_body`；两处恒等，不会漂 | 展示层（G05/UI） |
| `MarkerEnvelope` | 268 | `marker` / `mentions`：已序列化的 marker token，供适配器按**attempt 前缀**（V08）查找既有评论；适配器不解析正文其余部分 | `post_comment`（G04/G05） |
| `CreatePullRequestInput` | 284 | `head` / `base` / `title` / `body` / `draft`：`createPullRequest` 的入参 | `create_pull_request` |
| `ReviewSubmission` | 298 | `event` / `body`：`submitReview` 的入参；`body` 是**用户文本**，marker 由调用方追加、适配器原样携带（G08 D3/D6） | `submit_review` |
| `Page` | 313 | 泛型页：`items` / `next_cursor`（`None` = 最后一页） | 所有分页读操作 |
| `has_more` | 324 | property： `Page.next_cursor is not None` | 调用方循环 |
| `Page.empty()` | 329 | 空且最后一页，避免每个适配器各写一遍 `Page((), None)` | 适配器、测试 |

## 符号表（`remote/errors.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `RemoteErrorKind` | 25 | **封闭**的 7 类错误：`auth` / `forbidden` / `not_found` / `conflict` / `rate_limited` / `network` / `platform`（17 §3） | 所有适配器、契约测试 |
| `ERROR_KINDS` | 39 | 有序元组，测试拿它跟 17 §3 的句子对账 | `tests/test_remote_errors.py` |
| `APP_ERROR_CODE` | 51 | kind → 07 §1.3 已有码的**非单射**投影（`auth`/`forbidden` 共用 `PERMISSION_DENIED` 等） | `RemoteError.app_code`、G02 的帧映射 |
| `RETRYABLE_KINDS` | 65 | `{rate_limited, network}`：允许**自动**重试的两类（`platform` 故意不在内） | 适配器重试预算（G02/G04） |
| `RemoteError` | 70 | 归一化异常：构造即校验 kind/`message`/`retry_after` 三不变量 | 所有适配器与调用方 |
| `app_code` | 122 | property： `RemoteError` 投影到帧错误码 | 帧边界 |
| `retryable` | 127 | property： `RemoteError` 是否可自动重试 | 重试逻辑 |
| `app_code_for(kind)` | 137 | 不构造异常的纯投影 | 错误映射 |

## 符号表（`remote/pagination.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `Cursor` | 30 | `str` 别名：不透明游标，调用方不得解析（D8） | 三个分页读操作 |
| `CURSOR_VERSION` | 34 | `"1"`：格式版本，改语义要升版本（旧游标变 `conflict`） | `encode/decode_cursor` |
| `query_fingerprint(op, **params)` | 46 | 稳定指纹：cursor 只对同一个 (op, 参数) 有效 | 适配器分页 |
| `encode_cursor(query, offset)` | 59 | 确定性 base64url 编码 | 适配器、假适配器 |
| `decode_cursor(cursor)` | 69 | 解码；畸形/异版本 → `conflict` | 适配器、测试 |
| `resolve_offset(cursor, *, query)` | 104 | `None`→第一页；跨查询 → `conflict`（**查询绑定**的唯一实现） | 适配器分页入口 |
| `page_of(items, *, query, offset, page_size)` | 122 | 切一页 + 算 `next_cursor`；越界 offset = 空末页 | 适配器、假适配器 |

## 符号表（`remote/adapter.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `READ_OPS` | 63 | 13 个读操作名（文档顺序；第 13 个是可选读 `list_forks`）；MCP tool 面与测试共用 | 契约测试、G07、G05 的 MCP server |
| `WRITE_OPS` | 80 | 3 个写操作名 | 同上 |
| `WRITE_OP_CAPABILITY` | 88 | 写操作 → 所需能力；**门控的唯一事实源**（新写操作不会漏门控） | `require_capability`、适配器 |
| `OPTIONAL_READ_OPS` | 101 | 可选读操作 → 所需能力（G08 D5）：只有 `list_forks` → `forks_read`。12 个普适读不在内——它们退化成空页/`not_found`，可选读的「空」会是一句适配器无法证实的话 | `require_capability`、G07 的 gating 检查 |
| `IDEMPOTENCY_PREFIX_RE` | 109 | bot 标记前缀的语法（冻结形式 + V08 的可选 attempt 段）；与 `markers/tokens.MARKER_RE` 对账 | `idempotency_prefix` |
| `idempotency_prefix(body, marker)` | 114 | 取正文自己的 attempt 级前缀（V08）：调用方给了 Bot-only marker 时也能认出 `-ATTEMPT` 段，两条新评论不会共用键 | `GitHubAdapter`、`FakeRemoteAdapter` |
| `require_capability(caps, needed, *, op)` | 142 | 缺能力 → `forbidden`（D11：不返回布尔值，避免静默成功） | 三个写操作 |
| `RemoteAdapter` | 157 | PRP 接口 Protocol：13 读（含 1 个可选读）+ 3 写（17 §3），结构类型，假/真适配器都实现它 | 调用方（G02+）、契约测试 |
| `capabilities` | 166 | 方法： `RemoteAdapter` 实际实现的能力；**静态**，认证前也可问 | 装配层、契约测试 |
| `list_forks(page)` | 223 | 可选读：先 `require_capability(forks_read)`，缺能力 → `forbidden`（G08 D5：不退化成空页） | `RepoService`、U04-S44 |

## 符号表（`remote/fake.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `BOT_ULID` | 61 | 夹具 marker 用的合法 ULID | 夹具、契约测试 |
| `ALL_CAPABILITIES` | 65 | 五个能力全开（G08 加 `review_write` / `forks_read`）：默认夹具所以每个写口与可选读都默认可测 | 契约测试 |
| `DEMO_README` | 77 | README 夹具：fenced code 里有 marker 形状的文本（不该当 mention） | `get_readme` 测试 |
| `DEMO_BOT_BODY` | 88 | 带 bot marker + mention + fenced marker 的评论正文（原样透传的证据） | marker 透传测试 |
| `FakeFault` | 107 | 一条排队故障（kind / op / retry_after / remaining） | `plan_fault` |
| `FakeDataset` | 118 | 内存仓库：refs / 树 / 文件 / 提交 / PR / issue / 评论 / 评审 / **fork 列表** + 固定时钟 | 所有契约测试 |
| `FakeDataset.demo()` | 143 | 全能力夹具：2 分支 + 1 tag、5 提交（3 页）、2 PR、2 issue、marker 评论、1 评审 | 契约测试 |
| `FakeDataset.empty()` | 324 | 空仓库壳：无 ref / 无 PR / 无 issue，用来测空态 | 边界矩阵 |
| `FakeRemoteAdapter` | 339 | 内存 PRP 实现（D12：确定性、离线、可注入故障） | 契约测试、G06/G07 |
| `dataset` | 369 | property： `FakeRemoteAdapter` 的活夹具状态，断言写操作真的改了它 | 契约测试 |
| `plan_fault(...)` | 373 | `FakeRemoteAdapter` 排队一次故障（`op=None` = 任意操作）：产出 7 类错误 | 错误分类测试 |
| `set_capabilities(...)` | 400 | `FakeRemoteAdapter` 改能力：产出 `forbidden` | D11 测试 |
| `expire_auth()` | 404 | `FakeRemoteAdapter` 凭据失效：产出 `auth` | D7 测试 |
| `restore_auth()` | 408 | `FakeRemoteAdapter` 恢复凭据（证明 `auth` 不是永久态） | D7 测试 |
| `list_commits` | 505 | `FakeRemoteAdapter` 分页示例：夹具存最新在后，返回最新在前 | 分页测试 |
| `list_forks` | 562 | 参考实现的可选读：夹具三个 fork（多于默认页大小 2），所以游标遍历是真的 | 契约测试、G07 conformance |
| `post_comment` | 576 | 参考实现的幂等（V08/Q02 G3）：正文 **startswith** attempt 前缀 **且** 作者是当前账号才算重试；子串与陌生人都不是键 | 契约测试、G07 conformance |
| `submit_review` | 637 | 参考实现的评审写：body 原样回显（raw 文本规则的基准） | 契约测试、G07 conformance |

## 符号表（`remote/local.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `GIT_TIMEOUT_SECONDS` | 90 | 5 秒：本地只读 git 命令的正常耗时是毫秒级，超时就是卡住 | `_run_git` |
| `MAX_FILE_BYTES` | 94 | 4 MiB：`get_file`/`get_readme` 是文本面，更大的 blob 先量尺寸再拒绝（`platform`） | `_read_text_blob` |
| `README_CANDIDATES` | 97 | 根 README 的查找顺序（G06 D8；13 个名字，大小写敏感） | `get_readme` |
| `_ALLOWED_SUBCOMMANDS` | 115 | **只读本地子命令白名单**：`rev-parse`/`for-each-ref`/`ls-tree`/`cat-file`/`log`/`symbolic-ref` | `_checked_subcommand`（G06 D13） |
| `_NETWORK_SUBCOMMANDS` | 121 | 能碰网络的子命令清单，仅用于「白名单与它不相交」的断言 | `tests/test_local_adapter.py` |
| `_DROPPED_ENV` | 136 | 会静默改绑仓库的继承变量（`GIT_DIR` 等），子进程环境里剔除 | `_environment` |
| `_LOG_FORMAT` | 159 | `git log` 的 NUL 字段格式；六个单行字段 + 可含换行的 `%B`，末尾 `%x00` 定帧 | `list_commits` / `_parse_log` |
| `validated_ref` | 197 | ref 入参校验：对象 id / `HEAD` / ref 名，**拒绝 rev expression（`main~1`）** → `not_found` | `_resolve_commit` |
| `validated_path` | 213 | 路径入参校验：仓库相对、无 `.`/`..` 段 → `not_found` | `get_file` |
| `_environment` | 241 | 子进程环境：剔 `_DROPPED_ENV` + `GIT_TERMINAL_PROMPT=0` / `GIT_CONFIG_NOSYSTEM=1` / `GIT_OPTIONAL_LOCKS=0` | `_run_git` |
| `_run_git` | 265 | 唯一执行 git 的地方之一：字面数组、`shell=False`、5 秒超时、严格 UTF-8；起不来/超时/解码失败 → `platform` | 所有读操作 |
| `_run_git_bytes` | 296 | 同上但保留原始字节（blob 内容先不解码；二进制判定需要字节） | `_read_text_blob` |
| `_resolve_repository_root` | 319 | 构造期探测：worktree → `--show-toplevel`，裸仓库 → `--absolute-git-dir`，其余 → `not_found` | `LocalGitAdapter.__init__` |
| `_repo_ref` | 362 | 本地 `RepoRef`：`id=local:<路径 sha256 前 16 位>`、`owner=local`、`private=True`、能力只有 `read` | `LocalGitAdapter.__init__` |
| `_parse_log` | 409 | 按 NUL 分帧解析 `git log` 输出（多行 message 不会被切坏） | `list_commits` |
| `LocalGitAdapter` | 459 | 离线的 `RemoteAdapter` 实现；构造即探测仓库，读操作每次都向 git 求证 | 契约测试、V01 |
| `__init__` | 472 | 校验 `page_size`（`ValueError`）→ 解析仓库根 → 构造 `RepoRef` | 调用方 |
| `_resolve_commit` | 494 | `rev-parse --verify --end-of-options <ref>^{commit}` + 自己校验对象 id 形状 | 所有 ref 读操作 |
| `_refs` | 509 | `for-each-ref` 解析：分支在前、tag 在后，注解 tag 剥到 commit，非 commit 的 tag 跳过 | `list_refs` |
| `_ls_tree` | 546 | `ls-tree -r -t -l -z`：扁平递归树（含目录项），目录 size=None，路径不转义 | `get_tree` / `get_readme` |
| `_read_text_blob` | 572 | 先 `cat-file -s` 量尺寸再读 blob；二进制 / 非 UTF-8 / 超限 → `platform` | `get_file` / `get_readme` |
| `_refuse_write` | 625 | 能力门控（`forbidden`）+ 防御性兜底；本地没有可写的远端存储 | 三个写操作 |
| `_refuse_optional_read` | 637 | 可选读的门控（G08 D5）：缺 `forks_read` → `forbidden`，**不碰 git**；本地仓库没有 fork 关系，「0 个 fork」是它无法证实的话 | `list_forks` |
| `capabilities` | 653 | 恒为 `{read}`（G06 D11）：`RepoRef.capabilities` 与它同源 | 装配层、契约测试 |
| `get_repo` | 657 | 重新确认仓库还在（消失 → `not_found`）并返回 `RepoRef` | 读操作 |
| `list_refs` | 665 | 分支 + tag | 读操作 |
| `get_tree` | 668 | 递归扁平树 | 读操作 |
| `get_file` | 672 | 某个 ref 上的 blob 文本（非 worktree 内容、无 filter） | 读操作 |
| `get_readme` | 678 | 根 README 按 `README_CANDIDATES` 顺序查找 | 读操作 |
| `list_commits` | 691 | 最新在前；`--skip`/`--max-count` 真分页；cursor 绑定**解析后的 commit** | 读操作 |
| `list_forks` | 744 | `forbidden`（可选读：本地没有 fork 关系，G08 D5） | — |
| `post_comment` | 748 | `forbidden`（本地没有评论存储，G06 D11） | — |
| `create_pull_request` | 751 | `forbidden`（本地没有 PR 存储） | — |
| `submit_review` | 754 | `forbidden`（本地没有评审存储，G08 后仍如此） | — |

## 关键决策与理由

1. **类型是纯数据，字段集合由文档对账**（D1/D2）。`tests/test_remote_types.py` 解析
   `docs/design/17-remote-protocol.md` §2 的代码块，把 camelCase 字段换成 snake_case 与 dataclass
   逐条比对。改字段名/加字段都会红——双写到文档与代码是本目录最大的漂移风险。
2. **错误分类封闭、投影有损**（D7）。7 类是 17 §3 的字面量；07 §1.3 没有远端专属码，所以投影
   非单射（`auth`/`forbidden` → `PERMISSION_DENIED`）。测试同时对账 17 §3 的句子、07 §1.3 的表
   和 `api/errors.ERROR_TEXT` 三处——任何一处单方面改都会红。G02/G04 若要补远端码，必须先改
   07 + `api/errors.py`（09 §2.2），而不是在 `APP_ERROR_CODE` 里写新字符串。
3. **cursor 绑定查询**（D8）。`pagination.resolve_offset` 是唯一入口：拿别的查询的 cursor 会
   `conflict`。原因是远端对错位 cursor 不会报错，只会**静默返回另一段窗口**——这是分页最危险的
   失败模式，所以宁可在适配器里硬失败。编码确定性也让契约测试可重复。
4. **`body` 是 property 不是字段**（D3）。17 §2 同时列 `body`/`rawBody`；两个可写字段一定会漂。
   现在存储只有 `raw_body`，`body` 恒等返回它，marker 逐字节保留（`<postel-…>` 是身份证据，
   渲染是 G05 的事）。`tests/test_reverse_checks.py` 有一条注入证明这条测试真的守得住。
5. **能力门控是硬错误**（D11）。`require_capability` 抛 `forbidden` 而不是返回 `False`：返回
   布尔的调用方迟早会忽略它，然后「什么也没发却报成功」。G04 曾用「不声明 `review` 能力」表达
   `submitReview` 未实现（U31 延后）；G08 实现后 GitHub 声明 `review` 并真的提交，本地仍不声明。
   G08 还把这条门第一次用在**读**上（`forks_read`，D5）：空页说「这个仓库没有 fork」，而本地
   仓库没有 fork 关系 —— 编造一个 0 就是这类门要防的假数据。
6. **假适配器不冒充平台**（D12）。PR 与 issue 编号各用一套命名空间（真实 GitHub 共享编号），
   这个差异写在 `fake.py` 的 docstring 里，由 G03 的真实适配器负责映射——夹具只证明 PRP 语义。
   时间戳来自固定时钟 + 每次写 +1s，两次全新实例逐字段相等，所以契约测试没有 flaky 面。
7. **本地适配器：git 是唯一事实源**（G06）。树/引用/提交都来自真实 `git` 子进程，不自己解析
   packfile；命令是字面数组、`shell=False`、5 秒超时、子进程环境剔除 `GIT_DIR` 等继承变量。
   `subprocess` 只出现在这一个文件里（G06 D1），并且子命令白名单只含**只读本地**命令——
   「无网络」「不写仓库」因此是结构性的，不是承诺。
8. **本地适配器：能力诚实而不是假数据**（G06 D11）。本地仓库没有 PR/issue/评审/评论，于是
   `list_*` 返空页、按号取返 `not_found`、三个写操作走 G01 的 `require_capability` 抛
   `forbidden`（`PERMISSION_DENIED`）。这与 17 §4「本地适配器 read + comment（本地评论存储）」
   的差异是**有意延后**的：适配器不声明 `comment`，也不假装写成功；等本地评论存储落地再补。
9. **本地适配器：ref 与 path 是受控词汇**（G06 D5/D6）。`ref` 只接受对象 id / `HEAD` / ref 名，
   `main~1` 这类 rev expression 一律 `not_found`；path 必须是仓库相对且无 `.`/`..` 段。两者都是
   `not_found`（不是 `platform`）：调用方要的是"这里没有这个对象"，不需要知道 git 的内部诊断。
10. **本地适配器的错误消息不回显环境**（G06 D12）。git 的 stderr 可能含绝对路径与本地化文案，
    所以 `platform` 消息一律是通用文本；`not_found` 只回显调用方自己给的 ref/相对路径。
    `tests/test_local_adapter.py::test_not_found_messages_do_not_contain_the_repository_root`
    把这条钉死。

## 修改须知

- **加一个适配器（Gitee/GitCode）**：不要改 `tests/conformance/checks.py`，只在
  `tests/conformance/profiles.py`（或新切片自己的测试模块）加一个 `AdapterProfile`：构造方式
  （declared + `{read}` gated）、fixture facts、`object_support`、7 类错误的可产生场景与不可产生
  原因、`expected_skips`（带理由）、`marker_idempotency`、`read_back`。runner 会强制"跳过集合 ==
  声明例外集合"，因此不能靠少写检查让新平台变绿；步骤见
  [21-prp-adapter-seam](../../design/21-prp-adapter-seam.md)。
- **改类型/字段**：先改 `docs/design/17-remote-protocol.md`（它是权威来源），再改 dataclass；
  否则 `test_doc17_type_fields_match_the_dataclasses` 会红。这是故意的：协议变更必须留文档痕迹。
- **加错误分类/操作**：分类要同时改 17 §3、`ERROR_KINDS`、`APP_ERROR_CODE`（且码必须在 07 表内）；
  操作要同时改 `RemoteAdapter`、`READ_OPS`/`WRITE_OPS`、`OP_CONTRACT`（`test_every_adapter_op_…`
  会比对 Protocol 反射结果，漏一条测试就红）和假适配器。**可选读**（空页会是假陈述的那类）另
  加进 `OPTIONAL_READ_OPS` 并给一个能力位（G08 D5），conformance 的 gating 检查会要求它先拒绝、
  后发请求。
- **别在 `remote/` 里 import `api`/`web`/`storage`/`gitops`/`domain` 或 IO 模块**：`gate-layers.py`
  的 `_PRP_LEAF_FORBIDDEN` 与 `test_remote_package_has_no_io_imports` 两道锁；G02 的真适配器是新
  模块、新裁决，不要放松这张表。
- **别把 git 子进程挪出 `remote/local.py`**：它是这个包里唯一允许起进程的文件（G06 D1），并且
  受 `tests/test_bind.py::test_git_subprocess_shell_is_disabled`（字面数组 / `shell=False` /
  timeout）与 `_ALLOWED_SUBCOMMANDS` 白名单双重约束。要在别处起 git，先改 02-layers 的裁决。
- **别放松 `_PRP_LOCAL_FORBIDDEN`**（`scripts/gate-layers.py`）：它显式禁止 socket/urllib/http
  等网络模块——G06 的「无网络」是验收项。G02 的 GitHub 适配器是新文件、新裁决，不复用这一档。
- **`frozen=True, slots=True` 的 dataclass 有个 CPython 怪点**：给**非字段名**赋值（例如
  `comment.body = ...`）会抛 `TypeError: super(type, obj): …` 而不是 `AttributeError`。测试里要
  验证不可变性就赋值一个真字段（`raw_body`），得到 `FrozenInstanceError`；别对 property 名赋值。
- 本页的 `符号表` 行号要靠人工维护（`docs` 门禁只校验「该行确实出现该符号」，不校验语义）。
  挪动上面任何符号都回来改数字——撒谎的地图比没有地图更危险。

## 测试

| 测试文件 | 守住什么 |
|---|---|
| `tests/test_remote_types.py` | 12 个类型与 17 §2 逐字段对账、3 个登记类型、7 个枚举、frozen 语义、`body`/`raw_body` 恒等 |
| `tests/test_remote_errors.py` | 7 类错误与 17 §3 对账、投影只落在 07 §1.3 的码上、`retry_after` 不变量、封闭性 |
| `tests/test_remote_pagination.py` | cursor 往返/确定性/不透明、畸形与跨查询 → `conflict`、`page_of` 五种分页状态 |
| `tests/test_remote_contract.py` | 每个操作一条契约（Protocol 反射对账）、三种写操作门控、7 类错误各一个场景、分页翻完不重不漏、marker 逐字节透传、确定性/离线、错误注入 API |
| `tests/test_local_adapter.py` | G06：真实临时仓库上的 12 个边界维度（普通/空/裸/游离/链接工作区/删除/非仓库；ref/path/cursor/二进制/非 UTF-8/超限；PATH shim 的边界审计；仓库零改动） |
| `tests/test_local_contract.py` | G06：复用 G01 的契约表（`OP_CONTRACT` 对账 + 每操作一条本地检查）、cursor 语义与假适配器同款、**故意差异**（假适配器写成功 vs 本地 `forbidden`）、可达错误种类 |
| `tests/conformance/` + `tests/test_conformance.py` | G07：**一个 runner 跑三个适配器**（fake / 本地真实仓库 / loopback GitHub 服务器）。12 项检查：能力声明、读面（缺对象时诚实空态/`not_found`）、7 类错误归一化（可产生 + 已文档化的不可产生）、cursor 查询绑定、分页不重不漏且确定性、raw body 逐字节（读写两条）、能力门控先于请求、三种写的能力诚实性、marker 幂等。**跳过契约**：实际跳过集合必须等于 profile 声明的例外集合（意外跳过/过期声明都算失败）。六个说谎适配器双（谎报发帖/改写 marker/裸异常/错种类/忽略查询 cursor/声明能力却拒绝）证明 runner 不是装饰；反向注入见 `tests/test_reverse_checks.py` 的两条 G07 行 |
| `tests/test_g08_adapter_surface.py` | G08：两个新操作的线级形状（`GET /forks` 的分页与游标、`POST /pulls/{n}/reviews` 的 event 映射与 body 逐字节）、本地的 `forbidden`（无子进程）、假适配器的确定性与回显、`REVIEW_WRITE`/`REVIEW` 同一位 |
| `tests/test_reverse_checks.py` | 三条 G01 注入（marker 归一化 / 写门控 / cursor 查询绑定）+ 五条 G06 注入（能力门控 / ref 校验 / 路径点段 / 子命令白名单 / git 环境），每条都要求指定测试变红 |
