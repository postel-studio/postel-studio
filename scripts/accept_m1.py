#!/usr/bin/env python3
"""M1 全链路验收：一条命令复现 S1–S6 + M1 里程碑的原生 runtime 断言（A02）。

用法（仓库根、已 `uv sync`，**不需要任何模型凭据**）：

    uv run python scripts/accept_m1.py
    POSTEL_ACCEPT_REAL_MODEL=1 uv run python scripts/accept_m1.py   # 额外跑一轮真模型

硬约束：

- 全程 `tempfile.mkdtemp()` 造独立工作目录，`POSTEL_HOME` 与 `HOME` 都指过去，**绝不碰真实
  `~/.postel`**；内核子进程环境里移除 `POSTEL_API_KEY` / `DEEPSEEK_API_KEY` / `OPENAI_API_KEY`
  （A02 D3），base URL 指向关闭端口 `http://127.0.0.1:9/v1`；
- 起**真内核**子进程（`scripts/accept_kernel.py` → 产品自己的 `api.server.serve()`），从
  `server.json` 取地址，从 `/` 页面抠 `ticket` / `wsPath`，用真 WebSocket 发帧；
- 建**真 git 仓库**：`main` 一个提交、`feature` 分支改一个文件（供 S5 用）；
- 模型由 plan 驱动的 **R02 `FakeProvider`** 回答（`POSTEL_ACCEPT_PLAN`），每次模型轮次与每次运行
  的类型化事件流都落进 `POSTEL_ACCEPT_TRACE`（A02 D2）——这是 `R1`/`R2` 的证据来源；
- 无论成功失败都收掉内核进程并删临时目录（`try/finally`），不留残留（06-pitfalls T18）；
- 不依赖浏览器、不依赖 puppeteer（DOM 由 `tools/acceptance/*.mjs` 负责，本脚本只验协议 +
  页面静态标记），也不依赖 `opencode`（A02 A02-A6）。

输出格式是契约（`tests/test_accept_m1.py` 会解析）：每步一行 `PASS S<n> <名字>`；失败打印
`FAIL S<n>: <原因>` 并**继续跑完剩余步骤**（一次跑出全部问题），最后一行
`M1 OK（8/8 步 + 家具）`，失败时 `M1 FAILED（<n> 处）`；退出码 0/1。
"""

from __future__ import annotations

import asyncio
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Final

sys.path.insert(0, str(Path(__file__).resolve().parent))

import accept_common as common  # 同目录脚手架（包化会污染 `scripts/` 的导入路径）

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
# D10 的「家具」：六刀各自的容器 id 都在页面里（S1/S3/S4/S5/S6 + 连接状态）。
FURNITURE: Final = (
    'id="bots"',
    'id="repos"',
    'id="branches"',
    'id="diff"',
    'id="charter"',
    'id="status"',
)
STEPS: Final = ("S1", "S2", "S3", "S4", "S5", "S6", "R1", "R2")
STEP_NAMES: Final = {
    "S1": "页面与存活",
    "S2": "连接与帧",
    "S3": "绑仓库",
    "S4": "分支",
    "S5": "diff",
    "S6": "Bot 与 charter",
    "R1": "流式与工具卡",
    "R2": "停止语义",
    "家具": "",
}
#: plan 里的三条规则：写文件、取消（hold）、以及默认的纯文本。规则按用户消息子串匹配。
WRITE_PROMPT: Final = "创建 hello.txt"
CANCEL_PROMPT: Final = "@@hold@@ 请一直等下去"
WRITE_CONTENT: Final = "M1 acceptance\n"


class Runner:
    """打印 `PASS` / `FAIL` 并累计失败数；单步失败**不中断**后续步骤。"""

    def __init__(self) -> None:
        self.failures = 0

    def ok(self, step: str, detail: str = "") -> None:
        suffix = f"（{detail}）" if detail else ""
        label = f"PASS {step} {STEP_NAMES.get(step, step)}".rstrip()
        print(f"{label}{suffix}", flush=True)

    def fail(self, step: str, reason: object) -> None:
        self.failures += 1
        print(f"FAIL {step}: {reason}", flush=True)


def make_repo(root: Path) -> Path:
    """造 D10 要求的真仓库：main 一个提交 + feature 改一个文件（S5 的 diff 有内容可比）。"""
    repo = root / "repo"
    repo.mkdir(parents=True)
    common.git("init", "-q", "--initial-branch=main", cwd=repo)
    common.git("commit", "-q", "--allow-empty", "-m", "init", cwd=repo)
    (repo / "f.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    common.git("add", "-A", cwd=repo)
    common.git("commit", "-q", "-m", "base", cwd=repo)
    common.git("checkout", "-q", "-b", "feature", cwd=repo)
    (repo / "f.txt").write_text("one\nTWO\n", encoding="utf-8")
    common.git("add", "-A", cwd=repo)
    common.git("commit", "-q", "-m", "feature", cwd=repo)
    common.git("checkout", "-q", "main", cwd=repo)
    return repo


def check_s1(runner: Runner, base: str) -> str:
    """**S1**：`GET /` 200 且页面含渲染后的版本号；`/api/health` 的 status/apiVersion 正确。"""
    import httpx

    page, _ticket, _ws_path = common.fetch_page(base)
    health = httpx.get(f"{base}/api/health", timeout=10.0)
    assert health.status_code == 200, f"GET /api/health 回 {health.status_code}"
    payload = health.json()
    assert payload.get("status") == "ok", payload
    assert payload.get("apiVersion") == "1", payload
    version = payload.get("version")
    assert isinstance(version, str) and version, f"health 里的 version 不合法：{version!r}"
    assert version in page, f"页面里没有渲染后的版本号 {version}"
    runner.ok("S1", f"version {version}")
    return page


async def ws_steps(
    runner: Runner, base: str, ws_path: str, ticket: str, repo: Path, work: Path, trace: Path
) -> None:
    """**S2–S6 + R1/R2**：一条真 WS 连接上按顺序发帧。单步失败只记账，后续步骤继续尝试。"""
    async with common.frames(base, ws_path, ticket) as client:
        repo_id: str | None = None

        # S2：连接与帧（真 WS 往返）
        try:
            data = await client.call("system.health")
            assert isinstance(data, dict) and data.get("status") == "ok", data
            runner.ok("S2", "system.health")
        except Exception as exc:
            runner.fail("S2", exc)

        # S3：绑真仓库 + repo.list 能找到它
        try:
            data = await client.call("repo.bind", {"path": str(repo)})
            assert isinstance(data, dict), data
            repo_id = data.get("repoId")
            assert isinstance(repo_id, str) and repo_id, data
            listed = await client.call("repo.list")
            assert isinstance(listed, list) and any(
                isinstance(row, dict) and row.get("repoId") == repo_id for row in listed
            ), listed
            runner.ok("S3", f"repoId {repo_id}")
        except Exception as exc:
            runner.fail("S3", exc)

        # S4：分支（至少 main 且 isCurrent）
        try:
            assert repo_id is not None, "依赖 S3 的 repoId"
            branches = await client.call("repo.branches", {"repoId": repo_id})
            assert isinstance(branches, list), branches
            main = next(
                (row for row in branches if isinstance(row, dict) and row.get("name") == "main"),
                None,
            )
            assert main is not None, branches
            assert main.get("isCurrent") is True, main
            runner.ok("S4", f"{len(branches)} 个分支")
        except Exception as exc:
            runner.fail("S4", exc)

        # S5：三点 diff（stat / patch / truncated）
        try:
            assert repo_id is not None, "依赖 S3 的 repoId"
            data = await client.call(
                "repo.diff", {"repoId": repo_id, "base": "main", "head": "feature"}
            )
            assert isinstance(data, dict), data
            diff_stat = data.get("stat")
            assert isinstance(diff_stat, dict), data
            assert diff_stat.get("filesChanged", 0) >= 1, diff_stat
            patch = data.get("patch")
            assert isinstance(patch, str) and patch, "patch 为空"
            assert data.get("truncated") is False, data
            runner.ok("S5", f"{diff_stat.get('filesChanged')} 个文件 · patch {len(patch)} 字符")
        except Exception as exc:
            runner.fail("S5", exc)

        # S6：Bot 与 charter（S8 起：空仓库列出 []，创建后才有一个 Bot）
        bot_id: str | None = None
        try:
            assert repo_id is not None, "依赖 S3 的 repoId"
            empty = await client.call("bot.list", {"repoId": repo_id})
            assert empty == [], f"S8 起 bot.list 不再播种，空仓库应回 []：{empty!r}"
            created = await client.call("bot.create", {"repoId": repo_id, "name": "builder"})
            assert isinstance(created, dict), created
            assert created.get("name") == "builder", created
            assert created.get("permission") == "L1", created  # 默认级别（05 §2.2）
            assert created.get("charterSummary") == "尚未填写职责", created
            bots = await client.call("bot.list", {"repoId": repo_id})
            assert isinstance(bots, list) and len(bots) == 1, bots
            bot = bots[0]
            assert isinstance(bot, dict), bot
            assert bot.get("botId") == created.get("botId"), bot
            bot_id = str(bot.get("botId"))
            memory = Path(str(bot.get("memoryPath")))
            charter = await client.call("memory.charter.get", {"botId": bot_id})
            assert isinstance(charter, dict), charter
            content = charter.get("content")
            rev = charter.get("rev")
            assert isinstance(content, str) and "# builder" in content, content
            assert isinstance(rev, int) and not isinstance(rev, bool) and rev > 0, rev
            assert memory.is_dir(), f"记忆目录不存在：{memory}"
            for name in ("charter.md", "memory", "sessions"):
                assert (memory / name).exists(), f"记忆目录缺 {name}：{memory}"
            assert not memory.resolve().is_relative_to(repo.resolve()), "记忆目录在仓库内！"
            assert stat.S_IMODE(memory.stat().st_mode) == 0o700, oct(memory.stat().st_mode)
            charter_file = memory / "charter.md"
            assert stat.S_IMODE(charter_file.stat().st_mode) == 0o600, oct(
                charter_file.stat().st_mode
            )
            runner.ok("S6", f"builder / rev {rev} / {memory}")
        except Exception as exc:
            runner.fail("S6", exc)

        # R1：流式 + 工具卡（M1 里程碑的原生断言：事件流 / 工作区 / 审计）
        try:
            fault = common.injected_fault(STEP_NAMES["R1"])
            assert fault is None, fault
            assert repo_id is not None and bot_id is not None, "依赖 S3/S6"
            await r1_streaming_and_tool_card(runner, client, work, trace, repo_id, bot_id)
        except Exception as exc:
            runner.fail("R1", exc)

        # R2：停止语义（活着的运行 → cancelled，且不再有第二个模型轮次）
        try:
            fault = common.injected_fault(STEP_NAMES["R2"])
            assert fault is None, fault
            assert repo_id is not None and bot_id is not None, "依赖 S3/S6"
            await r2_stop(runner, client, trace, bot_id)
        except Exception as exc:
            runner.fail("R2", exc)


async def r1_streaming_and_tool_card(
    runner: Runner,
    client: common.Frames,
    work: Path,
    trace: Path,
    repo_id: str,
    bot_id: str,
) -> None:
    """**R1**：派活 → 事件流有 text.delta / 恰好一个终态 / 一次工具卡 → 文件真在工作区里。"""
    acquired = await client.call("worktree.acquire", {"repoId": repo_id, "botId": bot_id})
    assert isinstance(acquired, dict) and isinstance(acquired.get("path"), str), acquired
    worktree = Path(acquired["path"])
    assert worktree.is_dir(), f"工作区不存在：{worktree}"

    # U 车道的 settings RPC 还没落地：用产品自己的 store 把审批模式设成 auto（A02 D4）。
    common.seed_approval_mode(work / "home", bot_id)

    dispatched = await client.call(
        "task.dispatch", {"botId": bot_id, "prompt": f"请{WRITE_PROMPT}，内容写 {WRITE_CONTENT!r}"}
    )
    assert isinstance(dispatched, dict) and isinstance(dispatched.get("taskId"), str), dispatched
    task_id = str(dispatched["taskId"])
    task = await common.wait_terminal(client, task_id)
    assert task.get("state") == "succeeded", f"任务终态 {task.get('state')}：{task}"

    # 1）真的落盘了，而且落在**内核为这个 Bot 分配的工作区**里（不是仓库、不是临时目录）
    written = worktree / "hello.txt"
    assert written.is_file(), (
        f"工作区里没有 hello.txt：{sorted(entry.name for entry in worktree.iterdir())}"
    )
    assert written.read_text(encoding="utf-8").strip() == WRITE_CONTENT.strip()
    assert not (work / "repo" / "hello.txt").exists(), "文件落进了主仓库：工作区隔离破了"

    # 2）事件流：流式文本 + 恰好一个终态 + 一次工具调用（R03 的类型化事件）
    trace_rows = common.read_trace(trace)
    matches = common.runs(trace_rows, run_id=task_id)
    assert matches, f"trace 里没有这次运行的事件流：{trace}"
    run = matches[-1]
    types = common.event_types(run)
    assert types.count("text.delta") >= 2, f"没有流式文本（text.delta）：{types}"
    terminals = [name for name in types if name in ("run.done", "run.error", "run.cancelled")]
    assert terminals == ["run.done"], f"终态必须恰好一个 run.done：{types}"
    assert run.get("stopReason") == "end_turn", run
    started = common.events_named(run, "fs.write")
    assert [event.get("type") for event in started] == ["tool.started", "tool.done"], started
    assert started[-1].get("state") == "ok", started
    assert run.get("text", "").strip(), "运行没有产出文本"

    # 3）模型轮次全部由假 provider 服务（没有走到网络适配器）
    turns = common.provider_turns(trace_rows, rule=WRITE_PROMPT)
    assert [turn.get("script") for turn in turns][:2] == ["fs.write", "text"], turns

    # 4）审计：真正执行的那次调用有 ALLOW 行，且来源是原生 runtime（不是 ACP）
    rows = await client.call("audit.list", {"botId": bot_id})
    assert isinstance(rows, list) and rows, "没有审计行"
    allowed = [
        row
        for row in rows
        if isinstance(row, dict)
        and row.get("tool") == "fs.write"
        and str(row.get("effect", "")).upper() == "ALLOW"
    ]
    assert allowed, f"审计里没有 fs.write 的 ALLOW 行：{rows}"
    assert all(row.get("source") == "runtime" for row in allowed), allowed
    assert any(row.get("callId") == started[0].get("call_id") for row in allowed), (
        allowed,
        started,
    )
    runner.ok(
        "R1",
        f"{types.count('text.delta')} 个 text.delta / 1 次工具卡 / {worktree.name}/hello.txt",
    )


async def r2_stop(runner: Runner, client: common.Frames, trace: Path, bot_id: str) -> None:
    """**R2**：运行中的任务被 `task.cancel` → `cancelled`；事件流终态是 `run.cancelled`。"""
    dispatched = await client.call("task.dispatch", {"botId": bot_id, "prompt": CANCEL_PROMPT})
    assert isinstance(dispatched, dict) and isinstance(dispatched.get("taskId"), str), dispatched
    task_id = str(dispatched["taskId"])
    running = await common.wait_state(client, task_id, ("running",))
    assert running.get("state") == "running", running
    # 「running」不等于「已经进了 provider」：编排器先迁移状态、再装配上下文、最后才开跑。
    # 在这个窗口里取消会命中 A01 D6 的「prompt 之前取消」分支（任务照样 cancelled，但事件流是
    # 空的），所以先等 hold 轮次落进 trace，取消才真的发生在**流式读取中**（R07 的 abort 路径）。
    await common.wait_provider_turn(trace, "@@hold@@")
    cancelled = await client.call("task.cancel", {"taskId": task_id})
    assert isinstance(cancelled, dict), cancelled
    task = await common.wait_terminal(client, task_id)
    assert task.get("state") == "cancelled", f"取消后终态是 {task.get('state')}：{task}"

    trace_rows = common.read_trace(trace)
    matches = common.runs(trace_rows, run_id=task_id)
    assert matches, f"trace 里没有这次运行：{trace}"
    run = matches[-1]
    types = common.event_types(run)
    assert "run.cancelled" in types, f"事件流里没有 run.cancelled：{types}"
    assert types[-1] == "run.cancelled", f"终态不是最后一条事件：{types}"
    terminals = [name for name in types if name in ("run.done", "run.error", "run.cancelled")]
    assert terminals == ["run.cancelled"], f"终态必须恰好一个：{types}"
    assert run.get("stopReason") == "cancelled", run
    # 没有第二个模型轮次：取消发生在流式读取中，不能再问一次模型（R07）
    assert len(common.provider_turns(trace_rows, rule="@@hold@@")) == 1, (
        "取消之后又跑了一轮模型：",
        common.provider_turns(trace_rows, rule="@@hold@@"),
    )
    runner.ok("R2", f"{task_id} → cancelled / 1 轮后即停")


def check_furniture(runner: Runner, page: str) -> None:
    """**家具**：页面 HTML 含六刀各自的容器 id（D10 的最后一行）。"""
    missing = [marker for marker in FURNITURE if marker not in page]
    if missing:
        runner.fail("家具", f"页面缺容器：{missing}")
        return
    runner.ok("家具", f"{len(FURNITURE)} 个容器")


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="postel-m1-"))
    home = work / "home"
    home.mkdir()
    trace = work / "trace.jsonl"
    plan = common.write_plan(
        work / "plan.json",
        rules=(
            {
                "contains": WRITE_PROMPT,
                "turns": [
                    {
                        "tool": "fs.write",
                        "arguments": {"path": "hello.txt", "content": WRITE_CONTENT},
                    },
                    "text",
                ],
            },
            {"contains": "@@hold@@", "turns": ["hold"]},
        ),
        default=["text"],
    )
    runner = Runner()
    proc = None
    skipped: list[tuple[str, str]] = []
    print(f"工作目录：{work}", flush=True)
    print(common.ENV_LINE, flush=True)
    try:
        repo = make_repo(work)
        proc, base = common.start_kernel(home, work / "kernel.log", plan=plan, trace=trace)
        page = check_s1(runner, base)
        _page, ticket, ws_path = common.fetch_page(base)
        asyncio.run(ws_steps(runner, base, ws_path, ticket, repo, work, trace))
        check_furniture(runner, page)
    except Exception as exc:
        runner.fail("S1", exc)
    finally:
        if proc is not None:
            try:
                common.stop_kernel(proc)
            except Exception as exc:
                runner.fail("清理", f"内核没有在超时内退出：{exc}")
        shutil.rmtree(work, ignore_errors=True)
        state = "已删除" if not work.exists() else "删除失败（残留）"
        print(f"清理：内核已停止，临时目录{state}：{work}", flush=True)

    # 真模型（opt-in，A02 A02-A5）：没开就打印原因并跳过，开了就必须真跑通
    try:
        reason = common.real_model_gate()
    except common.RealModelUnavailableError as exc:
        runner.fail("真模型", exc)
    else:
        if reason is not None:
            skipped.append(("真模型", reason))
        else:
            try:
                repo = make_repo(Path(tempfile.mkdtemp(prefix="postel-m1-real-")))
                task = common.real_model_round(
                    work=repo.parent, repo=repo, prompt="请创建 hello.txt，内容写 M1 real model\n"
                )
                assert task.get("state") == "succeeded", f"真模型任务终态 {task.get('state')}"
                runner.ok("真模型", "真 provider 跑通一轮")
            except Exception as exc:
                runner.fail("真模型", exc)

    common.report_skips(skipped)
    if runner.failures == 0:
        print(f"M1 OK（{len(STEPS)}/{len(STEPS)} 步 + 家具）", flush=True)
        return 0
    print(f"M1 FAILED（{runner.failures} 处）", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
