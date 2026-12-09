# 03 · assets-shell — `web/assets/shell.py`

> 层 L4 · 3,260 行 · 上游：[assets](assets.md) · 装配位置：`SECTIONS[0]`、`[1]`、`[5]`、`[9]`

## 1. 职责

页面的**壳**：文档头与全部 CSS、左栏、主区网格、内核工作台，以及左栏的渲染脚本。

| 常量 | 页面上是什么 |
|---|---|
| `HEAD` | `<!doctype html>` / `<head>`：版本 meta（`#st-version` 与页脚都读它）、**首帧主题引导**（带 `type` 的小脚本，不许改成裸 `<script>`，否则页面测试切错脚本块）、`:root` token（浅色 + `prefers-color-scheme` 回退）、全部组件 CSS |
| `BODY_OPEN` | `<body class=shell>`、`<aside id=rail>`（顶行三钮 / 搜索 / 通知 / Bots·群聊·仓库三段 / 页脚）、`#main-pane[data-view]` 与 `#view-empty` |
| `WORKBENCH` | `#workbench`：S3–S18 的 12 个面板（M3 验收面，U09 收尾删）与 `.main` 的收尾 |
| `SCRIPT` | 左栏渲染：收起、分组/仓库/Bot 行、`data-view` 切换（`renderBotView` / `renderGroupView` / `renderRepoView`） |

## 2. 符号表（`web/assets/shell.py`）

| 符号 | 行 | 内容 |
|---|---|---|
| `HEAD` | 10 | 文档头 + CSS（2,335 行页面字节） |
| `BODY_OPEN` | 2356 | `body` / 左栏 / 主区网格 / `#view-empty` |
| `WORKBENCH` | 2503 | 内核工作台 + `.main` 收尾 |
| `SCRIPT` | 2729 | 左栏渲染脚本（`readRailCollapsed` / `makeBotAvatar` / `renderRail*` / `applyRailSelection`） |

## 3. 改这里的纪律

- **显隐只由 CSS 的 `data-state` 决定**（T8）：JS 只写 `data-state` 或 `hidden`，不逐个
  `style.display`。三段的空态/断连态是**三句不同的话**，别合并。
- **左栏行键盘可达**：`tabindex="0"` + `role="button"`，`Enter` / `Space` 与 `click` 同一条路径。
- **用户数据只进 `textContent`**（Bot 名、分组名、仓库名），全页零 `innerHTML`。
- 主题引导脚本的位置与 `type` 属性是**测试契约**（页面级测试按"第一个不带属性的 `<script>`"
  切主脚本块），不要移动或改成裸标签。
- `#workbench` 是过渡区，随 U09 删除；不要在它上面接新数据源。

## 4. 测试

`tests/test_u01b_shell.py` · `tests/test_u01c_rail.py` · `tests/test_rail_shell.py` ·
`tests/test_u10_closing_sweep.py` · `tests/test_gateway.py`；
真浏览器：`tools/acceptance/u_tokens.mjs` / `u_motion.mjs`。
