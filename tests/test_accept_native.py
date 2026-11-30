"""A02：验收内核（`scripts/accept_kernel.py`）与脚手架的自身契约。

三个验收脚本的可信度全压在**这个 launcher** 上：它必须（a）跑的是产品的 `serve()`，
（b）只换模型 seam，（c）plan 坏了在起服务之前就报错，（d）trace 能当证据读回来。
所以它的契约自己也要有一套测试——不然「验收绿了」可能只是 launcher 什么都没做。

不做的：不重复 M1/M2/M3 的步骤断言（那些在各自的 wrapper 里），也不 mock 内核。
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = REPO_ROOT / "scripts" / "accept_kernel.py"
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import accept_common as common  # noqa: E402

# ---------------------------------------------------------------------------
# launcher 的入参契约（不启服务，快）
# ---------------------------------------------------------------------------


def _run_launcher(
    *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(LAUNCHER), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=env if env is not None else dict(os.environ),
    )


def test_launcher_refuses_a_plan_with_an_unknown_turn(tmp_path: Path) -> None:
    """plan 里出现不认识的 turn → 起服务之前就退出（绝不带着半懂的计划上线）。"""
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"rules": [{"contains": "x", "turns": ["teleport"]}]}), "utf-8")
    result = _run_launcher(
        "--plan", str(plan), env=common.offline_env(tmp_path, plan=plan, trace=None)
    )
    assert result.returncode != 0, result.stdout
    assert "不认识的 turn" in (result.stdout + result.stderr), result.stdout


def test_launcher_refuses_a_rule_without_a_needle(tmp_path: Path) -> None:
    """规则缺 `contains` → 明确报错（否则那条规则永远匹配不到，验收会静默空转）。"""
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"rules": [{"turns": ["text"]}]}), "utf-8")
    result = _run_launcher(
        "--plan", str(plan), env=common.offline_env(tmp_path, plan=plan, trace=None)
    )
    assert result.returncode != 0, result.stdout
    assert "规则缺 contains" in (result.stdout + result.stderr), result.stdout


def test_launcher_refuses_a_missing_plan_file(tmp_path: Path) -> None:
    """plan 路径写错 → 报错，不是悄悄用 default 规则跑完然后「绿了」。"""
    missing = tmp_path / "nope.json"
    result = _run_launcher(
        "--plan", str(missing), env=common.offline_env(tmp_path, plan=missing, trace=None)
    )
    assert result.returncode != 0, result.stdout
    assert "读不到 plan" in (result.stdout + result.stderr), result.stdout


# ---------------------------------------------------------------------------
# 端到端：真内核 + plan 驱动的假 provider（零凭据）
# ---------------------------------------------------------------------------


def _init_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True)
    common.git("init", "-q", "--initial-branch=main", cwd=repo)
    (repo / "README.md").write_text("acceptance\n", encoding="utf-8")
    common.git("add", "-A", cwd=repo)
    common.git("commit", "-q", "-m", "init", cwd=repo)
    return repo


def _write_content_plan(path: Path) -> Path:
    common.write_plan(
        path,
        rules=(
            {
                "contains": "hello.txt",
                "turns": [
                    {"tool": "fs.write", "arguments": {"path": "hello.txt", "content": "hi\n"}},
                    "text",
                ],
            },
            {"contains": "@@hold@@", "turns": ["hold"]},
        ),
        default=["text"],
    )
    return path


def test_launcher_runs_a_planned_task_offline(tmp_path: Path) -> None:
    """A02-A1/A02-A2：真内核（产品 `serve()`）+ 假 provider → 任务成功、事件流可读。

    这条是三个验收脚本的**地基**：如果 launcher 没把 provider 换掉，任务会因为「没有凭据」
    以 `ADAPTER_UNAVAILABLE` 失败；如果事件流没落进 trace，`R1` 的断言就没有证据来源。
    """
    home = tmp_path / "home"
    home.mkdir()
    trace = tmp_path / "trace.jsonl"
    plan = _write_content_plan(tmp_path / "plan.json")
    repo = _init_repo(tmp_path)
    proc, base = common.start_kernel(home, tmp_path / "kernel.log", plan=plan, trace=trace)
    try:
        _page, ticket, ws_path = common.fetch_page(base)

        async def drive() -> tuple[str, str]:
            async with common.frames(base, ws_path, ticket) as client:
                repo_id = (await client.call("repo.bind", {"path": str(repo)}))["repoId"]
                bot = await client.call("bot.create", {"repoId": repo_id, "name": "builder"})
                bot_id = str(bot["botId"])
                common.seed_approval_mode(home, bot_id)
                worktree = await client.call(
                    "worktree.acquire", {"repoId": repo_id, "botId": bot_id}
                )
                dispatched = await client.call(
                    "task.dispatch", {"botId": bot_id, "prompt": "创建 hello.txt"}
                )
                task = await common.wait_terminal(client, str(dispatched["taskId"]))
                assert task.get("state") == "succeeded", task
                return str(worktree["path"]), str(dispatched["taskId"])

        worktree_path, task_id = asyncio.run(drive())
    finally:
        common.stop_kernel(proc)

    # 1）工具真的写了文件，落在工作区里
    written = Path(worktree_path) / "hello.txt"
    assert written.is_file(), sorted(p.name for p in Path(worktree_path).iterdir())
    assert written.read_text(encoding="utf-8") == "hi\n"

    # 2）trace 是证据：模型轮次由假 provider 服务 + 事件流有流式文本与一个终态
    rows = common.read_trace(trace)
    assert [turn.get("script") for turn in common.provider_turns(rows)][:2] == ["fs.write", "text"]
    runs = common.runs(rows, run_id=task_id)
    assert runs, rows
    types = common.event_types(runs[-1])
    assert types.count("text.delta") >= 2, types
    assert types[-1] == "run.done", types
    assert runs[-1].get("stopReason") == "end_turn", runs[-1]


def test_cancelled_run_ends_the_task_cancelled(tmp_path: Path) -> None:
    """A02-A4：活着的运行被 `task.cancel` → 任务 `cancelled`，事件流终态 `run.cancelled`。

    "hold" 轮次让运行**真的卡在流式读取里**，取消才走到 R07 的 abort 路径；如果 cancel 只是
    等运行自己结束，这条会超时。
    """
    home = tmp_path / "home"
    home.mkdir()
    trace = tmp_path / "trace.jsonl"
    plan = common.write_plan(
        tmp_path / "plan.json",
        rules=({"contains": "@@hold@@", "turns": ["hold"]},),
        default=["text"],
    )
    repo = _init_repo(tmp_path)
    proc, base = common.start_kernel(home, tmp_path / "kernel.log", plan=plan, trace=trace)
    try:
        _page, ticket, ws_path = common.fetch_page(base)

        async def drive() -> str:
            async with common.frames(base, ws_path, ticket) as client:
                repo_id = (await client.call("repo.bind", {"path": str(repo)}))["repoId"]
                bot = await client.call("bot.create", {"repoId": repo_id, "name": "builder"})
                bot_id = str(bot["botId"])
                common.seed_approval_mode(home, bot_id)
                dispatched = await client.call(
                    "task.dispatch", {"botId": bot_id, "prompt": "@@hold@@ 等下去"}
                )
                task_id = str(dispatched["taskId"])
                await common.wait_state(client, task_id, ("running",))
                # 先等假 provider 真的被问到：`running` 早于 `session.prompt()`，
                # 在那个窗口里取消会命中「prompt 之前就取消」分支（事件流为空）。
                await common.wait_provider_turn(trace, "@@hold@@")
                await client.call("task.cancel", {"taskId": task_id})
                task = await common.wait_terminal(client, task_id)
                assert task.get("state") == "cancelled", task
                return task_id

        task_id = asyncio.run(drive())
    finally:
        common.stop_kernel(proc)

    runs = common.runs(common.read_trace(trace), run_id=task_id)
    assert runs, "trace 里没有这次运行"
    types = common.event_types(runs[-1])
    assert types, f"这次运行的事件流是空的（取消发生在 prompt 之前？）：{runs[-1]}"
    assert types[-1] == "run.cancelled", types
    assert runs[-1].get("stopReason") == "cancelled", runs[-1]
    # 取消之后不许再问模型一次（R07：abort 立即收口）
    assert len(common.provider_turns(common.read_trace(trace), rule="@@hold@@")) == 1


# ---------------------------------------------------------------------------
# 真模型开关的语义（A02-A5）
# ---------------------------------------------------------------------------


def test_real_model_step_is_skipped_with_a_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    """没开 `POSTEL_ACCEPT_REAL_MODEL` → 返回**原因**（跳过要说得出为什么）。"""
    monkeypatch.delenv(common.REAL_MODEL_ENV, raising=False)
    reason = common.real_model_gate()
    assert reason is not None
    assert common.REAL_MODEL_ENV in reason


def test_real_model_step_fails_when_opted_in_without_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """开了开关但没凭据 → 抛错（这是**失败**，不是跳过：绝不假装通过）。"""
    monkeypatch.setenv(common.REAL_MODEL_ENV, "1")
    for name in common.REAL_KEY_VARS:
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(common.RealModelUnavailableError):
        common.real_model_gate()


def test_real_model_step_runs_when_opted_in_with_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """开了开关且有凭据 → 返回 `None`，表示**必须真跑**。"""
    monkeypatch.setenv(common.REAL_MODEL_ENV, "1")
    monkeypatch.setenv("POSTEL_API_KEY", "sk-test-not-a-real-key")
    assert common.real_model_gate() is None


def test_skip_report_names_every_skipped_item(capsys: pytest.CaptureFixture[str]) -> None:
    """跳过项的收尾格式：逐行 `SKIP <项>: <原因>` + 一行 `跳过 N 项：…`。"""
    common.report_skips([("真模型", "没开开关"), ("浏览器", "没有 Chrome")])
    out = capsys.readouterr().out
    assert "SKIP 真模型: 没开开关" in out
    assert "SKIP 浏览器: 没有 Chrome" in out
    assert "跳过 2 项：真模型、浏览器" in out


def test_report_skips_prints_nothing_when_nothing_was_skipped(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """没有跳过项就不许打印「跳过 0 项」这种噪音。"""
    common.report_skips([])
    assert capsys.readouterr().out == ""


def test_offline_env_removes_every_real_credential(tmp_path: Path) -> None:
    """A02 D3：离线内核环境里**没有任何**真实凭据，且 base URL 指向关闭端口。"""
    env = common.offline_env(tmp_path, plan=None, trace=None)
    for name in common.REAL_KEY_VARS:
        assert not env.get(name) or env[name] != os.environ.get(name), name
    assert env["POSTEL_API_KEY"] == common.PLACEHOLDER_KEY
    assert env["POSTEL_BASE_URL"] == common.CLOSED_BASE_URL
    assert env["POSTEL_HOME"] == str(tmp_path)
    assert env["HOME"] == str(tmp_path)
