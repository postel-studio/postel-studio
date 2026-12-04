# 03 · github — `src/postel_studio/remote/github/`

> Layer L0/L1/L2 (transport / OAuth / adapter / account / retry / service) · 3531 lines · Upstream:
> [module index](README.md) · Related:
> [remote](remote.md)（G01 的 PRP seam）, [17 §4/§6/§8](../../design/17-remote-protocol.md),
> [14 标记契约](../../design/14-agent-comment-markers.md), [G02 spec](../../design/issues/G02-github-auth-read.md),
> [G04 spec](../../design/issues/G04-github-write.md), [security](security.md)

## Responsibility

G02 + G04 的 GitHub 侧：把 GitHub REST/OAuth 归一化成 G01 冻结的 PRP，把 token 的生命周期收在
vault + 本目录里，并真正**写**回远端（评论 / PR）。分工是**按「谁允许碰什么」切**的（D1），不是按
文件大小：

- `transport.py`：**唯一**碰 `urllib`/`socket` 的模块。4xx/5xx 是 `HttpResponse`（不是异常），
  只有「没有应答」才是 `TransportError`——「没有应答」包括 URL 不合法（C08 D4：`InvalidURL`
  是 `HTTPException` 不是 `OSError`，它自己的消息会引用 authority，所以必须被翻译成类名）。
- `errors.py`：GitHub HTTP 状态 → 7 类 `RemoteErrorKind` 的**唯一**映射（adapter 与 OAuth 共用），
  含 `retry_after` 推导与边界脱敏。
- `adapter.py`：`RemoteAdapter` 的**读**实现（13 个操作，含可选读 `list_forks`；`GitHubReadAdapter`，诚实能力 `{read}`），
  以及 G04 的**写**子类 `GitHubAdapter(GitHubReadAdapter)`（`comment` + `pull_request`）。它自己
  **不** import 网络；`Transport` 由外部注入，所以可以在没有 socket 的测试里跑
  （`test_adapter_module_has_no_network_imports`）。
- `retry.py`：G04 的写面重试/限流策略（`RetryPolicy`）——纯算术，不碰时钟/IO/网络；adapter 注入
  `sleep` 与 `rand`，于是「等多久、等几次」在没有 socket、不睡眠的测试里被逐条断言。
- `oauth.py`：PKCE + loopback 回调服务器 + device flow + token exchange/refresh + `GET /user` 校验。
- `account.py`：**不含 token** 的账户状态 JSON（D03 落地 remote 表之前的临时落点，D7）。
- `service.py`：`GitHubService` —— 后续 WS/UI 切片唯一要调的门面：状态、连接、断开、13 个读操作、
  2 个写操作，以及「401 刷新一次再重放一次」。

边界（G02 D8 + G04 D1/D2 + G08 D4）：`GitHubReadAdapter` 仍是**只读**实现，`capabilities()` 诚实返回
`{read}`；`GitHubAdapter` 返回平台事实 `{read, comment, pull_request, review, forks_read}`——G08
实现了评审写与 fork 读，U31 的例外因此消失。
写操作在**任何请求发出之前**先 `require_capability`——包括在 marker 查重之前，所以「没有能力」
= 假服务器一个请求都收不到，不存在「返回 200 但什么也没做」。

写面的三条硬约束（G04）：

- **body 逐字节**：评论正文原样进 JSON 的 `body` 字段，不 strip、不折叠换行、不渲染、不插 `@`；
  doc 14 的 `<postel-b-…>` / `<postel-m-…>` 因此原样到达 GitHub。
- **按 attempt 幂等**：真正的键是正文自己的 **attempt 级** bot 前缀（V08，doc 14 §2.1：
  `<postel-b-ULID-ATTEMPT>`），由 `idempotency_prefix(body, marker)` 取出——调用方若只给了
  Bot-only 的 `MarkerEnvelope.marker`，`-ATTEMPT` 段仍然进键，所以同一 Bot 的**新**评论不会被
  上一条挡住。POST 之前先查、丢应答之后再查；同一次尝试重试只有 1 个 POST。用**子串**会误伤：
  别人在代码围栏里引用我们的 marker 不该让我们放弃发帖（06 T57/T105）。
- **前缀匹配还不够：还要是我们写的**（Q02 G1）。V08 之后键是 attempt 级，但 marker 本身仍就
  在每条评论的 raw body 里——**公开、可复制**：陌生人可以照抄**当前**这次尝试的前缀。只按前缀认「已经发过」时，
  第三方抢先发一条以我们 marker 开头的话：我们的评论被抑制，而他那条被当成我们的结果**返回**；
  调用方若拿这个 id 写 `remote_comment_refs.trusted = 1`（doc 14 §4 说那条记录才是证明），他的
  正文就会被当成我们的话来渲染——即冒名。所以 `_find_comment_by_marker` 现在还要求作者是
  `expected_author`（`GitHubService.adapter()` 传已连接账号的 login）；**没有账号名就一个都不匹配**
  （失败即收紧：宁可重发，不可把身份让给陌生人；丢了应答又没有账号名时直接 `network`，见 06 T104）。
- **限流是预算**：429/次限流的 `Retry-After` 有界重试 + 正抖动；超过 `max_delay` 立刻
  `rate_limited`；非幂等的 PR 创建在传输失败时**绝不**重试（`network` + 「可能已创建」）。

读面的缓存不变量（C02 D1）：ETag 缓存只能替**一页的 body** 作证，不能替「列表到此结束」作证。
分页读（`_json(..., paginated=True)`）对「缓存里没有 `rel="next"` 的页」**不发 `If-None-Match`**，
用一次 200 拿活的 `Link`；缓存里**有** next 的页继续走 304 复用 body（跟上它只可能多读、不可能少读）。
原因：评论是 oldest-first，追加不改第一页 body，而 GitHub 的 304 **不带 `Link`**，光凭 304 无法证明
列表结束（06 T63）。代价：重复读未变化的线程会重拉它的最后一页——这是能发现追加的最小代价。

## Files

| File | Lines | Content |
|---|---|---|
| `__init__.py` | 179 | 公开面 re-exports（transport / errors / adapter / retry / oauth / account / service） |
| `transport.py` | 207 | `HttpResponse`、`Transport` Protocol、`UrllibTransport`、`build_url` |
| `errors.py` | 150 | 状态 → 7 类错误、`retry_after`、错误体脱敏 |
| `adapter.py` | 1045 | `GitHubReadAdapter`（12 读 + 分页/ETag）+ `GitHubAdapter`（2 写 + 幂等/重试 + 作者校验） |
| `retry.py` | 109 | `RetryPolicy`：有界次数、`Retry-After`、加性抖动、指数退避（纯算术） |
| `oauth.py` | 674 | PKCE、loopback callback、device flow、token exchange/refresh、`GET /user` |
| `account.py` | 215 | 三态账户状态（token-free JSON，原子 0600） |
| `service.py` | 735 | `GitHubService` / `OAuthFlow` / `DeviceFlowHandle` / 默认工厂（`adapter()` 传 `expected_author`） |

## 符号表（`remote/github/transport.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `DEFAULT_TIMEOUT_SECONDS` | 32 | 单请求 15s；超时 = `network` | `UrllibTransport`、`service` |
| `DEFAULT_API_VERSION` | 38 | `X-GitHub-Api-Version` 固定值 | adapter、OAuth 的 `GET /user` |
| `HttpResponse` | 42 | status / headers / body；4xx/5xx 也走这里 | `errors.raise_for_response`、adapter |
| `TransportError` | 54 | **一切**没拿到应答的情形（超时/连接失败/URL 不合法，C08 D4）；`timed_out` 是唯一区分 | adapter 的重试、OAuth、写面重试决策 |
| `build_url(base, path, params)` | 87 | 纯字符串：拼 base + percent-encode path + query；让 adapter 不必 import `urllib` | adapter、`service` 的测试 |
| `Transport` | 102 | 注入 seam（`request(method, url, *, params, headers, body, timeout)`） | adapter、OAuth、测试 |
| `UrllibTransport` | 130 | 生产实现：stdlib `urllib`，重定向交给 urllib；**所有**应答前失败都变成 `TransportError`，消息里只有异常类名（不含 URL / userinfo，C08 D4） | `open_github_service` |

## 符号表（`remote/github/errors.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `error(kind, message, *, op, retry_after)` | 37 | 构造已脱敏的 `RemoteError`；`rate_limited` 一定带正数 `retry_after` | adapter、OAuth、写面 |
| `malformed(op, detail)` | 57 | 文档形状不符 → `platform` | adapter、OAuth |
| `error_message(response)` | 62 | 从错误体取 `message` 并脱敏（不含 header/URL） | `raise_for_response` |
| `is_rate_limited(status, headers, message)` | 78 | 429 / 403 主限流（remaining=0）/ 403 次限流（Retry-After）/ message 含 rate limit | `raise_for_response` |
| `retry_after(headers, now)` | 91 | `Retry-After`（秒或 HTTP-date）→ `X-RateLimit-Reset` → 60s，最小 1s | `raise_for_response` |
| `raise_for_response(op, response, *, now)` | 110 | 非 2xx/304 → 对应的 7 类错误（401/403/404/409/422/429/5xx） | adapter `_checked`、OAuth `_post`/`_get` |

## 符号表（`remote/github/adapter.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `DEFAULT_API_BASE` | 89 | `https://api.github.com`；测试注入 loopback base | `GitHubService.adapter` |
| `DEFAULT_PAGE_SIZE` | 92 | `per_page=100`（GitHub 上限） | adapter、service |
| `DEFAULT_MAX_PAGES` | 97 | 无 cursor 操作内部翻页上限 30 页；超出是 `platform`，**不是**静默截断 | adapter |
| `ETAG_CACHE_ENTRIES` | 100 | ETag cache 上限 64（插入序淘汰），长会话不无限增长 | adapter |
| `_REVIEW_EVENTS` | 103 | PRP 的 `ReviewEvent` → GitHub 的 `APPROVE`/`REQUEST_CHANGES`/`COMMENT`（G08 D7） | `submit_review` |
| `GITHUB_PLATFORM_CAPABILITIES` | 111 | 17 §4/§4.3 的平台事实 `{read, comment, pull_request, review, forks_read}`（G08 起含评审写与 fork 读） | `GitHubAdapter`、service、测试 |
| `GITHUB_READ_CAPABILITIES` | 123 | 只读适配器实际实现的 `{read}`（G02 D8；G04 不改它） | `GitHubReadAdapter`、测试 |
| `_comment_from(payload, *, op)` | 213 | 评论 payload → `Comment`（读列表与创建响应用同一个映射，避免读/写对「评论是什么」分歧） | `list_comments`、`post_comment` |
| `GitHubReadAdapter` | 235 | 13 个读操作 + 3 个未实现的写（`forbidden`）+ 分页/缓存/映射 | G02 的测试、G07 conformance |
| `capabilities()` | 275 | 只读实现的诚实集合（G02 #3 反向注入就打在它的返回值上） | 调用方、测试 |
| `get_repo()` | 280 | `/repos/{o}/{n}` → `RepoRef`（`id` = `full_name`，能力 = **本实例**的 `capabilities()`） | `repo.*` 视图（V01） |
| `list_refs()` | 293 | `/branches` + `/tags`（各自内部翻完）→ `Ref`（branch/tag） | V01 分支列表 |
| `get_tree(ref)` | 319 | `/git/trees/{ref}?recursive=1` → 递归扁平 `TreeEntry`；`truncated` = `platform` | V01 代码页 |
| `get_file(ref, path)` | 354 | `/contents/{path}` base64 严格 UTF-8；大文件走 `/git/blobs/{sha}` | V01 文件视图 |
| `get_readme(ref)` | 371 | `/readme` → `Readme(path, text)`；无 README = `not_found` | V01 |
| `list_commits(ref, page)` | 384 | `/commits?sha=`；GitHub 时间戳归一化成 `YYYY-MM-DDTHH:MM:SSZ`（G01 D4） | V01 提交列表 |
| `list_pull_requests(state, page)` | 403 | `/pulls?state=&sort=created&direction=desc`；`None` = all | G03/UI |
| `get_pull_request(number)` | 427 | `/pulls/{n}`；fork head 用 `head.label`（`owner:branch`），同仓用 `head.ref` | G03 |
| `list_comments(number)` | 433 | `/issues/{n}/comments`（PR 会话评论，17 §4）；body 逐字节 | G03/G05、写面查重 |
| `list_issues(state, page)` | 439 | `/issues` 并**过滤掉 PR**（GitHub 共享编号）；分页 offset 按 raw 页前进 | G03 |
| `get_issue(number)` | 472 | `/issues/{n}`；PR 编号 → `not_found`（共享编号映射） | G03 |
| `list_reviews(number)` | 485 | `/pulls/{n}/reviews`；5 种 state 映射，未知 state = `platform` | G03 |
| `list_forks(page)` | 491 | `GET /forks`：可选读，先过 `forks_read`；`Link` 决定下一页，载荷压成 `ForkSummary`（G08 D1/D2） | U04-S44、测试 |
| `_json(op, method, path, ...)` | 699 | 唯一的 HTTP/状态/cache 路径；`paginated=True` 时「这是最后一页」不取自缓存（C02 D1，见 06 T63） | 全部读操作 |
| `_JSON_CONTENT_TYPE` | 857 | 写请求的 `Content-Type: application/json`（`_headers` 只带 auth/version/UA） | `_send_write` |
| `GitHubAdapter` | 860 | 写面实现：`capabilities()` 返回平台集合；`post_comment` / `create_pull_request` 幂等/限流逻辑；`expected_author`（Q02 G1：marker 查重还要核对作者）；`submit_review`（G08：event 映射 + body 逐字节 + 无幂等键所以不自动重试） | service、测试、G07 |
| `capabilities()` | 927 | 有效能力（`{read, comment, pull_request, review, forks_read}`；构造时可注入更小集合用于证明门控） | service、测试 |
| `post_comment(number, body, marker_envelope)` | 932 | 能力门 → attempt 前缀查询（V08）→ `POST /issues/{n}/comments`；429 有界等、丢应答后查重再试 | service |
| `create_pull_request(params)` | 992 | 先校验 head/base/title → `POST /pulls`；422/409 → `conflict`；丢应答 = `network` 不重试 | service |
| `_send_write(op, path, payload)` | 1078 | 一次 JSON POST：只归一化 HTTP 状态；传输失败**留给调用方**决定重试 | 两个写操作 |
| `_find_comment_by_marker(number, marker)` | 1101 | 找 `raw_body` **以 attempt 前缀开头**、**且作者是我们**的评论（V08 的 attempt 键；围栏里的 marker 不算；Q02 G1 的作者校验） | `post_comment` |
| `_validate_pull_request(params)` | 1132 | 空 head/base/title、`head == base` → `conflict`，请求前拒绝 | `create_pull_request` |
| `post_comment` / `create_pull_request` / `submit_review` | 501–528 | 只读类里的三个写口：先 `require_capability` → `forbidden`，**不发出请求**（G04/G08 在子类实现） | 契约测试 |

## 符号表（`remote/github/retry.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `MAX_ATTEMPTS` | 30 | 写操作最多 3 次尝试（原始 + 2 次重试） | `RetryPolicy` |
| `BASE_DELAY_SECONDS` | 33 | 网络退避首档 1s（指数：1s / 2s / 4s…） | `RetryPolicy` |
| `MAX_DELAY_SECONDS` | 36 | 单次等待上限 30s；`Retry-After` 超过它就是「超预算」 | `RetryPolicy`、adapter |
| `JITTER_FRACTION` | 39 | 加性抖动 25%（`delay * jitter * rand()`），绝不缩短服务器要求的等待 | `RetryPolicy` |
| `RetryPolicy` | 43 | 冻结 + 校验的重试策略（次数/退避/上限/抖动） | `GitHubAdapter`、service |
| `exhausted(attempt)` | 65 | 1-based 尝试是否已用完（第 3 次即最后一次） | `GitHubAdapter` |
| `rate_limit_delay(retry_after, *, rand)` | 69 | 限流等待；`Retry-After > max_delay` → `None`（立即抛 `rate_limited`） | `GitHubAdapter` |
| `network_delay(attempt, *, rand)` | 90 | 幂等写传输失败的指数退避（有上限 + 正抖动） | `GitHubAdapter` |

## 符号表（`remote/github/oauth.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `CALLBACK_PATH` | 59 | `/oauth/github/callback`（17 §6 冻结的 loopback 路径） | `LoopbackCallback`、测试 |
| `DEFAULT_SCOPES` | 66 | `("repo",)`：私+公仓库，无 org/admin scope | service |
| `DEVICE_GRANT` | 69 | device flow 的 grant type | `DeviceFlow` |
| `OAuthEndpoints` | 85 | authorize/token/device/api 四个 base URL（测试全部指向 loopback） | service、测试 |
| `TokenSet` | 95 | access/refresh/scope/expires_at；凭据字段 `repr=False`，不进 traceback | 各流程 |
| `PKCEPair` | 106 | verifier（不 repr）+ S256 challenge | `new_pkce_pair`、`OAuthFlow` |
| `GitHubIdentity` | 114 | `GET /user` 结果（无 token） | `validate_token`、service |
| `DeviceAuthorization` | 124 | device_code/user_code/verification_uri/interval | `request_device_code` |
| `new_pkce_pair()` | 137 | 64 随机字节 verifier + `base64url(sha256)` challenge | `OAuthFlow` |
| `new_state()` | 145 | 32 随机字节 anti-CSRF state | `OAuthFlow` |
| `resolve_client_id(...)` | 150 | 显式 → env → bundled → `auth` 错误（消息给两条出路） | `begin_oauth`/`begin_device_flow` |
| `build_authorize_url(...)` | 172 | 只放 challenge（不放 verifier）的授权 URL | `OAuthFlow` |
| `token_set_from_payload(...)` | 208 | token 响应解析；OAuth `error` → `auth` | exchange/refresh/device |
| `exchange_code(...)` | 289 | 授权码 + PKCE verifier → `TokenSet` | `OAuthFlow.complete` |
| `refresh_tokens(...)` | 315 | refresh grant；GitHub 轮换 refresh token 时一并返回 | `GitHubService._refresh` |
| `validate_token(...)` | 338 | `GET /user` 校验 + `X-OAuth-Scopes`；**存任何东西之前**的唯一门 | PAT/OAuth/device 三条路 |
| `request_device_code(...)` | 373 | device flow 第一步 | `begin_device_flow` |
| `LoopbackCallback` | 414 | 一次性 loopback HTTP server：只在 127.0.0.1、精确路径、state 单次比对、响应页不回显 code | `OAuthFlow` |
| `DeviceFlow` | 568 | 轮询 device token：pending / slow_down(+5s) / expired / denied / 成功；sleep/clock 注入 | `DeviceFlowHandle` |
| `CLIENT_ID_ENV` / `BUNDLED_CLIENT_ID` | 62 | 用户覆盖环境变量；G02 的 bundled id 是 `None`（U30） | `resolve_client_id` |

## 符号表（`remote/github/account.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `AccountStoreError` | 36 | 账户文件损坏/版本不符：**不静默重置** | `service.status` |
| `AccountState` | 40 | 三态：`disconnected` / `connected` / `needs_reauth`（不发明第四态） | UI 切片 |
| `AuthKind` | 48 | `oauth` / `pat` | 账户状态 |
| `GitHubAccount` | 56 | token-free 元数据：login/平台 id/scopes/auth_kind/连接时间/过期/client_id | `AccountStore`、`AccountStatus` |
| `AccountStatus` | 127 | `state` + account + detail；**没有 token 字段**（D7/D10） | `service.status()`、后续 UI |
| `AccountStore` | 155 | 原子写 + 0600 的账户 JSON（`<state_root>/github/account.json`） | `service`、默认工厂 |

## 符号表（`remote/github/service.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `TOKEN_REFRESH_SKEW_SECONDS` | 107 | 提前 60s 刷新，避免 token 在飞行中过期 | `status` / `_refresh` |
| `GitCredential` | 113 | **V06**：一次请求用的 token 的 git 子进程环境（`GIT_CONFIG_*` 三元组）+ `source`；`repr` 不打印值 | `sync_service` 经 `GitHubCredentials` |
| `GitCredential` | 113 | 进行中的浏览器流程：`authorize_url` + `complete()`（成功/失败都会关掉 loopback） | 后续 WS/UI |
| `OAuthFlow` | 130 | 进行中的 device flow：`user_code` / `verification_uri` / `wait()` | 后续 WS/UI |
| `DeviceFlowHandle` | 192 | 状态/连接/断开/12 读/2 写 + 401 刷新重放 + 边界脱敏 | 后续 WS/UI 切片（D04/V01） |
| `GitHubService` | 223 | 三态；vault/账户文件损坏 → `needs_reauth` + detail，不假装已连接 | UI 设置页 |
| `status()` | 262 | 有效能力集合（G04 D6）：UI 可以据此隐藏不能做的动作 | UI 设置页/仓库页 |
| `capabilities()` | 289 | 校验 → vault → 账户文件 → connected；坏 token = `auth`、不落任何东西 | 设置页 |
| `connect_with_pat(token)` | 299 | 两条 OAuth 入口（client id 可覆盖，U30） | 设置页 |
| `disconnect()` | 392 | 近过期/到期时刷新；失败 → `needs_reauth` + 擦 token | 读操作、status |
| `refresh_if_needed()` | 406 | 评论写入口：走 `_call`，与读一样「401 刷新一次 + 重放一次」 | 后续 WS/UI（U03） |
| `git_credential(config_key)` | 469 | PR 写入口：同上；422/409 → `conflict` | 后续 WS/UI（V06） |
| `post_comment(number, body, marker_envelope)` | 589 | 构造 `GitHubAdapter`（refresh-aware token provider + 注入的 retry/sleep） | 读/写操作 |
| `create_pull_request(params)` | 595 | 读与写共用的 401 刷新 + 一次重放；第二次 401 → `needs_reauth` | 全部 14 个 PRP 操作 |
| `adapter()` | 606 | 默认工厂：唯一读 `storage.paths.state_root()` 的地方（D1/D7） | 将来的 `api/app.py` 装配 |
| `ACCESS_TOKEN_NAME` / `REFRESH_TOKEN_NAME` | 97 | vault 里的固定条目名（D4） | service、测试 |
| `VAULT_DIR` / `GITHUB_DIR` | 101 | 状态根下的目录名（只有默认工厂读 `storage.paths`） | `open_github_service` |
| `begin_oauth(...)` / `begin_device_flow(...)` | 330/364 | 擦 token + 清账户状态（远端吊销不做：public client 无 secret，见 spec §2） | 设置页 |

## 关键决策与理由

1. **网络只在两个文件**（D1）。`transport.py` 是 URL/HTTP 唯一事实源；`oauth.py` 额外有 loopback
   `http.server`。`adapter.py` 只拿注入的 `Transport`，`service.py` 连 `urllib` 都不 import——这让
   「哪一行可能把 token 发出去」是一个可枚举的小集合。`gate-layers.py` 的
   `_GITHUB_LEAF_FORBIDDEN` / `_GITHUB_RETRY_FORBIDDEN` / `_GITHUB_NETWORK_FORBIDDEN` /
   `_GITHUB_SERVICE_FORBIDDEN` 是机械检查。
2. **4xx/5xx 是响应，不是异常**（D9）。`urllib` 的 `HTTPError` 本身是 response；transport 把它
   展开成 `HttpResponse`，adapter 才能按状态分 401/403-rights/403-limit/404/409/422/429/5xx。
   真正的「没有应答」才抛 `TransportError`（`network`），只对幂等 GET 重试一次。
   C08 D4：`urllib.request.Request(...)` 的构造也在 `try` 里，`HTTPException` 与 `ValueError`
   一起被翻译——否则畸形 URL 会以 stdlib 异常逃出去，且 `InvalidURL` 的原文带着 userinfo。
3. **adapter 不碰 vault**（D1/D5）。它从 `token_provider` 拿 token，因此无法持久化任何东西；刷新
   与 401 重放属于 `service._call`。这也让 adapter 的测试不需要临时状态根。
4. **401 刷新一次 + 重放一次**（17 §6）。第二次仍失败/没有 refresh token → 擦 token +
   `needs_reauth`。绝不无限重试；`platform` 永不自动重试（G01 D7）。写操作复用同一条规则：401
   意味着 GitHub **没有执行**这次调用，重放不会重复写。
5. **分页 offset 按「raw 平台条目」前进**（D9，见 06 T53）。`list_issues` 在翻页**之后**过滤 PR；
   若按过滤后的数量前进，下一页会重复同一页。`_page(..., advanced=len(raw_items))` 是这条修复。
6. **能力诚实**（G02 D8 / G04 D1 / G08 D4）。只读类 `capabilities()` 返回 `{read}`；写子类返回平台集合
   `{read, comment, pull_request, review, forks_read}`（G08 之后没有例外）。写操作第一条语句就是
   `require_capability`，测试断言此时 fake server **一个请求都没收到**（连 marker 查重都没有）。
   反向注入把能力门去掉 → 那条测试必须红（09 §2.1）。
7. **账户状态先落 JSON**（D7）。D03 才拥有 remote 表；G02 不碰 `storage/db.py`（schema v8 冻结）。
   损坏的账户文件报 `needs_reauth` + detail，而不是静默退出登录——「莫名其妙被登出」无法解释。
8. **大文件走 Git blob API 而不是 `download_url`**（D9）。contents API 对 >1 MiB 文件不给内联
   content；用同一 host 的 `/git/blobs/{sha}` 而不是从响应体里取 URL，避免把 token 发给一个由
   response 决定的 host。
9. **body 是身份证据**（G04 D3）。评论正文原样发送：任何 strip/换行折叠/Markdown 渲染/插入 `@`
   都会永久破坏 doc 14 的 marker 契约（远端历史不可改，14 §5）。测试同时在**线上 JSON**与
   返回的 `Comment.raw_body` 上断言逐字节。
10. **marker 是前缀身份，不是子串**（G04 D3、06 T57）。doc 14 §3 规定 Bot 正文**以** bot marker
    开头；围栏里的 marker 是字面文本。子串查重会把「别人在代码块里引用了我们的 marker」当成
    「已经发过」，静默吞掉一条真评论。
11. **丢应答 ≠ 可以重试**（G04 D4/D5）。评论有 marker → 可以「先查再发」地重试；PR 创建没有幂等
    键 → 传输失败只能报 `network` 并说明「可能已创建，先刷新列表」。限流重试永远是安全的
    （请求被拒绝、没有执行），但也必须有界。
12. **`Retry-After` 超预算要报错而不是睡**（G04 D5）。UI/请求线程里睡一分钟不可接受；超过
    `max_delay` 就把带 `retry_after` 的 `rate_limited` 抛给上层，让调用方决定。
13. **304 不能决定「列表结束」**（C02 D1、06 T63）。缓存 entry 是 `(etag, payload, headers)` 三件套，
    304 时只准复用 **payload**；「还有没有下一页」只从「可信任的 `Link`」推断：有 next 就继续（安全），
    没有 next 就必须用一次活的 200 重新验证——因为 GitHub 的 304 不带 `Link`。证据：同一实例
    `list_comments` 在追加评论后读不到新条目（单页开新页、多页停在旧末页两种形状都复现），
    `_find_comment_by_marker` 因此重复发帖（G07 Q6）。不选「合并 304 的新 header」：GitHub 的 304
    没有 Link，等于没修；不选「写后失效缓存」：外部追加同样会丢，且不变量本身仍是假的。

## 修改须知

- **改状态映射/`retry_after`**：只改 `errors.py`；adapter/OAuth 都走它。`test_status_maps_onto_the_closed_taxonomy`
  与 `test_rate_limit_retry_after_is_positive` 是契约。
- **加读操作**：必须同时改 G01 的 `RemoteAdapter` + `READ_OPS` + 契约测试（G01 D2 的反射对账），
  再在这里实现并补一条 `test_op_*`；否则 `test_every_adapter_op_has_a_contract_test` 会红。
- **改 `capabilities()`**：先读 D8/17 §4.3；平台集合 ≠ 只读实现的有效集合。新增写/可选读能力要同时加进
  `WRITE_OP_CAPABILITY`（G01）并在 `GitHubAdapter` 里实现，否则「声明了但做不到」。
- **改评论写面**：body 必须原样进 `{"body": body}`；marker 查重只能 `startswith`；不要把
  `_send_write` 的传输失败改成 `network`（那会毁掉「丢应答后先查重」的路径）。
- **改重试数字**：只改 `retry.py` 的常量与 `RetryPolicy`；adapter 的重试循环只读它。断言分布在
  `test_github_write.py` 的 `test_default_retry_policy_is_bounded_and_jittered` /
  `test_retry_policy_never_shortens_the_server_requested_delay`。
- **改 ETag 缓存**：先读 C02 D1 / 06 T63。`_json` 的 `paginated=True` 只允许「缓存里没有 next」时
  放弃 `If-None-Match`，**不能**反过来把有 next 的页也变成无条件请求（那会白烧请求）；也不要在 304
  分支里用 `response.headers` 覆盖缓存 header。测试夹具 `tests/fixtures/loopback.py` 的 304 只回
  `ETag`（GitHub 形状），别为了省一次请求把它改成「304 也回 Link」。
- **别把 `storage` 引进 adapter/oauth/account**：只有 `service.py` 的默认工厂允许 `storage.paths`
  （且禁 `storage.db`）。这条由 `gate-layers.py` 与 `test_service_module_has_no_upper_layer_imports` 守。
- **loopback 生命周期**：`OAuthFlow.complete()` 在 `finally` 里关 server；新增失败路径也必须走
  `close()`，否则端口/线程泄漏（测试 `test_loopback_timeout_is_auth_error_and_closes` 是这条的哨兵）。
- **账户 JSON 字段**：加字段要同步 `GitHubAccount.to_payload` / `from_payload`（后者对任何形状错误都
  抛 `AccountStoreError`），并保持「绝不放 token」这条。

## 测试

| 测试文件 | 守住什么 |
|---|---|
| `tests/test_github_transport.py` | 真实 loopback：200/404 是响应、超时/不可达/畸形 URL 都是 `TransportError`、`build_url` 编码、query 传递 |
| `tests/test_g08_adapter_surface.py` | G08：`GET /forks` 的分页/游标/`ForkSummary` 归约、`POST /pulls/{n}/reviews` 的 event 映射与 body 逐字节（含恶意正文）、422/404/429/断网映射、能力位（本地不声明） |
| `tests/test_github_adapter.py` | 13 个读操作各一条、分页/游标绑定、ETag 304、**C02 缓存不变量**（304 不得藏住追加的评论；未变化时只重验最后一页）、原始 body 逐字节、状态→7 类错误（11 种状态）、一次重试、capability 诚实、token 不出现在 URL/错误、无网络 import |
| `tests/test_github_write.py` | G04 写面：body 逐字节/无 `@`、marker 幂等（含丢应答、围栏误伤、**C02 开新页的线程**）、能力门先于任何请求、429 有界 + 抖动、丢应答的 PR 不重试、422→conflict、token 不进错误/URL、`RetryPolicy` 算术 |
| `tests/test_github_oauth.py` | PKCE 正确/错误、loopback 状态机（正确/错 state/重放/缺 code/provider error/超时/非回调路径）、device 全状态、refresh、`GET /user` 校验 |
| `tests/test_github_service.py` | PAT 端到端、OAuth/device 端到端、三态状态、401 刷新重放、刷新失败→needs_reauth、账户损坏、断开、12 读 + 2 写穿透、token 不出边界、默认工厂 |
| `tests/test_github_live.py` | D12 opt-in live smoke：真实公开仓库的 metadata/tree/README/commits/branches 走 adapter，且 token 不出现在任何断言/输出 |
| `tests/test_reverse_checks.py` | G02 #2 loopback 不校验 state；G02 #3 capability 撒谎；G04 #1 body 归一化；G04 #2 去掉能力门；G04 #3 脱敏换恒等；**C02 恢复「缓存 header 决定最后一页」** —— 各自目标测试必须变红 |
