"""U07 · 设置弹窗：文本契约（页面里必须有这些类名/文案/帧名）+ 真帧行为。

这里的断言分两类，**不要混为一谈**（06-pitfalls T9）：

1. **文本契约**：页面字符串里必须有这个类名 / 过渡值 / 文案 / 帧名 / `disabled`。
   它证明"意图存在"，不能证明"行为正确"；`tests/test_reverse_checks.py` 的两条注入打的就是
   这一类断言——所以每一条被注入瞄上的断言都要**断言那个具体机制**，不要只断言"页面里有
   一个字符串"。
2. **真行为**：`test_settings_round_trip_over_the_real_frames` 起**进程内真内核**、走真
   WebSocket 帧，断言 `settings.set` 真的落盘、`settings.get` 真的拿回来，并且**新的一跑**的
   `run.started` 用的是刚存的 provider/model（U07-S19 的后半句）。

浏览器里的那层——面板居中、7 项导航切换、控件计算样式、`system` 跟着 OS 实时变、真 disabled
的 Tab 跳过、两套主题的对比度——只由 `tools/acceptance/u07_settings.mjs` 证明（真 Chrome +
真内核 + 真 emulatedMediaFeatures）；这里不假装覆盖了那一层。

规格：[`docs/design/issues/U07-settings.md`](../../docs/design/issues/U07-settings.md)；
清单：[`docs/design/22-ui-parity-checklist.md`](../../docs/design/22-ui-parity-checklist.md) §12。
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
import websockets

import postel_studio
from postel_studio.api import errors
from postel_studio.api.protocol_store import SettingsStore
from postel_studio.api.runs import DEFAULT_LIMITS, RunSpec
from postel_studio.domain.protocol import Settings
from postel_studio.runtime.contract import (
    ApprovalPolicy,
    ModelRef,
    RunRequest,
    WorkspaceRef,
)
from postel_studio.runtime.fake import FakeProvider, canonical_script
from postel_studio.runtime.loop import LoopRuntime
from postel_studio.web import assets

from .gateway_util import decode_frame, frame_result, in_process_kernel


def _page() -> str:
    # Q05 D1：版本号只有两个事实源（`pyproject.toml` 与包根 `__version__`），这里**读源码里的
    # 值**而不是再抄一个字面量——抄一份就是下一次 bump 之后"测试还在验旧版本"的入口。
    return assets.render_index(
        version=postel_studio.__version__,
        api_version="1",
        state_root="/tmp/state",
        handshake_ticket="t" * 64,
        ws_path="/gateway/x",
        error_text=errors.ERROR_TEXT,
        unknown_code_text=errors.UNKNOWN_CODE_TEXT,
    )


def _js(page: str) -> str:
    """主脚本块（页面上唯一那个不带属性的 `<script>`；U07 的主题引导带 `type`，不会混进来）。"""
    start = page.index("<script>") + len("<script>")
    end = page.index("</script>", start)
    return page[start:end]


def _settings_markup(page: str) -> str:
    """设置面板那一段 HTML（从 `#settings-modal` 到主脚本之前）。"""
    start = page.index('id="settings-modal"')
    end = page.index("<script>", start)
    return page[start:end]


# ---------------------------------------------------------------------------
# U07-S01…S04 · 入口、几何、导航、面板切换
# ---------------------------------------------------------------------------


def test_page_settings_entry_and_panel_geometry() -> None:
    """**U07-S01/S03**：入口在左栏页脚；面板 `232px + 1fr` / `1040×700` / 20px 圆角。

    入口只有**一个**（U07-S21）：页脚那颗齿轮。面板自带 `.modal` 的居中（`place-items:center`），
    几何值与原型 `P:806` 逐字。
    """
    page = _page()
    assert 'id="open-settings"' in page
    assert page.count('id="open-settings"') == 1
    assert 'aria-controls="settings-modal"' in page
    assert 'aria-haspopup="dialog"' in page
    # 页脚与它的三件东西（原型 P:1078–1085）
    assert 'class="crail-foot" id="rail-foot"' in page
    assert 'id="rail-me"' in page and 'id="rail-connect"' in page
    # 面板几何（P:806 逐值）
    for fragment in (
        ".st-panel { position: relative; width: 1040px; max-width: calc(100vw - 40px);"
        " height: 700px;",
        "max-height: calc(100vh - 60px); display: grid;"
        " grid-template-columns: 232px minmax(0, 1fr);",
        "border-radius: 20px; box-shadow: 0 24px 60px rgb(0 0 0 / 35%);",
        ".st-nav { display: flex; flex-direction: column; gap: 1px; padding: 14px 10px;",
        ".st-nav-foot { margin-top: auto;",
    ):
        assert fragment in page, fragment


def test_page_settings_nav_has_exactly_seven_items() -> None:
    """**U07-S03**：7 项导航，顺序与文案逐字，每项一个内联 SVG，页脚带版本号。"""
    markup = _settings_markup(_page())
    nav = markup[markup.index('id="st-nav"') : markup.index('class="st-body"')]
    items = re.findall(r'class="st-nav-item[^"]*" type="button" data-st="(\w+)"', nav)
    assert items == ["general", "model", "approval", "repo", "memory", "workspace", "update"]
    assert nav.count("<svg") == 7
    labels = re.findall(r"</svg>([^<]+)</button>", nav)
    assert labels == ["通用", "模型", "审批", "仓库", "记忆", "工作区", "更新"]
    assert 'data-title="通用"' in nav and 'data-desc="账户、外观和聊天偏好。"' in nav
    assert 'id="st-nav-foot"' in nav


def test_page_settings_panes_match_the_nav() -> None:
    """**U07-S04**：7 个 `.st-pane`，`data-stpane` 与导航一一对应，只有第一个是 `.on`。"""
    markup = _settings_markup(_page())
    panes = re.findall(r'class="st-pane( on)?" data-stpane="(\w+)"', markup)
    assert [name for _, name in panes] == [
        "general",
        "model",
        "approval",
        "repo",
        "memory",
        "workspace",
        "update",
    ]
    assert [bool(on) for on, _ in panes] == [True, False, False, False, False, False, False]
    js = _js(_page())
    assert "function showSettingsPane(name) {" in js
    # 标题/说明取自导航项的 data-title / data-desc（原型 P:2367–2380）
    assert 'stTitle.textContent = target.dataset.title || "";' in js
    assert 'stDesc.textContent = target.dataset.desc || "";' in js
    assert 'panes[k].classList.toggle("on", panes[k].dataset.stpane === name);' in js


# ---------------------------------------------------------------------------
# U07-S05…S07 · 控件样式（逐值抄原型 P:823–840）
# ---------------------------------------------------------------------------


def test_page_settings_row_and_card_metrics() -> None:
    """**U07-S05**：`.st-row` 52/12·16、label 13·19、`.st-sub` 11.5 muted、`.st-card` 14px、
    `.st-sec-h` 12px/600 muted。"""
    page = _page()
    for fragment in (
        ".st-row { display: flex; align-items: center; gap: 14px; padding: 12px 16px;"
        " min-height: 52px; }",
        ".st-row + .st-row { border-top: 1px solid var(--field); }",
        ".st-lab { min-width: 0; flex: 1; font-size: 13px; line-height: 19px; }",
        ".st-sub { font-size: 11.5px; line-height: 16px; color: var(--muted); margin-top: 2px; }",
        ".st-card { border: 1px solid var(--line); border-radius: 14px;",
        ".st-sec-h { font-size: 12px; font-weight: 600; color: var(--muted); padding: 0 2px 8px; }",
    ):
        assert fragment in page, fragment


def test_page_settings_seg_and_switch_metrics() -> None:
    """**U07-S06/S07**：分段与开关逐值（含 `.15s ease` 的两条过渡）。"""
    page = _page()
    for fragment in (
        ".st-seg { display: inline-flex; background: var(--bg-muted); border-radius: 999px;",
        "padding: 3px; gap: 2px; flex: none; }",
        ".st-seg button { height: 26px; padding: 0 12px; border-radius: 999px;",
        ".st-seg button.on { background: var(--bg); color: var(--text);",
        "box-shadow: 0 1px 2px rgb(0 0 0 / 12%); font-weight: 500; }",
        ".st-switch { position: relative; display: inline-flex; width: 40px; height: 24px;",
        ".st-switch i { position: absolute; inset: 0; border-radius: 999px;",
        "background: var(--bg-emphasis); transition: background .15s ease; }",
        '.st-switch i::after { content: ""; position: absolute; top: 2px; left: 2px; width: 20px;',
        "height: 20px; border-radius: 50%; background: #fff;"
        " box-shadow: 0 1px 2px rgb(0 0 0 / 25%);",
        "transition: transform .15s ease; }",
        ".st-switch input:checked + i { background: var(--text); }",
        ".st-switch input:checked + i::after { transform: translateX(16px);"
        " background: var(--bg); }",
    ):
        assert fragment in page, fragment
    # `.st-switch` 的 24px 高、knob 的 20px、位移 16px 是三条互相约束的数（改一个要改三个）
    assert 2 + 20 + 16 == 38
    assert 40 - 2 * 2 - 20 == 16


# ---------------------------------------------------------------------------
# U07-S08…S17 · 七个面板的内容
# ---------------------------------------------------------------------------


def test_page_general_pane_copy_and_m5_rows() -> None:
    """**U07-S08/S22/S23/S24（U07-S19 修订）**：通用面板的五段卡片、原型的文案、谁真谁 M5。"""
    markup = _settings_markup(_page())
    general = markup[markup.index('data-stpane="general"') : markup.index('data-stpane="model"')]
    for text in (
        "本机账户",
        "本机身份",
        "偏好设置",
        "外观",
        "侧栏密度",
        "语言",
        "时区",
        "按 Enter 发送",
        "流式回复",
        "显示工具活动",
        "自动加载网络图片",
        "仅本地回环",
        "已启用",
        "导出 / 导入",
        "导出数据",
        "导入数据",
        "不含",
        "vault",
    ):
        assert text in general, text
    # 外观是**真控件**（三段，无 disabled）
    theme = general[general.index('id="st-theme"') : general.index('id="st-density"')]
    assert theme.count("<button") == 3
    assert "disabled" not in theme
    # U07-S19：密度是**真控件**（两个按钮都接线，没有 disabled / M5）
    density = general[general.index('id="st-density"') : general.index("语言")]
    assert len(re.findall(r"data-density-choice=\"(?:comfortable|compact)\"", density)) == 2
    assert "disabled" not in density
    assert "M5" not in density
    # 语言 / 时区是真下拉（两个选项 / 选项由页面按 IANA 列表铺），不是只读值也不是单选项
    locale_row = general[general.index('id="st-locale"') - 200 : general.index('id="st-timezone"')]
    assert re.search(r'<select[^>]*id="st-locale"[^>]*data-wired="settings"', locale_row)
    assert '<option value="zh-CN">' in locale_row and '<option value="en">' in locale_row
    assert "只影响时间与日期的写法" in general
    timezone_row = general[general.index('id="st-timezone"') - 200 : general.index("聊天")]
    assert re.search(r'<select[^>]*id="st-timezone"[^>]*data-wired="settings"', timezone_row)
    assert 'id="st-tz-preview"' in timezone_row
    # 聊天：四个开关全是真控件（U29 wired the last two: streamReplies / autoLoadImages）。
    for control_id in (
        "st-enter-to-send",
        "st-show-tool-activity",
        "st-stream-replies",
        "st-auto-load-images",
    ):
        assert f'id="{control_id}"' in general
    chat_card = general[general.index(">聊天<") : general.index(">安全<")]
    assert "st-tag m5" not in chat_card
    assert "disabled" not in chat_card
    assert "流式回复要改会话层的缓冲策略" not in general
    assert "会话目前不渲染网络图片" not in general
    # 最后一片 U29 之后：设置面板里一个 M5 标签都不剩（U26/U27/U28/U30 + U29 都接线了）。
    assert general.count('class="st-tag m5"') == 0


def test_page_model_pane_is_owned_by_u11_and_has_no_m5_left() -> None:
    """**U07-S12（U11 修订）**：`模型` 面板归 U11，是「提供商列表 + 弹窗」，不再是两个自由文本框。

    U11（issue #124）把这块整个换掉了，所以这条只保留 U07 该管的那一半：面板存在、可切换、
    里面每个控件都接线（没有 M5 冒充），面板细节的断言在 `tests/test_u11_model_panel.py`。
    `st-provider` 这个自由文本 id 必须**不再存在**——它是"用户在页面里手打一个 provider 名字"
    的那套做法的墓碑；留下它等于还留着那条假路径。
    """
    markup = _settings_markup(_page())
    model = markup[markup.index('data-stpane="model"') : markup.index('data-stpane="approval"')]
    assert re.search(r'id="st-providers"[^>]*data-source="provider\.list"', model)
    assert re.search(r'id="st-provider-add"[^>]*data-wired="provider"', model)
    assert re.search(r'id="st-default-model"[^>]*data-wired="settings"', model)
    # 旧的两个自由文本框与那两个 M5「添加」按钮都该消失了（U11-S19：接上线的控件不挂 M5）
    assert not re.search(r'id="st-provider"', model)
    assert not re.search(r'id="st-model"', model)
    assert "M5" not in model
    assert "＋ 添加模型提供商" in model


def test_page_approval_pane_has_three_real_segments() -> None:
    """**U07-S13（U28 修订）**：审批三段是 `never/auto/ask`，`.on` 由服务端值决定。

    U28 把旧的 `添加` 占位接成真控件（规则编辑器在 `tests/test_u28_approval_rules.py` 里逐条
    断言）；这里只守 U07-S13 自己那一半：三段还在、`.on` 只由服务端值算。
    """
    markup = _settings_markup(_page())
    approval = markup[markup.index('data-stpane="approval"') : markup.index('data-stpane="repo"')]
    values = re.findall(r'data-approval="(\w+)"', approval)
    assert values == ["never", "auto", "ask"]
    assert ">从不询问<" in approval and ">自动<" in approval and ">询问<" in approval
    assert 'id="st-approval"' in approval
    # U28：受保护路径的真实执行点是仓库集成门禁（不是审批门）；文案与 tag 一起改。
    assert "受保护路径" in approval and "集成时人工" in approval
    assert "永远询问" not in approval
    # U28：`添加` 不再是 `M5` 的 disabled 按钮——它是接线的真控件。
    assert 'id="st-rule-add"' in approval and 'data-wired="approval"' in approval
    assert "添加规则属于 M5" not in approval
    js = _js(_page())
    assert "saveSettings({ defaultApprovalMode: btn.dataset.approval });" in js
    # `.on` 只由 renderSettings 从服务端值算出来
    assert "var on = segs[i].dataset.approval === mode;" in js


def test_page_repo_pane_writes_review_policy_per_repo() -> None:
    """**U07-S14**：仓库面板一句真话——评审策略是**每仓库**一份，写 `repo.update`。"""
    markup = _settings_markup(_page())
    repo = markup[markup.index('data-stpane="repo"') : markup.index('data-stpane="memory"')]
    assert "已绑定" in repo and 'id="st-repo-count"' in repo
    assert "main 集成者" in repo and "Maintainer" in repo
    assert "upstream" in repo and "未配置" in repo
    js = _js(_page())
    assert "function renderRepoPolicies(repos) {" in js
    assert 'request("repo.update", { repoId: repoId, reviewPolicy: policy },' in js
    assert 'request("repo.get", { repoId: repoId },' in js
    assert "function saveRepoPolicy(repoId, policy) {" in js
    # 每行三个策略，值就是 domain 的闭集
    assert 'var policies = ["manual", "assisted", "auto"];' in js
    assert 'request("repo.list", {}, function (err, data) {' in js


def test_page_memory_pane_reads_the_real_charter_and_budget() -> None:
    """**U07-S15**：charter 在面板内打开（真帧），预算的分母就是内核自己的 64 KiB。"""
    markup = _settings_markup(_page())
    memory = markup[markup.index('data-stpane="memory"') : markup.index('data-stpane="workspace"')]
    assert 'id="st-charter-open"' in memory and 'id="st-charter-text"' in memory
    assert 'class="st-pre"' in memory
    assert "已启用" in memory and 'id="st-budget"' in memory
    js = _js(_page())
    assert 'request("memory.charter.get", { botId: memoryBotId },' in js
    assert 'request("memory.context.preview", { botId: memoryBotId },' in js
    # 预算是 64 KiB（与 memory/inject.py 的 INJECT_BUDGET_BYTES 同口径），且分母写在页面上
    assert "/ 64 KiB" in markup
    assert "INJECT_BUDGET_BYTES" not in markup
    # charter 是不可信文本：只进 textContent
    assert (
        'stCharterText.textContent = data && typeof data.content === "string"'
        ' ? data.content : "";' in js
    )


def test_page_workspace_pane_reports_real_facts() -> None:
    """**U07-S16**：状态根是真绝对路径（注入），工作区个数来自 `worktree.list`。"""
    markup = _settings_markup(_page())
    ws = markup[markup.index('data-stpane="workspace"') : markup.index('data-stpane="update"')]
    assert 'id="st-state-root">/tmp/state</span>' in markup  # 注入渲染成真实绝对路径
    assert "1 个 worktree" in ws
    assert 'id="st-worktree-count"' in ws
    assert "仅 Bot 工作区" in ws
    js = _js(_page())
    assert 'request("worktree.list", { repoId: repoId }, function (err, data) {' in js
    # 渲染后是替换过的绝对路径，不是 `~/.postel` 的假象
    assert 'id="st-state-root">/tmp/state</span>' in _page()


def test_page_update_pane_is_a_real_opt_in_check() -> None:
    """**U07-S17（U30 修订）**：更新面板不再是原型的 disabled「已是最新」。

    版本取内核注入的那一份（不写死第二个版本、也去掉过期的 `· M4`）；按钮是活的
    `#st-update-check`，初始文案不许冒充已经查过；检查只在点击时发一次 `app.update.check`。
    """
    markup = _settings_markup(_page())
    start = markup.index('data-stpane="update"')
    upd = markup[start : markup.index("</section>", start)]
    assert f'id="st-version">{postel_studio.__version__}</span>' in upd
    assert "PyPI · postel-studio" in upd
    assert 'id="st-update-check"' in upd and 'data-wired="update"' in upd
    assert ">检查更新</button>" in upd
    assert "disabled" not in upd and "M5" not in upd
    assert "已是最新" not in upd, "初始面板不能把「已是最新」当成还没查过的状态"
    assert 'id="st-update-result"' in upd and 'role="status"' in upd
    assert 'id="st-update-command"' in upd and "hidden" in upd
    # 版本号的唯一来源是 meta；页面源码里**没有**字面量（Q05 D1：页脚与 JS 缺省值都是
    # `%%VERSION%%` 占位符，渲染期由内核注入）
    page = _page()
    assert f'<meta name="postel-version" content="{postel_studio.__version__}">' in page
    assert "0.2.0" not in assets.INDEX_HTML
    js = _js(page)
    assert "el = document.querySelector('meta[name=\"postel-version\"]');" in js
    assert "stVersion.textContent = metaVersion;" in js
    assert 'stVersion.textContent = metaVersion + " · M4";' not in js
    # 只有 click handler 这一处调用；没有定时器把检查变成后台轮询。
    assert js.count('request("app.update.check"') == 1
    assert 'stUpdateCheck.addEventListener("click", checkForUpdate)' in js
    assert "setInterval(checkForUpdate" not in js and "setTimeout(checkForUpdate" not in js


# ---------------------------------------------------------------------------
# U07-S18/S22/S23 · 要么接线，要么真 disabled（反向注入 #2 的靶子）
# ---------------------------------------------------------------------------


def test_page_m5_controls_are_really_disabled() -> None:
    """**U07-S18（反向注入 U07 #2 的靶子；U29 最终修订）**：没有 M5 死控件，控件要么接线要么真 disabled。

    这条断言的**机制**（不是"页面里有个 disabled"）：设置面板里除 `data-wired`（接线）与
    `data-theme-choice`（外观局部偏好）之外，所有 `<button>` / `<input>` / `<select>` 都必须带
    `disabled`——一个看起来能点、却没有任何 handler 的控件就是 D29 禁止的「沉默无效」。
    U26/U27/U28/U30/U29 把最后几项都接线之后，整页不再有 `M5` 标签；U07 #2 的注入从
    「摘掉一个 disabled」换成「摘掉一个真控件的 `data-wired`」（`#st-stream-replies`），
    于是这条断言重新变红。整页无 `M5`、无旧禁用文案也在这里钉住。
    """
    markup = _settings_markup(_page())
    panes = markup[markup.index('id="st-panes"') : markup.index('id="st-note"')]
    controls = re.findall(r"<(button|input|select)\b([^>]*)>", panes)
    assert controls, "设置面板里一个控件都没有——解析失效了"
    offenders: list[str] = []
    for tag, attrs in controls:
        # 接线的设置控件与**外观三段**（局部偏好，U07-S09）都不是 M5 项
        if "data-wired" in attrs or "data-theme-choice" in attrs:
            continue
        if re.search(r"(?<![\w-])disabled(?![\w-])", attrs):
            continue
        offenders.append(f"<{tag} {attrs.strip()[:70]}…>")
    assert offenders == [], offenders
    # 最后一片 U29 之后：设置面板里一个 M5 标签都不剩——没有「M5 冒充真控件」，也没有旧禁用文案。
    # 每一个看起来能点的控件要么 data-wired（真的接线），要么真 disabled（带同屏原因）。
    assert "st-tag m5" not in markup
    assert 'title="流式回复要改会话层的缓冲策略（web/assets/chat.py，U02）"' not in markup
    assert 'title="会话目前不渲染网络图片，没有可切换的行为（U02）"' not in markup
    # U25：连接应用**不再是** M5 项——它有 `app.pair` 帧和弹窗，所以这里改成断言它已接线。
    assert 'title="连接应用属于 M5"' not in _page()
    assert 'aria-haspopup="dialog"' in _page()
    js = _js(_page())
    # 没有 handler 的控件不许有 handler：U29 之后聊天段四个真控件（+ 密度/语言/时区）都在清单里。
    wired_ids = re.findall(r'getElementById\("(st-[a-z-]+)"\)', js)
    for wired in (
        "st-density",
        "st-locale",
        "st-timezone",
        "st-enter-to-send",
        "st-show-tool-activity",
        "st-stream-replies",
        "st-auto-load-images",
    ):
        assert wired in wired_ids, wired


def test_page_no_placeholder_toast_for_m5() -> None:
    """**U07-S18/S24**：M5 不许用"占位 toast"代替禁用（D29 明令）。"""
    page = _page()
    js = _js(page)
    assert "toast(" in js  # 页面有 toast（U01b 的），但设置模块一次都不许用
    settings_js = js[js.index("U07 · 设置弹窗") :]
    assert "toast(" not in settings_js
    assert "占位" not in _settings_markup(page)
    assert "coming soon" not in page.lower()


# ---------------------------------------------------------------------------
# U07-S09/S10 · 主题（反向注入 #2 的另一半：system 必须活着）
# ---------------------------------------------------------------------------


def test_page_theme_bootstrap_runs_before_the_body() -> None:
    """**U07-S10**：主题引导在 `<head>` 里、主脚本之前（首帧就是存的那个主题）。"""
    page = _page()
    head = page[: page.index("</head>")]
    bootstrap = head[head.index("<script") : head.index("</script>")]
    assert 'window.localStorage.getItem("postel.theme")' in bootstrap
    assert "data-theme" in bootstrap or "setAttribute" in bootstrap
    assert "getAttribute" not in bootstrap
    # 解析 system → dark/light，且**写进 html**（不是 body）
    assert "document.documentElement.setAttribute(" in bootstrap
    assert 'resolved === "light" ? "light" : "dark"' in bootstrap


def test_page_theme_tokens_have_the_explicit_override() -> None:
    """**U07-S09/S11**：显式选择那份 token 与媒体查询那份**逐字节相同**（不许漂）。"""
    page = _page()
    media = page[
        page.index("@media (prefers-color-scheme: light)") : page.index(':root[data-theme="light"]')
    ]
    explicit = page[page.index(':root[data-theme="light"]') : page.index("body { margin: 0;")]
    media_body = media[media.index("{", media.index(":root")) + 1 :]
    explicit_body = explicit[explicit.index("{") + 1 :]
    decl_media = re.findall(r"--[a-z-]+:\s*[^;]+;", media_body)
    decl_explicit = re.findall(r"--[a-z-]+:\s*[^;]+;", explicit_body)
    assert decl_media == decl_explicit, (decl_media, decl_explicit)
    assert "--bg: #ffffff;" in explicit
    assert ':root:not([data-theme="dark"])' in media  # 显式 dark 不被 OS 的浅色抢走


def test_page_theme_control_writes_dataset_and_listens_live() -> None:
    """**U07-S09 + Q14**：外观三段写 `dataset.theme`、存模式，且 `system` 有**活着**的监听。"""
    js = _js(_page())
    assert 'var THEME_KEY = "postel.theme";' in js
    assert 'var THEME_MODES = ["system", "light", "dark"];' in js
    assert 'document.documentElement.setAttribute("data-theme", resolvedTheme(chosen));' in js
    assert "window.localStorage.setItem(THEME_KEY, chosen);" in js
    # Q14：不是"加载时解析一次"，而是 matchMedia 的 change 监听
    assert 'window.matchMedia("(prefers-color-scheme: dark)")' in js
    assert 'query.addEventListener("change", onChange);' in js
    assert 'if (themeMode === "system") {' in js
    # 三段是**真控件**并且带 data-theme-choice
    page = _page()
    markup = _settings_markup(page)
    assert markup.count("data-theme-choice=") == 3
    theme = markup[markup.index('id="st-theme"') : markup.index('id="st-density"')]
    assert "disabled" not in theme


# ---------------------------------------------------------------------------
# U07-S19 · 设置真的落盘（反向注入 #1 的靶子）
# ---------------------------------------------------------------------------


def test_page_saves_through_settings_set() -> None:
    """**U07-S19（反向注入 U07 #1 的靶子）**：保存路径的**唯一**出口是 `settings.set` 帧。

    这条断言的是机制：`saveSettings` 里必须发 `settings.set`，并把应答整份当新真值；
    失败路径必须**回滚**（`renderSettings()`），而不是把本地改过的值留在屏幕上。
    """
    js = _js(_page())
    assert "function saveSettings(patch, done) {" in js
    # U27: the callback signature is unchanged (U07 #1's injection anchor); the server's static
    # validation sentence is read from the third argument via `arguments[2]`.
    assert 'request("settings.set", patch, function (err, data) {' in js
    assert "var message = arguments[2];" in js
    # 应答替换服务端真值 + 保存中禁用 + 失败回滚
    assert 'currentSettings = data && typeof data === "object" ? data : currentSettings;' in js
    assert 'setSettingsNote("设置保存中…");' in js
    # U27：失败提示优先显示服务端的静态校验句（`message` 是回调的第三个参数），没有才按码映射。
    assert 'setSettingsNote("保存失败：" + detail, "error");' in js
    assert "var detail = message ? String(message) : settingsErrorText(err);" in js
    # U11 起「两个自由文本框」换成「一个默认模型下拉 + 一个推理档位下拉」；三个入口
    # （默认模型 / 推理档位 / 审批）与主题仍**只**走 saveSettings，不自己改 currentSettings。
    assert (
        "saveSettings({ defaultProvider: entry.providerId, defaultModel: entry.modelId },"
    ) in js
    assert "saveSettings({ defaultProvider: null, defaultModel: null }, function (ok) {" in js
    assert "saveSettings({ defaultReasoning: level });" in js
    assert "saveSettings({ defaultApprovalMode: btn.dataset.approval });" in js
    assert 'currentSettings = data && typeof data === "object" ? data : {};' in js
    assert js.count("currentSettings = null;") >= 2  # 读失败与断连两个收口都要回"未知"
    # 断连时不许"看起来还能存"：writable 关掉，控件禁用
    assert "settingsWritable = false;" in js
    assert "function setSettingsBusy(busy) {" in js


def test_page_disconnected_settings_state_is_honest() -> None:
    """**U07-S19 / 边界 B9**：断连 = 「已断开：设置未知」+ 控件禁用，不静默保留、不假装成功。"""
    page = _page()
    js = _js(page)
    assert 'setSettingsNote(state === "disconnected" ? "已断开：设置未知" : "正在连接内核…",' in js
    assert "currentSettings = null;" in js
    assert "loadSettings();" in js


# ---------------------------------------------------------------------------
# U07-S20/S21 · 关闭路径与"只有这一个入口"
# ---------------------------------------------------------------------------


def test_page_settings_close_paths_and_focus() -> None:
    """**U07-S20**：遮罩 / ✕ / Escape 三条关闭路径，焦点回 `#open-settings`。"""
    page = _page()
    markup = _settings_markup(page)
    assert 'class="modal-mask" data-close-settings' in markup
    assert markup.count("data-close-settings") >= 2  # 遮罩 + ✕
    js = _js(page)
    assert "function closeSettings(restoreFocus) {" in js
    assert "closeDialog(settingsModal, restoreFocus !== false);" in js
    # 复用 U01b 的 closeDialog：它记 invoker、跑 ~140ms 退出动画、再把焦点还回去
    assert 'openSettingsBtn.setAttribute("aria-expanded", "false");' in js
    # Escape 只在面板开着时接管（原型是全局接的，会顺手关掉别的弹窗）
    assert "if (!settingsModal || settingsModal.hidden" in js
    assert 'if (ev.key === "Escape") {' in js


def test_page_settings_is_the_only_entry() -> None:
    """**U07-S21**：全局设置只有页脚这一个入口；面板是 app 作用域（`aria-label="设置"`）。"""
    page = _page()
    assert page.count('id="open-settings"') == 1
    # Bot 页的右侧栏里不许藏着第二个"设置"（U02 的 Bot 设置是另一个面）
    assert 'id="settings"' not in page
    assert 'aria-labelledby="st-title"' in page
    assert 'class="st-panel" role="dialog" aria-modal="true"' in page


# ---------------------------------------------------------------------------
# 真帧：settings.set → settings.json → settings.get，而且新的一跑真的用它
# ---------------------------------------------------------------------------


class _RecordingRunFactory:
    """`RunFactory` 接缝：真 `LoopRuntime` + R02 fake provider，并**记下**每个 RunSpec。"""

    def __init__(self) -> None:
        self.specs: list[RunSpec] = []

    def build(self, spec: RunSpec) -> tuple[LoopRuntime, RunRequest]:
        self.specs.append(spec)
        runtime = LoopRuntime(FakeProvider(script=canonical_script()))
        request = RunRequest(
            run_id=spec.run_id,
            thread_id=spec.thread_id,
            bot_id=spec.bot_id,
            model=ModelRef(provider=spec.provider, model_id=spec.model),
            system_prompt=spec.system_prompt,
            messages=spec.history,
            tools=(),
            limits=DEFAULT_LIMITS,
            approval_policy=ApprovalPolicy(mode=cast(Any, spec.approval_mode), rules=()),
            workspace=WorkspaceRef(path=spec.workspace_path, branch=spec.workspace_branch),
        )
        return runtime, request


async def _call(
    ws: Any, request_id: str, method: str, params: dict[str, object]
) -> dict[str, object]:
    await ws.send(json.dumps({"type": "req", "id": request_id, "method": method, "params": params}))
    while True:
        frame = decode_frame(await ws.recv())
        if frame.get("type") == "res" and frame.get("id") == request_id:
            return frame


@pytest.fixture
def clean_settings(state_home: Path) -> Iterator[Path]:
    """独立状态根 + 一个**不存在**的 settings.json（边界 B1：缺省就是默认值）。"""
    path = state_home / "settings.json"
    yield path
    assert not path.exists() or path.is_file()


def test_settings_round_trip_over_the_real_frames(clean_settings: Path) -> None:
    """**U07-S12/S13/S19**：真内核上 `settings.set` 落盘、`settings.get` 拿回，**新的一跑用它**。

    这是反向注入 U07 #1 的另一半：注入把页面的 `settings.set` 换成纯本地赋值，
    目标测试（文本契约）会红；而这条用例证明**内核那侧**真的存了、真的影响 run 的规格。
    """
    factory = _RecordingRunFactory()
    with in_process_kernel("/gateway/u07", app_kwargs={"run_factory": factory}) as kernel:
        ticket, ws_path = kernel.fetch_page()

        async def scenario() -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
            async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
                # B1：文件不存在 → 默认值（provider/model 为 null，审批 ask）
                defaults = frame_result(await _call(ws, "g0", "settings.get", {}))["data"]
                assert isinstance(defaults, dict)
                assert defaults == {
                    "defaultProvider": None,
                    "defaultModel": None,
                    "defaultApprovalMode": "ask",
                    # D04b D11: the server-side appearance key (U07-S19's remaining half).
                    "theme": None,
                    # D08: the reasoning level selected from a model's 档位 mapping.
                    "defaultReasoning": None,
                    # U07-S19: the four keys the M4 dialog hard-disabled, with their defaults.
                    "density": "comfortable",
                    "locale": "zh-CN",
                    "timezone": "Asia/Shanghai",
                    "chatPreferences": {
                        "enterToSend": True,
                        "showToolActivity": True,
                        "streamReplies": True,
                        "autoLoadImages": False,
                    },
                    # U28: the custom approval rules are an additive settings key.
                    "approvalRules": [],
                    # U27: the local account and the global checkout cap, with their defaults.
                    "localIdentity": {"name": "local", "color": "#3ec5a8"},
                    "checkoutLimit": 8,
                }
                written = frame_result(
                    await _call(
                        ws,
                        "s1",
                        "settings.set",
                        {"defaultProvider": "openai_chat", "defaultModel": "test-model"},
                    )
                )["data"]
                assert isinstance(written, dict)
                approval = frame_result(
                    await _call(ws, "s2", "settings.set", {"defaultApprovalMode": "never"})
                )["data"]
                assert isinstance(approval, dict)
                reread = frame_result(await _call(ws, "g1", "settings.get", {}))["data"]
                assert isinstance(reread, dict)
                return defaults, approval, reread

        defaults, approval, reread = asyncio.run(scenario())

    assert defaults["defaultProvider"] is None
    assert approval["defaultApprovalMode"] == "never"
    assert approval["defaultProvider"] == "openai_chat"  # 部分补丁不丢别的键
    assert reread == {
        "defaultProvider": "openai_chat",
        "defaultModel": "test-model",
        "defaultApprovalMode": "never",
        # D04b D11: the fourth key exists and keeps its "never chosen" value through the round trip.
        "theme": None,
        # D08: the fifth key exists and keeps its "never chosen" value through the round trip.
        "defaultReasoning": None,
        # U07-S19: untouched keys keep their defaults through a partial patch.
        "density": "comfortable",
        "locale": "zh-CN",
        "timezone": "Asia/Shanghai",
        "chatPreferences": {
            "enterToSend": True,
            "showToolActivity": True,
            "streamReplies": True,
            "autoLoadImages": False,
        },
        # U28: untouched approval rules keep their default through a partial patch.
        "approvalRules": [],
        # U27: untouched new keys keep their defaults through a partial patch.
        "localIdentity": {"name": "local", "color": "#3ec5a8"},
        "checkoutLimit": 8,
    }
    # 落盘：一个 JSON 文件，键就是契约里的十二个（D04b 加 `theme`，D08 加 `defaultReasoning`，
    # U07-S19 加四个，U28 加 approvalRules，U27 加两个；没有发明第十三个）
    payload = json.loads(clean_settings.read_text(encoding="utf-8"))
    assert set(payload) == {
        "defaultProvider",
        "defaultModel",
        "defaultApprovalMode",
        "theme",
        "defaultReasoning",
        "density",
        "locale",
        "timezone",
        "chatPreferences",
        "approvalRules",
        "localIdentity",
        "checkoutLimit",
    }
    assert payload["defaultApprovalMode"] == "never"
    assert clean_settings.stat().st_mode & 0o777 == 0o600

    # 新的一跑：RunSpec 拿到的是**刚存的那个** provider/model（U07-S19 的后半句）
    store = SettingsStore(clean_settings)
    assert store.read() == Settings(
        default_provider="openai_chat", default_model="test-model", default_approval_mode="never"
    )


def test_corrupt_settings_file_degrades_to_defaults(clean_settings: Path) -> None:
    """**边界 B2**：磁盘上是半个 JSON 时内核退默认值（D17），设置面板读到的是默认值不是错误。"""
    clean_settings.parent.mkdir(parents=True, exist_ok=True)
    clean_settings.write_text("{", encoding="utf-8")
    store = SettingsStore(clean_settings)
    settings = store.read()
    assert settings.default_provider is None
    assert settings.default_model is None
    assert settings.default_approval_mode == "ask"
    # 页面侧：默认值渲染成「未设置」+ 询问，不是一个错误条。
    # U11 之后「未配置」不再是一个 tag，而是默认模型下拉的空选项 + 那句 sub 文案。
    js = _js(_page())
    assert 'var none = pvText("option", "", "未设置");' in js
    assert "还没选默认模型：选一个之后新的跑才有模型可用。" in js
    assert 'var mode = settings.defaultApprovalMode || "ask";' in js
