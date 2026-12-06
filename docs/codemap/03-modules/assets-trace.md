# 03 · assets-trace — `web/assets/trace.py`

> 层 L4 · 798 行 · 上游：[assets](assets.md) · 装配位置：`SECTIONS[1]`（`STYLE`）、`SECTIONS[14]`（`SCRIPT`）
> 规格：[U21b](../../design/issues/U21b-trajectory-ui.md) · 契约：[07 §4.16](../../design/07-api-contract.md)

## 1. 职责

Bot 右栏第六个页签 `轨迹` 的全部内容：一个 Bot 的**回合列表**（`trajectory.list`）、选中回合的
**逐步时间线**（`trajectory.get`）、以及 **JSONL 导出**（`trajectory.export` → Blob 下载）。
本模块只读帧，不发布、不写盘、不打开新路由。

页面上它还负责第二块样式：`STYLE` 紧跟 `shell.HEAD`——浏览器在 `</head>` 之后遇到 `<style>`
会按 "in head" 规则收进 head，所以样式不必回到 `shell.py` 的整页 CSS 里去加。

| 常量 | 页面上是什么 |
|---|---|
| `STYLE` | `.tr-*` 命名空间的样式（回合行 / 分组 / 步骤行 / 思考行的强调边 / 导出按钮），颜色全取已有 token |
| `SCRIPT` | `tr*` 脚本：两个 loader（列表 / 步骤，各自一个 token）+ 步骤渲染器 + 导出 |

## 2. 符号表（`web/assets/trace.py`）

| 符号 | 行 | 内容 |
|---|---|---|
| `STYLE` | 23 | 轨迹面板样式（只加类，不加 id；不碰 `shell.py`） |
| `SCRIPT` | 85 | 面板脚本（711 行） |
| `TRACE_STEP_KINDS` | 101 | 本页登记的步骤种类：与 `runtime/events.py` 的 `EVENT_TYPES` + 两个合成种类**对表**（`tests/test_u21b_trajectory.py` 拿 Python 那张闭表来比，少一种就红）；表外的种类仍然渲染并标「未登记」 |
| `TRACE_RUN_STATE` | 108 | run 状态 → 胶囊文案；表外的状态原样显示（不猜成"完成"） |
| `renderTracePane(surface, bot, pane)` | 129 | 面板入口：换 Bot 就清空（不拿 A 的轨迹假装是 B 的）、挂导出按钮、两个卡片、断连时禁用导出 |
| `trGroupSteps(steps)` | 391 | 按 `turn.started` 分组；没有回合的步骤落进"运行开始时"（不伪造一轮） |
| `trStepRow(step)` | 465 | 分发器：每种 kind 一种画法，**最后一句**永远是 `trGenericRow`（表外的种类不许被吞） |
| `trGenericRow(step, gloss, payload)` | 482 | 兜底行：标题是 `type` 原文 + 载荷 JSON；`synthetic` 加「合成」徽章，未登记的种类标「未登记」 |
| `trAnswerRow(buffer)` | 537 | `text.delta` 连续段 → 一行「回答」：收起时前 200 字，展开看全文 |
| `trThinkingRow(buffer)` | 566 | `thinking.delta` 连续段 → 一行「思考」：**默认收起**，第一次让推理可见 |
| `trExport(bot, button)` | 727 | `trajectory.export {botId}` → 校验有正文 → 下载；`truncated` 时 toast 说省略了多少 |
| `trDownload(text, filename)` | 767 | Blob + 临时 `<a download>` + `revokeObjectURL`；`href` 走 `setAttribute`（全页数据驱动的 `.href` 只有 C05 的 allowlist 一处） |

## 3. 改这里的纪律

- **数据只走帧**：`trajectory.list` / `trajectory.get` / `trajectory.export`。页面不拼流程、不猜
  步骤、不从会话流偷内容（会话流是另一套投影）。
- **表外的 kind 也要出现**（规格 §3）：`trStepRow` 的最后一句是 `trGenericRow`，标题是 `type`
  原文。`TRACE_STEP_KINDS` 与内核那张闭表对表——加了事件不改页面，测试就红。
- **只写 `textContent`**：回答、思考、工具结果是不可信文本，一律不碰 HTML 字符串接口
  （`tests/test_diff.py` 全页扫那个词）。
- **诚实态**（规格 §7）：没回合 / `input: null` / 空步骤 / 帧错误 / 断连 / 导出截断，各有各的句子，
  且都有测试钉住；不出现空白面板。
- **一个 loader 一个 token**：迟到回包不画到别人的 Bot 或别的回合上。
- 收起/展开用原生 `<details>`，没有第二份展开状态。

## 4. 测试

`tests/test_u21b_trajectory.py`（导出形状 / 上限 / 时间窗 / 拒绝 / 决定附着 + 页面源码形状）·
`tests/test_c13_page_assembly.py`（`SECTIONS` 顺序与页面哈希）·
`tests/test_protocol_conformance.py`（`trajectory.export` 的帧形状）。
本片**没有**新增浏览器验收脚本（规格 §8）：面板每一条断言的靶子都在源码里（步骤分发、诚实态
文案、下载接线），而真浏览器那一遍要先把"一个真 run 带 thinking"种进内核，成本高于它多证明的
东西；`check.sh parity` 仍会跑既有脚本，确认这一刀没有把别的面弄坏。