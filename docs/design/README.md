# Postel Studio · 设计文档

> 讨论定稿 v1 · 2026-11-26
>
> 语言：本文档仍是中文（原文即证据，整篇翻译排期见 [`docs/LANGUAGE.md`](../LANGUAGE.md)）；新文档用英文。

| 文档 | 内容 | 对应讨论阶段 |
|---|---|---|
| [01-requirements.md](01-requirements.md) | 定位、已定决定（D1~D15）、权限模型、记忆四层、连接能力、MVP 边界、悬空问题 | 阶段 1 需求 |
| [02-architecture.md](02-architecture.md) | 进程模型、Cordis 风格模块划分、统一 Bot 运行时接口、工作区隔离、接入层、落盘 | 阶段 2 方案 |
| [02b-protocol.md](02b-protocol.md) | 三层协议（前端↔内核 / 内核↔PI）、帧格式、订阅、权限往返、禁止事项 | 阶段 2 通信契约 |
| [03-ui-spec.md](03-ui-spec.md) | 仿 GitHub 的仓库页规格、产品区区分、交互与验收口径 | 阶段 2 UI |
| [04-task-breakdown.md](04-task-breakdown.md) | M1~M3 里程碑、依赖图、21 个垂直切片 | 阶段 3 拆解 |
| [05-security.md](05-security.md) | 威胁模型、认证、权限、输入校验、密钥管理、供应链、隐私、PR 验收清单 | 阶段 2 安全底线 |
| [06-data-model.md](06-data-model.md) | 五个实体、字段与约束、状态机、关系、落盘一致性、迁移 | 阶段 2 数据 |
| [07-api-contract.md](07-api-contract.md) | 方法清单、错误码表、请求/响应、事件、兼容演进 | 阶段 2 接口 |
| [11-m4-workbench-parity.md](11-m4-workbench-parity.md) | M4：与原型对齐的 UI 契约、Bot 协作（workstream / 提交 / 返修）、评审自动化与权限配比 | 阶段 4 M4 设计 |
| [12-rakazo-borrowing.md](12-rakazo-borrowing.md) | Rakazo 借鉴记录：参考了哪些设计/内核思路、在 Python 里如何重写、原创边界与署名 | 阶段 4 借鉴与署名 |
| [13-rakazo-protocol.md](13-rakazo-protocol.md) | Rakazo 协议解剖（contracts / oRPC / 事件 / runtime / approvals / groups）与 Postel fork 的增删计划 | 阶段 4 决策：基于 Rakazo |
| [14-agent-comment-markers.md](14-agent-comment-markers.md) | Agent 评论标记（GitHub 隐形的 `<postel-…>` 标签）、渲染管线与已删除 Bot 的历史/墓碑处理 | 阶段 4 协议设计 |
| [15-build-plan-70.md](15-build-plan-70.md) | 通往 70–80% 完整产品的构建计划：目标定义、原生 runtime 移植、PRP 适配链、ACP 删除、切片与依赖 DAG、里程碑 | 执行契约 |
| [16-runtime-design.md](16-runtime-design.md) | 原生 agent runtime（P02）：契约/事件、turn loop、三家 provider 适配、工具与审批、会话/压缩、调度与安全边界 | E0 设计冻结 |
| [17-remote-protocol.md](17-remote-protocol.md) | PRP 远端协议 + 内置 loopback MCP server + GitHub OAuth + 评论标记/删除 Bot（P03） | E0 设计冻结 |
| [18-schema-v8.md](18-schema-v8.md) | Schema v8 迁移与协议增补（P04）：表、索引、迁移、RPC/事件/错误码 | E0 设计冻结 |
| [19-repo-domain.md](19-repo-domain.md) | Repo 域状态机（P05）：worktree/workstream/submission/review、auto 门禁与保护路径、ff-only 集成 | E0 设计冻结 |
| [20-design-freeze.md](20-design-freeze.md) | E0 设计冻结清单：已定决策、未决问题、验收与变更控制（P06） | E0 设计冻结 |
| [21-prp-adapter-seam.md](21-prp-adapter-seam.md) | PRP 适配器接缝（G07）：新增 Gitee/GitCode 适配器要实现什么、conformance runner 强制什么、加一个适配器的步骤（设计说明，无实现） | M3 车道 B |
| [22-ui-parity-checklist.md](22-ui-parity-checklist.md) | UI 对等清单（U00）：把 v3 原型拆成逐项可验收的行（视图/状态/弹窗/交互/动画/视觉 token），每行带 ID、归属切片与证明方式；D29 的 100% 对等门禁就按这张表逐行判定 | M4 UI 车道（D29 门禁） |

## 用户文档

| 页面 | 内容 |
|---|---|
| [upgrade-guide.md](../upgrade-guide.md) | 备份 → 升级 → 恢复 → 回退：真实命令与真实输出（D05），含 `.vN.bak` 保留策略 |

## 原型

**当前基线：v3**（D29 冻结的验收基线，2026-12-02）。按真实 GitHub 的结构与信息架构 +
Rakazo 派生的视觉语言：chat-first 外壳、Bots / 群聊 / 仓库三段左栏、仓库第一个 tab 是 Bots。
`0.3.0` 的逐屏对等证据在 [`shots/u09/`](shots/u09/)（32 个 parity case，见 [U09](issues/U09-parity-gate.md)）。

![Code 页（v3 原型）](shots/u09/parity/1440x900/dark/code/prototype.png)

| 版本 | 文件 | 说明 |
|---|---|---|
| **v3（当前基线）** | [`prototype/postel-studio-proto-v3.html`](prototype/postel-studio-proto-v3.html) | M4 验收基线（D29）：chat-first 外壳 + 仓库视图 + 本地提交/评审 + 收件箱；逐屏对等见 [22](22-ui-parity-checklist.md) |
| v2（M1–M3 基线） | [`prototype/postel-studio-proto-v2.html`](prototype/postel-studio-proto-v2.html) | 7 个一级 tab，不含 Agents |
| v1 | [`prototype/postel-studio-proto-v1.html`](prototype/postel-studio-proto-v1.html) | 含变更收件箱与 Agents 页 |
| v0 | [`prototype/v0/postel-studio-proto.html`](prototype/v0/postel-studio-proto.html) | 最初骨架，仅留档 |

直接用浏览器打开即可，无需构建。版本差异与注意事项见 [`prototype/README.md`](prototype/README.md)。
截图见 [`shots/`](shots/)（由浏览器实际渲染后抓取）。

## 事实基线

本文档中所有关于外部产品的陈述都经过实际查证：

- GitHub 页面结构：取自真实页面存档与 OpenCLI 打开的真实站点
- Pi：本机实装 `@earendil-works/pi-coding-agent@1.6.1` 并核对导出面
- T3 连接能力：读其 `docs/internals/adding-a-provider.md` 与 `docs/user/providers-acp.md`
- 模型 provider：OpenAI Chat Completions 兼容协议的 SSE / `tool_calls` / `reasoning_content`
  行为按真实端点核对（实现见 `runtime/openai_chat.py`）

**历史探针（A03 标注：ACP 线已在 A01 删除，这些记录只解释 2026-11-26 的选型）**：

- OpenCode ACP：本机实装 1.19.6 并完成 `initialize` / `session/new` 握手
- DSH ACP：读安装包 `dsh-acp` / `dsh-acp-app` 的 README 与 `cordis.patch.yml`

**未经实测的推断在文中已显式标注为「待验证」。**
