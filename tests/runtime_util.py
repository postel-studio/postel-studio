"""Shared scaffolding for the R01 runtime tests (not a test module: no ``test_`` prefix).

The stub's script is derived from the request, so every test needs the same well-formed
:class:`RunRequest`. Keeping one factory means a contract-field change forces exactly one edit and
the tests cannot drift into asserting different request shapes.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

from postel_studio.runtime import (
    AgentRuntime,
    AgentRuntimeEvent,
    ApprovalPolicy,
    ApprovalRule,
    Limits,
    Message,
    ModelRef,
    RunRequest,
    StubRuntime,
    ToolDescriptor,
    WorkspaceRef,
)


def make_request(
    *,
    run_id: str = "run-1",
    thread_id: str = "thread-1",
    max_subagent_depth: int = 1,
) -> RunRequest:
    """A complete, valid run request with distinctive ids for propagation assertions."""
    return RunRequest(
        run_id=run_id,
        thread_id=thread_id,
        bot_id="bot-1",
        model=ModelRef(provider="openai_chat", model_id="stub-model"),
        system_prompt="You are the deterministic stub runtime.",
        messages=(Message(role="user", content="hello"),),
        tools=(
            ToolDescriptor(
                name="fs.read",
                description="read a file under the worktree",
                input_schema={"type": "object", "properties": {"path": {"type": "string"}}},
                category="fs",
                risk="low",
                idempotent=True,
                timeout_ms=1000,
                max_output_bytes=4096,
                source="native",
            ),
        ),
        limits=Limits(
            max_turns=4,
            max_tokens=1000,
            wall_clock_seconds=30.0,
            max_tool_output_bytes=4096,
            max_subagent_depth=max_subagent_depth,
        ),
        approval_policy=ApprovalPolicy(
            mode="ask",
            rules=(ApprovalRule(tool="fs.write", effect="require_approval"),),
        ),
        workspace=WorkspaceRef(path="/tmp/postel-worktree", branch="main"),
    )


async def collect(runtime: StubRuntime, request: RunRequest) -> list[AgentRuntimeEvent]:
    """Drain a stub run into a list."""
    return [event async for event in runtime.run(request)]


async def collect_via(runtime: AgentRuntime, request: RunRequest) -> list[AgentRuntimeEvent]:
    """Drain a run through the *protocol* type (statically proves structural conformance)."""
    return [event async for event in runtime.run(request)]


async def abort_after(
    runtime: StubRuntime, request: RunRequest, *, events_before: int = 1
) -> list[AgentRuntimeEvent]:
    """Consume ``events_before`` events, abort the run, then drain the rest."""
    events: list[AgentRuntimeEvent] = []
    iterator: AsyncIterator[AgentRuntimeEvent] = runtime.run(request)
    for _ in range(events_before):
        events.append(await anext(iterator))
    await runtime.abort(request.run_id)
    async for event in iterator:
        events.append(event)
    return events
