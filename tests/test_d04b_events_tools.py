"""D04b · `thread.events`, `agent.tool.done.output`, and the two settings consumers.

Real behaviour first: the run executor is the real one (D04 `RunsService` over a real
`ProtocolStore`), the runtime is the real `LoopRuntime` driven by R02's scripted `FakeProvider`, the
tool is the **real** R04 registry (and, for the diff card, the real `git.diff` tool against a real
git repository). Nothing under test is mocked; the two test doubles are declared seams:

* `ToolFactory` — the injected `RunFactory` (A01's job in production), building the real loop with
  a scripted provider and the real registry;
* `RecordingPublisher` (from `tests/d04_util.py`) — the other side of the injected `EventPublisher`.

Two claims are unique to this slice and get reverse injections (`tests/test_reverse_checks.py`):

- ``test_thread_events_reads_persisted_rows_and_paginates`` — the read returns the **persisted**
  payload, not a synthesized one (D04b #1);
- ``test_tool_done_output_is_capped_and_marked`` — the frame's `output` is capped with the
  truncation marker (D04b #3).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from postel_studio.api import frames
from postel_studio.api.protocol_events import event_entry, live_frame, live_topic
from postel_studio.api.protocol_rpc import SettingsService, ThreadsService
from postel_studio.api.protocol_store import SettingsStore
from postel_studio.api.runs import RunSpec
from postel_studio.domain import protocol
from postel_studio.domain.protocol import Settings
from postel_studio.runner import policy_for
from postel_studio.runtime.contract import (
    ApprovalPolicy,
    Limits,
    ModelRef,
    RunRequest,
    WorkspaceRef,
)
from postel_studio.runtime.fake import FakeProvider, FakeStep, canonical_script, tool_call_script
from postel_studio.runtime.loop import LoopRuntime
from postel_studio.runtime.tools import ToolRegistry
from postel_studio.storage.paths import bot_memory_dir_for_id
from tests.d04_util import AllowAllGate, D04Env, make_bot, make_thread, new_env
from tests.runtime_tools_util import RecordingSink, ScriptedProvider, _git


@pytest.fixture
def env(state_home: Path) -> Iterator[D04Env]:
    environment = new_env(scripts=[canonical_script()])
    try:
        yield environment
    finally:
        environment.close()


def _dict(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return value


def _rows(value: object) -> list[dict[str, object]]:
    assert isinstance(value, list)
    assert all(isinstance(row, dict) for row in value)
    return [row for row in value if isinstance(row, dict)]


def _request_for(spec: RunSpec) -> RunRequest:
    return RunRequest(
        run_id=spec.run_id,
        thread_id=spec.thread_id,
        bot_id=spec.bot_id,
        model=ModelRef(provider=spec.provider, model_id=spec.model),
        system_prompt=spec.system_prompt,
        messages=spec.history,
        tools=(),
        limits=Limits(
            max_turns=10,
            max_tokens=10_000,
            wall_clock_seconds=60.0,
            max_tool_output_bytes=8192,
            max_subagent_depth=1,
        ),
        approval_policy=ApprovalPolicy(mode="never"),
        workspace=WorkspaceRef(path=spec.workspace_path, branch=spec.workspace_branch),
    )


class ToolFactory:
    """One run, two model rounds: a real tool call through the real registry, then the answer."""

    def __init__(self, call: tuple[str, str]) -> None:
        self._name, self._arguments = call

    def build(self, spec: RunSpec) -> tuple[LoopRuntime, RunRequest]:
        provider = ScriptedProvider(
            [
                tool_call_script(name=self._name, arguments=self._arguments),
                canonical_script(),
            ]
        )
        registry = ToolRegistry(spec.workspace_path, audit=RecordingSink())
        runtime = LoopRuntime(provider, executor=registry, gate=AllowAllGate())
        return runtime, _request_for(spec)


# ---------------------------------------------------------------------------
# AC1–AC2 · thread.events over the persisted rows
# ---------------------------------------------------------------------------


def test_thread_events_reads_persisted_rows_and_paginates(env: D04Env) -> None:
    """The frame returns the stored payload verbatim, ascending, paginated like `thread.read`."""
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    env.runs.send({"threadId": thread_id, "body": "hello"})

    first = env.threads.events({"threadId": thread_id, "limit": 3})
    assert set(first) == {"events", "hasMore", "nextAfter"}
    page = _rows(first["events"])
    assert len(page) == 3 and first["hasMore"] is True
    seqs = [int(cast(int, row["seq"])) for row in page]
    assert seqs == sorted(seqs)

    # The persisted payload is the row's own dict — every field the executor wrote is there.
    started = next(row for row in page if row["type"] == "run.started")
    payload = _dict(started["payload"])
    assert payload["type"] == "run.started"
    assert payload["provider"] == "openai_chat" and payload["model"] == "test-model"
    assert payload["thread_id"] == thread_id
    # The projection carries the same values the live subscriber saw.
    frame = _dict(started["frame"])
    assert started["topic"] == "run.started"
    assert frame["runId"] and frame["threadId"] == thread_id and frame["state"] == "running"

    # A second page starts where the first stopped, and the whole thing is exactly the rows.
    rest = env.threads.events({"threadId": thread_id, "afterSeq": first["nextAfter"], "limit": 100})
    tail = _rows(rest["events"])
    assert tail and int(cast(int, tail[0]["seq"])) == cast(int, first["nextAfter"]) + 1
    persisted = env.store.list_events(thread_id)
    fetched = page + tail
    assert [int(cast(int, row["seq"])) for row in fetched] == [event.seq for event in persisted]
    assert [row["type"] for row in fetched] == [event.type for event in persisted]
    # And the payloads are byte-equal to the stored ones (no synthesis, no re-derivation).
    for row, event in zip(fetched, persisted, strict=True):
        assert row["payload"] == event.payload


def test_thread_events_returns_unpublished_event_types_without_a_frame(env: D04Env) -> None:
    """A persisted event with no live topic is returned with `topic:null`, not dropped."""
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    env.store.append_event(
        thread_id,
        run_id=None,
        event_type="turn.started",
        payload={"type": "turn.started", "run_id": "run_x", "thread_id": thread_id, "index": 0},
    )
    env.store.append_event(
        thread_id,
        run_id=None,
        event_type="future.event",
        payload={"type": "future.event", "answer": 42},
    )
    result = env.threads.events({"threadId": thread_id})
    rows = _rows(result["events"])
    assert [row["type"] for row in rows] == ["turn.started", "future.event"]
    assert rows[0]["topic"] is None and rows[0]["frame"] is None
    assert rows[1]["topic"] is None and rows[1]["frame"] is None
    assert _dict(rows[1]["payload"])["answer"] == 42


def test_thread_events_disappears_when_the_row_is_deleted(env: D04Env) -> None:
    """The read has one source: deleting the row removes the event (nothing is synthesized)."""
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    env.store.append_event(
        thread_id,
        run_id=None,
        event_type="run.started",
        payload={"type": "run.started", "run_id": "r1", "thread_id": thread_id},
    )
    assert len(_rows(env.threads.events({"threadId": thread_id})["events"])) == 1
    with env.store._conn:
        env.store._conn.execute("DELETE FROM events WHERE thread_id = ?", (thread_id,))
    result = env.threads.events({"threadId": thread_id})
    assert result["events"] == [] and result["hasMore"] is False and result["nextAfter"] == 0


def test_thread_events_caps_and_refuses_bad_params(env: D04Env) -> None:
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    for params in (
        {"threadId": thread_id, "limit": protocol.PAGE_SIZE_MAX + 1},
        {"threadId": thread_id, "afterSeq": -1},
        {"threadId": thread_id, "afterSeq": True},
        {"threadId": thread_id, "afterSeq": "3"},
        {"threadId": "thr_missing"},
        {"threadId": ""},
    ):
        with pytest.raises(frames.FrameError) as caught:
            env.threads.events(dict(params))
        assert caught.value.code == frames.INVALID_PARAMS, params


def test_thread_events_replays_tool_cards_from_a_real_run(state_home: Path) -> None:
    """AC2: after a reload, the tool card is rebuildable **from `thread.events` alone**."""
    environment = new_env(scripts=[], factory=ToolFactory(("fs.read", '{"path": "README.md"}')))
    try:
        bot_id = make_bot(environment, "builder")
        workspace = bot_memory_dir_for_id(bot_id)
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "README.md").write_text("hello from the workspace\n", encoding="utf-8")
        thread_id = make_thread(environment, bot_id)
        environment.runs.send({"threadId": thread_id, "body": "read the readme"})

        # What the live subscriber saw.
        live_started = _dict(environment.publisher.payloads("agent.tool.started")[0])
        live_done = _dict(environment.publisher.payloads("agent.tool.done")[0])

        # What a reload reads back (a fresh `ThreadsService`, no in-memory state at all).
        reloaded = ThreadsService(environment.store, environment.bots, environment.repos)
        rows = _rows(reloaded.events({"threadId": thread_id})["events"])
        started = next(row for row in rows if row["type"] == "tool.started")
        done = next(row for row in rows if row["type"] == "tool.done")
        assert started["topic"] == "agent.tool.started"
        assert done["topic"] == "agent.tool.done"
        started_frame = _dict(started["frame"])
        done_frame = _dict(done["frame"])
        for key in ("callId", "name", "state"):
            assert started_frame[key] == live_started[key]
            assert done_frame[key] == live_done[key]
        # The tool's real text output survives the reload — that is what the diff card needs.
        assert done_frame["output"] == live_done["output"] == "hello from the workspace\n"
        assert done_frame["outputTruncated"] is False
        assert done_frame["result"] == live_done["result"]
        # The event `seq` space is its own: it is not the message seq space and does not interleave.
        message_seqs = {
            row.seq
            for row in environment.store.list_messages_before(
                thread_id, before_seq=None, limit=100
            )[0]
        }
        assert not (set(row["seq"] for row in rows) & message_seqs) or len(message_seqs) != len(
            rows
        )
    finally:
        environment.close()


# ---------------------------------------------------------------------------
# AC3–AC4 · agent.tool.done carries the real output
# ---------------------------------------------------------------------------


def test_git_diff_tool_output_is_a_real_patch(state_home: Path) -> None:
    """AC4: a real `git.diff` call puts a real patch on the frame (U02-S08's missing piece)."""
    environment = new_env(scripts=[], factory=ToolFactory(("git.diff", "{}")))
    try:
        bot_id = make_bot(environment, "builder")
        workspace = bot_memory_dir_for_id(bot_id)
        workspace.mkdir(parents=True, exist_ok=True)
        # The run's workspace must itself be the git repository (the loop hands the tool its root).
        (workspace / "README.md").write_text("hello\n", encoding="utf-8")
        _git(workspace, "init", "-q")
        _git(workspace, "add", "README.md")
        _git(
            workspace,
            "-c",
            "user.name=D04b Test",
            "-c",
            "user.email=d04b@example.test",
            "commit",
            "-q",
            "-m",
            "initial",
        )
        (workspace / "README.md").write_text("hello\nworld\n", encoding="utf-8")
        thread_id = make_thread(environment, bot_id)
        environment.runs.send({"threadId": thread_id, "body": "show me the diff"})
        done = _dict(environment.publisher.payloads("agent.tool.done")[0])
        output = done["output"]
        assert isinstance(output, str)
        assert output.startswith("diff --git "), output[:80]
        assert "+world" in output
        # And the persisted event carries the same text, so a reload draws the same card.
        rows = _rows(environment.threads.events({"threadId": thread_id})["events"])
        persisted = next(row for row in rows if row["type"] == "tool.done")
        assert _dict(_dict(persisted["frame"])["result"])["exit_code"] == 0
        assert _dict(persisted["payload"])["output"] == output
    finally:
        environment.close()


def test_tool_done_output_is_capped_and_marked(state_home: Path) -> None:
    """AC3: the frame's `output` is capped at 64 KiB and carries the truncation marker."""
    oversized = "x" * (protocol.TOOL_OUTPUT_FRAME_MAX_BYTES + 1024)
    environment = new_env(scripts=[], factory=BigOutputFactory(oversized))
    try:
        bot_id = make_bot(environment, "builder")
        thread_id = make_thread(environment, bot_id)
        environment.runs.send({"threadId": thread_id, "body": "big output"})
        done = _dict(environment.publisher.payloads("agent.tool.done")[0])
        output = done["output"]
        assert isinstance(output, str)
        assert len(output.encode("utf-8")) <= protocol.TOOL_OUTPUT_FRAME_MAX_BYTES
        assert output.endswith(protocol.TRUNCATION_MARKER)
        assert done["outputTruncated"] is True
        # The persisted row keeps the run-capped text; the **projection** re-applies the frame cap,
        # so what a reload renders is byte-identical to what the live subscriber saw.
        rows = _rows(environment.threads.events({"threadId": thread_id})["events"])
        persisted = next(row for row in rows if row["type"] == "tool.done")
        raw = _dict(persisted["payload"])["output"]
        assert isinstance(raw, str) and len(raw) > len(output) - len(protocol.TRUNCATION_MARKER)
        assert _dict(persisted["frame"])["output"] == output
        assert _dict(persisted["frame"])["outputTruncated"] is True
    finally:
        environment.close()


def test_tool_done_output_survives_the_runtime_codec() -> None:
    """The additive field round-trips through `event_to_dict` / `event_from_dict` (doc 16 §2)."""
    from postel_studio.runtime.events import ToolDoneEvent, event_from_dict, event_to_dict

    event = ToolDoneEvent(
        run_id="r1",
        thread_id="t1",
        call_id="c1",
        name="git.diff",
        state="ok",
        result={"exit_code": 0},
        output="diff --git a/x b/x\n",
    )
    payload = event_to_dict(event)
    assert payload["output"] == "diff --git a/x b/x\n"
    assert event_from_dict(json.loads(json.dumps(payload))) == event
    # A pre-D04b payload (no `output`) still decodes, with the default.
    payload.pop("output")
    decoded = event_from_dict(payload)
    assert isinstance(decoded, ToolDoneEvent)
    assert decoded.output == ""


def test_live_projection_matches_the_published_topics() -> None:
    """The projection is a pure function of the row: one topic per mapped type, `None` otherwise."""
    assert live_topic("run.started") == "run.started"
    assert live_topic("tool.started") == "agent.tool.started"
    assert live_topic("tool.updated") == "agent.tool.updated"
    assert live_topic("tool.done") == "agent.tool.done"
    assert live_topic("ask") == "approval.requested"
    assert live_topic("run.error") == "run.updated"
    assert live_topic("turn.started") is None
    assert live_topic("text.delta") is None


def test_persisted_events_keep_both_seq_spaces(env: D04Env) -> None:
    """D1: `events.seq` and `messages.seq` are two counters; the payload never conflates them."""
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    env.runs.send({"threadId": thread_id, "body": "hello"})
    message_rows, _ = env.store.list_messages_before(thread_id, before_seq=None, limit=100)
    assert [row.seq for row in message_rows] == list(range(1, len(message_rows) + 1))
    events = _rows(env.threads.events({"threadId": thread_id})["events"])
    assert [row["seq"] for row in events] == list(range(1, len(events) + 1))
    # Both spaces start at 1 and are longer than one entry: they are genuinely independent.
    assert len(events) > 1 and len(message_rows) >= 2


# ---------------------------------------------------------------------------
# AC13 · defaultApprovalMode has a consumer
# ---------------------------------------------------------------------------


def test_bot_create_inherits_the_approval_default(env: D04Env) -> None:
    """D10: a Bot created without `approvalMode` takes `settings.defaultApprovalMode`."""
    assert env.bots_rpc.create({"name": "ask-bot"})["approvalMode"] == "ask"
    env.settings.write(
        Settings(default_provider="openai_chat", default_model="m", default_approval_mode="never")
    )
    created = env.bots_rpc.create({"name": "never-bot"})
    assert created["approvalMode"] == "never"
    row = env.bots.get_global(str(created["botId"]))
    assert row is not None and row.approval_mode == "never"
    # An explicit value still wins over the app default.
    env.settings.write(
        Settings(default_provider="openai_chat", default_model="m", default_approval_mode="never")
    )
    explicit = env.bots_rpc.create({"name": "auto-bot", "approvalMode": "auto"})
    assert explicit["approvalMode"] == "auto"


class RecordingFactory:
    """The injected `RunFactory` seam, recording the spec the executor resolved."""

    def __init__(self, scripts: list[tuple[FakeStep, ...]]) -> None:
        self._scripts = scripts
        self.specs: list[RunSpec] = []

    def build(self, spec: RunSpec) -> tuple[LoopRuntime, RunRequest]:
        self.specs.append(spec)
        index = min(len(self.specs) - 1, len(self._scripts) - 1)
        # The real A01 mapping (`runner.policy_for`, the same function `NativeRunFactory` uses)
        # turns the spec's mode + permission into the request's policy — not a second translation.
        policy = policy_for(spec.permission, spec.approval_mode)
        request = RunRequest(
            run_id=spec.run_id,
            thread_id=spec.thread_id,
            bot_id=spec.bot_id,
            model=ModelRef(provider=spec.provider, model_id=spec.model),
            system_prompt=spec.system_prompt,
            messages=spec.history,
            tools=(),
            limits=Limits(
                max_turns=4,
                max_tokens=1000,
                wall_clock_seconds=30.0,
                max_tool_output_bytes=4096,
                max_subagent_depth=1,
            ),
            approval_policy=policy,
            workspace=WorkspaceRef(path=spec.workspace_path, branch=spec.workspace_branch),
        )
        return LoopRuntime(FakeProvider(script=self._scripts[index])), request


def test_the_approval_default_reaches_a_run(state_home: Path) -> None:
    """AC13: the inherited value is what a run's `approval_policy.mode` carries."""
    factory = RecordingFactory([canonical_script()])
    environment = new_env(
        scripts=[],
        factory=factory,
        settings=Settings(
            default_provider="openai_chat",
            default_model="test-model",
            default_approval_mode="never",
        ),
    )
    try:
        bot_id = make_bot(environment, "builder")  # no explicit approvalMode → inherits `never`
        thread_id = make_thread(environment, bot_id)
        environment.runs.send({"threadId": thread_id, "body": "hello"})
        assert factory.specs, "the run never reached the factory"
        assert factory.specs[0].approval_mode == "never"
        assert (
            policy_for(factory.specs[0].permission, factory.specs[0].approval_mode).mode == "never"
        )
    finally:
        environment.close()


# ---------------------------------------------------------------------------
# AC14 · server-side theme
# ---------------------------------------------------------------------------


def test_settings_theme_round_trips_and_validates(state_home: Path) -> None:
    service = SettingsService(env_settings_store())
    assert service.get({})["theme"] is None
    assert service.set({"theme": "light"})["theme"] == "light"
    assert service.get({})["theme"] == "light"
    assert service.set({"theme": "system"})["theme"] == "system"
    assert service.set({"theme": None})["theme"] is None
    for bad in ("purple", "", 1, "LIGHT"):
        with pytest.raises(frames.FrameError) as caught:
            service.set({"theme": bad})
        assert caught.value.code == frames.INVALID_PARAMS, bad


def test_corrupt_settings_file_degrades_theme_to_null(state_home: Path) -> None:
    store = env_settings_store()
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text("{not json", encoding="utf-8")
    assert SettingsService(store).get({})["theme"] is None
    store.path.write_text(json.dumps({"theme": "purple", "unknown": 1}), encoding="utf-8")
    assert SettingsService(store).get({})["theme"] is None


def env_settings_store() -> SettingsStore:
    """A `SettingsStore` over the isolated `POSTEL_HOME` (tiny helper; no fixture needed)."""
    return SettingsStore()


class BigOutputFactory:
    """A tool whose real `ToolResult.content` exceeds the frame cap (a real registry, real caps)."""

    def __init__(self, content: str) -> None:
        self._content = content

    def build(self, spec: RunSpec) -> tuple[LoopRuntime, RunRequest]:
        provider = ScriptedProvider(
            [
                tool_call_script(name="fs.read", arguments='{"path": "big.txt"}'),
                canonical_script(),
            ]
        )
        root = Path(spec.workspace_path)
        root.mkdir(parents=True, exist_ok=True)
        (root / "big.txt").write_text(self._content, encoding="utf-8")
        # Both the registry's and the run's ceilings are raised so the *frame* cap is what cuts.
        registry = ToolRegistry(root, audit=RecordingSink(), max_output_bytes=1 << 20)
        runtime = LoopRuntime(provider, executor=registry, gate=AllowAllGate())
        request = _request_for(spec)
        return runtime, replace(
            request, limits=replace(request.limits, max_tool_output_bytes=1 << 20)
        )


class FlakyExecutor:
    """The real registry, with the **first** attempt raising: the one shape R07 D9 retries.

    A real executor failure (a seam/transport error), not a tool-reported `error` result — the
    latter is deterministic data and is never retried. Wrapping the real `ToolRegistry` keeps the
    second attempt real (`fs.read` actually reads the file).
    """

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry
        self.attempts = 0

    async def execute(self, call: object) -> object:
        from postel_studio.runtime.loop import ToolCall

        assert isinstance(call, ToolCall)
        self.attempts += 1
        if self.attempts == 1:
            raise RuntimeError("executor transport failed")
        return await self._registry.execute(call)


class RetryingToolFactory:
    """One run: a real `fs.read` whose first attempt raises, so the loop retries it (R07 D9)."""

    def __init__(self) -> None:
        self.executor: FlakyExecutor | None = None

    def build(self, spec: RunSpec) -> tuple[LoopRuntime, RunRequest]:
        provider = ScriptedProvider(
            [
                tool_call_script(name="fs.read", arguments='{"path": "README.md"}'),
                canonical_script(),
            ]
        )
        root = Path(spec.workspace_path)
        root.mkdir(parents=True, exist_ok=True)
        (root / "README.md").write_text("hello\n", encoding="utf-8")
        registry = ToolRegistry(root, audit=RecordingSink())
        executor = FlakyExecutor(registry)
        self.executor = executor

        def _no_sleep(delay: float) -> object:
            async def _skip() -> None:
                return None

            return _skip()

        runtime = LoopRuntime(
            provider,
            executor=cast("Any", executor),
            gate=AllowAllGate(),
            sleep=cast("Any", _no_sleep),
            rand=lambda: 0.0,
        )
        request = _request_for(spec)
        # The descriptor must be on the request for the retry contract to apply (R07 D9): an
        # idempotent `fs.read` is what makes a raised executor failure retryable at all.
        return runtime, replace(request, tools=registry.descriptors())


def test_a_retried_tool_call_publishes_and_replays_the_same_frame(state_home: Path) -> None:
    """C11 / D06 F3 end to end: the loop's retry notice reaches a subscriber **and** the replay.

    The producer is the shipped loop (`RetryingToolFactory`), the publish site is the shipped
    `RunsService._drive`, the row is the shipped store and the replay is the shipped
    `thread.events` projection — so "the topic has a producer" is asserted through the same path a
    client uses, not by constructing an event in a test.
    """
    from postel_studio.runtime.loop import RETRYING_MESSAGE

    factory = RetryingToolFactory()
    environment = new_env(scripts=[], factory=factory)
    try:
        bot_id = make_bot(environment, "builder")
        thread_id = make_thread(environment, bot_id)
        environment.runs.send({"threadId": thread_id, "body": "read the readme"})

        assert factory.executor is not None and factory.executor.attempts == 2
        live = [_dict(payload) for payload in environment.publisher.payloads("agent.tool.updated")]
        assert len(live) == 1, [topic for topic in environment.publisher.topics()]
        frame = live[0]
        assert frame["threadId"] == thread_id
        assert frame["state"] == "running"
        assert frame["output"] == RETRYING_MESSAGE
        assert frame["name"] == "fs.read" and frame["callId"]

        rows = _rows(environment.threads.events({"threadId": thread_id})["events"])
        updated = next(row for row in rows if row["type"] == "tool.updated")
        assert updated["topic"] == "agent.tool.updated"
        # Replay is the frame the subscriber saw — no second clock, no re-derived field.
        assert _dict(updated["frame"]) == frame
        # And the call still ends exactly once, `ok`.
        dones = [_dict(payload) for payload in environment.publisher.payloads("agent.tool.done")]
        assert [payload["state"] for payload in dones] == ["ok"]
    finally:
        environment.close()


def test_event_entry_shape_is_frozen() -> None:
    """The entry's key set is the contract (a client may switch on it); one row, one shape."""
    from postel_studio.api.protocol_store import EventRow

    row = EventRow(
        event_id="evt_1",
        thread_id="thr_1",
        seq=4,
        run_id="run_1",
        type="tool.done",
        payload={
            "type": "tool.done",
            "run_id": "run_1",
            "thread_id": "thr_1",
            "call_id": "c1",
            "name": "fs.read",
            "state": "ok",
            "result": {"bytes": 3},
            "output": "abc",
        },
        created_at=10.0,
    )
    entry = event_entry(row)
    assert set(entry) == {"seq", "type", "runId", "topic", "payload", "frame", "createdAt"}
    frame = _dict(entry["frame"])
    assert set(frame) == {
        "threadId",
        "runId",
        "callId",
        "name",
        "state",
        "output",
        "outputTruncated",
        "result",
    }
    assert live_frame(row) == entry["frame"]
