"""U03 · 提及 → marker、排队规则、重试。

三类断言，别混为一谈（06-pitfalls T9，与 `test_u02_chat.py` 同一条纪律）：

1. **页面文本契约**：输入条/候选面板/排队 chip/重试控件的 id、类名、文案与关键规则存在。
   它证明「意图在页面上」，不证明浏览器行为——那一层由 `tools/acceptance/u03_mentions.mjs`
   （真 Chrome + 真内核）与 `tools/acceptance/u03_markers.mjs`（marker 字节）证明。
2. **编码契约（Python 侧）**：`markers.serialize` 对同一条提及产生的字节与规格 §2 D1 逐字符
   相同，且**没有 `@`**。这是页面 JS 序列化器镜像的那份契约；页面产出的字节由浏览器脚本与
   这里写死的同一串字面量对照，所以两边不可能各说各话。
3. **真帧 round-trip**：把**写死的期望字节**通过真内核的 `thread.send` 发出去，读回
   `state.db` 里落库的正文，再用 `markers.parse_body` 还原；断言三者（发送的字节 / 落库的
   字节 / 解析出来的分段）完全一致。不是「假设序列化器是对的」，而是走完一整圈。

规格：[`docs/design/issues/U03-mentions.md`](../../docs/design/issues/U03-mentions.md)。
清单：[`docs/design/22-ui-parity-checklist.md`](../../docs/design/22-ui-parity-checklist.md) §8。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import websockets

from postel_studio.api import errors
from postel_studio.api.protocol_store import ProtocolStore
from postel_studio.domain.protocol import MENTIONS_MAX
from postel_studio.markers import (
    CodeSegment,
    MentionPart,
    MentionSegment,
    MessageDoc,
    TextPart,
    parse_body,
    serialize,
)
from postel_studio.web import assets

from .gateway_util import decode_frame, frame_error_code, frame_result

#: 一个合法的 26 位 Crockford ULID（测试里当 Bot id 的 ULID 部分用）。
ULID = "01J8Z3K4M5N6P7Q8R9S0T1V2W3"
BOT_ID = f"bot_{ULID}"

#: **规格 §2 D1 的期望字节**：可见的纯名字 + 不可见的 marker，没有 `@`。
EXPECTED_BODY = f"请 Reviewer<postel-m-{ULID}> 看一下这个提交。"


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
    start = page.index("<script>") + len("<script>")
    end = page.index("</script>", start)
    return page[start:end]


def _data(frame: dict[str, object]) -> dict[str, Any]:
    payload = frame_result(frame)["data"]
    assert isinstance(payload, dict), payload
    return payload


# ---------------------------------------------------------------------------
# 1. 编码契约（Python 侧；页面的 JS 序列化器镜像同一份字节）
# ---------------------------------------------------------------------------


def test_serializer_matches_the_documented_bytes() -> None:
    """**U03-S03 / 规格 D1**：一条提及 = 可见名字 + `<postel-m-ULID>`，逐字节相等且无 `@`。"""
    body = serialize(
        MessageDoc(
            parts=(TextPart("请 "), MentionPart(ULID, "Reviewer"), TextPart(" 看一下这个提交。"))
        )
    )
    assert body == EXPECTED_BODY
    assert "@" not in body
    # 期望值本身就是写死的字面量（不是用被测代码算出来的）
    assert EXPECTED_BODY == "请 Reviewer<postel-m-01J8Z3K4M5N6P7Q8R9S0T1V2W3> 看一下这个提交。"


def test_serializer_refuses_a_mention_glued_to_text() -> None:
    """**规格 D6 / G05 §9.3**：紧贴文字的提及会让解析出来的可见名字变成 `请Reviewer`，所以
    序列化器（以及页面的 `serializeDraft`）在名字前补一个空格；这里盯的是"不补就不许发"。"""
    with pytest.raises(ValueError, match=r"glued to plain text|does not round-trip"):
        serialize(MessageDoc(parts=(TextPart("请"), MentionPart(ULID, "Reviewer"))))


def test_parser_reconstructs_the_visible_name_and_the_marker_position() -> None:
    """**U03-S03 的另一半**：解析回同一个可见名字，marker 位置精确（可见名字之后立刻开始）。"""
    parsed = parse_body(EXPECTED_BODY, honoured=True)
    assert [type(segment).__name__ for segment in parsed.segments] == [
        "TextSegment",
        "MentionSegment",
        "TextSegment",
    ]
    mention = parsed.segments[1]
    assert isinstance(mention, MentionSegment)
    assert mention.bot_id == ULID
    assert mention.visible_name == "Reviewer"
    assert mention.marker == f"<postel-m-{ULID}>"
    assert mention.marker_start == len("请 Reviewer")
    assert mention.marker_end == mention.marker_start + len(mention.marker)
    assert parsed.visible_text() == "请 Reviewer 看一下这个提交。"


def test_a_marker_inside_a_fenced_code_block_is_literal() -> None:
    """**U03-S05 / 规格 D7**：围栏里的 marker 不是提及，正文一个字都不动。"""
    body = f"看这段：\n```\nReviewer<postel-m-{ULID}>\n```\n就这样。"
    parsed = parse_body(body, honoured=True)
    mentions = [part for part in parsed.segments if isinstance(part, MentionSegment)]
    assert mentions == []
    code_segments = [part for part in parsed.segments if isinstance(part, CodeSegment)]
    assert len(code_segments) == 1 and code_segments[0].fenced is True
    assert f"<postel-m-{ULID}>" in code_segments[0].text
    assert parsed.visible_text() == body  # 围栏与 marker 都是字面量


# ---------------------------------------------------------------------------
# 2. 真帧 round-trip（真内核 + 真 WS + 真 state.db）
# ---------------------------------------------------------------------------


def _call(ws: Any, rid: str, method: str, params: dict[str, object]) -> dict[str, object]:
    """One synchronous-looking request/response pair (the response frame)."""

    async def scenario() -> dict[str, object]:
        await ws.send(json.dumps({"type": "req", "id": rid, "method": method, "params": params}))
        while True:
            frame = decode_frame(await ws.recv())
            if frame.get("type") == "res" and frame.get("id") == rid:
                return frame

    return asyncio.run(scenario())


async def _round_trip_async(kernel: Any, body: str, mention_ids: list[str]) -> dict[str, Any]:
    """Create a Bot + thread over the real frame, `thread.send` the given bytes, read it back."""
    ticket, ws_path = kernel.fetch_page()
    async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:

        async def call(rid: str, method: str, params: dict[str, object]) -> dict[str, object]:
            await ws.send(
                json.dumps({"type": "req", "id": rid, "method": method, "params": params})
            )
            while True:
                frame = decode_frame(await ws.recv())
                if frame.get("type") == "res" and frame.get("id") == rid:
                    return frame

        created = await call("b1", "bot.create", {"name": "builder"})
        bot_id = _data(created)["botId"]
        thread = await call("t1", "thread.create", {"kind": "bot", "botId": bot_id})
        thread_id = _data(thread)["threadId"]
        sent = await call(
            "s1",
            "thread.send",
            {"threadId": thread_id, "body": body, "mentions": mention_ids},
        )
        messages = await call("m1", "thread.messages", {"threadId": thread_id, "limit": 100})
    return {
        "botId": bot_id,
        "threadId": thread_id,
        "sent": sent,
        "stored": _data(messages)["messages"],
    }


def test_a_mention_round_trips_through_the_real_kernel_frame(state_home: Path) -> None:
    """**U03-S03 / 任务书要求 2**：页面产出的字节 → `thread.send` → 落库 → `markers.parse`。

    `thread.send` 一落库就返回消息行（run 之后才执行），所以这里不需要 provider：**字节已经
    在 `state.db` 里了**。这条不假设序列化器正确——它把写死的 `EXPECTED_BODY` 发进去，
    再从**存储**里读回来（`thread.messages` 的载荷就是 D04 的落库读面）。
    """
    from tests.gateway_util import in_process_kernel

    with in_process_kernel("/gateway/u03") as kernel:
        result = asyncio.run(_round_trip_async(kernel, EXPECTED_BODY, [BOT_ID]))

    # 0) 序列化器对同一文档产出的字节，就是上面那条写死的串（页面的 JS 序列化器镜像它）。
    #    这一行同时是反向注入 U03 #2 的目标：marker 被吞掉时它先红。
    assert (
        serialize(
            MessageDoc(
                parts=(
                    TextPart("请 "),
                    MentionPart(ULID, "Reviewer"),
                    TextPart(" 看一下这个提交。"),
                )
            )
        )
        == EXPECTED_BODY
    )
    sent = result["sent"]
    assert sent.get("ok") is True, sent
    assert result["stored"], result["stored"]
    stored = result["stored"][-1]
    assert stored["role"] == "user"
    # 1) 落库的正文逐字节等于页面/序列化器产出的正文
    assert stored["body"] == EXPECTED_BODY
    # 2) `mentions` 是 id 列表，落进 content_json（07 §4.14.1）
    assert stored["content"] == {"mentions": [BOT_ID]}
    # 3) `markers.parse` 从**落库的字节**里还原出同一个提及
    parsed = parse_body(stored["body"], honoured=True)
    mentions = [part for part in parsed.segments if isinstance(part, MentionSegment)]
    assert len(mentions) == 1
    assert mentions[0].bot_id == ULID
    assert mentions[0].visible_name == "Reviewer"
    assert parsed.visible_text() == "请 Reviewer 看一下这个提交。"
    assert "@" not in stored["body"]

    # 4) 同一份字节在磁盘上也是这一串（不走帧的旁路读：真的落库了）
    db = ProtocolStore(state_home / "state.db")
    try:
        rows, _ = db.list_messages_before(str(result["threadId"]), before_seq=None, limit=100)
    finally:
        db.close()
    on_disk = [row for row in rows if row.message_id == str(stored["messageId"])]
    assert len(on_disk) == 1
    assert on_disk[0].body == EXPECTED_BODY


def test_a_ten_mention_body_round_trips_through_the_real_frame(state_home: Path) -> None:
    """**边界 B2/B12**：10 个提及（协议上限）走真帧：字节、顺序、id 列表都完整。"""
    from tests.gateway_util import in_process_kernel

    ids = [f"bot_{ULID[:-2]}{index:02d}" for index in range(10)]
    # 期望字节同样写死：每个名字 + marker，名字之间一个空格（序列化器的分隔规则）
    body = "会签： " + " ".join(f"Bot{index}<postel-m-{bid[4:]}>" for index, bid in enumerate(ids))

    with in_process_kernel("/gateway/u03") as kernel:
        result = asyncio.run(_round_trip_async(kernel, body, ids))

    assert result["sent"].get("ok") is True, result["sent"]
    stored = result["stored"][-1]
    assert stored["body"] == body
    assert stored["content"] == {"mentions": ids}
    parsed = parse_body(stored["body"], honoured=True)
    mentions = [part for part in parsed.segments if isinstance(part, MentionSegment)]
    assert [part.bot_id for part in mentions] == [bid[4:] for bid in ids]
    assert [part.visible_name for part in mentions] == [f"Bot{index}" for index in range(10)]
    assert len(mentions) == MENTIONS_MAX == 10


def test_the_eleventh_mention_is_refused_by_the_cap(state_home: Path) -> None:
    """**07 §4.14 caps**：11 个 id 是 `INVALID_PARAMS`（服务端不截断、不静默丢）。"""
    from tests.gateway_util import in_process_kernel

    ids = [f"bot_{ULID[:-2]}{index:02d}" for index in range(11)]
    body = " ".join(f"Bot{index}<postel-m-{bid[4:]}>" for index, bid in enumerate(ids))

    with in_process_kernel("/gateway/u03") as kernel:
        ticket, ws_path = kernel.fetch_page()

        async def scenario() -> dict[str, Any]:
            async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:

                async def call(
                    rid: str, method: str, params: dict[str, object]
                ) -> dict[str, object]:
                    await ws.send(
                        json.dumps({"type": "req", "id": rid, "method": method, "params": params})
                    )
                    while True:
                        frame = decode_frame(await ws.recv())
                        if frame.get("type") == "res" and frame.get("id") == rid:
                            return frame

                created = await call("b1", "bot.create", {"name": "builder"})
                thread = await call(
                    "t1", "thread.create", {"kind": "bot", "botId": _data(created)["botId"]}
                )
                thread_id = str(_data(thread)["threadId"])
                refused = await call(
                    "s1",
                    "thread.send",
                    {"threadId": thread_id, "body": body, "mentions": ids},
                )
                return {"refused": refused, "threadId": thread_id}

        outcome = asyncio.run(scenario())

    refused = outcome["refused"]
    assert refused.get("ok") is False, refused
    assert frame_error_code(refused) == "INVALID_PARAMS"
    # 一句都没落库（拒绝发生在插入之前：没有半条消息，也没有截断成 10 个）
    db = ProtocolStore(state_home / "state.db")
    try:
        rows, _ = db.list_messages_before(outcome["threadId"], before_seq=None, limit=10)
    finally:
        db.close()
    assert rows == []


# ---------------------------------------------------------------------------
# 3. 页面契约（文本断言；浏览器行为由 u03_mentions.mjs 证明）
# ---------------------------------------------------------------------------


def test_page_has_mention_composer_markup_on_all_three_surfaces() -> None:
    """**U03-S01/S02**：三个表面都有 chip 行与候选面板，且 composer 仍是 U02 的 textarea。"""
    page = _page()
    for fragment in (
        '<div class="rkb-mentions" id="rkc-mentions" aria-label="已提及的 Bot" hidden>',
        '<div class="rkb-pick" id="rkc-pick" role="listbox" aria-label="提及 Bot" hidden>',
        '<div class="rkb-mentions" id="grp-mentions"',
        '<div class="rkb-pick" id="grp-pick"',
        '<div class="rkb-mentions" id="rp-mentions"',
        '<div class="rkb-pick" id="rp-pick"',
        '<textarea class="rkb-input" id="rkc-input" rows="1"',
        ".rkb-mention { display: inline-flex; align-items: center; gap: 6px; height: 26px;",
        ".rkb-pick { position: absolute; left: 20px; bottom: calc(100% + 4px); width: 320px;",
        ".rkb-mchip { display: inline-flex; align-items: baseline; gap: 1px; padding: 0 7px;",
    ):
        assert fragment in page, fragment
    # 候选面板沿用 `+` 菜单的语言（同一个 radius / 阴影 / 入场动画），不是第二套 popover
    assert "box-shadow: 0 16px 40px rgb(0 0 0 / 22%); padding: 8px;" in page
    assert "animation: popIn .16s cubic-bezier(.2,.8,.2,1) both;" in page


def test_page_serializes_visible_name_plus_marker_and_never_an_at_sign() -> None:
    """**U03-S03 / D1/D6**：序列化只拼「名字 + `<postel-m-ULID>`」；`@` 不在序列化代码里。"""
    js = _js(_page())
    assert "var MENTIONS_MAX = 10;" in js
    # marker 的构造只有这一处，且 ULID 来自 `bot_` 前缀的 id
    assert "if (!/^bot_[0-9A-HJKMNP-TV-Z]{26}$/.test(value)) { return null; }" in js
    assert 'return ulid === null ? "" : "<postel-m-" + ulid + ">";' in js
    serialize_fn = js[js.index("function serializeDraft(text, mentions) {") :]
    serialize_fn = serialize_fn[: serialize_fn.index("\n  }\n") + 4]
    assert 'out += piece + String(ordered[i].name || "") + marker;' in serialize_fn
    # 「绝不发 @」的可执行保证：插入时把 `@query` 整段从正文里删掉
    assert "surface.input.value = value.slice(0, Number(at)) + value.slice(end);" in js
    # 序列化函数的落点里不出现 `@`（chip 的显示 @ 是 `textContent = "@"`，不在序列化路径上）
    assert '"@"' not in serialize_fn
    assert "'@'" not in serialize_fn


def test_page_picker_scope_excludes_tombstones_and_disables_legacy_ids() -> None:
    """**U03-S01 / D4**：候选来自当前会话作用域；历史 id 列出但禁用并写明原因。"""
    js = _js(_page())
    assert "function mentionCandidates(surface) {" in js
    assert 'if (surface.kind === "group") {' in js
    assert "repoBots(surface.targetId)" in js
    assert "railBots[i].folderId" in js
    assert "历史 Bot（id 不是 ULID），marker 无法编码" in _page()
    # 墓碑不进候选：候选只从 railBots / memberIds 取（`bot.list` 已经排除墓碑）
    candidates = js[js.index("function mentionCandidates(surface) {") :]
    candidates = candidates[: candidates.index("function mentionCandidateRows")]
    assert "deletedAt" not in candidates


def test_page_mention_cap_is_honest_and_keyboard_matches_the_spec() -> None:
    """**U03-S01 / D5**：10 个上限有诚实提示；↑/↓ + Enter/Tab 插入，Esc 只关面板。"""
    page = _page()
    js = _js(page)
    assert "一条消息最多提及 10 个 Bot（07 §4.14 的上限）；这一条没有加进去。" in page
    assert "if (surface.mentions.length >= MENTIONS_MAX) {" in js
    assert 'ev.key === "ArrowDown"' in js and 'ev.key === "ArrowUp"' in js
    assert 'ev.key === "Enter" || ev.key === "Tab"' in js
    assert 'ev.key === "Escape" && open' in js
    # chip 是一个整 token：空输入框里退格删掉最后一个 chip
    assert 'ev.key === "Backspace" && !surface.input.value && surface.mentions.length' in js
    assert "surface.mentions.pop();" in js


def test_page_queue_rule_is_visible_and_never_a_silent_drop() -> None:
    """**U03-S11 / D8**：回合中发送进队列、chip 带位置、停止后保留、失败放回队头。"""
    page = _page()
    js = _js(page)
    assert "function enqueueDraft(surface, text, mentions, body) {" in js
    assert "if (surface.running) { enqueueDraft(surface, text, mentions, body); return; }" in js
    assert "var MENTION_UI = {" in js
    assert "排队中 · 第 " in page and "已保留 · 点发送继续：" in page
    assert "没有发出去，已放回排队：" in page
    assert ".rkb-queue { display: flex; align-items: center; gap: 8px;" in page
    # 终态规则：cancelled 保留，其余终态发队头（不静默丢）
    assert 'if (state === "cancelled") { markQueueHeld(surface); }' in js
    assert "else { flushQueue(surface); }" in js


def test_page_retry_uses_the_failed_run_id_and_never_rewrites_the_row() -> None:
    """**U03-S12 / D9**：失败卡片带重试控件 → `run.retry{runId}`；失败那一行不动。"""
    page = _page()
    js = _js(page)
    assert 'class="rkb-pillbtn rkb-retry"' not in page  # 用 createElement 建（零 HTML 注入）
    assert 'retry.className = "rkb-pillbtn rkb-retry";' in js
    assert 'request("run.retry", { runId: runId }' in js
    assert "surface.failedRunId = data.runId ? String(data.runId) : null;" in js
    # 重试不改写失败消息：没有对失败消息节点做 textContent 清空/替换的路径
    retry_fn = js[js.index("function retryRun(surface, runId, button) {") :]
    retry_fn = retry_fn[: retry_fn.index("\n  }\n") + 4]
    assert "messageId" not in retry_fn
    assert "appendBody" not in retry_fn


def test_page_renders_the_server_marker_model_and_has_no_grammar_of_its_own() -> None:
    """**U03-S05/S08/S09 → U08 D1/D3**：页面不再解析 marker，它渲染服务端模型。

    U03 当年在这里锁的是"JS 镜像与 `markers.tokens.MARKER_RE` 逐字符相同"。U08 把那份镜像
    删掉了（第二份语法一定会漂移，见 codemap T100），所以这条契约翻过来了：**页面里不该再
    有 marker 文法**，三态与文案仍然在页面（doc 14 §5.2 的 chip 行为没有变）。
    """
    from postel_studio.markers.tokens import MARKER_RE

    page = _page()
    js = _js(page)
    # 1) 没有第二份文法：`MARKER_RE` 的字符类不再出现在页面里
    assert "MENTION_TOKEN_RE" not in js and "parseBodyParts" not in js
    assert MARKER_RE.pattern not in js
    # `bot_<ULID>` 的 id 形状仍然在页面里 —— 那是**写**路径（`mentionUlidOf`），不是 marker 文法
    assert "!/^bot_[0-9A-HJKMNP-TV-Z]{26}$/.test(value)" in js
    # 2) 代码不透明改由服务端保证：页面只按 `parts` 建节点，没有围栏扫描器
    # U17 added an options argument (markdown for assistant text only); the contract is that the
    # page renders the server's parts model and invents no grammar of its own.
    assert "function renderBodyModel(host, model, raw, options) {" in js
    for gone in (
        "function matchFenceAt(",
        "function inlineCodeEnd(",
        "function fencedBlockEnd(",
        "function parseBodyParts(",
    ):
        assert gone not in js, f"{gone} 是 U03 的 JS 镜像残留；分段只由服务端给（U08 D1）"
    # 3) 三态渲染与 doc 14 §5.2 的文案（行为未变，来源变成了模型里的 `state`）
    assert "chip.dataset.state = state;" in js
    assert 'if (state === "deleted") {' in js
    assert 'if (state !== "active" || part.actionable !== true) {' in js
    assert "这个 Bot 已删除：历史里的提及保留，不能再派活" in page
    assert "未知 Bot：这条提及的目标不在这台机器上" in page
    assert (
        'nm.textContent = String(part.name === undefined || part.name === null ? "" : part.name);'
        in js
    )
    # 4) 身份来自载荷（含墓碑），页面不再自己 `bot.get`：一页一次的身份批解析在服务端
    #    （doc 14 §5.4 / U08 D2）。唯一的 `bot.get` 是「打开一个不在名册里的 Bot」那条路。
    assert 'request("bot.get", { botId: id }' in js  # refreshTombstone：只为人打开的页面
    chip_fn = js[js.index("function mentionChipFor(part) {") :]
    chip_fn = chip_fn[: chip_fn.index("\n  }\n") + 4]
    assert "bot.get" not in chip_fn and "mentionBotFor" not in chip_fn


def test_page_uses_one_chip_system_and_no_html_injection() -> None:
    """**§17 Q10 / U02 D11**：复用 pill/tag 语言，页面仍然零 `innerHTML`。"""
    page = _page()
    assert "innerHTML" not in page
    assert ".rkb-mchip { display: inline-flex; align-items: baseline;" in page
    assert "border: 1px solid currentColor;" in page  # `.rkb-tag` 的语言
    assert "border-radius: 999px;" in page
