"""R04 · the real tool registry driven through the R03 turn loop inside a real worktree.

This is the slice's acceptance in one place: a scripted provider asks for tool calls, R03's
``LoopRuntime`` approves and executes them through the real ``ToolRegistry``, the model sees the
fed-back content on the next round, an escape attempt comes back as a typed error, the run ends with
exactly one terminal event, and the injected audit sink has one record per handled call.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from postel_studio.runtime.contract import ApprovalEffect, ApprovalPolicy, RunRequest
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    RunCancelledEvent,
    RunDoneEvent,
    RunErrorEvent,
    ToolDoneEvent,
)
from postel_studio.runtime.fake import canonical_script, tool_call_script
from postel_studio.runtime.loop import LoopRuntime, ToolCall, ToolExecutor, ToolResult
from postel_studio.runtime.tools import ToolRegistry
from tests.runtime_tools_util import (
    ScriptedProvider,
    descriptor_names,
    drain,
    git_worktree,
    make_registry,
    make_tool_request,
)

TERMINAL_TYPES = (RunDoneEvent, RunErrorEvent, RunCancelledEvent)


class AllowAllGate:
    """The R05 placeholder: this slice proves execution, not approval matching."""

    async def check(self, call: ToolCall, policy: ApprovalPolicy) -> ApprovalEffect:
        assert policy.mode == "ask"
        return "always_allow"


def _run(
    provider: ScriptedProvider, request: RunRequest, registry: ToolRegistry
) -> list[AgentRuntimeEvent]:
    executor: ToolExecutor = registry
    runtime = LoopRuntime(provider, executor=executor, gate=AllowAllGate())
    return drain(_collect(runtime, request))


async def _collect(runtime: LoopRuntime, request: RunRequest) -> list[AgentRuntimeEvent]:
    return [event async for event in runtime.run(request)]


def _tool_done(events: list[AgentRuntimeEvent]) -> list[ToolDoneEvent]:
    return [event for event in events if isinstance(event, ToolDoneEvent)]


def test_tool_round_trip_in_a_real_worktree_through_the_loop(tmp_path: Path) -> None:
    root = git_worktree(tmp_path).resolve()
    registry, sink = make_registry(root, max_output_bytes=4096)
    request = make_tool_request(root, registry)
    provider = ScriptedProvider(
        [
            tool_call_script(call_id="call_1", name="fs.read", arguments='{"path": "README.md"}'),
            canonical_script(),
        ]
    )
    events = _run(provider, request, registry)

    types = [event.type for event in events]
    assert types[0] == "run.started"
    assert types.count("turn.started") == 2
    assert types.count("tool.started") == 1
    assert types.count("tool.done") == 1
    assert [type(event) for event in events if isinstance(event, TERMINAL_TYPES)] == [RunDoneEvent]
    assert events[-1].type == "run.done"

    done = _tool_done(events)[0]
    assert done.name == "fs.read"
    assert done.state == "ok"
    assert done.result == {"path": "README.md", "bytes": 6, "truncated": False}

    # The next round really saw the assistant call and the tool result (R03 history replay).
    second = provider.requests[1]
    assistant = second.messages[-2]
    assert assistant.role == "assistant"
    assert [call.name for call in assistant.tool_calls] == ["fs.read"]
    tool_message = second.messages[-1]
    assert tool_message.role == "tool"
    assert tool_message.tool_call_id == "call_1"
    assert tool_message.content == "hello\n"

    # One audit record for the one handled call, with no content in it.
    assert len(sink.entries) == 1
    assert sink.entries[0].tool == "fs.read"
    assert sink.entries[0].state == "ok"
    assert "hello" not in repr(sink.entries[0])


def test_outside_path_is_rejected_end_to_end_and_the_loop_continues(tmp_path: Path) -> None:
    root = git_worktree(tmp_path).resolve()
    (tmp_path / "outside.txt").write_text("outside secret\n", encoding="utf-8")
    registry, sink = make_registry(root)
    request = make_tool_request(root, registry)
    provider = ScriptedProvider(
        [
            tool_call_script(
                call_id="call_escape",
                name="fs.read",
                arguments='{"path": "../outside.txt"}',
            ),
            canonical_script(),
        ]
    )
    events = _run(provider, request, registry)

    done = _tool_done(events)[0]
    assert done.state == "error"
    assert done.result is not None
    assert done.result["error"] == "path_outside_workspace"
    # The loop carried on after the rejection and ended with exactly one terminal event.
    assert [type(event) for event in events if isinstance(event, TERMINAL_TYPES)] == [RunDoneEvent]
    assert events[-1].type == "run.done"
    fed_back = provider.requests[1].messages[-1]
    assert fed_back.role == "tool"
    assert fed_back.content == "path is outside the worktree"
    assert "outside secret" not in repr(fed_back)
    # The rejected attempt is audited too (R04 D10).
    assert len(sink.entries) == 1
    assert sink.entries[0].state == "error"
    assert "outside secret" not in repr(sink.entries[0])


def test_audit_records_survive_a_two_turn_round_trip(tmp_path: Path) -> None:
    root = git_worktree(tmp_path).resolve()
    registry, sink = make_registry(root)
    request = make_tool_request(root, registry)
    provider = ScriptedProvider(
        [
            tool_call_script(call_id="call_1", name="fs.read", arguments='{"path": "README.md"}'),
            tool_call_script(
                call_id="call_2",
                name="fs.write",
                arguments='{"path": "written.txt", "content": "tool wrote this\\n"}',
            ),
            canonical_script(),
        ]
    )
    events = _run(provider, request, registry)

    mentions = [event.type for event in events]
    assert mentions.count("tool.done") == 2
    assert mentions.count("turn.started") == 3
    assert [type(event) for event in events if isinstance(event, TERMINAL_TYPES)] == [RunDoneEvent]
    assert (root / "written.txt").read_text(encoding="utf-8") == "tool wrote this\n"
    assert [entry.tool for entry in sink.entries] == ["fs.read", "fs.write"]
    assert [entry.state for entry in sink.entries] == ["ok", "ok"]
    assert sink.entries[0].args_hash != sink.entries[1].args_hash
    assert len({entry.call_id for entry in sink.entries}) == 2


def test_tool_failure_does_not_break_the_terminal_invariant(tmp_path: Path) -> None:
    root = git_worktree(tmp_path).resolve()
    registry, sink = make_registry(root)
    request = make_tool_request(root, registry)
    provider = ScriptedProvider(
        [
            tool_call_script(
                call_id="call_missing",
                name="fs.read",
                arguments='{"path": "does-not-exist.txt"}',
            ),
            canonical_script(),
        ]
    )
    events = _run(provider, request, registry)
    done = _tool_done(events)[0]
    assert done.state == "error"
    assert done.result == {"error": "not_found"}
    assert [type(event) for event in events if isinstance(event, TERMINAL_TYPES)] == [RunDoneEvent]
    assert sink.entries[0].state == "error"


def test_registry_descriptors_are_the_tools_the_loop_offers(tmp_path: Path) -> None:
    root = git_worktree(tmp_path).resolve()
    registry, _ = make_registry(root)
    request = make_tool_request(root, registry)
    assert [descriptor.name for descriptor in request.tools] == descriptor_names(
        registry.descriptors()
    )
    # And the executor seam is structural: the registry satisfies LoopRuntime's protocol.
    executor = registry
    call = ToolCall(call_id="c", name="fs.read", arguments="{}", input={"path": "README.md"})
    result: ToolResult = drain(executor.execute(call))
    assert result.state == "ok"
    assert asyncio.iscoroutinefunction(executor.execute)
