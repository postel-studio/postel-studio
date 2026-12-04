"""L0_STORAGE · C06 拆分出的层登记数据（键 = 相对 src/postel_studio/ 的路径）。"""

from __future__ import annotations

from layer_tables.rules import (
    _RUN_QUEUE_FORBIDDEN,
    _RUNTIME_STORE_FORBIDDEN,
    _SCHEDULER_FORBIDDEN,
)

LAYERS_L0_STORAGE: dict[str, tuple[str, ...]] = {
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
}
