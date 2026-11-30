"""S10 的验收：派活 → 状态变绿 → 磁盘上真有改动。

分层与 `test_worktree.py` 相同：store/service 用**真** `state.db`（`state_home` 指到 tmp），
runtime 会话用**假工厂**替换（单测不碰子进程、不联网）。A01 起这条接缝是
`run_spec.SessionFactory`：工厂拿到 `RunSpec`（工作区/提示词/权限/审批模式），
返回一个 `AgentSession`。真实 runtime 的端到端证据在 `tests/test_runner.py`（FakeProvider），
真实模型的验收由 A02 重写到 fake provider 上。
"""

from __future__ import annotations

import asyncio
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Final

import pytest

from postel_studio import run_spec
from postel_studio.api import frames
from postel_studio.api.bots import BotService
from postel_studio.api.repository import RepositoryService
from postel_studio.domain.models import Candidate, Task
from postel_studio.orchestrator import EventHub, Orchestrator
from postel_studio.storage.db import BotStore, LeaseStore, RepoStore, TaskStore

PRESET: Final = "builder"
TERMINAL_WAIT_S: Final = 30.0  # 假会话立即返回；给调度与库操作留足余量


def _init_repo(path: Path) -> Path:
    """真 git 仓库 + 一个空提交（工作区要能从它检出）。与 test_worktree 的同款。"""
    path.mkdir(parents=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "user.name=test",
            "init",
            "-q",
            "--initial-branch=main",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "user.name=test",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "init",
        ],
        check=True,
        capture_output=True,
    )
    return path


# ---------------------------------------------------------------------------
# 假会话与假工作区：orchestrator 的两个接缝（S10 D13 的注入面）
# ---------------------------------------------------------------------------


class NoCandidateMaker:
    """S10 的既有测试不关心候选：假接缝始终回 None（S11 的测试才注入真服务）。"""

    def snapshot_base(self, worktree_path: str) -> str:
        return "0" * 40

    def emerge(
        self, *, task: Task, repo_id: str, worktree_path: str, base_sha: str
    ) -> Candidate | None:
        return None

    def discard(self, candidate_id: str) -> None:
        return None


class FakeSession:
    """替身会话：prompt 行为可编排（阻塞 / 抛错 / 取消），记录它拿到的 `RunSpec`。"""

    def __init__(
        self,
        spec: run_spec.RunSpec,
        *,
        stop_reason: str = run_spec.END_TURN,
        error: Exception | None = None,
        gate: threading.Event | None = None,
        created: threading.Event | None = None,
    ) -> None:
        self.spec = spec
        self.cwd = spec.workspace
        self.stop_reason = stop_reason
        self.error = error
        self.gate = gate
        self.created = created
        self.cancelled = False
        self.closed = False
        if self.created is not None:
            self.created.set()

    def prompt(self) -> run_spec.RunOutcome:
        if self.gate is not None:
            assert self.gate.wait(timeout=30), "gate 30 秒没人放行（测试卡死了）"
        if self.cancelled:
            # 取消后会话以 cancelled 收场（原生 runtime 的 run.cancelled → cancelled）。
            return run_spec.RunOutcome(stop_reason=run_spec.CANCELLED)
        if self.error is not None:
            raise self.error
        return run_spec.RunOutcome(stop_reason=self.stop_reason)

    def cancel(self) -> None:
        self.cancelled = True

    def close(self) -> None:
        self.closed = True


def make_factory(
    sessions: list[FakeSession],
    *,
    stop_reason: str = run_spec.END_TURN,
    error: Exception | None = None,
    gate: threading.Event | None = None,
    created: threading.Event | None = None,
) -> Callable[[run_spec.RunSpec], FakeSession]:
    """造一个会记录每次构建参数的假工厂。"""

    def factory(spec: run_spec.RunSpec) -> FakeSession:
        session = FakeSession(
            spec, stop_reason=stop_reason, error=error, gate=gate, created=created
        )
        sessions.append(session)
        return session

    return factory


class FakeAcquirer:
    """替身工作区：返回真实存在的目录。`calls` 记录 `{params, path}`（产出，不是入参）。"""

    def __init__(self, root: Path, gate: threading.Event | None = None) -> None:
        self.root = root
        self.gate = gate
        self.calls: list[dict[str, object]] = []
        self.entered = threading.Event()  # C04：worker 已进到这一步（gate 之外的可观测点）

    def acquire(self, params: dict[str, object]) -> dict[str, object]:
        self.entered.set()
        if self.gate is not None:
            assert self.gate.wait(timeout=30), "gate 30 秒没人放行（测试卡死了）"
        path = self.root / f"wt-{len(self.calls)}"
        path.mkdir(parents=True, exist_ok=True)
        self.calls.append({"params": params, "path": str(path)})
        return {"path": str(path), "reused": False}


class GatedCandidateMaker(NoCandidateMaker):
    """C04：在「已认领」与「建会话」之间加一道闸门。

    `_run` 的顺序是 `queued→running` → `snapshot_base` → 建会话，所以这个回调正是
    「worker 已经认领、但还没跑」的那一格（不需要给生产代码加任何测试专用钩子）。
    """

    def __init__(self) -> None:
        self.claimed = threading.Event()  # worker 完成 queued→running 之后置位
        self.resume = threading.Event()  # 测试放行（不用 sleep 猜时序）
        self.snapshot_calls = 0

    def snapshot_base(self, worktree_path: str) -> str:
        self.snapshot_calls += 1
        self.claimed.set()
        assert self.resume.wait(timeout=30), "闸门 30 秒没人放行（测试卡死了）"
        return super().snapshot_base(worktree_path)


class ClaimRacingTaskStore(TaskStore):
    """C04：把 `cancel` 的「读行」与「迁移」撕开，让 worker 在中间认领。

    这正是线上那一格的形状：`cancel` 读到 `queued` → worker `queued→running` →
    `cancel` 的 `transition(cancelled)` 落在 `running` 行上。`TaskStore` 是状态机的唯一写
    入口，测试里换成它的子类就是**测试侧**的接缝，生产代码不需要第二个入口。

    C04b：`entered_transition` 是**无条件**的——只要 cancel 真的走到迁移就置位，不看行是什么
    状态，所以它不会被「worker 抢先认领」这条竞态饿死（线上的 flake 正是老代码里那个条件
    分支 `current.state == "queued"` 没命中，见 docs/design/issues/C04b-barrier-order.md §2）。
    取消到底看见了什么，记进 `states_seen` 供用例**断言**，而不是靠一个可能根本不触发的
    副作用事件去猜。
    """

    def __init__(self) -> None:
        super().__init__()
        self.entered_transition = threading.Event()  # cancel 已进入迁移（无条件下置位）
        self.claim_done: threading.Event | None = None  # 由用例指向 GatedCandidateMaker.claimed
        self.states_seen: list[str | None] = []  # cancel 每次读到的行状态（按顺序）

    @property
    def _cancel_in_progress(self) -> bool:
        return threading.current_thread().name == "cancel-c04"

    def transition(
        self,
        task_id: str,
        to_state: str,
        *,
        error_code: str | None = None,
        candidate_id: str | None = None,
    ) -> Task | None:
        if to_state == "cancelled" and self._cancel_in_progress:
            current = self.get(task_id)
            # 先记账、后置事件：用例被唤醒时 `states_seen` 已经是完整的（C04b：见证不能比事实晚）
            self.states_seen.append(None if current is None else current.state)
            self.entered_transition.set()
            if current is not None and current.state == "queued":
                # 只有 cancel 的**首次**读看到 queued，才需要把 worker 放进来认领
                assert self.claim_done is not None, "用例没把 claim_done 接上"
                assert self.claim_done.wait(timeout=30), "worker 30 秒内没认领"
        return super().transition(
            task_id, to_state, error_code=error_code, candidate_id=candidate_id
        )


# ---------------------------------------------------------------------------
# 夹具：真 store + 真工作区服务 + 可替换会话工厂的编排器
# ---------------------------------------------------------------------------


@pytest.fixture
def stores(state_home: Path) -> Iterator[tuple[RepoStore, BotStore, TaskStore, LeaseStore]]:
    with RepoStore() as repos, BotStore() as bots, TaskStore() as tasks, LeaseStore() as leases:
        yield repos, bots, tasks, leases


@pytest.fixture
def bind(
    stores: tuple[RepoStore, BotStore, TaskStore, LeaseStore],
    tmp_path: Path,
) -> Callable[..., tuple[str, str]]:
    """`bind(permission="L1") -> (repo_id, bot_id)`：真仓库 + 真 Bot（权限可选）。"""
    repos, bots, _tasks, _leases = stores

    def bind_repo(*, permission: str = "L1", name: str = PRESET) -> tuple[str, str]:
        repo = _init_repo(tmp_path / f"proj-{name}")
        payload = RepositoryService(repos).bind({"path": str(repo)})
        repo_id = payload["repoId"]
        assert isinstance(repo_id, str)
        BotService(bots, repos).create({"repoId": repo_id, "name": name})
        bots.set_permission(f"{repo_id}/{name}", permission)
        return repo_id, f"{repo_id}/{name}"

    return bind_repo


@pytest.fixture
def orchestrator(
    stores: tuple[RepoStore, BotStore, TaskStore, LeaseStore], tmp_path: Path
) -> Iterator[Callable[..., Orchestrator]]:
    """`make(factory=None, acquirer=None) -> Orchestrator`：默认给一次性假工厂。"""
    _repos, bots, tasks, leases = stores
    created: list[Orchestrator] = []

    def make(
        factory: Callable[[run_spec.RunSpec], object] | None = None,
        acquirer: FakeAcquirer | None = None,
        candidates: object | None = None,
    ) -> Orchestrator:
        if acquirer is None:
            acquirer = FakeAcquirer(tmp_path / "worktrees")
        if factory is None:
            factory = make_factory([])
        orch = Orchestrator(
            bots,
            tasks,
            leases,
            acquirer,
            NoCandidateMaker() if candidates is None else candidates,  # type: ignore[arg-type]
            EventHub(),
            session_factory=factory,  # type: ignore[arg-type]
        )
        created.append(orch)
        return orch

    yield make

    # worker 在终态迁移之后还要做 finally 里的 DB 操作（释放租约）。
    # teardown 必须先等 worker 退尽，否则它们撞上已关闭的库（T44 的镜像教训：
    # 「测试绿了」不等于「线程收场了」——用 wait_idle 观测线程，别猜时序）。
    for orch in created:
        assert orch.wait_idle(timeout=10), "有 worker 在 10 秒内没退出"


def _wait_terminal(tasks: TaskStore, task_id: str, timeout: float = 30.0) -> Task:
    """轮询到任务终态（worker 在别的线程里跑；单测没有别的方式观测它）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = tasks.get(task_id)
        if task is not None and task.state not in ("queued", "running"):
            return task
        time.sleep(0.01)
    raise AssertionError(f"任务 {task_id} 在 {timeout}s 内没有到达终态")


# ---------------------------------------------------------------------------
# 验收 4 的前置（D4）：权限判定在执行前
# ---------------------------------------------------------------------------


def test_l0_bot_refused_before_any_execution(
    orchestrator: Callable[..., Orchestrator],
    bind: Callable[..., tuple[str, str]],
    tmp_path: Path,
) -> None:
    """L0 Bot 派活 → `PERMISSION_DENIED`，且**没有**任何执行副作用（05 §2.1）。"""
    _repo_id, bot_id = bind(permission="L0")
    acquirer = FakeAcquirer(tmp_path / "never")
    orch = orchestrator(acquirer=acquirer)
    with pytest.raises(frames.FrameError) as excinfo:
        orch.dispatch({"botId": bot_id, "prompt": "创建一个 hello.txt"})
    assert _error(excinfo.value).code == "PERMISSION_DENIED"
    assert acquirer.calls == [], "被拒的任务绝不能开始取工作区（判定先于执行）"


# ---------------------------------------------------------------------------
# 验收 7（D6）：状态机与原子迁移
# ---------------------------------------------------------------------------


def test_illegal_transitions_are_refused(stores, bind: Callable[..., tuple[str, str]]) -> None:
    """`queued → succeeded` 被拒；合法边走通；终态封死（06 §3.1 的两条禁止）。"""
    _repos, _bots, tasks, _leases = stores
    _repo_id, bot_id = bind()
    task = _queued_task(tasks, bot_id)
    # 06 §3.1 明文禁止的两条边，一条都走不通
    assert tasks.transition(task.task_id, "succeeded") is None
    # 合法的边走通，且时间戳在这里落
    running = tasks.transition(task.task_id, "running")
    assert running is not None and running.state == "running"
    assert running.started_at is not None
    # 终态封死：succeeded 之后连"再迁移一次"都不行
    done = tasks.transition(task.task_id, "succeeded")
    assert done is not None and done.ended_at is not None
    for target in ("running", "failed", "cancelled", "interrupted"):
        assert tasks.transition(task.task_id, target) is None, f"{target} 必须被拒"


def test_taskstore_transition_loses_race_returns_none(
    stores, bind: Callable[..., tuple[str, str]]
) -> None:
    """cancel 与 worker 同时从 running 迁移：先到的赢，后到的拿 `None`（D6 的原子性）。"""
    _repos, _bots, tasks, _leases = stores
    _repo_id, bot_id = bind()
    task = _queued_task(tasks, bot_id)
    assert tasks.transition(task.task_id, "running") is not None
    won = tasks.transition(task.task_id, "cancelled")
    lost = tasks.transition(task.task_id, "succeeded")
    assert won is not None and won.state == "cancelled"
    assert lost is None, "竞态输家必须拿到 None，绝不覆盖赢家的终态"


def test_restart_marks_running_and_queued_interrupted(
    stores, bind: Callable[..., tuple[str, str]], orchestrator: Callable[..., Orchestrator]
) -> None:
    """D7：内核重启 → `running` 与 `queued` 都标 `interrupted`（queued 没人接手，同罪）。

    两条行必须挂在**不同** Bot 上——"每 Bot 至多一条活跃任务"的部分唯一索引（D5 的后备锁）
    会拒绝同一个 Bot 的第二条 queued 行，那正是它该做的事。
    """
    _repos, _bots, tasks, _leases = stores
    _repo_id, bot_a = bind()
    _repo_id2, bot_b = bind(name="worker")
    queued = _queued_task(tasks, bot_a)
    running = _queued_task(tasks, bot_b)
    assert tasks.transition(running.task_id, "running") is not None
    orchestrator()  # 新编排器构造 = 一次"重启"
    after_q = tasks.get(queued.task_id)
    after_r = tasks.get(running.task_id)
    assert after_q is not None and after_q.state == "interrupted"
    assert after_r is not None and after_r.state == "interrupted"
    assert after_r.ended_at is not None


def _queued_task(tasks: TaskStore, bot_id: str) -> Task:
    """直接插一条 queued 行（绕过 dispatch：这里测的是 store 与状态机本身）。"""
    from postel_studio.domain.models import ulid

    task = Task(
        task_id=ulid(),
        bot_id=bot_id,
        trigger="manual",
        trigger_key=None,
        prompt="测试",
        base_ref=None,
        state="queued",
        candidate_id=None,
        error_code=None,
        created_at=time.time(),
        started_at=None,
        ended_at=None,
    )
    tasks.insert(task)
    return task


# ---------------------------------------------------------------------------
# 验收 5（D5）：并发派第二个 → BUSY
# ---------------------------------------------------------------------------


def test_second_dispatch_while_active_is_busy(
    orchestrator: Callable[..., Orchestrator],
    bind: Callable[..., tuple[str, str]],
    stores,
) -> None:
    """第一个任务跑到一半（gate 卡住）再派 → `BUSY`；放行后第二个可以派。"""
    _repo_id, bot_id = bind()
    _repos, _bots, tasks, _leases = stores
    gate = threading.Event()
    sessions: list[FakeSession] = []
    orch = orchestrator(factory=make_factory(sessions, gate=gate))
    first = _dispatch_ok(orch, bot_id)
    task_id = first["taskId"]
    assert isinstance(task_id, str)
    _wait_state(tasks, task_id, "running")
    with pytest.raises(frames.FrameError) as excinfo:
        orch.dispatch({"botId": bot_id, "prompt": "再来一刀"})
    assert _error(excinfo.value).code == "BUSY"
    gate.set()
    final = _wait_terminal(tasks, task_id)
    assert final.state == "succeeded"
    # 任务结束之后 BUSY 解除（数据级后备锁也随终态消失）
    second = _dispatch_ok(orch, bot_id)
    gate.set()
    final2 = _wait_terminal(tasks, str(second["taskId"]))
    assert final2.state == "succeeded"


def _wait_state(tasks: TaskStore, task_id: str, state: str, timeout: float = 30.0) -> None:
    """轮询到某个非终态（queued → running 的窗口观测）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = tasks.get(task_id)
        if task is not None and task.state == state:
            return
        time.sleep(0.005)
    raise AssertionError(f"任务 {task_id} 在 {timeout}s 内没有进入 {state}")


def _error(exc: BaseException) -> frames.FrameError:
    assert isinstance(exc, frames.FrameError), f"要的是帧层错误，拿到 {type(exc).__name__}"
    return exc


def _dispatch_ok(
    orch: Orchestrator, bot_id: str, prompt: str = "创建一个 hello.txt"
) -> dict[str, object]:
    data = orch.dispatch({"botId": bot_id, "prompt": prompt})
    assert data["state"] == "queued"
    return data


# ---------------------------------------------------------------------------
# 验收 4（D9/D15）：失败必须带稳定码
# ---------------------------------------------------------------------------


def test_agent_death_marks_failed_with_stable_code(
    orchestrator: Callable[..., Orchestrator],
    bind: Callable[..., tuple[str, str]],
    stores,
) -> None:
    """会话中途死掉（起不来）→ `failed` + `ADAPTER_UNAVAILABLE`，绝不静默。"""
    _repo_id, bot_id = bind()
    _repos, _bots, tasks, _leases = stores
    orch = orchestrator(
        factory=make_factory([], error=run_spec.RunStartError("ADAPTER_UNAVAILABLE", "no runtime"))
    )
    data = _dispatch_ok(orch, bot_id)
    final = _wait_terminal(tasks, str(data["taskId"]))
    assert final.state == "failed"
    assert final.error_code == "ADAPTER_UNAVAILABLE"


class _BogusSession:
    """返回一个不是 `RunOutcome` 的对象：编排器必须 fail-closed，而不是当成成功。"""

    def prompt(self) -> object:
        return object()

    def cancel(self) -> None:
        return None

    def close(self) -> None:
        return None


def test_unknown_session_outcome_fails_closed(
    orchestrator: Callable[..., Orchestrator],
    bind: Callable[..., tuple[str, str]],
    stores,
) -> None:
    """接缝返回表外对象（旧 ACP 的 `refusal` 那类）→ `failed` + `INTERNAL`，不庆祝不猜。"""
    _repo_id, bot_id = bind()
    _repos, _bots, tasks, _leases = stores
    orch = orchestrator(factory=lambda spec: _BogusSession())
    data = _dispatch_ok(orch, bot_id)
    final = _wait_terminal(tasks, str(data["taskId"]))
    assert final.state == "failed"
    assert final.error_code == "INTERNAL"


def test_run_outcome_rejects_an_unknown_stop_reason() -> None:
    """`RunOutcome` 的闭集把「表外 stopReason」变成不可构造（比运行时兜底更强）。"""
    with pytest.raises(ValueError):
        run_spec.RunOutcome(stop_reason="refusal")
    with pytest.raises(ValueError):
        run_spec.RunOutcome(stop_reason=run_spec.ERROR, error_code=None)


# ---------------------------------------------------------------------------
# 验收 2（D8/D13）：cwd 是被分配的那个工作区
# ---------------------------------------------------------------------------


def test_session_cwd_is_the_acquired_worktree(
    orchestrator: Callable[..., Orchestrator],
    bind: Callable[..., tuple[str, str]],
    stores,
    tmp_path: Path,
) -> None:
    """假会话记录 cwd：必须等于 acquirer 回的那个路径（验收 2 的单测形态）。"""
    _repo_id, bot_id = bind()
    _repos, _bots, tasks, _leases = stores
    sessions: list[FakeSession] = []
    acquirer = FakeAcquirer(tmp_path / "worktrees")
    orch = orchestrator(factory=make_factory(sessions), acquirer=acquirer)
    data = _dispatch_ok(orch, bot_id)
    final = _wait_terminal(tasks, str(data["taskId"]))
    assert final.state == "succeeded"
    assert len(sessions) == 1
    spec = sessions[0].spec
    assert spec.workspace == acquirer.calls[0]["path"], "工作区必须是被分配的那个路径"
    assert spec.run_id == str(data["taskId"]), "run_id 就是任务 id（事件流可按任务定位）"
    assert spec.bot_id == bot_id
    assert "创建一个 hello.txt" in spec.prompt, "提示词来自 dispatch 参数（含 S17 上下文前缀）"
    assert spec.permission == "L1"
    assert spec.approval_mode == "ask", "v10 行没有显式审批模式时取 DDL 默认 ask（A01 D4）"
    assert spec.stored_provider is None and spec.stored_model is None, "新 Bot 两列都是 NULL"
    assert sessions[0].closed, "会话在任务结束后必须被回收（D8）"


# ---------------------------------------------------------------------------
# D10：取消
# ---------------------------------------------------------------------------


def test_cancel_queued_aborts_without_side_effects(
    orchestrator: Callable[..., Orchestrator],
    bind: Callable[..., tuple[str, str]],
    stores,
    tmp_path: Path,
) -> None:
    """queued 直接取消：迁移成功、worker 没建会话、没有候选、没有活跃租约（D10）。

    C04：这条用例原来靠「dispatch 之后立刻 cancel」的时序，worker 一旦在两步之间认领了行
    就会红（`/tmp/v05-check-all.log` 里唯一一次失败）。现在用 `FakeAcquirer.gate` 把 worker
    **按住在取工作区这一步**，时序由闸门决定，不由机器快慢决定。
    """
    _repo_id, bot_id = bind()
    _repos, _bots, tasks, leases = stores
    gate = threading.Event()
    acquirer = FakeAcquirer(tmp_path / "worktrees", gate=gate)
    candidates = GatedCandidateMaker()
    sessions: list[FakeSession] = []
    orch = orchestrator(factory=make_factory(sessions), acquirer=acquirer, candidates=candidates)

    data = _dispatch_ok(orch, bot_id)
    task_id = str(data["taskId"])
    # 前提：worker 已经在 acquire 里停住（不睡也不猜——闸门就是"它到这一步了"的证据）
    assert acquirer.entered.wait(timeout=30), "worker 没进到取工作区"
    payload = orch.cancel({"taskId": task_id})
    assert payload["state"] == "cancelled", payload

    gate.set()  # 放行 worker：它醒来时行已是终态，必须原样退出
    assert orch.wait_idle(timeout=30), "worker 必须退出"
    final = tasks.get(task_id)
    assert final is not None and final.state == "cancelled"
    assert final.started_at is None, "queued→cancelled 不该写 started_at"
    assert candidates.snapshot_calls == 0, "被取消的 worker 不许走到建会话"
    assert sessions == [], "取消赢了的路径不许建会话（D10：零副作用）"
    assert leases.active_for_task(task_id) is None, "租约必须已经被 worker 的 finally 释放"


def test_cancel_after_a_claim_takes_the_running_path(
    orchestrator: Callable[..., Orchestrator],
    bind: Callable[..., tuple[str, str]],
    stores,
) -> None:
    """C04 窗口 A：worker 已认领、会话还没建好时取消 → 应答 `running`，任务仍然到 `cancelled`。

    线上那次 flake 就是这一格：`cancel` 读到 `running`（D10 的 running 分支），如实回
    `running`；取消经 `_cancel_requested` 送达，worker 建好会话后先 `cancel()` 再 `prompt()`。
    """
    _repo_id, bot_id = bind()
    _repos, _bots, tasks, leases = stores
    candidates = GatedCandidateMaker()
    sessions: list[FakeSession] = []
    orch = orchestrator(factory=make_factory(sessions), candidates=candidates)

    data = _dispatch_ok(orch, bot_id)
    task_id = str(data["taskId"])
    assert candidates.claimed.wait(timeout=30), "worker 没认领到行"
    task_row = tasks.get(task_id)
    assert task_row is not None and task_row.state == "running"

    payload = orch.cancel({"taskId": task_id})
    assert payload["state"] == "running", "D10：running 路径的应答就是行本身（取消是异步的）"

    candidates.resume.set()
    assert orch.wait_idle(timeout=30), "worker 必须退出"
    final = tasks.get(task_id)
    assert final is not None and final.state == "cancelled"
    assert sessions and sessions[0].cancelled, "会话取消必须真的送到（D10 的窗口收口）"
    assert leases.active_for_task(task_id) is None


def test_cancel_losing_the_claim_still_stops_the_worker(
    bind: Callable[..., tuple[str, str]],
    stores,
    tmp_path: Path,
) -> None:
    """C04 窗口 B（D1）：`cancel` 读到 queued、worker 在两步之间认领 → 取消仍必须送达。

    迁移是原子的（`UPDATE … WHERE state=<from>`），但这不代表「调用方读到的那一格」没变。
    worker 抢在 `transition(cancelled)` 之前认领，那条迁移就会走合法边 `running → cancelled`
    成功——于是应答 `cancelled`、行也终态，却**没有任何人告诉 worker 停下**，它会把整个
    prompt 跑完（旧代码实测：取消应答之后工作区里多出文件）。

    修法只看行自己的证据：`started_at` 只在 `queued→running` 写，非空即"迁移前已被认领"。

    **C04b：三条闸门，各管一件事，谁都不靠运气。**
    ①`FakeAcquirer.gate` 把 worker 按在**认领之前**（`entered` 证明它到了那里）——于是
    「cancel 读到 `queued`」是被安排的，不是被赌中的；②`ClaimRacingTaskStore.entered_transition`
    是**无条件**见证（cancel 只要进了迁移就置位，不看行是什么状态），并把它读到的状态记进
    `states_seen` 供断言；③`GatedCandidateMaker.claimed` 是**认领之后**的见证（`snapshot_base`
    在 `queued→running` 之后），证明这一格真的发生了。
    老写法只等了 `armed`——那个事件是「竞态恰好倒向我这边」才会置位的**条件**副作用，worker 一旦
    抢先认领它就永远不会亮：线上 1/6 次失败就是这么来的（C04b §2）。
    """
    _repo_id, bot_id = bind()
    _repos, bots, _tasks, leases = stores
    racing = ClaimRacingTaskStore()
    candidates = GatedCandidateMaker()
    racing.claim_done = candidates.claimed
    worker_gate = threading.Event()
    acquirer = FakeAcquirer(tmp_path / "worktrees", gate=worker_gate)
    sessions: list[FakeSession] = []
    orch = Orchestrator(
        bots,
        racing,
        leases,
        acquirer,
        candidates,
        EventHub(),
        session_factory=make_factory(sessions),  # type: ignore[arg-type]
    )
    try:
        data = _dispatch_ok(orch, bot_id)
        task_id = str(data["taskId"])
        assert acquirer.entered.wait(timeout=30), "worker 没进到取工作区"
        payload: dict[str, object] = {}

        def do_cancel() -> None:
            payload.update(orch.cancel({"taskId": task_id}))

        cancel_thread = threading.Thread(target=do_cancel, name="cancel-c04")
        cancel_thread.start()
        # ① 无条件见证：cancel 一定进得了迁移（worker 被闸门按在认领之前，抢不走 queued）
        assert racing.entered_transition.wait(timeout=30), "cancel 没走到迁移（前提没成立）"
        assert racing.states_seen == ["queued"], (
            f"cancel 必须读到 queued（读到 {racing.states_seen} 说明 worker 抢先认领了，"
            "那是 test_cancel_after_a_claim_takes_the_running_path 那一格）"
        )
        # ② 让 worker 认领并停在建会话之前：这一步之后行是 running，而 cancel 还卡在迁移里
        worker_gate.set()
        assert candidates.claimed.wait(timeout=30), "worker 没认领"
        # ③ 让 cancel 一路跑完（迁移 → 投递）再放行 worker：这样「会话还没建好」是**确定**的，
        # 取消只能经 `_cancel_requested` 这一格送达。若先放行 worker，它会先抢 `_sessions_lock`
        # 注册会话，cancel 于是改走 session.cancel()——那是另一条投递路径，反向注入 C04 #2
        # 就抓不住它了（CI 实测：先放行时注入 #2 仍是绿的）。
        cancel_thread.join(timeout=30)
        assert not cancel_thread.is_alive(), "cancel 没有返回"
        candidates.resume.set()

        assert payload["state"] == "cancelled", payload
        assert orch.wait_idle(timeout=30), "worker 必须退出"
        final = racing.get(task_id)
        assert final is not None and final.state == "cancelled"
        assert final.started_at is not None, "前提：worker 确实认领过（否则测的是另一格）"
        assert sessions and sessions[0].cancelled, "认领之后取消必须送到会话（D1）"
        assert candidates.snapshot_calls == 1, "worker 是在认领之后被停下的（不是靠没认领逃过去）"
        assert leases.active_for_task(task_id) is None, "终态之后租约必须释放"
    finally:
        worker_gate.set()
        candidates.resume.set()
        racing.close()


def test_cancel_running_sends_session_cancel(
    orchestrator: Callable[..., Orchestrator],
    bind: Callable[..., tuple[str, str]],
    stores,
) -> None:
    """running 取消：`session/cancel` 被发出；prompt 以 `cancelled` 结束 → 终态 `cancelled`。"""
    _repo_id, bot_id = bind()
    _repos, _bots, tasks, _leases = stores
    gate = threading.Event()
    created = threading.Event()
    sessions: list[FakeSession] = []
    orch = orchestrator(factory=make_factory(sessions, gate=gate, created=created))
    data = _dispatch_ok(orch, bot_id)
    task_id = str(data["taskId"])
    _wait_state(tasks, task_id, "running")
    assert created.wait(timeout=30), "假会话没被构建"
    payload = orch.cancel({"taskId": task_id})
    assert payload["state"] == "running", "cancel 应答时 worker 还没跑完（D10：迁移交给 worker）"
    gate.set()
    final = _wait_terminal(tasks, task_id)
    assert sessions[0].cancelled, "session/cancel 必须真的发出去"
    assert final.state == "cancelled"
    with pytest.raises(frames.FrameError) as excinfo:
        orch.cancel({"taskId": task_id})
    assert _error(excinfo.value).code == "INVALID_PARAMS", "终态再取消是调用方 bug（D10）"


# ---------------------------------------------------------------------------
# 验收 8（D11）：evt 到订阅者、不到未订阅者
# ---------------------------------------------------------------------------


def test_evt_reaches_subscriber_only() -> None:
    """hub 的 pub/sub：订阅了才收到；`replace` 整体替换；未订阅的队列保持空。"""
    loop = asyncio.new_event_loop()
    try:
        got: asyncio.Queue[tuple[str, dict[str, object]]] = asyncio.Queue()
        empty: asyncio.Queue[tuple[str, dict[str, object]]] = asyncio.Queue()
        hub = EventHub()
        handle = hub.subscribe(frozenset({"task.updated"}), got, loop)
        hub.publish("task.updated", {"taskId": "t1", "state": "running"})
        topic, data = loop.run_until_complete(asyncio.wait_for(got.get(), timeout=5))
        assert topic == "task.updated" and data == {"taskId": "t1", "state": "running"}
        assert empty.empty(), "未订阅的连接绝不能收到事件"
        # replace 整体换掉（D11）：换成一个不存在的 topic 后，原 topic 不再投递
        assert hub.replace(handle, frozenset({"candidate.proposed"})) is True
        hub.publish("task.updated", {"taskId": "t1", "state": "succeeded"})
        with pytest.raises(asyncio.TimeoutError):
            loop.run_until_complete(asyncio.wait_for(got.get(), timeout=0.2))
        hub.unsubscribe(handle)
        assert hub.replace(handle, frozenset({"task.updated"})) is False
    finally:
        loop.close()


def test_subscribe_replaces_and_validates_topics() -> None:
    """网关侧的入参校验：白名单外 / 空数组 / 非数组 → 不合法（`None`）。"""
    from postel_studio.api import gateway

    assert gateway._topics_of({"topics": ["task.updated"]}) == frozenset({"task.updated"})
    assert gateway._topics_of({"topics": ["task.updated", "task.updated"]}) == frozenset(
        {"task.updated"}
    )
    assert gateway._topics_of({"topics": ["not.a.topic"]}) is None
    assert gateway._topics_of({"topics": []}) is None
    assert gateway._topics_of({"topics": "task.updated"}) is None
    assert gateway._topics_of({}) is None


# ---------------------------------------------------------------------------
# C03：worker 在 `queued→running` 之前失败时，任务必须留痕（不许永远 queued）
# ---------------------------------------------------------------------------


class _RefusingAcquirer:
    """取工作区就被拒（真实现里是 `WORKTREE_CONFLICT`：目录被占 / 有未提交改动）。"""

    def __init__(self, code: str = "WORKTREE_CONFLICT") -> None:
        self.code = code
        self.calls: list[dict[str, object]] = []

    def acquire(self, params: dict[str, object]) -> dict[str, object]:
        self.calls.append(dict(params))
        raise frames.FrameError(self.code, "工作区目录被占用，或里面有未提交的改动")


def test_worktree_failure_before_the_worker_starts_is_visible(
    orchestrator: Callable[..., Orchestrator],
    bind: Callable[..., tuple[str, str]],
    stores,
) -> None:
    """C03 验收 5（D2）：取工作区失败 → `failed` + `WORKTREE_CONFLICT`，不是永远 `queued`。

    红-before 的形态：`queued → failed` 不在迁移表里，`_finish` 回读未变的 `queued` 行并把它
    当成"结束"，页面于是永远显示"排队中"，而且这个 Bot 此后每次派活都是 `BUSY`。
    """
    _repo_id, bot_id = bind()
    _repos, _bots, tasks, _leases = stores
    acquirer = _RefusingAcquirer()
    orch = orchestrator(acquirer=acquirer)

    data = _dispatch_ok(orch, bot_id)
    assert orch.wait_idle(timeout=30), "worker 必须退出（不是卡在别的路径上）"
    final = tasks.get(str(data["taskId"]))
    assert final is not None

    assert acquirer.calls, "前置：工作区确实被尝试过（失败发生在取工作区的窗口里）"
    assert final.state == "failed", f"任务必须如实终结，实际 {final.state}"
    assert final.error_code == "WORKTREE_CONFLICT", final.error_code
    assert final.ended_at is not None
    # 关键的一半：这个 Bot 重新可派活（不是被一条永远活跃的 queued 行锁死）
    assert tasks.active_for_bot(bot_id) is None


def test_lease_conflict_is_visible_and_does_not_wedge_the_bot(
    orchestrator: Callable[..., Orchestrator],
    bind: Callable[..., tuple[str, str]],
    stores,
) -> None:
    """C03 验收 6：租约插入撞活跃索引 → `failed` + `BUSY`，而不是静默 queued。

    构造方式就是事故现场本身：库里已经有一条**别人的**活跃租约（另一任内核没回收的那条），
    而这次的编排器没有回收资格（进程内直连、没抢到锁）。
    """
    from postel_studio.domain.models import WorktreeLease, ulid

    _repo_id, bot_id = bind()
    _repos, _bots, tasks, leases = stores
    stale = Task(
        task_id=ulid(),
        bot_id=bot_id,
        trigger="manual",
        trigger_key=None,
        prompt="上一任内核留下的",
        base_ref=None,
        state="interrupted",
        candidate_id=None,
        error_code=None,
        created_at=time.time() - 60,
        started_at=None,
        ended_at=None,
    )
    tasks.insert(stale)
    leases.insert(
        WorktreeLease(
            lease_id=ulid(),
            bot_id=bot_id,
            task_id=stale.task_id,
            path="/tmp/postel-wt-stale",
            created_at=time.time() - 60,
            released_at=None,
        )
    )

    orch = orchestrator()
    data = _dispatch_ok(orch, bot_id)
    assert orch.wait_idle(timeout=30), "worker 必须退出（不是卡在别的路径上）"
    final = tasks.get(str(data["taskId"]))
    assert final is not None

    assert final.state == "failed" and final.error_code == "BUSY", (
        final.state,
        final.error_code,
    )
    assert tasks.active_for_bot(bot_id) is None, "不许留下一条永远活跃的 queued 行"
