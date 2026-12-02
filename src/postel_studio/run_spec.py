"""The kernel ⇄ native-runtime seam (A01; doc [16 §1](../../design/16-runtime-design.md)).

Before A01 the kernel handed a Bot task to an **ACP session**: it resolved a channel command
(`opencode acp`), spawned a child process and spoke JSON-RPC to it. A01 deletes that surface and
routes the task into the in-process :class:`~postel_studio.runtime.loop.LoopRuntime`; this module is
the vocabulary the two sides meet on.

Why a project-owned seam instead of "import `LoopRuntime` in the orchestrator": the orchestrator is
a workflow handler (L3) whose charter is "only downwards, never another handler". A `RunSpec` is
plain data and a `SessionFactory` is one injected callable, so the orchestrator keeps that charter
while `postel_studio.runner` (the composition root) owns providers, credentials, tools and gates.

This module is **pure**: standard library plus the runtime's event union. No IO, no storage, no
network, no framework, no module from `api/`/`web/`/`storage/`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Protocol

from postel_studio.runtime.events import AgentRuntimeEvent

#: The closed set of stop reasons the kernel understands. Anything else is a fail-closed failure
#: (the orchestrator maps an unknown value to `failed`+`INTERNAL`, never to `succeeded`).
END_TURN: Final = "end_turn"
CANCELLED: Final = "cancelled"
ERROR: Final = "error"
STOP_REASONS: Final[tuple[str, ...]] = (END_TURN, CANCELLED, ERROR)


@dataclass(frozen=True, slots=True, kw_only=True)
class RunSpec:
    """Everything the kernel knows about one Bot task when it asks the runtime to run it.

    ``stored_provider`` / ``stored_model`` are the **stored** Bot columns, not the resolved values:
    the composition root resolves them through D04a's ``provider_for_new_run`` so a historical
    ``acp-legacy`` row keeps meaning "use the configured native provider" for new runs (A01 D5).
    ``permission`` and ``approval_mode`` are the Bot's current policy inputs; the composition root
    turns them into an R05 ``ApprovalPolicy`` (A01 D3).
    """

    run_id: str
    thread_id: str
    bot_id: str
    workspace: str
    prompt: str
    stored_provider: str | None
    stored_model: str | None
    permission: str
    approval_mode: str
    #: V09 (issue #127): the Bot's memory directory for this run — per `(bot, repo)` when the task
    #: stands in a checkout, the bot-level directory otherwise (Q1). Empty = "not resolved here".
    memory_path: str = ""
    #: The checkout the pointer named (`None` = today's memory root / no pointer).
    workspace_worktree_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RunOutcome:
    """What one session reports back after its event stream ended.

    ``stop_reason`` is one of :data:`STOP_REASONS`; ``error_code`` is a registered 07 §1.3 code and
    is only meaningful for :data:`ERROR`. ``events`` is the complete typed event stream the runtime
    emitted — the kernel decides the task's terminal state from ``stop_reason`` and the tests assert
    the stream end to end (A01-A3).
    """

    stop_reason: str
    text: str = ""
    error_code: str | None = None
    events: tuple[AgentRuntimeEvent, ...] = ()

    def __post_init__(self) -> None:
        if self.stop_reason not in STOP_REASONS:
            raise ValueError(f"unknown run stop reason: {self.stop_reason!r}")
        if self.stop_reason == ERROR and not self.error_code:
            raise ValueError("an error outcome needs a code (fail closed, never a bare failure)")


class AgentSession(Protocol):
    """One run's handle: start it, cancel it, release it (the ACP session's replacement).

    ``prompt`` blocks until the run reached a terminal event; the orchestrator calls it on its
    worker thread. ``cancel`` is safe from another thread (the cancel frame comes from the event
    loop). ``close`` is the idempotent teardown the worker always performs.
    """

    def prompt(self) -> RunOutcome:
        """Run to a terminal event and report the outcome (never raises for a run failure)."""
        ...

    def cancel(self) -> None:
        """Ask the live run to stop at its next event boundary (R03 D11)."""
        ...

    def close(self) -> None:
        """Release whatever the session holds (idempotent; called on every path)."""
        ...


class SessionFactory(Protocol):
    """Builds one session per task; the composition root supplies the production implementation."""

    def __call__(self, spec: RunSpec) -> AgentSession: ...


class RunStartError(RuntimeError):
    """A pre-flight failure with a registered 07 §1.3 code (missing provider, no credentials).

    Raised by the composition root before any event is emitted; the orchestrator maps ``code`` onto
    the task's ``errorCode``. It is not a provider error: nothing was sent to a model.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class _UnconfiguredSession:
    """The default factory: a kernel built without a runtime refuses dispatch, fail closed.

    A production `create_app()` always injects the native factory; this exists so a test that
    constructs an `Orchestrator` directly (restart/recovery tests) keeps its old "no session
    injected" behaviour instead of reaching for the network.
    """

    def prompt(self) -> RunOutcome:
        raise RunStartError(
            "ADAPTER_UNAVAILABLE", "native runtime is not configured for this kernel"
        )

    def cancel(self) -> None:
        return None

    def close(self) -> None:
        return None


def unconfigured_session(_spec: RunSpec) -> AgentSession:
    """Default `SessionFactory`: every run fails closed with `ADAPTER_UNAVAILABLE`."""
    return _UnconfiguredSession()


def events_of(outcome: RunOutcome) -> Sequence[AgentRuntimeEvent]:
    """The typed event stream of an outcome (small helper so callers do not re-derive it)."""
    return outcome.events


__all__ = [
    "CANCELLED",
    "END_TURN",
    "ERROR",
    "STOP_REASONS",
    "AgentSession",
    "RunOutcome",
    "RunSpec",
    "RunStartError",
    "SessionFactory",
    "events_of",
    "unconfigured_session",
]
