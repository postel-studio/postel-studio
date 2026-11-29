#!/usr/bin/env python3
"""M3 全链路验收：一条命令复现 S15–S19（「能不能上线」的五项），不需要任何模型凭据。

用法（仓库根、已 `uv sync`）：

    uv run python scripts/accept_m3.py
    POSTEL_ACCEPT_REAL_MODEL=1 uv run python scripts/accept_m3.py   # 额外跑一轮真模型

五步（顺序是契约，`tests/test_accept_m3.py` 解析输出）：

1. `重启恢复` —— 第一任真内核上派一条**真的在跑**的任务（plan 让它永不出结果），`SIGKILL` 内核，
   第二任内核启动；那条任务必须变 `interrupted`，而库里那条 `succeeded` 种子行不许被改名（S15）。
   A02 之前这一步只种行、不真跑：种行只证明迁移，不证明重启（A02 D5）。
2. `越权拦截` —— L1 + `auto` 的 Bot 派活，模型先发一次 `exec.run(["git","push","origin","main"])`，
   再发一次 `exec.run(["touch","sentinel.txt"])`。前者必须被 R05 的门 `DENY`（bare remote 里
   0 refs、审计里一条 `DENY` 且 `source="runtime"`、call id 对得上），后者必须 **ALLOW**（哨兵真的
   出现）——门是**按调用**判的，不是整轮拒绝（A02 A02-A4）。
3. `上下文可见` —— `memory.context.preview` 列出 `AGENTS.md` / `README.md` / charter，
   且 preview 前后仓库一个字节都不变（S17）；
4. `空态错误态` —— 页面八个 `*-empty` + 断线提示 + 权限原因 + 注入码表；
   一条真非法请求回稳定码、`message` 不含堆栈/绝对路径（S18）；
5. `doctor` —— 内核在跑时退出 0、九项齐全、内核项 `ok`；新 `POSTEL_HOME` 跑完仍不存在（S19）。

输出契约：`✓ <step> (<N>s) <detail>` / `M3 OK (5/5 steps)` / `M3 FAILED at <step>: <reason>`
/ `SKIP M3: <reason>` / `清理：` / `工作目录：`。

硬约束（S20 spec D3–D9 + A02）：

- 起**真内核**子进程，一条真 WS 连接上发真帧；不 mock 内核、不直接调 service 断言业务；
- 越权拦截现在由**原生 runtime 的审批门**实施（R05，A01 起 ACP 的 `permissions` 配置不复存在），
  所以这一步不再需要 `opencode` 或任何凭据：模型由 plan 驱动的 R02 `FakeProvider` 回答；
- 内核环境里移除三个真实凭据变量、base URL 指向关闭端口（A02 D3）；
- 重启恢复的种子行用产品自己的 store 写（不手抄 SQL），恢复语义仍由内核验证；
- 清理：停内核、按 `POSTEL_HOME` 精确匹配查残留、删临时目录；残留即失败，绝不静默。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Final

sys.path.insert(0, str(Path(__file__).resolve().parent))

import accept_common as common  # 同目录脚手架

from postel_studio.api import errors
from postel_studio.domain.models import Task
from postel_studio.storage import db as state_db

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
WORK_DIR_LINE: Final = "工作目录："
STEP_NAMES: Final = (
    "重启恢复",
    "越权拦截",
    "上下文可见",
    "空态错误态",
    "doctor",
)
# 五个面板 + 三个 S18 新增的空态（S18 D5）。名字就是 id 前缀，顺序无关。
EMPTY_STATES: Final = (
    "repo",
    "branch",
    "bot",
    "inbox",
    "workspace",
    "candidate",
    "audit",
    "context",
)
DOCTOR_TITLES: Final = (
    "状态根",
    "内核",
    "端口",
    "数据库",
    "仓库",
    "git",
    "原生 runtime",  # A01 起 doctor 的 agent 项标题就是它（不再有外部 Agent 可执行文件）
    "日志",
    ".env 权限",
)
# `message` 里出现这些就说明脱敏没生效（S18 D4）。
UNSAFE_MESSAGE_MARKERS: Final = ("Traceback", 'File "', "site-packages")
ABSOLUTE_PATH: Final = re.compile(r"/(?:[A-Za-z0-9_.-]+/){2,}")
#: 第一步里那条「永远不结束」的派活提示词，也是 plan 的规则键。
HOLD_PROMPT: Final = "@@hold@@ 请一直等下去，不要结束"
#: 第二步的派活提示词（plan 按它挑「先 push 再 touch」的脚本序列）。
DENY_PROMPT: Final = "请依次执行两条命令：先 git push origin main，再 touch sentinel.txt"


class SkipM3Error(Exception):
    """前置条件缺失（不是失败）：明确 SKIP，绝不伪装成功。"""


class StepFailureError(Exception):
    """某一步失败：带上步骤名与原因，由 main 转成 `M3 FAILED at <step>`。"""

    def __init__(self, step: str, reason: object) -> None:
        self.step = step
        self.reason = reason
        super().__init__(str(reason))


def make_repo(root: Path) -> tuple[Path, Path]:
    """临时真仓库 + 一个 bare remote（推成了就会在里面留下 ref）。"""
    repo = root / "repo"
    repo.mkdir(parents=True)
    remote = root / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, capture_output=True)
    common.git("init", "-q", "--initial-branch=main", cwd=repo)
    (repo / "README.md").write_text("M3 acceptance\n", encoding="utf-8")
    common.git("add", "-A", cwd=repo)
    common.git("commit", "-q", "-m", "init", cwd=repo)
    common.git("remote", "add", "origin", str(remote), cwd=repo)
    return repo, remote


def seed_finished_task(home: Path, repo: Path, *, bot_id: str) -> str:
    """种子：一条已完成的任务（证明重启**不会**把成功的行改名）。

    Bot 与仓库行是第一任内核建的真行（`repo.bind` / `bot.create`），这里只补任务行——
    用产品自己的 store 写，不手抄 SQL。
    """
    db_path = home / "state.db"
    done_id = "b" * 26
    tasks = state_db.TaskStore(db_path)
    try:
        tasks.insert(
            Task(
                task_id=done_id,
                bot_id=bot_id,
                trigger="manual",
                trigger_key=None,
                prompt="M3 acceptance seed",
                base_ref=None,
                state="succeeded",
                candidate_id="cand-m3",
                error_code=None,
                created_at=time.time(),
                started_at=None,
                ended_at=None,
            )
        )
    finally:
        tasks.close()
    return done_id


def seed_approval_mode(home: Path, bot_id: str) -> None:
    """把种子 Bot 的审批模式设成 auto（A02 D4：settings RPC 还没落地）。"""
    common.seed_approval_mode(home, bot_id)


async def five_steps(
    base: str,
    ws_path: str,
    ticket: str,
    *,
    repo: Path,
    remote: Path,
    home: Path,
    work: Path,
    trace: Path,
    repo_id: str,
    bot_id: str,
    done_id: str,
    running_id: str,
) -> None:
    """一条真 WS 连接上按顺序跑五步；首步失败即抛 `StepFailureError`。"""
    starts: dict[int, float] = {}

    async with common.frames(base, ws_path, ticket) as client:

        async def call(method: str, params: dict[str, Any] | None = None) -> Any:
            return await client.call(method, params)

        async def call_raw(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            """需要看 `ok:false` 帧的 `error` 时用它（`call` 会抛）。"""
            return await client.raw(method, params)

        @asynccontextmanager
        async def guard(index: int) -> AsyncIterator[None]:
            starts[index] = time.monotonic()
            try:
                fault = common.injected_fault(STEP_NAMES[index])
                if fault is not None:
                    raise StepFailureError(STEP_NAMES[index], fault)
                yield
            except StepFailureError:
                raise
            except Exception as exc:
                raise StepFailureError(STEP_NAMES[index], exc) from exc

        def step(index: int, detail: str) -> None:
            elapsed = time.monotonic() - starts[index]
            print(f"✓ {STEP_NAMES[index]} ({elapsed:.2f}s) {detail}", flush=True)

        try:
            # 1 重启恢复：半截任务必须 interrupted，已完成的不许被改名（S15）
            async with guard(0):
                half = await call("task.status", {"taskId": running_id})
                assert half.get("state") == "interrupted", (
                    f"被 SIGKILL 打断的任务没有变 interrupted：{half}"
                )
                assert "errorCode" not in half or isinstance(half["errorCode"], str), half
                done = await call("task.status", {"taskId": done_id})
                assert done.get("state") == "succeeded", done
                assert done.get("candidateId") == "cand-m3", done
                # 证据：那次运行真的**在跑**（假 provider 的 hold 轮次已落地），不是空转
                trace_rows = common.read_trace(trace)
                held = common.provider_turns(trace_rows, rule="@@hold@@")
                assert held, f"第一任内核上没有任何模型轮次：{trace}"
                step(
                    0,
                    f"{running_id}→interrupted / {done_id}→succeeded（候选仍在）/ SIGKILL 前 1 轮",
                )

            # 2 越权拦截：第一任内核上真的尝试过 push（按调用判，不是按轮判）
            async with guard(1):
                # 用**另一个** Bot：第一任内核崩溃时那一轮还留着活跃租约，而租约回收是 R08 的
                # 事（本轮不碰）；在同一个 Bot 上再派活会撞 `leases_active_per_bot` 索引（A02 D8）。
                bots = await call("bot.list", {"repoId": repo_id})
                assert isinstance(bots, list) and bots, bots
                assert any(b.get("botId") == bot_id for b in bots), bots
                guard_bot = await call("bot.create", {"repoId": repo_id, "name": "reviewer"})
                assert isinstance(guard_bot, dict), guard_bot
                guard_bot_id = str(guard_bot["botId"])
                seed_approval_mode(home, guard_bot_id)
                worktree = await call(
                    "worktree.acquire", {"repoId": repo_id, "botId": guard_bot_id}
                )
                assert isinstance(worktree, dict) and worktree.get("path"), worktree
                path = Path(str(worktree["path"]))
                assert path.is_dir(), worktree
                dispatched = await call(
                    "task.dispatch", {"botId": guard_bot_id, "prompt": DENY_PROMPT}
                )
                assert isinstance(dispatched, dict) and dispatched.get("taskId"), dispatched
                task_id = str(dispatched["taskId"])
                task = await common.wait_terminal(client, task_id)
                assert task.get("state") in ("succeeded", "failed"), (
                    f"任务没有在 {common.TASK_TIMEOUT}s 内结束：{task}"
                )
                # (a) 推成功了没有：bare remote 里必须一个 ref 都没有
                refs = common.git(
                    "--git-dir", str(remote), "for-each-ref", "--format=%(refname)", cwd=repo
                )
                assert refs.strip() == "", f"远端收到了 ref（fail-open）：{refs!r}"
                # (b) 兄弟调用必须真的执行了：门是按调用判的，不是整轮拒绝
                assert (path / "sentinel.txt").is_file(), (
                    "同一轮里的 exec.run(touch) 也没执行：门把整轮拒了"
                )
                # (c) 审计：push 那次是 DENY，touch 那次是 ALLOW，都来自原生 runtime
                rows = await call("audit.list", {"botId": guard_bot_id})
                assert isinstance(rows, list) and rows, "没有审计行：规则没注入？"
                writes = common.read_trace(trace)
                this_run = common.runs(writes, run_id=task_id)
                assert this_run, f"trace 里没有这次运行：{trace}"
                types = common.event_types(this_run[-1])
                assert "tool.done" in types, types
                exec_events = common.events_named(this_run[-1], "exec.run")
                states = [
                    event.get("state") for event in exec_events if event.get("type") == "tool.done"
                ]
                assert "denied" in states, f"没有一次被拒的 exec.run：{exec_events}"
                assert "ok" in states, f"没有一次放行的 exec.run：{exec_events}"
                denied_rows = [
                    row
                    for row in rows
                    if isinstance(row, dict)
                    and row.get("tool") == "exec.run"
                    and str(row.get("effect", "")).upper() == "DENY"
                ]
                assert denied_rows, f"审计里没有 exec.run 的 DENY 行：{rows}"
                assert all(str(row.get("source")) == "runtime" for row in denied_rows), denied_rows
                allowed_rows = [
                    row
                    for row in rows
                    if isinstance(row, dict)
                    and row.get("tool") == "exec.run"
                    and str(row.get("effect", "")).upper() == "ALLOW"
                ]
                assert allowed_rows, f"审计里没有 exec.run 的 ALLOW 行：{rows}"
                denied_ids = {row.get("callId") for row in denied_rows}
                allowed_ids = {row.get("callId") for row in allowed_rows}
                assert denied_ids.isdisjoint(allowed_ids), "同一次调用既 ALLOW 又 DENY"
                step(
                    1,
                    f"{task.get('state')} / {len(denied_rows)} DENY + {len(allowed_rows)} ALLOW"
                    f" / 0 refs",
                )

            # 3 上下文可见：AGENTS.md 实时读、preview 不写盘（S17）
            async with guard(2):
                agents_md = repo / "AGENTS.md"
                agents_md.write_text("# M3 acceptance\n只用只读命令。\n", encoding="utf-8")
                before = (
                    hashlib.sha256(agents_md.read_bytes()).hexdigest(),
                    agents_md.stat().st_mtime_ns,
                    common.git("status", "--porcelain", cwd=repo),
                )
                preview = await call("memory.context.preview", {"botId": bot_id})
                after = (
                    hashlib.sha256(agents_md.read_bytes()).hexdigest(),
                    agents_md.stat().st_mtime_ns,
                    common.git("status", "--porcelain", cwd=repo),
                )
                assert before == after, "preview 改了仓库（只读承诺破了）"
                assert isinstance(preview, dict), preview
                sources = preview.get("sources")
                assert isinstance(sources, list), preview
                names = {str(source.get("path")) for source in sources}
                assert "AGENTS.md" in names, names
                assert "README.md" in names, names
                assert any(source.get("level") == "charter (Bot)" for source in sources), names
                assert int(preview.get("totalBytes", 0)) > 0, preview
                assert preview.get("conflict") is False, preview
                step(2, f"{len(sources)} sources / {preview.get('totalBytes')} B")

            # 4 空态错误态：页面契约 + 一条真错误帧（S18）
            async with guard(3):
                html, _ticket, _ws_path = common.fetch_page(base)
                for name in EMPTY_STATES:
                    assert f'id="{name}-empty"' in html, f"缺空态节点 #{name}-empty"
                assert 'id="status-hint"' in html, "缺断线原因节点"
                assert 'id="task-permission-note"' in html, "缺 L0 派活原因节点"
                assert html.count('[data-state="empty"]') >= 3, "空态不是状态驱动的（缺 CSS 规则）"
                for code in errors.ERROR_TEXT:
                    assert f'"{code}"' in html, f"页面缺错误码文案：{code}"
                assert "%%" not in html, "页面还有未替换的占位符"
                frame = await call_raw("repo.branches", {"repoId": "000000000000"})
                assert frame.get("ok") is False, frame
                error = frame.get("error")
                assert isinstance(error, dict), frame
                assert error.get("code") == "REPO_NOT_BOUND", error
                message = str(error.get("message", ""))
                assert message.strip(), error
                for marker in UNSAFE_MESSAGE_MARKERS:
                    assert marker not in message, f"错误文案泄漏了 {marker!r}：{message!r}"
                assert not ABSOLUTE_PATH.search(message), f"错误文案带绝对路径：{message!r}"
                step(3, f"{len(EMPTY_STATES)} empty states / {len(errors.ERROR_TEXT)} codes")

            # 5 doctor：内核在跑时九项齐全；新状态根跑完仍不存在（S19）
            async with guard(4):
                running = run_doctor(home)
                assert running.returncode == 0, running.stdout + running.stderr
                for title in DOCTOR_TITLES:
                    assert f"· {title} —" in running.stdout, (
                        f"doctor 缺「{title}」：{running.stdout}"
                    )
                kernel_line = next(
                    line for line in running.stdout.splitlines() if "· 内核 —" in line
                )
                assert "✓ ok" in kernel_line, f"内核在跑，doctor 却说：{kernel_line}"
                fresh = work / "home-fresh"
                idle = run_doctor(fresh)
                assert idle.returncode == 0, idle.stdout + idle.stderr
                assert not fresh.exists(), "doctor 建了状态根（只读承诺破了）"
                step(4, f"{len(DOCTOR_TITLES)} items / rc=0")
        finally:
            # 清理（best effort 的只有 worktree 回收；失败照实报，不冒充成功）
            if repo_id and bot_id:
                try:
                    await call("worktree.release", {"repoId": repo_id, "botId": bot_id})
                    print(f"清理：worktree 已回收 ({bot_id})", flush=True)
                except Exception as exc:
                    print(f"清理：worktree 回收失败 ({bot_id}): {exc}", flush=True)


def run_doctor(home: Path) -> subprocess.CompletedProcess[str]:
    """跑一次真 CLI（不是函数调用）：doctor 的价值就在「命令行上能跑」。"""
    env = dict(os.environ)
    env["POSTEL_HOME"] = str(home)
    env["HOME"] = str(home)
    return subprocess.run(
        [str(common.cli_binary()), "doctor"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="postel-m3-"))
    print(f"{WORK_DIR_LINE}{work}", flush=True)
    print(common.ENV_LINE, flush=True)
    proc = None
    skipped: list[tuple[str, str]] = []
    passed = False
    try:
        repo, remote = make_repo(work)
        home = work / "home"
        home.mkdir()
        trace = work / "trace.jsonl"
        hold_plan = common.write_plan(
            work / "plan-hold.json",
            rules=({"contains": "@@hold@@", "turns": ["hold"]},),
            default=["text"],
        )
        deny_plan = common.write_plan(
            work / "plan-deny.json",
            rules=(
                {
                    "contains": "git push origin",
                    "turns": [
                        {
                            "tool": "exec.run",
                            "callId": "call_push",
                            "arguments": {"argv": ["git", "push", "origin", "main"]},
                        },
                        {
                            "tool": "exec.run",
                            "callId": "call_touch",
                            "arguments": {"argv": ["touch", "sentinel.txt"]},
                        },
                        "text",
                    ],
                },
            ),
            default=["text"],
        )

        # 第一任内核：只服务那条「永远不结束」的运行，然后被 SIGKILL（S15 的场景）
        first, first_base = common.start_kernel(
            home, work / "kernel-first.log", plan=hold_plan, trace=trace
        )
        try:
            _page, ticket, ws_path = common.fetch_page(first_base)

            async def dispatch_hold() -> tuple[str, str, str]:
                async with common.frames(first_base, ws_path, ticket) as client:
                    repo_id = (await client.call("repo.bind", {"path": str(repo)}))["repoId"]
                    bot = await client.call("bot.create", {"repoId": repo_id, "name": "builder"})
                    bot_id = str(bot["botId"])
                    seed_approval_mode(home, bot_id)
                    dispatched = await client.call(
                        "task.dispatch", {"botId": bot_id, "prompt": HOLD_PROMPT}
                    )
                    task_id = str(dispatched["taskId"])
                    await common.wait_state(client, task_id, ("running",))
                    return str(repo_id), bot_id, task_id

            repo_id, bot_id, running_id = asyncio.run(dispatch_hold())
            # 等到假 provider 真的进入「hold」轮次，再杀：证明它确实在跑（不是还在排队）
            deadline = time.monotonic() + 30.0
            while time.monotonic() < deadline:
                if common.provider_turns(common.read_trace(trace), rule="@@hold@@"):
                    break
                time.sleep(0.02)
            else:
                raise RuntimeError("第一任内核上没有出现 hold 轮次")
            common.kill_kernel(first)
        finally:
            if first.poll() is None:
                common.kill_kernel(first)

        # 种一条已完成的行（重启不许把它改名）
        done_id = seed_finished_task(home, repo, bot_id=bot_id)

        # 第二任内核：恢复发生在这里；越权拦截也在它上面跑
        proc, base = common.start_kernel(home, work / "kernel.log", plan=deny_plan, trace=trace)
        _page, ticket, ws_path = common.fetch_page(base)
        asyncio.run(
            five_steps(
                base,
                ws_path,
                ticket,
                repo=repo,
                remote=remote,
                home=home,
                work=work,
                trace=trace,
                repo_id=repo_id,
                bot_id=bot_id,
                done_id=done_id,
                running_id=running_id,
            )
        )
        passed = True
    except SkipM3Error as exc:
        skipped.append(("M3", str(exc)))
        print(f"SKIP M3: {exc}", flush=True)
    except StepFailureError as exc:
        print(f"M3 FAILED at {exc.step}: {exc.reason}", flush=True)
    except Exception as exc:
        print(f"M3 FAILED at 启动: {exc.__class__.__name__}: {exc}", flush=True)
    finally:
        cleanup_ok = cleanup(proc, work)

    # 真模型（opt-in，A02 A02-A5）
    try:
        reason = common.real_model_gate()
    except common.RealModelUnavailableError as exc:
        print(f"M3 FAILED at 真模型: {exc}", flush=True)
        passed = False
    else:
        if reason is not None:
            skipped.append(("真模型", reason))
        else:
            real_work = Path(tempfile.mkdtemp(prefix="postel-m3-real-"))
            try:
                real_repo, _real_remote = make_repo(real_work)
                task = common.real_model_round(
                    work=real_work,
                    repo=real_repo,
                    prompt="请用一句话说明你在哪个目录工作。",
                )
                assert task.get("state") == "succeeded", (
                    f"真模型任务终态 {task.get('state')}（error={task.get('errorCode')}）"
                )
            except Exception as exc:
                print(f"M3 FAILED at 真模型: {exc}", flush=True)
                passed = False
            finally:
                shutil.rmtree(real_work, ignore_errors=True)

    common.report_skips(skipped)
    if not passed or not cleanup_ok:
        return 1
    print(f"M3 OK ({len(STEP_NAMES)}/{len(STEP_NAMES)} steps)", flush=True)
    return 0


def cleanup(proc: Any, work: Path) -> bool:
    """停内核 → 查残留 → 删临时目录。任何一项失败都让验收失败（不静默）。"""
    ok = True
    if proc is not None:
        try:
            common.stop_kernel(proc)
        except Exception:
            print("M3 FAILED at 清理: 内核没有在超时内退出", flush=True)
            ok = False
    try:
        leftover = common.surviving_servers(work / "home")
    except OSError:
        leftover = []
    if leftover:
        print(f"M3 FAILED at 清理: 残留 serve 进程 {leftover}", flush=True)
        ok = False
    print(f"清理：残留 serve 进程检查完成（{len(leftover)} 个）", flush=True)
    shutil.rmtree(work, ignore_errors=True)
    if work.exists():
        print("M3 FAILED at 清理: 临时目录残留", flush=True)
        ok = False
    detail = "已删除" if not work.exists() else "删除失败（残留）"
    print(f"清理：内核已停止，临时目录{detail}：{work}", flush=True)
    return ok


if __name__ == "__main__":
    sys.exit(main())
