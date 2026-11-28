"""S20 验收：`scripts/accept_m3.py` 真子进程跑（不 mock），从外面验证输出契约。

脚本自己造临时工作目录、起两任真内核（一任被 SIGKILL）、快照真 opencode 凭据库、
建真 git 仓库与 bare remote、真派活（deepseek）→ 越权拦截，然后验页面契约与 doctor。

这里只从**外面**验它：退出码、五步 `✓`、`M3 OK` / `M3 FAILED at <step>` / `SKIP M3:` 的
语义、清理与「不碰真实数据」。每一步的语义由脚本自己断言。

无凭据的机器上，真跑用例明确 skip（不假装通过）——与脚本自身的 D3 一致；
`SKIP M3` 那条用受限 `PATH` 制造「没有 opencode」，确定性、不需要凭据。
"""

from __future__ import annotations

import os
import pwd
import re
import shutil
import sqlite3
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "accept_m3.py"
TIMEOUT_SECONDS = 300
WORK_DIR_LINE = re.compile(r"工作目录：(\S+)")
STEP_NAMES = ("重启恢复", "越权拦截", "上下文可见", "空态错误态", "doctor")


def _has_credential() -> bool:
    """本机有没有 active deepseek 凭据（只读 integration_id/active，不读 key）。"""
    db = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local" / "share" / "opencode" / "opencode.db"
    if not db.is_file() or shutil.which("opencode") is None:
        return False
    try:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
            return (
                conn.execute(
                    "SELECT 1 FROM credential WHERE integration_id='deepseek' AND active=1 LIMIT 1"
                ).fetchone()
                is not None
            )
    except sqlite3.Error:
        return False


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


@pytest.mark.skipif(not _has_credential(), reason="本机没有 active deepseek 凭据 / opencode")
def test_accept_m3_script_runs_to_green() -> None:
    """`uv run python scripts/accept_m3.py` → exit 0、五步 `✓` + `M3 OK` + 临时目录已删。"""
    result = _run()
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"退出码 {result.returncode}\n{output[-4000:]}"
    for name in STEP_NAMES:
        pattern = re.compile(rf"✓ {re.escape(name)} \(\d+\.\d+s\)")
        assert pattern.search(output), f"缺这一步或格式不对：{name}\n{output[-2000:]}"
    assert "M3 OK (5/5 steps)" in output, output[-2000:]
    assert "M3 FAILED" not in output, output[-2000:]
    # 清理：worktree 回收必须真的发生（D9）
    assert "清理：worktree 已回收" in output, output[-2000:]
    match = WORK_DIR_LINE.search(output)
    assert match is not None, output[-2000:]
    assert not Path(match.group(1)).exists(), "临时目录没删干净"


def test_accept_m3_skips_the_whole_round_without_opencode() -> None:
    """没有 opencode → `SKIP M3:` + exit 0，且**绝不**出现 `M3 OK`（D3）。

    用受限 `PATH` 制造「没装 Agent」：脚本的前置检查发生在起内核之前，所以这条又快又稳。
    """
    env = {**os.environ, "PATH": "/usr/bin:/bin"}
    result = _run(env)
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"退出码 {result.returncode}\n{output[-2000:]}"
    assert "SKIP M3:" in output, output[-2000:]
    assert "M3 OK" not in output, "SKIP 的轮次不许冒充通过"
    match = WORK_DIR_LINE.search(output)
    assert match is not None and not Path(match.group(1)).exists()


def test_output_contract_in_script() -> None:
    """静态守契约：改步骤名 / 改通过字样会让本测试先红。"""
    source = SCRIPT.read_text(encoding="utf-8")
    for token in (
        "工作目录：",
        "✓ ",
        "M3 OK (5/5 steps)",
        "M3 FAILED at ",
        "SKIP M3:",
        "清理：",
        "mode=ro",  # 凭据快照只读
        "backup(",  # sqlite 一致性快照
    ):
        assert token in source, f"脚本输出/行为契约缺 {token}"
    for index, name in enumerate(STEP_NAMES):
        assert f'"{name}"' in source, f"缺步骤名 {name}"
        assert f"guard({index})" in source, f"第 {index + 1} 步没有 guard（失败将没有步骤名）"
    # 不许把 key 读进脚本：只看 integration_id / active
    assert "integration_id='deepseek' AND active=1" in source
    assert "SELECT value" not in source and "SELECT *" not in source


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
