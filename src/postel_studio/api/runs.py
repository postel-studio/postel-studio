"""D04 run orchestration: build a spec, drive the runtime, persist + publish every event.

The seam (spec D11): `api/app.py` injects a :class:`RunFactory`; with `None` a send still persists
the message and a `queued` run, and the executor fails that run **honestly** with
`ADAPTER_UNAVAILABLE` ("no model provider is configured"). A01 routes the native provider through
this same seam; R05 injects the approval decision sink; R06 replaces the state binding.

Ordering rules (spec D19, the reason the event mapper is not a one-liner):

1. **persist before publish** — every runtime event is written to `events` (per-thread `seq`
   assigned by the store) *before* the mapped topic is published. Reverse check D04 #2 swaps these.
2. **exactly one terminal state** — the loop that consumes the iterator yields at most one terminal
   runtime event; the executor maps it to one run transition, and a stream that ends without a
   terminal is a bug reported as `failed` + `INTERNAL` (never silently "done").
3. **no publish after terminal** — after the terminal transition the executor only writes the
   session/usage rows; it publishes nothing more.

Cancellation is cooperative and thread-safe: `cancel` calls `runtime.abort` on the loop that is
iterating (a direct call from the gateway thread would touch another thread's event loop), the run
stays `running` until `run.cancelled` arrives, which is the same shape as M3's `task.cancel`.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Final, Protocol, cast

from postel_studio.api import frames
from postel_studio.api.protocol_errors import guarded
from postel_studio.api.protocol_payload import message_payload, run_payload, session_payload
from postel_studio.api.protocol_store import (
    MessageRow,
    ProtocolStore,
    RunRow,
    SettingsStore,
    StoreStateError,
    new_approval_id,
    new_message_id,
)
from postel_studio.domain import protocol
from postel_studio.domain.protocol import RUN_ACTIVE
from postel_studio.domain.state import BotIdentity, provider_for_new_run
from postel_studio.domain.workspaces import WorkspaceSelection
from postel_studio.markers import view as markers_view
from postel_studio.run_spec import RunStartError
from postel_studio.runner import ProviderConfig
from postel_studio.runtime.approvals import (
    APPROVAL_DECISIONS,
    APPROVAL_SCOPES,
    ApprovalDecision,
    ApprovalError,
    InMemoryApprovalPark,
    UnknownApprovalError,
)
from postel_studio.runtime.contract import (
    AgentRuntime,
    Limits,
    Message,
    MessageRole,
    RunRequest,
)
from postel_studio.runtime.events import (
    AgentRuntimeEvent,
    AskEvent,
    RunCancelledEvent,
    RunDoneEvent,
    RunErrorEvent,
    RunStartedEvent,
    TextDeltaEvent,
    TextDoneEvent,
    ToolDoneEvent,
    ToolStartedEvent,
    ToolUpdatedEvent,
    UsageEvent,
    event_to_dict,
)
from postel_studio.storage.db import BotStore
from postel_studio.storage.paths import (
    bot_memory_dir_for_id,
    ensure_memory_space_for_id,
)
from postel_studio.worktree_service import WorktreeLifecycleError

logger = logging.getLogger(__name__)

#: Provider/runtime codes used in `errorCode` (doc 16 §4's normalised namespace, not 07 §1.3).
ADAPTER_UNAVAILABLE: Final = "ADAPTER_UNAVAILABLE"
INTERNAL: Final = "INTERNAL"
INVALID_PARAMS: Final = "INVALID_PARAMS"
NOT_SUPPORTED: Final = "NOT_SUPPORTED"
RUN_BUSY: Final = "RUN_BUSY"

MSG_RUN_NOT_FOUND: Final = "找不到这个运行"
MSG_RUN_ENDED: Final = "运行已结束，不能再取消"
MSG_RUN_BUSY: Final = "这个 Bot 已有运行中的任务，等它结束再试"
MSG_NO_USER_MESSAGE: Final = "这个会话里没有可重试的用户消息"
MSG_NO_PROVIDER: Final = "没有配置模型提供方（由 A01 负责接线）"
MSG_NO_MODEL: Final = "没有配置默认模型"
MSG_APPROVAL_NOT_WIRED: Final = "审批通道没有接入（审批门 R05 需要在组合根注入）"
MSG_APPROVAL_INVALID: Final = "decision 必须是 allow 或 deny"
MSG_APPROVAL_SCOPE_INVALID: Final = "scope 必须是 once 或 run"
MSG_APPROVAL_UNKNOWN: Final = "找不到这个审批请求（未知、已过期或已处理）"
MSG_APPROVAL_WRONG_RUN: Final = "这个审批请求不属于该运行"
MSG_NO_BROADCAST: Final = "这个会话只能点一个 Bot（广播只用在群聊和仓库会话）"
MSG_FOREIGN_TARGET: Final = "点名的 Bot 不属于这个会话"

#: U23（M5 §3 的裁决）：`botIds` 里多于一个 id 只允许出现在这两种"房间"线程上。
_BROADCAST_KINDS: Final = frozenset({"group", "repo"})

#: Defaults for one run (doc 16 §1/§3). R08's scheduler will override per Bot; D04 uses the M1
#: numbers so a run cannot loop or spend forever.
DEFAULT_LIMITS: Final = Limits(
    max_turns=50,
    max_tokens=100_000,
    wall_clock_seconds=600.0,
    max_tool_output_bytes=protocol.TOOL_OUTPUT_MAX_BYTES,
    max_subagent_depth=1,
)

#: How much history one run may replay (a run is not a memory dump; R06 compacts the rest).
HISTORY_LIMIT: Final = 100


class EventPublisher(Protocol):
    """The publish side of the event hub (S10 D11); `EventHub` satisfies it structurally."""

    def publish(self, topic: str, data: dict[str, object]) -> None:
        """Publish one topic payload to the subscribed connections."""
        ...


class NullPublisher:
    """No hub wired (unit tests / old wiring): events are persisted but nobody hears them."""

    def publish(self, topic: str, data: dict[str, object]) -> None:
        return


@dataclass(frozen=True, slots=True)
class RunSpec:
    """Everything a :class:`RunFactory` needs to build one run (spec D11).

    It is a plain data object on purpose: tests inspect it to prove the resolved provider/model,
    history, workspace and approval mode are the ones the Bot/settings actually said.
    """

    run_id: str
    thread_id: str
    bot_id: str
    bot_name: str
    permission: str
    approval_mode: str
    provider: str
    model: str
    system_prompt: str
    history: tuple[Message, ...]
    workspace_path: str
    workspace_branch: str
    park: InMemoryApprovalPark | None = None
    #: V09 (issue #127, §0.2(a)): the Bot's **memory** directory for this run. It never follows
    #: the workspace pointer — the charter is read from the bot-level home — and since the Q1 ruling
    #: on #127 it is per `(bot, repo)` when the run stands in a checkout, bot-level otherwise.
    memory_path: str = ""
    #: The checkout the run resolved from the pointer, if any (`runs.workspace_worktree_id`).
    workspace_worktree_id: str | None = None
    #: The repo the workspace belongs to (`None` for the memory root).
    workspace_repo_id: str | None = None
    #: U21a: the Bot's administrative role at run construction (`manager|worker`). It travels in
    #: the spec because `_spec_for` is the only place that knows the Bot row, while the trajectory
    #: snapshot is written later in `NativeRunFactory.build` (U21a §5 D1). Empty when a factory is
    #: driven by hand (embedded/tests) — the snapshot then says empty rather than inventing a role.
    bot_role: str = ""


class RunFactory(Protocol):
    """Injected by the composition root (A01 in production; tests inject fakes)."""

    def build(self, spec: RunSpec) -> tuple[AgentRuntime, RunRequest]:
        """Construct the runtime and its request for one run (may raise; the run then fails)."""
        ...


class WorkspaceResolver(Protocol):
    """V09 §2 D2: the pointer read at run construction (never a run parameter).

    The caller's ladder is passed in because the effective level is ``min(ladder, grant)`` over the
    repo the pointer names — the composition root owns the grant table, this module owns nothing.
    """

    def __call__(self, bot_id: str, ladder: str, run_id: str) -> WorkspaceSelection | None: ...


class SubmissionLink(Protocol):
    """U05-S20: the submission context one run can honestly carry into `approval.requested`.

    The composition root owns it because the answer is two V02/V03 reads (the Bot's active
    workstream in the repo, then that workstream's active submission) that this handler must not
    reach into. It returns the submission id that already exists **at the moment of the ask**, or
    ``None`` when there is none — this module never invents an id for a submission the run has not
    created yet (U05s20 §1).
    """

    def __call__(self, repo_id: str, bot_id: str) -> str | None: ...


class _RunFailureError(Exception):
    """A run that cannot start; `code` is a stable code for `runs.error_code`."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _fail(code: str, message: str) -> frames.FrameError:
    return frames.FrameError(code, message)


@guarded
class RunsService:
    """`run.*` + `session.get`: the executor, the cancel/retry paths and the event mapper."""

    def __init__(
        self,
        store: ProtocolStore,
        bots: BotStore,
        settings: SettingsStore,
        *,
        publisher: EventPublisher | None = None,
        factory: RunFactory | None = None,
        spawn: Callable[[Callable[[], None]], None] | None = None,
        park: InMemoryApprovalPark | None = None,
        workspace_resolver: WorkspaceResolver | None = None,
        workspace_release: Callable[[str], object] | None = None,
        submission_link: SubmissionLink | None = None,
    ) -> None:
        self._store = store
        self._bots = bots
        self._settings = settings
        self._publisher: EventPublisher = publisher or NullPublisher()
        self._factory = factory
        self._spawn = spawn or _spawn_thread
        # R05's one-shot parking channel: the SAME instance is passed to the loop through
        # `RunSpec.park` and is what `run.approve` decides on (one channel, two directions).
        self._park = park
        # V09 (issue #127, §2 D2): the pointer read + the run's lease. Both are injected because the
        # grant table and the worktrees store are the composition root's, not this handler's; `None`
        # keeps the pre-V09 behaviour exactly (a run rooted in the Bot's memory directory).
        self._workspace_resolver = workspace_resolver
        self._workspace_release = workspace_release
        # U05-S20: the approval card's way into the submission page. `None` keeps the pre-U05s20
        # payload exactly (`submissionId` is then always null, which is the truth when nothing is
        # wired — it never guesses an id).
        self._submission_link = submission_link
        # run_id -> the checkout it leased, so the terminal path can give it back (B19). The pointer
        # does NOT move back: the Bot keeps standing where it was moved to.
        self._run_workspaces: dict[str, str] = {}
        self._active: dict[str, tuple[asyncio.AbstractEventLoop, AgentRuntime]] = {}
        # approval_id -> (run_id, thread_id): the frame layer's view of the park's pending asks.
        self._asks: dict[str, tuple[str, str]] = {}
        self._lock = threading.Lock()

    # -- U08: the marker render model for a body this executor just created -------------------
    def _marker_lookup(self) -> markers_view.BotLookup:
        """`bots` **including tombstones**: deleted history must still render (doc 14 §5)."""

        def lookup(bot_id: str) -> markers_view.BotIdentity | None:
            bot = self._bots.get_global(bot_id)
            if bot is None:
                return None
            return markers_view.identity(bot.bot_id, bot.name, deleted=bot.deleted)

        return lookup

    def _message_payload(self, row: MessageRow) -> dict[str, object]:
        """One message + its U08 model (a single body, so one batch of one)."""
        model = markers_view.body_model(row.body, trusted=True, lookup=self._marker_lookup())
        return message_payload(row, body_model=model)

    # -- public RPC methods --------------------------------------------------------------------
    def status(self, params: dict[str, object]) -> dict[str, object]:
        """`run.status {runId}` → the run payload."""
        run = self._require_run(params)
        return run_payload(run, self._store.usage_for_run(run.run_id))

    def cancel(self, params: dict[str, object]) -> dict[str, object]:
        """`run.cancel {runId}`: queued → cancelled now; running → cooperative abort."""
        run = self._require_run(params)
        if run.state in protocol.RUN_TERMINAL:
            raise _fail(INVALID_PARAMS, MSG_RUN_ENDED)
        updated = self._cancel(run)
        return run_payload(updated or run, self._store.usage_for_run(run.run_id))

    def retry(self, params: dict[str, object]) -> dict[str, object]:
        """`run.retry {runId}` → a new queued run from the thread's last user message.

        No prompt column is added: the transcript is the source of truth (R06 owns it), so the
        retried prompt is the newest `user` message at or before the original run's `created_at`.
        """
        run = self._require_run(params)
        active = self._store.active_run_for_bot(run.bot_id)
        if active is not None:
            raise _fail(RUN_BUSY, MSG_RUN_BUSY)
        message = self._store.last_user_message_at_or_before(run.thread_id, run.created_at)
        if message is None:
            raise _fail(INVALID_PARAMS, MSG_NO_USER_MESSAGE)
        try:
            new_run = self._store.insert_run(
                run.thread_id,
                run.bot_id,
                origin="user",
                provider=run.provider,
                model=run.model,
            )
        except (
            Exception
        ) as exc:  # IntegrityError from runs_active_per_bot is the only realistic one
            raise _fail(RUN_BUSY, MSG_RUN_BUSY) from exc
        self._publish(
            "run.updated",
            {"runId": new_run.run_id, "threadId": new_run.thread_id, "state": new_run.state},
        )
        self._spawn(lambda: self.execute(new_run.run_id))
        return {"run": run_payload(new_run, None)}

    def approve(self, params: dict[str, object]) -> dict[str, object]:
        """`run.approve {runId, approvalId, decision, scope?}` — decide one parked ask (spec D9).

        Routes the answer to R05's `InMemoryApprovalPark` on the executor's event loop (a Future set
        from the gateway thread would not be thread-safe), persists the decision on the `approvals`
        row, publishes `approval.resolved`, and lets the loop resume exactly once. Unknown /
        expired / consumed / wrong-run approvals are `INVALID_PARAMS` (the park's one-shot semantics
        are the authority; no new code is invented for them).
        """
        run = self._require_run(params)
        approval_id = protocol.require_id(params, "approvalId")
        decision_value = params.get("decision")
        if not isinstance(decision_value, str) or decision_value not in APPROVAL_DECISIONS:
            raise _fail(INVALID_PARAMS, MSG_APPROVAL_INVALID)
        scope = params.get("scope", "once")
        if not isinstance(scope, str) or scope not in APPROVAL_SCOPES:
            raise _fail(INVALID_PARAMS, MSG_APPROVAL_SCOPE_INVALID)
        if self._park is None:
            raise _fail(NOT_SUPPORTED, MSG_APPROVAL_NOT_WIRED)
        if run.state not in {"running", "waiting_approval"}:
            raise _fail(INVALID_PARAMS, MSG_RUN_ENDED)
        with self._lock:
            ask = self._asks.get(approval_id)
        if ask is None:
            raise _fail(INVALID_PARAMS, MSG_APPROVAL_UNKNOWN)
        if ask[0] != run.run_id:
            raise _fail(INVALID_PARAMS, MSG_APPROVAL_WRONG_RUN)
        decided = self._decide(ask[0], approval_id, allow=decision_value == "allow", scope=scope)
        self._store.decide_approval(
            approval_id,
            decision=str(decision_value),
            decided_at=decided.decided_at,
            decided_by=decided.decided_by,
        )
        with self._lock:
            self._asks.pop(approval_id, None)
        if run.state == "waiting_approval":
            resumed = self._store.transition_run(run.run_id, "running")
            if resumed is not None:
                self._publish(
                    "run.updated",
                    {"runId": resumed.run_id, "threadId": resumed.thread_id, "state": "running"},
                )
        self._publish(
            "approval.resolved",
            {
                "threadId": run.thread_id,
                "runId": run.run_id,
                "approvalId": approval_id,
                "decision": decision_value,
                "scope": decided.scope,
            },
        )
        return {
            "approvalId": approval_id,
            "runId": run.run_id,
            "threadId": run.thread_id,
            "decision": decided.decision,
            "scope": decided.scope,
            "decidedAt": decided.decided_at,
            "decidedBy": decided.decided_by,
        }

    def _decide(
        self, run_id: str, approval_id: str, *, allow: bool, scope: str
    ) -> ApprovalDecision:
        """Call the park's one-shot decision on the loop that is awaiting it, synchronously.

        The waiting future belongs to the executor's event loop; `future.set_result` from the
        gateway thread would be a cross-thread loop mutation. So the coroutine is scheduled on that
        loop and the gateway thread waits for it (a decision is local and immediate).
        """
        park = self._park
        assert park is not None
        with self._lock:
            active = self._active.get(run_id)
        if active is None:
            raise _fail(INVALID_PARAMS, MSG_APPROVAL_UNKNOWN)
        loop = active[0]
        outcome: concurrent.futures.Future[ApprovalDecision] = concurrent.futures.Future()

        async def _run() -> None:
            try:
                result = await park.decide_by_id(
                    approval_id,
                    allow=allow,
                    scope=scope,  # type: ignore[arg-type]
                )
            except ApprovalError as exc:
                outcome.set_exception(exc)
            except Exception as exc:  # pragma: no cover - park contract keeps this closed
                outcome.set_exception(exc)
            else:
                outcome.set_result(result)

        loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_run()))
        try:
            return outcome.result(timeout=10.0)
        except (UnknownApprovalError, ApprovalError) as exc:
            raise _fail(INVALID_PARAMS, MSG_APPROVAL_UNKNOWN) from exc
        except concurrent.futures.TimeoutError as exc:  # pragma: no cover - defensive
            raise _fail(INTERNAL, "审批决策超时") from exc

    def session_get(self, params: dict[str, object]) -> dict[str, object] | None:
        """`session.get {threadId, botId?}` → the newest session row, or `null` (no fake row).

        07 §1.2's unknown-id rule (C11 / D06 F5): a thread id nobody created answers
        `INVALID_PARAMS`, the same code `thread.get` answers, instead of a `null` that reads like
        "this thread has no session yet". A **known** thread without a session row still answers
        `null` — that is the documented "no fabricated row" (D04 A8), not an unknown id.
        """
        thread_id = protocol.require_id(params, "threadId")
        bot_id = protocol.optional_id(params, "botId")
        if self._store.get_thread(thread_id) is None:
            raise _fail(INVALID_PARAMS, "找不到这个会话")
        row = self._store.get_session_for_thread(thread_id, bot_id)
        return None if row is None else session_payload(row)

    # -- used by the thread methods ------------------------------------------------------------
    def send(self, params: dict[str, object]) -> dict[str, object]:
        """`thread.send` (spec D7): persist the user message + queued run, start the executor.

        The Bot is the thread's `botId`, or the explicit `botId` for a group/repo thread (validated
        by `ThreadsService` before it gets here). Busy is checked here *and* backed by the
        `runs_active_per_bot` partial unique index; the index is the data-level truth.
        """
        thread_id = protocol.require_id(params, "threadId")
        body = protocol.require_text(params, "body", max_chars=protocol.MESSAGE_MAX_CHARS)
        mentions = (
            protocol.require_list_of_ids(params, "mentions", max_items=protocol.MENTIONS_MAX)
            if params.get("mentions") is not None
            else None
        )
        thread = self._store.get_thread(thread_id)
        if thread is None:
            raise _fail(INVALID_PARAMS, "找不到这个会话")
        # U18：群聊/仓库会话里**不 @ 任何人**就是 broadcast —— 一个回答不够，成员各自答一条；
        # @ 了谁就只答那一个。`botIds` 是这条规则的载体（`bot` 线程忽略它：那是私聊）。
        # U23：上面这条"规则"过去只写在页面里；现在 `_fanout_targets` 拒绝房间之外的广播，
        # `_owned_targets` 再证明每个 id 都属于这个会话——全部通过才写。
        targets = self._fanout_targets(params, thread)
        bots = self._owned_targets(targets, thread)
        for bot in bots:
            # 全部先查完再写：一个已经被占用的 Bot 不该让半条消息落库（要么都派，要么都不派）。
            if self._store.active_run_for_bot(bot.bot_id) is not None:
                raise _fail(RUN_BUSY, MSG_RUN_BUSY)
        message = self._store.insert_message(
            thread_id,
            role="user",
            author_kind="user",
            bot_id=None,
            body=body,
            content=None if mentions is None else {"mentions": mentions},
        )
        self._publish(
            "thread.message.created",
            {"threadId": thread_id, "message": self._message_payload(message)},
        )
        runs: list[RunRow] = []
        for bot in bots:
            try:
                run = self._store.insert_run(
                    thread_id, bot.bot_id, origin="user", provider=bot.provider, model=bot.model
                )
            except StoreStateError:
                raise
            except Exception as exc:  # sqlite3.IntegrityError from runs_active_per_bot
                raise _fail(RUN_BUSY, MSG_RUN_BUSY) from exc
            runs.append(run)
            self._publish(
                "run.updated", {"runId": run.run_id, "threadId": thread_id, "state": run.state}
            )
            # 绑定到这一次迭代的值：循环变量本身会在下一轮被改写（ruff B023 的理由）。
            # `functools.partial` 而不是带默认参数的 lambda —— mypy 推不出后者的类型。
            self._spawn(partial(self.execute, run.run_id))
        first = runs[0]
        return {
            "message": self._message_payload(message),
            "run": run_payload(first, None),
            # 追加字段（老客户端只读 `run`，行为不变）：一条消息派出去的每一个回合。
            "runs": [run_payload(run, None) for run in runs],
        }

    def _fanout_targets(self, params: Mapping[str, object], thread: object) -> list[str]:
        """Who answers this message (U18, narrowed by U23).

        - a `bot` thread: its own Bot, always one (a private chat has one participant);
        - a `group`/`repo` thread: the explicit `botIds` when the page sent one, else the single
          `botId` it always sent.

        The page still decides *how many* (the member list, the mention chips), but it is only one
        client: U23 (the 2026-12-05 ruling, M5 §3) puts the two rules a frame must not be able to
        skip **here**, where the message is written:

        - more than one target is a broadcast, and a broadcast exists only in a room
          (`group`/`repo`) — a PR/issue/bot surface must name exactly one Bot;
        - every id must belong to this conversation — checked by `_owned_targets` below.
        """
        kind = getattr(thread, "kind", "")
        if params.get("botIds") is None:
            return [self._responding_bot(params, thread)]
        raw = protocol.require_list_of_ids(params, "botIds", max_items=protocol.GROUP_FANOUT_MAX)
        # 去重但保持顺序：同一个人答两次没有意义——所以重复 id 不会被当成广播。
        seen: dict[str, None] = {}
        for item in raw:
            seen.setdefault(item, None)
        targets = list(seen)
        if len(targets) > 1 and kind not in _BROADCAST_KINDS:
            raise _fail(protocol.PERMISSION_DENIED, MSG_NO_BROADCAST)
        if kind == "bot":
            # 私聊只有一个参与者：单 id 的 `botIds` 是旧调用方的写法，忽略它。
            return [self._responding_bot(params, thread)]
        return targets

    def _owned_targets(self, targets: Sequence[str], thread: object) -> list[BotIdentity]:
        """Prove every target exists **and belongs to this conversation** (U23).

        Runs before `send` writes anything: one foreign id refuses the whole send, exactly like a
        busy member does (all-or-nothing). Existence keeps its old code (`INVALID_PARAMS`); a Bot
        that exists but is not in the room is `PERMISSION_DENIED` (the ruling's code).

        Ownership is a **data fact**, not page state: group membership for a `group` thread, and
        the `bot.list {repoId}` set (`origin_repo_id`, tombstones excluded) for a `repo` thread.
        The check covers the legacy single `botId` too — `targets` is who this send really reaches,
        whichever field named it, so a crafted frame cannot use the old field as a back door.
        """
        bots: list[BotIdentity] = []
        for target in targets:
            bot = self._bots.get_global(target)
            if bot is None or bot.deleted:
                raise _fail(INVALID_PARAMS, "找不到这个 Bot")
            bots.append(bot)
        kind = getattr(thread, "kind", "")
        if kind == "group":
            group_id = getattr(thread, "group_id", None)
            group = self._store.get_group(group_id) if isinstance(group_id, str) else None
            members: set[str] = set() if group is None else set(group.member_ids)
            if any(bot.bot_id not in members for bot in bots):
                raise _fail(protocol.PERMISSION_DENIED, MSG_FOREIGN_TARGET)
        elif kind == "repo":
            repo_id = getattr(thread, "repo_id", None)
            owned: set[str] = (
                {candidate.bot_id for candidate in self._bots.list_for_repo(repo_id)}
                if isinstance(repo_id, str)
                else set()
            )
            if any(bot.bot_id not in owned for bot in bots):
                raise _fail(protocol.PERMISSION_DENIED, MSG_FOREIGN_TARGET)
        # A `bot` thread has exactly one participant and `_fanout_targets` already collapsed it.
        return bots

    def interrupt_thread(self, params: dict[str, object]) -> dict[str, object]:
        """`thread.interrupt {threadId}`: cancel the thread's active run (idempotent)."""
        thread_id = protocol.require_id(params, "threadId")
        thread = self._store.get_thread(thread_id)
        if thread is None:
            raise _fail(INVALID_PARAMS, "找不到这个会话")
        latest = self._store.latest_run_for_thread(thread_id)
        if latest is None or latest.state not in RUN_ACTIVE:
            return {"threadId": thread_id, "runId": None, "interrupted": False}
        updated = self._cancel(latest)
        return {
            "threadId": thread_id,
            "runId": latest.run_id,
            "interrupted": updated is not None and updated.state in {"cancelled"},
        }

    def cancel_for_bot(self, bot_id: str) -> list[str]:
        """Cancel a Bot's active run (used by `bot.delete`); returns the run ids it touched."""
        run = self._store.active_run_for_bot(bot_id)
        if run is None:
            return []
        self._cancel(run)
        return [run.run_id]

    # -- the executor --------------------------------------------------------------------------
    def execute(self, run_id: str) -> None:
        """Run one queued run to a terminal state (called on a worker thread, never the loop)."""
        run = self._store.get_run(run_id)
        if run is None or run.state != "queued":
            return
        try:
            running = self._store.transition_run(run_id, "running", started_at=time.time())
        except StoreStateError:  # cancelled before the worker woke up
            return
        if running is None:
            return
        self._store.ensure_session(run.thread_id, run.bot_id)
        self._store.set_session_state(run.thread_id, run.bot_id, "active")
        try:
            # V09 (§2 D2): the pointer is read **here**, at run construction. A refusal
            # (PERMISSION_DENIED / WORKTREE_BUSY) fails the run before any tool call.
            spec = self._spec_for(running)
            self._publish(
                "workspace.updated",
                {
                    "threadId": run.thread_id,
                    "runId": run.run_id,
                    "path": spec.workspace_path,
                    "branch": spec.workspace_branch,
                    # V09 additive: which checkout (None = the Bot's memory directory).
                    "worktreeId": spec.workspace_worktree_id,
                    "repoId": spec.workspace_repo_id,
                },
            )
            if spec.workspace_worktree_id is not None:
                # D10 #3: the run row records the workspace it actually used. One column cannot
                # express "two checkouts in one run"; the sequence lives in `workspace_moves`.
                self._store.set_run_workspace(run.run_id, spec.workspace_worktree_id)
                with self._lock:
                    self._run_workspaces[run.run_id] = spec.workspace_worktree_id
            if self._factory is None:
                raise _RunFailureError(ADAPTER_UNAVAILABLE, MSG_NO_PROVIDER)
            runtime, request = self._factory.build(spec)
        except _RunFailureError as exc:
            self._fail_run(running, exc.code, exc.message)
            return
        except RunStartError as exc:
            # U28: a `RunStartError` raised by the composition root carries its own registered
            # code (e.g. a malformed persisted approval rule -> INVALID_PARAMS). Keep it instead of
            # flattening every factory failure into the old "no provider" message.
            self._fail_run(running, exc.code, exc.message)
            return
        except Exception:
            logger.exception("run %s: the run factory failed", run_id)
            self._fail_run(running, ADAPTER_UNAVAILABLE, MSG_NO_PROVIDER)
            return
        try:
            asyncio.run(self._drive(running, runtime, request, repo_id=spec.workspace_repo_id))
        except Exception:
            logger.exception("run %s: the executor crashed", run_id)
            self._fail_run(running, INTERNAL, "运行失败，请查看启动内核的终端")

    async def _drive(
        self,
        run: RunRow,
        runtime: AgentRuntime,
        request: RunRequest,
        *,
        repo_id: str | None = None,
    ) -> None:
        """Drive one runtime and map every event. `repo_id` is the checkout the run resolved.

        U05-S20: `repo_id` travels in only so an `ask` can carry the submission context it can
        honestly know (and persist it, so a replay frame keeps the card's entry). Nothing else in
        this loop reads it.
        """
        loop = asyncio.get_running_loop()
        with self._lock:
            self._active[run.run_id] = (loop, runtime)
        accumulated: list[str] = []
        saw_text = False
        terminal: AgentRuntimeEvent | None = None
        usage: UsageEvent | None = None
        assistant_id = new_message_id()
        try:
            async for event in runtime.run(request):
                # D19 rule 1: the event row exists before the topic is published (reverse D04 #2).
                # U05-S20: an `ask` is the one event whose frame carries the run's submission
                # context. It is computed **here**, at the ask, not at run start (a submission may
                # already exist or not — the answer is "what is true right now"), and written into
                # the persisted payload so `protocol_events.live_frame` replays the same values
                # instead of re-deriving them from today's database.
                payload = event_to_dict(event)
                approval_repo_id: str | None = None
                approval_submission_id: str | None = None
                if isinstance(event, AskEvent):
                    approval_repo_id = repo_id
                    approval_submission_id = self._submission_id_for(repo_id, run.bot_id)
                    payload["repo_id"] = approval_repo_id
                    payload["submission_id"] = approval_submission_id
                persisted = self._store.append_event(
                    run.thread_id,
                    run_id=run.run_id,
                    event_type=event.type,
                    payload=payload,
                )
                if isinstance(event, TextDeltaEvent):
                    accumulated.append(event.delta)
                    saw_text = True
                    self._publish(
                        "thread.message.delta",
                        {
                            "threadId": run.thread_id,
                            "runId": run.run_id,
                            "messageId": assistant_id,
                            # U18：群聊广播之后同一个会话里会**同时**有好几条回答，所以
                            # "这句话是谁说的" 必须在增量帧里就有——页面拿它在第一帧画气泡，
                            # 等 `message.created` 才画会让四个人共用一个名字（实测过）。
                            "botId": run.bot_id,
                            "delta": event.delta,
                        },
                    )
                elif isinstance(event, TextDoneEvent):
                    saw_text = True
                    if not accumulated and event.text:
                        accumulated.append(event.text)
                elif isinstance(event, RunStartedEvent):
                    # C11 / D06 F4: `createdAt` is the timestamp of the **persisted `run.started`
                    # event row**, not the run row's. `thread.events` replays *events*, and
                    # `api/protocol_events.live_frame` reads the event row's clock back, so the two
                    # clocks (used to differ by ~1 ms) are now one value: the live frame and its
                    # replay are byte-identical, and the persisted payload does not change.
                    self._publish(
                        "run.started",
                        {
                            "runId": run.run_id,
                            "threadId": run.thread_id,
                            "botId": run.bot_id,
                            "state": "running",
                            "provider": event.provider,
                            "model": event.model,
                            "createdAt": persisted.created_at,
                        },
                    )
                elif isinstance(event, ToolStartedEvent):
                    self._store.record_tool_call(
                        run.run_id,
                        call_id=event.call_id,
                        name=event.name,
                        input_json=dict(event.input),
                        state=event.state,
                    )
                    self._publish(
                        "agent.tool.started",
                        {
                            "threadId": run.thread_id,
                            "runId": run.run_id,
                            "callId": event.call_id,
                            "name": event.name,
                            "state": event.state,
                            "input": event.input,
                        },
                    )
                elif isinstance(event, ToolUpdatedEvent):
                    # Same frame cap as `tool.done` (D04b D2): progress text is not exempt from
                    # the 1 MiB envelope just because it is partial. `outputTruncated` is on the
                    # frame too (C11): without it the replayed frame carried a field the live frame
                    # did not, so a card re-rendered after a reload could not tell a cut output
                    # from a complete one — and `thread.events` would not equal what the subscriber
                    # saw. `protocol.frame_output` is the single function both sides call.
                    output, truncated = protocol.frame_output(event.output)
                    self._publish(
                        "agent.tool.updated",
                        {
                            "threadId": run.thread_id,
                            "runId": run.run_id,
                            "callId": event.call_id,
                            "name": event.name,
                            "state": event.state,
                            "output": output,
                            "outputTruncated": truncated,
                        },
                    )
                elif isinstance(event, ToolDoneEvent):
                    self._store.finish_tool_call(
                        run.run_id,
                        call_id=event.call_id,
                        state=event.state,
                        result=event.result,
                        output_bytes=len(event.output.encode("utf-8")),
                    )
                    # D04b D2: the tool's real text output travels with the terminal event, capped
                    # for the frame (02b §5's 1 MiB envelope) and marked when cut. Without it a
                    # reloaded (or live) diff card has nothing to draw but a fabricated patch
                    # (U02 §7 D-i / §8.3).
                    output, truncated = protocol.frame_output(event.output)
                    self._publish(
                        "agent.tool.done",
                        {
                            "threadId": run.thread_id,
                            "runId": run.run_id,
                            "callId": event.call_id,
                            "name": event.name,
                            "state": event.state,
                            "result": event.result,
                            "output": output,
                            "outputTruncated": truncated,
                        },
                    )
                elif isinstance(event, AskEvent):
                    approval_id = event.approval_id or new_approval_id()
                    self._store.insert_approval(
                        run.run_id,
                        call_id=event.call_id,
                        mode=request.approval_policy.mode,
                        approval_id=approval_id,
                    )
                    with self._lock:
                        self._asks[approval_id] = (run.run_id, run.thread_id)
                    waiting = self._store.transition_run(run.run_id, "waiting_approval")
                    if waiting is not None:
                        self._publish(
                            "run.updated",
                            {
                                "runId": waiting.run_id,
                                "threadId": waiting.thread_id,
                                "state": "waiting_approval",
                            },
                        )
                    self._publish(
                        "approval.requested",
                        {
                            "threadId": run.thread_id,
                            "runId": run.run_id,
                            "approvalId": approval_id,
                            "callId": event.call_id,
                            "question": event.question,
                            "tool": event.tool,
                            "risk": event.risk,
                            # U05-S20 (U05s20 §1): the submission context this run can know.
                            # `repoId` is the checkout it stands in (`null` for a memory root);
                            # `submissionId` is the Bot's active submission on that repo's active
                            # workstream, and is `null` when the run has not created one yet. The
                            # card never renders a link for a null id.
                            "repoId": approval_repo_id,
                            "submissionId": approval_submission_id,
                        },
                    )
                elif isinstance(event, UsageEvent):
                    usage = event
                if isinstance(event, (RunDoneEvent, RunErrorEvent, RunCancelledEvent)):
                    terminal = event
        finally:
            with self._lock:
                self._active.pop(run.run_id, None)
        if terminal is None:
            logger.error("run %s ended without a terminal event", run.run_id)
            self._finish(
                run,
                "failed",
                INTERNAL,
                accumulated,
                saw_text,
                usage,
                "运行没有正确结束",
                assistant_id,
            )
            return
        if isinstance(terminal, RunDoneEvent):
            self._finish(run, "done", None, accumulated, saw_text, usage, None, assistant_id)
        elif isinstance(terminal, RunCancelledEvent):
            self._finish(run, "cancelled", None, accumulated, saw_text, usage, None, assistant_id)
        else:
            error = cast(RunErrorEvent, terminal)
            self._finish(
                run, "failed", error.code, accumulated, saw_text, usage, error.message, assistant_id
            )

    # -- internals -----------------------------------------------------------------------------
    def _submission_id_for(self, repo_id: str | None, bot_id: str) -> str | None:
        """U05-S20 §1: the submission that exists **now** for this run, or `None`.

        The lookup is injected (`SubmissionLink`) because it is two V02/V03 reads the composition
        root owns; this method's only jobs are to skip it when the run has no repo and to keep a
        store hiccup from killing a live run over a card link (a failed lookup means "no id", never
        an invented one, and the run continues — the approval itself does not depend on it).
        """
        if self._submission_link is None or not repo_id:
            return None
        try:
            found = self._submission_link(repo_id, bot_id)
        except Exception:
            logger.warning("run approval: submission link lookup failed", exc_info=True)
            return None
        return found if isinstance(found, str) and found else None

    def _finish(
        self,
        run: RunRow,
        state: str,
        error_code: str | None,
        accumulated: Sequence[str],
        saw_text: bool,
        usage: UsageEvent | None,
        message: str | None,
        assistant_id: str,
    ) -> None:
        """Write the assistant message (if any), the terminal transition and the session/usage rows.

        Publishes exactly one terminal `run.updated`; nothing after it. `message` is logged, never
        put on the wire (05 §4.2).
        """
        if message is not None:
            logger.warning("run %s ended as %s: %s", run.run_id, state, message)
        with self._lock:
            for approval_id in [
                key for key, (owned_run, _thread) in self._asks.items() if owned_run == run.run_id
            ]:
                self._asks.pop(approval_id, None)
        if self._park is not None:
            # The loop also closes the run in its finally; this is the idempotent backstop so a
            # late `run.approve` can never answer a run that already ended (spec A7).
            self._park.close_run(run.run_id)
        self._release_workspace(run.run_id)
        if saw_text:
            text = "".join(accumulated)
            assistant = self._store.insert_message(
                run.thread_id,
                role="assistant",
                author_kind="bot",
                bot_id=run.bot_id,
                body=text,
                message_id=assistant_id,
            )
            self._publish(
                "thread.message.done",
                {
                    "threadId": run.thread_id,
                    "runId": run.run_id,
                    "message": self._message_payload(assistant),
                },
            )
        if usage is not None:
            self._store.add_usage(
                run.run_id,
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                cached_tokens=usage.cached_tokens,
            )
        try:
            finished = self._store.transition_run(
                run.run_id,
                state,
                error_code=error_code,
                finished_at=time.time(),
            )
        except StoreStateError:
            logger.exception("run %s: illegal terminal transition to %s", run.run_id, state)
            finished = self._store.get_run(run.run_id)
        self._store.set_session_state(run.thread_id, run.bot_id, "idle")
        if finished is not None:
            payload: dict[str, object] = {
                "runId": finished.run_id,
                "threadId": finished.thread_id,
                "state": finished.state,
            }
            if finished.error_code is not None:
                payload["errorCode"] = finished.error_code
            self._publish("run.updated", payload)

    def _fail_run(self, run: RunRow, code: str, message: str) -> None:
        """A run that never reached the runtime: persist one `run.error` event, then fail it."""
        logger.warning("run %s failed before the runtime: %s", run.run_id, message)
        self._store.append_event(
            run.thread_id,
            run_id=run.run_id,
            event_type="run.error",
            payload={
                "type": "run.error",
                "run_id": run.run_id,
                "thread_id": run.thread_id,
                "code": code,
                "message": message,
            },
        )
        self._finish(run, "failed", code, [], False, None, None, new_message_id())

    def _cancel(self, run: RunRow) -> RunRow | None:
        """Cancel one run: queued synchronously, running via the runtime's cooperative abort."""
        if run.state == "queued":
            try:
                return self._store.transition_run(run.run_id, "cancelled", finished_at=time.time())
            except StoreStateError:
                return None
        with self._lock:
            active = self._active.get(run.run_id)
        if active is not None:
            loop, runtime = active
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(runtime.abort(run.run_id)))
        return None

    def _spec_for(self, run: RunRow) -> RunSpec:
        """Resolve the Bot, provider/model, history and workspace for one run.

        Fails *before* the runtime starts when the provider/model is not configured: the honest
        answer is `ADAPTER_UNAVAILABLE`, not an invented model or a fabricated answer.
        """
        thread = self._store.get_thread(run.thread_id)
        if thread is None:
            raise _RunFailureError(INTERNAL, "会话不存在")
        bot = self._bots.get_global(run.bot_id)
        if bot is None or bot.deleted:
            raise _RunFailureError(INVALID_PARAMS, "Bot 已删除")
        settings = self._settings.read()
        # D08 (D5): Bot columns → the user's default → the environment. This resolves the run's
        # **identity** (the provider id/model the run row records), not the credentials: a run with
        # no usable endpoint still fails, but it fails in the factory with `ADAPTER_UNAVAILABLE`
        # (the same code D04 used), and an injected factory (tests/acceptance) keeps working.
        configured_provider = str(settings.default_provider or "")
        configured_model = settings.default_model
        if not configured_provider:
            env = ProviderConfig.from_env()
            configured_provider = env.provider
            configured_model = configured_model or env.model
        try:
            provider, model = provider_for_new_run(
                bot.provider,
                bot.model,
                configured_provider=configured_provider,
                configured_model=configured_model,
            )
        except ValueError:
            raise _RunFailureError(ADAPTER_UNAVAILABLE, MSG_NO_PROVIDER) from None
        if not model:
            raise _RunFailureError(ADAPTER_UNAVAILABLE, MSG_NO_MODEL)
        # V09 (issue #127) · Q1: memory is per `(bot, repo)`. The bot-level home is always built
        # (it holds the charter); when the run stands in a checkout, the run's memory directory is
        # the repo-scoped one. A run with no pointer keeps **today's** directory, byte for byte.
        home = ensure_memory_space_for_id(bot.bot_id, bot.name)
        selection = self._resolve_workspace(bot, run)
        if selection is not None and selection.repo_id is not None:
            memory = ensure_memory_space_for_id(bot.bot_id, bot.name, repo_id=selection.repo_id)
            workspace_path = selection.path
            workspace_branch = selection.branch
            permission = selection.level
        else:
            memory = home
            workspace_path = str(home)
            workspace_branch = "memory"
            permission = bot.permission
        history = self._history(run.thread_id)
        return RunSpec(
            run_id=run.run_id,
            thread_id=run.thread_id,
            bot_id=bot.bot_id,
            bot_name=bot.name,
            bot_role=bot.role,
            permission=permission,
            approval_mode=bot.approval_mode,
            provider=provider,
            model=model,
            # The charter is **identity**, not repo context: it is read from the bot-level home so
            # that moving the workspace can never blank it (plan §0.2(a), D10 #7).
            system_prompt=self._system_prompt(bot, home),
            history=history,
            workspace_path=workspace_path,
            workspace_branch=workspace_branch,
            park=self._park,
            memory_path=str(memory),
            workspace_worktree_id=None if selection is None else selection.worktree_id,
            workspace_repo_id=None if selection is None else selection.repo_id,
        )

    def _resolve_workspace(self, bot: BotIdentity, run: RunRow) -> WorkspaceSelection | None:
        """V09 §2 D2: read the pointer *now* — the run takes no `worktreeId` parameter.

        A refusal is a **pre-flight failure** with the service's own code: `PERMISSION_DENIED` when
        the grant vanished, `WORKTREE_BUSY` when another run or a dispatched task holds the
        checkout. The run then fails honestly instead of silently falling back to the memory root —
        a silent fallback is exactly the confusion the pointer split exists to remove (§2 D2).
        """
        if self._workspace_resolver is None:
            return None
        try:
            return self._workspace_resolver(bot.bot_id, bot.permission, run.run_id)
        except WorktreeLifecycleError as exc:
            raise _RunFailureError(exc.code, exc.message) from None

    @staticmethod
    def _system_prompt(bot: BotIdentity, home: Path) -> str:
        """The Bot's charter plus a static frame. Full context injection is R06/A01; this is real
        (the file's text), never an invented persona.

        ``home`` is the **bot-level** memory directory even when the run's own memory is
        repo-scoped: the charter is who the Bot is, and a workspace move must not change that.
        """
        charter = ""
        try:
            charter = (home / "charter.md").read_text(encoding="utf-8")
        except (FileNotFoundError, OSError):
            charter = ""
        return (
            f"You are {bot.name}, a Postel Studio Bot. Answer in the user's language.\n\n{charter}"
        )

    def _history(self, thread_id: str) -> tuple[Message, ...]:
        rows, _ = self._store.list_messages_before(thread_id, before_seq=None, limit=HISTORY_LIMIT)
        messages: list[Message] = []
        for row in rows:
            if row.role not in ("user", "assistant", "system"):
                continue
            role = cast(MessageRole, row.role)
            messages.append(Message(role=role, content=row.body))
        return tuple(messages)

    def _release_workspace(self, run_id: str) -> None:
        """Give the run's checkout back (B19). Failures are logged, never fatal.

        The pointer does **not** move back: the Bot keeps standing where it was moved to. Releasing
        is what makes the checkout usable by the next run (or by a dispatch).
        """
        with self._lock:
            worktree_id = self._run_workspaces.pop(run_id, None)
        if worktree_id is None or self._workspace_release is None:
            return
        try:
            self._workspace_release(worktree_id)
        except Exception:
            logger.exception("run %s: releasing its workspace failed", run_id)

    @staticmethod
    def _workspace_path(bot_id: str) -> str:
        try:
            return str(bot_memory_dir_for_id(bot_id))
        except ValueError:
            return ""

    def _responding_bot(self, params: Mapping[str, object], thread: object) -> str:
        """Which Bot answers: the thread's own for a bot thread, the explicit one otherwise."""
        kind = getattr(thread, "kind", "")
        if kind == "bot":
            bot_id = getattr(thread, "bot_id", None)
            assert isinstance(bot_id, str)
            return bot_id
        return protocol.require_id(params, "botId")

    def _require_run(self, params: dict[str, object]) -> RunRow:
        run_id = protocol.require_id(params, "runId")
        run = self._store.get_run(run_id)
        if run is None:
            raise _fail(INVALID_PARAMS, MSG_RUN_NOT_FOUND)
        return run

    def _publish(self, topic: str, data: dict[str, object]) -> None:
        try:
            self._publisher.publish(topic, data)
        except Exception:  # a broken hub must not fail the run (events are persisted already)
            logger.exception("event publish failed: %s", topic)


def _spawn_thread(target: Callable[[], None]) -> None:
    """Default executor launch: one daemon thread per run (the gateway loop never blocks)."""
    thread = threading.Thread(target=target, name="d04-run", daemon=True)
    thread.start()


__all__ = [
    "ADAPTER_UNAVAILABLE",
    "DEFAULT_LIMITS",
    "HISTORY_LIMIT",
    "INTERNAL",
    "MSG_APPROVAL_NOT_WIRED",
    "MSG_NO_MODEL",
    "MSG_NO_PROVIDER",
    "MSG_RUN_BUSY",
    "MSG_RUN_ENDED",
    "MSG_RUN_NOT_FOUND",
    "EventPublisher",
    "NullPublisher",
    "RunFactory",
    "RunSpec",
    "RunsService",
]
