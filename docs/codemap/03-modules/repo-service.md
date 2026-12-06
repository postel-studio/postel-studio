# 03 · repo-service — 仓库读服务（V01）

> Layer **L3**（`repo_service.py` 编排）+ **L0**（`storage/repo_bindings.py` 持久化、
> `domain/repos.py` 纯词汇）· 1090 lines · Upstream: [module index](README.md) · Related:
> [remote](remote.md)（PRP 接口与本地适配器）, [github](github.md)（G02 服务面）,
> [storage-db](storage-db.md)（`repos` 表与 v9 迁移）, [domain](domain.md)（`Repo` 实体）,
> [17 §2–§4](../../design/17-remote-protocol.md), [18 §2.1](../../design/18-schema-v8.md),
> [19 §1/§4](../../design/19-repo-domain.md), [V01 spec](../../design/issues/V01-repo-read.md)

## Responsibility

V01 的「绑定仓库 → 列表 → 读代码」：把 **PRP 适配器**（G06 本地 / G02 GitHub）接成一个业务服务，
把结果落进 v9 的 `repos` 远端/评审列。三层各管一件事，边界按「谁允许碰什么」切（V01 D1）：

- `domain/repos.py`（L0，纯）：`remote_kind` / `review_policy` 词汇、`BoundRepo` 等类型化结果、
  `[] → 默认受保护路径` 的**读规则**。无 IO，连 `pathlib` 都不需要。
- `storage/repo_bindings.py`（L0，SQLite）：只写 doc 18 §2.1 的**八列** + 安全删行；基础身份
  （`repo_id` / `path` / `origin_url` / `origin_hash` / `default_branch` / `added_at`）仍然只由
  `RepoStore.upsert` 写——S3.5 D1 的三条 upsert 规则是「同一路径不产生第二行」的唯一实现，
  这里**不复制**它。
- `repo_service.py`（L3，无框架）：`bind` / `list` / `get` / `unbind` + 六类读 + 三个 capability
  门控写；错误统一投影到 07 §1.3 的码，**不 import `api`**（帧层由 D04 接）。
  这是 D04 RPC 和 U04 页面的唯一入口。

为什么没有复用 `api/repository.py`：那是 M3 的 L3 **handler**（参数是帧 dict、抛 `FrameError`），
同层之间不许互相 import（02-layers §3）。V01 的 service 是类型化的（吃 `Path`/枚举、抛
`RepoServiceError`），所以 `api/repository.py` 的 bind 逻辑（`_bindable_root`）没有被复制到
`repo_service.py`——「这是不是仓库」由 **G06 适配器的构造**回答，根路径由 `gitops.repo_root` /
`bare_root` 给出。两处将来由 D04 收敛（Q1）。

## Files

| File | Lines | Content |
|---|---|---|
| `domain/repos.py` | 171 | `RemoteKind` / `ReviewPolicy`、`DEFAULT_PROTECTED_PATHS`、`RepoBinding` / `BoundRepo` / `BindOutcome` / `UnbindOutcome` |
| `storage/repo_bindings.py` | 306 | `RepoBindingStore`：八列写入、`list`/`get`、拒绝式 `unbind`（依赖表由 `PRAGMA foreign_key_list` 发现） |
| `repo_service.py` | 613 | `RepoService`：bind 验证顺序、适配器选择、空仓库/缺 README 的空态、错误投影、写能力门控 |

## 符号表（`repo_service.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `RepoReadAdapter` | 105 | 服务需要的 PRP **读**操作 Protocol；`LocalGitAdapter` 与 G02 `GitHubService` 都满足 | `RepoService` 的工厂类型 |
| `_WriteSurface` | 155 | 三个 capability 门控写的 Protocol（G06 实现为 `forbidden`；G04/G08 才给 GitHub）；`submit_review` 收 `ReviewSubmission`（G08 D3） | `RepoService._write_surface` |
| `RepoServiceError` | 179 | 类型化失败：`code` / `message` / `field` / `retryable` / `kind` | D04 的帧映射、测试 |
| `_default_github_adapter` | 225 | 生产 GitHub 工厂：`open_github_service`（G02，凭据/状态根在调用时才读） | `RepoService.__init__` |
| `RepoService` | 332 | 服务类；构造函数注入 `RepoBindingStore` + 两个适配器工厂 + `clock` | D04、U04、测试 |
| `bind()` | 353 | 显式 `remote_kind` 绑定：本地/GitHub 先验证后落库，幂等返回 `reused` | D04 `repo.bind` |
| `unbind()` | 503 | 只删行；子表有引用 → `WORKTREE_CONFLICT` | D04 `repo.unbind` |
| `branches()` | 520 | `listRefs`（分支 + 标签） | U04 Code 页 |
| `commits()` | 758 | `listCommits` + G01 cursor（空仓库 → 空页） | U04 Code 页 |
| `forks()` | 790 | G08 的**可选读** `listForks` + G01 cursor（能力由帧判，见 D1）；适配器仍然自己 `require_capability` | U04-S44 Forks 页 |
| `_local_root()` | 867 | G06 适配器验证 + S3 D2 根校正（子目录 → 根、裸仓库返回自身） | `bind` |
| `_repo_entity()` | 885 | `Repo` 实体：`repo_id(str(root))`、origin、本地 HEAD 分支、`added_at` | `bind` |
| `_github_binding()` | 897 | `normalize_origin` 取 owner/name → `get_repo()` 验证 → `RepoBinding` | `bind` |
| `_reader()` | 920 | 按**存储的** `remote_kind` 选适配器（D2；绝不从 URL 猜） | 所有读/写 |
| `_write_surface()` | 930 | `require_capability` → 转发；能力未声明时 `forbidden` 在任何请求之前（G06 本地全拒；G04/G08 之后 GitHub 的 comment/PR/review 放行） | 三个写方法 |
| `_read_adapter()` | 951 | 本地绑定先 `gitops.is_usable_repo`（删掉/移走 → `REPO_NOT_BOUND`） | 所有读 |
| `_missing_ref()` | 966 | `not_found` 分类：空仓库 → 空态；ref 存在 → 数据缺失；ref 不存在 → `BAD_REF` | 树/README/文件/提交 |
| `BAD_CWD` … `INTERNAL` | 74-85 | 本模块**可能**发出的 07 §1.3 码（不加新码）；`_MESSAGES` 给常量文案 | D04（原样填 `error.code`）、`tests/test_repo_service.py::test_every_service_error_code_is_in_the_07_contract` |
| `list()` / `get()` | 445 / 452 | 已绑定列表 / 单条（缺失 → `REPO_NOT_BOUND`） | D04 `repo.list/get` |
| `tree()` / `readme()` / `file()` | 529 / 543 / 556 | 递归扁平树、根 README（`None` 空态）、按 ref 读文本 | U04 Code 页 |
| `pull_requests()` / `issues()` | 774 / 807 | PR/issue 页；本地仓库诚实空页（G06 D11） | U04 PR/Issues 页 |
| `post_comment()` / `create_pull_request()` / `submit_review()` | 822 / 833 / 847 | 写操作：先过 `require_capability`（G01 的事实源）再转发，绝不自己判能力；`submit_review` 保留 `(number, event, body)` 的**应用面**签名、在接缝处装 `ReviewSubmission`（G08 D3） | D04/U04/U31；GitHub 的三个写口 G04/G08 都已实现 |
| `_bind_error()` / `_adapter_error()` | 992 / 1004 | PRP 7 类错误 → 07 §1.3 码的**唯一**投影点；cursor `conflict` → `INVALID_PARAMS` | 全部错误路径 |

## 符号表（`storage/repo_bindings.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `REMOTE_COLUMNS` | 41 | doc 18 §2.1 的八列，读回顺序的唯一来源 | 本文件的 SELECT/UPDATE |
| `_SURVIVES_PARENT` | 57 | `unbind` 时允许存活的 FK 动作（只有 `SET NULL`，即 `bots.origin_repo_id`） | `_dependent_columns` |
| `RepoBindingError` | 60 | 「库里那行不可信」（枚举值坏 / 缺行）；service 映射为 `INTERNAL` | `RepoService` |
| `RepoBindingStore` | 105 | 八列 + 删行的 store；自开第二条连接（与 `RepoStore` 同一 DB 文件） | `RepoService`、测试 |
| `bind()` | 145 | `RepoStore.upsert`（基础身份）→ 单事务 UPDATE 八列；返回 `(BoundRepo, reused)`；未显式给的 `review_policy`/受保护路径沿用旧值 | `RepoService.bind` |
| `unbind()` | 199 | 先查引用方表 → 有引用返回 `UnbindOutcome(blocked_by=…)`；否则 DELETE | `RepoService.unbind` |
| `_dependent_columns()` | 271 | 从 `sqlite_master` + `PRAGMA foreign_key_list` **发现**引用 `repos` 的表（未来加 FK 不会把 unbind 变成崩溃或静默删数据） | `_blocking_tables` |
| `list()` / `get()` | 216 / 227 | `RepoStore` 读基础行 + 一次 SELECT 八列后合并 | `RepoService` |

## 符号表（`domain/repos.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `RemoteKind` | 25 | `local` / `github`（v9 CHECK 的词汇） | storage / service / 测试 |
| `ReviewPolicy` | 33 | `auto` / `assisted` / `manual`（doc 19 §4） | storage / service |
| `DEFAULT_PROTECTED_PATHS` | 43 | doc 19 §4 的默认受保护路径（顺序保留） | `resolve_protected_paths`、测试 |
| `resolve_protected_paths()` | 59 | `[]` / `NULL` / 坏 JSON → 默认列表（fail-safe：宁可多保护） | storage 读路径 |
| `encode_protected_paths()` | 79 | 写回时的 `'[]'` 哨兵语义（「未自定义」） | storage `bind` |
| `BoundRepo` | 101 | 实体 + 绑定 + 评审配置；`default_ref` 决定读的默认 ref（D4） | service / D04 / U04 |
| `BindOutcome` / `UnbindOutcome` | 155 / 163 | 类型化结果（`reused` / `removed` / `blocked_by`） | service / D04 |

## D04 追加的两个方法

D04 的 `repo.get/tree/readme/commits/update/unbind` 与 `remote.pr.*` 消费这个服务。为了让
`remote.pr.get` 只做**一次** PRP 调用（而不是翻页找），`RepoService` 加了
`get_pull_request(repo_id, number)`；`repo.update` 需要写 v9 的 policy/protected paths，加了
`update(repo_id, *, review_policy=None, protected_paths=None)`（只写显式给的值，rebind 不重置）。
两个方法都是加法，`tests/test_repo_service.py` 的老用例不受影响。

## 为什么这么写（被推翻的方案）

- **没把八列塞进 `_COLUMNS` / `RepoStore`**：D04a 正在改 `storage/`，而且 `RepoStore` 是
  M3 的冻结面（`api/repository.py`/doctor 直接依赖）。V01 用新 store 包住它，基础身份仍只有
  一个写入者——代价是一次 bind 是两条语句（先 upsert 后 UPDATE），中间崩溃会留下 v9 默认值
  `remote_kind='local'`，重试同一次 bind 即可修复（spec §10「未验证」）。
- **没有 service 级缓存**（V01 D11）：G02 适配器自带 per-instance ETag 缓存；服务层再加一层
  就多一个过期面。每次操作新建适配器 → 重绑后不可能读到上一个绑定的数据（这是本刀的硬约束）。
- **没有替 G04 判写能力**：本服务只调用 `require_capability`（适配器自己声明的事实源）再转发。
  G04/G08 合并后 GitHub 的 `comment`/`pull_request`/`review` 都真的发请求，本地适配器仍然全拒——
  service 一行能力表都没有，所以 G04 换实现时这里不需要改。
- **没有把「是不是仓库」的 5 条规则抄进来**：`_bindable_root` 在 `api/repository.py`（L3 handler），
  同层不许 import；直接让 G06 适配器回答「这是不是仓库」，根由 `gitops.repo_root`/`bare_root`
  给出。T25/T29/T31 的判定因此只有一份（在 G06），V01 不产生第二份。
- **unbind 不删子行**：`threads` / `worktrees` / `workstreams` / `submissions` /
  `remote_comment_refs` 都是用户数据；删父行会撞 FK 或级联删数据。所以先发现引用方表并拒绝，
  返回 `WORKTREE_CONFLICT`（07 没有 `REPO_IN_USE`，09 §2.2 不许造新码）。

## 改哪里、连带查什么

| 想改 | 必须一并改/查 |
|---|---|
| 加一个读操作（如 `get_pull_request`） | `RepoReadAdapter` Protocol + service 方法 + 错误投影测试；U04 的页面；D04 的方法表 |
| 改空仓库 / 缺 README 的语义 | `_missing_ref` + 三个空态测试 + V01 spec D7；U04 的空态文案 |
| 改 `remote_kind` 的选法 | `_reader`（**读路径**）+ `_github_binding`（**写路径**）+ 反向注入 V01 #2/#3；绝不能从 URL 猜 |
| 加/改 `repos` 远端列 | `REMOTE_COLUMNS` + `_merge`/`_repo_binding` + `docs/codemap/03-modules/storage-db.md`（D02 的列）+ V01 spec §3 |
| 改 unbind 行为 | `_dependent_columns`（FK 发现）+ `_row` 测试 + doc 18 §2.1/§3.2 FK + 05 §4 的「永不删用户文件」 |
| 接 RPC（D04） | 帧参数里加 `remoteKind`（07 §2.2 目前只有 `path`，V01 Q1）；`RepoServiceError.code` 原样作 `error.code`；`retryable`/`kind` 供文案层 |

## 陷阱

- **`RepoBindingStore` 有两条连接**（自己的 + `RepoStore` 的）：同一 SQLite 文件、WAL，测/生产
  都能看到对方已提交的数据；但**不要**在同一把锁里再调 `RepoStore` 的公开方法之外的东西。
  `bind()` 先 `_stored_by_path`（自己的连接）再 `RepoStore.upsert`（另一条连接）——顺序不能
  反过来，否则「reused」判断会读到刚写进去的行。
- **`_stored_by_path` 里的假 `Repo`**（`repo_id=""`）只是为了让 `BoundRepo` 可构造；它的
  `repo` 字段**不许**被返回给调用方（`bind` 用 upsert 返回的真 `Repo` 合并）。
- **`unbind` 的引用表是发现出来的**：有人给 `repos` 加了 `ON DELETE CASCADE` 的 FK，本模块会
  把它当「不能删」而拒绝（`_SURVIVES_PARENT` 只放 `SET NULL`）。要放行必须显式改这个常量并说明
  为什么删子行是安全的。
- **本地读的 `is_usable_repo` 用 `.git`/裸仓库判定**，不是 `git rev-parse`（T25）：父目录恰好是
  仓库时后者会误判「还活着」。V01 只是复用 gitops 的这道判定，别换成别的。
- **`RepoServiceError.message` 是常量文案**：`detail` 只允许贴表名这类静态文本。用户路径 / ref /
  平台 body 一律不进 message（05 §4.2；D04 只按 `code` 渲染文案）。
