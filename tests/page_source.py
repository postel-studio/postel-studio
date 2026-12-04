"""C13：页面源码的读取口。

页面不再是单个 `web/assets.py`，而是 `web/assets/` 包里按截面切开的若干模块
（`sections.py` 拼回 `INDEX_HTML`）。这些测试读的是**源文件文本**——用来找 JS/HTML 片段、
给反向注入当靶子——不是 `INDEX_HTML` 的**值**：值里的转义序列（`\\n`）与源码不同，按源码
片段断言是既有测试的口径，这里不改变它。

`postel_studio.web.assets.__file__` 指向**实际加载**的那个包（反向验证会把 `PYTHONPATH` 指到
`src/` 的副本），所以注入改到的模块，这里读到的就是改过的文本。
"""

from __future__ import annotations

from pathlib import Path

from postel_studio.web import assets


def page_source_files() -> list[Path]:
    """页面各段所在的源文件（按文件名排序；`__init__` / `sections` 也含，无害）。"""
    return sorted(Path(assets.__file__).resolve().parent.glob("*.py"))


def page_source() -> str:
    """页面各段源码的拼接。用于 `in` / 正则断言与反向注入的读取。"""
    return "".join(path.read_text(encoding="utf-8") for path in page_source_files())
