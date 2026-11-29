"""Shared value types of the runtime's native tool surface (R04; doc 16 §5).

Pure data: this module imports no IO module and performs no IO. It exists so the tool handlers
(:mod:`~postel_studio.runtime.tools.fs` / `.exec` / `.git`), the confinement helpers and the
registry can share one vocabulary without importing each other (which would create a cycle).

The error tokens in :data:`TOOL_ERROR_CODES` are **tool-result tokens, not 07 §1.3 frame error
codes**: no HTTP route or WS frame exists in this slice, and the runtime's own `run.error` code
namespace stays R02/R03's `provider_*` (R03 D7).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

from postel_studio.runtime.loop import ToolOutcome

# Closed vocabulary of `ToolResult.result["error"]` values (R04 D11). `tests/test_runtime_tools.py`
# asserts every emitted token belongs to this set; adding one without updating the spec + test is
# the same class of contract break as inventing an API error code.
TOOL_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "unknown_tool",
        "invalid_arguments",
        "path_outside_workspace",
        "not_found",
        "is_directory",
        "binary_file",
        "patch_mismatch",
        "patch_ambiguous",
        "output_too_large",
        "command_denied",
        "command_not_found",
        "timeout",
        "git_failed",
        "tool_failed",
        "audit_unavailable",
    }
)


class ToolError(Exception):
    """A tool failure that becomes an ``error`` :class:`ToolResult` (never escapes the registry).

    ``message`` is a static, safe phrase built by the handler (never a provider or file body);
    ``detail`` is optional model-facing extra context (e.g. the partial output of a timed-out
    command); ``extra`` adds structured facts to the result mapping (e.g. ``{"truncated": True}``).
    The audit entry records only the token — never the message, detail or arguments.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        detail: str | None = None,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail
        self.extra: dict[str, Any] = dict(extra) if extra is not None else {}


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolContext:
    """What one tool call is allowed to know about its run (R04 D2/D9).

    ``root`` is the already-resolved worktree root; ``max_output_bytes`` is the **effective**
    ceiling for this call (``min(descriptor, registry)``); ``timeout_seconds`` comes from the
    descriptor's ``timeout_ms`` and is the ceiling an argument may only shorten.
    """

    root: Path
    max_output_bytes: int
    timeout_seconds: float


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolOutput:
    """A handler's successful return value; the registry caps it and turns it into a ToolResult."""

    content: str
    result: dict[str, Any]
    state: ToolOutcome = "ok"


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditEntry:
    """One audited tool call (R04 D10). Carries a hash, never the arguments themselves."""

    kind: str
    tool: str
    call_id: str
    args_hash: str
    state: ToolOutcome
    result_bytes: int
    truncated: bool
    duration_ms: int


class AuditSink(Protocol):
    """The audit seam (R04 D10); the DB writer arrives in R06/R08.

    Async because the eventual implementation writes SQLite from the same event loop; the registry
    awaits it after the tool ran (or after rejecting it) and stops the call with an
    ``audit_unavailable`` error result if it raises.
    """

    async def record(self, entry: AuditEntry) -> None:
        """Persist one audit entry; raising is reported as an error result, never as a crash."""
        ...


__all__ = [
    "TOOL_ERROR_CODES",
    "AuditEntry",
    "AuditSink",
    "ToolContext",
    "ToolError",
    "ToolOutput",
]
