"""U07-S19 · density / language / timezone / chat preferences: the four M4-disabled keys.

This file owns the **new** contract (spec: `docs/design/issues/U07s19-settings-keys.md`):

1. the four keys round-trip through `settings.set`/`settings.get` and survive a **store restart**;
2. a bad value is refused with `INVALID_PARAMS` and a readable message, and **nothing is written**;
3. the read path is fail-soft per field (a hand-edited `settings.json` degrades, never bricks);
4. `timezone` is validated against the kernel's own `zoneinfo` database;
5. `format_wall_time` changes a rendered time with the zone and the locale, with an **explicit
   epoch** (no wall clock in the assertion);
6. the density attribute is on `<html>` **before the first script** in the served page, and the
   page's density handler is the only thing that changes it afterwards.

`tests/test_u07_settings.py` keeps the M4 contract (panel geometry, the five real settings from
M4). The browser layer (real Chrome: rail row height, the Enter key in a real composer) lives in
`tools/acceptance/u07_settings.mjs`.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest
import websockets

import postel_studio
from postel_studio.api import errors
from postel_studio.api.protocol_store import SettingsStore
from postel_studio.domain.protocol import (
    CHAT_PREFERENCE_KEYS,
    DEFAULT_CHAT_PREFERENCES,
    DEFAULT_DENSITY,
    DEFAULT_LOCALE,
    DEFAULT_TIMEZONE,
    SETTINGS_KEYS,
    ProtocolError,
    Settings,
    merge_settings,
    settings_from_mapping,
    valid_timezone,
)
from postel_studio.web import assets, walltime

from .gateway_util import decode_frame, frame_error_code, in_process_kernel

#: 2023-11-14T22:13:20Z — a fixed instant so the formatting assertions never read the clock.
EPOCH = 1_700_000_000


def _page(**kwargs: Any) -> str:
    return assets.render_index(
        version=postel_studio.__version__,
        api_version="1",
        state_root="/tmp/state",
        handshake_ticket="t" * 64,
        ws_path="/gateway/x",
        error_text=errors.ERROR_TEXT,
        unknown_code_text=errors.UNKNOWN_CODE_TEXT,
        **kwargs,
    )


def _js(page: str) -> str:
    start = page.index("<script>") + len("<script>")
    end = page.index("</script>", start)
    return page[start:end]


# ---------------------------------------------------------------------------
# 1 · keys, defaults, validation
# ---------------------------------------------------------------------------


def test_four_keys_are_in_the_closed_set() -> None:
    """**U07-S19 D1**：`SETTINGS_KEYS` 只多了这四个名字，闭集/defaults 各一份。"""
    assert {
        "density",
        "locale",
        "timezone",
        "chatPreferences",
    } <= SETTINGS_KEYS
    assert DEFAULT_DENSITY == "comfortable"
    assert DEFAULT_LOCALE == "zh-CN"
    assert DEFAULT_TIMEZONE == "Asia/Shanghai"
    # U07-S19 shipped two keys; U29 (issue #167) added the other two chat switches now that both
    # have a consumer (`docs/design/issues/U29-chat-prefs.md` D1). Same object, four keys.
    assert tuple(CHAT_PREFERENCE_KEYS) == (
        "enterToSend",
        "showToolActivity",
        "streamReplies",
        "autoLoadImages",
    )
    assert dict(DEFAULT_CHAT_PREFERENCES) == {
        "enterToSend": True,
        "showToolActivity": True,
        "streamReplies": True,
        "autoLoadImages": False,
    }


def test_four_keys_round_trip_and_survive_a_restart(tmp_path: Path) -> None:
    """**U07-S19 #1**：写进 `settings.json`、**换一个 store 实例**读回还是那些值。"""
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    merged = merge_settings(
        store.read(),
        {
            "density": "compact",
            "locale": "en",
            "timezone": "Europe/Berlin",
            "chatPreferences": {
                "enterToSend": False,
                "showToolActivity": False,
                "streamReplies": False,
                "autoLoadImages": True,
            },
        },
    )
    store.write(merged)

    restarted = SettingsStore(path).read()
    assert restarted.density == "compact"
    assert restarted.locale == "en"
    assert restarted.timezone == "Europe/Berlin"
    assert restarted.chat_enter_to_send is False
    assert restarted.chat_show_tool_activity is False
    assert restarted.chat_stream_replies is False
    assert restarted.chat_auto_load_images is True
    # 落盘的形状就是一个嵌套对象，不是四个平铺键、也不是被编码过的字符串。
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["chatPreferences"] == {
        "enterToSend": False,
        "showToolActivity": False,
        "streamReplies": False,
        "autoLoadImages": True,
    }
    assert isinstance(payload["chatPreferences"], dict)


@pytest.mark.parametrize(
    ("patch", "fragment"),
    [
        ({"density": "cozy"}, "comfortable"),
        ({"density": None}, "comfortable"),
        ({"locale": "fr"}, "zh-CN"),
        ({"locale": 1}, "zh-CN"),
        ({"timezone": "Not/AZone"}, "IANA"),
        ({"timezone": ""}, "IANA"),
        ({"timezone": "../etc/passwd"}, "IANA"),
        ({"timezone": "Asia/Shanghai/../../x"}, "IANA"),
        ({"chatPreferences": True}, "对象"),
        ({"chatPreferences": {"enterToSend": True}}, "enterToSend"),
        (
            {
                "chatPreferences": {
                    "enterToSend": True,
                    "showToolActivity": True,
                    "streamReplies": True,
                    "autoLoadImages": False,
                    "extra": 1,
                }
            },
            "enterToSend",
        ),
        (
            {
                "chatPreferences": {
                    "enterToSend": "yes",
                    "showToolActivity": True,
                    "streamReplies": True,
                    "autoLoadImages": False,
                }
            },
            "布尔",
        ),
    ],
)
def test_bad_values_are_refused_and_nothing_is_written(
    tmp_path: Path, patch: dict[str, object], fragment: str
) -> None:
    """**U07-S19 #2**：坏值是 `INVALID_PARAMS` + 可读文案，且**一个字节都不写**。"""
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    store.write(Settings(default_provider="keep-me"))
    before = path.read_bytes()

    with pytest.raises(ProtocolError) as excinfo:
        merge_settings(store.read(), patch)
    assert excinfo.value.code == "INVALID_PARAMS"
    assert excinfo.value.message, "错误消息不许为空"
    assert fragment in excinfo.value.message, excinfo.value.message
    assert path.read_bytes() == before


def test_timezone_is_validated_against_the_kernels_zoneinfo_database() -> None:
    """**U07-S19 D4**：闭集 = `zoneinfo` 能解析的名字，不是一张抄来的名单。"""
    for name in ("Asia/Shanghai", "UTC", "Europe/London", "America/New_York"):
        assert valid_timezone(name), name
    for name in ("", "utc", "Asia/Shanghi", "Not/AZone", "/etc/localtime", "Asia/" + "x" * 80):
        assert not valid_timezone(name), name
    # `None` / 数字不是字符串：类型错误也是一种坏值，不是 crash。
    assert not valid_timezone(None)
    assert not valid_timezone(7)


def test_read_path_is_fail_soft_per_field() -> None:
    """**边界 B2/B6**：手改坏的 settings.json 逐字段回默认，未知聊天键忽略。"""
    parsed = settings_from_mapping(
        {
            "density": "enormous",
            "locale": "fr",
            "timezone": "Mars/Olympus",
            "chatPreferences": {"enterToSend": "no", "showToolActivity": False, "x": True},
            "notAKey": 1,
        }
    )
    assert parsed.density == DEFAULT_DENSITY
    assert parsed.locale == DEFAULT_LOCALE
    assert parsed.timezone == DEFAULT_TIMEZONE
    assert parsed.chat_enter_to_send is True  # 坏类型 → 默认
    assert parsed.chat_show_tool_activity is False  # 好值保留
    assert parsed.chat_stream_replies is True  # U29: missing key → its default (on)
    assert parsed.chat_auto_load_images is False  # U29: missing key → its default (off)
    # 半个对象也要能读：缺的键逐字回默认。
    partial = settings_from_mapping({"chatPreferences": {"enterToSend": False}})
    assert partial.chat_enter_to_send is False
    assert partial.chat_show_tool_activity is True
    assert partial.chat_stream_replies is True
    assert partial.chat_auto_load_images is False


def test_bad_value_is_invalid_params_over_the_real_frame(tmp_path: Path) -> None:
    """**U07-S19 #2（帧层）**：`settings.set` 的坏值走真实 WebSocket 回来的是 `INVALID_PARAMS`。"""

    async def scenario() -> dict[str, object]:
        with in_process_kernel("/gateway/u07s19") as kernel:
            ticket, ws_path = kernel.fetch_page()
            async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
                await ws.send(
                    json.dumps(
                        {
                            "type": "req",
                            "id": "bad",
                            "method": "settings.set",
                            "params": {"timezone": "Not/AZone"},
                        }
                    )
                )
                while True:
                    frame = decode_frame(await ws.recv())
                    if frame.get("type") == "res" and frame.get("id") == "bad":
                        return frame

    frame = asyncio.run(scenario())
    assert frame.get("error") is not None, frame
    assert frame_error_code(frame) == "INVALID_PARAMS"
    error = frame["error"]
    assert isinstance(error, dict)
    assert error["message"]


# ---------------------------------------------------------------------------
# 2 · the formatter (explicit epoch, never the wall clock)
# ---------------------------------------------------------------------------


def test_format_wall_time_uses_the_chosen_zone_and_locale() -> None:
    """**U07-S19 #5**：同一秒在三个时区/两种写法下是不同的字符串。"""
    shanghai_zh = walltime.format_wall_time(EPOCH, "Asia/Shanghai", "zh-CN")
    berlin_en = walltime.format_wall_time(EPOCH, "Europe/Berlin", "en")
    utc_en = walltime.format_wall_time(EPOCH, "UTC", "en")
    assert shanghai_zh == "2023年11月15日 06:13"
    assert berlin_en == "Nov 14, 2023 23:13"
    assert utc_en == "Nov 14, 2023 22:13"
    # 时区必须真的改变**渲染出来的**时间（差 8 小时在这里能看出来）
    assert shanghai_zh != utc_en
    # 语言只改写法，不改时刻：同一时区下两个 locale 的时分相同
    assert "22:13" in utc_en


def test_format_wall_time_patterns_are_one_source() -> None:
    """两个 pattern 都带 24 小时制的 `{hour}:{minute}`，月份名是固定表（不靠进程 locale）。"""
    assert set(walltime.TIME_PATTERNS) == {"zh-CN", "en"}
    for pattern in walltime.TIME_PATTERNS.values():
        assert "{hour}:{minute}" in pattern
    # `strftime("%b")` 在中文进程里会印「11月」——这里用的是固定英文表。
    assert walltime.format_wall_time(EPOCH, "UTC", "en").startswith("Nov ")


# ---------------------------------------------------------------------------
# 3 · the page: server-rendered first paint + real controls
# ---------------------------------------------------------------------------


def test_page_density_is_wired_and_first_paint_is_server_rendered() -> None:
    """**U07-S19 #6 / 反向注入 U07s19 #1**：`<html>` 上的密度由服务端写，早于任何脚本。"""
    page = _page(
        density="compact",
        timezone="Europe/Berlin",
        locale="en",
        enter_to_send=False,
        show_tool_activity=False,
    )
    root = re.search(r"<html\b[^>]*>", page)
    assert root is not None
    root_tag = root.group(0)
    assert 'data-density="compact"' in root_tag
    assert 'data-timezone="Europe/Berlin"' in root_tag
    assert 'data-locale="en"' in root_tag
    assert 'data-chat-enter="newline"' in root_tag
    assert 'data-tool-activity="off"' in root_tag
    # 「首帧」是可检验的：根元素在文档最前面，早于页面上任何一个脚本。
    assert root.start() < page.index("<script")
    # 默认密度是 comfortable，且不认识的密度回默认（手改坏文件也不会写出一个未知属性）。
    default_root_match = re.search(r"<html\b[^>]*>", _page())
    assert default_root_match is not None
    default_root = default_root_match.group(0)
    assert 'data-density="comfortable"' in default_root
    unknown_root_match = re.search(r"<html\b[^>]*>", _page(density="enormous"))
    assert unknown_root_match is not None
    unknown_root = unknown_root_match.group(0)
    assert 'data-density="comfortable"' in unknown_root
    # CSS 只覆盖紧凑一档；紧凑行的度量必须与 shell 的舒适行不同（否则"密度"是个空开关）。
    assert 'html[data-density="compact"] .cbot' in page
    assert "padding: 5px 8px; gap: 8px;" in page
    # 页面的 handler 是唯一改它的地方（反向注入把这两行删掉，这条就红）。
    js = _js(page)
    assert 'document.documentElement.setAttribute("data-density", chosen);' in js
    assert "saveSettings({ density: chosen }, function (ok) {" in js


def test_page_timezone_and_locale_are_real_and_the_preview_uses_them() -> None:
    """**U07-S19 #3**：语言/时区是真控件；预览是服务端按存的值渲染的（改完 reload 重画）。"""
    page = _page(timezone="UTC", locale="en", now=EPOCH)
    i = page.index('id="st-tz-preview"')
    preview = page[i : i + 220]
    assert "Nov 14, 2023 22:13" in preview
    assert "UTC" in preview
    markup = page[page.index('data-stpane="general"') : page.index('data-stpane="model"')]
    assert re.search(r'<select[^>]*id="st-locale"[^>]*data-wired="settings"', markup)
    assert re.search(r'<select[^>]*id="st-timezone"[^>]*data-wired="settings"', markup)
    assert '<option value="zh-CN">简体中文</option>' in markup
    assert '<option value="en">English</option>' in markup
    # 语言不假装翻译界面：控件自己的说明就是契约。
    assert "只影响时间与日期的写法" in markup
    # 日期写法只有一份：内核把它注入一次（meta），页面按同一 pattern 就地重画。
    assert '<meta name="postel-time-patterns" content=' in page
    assert "{year}年{month}月{day}日 {hour}:{minute}" in page
    js = _js(page)
    assert "function formatWallTime(epochSeconds) {" in js
    assert "function renderTimePreview() {" in js
    assert "saveDisplayPreference({ locale: " in js
    assert "saveDisplayPreference({ timezone: " in js
    # 改一个显示偏好不该整页 reload（那会丢掉面板与滚动状态）。
    assert "window.location.reload()" not in js


def test_page_chat_switches_are_four_real_ones() -> None:
    """**U07-S19 D5, amended by U29**：四个聊天开关全部真接线；没有 M5 / disabled 的聊天开关了。"""
    page = _page()
    markup = page[page.index('data-stpane="general"') : page.index('data-stpane="model"')]
    for control_id in (
        "st-enter-to-send",
        "st-show-tool-activity",
        "st-stream-replies",
        "st-auto-load-images",
    ):
        assert re.search(rf'<input[^>]*id="{control_id}"[^>]*data-wired="settings"', markup)
    chat_card = markup[markup.index(">聊天<") : markup.index(">安全<")]
    assert "st-tag m5" not in chat_card
    assert "disabled" not in chat_card
    assert "流式回复要改会话层的缓冲策略" not in page
    assert "会话目前不渲染网络图片" not in page
    # U29: the two new switches carry the server-rendered/updated chat attributes.
    js = _js(page)
    assert (
        'document.documentElement.setAttribute("data-chat-stream", streamReplies ? "on" : "off");'
        in js
    )
    assert (
        'document.documentElement.setAttribute("data-chat-images", autoLoadImages ? "on" : "off");'
        in js
    )
    assert 'toggleChatPreference("streamReplies", stStreamReplies.checked);' in js
    assert 'toggleChatPreference("autoLoadImages", stAutoLoadImages.checked);' in js
    # 关掉工具活动只隐藏工具卡（`.rkb-act`），不删节点。
    assert 'html[data-tool-activity="off"] .rkb-act { display: none; }' in page
    # Enter 偏好的 seam：捕获阶段截住，只针对两个 composer 输入框。
    js = _js(page)
    assert 'document.addEventListener("keydown", function (ev) {' in js
    assert "}, true);" in js
    assert 'target.id !== "rkc-input" && target.id !== "grp-input"' in js
    assert 'document.documentElement.getAttribute("data-chat-enter") === "newline"' in js


def test_page_does_not_claim_a_key_without_a_consumer() -> None:
    """**U07-S19 #4, amended by U29**：`chatPreferences` 的对象里恰好四个键，每一个都有消费方。"""
    payload = Settings().to_payload()
    assert payload["chatPreferences"] == {
        "enterToSend": True,
        "showToolActivity": True,
        "streamReplies": True,
        "autoLoadImages": False,
    }
    assert set(payload["chatPreferences"]) == set(CHAT_PREFERENCE_KEYS)
