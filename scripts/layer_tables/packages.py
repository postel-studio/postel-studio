"""PACKAGES · C06 拆分出的层登记数据（键 = 相对 src/postel_studio/ 的路径）。"""

from __future__ import annotations

LAYERS_PACKAGES: dict[str, tuple[str, ...]] = {
    # ---- 包入口与包标记：登记为「不设 forbiddin 列表」，但必须被登记 ----
    "__init__.py": (),
    "storage/__init__.py": (),
    "domain/__init__.py": (),
    "gitops/__init__.py": (),
    "api/__init__.py": (),
    "web/__init__.py": (),
    "remote/__init__.py": (),
}
