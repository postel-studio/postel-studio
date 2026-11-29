#!/usr/bin/env python3
"""M2 全链路验收：一条命令复现 S10–S13（派活 → 候选 → 批准），不需要任何模型凭据。

用法（仓库根、已 `uv sync`）：

    uv run python scripts/accept_m2.py
    POSTEL_ACCEPT_REAL_MODEL=1 uv run python scripts/accept_m2.py   # 额外跑一轮真模型

十步：建临时仓库 → 绑定 → 建 Bot → 分配工作区 → 检测 Agent → 派活 → 等完成 →
候选出现 → 查 diff → 批准。每一步打印 `✓ <step> (<sec>s)`；成功最后一行
`M2 OK (10/10 steps)`；首个失败即 `M2 FAILED at <step>: <reason>` + 非零退出。

硬约束：

- 起**真内核**子进程（`scripts/accept_kernel.py` → 产品自己的 `api.server.serve()`），一条真 WS
  连接上发真帧；不直接调 store/service，不 mock 内核。
- 全程临时 `POSTEL_HOME` / `HOME` / 临时仓库；内核环境里**移除**三个真实凭据变量，base URL 指向
  关闭端口（A02 D3）。A02 之前这里要快照真实 opencode 凭据库（`mode=ro` + `backup()`）才能跑；
  原生 runtime 之后模型由 plan 驱动的 **R02 `FakeProvider`** 回答（A02 D1）。
- 派活之后断言的是**内核自己的账**：候选分支里那一行就是工具写进去的那一行、审计行 `effect=ALLOW`
  且 `source="runtime"`、trace 里这次运行的模型轮次全部由假 provider 服务。
- 真模型是 opt-in（`POSTEL_ACCEPT_REAL_MODEL=1`）：没开就 `SKIP 真模型: <原因>` + 收尾
  `跳过 1 项：真模型`，**绝不**把它算成通过；开了但没凭据或跑不通 → `M2 FAILED`。
- D6：live WS 的 `finally` 里 `worktree.release`（best effort）；主 `finally` 里停内核、
  按 `POSTEL_HOME` 精确匹配验证无残留内核进程、删临时目录；任一清理失败计入 `M2 FAILED at 清理`，
  绝不静默。
- 每步 `✓ <step> (<N>s) <detail>` 里的 `<N>` 是真实耗时（`time.monotonic()` 差值）。

输出格式是契约（`tests/test_accept_m2.py` 解析）：`✓ ` / `M2 OK (` / `M2 FAILED at `
/ `SKIP M2:` / `清理：` / `工作目录：`。
"""

from __future__ import annotations

import asyncio
import shutil
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Final

sys.path.insert(0, str(Path(__file__).resolve().parent))

import accept_common as common  # 同目录脚手架

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
STEP_NAMES: Final = (
    "建临时仓库",
    "绑定仓库",
    "建 Bot",
    "分配工作区",
    "检测 Agent",
    "派活",
    "等待完成",
    "候选出现",
    "查 diff",
    "批准",
)
#: 派活提示词也是 plan 的规则键（子串匹配，上下文注入前置 charter 也不影响）。
DISPATCH_PROMPT: Final = "请在这个工作区里创建 hello.txt，内容写 M2 acceptance"
WRITE_CONTENT: Final = "M2 acceptance\n"


class SkipM2Error(Exception):
    """前置条件缺失（不是失败）：明确 SKIP，绝不伪装成功。"""


class StepFailureError(Exception):
    """某一步失败：带上步骤名与原因，由 main 转成 `M2 FAILED at <step>`。"""

    def __init__(self, step: str, reason: object) -> None:
        self.step = step
        self.reason = reason
        super().__init__(str(reason))


def make_repo(root: Path) -> Path:
    """临时真仓库：main 上一个提交（Bot 要在它的 worktree 里建文件）。"""
    repo = root / "repo"
    repo.mkdir(parents=True)
    common.git("init", "-q", "--initial-branch=main", cwd=repo)
    (repo / "README.md").write_text("M2 acceptance\n", encoding="utf-8")
    common.git("add", "-A", cwd=repo)
    common.git("commit", "-q", "-m", "init", cwd=repo)
    return repo


async def ten_steps(
    base: str, ws_path: str, ticket: str, repo: Path, home: Path, trace: Path
) -> None:
    """一条真 WS 连接上按顺序跑十步；首个失败即抛 `StepFailureError`。"""
    repo_id = ""
    bot_id = ""
    starts: dict[int, float] = {}

    async with common.frames(base, ws_path, ticket) as client:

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
            # 1 建临时仓库（真 git；这一步验证的是脚手架自己的前置条件）
            async with guard(0):
                assert (repo / ".git").is_dir(), f"仓库没建起来：{repo}"
                head = common.git("rev-parse", "HEAD", cwd=repo).strip()
                assert len(head) == 40, head
                step(0, f"{repo.name} @ {head[:8]}")

            # 2 绑定仓库
            async with guard(1):
                data = await client.call("repo.bind", {"path": str(repo)})
                assert isinstance(data, dict) and isinstance(data.get("repoId"), str), data
                repo_id = data["repoId"]
                step(1, repo_id)

            # 3 建 Bot（默认 L1，能派活）
            async with guard(2):
                bot = await client.call("bot.create", {"repoId": repo_id, "name": "builder"})
                assert isinstance(bot, dict) and isinstance(bot.get("botId"), str), bot
                bot_id = bot["botId"]
                # U 车道的 settings RPC 还没落地：用产品自己的 store 设成 auto（A02 D4），
                # 否则默认的 ask 会把工具调用 park 到超时。
                common.seed_approval_mode(home, bot_id)
                step(2, bot_id)

            # 4 分配工作区
            async with guard(3):
                wt = await client.call("worktree.acquire", {"repoId": repo_id, "botId": bot_id})
                assert isinstance(wt, dict) and isinstance(wt.get("path"), str) and wt["path"], wt
                assert Path(wt["path"]).is_dir(), wt
                step(3, wt["path"])

            # 5 检测 Agent（原生通道：没有握手、没有子进程）
            async with guard(4):
                agents = await client.call("agent.list")
                assert isinstance(agents, list) and agents, agents
                agent_kind = agents[0].get("agentKind")
                assert agent_kind == "native", f"通道不是原生的：{agents}"
                caps = await client.call("agent.capabilities", {"agentKind": agent_kind})
                assert isinstance(caps, dict), caps
                assert caps.get("available") is True, caps
                assert caps.get("protocolVersion") == "native/1", caps
                flags = caps.get("flags")
                assert isinstance(flags, list), caps
                assert {"streaming", "tools"} <= set(flags), caps
                step(4, f"Agent {caps['agentVersion']} / {caps['protocolVersion']}")

            # 6 派活
            async with guard(5):
                dispatched = await client.call(
                    "task.dispatch", {"botId": bot_id, "prompt": DISPATCH_PROMPT}
                )
                assert isinstance(dispatched, dict), dispatched
                assert isinstance(dispatched.get("taskId"), str), dispatched
                task_id: str = dispatched["taskId"]
                step(5, task_id)

            # 7 等终态（R07：真内核线程跑原生 runtime，这里只等状态机）
            async with guard(6):
                task = await common.wait_terminal(client, task_id)
                assert task.get("state") == "succeeded", (
                    f"任务终态 {task.get('state')}（error={task.get('errorCode')}）"
                )
                step(6, str(task.get("state")))

            # 8 候选出现（S11：有改动才建候选）
            async with guard(7):
                candidates = await client.call(
                    "candidate.list", {"repoId": repo_id, "taskId": task_id}
                )
                assert isinstance(candidates, list) and len(candidates) == 1, candidates
                candidate = candidates[0]
                assert isinstance(candidate, dict), candidate
                candidate_id = candidate.get("candidateId")
                base_sha, head_sha = candidate.get("baseSha"), candidate.get("headSha")
                assert isinstance(candidate_id, str) and candidate_id, candidate
                assert isinstance(base_sha, str) and isinstance(head_sha, str), candidate
                assert candidate.get("reviewState") == "local_only", candidate
                files_changed = candidate.get("filesChanged")
                assert files_changed == 1, f"候选里应当只有 hello.txt：{candidate}"
                step(7, f"{candidate_id} / {candidate.get('branch')}")

            # 9 查 diff（真 repo.diff：内容必须就是工具写进去的那一行）
            async with guard(8):
                diff = await client.call(
                    "repo.diff", {"repoId": repo_id, "base": base_sha, "head": head_sha}
                )
                assert isinstance(diff, dict), diff
                stat = diff.get("stat")
                assert isinstance(stat, dict) and stat.get("filesChanged", 0) >= 1, diff
                patch = diff.get("patch")
                assert isinstance(patch, str) and patch, "候选分支的 patch 为空"
                assert "hello.txt" in patch, patch[:400]
                assert WRITE_CONTENT.strip() in patch, patch[:400]
                step(
                    8,
                    f"{stat['filesChanged']} 文件 / +{stat['insertions']} -{stat['deletions']}",
                )

                # A02-A3：这次运行的模型轮次全部由假 provider 服务，审计行来自原生 runtime。
                trace_rows = common.read_trace(trace)
                matches = common.runs(trace_rows, run_id=task_id)
                assert matches, f"trace 里没有这次运行：{trace}"
                turns = common.provider_turns(trace_rows, rule="hello.txt")
                assert [turn.get("script") for turn in turns][:2] == ["fs.write", "text"], turns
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
                assert all(str(row.get("source")) == "runtime" for row in allowed), allowed

            # 10 批准并复读
            async with guard(9):
                approved = await client.call("candidate.approve", {"candidateId": candidate_id})
                assert isinstance(approved, dict) and approved.get("reviewState") == "approved", (
                    approved
                )
                after = await client.call("candidate.list", {"repoId": repo_id, "taskId": task_id})
                assert isinstance(after, list) and len(after) == 1, after
                assert after[0].get("reviewState") == "approved", after
                step(9, "approved")
        finally:
            # D6：live WS 上 best-effort 回收 worktree；失败只报告，绝不冒充成功。
            if repo_id and bot_id:
                try:
                    await client.call("worktree.release", {"repoId": repo_id, "botId": bot_id})
                    print(f"清理：worktree 已回收 ({bot_id})", flush=True)
                except Exception as exc:
                    print(f"清理：worktree 回收失败 ({bot_id}): {exc}", flush=True)


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="postel-m2-"))
    home = work / "home"
    home.mkdir()
    trace = work / "trace.jsonl"
    plan = common.write_plan(
        work / "plan.json",
        rules=(
            {
                "contains": "hello.txt",
                "turns": [
                    {
                        "tool": "fs.write",
                        "arguments": {"path": "hello.txt", "content": WRITE_CONTENT},
                    },
                    "text",
                ],
            },
        ),
        default=["text"],
    )
    proc = None
    result = 1  # 默认失败；只有十步全绿且清理验证通过才翻成 0
    skipped: list[tuple[str, str]] = []
    print(f"工作目录：{work}", flush=True)
    print(common.ENV_LINE, flush=True)
    try:
        repo = make_repo(work)
        proc, base = common.start_kernel(home, work / "kernel.log", plan=plan, trace=trace)
        _page, ticket, ws_path = common.fetch_page(base)
        asyncio.run(ten_steps(base, ws_path, ticket, repo, home, trace))
        result = 0
    except SkipM2Error as exc:
        print(f"SKIP M2: {exc}", flush=True)
        result = 0
    except StepFailureError as exc:
        print(f"M2 FAILED at {exc.step}: {exc.reason}", flush=True)
    except Exception as exc:
        print(f"M2 FAILED at 启动: {exc}", flush=True)
    finally:
        # D6：停内核 → 验证无残留进程 → 删临时目录。任一失败都翻 result。
        if proc is not None:
            try:
                common.stop_kernel(proc)
            except Exception as exc:
                print(f"M2 FAILED at 清理: 内核没有在超时内退出：{exc}", flush=True)
                result = 1
            try:
                leftover = common.surviving_servers(home)
            except OSError as exc:  # /proc 不可读：如实报告，不假装通过
                print(f"M2 FAILED at 清理: 无法验证残留进程：{exc}", flush=True)
                result = 1
            else:
                if leftover:
                    print(f"M2 FAILED at 清理: 残留 serve 进程 {leftover}", flush=True)
                    result = 1
                print(f"清理：残留 serve 进程检查完成（{len(leftover)} 个）", flush=True)
        shutil.rmtree(work, ignore_errors=True)
        clean_detail = "已删除" if not work.exists() else "删除失败（残留）"
        print(f"清理：内核已停止，临时目录{clean_detail}：{work}", flush=True)
        if clean_detail != "已删除":
            print("M2 FAILED at 清理: 临时目录残留", flush=True)
            result = 1

    # 真模型（opt-in，A02 A02-A5）
    try:
        reason = common.real_model_gate()
    except common.RealModelUnavailableError as exc:
        print(f"M2 FAILED at 真模型: {exc}", flush=True)
        result = 1
    else:
        if reason is not None:
            skipped.append(("真模型", reason))
        else:
            real_work = Path(tempfile.mkdtemp(prefix="postel-m2-real-"))
            try:
                real_repo = make_repo(real_work)
                task = common.real_model_round(
                    work=real_work, repo=real_repo, prompt=DISPATCH_PROMPT
                )
                assert task.get("state") == "succeeded", (
                    f"真模型任务终态 {task.get('state')}（error={task.get('errorCode')}）"
                )
            except Exception as exc:
                print(f"M2 FAILED at 真模型: {exc}", flush=True)
                result = 1
            finally:
                shutil.rmtree(real_work, ignore_errors=True)

    common.report_skips(skipped)
    if result == 0:
        print(f"M2 OK ({len(STEP_NAMES)}/{len(STEP_NAMES)} steps)", flush=True)
    return result


if __name__ == "__main__":
    sys.exit(main())
