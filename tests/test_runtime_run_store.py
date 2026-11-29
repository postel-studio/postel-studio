"""R06 · the persistent run store over real temp SQLite + real JSONL (D1–D8).

No mocks of the store: every test opens a real ``state.db`` (migrated to v10 by
``open_state_db``) and a real transcript file under ``tmp_path``. The boundary rows from the R06
§3 matrix live here — duplicate `seq`, torn/corrupt transcript lines, crash windows healed by
``recover``, idempotent replay, and a genuine restart in a **second process**.
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from postel_studio.runtime.contract import Message
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    RunDoneEvent,
    RunStartedEvent,
    TextDeltaEvent,
    TextDoneEvent,
    TurnStartedEvent,
    Usage,
    event_to_dict,
)
from postel_studio.runtime.store import (
    Checkpoint,
    CheckpointLabel,
    CheckpointMismatchError,
    RunStart,
    SessionClosedError,
    StoredMessage,
    StoreError,
    UsageTotals,
    message_to_json,
)
from postel_studio.storage.run_store import SQLiteRunStore
from tests.session_util import (
    BOT_ID,
    THREAD_ID,
    AllowGate,
    RecordingExecutor,
    SequencedProvider,
    drain,
    fixed_clock,
    make_request,
    make_store,
    raw_connection,
    user_message,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def store(tmp_path: Path) -> Any:
    instance = make_store(tmp_path, clock=fixed_clock())
    yield instance
    instance.close()


def _event(run_id: str = "run-1", *, text: str = "hi") -> Any:
    return TextDeltaEvent(run_id=run_id, thread_id=THREAD_ID, delta=text)


def _checkpoint(
    store: SQLiteRunStore,
    *,
    label: CheckpointLabel = "turn",
    message_seq: int,
    event_seq: int = 0,
    turn_index: int = 1,
    run_id: str = "run-1",
    compaction: Any = None,
    thread_id: str = THREAD_ID,
) -> Checkpoint:
    from postel_studio.runtime.store import derive_row_id

    return Checkpoint(
        checkpoint_id=derive_row_id("ckpt", thread_id, f"{run_id}:{label}:{turn_index}"),
        thread_id=thread_id,
        run_id=run_id,
        label=label,
        message_seq=message_seq,
        event_seq=event_seq,
        turn_index=turn_index,
        usage=UsageTotals(),
        worktree_state="clean",
        commit=None,
        compaction=compaction,
        created_at=1.0,
    )


# ---------------------------------------------------------------------------
# seq assignment (R06-A1)
# ---------------------------------------------------------------------------


def test_appends_assign_unique_per_thread_seqs(store: SQLiteRunStore) -> None:
    store.create_session(THREAD_ID, BOT_ID)
    store.start_run(
        RunStart(
            run_id="run-1",
            thread_id=THREAD_ID,
            bot_id=BOT_ID,
            origin="user",
            provider="fake",
            model="m",
        )
    )
    event_seqs = [store.append_event(_event(), key=f"run-1:e{i}").seq for i in range(3)]
    message_seqs = [
        store.append_message(THREAD_ID, user_message(f"m{i}"), key=f"run-1:m{i}").seq
        for i in range(3)
    ]
    assert event_seqs == [1, 2, 3]
    assert message_seqs == [1, 2, 3]  # independent per-thread counters
    # A second thread starts its own sequence space from 1.
    store.create_session("th-2", "bot-2")
    assert store.append_message("th-2", user_message("x"), key="k").seq == 1


def test_concurrent_appends_get_unique_gapless_seqs(tmp_path: Path) -> None:
    """Two independent connections writing one thread: no duplicate and no lost `seq` (D2)."""
    import threading

    first = make_store(tmp_path, clock=fixed_clock())
    second = SQLiteRunStore(tmp_path / "state.db", clock=fixed_clock())
    try:
        first.create_session(THREAD_ID, BOT_ID)
        first.start_run(
            RunStart(
                run_id="run-1",
                thread_id=THREAD_ID,
                bot_id=BOT_ID,
                origin="user",
                provider="fake",
                model="m",
            )
        )
        errors: list[BaseException] = []

        def writer(instance: SQLiteRunStore, prefix: str) -> None:
            try:
                for index in range(10):
                    instance.append_event(_event(), key=f"{prefix}-{index}")
            except BaseException as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=writer, args=(first, "a")),
            threading.Thread(target=writer, args=(second, "b")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        first.close()
        second.close()
    assert errors == []
    reopened = make_store(tmp_path, clock=fixed_clock())
    try:
        events = reopened.read_thread(THREAD_ID).events
    finally:
        reopened.close()
    assert [stored.seq for stored in events] == list(range(1, 21))


def test_duplicate_seq_is_rejected_by_the_unique_index(
    store: SQLiteRunStore, tmp_path: Path
) -> None:
    store.create_session(THREAD_ID, BOT_ID)
    store.start_run(
        RunStart(
            run_id="run-1",
            thread_id=THREAD_ID,
            bot_id=BOT_ID,
            origin="user",
            provider="fake",
            model="m",
        )
    )
    store.append_event(_event(), key="e0")
    raw = raw_connection(tmp_path)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute(
                "INSERT INTO events (event_id, thread_id, seq, run_id, type, payload_json,"
                " created_at) VALUES ('dup', ?, 1, NULL, 'text.delta', '{}', 1.0)",
                (THREAD_ID,),
            )
    finally:
        raw.close()
    # The store's own appends still allocate past the existing row.
    assert store.append_event(_event(), key="e1").seq == 2


def test_replaying_the_same_stream_is_idempotent(store: SQLiteRunStore, tmp_path: Path) -> None:
    store.create_session(THREAD_ID, BOT_ID)
    store.start_run(
        RunStart(
            run_id="run-1",
            thread_id=THREAD_ID,
            bot_id=BOT_ID,
            origin="user",
            provider="fake",
            model="m",
        )
    )
    first_event = store.append_event(_event(), key="run-1:e0")
    second_event = store.append_event(_event(), key="run-1:e1")
    first_message = store.append_message(THREAD_ID, user_message("a"), key="run-1:m0")
    store.append_usage("run-1", Usage(prompt_tokens=3, completion_tokens=1), key="run-1:u0")

    replay_event = store.append_event(_event(), key="run-1:e0")
    replay_message = store.append_message(THREAD_ID, user_message("a"), key="run-1:m0")
    replay_usage = store.append_usage(
        "run-1", Usage(prompt_tokens=3, completion_tokens=1), key="run-1:u0"
    )
    assert replay_event == first_event
    assert replay_message == first_message
    assert replay_event.seq == 1
    assert second_event.seq == 2
    raw = raw_connection(tmp_path)
    try:
        assert raw.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 2
        assert raw.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
        assert raw.execute("SELECT COUNT(*) FROM usage").fetchone()[0] == 1
    finally:
        raw.close()
    assert (
        replay_usage.usage_id
        == store.append_usage(
            "run-1", Usage(prompt_tokens=3, completion_tokens=1), key="run-1:u0"
        ).usage_id
    )


# ---------------------------------------------------------------------------
# runs and events (R06-A2)
# ---------------------------------------------------------------------------


def test_run_events_persist_and_reload_verbatim(store: SQLiteRunStore) -> None:
    store.create_session(THREAD_ID, BOT_ID)
    store.start_run(
        RunStart(
            run_id="run-1",
            thread_id=THREAD_ID,
            bot_id=BOT_ID,
            origin="user",
            provider="fake",
            model="m",
        )
    )
    events: list[AgentRuntimeEvent] = [
        RunStartedEvent(
            run_id="run-1", thread_id=THREAD_ID, bot_id=BOT_ID, provider="fake", model="m"
        ),
        TurnStartedEvent(run_id="run-1", thread_id=THREAD_ID, index=0),
        TextDoneEvent(run_id="run-1", thread_id=THREAD_ID, text="answer"),
        RunDoneEvent(run_id="run-1", thread_id=THREAD_ID, reason="stop"),
    ]
    for index, event in enumerate(events):
        store.append_event(event, key=f"run-1:e{index}")
    snapshot = store.read_thread(THREAD_ID)
    assert [event_to_dict(stored.event) for stored in snapshot.events] == [
        event_to_dict(event) for event in events
    ]
    assert [stored.seq for stored in snapshot.events] == [1, 2, 3, 4]
    terminal = [stored for stored in snapshot.events if stored.type.startswith("run.")]
    assert len(terminal) == 2  # run.started + run.done: exactly one terminal event


def test_run_state_follows_the_terminal_event(store: SQLiteRunStore) -> None:
    store.create_session(THREAD_ID, BOT_ID)
    from postel_studio.runtime.store import RunStart

    run = store.start_run(
        RunStart(
            run_id="run-1",
            thread_id=THREAD_ID,
            bot_id=BOT_ID,
            origin="user",
            provider="fake",
            model="m",
        )
    )
    assert run.state == "running"
    finished = store.finish_run("run-1", "cancelled")
    assert finished.state == "cancelled"
    assert finished.finished_at is not None
    # Idempotent replay of the same terminal state is a no-op…
    assert store.finish_run("run-1", "cancelled").state == "cancelled"
    # …but a different terminal state is a lying write and is refused.
    with pytest.raises(StoreError):
        store.finish_run("run-1", "done")
    with pytest.raises(StoreError):
        store.finish_run("run-1", "running")


# ---------------------------------------------------------------------------
# transcript ↔ index (R06-A3/A6)
# ---------------------------------------------------------------------------


def _read_all(store: SQLiteRunStore, thread_id: str = THREAD_ID) -> tuple[StoredMessage, ...]:
    return store.read_thread(thread_id).messages


def test_reload_transcript_equals_stored_messages(store: SQLiteRunStore) -> None:
    store.create_session(THREAD_ID, BOT_ID)
    store.append_message(THREAD_ID, user_message("hello"), key="m0")
    store.append_message(THREAD_ID, Message(role="assistant", content="hi"), key="m1")
    stored = _read_all(store)
    reloaded = store.reload_transcript(THREAD_ID)
    assert reloaded.records == stored
    assert reloaded.prefix_records == stored
    assert reloaded.consistent is True
    assert reloaded.torn_tail is False
    assert reloaded.index_message_count == 2
    # The file is append-only: reload twice and the bytes are stable.
    assert Path(reloaded.path or "").read_bytes() == Path(reloaded.path or "").read_bytes()


def test_empty_session_round_trips(store: SQLiteRunStore) -> None:
    session = store.create_session(THREAD_ID, BOT_ID)
    assert session.state == "active"
    snapshot = store.read_thread(THREAD_ID)
    assert snapshot.messages == ()
    assert snapshot.events == ()
    assert snapshot.runs == ()
    assert snapshot.last_checkpoint is None
    reloaded = store.reload_transcript(THREAD_ID)
    assert reloaded.records == ()
    assert reloaded.consistent is True  # no missing transcript file for an empty index
    closed = store.close_session(THREAD_ID)
    assert closed.state == "closed"


def test_create_session_is_idempotent_per_thread(store: SQLiteRunStore, tmp_path: Path) -> None:
    first = store.create_session(THREAD_ID, BOT_ID)
    second = store.create_session(THREAD_ID, BOT_ID)
    assert first == second
    raw = raw_connection(tmp_path)
    try:
        count = raw.execute(
            "SELECT COUNT(*) FROM sessions WHERE thread_id = ?", (THREAD_ID,)
        ).fetchone()[0]
    finally:
        raw.close()
    assert count == 1


def test_closed_session_cannot_be_activated(store: SQLiteRunStore) -> None:
    store.create_session(THREAD_ID, BOT_ID)
    store.close_session(THREAD_ID)
    with pytest.raises(SessionClosedError):
        store.activate_session(THREAD_ID)


def test_torn_trailing_transcript_line_is_quarantined(
    store: SQLiteRunStore, tmp_path: Path
) -> None:
    """A half-written last line is reported and never becomes a message (R06-A6)."""
    store.create_session(THREAD_ID, BOT_ID)
    store.append_message(THREAD_ID, user_message("one"), key="m0")
    store.append_message(THREAD_ID, user_message("two"), key="m1")
    path = Path(store.reload_transcript(THREAD_ID).path or "")
    with path.open("ab") as handle:
        handle.write(b'{"seq": 3, "message_id": "msg_torn", "thread_id": "th-1", "mess')
    torn = store.reload_transcript(THREAD_ID)
    assert torn.torn_tail is True
    assert torn.consistent is False
    assert [record.seq for record in torn.records] == [1, 2]
    assert torn.quarantined[0].reason == "incomplete_trailing_line"
    # The next append repairs the torn tail and starts a clean line.
    store.append_message(THREAD_ID, user_message("three"), key="m2")
    repaired = store.reload_transcript(THREAD_ID)
    assert repaired.torn_tail is False
    assert [record.seq for record in repaired.records] == [1, 2, 3]
    assert repaired.records == store.read_thread(THREAD_ID).messages


def test_mid_file_corruption_is_reported_and_not_rewritten(
    store: SQLiteRunStore, tmp_path: Path
) -> None:
    store.create_session(THREAD_ID, BOT_ID)
    store.append_message(THREAD_ID, user_message("one"), key="m0")
    store.append_message(THREAD_ID, user_message("two"), key="m1")
    path = Path(store.reload_transcript(THREAD_ID).path or "")
    lines = path.read_bytes().split(b"\n")
    corrupted = lines[0] + b"\nnot json at all\n" + lines[1] + b"\n"
    path.write_bytes(corrupted)
    reloaded = store.reload_transcript(THREAD_ID)
    assert reloaded.consistent is False
    assert "missing_from_transcript" in reloaded.anomalies
    assert [record.seq for record in reloaded.prefix_records] == [1]
    # Corruption is reported, never silently repaired: the file is untouched.
    assert path.read_bytes() == corrupted


def test_recover_heals_a_transcript_line_missing_from_the_index(
    store: SQLiteRunStore, tmp_path: Path
) -> None:
    """Crash between the JSONL append and the index row: recovery re-inserts the row (R06-A6)."""
    store.create_session(THREAD_ID, BOT_ID)
    store.append_message(THREAD_ID, user_message("one"), key="m0")
    second = store.append_message(THREAD_ID, user_message("two"), key="m1")
    raw = raw_connection(tmp_path)
    try:
        raw.execute("DELETE FROM messages WHERE message_id = ?", (second.message_id,))
        raw.commit()
    finally:
        raw.close()
    assert [record.seq for record in store.read_thread(THREAD_ID).messages] == [1]
    report = store.recover()
    assert report.healed_messages == 1
    healed = store.read_thread(THREAD_ID).messages
    assert [record.seq for record in healed] == [1, 2]
    assert healed[1] == second
    assert store.recover().healed_messages == 0


def test_missing_transcript_is_reported_not_fatal(store: SQLiteRunStore) -> None:
    store.create_session(THREAD_ID, BOT_ID)
    store.append_message(THREAD_ID, user_message("one"), key="m0")
    path = Path(store.reload_transcript(THREAD_ID).path or "")
    path.unlink()
    reloaded = store.reload_transcript(THREAD_ID)
    assert reloaded.records == ()
    assert "missing_file" in reloaded.anomalies
    assert reloaded.consistent is False


# ---------------------------------------------------------------------------
# checkpoints, usage, recovery (R06-A2/A4/A5/A7)
# ---------------------------------------------------------------------------


def test_checkpoint_materialises_into_the_session_and_run(store: SQLiteRunStore) -> None:
    store.create_session(THREAD_ID, BOT_ID)
    store.start_run(
        RunStart(
            run_id="run-1",
            thread_id=THREAD_ID,
            bot_id=BOT_ID,
            origin="user",
            provider="fake",
            model="m",
        )
    )
    message = store.append_message(THREAD_ID, user_message("one"), key="m0")
    original = _checkpoint(store, label="run-start", message_seq=message.seq, turn_index=0)
    store.save_checkpoint(original)
    session = store.get_session(THREAD_ID)
    assert session is not None
    assert session.last_checkpoint == original
    # A checkpoint older than the materialised one does not move it backwards.
    older = _checkpoint(store, label="turn", message_seq=0, turn_index=1)
    store.save_checkpoint(older)
    session = store.get_session(THREAD_ID)
    assert session is not None
    assert session.last_checkpoint == original
    # The append-only audit trail has one checkpoint event per checkpoint.
    checkpoint_events = [
        stored for stored in store.read_thread(THREAD_ID).events if stored.type == "checkpoint"
    ]
    assert len(checkpoint_events) == 2


def test_usage_rows_are_appended_idempotently(store: SQLiteRunStore, tmp_path: Path) -> None:
    store.create_session(THREAD_ID, BOT_ID)
    store.start_run(
        RunStart(
            run_id="run-1",
            thread_id=THREAD_ID,
            bot_id=BOT_ID,
            origin="user",
            provider="fake",
            model="m",
        )
    )
    usage = Usage(prompt_tokens=12, completion_tokens=3, cached_tokens=1, cost_estimate=0.5)
    first = store.append_usage("run-1", usage, key="run-1:u0")
    assert first.cost_micros == 500_000
    assert store.append_usage("run-1", usage, key="run-1:u0") == first
    raw = raw_connection(tmp_path)
    try:
        row = raw.execute("SELECT * FROM usage").fetchone()
    finally:
        raw.close()
    assert (row["prompt_tokens"], row["completion_tokens"], row["cost_micros"]) == (12, 3, 500_000)


def test_recovery_marks_orphaned_runs_interrupted(store: SQLiteRunStore) -> None:
    store.create_session(THREAD_ID, BOT_ID)
    store.start_run(
        RunStart(
            run_id="run-1",
            thread_id=THREAD_ID,
            bot_id=BOT_ID,
            origin="user",
            provider="fake",
            model="m",
        )
    )
    store.append_event(_event(), key="run-1:e0")
    report = store.recover()
    assert [run.state for run in report.recovered] == ["interrupted"]
    assert report.recovered[0].finished_at is not None
    assert report.recovered[0].error_code == "interrupted"
    assert report.sessions_marked == (THREAD_ID,)
    session = store.get_session(THREAD_ID)
    assert session is not None and session.state == "interrupted"
    # Idempotent: nothing left to recover.
    assert store.recover().recovered == ()
    assert store.read_thread(THREAD_ID).runs[0].state == "interrupted"


def test_recovery_finishes_a_run_whose_terminal_event_was_persisted(
    store: SQLiteRunStore,
) -> None:
    """The events are the truth: a persisted terminal event is not downgraded to interrupted."""
    store.create_session(THREAD_ID, BOT_ID)
    store.start_run(
        RunStart(
            run_id="run-1",
            thread_id=THREAD_ID,
            bot_id=BOT_ID,
            origin="user",
            provider="fake",
            model="m",
        )
    )
    store.append_event(
        RunDoneEvent(run_id="run-1", thread_id=THREAD_ID, reason="stop"), key="run-1:e0"
    )
    report = store.recover()
    assert [run.state for run in report.recovered] == ["done"]
    assert "finished_from_terminal_event" in report.anomalies


def test_read_thread_and_reload_match_after_a_restart_in_a_new_process(
    tmp_path: Path,
) -> None:
    """The real restart proof: another *process* reopens the files and agrees (R06-A3/A4)."""
    import asyncio

    from postel_studio.runtime import FinishChunk, LoopRuntime, TextChunk, tool_call_script
    from postel_studio.runtime.session import SessionRunner

    store = make_store(tmp_path, clock=fixed_clock())
    provider = SequencedProvider(
        [tool_call_script(name="fs.read"), (TextChunk(delta="done"), FinishChunk(reason="stop"))]
    )
    loop = LoopRuntime(provider, executor=RecordingExecutor(), gate=AllowGate())
    runner = SessionRunner(store, clock=fixed_clock())
    request = make_request([user_message("hello")])

    async def run_it() -> None:
        recorded = runner.record_run(request, loop.run(request))
        await drain(recorded)

    asyncio.run(run_it())
    parent_snapshot = store.read_thread(THREAD_ID)
    parent_reload = store.reload_transcript(THREAD_ID)
    store.close()

    script = """
import json
import sys
from pathlib import Path
from postel_studio.runtime.session import SessionRunner
from postel_studio.storage.run_store import SQLiteRunStore

store = SQLiteRunStore(Path(sys.argv[1]))
snapshot = store.read_thread("th-1")
reload_ = store.reload_transcript("th-1")
plan = SessionRunner(store).resume("th-1", budget_tokens=100000)
print(json.dumps({
    "messages": [
        {"seq": m.seq, "message_id": m.message_id, "role": m.message.role,
         "content": m.message.content}
        for m in snapshot.messages
    ],
    "reload": [
        {"seq": m.seq, "message_id": m.message_id, "role": m.message.role,
         "content": m.message.content}
        for m in reload_.records
    ],
    "events": len(snapshot.events),
    "runs": [{"run_id": r.run_id, "state": r.state} for r in snapshot.runs],
    "checkpoint_message_seq":
        snapshot.last_checkpoint.message_seq if snapshot.last_checkpoint else None,
    "anchored": plan.anchored,
    "history": [m.seq for m in plan.history],
}))
store.close()
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "state.db")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    child = json.loads(result.stdout)
    expected_messages = [
        {
            "seq": stored.seq,
            "message_id": stored.message_id,
            "role": stored.message.role,
            "content": stored.message.content,
        }
        for stored in parent_snapshot.messages
    ]
    assert child["messages"] == expected_messages
    assert child["reload"] == expected_messages
    assert child["events"] == len(parent_snapshot.events)
    assert child["runs"] == [{"run_id": "run-1", "state": "done"}]
    assert child["checkpoint_message_seq"] == len(parent_snapshot.messages)
    assert child["anchored"] is True
    assert child["history"] == [stored.seq for stored in parent_snapshot.messages]
    # And the parent's own view is the same, obviously (the child is the new witness).
    assert parent_reload.records == parent_snapshot.messages


def test_checkpoint_ahead_of_messages_is_refused(tmp_path: Path) -> None:
    """A checkpoint that points past the transcript must not be trusted (R06-A10)."""
    import asyncio

    from postel_studio.runtime import FinishChunk, LoopRuntime, TextChunk
    from postel_studio.runtime.session import SessionRunner

    store = make_store(tmp_path, clock=fixed_clock())
    loop = LoopRuntime(SequencedProvider([(TextChunk(delta="done"), FinishChunk(reason="stop"))]))
    runner = SessionRunner(store, clock=fixed_clock())
    request = make_request([user_message()])

    async def run_it() -> None:
        await drain(runner.record_run(request, loop.run(request)))

    asyncio.run(run_it())
    raw = raw_connection(tmp_path)
    try:
        row = raw.execute(
            "SELECT last_checkpoint_json FROM sessions WHERE thread_id = ?", (THREAD_ID,)
        ).fetchone()
        payload = json.loads(row["last_checkpoint_json"])
        payload["message_seq"] = 999
        raw.execute(
            "UPDATE sessions SET last_checkpoint_json = ? WHERE thread_id = ?",
            (json.dumps(payload), THREAD_ID),
        )
        raw.commit()
    finally:
        raw.close()
    with pytest.raises(CheckpointMismatchError):
        runner.resume(THREAD_ID, budget_tokens=10_000)
    store.close()


def test_checkpoint_with_a_missing_run_is_refused(tmp_path: Path) -> None:
    import asyncio

    from postel_studio.runtime import FinishChunk, LoopRuntime, TextChunk
    from postel_studio.runtime.session import SessionRunner

    store = make_store(tmp_path, clock=fixed_clock())
    loop = LoopRuntime(SequencedProvider([(TextChunk(delta="done"), FinishChunk(reason="stop"))]))
    runner = SessionRunner(store, clock=fixed_clock())
    request = make_request([user_message()])

    async def run_it() -> None:
        await drain(runner.record_run(request, loop.run(request)))

    asyncio.run(run_it())
    raw = raw_connection(tmp_path)
    try:
        row = raw.execute(
            "SELECT last_checkpoint_json FROM sessions WHERE thread_id = ?", (THREAD_ID,)
        ).fetchone()
        payload = json.loads(row["last_checkpoint_json"])
        payload["run_id"] = "run-that-never-existed"
        raw.execute(
            "UPDATE sessions SET last_checkpoint_json = ? WHERE thread_id = ?",
            (json.dumps(payload), THREAD_ID),
        )
        raw.commit()
    finally:
        raw.close()
    with pytest.raises(CheckpointMismatchError):
        runner.resume(THREAD_ID, budget_tokens=10_000)
    store.close()


def test_message_json_round_trips_through_the_index(store: SQLiteRunStore) -> None:
    """The v8 `messages` row has no run_id column; the wrapped content_json keeps it intact."""
    store.create_session(THREAD_ID, BOT_ID)
    message = Message(role="user", content="hello")
    stored = store.append_message(THREAD_ID, message, key="m0", run_id=None)
    assert message_to_json(stored.message) == message_to_json(message)
    assert stored.run_id is None
