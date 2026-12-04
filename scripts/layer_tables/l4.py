"""L4 · C06 拆分出的层登记数据（键 = 相对 src/postel_studio/ 的路径）。"""

from __future__ import annotations

LAYERS_L4: dict[str, tuple[str, ...]] = {
    # ---- L4：页面（被 app import，自己不许反向 import api）----
    "web/assets.py": ("postel_studio.api",),
}
