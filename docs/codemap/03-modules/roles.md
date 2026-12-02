# `api/roles.py` — `require_manager(actor)` 的接缝（D09）

> 层 L3 · 上游：[模块索引](README.md) · 相关：[bots](bots.md) · [protocol](protocol.md) ·
> 契约：[07 §4.14.1](../../design/07-api-contract.md) · 安全：[05 §2.4](../../design/05-security.md) ·
> 规格：[D09-bot-roles](../../design/issues/D09-bot-roles.md)

## 1. 职责

D09 的第二根轴（`role ∈ {manager, worker}`）在这里落成一个**可调用的接缝**：管理动作在
service 层先问一句「谁在调用」。它不碰 SQLite、不碰页面、不认识网关；唯一的读是注入的
`BotStore.get_global`（含墓碑），所以同一份判定在测试与将来的派发器里可以逐字复用。

| 输入 | 判定 |
|---|---|
| `actor=None` | 本地人 → 放行（单用户 loopback，没有用户模型） |
| `actor=<botId>`、role=`manager`、未墓碑 | 放行 |
| `actor=<botId>`、role=`worker` | `PERMISSION_DENIED` |
| 未知 actor / 墓碑 Bot / 解析不出的 role / 没注入查询表 | `PERMISSION_DENIED`（失败即收紧） |

## 2. 符号表

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `MSG_NOT_MANAGER` | 36 | 拒绝文案（静态、不含用户输入，05 §4.2） | `require_manager` |
| `BotRoleLookup` | 39 | 只声明 `get_global(bot_id)` 的 Protocol（`BotStore` 结构满足） | `BotsService` / `FoldersService` / `GroupsService` / `RepoRpc` / `BotService` |
| `require_manager(actor, *, bots)` | 45 | 人类放行；Bot actor 看 `role`；其余 `ProtocolError(PERMISSION_DENIED)` | 所有管理动作的 service 方法 |

## 3. 关键决策与理由

**1. 抛 `ProtocolError` 而不是 `FrameError`。** 被守护的 service 都是 `@guarded`（`api/protocol_errors`），
域层因此不认识帧层；`BotService.set_permission` 没有类级守护，就在自己的边界翻成同一个码。

**2. actor 是调用参数，不是帧字段。** 从 `params` 读 `actor` 等于让帧自报身份；派发器将来
要从**正在执行的 run** 取 id，而不是从客户端输入。

**3. 这是守一条**还不存在**的路。** 今天没有管理帧能被 Bot 调用；D09 交付数据、接缝与测试，
不宣称「Bot 权限隔离已完成」——见 [D09 §3](../../design/issues/D09-bot-roles.md#3-d3--the-caller-identity-and-its-honest-limitation)。
