"""L4 · C06 拆分出的层登记数据（键 = 相对 src/postel_studio/ 的路径）。"""

from __future__ import annotations

LAYERS_L4: dict[str, tuple[str, ...]] = {
    # ---- L4：页面（被 app import，自己不许反向 import api）----
    # C13：页面从单个 `assets.py` 按截面拆成 `web/assets/` 包（`sections.py` 拼回同一个字符串）。
    # 层纪律一字未改：整包只许用标准库、同包模块与向下的 `domain`（纯词汇），**不许**反向
    # import `postel_studio.api`（错误文案表由 `app.py` 注入，web 不 import api）。
    # U07-S19：`__init__.py` 读 `domain.protocol` 的四个偏好常量/闭集——那是 L0 词汇，
    # 让"默认值"只有一份，而不是在页面里再抄一遍。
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
    # U22：导入智能体的弹窗（HTML + 脚本）。同一条 L4 纪律：数据只走帧，不反向 import api。
    "web/assets/importer.py": ("postel_studio.api",),
    "web/assets/connect.py": ("postel_studio.api",),
    # U07-S19：设置面板的日期/时间格式（纯函数）。只 import 标准库 `zoneinfo`；
    # 单独成模块是为了让"用显式 epoch 单测格式化"与页面渲染分离。
    "web/walltime.py": ("postel_studio.api",),
}
