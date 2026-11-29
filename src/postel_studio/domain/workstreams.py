"""Workstream vocabulary: branch policy, ids, state machine, row value type (V03, doc 19 §2).

Layer **L0** (like `domain.state` / `domain.repos`): no IO, no SQLite, no git, no framework. Three
reasons this is a module of its own instead of edits to `models.py` / `state.py`:

* **The branch name is a contract.** doc 19 §2 fixes it as `bot/<bot-slug>/<ulid>`, and V02 creates
  that ref from the base sha this slice records. One function builds it for the whole slice, so the
  store, the service, the tests and (later) D04b cannot each spell it slightly differently.
* **The bot slug must be the id-derived token**, not the Bot's display name (D04a D1): the worktree
  directory V02 uses is `<state root>/worktrees/<repo-id>/<bot-token>/`, so deriving the branch from
  the same token means a Bot rename can move neither the checkout nor the branch.
* **The state machine is closed.** `active → abandoned | merged` and nothing else; `merged` and
  `abandoned` are terminal (doc 19 §2). The transition table lives here so the store refuses an
  illegal write with a registered code instead of trusting its caller.

The row value type and the store Protocol also live here rather than in the service for the same
reason V02 put its Protocol in `gitops/worktree_provider.py`: `storage/` must be able to import the
type it produces without importing an upper layer. V03's Protocol sits one layer *below* the
service, so the store keeps its "no upper imports" rule without V02's registered
`storage → gitops` peer edge.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Protocol

from postel_studio.domain.models import ulid
from postel_studio.domain.state import bot_path_token

# ---------------------------------------------------------------------------
# 07 §1.3 codes this slice may answer with (no new code — D8 of the spec)
# ---------------------------------------------------------------------------

INVALID_PARAMS: Final = "INVALID_PARAMS"
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"
BAD_BASE_REF: Final = "BAD_BASE_REF"
WORKTREE_CONFLICT: Final = "WORKTREE_CONFLICT"
BUSY: Final = "BUSY"
ADAPTER_UNAVAILABLE: Final = "ADAPTER_UNAVAILABLE"
NOT_SUPPORTED: Final = "NOT_SUPPORTED"
INTERNAL: Final = "INTERNAL"

# ---------------------------------------------------------------------------
# Ids and the branch name
# ---------------------------------------------------------------------------

#: Row prefix, the same shape `wt_` / `cand_` use: the id is `<prefix><ULID>`.
WORKSTREAM_ID_PREFIX: Final = "ws_"

#: 26-char Crockford base32 body (same alphabet as `models.ulid` / D04a's global Bot id).
WORKSTREAM_ULID_LENGTH: Final = 26

#: `ws_` + 26 chars.
WORKSTREAM_ID_LENGTH: Final = len(WORKSTREAM_ID_PREFIX) + WORKSTREAM_ULID_LENGTH

#: doc 19 §2's namespace. `gitops/worktrees.BRANCH_PREFIX` is the same string for S7's placeholder
#: branch; the layer rule forbids `gitops → domain`, so the two copies exist by design.
BRANCH_PREFIX: Final = "bot"

#: Crockford body, **either case**: clients may send a lowercased id and `normalize_workstream_id`
#: upper-cases it, so the two spellings can never become two rows (spec D2).
_ULID_BODY_RE: Final = re.compile(r"^[0-9A-HJKMNP-TV-Za-hjkmnp-tv-z]{26}$")
#: Path/branch-safe slug: D04a's `bot_path_token` output shape (lowercase, no separators).
_BOT_SLUG_RE: Final = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
#: The full branch, anchored: prefix, slug, the workstream's lowercased ULID body.
_BRANCH_RE: Final = re.compile(r"^bot/[a-z0-9][a-z0-9_-]{0,63}/[0-9a-hjkmnp-tv-z]{26}$")

#: The closed lifecycle of doc 19 §2 (the v9 `workstreams.state` CHECK vocabulary).
WORKSTREAM_STATES: Final[tuple[str, ...]] = ("active", "abandoned", "merged")

#: `active → abandoned | merged`; both successors are terminal. A table (not a chain of `if`s) so
#: "which edges exist" is readable in one place and `workstream_transition_ok` cannot drift.
WORKSTREAM_TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    "active": frozenset({"abandoned", "merged"}),
    "abandoned": frozenset(),
    "merged": frozenset(),
}

#: Non-terminal state: at most one per `(repo, bot)` (D6).
ACTIVE: Final = "active"
ABANDONED: Final = "abandoned"
MERGED: Final = "merged"


def new_workstream_id(now_ms: int | None = None, randomness: bytes | None = None) -> str:
    """Mint a workstream id: `ws_` + uppercase ULID.

    Same generator as every other id in the repo (`models.ulid`), same deterministic injection
    points (`now_ms` / `randomness`) so tests can assert an exact id without freezing the clock.
    """
    return WORKSTREAM_ID_PREFIX + ulid(now_ms, randomness)


def is_workstream_id(value: object) -> bool:
    """`ws_` + 26 Crockford chars in either case (shape only; normalise before comparing).

    Case is accepted here and collapsed by :func:`normalize_workstream_id`: a client may round-trip
    the lowercased form used on the branch, and it must resolve to the same row.
    """
    if not isinstance(value, str) or len(value) != WORKSTREAM_ID_LENGTH:
        return False
    return value.startswith(WORKSTREAM_ID_PREFIX) and (
        _ULID_BODY_RE.fullmatch(value[len(WORKSTREAM_ID_PREFIX) :]) is not None
    )


def normalize_workstream_id(value: object) -> str | None:
    """The canonical form (`ws_` + uppercase body), or `None` for a malformed id.

    Canonicalisation is why a lowercase id from a client cannot become a second row: `get()` and
    `allocate()` normalise first, so `ws_01j8…` and `ws_01J8…` are the same workstream.
    """
    if not is_workstream_id(value):
        return None
    assert isinstance(value, str)  # implied by is_workstream_id
    return WORKSTREAM_ID_PREFIX + value[len(WORKSTREAM_ID_PREFIX) :].upper()


def workstream_ulid(workstream_id: object) -> str | None:
    """The bare 26-char ULID body, lowercased for a ref name; `None` for a malformed id."""
    canonical = normalize_workstream_id(workstream_id)
    if canonical is None:
        return None
    return canonical[len(WORKSTREAM_ID_PREFIX) :].lower()


def workstream_transition_ok(current: object, target: object) -> bool:
    """Is `current → target` an edge of doc 19 §2's machine? Pure; unknown states are `False`.

    Unknown values fail closed: corrupted rows must not be able to escape the machine just because
    no rule mentions them.
    """
    if not isinstance(current, str) or not isinstance(target, str):
        return False
    allowed = WORKSTREAM_TRANSITIONS.get(current)
    return allowed is not None and target in allowed


def bot_slug(bot_id: object) -> str:
    """The branch's Bot segment: D04a's id-derived path token, lowercased.

    Deliberately **not** `bots.name`: the display name can be renamed (doc 14 §5.1) while a branch,
    like the worktree directory, must keep pointing at the same Bot. Raises `ValueError` for an
    empty id — `bot_path_token` already refuses it, and a caller never has a Bot without an id.
    """
    token = bot_path_token(bot_id)
    if _BOT_SLUG_RE.fullmatch(token) is None:
        raise ValueError("bot token is not a safe branch segment")
    return token.lower()


def workstream_branch(bot_id: object, workstream_id: object) -> str:
    """`bot/<bot-slug>/<workstream-ulid>` (doc 19 §2) — the one builder of this string.

    Raises `ValueError` when either part cannot be shaped into a git-ref-safe name; callers turn
    that into `INVALID_PARAMS` **before** anything is written (never patch the result afterwards:
    a half-checked ref name is how an injection reaches `git worktree add`).
    """
    slug = bot_slug(bot_id)
    body = workstream_ulid(workstream_id)
    if body is None:
        raise ValueError("workstream id is not a ws_ + ULID id")
    branch = f"{BRANCH_PREFIX}/{slug}/{body}"
    if _BRANCH_RE.fullmatch(branch) is None:  # pragma: no cover - the two checks above imply this
        raise ValueError("derived branch name is not ref-name safe")
    return branch


def is_workstream_branch(branch: object) -> bool:
    """Shape check for a branch that claims to belong to a workstream (uses/tests)."""
    return isinstance(branch, str) and _BRANCH_RE.fullmatch(branch) is not None


# ---------------------------------------------------------------------------
# Persistence contract (implemented by `storage/workstream_store.py`)
# ---------------------------------------------------------------------------


class WorkstreamStateError(RuntimeError):
    """A write refused by the store, carrying an already-registered 07 §1.3 code.

    The service catches it and re-raises its own typed error with the same code, so the frame layer
    (D04b) never has to know which layer refused: the code is the contract, the message is not.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class WorkstreamRecord:
    """One `workstreams` row (doc 18 §3.2), exactly as persisted."""

    workstream_id: str
    repo_id: str
    bot_id: str
    branch: str
    base_sha: str
    state: str
    created_at: float
    updated_at: float


@dataclass(frozen=True, slots=True)
class BotFacts:
    """The two facts about a Bot this slice needs: it exists, and whether it is tombstoned."""

    bot_id: str
    deleted: bool


@dataclass(frozen=True, slots=True)
class WorkstreamAbandonment:
    """Result of the store's atomic `active → abandoned` write (§D7)."""

    record: WorkstreamRecord
    changed: bool


class WorkstreamStateStore(Protocol):
    """Persistence contract; the real implementation is `storage/workstream_store.py`.

    Reads are plain selects. `insert` performs the one-active-per-`(repo, bot)` pre-check **inside
    one `BEGIN IMMEDIATE` transaction** (v10 has no index for it — spec D6/Q2), and `abandon` is a
    conditional `UPDATE … WHERE state = 'active'` so two racing callers cannot both "win".
    """

    def get(self, workstream_id: str) -> WorkstreamRecord | None: ...

    def list_for_repo(self, repo_id: str) -> list[WorkstreamRecord]: ...

    def list_for_bot(self, bot_id: str) -> list[WorkstreamRecord]: ...

    def active_for(self, repo_id: str, bot_id: str) -> WorkstreamRecord | None: ...

    def active_for_bot(self, bot_id: str) -> WorkstreamRecord | None: ...

    def bot_facts(self, bot_id: str) -> BotFacts | None: ...

    def bot_for_run(self, run_id: str) -> BotFacts | None: ...

    def insert(
        self,
        *,
        workstream_id: str,
        repo_id: str,
        bot_id: str,
        branch: str,
        base_sha: str,
        state: str,
        now: float,
    ) -> WorkstreamRecord: ...

    def abandon(self, workstream_id: str, *, now: float) -> WorkstreamAbandonment: ...


__all__ = [
    "ABANDONED",
    "ACTIVE",
    "ADAPTER_UNAVAILABLE",
    "BAD_BASE_REF",
    "BRANCH_PREFIX",
    "BUSY",
    "INTERNAL",
    "INVALID_PARAMS",
    "MERGED",
    "NOT_SUPPORTED",
    "REPO_NOT_BOUND",
    "WORKSTREAM_ID_LENGTH",
    "WORKSTREAM_ID_PREFIX",
    "WORKSTREAM_STATES",
    "WORKSTREAM_TRANSITIONS",
    "WORKSTREAM_ULID_LENGTH",
    "WORKTREE_CONFLICT",
    "BotFacts",
    "WorkstreamAbandonment",
    "WorkstreamRecord",
    "WorkstreamStateError",
    "WorkstreamStateStore",
    "bot_slug",
    "is_workstream_branch",
    "is_workstream_id",
    "new_workstream_id",
    "normalize_workstream_id",
    "workstream_branch",
    "workstream_transition_ok",
    "workstream_ulid",
]
