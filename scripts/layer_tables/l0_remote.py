"""L0_REMOTE · C06 拆分出的层登记数据（键 = 相对 src/postel_studio/ 的路径）。"""

from __future__ import annotations

from layer_tables.rules import (
    _MARKERS_PURE_FORBIDDEN,
    _MARKERS_STORE_FORBIDDEN,
    _PRP_LEAF_FORBIDDEN,
    _PRP_LOCAL_FORBIDDEN,
    _PRP_PURE_FORBIDDEN,
    _SECURITY_INIT_FORBIDDEN,
    _SECURITY_REDACT_FORBIDDEN,
    _SECURITY_VAULT_FORBIDDEN,
)

LAYERS_L0_REMOTE: dict[str, tuple[str, ...]] = {
    # ---- G01：PRP（远端兼容层）----
    # 这一刀是 **IO 自由的叶子包**：types/errors 连包内模块都不 import（禁止前缀就是
    # `postel_studio` 本身），pagination 只允许往下碰 remote.errors，adapter/fake 再往下一层。
    # 网关/框架/子进程/sqlite/socket 一并禁止——PRP 是纯数据与纯接口，G02 引入网络时才按
    # 02-layers 重新裁决这一层。
    "remote/types.py": _PRP_PURE_FORBIDDEN,
    "remote/errors.py": _PRP_PURE_FORBIDDEN,
    "remote/pagination.py": _PRP_LEAF_FORBIDDEN,
    "remote/adapter.py": _PRP_LEAF_FORBIDDEN,
    "remote/fake.py": _PRP_LEAF_FORBIDDEN,
    # G06：唯一起本地 git 子进程的 PRP 文件（第三档，见上面的注释）。
    "remote/local.py": _PRP_LOCAL_FORBIDDEN,
    # ---- G02：本地 vault + 凭据脱敏（L0 叶子，网络只到 adapter/vault 之外的模块）----
    "security/__init__.py": _SECURITY_INIT_FORBIDDEN,
    "security/redact.py": _SECURITY_REDACT_FORBIDDEN,
    "security/vault.py": _SECURITY_VAULT_FORBIDDEN,
    # ---- G05：marker 序列化/解析/信任/墓碑渲染 ----
    # 五个纯文件共用 `_MARKERS_PURE_FORBIDDEN`；`store.py` 是唯一的存储边界（D03 的两张表）。
    "markers/__init__.py": _MARKERS_PURE_FORBIDDEN,
    "markers/tokens.py": _MARKERS_PURE_FORBIDDEN,
    "markers/serializer.py": _MARKERS_PURE_FORBIDDEN,
    "markers/parser.py": _MARKERS_PURE_FORBIDDEN,
    "markers/trust.py": _MARKERS_PURE_FORBIDDEN,
    "markers/render.py": _MARKERS_PURE_FORBIDDEN,
    "markers/store.py": _MARKERS_STORE_FORBIDDEN,
    # U08：页面用的渲染模型（JSON）。与五个纯文件同一档：它只组合 parse/render，不许认识存储、
    # 框架或 api——页面通过 `message.bodyModel` 拿到它，这是「服务端决定分段与信任」的唯一出口。
    "markers/view.py": _MARKERS_PURE_FORBIDDEN,
}
