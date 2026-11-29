"""The single-process run scheduler (R08; doc 16 §7).

The package re-exports the public surface, and **nothing here imports the SQL binding**: the
scheduler object is constructed with an already-open
:class:`~postel_studio.storage.run_queue.RunQueueStore` by the composition root. That keeps
``import postel_studio.scheduler`` free of ``sqlite3`` (the layer gate and
``tests/test_scheduler_purity.py`` enforce it) and makes the transition table testable without a
database.

What the surface means, in the order a run travels through it:

``submit`` → ``claim`` / ``claim_next`` / ``dispatch`` → ``park`` / ``unpark`` →
``finish`` / ``cancel`` / ``recover_after_restart`` / ``resume``, with ``save_checkpoint`` /
``checkpoint`` as the opaque persistence seam.
"""

from __future__ import annotations

from postel_studio.scheduler.runs import (
    ACTIVE_RUN_STATES,
    BOT_UNAVAILABLE_REASON,
    BUSY,
    DEFAULT_RESTART_REASON,
    DISPATCH_RETURNED_REASON,
    IN_FLIGHT_RUN_STATES,
    RUN_BUSY_MESSAGE,
    RUN_STATES,
    RUN_TRANSITIONS,
    TERMINAL_EVENT_STATES,
    TERMINAL_RUN_STATES,
    Abort,
    Dispatch,
    IllegalTransitionError,
    RecoveryReport,
    RunNotFoundError,
    RunNotResumableError,
    RunRecord,
    RunScheduler,
    RunState,
    SchedulerError,
    is_active,
    is_terminal,
    transition_ok,
)

__all__ = [
    "ACTIVE_RUN_STATES",
    "BOT_UNAVAILABLE_REASON",
    "BUSY",
    "DEFAULT_RESTART_REASON",
    "DISPATCH_RETURNED_REASON",
    "IN_FLIGHT_RUN_STATES",
    "RUN_BUSY_MESSAGE",
    "RUN_STATES",
    "RUN_TRANSITIONS",
    "TERMINAL_EVENT_STATES",
    "TERMINAL_RUN_STATES",
    "Abort",
    "Dispatch",
    "IllegalTransitionError",
    "RecoveryReport",
    "RunNotFoundError",
    "RunNotResumableError",
    "RunRecord",
    "RunScheduler",
    "RunState",
    "SchedulerError",
    "is_active",
    "is_terminal",
    "transition_ok",
]
