#!/usr/bin/env python3
"""规格脚手架与**渲染出来的**证据块（C12 的第二半）。

**为什么需要它。** 09 §3.4 要求规格自报证据，于是历史上每份规格都**粘**一次门禁尾巴；C07 把
计数换成了可复跑的命令（`scripts/evidence.py <slice>` + digest），但**没有人写那个块**——所以
agent 还是手抄：抄一次，下一次 rebase 就过期，然后多一个「刷新证据」的提交（C02–C05 各有 1–2 个，
零产品价值；最近 300 个提交里 58 个是这一类）。

本脚本把那份手抄变成一次渲染：

    python scripts/spec.py new C13 "the next chore"   # 生成带必备章节的骨架，拒绝已存在的 ID
    python scripts/spec.py render C13                 # 只填 <!-- evidence:begin/end --> 之间

**契约：**

- `render` 读的是**命令**，不是记忆：digest 来自 `scripts/evidence.py`（registry 不存在时如实说
  "no registry"，绝不编）、提交范围与 diffstat 来自 `git`、反向注入条数来自
  `tests/test_reverse_checks.py`、验收清单计数来自 `tools/acceptance/u00_coverage.mjs`（存在才跑）。
- **块外一个字节都不动**；同一个树连跑两次逐字节相同（`--check` 只报告不写）。
- 块本身是生成的：数字是输出，不是人写的（[`CONTRIBUTING.md`](../../CONTRIBUTING.md) 的
  「证据：不贴数字，贴命令」）；`red-before` 是例外——它贴的是**被修掉的那个失败**，手写。

退出码：0 = 写入成功 / 无变化；1 = 规格形状不对、ID 已存在、或证据命令失败（块仍如实写入）；
2 = 用法错误。
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ISSUES = Path("docs/design/issues")
EVIDENCE = Path("scripts/evidence.py")
REGISTRY_DIR = Path("scripts/evidence")
REVERSE_CHECKS = Path("tests/test_reverse_checks.py")
CHECKLIST = Path("tools/acceptance/u00_coverage.mjs")
BEGIN = "<!-- evidence:begin -->"
END = "<!-- evidence:end -->"
SPEC_ID = re.compile(r"[A-Za-z]+\d+[a-z]?")

TEMPLATE = """# {id} · {title}

- **Type** {kind} · **Size** ? · **Branch** `{branch}` · **Depends on** ?.
- **Write scope**: ?（**不**改的东西也写清楚：`src/` / schema / 依赖 / CI）
- **User path**: 一句话：用户能看到什么（纯 chore 就写「无运行时变化，变化在下一刀的成本上」）。

## 1. Symptom (measured on `?`, …)

**要测出来的问题**，不是形容词。写清楚：在哪棵树上、用哪条命令、看到什么数字，以及**为什么它
会重复发生**（不是"这次写错了"，而是"这个形状每次都会错"）。

## 2. Decisions

> **D1 — …** 选了什么、为什么、代价是什么。被推翻的方案单独一行，别藏在正文里。

### Rejected alternatives

| option | why not |
|---|---|
| ? | ? |

## 3. Acceptance → test mapping

| # | Acceptance criterion | Test / command |
|---|---|---|
| 1 | ? | `tests/test_?.py::test_?` |

## 4. Boundary matrix (what this slice does not touch)

| area | boundary |
|---|---|
| `src/` | ? |

## 5. Red-before (09 §3.4: the failing output is evidence, not a summary)

```text
（贴修复前**真实**的失败输出；这一段是手写的：修好之后没法再生成。不要贴通过的计数——那个
 由下面的 evidence 块渲染。）
```

## 6. Evidence

<!-- evidence:begin -->
<!-- evidence:end -->

## 7. Not done / open questions

- ?
"""


class SpecError(Exception):
    """规格形状不对 / ID 已存在：打印后退出 1。"""


def issue_dir(root: Path) -> Path:
    return root / ISSUES


def find_spec(root: Path, spec_id: str) -> Path | None:
    """按 ID 找规格：`<ID>-*.md` 或 `<ID>.md`（大小写不敏感，只认文件名前缀）。"""
    directory = issue_dir(root)
    if not directory.is_dir():
        return None
    wanted = spec_id.upper()
    matches = [
        path
        for path in sorted(directory.glob("*.md"))
        if path.name.upper() == f"{wanted}.MD" or path.name.upper().startswith(f"{wanted}-")
    ]
    if len(matches) > 1:
        names = ", ".join(path.name for path in matches)
        raise SpecError(f"{spec_id} 对应多个规格文件：{names}")
    return matches[0] if matches else None


def slugify(title: str) -> str:
    """ASCII slug（中文标题请显式给 `--slug`）：`The Next Chore!` → `the-next-chore`。"""
    ascii_only = title.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_only.lower()).strip("-")


def cmd_new(root: Path, spec_id: str, title: str, *, slug: str, kind: str) -> int:
    if not SPEC_ID.fullmatch(spec_id):
        raise SpecError(f"ID 形状不对：{spec_id!r}（形如 C13 / D04b / U09）")
    existing = find_spec(root, spec_id)
    if existing is not None:
        raise SpecError(f"{spec_id} 已经存在：{existing.relative_to(root).as_posix()}")
    chosen = slug or slugify(title)
    if not chosen:
        raise SpecError(
            "标题里没有可用的 ASCII slug：给 `--slug <ascii-slug>`（文件名要能在 shell 里打）"
        )
    path = issue_dir(root) / f"{spec_id}-{chosen}.md"
    if path.exists():  # pragma: no cover - find_spec 已覆盖同名 ID，这里只防 slug 撞名
        raise SpecError(f"文件已经存在：{path.relative_to(root).as_posix()}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        TEMPLATE.format(
            id=spec_id,
            title=title,
            kind=kind,
            branch=f"{kind.split()[0] if kind else 'chore'}/{spec_id.lower()}",
        ),
        encoding="utf-8",
    )
    print(f"spec.py new：{path.relative_to(root).as_posix()}")
    print("下一步：填 §1–§5，然后 `python scripts/spec.py render " + spec_id + "` 生成证据块")
    return 0


# ---------------------------------------------------------------------------
# 渲染：每个数字都来自一条命令
# ---------------------------------------------------------------------------


def _run(
    argv: list[str], *, root: Path, timeout: int = 900, locale_c: bool = False
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=str(root),
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
        env={
            **os.environ,
            "NO_COLOR": "1",
            "TERM": "dumb",
            "COLUMNS": "100",
            "PYTHONHASHSEED": "0",
            "UV_OFFLINE": "1",
            # git 的错误/提示是本地化的：钉成 C 只是为了让块里的字节可复现
            **({"LC_ALL": "C", "LANG": "C"} if locale_c else {}),
        },
    )


def _evidence_lines(root: Path, spec_id: str) -> tuple[list[str], bool]:
    """跑该切片的证据命令（有 registry 才跑），返回（块里的行，是否全过）。"""
    slice_name = spec_id.lower()
    registry = root / REGISTRY_DIR / f"{slice_name}.toml"
    script = root / EVIDENCE
    if not registry.is_file():
        return [f"no registry: {REGISTRY_DIR.as_posix()}/{slice_name}.toml"], True
    if not script.is_file():  # pragma: no cover - 仓库里一定有
        return [f"evidence: no script: {EVIDENCE.as_posix()}"], True
    completed = _run([sys.executable, str(script), slice_name], root=root)
    # 只留判定区（`[n/m] cmd — PASS`、缩进的细节行、digest）；标题四行是固定噪声
    lines = completed.stdout.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("[")), len(lines))
    kept = [line for line in lines[start:] if line.strip()]
    if completed.returncode != 0:
        kept.append(f"evidence: exit {completed.returncode}（有一条命令失败，块照实写）")
    return kept or ["evidence: （命令没有输出判定行）"], completed.returncode == 0


def _git_lines(root: Path, base: str, head: str) -> tuple[list[str], list[str], str | None]:
    """提交范围 + diffstat；不在 git 仓库里就如实说（不编）。"""
    try:
        log = _run(
            ["git", "log", "--oneline", f"{base}..{head}"], root=root, timeout=60, locale_c=True
        )
        diff = _run(
            ["git", "diff", "--stat", f"{base}...{head}"], root=root, timeout=120, locale_c=True
        )
    except (OSError, subprocess.TimeoutExpired) as exc:  # pragma: no cover - git 缺失时
        return [], [], f"git 不可用：{exc}"
    if log.returncode != 0 or diff.returncode != 0:
        detail = (log.stderr or diff.stderr).strip().splitlines()
        return [], [], f"git 失败：{detail[0] if detail else '未知原因'}"
    log_lines = log.stdout.strip().splitlines() or [f"（没有提交：这一刀已经在 {base} 里）"]
    diff_lines = diff.stdout.strip().splitlines() or [f"（没有差异：{base}...{head}）"]
    return log_lines, diff_lines, None


def _checklist_line(root: Path) -> str:
    """验收清单计数：`tools/acceptance/u00_coverage.mjs` 存在才跑（它要 Chrome，缺了就 SKIP）。"""
    script = root / CHECKLIST
    if not script.is_file():
        return f"checklist: {CHECKLIST.as_posix()} 不存在（跳过）"
    try:
        completed = _run(["node", str(script)], root=root, timeout=180)
    except (OSError, subprocess.TimeoutExpired):
        return f"checklist: {CHECKLIST.as_posix()} 存在，但 node 跑不起来（未计）"
    output = completed.stdout + completed.stderr
    ok = output.count("✓")
    bad = output.count("✗")
    return (
        f"checklist: {ok}/{ok + bad} ✓ from {CHECKLIST.as_posix()}（exit {completed.returncode}）"
    )


def _reverse_injection_line(root: Path) -> str:
    """`tests/test_reverse_checks.py` 的 `INJECTIONS` 条数（AST，不执行测试）。"""
    path = root / REVERSE_CHECKS
    if not path.is_file():
        return f"reverse-injection: {REVERSE_CHECKS.as_posix()} 不存在"
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, SyntaxError) as exc:  # pragma: no cover - 文件坏掉时
        return f"reverse-injection: 解析不了 {REVERSE_CHECKS.as_posix()}（{exc}）"
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            value: ast.expr = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names = [node.target.id]
            value = node.value
        else:
            continue
        if "INJECTIONS" in names and isinstance(value, (ast.Tuple, ast.List)):
            return f"reverse-injection: {len(value.elts)} entries in {REVERSE_CHECKS.as_posix()}"
    return f"reverse-injection: {REVERSE_CHECKS.as_posix()} 里找不到 INJECTIONS"


def render_block(root: Path, spec_id: str, *, base: str, head: str) -> tuple[str, bool]:
    """块正文（不含两行标记）。返回（正文，证据是否全过）。"""
    evidence, passed = _evidence_lines(root, spec_id)
    log_lines, diff_lines, git_error = _git_lines(root, base, head)
    lines: list[str] = [
        f"<!-- 由 `python scripts/spec.py render {spec_id} --base {base} --head {head}` 生成；"
        "不要手改（09 §3.4）。 -->",
        "```text",
        f"$ uv run python scripts/evidence.py {spec_id.lower()}",
        *evidence,
        "",
        f"$ git log --oneline {base}..{head}",
        *(log_lines if git_error is None else [git_error]),
        "",
        f"$ git diff --stat {base}...{head}",
        *(diff_lines if git_error is None else ["（见上）"]),
        _checklist_line(root),
        _reverse_injection_line(root),
        "```",
    ]
    return "\n".join(lines) + "\n", passed


def _replace_block(text: str, block: str, *, spec_id: str) -> str:
    lines = text.splitlines(keepends=True)
    begins = [i for i, line in enumerate(lines) if line.strip() == BEGIN]
    ends = [i for i, line in enumerate(lines) if line.strip() == END]
    if len(begins) != 1 or len(ends) != 1 or begins[0] >= ends[0]:
        raise SpecError(
            f"{spec_id} 的 evidence 标记不对（要恰好一对 {BEGIN} / {END}，begin 在前）："
            f"begin {len(begins)} / end {len(ends)}"
        )
    return "".join(lines[: begins[0] + 1]) + block + "".join(lines[ends[0] :])


def cmd_render(root: Path, spec_id: str, *, base: str, head: str, check: bool) -> int:
    path = find_spec(root, spec_id)
    if path is None:
        raise SpecError(f"找不到 {spec_id} 的规格（{ISSUES.as_posix()}/{spec_id}-*.md）")
    text = path.read_text(encoding="utf-8")
    block, passed = render_block(root, spec_id, base=base, head=head)
    new_text = _replace_block(text, block, spec_id=spec_id)
    if new_text == text:
        print(f"spec.py render：{path.relative_to(root).as_posix()} 没有变化")
        return 0 if passed else 1
    if check:
        print(f"DRIFT {path.relative_to(root).as_posix()}：evidence 块会变")
        return 1
    path.write_text(new_text, encoding="utf-8")
    print(f"spec.py render：{path.relative_to(root).as_posix()} 证据块已渲染")
    if not passed:
        print("spec.py render：证据命令没有全过（块已如实写入）", file=sys.stderr)
        return 1
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="规格脚手架 + 渲染出来的证据块")
    parser.add_argument(
        "--root", type=Path, default=REPO_ROOT, help="仓库根目录（默认是本脚本的上一级）"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    new_parser = sub.add_parser("new", help="生成 docs/design/issues/<ID>-<slug>.md 骨架")
    new_parser.add_argument("id", help="切片 ID，形如 C13 / D04b")
    new_parser.add_argument("title", help="标题（英文标题才能自动出 slug）")
    new_parser.add_argument("--slug", default="", help="文件名里的 slug（中文标题时给）")
    new_parser.add_argument("--kind", default="chore", help="Type 一栏，默认 chore")

    render_parser = sub.add_parser("render", help="只重写 evidence 块")
    render_parser.add_argument("id", help="切片 ID")
    render_parser.add_argument("--base", default="origin/main", help="提交范围的下界")
    render_parser.add_argument("--head", default="HEAD", help="提交范围的上界")
    render_parser.add_argument("--check", action="store_true", help="只报告漂移，不写盘")

    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    if not (root / "docs").is_dir():
        print(f"根目录下找不到 docs/：{root}", file=sys.stderr)
        return 2
    try:
        if args.command == "new":
            return cmd_new(root, args.id, args.title, slug=args.slug, kind=args.kind)
        return cmd_render(root, args.id, base=args.base, head=args.head, check=args.check)
    except SpecError as exc:
        print(f"spec.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
