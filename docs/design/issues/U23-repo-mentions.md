# U23 · 仓库会话的 @ 语义 + 归属守卫（内核不再信任页面）

- **里程碑** M5 · **切片** U23 · **Issue** [#145](https://github.com/postel-studio/postel-studio/issues/145)
- **基线** `main = 222a21417` · **分支** `feat/u23-repo-mentions`
- **上游**：[M5-release](M5-release.md) §3（用户 2026-12-05 的裁决）；[07-api-contract](../07-api-contract.md)
  §4.14.1（`thread.send` 的入参）；U18（`botIds` 与群聊 fan-out）。
- **写范围**：`src/postel_studio/api/runs.py`（`_fanout_targets` 与 `send` 的校验路径）、
  `src/postel_studio/web/assets/chat.py`（只动 `addressedBots` / `addressedBot` / `updateRouteLabel` /
  `mentionCandidates` / `groupMembers` 与发送路径的目标选择）、`tests/`、本文与两处文档修正。
  **不碰** `storage/**`、`remote/**`、`repo.py`、`submission.py`、`settings.py`、`trace.py`。

## 0 · 为什么要这一刀

用户 2026-12-05 的裁决（[M5-release](M5-release.md) §3）把两种表面分开：

> **仓库会话不 @ 时的行为**：**全局广播**：这个仓库的每个 Bot 各答一条。
> **其他表面（PR / Issue 等）**：**不广播**：必须点名（@ 一个，或显式选一个），绝不隐式扇出。

代码的**页面**这一半已经是对的：`addressedBots` 对群聊和仓库会话都在"没有 @"时返回全部成员，
发送路径把整组 id 放进 `botIds`。**错的是内核**：`RunsService._fanout_targets` 只校验
`botIds` 的数量上限，不校验线程种类、也不校验归属——于是任意一条构造出来的帧（或将来另一个
客户端）都能在 PR / Issue / 私聊里广播，或者把消息派给一个根本不属于这个会话的 Bot。

还有第三处错：U18 的 PR 描述与页面里的注释写着「仓库会话保持点名一个」——**代码是广播的**，
用户也裁决要广播。**代码对、句子错**，要改的是句子（§5）。

## 1 · 边界矩阵（本切片强制执行的规则）

| 表面 / 线程 `kind` | `botIds` 长度 | 归属要求 | 结果 |
|---|---|---|---|
| `repo`（仓库会话） | 0（不 @） | — | 页面显式发**该仓库每个 Bot**的 `botIds`；内核逐个校验，全部写过一条用户消息 + N 个 run |
| `repo` | 1（@ 一个 / 旧 `botId`） | 必须绑定该仓库（`origin_repo_id`，且未删除） | 只有那一个答 |
| `repo` | 2..10（显式多点名） | 每个都必须绑定该仓库 | 允许（这是"房间"里的扇出） |
| `group`（群聊） | 0（不 @） | — | 页面发全体成员；内核允许多个 |
| `group` | 1 | 必须是该群聊成员 | 只有那一个答 |
| `group` | 2..10 | 每个都必须是成员 | 允许 |
| 任何**不是** `group` / `repo` 的线程（`bot` 私聊） | 1 | 私聊只有一个参与者 | `botIds` 被忽略，会话自己的 Bot 答（兼容旧调用方） |
| 任何**不是** `group` / `repo` 的线程 | ≥2 | — | **`PERMISSION_DENIED`**（"房间之外不广播"） |
| `group` / `repo` | 任意 | 含一个**外来的** id | **`PERMISSION_DENIED`**，一条消息都不落、一个 run 都不建 |
| `group` / `repo` | 任意 | 含一个**不存在 / 已删除**的 id | `INVALID_PARAMS`（既有的 not-found 语义，不变） |

两条不变量：

1. **先全量校验，再写。** 存在性 → 归属 → busy，全部通过才 `insert_message`；任何一条不通过，
   这条消息不存在、run 也不存在（U18 已经立下的 all-or-nothing 规则，本切片把它扩展到归属）。
2. **判定在帧层（内核）。** 不是"页面不发就没事"：页面只是**其中一个**客户端。

## 2 · 内核怎么改（`api/runs.py`）

`_fanout_targets(params, thread)` 保留它唯一的职责——**算出这条消息派给谁**，并新增一条：

- 先按 `require_list_of_ids(..., max_items=GROUP_FANOUT_MAX)` 解析、去重（同 id 两次不是广播）；
- **去重后 `len(targets) > 1` 且 `thread.kind` 不是 `group` / `repo` → `PERMISSION_DENIED`**；
- `bot` 线程上单 id 的 `botIds` 照旧被忽略，返回会话自己的 Bot（U18 的兼容路径）。

新增 `_owned_targets(targets, thread)`（`send` 在**任何写入之前**调用）：

- 逐个 `get_global`；不存在或已删除 → `INVALID_PARAMS`"找不到这个 Bot"（与今天一致）；
- `group`：`store.get_group(thread.group_id).member_ids` 必须包含每一个 id；
- `repo`：`bots.list_for_repo(thread.repo_id)`（即 `bot.list {repoId}` 的语义：`origin_repo_id`
  匹配、排除墓碑）必须包含每一个 id；
- 否则 `PERMISSION_DENIED`。

归属检查同样覆盖**旧的 `botId` 单参数**：`targets` 是"这一条实际派给谁"的最终答案，不论它来自
`botIds` 还是 `botId`。否则守卫留一个后门，用旧字段就能点名一个外来的 Bot。

## 3 · 为什么守卫在**内核**而不是页面

- 页面只是**一个客户端**。`thread.send` 是一个公开的帧：WebSocket 上的任何一端、CLI、将来别的
  页面都能直接构造它。把"能不能广播"写在页面里，等于把安全边界放在**攻击者可选的那一侧**。
- 页面的 `addressedBots` 已经正确；如果只改页面，今天不会有 bug、明天换一个客户端就有。
  这类规则必须与"谁写库"同层：`send` 是唯一写消息 + run 的地方，判定就该在那里。
- 归属是**数据事实**（群成员表 / `bots.origin_repo_id`），不是页面状态；页面为了画 chip 会读它，
  但那是缓存，可能过期（成员刚被移出、Bot 刚被删）。

## 4 · 被否掉的方案：只在页面过滤

**方案**：`updateRouteLabel` / `addressedBots` 已经只返回本会话的 Bot，发送路径也只发它们；
再加一句页面断言，不碰内核。

**否决理由**：本切片的缺口恰恰是**帧是公开表面**。页面过滤是 UX 语义，不是权限控制——
一条手写的 `{"method":"thread.send","params":{"botIds":["bot_other"]}}` 会绕过它。用户裁决的
第 2、3 条明确说"内核就拒、不能只靠页面守"（[M5-release](M5-release.md) §3）。

## 5 · 文案与文档修正

- **页面文案**（`chat.py::updateRouteLabel`）：`repo` 线程、目标多于一个 → 「仓库的 N 个 Bot」；
  群聊不变「全员 N 个」；单个收件人仍「发给 X」。
- **错句子**：U18 的 PR 描述与 `chat.py::addressedBots` 的注释说"仓库会话保持点名一个"，
  而代码（与裁决）是广播。**改句子，不改行为**；`tests/test_u02_chat.py` 的对应 docstring 同步
  说明仓库会话也是广播。
- **陷阱**：给 `docs/codemap/06-pitfalls/era-8-parity.md` 追加一条（+ 索引 T 表的一行）。
  教训：**PR 描述是关于行为的断言；没有测试钉住它，断言就会漂移**。
- `docs/design/07-api-contract.md` 的 `thread.send` 行补上 `botIds` 的边界（只在 group/repo、
  每个 id 必须归属）。

## 6 · 验收（证据在 `tests/test_u23_repo_mentions.py`）

1. repo 线程、不 @ → 全部 repo Bot 的 `botIds` 被接受：**一条**用户消息、**N** 个 run；
2. repo 线程、`@one` → 只有那一个（U18 已覆盖，保持绿）；
3. group 线程、`botIds` 含**非成员** → `PERMISSION_DENIED`，无消息行、无 run 行；
4. repo 线程、`botIds` 含**另一个仓库的 Bot** → `PERMISSION_DENIED`，一个字节不写；
5. `bot` 线程、`botIds` 长度 2 → `PERMISSION_DENIED`（房间之外不广播）；
6. 任意线程上的**单 id** `botIds` 仍然工作（additive 路径不破旧调用方）；
7. 页面：repo 有 2 个 Bot 时路由标签是「仓库的 2 个 Bot」，提及候选只列这个仓库的 Bot。

## 7 · 明确不做

- 不改 `GROUP_FANOUT_MAX`（10）——它是"一条消息不能变成无限并发"的既有上限；仓库 Bot 多于 10 个时
  页面的 `botIds` 会被内核按既有语义拒绝，这是上限在生效，不是本切片的缺口。
- 不改 `storage/**`（不需要新查询：`get_group` 与 `list_for_repo` 已经够了）。
- 不改发送路径的排队 / RUN_BUSY / mentions marker 语义。