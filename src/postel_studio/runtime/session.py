"""Session lifecycle, the recording tee and checkpoint-scoped resume (R06 D6–D13).

This is the orchestration layer the runtime was missing: it turns a live event stream into a
durable session, and a durable session back into the history the next run should see. Everything
IO-shaped is delegated to the injected :class:`~postel_studio.runtime.store.RunStore`; this module
imports only pure runtime modules and the standard library.

The three entry points:

* :meth:`SessionRunner.create_session` / :meth:`~SessionRunner.close_session` — the lifecycle
  (idempotent create per thread, terminal close; a recovered `interrupted` session is
  re-activated by :meth:`~SessionRunner.resume`);
* :meth:`SessionRunner.record_run` — a transparent async tee around the runtime's event stream:
  every event is persisted (with a store-assigned `seq`) before it is yielded, messages are
  projected at round boundaries, usage is appended, checkpoints are written at run start / turn
  boundaries / terminal, and the run's state is set from the terminal event. A store failure
  propagates: an unpersisted run must never look successful (R06-A12);
* :meth:`SessionRunner.resume` — recovery first (orphans become `interrupted`, transcript
  reconciled), then the checkpoint-anchored history and a compacted prompt view. Resume **never**
  guesses: a checkpoint that does not match the store raises
  :class:`~postel_studio.runtime.store.CheckpointMismatchError` (R06-A10).

Crash honesty comes from one ordering rule (D7/D12): messages are only projected at a round boundary
and a checkpoint is written immediately after each flush, while the in-progress round lives only in
memory. A consumer that stops early therefore leaves the run `running` with nothing torn on disk.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Final

from postel_studio.runtime.compaction import (
    DEFAULT_RECENT_TURNS,
    CompactionPlan,
    Summarizer,
    TokenEstimator,
    compact,
)
from postel_studio.runtime.contract import Message, RunRequest
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    RunErrorEvent,
    TurnDoneEvent,
    TurnStartedEvent,
    Usage,
)
from postel_studio.runtime.store import (
    Checkpoint,
    CheckpointLabel,
    CheckpointMismatchError,
    CompactionRecord,
    RecoveryReport,
    RunRecord,
    RunStart,
    RunState,
    RunStore,
    SessionClosedError,
    SessionNotFoundError,
    SessionRecord,
    StoredMessage,
    UsageTotals,
    WorkspaceSnapshot,
    derive_row_id,
)
from postel_studio.runtime.transcript import MessageProjector

#: Terminal event → persisted run state. A terminal event is the only thing that finishes a run.
_TERMINAL_STATE: Final[dict[str, RunState]] = {
    "run.done": "done",
    "run.error": "failed",
    "run.cancelled": "cancelled",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class RunOutcome:
    """What a recorded run ended with (``RecordedRun.outcome`` after exhaustion)."""

    run: RunRecord
    terminal: AgentRuntimeEvent
    usage: UsageTotals
    event_count: int
    message_count: int
    checkpoint: Checkpoint | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ResumePlan:
    """Everything a caller needs to continue a session honestly (R06 D13).

    ``history`` is the raw checkpoint-anchored prefix (stored messages, the source of truth);
    ``prompt`` is what should be sent after the system prompt (compacted when needed). ``anchored``
    is ``False`` for a session that has no checkpoint yet — the caller is starting a conversation,
    not resuming one. ``unanchored`` names the stored messages that are *after* the checkpoint (a
    crash window); they stay in the transcript but are never replayed.
    """

    session: SessionRecord
    checkpoint: Checkpoint | None
    anchored: bool
    history: tuple[StoredMessage, ...]
    prompt: tuple[Message, ...]
    compaction: CompactionPlan | None
    interrupted: tuple[RunRecord, ...]
    unanchored: tuple[StoredMessage, ...]
    recovery: RecoveryReport


class RecordedRun:
    """Async iterator that persists each event before yielding it (R06 D12).

    The wrapper is deliberately transparent: it never reorders, drops or fabricates events. Callers
    drive it exactly like ``LoopRuntime.run(...)``; after exhaustion :attr:`outcome` is populated.
    Closing it early (``await recorded.aclose()``) simulates a crash: nothing else is written and
    the run stays `running` for :meth:`RunStore.recover` to find.
    """

    def __init__(
        self,
        runner: SessionRunner,
        request: RunRequest,
        events: AsyncIterator[AgentRuntimeEvent],
        *,
        compaction: CompactionRecord | None,
    ) -> None:
        self._runner = runner
        self._request = request
        self._events = events
        self._compaction = compaction
        self._event_index = 0
        self._message_index = 0
        self._last_event_seq = 0
        self._last_message_seq = 0
        self._last_turn_started: int | None = None
        self._usage = UsageTotals()
        self._projector = MessageProjector()
        self._terminal: AgentRuntimeEvent | None = None
        self.outcome: RunOutcome | None = None

    # -- async iterator ---------------------------------------------------

    def __aiter__(self) -> RecordedRun:
        return self

    async def __anext__(self) -> AgentRuntimeEvent:
        try:
            event = await self._events.__anext__()
        except StopAsyncIteration:
            # The stream ended without a terminal event: the run did not finish. Leave it `running`
            # on disk (recovery turns it into `interrupted`) instead of inventing an outcome — the
            # honest reading of a broken runtime is not a fabricated success.
            raise
        self._persist(event)
        return event

    async def aclose(self) -> None:
        """Stop consuming (a crash simulation); the run stays `running` on disk."""
        close = getattr(self._events, "aclose", None)
        if close is not None:
            await close()

    # -- persistence ------------------------------------------------------

    def _persist(self, event: AgentRuntimeEvent) -> None:
        store = self._runner.store
        run_id = self._request.run_id
        stored = store.append_event(event, key=f"{run_id}:e{self._event_index}")
        self._event_index += 1
        self._last_event_seq = stored.seq

        projector = self._projector
        for pending in projector.feed(event):
            self._append_message(pending.message)

        if isinstance(event, TurnDoneEvent) and event.usage is not None:
            self._append_usage(event.usage, round_index=event.index)

        if isinstance(event, TurnStartedEvent):
            self._last_turn_started = event.index
            if event.index > 0:
                self._save_checkpoint(label="turn", turn_index=event.index)

        state = _TERMINAL_STATE.get(event.type)
        if state is not None:
            terminal = event
            self._terminal = terminal
            for pending in projector.flush():
                self._append_message(pending.message)
            completed_turns = 0 if self._last_turn_started is None else self._last_turn_started + 1
            run = store.finish_run(run_id, state, error_code=_error_code(terminal))
            checkpoint = self._save_checkpoint(label="terminal", turn_index=completed_turns)
            self.outcome = RunOutcome(
                run=run,
                terminal=terminal,
                usage=self._usage,
                event_count=self._event_index,
                message_count=self._message_index,
                checkpoint=checkpoint,
            )

    def _append_message(self, message: Message) -> None:
        stored = self._runner.store.append_message(
            self._request.thread_id,
            message,
            key=f"{self._request.run_id}:m{self._message_index}",
            run_id=self._request.run_id,
        )
        self._message_index += 1
        self._last_message_seq = stored.seq

    def _append_usage(self, usage: Usage, *, round_index: int) -> None:
        self._runner.store.append_usage(
            self._request.run_id,
            usage,
            key=f"{self._request.run_id}:u{round_index}",
        )
        self._usage = self._usage.add(usage)

    def _save_checkpoint(self, *, label: CheckpointLabel, turn_index: int) -> Checkpoint:
        checkpoint = Checkpoint(
            checkpoint_id=derive_row_id(
                "ckpt",
                self._request.thread_id,
                f"{self._request.run_id}:{label}:{turn_index}",
            ),
            thread_id=self._request.thread_id,
            run_id=self._request.run_id,
            label=label,
            message_seq=self._last_message_seq,
            event_seq=self._last_event_seq,
            turn_index=turn_index,
            usage=self._usage,
            worktree_state=self._runner.workspace.state,
            commit=self._runner.workspace.commit,
            compaction=self._compaction if label == "run-start" else None,
            created_at=self._runner.clock(),
        )
        return self._runner.store.save_checkpoint(checkpoint)


class SessionRunner:
    """Session lifecycle + recording + resume over an injected :class:`RunStore` (R06 D6–D13)."""

    def __init__(
        self,
        store: RunStore,
        *,
        clock: Callable[[], float] | None = None,
        workspace: WorkspaceSnapshot | None = None,
        summarizer: Summarizer | None = None,
        estimator: TokenEstimator | None = None,
    ) -> None:
        self._store = store
        self._clock: Callable[[], float] = time.time if clock is None else clock
        self._workspace = WorkspaceSnapshot() if workspace is None else workspace
        self._summarizer = summarizer
        self._estimator = estimator

    #: The injected store (exposed for recovery/resume callers and tests; no IO happens here).
    @property
    def store(self) -> RunStore:
        return self._store

    @property
    def clock(self) -> Callable[[], float]:
        return self._clock

    @property
    def workspace(self) -> WorkspaceSnapshot:
        return self._workspace

    # -- lifecycle --------------------------------------------------------

    def create_session(self, thread_id: str, bot_id: str) -> SessionRecord:
        """Ensure the thread's session exists (idempotent, one active session per thread)."""
        return self._store.create_session(thread_id, bot_id)

    def close_session(self, thread_id: str) -> SessionRecord:
        """Close the thread's session; the transcript and index stay readable (R06 D6)."""
        return self._store.close_session(thread_id)

    def append_message(
        self,
        thread_id: str,
        message: Message,
        *,
        key: str,
        run_id: str | None = None,
    ) -> StoredMessage:
        """Persist a message outside a run's event stream (e.g. the user turn that starts it).

        The recorder projects the *run's* replies; a user message is written by the caller before
        the run starts (that is what makes it part of the checkpoint-anchored history), and it needs
        a stable key just like everything else.
        """
        return self._store.append_message(thread_id, message, key=key, run_id=run_id)

    def recover(self, *, thread_id: str | None = None) -> RecoveryReport:
        """Boot-time recovery: reconcile the transcript and mark orphaned runs `interrupted`."""
        return self._store.recover(thread_id=thread_id)

    # -- resume -----------------------------------------------------------

    def resume(
        self,
        thread_id: str,
        *,
        system_prompt: str = "",
        budget_tokens: int,
        recent_turns: int = DEFAULT_RECENT_TURNS,
        summarizer: Summarizer | None = None,
        estimator: TokenEstimator | None = None,
    ) -> ResumePlan:
        """Recover, then compute the checkpoint-anchored history and its compacted prompt view."""
        recovery = self._store.recover(thread_id=thread_id)
        session = self._store.get_session(thread_id)
        if session is None:
            raise SessionNotFoundError(f"no session for thread {thread_id!r}")
        if session.state == "closed":
            raise SessionClosedError(f"session {session.session_id} is closed")
        session = self._store.activate_session(thread_id)
        snapshot = self._store.read_thread(thread_id)
        checkpoint = snapshot.last_checkpoint
        history: tuple[StoredMessage, ...] = ()
        unanchored: tuple[StoredMessage, ...] = ()
        anchored = False
        if checkpoint is not None:
            highest_message = snapshot.messages[-1].seq if snapshot.messages else 0
            if checkpoint.message_seq > highest_message:
                raise CheckpointMismatchError(
                    f"checkpoint {checkpoint.checkpoint_id} points at message "
                    f"{checkpoint.message_seq}, but only {highest_message} messages are stored",
                    thread_id=thread_id,
                    checkpoint_id=checkpoint.checkpoint_id,
                )
            if checkpoint.run_id is not None and not any(
                run.run_id == checkpoint.run_id for run in snapshot.runs
            ):
                raise CheckpointMismatchError(
                    f"checkpoint {checkpoint.checkpoint_id} names run {checkpoint.run_id!r},"
                    " which is not in the store",
                    thread_id=thread_id,
                    checkpoint_id=checkpoint.checkpoint_id,
                )
            anchored = True
            history = tuple(
                message for message in snapshot.messages if message.seq <= checkpoint.message_seq
            )
            unanchored = tuple(
                message for message in snapshot.messages if message.seq > checkpoint.message_seq
            )
        compaction = None
        prompt: tuple[Message, ...] = ()
        if history:
            compaction = compact(
                system_prompt,
                history,
                budget_tokens=budget_tokens,
                recent_turns=recent_turns,
                summarizer=self._summarizer if summarizer is None else summarizer,
                estimator=self._estimator if estimator is None else estimator,
            )
            prompt = compaction.prompt
        interrupted = tuple(run for run in snapshot.runs if run.state == "interrupted")
        return ResumePlan(
            session=session,
            checkpoint=checkpoint,
            anchored=anchored,
            history=history,
            prompt=prompt,
            compaction=compaction,
            interrupted=interrupted,
            unanchored=unanchored,
            recovery=recovery,
        )

    # -- recording --------------------------------------------------------

    def record_run(
        self,
        request: RunRequest,
        events: AsyncIterator[AgentRuntimeEvent],
        *,
        compaction: CompactionPlan | None = None,
    ) -> RecordedRun:
        """Persist ``request``'s run while the caller consumes ``events`` (R06 D12).

        Registers the run and writes the `run-start` checkpoint eagerly (before the first event), so
        a crash before the first turn is still anchored at the pre-run history.
        """
        store = self._store
        store.create_session(request.thread_id, request.bot_id)
        snapshot = store.read_thread(request.thread_id)
        start = RunStart(
            run_id=request.run_id,
            thread_id=request.thread_id,
            bot_id=request.bot_id,
            origin=request.origin,
            provider=request.model.provider,
            model=request.model.model_id,
            workspace_state=self._workspace.state,
            commit=self._workspace.commit,
        )
        store.start_run(start)
        compaction_record: CompactionRecord | None = None
        if compaction is not None and compaction.applied and compaction.summary is not None:
            compaction_record = compaction.record(created_at=self._clock())
        store.save_checkpoint(
            Checkpoint(
                checkpoint_id=derive_row_id(
                    "ckpt", request.thread_id, f"{request.run_id}:run-start:0"
                ),
                thread_id=request.thread_id,
                run_id=request.run_id,
                label="run-start",
                message_seq=snapshot.messages[-1].seq if snapshot.messages else 0,
                event_seq=0,
                turn_index=0,
                usage=UsageTotals(),
                worktree_state=self._workspace.state,
                commit=self._workspace.commit,
                compaction=compaction_record,
                created_at=self._clock(),
            )
        )
        return RecordedRun(
            self,
            request,
            events,
            compaction=compaction_record,
        )


def _error_code(terminal: AgentRuntimeEvent) -> str | None:
    """The persisted `error_code` for a failed run (a cancelled/done run has none)."""
    if isinstance(terminal, RunErrorEvent):
        return terminal.code
    return None


__all__ = [
    "RecordedRun",
    "ResumePlan",
    "RunOutcome",
    "SessionRunner",
]
