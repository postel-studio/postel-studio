"""C06 · 三份 append-only 文件的装配锁。

拆开之后，"没丢东西"不能只靠人眼：这里把三个不变量写成关系断言，而不是把总数写死——
合法的追加（新注入 / 新陷阱 / 新模块）不会让测试红，装配断了（少一个 family、漏一个页、
索引与页对不上、某条层登记没被合并）才会红。

三个不变量：

1. `tests.reverse_checks.INJECTIONS` 恰好等于各 family 的并集：条数相加、id 不重复、
   target 仍指向真实存在的测试文件。
2. `docs/codemap/06-pitfalls/` 的每一页都在索引里；每个 `T\\d+` 标题都在索引的 T 表里指向
   同一页；所有被别的文档链接的锚点（以及正文里点名的 `T<n>`）都能在某个页上解析。
3. `scripts/gate-layers.py` 的 `LAYERS` 恰好覆盖 `src/postel_studio/` 下的每个模块，
   各层数据模块的键互不重叠，且门禁进程自己打印出来的数字与装配结果一致。
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
PITFALL_INDEX = REPO_ROOT / "docs" / "codemap" / "06-pitfalls.md"
PITFALL_DIR = REPO_ROOT / "docs" / "codemap" / "06-pitfalls"
SOURCE_ROOT = REPO_ROOT / "src" / "postel_studio"
GATE_LAYERS = REPO_ROOT / "scripts" / "gate-layers.py"

LAYER_PARTS = (
    "L0_STORAGE",
    "L0_RUNTIME",
    "L0_REMOTE",
    "L0_GITHUB",
    "L1",
    "L2",
    "L3_HANDLERS",
    "L3_PROTOCOL",
    "L4",
    "PACKAGES",
)

LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)")
T_HEADING = re.compile(r"^### T(\d+)", re.MULTILINE)
T_MENTION = re.compile(r"\bT(\d+)\b")
INDEX_ROW = re.compile(r"^\| T(\d+) \| (.+) \|$", re.MULTILINE)
PAGE_LINK = re.compile(r"06-pitfalls/([A-Za-z0-9_-]+)\.md")


def _load(path: Path, name: str) -> Any:
    """按文件位置加载一个脚本（与 `tests/test_runtime_purity.py` 加载门禁的方式一致）。"""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, path
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _pitfall_texts() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(PITFALL_DIR.glob("*.md"))}


# ---------------------------------------------------------------- 1. injections


def test_injection_count_equals_the_sum_of_the_families() -> None:
    from tests.reverse_checks import INJECTION_FAMILIES, INJECTIONS

    parts = {name: part for name, part in INJECTION_FAMILIES}
    assert len(parts) == len(INJECTION_FAMILIES), "family 名字重复"
    assert all(part for part in parts.values()), "有空 family——拆分时漏了内容"
    expected = sum(len(part) for part in parts.values())
    assert len(INJECTIONS) == expected, (
        f"装配后 {len(INJECTIONS)} 条 ≠ 各 family 之和 {expected}："
        "`tests/reverse_checks/__init__.py` 漏了或重了模块"
    )
    assert len(INJECTIONS) > 0


def test_injection_ids_are_unique_and_complete() -> None:
    from tests.reverse_checks import INJECTION_FAMILIES, INJECTIONS

    family_ids = [entry[4] for _name, part in INJECTION_FAMILIES for entry in part]
    assembled_ids = [entry[4] for entry in INJECTIONS]
    assert len(family_ids) == len(set(family_ids)), "同一个 id 出现在两个 family 里"
    assert assembled_ids == family_ids, "装配顺序丢了/多了一条"
    assert len(assembled_ids) == len(set(assembled_ids)), "装配后出现重复 id"


def test_every_injection_is_a_five_tuple_and_targets_a_real_test_file() -> None:
    from tests.reverse_checks import INJECTIONS

    for entry in INJECTIONS:
        assert isinstance(entry, tuple) and len(entry) == 5, entry
        assert all(isinstance(part, str) for part in entry), entry
        # `new` 允许是空串（注入 = 删除那段代码）；文件与 target 不能空。
        assert entry[0] and entry[3] and entry[4], entry
        target_file, _, node = entry[3].partition("::")
        assert node, f"target 不是 pytest node id：{entry[3]!r}"
        assert (REPO_ROOT / target_file).is_file(), f"target 指向不存在的测试文件：{entry[3]!r}"


# ---------------------------------------------------------------- 2. pitfalls


def test_every_pitfall_page_is_listed_in_the_index() -> None:
    texts = _pitfall_texts()
    assert texts, "06-pitfalls/ 下没有页"
    indexed = set(PAGE_LINK.findall(PITFALL_INDEX.read_text(encoding="utf-8")))
    on_disk = {Path(name).stem for name in texts}
    assert on_disk == indexed, f"索引与页对不上：磁盘 {sorted(on_disk)} / 索引 {sorted(indexed)}"


def test_pitfall_headings_match_the_index_t_table() -> None:
    gate = _load(REPO_ROOT / "scripts" / "gate-docs.py", "c06_gate_docs_pitfalls")
    texts = _pitfall_texts()

    headings: dict[int, set[str]] = {}
    for name, text in texts.items():
        for line in text.splitlines():
            if line.startswith("### T"):
                number = int(T_HEADING.match(line + "\n").group(1))  # type: ignore[union-attr]
                headings.setdefault(number, set()).add(Path(name).stem)
        assert len(set(T_HEADING.findall(text))) == len(T_HEADING.findall(text)), (
            f"{name} 同一页里出现重复的 T 号"
        )

    index = PITFALL_INDEX.read_text(encoding="utf-8")
    table: dict[int, set[str]] = {}
    for number, pages in INDEX_ROW.findall(index):
        table.setdefault(int(number), set()).update(PAGE_LINK.findall(pages))
    assert set(table) == set(headings), (
        f"索引 T 表与页里标题的 T 号集合不同："
        f"缺 {sorted(set(headings) - set(table))} / 多 {sorted(set(table) - set(headings))}"
    )
    for number in sorted(headings):
        assert table[number] == headings[number], (
            f"T{number} 的索引行指向 {sorted(table[number])}，实际在 {sorted(headings[number])}"
        )
    # 每个页都必须至少有一个 T 标题（防止拆出空页/把内容落在索引里）
    for name, text in texts.items():
        assert T_HEADING.search(text), f"{name} 没有 T 条目"
    assert gate is not None  # 加载成功即可；锚点算法由 gate-docs 自己的检查负责


def test_every_referenced_pitfall_anchor_resolves() -> None:
    gate = _load(REPO_ROOT / "scripts" / "gate-docs.py", "c06_gate_docs_anchors")
    slug, headings_of = gate.slug, gate.headings_of
    del slug

    checked = 0
    for md in sorted((REPO_ROOT / "docs").rglob("*.md")):
        for _line_no, line in gate._without_code(md.read_text(encoding="utf-8")):
            for target in LINK.findall(line):
                path_part, _, fragment = target.partition("#")
                if "06-pitfalls" not in path_part or not fragment:
                    continue
                if fragment.startswith(("L", "http")):
                    continue
                dest = (md.parent / path_part).resolve()
                assert dest.is_file(), f"{md}: 链接指向不存在的页：{target}"
                assert fragment in headings_of(dest), (
                    f"{md}: 锚点 #{fragment} 在 {dest.name} 里不存在（T 号被改过/页搬走了）"
                )
                checked += 1
    assert checked > 0, "一条 pitfall 锚点链接都没扫到——检查器本身失效了"


def test_every_t_mention_in_the_docs_has_a_heading() -> None:
    gate = _load(REPO_ROOT / "scripts" / "gate-docs.py", "c06_gate_docs_mentions")
    headings = {
        int(m.group(1))
        for text in _pitfall_texts().values()
        for m in T_HEADING.finditer(text + "\n")
    }
    dangling: dict[str, list[str]] = {}
    for md in sorted((REPO_ROOT / "docs").rglob("*.md")):
        if PITFALL_DIR in md.parents or md == PITFALL_INDEX:
            continue
        for _line_no, line in gate._without_code(md.read_text(encoding="utf-8")):
            for match in T_MENTION.finditer(line):
                number = int(match.group(1))
                if number not in headings:
                    dangling.setdefault(match.group(0), []).append(str(md.relative_to(REPO_ROOT)))
    assert not dangling, f"文档里点名了不存在的陷阱编号：{dangling}"


# ---------------------------------------------------------------- 3. layers


def test_layer_registry_covers_exactly_the_source_modules() -> None:
    gate = _load(GATE_LAYERS, "c06_gate_layers")
    layers = gate.LAYERS
    present = {
        str(path.relative_to(SOURCE_ROOT))
        for path in sorted(SOURCE_ROOT.rglob("*.py"))
        if "__pycache__" not in path.parts
    }
    assert set(layers) == present, (
        f"登记表与源码模块不一致：未登记 {sorted(present - set(layers))} / "
        f"登记了不存在的 {sorted(set(layers) - present)}"
    )


def test_layer_parts_are_disjoint_and_add_up() -> None:
    gate = _load(GATE_LAYERS, "c06_gate_layers_parts")
    seen: dict[str, str] = {}
    total = 0
    for name in LAYER_PARTS:
        part = getattr(gate, f"LAYERS_{name}", None)
        assert isinstance(part, dict) and part, f"缺层数据模块或它为空：LAYERS_{name}"
        total += len(part)
        for rel in part:
            assert rel not in seen, f"{rel} 同时出现在 {seen[rel]} 与 {name}（合并时会静默覆盖）"
            seen[rel] = name
            assert isinstance(part[rel], tuple) and all(isinstance(p, str) for p in part[rel])
    assert total == len(gate.LAYERS), f"各层之和 {total} ≠ 装配后 {len(gate.LAYERS)}"


def test_fast_gate_prints_the_same_numbers() -> None:
    gate = _load(GATE_LAYERS, "c06_gate_layers_run")
    result = subprocess.run(
        [sys.executable, str(GATE_LAYERS)],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    match = re.search(r"(\d+) 个模块，(\d+) 条登记", result.stdout)
    assert match is not None, result.stdout
    present = sum(
        1
        for path in SOURCE_ROOT.rglob("*.py")
        if "__pycache__" not in path.parts and path.is_file()
    )
    assert (int(match.group(1)), int(match.group(2))) == (present, len(gate.LAYERS))
