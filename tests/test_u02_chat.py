"""U02 · 会话表面：文本契约（页面）+ 真帧（活内核）+ 生产接线（shipped app 真的会流）。

这里的断言分三类，**不要混为一谈**（06-pitfalls T9）：

1. **文本契约**：页面字符串里必须有这个 id / 类名 / 文案 / 过渡值。它证明"意图存在"，
   不能证明"行为正确"。`tests/test_reverse_checks.py` 的两条 U02 注入打的就是这一类断言
   （停止必须等终态、重连补齐必须幂等）。
2. **真帧**：`test_u02_*_over_ws` 起真内核，走真 `thread.*` / `run.*` 帧，断言内核的应答
   真的能让会话渲染出东西（线程解析、历史、repo 作用域、中断）。
3. **生产接线**：`test_u02_shipped_app_streams_*` **不注入任何 factory**，用真
   `create_app()` + 本地真 HTTP/SSE provider，证明 shipped 内核的 `thread.send` 真的会流式
   回来 —— 这是 D04 的 U-D04-2（生产 RunFactory 从未接线）留下的洞，U02 补上并用它自己的
   落地证据盯住。

浏览器里的滚动、动画、真鼠标点击只由 `tools/acceptance/u02_chat.mjs` 证明（真 Chrome + 真内核
+ 真 SSE provider）；这里不假装覆盖了那一层。

规格：[`docs/design/issues/U02-chat.md`](../../docs/design/issues/U02-chat.md)。
清单：[`docs/design/22-ui-parity-checklist.md`](../../docs/design/22-ui-parity-checklist.md) §7。
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast

import pytest
import websockets

from postel_studio.api import errors
from postel_studio.api.native_runs import (
    APPROVAL_TIMEOUT_SECONDS,
    MSG_NO_PROVIDER,
    NativeRunFactory,
)
from postel_studio.api.protocol_rpc import THREAD_TOPICS
from postel_studio.api.protocol_store import ProtocolStore, SettingsStore
from postel_studio.api.runs import DEFAULT_LIMITS
from postel_studio.domain.models import Permission
from postel_studio.domain.protocol import Settings
from postel_studio.run_spec import RunStartError
from postel_studio.runner import ProviderConfig, RunAudit
from postel_studio.runtime.contract import ModelRef, RunRequest
from postel_studio.storage.db import BotStore
from postel_studio.web import assets

from .gateway_util import Kernel, decode_frame, frame_error_code, frame_result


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


def _data(frame: dict[str, object]) -> dict[str, Any]:
    """`result.data` as a dict (the frame helpers keep it `object`; tests index it a lot)."""
    payload = frame_result(frame)["data"]
    assert isinstance(payload, dict), payload
    return payload


def _js(page: str) -> str:
    """页面里那段内联 JS（只给"闭包内断言"用：`var x = …` 这类语句不在 HTML 里）。"""
    start = page.index("<script>") + len("<script>")
    end = page.index("</script>", start)
    return page[start:end]


# ---------------------------------------------------------------------------
# 7.1 Bot 对话页（U02-S01…S23）
# ---------------------------------------------------------------------------


def test_page_has_the_chat_surface_contract() -> None:
    """**U02-S01/S02/S03/S05/S10/S37**：三个表面各有一套 thread/composer，胶囊在 thread 里。"""
    page = _page()
    for fragment in (
        '<div class="rkb-thread" id="bot-thread" role="log" aria-live="polite"',
        '<div class="chat-pill">',
        '<span class="rkb-av" id="rkc-av"',
        '<span class="st" id="rkc-status" data-state="idle"',
        '<div class="rkb-empty-thread" id="bot-thread-empty" hidden>',
        '<div class="rkb-jump" id="bot-jump" hidden>',
        '<textarea class="rkb-input" id="rkc-input" rows="1"',
        '<button class="rkb-send" id="rkc-send" type="button" title="发送"',
        '<div class="grp-thread" id="grp-thread" role="log" aria-live="polite"',
        '<div class="grp-headpill">',
        '<div class="grp-thread" id="rp-thread" role="log" aria-live="polite"',
        '<div class="rkb-tabs" id="bot-tabs" aria-label="右侧栏"',
    ):
        assert fragment in page, fragment
    # 头部胶囊在 thread **里面**（原型 P:1096–1100）：清空历史不能把胶囊一起删掉
    pill = page.index('<div class="chat-pill">')
    assert page.index('id="bot-thread"') < pill < page.index('id="bot-thread-empty"')
    # 原型 P:941–945 的几何
    assert ".chat-pill { display: flex; align-items: center; gap: 8px; width: max-content;" in page
    assert "max-width: 82%;" in page
    assert "animation: popIn .22s cubic-bezier(.2,.8,.2,1) both;" in page


def test_page_chat_css_matches_the_prototype() -> None:
    """**U02-S04/S05/S06/S07/S08/S09/S10/S34/S36**：消息/卡片/输入条的取值逐条抄原型。"""
    page = _page()
    for fragment in (
        # 消息
        ".rkb-msg { display: flex; flex-direction: column; align-items: flex-start;",
        "max-width: 620px; margin: 0 0 18px; }",
        ".rkb-msg.user { align-items: flex-end; margin-left: auto; }",
        ".rkb-bname { font-size: 12px; line-height: 16px; font-weight: 600; margin-bottom: 5px; }",
        ".rkb-bubble { background: var(--rk-chat-user); color: var(--rk-chat-user-fg);",
        "padding: 10px 14px; border-radius: 16px; font-size: 14px; line-height: 20px;",
        ".rkb-text { font-size: 14px; line-height: 21px; color: var(--rk-fg);",
        ".rkb-text code, .rkb-bubble code { font-family: var(--rk-mono); font-size: 12.5px;",
        "background: var(--rk-secondary); padding: 1px 5px; border-radius: 5px; }",
        ".rkb-sys { font-size: 11px; line-height: 16px; color: var(--rk-faint);",
        # 工具卡 / 差异卡 / 审批卡
        ".rkb-act { border: 1px solid var(--rk-border); background: var(--rk-card);",
        "border-radius: 12px; max-width: 620px; margin: 0 0 16px; overflow: hidden; }",
        ".rkb-act-row .res.run { color: var(--rk-working); }",
        ".rkb-diff pre { margin: 0; padding: 10px 0; font-family: var(--rk-mono);",
        "font-size: 12px; line-height: 19px; overflow: auto; max-height: 260px; }",
        ".rkb-diff .hunk { color: var(--rk-link); }",
        ".rkb-diff .add { background: rgb(0 186 105 / 14%); }",
        ".rkb-approval { border: 1px solid var(--rk-border); background: var(--rk-card);",
        "border-radius: 16px; max-width: 620px; padding: 14px 16px; margin: 0 0 18px; }",
        ".rkb-approval .title { font-size: 15px; line-height: 22px; font-weight: 600;",
        ".rkb-approval .spacer { flex: 1; }",
        ".rkb-tag.wait { color: var(--rk-warning); }",
        # 输入条
        ".rkb-pill { display: flex; align-items: center; gap: 8px; width: 100%;",
        "min-height: 48px; padding: 5px 6px 5px 8px; background: var(--rk-card);",
        "border: 1px solid var(--rk-border); border-radius: 999px; }",
        ".rkb-pill:focus-within { border-color: var(--input); }",
        ".rkb-plus { width: 34px; height: 34px; border-radius: 50%; border: 0;",
        ".rkb-send { width: 36px; height: 36px; border-radius: 50%; background: var(--rk-primary);",
        "transition: transform .12s ease, background .12s ease; }",
        ".rkb-send:active:not(:disabled) { transform: scale(.94); }",
        ".rkb-send:disabled { opacity: .35; cursor: default; }",
    ):
        assert fragment in page, fragment
    # 消息**没有**入场动画（U02-S12）：`.rkb-msg` 规则里不许出现 animation
    msg_rule = page[page.index(".rkb-msg {") :].split("}")[0]
    assert "animation" not in msg_rule


def test_page_thread_padding_matches_the_prototype() -> None:
    """**U02-S01/S30**：三处 thread 的内边距与原型一致（`P:541` / `P:896` / `P:955`）。"""
    page = _page()
    assert ".rkb-thread { flex: 1; min-height: 0; overflow: auto; padding: 20px 26px 8px;" in page
    assert ".grp-thread { flex: 1; min-height: 0; overflow: auto; padding: 22px 26px 10px;" in page
    assert ".repo-chat .grp-thread { flex: 1; overflow: auto; padding: 16px 26px 8px; }" in page
    assert "#pg-bots { padding: 0; }" in page


def test_page_group_and_repo_heads() -> None:
    """**U02-S24/S26/S27/S28/S30/S32/S40**：群聊胶囊 / 信息栏 / repo chat 的结构与几何。"""
    page = _page()
    for fragment in (
        ".grp-headpill { display: flex; align-items: center; gap: 9px; width: max-content;",
        "max-width: 80%; margin: 0 auto 20px; padding: 5px 14px; border-radius: 999px;",
        ".grp-headpill .gav { position: relative; width: 34px; height: 26px; flex: none; }",
        ".grp-headpill .gav .rkb-av { position: absolute; width: 22px; height: 22px;",
        ".grp-headpill .gav .rkb-av:first-child { left: 0; top: 0; }",
        ".grp-headpill .gav .rkb-av:last-child { left: 12px; top: 6px; }",
        ".grp-info { display: flex; flex-direction: column; min-height: 0; min-width: 0;",
        ".grp-kv { display: flex; justify-content: space-between; gap: 10px;",
        ".repo-chat { display: flex; flex-direction: column; flex: 1; min-height: 0; }",
        ".repo-chat-top { padding: 18px 26px 0; flex: none; }",
    ):
        assert fragment in page, fragment


def test_page_status_text_comes_from_a_table_not_a_name() -> None:
    """**U02-S18 / Q22**：状态文案有一张按 run 状态取值的表，页面里没有按名字匹配的分支。"""
    page = _page()
    js = _js(page)
    assert "var STATUS_TEXT = {" in js
    for state in ("running", "queued", "waiting_approval", "cancelled", "failed", "idle"):
        assert state + ":" in js.split("var STATUS_TEXT = {")[1].split("};")[0], state
    # Q22 的反面：原型 `P:2214` 那种"名字 === 'Builder' ? 运行中 : …"不许出现
    assert "name === 'Builder'" not in page
    assert '"Builder"' not in js
    assert "setChatStatus(surface" in js
    # 终态只在 `run.updated` 里写（停止请求本身不改状态）
    assert 'if (frame.topic === "run.updated") {' in js


def test_page_stop_waits_for_the_terminal_run_state() -> None:
    """**U02-S17**：停止只发 `thread.interrupt`；「已停止」+ 系统提示由**终态**驱动。

    反向注入靶子（U02 #1）：把 `stopping` / 终态门拆掉（在点击处直接写提示与状态），
    这条必须变红。
    """
    js = _js(_page())
    assert 'request("thread.interrupt", { threadId: surface.threadId }' in js
    stop = js[js.index("function stopChatRun(surface) {") :]
    stop = stop[: stop.index("function appendSystemChip")]
    # 点击路径里**没有**写终态/写提示的动作
    assert "已停止当前回合" not in stop
    assert 'setChatStatus(surface, "cancelled"' not in stop
    assert "surface.stopping = true;" in stop
    # 提示与「已停止」都在 run.updated 的终态分支里
    terminal = js[js.index('} else if (state === "cancelled") {') :]
    terminal = terminal[: terminal.index('} else if (state === "interrupted")')]
    assert "已停止当前回合 · 工作流与排队消息保留" in terminal
    assert 'setChatStatus(surface, "cancelled", null);' in terminal


def test_page_reconnect_merge_is_idempotent() -> None:
    """**U02-S19 / B7**：重连补齐按 `afterSeq` 拉，且 `seq <= lastSeq` 的重复页不再插入。

    反向注入靶子（U02 #2）：删掉 `seq <= surface.lastSeq` 的守卫，这条必须变红。
    """
    js = _js(_page())
    assert 'request("thread.read", { threadId: surface.threadId, afterSeq: surface.lastSeq,' in js
    resync = js[js.index("function resyncChat(surface) {") :]
    resync = resync[: resync.index("// ---- 验收接缝")]
    assert "if (seq <= surface.lastSeq) { continue; }" in resync
    assert "if (surface.nodes[String(row.messageId)]) {" in resync
    # 重连时先重订（订阅随连接死，02b §2.3），再补齐
    assert "subscribeThread(surface.threadId);" in resync
    assert "pull();" in resync


def test_page_streaming_appends_to_one_text_node() -> None:
    """**U02-S11/S12**：delta 只往**已有的 Text 节点**追加（不重建节点、不触发动画）。"""
    js = _js(_page())
    assert "function onAssistantDelta(surface, data) {" in js
    delta = js[js.index("function onAssistantDelta(surface, data) {") :]
    delta = delta[: delta.index("var requestFrame")]
    # U08 D9 之后的形状：仍然是**一个** Text 节点，但它的内容来自累积缓冲区（流式守卫会隐藏
    # 标记形状的尾巴，`finishAssistant` 一到就换成服务端模型）。节点没有重建。
    #
    # Q03 起每个 delta 只**入队**，缓冲区在动画帧里拼一次、写一次同一个 Text 节点（每个 delta
    # 写一次 DOM + 读一次 `scrollHeight` 会把 60 KB 的回复切成 8 个 60–70 ms 的主线程长任务）。
    assert "node.__u08Chunks = node.__u08Chunks || [];" in delta
    assert 'node.__u08Chunks.push(String(data.delta || ""));' in delta
    assert "surface.thread.textContent" not in delta
    flush = js[js.index("function flushStreamDeltas(surface) {") :]
    flush = flush[: flush.index("function finishAssistant")]
    assert 'target.__u08Buffer = String(target.__u08Buffer || "") + chunks.join("");' in flush
    assert "last.data = streamSurfaceText(target.__u08Buffer);" in flush
    assert "innerHTML" not in js
    # 工具卡原地更新：同一 run 复用同一张卡，行按 callId 找
    assert "function toolCardForRun(surface, runId) {" in js
    assert 'surface.entries["tool:" + callId]' in js


def test_page_scroll_pinning_and_jump_to_latest() -> None:
    """**U02-S13**：钉底阈值 24px；不钉底时出现「跳到最新」，点它回到底部。"""
    js = _js(_page())
    assert "var CHAT_JUMP_SLACK = 24;" in js
    assert "function isPinned(surface) {" in js
    assert "surface.jump.hidden = pinned;" in js
    assert "surface.thread.scrollTop = surface.thread.scrollHeight;" in js
    assert "跳到最新" in _page()


def test_page_composer_multiline_and_control_states() -> None:
    """**U02-S14/S15/S16/S39**：textarea + Shift+Enter + 一圆钮三态 + 有界自动长高。"""
    page = _page()
    js = _js(page)
    assert '<textarea class="rkb-input" id="rkc-input" rows="1"' in page
    assert "var CHAT_MAX_INPUT = 132;" in js
    assert 'el.style.height = next + "px";' in js
    assert "if (ev.shiftKey) { return; }" in js  # Shift+Enter = 换行
    assert 'if (ev.key !== "Enter" || ev.isComposing) { return; }' in js  # 输入法不误发
    # 三态：有文字=发送 / 无文字且回合中=停止 / 都没有=禁用
    assert "var isStop = !hasText && surface.running;" in js
    # U03 在同一个表达式里补了「有排队消息且空闲时可发送」一项（点击=继续发送排队消息）；
    # 三种状态语义不变：有文字=发送 / 无文字且回合中=停止 / 都没有=禁用。
    assert (
        "surface.send.disabled = surface.stopping\n"
        "      || (!hasText && !surface.running && !hasQueue) || !connected;" in js
    )
    assert "paintSendIcon(surface.send, isStop);" in js
    assert 'button.dataset.icon = isStop ? "stop" : "send";' in js
    assert 'surface.send.title = isStop ? "停止当前回合" : "发送";' in js


def test_page_composer_keeps_drafts_and_disables_when_disconnected() -> None:
    """**U02-S38 / B9 / D10**：草稿按会话保存；断连时输入条禁用但草稿不丢。"""
    js = _js(_page())
    assert "surface.draft = surface.input.value;" in js
    assert 'surface.input.value = surface.draft || "";' in js
    assert "surface.input.disabled = !connected;" in js
    assert 'surface.input.title = "已断开：内核没有连着";' in js


def test_page_repo_and_group_address_a_real_bot() -> None:
    """**U02-S29/S31/S32**：群聊/仓库线程交给**真实的**成员，输入条上写明「发给谁」。

    U18 改了这条规则本身：不 @ 任何人时群里**每个**成员各答一条（Rakazo 语义），@ 了谁就只答
    谁。断言因此从"取第一个成员"变成"取哪一组"，而"不写死一个人"这一点没变。

    U23 把同一份语义写清楚了：**仓库会话也是广播**（不 @ → 该仓库每个 Bot 各答一条，
    M5 §3 的裁决）。U18 的 PR 描述与页面注释曾写"仓库一次一个人"，那是错的——代码从来是广播；
    这里同时钉住仓库的路由文案「仓库的 N 个 Bot」，以及提及候选只列该仓库的 Bot。
    """
    js = _js(_page())
    assert "function addressedBots(surface, mentions) {" in js
    assert "params.botIds = targetIds;" in js
    assert "function updateRouteLabel(surface) {" in js
    assert 'surface.route.textContent = "发给 " + names[0];' in js
    # 多人的两种情况：@ 过 → 「@ N 个」；没 @ → 「全员 N 个」。两种都必须看得出来。
    fanout_label = 'surface.route.textContent = (viaMentions ? "@ " : "全员 ")'
    assert fanout_label in js
    # U23：仓库会话不 @ 时的文案是「仓库的 N 个 Bot」——不是「全员」，也不是「发给 X」。
    assert 'surface.kind === "repo" && !(surface.mentions || []).length' in js
    assert 'surface.route.textContent = "仓库的 " + targets.length + " 个 Bot";' in js
    # 提及候选在仓库面上只取 `repoBots`（按 `originRepoId` 过滤），不列别的仓库的 Bot。
    assert "function repoBots(repoId) {" in js
    assert "var bots = repoBots(surface.targetId);" in js
    assert (
        'if (String(railBots[i].originRepoId || "") === String(repoId)) { out.push(railBots[i]); }'
        in js
    )


def test_page_history_and_panel_contract() -> None:
    """**U02-S19/S20/S21/S22 / D9**：历史分页、空态、失败态、右栏六页签与诚实空态。"""
    page = _page()
    js = _js(page)
    assert "var CHAT_PAGE = 100;" in js
    assert 'request("thread.messages", params' in js
    assert "params.beforeSeq = beforeSeq;" in js
    assert "载入更早的消息" in page
    # 六个页签、工作区默认 on
    for tab in ("ws", "subs", "mem", "routines", "apps", "settings"):
        assert f'data-rtab="{tab}"' in page
    assert 'class="rkb-tab on" type="button" data-rtab="ws"' in page
    # 没有帧的页签如实说没有，不摆假行
    assert "提交属于 U05" in js and "例程属于 M5" in js
    # run 的错误码是 provider_* 命名空间，不能拿帧错误码表解释
    assert "var RUN_ERROR_TEXT = {" in js
    assert "ADAPTER_UNAVAILABLE" in js.split("var RUN_ERROR_TEXT = {")[1].split("};")[0]


def test_page_never_injects_user_data_as_html() -> None:
    """**U02-S22 / D11**：整页零 `innerHTML`，消息只进 Text 节点 / textContent。"""
    page = _page()
    assert "innerHTML" not in page
    js = _js(page)
    assert "document.createTextNode(" in js
    assert "appendRichText(" in js


def test_page_defines_run_error_text_distinct_from_frame_codes() -> None:
    """**U02-S21**：run 终态的 `errorCode` 用**另一张表**（doc 16 §4），不是 07 §1.3 的帧码。"""
    js = _js(_page())
    run_table = js.split("var RUN_ERROR_TEXT = {")[1].split("};")[0]
    assert "provider_network" in run_table
    assert "ADAPTER_UNAVAILABLE" in run_table
    # 帧码表里没有 provider_*（它们不是帧错误码）
    assert "provider_network" not in errors.ERROR_TEXT


# ---------------------------------------------------------------------------
# 7.3/7.4 真帧：线程解析 / 历史 / repo 作用域 / 中断
# ---------------------------------------------------------------------------


@pytest.fixture
def gw(state_home: Path) -> Iterator[Kernel]:
    with Kernel(state_home) as kernel:
        yield kernel


def _seed(state_home: Path, name: str = "builder") -> dict[str, str]:
    """造真数据（生产 store，不拼 SQL）：一个 Bot + 一个群聊 + 两个仓库。"""
    protocol = ProtocolStore(state_home / "state.db")
    bots = BotStore(state_home / "state.db")
    try:
        group = protocol.create_group("维护组")
        builder = bots.create(name, permission=Permission.L1)
        protocol.add_members(group.group_id, [builder.bot_id])
        return {"bot": builder.bot_id, "group": group.group_id}
    finally:
        bots.close()
        protocol.close()


class _Frames:
    """一条真 WS 连接上的顺序请求；`evt` 帧被收进 `events`（测试用来断言事件流）。"""

    def __init__(self, socket: Any, base: str, ws_path: str, ticket: str) -> None:
        self._socket = socket
        self.base = base
        self.ws_path = ws_path
        self.ticket = ticket
        self.events: list[dict[str, object]] = []
        self._seq = 0

    async def call(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        self._seq += 1
        message: dict[str, object] = {"type": "req", "id": f"u02-{self._seq}", "method": method}
        if params is not None:
            message["params"] = params
        await self._socket.send(json.dumps(message))
        while True:
            frame = decode_frame(await self._socket.recv())
            if frame.get("type") == "evt":
                self.events.append(frame)
                continue
            assert frame.get("id") == f"u02-{self._seq}", frame
            return frame

    async def result(self, method: str, params: dict[str, object] | None = None) -> Any:
        frame = await self.call(method, params)
        assert frame["ok"] is True, frame
        return frame_result(frame)["data"]


def _ws_scenario(kernel: Kernel, scenario: Any) -> Any:
    """Run one async scenario against a real WS connection (fresh ticket per scenario)."""

    async def runner() -> Any:
        ticket, ws_path = kernel.fetch_page()
        async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as socket:
            frames = _Frames(socket, kernel.host, ws_path, ticket)
            return await scenario(frames)

    return asyncio.run(runner())


def test_u02_thread_resolution_and_history_over_ws(gw: Kernel, state_home: Path) -> None:
    """**U02-S19/S03/S25 的帧层**：`thread.list` 为空 → `thread.create`；历史按 seq 升序回来。

    页面不 invent 会话：它先 `thread.list`，空才 `thread.create`（规格 D3）。这里把这条
    决策路径的**两端**都过一遍：空列表 → 建会话 → 写消息 → 读回。
    """
    ids = _seed(state_home)

    async def scenario(frames: _Frames) -> dict[str, Any]:
        empty = await frames.result("thread.list", {"kind": "bot", "botId": ids["bot"], "limit": 1})
        created = await frames.result("thread.create", {"kind": "bot", "botId": ids["bot"]})
        thread_id = created["threadId"]
        listed = await frames.result(
            "thread.list", {"kind": "bot", "botId": ids["bot"], "limit": 1}
        )
        return {"empty": empty, "thread": created, "listed": listed, "threadId": thread_id}

    payload = _ws_scenario(gw, scenario)
    assert payload["empty"] == []
    assert payload["thread"]["kind"] == "bot" and payload["thread"]["botId"] == ids["bot"]
    assert [row["threadId"] for row in payload["listed"]] == [payload["threadId"]]

    # 历史：生产 store 直接写两条消息（读路径只看 thread.messages）
    protocol = ProtocolStore(state_home / "state.db")
    try:
        protocol.insert_message(
            payload["threadId"], role="user", author_kind="user", bot_id=None, body="问一句"
        )
        protocol.insert_message(
            payload["threadId"],
            role="assistant",
            author_kind="bot",
            bot_id=ids["bot"],
            body="答一句",
        )
    finally:
        protocol.close()

    async def read(frames: _Frames) -> dict[str, Any]:
        return cast(
            "dict[str, Any]",
            await frames.result("thread.messages", {"threadId": payload["threadId"]}),
        )

    history = _ws_scenario(gw, read)
    seqs = [row["seq"] for row in history["messages"]]
    assert seqs == sorted(seqs) == [1, 2]
    assert history["messages"][0]["role"] == "user"
    assert history["messages"][1]["body"] == "答一句"
    assert history["hasMore"] is False


def test_u02_repo_threads_are_scoped_over_ws(gw: Kernel, state_home: Path) -> None:
    """**U02-S31 的帧层**：两个仓库各自的 `thread.messages` 只回自己的消息（不串）。"""
    ids = _seed(state_home)
    from postel_studio.domain.models import Repo, repo_id
    from postel_studio.storage.db import RepoStore

    repos = RepoStore(state_home / "state.db")
    paths = [state_home.parent / "repo-a", state_home.parent / "repo-b"]
    try:
        for path in paths:
            path.mkdir(parents=True, exist_ok=True)
            repos.upsert(
                Repo(
                    repo_id=repo_id(str(path)),
                    path=str(path),
                    origin_url=None,
                    default_branch="main",
                    added_at=time.time(),
                    origin_hash=None,
                )
            )
    finally:
        repos.close()
    repo_ids = [repo_id(str(path)) for path in paths]

    async def scenario(frames: _Frames) -> dict[str, Any]:
        threads = []
        for rid in repo_ids:
            created = await frames.result("thread.create", {"kind": "repo", "repoId": rid})
            threads.append(created["threadId"])
        return {"threads": threads, "repoIds": repo_ids}

    payload = _ws_scenario(gw, scenario)
    assert payload["threads"][0] != payload["threads"][1]
    protocol = ProtocolStore(state_home / "state.db")
    try:
        for index, thread_id in enumerate(payload["threads"]):
            protocol.insert_message(
                thread_id,
                role="assistant",
                author_kind="bot",
                bot_id=ids["bot"],
                body=f"仓库 {index} 自己的消息",
            )
    finally:
        protocol.close()

    async def read(frames: _Frames) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for thread_id in payload["threads"]:
            data = await frames.result("thread.messages", {"threadId": thread_id})
            out[thread_id] = [row["body"] for row in data["messages"]]
        return out

    bodies = _ws_scenario(gw, read)
    first = bodies[payload["threads"][0]]
    second = bodies[payload["threads"][1]]
    assert first == ["仓库 0 自己的消息"]
    assert second == ["仓库 1 自己的消息"]


def test_u02_thread_subscribe_replaces_topics_with_the_thread_set(
    gw: Kernel, state_home: Path
) -> None:
    """**U02-S11 的帧层**：`thread.subscribe` 冻结这个会话的 topic 集合（D04 §4.14.2）。"""
    ids = _seed(state_home)

    async def scenario(frames: _Frames) -> dict[str, Any]:
        created = await frames.result("thread.create", {"kind": "bot", "botId": ids["bot"]})
        return cast(
            "dict[str, Any]",
            await frames.result("thread.subscribe", {"threadId": created["threadId"]}),
        )

    payload = _ws_scenario(gw, scenario)
    assert sorted(payload["topics"]) == sorted(THREAD_TOPICS)
    for topic in (
        "thread.message.created",
        "thread.message.delta",
        "thread.message.done",
        "run.started",
        "run.updated",
        "agent.tool.started",
        "approval.requested",
        "workspace.updated",
    ):
        assert topic in payload["topics"], topic


def test_u02_interrupt_without_a_run_is_an_honest_no(gw: Kernel, state_home: Path) -> None:
    """**U02-S17 的帧层**：没有在跑的回合时 `thread.interrupt` 回 `interrupted: false`。

    页面因此不能凭"点了停止"就写「已停止」—— 内核说没停，就没有终态可报（规格 D6）。
    """
    ids = _seed(state_home)

    async def scenario(frames: _Frames) -> dict[str, Any]:
        created = await frames.result("thread.create", {"kind": "bot", "botId": ids["bot"]})
        return cast(
            "dict[str, Any]",
            await frames.result("thread.interrupt", {"threadId": created["threadId"]}),
        )

    payload = _ws_scenario(gw, scenario)
    assert payload["interrupted"] is False
    assert payload["runId"] is None


# ---------------------------------------------------------------------------
# 7.4 生产接线：shipped app（不注入 factory）真的会流
# ---------------------------------------------------------------------------


class _StubProvider:
    """A real local HTTP/SSE endpoint the kernel's own `openai_chat` adapter talks to."""

    ANSWER = "shipped 内核流式回来了。"

    def __init__(self) -> None:
        handler = _handler_for(self)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.requests: list[dict[str, Any]] = []

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def __enter__(self) -> _StubProvider:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5.0)


def _sse(payload: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()


def _handler_for(stub: _StubProvider) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_POST(self) -> None:
            length = int(self.headers.get("content-length") or "0")
            body = self.rfile.read(length) if length else b"{}"
            try:
                stub.requests.append(json.loads(body))
            except json.JSONDecodeError:
                stub.requests.append({})
            chunks = [
                _sse({"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]})
            ]
            for piece in [stub.ANSWER[i : i + 5] for i in range(0, len(stub.ANSWER), 5)]:
                chunks.append(_sse({"choices": [{"index": 0, "delta": {"content": piece}}]}))
            chunks.append(_sse({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}))
            chunks.append(b"data: [DONE]\n\n")
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("connection", "close")
            self.end_headers()
            for chunk in chunks:
                try:
                    self.wfile.write(chunk)
                    self.wfile.flush()
                except OSError:
                    return

        def log_message(self, fmt: str, *args: object) -> None:
            return

    return Handler


def test_u02_native_run_factory_builds_the_real_runtime(tmp_path: Path) -> None:
    """**U02 §9**：factory 把 `RunSpec` 装成真 `LoopRuntime` + 工具 + 审批门（不碰网络）。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    spec = _run_spec(workspace)
    config = ProviderConfig(
        provider="openai_chat", model="u02-stub", base_url="http://127.0.0.1:9/v1", api_key="k"
    )
    factory = NativeRunFactory(
        config=config,
        provider_factory=lambda model, cfg: _FakeProvider(),
        limits=DEFAULT_LIMITS,
        audit_factory=lambda s: RunAudit(
            bot_id=s.bot_id, permission=s.permission, write_file=False
        ),
    )
    runtime, request = factory.build(spec)
    assert isinstance(request, RunRequest)
    assert request.run_id == spec.run_id and request.thread_id == spec.thread_id
    assert request.model == ModelRef(provider="openai_chat", model_id="u02-stub")
    assert [tool.name for tool in request.tools]  # 真 R04 工具清单
    assert request.messages and request.messages[-1].content == "请用工具写个文件"
    assert request.approval_policy.mode == "ask"  # 来自 spec.approval_mode
    assert request.workspace.path == str(workspace)
    assert runtime.__class__.__name__ == "LoopRuntime"
    assert APPROVAL_TIMEOUT_SECONDS >= 60  # 人能答得完
    assert MSG_NO_PROVIDER.strip()


def test_u02_native_run_factory_fails_honestly_without_a_provider(tmp_path: Path) -> None:
    """**U02 §9 / U02-S21**：没有凭据时 `build` 抛 `RunStartError(ADAPTER_UNAVAILABLE)`。

    "没有 provider" 是**运行失败**（不是空答案），D04 把它落成 `failed` + 码，
    页面再把码翻成人话（规格 §7 D-b）。
    """
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = ProviderConfig(
        provider="openai_chat", model="m", base_url="http://127.0.0.1:9/v1", api_key=""
    )
    factory = NativeRunFactory(config=config)
    with pytest.raises(RunStartError) as caught:
        factory.build(_run_spec(workspace))
    assert caught.value.code == "ADAPTER_UNAVAILABLE"


def test_u02_shipped_app_streams_text_and_a_tool_card(
    state_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**U02 §9 / U02-S11**：`run_factory=None` 的 shipped `create_app()` 也会流式回来。

    这是 D04 的 U-D04-2（生产 RunFactory 从未接线）留下的洞：修之前每次 `thread.send` 都以
    `ADAPTER_UNAVAILABLE` 结束，U02 的"流式文本"就没有数据源。这里**不注入任何 factory**，
    只把 base URL / 凭据指向本地真 HTTP/SSE 端点，断言：
    `thread.message.delta` 至少两帧、`thread.message.done` 一条、终态 `run.updated{done}`。
    """
    from tests.gateway_util import in_process_kernel

    with _StubProvider() as stub:
        monkeypatch.setenv("POSTEL_API_KEY", "sk-u02-test")
        monkeypatch.setenv("POSTEL_BASE_URL", stub.base_url)
        monkeypatch.setenv("POSTEL_PROVIDER", "openai_chat")
        monkeypatch.setenv("POSTEL_MODEL", "u02-stub")
        SettingsStore(state_home / "settings.json").write(
            Settings(default_provider="openai_chat", default_model="u02-stub")
        )
        with in_process_kernel("/gateway/u02") as kernel:
            payload = _stream_one_turn(kernel)

    assert payload["sent"]["ok"] is True, payload["sent"]
    topics = payload["topics"]
    assert topics.count("thread.message.delta") >= 2, topics
    assert topics.count("thread.message.done") == 1, topics
    assert "run.started" in topics and "run.updated" in topics
    assert payload["terminal"] == "done", payload["terminal"]
    assert payload["answer"] == _StubProvider.ANSWER, payload["answer"]
    # 真的走了一次真 HTTP（适配器 → 本机 stub），不是本地拼出来的答案
    assert stub.requests and stub.requests[0].get("messages")


def _stream_one_turn(kernel: Any) -> dict[str, Any]:
    """One real `thread.send` on a shipped app; returns the observed event topics and answer."""

    async def scenario() -> dict[str, Any]:
        ticket, ws_path = kernel.fetch_page()

        async def call(ws: Any, rid: str, method: str, params: dict[str, object]) -> dict[str, Any]:
            await ws.send(
                json.dumps({"type": "req", "id": rid, "method": method, "params": params})
            )
            while True:
                frame = decode_frame(await ws.recv())
                if frame.get("type") == "res" and frame.get("id") == rid:
                    return frame

        async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
            bot = await call(ws, "b1", "bot.create", {"name": "builder"})
            bot_id = _data(bot)["botId"]
            thread = await call(ws, "t1", "thread.create", {"kind": "bot", "botId": bot_id})
            thread_id = _data(thread)["threadId"]
            await call(ws, "s1", "thread.subscribe", {"threadId": thread_id})
            await ws.send(
                json.dumps(
                    {
                        "type": "req",
                        "id": "send",
                        "method": "thread.send",
                        "params": {"threadId": thread_id, "body": "你好"},
                    }
                )
            )
            topics: list[str] = []
            answer = ""
            terminal = ""
            sent: dict[str, Any] = {}
            deadline = asyncio.get_running_loop().time() + 30.0
            while asyncio.get_running_loop().time() < deadline:
                try:
                    frame = decode_frame(await asyncio.wait_for(ws.recv(), timeout=5.0))
                except TimeoutError:
                    break
                if frame.get("type") == "res" and frame.get("id") == "send":
                    sent = frame
                    continue
                if frame.get("type") != "evt":
                    continue
                topic = str(frame["topic"])
                topics.append(topic)
                payload = frame.get("data")
                data: dict[str, object] = payload if isinstance(payload, dict) else {}
                if topic == "thread.message.delta":
                    answer += str(data.get("delta", ""))
                state = str(data.get("state", ""))
                if topic == "run.updated" and state in (
                    "done",
                    "failed",
                    "cancelled",
                    "interrupted",
                ):
                    terminal = state
                    break
            return {"topics": topics, "answer": answer, "terminal": terminal, "sent": sent}

    return asyncio.run(scenario())


def test_u02_shipped_app_reports_a_run_without_a_provider(
    state_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """**U02-S21 / §9**：没有 provider 时 shipped 内核回 `failed` + `ADAPTER_UNAVAILABLE`。

    这条盯的是"不许编造回答"：设置里没有模型、环境里也没有凭据 → 运行照实失败，
    页面把码翻成「没有可用的模型提供方」。
    """
    from tests.gateway_util import in_process_kernel

    monkeypatch.delenv("POSTEL_API_KEY", raising=False)
    monkeypatch.delenv("POSTEL_BASE_URL", raising=False)
    monkeypatch.setenv("POSTEL_PROVIDER", "openai_chat")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with in_process_kernel("/gateway/u02") as kernel:
        payload = _stream_one_turn(kernel)
    assert payload["terminal"] == "failed", payload
    assert payload["answer"] == ""
    assert "thread.message.done" not in payload["topics"]


def _run_spec(workspace: Path) -> Any:
    """A minimal `api.runs.RunSpec` for the factory unit tests (no DB, no kernel)."""
    from postel_studio.api.runs import RunSpec
    from postel_studio.runtime.contract import Message

    return RunSpec(
        run_id="run_u02_1",
        thread_id="thr_u02_1",
        bot_id="bot_u02_1",
        bot_name="builder",
        permission="L1",
        approval_mode="ask",
        provider="openai_chat",
        model="u02-stub",
        system_prompt="You are builder.",
        history=(Message(role="user", content="请用工具写个文件"),),
        workspace_path=str(workspace),
        workspace_branch="memory",
    )


class _FakeProvider:
    """A scripted R02 provider (the factory only stores it; no stream is consumed here)."""

    from postel_studio.runtime.fake import DEFAULT_CAPABILITIES as _DEFAULT
    from postel_studio.runtime.providers import ProviderCapabilities as _Capabilities

    capabilities = _DEFAULT

    def stream(self, request: Any) -> Any:  # pragma: no cover - not consumed
        raise AssertionError("the unit test does not stream")


def test_u02_frame_codes_used_by_the_slice_are_registered() -> None:
    """**U02 §9**：新代码里出现的**帧**错误码都在 07 §1.3；`ADAPTER_UNAVAILABLE` 是 run 码。"""
    from postel_studio.api import errors as api_errors

    # `ADAPTER_UNAVAILABLE` **在**帧码表里（07 §1.3 早已登记，用于 "git/agent 不可用"），
    # 但 run 终态的 provider_* 一组**不在** —— 那才是 RUN_ERROR_TEXT 存在的理由。
    assert "ADAPTER_UNAVAILABLE" in api_errors.ERROR_TEXT
    assert "provider_network" not in api_errors.ERROR_TEXT
    assert errors.ERROR_TEXT["RUN_BUSY"].strip()  # 页面用它写"还有一回合在跑"
    assert "INVALID_PARAMS" in errors.ERROR_TEXT
    assert frame_error_code({"error": {"code": "RUN_BUSY"}}) == "RUN_BUSY"
