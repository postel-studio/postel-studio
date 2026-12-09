"""D04 · `thread.* / run.* / session.get / model.list` contract tests over the real kernel pieces.

The run executor is exercised through a real `LoopRuntime` + R02 `FakeProvider` (a first-class R02
adapter) and, for the tool round trip, the **real R04 registry** confined to the Bot's workspace.
R05's approval gate is not merged, so the tool test injects the allow decision R05 will inject; the
`ask` event path is exercised through R01's stub runtime (which does emit `ask`) to prove the
`approval.requested` mapping, and `run.approve` is asserted to be honestly **not wired**.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from postel_studio.api import frames
from postel_studio.api.protocol_payload import (
    MESSAGE_FIELDS,
    RUN_FIELDS,
    SESSION_FIELDS,
    THREAD_FIELDS,
)
from postel_studio.api.protocol_store import RunRow
from postel_studio.api.repository import RepositoryService
from postel_studio.api.runs import RunSpec
from postel_studio.domain.protocol import MESSAGE_MAX_CHARS
from postel_studio.runtime import DEFAULT_CAPABILITIES
from postel_studio.runtime.approvals import (
    InMemoryApprovalPark,
    RuleApprovalGate,
)
from postel_studio.runtime.contract import (
    AgentRuntime,
    ApprovalPolicy,
    Limits,
    ModelRef,
    RunRequest,
    ToolDescriptor,
    WorkspaceRef,
)
from postel_studio.runtime.fake import (
    canonical_script,
    error_script,
    tool_call_script,
)
from postel_studio.runtime.loop import LoopRuntime
from postel_studio.runtime.providers import ProviderCapabilities, ProviderChunk
from postel_studio.runtime.stub import StubRuntime
from postel_studio.runtime.tools import ToolRegistry
from postel_studio.storage.paths import bot_memory_dir_for_id
from tests.d04_util import (
    AllowAllGate,
    D04Env,
    git_repo,
    make_bot,
    make_thread,
    new_env,
    wait_until,
)
from tests.runtime_tools_util import RecordingSink, ScriptedProvider


@pytest.fixture
def env(state_home: Path) -> Iterator[D04Env]:
    environment = new_env(scripts=[canonical_script()])
    yield environment
    environment.close()


def _dict(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    return value


def _rows(value: object) -> list[dict[str, object]]:
    assert isinstance(value, list)
    assert all(isinstance(row, dict) for row in value)
    return [row for row in value if isinstance(row, dict)]


def _code(call: Callable[[], object]) -> str:
    with pytest.raises(frames.FrameError) as caught:
        call()
    return caught.value.code


def _run(env: D04Env, run_id: str) -> RunRow:
    row = env.store.get_run(run_id)
    assert row is not None
    return row


# ---------------------------------------------------------------------------
# Threads
# ---------------------------------------------------------------------------


def test_thread_create_list_get_for_all_three_kinds(env: D04Env, tmp_path: Path) -> None:
    bot_id = make_bot(env, "builder")
    repo_path = git_repo(tmp_path / "proj")
    repo_id = RepositoryService(env.repos).bind({"path": str(repo_path)})["repoId"]
    assert isinstance(repo_id, str)
    group_id = env.groups.create({"name": "core"})["groupId"]
    assert isinstance(group_id, str)

    bot_thread = env.threads.create({"kind": "bot", "botId": bot_id, "title": "bot chat"})
    group_thread = env.threads.create({"kind": "group", "groupId": group_id})
    repo_thread = env.threads.create({"kind": "repo", "repoId": repo_id})
    assert tuple(bot_thread) == THREAD_FIELDS
    assert bot_thread["kind"] == "bot" and bot_thread["botId"] == bot_id
    assert bot_thread["groupId"] is None and bot_thread["repoId"] is None
    assert bot_thread["lastSeq"] == 0 and bot_thread["lastMessageAt"] is None
    assert bot_thread["title"] == "bot chat"
    assert group_thread["groupId"] == group_id
    assert repo_thread["repoId"] == repo_id
    for payload in (bot_thread, group_thread, repo_thread):
        thread_id = payload["threadId"]
        assert isinstance(thread_id, str) and thread_id.startswith("thr_")
        assert env.threads.get({"threadId": thread_id})["threadId"] == thread_id

    listed = env.threads.list({})
    assert {row["threadId"] for row in listed} == {
        bot_thread["threadId"],
        group_thread["threadId"],
        repo_thread["threadId"],
    }
    assert [row["threadId"] for row in env.threads.list({"kind": "group"})] == [
        group_thread["threadId"]
    ]


def test_thread_create_enforces_exactly_one_existing_target(env: D04Env) -> None:
    bot_id = make_bot(env, "builder")
    assert _code(lambda: env.threads.create({"kind": "bot"})) == "INVALID_PARAMS"
    assert (
        _code(lambda: env.threads.create({"kind": "bot", "botId": bot_id, "groupId": "grp_x"}))
        == "INVALID_PARAMS"
    )
    assert _code(lambda: env.threads.create({"kind": "bot", "botId": "bot_nope"})) == (
        "INVALID_PARAMS"
    )
    assert _code(lambda: env.threads.create({"kind": "repo", "repoId": "deadbeefcafe"})) == (
        "REPO_NOT_BOUND"
    )
    assert _code(lambda: env.threads.create({"kind": "nope"})) == "INVALID_PARAMS"


def test_unknown_thread_is_invalid_params(env: D04Env) -> None:
    for call in (
        lambda: env.threads.get({"threadId": "thr_nope"}),
        lambda: env.threads.messages({"threadId": "thr_nope"}),
        lambda: env.threads.read({"threadId": "thr_nope"}),
        lambda: env.threads.subscribe({"threadId": "thr_nope"}),
    ):
        assert _code(call) == "INVALID_PARAMS"


def test_thread_messages_pages_backwards_and_read_pages_forwards(env: D04Env) -> None:
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    for index in range(5):
        env.store.insert_message(
            thread_id, role="user", author_kind="user", bot_id=None, body=f"m{index}"
        )

    page = env.threads.messages({"threadId": thread_id, "limit": 2})
    messages = _rows(page["messages"])
    assert isinstance(messages, list) and len(messages) == 2
    assert [row["seq"] for row in messages] == [4, 5]
    assert tuple(messages[0]) == MESSAGE_FIELDS
    assert page["hasMore"] is True
    assert page["nextBefore"] == 4

    older = env.threads.messages({"threadId": thread_id, "beforeSeq": 4, "limit": 2})
    assert [row["seq"] for row in _rows(older["messages"])] == [2, 3]
    assert older["nextBefore"] == 2

    forwards = env.threads.read({"threadId": thread_id, "afterSeq": 3, "limit": 10})
    assert [row["seq"] for row in _rows(forwards["messages"])] == [4, 5]
    assert forwards["hasMore"] is False
    assert forwards["nextAfter"] == 5
    assert env.threads.read({"threadId": thread_id, "afterSeq": 5})["messages"] == []

    assert _code(lambda: env.threads.messages({"threadId": thread_id, "limit": 101})) == (
        "INVALID_PARAMS"
    )
    assert _code(lambda: env.threads.read({"threadId": thread_id, "afterSeq": -1})) == (
        "INVALID_PARAMS"
    )


def test_thread_subscribe_returns_the_thread_topic_set(env: D04Env) -> None:
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    payload = env.threads.subscribe({"threadId": thread_id})
    assert payload["threadId"] == thread_id
    topics = payload["topics"]
    assert isinstance(topics, list)
    for topic in ("thread.message.created", "run.started", "agent.tool.done", "workspace.updated"):
        assert topic in topics
    assert "task.updated" not in topics  # thread-scoped, not the global set


# ---------------------------------------------------------------------------
# thread.send and the event stream
# ---------------------------------------------------------------------------


def test_thread_send_persists_messages_and_a_terminal_run(env: D04Env) -> None:
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)

    result = env.runs.send({"threadId": thread_id, "body": "hello", "mentions": [bot_id]})
    message = _dict(result["message"])
    run = _dict(result["run"])
    assert isinstance(message, dict) and isinstance(run, dict)
    assert message["seq"] == 1 and message["role"] == "user"
    assert message["content"] == {"mentions": [bot_id]}
    assert run["state"] == "queued"  # the send answer is the queued payload (spec D7)

    assert env.threads.get({"threadId": thread_id})["lastSeq"] == 2
    stored = _rows(env.threads.messages({"threadId": thread_id})["messages"])
    assert [row["role"] for row in stored] == ["user", "assistant"]
    assert stored[1]["body"] == "fake reply"
    assert stored[1]["authorKind"] == "bot" and stored[1]["botId"] == bot_id
    assert env.store.list_events(thread_id)  # every runtime event was persisted

    run_row = _run(env, str(run["runId"]))
    assert run_row.state == "done"
    assert run_row.error_code is None
    status = env.runs.status({"runId": run["runId"]})
    assert tuple(field for field in RUN_FIELDS if field in status) == (
        "runId",
        "threadId",
        "botId",
        "state",
        "origin",
        "provider",
        "model",
        "createdAt",
        "startedAt",
        "finishedAt",
        "usage",
    )
    assert status["usage"] == {
        "promptTokens": 42,
        "completionTokens": 7,
        "cachedTokens": 0,
        "costMicros": 0,
    }


def test_real_run_emits_the_documented_event_sequence(env: D04Env) -> None:
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    env.runs.send({"threadId": thread_id, "body": "hello"})
    topics = env.publisher.topics()
    assert topics == [
        "thread.message.created",
        "run.updated",  # queued
        "workspace.updated",
        "run.started",
        "thread.message.delta",
        "thread.message.delta",
        "thread.message.done",
        "run.updated",  # terminal done
    ]
    created = _dict(env.publisher.payloads("thread.message.created")[0])
    assert _dict(created["message"])["role"] == "user"
    started = _dict(env.publisher.payloads("run.started")[0])
    assert started["state"] == "running"
    assert started["provider"] == "openai_chat" and started["model"] == "test-model"
    done = _dict(env.publisher.payloads("thread.message.done")[0])
    assert _dict(done["message"])["body"] == "fake reply"
    terminal = _dict(env.publisher.payloads("run.updated")[-1])
    assert terminal["state"] == "done"


def test_events_are_persisted_before_they_are_published(env: D04Env) -> None:
    """Reverse check D04 #2: publishing before persisting must turn this red."""
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    env.runs.send({"threadId": thread_id, "body": "hello"})

    mapped = {
        "run.started": "run.started",
        "thread.message.delta": "text.delta",
        "thread.message.done": "text.done",
    }
    seen = 0
    for index, topic in enumerate(env.publisher.topics()):
        expected = mapped.get(topic)
        if expected is None:
            continue
        persisted = env.publisher.persisted_at_publish[index]
        assert expected in persisted, f"{topic} was published before {expected} was persisted"
        seen += 1
    assert seen >= 4
    # And the persisted sequence itself is strictly increasing per thread.
    seqs = [event.seq for event in env.store.list_events(thread_id)]
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs))


def test_second_active_run_is_run_busy(env: D04Env) -> None:
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    # Data-level truth: the partial unique index refuses a second active run for the Bot.
    env.store.insert_run(thread_id, bot_id, origin="user", provider=None, model=None)
    assert _code(lambda: env.runs.send({"threadId": thread_id, "body": "again"})) == "RUN_BUSY"
    with pytest.raises(sqlite3.IntegrityError):
        env.store.insert_run(thread_id, bot_id, origin="user", provider=None, model=None)


def test_send_caps_and_tombstoned_bot(env: D04Env) -> None:
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    too_long = "x" * (MESSAGE_MAX_CHARS + 1)
    assert _code(lambda: env.runs.send({"threadId": thread_id, "body": too_long})) == (
        "INVALID_PARAMS"
    )
    assert (
        _code(lambda: env.runs.send({"threadId": thread_id, "body": "hi", "mentions": ["b"] * 11}))
        == "INVALID_PARAMS"
    )
    assert _code(lambda: env.runs.send({"threadId": thread_id, "body": ""})) == "INVALID_PARAMS"

    env.bots_rpc.delete({"botId": bot_id})
    assert _code(lambda: env.runs.send({"threadId": thread_id, "body": "hi"})) == ("INVALID_PARAMS")
    assert env.store.list_messages_before(thread_id, before_seq=None, limit=10) == ([], False)


# ---------------------------------------------------------------------------
# run.status / cancel / retry / approve, session, models
# ---------------------------------------------------------------------------


def test_provider_errors_are_normalised_and_retry_reuses_the_user_message(
    state_home: Path,
) -> None:
    environment = new_env(scripts=[error_script("provider_auth"), canonical_script()])
    try:
        bot_id = make_bot(environment, "builder")
        thread_id = make_thread(environment, bot_id)
        first = _dict(environment.runs.send({"threadId": thread_id, "body": "hello"})["run"])
        first_row = environment.store.get_run(str(first["runId"]))
        assert first_row is not None
        assert first_row.state == "failed"
        assert first_row.error_code == "provider_auth"

        retried = _dict(environment.runs.retry({"runId": first["runId"]})["run"])
        assert retried["runId"] != first["runId"]
        retried_row = environment.store.get_run(str(retried["runId"]))
        assert retried_row is not None and retried_row.state == "done"
        # Retry does not add a user message; the failed run produced no answer, the retry does.
        stored = _rows(environment.threads.messages({"threadId": thread_id})["messages"])
        assert [row["role"] for row in stored] == ["user", "assistant"]
    finally:
        environment.close()


def test_run_cancel_queued_and_terminal(env: D04Env) -> None:
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    queued = env.store.insert_run(thread_id, bot_id, origin="user", provider=None, model=None)
    cancelled = _dict(env.runs.cancel({"runId": queued.run_id}))
    assert cancelled["state"] == "cancelled"
    assert _code(lambda: env.runs.cancel({"runId": queued.run_id})) == "INVALID_PARAMS"

    finished = _dict(env.runs.send({"threadId": thread_id, "body": "hello"})["run"])
    assert _code(lambda: env.runs.cancel({"runId": finished["runId"]})) == "INVALID_PARAMS"
    assert _code(lambda: env.runs.status({"runId": "run_nope"})) == "INVALID_PARAMS"


def test_run_retry_without_a_user_message_is_invalid_params(env: D04Env) -> None:
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    run = env.store.insert_run(thread_id, bot_id, origin="user", provider=None, model=None)
    env.runs.cancel({"runId": run.run_id})
    assert _code(lambda: env.runs.retry({"runId": run.run_id})) == "INVALID_PARAMS"


def test_run_retry_while_busy_is_run_busy(env: D04Env) -> None:
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    first = env.store.insert_run(thread_id, bot_id, origin="user", provider=None, model=None)
    env.runs.cancel({"runId": first.run_id})
    env.store.insert_run(thread_id, bot_id, origin="user", provider=None, model=None)
    # No user message exists yet, but the busy check runs first (data-level invariant).
    assert _code(lambda: env.runs.retry({"runId": first.run_id})) == "RUN_BUSY"


@dataclass
class ApprovalFactory:
    """Real R05 gate + park: an fs.write in `ask` mode parks, then resumes exactly once."""

    sink: RecordingSink = field(init=False)

    def __post_init__(self) -> None:
        self.sink = RecordingSink()

    def build(self, spec: RunSpec) -> tuple[LoopRuntime, RunRequest]:
        provider = ScriptedProvider(
            [
                tool_call_script(
                    name="fs.write",
                    arguments='{"path": "out.txt", "content": "approved"}',
                ),
                canonical_script(),
            ]
        )
        registry = ToolRegistry(spec.workspace_path, audit=self.sink)
        runtime = LoopRuntime(provider, executor=registry, gate=RuleApprovalGate(), park=spec.park)
        return runtime, _approval_request_for(spec, registry.descriptors())


def _approval_request_for(spec: RunSpec, tools: tuple[ToolDescriptor, ...]) -> RunRequest:
    return RunRequest(
        run_id=spec.run_id,
        thread_id=spec.thread_id,
        bot_id=spec.bot_id,
        model=ModelRef(provider=spec.provider, model_id=spec.model),
        system_prompt=spec.system_prompt,
        messages=spec.history,
        tools=tools,
        limits=Limits(
            max_turns=10,
            max_tokens=10_000,
            wall_clock_seconds=60.0,
            max_tool_output_bytes=4096,
            max_subagent_depth=1,
        ),
        approval_policy=ApprovalPolicy(mode="ask"),
        workspace=WorkspaceRef(path=spec.workspace_path, branch=spec.workspace_branch),
    )


def _parked_environment(state_home: Path) -> tuple[D04Env, InMemoryApprovalPark, str, str]:
    """Start a real run that parks on `ask`; return (env, park, run_id, thread_id)."""
    park = InMemoryApprovalPark()
    environment = new_env(
        scripts=[],
        factory=ApprovalFactory(),
        sync_spawn=False,
        park=park,
    )
    bot_id = make_bot(environment, "builder")
    thread_id = make_thread(environment, bot_id)
    run = _dict(environment.runs.send({"threadId": thread_id, "body": "write it"})["run"])
    run_id = str(run["runId"])
    wait_until(
        lambda: bool(environment.publisher.payloads("approval.requested")),
        timeout=_RUN_SETTLE_SECONDS,
    )
    return environment, park, run_id, thread_id


def test_park_approve_resumes_the_tool_exactly_once(state_home: Path) -> None:
    environment, _park, run_id, thread_id = _parked_environment(state_home)
    try:
        asked = _dict(environment.publisher.payloads("approval.requested")[0])
        approval_id = str(asked["approvalId"])
        assert asked["runId"] == run_id and asked["tool"] == "fs.write"
        assert "question" in asked and "risk" in asked
        assert _run(environment, run_id).state == "waiting_approval"

        decided = _dict(
            environment.runs.approve(
                {"runId": run_id, "approvalId": approval_id, "decision": "allow"}
            )
        )
        assert decided["decision"] == "allow" and decided["approvalId"] == approval_id

        wait_until(lambda: _run(environment, run_id).state == "done", timeout=_RUN_SETTLE_SECONDS)
        # The real R04 registry executed fs.write once, and the loop resumed exactly once.
        workspace = bot_memory_dir_for_id(_run(environment, run_id).bot_id)
        assert (workspace / "out.txt").read_text(encoding="utf-8") == "approved"
        types = [event.type for event in environment.store.list_events(thread_id)]
        assert types.count("ask") == 1
        assert types.count("tool.started") == 1
        resolved = _dict(environment.publisher.payloads("approval.resolved")[0])
        assert resolved["decision"] == "allow" and resolved["approvalId"] == approval_id
        # The decision is persisted on the approvals row (R05's ApprovalDecision.to_row fields).
        row = environment.store._conn.execute(
            "SELECT decision, decided_by FROM approvals WHERE approval_id = ?", (approval_id,)
        ).fetchone()
        assert row is not None and row["decision"] == "allow" and row["decided_by"] == "user"
    finally:
        environment.close()


#: 这些用例等的是**另一个线程里的一次工具往返**，不是产品行为；5 秒是"这台机器当时不忙"的假设。
#: 并行跑全量（`-n auto`）时有 14 个 worker 抢 CPU，实测偶发超时——那是测试的假设错了，不是
#: 产品慢了（同样的代码单跑 3 次全绿）。给足 15 秒，并在这里写清楚为什么。
_RUN_SETTLE_SECONDS = 15.0


def test_park_deny_feeds_the_denial_back_and_continues(state_home: Path) -> None:
    environment, _park, run_id, thread_id = _parked_environment(state_home)
    try:
        asked = _dict(environment.publisher.payloads("approval.requested")[0])
        approval_id = str(asked["approvalId"])
        decided = _dict(
            environment.runs.approve(
                {"runId": run_id, "approvalId": approval_id, "decision": "deny"}
            )
        )
        assert decided["decision"] == "deny"
        wait_until(lambda: _run(environment, run_id).state == "done", timeout=_RUN_SETTLE_SECONDS)
        workspace = bot_memory_dir_for_id(_run(environment, run_id).bot_id)
        assert not (workspace / "out.txt").exists()  # denied never executes
        done = _dict(environment.publisher.payloads("agent.tool.done")[0])
        assert done["state"] == "denied"
        types = [event.type for event in environment.store.list_events(thread_id)]
        assert types.count("tool.started") == 0
        assert types.count("approval.resolved") == 0  # the event row is runtime `ask`/`tool.done`
        assert _run(environment, run_id).state == "done"
    finally:
        environment.close()


def test_run_approve_refuses_unknown_expired_wrong_run_and_second_decisions(
    state_home: Path,
) -> None:
    environment, _park, run_id, thread_id = _parked_environment(state_home)
    try:
        asked = _dict(environment.publisher.payloads("approval.requested")[0])
        approval_id = str(asked["approvalId"])
        assert (
            _code(
                lambda: environment.runs.approve(
                    {"runId": run_id, "approvalId": "apr_does_not_exist", "decision": "allow"}
                )
            )
            == "INVALID_PARAMS"
        )
        assert (
            _code(
                lambda: environment.runs.approve(
                    {"runId": "run_wrong", "approvalId": approval_id, "decision": "allow"}
                )
            )
            == "INVALID_PARAMS"
        )
        assert (
            _code(
                lambda: environment.runs.approve(
                    {"runId": run_id, "approvalId": approval_id, "decision": "maybe"}
                )
            )
            == "INVALID_PARAMS"
        )
        # Still parked after the refused calls, so the real decision can still land.
        assert _run(environment, run_id).state == "waiting_approval"
        environment.runs.approve({"runId": run_id, "approvalId": approval_id, "decision": "allow"})
        wait_until(lambda: _run(environment, run_id).state == "done", timeout=_RUN_SETTLE_SECONDS)
        # One-shot: a second decision for the same (now consumed) ask is refused.
        assert (
            _code(
                lambda: environment.runs.approve(
                    {"runId": run_id, "approvalId": approval_id, "decision": "deny"}
                )
            )
            == "INVALID_PARAMS"
        )
        assert (
            _code(
                lambda: environment.runs.approve(
                    {
                        "runId": run_id,
                        "approvalId": approval_id,
                        "decision": "allow",
                        "scope": "run",
                    }
                )
            )
            == "INVALID_PARAMS"
        )
        del thread_id
    finally:
        environment.close()


def test_abort_while_parked_ends_cancelled_and_leaves_no_answerable_ask(
    state_home: Path,
) -> None:
    environment, _park, run_id, thread_id = _parked_environment(state_home)
    try:
        asked = _dict(environment.publisher.payloads("approval.requested")[0])
        approval_id = str(asked["approvalId"])
        environment.runs.cancel({"runId": run_id})
        wait_until(
            lambda: _run(environment, run_id).state == "cancelled", timeout=_RUN_SETTLE_SECONDS
        )
        types = [event.type for event in environment.store.list_events(thread_id)]
        assert types.count("run.cancelled") == 1
        # The park dropped the ask: a late decision is an explicit refusal, not a resume.
        assert (
            _code(
                lambda: environment.runs.approve(
                    {"runId": run_id, "approvalId": approval_id, "decision": "allow"}
                )
            )
            == "INVALID_PARAMS"
        )
        workspace = bot_memory_dir_for_id(_run(environment, run_id).bot_id)
        assert not (workspace / "out.txt").exists()
        row = environment.store._conn.execute(
            "SELECT decision FROM approvals WHERE approval_id = ?", (approval_id,)
        ).fetchone()
        assert row is not None and row["decision"] is None  # never decided
    finally:
        environment.close()


def test_session_is_created_on_run_start_and_returned_by_session_get(env: D04Env) -> None:
    bot_id = make_bot(env, "builder")
    thread_id = make_thread(env, bot_id)
    assert env.runs.session_get({"threadId": thread_id}) is None
    env.runs.send({"threadId": thread_id, "body": "hello"})
    session = env.runs.session_get({"threadId": thread_id})
    assert session is not None
    assert tuple(session) == SESSION_FIELDS
    assert session["state"] == "idle"  # run finished
    assert session["threadId"] == thread_id and session["botId"] == bot_id
    assert session["transcriptPath"] is None  # R06 owns transcripts


def test_model_list_returns_descriptors_and_empty_when_unconfigured(env: D04Env) -> None:
    from postel_studio.api.protocol_rpc import ModelsService
    from postel_studio.runtime.registry import ProviderRegistry

    assert ModelsService(ProviderRegistry.from_mappings([])).list({}) == []
    registry = ProviderRegistry.from_mappings(
        [
            {
                "provider": "openai_chat",
                "model_id": "m1",
                "max_context": 128000,
                "tools": True,
                "parallel_tool_calls": True,
                "reasoning": False,
                "images": False,
                "streaming": True,
                "cost": {"input_per_million": 1.0, "output_per_million": 2.0},
            }
        ]
    )
    rows = ModelsService(registry).list({})
    assert len(rows) == 1
    assert rows[0]["provider"] == "openai_chat"
    assert rows[0]["modelId"] == "m1"
    assert rows[0]["maxContext"] == 128000
    assert rows[0]["tools"] is True and rows[0]["reasoning"] is False
    assert rows[0]["cost"] == {
        "inputPerMillion": 1.0,
        "outputPerMillion": 2.0,
        "cachedInputPerMillion": None,
    }


def test_unconfigured_provider_fails_the_run_honestly(state_home: Path) -> None:
    # D08 (D5): "nothing configured" now means *all three* levels — no registered provider, no
    # settings default, no environment key. The real factory is what turns that into
    # `ADAPTER_UNAVAILABLE` (a scripted fake factory would supply a credential the kernel does not
    # have, so it cannot prove this), and the kernel must not fabricate an assistant answer.
    from postel_studio.api.native_runs import NativeRunFactory

    environment = new_env(factory=NativeRunFactory(), settings=None)
    try:
        # Clear the configured provider/model: the run must fail, not invent an answer.
        environment.settings.write(
            __import__("postel_studio.domain.protocol", fromlist=["Settings"]).Settings()
        )
        bot_id = make_bot(environment, "builder")
        thread_id = make_thread(environment, bot_id)
        queued = _dict(environment.runs.send({"threadId": thread_id, "body": "hello"})["run"])
        run = environment.store.get_run(str(queued["runId"]))
        assert run is not None
        assert run.state == "failed"
        assert run.error_code == "ADAPTER_UNAVAILABLE"
        stored = _rows(environment.threads.messages({"threadId": thread_id})["messages"])
        assert [row["role"] for row in stored] == ["user"]  # no fabricated assistant answer
        assert "run.started" not in environment.publisher.topics()
    finally:
        environment.close()


# ---------------------------------------------------------------------------
# Cooperative cancel and the broader event surface
# ---------------------------------------------------------------------------


@dataclass
class SlowProvider:
    """A provider that streams slowly and ends a turn with a tool call (real R02 seam).

    R03's abort is cooperative and takes effect at an **event/turn boundary** (R03 A4/D11), not in
    the middle of a provider stream. A scripted tool-call turn gives the test a deterministic
    boundary where the cancellation token is observed before the tool would execute.
    """

    capabilities: ProviderCapabilities = DEFAULT_CAPABILITIES

    def stream(self, request: object) -> AsyncIterator[ProviderChunk]:
        async def generate() -> AsyncIterator[ProviderChunk]:
            from postel_studio.runtime.providers import FinishChunk, ToolCallChunk

            for _ in range(50):
                await asyncio.sleep(0.01)
                yield ToolCallChunk(
                    index=0, id="call_slow", name="fs.read", arguments_delta='{"path": "x"}'
                )
            yield FinishChunk(reason="tool_calls")

        return generate()


class SlowFactory:
    def build(self, spec: RunSpec) -> tuple[LoopRuntime, RunRequest]:
        runtime = LoopRuntime(SlowProvider())
        return runtime, _request_for(spec)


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
            max_tool_output_bytes=4096,
            max_subagent_depth=1,
        ),
        approval_policy=ApprovalPolicy(mode="never"),
        workspace=WorkspaceRef(path=spec.workspace_path, branch=spec.workspace_branch),
    )


def test_cancel_running_run_is_cooperative_and_terminal_once(state_home: Path) -> None:
    environment = new_env(scripts=[], factory=SlowFactory(), sync_spawn=False)
    try:
        bot_id = make_bot(environment, "builder")
        thread_id = make_thread(environment, bot_id)
        run = _dict(environment.runs.send({"threadId": thread_id, "body": "hello"})["run"])
        run_id = run["runId"]
        wait_until(lambda: bool(environment.publisher.payloads("run.started")), timeout=3.0)
        current = _dict(environment.runs.cancel({"runId": run_id}))
        assert current["state"] in {"running", "cancelled"}
        # Wait on **the thing this test asserts**, not on a proxy for it: `_finish` writes the
        # terminal row and then publishes, so polling the store's state and reading the publisher
        # straight afterwards is a race (C11 saw it fail on a 2-core CI runner with the last
        # published `run.updated` still `queued`). The published frame is what "terminal once"
        # means, so poll it, then assert it is the only terminal one.
        wait_until(
            lambda: any(
                payload.get("state") == "cancelled"
                for payload in environment.publisher.payloads("run.updated")
            ),
            timeout=3.0,
        )
        assert _run(environment, str(run_id)).state == "cancelled"
        terminal_frames = [
            _dict(payload)
            for payload in environment.publisher.payloads("run.updated")
            if payload.get("state") != "queued"
        ]
        assert [frame["state"] for frame in terminal_frames] == ["cancelled"]
        # Exactly one terminal event was persisted by the runtime.
        types = [event.type for event in environment.store.list_events(thread_id)]
        assert types.count("run.cancelled") == 1
    finally:
        environment.close()


def test_thread_interrupt_cancels_the_active_run(state_home: Path) -> None:
    environment = new_env(scripts=[], factory=SlowFactory(), sync_spawn=False)
    try:
        bot_id = make_bot(environment, "builder")
        thread_id = make_thread(environment, bot_id)
        environment.runs.send({"threadId": thread_id, "body": "hello"})
        wait_until(lambda: bool(environment.publisher.payloads("run.started")), timeout=3.0)
        result = environment.runs.interrupt_thread({"threadId": thread_id})
        assert result["threadId"] == thread_id
        assert isinstance(result["runId"], str)
        wait_until(
            lambda: environment.store.latest_run_for_thread(thread_id).state == "cancelled",  # type: ignore[union-attr]
            timeout=3.0,
        )
        idle = environment.runs.interrupt_thread({"threadId": thread_id})
        assert idle == {"threadId": thread_id, "runId": None, "interrupted": False}
    finally:
        environment.close()


@dataclass
class StubFactory:
    """R01's stub runtime: emits every event variant (used for the non-approval topics)."""

    def build(self, spec: RunSpec) -> tuple[AgentRuntime, RunRequest]:
        return StubRuntime(), _request_for(spec)


def test_stub_runtime_maps_every_documented_topic(state_home: Path) -> None:
    environment = new_env(scripts=[], factory=StubFactory())
    try:
        bot_id = make_bot(environment, "builder")
        thread_id = make_thread(environment, bot_id)
        environment.runs.send({"threadId": thread_id, "body": "hello"})
        topics = set(environment.publisher.topics())
        for topic in (
            "run.started",
            "run.updated",
            "thread.message.created",
            "thread.message.delta",
            "thread.message.done",
            "agent.tool.started",
            # The stub runtime is the fixture that walks every event variant; C11 gave the
            # **production** loop a producer for this one too (its tool-retry path), so the
            # stub's `tool.updated` event keeps this frame covered here as well.
            "agent.tool.updated",
            "agent.tool.done",
            "workspace.updated",
        ):
            assert topic in topics, topic
    finally:
        environment.close()


def test_tool_round_trip_emits_agent_tool_topics_and_persists_tool_calls(
    state_home: Path,
) -> None:
    """Real R04 registry (fs.read) inside the Bot workspace, driven by the real R03 loop."""

    class ToolFactory:
        """One run, two model rounds: a real tool call, then the answer."""

        def build(self, spec: RunSpec) -> tuple[LoopRuntime, RunRequest]:
            provider = ScriptedProvider(
                [
                    tool_call_script(name="fs.read", arguments='{"path": "README.md"}'),
                    canonical_script(),
                ]
            )
            registry = ToolRegistry(spec.workspace_path, audit=RecordingSink())
            runtime = LoopRuntime(provider, executor=registry, gate=AllowAllGate())
            return runtime, _request_for(spec)

    factory = ToolFactory()
    environment = new_env(scripts=[], factory=factory)
    try:
        bot_id = make_bot(environment, "builder")
        workspace = bot_memory_dir_for_id(bot_id)
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "README.md").write_text("hello from the workspace\n", encoding="utf-8")
        thread_id = make_thread(environment, bot_id)
        run = _dict(
            environment.runs.send({"threadId": thread_id, "body": "read the readme"})["run"]
        )
        row = environment.store.get_run(str(run["runId"]))
        assert row is not None and row.state == "done"
        started = environment.publisher.payloads("agent.tool.started")
        done = [_dict(item) for item in environment.publisher.payloads("agent.tool.done")]
        assert len(started) == 1 and len(done) == 1
        assert _dict(started[0])["name"] == "fs.read"
        assert done[0]["state"] == "ok"
        result = done[0]["result"]
        assert isinstance(result, dict)
        assert result["path"] == "README.md" and result["bytes"] == 25
        rows = environment.store._conn.execute(
            "SELECT name, state FROM tool_calls WHERE run_id = ?", (run["runId"],)
        ).fetchall()
        assert [(row["name"], row["state"]) for row in rows] == [("fs.read", "ok")]
        # The tool result was fed back to the model: the second turn happens and answers.
        message = _dict(environment.publisher.payloads("thread.message.done")[0]["message"])
        assert message["body"] == "fake reply"
    finally:
        environment.close()
