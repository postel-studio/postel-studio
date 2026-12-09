"""页面装配点：`INDEX_HTML = "".join(SECTIONS)`。

`assets.py` 曾是一个 18k 行的字符串常量（C13）。现在按原有截面切成 `shell` / `chat` /
`repo` / `inbox` / `settings` / `submission` / `motion` / `boot` 八个模块；U21b 加第九个
`trace`（轨迹面板的样式 + 脚本）。本文件是**唯一**的拼装点：`SECTIONS` 的顺序就是页面的
字节顺序，`INDEX_HTML` 由它拼出来，不再存在第二份长度来源。`tests/test_c13_page_assembly.py`
钉住「拼出来的等于页面」以及「SECTIONS 至少有 5 段」——防止有人把页面又收回去变成一个字符串。
"""

from __future__ import annotations

from typing import Final

from . import (
    boot,
    chat,
    connect,
    importer,
    inbox,
    motion,
    repo,
    settings,
    shell,
    submission,
    trace,
)

SECTIONS: Final[tuple[str, ...]] = (
    shell.HEAD,
    # U21b：轨迹面板的样式。放在 `</head>` 之后、`<body>` 之前——HTML 的 "after head" 插入模式
    # 会把这里的 `<style>` 按 "in head" 规则收进 head，所以样式不必回到 `shell.py` 里去加
    # （那一段是全页 CSS，一切就撞车）。
    trace.STYLE,
    # U07-S19：密度与聊天偏好的两条全局规则（`html[data-density]` / `html[data-tool-activity]`）。
    # 同一条 "after head" 规则收进 head；偏好归设置面板所有，所以样式跟着它，
    # 不挤进 shell 的全页 CSS。
    settings.STYLE,
    # U24：工具行的第二种颜色（拒绝 ≠ 失败）与结算后的审批卡一行。同一个 "after head" 规则；
    # 它属于会话表面，所以样式跟着 `chat.py`（T134）。
    chat.STYLE,
    # U22：导入弹窗自己的几条排版规则（骨架/按钮/输入框复用既有 `.modal` / `.nb-*`）。
    importer.STYLE,
    # U25：「连接应用」弹窗的排版（同样是 after-head 的 style，模块自己的）。
    connect.STYLE,
    shell.BODY_OPEN,
    chat.VIEWS,
    repo.VIEW,
    inbox.VIEW,
    shell.WORKBENCH,
    settings.DIALOGS,
    importer.DIALOGS,
    connect.DIALOGS,
    settings.MODALS,
    boot.OPEN,
    shell.SCRIPT,
    repo.SCRIPT,
    submission.SCRIPT,
    chat.SCRIPT,
    trace.SCRIPT,
    motion.SCRIPT,
    importer.SCRIPT,
    connect.SCRIPT,
    inbox.SCRIPT,
    boot.TRANSPORT,
    settings.SCRIPT,
    boot.TAIL,
)

INDEX_HTML: Final = "".join(SECTIONS)
