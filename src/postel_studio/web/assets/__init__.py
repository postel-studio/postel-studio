"""静态页面。只是一个字符串常量，不引入前端构建链（S1 的禁止事项，D6 不变）。

S2 起页面里有内联 JS 与一次 WebSocket：`server.json` 里的 `wsPath` 浏览器读不到，所以
网关路径与**一次性 handshake ticket** 都由内核渲染页面时写进来（05 §1.1 的 S2 修订）。
页面里**没有**长期连接令牌。

前端「断线判定」只靠两种信号：socket 的 `close`/`error` 事件，以及 `HEARTBEAT_INTERVAL_MS`
到点还没收到回包（内核被 SIGKILL 时对端不会发 close 帧，只有心跳能发现）。两个参数都是
具名常量，且都远小于验收要求的 3 秒上限。

S3 起左栏出现「仓库」区（03-ui-spec §2：左栏上 Bot / 下 仓库；本刀只有仓库）。三条约束：

- 数据只从 WS 帧拿（`repo.list` / `repo.bind`），前端**不**直接读 git、也不开新 HTTP 路由
  （S3 D1）。
- **「没连上」与「没有仓库」必须可区分**：连上之前仓库区显示「正在加载」/「已断开」，
  只有在连接就绪且 `repo.list` 真的返回空数组时才显示「还没有绑定仓库」（D1 的可观测后果）。
- 错误是**可读中文**（`NOT_A_REPO` → 「不是 git 仓库」），由错误**码**映射，不看 `message`。
  错误码不在表里时显示通用文案 —— 不把服务端 `message` 直接塞进页面（05 §4.2 的同一精神）。

S6 起左栏出现「Bots」区、主区出现只读的「Charter」面板：点仓库行 → `bot.list` 列出该仓库
的 Bot（M1 由内核惰性播种 `builder`）→ 点 Bot 行 → `memory.charter.get` 显示 charter 全文与
记忆目录绝对路径（D8 的 DOM 契约）。charter 是**用户可编辑文本 = 不可信**，全文只进一个
`<pre>` 的 `textContent`。四态与 token 纪律与分支/差异面板同源。

S4 起主区出现「分支」面板（D6 的 DOM 契约）：点左栏仓库行 → `repo.branches` → 分支列表。
四条约束：

- 左栏仓库行**键盘可达**：`tabindex="0"` + `role="button"`，`click` 与 `Enter`/`Space` 都能选中。
- 显隐**只由 CSS** 的 `#branches[data-state=…]` 决定，JS 只改 `data-state`（T8 的教训）。
- 断连回 `idle` 并**清空列表**（不许留旧数据装新鲜）；重连且仍有选中仓库时自动重取。
- 分支面板的错误兜底**不用** `ERROR_TEXT_FALLBACK`（那是绑定场景的「绑定失败」），
  面板自己给「读取分支列表失败」；`ERROR_TEXT` 复用，按错误码映射。

S18 起错误文案不再有第二份：表在 `api/errors.py`，由 `render_index(error_text=...)` 注入
（分层门禁不许 web 反向 import api）。页面这一侧只负责"按码取文案"；每个面板的空态、
「内核不可达」提示、L0 派活的原因都走同一份表（D3/D5/D6/D7）。颜色全部收进 `:root`
变量，浅色与暗色两套 token 由 `prefers-color-scheme` 切换（D8）。
"""

from __future__ import annotations

import html
import json
import time
from collections.abc import Mapping
from typing import Final

from postel_studio.domain.protocol import (
    DEFAULT_DENSITY,
    DEFAULT_LOCALE,
    DEFAULT_TIMEZONE,
    DENSITIES,
    LOCALES,
    valid_timezone,
)
from postel_studio.web import walltime

from .sections import INDEX_HTML, SECTIONS

__all__ = (
    "ERROR_TEXT_FALLBACK",
    "HEARTBEAT_INTERVAL_MS",
    "INDEX_HTML",
    "RECONNECT_DELAY_MS",
    "REQUIRED_PARAMS",
    "SECTIONS",
    "error_text_json",
    "render_index",
    "ui_prefs_attrs",
)

# 前端行为参数：测试断言 `HEARTBEAT_INTERVAL_MS + RECONNECT_DELAY_MS < 3000`。
# 改这里就等于改「≤3 秒变红」的承诺——别只改数字不改注释，也别把补一次丢帧的余量算漏。
HEARTBEAT_INTERVAL_MS: Final = 1000
RECONNECT_DELAY_MS: Final = 500
# 页面里出现的全部占位符。渲染用 `str.replace` 而不是 `str.format`：页面里全是 CSS/JS 的
# 花括号，双写正则极易漏一个，而漏一个就是运行时 `ValueError` 或静默错替换。
REQUIRED_PARAMS: Final = (
    "%%VERSION%%",
    "%%API_VERSION%%",
    "%%STATE_ROOT%%",
    "%%HANDSHAKE_TICKET%%",
    "%%WS_PATH%%",
    "%%HEARTBEAT_INTERVAL_MS%%",
    "%%RECONNECT_DELAY_MS%%",
    "%%ERROR_TEXT%%",
    "%%ERROR_TEXT_FALLBACK%%",
    "%%UNKNOWN_CODE_TEXT%%",
    "%%UI_PREFS%%",
    "%%WALL_CLOCK_PREVIEW%%",
    "%%TIME_PATTERNS%%",
)

# 07 §1.3 的错误码 → 用户可读文案由 `api/errors.py` 唯一持有，`render_index(error_text=...)`
# 注入（S18 D1）。`ERROR_TEXT_FALLBACK` 是**绑定表单自己的**兜底，不是全局兜底
# （S3/S4/S5 的页面断言引用它，别改值）。
ERROR_TEXT_FALLBACK: Final = "绑定失败"


def error_text_json(error_text: Mapping[str, str]) -> str:
    r"""把错误码表序列化成 **JS 字面量**（`json.dumps` 的输出就是合法 JS 对象）。

    表由 `api/errors.py` 唯一持有、`app.py` 注入（S18 D1）；`ensure_ascii=False` 让中文
    在源码里可读，`</` 转义成 `<\/` 是防 `</script>` 提前闭合的零成本保险。
    """
    return json.dumps(error_text, ensure_ascii=False).replace("</", "<\\/")


def ui_prefs_attrs(
    density: str,
    timezone: str,
    locale: str,
    *,
    enter_to_send: bool = True,
    show_tool_activity: bool = True,
    stream_replies: bool = True,
    auto_load_images: bool = False,
) -> str:
    """The `<html>` attributes for the U07-S19 keys + the two U29 chat preferences.

    Escaped even though every value is a closed-set/enum name: "external input is escaped" is a
    habit, and the defaults keep a hand-edited `settings.json` from ever putting an unknown value on
    the document element (the read path already degrades; this is the second belt).

    U29: `data-chat-stream` / `data-chat-images` are read by `chat.py::chatStreamRepliesEnabled` and
    `repo.py::u29ImagesEnabled`; the live copy is kept in sync by `settings.applyChatPreferences`.
    """
    chosen_density = density if density in DENSITIES else DEFAULT_DENSITY
    chosen_locale = locale if locale in LOCALES else DEFAULT_LOCALE
    chosen_timezone = timezone if valid_timezone(timezone) else DEFAULT_TIMEZONE
    return (
        f'data-density="{html.escape(chosen_density)}"'
        f' data-timezone="{html.escape(chosen_timezone)}"'
        f' data-locale="{html.escape(chosen_locale)}"'
        f' data-chat-enter="{"send" if enter_to_send else "newline"}"'
        f' data-tool-activity="{"on" if show_tool_activity else "off"}"'
        f' data-chat-stream="{"on" if stream_replies else "off"}"'
        f' data-chat-images="{"on" if auto_load_images else "off"}"'
    )


def render_index(
    version: str,
    api_version: str,
    state_root: str,
    handshake_ticket: str,
    ws_path: str,
    error_text: Mapping[str, str],
    unknown_code_text: str,
    *,
    density: str = DEFAULT_DENSITY,
    timezone: str = DEFAULT_TIMEZONE,
    locale: str = DEFAULT_LOCALE,
    enter_to_send: bool = True,
    show_tool_activity: bool = True,
    stream_replies: bool = True,
    auto_load_images: bool = False,
    now: float | None = None,
) -> str:
    """填占位符。除两个数值外都 `html.escape`，避免路径里的 `&` / `<>` 破坏页面。

    `handshake_ticket` 是内核自生成的 32 字节 hex（一次性、60 秒失效），仍然转义：
    成本为零，而且「外部输入一律转义」这个习惯不该有例外。

    U07-S19: the four settings keys the page hard-disabled in M4 are rendered **here**, on
    `<html>`, because a stored enum can be applied by the server before first paint (the theme needs
    a script only because `system` resolves against the OS). `now` exists for deterministic tests
    of the timezone preview; callers pass nothing and get the real clock.
    """
    instant = time.time() if now is None else now
    chosen_timezone = timezone if valid_timezone(timezone) else DEFAULT_TIMEZONE
    chosen_locale = locale if locale in LOCALES else DEFAULT_LOCALE
    values: dict[str, str] = {
        "%%VERSION%%": html.escape(version),
        "%%API_VERSION%%": html.escape(api_version),
        "%%STATE_ROOT%%": html.escape(state_root),
        "%%HANDSHAKE_TICKET%%": html.escape(handshake_ticket),
        "%%WS_PATH%%": html.escape(ws_path),
        "%%HEARTBEAT_INTERVAL_MS%%": str(HEARTBEAT_INTERVAL_MS),
        "%%RECONNECT_DELAY_MS%%": str(RECONNECT_DELAY_MS),
        "%%ERROR_TEXT%%": error_text_json(error_text),
        # 静态文案（本模块常量），不来自服务端；仍按「外部输入一律转义」的习惯转义
        "%%ERROR_TEXT_FALLBACK%%": html.escape(ERROR_TEXT_FALLBACK),
        "%%UNKNOWN_CODE_TEXT%%": html.escape(unknown_code_text),
        "%%UI_PREFS%%": ui_prefs_attrs(
            density,
            chosen_timezone,
            chosen_locale,
            enter_to_send=enter_to_send,
            show_tool_activity=show_tool_activity,
            stream_replies=stream_replies,
            auto_load_images=auto_load_images,
        ),
        "%%WALL_CLOCK_PREVIEW%%": html.escape(
            f"现在：{walltime.format_wall_time(instant, chosen_timezone, chosen_locale)}"
            f"（{chosen_timezone}）"
        ),
        # U07-S19: the two date patterns go to the page **once** (a meta tag). The page's live
        # preview assembles `Intl` parts with the same pattern, so the format has one source and
        # changing the timezone can repaint in place without reloading the page.
        "%%TIME_PATTERNS%%": html.escape(
            json.dumps(walltime.TIME_PATTERNS, ensure_ascii=False, sort_keys=True)
        ),
    }
    assert set(values) == set(REQUIRED_PARAMS), "占位符清单与替换表不一致"
    page = INDEX_HTML
    for placeholder, value in values.items():
        page = page.replace(placeholder, value)
    return page
