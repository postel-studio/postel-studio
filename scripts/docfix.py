#!/usr/bin/env python3
"""文档的生成器：把 gate-docs.py 校验的**可推导事实**从人手里拿回来（C12）。

**为什么需要它。** `scripts/gate-docs.py` 校验六类事实，其中三类是**从源码推导**出来的：

| 推导事实 | 今天谁生产 | 规模（`6da3fd4e0`） | 谁校验 |
|---|---|---|---|
| 行内 `` `file.py:NNN` `` 引用 | 人，手写 | 197 条 / 15 个文档 | `check_inline_refs` |
| `03-modules/README.md` 的行数 | 人，手写 | 105 行 | `check_module_table` |
| 模块页符号表的行号 | 人，手写 | 1,634 行 / 42 页 | `check_module_symbol_tables` |

于是每次 `src/` 改动都让推导失效，而唯一的修法是重读 diff 重敲数字：最近 300 个提交里
**58 个**是纯刷新/重编号（只动 `docs/`，零产品价值），而门禁只能证明「这一行存在」，证明不了
「这是你引用的那一行」——修好 76 条、剩 1 条落在别的非空行上，照样绿。

**分工（这是本模块的契约）：**

- 生成器拥有**机器能从树里推导出来的东西**：行号、行数、符号表的行号列与行序；
- 作者拥有**需要判断的东西**：决策、被推翻的方案、red-before 的失败输出、符号表里的
  「做什么 / 谁在用」、以及新引用的**符号名**。

**用法：**

    python scripts/docfix.py seed      # 一遍扫描 docs/**/*.md，把每条引用的锚点写进 .refs.json
    python scripts/docfix.py refs      # 按 sidecar 重新解析，原地改写数字（幂等）
    python scripts/docfix.py refs --expand   # 顺带把 `path.py::symbol` 展开成 `path.py:NNN::symbol`
    python scripts/docfix.py refs --check    # 只报告漂移，不写盘（有漂移退出 1）
    python scripts/docfix.py tables    # 重算行数表 + 符号表行号列（按行号排序），不碰散文列
    python scripts/docfix.py tables --check  # 同上，只报告
    python scripts/docfix.py check     # 委派给 scripts/gate-docs.py（唯一校验路径）

**锚点为什么是 sidecar 而不是重写时猜。** 门禁只要求「落在非空行」，所以任意一个
`file.py:NNN` 想指哪一行，从文档本身推不出来。`seed` 在**数字还正确**的树上（门禁绿的树）解析
一次，记下「这一行属于哪个顶层 def/class、偏了几行、那一行的原文」；`refs` 只按 sidecar 重新
解析。没有 sidecar 条目的引用**失败并打印文档路径与符号**，绝不猜。

**刻意不做的事**（与 gate-docs.py 的「刻意不检查的东西」同一精神）：

- 不写散文：行数表的「一句话」列、符号表的「做什么 / 谁在用」列一律不碰；
- 不补行：AST 里存在但表里没列的符号只报告（列不列是策展判断，不是推导）；
- 不进 `check.sh`：会改树的工具不能当门禁；`docfix check` 只是 gate-docs.py 的别名；
- 不做全仓一次性转换（C12 D6）：U09/C11 正在改 `docs/`，转换由 lead 在最终树上跑一次。

退出码：0 = 无需改动 / 全部解析成功；1 = 有解析失败或（`--check`）有漂移；2 = 用法错误。
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SIDECAR = Path("docs/codemap/.refs.json")
MODULE_INDEX = Path("docs/codemap/03-modules/README.md")
MODULES_DIR = Path("docs/codemap/03-modules")
GATE = Path("scripts/gate-docs.py")
ROOT_MARKDOWN = ("README.md", "README.zh.md", "CONTRIBUTING.md")
FENCE = "```"
SIDECAR_VERSION = 1

# 行内引用的完整 token：`path.py:604` / `path.py:604-650` / `path.py::sym` / `path.py:604::sym`
REF_TOKEN = re.compile(r"`([A-Za-z0-9_./-]+\.(?:py|sh|mjs|ts|tsx)):([^`\s]+)`")
DOTTED = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
LINE_SPEC = re.compile(r"(\d+)(?:-(\d+))?")

# 指向空行 / 纯标点行只可能是漂移（与 gate-docs.py 同一判据）
PUNCT_ONLY = re.compile(r"^[^\w]*$")
PUNCT_LINE_MAX = 6

# 模块索引的行：| L0 | [gitops](gitops.md) | `src/…/repo.py` | 197 | … |
MODULE_ROW = re.compile(
    r"^(\|\s*L\d\s*\|\s*\[[^\]]+\]\([^)]+\)\s*\|\s*`([^`]+)`\s*\|\s*)(\d+)(\s*\|.*)$"
)
# 模块页「文件」表的行：| `repo.py` | 697 | 内容 |
FILE_ROW = re.compile(r"^(\|\s*`([^`]+)`\s*\|\s*)(\d+)(\s*\|.*)$")
# 模块页的 `| 符号 | 行 | … |` 表
SYMBOL_HEADERS = ("常量", "符号")
LINE_CELL = re.compile(r"^(\d+)(?:-(\d+))?$")
# 符号表首列：`run_git(...)` 与 `Alpha.render` 都认（方法行在页面里是常见形状）
SYMBOL_CELL = re.compile(r"^`([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)(?:\([^`]*\))?`$")
HEADING = re.compile(r"^#{1,6}\s+(.*)$")
HEADING_PY = re.compile(r"`([A-Za-z0-9_./-]+\.py)`")
HEADING_PY_TOKEN = re.compile(r"([A-Za-z0-9_./-]+\.py)")


class DocfixError(Exception):
    """一条无法解析的引用 / 一处结构性错误：打印后退出 1，绝不猜。"""


# ---------------------------------------------------------------------------
# 行内引用的语法
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Ref:
    """Doc 里的一条行内引用（token 的三种形态见模块 docstring）。"""

    token: str
    path: str
    start: int | None  # 行号；`path.py::sym` 时为 None
    end: int | None
    symbol: str | None  # 符号名；纯行号引用时为 None
    begin: int  # token 在该行里的起始偏移
    finish: int

    @property
    def span(self) -> int:
        return 0 if self.start is None or self.end is None else self.end - self.start

    def canonical(self) -> str:
        """身份指纹：保留 path / symbol，把生成出来的数字统一成 ``«N»``。"""
        if self.symbol is not None and self.start is None:
            return f"`{self.path}::{self.symbol}`"
        if self.symbol is not None:
            return f"`{self.path}:«N»::{self.symbol}`"
        if self.span:
            return f"`{self.path}:«N»-«N»`"
        return f"`{self.path}:«N»`"


def parse_refs(line: str) -> list[Ref]:
    """一行里的所有引用；认不出的 token（`file.py:NNN` 这种占位文字）直接忽略。"""
    out: list[Ref] = []
    for match in REF_TOKEN.finditer(line):
        path, payload = match.group(1), match.group(2)
        symbol: str | None = None
        line_part = payload
        if payload.startswith(":"):
            symbol, line_part = payload[1:], ""
        elif "::" in payload:
            line_part, symbol = payload.split("::", 1)
        start = end = None
        if line_part:
            spec = LINE_SPEC.fullmatch(line_part)
            if spec is None:
                continue  # `file.py:NNN` 之类占位文字：不是引用
            start = int(spec.group(1))
            end = int(spec.group(2)) if spec.group(2) else start
        if symbol is not None and not DOTTED.fullmatch(symbol):
            symbol = None
        if start is None and symbol is None:
            continue
        out.append(
            Ref(
                token=match.group(0),
                path=path,
                start=start,
                end=end,
                symbol=symbol,
                begin=match.start(),
                finish=match.end(),
            )
        )
    return out


@dataclass(frozen=True)
class DocRef:
    """一条引用 + 它在文档里的身份（doc、行号、行内序号、行指纹）。"""

    doc: str
    line_no: int
    in_line: int
    fingerprint: str
    ref: Ref

    @property
    def key(self) -> tuple[str, str, int]:
        return (self.doc, self.fingerprint, self.in_line)


def fingerprint(line: str, refs: list[Ref]) -> str:
    """把这一行里的引用数字抹成 ``«N»``：指纹变了 = 文档动过，映射可能失效。"""
    out: list[str] = []
    last = 0
    for ref in refs:
        out.append(line[last : ref.begin])
        out.append(ref.canonical())
        last = ref.finish
    out.append(line[last:])
    return "".join(out)


def iter_doc_refs(doc: Path, *, root: Path) -> list[DocRef]:
    """文档里**围栏代码块之外**的所有引用（围栏里的例子不是引用）。"""
    out: list[DocRef] = []
    in_fence = False
    try:
        text = doc.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise DocfixError(f"读不了 {doc}：{exc}") from None
    for line_no, line in enumerate(text.splitlines(), start=1):
        if line.lstrip().startswith(FENCE):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        refs = parse_refs(line)
        if not refs:
            continue
        line_fingerprint = fingerprint(line, refs)
        for index, ref in enumerate(refs):
            out.append(
                DocRef(
                    doc=doc.relative_to(root).as_posix(),
                    line_no=line_no,
                    in_line=index,
                    fingerprint=line_fingerprint,
                    ref=ref,
                )
            )
    return out


def markdown_files(root: Path) -> list[Path]:
    """与 gate-docs.py 完全相同的文档集合（一处定义，两个消费者）。"""
    files = [root / name for name in ROOT_MARKDOWN if (root / name).is_file()]
    files.extend(sorted((root / "docs").rglob("*.md")))
    return files


# ---------------------------------------------------------------------------
# 目标文件与 AST
# ---------------------------------------------------------------------------


def resolve_target(root: Path, raw: str) -> tuple[Path | None, str]:
    """`a/b.py` / `b.py` 解析成仓库里的真实文件（与 gate-docs.py 同一套写法）。

    `src/` 与 `tests/` 都按唯一文件名兜底：文档里既有 `gateway.py:604`（源码）也有
    `test_bind.py::test_x`（pytest node id），两者都是「仓库里的一个文件」。
    """
    for candidate in (root / "src" / "postel_studio" / raw, root / raw):
        if candidate.is_file():
            return candidate, "ok"
    if "/" not in raw:
        matches: list[Path] = []
        for base in (root / "src", root / "tests"):
            if base.is_dir():
                matches.extend(sorted(base.rglob(raw)))
        if len(matches) == 1:
            return matches[0], "ok"
        if len(matches) > 1:
            return None, "ambiguous"
    return None, "missing"


@dataclass(frozen=True)
class Binding:
    """源码里的一个顶层定义 / 绑定。"""

    name: str
    start: int
    end: int
    definition: bool  # def / class；模块级赋值是 False


class SourceIndex:
    """按文件缓存 AST。解析失败是硬错误（不能静默跳过一棵树）。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._trees: dict[str, ast.Module] = {}

    def tree(self, path: Path) -> ast.Module:
        key = path.relative_to(self.root).as_posix()
        cached = self._trees.get(key)
        if cached is not None:
            return cached
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, SyntaxError) as exc:  # pragma: no cover - 只在源码坏掉时
            raise DocfixError(f"解析不了 {key}：{exc}") from None
        self._trees[key] = tree
        return tree

    def top_level(self, path: Path) -> list[Binding]:
        out: list[Binding] = []
        for node in self.tree(path).body:
            name = _binding_name(node)
            if name is not None:
                out.append(Binding(name, node.lineno, self._end(node), _is_definition(node)))
        return out

    def enclosing(self, path: Path, line: int) -> Binding | None:
        """包含这一行的**顶层**绑定（def / class / 模块级赋值）。

        模块级赋值也算：`web/assets.py` 的整页 HTML 是一个 15k 行的模块级字符串，引用落在
        它里面时，只有这个赋值能当锚点（函数体式的 `} else {` 在那里出现 45 次）。
        """
        for binding in self.top_level(path):
            if binding.start <= line <= binding.end:
                return binding
        return None

    def find(self, path: Path, dotted: str) -> list[Binding]:
        """符号优先引用的解析：限定名按层走；裸名先看顶层，再看类体内的定义。

        裸名必须支持：仓库文档里已有的写法就是 `remote/fake.py::post_comment`（一个方法）。
        返回所有匹配（>1 = 歧义，调用方跳过并计数，不猜）。
        """
        if "." in dotted:
            return self.resolve(path, dotted)
        matches = self.resolve(path, dotted)
        if matches:
            return matches
        found: list[Binding] = []
        _collect_in_classes(self.tree(path).body, dotted, found)
        return found

    def resolve(self, path: Path, dotted: str) -> list[Binding]:
        """`Gateway._dispatch` → 那个方法的定义；返回所有权（>1 视为歧义，调用方报错）。"""
        parts = dotted.split(".")
        nodes: list[ast.stmt] = list(self.tree(path).body)
        for part in parts[:-1]:
            node = next((node for node in nodes if _binding_name(node) == part), None)
            if node is None:
                return []
            nodes = list(getattr(node, "body", []))
        last = parts[-1]
        return [
            Binding(last, node.lineno, self._end(node), _is_definition(node))
            for node in nodes
            if _binding_name(node) == last
        ]

    @staticmethod
    def _end(node: ast.stmt) -> int:
        return int(getattr(node, "end_lineno", node.lineno))


def _collect_in_classes(nodes: list[ast.stmt], name: str, out: list[Binding]) -> None:
    """在类体里递归找同名定义（方法、类、类级常量）。"""
    for node in nodes:
        if not isinstance(node, ast.ClassDef):
            continue
        for child in node.body:
            child_name = _binding_name(child)
            if child_name == name:
                out.append(
                    Binding(
                        name,
                        child.lineno,
                        int(getattr(child, "end_lineno", child.lineno)),
                        _is_definition(child),
                    )
                )
            _collect_in_classes([child], name, out)


def _binding_name(node: ast.stmt) -> str | None:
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


def _is_definition(node: ast.stmt) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))


# ---------------------------------------------------------------------------
# Sidecar
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Entry:
    """一条引用的锚点：谁拥有那一行、偏了几行、那一行的原文。"""

    doc: str
    doc_line: int
    in_line: int
    fingerprint: str
    target: str
    ref: str
    kind: str  # "enclosing"（符号包住这一行）| "below"（下一处定义）| "text"（原文行）
    symbol: str | None
    offset: int
    anchor: str
    anchor_shift: int
    span: int
    last_line: int

    @property
    def key(self) -> tuple[str, str, int]:
        return (self.doc, self.fingerprint, self.in_line)

    def to_json(self) -> dict[str, object]:
        return {
            "doc": self.doc,
            "doc_line": self.doc_line,
            "in_line": self.in_line,
            "fingerprint": self.fingerprint,
            "target": self.target,
            "ref": self.ref,
            "kind": self.kind,
            "symbol": self.symbol,
            "offset": self.offset,
            "anchor": self.anchor,
            "anchor_shift": self.anchor_shift,
            "span": self.span,
            "last_line": self.last_line,
        }


def sidecar_path(root: Path) -> Path:
    return root / SIDECAR


def load_sidecar(root: Path) -> list[Entry]:
    path = sidecar_path(root)
    if not path.is_file():
        raise DocfixError(f"没有 {SIDECAR} —— 先跑 `docfix seed`（它把每条引用的锚点记下来）")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DocfixError(f"{SIDECAR} 不是合法 JSON：{exc}") from None
    version = data.get("version")
    if version != SIDECAR_VERSION:
        raise DocfixError(f"{SIDECAR}: version 是 {version!r}，本工具只认 {SIDECAR_VERSION}")
    entries: list[Entry] = []
    for raw in data.get("entries", []):
        try:
            entries.append(
                Entry(
                    doc=str(raw["doc"]),
                    doc_line=int(raw["doc_line"]),
                    in_line=int(raw["in_line"]),
                    fingerprint=str(raw["fingerprint"]),
                    target=str(raw["target"]),
                    ref=str(raw["ref"]),
                    kind=str(raw["kind"]),
                    symbol=None if raw.get("symbol") is None else str(raw["symbol"]),
                    offset=int(raw["offset"]),
                    anchor=str(raw["anchor"]),
                    anchor_shift=int(raw.get("anchor_shift", 0)),
                    span=int(raw.get("span", 0)),
                    last_line=int(raw["last_line"]),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise DocfixError(f"{SIDECAR}: 条目形状不对（{exc}）：{raw!r}") from None
    return entries


def dump_sidecar(root: Path, entries: list[Entry]) -> bool:
    """稳定输出：条目按 (doc, doc_line, in_line) 排序。返回是否有变化。"""
    ordered = sorted(entries, key=lambda entry: (entry.doc, entry.doc_line, entry.in_line))
    payload = {
        "version": SIDECAR_VERSION,
        "generator": "scripts/docfix.py",
        "entries": [entry.to_json() for entry in ordered],
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    path = sidecar_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    path.write_text(text, encoding="utf-8")
    return True


# ---------------------------------------------------------------------------
# 解析：锚点 → 当前行号
# ---------------------------------------------------------------------------


def _source_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:  # pragma: no cover - 只在目标坏掉时
        raise DocfixError(f"读不了 {path}：{exc}") from None


def _anchor_positions(body: list[str], anchor: str, start: int, end: int) -> list[int]:
    return [
        index
        for index in range(start, min(end, len(body)) + 1)
        if body[index - 1].strip() == anchor
    ]


def _usable(text: str) -> bool:
    return bool(text) and not (PUNCT_ONLY.match(text) and len(text) <= PUNCT_LINE_MAX)


def _anchor_for(body: list[str], start: int, end: int) -> tuple[str, int]:
    """范围引用里第一行可用的原文（`36-37` 可能整段是空行 → 无锚点，退回偏移）。"""
    for line in range(start, min(end, len(body)) + 1):
        text = body[line - 1].strip()
        if _usable(text):
            return text, line
    return "", start


def _binding(root: Path, index: SourceIndex, entry: Entry) -> Binding:
    target = root / entry.target
    if not target.is_file():
        raise DocfixError(f"{entry.doc}（原第 {entry.doc_line} 行）：目标文件不存在 {entry.target}")
    matches = index.resolve(target, entry.symbol or "")
    if not matches:
        raise DocfixError(
            f"{entry.doc}：符号 `{entry.symbol}` 在 {entry.target} 里已经不存在"
            f"（被改名或删除）——先确认新名字，再跑 seed"
        )
    if len(matches) > 1:
        raise DocfixError(
            f"{entry.doc}：符号 `{entry.symbol}` 在 {entry.target} 里有多个定义，无法判定"
        )
    return matches[0]


def resolve_entry(root: Path, index: SourceIndex, entry: Entry) -> int:
    """把 sidecar 条目解析成**当前**行号；解析不了就抛错，绝不猜。"""
    if entry.kind == "skip":  # pragma: no cover - 调用方在匹配阶段就跳过了
        raise DocfixError(f"{entry.doc}：这是一条被跳过的歧义引用")
    target = root / entry.target
    if not target.is_file():
        raise DocfixError(f"{entry.doc}（原第 {entry.doc_line} 行）：目标文件不存在 {entry.target}")
    body = _source_lines(target)

    if entry.kind == "text":
        positions = [i for i, line in enumerate(body, start=1) if line.strip() == entry.anchor]
        if len(positions) != 1:
            raise DocfixError(
                f"{entry.doc}：文本锚点 {entry.anchor!r} 在 {entry.target} 里出现 "
                f"{len(positions)} 次（需要恰好 1 次）——那一行被改写 / 删除了？先跑 seed"
            )
        return positions[0] + entry.anchor_shift

    binding = _binding(root, index, entry)
    if entry.kind == "offset":
        # 空行 / 原文不唯一：锚点是邻近的一个定义，只按偏移解析（原文不参与）
        candidate = binding.start + entry.offset
        if 1 <= candidate <= len(body):
            return candidate
        raise DocfixError(
            f"{entry.doc}：`{entry.symbol}` 下方的引用解不出来（{entry.target}:{binding.start} "
            f"偏移 {entry.offset}）——先跑 seed"
        )

    # "enclosing"：原文行在符号跨度内唯一出现（函数体内插行也能活）
    if entry.anchor:
        positions = _anchor_positions(body, entry.anchor, binding.start, binding.end)
        candidates = [
            position + entry.anchor_shift
            for position in positions
            if binding.start <= position + entry.anchor_shift <= binding.end
        ]
        if len(candidates) == 1:
            return candidates[0]
        on_offset = [line for line in candidates if line == binding.start + entry.offset]
        if len(on_offset) == 1:
            return on_offset[0]
    # 退路：符号起点 + 相对偏移，但必须仍落在符号跨度内
    candidate = binding.start + entry.offset
    if binding.start <= candidate <= binding.end:
        return candidate
    raise DocfixError(
        f"{entry.doc}：`{entry.symbol}` 的锚点行在 {entry.target}:{binding.start}-{binding.end} "
        f"里找不到（原文 {entry.anchor!r}）——符号被改名 / 删除了？先跑 seed"
    )


def rewrite_token(ref: Ref, start: int, span: int) -> str:
    """按解析结果生成新的 token（只有数字是输出，path / symbol 原样）。"""
    if ref.symbol is not None:
        return f"`{ref.path}:{start}::{ref.symbol}`"
    if span:
        return f"`{ref.path}:{start}-{start + span}`"
    return f"`{ref.path}:{start}`"


# ---------------------------------------------------------------------------
# seed
# ---------------------------------------------------------------------------


def _unique_line(body: list[str], text: str) -> bool:
    return sum(1 for line in body if line.strip() == text) == 1


def seed(root: Path) -> int:
    """一遍扫描：每条形号引用的锚点写进 sidecar（**今天数字是对的**，所以是无损映射）。"""
    index = SourceIndex(root)
    entries: list[Entry] = []
    counts: dict[str, int] = {"enclosing": 0, "offset": 0, "text": 0, "skip": 0}
    errors: list[str] = []
    for doc in markdown_files(root):
        for doc_ref in iter_doc_refs(doc, root=root):
            ref = doc_ref.ref
            if ref.start is None:
                continue  # 符号优先的引用：不需要 sidecar（AST 就是映射）
            target, status = resolve_target(root, ref.path)
            if status == "ambiguous":
                # 门禁对同名多份的引用**跳过并计数**（误报的门禁会被绕过）——这里同一边界
                entries.append(_skip_entry(doc_ref))
                counts["skip"] += 1
                continue
            if target is None:
                errors.append(f"{doc_ref.doc}:{doc_ref.line_no} → {ref.token}：目标不存在")
                continue
            body = _source_lines(target)
            if not (1 <= ref.start <= len(body)):
                errors.append(
                    f"{doc_ref.doc}:{doc_ref.line_no} → {ref.token}：行号越界（{target.name} 共 "
                    f"{len(body)} 行）"
                )
                continue
            anchor, anchor_at = _anchor_for(body, ref.start, ref.end or ref.start)
            enclosing = index.enclosing(target, ref.start)
            if enclosing is not None:
                kind = "enclosing"
                symbol: str | None = enclosing.name
                offset = ref.start - enclosing.start
            elif anchor and _unique_line(body, anchor):
                kind, symbol, offset = "text", None, 0
            else:
                # 空行 / 重复行：退回「下一处定义」（没有就取上面最近的一个）
                neighbours = [binding for binding in index.top_level(target) if binding.definition]
                below = next((b for b in neighbours if b.start > ref.start), None)
                above = next((b for b in reversed(neighbours) if b.end < ref.start), None)
                anchor_binding = below or above
                if anchor_binding is None:
                    errors.append(
                        f"{doc_ref.doc}:{doc_ref.line_no} → {ref.token}：那一行没有唯一原文，"
                        f"附近也没有可用作锚点的定义（无法稳定追踪）"
                    )
                    continue
                kind, symbol, offset = (
                    "offset",
                    anchor_binding.name,
                    ref.start - anchor_binding.start,
                )
                if anchor:
                    # 原文在文件里不唯一：不当作锚点用（否则会选错那一行）
                    print(
                        f"WARN {doc_ref.doc}:{doc_ref.line_no} → {ref.token} 的原文不唯一，"
                        f"按 `{anchor_binding.name}` 的偏移追踪",
                        file=sys.stderr,
                    )
            counts[kind] += 1
            entries.append(
                Entry(
                    doc=doc_ref.doc,
                    doc_line=doc_ref.line_no,
                    in_line=doc_ref.in_line,
                    fingerprint=doc_ref.fingerprint,
                    target=target.relative_to(root).as_posix(),
                    ref=ref.token,
                    kind=kind,
                    symbol=symbol,
                    offset=offset,
                    anchor=anchor,
                    anchor_shift=ref.start - anchor_at,
                    span=ref.span,
                    last_line=ref.start,
                )
            )
    if errors:
        for line in errors:
            print(f"FAIL {line}", file=sys.stderr)
        print(
            f"\ndocfix seed：{len(errors)} 条引用无法解析，sidecar 未写入（先让 docs 门禁变绿）",
            file=sys.stderr,
        )
        return 1
    dump_sidecar(root, entries)
    print(
        f"docfix seed：{len(entries)} 条引用 → 符号锚点 {counts['enclosing']}"
        f" / 偏移锚点 {counts['offset']} / 文本锚点 {counts['text']}"
        f" / 歧义跳过 {counts['skip']} → {SIDECAR}"
    )
    return 0


def _skip_entry(doc_ref: DocRef) -> Entry:
    """同名多份的引用：记下身份（让 refs 认得出它），但不解析、不改写。"""
    return Entry(
        doc=doc_ref.doc,
        doc_line=doc_ref.line_no,
        in_line=doc_ref.in_line,
        fingerprint=doc_ref.fingerprint,
        target="",
        ref=doc_ref.ref.token,
        kind="skip",
        symbol=None,
        offset=0,
        anchor="",
        anchor_shift=0,
        span=0,
        last_line=doc_ref.ref.start or 0,
    )


def _status_text(status: str) -> str:
    return "同名多份（歧义），跳过" if status == "ambiguous" else "不存在"


# ---------------------------------------------------------------------------
# refs
# ---------------------------------------------------------------------------


@dataclass
class DocEdit:
    """一条待写回的行内改写。"""

    doc_ref: DocRef
    token: str


def _edits_for_doc(
    root: Path,
    index: SourceIndex,
    entries: list[Entry],
    doc: Path,
    *,
    expand: bool,
    errors: list[str],
    skipped: Counter[str],
) -> tuple[list[DocEdit], dict[int, int]]:
    """一个文档的全部改写 + 每个 sidecar 条目解析出的新行号（用于回写 last_line）。"""
    doc_name = doc.relative_to(root).as_posix()
    current = iter_doc_refs(doc, root=root)

    # 1) 纯行号引用：identity 来自 sidecar（(doc, 指纹, 行内序号) → 条目）
    by_key: dict[tuple[str, str, int], list[DocRef]] = {}
    for doc_ref in current:
        if doc_ref.ref.symbol is None:
            by_key.setdefault(doc_ref.key, []).append(doc_ref)
    side: dict[tuple[str, str, int], list[Entry]] = {}
    for entry in entries:
        if entry.doc == doc_name:
            side.setdefault(entry.key, []).append(entry)

    edits: list[DocEdit] = []
    resolved: dict[int, int] = {}
    for key, refs in by_key.items():
        mapped = side.get(key, [])
        if len(mapped) != len(refs):
            errors.append(
                f"{doc_name}:{refs[0].line_no} → 这一行在 seed 之后改过（引用 {len(refs)} 条，"
                f"sidecar 记着 {len(mapped)} 条）：先跑 `docfix seed`"
            )
            continue
        for doc_ref, entry in zip(refs, mapped, strict=True):
            if entry.kind == "skip":
                skipped["line-ambiguous"] += 1
                continue
            try:
                line = resolve_entry(root, index, entry)
            except DocfixError as exc:
                errors.append(str(exc))
                continue
            resolved[id(entry)] = line
            token = rewrite_token(doc_ref.ref, line, entry.span)
            if token != doc_ref.ref.token:
                edits.append(DocEdit(doc_ref, token))

    # 2) 符号优先的引用：映射就是 AST，不需要 sidecar。
    #    **宽松**：解析不了的（pytest node id、历史遗留的裸名）跳过并计数——本仓库文档里
    #    `path.py::name` 早就在当 node id / 方法名用，把它们当硬错误会让门禁误报，而误报的
    #    门禁会被绕过。能解析的必须落在真实定义上；展开形式还要求数字等于定义行。
    for doc_ref in current:
        ref = doc_ref.ref
        if ref.symbol is None:
            continue
        target, status = resolve_target(root, ref.path)
        if target is None:
            skipped[f"symbol-{status}"] += 1
            continue
        matches = index.find(target, ref.symbol)
        if len(matches) != 1:
            skipped["symbol-unknown" if not matches else "symbol-ambiguous"] += 1
            continue
        if ref.start is None:
            if not expand:
                skipped["symbol-form"] += 1
                continue
            token = rewrite_token(ref, matches[0].start, 0)
        else:
            token = rewrite_token(ref, matches[0].start, 0)
        if token != ref.token:
            edits.append(DocEdit(doc_ref, token))
    return edits, resolved


def refs(root: Path, *, expand: bool, check: bool) -> int:
    """按 sidecar 重新解析并原地改写；幂等（第二遍零改动），解析不了一律失败。"""
    entries = load_sidecar(root)
    index = SourceIndex(root)
    errors: list[str] = []
    skipped: Counter[str] = Counter()
    plans: list[tuple[Path, str]] = []
    total = 0
    resolved: dict[int, int] = {}

    for doc in markdown_files(root):
        edits, doc_resolved = _edits_for_doc(
            root, index, entries, doc, expand=expand, errors=errors, skipped=skipped
        )
        resolved.update(doc_resolved)
        if not edits:
            continue
        total += len(edits)
        text = doc.read_text(encoding="utf-8")
        lines = text.splitlines(keepends=True)
        for edit in sorted(
            edits, key=lambda edit: (edit.doc_ref.line_no, edit.doc_ref.ref.begin), reverse=True
        ):
            doc_ref = edit.doc_ref
            line = lines[doc_ref.line_no - 1]
            lines[doc_ref.line_no - 1] = (
                line[: doc_ref.ref.begin] + edit.token + line[doc_ref.ref.finish :]
            )
        new_text = "".join(lines)
        if new_text == text:
            continue
        plans.append((doc, new_text))

    for line in errors:
        print(f"FAIL {line}", file=sys.stderr)
    if errors:
        print(f"\ndocfix refs：{len(errors)} 条无法解析，一个文件都没写", file=sys.stderr)
        return 1

    if check:
        for doc, _text in plans:
            print(f"DRIFT {doc.relative_to(root).as_posix()}")
        if plans:
            print(
                f"docfix refs --check：{total} 条引用会更新（{len(plans)} 个文档）", file=sys.stderr
            )
            return 1
        print("docfix refs --check：没有漂移")
        return 0

    changed = 0
    for doc, new_text in plans:
        doc.write_text(new_text, encoding="utf-8")
        changed += 1
        print(f"UPDATE {doc.relative_to(root).as_posix()}")
    touched = False
    for entry in entries:
        new_line = resolved.get(id(entry))
        if new_line is not None and new_line != entry.last_line:
            # frozen dataclass：用字典重建，保持 sidecar 里记录的行号是「上次写出的那一行」
            idx = entries.index(entry)
            entries[idx] = replace(entry, last_line=new_line)
            touched = True
    if touched and dump_sidecar(root, entries):
        print(f"UPDATE {SIDECAR}（last_line）")
    print(
        f"docfix refs：{total} 条引用更新（{changed} 个文档）" if total else "docfix refs：没有漂移"
    )
    if skipped:
        detail = " / ".join(f"{name} {count}" for name, count in sorted(skipped.items()))
        print(f"docfix refs：跳过 {detail}（不属于本工具的映射；门禁同样跳过）")
    return 0


# ---------------------------------------------------------------------------
# tables
# ---------------------------------------------------------------------------


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_separator(line: str) -> bool:
    cells = _cells(line)
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", cell) for cell in cells if cell)


def _line_cell(cells: list[str]) -> tuple[int, int] | None:
    if len(cells) < 2:
        return None
    match = LINE_CELL.match(cells[1])
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)) if match.group(2) else int(match.group(1))


def _page_dir(root: Path, lines: list[str]) -> Path | None:
    """模块页的目录：取**一级标题**里 `src/...`（目录或单文件）的父目录。"""
    for line in lines:
        if not line.startswith("# "):
            continue
        match = HEADING_PY.search(line) or HEADING_PY_TOKEN.search(line)
        if match is None:
            return None
        candidate = root / match.group(1)
        return candidate if candidate.is_dir() else candidate.parent
    return None


def _resolve_page_file(root: Path, raw: str) -> Path | None:
    """模块页小节标题写的 `.py` 文件（与 gate-docs.py 同一套解析）。"""
    target, status = resolve_target(root, raw)
    return target if status == "ok" else None


def tables(root: Path, *, check: bool) -> int:
    """重算行数列与符号表行号列（按行号排序）；散文列一格不碰。幂等。"""
    index = SourceIndex(root)
    updates: list[tuple[Path, str]] = []
    errors: list[str] = []
    unresolved_rows = 0
    unlisted = 0

    # (a) 模块索引的行数表
    module_index = root / MODULE_INDEX
    if module_index.is_file():
        original = module_index.read_text(encoding="utf-8").splitlines(keepends=True)
        lines = list(original)
        for position, line in enumerate(lines):
            match = MODULE_ROW.match(line.rstrip("\n"))
            if match is None:
                continue
            source = root / match.group(2)
            if not source.is_file():
                errors.append(
                    f"{MODULE_INDEX}:{position + 1} → 表里的源文件不存在：{match.group(2)}"
                )
                continue
            real = len(_source_lines(source))
            if str(real) != match.group(3):
                lines[position] = f"{match.group(1)}{real}{match.group(4)}" + (
                    "\n" if line.endswith("\n") else ""
                )
        if lines != original:
            updates.append((module_index, "".join(lines)))

    # (b) 模块页：文件行数表 + 符号表（行号列 + 按行号排序）
    module_dir = root / MODULES_DIR
    for page in sorted(module_dir.glob("*.md")) if module_dir.is_dir() else []:
        if page.name == "README.md":
            continue
        original = page.read_text(encoding="utf-8").splitlines(keepends=True)
        lines = list(original)
        page_dir = _page_dir(root, lines)
        current_file: Path | None = None
        in_fence = False
        position = 0
        while position < len(lines):
            line = lines[position]
            if line.lstrip().startswith(FENCE):
                in_fence = not in_fence
                position += 1
                continue
            if in_fence:
                position += 1
                continue
            heading = HEADING.match(line)
            if heading is not None:
                match = HEADING_PY.search(line) or HEADING_PY_TOKEN.search(line)
                # Same rule as gate-docs' `check_module_symbol_tables`: a section heading
                # without a `.py` keeps the file named by the module page's heading (most
                # pages say `# runner.py — ...` and `## 2. 符号表`, not a `.py` on every
                # section). Resetting here made their symbol tables permanently "unresolved".
                if match is not None:
                    current_file = _resolve_page_file(root, match.group(1))
                position += 1
                continue
            if not line.strip().startswith("|") or not _is_table_start(lines, position):
                position += 1
                continue
            header = _cells(line)
            data_start = position + 2
            data_end = data_start
            while data_end < len(lines) and lines[data_end].strip().startswith("|"):
                data_end += 1
            if header[:2] == ["文件", "行数"] and page_dir is not None:
                for row in range(data_start, data_end):
                    match = FILE_ROW.match(lines[row].rstrip("\n"))
                    if match is None:
                        continue
                    source = (page_dir / match.group(2)).resolve()
                    if not source.is_file():
                        continue
                    real = len(_source_lines(source))
                    if str(real) != match.group(3):
                        lines[row] = f"{match.group(1)}{real}{match.group(4)}" + (
                            "\n" if lines[row].endswith("\n") else ""
                        )
            elif header[:1] and header[0] in SYMBOL_HEADERS and current_file is not None:
                rows: list[tuple[int, int, str]] = []
                listed: set[str] = set()
                for row in range(data_start, data_end):
                    cells = _cells(lines[row])
                    symbol = SYMBOL_CELL.match(cells[0]) if cells else None
                    span = _line_cell(cells)
                    if symbol is None or span is None:
                        unresolved_rows += 1
                        rows.append((10**9, row, lines[row]))
                        continue
                    matches = index.find(current_file, symbol.group(1))
                    if len(matches) != 1:
                        unresolved_rows += 1
                        rows.append((span[0], row, lines[row]))
                        continue
                    listed.add(symbol.group(1))
                    new_start = matches[0].start
                    new_end = new_start + (span[1] - span[0])
                    if (new_start, new_end) != span:
                        cells[1] = (
                            f"{new_start}-{new_end}" if new_end != new_start else str(new_start)
                        )
                        lines[row] = "| " + " | ".join(cells) + " |\n"
                    rows.append((new_start, row, lines[row]))
                directed = sorted(rows, key=lambda item: (item[0], item[1]))
                for offset, (_, _row, text) in enumerate(directed):
                    lines[data_start + offset] = text
                unlisted += sum(
                    1 for binding in index.top_level(current_file) if binding.name not in listed
                )
            position = data_end
        if lines != original:
            updates.append((page, "".join(lines)))

    for line in errors:
        print(f"FAIL {line}", file=sys.stderr)
    if errors:
        return 1
    if check:
        for path, _text in updates:
            print(f"DRIFT {path.relative_to(root).as_posix()}")
        if updates:
            print(f"docfix tables --check：{len(updates)} 个文档会更新", file=sys.stderr)
            return 1
        print("docfix tables --check：没有漂移")
        return 0
    for path, text in updates:
        path.write_text(text, encoding="utf-8")
        print(f"UPDATE {path.relative_to(root).as_posix()}")
    print(
        f"docfix tables：{len(updates)} 个文档更新；符号表未解析 {unresolved_rows} 行（保留原样）；"
        f"AST 里未列出的顶层符号 {unlisted} 个（只报告，不补行）"
    )
    return 0


def _is_table_start(lines: list[str], position: int) -> bool:
    return position + 1 < len(lines) and _is_separator(lines[position + 1])


# ---------------------------------------------------------------------------
# check（唯一校验路径）
# ---------------------------------------------------------------------------


def check(root: Path) -> int:
    """委派给 gate-docs.py：这里不是第二个门禁，只是同一个入口的别名。"""
    gate = root / GATE
    if not gate.is_file():
        print(f"docfix check：找不到 {GATE}", file=sys.stderr)
        return 2
    completed = subprocess.run(
        [sys.executable, str(gate), "--root", str(root)],
        check=False,
        text=True,
        cwd=str(root),
    )
    return completed.returncode


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="文档生成器：行号引用、行数表、符号表")
    parser.add_argument(
        "--root", type=Path, default=REPO_ROOT, help="仓库根目录（默认是本脚本的上一级）"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="扫描 docs，把每条引用的锚点写进 .refs.json")
    refs_parser = sub.add_parser("refs", help="按 sidecar 重新解析并改写行号（幂等）")
    refs_parser.add_argument(
        "--expand", action="store_true", help="把 `path.py::sym` 展开成带行号形式"
    )
    refs_parser.add_argument("--check", action="store_true", help="只报告漂移，不写盘")
    tables_parser = sub.add_parser("tables", help="重算行数表与符号表行号列")
    tables_parser.add_argument("--check", action="store_true", help="只报告漂移，不写盘")
    sub.add_parser("check", help="委派给 scripts/gate-docs.py")
    args = parser.parse_args(argv)

    root: Path = args.root.resolve()
    if not (root / "docs").is_dir():
        print(f"根目录下找不到 docs/：{root}", file=sys.stderr)
        return 2
    try:
        if args.command == "seed":
            return seed(root)
        if args.command == "refs":
            return refs(root, expand=args.expand, check=args.check)
        if args.command == "tables":
            return tables(root, check=args.check)
        return check(root)
    except DocfixError as exc:
        print(f"docfix: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
