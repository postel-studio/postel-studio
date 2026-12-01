# 03 · security — `src/postel_studio/security/`

> Layer L0 (pure redaction + local crypto/file IO) · 788 lines · Upstream:
> [module index](README.md) · Related:
> [17 §6/§8](../../design/17-remote-protocol.md), [20 §1](../../design/20-design-freeze.md),
> [G02 spec](../../design/issues/G02-github-auth-read.md)

## Responsibility

存储与「凭据不出边界」这两件事的唯一实现处。G02 之前项目里没有任何加密存储；G02 起 GitHub token
只在加密 vault 里，**所有**错误/日志/账户状态都经过同一个脱敏函数。

- `redact.py`：**唯一**的脱敏实现（纯 `re`，无 IO、无包内 import）。两个层次，别混用：
  `redact()` 擦凭据**形状**（token 前缀 / `Bearer` / query 参数），**认不出** URL userinfo；
  `redact_url()` = `redact` + URL 语法（`strip_url_userinfo` 把 `user:password@` 整体丢掉）。
  任何出口上的**URL**（远端 URL / base URL / 引用了请求 URL 的错误体）都走 `redact_url`；
  只有任意文本才走 `redact`。把 userinfo 剥离写成第二份，就是 C05 修掉的那个缺陷。
- `vault.py`：AES-256-GCM 加密存储 + 主密钥来源裁决（OS keyring → 机器绑定 0600 key file）。
  fail-closed 是它的核心语义：密钥缺失/错误/被篡改时**绝不**静默新建一个空 vault。

它的诚实边界（G02 D14）：vault 防的是**离线泄露**（单独拷走 `vault.json` 没用；单独拷走
`master.key` 到另一台机器也没用）。同一个 OS 用户能同时读到两样——这是能力边界，不是 OS 边界，
和 17 §8 对 MCP bearer token 的说明同一条。模块 docstring 里写了这句话，不要把它读成更强的承诺。

## Files

| File | Lines | Content |
|---|---|---|
| `__init__.py` | 71 | 公开面：`redact` / `redact_url` / `contains_secret` / `Vault` / key providers / 常量 |
| `redact.py` | 145 | 凭据形态正则 + `redact` / `contains_secret` + URL 规则 `strip_url_userinfo` / `redact_url`（纯函数） |
| `vault.py` | 572 | AES-256-GCM envelope、原子写、主密钥 providers、fail-closed 打开逻辑 |

## 符号表（`security/redact.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `REDACTED` | 42 | 唯一占位符 `***`：不含前后缀/长度，无法用来确认猜测 | `redact` 的返回值、测试断言 |
| `redact(text)` | 68 | 把 token 形态（`ghp_`/`gho_`/`ghu_`/`ghs_`/`ghr_`/`github_pat_`/40-hex/`Bearer`/query 参数）替换成 `***`。**只认形状**，URL userinfo 按设计不动 | 任意文本的出口；`redact_url` 的第一步 |
| `_URL_AUTHORITY` | 88 | `scheme://authority` 的一次匹配：authority 在 `/`、空白、引号处结束，所以匹配到的 `@` 一定在 authority 里（path 里的 `@` 不算 userinfo） | `strip_url_userinfo` |
| `strip_url_userinfo(text)` | 103 | **URL userinfo 规则的唯一实现**：把每个 URL 的 `user[:password]@` 整体丢掉（不是打码）。非 URL 文本逐字节不变 | `redact_url`、`postel_studio.logging.redact`、`remote/github/git_credentials.http_scope` |
| `redact_url(text)` | 120 | `strip_url_userinfo(redact(text))`：形状先擦、再丢 userinfo。幂等 | `sync_service.scrub_remote_url`、`remote/github/{errors,service}`、`diagnostics.check_agent`、`domain/protocol.repo_payload`、`api/repository._split`、`sync_service._Channel.__repr__` |
| `contains_secret(text)` | 136 | `redact(text) != text`：测试与 live smoke 从**外部**断言「这串里没有凭据」。**回答 False 不代表没有凭据**——URL userinfo 它看不见（C05） | `test_security_redact.py`、`test_github_live.py` |

## 符号表（`security/vault.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `VAULT_VERSION` | 51 | envelope 版本；不认识的版本 = `VaultError`（不猜） | `_read_envelope` |
| `KEYRING_ENV` | 62 | `POSTEL_VAULT_KEYRING=0` 关掉 keyring 步骤（headless/容器） | `default_key_providers` |
| `VaultError` | 76 | 所有 vault 失败的基类；消息里永远没有密钥明文 | 调用方、测试 |
| `SecretNotFoundError` | 80 | 条目不存在（≠「vault 打不开」） | `Vault.require` |
| `KeySourceUnavailableError` | 84 | 该 provider 在此环境不可用 → 只有 resolver 吞它去试下一个 | `resolve_master_key` |
| `MasterKeyProvider` | 92 | Protocol：`source` / `load()` / `create()`；`load` 不创建东西是 fail-closed 的关键 | 两个 provider、测试 |
| `KeyringKeyProvider` | 165 | OS keyring（可选 `keyring` 包，惰性 import；后端坏 → `KeySourceUnavailableError`） | `default_key_providers` |
| `FileKeyProvider` | 236 | 机器绑定 0600 key file：file secret 经 HKDF（salt 含 machine id）派生主密钥 | `default_key_providers` |
| `default_key_providers(...)` | 291 | D3 的解析顺序：keyring（可关）→ key file | `Vault.__init__` |
| `resolve_master_key(...)` | 308 | 遍历 providers 返回 `(key, source)`；vault 已存在而无 key → `VaultError` | `Vault.__init__` |
| `Vault` | 343 | 加密命名密钥存储：`put`/`get`/`require`/`delete`/`names`/`erase`/`key_source` | `remote/github/service.py`、测试 |
| `write_atomic_private(path, data)` | 534 | 原子 + `0600` + 父目录 `0700` 的私有文件写（vault 与 account.json 共用） | `Vault`、`remote/github/account.py` |
| `VAULT_FILE` / `KEY_FILE` | 54 | `vault.json` / `master.key` 文件名（固定契约） | `Vault`、测试 |
| `KEYRING_SERVICE` / `KEYRING_USERNAME` | 58 | OS keyring 坐标；改名会孤儿化所有已存密钥 | `KeyringKeyProvider` |

## 关键决策与理由

1. **AAD 绑定条目名**（D2）。AES-GCM 的 additional data 是 `postel-vault/v1/<name>`：把
   `github.access_token` 的密文贴到 `github.refresh_token` 上会 tag 校验失败。没有这一步，攻击者
   能「换条目」而密码学上仍然合法——测试 `test_ciphertext_is_bound_to_its_entry` 守这条。
2. **fail-closed 的打开顺序**（D2/D3）。`load()` 与 `create()` 分开是刻意的：vault 已存在时只允许
   `load()`，拿不到 key 就报错；只有**全新** vault 才会 `create()`。否则「keyfile 被删」会被
   silently 变成一个空 vault——用户以为断线重连，其实 token 没了。
3. **keyring 优先、key file 兜底**（D3，20 §1 冻结决定）。`keyring` 是可选 import（Q1：G02 不把它
   变成声明依赖）；缺包/后端不可用 → 下一个 provider。key file 用 HKDF 把 machine id 混进 salt，
   所以「拷 keyfile 到另一台机器」解不开 `vault.json`——这就是 machine-bound 的可执行版本。
4. **一个脱敏实现，两层规则**（D5 + C05）。形状层只有 `redact()`；URL 层只有
   `strip_url_userinfo()`。`errors.py` / `service.py` / `diagnostics` / 两个 repo 载荷 builder /
   `logging.redact` / `sync_service.scrub_remote_url` 全部经过这两层之一（**出口**过，落库不过，
   见 C05 D2）。单测在 `test_security_redact.py` + `test_url_redaction.py`，再加两条 09 §2.1 注入
   （把 `redact` 换成恒等函数 → token 测试必须红；把 `redact_url` 退回 `redact` → userinfo 测试必须红）。
5. **40-hex 一律当 token**。经典 GitHub OAuth access token 与 commit sha 都是 40 位十六进制，
   无法区分；宁可误伤 sha（错误消息里出现 `***`）也不放过 token。这条误伤是**已知取舍**，见
   [06-pitfalls T52](../06-pitfalls.md)；live smoke 因此把 sha 排除在「必须无 token 形态」的
   字符串之外，但每个字段仍断言真实 token 不出现。
6. **不 import 上层**。`vault.py` 不知道状态根在哪（目录注入，和 `logging.py` 同一条纪律），
   `redact.py` 连 `os`/`pathlib` 都不 import。`scripts/gate-layers.py` 的
   `_SECURITY_*_FORBIDDEN` 是这条的事实源。

## 修改须知

- **改 envelope / AAD / 派生参数**：旧 vault 会全部解不开。要么升 `VAULT_VERSION` 并写迁移，要么
  别改；`test_corrupt_envelope_fails_closed` 与 `test_wrong_key_fails_closed_without_reinitialising`
  会挡住「静默重初始化」。
- **加条目名/改固定名**：`github.access_token` / `github.refresh_token` 是 D4 的契约；改名会让已连接
  账户的 token 变成孤儿。改动要同时改 `remote/github/service.py` 与本文。
- **别在别处再写一份脱敏或加密**：G02 的 D5 要求一个实现；新增调用点 import 这里即可。
- **权限**：`write_atomic_private` 是唯一允许写 0600 私有文件的入口（account.json 也用它）；
  改它等于同时改 vault 与账户状态的落盘安全。
- **keyring 依赖**：G02 故意不声明 `keyring`（Q1）。如果将来加进 `pyproject.toml`，同步改 D3 表与
  本页，并跑 `test_keyring_is_preferred_when_available` / `test_keyring_falls_back_to_keyfile`。

## 测试

| 测试文件 | 守住什么 |
|---|---|
| `tests/test_security_redact.py` | 每种 token 形态、Bearer、query 参数、纯文本不变、幂等、占位符不携带 secret 信息 |
| `tests/test_url_redaction.py` | C05：URL 文法矩阵（port / path-`@` / 大小写 scheme / ssh / scp / 本地路径）、userinfo 整体丢弃而非打码、幂等、`redact` 仍不认 userinfo（契约），以及 6 个出口逐个塞 `https://alice:s3cret@…` 断言查不到 |
| `tests/test_security_vault.py` | 加密落盘、0600/0700、unicode、wrong/missing key fail-closed、密文换条目、篡改、损坏 envelope、keyring/provider 顺序、machine-bound、条目名校验、原子重写 |
| `tests/test_reverse_checks.py` | G02 #1：把 `redact` 换成恒等函数 → adapter 的「错误里没有 token」测试必须红 |
