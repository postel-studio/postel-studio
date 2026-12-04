"""U21a · the trajectory substrate: snapshot, recorder, `trajectory.list/get` (issue #145).

Three layers, all real:

* the **pure** snapshot builder (`domain/trajectory.py`): shape, redaction, truncation;
* the **recorder** in `NativeRunFactory.build`: one row per run, from the objects the loop gets;
* the **read frames** over a real SQLite file (`ProtocolStore` + `TrajectoryService`).

The contract is ``docs/design/issues/U21a-trajectory.md``; field names below are transcribed from
it, not imported from the implementation.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest

from postel_studio.api import frames
from postel_studio.api.protocol_store import ProtocolStore
from postel_studio.api.runs import RunSpec
from postel_studio.api.trajectory_rpc import TrajectoryService
from postel_studio.domain.trajectory import (
    SNAPSHOT_MAX_BYTES,
    base_url_host,
    build_run_snapshot,
    decode_run_snapshot,
    encode_run_snapshot,
)
from postel_studio.runtime.contract import Message
from postel_studio.storage.db import BotStore

SECRET = "sk-live-0123456789abcdef"


def _snapshot(**overrides: object) -> dict[str, object]:
    """A complete, small snapshot (every §1.1 field; overrides for the case under test)."""
    values: dict[str, object] = {
        "system_prompt": "You are builder, a Postel Studio Bot.\n\ncharter",
        "history_count": 2,
        "history_chars": 11,
        "tools": [("fs.read", 120), ("git.status", 40)],
        "provider": "openai_chat",
        "protocol": "openai_chat",
        "model": "gpt-4o",
        "base_url": "https://api.example.com/v1",
        "reasoning_effort": "high",
        "max_turns": 50,
        "max_tokens": 100_000,
        "max_wall_seconds": 600.0,
        "max_tool_output_bytes": 1_048_576,
        "approval_mode": "ask",
        "approval_rules": ({"tool": "exec.run", "effect": "require_approval"},),
        "workspace_path": "/home/u/.postel/bots/builder",
        "workspace_branch": "memory",
        "workspace_worktree_id": None,
        "bot_id": "bot_01J8Z3K4M5N6P7Q8R9S0T1V2W3",
        "bot_name": "builder",
        "bot_role": "worker",
        "bot_permission": "L1",
        "created_at": 1_767_000_000.123,
    }
    values.update(overrides)
    return build_run_snapshot(**values)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 1 · the pure snapshot: shape, redaction, truncation
# ---------------------------------------------------------------------------


def test_snapshot_has_the_contracted_shape() -> None:
    snapshot = _snapshot()
    assert snapshot["history"] == {"count": 2, "chars": 11}
    assert snapshot["tools"] == [
        {"name": "fs.read", "schema_bytes": 120},
        {"name": "git.status", "schema_bytes": 40},
    ]
    assert snapshot["limits"] == {
        "max_turns": 50,
        "max_tokens": 100_000,
        "max_wall_seconds": 600.0,
        "max_tool_output_bytes": 1_048_576,
    }
    assert snapshot["approval_policy"] == {
        "mode": "ask",
        "rules": [{"tool": "exec.run", "effect": "require_approval"}],
    }
    assert snapshot["workspace"] == {
        "path": "/home/u/.postel/bots/builder",
        "branch": "memory",
        "worktree_id": None,
    }
    assert snapshot["bot"] == {
        "botId": "bot_01J8Z3K4M5N6P7Q8R9S0T1V2W3",
        "name": "builder",
        "role": "worker",
        "permission": "L1",
    }
    assert snapshot["created_at"] == 1_767_000_000.123
    assert "truncated" not in snapshot


def test_encoding_is_deterministic() -> None:
    """Same inputs → byte-identical JSON (the snapshot is evidence, not a rendering)."""
    assert encode_run_snapshot(_snapshot()) == encode_run_snapshot(_snapshot())


def test_base_url_host_keeps_scheme_host_path_and_drops_query_and_userinfo() -> None:
    assert base_url_host("https://api.example.com/v1") == "https://api.example.com/v1"
    assert base_url_host("https://api.example.com/v1?api-version=7&token=abc") == (
        "https://api.example.com/v1"
    )
    assert base_url_host("https://alice:s3cret@api.example.com:8443/v1") == (
        "https://api.example.com:8443/v1"
    )
    assert base_url_host("HTTP://API.Example.com/v1#frag") == "http://api.example.com/v1"
    # Not URLs: do not echo the raw text back as if it were a host.
    assert base_url_host("") == ""
    assert base_url_host("relative/path") == ""
    assert base_url_host("https://") == ""


def test_snapshot_never_carries_a_secret() -> None:
    """The acceptance scan: no key shape anywhere in the serialised snapshot (U21a §2)."""
    encoded = encode_run_snapshot(
        _snapshot(
            base_url=(
                f"https://user:{SECRET}@api.example.com/v1?access_token={SECRET}&api_key={SECRET}"
            ),
            system_prompt="normal charter text",
        )
    )
    for needle in ("sk-", "api_key", "Bearer", SECRET):
        assert needle not in encoded
    snapshot = decode_run_snapshot(encoded)
    assert snapshot is not None
    assert snapshot["base_url_host"] == "https://api.example.com/v1"


def test_an_oversized_system_prompt_is_truncated_and_marked() -> None:
    prompt = "x" * (SNAPSHOT_MAX_BYTES * 2)
    encoded = encode_run_snapshot(_snapshot(system_prompt=prompt))
    assert len(encoded.encode("utf-8")) <= SNAPSHOT_MAX_BYTES
    snapshot = decode_run_snapshot(encoded)
    assert snapshot is not None
    assert snapshot["truncated"] == ["system_prompt"]
    stored = snapshot["system_prompt"]
    assert isinstance(stored, str)
    assert stored == prompt[: len(stored)]  # a prefix, never a mangled middle
    assert 0 < len(stored) < len(prompt)


def test_a_multi_byte_prompt_still_fits_under_the_cap() -> None:
    """The cap is UTF-8 bytes, not characters: a 4-byte-scalar prompt must still fit."""
    prompt = "轨迹" * (SNAPSHOT_MAX_BYTES // 3)
    encoded = encode_run_snapshot(_snapshot(system_prompt=prompt))
    assert len(encoded.encode("utf-8")) <= SNAPSHOT_MAX_BYTES
    snapshot = decode_run_snapshot(encoded)
    assert snapshot is not None
    assert snapshot["truncated"] == ["system_prompt"]
    assert isinstance(snapshot["system_prompt"], str)


def test_a_snapshot_that_fits_is_not_marked() -> None:
    snapshot = decode_run_snapshot(encode_run_snapshot(_snapshot()))
    assert snapshot is not None
    assert "truncated" not in snapshot


def test_decode_rejects_non_objects() -> None:
    assert decode_run_snapshot("not json") is None
    assert decode_run_snapshot("[1, 2]") is None


# ---------------------------------------------------------------------------
# 2 · the recorder: NativeRunFactory.build writes exactly one snapshot
# ---------------------------------------------------------------------------


def _spec(workspace: Path, *, run_id: str = "run_01J8Z3K4M5N6P7Q8R9S0T1V2W5") -> RunSpec:
    return RunSpec(
        run_id=run_id,
        thread_id="thr_01J8Z3K4M5N6P7Q8R9S0T1V2W4",
        bot_id="bot_01J8Z3K4M5N6P7Q8R9S0T1V2W3",
        bot_name="builder",
        bot_role="worker",
        permission="L1",
        approval_mode="ask",
        provider="openai_chat",
        model="gpt-4o",
        system_prompt="You are builder, a Postel Studio Bot.\n\ncharter",
        history=(Message(role="user", content="hello"),),
        workspace_path=str(workspace),
        workspace_branch="memory",
        workspace_worktree_id=None,
    )


def test_native_run_factory_records_one_snapshot(tmp_path: Path) -> None:
    from postel_studio.api.native_runs import NativeRunFactory
    from postel_studio.runner import ProviderConfig
    from postel_studio.runtime.fake import FakeProvider

    recorded: list[tuple[str, str]] = []
    factory = NativeRunFactory(
        config=ProviderConfig(
            provider="openai_chat",
            model="gpt-4o",
            base_url="https://api.example.com/v1?token=" + SECRET,
            api_key=SECRET,
        ),
        provider_factory=lambda model, config: FakeProvider(script=()),
        record_input=lambda run_id, payload: recorded.append((run_id, payload)),
    )
    factory.build(_spec(tmp_path))
    assert len(recorded) == 1
    run_id, payload = recorded[0]
    assert run_id == _spec(tmp_path).run_id
    snapshot = decode_run_snapshot(payload)
    assert snapshot is not None
    assert snapshot["provider"] == "openai_chat"
    assert snapshot["protocol"] == "openai_chat"
    assert snapshot["model"] == "gpt-4o"
    assert snapshot["base_url_host"] == "https://api.example.com/v1"
    assert snapshot["history"] == {"count": 1, "chars": len("hello")}
    tools = snapshot["tools"]
    assert isinstance(tools, list) and tools
    assert all(set(tool) == {"name", "schema_bytes"} for tool in tools)
    assert snapshot["bot"] == {
        "botId": "bot_01J8Z3K4M5N6P7Q8R9S0T1V2W3",
        "name": "builder",
        "role": "worker",
        "permission": "L1",
    }
    workspace = snapshot["workspace"]
    assert isinstance(workspace, dict) and workspace["branch"] == "memory"
    assert len(payload.encode("utf-8")) <= SNAPSHOT_MAX_BYTES
    for needle in ("sk-", "api_key", "Bearer", SECRET):
        assert needle not in payload


# ---------------------------------------------------------------------------
# 3 · the read frames over a real database
# ---------------------------------------------------------------------------


class _World:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.store = ProtocolStore(path)
        self.bots = BotStore()
        self.service = TrajectoryService(self.store, self.bots)

    def close(self) -> None:
        self.store.close()
        self.bots.close()


def _runs(page: dict[str, object]) -> list[dict[str, object]]:
    return cast("list[dict[str, object]]", page["runs"])


def _steps(detail: dict[str, object]) -> list[dict[str, object]]:
    return cast("list[dict[str, object]]", detail["steps"])


@pytest.fixture
def world(state_home: Path) -> Iterator[_World]:
    state_home.mkdir(parents=True, exist_ok=True)
    instance = _World(state_home / "state.db")
    yield instance
    instance.close()


def _bot(world: _World, name: str = "builder") -> str:
    return world.bots.create(name).bot_id


def _run(world: _World, thread_id: str, bot_id: str, *, created_at: float) -> str:
    """One finished run with a controlled `created_at` (the list's paging key)."""
    run = world.store.insert_run(
        thread_id, bot_id, origin="user", provider="openai_chat", model="gpt-4o"
    )
    with sqlite3.connect(world.path) as conn:
        conn.execute("UPDATE runs SET created_at = ? WHERE run_id = ?", (created_at, run.run_id))
    world.store.transition_run(run.run_id, "running", started_at=created_at)
    world.store.transition_run(run.run_id, "done", finished_at=created_at + 0.5)
    return run.run_id


def _append(world: _World, thread_id: str, run_id: str, kind: str, **payload: object) -> None:
    body: dict[str, object] = {"type": kind, "run_id": run_id, "thread_id": thread_id}
    body.update(payload)
    world.store.append_event(thread_id, run_id=run_id, event_type=kind, payload=body)


def test_get_answers_the_snapshot_and_the_ordered_steps(world: _World) -> None:
    bot_id = _bot(world)
    thread_id = world.store.create_thread("bot", bot_id=bot_id, title="t").thread_id
    run_id = _run(world, thread_id, bot_id, created_at=1.0)
    world.store.record_run_input(run_id, encode_run_snapshot(_snapshot()))
    _append(world, thread_id, run_id, "run.started", bot_id=bot_id)
    _append(world, thread_id, run_id, "turn.started", index=0)
    _append(world, thread_id, run_id, "thinking.delta", delta="let me think")
    _append(world, thread_id, run_id, "text.delta", delta="hello ")
    _append(world, thread_id, run_id, "text.delta", delta="world")
    _append(
        world,
        thread_id,
        run_id,
        "turn.done",
        index=0,
        finish_reason="stop",
        usage={"prompt_tokens": 120, "completion_tokens": 2, "cached_tokens": 0},
    )
    world.store.add_usage(run_id, prompt_tokens=120, completion_tokens=2, cached_tokens=0)

    payload = world.service.get({"runId": run_id})
    assert payload["runId"] == run_id
    assert payload["botId"] == bot_id
    assert payload["threadId"] == thread_id
    assert payload["state"] == "done"
    assert payload["input"] == _snapshot()
    steps = _steps(payload)
    # The input step comes first, has no row, and says so.
    assert steps[0]["type"] == "model.request"
    assert steps[0]["seq"] is None
    assert steps[0]["synthetic"] is True
    assert steps[0]["payload"] == {
        "provider": "openai_chat",
        "model": "gpt-4o",
        "toolCount": 2,
        "historyCount": 2,
    }
    kinds = [step["type"] for step in steps]
    assert kinds.index("thinking.delta") > 0  # `thinking` is a step kind of its own
    thinking = steps[kinds.index("thinking.delta")]
    thinking_payload = thinking["payload"]
    assert isinstance(thinking_payload, dict)
    assert thinking_payload["delta"] == "let me think"
    assert thinking["seq"] is not None
    # One model.response right after its turn.done.
    turn_index = kinds.index("turn.done")
    response = steps[turn_index + 1]
    assert response["type"] == "model.response"
    assert response["synthetic"] is True
    assert response["payload"] == {
        "turn": 0,
        "completionChars": len("hello world"),
        "finishReason": "stop",
        "usage": {"promptTokens": 120, "completionTokens": 2, "cachedTokens": 0},
    }
    # Persisted rows keep their seq; synthetic steps have none.
    assert next(step["seq"] for step in steps if step["type"] != "model.request") == 1


def test_the_recorder_feeds_the_get_frame_end_to_end(world: _World, tmp_path: Path) -> None:
    """One row written by the factory is what `trajectory.get` reads back (real seam, no HTTP)."""
    from postel_studio.api.native_runs import NativeRunFactory
    from postel_studio.runner import ProviderConfig
    from postel_studio.runtime.fake import FakeProvider

    bot_id = _bot(world)
    thread_id = world.store.create_thread("bot", bot_id=bot_id).thread_id
    run_id = _run(world, thread_id, bot_id, created_at=1.0)
    factory = NativeRunFactory(
        config=ProviderConfig(
            provider="openai_chat", model="gpt-4o", base_url="https://api.example.com/v1"
        ),
        provider_factory=lambda model, config: FakeProvider(script=()),
        record_input=world.store.record_run_input,
    )
    factory.build(_spec(tmp_path, run_id=run_id))
    payload = world.service.get({"runId": run_id})
    snapshot = payload["input"]
    assert isinstance(snapshot, dict)
    assert snapshot["model"] == "gpt-4o"
    assert payload["steps"][0]["type"] == "model.request"  # type: ignore[index]
    # The list's derived count agrees with the detail frame (one synthetic step, no events).
    page = world.service.list({"botId": bot_id})
    assert _runs(page)[0]["stepCount"] == len(_steps(payload))


def test_get_answers_input_null_for_a_run_without_a_snapshot(world: _World) -> None:
    bot_id = _bot(world)
    thread_id = world.store.create_thread("bot", bot_id=bot_id).thread_id
    run_id = _run(world, thread_id, bot_id, created_at=1.0)
    _append(world, thread_id, run_id, "run.started", bot_id=bot_id)

    payload = world.service.get({"runId": run_id})
    assert payload["input"] is None
    steps = _steps(payload)
    assert [step["type"] for step in steps] == ["run.started"]  # never an invented request


def test_get_rejects_an_unknown_run(world: _World) -> None:
    with pytest.raises(frames.FrameError) as caught:
        world.service.get({"runId": "run_nope"})
    assert caught.value.code == "INVALID_PARAMS"


def test_record_run_input_writes_once_and_ignores_unknown_runs(world: _World) -> None:
    bot_id = _bot(world)
    thread_id = world.store.create_thread("bot", bot_id=bot_id).thread_id
    run_id = _run(world, thread_id, bot_id, created_at=1.0)
    assert world.store.record_run_input(run_id, '{"first":true}') is True
    assert world.store.record_run_input(run_id, '{"second":true}') is True  # no rewrite
    assert world.store.get_run_input(run_id) == '{"first":true}'
    assert world.store.record_run_input("run_nope", "{}") is False
    assert world.store.get_run_input("run_nope") is None


def test_list_is_newest_first_with_a_working_keyset_cursor(world: _World) -> None:
    bot_id = _bot(world)
    thread_id = world.store.create_thread("bot", bot_id=bot_id).thread_id
    first = _run(world, thread_id, bot_id, created_at=100.0)
    second = _run(world, thread_id, bot_id, created_at=200.0)
    third = _run(world, thread_id, bot_id, created_at=300.0)
    world.store.record_run_input(third, encode_run_snapshot(_snapshot()))
    _append(world, thread_id, third, "turn.done", index=0, finish_reason="stop")
    world.store.add_usage(third, prompt_tokens=10, completion_tokens=5, cached_tokens=2)

    page = world.service.list({"botId": bot_id, "limit": 2})
    rows = _runs(page)
    assert [row["runId"] for row in rows] == [third, second]
    assert page["nextCursor"]
    newest = rows[0]
    assert newest["threadKind"] == "bot"
    assert newest["promptTokens"] == 10
    assert newest["completionTokens"] == 5
    assert newest["cachedTokens"] == 2
    # `stepCount` is what `get` will return: 1 event + 1 turn + 1 snapshot.
    detail = world.service.get({"runId": third})
    assert newest["stepCount"] == len(_steps(detail))

    next_page = world.service.list({"botId": bot_id, "limit": 2, "cursor": page["nextCursor"]})
    assert [row["runId"] for row in _runs(next_page)] == [first]
    assert next_page["nextCursor"] is None


def test_list_rejects_unknown_bots_and_foreign_cursors(world: _World) -> None:
    bot_id = _bot(world)
    other = _bot(world, name="other")
    thread_id = world.store.create_thread("bot", bot_id=bot_id).thread_id
    for created_at in (100.0, 200.0, 300.0):
        _run(world, thread_id, bot_id, created_at=created_at)
    with pytest.raises(frames.FrameError) as caught:
        world.service.list({"botId": "bot_nope"})
    assert caught.value.code == "INVALID_PARAMS"

    page = world.service.list({"botId": bot_id, "limit": 1})
    cursor = page["nextCursor"]
    assert isinstance(cursor, str)
    with pytest.raises(frames.FrameError) as caught:
        world.service.list({"botId": other, "cursor": cursor})
    assert caught.value.code == "INVALID_PARAMS"
    with pytest.raises(frames.FrameError) as caught:
        world.service.list({"botId": bot_id, "cursor": "not-a-cursor"})
    assert caught.value.code == "INVALID_PARAMS"


def test_list_pages_do_not_skip_or_repeat_when_a_new_run_lands_on_top(world: _World) -> None:
    """Keyset, not offset: a run arriving between pages must not shift the window."""
    bot_id = _bot(world)
    thread_id = world.store.create_thread("bot", bot_id=bot_id).thread_id
    oldest = _run(world, thread_id, bot_id, created_at=100.0)
    middle = _run(world, thread_id, bot_id, created_at=200.0)
    page = world.service.list({"botId": bot_id, "limit": 1})
    assert [row["runId"] for row in _runs(page)] == [middle]
    # A newer run appears while the reader is on page one.
    newest = _run(world, thread_id, bot_id, created_at=300.0)
    second = world.service.list({"botId": bot_id, "limit": 1, "cursor": page["nextCursor"]})
    assert [row["runId"] for row in _runs(second)] == [oldest]
    assert newest not in [row["runId"] for row in _runs(second)]


def test_list_defaults_to_the_page_cap_and_rejects_bad_limits(world: _World) -> None:
    bot_id = _bot(world)
    thread_id = world.store.create_thread("bot", bot_id=bot_id).thread_id
    _run(world, thread_id, bot_id, created_at=1.0)
    page = world.service.list({"botId": bot_id})
    assert len(_runs(page)) == 1
    for bad in (0, 101):
        with pytest.raises(frames.FrameError) as caught:
            world.service.list({"botId": bot_id, "limit": bad})
        assert caught.value.code == "INVALID_PARAMS"


def test_steps_payload_is_the_stored_event_payload_verbatim(world: _World) -> None:
    """No re-encoding: an event row's object is what the frame carries (unknown keys included)."""
    bot_id = _bot(world)
    thread_id = world.store.create_thread("bot", bot_id=bot_id).thread_id
    run_id = _run(world, thread_id, bot_id, created_at=1.0)
    _append(world, thread_id, run_id, "agent.custom", futureField={"deep": [1, 2]})
    steps = _steps(world.service.get({"runId": run_id}))
    assert len(steps) == 1
    step = steps[0]
    assert step["type"] == "agent.custom"
    assert step["seq"] == 1
    assert step["payload"] == {
        "type": "agent.custom",
        "run_id": run_id,
        "thread_id": thread_id,
        "futureField": {"deep": [1, 2]},
    }
