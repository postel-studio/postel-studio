"""V07: the **one** acquisition path for a Bot's workspace (doc 19 §1 + §2).

Before this module the kernel had two of everything: S7's git-only `WorktreeService` created a
checkout on the placeholder branch ``bot/<bot>/workspace`` and wrote no row, while V02's
`WorktreeProvider` implemented the real lifecycle (row + lease + reset) and was never called;
V03 recorded ``bot/<bot>/<workstream-ulid>``. So `worktree.get` answered ``absent`` forever,
`worktree.reset`` was a no-op, and `submission.create` answered `WORKTREE_CONFLICT` because it
requires a `worktrees` row **on the workstream's branch** (D06 §6 F2).

This module is the seam that removes the fork. It owns exactly four things:

1. **Which branch.** The Bot's active workstream (V03) owns it; when the Bot has none, one is
   allocated on demand so the gesture "give this Bot a workspace" produces the state the submission
   path needs. The branch/base triple is assembled by V03 itself
   (`WorkstreamService.acquire_request`), never rebuilt here.
2. **Which base.** `baseRef` (S7's frozen parameter) is shape-checked and resolved through S5's
   single ref→sha entry point, then seeds the allocation. On a re-acquire the recorded base wins —
   the same rule as V03's idempotent allocate and S7's reuse row.
3. **Which checkout.** V02's provider creates/adopts/reuses it under
   ``<worktrees_root>/<repo-id>/<bot-token>`` and writes the row. The low-level git mechanics stay
   `gitops/worktrees.py`'s (`add_worktree` / `list_worktrees` / `prune_worktrees`): this module
   writes no git command of its own except the one migration step below.
4. **The one migration.** A checkout S7 left on the placeholder branch with no row is switched onto
   the workstream branch at the same HEAD (`gitops.worktrees.checkout_branch`), so an upgraded
   install keeps its work instead of being stranded by `MSG_STALE_RECORD`. Nothing is reset,
   stashed or deleted, and uncommitted files ride along.

Why a service module instead of extending the frame handler: the M3 orchestrator uses the same
acquisition from a worker thread and may not import `api/*` (S10 D13's ring rule). The handler keeps
its job — params in, 07 payload out — and this module is the only caller of
`WorktreeProvider.acquire` in `src/`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from postel_studio.domain.models import Repo, ref_name_ok
from postel_studio.domain.state import bot_path_token
from postel_studio.domain.workspaces import (
    ACTOR_HUMAN,
    MOVE_REASONS,
    WorkspaceEntry,
    WorkspaceSelection,
    effective_permission,
)
from postel_studio.domain.workstreams import WorkstreamRecord
from postel_studio.gitops import repo as gitops
from postel_studio.gitops import worktrees as git_write
from postel_studio.gitops.worktree_provider import (
    BUSY,
    CheckpointResult,
    WorktreeProvider,
    WorktreeProviderError,
    WorktreeRecord,
)
from postel_studio.storage.paths import bot_repo_memory_dir_for_id
from postel_studio.storage.workspace_store import (
    RepoGrant,
    WorkspaceMove,
    WorkspacePointer,
    WorkspaceStore,
)
from postel_studio.workstream_service import (
    AllocationRequest,
    RepoFactsSource,
    WorkstreamService,
    WorkstreamServiceError,
)

# ---------------------------------------------------------------------------
# Error vocabulary: 07 §1.3 codes only, fixed messages (05 §4.2)
# ---------------------------------------------------------------------------

INVALID_PARAMS: Final = "INVALID_PARAMS"
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"
BAD_BASE_REF: Final = "BAD_BASE_REF"
WORKTREE_CONFLICT: Final = "WORKTREE_CONFLICT"
ADAPTER_UNAVAILABLE: Final = "ADAPTER_UNAVAILABLE"
INTERNAL: Final = "INTERNAL"
NOT_SUPPORTED: Final = "NOT_SUPPORTED"
#: V09 (issue #127): the registered 07 §1.3 code for "a move crossed into a repo this Bot was not
#: granted" (D5). Fail closed — no new code, and the pointer is not written.
PERMISSION_DENIED: Final = "PERMISSION_DENIED"

#: The doc-19 §1 name for "a run holds this workspace's lease" (07 §1.3, D04b added it). The
#: provider answers the coarse 429 `BUSY` because V02 shipped before the code was registered
#: (V02 D9/Q2); this is the one place that maps it onto the frozen name.
WORKTREE_BUSY: Final = "WORKTREE_BUSY"

MSG_BASE_REF_INVALID: Final = "baseRef is not a valid ref name"
MSG_BAD_BASE_REF: Final = "baseRef does not resolve to a commit of this repository"
MSG_RUN_ID_INVALID: Final = "runId is missing or not a string"
MSG_ADOPT_REFUSED: Final = "git refused to move the existing checkout onto the workstream branch"
MSG_GIT_UNAVAILABLE: Final = "the git executable is not available"
MSG_GIT_TIMEOUT: Final = "the git command timed out"
MSG_GIT_REFUSED: Final = "git refused to answer"
MSG_NO_CHECKOUT: Final = "the workstream checkout is missing after acquisition"
MSG_PATH_OUTSIDE: Final = "the worktree path would escape the kernel state root"
MSG_TARGET_UNKNOWN: Final = "worktreeId does not name a checkout of this Bot"
MSG_MOVE_REASON: Final = "reason is not a workspace move reason"
MSG_NO_GRANT: Final = "this Bot has no grant for that repository"
MSG_LEVEL_UNKNOWN: Final = "the permission ladder or the grant is not a known level"
MSG_TASK_LEASE_HELD: Final = "a dispatched task holds this Bot's workspace"
MSG_BUSY_TARGET: Final = "the target checkout is held by another run"
MSG_NO_REPO: Final = "仓库未绑定"
MSG_GRANT_INVALID: Final = "maxPermission is not one of L0 / L1 / L2 / L2+"
MSG_CHECKPOINT_FAILED: Final = "checkpoint_failed"

#: S7's placeholder branch: `bot/<bot>/workspace` (`gitops.worktrees.WORKSPACE_LEAF`). Only a
#: checkout on **this** ref, with **no** `worktrees` row, is a pre-V07 workspace.
_LEGACY_SEGMENT_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_RUN_ID_MAX_LENGTH: Final = 128


class WorktreeLifecycleError(Exception):
    """A typed failure: ``code`` is an 07 §1.3 code, ``message`` is for logs and tests.

    Never carries a path, a branch from the user, file content or git's localized output.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class AcquiredWorkspace:
    """One successful acquisition (or creation): the row, its workstream, and git's HEAD.

    ``created`` / ``reused`` are about **this gesture**: a `worktree.create` that mints the Bot's
    second checkout answers ``created:true``; one that finds the branch already checked out answers
    ``reused:true`` and the same row.
    """

    workstream: WorkstreamRecord
    record: WorktreeRecord
    head_sha: str
    reused: bool
    created: bool
    dirty: bool


class WorktreeLifecycle:
    """Acquire a Bot's workspace through V02, on V03's branch (V07 D1–D4).

    ``provider``/``workstreams``/``repos`` are injected (the same discipline as every other L3
    service: no SQLite import, no frame types, no git command of its own). ``clock`` is unused
    today — the timestamps belong to the stores — and is deliberately not accepted, so a second
    source of time cannot appear here by accident.
    """

    def __init__(
        self,
        provider: WorktreeProvider,
        workstreams: WorkstreamService,
        repos: RepoFactsSource,
    ) -> None:
        self._provider = provider
        self._workstreams = workstreams
        self._repos = repos

    # -- acquire -----------------------------------------------------------
    def acquire(
        self,
        repo: Repo,
        bot_id: str,
        *,
        bot_name: str | None = None,
        base_ref: object = None,
        run_id: object = None,
    ) -> AcquiredWorkspace:
        """Create, adopt or reuse the Bot's checkout on its workstream branch, then lease it.

        The order is the contract: validate (`baseRef` shape → commit, `runId` shape), then the
        workstream (active or allocated), then the migration, then V02 (git + row). A refusal
        therefore leaves no half-created checkout and no half-written row.

        V09 (issue #127) extends the last step: the gesture selects **the row whose branch is this
        workstream's**. When the Bot's primary checkout already stands on that branch (the pre-V09
        story — one checkout, handed from workstream to workstream), nothing changes. When it stands
        on *another* workstream that is still alive, re-targeting it would steal that workstream's
        checkout — the thing N checkouts exists to prevent (D8) — so the acquisition mints or finds
        a **second** checkout instead.
        """
        base_sha = self._resolved_base(repo, base_ref)
        checked_run = self._checked_run_id(run_id)
        workstream = self._workstream_for(repo, bot_id, base_sha)
        self._align_row_with_workstream(repo, bot_id, workstream)
        self._adopt_legacy_checkout(repo, bot_id, bot_name, workstream)
        return self._select_for_branch(repo, bot_id, workstream, run_id=checked_run)

    def _select_for_branch(
        self,
        repo: Repo,
        bot_id: str,
        workstream: WorkstreamRecord,
        *,
        run_id: str | None,
    ) -> AcquiredWorkspace:
        """The checkout this Bot uses for ``workstream.branch``, creating it when needed (D8).

        Three cases, in this order:

        1. a row already stands on the branch → use it (this is every pre-V09 acquisition);
        2. the Bot has no row, or its primary row is **already** on the branch → V02's ``acquire``
           creates / adopts / re-leases the primary checkout exactly as before;
        3. the primary row stands on another live branch → mint a ``<token>-wt-<n>`` checkout.
        """
        try:
            rows = self._provider.rows(repo.repo_id, bot_id)
            primary = self._provider.get(repo.repo_id, bot_id)
        except WorktreeProviderError as exc:
            raise self._translated(exc) from None
        target = next((record for record in rows if record.branch == workstream.branch), None)
        if target is None and (primary is None or primary.branch == workstream.branch):
            try:
                request = self._workstreams.acquire_request(workstream.workstream_id, run_id=run_id)
            except WorkstreamServiceError as exc:
                raise WorktreeLifecycleError(exc.code, exc.message) from None
            try:
                result = self._provider.acquire(request)
            except WorktreeProviderError as exc:
                raise self._translated(exc) from None
            return AcquiredWorkspace(
                workstream=workstream,
                record=result.record,
                head_sha=self._head_of(repo, bot_id),
                reused=result.reused,
                created=result.created,
                dirty=result.dirty,
            )
        created = False
        dirty = False
        if target is None:
            try:
                minted = self._provider.create_checkout(
                    repo_id=repo.repo_id,
                    bot_id=bot_id,
                    bot_token=bot_path_token(bot_id),
                    repo_root=Path(repo.path),
                    branch=workstream.branch,
                    base_sha=workstream.base_sha,
                    run_id=None,
                )
            except WorktreeProviderError as exc:
                raise self._translated(exc) from None
            target = minted.record
            created = True
            dirty = minted.dirty
        target = self._ensure_checkout(repo, target)
        if run_id is None and target.state == "leased":
            # The addressed checkout is held by a live run. Pre-V09 this was V02's refusal for the
            # Bot's only checkout; with N checkouts it is still the right answer for *this* one —
            # a caller that wants a different checkout asks for it by name (`worktree.create`).
            raise WorktreeLifecycleError(WORKTREE_BUSY, MSG_BUSY_TARGET)
        try:
            # One selection path for every checkout: truthful state, optional lease, and the same
            # `workspace.acquired` / `workspace.dirty` events an acquisition has always emitted.
            selected = self._provider.reselect(target.worktree_id, run_id=run_id)
        except WorktreeProviderError as exc:
            raise self._translated(exc) from None
        target = selected.record
        try:
            head_sha = self._provider.head_of(target)
        except WorktreeProviderError as exc:
            raise self._translated(exc) from None
        return AcquiredWorkspace(
            workstream=workstream,
            record=target,
            head_sha=head_sha,
            reused=not created,
            created=created,
            dirty=dirty or selected.dirty,
        )

    # -- create: one more checkout (D8) ------------------------------------
    def create(
        self,
        repo: Repo,
        bot_id: str,
        *,
        bot_name: str | None = None,
        base_ref: object = None,
        run_id: object = None,
    ) -> AcquiredWorkspace:
        """Mint (or reuse) **one** checkout for this Bot in this repo on its active branch.

        This is `worktree.create`'s half of D8's split: it does **not** move the workspace pointer.
        ``acquire`` composes this with the move, which is why the shipped method keeps its meaning.
        A branch already checked out by this Bot is reused (no second checkout for the same branch —
        git would refuse it anyway).
        """
        base_sha = self._resolved_base(repo, base_ref)
        checked_run = self._checked_run_id(run_id)
        workstream = self._workstream_for(repo, bot_id, base_sha)
        self._adopt_legacy_checkout(repo, bot_id, bot_name, workstream)
        try:
            rows = self._provider.rows(repo.repo_id, bot_id)
        except WorktreeProviderError as exc:
            raise self._translated(exc) from None
        target = next((record for record in rows if record.branch == workstream.branch), None)
        created = False
        if target is None:
            try:
                minted = self._provider.create_checkout(
                    repo_id=repo.repo_id,
                    bot_id=bot_id,
                    bot_token=bot_path_token(bot_id),
                    repo_root=Path(repo.path),
                    branch=workstream.branch,
                    base_sha=workstream.base_sha,
                    run_id=None,
                )
            except WorktreeProviderError as exc:
                raise self._translated(exc) from None
            target = minted.record
            created = True
        target = self._ensure_checkout(repo, target)
        try:
            selected = self._provider.reselect(target.worktree_id, run_id=checked_run)
        except WorktreeProviderError as exc:
            raise self._translated(exc) from None
        target = selected.record
        try:
            head_sha = self._provider.head_of(target)
        except WorktreeProviderError as exc:
            raise self._translated(exc) from None
        return AcquiredWorkspace(
            workstream=workstream,
            record=target,
            head_sha=head_sha,
            reused=not created,
            created=created,
            dirty=selected.dirty,
        )

    def _ensure_checkout(self, repo: Repo, record: WorktreeRecord) -> WorktreeRecord:
        """Heal a row whose checkout vanished (B12/B18), without touching anything else.

        The primary checkout is V02's to heal (its ``acquire`` already prunes and recreates); this
        only covers the additional ``<token>-wt-<n>`` leaves, whose rows V02 has never seen.
        """
        if Path(record.path).is_dir():
            return record
        try:
            return self._provider.recreate_checkout(record, repo_root=Path(repo.path))
        except WorktreeProviderError as exc:
            raise self._translated(exc) from None

    def _resolved_base(self, repo: Repo, base_ref: object) -> str | None:
        """`baseRef` → commit id (S5 D2's single entry point), or ``None`` when it was not given."""
        if base_ref is None:
            return None
        if not isinstance(base_ref, str) or not ref_name_ok(base_ref):
            raise WorktreeLifecycleError(INVALID_PARAMS, MSG_BASE_REF_INVALID)
        try:
            resolved = gitops.resolve_commit(Path(repo.path), base_ref)
        except gitops.GitUnavailableError as exc:
            raise WorktreeLifecycleError(ADAPTER_UNAVAILABLE, MSG_GIT_UNAVAILABLE) from exc
        except gitops.GitTimeoutError as exc:
            raise WorktreeLifecycleError(INTERNAL, MSG_GIT_TIMEOUT) from exc
        except gitops.GitOutputUndecodableError as exc:
            raise WorktreeLifecycleError(NOT_SUPPORTED, MSG_GIT_REFUSED) from exc
        if resolved is None:
            raise WorktreeLifecycleError(BAD_BASE_REF, MSG_BAD_BASE_REF)
        return resolved

    @staticmethod
    def _checked_run_id(run_id: object) -> str | None:
        """A run id is an opaque kernel-minted string; the store proves it exists (FK to `runs`)."""
        if run_id is None:
            return None
        if not isinstance(run_id, str) or not run_id or len(run_id) > _RUN_ID_MAX_LENGTH:
            raise WorktreeLifecycleError(INVALID_PARAMS, MSG_RUN_ID_INVALID)
        return run_id

    def _workstream_for(self, repo: Repo, bot_id: str, base_sha: str | None) -> WorkstreamRecord:
        """The Bot's active workstream, allocated on demand (V07 D2).

        A Bot that already works here gets its recorded branch back — no second branch, no second
        workstream. The recorded base wins over a re-supplied `baseRef`, exactly like V03's
        idempotent `allocate` (D4) and S7's reuse row.
        """
        try:
            active = self._workstreams.active_for(repo.repo_id, bot_id)
            if active is not None:
                return active
            outcome = self._workstreams.allocate(
                AllocationRequest(repo_id=repo.repo_id, bot_id=bot_id, base_sha=base_sha)
            )
        except WorkstreamServiceError as exc:
            raise WorktreeLifecycleError(exc.code, exc.message) from None
        return outcome.record

    # -- the workstream hand-off (V07 D6) ----------------------------------
    def _align_row_with_workstream(
        self, repo: Repo, bot_id: str, workstream: WorkstreamRecord
    ) -> None:
        """Hand the Bot's existing checkout to its **current** workstream, when that is the story.

        After an integration the merged workstream leaves the row on a branch nobody can submit to,
        and the next acquisition allocates a new workstream — whose branch is not the row's. Moving
        the checkout is right *only* when the row's branch belongs to one of **this Bot's** own
        workstreams; a row pointing anywhere else is not this code's to rewrite (the provider's
        `MSG_STALE_RECORD` refusal stays exactly where it was).

        **V09 narrows it to dead workstreams** (D8). With N checkouts, a row stands for *one*
        checkout, and re-targeting the row whose branch belongs to a workstream that is still
        **active** would steal that workstream's checkout — the exact thing N checkouts exists to
        prevent. A merged/abandoned branch is dead by definition: the checkout on it can no longer
        submit, so handing it to the next workstream is the only useful thing to do with it.

        V02's `rebranch` owns the safety: leased → `WORKTREE_BUSY`, dirty → `WORKTREE_CONFLICT`
        with every byte kept, and the row records the new branch and base.
        """
        try:
            record = self._provider.get(repo.repo_id, bot_id)
            if record is None or record.branch is None or record.branch == workstream.branch:
                return
            own = {
                item.branch: item.state
                for item in self._workstreams.list_for_bot(bot_id)
                if item.repo_id == repo.repo_id
            }
            if own.get(record.branch) is None or own[record.branch] == "active":
                return
            self._provider.rebranch(
                repo.repo_id,
                bot_id,
                branch=workstream.branch,
                base_sha=workstream.base_sha,
            )
        except WorktreeProviderError as exc:
            raise self._translated(exc) from None
        except WorkstreamServiceError as exc:
            raise WorktreeLifecycleError(exc.code, exc.message) from None

    # -- the one migration (V07 D4) ----------------------------------------
    def _adopt_legacy_checkout(
        self,
        repo: Repo,
        bot_id: str,
        bot_name: str | None,
        workstream: WorkstreamRecord,
    ) -> None:
        """Move a pre-V07 S7 checkout onto the workstream branch, in place.

        Narrow by construction: **no row**, the checkout exists, git registers it, and its branch is
        exactly S7's placeholder. Anything else is left alone — a checkout on an unexpected branch
        is either already correct or somebody's manual state, and neither is this module's to move.
        """
        try:
            if self._provider.get(repo.repo_id, bot_id) is not None:
                return
            token = bot_path_token(bot_id)
            path = self._provider.layout_path(repo.repo_id, token)
            if not path.is_dir():
                return
            entries = self._provider.checkouts(
                repo_id=repo.repo_id, bot_token=token, repo_root=Path(repo.path)
            )
        except WorktreeProviderError as exc:
            raise self._translated(exc) from None
        for entry in entries:
            if not entry.tracked or entry.branch is None:
                continue
            if entry.branch == workstream.branch:
                return
            if entry.branch not in _placeholders(token, bot_name):
                return
            try:
                git_write.checkout_branch(Path(entry.path), workstream.branch)
            except git_write.GitRefusedError as exc:
                raise WorktreeLifecycleError(WORKTREE_CONFLICT, MSG_ADOPT_REFUSED) from exc
            except gitops.GitUnavailableError as exc:
                raise WorktreeLifecycleError(ADAPTER_UNAVAILABLE, MSG_GIT_UNAVAILABLE) from exc
            except gitops.GitTimeoutError as exc:
                raise WorktreeLifecycleError(INTERNAL, MSG_GIT_TIMEOUT) from exc
            return

    # -- reads -------------------------------------------------------------
    def _head_of(self, repo: Repo, bot_id: str) -> str:
        """The checkout's current HEAD, read from git's registry (never from the row)."""
        try:
            entries = self._provider.checkouts(
                repo_id=repo.repo_id, bot_token=bot_path_token(bot_id), repo_root=Path(repo.path)
            )
        except WorktreeProviderError as exc:
            raise self._translated(exc) from None
        for entry in entries:
            if entry.tracked and entry.head_sha:
                return entry.head_sha
        raise WorktreeLifecycleError(WORKTREE_CONFLICT, MSG_NO_CHECKOUT)

    def snapshot(self, repo_id: str, bot_id: str) -> WorktreeRecord | None:
        """The row (for callers that must classify before acting, e.g. `worktree.reset`)."""
        return self._provider.get(repo_id, bot_id)

    # -- error mapping -----------------------------------------------------
    @staticmethod
    def _translated(exc: WorktreeProviderError) -> WorktreeLifecycleError:
        """V02's typed refusal → 07 §1.3's name for the same situation."""
        code = WORKTREE_BUSY if exc.code == BUSY else exc.code
        return WorktreeLifecycleError(code, exc.message)


# ---------------------------------------------------------------------------
# V09 · the workspace pointer: many checkouts, one place the Bot stands (issue #127)
# ---------------------------------------------------------------------------
#
# Two concepts, not one (plan §1): a **worktree** is one real checkout a Bot owns, and a
# **workspace** is where it stands *right now* — the root every tool is confined to. This class is
# the only thing that moves the pointer, and it is deliberately separate from the acquisition
# above: acquiring a checkout and standing in it are two gestures (`worktree.create` +
# `workspace.use`, composed as the shipped `worktree.acquire`).


@dataclass(frozen=True, slots=True)
class MovedWorkspace:
    """What one `workspace.use` did — reported, not inferred (D4 clause 2).

    ``moved:false`` with ``reason:"unchanged"`` is the idempotent case (B3): no checkpoint, no move
    row, no event. ``checkpoint_error`` is set when the source was dirty **and** the checkpoint
    failed: the move still happened (D4), and the caller must be able to tell "your work is stored"
    from "this side was clean".
    """

    moved: bool
    reason: str
    from_worktree_id: str | None
    to_worktree_id: str
    checkpoint: CheckpointResult | None = None
    checkpoint_error: str | None = None
    level: str | None = None
    grant: str | None = None


class TaskLeaseSource(Protocol):
    """The **other** lease namespace: an M3 task's hold on a Bot's workspace (§0.2(d)).

    ``storage.db.LeaseStore.active_for_bot`` satisfies it structurally. V09 keeps the two
    namespaces separate (a task is a `tasks` row, a run is a `runs` row) but refuses to let both
    stand in one Bot's workspace at once — see :meth:`WorkspaceLifecycle.move`.
    """

    def active_for_bot(self, bot_id: str) -> object | None: ...


class WorkspaceLifecycle:
    """The pointer, its history, and the per-`(bot, repo)` grants (§2 D1/D4/D5).

    Every write here is a human/caller gesture in V09: there is **no model-facing move** (Q2 — the
    model may move the workspace only in V10). That is why nothing here consults an approval
    policy: a grant is durable authorization, not a per-call prompt (D5's rejected alternative).

    ``provider`` is injected (git + the ``worktrees`` row), ``pointers`` is the v13 store, and
    ``task_leases``/``emit`` are optional seams. No SQLite import, no frame type, no git command of
    its own — the same discipline as :class:`WorktreeLifecycle`.
    """

    def __init__(
        self,
        provider: WorktreeProvider,
        pointers: WorkspaceStore,
        *,
        repos: RepoFactsSource | None = None,
        task_leases: TaskLeaseSource | None = None,
        emit: Callable[[str, dict[str, object]], None] | None = None,
    ) -> None:
        self._provider = provider
        self._pointers = pointers
        self._repos = repos
        self._task_leases = task_leases
        self._emit = emit

    # -- reads -------------------------------------------------------------
    def current(self, bot_id: str) -> WorkspacePointer | None:
        """The pointer row, or ``None`` for "the Bot stands in its memory directory"."""
        return self._pointers.current(bot_id)

    def selection(self, bot_id: str, ladder: object) -> WorkspaceSelection | None:
        """Where the Bot stands and what it may do there, or ``None`` (memory, no repo).

        The level is ``min(ladder, grant)`` (§2 D5 clause 2). A pointer whose grant disappeared
        fails closed with `PERMISSION_DENIED` rather than falling back to the Bot's own ladder: the
        whole point of grants is that reach cannot outlive the authorization that created it.
        """
        pointer = self._pointers.current(bot_id)
        if pointer is None:
            return None
        record = self._provider.get_by_id(pointer.worktree_id)
        if record is None:  # the checkout was deleted: the pointer cascaded with it (B22)
            return None
        grant = self._pointers.grant_for(bot_id, record.repo_id)
        if grant is None:
            raise WorktreeLifecycleError(PERMISSION_DENIED, MSG_NO_GRANT)
        level = effective_permission(ladder, grant.max_permission)
        if level is None:
            raise WorktreeLifecycleError(PERMISSION_DENIED, MSG_LEVEL_UNKNOWN)
        return WorkspaceSelection(
            bot_id=bot_id,
            worktree_id=record.worktree_id,
            repo_id=record.repo_id,
            path=record.path,
            branch=record.branch or "",
            memory_path=str(bot_repo_memory_dir_for_id(bot_id, record.repo_id)),
            level=level,
            grant=grant.max_permission,
        )

    def list_entries(self, bot_id: str, ladder: object) -> list[WorkspaceEntry]:
        """Every checkout this Bot owns, across repos, with which one is current (D8)."""
        pointer = self._pointers.current(bot_id)
        current_id = None if pointer is None else pointer.worktree_id
        entries: list[WorkspaceEntry] = []
        for record in self._provider.rows_for_bot(bot_id):
            grant = self._pointers.grant_for(bot_id, record.repo_id)
            entries.append(
                WorkspaceEntry(
                    worktree_id=record.worktree_id,
                    repo_id=record.repo_id,
                    branch=record.branch,
                    path=record.path,
                    state=record.state,
                    dirty=record.state == "dirty",
                    leased=record.state == "leased",
                    current=record.worktree_id == current_id,
                    grant=None if grant is None else grant.max_permission,
                )
            )
        return entries

    def level_for(self, bot_id: str, repo_id: str, ladder: object) -> str | None:
        """``min(ladder, grant)`` for one pair, or ``None`` when there is no grant (fail closed)."""
        return self._pointers.level_for(bot_id, repo_id, ladder)

    def moves(self, bot_id: str, *, limit: int = 50) -> list[WorkspaceMove]:
        """The Bot's move history, newest first (what `workspace.list`/U13's timeline reads)."""
        return self._pointers.moves(bot_id, limit=limit)

    # -- the move (D4 / D5 / D6) -------------------------------------------
    def move(
        self,
        bot_id: str,
        worktree_id: str,
        *,
        ladder: object = None,
        reason: str = "human",
        actor: str = ACTOR_HUMAN,
        run_id: str | None = None,
    ) -> MovedWorkspace:
        """Move the pointer to one of this Bot's checkouts — the whole precondition ladder (B1–B11).

        Order matters and is the contract:

        1. the id must name **this Bot's** checkout (`INVALID_PARAMS`, B2/B17) — no write;
        2. the target must not be leased by another run (`WORKTREE_BUSY`, B11);
        3. no **M3 task lease** may hold this Bot's workspace (`WORKTREE_BUSY`, the two-namespace
           rule) — V09 keeps the namespaces separate and refuses the overlap;
        4. a grant must exist for the target's repo (`PERMISSION_DENIED`, B6) — no row, no move;
        5. the same checkout you are already in is a no-op (B3): no checkpoint, no record, no event;
        6. the source is checkpointed **best effort** (D4): a failure is reported and never blocks;
        7. the pointer + the `workspace_moves` row are written in one transaction, then
           `workspace.moved` is emitted.
        """
        if reason not in MOVE_REASONS:
            raise WorktreeLifecycleError(INVALID_PARAMS, MSG_MOVE_REASON)
        target = self._provider.get_by_id(worktree_id)
        if target is None or target.bot_id != bot_id:
            raise WorktreeLifecycleError(INVALID_PARAMS, MSG_TARGET_UNKNOWN)
        pointer = self._pointers.current(bot_id)
        from_id = None if pointer is None else pointer.worktree_id
        if from_id == target.worktree_id:
            return MovedWorkspace(
                moved=False,
                reason="unchanged",
                from_worktree_id=from_id,
                to_worktree_id=target.worktree_id,
                level=self._level_or_none(bot_id, target.repo_id, ladder),
                grant=self._grant_or_none(bot_id, target.repo_id),
            )
        if target.state == "leased" and target.lease_run_id != run_id:
            raise WorktreeLifecycleError(WORKTREE_BUSY, MSG_BUSY_TARGET)
        self._require_no_task_lease(bot_id)
        grant = self._pointers.grant_for(bot_id, target.repo_id)
        if grant is None:
            raise WorktreeLifecycleError(PERMISSION_DENIED, MSG_NO_GRANT)
        level = None
        if ladder is not None:
            level = effective_permission(ladder, grant.max_permission)
            if level is None:
                raise WorktreeLifecycleError(PERMISSION_DENIED, MSG_LEVEL_UNKNOWN)
        checkpoint: CheckpointResult | None = None
        checkpoint_error: str | None = None
        if from_id is not None:
            try:
                checkpoint = self._provider.checkpoint_worktree(
                    from_id, task="workspace-move", run_id=run_id
                )
            except WorktreeProviderError:
                # D4: a move never even tries to destroy a byte, so a broken index cannot trap the
                # Bot where it is. The leftover dirt is visible on the next acquisition
                # (`WORKTREE_CONFLICT`), which is where a human is told about it.
                checkpoint_error = MSG_CHECKPOINT_FAILED
        row = self._pointers.move(
            bot_id,
            to_worktree_id=target.worktree_id,
            from_worktree_id=from_id,
            reason=reason,
            actor=actor,
            run_id=run_id,
        )
        self._emit_moved(bot_id, row, checkpoint)
        return MovedWorkspace(
            moved=True,
            reason=reason,
            from_worktree_id=from_id,
            to_worktree_id=row.to_worktree_id,
            checkpoint=checkpoint,
            checkpoint_error=checkpoint_error,
            level=level,
            grant=grant.max_permission,
        )

    def resolve_for_run(
        self, bot_id: str, ladder: object, *, run_id: str, claim: bool = True
    ) -> WorkspaceSelection | None:
        """Run-start resolution (§2 D2): the pointer decides the root; the run leases it.

        This is the first slice in which a **chat** run can touch a repository at all — today its
        root is the Bot's memory directory (`api/runs.py::_spec_for`). Three refusals, all
        fail-closed and all before a byte is written:

        * no grant for the pointer's repo → `PERMISSION_DENIED` (the grant may have been revoked);
        * an M3 task lease holds this Bot → `WORKTREE_BUSY` (the two-namespace rule);
        * another live run holds the checkout → `WORKTREE_BUSY` (V02's partial unique index).
        """
        selection = self.selection(bot_id, ladder)
        if selection is None:
            return None
        self._require_no_task_lease(bot_id)
        if claim:
            try:
                self._provider.claim_worktree(selection.worktree_id, run_id=run_id)
            except WorktreeProviderError as exc:
                raise self._translated(exc) from None
        return selection

    def release_for_run(self, worktree_id: str) -> bool:
        """Give the checkout back at the run's terminal state (the pointer does **not** move)."""
        try:
            result = self._provider.release_worktree(worktree_id)
        except WorktreeProviderError as exc:
            raise self._translated(exc) from None
        return result.released

    # -- the grant (D5 clause 1) -------------------------------------------
    def grant(
        self,
        bot_id: str,
        repo_id: str,
        max_permission: str,
        *,
        granted_by: str = ACTOR_HUMAN,
    ) -> RepoGrant:
        """Create or replace a `(bot, repo)` ceiling. Human surface only — never a model tool."""
        if self._repos is not None and self._repos.get(repo_id) is None:
            raise WorktreeLifecycleError(REPO_NOT_BOUND, MSG_NO_REPO)
        try:
            return self._pointers.set_grant(bot_id, repo_id, max_permission, granted_by=granted_by)
        except ValueError as exc:
            raise WorktreeLifecycleError(INVALID_PARAMS, MSG_GRANT_INVALID) from exc

    def grants(self, bot_id: str) -> list[RepoGrant]:
        """Every grant this Bot holds (the panel's list)."""
        return self._pointers.grants_for_bot(bot_id)

    # -- internals ---------------------------------------------------------
    def _require_no_task_lease(self, bot_id: str) -> None:
        if self._task_leases is None:
            return
        if self._task_leases.active_for_bot(bot_id) is not None:
            raise WorktreeLifecycleError(WORKTREE_BUSY, MSG_TASK_LEASE_HELD)

    def _grant_or_none(self, bot_id: str, repo_id: str) -> str | None:
        grant = self._pointers.grant_for(bot_id, repo_id)
        return None if grant is None else grant.max_permission

    def _level_or_none(self, bot_id: str, repo_id: str, ladder: object) -> str | None:
        if ladder is None:
            return None
        return self._pointers.level_for(bot_id, repo_id, ladder)

    def _emit_moved(
        self, bot_id: str, row: WorkspaceMove, checkpoint: CheckpointResult | None
    ) -> None:
        if self._emit is None:
            return
        payload: dict[str, object] = {
            "botId": bot_id,
            "moveId": row.move_id,
            "fromWorktreeId": row.from_worktree_id,
            "toWorktreeId": row.to_worktree_id,
            "reason": row.reason,
            "actor": row.actor,
        }
        if checkpoint is not None:
            payload["checkpoint"] = {
                "created": checkpoint.created,
                "commit": checkpoint.commit,
                "files": checkpoint.files,
            }
        self._emit("workspace.moved", payload)

    @staticmethod
    def _translated(exc: WorktreeProviderError) -> WorktreeLifecycleError:
        """V02's typed refusal → 07 §1.3's name for the same situation."""
        code = WORKTREE_BUSY if exc.code == BUSY else exc.code
        return WorktreeLifecycleError(code, exc.message)


class TaskWorkspaceAcquirer:
    """The M3 orchestrator's `dict → dict` seam, filled with the **same** acquisition the RPC makes.

    The orchestrator declares ``WorktreeAcquirer`` as a Protocol (S10 D13) and may not import
    `api/*`; a bound handler method is a bare callable and does not satisfy a Protocol — this thin
    object does. It adds no policy: same params in, same 07 payload out, same `FrameError` codes
    (the orchestrator passes those to the task row unchanged, `orchestrator.py:383`).
    """

    def __init__(self, acquire: Callable[[dict[str, object]], dict[str, object]]) -> None:
        self._acquire = acquire

    def acquire(self, params: dict[str, object]) -> dict[str, object]:
        """One task's workspace: `{repoId, botId, baseRef}` → the seven-field acquire payload."""
        return self._acquire(params)


def _placeholders(token: str, bot_name: str | None) -> frozenset[str]:
    """S7's placeholder branch names for one Bot: `bot/<segment>/workspace`.

    Two segments are possible: the id-derived directory token (what `bot_path_token` gives, and the
    only one a global `bot_<ulid>` Bot can have) and the display name S7 used (`api/worktrees.py`
    builds `bot/<bot.name>/workspace`). A name that is not a safe ref segment is not a candidate —
    it could never have become a branch.
    """
    segments = {token}
    if bot_name is not None and _LEGACY_SEGMENT_RE.fullmatch(bot_name):
        segments.add(bot_name)
    return frozenset(f"bot/{segment}/workspace" for segment in segments)


__all__ = [
    "BAD_BASE_REF",
    "MSG_BAD_BASE_REF",
    "MSG_NO_CHECKOUT",
    "MSG_PATH_OUTSIDE",
    "WORKTREE_BUSY",
    "AcquiredWorkspace",
    "RepoFactsSource",
    "TaskWorkspaceAcquirer",
    "WorktreeLifecycle",
    "WorktreeLifecycleError",
]
