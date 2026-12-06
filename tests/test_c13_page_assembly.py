"""C13 · 页面装配点：`INDEX_HTML` 必须是 `"".join(SECTIONS)`，且每段来自**各自**的模块。

背景：`web/assets.py` 曾是一个 18,097 行的字符串常量，任何 UI 切片都要改同一个文件（57 个提交，
M5 还有五个切片排队）。C13 按原有截面把它切成 `web/assets/` 包，页面字节**一个都没变**：
`INDEX_HTML` 的 sha256 在拆分前后都是
`b7b26c359e550a285a381563c5d580dc137ebcaed22ea7f71b3efd7613078744`。

这里的断言守的是**装配**，不是页面内容（内容是各模块页的既有契约测试在守）：

1. 拼出来的就是页面（装配点诚实）；
2. 18 段与 8 个内容模块的常量是**同一对象**——防止有人把页面又抄成一份字面量塞回
   `sections.py`，让 `SECTIONS` 变成装饰品；
3. 每段在页面上恰好占一次、顺序不变（换顺序 = 换执行顺序，脚本里是有副作用的 IIFE）；
4. 段数下限（≥5）：把页面"简化"回一个字符串会让这条立刻变红。

纯搬移，不含行为断言；浏览器里"看起来没变"由 `check.sh parity` 证明。
"""

from __future__ import annotations

import hashlib

from postel_studio.web import assets
from postel_studio.web.assets import (
    boot,
    chat,
    inbox,
    motion,
    repo,
    sections,
    settings,
    shell,
    submission,
)

#: 由 `render_index` 用下面那组固定参数算出的当前页面指纹。
#:
#: C13 的验收证据是"拆分前后两个哈希相同"，那一对值记在
#: `docs/codemap/03-modules/assets.md` 的历史里（git 也留着）。**页面内容会变**：U23 改了仓库
#: 会话的路由文案，所以这两个常量随页面一起更新——这是有意的内容改动，不是装配漂移。
#: 反向适用：装配被打散 / 段顺序变了 / 序列化变了，哈希同样会变，而那时没有任何文案改动可
#: 以拿来说明——见到这种失败先查 `sections.py`，不要习惯性地改这里。
INDEX_SHA256 = "855e08afaf17cfaa33060f4d5d87eb093b4f2afa3d58a3c805e7b6d0f6643b4f"
RENDERED_SHA256 = "3b1927ea8a47ad2ad680b4237373c19c2fe3e7f31c924fcea102299f9e5f8250"

EXPECTED = (
    (shell, "HEAD"),
    (shell, "BODY_OPEN"),
    (chat, "VIEWS"),
    (repo, "VIEW"),
    (inbox, "VIEW"),
    (shell, "WORKBENCH"),
    (settings, "DIALOGS"),
    (settings, "MODALS"),
    (boot, "OPEN"),
    (shell, "SCRIPT"),
    (repo, "SCRIPT"),
    (submission, "SCRIPT"),
    (chat, "SCRIPT"),
    (motion, "SCRIPT"),
    (inbox, "SCRIPT"),
    (boot, "TRANSPORT"),
    (settings, "SCRIPT"),
    (boot, "TAIL"),
)


def test_index_html_is_the_join_of_sections() -> None:
    assert "".join(assets.SECTIONS) == assets.INDEX_HTML
    assert assets.SECTIONS == sections.SECTIONS
    assert assets.INDEX_HTML == sections.INDEX_HTML


def test_sections_are_the_surface_modules_in_page_order() -> None:
    assert len(assets.SECTIONS) == len(EXPECTED)
    for got, (module, name) in zip(assets.SECTIONS, EXPECTED, strict=True):
        expected = getattr(module, name)
        assert got == expected, f"SECTIONS 里的 {module.__name__}.{name} 不是模块常量"
        # 同一对象：内容模块里的字符串没有被抄成第二份字面量。
        assert got is expected, f"{module.__name__}.{name} 被复制/重拼过"


def test_each_section_appears_exactly_once_in_page_order() -> None:
    offset = 0
    for section in assets.SECTIONS:
        assert section, "空段会让 SECTIONS 的段数与页面字节脱节"
        end = offset + len(section)
        assert assets.INDEX_HTML[offset:end] == section
        offset = end
    assert offset == len(assets.INDEX_HTML)


def test_page_is_not_collapsed_back_into_one_string() -> None:
    # 「以后有机会可以简化回一个字符串」= 这个重构想避免的事，必须大声失败。
    assert len(assets.SECTIONS) >= 5
    assert len({id(section) for section in assets.SECTIONS}) == len(assets.SECTIONS)


def test_page_is_one_document_with_the_expected_boundaries() -> None:
    page = assets.INDEX_HTML
    assert page.startswith("<!doctype html>")
    assert page.endswith("</html>\n")
    assert page.count("<!doctype html>") == 1
    # 每个表面至少有一个标记落在页面上（内容细节由各自模块的契约测试守着）。
    for marker in (
        '<aside class="rail crail" id="rail"',
        'id="view-bot"',
        'id="view-group"',
        'id="view-repo"',
        'id="view-inbox"',
        'id="settings-modal"',
        'id="provider-modal"',
        "function connect(",
    ):
        assert marker in page, marker


def test_split_did_not_move_a_byte() -> None:
    # 两个哈希是 C13 的**验收证据**：页面字符串与渲染结果都必须与拆分前一致。
    assert hashlib.sha256(assets.INDEX_HTML.encode()).hexdigest() == INDEX_SHA256
    page = assets.render_index(
        version="0.1.0",
        api_version="v1",
        state_root="/tmp/c13-state",
        handshake_ticket="T",
        ws_path="/gateway/X",
        error_text={"NOT_A_REPO": "不是 git 仓库", "OFFLINE": "内核不可达"},
        unknown_code_text="未知错误码",
    )
    assert hashlib.sha256(page.encode()).hexdigest() == RENDERED_SHA256
