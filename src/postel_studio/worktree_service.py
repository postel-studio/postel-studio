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
from typing import Final

from postel_studio.domain.models import Repo, ref_name_ok
from postel_studio.domain.state import bot_path_token
from postel_studio.domain.workstreams import WorkstreamRecord
from postel_studio.gitops import repo as gitops
from postel_studio.gitops import worktrees as git_write
from postel_studio.gitops.worktree_provider import (
    BUSY,
    WorktreeProvider,
    WorktreeProviderError,
    WorktreeRecord,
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
    """One successful acquisition: the row, the workstream that owns its branch, and git's HEAD."""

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
        """
        base_sha = self._resolved_base(repo, base_ref)
        checked_run = self._checked_run_id(run_id)
        workstream = self._workstream_for(repo, bot_id, base_sha)
        self._align_row_with_workstream(repo, bot_id, workstream)
        self._adopt_legacy_checkout(repo, bot_id, bot_name, workstream)
        try:
            request = self._workstreams.acquire_request(
                workstream.workstream_id, run_id=checked_run
            )
        except WorkstreamServiceError as exc:
            raise WorktreeLifecycleError(exc.code, exc.message) from None
        try:
            result = self._provider.acquire(request)
        except WorktreeProviderError as exc:
            raise self._translated(exc) from None
        head_sha = self._head_of(repo, bot_id)
        return AcquiredWorkspace(
            workstream=workstream,
            record=result.record,
            head_sha=head_sha,
            reused=result.reused,
            created=result.created,
            dirty=result.dirty,
        )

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

        V02's `rebranch` owns the safety: leased → `WORKTREE_BUSY`, dirty → `WORKTREE_CONFLICT`
        with every byte kept, and the row records the new branch and base.
        """
        try:
            record = self._provider.get(repo.repo_id, bot_id)
            if record is None or record.branch is None or record.branch == workstream.branch:
                return
            own_branches = {
                item.branch
                for item in self._workstreams.list_for_bot(bot_id)
                if item.repo_id == repo.repo_id
            }
            if record.branch not in own_branches:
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
