# 贡献指南

## Language

Repository artifacts are **English**: commit messages, pull request descriptions and new
documents (S6.6 onward). This file, the design notes and the code map are still being migrated —
they keep the language they were authored in until translated as a whole. Do not create parallel
bilingual copies, do not rewrite git history, and never change a number while translating.
Full policy and migration phases: [`docs/LANGUAGE.md`](docs/LANGUAGE.md).

## 质量门禁（唯一标准）

本地与 CI 跑同一份脚本，**不允许分叉**：

```bash
bash scripts/check.sh fast     # 快门禁：lint | format | types | docs | layers | codemap | secrets（秒级，无 pytest）
bash scripts/check.sh test     # 只有 pytest（并行 -n auto --dist loadfile）
bash scripts/check.sh all      # = fast + test（缺省目标，收尾前跑一次）
bash scripts/check.sh lint     # 单项：lint | format | types | test | docs | layers | codemap | secrets
bash scripts/check.sh build    # 打包冒烟（不在 all 里：慢，且需要 dist/）
```

**怎么用**：迭代时跑 `fast`（**实测 1.04 s**，暖缓存；冷缓存也在 10 s 内），它覆盖了 ruff / mypy /
文档 / 层 / 代码地图 / 凭据这些「每一刀都在犯」的错，唯独不跑 pytest；**收尾前在最终的树上跑一次
`all`**（实测 **107.9 s**，其中 105.6 s 是测试门）。这一刀之前 `all` 是 **5:06**——因为 99.8% 的墙钟
时间花在单进程跑 2400+ 个用例上（基础树上 300.49 s；把并行参数拿掉重测是 316.0 s）。

**CI 跑什么**：`bash scripts/check.sh fast` + `bash scripts/check.sh test`（外加打包冒烟）。
CI 不再内联抄一份命令——抄一份就会和本地分叉（C07 之前 CI 少了本地的并行参数，一直比本地慢 3 倍）。
失败时看日志里的 `❌ <gate>` 那一行定位，而不是 CI UI 的 step 名。

**为什么测试门是 `--dist loadfile` 而不是 `load`**：`loadfile` 保证**同一个文件**的用例落在同一个
worker 上，模块级夹具、同文件内的顺序依赖、`tests/test_reverse_checks.py` 的源码副本 harness 因此
保持串行语义；`load` 会按用例切分，更快（实测 49 s vs 102 s）但会打散同文件顺序——一个偶发红的
顺序依赖套件比一个慢的套件糟得多。**不要把 `loadfile` 改成 `load`。**

| 门禁 | 工具 | 失败即阻断 |
|---|---|---|
| lint | `ruff check` | 是 |
| format | `ruff format --check` | 是 |
| types | `mypy --strict` | 是 |
| test | `pytest --cov -n auto --dist loadfile`，覆盖率下限 60% | 是 |
| docs | `scripts/gate-docs.py`：相对链接 / 锚点 / `#L` 行号 / 模块行数表 / 页面 id 一致性 / 行内 `file.py:NNN` 落点 / **符号优先引用 `path.py::symbol`**（AST）/ 表格与模块页的符号↔行 | 是 |
| layers | `scripts/gate-layers.py`：只许向下 `import`，新模块必须在 LAYERS 里登记 | 是 |
| codemap | `scripts/gate-codemap.sh`：动了 `src/`、`tests/` 就必须动 `docs/codemap/` | 是 |
| secrets | 真实凭据形态扫描 + 与 `.env` 逐值比对 | 是 |
| build | `uv build` + 装进干净虚拟环境跑 `postel-studio version` | 仅 CI + 手动 |

- `pre-commit` 钩子只跑快的几项（lint / format / docs / layers / codemap / secrets），完整门禁留给 CI。
- 配置全部在 `pyproject.toml`，CI 用 `uv sync --frozen` 保证依赖可复现。

## 证据：不贴数字，贴命令

**这一条从 C07 起是约定**：规格与 PR 体里的门禁数字**不许粘**。粘一次，下一次 rebase 就过期，
然后产生一个"刷新证据"的提交——它不改变任何产品行为，只让历史变长（C02–C05 各有 1–2 个）。

```bash
uv run python scripts/evidence.py c01     # 跑该切片声明的证据命令，打印紧凑摘要
uv run python scripts/evidence.py --list  # 有哪些切片登记了证据
```

输出是**可引用的**：一个切片在 `scripts/evidence/<slice>.toml` 里声明自己的命令（一次一文件，
不动别人的），`evidence.py` 跑完只保留判定行（`N passed` / `FAILED` / `✅` / `CHECK`）并归一化
掉计时、临时路径、端口、pid、覆盖率百分比，最后给一个 `digest sha256:…`。
**同一个树连跑两次摘要逐字节相同**（`--selftest` 与真实 registry 都验过）；真的有东西变了摘要才变
（改一条断言 → 计数变 → 摘要变）。任何一条声明的命令失败，`evidence.py` 退出码非零。

所以规格里写：

```text
$ uv run python scripts/evidence.py c01
digest sha256:2f634c2fd518b306 · commands 2 · failed 0
```

**例外**：`red-before` / 注入失败的原始输出**仍然要贴**（09 §3.4）——那是"被修掉的那个失败"，
没有修复就没法再生成，性质与门禁摘要不同。贴的是失败本身，不是通过的计数。

### 证据块是**渲染**出来的，不是粘的（C12）

规格里的 `<!-- evidence:begin -->` / `<!-- evidence:end -->` 之间**只由脚本写**：

```bash
uv run python scripts/spec.py new C13 "the next chore"   # 骨架（含必备章节与 markers）
uv run python scripts/spec.py render C13                 # 只填 markers 之间，块外一个字节不动
```

`render` 把四个来源各取一次：digest 来自 `scripts/evidence.py <slice>`（registry 不存在就如实写
`no registry`，不编）、`git log --oneline` 与 `git diff --stat` 来自 git、反向注入条数来自
`tests/test_reverse_checks.py`、验收清单计数来自 `tools/acceptance/u00_coverage.mjs`（存在才跑）。
同一个树连跑两次**逐字节相同**；块外的东西（症状、决策、red-before、未做的项）仍然是手写的——
那是判断，不是推导。

**为什么**：手抄的计数在 rebase 后必然过期，然后产生一个"刷新证据"的提交（最近 300 个提交里
58 个是这一类）。渲染把它变成零成本：`spec.py render <ID>` 一条命令，diff 只可能在 markers 之间。

离线可用：`evidence.py` 把 `uv run python|pytest …` 换成当前解释器，并钉住 `UV_OFFLINE=1` /
`NO_COLOR` / `COLUMNS` / `PYTHONHASHSEED`，所以它在干净 checkout、worktree、无网络、无模型凭据的
环境里都能跑（Agent 就是在那里跑它）。

## 覆盖率

当前下限 **60%**（M1 起步）。随 Issue 推进逐步上调；**任何新模块必须自带测试**，不允许先合并空实现。

## 测试约定

- 真实行为优先：git / ACP / worktree 必须用真实临时仓库或真实子进程，**不得只用 mock**。
- 需要真实 Agent（opencode / dsh / pi）的用例用 `@pytest.mark.real_agent`，缺失时 skip 而非失败。
- 慢集成测试用 `@pytest.mark.slow`。
- 断言要精确：禁止 `assert a or b` 这类等价于没断言的写法。
- **反向验证**：给一条安全/契约约束加测试时，顺手在 `tests/test_reverse_checks.py` 的
  `INJECTIONS` 里加一行"注入这个缺陷 → 这条测试必须红"。原因见
  [06-pitfalls T23/T30](docs/codemap/06-pitfalls.md)：**没被反向验证过的测试可能只是装饰品**
  （S3 就抓到一条：把超时改成 0 也还是绿的）。

## 浏览器验收（不在门禁里，改了前端就得手动跑）

前端 DOM 行为是 pytest 覆盖不到的那一块（[06 T9](docs/codemap/06-pitfalls.md)）。改动页面后：

```bash
node tools/acceptance/s3_bind.mjs      # 真 Chrome + 真内核 + 读真 DOM
node tools/acceptance/s4_branches.mjs
node tools/acceptance/s5_diff.mjs
node tools/acceptance/s6_bots.mjs
node tools/acceptance/s7_worktree.mjs
```

它**不进依赖、不跑 CI**，缺 Chrome / puppeteer-core 时会打印 `SKIP …` 并以 0 退出。
用法与覆盖范围见 [`tools/acceptance/README.md`](tools/acceptance/README.md)。

M1/M2/M3 的全链路验收（真内核 + 真 git + 真 WS 帧 + isolated `POSTEL_HOME`）有单独三条命令，
改了后端/协议也要跑。它们**不需要任何模型凭据、不联网**：内核是真的，模型由 plan 驱动的
R02 `FakeProvider` 回答（[A02](docs/design/issues/A02-acceptance-native.md)）；真模型那一步是
`POSTEL_ACCEPT_REAL_MODEL=1` 的 opt-in，没开就打印 `SKIP 真模型: <原因>`。

```bash
uv run python scripts/accept_m1.py    # 必须 exit 0 且打印 M1 OK（8/8 步 + 家具）
uv run python scripts/accept_m2.py    # 必须 exit 0 且打印 M2 OK (10/10 steps)
uv run python scripts/accept_m3.py    # 必须 exit 0 且打印 M3 OK (5/5 steps)
```

## 代码地图（改代码前先看，改完代码必须更新）

[`docs/codemap/`](docs/codemap/) 是代码的自上而下索引：每个模块为什么长这样、改一处还要连带
检查什么、哪些地方看起来能改其实改了会坏。它**不是**设计文档——`docs/design/` 说「应该是什么」，
代码地图说「现在实际是什么」。

> **这条是门禁，不是建议。** 本仓库是 Agent 产出的代码为主、人类审查为辅的工作方式：
> 没有地图，下一个人（或下一个 Agent）只能靠读全部源码来理解改动，diff 小也没用。
> 所以 `src/`、`tests/` 有任何改动而 `docs/codemap/` 零改动时，**`check.sh` 与 CI 直接失败**。

命令：`bash scripts/check.sh codemap`（相对 `main` 比对；含未提交改动）。

**每次改代码，按下表对照一遍**（详见 [codemap §维护规则](docs/codemap/README.md#维护规则合并前的硬要求)）：

| 你动了什么 | 必须更新 |
|---|---|
| 新增模块 / 新增文件 | 新增 `docs/codemap/03-modules/<name>.md`，并挂进 `README.md` 的阅读顺序树 |
| 新增/删除/重命名公开函数、类、常量 | 该模块页的「符号表」；**行号**跑 `docfix tables` 生成（见下），不要手改 |
| 改变跨模块调用关系 | `02-layers.md` 的允许边表；违例会被 §02 的可执行检查抓住 |
| 新增 HTTP 路由 / WS 帧类型 / 错误码 | `01-overview.md` 的请求路径 + `04-capabilities.md` 对应条目 |
| 改动令牌、路径、日志、权限相关行为 | 逐条过 `05-change-impact.md` 的**安全红线** |
| 修掉一个陷阱 | `06-pitfalls.md` 标「已修 + 怎么修的」，**不要删条目** |
| 遇到花 >15 分钟才搞明白的事 | `06-pitfalls.md` 新增一条 |
| 只是格式化 / 改注释错字 | 不需要动地图，但 PR 描述里写一行 `codemap: N/A - <原因>` |

**行号是 Map 里最容易腐坏的部分。** 行号一变，模块页就撒谎；撒谎的地图比没有地图更危险。
但从 C12 起它**不再靠手改**——三份可推导事实各有生成器（`scripts/docfix.py`）：

```bash
uv run python scripts/docfix.py refs      # 行内 `file.py:NNN`：按 docs/codemap/.refs.json 重解析
uv run python scripts/docfix.py tables    # 模块行数表 + 符号表「行」列（按行号排序）
uv run python scripts/docfix.py seed      # 只在"今天的数字是对的"的树上重播种（refs 的来源）
uv run python scripts/docfix.py check     # = gate-docs.py（唯一校验路径）
```

**新引用一律写符号优先的形式**（`` `api/gateway.py::TicketRegistry.issue` ``）：它没有行号可漂，
由 `gate-docs.py` 通过 AST 校验；`docfix refs --expand` 可以给它补一个**生成出来的**定义行
（`` `api/gateway.py:65::TicketRegistry.issue` ``），展开形式里那个数字也是输出，不是人写的。

> **约定：新引用用 `::symbol`；行号是生成的输出，永远不手改。** 手改的行号 `docfix refs` 会覆盖掉，
> 而符号改名时它会**大声失败**（打印文档路径与符号），不会猜一个新位置。

**散文列仍然是手写的**：符号表的「做什么 / 谁在用」、行数表的「一句话」、哪些符号值得列出来——
这些是策展判断，`docfix tables` 一格都不碰。

> 判断标准：如果你改完之后，地图里描述的「怎么改、改哪里」已经不对了，那一刀就没做完。

## 提交约定

- 提交前 `scripts/check.sh` 必须全绿（含 codemap 门禁）。
- **不得**提交 `.env` 或任何凭据；已有门禁与钩子拦截。
- 一个 Issue 一个提交，提交信息引用 Issue 编号。

## 分支与 PR 流程

**不直接推 `main`。** 每个改动走特性分支 + PR：

```bash
git checkout -b <type>/<short-slug>     # docs/security-data-api, feat/i01-kernel, fix/...
# ... 改动 ...
bash scripts/check.sh                   # 本地门禁
git commit -m "<type>: <summary>"
git push -u origin <branch>             # 推分支，不推 main
# 用 GitHub API 或网页创建 PR 到 main
```

- PR 必须等 `ci` 工作流通过（`pull_request` 触发，与本地同一份门禁）。
- 合并前自查 `docs/design/05-security.md` §7 的验收清单。
- 分支命名：`type/slug`，`type` ∈ `docs` / `feat` / `fix` / `ci` / `chore`。

> **为什么不用直推**：私有仓库当前**不支持分支保护**（需 GitHub Pro 或转公开）。
> 也就是说 `main` 在服务端没有任何强制约束，唯一能防住误操作的就是这个流程约定本身。
> 转公开或升级计划后应补上分支保护：要求 PR + CI 通过才能合并。

## 开发顺序

见 [docs/design/04-task-breakdown.md](docs/design/04-task-breakdown.md)。按 Issue 编号顺序推进，不做横切。
