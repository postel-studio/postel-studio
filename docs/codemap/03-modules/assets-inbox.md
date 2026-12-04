# 03 · assets-inbox — `web/assets/inbox.py`

> 层 L4 · 1,274 行 · 上游：[assets](assets.md) · 装配位置：`SECTIONS[4]`、`[14]`
> 规格：[U06](../../design/issues/U06-inbox.md)

## 1. 职责

变更收件箱（U06）：一单 = 一个本地提交。左栏 240px 导航 + 四个**服务端**计数 + 三格 tabbar +
行列表 + 展开详情 + 「派活给 Bot」弹窗的**数据侧**。

| 常量 | 页面上是什么 |
|---|---|
| `VIEW` | `#view-repo` 内的收件箱块（`.with-side` / `.side-nav` / `#ix-*` 行列表、骨架、空态、错误），以及该 `<section>` 的 `</section>` |
| `SCRIPT` | `ix*`：`submission.list` 的 counts/rows、逐行 `submission.get` 补详情、`review.start` 交接、`task.dispatch` 派活、入口徽标 |

## 2. 符号表（`web/assets/inbox.py`）

| 符号 | 行 | 内容 |
|---|---|---|
| `VIEW` | 7 | 收件箱 HTML（70 行） |
| `SCRIPT` | 78 | U06 脚本（1,197 行） |

## 3. 改这里的纪律

- **计数只来自 `submission.list.counts`**，绝不从画好的行里数（行有 100 条上限，一筛选就对不上；
  反向注入专打这条）。
- **派活的 taskId 只来自 `task.dispatch` 应答**，内核没回 id 就报错，页面不铸 id；失败只进
  弹窗，不建行。
- **一个 Bot 同时只有一条活动工作流**；列表没读完之前派活按钮保持禁用（否则 `auto` 撞 `BUSY`）。
- **没有维护者就写没有维护者**：`review.start` 之后行上的下一步来自 `submission.get.policy`，
  不编 reviewer 名字。
- 入口在仓库行计数徽标与仓库 chrome 的「收件箱」链接上（Q11），一次只开一个仓库。

## 4. 测试

`tests/test_u06_inbox.py` · `tests/test_inbox_list.py`；
真浏览器：`tools/acceptance/u06_inbox.mjs` / `u06_dispatch.mjs`。
