# 03 · assets-submission — `web/assets/submission.py`

> 层 L4 · 1,297 行 · 上游：[assets](assets.md) · 装配位置：`SECTIONS[11]`
> 规格：[U05](../../design/issues/U05-submission-page.md)

## 1. 职责

提交页（U05）的脚本：提交、轮次、全量/增量 diff、评审交接与集成拒绝的渲染。

| 常量 | 页面上是什么 |
|---|---|
| `SCRIPT` | 一个提交页 = `submission.get` 的一次投影；每个写动作之后都重读（get + diff + submission.list） |

## 2. 符号表（`web/assets/submission.py`）

| 符号 | 行 | 内容 |
|---|---|---|
| `SCRIPT` | 7 | U05 脚本（1,290 行）+ U31 远端评审块 |

## 3. 改这里的纪律

- **不做乐观本地状态**：写动作之后重读，刷新页面也走同一条读路径（D4）。
- **全量 / 增量都来自 `submission.diff`**：增量带 `roundNo`，全量不带；第 1 轮的增量**就是**
  全量（V04 语义），页面如实说明。
- **集成拒绝是数据不是错误**：`integrated:false` + `refusalCode` + `blockers` + `nextStep`，
  逐条渲染，不把页面切成 merged（D5）。
- **进不去的动作一律「禁用 + 同屏原因」**，不静默置灰；补丁按行建节点，不拼 HTML。

## 4. 测试

`tests/test_u05_submission_page.py` · `tests/test_review.py`；
真浏览器：`tools/acceptance/u05_submission.mjs`。
