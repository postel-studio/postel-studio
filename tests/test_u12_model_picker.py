"""U12 · 模型选择（Bot 右侧详情面板）：页面文本契约。

这一层只证明**意图在页面上**（id / 类名 / 文案 / 写哪把键），不证明点击与键盘——那些由
`tools/acceptance/u12_model_picker.mjs` 在真 Chrome + 真内核里证明（06-pitfalls T9）。
每一条 `test_` 都对应规格 [`U12-model-picker.md`](../../docs/design/issues/U12-model-picker.md)
的一节，清单行见 [22 §21](../../docs/design/22-ui-parity-checklist.md)。

**这一刀的口径变过一次**（规格 §0.1）：模型选择**只在 Bot 的右侧详情面板**里，输入条旁边
一个模型控件都没有。`test_page_composer_has_no_model_control` 是这次改口径的机械守卫——它专门
断言"没有"，所以下一个人把选择器加回输入条时会先红。

**为什么这里没有"再测一遍 settings.set"**：D08 已经用真帧证明了 `settings.set` 的合并语义与
`defaultReasoning → reasoning_effort` 的落地；U12 这层要证明的是「页面确实调用了它、而且只用它」
——即 Q13 的「开关必须有消费者」与 D1 的「不另开一份存储」。
"""

from __future__ import annotations

from postel_studio.api import errors
from postel_studio.domain.protocol import SETTINGS_KEYS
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


def _js(page: str) -> str:
    """页面里那段内联主脚本（`var x = …` 这类语句不在 HTML 里，只能在 JS 里断言）。"""
    start = page.index("<script>") + len("<script>")
    end = page.index("</script>", start)
    return page[start:end]


def _u12_js(page: str) -> str:
    """U12 模块那一段（从模块标题到 `wireModelPicker` 的接线结束）。"""
    js = _js(page)
    start = js.index("U12 · 模型选择")
    end = js.index("connect(metaTicket", start)
    return js[start:end]


def _bot_composer_html(page: str) -> str:
    """Bot 输入条那一段 HTML（从 `.rkb-composer` 到 `</div>` 之前的右栏）。"""
    start = page.index('<div class="rkb-composer">')
    end = page.index('<aside class="rkb-panel" id="bot-panel"', start)
    return page[start:end]


def test_page_composer_has_no_model_control() -> None:
    """§0.1：模型选择不在输入条旁边——**一个控件都没有**，不是"藏起来"。"""
    page = _page()
    composer = _bot_composer_html(page)
    assert "model-picker" not in composer
    assert "rkb-model" not in composer
    assert "mp-" not in composer
    assert "模型" not in composer
    # 整页也没有那个触发器/标签的 id（删干净了，不是停了样式）
    assert "bot-model-trigger" not in page
    assert "bot-model-name" not in page
    assert "rkb-modelbar" not in page
    # 输入条仍然只有三件东西：+ / 输入框 / 发送
    assert 'id="bot-plus"' in composer
    assert 'id="rkc-input"' in composer
    assert 'id="rkc-send"' in composer


def test_page_panel_rows_open_one_shared_popover() -> None:
    """D2：右栏设置页的两行；popover 只有一个，且由它们打开。"""
    page = _page()
    js = _js(page)
    # 骨架在 HTML 里各一次
    assert page.count('id="model-picker"') == 1
    assert page.count('id="model-picker-search"') == 1
    assert page.count('id="model-picker-list"') == 1
    assert 'placeholder="搜索模型…"' in page
    assert 'role="combobox"' in page
    assert 'role="listbox"' in page
    # 两行由统一工厂建（模型 / 推理等级），点击走同一个 mpOpen
    assert 'mpPanelRow(models, MP_UI.model, "model");' in js
    assert 'mpPanelRow(models, MP_UI.reasoning, "reasoning");' in js
    assert 'mpOpen(kind === "reasoning" ? "reasoning" : "model", btn);' in js
    # 页面里**没有**第二个入口：旧的输入条触发器连字符串都不在
    assert 'mpOpen("model", trigger)' not in js


def test_selecting_a_model_writes_the_two_settings_keys_and_never_a_third_store() -> None:
    """D1：选择只写 `settings.set {defaultProvider, defaultModel}` —— 没有第三份存储。"""
    js = _u12_js(_page())
    assert "mpWrite({ defaultProvider: String(providerId), defaultModel: String(modelId) });" in js
    assert 'request("settings.set", patch' in js
    # 不写 localStorage / sessionStorage，也不发明新的帧方法
    assert "localStorage" not in js and "sessionStorage" not in js
    assert 'request("settings.get"' in js
    assert 'request("provider.list"' in js
    for key in ("defaultProvider", "defaultModel", "defaultReasoning"):
        assert f"{key}:" in js
    assert "defaultTheme" not in js and "defaultApproval" not in js
    # 两把键真的是内核认识的设置键（D08 D12）
    assert {"defaultProvider", "defaultModel", "defaultReasoning"} <= set(SETTINGS_KEYS)


def test_the_picker_never_invents_a_model_id_the_provider_does_not_have() -> None:
    """D3：行只来自 `providers[].models`；没有 id 的模型被跳过，不补一个占位 id。"""
    js = _u12_js(_page())
    assert "var models = Array.isArray(provider.models) ? provider.models : [];" in js
    assert "group.appendChild(mpModelOption(provider, matches[n]));" in js
    # 「没有 id 就跳过」是这条契约的守卫：删掉它，页面就会摆出一行不存在于清单里的模型。
    assert 'var id = String(model.modelId || "");' in js
    assert "if (!id) { continue; }" in js
    assert 'modelId || "default"' not in js
    # 过滤只按显示名与 id（大小写不敏感）
    assert "name.toLowerCase().indexOf(query) < 0" in js
    assert "id.toLowerCase().indexOf(query) < 0" in js


def test_reasoning_levels_come_from_the_model_mapping_and_default_clears() -> None:
    """D5：档位来自模型行 `reasoning` 映射；没有映射就不摆档位；默认写 null。"""
    js = _u12_js(_page())
    assert "var mapping = model && Array.isArray(model.reasoning) ? model.reasoning : [];" in js
    assert "mpWrite({ defaultReasoning: level === null ? null : String(level) });" in js
    assert 'reasoningReset: "默认（不选）"' in js
    assert 'reasoningNoMapping: "这个模型没有登记推理档位"' in js
    assert (
        "if (!levels.length) { mpList.appendChild(mpGroupNote(MP_UI.reasoningNoMapping)); }" in js
    )


def test_degraded_rows_are_visible_disabled_and_explain_why() -> None:
    """D3：`keyState != ok` 的模型照列，但不可选、写明原因；两种状态文案不同。"""
    js = _u12_js(_page())
    assert (
        'var keyOk = String(provider.keyState || "") === "ok" && provider.configured !== false;'
        in js
    )
    assert 'opt.setAttribute("aria-disabled", "true");' in js
    assert 'keyMissing: "密钥缺失"' in js
    assert 'keyUnreadable: "密钥不可读"' in js
    assert 'rowMissing: "密钥缺失 · 不能运行"' in js
    assert 'rowUnreadable: "密钥不可读 · 重新填一次"' in js
    assert 'mpNote = { tone: "error", text: MP_UI.keyFix };' in js
    assert 'emptyProvider: "这个提供商还没有模型"' in js
    # `provider.list` 读失败说**注册表语境**的原因，不复用跑那条路的 ADAPTER_UNAVAILABLE 文案
    assert 'ADAPTER_UNAVAILABLE: "内核读不到模型提供商注册表"' in js


def test_no_providers_state_points_at_settings_model_pane() -> None:
    """D3：没有提供商 = 面板那一行说实话 + 一条进 设置 → 模型 的路。"""
    page = _page()
    js = _u12_js(page)
    whole = _js(page)
    assert 'noProvidersTitle: "还没有模型提供商"' in js
    assert 'noProvidersShort: "还没有模型提供商"' in js
    assert 'noProvidersBody: "先去设置里添加一个模型提供商。"' in js
    assert 'openSettings: "打开 设置 → 模型"' in js
    assert 'panelAdd: "打开 设置 → 模型"' in js
    # 面板卡片里真的挂了这个入口，且只在没有可运行提供商时显示（卡片在 renderSettingsPane 里）
    assert 'addProvider.className = "mp-link mp-panel-add";' in whole
    assert "add.hidden = !blocked;" in js
    assert 'showSettingsPane("model")' in js
    assert "openSettings()" in js
    # 写失败/断连不装成功（Q13）
    assert 'saveFailed: "保存失败："' in js
    assert 'notWritable: "内核未连接，设置不可写"' in js
    assert whole.count("mp-panel-add") >= 2


def test_picker_keyboard_and_aria_contract() -> None:
    """D4：combobox + listbox + aria-activedescendant；↑/↓/Enter/Esc；焦点回那一行。"""
    js = _u12_js(_page())
    assert 'focused.setAttribute("aria-activedescendant", entry.el.id);' in js
    for key in ('"ArrowDown"', '"ArrowUp"', '"Home"', '"End"', '"Enter"', '"Escape"'):
        assert key in js
    # 关掉之后焦点回**打开它的那一行**（不是输入条——那里已经没有触发器）
    assert "if (restoreFocus) { mpAnchor.focus(); }" in js
    assert "mpOpenMode = mode;\n    mpAnchor = anchor || null;" in js
    # 搜索框自动获得焦点
    assert 'var focusTarget = mode === "model" ? mpSearch : mpList;' in js
    assert "if (focusTarget) { focusTarget.focus(); }" in js


def test_no_team_collaboration_affordance_ships() -> None:
    """用户明确说不要「启动智能体团队协作」：整页一个该词都不许有。"""
    page = _page()
    for word in ("团队协作", "智能体团队", "团队成员", "启动团队"):
        assert word not in page
    js = _js(page)
    # 工厂定义 1 次 + 右栏两行各 1 次 = 3；没有第三行可摆
    assert js.count("mpPanelRow(") == 3
