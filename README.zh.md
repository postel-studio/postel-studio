<div align="center">

<img src="https://raw.githubusercontent.com/postel-studio/postel-studio/main/docs/media/01-bot-chat.png" alt="Postel Studio：Boot 对话、Markdown 渲染、右侧详情栏" width="880">

<h1>Postel Studio</h1>

<p><b>仓库就是主体，Bot 是你的同事。</b><br>
本地内核 + 一个网页工作台。你把活派给 Bot，Bot 在<b>自己的 git 检出</b>里干活，<br>
交回候选 diff；被保护的动作（比如 <code>git push</code>）在执行之前就被拦下。</p>

[![CI](https://github.com/postel-studio/postel-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/postel-studio/postel-studio/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/postel-studio?color=blue)](https://pypi.org/project/postel-studio/)
[![Python](https://img.shields.io/badge/python-3.12-blue)](pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

</div>

> 状态：**M4 已交付**（`v0.4.4` — schema v13，从 `v0.3.0`/v10 与 `v0.2.0`/v7 原地升级并留下
> `.vN.bak` 快照，口径见[升级指南](docs/upgrade-guide.md)）。

---

## 它是什么

不是"聊天框里挂一个 agent"，而是把 **仓库** 当成第一视图的工作台：

| | |
|---|---|
| **一个仓库 = 一个群聊 + 一套代码视图** | Bot 住在仓库里，不是住在编辑器的侧栏里 |
| **每个 Bot 有自己的检出** | 一个 Bot 可以拥有多个（跨仓库）检出；`workspace` 是指针，跑之前读它决定工具根 |
| **动作在执行前过闸** | 权限阶梯 L0–L2+ 决定它能不能改文件、能不能推；越界的命令**根本不会跑** |
| **人负责拍板** | 候选 diff、逐轮评审、集成到 main —— 都是人的动作，Bot 只交候选 |

它**不是**：IDE 插件、远程沙箱、聊天机器人框架。模型是插进来的（任何 OpenAI 兼容端点）。

## 一张图看懂

```mermaid
flowchart LR
  U[人<br/>浏览器] -->|WebSocket 帧| K[本地内核<br/>FastAPI + 状态根]
  K -->|构造 run| R[Bot 运行时<br/>工具循环 + 审批门]
  R -->|受限的工具| W[git 检出<br/>每个 Bot 各自一份]
  W -->|候选 diff| H[评审 / 集成<br/>人拍板]
  R -->|一次 HTTP| M[(模型提供商<br/>OpenAI 兼容)]
  K --- DB[(SQLite<br/>schema v13)]
```

一条请求的完整路径、每一层允许 import 谁，都在[代码地图](docs/codemap/)里，**由 CI 强制执行**。

## 现在能做什么

<table>
<tr>
<td width="50%"><img src="https://raw.githubusercontent.com/postel-studio/postel-studio/main/docs/media/03-group-broadcast.png" alt="群聊广播：不 @ 就是全员各答一条"></td>
<td width="50%"><img src="https://raw.githubusercontent.com/postel-studio/postel-studio/main/docs/media/02-approval.png" alt="审批卡：允许 / 本回合不再问 / 拒绝"></td>
</tr>
<tr>
<td><b>群聊是广播，不是私聊</b><br>不 @ 任何人 → 群里每个 Bot 各答一条；@ 了谁 → 只有他答。输入条明示「全员 3 个」。</td>
<td><b>动作在执行前过闸</b><br>高风险工具调用停下来等人：允许 / 本回合不再问（同类不再弹）/ 拒绝。</td>
</tr>
<tr>
<td><img src="https://raw.githubusercontent.com/postel-studio/postel-studio/main/docs/media/04-repo-code.png" alt="仓库视图：真实文件树、提交、语言占比"></td>
<td><img src="https://raw.githubusercontent.com/postel-studio/postel-studio/main/docs/media/05-models.png" alt="设置 → 模型：提供商列表与默认模型"></td>
</tr>
<tr>
<td><b>仓库视图是真的</b><br>文件树、提交、贡献者、语言占比都来自本地 git 与内核，不是画的。</td>
<td><b>模型在这里配</b><br>提供商 + 每个模型的能力；密钥只进保险库，永不回显。</td>
</tr>
</table>

<img src="https://raw.githubusercontent.com/postel-studio/postel-studio/main/docs/media/06-bot-panel.png" alt="Bot 右侧详情：工作区、角色、权限、模型" width="880">

Bot 的右侧详情就是它的档案：工作区（它现在站在哪个检出）、角色（manager / worker）、权限（L2）、
模型与推理档位、审批模式 —— 全部可点、全部落库。

## 快速开始

```bash
uvx postel-studio serve      # 装到临时环境直接跑
# 或者装成常驻命令
uv tool install postel-studio && postel-studio serve
```

内核只监听 `127.0.0.1`，默认挑一个空闲端口：

```text
Postel Studio 内核 v0.4.4 已启动
  地址     http://127.0.0.1:40905
  健康检查 http://127.0.0.1:40905/api/health
  状态根   /home/you/.postel
Ctrl+C 停止
```

打开 `地址` 那一行，然后三步：

1. **设置 → 模型**：填一个 OpenAI 兼容端点（地址 + 密钥），再加一个模型（或点「获取可用模型」真探一次）。
2. **左栏 → 添加仓库**：点「浏览…」选一个本地目录，它会自己认出仓库根、默认分支和上游。
3. **在仓库里新建一个 Bot**（自动绑定这个仓库），然后给它派活；它在自己的检出里干活，改完交候选 diff。

没有 `uv`？`pip install postel-studio` 之后再 `postel-studio serve` 是一样的。

## 安全模型

| 阶梯 | 能做什么 | 典型用途 |
|---|---|---|
| `L0` | 只读 | 查代码、出主意 |
| `L1` | 改文件，不能推 | 默认的 worker |
| `L2` | 改 + 推分支（`git push origin <branch>`） | 自主提候选 |
| `L2+` | 加上受控的破坏性操作 | 需要显式批准 |

再加两条**正交**的：

- **角色** `manager` / `worker`：管的是工作台自身（Bot、群聊、仓库、成员），不是文件；
- **按仓库授权**：有效权限 = `min(本 Bot 阶梯, 该仓库授权)` —— 一个 L2 的 Bot 在只授了 L1 的仓库里推不动。

受保护路径（`.github/`、`LICENSE`、`release/` 等）在任何模式下都要人点。

## 质量

这个仓库的规矩是：**不能失败的检查不算检查**。

| | |
|---|---|
| `bash scripts/check.sh all` | 3071 个测试 + mypy strict + ruff + secrets + 层依赖 + 文档 + 代码地图 |
| 反向注入 | 每条关键约束都有一条"把它改坏，测试必须红"的用例；改不红就是测试失效 |
| 浏览器验收 | 30 个脚本，真 Chrome + 真内核 + 真 WebSocket；截图差异阈值 0.5% |
| 覆盖率 | 89.8%（下限 60%，CI 守） |
| schema | v13，迁移留 `.vN.bak` 快照，回滚有可执行步骤 |

`postel-studio doctor` 逐项自检（状态根、内核、端口、数据库、仓库、git、凭据、日志），只读、
不创建任何东西。升级前 `postel-studio backup` 出可校验快照，`restore --check` 先验证再动手。

## 布局

```text
src/postel_studio/
├── api/               # 内核：HTTP、WebSocket 网关、帧、服务
├── domain/            # 实体与纯函数（Repo、Bot、id、origin 归一化）
├── gitops/            # 唯一 spawn git 的地方
├── runtime/           # 工具循环、审批门、工具注册表（每个 run 一个根）
├── storage/           # 状态根、SQLite schema 与迁移
└── web/               # 单页工作台（没有前端构建链）
tests/                 # 真 git、真 SQLite、真 WebSocket 帧
tools/acceptance/      # 真浏览器验收（Chrome + puppeteer-core）
scripts/               # 质量门禁与端到端验收
docs/                  # 设计、切片规格、代码地图
```

## 文档

- **[代码地图](docs/codemap/)** —— 改代码从这里进：谁依赖谁、每个模块为什么这么做、什么看起来能改其实会坏。
- **[设计文档](docs/design/)** —— 产品*应该*是什么；与代码地图冲突时以源码注释为准，然后修地图。
- **[升级指南](docs/upgrade-guide.md)** —— 备份、升级、回滚，附真实命令输出。
- **[验收基线](docs/design/22-ui-parity-checklist.md)** —— 310 行可执行的 UI 对照表。

## 状态

M4 已交付：真模型跑通、群聊广播、多检出工作区、按仓库授权、Markdown 渲染、审批节流。
下一步是 M5（导入/导出、密度与语言、更多远端适配器）。已知缺口写在
[清单](docs/design/22-ui-parity-checklist.md) 的 `todo` / `n/a` 行里，不藏在别处。