"""S20 / A02 验收：`scripts/accept_m3.py` 真子进程跑（不 mock），从外面验证输出契约。

A02 之后这个脚本**不需要 opencode、也不需要任何凭据**：重启恢复是「真内核上一条真的在跑的
任务被 SIGKILL」，越权拦截由 R05 的原生审批门实施（`docs/design/issues/A02-acceptance-native.md`
A02-A4）。这里只从**外面**验它：退出码、五步 `✓`、`M3 OK` / `M3 FAILED at <step>` / `SKIP M3:`
的语义、清理与「不碰真实数据」。每一步的语义由脚本自己断言。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "accept_m3.py"
TIMEOUT_SECONDS = 300
WORK_DIR_LINE = re.compile(r"工作目录：(\S+)")
STEP_NAMES = ("重启恢复", "越权拦截", "上下文可见", "空态错误态", "doctor")


def _credential_free_env() -> dict[str, str]:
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


def test_accept_m3_script_runs_to_green() -> None:
    """`uv run python scripts/accept_m3.py` → exit 0、五步 `✓` + `M3 OK` + 临时目录已删。"""
    result = _run(_credential_free_env())
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"退出码 {result.returncode}\n{output[-4000:]}"
    for name in STEP_NAMES:
        pattern = re.compile(rf"✓ {re.escape(name)} \(\d+\.\d+s\)")
        assert pattern.search(output), f"缺这一步或格式不对：{name}\n{output[-2000:]}"
    assert "M3 OK (5/5 steps)" in output, output[-2000:]
    assert "M3 FAILED" not in output, output[-2000:]
    assert "SKIP M3:" not in output, "离线轮次不该 SKIP：它不需要任何前置条件"
    # 清理：worktree 回收必须真的发生（D9）
    assert "清理：worktree 已回收" in output, output[-2000:]
    match = WORK_DIR_LINE.search(output)
    assert match is not None, output[-2000:]
    assert not Path(match.group(1)).exists(), "临时目录没删干净"


def test_accept_m3_recovery_and_denial_details() -> None:
    """A02-A4：重启恢复与越权拦截两条细节（外部可见的部分）。

    `✓ 重启恢复 (…s) <id>→interrupted / <id>→succeeded（候选仍在）/ SIGKILL 前 1 轮` 证明
    第一条任务**真的在跑**过（不是种行）；`✓ 越权拦截 (…s) … 1 DENY + 1 ALLOW / 0 refs` 证明
    门是按调用判的（网络调用被拒、兄弟调用放行）。
    """
    env = _credential_free_env()
    result = _run(env)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output[-4000:]
    recovery = re.search(
        r"✓ 重启恢复 \(\d+\.\d+s\) (\S+)→interrupted / (\S+)→succeeded"
        r"（候选仍在）/ SIGKILL 前 \d+ 轮",
        output,
    )
    assert recovery is not None, f"重启恢复的细节格式变了：{output[-3000:]}"
    denial = re.search(r"✓ 越权拦截 \(\d+\.\d+s\) \w+ / (\d+) DENY \+ (\d+) ALLOW / 0 refs", output)
    assert denial is not None, f"越权拦截的细节格式变了：{output[-3000:]}"
    assert int(denial.group(1)) >= 1 and int(denial.group(2)) >= 1, denial.group(0)


def test_accept_m3_output_contract_in_script() -> None:
    """静态守契约：改步骤名 / 改通过字样会让本测试先红。"""
    source = SCRIPT.read_text(encoding="utf-8")
    for token in (
        "工作目录：",
        "✓ ",
        "M3 OK (5/5 steps)",
        "M3 FAILED at ",
        "SKIP M3:",
        "清理：",
        "SIGKILL",  # A02-A4：重启恢复靠真 SIGKILL，不是种行
        "common.write_plan(",  # A02：模型由 plan 驱动的假 provider 回答
        "POSTEL_ACCEPT_REAL_MODEL",  # A02 A02-A5：真模型是 opt-in
        "tool.done",  # A02-A4：按调用判的证据在事件流里
    ):
        assert token in source, f"脚本输出/行为契约缺 {token}"
    for index, name in enumerate(STEP_NAMES):
        assert f'"{name}"' in source, f"缺步骤名 {name}"
        assert f"guard({index})" in source, f"第 {index + 1} 步没有 guard（失败将没有步骤名）"
    # A02-A6：不得再有 ACP 时代的入口
    for token in (
        "OPENCODE_CONFIG_CONTENT",
        "integration_id='deepseek'",
        "Connection.backup",
        'shutil.which("opencode")',
        "pwd.getpwuid",
    ):
        assert token not in source, f"脚本里还有 ACP 时代的入口：{token}"
    assert "SELECT value" not in source and "SELECT *" not in source


def test_accept_m3_step_failure_names_step_and_exits_nonzero() -> None:
    """失败 → `M3 FAILED at <step>` + 非零退出 + 清理照跑（A02 D9）。"""
    env = _credential_free_env()
    env["POSTEL_ACCEPT_FAULT"] = "上下文可见"
    result = _run(env)
    output = result.stdout + result.stderr
    assert result.returncode != 0, output[-3000:]
    assert "M3 FAILED at 上下文可见" in output, output[-3000:]
    assert "M3 OK" not in output, "失败路径不许输出通过字样"
    assert "临时目录已删除" in output, output[-1000:]


def test_versions_agree() -> None:
    """版本号两处一致（D10）：`pyproject` 决定 wheel，`__init__` 是运行时事实源。"""
    project = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    source = (REPO_ROOT / "src" / "postel_studio" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__ = "([^"]+)"', source, re.M)
    assert match is not None, "包根没有 __version__"
    assert project["project"]["version"] == match.group(1), "pyproject 与 __init__ 的版本号不一致"


def test_readme_states_the_version() -> None:
    """README 的安装/状态段必须提到当前版本（验收 5）。"""
    version = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    expected = version["project"]["version"]
    for name in ("README.md", "README.zh.md"):
        text = (REPO_ROOT / name).read_text(encoding="utf-8")
        assert expected in text, f"{name} 没提到 v{expected}"
