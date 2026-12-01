"""U11 · 模型面板：文本契约（issue #124 part 2/2）。

这里的断言分两类，**不要混为一谈**（06-pitfalls T9）：

1. **文本契约**：页面脚本里必须有的那句机制——协议选项只从帧来、密钥只写出站、探测三种
   结果分开渲染、空数字发 `null`。它证明"意图存在"，不能证明"行为正确"；
   `tests/test_reverse_checks.py` 的 U11 两条注入打的就是这一类断言，所以每条被瞄上的
   断言都**断言那个具体机制**（哪一行、什么分支），不是"页面里有个字符串"。
2. **真行为**：浏览器里那一层（列表渲染、弹窗交互、真探测、刷新后仍在、Escape/Tab）
   只由 `tools/acceptance/u11_model_panel.mjs` 证明（真 Chrome + 真内核）。这里不假装覆盖。

规格：[`docs/design/issues/U11-model-panel.md`](../../docs/design/issues/U11-model-panel.md)；
清单：[`docs/design/22-ui-parity-checklist.md`](../../docs/design/22-ui-parity-checklist.md) §12b。
参考图：`docs/design/prototype/dsh-model-reference/`（四张 DSH 模型页截图）。
"""

from __future__ import annotations

import re

import postel_studio
from postel_studio.api import errors
from postel_studio.web import assets


def _page() -> str:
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
    start = page.index("<script>") + len("<script>")
    end = page.index("</script>", start)
    return page[start:end]


def _between(text: str, start_marker: str, end_marker: str) -> str:
    start = text.index(start_marker)
    return text[start : text.index(end_marker, start)]


# ---------------------------------------------------------------------------
# D2 · 协议下拉的唯一来源
# ---------------------------------------------------------------------------


def test_protocol_options_come_only_from_the_frame() -> None:
    """**U11-S06**：`<option>` 只能由 `provider.list.protocols` 建出来。

    页面里**没有**第二份协议清单可以漂移：`protocols` 从帧读，标签表只负责显示名。
    这条也盯住"只有一个协议时仍渲染 select 但真 disabled"——把选项写死成一项会立刻变红，
    因为它拿不到帧里的值。
    """
    js = _js(_page())
    # 帧是唯一来源
    assert (
        "providerProtocols = data && Array.isArray(data.protocols) ? data.protocols.slice() : [];"
    ) in js
    # 选项是遍历那个数组建出来的，不是字面量列表
    assert "for (var i = 0; i < providerProtocols.length; i++) {" in js
    assert 'var opt = pvText("option", "", PROTOCOL_LABEL[id] || id);' in js
    # 只有一项 → 仍渲染 select，但 disabled（未来第二项不用改页面）
    assert "pvProtocol.disabled = providerProtocols.length === 1;" in js
    # 标签表只是标签：`openai_chat` 之外的值原样显示
    assert 'var PROTOCOL_LABEL = { openai_chat: "OpenAI Chat Completions" };' in js


def test_protocols_empty_is_an_error_not_a_default() -> None:
    """**U11-S06 / 边界 #3**：`protocols` 为空 → 一行错误 + 提交禁用，**不兜默认值**。

    在页面里补一个 `openai_chat` 当缺省是最容易写下的谎：内核会说 NOT_SUPPORTED，
    而用户已经在表单里填完了一整套东西。
    """
    js = _js(_page())
    empty = _between(
        js, "if (!providerProtocols.length) {", "if (pvSave) { pvSave.disabled = false; }"
    )
    assert "pvProtocol.appendChild(none);" in empty
    assert "（内核没有报告任何可用协议）" in empty
    assert "if (pvSave) { pvSave.disabled = true; }" in empty
    # 校验也要拦住（用户可能改了别的字段再点保存）
    validate = _between(js, "function pvValidate() {", "function pvPayloadModels() {")
    assert "内核没有报告任何可用协议，不能创建提供商。" in validate
    # 兜底值不存在：「没有协议时假装有 openai_chat」这句代码不该存在
    assert 'providerProtocols = ["openai_chat"]' not in js


# ---------------------------------------------------------------------------
# D3 · 密钥只写出站（反向注入 #1 的靶子）
# ---------------------------------------------------------------------------


def test_page_never_reads_api_key_out_of_a_frame() -> None:
    """**U11-S07**：密钥只出现在**出站参数**里，页面从不把帧里的值读到 DOM。

    D08 的读帧根本不返回密钥（`configured` + `keyState` 是全部），所以"读回来"这类代码
    不可能正确；这条锁就是不让它被写下去。三个可机械检查的形状：

    1. 页面里没有 `.apiKey` 这种**属性读取**（唯一合法的写法是出站 params 的键）。
    2. 密钥输入框只被赋 `""`：编辑时恒空、关窗时清空。
    3. 没有 `api_key` / `apiKeyRef` 之类的旁路（vault ref 名也不该到页面上）。
    """
    js = _js(_page())
    assert ".apiKey" not in js, "页面里出现了从帧/对象读取 apiKey 的属性访问"
    assert "api_key" not in js, "页面里出现了 snake_case 的密钥字段"
    assert "apiKeyRef" not in js
    # 赋值只允许是空串（编辑恒空 / 关窗清空）
    assignments = re.findall(r"pvKey\.value\s*=\s*([^;]+);", js)
    assert assignments, "找不到 pvKey.value 的赋值（这条断言的前提没了）"
    for value in assignments:
        assert value.strip() == '""', f"pvKey.value 被赋了非空值：{value!r}"
    # 出站只有一个入口，且它明确只加一个键
    assert 'out["apiKey"] = key;' in js
    # 编辑时的可见证据：留空表示不修改
    assert "留空表示不修改" in js


def test_blank_key_is_not_sent_on_update() -> None:
    """**U11-S07 / 边界 #4**：空密钥 = **不发这个键**（不是发一个空串）。

    发空串会被 D08 当成"要清空"，等于用户只是没改密钥却把密钥删了。
    """
    js = _js(_page())
    save = _between(js, "function pvSaveClick() {", "function refreshProviders() {")
    assert "if (key) { payload = pvWithKey(payload, key); }" in save
    assert "clearApiKey" not in js  # 页面不提供"清空密钥"动作（那是另一个决定，不在本切片）


# ---------------------------------------------------------------------------
# S10 / S11 · 探测的三种结果（反向注入 #2 的靶子）
# ---------------------------------------------------------------------------


def test_probe_failure_never_renders_the_success_list() -> None:
    """**U11-S11**：失败走 `pvProbeFail`，且文案里带内核的错误码。

    这条是反向注入 #2 的靶子：把失败分支改成 `pvProbeSuccess([])` 必须当场变红。
    """
    js = _js(_page())
    # 回调把 ok / err 分成两条**不同**的路
    assert "if (err) { pvProbeFail(err, target || baseUrl); return; }" in js
    assert "pvProbeSuccess(data);" in js
    # 失败路径不许渲染成功列表
    assert "pvProbeSuccess({ models: [], count: 0 })" not in js
    assert "pvProbeSuccess([])" not in js
    # 失败文案：内核的错误码 + 映射原因（07 §1.3：不贴服务端 message）
    fail = _between(js, "function pvProbeFail(code, baseUrl) {", "function pvProbeSuccess(data) {")
    assert '"获取可用模型失败：" + String(code)' in fail
    assert "pvProbeReason(code)" in fail
    assert '"/models"' in fail
    # 探测语境有自己的一张原因表：总表里 ADAPTER_UNAVAILABLE 说的是"内核找不到 Git 或 Agent
    # 命令"，那是跑的路径上的意思，套到探测上就是一句假话。
    reasons = _between(js, "var PROBE_ERROR_TEXT = {", "};")
    assert "ADAPTER_UNAVAILABLE:" in reasons and "PROVIDER_AUTH:" in reasons
    assert "连不上这个端点" in reasons


def test_zero_models_is_a_success_not_a_failure() -> None:
    """**U11-S10 / 边界 #7**：端点正常但 0 个模型 = 成功的一种，和失败**可区分**。

    D08 把"零模型"定义成 `ok` 帧（`count: 0`）。把它渲染成空列表或错误，都是在替端点
    编造一个事实。
    """
    js = _js(_page())
    success = _between(js, "function pvProbeSuccess(data) {", "function pvProbeClick() {")
    assert "if (!count) {" in success
    assert "端点正常，但没有返回任何模型（0 个）。" in success
    # 成功之后仍然可以手工添加
    assert "仍可以用「＋ 添加模型」手工登记。" in success
    # 成功列表里每一项都能加入表单
    assert 'pvButton("st-linkbtn", "＋ 添加", "probeadd", modelId)' in success


# ---------------------------------------------------------------------------
# S12 / S13 · 模型能力行
# ---------------------------------------------------------------------------


def test_model_row_carries_every_capability_field() -> None:
    """**U11-S12**：模型行有参考图 03 的六个字段，名字对得上 D08 的载荷。

    `contextWindow` / `maxOutputTokens` / `inputTypes`(text,image) / `reasoning` 只要漏一个，
    保存链路就会把一个能力静默丢掉——所以这里逐个点名。
    """
    js = _js(_page())
    row = _between(js, "function pvModelNode(m, i) {", "function pvLevelRow(i, r, row) {")
    assert '"模型 ID"' in row and '"显示名称"' in row
    assert '"上下文窗口"' in row and '"最大输出 token 数"' in row
    assert '"输入类型"' in row and '"文本"' in row and '"图片"' in row
    assert '"推理等级"' in row
    payload = _between(js, "function pvPayloadModels() {", "function pvApplyModels(")
    for key in (
        "modelId",
        "displayName",
        "contextWindow",
        "maxOutputTokens",
        "inputTypes",
        "reasoning",
    ):
        assert f"{key}:" in payload, key


def test_blank_numbers_are_null_not_zero() -> None:
    """**U11-S09 / 边界 #9**：留空的上下文窗口发 `null`（未知），**不是** 0。

    0 是一个断言（"这个模型没有上下文"），null 才是"不知道"。写 0 会让一次真实的跑
    在 0 token 预算上失败。
    """
    js = _js(_page())
    number = _between(js, "function pvNumber(raw) {", "function pvValidate() {")
    assert "if (!text) { return null; }" in number
    assert "return Number(text);" in number


def test_empty_reasoning_is_blocked_client_side() -> None:
    """**U11-S13 / 边界 #11**：开关打开但一档都没有 → 客户端先拦，不发空数组。"""
    js = _js(_page())
    validate = _between(js, "function pvValidate() {", "function pvPayloadModels() {")
    assert "打开了推理等级，但一档都没有" in validate
    assert "档位「" in validate  # 重复档位也拦（D08 要求 unique）
    # 打开开关时给的是参考图 04 的四个缺省档位
    levels = _between(js, "var REASONING_LEVELS = [", "];")
    for level in ('"off"', '"low"', '"medium"', '"high"'):
        assert level in levels, level
    assert "关闭思考" in levels  # off 的 API 参数值就是这句


def test_custom_reasoning_levels_survive_an_edit() -> None:
    """**U11-S13**：已登记的自定义档位在编辑时原样保留，不被下拉框改成 `off`。

    下拉只有四个缺省档位；一个 `minimal` 档位若不在选项里，浏览器会把 select 的值落到第一项，
    用户只是打开又保存一次就把自己的数据改掉了。
    """
    js = _js(_page())
    levels = _between(js, "function pvLevelRow(i, r, row) {", "function pvResetDialog() {")
    assert "if (opts.indexOf(row.level) < 0) { opts.push(row.level); }" in levels


# ---------------------------------------------------------------------------
# S15 / S16 · 删除与默认回退
# ---------------------------------------------------------------------------


def test_delete_confirmation_names_provider_and_model_count() -> None:
    """**U11-S15**：确认条写明名字、模型个数、保险库里的密钥会一起删。"""
    js = _js(_page())
    confirm = _between(
        js, "function providerConfirmRow(p) {", "function renderDefaultModelSelect() {"
    )
    assert '"删除「" + String(p.displayName || p.providerId || "") + "」？它的 "' in confirm
    assert '" 个模型和保险库里的密钥会一起删除。"' in confirm
    assert '"确认删除"' in confirm and '"取消"' in confirm


def test_default_fallback_is_reported_from_the_frame() -> None:
    """**U11-S16**：删掉默认提供商 → 用应答里的 `defaultCleared` 说话，不是猜。"""
    js = _js(_page())
    delete = _between(js, "function pvDeleteConfirmed(providerId) {", "function pvRerenderList() {")
    assert "if (data && data.defaultCleared) {" in delete
    assert "它原来是默认提供商，默认模型已回退到未设置。" in delete
    # 删完要重读 settings（默认值可能变了）—— settings.get 是唯一真值。
    # keepNote 是 U11 补的：重读会把刚写下的「已删除…」擦掉，删完用户就什么也看不到了。
    assert "loadSettings({ keepNote: true });" in delete


# ---------------------------------------------------------------------------
# S17 · 键盘：DIALOG_IDS / Escape / Tab
# ---------------------------------------------------------------------------


def test_dialog_is_registered_in_the_shared_dialog_mechanism() -> None:
    """**U11-S17**：弹窗走 U07/U01b 那一套（`DIALOG_IDS` + `openDialogElement` + 焦点陷阱）。

    自己写一套 Escape 处理会与设置面板抢键（两者都挂在 document 上）。
    """
    js = _js(_page())
    assert '"data-close-provider": "provider-modal"' in js
    assert 'var ids = ["provider-modal", "newbot-modal"' in js
    # 设置面板不许抢走上面那层的 Escape / Tab
    assert 'var above = document.getElementById("provider-modal");' in js
    assert "if (above && !above.hidden) { return; }" in js
    # Tab 陷阱只算看得见的节点（收起的模型行 / 非活动页签不是 Tab 序的一部分）
    trap = _between(js, 'if (ev.key !== "Tab") { return; }', "function dialogError(")
    assert "if (all[k].getClientRects().length > 0) { nodes.push(all[k]); }" in trap


# ---------------------------------------------------------------------------
# D6 · 内核还没有 provider.* 时的诚实降级
# ---------------------------------------------------------------------------


def test_unknown_method_degrades_honestly_without_m5() -> None:
    """**U11-S19 / 边界 #14**：`provider.list` 报错 → 说清楚，不挂 M5、不渲染成空列表。

    D08 与本切片并行。内核没有这张表时，面板必须能自解释；`M5` 是"这个阶段不做"，
    与"这个内核没有"是两句不同的话，混用就是撒谎。
    """
    js = _js(_page())
    assert 'box.dataset.state = "unavailable";' in js
    assert "这个内核还没有 provider 表（D08）：provider.list 报 UNKNOWN_METHOD。" in js
    block = _between(js, "function renderProviders(err, data) {", "providerFramesUsable = true;")
    # 降级分支不造任何徽章（既不是 M5 也不是"已配置"）：它只说一句真话。
    assert "st-tag" not in block
    # 添加按钮在帧不可用时是 disabled（不是"点了没反应"）
    assert "stProviderAdd.disabled = !(ok && providerFramesUsable);" in js


def test_pane_has_no_m5_tags_left() -> None:
    """**U11-S19**：这块面板里一个 `M5` 都不该剩——现在是真列表 + 真弹窗。"""
    page = _page()
    model = _between(page, 'data-stpane="model"', 'data-stpane="approval"')
    assert "M5" not in model
    # 两个「添加」（模型提供商 / 备用模型）的占位按钮都不在了
    assert "添加模型提供商属于 M5" not in model
    assert "备用模型属于 M5" not in model


def test_key_state_copy_names_three_different_actions() -> None:
    """**U11-S08**：`ok` / `missing` / `unreadable` 是**三件不同的事**，对应三个不同的动作。

    D08 把"能用 / 没填 / 填了但解不开"分开报，页面把它们并成一个灰点就等于把三种处置
    方式合并成"模型坏了"。这条锁三句文案与三条颜色规则。

    （三态的点色由 `u11_model_panel.mjs#S08b` 在**契约桩**那一跑里实测；D08 合入后内核
    那一跑造不出 `unreadable`，所以这里锁文案，浏览器锁 `ok` 的实测色。）
    """
    js = _js(_page())
    states = _between(js, "var KEY_STATE_TEXT = {", "};")
    assert 'ok: "已配置"' in states
    assert 'missing: "未填密钥"' in states
    assert 'unreadable: "密钥读不出来（重新填一次）"' in states
    # 点的颜色只由 data-key 决定，三态各有 token
    assert '.st-dot[data-key="ok"] { background: var(--ok); }' in _page()
    assert '.st-dot[data-key="missing"] { background: var(--warn); }' in _page()
    assert '.st-dot[data-key="unreadable"] { background: var(--danger); }' in _page()
    # 状态点永远来自帧里的 keyState/configured，不从"有没有字符串"推
    assert "function keyStateOf(p) {" in js
    assert 'return p && p.configured === true ? "ok" : "missing";' in js
