"""C03 · 启动期回收陈旧工作区租约（SIGKILL 之后 dispatch 不许永远卡住）。

这一刀修的是**两半**同一个事故（spec 见 `docs/design/issues/C03-lease-reclaim.md`）：

1. 内核被 SIGKILL 时 `_run` 的 `finally` 没跑，`worktree_leases` 留下一条 `released_at IS NULL`
   的行；启动时没人回收它，下一次派活就在 worker 线程里撞 `leases_active_per_bot`。
2. 而且那次撞车**记不下来**：`queued → failed` 不在 `TASK_TRANSITIONS` 里，`_finish` 只好回读
   未变的 `queued` 行，任务永远悬着、页面永远显示"排队中"。

判断"这条租约是孤儿"的**唯一**判据是内核锁（spec D1）：`worktree_leases` 没有 pid 列且 v10 已
冻结；而 `kill(pid, 0)` 在 SIGKILL 之后会被 pid 复用骗过，锁不会——抢到锁才等于"上一任进程
已经不在了"。所以"活着的租约不被回收"是**结构**保证（没有锁就不许回收），不是靠时序凑出来的。

真内核那条用例（`test_real_kernel_sigkill_then_redispatch_succeeds`）是 §1 的复现本身：真
`serve()`、真 git 仓库、真 SIGKILL、第二任内核、同一个 Bot 再派活。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from postel_studio.domain.models import Bot, Permission, Repo, Task, WorktreeLease, ulid
from postel_studio.orchestrator import EventHub, Orchestrator
from postel_studio.storage import db as state_db
from postel_studio.storage.db import BotStore, LeaseStore, RepoStore, TaskStore
from postel_studio.storage.paths import acquire_lock, ensure_state_root, lock_file, release_lock

REPO_ROOT = Path(__file__).resolve().parents[1]
# 验收脚手架在 `scripts/` 下（A02）：真内核从这里起，和 `tests/test_accept_native.py` 同一条路。
# `accept_common` **不**剥 `PYTHONPATH`（A02 D1），所以反向注入能把改坏的 src 副本喂进内核子进程
# ——这正是本文件验收 4 能被注入打红的前提（06-pitfalls T30 的反面）。
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import accept_common as common  # noqa: E402

REPO_ID = "0123456789ab"


# ---------------------------------------------------------------------------
# 夹具：真库（临时状态根）+ 两个 Bot + 可选的"本进程拥有内核锁"
# ---------------------------------------------------------------------------


@pytest.fixture
def stores(state_home: Path) -> Iterator[tuple[RepoStore, BotStore, TaskStore, LeaseStore]]:
    """真 store，状态根是 `state_home`（每个用例一份，绝不碰真实 `~/.postel`）。"""
    ensure_state_root()
    with RepoStore() as repos, BotStore() as bots, TaskStore() as tasks, LeaseStore() as leases:
        repo = Repo(
            repo_id=REPO_ID,
            path=str(state_home / "repo"),
            origin_url=None,
            default_branch="main",
            added_at=time.time(),
            origin_hash=None,
        )
        (state_home / "repo").mkdir()
        repos.upsert(repo)
        for name in ("a", "b"):
            bots.insert(
                Bot(
                    bot_id=f"{REPO_ID}/{name}",
                    repo_id=REPO_ID,
                    name=name,
                    permission=Permission.L1,
                    agent_kind=None,
                    created_at=time.time(),
                )
            )
        yield repos, bots, tasks, leases


@pytest.fixture
def own_lock() -> Iterator[Path]:
    """让本进程**真的**持有内核锁：`owns_state_root()` 因此为真（= 一次真实启动）。

    `acquire_lock` 写的是 `os.getpid()`，所以这就是 `serve()` 抢锁之后的那个状态，只是没有真
    起 HTTP 服务。收场必须 `release_lock`，否则下一个用例会看到一把"活着"的锁。
    """
    path = lock_file()
    acquire_lock(path)
    yield path
    release_lock(path)


@pytest.fixture
def foreign_lock() -> Iterator[Path]:
    """锁是**别人**的（一个肯定活着的 pid：init）。本进程不是这个状态根的内核。"""
    path = lock_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": 1, "version": "0.2.0"}) + "\n", encoding="utf-8")
    yield path
    path.unlink(missing_ok=True)


def _task(bot_id: str, state: str, *, task_id: str | None = None) -> Task:
    return Task(
        task_id=task_id or ulid(),
        bot_id=bot_id,
        trigger="manual",
        trigger_key=None,
        prompt="改个 README",
        base_ref=None,
        state=state,
        candidate_id=None,
        error_code=None,
        created_at=time.time(),
        started_at=None,
        ended_at=None,
    )


def _lease(task: Task, *, path: str = "/tmp/postel-wt") -> WorktreeLease:
    return WorktreeLease(
        lease_id=ulid(),
        bot_id=task.bot_id,
        task_id=task.task_id,
        path=path,
        created_at=time.time(),
        released_at=None,
    )


class _NoWorktrees:
    """构造编排器时用不到它（只测启动期记账）；真派活会在这里炸，说明用例跑偏了。"""

    def acquire(self, params: dict[str, object]) -> dict[str, object]:
        raise AssertionError(f"本用例不该取工作区：{params}")


class _NoCandidates:
    def snapshot_base(self, worktree_path: str) -> str:  # pragma: no cover - 用不到
        return "0" * 40

    def emerge(self, **kwargs: object) -> None:  # pragma: no cover - 用不到
        return None

    def discard(self, candidate_id: str) -> None:  # pragma: no cover - 用不到
        return None


def _boot(bots: BotStore, tasks: TaskStore, leases: LeaseStore) -> Orchestrator:
    """构造一个编排器 = 一次内核启动（回收 + `mark_interrupted` 都在 `__init__` 里）。"""
    return Orchestrator(bots, tasks, leases, _NoWorktrees(), _NoCandidates(), EventHub())


def _lease_rows(db_path: Path) -> list[tuple[str, str, float | None]]:
    with sqlite3.connect(db_path) as conn:
        return [
            (str(lease_id), str(task_id), released_at)
            for lease_id, task_id, released_at in conn.execute(
                "SELECT lease_id, task_id, released_at FROM worktree_leases"
                " ORDER BY created_at, lease_id"
            )
        ]


def _reclaim_rows(db_path: Path) -> list[tuple[str, dict[str, object]]]:
    # 动作名从产品或 store 读，**不**在本文件里抄一个字面量：反向注入时用旧源码跑这些用例，
    # 模块必须仍能 import（否则红的是 ImportError，而不是那个行为）。
    action = getattr(state_db, "LEASE_RECLAIMED_ACTION", "lease.reclaimed")
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT subject, payload_json FROM audit_log WHERE action = ? ORDER BY subject",
            (action,),
        ).fetchall()
    return [(str(subject), json.loads(payload)) for subject, payload in rows]


# ---------------------------------------------------------------------------
# 验收 1：拥有状态根的启动会回收上一任留下的租约，并把任务如实终结
# ---------------------------------------------------------------------------


def test_boot_reclaims_the_lease_a_killed_kernel_left_behind(stores, own_lock: Path) -> None:
    """验收 1（spec §4-1）：锁在手 → 活跃租约被释放、任务 `interrupted`、审计有账。"""
    _repos, bots, tasks, leases = stores
    task = _task(f"{REPO_ID}/a", "running")
    tasks.insert(task)
    leases.insert(_lease(task))
    assert leases.active_for_task(task.task_id) is not None, "前置：租约确实活跃（SIGKILL 的落点）"

    orch = _boot(bots, tasks, leases)

    # 先断言**行为**（租约真的被释放了），再断言可观测面：反过来时，红-before 会红在
    # `AttributeError: no attribute 'reclaimed_leases'` 上——那证明的是"没有这个属性"，
    # 不是"陈旧的租约把下一次派活卡死"。
    assert leases.active_for_task(task.task_id) is None, "活跃租约必须被释放"
    assert [lease.task_id for lease in orch.reclaimed_leases] == [task.task_id]
    after = tasks.get(task.task_id)
    assert after is not None and after.state == "interrupted"
    # D1b：只写 released_at——行还在（06 §2.5 的审计轨迹），路径没被动过
    assert [row[1] for row in _lease_rows(state_db.state_db_path())] == [task.task_id]
    assert _lease_rows(state_db.state_db_path())[0][2] is not None
    # D1c：一条审计，载荷说的是**什么**被回收，不是一句"发生了错误"
    rows = _reclaim_rows(state_db.state_db_path())
    assert len(rows) == 1, rows
    subject, payload = rows[0]
    assert subject == orch.reclaimed_leases[0].lease_id
    assert payload["taskId"] == task.task_id
    assert payload["botId"] == task.bot_id
    assert payload["path"] == "/tmp/postel-wt"
    assert payload["reason"] == getattr(
        state_db, "LEASE_RECLAIMED_REASON", "kernel restart: the worker that held the lease is gone"
    )


def test_reclaim_leaves_the_worktree_and_its_files_alone(
    stores, own_lock: Path, tmp_path: Path
) -> None:
    """D10：回收不是清理。目录在、文件在、脏改动一点没被 reset。"""
    _repos, bots, tasks, leases = stores
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / "README.md").write_text("用户的半截改动\n", encoding="utf-8")
    task = _task(f"{REPO_ID}/a", "running")
    tasks.insert(task)
    leases.insert(_lease(task, path=str(worktree)))

    _boot(bots, tasks, leases)

    assert (worktree / "README.md").read_text(encoding="utf-8") == "用户的半截改动\n"
    assert leases.active_for_task(task.task_id) is None


# ---------------------------------------------------------------------------
# 验收 2：没有锁就没有资格回收（活着的租约必须原样留着）
# ---------------------------------------------------------------------------


def test_a_live_lease_is_not_reclaimed_by_a_process_that_does_not_own_the_root(
    stores, foreign_lock: Path
) -> None:
    """验收 2（spec §4-2，反向注入目标）：锁是别人的 → 一条租约都不许回收。

    这正是"活着的租约不被回收"的结构保证：另一个内核可能正拿着这条租约在跑一个任务，
    我们唯一能证明的是**自己没抢到锁**，于是什么都不做。
    """
    _repos, bots, tasks, leases = stores
    task = _task(f"{REPO_ID}/a", "running")
    tasks.insert(task)
    leases.insert(_lease(task))

    orch = _boot(bots, tasks, leases)

    assert orch.reclaimed_leases == []
    assert leases.active_for_task(task.task_id) is not None, "别人的活跃租约绝不能被回收"
    assert _lease_rows(state_db.state_db_path())[0][2] is None
    assert _reclaim_rows(state_db.state_db_path()) == []


def test_no_lock_file_at_all_means_no_reclaim(stores) -> None:
    """没有锁（进程内直连 `create_app()` 的常见形态）同样不回收——不是"抢不到就算我的"。"""
    _repos, bots, tasks, leases = stores
    task = _task(f"{REPO_ID}/a", "running")
    tasks.insert(task)
    leases.insert(_lease(task))

    orch = _boot(bots, tasks, leases)

    assert orch.reclaimed_leases == []
    assert leases.active_for_task(task.task_id) is not None


# ---------------------------------------------------------------------------
# 验收 3：启动两次只回收一次（幂等）
# ---------------------------------------------------------------------------


def test_booting_twice_reclaims_once(stores, own_lock: Path) -> None:
    """验收 3（spec §4-3）：第二任内核找不到活跃租约 → 零行、零审计、时间戳不变。"""
    _repos, bots, tasks, leases = stores
    tasks.insert(first := _task(f"{REPO_ID}/a", "running"))
    tasks.insert(second := _task(f"{REPO_ID}/b", "running"))
    leases.insert(_lease(first))
    leases.insert(_lease(second))

    first_boot = _boot(bots, tasks, leases)
    assert len(first_boot.reclaimed_leases) == 2
    released_at = [row[2] for row in _lease_rows(state_db.state_db_path())]
    assert len(_reclaim_rows(state_db.state_db_path())) == 2

    second_boot = _boot(bots, tasks, leases)

    assert second_boot.reclaimed_leases == []
    assert [row[2] for row in _lease_rows(state_db.state_db_path())] == released_at, (
        "第二次启动不许改写已释放的时间戳"
    )
    assert len(_reclaim_rows(state_db.state_db_path())) == 2, "审计行也不许翻倍"


# ---------------------------------------------------------------------------
# 验收 4：真内核 SIGKILL → 回收 → 同一个 Bot 再派活能走到终态（§1 的复现）
# ---------------------------------------------------------------------------


def test_real_kernel_sigkill_then_redispatch_succeeds(tmp_path: Path) -> None:
    """验收 4（spec §4-4）：真 `serve()`、真 git、真 SIGKILL，第二任内核上再派活必须结束。

    红-before 的形态是 §1 抓到的：`task.dispatch` 回 `queued`，然后**永远**是 `queued`
    （worker 死在 `leases_active_per_bot` 上，任务记不下来、页面看不出所以然）。
    """

    work = tmp_path
    home = work / "home"
    home.mkdir()
    repo = work / "repo"
    repo.mkdir()
    common.git("init", "-q", "--initial-branch=main", cwd=repo)
    (repo / "README.md").write_text("c03\n", encoding="utf-8")
    common.git("add", "-A", cwd=repo)
    common.git("commit", "-q", "-m", "init", cwd=repo)

    plan = common.write_plan(
        work / "plan.json",
        [
            {"contains": "@@hold@@", "turns": ["hold"]},
            {"contains": "再派一次", "turns": ["text"]},
        ],
        ["text"],
    )
    trace_first, trace_second = work / "first.jsonl", work / "second.jsonl"

    first, base = common.start_kernel(home, work / "k1.log", plan=plan, trace=trace_first)

    async def dispatch_hold() -> tuple[str, str, str]:
        _page, ticket, ws_path = common.fetch_page(base)
        async with common.frames(base, ws_path, ticket) as client:
            repo_id = str((await client.call("repo.bind", {"path": str(repo)}))["repoId"])
            bot = await client.call("bot.create", {"repoId": repo_id, "name": "builder"})
            bot_id = str(bot["botId"])
            common.seed_approval_mode(home, bot_id)
            data = await client.call(
                "task.dispatch", {"botId": bot_id, "prompt": "@@hold@@ 一直等下去"}
            )
            task_id = str(data["taskId"])
            await common.wait_state(client, task_id, ("running",))
            return repo_id, bot_id, task_id

    repo_id, bot_id, old_task = asyncio.run(dispatch_hold())
    # 「任务已经 running」不等于「运行真的进了 provider」（A02 D8b）：等假 provider 被问到，
    # 才证明第一任内核确实在执行、租约确实被持有。
    asyncio.run(common.wait_provider_turn(trace_first, "@@hold@@"))
    db_path = home / "state.db"
    held = _lease_rows(db_path)
    assert [row[1] for row in held] == [old_task] and held[0][2] is None, held

    common.kill_kernel(first)  # SIGKILL：worker/租约都没有收场机会（这就是事故现场）

    assert _lease_rows(db_path)[0][2] is None, "前置：SIGKILL 之后租约仍是活跃的"

    worktree = home / "worktrees" / repo_id / "builder"
    assert (worktree / "README.md").is_file(), "第一任内核建的工作区应该还在盘上"

    second, base2 = common.start_kernel(home, work / "k2.log", plan=plan, trace=trace_second)
    try:

        async def redispatch() -> tuple[str, str, dict[str, object]]:
            _page, ticket, ws_path = common.fetch_page(base2)
            async with common.frames(base2, ws_path, ticket) as client:
                old = await client.call("task.status", {"taskId": old_task})
                assert old["state"] == "interrupted", old
                data = await client.call("task.dispatch", {"botId": bot_id, "prompt": "再派一次"})
                new_task = str(data["taskId"])
                payload = await common.wait_terminal(client, new_task, timeout=60.0)
                return new_task, repo_id, payload

        new_task, _repo_id, payload = asyncio.run(redispatch())
        assert payload["state"] == "succeeded", payload
        # 回收之后这条任务拿到了**自己的**租约并正常释放（不是"绕过去"）
        rows = {row[1]: row[2] for row in _lease_rows(db_path)}
        assert rows[old_task] is not None, "上一任内核的租约必须被释放"
        assert rows[new_task] is not None, "新任务的租约必须被释放"
        # 审计能答"那次回收回收了什么"
        reclaims = _reclaim_rows(db_path)
        assert [payload_json["taskId"] for _subject, payload_json in reclaims] == [old_task]
        # D10：回收不动用户的东西
        assert (worktree / "README.md").read_text(encoding="utf-8") == "c03\n"
        assert common.surviving_servers(home) == [second.pid]
    finally:
        common.stop_kernel(second)
    assert common.surviving_servers(home) == []


# ---------------------------------------------------------------------------
# 与状态机的一致性：新边 `queued → failed` 只补这一条，别的仍然禁止
# ---------------------------------------------------------------------------


def test_queued_can_now_fail_but_still_cannot_succeed() -> None:
    """D2：`queued → failed` 是补上的那条边；`queued → succeeded` 依旧结构上不可能。"""
    from postel_studio.domain.models import task_transition_ok

    assert task_transition_ok("queued", "failed") is True
    assert task_transition_ok("queued", "succeeded") is False
    assert task_transition_ok("failed", "succeeded") is False


def test_reclaim_is_lock_gated_by_the_real_lock_payload(own_lock: Path) -> None:
    """`owns_state_root()` 读的是锁里的 pid：本进程 → True；换成别人的 → False。"""
    from postel_studio.storage.paths import owns_state_root

    assert owns_state_root() is True
    own_lock.write_text(json.dumps({"pid": 1}), encoding="utf-8")
    assert owns_state_root() is False
    own_lock.write_text("不是 JSON", encoding="utf-8")
    assert owns_state_root() is False, "坏锁必须按「不是我的」处理，绝不当成自己"
