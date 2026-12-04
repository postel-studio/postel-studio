"""Q05 · wheel manifest audit — mechanical, from the wheel's own file list (Q05 §2, D4).

Why this file exists: a missing runtime file is **invisible in the checkout**. The tests import
`postel_studio` from `src/`, the page is a string constant, and the migration chain is Python — so
every one of them works no matter what the wheel left out. The user finds out at the first page
load (`ModuleNotFoundError` / a 404 the kernel cannot serve) or at the first database open, which is
the worst possible moment.

So the audit is derived **from the source tree**, not from a hand-written list of modules: a
hand-written "these must be present" list cannot fail when a **new** subpackage is added and
forgotten, and that is the bug this rule exists to catch (Q05 D4). Bidirectional equality — every
source module in the wheel, every wheel module in the source — is the only version of this check
that fails for *either* direction of drift.

Nothing here is mocked: the artefact is produced by `uv build` (the same command CI and
`check.sh build` use) into a temporary directory, and every assertion reads the zip.

`scripts/accept_q05.py` audits the **installed** wheel in a fresh venv (the other half of the story:
this file proves the archive is complete, that one proves the archive runs). The duplication is
intentional — the harness cannot fail on a manifest rule this file checks independently, and vice
versa.
"""

from __future__ import annotations

import email.parser
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
PACKAGE = "postel_studio"

#: Forbidden trees (F1). Every one of these was in `src/`-adjacent space and must never ship:
#: tests are the biggest wheel-size mistake, docs/scripts/tools are development surface.
FORBIDDEN_TREES = ("tests/", "docs/", "scripts/", "tools/", ".github/", "src/")
#: Forbidden artefacts (F2): build/CI/runtime residue, plus the project files the metadata replaces.
FORBIDDEN_NAMES = re.compile(
    r"(^|/)(__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache)(/|$)"
    r"|\.pyc$|(^|/)\.env$|(^|/)\.coverage$|(^|/)uv\.lock$|(^|/)pyproject\.toml$"
    r"|(^|/)README(\.[a-z]+)?\.md$|(^|/)dist/"
)
SCHEMA_VERSION = re.compile(r"^SCHEMA_VERSION: Final = (\d+)$", re.MULTILINE)


@pytest.fixture(scope="module")
def wheel(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the wheel once for the module (the same `uv build` CI runs).

    Skipped — not failed — when `uv` is not installed: this is the *audit* of an artefact, and no
    other test in the suite depends on it. CI and `scripts/accept_q05.py` both require it.
    """
    if shutil.which("uv") is None:
        pytest.skip("uv 不在 PATH 上：wheel manifest 审计需要 `uv build`（CI 有）")
    out = tmp_path_factory.mktemp("q05-dist")
    result = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(out)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"uv build 失败：{result.stderr[-2000:]}"
    wheels = sorted(out.glob("*.whl"))
    assert len(wheels) == 1, f"期望一个 wheel，得到 {wheels}"
    return wheels[0]


def _names(wheel: Path) -> list[str]:
    with zipfile.ZipFile(wheel) as archive:
        return archive.namelist()


def _dist_info(names: list[str]) -> str:
    prefixes = {name.split("/")[0] for name in names if ".dist-info/" in name}
    assert len(prefixes) == 1, f"期望一个 dist-info 目录，得到 {sorted(prefixes)}"
    return prefixes.pop()


def _metadata(wheel: Path, names: list[str]) -> email.message.Message:
    dist = _dist_info(names)
    with zipfile.ZipFile(wheel) as archive:
        raw = archive.read(f"{dist}/METADATA").decode("utf-8")
    return email.parser.Parser().parsestr(raw)


def _source_modules() -> set[str]:
    """`postel_studio/**/*.py` as the wheel would name it, computed from `src/`."""
    return {
        path.relative_to(SRC).as_posix()
        for path in (SRC / PACKAGE).rglob("*.py")
        if "__pycache__" not in path.parts
    }


def _pyproject() -> dict[str, Any]:
    return tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# R1/R2/R3 — required runtime assets (derived, not listed)
# ---------------------------------------------------------------------------


def test_every_source_module_is_in_the_wheel_and_nothing_else(wheel: Path) -> None:
    """R1: bidirectional equality between `src/postel_studio/**/*.py` and the wheel's modules.

    Missing → `ModuleNotFoundError` at the first import the user causes (page load, first DB open).
    Extra → a stale module the source no longer has, which is how a removed file keeps being
    importable from the installed package.
    """
    in_wheel = {
        name for name in _names(wheel) if name.startswith(f"{PACKAGE}/") and name.endswith(".py")
    }
    in_source = _source_modules()
    missing = sorted(in_source - in_wheel)
    extra = sorted(in_wheel - in_source)
    assert missing == [], f"wheel 缺这些模块（源码里有）：{missing}"
    assert extra == [], f"wheel 多出这些模块（源码里没有）：{extra}"


def test_the_page_and_the_migration_chain_are_real_payload(wheel: Path) -> None:
    """R2/R3: the two "assets" this package actually reads at runtime.

    The page is `web/assets.py` (a string constant, no build chain — S1's ruling) and the migration
    chain is `storage/db.py`. Both are *modules*, so R1 already covers their presence; what this
    adds is that the **shipped copies carry the content the release claims**: the page has its
    placeholders, and the schema step count is the one `--version`'s release notes name.
    """
    names = _names(wheel)
    # C13：页面是 `web/assets/` 包（`sections.py` 拼回 `INDEX_HTML`），不是一个 .py。
    page_files = sorted(
        name for name in names if name.startswith(f"{PACKAGE}/web/assets/") and name.endswith(".py")
    )
    assert page_files, "wheel 里没有页面包（postel_studio/web/assets/*.py）"
    assert f"{PACKAGE}/storage/db.py" in names
    with zipfile.ZipFile(wheel) as archive:
        page = "".join(archive.read(name).decode("utf-8") for name in page_files)
        db = archive.read(f"{PACKAGE}/storage/db.py").decode("utf-8")
    assert "%%VERSION%%" in page, "wheel 里的页面没有版本占位符——它渲染出来会缺版本号"
    version = SCHEMA_VERSION.search(db)
    assert version is not None, "wheel 里的 db.py 没有 SCHEMA_VERSION"
    # 与源码同一个数字：打包不该改变 schema 契约（Q05 §4 用的就是这个数）
    source = SCHEMA_VERSION.search(
        (SRC / PACKAGE / "storage" / "db.py").read_text(encoding="utf-8")
    )
    assert source is not None
    assert version.group(1) == source.group(1)


# ---------------------------------------------------------------------------
# R4/R5/R6 — metadata: entry point, version, dependencies, licence, filename
# ---------------------------------------------------------------------------


def test_entry_point_is_the_console_script(wheel: Path) -> None:
    """R4: without this line `postel-studio` does not exist after `pip install`."""
    dist = _dist_info(_names(wheel))
    with zipfile.ZipFile(wheel) as archive:
        entry = archive.read(f"{dist}/entry_points.txt").decode("utf-8")
    assert "[console_scripts]" in entry
    assert "postel-studio = postel_studio:main" in entry


def test_metadata_version_and_python_floor_match_the_project(wheel: Path) -> None:
    """R5: the wheel's own metadata is what `pip`/`uv` resolve against."""
    meta = _metadata(wheel, _names(wheel))
    project = _pyproject()["project"]
    assert meta["Version"] == project["version"]
    assert meta["Name"].replace("_", "-").lower() == "postel-studio"
    assert meta["Requires-Python"] == project["requires-python"]


def test_no_development_dependency_leaked_into_the_wheel(wheel: Path) -> None:
    """R5: `dependencies` (runtime) and `dependency-groups` (dev) must not be mixed.

    A dev dependency in the wheel is a release that installs pytest and mypy on every user's
    machine; a missing runtime dependency is an `ImportError` at first use.
    """
    meta = _metadata(wheel, _names(wheel))
    document = _pyproject()
    project = document["project"]
    shipped = {str(item).strip().lower() for item in (meta.get_all("Requires-Dist") or [])}
    declared = {str(item).strip().lower() for item in project["dependencies"]}
    only_wheel = sorted(shipped - declared)
    only_project = sorted(declared - shipped)
    assert shipped == declared, (
        f"wheel 的 Requires-Dist 与 pyproject 的 dependencies 不一致；"
        f"只在 wheel 里：{only_wheel}；只在 pyproject 里：{only_project}"
    )
    dev: set[str] = set()
    for group in (document.get("dependency-groups") or {}).values():
        dev |= {str(item).strip().lower() for item in group}
    assert dev, "pyproject 里没有 dev 依赖组：这条断言就退化成了空集合比较"
    assert not (shipped & dev), f"dev 依赖漏进了 wheel：{sorted(shipped & dev)}"


def test_the_licence_ships_with_the_wheel(wheel: Path) -> None:
    """R5: `license-files` is declared; a wheel without the licence text is a legal bug."""
    dist = _dist_info(_names(wheel))
    names = _names(wheel)
    assert f"{dist}/licenses/LICENSE" in names


def test_the_filename_names_the_version_we_report(wheel: Path) -> None:
    """R6: the filename is the identity an index and a lockfile pin."""
    project = _pyproject()["project"]
    assert wheel.name == f"postel_studio-{project['version']}-py3-none-any.whl"


def test_record_covers_every_file(wheel: Path) -> None:
    """R7: `RECORD` is how an installer verifies what it just unpacked."""
    # 目录条目（`postel_studio/api/`）不是文件，RECORD 只记文件
    names = {name for name in _names(wheel) if not name.endswith("/")}
    dist = _dist_info(_names(wheel))
    with zipfile.ZipFile(wheel) as archive:
        record = archive.read(f"{dist}/RECORD").decode("utf-8")
    listed = {line.split(",", 1)[0] for line in record.splitlines() if line.strip()}
    not_listed = sorted(names - listed - {f"{dist}/RECORD"})
    assert not_listed == [], f"这些文件不在 RECORD 里：{not_listed}"
    assert not (listed - names), f"RECORD 里有不存在的文件：{sorted(listed - names)}"


# ---------------------------------------------------------------------------
# F1–F4 — the closed world: nothing that is not runtime code
# ---------------------------------------------------------------------------


def test_no_forbidden_tree_ships(wheel: Path) -> None:
    """F1: tests/docs/scripts/tools never ship — they are development surface, not runtime."""
    offenders = [name for name in _names(wheel) if name.startswith(FORBIDDEN_TREES)]
    assert offenders == [], f"wheel 里出现了不该发布的目录：{offenders}"


def test_no_forbidden_artefact_ships(wheel: Path) -> None:
    """F2: bytecode caches, CI residue and project files the metadata already replaces."""
    offenders = [name for name in _names(wheel) if FORBIDDEN_NAMES.search(name)]
    assert offenders == [], f"wheel 里出现了不该发布的文件：{offenders}"


def test_no_unsafe_path_in_the_archive(wheel: Path) -> None:
    """F3: an absolute path or `..` in a zip is a path-traversal waiting for a buggy installer."""
    unsafe = [
        name
        for name in _names(wheel)
        if name.startswith("/") or "\\" in name or ".." in Path(name).parts
    ]
    assert unsafe == [], f"wheel 里有不安全的路径：{unsafe}"


def test_the_archive_is_a_closed_world(wheel: Path) -> None:
    """F4: only the package and its dist-info. Anything else is a packaging mistake."""
    dist = _dist_info(_names(wheel))
    stray = [
        name
        for name in _names(wheel)
        if not name.startswith(f"{PACKAGE}/") and not name.startswith(f"{dist}/")
    ]
    assert stray == [], f"wheel 根上有不属于这个包的条目：{stray}"


def test_the_wheel_installs_nothing_without_the_package_name(wheel: Path) -> None:
    """F4, second half: top-level directories must all be the `postel_studio` package.

    A stray top-level module (say `util.py`) becomes an importable name that shadows a user's own
    module — the classic wheel accident.
    """
    tops = {name.split("/")[0] for name in _names(wheel)}
    dist = _dist_info(_names(wheel))
    assert tops - {PACKAGE, dist} == set()


def test_python_version_classifier_matches_the_floor(wheel: Path) -> None:
    """R5: metadata a human reads. `>=3.12` in `Requires-Python` and `3.12` in the classifiers."""
    meta = _metadata(wheel, _names(wheel))
    floor = meta["Requires-Python"]
    assert floor == ">=3.12"
    classifiers = meta.get_all("Classifier") or []
    assert "Programming Language :: Python :: 3.12" in classifiers
    assert sys.version_info >= (3, 12)
