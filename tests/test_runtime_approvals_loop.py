"""R05 · ask/park through the **real** R03 loop and the **real** R04 registry.

No component is mocked: :class:`postel_studio.runtime.loop.LoopRuntime`,
:class:`postel_studio.runtime.tools.registry.ToolRegistry`,
:class:`postel_studio.runtime.approvals.RuleApprovalGate` and
:class:`postel_studio.runtime.approvals.InMemoryApprovalPark` are the shipped implementations, the
worktree is a real temporary ``git init`` repository, and the tools really read/write files and run
child processes. The only in-test doubles are the R02 scripted provider (already a real
implementation, not a mock) and the recording ``AuditSink`` (the seam's other side) — and the audit
sink is exactly how these tests prove "the denied call never reached the executor".

The driver is realistic: the consumer drains the event iterator, and **when it sees ``ask``** it
answers the park through its public ``decide`` API (or aborts, or does nothing for the timeout
case). That is the same protocol a later server/UI slice will speak.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from postel_studio.runtime.approvals import (
    ApprovalDecision,
    ApprovalRequest,
    InMemoryApprovalPark,
    RuleApprovalGate,
    UnknownApprovalError,
    approval_id_for,
)
from postel_studio.runtime.contract import ApprovalPolicy, ApprovalRule, RunRequest
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    AskEvent,
    RunCancelledEvent,
    RunDoneEvent,
    ToolDoneEvent,
    ToolStartedEvent,
)
from postel_studio.runtime.fake import canonical_script, tool_call_script
from postel_studio.runtime.loop import DENIED_MESSAGE, LoopRuntime
from postel_studio.runtime.tools import ToolRegistry, approval_path_resolver
from tests.runtime_tools_util import (
    RecordingSink,
    ScriptedProvider,
    git_worktree,
    make_tool_request,
)

AskHandler = Callable[[AskEvent], Awaitable[None]]


def write_script(path: str, content: str, *, call_id: str = "call_1") -> tuple[Any, ...]:
    return tool_call_script(
        call_id=call_id,
        name="fs.write",
        arguments=json.dumps({"path": path, "content": content}),
    )


def read_script(path: str, *, call_id: str = "call_1") -> tuple[Any, ...]:
    return tool_call_script(
        call_id=call_id,
        name="fs.read",
        arguments=json.dumps({"path": path}),
    )


def exec_script(argv: list[str], *, call_id: str = "call_1") -> tuple[Any, ...]:
    return tool_call_script(
        call_id=call_id,
        name="exec.run",
        arguments=json.dumps({"argv": argv}),
    )


async def drain(
    runtime: LoopRuntime, request: RunRequest, on_ask: AskHandler | None = None
) -> list[AgentRuntimeEvent]:
    """Drain one run; answer ``ask`` events through ``on_ask`` (the caller/UI protocol)."""
    events: list[AgentRuntimeEvent] = []
    async for event in runtime.run(request):
        events.append(event)
        if isinstance(event, AskEvent) and on_ask is not None:
            await on_ask(event)
    return events


def run_with(
    provider: ScriptedProvider,
    registry: ToolRegistry,
    request: RunRequest,
    *,
    gate: RuleApprovalGate | None = None,
    park: InMemoryApprovalPark | None = None,
    on_ask: AskHandler | None = None,
    root: Path,
) -> list[AgentRuntimeEvent]:
    """Run one request through the real loop with the real gate (park optional)."""
    resolved_gate = (
        gate if gate is not None else RuleApprovalGate(resolver=approval_path_resolver(root))
    )
    runtime = LoopRuntime(provider, executor=registry, gate=resolved_gate, park=park)
    return asyncio.run(drain(runtime, request, on_ask))


def fixture_run(
    tmp_path: Path,
    *,
    scripts: list[tuple[Any, ...]],
) -> tuple[Path, ToolRegistry, RecordingSink, ScriptedProvider]:
    """A real worktree, the real registry, its audit sink and a scripted provider."""
    root = git_worktree(tmp_path).resolve()
    sink = RecordingSink()
    registry = ToolRegistry(root, audit=sink, max_output_bytes=4096)
    provider = ScriptedProvider(scripts)
    return root, registry, sink, provider


def policy_for(mode: str, *rules: ApprovalRule) -> ApprovalPolicy:
    return ApprovalPolicy(mode=mode, rules=rules)  # type: ignore[arg-type]


def with_policy(request: RunRequest, policy: ApprovalPolicy) -> RunRequest:
    return replace(request, approval_policy=policy)


def single_terminal(events: list[AgentRuntimeEvent]) -> AgentRuntimeEvent:
    """Every path ends with exactly one terminal event and nothing follows it (R03-A4)."""
    terminals = [
        event
        for event in events
        if isinstance(event, RunDoneEvent | RunCancelledEvent) or (event.type == "run.error")
    ]
    assert len(terminals) == 1, [event.type for event in events]
    assert events[-1] is terminals[0], [event.type for event in events]
    return terminals[0]


def tool_events(events: list[AgentRuntimeEvent]) -> list[tuple[str, str]]:
    return [
        (event.type, event.state)
        for event in events
        if isinstance(event, ToolStartedEvent | ToolDoneEvent)
    ]


# ---------------------------------------------------------------------------
# A9 — denied calls never execute; read-only auto proceeds
# ---------------------------------------------------------------------------


def test_denied_write_never_executes_and_the_loop_continues(tmp_path: Path) -> None:
    """`never` + the real gate + real registry: the denied call never reaches the executor."""
    root, registry, sink, provider = fixture_run(
        tmp_path, scripts=[write_script("denied.txt", "x"), canonical_script()]
    )
    request = with_policy(make_tool_request(root, registry), policy_for("never"))
    events = run_with(provider, registry, request, root=root)

    assert tool_events(events) == [("tool.done", "denied")], "no tool.started before a decision"
    assert not (root / "denied.txt").exists()
    assert sink.entries == [], "the executor ran a denied call"
    assert "ask" not in [event.type for event in events]
    assert isinstance(single_terminal(events), RunDoneEvent)
    # The denial is fed back as a tool message and the model gets another round.
    assert provider.requests[1].messages[-1].content == DENIED_MESSAGE


def test_auto_allows_read_only_tools_and_the_run_proceeds(tmp_path: Path) -> None:
    """`auto` lets a read-only tool run with no ask at all (R05-A1)."""
    root, registry, sink, provider = fixture_run(
        tmp_path, scripts=[read_script("README.md"), canonical_script()]
    )
    request = with_policy(make_tool_request(root, registry), policy_for("auto"))
    events = run_with(provider, registry, request, root=root)

    assert tool_events(events) == [("tool.started", "running"), ("tool.done", "ok")]
    assert "ask" not in [event.type for event in events]
    assert [entry.tool for entry in sink.entries] == ["fs.read"]
    assert provider.requests[1].messages[-1].content.strip() == "hello"
    assert isinstance(single_terminal(events), RunDoneEvent)


# ---------------------------------------------------------------------------
# A4/D6/D7 — ask parks, allow resumes exactly once, deny continues
# ---------------------------------------------------------------------------


def test_ask_parks_and_allow_resumes_exactly_once(tmp_path: Path) -> None:
    """`ask` pauses before execution; the allow decision resumes the run exactly once (R05-A4)."""
    root, registry, sink, provider = fixture_run(
        tmp_path, scripts=[write_script("out.txt", "written\n"), canonical_script()]
    )
    park = InMemoryApprovalPark()
    store = RecordingSink()
    gate = RuleApprovalGate(resolver=approval_path_resolver(root))
    request = with_policy(make_tool_request(root, registry), policy_for("ask"))
    seen: list[str] = []

    async def on_ask(event: AskEvent) -> None:
        # Nothing has started and nothing was written yet.
        assert event.approval_id == approval_id_for(request.run_id, event.call_id)
        assert event.tool == "fs.write" and event.risk == "medium"
        assert "out.txt" not in event.question, "the ask must not echo arguments/paths"
        assert not (root / "out.txt").exists()
        assert sink.entries == []
        seen.append(event.type)
        decision = await park.decide(request.run_id, event.call_id, allow=True)
        assert decision.decision == "allow"

    runtime = LoopRuntime(provider, executor=registry, gate=gate, park=park)
    events = asyncio.run(drain(runtime, request, on_ask))

    assert seen == ["ask"]
    assert [event.type for event in events].count("ask") == 1
    assert tool_events(events) == [("tool.started", "running"), ("tool.done", "ok")]
    assert (root / "out.txt").read_text(encoding="utf-8") == "written\n"
    assert [entry.tool for entry in sink.entries] == ["fs.write"], "executed exactly once"
    assert isinstance(single_terminal(events), RunDoneEvent)
    # The ask is one-shot: a second answer is a typed error, not a second resume.
    with pytest.raises(UnknownApprovalError):
        asyncio.run(park.decide(request.run_id, "call_1", allow=True))
    assert store.entries == []


def test_ask_deny_feeds_a_denied_result_and_the_loop_continues(tmp_path: Path) -> None:
    """A denied ask does not start the tool, feeds a denied result back and the loop continues."""
    root, registry, sink, provider = fixture_run(
        tmp_path, scripts=[write_script("denied.txt", "x"), canonical_script()]
    )
    park = InMemoryApprovalPark()
    request = with_policy(make_tool_request(root, registry), policy_for("ask"))

    async def on_ask(event: AskEvent) -> None:
        await park.decide(request.run_id, event.call_id, allow=False)

    events = run_with(provider, registry, request, park=park, on_ask=on_ask, root=root)

    assert tool_events(events) == [("tool.done", "denied")]
    assert not (root / "denied.txt").exists()
    assert sink.entries == []
    assert [event.type for event in events].count("turn.started") == 2
    assert provider.requests[1].messages[-1].content == DENIED_MESSAGE
    assert isinstance(single_terminal(events), RunDoneEvent)


def test_always_allow_for_the_run_suppresses_the_second_ask(tmp_path: Path) -> None:
    """`scope="run"` suppresses the next ask for the same tool, not for other tools (R05 D7)."""
    root, registry, sink, provider = fixture_run(
        tmp_path,
        scripts=[
            write_script("one.txt", "1", call_id="c1"),
            write_script("two.txt", "2", call_id="c2"),
            canonical_script(),
        ],
    )
    park = InMemoryApprovalPark()
    request = with_policy(make_tool_request(root, registry), policy_for("ask"))
    asks: list[str] = []

    async def on_ask(event: AskEvent) -> None:
        asks.append(event.call_id)
        # Only the first ask is answered with a run-scoped grant: the second write must not ask.
        assert event.call_id == "c1"
        await park.decide(request.run_id, event.call_id, allow=True, scope="run")

    events = run_with(provider, registry, request, park=park, on_ask=on_ask, root=root)

    assert asks == ["c1"]
    assert tool_events(events) == [
        ("tool.started", "running"),
        ("tool.done", "ok"),
        ("tool.started", "running"),
        ("tool.done", "ok"),
    ]
    assert (root / "one.txt").read_text(encoding="utf-8") == "1"
    assert (root / "two.txt").read_text(encoding="utf-8") == "2"
    assert len(sink.entries) == 2
    assert isinstance(single_terminal(events), RunDoneEvent)


class BrokenPark:
    """A park seam whose channel is down: the loop must fail closed, never crash (R05 D6)."""

    def request(self, request: ApprovalRequest) -> None:
        pass

    async def wait(self, approval_id: str) -> ApprovalDecision:
        raise RuntimeError("approval channel is down")

    def cancel_run(self, run_id: str) -> None:
        pass

    def close_run(self, run_id: str) -> None:
        pass


def test_a_broken_park_channel_fails_closed_and_the_run_continues(tmp_path: Path) -> None:
    """An ask channel that raises answers the call as denied and keeps one terminal (R05 D6)."""
    root, registry, sink, provider = fixture_run(
        tmp_path, scripts=[write_script("out.txt", "x"), canonical_script()]
    )
    request = with_policy(make_tool_request(root, registry), policy_for("ask"))
    runtime = LoopRuntime(
        provider,
        executor=registry,
        gate=RuleApprovalGate(resolver=approval_path_resolver(root)),
        park=BrokenPark(),
    )
    events = asyncio.run(drain(runtime, request))

    assert tool_events(events) == [("tool.done", "denied")]
    assert not (root / "out.txt").exists()
    assert sink.entries == []
    assert isinstance(single_terminal(events), RunDoneEvent)


def test_require_approval_without_a_park_is_denied(tmp_path: Path) -> None:
    """R03 D5 stays true: without a park seam an ask is a denial, never an execution."""
    root, registry, sink, provider = fixture_run(
        tmp_path, scripts=[write_script("out.txt", "x"), canonical_script()]
    )
    request = with_policy(make_tool_request(root, registry), policy_for("ask"))
    events = run_with(provider, registry, request, root=root)  # no park injected

    assert tool_events(events) == [("tool.done", "denied")]
    assert not (root / "out.txt").exists()
    assert sink.entries == []


# ---------------------------------------------------------------------------
# A5 — abort / timeout while parked
# ---------------------------------------------------------------------------


def test_abort_while_parked_ends_with_one_cancelled_event(tmp_path: Path) -> None:
    """Aborting a parked run wakes the wait and ends with exactly one terminal (R05-A5)."""
    root, registry, sink, provider = fixture_run(
        tmp_path, scripts=[write_script("out.txt", "x"), canonical_script()]
    )
    park = InMemoryApprovalPark()
    request = with_policy(make_tool_request(root, registry), policy_for("ask"))
    runtime = LoopRuntime(
        provider,
        executor=registry,
        gate=RuleApprovalGate(resolver=approval_path_resolver(root)),
        park=park,
    )

    async def on_ask(event: AskEvent) -> None:
        await runtime.abort(request.run_id)

    events = asyncio.run(drain(runtime, request, on_ask))

    terminal = single_terminal(events)
    assert isinstance(terminal, RunCancelledEvent) and terminal.reason == "aborted"
    assert tool_events(events) == []
    assert not (root / "out.txt").exists()
    assert sink.entries == []


def test_timeout_while_parked_ends_with_one_cancelled_event(tmp_path: Path) -> None:
    """An unanswered ask times out and ends the run cancelled, with no tool execution (R05-A5)."""
    root, registry, sink, provider = fixture_run(
        tmp_path, scripts=[write_script("out.txt", "x"), canonical_script()]
    )
    park = InMemoryApprovalPark(timeout_seconds=0.02)
    request = with_policy(make_tool_request(root, registry), policy_for("ask"))
    events = run_with(provider, registry, request, park=park, root=root)  # nobody answers

    terminal = single_terminal(events)
    assert isinstance(terminal, RunCancelledEvent)
    assert terminal.reason == "approval_timeout"
    assert tool_events(events) == []
    assert not (root / "out.txt").exists()
    assert sink.entries == []


# ---------------------------------------------------------------------------
# A7/D10 — path rules on the resolved path; TOCTOU re-validation after the decision
# ---------------------------------------------------------------------------


def test_path_rule_allows_the_matching_directory_without_asking(tmp_path: Path) -> None:
    """A path-glob `always_allow` rule matches the resolved relative path through the loop."""
    root, registry, _sink, provider = fixture_run(
        tmp_path, scripts=[write_script("docs/guide.md", "hi"), canonical_script()]
    )
    request = with_policy(
        make_tool_request(root, registry),
        policy_for("never", ApprovalRule(path_glob="docs/**", effect="always_allow")),
    )
    events = run_with(provider, registry, request, root=root)

    assert tool_events(events) == [("tool.started", "running"), ("tool.done", "ok")]
    assert (root / "docs/guide.md").read_text(encoding="utf-8") == "hi"
    assert "ask" not in [event.type for event in events]


def test_path_escape_is_denied_through_the_loop(tmp_path: Path) -> None:
    """A `..` path is denied before any rule and never reaches the registry (R05-A7)."""
    root, registry, sink, provider = fixture_run(
        tmp_path, scripts=[read_script("../outside.txt"), canonical_script()]
    )
    request = with_policy(make_tool_request(root, registry), policy_for("auto"))
    events = run_with(provider, registry, request, root=root)

    assert tool_events(events) == [("tool.done", "denied")]
    assert sink.entries == []
    assert isinstance(single_terminal(events), RunDoneEvent)


def test_parked_path_is_revalidated_after_the_decision(tmp_path: Path) -> None:
    """A symlink swapped while parked changes the approved subject → denied, never executed."""
    root, registry, sink, provider = fixture_run(
        tmp_path, scripts=[write_script("link/a.txt", "x"), canonical_script()]
    )
    inside = root / "real"
    inside.mkdir()
    link = root / "link"
    link.symlink_to(inside)
    outside = tmp_path / "outside"
    outside.mkdir()
    park = InMemoryApprovalPark()
    request = with_policy(make_tool_request(root, registry), policy_for("ask"))
    seen: list[ApprovalRequest] = []

    async def on_ask(event: AskEvent) -> None:
        # The ask was built when the path resolved inside the worktree.
        (root / "link").unlink()
        (root / "link").symlink_to(outside)
        await park.decide(request.run_id, event.call_id, allow=True)

    runtime = LoopRuntime(
        provider,
        executor=registry,
        gate=RuleApprovalGate(resolver=approval_path_resolver(root)),
        park=park,
    )
    events = asyncio.run(drain(runtime, request, on_ask))

    assert tool_events(events) == [("tool.done", "denied")], "the swap must not execute"
    assert sink.entries == []
    assert not (outside / "a.txt").exists()
    assert not (inside / "a.txt").exists()
    assert isinstance(single_terminal(events), RunDoneEvent)
    assert seen == []


# ---------------------------------------------------------------------------
# A6 — network egress through the loop
# ---------------------------------------------------------------------------


def test_network_command_is_denied_through_the_loop(tmp_path: Path) -> None:
    """A blanket exec allow does not open the network; a non-network command still runs (R05-A6)."""
    root, registry, sink, provider = fixture_run(
        tmp_path,
        scripts=[
            exec_script(["curl", "https://example.test"], call_id="net"),
            exec_script(["echo", "hi"], call_id="local"),
            canonical_script(),
        ],
    )
    request = with_policy(
        make_tool_request(root, registry),
        policy_for("auto", ApprovalRule(tool="exec.run", effect="always_allow")),
    )
    events = run_with(provider, registry, request, root=root)

    done = [(event.call_id, event.state) for event in events if isinstance(event, ToolDoneEvent)]
    assert done == [("net", "denied"), ("local", "ok")]
    assert [entry.tool for entry in sink.entries] == ["exec.run"], "only the local command ran"
    assert "example.test" not in json.dumps([entry.args_hash for entry in sink.entries])
    assert isinstance(single_terminal(events), RunDoneEvent)


# ---------------------------------------------------------------------------
# A4/A9 — the persisted decision and the one-terminal invariant for every path
# ---------------------------------------------------------------------------


def test_ask_decision_is_recorded_once_through_the_injected_store(tmp_path: Path) -> None:
    """The park hands the decided approval to the injected store exactly once (R05-A8)."""

    class RecordingStore:
        def __init__(self) -> None:
            self.decisions: list[ApprovalDecision] = []

        async def record(self, decision: ApprovalDecision) -> None:
            self.decisions.append(decision)

    store = RecordingStore()
    root, registry, _sink, provider = fixture_run(
        tmp_path, scripts=[write_script("out.txt", "x"), canonical_script()]
    )
    park = InMemoryApprovalPark(store=store)
    request = with_policy(make_tool_request(root, registry), policy_for("ask"))

    async def on_ask(event: AskEvent) -> None:
        await park.decide(request.run_id, event.call_id, allow=True, decided_by="tester")

    run_with(provider, registry, request, park=park, on_ask=on_ask, root=root)

    assert len(store.decisions) == 1
    decision = store.decisions[0]
    assert decision.decision == "allow" and decision.decided_by == "tester"
    assert decision.approval_id == approval_id_for(request.run_id, "call_1")
    assert decision.to_row()["run_id"] == request.run_id


def test_every_approval_path_ends_with_exactly_one_terminal_event(tmp_path: Path) -> None:
    """The ask/park paths keep R03-A4: exactly one terminal event, always last."""
    root, registry, _sink, provider = fixture_run(
        tmp_path,
        scripts=[
            write_script("a.txt", "1", call_id="c1"),
            write_script("b.txt", "2", call_id="c2"),
            canonical_script(),
        ],
    )
    park = InMemoryApprovalPark()
    request = with_policy(make_tool_request(root, registry), policy_for("ask"))
    # Answer the first ask with allow, the second with deny, then let the run finish.
    answers = iter([True, False])

    async def on_ask(event: AskEvent) -> None:
        await park.decide(request.run_id, event.call_id, allow=next(answers))

    events = run_with(provider, registry, request, park=park, on_ask=on_ask, root=root)
    terminal = single_terminal(events)
    assert isinstance(terminal, RunDoneEvent) and terminal.reason == "stop"
    assert [event.type for event in events].count("ask") == 2
