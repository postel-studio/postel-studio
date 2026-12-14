"""D04's `RunFactory`, finally wired: a chat run driven by A01's native runtime.

D04 froze the seam and recorded, in its own open items, that **production run wiring is A01's**
(`docs/design/issues/D04-rpc-core.md` U-D04-2): `api/app.py` declares
``run_factory: RunFactory | None`` and the shipped `api/server.py` never passes one, so every
`thread.send` in the shipped kernel persisted the user message + a queued run and then failed it
with ``ADAPTER_UNAVAILABLE``. A01 wired ``provider_factory`` into `runner.NativeSessionFactory`
(the **task** path) and never filled D04's separate seam. U02 is the first slice with a
user-visible conversation, so it is the slice that cannot be accepted without this wiring — the
wave lead approved filling it here, in its own commit, bounded to this one module plus one line in
`api/app.py`.

What this module is, and what it is not
---------------------------------------
It is a **composition root**, the mirror image of `runner.py`: it turns one
:class:`~postel_studio.api.runs.RunSpec` (plain data D04 already resolved: bot, provider/model,
history, workspace, approval mode) into the runtime objects the loop needs. It owns no state, writes
nothing and publishes nothing: D04's `RunsService` remains the only writer (every event row is
persisted before the mapped topic is published, D19 rule 1) and the only publisher.

Explicitly **not** here:

* **A second store.** R06's ``SQLiteRunStore`` writes the same ``events``/``messages``/``runs`` rows
  D04's `ProtocolStore` writes. Wiring both would give one run two recorders: two event rows per
  event, and the per-thread ``seq`` allocated twice. R06 absorbing D04's state binding is D04's own
  open item **U-D04-1** (``protocol_store.py``'s docstring says the same), and that is not this
  slice's call. So the recorder stays D04's and this module **reports** the conflict instead of
  creating it (``docs/design/issues/U02-chat.md`` §8 item 1). The audit sink **is** wired here
  (`RunAudit`), so tool calls land in the existing ``audit.jsonl`` surface ``audit.list`` reads.
* **The scheduler (R08).** One run is built on demand; nothing here claims, retries or queues.
* **Credentials.** The provider comes from the injected ``provider_factory`` (the test/acceptance
  seam A01 defined) or from :func:`postel_studio.runner.build_provider` reading the environment.
  A run with no configured provider fails as ``ADAPTER_UNAVAILABLE`` — never a fabricated answer.

Layering
--------
This is an L3 file that imports the L2/L1 runtime (`runner`, `runtime.*`) — the one direction every
other L3 handler avoids. It lives in `api/` precisely because it is the composition root for a D04
seam; `scripts/gate-layers.py` registers it with that allowance spelled out in the entry's comment,
instead of leaving it unregistered (an unregistered module is a module with no rules).
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final

from postel_studio.api.runs import DEFAULT_LIMITS, RunSpec
from postel_studio.domain.protocol import ApprovalRulesInvalidError, ApprovalRuleSpec
from postel_studio.domain.providers import ProviderUnavailableError
from postel_studio.domain.trajectory import build_run_snapshot, encode_run_snapshot
from postel_studio.run_spec import RunStartError
from postel_studio.runner import (
    MSG_APPROVAL_RULES_INVALID,
    ProviderConfig,
    ProviderResolver,
    RunAudit,
    build_provider,
    policy_for,
)
from postel_studio.runtime.approvals import InMemoryApprovalPark, RuleApprovalGate
from postel_studio.runtime.contract import (
    AgentRuntime,
    Limits,
    Message,
    ModelRef,
    RunRequest,
    WorkspaceRef,
)
from postel_studio.runtime.loop import LoopRuntime
from postel_studio.runtime.providers import ModelProvider
from postel_studio.runtime.tools.registry import ToolRegistry
from postel_studio.runtime.tools.workspace import approval_path_resolver

logger = logging.getLogger(__name__)

#: The registered 07 §1.3 code for "this run cannot start" (D04 uses it for a missing provider).
ADAPTER_UNAVAILABLE: Final = "ADAPTER_UNAVAILABLE"
#: Message carried to D04 when no provider can be built. Static text: no path, no secret, no stack.
MSG_NO_PROVIDER: Final = "没有配置模型提供方，这次运行没有开始"

#: How long a chat run may park on an approval ask: long enough for a person to answer, short enough
#: that a parked run cannot hold a worker thread forever (R05's own default is 600s).
APPROVAL_TIMEOUT_SECONDS: Final = 600.0


class NativeRunFactory:
    """Builds a real :class:`~postel_studio.runtime.loop.LoopRuntime` for one chat run (D04 seam).

    ``provider_factory`` is A01's injected seam (tests and the browser acceptance pass R02's
    `FakeProvider`); when it is ``None`` the production adapter is built from
    :class:`~postel_studio.runner.ProviderConfig`. The park is injected because D04's `run.approve`
    decides on **one** instance shared with the run (spec D9: one channel, two directions); without
    it an ``ask`` would have nobody to answer it. ``limits`` / ``audit_factory`` are test seams.
    """

    def __init__(
        self,
        *,
        config: ProviderConfig | None = None,
        provider_factory: Callable[[ModelRef, ProviderConfig], ModelProvider] | None = None,
        park: InMemoryApprovalPark | None = None,
        limits: Limits | None = None,
        approval_timeout_seconds: float = APPROVAL_TIMEOUT_SECONDS,
        audit_factory: Callable[[RunSpec], RunAudit] | None = None,
        resolver: ProviderResolver | None = None,
        record_model: Callable[[str, str, str], None] | None = None,
        record_input: Callable[[str, str], object] | None = None,
        approval_rules: Callable[[], tuple[ApprovalRuleSpec, ...]] | None = None,
    ) -> None:
        self._config = config if config is not None else ProviderConfig.from_env()
        self._provider_factory = provider_factory
        self._injected_factory = provider_factory is not None
        self._park = park
        self._limits = limits or DEFAULT_LIMITS
        self._approval_timeout = approval_timeout_seconds
        # D08 (D5): resolve the run's endpoint from the provider registry. `None` keeps A01's
        # env-only behaviour for embedded use; `api/app.py` always injects the real resolver.
        self._resolver = resolver
        # U16: record the provider/model this run **actually resolved** onto its row. D08 D5 asks
        # for it and the injection point is here, because this is the only place that knows the
        # answer before the first token. `None` keeps embedded/test use free of the store.
        self._record_model = record_model
        # U21a: record the one snapshot this run **saw** (system prompt, history, tools, resolved
        # endpoint, limits, approval policy, workspace, Bot identity). This is the same seam as
        # `record_model` for the same reason: `build` is the only place that holds every resolved
        # value at once. `None` keeps embedded/test use free of the store.
        self._record_input = record_input
        # U28 D3: called once per `build()` (the next run reads the current settings, no cache).
        self._approval_rules = approval_rules
        self._audit_factory = audit_factory or (
            lambda spec: RunAudit(bot_id=spec.bot_id, permission=spec.permission)
        )

    @property
    def config(self) -> ProviderConfig:
        """The resolved provider config (D04/agents surfaces it without the secret, like A01)."""
        return self._config

    # -- RunFactory ---------------------------------------------------------------------------
    def build(self, spec: RunSpec) -> tuple[AgentRuntime, RunRequest]:
        """Build the runtime + request for ``spec`` (D04 fails the run if this raises)."""
        resolved = None
        if self._resolver is not None and not self._injected_factory:
            try:
                resolved = self._resolver.resolve(spec.provider, spec.model)
            except ProviderUnavailableError as exc:
                raise RunStartError(exc.code, exc.message) from None
            config = ProviderConfig(
                provider=resolved.protocol,
                model=resolved.model,
                base_url=resolved.base_url,
                api_key=resolved.api_key,
            )
            model = ModelRef(provider=resolved.protocol, model_id=resolved.model)
            if self._record_model is not None:
                # The identity that won (`provider` is the registry id, not the protocol), which is
                # what an audit needs to answer "which provider/model produced this run".
                self._record_model(spec.run_id, resolved.provider, resolved.model)
        else:
            config = self._config
            model = ModelRef(provider=spec.provider, model_id=spec.model)
        provider = self._provider(model, config)
        # D04's `_spec_for` creates the Bot's memory workspace before building the spec
        # (`ensure_memory_space_for_id`), so the root is a directory by the time we get here; a
        # missing one is a genuine bug and `ToolRegistry` raises its own ValueError, which D04 turns
        # into a failed run rather than a silent success.
        registry = ToolRegistry(
            Path(spec.workspace_path),
            audit=self._audit_factory(spec),
            max_output_bytes=self._limits.max_tool_output_bytes,
        )
        gate = RuleApprovalGate(resolver=approval_path_resolver(Path(spec.workspace_path)))
        runtime = LoopRuntime(provider, executor=registry, gate=gate, park=self._park)
        messages = _history(spec)
        tools = registry.descriptors()
        approval_policy = policy_for(spec.permission, spec.approval_mode, self._custom_rules())
        workspace = WorkspaceRef(path=spec.workspace_path, branch=spec.workspace_branch or "")
        request = RunRequest(
            run_id=spec.run_id,
            thread_id=spec.thread_id,
            bot_id=spec.bot_id,
            model=model,
            system_prompt=spec.system_prompt,
            messages=messages,
            tools=tools,
            limits=self._limits,
            approval_policy=approval_policy,
            workspace=workspace,
            reasoning_effort=resolved.reasoning_effort if resolved is not None else None,
        )
        self._record_snapshot(
            spec,
            request=request,
            provider=resolved.provider if resolved is not None else spec.provider,
            protocol=resolved.protocol if resolved is not None else config.provider,
            model_id=resolved.model if resolved is not None else model.model_id,
            base_url=resolved.base_url if resolved is not None else config.base_url,
            reasoning_effort=resolved.reasoning_effort if resolved is not None else None,
        )
        return runtime, request

    def _custom_rules(self) -> tuple[ApprovalRuleSpec, ...]:
        """Read the current custom rules for this run (U28 D3); a bad stored value fails closed."""
        if self._approval_rules is None:
            return ()
        try:
            return tuple(self._approval_rules())
        except ApprovalRulesInvalidError:
            raise RunStartError("INVALID_PARAMS", MSG_APPROVAL_RULES_INVALID) from None

    # -- internals ----------------------------------------------------------------------------
    def _record_snapshot(
        self,
        spec: RunSpec,
        *,
        request: RunRequest,
        provider: str,
        protocol: str,
        model_id: str,
        base_url: str,
        reasoning_effort: str | None,
    ) -> None:
        """Write the one `run_inputs` row for this run (U21a §1.2).

        Every value comes from the objects the loop is about to receive (`request`), never from a
        re-derivation: ``history.chars`` counts the messages **actually sent** (empty ones were
        filtered by `_history`), and the tool table is the registry's own descriptors. Written once;
        a second build for the same run is a no-op at the store (U21a §1).

        A recorder failure is not a run failure: the run has a provider, a runtime and a request at
        this point, and refusing to answer because bookkeeping failed would lose the answer the user
        asked for. Storage errors are logged with the run id only (never the snapshot).
        """
        if self._record_input is None:
            return
        policy = request.approval_policy
        snapshot = build_run_snapshot(
            system_prompt=request.system_prompt,
            history_count=len(request.messages),
            history_chars=sum(len(message.content) for message in request.messages),
            tools=[
                (descriptor.name, _schema_bytes(descriptor.input_schema))
                for descriptor in request.tools
            ],
            provider=provider,
            protocol=protocol,
            model=model_id,
            base_url=base_url,
            reasoning_effort=reasoning_effort,
            max_turns=request.limits.max_turns,
            max_tokens=request.limits.max_tokens,
            max_wall_seconds=request.limits.wall_clock_seconds,
            max_tool_output_bytes=request.limits.max_tool_output_bytes,
            approval_mode=str(policy.mode),
            approval_rules=[
                {
                    "tool": rule.tool,
                    "category": rule.category,
                    "path_glob": rule.path_glob,
                    "command_pattern": rule.command_pattern,
                    "effect": str(rule.effect),
                }
                for rule in policy.rules
            ],
            workspace_path=request.workspace.path,
            workspace_branch=request.workspace.branch,
            workspace_worktree_id=spec.workspace_worktree_id,
            bot_id=spec.bot_id,
            bot_name=spec.bot_name,
            bot_role=spec.bot_role,
            bot_permission=spec.permission,
            created_at=time.time(),
        )
        try:
            self._record_input(spec.run_id, encode_run_snapshot(snapshot))
        except Exception:  # bookkeeping must not lose the run's answer
            logger.exception("run %s: recording its trajectory snapshot failed", spec.run_id)

    def _provider(self, model: ModelRef, config: ProviderConfig) -> ModelProvider:
        """The wire adapter for this model; a run with no usable provider fails honestly."""
        if self._provider_factory is not None:
            return self._provider_factory(model, config)
        try:
            return build_provider(model, config)
        except RunStartError as failure:
            # Missing key / unsupported provider: the run did not start, and D04 maps the code.
            logger.warning("chat run cannot start: %s", failure.code)
            raise
        except Exception:  # a broken credential store must fail the run, not the kernel
            logger.exception("chat run cannot build its provider")
            raise RunStartError(ADAPTER_UNAVAILABLE, MSG_NO_PROVIDER) from None


def _history(spec: RunSpec) -> tuple[Message, ...]:
    """The spec's stored history, in the shape the loop expects.

    D04 builds it from the thread's messages (role + body, oldest first, at most `HISTORY_LIMIT`).
    The newest user message is the run's prompt and is already the last entry, so it is passed
    through once. Empty bodies are dropped: an empty `user`/`assistant` message is not a turn, and
    handing it to the provider only burns context.
    """
    messages: list[Message] = []
    for message in spec.history:
        if message.role not in ("user", "assistant", "system"):
            continue
        text = message.content if isinstance(message.content, str) else ""
        if not text:
            continue
        messages.append(Message(role=message.role, content=text))
    return tuple(messages)


def _schema_bytes(schema: Mapping[str, object]) -> int:
    """UTF-8 bytes of one tool's input schema, serialised the way the snapshot is (U21a §1.1).

    Only the **size** is stored: the schema body is a code constant (`runtime/tools/*`), and copying
    it into every run would both bloat the row and freeze a description that the live code has since
    changed. The size is the fact a trajectory can honestly keep ("the model was offered N bytes of
    description").
    """
    return len(
        json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    )


__all__ = [
    "ADAPTER_UNAVAILABLE",
    "APPROVAL_TIMEOUT_SECONDS",
    "MSG_NO_PROVIDER",
    "NativeRunFactory",
]
