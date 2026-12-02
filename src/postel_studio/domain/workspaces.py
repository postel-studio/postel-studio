"""V09 · the workspace/worktree split, as **pure** vocabulary (issue #127).

Two concepts the shipped kernel welds together (docs/design/issues/V09-workspace-plan.md §1):

| term | meaning | how many |
|---|---|---|
| **worktree** | one real git checkout (a repo + a branch), owned by one Bot | N per Bot |
| **workspace** | where the Bot stands *now* — the root tools are confined to | one, and it moves |

This module owns the value types and the one comparison the split needs, and nothing else: no IO,
no SQLite, no git, no event. The reason it exists at all is a layering one — the move service
(`worktree_service.py`, L3), the chat composition root (`api/runs.py`, L3) and the task run-spec
(`orchestrator.py`, L3) all need the same three answers ("where does this Bot stand", "what is it
allowed to do there", "what does a move record"), and none of them may import another L3 handler.
An L0 module is the place where they can agree.

The permission half is deliberately a **pure** function: `effective_permission` is the security
boundary of the whole slice (§2 D5), so it must be testable without a database, a repo or a run.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from postel_studio.domain.models import permission_parse

#: The closed `workspace_moves.reason` set (v13 DDL, §2 D7.1). Everything that moves a pointer
#: declares *why*; the audit question "what was this Bot doing at 14:02" is answered from here.
MOVE_REASONS: Final[tuple[str, ...]] = (
    "run_start",
    "tool",
    "dispatch",
    "human",
    "recovery",
)

#: The actor vocabulary the DDL documents (`workspace_moves.actor`). `bot:<id>` is written by the
#: frame/service, never by the model directly — V09 ships no model-facing move at all (§2 D2).
ACTOR_HUMAN: Final = "human"
ACTOR_KERNEL: Final = "kernel"


def actor_bot(bot_id: str) -> str:
    """The audit actor for "this Bot's own gesture" (a run-scoped move, V10)."""
    return f"bot:{bot_id}"


def effective_permission(ladder: object, grant: object) -> str | None:
    """`min(bot.permission, bot_repo_grants.max_permission)` on the ladder (§2 D5 clause 2).

    `L0 < L1 < L2 < L2+` is `domain.models`' ladder; this function only picks the lower rank. A
    move **never raises** authority: the effective level is what a run is built with, so a Bot that
    is L2 at home and granted L1 in another repo runs that repo at L1 — and the L1 policy is what
    makes `git push origin` denied, with no change to `runner.policy_for` at all.

    Either end being unparsable (`None`, `"L3"`, `"l1"`, `42`) answers `None` — fail closed. The
    caller must treat `None` as "no authority", never as "use the other one".
    """
    left = permission_parse(ladder)
    right = permission_parse(grant)
    if left is None or right is None:
        return None
    return (left if left.rank <= right.rank else right).value


@dataclass(frozen=True, slots=True)
class WorkspaceSelection:
    """What a run needs to know about where it stands: the root, the branch, the authority.

    Built once at run construction (§2 D2: the pointer is resolved at run start, never passed as a
    run parameter) and consumed by both composition roots. ``worktree_id`` is ``None`` when the Bot
    stands in its memory directory (no pointer row, or V09's "no row = memory" encoding); in that
    case ``level`` is the Bot's own ladder — nothing about "no repo" can *lower* it, because there
    is no repo to be granted in.
    """

    bot_id: str
    worktree_id: str | None
    repo_id: str | None
    path: str
    branch: str
    memory_path: str
    level: str
    grant: str | None = None

    @property
    def in_worktree(self) -> bool:
        """True when the root is a real checkout (rather than the Bot's memory directory)."""
        return self.worktree_id is not None


@dataclass(frozen=True, slots=True)
class WorkspaceEntry:
    """One checkout the Bot owns, as `workspace.list` reports it (§4)."""

    worktree_id: str
    repo_id: str
    branch: str | None
    path: str
    state: str
    dirty: bool
    leased: bool
    current: bool
    grant: str | None


__all__ = [
    "ACTOR_HUMAN",
    "ACTOR_KERNEL",
    "MOVE_REASONS",
    "WorkspaceEntry",
    "WorkspaceSelection",
    "actor_bot",
    "effective_permission",
]
