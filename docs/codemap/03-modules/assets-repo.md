# 03 · assets-repo — `web/assets/repo.py`

> 层 L4 · 2,899 行 · 上游：[assets](assets.md) · 装配位置：`SECTIONS[3]`、`[10]`
> 规格：[U04](../../design/issues/U04-repo-views.md) · 收尾：[U10](../../design/issues/U10-closing-sweep.md)

## 1. 职责

仓库视图：chrome（面包屑 / 可见性 / 搜索 / 收件箱入口）、8 个一级 tab、7 个页面与 11 个
Insights 子页，以及它们的读帧与诚实空态。

| 常量 | 页面上是什么 |
|---|---|
| `VIEW` | `#view-repo`：`.gtop` chrome、`#repo-tabs`、Code / Issues / PRs / Actions / Projects / Security / Insights |
| `SCRIPT` | U04 的 `u04*`：`repo.get` / `branches` / `tree` / `readme` / `commits` / `stats`、Issues 游标分页、Actions=`task.list`、PRs=`candidate.list`、Security 审计、Markdown 子集渲染、单文件视图；U29 的 `u29*` 网络图片校验/占位符（`u04RenderMarkdown` 的 `appendInline` 复用） |

## 2. 符号表（`web/assets/repo.py`）

| 符号 | 行 | 内容 |
|---|---|---|
| `VIEW` | 8 | 仓库 chrome 与七个页面的 HTML（801 行） |
| `SCRIPT` | 823 | U04 脚本 + **U29** 的 `u29SafeImageUrl` / `u29ImageHostIsPublic` / `u29ImageNode` / `u29LoadImage` / `u29SyncImagePlaceholders`（Markdown 图片占位符；chat 与 README 共用同一个渲染器） |
| `u04LoadForks` / `u04RenderForks` / `u04LoadMoreForks` | 2655 / 2636 / 2691 | U04-S44：`repo.forks` 的三种状态（不支持 / 0 条 / N 条）+ 续页；`capability` 是唯一判据 |

## 3. 改这里的纪律

- **没有帧的地方不画数据**：写「（无：`<frame>` 未提供）」而不是编造；空态与"读不到"是两句
  不同的话（Q15/Q16/Q17、D5）。
- **显隐只由 `data-state` / `data-tab` 决定**，JS 只写属性与 `textContent`（T8）；README 由
  **建节点**渲染，绝不拼标记文本（D3）。
- **每个 loader 一个 token**：换仓库 / 换 tab / 断连后旧回包一律丢弃。
- **写动作一律「禁用 + 同屏原因」**：能力来自 `repo.get.capabilities`，本地仓库没有写面。
- About 的 `href` 只接受 https / http(loopback) / ssh / `git@host:path`，其余当纯文本（G2）。
- **U29：Markdown 图片只建占位符，不在渲染时建 `<img>`**。`appendInline` 把 `![alt](url)` 交给
  `u29SafeImageUrl`：只接受字面 `https://` + 公网主机（拒绝 userinfo、反斜杠/控制字符、localhost /
  `.local` / 单标签名、私网/回环/链路本地/保留 IPv4 的整数/十六进制/八进制写法、global unicast
  之外的 IPv6 与 IPv4-mapped）。被拒 → `blocked` 文本占位符。通过且
  `<html data-chat-images="on">` → `ready` button（显示 host + alt），**点击后** `u29LoadImage`
  才建 `<img referrerpolicy="no-referrer">` 并赋规范化后的 `URL#href`；load 才换进文档，error 换
  `failed` 占位符。页面里**唯一**给 `img.src` 赋值的地方就是 `u29LoadImage`。
- 占位符状态由 `data-img-state`（`off` / `ready` / `loading` / `failed` / `blocked`）决定；挂在
  `<html data-chat-images>` 上的 `MutationObserver` 调 `u29SyncImagePlaceholders()`，开关一翻
  已有的 `off`/`ready` 占位符就地重建（不需 reload）。README 走同一个函数，因此受同一个偏好约束。

## 4. 测试

`tests/test_u04_repo_views.py` · `tests/test_diff.py` · `tests/test_branches.py` ·
`tests/test_u29_chat_prefs.py`（URL 语料 + 真实渲染器/占位符的假 DOM 求值）；
真浏览器：`tools/acceptance/u04_repo.mjs` / `u10_closing_sweep.mjs` / `u29_chat_prefs.mjs`（U29-S02…S04）。
