"""U01c · 左栏完整化：每段 `+`、状态点、计数、页脚、搜索、类型 token。

这里断的是**文本契约**（页面里必须有这条 id / 声明 / 文案），不是 DOM 行为——
真行为由 `tools/acceptance/u01c_rail.mjs`、`u_tokens.mjs`、`u_motion.mjs` 在真 Chrome 里证。
两类证据分工见 06-pitfalls T9；本文件里能断的只有"意图存在"，不要把它当成"行为正确"。

规格：[`docs/design/issues/U01c-rail-completeness.md`](../../docs/design/issues/U01c-rail-completeness.md)。
"""

from __future__ import annotations

import re

from postel_studio.api import errors
from postel_studio.web import assets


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


def _rail_js(page: str) -> str:
    """从 `<!-- U01c` 那段注释起、到 `// S18 D6` 之间，就是左栏元数据那一半的 JS。"""
    start = page.index("U01c · 左栏的「元数据」那一半")
    end = page.index("// S18 D6：`hint` 是「为什么断了")
    return page[start:end]


def _function_body(page: str, name: str) -> str:
    start = page.index(f"function {name}(")
    depth = 0
    for index in range(start, len(page)):
        char = page[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return page[start : index + 1]
    raise AssertionError(f"没有找到 {name} 的函数体")


# ---------------------------------------------------------------------------
# 顶行 / 每段 `+` / 空态动作（S03、S11、S19、S27）
# ---------------------------------------------------------------------------


def test_page_has_rail_top_row_search_and_notifications() -> None:
    """**U01a-S11/S27**：顶行是 搜索 / 通知 / 新建 三颗钮，三颗都有 title 与 aria-label。"""
    page = _page()
    top = page[page.index('<div class="crail-top">') : page.index('<div class="crail-search"')]
    assert (
        top.index('id="rail-search-btn"')
        < top.index('id="rail-notify"')
        < top.index('id="new-menu"')
    )
    for fragment in (
        'id="rail-search-btn" type="button" title="搜索"',
        'aria-label="搜索"',
        'id="rail-notify" type="button" title="通知"',
        'aria-label="通知"',
        'id="new-menu" type="button" title="新建"',
        'aria-label="新建"',
    ):
        assert fragment in top, fragment
    # 搜索框与通知浮层的容器都在页面上（初始 hidden，由 JS 打开）。
    assert '<div class="crail-search" id="rail-search" hidden>' in page
    assert (
        '<div class="crail-pop" id="rail-notify-pop" role="dialog" aria-label="通知" hidden>'
        in page
    )
    assert 'id="rail-notify-count"' in page


def test_page_has_per_section_create_buttons() -> None:
    """**U01a-S03/S19**：Bots / 群聊 段头各一颗 `+`，仓库没有；空态各有自己的动作。"""
    page = _page()
    assert (
        '<div class="crail-sec">Bots<button class="csec-add" id="new-bot" type="button"\n'
        '        title="新建 Bot" aria-label="新建 Bot">+</button></div>' in page
    )
    assert (
        '<div class="crail-sec">群聊<button class="csec-add" id="new-group-inline" type="button"\n'
        '        title="新建群聊" aria-label="新建群聊">+</button></div>' in page
    )
    assert '<div class="crail-sec">仓库</div>' in page
    assert 'id="new-repo"' not in page
    # 空态的「新建」三类动作（U01a-S19：每个空态都给出自己的下一步）。
    assert (
        '<div class="rail-empty-act"><button id="rail-bots-add" type="button">新建 Bot</button>'
        "</div>" in page
    )
    assert (
        '<div class="rail-empty-act"><button id="rail-groups-add" type="button">新建群聊</button>'
        "</div>" in page
    )
    assert (
        '<div class="rail-empty-act"><button id="rail-repos-add" type="button">添加仓库</button>'
        "</div>" in page
    )
    # 段 `+` 与空态动作走的是 U01b **已有**的那四个弹窗，不新建创建路径。
    for opening in (
        'if (action === "bot") { openNewBotDialog(); }',
        # U16: the dialog now takes an optional repo, so a repo without a Bot can create one.
        "function openNewBotDialog(folderId, repoId) {",
        "function openGroupDialog() {",
        "function openRepoDialog() {",
    ):
        assert opening in page, opening
    assert 'newBot.addEventListener("click", function () { open("bot"); });' in page


def test_page_rail_search_is_a_real_filter() -> None:
    """**U01a-S11**：搜索筛的是**已经渲染的行**，且不碰 `data-state`（筛选不是空态）。"""
    page = _page()
    assert "function applyRailFilter() {" in page
    assert "function setRailFilter(value) {" in page
    body = _function_body(page, "applyRailFilter")
    # 两个轴分开：筛选写 `data-filtering` / `data-nomatch`，`data-state` 不在这里被改。
    assert 'railEl.dataset.filtering = "1"' in body
    assert "section.dataset.nomatch" in body
    assert "data-state" not in body and ".dataset.state" not in body
    # 行按名字 + 摘要匹配（`railRowHaystack`），不是按 id 猜。
    assert "function railRowHaystack(row) {" in page
    assert 'row.querySelector(".nm")' in page
    # 输入框真的接在这条链上（不是装饰性的按钮）。
    assert (
        'searchInput.addEventListener("input", function () { setRailFilter(searchInput.value); });'
        in page
    )
    # 筛选后重建的行也要重新贴回筛选态（列表刷新不会把筛选丢掉）。
    assert page.count("applyRailFilter();") >= 4


def test_page_rail_notifications_use_real_counts() -> None:
    """**U01a-S11/S09**：角标与仓库 `.cnt` 都来自 `candidate.list`，读不到就不出数字。"""
    page = _page()
    assert 'request("candidate.list", { repoId: repoId, reviewState: "local_only" },' in page
    assert "function setNotifyCount(total) {" in page
    assert "function refreshNotify() {" in page
    assert "function applyRepoCount(row, repoId) {" in page
    # 「未知」不是 0：读失败单独记账，且角标只有在有真实数字时才出现。
    assert "railPendingFailed[repoId] = true;" in page
    assert "setNotifyCount(info.failed ? null : info.total);" in page
    assert 'pill.title = count + " 个待审变更";' in page


# ---------------------------------------------------------------------------
# 状态点 / 时间戳（S06、S07、Q22）
# ---------------------------------------------------------------------------


def test_rail_status_dot_comes_from_frame_state() -> None:
    """**U01a-S07 / Q22**：状态点只认 run/turn/任务状态，**绝不**从 Bot 名字推。

    反向注入（`tests/test_reverse_checks.py` 的 U01c #1）把 `railStatusFor` 里的会话分支
    换成按名字分支，这条必须红——所以这里既断言"读的是帧状态"，也断言"没有名字分支"。
    """
    page = _page()
    body = _function_body(page, "railStatusFor")
    for fragment in (
        "if (railLiveRun[botId]) { return railLiveRun[botId]; }",
        'if (task === "running") { return RAIL_RUN_TEXT.running; }',
        'if (task === "queued") { return RAIL_RUN_TEXT.queued; }',
        'if (railSessionState[botId] === "active") { return RAIL_RUN_TEXT.running; }',
    ):
        assert fragment in body, fragment
    assert ".name" not in body
    assert "Builder" not in body and "builder" not in body
    # 三个数据源都在页面上真的被请求/订阅。
    assert 'request("session.get", { threadId: String(threadId), botId: id }' in page
    assert 'request("task.latest", { botId: id }' in page
    assert '"run.started", "run.updated"' in page  # subscribeTopics
    # 事件钩子必须**先于**会话渲染器：否则打开着的那一路会认领并 return。
    assert page.index("railNoteRun(frame.topic, frame.data);") < page.index(
        'typeof onChatEvent === "function"'
    )
    # 状态是文字，不只是颜色（snippet **第一段**就是它；D09 的角色徽标排在它后面，
    # 所以这条断言同时钉住「状态仍是第一段」的顺序契约）。
    assert 'snip.appendChild(document.createTextNode(status.text + " · "));' in page
    assert "snip.appendChild(roleBadge(bot.role));" in page
    assert '" 权限 " + String(bot.permission' in page
    assert 'dot.title = "状态：" + status.text;' in page


def test_rail_timestamp_comes_from_last_message_at() -> None:
    """**U01a-S06**：时间戳只读会话的 `lastMessageAt`；没有会话就留空，不编一个钟点。"""
    page = _page()
    body = _function_body(page, "applyRailMeta")
    assert "var thread = railThreads.bot[botId];" in body
    assert 'time.textContent = thread ? railTimeText(thread.lastMessageAt) : "";' in body
    assert '"这个 Bot 还没有消息"' in body
    assert '"还没有会话"' in body
    # `thread.list` 只取一次，按 lastMessageAt desc 的第一条即最新会话。
    assert 'request("thread.list", { limit: 100 }' in page
    assert "if (!railThreads[kind] || railThreads[kind][key]) { continue; }" in page


# ---------------------------------------------------------------------------
# 类型 token（T06）与两个已修缺陷（F2/F3）
# ---------------------------------------------------------------------------


def test_page_defines_the_type_scale_tokens() -> None:
    """**U01a-T06**：`--font` / `--cjk` / `--mono` 按原型 `:root`（P:11–13）定义并被 body 使用。

    反向注入（U01c #2）删掉 `--font` 那一行，这条必须红。
    """
    page = _page()
    for fragment in (
        '--font: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans", Helvetica, Arial,\n'
        "      sans-serif;",
        '--cjk: "Noto Sans SC", var(--font);',
        '--mono: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;',
    ):
        assert fragment in page, fragment
    # body 用 --cjk（原型 P:46）；壳（body.shell）用 --font（P:618）。
    assert "font-size: 16px; line-height: 1.7; font-family: var(--cjk);" in page
    assert "font-family: var(--font); }" in page
    # 页面里不再有第二份字面等宽栈：等宽一律走 --mono（`--rk-mono` 也是别名）。
    assert 'font-family: ui-monospace, "SF Mono", Menlo, monospace' not in page
    assert "--rk-mono: var(--mono);" in page


def test_rail_has_no_text_transform() -> None:
    """**U00b F3**：原型 `.crail-sec` 没有 `text-transform`；多一条会把 Bots 渲染成 BOTS。"""
    page = _page()
    sec = page[page.index("  .crail-sec {") : page.index("  /* 段头的 `+`")]
    # 去掉注释再断言：注释里**提到**这条缺陷是文档，不是声明。
    declarations = re.sub(r"/\*[\s\S]*?\*/", "", sec)
    assert "text-transform" not in declarations
    assert "display: flex" in sec  # 原型 P:863 的 flex 行（`+` 不换行、段头 34px）


def test_rail_rows_animate_their_background() -> None:
    """**U00b F2**：原型 `.cbot,.cgroup,.crepo` 有 `transition:background .14s ease`（P:998）。"""
    page = _page()
    rule = page[page.index("  .cbot, .cgroup, .crepo, .folder-h {") :]
    rule = rule[: rule.index("}")]
    assert "transition: background .14s ease;" in rule


def test_page_declares_no_rail_deep_link() -> None:
    """**U01a-S22 的 n/a 证据**：冻结原型没有 bot/群聊/仓库的 URL 状态，本页也就不发明一个。

    原型只有 `?rail=collapsed`（P:2068）、`?side=hidden`（P:2362）、`?theme=`（P:2088）、
    `?settings=1`（P:2091）、`?newbot=1`（P:2273）与 `?page=<repo tab>`（P:2422）。选择状态的
    深链没有可抄的对象，所以这一行是 n/a 而不是"实现一个原型没有的功能"。
    """
    page = _page()
    for invented in ("?bot=", "?group=", "?repo=", "history.replaceState", "history.pushState"):
        assert invented not in page, invented
    # 页面里唯一读 URL 的地方仍是 U02/U07 的既有参数（side / theme 走存储与匹配媒体）。
    assert 'new URLSearchParams(window.location.search).get("side")' in page
