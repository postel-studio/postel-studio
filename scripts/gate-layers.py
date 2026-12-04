#!/usr/bin/env python3
"""层依赖门禁：把 02-layers 的「只能向下 import」落成可执行检查（S4.5，结掉 U5）。

**为什么需要它**：`docs/codemap/02-layers.md §4` 早就写了一段「可执行检查」的代码片段，但它
一直只是**文档里的片段**——没有任何东西会跑它。规则不跑就会腐烂：S2 用函数内 import 绕过环
（T14）、S3 差点让 `repository` 反向 import `app`，都是靠 review 才拦下来的。这篇文档自己写着
「若层数继续变多，应把它固化进门禁」——层数已经 5 层、模块 14 个了。

与文档片段的三点差异：

1. **双向检查**：既查「向上/环 import」，也查「新模块有没有登记层」——不登记的模块等于
   没有规则（文档片段只查前者，新文件可以静默逃逸）。
2. **`import x` 与 `from x import y` 都查**（文档片段只看 `ImportFrom`）。
3. **违例带行号与原因**，且把「为什么这条边禁止」写进行输出（照着改的人不需要再翻文档）。

用法：

    python scripts/gate-layers.py              # 检查整个仓库
    python scripts/gate-layers.py --root DIR   # 检查指定根目录（测试用）

退出码：0 = 通过；1 = 有违例；2 = 用法错误 / 根目录不对。
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

# R01：原生 runtime 的契约层（事件联合 / 运行请求 / provider 能力 / 确定性 stub）。
# 它是 L0 的纯数据层：不认识任何上层，也不许自己起子进程、碰 SQLite 或框架。provider / store /
# tool / approval 全部由调用方注入（R02+）——这就是「runtime 不直接碰网络、GitHub 或 DB」
# （doc 16 §1）的机械版本，比口头约定更难绕过。
_RUNTIME_FORBIDDEN: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.storage",
    "postel_studio.gitops",
    "postel_studio.agent",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "fastapi",
    "starlette",
    "uvicorn",
    "subprocess",
    "sqlite3",
)

# G01：PRP 包的两档禁止项。放在 LAYERS 外面是为了让同一档的文件共用一份事实源——
# 复制多份同样的元组，改一处忘几处就是下一个 bug。
#   _PRP_PURE_FORBIDDEN：纯数据模块（types / errors）。禁止前缀 `postel_studio` 表示**任何**
#     包内 import 都不许，连 remote 自己也不行——它们没有依赖，才能被一行断言验证。
#   _PRP_LEAF_FORBIDDEN：允许向下依赖 remote.types / remote.errors / remote.pagination，
#     但不许碰任何上层包、框架或 IO 模块（D13：G01 的 remote/ 是 IO 自由的）。
# G06 加了**第三档**（`_PRP_LOCAL_FORBIDDEN`）：`remote/local.py` 是 remote 包里唯一允许起
# 子进程的文件（本地 git 适配器，见 G06 D1），所以它放行 `subprocess` / `pathlib`；网络模块在
# 它这里**显式**禁止——「无网络」是 G06 的验收项，不是口号。
_PRP_PURE_FORBIDDEN: tuple[str, ...] = (
    "postel_studio",
    "fastapi",
    "starlette",
    "uvicorn",
    "subprocess",
    "sqlite3",
    "socket",
    "pathlib",
)
_PRP_LEAF_FORBIDDEN: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.storage",
    "postel_studio.gitops",
    "postel_studio.domain",
    "postel_studio.agent",
    "postel_studio.logging",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "postel_studio.memory",
    "fastapi",
    "starlette",
    "uvicorn",
    "subprocess",
    "sqlite3",
    "socket",
    "pathlib",
)

# G06：离线本地 git 适配器。与 `_PRP_LEAF_FORBIDDEN` 的差别只有两个放行（subprocess / pathlib，
# 它就是要起 git 的那一层）与一组更严的网络禁止项（socket 已在上面，这里再点名 urllib/http 等）。
# 它同样不许 import kernel 的 gitops（PRP 包要自成一体的 seam，见 G06 D1）。
_PRP_LOCAL_FORBIDDEN: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.storage",
    "postel_studio.gitops",
    "postel_studio.domain",
    "postel_studio.agent",
    "postel_studio.logging",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "postel_studio.memory",
    "fastapi",
    "starlette",
    "uvicorn",
    "sqlite3",
    "socket",
    "ssl",
    "urllib",
    "http",
    "httpx",
    "requests",
    "aiohttp",
)

# R02：runtime 里除 wire adapter 外的文件都**不许** import 网络栈，也不许 import 唯一的 IO
# 模块（`openai_chat`）。网络能力因此只存在于一个登记过的文件里——这是 R02 D8「wire 适配器
# 是唯一 IO 边界」的机械版本（`tests/test_runtime_purity.py` 是第二道锁）。
_RUNTIME_PURE_FORBIDDEN: tuple[str, ...] = (
    *_RUNTIME_FORBIDDEN,
    "socket",
    "ssl",
    "http",
    "urllib",
    "requests",
    "httpx",
    "aiohttp",
    "websockets",
    "postel_studio.runtime.openai_chat",
)

# A01：kernel ⇄ 原生 runtime 的接缝（`run_spec.py`）。纯数据：只有标准库与 runtime 的事件联合，
# 不认识存储、框架、provider 或任何上层——orchestrator 与 runner 都要 import 它，它不能反过来
# 把任何一边拉进来。与 `_RUNTIME_PURE_FORBIDDEN` 共用一份事实源（同样禁止网络/子进程/SQLite）。
_RUN_SPEC_FORBIDDEN: tuple[str, ...] = _RUNTIME_PURE_FORBIDDEN

# A01：原生 runtime 的组合根（`runner.py`）。它是 L2：向下认识 runtime / 工具 / 审批 / domain /
# storage.paths（审计文件），**不**认识 api、页面、编排器或候选服务——它被 `api/app.py` 装配，
# 反向 import 会把环重新造出来。
_RUNNER_FORBIDDEN: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "fastapi",
    "starlette",
    "uvicorn",
)

# R04：runtime 的**第二个显式 IO 边界**——`runtime/tools/`。工具必须碰文件与子进程，所以
# 这是整个 runtime 里唯一放行 `pathlib` / `os` / `subprocess` 的地方（与 `openai_chat.py` 放行
# 网络栈同一条纪律）。仍然禁止上层包、框架、`sqlite3`、整条网络栈，以及唯一的 wire adapter。
# `schema.py` 额外用 `_RUNTIME_TOOLS_PURE_FORBIDDEN`：它是纯校验器，连路径与子进程都不许碰。
_RUNTIME_TOOLS_FORBIDDEN: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.storage",
    "postel_studio.gitops",
    "postel_studio.agent",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "postel_studio.memory",
    "postel_studio.remote",
    "postel_studio.security",
    "fastapi",
    "starlette",
    "uvicorn",
    "sqlite3",
    "socket",
    "ssl",
    "http",
    "urllib",
    "requests",
    "httpx",
    "aiohttp",
    "websockets",
    "postel_studio.runtime.openai_chat",
)
_RUNTIME_TOOLS_PURE_FORBIDDEN: tuple[str, ...] = (
    *_RUNTIME_TOOLS_FORBIDDEN,
    "subprocess",
    "pathlib",
    "os",
    "tempfile",
)

# R08：单进程 run scheduler。`scheduler/` 是**策略层**（状态机 + claim/cancel/recover/resume 的
# 编排）：它不认识 SQLite，也不许碰 API/页面/gitops/任何上层；SQL 全部在
# `storage/run_queue.py`，由下往上 import。`scheduler/runs.py` 只允许向下依赖
# `storage.run_queue`、纯 `domain`、`runtime.contract` 的类型与标准库。
_SCHEDULER_FORBIDDEN: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.gitops",
    "postel_studio.agent",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "postel_studio.memory",
    "postel_studio.remote",
    "postel_studio.security",
    "sqlite3",
    "subprocess",
)
# R08：`runs` 队列的唯一 SQL 写入口（doc 16 §7）。与 `storage/db.py` 同为 L0：只碰 SQLite、纯
# domain 与 `storage.paths`；不许认识 runtime/上层、也不许起子进程。读 `bots.deleted_at` 是
# 唯一的跨表读（「Bot 已删除的排队 run 不得派发」的唯一守卫）。
_RUN_QUEUE_FORBIDDEN: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.gitops",
    "postel_studio.runtime",
    "postel_studio.agent",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "postel_studio.memory",
    "postel_studio.remote",
    "postel_studio.security",
    "subprocess",
)

# G02：本地安全包。redact 是纯正则（连 pathlib/os 都不碰），vault 碰 cryptography 与本地文件，
# 但**绝不碰网络、上层包或 sqlite**——token 存储不该顺带把网络栈拉进来。
_SECURITY_INIT_FORBIDDEN: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.storage",
    "postel_studio.gitops",
    "postel_studio.domain",
    "postel_studio.agent",
    "postel_studio.remote",
    "postel_studio.runtime",
    "fastapi",
    "starlette",
    "uvicorn",
)
_SECURITY_REDACT_FORBIDDEN: tuple[str, ...] = (
    "postel_studio",
    "fastapi",
    "starlette",
    "uvicorn",
    "subprocess",
    "sqlite3",
    "socket",
    "pathlib",
    "os",
    "io",
)
_SECURITY_VAULT_FORBIDDEN: tuple[str, ...] = (
    "postel_studio",
    "fastapi",
    "starlette",
    "uvicorn",
    "subprocess",
    "sqlite3",
    "socket",
    "http",
    "urllib",
)

# G02：GitHub 侧。**网络只允许出现在 transport / oauth 两个模块**：adapter 拿注入的 Transport，
# 所以它自己不许 import urllib/socket/http；service 也不许直接起网络（传输对象由调用方注入）。
_GITHUB_UPPER_FORBIDDEN: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.storage",
    "postel_studio.gitops",
    "postel_studio.domain",
    "postel_studio.agent",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "postel_studio.memory",
    "postel_studio.runtime",
    "fastapi",
    "starlette",
    "uvicorn",
    "subprocess",
    "sqlite3",
)
_GITHUB_LEAF_FORBIDDEN: tuple[str, ...] = (
    *_GITHUB_UPPER_FORBIDDEN,
    "urllib",
    "socket",
    "http",
    "ssl",
)
# G04：写面的重试/限流策略是**纯算术**——连包内模块都不 import（禁止前缀 `postel_studio`），
# 也不碰网络/文件/时间。adapter 注入 sleep 与 rand，所以「等多久」可以在没有 socket、不睡眠的
# 测试里被逐条断言。
_GITHUB_RETRY_FORBIDDEN: tuple[str, ...] = (
    "postel_studio",
    "fastapi",
    "starlette",
    "uvicorn",
    "subprocess",
    "sqlite3",
    "socket",
    "urllib",
    "http",
    "ssl",
    "pathlib",
    "os",
    "io",
)
# transport 是唯一真正碰 urllib/socket 的模块：它连包内模块都不 import（纯 HTTP 外壳）。
_GITHUB_NETWORK_FORBIDDEN: tuple[str, ...] = (
    "postel_studio",
    "fastapi",
    "starlette",
    "uvicorn",
    "subprocess",
    "sqlite3",
)
# service 是唯一允许读 storage.paths 的 GitHub 模块（默认工厂），但绝不许碰 storage.db。
_GITHUB_SERVICE_FORBIDDEN: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.gitops",
    "postel_studio.domain",
    "postel_studio.agent",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "postel_studio.memory",
    "postel_studio.runtime",
    "postel_studio.storage.db",
    "fastapi",
    "starlette",
    "uvicorn",
    "subprocess",
    "sqlite3",
    "urllib",
    "socket",
    "http",
    "ssl",
)

# G05：marker 包（G05 spec D1）——doc 14 的标记契约是「五个纯文件 + 一个存储边界」。
# tokens / serializer / parser / trust / render 只许用标准库与同包模块：composer（U03）与
# 渲染器（U08）都要 import 它，顺手拉起 SQLite / HTTP / 框架就等于把纯契约变重。
_MARKERS_PURE_FORBIDDEN: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.storage",
    "postel_studio.gitops",
    "postel_studio.domain",
    "postel_studio.agent",
    "postel_studio.remote",
    "postel_studio.runtime",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "postel_studio.memory",
    "postel_studio.security",
    "postel_studio.logging",
    "fastapi",
    "starlette",
    "uvicorn",
    "subprocess",
    "sqlite3",
    "socket",
    "ssl",
    "urllib",
    "http",
    "httpx",
    "requests",
    "aiohttp",
    "pathlib",
)
# `markers/store.py` 是这个包**唯一**允许碰 D03 表的文件（remote_comment_refs 的 trust 位 +
# bots 的墓碑身份）。放行 storage.db，其余上层包 / 网络 / 子进程 / 框架一律禁止：它只读写
# 这两张表，不能因为「顺手」把服务面、GitHub 适配器或页面带进渲染路径。
_MARKERS_STORE_FORBIDDEN: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.gitops",
    "postel_studio.domain",
    "postel_studio.agent",
    "postel_studio.remote",
    "postel_studio.runtime",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "postel_studio.memory",
    "postel_studio.security",
    "postel_studio.logging",
    "fastapi",
    "starlette",
    "uvicorn",
    "subprocess",
    "socket",
    "ssl",
    "urllib",
    "http",
    "httpx",
    "requests",
    "aiohttp",
)

# R06：`storage/run_store.py` 是运行时持久化的**唯一 IO 实现**（SQLite 索引 + JSONL transcript）。
# 与 `storage/db.py` 同为 L0，放行 sqlite3/pathlib/os（它就是那两个文件），但禁止上层、框架、
# 网络栈与子进程；它要 import 纯 runtime 的类型（runtime 不反向 import storage，无环——02-layers）。
_RUNTIME_STORE_FORBIDDEN: tuple[str, ...] = (
    "postel_studio.api",
    "postel_studio.web",
    "postel_studio.gitops",
    "postel_studio.agent",
    "postel_studio.orchestrator",
    "postel_studio.candidates",
    "postel_studio.diagnostics",
    "postel_studio.remote",
    "postel_studio.memory",
    "postel_studio.security",
    "fastapi",
    "starlette",
    "uvicorn",
    "subprocess",
    "socket",
    "ssl",
    "http",
    "urllib",
    "httpx",
    "requests",
    "aiohttp",
    "websockets",
)

# 每个源文件「不许 import 的包前缀」。**新增模块必须在这里登记**，否则门禁直接报未登记。
# 键是相对 `src/postel_studio/` 的路径；值是禁止的前缀（匹配模块名或 import 的名字）。
LAYERS: dict[str, tuple[str, ...]] = {
    # ---- L0：最底层，不许碰任何上层 ----
    "storage/paths.py": ("postel_studio.api", "postel_studio.web", "postel_studio.gitops"),
    "storage/db.py": ("postel_studio.api", "postel_studio.web", "postel_studio.gitops"),
    # D05：状态根的备份/校验/恢复。L0 的文件层：只碰标准库（sqlite3 / hashlib / pathlib）与
    # `storage.db` 的 SCHEMA_VERSION、`storage.paths` 的权限常量、`security.redact` 的纯函数。
    # 它**不许**认识 api/web/gitops/remote/runtime/agent——备份命令不能顺带把内核或网络拉进来。
    "storage/backup.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.remote",
        "postel_studio.runtime",
        "postel_studio.agent",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "postel_studio.memory",
        "subprocess",
        "socket",
    ),
    # V01：`repos` 的 v9 远端/评审列 + 安全删行。与 db.py 同为 L0：只碰 SQLite 与纯 domain，
    # 不许认识 PRP（remote）、git 子进程或任何上层。
    "storage/repo_bindings.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.remote",
        "postel_studio.agent",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "subprocess",
    ),
    # V02：worktrees 行的写边界（自有文件，不动 db.py）。与 db.py 同为 L0：只碰 SQLite 与
    # 纯 domain，不跑子进程、不认识 PRP；唯一的上层边界是 provider 的**值类型/Protocol**
    # （存储层要实现它），因此点名放行 postel_studio.gitops.worktree_provider，而 git 子进程
    # 模块（gitops.repo / gitops.worktrees）仍然禁止。
    "storage/worktree_store.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops.repo",
        "postel_studio.gitops.worktrees",
        "postel_studio.remote",
        "postel_studio.agent",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "subprocess",
        "socket",
    ),
    # V09（issue #127）：workspaces 指针 / workspace_moves 移动史 / bot_repo_grants 授权的
    # 写边界（自有文件，不动 db.py）。与 workstream_store 同为 L0：只碰 SQLite 与**纯** domain
    # （值类型与 `effective_permission` 都在 `domain/workspaces.py`）。它不跑 git、不认识
    # provider（移动的 git 检查由 L3 的 worktree_service 调 provider 完成），所以 gitops 整层禁止。
    "storage/workspace_store.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.remote",
        "postel_studio.agent",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "subprocess",
        "socket",
    ),
    # V03：workstreams 行的写边界（自有文件，不动 db.py）。与 db.py 同为 L0：只碰 SQLite 与
    # **纯** domain。与 V02 的差别：Protocol/值类型在 `domain/workstreams.py`（L0），所以这里
    # 连 gitops 的值模块也不许 import——storage 的上界是纯 domain，没有 V02 那种 peer 例外。
    "storage/workstream_store.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.remote",
        "postel_studio.agent",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "subprocess",
        "socket",
    ),
    # V04：submissions / review_rounds / review_comments / review_decisions 的**流程**写边界
    # （自有文件，不动 db.py；D04a 的 `ReviewStore` 只签轮次，一次决策同时关轮次又要动 submission
    # ——那是同一个事务，所以流程写在这里）。与 workstream_store 同为 L0：SQLite + 纯 domain，
    # 没有 V02 那样的 peer 例外（Protocol 在 `domain/submissions.py`）。
    "storage/submission_store.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.remote",
        "postel_studio.agent",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "subprocess",
        "socket",
    ),
    # V05：一次集成尝试的持久化（三行审计 + 「提交 merged / workstream merged」的**一个**事务）。
    # 与 submission_store 同为 L0：SQLite + 纯 domain，git 一律不碰（写 ref 在 gitops/），
    # 不改 storage/db.py（schema 仍 v10）。
    "storage/integration_store.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.remote",
        "postel_studio.agent",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "subprocess",
        "socket",
    ),
    # R06：运行时持久化的唯一 IO 实现（v8 的 sessions/messages/events/runs/usage 表 + JSONL
    # transcript）。允许 import 纯 runtime 类型；上层、框架、网络、子进程一律禁止。
    "storage/run_store.py": _RUNTIME_STORE_FORBIDDEN,
    # R08：`runs` 队列的 SQL 写入口（claim/transition/恢复/审计）。与 db.py 同为 L0。
    "storage/run_queue.py": _RUN_QUEUE_FORBIDDEN,
    # R08：单进程 run scheduler（策略层）。SQL 在 storage，scheduler 自己不碰 sqlite3。
    "scheduler/__init__.py": _SCHEDULER_FORBIDDEN,
    "scheduler/runs.py": _SCHEDULER_FORBIDDEN,
    "domain/models.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.storage",
    ),
    # D04a：M4 状态裁决（全局 Bot id / 写词汇表 / provider 映射）。与 models.py 同为 L0 纯层：
    # 不碰 SQLite、路径、子进程或任何上层——它的每个判定都要能在一行断言里验证。
    "domain/state.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.storage",
        "postel_studio.agent",
    ),
    # S16：权限阶梯的纯翻译层，与 models.py 同为 L0，不许 IO / 上层。
    "domain/permission.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.storage",
        "postel_studio.agent",
    ),
    # D04：协议词汇（caps / 参数校验 / Bot & Repo 载荷 / settings 合并）。与 state.py 同为 L0
    # 纯层：不碰 SQLite、路径、子进程或任何上层——每个校验都要能在一行断言里验证。
    "domain/protocol.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.storage",
        "postel_studio.agent",
        "postel_studio.remote",
    ),
    # D07：`repo.stats` 的纯算术（git 输出 → 数字）。与 protocol.py 同为 L0：不碰 IO、不上层。
    "domain/repo_stats.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.storage",
        "postel_studio.agent",
        "postel_studio.remote",
    ),
    # D08：模型提供商的纯词汇（id/URL/推理档位校验、vault ref 派生、解析结果值类型）。
    # 与 protocol.py 同为 L0：不碰 SQLite、vault 文件、网络或任何上层——每条校验都必须能在一行
    # 断言里验证，storage 只存字符串、service 只做编排。
    "domain/providers.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.storage",
        "postel_studio.agent",
        "postel_studio.remote",
        "postel_studio.runtime",
        "postel_studio.security",
        "sqlite3",
        "socket",
        "http",
        # `urllib.parse` is a pure parser and is allowed; the network halves are not.
        "urllib.request",
        "urllib.error",
    ),
    # V01：仓库域的词汇 + 类型化结果（remote_kind / review_policy / 受保护路径规则）。
    # 与 models.py 同为 L0 纯模块：不许碰 IO（storage）、git 子进程（gitops）或上层。
    "domain/repos.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.storage",
        "postel_studio.remote",
    ),
    # V03：workstream 词汇 + 分支策略 + 行值类型（纯）。与 models.py / state.py 同为 L0：
    # 不碰 SQLite、路径、子进程或任何上层——分支名与状态机的每个判定都要能在一行断言里验证。
    # 它被 storage/workstream_store.py 与 workstream_service.py 向下引用，自己不反向 import。
    # V09（issue #127）：workspace/worktree 拆分的纯词汇——移动原因闭集、审计 actor、
    # `min(阶梯, 授权)` 与三个值类型。与 state.py 同为 L0 纯层：不碰 SQLite、路径、git 或上层；
    # `effective_permission` 是整个切片的安全边界，必须能在没有库/仓库/运行的情况下断言。
    "domain/workspaces.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.storage",
        "postel_studio.agent",
        "postel_studio.remote",
    ),
    "domain/workstreams.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.storage",
        "postel_studio.remote",
        "postel_studio.agent",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
    ),
    # V04：submission / review-round 词汇 + 受保护路径匹配 + 评审策略求值（纯）。与 workstreams
    # 同为 L0：状态机、轮次上限、四条 gate 的每个判定都要能在一行断言里验证。它被
    # storage/submission_store.py 与 submission_service.py 向下引用，自己不反向 import。
    "domain/submissions.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.storage",
        "postel_studio.remote",
        "postel_studio.agent",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
    ),
    # V05：集成（ff-only）的 gate 词汇 + 值类型 + store Protocol（纯）。与 submissions.py 同为 L0：
    # 八条 gate 的每个判定、blocker 码与 next_step 都要能在一行断言里验证。受保护路径匹配**复用**
    # `domain.submissions`（本模块不自造第二套 glob），三个共享 blocker 码也来自 V04 的闭集。
    "domain/integration.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.remote",
        "postel_studio.agent",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "subprocess",
        "sqlite3",
        "subprocess",
        "socket",
    ),
    # V06：remote-sync 词汇（状态闭集 + 每状态固定文案 + 三个结果值类型 + 纯判定）。与
    # `domain/workstreams` 同为 L0 纯模块：不碰 SQLite、路径、子进程、网络或任何上层——每个判定
    # 都要能在一行断言里验证。它被 `gitops/sync.py`（状态串）、`sync_service.py` 与未来的 D04b
    # 帧层向下引用，自己不反向 import 任何东西。
    "domain/sync.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.storage",
        "postel_studio.remote",
        "postel_studio.agent",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "subprocess",
        "socket",
        "ssl",
        "urllib",
        "http",
    ),
    # U21a（issue #145）：轨迹快照的纯构造与编码（快照形状、URL 只留 scheme+host+path、
    # 256 KiB 截断规则）。与 protocol.py 同为 L0：不碰 SQLite、路径、子进程或任何上层——
    # 截断与脱敏的每一条判定都要能在一行断言里验证。它 import `security.redact`（同为 L0 纯
    # 模块）；`urllib.parse` 是纯解析器，网络半边（request/error）禁止。
    "domain/trajectory.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.storage",
        "postel_studio.remote",
        "postel_studio.agent",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "sqlite3",
        "socket",
        "urllib.request",
        "urllib.error",
        "http",
    ),
    # S17：上下文注入的只读装配层（L0，可用 storage/paths 与 domain/models，
    # 但绝不许碰 api / web / gitops / agent —— 它是被上层调用的叶子）。
    "memory/__init__.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.agent",
    ),
    "memory/inject.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.gitops",
        "postel_studio.agent",
    ),
    # ---- R01/R02/R03：原生 runtime（L0；R01 纯契约，R02 provider seam，R03 turn loop）----
    # 纯模块：不认识任何上层，也不许自己起子进程、碰 SQLite、框架或网络（R02 D8）；
    # R03 的 loop 只注入 provider/executor/gate，自己不碰 IO（R03 A9）。
    "runtime/__init__.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/contract.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/events.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/providers.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/registry.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/fake.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/stub.py": _RUNTIME_PURE_FORBIDDEN,
    # R03：turn loop + streaming。纯模块（只注入 provider/executor/gate，自己不碰 IO/网络）。
    "runtime/loop.py": _RUNTIME_PURE_FORBIDDEN,
    # R07：重试预算是纯算术（G04 同款纪律）——只 import 标准库 random 与 provider 错误码。
    "runtime/retry.py": _RUNTIME_PURE_FORBIDDEN,
    # R05：审批判定 + parking 通道（纯：只 import stdlib 与本包 contract/events）。
    "runtime/approvals.py": _RUNTIME_PURE_FORBIDDEN,
    # R06：store 接缝 / transcript 编解码 / 压缩规划 / session 编排——全部纯模块（IO 只在
    # `storage/run_store.py` 这一个文件里）。
    "runtime/store.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/transcript.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/compaction.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/session.py": _RUNTIME_PURE_FORBIDDEN,
    # 唯一允许 import 网络栈的 runtime 文件（OpenAI Chat Completions 适配器，doc 16 §4）。
    # 它仍然不许碰任何上层：调用方（R03 起的 app/调度器）负责注入，不是反向 import。
    "runtime/openai_chat.py": _RUNTIME_FORBIDDEN,
    # R04：工具子包（第二个 IO 边界）。`runtime/__init__.py` **不许** import 它——组合根显式
    # import `postel_studio.runtime.tools`（`tests/test_runtime_purity.py` 用子进程探针证明）。
    "runtime/tools/__init__.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/types.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/schema.py": _RUNTIME_TOOLS_PURE_FORBIDDEN,
    "runtime/tools/workspace.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/process.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/fs.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/exec.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/git.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/registry.py": _RUNTIME_TOOLS_FORBIDDEN,
    # ---- G01：PRP（远端兼容层）----
    # 这一刀是 **IO 自由的叶子包**：types/errors 连包内模块都不 import（禁止前缀就是
    # `postel_studio` 本身），pagination 只允许往下碰 remote.errors，adapter/fake 再往下一层。
    # 网关/框架/子进程/sqlite/socket 一并禁止——PRP 是纯数据与纯接口，G02 引入网络时才按
    # 02-layers 重新裁决这一层。
    "remote/types.py": _PRP_PURE_FORBIDDEN,
    "remote/errors.py": _PRP_PURE_FORBIDDEN,
    "remote/pagination.py": _PRP_LEAF_FORBIDDEN,
    "remote/adapter.py": _PRP_LEAF_FORBIDDEN,
    "remote/fake.py": _PRP_LEAF_FORBIDDEN,
    # G06：唯一起本地 git 子进程的 PRP 文件（第三档，见上面的注释）。
    "remote/local.py": _PRP_LOCAL_FORBIDDEN,
    # ---- G02：本地 vault + 凭据脱敏（L0 叶子，网络只到 adapter/vault 之外的模块）----
    "security/__init__.py": _SECURITY_INIT_FORBIDDEN,
    "security/redact.py": _SECURITY_REDACT_FORBIDDEN,
    "security/vault.py": _SECURITY_VAULT_FORBIDDEN,
    # ---- G05：marker 序列化/解析/信任/墓碑渲染 ----
    # 五个纯文件共用 `_MARKERS_PURE_FORBIDDEN`；`store.py` 是唯一的存储边界（D03 的两张表）。
    "markers/__init__.py": _MARKERS_PURE_FORBIDDEN,
    "markers/tokens.py": _MARKERS_PURE_FORBIDDEN,
    "markers/serializer.py": _MARKERS_PURE_FORBIDDEN,
    "markers/parser.py": _MARKERS_PURE_FORBIDDEN,
    "markers/trust.py": _MARKERS_PURE_FORBIDDEN,
    "markers/render.py": _MARKERS_PURE_FORBIDDEN,
    "markers/store.py": _MARKERS_STORE_FORBIDDEN,
    # U08：页面用的渲染模型（JSON）。与五个纯文件同一档：它只组合 parse/render，不许认识存储、
    # 框架或 api——页面通过 `message.bodyModel` 拿到它，这是「服务端决定分段与信任」的唯一出口。
    "markers/view.py": _MARKERS_PURE_FORBIDDEN,
    # ---- G02：GitHub 适配器 / OAuth / 账户状态 / 服务面 ----
    "remote/github/__init__.py": _GITHUB_UPPER_FORBIDDEN,
    "remote/github/transport.py": _GITHUB_NETWORK_FORBIDDEN,
    "remote/github/errors.py": _GITHUB_LEAF_FORBIDDEN,
    "remote/github/adapter.py": _GITHUB_LEAF_FORBIDDEN,
    "remote/github/retry.py": _GITHUB_RETRY_FORBIDDEN,
    "remote/github/oauth.py": _GITHUB_UPPER_FORBIDDEN,
    "remote/github/account.py": _GITHUB_LEAF_FORBIDDEN,
    "remote/github/service.py": _GITHUB_SERVICE_FORBIDDEN,
    # V06：git HTTP 凭证传输（URL scope + 分类）。与 service.py 同样只做"投影"：它不认识
    # sqlite/gitops/domain、不自己发请求、不读 vault（token 由 service 的 git_credential 给），
    # 也不碰 subprocess——所以它可以在没有网络、没有子进程的测试里被逐条断言。
    "remote/github/git_credentials.py": _GITHUB_LEAF_FORBIDDEN,
    "gitops/repo.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.domain",
    ),
    # S7：worktree 的**写**操作。与 repo.py 同为 L0（起子进程、碰磁盘），但它是唯一允许
    # 改 `.git/worktrees/` 的模块，所以额外禁止碰 storage / domain / api / web。
    "gitops/worktrees.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.domain",
    ),
    # V02：worktree provider（acquire/release/reset、dirty/WIP）。与 worktrees.py 同为 L0 的
    # git 写面，但它是 M4 的生命周期层：另外把网络栈与 PRP 包也禁掉——「无网络」不是口号，
    # 是门禁能机械检查的边（它只跑字面 argv 的本地 git 子命令）。
    "gitops/worktree_provider.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.domain",
        "postel_studio.remote",
        "socket",
        "ssl",
        "urllib",
        "http",
        "httpx",
        "requests",
        "aiohttp",
    ),
    # V05：**第二个**登记的 git 写面——把默认分支前进一格（CAS `update-ref`）并让检出跟上
    # （`read-tree`）。与 worktrees.py 同为 L0 的 git 写面，但生命周期完全不同（main vs. Bot 的
    # 工作区），所以另起一个可审计的文件而不是扩 worktrees.py 的允许清单。无网络、无 force。
    "gitops/branch_advance.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.domain",
        "postel_studio.remote",
        "postel_studio.agent",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "socket",
        "ssl",
        "urllib",
        "http",
    ),
    # V06：网络 git 面（ls-remote / fetch / push）——**唯一**能碰到 network 的 git 子进程模块。
    # 与 repo.py / worktrees.py 同为 L0（起子进程、碰磁盘），但它多一条"网络"能力，所以额外把
    # 上层包、SQLite 与 PRP 包全部禁掉：凭证只以**子进程环境**（GIT_CONFIG_*）进来，argv 里没有
    # token、没有 --force（V06 D3/D6）。它是 `sync_service` 唯一能触达网络的边。
    "gitops/sync.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.domain.models",
        "postel_studio.domain.repos",
        "postel_studio.domain.workstreams",
        "postel_studio.sync_service",
        "postel_studio.remote",
        "postel_studio.runtime",
        "sqlite3",
        "socket",
        "ssl",
        "http.server",
        "httpx",
        "requests",
        "aiohttp",
    ),
    # A01：kernel ⇄ 原生 runtime 的纯接缝（RunSpec / RunOutcome / SessionFactory 协议）。
    "run_spec.py": _RUN_SPEC_FORBIDDEN,
    # A01：原生 runtime 的组合根（provider 解析、工具/审批/审计装配、会话适配器）。
    "runner.py": _RUNNER_FORBIDDEN,
    # D08：模型提供商注册表（store + vault + settings 编排、探测、运行期解析）。L2 service：
    # 向下认识 storage.provider store、security.vault、domain.providers 与 runner.ProviderConfig；
    # 不认识 api/页面/编排器/候选/诊断，也不 import 网关（被 app 装配）。
    "provider_service.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "postel_studio.gitops",
        "postel_studio.remote",
        "postel_studio.agent",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # S19：日志落盘（轮转 + 脱敏）。只认标准库：不知道状态根在哪（目录由调用方传进来），
    # 也不许碰任何上层——它是所有层的下游，连 diagnostics 都不许反向指过来。
    "logging.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.gitops",
        "postel_studio.domain",
        "postel_studio.agent",
        "postel_studio.diagnostics",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
    ),
    # U15：系统文件夹选择器。它是**唯一**允许起 GUI 子进程的地方，所以禁项比 logging 更宽：
    # 不认状态根、不认业务实体、不认协议——它只回答"用户选了哪个目录"，由调用方当作不可信输入。
    "native_dialog.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.gitops",
        "postel_studio.domain",
        "postel_studio.remote",
        "postel_studio.agent",
        "postel_studio.orchestrator",
        "postel_studio.diagnostics",
        "postel_studio.repo_service",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # ---- L1：纯数据变换，不许 IO / 框架 ----
    # S18：错误码 → 文案的**唯一**来源 + `message` 脱敏。纯数据 + 正则，不许碰任何上层
    # （页面通过 render_index 注入拿表；web 直接 import api 会被门禁拦下）。
    "api/errors.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.gitops",
        "postel_studio.domain",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    "api/frames.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.gitops",
        "postel_studio.domain",
        "fastapi",
        "starlette",
        "uvicorn",
        "websockets",
        "subprocess",
        "sqlite3",
    ),
    # ---- L2：进程生命周期，唯一拥有 socket / 信号 ----
    "api/server.py": (
        "postel_studio.api.repository",
        "postel_studio.web",
        "postel_studio.storage.db",
    ),
    # ---- L3：路由表 / 网关 / 业务编排 ----
    "api/app.py": ("postel_studio.api.server",),  # 反向边会成环（server 已经 import app）
    # U02：D04 的 `RunFactory` 组合根（`api/native_runs.py`）。它是**唯一**允许向上 import 的
    # L3 文件：向上就是它的职责——把 D04 的 `RunSpec` 装配成 A01 的 runtime（`runner` +
    # `runtime.*`）。这不是破例放开一个口子，而是把这条边**登记下来**：`api/server.py` 从不传
    # `run_factory`，于是 shipped 内核里每次 `thread.send` 都以 `ADAPTER_UNAVAILABLE` 失败
    # （D04 自己的 U-D04-2），U02 的会话没有第二个数据源可用。仍然禁止的：反向 import
    # `server`/`gateway`/`web`（装配只能由 `app` 做），以及同层其它 handler。
    "api/native_runs.py": (
        "postel_studio.api.server",
        "postel_studio.api.gateway",
        "postel_studio.web",
        "postel_studio.api.protocol_rpc",
        "postel_studio.api.repo_rpc",
        "postel_studio.api.remote_rpc",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    "api/gateway.py": (
        "postel_studio.api.app",  # T14：网关不反向 import app，能力靠 Providers 注入
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.gitops",
        "postel_studio.domain",
    ),
    # S6：Bot 业务编排。只是 L3 的又一个 handler 模块：不许反向碰页面（D7）。
    "api/bots.py": ("postel_studio.web",),
    # D09：`require_manager(actor)` 的接缝。纯判定 + 一个 lookuper Protocol：只 import L0
    # domain，不碰 SQLite / 页面 / 同层 handler / 编排器 / 框架。
    "api/roles.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.protocol_rpc",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.gitops",
        "postel_studio.storage",
        "fastapi",
        "starlette",
        "uvicorn",
        "subprocess",
        "sqlite3",
    ),
    # S7：工作区业务编排。与 repository.py / bots.py 同为 L3 的 handler 模块：只能向下依赖
    # （storage / gitops / domain / frames），**不许 import 同层的其它 handler**——`02-layers §3`
    # 的唯一例外是 `app → gateway` 的装配，不是"handler 之间互相复用"。S7 想复用的两个判定
    # （baseRef 形状、仓库路径还能不能用）已经下沉到 `domain` / `gitops`，所以这里没有例外。
    "api/worktrees.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.web",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    "api/repository.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.web",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # S9：Agent 通道编排。与 bots/worktrees 同款 L3 handler：只向下（agent/ + frames/），
    # 不反向碰页面，也不 import 同层其它 handler（`02-layers §3` 的唯一例外是 app → gateway）。
    "api/agents.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.web",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # ---- D04：协议核心（spec §1.1）。五个新文件，纪律与既有 handler 相同：只向下，
    # 不反向 import app/gateway/server，不碰 web，不 import 同层其它 handler。
    # `protocol_store.py` 是 D04 的状态绑定（U-D04-1 债务：R06 会把它吸收进 storage/）；
    # 它只认 storage/ + domain/，不认识 remote/runtime/orchestrator。
    "api/protocol_store.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.web",
        "postel_studio.remote",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.gitops",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # 纯载荷构造：只认识 protocol_store 的行类型 + 固定字段表。
    "api/protocol_payload.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.remote",
        "postel_studio.runtime",
        "postel_studio.gitops",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # D04b：`events` 行的帧投影（读路径的唯一映射）。纯函数：只认识行类型、`domain.protocol`
    # 的 caps 与 frames 的码，不碰 store 的其它方法、不认识 git/网络/框架。
    "api/protocol_events.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.remote",
        "postel_studio.runtime",
        "postel_studio.gitops",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # D04b：worktree/workstream 的 handler。L3 纪律：只向下（V02 的 provider 值类型、V03 的
    # service、domain/storage/frames）；不 import 同层其它 handler（含 S7 的 `worktrees.py` —
    # 它经注入的 legacy 口调用），不碰 web/框架。`gitops.worktrees` 放行是因为 dirty 判定只有
    # 一个实现（S7 用的同一个 `is_dirty`），本模块不自己跑 git。
    "api/worktree_rpc.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.api.runs",
        "postel_studio.api.protocol_rpc",
        "postel_studio.api.repo_rpc",
        "postel_studio.api.remote_rpc",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # D04b：submission/review/integrate 的 handler。与 worktree_rpc 同款 L3 纪律：V04/V05 的
    # service 由 app 注入，git 只经 service（本模块不 import gitops），不碰 web/框架/同层 handler。
    "api/submission_rpc.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.api.runs",
        "postel_studio.api.protocol_rpc",
        "postel_studio.api.repo_rpc",
        "postel_studio.api.remote_rpc",
        "postel_studio.api.worktree_rpc",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.gitops",
        "postel_studio.storage",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # 纯/近纯小工具：把 domain 的带码拒绝翻成帧错误（只认识 frames + domain.protocol）。
    "api/protocol_errors.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.web",
        "postel_studio.storage",
        "postel_studio.remote",
        "postel_studio.runtime",
        "postel_studio.gitops",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # 运行编排：runtime（R02/R03/R04）+ storage + domain + 同组载荷/状态模块。
    "api/runs.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.api.protocol_rpc",
        "postel_studio.api.repo_rpc",
        "postel_studio.api.remote_rpc",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.gitops",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # bots/folders/groups/threads/settings/models 的 handler：只向下（同组 store/载荷 + L0 层）。
    "api/protocol_rpc.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.api.runs",
        "postel_studio.api.repo_rpc",
        "postel_studio.api.remote_rpc",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.gitops",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # D08：`provider.*` 的帧处理（参数 ↔ service，载荷）。与 protocol_rpc 同一档：不碰
    # app/gateway/server、不反向 import 同层 handler；错误翻译只认 D08 的两个拒绝类型。
    "api/provider_rpc.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.api.runs",
        "postel_studio.api.protocol_rpc",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.gitops",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # repo.* 的 D04 handler：经 V01 的 service 与 PRP 类型；不碰 SQLite/子进程/框架。
    "api/repo_rpc.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.api.runs",
        "postel_studio.api.protocol_rpc",
        "postel_studio.api.remote_rpc",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.gitops",
        "postel_studio.storage",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # D07：`task.list` 的 handler——读 `tasks` + `bots` 两张表（经 store），不碰 orchestrator/
    # 会话/工作区，也不碰框架。它必须能 import `api.app`？不能：装配只在一个方向（app → handler）。
    "api/task_rpc.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.api.runs",
        "postel_studio.api.protocol_rpc",
        "postel_studio.api.repo_rpc",
        "postel_studio.api.remote_rpc",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.gitops",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # D07：`audit.list` 的 handler——读 audit.jsonl（经 `paths.audit_file`）+ Bot → 仓库 join。
    # 与 task_rpc 同一档：只向下（domain/store/paths），不碰 app/gateway/orchestrator/gitops。
    "api/audit_rpc.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.api.runs",
        "postel_studio.api.protocol_rpc",
        "postel_studio.api.repo_rpc",
        "postel_studio.api.remote_rpc",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.gitops",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # U21a（issue #145）：`trajectory.list/get` 的 handler——只读 `run_inputs` + `runs` +
    # `events` + `threads`（经 `ProtocolStore`）。与 audit_rpc 同一档：只向下（domain/api/
    # store），不碰 app/gateway/orchestrator/gitops/runtime，不发布任何 topic。
    "api/trajectory_rpc.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.api.runs",
        "postel_studio.api.protocol_rpc",
        "postel_studio.api.repo_rpc",
        "postel_studio.api.remote_rpc",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.gitops",
        "postel_studio.runtime",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # V09（issue #127）：`workspace.*` 的帧处理（指针的读、移动、授权）。与 worktree_rpc 同档
    # L3：`dict in → dict/list out`，只向下（domain/ + storage/ + worktree_service 的值类型与
    # 错误码），不碰 app/gateway/server/web、不反向 import 同层 handler、不跑 git、不 import
    # gitops（移动的 git 检查全在 provider 里，由注入的服务调）。
    "api/workspace_rpc.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.api.runs",
        "postel_studio.api.protocol_rpc",
        "postel_studio.api.repo_rpc",
        "postel_studio.api.remote_rpc",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.gitops",
        "postel_studio.runtime",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # remote.* 的 D04 handler：G02/G04 service + D04a 账户 store；不碰 gateway/app/web/gitops。
    "api/remote_rpc.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.api.runs",
        "postel_studio.api.protocol_rpc",
        "postel_studio.api.repo_rpc",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.gitops",
        "postel_studio.runtime",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # S10：派活编排。L3 纪律（S10 D13）：只向下（agent/ + storage/ + domain/ + frames），
    # `WorktreeService` 由 app 注入——**不许** import 任何同层 handler，也不碰框架与页面。
    "orchestrator.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.web",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # S11：候选固化与列表读。与 orchestrator 同款 L3 纪律（S11 D13）：只向下
    # （gitops/ + storage/ + domain/ + frames），不 import 任何同层 handler/页面/框架。
    "candidates.py": (
        "postel_studio.api.app",
        "postel_studio.api.gateway",
        "postel_studio.api.server",
        "postel_studio.api.repository",
        "postel_studio.api.bots",
        "postel_studio.api.worktrees",
        "postel_studio.api.agents",
        "postel_studio.orchestrator",
        "postel_studio.web",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # V01：仓库读服务（bind/list/unbind + 经 PRP 适配器读代码）。L3 纪律：只向下
    # （domain/ + storage/ + gitops/ + remote/），不碰 api/web（D04 才接帧）、框架或子进程；
    # 网络能力留在 remote/github/ 里，本文件不直接 import 网络栈（V01 D9 的「normalised error」
    # 靠 RemoteError 投影，不靠自己发请求）。
    "repo_service.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "fastapi",
        "starlette",
        "uvicorn",
        "subprocess",
        "sqlite3",
        "socket",
        "urllib",
        "http",
    ),
    # V03：workstream 服务（allocate/abandon/查询/freshness）。与 V01 的 repo_service 同款
    # L3 纪律：只向下（domain/ + storage/ + gitops/ + V02 的 AcquireRequest 值类型），
    # 不碰 api/web（D04b 才接帧）、框架、子进程或网络——git 只经 gitops 的只读外壳。
    "workstream_service.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "postel_studio.gitops.worktrees",
        "fastapi",
        "starlette",
        "uvicorn",
        "subprocess",
        "sqlite3",
        "socket",
        "ssl",
        "urllib",
        "http",
        "httpx",
        "requests",
        "aiohttp",
    ),
    # V07：工作区取得（workstream 分支 + `worktrees` 行 + 租约）。L3 与 workstream_service
    # 同级、同款纪律：只向下（domain/ + V02 的 provider 值类型 + V03 的服务 + S7 的 git 写面），
    # 不碰 api/web/框架/子进程。它**必须**能 import `gitops.worktrees`——V07 D4 的那一步迁移
    # （把 S7 占位分支的检出换到工作流分支上）就是 `checkout_branch` 一个命令，此外它自己
    # 一条 git 命令都不写；`subprocess` 仍被禁掉，那一步走的是 gitops 的字面 argv 外壳。
    "worktree_service.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "postel_studio.agent",
        "postel_studio.remote",
        "fastapi",
        "starlette",
        "uvicorn",
        "subprocess",
        "sqlite3",
        "socket",
        "ssl",
        "urllib",
        "http",
        "httpx",
        "requests",
        "aiohttp",
    ),
    # V04：submission + review 流程（提交即 squash、轮次/上限、评论/决策、评审策略、diff）。
    # 与 workstream_service 同为 L3：git 只经 `gitops/`（读 `repo.py`、写只有
    # `worktrees.squash_branch` 的 commit-tree + CAS update-ref），行经注入的 store，
    # **不 import api/web**（D04b 才接帧）。`gitops.worktrees` 因此**不在**禁止清单里——
    # 与 workstream_service 的差别就在这里，02-layers §2 记了这条边。
    "submission_service.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "fastapi",
        "starlette",
        "uvicorn",
        "subprocess",
        "sqlite3",
        "socket",
    ),
    # V05：维护者集成（八条 gate → CAS 前进默认分支 → 一个事务把提交/工作流置 merged → V02 释放
    # 工作区）。与 submission_service 同为 L3：git 读经 `gitops/repo.py`、**唯一的写**是
    # `gitops/branch_advance.py` 的 CAS + read-tree，行经注入的 store，**不 import api/web**。
    "integration_service.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "fastapi",
        "starlette",
        "uvicorn",
        "subprocess",
        "sqlite3",
        "socket",
    ),
    # V06：remote sync 服务（fetch / push / 状态投影 / 事件）。与 submission_service 同为 L3，
    # 但它的网络能力**只**经 `gitops/sync.py`（argv 由那里拼、凭证只在子进程环境里），git 读
    # 经 `gitops/repo.py`，凭证经注入的 `RemoteAuthSource`（G02 的 git_credentials 是它的实现）。
    # 因此这里显式禁掉 api/web/框架/子进程/网络栈与 **remote 包**——它不许自己发一个请求，
    # 也不许绕过 sync 服务去碰 G02 的 token。唯一放行的是 `remote.errors`（G01 的 7 类归一化
    # 错误值：`RemoteAuthSource` 的 `credential()` 会用 `RemoteError(AUTH)` 拒绝，而它的类型在
    # 这里必须可判——只 import 一个**值模块**，不是网络栈）。
    "sync_service.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.runtime",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "postel_studio.diagnostics",
        "postel_studio.remote.github",
        "postel_studio.remote.adapter",
        "postel_studio.remote.fake",
        "postel_studio.remote.local",
        "postel_studio.remote.pagination",
        "postel_studio.remote.types",
        "fastapi",
        "starlette",
        "uvicorn",
        "subprocess",
        "sqlite3",
        "socket",
        "ssl",
        "urllib",
        "http",
        "httpx",
        "requests",
        "aiohttp",
    ),
    # S19：`doctor` 的编排层（CLI 面，不经 WS）。与 L3 的 handler 同一款纪律：只向下
    # （storage/ + gitops/ + agent/ + logging），不碰 api/web——它不许借用任何 handler 的判定，
    # 也不许为了「复用」把 CLI 逻辑塞进网关。
    "diagnostics.py": (
        "postel_studio.api",
        "postel_studio.web",
        "postel_studio.orchestrator",
        "postel_studio.candidates",
        "fastapi",
        "starlette",
        "uvicorn",
    ),
    # ---- L4：页面（被 app import，自己不许反向 import api）----
    "web/assets.py": ("postel_studio.api",),
    # ---- 包入口与包标记：登记为「不设 forbiddin 列表」，但必须被登记 ----
    "__init__.py": (),
    "storage/__init__.py": (),
    "domain/__init__.py": (),
    "gitops/__init__.py": (),
    "api/__init__.py": (),
    "web/__init__.py": (),
    "remote/__init__.py": (),
}


def imports_of(path: Path) -> list[tuple[int, str]]:
    """返回 `(行号, 被 import 的模块路径)`：**已展开** `from x import y` 这种写法。

    为什么必须展开：`from postel_studio.api import app` 的 `node.module` 只到
    `postel_studio.api`，真正越界的是被 import 的 **子模块 `app`**（T14 那条边的常见写法）。
    只比对 `node.module` 会漏掉它——文档片段里原来的 `any(f in a.name …)` 就是在补这一刀。

    已知的近似：`from X import Y` 之后再用 `Y.Z` 这种**跨行**越界抓不到（只展开一层）。
    这条不做，是因为要抓它就得做符号表分析，而层规则里真正要防的边都是一层内的直接 import。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            out.append((node.lineno, node.module))
            out.extend(
                (node.lineno, f"{node.module}.{alias.name}")
                for alias in node.names
                if alias.name != "*"
            )
        elif isinstance(node, ast.Import):
            out.extend((node.lineno, alias.name) for alias in node.names)
    return out


def violations_for(rel: str, path: Path, forbidden: tuple[str, ...]) -> list[str]:
    bad: list[str] = []
    for lineno, module in imports_of(path):
        for prefix in forbidden:
            if module == prefix or module.startswith(prefix + "."):
                bad.append(
                    f"{rel}:{lineno} → import {module}（禁止：{prefix}，层规则见 02-layers §2）"
                )
                break
    return bad


def run(root: Path) -> int:
    package = root / "src" / "postel_studio"
    if not package.is_dir():
        print(f"找不到包目录：{package}", file=sys.stderr)
        return 2
    problems: list[str] = []
    present = {
        str(p.relative_to(package)): p
        for p in sorted(package.rglob("*.py"))
        if "__pycache__" not in p.parts
    }
    # 1) 新模块必须登记层（不登记 = 逃逸）
    for rel in sorted(present):
        if rel not in LAYERS:
            problems.append(f"{rel} → 未登记层依赖：在 gate-layers.py 的 LAYERS 里声明它的禁止项")
    # 2) 已登记的模块不许向上/成环
    for rel in sorted(present):
        forbidden = LAYERS.get(rel)
        if forbidden:
            problems.extend(violations_for(rel, present[rel], forbidden))
    for line in problems:
        print(f"FAIL {line}")
    if problems:
        print(f"\n层依赖门禁未通过：{len(problems)} 处违例", file=sys.stderr)
        return 1
    print(f"✅ 层依赖门禁通过（{len(present)} 个模块，{len(LAYERS)} 条登记）")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="层依赖门禁：只允许向下 import，且新模块必须登记")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="仓库根目录（默认是本脚本的上一级）",
    )
    args = parser.parse_args(argv)
    return run(args.root)


if __name__ == "__main__":
    sys.exit(main())
