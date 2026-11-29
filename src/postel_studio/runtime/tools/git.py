"""Read-only git facts for the model: ``git.status`` and ``git.diff`` (R04 D6/A6).

Two commands, both read-only, both run through the one process shell with the hardened
environment. The output-changing user configuration is pinned with the same flags the kernel's own
diff uses (:data:`GIT_DIFF_FLAGS`), so the answer does not depend on the user's git config; a
``--`` separator keeps the path argument from being read as an option. Nothing here writes, pushes,
fetches or touches the network — the git args are literal constants in this module.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from postel_studio.runtime.tools.process import ProcessOutput, run_process
from postel_studio.runtime.tools.types import ToolContext, ToolError, ToolOutput
from postel_studio.runtime.tools.workspace import resolve_workspace_path

# `--branch` adds the `## <branch>...` header so the model sees which branch it is on, including
# the "No commits yet on <branch>" wording an empty repository answers with. There is no
# `--no-color`: `git status` rejects it (exit 129, git 2.53) and porcelain output is never colored.
GIT_STATUS_ARGV: Final[tuple[str, ...]] = ("git", "status", "--porcelain=v1", "--branch")
# `-c core.quotePath=false` must precede the subcommand: it is a git config override, not a diff
# flag. It keeps non-ASCII paths literal instead of quoted octal escapes.
GIT_DIFF_ARGV: Final[tuple[str, ...]] = ("git", "-c", "core.quotePath=false", "diff")
# Pin everything a user config could change about the patch (same set as the kernel's S5 diff).
GIT_DIFF_FLAGS: Final[tuple[str, ...]] = (
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "--unified=3",
)


def status(arguments: Mapping[str, object], context: ToolContext) -> ToolOutput:
    """``git.status {}`` — porcelain v1 status of the worktree, branch header included."""
    output = run_process(
        [*GIT_STATUS_ARGV],
        cwd=context.root,
        timeout_seconds=context.timeout_seconds,
        max_bytes=context.max_output_bytes,
        merge_stderr=False,
    )
    return _git_output(output, "git status")


def diff(arguments: Mapping[str, object], context: ToolContext) -> ToolOutput:
    """``git.diff {staged?, path?}`` — the unified patch (``""`` when there is nothing to show)."""
    command = [*GIT_DIFF_ARGV]
    if arguments.get("staged") is True:
        command.append("--cached")
    command.extend(GIT_DIFF_FLAGS)
    raw_path = arguments.get("path")
    if raw_path is not None:
        _, relative = resolve_workspace_path(context.root, raw_path)
        command.extend(["--", relative])
    output = run_process(
        command,
        cwd=context.root,
        timeout_seconds=context.timeout_seconds,
        max_bytes=context.max_output_bytes,
        merge_stderr=False,
    )
    return _git_output(output, "git diff")


def _git_output(output: ProcessOutput, what: str) -> ToolOutput:
    """Map a process result to a tool output: killed/refused is an error, otherwise ok."""
    if output.timed_out:
        raise ToolError("timeout", f"{what} timed out")
    if output.exit_code != 0:
        # stderr is discarded on purpose: git phrases errors in the user's locale and may echo
        # paths; the exit code is the only stable, safe fact (same rule as the kernel's gitops).
        raise ToolError("git_failed", f"{what} failed", detail=f"exit_code: {output.exit_code}")
    return ToolOutput(
        content=output.stdout,
        result={"exit_code": output.exit_code, "truncated": output.truncated},
    )


__all__ = ["GIT_DIFF_ARGV", "GIT_DIFF_FLAGS", "GIT_STATUS_ARGV", "diff", "status"]
