"""U29 · streaming replies and click-to-load network images (issue #167).

Spec: `docs/design/issues/U29-chat-prefs.md`.

What this file owns (pure Python + node-evaluated real JS; **no browser**):

1. `chatPreferences` grew from two keys to four (`streamReplies`, `autoLoadImages`), with the
   documented defaults, a strict write path and a fail-soft read path that still accepts a 0.5.0
   two-key object; the four keys round-trip through a store restart and a real `settings.set`.
2. The served `<html>` carries `data-chat-stream` / `data-chat-images` before first paint; the two
   old `M5` switches are real, enabled, wired controls and the chat card has no `M5` tag left.
3. Streaming off: `onAssistantDelta` paints nothing (no node, no text, no frame); the complete
   message appears once when `thread.message.done` renders it, and `lastSeq` advances. Streaming
   on: the real `onAssistantDelta` / `flushStreamDeltas` / `finishAssistant` functions still paint
   deltas and finish with the server's full body. The JS is the **actual** functions extracted
   from `web.assets.chat.SCRIPT`, run against a tiny fake DOM in node (same technique as U24).
4. Image policy: `u29SafeImageUrl` accepts only literal `https://` URLs with public hosts; the
   adversarial corpus (schemes, userinfo, backslashes/controls, local/intranet names, private /
   loopback / link-local / CGNAT / reserved IPv4 in decimal/hex/octal/integer spellings, IPv6
   loopback/ULA/link-local/IPv4-mapped/6to4/NAT64/documentation) yields `null`.
5. The Markdown renderer (`u04RenderMarkdown` / `appendInline`, the one renderer chat and README
   share): images become `.rkb-img` placeholders — `off` by default (never an `<img>`), `ready` as
   a button when the switch is on, one click creates exactly one normalised image request, `load`
   replaces the button with an `<img referrerpolicy="no-referrer">`, `error` shows the failed
   placeholder. Alt text is text only, images inside code stay literal, links are unchanged.

The browser layer (real Chrome + real kernel + real SSE provider) is **not** pretended here: it is
`tools/acceptance/u29_chat_prefs.mjs` (+ the U07-S19 block in `tools/acceptance/u07_settings.mjs`).
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import websockets

from postel_studio.api import errors
from postel_studio.api.protocol_store import SettingsStore
from postel_studio.domain.protocol import (
    CHAT_PREFERENCE_KEYS,
    DEFAULT_CHAT_PREFERENCES,
    ProtocolError,
    Settings,
    merge_settings,
    settings_from_mapping,
)
from postel_studio.web import assets
from postel_studio.web.assets import chat, repo

from .gateway_util import decode_frame, frame_error_code, in_process_kernel

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH; evaluating the page's real JS needs node >= 18")
    return node


def _function_body(source: str, name: str) -> str:
    match = re.search(rf"\n  function {re.escape(name)}\([^)]*\) \{{.*?\n  \}}\n", source, re.S)
    assert match is not None, f"page has no function {name}"
    return match.group(0)


def _var(source: str, name: str) -> str:
    match = re.search(rf"\n  var {re.escape(name)} = [^\n]*\n", source)
    assert match is not None, f"page has no var {name}"
    return match.group(0)


def _js_run(body: str, tail: str) -> Any:
    result = subprocess.run(
        [_node(), "-e", body + "\n" + tail],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def _page(**kwargs: Any) -> str:
    return assets.render_index(
        version="0.5.0",
        api_version="1",
        state_root="/tmp/state",
        handshake_ticket="t" * 64,
        ws_path="/gateway/x",
        error_text=errors.ERROR_TEXT,
        unknown_code_text=errors.UNKNOWN_CODE_TEXT,
        now=1_700_000_000,
        **kwargs,
    )


def _script(page: str) -> str:
    start = page.index("<script>") + len("<script>")
    end = page.index("</script>", start)
    return page[start:end]


FOUR = {
    "enterToSend": True,
    "showToolActivity": True,
    "streamReplies": True,
    "autoLoadImages": False,
}

# ---------------------------------------------------------------------------
# 1 · settings contract: four keys, defaults, strict write, fail-soft read
# ---------------------------------------------------------------------------


def test_chat_preference_defaults_are_four_keys_with_images_off() -> None:
    """**Reverse injection U29 #4 target** / D1: four keys, images off by default."""
    assert tuple(CHAT_PREFERENCE_KEYS) == (
        "enterToSend",
        "showToolActivity",
        "streamReplies",
        "autoLoadImages",
    )
    assert dict(DEFAULT_CHAT_PREFERENCES) == FOUR
    payload = Settings().to_payload()
    assert payload["chatPreferences"] == FOUR
    assert set(payload["chatPreferences"]) == set(CHAT_PREFERENCE_KEYS)
    assert Settings().chat_stream_replies is True
    assert Settings().chat_auto_load_images is False


def test_four_chat_preferences_round_trip_and_survive_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    store.write(Settings(default_provider="keep-me"))
    chosen = {
        "enterToSend": True,
        "showToolActivity": False,
        "streamReplies": False,
        "autoLoadImages": True,
    }
    merged = merge_settings(store.read(), {"chatPreferences": chosen})
    store.write(merged)

    restarted = SettingsStore(path).read()
    assert restarted.chat_enter_to_send is True
    assert restarted.chat_show_tool_activity is False
    assert restarted.chat_stream_replies is False
    assert restarted.chat_auto_load_images is True
    # One nested object on disk, all four keys, booleans only.
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["chatPreferences"] == chosen
    assert payload["defaultProvider"] == "keep-me"


@pytest.mark.parametrize(
    ("bad", "fragment"),
    [
        # the two-key 0.5.0 object is refused on the **write** path (the page always sends four)
        ({"enterToSend": True, "showToolActivity": True}, "四个键"),
        # three of four (missing autoLoadImages)
        (
            {"enterToSend": True, "showToolActivity": True, "streamReplies": False},
            "四个键",
        ),
        # extra key
        (
            {
                "enterToSend": True,
                "showToolActivity": True,
                "streamReplies": True,
                "autoLoadImages": False,
                "extra": 1,
            },
            "四个键",
        ),
        # non-boolean values: strings, ints, null
        (
            {
                "enterToSend": True,
                "showToolActivity": True,
                "streamReplies": "no",
                "autoLoadImages": False,
            },
            "布尔",
        ),
        (
            {
                "enterToSend": True,
                "showToolActivity": True,
                "streamReplies": True,
                "autoLoadImages": 1,
            },
            "布尔",
        ),
        (
            {
                "enterToSend": True,
                "showToolActivity": True,
                "streamReplies": True,
                "autoLoadImages": None,
            },
            "布尔",
        ),
        (True, "对象"),
    ],
)
def test_bad_chat_preferences_are_refused_and_nothing_is_written(
    tmp_path: Path, bad: object, fragment: str
) -> None:
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    store.write(Settings(default_provider="keep-me"))
    before = path.read_bytes()
    with pytest.raises(ProtocolError) as excinfo:
        merge_settings(store.read(), {"chatPreferences": bad})
    assert excinfo.value.code == "INVALID_PARAMS"
    assert fragment in excinfo.value.message, excinfo.value.message
    assert path.read_bytes() == before


def test_read_path_is_fail_soft_and_accepts_the_old_two_key_object() -> None:
    """A 0.5.0 settings.json (two-key chatPreferences) still reads; bad fields degrade alone."""
    old = settings_from_mapping(
        {"chatPreferences": {"enterToSend": False, "showToolActivity": False}}
    )
    assert old.chat_enter_to_send is False
    assert old.chat_show_tool_activity is False
    assert old.chat_stream_replies is True
    assert old.chat_auto_load_images is False
    # per-field fail-soft: a string / int is not a boolean and falls back to its own default
    bad = settings_from_mapping(
        {
            "chatPreferences": {
                "enterToSend": False,
                "showToolActivity": True,
                "streamReplies": "no",
                "autoLoadImages": 1,
            }
        }
    )
    assert bad.chat_enter_to_send is False
    assert bad.chat_show_tool_activity is True
    assert bad.chat_stream_replies is True
    assert bad.chat_auto_load_images is False
    # a full four-key write after reading the old object persists all four
    merged = merge_settings(old, {"chatPreferences": dict(DEFAULT_CHAT_PREFERENCES)})
    assert merged.chat_stream_replies is True
    assert merged.chat_auto_load_images is False


def test_chat_preferences_round_trip_over_the_real_frame() -> None:
    """The real `settings.set` / `settings.get` frames carry the four-key object."""

    async def scenario() -> dict[str, Any]:
        with in_process_kernel("/gateway/u29") as kernel:
            ticket, ws_path = kernel.fetch_page()
            async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
                await ws.send(
                    json.dumps(
                        {
                            "type": "req",
                            "id": "set",
                            "method": "settings.set",
                            "params": {
                                "chatPreferences": {
                                    "enterToSend": True,
                                    "showToolActivity": True,
                                    "streamReplies": False,
                                    "autoLoadImages": True,
                                }
                            },
                        }
                    )
                )
                set_res: dict[str, Any] | None = None
                while set_res is None:
                    frame = decode_frame(await ws.recv())
                    if frame.get("type") == "res" and frame.get("id") == "set":
                        set_res = frame
                await ws.send(
                    json.dumps({"type": "req", "id": "get", "method": "settings.get", "params": {}})
                )
                get_res: dict[str, Any] | None = None
                while get_res is None:
                    frame = decode_frame(await ws.recv())
                    if frame.get("type") == "res" and frame.get("id") == "get":
                        get_res = frame
                await ws.send(
                    json.dumps(
                        {
                            "type": "req",
                            "id": "bad",
                            "method": "settings.set",
                            "params": {
                                "chatPreferences": {"enterToSend": True, "showToolActivity": True}
                            },
                        }
                    )
                )
                bad_res: dict[str, Any] | None = None
                while bad_res is None:
                    frame = decode_frame(await ws.recv())
                    if frame.get("type") == "res" and frame.get("id") == "bad":
                        bad_res = frame
                return {"set": set_res, "get": get_res, "bad": bad_res}

    result = asyncio.run(scenario())
    saved = result["set"]["result"]["data"]["chatPreferences"]
    assert saved == {
        "enterToSend": True,
        "showToolActivity": True,
        "streamReplies": False,
        "autoLoadImages": True,
    }
    got = result["get"]["result"]["data"]["chatPreferences"]
    assert got == saved
    assert frame_error_code(result["bad"]) == "INVALID_PARAMS"


# ---------------------------------------------------------------------------
# 2 · page: first-paint attributes + the two switches are real controls
# ---------------------------------------------------------------------------


def test_served_root_carries_chat_stream_and_images_attributes() -> None:
    page = _page(stream_replies=False, auto_load_images=True)
    root = re.search(r"<html\b[^>]*>", page)
    assert root is not None
    root_tag = root.group(0)
    assert 'data-chat-stream="off"' in root_tag
    assert 'data-chat-images="on"' in root_tag
    # first paint: the root element precedes every script
    assert root.start() < page.index("<script")
    # defaults: streaming on, images off
    default_root = re.search(r"<html\b[^>]*>", _page())
    assert default_root is not None
    assert 'data-chat-stream="on"' in default_root.group(0)
    assert 'data-chat-images="off"' in default_root.group(0)
    attrs = assets.ui_prefs_attrs("comfortable", "Asia/Shanghai", "zh-CN")
    assert 'data-chat-stream="on"' in attrs
    assert 'data-chat-images="off"' in attrs
    attrs_off = assets.ui_prefs_attrs(
        "comfortable", "Asia/Shanghai", "zh-CN", stream_replies=False, auto_load_images=True
    )
    assert 'data-chat-stream="off"' in attrs_off
    assert 'data-chat-images="on"' in attrs_off


def test_chat_card_has_two_real_switches_and_no_m5_left() -> None:
    page = _page()
    markup = page[page.index('data-stpane="general"') : page.index('data-stpane="model"')]
    card = markup[markup.index(">聊天<") : markup.index(">安全<")]
    for control_id in ("st-stream-replies", "st-auto-load-images"):
        assert re.search(rf'<input[^>]*id="{control_id}"[^>]*data-wired="settings"[^>]*>', card), (
            control_id
        )
    assert re.search(r'id="st-stream-replies"[^>]*checked', card)
    assert not re.search(r'id="st-auto-load-images"[^>]*checked', card)
    assert "st-tag m5" not in card
    assert "流式回复要改会话层的缓冲策略" not in page
    assert "会话目前不渲染网络图片" not in page
    # the switches explain the real behaviour (not the old "no consumer" titles)
    assert "关掉后回答在收完后一次出现" in card
    assert "先显示域名，点击才加载" in card

    js = _script(page)
    for snippet in (
        'stStreamReplies.addEventListener("change", function () {',
        'stAutoLoadImages.addEventListener("change", function () {',
        'toggleChatPreference("streamReplies", stStreamReplies.checked);',
        'toggleChatPreference("autoLoadImages", stAutoLoadImages.checked);',
        'document.documentElement.setAttribute("data-chat-stream", streamReplies ? "on" : "off");',
        'document.documentElement.setAttribute("data-chat-images", autoLoadImages ? "on" : "off");',
        "streamReplies: prefs.streamReplies !== false,",
        "autoLoadImages: prefs.autoLoadImages === true",
        "saveSettings({ chatPreferences: prefs }, function (ok) {",
    ):
        assert snippet in js, snippet
    # the four checkboxes share one busy gate (the two new ids are in it)
    gate = js[
        js.index("function setSettingsBusy(busy) {") : js.index("function renderSettings() {")
    ]
    assert "[stEnterToSend, stShowToolActivity, stStreamReplies, stAutoLoadImages]" in gate


def test_page_script_parses_and_keeps_the_stream_guard_in_on_assistant_delta() -> None:
    js = _script(_page())
    start = js.index("function onAssistantDelta(surface, data) {")
    head = js[start : start + 700]
    assert 'var id = String(data.messageId || "");' in head
    assert "if (!chatStreamRepliesEnabled()) { return; }" in head
    # the guard must come before any DOM work
    assert head.index("if (!chatStreamRepliesEnabled()) { return; }") < head.index(
        'document.createElement("div")'
    )
    assert "chatStreamRepliesEnabled()" in js


# ---------------------------------------------------------------------------
# 3 · URL policy: the real JS functions, node-evaluated over an adversarial corpus
# ---------------------------------------------------------------------------

ALLOWED_URLS: list[tuple[str, str]] = [
    ("https://example.com/a.png", "example.com"),
    ("HTTPS://EXAMPLE.COM/a.png", "example.com"),
    ("https://cdn.example.com:8443/a/b.png?x=1#frag", "cdn.example.com:8443"),
    ("https://example.com./a.png", "example.com"),
    ("https://8.8.8.8/a.png", "8.8.8.8"),
    ("https://[2606:4700:4700::1111]/a.png", "[2606:4700:4700::1111]"),
    ("https://xn--bcher-kva.com/a.png", "xn--bcher-kva.com"),
    ("https://img.example.com/path%20with%20space.png", "img.example.com"),
    ("https://example.com/a@b.png", "example.com"),
    ("https://172.32.0.1/a.png", "172.32.0.1"),
    ("https://100.128.0.1/a.png", "100.128.0.1"),
    ("https://198.20.0.1/a.png", "198.20.0.1"),
    ("https://223.255.255.255/a.png", "223.255.255.255"),
    ("https://[2001:4860:4860::8888]/a.png", "[2001:4860:4860::8888]"),
]

REFUSED_URLS: list[str] = [
    "",
    "   ",
    # schemes: only literal https:// is allowed
    "http://example.com/a.png",
    "data:image/png;base64,AAAA",
    "javascript:alert(1)",
    "blob:https://example.com/x",
    "file:///etc/passwd",
    "ftp://example.com/a.png",
    "//example.com/a.png",
    "https:/example.com/a.png",
    "https:example.com/a.png",
    # WHATWG special-URL backslash / control / whitespace / quote tricks
    "https:\\\\example.com\\a.png",
    "https://example.com/a\n.png",
    "https://example.com/a\t.png",
    "https://example.com/a b.png",
    'https://example.com/"x.png',
    "https://example.com/<x>.png",
    # userinfo (the classic https://trusted@evil / credentials tricks)
    "https://user:pass@example.com/a.png",
    "https://example.com@evil.com/a.png",
    "https://trusted.com@127.0.0.1/a.png",
    # local / intranet hostnames
    "https://localhost/a.png",
    "https://LOCALHOST./a.png",
    "https://foo.localhost/a.png",
    "https://printer/a.png",
    "https://intranet/a.png",
    "https://nas.local/a.png",
    "https://foo.internal/a.png",
    "https://foo.intranet/a.png",
    "https://router.lan/a.png",
    "https://box.home/a.png",
    "https://x.home.arpa/a.png",
    "https://x.arpa/a.png",
    "https://x.test/a.png",
    "https://x.invalid/a.png",
    "https://x.example/a.png",
    # IPv4: loopback / private / link-local / CGNAT / reserved / benchmark / multicast
    "https://127.0.0.1/a.png",
    "https://127.0.0.1:8443/a.png",
    "https://0.0.0.0/a.png",
    "https://10.0.0.1/a.png",
    "https://10.255.255.255/a.png",
    "https://172.16.0.1/a.png",
    "https://172.31.255.255/a.png",
    "https://192.168.1.1/a.png",
    "https://169.254.169.254/a.png",
    "https://100.64.0.1/a.png",
    "https://100.127.255.255/a.png",
    "https://192.0.0.1/a.png",
    "https://192.0.2.1/a.png",
    "https://198.18.0.1/a.png",
    "https://198.19.255.255/a.png",
    "https://198.51.100.1/a.png",
    "https://203.0.113.1/a.png",
    "https://224.0.0.1/a.png",
    "https://240.0.0.1/a.png",
    "https://255.255.255.255/a.png",
    # IPv4 spellings the WHATWG parser normalises (integer / hex / octal / short forms)
    "https://2130706433/a.png",
    "https://0x7f000001/a.png",
    "https://0x7f.0.0.1/a.png",
    "https://0177.0.0.1/a.png",
    "https://127.1/a.png",
    "https://017700000001/a.png",
    "https://%31%32%37.0.0.1/a.png",
    # IPv6: loopback / unspecified / ULA / link-local / multicast / mapped / NAT64 / docs / 6to4
    "https://[::1]/a.png",
    "https://[::]/a.png",
    "https://[fc00::1]/a.png",
    "https://[fd12:3456::1]/a.png",
    "https://[fe80::1]/a.png",
    "https://[ff02::1]/a.png",
    "https://[::ffff:127.0.0.1]/a.png",
    "https://[::ffff:7f00:1]/a.png",
    "https://[::ffff:8.8.8.8]/a.png",
    "https://[64:ff9b::7f00:1]/a.png",
    "https://[2001:db8::1]/a.png",
    "https://[2001::1]/a.png",
    "https://[2002:7f00:1::1]/a.png",
]


def _url_harness() -> str:
    return "\n".join(
        [
            "var window = globalThis;",
            "var U29_IPV4_RE = null;",  # replaced by the real declaration below (var hoisting)
            _var(repo.SCRIPT, "U29_IPV4_RE"),
            _function_body(repo.SCRIPT, "u29Ipv4IsPublic"),
            _function_body(repo.SCRIPT, "u29Ipv6Groups"),
            _function_body(repo.SCRIPT, "u29Ipv6IsPublic"),
            _function_body(repo.SCRIPT, "u29ImageHostIsPublic"),
            _function_body(repo.SCRIPT, "u29SafeImageUrl"),
        ]
    )


def test_image_urls_that_are_not_public_https_are_refused() -> None:
    """**Reverse injection U29 #2 / #3 target** / D5: allowlist https + public host only."""
    urls = [u for u, _ in ALLOWED_URLS] + REFUSED_URLS
    got = _js_run(
        _url_harness(),
        "const urls = " + json.dumps(urls) + ";"
        "console.log(JSON.stringify(urls.map((u) => u29SafeImageUrl(u))));",
    )
    allowed_results = got[: len(ALLOWED_URLS)]
    refused_results = got[len(ALLOWED_URLS) :]
    for (raw, host), info in zip(ALLOWED_URLS, allowed_results, strict=True):
        assert info is not None, raw
        assert info["host"] == host, (raw, info)
        assert info["href"].startswith("https://"), raw
    for raw, info in zip(REFUSED_URLS, refused_results, strict=True):
        assert info is None, (raw, info)
    # the returned href is the parser's normalised URL, not the raw Markdown text
    normalised = _js_run(
        _url_harness(),
        "console.log(JSON.stringify(["
        'u29SafeImageUrl("HTTPS://EXAMPLE.COM:443/a/../b.png?q=1#f"),'
        'u29SafeImageUrl("  https://Example.com/x.png  ")'
        "]));",
    )
    assert normalised[0] == {"href": "https://example.com/b.png?q=1#f", "host": "example.com"}
    assert normalised[1] == {"href": "https://example.com/x.png", "host": "example.com"}


# ---------------------------------------------------------------------------
# 4 · fake DOM in node: the real Markdown renderer + streaming functions
# ---------------------------------------------------------------------------

FAKE_DOM = r"""
class FakeNode {
  constructor(type) {
    this.nodeType = type; this.childNodes = []; this.parentNode = null; this._listeners = {};
  }
  get firstChild() { return this.childNodes[0] || null; }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  appendChild(node) {
    if (node.parentNode) node.parentNode.removeChild(node);
    node.parentNode = this; this.childNodes.push(node);
    if (this.nodeType === 1) this._text = "";
    return node;
  }
  removeChild(node) {
    const i = this.childNodes.indexOf(node);
    if (i >= 0) { this.childNodes.splice(i, 1); node.parentNode = null; }
    return node;
  }
  replaceChild(next, old) {
    const i = this.childNodes.indexOf(old);
    if (i < 0) return old;
    if (next.parentNode) next.parentNode.removeChild(next);
    this.childNodes[i] = next; next.parentNode = this; old.parentNode = null;
    return old;
  }
  addEventListener(type, fn) { (this._listeners[type] = this._listeners[type] || []).push(fn); }
  trigger(type) {
    const ev = { type: type, target: this, preventDefault: function () {} };
    (this._listeners[type] || []).slice().forEach((fn) => fn.call(this, ev));
    return ev;
  }
  click() { if (this.disabled) return; this.trigger("click"); }
}
class FakeText extends FakeNode {
  constructor(text) { super(3); this._data = String(text); }
  get data() { return this._data; }
  set data(v) { this._data = String(v); }
  get textContent() { return this._data; }
  set textContent(v) { this._data = String(v); }
}
class FakeElement extends FakeNode {
  constructor(tag) {
    super(1); this.tagName = String(tag).toUpperCase(); this.className = ""; this.dataset = {};
    this.style = {}; this.attributes = {}; this.disabled = false; this._text = "";
    this.checked = false; this._src = ""; this.value = "";
  }
  get textContent() {
    if (this.childNodes.length) return this.childNodes.map((n) => n.textContent).join("");
    return this._text;
  }
  set textContent(v) { this.childNodes = []; this._text = String(v); }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === "class") this.className = String(value);
  }
  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attributes, name)
      ? this.attributes[name] : null;
  }
  removeAttribute(name) { delete this.attributes[name]; }
  matches(sel) {
    if (sel.startsWith(".")) return String(this.className).split(/\s+/).includes(sel.slice(1));
    return this.tagName === sel.toUpperCase();
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) {
    const out = [];
    const walk = (node) => {
      for (const c of node.childNodes) {
        if (c.nodeType === 1) { if (c.matches(sel)) out.push(c); walk(c); }
      }
    };
    walk(this);
    return out;
  }
}
const document = {
  documentElement: new FakeElement("html"),
  _images: [],
  createElement: function (tag) {
    const el = new FakeElement(tag);
    if (String(tag).toLowerCase() === "img") document._images.push(el);
    return el;
  },
  createTextNode: function (text) { return new FakeText(text); },
  querySelectorAll: function (sel) { return document.documentElement.querySelectorAll(sel); },
  querySelector: function (sel) { return document.documentElement.querySelector(sel); },
};
Object.defineProperty(FakeElement.prototype, "src", {
  get: function () { return this._src; },
  set: function (v) { this._src = String(v); },
});
"""


def _image_harness() -> str:
    parts = [
        FAKE_DOM,
        _var(repo.SCRIPT, "U29_IPV4_RE"),
        _function_body(repo.SCRIPT, "u29Ipv4IsPublic"),
        _function_body(repo.SCRIPT, "u29Ipv6Groups"),
        _function_body(repo.SCRIPT, "u29Ipv6IsPublic"),
        _function_body(repo.SCRIPT, "u29ImageHostIsPublic"),
        _function_body(repo.SCRIPT, "u29SafeImageUrl"),
        _function_body(repo.SCRIPT, "u29ImagesEnabled"),
        _function_body(repo.SCRIPT, "u29ImageNote"),
        _function_body(repo.SCRIPT, "u29ImageNode"),
        _function_body(repo.SCRIPT, "u29LoadImage"),
        _function_body(repo.SCRIPT, "u29SyncImagePlaceholders"),
        _function_body(repo.SCRIPT, "u04MakeLink"),
        _function_body(repo.SCRIPT, "renderChatMarkdown"),
        _function_body(repo.SCRIPT, "u04RenderMarkdown"),
    ]
    return "\n".join(parts)


def _render_tail() -> str:
    return r"""
function summary(box) {
  return box.querySelectorAll(".rkb-img").map((n) => ({
    tag: n.tagName, state: n.dataset.imgState, href: n.dataset.imgHref || "",
    host: n.dataset.imgHost || "", alt: n.dataset.imgAlt || "",
    text: n.textContent, note: (n.querySelector(".rkb-img-note") || {}).textContent || "",
    hostText: (n.querySelector(".rkb-img-host") || {}).textContent || "",
    altText: (n.querySelector(".rkb-img-alt") || {}).textContent || "",
    imgChildren: n.querySelectorAll("img").length,
  }));
}
function render(text) {
  const box = document.createElement("div");
  renderChatMarkdown(box, text);
  return box;
}
"""


def test_images_off_show_a_placeholder_and_never_an_img() -> None:
    """D4/D5: default off ⇒ inert `.rkb-img[data-img-state=off]`, host + alt, no `<img>`."""
    tail = (
        _render_tail()
        + r"""
document.documentElement.setAttribute("data-chat-images", "off");
const box = render("前 ![架构图](https://img.example.com/a.png) 后");
const items = summary(box);
const imgs = box.querySelectorAll("img").length;
const created = document._images.length;
const text = box.textContent;
console.log(JSON.stringify({ items: items, imgs: imgs, created: created, text: text }));
"""
    )
    out = _js_run(_image_harness(), tail)
    assert out["created"] == 0 and out["imgs"] == 0
    assert len(out["items"]) == 1
    item = out["items"][0]
    assert item["tag"] == "SPAN"
    assert item["state"] == "off"
    assert item["host"] == "img.example.com" and item["hostText"] == "img.example.com"
    assert item["altText"] == "架构图"
    assert item["note"] == "网络图片已关闭"
    assert "前 " in out["text"] and " 后" in out["text"]
    # a data: / javascript: URL is blocked even while the switch is off (and still no <img>)
    out2 = _js_run(
        _image_harness(),
        _render_tail()
        + r"""
document.documentElement.setAttribute("data-chat-images", "off");
const box = render("![x](data:image/png;base64,AAAA) ![y](javascript:alert(1))");
console.log(JSON.stringify({ items: summary(box), created: document._images.length }));
""",
    )
    assert [i["state"] for i in out2["items"]] == ["blocked", "blocked"]
    assert all(i["tag"] == "SPAN" for i in out2["items"])
    assert out2["created"] == 0


def test_images_on_show_host_and_load_only_after_a_click() -> None:
    """D4: ready placeholder → one click → one request → load replaces it with the img."""
    tail = (
        _render_tail()
        + r"""
document.documentElement.setAttribute("data-chat-images", "on");
const box = render("看 ![图](https://img.example.com/a.png?x=1)");
const before = summary(box)[0];
const createdBefore = document._images.length;
const btn = box.querySelector(".rkb-img");
btn.click();
const afterClick = {
  state: btn.dataset.imgState, disabled: btn.disabled,
  note: (btn.querySelector(".rkb-img-note") || {}).textContent || "",
};
const createdAfter = document._images.length;
const img = document._images[document._images.length - 1] || null;
const detached = box.querySelectorAll("img").length;
const src = img ? img.src : "";
const imgAlt = img ? img.alt : "";
const referrer = img ? img.getAttribute("referrerpolicy") : null;
const inDocBeforeLoad = Boolean(img && img.parentNode);
if (img) img.trigger("load");
const loaded = {
  imgs: box.querySelectorAll("img").length,
  imgAlt: box.querySelectorAll("img")[0] ? box.querySelectorAll("img")[0].alt : "",
  placeholders: box.querySelectorAll(".rkb-img").length,
  inDocAfterLoad: Boolean(img && img.parentNode),
};
console.log(JSON.stringify({ before: before, createdBefore: createdBefore,
  afterClick: afterClick, createdAfter: createdAfter, detached: detached, src: src,
  imgAlt: imgAlt, referrer: referrer, inDocBeforeLoad: inDocBeforeLoad, loaded: loaded }));
"""
    )
    out = _js_run(_image_harness(), tail)
    assert out["before"]["tag"] == "BUTTON"
    assert out["before"]["state"] == "ready"
    assert out["before"]["hostText"] == "img.example.com"
    assert out["before"]["note"] == "点击加载图片"
    assert out["createdBefore"] == 0  # no <img> exists before the click
    assert out["afterClick"] == {"state": "loading", "disabled": True, "note": "加载中…"}
    assert out["createdAfter"] == 1
    assert out["detached"] == 0 and out["inDocBeforeLoad"] is False
    assert out["src"] == "https://img.example.com/a.png?x=1"
    assert out["imgAlt"] == "图"
    assert out["referrer"] == "no-referrer"
    assert out["loaded"] == {"imgs": 1, "imgAlt": "图", "placeholders": 0, "inDocAfterLoad": True}


def test_a_failed_image_becomes_a_text_placeholder_not_a_broken_icon() -> None:
    tail = (
        _render_tail()
        + r"""
document.documentElement.setAttribute("data-chat-images", "on");
const box = render("![图](https://img.example.com/missing.png)");
const btn = box.querySelector(".rkb-img");
btn.click();
const img = document._images[document._images.length - 1];
img.trigger("error");
const failed = box.querySelector(".rkb-img");
const out = {
  imgs: box.querySelectorAll("img").length,
  state: failed ? failed.dataset.imgState : null,
  tag: failed ? failed.tagName : null,
  note: failed ? failed.querySelector(".rkb-img-note").textContent : null,
  hostText: failed ? failed.querySelector(".rkb-img-host").textContent : null,
  text: box.textContent,
};
// a second error after settling must not throw or replace twice
img.trigger("error");
console.log(JSON.stringify(out));
"""
    )
    out = _js_run(_image_harness(), tail)
    assert out["imgs"] == 0
    assert out["state"] == "failed" and out["tag"] == "SPAN"
    assert out["note"] == "图片加载失败" and out["hostText"] == "img.example.com"
    assert "图片加载失败" in out["text"]


def test_unsafe_image_urls_are_blocked_even_when_images_are_on() -> None:
    """The renderer must never build an `<img>` / request for a refused URL (A8 / B11 / B12)."""
    bad_urls = [
        "data:image/png;base64,AAAA",
        "javascript:alert(1)",
        "http://example.com/a.png",
        "//example.com/a.png",
        "https://user:pass@example.com/a.png",
        "https://localhost/a.png",
        "https://printer/a.png",
        "https://nas.local/a.png",
        "https://127.0.0.1/a.png",
        "https://2130706433/a.png",
        "https://10.0.0.1/a.png",
        "https://172.16.0.1/a.png",
        "https://192.168.1.1/a.png",
        "https://169.254.169.254/a.png",
        "https://[::1]/a.png",
        "https://[fc00::1]/a.png",
        "https://[fe80::1]/a.png",
        "https://[::ffff:127.0.0.1]/a.png",
    ]
    markdown = " ".join(f"![bad{i}]({u})" for i, u in enumerate(bad_urls))
    tail = (
        _render_tail()
        + r"""
document.documentElement.setAttribute("data-chat-images", "on");
const box = render(MARKDOWN);
const before = summary(box);
const createdBefore = document._images.length;
let clicks = 0;
box.querySelectorAll(".rkb-img").forEach((n) => { if (n.tagName === "BUTTON") { clicks += 1; } });
console.log(JSON.stringify({ items: before, createdBefore: createdBefore, buttons: clicks }));
""".replace("MARKDOWN", json.dumps(markdown))
    )
    out = _js_run(_image_harness(), tail)
    assert len(out["items"]) == len(bad_urls)
    assert all(item["state"] == "blocked" for item in out["items"]), out["items"]
    assert all(item["tag"] == "SPAN" for item in out["items"])
    assert all(item["href"] == "" for item in out["items"])
    assert out["createdBefore"] == 0
    assert out["buttons"] == 0
    # no unsafe URL ever reaches the document as an href/title/data attribute that could be clicked
    assert all(item["altText"].startswith("bad") for item in out["items"])


def test_click_rechecks_the_setting_and_the_switch_updates_existing_placeholders() -> None:
    """B10 / A9: off → on turns the existing placeholder into a button; on → off makes it inert."""
    tail = (
        _render_tail()
        + r"""
document.documentElement.setAttribute("data-chat-images", "off");
const box = render("![图](https://img.example.com/a.png)");
document.documentElement.appendChild(box);
const first = box.querySelector(".rkb-img");
const initial = { tag: first.tagName, state: first.dataset.imgState };
// The observer calls this after data-chat-images changes; the harness calls it directly.
document.documentElement.setAttribute("data-chat-images", "on");
u29SyncImagePlaceholders();
const on = box.querySelector(".rkb-img");
const afterOn = { tag: on.tagName, state: on.dataset.imgState,
  note: on.querySelector(".rkb-img-note").textContent };
// off again: the button goes back to an inert span
document.documentElement.setAttribute("data-chat-images", "off");
u29SyncImagePlaceholders();
const offAgain = box.querySelector(".rkb-img");
const afterOff = { tag: offAgain.tagName, state: offAgain.dataset.imgState };
// a button whose setting was turned off after it was drawn refuses the click (no <img>, no src)
document.documentElement.setAttribute("data-chat-images", "on");
u29SyncImagePlaceholders();
const live = box.querySelector(".rkb-img");
document.documentElement.setAttribute("data-chat-images", "off");
live.click();
console.log(JSON.stringify({ initial: initial, afterOn: afterOn, afterOff: afterOff,
  created: document._images.length, stateAfterRefusedClick: live.dataset.imgState }));
"""
    )
    out = _js_run(_image_harness(), tail)
    assert out["initial"] == {"tag": "SPAN", "state": "off"}
    assert out["afterOn"] == {"tag": "BUTTON", "state": "ready", "note": "点击加载图片"}
    assert out["afterOff"] == {"tag": "SPAN", "state": "off"}
    assert out["created"] == 0 and out["stateAfterRefusedClick"] == "ready"


def test_alt_text_is_literal_and_code_and_links_are_untouched() -> None:
    """A10 / B16: hostile alt stays text; images in code stay literal; links keep their shape."""
    hostile_alt = '<img src=x onerror="alert(1)">'
    markdown = "\n".join(
        [
            f"![{hostile_alt}](https://img.example.com/a.png)",
            "",
            "`![inline](https://img.example.com/i.png)`",
            "",
            "```",
            "![fenced](https://img.example.com/f.png)",
            "```",
            "",
            "[link label](https://example.com/page)",
            "",
            "# 标题 ![h](https://img.example.com/h.png)",
            "- 列表 ![l](https://img.example.com/l.png)",
            "> 引用 ![q](https://img.example.com/q.png)",
        ]
    )
    tail = (
        _render_tail()
        + r"""
document.documentElement.setAttribute("data-chat-images", "on");
const box = render(MARKDOWN);
const imgs = summary(box);
const codeTexts = box.querySelectorAll("code").map((c) => c.textContent);
const links = box.querySelectorAll(".readme-link").map((n) => n.textContent);
const allImg = box.querySelectorAll("img").length;
console.log(JSON.stringify({ imgs: imgs, code: codeTexts, links: links, realImgs: allImg,
  created: document._images.length }));
""".replace("MARKDOWN", json.dumps(markdown))
    )
    out = _js_run(_image_harness(), tail)
    # 5 images outside code (paragraph, heading, list, quote)
    assert len(out["imgs"]) == 4
    assert all(i["state"] == "ready" and i["tag"] == "BUTTON" for i in out["imgs"])
    assert out["imgs"][0]["altText"] == hostile_alt
    assert out["imgs"][0]["alt"] == hostile_alt
    # the alt text did not create any element: the placeholder has no children except its 3 spans
    assert all(i["imgChildren"] == 0 for i in out["imgs"])
    assert out["realImgs"] == 0 and out["created"] == 0
    assert out["code"] == [
        "![inline](https://img.example.com/i.png)",
        "![fenced](https://img.example.com/f.png)",
    ]
    assert out["links"] == ["link label"]


# ---------------------------------------------------------------------------
# 5 · streaming: the real onAssistantDelta / flushStreamDeltas / finishAssistant
# ---------------------------------------------------------------------------

STREAM_HARNESS_STUBS = r"""
function scrollToBottomIfPinned(surface, force) { surface._scrolls = (surface._scrolls || 0) + 1; }
function botById(id) { return null; }
function chatNameFor(surface) { return "Bot"; }
function botColor(bot) { return ""; }
function dayLabel(seconds) { return "today"; }
// The server-owned model is rendered by the shipped renderBodyModel; here it is a plain text setter
// (the renderer itself is covered by the image tests above and by u08/u20 tests).
function renderBodyModel(host, model, raw, options) { host.textContent = String(raw || ""); }
function renderMessage(surface, row, atTop) {
  surface._rendered = surface._rendered || [];
  surface._rendered.push({ messageId: row.messageId, body: String(row.body || ""),
    atTop: Boolean(atTop) });
  const wrap = document.createElement("div");
  wrap.className = "rkb-msg";
  const text = document.createElement("div");
  text.className = "rkb-text";
  text.textContent = String(row.body || "");
  wrap.appendChild(text);
  surface.thread.appendChild(wrap);
  surface.nodes[row.messageId] = wrap;
  surface.messages.push({ kind: "message", messageId: row.messageId, seq: Number(row.seq) || 0 });
  return wrap;
}
const __frames = [];
function requestFrame(fn) { __frames.push(fn); return __frames.length; }
function cancelFrame(handle) {}
function flushFrames() { while (__frames.length) { const fn = __frames.shift(); fn(); } }
function newSurface() {
  return { nodes: {}, messages: [], thread: document.createElement("div"), empty: { hidden: false },
    lastDay: null, lastSeq: 0, pinned: true, jump: { hidden: false } };
}
"""


def _stream_harness() -> str:
    return "\n".join(
        [
            FAKE_DOM,
            STREAM_HARNESS_STUBS,
            _var(chat.SCRIPT, "STREAM_MARKER_RE"),
            _function_body(chat.SCRIPT, "streamSurfaceText"),
            _function_body(chat.SCRIPT, "chatStreamRepliesEnabled"),
            _function_body(chat.SCRIPT, "flushStreamDeltas"),
            _function_body(chat.SCRIPT, "onAssistantDelta"),
            _function_body(chat.SCRIPT, "finishAssistant"),
            r"""
const FULL = "第一段 **粗体** 和第二段。";
const DONE = {
  message: {
    messageId: "m1", seq: 42, role: "assistant", botId: "b1", threadId: "t1",
    body: FULL, bodyModel: { trusted: true, bot: null, parts: [{ kind: "text", text: FULL }] },
    createdAt: 1700000000,
  },
};
function deltas(surface, parts) {
  for (const part of parts) {
    onAssistantDelta(surface, { messageId: "m1", botId: "b1", threadId: "t1", delta: part });
    flushFrames();
  }
}
function snapshot(surface) {
  return {
    msgs: surface.thread.querySelectorAll(".rkb-msg").length,
    texts: surface.thread.querySelectorAll(".rkb-text").map((n) => n.textContent),
    threadText: surface.thread.textContent,
    nodes: Object.keys(surface.nodes).length,
    messages: surface.messages.map((m) => ({ id: m.messageId, seq: m.seq,
      streaming: m.streaming === true })),
    lastSeq: surface.lastSeq,
    rendered: (surface._rendered || []).slice(),
    threadChildren: surface.thread.childNodes.length,
  };
}
""",
        ]
    )


def test_stream_off_paints_nothing_until_done() -> None:
    """**Reverse injection U29 #1 target** / D3: deltas paint nothing; `done` renders it all."""
    tail = r"""
document.documentElement.setAttribute("data-chat-stream", "off");
const surface = newSurface();
deltas(surface, ["第一段 ", "**粗体** 和第二段。"]);
const before = snapshot(surface);
finishAssistant(surface, DONE);
const after = snapshot(surface);
// a second done frame must not double-render (the node now exists and is redrawn in place)
finishAssistant(surface, DONE);
const twice = snapshot(surface);
console.log(JSON.stringify({ before: before, after: after, twice: twice }));
"""
    out = _js_run(_stream_harness(), tail)
    before = out["before"]
    assert before["msgs"] == 0
    assert before["texts"] == []
    assert before["threadText"] == ""
    assert before["nodes"] == 0 and before["messages"] == []
    assert before["rendered"] == []
    after = out["after"]
    assert after["rendered"] == [{"messageId": "m1", "body": FULL_SENTINEL, "atTop": False}]
    assert after["texts"] == [FULL_SENTINEL]
    assert after["messages"] == [{"id": "m1", "seq": 42, "streaming": False}]
    assert after["lastSeq"] == 42
    assert after["msgs"] == 1
    # the done frame for an existing node (streaming-on path or a duplicate) does not add a node
    assert out["twice"]["msgs"] == 1 and out["twice"]["texts"] == [FULL_SENTINEL]
    assert out["twice"]["rendered"] == [{"messageId": "m1", "body": FULL_SENTINEL, "atTop": False}]


FULL_SENTINEL = "第一段 **粗体** 和第二段。"


def test_stream_on_still_paints_deltas_and_finishes_with_the_full_body() -> None:
    """D3: on = shipped behaviour (the real flushStreamDeltas / finishAssistant), no regression."""
    tail = r"""
document.documentElement.setAttribute("data-chat-stream", "on");
const surface = newSurface();
deltas(surface, ["第一段 "]);
const first = snapshot(surface);
deltas(surface, ["**粗体** 和第二段。"]);
const second = snapshot(surface);
const node = surface.nodes.m1;
finishAssistant(surface, DONE);
const after = snapshot(surface);
console.log(JSON.stringify({ first: first, second: second, after: after,
  buffer: node.__u08Buffer, chunks: node.__u08Chunks }));
"""
    out = _js_run(_stream_harness(), tail)
    assert out["first"]["msgs"] == 1
    assert out["first"]["texts"] == ["第一段 "]
    assert len(out["first"]["messages"]) == 1
    assert out["first"]["messages"][0]["id"] == "m1"
    assert out["first"]["messages"][0]["streaming"] is True
    assert out["second"]["texts"] == [FULL_SENTINEL]
    assert out["after"]["msgs"] == 1
    assert out["after"]["texts"] == [FULL_SENTINEL]
    assert out["after"]["rendered"] == []  # the node existed; finishAssistant redraws in place
    assert out["after"]["messages"] == [{"id": "m1", "seq": 42, "streaming": False}]
    assert out["after"]["lastSeq"] == 42
    assert out["buffer"] is None and out["chunks"] is None


def test_stream_off_mid_answer_stops_painting_and_done_redraws_complete() -> None:
    tail = r"""
document.documentElement.setAttribute("data-chat-stream", "on");
const surface = newSurface();
deltas(surface, ["第一段 "]);
const painted = snapshot(surface);
document.documentElement.setAttribute("data-chat-stream", "off");
deltas(surface, ["**粗体** 和第二段。"]);
const stopped = snapshot(surface);
finishAssistant(surface, DONE);
const after = snapshot(surface);
console.log(JSON.stringify({ painted: painted, stopped: stopped, after: after }));
"""
    out = _js_run(_stream_harness(), tail)
    assert out["painted"]["texts"] == ["第一段 "]
    # later deltas painted nothing: the already-visible text stayed exactly as it was
    assert out["stopped"]["texts"] == ["第一段 "]
    # done redraws the complete message once, through the server's full body
    assert out["after"]["msgs"] == 1
    assert out["after"]["texts"] == [FULL_SENTINEL]
    assert out["after"]["lastSeq"] == 42


def test_marker_guard_is_still_applied_to_streamed_text() -> None:
    out = _js_run(
        _stream_harness(),
        r"""
console.log(JSON.stringify([
  streamSurfaceText("a <postel-b-01ABC> b"),
  streamSurfaceText("tail <postel-b-"),
  streamSurfaceText("plain text"),
]));
""",
    )
    assert out == ["a  b", "tail ", "plain text"]
