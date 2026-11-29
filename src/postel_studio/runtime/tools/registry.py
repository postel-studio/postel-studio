"""The native tool registry: descriptors, dispatch, caps and the audit seam (R04, doc 16 §5).

:class:`ToolRegistry` implements R03's :class:`~postel_studio.runtime.loop.ToolExecutor` seam with
the six M1 native tools. It is bound to **one run's worktree** at construction (the executor
receives no request), resolves every path under it, validates arguments against a schema it can
actually enforce, runs the blocking handler off the event loop, caps the result honestly and
records exactly one :class:`~postel_studio.runtime.tools.types.AuditEntry` per handled call.

The registry never raises from :meth:`ToolRegistry.execute`: unknown tools, schema violations, path
escapes, process failures and handler exceptions all become typed ``error`` results the model can
read and recover from (R03 D4). The R03 loop's own guard is a second belt.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, cast

from postel_studio.runtime.contract import RunRequest, ToolDescriptor
from postel_studio.runtime.events import Risk
from postel_studio.runtime.loop import TRUNCATION_MARKER, ToolCall, ToolOutcome, ToolResult
from postel_studio.runtime.tools.exec import run as run_command
from postel_studio.runtime.tools.fs import patch as patch_file
from postel_studio.runtime.tools.fs import read as read_file
from postel_studio.runtime.tools.fs import write as write_file
from postel_studio.runtime.tools.git import diff as git_diff
from postel_studio.runtime.tools.git import status as git_status
from postel_studio.runtime.tools.schema import check_schema, validate_arguments
from postel_studio.runtime.tools.types import (
    AuditEntry,
    AuditSink,
    ToolContext,
    ToolError,
    ToolOutput,
)

# Default run-level cap; `ToolRegistry.from_request` takes `RunRequest.limits.max_tool_output_bytes`
# instead. A per-descriptor `max_output_bytes` can only lower the effective ceiling.
DEFAULT_MAX_OUTPUT_BYTES: Final = 65_536
NATIVE_TOOL_NAMES: Final[frozenset[str]] = frozenset(
    {"fs.read", "fs.write", "fs.patch", "exec.run", "git.status", "git.diff"}
)
TOOL_FAILED_MESSAGE: Final = "tool execution failed"
AUDIT_UNAVAILABLE_MESSAGE: Final = "tool audit is unavailable"

# Every schema below is written inside the subset `schema.py` enforces (R04 D4), and every tool sets
# `additionalProperties: false`: a mistyped argument is an error, never silently ignored.
FS_READ_SCHEMA: Final[Mapping[str, object]] = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "minLength": 1, "maxLength": 4096},
        "max_bytes": {"type": "integer", "minimum": 1},
    },
    "required": ["path"],
    "additionalProperties": False,
}
FS_WRITE_SCHEMA: Final[Mapping[str, object]] = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "minLength": 1, "maxLength": 4096},
        "content": {"type": "string"},
    },
    "required": ["path", "content"],
    "additionalProperties": False,
}
FS_PATCH_SCHEMA: Final[Mapping[str, object]] = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "minLength": 1, "maxLength": 4096},
        "old": {"type": "string", "minLength": 1},
        "new": {"type": "string"},
    },
    "required": ["path", "old", "new"],
    "additionalProperties": False,
}
EXEC_RUN_SCHEMA: Final[Mapping[str, object]] = {
    "type": "object",
    "properties": {
        "argv": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 8192},
        },
        "cwd": {"type": "string", "minLength": 1, "maxLength": 4096},
        "timeout_ms": {"type": "integer", "minimum": 1},
    },
    "required": ["argv"],
    "additionalProperties": False,
}
GIT_STATUS_SCHEMA: Final[Mapping[str, object]] = {"type": "object", "additionalProperties": False}
GIT_DIFF_SCHEMA: Final[Mapping[str, object]] = {
    "type": "object",
    "properties": {
        "staged": {"type": "boolean"},
        "path": {"type": "string", "minLength": 1, "maxLength": 4096},
    },
    "required": [],
    "additionalProperties": False,
}

type ToolHandler = Callable[[Mapping[str, object], ToolContext], ToolOutput]


@dataclass(frozen=True, slots=True)
class _NativeTool:
    """One registered tool: its frozen descriptor plus the blocking handler the registry runs."""

    descriptor: ToolDescriptor
    handler: ToolHandler


def _descriptor(
    name: str,
    description: str,
    *,
    category: str,
    risk: Risk,
    idempotent: bool,
    timeout_ms: int,
    max_output_bytes: int,
    schema: Mapping[str, object],
) -> ToolDescriptor:
    return ToolDescriptor(
        name=name,
        description=description,
        input_schema=schema,
        category=category,
        risk=risk,
        idempotent=idempotent,
        timeout_ms=timeout_ms,
        max_output_bytes=max_output_bytes,
        source="native",
    )


# Registration order is the order the model is offered (and the order `descriptors()` returns).
NATIVE_TOOLS: Final[tuple[_NativeTool, ...]] = (
    _NativeTool(
        _descriptor(
            "fs.read",
            "Read a UTF-8 text file under the worktree root.",
            category="fs",
            risk="low",
            idempotent=True,
            timeout_ms=5000,
            max_output_bytes=65_536,
            schema=FS_READ_SCHEMA,
        ),
        read_file,
    ),
    _NativeTool(
        _descriptor(
            "fs.write",
            "Create or overwrite a UTF-8 text file under the worktree root.",
            category="fs",
            risk="medium",
            idempotent=True,
            timeout_ms=5000,
            max_output_bytes=262_144,
            schema=FS_WRITE_SCHEMA,
        ),
        write_file,
    ),
    _NativeTool(
        _descriptor(
            "fs.patch",
            "Replace the single exact occurrence of `old` with `new` in a text file.",
            category="fs",
            risk="medium",
            idempotent=False,
            timeout_ms=5000,
            max_output_bytes=262_144,
            schema=FS_PATCH_SCHEMA,
        ),
        patch_file,
    ),
    _NativeTool(
        _descriptor(
            "exec.run",
            "Run a literal argv array with the worktree as the working directory.",
            category="exec",
            risk="high",
            idempotent=False,
            timeout_ms=30_000,
            max_output_bytes=65_536,
            schema=EXEC_RUN_SCHEMA,
        ),
        run_command,
    ),
    _NativeTool(
        _descriptor(
            "git.status",
            "Read-only `git status --porcelain` of the worktree.",
            category="git",
            risk="low",
            idempotent=True,
            timeout_ms=5000,
            max_output_bytes=65_536,
            schema=GIT_STATUS_SCHEMA,
        ),
        git_status,
    ),
    _NativeTool(
        _descriptor(
            "git.diff",
            "Read-only unified diff of the worktree against the index (or --cached).",
            category="git",
            risk="low",
            idempotent=True,
            timeout_ms=10_000,
            max_output_bytes=262_144,
            schema=GIT_DIFF_SCHEMA,
        ),
        git_diff,
    ),
)


class ToolRegistry:
    """The R03 ``ToolExecutor`` implementation for the M1 native tool surface (R04).

    One registry per run: the worktree root and the run's output cap are constructor state because
    ``ToolExecutor.execute(call)`` has no request to read them from. ``audit`` is injected so
    R06/R08 can wire the `audit_log` table without this module knowing about storage.
    """

    def __init__(
        self,
        workspace: str | Path,
        *,
        audit: AuditSink,
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    ) -> None:
        if max_output_bytes < 1:
            raise ValueError("max_output_bytes must be at least 1")
        root = Path(workspace).resolve()
        if not root.is_dir():
            raise ValueError("workspace root is not a directory")
        for tool in NATIVE_TOOLS:
            check_schema(tool.descriptor.input_schema)
        self._root = root
        self._audit = audit
        self._max_output_bytes = max_output_bytes
        self._tools: dict[str, _NativeTool] = {tool.descriptor.name: tool for tool in NATIVE_TOOLS}
        if set(self._tools) != NATIVE_TOOL_NAMES:  # pragma: no cover - registration drift guard
            raise AssertionError("NATIVE_TOOL_NAMES and NATIVE_TOOLS disagree")

    @classmethod
    def from_request(cls, request: RunRequest, *, audit: AuditSink) -> ToolRegistry:
        """Bind a registry to one run: worktree root + the run's tool output cap (R04 D2)."""
        return cls(
            request.workspace.path,
            audit=audit,
            max_output_bytes=request.limits.max_tool_output_bytes,
        )

    @property
    def root(self) -> Path:
        """The resolved worktree root every path is confined to."""
        return self._root

    def descriptors(self) -> tuple[ToolDescriptor, ...]:
        """The tools to offer the model, in stable order (feeds ``RunRequest.tools``)."""
        return tuple(tool.descriptor for tool in NATIVE_TOOLS)

    def descriptor(self, name: str) -> ToolDescriptor | None:
        """Look one descriptor up by name (R05's rule matcher consumes these fields)."""
        tool = self._tools.get(name)
        return None if tool is None else tool.descriptor

    async def execute(self, call: ToolCall) -> ToolResult:
        """Execute one approved call; every failure is an ``error`` result, never an exception."""
        started = time.monotonic()
        if not isinstance(call.input, Mapping):
            return await self._finish(
                call,
                {},
                "error",
                "tool call arguments are not an object",
                {"error": "invalid_arguments"},
                started,
                self._max_output_bytes,
            )
        arguments = cast("Mapping[str, object]", call.input)
        tool = self._tools.get(call.name)
        if tool is None:
            return await self._finish(
                call,
                arguments,
                "error",
                "unknown tool",
                {"error": "unknown_tool"},
                started,
                self._max_output_bytes,
            )
        try:
            validate_arguments(tool.descriptor.input_schema, arguments)
        except ToolError as error:
            return await self._finish(
                call,
                arguments,
                "error",
                error.message,
                {"error": error.code},
                started,
                self._max_output_bytes,
            )
        context = ToolContext(
            root=self._root,
            max_output_bytes=min(self._max_output_bytes, tool.descriptor.max_output_bytes),
            timeout_seconds=tool.descriptor.timeout_ms / 1000.0,
        )
        try:
            output = await asyncio.to_thread(tool.handler, arguments, context)
        except ToolError as error:
            content = error.message if error.detail is None else f"{error.message}\n{error.detail}"
            return await self._finish(
                call,
                arguments,
                "error",
                content,
                {"error": error.code, **error.extra},
                started,
                context.max_output_bytes,
            )
        except Exception:
            return await self._finish(
                call,
                arguments,
                "error",
                TOOL_FAILED_MESSAGE,
                {"error": "tool_failed"},
                started,
                context.max_output_bytes,
            )
        return await self._finish(
            call,
            arguments,
            output.state,
            output.content,
            dict(output.result),
            started,
            context.max_output_bytes,
        )

    async def _finish(
        self,
        call: ToolCall,
        arguments: Mapping[str, object],
        state: ToolOutcome,
        content: str,
        result: dict[str, Any],
        started: float,
        limit: int,
    ) -> ToolResult:
        """Cap the content, record exactly one audit entry, and return the typed result."""
        capped, truncated = cap_content(content, limit)
        truncated = truncated or result.get("truncated") is True
        if truncated and not capped.endswith(TRUNCATION_MARKER):
            capped += TRUNCATION_MARKER
        entry = AuditEntry(
            kind="tool_call",
            tool=call.name,
            call_id=call.call_id,
            args_hash=arguments_hash(arguments),
            state=state,
            result_bytes=len(capped.encode("utf-8")),
            truncated=truncated,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        try:
            await self._audit.record(entry)
        except Exception:
            # An audit trail that cannot be written is a failed call, not a silent success.
            return ToolResult(
                content=AUDIT_UNAVAILABLE_MESSAGE,
                state="error",
                result={"error": "audit_unavailable"},
            )
        return ToolResult(content=capped, state=state, result=result)


def cap_content(text: str, limit: int) -> tuple[str, bool]:
    """Truncate ``text`` to at most ``limit`` UTF-8 bytes, marking it with the loop's marker.

    Decoding happens before cutting, so a multi-byte character is never split; the marker is
    appended (and may exceed the ceiling by its own length) exactly like R03's loop truncation.
    """
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text, False
    return encoded[:limit].decode("utf-8", "ignore") + TRUNCATION_MARKER, True


def arguments_hash(arguments: Mapping[str, object]) -> str:
    """Stable SHA-256 of the arguments for the audit trail — the raw text never leaves the call.

    Canonical JSON (sorted keys, no whitespace, ASCII escapes) makes equal arguments hash equally;
    ``default=str`` keeps the function total for exotic values. Only the digest is stored.
    """
    payload = json.dumps(
        arguments,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


__all__ = [
    "DEFAULT_MAX_OUTPUT_BYTES",
    "NATIVE_TOOLS",
    "NATIVE_TOOL_NAMES",
    "ToolRegistry",
    "arguments_hash",
    "cap_content",
]
