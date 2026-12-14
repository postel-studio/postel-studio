"""D04 state binding for the D01/D03 tables + settings file (spec §1.1 U-D04-1).

Why this file is under `api/` and not `storage/`: D04's write scope excludes `storage/` because
R06 (sessions/transcripts) and V02 (worktrees) are editing that layer concurrently. The tables this
store owns were created by D01/D03 and had **no** store surface yet (folders, groups, threads,
messages, runs, events, sessions, the `remote_accounts` delete path); D04 binds them to ship
the protocol. It shares `storage.db.open_state_db` (same migrations, same `0600`/lock) and
intentionally writes **only** the tables listed above — never `tasks`, `candidates`, `worktrees`,
`workstreams`, `submissions` or `review_*`, which have their own services. R06 absorbs this binding
into its `RunStore` seam; the handler-facing protocol stays.

Two ordering rules are load-bearing and are enforced here, not in the executor (spec D19):

* ``messages.seq`` / ``events.seq`` are assigned as ``MAX(seq)+1`` per thread inside the store lock
  and one transaction — the unique indices ``messages_thread_seq`` / ``events_thread_seq`` are the
  backstop, not the algorithm.
* the event row is written **before** the executor publishes the mapped topic. The executor calls
  :meth:`ProtocolStore.append_event` first and only then publishes; reverse check D04 #2 swaps those
  two calls and the ordering test goes red.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from postel_studio.domain.models import bot_role_parse, ulid
from postel_studio.domain.protocol import (
    DEFAULT_SETTINGS,
    PAGE_SIZE_DEFAULT,
    RUN_ACTIVE,
    RUN_STATES,
    Settings,
    settings_from_mapping,
)
from postel_studio.storage.db import open_state_db
from postel_studio.storage.paths import FILE_MODE, atomic_write, state_root

FOLDER_ID_PREFIX: Final = "fld_"
GROUP_ID_PREFIX: Final = "grp_"
THREAD_ID_PREFIX: Final = "thr_"
MESSAGE_ID_PREFIX: Final = "msg_"
RUN_ID_PREFIX: Final = "run_"
EVENT_ID_PREFIX: Final = "evt_"
SESSION_ID_PREFIX: Final = "sess_"
APPROVAL_ID_PREFIX: Final = "apr_"
TOOL_CALL_ID_PREFIX: Final = "tcl_"

SETTINGS_FILE: Final = "settings.json"

#: Legal run transitions. Terminal states have no outgoing edge (fail closed): a second terminal
#: event is a bug in the executor, not something the store silently accepts.
_RUN_TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    "queued": frozenset({"running", "cancelled", "interrupted"}),
    "running": frozenset({"waiting_approval", "done", "failed", "cancelled", "interrupted"}),
    "waiting_approval": frozenset({"running", "failed", "cancelled", "interrupted"}),
    "done": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
    "interrupted": frozenset(),
}

MSG_THREAD_NOT_FOUND: Final = "找不到这个会话"
MSG_RUN_NOT_FOUND: Final = "找不到这个运行"
MSG_FOLDER_NOT_FOUND: Final = "找不到这个文件夹"
MSG_GROUP_NOT_FOUND: Final = "找不到这个群聊"
MSG_BOT_NOT_FOUND: Final = "找不到这个 Bot"
MSG_RUN_STATE_INVALID: Final = "运行状态迁移不合法"


class StoreStateError(ValueError):
    """A store-level refusal carrying a 07 §1.3 code (handlers translate, never re-derive)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Row types (snake_case, like every entity in the project)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FolderRow:
    folder_id: str
    name: str
    position: int
    created_at: float


@dataclass(frozen=True, slots=True)
class GroupRow:
    group_id: str
    name: str
    member_ids: tuple[str, ...]
    created_at: float
    updated_at: float


@dataclass(frozen=True, slots=True)
class ThreadRow:
    thread_id: str
    kind: str
    bot_id: str | None
    group_id: str | None
    repo_id: str | None
    title: str | None
    created_at: float
    updated_at: float
    last_message_at: float | None
    last_seq: int


@dataclass(frozen=True, slots=True)
class MessageRow:
    message_id: str
    thread_id: str
    seq: int
    role: str
    author_kind: str
    bot_id: str | None
    body: str
    content: dict[str, object] | None
    created_at: float


@dataclass(frozen=True, slots=True)
class RunRow:
    run_id: str
    thread_id: str
    bot_id: str
    state: str
    origin: str
    provider: str | None
    model: str | None
    error_code: str | None
    created_at: float
    started_at: float | None
    finished_at: float | None


@dataclass(frozen=True, slots=True)
class EventRow:
    event_id: str
    thread_id: str
    seq: int
    run_id: str | None
    type: str
    payload: dict[str, object]
    created_at: float


@dataclass(frozen=True, slots=True)
class SessionRow:
    session_id: str
    thread_id: str
    bot_id: str
    state: str | None
    transcript_path: str | None
    last_checkpoint: dict[str, object] | None
    created_at: float
    updated_at: float


@dataclass(frozen=True, slots=True)
class UsageRow:
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    cost_micros: int


@dataclass(frozen=True, slots=True)
class TrajectoryRow:
    """One run as `trajectory.list` returns it (U21a): the row + its derived counters.

    ``step_count`` is **derived**, not stored: persisted events + `turn.done` rows + one
    `model.request` when a snapshot exists. It equals ``len(trajectory.get(...)["steps"])`` so the
    page's "N 步" never disagrees with the detail view (U21a §4.1).
    """

    run_id: str
    thread_id: str
    thread_kind: str
    state: str
    created_at: float
    started_at: float | None
    provider: str | None
    model: str | None
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    step_count: int


@dataclass(frozen=True, slots=True)
class ApprovalRow:
    """One `approvals` row, read side (U21b §4).

    The decision of a parked `ask` lives **here**, not in `events`: ``run.approve`` writes this
    row and publishes `approval.resolved`, so a replayed event stream carries the question but
    never the answer. `trajectory.get` attaches it to the `ask` step instead of inventing a
    second step kind — the row is evidence, a synthesised `approval.resolved` step would not be.

    ``decision`` / ``decided_at`` / ``decided_by`` are `None` while nobody has answered; the frame
    says `null` and the page says 「还没有决定」 rather than guessing.
    """

    approval_id: str
    run_id: str
    decision: str | None
    decided_at: float | None
    decided_by: str | None


_FOLDER_COLUMNS: Final = "bot_folder_id, name, position, created_at"
_GROUP_COLUMNS: Final = "chat_group_id, name, created_at, updated_at"
_THREAD_COLUMNS: Final = (
    "thread_id, kind, bot_id, group_id, repo_id, title, created_at, updated_at, last_message_at"
)
_MESSAGE_COLUMNS: Final = (
    "message_id, thread_id, seq, role, author_kind, bot_id, body, content_json, created_at"
)
_RUN_COLUMNS: Final = (
    "run_id, thread_id, bot_id, state, origin, provider, model, error_code,"
    " created_at, started_at, finished_at"
)
_SESSION_COLUMNS: Final = (
    "session_id, thread_id, bot_id, state, transcript_path, last_checkpoint_json,"
    " created_at, updated_at"
)
_EVENT_COLUMNS: Final = "event_id, thread_id, seq, run_id, type, payload_json, created_at"

#: `bots` columns `bot.update` may write. **Never** `bot_id`/`name` (rename goes through
#: `BotStore.rename` so its global-collision rule stays the single implementation).
_BOT_PROFILE_COLUMNS: Final[tuple[str, ...]] = (
    "permission",
    "role",
    "color",
    "avatar_seed",
    "provider",
    "model",
    "approval_mode",
    "folder_id",
)


def _now() -> float:
    return time.time()


def _new_id(prefix: str) -> str:
    return prefix + ulid()


def new_message_id() -> str:
    """Mint an assistant message id (the streaming deltas and the final message share it)."""
    return _new_id(MESSAGE_ID_PREFIX)


def new_approval_id() -> str:
    """Fallback approval id for a loop event that did not carry R05's deterministic id."""
    return _new_id(APPROVAL_ID_PREFIX)


def _row_folder(row: sqlite3.Row) -> FolderRow:
    raw_position = row["position"]
    raw_created = row["created_at"]
    assert isinstance(raw_position, int) and not isinstance(raw_position, bool)
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    return FolderRow(
        folder_id=str(row["bot_folder_id"]),
        name=str(row["name"]),
        position=raw_position,
        created_at=float(raw_created),
    )


def _row_group(row: sqlite3.Row, members: tuple[str, ...]) -> GroupRow:
    raw_created = row["created_at"]
    raw_updated = row["updated_at"]
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    assert isinstance(raw_updated, int | float) and not isinstance(raw_updated, bool)
    return GroupRow(
        group_id=str(row["chat_group_id"]),
        name=str(row["name"]),
        member_ids=members,
        created_at=float(raw_created),
        updated_at=float(raw_updated),
    )


def _row_thread(row: sqlite3.Row, last_seq: int) -> ThreadRow:
    raw_created = row["created_at"]
    raw_updated = row["updated_at"]
    raw_last = row["last_message_at"]
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    assert isinstance(raw_updated, int | float) and not isinstance(raw_updated, bool)
    if raw_last is not None:
        assert isinstance(raw_last, int | float) and not isinstance(raw_last, bool)
    return ThreadRow(
        thread_id=str(row["thread_id"]),
        kind=str(row["kind"]),
        bot_id=str(row["bot_id"]) if isinstance(row["bot_id"], str) else None,
        group_id=str(row["group_id"]) if isinstance(row["group_id"], str) else None,
        repo_id=str(row["repo_id"]) if isinstance(row["repo_id"], str) else None,
        title=str(row["title"]) if isinstance(row["title"], str) else None,
        created_at=float(raw_created),
        updated_at=float(raw_updated),
        last_message_at=float(raw_last) if raw_last is not None else None,
        last_seq=last_seq,
    )


def _row_message(row: sqlite3.Row) -> MessageRow:
    raw_seq = row["seq"]
    raw_created = row["created_at"]
    assert isinstance(raw_seq, int) and not isinstance(raw_seq, bool)
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    content: dict[str, object] | None = None
    raw_content = row["content_json"]
    if isinstance(raw_content, str):
        try:
            parsed = json.loads(raw_content)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            content = parsed
    return MessageRow(
        message_id=str(row["message_id"]),
        thread_id=str(row["thread_id"]),
        seq=raw_seq,
        role=str(row["role"]),
        author_kind=str(row["author_kind"]),
        bot_id=str(row["bot_id"]) if isinstance(row["bot_id"], str) else None,
        body=str(row["body"]),
        content=content,
        created_at=float(raw_created),
    )


def _row_run(row: sqlite3.Row) -> RunRow:
    raw_created = row["created_at"]
    raw_started = row["started_at"]
    raw_finished = row["finished_at"]
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    if raw_started is not None:
        assert isinstance(raw_started, int | float) and not isinstance(raw_started, bool)
    if raw_finished is not None:
        assert isinstance(raw_finished, int | float) and not isinstance(raw_finished, bool)
    return RunRow(
        run_id=str(row["run_id"]),
        thread_id=str(row["thread_id"]),
        bot_id=str(row["bot_id"]),
        state=str(row["state"]),
        origin=str(row["origin"]),
        provider=str(row["provider"]) if isinstance(row["provider"], str) else None,
        model=str(row["model"]) if isinstance(row["model"], str) else None,
        error_code=str(row["error_code"]) if isinstance(row["error_code"], str) else None,
        created_at=float(raw_created),
        started_at=float(raw_started) if raw_started is not None else None,
        finished_at=float(raw_finished) if raw_finished is not None else None,
    )


def _row_session(row: sqlite3.Row) -> SessionRow:
    raw_created = row["created_at"]
    raw_updated = row["updated_at"]
    assert isinstance(raw_created, int | float) and not isinstance(raw_created, bool)
    assert isinstance(raw_updated, int | float) and not isinstance(raw_updated, bool)
    checkpoint: dict[str, object] | None = None
    raw_checkpoint = row["last_checkpoint_json"]
    if isinstance(raw_checkpoint, str):
        try:
            parsed = json.loads(raw_checkpoint)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            checkpoint = parsed
    return SessionRow(
        session_id=str(row["session_id"]),
        thread_id=str(row["thread_id"]),
        bot_id=str(row["bot_id"]),
        state=str(row["state"]) if isinstance(row["state"], str) else None,
        transcript_path=(
            str(row["transcript_path"]) if isinstance(row["transcript_path"], str) else None
        ),
        last_checkpoint=checkpoint,
        created_at=float(raw_created),
        updated_at=float(raw_updated),
    )


def _row_event(row: sqlite3.Row) -> EventRow:
    """One `events` row → the typed value, payload parsed **verbatim** (D04b D1).

    A payload that is not a JSON object is returned as `{}`: an event exists, its body was not an
    object, and inventing keys for it would be synthesis. The row itself is never dropped.
    """
    payload: dict[str, object] = {}
    raw_payload = row["payload_json"]
    if isinstance(raw_payload, str):
        try:
            decoded = json.loads(raw_payload)
        except json.JSONDecodeError:
            decoded = None
        if isinstance(decoded, dict):
            payload = decoded
    raw_run = row["run_id"]
    return EventRow(
        event_id=str(row["event_id"]),
        thread_id=str(row["thread_id"]),
        seq=int(row["seq"]),
        run_id=raw_run if isinstance(raw_run, str) else None,
        type=str(row["type"]),
        payload=payload,
        created_at=float(row["created_at"]),
    )


def _row_trajectory(row: sqlite3.Row) -> TrajectoryRow:
    """One `trajectory.list` row (U21a). Same nullable-shape discipline as `_row_run`."""
    raw_started = row["started_at"]
    assert isinstance(row["created_at"], int | float) and not isinstance(row["created_at"], bool)
    if raw_started is not None:
        assert isinstance(raw_started, int | float) and not isinstance(raw_started, bool)
    provider = row["provider"]
    model = row["model"]
    return TrajectoryRow(
        run_id=str(row["run_id"]),
        thread_id=str(row["thread_id"]),
        thread_kind=str(row["thread_kind"]),
        state=str(row["state"]),
        created_at=float(row["created_at"]),
        started_at=float(raw_started) if raw_started is not None else None,
        provider=provider if isinstance(provider, str) else None,
        model=model if isinstance(model, str) else None,
        prompt_tokens=int(row["prompt_tokens"]),
        completion_tokens=int(row["completion_tokens"]),
        cached_tokens=int(row["cached_tokens"]),
        step_count=int(row["step_count"]),
    )


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------


class ProtocolStore:
    """Locked SQLite binding for the D04-owned tables (U-D04-1 debt: see the module docstring)."""

    def __init__(self, path: Path | None = None) -> None:
        self._conn = open_state_db(path)
        self._lock = threading.Lock()

    def close(self) -> None:
        """Close the connection; idempotent (same contract as every other store)."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> ProtocolStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- folders -------------------------------------------------------------------------------
    def list_folders(self) -> list[FolderRow]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_FOLDER_COLUMNS} FROM bot_folders"
                " ORDER BY position, created_at, bot_folder_id"
            ).fetchall()
        return [_row_folder(row) for row in rows]

    def get_folder(self, folder_id: str) -> FolderRow | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_FOLDER_COLUMNS} FROM bot_folders WHERE bot_folder_id = ?",
                (folder_id,),
            ).fetchone()
        return None if row is None else _row_folder(row)

    def create_folder(self, name: str, *, position: int = 0) -> FolderRow:
        folder_id = _new_id(FOLDER_ID_PREFIX)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO bot_folders (bot_folder_id, name, position, created_at)"
                " VALUES (?, ?, ?, ?)",
                (folder_id, name, position, _now()),
            )
            row = self._conn.execute(
                f"SELECT {_FOLDER_COLUMNS} FROM bot_folders WHERE bot_folder_id = ?",
                (folder_id,),
            ).fetchone()
        assert row is not None
        return _row_folder(row)

    def rename_folder(self, folder_id: str, name: str) -> FolderRow | None:
        with self._lock, self._conn:
            updated = self._conn.execute(
                "UPDATE bot_folders SET name = ? WHERE bot_folder_id = ?", (name, folder_id)
            ).rowcount
            if updated == 0:
                return None
            row = self._conn.execute(
                f"SELECT {_FOLDER_COLUMNS} FROM bot_folders WHERE bot_folder_id = ?",
                (folder_id,),
            ).fetchone()
        assert row is not None
        return _row_folder(row)

    def delete_folder(self, folder_id: str) -> bool:
        """Delete a folder; the `bots.folder_id` FK is `ON DELETE SET NULL`, so Bots un-file."""
        with self._lock, self._conn:
            removed = self._conn.execute(
                "DELETE FROM bot_folders WHERE bot_folder_id = ?", (folder_id,)
            ).rowcount
        return removed > 0

    # -- groups --------------------------------------------------------------------------------
    def _members(self, group_id: str) -> tuple[str, ...]:
        rows = self._conn.execute(
            "SELECT bot_id FROM chat_group_members WHERE chat_group_id = ?"
            " ORDER BY position, bot_id",
            (group_id,),
        ).fetchall()
        return tuple(str(row["bot_id"]) for row in rows)

    def list_groups(self) -> list[GroupRow]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_GROUP_COLUMNS} FROM chat_groups ORDER BY created_at, chat_group_id"
            ).fetchall()
            return [_row_group(row, self._members(str(row["chat_group_id"]))) for row in rows]

    def get_group(self, group_id: str) -> GroupRow | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_GROUP_COLUMNS} FROM chat_groups WHERE chat_group_id = ?",
                (group_id,),
            ).fetchone()
            if row is None:
                return None
            return _row_group(row, self._members(group_id))

    def create_group(self, name: str) -> GroupRow:
        group_id = _new_id(GROUP_ID_PREFIX)
        stamp = _now()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO chat_groups (chat_group_id, name, created_at, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (group_id, name, stamp, stamp),
            )
            row = self._conn.execute(
                f"SELECT {_GROUP_COLUMNS} FROM chat_groups WHERE chat_group_id = ?",
                (group_id,),
            ).fetchone()
        assert row is not None
        return _row_group(row, ())

    def update_group(self, group_id: str, name: str) -> GroupRow | None:
        with self._lock, self._conn:
            updated = self._conn.execute(
                "UPDATE chat_groups SET name = ?, updated_at = ? WHERE chat_group_id = ?",
                (name, _now(), group_id),
            ).rowcount
            if updated == 0:
                return None
            row = self._conn.execute(
                f"SELECT {_GROUP_COLUMNS} FROM chat_groups WHERE chat_group_id = ?",
                (group_id,),
            ).fetchone()
            assert row is not None
            return _row_group(row, self._members(group_id))

    def threads_in_group(self, group_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM threads WHERE group_id = ?", (group_id,)
            ).fetchone()
        assert row is not None
        return int(row["n"])

    def delete_group(self, group_id: str) -> bool:
        """Delete a group and its member rows (FK cascade). Threads must be absent: the v8
        `threads` CHECK admits no target-less row, so the handler refuses first (spec D5)."""
        with self._lock, self._conn:
            removed = self._conn.execute(
                "DELETE FROM chat_groups WHERE chat_group_id = ?", (group_id,)
            ).rowcount
        return removed > 0

    def add_members(self, group_id: str, bot_ids: list[str]) -> GroupRow | None:
        with self._lock, self._conn:
            row = self._conn.execute(
                f"SELECT {_GROUP_COLUMNS} FROM chat_groups WHERE chat_group_id = ?",
                (group_id,),
            ).fetchone()
            if row is None:
                return None
            position = len(self._members(group_id))
            for offset, bot_id in enumerate(bot_ids):
                self._conn.execute(
                    "INSERT OR IGNORE INTO chat_group_members"
                    " (chat_group_id, bot_id, position) VALUES (?, ?, ?)",
                    (group_id, bot_id, position + offset),
                )
            self._conn.execute(
                "UPDATE chat_groups SET updated_at = ? WHERE chat_group_id = ?",
                (_now(), group_id),
            )
            return _row_group(row, self._members(group_id))

    def remove_members(self, group_id: str, bot_ids: list[str]) -> GroupRow | None:
        with self._lock, self._conn:
            row = self._conn.execute(
                f"SELECT {_GROUP_COLUMNS} FROM chat_groups WHERE chat_group_id = ?",
                (group_id,),
            ).fetchone()
            if row is None:
                return None
            placeholders = ", ".join("?" for _ in bot_ids)
            self._conn.execute(
                f"DELETE FROM chat_group_members WHERE chat_group_id = ?"
                f" AND bot_id IN ({placeholders})",
                (group_id, *bot_ids),
            )
            self._conn.execute(
                "UPDATE chat_groups SET updated_at = ? WHERE chat_group_id = ?",
                (_now(), group_id),
            )
            return _row_group(row, self._members(group_id))

    # -- threads -------------------------------------------------------------------------------
    def _thread_last_seq(self, thread_id: str) -> int:
        row = self._conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS n FROM messages WHERE thread_id = ?", (thread_id,)
        ).fetchone()
        assert row is not None
        return int(row["n"])

    def _thread(self, row: sqlite3.Row) -> ThreadRow:
        return _row_thread(row, self._thread_last_seq(str(row["thread_id"])))

    def list_threads(
        self,
        *,
        kind: str | None = None,
        bot_id: str | None = None,
        group_id: str | None = None,
        repo_id: str | None = None,
        limit: int = PAGE_SIZE_DEFAULT,
    ) -> list[ThreadRow]:
        clauses: list[str] = []
        values: list[object] = []
        for column, value in (
            ("kind", kind),
            ("bot_id", bot_id),
            ("group_id", group_id),
            ("repo_id", repo_id),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                values.append(value)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        values.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_THREAD_COLUMNS} FROM threads{where}"
                " ORDER BY last_message_at IS NULL, last_message_at DESC, created_at DESC,"
                " thread_id LIMIT ?",
                tuple(values),
            ).fetchall()
            return [self._thread(row) for row in rows]

    def get_thread(self, thread_id: str) -> ThreadRow | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_THREAD_COLUMNS} FROM threads WHERE thread_id = ?", (thread_id,)
            ).fetchone()
            if row is None:
                return None
            return self._thread(row)

    def create_thread(
        self,
        kind: str,
        *,
        bot_id: str | None = None,
        group_id: str | None = None,
        repo_id: str | None = None,
        title: str | None = None,
    ) -> ThreadRow:
        thread_id = _new_id(THREAD_ID_PREFIX)
        stamp = _now()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO threads"
                " (thread_id, kind, bot_id, group_id, repo_id, title, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (thread_id, kind, bot_id, group_id, repo_id, title, stamp, stamp),
            )
            row = self._conn.execute(
                f"SELECT {_THREAD_COLUMNS} FROM threads WHERE thread_id = ?", (thread_id,)
            ).fetchone()
        assert row is not None
        return self._thread(row)

    # -- messages ------------------------------------------------------------------------------
    def _next_message_seq(self, thread_id: str) -> int:
        return self._thread_last_seq(thread_id) + 1

    def insert_message(
        self,
        thread_id: str,
        *,
        role: str,
        author_kind: str,
        bot_id: str | None,
        body: str,
        content: dict[str, object] | None = None,
        message_id: str | None = None,
    ) -> MessageRow:
        stamp = _now()
        message_id = message_id or _new_id(MESSAGE_ID_PREFIX)
        content_json = None if content is None else json.dumps(content, ensure_ascii=False)
        with self._lock, self._conn:
            seq = self._next_message_seq(thread_id)
            self._conn.execute(
                f"INSERT INTO messages ({_MESSAGE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    message_id,
                    thread_id,
                    seq,
                    role,
                    author_kind,
                    bot_id,
                    body,
                    content_json,
                    stamp,
                ),
            )
            self._conn.execute(
                "UPDATE threads SET updated_at = ?, last_message_at = ? WHERE thread_id = ?",
                (stamp, stamp, thread_id),
            )
            row = self._conn.execute(
                f"SELECT {_MESSAGE_COLUMNS} FROM messages WHERE message_id = ?", (message_id,)
            ).fetchone()
        assert row is not None
        return _row_message(row)

    def list_messages_before(
        self, thread_id: str, *, before_seq: int | None, limit: int
    ) -> tuple[list[MessageRow], bool]:
        """Backward page: the newest `limit` messages with `seq < before_seq` (ascending order)."""
        ceiling = before_seq if before_seq is not None else 2**62
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_MESSAGE_COLUMNS} FROM messages"
                " WHERE thread_id = ? AND seq < ? ORDER BY seq DESC LIMIT ?",
                (thread_id, ceiling, limit + 1),
            ).fetchall()
        has_more = len(rows) > limit
        page = [_row_message(row) for row in rows[:limit]]
        page.reverse()
        return page, has_more

    def list_messages_after(
        self, thread_id: str, *, after_seq: int, limit: int
    ) -> tuple[list[MessageRow], bool]:
        """Forward page (catch-up): messages with `seq > after_seq`, ascending."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_MESSAGE_COLUMNS} FROM messages"
                " WHERE thread_id = ? AND seq > ? ORDER BY seq ASC LIMIT ?",
                (thread_id, after_seq, limit + 1),
            ).fetchall()
        has_more = len(rows) > limit
        return [_row_message(row) for row in rows[:limit]], has_more

    def last_user_message_at_or_before(self, thread_id: str, when: float) -> MessageRow | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_MESSAGE_COLUMNS} FROM messages"
                " WHERE thread_id = ? AND role = 'user' AND created_at <= ?"
                " ORDER BY seq DESC LIMIT 1",
                (thread_id, when),
            ).fetchone()
        return None if row is None else _row_message(row)

    # -- runs ----------------------------------------------------------------------------------
    def insert_run(
        self,
        thread_id: str,
        bot_id: str,
        *,
        origin: str,
        provider: str | None,
        model: str | None,
    ) -> RunRow:
        """Insert a `queued` run. A second active run for the Bot raises `sqlite3.IntegrityError`
        from `runs_active_per_bot` — the handler maps it to `RUN_BUSY` (spec D7)."""
        run_id = _new_id(RUN_ID_PREFIX)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO runs"
                " (run_id, thread_id, bot_id, state, origin, provider, model, created_at)"
                " VALUES (?, ?, ?, 'queued', ?, ?, ?, ?)",
                (run_id, thread_id, bot_id, origin, provider, model, _now()),
            )
            row = self._conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        assert row is not None
        return _row_run(row)

    def get_run(self, run_id: str) -> RunRow | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return None if row is None else _row_run(row)

    def active_run_for_bot(self, bot_id: str) -> RunRow | None:
        placeholders = ", ".join("?" for _ in RUN_ACTIVE)
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM runs WHERE bot_id = ? AND state IN ({placeholders})"
                " ORDER BY created_at DESC LIMIT 1",
                (bot_id, *sorted(RUN_ACTIVE)),
            ).fetchone()
        return None if row is None else _row_run(row)

    def latest_run_for_thread(self, thread_id: str) -> RunRow | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM runs WHERE thread_id = ?"
                " ORDER BY created_at DESC LIMIT 1",
                (thread_id,),
            ).fetchone()
        return None if row is None else _row_run(row)

    def transition_run(
        self,
        run_id: str,
        state: str,
        *,
        error_code: str | None = None,
        started_at: float | None = None,
        finished_at: float | None = None,
    ) -> RunRow | None:
        """Move a run to `state`, enforcing the transition table; unknown/missing → `None`.

        Raises :class:`StoreStateError` (`INVALID_PARAMS`) for an illegal transition — a caller that
        tries to finish a terminal run twice is a bug, and the store must not swallow it.
        """
        if state not in RUN_STATES:
            raise StoreStateError("INVALID_PARAMS", MSG_RUN_STATE_INVALID)
        with self._lock, self._conn:
            row = self._conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if row is None:
                return None
            current = str(row["state"])
            allowed = _RUN_TRANSITIONS.get(current)
            if allowed is None or state not in allowed:
                raise StoreStateError("INVALID_PARAMS", MSG_RUN_STATE_INVALID)
            self._conn.execute(
                "UPDATE runs SET state = ?, error_code = COALESCE(?, error_code),"
                " started_at = COALESCE(?, started_at),"
                " finished_at = COALESCE(?, finished_at) WHERE run_id = ?",
                (state, error_code, started_at, finished_at, run_id),
            )
            updated = self._conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        assert updated is not None
        return _row_run(updated)

    def interrupt_orphan_runs(self) -> list[tuple[str, str]]:
        """F-10 · Boot sweep: a run cannot survive the kernel that was executing it.

        Runs live in memory (`InMemoryApprovalPark`, the runtime loop). When the kernel restarts,
        anything still `queued` / `running` / `waiting_approval` is **orphaned**: nothing will ever
        advance it. Left alone, the row keeps the thread's `RUN_BUSY` pre-check busy forever, so the
        user cannot start a new turn in that thread — and a stale 待批 card's buttons do nothing.

        So the boot marks them `interrupted`, which is already a terminal state in D01's CHECK, and
        appends a `run.error` row so the thread shows what happened instead of a card that lies.
        Returns `[(run_id, thread_id)]` for the caller's log/summary.
        """
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT run_id, thread_id FROM runs WHERE state IN ('queued', 'running',"
                " 'waiting_approval')"
            ).fetchall()
            orphans = [(str(row[0]), str(row[1])) for row in rows]
            for run_id, _thread_id in orphans:
                self._conn.execute(
                    "UPDATE runs SET state = 'interrupted' WHERE run_id = ?", (run_id,)
                )
        for run_id, thread_id in orphans:
            self.append_event(
                thread_id,
                run_id=run_id,
                event_type="run.error",
                payload={
                    "type": "run.error",
                    "run_id": run_id,
                    "thread_id": thread_id,
                    "code": "INTERNAL",
                    "message": "内核重启，这个回合被中断；重新发一次即可",
                },
            )
        return orphans

    def set_run_model(self, run_id: str, provider: str | None, model: str | None) -> None:
        """Record the provider/model a run **actually resolved** (U16).

        D08 D5 says the run row carries the level that won. Until U16 it did not: `insert_run` wrote
        the Bot's columns, which are usually empty, and the resolution happened later inside
        `NativeRunFactory.build` — so a successful run recorded `NULL/None` and the audit could not
        answer "which model said this". The resolver knows the answer at build time, before the
        first token, and this is where it gets written.

        Unknown run ids are a no-op, for the same reason as `set_run_workspace`: bookkeeping must
        never turn into a run failure.
        """
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE runs SET provider = ?, model = ? WHERE run_id = ?",
                (provider, model, run_id),
            )

    def set_run_workspace(self, run_id: str, worktree_id: str | None) -> None:
        """Record which checkout a run used (V09, `runs.workspace_worktree_id`).

        Written once, when the run resolves its pointer, before the first tool call — the column is
        the **fact** ("this run stood here"), while the sequence of places a future V10 run visits
        lives in ``workspace_moves``. Unknown run ids are a no-op: a cancelled run has nothing to
        record, and failing here would turn bookkeeping into a run failure.
        """
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE runs SET workspace_worktree_id = ? WHERE run_id = ?",
                (worktree_id, run_id),
            )

    def add_usage(
        self, run_id: str, *, prompt_tokens: int, completion_tokens: int, cached_tokens: int
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO usage"
                " (usage_id, run_id, prompt_tokens, completion_tokens, cached_tokens,"
                "  cost_micros, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
                (
                    _new_id("usg_"),
                    run_id,
                    prompt_tokens,
                    completion_tokens,
                    cached_tokens,
                    _now(),
                ),
            )

    def usage_for_run(self, run_id: str) -> UsageRow | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(prompt_tokens), 0) AS p,"
                " COALESCE(SUM(completion_tokens), 0) AS c,"
                " COALESCE(SUM(cached_tokens), 0) AS k,"
                " COALESCE(SUM(cost_micros), 0) AS m FROM usage WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        prompt = int(row["p"])
        completion = int(row["c"])
        cached = int(row["k"])
        cost = int(row["m"])
        if prompt == 0 and completion == 0 and cached == 0:
            return None
        return UsageRow(
            prompt_tokens=prompt,
            completion_tokens=completion,
            cached_tokens=cached,
            cost_micros=cost,
        )

    # -- U21a (issue #145): the trajectory substrate -------------------------------------------
    def record_run_input(self, run_id: str, snapshot_json: str) -> bool:
        """Store the one snapshot a run **saw** (`run_inputs`, written once).

        ``ON CONFLICT DO NOTHING`` is the "one row, written once" rule at the data layer: a second
        call from a retried factory can never rewrite the evidence of the first. An unknown
        ``run_id`` is a no-op (`False`) for the same reason `set_run_model` is: bookkeeping must
        never turn into a run failure. Real storage errors still raise — losing the evidence must
        not look like success.
        """
        with self._lock, self._conn:
            present = self._conn.execute(
                "SELECT 1 FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            if present is None:
                return False
            # `INSERT OR IGNORE` (not `ON CONFLICT`) because SQLite down to 3.15 must understand
            # this statement — the repo's floor is 3.15, and the UPSERT clause needs 3.24. The
            # pre-check above already guarantees the FK target exists, so IGNORE can only mean
            # "this run already has its snapshot".
            self._conn.execute(
                "INSERT OR IGNORE INTO run_inputs (run_id, snapshot_json, created_at)"
                " VALUES (?, ?, ?)",
                (run_id, snapshot_json, _now()),
            )
        return True

    def get_run_input(self, run_id: str) -> str | None:
        """The stored snapshot JSON for a run, or `None` when this run has no `run_inputs` row.

        `None` is the honest answer for **older runs** (before v14) and for runs that never reached
        the runtime: U21a §4.2 freezes it as `input: null`, never an invented snapshot.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT snapshot_json FROM run_inputs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return None if row is None else str(row["snapshot_json"])

    def list_events_for_run(self, run_id: str) -> list[EventRow]:
        """A run's persisted events in `seq` order (the `steps` half of `trajectory.get`)."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_EVENT_COLUMNS} FROM events WHERE run_id = ? ORDER BY seq",
                (run_id,),
            ).fetchall()
        return [_row_event(row) for row in rows]

    def list_trajectory_page(
        self,
        bot_id: str,
        *,
        before: tuple[float, str] | None = None,
        limit: int,
        since: float | None = None,
        until: float | None = None,
    ) -> tuple[list[TrajectoryRow], bool]:
        """One newest-first page of a Bot's runs (U21a §4.1), keyset-paged.

        ``before`` is the `(created_at, run_id)` of the previous page's last row. Keyset, not
        offset: the trajectory table grows at the **head** (every new run), so an offset window
        would repeat rows on page two. Ordering is `created_at` because `started_at` is NULL for a
        queued run and a paging key must never be NULL.

        ``since`` / ``until`` are U21b's additive **time window** (closed interval on
        `created_at`, so `null` on either side means "no bound"): the export frame needs "the runs
        between these two instants", and expressing that as a filter here keeps the SQL in one
        place instead of making the RPC re-implement the keyset walk. Both default to `None`, so
        `trajectory.list` is byte-for-byte the pre-U21b query.
        """
        created_before, run_before = before if before is not None else (None, None)
        with self._lock:
            rows = self._conn.execute(
                "SELECT r.run_id, r.thread_id, t.kind AS thread_kind, r.state,"
                " r.created_at, r.started_at, r.provider, r.model,"
                " COALESCE(u.prompt_tokens, 0) AS prompt_tokens,"
                " COALESCE(u.completion_tokens, 0) AS completion_tokens,"
                " COALESCE(u.cached_tokens, 0) AS cached_tokens,"
                " COALESCE(ev.total, 0) + COALESCE(ev.turns, 0)"
                "   + (CASE WHEN ri.run_id IS NULL THEN 0 ELSE 1 END) AS step_count"
                " FROM runs AS r"
                " JOIN threads AS t ON t.thread_id = r.thread_id"
                " LEFT JOIN ("
                "   SELECT run_id, SUM(prompt_tokens) AS prompt_tokens,"
                "          SUM(completion_tokens) AS completion_tokens,"
                "          SUM(cached_tokens) AS cached_tokens"
                "   FROM usage GROUP BY run_id"
                " ) AS u ON u.run_id = r.run_id"
                " LEFT JOIN ("
                "   SELECT run_id, COUNT(*) AS total,"
                "          SUM(CASE WHEN type = 'turn.done' THEN 1 ELSE 0 END) AS turns"
                "   FROM events WHERE run_id IS NOT NULL GROUP BY run_id"
                " ) AS ev ON ev.run_id = r.run_id"
                " LEFT JOIN run_inputs AS ri ON ri.run_id = r.run_id"
                " WHERE r.bot_id = ? AND ("
                "   ? IS NULL OR r.created_at < ? OR (r.created_at = ? AND r.run_id < ?)"
                " ) AND (? IS NULL OR r.created_at >= ?) AND (? IS NULL OR r.created_at <= ?)"
                " ORDER BY r.created_at DESC, r.run_id DESC LIMIT ?",
                (
                    bot_id,
                    created_before,
                    created_before,
                    created_before,
                    run_before,
                    since,
                    since,
                    until,
                    until,
                    limit + 1,
                ),
            ).fetchall()
        has_more = len(rows) > limit
        return [_row_trajectory(row) for row in rows[:limit]], has_more

    # -- events --------------------------------------------------------------------------------
    def append_event(
        self,
        thread_id: str,
        *,
        run_id: str | None,
        event_type: str,
        payload: dict[str, object],
    ) -> EventRow:
        """Persist one runtime event with the next per-thread `seq` (publish happens after)."""
        stamp = _now()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS n FROM events WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            assert row is not None
            seq = int(row["n"]) + 1
            event_id = _new_id(EVENT_ID_PREFIX)
            self._conn.execute(
                "INSERT INTO events"
                " (event_id, thread_id, seq, run_id, type, payload_json, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    event_id,
                    thread_id,
                    seq,
                    run_id,
                    event_type,
                    json.dumps(payload, ensure_ascii=False),
                    stamp,
                ),
            )
        return EventRow(
            event_id=event_id,
            thread_id=thread_id,
            seq=seq,
            run_id=run_id,
            type=event_type,
            payload=payload,
            created_at=stamp,
        )

    def list_events(self, thread_id: str, *, after_seq: int = 0) -> list[EventRow]:
        """Read a thread's persisted events (used by tests and R06's replay)."""
        page, _ = self.list_events_page(thread_id, after_seq=after_seq, limit=2**31 - 1)
        return page

    def list_events_page(
        self, thread_id: str, *, after_seq: int, limit: int
    ) -> tuple[list[EventRow], bool]:
        """Forward page over `events` (D04b `thread.events`): `seq > after_seq`, ascending.

        Same contract as :meth:`list_messages_after`: the caller asks for `limit` and learns whether
        more rows exist. The rows are the **persisted** ones — this read never synthesizes an event,
        and a page reads exactly what the executor wrote before publishing (D19 rule 1).
        """
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_EVENT_COLUMNS} FROM events"
                " WHERE thread_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (thread_id, after_seq, limit + 1),
            ).fetchall()
        has_more = len(rows) > limit
        return [_row_event(row) for row in rows[:limit]], has_more

    # -- approvals / tool calls ----------------------------------------------------------------
    def insert_approval(
        self,
        run_id: str,
        *,
        call_id: str,
        mode: str | None = None,
        approval_id: str | None = None,
    ) -> str:
        """Persist one parked ask; the id is R05's deterministic `approval_id_for(run, call)` when
        given, so the DB row and the park's pending ask are the same identity."""
        identifier = approval_id or _new_id(APPROVAL_ID_PREFIX)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO approvals"
                " (approval_id, run_id, tool_call_id, mode, requested_at)"
                " VALUES (?, ?, NULL, ?, ?)",
                (identifier, run_id, mode, _now()),
            )
        return identifier

    def decide_approval(
        self,
        approval_id: str,
        *,
        decision: str,
        decided_at: float,
        decided_by: str,
    ) -> bool:
        """Record the human decision on the ask (R05's `ApprovalDecision.to_row` semantics)."""
        with self._lock, self._conn:
            updated = self._conn.execute(
                "UPDATE approvals SET decision = ?, decided_at = ?, decided_by = ?"
                " WHERE approval_id = ?",
                (decision, decided_at, decided_by, approval_id),
            ).rowcount
        return updated > 0

    def approvals_for_run(self, run_id: str) -> list[ApprovalRow]:
        """Every parked ask of one run, in request order (U21b §4: the `ask` step's decision).

        Read-only and additive: the `ask` event keeps the question (and `approval_id`), this row
        keeps the answer. A run that parked nothing answers `[]`; an ask whose row was deleted
        simply finds no match, which the frame renders as `decision: null` — never as "allowed".
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT approval_id, run_id, decision, decided_at, decided_by"
                " FROM approvals WHERE run_id = ? ORDER BY requested_at, approval_id",
                (run_id,),
            ).fetchall()
        return [
            ApprovalRow(
                approval_id=str(row["approval_id"]),
                run_id=str(row["run_id"]),
                decision=None if row["decision"] is None else str(row["decision"]),
                decided_at=None if row["decided_at"] is None else float(row["decided_at"]),
                decided_by=None if row["decided_by"] is None else str(row["decided_by"]),
            )
            for row in rows
        ]

    def record_tool_call(
        self,
        run_id: str,
        *,
        call_id: str,
        name: str,
        input_json: dict[str, object],
        state: str,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO tool_calls"
                " (tool_call_id, run_id, call_id, name, input_json, state, started_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    _new_id(TOOL_CALL_ID_PREFIX),
                    run_id,
                    call_id,
                    name,
                    json.dumps(input_json, ensure_ascii=False),
                    state,
                    _now(),
                ),
            )

    def finish_tool_call(
        self,
        run_id: str,
        *,
        call_id: str,
        state: str,
        result: dict[str, object] | None,
        output_bytes: int,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE tool_calls SET state = ?, result_json = ?, output_bytes = ?,"
                " finished_at = ? WHERE run_id = ? AND call_id = ?",
                (
                    state,
                    None if result is None else json.dumps(result, ensure_ascii=False),
                    output_bytes,
                    _now(),
                    run_id,
                    call_id,
                ),
            )

    # -- sessions ------------------------------------------------------------------------------
    def get_session_for_thread(
        self, thread_id: str, bot_id: str | None = None
    ) -> SessionRow | None:
        clauses = ["thread_id = ?"]
        values: list[object] = [thread_id]
        if bot_id is not None:
            clauses.append("bot_id = ?")
            values.append(bot_id)
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_SESSION_COLUMNS} FROM sessions WHERE {' AND '.join(clauses)}"
                " ORDER BY updated_at DESC LIMIT 1",
                tuple(values),
            ).fetchone()
        return None if row is None else _row_session(row)

    def ensure_session(self, thread_id: str, bot_id: str) -> SessionRow:
        existing = self.get_session_for_thread(thread_id, bot_id)
        if existing is not None:
            return existing
        session_id = _new_id(SESSION_ID_PREFIX)
        stamp = _now()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO sessions"
                " (session_id, thread_id, bot_id, state, created_at, updated_at)"
                " VALUES (?, ?, ?, 'active', ?, ?)",
                (session_id, thread_id, bot_id, stamp, stamp),
            )
            row = self._conn.execute(
                f"SELECT {_SESSION_COLUMNS} FROM sessions WHERE session_id = ?", (session_id,)
            ).fetchone()
        assert row is not None
        return _row_session(row)

    def set_session_state(self, thread_id: str, bot_id: str, state: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE sessions SET state = ?, updated_at = ? WHERE thread_id = ? AND bot_id = ?",
                (state, _now(), thread_id, bot_id),
            )

    # -- bot profile (the one `bots` write D04a's store does not expose) ------------------------
    def update_bot_profile(self, bot_id: str, fields: dict[str, object]) -> bool:
        """Write the mutable v10 profile columns; unknown keys are a programming error.

        `permission`/`folder` go through here as plain values: `bot.update` validates them at the
        protocol edge (`domain.protocol.require_permission` / folder existence) before calling.
        D09 adds `role`; a value the domain does not know is a programming error (the handler
        already answered `INVALID_PARAMS`), so it raises here instead of persisting a third state.
        `name` is deliberately absent — rename must use `BotStore.rename` so its global name
        collision rule stays in one place.
        """
        unknown = set(fields) - set(_BOT_PROFILE_COLUMNS)
        if unknown:
            raise ValueError(f"unknown bot profile columns: {sorted(unknown)}")
        if "role" in fields and bot_role_parse(fields["role"]) is None:
            raise ValueError("role must be manager or worker")
        if not fields:
            return True
        assignments = ", ".join(f"{column} = ?" for column in fields)
        with self._lock, self._conn:
            updated = self._conn.execute(
                f"UPDATE bots SET {assignments} WHERE bot_id = ?",
                (*fields.values(), bot_id),
            ).rowcount
        return updated > 0

    # -- remote accounts (delete path; the upsert is D04a's store) ------------------------------
    def delete_remote_account(self, account_id: str) -> bool:
        with self._lock, self._conn:
            removed = self._conn.execute(
                "DELETE FROM remote_accounts WHERE account_id = ?", (account_id,)
            ).rowcount
        return removed > 0


# ---------------------------------------------------------------------------
# Settings file store (D17: JSON, 0600, atomic; no schema change)
# ---------------------------------------------------------------------------


class SettingsStore:
    """`<state root>/settings.json` (D17). Absent/corrupt file degrades to the defaults."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = (state_root() / SETTINGS_FILE) if path is None else path

    @property
    def path(self) -> Path:
        return self._path

    def read(self) -> Settings:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return DEFAULT_SETTINGS
        if not isinstance(raw, dict):
            return DEFAULT_SETTINGS
        return settings_from_mapping(raw)

    def write(self, settings: Settings) -> None:
        # `to_storage()` (U28): keep the derived `approvalRulesError` diagnosis out of the file;
        # `settings.get` still sends it while the stored `approvalRules` value is invalid.
        payload = json.dumps(settings.to_storage(), ensure_ascii=False, sort_keys=True) + "\n"
        atomic_write(self._path, payload.encode("utf-8"))
        self._path.chmod(FILE_MODE)


__all__ = [
    "APPROVAL_ID_PREFIX",
    "EVENT_ID_PREFIX",
    "FOLDER_ID_PREFIX",
    "GROUP_ID_PREFIX",
    "MESSAGE_ID_PREFIX",
    "RUN_ID_PREFIX",
    "SESSION_ID_PREFIX",
    "SETTINGS_FILE",
    "THREAD_ID_PREFIX",
    "TOOL_CALL_ID_PREFIX",
    "EventRow",
    "FolderRow",
    "GroupRow",
    "MessageRow",
    "ProtocolStore",
    "RunRow",
    "SessionRow",
    "SettingsStore",
    "StoreStateError",
    "ThreadRow",
    "UsageRow",
    "new_approval_id",
    "new_message_id",
]
