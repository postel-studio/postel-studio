"""L3_HANDLERS · C06 拆分出的层登记数据（键 = 相对 src/postel_studio/ 的路径）。"""

from __future__ import annotations

LAYERS_L3_HANDLERS: dict[str, tuple[str, ...]] = {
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
}
