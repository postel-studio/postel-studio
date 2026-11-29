"""The persistent :class:`~postel_studio.runtime.store.RunStore`: SQLite index + JSONL transcript.

This is the **only** file of R06 that touches the disk (R06 D1/D4). It adds no schema: every
table it reads or writes already exists in the v8 migration (schema v8 §3.1) and the
connection/migration is reused from :func:`postel_studio.storage.db.open_state_db`. It is a new
module instead of an edit to ``storage/db.py`` for the same reason V01 created
``storage/repo_bindings.py``: another slice owns that file concurrently, and the base schema is
frozen history.

The two stores it drives:

* **`state.db`** — the index. `events` and `messages` carry a store-assigned per-thread `seq`
  (allocated inside `BEGIN IMMEDIATE`, retried on a unique-index violation); rows are idempotent
  by a deterministic id derived from the caller's stable key, so replaying a stream never
  duplicates.
* **`<state_root>/transcripts/<thread_id>.jsonl`** — the append-only message log. A message is
  written to the file (single `write` + `fsync`, `0600`) **before** its index row, so the raw
  evidence exists even if the index write is lost; a crash between the two is healed by
  :meth:`SQLiteRunStore.recover` (it re-inserts the missing index rows with the recorded `seq`). A
  torn trailing line — the unavoidable half-write — is reported and truncated back to the last whole
  line; it is never mistaken for a message.

Event payloads are the R01 `event_to_dict` / `event_from_dict` path, so the persisted transcript is
the same provider-neutral vocabulary every other consumer (WS frames, tests) uses.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final, cast

from postel_studio.runtime.contract import Message
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    CheckpointEvent,
    EventDecodeError,
    Usage,
    event_from_dict,
    event_to_dict,
)
from postel_studio.runtime.store import (
    TERMINAL_RUN_STATES,
    Checkpoint,
    QuarantinedLine,
    RecoveryReport,
    RunNotFoundError,
    RunRecord,
    RunStart,
    RunState,
    SeqConflictError,
    SessionClosedError,
    SessionNotFoundError,
    SessionRecord,
    SessionState,
    StoredEvent,
    StoredMessage,
    StoredUsage,
    StoreError,
    ThreadSnapshot,
    TranscriptReload,
    derive_row_id,
    message_from_json,
    message_to_json,
)
from postel_studio.runtime.transcript import (
    ANOMALY_MISSING_FILE,
    TranscriptRead,
    compare_with_index,
    decode_bytes,
    encode_record,
)
from postel_studio.storage.db import open_state_db

#: Where the JSONL transcripts live under the state root (R06 D4). The DB records the concrete path
#: per session; this constant only names the directory the binding creates.
TRANSCRIPTS_DIR: Final = "transcripts"
DIR_MODE: Final = 0o700
FILE_MODE: Final = 0o600
#: How many times a write retries when an outside writer won the `seq` race (D2).
MAX_SEQ_RETRIES: Final = 4
#: How many ordered IDs the recovery looks at for terminal-event detection.
_TERMINAL_EVENT_STATES: Final[dict[str, RunState]] = {
    "run.done": "done",
    "run.error": "failed",
    "run.cancelled": "cancelled",
}
_SAFE_THREAD_ID_FORBIDDEN: Final = frozenset({"/", "\\", "\x00", "\n", "\r"})


class SQLiteRunStore:
    """The real :class:`RunStore` binding (see the module docstring for the two-file design)."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        transcript_dir: Path | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._path = path
        self._conn = open_state_db(path)
        # Explicit transactions only: `append_*` must be able to hold BEGIN IMMEDIATE around the
        # seq read + insert, which the sqlite3 legacy transaction mode does not let us do.
        self._conn.isolation_level = None
        self._lock = threading.RLock()
        self._clock: Callable[[], float] = time.time if clock is None else clock
        if transcript_dir is not None:
            self._transcript_dir = transcript_dir
        elif path is not None:
            self._transcript_dir = path.parent / TRANSCRIPTS_DIR
        else:
            from postel_studio.storage.paths import ensure_state_root

            self._transcript_dir = ensure_state_root() / TRANSCRIPTS_DIR
        self._closed = False

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                self._conn.close()

    def __enter__(self) -> SQLiteRunStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _now(self) -> float:
        return float(self._clock())

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._closed:
                raise StoreError("run store is closed")
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")

    # -- sessions ----------------------------------------------------------

    def create_session(self, thread_id: str, bot_id: str) -> SessionRecord:
        with self._transaction() as conn:
            self._ensure_thread(conn, thread_id, bot_id)
            existing = self._select_session_row(conn, thread_id)
            if existing is not None:
                return self._session_from_row(existing)
            now = self._now()
            session_id = derive_row_id("sess", thread_id)
            transcript_path = str(self._transcript_path(thread_id))
            conn.execute(
                "INSERT INTO sessions (session_id, thread_id, bot_id, state, transcript_path,"
                " last_checkpoint_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    session_id,
                    thread_id,
                    bot_id,
                    "active",
                    transcript_path,
                    None,
                    now,
                    now,
                ),
            )
            row = self._select_session_row(conn, thread_id)
            assert row is not None
            return self._session_from_row(row)

    def get_session(self, thread_id: str) -> SessionRecord | None:
        with self._lock:
            row = self._select_session_row(self._conn, thread_id)
            return None if row is None else self._session_from_row(row)

    def close_session(self, thread_id: str) -> SessionRecord:
        with self._transaction() as conn:
            row = self._select_session_row(conn, thread_id)
            if row is None:
                raise SessionNotFoundError(f"no session for thread {thread_id!r}")
            conn.execute(
                "UPDATE sessions SET state = 'closed', updated_at = ? WHERE session_id = ?",
                (self._now(), str(row["session_id"])),
            )
            updated = self._select_session_row(conn, thread_id)
            assert updated is not None
            return self._session_from_row(updated)

    def activate_session(self, thread_id: str) -> SessionRecord:
        with self._transaction() as conn:
            row = self._select_session_row(conn, thread_id)
            if row is None:
                raise SessionNotFoundError(f"no session for thread {thread_id!r}")
            if str(row["state"]) == "closed":
                raise SessionClosedError(f"session {row['session_id']} is closed")
            conn.execute(
                "UPDATE sessions SET state = 'active', updated_at = ? WHERE session_id = ?",
                (self._now(), str(row["session_id"])),
            )
            updated = self._select_session_row(conn, thread_id)
            assert updated is not None
            return self._session_from_row(updated)

    # -- reads -------------------------------------------------------------

    def read_thread(self, thread_id: str) -> ThreadSnapshot:
        with self._lock:
            session = self.get_session(thread_id)
            runs = self._read_runs(thread_id)
            events = self._read_events(thread_id)
            messages = self._read_messages(thread_id)
            checkpoint = None if session is None else session.last_checkpoint
            transcript = self._reload(thread_id, messages)
        return ThreadSnapshot(
            thread_id=thread_id,
            session=session,
            runs=runs,
            events=events,
            messages=messages,
            last_checkpoint=checkpoint,
            transcript=transcript,
        )

    def reload_transcript(self, thread_id: str) -> TranscriptReload:
        with self._lock:
            messages = self._read_messages(thread_id)
            return self._reload(thread_id, messages)

    def _reload(self, thread_id: str, messages: tuple[StoredMessage, ...]) -> TranscriptReload:
        session = self.get_session(thread_id)
        path = self._transcript_path(thread_id, session)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            anomalies = (ANOMALY_MISSING_FILE,) if messages else ()
            return TranscriptReload(
                thread_id=thread_id,
                path=str(path),
                records=(),
                prefix_records=(),
                quarantined=(),
                torn_tail=False,
                index_message_count=len(messages),
                anomalies=anomalies,
            )
        read = decode_bytes(data, thread_id=thread_id)
        return compare_with_index(read, messages, thread_id=thread_id, path=str(path))

    # -- runs --------------------------------------------------------------

    def start_run(self, start: RunStart) -> RunRecord:
        with self._transaction() as conn:
            existing = self._select_run_row(conn, start.run_id)
            if existing is not None:
                return self._run_from_row(existing)
            now = self._now()
            try:
                conn.execute(
                    "INSERT INTO runs (run_id, thread_id, bot_id, state, origin, provider, model,"
                    " parent_run_id, checkpoint_json, error_code, created_at, started_at,"
                    " finished_at) VALUES (?, ?, ?, 'running', ?, ?, ?, NULL, NULL, NULL, ?, ?,"
                    " NULL)",
                    (
                        start.run_id,
                        start.thread_id,
                        start.bot_id,
                        start.origin,
                        start.provider,
                        start.model,
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise StoreError(
                    f"run {start.run_id!r} could not be registered: {_integrity_reason(exc)}"
                ) from exc
            row = self._select_run_row(conn, start.run_id)
            assert row is not None
            return self._run_from_row(row)

    def finish_run(
        self, run_id: str, state: RunState, *, error_code: str | None = None
    ) -> RunRecord:
        if state not in TERMINAL_RUN_STATES:
            raise StoreError(f"finish_run requires a terminal state, got {state!r}")
        with self._transaction() as conn:
            row = self._select_run_row(conn, run_id)
            if row is None:
                raise RunNotFoundError(f"no run {run_id!r}")
            current = str(row["state"])
            if current in TERMINAL_RUN_STATES:
                if current != state:
                    raise StoreError(
                        f"run {run_id!r} already finished as {current!r}; refusing to change to"
                        f" {state!r}"
                    )
                return self._run_from_row(row)
            conn.execute(
                "UPDATE runs SET state = ?, error_code = ?, finished_at = ? WHERE run_id = ?",
                (state, error_code, self._now(), run_id),
            )
            updated = self._select_run_row(conn, run_id)
            assert updated is not None
            return self._run_from_row(updated)

    # -- appends -----------------------------------------------------------

    def append_event(self, event: AgentRuntimeEvent, *, key: str) -> StoredEvent:
        event_id = derive_row_id("evt", event.thread_id, key)
        payload = json.dumps(event_to_dict(event), ensure_ascii=False, sort_keys=True)
        last_error: sqlite3.IntegrityError | None = None
        for _attempt in range(MAX_SEQ_RETRIES):
            with self._transaction() as conn:
                existing = self._select_event_row(conn, event_id)
                if existing is not None:
                    return self._event_from_row(existing)
                seq = self._next_seq(conn, "events", event.thread_id)
                try:
                    conn.execute(
                        "INSERT INTO events (event_id, thread_id, seq, run_id, type,"
                        " payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            event_id,
                            event.thread_id,
                            seq,
                            event.run_id,
                            event.type,
                            payload,
                            self._now(),
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    if not _is_seq_conflict(exc, "events"):
                        raise StoreError(
                            f"event could not be appended: {_integrity_reason(exc)}"
                        ) from exc
                    last_error = exc
                    continue
                row = self._select_event_row(conn, event_id)
                assert row is not None
                return self._event_from_row(row)
        raise SeqConflictError(
            f"could not allocate an event seq for thread {event.thread_id!r}"
        ) from last_error

    def append_message(
        self,
        thread_id: str,
        message: Message,
        *,
        key: str,
        run_id: str | None = None,
    ) -> StoredMessage:
        message_id = derive_row_id("msg", thread_id, key)
        path: Path | None = None
        content_json = _encode_content(message, run_id)
        last_error: sqlite3.IntegrityError | None = None
        for _attempt in range(MAX_SEQ_RETRIES):
            with self._lock:
                self._check_open()
                existing = self._select_message_row(self._conn, message_id)
                if existing is not None:
                    return self._message_from_row(existing)
                session = self.get_session(thread_id)
                if session is None:
                    raise SessionNotFoundError(f"no session for thread {thread_id!r}")
                path = self._transcript_path(thread_id, session)
                now = self._now()
                self._conn.execute("BEGIN IMMEDIATE")
                offset = 0
                try:
                    current = self._select_message_row(self._conn, message_id)
                    if current is not None:
                        self._conn.execute("COMMIT")
                        return self._message_from_row(current)
                    seq = self._next_seq(self._conn, "messages", thread_id)
                    record = StoredMessage(
                        message_id=message_id,
                        thread_id=thread_id,
                        seq=seq,
                        run_id=run_id,
                        message=message,
                        created_at=now,
                    )
                    # Raw evidence first (inside the transaction: `seq` is already known), then
                    # the index row; a crash between the two is healed by `recover` (R06-A6).
                    offset = self._append_transcript_line(path, record)
                    self._conn.execute(
                        "INSERT INTO messages (message_id, thread_id, seq, role, author_kind,"
                        " bot_id, body, content_json, created_at)"
                        " VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?)",
                        (
                            message_id,
                            thread_id,
                            seq,
                            message.role,
                            _author_kind(str(message.role)),
                            message.content,
                            content_json,
                            now,
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    self._conn.execute("ROLLBACK")
                    if path is not None:
                        _truncate_file(path, offset)
                    if _is_seq_conflict(exc, "messages"):
                        last_error = exc
                        continue
                    raise StoreError(
                        f"message could not be appended: {_integrity_reason(exc)}"
                    ) from exc
                except BaseException:
                    self._conn.execute("ROLLBACK")
                    if path is not None:
                        _truncate_file(path, offset)
                    raise
                else:
                    self._conn.execute("COMMIT")
                    return record
        raise SeqConflictError(
            f"could not allocate a message seq for thread {thread_id!r}"
        ) from last_error

    def append_usage(
        self,
        run_id: str,
        usage: Usage,
        *,
        key: str,
        cost_estimate: float | None = None,
    ) -> StoredUsage:
        usage_id = derive_row_id("use", run_id, key)
        estimate = usage.cost_estimate if cost_estimate is None else cost_estimate
        micros = 0 if estimate is None else round(estimate * 1_000_000)
        with self._transaction() as conn:
            existing = cast(
                "sqlite3.Row | None",
                conn.execute("SELECT * FROM usage WHERE usage_id = ?", (usage_id,)).fetchone(),
            )
            if existing is not None:
                return self._usage_from_row(existing)
            now = self._now()
            try:
                conn.execute(
                    "INSERT INTO usage (usage_id, run_id, prompt_tokens, completion_tokens,"
                    " cached_tokens, cost_micros, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        usage_id,
                        run_id,
                        usage.prompt_tokens,
                        usage.completion_tokens,
                        usage.cached_tokens,
                        micros,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise StoreError(f"usage could not be appended: {_integrity_reason(exc)}") from exc
            return StoredUsage(
                usage_id=usage_id,
                run_id=run_id,
                usage=usage,
                cost_micros=micros,
                created_at=now,
            )

    def save_checkpoint(self, checkpoint: Checkpoint) -> Checkpoint:
        payload = json.dumps(checkpoint.to_json(), ensure_ascii=False, sort_keys=True)
        with self._transaction() as conn:
            session_row = self._select_session_row(conn, checkpoint.thread_id)
            if session_row is None:
                raise SessionNotFoundError(f"no session for thread {checkpoint.thread_id!r}")
            self._append_checkpoint_event(conn, checkpoint)
            if checkpoint.run_id is not None:
                run_row = self._select_run_row(conn, checkpoint.run_id)
                if run_row is not None:
                    existing_run = _decode_checkpoint(run_row["checkpoint_json"])
                    if _is_newer(checkpoint, existing_run):
                        conn.execute(
                            "UPDATE runs SET checkpoint_json = ? WHERE run_id = ?",
                            (payload, checkpoint.run_id),
                        )
            existing_session = _decode_checkpoint(session_row["last_checkpoint_json"])
            if _is_newer(checkpoint, existing_session):
                conn.execute(
                    "UPDATE sessions SET last_checkpoint_json = ?, updated_at = ?"
                    " WHERE session_id = ?",
                    (payload, self._now(), str(session_row["session_id"])),
                )
            return checkpoint

    def _append_checkpoint_event(self, conn: sqlite3.Connection, checkpoint: Checkpoint) -> None:
        """Append the checkpoint's audit event (the append-only trail; D7)."""
        if checkpoint.run_id is None:
            return
        thread_id = checkpoint.thread_id
        event_id = derive_row_id("evt", thread_id, f"{checkpoint.checkpoint_id}:audit")
        existing = self._select_event_row(conn, event_id)
        if existing is not None:
            return
        event = CheckpointEvent(
            run_id=checkpoint.run_id,
            thread_id=thread_id,
            label=checkpoint.label,
            worktree_state=checkpoint.worktree_state,
            commit=checkpoint.commit,
        )
        self._insert_event(
            conn,
            event,
            event_id=event_id,
            payload=json.dumps(event_to_dict(event), ensure_ascii=False, sort_keys=True),
            created_at=checkpoint.created_at,
        )

    def _insert_event(
        self,
        conn: sqlite3.Connection,
        event: AgentRuntimeEvent,
        *,
        event_id: str,
        payload: str,
        created_at: float,
    ) -> None:
        seq = self._next_seq(conn, "events", event.thread_id)
        try:
            conn.execute(
                "INSERT INTO events (event_id, thread_id, seq, run_id, type, payload_json,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    event_id,
                    event.thread_id,
                    seq,
                    event.run_id,
                    event.type,
                    payload,
                    created_at,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise StoreError(f"event could not be appended: {_integrity_reason(exc)}") from exc

    def recover(self, *, thread_id: str | None = None) -> RecoveryReport:
        with self._lock:
            self._check_open()
            threads: tuple[str, ...]
            if thread_id is not None:
                threads = (thread_id,)
            else:
                rows = self._conn.execute(
                    "SELECT thread_id FROM sessions"
                    " UNION SELECT thread_id FROM runs"
                    " ORDER BY thread_id"
                ).fetchall()
                threads = tuple(str(row["thread_id"]) for row in rows)
            report = RecoveryReport()
            for thread in threads:
                report = report + self._recover_thread(thread)
            return report

    # -- internal helpers --------------------------------------------------

    def _check_open(self) -> None:
        if self._closed:
            raise StoreError("run store is closed")

    def _recover_thread(self, thread_id: str) -> RecoveryReport:
        with self._transaction() as conn:
            index_messages = self._read_messages(thread_id)
            session = self.get_session(thread_id)
            path = self._transcript_path(thread_id, session)
            quarantined: tuple[QuarantinedLine, ...] = ()
            anomalies: list[str] = []
            read: TranscriptRead | None = None
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                data = None
            if data is not None:
                read = decode_bytes(data, thread_id=thread_id)
                quarantined = read.quarantined
                anomalies.extend(read.anomalies)
                if read.torn_tail:
                    # A torn tail was never a record: truncate it back to the last whole line so
                    # the next append starts cleanly (the raw prefix is untouched, R06-A6).
                    _truncate_file(path, read.complete_prefix_bytes)
            healed = 0
            if read is not None:
                index_ids = {record.message_id for record in index_messages}
                used_seqs = {record.seq for record in index_messages}
                for record in read.prefix_records:
                    if record.message_id in index_ids:
                        continue
                    if record.seq in used_seqs:
                        anomalies.append("transcript_seq_conflict")
                        continue
                    self._insert_recovered_message(conn, record)
                    healed += 1
                    index_ids.add(record.message_id)
                    used_seqs.add(record.seq)
            recovered: list[RunRecord] = []
            marked: list[str] = []
            orphan_rows = conn.execute(
                "SELECT * FROM runs WHERE thread_id = ? AND state = 'running'"
                " ORDER BY created_at, run_id",
                (thread_id,),
            ).fetchall()
            for row in orphan_rows:
                run_id = str(row["run_id"])
                terminal_state = self._last_event_run_state(conn, run_id)
                state: RunState = "interrupted"
                if terminal_state is not None:
                    state = terminal_state
                    anomalies.append("finished_from_terminal_event")
                conn.execute(
                    "UPDATE runs SET state = ?, error_code = ?, finished_at = ? WHERE run_id = ?",
                    (state, None if state != "interrupted" else "interrupted", self._now(), run_id),
                )
                updated = self._select_run_row(conn, run_id)
                assert updated is not None
                recovered.append(self._run_from_row(updated))
                marked.append(thread_id)
            if marked and session is not None and session.state != "closed":
                conn.execute(
                    "UPDATE sessions SET state = 'interrupted', updated_at = ?"
                    " WHERE session_id = ?",
                    (self._now(), session.session_id),
                )
            unanchored: tuple[int, ...] = ()
            if session is not None and session.last_checkpoint is not None:
                boundary = session.last_checkpoint.message_seq
                unanchored = tuple(record.seq for record in index_messages if record.seq > boundary)
            return RecoveryReport(
                recovered=tuple(recovered),
                sessions_marked=tuple(dict.fromkeys(marked)),
                healed_messages=healed,
                quarantined=quarantined,
                unanchored=unanchored,
                anomalies=tuple(dict.fromkeys(anomalies)),
            )

    def _last_event_run_state(self, conn: sqlite3.Connection, run_id: str) -> RunState | None:
        row = conn.execute(
            "SELECT type FROM events WHERE run_id = ? ORDER BY seq DESC LIMIT 1", (run_id,)
        ).fetchone()
        if row is None:
            return None
        return _TERMINAL_EVENT_STATES.get(str(row["type"]))

    def _insert_recovered_message(self, conn: sqlite3.Connection, record: StoredMessage) -> None:
        content_json = json.dumps(
            message_to_json(record.message), ensure_ascii=False, sort_keys=True
        )
        conn.execute(
            "INSERT INTO messages (message_id, thread_id, seq, role, author_kind, bot_id, body,"
            " content_json, created_at) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?)",
            (
                record.message_id,
                record.thread_id,
                record.seq,
                record.message.role,
                _author_kind(str(record.message.role)),
                record.message.content,
                content_json,
                record.created_at,
            ),
        )

    def _usage_from_row(self, row: sqlite3.Row) -> StoredUsage:
        return StoredUsage(
            usage_id=str(row["usage_id"]),
            run_id=str(row["run_id"]),
            usage=Usage(
                prompt_tokens=int(row["prompt_tokens"]),
                completion_tokens=int(row["completion_tokens"]),
                cached_tokens=int(row["cached_tokens"]),
                cost_estimate=int(row["cost_micros"]) / 1_000_000,
            ),
            cost_micros=int(row["cost_micros"]),
            created_at=float(row["created_at"]),
        )

    def _select_message_row(self, conn: sqlite3.Connection, message_id: str) -> sqlite3.Row | None:
        return cast(
            "sqlite3.Row | None",
            conn.execute("SELECT * FROM messages WHERE message_id = ?", (message_id,)).fetchone(),
        )

    def _append_transcript_line(self, path: Path, record: StoredMessage) -> int:
        """Append one JSONL line (repairing a torn tail first); return the offset it started at."""
        self._ensure_transcript_dir(path.parent)
        _repair_torn_tail(path)
        data = encode_record(record)
        offset = path.stat().st_size if path.exists() else 0
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, FILE_MODE)
        try:
            _chmod(path, FILE_MODE)
            _write_all(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
        return offset

    def _ensure_transcript_dir(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        _chmod(directory, DIR_MODE)

    # -- internal helpers (filled in below) --------------------------------

    def _ensure_thread(self, conn: sqlite3.Connection, thread_id: str, bot_id: str) -> None:
        now = self._now()
        conn.execute(
            "INSERT INTO bots (bot_id, name, created_at) VALUES (?, ?, ?)"
            " ON CONFLICT(bot_id) DO NOTHING",
            (bot_id, bot_id, now),
        )
        conn.execute(
            "INSERT INTO threads (thread_id, kind, bot_id, group_id, repo_id, title, created_at,"
            " updated_at, last_message_at) VALUES (?, 'bot', ?, NULL, NULL, NULL, ?, ?, NULL)"
            " ON CONFLICT(thread_id) DO NOTHING",
            (thread_id, bot_id, now, now),
        )
        row = conn.execute(
            "SELECT bot_id FROM threads WHERE thread_id = ?", (thread_id,)
        ).fetchone()
        if row is None or str(row["bot_id"]) != bot_id:
            raise StoreError(f"thread {thread_id!r} belongs to a different bot than {bot_id!r}")

    def _transcript_path(self, thread_id: str, session: SessionRecord | None = None) -> Path:
        if any(char in thread_id for char in _SAFE_THREAD_ID_FORBIDDEN):
            raise StoreError(f"thread id is not safe for a transcript path: {thread_id!r}")
        if session is not None and session.transcript_path:
            return Path(session.transcript_path)
        return self._transcript_dir / f"{thread_id}.jsonl"

    def _next_seq(self, conn: sqlite3.Connection, table: str, thread_id: str) -> int:
        assert table in ("events", "messages")
        row = conn.execute(
            f"SELECT COALESCE(MAX(seq), 0) + 1 FROM {table} WHERE thread_id = ?", (thread_id,)
        ).fetchone()
        return int(row[0]) if row is not None else 1

    def _select_session_row(self, conn: sqlite3.Connection, thread_id: str) -> sqlite3.Row | None:
        return cast(
            "sqlite3.Row | None",
            conn.execute(
                "SELECT * FROM sessions WHERE thread_id = ? ORDER BY created_at DESC,"
                " session_id DESC LIMIT 1",
                (thread_id,),
            ).fetchone(),
        )

    def _select_run_row(self, conn: sqlite3.Connection, run_id: str) -> sqlite3.Row | None:
        return cast(
            "sqlite3.Row | None",
            conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone(),
        )

    def _select_event_row(self, conn: sqlite3.Connection, event_id: str) -> sqlite3.Row | None:
        return cast(
            "sqlite3.Row | None",
            conn.execute("SELECT * FROM events WHERE event_id = ?", (event_id,)).fetchone(),
        )

    def _read_runs(self, thread_id: str) -> tuple[RunRecord, ...]:
        rows = self._conn.execute(
            "SELECT * FROM runs WHERE thread_id = ? ORDER BY rowid", (thread_id,)
        ).fetchall()
        return tuple(self._run_from_row(row) for row in rows)

    def _read_events(self, thread_id: str) -> tuple[StoredEvent, ...]:
        rows = self._conn.execute(
            "SELECT * FROM events WHERE thread_id = ? ORDER BY seq", (thread_id,)
        ).fetchall()
        return tuple(self._event_from_row(row) for row in rows)

    def _read_messages(self, thread_id: str) -> tuple[StoredMessage, ...]:
        rows = self._conn.execute(
            "SELECT * FROM messages WHERE thread_id = ? ORDER BY seq", (thread_id,)
        ).fetchall()
        return tuple(self._message_from_row(row) for row in rows)

    # -- row decoding ------------------------------------------------------

    def _session_from_row(self, row: sqlite3.Row) -> SessionRecord:
        raw_checkpoint: object = json.loads(str(row["last_checkpoint_json"] or "null"))
        return SessionRecord(
            session_id=str(row["session_id"]),
            thread_id=str(row["thread_id"]),
            bot_id=str(row["bot_id"]),
            state=_session_state(str(row["state"])),
            transcript_path=(
                None if row["transcript_path"] is None else str(row["transcript_path"])
            ),
            last_checkpoint=Checkpoint.from_json(raw_checkpoint),
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    def _run_from_row(self, row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            run_id=str(row["run_id"]),
            thread_id=str(row["thread_id"]),
            bot_id=str(row["bot_id"]),
            state=_run_state(str(row["state"])),
            origin=str(row["origin"]),
            provider=None if row["provider"] is None else str(row["provider"]),
            model=None if row["model"] is None else str(row["model"]),
            error_code=None if row["error_code"] is None else str(row["error_code"]),
            created_at=float(row["created_at"]),
            started_at=None if row["started_at"] is None else float(row["started_at"]),
            finished_at=None if row["finished_at"] is None else float(row["finished_at"]),
        )

    def _event_from_row(self, row: sqlite3.Row) -> StoredEvent:
        payload: object = json.loads(str(row["payload_json"]))
        if not isinstance(payload, dict):
            raise StoreError(f"event {row['event_id']!r} has a non-object payload")
        try:
            event = event_from_dict(payload)
        except EventDecodeError as exc:
            raise StoreError(f"event {row['event_id']!r} cannot be decoded: {exc}") from exc
        run_id = row["run_id"]
        return StoredEvent(
            event_id=str(row["event_id"]),
            thread_id=str(row["thread_id"]),
            seq=int(row["seq"]),
            run_id=None if run_id is None else str(run_id),
            event=event,
            created_at=float(row["created_at"]),
        )

    def _message_from_row(self, row: sqlite3.Row) -> StoredMessage:
        decoded = _decode_content(row["content_json"])
        if decoded is None:
            raise StoreError(f"message {row['message_id']!r} cannot be decoded")
        message, message_run_id = decoded
        return StoredMessage(
            message_id=str(row["message_id"]),
            thread_id=str(row["thread_id"]),
            seq=int(row["seq"]),
            run_id=message_run_id,
            message=message,
            created_at=float(row["created_at"]),
        )


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------


def _encode_content(message: Message, run_id: str | None) -> str:
    """`messages.content_json`: the frozen message JSON plus the run that produced it.

    v8's `messages` table has no `run_id` column (it predates the runtime slices), so the run id
    travels inside `content_json` next to the provider-neutral message. This adds **no schema** and
    keeps the index row able to reconstruct exactly what the transcript line says.
    """
    return json.dumps(
        {"message": message_to_json(message), "run_id": run_id},
        ensure_ascii=False,
        sort_keys=True,
    )


def _decode_content(value: object) -> tuple[Message, str | None] | None:
    if value is None:
        return None
    try:
        raw: object = json.loads(str(value)) if isinstance(value, str) else value
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict):
        return None
    if "message" in raw:
        message = message_from_json(raw.get("message"))
        run_id = raw.get("run_id")
        if message is None:
            return None
        return message, run_id if isinstance(run_id, str) else None
    legacy = message_from_json(raw)
    return None if legacy is None else (legacy, None)


def _author_kind(role: str) -> str:
    """The v8 `messages.author_kind` vocabulary: who wrote it, not which provider role it is."""
    if role == "user":
        return "user"
    if role == "system":
        return "system"
    return "bot"


def _decode_checkpoint(value: object) -> Checkpoint | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return None
    return Checkpoint.from_json(value)


def _is_newer(candidate: Checkpoint, existing: Checkpoint | None) -> bool:
    """Only ever move the materialised checkpoint forward (D7; replay must not resurrect an old
    one).

    The **high-water marks decide**, not the wall clock: two runners/processes may stamp
    `created_at` from unrelated clocks (the store sees a restart), while `message_seq`/`event_seq`
    are monotonic per thread. `created_at` is only the final tie-breaker.
    """
    if existing is None:
        return True
    if candidate.checkpoint_id == existing.checkpoint_id:
        return True
    return (candidate.message_seq, candidate.event_seq, candidate.created_at) >= (
        existing.message_seq,
        existing.event_seq,
        existing.created_at,
    )


def _chmod(path: Path, mode: int) -> None:
    if os.name == "posix":
        path.chmod(mode)


def _write_all(fd: int, data: bytes) -> None:
    written = 0
    while written < len(data):
        chunk = os.write(fd, data[written:])
        if chunk <= 0:
            raise OSError("transcript write made no progress")
        written += chunk


def _repair_torn_tail(path: Path) -> None:
    """Drop an incomplete trailing line (a torn write is not a record, R06-A6)."""
    if not path.exists():
        return
    size = path.stat().st_size
    if size == 0:
        return
    with path.open("rb") as handle:
        handle.seek(size - 1)
        last = handle.read(1)
    if last == b"\n":
        return
    data = path.read_bytes()
    newline = data.rfind(b"\n")
    _truncate_file(path, newline + 1 if newline >= 0 else 0)


def _truncate_file(path: Path, size: int) -> None:
    if not path.exists():
        return
    with path.open("r+b") as handle:
        handle.truncate(size)
        handle.flush()
        os.fsync(handle.fileno())


def _integrity_reason(exc: sqlite3.IntegrityError) -> str:
    """A short, safe reason token for a constraint failure (never echoes row data)."""
    text = str(exc)
    if "FOREIGN KEY" in text:
        return "foreign_key"
    if "UNIQUE" in text or "constraint failed" in text:
        return "constraint"
    return "integrity"


def _is_seq_conflict(exc: sqlite3.IntegrityError, table: str) -> bool:
    """True when the failure is the per-thread seq unique index (the retryable race, D2)."""
    text = str(exc)
    return "UNIQUE" in text and f"{table}.thread_id" in text and f"{table}.seq" in text


def _run_state(value: str) -> RunState:
    if value in (
        "queued",
        "running",
        "waiting_approval",
        "done",
        "failed",
        "cancelled",
        "interrupted",
    ):
        return cast("RunState", value)
    raise StoreError(f"unknown run state in the store: {value!r}")


def _session_state(value: str) -> SessionState:
    if value in ("active", "closed", "interrupted"):
        return cast("SessionState", value)
    raise StoreError(f"unknown session state in the store: {value!r}")


__all__ = ["MAX_SEQ_RETRIES", "TRANSCRIPTS_DIR", "SQLiteRunStore"]
