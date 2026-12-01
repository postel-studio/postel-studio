# 设计原型

> 讨论产物，**不是可交付实现**。实现以 [../issues/](../issues/) 的验收标准为准。

## 怎么看

直接用浏览器打开对应 HTML，**无需构建、无需启动服务**：

| 版本 | 文件 | 状态 |
|---|---|---|
| **v3（M4 验收基线，D29 冻结）** | [`postel-studio-proto-v3.html`](postel-studio-proto-v3.html) | M4 的验收基线（[20 修订 A1](../20-design-freeze.md)）：chat-first 外壳（左栏分 Bots（可折叠分组）/ 群聊 / 仓库三段；`+` 含 新建分组；建群/加仓库是居中弹窗，成员可按分组或单个选；Bot/群聊/仓库行支持拖动排序，Bot 可拖到其他分组；分组折叠、右侧栏、弹窗、菜单、切页都有过渡动画（prefers-reduced-motion 下关闭）；`+` 菜单含 新建 Bot、导入智能体、新建群聊、添加仓库；仓库 = 群聊 + 仓库上下文，仓库视图第一个 tab 是 Bots（仓库群聊），后面才是 Code / Issues / PRs / …）（Rakazo 式：品牌区 + 仓库字号 tile + 底部环境状态，可收成 64px 图标栏）；仓库第一个 tab 是 **Bot**（默认落地），**整个原型已换成 Rakazo 派生视觉语言**（单色 ink + bot 身份色、暗色默认、Rakazo 调色/圆角/字号/控件高度；仿制区只保留 GitHub 的结构与信息架构）**Bot 面按同一语言重写**（blob 头像、会话 + 工具活动 + approval 卡、右侧安静卡片面板）；后接 7 个参照 tab + 本地提交/评审 + 收件箱。逐行验收在 [22](../22-ui-parity-checklist.md)，逐屏对等截图在 [`../shots/u09/`](../shots/u09/) |
| **v2（M1–M3 基线）** | [`postel-studio-proto-v2.html`](postel-studio-proto-v2.html) | 按真实 GitHub 复刻 7 个一级 tab + Insights 11 子页 |
| v1 | [`postel-studio-proto-v1.html`](postel-studio-proto-v1.html) | 首次全仿 GitHub，含 Inbox / Agents tab |
| v0 | [`v0/postel-studio-proto.html`](v0/postel-studio-proto.html) | 最初骨架，仅用于留档 |

> GitHub 不渲染 HTML 文件本身，只能看源码。要看效果请 clone 后双击打开。

## 版本差异

| | v0 | v1 | v2 |
|---|---|---|---|
| 左栏结构 | 上 Bot / 下仓库，可折叠 | 同 v0，更接近 GitHub 侧栏 | 同 v0 |
| 主区骨架 | 简版 | 仿 GitHub | 仿 GitHub |
| 一级 tab | 无 | Code / 变更收件箱 / Agents / Issues / PRs / Actions / Insights | **Code / Issues / Pull requests / Actions / Projects / Security and quality / Insights** |
| README 区块 | 无 | 无 | **有**（文件表下方） |
| 右侧 About | 无 | 无 | **有**（描述 / Topics / Releases / Packages / Contributors / Languages） |
| 暗色主题 | 有 | 有 | 有 |

**v3 是 M4（`0.3.0`）的验收基线**（D29，2026-11-30 冻结）：每个屏幕、状态、弹窗、菜单、
空/错状态、动画与交互都必须在真数据上成立，逐行判据在 [22](../22-ui-parity-checklist.md)，
逐屏截图对等在 [`../shots/u09/`](../shots/u09/)。**v2 是 M1–M3 的基线**（与 7 个 tab 逐字一致），
只作为历史参照保留。原型里的 mock 数据是原型内容；产品里的真实数据由
[22](../22-ui-parity-checklist.md) 每行记录的协议方法与 proof artefact 提供
（[11](../11-m4-workbench-parity.md) 计划里的 `prototype/CONTRACT.md` 从未落地——清单取代了它）。

## 一个刻意保留的缺口

v2 严格按「7 个 tab」复刻，因此**变更收件箱没有入口**。它是产品的第一视图，但入口位置仍是待定项
（[../03-ui-spec.md](../03-ui-spec.md) §6 Q1）。要看收件箱的设计意图，请打开 v1。

## 截图

完整截图见 [`../shots/`](../shots/)：

- `shots/v2/` — 7 个页面 + Insights 子页 + 暗色
- `shots/v1/` — 含变更收件箱与 Agents 页
- `shots/v0/` — 最初骨架

截图由浏览器实际渲染后抓取。**注意**：抓取时需屏蔽浏览器插件注入的浮层（如翻译插件的
`YD-*` 节点），否则截图里会出现非页面元素的遮挡。
