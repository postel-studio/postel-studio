"""S14 / A02 验收：`scripts/accept_m2.py` 真子进程跑（不 mock），从外面验证输出契约。

A02 之后这个脚本**不需要 opencode、也不需要任何凭据**：内核是真的，模型是 plan 驱动的 R02
`FakeProvider`（`docs/design/issues/A02-acceptance-native.md` D1/D3）。脚本自己造临时工作目录、
起真内核、建真 git 仓库、真派活 → 候选 → diff → 批准。这里只从**外面**验它：退出码、十步 `✓`、
`M2 OK` / `M2 FAILED at <step>` / `SKIP M2:` 的语义、清理与「不碰真实数据」。

不做的：不解析每一步的语义（脚本自己断言），也不 mock 内核。
"""

from __future__ import annotations

import os
import pwd
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "accept_m2.py"
TIMEOUT_SECONDS = 240
WORK_DIR_LINE = re.compile(r"工作目录：(\S+)")
STEP_NAMES = (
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


def _credential_free_env() -> dict[str, str]:
    """离线验收的语义就是「没有凭据」（A02 D3）。"""
    env = dict(os.environ)
    for name in ("POSTEL_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
        env.pop(name, None)
    env.pop("POSTEL_ACCEPT_REAL_MODEL", None)
    env.pop("POSTEL_ACCEPT_FAULT", None)
    return env


def _run(env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
        check=False,
        env=env if env is not None else dict(os.environ),
    )


def test_accept_m2_script_runs_to_green() -> None:
    """`uv run python scripts/accept_m2.py` → exit 0、十步 `✓` + `M2 OK` + 清理。"""
    result = _run(_credential_free_env())
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"退出码 {result.returncode}\n{output[-4000:]}"
    # D2：十步每一条都必须是 `✓ <step> (<N>s)` —— N 是真实耗时，不是 detail。
    for step in STEP_NAMES:
        pattern = re.compile(rf"✓ {re.escape(step)} \(\d+\.\d+s\)")
        assert pattern.search(output), f"步骤 {step} 缺真实耗时 (<N>s)\n{output[-3000:]}"
    assert "M2 OK (10/10 steps)" in output, output[-2000:]
    assert "M2 FAILED" not in output, output[-2000:]

    # D6：worktree 回收 + 进程检查 + 临时目录删除三者都要在输出里。
    assert "清理：worktree 已回收" in output, output[-2000:]
    assert "清理：残留 serve 进程检查完成（0 个）" in output, output[-2000:]
    assert "残留 serve 进程 [" not in output, output[-2000:]
    match = WORK_DIR_LINE.search(output)
    assert match is not None, output[-2000:]
    work = Path(match.group(1))
    assert not work.exists(), f"临时目录残留：{work}"
    assert "临时目录已删除" in output, output[-1000:]


def test_accept_m2_runs_without_any_credential() -> None:
    """A02-A3 / A02-A1：没有凭据也全绿（本切片换掉 opencode 凭据快照的直接后果）。"""
    result = _run(_credential_free_env())
    output = result.stdout + result.stderr
    assert result.returncode == 0, output[-4000:]
    assert "M2 OK (10/10 steps)" in output, output[-2000:]
    assert "环境：无模型凭据" in output, output[-2000:]
    # 检测 Agent 那一步现在断言的是**原生**通道
    assert "native/1" in output, output[-2000:]


def test_accept_m2_step_failure_names_step_and_exits_nonzero() -> None:
    """失败 → `M2 FAILED at <step>` + 非零退出 + 清理照跑（D2 的失败语义）。

    故障由脚本自己的 env 开关注入（A02 D9），因此这条验证的是**脚本的失败路径**，
    不依赖任何外部条件。
    """
    env = _credential_free_env()
    env["POSTEL_ACCEPT_FAULT"] = "查 diff"
    result = _run(env)
    output = result.stdout + result.stderr
    assert result.returncode != 0, output[-3000:]
    assert "M2 FAILED at 查 diff" in output, output[-3000:]
    assert "M2 OK" not in output, "失败路径不许输出通过字样"
    # 失败路径也要清理（D6）
    assert "临时目录已删除" in output, output[-1000:]


def test_accept_m2_never_touches_real_home(tmp_path: Path) -> None:
    """真实 HOME 下的 state.db 不被写；脚本打印的 work 目录已删除。"""
    del tmp_path  # 只为让用例签名与其它验收用例一致
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    real_state = real_home / ".postel" / "state.db"
    before = real_state.stat().st_mtime_ns if real_state.exists() else None
    result = _run(_credential_free_env())
    output = result.stdout + result.stderr
    assert result.returncode == 0, output[-3000:]
    after = real_state.stat().st_mtime_ns if real_state.exists() else None
    assert before == after, f"真实状态库被写了：{before} → {after}"
    match = WORK_DIR_LINE.search(output)
    assert match is not None, output[-2000:]
    assert not Path(match.group(1)).exists()


def test_accept_m2_output_contract_in_script() -> None:
    """静态守契约：脚本必须打印这些字面量（改格式会让本测试先红）。"""
    source = SCRIPT.read_text(encoding="utf-8")
    for token in (
        "工作目录：",
        "✓ ",
        "M2 OK (10/10 steps)",
        "M2 FAILED at ",
        "SKIP M2:",
        "清理：",
        "native/1",  # A02：Agent 通道是原生的
        "common.write_plan(",  # A02：模型由 plan 驱动的假 provider 回答
        "POSTEL_ACCEPT_REAL_MODEL",  # A02 A02-A5：真模型是 opt-in
        "seed_approval_mode",  # A02 D4：settings RPC 的替身
    ):
        assert token in source, f"脚本输出/行为契约缺 {token}"
    # A02-A6：不得再有 ACP 时代的**代码**入口（文档里解释历史的文字不算）
    for token in (
        "OPENCODE_CONFIG_CONTENT",
        "integration_id='deepseek'",
        "Connection.backup",
        'shutil.which("opencode")',
        "pwd.getpwuid",
    ):
        assert token not in source, f"脚本里还有 ACP 时代的入口：{token}"
    assert "SELECT value" not in source and "SELECT *" not in source


def test_accept_m2_cleanup_contract_in_script() -> None:
    """D6 静态守卫：移除回收 / 进程检查 / 停内核 / 删目录任一项都要让本测试红。"""
    source = SCRIPT.read_text(encoding="utf-8")
    for token in (
        '"worktree.release"',  # live WS 上回收
        "清理：worktree 已回收",  # 回收确实发生的输出证据
        "common.surviving_servers(home)",  # 按 POSTEL_HOME 精确查残留进程
        "common.stop_kernel(proc)",  # 内核停止
        "shutil.rmtree(work",  # 临时目录删除
        "result = 1",  # 清理失败翻转退出码（不是静默）
    ):
        assert token in source, f"D6 清理契约缺 {token}"
    common = (REPO_ROOT / "scripts" / "accept_common.py").read_text(encoding="utf-8")
    # 残留判定按 `POSTEL_HOME=` 精确匹配（不误伤同机别的内核）
    assert "def surviving_servers(" in common and "POSTEL_HOME=" in common
