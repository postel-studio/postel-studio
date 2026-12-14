"""The native-runtime composition root (A01; doc [16 §1–§3](../../design/16-runtime-design.md)).

Before A01 the kernel executed a Bot task by spawning an ACP child process
(`postel_studio.agent.acp_client.Session`) and reading its JSON-RPC updates. A01 deletes that
surface; this module is what replaces it: a real, in-process
:class:`~postel_studio.runtime.loop.LoopRuntime` wired to the R02/R04/R05 seams for **one run**.

What it owns (and why it is a composition root, not a handler):

* **Provider resolution.** ``ProviderConfig`` comes from the environment (``POSTEL_PROVIDER`` /
  ``POSTEL_MODEL`` / ``POSTEL_BASE_URL`` / ``POSTEL_API_KEY`` with the DeepSeek/OpenAI fallbacks).
  It never fails at boot: the provider is built **inside** ``prompt()``, so a kernel with no
  credentials still starts and only the run that needs a key fails (A01 D2, A01-A2). The secret is
  ``repr=False`` and is only ever handed to the wire adapter.
* **The policy mapping.** A Bot's `permission` × `approval_mode` becomes one ordered R05
  ``ApprovalPolicy`` (:func:`policy_for`, A01 D3). The mapping is pure and unit-tested as a table.
* **The run's capabilities.** A ``ToolRegistry`` rooted at *that run's* worktree, a
  ``RuleApprovalGate`` whose path resolver is R04's ``approval_path_resolver``, and an
  ``InMemoryApprovalPark`` (one-shot ask channel) are constructed per session.
* **The audit seam.** R04's injected ``AuditSink`` is :class:`RunAudit`: it keeps the entries in
  memory and appends the app's existing ``audit.jsonl`` rows (the file ``audit.list`` reads since
  S16) with ``source="runtime"``. It does **not** pretend to be R06/R08's `audit_log` table — that
  wiring is a recorded follow-up (A01 D7/§7).

The session adapter (:class:`NativeSession`) is what turns the runtime's async event stream into the
kernel's synchronous `RunOutcome`: it collects the typed events, watches for the single terminal
event and maps it fail-closed (A01 D5). Cancellation crosses the worker-thread boundary through
``loop.call_soon_threadsafe(runtime.abort(...))`` (A01 D6) instead of killing a process.

This module is L2 (composition): it imports the pure runtime, the runtime's registered IO
boundaries (``openai_chat``, ``tools``), ``domain.state``'s provider mapping and ``storage.paths``
for the audit file. It imports no ``api/`` / ``web/`` module and no handler from its own layer.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Protocol, cast

from postel_studio.domain.protocol import ApprovalRulesInvalidError, ApprovalRuleSpec
from postel_studio.domain.providers import (
    PROVIDER_PROTOCOLS,
    ProviderAvailability,
    ProviderUnavailableError,
    ResolvedProvider,
)
from postel_studio.domain.state import provider_for_new_run
from postel_studio.run_spec import (
    CANCELLED,
    END_TURN,
    ERROR,
    AgentSession,
    RunOutcome,
    RunSpec,
    RunStartError,
)
from postel_studio.runtime.approvals import InMemoryApprovalPark, RuleApprovalGate
from postel_studio.runtime.contract import (
    ApprovalEffect,
    ApprovalMode,
    ApprovalPolicy,
    ApprovalRule,
    Limits,
    Message,
    ModelRef,
    RunRequest,
    WorkspaceRef,
)
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    RunCancelledEvent,
    RunDoneEvent,
    RunErrorEvent,
    TextDeltaEvent,
    ToolDoneEvent,
)
from postel_studio.runtime.openai_chat import OpenAIChatConfig, OpenAIChatProvider
from postel_studio.runtime.providers import ModelProvider, ProviderCapabilities
from postel_studio.runtime.tools.registry import ToolRegistry
from postel_studio.runtime.tools.types import AuditEntry
from postel_studio.runtime.tools.workspace import approval_path_resolver
from postel_studio.storage import paths as state_paths

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Provider configuration (A01 D2): placeholder for the settings table (doc 16 §4)
# ---------------------------------------------------------------------------

ENV_PROVIDER: Final = "POSTEL_PROVIDER"
ENV_MODEL: Final = "POSTEL_MODEL"
ENV_BASE_URL: Final = "POSTEL_BASE_URL"
ENV_API_KEY: Final = "POSTEL_API_KEY"
#: Fallback secret names, in order (doc 16 §4: the caller resolves the secret, the runtime never).
API_KEY_FALLBACKS: Final[tuple[str, ...]] = ("DEEPSEEK_API_KEY", "OPENAI_API_KEY")
#: Every variable that can supply a key, in resolution order. `provider.list` reports these names
#: (never a value) so the model pane can name them without keeping a second copy in JS (U24 §2 D4).
ENV_KEY_NAMES: Final[tuple[str, ...]] = (ENV_API_KEY, *API_KEY_FALLBACKS)

DEFAULT_PROVIDER: Final = "openai_chat"
DEFAULT_MODEL: Final = "deepseek-chat"
DEFAULT_BASE_URL: Final = "https://api.deepseek.com"
#: The only adapter this slice wires (R02 §7 named the other two as gaps). The set lives in
#: `domain.providers` so the D08 registry, the `provider.list` frame and this module share one fact
#: (a second copy is the drift U11 would render into a dropdown).
SUPPORTED_PROVIDERS: Final[frozenset[str]] = PROVIDER_PROTOCOLS

#: Per-run hard stops (doc 16 §1/§3). Not Bot settings yet: the settings table is a later slice.
DEFAULT_LIMITS: Final = Limits(
    max_turns=12,
    max_tokens=100_000,
    wall_clock_seconds=600.0,
    max_tool_output_bytes=65_536,
)
#: One ask cannot block a worker forever: without a decision the run ends `cancelled` (R05 A5).
DEFAULT_APPROVAL_TIMEOUT_SECONDS: Final = 120.0

#: Capabilities the native tool surface offers (R04 registers exactly these six tools).
NATIVE_CAPABILITIES: Final = ProviderCapabilities(
    tools=True,
    parallel_tool_calls=False,
    reasoning=False,
    images=False,
    max_context=0,
    streaming=True,
)


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    """The configured provider/model endpoint a new run resolves against (A01 D2).

    ``api_key`` is ``repr=False`` on purpose: this value ends up in tracebacks and debug logs, and a
    secret must not be one ``repr()`` away (R02 D9's rule applied to the composition root).
    """

    provider: str = DEFAULT_PROVIDER
    model: str = DEFAULT_MODEL
    base_url: str = DEFAULT_BASE_URL
    api_key: str = field(default="", repr=False)
    #: The **name** of the variable the key came from (`""` when no key / injected config). It is
    #: the one thing about the key that may leave the kernel (U24 §2 D4); the value never does.
    key_source: str = ""

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> ProviderConfig:
        """Read the placeholder config from the environment. Never fails, never requires a key."""
        source = os.environ if environ is None else environ

        def text(name: str, default: str) -> str:
            value = source.get(name, "").strip()
            return value or default

        api_key = ""
        key_source = ""
        for name in ENV_KEY_NAMES:
            api_key = source.get(name, "").strip()
            if api_key:
                key_source = name
                break
        return cls(
            provider=text(ENV_PROVIDER, DEFAULT_PROVIDER),
            model=text(ENV_MODEL, DEFAULT_MODEL),
            base_url=text(ENV_BASE_URL, DEFAULT_BASE_URL),
            api_key=api_key,
            key_source=key_source,
        )

    @property
    def available(self) -> bool:
        """True when a run has everything it needs for the **currently supported** adapter."""
        return (
            self.provider in SUPPORTED_PROVIDERS
            and bool(self.model)
            and bool(self.base_url)
            and bool(self.api_key)
        )

    def model_for_new_run(self, spec: RunSpec) -> ModelRef:
        """Resolve the run's `(provider, model)` from the **stored** Bot columns (D04a D4)."""
        provider, model = provider_for_new_run(
            spec.stored_provider,
            spec.stored_model,
            configured_provider=self.provider,
            configured_model=self.model,
        )
        if model is None:
            raise RunStartError("ADAPTER_UNAVAILABLE", "the run has no model id to call")
        return ModelRef(provider=provider, model_id=model)


def build_provider(model: ModelRef, config: ProviderConfig) -> ModelProvider:
    """Build the wire adapter for one run (A01 D2).

    Missing configuration fails the **run**, never boot: the error is a `RunStartError` whose code
    is the registered `ADAPTER_UNAVAILABLE`.
    """
    if model.provider not in SUPPORTED_PROVIDERS:
        raise RunStartError(
            "ADAPTER_UNAVAILABLE", f"provider {model.provider!r} has no wired adapter"
        )
    if not config.api_key:
        raise RunStartError(
            "ADAPTER_UNAVAILABLE",
            f"no model credentials configured ({ENV_API_KEY} / {API_KEY_FALLBACKS[0]})",
        )
    if not config.base_url.startswith(("http://", "https://")):
        raise RunStartError("ADAPTER_UNAVAILABLE", f"{ENV_BASE_URL} is not an absolute http(s) URL")
    try:
        return OpenAIChatProvider(
            OpenAIChatConfig(
                base_url=config.base_url,
                api_key=config.api_key,
                model_id=model.model_id,
                capabilities=NATIVE_CAPABILITIES,
            )
        )
    except ValueError as exc:  # defensive: the adapter validates its config
        raise RunStartError("ADAPTER_UNAVAILABLE", f"provider config rejected: {exc}") from None


class ProviderResolver(Protocol):
    """The D08 seam (implemented by `provider_service.ProviderService`).

    The composition root takes it by injection so `runner.py` never imports the registry: a test
    can answer with a fixed endpoint, and the app wires the store + vault + settings implementation.
    """

    def resolve(self, provider_hint: object, model_hint: object) -> ResolvedProvider:
        """Bot hint → settings default → environment; raises `ProviderUnavailableError`."""
        ...

    def availability(self) -> ProviderAvailability:
        """The kernel-level "is a run possible" answer for `doctor` / `agent.list`."""
        ...


# ---------------------------------------------------------------------------
# Permission × approval-mode → R05 policy (A01 D3)
# ---------------------------------------------------------------------------

APPROVAL_MODES: Final[frozenset[str]] = frozenset({"never", "auto", "ask"})
#: The ladder the M4 create/edit sets can store (`domain/models.Permission`).
PERMISSIONS: Final[frozenset[str]] = frozenset({"L0", "L1", "L2", "L2+"})
#: Tools that write the worktree; L0 is read-only by definition, in every mode.
WRITE_TOOLS: Final[tuple[str, ...]] = ("fs.write", "fs.patch")
#: R05 A6: only an **explicit command** allow opens network egress. L2's ladder value
#: ("open a PR on this repo") is exactly "push to origin", so that one is spelled out ahead of any
#: blanket exec allow; everything else stays behind the network floor.
PUSH_ORIGIN_PATTERN: Final = r"(?:^|\s)git\s+push\s+origin(?:\s|$)"
#: U28: the message of a run that cannot start because the persisted custom approval rules are
#: invalid. The run fails with the registered `INVALID_PARAMS` code and this text (no new code).
MSG_APPROVAL_RULES_INVALID: Final = "已保存的审批规则无效；请在 设置 → 审批 修正或清空规则后再运行"


def _approval_rule_for(spec: ApprovalRuleSpec) -> ApprovalRule:
    """Map one stored custom rule onto the gate's rule shape (U28 D2)."""
    if spec.effect == "allow":
        effect: ApprovalEffect = "always_allow"
    elif spec.effect == "ask":
        effect = "require_approval"
    else:
        # `deny`, and any unvalidated value: fail closed by refusing, never by allowing.
        effect = "deny"
    return ApprovalRule(
        tool=spec.tool,
        category=spec.category,
        path_glob=spec.path_glob,
        command_pattern=spec.command_pattern,
        effect=effect,
    )


def policy_for(
    permission: object,
    approval_mode: object,
    custom_rules: Sequence[ApprovalRuleSpec] = (),
) -> ApprovalPolicy:
    """Map the Bot's permission ladder + approval mode + custom rules onto one ordered R05 policy.

    Fail closed on an unparsable permission: an unknown level is `never` with no rules, so every
    non-allow-listed call is denied (R05's `never` refuses read-only tools too).

    U28 D2 (see `docs/design/issues/U28-custom-approval-rules.md`): the composed order is
    ladder denials -> custom `deny` -> custom `ask` -> custom `allow` with a `commandPattern`
    -> built-in allows -> custom `allow` without a `commandPattern`. First match wins (R05 A2).
    A custom `allow` therefore never overrides a built-in denial, a custom `deny`/`ask` can
    tighten a built-in allow, and only an explicit `commandPattern` allow opens network egress.
    """
    mode: ApprovalMode = (
        cast(ApprovalMode, approval_mode)
        if isinstance(approval_mode, str) and approval_mode in APPROVAL_MODES
        else "ask"
    )
    raw = permission.value if hasattr(permission, "value") else permission
    level = raw if isinstance(raw, str) and raw in PERMISSIONS else None
    if level is None:
        return ApprovalPolicy(mode="never")

    custom = tuple(_approval_rule_for(rule) for rule in custom_rules)
    custom_deny = tuple(rule for rule in custom if rule.effect == "deny")
    custom_ask = tuple(rule for rule in custom if rule.effect == "require_approval")
    custom_allow = tuple(rule for rule in custom if rule.effect == "always_allow")
    explicit_allow = tuple(rule for rule in custom_allow if rule.command_pattern is not None)
    blanket_allow = tuple(rule for rule in custom_allow if rule.command_pattern is None)

    builtin_deny: list[ApprovalRule] = []
    builtin_allow: list[ApprovalRule] = []
    if level == "L0":
        # The ladder floor: a read-only Bot may never write the worktree or run a command, whatever
        # the approval mode says. Rules are ordered before any mode default by construction.
        builtin_deny.extend(ApprovalRule(tool=tool, effect="deny") for tool in WRITE_TOOLS)
        builtin_deny.append(ApprovalRule(tool="exec.run", effect="deny"))
    if level == "L2":
        builtin_allow.append(
            ApprovalRule(
                tool="exec.run", command_pattern=PUSH_ORIGIN_PATTERN, effect="always_allow"
            )
        )
    if level != "L0" and mode == "auto":
        # `auto` has nobody to ask; the Bot's write authority is what makes execution allowed.
        builtin_allow.append(ApprovalRule(category="fs", effect="always_allow"))
        builtin_allow.append(ApprovalRule(tool="exec.run", effect="always_allow"))
    return ApprovalPolicy(
        mode=mode,
        rules=(
            *builtin_deny,
            *custom_deny,
            *custom_ask,
            *explicit_allow,
            *builtin_allow,
            *blanket_allow,
        ),
    )


def limits_for(spec: RunSpec) -> Limits:
    """The run limits (a Bot/thread override is a later slice; A01 uses the frozen defaults)."""
    del spec  # the signature keeps the seam ready for per-Bot overrides
    return DEFAULT_LIMITS


# ---------------------------------------------------------------------------
# Audit sink (A01 D7)
# ---------------------------------------------------------------------------

#: Tool name prefix → the S16 audit row's `action` vocabulary (edit / shell / git).
_AUDIT_ACTIONS: Final[Mapping[str, str]] = {"fs": "edit", "exec": "shell", "git": "git"}
AUDIT_SOURCE: Final = "runtime"


def _audit_action(tool: str) -> str:
    return _AUDIT_ACTIONS.get(tool.split(".", 1)[0], tool)


class RunAudit:
    """One run's `AuditSink`: in-memory entries + the existing `audit.jsonl` rows.

    R04's registry awaits :meth:`record` after every executed call; the loop only exposes a gate
    **denial** as a `tool.done(state="denied")` event, so :meth:`record_denial` covers that half.
    A file error is logged and never fails the run (A01 D7: the in-memory seam is the contract, the
    file is the app's current audit surface).
    """

    def __init__(self, *, bot_id: str, permission: str, write_file: bool = True) -> None:
        self._bot_id = bot_id
        self._permission = permission
        self._write_file = write_file
        self.entries: list[AuditEntry] = []
        self.denials: list[dict[str, object]] = []

    async def record(self, entry: AuditEntry) -> None:
        """R04 `AuditSink`: keep the entry and append the S16-shaped audit row."""
        self.entries.append(entry)
        await self._append(
            {
                "at": time.time(),
                "botId": self._bot_id,
                "permission": self._permission,
                "action": _audit_action(entry.tool),
                "resource": entry.tool,
                "effect": "ALLOW" if entry.state == "ok" else "DENY",
                "source": AUDIT_SOURCE,
                "tool": entry.tool,
                "callId": entry.call_id,
                "argsHash": entry.args_hash,
                "resultBytes": entry.result_bytes,
                "durationMs": entry.duration_ms,
            }
        )

    async def record_denial(self, *, tool: str, call_id: str) -> None:
        """Record a call the approval gate refused (it never reached the executor)."""
        row: dict[str, object] = {
            "at": time.time(),
            "botId": self._bot_id,
            "permission": self._permission,
            "action": _audit_action(tool),
            "resource": tool,
            "effect": "DENY",
            "source": AUDIT_SOURCE,
            "tool": tool,
            "callId": call_id,
        }
        self.denials.append(row)
        await self._append(row)

    async def _append(self, row: dict[str, object]) -> None:
        if not self._write_file:
            return
        try:
            await asyncio.to_thread(state_paths.append_audit, row)
        except Exception as exc:  # audit file is the app's surface, not a reason to kill a run
            logger.warning("审计写入失败（%s）：%s", exc.__class__.__name__, row.get("tool"))


# ---------------------------------------------------------------------------
# The session adapter
# ---------------------------------------------------------------------------


def _consume_exception(task: asyncio.Future[object]) -> None:
    """Retrieve an abort task's exception so it is not reported at GC time."""
    if not task.cancelled():
        task.exception()


def _outcome_from_terminal(
    terminal: AgentRuntimeEvent | None,
    *,
    text: str,
    events: list[AgentRuntimeEvent],
) -> RunOutcome:
    """Map exactly one terminal event onto the kernel's closed stop vocabulary (A01 D5)."""
    frozen = tuple(events)
    if isinstance(terminal, RunDoneEvent):
        if terminal.reason == "stop":
            return RunOutcome(stop_reason=END_TURN, text=text, events=frozen)
        # max_turns / max_tokens / wall_clock: the run was cut short, so it did not finish the task.
        logger.info("run ended by limit: %s", terminal.reason)
        return RunOutcome(stop_reason=ERROR, error_code="INTERNAL", text=text, events=frozen)
    if isinstance(terminal, RunCancelledEvent):
        return RunOutcome(stop_reason=CANCELLED, text=text, events=frozen)
    if isinstance(terminal, RunErrorEvent):
        # A01 D5 mapped a transport failure to "adapter unavailable" and everything else to
        # "internal". D08 adds one registered code with a real producer: an auth rejection is
        # `PROVIDER_AUTH` (D10) — the client's next step is "re-enter the key", not "report a bug".
        # Every other provider error keeps the old mapping.
        if terminal.code == "provider_network":
            code = "ADAPTER_UNAVAILABLE"
        elif terminal.code == "provider_auth":
            code = "PROVIDER_AUTH"
        else:
            code = "INTERNAL"
        logger.info("run provider error: %s: %s", terminal.code, terminal.message)
        return RunOutcome(stop_reason=ERROR, error_code=code, text=text, events=frozen)
    # No terminal event at all: a broken stream must never look like a finished task.
    logger.warning("run produced no terminal event")
    return RunOutcome(stop_reason=ERROR, error_code="INTERNAL", text=text, events=frozen)


class NativeSession:
    """One Bot task executed by :class:`~postel_studio.runtime.loop.LoopRuntime` (A01-A3/A4).

    ``prompt()`` runs its own asyncio loop **in the calling worker thread** (the kernel is
    thread-based, the runtime is async); every seam is constructed inside it so a session object
    holds no event-loop state. ``cancel()`` is callable from the kernel's event loop thread.
    """

    def __init__(
        self,
        spec: RunSpec,
        *,
        config: ProviderConfig | None = None,
        resolver: ProviderResolver | None = None,
        limits: Limits | None = None,
        approval_timeout_seconds: float = DEFAULT_APPROVAL_TIMEOUT_SECONDS,
        provider_factory: Callable[[ModelRef, ProviderConfig], ModelProvider] | None = None,
        approval_rules: Callable[[], tuple[ApprovalRuleSpec, ...]] | None = None,
    ) -> None:
        self._spec = spec
        self._config = config if config is not None else ProviderConfig.from_env()
        # D08 (D5): when the app injects the registry resolver, the run's endpoint/key/model come
        # from Bot → settings → env. Without it (old tests, embedded use) A01's env-only behaviour
        # is kept verbatim.
        self._resolver = resolver
        self._limits = limits if limits is not None else limits_for(spec)
        self._approval_timeout = approval_timeout_seconds
        self._provider_factory = provider_factory or build_provider
        # U28 D3: the rule source is read once per run (not cached at construction). `None` keeps
        # embedded/old callers on the built-in policy only.
        self._approval_rules = approval_rules
        # An injected factory is the test/acceptance seam (it supplies the provider itself), so it
        # must not be gated on the registry holding a usable key: the old env-identity path applies.
        self._injected_factory = provider_factory is not None
        self._cancel_requested = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._runtime: object | None = None
        self._closed = False

    @property
    def spec(self) -> RunSpec:
        """The run this session was built for (tests assert the kernel passed the worktree)."""
        return self._spec

    def prompt(self) -> RunOutcome:
        """Run to one terminal event. Pre-flight failures become an `error` outcome, not a raise."""
        if self._cancel_requested:
            return RunOutcome(stop_reason=CANCELLED)
        try:
            return asyncio.run(self._drive())
        except RunStartError as failure:
            return RunOutcome(stop_reason=ERROR, error_code=failure.code)
        except Exception:  # a bug in the composition must still end the task (orchestrator D15)
            logger.exception("native run failed unexpectedly")
            return RunOutcome(stop_reason=ERROR, error_code="INTERNAL")

    def cancel(self) -> None:
        """Ask the live run to stop (thread-safe; a run that has not started is not run at all)."""
        self._cancel_requested = True
        loop, runtime = self._loop, self._runtime
        if loop is None or runtime is None or loop.is_closed():
            return
        run_id = self._spec.run_id

        def _abort() -> None:
            task = asyncio.ensure_future(runtime.abort(run_id))  # type: ignore[attr-defined]
            task.add_done_callback(_consume_exception)

        try:
            loop.call_soon_threadsafe(_abort)
        except RuntimeError:  # the loop finished between the check and the call
            return

    def close(self) -> None:
        """Idempotent teardown; the native session owns no process, pipe or file handle."""
        self._closed = True

    async def _drive(self) -> RunOutcome:
        """Construct the seams, drive the loop and map its single terminal event."""
        from postel_studio.runtime.loop import LoopRuntime  # local: keeps import order obvious

        self._loop = asyncio.get_running_loop()
        workspace = Path(self._spec.workspace)
        if not workspace.is_dir():
            raise RunStartError("INTERNAL", "the run's worktree is not a directory")
        custom_rules = self._custom_rules()
        resolved, config = self._resolve()
        model = ModelRef(provider=resolved.protocol, model_id=resolved.model)
        provider = self._provider_factory(model, config)
        audit = RunAudit(bot_id=self._spec.bot_id, permission=self._spec.permission)
        registry = ToolRegistry(
            workspace,
            audit=audit,
            max_output_bytes=self._limits.max_tool_output_bytes,
        )
        gate = RuleApprovalGate(resolver=approval_path_resolver(workspace))
        park = InMemoryApprovalPark(timeout_seconds=self._approval_timeout)
        runtime = LoopRuntime(provider, executor=registry, gate=gate, park=park)
        request = RunRequest(
            run_id=self._spec.run_id,
            thread_id=self._spec.thread_id,
            bot_id=self._spec.bot_id,
            model=model,
            system_prompt="",
            messages=(Message(role="user", content=self._spec.prompt),),
            tools=registry.descriptors(),
            limits=self._limits,
            approval_policy=policy_for(
                self._spec.permission, self._spec.approval_mode, custom_rules
            ),
            workspace=WorkspaceRef(path=str(workspace), branch=""),
            reasoning_effort=resolved.reasoning_effort,
        )
        events: list[AgentRuntimeEvent] = []
        text_parts: list[str] = []
        terminal: AgentRuntimeEvent | None = None
        self._runtime = runtime
        try:
            async for event in runtime.run(request):
                events.append(event)
                if isinstance(event, TextDeltaEvent):
                    text_parts.append(event.delta)
                elif isinstance(event, ToolDoneEvent) and event.state == "denied":
                    await audit.record_denial(tool=event.name, call_id=event.call_id)
                elif isinstance(event, (RunDoneEvent, RunErrorEvent, RunCancelledEvent)):
                    terminal = event
        finally:
            self._runtime = None
            self._loop = None
        return _outcome_from_terminal(terminal, text="".join(text_parts), events=events)

    def _custom_rules(self) -> tuple[ApprovalRuleSpec, ...]:
        """Read the current custom rules for this run; a malformed stored value fails the run."""
        if self._approval_rules is None:
            return ()
        try:
            return tuple(self._approval_rules())
        except ApprovalRulesInvalidError:
            raise RunStartError("INVALID_PARAMS", MSG_APPROVAL_RULES_INVALID) from None

    def _resolve(self) -> tuple[ResolvedProvider, ProviderConfig]:
        """One resolution for this run (D08 D5). Pre-flight failures become `RunStartError`."""
        if self._resolver is None or self._injected_factory:
            model = self._config.model_for_new_run(self._spec)
            resolved = ResolvedProvider(
                provider=model.provider,
                protocol=model.provider,
                base_url=self._config.base_url,
                model=model.model_id,
                api_key=self._config.api_key,
                source="environment",
            )
            return resolved, self._config
        try:
            resolved = self._resolver.resolve(self._spec.stored_provider, self._spec.stored_model)
        except ProviderUnavailableError as exc:
            raise RunStartError(exc.code, exc.message) from None
        config = ProviderConfig(
            provider=resolved.protocol,
            model=resolved.model,
            base_url=resolved.base_url,
            api_key=resolved.api_key,
        )
        if not config.available:
            raise RunStartError(
                "ADAPTER_UNAVAILABLE", "resolved provider is incomplete (protocol/base/model/key)"
            )
        return resolved, config


class NativeSessionFactory:
    """The production `SessionFactory` (A01-A4): one :class:`NativeSession` per kernel task.

    The optional ``provider_factory`` is the test/acceptance seam that swaps the wire adapter for
    R02's `FakeProvider`; production always uses :func:`build_provider`.
    """

    def __init__(
        self,
        config: ProviderConfig | None = None,
        *,
        resolver: ProviderResolver | None = None,
        limits: Limits | None = None,
        approval_timeout_seconds: float = DEFAULT_APPROVAL_TIMEOUT_SECONDS,
        provider_factory: Callable[[ModelRef, ProviderConfig], ModelProvider] | None = None,
        approval_rules: Callable[[], tuple[ApprovalRuleSpec, ...]] | None = None,
    ) -> None:
        self._config = config if config is not None else ProviderConfig.from_env()
        self._resolver = resolver
        self._limits = limits
        self._approval_timeout_seconds = approval_timeout_seconds
        self._provider_factory = provider_factory
        self._approval_rules = approval_rules

    @property
    def config(self) -> ProviderConfig:
        """The resolved config (the agent RPC surfaces it without the secret)."""
        return self._config

    def __call__(self, spec: RunSpec) -> AgentSession:
        return NativeSession(
            spec,
            config=self._config,
            resolver=self._resolver,
            limits=self._limits,
            approval_timeout_seconds=self._approval_timeout_seconds,
            provider_factory=self._provider_factory,
            approval_rules=self._approval_rules,
        )


__all__ = [
    "API_KEY_FALLBACKS",
    "APPROVAL_MODES",
    "AUDIT_SOURCE",
    "DEFAULT_APPROVAL_TIMEOUT_SECONDS",
    "DEFAULT_BASE_URL",
    "DEFAULT_LIMITS",
    "DEFAULT_MODEL",
    "DEFAULT_PROVIDER",
    "ENV_API_KEY",
    "ENV_BASE_URL",
    "ENV_MODEL",
    "ENV_PROVIDER",
    "MSG_APPROVAL_RULES_INVALID",
    "NATIVE_CAPABILITIES",
    "PERMISSIONS",
    "PUSH_ORIGIN_PATTERN",
    "SUPPORTED_PROVIDERS",
    "NativeSession",
    "NativeSessionFactory",
    "ProviderConfig",
    "ProviderResolver",
    "RunAudit",
    "build_provider",
    "limits_for",
    "policy_for",
]
