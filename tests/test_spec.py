"""`scripts/spec.py`（C12 的规格 harness）的契约测试。

它守两条纪律，两条都必须用真文件、真子进程证明：

1. `new` 生成的骨架**含必备章节**（决策表 / 验收→测试 / 边界矩阵 / red-before / evidence 块），
   且拒绝已存在的 ID（同 ID 两份规格会让 `render` 不知道写哪个）；
2. `render` **只动 markers 之间**，同一个树连跑两次逐字节相同；registry 不存在时如实写
   `no registry`，不编 digest；反向注入条数从 `tests/test_reverse_checks.py` 的 AST 读。

夹具是一棵最小仓库：一份带 markers 的规格 + 一个快 registry（`python -c 'print("7 passed")'`）
+ 一个真 git 仓库（两条提交，让 `git log` / `git diff --stat` 有东西可打印）。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SPEC = REPO_ROOT / "scripts" / "spec.py"
EVIDENCE = REPO_ROOT / "scripts" / "evidence.py"
BEGIN = "<!-- evidence:begin -->"
END = "<!-- evidence:end -->"

SPEC_BODY = """# X99 · a fixture slice

## 1. Symptom

（散文：不要被 render 动到）

## 2. Decisions

| # | decision |
|---|---|
| D1 | 一条决定 |

## 6. Evidence

<!-- evidence:begin -->
old pasted digest sha256:deadbeefdeadbeef · commands 1 · failed 0
<!-- evidence:end -->

## 7. Not done

- 手写的尾巴
"""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "user.name=t",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SPEC), "--root", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=180,
    )


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write(root / "scripts" / "evidence.py", EVIDENCE.read_text(encoding="utf-8"))
    _write(
        root / "scripts" / "evidence" / "x99.toml",
        'slice = "X99"\ntitle = "fixture"\nspec = "docs/design/issues/X99-a-fixture-slice.md"\n\n'
        "[[command]]\n"
        'id = "demo"\n'
        'argv = ["uv", "run", "python", "-c", "print(\'7 passed in 0.10s\')"]\n',
    )
    _write(
        root / "tests" / "test_reverse_checks.py",
        "INJECTIONS: tuple[tuple[str, str], ...] = (\n"
        '    ("a", "b"),\n    ("c", "d"),\n    ("e", "f"),\n)\n',
    )
    _write(root / "docs" / "design" / "issues" / "X99-a-fixture-slice.md", SPEC_BODY)
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "fixture: base")
    _write(root / "docs" / "design" / "notes.md", "# a second file\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "fixture: the slice")
    return root


def _spec(root: Path) -> Path:
    return root / "docs" / "design" / "issues" / "X99-a-fixture-slice.md"


def test_new_scaffolds_the_mandatory_sections(tmp_path: Path) -> None:
    """骨架里必须有：决策表、验收→测试映射、边界矩阵、red-before、evidence 标记。"""
    root = tmp_path / "repo"
    _write(root / "docs" / "design" / "issues" / ".keep", "")
    created = _run(root, "new", "C99", "The Next Chore")
    assert created.returncode == 0, created.stdout + created.stderr
    path = root / "docs" / "design" / "issues" / "C99-the-next-chore.md"
    text = path.read_text(encoding="utf-8")
    assert "## 2. Decisions" in text
    assert "| option | why not |" in text
    assert "## 3. Acceptance → test mapping" in text
    assert "| # | Acceptance criterion | Test / command |" in text
    assert "## 4. Boundary matrix" in text
    assert "## 5. Red-before" in text
    assert BEGIN in text and END in text

    again = _run(root, "new", "C99", "The Next Chore")
    assert again.returncode == 1
    assert "已经存在" in again.stderr
    assert "C99-the-next-chore.md" in again.stderr


def test_new_needs_a_slug_for_a_non_ascii_title(tmp_path: Path) -> None:
    """中文标题出不了 ASCII slug：显式报错并给出 `--slug`，而不是造一个空文件名。"""
    root = tmp_path / "repo"
    _write(root / "docs" / "design" / "issues" / ".keep", "")
    result = _run(root, "new", "C98", "中文标题")
    assert result.returncode == 1
    assert "--slug" in result.stderr
    ok = _run(root, "new", "C98", "中文标题", "--slug", "zh-title")
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert (root / "docs" / "design" / "issues" / "C98-zh-title.md").is_file()


def test_render_is_idempotent_and_touches_only_the_block(tree: Path) -> None:
    """只填 markers 之间；两次渲染逐字节相同；散文与手写尾巴原样。"""
    path = _spec(tree)
    first = _run(tree, "render", "X99", "--base", "HEAD~1", "--head", "HEAD")
    assert first.returncode == 0, first.stdout + first.stderr
    rendered = path.read_text(encoding="utf-8")
    assert "（散文：不要被 render 动到）" in rendered
    assert "- 手写的尾巴" in rendered
    assert "deadbeef" not in rendered  # 旧的手抄 digest 被块替换
    assert "7 passed" in rendered  # 来自 evidence.py 的真实输出
    assert "digest sha256:" in rendered
    assert "fixture: the slice" in rendered  # git log
    assert "reverse-injection: 3 entries" in rendered

    second = _run(tree, "render", "X99", "--base", "HEAD~1", "--head", "HEAD")
    assert second.returncode == 0, second.stdout + second.stderr
    assert "没有变化" in second.stdout
    assert path.read_text(encoding="utf-8") == rendered

    block = rendered.split(BEGIN, 1)[1].split(END, 1)[0]
    assert block.count("```text") == 1


def test_render_states_a_missing_registry(tree: Path) -> None:
    """没有 registry 就如实写 `no registry`：绝不编一个 digest。"""
    (tree / "scripts" / "evidence" / "x99.toml").unlink()
    result = _run(tree, "render", "X99", "--base", "HEAD~1", "--head", "HEAD")
    assert result.returncode == 0, result.stdout + result.stderr
    block = _spec(tree).read_text(encoding="utf-8").split(BEGIN, 1)[1].split(END, 1)[0]
    assert "no registry: scripts/evidence/x99.toml" in block
    assert "digest sha256:" not in block


def test_render_reports_a_failing_evidence_command(tmp_path: Path) -> None:
    """证据命令失败：块照实写（含 FAIL/exit），进程退出 1——不假装绿。"""
    root = tmp_path / "repo"
    _write(root / "scripts" / "evidence.py", EVIDENCE.read_text(encoding="utf-8"))
    _write(
        root / "scripts" / "evidence" / "x97.toml",
        'slice = "X97"\ntitle = "broken"\nspec = "docs/design/issues/X97-x.md"\n\n'
        "[[command]]\n"
        'id = "boom"\n'
        'argv = ["uv", "run", "python", "-c", "import sys; print(\'1 failed\'); sys.exit(1)"]\n',
    )
    _write(
        root / "docs" / "design" / "issues" / "X97-x.md",
        "## 6. Evidence\n\n" + BEGIN + "\n" + END + "\n",
    )
    result = _run(root, "render", "X97")
    assert result.returncode == 1
    block = (root / "docs" / "design" / "issues" / "X97-x.md").read_text(encoding="utf-8")
    assert "evidence: exit 1" in block
    assert "digest sha256:" in block


def test_render_refuses_a_spec_without_markers(tmp_path: Path) -> None:
    """没有 markers 的规格不能被"顺便"改写成有 markers 的：那是结构改动，要人来做。"""
    root = tmp_path / "repo"
    _write(root / "docs" / "design" / "issues" / "X96-x.md", "# X96\n\n没有标记。\n")
    result = _run(root, "render", "X96")
    assert result.returncode == 1
    assert "evidence 标记不对" in result.stderr
    assert "没有标记。" in (root / "docs" / "design" / "issues" / "X96-x.md").read_text(
        encoding="utf-8"
    )


def test_render_check_reports_drift_without_writing(tree: Path) -> None:
    """`--check` 只报告：块过期时退出 1 且不写盘；块是最新时退出 0。"""
    path = _spec(tree)
    before = path.read_bytes()
    drift = _run(tree, "render", "X99", "--base", "HEAD~1", "--head", "HEAD", "--check")
    assert drift.returncode == 1
    assert "DRIFT" in drift.stdout
    assert path.read_bytes() == before

    assert _run(tree, "render", "X99", "--base", "HEAD~1", "--head", "HEAD").returncode == 0
    clean = _run(tree, "render", "X99", "--base", "HEAD~1", "--head", "HEAD", "--check")
    assert clean.returncode == 0, clean.stdout + clean.stderr
