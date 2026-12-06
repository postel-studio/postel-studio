"""L4 · C06 拆分出的层登记数据（键 = 相对 src/postel_studio/ 的路径）。"""

from __future__ import annotations

LAYERS_L4: dict[str, tuple[str, ...]] = {
    # ---- L4：页面（被 app import，自己不许反向 import api）----
    # C13：页面从单个 `assets.py` 按截面拆成 `web/assets/` 包（`sections.py` 拼回同一个字符串）。
    # 层纪律一字未改：整包只许用标准库与同包模块，**不许**反向 import `postel_studio.api`
    # （错误文案表由 `app.py` 注入，web 不 import api）。
    "web/assets/__init__.py": ("postel_studio.api",),
    "web/assets/sections.py": ("postel_studio.api",),
    "web/assets/shell.py": ("postel_studio.api",),
    "web/assets/chat.py": ("postel_studio.api",),
    "web/assets/repo.py": ("postel_studio.api",),
    "web/assets/inbox.py": ("postel_studio.api",),
    "web/assets/settings.py": ("postel_studio.api",),
    "web/assets/submission.py": ("postel_studio.api",),
    "web/assets/motion.py": ("postel_studio.api",),
    "web/assets/boot.py": ("postel_studio.api",),
    # U21b：轨迹面板（第六个右栏页签 + JSONL 导出的页面一侧）。同一条 L4 纪律：只用标准库
    # 与同包模块，不反向 import `api`（数据只走帧）。
    "web/assets/trace.py": ("postel_studio.api",),
}
