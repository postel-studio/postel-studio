# 03 · remote — `src/postel_studio/remote/`

> Layer L0 (types/errors/pagination, pure data) + L1 (interface/fake, no IO) · 1459 lines ·
> Upstream: [module index](README.md) · Related:
> [17-remote-protocol](../../design/17-remote-protocol.md),
> [07 §1.3](../../design/07-api-contract.md), [15 §3.2](../../design/15-build-plan-70.md),
> [G01 spec](../../design/issues/G01-prp-adapter.md)

## Responsibility

The **PRP seam** (doc 17 §1): the app core only ever talks to normalised domain types and operations,
and every remote platform (GitHub today, the local adapter, future Gitee/GitCode) is an
implementation of the same interface. G01 built the seam itself — types, interface, error taxonomy,
pagination, and a deterministic fake adapter with its contract suite. It has **no caller yet**: G02
wires the first real adapter, G07 runs this contract suite against every adapter.

Nothing here does IO: no network, no filesystem, no SQLite. The contract test
`test_remote_package_has_no_io_imports` AST-scans the six files and fails on an IO import; G02
introduces network in a *new* module and re-decides the layer table, rather than loosening this one.

## Files

| File | Lines | Content |
|---|---|---|
| `__init__.py` | 112 | public surface re-exports (types, errors, pagination, interface); the fake stays in its module |
| `types.py` | 283 | the 12 doc-17 §2 types + the 3 registered extra shapes + 7 enums; frozen dataclasses, `slots` |
| `errors.py` | 139 | `RemoteErrorKind` (closed 7-kind taxonomy), `RemoteError`, and the 07 §1.3 projection |
| `pagination.py` | 135 | opaque cursor codec, query fingerprint (cursor↔query binding), `page_of` slicing |
| `adapter.py` | 185 | `RemoteAdapter` Protocol (12 read + 3 write ops), `READ_OPS`/`WRITE_OPS`, `require_capability` |
| `fake.py` | 605 | deterministic in-memory adapter + `FakeDataset.demo()`/`.empty()` fixtures + fault injection |

## 符号表（`remote/types.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `Capability` | 29 | `StrEnum`：`read` / `comment` / `pull_request` / `review`（doc 17 §2 的四个能力） | `capabilities()`、`require_capability`、页面隐藏不支持 tab（G02+） |
| `Capabilities` | 40 | `frozenset[Capability]` 类型别名 | `RepoRef.capabilities`、adapter |
| `READ_ONLY_CAPABILITIES` | 43 | `{read}`：只读适配器的最小承诺，也是 `forbidden` 场景的夹具 | 契约测试、G06 |
| `RefKind` | 46 | `branch` / `tag` | `Ref.kind` |
| `TreeEntryType` | 53 | `blob` / `tree` / `commit`（git tree entry 三类） | `TreeEntry.type` |
| `PullRequestState` | 61 | `open` / `closed`；**没有 `merged`**（17 §2 无该字段，改 17 才加） | `PullRequest.state`、列表过滤 |
| `IssueState` | 72 | `open` / `closed` | `Issue.state`、列表过滤 |
| `ReviewState` | 79 | `approved` / `changes_requested` / `commented` / `pending` / `dismissed` | `Review.state` |
| `ReviewEvent` | 89 | `approve` / `request_changes` / `comment`：`submitReview` 的入参 | `submit_review` |
| `Actor` | 98 | `platform_id` / `login` / `display_name`；身份是 `platform_id`（D5） | 所有带作者的实体 |
| `RepoRef` | 107 | 已绑定远端仓库：`id` / `owner` / `name` / `default_branch` / `private` / `capabilities` | `get_repo`、装配层 |
| `Ref` | 119 | 分支或 tag：`name` / `sha` / `kind` | `list_refs` |
| `TreeEntry` | 128 | 递归扁平树的一项：`path` / `mode` / `type` / `size` / `sha`；目录 `size=None`（D6） | `get_tree` |
| `Commit` | 144 | `sha` / `parents` / `author` / `message` / `date`（17 里叫 `Commit`，15 §3.2 的 `CommitSummary` 作废） | `list_commits` |
| `Readme` | 155 | `path` / `text`：原始 Markdown，不渲染 | `get_readme` |
| `FileContent` | 163 | `path` / `text`：17 §2 没给 `getFile` 返回类型，G01 登记（D2，Q1 可能合并进 `Readme`） | `get_file` |
| `PullRequest` | 174 | `number` / `title` / `body` / `state` / `draft` / `head` / `base` / `author` / `created_at` / `updated_at` | `list_pull_requests`、`get_pull_request`、`create_pull_request` |
| `Review` | 194 | `id` / `state` / `body` / `author` / `submitted_at` | `list_reviews`、`submit_review` |
| `Issue` | 205 | `number` / `title` / `body` / `state` / `labels` / `author` | `list_issues`、`get_issue` |
| `Comment` | 217 | `id` / `raw_body` / `author` / `created_at`：**只存一个 body 字段**，原样不渲染（D3） | `list_comments`、`post_comment` |
| `body` | 231 | property： `Comment` 的只读别名 → `raw_body`；两处恒等，不会漂 | 展示层（G05/UI） |
| `MarkerEnvelope` | 237 | `marker` / `mentions`：已序列化的 marker token，**只**供适配器重试时查找既有评论 | `post_comment`（G04/G05） |
| `CreatePullRequestInput` | 251 | `head` / `base` / `title` / `body` / `draft`：`createPullRequest` 的入参 | `create_pull_request` |
| `Page` | 265 | 泛型页：`items` / `next_cursor`（`None` = 最后一页） | 所有分页读操作 |
| `has_more` | 276 | property： `Page.next_cursor is not None` | 调用方循环 |
| `Page.empty()` | 281 | 空且最后一页，避免每个适配器各写一遍 `Page((), None)` | 适配器、测试 |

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
| `READ_OPS` | 53 | 12 个读操作名（文档顺序）；MCP tool 面与测试共用 | 契约测试、G07、G05 的 MCP server |
| `WRITE_OPS` | 69 | 3 个写操作名 | 同上 |
| `WRITE_OP_CAPABILITY` | 77 | 写操作 → 所需能力；**门控的唯一事实源**（新写操作不会漏门控） | `require_capability`、适配器 |
| `require_capability(caps, needed, *, op)` | 86 | 缺能力 → `forbidden`（D11：不返回布尔值，避免静默成功） | 三个写操作 |
| `RemoteAdapter` | 101 | PRP 接口 Protocol：12 读 + 3 写（17 §3），结构类型，假/真适配器都实现它 | 调用方（G02+）、契约测试 |
| `capabilities` | 108 | 方法： `RemoteAdapter` 实际实现的能力；**静态**，认证前也可问 | 装配层、契约测试 |

## 符号表（`remote/fake.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `BOT_ULID` | 59 | 夹具 marker 用的合法 ULID | 夹具、契约测试 |
| `ALL_CAPABILITIES` | 63 | 四个能力全开：默认夹具所以三种写操作默认可测 | 契约测试 |
| `DEMO_README` | 69 | README 夹具：fenced code 里有 marker 形状的文本（不该当 mention） | `get_readme` 测试 |
| `DEMO_BOT_BODY` | 80 | 带 bot marker + mention + fenced marker 的评论正文（原样透传的证据） | marker 透传测试 |
| `FakeFault` | 99 | 一条排队故障（kind / op / retry_after / remaining） | `plan_fault` |
| `FakeDataset` | 110 | 内存仓库：refs / 树 / 文件 / 提交 / PR / issue / 评论 / 评审 + 固定时钟 | 所有契约测试 |
| `FakeDataset.demo()` | 134 | 全能力夹具：2 分支 + 1 tag、5 提交（3 页）、2 PR、2 issue、marker 评论、1 评审 | 契约测试 |
| `FakeDataset.empty()` | 288 | 空仓库壳：无 ref / 无 PR / 无 issue，用来测空态 | 边界矩阵 |
| `FakeRemoteAdapter` | 303 | 内存 PRP 实现（D12：确定性、离线、可注入故障） | 契约测试、G06/G07 |
| `dataset` | 333 | property： `FakeRemoteAdapter` 的活夹具状态，断言写操作真的改了它 | 契约测试 |
| `plan_fault(...)` | 337 | `FakeRemoteAdapter` 排队一次故障（`op=None` = 任意操作）：产出 7 类错误 | 错误分类测试 |
| `set_capabilities(...)` | 364 | `FakeRemoteAdapter` 改能力：产出 `forbidden` | D11 测试 |
| `expire_auth()` | 368 | `FakeRemoteAdapter` 凭据失效：产出 `auth` | D7 测试 |
| `restore_auth()` | 372 | `FakeRemoteAdapter` 恢复凭据（证明 `auth` 不是永久态） | D7 测试 |
| `list_commits` | 469 | `FakeRemoteAdapter` 分页示例：夹具存最新在后，返回最新在前 | 分页测试 |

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
   布尔的调用方迟早会忽略它，然后「什么也没发却报成功」。G04 的 `submitReview`（U31 延后）
   用「不声明 `review` 能力」表达未实现，所以不会出现假成功。
6. **假适配器不冒充平台**（D12）。PR 与 issue 编号各用一套命名空间（真实 GitHub 共享编号），
   这个差异写在 `fake.py` 的 docstring 里，由 G03 的真实适配器负责映射——夹具只证明 PRP 语义。
   时间戳来自固定时钟 + 每次写 +1s，两次全新实例逐字段相等，所以契约测试没有 flaky 面。

## 修改须知

- **改类型/字段**：先改 `docs/design/17-remote-protocol.md`（它是权威来源），再改 dataclass；
  否则 `test_doc17_type_fields_match_the_dataclasses` 会红。这是故意的：协议变更必须留文档痕迹。
- **加错误分类/操作**：分类要同时改 17 §3、`ERROR_KINDS`、`APP_ERROR_CODE`（且码必须在 07 表内）；
  操作要同时改 `RemoteAdapter`、`READ_OPS`/`WRITE_OPS`、`OP_CONTRACT`（`test_every_adapter_op_…`
  会比对 Protocol 反射结果，漏一条测试就红）和假适配器。
- **别在 `remote/` 里 import `api`/`web`/`storage`/`gitops`/`domain` 或 IO 模块**：`gate-layers.py`
  的 `_PRP_LEAF_FORBIDDEN` 与 `test_remote_package_has_no_io_imports` 两道锁；G02 的真适配器是新
  模块、新裁决，不要放松这张表。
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
| `tests/test_reverse_checks.py` | 三条注入：marker 被归一化 → 透传测试红；写操作取消门控 → 门控测试红；cursor 不再绑定查询 → 跨查询测试红 |
