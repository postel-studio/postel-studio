"""U10 · 收尾波次的文本契约 + 真帧（pytest 那一层）。

三层分工（06-pitfalls T9）：这里证「页面把话说对了 / 把帧接上了」；
`tools/acceptance/u10_sweep.mjs` 证「浏览器里真的点得到、看得见、跨刷新还在」；
D07 的 `tests/test_rpc_read_frames.py` 证帧本身的边界。本文件不 mock 帧：
`test_stats_and_file_frames_carry_the_fields_the_page_draws` 起真内核、造真 git 仓库。

规格：[`docs/design/issues/U10-closing-sweep.md`](../../docs/design/issues/U10-closing-sweep.md)。
清单：[`22-ui-parity-checklist.md`](../../docs/design/22-ui-parity-checklist.md)（§5/§7/§9/§12）。
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from postel_studio.api import errors
from postel_studio.web import assets

from .gateway_util import Kernel, decode_frame, frame_result


def _page() -> str:
    return assets.render_index(
        version="0.2.0",
        api_version="1",
        state_root="/tmp/state",
        handshake_ticket="t" * 64,
        ws_path="/gateway/x",
        error_text=errors.ERROR_TEXT,
        unknown_code_text=errors.UNKNOWN_CODE_TEXT,
    )


def _js(page: str) -> str:
    start = page.index("<script>\n(function () {")
    end = page.index("</script>", start)
    return page[start:end]


# ---------------------------------------------------------------------------
# A 组：D07 的读帧接进三个 tab
# ---------------------------------------------------------------------------


def test_issues_page_reads_the_server_frame_and_the_five_states_are_distinct() -> None:
    """U04-S24/S25：`remote.issue.list` 是真源；「读失败 / 没有 / 适配器没有」三句话不同。"""
    page = _page()
    js = _js(page)
    assert 'request("remote.issue.list", params,' in js
    # 五种状态（含 local 的 unsupported）都写到页面根的 data-state 上
    assert 'u04PageState("issues", "loading");' in js
    assert 'u04PageState("issues", "unsupported");' in js
    assert 'u04PageState("issues", "error");' in js
    assert 'u04PageState("issues", u04Issues.rows.length ? "ready" : "empty");' in js
    # 「这个适配器没有 issues」≠「没有 issues」：本地绑定走能力句，不拿空页冒充零条
    assert "这个适配器没有 issues" in page
    assert "本地绑定" in page
    # GitHub 绑定答了空页才是「这个仓库还没有 Issues。」（原型那句现在是结果）
    assert "这个仓库还没有 Issues。" in page
    assert "No issues found" in page
    # 旧的「无帧」文案删掉了
    assert "Issues 读不到" not in page
    assert "remote.issue.list 未提供" not in page
    # 分页：cursor 回填 + 「加载更多」
    assert "if (append && u04Issues.nextCursor) { params.cursor = u04Issues.nextCursor; }" in js
    assert 'id="issues-more"' in page


def test_actions_page_renders_real_task_runs_with_the_prompt_as_the_title() -> None:
    """U04-S35：行来自 `task.list`；标题 = prompt 首行（tasks 没有 commit subject）。"""
    page = _page()
    js = _js(page)
    assert 'request("task.list", params,' in js
    assert "function u04RunTitle(task)" in js
    assert 'split("\\n")[0].trim()' in js
    # 没有 mock 行、没有「build · <subject>」的伪造标题
    assert "build · " not in page
    assert "chore(release): 0.1.2" not in page
    assert 'class="run-item"' not in page  # 静态标记里没有运行行，全部由 JS 建
    assert 'data-actions-count="success"' in page
    assert 'id="actions-more"' in page
    # 状态标签覆盖原型没画的两态（不把 cancelled/interrupted 谎报成 Success/Failure）
    for label in ("Success", "Failure", "Queued", "Cancelled", "Interrupted"):
        assert label in js, label
    # 分页常量 + keyset 游标
    assert "var ACTIONS_PAGE = 10;" in js
    assert "if (append && u04Actions.nextCursor) { params.cursor = u04Actions.nextCursor; }" in js


def test_code_tab_renders_last_touch_from_stats_and_surfaces_the_window() -> None:
    """U04-S16：逐文件 last-touch 来自 `repo.stats`；有界窗口被截断时页面说出来。"""
    page = _page()
    js = _js(page)
    assert 'data-source="repo.stats"' in page
    assert "function u04LastTouchFor(path, isDir)" in js
    assert "return map[path] || null;" in js  # 文件直接查表
    assert "key.indexOf(prefix) !== 0" in js  # 目录取后代最新（派生）
    assert "u04Code.windowTruncated" in js
    assert "window.truncated:true" in js
    assert "lastTouchedTruncated:true" in js
    # 三列：Name / Last commit / Last commit date（中列是作者 + 短 sha，不是编出来的消息）
    assert "<th>Name</th><th>Last commit</th>" in page
    assert 'tdAge.className = "cell-age";' in js
    # GitHub 绑定：统计需要本地签出（D07 Q2 的裁决）
    assert "语言与逐文件提交统计需要**本地签出**" in js
    assert "repo.stats 只从本地 git 读" in js


def test_file_view_reads_repo_file_and_handles_binary_and_truncation() -> None:
    """U10 · 单文件视图：`repo.file` → 内容；binary / truncated 各有一句诚实话。"""
    page = _page()
    js = _js(page)
    assert 'id="code-file"' in page and 'data-source="repo.file"' in page
    assert (
        'request("repo.file", { repoId: repoId, ref: u04Code.ref || undefined, path: path },' in js
    )
    assert "value.binary === true" in js
    assert "二进制文件（" in js
    assert "value.truncated === true" in js
    assert "1 MiB" in js
    # 正文只进 textContent（零 innerHTML 的同一纪律）
    assert "body.textContent = String(value.text" in js
    assert "innerHTML" not in page
    assert 'id="code-file-back"' in page


def test_forks_reports_the_capability_instead_of_the_old_deviation() -> None:
    """U04-S44（done，U04s44 翻的）：forks 现在读 `repo.forks`，三种状态由 `capability` 决定。

    这一行原来钉的是 ruled deviation（「适配器没有 listForks，所以这一页不声称」）；那句话说
    的仍然是实测事实，只是接手者从「M4 之后」变成了 G08 的能力位。页面测试在
    `tests/test_u04s44_forks.py`，这里只钉住旧文案里**不能退回去**的那条纪律：
    「该仓库还没有被 fork。」只在真的读到 0 条时出现，不能当成默认空态。
    """
    page = _page()
    assert "这个适配器不暴露 fork 列表" in page
    assert "G08" in page and "listForks" in page and "forks_read" in page
    assert 'request("repo.forks", { repoId: repoId }' in _js(page)
    assert 'id="forks-empty"' in page and 'id="forks-unsupported"' in page


# ---------------------------------------------------------------------------
# B 组：左栏断连 / 收起；U07 的主题
# ---------------------------------------------------------------------------


def test_rail_disconnected_row_has_the_reason_and_a_reconnect_control() -> None:
    """U01a-S21（改后的文字）：断连清空 + 带原因的重连控件（不是空态）。"""
    page = _page()
    js = _js(page)
    assert 'id="rail-offline"' in page
    assert 'id="rail-offline-why"' in page
    assert 'id="rail-offline-retry"' in page
    assert "function setRailOffline(offline, reason)" in js
    assert 'setRailOffline(state === "disconnected", hint || text);' in js
    assert 'offlineRetry.addEventListener("click", function () {' in js
    assert "reconnect()" in js
    # 清空旧行的纪律没被这次改动撤掉
    assert 'section.nodes.list.textContent = "";' in js
    assert 'setRailState(kinds[i], "disconnected"' in js


def test_rail_collapse_has_the_prototype_token_a_toggle_and_persisted_state() -> None:
    """U01a-S23：`--rail-min:64px` + `body.shell.collapsed` + 开关 + localStorage 持久化。"""
    page = _page()
    js = _js(page)
    assert "--rail-min: 64px;" in page
    assert "body.shell.collapsed { grid-template-columns: var(--rail-min) minmax(0, 1fr); }" in page
    assert 'id="rail-collapse"' in page
    assert "transition: transform var(--tr);" in page
    assert 'var RAIL_COLLAPSE_KEY = "postel.rail.collapsed";' in js
    assert "function applyRailCollapsed(collapsed)" in js
    assert 'window.localStorage.setItem(RAIL_COLLAPSE_KEY, collapsed === true ? "1" : "0");' in js
    assert 'window.localStorage.getItem(RAIL_COLLAPSE_KEY) === "1"' in js
    assert "applyRailCollapsed(readRailCollapsed());" in js


def test_settings_theme_is_server_persisted_and_m5_stays_m5() -> None:
    """U07-S19（拆行）：主题走 `settings.set {theme}`；密度/语言/时区仍是 M5。"""
    page = _page()
    js = _js(page)
    assert "saveSettings({ theme: chosen }, function (ok) {" in js
    assert "var serverTheme = settings.theme;" in js
    assert "THEME_MODES.indexOf(serverTheme) >= 0" in js
    # 写失败回滚成服务端值（外观也不做乐观分叉）
    assert "if (!ok) { applyTheme(previous); }" in js
    # 拆行后的行文本：外观 done，其余 M5（控件仍 disabled + M5 标签）
    assert "侧栏密度" in page and "语言" in page and "时区" in page
    # 仍是 M5 的控件必须带标签——但**不再包括**页脚的「连接应用」（U25 把它接线了，标签一起摘掉）
    # 或聊天段的两个开关（U29 把它们接线了）。不断言整页还有多少个 M5 标签：那由其他切片各自
    # 摘掉，整页计数会在合并时互相打架；这里钉住的是 U07 拆行时的那几项仍然真实存在。
    for row_text in ("本机账户", "导出 / 导入"):
        assert row_text in page
    chat = page[page.index(">聊天<") : page.index(">安全<")]
    assert "st-tag m5" not in chat
    assert 'class="m5">M5</span></button>' not in page


# ---------------------------------------------------------------------------
# C 组：U02-S08 的刷新重放
# ---------------------------------------------------------------------------


def test_chat_replays_thread_events_so_the_diff_card_survives_a_reload() -> None:
    """U02-S08：reload 后 `thread.events` 重放 → 工具卡与差异卡按事件时间回来。"""
    page = _page()
    js = _js(page)
    assert 'request("thread.events", { threadId: surface.threadId, afterSeq: afterSeq,' in js
    assert "function replayThreadEvents(surface)" in js
    assert "function replayEntry(surface, entry)" in js
    assert 'if (topic === "agent.tool.done" && String(frame.name || "") === "git.diff")' in js
    assert "replayInsertAt(surface, diff, at);" in js
    # 差异卡只认真实补丁文本（没有 output 就不画）
    assert "if (!patch) { return; }" in js
    assert "data.output" in js
    assert "if (!beforeSeq) { replayThreadEvents(surface); }" in js
    # U17: the replay ends by invalidating approval cards no live run owns.
    assert "expireOrphanApprovals(surface);" in js


# ---------------------------------------------------------------------------
# 真帧：页面画的那几个字段真的在载荷里
# ---------------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, shell=False, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _make_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", "--initial-branch=main", cwd=root)
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("print(1)\n", encoding="utf-8")
    (root / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01binary")
    for index in range(3):
        (root / "src" / "app.py").write_text(f"print({index})\n", encoding="utf-8")
        _git("add", "-A", cwd=root)
        _git(
            "-c",
            "user.name=U10",
            "-c",
            "user.email=u10@example.invalid",
            "commit",
            "-q",
            "-m",
            f"c{index}",
            cwd=root,
        )
    return root


def _bind(home: Path, path: Path) -> str:
    from postel_studio.api.repository import RepositoryService
    from postel_studio.storage.db import RepoStore

    store = RepoStore()
    try:
        payload = RepositoryService(store).bind({"path": str(path)})
        repo_id = payload["repoId"]
        assert isinstance(repo_id, str)
        return repo_id
    finally:
        store.close()


def _call(kernel: Kernel, method: str, params: dict[str, object]) -> dict[str, Any]:
    import asyncio

    import websockets

    async def run() -> dict[str, Any]:
        ticket, ws_path = kernel.fetch_page()
        url = kernel.ws_url(ticket, path=ws_path)
        async with websockets.connect(url) as socket:
            await socket.send(
                json.dumps({"type": "req", "id": "u10-1", "method": method, "params": params})
            )
            raw = await asyncio.wait_for(socket.recv(), timeout=20)
            return decode_frame(raw)

    return asyncio.run(run())


def test_stats_and_file_frames_carry_the_fields_the_page_draws(
    state_home: Path, tmp_path: Path
) -> None:
    """U04-S16 / 单文件视图：`repo.stats` 与 `repo.file` 的真字段形状。"""
    repo = _make_repo(tmp_path / "proj")
    _bind(state_home, repo)
    with Kernel(state_home) as kernel:
        listing = frame_result(_call(kernel, "repo.list", {}))["data"]
        assert isinstance(listing, list) and listing
        repo_id = str(listing[0]["repoId"])

        stats = frame_result(_call(kernel, "repo.stats", {"repoId": repo_id}))["data"]
        assert isinstance(stats, dict)
        for field in (
            "ref",
            "commits",
            "contributors",
            "window",
            "activity",
            "files",
            "lastTouched",
            "languages",
        ):
            assert field in stats, field
        assert stats["commits"] == 3
        touched = stats["lastTouched"]
        assert isinstance(touched, dict) and "src/app.py" in touched
        entry = touched["src/app.py"]
        assert isinstance(entry, dict)
        for key in ("sha", "author", "at"):
            assert key in entry, key
        # 语言按字节从跟踪文件来（app.py 属于 Python）
        names = {item["name"] for item in stats["languages"]}
        assert "Python" in names, names
        # 窗口标记永远在（页面据此决定说不说「不在窗口里」）
        assert isinstance(stats["window"], dict)
        assert "commits" in stats["window"] and "truncated" in stats["window"]
        assert stats["window"]["truncated"] is False

        text = frame_result(_call(kernel, "repo.file", {"repoId": repo_id, "path": "src/app.py"}))
        assert isinstance(text["data"], dict)
        assert text["data"]["text"] == "print(2)\n"
        assert text["data"]["binary"] is False and text["data"]["truncated"] is False

        binary = frame_result(_call(kernel, "repo.file", {"repoId": repo_id, "path": "logo.png"}))
        assert isinstance(binary["data"], dict)
        assert binary["data"]["binary"] is True
        assert binary["data"]["text"] == ""
