"""The runtime's native tool surface (R04; doc 16 §5) — its **second explicit IO boundary**.

The runtime package as a whole stays pure (R01 D9 / R02 D8): model calls go through the injected
``ModelProvider``, approvals through ``ApprovalGate``. Tools are the one place where IO must
happen, so this subpackage is where it lives — and only here:

* ``types.py`` — shared value types (no IO import); the closed error-token vocabulary;
* ``schema.py`` — the JSON-Schema subset the registry really enforces (pure);
* ``workspace.py`` — ``realpath`` confinement, capped text read and atomic write
  (``pathlib``/``os``);
* ``process.py`` — the only process-spawning shell: literal argv, ``shell=False``, timeout,
  byte cap, hardened environment;
* ``fs.py`` / ``exec.py`` / ``git.py`` — the six M1 native tool handlers;
* ``registry.py`` — ``ToolRegistry`` (the R03 ``ToolExecutor`` implementation), descriptors and the
  injected ``AuditSink``.

**Import rule (R04 D1):** ``import postel_studio.runtime`` must not import this package — the
composition root (R05/R06/R08) imports ``postel_studio.runtime.tools`` explicitly when it wants
filesystem and process capability. ``tests/test_runtime_purity.py`` proves both halves, and
``scripts/gate-layers.py`` registers every file here with ``_RUNTIME_TOOLS_FORBIDDEN``.
"""

from postel_studio.runtime.tools.exec import DENIED_EXECUTABLES, MAX_ARGV_ITEMS
from postel_studio.runtime.tools.process import ENV_ALLOWLIST, ProcessOutput
from postel_studio.runtime.tools.registry import (
    DEFAULT_MAX_OUTPUT_BYTES,
    NATIVE_TOOL_NAMES,
    NATIVE_TOOLS,
    ToolRegistry,
    arguments_hash,
    cap_content,
)
from postel_studio.runtime.tools.schema import (
    SUPPORTED_KEYWORDS,
    ToolSchemaError,
    check_schema,
    validate_arguments,
)
from postel_studio.runtime.tools.types import (
    TOOL_ERROR_CODES,
    AuditEntry,
    AuditSink,
    ToolContext,
    ToolError,
    ToolOutput,
)
from postel_studio.runtime.tools.workspace import approval_path_resolver, resolve_workspace_path

__all__ = [
    "DEFAULT_MAX_OUTPUT_BYTES",
    "DENIED_EXECUTABLES",
    "ENV_ALLOWLIST",
    "MAX_ARGV_ITEMS",
    "NATIVE_TOOLS",
    "NATIVE_TOOL_NAMES",
    "SUPPORTED_KEYWORDS",
    "TOOL_ERROR_CODES",
    "AuditEntry",
    "AuditSink",
    "ProcessOutput",
    "ToolContext",
    "ToolError",
    "ToolOutput",
    "ToolRegistry",
    "ToolSchemaError",
    "approval_path_resolver",
    "arguments_hash",
    "cap_content",
    "check_schema",
    "resolve_workspace_path",
    "validate_arguments",
]
