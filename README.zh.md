# Postel Studio

> 以仓库为第一视图的 Agent 工作台。
> 状态：**M4 已交付**（`v0.4.2` — schema v13，从 `v0.3.0`/v10 与 `v0.2.0`/v7 原地升级并留下 `.vN.bak` 快照，
> 口径见[升级指南](docs/upgrade-guide.md)）：本地内核 + 工作台页面，能绑仓库、
> 给 Bot 派活、审它的候选 diff 并批准；带崩溃恢复、执行前的越权拦截（`git push` 根本不会跑）、
> 可见的上下文注入、可读的空态/错误态，以及只读的 `postel-studio doctor`。
> 一条命令验收，**离线、免凭据**：`uv run python scripts/accept_m1.py`（M1）、
> `scripts/accept_m2.py`（M2）、`scripts/accept_m3.py`（M3）。三个脚本都用真内核 + 真 WebSocket
> 帧 + 注入的假模型 provider，不需要网络、凭据或任何外部程序；真模型那一轮要显式开
> （`POSTEL_ACCEPT_REAL_MODEL=1`），没开就打印 `SKIP 真模型: …`，绝不静默放过。
> 派活由进程内的原生 runtime 执行（`runner.py` → `runtime/loop.py`），没有子进程 agent。
> 切片总数为 20（见 [任务拆解](docs/design/04-task-breakdown.md)）。

不是又一个 AI IDE，也不是又一个 Git 客户端，而是 **Agent 时代的 Git 工作台**：
人在仓库全景里派活、看 diff、做验收，Bot 在仓库里常驻、认领工作、产出候选变更。

## 安装

不用 clone：`uvx` 把发布到 PyPI 的包装进临时环境直接跑。

```bash
uvx postel-studio serve
```

想要常驻命令，用 `uv` 装一次工具：

```bash
uv tool install postel-studio
postel-studio serve
```

机器上没有 `uv`？`pip install postel-studio` 再 `postel-studio serve` 是兜底。（clone 仓库 +
`uv sync` 是下面「开发」那一节的贡献路径，不是安装路径。）

内核只监听 `127.0.0.1`，默认自动挑空闲端口（`--port 0`；想固定就传 `--port 7777`）。
`postel-studio --version` 打印你装的是哪个版本；`v0.4.2` 启动后会打印：

```text
Postel Studio 内核 v0.4.2 已启动
  地址     http://127.0.0.1:40905
  健康检查 http://127.0.0.1:40905/api/health
  状态根   /home/you/.postel
Ctrl+C 停止
```

浏览器打开 `地址` 那一行就是工作台：左栏绑定仓库，然后给 Bot 派活。`Ctrl+C` 停内核；状态存在
`$POSTEL_HOME`（缺省 `~/.postel`）。

哪里看着不对，跑 `postel-studio doctor`：逐项打印 状态根 / 内核 / 端口 / 数据库 / 已绑仓库 /
git / Agent / 日志 / `.env`，每项带一行修法，只有真的坏了才退出非零；它只读，绝不会替你创建
状态根。

升级之前先备份，恢复也只要一条命令：

```bash
postel-studio backup                              # 带 checksum 清单的备份（数据库快照 + transcripts + 账户文件）
postel-studio restore --check ~/.postel.backups/20261130T060000Z
postel-studio restore ~/.postel.backups/20261130T060000Z   # 或 state.db.v9.bak 回退一次升级
```

备份**不含** vault（GitHub token 在那里，故意不拷）。迁移失败会退回上一个 schema；比内核新的库会被
拒绝，而不是硬写进去。完整步骤与真实命令输出见英文页 [docs/upgrade-guide.md](docs/upgrade-guide.md)
（新文档用英文，见 [docs/LANGUAGE.md](docs/LANGUAGE.md)）。

## 设计文档

设计先于实现，全部在 [`docs/design/`](docs/design/)：

| 文档 | 内容 |
|---|---|
| [01-requirements](docs/design/01-requirements.md) | 定位、15 项已定决定、权限模型、记忆四层、连接能力事实基线 |
| [02-architecture](docs/design/02-architecture.md) | 进程模型、Cordis 风格模块划分、统一 Bot 运行时接口 |
| [02b-protocol](docs/design/02b-protocol.md) | 前端↔内核、内核↔PI 的帧契约 |
| [03-ui-spec](docs/design/03-ui-spec.md) | 仿 GitHub 的仓库页规格 |
| [04-task-breakdown](docs/design/04-task-breakdown.md) | M1~M3 里程碑与 21 个垂直切片 |
| [issues/](docs/design/issues/) | 每个切片一个文件：背景、验收、涉及文件、测试、禁止事项 |
| [prototype/](docs/design/prototype/) | 可点击的 HTML 原型（浏览器直接打开） |

改代码之前先看 [**代码地图**](docs/codemap/)（自上而下索引）：设计文档说「应该是什么」，
代码地图说「现在实际是什么、为什么和当初想的不一样」。

| 文档 | 回答什么 |
|---|---|
| [README](docs/codemap/README.md) | 怎么读这份地图；按目的跳转 |
| [01-overview](docs/codemap/01-overview.md) | 现在有什么、一次请求的完整路径 |
| [02-layers](docs/codemap/02-layers.md) | 谁能 import 谁（含可执行检查） |
| [03-modules/](docs/codemap/03-modules/README.md) | 逐模块：职责、关键决策、被推翻的方案 |
| [04-capabilities](docs/codemap/04-capabilities.md) | 按用户可见能力反查代码位置 |
| [05-change-impact](docs/codemap/05-change-impact.md) | 改 X 还要连带检查哪些 Y |
| [06-pitfalls](docs/codemap/06-pitfalls.md) | 看起来能改、改了会坏的地方 |

## 目录结构

```text
postel-studio/
├── .env                 # 本地密钥，已被 .gitignore 排除
├── .github/workflows/   # ci.yml（质量门禁）、publish.yml（tag 触发发布）
├── docs/codemap/        # 代码地图：自上而下索引「代码现在是什么、为什么」
├── scripts/check.sh     # 统一质量门禁（本地与 CI 同一份）
├── src/postel_studio/   # 包源码
├── tests/               # 测试
├── pyproject.toml       # 包名 postel-studio，入口脚本 postel-studio
└── uv.lock
```

## 开发

```bash
uv sync                      # 创建 .venv 并安装（editable）
bash scripts/install-hooks.sh # 装提交钩子（.git/hooks 不进 git，每台机器装一次）
uv run postel-studio         # 运行入口
bash scripts/check.sh        # 质量门禁：lint + 格式 + 类型 + 测试 + 代码地图 + 凭据
```

依赖统一用 `uv add <pkg>` 管理，不要手改 `pyproject.toml` 再去 `pip install`。

**改了 `src/` 或 `tests/` 就必须更新 [`docs/codemap/`](docs/codemap/)**，否则门禁会失败。
这条规则是为了让下一个人（或下一个 Agent）读得懂你的改动，不是形式主义。

## 约定

- **包名**：安装名 `postel-studio`（连字符），导入名 `postel_studio`（下划线）。
- **分支**：默认 `main`，已跟踪 `origin/main`。
- **密钥**：只放 `.env` 或本机凭据里，绝不提交；`.env` 已在 `.gitignore`。
- **提交前**：`scripts/check.sh` 必须全绿（pre-commit 钩子会拦截 lint/format/代码地图/凭据问题）。

## 致谢

产品的设计语言与 Agent 内核架构参考了 [Rakazo](https://github.com/elie222/rakazo)（Apache-2.0，
Copyright 2026 Inbox Zero Inc.）。思路在我们的 Python 栈里重新实现，不包含 Rakazo 源码；
借鉴范围与原创边界见 [NOTICE](NOTICE) 与
[docs/design/12-rakazo-borrowing.md](docs/design/12-rakazo-borrowing.md)。

## 仓库

- https://github.com/postel-studio/postel-studio （私有，完成一轮开发后再考虑开源）