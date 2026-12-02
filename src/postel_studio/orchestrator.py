"""派活编排（S10）：帧回答 `queued`，工作线程拥有全部慢活（D1/D2）。

本模块是 02 §2 `task` Service 的落点。三条纪律：

1. **不 import 任何 `api/*` handler**（D13）：`WorktreeService` 由 `app` 装配时注入，
   环靠构造消掉而不是靠豁免。允许的依赖只有 `storage/`、`domain/`、`frames` 与 A01 的
   `run_spec`（纯接口）；原生 runtime 的装配在 `runner.py`，由 `app` 注入（A01 D1）。
2. **权限判定在执行前**（D4 / 05 §2.1）：`dispatch` 先查 Bot 权限再建行、再起线程；
   工作线程不再查——它只可能被通过了判定的 dispatch 启动，判定与执行之间没有第二条路。
3. **状态机只经 `TaskStore.transition`**（D6）：并发下（cancel 与 worker 同时迁移）输家
   拿到 `None`，把行当终态处理——绝不重试，绝不覆盖。
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from typing import Final, Protocol, cast

from postel_studio import run_spec
from postel_studio.api import frames
from postel_studio.domain.models import (
    TASK_ACTIVE,
    Bot,
    Candidate,
    Permission,
    Task,
    WorktreeLease,
    permission_covers,
    prompt_ok,
    ref_name_ok,
    ulid,
)
from postel_studio.domain.workspaces import WorkspaceSelection
from postel_studio.memory import inject as context_inject
from postel_studio.storage import paths as state_paths
from postel_studio.storage.db import (
    LEASE_RECLAIMED_ACTION,
    BotStore,
    LeaseStore,
    TaskStore,
)

logger = logging.getLogger(__name__)

INVALID_PARAMS: Final = frames.INVALID_PARAMS
INTERNAL: Final = frames.INTERNAL
BUSY: Final = "BUSY"
PERMISSION_DENIED: Final = "PERMISSION_DENIED"
ADAPTER_UNAVAILABLE: Final = "ADAPTER_UNAVAILABLE"
CONTEXT_CONFLICT: Final = "CONTEXT_CONFLICT"  # S17 / 07 §1.3 已登记，首次使用

MSG_CONTEXT_CONFLICT: Final = "上下文规范冲突：仓库层与 Bot charter 的权限声明不一致"

MSG_TASK_ID_INVALID: Final = "taskId 参数缺失或不是字符串"
MSG_TASK_NOT_FOUND: Final = "找不到这个任务"
MSG_TASK_FINISHED: Final = "任务已结束，不能再取消"
MSG_BOT_ID_INVALID: Final = "botId 参数缺失或不是字符串"
MSG_BOT_NOT_FOUND: Final = "找不到这个 Bot"
MSG_PROMPT_INVALID: Final = "prompt 必须是非空文本（≤ 32 KiB）"
MSG_BASE_REF_INVALID: Final = "baseRef 参数不合法"
MSG_PERMISSION_DENIED: Final = "这个 Bot 是 L0（只读），不能派活"
MSG_BUSY: Final = "该 Bot 已有任务在跑"
MSG_UNEXPECTED: Final = "任务执行失败"

# 派活需要的最低权限（D4）：任务写工作区 = L1 的授权范围。
DISPATCH_MIN_PERMISSION: Final = Permission.L1


type WorkspacePointerReader = Callable[[str, str], "WorkspaceSelection | None"]
"""V09: `(botId, ladder)` → where the Bot stands (the pointer read, §2 D2)."""


class WorktreeAcquirer(Protocol):
    """`WorktreeService.acquire` 的形状（注入用；orchestrator 不 import 它）。"""

    def acquire(self, params: dict[str, object]) -> dict[str, object]: ...


class CandidateMaker(Protocol):
    """`candidates.CandidateService` 的形状（S11 D13：不 import 同层模块）。"""

    def snapshot_base(self, worktree_path: str) -> str: ...

    def emerge(
        self, *, task: Task, repo_id: str, worktree_path: str, base_sha: str
    ) -> Candidate | None: ...

    def discard(self, candidate_id: str) -> None: ...


class EventHub:
    """线程安全的 pub/sub（D11）。

    订阅者 = 一条网关连接（一个 `asyncio.Queue` + topic 集合）。publish 从**工作线程**
    发生，而 `asyncio.Queue` 不是线程安全的——所以投递走 `loop.call_soon_threadsafe`：
    真正的入队发生在连接所属的事件循环里，顺序与帧序一致。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: dict[
            int,
            tuple[
                frozenset[str],
                asyncio.Queue[tuple[str, dict[str, object]]],
                asyncio.AbstractEventLoop,
            ],
        ] = {}
        self._next_handle = 1

    def subscribe(
        self,
        topics: frozenset[str],
        queue: asyncio.Queue[tuple[str, dict[str, object]]],
        loop: asyncio.AbstractEventLoop,
    ) -> int:
        """登记一条连接。返回句柄（`replace` / `unsubscribe` 用）。"""
        with self._lock:
            handle = self._next_handle
            self._next_handle += 1
            self._subs[handle] = (frozenset(topics), queue, loop)
        return handle

    def replace(self, handle: int, topics: frozenset[str]) -> bool:
        """把一条已登记连接的 topic 集合**整个换掉**（D11：重复 subscribe = 替换）。"""
        with self._lock:
            entry = self._subs.get(handle)
            if entry is None:
                return False
            self._subs[handle] = (frozenset(topics), entry[1], entry[2])
        return True

    def unsubscribe(self, handle: int) -> None:
        """注销（连接断开时由网关调用；重复调用无害）。"""
        with self._lock:
            self._subs.pop(handle, None)

    def publish(self, topic: str, data: dict[str, object]) -> None:
        """向所有订了这个 topic 的连接投递。循环已死的连接静默跳过（网关自己会清理）。"""
        with self._lock:
            subscribers = list(self._subs.values())
        for topics, queue, loop in subscribers:
            if topic not in topics:
                continue
            try:
                loop.call_soon_threadsafe(queue.put_nowait, (topic, data))
            except RuntimeError:  # 事件循环已关：连接正在死，网关的 finally 会注销它
                continue


class Orchestrator:
    """`task.dispatch` / `task.status` / `task.cancel` 的业务编排（S10）。

    构造时做三件一次性的事：先按锁判定自己是不是这个状态根的唯一内核，是就回收上一任留下的
    全部活跃租约（C03 D1）；再把上次内核留下的活跃任务标 `interrupted`（D7）；
    之后每个 dispatch 起一个 worker 线程，一任务一线程（D8）。

    **顺序不能换**：租约先释放、任务后标 `interrupted`，两者才描述同一件事——"上一任内核
    整个没了"。反过来会让中间态的库同时有"活跃租约 + 终态任务"，而那条活跃租约正是下一刀
    `dispatch` 撞 `leases_active_per_bot` 的原因（C03 §2）。
    """

    def __init__(
        self,
        bots: BotStore,
        tasks: TaskStore,
        leases: LeaseStore,
        worktrees: WorktreeAcquirer,
        candidates: CandidateMaker,
        hub: EventHub,
        *,
        session_factory: run_spec.SessionFactory | None = None,
        workspaces: WorkspacePointerReader | None = None,
    ) -> None:
        self._bots = bots
        self._tasks = tasks
        self._leases = leases
        self._worktrees = worktrees
        self._candidates = candidates
        self._hub = hub
        # V09 (issue #127, §2 D2): the pointer read for the **task** composition root. Injected as a
        # `(botId, ladder) -> selection | None` callable because the grant table belongs to the
        # composition root and this module must not import `api/*` (S10 D13).
        self._workspaces = workspaces
        # A01：会话工厂由组合根（`runner.NativeSessionFactory`）注入；没有注入的内核
        # 用 fail-closed 的默认值（不联网、不起进程，任务落 failed+ADAPTER_UNAVAILABLE）。
        self._factory = cast(
            run_spec.SessionFactory,
            run_spec.unconfigured_session if session_factory is None else session_factory,
        )
        self._sessions: dict[str, run_spec.AgentSession] = {}  # task_id → 活会话（cancel 用）
        self._sessions_lock = threading.Lock()
        self._workers: set[threading.Thread] = set()  # 活着的 worker（wait_idle / S15 收场用）
        self._cancel_requested: set[str] = set()  # 会话建好前到达的 cancel（D10 的窗口）
        # C03 D1：先回收租约，再标任务——同一件事（上一任内核没了）的两半，顺序见类 docstring。
        # 只有**拥有**内核锁的进程才许回收（`owns_state_root()`）：进程内再构造一个编排器
        # （测试、`create_app()` 直连）不该把别人正在用的活跃租约当成孤儿。
        self._reclaimed_leases = (
            self._leases.release_orphans() if state_paths.owns_state_root() else []
        )
        self._tasks.mark_interrupted()  # D7：重启记账。queued 也标（同 D7 的理由）
        if self._reclaimed_leases:
            # 一次启动一条汇总，逐条明细在 `audit_log`（`lease.reclaimed`）。租约泄漏过是
            # 事故，不是日常噪声——但也不能每回收一条就喊一次。
            logger.warning(
                "启动期回收了 %d 条上一任内核遗留的活跃租约（明细见 audit_log 的 %s）",
                len(self._reclaimed_leases),
                LEASE_RECLAIMED_ACTION,
            )

    @property
    def reclaimed_leases(self) -> list[WorktreeLease]:
        """这次构造（= 这次启动）回收了哪些租约（只读，可观测用）。"""
        return list(self._reclaimed_leases)

    # -- 帧方法 --------------------------------------------------------------
    def dispatch(self, params: dict[str, object]) -> dict[str, object]:
        """`task.dispatch`（07 §4.3）。校验 → 判权 → BUSY 检查 → 建行 → 起线程 → 应答。

        这里**只做**入参侧的事；任何可能超过毫秒级的工作（git、子进程）都在 worker 里。
        `tasks.insert` 撞活跃索引是 BUSY 的数据级后备（D5）——检查-再插入的竞态由它兜底。
        """
        bot = self._require_bot(params)
        prompt = params.get("prompt")
        if not prompt_ok(prompt):
            raise self._fail(INVALID_PARAMS, MSG_PROMPT_INVALID)
        base_ref = params.get("baseRef")
        if base_ref is not None and (not isinstance(base_ref, str) or not ref_name_ok(base_ref)):
            raise self._fail(INVALID_PARAMS, MSG_BASE_REF_INVALID)
        if not permission_covers(bot.permission, DISPATCH_MIN_PERMISSION):  # D4：先于一切执行
            raise self._fail(PERMISSION_DENIED, MSG_PERMISSION_DENIED)
        if self._tasks.active_for_bot(bot.bot_id) is not None:
            raise self._fail(BUSY, MSG_BUSY)
        task = Task(
            task_id=ulid(),
            bot_id=bot.bot_id,
            trigger="manual",
            trigger_key=None,
            prompt=prompt if isinstance(prompt, str) else "",
            base_ref=base_ref if isinstance(base_ref, str) else None,
            state="queued",
            candidate_id=None,
            error_code=None,
            created_at=time.time(),
            started_at=None,
            ended_at=None,
        )
        try:
            self._tasks.insert(task)
        except sqlite3.IntegrityError:  # 竞态输家：检查之后别人插进了活跃行
            raise self._fail(BUSY, MSG_BUSY) from None
        worker = threading.Thread(
            target=self._run, args=(task, bot.repo_id), daemon=True, name=f"task-{task.task_id[:8]}"
        )
        with self._sessions_lock:
            self._workers.add(worker)
        worker.start()
        return {"taskId": task.task_id, "state": task.state, "botId": task.bot_id}

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """等所有 worker 退出（测试收场与 S15 优雅停机都用它）。超时回 `False`。"""
        deadline = time.monotonic() + timeout
        for worker in self._snapshot_workers():
            remaining = max(0.0, deadline - time.monotonic())
            worker.join(remaining)
            if worker.is_alive():
                return False
        return True

    def _snapshot_workers(self) -> list[threading.Thread]:
        with self._sessions_lock:
            return list(self._workers)

    def status(self, params: dict[str, object]) -> dict[str, object]:
        """`task.status`（07 §2.2）：按 id 取任务载荷。不存在 → `INVALID_PARAMS`。"""
        task = self._require_task(params)
        return self._payload(task)

    def latest(self, params: dict[str, object]) -> dict[str, object] | None:
        """`task.latest`（S15）：某 Bot 最近一条任务，供页面重连后恢复中断态。

        `botId` 必需；Bot 不存在 → `INVALID_PARAMS`（与 status 同口径）。没有任务 → `None`。
        只读，不订阅事件，也不触发任何 worker。
        """
        bot = self._require_bot(params)
        task = self._tasks.latest_for_bot(bot.bot_id)
        return None if task is None else self._payload(task)

    def audit_list(self, params: dict[str, object]) -> list[dict[str, object]]:
        """S16 D4：`audit.list`——只读审计行（可选 `botId` 过滤）；不读 key / prompt。"""
        bot_id = params.get("botId")
        if bot_id is not None and not isinstance(bot_id, str):
            raise self._fail(INVALID_PARAMS, MSG_BOT_ID_INVALID)
        return state_paths.read_audit(bot_id=bot_id)

    def cancel(self, params: dict[str, object]) -> dict[str, object]:
        """`task.cancel`（07 §2.2）。queued 直接迁移；running 发会话取消，迁移交给 worker
        （实测：prompt 应答在 ~0.3s 内带 `stopReason: "cancelled"` 回来）。终态 → `INVALID_PARAMS`。

        C04：`transition` 的原子性只覆盖**写**，不覆盖「调用方读到的那一格」。读到 `queued`
        不等于迁移时还是 `queued`——worker 可能在这两步之间认领了行。此时
        `transition("cancelled")` 会走合法边 `running → cancelled` **成功**，行变终态，而
        worker 已经过了自己的那次认领，没人告诉它停下：它会建会话、把整个 prompt 跑完
        （实测：取消应答 `cancelled` 之后工作区里多出文件）。所以 queued 分支在迁移成功后
        还要看行自己的证据：`started_at` 只在 `queued → running` 写（`TaskStore.transition`），
        它非空 = 迁移前 worker 已认领 = 必须把取消投给会话（`_request_session_cancel`）。
        """
        task = self._require_task(params)
        if task.state == "queued":
            updated = self._tasks.transition(task.task_id, "cancelled")
            if updated is not None:
                if updated.started_at is not None:  # C04：迁移前已被认领，取消要投给 worker
                    self._request_session_cancel(task.task_id)
                self._publish(updated)
                return self._payload(updated)
            return self._payload(self._require_task(params))  # 输了竞态：行已是终态，如实回它
        if task.state == "running":
            self._request_session_cancel(task.task_id)
            return self._payload(task)
        raise self._fail(INVALID_PARAMS, MSG_TASK_FINISHED)

    def _request_session_cancel(self, task_id: str) -> None:
        """把取消投给会话；会话还没建好就留记号，worker 建好立刻取消（D10 的窗口）。

        整个「取会话 / 留记号」在 `_sessions_lock` 里，worker 的「登记会话 + 读记号」也在同
        一把锁里，于是两者必有一前一后：先留记号则 worker 读到它，先登记会话则这里直接取消。
        **不存在**两边都以为对方会做的窗口——这是 C04 把 queued 分支也走这条路径的前提。
        """
        with self._sessions_lock:
            session = self._sessions.get(task_id)
            if session is None:  # 会话还没建好（正取工作区）：留记号，worker 建好立刻取消
                self._cancel_requested.add(task_id)
        if session is not None:
            session.cancel()

    # -- 工作线程 --------------------------------------------------------------
    def _run(self, task: Task, repo_id: str) -> None:
        """一任务一线程（D1/D8）。全部慢活在这里：工作区 → 会话 → prompt → 记账。

        任何失败都翻成 `failed` + 稳定码（D15）：任务已经发生了，拒绝应答是撒谎。
        `finally` 三件事缺一不可：回收会话、释放租约、清登记——publish 在 finally
        之外做（线程栈展开时 publish 自己不许再抛）。

        A01：会话由 `run_spec.RunSpec` 描述（工作区/提示词/存储的 provider+model/权限/审批
        模式），由组合根注入的工厂变成原生 runtime 会话。这里不再认识 ACP、通道或子进程。
        """
        session: run_spec.AgentSession | None = None
        try:
            # queued 阶段被取消：worker 什么都不做就退出（D10 的"无副作用"）。
            if self._is_terminal(task.task_id):
                return
            acquired = self._worktrees.acquire(
                {"repoId": repo_id, "botId": task.bot_id, "baseRef": task.base_ref}
            )
            path = acquired.get("path")
            if not isinstance(path, str) or not path:
                raise self._fail(INTERNAL, MSG_UNEXPECTED)
            self._insert_lease(task, path)
            running = self._tasks.transition(task.task_id, "running")
            if running is None:  # cancel 赢了竞态
                return
            self._publish(running)
            base_sha = self._candidates.snapshot_base(path)  # S11 D2：会话之前，复用也不串任务
            bot = self._bots.get(task.bot_id)
            if bot is None:
                raise self._fail(INTERNAL, MSG_BOT_NOT_FOUND)
            # S17 D1/D4：实时装配上下文（不落盘）；冲突在工作区已分配后、会话创建前
            # 终态化 failed + CONTEXT_CONFLICT——任务已经建行，拒绝应答是撒谎（D15）。
            plan = context_inject.build_plan(path, bot.repo_id, bot.name)
            if plan.conflict:
                raise self._fail(CONTEXT_CONFLICT, MSG_CONTEXT_CONFLICT)
            prompt = plan.prompt_text + task.prompt
            session = self._factory(self._run_spec(task, bot, path, prompt))
            with self._sessions_lock:
                self._sessions[task.task_id] = session
                requested = task.task_id in self._cancel_requested
                self._cancel_requested.discard(task.task_id)
            if requested:  # cancel 在会话建好前到达（D10 的窗口收口）
                session.cancel()
            outcome = session.prompt()
            if outcome.stop_reason == run_spec.END_TURN:
                final = self._succeed_with_candidate(task, repo_id, path, base_sha)
            elif outcome.stop_reason == run_spec.CANCELLED:
                final = self._finish(task.task_id, "cancelled", None)
            else:  # run_spec.ERROR（RunOutcome 的构造器拒绝其它值）
                final = self._finish(
                    task.task_id, "failed", outcome.error_code or INTERNAL, MSG_UNEXPECTED
                )
        except frames.FrameError as exc:  # acquire 的稳定码原样透传（REPO_NOT_BOUND 等）
            final = self._finish(task.task_id, "failed", exc.code)
        except run_spec.RunStartError as exc:  # 组合根预检失败：码是 07 §1.3 的既有码
            final = self._finish(task.task_id, "failed", exc.code, exc.message)
        except Exception as exc:  # 未预期：任务必须终态化，绝不能悬着（D15）
            # C03 D4：任务行是**用户看不见**的证据（除非他正好盯着这条任务），内核日志才是
            # 报障时会被要的那份。只打异常类型与位置：异常文案可能带用户路径（05 §4.2）。
            logger.warning(
                "任务 %s 在 worker 里失败（%s）", task.task_id, type(exc).__name__, exc_info=True
            )
            final = self._finish(task.task_id, "failed", INTERNAL, MSG_UNEXPECTED)
        finally:
            if session is not None:
                session.close()  # D8：每条路径都回收
            self._leases.release(task.task_id)
            with self._sessions_lock:
                self._sessions.pop(task.task_id, None)
                self._cancel_requested.discard(task.task_id)
                self._workers.discard(threading.current_thread())
        self._publish(final)

    def _insert_lease(self, task: Task, path: str) -> None:
        """登记本任务的租约；撞活跃索引翻成 `BUSY` 而不是裸 `IntegrityError`（C03 D2）。

        `leases_active_per_bot` 说"这个 Bot 还有另一条活跃租约"。启动期回收（D1）之后这种情形
        只可能来自两类原因：另一个进程正占着工作区（单实例锁本该拦住它），或者一个没有回收
        资格的进程内编排器共用了这份库。两种都不该表现为"任务永远 queued"——`BUSY` 是 07 §1.3
        已登记的码，页面有现成文案，用户知道该等而不是该重装。
        """
        try:
            self._leases.insert(
                WorktreeLease(
                    lease_id=ulid(),
                    bot_id=task.bot_id,
                    task_id=task.task_id,
                    path=path,
                    created_at=time.time(),
                    released_at=None,
                )
            )
        except sqlite3.IntegrityError:
            raise self._fail(BUSY, MSG_BUSY) from None

    def _run_spec(self, task: Task, bot: Bot, path: str, prompt: str) -> run_spec.RunSpec:
        """The task + Bot's v10 row → the native runtime's request data (A01 D4).

        The M3 `Bot` entity carries the permission; the v10 `BotIdentity` carries the **stored**
        provider/model and the approval mode. A pre-v10 row without an approval mode resolves to
        `ask` (the DDL default), never to a silent `auto`.
        """
        identity = self._bots.get_global(bot.bot_id)
        ladder = str(bot.permission)
        workspace = path
        permission = ladder
        memory_path = ""
        worktree_id: str | None = None
        if self._workspaces is not None:
            # V09 (§2 D2): the dispatch already acquired and **moved** the pointer (D8's composition
            # of `worktree.create` + `workspace.use`), so this read returns that checkout — and the
            # effective level `min(ladder, grant)` is what the run is built with.
            selection = self._workspaces(bot.bot_id, ladder)
            if selection is not None:
                workspace = selection.path
                permission = selection.level
                memory_path = selection.memory_path
                worktree_id = selection.worktree_id
        return run_spec.RunSpec(
            run_id=task.task_id,
            thread_id=bot.bot_id,
            bot_id=bot.bot_id,
            workspace=workspace,
            prompt=prompt,
            stored_provider=identity.provider if identity is not None else None,
            stored_model=identity.model if identity is not None else None,
            permission=permission,
            approval_mode=identity.approval_mode if identity is not None else "ask",
            memory_path=memory_path,
            workspace_worktree_id=worktree_id,
        )

    # -- 内部 ----------------------------------------------------------------
    def _is_terminal(self, task_id: str) -> bool:
        current = self._tasks.get(task_id)
        return current is None or current.state not in TASK_ACTIVE

    def _succeed_with_candidate(self, task: Task, repo_id: str, path: str, base_sha: str) -> Task:
        """`end_turn` 之后看磁盘（S11）：有改动才建候选，否则照旧 `succeeded`。

        候选行先插、任务迁移后做（D6）：`transition` 的 `candidate_id` 与终态在同一条
        UPDATE 里；输掉 cancel 竞态就只删本 worker 刚插入的那一行，绝不覆盖别人的终态。
        `candidate.proposed` 在迁移**之后**发布——订阅者收到事件时 `task.status` 一定能看到它。
        """
        candidate = self._candidates.emerge(
            task=task, repo_id=repo_id, worktree_path=path, base_sha=base_sha
        )
        if candidate is None:
            return self._finish(task.task_id, "succeeded", None)
        updated = self._tasks.transition(
            task.task_id, "succeeded", candidate_id=candidate.candidate_id
        )
        if updated is None:
            self._candidates.discard(candidate.candidate_id)
            current = self._tasks.get(task.task_id)
            assert current is not None  # 行刚被本线程读过，删行不在任何路径上
            return current
        self._hub.publish(
            "candidate.proposed",
            {"candidateId": candidate.candidate_id, "taskId": task.task_id},
        )
        return updated

    def _finish(
        self, task_id: str, state: str, error_code: str | None, detail: str | None = None
    ) -> Task:
        """终态迁移（竞态输家如实回读——绝不覆盖别人的终态）。"""
        updated = self._tasks.transition(task_id, state, error_code=error_code)
        if updated is None:
            current = self._tasks.get(task_id)
            assert current is not None  # 行刚被本线程读过，删行不在任何路径上
            return current
        if detail is not None and error_code is not None:
            logger.info("任务 %s 以 %s 结束：%s", task_id, error_code, detail)
        return updated

    def _publish(self, task: Task) -> None:
        """`task.updated`（D12 的载荷：恰好 taskId/state/errorCode?）。"""
        data: dict[str, object] = {"taskId": task.task_id, "state": task.state}
        if task.error_code is not None:
            data["errorCode"] = task.error_code
        self._hub.publish("task.updated", data)

    def _payload(self, task: Task) -> dict[str, object]:
        """Task → 帧载荷（camelCase 只在边界发生）。"""
        data: dict[str, object] = {
            "taskId": task.task_id,
            "botId": task.bot_id,
            "state": task.state,
            "prompt": task.prompt,
            "baseRef": task.base_ref,
            "createdAt": task.created_at,
        }
        if task.started_at is not None:
            data["startedAt"] = task.started_at
        if task.ended_at is not None:
            data["endedAt"] = task.ended_at
        if task.error_code is not None:
            data["errorCode"] = task.error_code
        if task.candidate_id is not None:
            data["candidateId"] = task.candidate_id
        return data

    def _require_bot(self, params: dict[str, object]) -> Bot:
        """botId 形状 + 存在性（S6/S7 同一条先例：归属由复合键本身保证）。"""
        value = params.get("botId")
        if not isinstance(value, str) or not value:
            raise self._fail(INVALID_PARAMS, MSG_BOT_ID_INVALID)
        bot = self._bots.get(value)
        if bot is None:
            raise self._fail(INVALID_PARAMS, MSG_BOT_NOT_FOUND)
        return bot

    def _require_task(self, params: dict[str, object]) -> Task:
        """taskId 形状 + 存在性。"""
        value = params.get("taskId")
        if not isinstance(value, str) or not value:
            raise self._fail(INVALID_PARAMS, MSG_TASK_ID_INVALID)
        task = self._tasks.get(value)
        if task is None:
            raise self._fail(INVALID_PARAMS, MSG_TASK_NOT_FOUND)
        return task

    @staticmethod
    def _fail(code: str, message: str) -> frames.FrameError:
        return frames.FrameError(code, message)
