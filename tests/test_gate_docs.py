"""S4.5 · 文档门禁（`scripts/gate-docs.py`）的**反向验证**。

为什么这个文件是必需的（06-pitfalls T23 的同一纪律）：门禁的价值不是「它会失败」，
而是「它在**该失败的那种错**上失败」。所以每条用例都：

1. 在临时目录里搭一棵**最小合法**的文档树（基线能过）；
2. 只注入**一类**缺陷；
3. 断言退出码是 1 **且** 输出里出现该类缺陷的判定词。

只断言「非零退出」会放过「因为 A 挂了所以 B 也挂了」的假通过（S3.5 T32 的教训）。
最后一条用例守「真实仓库现在是干净的」——否则门禁一加进来就是红的。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GATE = REPO_ROOT / "scripts" / "gate-docs.py"

# 最小页面骨架：门禁靠 `id="…"` 判断「这是页面」而不是随便一个 py 文件
ASSETS = """INDEX_HTML = '''<section id="repos"><ul id="repo-list"></ul></section>'''

def script() -> str:
    return 'document.getElementById("repos")'
"""

MODULE_INDEX = "| L0 | [x](x.md) | `src/x.py` | 3 |\n"


def _run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(GATE), "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """一棵**能通过**的最小文档树：两页 md（含链接 + 锚点 + 行号引用 + 行数表 + 页面 id）。

    `src/x.py` 的三行是刻意造的形状：**第 1 行有符号、第 2 行是空行、第 3 行只有一个 `}`**——
    内联行号检查的三类"必须变红"的落点都靠它（见下面的用例）。
    """
    root = tmp_path / "repo"
    _write(root / "src" / "x.py", "MAX_THING: Final = 1\n\n}\n")
    _write(root / "src" / "postel_studio" / "web" / "assets.py", ASSETS)
    _write(root / "docs" / "codemap" / "03-modules" / "README.md", MODULE_INDEX)
    _write(
        root / "docs" / "codemap" / "03-modules" / "x.md",
        "# 模块页\n\n## 符号表（`x.py`）\n\n| 符号 | 行 | 做什么 |\n|---|---|---|\n"
        "| `MAX_THING` | 1 | 测试 |\n",
    )
    _write(root / "docs" / "b.md", "# 目标页\n\n## 第一节\n\n内容\n")
    _write(
        root / "docs" / "a.md",
        "# 甲\n\n[去乙](b.md#第一节) · [精确行](b.md#L3) · [整文件](b.md)\n"
        "\n行内引用 `x.py:1`。\n"
        "\n| 常量 | 值 | 位置 |\n|---|---|---|\n| `MAX_THING` | 1 | `x.py:1` | 测试 |\n",
    )
    return root


def test_baseline_passes(tree: Path) -> None:
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "文档门禁通过" in result.stdout


def test_broken_relative_link_is_reported(tree: Path) -> None:
    """S3.5 真事故：`../../design/` 写成 `../design/`（少一级）→ 链接 404。"""
    _write(tree / "docs" / "a.md", "# 甲\n\n[断链](missing.md)\n")
    result = _run(tree)
    assert result.returncode == 1
    assert "不存在的文件" in result.stdout, result.stdout
    assert "missing.md" in result.stdout


def test_missing_anchor_is_reported(tree: Path) -> None:
    _write(tree / "docs" / "a.md", "# 甲\n\n[错锚点](b.md#不存在的标题)\n")
    result = _run(tree)
    assert result.returncode == 1
    assert "锚点" in result.stdout, result.stdout


def test_out_of_range_line_reference_is_reported(tree: Path) -> None:
    """`b.md` 只有 4 行，引用 `#L40` 必须变红。"""
    _write(tree / "docs" / "a.md", "# 甲\n\n[行号越界](b.md#L40)\n")
    result = _run(tree)
    assert result.returncode == 1
    assert "行号越界" in result.stdout, result.stdout


def test_in_range_line_reference_passes(tree: Path) -> None:
    _write(tree / "docs" / "a.md", "# 甲\n\n[第 3 行](b.md#L3) · [2 到 4 行](b.md#L2-L4)\n")
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr


def test_stale_module_line_count_is_reported(tree: Path) -> None:
    """S4 真事故：模块索引表的手工行数会过期。表里写 99，实际 3 行。"""
    _write(
        tree / "docs" / "codemap" / "03-modules" / "README.md",
        "| L0 | [x](x.md) | `src/x.py` | 99 |\n",
    )
    result = _run(tree)
    assert result.returncode == 1
    assert "行数过期" in result.stdout, result.stdout
    assert "99" in result.stdout


def test_js_referencing_unknown_id_is_reported(tree: Path) -> None:
    """页面改 id 不报错、只在浏览器里静默拿到 null——门禁必须拦住。"""
    _write(
        tree / "src" / "postel_studio" / "web" / "assets.py",
        ASSETS.replace('getElementById("repos")', 'getElementById("repos-typo")'),
    )
    result = _run(tree)
    assert result.returncode == 1
    assert "JS 取不到这个 id" in result.stdout, result.stdout
    assert "repos-typo" in result.stdout


def test_css_hex_colour_is_not_treated_as_id(tree: Path) -> None:
    """假阳性守卫：`#d29922` 是颜色不是 id（S4 审计时我自己的脚本就在这里误报过）。"""
    _write(
        tree / "src" / "postel_studio" / "web" / "assets.py",
        ASSETS.replace(
            '<section id="repos">',
            '<section id="repos" style="color:#d29922">',
        ),
    )
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr


def test_inline_code_is_not_treated_as_a_link(tree: Path) -> None:
    """文档里常把「链接长什么样」连同行内代码写进例子：那**不是**链接，不许误报。

    误报比漏报更危险——被误报烦到的人会绕过门禁（S4.5 自测时就真踩过这一条）。
    """
    _write(tree / "docs" / "a.md", "# 甲\n\n写成 `[示例](missing.md)` 这样即可\n")
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr


def test_fenced_code_block_is_not_scanned(tree: Path) -> None:
    """围栏代码块里的伪链接同样不算（命令示例、diff 片段里全是这种东西）。"""
    _write(
        tree / "docs" / "a.md",
        "# 甲\n\n```bash\ncurl [x](missing.md)\n```\n\n[真链接](b.md)\n",
    )
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr


def test_external_links_are_ignored(tree: Path) -> None:
    """网络不该进门禁：外链一律跳过（断网时门禁也必须能过）。"""
    _write(tree / "docs" / "a.md", "# 甲\n\n[外部](https://example.invalid/不存在)\n")
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr


def test_missing_assets_file_is_reported(tree: Path) -> None:
    """页面资产消失必须报，而不是静默跳过这一项检查。"""
    (tree / "src" / "postel_studio" / "web" / "assets.py").unlink()
    result = _run(tree)
    assert result.returncode == 1
    assert "页面资产文件不存在" in result.stdout, result.stdout


def test_root_without_docs_is_usage_error(tmp_path: Path) -> None:
    result = _run(tmp_path)
    assert result.returncode == 2
    assert "docs" in result.stderr


def test_inline_ref_to_missing_file_is_reported(tree: Path) -> None:
    """#35 同类：正文里的 `file.py:NNN` 指向不存在的文件必须变红（此前完全无人校验）。"""
    _write(tree / "docs" / "a.md", "# 甲\n\n行内引用 `nope.py:1`。\n")
    result = _run(tree)
    assert result.returncode == 1
    assert "内联引用指向不存在的文件" in result.stdout, result.stdout
    assert "nope.py" in result.stdout


def test_inline_ref_out_of_range_is_reported(tree: Path) -> None:
    """`x.py` 只有 3 行，`x.py:99` 必须变红（和 markdown 链接的 `#L99` 同一类漂移）。"""
    _write(tree / "docs" / "a.md", "# 甲\n\n行内引用 `x.py:99`。\n")
    result = _run(tree)
    assert result.returncode == 1
    assert "内联行号越界" in result.stdout, result.stdout


def test_inline_ref_to_blank_line_is_reported(tree: Path) -> None:
    """真事故（#35 T42）：行号漂到空行上，读者按它翻到一片空白。"""
    _write(tree / "docs" / "a.md", "# 甲\n\n行内引用 `x.py:2`。\n")
    result = _run(tree)
    assert result.returncode == 1
    assert "内联行号指向空行" in result.stdout, result.stdout


def test_inline_ref_to_punctuation_line_is_reported(tree: Path) -> None:
    """真事故（#35 T43）：行号漂到一个 `}` 上——有内容、但不是一段可引用的代码。"""
    _write(tree / "docs" / "a.md", "# 甲\n\n行内引用 `x.py:3`。\n")
    result = _run(tree)
    assert result.returncode == 1
    assert "内联行号指向标点行" in result.stdout, result.stdout


def test_inline_ref_range_allows_blank_and_punctuation_inside(tree: Path) -> None:
    """范围引用只校验边界：区间里出现空行 / 标点行是正常的（那是一段代码的形状）。"""
    _write(tree / "docs" / "a.md", "# 甲\n\n行内引用 `x.py:1-3`。\n")
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr


def test_ambiguous_inline_ref_is_skipped_not_reported(tree: Path) -> None:
    """同名多份（两个 `util.py`）= 解析歧义：跳过并计数，不报错——误报的门禁会被绕过。"""
    _write(tree / "src" / "postel_studio" / "a" / "util.py", "A = 1\n")
    _write(tree / "src" / "postel_studio" / "b" / "util.py", "B = 1\n")
    _write(tree / "docs" / "a.md", "# 甲\n\n行内引用 `util.py:1`。\n")
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "内联行号跳过 1" in result.stdout, result.stdout


def test_table_symbol_not_on_the_referenced_line_is_reported(tree: Path) -> None:
    """表格的「符号 ↔ 行号」关系是能机械校验的：写 `MAX_THING` 却指到没有它的行 → 红。"""
    _write(
        tree / "docs" / "a.md",
        "# 甲\n\n| 常量 | 值 | 位置 |\n|---|---|---|\n| `MAX_THING` | 1 | `x.py:2` | 测试 |\n",
    )
    result = _run(tree)
    assert result.returncode == 1
    assert "符号 `MAX_THING` 不在引用行上" in result.stdout, result.stdout


def test_inline_ref_inside_a_fenced_block_is_not_scanned(tree: Path) -> None:
    """围栏里的 `file.py:NNN` 是命令/示例的一部分，不是引用（误报会逼人绕过门禁）。"""
    _write(
        tree / "docs" / "a.md",
        "# 甲\n\n```text\n见 `x.py:99`\n```\n\n[去乙](b.md)\n",
    )
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr


def test_non_symbol_table_with_a_ref_is_not_checked(tree: Path) -> None:
    """首列不是「常量/符号」的表不校验符号↔行：那里的 `file.py:NNN` 不承诺"符号就在这一行"，
    硬判会误报，而误报的门禁会被绕过（见 test_inline_code_is_not_treated_as_a_link 的同一纪律）。"""
    _write(
        tree / "docs" / "a.md",
        "# 甲\n\n| 说明 | 值 | 位置 |\n|---|---|---|\n| `OTHER_NAME` | 1 | `x.py:1` |\n",
    )
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr


def test_module_symbol_table_drift_is_reported(tree: Path) -> None:
    """模块页的 `| 符号 | 行 |` 表（文件写在小节标题里）漂到别的行 → 红，并给出真实行。"""
    _write(
        tree / "docs" / "codemap" / "03-modules" / "x.md",
        "# 模块页\n\n## 符号表（`x.py`）\n\n| 符号 | 行 | 做什么 |\n|---|---|---|\n"
        "| `MAX_THING` | 2 | 测试 |\n",
    )
    result = _run(tree)
    assert result.returncode == 1
    assert "符号表行号不对" in result.stdout, result.stdout
    assert "实际在第 1 行" in result.stdout, result.stdout


def test_module_symbol_table_range_is_allowed(tree: Path) -> None:
    """`| 符号 | N-M |` 是代码块的形状：符号出现在区间内任意一行即可。"""
    _write(
        tree / "docs" / "codemap" / "03-modules" / "x.md",
        "# 模块页\n\n## 符号表（`x.py`）\n\n| 符号 | 行 | 做什么 |\n|---|---|---|\n"
        "| `MAX_THING` | 1-3 | 测试 |\n",
    )
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr


def test_module_symbol_table_without_a_file_heading_is_skipped(tree: Path) -> None:
    """标题没写 `.py` 就不知道是哪份源码：跳过并计数，不失败（误报的门禁会被绕过）。"""
    _write(
        tree / "docs" / "codemap" / "03-modules" / "x.md",
        "# 模块页\n\n| 符号 | 行 | 做什么 |\n|---|---|---|\n| `MAX_THING` | 99 | 测试 |\n",
    )
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "模块符号跳过 1" in result.stdout, result.stdout


def test_module_symbol_table_ambiguous_heading_is_skipped(tree: Path) -> None:
    """同名多份（两个 `util.py`）= 歧义：跳过，不猜。"""
    _write(tree / "src" / "postel_studio" / "a" / "util.py", "A = 1\n")
    _write(tree / "src" / "postel_studio" / "b" / "util.py", "B = 1\n")
    _write(
        tree / "docs" / "codemap" / "03-modules" / "x.md",
        "# 模块页\n\n## 符号表（`util.py`）\n\n| 符号 | 行 | 做什么 |\n|---|---|---|\n"
        "| `A` | 1 | 测试 |\n",
    )
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr


def test_real_repository_is_clean() -> None:
    """门禁加进 `check.sh` 的前提：**当前仓库本身**必须过（否则人人一开工就是红的）。"""
    result = _run(REPO_ROOT)
    assert result.returncode == 0, result.stdout + result.stderr


# ---------------------------------------------------------------------------
# C12：符号优先的引用（`path.py::symbol` / 展开形式 `path.py:NNN::symbol`）
# ---------------------------------------------------------------------------

ALPHA = '''"""alpha fixture module."""

MAX_FRAME: Final = 1024


class Alpha:
    """A class."""

    def render(self) -> str:
        return "rendered"
'''


def test_symbol_first_ref_resolves_through_the_ast(tree: Path) -> None:
    """`path.py::symbol` 不需要行号：符号存在就过，类方法也能解析。"""
    _write(tree / "src" / "postel_studio" / "alpha.py", ALPHA)
    _write(
        tree / "docs" / "c.md",
        "# 丙\n\n常量 `alpha.py::MAX_FRAME`，方法 `alpha.py::Alpha.render`。\n",
    )
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "符号引用 2" in result.stdout, result.stdout


def test_expanded_symbol_ref_with_a_wrong_line_is_reported(tree: Path) -> None:
    """展开形式里的数字必须是**定义行**（它是 `docfix refs --expand` 的输出，不是人写的）。"""
    _write(tree / "src" / "postel_studio" / "alpha.py", ALPHA)
    _write(tree / "docs" / "c.md", "# 丙\n\n方法 `alpha.py:99::Alpha.render`。\n")
    result = _run(tree)
    assert result.returncode == 1
    assert "展开形式的行号不是定义行" in result.stdout, result.stdout


def test_symbol_first_ref_that_does_not_resolve_is_skipped(tree: Path) -> None:
    """解析不了的跳过并计数：本仓库 `path.py::name` 也在当 pytest node id 用，硬报错会假阳性。"""
    _write(tree / "src" / "postel_studio" / "alpha.py", ALPHA)
    _write(tree / "docs" / "c.md", "# 丙\n\n`alpha.py::does_not_exist`\n")
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "符号引用跳过 1" in result.stdout, result.stdout


def test_symbol_first_ref_to_an_ambiguous_file_is_skipped(tree: Path) -> None:
    """同名多份 = 歧义：跳过（与内联行号引用同一条边界）。"""
    _write(tree / "src" / "postel_studio" / "a" / "util.py", "def go() -> None:\n    pass\n")
    _write(tree / "src" / "postel_studio" / "b" / "util.py", "def go() -> None:\n    pass\n")
    _write(tree / "docs" / "c.md", "# 丙\n\n`util.py::go`\n")
    result = _run(tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "符号引用跳过 1" in result.stdout, result.stdout
