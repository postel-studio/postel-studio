"""Shared scaffolding for the R04 tool tests (not a test module: no ``test_`` prefix).

The tests exercise the real thing: real temp directories, a real ``git`` repository created with
literal argv, and real child processes. Only two things are in-test doubles, both because they are
**seams** rather than tools:

* :class:`RecordingSink` — the *other side* of the injected ``AuditSink`` protocol (nothing to run);
* :class:`ScriptedProvider` — R02's scripted provider sequence, used to drive several loop rounds
  through one ``LoopRuntime`` (the script is data, not a mock of the provider seam).
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from collections.abc import Coroutine
from dataclasses import replace
from pathlib import Path
from typing import Any

from postel_studio.runtime.contract import RunRequest, ToolDescriptor, WorkspaceRef
from postel_studio.runtime.fake import DEFAULT_CAPABILITIES, FakeProvider, FakeStep
from postel_studio.runtime.loop import ToolCall, ToolResult
from postel_studio.runtime.providers import (
    ProviderCapabilities,
    ProviderRequest,
)
from postel_studio.runtime.tools import DEFAULT_MAX_OUTPUT_BYTES, AuditEntry, ToolRegistry
from tests.runtime_util import make_request


def drain[T](coroutine: Coroutine[Any, Any, T]) -> T:
    """Run one coroutine to completion (the project has no pytest-asyncio dependency)."""
    return asyncio.run(coroutine)


def make_worktree(tmp_path: Path) -> Path:
    """A plain temporary directory to use as the run's worktree root."""
    root = tmp_path / "worktree"
    root.mkdir()
    return root


def git_worktree(tmp_path: Path) -> Path:
    """A real temporary git repository with one commit (``README.md`` contains ``hello\\n``)."""
    root = make_worktree(tmp_path)
    git = shutil.which("git")
    assert git is not None, "these tests need a real git executable"
    _git(root, "init", "-q")
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    _git(root, "add", "README.md")
    _git(
        root,
        "-c",
        "user.name=R04 Test",
        "-c",
        "user.email=r04@example.test",
        "commit",
        "-q",
        "-m",
        "initial",
    )
    return root


def _git(root: Path, *args: str) -> str:
    """Run a literal-argv git command in ``root`` and return stdout (test setup only)."""
    git = shutil.which("git")
    assert git is not None
    result = subprocess.run(
        [git, "-C", str(root), *args],
        shell=False,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


class RecordingSink:
    """A real ``AuditSink`` implementation that keeps the entries for assertions."""

    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    async def record(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


class FailingSink:
    """An ``AuditSink`` whose write fails — the registry must turn that into an error result."""

    async def record(self, entry: AuditEntry) -> None:
        raise RuntimeError("audit store is down")


class ScriptedProvider:
    """A ``ModelProvider`` that plays one FakeProvider script per round, in order."""

    def __init__(self, scripts: list[tuple[FakeStep, ...]]) -> None:
        self._scripts = scripts
        self.requests: list[ProviderRequest] = []
        self.capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def stream(self, request: ProviderRequest) -> Any:
        self.requests.append(request)
        script = self._scripts.pop(0)
        return FakeProvider(script=script).stream(request)


def make_registry(
    root: Path,
    *,
    sink: RecordingSink | None = None,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
) -> tuple[ToolRegistry, RecordingSink]:
    """A registry rooted at ``root`` with a recording sink (returned for convenience)."""
    recording = sink if sink is not None else RecordingSink()
    registry = ToolRegistry(root, audit=recording, max_output_bytes=max_output_bytes)
    return registry, recording


def tool_call(name: str, arguments: dict[str, Any], *, call_id: str = "call-1") -> ToolCall:
    """Build the R03 call shape the executor consumes (the loop parses the JSON arguments)."""
    import json

    return ToolCall(
        call_id=call_id,
        name=name,
        arguments=json.dumps(arguments),
        input=dict(arguments),
    )


async def execute(registry: ToolRegistry, name: str, arguments: dict[str, Any]) -> ToolResult:
    """One real registry execution for the given tool and arguments."""
    return await registry.execute(tool_call(name, arguments))


def make_tool_request(
    root: Path,
    registry: ToolRegistry,
    *,
    max_tool_output_bytes: int = 4096,
) -> RunRequest:
    """A complete run request whose tools are the registry's and whose worktree is ``root``."""
    base = make_request()
    return replace(
        base,
        tools=registry.descriptors(),
        workspace=WorkspaceRef(path=str(root), branch="main"),
        limits=replace(base.limits, max_tool_output_bytes=max_tool_output_bytes),
    )


def descriptor_names(descriptors: tuple[ToolDescriptor, ...]) -> list[str]:
    return [descriptor.name for descriptor in descriptors]


__all__ = [
    "FailingSink",
    "RecordingSink",
    "ScriptedProvider",
    "descriptor_names",
    "drain",
    "execute",
    "git_worktree",
    "make_registry",
    "make_tool_request",
    "make_worktree",
    "tool_call",
]
