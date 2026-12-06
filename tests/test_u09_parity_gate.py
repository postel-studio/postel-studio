"""U09 · D29 门禁的 pytest 面：静态门禁在本树是绿的，三个种子缺陷各自变红。

**为什么不把整个门禁搬进 pytest**：像素比对与键盘遍历需要真 Chrome（`tools/acceptance/
README.md` 的第一族/第二族之别）。这里只跑 `u09_gate.mjs --static`——它不需要浏览器，
但需要 `node`（CI 的 ubuntu runner 自带；没有就 skip，绝不假绿）。

三层证据：
1. 本树：`--static` 全绿（no-todo / artefact-proof / no-placeholders / no-mock-leak / reaudit）。
2. 三个种子：每一条都只改**副本**（清单 / 截图树 / 被服务页面），断言对应检查真的红。
3. `tests/test_reverse_checks.py::_U09_INJECTIONS` 把 mock 字符串/占位话术注入**真** `assets.py`
   的副本，证明“门禁绿”这件事本身守得住。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GATE = REPO_ROOT / "tools" / "acceptance" / "u09_gate.mjs"
CHECKLIST = REPO_ROOT / "docs" / "design" / "22-ui-parity-checklist.md"
SHOTS = REPO_ROOT / "docs" / "design" / "shots"


def _assets_file() -> Path:
    """页面资产的**真实**路径（反向验证时 PYTHONPATH 会把它指到副本的包目录）。

    C13：页面从单个 `assets.py` 拆成 `web/assets/` 包；门禁支持目录（用内核的装配函数
    取被服务的字节），也接受 `.html`（种子 G3/G4 往被服务字节里塞话术）。
    """
    from postel_studio.web import assets as assets_module

    return Path(assets_module.__file__).resolve().parent


def _served_page(tmp_path: Path, marker: str, replacement: str) -> Path:
    """把**被服务的页面**写成一个 `.html` 文件，供种子 G3/G4 注入话术。"""
    from postel_studio.web import assets as assets_module

    assert marker in assets_module.INDEX_HTML
    path = tmp_path / "assets.html"
    path.write_text(assets_module.INDEX_HTML.replace(marker, replacement, 1), encoding="utf-8")
    return path


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不在 PATH 上；U09 门禁的静态检查需要 node≥18")
    return node


def _run_gate(
    tmp_path: Path,
    *args: str,
    assets: Path | None = None,
    checklist: Path | None = None,
    shots: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    out = tmp_path / "out"
    command = [
        _node(),
        str(GATE),
        "--static",
        "--checklist",
        str(checklist or CHECKLIST),
        "--assets",
        str(assets or _assets_file()),
        "--shots-root",
        str(shots or SHOTS),
        "--out",
        str(out),
    ]
    command.extend(args)
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        command, cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=180, check=False
    )


def _report(tmp_path: Path) -> dict[str, Any]:
    payload = json.loads((tmp_path / "out" / "gate-report.json").read_text(encoding="utf-8"))
    return cast(dict[str, Any], payload)


def test_static_gate_is_green_on_the_tree(tmp_path: Path) -> None:
    """U09-S03/S04/S09/S10/S12：静态门禁在本树全绿（12 个 U09 行已翻 done）。"""
    result = _run_gate(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    report = _report(tmp_path)
    verdicts = {item["name"]: item["ok"] for item in report["results"]}
    assert verdicts == {
        "no-todo": True,
        "artefact-proof": True,
        "no-placeholders": True,
        "no-mock-leak": True,
        "reaudit": True,
    }, result.stdout
    # U04s44 / U05s20 各翻一行之后允许清单是**空的**（`no-todo` 两边都拦：不在清单里的 todo
    # 红，已 done 却还挂着允许槽也红）。清单现在没有 `todo`。
    assert "ALLOWED-GAPS U04-S44" not in result.stdout
    assert "ALLOWED-GAPS U05-S20" not in result.stdout
    assert "ALLOWED-GAPS" not in result.stdout


def test_row_whose_artefact_does_not_resolve_is_red(tmp_path: Path) -> None:
    """种子 G1：`done` 行的 proof 指向一个不存在的标签 → artefact-proof 红。

    U05s20 之前这条种子用的是「把最后一格 todo 翻成 done」；清单现在没有 todo，所以改成
    同样的**性质**：一行声称 `done`，但它引用的 `#label` 在脚本里不存在。门禁的可证伪性不变。
    """
    checklist = tmp_path / "checklist.md"
    text = CHECKLIST.read_text(encoding="utf-8")
    old = "`run:u05_submission.mjs#from-chat`"
    assert old in text
    checklist.write_text(
        text.replace(old, "`run:u05_submission.mjs#no-such-label`", 1), encoding="utf-8"
    )
    result = _run_gate(tmp_path, checklist=checklist)
    assert result.returncode != 0
    report = _report(tmp_path)
    verdict = {item["name"]: item for item in report["results"]}
    assert verdict["artefact-proof"]["ok"] is False
    assert any("U05-S20" in problem for problem in verdict["artefact-proof"]["problems"])


def _symlink_tree(source: Path, target: Path) -> None:
    """把截图树做成**符号链接**副本：删一个链接不影响原树，也不复制 37MB。"""
    target.mkdir(parents=True, exist_ok=True)
    for path in source.rglob("*"):
        relative = path.relative_to(source)
        destination = target / relative
        if path.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.symlink_to(path)


def test_deleted_shot_artefact_is_red(tmp_path: Path) -> None:
    """种子 G2：删掉 `u02/01-bot-chat.png` → done 行的 shot artefact 解析不了。"""
    shots = tmp_path / "shots"
    _symlink_tree(SHOTS, shots)
    target = shots / "u02" / "01-bot-chat.png"
    assert target.exists()
    target.unlink()
    result = _run_gate(tmp_path, shots=shots)
    assert result.returncode != 0
    verdict = {item["name"]: item for item in _report(tmp_path)["results"]}
    assert verdict["artefact-proof"]["ok"] is False
    assert any(
        "u02/01-bot-chat.png" in problem for problem in verdict["artefact-proof"]["problems"]
    )


def test_mock_string_reintroduced_into_the_served_bytes_is_red(tmp_path: Path) -> None:
    """种子 G3：把原型 Actions 样例行塞进 `INDEX_HTML` → no-mock-leak 红。"""
    assets = _served_page(
        tmp_path,
        "<title>Postel Studio · 连接状态</title>",
        "<title>Postel Studio · 连接状态 build · chore(release): 0.1.2</title>",
    )
    result = _run_gate(tmp_path, assets=assets)
    assert result.returncode != 0
    verdict = {item["name"]: item for item in _report(tmp_path)["results"]}
    assert verdict["no-mock-leak"]["ok"] is False
    assert any(
        "build · chore(release)" in problem for problem in verdict["no-mock-leak"]["problems"]
    )


def test_placeholder_language_outside_the_allowlist_is_red(tmp_path: Path) -> None:
    """种子 G4（S09 的同一把尺）：新写一句 `TODO: 待补` 不在 allowlist 里 → 红。"""
    assets = _served_page(
        tmp_path,
        "<title>Postel Studio · 连接状态</title>",
        "<title>Postel Studio · 连接状态 TODO: 待补</title>",
    )
    result = _run_gate(tmp_path, assets=assets)
    assert result.returncode != 0
    verdict = {item["name"]: item for item in _report(tmp_path)["results"]}
    assert verdict["no-placeholders"]["ok"] is False
    assert any("TODO" in problem for problem in verdict["no-placeholders"]["problems"])


def test_check_sh_parity_target_is_opt_in() -> None:
    """U09-S11：`parity` 目标存在，且 **不** 在 `all` 里（Chrome 门禁不能拖慢每次 all）。"""
    source = (REPO_ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
    assert "\n  parity)" in source
    assert "gate_parity()" in source
    all_block = source.split("\n  all)", 1)[1].split(";;", 1)[0]
    assert "parity" not in all_block
    parity_fn = source.split("gate_parity() {", 1)[1].split("\n}", 1)[0]
    assert "SKIP" in parity_fn


def test_a_red_inner_script_names_the_script_and_its_first_failing_line(
    tmp_path: Path,
) -> None:
    """U09b §1：内层脚本红了，门禁必须点名「哪个脚本 + 哪条 CHECK 先红」。

    旧行为只有 `run:u09_all.mjs → u09_all.mjs 这次是红的（exit 1）`——27 个脚本里谁红的、
    哪条断言红的，读完全部门禁输出也不知道（U09b 规格 §0 D1）。这里用一个 run-record 的
    副本证明：`failedScripts`/`firstFailLine` 会进 artefact-proof 与 reaudit 的失败行。
    """
    failed_line = (
        "CHECK ✗ Q03 U1 longest main-thread task while deltas stream (one turn) "
        '(budget 50ms) MISSED  {"measuredMs":75,"longest":[75]}'
    )
    record = tmp_path / "record.json"
    record.write_text(
        json.dumps(
            {
                "scripts": [
                    {
                        "name": "u09_all.mjs",
                        "exitCode": 1,
                        "checks": 6,
                        "failedChecks": 1,
                        "labels": [],
                        "skipped": None,
                        "seconds": 17.4,
                        "failedScripts": [
                            {
                                "script": "q03_ui.mjs",
                                "exit": 1,
                                "failed": 1,
                                "firstFailLine": failed_line,
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = _run_gate(tmp_path, "--record", str(record))
    assert result.returncode != 0
    verdict = {item["name"]: item for item in _report(tmp_path)["results"]}
    problems = "\n".join(verdict["artefact-proof"]["problems"])
    assert "q03_ui.mjs" in problems, result.stdout
    assert "CHECK ✗ Q03 U1" in problems, result.stdout
    # reaudit 的降级行也要带原因，而不是一句「应降为 todo」。
    reaudit = "\n".join(verdict["reaudit"]["problems"])
    assert "q03_ui.mjs" in reaudit, result.stdout


if __name__ == "__main__":  # pragma: no cover
    sys.exit(pytest.main([__file__]))
