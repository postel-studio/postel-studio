"""The permission gate and the approval parking channel (R05; doc 16 §3, §5, §8).

This module is **pure**: it decides and it parks, but it never touches a file, a process, the
network or the database. Everything that would need IO is injected:

* :class:`PathResolver` — the composition root binds it to R04's
  :func:`postel_studio.runtime.tools.workspace.resolve_workspace_path`, so a rule's ``path_glob``
  is matched against the **resolved relative path** and an escaping path can never be approved
  (R05 D5);
* :class:`ApprovalStore` — the destination of a :class:`ApprovalDecision` (the `approvals` table is
  wired by R06/R08; this slice only freezes the shape and the seam, R05 D8);
* the clock and the approval timeout — constructor state of :class:`InMemoryApprovalPark`, so tests
  can drive the parking state machine deterministically.

Three pieces, one story:

1. :class:`RuleApprovalGate` implements R03's ``ApprovalGate.check(call, policy) -> ApprovalEffect``
   seam unchanged (R03 D5 froze it) and evaluates the decision algorithm of R05 D2: hard deny floor
   (dangerous commands, escaping paths, unclassifiable calls) → ordered rules (first match wins,
   R05 D4) → built-in network egress classes → mode default → fail-closed mode normalisation.
2. :class:`InMemoryApprovalPark` is the one-shot channel behind ``ask``: one future per parked call,
   resolved exactly once by :meth:`InMemoryApprovalPark.decide`, with explicit errors for unknown /
   expired / already-consumed asks (R05 D6, D7).
3. :class:`ApprovalDecision` is frozen, JSON-native persistence data with :meth:`to_row` mapping the
   schema v8 `approvals` columns, so R06/R08 can write the row without reinterpreting the object
   (R05 D8).

The turn loop (:mod:`postel_studio.runtime.loop`) owns the ``ask`` **event**; this module owns the
**wait**. That split is why the R03 seam did not have to change: ``check`` still returns an
``ApprovalEffect``, and parking is a separate injected seam (``ApprovalPark``).
"""

from __future__ import annotations

import asyncio
import fnmatch
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal, Protocol, runtime_checkable

from postel_studio.runtime.contract import (
    ApprovalEffect,
    ApprovalMode,
    ApprovalPolicy,
    ApprovalRule,
    ToolDescriptor,
)
from postel_studio.runtime.events import Risk

# The closed vocabularies this slice adds (they are approval concepts, not 07 §1.3 frame codes —
# R05 D12: no new error code, no new route / frame).
type ApprovalDecisionKind = Literal["allow", "deny"]
type ApprovalScope = Literal["once", "run"]

APPROVAL_DECISIONS: tuple[ApprovalDecisionKind, ...] = ("allow", "deny")
APPROVAL_SCOPES: tuple[ApprovalScope, ...] = ("once", "run")

# `risk == "low"` is the read-only proxy (R05 D2/D3): R04 D3 marks `fs.read` / `git.status` /
# `git.diff` low, the file writes medium and `exec.run` high. The gate consumes descriptor metadata
# instead of inventing a second capability vocabulary.
READ_ONLY_RISK: Final[Risk] = "low"

# Deterministic approval id: `f"{run_id}/{call_id}"` (R05 D6). Stable across a replay, so the row a
# later slice persists and the id an `ask` consumer answers with are the same value.
APPROVAL_ID_SEPARATOR: Final = "/"

# Privileged / host-level executables refused by the gate as a **hard floor** in every mode (R05
# D2 step 2). This mirrors R04's `exec.run` backstop (`tools/exec.py:DENIED_EXECUTABLES`); the two
# lists must agree so they cannot drift into two sources of truth, and
# `tests/test_runtime_approvals.py::test_the_dangerous_class_mirrors_the_r04_deny_list` enforces it.
DANGEROUS_EXECUTABLES: Final[frozenset[str]] = frozenset(
    {
        "sudo",
        "su",
        "doas",
        "pkexec",
        "mount",
        "umount",
        "mkfs",
        "shutdown",
        "reboot",
        "halt",
        "poweroff",
        "systemctl",
        "service",
        "modprobe",
        "insmod",
        "chroot",
        "nsenter",
    }
)

# Network egress classes (R04's named gap, R05 A6/D11). These are deny-lists over the **literal
# argv signature** (`" ".join(argv)`), not an egress sandbox: the runtime does not parse shells, so
# a command that hides inside a shell string is only caught when one of its tokens still matches.
# The classes are ordered generically (clients / git network verbs / package installers) and the
# per-class tests live in `tests/test_runtime_approvals.py`.
NETWORK_CLIENT_PATTERN: Final = (
    r"(?:^|\s)(?:\S*/)?"
    r"(?:curl|wget|nc|ncat|netcat|ssh|scp|sftp|telnet|rsync|socat|nmap|dig|nslookup|host|ping|"
    r"ftp|lftp)(?=\s|$)"
)
GIT_NETWORK_PATTERN: Final = (
    r"(?:^|\s)(?:\S*/)?git\s+(?:\S+\s+)*"
    r"(?:push|fetch|pull|clone|ls-remote|send-email|request-pull|submodule)(?=\s|$)"
)
PACKAGE_INSTALL_PATTERN: Final = (
    r"(?:^|\s)(?:\S*/)?(?:pip|pip3|uv|npm|pnpm|yarn|poetry|cargo|go|gem|apt|apt-get|brew)"
    r"\s+(?:\S+\s+)*(?:install|add|update|upgrade|get|fetch|download|publish|sync)(?=\s|$)"
)
NETWORK_COMMAND_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(NETWORK_CLIENT_PATTERN),
    re.compile(GIT_NETWORK_PATTERN),
    re.compile(PACKAGE_INSTALL_PATTERN),
)

# Which argument carries the workspace-relative path per descriptor category (R05 D5). `exec.run`
# carries it in `cwd` (the argv is the command, not a path); `fs.*` and `git.diff` in `path`.
PATH_ARGUMENT_BY_CATEGORY: Final[Mapping[str, str]] = {
    "fs": "path",
    "exec": "cwd",
    "git": "path",
}
# `_INVALID` is a sentinel, not a bool: an invalid user regex must *deny* (fail closed) instead of
# being treated as "rule does not match" (that would silently weaken the policy, R05 D4).
_INVALID: Final = object()


class ApprovalError(RuntimeError):
    """Base class for the R05 approval-channel errors (never a 07 §1.3 frame code; R05 D12)."""


class UnknownApprovalError(ApprovalError):
    """A decision for an ask that is unknown, already decided, consumed or expired (R05 D6/D7)."""


class ApprovalTimeoutError(ApprovalError):
    """The approval wait exceeded the park's timeout; the loop ends the run cancelled (R05 A5)."""


class ApprovalAbortedError(ApprovalError):
    """The run was aborted while parked; the loop ends the run cancelled (R05 A5)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalRequest:
    """One parked ask (the data behind the ``ask`` event, R05 D6/D9).

    ``subject`` is the **resolved relative path** the call would touch, when it carries one; the
    loop copies it into the request so a human decision can be re-validated before execution
    (R05 D10). ``question`` is a static phrase built from the tool and its risk — it never echoes
    arguments or paths, because tool arguments can contain file contents and secrets (05 §4.2).
    """

    approval_id: str
    run_id: str
    call_id: str
    tool: str
    risk: Risk
    question: str
    mode: ApprovalMode
    subject: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ApprovalDecision:
    """A human (or routine) answer to one ask, as persistable data (R05 D8).

    The first nine fields are exactly schema v8's `approvals` row; :meth:`to_row` names the columns
    so R06/R08 can write the row without reinterpreting this object. ``scope`` is the decision's
    run-local strength (``once`` or "always allow this tool for this run"); it is **not** persisted
    by this slice (the run-scoped grant store is R08's job) and is therefore absent from
    :meth:`to_row`.
    """

    approval_id: str
    run_id: str
    call_id: str
    tool: str
    mode: ApprovalMode
    decision: ApprovalDecisionKind
    scope: ApprovalScope = "once"
    rule_id: str | None = None
    requested_at: float = 0.0
    decided_at: float = 0.0
    decided_by: str = "user"

    def to_row(self) -> dict[str, object]:
        """Map the decision onto schema v8 `approvals` columns (doc 18 §3.1; R05 D8)."""
        return {
            "approval_id": self.approval_id,
            "run_id": self.run_id,
            "tool_call_id": self.call_id,
            "mode": self.mode,
            "decision": self.decision,
            "rule_id": self.rule_id,
            "requested_at": self.requested_at,
            "decided_at": self.decided_at,
            "decided_by": self.decided_by,
        }


class ApprovalStore(Protocol):
    """The decision persistence seam (R05 D8); the `approvals` table is wired by R06/R08.

    Async because the eventual implementation writes SQLite from the same event loop. A store that
    raises does **not** grant the decision: the park propagates the error and leaves the ask
    pending (fail closed).
    """

    async def record(self, decision: ApprovalDecision) -> None:
        """Persist one decided approval; the caller treats raising as "not granted"."""
        ...


class ApprovalPark(Protocol):
    """The parking seam the turn loop awaits after emitting ``ask`` (R05 D6).

    The loop owns the event, the park owns the wait: :meth:`request` registers a pending ask,
    :meth:`wait` blocks until a decision (or :class:`ApprovalTimeoutError` /
    :class:`ApprovalAbortedError`), and the lifetime hooks (:meth:`cancel_run` / :meth:`close_run`)
    keep no ask able to outlive its run.
    """

    def request(self, request: ApprovalRequest) -> None:
        """Register one pending ask (called before the ``ask`` event is emitted)."""
        ...

    async def wait(self, approval_id: str) -> ApprovalDecision:
        """Wait for the decision; raises the typed approval-channel errors on timeout/abort."""
        ...

    def cancel_run(self, run_id: str) -> None:
        """Fail every pending ask of ``run_id`` with :class:`ApprovalAbortedError` (abort path)."""
        ...

    def close_run(self, run_id: str) -> None:
        """Drop every pending ask of ``run_id`` (a late decision is an explicit error)."""
        ...


class ToolCallView(Protocol):
    """The structural view of R03's ``loop.ToolCall`` this module consumes (keeps the edge one-way).

    ``approvals.py`` must not import ``loop.py`` (``loop.py`` imports this module), so the gate is
    typed against this view and R03's ``ToolCall`` satisfies it structurally. The members are
    read-only properties on purpose: a protocol variable member must be settable, and ``ToolCall``
    is a frozen dataclass (read-only attributes) — a settable protocol member would reject it.
    """

    @property
    def call_id(self) -> str: ...

    @property
    def name(self) -> str: ...

    @property
    def input(self) -> Mapping[str, Any]: ...

    @property
    def tool(self) -> ToolDescriptor | None: ...


type PathResolver = Callable[[object], str | None]
"""Binds a raw path argument to the worktree (R05 D5).

Returns the **resolved relative posix path** or ``None`` when the path cannot be confined
(absolute, ``..``, NUL, symlink escape, non-string). The composition root binds it to R04's
:func:`postel_studio.runtime.tools.workspace.resolve_workspace_path` (the helper
``approval_path_resolver`` returns exactly this type).
"""


@runtime_checkable
class ApprovalDescriber(Protocol):
    """R05's optional companion seam for the gate (R05 D10); R03's one-method gates ignore it.

    ``approval_subject`` fills :attr:`ApprovalRequest.subject`; ``confirm`` re-resolves it after a
    human decision (the TOCTOU window) and returns ``False`` when the approved path changed.
    """

    def approval_subject(self, call: ToolCallView) -> str | None:
        """The resolved relative path the call would touch (or ``None`` when it carries none)."""
        ...

    def confirm(self, request: ApprovalRequest, call: ToolCallView) -> bool:
        """Re-validate the approved subject after the decision; ``False`` = deny, never execute."""
        ...


def approval_id_for(run_id: str, call_id: str) -> str:
    """The deterministic approval id of one tool call in one run (R05 D6)."""
    return f"{run_id}{APPROVAL_ID_SEPARATOR}{call_id}"


def approval_question(tool: str, risk: Risk) -> str:
    """The static ``ask`` question (R05 D9): tool + risk only, never arguments or paths."""
    return f"Approve {tool} ({risk} risk) for this run?"


def command_signature(arguments: Mapping[str, Any]) -> str | None:
    """The literal argv signature of an ``exec`` call: ``" ".join(argv)`` (R05 D11).

    Returns ``None`` when the arguments carry no usable argv (then no command class and no
    ``command_pattern`` can match). This is a *deny-list* input, not a parsed command line.
    """
    argv = arguments.get("argv")
    if not isinstance(argv, (list, tuple)):
        return None
    tokens = [item for item in argv if isinstance(item, str) and item]
    return " ".join(tokens) if tokens else None


def executable_name(arguments: Mapping[str, Any]) -> str | None:
    """The lowercased basename of ``argv[0]`` for an ``exec`` call (R05 D2's dangerous floor)."""
    argv = arguments.get("argv")
    if not isinstance(argv, (list, tuple)) or not argv:
        return None
    first = argv[0]
    if not isinstance(first, str) or not first:
        return None
    return first.replace("\\", "/").rsplit("/", 1)[-1].lower()


def is_dangerous_command(arguments: Mapping[str, Any]) -> bool:
    """True when ``argv[0]``'s basename is in :data:`DANGEROUS_EXECUTABLES` (R05 D2 step 2)."""
    name = executable_name(arguments)
    return name is not None and name in DANGEROUS_EXECUTABLES


def is_network_command(arguments: Mapping[str, Any]) -> bool:
    """True when the argv signature matches one of the built-in network classes (R05 A6/D11)."""
    signature = command_signature(arguments)
    if signature is None:
        return False
    return any(pattern.search(signature) is not None for pattern in NETWORK_COMMAND_PATTERNS)


class RuleApprovalGate:
    """The real ``ApprovalGate`` (R03's seam, shape unchanged) implementing R05 D2–D5.

    Stateless on purpose: the policy tuple travels in the request, so one gate instance serves
    every run. ``resolver`` is the only constructor state; without it a policy that declares a
    ``path_glob`` rule fails closed on calls that carry a path argument (R05 D5), because silently
    ignoring an un-evaluable rule would be a policy upgrade bug.
    """

    def __init__(self, *, resolver: PathResolver | None = None) -> None:
        self._resolver = resolver

    async def check(self, call: ToolCallView, policy: ApprovalPolicy) -> ApprovalEffect:
        """R03's gate seam: decide whether this call may execute under ``policy``."""
        return self.evaluate(call, policy)

    def evaluate(self, call: ToolCallView, policy: ApprovalPolicy) -> ApprovalEffect:
        """The pure decision algorithm of R05 D2 (sync, so tests need no event loop)."""
        descriptor = call.tool
        if descriptor is None:
            # The model called a tool the request did not offer: unclassifiable calls are denied.
            return "deny"
        arguments = _arguments_of(call)
        if descriptor.category == "exec" and is_dangerous_command(arguments):
            return "deny"

        subject, unresolved = self._subject_and_state(call, policy)
        if unresolved:
            return "deny"

        network = descriptor.category == "exec" and is_network_command(arguments)
        matched_rule: ApprovalRule | None = None
        effect: ApprovalEffect | None = None
        for rule in policy.rules:
            matched = self._rule_matches(rule, call, subject, arguments)
            if matched is _INVALID:
                return "deny"
            if matched:
                matched_rule = rule
                effect = rule.effect
                break

        if effect is None:
            effect = _network_or_mode_default(network, call, policy)
        elif effect == "always_allow" and network and not _explicit_command_allow(matched_rule):
            # R05 A6: a *blanket* allow does not open network egress — only an explicit
            # `command_pattern` allow does ("network unless explicitly allowed").
            effect = "require_approval" if policy.mode == "ask" else "deny"
        return _normalise(effect, policy.mode)

    def approval_subject(self, call: ToolCallView) -> str | None:
        """Resolve the call's path argument for the ``ask`` request (R05 D10)."""
        raw = _path_argument(call)
        if raw is None or self._resolver is None:
            return None
        return self._resolver(raw)

    def confirm(self, request: ApprovalRequest, call: ToolCallView) -> bool:
        """Re-resolve the approved subject after the decision (R05 D10 / R04's TOCTOU gap)."""
        if request.subject is None:
            return True
        return self.approval_subject(call) == request.subject

    def _subject_and_state(
        self, call: ToolCallView, policy: ApprovalPolicy
    ) -> tuple[str | None, bool]:
        """Resolve the path argument; ``True`` means the call must be denied before any rule."""
        raw = _path_argument(call)
        if raw is None:
            return None, False
        if self._resolver is None:
            # A path rule exists but cannot be evaluated: fail closed instead of skipping it.
            return None, any(rule.path_glob is not None for rule in policy.rules)
        subject = self._resolver(raw)
        return subject, subject is None

    def _rule_matches(
        self,
        rule: ApprovalRuleLike,
        call: ToolCallView,
        subject: str | None,
        arguments: Mapping[str, Any],
    ) -> bool | object:
        """All non-``None`` selectors are AND-ed (R05 D4); ``_INVALID`` = malformed pattern."""
        if rule.tool is not None and rule.tool != call.name:
            return False
        descriptor = call.tool
        if rule.category is not None and (
            descriptor is None or rule.category != descriptor.category
        ):
            return False
        if rule.path_glob is not None and (
            subject is None or not fnmatch.fnmatchcase(subject, rule.path_glob)
        ):
            return False
        if rule.command_pattern is not None:
            signature = command_signature(arguments)
            if signature is None:
                return False
            try:
                if re.search(rule.command_pattern, signature) is None:
                    return False
            except re.error:
                return _INVALID
        return True


@dataclass(slots=True)
class _Pending:
    """One parked ask: its request, the future the loop awaits and the decision (one-shot)."""

    request: ApprovalRequest
    future: asyncio.Future[ApprovalDecision]
    decision: ApprovalDecision | None = None


class InMemoryApprovalPark:
    """The concrete one-shot parking channel behind ``ask`` (R05 D6/D7).

    Lifecycle: :meth:`request` registers a future → the loop emits ``ask`` → :meth:`decide` resolves
    the future exactly once → :meth:`wait` returns the decision and consumes the ask. Every other
    transition is explicit: a second decision, an unknown id, a consumed id or a decision after the
    run closed raise :class:`UnknownApprovalError`; abort raises :class:`ApprovalAbortedError`; the
    timeout raises :class:`ApprovalTimeoutError`. That is what makes "resume exactly once"
    mechanical instead of a comment.
    """

    def __init__(
        self,
        *,
        timeout_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        store: ApprovalStore | None = None,
    ) -> None:
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive when given")
        self._timeout = timeout_seconds
        self._clock = clock
        self._store = store
        self._pending: dict[str, _Pending] = {}
        self._consumed: set[str] = set()

    @property
    def pending_ids(self) -> tuple[str, ...]:
        """The ids of the asks currently parked, in registration order (tests / diagnostics)."""
        return tuple(self._pending)

    def request(self, request: ApprovalRequest) -> None:
        """Register one pending ask (before the loop emits ``ask``)."""
        if request.approval_id in self._pending or request.approval_id in self._consumed:
            raise ApprovalError(f"approval is already open or decided: {request.approval_id}")
        loop = asyncio.get_running_loop()
        self._pending[request.approval_id] = _Pending(request=request, future=loop.create_future())

    async def wait(self, approval_id: str) -> ApprovalDecision:
        """Wait for the decision for ``approval_id`` and consume the ask (one-shot)."""
        pending = self._pending.get(approval_id)
        if pending is None:
            raise UnknownApprovalError(f"unknown or expired approval: {approval_id}")
        try:
            if self._timeout is None:
                return await pending.future
            try:
                return await asyncio.wait_for(pending.future, self._timeout)
            except TimeoutError:
                raise ApprovalTimeoutError(
                    f"approval timed out after {self._timeout}s: {approval_id}"
                ) from None
        finally:
            self._pending.pop(approval_id, None)
            self._consumed.add(approval_id)

    async def decide(
        self,
        run_id: str,
        call_id: str,
        *,
        allow: bool,
        scope: ApprovalScope = "once",
        decided_by: str = "user",
        rule_id: str | None = None,
    ) -> ApprovalDecision:
        """Answer the ask identified by ``(run_id, call_id)``; ``allow`` means "may execute"."""
        return await self.decide_by_id(
            approval_id_for(run_id, call_id),
            allow=allow,
            scope=scope,
            decided_by=decided_by,
            rule_id=rule_id,
        )

    async def decide_by_id(
        self,
        approval_id: str,
        *,
        allow: bool,
        scope: ApprovalScope = "once",
        decided_by: str = "user",
        rule_id: str | None = None,
    ) -> ApprovalDecision:
        """Answer the ask identified by ``approval_id`` (idempotent refusal, not re-decision)."""
        if scope not in APPROVAL_SCOPES:
            raise ValueError(f"unknown approval scope: {scope!r}")
        if approval_id in self._consumed:
            raise UnknownApprovalError(f"approval has already been consumed: {approval_id}")
        pending = self._pending.get(approval_id)
        if pending is None:
            raise UnknownApprovalError(f"unknown or expired approval: {approval_id}")
        if pending.decision is not None:
            raise UnknownApprovalError(f"approval has already been decided: {approval_id}")
        request = pending.request
        decision = ApprovalDecision(
            approval_id=approval_id,
            run_id=request.run_id,
            call_id=request.call_id,
            tool=request.tool,
            mode=request.mode,
            decision="allow" if allow else "deny",
            scope=scope,
            rule_id=rule_id,
            requested_at=self._clock(),
            decided_at=self._clock(),
            decided_by=decided_by,
        )
        if self._store is not None:
            # Fail closed: a decision that cannot be recorded is not granted (R05 D8).
            await self._store.record(decision)
        pending.decision = decision
        if not pending.future.done():
            pending.future.set_result(decision)
        return decision

    def cancel_run(self, run_id: str) -> None:
        """Fail every pending ask of ``run_id`` with :class:`ApprovalAbortedError` (abort path)."""
        for pending in self._pending.values():
            if pending.request.run_id == run_id and not pending.future.done():
                pending.future.set_exception(
                    ApprovalAbortedError(f"run {run_id} was aborted while parked")
                )
                pending.future.add_done_callback(_consume_exception)

    def close_run(self, run_id: str) -> None:
        """Drop every pending ask of ``run_id``; a late decision becomes an explicit error."""
        for approval_id, pending in list(self._pending.items()):
            if pending.request.run_id != run_id:
                continue
            self._pending.pop(approval_id, None)
            self._consumed.add(approval_id)
            if not pending.future.done():
                pending.future.set_exception(
                    ApprovalAbortedError(f"run {run_id} ended while parked")
                )
                pending.future.add_done_callback(_consume_exception)


# R01's `ApprovalRule` is the policy member this gate consumes; aliasing it keeps the signature
# readable while the protocol only needs the four selectors + the effect.
type ApprovalRuleLike = ApprovalRule


def _consume_exception(future: asyncio.Future[ApprovalDecision]) -> None:
    """Retrieve a future exception so an abandoned ask does not warn at GC time."""
    if not future.cancelled():
        future.exception()


def _arguments_of(call: ToolCallView) -> Mapping[str, Any]:
    """The parsed arguments mapping of a call (defensive: a broken call maps to ``{}``)."""
    arguments = call.input
    return arguments if isinstance(arguments, Mapping) else {}


def _path_argument(call: ToolCallView) -> object | None:
    """The raw path argument of a call, per descriptor category (R05 D5)."""
    descriptor = call.tool
    if descriptor is None:
        return None
    name = PATH_ARGUMENT_BY_CATEGORY.get(descriptor.category)
    if name is None:
        return None
    return call.input.get(name)


def _explicit_command_allow(rule: ApprovalRule | None) -> bool:
    """True when a rule is an `always_allow` that names the command (R05 A6).

    A blanket `always_allow(tool="exec.run")` is not an explicit network exception; a rule with a
    `command_pattern` is. The check runs only for calls the built-in network classes matched.
    """
    return rule is not None and rule.effect == "always_allow" and rule.command_pattern is not None


def _network_or_mode_default(
    network: bool, call: ToolCallView, policy: ApprovalPolicy
) -> ApprovalEffect:
    """Built-in network floor, then the mode default (R05 D2 steps 4–5)."""
    if network:
        return "require_approval" if policy.mode == "ask" else "deny"
    descriptor = call.tool
    assert descriptor is not None  # evaluate() returned early for an unknown tool
    read_only = descriptor.risk == READ_ONLY_RISK
    if policy.mode == "never":
        # 「从不询问」= 不打断你：可逆的只读动作照跑，其余**直接拒绝**（不排队等你）。
        return "deny"
    if policy.mode == "auto":
        # R10：`auto` 说的是「符合任务的动作直接执行，越界或不可逆时询问」。可逆动作（只读、
        # 工作区内可回退的写入）由**权限阶梯**授权，不在这里决定；这里只决定"阶梯没覆盖到的那部分"。
        # 之前返回 `deny`，于是选了「自动」的用户得到一个除只读外什么都不敢做的 Bot——命令被静默
        # 拒绝，模型反复重试并道歉（实测就是这个样子的对话）。现在改为**询问**。
        # 网络命令仍由 `_network_or_mode_default` 的 first branch 直接 deny（R05-A6 的安全底线
        # 在 `network=True` 那一支，不经过这里）。
        return "always_allow" if read_only else "require_approval"
    return "always_allow" if read_only else "require_approval"


def _normalise(effect: ApprovalEffect, mode: ApprovalMode) -> ApprovalEffect:
    """Fail-closed mode normalisation (R05 D2 step 7)."""
    if effect == "always_allow":
        return "always_allow"
    if mode == "never":
        return "deny"
    if mode == "auto" and effect == "require_approval":
        # R10：网页工作台**永远**有人可以回答。（旧注释说「auto 的 run 没人可问」，那是把
        # 无人值守的调度场景当成了全部；而这个模式是用户在设置里选的，而设置里写着
        # 「越界或不可逆时询问」。）所以询问就是询问——不降级成拒绝。
        # 无人值守的场景用 `never`（明确拒绝）表达，而不是借用 `auto` 的名字。
        return "require_approval"
    return effect if effect in ("require_approval", "deny") else "deny"


__all__ = [
    "APPROVAL_DECISIONS",
    "APPROVAL_ID_SEPARATOR",
    "APPROVAL_SCOPES",
    "DANGEROUS_EXECUTABLES",
    "GIT_NETWORK_PATTERN",
    "NETWORK_CLIENT_PATTERN",
    "NETWORK_COMMAND_PATTERNS",
    "PACKAGE_INSTALL_PATTERN",
    "PATH_ARGUMENT_BY_CATEGORY",
    "READ_ONLY_RISK",
    "ApprovalAbortedError",
    "ApprovalDecision",
    "ApprovalDecisionKind",
    "ApprovalDescriber",
    "ApprovalError",
    "ApprovalPark",
    "ApprovalRequest",
    "ApprovalRuleLike",
    "ApprovalScope",
    "ApprovalStore",
    "ApprovalTimeoutError",
    "InMemoryApprovalPark",
    "PathResolver",
    "RuleApprovalGate",
    "ToolCallView",
    "UnknownApprovalError",
    "approval_id_for",
    "approval_question",
    "command_signature",
    "executable_name",
    "is_dangerous_command",
    "is_network_command",
]
