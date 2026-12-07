# 03 · assets-chat — `web/assets/chat.py`

> 层 L4 · 2,941 行 · 上游：[assets](assets.md) · 装配位置：`SECTIONS[2]`、`[12]`
> 规格：[U02](../../design/issues/U02-chat.md) · [U03](../../design/issues/U03-mentions.md)

## 1. 职责

会话表面：Bot 对话页、群聊页、仓库 Bots tab **共用一个渲染器**（三种 surface 描述符），
外加 `@` 提及（可见名字 + 不可见 marker）与排队规则。

| 常量 | 页面上是什么 |
|---|---|
| `VIEWS` | `#view-bot`（`.rkb` 网格：对话列 + 344px 右栏六页签）、`#view-group`（群聊 thread + 信息栏） |
| `SCRIPT` | U02 的 thread 渲染/流式/工具卡/审批卡/历史分页/停止 + U03 的候选面板、chip、排队、失败重试、墓碑 |

## 2. 符号表（`web/assets/chat.py`）

| 符号 | 行 | 内容 |
|---|---|---|
| `VIEWS` | 47 | Bot 对话页与群聊页的 HTML |
| `SCRIPT` | 203 | U02 + U03 的脚本（2,776 行）+ **U05-S20** 的 `approvalNavTarget` / `chatOpenSubmissionTarget` / `clearApprovalDecisions`（审批卡的提交入口与导航，复用 `u05Open` / `applyRepoTab`） |

## 3. 改这里的纪律

- **数据只走帧**：`thread.*` / `run.status` / `run.approve`；DOM 是 `messages` 有序列表的投影，
  没有第二份真相（D2）。
- **流式只改一个 Text 节点**（`node.data += delta`），不重排整条线程、不触发入场动画（D5）；
  工具卡/审批卡出现后**原地更新**，不重建。
- **状态文案来自 run/session 状态**，绝不从 Bot 名字推（Q22/D7）。
- 提及：正文里是**可见名字 + 不可见 `<postel-m-ULID>`**，`@` 不进正文（D27）；解析必须与
  `markers.parse` 同语义（先跳过围栏与行内代码）；回合进行中发送 = **排队**而不是丢。
- 全页零 `innerHTML`。

## 4. 测试

`tests/test_u02_chat.py` · `tests/test_u03_mentions.py` · `tests/test_bot_roles.py` ·
`tests/test_recovery.py`；真浏览器：`tools/acceptance/u02_chat.mjs` / `u03_mentions.mjs`。
