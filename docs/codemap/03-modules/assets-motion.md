# 03 · assets-motion — `web/assets/motion.py`

> 层 L4 · 3,153 行 · 上游：[assets](assets.md) · 装配位置：`SECTIONS[13]`
> 规格：[U01b](../../design/issues/U01b-shell-motion.md) · [U01c](../../design/issues/U01c-rail-completeness.md)

## 1. 职责

壳的动效（U01b）与左栏的元数据（U01c）：

- **U01b**：拖拽 + FLIP、`+` 菜单、四个居中弹窗的开关、右栏收起、toast。
- **U01c**：状态点 + 时间戳、仓库待审计数与通知角标、搜索筛选、通知浮层。

| 常量 | 页面上是什么 |
|---|---|
| `SCRIPT` | `FLIP_MS`/`FLIP_EASE`、`captureRowPositions`/`playRowFlip`、`commitRowMove`、`openDialog`/`closeDialog`、`toast`、`railStatusFor`/`applyRailMeta`/`loadRailMeta`、`applyRailFilter`、通知 |

## 2. 符号表（`web/assets/motion.py`）

| 符号 | 行 | 内容 |
|---|---|---|
| `SCRIPT` | 8 | U01b + U01c 脚本（3,144 行） |

## 3. 改这里的纪律

- **FLIP 逐值抄原型**（`P:2719–2741`）：`.18s cubic-bezier(.2,.8,.2,1)`、260ms 清场。
  不要改成 CSS 类——同一段动效会有两套实现。
- **每个写动作都走真帧**（`bot.create` / `folder.create` / `group.create` /
  `group.members.add` / `repo.bind` / `bot.update`）；内核**没有**的帧（同列排序、把 Bot 拖出
  分组）不做本地假持久化：还原 + 如实说明。
- **状态点只认帧**（Q22）：活事件 > `task.latest` > `session.get` > 空闲；**任何从名字推状态的
  写法都是缺陷**（反向检查 U01c #1 守着）。时间戳只读 `lastMessageAt`，不编钟点。
- **搜索筛选不碰 `data-state`**：筛不到 != 没有数据，两根轴互不改写。
- 用户数据只进 `textContent`。

## 4. 测试

`tests/test_u01b_shell.py` · `tests/test_u01c_rail.py` · `tests/test_rail_shell.py`；
真浏览器：`tools/acceptance/u_motion.mjs` / `u_tokens.mjs`。
