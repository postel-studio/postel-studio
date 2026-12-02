# 03 · state — `src/postel_studio/domain/state.py`

> 层 L0（纯函数，**无 IO**）· 370 行 · 上游：[模块索引](README.md) · 相关：[domain](domain.md) · [18-schema §2.2/§3.2/§3.3](../../design/18-schema-v8.md) · [18 的 D04a amendments](../../design/issues/D04a-state-normalization.md)

## 职责

**D04a 的状态裁决**：D03 评审时明确留给 D04 的那几件事，在这里落成可断言的纯函数——
不碰 SQLite、不碰路径、不起子进程、不 import 任何上层。

三组内容，各自只有一个事实源：

1. **全局 Bot 身份**（D04a D1/D2）：`bot_` + ULID 的新 id 形状、legacy `{repo_id}/{name}`
   的解析、文件系统 token、doc 14 marker 的 26 字符 body。id 是 opaque 且永不重用的。
2. **写词汇表**（D04a D6/D7）：`review_rounds.state` / `review_decisions.decision` 的闭集与
   迁移表、`permission` 的 create/update 闭集。判定函数返回 **07 §1.3 已登记的码**（或
   `None`），不发明码、不为形状问题抛异常；`StateError` 只给存储写边界用。
3. **provider 迁移**（D04a D4）：`provider='acp-legacy'` 是**历史值**，新 run 经
   `provider_for_new_run()` 解析成配置的原生 provider；A01 消费它并让 ACP 不再是活路径。
   改写存储值等于改写历史，所以只做读时映射。

**为什么单独成模块**：这些是叠在冻结的 M3 实体之上的 M4 决策，需要一页能单独审阅「什么值
可以写」。`models.py`（实体 + M3 状态机）一个字节都没动；`permission.py`（opencode 规则翻译）也没动——它在 A01 之后已无调用方（规则的真值表在 `runner.policy_for`），见 [domain](domain.md)。

## 符号表

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `BOT_ID_PREFIX` / `ULID_BODY_LENGTH` / `GLOBAL_BOT_ID_LENGTH` | 47/51/54 | `bot_` / 26 / 30：全局 id 的形状常量 | `new_bot_id`、测试 |
| `_ULID_BODY_RE` / `_LEGACY_ID_RE` | 57/62 | Crockford 26 字符 / `{12-hex}/{name}` 两种 id 形状 | `is_global_bot_id`、`legacy_bot_id_parts` |
| `INVALID_PARAMS` / `ALREADY_EXISTS` / `NOT_SUPPORTED` | 66/67/68 | 本模块允许回答的三个 07 §1.3 码（**不许新增**） | 判定函数、`storage/db.py` |
| `StateError(code, message)` | 73 | 写边界异常：带稳定 `.code`；D04 帧层按码翻错误帧 | `storage/db.py` |
| `new_bot_id(now_ms=None, randomness=None)` | 86 | 发 `bot_<ULID>`；注入点与 `models.ulid` 相同（测试可定死时钟） | `BotStore.create` |
| `is_global_bot_id(value)` | 95 | 严格判定 `bot_` + 26 Crockford | 路径、存储、测试 |
| `legacy_bot_id_parts(value)` / `is_legacy_bot_id(value)` | 100/112 | legacy id → `(repo_id, name)`；global/坏形状 → `None` | `bot_path_token`、`storage/paths.py` |
| `bot_path_token(bot_id)` | 117 | 只由 id 派生的目录 token：global→`bot_<ulid 小写>`、legacy→name、坏形状→`legacy-<sha256[:24]>`（**绝不产生空段**） | `storage/paths.py` |
| `marker_bot_ulid(bot_id)` | 144 | doc 14 的 marker body = `bot_id[4:]`；legacy → `None` | G05（未来）、测试 |
| `BotIdentity` | 157 | v10 形状的身份视图（13 列 + `deleted` property；**D09** 追加 `role`，末尾有默认值，不破坏既有构造）；D04 的 `bot.list/get` 序列化它 | `storage/db.py`、D04、`api/roles.py` |
| `M4_NEW_BOT_PERMISSIONS` / `M4_EDITABLE_PERMISSIONS` | 194/197 | create 闭集 `L1|L2|L2+`；update 闭集再加 `L0` | `permission_write_error_code`、`BotStore` |
| `permission_write_error_code(value, *, creating)` | 212 | 07 §1.3 码或 `None`：`L3/L4`→`NOT_SUPPORTED`，create 的 `L0`→`NOT_SUPPORTED`，其它未知→`INVALID_PARAMS` | `BotStore.create/set_permission`、D04 |
| `require_permission(value, *, creating)` | 236 | 校验并返回纯字符串；不合法抛 `StateError(code)` | `BotStore.create/set_permission` |
| `MSG_BOT_ROLE_INVALID` / `require_bot_role(value)` | 249/252 | **D09**：role 写闭集（不是 manager/worker → `INVALID_PARAMS`；没有 `NOT_SUPPORTED` 分支） | `BotStore.create` / `insert`、`ProtocolStore.update_bot_profile` |
| `REVIEW_ROUND_STATES` / `REVIEW_ROUND_TERMINAL` / `REVIEW_ROUND_TRANSITIONS` | 244/247/250 | 轮次闭集 `open/decided/abandoned` + 迁移表（`open→decided/abandoned`，终态封死） | `ReviewStore`、V04 |
| `REVIEW_DECISIONS` | 285 | 决策闭集 `accepted/changes_requested/rejected`（= doc 19 §3 的 submission 目标态，**刻意不做翻译表**） | `ReviewStore`、V04/D04 |
| `review_round_transition_ok(current, target)` | 298 | 纯判定；未知态 fail-closed | `ReviewStore.abandon_round/decide` |
| `review_round_consistency_error_code(state, decision)` | 316 | 跨列不变量：`decided` 必须带合法 decision，`open/abandoned` 不许带 | `ReviewStore.open_round`、V04 |
| `PROVIDER_ACP_LEGACY` | 337 | `"acp-legacy"`（18 §2.2 折叠出的历史值） | `provider_for_new_run`、A01 |
| `provider_for_new_run(stored_provider, stored_model, *, configured_provider, configured_model)` | 340 | `None`/`acp-legacy` → 配置的原生 provider；其它原样；非 str model → `None`。**只读时映射，不改库** | A01（新 run 组装） |

## 关键决策与理由

### 为什么 marker body 是 `bot_id[4:]`

doc 14 §2 的 marker 里只有 26 字符 ULID（`<postel-b-01J8…>`），而全局 id 是
`bot_<ULID>`。两者是同一字符串的两段：G05 取 `[4:]` 即可，不需要第二套 id、也不需要在
marker 里塞前缀（前缀里的 `_` 不是 doc 14 验证过的 tag 形状）。legacy M3 id 没有 marker id，
`marker_bot_ulid` 返回 `None`——"历史 Bot 没有 marker"是 G05 要渲染的 `unresolved` 态，
而不是这里编一个。

### 为什么 `bot_path_token` 要哈希坏形状而不是报错

`Bot.repo_id` 对"仓库已被删"的 Bot 读成 `""`（D03 Q2）。如果继续用 `bots/<repo_id>/<name>`，
就会得到 `bots//name`——在部分平台上它与 `bots/name` 不是同一目录，charter 会**静默搬家**。
所以路径只由 `bot_id` 派生，形状不认识就整串哈希。报错反而更糟：一个手工改过的旧库会让
`doctor`/渲染器拿不到 charter，而哈希只会让这个 Bot 的记忆空间"找不到"（可诊断），
不会波及别的 Bot。

### 写的闭集为什么返回"码"而不是抛

`api/` 是唯一把码翻成用户文案的层（S18），`domain/` 只回答"能不能写、不能写是哪个已登记的
码"。返回 `str | None` 让同一个判定能被 `api/`（翻帧错误）和 `storage/`（抛 `StateError`
中止事务）共用，而不用两边各写一遍 if。三个码全部来自 07 §1.3——**新增码 = 破坏契约**。

### 为什么 review decision 用 submission 的目标态命名

doc 19 §3 的迁移图写的是 `decide(accept) → accepted`。把 `review_decisions.decision` 直接记成
`accepted|changes_requested|rejected`，V04 把它写进 `submissions.state` 时不需要翻译表；
若记成 `accept|changes|reject`，就多了一张"动作 → 目标态"的映射，而那张表迟早会漂。

## 测试

| 测试 | 守什么 |
|---|---|
| `tests/test_bot_identity.py::test_new_bot_ids_are_deterministic_for_an_injected_clock` | 发号器可注入、形状正确 |
| `tests/test_bot_identity.py::test_malformed_legacy_id_hashes_instead_of_leaking_an_empty_repo_segment` | 坏 id 不产生空路径段 / 注入形状 |
| `tests/test_bot_identity.py::test_acp_legacy_provider_maps_to_the_native_provider_for_new_runs` | provider 读时映射 |
| `tests/test_permission_write.py::test_m4_create_set_is_frozen` 等 5 条 | 权限闭集、两种码、无 DB CHECK |
| `tests/test_review_vocabulary.py::test_review_round_state_vocabulary_is_closed` 等 | 两个评审闭集 + 迁移 + 跨列一致性 |

## 修改须知

| 你动了什么 | 必须连带检查 |
|---|---|
| id 前缀 / ULID 长度 | G05 的 marker body（`bot_id[4:]`）、`storage/paths.py` 的 token 断言、`tests/test_bot_identity.py` 全文件 |
| `M4_NEW_BOT_PERMISSIONS` / `M4_EDITABLE_PERMISSIONS` | 原型 `#nb-perm` 的三个选项（D29 100% parity）、`docs/design/18-schema-v8.md` §2.2 amendment、`BotStore.create/set_permission`、D04 的 `bot.create/update` |
| 三个错误码常量 | 07 §1.3 表（**不许新增**）、D04 帧层的映射、反向注入（没有注入的约束只是装饰品） |
| `REVIEW_*` 闭集 / 迁移表 | doc 18 §3.2 amendment、`ReviewStore`、V04 的评审流程、D04 的 `review.decide` |
| `provider_for_new_run` 的映射规则 | D04a D4、A01 的 run 组装、`tests/test_bot_identity.py` 的历史值不重写断言 |
