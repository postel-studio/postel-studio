"""路由表：S1 的 `/` 与 `/api/health`，S2 挂上网关 `/gateway/<路径令牌>`。

页面与内容原本是常量、**不依赖请求可变的变量**，故一次性构造。S2 引入的例外只有一处：
`/` 每渲染一次就签发一个**一次性 handshake ticket**（60 秒、用后即删，见 05 §1.1 的 S2 修订），
所以 `render_index` 每次请求都要跑一遍。页面里**不放**连接令牌，只有这个 ticket；
页面自身仍不需要认证（只含版本、状态根与一个一次性随机串）。
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Mapping
from typing import Final

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from postel_studio import __version__, native_dialog
from postel_studio.api import errors, gateway
from postel_studio.api.agents import AgentsService
from postel_studio.api.app_rpc import AppService
from postel_studio.api.audit_rpc import AuditService
from postel_studio.api.bots import BotService
from postel_studio.api.bundle import BundleService
from postel_studio.api.import_rpc import ImportRpc
from postel_studio.api.native_runs import NativeRunFactory
from postel_studio.api.protocol_rpc import (
    BotsService,
    FoldersService,
    GroupsService,
    ModelsService,
    SettingsService,
    ThreadsService,
)
from postel_studio.api.protocol_store import ProtocolStore, SettingsStore
from postel_studio.api.provider_rpc import ProviderRpc
from postel_studio.api.remote_rpc import RemoteAccountsService, RemoteService
from postel_studio.api.repo_rpc import DirectoryPickerLike, RepoRpc
from postel_studio.api.repository import RepositoryService
from postel_studio.api.runs import RunFactory, RunsService
from postel_studio.api.submission_rpc import (
    IntegrationRpc,
    NoMaintainerRoster,
    SubmissionRpc,
)
from postel_studio.api.task_rpc import TaskListService
from postel_studio.api.trajectory_rpc import TrajectoryService
from postel_studio.api.update_rpc import UpdateService
from postel_studio.api.workspace_rpc import WorkspaceRpc
from postel_studio.api.worktree_rpc import WorkstreamRpc, WorktreeRpc
from postel_studio.api.worktrees import WorktreeService
from postel_studio.candidates import CandidateService
from postel_studio.domain.protocol import ApprovalRuleSpec, approval_rules_for_run
from postel_studio.domain.workspaces import WorkspaceSelection
from postel_studio.gitops.worktree_provider import WorktreeProvider
from postel_studio.integration_service import IntegrationService
from postel_studio.orchestrator import EventHub, Orchestrator
from postel_studio.provider_service import ProviderService
from postel_studio.remote.github import ACCOUNT_FILE, GITHUB_DIR, GitHubService
from postel_studio.remote.github.service import open_github_service
from postel_studio.repo_service import RepoService
from postel_studio.runner import NativeSessionFactory, ProviderConfig
from postel_studio.runtime.approvals import InMemoryApprovalPark
from postel_studio.runtime.contract import ModelRef
from postel_studio.runtime.providers import ModelProvider
from postel_studio.runtime.registry import ProviderRegistry
from postel_studio.security.vault import Vault
from postel_studio.storage.db import (
    BotStore,
    CandidateStore,
    LeaseStore,
    ProviderStore,
    RemoteAccountStore,
    RepoStore,
    TaskStore,
)
from postel_studio.storage.integration_store import IntegrationStore
from postel_studio.storage.paths import state_root, vault_dir, worktrees_root
from postel_studio.storage.repo_bindings import RepoBindingStore
from postel_studio.storage.submission_store import SubmissionStore
from postel_studio.storage.workspace_store import WorkspaceStore
from postel_studio.storage.workstream_store import WorkstreamStore
from postel_studio.storage.worktree_store import WorktreeStore
from postel_studio.submission_service import SubmissionService
from postel_studio.web.assets import render_index
from postel_studio.workstream_service import WorkstreamService
from postel_studio.worktree_service import (
    TaskWorkspaceAcquirer,
    WorkspaceLifecycle,
)

API_VERSION: Final = "1"


def health() -> dict[str, object]:
    """内核存活应答。字段与 07-api-contract §2.1 `system.health` 对齐。"""
    return {
        "status": "ok",
        "version": __version__,
        "apiVersion": API_VERSION,
        "stateRoot": str(state_root()),
        "pid": os.getpid(),
    }


def create_app(
    ws_path: str = gateway.GATEWAY_PATH,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    provider_factory: Callable[[ModelRef, ProviderConfig], ModelProvider] | None = None,
    run_factory: RunFactory | None = None,
    spawn: Callable[[Callable[[], None]], None] | None = None,
    github_factory: Callable[[str, str], GitHubService] | None = None,
    provider_registry: ProviderRegistry | None = None,
    directory_picker: DirectoryPickerLike | None = None,
    update_fetcher: Callable[[], str] | None = None,
) -> FastAPI:
    """构造内核的 HTTP 应用。

    `ws_path` 由 `server.py` 生成（`/gateway/<状态根哈希>`）并写进 `server.json` 的 `wsPath`。
    `host`/`port` 是**这个进程真实在听的地址**：`/api/where` 回显它们，前端重连时据此判断
    自己是不是还连着同一个内核（D7）。默认值只给测试/进程内集成用，`server.py` 总是显式传。
    """
    app = FastAPI(title="Postel Studio Kernel", docs_url=None, redoc_url=None, openapi_url=None)
    tickets = gateway.TicketRegistry()
    root = str(state_root())
    # S3/S4：内核持有用户数据。store 与 gitops 在这里构造、**作为能力注入**给网关；
    # 网关因此不需要 import 任何业务/存储模块（06-pitfalls T14 的修法，别改回反向 import）。
    store = RepoStore()
    repositories = RepositoryService(store)
    # S6：Bot 的元数据在同一份 state.db 的另一张表（v3），charter 在状态根的文件里。
    # 一个 `BotStore` 给两个 service 用（每个 store 自开连接、自带一把锁）：S7 的工作区要知道
    # "这个 bot 属于这个仓库"，Bots 面板要知道"这个仓库有哪些 bot"，两处不能看到不同的世界。
    bot_store = BotStore()
    # U10：`protocol_store` 提前到 BotService 之前——`bot.create {folderId}`（additive 入参）
    # 要用它判分组是否存在、并走 D04a 的那个 profile 写入口。只是把同一个构造语句上移，
    # 不做第二次连接（ProtocolStore 自己一条连接、一把锁）。
    protocol_store = ProtocolStore()
    # V09（issue #127）：workspace 指针 / 移动史 / 每仓库授权的 v13 表。提前构造是因为
    # `bot.create {repoId}` 要在**同一次人的动作**里把这份仓库授权写下去（D5）。
    workspace_store = WorkspaceStore()
    bots = BotService(
        bot_store,
        store,
        protocol_store,
        grant_repo=lambda bot_id, repo_id, level: workspace_store.set_grant(
            bot_id, repo_id, level, granted_by="human"
        ),
    )
    # S7：工作区（git worktree）的分配与回收。它**不落库**（D4）：事实源是 git 与文件系统。
    worktrees = WorktreeService(store, bot_store)
    # D08（issue #124）：模型提供商注册表。它要 settings 文件（默认 provider/model/推理档位）
    # 与 G02 的同一个 vault（密钥只住在那里），所以这两个构造提前到这里——不是第二份实例：
    # settings 文件只有一个属主，vault 目录与 `open_github_service` 用的是同一个。
    settings_store = SettingsStore()

    # U28: one rule source for both run composition roots. It closes over the same SettingsStore
    # and is called once per run (no cache at boot), so a rule added in 设置 → 审批 takes effect on
    # the next run — not the next restart. A malformed stored value raises
    # `ApprovalRulesInvalidError`; each root turns that into a run failed before any event with the
    # registered INVALID_PARAMS code and an explicit message.
    def approval_rules_for_next_run() -> tuple[ApprovalRuleSpec, ...]:
        return approval_rules_for_run(settings_store.read())

    provider_store = ProviderStore()
    provider_vault = Vault(vault_dir())
    provider_service = ProviderService(
        provider_store,
        provider_vault,
        settings_store,
        env=ProviderConfig.from_env(),
    )
    # A01：原生 runtime 的组合根。凭据在**运行时**解析，boot 不需要 key（缺凭据只让 run 失败）；
    # `provider_factory` 是测试/验收注入 R02 FakeProvider 的接缝，生产不传。
    # D08：`provider_service` 同时是运行期解析器（Bot → 默认 → 环境，D5），任务路径因此与
    # 会话路径用同一个答案。
    runtime = NativeSessionFactory(
        ProviderConfig.from_env(),
        resolver=provider_service,
        provider_factory=provider_factory,
        approval_rules=approval_rules_for_next_run,
    )
    # S9：Agent 通道。A01 起由原生 runtime 回答（同一组帧，不再起子进程）；不落库（D12）。
    agents = AgentsService(runtime.config, resolver=provider_service)
    # S10：任务编排。`WorktreeService` 注入给编排器（S10 D13：编排器不 import api/*，
    # 环靠这里的装配消掉）；`EventHub` 是编排器线程 → 网关事件泵的桥（D11）。
    tasks = TaskStore()
    leases = LeaseStore()
    hub = EventHub()
    # S11：候选固化。它持有 RepoStore（解析允许根）与自己的 CandidateStore；
    # 与编排器一样由这里装配注入，不 import 同层 handler（D13）。
    candidate_store = CandidateStore()
    candidates = CandidateService(store, candidate_store, hub)
    # V07：编排器的 `WorktreeAcquirer` 缝在下面装配完 `worktree_rpc` 之后才填（同一个工作区
    # 取得路径：任务拿到的是工作流分支上的检出，而不是 S7 的占位分支）。`cancel_bot_work` 与
    # `close_stores` 都只在调用时读名字，所以构造顺序可以留在路由表收尾处。
    # ---- D04 RPC core (spec §3). A01's native runtime is also the production run factory for
    # chat runs; R06/R08 will absorb the D04 state binding and the scheduler. ----
    binding_store = RepoBindingStore()
    gh_factory: Callable[[str, str], GitHubService] = github_factory or (
        lambda owner, name: open_github_service(owner, name)
    )
    repo_read = RepoService(binding_store, github_adapter_factory=gh_factory)
    remote_accounts_store = RemoteAccountStore()
    # D04a's mirror migration: the shipped G02 `account.json` shows up in `remote_accounts` on
    # startup without a reconnect. A corrupt file is a warning (fail closed = no DB write).
    with contextlib.suppress(Exception):
        remote_accounts_store.migrate_legacy_github_account(
            state_root() / GITHUB_DIR / ACCOUNT_FILE
        )
    # The repo-independent auth surface of G02: connect/status/disconnect never touch the API path,
    # so the owner/name are unused (reads always build a per-repo service through `gh_factory`).
    account_service = gh_factory("postel", "account")
    # R05's one-shot parking channel: the loop gets it through `RunSpec.park`, `run.approve`
    # decides on the same instance. One channel, two directions (spec D9).
    approval_park = InMemoryApprovalPark()
    # U02: D04's `RunFactory` seam was declared here and never filled (D04's own U-D04-2), so the
    # shipped kernel failed every `thread.send` with `ADAPTER_UNAVAILABLE` and no chat could stream.
    # `NativeRunFactory` is that wiring — the composition root for one chat run, driving A01's
    # native runtime with R04's tools and R05's gate (see `api/native_runs.py` for what it
    # deliberately does not do). Tests/acceptance still inject a factory through `run_factory`.
    factory = run_factory or NativeRunFactory(
        provider_factory=provider_factory,
        park=approval_park,
        resolver=provider_service,
        record_model=protocol_store.set_run_model,
        # U21a (issue #145): the one snapshot the run saw, written once before the first token.
        record_input=protocol_store.record_run_input,
        # U28: read the custom approval rules for this run (fresh from settings.json).
        approval_rules=approval_rules_for_next_run,
    )
    # V09（issue #127）：run 开始时读指针、终态时交还租约。两件事都要工作区服务，而它要等
    # `worktree_provider` 装配完才存在——所以这里用**晚绑定**的闭包，`workspace_runtime`
    # 在同一个 `create_app()` 里稍后被赋值（调用发生在 run 真正开始时，绝不在构造期）。
    workspace_runtime: WorkspaceLifecycle | None = None

    def resolve_workspace(bot_id: str, ladder: str, run_id: str) -> WorkspaceSelection | None:
        if workspace_runtime is None:
            return None
        return workspace_runtime.resolve_for_run(bot_id, ladder, run_id=run_id)

    def release_workspace(worktree_id: str) -> object:
        if workspace_runtime is None:
            return None
        return workspace_runtime.release_for_run(worktree_id)

    # U05-S20：审批卡的「查看提交」要知道 (repo, bot) 当前活跃工作流上的活跃提交。两个服务
    # 都在下面 M4 段才装配出来，所以和 `workspace_runtime` 一样用**晚绑定**的闭包——调用发生
    # 在一次 run 真的停在审批门时，绝不在构造期。
    submission_link: Callable[[str, str], str | None] | None = None

    def resolve_submission(repo_id: str, bot_id: str) -> str | None:
        if submission_link is None:
            return None
        return submission_link(repo_id, bot_id)

    runs = RunsService(
        protocol_store,
        bot_store,
        settings_store,
        publisher=hub,
        factory=factory,
        spawn=spawn,
        park=approval_park,
        workspace_resolver=resolve_workspace,
        workspace_release=release_workspace,
        submission_link=resolve_submission,
    )
    # U21a (issue #145): the trajectory read frames. Read-only over the v14 `run_inputs` row and
    # the persisted `events`; it never writes and publishes nothing. `BotStore` is injected for the
    # one existence check (`trajectory.list` on an unknown id is INVALID_PARAMS, not an empty page).
    trajectory = TrajectoryService(protocol_store, bot_store)

    def cancel_bot_work(bot_id: str) -> list[str]:
        """Stop a deleted Bot's in-flight work (D04 spec D3): M3 task first, then native run."""
        cancelled: list[str] = []
        active_task = tasks.active_for_bot(bot_id)
        if active_task is not None:
            with contextlib.suppress(Exception):
                orchestrator.cancel({"taskId": active_task.task_id})
                cancelled.append(active_task.task_id)
        cancelled.extend(runs.cancel_for_bot(bot_id))
        return cancelled

    d04_bots = BotsService(
        protocol_store,
        bot_store,
        store,
        bots,
        settings=settings_store,
        cancel_for_bot=cancel_bot_work,
    )
    # U22 (issue #145): 导入智能体. Reuses the same `BotStore` the roster reads and the same
    # `SettingsStore` `bot.create` inherits `defaultApprovalMode` from — no second store, no schema.
    import_rpc = ImportRpc(bot_store, settings_store)
    folders = FoldersService(protocol_store, bot_store)
    groups = GroupsService(protocol_store, bot_store)
    threads = ThreadsService(protocol_store, bot_store, store)
    models = ModelsService(provider_registry or ProviderRegistry.from_mappings([]))
    settings = SettingsService(settings_store)
    # U25：「连接应用」只重复用这一次握手票登记表（一次性、60 秒），不另建一套授权。
    app_pair = AppService(tickets, ws_path)
    # U30：「检查更新」—— 一次调用只读一次 PyPI 的发布版本；fetcher 是测试接缝（生产不传）。
    update = UpdateService(update_fetcher)
    # U26 (issue #167): 导出 / 导入 —— 复用 D05 的 manifest / 校验（storage.backup），只多一个 zip
    # 容器与状态根旁的暂存目录；运行中的 state.db 永不在这里被替换（restore 仍是唯一换入路径）。
    bundle_service = BundleService(state_root())
    # D08: the eight provider frames (list/create/update/delete, model.create/update/delete, probe).
    provider_rpc = ProviderRpc(provider_service)
    # U15 D1：文件夹选择器由内核这一侧提供（页面拿不到绝对路径）。注入而不是内建，
    # 这样没有图形界面的部署答 `NOT_SUPPORTED`，测试则可以塞一个固定的假实现。
    # U15 D1：文件夹选择器由内核这一侧提供（页面拿不到绝对路径）。注入而不是内建，
    # 这样没有图形界面的部署答 `NOT_SUPPORTED`，测试可以塞一个固定答案的假实现
    # （进程内验收就在没有桌面环境的地方跑，真对话框会把整条测试拖到超时）。
    d04_repos = RepoRpc(
        repo_read,
        repositories,
        bots=bot_store,
        picker=directory_picker
        if directory_picker is not None
        else native_dialog.DirectoryPicker(),
    )
    # ---- D04b: the M4 repo domain (V02–V05). Four stores, four services, three handlers. The
    # services own every rule (worktree lifecycle, workstream allocation, the submission/round state
    # machine, the eight integration gates); these handlers only map params ↔ ports and payloads.
    # `emit` is deliberately **not** wired to the hub: the doc-19 §7 event names are not registered
    # WS topics, so publishing them would be a dead surface (spec D12) — outcomes travel in the
    # response. A later slice that registers the topics passes the hub adapter into these same
    # constructors without touching the handlers.
    worktree_store = WorktreeStore()
    workstream_store = WorkstreamStore()
    submission_store = SubmissionStore()
    integration_store = IntegrationStore()

    def workspace_event(topic: str, payload: Mapping[str, object]) -> None:
        """The sink the provider's `workspace.*` lifecycle events never had (plan §0.2(c)).

        V09 registers the four lifecycle topics (`workspace.acquired` / `released` / `reset` /
        `dirty`) and the new bot-scoped `workspace.moved`, so each event travels under its own name
        with the payload the provider already builds — no re-shaping at the sink. They are **not**
        folded into `workspace.updated`: that topic's documented payload is a *thread* event
        (`{threadId, runId, path, branch, worktreeId}`), and the provider events deliberately never
        carry a path (05 §4.2). Two shapes, two topics.
        """
        # One literal per topic on purpose: the protocol-conformance scan reads `publish("…")`
        # call sites and proves every name is registered. A forwarded variable would be an
        # unverifiable site (and would need a tolerance entry in the test contract).
        with contextlib.suppress(Exception):
            if topic == "workspace.acquired":
                hub.publish("workspace.acquired", dict(payload))
            elif topic == "workspace.released":
                hub.publish("workspace.released", dict(payload))
            elif topic == "workspace.reset":
                hub.publish("workspace.reset", dict(payload))
            elif topic == "workspace.dirty":
                hub.publish("workspace.dirty", dict(payload))
            elif topic == "workspace.moved":
                hub.publish("workspace.moved", dict(payload))

    worktree_provider = WorktreeProvider(
        worktree_store,
        worktrees_root=worktrees_root(),
        emit=workspace_event,
        # U27: the global checkout cap is a **settings** value read fresh at every mint, so a
        # `settings.set {checkoutLimit}` applies to the next allocation with no restart. The
        # provider is the only place that runs `git worktree add`; see
        # `WorktreeProvider._add_checkout`.
        checkout_limit=lambda: settings_store.read().checkout_limit,
    )
    workspace_runtime = WorkspaceLifecycle(
        worktree_provider,
        workspace_store,
        repos=store,
        task_leases=leases,
        emit=workspace_event,
    )
    # V09 (D6/B20): a crashed chat run must not strand its checkout as WORKTREE_BUSY forever.
    with contextlib.suppress(Exception):
        worktree_provider.reclaim_stale_leases()
    # F-10 (U16): the same reasoning for the **run** itself. After a restart nothing can advance a
    # queued/running/waiting_approval row, and leaving it active makes the thread refuse new turns.
    with contextlib.suppress(Exception):
        protocol_store.interrupt_orphan_runs()
    workstream_service = WorkstreamService(workstream_store, store, worktrees=worktree_store)
    submission_service = SubmissionService(
        submission_store,
        workstreams=workstream_store,
        worktrees=worktree_store,
        repos=store,
        bindings=binding_store,
        reviewers=NoMaintainerRoster(),
    )

    def find_active_submission(repo_id: str, bot_id: str) -> str | None:
        """U05-S20：这个 Bot 在这个仓库的**活跃工作流**上的活跃提交，没有就是 `None`。

        与 `submission.create` 用的是同一条工作流（`(repo, bot)` 的 `active` 行是 V03 的单行
        不变量）；不预分配 id、不猜「这次 run 将来会创建的那一单」。
        """
        workstream = workstream_service.active_for(repo_id, bot_id)
        if workstream is None:
            return None
        record = submission_service.active_for_workstream(workstream.workstream_id)
        return None if record is None else record.submission_id

    submission_link = find_active_submission

    integration_service = IntegrationService(
        integration_store,
        submissions=submission_store,
        workstreams=workstream_store,
        repos=store,
        bindings=binding_store,
        worktrees=worktree_provider,
    )
    worktree_rpc = WorktreeRpc(
        worktree_provider,
        worktrees,
        store,
        bot_store,
        workstream_service,
        workspaces=workspace_runtime,
    )
    workspace_rpc = WorkspaceRpc(workspace_runtime, bot_store, protocol_store)
    workstream_rpc = WorkstreamRpc(workstream_service, store)
    submission_rpc = SubmissionRpc(submission_service, integration_service)
    integration_rpc = IntegrationRpc(integration_service)
    # V07 (D5)：派活与 RPC 用同一个工作区取得路径。之前这里传的是 S7 的 `worktrees`
    # （git-only、不落库、占位分支），于是任务写出来的东西不在工作流分支上——提交页永远拿不到。
    # 编排器只把它当成 `dict → dict` 的能力，`FrameError` 的码原样透传（orchestrator.py:383）。
    orchestrator = Orchestrator(
        bot_store,
        tasks,
        leases,
        TaskWorkspaceAcquirer(worktree_rpc.acquire),
        candidates,
        hub,
        session_factory=runtime,
        workspaces=workspace_runtime.selection,
    )
    remote_accounts = RemoteAccountsService(
        remote_accounts_store, protocol_store, account_service, hub
    )
    remote = RemoteService(repo_read, hub)
    # D07: `task.list` (Actions) and the scoped/paged `audit.list`. Both are plain reads over
    # stores the kernel already holds; neither touches the orchestrator's private payload mapping.
    task_list = TaskListService(tasks, store, bot_store)
    audit = AuditService(store, bot_store)

    def close_stores() -> None:
        """U10（S15 收口）：进程退出时关闭所有 store 连接 + 等 worker 收场。

        顺序有讲究：先等 worker 退尽（否则它们的 finally 还写库），再关连接；
        每个 close 幂等，单个失败不阻断其余连接回收。
        """
        orchestrator.wait_idle(timeout=10.0)
        for item in (
            tasks,
            leases,
            candidate_store,
            bot_store,
            store,
            protocol_store,
            binding_store,
            remote_accounts_store,
            provider_store,
            worktree_store,
            workspace_store,
            workstream_store,
            submission_store,
            integration_store,
        ):
            with contextlib.suppress(Exception):
                item.close()

    app.state.close_stores = close_stores  # server.py 的 finally 调用（lifespan=off）

    def index() -> HTMLResponse:
        # U07-S19：四个偏好键（密度/语言/时区/两个聊天开关）在页面 **首帧** 就要正确，
        # 所以每次渲染读一次 settings.json 并交给 render_index（客户端偏好不走帧也能生效）。
        # 读的是同一个 SettingsStore（D17 的 fail-soft 读），不是第二份状态。
        stored = settings_store.read()
        page = render_index(
            version=__version__,
            api_version=API_VERSION,
            state_root=root,
            handshake_ticket=tickets.issue(),
            ws_path=ws_path,
            error_text=errors.ERROR_TEXT,
            unknown_code_text=errors.UNKNOWN_CODE_TEXT,
            density=stored.density,
            timezone=stored.timezone,
            locale=stored.locale,
            enter_to_send=stored.chat_enter_to_send,
            show_tool_activity=stored.chat_show_tool_activity,
            stream_replies=stored.chat_stream_replies,
            auto_load_images=stored.chat_auto_load_images,
        )
        return HTMLResponse(
            page, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        )

    app.get("/", response_class=HTMLResponse)(index)

    @app.get("/api/health")
    def health_route() -> dict[str, object]:
        return health()

    @app.get("/api/where")
    def where_route() -> dict[str, object]:
        """内核自己的位置（D7）：`host`/`port`/`wsPath`/`pid`。

        **不读 `server.json`**——那份文件可能已被新内核覆盖，也可能已删；这里回的是**本进程
        真实在听的绑定**（由 `server.py` 传进来），所以「问到的地址」永远指向答话的这个内核。
        只含地址类信息，不含 token / ticket，故与 `/` 一样不需要认证。
        """
        return {"host": host, "port": port, "wsPath": ws_path, "pid": os.getpid()}

    # health() 在这里定义、注入给网关：网关不反向 import 本模块，环被消掉而不是被绕开。
    gateway.install(
        app,
        ws_path,
        tickets,
        gateway.Providers(
            health=health,
            repo_bind=d04_repos.bind,  # D04: local delegates to M3; github goes through V01
            repo_list=repositories.list,
            repo_branches=repositories.branches,  # S4
            repo_diff=repositories.diff,  # S5
            bot_list=d04_bots.list,  # S6 载荷（repoId）；D04 全局名册（无 repoId）
            bot_create=d04_bots.create,  # S8 载荷（repoId）；D04 全局创建（无 repoId）
            bot_set_permission=bots.set_permission,  # S8
            memory_charter_get=bots.charter_get,  # S6
            memory_context_preview=bots.context_preview,  # S17
            worktree_acquire=worktree_rpc.acquire,  # V07/V09: create + select, one path
            worktree_create=worktree_rpc.create,  # V09 D8: mint one checkout
            workspace_get=workspace_rpc.get,  # V09: where this Bot stands
            workspace_list=workspace_rpc.list,  # V09: every checkout it owns
            workspace_use=workspace_rpc.use,  # V09: move the pointer (human/caller)
            workspace_grant=workspace_rpc.grant,  # V09 D5: per-repo ceiling (human only)
            trajectory_list=trajectory.list,  # U21a: a Bot's runs, newest first, keyset-paged
            trajectory_get=trajectory.get,  # U21a: one run's snapshot + ordered steps
            trajectory_export=trajectory.export,  # U21b: the same steps as bounded JSONL text
            worktree_list=worktrees.list,  # S7 (frozen 07 §2.8 payload)
            worktree_release=worktree_rpc.release,  # V07: lease first, then S7's removal
            agent_list=agents.list,  # S9
            agent_capabilities=agents.capabilities,  # S9
            task_dispatch=orchestrator.dispatch,  # S10
            task_status=orchestrator.status,  # S10
            task_latest=orchestrator.latest,  # S15：重连恢复中断态
            audit_list=audit.list,  # S16 rows, D07 scopes + pages them
            task_list=task_list.list,  # D07: repo/bot-scoped runs, keyset-paged
            task_cancel=orchestrator.cancel,  # S10
            candidate_list=candidates.list,  # S11
            candidate_approve=candidates.approve,  # S13
            candidate_reject=candidates.reject,  # S13
            # ---- D04 RPC core ----
            bot_get=d04_bots.get,
            bot_presets=d04_bots.presets,
            bot_update=d04_bots.update,
            bot_delete=d04_bots.delete,
            bot_import_inspect=import_rpc.inspect,
            bot_import=import_rpc.create,
            folder_list=folders.list,
            folder_create=folders.create,
            folder_rename=folders.rename,
            folder_delete=folders.delete,
            group_list=groups.list,
            group_get=groups.get,
            group_create=groups.create,
            group_update=groups.update,
            group_delete=groups.delete,
            group_members_add=groups.add_members,
            group_members_remove=groups.remove_members,
            thread_list=threads.list,
            thread_get=threads.get,
            thread_create=threads.create,
            thread_messages=threads.messages,
            thread_read=threads.read,
            thread_send=runs.send,
            thread_interrupt=runs.interrupt_thread,
            thread_subscribe=threads.subscribe,
            run_status=runs.status,
            run_cancel=runs.cancel,
            run_retry=runs.retry,
            run_approve=runs.approve,
            session_get=runs.session_get,
            model_list=models.list,
            settings_get=settings.get,
            settings_set=settings.set,
            app_pair=app_pair.pair,
            app_update_check=update.check,
            bundle_export=bundle_service.export,
            bundle_import_inspect=bundle_service.inspect_import,
            bundle_import=bundle_service.import_bundle,
            provider_list=provider_rpc.list,
            provider_create=provider_rpc.create,
            provider_update=provider_rpc.update,
            provider_delete=provider_rpc.delete,
            provider_model_create=provider_rpc.model_create,
            provider_model_update=provider_rpc.model_update,
            provider_model_delete=provider_rpc.model_delete,
            provider_models_probe=provider_rpc.probe,
            repo_inspect=d04_repos.inspect,
            repo_pick=d04_repos.pick,
            repo_get=d04_repos.get,
            repo_tree=d04_repos.tree,
            repo_readme=d04_repos.readme,
            repo_commits=d04_repos.commits,
            repo_file=d04_repos.file,  # D07: one file as a view
            repo_stats=d04_repos.stats,  # D07: bounded numbers from local git
            repo_forks=d04_repos.forks,  # U04-S44: G08's optional fork read
            repo_update=d04_repos.update,
            repo_unbind=d04_repos.unbind,
            repo_review_submit=d04_repos.submit_review,  # U31: remote PR review (capability-gated)
            remote_account_list=remote_accounts.list,
            remote_account_connect=remote_accounts.connect,
            remote_account_disconnect=remote_accounts.disconnect,
            remote_issue_list=remote.issue_list,  # D07: G01's listIssues, exposed
            remote_pr_list=remote.pr_list,
            remote_pr_get=remote.pr_get,
            remote_pr_create=remote.pr_create,
            remote_comment_post=remote.comment_post,
            # ---- D04b: the groups D04 deferred + the persisted-events read frame. ----
            thread_events=threads.events,
            worktree_get=worktree_rpc.get,
            worktree_reset=worktree_rpc.reset,
            workstream_list=workstream_rpc.list,
            workstream_get=workstream_rpc.get,
            workstream_allocate=workstream_rpc.allocate,
            workstream_abandon=workstream_rpc.abandon,
            submission_list=submission_rpc.list,
            submission_get=submission_rpc.get,
            submission_create=submission_rpc.create,
            submission_diff=submission_rpc.diff,
            review_start=submission_rpc.start,
            review_comment=submission_rpc.comment,
            review_decide=submission_rpc.decide,
            submission_integrate=integration_rpc.integrate,
        ),
        hub=hub,  # S10 D11：subscribe / evt 泵的数据源
    )
    return app
