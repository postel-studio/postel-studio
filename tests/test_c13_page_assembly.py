"""C13 · 页面装配点：`INDEX_HTML` 必须是 `"".join(SECTIONS)`，且每段来自**各自**的模块。

背景：`web/assets.py` 曾是一个 18,097 行的字符串常量，任何 UI 切片都要改同一个文件（57 个提交，
M5 还有五个切片排队）。C13 按原有截面把它切成 `web/assets/` 包，页面字节**一个都没变**：
拆分前后 `INDEX_HTML` 的 sha256 都是
`b7b26c359e550a285a381563c5d580dc137ebcaed22ea7f71b3efd7613078744`。U21b 之后页面**该变**
（第六个右页签 + 它的样式），所以下面两个哈希换成了 U21b 的值；C13 守的性质没变——
「两个常量来自同一个装配点、且每段都是模块里的那个对象」。

这里的断言守的是**装配**，不是页面内容（内容是各模块页的既有契约测试在守）：

1. 拼出来的就是页面（装配点诚实）；
2. 21 段与 9 个内容模块的常量是**同一对象**——防止有人把页面又抄成一份字面量塞回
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
    connect,
    importer,
    inbox,
    motion,
    repo,
    sections,
    settings,
    shell,
    submission,
    trace,
)

#: C13 的基线是 `b7b26c3…` / `925dc22…`（纯搬移，一个字节没动）。**U04-S44** 是拆分后第一刀
#: C13 的基线是 `b7b26c3…` / `925dc22…`（纯搬移，一个字节没动）。拆分之后有过几次**有意的**
#: 页面改动：**U04-S44**（Insights → Forks 的三种状态）、**U23**（仓库会话的路由文案改成分播）、
#: **U21b**（第六个右栏页签 + 它自己的 `<style>`）、**U05-S20**（审批卡的「查看提交」入口
#: 与导航助手）、**U07-S19**（服务端写在 `<html>` 上的四个偏好键、设置面板两条全局规则、
#: 时区预览）、**U24**（三种工具行、结算后的一行审批卡、模型面板的环境变量行）、
#: **U22**（导入智能体的弹窗 + 入口解禁）、**U30**（更新面板：真的「检查更新」按钮、三态结果行、
#: 升级命令、版本去掉过期的 `· M4`；`UPDATE_SCRIPT` 拼进 `SCRIPT`）、**U28**（审批规则编辑器：
#: 规则列表 + 内联表单 + 有效/无效提示）、**U27**（通用 pane 的本机身份编辑器 + 工作区 pane 的
#: checkout 上限数字设置：`settings.py` 的样式/标记/脚本，`boot.py` 的第三个回调参数）、
#: **U25**（连接应用的弹窗 + 页脚解禁）、**U26**（设置 → 通用 → 数据的导出 / 导入：真按钮 +
#: 路径输入 + 状态行，M5 标签摘掉）、**U29**（最后一片：聊天段两个原开关的标记 + 四键偏好属性 +
#: `.rkb-img` 占位符样式 + 流式守卫 / Q03 缓冲修复）。最后一片合并后，整页不再有任何 M5 标签。
#: 上面是 #167 的五个切片合并后的页面（U30 + U28 + U27 + U26 + U29），哈希统一在合并后重算一次。
#: 哈希随每一刀一起更新；它们守的是「页面 = 这些段，且今天渲染出来的就是这份字节」，所以每次
#: 有意改页面都**必须**同时改这里。
INDEX_SHA256 = "77f9cea610fd27dfec620cf627a214525f992a7d9e3e0f410090083c79548fe0"
RENDERED_SHA256 = "e31417ac969e43ad11f5a3e8c9198096457f0e03e2a28f7ffd827ed7fdfd7fc0"

EXPECTED = (
    (shell, "HEAD"),
    # U21b 追加：轨迹面板的样式（紧跟在 head 之后，浏览器按 "in head" 规则收进 head）。
    (trace, "STYLE"),
    # U07-S19 追加：密度 / 工具活动的两条全局规则（同一套 "after head" 收进 head）。
    (settings, "STYLE"),
    # U24 追加：工具行的拒绝/失败/取消三种颜色 + 结算后的一行审批卡（同一套 "after head"）。
    (chat, "STYLE"),
    # U22 追加：导入智能体的样式（同一套 "after head" 规则收进 head）。
    (importer, "STYLE"),
    # U25 追加：连接应用弹窗的样式（同一套 "after head" 规则收进 head）。
    (connect, "STYLE"),
    (shell, "BODY_OPEN"),
    (chat, "VIEWS"),
    (repo, "VIEW"),
    (inbox, "VIEW"),
    (shell, "WORKBENCH"),
    (settings, "DIALOGS"),
    # U22 追加：导入智能体弹窗（居中弹窗语言复用 settings 的那一套）。
    (importer, "DIALOGS"),
    # U25 追加：连接应用弹窗（复用 settings 的居中弹窗语言）。
    (connect, "DIALOGS"),
    (settings, "MODALS"),
    (boot, "OPEN"),
    (shell, "SCRIPT"),
    (repo, "SCRIPT"),
    (submission, "SCRIPT"),
    (chat, "SCRIPT"),
    (trace, "SCRIPT"),
    (motion, "SCRIPT"),
    # U22 追加：导入智能体的弹窗脚本（在 motion 之后：复用 openDialog/closeDialog/toast）。
    (importer, "SCRIPT"),
    # U25 追加：连接应用的弹窗脚本（在 importer 之后：复用 openDialog/closeDialog/toast）。
    (connect, "SCRIPT"),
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
        # U07-S19: the served page carries a wall-clock preview, so the hash needs a fixed
        # epoch — otherwise it would change every second and pin nothing.
        now=1_700_000_000,
    )
    assert hashlib.sha256(page.encode()).hexdigest() == RENDERED_SHA256
