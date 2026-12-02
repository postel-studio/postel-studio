"""D04b handler group 1: `worktree.*` (M4 lifecycle) and `workstream.*` over V02 + V03.

Same layer and discipline as every other `api/*.py` handler module: `dict in → dict/list out`, no
FastAPI, no gateway/app import, errors are `frames.FrameError` with an **already registered** 07
§1.3 code. What it adds to the shipped D04 handlers is the **M4 repo domain** half:

* `worktree.list` stays S7's (07 §2.8, a frozen 7-field payload over git); `worktree.get` /
  `worktree.reset` are D04b's (doc 18 §5), over V02's `worktrees` row and `checkouts()` (the M4
  lifecycle: `state`, `leaseRunId`, `baseSha`, plus the fix checkout). **V07** moved
  `worktree.acquire (purpose:"main")` from S7 to V02's provider (amending D04b D6, see the V07
  spec §4): the row, the lease and the workstream's branch now come from one place
  (`worktree_service.WorktreeLifecycle`), and `worktree.release` clears a held lease before it
  removes anything.
* `worktree.acquire {purpose:"fix"}` is one **additive** parameter on the shipped method: `main`
  delegates to S7 byte-identically, `fix` creates the workstream's second checkout through V02 (the
  only place doc 19 §1 allows one). The second fix checkout is doc 19 §1's `WORKTREE_LIMIT`, the
  code V02 could not register (V02 Q2). The count is read **before** the write, through
  `checkouts()` — the git registry has no row for a fix checkout (v10 cannot represent it, V02 Q1).
* `workstream.list/get/allocate/abandon` delegate to V03's service verbatim and add doc 19 §2's
  `freshness` to the payload (the "main moved" marker the Inbox needs). No policy is re-derived
  here: `BUSY` while a run holds the lease is V03's own rule, and the codes are forwarded as-is.

The one destructive operation (`reset --hard`) is **not** implemented in this module: it stays
V02's `WorktreeProvider.reset`, behind `confirm:true` and after a checkpoint. This module classifies
**facts** first (D5) and answers the registered code that names the real situation, because V02's
typed refusals are deliberately coarse (`BUSY` covers the lease, `WORKTREE_CONFLICT` covers both
"dirty without confirm" and "target occupied").
"""

from __future__ import annotations

from pathlib import Path
from typing import Final, Protocol

from postel_studio.api import frames
from postel_studio.api.protocol_errors import guarded
from postel_studio.domain import protocol
from postel_studio.domain.models import Repo
from postel_studio.domain.state import BotIdentity, bot_path_token
from postel_studio.domain.workstreams import WorkstreamRecord
from postel_studio.gitops import worktrees as git_worktrees
from postel_studio.gitops.worktree_provider import (
    CheckoutEntry,
    ResetResult,
    WorktreeProvider,
    WorktreeProviderError,
    WorktreeRecord,
)
from postel_studio.storage.db import BotStore, RepoStore
from postel_studio.workstream_service import (
    AllocationRequest,
    WorkstreamFreshness,
    WorkstreamService,
    WorkstreamServiceError,
)
from postel_studio.worktree_service import (
    AcquiredWorkspace,
    WorkspaceLifecycle,
    WorktreeLifecycle,
    WorktreeLifecycleError,
)

INVALID_PARAMS: Final = frames.INVALID_PARAMS
INTERNAL: Final = frames.INTERNAL
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"
WORKTREE_CONFLICT: Final = "WORKTREE_CONFLICT"
# D04b (07 §1.3 同 PR 追加): doc 19 §1 的三个冻结名字，本模块是它们的真实生产者。
WORKTREE_BUSY: Final = "WORKTREE_BUSY"
WORKTREE_DIRTY: Final = "WORKTREE_DIRTY"
WORKTREE_LIMIT: Final = "WORKTREE_LIMIT"

MSG_REPO_ID_INVALID: Final = "repoId 参数缺失或不是字符串"
MSG_BOT_ID_INVALID: Final = "botId 参数缺失或不是字符串"
MSG_REPO_NOT_BOUND: Final = "仓库未绑定"
MSG_BOT_NOT_FOUND: Final = "找不到这个 Bot"
MSG_PURPOSE_INVALID: Final = "purpose 必须是 main 或 fix"
MSG_CONFIRM_REQUIRED: Final = "丢弃工作区里的改动需要显式确认（confirm: true）"
MSG_NO_WORKSTREAM: Final = "这个 Bot 在这个仓库里没有 active 的工作流，fix 检出没有分支与基线"
MSG_LIMIT: Final = "这个工作流已经有主检出和一个额外检出，到了 doc 19 §1 的上限"
MSG_BUSY: Final = "这个 Bot 的工作区正被一个运行占用"
MSG_DIRTY: Final = "工作区里有未提交的改动，丢弃前需要明确确认"
MSG_STALE: Final = "工作区记录与 id 派生的目录不一致，拒绝操作"
MSG_MISSING_WORKSTREAM: Final = "找不到这个工作流"
MSG_WORKTREE_ID_INVALID: Final = "worktreeId 不存在，或者不是这个 Bot 在这个仓库里的检出"

#: `worktree.acquire`'s additive parameter (D04b D6). Anything else is `INVALID_PARAMS`.
PURPOSES: Final[frozenset[str]] = frozenset({"main", "fix"})

#: A Bot id / workstream id are opaque strings; the frame cap (`ID_MAX_CHARS`) is the only ceiling
#: this layer needs — V03 validates the workstream id shape itself and is the single source for it.
_RUN_ID_MAX_LENGTH: Final = 128


def _fail(code: str, message: str) -> frames.FrameError:
    return frames.FrameError(code, message)


class LegacyWorktreeApi(Protocol):
    """The shipped S7 `WorktreeService` surface this module delegates `main` worktrees to."""

    def list(self, params: dict[str, object]) -> list[dict[str, object]]: ...

    def acquire(self, params: dict[str, object]) -> dict[str, object]: ...

    def release(self, params: dict[str, object]) -> dict[str, object]: ...


@guarded
class WorktreeRpc:
    """`worktree.acquire/get/reset/release` over V02 + V03 (D04b D4–D6, amended by V07)."""

    def __init__(
        self,
        provider: WorktreeProvider,
        legacy: LegacyWorktreeApi,
        repos: RepoStore,
        bots: BotStore,
        workstreams: WorkstreamService,
        workspaces: WorkspaceLifecycle | None = None,
    ) -> None:
        self._provider = provider
        self._legacy = legacy
        self._repos = repos
        self._bots = bots
        self._workstreams = workstreams
        # V07: `worktree.acquire` (purpose `main`) is the provider's, not S7's. The lifecycle is
        # built from the same three collaborators this handler already holds, so there is one
        # acquisition path and no second composition root to keep in sync.
        self._lifecycle = WorktreeLifecycle(provider, workstreams, repos)
        # V09 (D8): `acquire` = `create` + `use`. The move service is injected because it also owns
        # the grants and the move log; without it `acquire` keeps its pre-V09 meaning exactly (the
        # composition root always passes it; tests that do not care about the pointer may omit it).
        self._workspaces = workspaces

    # -- reads ---------------------------------------------------------------
    def list(self, params: dict[str, object]) -> list[dict[str, object]]:
        """`worktree.list` is S7's (git-derived, frozen payload): delegate, do not re-shape."""
        return self._legacy.list(params)

    def get(self, params: dict[str, object]) -> dict[str, object]:
        """`worktree.get {repoId, botId}`: the M4 lifecycle row + the real checkouts (D4).

        No row is **not** an error: a Bot that never acquired a workspace answers
        `{state:"absent", worktreeId:null, ...}` so the panel can render "还没有分配工作区" without
        inventing a 404. A Bot that does not exist *is* an error (`INVALID_PARAMS`), and an unknown
        repo is `REPO_NOT_BOUND` — the same two facts every other repo method answers with.
        """
        repo = self._require_repo(params)
        bot_id = self._require_bot_id(params)
        try:
            record = self._record_for(params, repo.repo_id, bot_id)
            checkouts = self._provider.checkouts(
                repo_id=repo.repo_id,
                bot_token=bot_path_token(bot_id),
                repo_root=Path(repo.path),
            )
        except WorktreeProviderError as exc:
            raise _fail(exc.code, exc.message) from None
        dirty = record is not None and _is_dirty(record.path)
        return {
            "repoId": repo.repo_id,
            "botId": bot_id,
            "worktreeId": None if record is None else record.worktree_id,
            "path": None if record is None else record.path,
            "branch": None if record is None else record.branch,
            "baseSha": None if record is None else record.base_sha,
            "state": "absent" if record is None else record.state,
            "leaseRunId": None if record is None else record.lease_run_id,
            "createdAt": None if record is None else record.created_at,
            "updatedAt": None if record is None else record.updated_at,
            "dirty": dirty,
            "checkouts": [_checkout_payload(entry) for entry in checkouts],
        }

    # -- acquire (the shipped method + one additive purpose) ------------------
    def acquire(self, params: dict[str, object]) -> dict[str, object]:
        """`worktree.acquire {repoId, botId, baseRef?, purpose?, runId?}` (D04b D6, amended by V07).

        `main` (the default) is V02's provider on V03's branch: the row, the lease and the
        workstream's checkout in one gesture. D04b D6 froze this as "delegate to S7
        byte-identically"; D06 §6 F2 measured what that freeze cost — `worktree.get` permanently
        `absent`, `submission.create` permanently `WORKTREE_CONFLICT` — so V07 amends it (see
        docs/design/issues/V07-worktree-wiring.md §4). The payload keeps S7's seven fields.
        """
        purpose = params.get("purpose")
        if purpose is None or purpose == "main":
            return self._acquire_main(params)
        if not isinstance(purpose, str) or purpose not in PURPOSES:
            raise _fail(INVALID_PARAMS, MSG_PURPOSE_INVALID)
        return self._acquire_fix(params)

    def _acquire_main(self, params: dict[str, object]) -> dict[str, object]:
        """The M4 acquisition: workstream branch + `worktrees` row + optional lease (V07 D1–D3).

        **V09 (D8):** the gesture is now `worktree.create` **+** `workspace.use` in that order. The
        checkout comes first (it may be a second one — the Bot's primary may stand on another live
        workstream), then the pointer moves to it. A move into a repo the Bot has no grant for is
        `PERMISSION_DENIED`, which is also what makes a dispatch to an ungranted repo fail — before
        any tool call, not on the first write (plan §2 D5, D10 #10).
        """
        repo = self._require_repo(params)
        bot = self._require_bot(params)
        self._ensure_grant(repo.repo_id, bot)
        run_id = params.get("runId")
        try:
            acquired = self._lifecycle.acquire(
                repo,
                bot.bot_id,
                bot_name=bot.name,
                base_ref=params.get("baseRef"),
                run_id=run_id,
            )
        except WorktreeLifecycleError as exc:
            raise _fail(exc.code, exc.message) from None
        if self._workspaces is not None:
            try:
                self._workspaces.move(
                    bot.bot_id,
                    acquired.record.worktree_id,
                    reason="dispatch" if isinstance(run_id, str) and run_id else "human",
                    run_id=run_id if isinstance(run_id, str) and run_id else None,
                )
            except WorktreeLifecycleError as exc:
                raise _fail(exc.code, exc.message) from None
        return self._acquired_payload(repo.repo_id, bot.bot_id, bot.name, acquired)

    # -- create: one more checkout (V09 D8) ----------------------------------
    def create(self, params: dict[str, object]) -> dict[str, object]:
        """`worktree.create {repoId, botId, baseRef?, runId?}`: mint **one** checkout (V09 D8).

        It does not move the workspace pointer — `workspace.use` does that, and `worktree.acquire`
        is the two composed. This is the "add a checkout" gesture: a Bot may own several (across
        repos), so the second and later checkouts get the `<token>-wt-<n>` leaf (D7.3). The payload
        is `worktree.acquire`'s, plus `worktreeId` and `created`.
        """
        repo = self._require_repo(params)
        bot = self._require_bot(params)
        self._ensure_grant(repo.repo_id, bot)
        try:
            created = self._lifecycle.create(
                repo,
                bot.bot_id,
                bot_name=bot.name,
                base_ref=params.get("baseRef"),
                run_id=params.get("runId"),
            )
        except WorktreeLifecycleError as exc:
            raise _fail(exc.code, exc.message) from None
        payload = self._acquired_payload(repo.repo_id, bot.bot_id, bot.name, created)
        payload["created"] = created.created
        return payload

    @staticmethod
    def _acquired_payload(
        repo_id: str, bot_id: str, bot_name: str, acquired: AcquiredWorkspace
    ) -> dict[str, object]:
        """S7's frozen seven fields (07 §2.8) + V09's additive `worktreeId`.

        ``botName`` used to be the checkout's directory name; with N checkouts that name is the
        **leaf** (`<token>-wt-2`), not a Bot name, so it now comes from the Bot's own row.
        """
        return {
            "repoId": repo_id,
            "botId": bot_id,
            "botName": bot_name,
            "path": acquired.record.path,
            "branch": acquired.record.branch,
            "headSha": acquired.head_sha[:8],
            "reused": acquired.reused,
            "worktreeId": acquired.record.worktree_id,
        }

    def _acquire_fix(self, params: dict[str, object]) -> dict[str, object]:
        """The workstream's one fix checkout; `WORKTREE_LIMIT` is read before the write."""
        repo = self._require_repo(params)
        bot_id = self._require_bot_id(params)
        active = self._active_workstream(repo.repo_id, bot_id)
        if active is None:
            raise _fail(INVALID_PARAMS, MSG_NO_WORKSTREAM)
        try:
            checkouts = self._provider.checkouts(
                repo_id=repo.repo_id,
                bot_token=bot_path_token(bot_id),
                repo_root=Path(repo.path),
            )
        except WorktreeProviderError as exc:
            raise _fail(exc.code, exc.message) from None
        # doc 19 §1's cap is a **count of checkouts**, read from the git registry before any write:
        # v10 has no row for a fix checkout (V02 Q1), and the provider would refuse it as
        # `WORKTREE_CONFLICT` — the registered name for this condition is `WORKTREE_LIMIT` (Q2).
        if sum(1 for entry in checkouts if not entry.tracked) >= 1:
            raise _fail(WORKTREE_LIMIT, MSG_LIMIT)
        try:
            result = self._provider.acquire_fix_checkout(
                repo_id=repo.repo_id,
                bot_id=bot_id,
                bot_token=bot_path_token(bot_id),
                repo_root=Path(repo.path),
                workstream_branch=active.branch,
                base_sha=active.base_sha,
            )
        except WorktreeProviderError as exc:
            raise _fail(exc.code, exc.message) from None
        return {
            "repoId": repo.repo_id,
            "botId": bot_id,
            "purpose": "fix",
            "path": result.path,
            "branch": result.branch,
            "baseSha": result.base_sha,
            "index": result.index,
            "worktreeId": result.worktree_id,  # V09: the row the fix checkout now has
        }

    # -- reset ---------------------------------------------------------------
    def release(self, params: dict[str, object]) -> dict[str, object]:
        """`worktree.release {repoId, botId}` — give the workspace back (S7 removal + V07 lease).

        Doc 19 §1's `release` and S7's `release` are the same gesture at two points of the
        lifecycle, so the row decides:

        Row `leased`: the lease is cleared and **every byte stays on disk** — a leased checkout may
        not be deleted, that is what the lease is for (`removed:false`). Row `ready` / `dirty` /
        `absent`, or no row at all: S7's removal, unchanged (`dirty` is `WORKTREE_CONFLICT` and its
        bytes are kept), and a row that exists is then refreshed to the truthful state.

        `released` is an additive payload field (07 §5); the two documented fields keep their
        meaning. Refusing a leased release would deadlock the only way out of the lease.
        """
        repo = self._require_repo(params)
        bot_id = self._require_bot_id(params)
        record = self._record_for(params, repo.repo_id, bot_id)
        if record is not None and record.state == "leased":
            try:
                released = self._provider.release(record.repo_id, record.bot_id)
            except WorktreeProviderError as exc:
                raise _fail(exc.code, exc.message) from None
            path = record.path
            return {"removed": False, "path": path, "released": released.released}
        payload = self._legacy.release(params)
        if record is not None:
            # The checkout may be gone now; write what git/filesystem say instead of leaving a
            # `ready` row pointing at a directory that no longer exists (doc 18 §3.2's coupling).
            try:
                self._provider.release(record.repo_id, record.bot_id)
            except WorktreeProviderError as exc:
                raise _fail(exc.code, exc.message) from None
        payload["released"] = True
        return payload

    def reset(self, params: dict[str, object]) -> dict[str, object]:
        """`worktree.reset {repoId, botId, confirm}` — the one destructive frame (D5)."""
        repo = self._require_repo(params)
        bot_id = self._require_bot_id(params)
        confirm = protocol.optional_bool(params, "confirm")
        task = protocol.optional_text(params, "task", max_chars=64) or "reset"
        try:
            record = self._record_for(params, repo.repo_id, bot_id)
            if record is None:
                return {
                    "repoId": repo.repo_id,
                    "botId": bot_id,
                    "reset": False,
                    "discardedFiles": 0,
                    "discardedDiffSha256": None,
                    "wipCommit": None,
                }
            if record.state == "leased":
                raise _fail(WORKTREE_BUSY, MSG_BUSY)
            dirty = _is_dirty(record.path)
            if confirm is not True:
                raise _fail(WORKTREE_DIRTY if dirty else INVALID_PARAMS, MSG_CONFIRM_REQUIRED)
            result = self._provider.reset(repo.repo_id, bot_id, confirm=True, task=task)
        except WorktreeProviderError as exc:
            raise _fail(exc.code, exc.message) from None
        return self._reset_payload(repo.repo_id, bot_id, result)

    @staticmethod
    def _reset_payload(repo_id: str, bot_id: str, result: ResetResult) -> dict[str, object]:
        return {
            "repoId": repo_id,
            "botId": bot_id,
            "reset": result.reset,
            "discardedFiles": result.discarded_files,
            "discardedDiffSha256": result.discarded_diff_sha256,
            "wipCommit": result.wip_commit,
        }

    # -- which checkout (D8's documented precedence) --------------------------
    def _record_for(
        self, params: dict[str, object], repo_id: str, bot_id: str
    ) -> WorktreeRecord | None:
        """The checkout a pair-addressed frame means when N checkouts exist (V09 D8).

        Precedence, exactly as documented in the plan: an explicit ``worktreeId`` (which must be
        this Bot's and this repo's), else the row of the Bot's **active workstream** in that repo,
        else the row the **workspace pointer** names if it is in that repo, else the Bot's primary
        row, else ``None``. Without the parameter this is the pre-V09 answer for every existing
        caller (one row — the primary — in practice).
        """
        explicit = params.get("worktreeId")
        if explicit is not None:
            if not isinstance(explicit, str) or not explicit:
                raise _fail(INVALID_PARAMS, MSG_WORKTREE_ID_INVALID)
            record = self._provider.get_by_id(explicit)
            if record is None or record.bot_id != bot_id or record.repo_id != repo_id:
                raise _fail(INVALID_PARAMS, MSG_WORKTREE_ID_INVALID)
            return record
        active = self._active_workstream(repo_id, bot_id)
        if active is not None:
            for row in self._provider.rows(repo_id, bot_id):
                if row.branch == active.branch:
                    return row
        pointer = self._pointer_row(bot_id)
        if pointer is not None and pointer.repo_id == repo_id:
            return pointer
        return self._provider.get(repo_id, bot_id)

    def _pointer_row(self, bot_id: str) -> WorktreeRecord | None:
        pointer = self._workspaces.current(bot_id) if self._workspaces is not None else None
        if pointer is None:
            return None
        return self._provider.get_by_id(pointer.worktree_id)

    # -- the grant this gesture implies (V09 D5) ------------------------------
    def _ensure_grant(self, repo_id: str, bot: BotIdentity) -> None:
        """Give a checkout's repo a grant when the pair has none and a caller asks for a checkout.

        Issuing a checkout for a Bot in a repo is the human/caller gesture that binds the Bot to
        that repo (the same act as `bot.create {repoId}`); without it an upgraded install's
        acceptance flows — and every Bot created before v13 — would be `PERMISSION_DENIED` on their
        first acquisition. It is **not** a move: `workspace.use` still refuses without a grant, and
        nothing model-facing can call this handler.
        """
        if self._workspaces is None:
            return
        if any(grant.repo_id == repo_id for grant in self._workspaces.grants(bot.bot_id)):
            return
        try:
            self._workspaces.grant(bot.bot_id, repo_id, bot.permission)
        except WorktreeLifecycleError as exc:
            raise _fail(exc.code, exc.message) from None

    # -- validation helpers ---------------------------------------------------
    def _require_repo(self, params: dict[str, object]) -> Repo:
        repo_id = params.get("repoId")
        if not isinstance(repo_id, str) or not repo_id:
            raise _fail(INVALID_PARAMS, MSG_REPO_ID_INVALID)
        repo = self._repos.get(repo_id)
        if repo is None:
            raise _fail(REPO_NOT_BOUND, MSG_REPO_NOT_BOUND)
        return repo

    def _require_bot_id(self, params: dict[str, object]) -> str:
        return self._require_bot(params).bot_id

    def _require_bot(self, params: dict[str, object]) -> BotIdentity:
        """`botId` → the v10 identity (name included: the pre-V07 branch uses the display name)."""
        bot_id = params.get("botId")
        if not isinstance(bot_id, str) or not bot_id or len(bot_id) > protocol.ID_MAX_CHARS:
            raise _fail(INVALID_PARAMS, MSG_BOT_ID_INVALID)
        # A Bot that does not exist is the caller's mistake, not a missing workspace: V02's store
        # would refuse the insert later, and "absent" for a typo would be a lie.
        bot = self._bots.get_global(bot_id)
        if bot is None or bot.deleted:
            raise _fail(INVALID_PARAMS, MSG_BOT_NOT_FOUND)
        return bot

    def _active_workstream(self, repo_id: str, bot_id: str) -> WorkstreamRecord | None:
        try:
            return self._workstreams.active_for(repo_id, bot_id)
        except WorkstreamServiceError as exc:
            raise _fail(exc.code, exc.message) from None


@guarded
class WorkstreamRpc:
    """`workstream.list/get/allocate/abandon` over V03 (D04b D7)."""

    def __init__(self, service: WorkstreamService, repos: RepoStore) -> None:
        self._service = service
        self._repos = repos

    def list(self, params: dict[str, object]) -> list[dict[str, object]]:
        """`workstream.list {repoId} | {botId}` — exactly one scope, both is a client bug."""
        repo_id = protocol.optional_id(params, "repoId")
        bot_id = protocol.optional_id(params, "botId")
        if (repo_id is None) == (bot_id is None):
            raise _fail(INVALID_PARAMS, "workstream.list 需要恰好一个 repoId 或 botId")
        try:
            if repo_id is not None:
                records = self._service.list_for_repo(repo_id)
            else:
                assert bot_id is not None
                records = self._service.list_for_bot(bot_id)
        except WorkstreamServiceError as exc:
            raise _fail(exc.code, exc.message) from None
        return [self._payload(record) for record in records]

    def get(self, params: dict[str, object]) -> dict[str, object]:
        workstream_id = protocol.require_id(params, "workstreamId")
        record = self._service.get(workstream_id)
        if record is None:
            raise _fail(INVALID_PARAMS, MSG_MISSING_WORKSTREAM)
        return self._payload(record)

    def allocate(self, params: dict[str, object]) -> dict[str, object]:
        """`workstream.allocate {repoId, botId, workstreamId?}`: idempotent on the id (V03 D4)."""
        repo_id = protocol.require_id(params, "repoId")
        bot_id = protocol.require_id(params, "botId")
        workstream_id = protocol.optional_id(params, "workstreamId")
        try:
            outcome = self._service.allocate(
                AllocationRequest(repo_id=repo_id, bot_id=bot_id, workstream_id=workstream_id)
            )
        except WorkstreamServiceError as exc:
            raise _fail(exc.code, exc.message) from None
        payload = self._payload(outcome.record)
        payload["created"] = outcome.created
        payload["branchExisted"] = outcome.branch_existed
        return payload

    def abandon(self, params: dict[str, object]) -> dict[str, object]:
        workstream_id = protocol.require_id(params, "workstreamId")
        try:
            outcome = self._service.abandon(workstream_id)
        except WorkstreamServiceError as exc:
            raise _fail(exc.code, exc.message) from None
        payload = self._payload(outcome.record)
        payload["changed"] = outcome.changed
        return payload

    # -- payload -------------------------------------------------------------
    def _payload(self, record: WorkstreamRecord) -> dict[str, object]:
        """The row + doc 19 §2's freshness (D7): a marker the Inbox renders, never an action."""
        try:
            freshness = self._service.freshness(record.workstream_id)
        except WorkstreamServiceError:  # pragma: no cover - freshness is a read, not a refusal
            freshness = None
        return {
            "workstreamId": record.workstream_id,
            "repoId": record.repo_id,
            "botId": record.bot_id,
            "branch": record.branch,
            "baseSha": record.base_sha,
            "state": record.state,
            "createdAt": record.created_at,
            "updatedAt": record.updated_at,
            "freshness": _freshness_payload(freshness),
        }


def _freshness_payload(freshness: WorkstreamFreshness | None) -> dict[str, object]:
    """V03's freshness as camelCase; an unreadable check reports `checked:false`, not booleans."""
    if freshness is None:  # pragma: no cover - only a deleted row in a race
        return {
            "defaultBranch": None,
            "headSha": None,
            "mainMoved": False,
            "mainAdvanced": False,
            "checked": False,
        }
    return {
        "defaultBranch": freshness.default_branch,
        "headSha": freshness.head_sha,
        "mainMoved": freshness.main_moved,
        "mainAdvanced": freshness.main_advanced,
        "checked": freshness.checked,
    }


def _is_dirty(path: str | None) -> bool:
    """Is this checkout dirty, per git (`gitops.worktrees.is_dirty`)?

    The `worktrees` row's `state` is **not** proof: a run may have written since the row was read,
    and V02's own docstring says dirtiness is "git's answer, not the row's". A missing directory is
    not dirty (there is nothing to lose) — `absent` is what the payload reports for it. git is
    reached through the same read-only module S7 already uses; this module runs no command itself.
    """
    if not path:
        return False
    checkout = Path(path)
    if not checkout.is_dir():
        return False
    return git_worktrees.is_dirty(checkout)


def _checkout_payload(entry: CheckoutEntry) -> dict[str, object]:
    return {
        "path": entry.path,
        "branch": entry.branch,
        "headSha": entry.head_sha,
        "tracked": entry.tracked,
        "name": entry.name,
        # V09 (additive): the row id when one exists. A fix checkout had no row before V09
        # (V02 Q1); the provider now reports the row it writes for it.
        "worktreeId": entry.worktree_id,
    }


__all__ = [
    "MSG_BUSY",
    "MSG_CONFIRM_REQUIRED",
    "MSG_DIRTY",
    "MSG_LIMIT",
    "MSG_NO_WORKSTREAM",
    "MSG_PURPOSE_INVALID",
    "PURPOSES",
    "WORKTREE_BUSY",
    "WORKTREE_DIRTY",
    "WORKTREE_LIMIT",
    "LegacyWorktreeApi",
    "WorkstreamRpc",
    "WorktreeRpc",
]
