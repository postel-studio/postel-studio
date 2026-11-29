"""R06 · the transcript codec and the event→message projection (pure).

The store tests prove the on-disk round trip; these tests pin the *format* and the tolerance rules
that make "reload equals stored messages" true even after a torn write, plus the projection that
mirrors the loop's own history construction (R06 D4/D5).
"""

from __future__ import annotations

import json

import pytest

from postel_studio.runtime.contract import Message
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    RunDoneEvent,
    RunStartedEvent,
    TextDeltaEvent,
    TextDoneEvent,
    ToolDoneEvent,
    ToolStartedEvent,
    TurnDoneEvent,
    TurnStartedEvent,
)
from postel_studio.runtime.transcript import (
    ANOMALY_SEQ_GAP,
    QUARANTINE_INCOMPLETE,
    QUARANTINE_INVALID_JSON,
    QUARANTINE_INVALID_SHAPE,
    MessageProjector,
    decode_bytes,
    decode_line,
    encode_record,
    record_from_payload,
)
from tests.session_util import stored_message

THREAD = "th-1"


def test_jsonl_line_format_is_frozen() -> None:
    """The transcript line has a fixed shape; a silent format change would break reloads."""
    record = stored_message(
        3,
        "assistant",
        "did it",
        message_id="msg_abc",
        tool_calls=(("call_1", "fs.read", '{"path":"a"}'),),
    )
    line = encode_record(record)
    assert line.endswith(b"\n")
    assert line.count(b"\n") == 1
    payload = json.loads(line)
    assert payload == {
        "seq": 3,
        "message_id": "msg_abc",
        "thread_id": "th-1",
        "run_id": "run-1",
        "created_at": 1.0,
        "message": {
            "role": "assistant",
            "content": "did it",
            "tool_call_id": None,
            "name": None,
            "tool_calls": [{"id": "call_1", "name": "fs.read", "arguments": '{"path":"a"}'}],
        },
    }
    # Deterministic bytes: the same record encodes identically twice (sort_keys).
    assert encode_record(record) == line


def test_round_trip_preserves_the_message_shape() -> None:
    record = stored_message(
        2,
        "tool",
        '{"state":"ok","result":null}',
        name="fs.read",
        tool_call_id="call_1",
    )
    decoded = decode_line(encode_record(record).rstrip(b"\n"), thread_id=THREAD)
    assert not hasattr(decoded, "reason")
    assert decoded == record


def test_a_torn_trailing_fragment_is_quarantined_and_the_prefix_is_valid() -> None:
    """A half-written last line is a crash artefact, not a message (R06-A6)."""
    first = encode_record(stored_message(1, "user", "hello"))
    data = first + b'{"seq": 2, "message_id": "msg_2", "thr'
    read = decode_bytes(data, thread_id=THREAD)
    assert read.torn_tail is True
    assert [record.seq for record in read.records] == [1]
    assert [record.seq for record in read.prefix_records] == [1]
    assert read.quarantined[0].reason == QUARANTINE_INCOMPLETE
    assert read.quarantined[0].line_number == 2
    assert read.complete_prefix_bytes == len(data) - len(b'{"seq": 2, "message_id": "msg_2", "thr')


def test_empty_file_is_an_empty_consistent_read() -> None:
    read = decode_bytes(b"", thread_id=THREAD)
    assert read.records == ()
    assert read.torn_tail is False
    assert read.quarantined == ()


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        (b"not json\n", QUARANTINE_INVALID_JSON),
        (b'{"seq": "one"}\n', QUARANTINE_INVALID_SHAPE),
        (b'{"seq": 1, "message": {"role": "wizard", "content": "x"}}\n', QUARANTINE_INVALID_SHAPE),
    ],
)
def test_undecodable_complete_lines_are_quarantined_with_a_token(line: bytes, reason: str) -> None:
    read = decode_bytes(line, thread_id=THREAD)
    assert read.records == ()
    assert read.quarantined[0].reason == reason
    assert read.quarantined[0].text_length == len(line.rstrip(b"\n"))


def test_unknown_message_fields_are_ignored_additively() -> None:
    """Events/messages are additive-only: an extra field must not corrupt the read path."""
    payload = json.loads(encode_record(stored_message(1, "user", "hi")))
    payload["future_column"] = {"anything": True}
    payload["message"]["future_field"] = 42
    record = record_from_payload(payload, thread_id=THREAD)
    assert record is not None
    assert record.message.content == "hi"


def test_a_gapped_seq_is_reported_but_the_records_are_kept() -> None:
    data = encode_record(stored_message(1, "user", "a")) + encode_record(
        stored_message(3, "assistant", "b")
    )
    read = decode_bytes(data, thread_id=THREAD)
    assert [record.seq for record in read.records] == [1, 3]
    assert ANOMALY_SEQ_GAP in read.anomalies


def test_a_line_from_another_thread_is_quarantined() -> None:
    record = stored_message(1, "user", "hi", thread_id="other-thread")
    read = decode_bytes(encode_record(record), thread_id=THREAD)
    assert read.records == ()
    assert read.quarantined[0].reason == QUARANTINE_INVALID_SHAPE


# ---------------------------------------------------------------------------
# Event → message projection (D5)
# ---------------------------------------------------------------------------


def _round_events(*, run_id: str = "run-1") -> list[AgentRuntimeEvent]:
    """The loop's event order for one tool round followed by a plain stop round."""
    return [
        RunStartedEvent(
            run_id=run_id, thread_id=THREAD, bot_id="bot-1", provider="fake", model="m"
        ),
        TurnStartedEvent(run_id=run_id, thread_id=THREAD, index=0),
        TextDeltaEvent(run_id=run_id, thread_id=THREAD, delta="let me look"),
        TextDoneEvent(run_id=run_id, thread_id=THREAD, text="let me look"),
        TurnDoneEvent(
            run_id=run_id, thread_id=THREAD, index=0, finish_reason="tool_calls", usage=None
        ),
        ToolStartedEvent(
            run_id=run_id, thread_id=THREAD, call_id="call_1", name="fs.read", input={"path": "a"}
        ),
        ToolDoneEvent(
            run_id=run_id,
            thread_id=THREAD,
            call_id="call_1",
            name="fs.read",
            state="ok",
            result={"content": "file body"},
        ),
        TurnStartedEvent(run_id=run_id, thread_id=THREAD, index=1),
        TextDoneEvent(run_id=run_id, thread_id=THREAD, text="the file says X"),
        TurnDoneEvent(run_id=run_id, thread_id=THREAD, index=1, finish_reason="stop", usage=None),
        RunDoneEvent(run_id=run_id, thread_id=THREAD, reason="stop"),
    ]


def test_projector_mirrors_the_loop_history() -> None:
    projector = MessageProjector()
    projected: list[Message] = []
    for event in _round_events():
        projected.extend(pending.message for pending in projector.feed(event))
    assert [message.role for message in projected] == ["assistant", "tool", "assistant"]
    assistant = projected[0]
    assert assistant.content == "let me look"
    assert [call.id for call in assistant.tool_calls] == ["call_1"]
    assert [call.name for call in assistant.tool_calls] == ["fs.read"]
    assert json.loads(assistant.tool_calls[0].arguments) == {"path": "a"}
    tool = projected[1]
    assert tool.tool_call_id == "call_1"
    assert tool.name == "fs.read"
    assert tool.content == '{"result":{"content":"file body"},"state":"ok"}'
    assert json.loads(tool.content) == {"state": "ok", "result": {"content": "file body"}}
    assert projected[2].content == "the file says X"


def test_torn_tool_call_is_never_projected_as_a_partial_result() -> None:
    """`tool.started` without `tool.done` is evidence in `events`, never a tool message (R06-A5)."""
    projector = MessageProjector()
    events: list[AgentRuntimeEvent] = [
        TurnStartedEvent(run_id="run-1", thread_id=THREAD, index=0),
        TextDoneEvent(run_id="run-1", thread_id=THREAD, text="working"),
        TurnDoneEvent(
            run_id="run-1", thread_id=THREAD, index=0, finish_reason="tool_calls", usage=None
        ),
        ToolStartedEvent(
            run_id="run-1", thread_id=THREAD, call_id="call_1", name="fs.read", input={}
        ),
        RunDoneEvent(run_id="run-1", thread_id=THREAD, reason="stop"),
    ]
    projected: list[Message] = []
    for event in events:
        projected.extend(pending.message for pending in projector.feed(event))
    assert [message.role for message in projected] == ["assistant"]
    assert projected[0].tool_calls == ()
    assert all(message.role != "tool" for message in projected)


def test_flush_after_a_clean_round_is_empty() -> None:
    projector = MessageProjector()
    projector.feed(TextDoneEvent(run_id="run-1", thread_id=THREAD, text="done"))
    first = projector.flush()
    assert [pending.message.content for pending in first] == ["done"]
    assert projector.flush() == ()
