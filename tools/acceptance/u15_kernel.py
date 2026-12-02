#!/usr/bin/env python3
"""U15 验收用的内核启动器：真内核，只把**文件夹选择器**换成一个固定答案。

为什么需要它：`repo.pick` 在生产里调系统对话框（zenity / osascript / PowerShell），而验收跑在
没有桌面的机器上——真对话框既点不了，也会把整条脚本拖到 180 s 超时。产品为此留了唯一的注入点
`create_app(directory_picker=…)`；本启动器就是那个接缝的验收用法，和 `scripts/accept_kernel.py`
对 `provider_factory` 做的事一模一样：仍然调产品的 `server.serve()`（抢锁 / 分端口 / 写
server.json / 装信号处理全部同一条路径），只把 `create_app` 包一层。

**这不是产品后门**：`directory_picker` 是构造函数的普通参数，默认真对话框；这里注入的是一个
只在本进程里存在、由 `POSTEL_ACCEPT_PICK` 给值的假实现。

用法（由 `tools/acceptance/u15_repo_picker.mjs` 以子进程方式拉起）：

    POSTEL_ACCEPT_PICK=/home/…/code/with-origin python tools/acceptance/u15_kernel.py serve --port 0
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

from postel_studio import native_dialog  # noqa: E402
from postel_studio.api import server as server_module  # noqa: E402


class _FixedPicker:
    """Answers with the path in `POSTEL_ACCEPT_PICK` — a human would have to click otherwise."""

    def __init__(self, path: str) -> None:
        self._path = path

    def pick(self) -> native_dialog.PickResult:
        return native_dialog.PickResult(path=self._path)


def _install() -> None:
    path = os.environ.get("POSTEL_ACCEPT_PICK", "")
    if not path or not Path(path).is_absolute():
        raise SystemExit("POSTEL_ACCEPT_PICK 必须是一个绝对路径")
    picker = _FixedPicker(path)
    original = server_module.create_app

    def create_app(ws_path: str, **kwargs: Any) -> Any:
        kwargs.setdefault("directory_picker", picker)
        return original(ws_path, **kwargs)

    server_module.create_app = create_app  # type: ignore[assignment]


def main(argv: list[str]) -> int:
    _install()
    from postel_studio import main as cli_main

    return int(cli_main(argv))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
