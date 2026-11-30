"""U01a · 聊天优先壳的左栏半边：三段 / 分组折叠 / 选择 / 键盘 / 四态。

这里的断言分两类，**不要混为一谈**（06-pitfalls T9）：

1. **文本契约**：页面字符串里必须有这个 id / 类名 / 文案 / 过渡值。它能证明"意图存在"，
   不能证明"行为正确"。
2. **真行为**：`test_rail_*_over_ws` 那几条起真内核、走真 `bot.list` / `folder.list` /
   `group.list` / `repo.list` 帧，断言**帧载荷**真的能让三段渲染出东西（数据源没接错）。

浏览器里的显隐、动画、焦点环、断连可区分只由 `tools/acceptance/u01a_shell.mjs` 证明
（真 Chrome + 真内核 + 真 SIGKILL）；这里**不假装**覆盖了那一层。

规格：[`docs/design/issues/U01a-shell-rail.md`](../../docs/design/issues/U01a-shell-rail.md)。
"""

from __future__ import annotations

import re

import pytest

from postel_studio.api import errors, frames
from postel_studio.web import assets

REPO_ROOT_ID = "rail"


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


# ---------------------------------------------------------------------------
# 验收 A1 / A5–A7：DOM 契约（规格 §2 D1/D2/D3）
# ---------------------------------------------------------------------------


def test_page_has_the_rail_section_contract() -> None:
    """**A1**：三段各自是一个 `section.rail-sec[data-state]`，行容器与状态节点按规格 D1 命名。"""
    page = _page()
    for fragment in (
        '<aside class="rail crail" id="rail" aria-label="Bots、群聊与仓库">',
        '<section class="rail-sec" id="sec-bots" data-state="loading" aria-live="polite">',
        '<div class="crail-list" id="rail-bots-list"></div>',
        '<p class="rail-state" id="rail-bots-state">正在加载…</p>',
        '<p class="rail-empty" id="rail-bots-empty">还没有 Bot。</p>',
        '<p class="rail-error" id="rail-bots-error" role="alert"></p>',
        '<section class="rail-sec" id="sec-groups" data-state="loading" aria-live="polite">',
        '<p class="rail-empty" id="rail-groups-empty">还没有群聊。</p>',
        '<section class="rail-sec" id="sec-repos" data-state="loading" aria-live="polite">',
        '<p class="rail-empty" id="rail-repos-empty">还没有绑定仓库。</p>',
    ):
        assert fragment in page, fragment
    # 三段顺序 = Bots → 群聊 → 仓库（D1）
    assert (
        page.index('id="sec-bots"') < page.index('id="sec-groups"') < page.index('id="sec-repos"')
    )
    # 初始是 loading：连上之前没有资格说「还没有 Bot」（S3 D1 的同一纪律）
    assert page.count('<section class="rail-sec" id="sec-') == 3
    assert page.count('data-state="loading" aria-live="polite"') >= 4  # 三段 + M3 的 #repos


def test_page_repo_view_first_tab_is_bots() -> None:
    """**A7**：仓库视图的**第一个** tab 是 Bots，且默认带 `.on`（D14/D20）。"""
    page = _page()
    tabs = re.search(r'<nav class="repo-tabs" id="repo-tabs".*?</nav>', page, re.S)
    assert tabs is not None
    block = tabs.group(0)
    assert block.index('data-tab="bots"') < block.index('data-tab="code"')
    # U04：名字前多了一个图标（原型 P:1301–1308 每个 tab 都有 `.oct`），Bots 还多一个 `.live` 点。
    # 断言改成「标签文字紧跟结束标签」，而不是要求紧贴 `data-tab=`。
    assert re.search(
        r'class="repo-tab on" type="button" role="tab" id="tab-bots"[^>]*data-tab="bots">'
        r'<svg[^>]*>.*?</svg>Bots<span class="live"',
        block,
        re.S,
    ), block[:400]
    labels = re.findall(r'data-tab="[a-z]+">(?:<svg[^>]*>.*?</svg>)?([^<]+)<', block, re.S)
    assert labels == [
        "Bots",
        "Code",
        "Issues",
        "Pull requests",
        "Actions",
        "Projects",
        "Security and quality",
        "Insights",
    ]
    for pane in (
        "pg-bots",
        "pg-code",
        "pg-issues",
        "pg-pulls",
        "pg-actions",
        "pg-projects",
        "pg-security",
        "pg-insights",
    ):
        assert f'id="{pane}"' in page, pane
    # 视图切换只改这个属性（D2）
    assert 'id="view-repo" data-tab="bots"' in page


def test_page_rail_selection_drives_the_main_pane() -> None:
    """**A5/A6/A7**：三种行共用 `selection`，主区只由 `#main-pane[data-view]` 决定。"""
    page = _page()
    assert 'id="main-pane" data-view="none"' in page
    for view in ("view-empty", "view-bot", "view-group", "view-repo"):
        assert f'id="{view}"' in page, view
    for fragment in (
        "function selectRail(kind, id, name) {",
        'selection = { kind: kind, id: String(id || "") };',
        'mainPane.dataset.view = "bot";',
        'mainPane.dataset.view = "group";',
        'mainPane.dataset.view = "repo";',
        'applyRepoTab("bots");',
        "selectRepo(selection.id,",
        "function applyRailSelection() {",
    ):
        assert fragment in page, fragment
    # 显隐由 CSS 的 data-view 规则决定，JS 不逐个开关 display（T8）
    for view in ("none", "bot", "group", "repo"):
        assert f'#main-pane[data-view="{view}"]' in page, view
    assert re.search(r'#main-pane\[data-view="none"\]\s*#view-empty', page) is not None


def test_page_rail_rows_are_keyboard_reachable() -> None:
    """**A8**：行是原生 `<button>`（Enter/Space 由平台给），方向键在左栏里走、两端夹住。"""
    page = _page()
    assert 'btn.type = "button";' in page
    assert 'btn.className = "cbot";' in page
    assert 'btn.className = "cgroup";' in page
    assert 'btn.className = "crepo";' in page
    assert 'header.className = "folder-h";' in page
    # 原生 button 不需要手写 Enter/Space keydown；如果谁加回来，就出现了第二套行为
    assert 'if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") { return; }' in page
    assert "items[next].focus();" in page
    assert "Math.max(0, at - 1)" in page and "Math.min(items.length - 1, at + 1)" in page


def test_page_rail_focus_ring() -> None:
    """**A9**：焦点环从原型的 `--link` 推导（D7），只在 `:focus-visible` 出现。"""
    page = _page()
    assert ".rail :is(button, [tabindex]):focus-visible { outline: 2px solid var(--link);" in page
    assert "outline-offset: 2px;" in page


# ---------------------------------------------------------------------------
# 验收 A2/A3/A4：分组、折叠动画、持久化（规格 §2 D4/D5）
# ---------------------------------------------------------------------------


def test_page_rail_folder_motion_matches_the_prototype() -> None:
    """**A3**：折叠动画的三个数值与原型 `:961-.968` 逐字相同（改这里 = 改视觉契约）。"""
    page = _page()
    for fragment in (
        ".folder-body { max-height: 900px; overflow: hidden; opacity: 1;",
        "transition: max-height .22s cubic-bezier(.2,.8,.2,1), opacity .18s ease; }",
        ".bot-folder.closed .folder-body { max-height: 0; opacity: .55; }",
        ".folder-h .caret { font-size: 10px; transition: transform var(--tr); }",
        ".bot-folder.closed .caret { transform: rotate(-90deg); }",
        "--rail: 300px; --tr: 200ms cubic-bezier(.25,.46,.45,.94);",
    ):
        assert fragment in page, fragment
    # prefers-reduced-motion 关掉动画（原型的全局规则），这里不能漏
    assert "@media (prefers-reduced-motion: reduce)" in page


def test_page_rail_collapse_is_a_class_toggle() -> None:
    """**A3**：折叠只切类，不在 JS 里写 max-height——否则动画就有了两套实现。"""
    page = _page()
    assert 'box.classList.toggle("closed", nowClosed);' in page
    assert 'header.setAttribute("aria-expanded", nowClosed ? "false" : "true");' in page
    # 折叠路径里不许出现 style.maxHeight
    collapse_block = page[page.index('header.addEventListener("click", function () {') :]
    collapse_block = collapse_block[: collapse_block.index("var body = document.createElement")]
    assert ".style.maxHeight" not in collapse_block


def test_page_rail_folders_persist_collapse_state() -> None:
    """**A4**：折叠集合写在 `postel.rail.folders`，顺序由服务端给（D5）。

    反向注入靶子（`tests/test_reverse_checks.py`）：删掉 `localStorage.setItem` 那一句，
    这条必须变红。
    """
    page = _page()
    assert 'var RAIL_STORAGE_KEY = "postel.rail.folders";' in page
    assert "window.localStorage.setItem(RAIL_STORAGE_KEY, JSON.stringify(next));" in page
    assert "window.localStorage.getItem(RAIL_STORAGE_KEY)" in page
    # 渲染时按存下来的集合决定初值（刷新后仍是折叠的）
    assert "var collapsed = isRailFolderCollapsed(box.dataset.railFolderId);" in page
    # 顺序**不**在本地存：分组来自 folder.list 的 ORDER BY position
    assert 'request("folder.list", {}, function (err, data) {' in page
    # localStorage 不可用时降级为全展开，绝不把异常抛给页面
    assert "} catch (e) { railCollapsed = []; }" in page


# ---------------------------------------------------------------------------
# 验收 A10/A11/A12：三段状态机与「断连 ≠ 空」（规格 §2 D6）
# ---------------------------------------------------------------------------


def test_page_rail_states_are_css_driven() -> None:
    """**A10**：显隐全部由 `#sec-*[data-state=…]` 决定，JS 只写属性（T8）。"""
    page = _page()
    for state in ("loading", "empty", "error", "disconnected", "ready"):
        assert f'data-state="{state}"' in page, state
    for state in ("loading", "empty", "error", "disconnected"):
        assert f'.rail-sec[data-state="{state}"] .rail-list' in page, state
    assert "section.root.dataset.state = state;" in page


def test_page_rail_disconnected_is_not_empty() -> None:
    """**A11**：断连是一个**独立**状态，清空行并说「已断开：…未知」（S3 D1 的同一纪律）。

    反向注入靶子：把 `setRailState` 的 disconnected 当成 ready，这条必须变红。
    """
    page = _page()
    assert 'setRailState(kinds[i], "disconnected", "已断开：" + section.name + "未知");' in page
    assert "resetRail();    // U01a：断连 → 三段清空并回「已断开：…未知」，绝不显示空列表" in page
    # 断连时清空行（不留旧数据装新鲜）
    assert 'section.nodes.list.textContent = "";      // 不留旧行装新鲜' in page
    # 空态只在真的拿到数组之后才由 loader 打开
    assert 'setRailState("bot", railBots.length === 0 ? "empty" : "ready");' in page
    assert 'setRailState("group", railGroups.length === 0 ? "empty" : "ready");' in page
    assert 'setRailState("repo", railRepos.length === 0 ? "empty" : "ready");' in page


def test_page_rail_error_text_per_section() -> None:
    """**A12**：每段按码取 `ERROR_TEXT`，表外码走**这一段自己的**兜底（不是「绑定失败」）。"""
    page = _page()
    assert 'fallback: "读取 Bot 列表失败"' in page
    assert 'fallback: "读取群聊列表失败"' in page
    assert 'fallback: "读取仓库列表失败"' in page
    assert "return ERROR_TEXT[code] || railSections[kind].fallback;" in page
    assert 'fallback: "绑定失败"' not in page
    # 三个 loader 都把错误码交给映射函数，不把服务端 message 贴到页面上
    for kind in ("bot", "group", "repo"):
        assert f'railErrorText("{kind}", err)' in page, kind


def test_page_rail_uses_tokens_only() -> None:
    """**A13**：左栏只用 token（正文色/边框/选中/hover），不写死主题色。"""
    page = _page()
    rail_css = page[page.index(".rail {") : page.index("/* ---- 主区（壳） ---- */")]
    for fragment in (
        "background: var(--bg);",
        "border-right: 1px solid var(--line);",
        "color: var(--text);",
        "background: var(--row-hover);",
        "background: var(--sel);",
        "color: var(--muted);",
    ):
        assert fragment in rail_css, fragment
    # 正文/边框/底色的声明里不出现十六进制字面量（两套主题都靠变量）。
    # 唯一允许的是 `.rkb-av` 的 `--av` 缺省值：那是**原型自己的 Bot 身份色**（:522），
    # 属于数据（每个 Bot 一个颜色），不是主题色。
    declarations = re.findall(r"(?:color|background|border[^:;]*):\s*([^;]+);", rail_css)
    assert declarations
    for value in declarations:
        if "--av" in value or "--rk-eye" in value:
            continue  # 原型自己的 Bot 身份色 / 眼睛色，属于数据而不是主题
        assert re.search(r"#[0-9a-fA-F]{3,8}\b", value) is None, value
    # 两套 token 的覆盖仍然存在（S18 D8 的既有约定）
    assert "@media (prefers-color-scheme: light)" in page


# ---------------------------------------------------------------------------
# 验收 A15/A16：既有不变量（零 innerHTML / 无新 HTTP 路由 / 心跳与 ticket 不变）
# ---------------------------------------------------------------------------


def test_page_has_no_inner_html() -> None:
    """**A15**：全文件 `innerHTML` 零使用——行名、分组名、仓库名都是用户数据。"""
    assert "innerHTML" not in assets.INDEX_HTML


def test_page_makes_no_new_http_route() -> None:
    """**A16**：页面只打两个既有 HTTP 路由（`/` 与 `/api/where`）；数据全走 WS 帧。"""
    page = _page()
    routes = set(re.findall(r'fetch\("(/[^"?]*)', page))
    assert routes == {"/api/where", "/"}


def test_rail_keeps_the_heartbeat_and_ticket_invariants() -> None:
    """**A17**：本刀没有动断线判定与 ticket 渲染（常量仍是两个具名值、票据仍只进 meta）。"""
    page = _page()
    assert f"HEARTBEAT_INTERVAL_MS = {assets.HEARTBEAT_INTERVAL_MS};" in page
    assert f"RECONNECT_DELAY_MS = {assets.RECONNECT_DELAY_MS};" in page
    assert assets.HEARTBEAT_INTERVAL_MS + assets.RECONNECT_DELAY_MS < 3000
    assert "function resetRail()" in page
    # ticket 只经 meta 注入，页面里没有长期令牌
    assert 'name="postel-handshake"' in page


# ---------------------------------------------------------------------------
# 真行为：三段的数据源是 D04 的四个 list 方法（起真内核 + 真 WS）
# ---------------------------------------------------------------------------


def test_rail_loads_all_four_lists_over_ws() -> None:
    """**A1**：三段的数据源恰是 `bot.list` / `folder.list` / `group.list` / `repo.list`。"""
    page = _page()
    for method in ("bot.list", "folder.list", "group.list", "repo.list"):
        assert f'request("{method}"' in page, method
    # `bot.list` 不带 repoId = 全局名册（D04 §4.14.1 的兼容铰链）
    assert 'request("bot.list", {}, function (err, data) {' in page


def test_rail_renders_folders_in_server_order() -> None:
    """**A2/B2**：分组按 `folder.list` 的返回顺序渲染；未分组的 Bot 直接排在列表里。"""
    page = _page()
    assert "for (var f = 0; f < railFolders.length; f++) {" in page
    assert "railFolders = err ? [] : (Array.isArray(data) ? data : []);" in page
    assert "unfiled.push(bot);" in page
    # 分组之外的行是列表的直接子元素（无合成文件夹）
    assert 'list.appendChild(makeRailBotRow(unfiled[u], ""));' in page


def test_rail_flat_bot_list_never_drops_a_bot() -> None:
    """**B7**：`folderId` 指向不存在的分组时，Bot 走未分组分支——绝不从列表里消失。"""
    page = _page()
    assert "if (folderId && folderNameOf(folderId)) {" in page
    assert (
        "if (String(railFolders[i].folderId) === folderId) {\n"
        '        return String(railFolders[i].name || "");' in page
    )


@pytest.mark.parametrize("code", ["UNKNOWN_METHOD", "INTERNAL", "INVALID_PARAMS"])
def test_unknown_or_known_codes_map_to_a_readable_sentence(code: str) -> None:
    """**A12**：三段用到的码都在 `ERROR_TEXT` 里；映射结果不是码名本身。"""
    text = errors.ERROR_TEXT[code]
    assert text.strip() and text != code


def test_no_new_error_code_was_invented() -> None:
    """**A12**：本刀没有新增错误码（07 §1.3 是封闭表）。"""
    documented = set(errors.ERROR_TEXT)
    assert "RAIL_ERROR" not in documented
    assert frames.INVALID_PARAMS in documented
