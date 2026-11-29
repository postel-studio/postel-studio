"""The runtime's only process shell (R04 D8): literal argv, no shell, timeout, hardened env.

Everything that spawns a process in the native runtime goes through :func:`run_process`. The API
itself makes the unsafe shapes unrepresentable: the command is a ``Sequence[str]`` (there is no
shell string), ``shell=False`` is written explicitly, ``cwd`` is a resolved worktree path, and the
output is read in bounded chunks and the child is killed once the byte ceiling is exceeded — so a
command that prints a gigabyte cannot first allocate a gigabyte.

The child environment is an allow-list (:data:`ENV_ALLOWLIST`) plus forced git hardening. ``HOME``
is **not** passed: the command cannot read ``~/.gitconfig``, ``~/.ssh`` or credential helpers, and
the parent's app secrets (``POSTEL_*``, provider keys) are never inherited.
``GIT_CEILING_DIRECTORIES`` is fenced at the worktree's parent, so a ``git`` command run inside
the worktree cannot discover a repository above it.
"""

from __future__ import annotations

import os
import subprocess
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from postel_studio.runtime.tools.types import ToolError

# Inherited from the parent only if present; everything else is dropped. The four GIT_* identity
# variables are the allow-list entry doc 16 §8 names ("git identity") so commits inside the
# worktree keep working without shipping the rest of the user's environment.
ENV_ALLOWLIST: Final[tuple[str, ...]] = (
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "GIT_AUTHOR_NAME",
    "GIT_AUTHOR_EMAIL",
    "GIT_COMMITTER_NAME",
    "GIT_COMMITTER_EMAIL",
)
# Forced, not inherited: never prompt on a terminal, never read system-wide git config, never take
# optional locks (read-only tools must not block a concurrent gc).
FORCED_ENV: Final[dict[str, str]] = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_OPTIONAL_LOCKS": "0",
}
_READ_CHUNK: Final = 64 * 1024


@dataclass(frozen=True, slots=True)
class ProcessOutput:
    """What a child process produced, already decoded and already capped."""

    stdout: str
    exit_code: int
    truncated: bool
    timed_out: bool


def clean_environment(*, root: Path) -> dict[str, str]:
    """Build the child environment: allow-list + forced git hardening, never ``HOME``."""
    environment = {key: os.environ[key] for key in ENV_ALLOWLIST if key in os.environ}
    environment.setdefault("PATH", os.defpath)
    environment.update(FORCED_ENV)
    environment["GIT_CEILING_DIRECTORIES"] = str(root.parent)
    return environment


def run_process(
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout_seconds: float,
    max_bytes: int,
    merge_stderr: bool,
) -> ProcessOutput:
    """Run one literal-argv command inside ``cwd`` and return its capped output.

    Raises :class:`ToolError` (``command_not_found``) when the executable cannot be started.
    A timeout or the output cap kills the child; both are reported on the returned value (the
    handler decides whether that is an ``ok`` or an ``error`` tool result).
    """
    command = [*argv]
    try:
        process = subprocess.Popen(
            command,
            shell=False,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.DEVNULL,
            env=clean_environment(root=cwd),
        )
    except FileNotFoundError:
        raise ToolError("command_not_found", "command was not found") from None
    except OSError:
        raise ToolError("command_not_found", "command could not be started") from None

    timed_out = threading.Event()

    def _on_timeout() -> None:
        timed_out.set()
        process.kill()

    timer = threading.Timer(timeout_seconds, _on_timeout)
    timer.start()
    chunks: list[bytes] = []
    total = 0
    truncated = False
    try:
        assert process.stdout is not None
        while True:
            chunk = process.stdout.read(_READ_CHUNK)
            if not chunk:
                break
            if total + len(chunk) > max_bytes:
                chunks.append(chunk[: max_bytes - total])
                truncated = True
                break
            chunks.append(chunk)
            total += len(chunk)
    finally:
        if truncated:
            process.kill()
        try:
            exit_code = process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            exit_code = process.wait()
        timer.cancel()
        if process.stdout is not None:
            process.stdout.close()

    return ProcessOutput(
        stdout=b"".join(chunks).decode("utf-8", "replace"),
        exit_code=exit_code,
        truncated=truncated,
        timed_out=timed_out.is_set(),
    )


__all__ = ["ENV_ALLOWLIST", "FORCED_ENV", "ProcessOutput", "clean_environment", "run_process"]
