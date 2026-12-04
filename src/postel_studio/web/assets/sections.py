"""页面装配点：`INDEX_HTML = "".join(SECTIONS)`。

`assets.py` 曾是一个 18k 行的字符串常量（C13）。现在按原有截面切成 `shell` / `chat` /
`repo` / `inbox` / `settings` / `submission` / `motion` / `boot` 八个模块，本文件是**唯一**
的拼装点：`SECTIONS` 的顺序就是页面的字节顺序，`INDEX_HTML` 由它拼出来，不再存在第二份长
度来源。`tests/test_c13_page_assembly.py` 钉住「拼出来的等于页面」以及「SECTIONS 至少有 5 段」——
防止有人把页面又收回去变成一个字符串。
"""

from __future__ import annotations

from typing import Final

from . import boot, chat, inbox, motion, repo, settings, shell, submission

SECTIONS: Final[tuple[str, ...]] = (
    shell.HEAD,
    shell.BODY_OPEN,
    chat.VIEWS,
    repo.VIEW,
    inbox.VIEW,
    shell.WORKBENCH,
    settings.DIALOGS,
    settings.MODALS,
    boot.OPEN,
    shell.SCRIPT,
    repo.SCRIPT,
    submission.SCRIPT,
    chat.SCRIPT,
    motion.SCRIPT,
    inbox.SCRIPT,
    boot.TRANSPORT,
    settings.SCRIPT,
    boot.TAIL,
)

INDEX_HTML: Final = "".join(SECTIONS)
