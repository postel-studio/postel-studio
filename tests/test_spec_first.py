"""09 §1.1 的机械守卫：分支第一个 commit 必须是规格（S20 返工补的锁）。

用**合成仓库**测，不依赖本仓库的历史：CI 里 shallow clone / merge commit 的形态
不可控，而守卫本身的判定必须可复现（06-pitfalls T23 的同一条纪律）。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
GUARD = REPO_ROOT / "scripts" / "check-spec-first.py"


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _make_repo(tmp_path: Path, first_subject: str, first_file: str) -> tuple[Path, str]:
    repo = tmp_path / "slice"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "guard@example.invalid")
    _git(repo, "config", "user.name", "spec-first guard")
    (repo / "seed.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "seed.txt")
    _git(repo, "commit", "-q", "-m", "chore: base")
    base = _git(repo, "rev-parse", "HEAD")
    target = repo / first_file
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# spec\n", encoding="utf-8")
    _git(repo, "add", first_file)
    _git(repo, "commit", "-q", "-m", first_subject)
    (repo / "code.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "add", "code.py")
    _git(repo, "commit", "-q", "-m", "feat(s21): implement")
    return repo, base


def _run_guard(repo: Path, base: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GUARD), "--base", base, "--repo", str(repo)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_guard_passes_when_the_first_commit_is_the_spec(tmp_path: Path) -> None:
    repo, base = _make_repo(
        tmp_path, "docs(s21): acceptance contract", "docs/design/issues/S21-demo.md"
    )
    result = _run_guard(repo, base)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "spec-first OK" in result.stdout


def test_guard_catches_the_s20_shape(tmp_path: Path) -> None:
    """S20 的真实形状：第一个是 chore(release)，规格落在第 6 个 commit。"""
    repo, base = _make_repo(tmp_path, "chore(release): bump to 0.2.0", "pyproject.toml")
    spec = repo / "docs/design/issues/S20-m3-acceptance-release.md"
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text("# later spec\n", encoding="utf-8")
    _git(repo, "add", "docs/design/issues/S20-m3-acceptance-release.md")
    _git(repo, "commit", "-q", "-m", "docs(s20): acceptance contract, codemap")
    result = _run_guard(repo, base)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "09 §1.1" in result.stdout
    assert "chore(release): bump to 0.2.0" in result.stdout


def test_guard_needs_a_spec_file_not_just_a_subject(tmp_path: Path) -> None:
    """光把 commit 标题写成 docs(sN) 不算：第一个 commit 还得真的落规格文件。"""
    repo, base = _make_repo(tmp_path, "docs(s21): contract", "README.md")
    result = _run_guard(repo, base)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "spec files in first commit: none" in result.stdout
