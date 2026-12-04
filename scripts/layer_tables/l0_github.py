"""L0_GITHUB · C06 拆分出的层登记数据（键 = 相对 src/postel_studio/ 的路径）。"""

from __future__ import annotations

from layer_tables.rules import (
    _GITHUB_LEAF_FORBIDDEN,
    _GITHUB_NETWORK_FORBIDDEN,
    _GITHUB_RETRY_FORBIDDEN,
    _GITHUB_SERVICE_FORBIDDEN,
    _GITHUB_UPPER_FORBIDDEN,
    _RUN_SPEC_FORBIDDEN,
    _RUNNER_FORBIDDEN,
)

LAYERS_L0_GITHUB: dict[str, tuple[str, ...]] = {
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
}
