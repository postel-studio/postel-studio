"""A02：M1 验收脚本（`scripts/accept_m1.py`）真子进程跑（不 mock），从外面验证契约。

A02 的要点（`docs/design/issues/A02-acceptance-native.md`）：

- 脚本自己造临时工作目录、起**真内核**子进程（`scripts/accept_kernel.py` → 产品 `serve()`）、建真
  git 仓库、派真任务；模型由 plan 驱动的 R02 `FakeProvider` 回答，**不需要任何凭据、不联网**；
- 这里只从**外面**验它：退出码、8 个 `PASS S/R`、`M1 OK`、清理、以及「不碰真实数据」；
- 每一步的语义（流式 / 工具卡 / 停止）由脚本自己断言，`tests/test_accept_native.py` 再从
  launcher/trace 的层面验一遍。

不做的：不解析每一步细节（脚本自己断言）、不断言内核 pid（内核生命周期由脚本自己的
`surviving_servers` 兜底）。
"""

from __future__ import annotations

import os
import pwd
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "accept_m1.py"
# 真内核启动 + 两次派活，实测 ~3s；留足余量（CI 的机器更慢）
TIMEOUT_SECONDS = 180
WORK_DIR_LINE = re.compile(r"工作目录：(\S+)")
STEPS = ("S1", "S2", "S3", "S4", "S5", "S6", "R1", "R2")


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


def _credential_free_env() -> dict[str, str]:
    """把真实凭据变量从环境里拿掉（A02 D3：离线验收的语义就是「没有凭据」）。"""
    env = dict(os.environ)
    for name in ("POSTEL_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
        env.pop(name, None)
    env.pop("POSTEL_ACCEPT_REAL_MODEL", None)
    env.pop("POSTEL_ACCEPT_FAULT", None)
    return env


def test_accept_m1_script_runs_to_green() -> None:
    """`uv run python scripts/accept_m1.py` → exit 0、8 个 `PASS`、`M1 OK`、清理干净。"""
    assert SCRIPT.is_file(), SCRIPT
    result = _run(_credential_free_env())
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"退出码 {result.returncode}\n{output[-4000:]}"
    for step in STEPS:
        assert f"PASS {step} " in output, f"少了 {step}\n{output[-3000:]}"
    assert "PASS 家具" in output, output[-2000:]
    assert "M1 OK（8/8 步 + 家具）" in output, output[-2000:]
    assert "M1 FAILED" not in output, output[-2000:]

    match = WORK_DIR_LINE.search(output)
    assert match is not None, output[-2000:]
    work = Path(match.group(1))
    assert not work.exists(), f"临时目录残留：{work}"
    assert "临时目录已删除" in output, output[-1000:]


def test_accept_m1_runs_without_any_credential() -> None:
    """A02-A1：环境里**一个**凭据都没有，也必须全绿——这是本切片的核心承诺。"""
    env = _credential_free_env()
    assert not any(
        env.get(name) for name in ("POSTEL_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY")
    )
    result = _run(env)
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"退出码 {result.returncode}\n{output[-4000:]}"
    assert "M1 OK（8/8 步 + 家具）" in output, output[-2000:]
    # 脚本自己声明了它把凭据拿掉了（可 grep 的证据，不是口头承诺）
    assert "环境：无模型凭据" in output, output[-2000:]


def test_accept_m1_streams_and_writes_in_the_worktree() -> None:
    """A02-A2：流式文本 + 工具卡两件事必须出现在**脚本自己**打印的详情里。

    脚本把 R1 的细节打成 `PASS R1 流式与工具卡（<n> 个 text.delta / 1 次工具卡 / …/hello.txt）`，
    R2 打成 `PASS R2 停止语义（… → cancelled / 1 轮后即停）`。这里只验外部可见的那部分；
    事件流的完整形状由 `tests/test_accept_native.py` 在 trace 上验。
    """
    result = _run(_credential_free_env())
    output = result.stdout + result.stderr
    assert result.returncode == 0, output[-4000:]
    r1 = re.search(
        r"PASS R1 流式与工具卡（(\d+) 个 text\.delta / 1 次工具卡 / (\S+)/hello\.txt）", output
    )
    assert r1 is not None, f"R1 的细节格式变了：{output[-3000:]}"
    assert int(r1.group(1)) >= 2, r1.group(0)
    r2 = re.search(r"PASS R2 停止语义（\S+ → cancelled / 1 轮后即停）", output)
    assert r2 is not None, f"R2 的细节格式变了：{output[-3000:]}"


def test_accept_m1_never_touches_real_home() -> None:
    """真实 `~/.postel` 的 mtime 不变：临时 `POSTEL_HOME` / `HOME` 真的生效了。"""
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    real_state = real_home / ".postel" / "state.db"
    before = real_state.stat().st_mtime_ns if real_state.exists() else None
    result = _run(_credential_free_env())
    output = result.stdout + result.stderr
    assert result.returncode == 0, output[-3000:]
    after = real_state.stat().st_mtime_ns if real_state.exists() else None
    assert before == after, f"真实状态库被写了：{before} → {after}"


def test_accept_m1_fault_injection_names_the_step_and_exits_nonzero() -> None:
    """失败语义：指名步骤、非零退出、**仍然不输出 `M1 OK`**、清理照跑。

    故障由脚本自己在最后面那个 env 开关注入（A02 D9：不给验收留「看起来绿」的捷径），
    所以这条测的是脚本的失败路径，而不是某段代码的偶然行为。
    """
    env = _credential_free_env()
    env["POSTEL_ACCEPT_FAULT"] = "停止语义"
    result = _run(env)
    output = result.stdout + result.stderr
    assert result.returncode != 0, output[-3000:]
    assert "FAIL R2:" in output, output[-3000:]
    assert "M1 OK" not in output, "失败路径不许输出通过字样"
    assert "M1 FAILED（1 处）" in output, output[-2000:]
    # 失败路径也要清理
    assert "临时目录已删除" in output, output[-1000:]


def test_no_acp_surface_in_the_acceptance_scripts() -> None:
    """A02-A6：验收脚本里不再有 ACP 时代的任何入口（静态守卫）。"""
    names = ("accept_m1.py", "accept_m2.py", "accept_m3.py", "accept_common.py", "accept_kernel.py")
    for name in names:
        source = (REPO_ROOT / "scripts" / name).read_text(encoding="utf-8")
        for token in (
            "OPENCODE_CONFIG_CONTENT",
            "POSTEL_ACP_COMMAND",
            "integration_id='deepseek'",
            "src.backup",
            'shutil.which("opencode")',
            "deepseek-flash",
        ):
            assert token not in source, f"{name} 里还有 ACP 时代的痕迹：{token}"
    # 离线脚本必须显式去掉真实凭据（这是「零凭据」的机械证据）
    common = (REPO_ROOT / "scripts" / "accept_common.py").read_text(encoding="utf-8")
    for name in ("POSTEL_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
        assert name in common, f"accept_common.py 没有点名要移除的凭据变量：{name}"
    assert "env.pop(name, None)" in common, "accept_common.py 没有真的把凭据从子进程环境里去掉"
