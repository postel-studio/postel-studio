"""V09 · `workspace.*` frames over the workspace pointer (issue #127).

`worktree.*` answers "what checkouts does this Bot own"; `workspace.*` answers "where does it stand,
and may it stand there". The split is D8's: `workspace.use` is the move, `worktree.create` mints a
checkout, and the shipped `worktree.acquire` is their composition so no existing caller changes
meaning. This module is the frame half only — every rule (`INVALID_PARAMS` for a foreign id, the
grant, the lease, the best-effort checkpoint, the append-only move row) lives in
`worktree_service.WorkspaceLifecycle`, which the M3/orchestrator paths can also call without
importing `api/*`.

Layering: an L3 handler like `api/worktree_rpc.py` — `dict in → dict/list out`, `FrameError` with an
**already registered** 07 §1.3 code (`INVALID_PARAMS`, `PERMISSION_DENIED`, `WORKTREE_BUSY`,
`REPO_NOT_BOUND`), no FastAPI, no gateway import. The one thing it does beyond parameter mapping is
resolve the Bot's ladder and the optional `runId`, because both are reads of stores this handler is
handed anyway (a frame cannot ask a service "what level is this Bot").
"""

from __future__ import annotations

from typing import Final, Protocol

from postel_studio.api import frames
from postel_studio.api.protocol_errors import guarded
from postel_studio.domain.workspaces import WorkspaceEntry, WorkspaceSelection
from postel_studio.storage.db import BotStore
from postel_studio.worktree_service import (
    INVALID_PARAMS,
    PERMISSION_DENIED,
    MovedWorkspace,
    WorkspaceLifecycle,
    WorktreeLifecycleError,
)

MSG_BOT_ID_INVALID: Final = "botId 参数缺失或不是字符串"
MSG_WORKTREE_ID_INVALID: Final = "worktreeId 参数缺失或不是字符串"
MSG_BOT_NOT_FOUND: Final = "找不到这个 Bot"
MSG_RUN_NOT_FOUND: Final = "runId 不存在或不属于这个 Bot"
MSG_REPO_ID_INVALID: Final = "repoId 参数缺失或不是字符串"
MSG_MAX_PERMISSION: Final = "maxPermission 必须是 L0 / L1 / L2 / L2+"
MSG_RUN_ID_INVALID: Final = "runId 参数缺失或不是字符串"

#: The four grantable levels (05 §2.2). Not imported from the permission enum on purpose: a grant
#: is a **ceiling string**, and this frame must refuse `L3`/`L4` even if the enum ever grows one.
GRANT_LEVELS: Final[frozenset[str]] = frozenset({"L0", "L1", "L2", "L2+"})


class RunLookup(Protocol):
    """The one read this handler needs to validate an optional `runId` (`ProtocolStore`)."""

    def get_run(self, run_id: str) -> object | None: ...


def _fail(code: str, message: str) -> frames.FrameError:
    return frames.FrameError(code, message)


@guarded
class WorkspaceRpc:
    """`workspace.get` / `list` / `use` / `grant` (V09 §4). No model-facing surface in V09."""

    def __init__(
        self,
        workspaces: WorkspaceLifecycle,
        bots: BotStore,
        runs: RunLookup | None = None,
    ) -> None:
        self._workspaces = workspaces
        self._bots = bots
        self._runs = runs

    # -- reads -------------------------------------------------------------
    def get(self, params: dict[str, object]) -> dict[str, object]:
        """`workspace.get {botId}`: where this Bot stands — or the memory directory (no pointer).

        A pointer whose grant has been narrowed **still reports** (the panel must be able to show
        "here, but you may not push"); it is the run constructor that refuses to start.
        """
        bot_id, ladder = self._require_bot(params)
        try:
            selection = self._workspaces.selection(bot_id, ladder)
        except WorktreeLifecycleError as exc:
            if exc.code != PERMISSION_DENIED:
                raise _fail(exc.code, exc.message) from None
            selection = None
        if selection is None:
            return {
                "botId": bot_id,
                "worktreeId": None,
                "path": None,
                "branch": None,
                "kind": "memory",
                "grant": None,
            }
        return self._selection_payload(selection)

    def list(self, params: dict[str, object]) -> list[dict[str, object]]:
        """`workspace.list {botId}`: every checkout this Bot owns, across repos (D7/U13)."""
        bot_id, ladder = self._require_bot(params)
        return [
            self._entry_payload(entry) for entry in self._workspaces.list_entries(bot_id, ladder)
        ]

    # -- writes ------------------------------------------------------------
    def use(self, params: dict[str, object]) -> dict[str, object]:
        """`workspace.use {botId, worktreeId, runId?}`: move the pointer (D4/D5/D6).

        The response is the audited answer, not a boolean: `moved` (false only for "already
        there"), `from`/`to`, and the checkpoint's three-way outcome (`created:true` = "your work
        is stored", `created:false` = "clean", `error` = "I could not store it, and I moved
        anyway").
        """
        bot_id, ladder = self._require_bot(params)
        worktree_id = params.get("worktreeId")
        if not isinstance(worktree_id, str) or not worktree_id:
            raise _fail(INVALID_PARAMS, MSG_WORKTREE_ID_INVALID)
        run_id = self._optional_run(params, bot_id)
        try:
            moved = self._workspaces.move(
                bot_id,
                worktree_id,
                ladder=ladder,
                reason="human",
                actor="human",
                run_id=run_id,
            )
        except WorktreeLifecycleError as exc:
            raise _fail(exc.code, exc.message) from None
        return self._moved_payload(bot_id, moved)

    def grant(self, params: dict[str, object]) -> dict[str, object]:
        """`workspace.grant {botId, repoId, maxPermission}`: a durable per-repo ceiling (D5).

        Human surface only. It is deliberately **not** a model tool (V10's list does not include
        it), so a model loop cannot widen its own reach; it may only move inside what this frame
        and the v13 backfill have already authorized.
        """
        bot_id, _ = self._require_bot(params)
        repo_id = params.get("repoId")
        if not isinstance(repo_id, str) or not repo_id:
            raise _fail(INVALID_PARAMS, MSG_REPO_ID_INVALID)
        level = params.get("maxPermission")
        if not isinstance(level, str) or level not in GRANT_LEVELS:
            raise _fail(INVALID_PARAMS, MSG_MAX_PERMISSION)
        try:
            grant = self._workspaces.grant(bot_id, repo_id, level)
        except WorktreeLifecycleError as exc:
            raise _fail(exc.code, exc.message) from None
        return {
            "botId": grant.bot_id,
            "repoId": grant.repo_id,
            "maxPermission": grant.max_permission,
            "grantedAt": grant.granted_at,
            "grantedBy": grant.granted_by,
        }

    # -- internals ---------------------------------------------------------
    def _require_bot(self, params: dict[str, object]) -> tuple[str, str]:
        """`botId` → the Bot's id and its ladder (the ladder is half of `min(ladder, grant)`)."""
        bot_id = params.get("botId")
        if not isinstance(bot_id, str) or not bot_id:
            raise _fail(INVALID_PARAMS, MSG_BOT_ID_INVALID)
        bot = self._bots.get_global(bot_id)
        if bot is None or bot.deleted:
            raise _fail(INVALID_PARAMS, MSG_BOT_NOT_FOUND)
        return bot_id, bot.permission

    def _optional_run(self, params: dict[str, object], bot_id: str) -> str | None:
        """`runId?` → a run of **this Bot**, or `None` (V09's move is a caller gesture)."""
        raw = params.get("runId")
        if raw is None:
            return None
        if not isinstance(raw, str) or not raw:
            raise _fail(INVALID_PARAMS, MSG_RUN_ID_INVALID)
        if self._runs is None:
            return raw
        run = self._runs.get_run(raw)
        if run is None or getattr(run, "bot_id", None) != bot_id:
            raise _fail(INVALID_PARAMS, MSG_RUN_NOT_FOUND)
        return raw

    def _selection_payload(self, selection: WorkspaceSelection) -> dict[str, object]:
        return {
            "botId": selection.bot_id,
            "worktreeId": selection.worktree_id,
            "repoId": selection.repo_id,
            "path": selection.path,
            "branch": selection.branch,
            "kind": "worktree",
            "grant": {
                "repoId": selection.repo_id,
                "level": selection.grant,
                "effective": selection.level,
            },
        }

    @staticmethod
    def _entry_payload(entry: WorkspaceEntry) -> dict[str, object]:
        return {
            "worktreeId": entry.worktree_id,
            "repoId": entry.repo_id,
            "branch": entry.branch,
            "path": entry.path,
            "state": entry.state,
            "dirty": entry.dirty,
            "leased": entry.leased,
            "current": entry.current,
            "grant": entry.grant,
        }

    @staticmethod
    def _moved_payload(bot_id: str, moved: MovedWorkspace) -> dict[str, object]:
        checkpoint: dict[str, object] = {"created": False, "commit": None, "files": 0}
        if moved.checkpoint is not None:
            checkpoint = {
                "created": moved.checkpoint.created,
                "commit": moved.checkpoint.commit,
                "files": moved.checkpoint.files,
            }
        if moved.checkpoint_error is not None:
            checkpoint["error"] = moved.checkpoint_error
        return {
            "botId": bot_id,
            "moved": moved.moved,
            "reason": moved.reason,
            "from": {"worktreeId": moved.from_worktree_id},
            "to": {"worktreeId": moved.to_worktree_id},
            "checkpoint": checkpoint,
            "effectivePermission": moved.level,
            "grant": moved.grant,
        }


__all__ = [
    "GRANT_LEVELS",
    "MSG_BOT_NOT_FOUND",
    "MSG_MAX_PERMISSION",
    "WorkspaceRpc",
]
