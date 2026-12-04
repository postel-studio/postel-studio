#!/usr/bin/env python3
"""层依赖门禁：把 02-layers 的「只能向下 import」落成可执行检查（S4.5，结掉 U5）。

**为什么需要它**：`docs/codemap/02-layers.md §4` 早就写了一段「可执行检查」的代码片段，但它
一直只是**文档里的片段**——没有任何东西会跑它。规则不跑就会腐烂：S2 用函数内 import 绕过环
（T14）、S3 差点让 `repository` 反向 import `app`，都是靠 review 才拦下来的。这篇文档自己写着
「若层数继续变多，应把它固化进门禁」——层数已经 5 层、模块 14 个了。

与文档片段的三点差异：

1. **双向检查**：既查「向上/环 import」，也查「新模块有没有登记层」——不登记的模块等于
   没有规则（文档片段只查前者，新文件可以静默逃逸）。
2. **`import x` 与 `from x import y` 都查**（文档片段只看 `ImportFrom`）。
3. **违例带行号与原因**，且把「为什么这条边禁止」写进行输出（照着改的人不需要再翻文档）。

用法：

    python scripts/gate-layers.py              # 检查整个仓库
    python scripts/gate-layers.py --root DIR   # 检查指定根目录（测试用）

退出码：0 = 通过；1 = 有违例；2 = 用法错误 / 根目录不对。
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

# C06：登记表按层拆在 `scripts/layer_tables/` 里，这里只做装配。
# 用 `Path(__file__)` + sys.path 加载兄弟包，这样「作为脚本跑」与
# 「`spec_from_file_location` exec 一份」两种调用方式都成立（tests/test_runtime_purity.py 用后者）。
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from layer_tables import (  # noqa: E402
    LAYERS_L0_GITHUB,
    LAYERS_L0_REMOTE,
    LAYERS_L0_RUNTIME,
    LAYERS_L0_STORAGE,
    LAYERS_L1,
    LAYERS_L2,
    LAYERS_L3_HANDLERS,
    LAYERS_L3_PROTOCOL,
    LAYERS_L4,
    LAYERS_PACKAGES,
)

# 合并顺序 = 原 LAYERS 的书写顺序；今天没有重复键（C06 前已核对），所以值与顺序都不变。
LAYERS: dict[str, tuple[str, ...]] = {
    **LAYERS_L0_STORAGE,
    **LAYERS_L0_RUNTIME,
    **LAYERS_L0_REMOTE,
    **LAYERS_L0_GITHUB,
    **LAYERS_L1,
    **LAYERS_L2,
    **LAYERS_L3_HANDLERS,
    **LAYERS_L3_PROTOCOL,
    **LAYERS_L4,
    **LAYERS_PACKAGES,
}


def imports_of(path: Path) -> list[tuple[int, str]]:
    """返回 `(行号, 被 import 的模块路径)`：**已展开** `from x import y` 这种写法。

    为什么必须展开：`from postel_studio.api import app` 的 `node.module` 只到
    `postel_studio.api`，真正越界的是被 import 的 **子模块 `app`**（T14 那条边的常见写法）。
    只比对 `node.module` 会漏掉它——文档片段里原来的 `any(f in a.name …)` 就是在补这一刀。

    已知的近似：`from X import Y` 之后再用 `Y.Z` 这种**跨行**越界抓不到（只展开一层）。
    这条不做，是因为要抓它就得做符号表分析，而层规则里真正要防的边都是一层内的直接 import。
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            out.append((node.lineno, node.module))
            out.extend(
                (node.lineno, f"{node.module}.{alias.name}")
                for alias in node.names
                if alias.name != "*"
            )
        elif isinstance(node, ast.Import):
            out.extend((node.lineno, alias.name) for alias in node.names)
    return out


def violations_for(rel: str, path: Path, forbidden: tuple[str, ...]) -> list[str]:
    bad: list[str] = []
    for lineno, module in imports_of(path):
        for prefix in forbidden:
            if module == prefix or module.startswith(prefix + "."):
                bad.append(
                    f"{rel}:{lineno} → import {module}（禁止：{prefix}，层规则见 02-layers §2）"
                )
                break
    return bad


def run(root: Path) -> int:
    package = root / "src" / "postel_studio"
    if not package.is_dir():
        print(f"找不到包目录：{package}", file=sys.stderr)
        return 2
    problems: list[str] = []
    present = {
        str(p.relative_to(package)): p
        for p in sorted(package.rglob("*.py"))
        if "__pycache__" not in p.parts
    }
    # 1) 新模块必须登记层（不登记 = 逃逸）
    for rel in sorted(present):
        if rel not in LAYERS:
            problems.append(f"{rel} → 未登记层依赖：在 gate-layers.py 的 LAYERS 里声明它的禁止项")
    # 2) 已登记的模块不许向上/成环
    for rel in sorted(present):
        forbidden = LAYERS.get(rel)
        if forbidden:
            problems.extend(violations_for(rel, present[rel], forbidden))
    for line in problems:
        print(f"FAIL {line}")
    if problems:
        print(f"\n层依赖门禁未通过：{len(problems)} 处违例", file=sys.stderr)
        return 1
    print(f"✅ 层依赖门禁通过（{len(present)} 个模块，{len(LAYERS)} 条登记）")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="层依赖门禁：只允许向下 import，且新模块必须登记")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="仓库根目录（默认是本脚本的上一级）",
    )
    args = parser.parse_args(argv)
    return run(args.root)


if __name__ == "__main__":
    sys.exit(main())
