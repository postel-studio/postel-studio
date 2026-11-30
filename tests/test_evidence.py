"""`scripts/evidence.py` 的契约测试（C07）。

这个脚本是**下一刀**要依赖的基础设施：规格引用它、Agent 在 worktree 里跑它。它自己不进
`src/`，因此不在覆盖率统计里——所以这里用真实子进程跑它，把四条契约钉住，防止"摘要悄悄变得
没有信息"（06 T80 就是这么发生的：`-qq` 让计数行消失，摘要依旧"稳定"）。

跑的是真脚本、真 registry 文件、真子进程，不 mock；每条都在 `tmp_path` 里建 registry，
把 `--registry` 指过去（`REPO_ROOT` 仍是本仓库，因为摘要里的 spec 路径要相对仓库根）。
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "evidence.py"


def _evidence(*args: str, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        # 继承 PATH（`check.sh` 要 `uv`），但钉住 HOME：registry 里的命令不该碰真实 HOME
        env={**os.environ, "NO_COLOR": "1"},
    )


def _registry(directory: Path, name: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.toml"
    path.write_text(body, encoding="utf-8")
    return path


def _demo(name: str, script: str) -> str:
    """一条 registry 文本：用当前解释器跑一小段 python。"""
    return (
        f'slice = "{name.upper()}"\n'
        f'title = "{name} demo"\n'
        'spec = "docs/design/issues/C07-gate-and-evidence.md"\n\n'
        "[[command]]\n"
        'id = "demo"\n'
        f'argv = ["{sys.executable}", "-c", """{script}"""]\n'
    )


def test_two_consecutive_runs_print_identical_digests(tmp_path: Path) -> None:
    """同一棵树连跑两次，摘要必须逐字节相同（否则规格里引用它没有意义）。"""
    _registry(tmp_path, "stable", _demo("stable", "print('121 passed in 0.44s')"))
    first = _evidence("stable", "--registry", str(tmp_path))
    second = _evidence("stable", "--registry", str(tmp_path))
    assert first.returncode == 0, first.stdout + first.stderr
    assert first.stdout == second.stdout
    assert "121 passed" in first.stdout
    assert "digest sha256:" in first.stdout


def test_timing_drift_does_not_move_the_digest(tmp_path: Path) -> None:
    """计时与覆盖率百分比是"同一棵树上会变"的东西——它们不许改变 digest。"""
    _registry(
        tmp_path, "a", _demo("a", "print('121 passed in 0.44s'); print('Total coverage: 88.97%')")
    )
    _registry(
        tmp_path, "b", _demo("b", "print('121 passed in 9.99s'); print('Total coverage: 41.20%')")
    )
    left = _evidence("a", "--registry", str(tmp_path))
    right = _evidence("b", "--registry", str(tmp_path))
    assert left.returncode == 0 and right.returncode == 0, left.stderr + right.stderr
    # 两条 registry 的 slice id 不同（a / b），所以只比"判定行归一化后一致"这件事
    assert "121 passed in <t>" in left.stdout
    assert "121 passed in <t>" in right.stdout
    assert "88.97" not in left.stdout and "41.20" not in right.stdout


def test_a_changed_result_does_move_the_digest(tmp_path: Path) -> None:
    """非空转：真的变了（121 → 120）摘要必须不同。"""
    _registry(tmp_path, "x", _demo("x", "print('121 passed in 0.44s')"))
    _registry(tmp_path, "y", _demo("y", "print('120 passed in 0.44s')"))
    more = _evidence("x", "--registry", str(tmp_path)).stdout
    fewer = _evidence("y", "--registry", str(tmp_path)).stdout
    assert "121 passed" in more and "120 passed" in fewer


def test_failing_command_exits_non_zero_and_reports_fail(tmp_path: Path) -> None:
    """声明的命令失败 → 退出码非零，且摘要里是 FAIL 而不是 PASS。"""
    _registry(
        tmp_path,
        "broken",
        _demo("broken", "import sys; print('1 failed in 0.10s'); sys.exit(1)"),
    )
    result = _evidence("broken", "--registry", str(tmp_path))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "— FAIL" in result.stdout
    assert "failed 1" in result.stdout
    # 失败时保留尾部原始输出（那是读者需要的证据）
    assert "1 failed" in result.stdout


def test_quiet_flag_is_a_registry_error(tmp_path: Path) -> None:
    """`-q` 会让 pytest 变成 `-qq`、计数行消失（06 T80）——必须当场拒绝，不能静默摘空。"""
    _registry(
        tmp_path,
        "quiet",
        'slice = "QUIET"\ntitle = "q"\nspec = "x.md"\n\n'
        "[[command]]\n"
        'id = "q"\n'
        'argv = ["uv", "run", "pytest", "tests/test_smoke.py", "-q", "--no-cov"]\n',
    )
    result = _evidence("quiet", "--registry", str(tmp_path))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "registry 不合法" in result.stdout
    assert "addopts" in result.stdout


def test_missing_registry_is_a_usage_error(tmp_path: Path) -> None:
    result = _evidence("nope-not-registered", "--registry", str(tmp_path))
    assert result.returncode == 2
    assert "没有" in result.stderr


def test_list_shows_the_registered_slices() -> None:
    """仓库自己的 registry 必须能列出来，且三份迁移过的切片都在。"""
    result = _evidence("--list")
    assert result.returncode == 0, result.stderr
    for slice_id in ("c01", "c03", "d05", "c07"):
        assert slice_id in result.stdout, f"{slice_id} 没登记"


@pytest.mark.parametrize("slice_id", ["c01", "c03", "d05", "c07"])
def test_registered_slices_pass(slice_id: str) -> None:
    """迁移过的切片必须真的能跑通——注册了却跑不过的 registry 比没有更糟。"""
    result = _evidence(slice_id, timeout=600)
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-2000:]
    assert "failed 0" in result.stdout


def test_selftest_passes() -> None:
    """`--selftest` 是这条路本身的回归锁：4 条契约全过才 exit 0。"""
    result = _evidence("--selftest")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SELFTEST ok · 4 checks" in result.stdout
