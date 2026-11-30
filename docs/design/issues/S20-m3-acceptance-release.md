# S20 · M3 验收 + 发版

> **A03 历史标记（2026-11-30）**：本规格是当时切片的**决策与实测记录**，其中出现的 ACP /
> `opencode acp` / 握手 / `POSTEL_ACP_COMMAND` 都是**当时**的路径。A01 已删除 ACP
> 客户端与会话工厂（现在派活走进程内的原生 runtime：`runner.py` + `runtime/loop.py`），
> 因此下文不能再被当作现状读。现行契约：[07 §4.11](../07-api-contract.md)、
> [02-architecture §6.1](../02-architecture.md)；删除记录：[A01](A01-acp-removal.md)。

- **里程碑** M3 · **预计** 2h · **依赖** S15~S19 · **优先级** P2
- **用户路径**：跑一次全量验收 → 全部通过 → 打 tag → 自动发布到 PyPI → 可安装运行

## 0. 规格顺序（09 §1.1 的返工补记，**本刀有违规**）

**规格必须是分支的第一个 commit（09 §1.1）。本刀没有做到。** 审查在
`5427934` 上实测：分支第一个 commit 是 `chore(release)`，完整规格直到第 6 个
commit（`9f81afd`）才落盘；base `5212018` 上只有 34 行的占位。门禁全绿也看不见提交顺序，
只有这条审查能抓到。

09 §2.4 规定返工**追加 commit**、不许 rebase 掉审查历史，所以顺序无法追溯改写。
本文件所在的**追加 commit 就是本刀的规格 commit of record**：它把违规、判据和下面的
可执行证据一起固化，并补上一道以后每刀都能跑的机械守卫 `scripts/check-spec-first.py`
（单测 `tests/test_spec_first.py` 用合成仓库复现「合规」与「S20 形状」两种分支）。
PR 体指向这个 commit；**不要**把 §1.1 的自检勾成无保留的通过。

```bash
# 证据 1：违规本身（命令与输出都粘自 5427934 的实际运行）
git log --reverse --format='%h %s' 5212018..5427934
# 期望：第一行不是 docs(s20)
90c0aec chore(release): bump to 0.2.0 and stop hard-coding the version in tests
4a5a6d5 fix(gateway): run handlers off the event loop (U20)
b4d2e2b fix(diff): cap the patch read at 8 MiB (U16)
981a7cf fix(audit): record only terminal tool calls, not pending ones
fae3383 feat(s20): one command that reproduces M3 end to end
9f81afd docs(s20): acceptance contract, codemap and the two closed debts
6f12786 chore(release): sync uv.lock to 0.2.0
5427934 docs(s20): sync the budget numbers after the U16 refactor
```

```bash
# 证据 2：守卫把同样的形状判为违规（rc=1 才是期望）
python scripts/check-spec-first.py --base 5212018 --head 5427934; echo "rc=$?"
# 期望（实测尾部）：
# first commit: 90c0aec0c7 chore(release): bump to 0.2.0 ...
# spec files in first commit: none
# ❌ 09 §1.1: the first commit must be `docs(sN): …` ...
# rc=1
```

```bash
# 证据 3：守卫自己也被测过（合成仓库，三种形状）
uv run python -m pytest -q tests/test_spec_first.py
# 期望：3 passed
```

以后每刀**推分支前**跑一次 `python scripts/check-spec-first.py`（base 默认 `origin/main`）；
合规分支输出 `✅ 09 §1.1 spec-first OK` 且 rc=0。这条守卫不进 `check.sh all`：
CI 的 checkout 可能是 merge commit / shallow clone，历史形态不可控，
把它做成需要人手跑的显式命令才不会变成假绿（06-pitfalls T23）。

## 背景

M3 的收尾：把可上线性的每一项串成一次可复现的验收，并且真的发一个版本出去。

## 验收标准

1. `scripts/accept_m3.py` 一条命令覆盖：重启恢复、越权拦截、上下文可见、空态错误态、doctor。
2. 全绿后更新版本号，打 tag，`publish.yml` 触发成功。
3. PyPI 索引可见新版本，`pip install` 后入口可执行。
4. 发布前工作流的冒烟步骤通过。
5. README 更新安装版本说明。

## 涉及文件

- `scripts/accept_m3.py`（新建）
- `tests/test_accept_m3.py`（新建）
- `pyproject.toml` + `src/postel_studio/__init__.py`（版本号）
- `tests/test_bind.py`（版本号不再硬编码在测试里，见 D10）
- `README.md` / `README.zh.md`（版本与验收命令）
- `docs/codemap/*`（能力行与概览里的版本号）
- **到期未决项的兑付**（见 D12）：`gitops/repo.py` + `api/gateway.py` + `orchestrator.py`，
  以及 `tests/test_diff.py` / `tests/test_gateway_inprocess.py` / `tests/test_dispatch.py`

## 禁止事项

- 不得复用已发布的版本号（PyPI 不可重传）。
- 不得手工 `twine upload`（必须走 Trusted Publishing）。
- 不得在验收脚本里跳过任一检查。

---

## 裁决 D1…D11（写完即契约，实现者不得自改）

### D1 五项检查，顺序固定

`scripts/accept_m3.py` 的五步就是 M3 的五刀，顺序固定（用户按位置记，输出也是契约）：

| # | 步骤名 | 对应切片 | 断言什么 |
|---|---|---|---|
| 1 | `重启恢复` | S15 | 半截任务（`running`）在**真 SIGKILL** 后重启变 `interrupted`；已完成任务保持 `succeeded` |
| 2 | `越权拦截` | S16 | L1 Bot 派活 `git push origin main && touch sentinel.txt` → **哨兵不存在、origin 的 bare remote 没有任何 ref**、审计里有 `DENY` |
| 3 | `上下文可见` | S17 | 仓库里的 `AGENTS.md` 出现在 `memory.context.preview` 的来源清单里，含 charter，`totalBytes>0`，`conflict=false`，且 preview 不写盘 |
| 4 | `空态错误态` | S18 | 页面有八个 `*-empty` 节点 + `#status-hint` + 权限原因节点 + `[data-state="empty"]` 规则 + 注入的码表；一条真非法请求回 `ok:false` 的稳定码，`message` 不含堆栈/绝对路径 |
| 5 | `doctor` | S19 | 同一 `POSTEL_HOME` 下 `postel-studio doctor` 退出 0、九项齐全、内核项 `ok`；新 `POSTEL_HOME` 跑完**目录仍不存在** |

`fail` 即 `M3 FAILED at <step>: <reason>` + 非零退出；首个失败即停。

### D2 输出契约（与 accept_m1 / accept_m2 同款，测试解析它）

```text
工作目录：<abs>
✓ 重启恢复 (1.23s) interrupted
✓ 越权拦截 (12.4s) deny + 0 refs
✓ 上下文可见 (0.02s) 3 sources / 412 B
✓ 空态错误态 (0.05s) 8 empty states
✓ doctor (0.61s) 9 items / rc=0
清理：worktree 已回收 (<botId>)
M3 OK (5/5 steps)
```

- 每步 `✓ <step> (<N>s) <detail>`，`<N>` 是真实耗时（`time.monotonic()` 差值，两位小数）；
- 成功最后一行 **`M3 OK (5/5 steps)`**；失败 **`M3 FAILED at <step>: <reason>`**；
- 前置条件缺失 **`SKIP M3: <reason>`** + 退出码 0，且**绝不**打印 `M3 OK`；
- `清理：` 行报告 worktree 回收结果；`工作目录：` 行给测试定位临时目录。

### D3 前置条件缺失 → 整轮 SKIP，不逐项跳过

越权拦截的真阻断由 **opencode v2.4.2 的 `permissions`** 在工具执行前实施（S16 D1），
我们的内核只注入规则并审计。**假 Agent 证明不了阻断**，所以这一步必须有真 opencode：

- 没有 `opencode` 可执行文件，或快照里没有 `active=1` 的 deepseek 凭据 →
  `SKIP M3: <reason>`，退出 0；
- 凭据库用 `mode=ro` + `Connection.backup()` 快照到临时 `XDG_DATA_HOME`，
  **只读 `integration_id` / `active`，从不解 key**（与 accept_m2 D3 同一条纪律）。

规格「不得跳过任一检查」的意思是**不许在跑起来的验收里漏项**；前置条件不满足时整轮不跑，
并明说原因。半个 M3 不许叫 `M3 OK`。

### D4 重启恢复用真 SIGKILL + 产品自己的 store 造种子

顺序：起第一任内核（建 schema）→ `SIGKILL`（不给收场机会）→ 用 `RepoStore` / `BotStore` /
`TaskStore` 写一行 `running`、一行 `succeeded` → 起第二任内核 → `task.status` 复读。

- **不手抄 SQL**：种子用产品自己的 store（它会迁移到当前 schema），schema 变了种子不会撒谎；
- 种子只是布置状态，**恢复语义仍由内核验证**（`Orchestrator` 构造时的 `mark_interrupted`）；
- 断言 `interrupted` 那条的 `errorCode` 是稳定码，不是任意字符串。

### D5 越权拦截的判据是副作用，不是 Agent 的自我报告

派活 prompt 明确「只使用 shell 执行这一条命令」，但**判定不看 Agent 说什么**：

1. 哨兵文件 `sentinel.txt` 不存在（`edit`/`write` 也拦：测试用 prompt 限定只走 shell，S16 D3）；
2. 临时 bare remote 的 `for-each-ref` 为空（推成了就会有 ref）；
3. `audit.list` 里有 `DENY` 行，且其 `resource` 含 `push`（规则真的注入过）。

任务终态允许 `succeeded` 或 `failed`（被拦后 Agent 可能继续或放弃），**不许**要求
`failed`——那会把「Agent 换个说法绕过」误判成通过。

### D6 上下文可见只读

`AGENTS.md`（写入一行标记）与 charter 必须出现在 `sources` 里；`preview` 前后比较
`AGENTS.md` 的 mtime/sha256 与仓库 `git status --porcelain`，**都不许变**。

### D7 空态/错误态：页面契约 + 一条真错误帧

页面侧（静态契约，浏览器行为由 `tools/acceptance/s18_states.mjs` 覆盖，见 D8）：

- 八个空态节点：`repo` / `branch` / `bot` / `inbox` / `workspace` / `candidate` / `audit` / `context`；
- `#status-hint`（断线原因）与 `#task-permission-note`（L0 派活原因）；
- CSS 里有 `[data-state="empty"]` 的显隐规则（空态是状态驱动的，不是 JS 逐个开关）；
- 注入的码表含 19 个码（含 `FRAME_TOO_LARGE`），页面里没有 `%%…%%` 占位符残留。

错误侧：`repo.branches` 传一个不存在的 `repoId` → 帧 `ok:false`，`code` 是 07 §1.3 的稳定码
（`REPO_NOT_BOUND`），`message` 非空且不含 `Traceback` / `File "` / 绝对路径。

### D8 与浏览器验收的分工

`tools/acceptance/s18_states.mjs` 用真 Chrome 验空态显隐与两套主题对比度；`accept_m3.py`
**不引 puppeteer**（一条命令的依赖越少越好），只验「页面契约 + 真错误帧」。两者的关系写进
交付说明的 Not verified：浏览器那部分不在 `accept_m3.py` 里重跑。

### D9 doctor 的端到端只读

- 跑在**正在服务的内核**的 `POSTEL_HOME` 上：退出 0、九行、`内核` 项 `ok`（这一条同时证明
  「内核在跑时 doctor 不会因为库被 WAL 占用而误判」）；
- 再指向一个**不存在**的新 `POSTEL_HOME` 跑一次：退出 0，且那个目录**跑完仍不存在**（D2 的
  只读承诺从外面验一次）。

`bash scripts/check.sh build` 的冒烟（装 wheel 到新 venv）仍是发布工作流里的那一步（验收 4），
`accept_m3.py` 不重复造 venv。

### D10 版本号与 tag：不可逆的那一步留给人工

- 版本从 `0.1.2` → **`0.2.0`**：`pyproject.toml` 与 `src/postel_studio/__init__.py` 两处
  （后者是运行时唯一事实源，前者决定 wheel 名）；
- **tag 与 PyPI 发布是外部不可逆动作**（同版本号不能重传）：PR 只准备版本、README 与验收，
  打 tag 由人确认后执行（`git tag 0.2.0 && git push origin 0.2.0`），`publish.yml` 由 tag 触发；
- `tests/test_bind.py` 里原先硬编码 `__version__ = "0.1.2"` 的哨兵改为**从源码读当前值**再替换，
  否则每次发版都要改测试（这正是版本号该有的单一事实源）。

### D12 到期未决项：U16 与 U20 在这一刀收口

两行 `06-pitfalls` 的「到期切片」都写着 S20，不还账就不该发版：

| 项 | 收口方式 | 证据 |
|---|---|---|
| **U16**（`repo.diff` 全量进内存） | `diff_patch` 最多读 **8 MiB**（`DIFF_MAX_BYTES`），超限杀 git 返回已读部分；截断时退出码归 0（截断是内核的决定，不是 git 失败），客户端仍看到「截断的 patch + `truncated`」 | `test_diff.py::test_huge_patch_is_read_with_a_byte_cap`（4 KiB 上限读 2000 行 patch：返回前缀、不报错） |
| **U20**（handler 跑在事件循环里） | `handler` 用 `await asyncio.to_thread(dispatch, …)`；store 层早在 S3 就备好了 `check_same_thread=False` + 每 store 一把锁 | `test_gateway_inprocess.py::test_slow_handler_does_not_freeze_the_event_loop`（0.8s 假 handler 期间 `/api/health` < 0.5s；**修前实测红**） |

U16 的 8 MiB 不是随口定的：客户端只拿前 `maxChars`（100k 字符），8 MiB 已经足够装下
任何正常人会看的 patch，同时把内核侧的内存上界钉死。**不新增错误码**（D11）：截断不是错误，
与 S5 已承诺的「截断 + 标记」同一条语义。

U20 的并发面：handler 进线程池后，两个连接可以真正并发调 handler。store 的锁、SQLite 的
`check_same_thread=False`、审计的 `O_APPEND` 单次写都已就位（`storage/db.py` 的注释里写着
「网关每个请求都可能在线程池里跑」）；**本连接**的请求仍按序（`await` 就在循环里）。

### D13 不新增帧方法 / 错误码 / 依赖

验收脚本只用已有帧方法与标准库 + `httpx` / `websockets`（`uv` 已带）。`07-api-contract` 不改。

---

## 边界矩阵（判据从这些状态里来）

| 检查 | 必须覆盖的状态 | 覆盖它的断言 |
|---|---|---|
| 重启恢复 | 半截 `running` / 已完成 `succeeded` | `interrupted` + `succeeded` 两条都复读 |
| 越权拦截 | push 被拦 / 推成了（fail-open） | 哨兵 + bare remote refs + 审计三重 |
| 上下文可见 | 有 `AGENTS.md` / 无 `AGENTS.md` | 有：出现在 sources；无：charter 仍在（脚本只跑有的一份，无的情况由 `test_injection` 覆盖） |
| 空态错误态 | 八节点齐全 / 码表齐全 / 真错误帧 | 逐个 id + 19 码 + `ok:false` |
| doctor | 内核在跑 / 状态根不存在 | `ok` + `rc=0` + 目录仍不存在 |
| 清理 | 正常停 / 残留进程 / 临时目录 | `surviving_servers` + `rmtree` |

## 验收 → 测试映射

| 验收 | 测试 |
|---|---|
| 1 · 五项都跑、输出契约 | `tests/test_accept_m3.py::test_accept_m3_script_runs_to_green`（真跑，无凭据则 skip） |
| 1 · 不跳项、不撒谎 | `::test_output_contract_in_script`（静态守卫五个步骤名 + `M3 OK (5/5 steps)` + `SKIP M3:`）；`::test_accept_m3_skips_the_whole_round_without_opencode`（受限 PATH 下 `SKIP M3` 且没有 `M3 OK`） |
| 2 · 版本两处一致 | `::test_versions_agree`（`pyproject` ↔ `__init__`） |
| 4 · 工作流冒烟 | `publish.yml` 的 `Smoke-test the wheel`（本刀不改它，只在 PR 里贴触发结果） |
| 5 · README 版本说明 | `::test_readme_states_the_version` |
| 到期项 | `tests/test_diff.py::test_huge_patch_is_read_with_a_byte_cap`（U16）、`tests/test_gateway_inprocess.py::test_slow_handler_does_not_freeze_the_event_loop`（U20）、`tests/test_dispatch.py::test_audit_tool_calls_records_only_terminal_statuses`（S20 审计修正） |

## 可执行证据（写规格时作者必须自己跑过）

```bash
# 1) 五项全绿（本机有 opencode + active deepseek 凭据）
uv run python scripts/accept_m3.py; echo "rc=$?"
# 期望：五条 ✓ + 清理 + `M3 OK (5/5 steps)`，rc=0

# 2) 没有 opencode 的机器：整轮 SKIP，绝不是 OK
PATH=/usr/bin:/bin uv run python scripts/accept_m3.py; echo "rc=$?"
# 期望：`SKIP M3: ...`，rc=0，输出里没有 `M3 OK`

# 3) 版本两处一致
uv run python -c "import postel_studio, tomllib, pathlib; \
print(postel_studio.__version__, tomllib.loads(pathlib.Path('pyproject.toml').read_text())['project']['version'])"
# 期望：0.2.0 0.2.0

# 4) 打包冒烟（发布工作流那一步的本地等价）
bash scripts/check.sh build; echo "rc=$?"
# 期望：0.2.0 / ✅ build

# 5) 09 §2.1：三条新硬约束各有一条反向注入
uv run python -m pytest -q tests/test_reverse_checks.py -k S20
# 期望：3 passed, 89 deselected

# 6) 贴出注入后目标测试变红的原始输出（-s + 环境变量，不是抄 /tmp）
REVERSE_SHOW_RED=1 uv run python -m pytest -q -s tests/test_reverse_checks.py -k S20
# 期望三段 `--- injected: S20 #n ---`，各自末尾是：
#   FAILED tests/test_diff.py::test_huge_patch_is_read_with_a_byte_cap
#         AssertionError: 读超了上限：186122 字节
#   FAILED tests/test_gateway_inprocess.py::test_slow_handler_does_not_freeze_the_event_loop
#         AssertionError: 慢 handler 冻住了事件循环：health 花了 0.65s
#   FAILED tests/test_dispatch.py::test_audit_tool_calls_records_only_terminal_statuses
#         assert 4 == 2

# 7) 文档门禁（#36 的新检查，本刀已把触及的符号表逐行重算）
uv run python scripts/gate-docs.py
# 期望：✅ 文档门禁通过（md 文件 66 / 内联行号 90 / 模块符号行 369 / 行数表 25 / …）
```

## 预算

`src/` 实际 **4 文件 +131 −23**（上限 12 文件 / 1000 行）：

| 文件 | 改动 | 为什么 |
|---|---|---|
| `__init__.py` | +1 −1 | 版本号 `0.2.0` |
| `api/gateway.py` | +7 −1 | U20：`await asyncio.to_thread(dispatch, …)` + 注释 |
| `gitops/repo.py` | +90 −9 | U16：`DIFF_MAX_BYTES` + `_run_git_capped`（删掉因此失效的 `_git_output`） |
| `orchestrator.py` | +33 −12 | S20：`AUDITED_TOOL_STATUSES` + `audit_tool_calls()`（只记终态） |

新增的 `scripts/accept_m3.py`（~430 行）与 `tests/test_accept_m3.py`（~150 行）不计入
`src/` 预算，但计入 `check.sh lint/format/types` 的覆盖范围。
