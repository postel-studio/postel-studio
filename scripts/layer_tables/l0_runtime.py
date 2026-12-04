"""L0_RUNTIME · C06 拆分出的层登记数据（键 = 相对 src/postel_studio/ 的路径）。"""

from __future__ import annotations

from layer_tables.rules import (
    _RUNTIME_FORBIDDEN,
    _RUNTIME_PURE_FORBIDDEN,
    _RUNTIME_TOOLS_FORBIDDEN,
    _RUNTIME_TOOLS_PURE_FORBIDDEN,
)

LAYERS_L0_RUNTIME: dict[str, tuple[str, ...]] = {
    # ---- R01/R02/R03：原生 runtime（L0；R01 纯契约，R02 provider seam，R03 turn loop）----
    # 纯模块：不认识任何上层，也不许自己起子进程、碰 SQLite、框架或网络（R02 D8）；
    # R03 的 loop 只注入 provider/executor/gate，自己不碰 IO（R03 A9）。
    "runtime/__init__.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/contract.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/events.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/providers.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/registry.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/fake.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/stub.py": _RUNTIME_PURE_FORBIDDEN,
    # R03：turn loop + streaming。纯模块（只注入 provider/executor/gate，自己不碰 IO/网络）。
    "runtime/loop.py": _RUNTIME_PURE_FORBIDDEN,
    # R07：重试预算是纯算术（G04 同款纪律）——只 import 标准库 random 与 provider 错误码。
    "runtime/retry.py": _RUNTIME_PURE_FORBIDDEN,
    # R05：审批判定 + parking 通道（纯：只 import stdlib 与本包 contract/events）。
    "runtime/approvals.py": _RUNTIME_PURE_FORBIDDEN,
    # R06：store 接缝 / transcript 编解码 / 压缩规划 / session 编排——全部纯模块（IO 只在
    # `storage/run_store.py` 这一个文件里）。
    "runtime/store.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/transcript.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/compaction.py": _RUNTIME_PURE_FORBIDDEN,
    "runtime/session.py": _RUNTIME_PURE_FORBIDDEN,
    # 唯一允许 import 网络栈的 runtime 文件（OpenAI Chat Completions 适配器，doc 16 §4）。
    # 它仍然不许碰任何上层：调用方（R03 起的 app/调度器）负责注入，不是反向 import。
    "runtime/openai_chat.py": _RUNTIME_FORBIDDEN,
    # R04：工具子包（第二个 IO 边界）。`runtime/__init__.py` **不许** import 它——组合根显式
    # import `postel_studio.runtime.tools`（`tests/test_runtime_purity.py` 用子进程探针证明）。
    "runtime/tools/__init__.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/types.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/schema.py": _RUNTIME_TOOLS_PURE_FORBIDDEN,
    "runtime/tools/workspace.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/process.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/fs.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/exec.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/git.py": _RUNTIME_TOOLS_FORBIDDEN,
    "runtime/tools/registry.py": _RUNTIME_TOOLS_FORBIDDEN,
}
