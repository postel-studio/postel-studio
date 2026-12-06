"""U21b · the JSONL export frame: shape, cap, window, decisions (issue #145).

The contract is ``docs/design/issues/U21b-trajectory-ui.md`` §4/§5; field names below are
transcribed from it, not imported from the implementation. Everything runs over a **real** SQLite
file (``ProtocolStore`` + ``TrajectoryService``): the export reads rows, so a fake store would let
the interesting failures (capping, the snapshot decode, the `approvals` join) hide.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest

from postel_studio.api import frames, trajectory_rpc
from postel_studio.api.protocol_store import ProtocolStore
from postel_studio.api.trajectory_rpc import TrajectoryService
from postel_studio.domain.trajectory import build_run_snapshot, encode_run_snapshot
from postel_studio.storage.db import SCHEMA_VERSION, BotStore

#: The two synthesised kinds (U21a §4.2). Everything else in a step list is a persisted event.
SYNTHETIC_KINDS = frozenset({"model.request", "model.response"})


# ---------------------------------------------------------------------------
# Fixture: one Bot, one state root, real frames
# ---------------------------------------------------------------------------


def _snapshot() -> dict[str, object]:
    return build_run_snapshot(
        system_prompt="You are builder, a Postel Studio Bot.\n\ncharter",
        history_count=3,
        history_chars=1180,
        tools=[("fs.read", 120), ("git.status", 40)],
        provider="openai_chat",
        protocol="openai_chat",
        model="gpt-4o",
        base_url="https://api.example.com/v1",
        reasoning_effort="high",
        max_turns=50,
        max_tokens=100_000,
        max_wall_seconds=600.0,
        max_tool_output_bytes=1_048_576,
        approval_mode="ask",
        approval_rules=({"tool": "exec.run", "effect": "require_approval"},),
        workspace_path="/home/u/.postel/bots/builder",
        workspace_branch="memory",
        workspace_worktree_id=None,
        bot_id="bot_01J8Z3K4M5N6P7Q8R9S0T1V2W3",
        bot_name="builder",
        bot_role="worker",
        bot_permission="L1",
        created_at=1_767_000_000.123,
    )


class _World:
    def __init__(self, path: Path) -> None:
        self.path = path
        #: The default Bot of **this** world, created on first use. It lives on the instance on
        #: purpose: a module-level cache keyed by `id(world)` hands a dead object's id to the next
        #: test after CPython reuses it, and the export then asks for a Bot this store never had.
        self.default_bot = ""
        self.store = ProtocolStore(path)
        self.bots = BotStore()
        self.service = TrajectoryService(self.store, self.bots)

    def close(self) -> None:
        self.store.close()
        self.bots.close()


@pytest.fixture
def world(state_home: Path) -> Iterator[_World]:
    state_home.mkdir(parents=True, exist_ok=True)
    instance = _World(state_home / "state.db")
    yield instance
    instance.close()


def _bot(world: _World, name: str = "builder") -> str:
    return world.bots.create(name).bot_id


def _run(world: _World, thread_id: str, bot_id: str, *, created_at: float) -> str:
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


def _seed(world: _World, *, created_at: float, answer: str = "hello world") -> tuple[str, str, str]:
    """One complete run: snapshot, thinking, answer, a tool, an ask, usage. Returns ids."""
    bot_id = _bot_if_missing(world)
    thread_id = world.store.create_thread("bot", bot_id=bot_id).thread_id
    run_id = _run(world, thread_id, bot_id, created_at=created_at)
    world.store.record_run_input(run_id, encode_run_snapshot(_snapshot()))
    _append(
        world,
        thread_id,
        run_id,
        "run.started",
        bot_id=bot_id,
        provider="openai_chat",
        model="gpt-4o",
    )
    _append(world, thread_id, run_id, "turn.started", index=0)
    _append(world, thread_id, run_id, "thinking.delta", delta="先看仓库")
    _append(world, thread_id, run_id, "text.delta", delta=answer[:5])
    _append(world, thread_id, run_id, "text.delta", delta=answer[5:])
    _append(
        world,
        thread_id,
        run_id,
        "tool.started",
        call_id="call_1",
        name="fs.read",
        input={"path": "README.md"},
        state="running",
    )
    _append(
        world,
        thread_id,
        run_id,
        "tool.done",
        call_id="call_1",
        name="fs.read",
        state="ok",
        output="line one\nline two",
        result={"ok": True},
    )
    _append(
        world,
        thread_id,
        run_id,
        "ask",
        call_id="call_2",
        question="允许运行 exec.run 吗？",
        tool="exec.run",
        risk="high",
        approval_id="apr_1",
    )
    _append(
        world,
        thread_id,
        run_id,
        "turn.done",
        index=0,
        finish_reason="stop",
        usage={"prompt_tokens": 120, "completion_tokens": 45, "cached_tokens": 0},
    )
    _append(
        world, thread_id, run_id, "usage", prompt_tokens=120, completion_tokens=45, cached_tokens=0
    )
    world.store.add_usage(run_id, prompt_tokens=120, completion_tokens=45, cached_tokens=0)
    return bot_id, thread_id, run_id


def _bot_if_missing(world: _World) -> str:
    if not world.default_bot:
        world.default_bot = _bot(world)
    return world.default_bot


def _lines(payload: dict[str, object]) -> list[dict[str, object]]:
    text = cast("str", payload["jsonl"])
    return [cast("dict[str, object]", json.loads(line)) for line in text.rstrip("\n").split("\n")]


# ---------------------------------------------------------------------------
# 1 · the shape of the export (spec §5.1)
# ---------------------------------------------------------------------------


def test_export_is_a_header_then_one_line_per_run_and_one_line_per_step(world: _World) -> None:
    bot_id, _thread_id, run_id = _seed(world, created_at=100.0)
    payload = world.service.export({"botId": bot_id})

    # Exactly the five documented fields; no file path, no second store.
    assert set(payload) == {"jsonl", "runs", "bytes", "truncated", "omitted"}
    text = cast("str", payload["jsonl"])
    assert text.endswith("\n")
    assert cast("int", payload["bytes"]) == len(text.encode("utf-8"))
    assert payload["runs"] == 1
    assert payload["truncated"] is False
    assert payload["omitted"] == {"runs": 0, "steps": 0}

    rows = _lines(payload)
    # Every line is a JSON object with a `kind`; nothing else is smuggled in.
    assert all(isinstance(row, dict) and "kind" in row for row in rows)
    assert [row["kind"] for row in rows[:2]] == ["header", "run"]

    header = rows[0]
    assert header["schema"] == trajectory_rpc.EXPORT_SCHEMA
    assert header["dbSchema"] == SCHEMA_VERSION
    assert header["botId"] == bot_id
    assert header["botName"] == "builder"
    assert header["from"] is None and header["to"] is None
    assert header["runs"] == 1
    # The header carries global facts only — a per-run snapshot lives on its `run` line (§6).
    assert "system_prompt" not in header

    run_line = rows[1]
    assert run_line["runId"] == run_id
    assert run_line["botId"] == bot_id
    assert run_line["threadKind"] == "bot"
    assert run_line["input"] == _snapshot()  # the snapshot is the reason the export exists
    first_detail = world.service.get({"runId": run_id})
    assert run_line["stepCount"] == len(cast("list[object]", first_detail["steps"]))
    assert run_line["usage"] == {
        "promptTokens": 120,
        "completionTokens": 45,
        "cachedTokens": 0,
    }

    steps = [row for row in rows if row["kind"] == "step"]
    detail = world.service.get({"runId": run_id})
    detail_steps = cast("list[dict[str, object]]", detail["steps"])
    # Same order and same kinds as `trajectory.get`: the export is not a second projection.
    assert [row["type"] for row in steps] == [step["type"] for step in detail_steps]
    assert all(row["runId"] == run_id for row in steps)
    # Persisted steps keep their `seq`; the synthetic ones have `null` and say `synthetic: true`.
    for row in steps:
        assert (row["seq"] is None) == (row["type"] in SYNTHETIC_KINDS)
        assert ("synthetic" in row) == (row["type"] in SYNTHETIC_KINDS)
        assert row["at"] is not None
        assert isinstance(row["payload"], dict)
    # `thinking.delta` reaches the file with its reasoning intact (spec §0).
    thinking = next(row for row in rows if row.get("type") == "thinking.delta")
    assert cast("dict[str, object]", thinking["payload"])["delta"] == "先看仓库"
    # No `truncated` line when nothing was cut.
    assert not any(row["kind"] == "truncated" for row in rows)


def test_export_positions_from_a_description_of_the_run(world: _World) -> None:
    """The three things a reader asks: what did it see, what did it think, what did it do."""
    bot_id, _thread_id, run_id = _seed(world, created_at=100.0)
    rows = _lines(world.service.export({"botId": bot_id}))
    steps = [row for row in rows if row["kind"] == "step"]
    by_type = {str(row["type"]): row for row in steps}
    request_payload = cast("dict[str, object]", by_type["model.request"]["payload"])
    assert request_payload == {
        "provider": "openai_chat",
        "model": "gpt-4o",
        "toolCount": 2,
        "historyCount": 3,
    }
    assert "thinking.delta" in by_type
    assert "tool.done" in by_type
    assert by_type["tool.done"]["payload"]["state"] == "ok"  # type: ignore[index]
    # Unknown kinds are never invented, and the run's own id is on every step line.
    assert all(row["runId"] == run_id for row in steps)


# ---------------------------------------------------------------------------
# 2 · the cap: 5 MiB, honest about the cut (spec §5.3)
# ---------------------------------------------------------------------------


def test_the_export_never_exceeds_the_cap_and_says_what_it_left_out(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(trajectory_rpc, "EXPORT_MAX_BYTES", 16_384)
    bot_id, thread_id, run_id = _seed(world, created_at=100.0)
    # Enough steps that the cap must bite inside this one run.
    for index in range(60):
        _append(world, thread_id, run_id, "thinking.delta", delta="推理" * 20 + str(index))
    payload = world.service.export({"botId": bot_id})

    assert payload["truncated"] is True
    text = cast("str", payload["jsonl"])
    assert cast("int", payload["bytes"]) == len(text.encode("utf-8"))
    assert cast("int", payload["bytes"]) <= 16_384  # the cap includes the marker line

    rows = _lines(payload)
    # Every line still parses: the cap cuts on a line boundary, never mid-JSON.
    assert rows[0]["kind"] == "header"
    assert any(row["kind"] == "run" for row in rows)
    assert rows[-1]["kind"] == "truncated"
    omitted = cast("dict[str, object]", rows[-1]["omitted"])
    bytes_omitted = cast("int", omitted["steps"])
    assert bytes_omitted > 0
    # The count in the text and the count in the response are the same number.
    assert payload["omitted"] == {"runs": 0, "steps": bytes_omitted}
    # …and it is *true*: written steps + omitted steps == every step of the fetched run.
    written = sum(1 for row in rows if row["kind"] == "step")
    total = len(cast("list[object]", world.service.get({"runId": run_id})["steps"]))
    assert written + bytes_omitted == total
    assert rows[-1]["runs"] == payload["runs"]
    assert rows[-1]["steps"] == written


def test_an_unbounded_export_is_the_same_prefix_plus_more(world: _World) -> None:
    """Truncation is a prefix cut, not a different document."""
    bot_id, _thread_id, _run_id = _seed(world, created_at=100.0)
    full = _lines(world.service.export({"botId": bot_id}))

    limit = 1
    page = world.service.export({"botId": bot_id, "limit": limit})
    assert page["truncated"] is False  # one run, one page, nothing left out
    assert page["runs"] == 1
    # Every line except the header's `exportedAt` (the one field that must differ) is identical.
    assert _lines(page)[1:] == full[1:]


def test_more_runs_than_the_limit_is_truncated_with_an_unknown_count(world: _World) -> None:
    """`limit` cut → `omitted.runs` is `null` ("there are more, not counted"), never a fake 0."""
    for created_at in (100.0, 200.0, 300.0):
        _seed(world, created_at=created_at)
    bot_id = _bot_if_missing(world)
    payload = world.service.export({"botId": bot_id, "limit": 1})
    assert payload["truncated"] is True
    assert payload["runs"] == 1
    omitted = cast("dict[str, object]", payload["omitted"])
    assert omitted["runs"] is None
    assert omitted["steps"] == 0  # the one fetched run fits entirely
    rows = _lines(payload)
    assert rows[-1]["kind"] == "truncated"
    assert cast("dict[str, object]", rows[-1]["omitted"])["runs"] is None


# ---------------------------------------------------------------------------
# 3 · the window and the refusals (spec §5.2)
# ---------------------------------------------------------------------------


def test_the_time_window_is_closed_on_both_ends(world: _World) -> None:
    ids = {}
    for created_at in (100.0, 200.0, 300.0):
        ids[created_at] = _seed(world, created_at=created_at)[2]
    bot_id = _bot_if_missing(world)

    def exported(**params: object) -> list[str]:
        payload = world.service.export({"botId": bot_id, **params})
        return [cast("str", row["runId"]) for row in _lines(payload) if row["kind"] == "run"]

    assert exported() == [ids[300.0], ids[200.0], ids[100.0]]  # newest first
    assert exported(**{"from": 200.0}) == [ids[300.0], ids[200.0]]
    assert exported(**{"to": 200.0}) == [ids[200.0], ids[100.0]]
    assert exported(**{"from": 200.0, "to": 200.0}) == [ids[200.0]]  # inclusive both ends
    assert exported(**{"from": 201.0, "to": 299.0}) == []
    # An empty window is an honest empty document: header, no runs, no truncation.
    empty = world.service.export({"botId": bot_id, **{"from": 201.0, "to": 299.0}})
    assert empty["runs"] == 0
    assert empty["truncated"] is False
    assert [row["kind"] for row in _lines(empty)] == ["header"]
    assert _lines(empty)[0]["from"] == 201.0


def test_the_window_refuses_impossible_and_non_numeric_bounds(world: _World) -> None:
    bot_id, _thread_id, _run_id = _seed(world, created_at=100.0)
    for params in (
        {"from": 300.0, "to": 200.0},  # inverted
        {"from": "yesterday"},
        {"from": True},  # a bool is not a time
        {"to": float("inf")},
        {"limit": 0},
        {"limit": 101},
        {"limit": "10"},
    ):
        with pytest.raises(frames.FrameError) as caught:
            world.service.export({"botId": bot_id, **params})
        assert caught.value.code == "INVALID_PARAMS", params
    with pytest.raises(frames.FrameError) as caught:
        world.service.export({"botId": "bot_nope"})
    assert caught.value.code == "INVALID_PARAMS"


def test_export_writes_nothing_to_disk(world: _World, state_home: Path) -> None:
    """The rejected alternative (a file under the state root) is rejected by not doing it."""
    bot_id, _thread_id, _run_id = _seed(world, created_at=100.0)
    before = sorted((path.name, path.stat().st_size) for path in state_home.rglob("*"))
    payload = world.service.export({"botId": bot_id})
    after = sorted((path.name, path.stat().st_size) for path in state_home.rglob("*"))
    assert after == before  # the answer is the text; no export directory appears
    assert cast("str", payload["jsonl"])


# ---------------------------------------------------------------------------
# 4 · the decision on an `ask` step (spec §4)
# ---------------------------------------------------------------------------


def test_the_ask_step_carries_the_recorded_decision(world: _World) -> None:
    bot_id, _thread_id, run_id = _seed(world, created_at=100.0)
    world.store.insert_approval(run_id, call_id="call_2", mode="ask", approval_id="apr_1")
    undecided = world.service.get({"runId": run_id})
    ask = next(
        step
        for step in cast("list[dict[str, object]]", undecided["steps"])
        if step["type"] == "ask"
    )
    assert ask["approval"] == {
        "approvalId": "apr_1",
        "decision": None,
        "decidedAt": None,
        "decidedBy": None,
    }

    assert world.store.decide_approval(
        "apr_1", decision="allow", decided_at=1767000001.2, decided_by="user"
    )
    decided = world.service.get({"runId": run_id})
    ask = next(
        step for step in cast("list[dict[str, object]]", decided["steps"]) if step["type"] == "ask"
    )
    assert ask["approval"] == {
        "approvalId": "apr_1",
        "decision": "allow",
        "decidedAt": 1767000001.2,
        "decidedBy": "user",
    }
    # The payload is still the event's own JSON — the decision is a sibling key, not a rewrite.
    assert cast("dict[str, object]", ask["payload"])["question"] == "允许运行 exec.run 吗？"
    # …and the export carries it too.
    rows = _lines(world.service.export({"botId": bot_id}))
    ask_row = next(row for row in rows if row.get("type") == "ask")
    assert cast("dict[str, object]", ask_row["approval"])["decision"] == "allow"


def test_an_ask_without_an_approval_id_gets_no_decision_key(world: _World) -> None:
    """An R05-era `ask` has no `approval_id`: no fabricated `approval`, no guessed decision."""
    bot_id = _bot(world)
    thread_id = world.store.create_thread("bot", bot_id=bot_id).thread_id
    run_id = _run(world, thread_id, bot_id, created_at=100.0)
    _append(
        world,
        thread_id,
        run_id,
        "ask",
        call_id="call_9",
        question="继续吗？",
        tool="exec.run",
        risk="low",
    )
    steps = cast("list[dict[str, object]]", world.service.get({"runId": run_id})["steps"])
    ask = next(step for step in steps if step["type"] == "ask")
    assert "approval" not in ask


# ---------------------------------------------------------------------------
# 5 · steps the page does not know about still reach both frames
# ---------------------------------------------------------------------------


def test_an_unregistered_event_kind_is_exported_verbatim(world: _World) -> None:
    bot_id = _bot(world)
    thread_id = world.store.create_thread("bot", bot_id=bot_id).thread_id
    run_id = _run(world, thread_id, bot_id, created_at=100.0)
    _append(world, thread_id, run_id, "future.kind", note="a kind this version never learned")
    detail = world.service.get({"runId": run_id})
    kinds = [step["type"] for step in cast("list[dict[str, object]]", detail["steps"])]
    assert "future.kind" in kinds  # the frame does not drop what it does not understand
    rows = _lines(world.service.export({"botId": bot_id}))
    unknown = next(row for row in rows if row.get("type") == "future.kind")
    assert cast("dict[str, object]", unknown["payload"])["note"] == (
        "a kind this version never learned"
    )


# ---------------------------------------------------------------------------
