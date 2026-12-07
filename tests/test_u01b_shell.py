"""U01b · 聊天优先壳的「后半边」：拖拽 + FLIP / `+` 菜单 / 四个创建弹窗 / 右栏收起 / toast。

这里的断言分两类，**不要混为一谈**（06-pitfalls T9）：

1. **文本契约**：页面字符串里必须有这个类名 / 过渡值 / 文案 / 帧名。它证明"意图存在"，
   不能证明"行为正确"。`tests/test_reverse_checks.py` 的两条注入打的就是这一类断言。
2. **真行为**：`test_u01b_*_over_ws` 那几条起真内核、走真 `bot.update` / `bot.create` /
   `folder.create` / `group.create` / `group.members.add` 帧，断言**内核的应答**真的改变了左栏
   要渲染的数据（拖拽跨分组的落点是服务端真值，不是 DOM 里的乐观状态）。

浏览器里的显隐、动画、FLIP 的"首帧位移 → 末帧归零"、弹窗居中、右栏收起的**实测宽度**
只由 `tools/acceptance/u01b_shell.mjs` 证明（真 Chrome + 真内核 + 真鼠标拖拽）；这里不假装
覆盖了那一层。

规格：[`docs/design/issues/U01b-shell-motion.md`](../../docs/design/issues/U01b-shell-motion.md)。
清单：[`docs/design/22-ui-parity-checklist.md`](../../docs/design/22-ui-parity-checklist.md) §6。
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import websockets

from postel_studio.api import errors
from postel_studio.api.protocol_store import ProtocolStore
from postel_studio.storage.db import BotStore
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
    """页面里那段内联 JS（只给"闭包内断言"用：`var x = …` 这类语句不在 HTML 里）。"""
    start = page.index("<script>") + len("<script>")
    end = page.index("</script>", start)
    return page[start:end]


# ---------------------------------------------------------------------------
# 6.1 拖拽 + FLIP（U01b-S01…S12）
# ---------------------------------------------------------------------------


def test_page_rows_are_draggable() -> None:
    """**U01b-S01/S05**：三种行都 `draggable = true`；被拖的行带 `.dragging`。

    反向注入靶子之一（`tests/test_reverse_checks.py` U01b #1）打的是落点后的 `bot.update`，
    不是这一条：`draggable` 只证明"手势能起来"，不证明"顺序会落库"。
    """
    page = _page()
    assert "btn.draggable = true;" in page
    # 三种行各有一处（Bot / 群聊 / 仓库）
    assert page.count("btn.draggable = true;") == 3
    assert 'var DRAG_CLASS = "dragging";' in _js(page)
    assert "row.classList.add(DRAG_CLASS);" in _js(page)
    # 拖完的 click 不选中（U01b-S11）：三处行渲染都改走 railRowClick
    assert page.count("railRowClick(") == 4  # 3 处调用 + 1 处定义
    assert "function railRowClick(kind, id) {" in _js(page)
    assert "if (Date.now() < suppressClickUntil) { return; }" in _js(page)


def test_page_drag_style_matches_the_prototype() -> None:
    """**U01b-S05/S06/S08**：`.dragging` / `.drop-hover` / `cursor:grab` 逐值抄原型 `P:981–984`。"""
    page = _page()
    for fragment in (
        ".cbot, .cgroup, .crepo { cursor: grab; }",
        ".cbot.dragging, .cgroup.dragging, .crepo.dragging { opacity: .4; }",
        ".folder-body.drop-hover, .crail-list.drop-hover {",
        "background: var(--bg-muted); border-radius: 10px;",
        ".bot-folder.drop-hover .folder-h { background: var(--bg-muted); }",
    ):
        assert fragment in page, fragment
    # U01b-S08：`grabbing` 是**有意补充**（原型没写），登记在规格 §1 / §2 D1
    assert "cursor: grabbing" in page


def test_page_flip_matches_the_prototype() -> None:
    """**U01b-S04**：FLIP 的时长/缓动/清理时刻逐值抄原型 `P:2719–2741`。

    `.18s cubic-bezier(.2,.8,.2,1)`、避开被拖的行、首帧提交反位、`260ms` 清场——四件事都要在，
    且**必须是内联样式**（写成 CSS 类就会有两套实现）。
    """
    js = _js(_page())
    assert 'var FLIP_EASE = "transform .18s cubic-bezier(.2,.8,.2,1)";' in js
    assert "var FLIP_MS = 260;" in js
    assert "function playRowFlip(before) {" in js
    assert "if (!el.isConnected || el === dragItem) { continue; }" in js
    assert 'el.style.transition = "none";' in js
    assert 'el.style.transform = "translate(" + dx + "px," + dy + "px)";' in js
    assert "void el.offsetWidth;" in js
    assert "requestAnimationFrame(function () {" in js
    assert "}, FLIP_MS);" in js


def test_page_insertion_point_follows_the_pointer() -> None:
    """**U01b-S07**：落点按行中线判定（原型 `dragAfterElement`，`P:2704–2711`）。"""
    js = _js(_page())
    assert "function dragAfterElement(container, y, selector) {" in js
    assert "var offset = y - box.top - box.height / 2;" in js
    assert "if (offset < 0 && offset > closest.offset)" in js
    # 拖到某个已折叠的分组上要先把它打开（U01b-S03 / 原型 P:2788–2790）
    assert (
        'if (folder && folder.classList.contains("closed")) { setFolderOpen(folder, true); }' in js
    )


def test_page_drop_type_guard_rejects_cross_list_drops() -> None:
    """**U01b-S09**：落点按行的类别解析；不接受的行类别一律拒绝（原型 `P:2796–2805`）。"""
    js = _js(_page())
    assert "function resolveDropContainer(node, kind) {" in js
    assert 'if (kind === "group" && node.classList.contains("crail-list")' in js
    assert '&& node.id === "rail-groups-list") { return node; }' in js
    assert 'if (kind === "repo" && node.classList.contains("crail-list")' in js
    assert '&& node.id === "rail-repos-list") { return node; }' in js
    # 落点不存在 → 拒绝并说人话，绝不悄悄把行塞进别的列表
    assert 'if (!container) { toast("这里不能放这一类行"); return; }' in js


def test_page_drag_persists_through_the_bot_update_frame() -> None:
    """**U01b-S02/S10**：跨分组落点必须发 `bot.update {botId, folderId}`，然后**重读**名册。

    这条就是反向注入靶子（U01b #1）：删掉 `request("bot.update"` 那一句，它必须变红——
    否则"拖拽会持久化"就只是一句注释。

    同一列表里的排序、把 Bot 拖出分组、群聊/仓库排序都**没有**内核帧（D04 缺 position 字段 /
    `bot.update` 忽略 `folderId:null`），所以它们走"如实还原 + 说明"，规格 §2 D3 写明了理由。
    """
    page = _page()
    js = _js(page)
    assert 'request("bot.update", { botId: botId, folderId: targetFolderId }' in js
    assert "setTimeout(function () { loadRailBots(); }, FLIP_MS + 60);" in js
    assert "updateFolderCounts();" in js
    # 没有帧的三条路径：还原而不是本地假持久化
    assert 'scheduleRailRevert(kind, "群聊 / 仓库的顺序还没有内核帧，位置已复原");' in js
    assert 'scheduleRailRevert("bot", "同一列表里的顺序还没有内核帧，位置已复原");' in js
    assert 'scheduleRailRevert("bot", "把 Bot 移出分组还没有内核帧，位置已复原");' in js


def test_page_keyboard_reorder_alternative() -> None:
    """**U01b-S12**：`Alt+↑/↓` 列表内、`Alt+Shift+↑/↓` 跨分组；方向键焦点逻辑让位给排序。"""
    js = _js(_page())
    assert "function moveRowWithin(row, dir) {" in js
    assert "function moveRowAcrossFolder(row, dir) {" in js
    if_alt = js.index(
        'if (!ev.altKey || (ev.key !== "ArrowUp" && ev.key !== "ArrowDown")) { return; }'
    )
    assert if_alt > 0
    assert "if (ev.shiftKey) { moveRowAcrossFolder(row, dir); }" in js
    assert "else { moveRowWithin(row, dir); }" in js
    # 焦点导航那条 keydown 遇到 Alt 直接让开，避免一次按键两件事
    assert "if (ev.altKey) { return; }" in js
    # 键盘路径同样走 commitRowMove（同一套真帧 / 同一套还原）
    assert js.count("commitRowMove(row,") >= 3


def test_page_keyboard_move_uses_the_same_frame_and_flip() -> None:
    """**U01b-S12**：键盘路径不许有第二套写路径——它必须也调 `commitRowMove` 与 `playRowFlip`。"""
    js = _js(_page())
    within = js[js.index("function moveRowWithin(row, dir) {") :]
    within = within[: within.index("function moveRowAcrossFolder")]
    assert "playRowFlip(before);" in within
    assert "commitRowMove(row, row.parentNode);" in within
    across = js[js.index("function moveRowAcrossFolder(row, dir) {") :]
    across = across[: across.index('railEl.addEventListener("keydown"')]
    assert "playRowFlip(before);" in across
    assert "commitRowMove(row, list[target].container);" in across


# ---------------------------------------------------------------------------
# 6.2 `+` 菜单（U01b-S13…S18）
# ---------------------------------------------------------------------------


def test_page_plus_menu_markup_and_copy() -> None:
    """**U01b-S13/S14/S15**：`#new-menu` + `#newmenu`，五个条目、顺序与文案逐字。"""
    page = _page()
    assert 'id="new-menu"' in page
    assert 'aria-haspopup="menu" aria-expanded="false" aria-controls="newmenu"' in page
    block = page[page.index('class="newmenu" id="newmenu"') :]
    block = block[: block.index('<div class="crail-body">')]
    entries = re.findall(
        r'class="newmenu-item"[^>]*data-new="([a-z]+)"[^>]*>(.*?)</button>', block, re.S
    )
    assert [slug for slug, _ in entries] == ["bot", "import", "group", "folder", "repo"]
    labels = []
    glyphs = []
    for _, body in entries:
        # 字形列是装饰（`aria-hidden`），文案是它后面的那段文字
        glyph = re.search(r'<span class="mi"\s+aria-hidden="true">([^<]+)</span>', body)
        glyphs.append(glyph.group(1) if glyph else "")
        text = re.sub(r"<[^>]+>", "", body)
        if glyph:
            text = text.replace(glyph.group(1), "", 1)
        labels.append(re.sub(r"\s+", "", text))
    assert labels[0] == "新建Bot"
    assert labels[1] == "导入智能体"  # U22：M5 标签随真实导入流程一起移除
    assert labels[2] == "新建群聊"
    assert labels[3] == "新建分组"
    assert labels[4] == "添加仓库"
    # 字形与原型 P:1027–1031 一致
    assert glyphs == ["+", "⇩", "◎", "▣", "▤"]
    # 每个条目都有 18px 的字形列（`P:933–935`）
    assert len(re.findall(r'<span class="mi"\s+aria-hidden="true">', block)) == 5
    assert ".newmenu-item .mi { width: 18px;" in page


def test_page_plus_menu_geometry_and_motion() -> None:
    """**U01b-S15/S16**：`left:8px; top:52px; width:270px`、radius 14、z-index 30、`popIn .16s`。"""
    page = _page()
    for fragment in (
        ".newmenu { position: absolute; left: 8px; top: 52px; width: 270px; z-index: 30;",
        "border-radius: 14px;",
        "box-shadow: 0 16px 40px rgb(0 0 0 / 22%); padding: 8px;",
        "animation: popIn .16s cubic-bezier(.2,.8,.2,1) both; transform-origin: top left;",
        ".newmenu-item { display: flex; align-items: center; gap: 10px;",
        "transition: background .12s ease; }",
        "#rail { position: relative; }",
    ):
        assert fragment in page, fragment


def test_page_plus_menu_keyboard_and_search_filter() -> None:
    """**U01b-S13/S17**：焦点进搜索框、`↑/↓`+`Enter`、`Escape`、外部点击关闭；搜索**真的筛**（Q4）。"""
    js = _js(_page())
    assert "newMenu.hidden = false;" in js
    assert "newMenuSearch.focus();" in js
    assert "function filterNewMenu() {" in js
    assert "items[i].hidden = !match;" in js
    assert "newMenuEmpty.hidden = shown !== 0;" in js
    assert 'if (ev.key === "Enter") {' in js
    assert "list[menuIndex].click();" in js
    assert 'if (ev.key === "Escape") { ev.preventDefault(); closeNewMenu(true); }' in js
    assert 'if (newMenu.contains(ev.target) || ev.target.closest("#new-menu")) { return; }' in js


def test_page_import_entry_is_enabled_and_opens_the_real_dialog() -> None:
    """**U01b-S18 / Q12 / U22**：`导入智能体` 是**真入口**，不是禁用占位、也不是 M5 标签。

    D29 的口径：已发布界面上不许出现"占位"话术。U22 建了导入器之后，这一条的旧断言（禁用 +
    M5）正好反过来：条目可用、标签移除、点击打开 `#import-modal`，并且那句占位 toast 仍然不许出现。
    """
    page = _page()
    menu = page[page.index('id="newmenu"') : page.index('id="newmenu-empty"')]
    assert 'data-new="import" disabled' not in menu
    assert "aria-disabled" not in menu
    assert '<span class="m5">' not in menu
    assert "导入智能体属于 M5，这里先占位" not in page
    assert 'id="import-modal"' in page
    js = _js(page)
    assert "if (!item || item.disabled) { return; }" in js
    # 菜单项 → 五个界面（U22 起导入真的是其中之一）
    for call in (
        "openNewBotDialog();",
        "openGroupDialog();",
        "openFolderDialog();",
        "openRepoDialog();",
        "openImportDialog();",
    ):
        assert call in js, call


# ---------------------------------------------------------------------------
# 6.3 居中创建弹窗（U01b-S19…S30）
# ---------------------------------------------------------------------------


def test_page_dialogs_are_centered_modal_language() -> None:
    """**U01b-S19/S20/S21**：`.modal{position:fixed;inset:0;place-items:center}`、三档宽度、入场动画。"""
    page = _page()
    for fragment in (
        ".modal { position: fixed; inset: 0; z-index: 60; display: grid; place-items: center; }",
        ".modal[hidden] { display: none; }",
        ".modal-mask { position: absolute; inset: 0; background: rgb(0 0 0 / 50%);",
        "animation: fadeIn .18s ease both; }",
        "width: 540px; max-width: calc(100vw - 32px);",
        "max-height: calc(100vh - 80px); overflow: auto;",
        "border-radius: 20px;",
        "box-shadow: 0 24px 60px rgb(0 0 0 / 35%);",
        "animation: popIn .2s cubic-bezier(.2,.8,.2,1) both; }",
        ".grp-panel { width: 460px;",
        ".nb-panel { width: 460px;",
        # Q5：原型没有退出动画，本刀补 ~140ms 淡出 + 缩小
        ".modal.closing .modal-panel { animation: popOut .14s cubic-bezier(.2,.8,.2,1) both; }",
        "@keyframes popOut {",
        "var DIALOG_EXIT_MS = 140;",
    ):
        assert fragment in page, fragment
    # 四个弹窗 + 每个都有 ✕（Q6：`#grp-close` 在原型里没有 handler）
    for modal in ("newbot-modal", "group-modal", "folder-modal", "addrepo-modal"):
        assert f'id="{modal}"' in page, modal
    assert 'id="grp-close"' in page
    assert page.count("data-close-newbot") >= 2
    assert page.count("data-close-repo") >= 2


def test_page_dialog_close_paths_and_focus_trap() -> None:
    """**U01b-S22/S23**：`Escape` / 遮罩 / `✕` 都关；焦点在 ~30ms 后进第一个输入框，
    Tab 被夹住、关闭还焦点。"""
    js = _js(_page())
    assert "function closeDialog(dlg, restoreFocus) {" in js
    assert 'dlg.classList.add("closing");' in js
    assert "setTimeout(finish, DIALOG_EXIT_MS);" in js
    # U09 门禁（T111）：还焦点前要确认调用者**看得见**；从 `+` 菜单进来的回退到菜单触发钮。
    assert 'invoker.closest("#newmenu")' in js
    assert "invoker.getClientRects().length > 0" in js
    assert "}, 30);" in js  # 原型：~30ms 后聚焦第一个输入框
    assert 'if (ev.key !== "Tab") { return; }' in js
    assert "if (ev.shiftKey && document.activeElement === first)" in js
    assert 'if (ev.key === "Escape") {' in js
    # 遮罩点击：`data-close-*` 属性统一接
    assert 'var node = target && target.closest ? target.closest("[" + attr + "]") : null;' in js
    # `✕` 全部在 `[data-close-*]` 覆盖内（群聊的 `#grp-close` 另外显式接了一条）
    assert 'document.getElementById("grp-close").addEventListener("click", function () {' in js


def test_page_new_bot_dialog_contract() -> None:
    """**U01b-S28/S29**：10 形状 / 8 颜色 / 3 档权限 / maxlength=40；创建走 `bot.create`。"""
    page = _page()
    assert 'id="newbot-modal"' in page
    assert 'id="nb-name"' in page and 'maxlength="40"' in page
    assert len(re.findall(r'class="nb-shape(?: on)?" type="button"', page)) == 10
    assert len(re.findall(r'class="nb-color(?: on)?" type="button"', page)) == 8
    assert page.count('<option value="L') >= 3
    for shape in ("sh1", "sh5", "sh10"):
        assert f'data-shape="{shape}"' in page
    js = _js(page)
    assert "function renderNewBot() {" in js
    assert 'request("bot.create", {' in js
    assert "color: nbColor, avatarSeed: nbShape" in js
    # 名字规则 = 内核的 BOT_NAME_RE（不合规时按钮自己就是禁用的，不拿错误帧当校验）
    assert "var BOT_NAME_RE = /^[a-z][a-z0-9-]{0,31}$/;" in js
    # U01b-S29：零 innerHTML（整页，不只这一块）
    assert "innerHTML" not in page


def test_page_group_dialog_contract() -> None:
    """**U01b-S24/S25/S30**：`maxlength=40`、筛选、`(n)`、整组三态、2–10 才可创建，
    `显示已选` 有实现。"""
    page = _page()
    assert 'id="grp-name-input"' in page and 'maxlength="40"' in page
    assert 'id="grp-filter"' in page
    assert 'id="grp-count"' in page
    assert 'id="grp-show-selected"' in page
    js = _js(page)
    assert "function syncGroupForm() {" in js
    assert "members.length >= 2 && members.length <= 10" in js
    assert "function syncFolderTriState(host) {" in js
    assert "frows[i].indeterminate = checked > 0 && checked < rows.length;" in js
    # Q6：原型里「显示已选」没有 handler；这里真的筛到已勾选的行
    assert "grpOnlySelected = !grpOnlySelected;" in js
    assert "match = match && !!box && box.checked;" in js
    # 创建 = 两个真帧（群聊 + 成员），第二个失败要如实说
    assert 'request("group.create", { name: name }' in js
    assert 'request("group.members.add", { groupId: groupId, botIds: members },' in js
    assert 'toast("群聊已创建，但成员没加上："' in js


def test_page_folder_and_repo_dialogs_contract() -> None:
    """**U01b-S26/S27**：分组 `maxlength=30` + 空名字 no-op；仓库三字段 + 两段提示文案，
    创建走真 `repo.bind`。"""
    page = _page()
    assert 'id="folder-name"' in page and 'maxlength="30"' in page
    assert 'id="repo-name"' in page and 'maxlength="60"' in page
    assert 'id="repo-path"' in page
    assert 'id="repo-upstream"' in page
    assert "按分组选，或一个个选；之后也可以改" in page
    assert "仓库 = 一个群聊 + 代码视图" in page
    js = _js(page)
    assert "if (!name) { return; }                         // 原型：空名字 no-op" in js
    assert 'request("folder.create", { name: name, position: nextFolderPosition() },' in js
    assert 'request("repo.bind", { path: path }' in js
    # 上游字段没有帧：发不出去就说清楚（不假装写进去了）
    assert 'toast("上游「" + upstream + "」没有内核帧，未发送");' in js


# ---------------------------------------------------------------------------
# 6.4 右栏收起撑宽对话列（U01b-S31…S35）
# ---------------------------------------------------------------------------


def test_page_panel_collapse_stretches_the_chat() -> None:
    """**U01b-S31/S32**：右栏从 `344px` 收到 `0px`，对话列因此变宽；网格过渡逐值。

    反向注入靶子（U01b #2）：删掉 `body.side-hidden #view-bot .rkb{…0px}` 这一条，
    这条必须变红。实测宽度（浏览器里量到的 ≥340px）由 `u01b_shell.mjs#chat-stretch` 证明。
    """
    page = _page()
    for fragment in (
        "#view-bot .rkb { display: grid; grid-template-columns: minmax(0, 1fr) 344px;",
        "transition: grid-template-columns .22s cubic-bezier(.2,.8,.2,1); }",
        "body.side-hidden #view-bot .rkb { grid-template-columns: minmax(0, 1fr) 0px; }",
        "body.side-hidden #view-bot .rkb-panel { opacity: 0; pointer-events: none;",
        "transition: opacity .16s ease; }",
    ):
        assert fragment in page, fragment
    js = _js(page)
    assert "function applySideState() {" in js
    assert 'document.body.classList.toggle("side-hidden", hidden);' in js
    assert "sideState[surface] = !sideState[surface];" in js


def test_page_panel_state_persists_per_surface() -> None:
    """**U01b-S33/S34**：状态按界面（bot / code）分开记，刷新后仍在；`?side=hidden` 是演示钩子。"""
    js = _js(_page())
    assert 'var SIDE_STORAGE_KEY = "postel.side.hidden";' in js
    assert "var sideState = { bot: false, code: false };" in js
    assert "sideState.bot = parsed.bot === true;" in js
    assert "sideState.code = parsed.code === true;" in js
    assert 'get("side") === "hidden"' in js
    assert "window.localStorage.setItem(SIDE_STORAGE_KEY, JSON.stringify(sideState));" in js
    # Code 页：右栏收起 → About 消失、内容单列（U01b-S33）
    page = _page()
    assert (
        "body.side-hidden #pg-code .repo-layout { grid-template-columns: minmax(0, 1fr); }" in page
    )
    assert "body.side-hidden #pg-code .repo-layout > .side { display: none; }" in page
    # 切换按钮的 `.on` 与 title 同步（原型 syncSideToggles）
    assert 'toggles[i].title = hidden ? "展开右侧栏" : "收起右侧栏";' in js
    assert 'toggles[i].classList.toggle("on", !hidden);' in js


def test_page_side_toggle_uses_a_class_not_a_dead_id() -> None:
    """**U01b-S35**：原型 `#side-toggle` 规则是死规则（元素只有 class）——本页不抄它。"""
    page = _page()
    assert "#side-toggle{" not in page and "#side-toggle {" not in page
    assert (
        # U01c：原型 `.chat-float`（P:999）是 150ms 三连；本页原来把 color/background 写成
        # .12s（`.rkb-icobtn` 的值），U01c 按原型改回 150ms（U01a-S29 量的就是这条）。
        ".side-toggle { transition: color .15s ease, background .15s ease, transform .15s ease; }"
        in page
    )
    assert 'class="crail-ibtn side-toggle chat-float on"' in page


# ---------------------------------------------------------------------------
# 6.5 toast 与选择器（U01b-S36/S37）
# ---------------------------------------------------------------------------


def test_page_toast_contract() -> None:
    """**U01b-S36**：底部居中、`slideUp .2s`、2400ms 自动消失。

    偏差登记：原型的 `transform:translateX(-50%)` 会被 `animation ... both` 的
    `transform:none` 覆盖（动画结束后不居中），所以本页用只给 toast 的 `toastIn` 关键帧，
    把 `-50%` 写进每一帧——视觉语言不变，居中真的成立（规格 §2 D7）。
    """
    page = _page()
    for fragment in (
        ".toast { position: fixed; left: 50%; bottom: 36px; transform: translateX(-50%);",
        "background: var(--text); color: var(--bg);",
        "border-radius: 999px; z-index: 100;",
        "box-shadow: 0 10px 30px rgb(0 0 0 / 20%);",
        "animation: toastIn .2s ease both;",
        "@keyframes toastIn {",
    ):
        assert fragment in page, fragment
    js = _js(page)
    assert "}, 2400);" in js
    assert "el.textContent = String(text);" in js


def test_page_picker_rows_motion_and_checkbox() -> None:
    """**U01b-S37**：`.grp-mrow`/`.grp-frow` hover `120ms`；勾选框 15×15 + `accent-color`。"""
    page = _page()
    assert ".grp-mrow { display: flex; align-items: center; gap: 9px; padding: 7px 8px;" in page
    assert "transition: background .12s ease; }" in page
    assert ".grp-mrow input { width: 15px; height: 15px; accent-color: var(--text); }" in page
    assert ".grp-frow .cnt { margin-left: auto;" in page


def test_page_defines_the_input_token() -> None:
    """**Q18 / U01a-T05**：`--input` 在原型里被引用但从未定义；本页两套主题各给一个值。"""
    page = _page()
    assert "--input: #f5f5f538;" in page
    assert "--input: #1c1c1c3d;" in page
    assert "border-color: var(--input);" in page


# ---------------------------------------------------------------------------
# 真行为：拖拽落点 / 四个创建面走的是真帧（起真内核 + 真 WS）
# ---------------------------------------------------------------------------


@pytest.fixture
def gw(state_home: Path) -> Iterator[Kernel]:
    with Kernel(state_home) as kernel:
        yield kernel


def _seed(state_home: Path) -> dict[str, str]:
    """造真数据（生产 store，不拼 SQL）：两个分组 + 未分组 Bot + 一个群聊。"""
    protocol = ProtocolStore(state_home / "state.db")
    bots = BotStore(state_home / "state.db")
    try:
        core = protocol.create_folder("核心", position=0)
        upkeep = protocol.create_folder("维护", position=10)
        group = protocol.create_group("维护组")
        builder = bots.create("builder", permission="L1", folder_id=core.folder_id)
        loose = bots.create("scratch", permission="L1")
        protocol.add_members(group.group_id, [builder.bot_id])
        return {
            "core": core.folder_id,
            "upkeep": upkeep.folder_id,
            "group": group.group_id,
            "builder": builder.bot_id,
            "scratch": loose.bot_id,
        }
    finally:
        bots.close()
        protocol.close()


def test_u01b_cross_folder_move_persists_through_the_frame(gw: Kernel, state_home: Path) -> None:
    """**U01b-S02/S10 的帧层**：`bot.update{folderId}` 成功 → `bot.list` 真的把 Bot 放在新分组里。

    浏览器脚本证明"拖拽会发这个帧"；这里证明"这个帧真的把分组改掉，而且重读得到"——
    两半合起来才是"顺序/分组是服务端的"。
    """
    ids = _seed(state_home)

    async def run() -> dict[str, Any]:
        ticket = gw.fetch_page()[0]

        async def call(
            ws: Any, rid: str, method: str, params: dict[str, object]
        ) -> dict[str, object]:
            await ws.send(
                json.dumps({"type": "req", "id": rid, "method": method, "params": params})
            )
            return decode_frame(await ws.recv())

        async with websockets.connect(gw.ws_url(ticket)) as ws:
            before = frame_result(await call(ws, "c1", "bot.list", {}))["data"]
            moved = frame_result(
                await call(
                    ws, "c2", "bot.update", {"botId": ids["builder"], "folderId": ids["upkeep"]}
                )
            )["data"]
            after = frame_result(await call(ws, "c3", "bot.list", {}))["data"]
            return {"before": before, "moved": moved, "after": after}

    payload: Any = asyncio.run(run())
    before = {row["botId"]: row["folderId"] for row in payload["before"]}
    after = {row["botId"]: row["folderId"] for row in payload["after"]}
    assert before[ids["builder"]] == ids["core"]
    assert payload["moved"]["folderId"] == ids["upkeep"]
    assert after[ids["builder"]] == ids["upkeep"]
    # 未分组的那一个没被动
    assert after[ids["scratch"]] is None


def test_u01b_create_surfaces_round_trip_through_frames(gw: Kernel, state_home: Path) -> None:
    """**U01b-S25/S26/S28 的帧层**：四个创建面各自的真帧都真的落库，重读得到。"""
    ids = _seed(state_home)

    async def run() -> dict[str, Any]:
        ticket = gw.fetch_page()[0]

        async def call(
            ws: Any, rid: str, method: str, params: dict[str, object]
        ) -> dict[str, object]:
            await ws.send(
                json.dumps({"type": "req", "id": rid, "method": method, "params": params})
            )
            return decode_frame(await ws.recv())

        async with websockets.connect(gw.ws_url(ticket)) as ws:
            created_bot: Any = frame_result(
                await call(
                    ws,
                    "c1",
                    "bot.create",
                    {
                        "name": "qa-1",
                        "permission": "L2",
                        "color": "#F5A03C",
                        "avatarSeed": "sh4",
                    },
                )
            )["data"]
            bot = created_bot
            folder = frame_result(
                await call(
                    ws,
                    "c2",
                    "folder.create",
                    {
                        "name": "新分组",
                        "position": 30,
                    },
                )
            )["data"]
            created_group: Any = frame_result(
                await call(ws, "c3", "group.create", {"name": "新群聊"})
            )["data"]
            group = created_group
            members = frame_result(
                await call(
                    ws,
                    "c4",
                    "group.members.add",
                    {
                        "groupId": group["groupId"],
                        "botIds": [bot["botId"], ids["builder"]],
                    },
                )
            )["data"]
            bots = frame_result(await call(ws, "c5", "bot.list", {}))["data"]
            folders = frame_result(await call(ws, "c6", "folder.list", {}))["data"]
            groups = frame_result(await call(ws, "c7", "group.list", {}))["data"]
            return {
                "bot": bot,
                "folder": folder,
                "group": group,
                "members": members,
                "bots": bots,
                "folders": folders,
                "groups": groups,
            }

    payload: Any = asyncio.run(run())
    assert payload["bot"]["name"] == "qa-1"
    assert payload["bot"]["permission"] == "L2"
    assert payload["bot"]["color"] == "#F5A03C"
    assert payload["bot"]["avatarSeed"] == "sh4"
    assert payload["folder"]["position"] == 30
    assert any(row["name"] == "新分组" for row in payload["folders"])
    assert any(row["name"] == "新群聊" for row in payload["groups"])
    assert len(payload["members"]["memberIds"]) == 2
    assert any(row["name"] == "qa-1" for row in payload["bots"])


def test_u01b_duplicate_bot_name_returns_a_mapped_error(gw: Kernel, state_home: Path) -> None:
    """**U01b 边界 B20**：重名创建失败时回 `ALREADY_EXISTS`，
    弹窗把它映射成中文（不弹成功 toast）。"""
    _seed(state_home)

    async def run() -> dict[str, object]:
        ticket = gw.fetch_page()[0]

        async def call(
            ws: Any, rid: str, method: str, params: dict[str, object]
        ) -> dict[str, object]:
            await ws.send(
                json.dumps({"type": "req", "id": rid, "method": method, "params": params})
            )
            return decode_frame(await ws.recv())

        async with websockets.connect(gw.ws_url(ticket)) as ws:
            return await call(ws, "c1", "bot.create", {"name": "builder", "permission": "L1"})

    payload: Any = asyncio.run(run())
    assert payload["ok"] is False
    assert payload["error"]["code"] == "ALREADY_EXISTS"
    # 该码在全局表里（弹窗的 dialogErrorText 会取到中文，不会把码名贴在脸上）
    assert errors.ERROR_TEXT["ALREADY_EXISTS"].strip()
