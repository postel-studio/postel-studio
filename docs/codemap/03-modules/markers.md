# 03 · markers — `src/postel_studio/markers/`

> 层 L0（六个纯文件）+ L1（唯一的存储边界 `store.py`）· 1289 行 · 上游：
> [模块索引](README.md) · 相关：[14 标记契约](../../design/14-agent-comment-markers.md)、
> [17 §2/§8](../../design/17-remote-protocol.md)、
> [G05 规格](../../design/issues/G05-markers.md)、
> [G04 写面](github.md)、[remote](remote.md)、[storage-db](storage-db.md)

## 职责

doc 14「Bot 用用户的账号说话，身份靠看不见的 HTML 标记传递」的**执行形态**：标记方言、序列化、
解析、信任边界、已删除 Bot 的渲染模型。它是 U03（composer 的 mention）与 U08（跨页面渲染）
共同消费的契约，本身**没有**页面、WS 方法、路由或错误码。

四条约束必须一起理解，任何一条单独看都会写出错的实现：

1. **G04 的评论身份是前缀。** 写面查重是 `raw_body.startswith(marker)`（G04 D3），所以 bot 标记
   必须、且只能出现在正文的**第一个字节**上——不是"大概在开头"。`:117` 的
   `test_markers.py::test_bot_body_starts_with_the_body_marker_and_g04_prefix_holds` 锁的就是它。
2. **标记必须是 GFM 会吞掉的未知标签。** 因此 tag 名是合法的 `postel-b-…` / `postel-m-…`，
   内容里**绝不出现 `@`**（doc 14 §2：`@` 会渲染成真实 GitHub 用户 mention）。
3. **信任来自记录，不来自标签。** `remote_comment_refs` 里 `(account_id, platform_comment_id)`
   且 `trusted = 1` 才是"这条正文是我们发的"；README / issue 描述 / 别人评论里的
   `<postel-…>` 一律 inert（doc 14 §4、doc 17 §8）。
4. **删除 Bot 不改写远端历史。** 远端评论的 marker 永远留着；解析身份时**包含墓碑**
   （`bots.deleted_at` 非空 → `deleted`），未知 id 降级 `unresolved`，正文一个字都不能丢
   （doc 14 §5.2）。
5. **分段与信任是服务端的决定，不是页面的事（U08 D1）。** `view.py` 把上面四条合成一个 JSON
   模型交给 `api/protocol_payload.message_payload` 的 `bodyModel` 字段；`web/assets.py` 只按段
   建节点。U03 曾经在 JS 里镜像过 `markers.parse`，U08 把它删了——两份语法必然会漂移，而
   「围栏里是字面量」这类规则的正确答案只有一份。**不要**在页面里重新引入 marker 正则。

包内分工（按「谁允许碰什么」切，不按文件大小）：

- `tokens.py` / `serializer.py` / `parser.py` / `trust.py` / `render.py` / `view.py`：**纯**（只依赖
  标准库与同包模块；`gate-layers.py` 的 `_MARKERS_PURE_FORBIDDEN` 是这条的事实源）。
- `store.py`：**唯一**能 import `storage.db` 的文件（读 `remote_comment_refs` 的 trust 位与
  `bots` 的墓碑身份；写 `record_comment_ref` 一行）。`__init__.py` 故意不 re-export 它——
  `import postel_studio.markers` 不该把 SQLite 拉进来。

## Files

| File | Lines | Content |
|---|---|---|
| `__init__.py` | 118 | 纯公开面 re-export（含 `__all__`）；**不**导出 `store` |
| `tokens.py` | 126 | ULID 基元（Crockford 编解码/校验/进程内单调生成）+ 标记语法常量与正则 |
| `serializer.py` | 217 | `MessageDoc` → 原始正文；bot 标记前缀、mention 编码、拒绝不可逆文档 |
| `parser.py` | 266 | 原始正文 → 有序分段（text / mention / code）；围栏与行内代码不透明；位置精确 |
| `trust.py` | 62 | 注入式 `TrustedCommentLookup`；`parse_comment` = 先信任判定、再解析 |
| `render.py` | 162 | `active` / `deleted` / `unresolved` 三态 + 纯渲染模型（不含面向用户的文案） |
| `view.py` | 196 | **U08**：`parse_body` + `render` → 页面用的 JSON 模型 `{trusted, bot, parts}`；一页一次身份批解析 |
| `store.py` | 142 | D03 两张表的绑定：`is_trusted` / `resolve` / `record_comment_ref` |

## 符号表（`markers/tokens.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `CROCKFORD_ALPHABET` | 36 | Crockford base32 表（无 `I`/`L`/`O`/`U`） | `_encode_value` / `_decode_value`、测试 |
| `ULID_LENGTH` | 39 | 26：契约长度（doc 14 §2） | `is_ulid`、测试 |
| `ULID_MAX_MS` | 42 | 48 位毫秒时间戳上限；越界是 `ValueError` 而不是溢出 | `ulid` |
| `BOT_TAG` | 45 | bot tag 名（lowercase，doc 14 §3） | 序列化器 / 解析器 |
| `MENTION_TAG` | 46 | mention tag 名（lowercase） | 序列化器 / 解析器 |
| `BOT_MARKER_PREFIX` | 49 | `<postel-b-` 原文前缀 | `bot_marker` |
| `MENTION_MARKER_PREFIX` | 50 | `<postel-m-` 原文前缀 | `mention_marker` |
| `MARKER_RE` | 54 | **精确**标记（大小写敏感 + 合法 ULID）；bot 标记可有第二段 ULID（V08 的 attempt 判别符，doc 14 §2.1） | 解析器、`serialize` 的自校验 |
| `MARKER_LIKE_RE` | 59 | 任何 tag 形状（大小写不敏感）：只用于识别 inert 文本 | 解析器（未信任/畸形标记） |
| `is_ulid` | 69 | 一个 str 是否恰好是 26 位 Crockford ULID | 序列化器、store、测试 |
| `ulid` | 90 | 从显式/生成的 `(now_ms, randomness)` 编 ULID（测试注入缝） | `new_ulid`、测试 |
| `new_ulid` | 107 | 进程内**严格递增**的 ULID（同毫秒撞车时 +1） | `MarkersStore.record_comment_ref`、后续 D04 |
| `ulid_timestamp_ms` | 118 | 从 ULID 解出 48 位毫秒时间戳 | 测试、排序检查 |
| `bot_marker` | 123 | `<postel-b-ULID>`，可选 `attempt_id` 追加成 `<postel-b-ULID-ATTEMPT>`（V08：幂等键指向一次尝试）；非法 id 抛 `ValueError` | 序列化器、G04 的 `MarkerEnvelope` 调用方 |
| `mention_marker` | 141 | `<postel-m-ULID>`，非法 id 抛 `ValueError`；mention 标记**没有** attempt 段 | 序列化器、测试 |

## 符号表（`markers/serializer.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `TextPart` | 40 | 普通文本（**不得**含标记形状 token；D3） | U03 composer、测试 |
| `CodePart` | 47 | 代码，逐字节写出（必须自带反引号/围栏；`fenced` 仅声明形状） | U03 composer |
| `MentionPart` | 55 | `(bot_id, visible_name)`：可见名快照 + 隐形标记 | U03 composer |
| `Part` | 67 | 三种 part 的联合（`type` 语句） | `MessageDoc` |
| `MessageDoc` | 76 | 一条待序列化的消息（可选 bot 作者、可选 `attempt_id` + 有序 parts）+ `visible_text()` / `body_marker()`（V08：正文与 `MarkerEnvelope.marker` 的唯一来源） | 调用方、测试 |
| `serialize` | 224 | 渲染成原始正文（bot 标记带 attempt 时按 doc 14 §2.1）；渲染后**再解析回来自校验**（含 attempt id），不可逆就 `ValueError`（D3） | G04 发评论前的唯一入口、U03 |

## 符号表（`markers/parser.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `TextSegment` | 34 | 普通文本分段（原文逐字节） | 渲染器、测试 |
| `CodeSegment` | 41 | 代码分段（`fenced` 区分围栏/行内），**不透明**：里面的 marker 是字面文本 | 渲染器、测试 |
| `MentionSegment` | 53 | `(marker, bot_id, visible_name, marker_start, marker_end)`：位置精确的可见名 + 隐形标记 | `render`、测试 |
| `BotHeaderSegment` | 64 | 正文首字节的 bot 标记（只在 offset 0 成立）；`attempt_id` 是 V08 的可选判别符（不渲染） | `render`、测试 |
| `Segment` | 80 | text/code/mention 的联合（bot header 单独放，正文里最多一个） | `ParsedBody` |
| `ParsedBody` | 86 | `bot` + `segments` + `visible_text()`（member 标记不可见、可见名保留） | 渲染器、搜索/alt 文本 |
| `parse_body` | 193 | `parse_body(raw, *, honoured=…)`：`honoured` **必填**（D5，防忘记信任位）；带 attempt 的 mention 是 inert | `parse_comment`、测试 |

## 符号表（`markers/trust.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `CommentRef` | 29 | 已记录评论的身份：`(account_id, platform_comment_id)` | `parse_comment` 调用方 |
| `TrustedCommentLookup` | 36 | Protocol：唯一的信任注入缝 | `MarkersStore`、测试的 dict |
| `markers_honoured` | 47 | 空 id → 不可信（fail-closed）；否则问一次 lookup | `parse_comment` |
| `parse_comment` | 60 | 先判信任、再解析：doc 14 §4 的流水线 | U08 读取路径 |

## 符号表（`markers/render.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `BotState` | 34 | `active` / `deleted` / `unresolved`（doc 14 §5.2 的三态） | U08（映射文案/样式） |
| `BotIdentity` | 43 | resolver 返回的 Bot 身份（`active`/`deleted`；未知用 `None`） | `MarkersStore.resolve`、测试 |
| `BotResolver` | 55 | Protocol：身份注入缝（**包含**墓碑） | `render` |
| `RenderedText` | 64 | 原样透传的文本分段 | U08 |
| `RenderedCode` | 71 | 原样透传的代码分段 | U08 |
| `RenderedMention` | 79 | chip：`state` / `display_name` / `visible_name` / `actionable`（active 才可点/可派活） | U08 |
| `RenderedBotHeader` | 94 | Bot 正文头，同样的三态降级 | U08 |
| `RenderedBody` | 103 | 一次渲染的结果（可选 header + parts）+ `visible_text()` | U08 |
| `render` | 138 | 解析结果 + resolver → 渲染模型；**不写任何东西** | U08 |

## 符号表（`markers/store.py`）

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `MarkersStore` | 44 | D03 两张表的绑定：`is_trusted`（`remote_comment_refs` 的 trust 位）、`resolve`（`bots`，含墓碑）、`record_comment_ref`（唯一写入） | `app` 装配 / U08 读取路径 / 测试 |

## 关键决策与理由

1. **独立的 L0 叶子包，而不是塞进 `remote/`**（D1）。PRP 的契约是"正文逐字节透明"（G01/G02/G04），
   marker 语义是**应用行为**（doc 14），而且解析不需要网络。放 `remote/` 会让渲染器为了一个
   regex 拉起远端栈；独立叶子包让 U03 与 U08 都能只 import 纯契约。被推翻的方案：在
   `remote/github/adapter.py` 里顺带解析（写面连 Markdown 都不该碰，G04 D3 明确禁止）。
2. **序列化器 fail-closed + 自校验**（D3）。明文里的标记形状 token、可含 `@`/空白/尖括号的可视名、
   粘在普通文本后面的 mention 一律 `ValueError`——**不用** HTML entity / 零宽字符"转义"：那会让
   远端正文与用户看到的不一致，并直接破坏 G04 的逐字节契约。渲染完成后还会 `parse_body` 回来
   比对结构（文本/代码/mention 及顺序），不可逆就拒绝；因此"serialize → parse 保真"是输出的
   **结构性质**，不是测试的承诺。
3. **可见名是位置约定**（D4）。解析器把 marker 前**连续非空白**的一段当可见名（`<`/`>`/反引号
   也是硬边界）；序列化器保证名字紧贴标记、且拒绝"粘在普通文本后"（中文里特别容易踩——
   `Text("请") + Mention` 会被读成名字 `请Reviewer`）。被推翻的方案：从 Bot 表反查可见名——
   历史里删掉的 Bot 就查不到，而 doc 14 §5.2 要求 unresolved 时**保留可见名**。
4. **信任判定先于解析，且 flag 必填**（D5）。`parse_body(raw, honoured=…)` 是 keyword-only 无默认值：
   忘记传参数在类型层面就报错，而不是"默认信任"。`markers_honoured` 对空 id 返回 False
   （畸形引用不是采信 marker 的许可证）。
5. **墓碑是身份查询的一部分，不是错误**（D6）。`MarkersStore.resolve` 故意**不**过滤
   `deleted_at`（那是名册/派活的语义，D03 D9）；未知 id 返回 `None` → `unresolved`，保留可见名。
   本包不产出任何面向用户的文案（`web/assets.py` 是唯一允许用户字符串的 L4 模块）。
6. **ULID 自己的编码器 + 交叉校验**（D7）。纯包不能 import `domain.models`；`markers/tokens.py`
   自己实现 Crockford 编解码，并用一条测试对同样的 `(now_ms, randomness)` 与
   `domain.models.ulid` 逐字符对账（防止两个格式漂移）。`new_ulid` 进程内严格递增；
   `domain.models.ulid` 仍负责 task id（那里 2^-80 随机足够，不需要单调）。


7. **幂等键在正文里，且指向一次尝试**（V08）。G04 的幂等键原来只是 Bot 的 marker，所以同一 Bot 的第二条评论会被第一条挡住。修法是把 attempt 段**追加**进 bot 标记：`<postel-b-ULID-ATTEMPT>`，`bot_marker(bot_id)` 仍逐字节返回冻结形式；`MessageDoc.body_marker()` 是正文与 `MarkerEnvelope.marker` 的唯一来源，避免两处漂移。解析器只把 `bot_id` 交给渲染器，attempt 段不渲染；mention 标记不带 attempt。## 修改须知

- **改标记语法 / 前缀 / tag 名**：doc 14 §2/§3、G04 的 `raw_body.startswith(marker)` 契约、
  `tests/test_markers.py` 全套、反向注入 G05 #3 一起改。任何"看起来等价"的改动（加空格、
  换行、大小写）都会让 G04 的查重失效并可能产生重复评论。
- **改可见名规则**：U03 composer 必须同步（它决定什么时候插空格 / 什么时候用空名字）。
  改完先跑 `tests/test_markers.py::test_round_trip_*`；序列化器的自校验会拒绝不可逆文档。
- **不要**把 `store` import 进 `__init__.py`：纯包被 composer/页面 import 时不该打开 SQLite。
  `scripts/gate-layers.py` 的 `_MARKERS_PURE_FORBIDDEN` 会拦住（但别指望只靠门禁）。
- **不要在解析器里加"未记录也信任"的兜底**：信任只有 `remote_comment_refs.trusted = 1` 一个来源
  （doc 17 §8）。改这一行等于允许任何人冒充 Bot——反向注入 G05 #1 就是打这里。
- **改墓碑/解析语义**：D03 的 `get`（含墓碑）与 `list_for_repo`（排除墓碑）是两种语义，
  渲染器用的是前者；把 `resolve` 改成过滤墓碑会让历史里的 Bot 变成 `unresolved`（丢名字）。
- **改围栏/行内代码识别**：`tests/test_markers.py` 的四个代码用例 + 反向注入 G05 #2；漏掉围栏
  会让"代码块里引用的 marker"变成活的 mention（G04 T57 的同一类坑）。
- **新增文件/符号**：在 `scripts/gate-layers.py` 登记层、在本页与
  `03-modules/README.md` 补行号（`docs` 门禁会查模块行数表与符号表）。

## 测试

| 测试文件 | 守住什么 |
|---|---|
| `tests/test_markers.py` | ULID 合法性/单调/与内核编码器一致；bot 标记首字节 + G04 前缀；mention 编码与 no-`@`；代码逐字节；拒绝不可逆文档；空正文/纯文本/CRLF/unicode；围栏与行内代码字面；畸形/大写 tag inert；bot header 只在 offset 0；round-trip 语料（重建字节一致）；信任位两种取值；三态渲染（active 改名 / deleted 墓碑 / unresolved 保留名字）；resolver 契约 |
| `tests/test_markers_store.py` | 真实 v10 SQLite：trust 来自 `remote_comment_refs`（account + comment id + trusted=1）；未记录/未信任/他人账号都不可信；`record_comment_ref` 往返与校验；墓碑解析为 `deleted`、未知 id 为 `None`；绑定不写 `bots`/历史（行快照 + 源码无 UPDATE/DELETE）；端到端 active/deleted/unresolved 三态 |
| `tests/test_reverse_checks.py` | G05 #1（信任判定被绕过）、#2（围栏识别被拆）、#3（bot 标记不再前缀正文）分别让对应测试变红 |

## 符号表（`markers/view.py`）

U08 的页面出口。它是**纯**的：只 import `parser` / `render`，不碰存储、框架或 `api/`。
为什么在 `markers/` 而不是 `web/`：`api/protocol_payload.py`、`api/protocol_rpc.py`、
`api/runs.py` 都禁止 import `postel_studio.web`（`gate-layers.py`），而 L4 页面只允许被组合根
import。放在这里**不需要放宽任何一条层规则**（U08 规格 D1 记录了这次偏离）。

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `KIND_TEXT` / `KIND_CODE` / `KIND_MENTION` | 50 | 三个段名（模型里的 `kind` 词表） | `_part_payload`、页面 |
| `GLOBAL_BOT_PREFIX` | 55 | `bot_`：marker 只带 ULID，页面要全局 id | `global_bot_id` |
| `global_bot_id` | 58 | `01J8…` → `bot_01J8…`（唯一一处加前缀） | 模型、`bot_ids` |
| `BotLookup` | 63 | 注入式身份缝：一个 id → 一行（**含墓碑**），未知回 `None` | `api/` 的 `_marker_lookup` |
| `identity` | 74 | Bot 行 → `render.BotIdentity`（`deleted` → 墓碑态） | `api/` 的 lookup |
| `_IdentityCache` | 83 | 一页一次的 `BotResolver`（doc 14 §5.4 的批解析） | `page_models` |
| `bot_ids` | 98 | 这条正文需要解析的全局 id（去重、按出现顺序） | 想预取身份的调用方 |
| `page_models` | 161 | N 条正文 → N 个模型，身份查一次 | `ThreadsService._message_payloads` |
| `body_model` | 178 | 单条正文的模型（`page_models` 的 n=1） | `RunsService._message_payload`、`message_payload` 的兜底 |

**不变式**（`tests/test_markers_view.py` 逐条锁住）：模型里任何 `text`/`code` 都不含标记原文；
不可信正文**没有** mention 段（所以页面不可能画出 chip）；`mention.trusted` 恒为 `True`；
围栏/行内代码逐字节保留。
