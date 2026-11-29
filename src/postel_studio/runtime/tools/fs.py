"""The three filesystem tools (R04 D6): ``fs.read``, ``fs.write``, ``fs.patch``.

All three resolve their path through
:func:`~postel_studio.runtime.tools.workspace.resolve_workspace_path` before touching the
disk, refuse binary files, and cap what they return or write at the effective ceiling.
``fs.patch`` is **exact replacement** (R04 D7): ``old`` must occur exactly once, so a patch can
never land at the wrong place silently.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from postel_studio.runtime.tools.types import ToolContext, ToolError, ToolOutput
from postel_studio.runtime.tools.workspace import (
    is_binary_file,
    read_text_capped,
    resolve_workspace_path,
    write_text_atomic,
)


def read(arguments: Mapping[str, object], context: ToolContext) -> ToolOutput:
    """``fs.read {path, max_bytes?}`` — return the file text, capped and truncation-marked."""
    path, relative = resolve_workspace_path(context.root, arguments["path"])
    limit = context.max_output_bytes
    requested = arguments.get("max_bytes")
    if isinstance(requested, int) and not isinstance(requested, bool):
        limit = min(limit, requested)
    if not path.exists():
        raise ToolError("not_found", "file does not exist")
    if path.is_dir():
        raise ToolError("is_directory", "path is a directory")
    text, truncated = read_text_capped(path, limit)
    return ToolOutput(
        content=text,
        result={"path": relative, "bytes": len(text.encode("utf-8")), "truncated": truncated},
    )


def write(arguments: Mapping[str, object], context: ToolContext) -> ToolOutput:
    """``fs.write {path, content}`` — create or overwrite a text file atomically."""
    path, relative = resolve_workspace_path(context.root, arguments["path"])
    content = cast(str, arguments["content"])
    if len(content.encode("utf-8")) > context.max_output_bytes:
        raise ToolError("output_too_large", "content exceeds the tool output limit")
    if path.exists():
        if path.is_dir():
            raise ToolError("is_directory", "path is a directory")
        if is_binary_file(path):
            raise ToolError("binary_file", "refusing to overwrite a binary file")
    written = write_text_atomic(path, content)
    return ToolOutput(
        content=f"wrote {written} bytes to {relative}",
        result={"path": relative, "bytes_written": written},
    )


def patch(arguments: Mapping[str, object], context: ToolContext) -> ToolOutput:
    """``fs.patch {path, old, new}`` — replace the one exact occurrence of ``old`` with ``new``."""
    path, relative = resolve_workspace_path(context.root, arguments["path"])
    old = cast(str, arguments["old"])
    new = cast(str, arguments["new"])
    if old == new:
        raise ToolError("patch_mismatch", "old and new text are identical")
    if not path.exists():
        raise ToolError("not_found", "file does not exist")
    if path.is_dir():
        raise ToolError("is_directory", "path is a directory")
    text, truncated = read_text_capped(path, context.max_output_bytes)
    if truncated:
        raise ToolError("output_too_large", "file is larger than the tool limit")
    occurrences = text.count(old)
    if occurrences == 0:
        raise ToolError("patch_mismatch", "old text was not found in the file")
    if occurrences > 1:
        raise ToolError(
            "patch_ambiguous",
            "old text occurs more than once; include more context so it is unique",
        )
    updated = text.replace(old, new, 1)
    if len(updated.encode("utf-8")) > context.max_output_bytes:
        raise ToolError("output_too_large", "patched file would exceed the tool output limit")
    write_text_atomic(path, updated)
    return ToolOutput(
        content=f"patched {relative} (1 replacement)",
        result={"path": relative, "replacements": 1},
    )


__all__ = ["patch", "read", "write"]
