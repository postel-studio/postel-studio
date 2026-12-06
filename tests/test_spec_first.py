"""09 §1.1 的机械守卫：分支第一个 commit 必须是规格（S20 返工补的锁）。

Wave 1 起切片前缀不再只有 `S`：R01（runtime）实测被旧正则判成违规，所以这里把
`R/G/D/V/U/Q` 前缀与大小写不敏感都钉成用例——守卫放宽后**仍要**在「第一个 commit 不是规格」
时失败，否则等于把锁拆了。

Wave 2 的 chore 切片（`C01`–`C08`）又踩了第三次同一形状：`docs(c05): …` +
`docs/design/issues/C05-*.md` 两个正则都不认，于是**每个 chore 分支**都被判违规（C01、C02、
C03、C04 各自在规格里记了一笔，C05 与 C07 又各记一次）。`C` 因此并进前缀集，并配一对用例：
真的第一个 commit 就落规格 → 过；`chore(c05):` 先、规格后补 → 仍然必须红。

用**合成仓库**测，不依赖本仓库的历史：CI 里 shallow clone / merge commit 的形态
不可控，而守卫本身的判定必须可复现（06-pitfalls T23 的同一条纪律）。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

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


# Wave 1 的六个前缀（doc 15 §7）：R runtime / G remote / D data-protocol / V repo-domain /
# U UI / Q quality。路径用仓库里的真实命名，subjects 用提交信息里的真实写法。
WAVE1_SLICES = (
    ("r01", "docs/design/issues/R01-runtime-contracts.md"),
    ("d01", "docs/design/issues/D01-schema-v8.md"),
    ("g01", "docs/design/issues/G01-prp-adapter.md"),
    ("v01", "docs/design/issues/V01-repo-domain.md"),
    ("u01", "docs/design/issues/U01-ui-parity.md"),
    ("q01", "docs/design/issues/Q01-quality-gate.md"),
)


@pytest.mark.parametrize(
    ("prefix", "spec_path"), WAVE1_SLICES, ids=[slice_name for slice_name, _ in WAVE1_SLICES]
)
def test_guard_passes_for_wave1_slice_names(tmp_path: Path, prefix: str, spec_path: str) -> None:
    """R01 实测的回归：`docs(r01):` + `R01-*.md` 必须过，而不是被旧正则判成违规。"""
    repo, base = _make_repo(tmp_path, f"docs({prefix}): acceptance contract", spec_path)
    result = _run_guard(repo, base)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "spec-first OK" in result.stdout


def test_guard_accepts_a_multi_character_slice_suffix(tmp_path: Path) -> None:
    """`U04s44` / `U04-S44` 也是真实切片名：尾巴不止一个字母（U04-S44 实测被误报过）。

    旧正则只允许 `[a-z]?`，于是这一刀的规格**是**第一个提交、门禁却说不是。误报的门禁
    会被绕过，所以这里钉住它：subject 与规格文件名两处都要放宽。
    """
    repo, base = _make_repo(
        tmp_path,
        "docs(u04s44): the Insights Forks subpage",
        "docs/design/issues/U04s44-forks.md",
    )
    result = _run_guard(repo, base)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "spec-first OK" in result.stdout


def test_guard_slice_prefixes_are_case_insensitive(tmp_path: Path) -> None:
    """文件用大写、subject 用大写也要过（同一份历史里两种写法都出现过）。"""
    repo, base = _make_repo(
        tmp_path, "docs(R01): acceptance contract", "docs/design/issues/R01-runtime-contracts.md"
    )
    result = _run_guard(repo, base)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "spec-first OK" in result.stdout


def test_wave1_guard_still_fails_when_the_first_commit_is_not_the_spec(tmp_path: Path) -> None:
    """放宽前缀不等于放宽判定：第一个 commit 是 chore(r01)、规格后补，仍然必须红。"""
    repo, base = _make_repo(tmp_path, "chore(r01): scaffold the slice", "pyproject.toml")
    spec = repo / "docs/design/issues/R01-runtime-contracts.md"
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text("# later spec\n", encoding="utf-8")
    _git(repo, "add", "docs/design/issues/R01-runtime-contracts.md")
    _git(repo, "commit", "-q", "-m", "docs(r01): acceptance contract")
    result = _run_guard(repo, base)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "09 §1.1" in result.stdout
    assert "chore(r01): scaffold the slice" in result.stdout


def test_wave1_subject_without_a_spec_file_still_fails(tmp_path: Path) -> None:
    """标题写成 docs(r01) 但第一个 commit 没落规格文件，同样不算（口径与 S 切片一致）。"""
    repo, base = _make_repo(tmp_path, "docs(r01): contract", "README.md")
    result = _run_guard(repo, base)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "spec files in first commit: none" in result.stdout


# Wave 2 的 chore 前缀（`C`）。路径用仓库里的真实命名，subjects 用提交信息里的真实写法：
# `docs(c05): spec …` 是 main 上真实存在的那个 commit（bffb0c2b1）的标题。
CHORE_SLICES = (
    ("c01", "docs/design/issues/C01-kernel-readiness-order.md"),
    ("c05", "docs/design/issues/C05-url-redaction.md"),
    ("c08", "docs/design/issues/C08-redaction-and-guard-hygiene.md"),
)


@pytest.mark.parametrize(
    ("prefix", "spec_path"), CHORE_SLICES, ids=[slice_name for slice_name, _ in CHORE_SLICES]
)
def test_guard_passes_for_a_chore_slice(tmp_path: Path, prefix: str, spec_path: str) -> None:
    """C01–C05 实测的回归：`docs(c05):` + `C05-*.md` 是规格，不能被判成违规。"""
    repo, base = _make_repo(tmp_path, f"docs({prefix}): spec for the chore", spec_path)
    result = _run_guard(repo, base)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "spec-first OK" in result.stdout


def test_guard_passes_for_a_chore_slice_with_a_plan_amendment_suffix(tmp_path: Path) -> None:
    """chore 切片同样可能被计划修正拆开（`C05a`），口径与 `D04a` 一致。"""
    repo, base = _make_repo(
        tmp_path,
        "docs(c05a): split the redaction chore",
        "docs/design/issues/C05a-url-redaction-split.md",
    )
    result = _run_guard(repo, base)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "spec-first OK" in result.stdout


def test_chore_guard_still_fails_when_the_first_commit_is_not_the_spec(tmp_path: Path) -> None:
    """放宽前缀不等于放宽判定：第一个 commit 是 `chore(c05):`、规格后补，仍然必须红。"""
    repo, base = _make_repo(tmp_path, "chore(c05): scaffold the slice", "pyproject.toml")
    spec = repo / "docs/design/issues/C05-url-redaction.md"
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text("# later spec\n", encoding="utf-8")
    _git(repo, "add", "docs/design/issues/C05-url-redaction.md")
    _git(repo, "commit", "-q", "-m", "docs(c05): spec, late")
    result = _run_guard(repo, base)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "09 §1.1" in result.stdout
    assert "chore(c05): scaffold the slice" in result.stdout


def test_chore_subject_without_a_spec_file_still_fails(tmp_path: Path) -> None:
    """标题写成 docs(c05) 但第一个 commit 没落规格文件，同样不算（与 S / wave-1 一致）。"""
    repo, base = _make_repo(tmp_path, "docs(c05): contract", "README.md")
    result = _run_guard(repo, base)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "spec files in first commit: none" in result.stdout


def test_guard_accepts_a_plan_amendment_suffix(tmp_path: Path) -> None:
    """D04a 实测：计划修正把切片拆成 `D04a`，规格仍必须是第一个 commit。

    旧正则只认 `[0-9]+`，于是 D04a 的规格提交（标题与路径都带 `a`）被判违规——守卫自己的漏洞。
    """
    repo, base = _make_repo(
        tmp_path,
        "docs(d04a): state normalization spec",
        "docs/design/issues/D04a-state-normalization.md",
    )
    result = _run_guard(repo, base)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "spec-first OK" in result.stdout


def test_amendment_suffix_still_fails_when_the_spec_is_not_first(tmp_path: Path) -> None:
    """放宽后缀不等于放宽判定：先 code、后补 D04a 规格，仍然必须红。"""
    repo, base = _make_repo(tmp_path, "feat(d04a): implementation first", "code.py")
    spec = repo / "docs/design/issues/D04a-state-normalization.md"
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text("# later spec\n", encoding="utf-8")
    _git(repo, "add", "docs/design/issues/D04a-state-normalization.md")
    _git(repo, "commit", "-q", "-m", "docs(d04a): spec, late")
    result = _run_guard(repo, base)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "09 §1.1" in result.stdout
    assert "feat(d04a): implementation first" in result.stdout
