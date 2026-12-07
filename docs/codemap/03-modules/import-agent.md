# 03 · import-agent — 导入智能体（U22）

> 层 L3（`importer.py` / `api/import_rpc.py`）+ L4（`web/assets/importer.py`）· 3 个文件 / 632 行
> 上游：[模块索引](README.md) · 相关：[bots](bots.md) · [gateway](gateway.md) · [assets-shell](assets-shell.md)
> 规格：[U22-import-agent](../../design/issues/U22-import-agent.md) · 契约：[07 §4.14.1](../../design/07-api-contract.md)

## 1. 这是什么

`+` 菜单里那条「导入智能体」在 U01b 是**禁用 + M5 标签**（Q12：没有导入器，就不许有静默无操作）。
U22 把导入器建出来：用户选一个本地目录，目录里的 `charter.md`（没有时 `AGENTS.md`）成为新 Bot
的 charter；新 Bot 固定 **worker / L1**（角色与权限**不从文本推断**），`defaultApprovalMode` 继承
应用设置。

三个文件各管一段，边界是「谁能写盘」：

| 文件 | 层 | 能做 | 不能做 |
|---|---|---|---|
| `importer.py` | L3 | 读一个目录（带 256 KiB 上限）、解码 UTF-8、推导/去撞名字、生成预览 | 写盘、建 Bot、认识帧 |
| `api/import_rpc.py` | L3 | `bot.import.inspect`（纯读）/ `bot.import`（行最后写 + 失败回滚） | 直接读文件内容（走 `importer`）、另一条 SQL 写路径 |
| `web/assets/importer.py` | L4 | 弹窗 HTML + 去抖预览 + 单个写帧 | 自己推导名字 / 自己读文件 / 反向 import `api` |

## 2. 为什么「行最后」和一次短连接

规格 §2 D4 的顺序是：解析（零写）→ 建记忆空间 → 原子写 charter → **最后**插 `bots` 行。失败时
`remove_memory_space_for_id` 删掉本次建的目录树，所以既没有行也没有目录。`BotStore.create`
自己发 id、自己建目录，用不上；`BotStore.insert` 只服务 M3 的 `repoId/name` 复合 id（`origin_repo_id`
非空），全局 Bot 的 `NULL origin_repo_id` 写不进去。

因此 U22 在 `storage/db.py` **文件末尾**加了一个模块函数 `insert_global_bot(...)`：接受调用方
**已经发好**的 `bot_<ULID>`，在一个 `BEGIN IMMEDIATE` 里做全局撞名预检查 + 插入，开一条短连接
（一次人工导入 = 一次调用，不值得再维护一把长驻锁）。放在文件末尾是刻意的：不改任何已登记符号
的行号，代码地图只多一行。

## 3. 符号

### `src/postel_studio/importer.py`

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `CHARTER_FILE` / `FALLBACK_CHARTER_FILE` | 32/34 | `charter.md` 优先、`AGENTS.md` 回退（与 `memory/inject` 同一个回退名） | `read_source` |
| `MAX_CHARTER_BYTES` | 36 | 256 KiB：charter 是每次 run 的系统提示词输入，超限**拒绝**而不是截断 | `read_source`、`inspect_payload` |
| `NAME_MAX_CHARS` / `PREVIEW_MAX_CHARS` | 38/40 | 32（`BOT_NAME_RE` 的上限）/ 240（预览长度） | 名字与预览 |
| `ImportRefusedError` | 61 | 一次导入没有开始：`code` 是已登记的 07 码，`message` 是给人看的一句话 | `api/import_rpc._plan` |
| `ImportSource` / `ImportPlan` | 71/82 | 读进来的源 / 读完并定名后的判定结果 | `read_source` / `plan_import` |
| `sanitize_name(raw)` | 91 | NFKC + 小写 + 非 `[a-z0-9]` 折叠成 `-` + 32 字符；数字开头补 `bot-`；塌成空给 `None` | `plan_import` |
| `unique_name(base, taken)` | 107 | 大小写不敏感、含墓碑的 `-2`/`-3` 后缀（截 base 保证整名 ≤32） | `plan_import` |
| `preview_of(content)` | 126 | 前 240 字符 + 省略号 | `inspect_payload` |
| `read_source(directory)` | 139 | 读目录、挑文件、`stat`+最多读 cap+1 字节、严 UTF-8、空文件拒绝 | `plan_import` |
| `plan_import(directory, taken)` | 187 | 读源 + 定名，一次把两个帧需要的判定都做完（**不写盘**） | `ImportRpc.inspect/create` |
| `inspect_payload(plan)` | 197 | `bot.import.inspect` 的十字段载荷（07 §4.14.1） | `ImportRpc.inspect` |

### `src/postel_studio/api/import_rpc.py`

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `_taken_names(bots)` | 62 | 全部名字（**含墓碑**：删掉的 Bot 仍占名字，doc 14 §5.1） | `ImportRpc._plan` |
| `ImportRpc` | 68 | 两个导入帧的 handler（`@guarded`，与 D04 handler 同一纪律） | `api/app.py` → `gateway.Providers` |
| `ImportRpc.inspect(params)` | 76 | `bot.import.inspect {path}`：纯读预览，不写盘 | `bot.import.inspect` |
| `ImportRpc.create(params, *, actor=None)` | 83 | `bot.import {path}`：`require_manager` → 建空间 → 写 charter → `insert_global_bot`；失败删树 | `bot.import` |

### `src/postel_studio/web/assets/importer.py`

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `STYLE` | 23 | 弹窗自己的几条排版规则（`.imp-*`）；骨架/按钮/输入框复用 `.modal` / `.nb-*` | `sections.py` |
| `DIALOGS` | 44 | `#import-modal` 的标记（源文件夹 / 文件 / 名字 / 体积 / 预览 / 固定 worker·L1 / 取消·导入） | `sections.py` |
| `SCRIPT` | 88 | 打开不发写帧；250ms 去抖 `bot.import.inspect`；`importSeq` 丢过期回包；预览只进 `textContent` | `sections.py` |

## 4. 三个容易改错的地方

1. **不要给页面第二次名字推导。** 名字/撞名/后缀只有 `importer.plan_import` 一份实现；页面显示
   的是内核答案，`bot.import` 在写之前**重新算**（撞名可能已经变了），最后 toast 的是应答里的名字。
2. **不要在 `inspect` 里写任何东西。** 打开弹窗、改路径都不该产生副作用；四种坏输入（无目录 /
   无 charter / 超大 / 非 UTF-8）都在 `plan_import` 里拒绝，盘上零字节。
3. **不要把 `bot.import` 改成「先落行再写 charter」。** 那会需要硬删除（产品只有墓碑，墓碑仍占
   名字），失败后用户重试会得到 `name-2` 而不是"这次没导入"。