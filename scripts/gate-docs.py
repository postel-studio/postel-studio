#!/usr/bin/env python3
"""文档门禁：相对链接、锚点、行号引用、模块行数表、模块符号表、页面 id 一致性。

**为什么需要它**（S4.5 引入）：这些错误**不会**让 ruff / mypy / pytest 变红，只能靠人眼发现，
而它们每一刀都在发生：

| 真实事故 | 后果 |
|---|---|
| S3.5：codemap 里 `../../design/` 应为 `../design/`（同一种错出现 2 次） | 链接点开是 404 |
| S3.5：`docs/design/issues/` 里少一级 `../` | 同上（S4 审计才扫出来） |
| S4：一次改 226 行 → 5 个模块页与能力表的 `:行号` 全漂 | 读者按行号翻到错的地方 |
| S4：`03-modules/README.md` 的行数表要手工维护 | 过期后"地图在撒谎" |
| 页面：HTML `id` 与 JS `getElementById("…")` 是字符串耦合 | 改 id 不报错，浏览器静默 `null` |
| #35：行内 `file.py:NNN` 无人校验 | 漂到空行 / 一个 `}` 上，读者按它翻页（新检查） |
| C12：行内行号不证明「是那一行」 | 修好 76 条、剩 1 条照样绿 → 加符号优先引用（新） |

**刻意不检查的东西**（避免门禁变成伪精确）：

- 文字内容对不对（06-pitfalls U8：内容质量没有机械判据，靠 review）；
- 行内引用的**语义**：`a.py:NNN` 落在非空、非标点的真实行上就算过；"这一行是不是你真正
  想引的那段代码"仍靠 review（能机械校验的只有两种关系：表格里「符号 ↔ 行」，以及模块页
  符号表里「符号出现在该行」——后者不区分「定义」与「引用」）；
- 跨仓库外链是否可达（网络不该进门禁）；
- **符号优先引用的"意图"**：`path.py::symbol` / `path.py:NNN::symbol` 能解析的必须落在真实
  定义上（展开形式还要求数字**就是**定义行）；解析不了的**跳过并计数**、不失败——本仓库文档里
  `path.py::name` 早就在当 pytest node id 与方法名用，把它们当硬错误会让门禁误报，而误报的门禁
  会被绕过（与「同名多份跳过」同一条边界）。

用法：

    python scripts/gate-docs.py              # 检查整个仓库
    python scripts/gate-docs.py --root DIR   # 检查指定根目录（测试用）

退出码：0 = 通过；1 = 有问题（逐条打印 `FAIL <文件>:<行> → <原因>`）；2 = 用法错误 / 根目录不对。
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from pathlib import Path

# 相对链接 / 锚点 / 行号
LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)")
HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
LINE_REF = re.compile(r"L(\d+)(?:-L(\d+))?")
# 行内代码里的「文件:行号」引用（正文与表格单元格里都有，见 #35）
INLINE_REF = re.compile(r"`([A-Za-z0-9_./-]+\.(?:py|sh|mjs|ts|tsx)):(\d+)(?:-(\d+))?`")
# 符号优先的引用（C12）：`path.py::symbol`，或生成的展开形式 `path.py:NNN::symbol`。
# 与 pytest node id（`tests/test_x.py::test_y`）同形是**有意的**：两者都是「文件里的一个符号」，
# 能解析的按符号校验，解析不了的跳过（见 docstring 的「刻意不检查的东西」）。
SYMBOL_REF = re.compile(
    r"`([A-Za-z0-9_./-]+\.(?:py|sh|mjs|ts|tsx))(?::(\d+)(?:-(\d+))?)?::"
    r"([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)`"
)
# 表格首列的符号名：`run_git(...)` 这种带参数的也认（括号里的内容不参与匹配）
SYMBOL_CELL = re.compile(r"^`([A-Za-z_][A-Za-z0-9_]*)(?:\([^`]*\))?`$")
# 只由标点组成的行（`}` / `""",` / `);`）——指向它的行号引用只可能是漂移
PUNCT_ONLY = re.compile(r"^[^\w]*$")
PUNCT_LINE_MAX = 6
# 模块页（03-modules）的符号表：`| 符号 | 行 | … |`，文件写在页内的小节标题里
MODULES_DIR = Path("docs/codemap/03-modules")
SYMBOL_TABLE_HEADER = "符号"
LINE_CELL = re.compile(r"^(\d+)(?:-(\d+))?$")
HEADING_PY_BACKTICKS = re.compile(r"`([A-Za-z0-9_./-]+\.py)`")
HEADING_PY_TOKEN = re.compile(r"([A-Za-z0-9_./-]+\.py)")
IDENT_PART = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# 模块索引表的行：| L0 | [gitops](gitops.md) | `src/postel_studio/gitops/repo.py` | 197 | … |
MODULE_ROW = re.compile(
    r"^\|\s*L\d\s*\|\s*\[[^\]]+\]\(([^)]+)\)\s*\|\s*`([^`]+)`\s*\|\s*(\d+)\s*\|"
)
# HTML 里的 id
HTML_ID = re.compile(r'id="([A-Za-z][\w-]*)"')
# 内联 JS 的 getElementById
JS_ID = re.compile(r'getElementById\("([\w-]+)"\)')
# CSS 的 #id 选择器（纯 hex 色值单独过滤）
CSS_ID = re.compile(r"(?<![\w&])#([A-Za-z][\w-]*)")

MODULE_INDEX = Path("docs/codemap/03-modules/README.md")
# C13：页面从单个 `assets.py` 按截面拆成 `web/assets/` 包（`sections.py` 拼回同一个
# 字符串）。id 一致性要跨**整页**校验，所以把包内各模块的源码按文件名顺序拼起来再扫，
# 与 `INDEX_HTML` 的内容无关——这里要的是 HTML/JS/CSS 三份标记的集合。
ASSETS = Path("src/postel_studio/web/assets")
ROOT_MARKDOWN = ("README.md", "README.zh.md", "CONTRIBUTING.md")
SKIP_PREFIXES = ("http://", "https://", "mailto:")


class Report:
    """收集 FAIL 并按文件排序打印（顺序稳定，diff 友好）。"""

    def __init__(self) -> None:
        self.problems: list[str] = []
        self.checked: dict[str, int] = {}

    def fail(self, where: str, reason: str) -> None:
        self.problems.append(f"FAIL {where} → {reason}")

    def count(self, kind: str) -> None:
        self.checked[kind] = self.checked.get(kind, 0) + 1

    def emit(self) -> int:
        for line in self.problems:
            print(line)
        if self.problems:
            print(f"\n文档门禁未通过：{len(self.problems)} 处问题", file=sys.stderr)
            return 1
        summary = " / ".join(f"{kind} {n}" for kind, n in sorted(self.checked.items()))
        print(f"✅ 文档门禁通过（{summary}）")
        return 0


def slug(text: str) -> str:
    """GitHub 风格的标题锚点：小写、去掉标点（保留 `-`/`_`/空格）、空格转 `-`。

    与 GitHub 的差异只可能在极端标点上；这里宁可用**更宽松**的算法（少报错），
    也不要把正确链接误判成坏的——门禁一旦误报就会被绕过。
    """
    lowered = text.strip().lower()
    return re.sub(r"[^\w\- ]", "", lowered).replace(" ", "-")


def headings_of(path: Path) -> set[str]:
    out: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        match = HEADING.match(line)
        if match:
            out.add(slug(match.group(2)))
    return out


def line_count(path: Path) -> int:
    return len(path.read_text(encoding="utf-8").splitlines())


FENCE = "```"
INLINE_CODE = re.compile(r"`[^`]*`")


def _without_code(text: str) -> list[tuple[int, str]]:
    """去掉围栏代码块与行内代码，保留行号。

    文档里常把「链接长什么样」当例子写进代码（`` `[…](…py#L24)` ``）。那些不是链接，
    当成链接会让门禁误报——而**误报的门禁会被绕过**，比没有门禁更糟。
    """
    out: list[tuple[int, str]] = []
    in_fence = False
    for line_no, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith(FENCE):
            in_fence = not in_fence
            continue
        out.append((line_no, "" if in_fence else INLINE_CODE.sub("", line)))
    return out


def check_links(md: Path, report: Report) -> None:
    """一条 markdown 链接的三种目标：文件存在、锚点存在、行号在范围内。

    围栏代码块与行内代码里的内容**不算链接**（见 `_without_code`）。
    """
    text = md.read_text(encoding="utf-8")
    for line_no, line in _without_code(text):
        for target in LINK.findall(line):
            if target.startswith(SKIP_PREFIXES) or target.startswith("data:"):
                continue
            report.count("链接")
            where = f"{md}:{line_no}"
            path_part, _, fragment = target.partition("#")
            if path_part:
                dest = (md.parent / path_part).resolve()
                if not dest.exists():
                    report.fail(where, f"链接指向不存在的文件：{target}")
                    continue
            else:
                dest = md
            if not fragment:
                continue
            line_ref = LINE_REF.fullmatch(fragment)
            if line_ref is not None:
                if not dest.is_file():
                    report.fail(where, f"行号引用指向非文件：{target}")
                    continue
                total = line_count(dest)
                start = int(line_ref.group(1))
                end = int(line_ref.group(2)) if line_ref.group(2) else start
                if not (1 <= start <= end <= total):
                    report.fail(where, f"行号越界：{target}（该文件共 {total} 行）")
                continue
            if dest.suffix != ".md":
                continue
            if fragment not in headings_of(dest):
                report.fail(where, f"锚点在目标文件里不存在：{target}")


# 只对首列表头是这两种的表做「符号 ↔ 行号」校验（见 check_symbol_refs）
SYMBOL_HEADERS = ("常量", "符号")


def _is_table_separator(cells: list[str]) -> bool:
    """Markdown 表格的分隔行：`|---|---|`（允许对齐冒号）。"""
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", cell) for cell in cells)


def _outside_fences(path: Path) -> list[tuple[int, str]]:
    """逐行返回**围栏代码块之外**的内容（行号保持原样）。

    与 `_without_code` 的区别：那个连行内代码一起去掉（行内代码里的链接是例子），
    而这个检查的对象**就是**行内代码里的 `file.py:NNN`，所以只去掉围栏。
    """
    out: list[tuple[int, str]] = []
    in_fence = False
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.lstrip().startswith(FENCE):
            in_fence = not in_fence
            continue
        if not in_fence:
            out.append((line_no, line))
    return out


def _resolve_inline_ref(
    root: Path, ref: str, *, include_tests: bool = False
) -> tuple[Path | None, str]:
    """把文档里的 `a/b.py` / `b.py` 解析成仓库里的真实文件。

    三种写法在现有文档里都出现过：相对仓库根（`scripts/x.sh`、`tests/x.py`）、相对
    `src/postel_studio/`（`gitops/repo.py`）、只写文件名（`assets.py`，取 `src/` 下的唯一
    同名文件）。
    同名多份算**歧义**：跳过并计数，不报错——误报的门禁会被绕过（见本模块 docstring）。

    `include_tests=True` 时 `tests/` 也参与「只写文件名」的兜底：符号优先的引用里
    `test_bind.py::test_x` 就是 pytest node id，文件在 `tests/` 下。
    """
    for candidate in (root / "src" / "postel_studio" / ref, root / ref):
        if candidate.is_file():
            return candidate, "ok"
    if "/" not in ref:
        matches = sorted((root / "src").rglob(ref))
        if include_tests and (root / "tests").is_dir():
            matches = sorted(matches + list((root / "tests").rglob(ref)))
        if len(matches) == 1:
            return matches[0], "ok"
        if len(matches) > 1:
            return None, "ambiguous"
    return None, "missing"


def check_inline_refs(root: Path, report: Report) -> None:
    """行内 `file.py:NNN` 引用必须真的落在那一行上（#35：S4 事故的同类，且一直无人校验）。

    只做**低误报**的三条：文件能解析、行号在范围内、单行引用不指向空行 / 纯标点行。
    为什么不做「符号名必须出现在那一行」：正文引用的粒度不同（定义行、分支行、表格行），
    按符号匹配会误报；表格里「首列符号 ↔ 行号」的关系由 `check_symbol_refs` 单独精确校验。
    范围引用（`a.py:824-848`）只校验边界：范围内本来就允许空行与标点行（那是代码块的形状）。
    """
    for md in markdown_files(root):
        for line_no, line in _outside_fences(md):
            for match in INLINE_REF.finditer(line):
                report.count("内联行号")
                target, status = _resolve_inline_ref(root, match.group(1))
                where = f"{md.relative_to(root)}:{line_no}"
                if status == "ambiguous":
                    report.count("内联行号跳过")
                    continue
                if target is None:
                    report.fail(where, f"内联引用指向不存在的文件：{match.group(0)}")
                    continue
                total = line_count(target)
                start = int(match.group(2))
                end = int(match.group(3)) if match.group(3) else start
                if not (1 <= start <= end <= total):
                    report.fail(where, f"内联行号越界：{match.group(0)}（该文件共 {total} 行）")
                    continue
                if end != start:
                    continue
                source_line = target.read_text(encoding="utf-8").splitlines()[start - 1].strip()
                if not source_line:
                    report.fail(where, f"内联行号指向空行：{match.group(0)}")
                elif PUNCT_ONLY.match(source_line) and len(source_line) <= PUNCT_LINE_MAX:
                    report.fail(where, f"内联行号指向标点行：{match.group(0)} → {source_line!r}")


_AST_CACHE: dict[Path, ast.Module | None] = {}


def _tree(path: Path) -> ast.Module | None:
    """按路径缓存 AST；解析不了返回 None（调用方跳过，不在这里报第二次错）。"""
    if path not in _AST_CACHE:
        try:
            _AST_CACHE[path] = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, SyntaxError, UnicodeDecodeError):
            _AST_CACHE[path] = None
    return _AST_CACHE[path]


def _bound_name(node: ast.stmt) -> str | None:
    """一个语句引入的顶层名字：def / async def / class / 模块级赋值。"""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name):
                return target.id
        return None
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return node.target.id
    return None


def _spans(body: list[ast.stmt], name: str) -> list[tuple[int, int]]:
    return [
        (node.lineno, int(getattr(node, "end_lineno", node.lineno)))
        for node in body
        if _bound_name(node) == name
    ]


def _symbol_spans(tree: ast.Module, dotted: str) -> list[tuple[int, int]]:
    """`Gateway._dispatch` 按层走；裸名先看顶层、再看类体内的定义（方法）。

    裸名必须支持：仓库文档里已有的写法就是 `remote/fake.py::post_comment`（一个方法）。
    返回所有匹配；>1 由调用方当作歧义跳过。
    """
    parts = dotted.split(".")
    body: list[ast.stmt] = list(tree.body)
    for part in parts[:-1]:
        node = next((node for node in body if _bound_name(node) == part), None)
        if node is None:
            return []
        body = list(getattr(node, "body", []))
    found = _spans(body, parts[-1])
    if found or len(parts) > 1:
        return found
    nested: list[tuple[int, int]] = []
    pending: list[ast.stmt] = list(tree.body)
    while pending:
        node = pending.pop(0)
        if not isinstance(node, ast.ClassDef):
            continue
        pending.extend(node.body)
        nested.extend(_spans(node.body, parts[-1]))
    return nested


def check_symbol_first_refs(root: Path, report: Report) -> None:
    """`path.py::symbol`（新写法）与 `path.py:NNN::symbol`（生成的展开形式）。

    **能解析的必须落在真实定义上**：符号优先的引用没有行号可漂，它就是"这一行属于谁"的答案。
    展开形式额外要求 `NNN` **等于**定义行（`docfix refs --expand` 生成的数字，不是人写的）。
    解析不了的跳过并计数：本仓库文档里 `path.py::name` 早就在当 pytest node id / 方法名用，
    硬报错会把 600+ 条正确写法变成假阳性（误报的门禁会被绕过）。
    """
    for md in markdown_files(root):
        for line_no, line in _outside_fences(md):
            for match in SYMBOL_REF.finditer(line):
                report.count("符号引用")
                target, status = _resolve_inline_ref(root, match.group(1), include_tests=True)
                if status != "ok" or target is None:
                    report.count("符号引用跳过")
                    continue
                tree = _tree(target)
                if tree is None:
                    report.count("符号引用跳过")
                    continue
                spans = _symbol_spans(tree, match.group(4))
                if len(spans) != 1:
                    report.count("符号引用跳过")
                    continue
                if match.group(2) is None:
                    continue
                claimed = int(match.group(2))
                if claimed != spans[0][0]:
                    report.fail(
                        f"{md.relative_to(root)}:{line_no}",
                        f"展开形式的行号不是定义行：{match.group(0)} 说第 {claimed} 行，"
                        f"`{match.group(4)}` 定义在第 {spans[0][0]} 行"
                        f"（用 docfix refs --expand 重生成）",
                    )


def check_symbol_refs(root: Path, report: Report) -> None:
    """表格里「首列是符号名、同一行还有 `file.py:NNN`」时，那一行必须真的含有这个符号。

    这是 `01-overview`「关键数字」表的形状（表头首列写着「常量」）：

    ```text
    | 常量 | 值 | 位置 | 为什么 |
    | `TICKET_TTL_SECONDS` | 60.0 | `gateway.py:39` | 一次性握手票有效期 |
    ```

    行号漂移后表格会变成一条"看起来有出处、实际指错"的假证据，而它正是 review 时用来
    核对常量的地方。

    只对**表头首列声明了「常量」/「符号」**的表生效：别的表首列也可能是标识符（值、开关名），
    但那里的 `file.py:NNN` 不承诺"符号就在这一行"——按它判断会误报，而误报的门禁会被绕过。
    模块页那种「`| 符号 | 行 |` + 文件写在小节标题里」的表由 `check_module_symbol_tables` 负责。
    """
    for md in markdown_files(root):
        rows = _outside_fences(md)
        header: list[str] | None = None
        for index, (line_no, line) in enumerate(rows):
            stripped = line.strip()
            if not stripped.startswith("|"):
                header = None
                continue
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if _is_table_separator(cells):
                previous = rows[index - 1][1] if index else ""
                header = [cell.strip() for cell in previous.strip().strip("|").split("|")]
                continue
            if header is None or not header or header[0] not in SYMBOL_HEADERS:
                continue
            if len(cells) < 3:
                continue
            symbol = SYMBOL_CELL.match(cells[0])
            if symbol is None:
                continue
            name = symbol.group(1)
            for cell in cells[1:]:
                for match in INLINE_REF.finditer(cell):
                    target, status = _resolve_inline_ref(root, match.group(1))
                    if status != "ok" or target is None:
                        continue  # 解析失败由 check_inline_refs 报，别重复报同一条
                    body = target.read_text(encoding="utf-8").splitlines()
                    start = int(match.group(2))
                    end = int(match.group(3)) if match.group(3) else start
                    if not (1 <= start <= end <= len(body)):
                        continue  # 越界同上
                    report.count("符号行")
                    if not any(name in body[i - 1] for i in range(start, end + 1)):
                        report.fail(
                            f"{md.relative_to(root)}:{line_no}",
                            f"符号 `{name}` 不在引用行上：{match.group(0)} 实际是 "
                            f"{body[start - 1].strip()[:60]!r}",
                        )


def _symbol_component(symbol: str) -> str | None:
    """`run_git(...)` → `run_git`；`ReplicaRepo.save()` → `save`；认不出回 `None`。

    只取**最后一段标识符**：类方法在表里写成 `Class.method`，源码那一行只有 `def method`，
    按整串匹配会永远失败。认不出的（DOM id、`（局部）…` 这类注释行、范围）整行跳过并计数。
    """
    raw = symbol.split("(")[0].strip().rstrip("`").strip()
    raw = raw.split(".")[-1].strip("`")
    match = IDENT_PART.fullmatch(raw)
    return match.group(0) if match else None


def _first_line_with(path: Path, name: str, body: list[str]) -> int | None:
    """这个符号**定义**在第几行（给失败信息用，不参与判定）。

    优先 `def` / `class` / `async def`，其次从第 0 列开始的 `name:` / `name =`（模块级常量与
    类型别名；带缩进的同名字段是 dataclass 字段，不能先命中），最后任意首次出现。
    找不到回 `None`（表里写了一个源码里不存在的名字）。
    """
    escaped = re.escape(name)
    definition = re.compile(rf"\s*(?:async def|def|class)\s+{escaped}\b")
    for index, line in enumerate(body, start=1):
        if definition.search(line):
            return index
    assignment = re.compile(rf"^{escaped}\s*[:=]")
    for index, line in enumerate(body, start=1):
        if assignment.search(line):
            return index
    mention = re.compile(rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])")
    for index, line in enumerate(body, start=1):
        if mention.search(line):
            return index
    return None


def check_module_symbol_tables(root: Path, report: Report) -> None:
    """`03-modules/*.md` 的 `| 符号 | 行 |` 表：那一行必须真的出现这个符号。

    文件从**页内最近的带 `.py` 的标题**取（`## 符号表（`gitops/repo.py`）`），因此一页可以
    有多张表、各指向不同文件。判定刻意**只看「符号是否出现在那一行」**，不做 AST 定义匹配：
    表里混着常量、类、方法、DOM id，按定义匹配会有大量合法例外（02-layers §3 的教训：
    误报的门禁会被绕过）。行号写成 `N-M` 时，符号出现在区间内任意一行即可（那是代码块的形状）。

    解析不出文件的表（标题没写 `.py` / 同名多份）**跳过并计数**，不失败。
    """
    module_dir = root / MODULES_DIR
    if not module_dir.is_dir():
        return
    cache: dict[Path, list[str]] = {}
    for md in sorted(module_dir.glob("*.md")):
        rows = _outside_fences(md)
        current: Path | None = None
        header: list[str] | None = None
        for index, (line_no, line) in enumerate(rows):
            if HEADING.match(line):
                match = HEADING_PY_BACKTICKS.search(line) or HEADING_PY_TOKEN.search(line)
                if match is not None:
                    current, _ = _resolve_inline_ref(root, match.group(1))
                header = None
                continue
            stripped = line.strip()
            if not stripped.startswith("|"):
                header = None
                continue
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if _is_table_separator(cells):
                previous = rows[index - 1][1] if index else ""
                header = [cell.strip() for cell in previous.strip().strip("|").split("|")]
                continue
            if header is None or not header or header[0] != SYMBOL_TABLE_HEADER:
                continue
            if len(cells) < 2:
                continue
            line_cell = LINE_CELL.match(cells[1])
            name = _symbol_component(cells[0])
            report.count("模块符号行")
            if line_cell is None or name is None or current is None:
                report.count("模块符号跳过")
                continue
            body = cache.setdefault(current, current.read_text(encoding="utf-8").splitlines())
            start = int(line_cell.group(1))
            end = int(line_cell.group(2)) if line_cell.group(2) else start
            if not (1 <= start <= end <= len(body)):
                report.fail(
                    f"{md.relative_to(root)}:{line_no}",
                    f"符号表行号越界：`{cells[0]}` 指向 {cells[1]}（{current.name} 共 "
                    f"{len(body)} 行）",
                )
                continue
            mention = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")
            if any(mention.search(body[i - 1]) for i in range(start, end + 1)):
                continue
            actual = _first_line_with(current, name, body)
            where = f"实际在第 {actual} 行" if actual is not None else "该文件里找不到这个符号"
            report.fail(
                f"{md.relative_to(root)}:{line_no}",
                f"符号表行号不对：`{cells[0]}` 说第 {cells[1]} 行，{where}",
            )


def check_module_table(root: Path, report: Report) -> None:
    """`03-modules/README.md` 的行数表必须与真实文件一致（手工维护的表最容易过期）。"""
    index = root / MODULE_INDEX
    if not index.is_file():
        report.fail(str(MODULE_INDEX), "模块索引文件不存在")
        return
    for line_no, line in enumerate(index.read_text(encoding="utf-8").splitlines(), start=1):
        match = MODULE_ROW.match(line)
        if match is None:
            continue
        report.count("行数表")
        source = root / match.group(2)
        claimed = int(match.group(3))
        if not source.is_file():
            report.fail(f"{MODULE_INDEX}:{line_no}", f"表里指向不存在的源文件：{match.group(2)}")
        elif line_count(source) != claimed:
            report.fail(
                f"{MODULE_INDEX}:{line_no}",
                f"行数过期：{match.group(2)} 表里写 {claimed}，实际 {line_count(source)}",
            )


def check_assets_ids(root: Path, report: Report) -> None:
    """HTML 的 id、内联 JS 的 `getElementById`、CSS 的 `#id` 选择器三者必须对得上。

    JS 取不到 id 时**不会**报错，只会拿到 null（S4 审计时正是靠这条检查发现 CSS 色值
    `#d29922` 被误当成 id 的假阳性，所以这里显式过滤纯 hex）。
    """
    path = root / ASSETS
    if path.is_dir():
        text = "".join(p.read_text(encoding="utf-8") for p in sorted(path.glob("*.py")))
    else:
        # C13 之前的单文件形态（测试夹具与历史树仍是 `web/assets.py`）：退回到它。
        legacy = path.with_suffix(".py")
        if not legacy.is_file():
            report.fail(str(ASSETS), "页面资产文件不存在")
            return
        text = legacy.read_text(encoding="utf-8")
    if '<section id="' not in text:  # 找不到页面骨架 = 这个检查的前提没了，别静默通过
        report.fail(str(ASSETS), "找不到页面 HTML 骨架（`id=` 属性），无法校验 id 一致性")
        return
    html_ids = set(HTML_ID.findall(text))
    js_ids = set(JS_ID.findall(text))
    css_ids = {i for i in CSS_ID.findall(text) if not re.fullmatch(r"[0-9a-fA-F]{3,8}", i)}
    for missing in sorted(js_ids - html_ids):
        report.fail(str(ASSETS), f"JS 取不到这个 id（HTML 里没有）：{missing}")
    for missing in sorted(css_ids - html_ids):
        report.fail(str(ASSETS), f"CSS 选择器指向不存在的 id：#{missing}")
    report.count("页面 id")
    if not html_ids:
        report.fail(str(ASSETS), "HTML 里一个 id 都没有，检查失效")


def markdown_files(root: Path) -> list[Path]:
    files = [root / name for name in ROOT_MARKDOWN if (root / name).is_file()]
    files.extend(sorted((root / "docs").rglob("*.md")))
    return files


def run(root: Path) -> int:
    report = Report()
    for md in markdown_files(root):
        report.count("md 文件")
        check_links(md, report)
    check_inline_refs(root, report)
    check_symbol_first_refs(root, report)
    check_symbol_refs(root, report)
    check_module_symbol_tables(root, report)
    check_module_table(root, report)
    check_assets_ids(root, report)
    return report.emit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="文档门禁：链接 / 锚点 / 行号 / 行数表 / 页面 id")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="仓库根目录（默认是本脚本的上一级）",
    )
    args = parser.parse_args(argv)
    root: Path = args.root
    if not (root / "docs").is_dir():
        print(f"根目录下找不到 docs/：{root}", file=sys.stderr)
        return 2
    return run(root)


if __name__ == "__main__":
    sys.exit(main())
