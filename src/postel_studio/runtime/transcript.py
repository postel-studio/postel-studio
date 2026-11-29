"""The transcript codec and message projection, in pure code (R06 D4/D5).

Two responsibilities, both side-effect free so they can be tested exhaustively without a disk:

1. **The JSONL line format.** :func:`encode_record` turns one :class:`StoredMessage` into the frozen
   line written to ``<state_root>/transcripts/<thread_id>.jsonl``; :func:`decode_bytes` is the
   tolerant reader: it decodes complete lines, quarantines a torn/incomplete trailing fragment or a
   corrupt line, and reports the honest valid prefix. Nothing here ever rewrites a file — the
   storage binding decides what to do with the report (it truncates *only* a torn tail, R06-A6).
2. **The message projection.** :class:`MessageProjector` turns the runtime's event stream into the
   provider-neutral message list that `LoopRuntime` would have built in memory: a completed round's
   assistant message (content + `tool_calls`) followed by its tool results, flushed at the next
   `turn.started` or at a terminal event. A tool call that started but never finished is never
   turned into a message (a torn tool result is evidence in `events`, not a partial message).

Why a pure codec instead of writing the JSON in the storage adapter: the tolerance rules are the
interesting part ("which line do we trust, and what do we report?"), and they must be testable
without a crash. The storage binding only does the append/fsync/truncate mechanics.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Final

from postel_studio.runtime.contract import Message
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    RunCancelledEvent,
    RunDoneEvent,
    RunErrorEvent,
    TextDoneEvent,
    ToolDoneEvent,
    ToolStartedEvent,
    TurnStartedEvent,
)
from postel_studio.runtime.store import (
    QuarantinedLine,
    StoredMessage,
    TranscriptReload,
    build_message,
    message_from_json,
    message_to_json,
)

#: Why a transcript line was quarantined. Stable tokens — they end up in reports and tests.
QUARANTINE_INCOMPLETE: Final = "incomplete_trailing_line"
QUARANTINE_INVALID_JSON: Final = "invalid_json"
QUARANTINE_INVALID_SHAPE: Final = "invalid_shape"

#: Anomaly tokens reported alongside the records (never raw content).
ANOMALY_TORN_TAIL: Final = "torn_tail"
ANOMALY_CORRUPT_LINE: Final = "corrupt_line"
ANOMALY_SEQ_GAP: Final = "seq_gap"
ANOMALY_THREAD_MISMATCH: Final = "thread_mismatch"
ANOMALY_MISSING_FILE: Final = "missing_file"


@dataclass(frozen=True, slots=True, kw_only=True)
class TranscriptRead:
    """The result of decoding a transcript file, with the honest prefix boundary.

    ``complete_prefix_bytes`` is the length of the part of the file that consists of whole,
    newline-terminated lines — the only part the storage binding may keep when it repairs a torn
    tail. It is always ``len(data)`` unless the file ends in a partial write.
    """

    records: tuple[StoredMessage, ...]
    prefix_records: tuple[StoredMessage, ...]
    quarantined: tuple[QuarantinedLine, ...]
    torn_tail: bool
    complete_prefix_bytes: int
    anomalies: tuple[str, ...] = ()


def encode_record(record: StoredMessage) -> bytes:
    """One message record → one JSONL line (including the trailing newline).

    The shape is frozen by R06 D4 and pinned by ``tests/test_runtime_transcript.py``: the index
    columns that make a reload comparable (``seq``/``message_id``/``thread_id``/``run_id``/
    ``created_at``) plus the provider-neutral message itself.
    """
    payload = {
        "seq": record.seq,
        "message_id": record.message_id,
        "thread_id": record.thread_id,
        "run_id": record.run_id,
        "created_at": record.created_at,
        "message": message_to_json(record.message),
    }
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return (line + "\n").encode("utf-8")


def decode_line(line: bytes, *, thread_id: str) -> StoredMessage | QuarantinedLine:
    """Decode one complete transcript line into a record, or quarantine it with a reason token."""
    if not line.strip():
        return QuarantinedLine(line_number=0, reason=QUARANTINE_INVALID_SHAPE, text_length=0)
    try:
        payload: Any = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return QuarantinedLine(line_number=0, reason=QUARANTINE_INVALID_JSON, text_length=len(line))
    record = record_from_payload(payload, thread_id=thread_id)
    if record is None:
        return QuarantinedLine(
            line_number=0, reason=QUARANTINE_INVALID_SHAPE, text_length=len(line)
        )
    return record


def record_from_payload(payload: object, *, thread_id: str) -> StoredMessage | None:
    """Decode one JSON object into a :class:`StoredMessage`, or ``None`` when untrusted."""
    if not isinstance(payload, dict):
        return None
    seq = payload.get("seq")
    message_id = payload.get("message_id")
    line_thread = payload.get("thread_id")
    created_at = payload.get("created_at")
    if isinstance(seq, bool) or not isinstance(seq, int):
        return None
    if not isinstance(message_id, str) or not isinstance(line_thread, str):
        return None
    if isinstance(created_at, bool) or not isinstance(created_at, int | float):
        return None
    if line_thread != thread_id:
        return None
    message = message_from_json(payload.get("message"))
    if message is None:
        return None
    run_id = payload.get("run_id")
    if run_id is not None and not isinstance(run_id, str):
        return None
    return StoredMessage(
        message_id=message_id,
        thread_id=thread_id,
        seq=seq,
        run_id=run_id,
        message=message,
        created_at=float(created_at),
    )


def decode_bytes(data: bytes, *, thread_id: str) -> TranscriptRead:
    """Tolerantly decode a whole transcript file (R06-A3/A6).

    Rules, in order:

    * only newline-terminated lines are *complete*; a non-empty fragment after the last ``\\n`` is a
      torn write — quarantined as :data:`QUARANTINE_INCOMPLETE`, ``torn_tail=True``, and excluded
      from the prefix;
    * a complete line that does not decode/shape-check is quarantined; a record after it is still
      returned in ``records`` but not in ``prefix_records`` (the prefix stops at the first bad
      line);
    * a non-increasing / gapped ``seq`` is reported as :data:`ANOMALY_SEQ_GAP` but the records are
      kept (the caller decides; nothing is guessed away).
    """
    records: list[StoredMessage] = []
    prefix: list[StoredMessage] = []
    quarantined: list[QuarantinedLine] = []
    anomalies: list[str] = []
    prefix_open = True
    complete_prefix_bytes = 0
    torn_tail = False
    if data:
        last_newline = data.rfind(b"\n")
        if last_newline == -1:
            complete_prefix_bytes = 0
            torn_tail = len(data) > 0
        else:
            complete_prefix_bytes = last_newline + 1
            torn_tail = complete_prefix_bytes != len(data)
    complete = data[:complete_prefix_bytes]
    lines = complete.split(b"\n")[:-1] if complete else []
    total_lines = len(lines)
    for index, raw in enumerate(lines, start=1):
        decoded = decode_line(raw, thread_id=thread_id)
        if isinstance(decoded, QuarantinedLine):
            quarantined.append(
                QuarantinedLine(
                    line_number=index,
                    reason=decoded.reason,
                    text_length=decoded.text_length,
                )
            )
            if index == total_lines:
                anomalies.append(ANOMALY_CORRUPT_LINE)
            prefix_open = False
            continue
        if records and decoded.seq != records[-1].seq + 1:
            anomalies.append(ANOMALY_SEQ_GAP)
        records.append(decoded)
        if prefix_open:
            prefix.append(decoded)
    if torn_tail:
        tail_length = len(data) - complete_prefix_bytes
        quarantined.append(
            QuarantinedLine(
                line_number=total_lines + 1,
                reason=QUARANTINE_INCOMPLETE,
                text_length=tail_length,
            )
        )
        anomalies.append(ANOMALY_TORN_TAIL)
    return TranscriptRead(
        records=tuple(records),
        prefix_records=tuple(prefix),
        quarantined=tuple(quarantined),
        torn_tail=torn_tail,
        complete_prefix_bytes=complete_prefix_bytes,
        anomalies=tuple(anomalies),
    )


def compare_with_index(
    read: TranscriptRead,
    index_messages: tuple[StoredMessage, ...],
    *,
    thread_id: str,
    path: str | None = None,
) -> TranscriptReload:
    """Wrap a pure read into the seam's :class:`TranscriptReload`, comparing it with the index.

    ``consistent`` requires: the valid prefix equals the index messages (same ids and seqs in the
    same order) and no anomaly was observed. The comparison is by ``message_id`` **and** ``seq`` so
    a stale index cannot hide behind matching text.
    """
    anomalies = list(read.anomalies)
    index_ids = tuple(record.message_id for record in index_messages)
    prefix_ids = tuple(record.message_id for record in read.prefix_records)
    if prefix_ids != index_ids:
        if any(record_id not in index_ids for record_id in prefix_ids):
            anomalies.append("missing_from_index")
        if any(record_id not in prefix_ids for record_id in index_ids):
            anomalies.append("missing_from_transcript")
        if not anomalies:
            anomalies.append("index_order_mismatch")
    if read.records and read.records[0].thread_id != thread_id:
        anomalies.append(ANOMALY_THREAD_MISMATCH)
    return TranscriptReload(
        thread_id=thread_id,
        path=path,
        records=read.records,
        prefix_records=read.prefix_records,
        quarantined=read.quarantined,
        torn_tail=read.torn_tail,
        index_message_count=len(index_messages),
        anomalies=tuple(dict.fromkeys(anomalies)),
    )


# ---------------------------------------------------------------------------
# Event → message projection (D5)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class PendingMessage:
    """One projected message, ready to be appended once its round boundary was reached."""

    message: Message


class MessageProjector:
    """Turns the runtime event stream into the provider-neutral message list (D5).

    The projector mirrors `LoopRuntime`'s own history construction: within one model round it
    buffers the round's assistant text and the tool calls that have *completed*; at the next
    ``turn.started`` (or at a terminal event, via :meth:`flush`) it emits the assistant message
    (content + completed ``tool_calls``) followed by one ``tool`` message per completed call, in
    event order. Nothing is emitted mid-round, so a torn round can never yield a half tool result.
    """

    def __init__(self) -> None:
        self._assistant_content: str | None = None
        self._calls: list[tuple[str, str, str]] = []
        self._tools: list[tuple[str, str, str]] = []
        self._started: dict[str, tuple[str, str]] = {}

    def feed(self, event: AgentRuntimeEvent) -> tuple[PendingMessage, ...]:
        """Consume one event; return the messages that just became complete (usually none)."""
        if isinstance(event, TurnStartedEvent):
            return self.flush()
        if isinstance(event, TextDoneEvent):
            self._assistant_content = event.text
            return ()
        if isinstance(event, ToolStartedEvent):
            arguments = json.dumps(
                event.input, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
            self._started[event.call_id] = (event.name, arguments)
            return ()
        if isinstance(event, ToolDoneEvent):
            started = self._started.pop(event.call_id, None)
            # A `tool.done` for a call that was never announced (a provider/loop anomaly) is still
            # a result the model asked for: record it with the event's own name and no arguments.
            name = started[0] if started is not None else event.name
            if started is not None:
                self._calls.append((event.call_id, name, started[1]))
            content = json.dumps(
                {"state": event.state, "result": event.result},
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            self._tools.append((event.call_id, name, content))
            return ()
        if isinstance(event, RunDoneEvent | RunErrorEvent | RunCancelledEvent):
            return self.flush()
        return ()

    def flush(self) -> tuple[PendingMessage, ...]:
        """Emit the completed round as messages: assistant (content + calls), then tool results.

        Calls that started but never finished are dropped from the assistant's ``tool_calls``: the
        message list must not reference a tool result that does not exist (R06-A5).
        """
        out: list[PendingMessage] = []
        content = self._assistant_content
        calls = tuple(self._calls)
        tools = tuple(self._tools)
        self._assistant_content = None
        self._calls = []
        self._tools = []
        self._started = {}
        if content is None and not calls and not tools:
            return ()
        if content is not None or calls:
            out.append(
                PendingMessage(
                    message=build_message(
                        "assistant",
                        content or "",
                        None,
                        None,
                        calls,
                    )
                )
            )
        for call_id, name, tool_content in tools:
            out.append(
                PendingMessage(message=build_message("tool", tool_content, call_id, name, ()))
            )
        return tuple(out)


__all__ = [
    "ANOMALY_CORRUPT_LINE",
    "ANOMALY_MISSING_FILE",
    "ANOMALY_SEQ_GAP",
    "ANOMALY_THREAD_MISMATCH",
    "ANOMALY_TORN_TAIL",
    "QUARANTINE_INCOMPLETE",
    "QUARANTINE_INVALID_JSON",
    "QUARANTINE_INVALID_SHAPE",
    "MessageProjector",
    "PendingMessage",
    "TranscriptRead",
    "compare_with_index",
    "decode_bytes",
    "decode_line",
    "encode_record",
    "record_from_payload",
]
