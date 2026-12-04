"""Shared forbidden-prefix tuples used by the layer registry tables (C06).

每个 tuple 都是「同一档文件共用的一份事实源」；LAYERS 的行引用它们，改一处即全局生效。
"""

from __future__ import annotations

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
