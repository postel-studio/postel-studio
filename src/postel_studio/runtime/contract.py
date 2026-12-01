"""Request and dependency contracts for the native runtime (doc 16 §1).

The runtime is a pure component: it never touches the network, GitHub or the database directly.
Model calls go through a provider, tools through a registry, persistence through a run store and
approvals through a gate — and all four are injected by the caller in later slices (R02+). This
module only freezes **what a run is asked to do** and **the interface a runtime exposes**.

Rulings frozen by R01 (see `docs/design/issues/R01-runtime-contracts.md` D1, D6):

* :class:`AgentRuntime` is a structural ``Protocol`` so fakes, decorators and the scheduler wrapper
  do not have to inherit from a base class;
* ``run()`` is a *sync* method returning an async iterator (doc 16 §1's literal signature);
* ``Limits.max_subagent_depth`` carries the M1 subagent cap and closes doc 20 U33 (one level).

R03 extended :class:`Message` **additively** with ``tool_calls`` (default ``()``) so an assistant
message can carry the calls it asked for and a tool round trip can be replayed to the next model
round (R02's named gap; R03 D3). No frozen R01 field changed and the event union is untouched.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

from postel_studio.runtime.events import AgentRuntimeEvent, Risk

type RunOrigin = Literal["user", "routine", "review", "resume"]
type MessageRole = Literal["system", "user", "assistant", "tool"]
type ApprovalMode = Literal["never", "auto", "ask"]
type ApprovalEffect = Literal["always_allow", "require_approval", "deny"]


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelRef:
    """Provider + model id (doc 16 §1's ``model``); the provider registry is R02."""

    provider: str
    model_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolCallRef:
    """One tool call an assistant message asked for (history replay; R03 contract extension).

    ``arguments`` stays the raw JSON **text** the provider emitted, not a parsed object: replaying
    the assistant history to the next model round must send the exact arguments the model produced,
    and parsing them once (for the executor) is the turn loop's job.
    """

    id: str
    name: str
    arguments: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Message:
    """One provider-neutral message in the history slice handed to the runtime (doc 16 §6).

    R03 extended this type **additively**: an assistant message may now carry the ``tool_calls`` it
    asked for (default ``()``), which is what makes a tool round trip replayable to the next model
    round. Adding an optional field with a default keeps every pre-R03 construction valid and leaves
    the event union untouched (see ``docs/design/issues/R03-turn-loop.md`` D3).
    """

    role: MessageRole
    content: str
    tool_call_id: str | None = None
    name: str | None = None
    tool_calls: tuple[ToolCallRef, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class ToolDescriptor:
    """A tool the runtime may call (doc 16 §5); execution itself is R04."""

    name: str
    description: str
    input_schema: Mapping[str, object]
    category: str
    risk: Risk
    idempotent: bool
    timeout_ms: int
    max_output_bytes: int
    source: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Limits:
    """Hard stops for one run (doc 16 §1, §3).

    ``max_subagent_depth`` closes doc 20 U33: M1 exposes subagents but caps them at one level.
    """

    max_turns: int
    max_tokens: int
    wall_clock_seconds: float
    max_tool_output_bytes: int
    max_subagent_depth: int = 1


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalRule:
    """One approval rule (doc 16 §5); matching semantics belong to R05, the shape is frozen here."""

    tool: str | None = None
    category: str | None = None
    path_glob: str | None = None
    command_pattern: str | None = None
    effect: ApprovalEffect = "require_approval"


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalPolicy:
    """``never | auto | ask`` plus ordered rules (doc 16 §1, §5)."""

    mode: ApprovalMode
    rules: tuple[ApprovalRule, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkspaceRef:
    """The worktree the run is confined to (doc 16 §1, §8)."""

    path: str
    branch: str


@dataclass(frozen=True, slots=True, kw_only=True)
class McpSessionRef:
    """The loopback MCP session the runtime's git tools talk to (doc 16 §1, doc 17 §5)."""

    endpoint: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RunRequest:
    """Everything the runtime needs to start one run (doc 16 §1)."""

    run_id: str
    thread_id: str
    bot_id: str
    model: ModelRef
    system_prompt: str
    messages: tuple[Message, ...]
    tools: tuple[ToolDescriptor, ...]
    limits: Limits
    approval_policy: ApprovalPolicy
    workspace: WorkspaceRef
    mcp_session: McpSessionRef | None = None
    origin: RunOrigin = "user"
    #: D08 (issue #124): the resolved reasoning 档位's API value for this run. It travels with the
    #: request so the loop can put it on ``ProviderRequest``; ``None`` = send no parameter.
    reasoning_effort: str | None = None


class AgentRuntime(Protocol):
    """The runtime seam (doc 16 §1). Implementations: :class:`~postel_studio.runtime.StubRuntime`.

    ``run()`` is a sync method returning an async iterator so that building the iterator cannot
    fail asynchronously, and so callers can wrap/tee it before the first event. ``abort()`` is
    cooperative: it flags the run and the iterator ends with ``run.cancelled`` at the next event
    boundary (doc 16 §3, R01 D8).
    """

    def run(self, request: RunRequest) -> AsyncIterator[AgentRuntimeEvent]:
        """Start one run and stream its typed events in order."""
        ...

    async def abort(self, run_id: str) -> None:
        """Request cancellation of a live run; a no-op for unknown or finished runs."""
        ...
