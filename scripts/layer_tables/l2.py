"""L2 · C06 拆分出的层登记数据（键 = 相对 src/postel_studio/ 的路径）。"""

from __future__ import annotations

LAYERS_L2: dict[str, tuple[str, ...]] = {
    # ---- L2：进程生命周期，唯一拥有 socket / 信号 ----
    "api/server.py": (
        "postel_studio.api.repository",
        "postel_studio.web",
        "postel_studio.storage.db",
    ),
}
