# 03 · assets-repo — `web/assets/repo.py`

> 层 L4 · 2,899 行 · 上游：[assets](assets.md) · 装配位置：`SECTIONS[3]`、`[10]`
> 规格：[U04](../../design/issues/U04-repo-views.md) · 收尾：[U10](../../design/issues/U10-closing-sweep.md)

## 1. 职责

仓库视图：chrome（面包屑 / 可见性 / 搜索 / 收件箱入口）、8 个一级 tab、7 个页面与 11 个
Insights 子页，以及它们的读帧与诚实空态。

| 常量 | 页面上是什么 |
|---|---|
| `VIEW` | `#view-repo`：`.gtop` chrome、`#repo-tabs`、Code / Issues / PRs / Actions / Projects / Security / Insights |
| `SCRIPT` | U04 的 `u04*`：`repo.get` / `branches` / `tree` / `readme` / `commits` / `stats`、Issues 游标分页、Actions=`task.list`、PRs=`candidate.list`、Security 审计、Markdown 子集渲染、单文件视图 |

## 2. 符号表（`web/assets/repo.py`）

| 符号 | 行 | 内容 |
|---|---|---|
| `VIEW` | 8 | 仓库 chrome 与七个页面的 HTML（801 行） |
| `SCRIPT` | 823 | U04 脚本（2,089 行） |
| `u04LoadForks` / `u04RenderForks` / `u04LoadMoreForks` | 2655 / 2636 / 2691 | U04-S44：`repo.forks` 的三种状态（不支持 / 0 条 / N 条）+ 续页；`capability` 是唯一判据 |

## 3. 改这里的纪律

- **没有帧的地方不画数据**：写「（无：`<frame>` 未提供）」而不是编造；空态与"读不到"是两句
  不同的话（Q15/Q16/Q17、D5）。
- **显隐只由 `data-state` / `data-tab` 决定**，JS 只写属性与 `textContent`（T8）；README 由
  **建节点**渲染，绝不拼标记文本（D3）。
- **每个 loader 一个 token**：换仓库 / 换 tab / 断连后旧回包一律丢弃。
- **写动作一律「禁用 + 同屏原因」**：能力来自 `repo.get.capabilities`，本地仓库没有写面。
- About 的 `href` 只接受 https / http(loopback) / ssh / `git@host:path`，其余当纯文本（G2）。

## 4. 测试

`tests/test_u04_repo_views.py` · `tests/test_diff.py` · `tests/test_branches.py`；
真浏览器：`tools/acceptance/u04_repo.mjs` / `u10_closing_sweep.mjs`。
