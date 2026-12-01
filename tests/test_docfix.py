"""`scripts/docfix.py`（C12 的生成器）的契约测试。

这个脚本是**下一刀要依赖的基础设施**：它改写 197 条行内引用、105 行行数表、1,634 行符号表。
它不进 `src/`（不在覆盖率统计里），所以这里用真实子进程跑它，把四条契约钉死：

1. `seed` 在**数字还正确**的树上解析出全部锚点（符号 / 文本 / 跳过各有计数）；
2. `refs` **幂等**：未变的树上零改动，第二次跑也零改动；
3. 在引用的函数**上方插 40 行** → `refs` 把行号整体挪 40，`tables` 补上行数与符号行号，
   文档门禁**不靠手改**变绿（三份可推导事实缺一不可——这也是为什么 `refs` 单独跑不够）；
4. 被引用的符号**改名** → `refs` 大声失败，打印文档路径与符号，并且**一个文件都不写**。

跑的是真脚本、真临时树、真子进程，不 mock；`--root` 指向 `tmp_path` 里的最小仓库。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCFIX = REPO_ROOT / "scripts" / "docfix.py"
GATE = REPO_ROOT / "scripts" / "gate-docs.py"

ASSETS = """INDEX_HTML = '''<section id="repos"><ul id="repo-list"></ul></section>'''

def script() -> str:
    return 'document.getElementById("repos")'
"""

ALPHA = '''"""alpha fixture module."""

MAX_FRAME: Final = 1024


class Alpha:
    """A class."""

    def render(self) -> str:
        """Render."""
        text = "rendered"
        return text

    def other(self) -> str:
        return "other"


def helper(value: int) -> int:
    """Double."""
    total = value * 2
    return total
'''

ALPHA_MD = (
    "# 模块页\n\n## 符号表（`alpha.py`）\n\n"
    "| 符号 | 行 | 做什么 | 谁在用 |\n|---|---|---|---|\n"
    "| `MAX_FRAME` | 3 | 帧上限 | 别处 |\n"
    "| `Alpha` | 6 | 一个类 | 别处 |\n"
    "| `Alpha.render` | 9 | 渲染 | 页面 |\n"
    "| `helper` | 18 | 翻倍 | 别处 |\n"
)

PAGE = (
    "# 指南\n\n"
    "常量在 `alpha.py:3`，渲染在 `alpha.py:12`，翻倍在 `alpha.py:21`。\n\n"
    "符号优先：`alpha.py::Alpha.render`、`alpha.py::helper`。\n"
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(DOCFIX), "--root", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def _gate(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GATE), "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """一棵**能通过文档门禁**的最小仓库（与 `tests/test_gate_docs.py` 的夹具同形）。"""
    root = tmp_path / "repo"
    _write(root / "src" / "postel_studio" / "alpha.py", ALPHA)
    _write(root / "src" / "postel_studio" / "web" / "assets.py", ASSETS)
    _write(
        root / "docs" / "codemap" / "03-modules" / "README.md",
        "| 层 | 模块页 | 源文件 | 行数 | 一句话 |\n|---|---|---|---|---|\n"
        f"| L0 | [alpha](alpha.md) | `src/postel_studio/alpha.py` | {len(ALPHA.splitlines())}"
        " | 测试用 |\n",
    )
    _write(root / "docs" / "codemap" / "03-modules" / "alpha.md", ALPHA_MD)
    _write(root / "docs" / "guide" / "page.md", PAGE)
    _write(root / "scripts" / "gate-docs.py", GATE.read_text(encoding="utf-8"))
    assert _gate(root).returncode == 0, _gate(root).stdout + _gate(root).stderr
    return root


def _sidecar(root: Path) -> dict[str, object]:
    data: object = json.loads(
        (root / "docs" / "codemap" / ".refs.json").read_text(encoding="utf-8")
    )
    assert isinstance(data, dict)
    return data


def test_seed_resolves_every_ref_in_a_fixture_tree(tree: Path) -> None:
    """`seed` 在数字正确的树上把每条引用的锚点记下来（符号 / 文本各有计数）。"""
    result = _run(tree, "seed")
    assert result.returncode == 0, result.stdout + result.stderr
    entries = _sidecar(tree)["entries"]
    assert isinstance(entries, list)
    assert len(entries) == 3  # 三条纯行号引用；`::` 的两种写法不需要 sidecar
    kinds = {entry["kind"] for entry in entries}
    assert "enclosing" in kinds
    assert all(entry["target"] == "src/postel_studio/alpha.py" for entry in entries)
    first = next(entry for entry in entries if entry["ref"] == "`alpha.py:12`")
    assert first["symbol"] == "Alpha"
    assert first["offset"] == 6  # 第 12 行相对 class Alpha（第 6 行）的偏移


def test_refs_is_a_no_op_on_an_unchanged_tree(tree: Path) -> None:
    """幂等：`seed` 之后 `refs` 零改动，再跑一次还是零改动（逐字节）。"""
    assert _run(tree, "seed").returncode == 0
    page = tree / "docs" / "guide" / "page.md"
    before = page.read_bytes()
    first = _run(tree, "refs")
    assert first.returncode == 0, first.stdout + first.stderr
    assert "没有漂移" in first.stdout
    assert page.read_bytes() == before
    second = _run(tree, "refs")
    assert second.returncode == 0
    assert page.read_bytes() == before


def test_refs_recovers_from_a_forty_line_insertion(tree: Path) -> None:
    """被引用函数上方插 40 行 → `refs` + `tables` 修好，门禁绿，**没有手改**。"""
    assert _run(tree, "seed").returncode == 0
    alpha = tree / "src" / "postel_studio" / "alpha.py"
    lines = alpha.read_text(encoding="utf-8").splitlines(keepends=True)
    alpha.write_text("".join(["# C12: injected padding\n"] * 40 + lines), encoding="utf-8")
    page = tree / "docs" / "guide" / "page.md"

    # 门禁先红：行号、行数、符号表三类可推导事实同时过期
    broken = _gate(tree)
    assert broken.returncode == 1
    assert "内联行号" in broken.stdout or "行数过期" in broken.stdout

    moved = _run(tree, "refs")
    assert moved.returncode == 0, moved.stdout + moved.stderr
    text = page.read_text(encoding="utf-8")
    assert "`alpha.py:52`" in text  # 12 + 40
    assert "`alpha.py:61`" in text  # 21 + 40
    assert "`alpha.py:43`" in text  # 3 + 40

    # refs 只修行号；行数与符号表由 tables 负责（这正是「生成器有两半」的意思）
    assert _gate(tree).returncode == 1
    regenerated = _run(tree, "tables")
    assert regenerated.returncode == 0, regenerated.stdout + regenerated.stderr
    green = _gate(tree)
    assert green.returncode == 0, green.stdout + green.stderr


def test_refs_fails_loudly_when_the_symbol_is_renamed(tree: Path) -> None:
    """符号改名 → `refs` 退出 1，点名文档与符号，并且**一个文件都不写**。"""
    assert _run(tree, "seed").returncode == 0
    alpha = tree / "src" / "postel_studio" / "alpha.py"
    alpha.write_text(alpha.read_text(encoding="utf-8").replace("class Alpha:", "class Beta:"))
    page = tree / "docs" / "guide" / "page.md"
    before = page.read_bytes()

    result = _run(tree, "refs")
    assert result.returncode == 1
    assert "Alpha" in result.stderr
    assert "docs/guide/page.md" in result.stderr
    assert page.read_bytes() == before  # 失败时一行都没写


def test_refs_expands_symbol_first_refs(tree: Path) -> None:
    """`refs --expand` 把 `path.py::symbol` 变成带定义行的形式；数字是输出，不是人写的。"""
    assert _run(tree, "seed").returncode == 0
    expanded = _run(tree, "refs", "--expand")
    assert expanded.returncode == 0, expanded.stdout + expanded.stderr
    text = (tree / "docs" / "guide" / "page.md").read_text(encoding="utf-8")
    assert "`alpha.py:9::Alpha.render`" in text
    assert "`alpha.py:18::helper`" in text
    # 展开之后门禁仍然绿（数字必须等于定义行）
    green = _gate(tree)
    assert green.returncode == 0, green.stdout + green.stderr


def test_tables_rewrites_only_the_line_cells(tree: Path) -> None:
    """`tables` 只改行号列与行序；「做什么 / 谁在用」一格不动。"""
    page = tree / "docs" / "codemap" / "03-modules" / "alpha.md"
    stale = ALPHA_MD.replace("| `Alpha.render` | 9 |", "| `Alpha.render` | 90 |")
    page.write_text(stale, encoding="utf-8")
    index = tree / "docs" / "codemap" / "03-modules" / "README.md"
    index.write_text(index.read_text(encoding="utf-8").replace("| 21 |", "| 99 |"))

    result = _run(tree, "tables")
    assert result.returncode == 0, result.stdout + result.stderr
    text = page.read_text(encoding="utf-8")
    assert "| `Alpha.render` | 9 | 渲染 | 页面 |" in text
    assert "| `MAX_FRAME` | 3 | 帧上限 | 别处 |" in text
    assert "| 21 |" in index.read_text(encoding="utf-8")
    assert "99" not in index.read_text(encoding="utf-8")


def test_tables_is_idempotent(tree: Path) -> None:
    """第二遍逐字节相同（行号与行序都稳定）。"""
    page = tree / "docs" / "codemap" / "03-modules" / "alpha.md"
    page.write_text(ALPHA_MD.replace("| `helper` | 18 |", "| `helper` | 99 |"), encoding="utf-8")
    assert _run(tree, "tables").returncode == 0
    first = (
        page.read_text(encoding="utf-8"),
        (tree / "docs" / "codemap" / "03-modules" / "README.md").read_text(encoding="utf-8"),
    )
    second_run = _run(tree, "tables")
    assert second_run.returncode == 0
    assert "0 个文档更新" in second_run.stdout
    assert (
        page.read_text(encoding="utf-8"),
        (tree / "docs" / "codemap" / "03-modules" / "README.md").read_text(encoding="utf-8"),
    ) == first


def test_check_delegates_to_the_docs_gate(tree: Path) -> None:
    """`docfix check` 就是 gate-docs.py 的别名（唯一校验路径，不养第二个门禁）。"""
    clean = _run(tree, "check")
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert "文档门禁通过" in clean.stdout

    _write(tree / "docs" / "guide" / "page.md", PAGE + "\n[坏链](missing.md)\n")
    broken = _run(tree, "check")
    assert broken.returncode == 1
    assert "链接指向不存在的文件" in broken.stdout


def test_seed_refuses_a_tree_whose_gate_is_red(tmp_path: Path) -> None:
    """`seed` 的前提是「今天的数字是对的」：行号越界时拒绝写入 sidecar（否则映射是错的）。"""
    root = tmp_path / "repo"
    _write(root / "src" / "postel_studio" / "alpha.py", ALPHA)
    _write(root / "docs" / "guide" / "page.md", "越界引用 `alpha.py:9999`。\n")
    result = _run(root, "seed")
    assert result.returncode == 1
    assert "行号越界" in result.stderr
    assert not (root / "docs" / "codemap" / ".refs.json").exists()
