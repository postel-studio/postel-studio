"""The ``exec.run`` native tool (R04 D6/D8): a literal argv inside the worktree.

The tool never accepts a shell string. The command is a JSON array of strings, the working
directory is resolved under the worktree, the timeout can only shorten the descriptor's ceiling,
and the child environment is the hardened allow-list built by
:func:`~postel_studio.runtime.tools.process.clean_environment`. The executable deny-list below is a
**backstop against obvious privilege/host-level commands**, not the security boundary — R05's
approval policy is (doc 16 §5).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Final, cast

from postel_studio.runtime.tools.process import run_process
from postel_studio.runtime.tools.types import ToolContext, ToolError, ToolOutput
from postel_studio.runtime.tools.workspace import resolve_workspace_path

# Executables refused by the tool itself (matched on the lowercased basename, so `/usr/bin/sudo`
# and `sudo` are the same entry). Deliberately small: adding every dangerous command here would
# duplicate R05's rule matcher and create two sources of truth.
DENIED_EXECUTABLES: Final[frozenset[str]] = frozenset(
    {
        "sudo",
        "su",
        "doas",
        "pkexec",
        "mount",
        "umount",
        "mkfs",
        "shutdown",
        "reboot",
        "halt",
        "poweroff",
        "systemctl",
        "service",
        "modprobe",
        "insmod",
        "chroot",
        "nsenter",
    }
)
# A command line is data, not a script: cap the number of arguments (per-argument size is capped by
# the JSON schema) so a pathological call cannot make the audit/validation path expensive.
MAX_ARGV_ITEMS: Final = 64
_NUL: Final = "\x00"


def run(arguments: Mapping[str, object], context: ToolContext) -> ToolOutput:
    """``exec.run {argv, cwd?, timeout_ms?}`` — run a literal argv inside the worktree."""
    raw_argv = cast("list[object]", arguments["argv"])
    argv = [cast(str, item) for item in raw_argv]
    if not argv:
        raise ToolError("invalid_arguments", "argv must not be empty")
    if len(argv) > MAX_ARGV_ITEMS:
        raise ToolError("invalid_arguments", "argv has too many entries")
    for argument in argv:
        if not argument or _NUL in argument:
            raise ToolError("invalid_arguments", "argv entries must be non-empty strings")
    executable = Path(argv[0]).name.lower()
    if executable in DENIED_EXECUTABLES:
        raise ToolError("command_denied", "command is denied by the runtime")

    raw_cwd = arguments.get("cwd")
    if raw_cwd is None:
        cwd = context.root
    else:
        cwd, _ = resolve_workspace_path(context.root, raw_cwd)
    if not cwd.is_dir():
        raise ToolError("not_found", "working directory does not exist")

    timeout_ms = _effective_timeout_ms(arguments, context)
    output = run_process(
        argv,
        cwd=cwd,
        timeout_seconds=timeout_ms / 1000.0,
        max_bytes=context.max_output_bytes,
        merge_stderr=True,
    )
    content = f"exit_code: {output.exit_code}\n{output.stdout}"
    if output.timed_out:
        raise ToolError(
            "timeout",
            f"command timed out after {timeout_ms}ms",
            detail=content,
        )
    if output.truncated:
        raise ToolError(
            "output_too_large",
            "command output exceeded the tool limit; the process was killed",
            detail=content,
            extra={"truncated": True},
        )
    return ToolOutput(
        content=content,
        result={"exit_code": output.exit_code, "truncated": False, "timed_out": False},
        state="ok" if output.exit_code == 0 else "error",
    )


def _effective_timeout_ms(arguments: Mapping[str, object], context: ToolContext) -> int:
    """Descriptor ceiling in ms, shortened by ``timeout_ms`` when given (never extended)."""
    ceiling_ms = max(1, int(context.timeout_seconds * 1000))
    requested = arguments.get("timeout_ms")
    if isinstance(requested, int) and not isinstance(requested, bool):
        return min(max(1, requested), ceiling_ms)
    return ceiling_ms


__all__ = ["DENIED_EXECUTABLES", "MAX_ARGV_ITEMS", "run"]
