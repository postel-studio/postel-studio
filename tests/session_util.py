"""Shared scaffolding for the R06 session / transcript / store tests (not a test module).

Every R06 test drives the real seam: a :class:`~postel_studio.storage.run_store.SQLiteRunStore`
over a real temporary ``state.db`` plus a real JSONL transcript, or the pure codec/planner. Nothing
here mocks the store — the one exception is the *fault-injecting wrapper* below, which is a real
store that fails on purpose so the recorder's failure path can be proven.
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import Any

from postel_studio.runtime import (
    DEFAULT_CAPABILITIES,
    AgentRuntimeEvent,
    ApprovalEffect,
    ApprovalPolicy,
    FakeProvider,
    Limits,
    Message,
    ModelRef,
    ProviderCapabilities,
    ProviderChunk,
    ProviderRequest,
    RunOrigin,
    RunRequest,
    ToolCall,
    ToolCallRef,
    ToolResult,
    WorkspaceRef,
)
from postel_studio.runtime.fake import FakeStep
from postel_studio.runtime.store import StoredMessage
from postel_studio.storage.run_store import SQLiteRunStore

THREAD_ID = "th-1"
BOT_ID = "bot-1"
MODEL = ModelRef(provider="fake", model_id="fake-model")
SYSTEM_PROMPT = "You are the deterministic R06 test bot."


class SequencedProvider:
    """A real ``ModelProvider``: each model round serves the next script and records the request."""

    def __init__(self, scripts: Sequence[tuple[FakeStep, ...]]) -> None:
        self._scripts = list(scripts)
        self.requests: list[ProviderRequest] = []
        self.capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def stream(self, request: ProviderRequest) -> AsyncIterator[ProviderChunk]:
        self.requests.append(request)
        if not self._scripts:
            raise AssertionError("SequencedProvider ran out of scripts")
        return FakeProvider(script=self._scripts.pop(0)).stream(request)


class RecordingExecutor:
    """A real in-test ``ToolExecutor``: records calls, returns a deterministic result."""

    def __init__(
        self, *, content: str = "tool output", result: dict[str, Any] | None = None
    ) -> None:
        self.calls: list[ToolCall] = []
        self._content = content
        self._result = result

    async def execute(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        return ToolResult(content=self._content, state="ok", result=self._result)


class AllowGate:
    """A real ``ApprovalGate`` that allows everything (the R05 gate is out of scope)."""

    async def check(self, call: ToolCall, policy: ApprovalPolicy) -> ApprovalEffect:
        return "always_allow"


def make_request(
    messages: Sequence[Message] = (),
    *,
    run_id: str = "run-1",
    thread_id: str = THREAD_ID,
    bot_id: str = BOT_ID,
    origin: RunOrigin = "user",
    max_turns: int = 8,
) -> RunRequest:
    """A complete, valid run request for the session tests."""
    return RunRequest(
        run_id=run_id,
        thread_id=thread_id,
        bot_id=bot_id,
        model=MODEL,
        system_prompt=SYSTEM_PROMPT,
        messages=tuple(messages),
        tools=(),
        limits=Limits(
            max_turns=max_turns,
            max_tokens=100_000,
            wall_clock_seconds=60.0,
            max_tool_output_bytes=4096,
        ),
        approval_policy=ApprovalPolicy(mode="auto"),
        workspace=WorkspaceRef(path="/tmp/r06-worktree", branch="main"),
        origin=origin,
    )


def user_message(content: str = "hello") -> Message:
    return Message(role="user", content=content)


def make_store(tmp_path: Path, *, clock: Callable[[], float] | None = None) -> SQLiteRunStore:
    """A real store on a temp ``state.db`` (its transcript dir is a sibling of the DB file)."""
    if clock is None:
        counter = iter(range(1, 1_000_000))
        clock = lambda: float(next(counter))  # noqa: E731 - deterministic, monotonic
    return SQLiteRunStore(tmp_path / "state.db", clock=clock)


def fixed_clock(*, start: float = 1_000.0, step: float = 1.0) -> Callable[[], float]:
    counter = iter(range(0, 10_000_000))

    def clock() -> float:
        return start + next(counter) * step

    return clock


def raw_connection(tmp_path: Path) -> sqlite3.Connection:
    """A second connection to the store's DB, for boundary checks the seam does not expose."""
    connection = sqlite3.connect(tmp_path / "state.db")
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


def stored_message(
    seq: int,
    role: str,
    content: str,
    *,
    message_id: str | None = None,
    thread_id: str = THREAD_ID,
    run_id: str | None = "run-1",
    name: str | None = None,
    tool_call_id: str | None = None,
    tool_calls: Sequence[tuple[str, str, str]] = (),
    created_at: float = 1.0,
) -> StoredMessage:
    """Build one stored message for the pure planner/codec tests."""
    from postel_studio.runtime.store import build_message

    return StoredMessage(
        message_id=message_id or f"msg_{seq}",
        thread_id=thread_id,
        seq=seq,
        run_id=run_id,
        message=build_message(role, content, tool_call_id, name, tuple(tool_calls)),
        created_at=created_at,
    )


def tool_call_ref(call_id: str, name: str, arguments: str) -> ToolCallRef:
    return ToolCallRef(id=call_id, name=name, arguments=arguments)


async def drain(recorded: Any) -> list[AgentRuntimeEvent]:
    """Consume a recorded run and return the events."""
    return [event async for event in recorded]
