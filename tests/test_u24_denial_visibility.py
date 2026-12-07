"""U24 · 三个 dogfooding 缺陷的回归（issue #145）。

三条缺陷都不是"原型画错了"，而是"用户真的用下去才撞到"的那一类：

1. **被策略拒绝的调用长得像失败**（或者干脆没有行）——用户于是不再信任工具；
2. **结算过的审批卡还是一整张卡**——墓碑占着活卡的位置；
3. **环境变量里的凭据在设置页是隐形的**——一跑能跑，面板却说「还没有模型提供商」。

这里的断言分两层，**不要混**（06-pitfalls T9）：

* **文本契约 + 纯函数求值**：三种行形态的分类/配色/原因句由 node 真求值（`toolRowKind` /
  `toolRowClass` / `toolDenialNote` / `approvalWhenText` 都是纯函数）；"被拒绝的调用也有行"、
  "结算就收成一行、活的卡不收"这类**机制**用源码形状钉住。
* **真行为**（真 Chrome + 真内核）只在 `tools/acceptance/u02_chat.mjs`（`U24-S01…S03`）与
  `tools/acceptance/u11_model_panel.mjs`（`U24-S04/S05`）里证明——pytest 里没有浏览器。

`provider.list.environment` 这一半不需要浏览器：它是内核的投影，直接在真 store/vault 上断言
（包括"帧里没有任何密钥材料"）。

规格：[`docs/design/issues/U24-denial-visibility.md`](../../docs/design/issues/U24-denial-visibility.md)。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from postel_studio.domain.protocol import Settings
from postel_studio.provider_service import (
    ProviderService,
    environment_host,
    environment_payload,
)
from postel_studio.runner import ENV_KEY_NAMES, ProviderConfig
from postel_studio.security.vault import Vault
from postel_studio.storage.db import ProviderStore
from postel_studio.storage.paths import VAULT_DIR
from postel_studio.web import assets
from postel_studio.web.assets import chat, settings

SECRET = "sk-u24-do-not-leak-0123456789abcdef"


# ---------------------------------------------------------------------------
# 页面函数求值（与 tests/test_u05s20_approval_link.py 同一个 node 手法）
# ---------------------------------------------------------------------------


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node 不在 PATH 上；纯函数求值需要 node≥18")
    return node


def _function_body(source: str, name: str) -> str:
    match = re.search(rf"\n  function {re.escape(name)}\([^)]*\) \{{.*?\n  \}}\n", source, re.S)
    assert match is not None, f"页面里找不到函数 {name}"
    return match.group(0)


def _table(source: str, name: str) -> str:
    match = re.search(rf"\n  var {re.escape(name)} = \{{.*?\n  \}};\n", source, re.S)
    assert match is not None, f"页面里找不到表 {name}"
    return match.group(0)


def _js_run(body: str, tail: str) -> Any:
    result = subprocess.run(
        [_node(), "-e", body + "\n" + tail],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _tool_row_harness() -> str:
    return "\n".join(
        [
            _table(chat.SCRIPT, "TOOL_STATE_TEXT"),
            _function_body(chat.SCRIPT, "toolRowKind"),
            _function_body(chat.SCRIPT, "toolRowClass"),
            _function_body(chat.SCRIPT, "toolDenialNote"),
            # `approvalWhenText` 的 24h 之外那条分支用 `dayLabel`（页面的日期格式）；这里给一个
            # 桩，测的是"什么时候该用日期"，不是那个函数本身。
            'function dayLabel(seconds) { return "DAY" + String(seconds); }',
            _function_body(chat.SCRIPT, "approvalWhenText"),
        ]
    )


def _between(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at : text.index(end, at)]


# ---------------------------------------------------------------------------
# 1 · 三种工具行：拒绝 ≠ 失败 ≠ 取消
# ---------------------------------------------------------------------------


def test_the_three_tool_outcomes_are_three_kinds() -> None:
    """**U24-S01 / §2 D1**：三种终止形态得到三个不同的 kind、三句不同的话、三种颜色。"""
    rows = _js_run(
        _tool_row_harness(),
        "const states = ['ok','error','denied','cancelled','running','interrupted'];"
        "console.log(JSON.stringify(states.map((s) => ({s: s, kind: toolRowKind(s),"
        "  text: TOOL_STATE_TEXT[toolRowKind(s)], cls: toolRowClass(toolRowKind(s))}))));",
    )
    by_state = {row["s"]: row for row in rows}
    # 拒绝与失败**必须**分开：这是缺陷 1 的全部意义。
    assert by_state["denied"]["kind"] == "denied"
    assert by_state["error"]["kind"] == "error"
    assert by_state["cancelled"]["kind"] == "cancelled"
    assert (
        len({by_state["denied"]["text"], by_state["error"]["text"], by_state["cancelled"]["text"]})
        == 3
    )
    assert by_state["denied"]["text"] == "审批策略拒绝"
    assert by_state["error"]["text"] == "失败"
    assert by_state["cancelled"]["text"] == "已取消"
    # 颜色/类名也必须是三套：拒绝走琥珀（deny），不走红（err）。
    assert by_state["denied"]["cls"] == "res deny"
    assert by_state["error"]["cls"] == "res err"
    assert by_state["cancelled"]["cls"] == "res mut"
    assert by_state["running"]["cls"] == "res run"
    assert by_state["ok"]["cls"] == "res"


def test_the_denial_row_names_the_mode_and_a_hint() -> None:
    """**U24-S02 / §2 D2**：拒绝行点名是哪个审批模式拒的，并给一句下一步。

    帧里没有模式，所以模式来自 Bot 那一行；查不到模式时**不许**冒充「询问」。
    """
    notes = _js_run(
        _tool_row_harness(),
        "const modes = ['never','auto','ask',''];"
        "console.log(JSON.stringify(modes.map((m) => toolDenialNote(m))));",
    )
    never, auto, ask, unknown = notes
    assert "从不询问" in never and "询问" in never
    assert "自动" in auto and "安全底线" in auto
    assert "询问" in ask and "没有人批准" in ask
    # 未知 ≠ ask：兜底句不提任何模式的名字，只说什么发生了、去哪看。
    assert "询问" not in unknown and "自动" not in unknown and "从不询问" not in unknown
    assert "设置 → 审批" in unknown
    # 三句互不相同（不许一句话糊过去）。
    assert len({never, auto, ask}) == 3


def test_a_denied_call_draws_its_own_row() -> None:
    """**U24-S01 / §2 D1**：拒绝的调用**没有** `tool.started`，行必须在 `done` 时补出来。

    缺陷的机制就在这一行上：以前 `done` 分支先查 `surface.entries["tool:" + callId]`，查不到就
    直接 return——而政策拒绝**永远**查不到（R05 D7：它从来没开始过），于是页面什么都不画。
    """
    on_tool = _function_body(chat.SCRIPT, "onToolEvent")
    done_branch = _between(on_tool, 'if (topic === "agent.tool.done"', "scrollToBottomIfPinned")
    # `done` 分支自己把行建出来（同一个 `toolRowFor`，started 也用它）。
    assert "var r = toolRowFor(surface, data);" in done_branch
    assert "if (!r) { return; }" in done_branch
    # 旧的早退必须消失，否则"补行"这条路又被堵上了。
    assert "if (!entry) { return; }" not in on_tool
    # `started` 分支不重复实现建行逻辑（只有一份形状）。
    started_branch = _between(
        on_tool, 'if (topic === "agent.tool.started")', 'if (topic === "agent.tool.done"'
    )
    assert started_branch.strip().count("toolRowFor(surface, data);") == 1
    assert "document.createElement" not in started_branch


def test_a_refusal_is_rendered_as_a_note_not_as_a_bare_chip() -> None:
    """**U24-S01**：拒绝行挂第二句话（原因 + 模式 + 下一步），失败行挂工具自己的那行错。"""
    paint = _function_body(chat.SCRIPT, "paintToolRowNote")
    assert 'if (kind === "denied")' in paint
    assert "内核的审批门拒绝了这次调用" in paint
    assert "toolDenialNote(approvalModeForRun(surface, data.runId))" in paint
    # 失败行用的是**工具自己的**错误文本，不是一句新的编造。
    assert 'else if (kind === "error")' in paint
    assert "toolErrorLine(data)" in paint
    error_line = _function_body(chat.SCRIPT, "toolErrorLine")
    assert "data.result.error" in error_line
    # 模式只从 Bot 名册读，查不到就是 ""（不猜 ask）。
    mode_for = _function_body(chat.SCRIPT, "approvalModeForRun")
    assert "surface.runBots" in mode_for
    assert "bot.approvalMode" in mode_for
    # 查不到就是空串：`bot ? bot.approvalMode : ""` —— 未知不等于「询问」。
    assert 'bot ? String(bot.approvalMode || "") : ""' in mode_for


def test_a_terminal_run_never_leaves_a_row_spinning() -> None:
    """**U24-S01 / §2 D1**：回合被停/失败/中断时，停在「运行中」的行由终态接管。

    `tool.done` 对被打断的那次调用**不会**来（R07 A1），所以没有这一步的话行会永远转圈。
    """
    settle = _function_body(chat.SCRIPT, "settleOpenToolRows")
    assert 'querySelector(".res")' in settle
    assert 'classList.contains("run")' in settle
    on_run = _function_body(chat.SCRIPT, "onRunUpdated")
    # 三个终态都接管（failed / cancelled / interrupted 各一处）。
    assert on_run.count('settleOpenToolRows(surface, String(data.runId || ""),') == 3
    assert 'settleOpenToolRows(surface, String(data.runId || ""), "cancelled")' in on_run
    assert 'settleOpenToolRows(surface, String(data.runId || ""), "interrupted")' in on_run


# ---------------------------------------------------------------------------
# 2 · 结算过的审批卡收成一行，活的卡不收
# ---------------------------------------------------------------------------


def test_settled_cards_collapse_and_live_cards_do_not() -> None:
    """**U24-S03 / §2 D3**：结算（决策或失效）→ 一行；`approval.requested` → 原来的整张卡。"""
    render = _function_body(chat.SCRIPT, "renderApproval")
    settle = _function_body(chat.SCRIPT, "settleApproval")
    expire = _function_body(chat.SCRIPT, "expireApprovalsForRun")
    # 活的卡不走收拢这条路（缺陷 2 的反面：不许把活卡也压扁）。
    assert "collapseApproval" not in render
    assert "compact" not in render
    # 决策与失效**都**收拢——同一张卡两种结算，两种都得让位。
    assert "collapseApproval(card" in settle
    assert "collapseApproval(card" in expire
    # 已经收拢的卡不重复收（幂等：重放 + 终态会各来一次）。
    collapse = _function_body(chat.SCRIPT, "collapseApproval")
    assert 'if (!card || card.classList.contains("compact")) { return; }' in collapse
    # 不删除历史：正文整段搬进 `.cbody`，一个节点都不丢。
    assert 'body.className = "cbody";' in collapse
    assert "while (card.firstChild) { body.appendChild(card.firstChild); }" in collapse
    assert "removeChild" not in collapse
    # 一行 = tag · 工具 · 决定/原因 · 时间 · chevron，且是**可展开**的按钮。
    for piece in ("rkb-tag", "ctool", "cmid", "cwhen", "chev"):
        assert piece in collapse
    assert 'head.setAttribute("aria-expanded", "false")' in collapse
    assert 'head.dataset.approvalToggle = "1"' in collapse


def test_a_replayed_card_never_claims_a_decision_it_does_not_have() -> None:
    """**U24-S03 / §2 D3 #2**：重放拿不到结论，所以写「已失效」+ 原因，不写「已允许」。"""
    expire = _function_body(chat.SCRIPT, "expireApprovalsForRun")
    assert 'label: "已失效"' in expire
    assert "已允许" not in expire and "已拒绝" not in expire
    # 时间只用这张卡自己的 ask 时刻（重放给的 createdAt），没有就留空。
    assert "card.dataset.at" in expire
    view = _between(
        _function_body(chat.SCRIPT, "collapseApproval"), "var when", "head.appendChild(when);"
    )
    assert "approvalWhenText(view.at)" in view


def test_the_compact_line_has_a_time_and_says_nothing_when_it_does_not() -> None:
    """**U24-S03**：相对时间的口径（纯函数求值）——没有时间就不写时间。"""
    out = _js_run(
        _tool_row_harness(),
        "const now = 1700000000;"
        "const cases = [now - 5, now - 300, now - 7200, now - 200000, 0, null, NaN];"
        "console.log(JSON.stringify(cases.map((at) => approvalWhenText(at, now))));",
    )
    assert out[0] == "刚刚"
    assert out[1] == "5 分钟前"
    assert out[2] == "2 小时前"
    assert out[3].startswith("DAY")
    # 没有时间 = 空串（0 / null / NaN 都不许变成「刚刚」）。
    assert out[4] == ""
    assert out[5] == ""
    assert out[6] == ""


def test_the_compact_card_is_a_line_and_the_live_card_is_unchanged() -> None:
    """**U24-S03**：样式口径——一行 `8px 12px`，活卡还是 `14px 16px` / 16px 圆角。"""
    style = chat.STYLE
    assert ".rkb-approval.compact { padding: 0;" in style
    assert ".rkb-approval.compact .ctop {" in style and "padding: 8px 12px;" in style
    assert ".rkb-approval.compact .cbody { display: none;" in style
    assert ".rkb-approval.compact.open .cbody { display: block;" in style
    # 活的卡的定义仍只来自 shell.HEAD：这里不重声明它的 padding/圆角（一个来源）。
    assert ".rkb-approval { padding" not in style
    # 同一段样式里还有拒绝行的琥珀色（缺陷 1 的第二半）。
    assert ".rkb-act-row .res.deny { color: var(--rk-warning); }" in style
    # 它由装配点拼进页面（T134：模块自己的 STYLE，紧跟 shell.HEAD）。
    from postel_studio.web.assets import sections

    assert chat.STYLE in sections.SECTIONS
    assert sections.SECTIONS.index(chat.STYLE) == 3


# ---------------------------------------------------------------------------
# 3 · 环境变量在模型面板里是可见的（且密钥不出内核）
# ---------------------------------------------------------------------------


def test_environment_host_keeps_only_the_host() -> None:
    """**U24-S04 / §2 D4**：`POSTEL_BASE_URL` 可能带 userinfo（C05）——只留 host[:port]。"""
    assert environment_host("https://user:sk-secret@proxy.example:8443/v1") == "proxy.example:8443"
    assert environment_host("https://api.deepseek.com/v1") == "api.deepseek.com"
    assert environment_host("api.deepseek.com/v1") == "api.deepseek.com"
    assert environment_host("") == ""
    # 解析不了的（带 userinfo 但端口非法）宁可**不说**，也不回显原串。
    assert environment_host("https://user:pw@host:notaport/v1") == ""


def test_environment_projection_names_the_host_and_never_the_key() -> None:
    """**U24-S04 / §2 D4/D5 #2**：投影里没有密钥的任何形式（值/掩码/前缀/引用名）。"""
    config = ProviderConfig(
        provider="openai_chat",
        model="deepseek-chat",
        base_url="https://user:secret@api.deepseek.com/v1",
        api_key=SECRET,
        key_source="DEEPSEEK_API_KEY",
    )
    payload = environment_payload(config)
    blob = json.dumps(payload)
    assert SECRET not in blob
    assert SECRET[:10] not in blob
    assert "secret" not in blob.replace("DEEPSEEK", "")
    assert payload["configured"] is True
    assert payload["host"] == "api.deepseek.com"
    assert payload["keyPresent"] is True
    assert payload["keySource"] == "DEEPSEEK_API_KEY"
    assert payload["names"] == list(ENV_KEY_NAMES)
    # 名字是名单，不是值。
    assert payload["fallbacks"] == ["DEEPSEEK_API_KEY", "OPENAI_API_KEY"]


def test_the_env_level_is_unusable_without_a_key() -> None:
    """`configured` 是**一跑**的判据：没有密钥就没有这一级（面板不许说可用）。"""
    payload = environment_payload(ProviderConfig(base_url="https://api.deepseek.com", api_key=""))
    assert payload["configured"] is False
    assert payload["keyPresent"] is False
    assert payload["keySource"] == ""


class _SettingsFile:
    """`settings.json` 的最小实现（与 `api.protocol_store.SettingsStore` 同一契约）。"""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> Settings:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return Settings()
        return Settings(default_approval_mode=raw.get("defaultApprovalMode", "ask"))

    def write(self, settings: Settings) -> None:
        self._path.write_text(json.dumps(settings.to_payload()), encoding="utf-8")


def _service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: ProviderConfig) -> Any:
    monkeypatch.setenv("POSTEL_HOME", str(tmp_path))
    monkeypatch.setenv("POSTEL_VAULT_KEYRING", "0")
    store = ProviderStore()
    vault = Vault(tmp_path / VAULT_DIR, keyring_enabled=False)
    service = ProviderService(store, vault, _SettingsFile(tmp_path / "settings.json"), env=config)
    return service


def test_provider_list_carries_the_environment_and_adds_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**U24-S04 / §2 D4 + D5 #1**：帧里有 `environment`，但 `providers` 里**没有**多出一行。"""
    config = ProviderConfig(
        provider="openai_chat",
        model="deepseek-chat",
        base_url="https://api.deepseek.com",
        api_key=SECRET,
        key_source="POSTEL_API_KEY",
    )
    service = _service(tmp_path, monkeypatch, config)
    try:
        payload = service.list_providers()
        assert payload["providers"] == []  # 不注册、不落库（D5 #1）
        assert payload["protocols"] == ["openai_chat"]
        env = payload["environment"]
        assert env["configured"] is True
        assert env["model"] == "deepseek-chat"
        assert env["host"] == "api.deepseek.com"
        assert env["keySource"] == "POSTEL_API_KEY"
        assert SECRET not in json.dumps(payload)
        # 帧层直接把 service 的载荷交出去：没有第二条投影。
        from postel_studio.api.provider_rpc import ProviderRpc

        assert ProviderRpc(service).list({})["environment"] == env
    finally:
        service._store.close()


def test_provider_list_says_nothing_usable_when_the_env_has_no_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path, monkeypatch, ProviderConfig(api_key=""))
    try:
        payload = service.list_providers()
        assert payload["environment"]["configured"] is False
        assert payload["providers"] == []
    finally:
        service._store.close()


def test_the_model_pane_draws_the_environment_row_and_keeps_the_honest_empty_state() -> None:
    """**U24-S04/S05 / §2 D4**：「还没有模型提供商」只在**既没有行、也没有环境凭据**时出现。"""
    script = settings.SCRIPT
    # 环境变量这一级来自帧，页面不自己读环境（也没有第二份变量名清单）。
    assert (
        'providerEnv = data && data.environment && typeof data.environment === "object"'
    ) in script
    assert "function providerEnvUsable()" in script
    assert "Boolean(providerEnv && providerEnv.configured === true)" in script
    # 空态的条件里必须有 `!providerEnvUsable()`——这就是缺陷 3 的那句话。
    assert "if (!providerRows.length && !providerEnvUsable()) {" in script
    assert "还没有模型提供商。点下面的虚线按钮添加一个。" in script
    # 空态还给另一条真能走的路（变量名从帧来，不写死）。
    assert "function providerEnvNamesText()" in script
    assert "providerEnv && Array.isArray(providerEnv.names)" in script
    # 只读一行：没有编辑/删除按钮，只有「只读」标签 + host。
    env_block = _between(script, "function providerEnvBlock()", "function providerRow(")
    assert '"st-tag", "只读"' in env_block
    assert "provEdit" not in env_block and "provDel" not in env_block
    assert '"st-prov-meta"' in env_block and "env.host" in env_block
    assert "DATA" not in env_block
    # 有登记 provider 时它是**下一级**的说明（D08 D5 的顺序写在页面上）。
    assert "Bot 固定 → 默认模型 → 环境变量" in env_block
    # 右栏（U12）那一行也认这一级：否则面板同样在说谎。
    assert 'source: "env"' in script
    assert "if (mpProviders.length === 0 && !providerEnvUsable())" in script
    assert "!providerEnvUsable() && (mpProviders.length === 0" in script
    # 读失败不保留旧投影。
    assert "providerEnv = null;          // 读失败不保留上一次的环境变量投影（宁可不说）" in script


def test_the_page_never_reads_a_key_out_of_the_environment_frame() -> None:
    """**U24-S05 / D5 #2**：页面里没有任何一处从环境帧里读密钥/路径。"""
    script = settings.SCRIPT
    env_section = _between(script, "function providerEnvBlock()", "function providerRow(")
    for forbidden in (".apiKey", "apiKey", "baseUrl", "base_url", "value"):
        assert forbidden not in env_section, forbidden
    # 整页都不从**环境这一级**里读密钥：`apiKey` 只作为 provider.create/update 的**出站**参数
    # 存在（U11-S07 的既有规则），环境投影里没有任何"值"字段可读。
    page = assets.INDEX_HTML
    for name in ("environment.apiKey", "environment.key", "environment.keyValue"):
        assert name not in page
    # 环境这一级在页面上只有两个关于密钥的事实：布尔值与变量名。
    assert "keyPresent" in settings.SCRIPT and "keySource" in settings.SCRIPT
