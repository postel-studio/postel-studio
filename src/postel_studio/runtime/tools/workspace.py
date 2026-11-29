"""Worktree confinement and text-file helpers for the native tools (R04 D5).

One function answers "may this tool touch that path": :func:`resolve_workspace_path`. It rejects
early (non-string, empty, NUL byte, absolute path, any ``..`` segment) and then — the important
half — resolves the candidate with :meth:`pathlib.Path.resolve` (``realpath``) and requires the
**resolved** path to stay inside the resolved worktree root. A symlink planted inside the worktree
that points outside is therefore rejected even though its textual form looks contained.

The other helpers here are deliberately small and honest about failure: binary files are refused
(NUL in the sniff window, or invalid UTF-8), reads are capped at a byte ceiling and report
truncation, and writes go through a temporary file in the target directory plus ``os.replace`` so a
failure cannot leave a half-written file.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Final

from postel_studio.runtime.tools.types import ToolError

# How many leading bytes are inspected for a NUL byte when deciding "is this a binary file".
BINARY_SNIFF_BYTES: Final = 8192
# A pathological path string is not worth resolving; far above any real worktree path.
MAX_PATH_CHARS: Final = 4096
_WRITE_PREFIX: Final = ".postel-write-"


def resolve_workspace_path(root: Path, raw: object) -> tuple[Path, str]:
    """Resolve ``raw`` under the worktree ``root`` -> (resolved absolute path, relative path).

    ``root`` must already be resolved (the registry does that once at construction). The relative
    form is what result payloads report, so a tool never echoes a host-absolute path to the model.
    Every rejection is the same static message and the same token: the offending input is not
    echoed (05 §4.2) and is not written to the audit.
    """
    message = "path is outside the worktree"
    if not isinstance(raw, str) or not raw or len(raw) > MAX_PATH_CHARS or "\x00" in raw:
        raise ToolError("path_outside_workspace", message)
    if raw.startswith(("/", "\\")) or Path(raw).is_absolute():
        raise ToolError("path_outside_workspace", message)
    parts = Path(raw).parts
    if not parts or ".." in parts:
        raise ToolError("path_outside_workspace", message)
    candidate = root.joinpath(*parts)
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError, ValueError):
        raise ToolError("path_outside_workspace", message) from None
    if not resolved.is_relative_to(root):
        raise ToolError("path_outside_workspace", message)
    return resolved, resolved.relative_to(root).as_posix()


def read_text_capped(path: Path, max_bytes: int) -> tuple[str, bool]:
    """Read a UTF-8 text file, at most ``max_bytes``; return ``(text, truncated)``.

    Binary content is refused in two ways: a NUL byte in the sniff window, or bytes that are not
    valid UTF-8. A capped read may cut the file in the middle of a multi-byte character; up to
    three dangling bytes are trimmed until the prefix decodes, so a truncated read of a text file
    is never mistaken for a binary file.
    """
    with path.open("rb") as handle:
        data = handle.read(max_bytes + 1)
    if b"\x00" in data[:BINARY_SNIFF_BYTES]:
        raise ToolError("binary_file", "file is binary")
    payload = data[:max_bytes]
    truncated = len(data) > max_bytes
    if not truncated:
        try:
            return payload.decode("utf-8"), False
        except UnicodeDecodeError:
            raise ToolError("binary_file", "file is not valid UTF-8") from None
    for trim in range(0, 4):
        candidate = payload[: len(payload) - trim] if trim else payload
        try:
            return candidate.decode("utf-8"), True
        except UnicodeDecodeError:
            continue
    raise ToolError("binary_file", "file is not valid UTF-8") from None


def is_binary_file(path: Path) -> bool:
    """True when the first :data:`BINARY_SNIFF_BYTES` bytes contain a NUL byte."""
    with path.open("rb") as handle:
        return b"\x00" in handle.read(BINARY_SNIFF_BYTES)


def write_text_atomic(path: Path, text: str) -> int:
    """Write ``text`` to ``path`` atomically; return the number of bytes written.

    The temporary file lives in the destination directory (so ``os.replace`` stays on one
    filesystem), is created 0o600 and is removed on failure. Parent directories are created first —
    they are always under the worktree root, because ``path`` already came from
    :func:`resolve_workspace_path`.
    """
    data = text.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=_WRITE_PREFIX, suffix=".tmp")
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)
    return len(data)


def approval_path_resolver(root: Path) -> Callable[[object], str | None]:
    """Bind R04's confinement to R05's pure path-rule resolver (R05 D5).

    The approval gate may not resolve paths itself (``approvals.py`` is pure), so the composition
    root injects this callable: it returns the resolved relative posix path for a confined argument
    and ``None`` for anything R04 would reject (absolute, ``..``, NUL, non-string, symlink escape).
    ``None`` is what makes the gate deny an escaping path **before** any rule can approve it.
    """
    resolved_root = root.resolve()

    def resolve(raw: object) -> str | None:
        try:
            _, relative = resolve_workspace_path(resolved_root, raw)
        except ToolError:
            return None
        return relative

    return resolve


__all__ = [
    "BINARY_SNIFF_BYTES",
    "MAX_PATH_CHARS",
    "approval_path_resolver",
    "is_binary_file",
    "read_text_capped",
    "resolve_workspace_path",
    "write_text_atomic",
]
