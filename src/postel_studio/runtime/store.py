"""The run-store seam: what a session must persist, and what it reads back (R06, doc 16 §6).

The runtime never touches SQLite (doc 16 §1). R06 keeps that literal: this module freezes the
:class:`RunStore` protocol and the frozen value objects it exchanges, and it imports **no** IO — the
only implementation that touches the database and the transcript file is
:mod:`postel_studio.storage.run_store` (the single registered IO file of this slice).

What the seam guarantees, and why each guarantee lives in the protocol rather than in the binding:

* **`seq` belongs to the store.** Doc 16 §2 and schema v8 §1 (principle 5): events and messages are
  ordered per thread by a store-assigned integer, so a runtime event is position-free and
  replayable. The caller supplies only a stable *idempotency key* (its stream position), never
  a `seq`.
* **Transcript on disk + index in the DB.** The transcript is the append-only message log; the DB is
  its index (doc 16 §6). This module models both sides (:class:`StoredMessage`,
  :class:`TranscriptReload`) so "reload equals stored" is an assertion about data, not about SQL.
* **Checkpoints make resume honest.** A checkpoint is the anchor of a resumable run
  (:class:`Checkpoint`). Resume is defined as "the recorded messages up to ``message_seq``",
  which is what keeps a torn tail from being replayed (R06 D7/D8).
* **Compaction is recorded, never silent.** :class:`CompactionRecord` is the persisted evidence that
  older turns were replaced by a summary: which messages were dropped, what the summary was, and
  which budget it was built for. The raw transcript is not touched (R06 D9/D10).

Typed failures (no new protocol error code — there is no surface yet, R06 D11):
:class:`StoreError` and its subclasses. The DB binding maps `sqlite3` failures onto them; tests can
raise them from a wrapping store to prove the recorder fails loudly instead of claiming success.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal, Protocol, cast

from postel_studio.runtime.contract import Message, MessageRole, RunOrigin, ToolCallRef
from postel_studio.runtime.events import AgentRuntimeEvent, Usage

#: The run states doc 16 §7 defines. R06 only *persists* and *recovers* them; the scheduler that
#: claims and dispatches runs is R08.
type RunState = Literal[
    "queued", "running", "waiting_approval", "done", "failed", "cancelled", "interrupted"
]
#: One active session per thread (doc 16 §6). `interrupted` is a recovered session that is still
#: resumable — `resume()` moves it back to `active`.
type SessionState = Literal["active", "closed", "interrupted"]
#: Checkpoint labels. `run-start` anchors the pre-run history, `turn` follows each completed round,
#: `terminal` is written after the run's terminal event and is the resume anchor of a finished run.
type CheckpointLabel = Literal["run-start", "turn", "terminal"]

ACTIVE_RUN_STATES: tuple[RunState, ...] = ("queued", "running", "waiting_approval")
TERMINAL_RUN_STATES: tuple[RunState, ...] = ("done", "failed", "cancelled", "interrupted")


class StoreError(RuntimeError):
    """Base class for persistence failures the runtime understands (R06 D11)."""


class SeqConflictError(StoreError):
    """The store could not allocate a free per-thread ``seq`` (retries exhausted)."""


class SessionNotFoundError(StoreError):
    """No session exists for the requested thread."""


class SessionClosedError(StoreError):
    """The session was closed; closing is terminal for that session (R06 D6)."""


class RunNotFoundError(StoreError):
    """No run row exists for the requested id."""


class CheckpointMismatchError(StoreError):
    """A checkpoint does not match the persisted state, so a resume would be a guess.

    Raised instead of silently clamping (R06-A10): if ``message_seq`` points past the last stored
    message, the checkpoint was written against a different/lost transcript and resuming from it
    would fabricate history.
    """

    def __init__(self, message: str, *, thread_id: str, checkpoint_id: str = "") -> None:
        super().__init__(message)
        self.thread_id = thread_id
        self.checkpoint_id = checkpoint_id


# ---------------------------------------------------------------------------
# Frozen value objects (the vocabulary of the seam)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class UsageTotals:
    """Cumulative token accounting carried by a checkpoint (doc 16 §2's `usage` semantics)."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    cost_micros: int = 0

    def add(self, usage: Usage, *, cost_micros: int | None = None) -> UsageTotals:
        """Add one round's usage; ``cost_micros`` overrides the usage's own estimate when given."""
        micros = cost_micros
        if micros is None:
            estimate = usage.cost_estimate
            micros = 0 if estimate is None else round(estimate * 1_000_000)
        return UsageTotals(
            prompt_tokens=self.prompt_tokens + usage.prompt_tokens,
            completion_tokens=self.completion_tokens + usage.completion_tokens,
            cached_tokens=self.cached_tokens + usage.cached_tokens,
            cost_micros=self.cost_micros + micros,
        )

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def to_json(self) -> dict[str, int]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "cached_tokens": self.cached_tokens,
            "cost_micros": self.cost_micros,
        }

    @classmethod
    def from_json(cls, payload: object) -> UsageTotals:
        if not isinstance(payload, dict):
            return cls()
        return cls(
            prompt_tokens=_json_int(payload.get("prompt_tokens")),
            completion_tokens=_json_int(payload.get("completion_tokens")),
            cached_tokens=_json_int(payload.get("cached_tokens")),
            cost_micros=_json_int(payload.get("cost_micros")),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredEvent:
    """One persisted event row: the position-free runtime event plus its per-thread ``seq``."""

    event_id: str
    thread_id: str
    seq: int
    run_id: str | None
    event: AgentRuntimeEvent
    created_at: float

    @property
    def type(self) -> str:
        return self.event.type


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredMessage:
    """One message row: the provider-neutral message plus its per-thread ``seq`` and id.

    ``seq`` is the message-space counter (independent of the event-space counter, D2); the
    transcript line carries it too, which is what makes "reload equals stored" comparable.
    """

    message_id: str
    thread_id: str
    seq: int
    run_id: str | None
    message: Message
    created_at: float

    @property
    def role(self) -> str:
        return self.message.role


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredUsage:
    """One `usage` row: a single model round's token accounting (doc 18 §3.1)."""

    usage_id: str
    run_id: str
    usage: Usage
    cost_micros: int
    created_at: float


@dataclass(frozen=True, slots=True, kw_only=True)
class RunRecord:
    """One `runs` row, decoded."""

    run_id: str
    thread_id: str
    bot_id: str
    state: RunState
    origin: str
    provider: str | None
    model: str | None
    error_code: str | None
    created_at: float
    started_at: float | None
    finished_at: float | None

    @property
    def active(self) -> bool:
        return self.state in ACTIVE_RUN_STATES


@dataclass(frozen=True, slots=True, kw_only=True)
class RunStart:
    """What the recorder knows when it registers a run (before the first event)."""

    run_id: str
    thread_id: str
    bot_id: str
    origin: RunOrigin
    provider: str
    model: str
    workspace_state: str = "unknown"
    commit: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkspaceSnapshot:
    """The worktree facts a checkpoint records (the real worktree state machine is R08's)."""

    state: str = "unknown"
    commit: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class CompactionRecord:
    """The persisted evidence that older turns were replaced by a summary (R06 D9/D10).

    ``dropped_seqs`` names **every** message that is no longer in the prompt; ``retained_seqs``
    names the ones that are. Together they account for the whole history, so "no silent history
    loss" is a set equality, not a promise.
    """

    summary: str
    summary_message: Message
    dropped_seqs: tuple[int, ...]
    retained_seqs: tuple[int, ...]
    budget_tokens: int
    estimated_tokens: int
    tool_truncations: int
    recent_turns: int
    created_at: float

    @property
    def dropped_count(self) -> int:
        return len(self.dropped_seqs)

    def to_json(self) -> dict[str, object]:
        return {
            "summary": self.summary,
            "summary_message": message_to_json(self.summary_message),
            "dropped_seqs": list(self.dropped_seqs),
            "retained_seqs": list(self.retained_seqs),
            "budget_tokens": self.budget_tokens,
            "estimated_tokens": self.estimated_tokens,
            "tool_truncations": self.tool_truncations,
            "recent_turns": self.recent_turns,
            "created_at": self.created_at,
        }

    @classmethod
    def from_json(cls, payload: object) -> CompactionRecord | None:
        if not isinstance(payload, dict):
            return None
        summary_message = message_from_json(payload.get("summary_message"))
        summary = payload.get("summary")
        if summary_message is None or not isinstance(summary, str):
            return None
        return cls(
            summary=summary,
            summary_message=summary_message,
            dropped_seqs=_json_ints(payload.get("dropped_seqs")),
            retained_seqs=_json_ints(payload.get("retained_seqs")),
            budget_tokens=_json_int(payload.get("budget_tokens")),
            estimated_tokens=_json_int(payload.get("estimated_tokens")),
            tool_truncations=_json_int(payload.get("tool_truncations")),
            recent_turns=_json_int(payload.get("recent_turns")),
            created_at=_json_float(payload.get("created_at")),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Checkpoint:
    """A resumable anchor: the recorded history/event position plus the run's accounting."""

    checkpoint_id: str
    thread_id: str
    run_id: str | None
    label: CheckpointLabel
    message_seq: int
    event_seq: int
    turn_index: int
    usage: UsageTotals
    worktree_state: str
    commit: str | None
    compaction: CompactionRecord | None
    created_at: float

    def to_json(self) -> dict[str, object]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "thread_id": self.thread_id,
            "run_id": self.run_id,
            "label": self.label,
            "message_seq": self.message_seq,
            "event_seq": self.event_seq,
            "turn_index": self.turn_index,
            "usage": self.usage.to_json(),
            "worktree_state": self.worktree_state,
            "commit": self.commit,
            "compaction": None if self.compaction is None else self.compaction.to_json(),
            "created_at": self.created_at,
        }

    @classmethod
    def from_json(cls, payload: object) -> Checkpoint | None:
        if not isinstance(payload, dict):
            return None
        checkpoint_id = payload.get("checkpoint_id")
        thread_id = payload.get("thread_id")
        label = payload.get("label")
        if not isinstance(checkpoint_id, str) or not isinstance(thread_id, str):
            return None
        if label not in ("run-start", "turn", "terminal"):
            return None
        run_id = payload.get("run_id")
        commit = payload.get("commit")
        return cls(
            checkpoint_id=checkpoint_id,
            thread_id=thread_id,
            run_id=run_id if isinstance(run_id, str) else None,
            label=label,
            message_seq=_json_int(payload.get("message_seq")),
            event_seq=_json_int(payload.get("event_seq")),
            turn_index=_json_int(payload.get("turn_index")),
            usage=UsageTotals.from_json(payload.get("usage")),
            worktree_state=str(payload.get("worktree_state") or "unknown"),
            commit=commit if isinstance(commit, str) else None,
            compaction=CompactionRecord.from_json(payload.get("compaction")),
            created_at=_json_float(payload.get("created_at")),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionRecord:
    """One `sessions` row, decoded. ``last_checkpoint`` is the materialised fast path (D7)."""

    session_id: str
    thread_id: str
    bot_id: str
    state: SessionState
    transcript_path: str | None
    last_checkpoint: Checkpoint | None
    created_at: float
    updated_at: float


@dataclass(frozen=True, slots=True, kw_only=True)
class QuarantinedLine:
    """One transcript line that could not be decoded (content is never echoed, only its length)."""

    line_number: int
    reason: str
    text_length: int


@dataclass(frozen=True, slots=True, kw_only=True)
class TranscriptReload:
    """The tolerant read of the JSONL transcript, compared against the DB index (R06-A3/A6).

    ``records`` are all decodable lines in file order; ``prefix_records`` stops before the first
    quarantined line (the honest "valid prefix"). ``consistent`` means the prefix equals the index
    messages and no anomaly was observed. ``anomalies`` are stable tokens (``missing_file``,
    ``mid_file_corruption``, ``torn_tail``, ``missing_from_index``, ``missing_from_transcript``,
    ``seq_gap``, ``thread_mismatch``) — never raw content.
    """

    thread_id: str
    path: str | None
    records: tuple[StoredMessage, ...]
    prefix_records: tuple[StoredMessage, ...]
    quarantined: tuple[QuarantinedLine, ...]
    torn_tail: bool
    index_message_count: int
    anomalies: tuple[str, ...]

    @property
    def consistent(self) -> bool:
        return not self.anomalies and not self.quarantined


@dataclass(frozen=True, slots=True, kw_only=True)
class ThreadSnapshot:
    """Everything stored for one thread, decoded (what a resume/UI read path needs)."""

    thread_id: str
    session: SessionRecord | None
    runs: tuple[RunRecord, ...]
    events: tuple[StoredEvent, ...]
    messages: tuple[StoredMessage, ...]
    last_checkpoint: Checkpoint | None
    transcript: TranscriptReload | None = None

    @property
    def active_run(self) -> RunRecord | None:
        for run in reversed(self.runs):
            if run.active:
                return run
        return None


@dataclass(frozen=True, slots=True, kw_only=True)
class RecoveryReport:
    """What a boot-time `recover()` changed and what it could not trust (R06 D8)."""

    recovered: tuple[RunRecord, ...] = ()
    sessions_marked: tuple[str, ...] = ()
    healed_messages: int = 0
    quarantined: tuple[QuarantinedLine, ...] = ()
    unanchored: tuple[int, ...] = ()
    anomalies: tuple[str, ...] = ()

    def __add__(self, other: RecoveryReport) -> RecoveryReport:
        return RecoveryReport(
            recovered=self.recovered + other.recovered,
            sessions_marked=self.sessions_marked + other.sessions_marked,
            healed_messages=self.healed_messages + other.healed_messages,
            quarantined=self.quarantined + other.quarantined,
            unanchored=self.unanchored + other.unanchored,
            anomalies=self.anomalies + other.anomalies,
        )


# ---------------------------------------------------------------------------
# JSON helpers shared by the value objects (and by the storage binding)
# ---------------------------------------------------------------------------


def message_to_json(message: Message) -> dict[str, object]:
    """Provider-neutral message → the frozen JSON shape used by the index and the transcript."""
    return {
        "role": message.role,
        "content": message.content,
        "tool_call_id": message.tool_call_id,
        "name": message.name,
        "tool_calls": [
            {"id": call.id, "name": call.name, "arguments": call.arguments}
            for call in message.tool_calls
        ],
    }


def message_from_json(payload: object) -> Message | None:
    """Frozen JSON shape → :class:`Message`; ``None`` (never an exception) on a bad shape.

    Callers on the read path quarantine a bad line/row instead of crashing: a hand-edited or
    half-written row must not take the session down (R06-A6).
    """
    if not isinstance(payload, dict):
        return None
    role = payload.get("role")
    content = payload.get("content")
    if role not in ("system", "user", "assistant", "tool") or not isinstance(content, str):
        return None
    tool_call_id = payload.get("tool_call_id")
    name = payload.get("name")
    if tool_call_id is not None and not isinstance(tool_call_id, str):
        return None
    if name is not None and not isinstance(name, str):
        return None
    raw_calls = payload.get("tool_calls")
    calls: list[ToolCallRefLike] = []
    if raw_calls is not None:
        if not isinstance(raw_calls, list):
            return None
        for item in raw_calls:
            if not isinstance(item, dict):
                return None
            call_id = item.get("id")
            call_name = item.get("name")
            arguments = item.get("arguments")
            if not isinstance(call_id, str) or not isinstance(call_name, str):
                return None
            if not isinstance(arguments, str):
                return None
            calls.append((call_id, call_name, arguments))
    return build_message(role, content, tool_call_id, name, tuple(calls))


type ToolCallRefLike = tuple[str, str, str]


def build_message(
    role: str,
    content: str,
    tool_call_id: str | None,
    name: str | None,
    calls: tuple[ToolCallRefLike, ...],
) -> Message:
    """Construct a :class:`Message` from decoded primitives (kept here so mypy stays strict)."""
    if role not in ("system", "user", "assistant", "tool"):
        raise ValueError(f"not a message role: {role!r}")
    return Message(
        role=_message_role(role),
        content=content,
        tool_call_id=tool_call_id,
        name=name,
        tool_calls=tuple(
            ToolCallRef(id=call[0], name=call[1], arguments=call[2]) for call in calls
        ),
    )


def _message_role(role: str) -> MessageRole:
    if role not in ("system", "user", "assistant", "tool"):
        raise ValueError(f"not a message role: {role!r}")
    return cast(MessageRole, role)


def derive_row_id(prefix: str, *parts: str) -> str:
    """Deterministic, collision-resistant row id from the caller's idempotency key (D3).

    The id is a pure function of stable inputs, which is what makes a replayed append a no-op: the
    second insert conflicts on the primary key and the store returns the original row (and `seq`).
    """
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return f"{prefix}_{digest[:24]}"


def _json_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0
    return int(value)


def _json_float(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    return float(value)


def _json_ints(value: object) -> tuple[int, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(
        int(item) for item in value if isinstance(item, int) and not isinstance(item, bool)
    )


# ---------------------------------------------------------------------------
# The protocol
# ---------------------------------------------------------------------------


class RunStore(Protocol):
    """Persistence seam injected into :class:`~postel_studio.runtime.session.SessionRunner`.

    Structural on purpose: tests wrap the real binding with a fault-injecting store without
    inheriting from it, and R08 can supply a different binding later without touching the runtime.
    Every method is synchronous: persistence is a local SQLite/file write and the recorder awaits
    nothing but the event stream.
    """

    def create_session(self, thread_id: str, bot_id: str) -> SessionRecord:
        """Ensure the thread's session exists and return it (idempotent, one per thread)."""
        ...

    def get_session(self, thread_id: str) -> SessionRecord | None:
        """The thread's session, or ``None`` when it has none."""
        ...

    def close_session(self, thread_id: str) -> SessionRecord:
        """Close the thread's session (terminal for that session; raises when absent)."""
        ...

    def activate_session(self, thread_id: str) -> SessionRecord:
        """Mark the session `active` again (resume re-activates a recovered/interrupted session)."""
        ...

    def read_thread(self, thread_id: str) -> ThreadSnapshot:
        """Read the whole thread: session, runs, events, messages and the checkpoint anchor."""
        ...

    def reload_transcript(self, thread_id: str) -> TranscriptReload:
        """Tolerantly read the JSONL transcript and compare it with the index (R06-A3/A6)."""
        ...

    def start_run(self, start: RunStart) -> RunRecord:
        """Register a run as ``running`` (idempotent for a replayed run id)."""
        ...

    def finish_run(
        self, run_id: str, state: RunState, *, error_code: str | None = None
    ) -> RunRecord:
        """Set a run's terminal state (never back to an active state; idempotent on replay)."""
        ...

    def append_event(self, event: AgentRuntimeEvent, *, key: str) -> StoredEvent:
        """Append one event with a store-assigned per-thread ``seq`` (idempotent by ``key``)."""
        ...

    def append_message(
        self,
        thread_id: str,
        message: Message,
        *,
        key: str,
        run_id: str | None = None,
    ) -> StoredMessage:
        """Append one message to the JSONL transcript and the index (idempotent by ``key``)."""
        ...

    def append_usage(
        self,
        run_id: str,
        usage: Usage,
        *,
        key: str,
        cost_estimate: float | None = None,
    ) -> StoredUsage:
        """Append one round's usage row (idempotent by ``key``)."""
        ...

    def save_checkpoint(self, checkpoint: Checkpoint) -> Checkpoint:
        """Materialise a checkpoint into the session/run rows and append its audit event."""
        ...

    def recover(self, *, thread_id: str | None = None) -> RecoveryReport:
        """Reconcile the transcript and mark orphaned runs ``interrupted`` (idempotent, D8)."""
        ...

    def close(self) -> None:
        """Release the binding's resources (the store stays readable through its files)."""
        ...


__all__ = [
    "ACTIVE_RUN_STATES",
    "TERMINAL_RUN_STATES",
    "Checkpoint",
    "CheckpointLabel",
    "CheckpointMismatchError",
    "CompactionRecord",
    "QuarantinedLine",
    "RecoveryReport",
    "RunNotFoundError",
    "RunRecord",
    "RunStart",
    "RunState",
    "RunStore",
    "SeqConflictError",
    "SessionClosedError",
    "SessionNotFoundError",
    "SessionRecord",
    "SessionState",
    "StoreError",
    "StoredEvent",
    "StoredMessage",
    "StoredUsage",
    "ThreadSnapshot",
    "TranscriptReload",
    "UsageTotals",
    "WorkspaceSnapshot",
    "build_message",
    "derive_row_id",
    "message_from_json",
    "message_to_json",
]
