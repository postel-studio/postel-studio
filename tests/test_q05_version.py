"""Q05 · the version story: two facts, every other mention a **slot** (Q05 D1/D8).

A release is one number with two facts:

- `pyproject.toml:version` — decides the **wheel filename** (what you install);
- `src/postel_studio/__init__.py:__version__` — the **runtime** source of truth (page
  `<meta name="postel-version">`, the footer, `server.json`, the kernel lock).

Every other place that carries the number is a *slot* that must agree with those two the day of the
bump. Until Q05 they were copies, and a copy is a thing that goes stale in silence: the page footer
and the settings pane each had their own `0.2.0`, three test fixtures rendered with it, and the
README claimed the current release was `v0.2.0` long after M4 changed the schema. "Bump the
version" therefore had a hidden second half ("…and update the copies") that nobody could see.

This file makes the second half mechanical:

- `test_pyproject_and_runtime_agree` — the two facts;
- `test_cli_reports_the_version_in_both_forms` — `--version` (Q05 D2) and the `version` subcommand;
- `test_the_page_carries_the_runtime_version_and_no_literal` — the page's two slots, and the
  absence of a literal that could lie;
- `test_current_version_slots_name_the_current_version` — the declared slots (README status line,
  the serve banner the README quotes, the `server.json` sample in the code map);
- `test_no_stale_release_mention_outside_history` — no `vX.Y.Z` claim outside an explicit,
  individually-reasoned allowlist of **historical** documents.

The scan in the last one is deliberately narrow (`v` + three numbers: the form a release claim takes
in prose). `0.3.0` on its own is too ambiguous — dependency pins, protocol versions and SVG path
data all look like it — and a rule that flags those is a rule somebody switches off.

What this file does **not** prove: that the *wheel* carries the right version. That is
`tests/test_q05_packaging.py` (filename, `METADATA`, entry point) and `scripts/accept_q05.py`
(the installed artefact).
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

import postel_studio
from postel_studio.web import assets

REPO_ROOT = Path(__file__).resolve().parents[1]
VERSION = postel_studio.__version__

#: `v` + `major.minor.patch` — the shape a release claim takes in prose. See the module docstring
#: for why the bare number is not used.
RELEASE_MENTION = re.compile(r"\bv\d+\.\d+\.\d+\b")

#: Documentation that is a **record of the past**, not a statement about the current release: slice
#: specs (each freezes what was true when it was written), the prototype HTML, and the capability
#: log. They keep their old numbers on purpose — rewriting history to make a scan green would be
#: the exact dishonesty this slice exists to prevent.
HISTORICAL_GLOBS = (
    "docs/design/issues/",
    "docs/design/prototype/",
    "docs/codemap/04-capabilities.md",
)

#: Surviving old numbers in **current** documents, where the old version is the *subject* of the
#: sentence ("as of S20", "M1–M3 shipped", "upgrading from"). Matched by text, not by line number,
#: so editing around them does not silently disable the check.
HISTORICAL_PHRASES = (
    "截至 S20（`v0.2.0`）",
    "`v0.2.0` on PyPI",
    "upgrading in place from `v0.3.0`/v10 and `v0.2.0`/v7",
    "从 `v0.3.0`/v10 与 `v0.2.0`/v7 原地升级",
)

#: Files that must **state the current version** (Q05 §1 "where the number lives"). Path → the
#: fragments that have to be there, with `{}` for the version.
SLOTS: dict[str, tuple[str, ...]] = {
    "README.md": (
        "Status: **M4 shipped** (`v{}`",
        "Postel Studio 内核 v{} 已启动",
    ),
    "README.zh.md": (
        "状态：**M4 已交付**（`v{}`",
        "Postel Studio 内核 v{} 已启动",
    ),
    "docs/codemap/01-overview.md": ('"version": "{}"',),
}


def _read(relative: str) -> str:
    return (REPO_ROOT / relative).read_text(encoding="utf-8")


def test_pyproject_and_runtime_agree() -> None:
    """The two facts. Everything else in this file is downstream of this equality."""
    project = tomllib.loads(_read("pyproject.toml"))["project"]
    assert project["version"] == VERSION, (
        "pyproject.toml:version（决定 wheel 文件名）与 __init__.__version__（运行时事实源）不一致："
        f"{project['version']!r} vs {VERSION!r}"
    )
    assert re.fullmatch(r"\d+\.\d+\.\d+", VERSION), (
        f"{VERSION!r} 不是三段式版本号：wheel 文件名、`--version` 与文档里的 `vX.Y.Z` 都依赖它"
    )


def test_uv_lock_tracks_the_same_version() -> None:
    """`uv lock` pins the editable package's version too; `--frozen` CI fails if it drifts."""
    lock = _read("uv.lock")
    block = re.search(r'\[\[package\]\]\nname = "postel-studio"\nversion = "([^"]+)"', lock)
    assert block is not None, "uv.lock 里找不到 postel-studio 的 package 段"
    assert block.group(1) == VERSION


def test_cli_reports_the_version_in_both_forms(capsys: pytest.CaptureFixture[str]) -> None:
    """`--version` (Q05 D2) and `version` print the same number and exit 0.

    `--version` goes through `argparse`'s `action="version"`, which exits with `SystemExit(0)` —
    that is why it is asserted with `pytest.raises` and not by return value. A non-zero exit here
    is what a half-installed package looks like to a release probe.
    """
    assert postel_studio.main(["version"]) == 0
    assert capsys.readouterr().out.strip() == VERSION

    with pytest.raises(SystemExit) as excinfo:
        postel_studio.main(["--version"])
    assert excinfo.value.code == 0
    assert capsys.readouterr().out.strip() == VERSION


def test_the_page_carries_the_runtime_version_and_no_literal() -> None:
    """The page's version slots — and the literal that used to sit in them.

    Two slots take `%%VERSION%%` (the footer div and the JS fallback) and one is already injected
    (`#st-version`). The point of asserting **absence** is that a literal is invisible until the
    next bump: `assert "0.2.0" not in INDEX_HTML` is the regression test for the Q05 D1 bug.
    """
    assert assets.INDEX_HTML.count("%%VERSION%%") >= 3, (
        "页面里应有 meta / 页脚 / 设置面板三处版本占位符；少一处就是又写回了字面量"
    )
    assert VERSION not in assets.INDEX_HTML, "页面源码里出现了版本字面量——它下一次 bump 就会撒谎"
    assert "0.2.0" not in assets.INDEX_HTML, "M3 的版本号回到了页面里（Q05 之前的那份副本）"

    page = assets.render_index(
        version=VERSION,
        api_version="1",
        state_root="/tmp/state",
        handshake_ticket="t" * 64,
        ws_path="/gateway/x",
        error_text={"NOT_A_REPO": "不是 git 仓库"},
        unknown_code_text="未知错误",
    )
    assert f'<meta name="postel-version" content="{VERSION}">' in page
    assert f"Postel Studio · {VERSION}</div>" in page
    # U30: the update pane's version slot lost its stale `· M4` suffix (the version is the only
    # fact the kernel injects; the milestone label was never one).
    assert f'id="st-version">{VERSION}</span>' in page


def test_no_version_literal_outside_the_package_root() -> None:
    """`__init__.py` is the only module allowed to name a version.

    A second literal in `src/` is a copy of the truth with no owner: it cannot fail, so it goes
    stale. (S1 removed the third one from `paths.py`; Q05 removed the two in `assets.py`.)
    """
    offenders: list[str] = []
    for path in sorted((REPO_ROOT / "src" / "postel_studio").rglob("*.py")):
        if path.name == "__init__.py" and path.parent.name == "postel_studio":
            continue
        text = path.read_text(encoding="utf-8")
        if VERSION in text:
            offenders.append(f"{path.relative_to(REPO_ROOT)} 含 {VERSION}")
        if "0.2.0" in text:
            offenders.append(f"{path.relative_to(REPO_ROOT)} 含 0.2.0（M3 的版本）")
    assert offenders == [], "版本字面量只允许出现在包根 `__init__.py`：" + "; ".join(offenders)


def test_current_version_slots_name_the_current_version() -> None:
    """Every declared slot states **this** version, so a bump cannot half-land."""
    missing: list[str] = []
    for relative, fragments in SLOTS.items():
        text = _read(relative)
        for fragment in fragments:
            wanted = fragment.format(VERSION)
            if wanted not in text:
                missing.append(f"{relative}: 缺 {wanted!r}")
    assert missing == [], "当前版本槽位没跟上：" + "; ".join(missing)


def test_no_stale_release_mention_outside_history() -> None:
    """No `vX.Y.Z` claim outside the historical allowlist (Q05 D8).

    A bump leaves exactly two kinds of old numbers behind: **history** (a slice spec that froze
    what was true when it was written) and **a lie** (a current document still describing the last
    release). This test separates them by policy, and fails loudly with the file + line so the
    author decides which one they are looking at.
    """
    stale: list[str] = []
    for path in sorted(REPO_ROOT.rglob("*.md")):
        relative = path.relative_to(REPO_ROOT).as_posix()
        if relative.startswith((".venv/", "dist/", "node_modules/")):
            continue
        text = path.read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), 1):
            for mention in RELEASE_MENTION.findall(line):
                if mention == f"v{VERSION}":
                    continue
                if any(relative.startswith(glob) for glob in HISTORICAL_GLOBS):
                    continue
                if any(phrase in line for phrase in HISTORICAL_PHRASES):
                    continue
                stale.append(f"{relative}:{number} → {mention}")
    assert stale == [], (
        "这些文档还在说旧版本（要么是历史记录、加进 HISTORICAL_*，要么是没跟上 bump）：\n"
        + "\n".join(stale)
    )


def test_the_allowlists_are_not_decoration() -> None:
    """Each historical phrase must still exist, or the allowlist is silently disabling the scan."""
    joined = "\n".join(
        path.read_text(encoding="utf-8")
        for path in REPO_ROOT.rglob("*.md")
        if ".venv" not in path.parts
    )
    for phrase in HISTORICAL_PHRASES:
        assert phrase in joined, f"历史断言已经不在了，把它从 HISTORICAL_PHRASES 删掉：{phrase!r}"
