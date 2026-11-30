"""V06 · remote-sync vocabulary: the closed state set, its fixed messages, and the result types.

This module is **pure** (L0): no IO, no `git`, no SQLite, no network, no `pathlib`. It exists so the
three layers that need to agree about "what happened to this branch" share one vocabulary instead
of three string literals:

- :mod:`postel_studio.gitops.sync` maps *git's* answers (exit codes, `--porcelain` flags) onto
  primitives, never onto opinions;
- :mod:`postel_studio.sync_service` decides which state a set of facts *is*;
- the (future) D04b frame and U05/U06 panel render :data:`STATE_MESSAGES` verbatim.

Two decisions are encoded here as data rather than as prose in a docstring:

1. **The state set is closed and `snake_case`.** Frame payloads will carry these strings, so a
   rename is a protocol break; a test asserts the set and the style.
2. **Every state has a fixed sentence.** Messages are constants with no interpolation: no path, no
   remote URL, no branch name, no git output can leak into the UI through a failure (05 §4.2).
   The *facts* a user needs (shas, counts, branch name) travel as structured fields, never inside
   a message.

:class:`AuthAvailability` is deliberately **not** a state: "the credential is fine" is not an
outcome, and `unknown` is an honest third answer for a URL nobody can classify (a local path, an
`ssh://` remote, or a connectivity failure that says nothing about the credential).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class SyncState(StrEnum):
    """Everything a fetch or push of one branch can conclude (doc 19 §6, V06 D5).

    | value | meaning |
    |---|---|
    | ``UP_TO_DATE`` | local and remote agree (or the branch was never pushed and nothing arrived) |
    | ``UPDATED`` | the remote has commits this branch does not (a fast-forward is possible) |
    | ``PUSHED`` | push moved the remote ref to our tip |
    | ``NO_COMMITS`` | push refused: the branch tip is still its recorded base |
    | ``DIVERGED`` | both sides moved: neither is an ancestor of the other |
    | ``REMOTE_GONE`` | the remote branch is gone although we had a tracking ref for it |
    | ``BRANCH_MISSING`` | the local branch does not exist (nothing to fetch/push) |
    | ``DEFAULT_BRANCH`` | push refused: the branch is the default branch (never push it) |
    | ``AUTH`` | the credential is missing/expired/rejected: the user must re-authorise |
    | ``UNREACHABLE`` | the remote could not be reached (bad path, DNS, refused connection) |
    | ``NO_REMOTE`` | this repository has no remote to sync with |
    """

    UP_TO_DATE = "up_to_date"
    UPDATED = "updated"
    PUSHED = "pushed"
    NO_COMMITS = "no_commits"
    DIVERGED = "diverged"
    REMOTE_GONE = "remote_gone"
    BRANCH_MISSING = "branch_missing"
    DEFAULT_BRANCH = "default_branch"
    AUTH = "auth"
    UNREACHABLE = "unreachable"
    NO_REMOTE = "no_remote"


class AuthAvailability(StrEnum):
    """What the injected credential source can say about one remote URL (V06 D6).

    ``UNKNOWN`` is a real answer, not a placeholder: a local path has no credential at all, an
    `ssh://` remote's credential belongs to the user's agent, and "the network was down" says
    nothing about whether the token is valid.
    """

    CONNECTED = "connected"
    NEEDS_AUTH = "needs_auth"
    NOT_REQUIRED = "not_required"
    UNKNOWN = "unknown"


#: One fixed sentence per state (see the module docstring: never interpolated).
STATE_MESSAGES: Final[dict[SyncState, str]] = {
    SyncState.UP_TO_DATE: "this branch is up to date with its remote",
    SyncState.UPDATED: "the remote has commits this branch does not have",
    SyncState.PUSHED: "the branch was pushed to the remote",
    SyncState.NO_COMMITS: "the branch has no commits on top of its base; nothing to push",
    SyncState.DIVERGED: "both branches moved; rebase before pushing again",
    SyncState.REMOTE_GONE: "the remote branch no longer exists",
    SyncState.BRANCH_MISSING: "the branch does not exist in this repository",
    SyncState.DEFAULT_BRANCH: "the default branch is never pushed from here",
    SyncState.AUTH: "the remote account is missing, expired or rejected; reconnect it and retry",
    SyncState.UNREACHABLE: "the remote could not be reached",
    SyncState.NO_REMOTE: "this repository has no remote",
}

#: Order of precedence when several branches are reported (fetch of default + workstream).
#: The first state present wins: a divergence on either branch is more urgent than "updated".
STATE_PRECEDENCE: Final[tuple[SyncState, ...]] = (
    SyncState.AUTH,
    SyncState.UNREACHABLE,
    SyncState.NO_REMOTE,
    SyncState.DIVERGED,
    SyncState.REMOTE_GONE,
    SyncState.UPDATED,
    SyncState.BRANCH_MISSING,
    SyncState.UP_TO_DATE,
)

#: The `refs/heads/` prefix git prints; strip it once so callers compare short names.
HEADS_PREFIX: Final = "refs/heads/"
#: Tracking refs this kernel reads and writes (V06 D7: one namespace, `origin`).
TRACKING_PREFIX: Final = "refs/remotes/origin/"
#: The literal upstream name this slice treats as "the remote" (D7).
REMOTE_NAME: Final = "origin"
#: Remote URL schemes that carry an HTTP credential. Everything else is credential-free here (D6).
HTTP_PREFIXES: Final[tuple[str, ...]] = ("https://", "http://")


@dataclass(frozen=True, slots=True)
class BranchSync:
    """The state of **one** branch after a fetch/push (V06 D5).

    ``local_sha``/``remote_sha`` are full object ids or ``None`` (never truncated, never guessed);
    ``remote_sha`` is what the *remote ref* pointed at, i.e. the freshly written tracking ref after
    a fetch, or the last known tracking tip for ``REMOTE_GONE``. ``local_only``/``remote_only`` are
    the two `rev-list --left-right --count` numbers (D8) — 0/0 when the question did not apply.
    """

    branch: str
    state: SyncState
    local_sha: str | None = None
    remote_sha: str | None = None
    local_only: int = 0
    remote_only: int = 0
    remote_branch_existed: bool = False
    default_branch: bool = False


@dataclass(frozen=True, slots=True)
class FetchResult:
    """What one fetch concluded, per branch, plus the aggregate state the panel shows.

    ``remote_url`` is the URL the fetch used **after** `security.redact` (a credential in an URL is
    a shape, not a path); ``None`` when there is no remote. One result covers both branches because
    one network round-trip answers both, and reporting them separately would imply two calls.
    """

    repo_id: str
    state: SyncState
    default: BranchSync
    workstream: BranchSync | None = None
    remote_url: str | None = None
    fetched_at: float = 0.0
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class PushResult:
    """What one push concluded (V06 D3/D5).

    ``pushed`` is the fact "this call created/moved the remote ref"; ``pr_ready`` is the derived
    "a pull request can be opened for this branch" (the branch exists at our tip and is not the
    default branch). ``remote_branch_existed`` is the *before* answer, which is the interesting one
    for the UI ("new branch" vs "updated an existing PR's branch").
    """

    repo_id: str
    workstream_id: str
    branch: str
    state: SyncState
    base_sha: str
    pushed: bool = False
    dirty: bool = False
    pr_ready: bool = False
    local_sha: str | None = None
    remote_sha_before: str | None = None
    remote_sha_after: str | None = None
    remote_branch_existed: bool = False
    local_only: int = 0
    remote_only: int = 0
    detail: str | None = None


def short_branch(value: str | None) -> str | None:
    """``refs/heads/x`` → ``x``; anything else is returned unchanged (``None`` stays ``None``)."""
    if value is None:
        return None
    return value[len(HEADS_PREFIX) :] if value.startswith(HEADS_PREFIX) else value


def is_default_branch(branch: object, *defaults: str | None) -> bool:
    """Fail-closed "is this the branch we must never push?" (V06 D3 check E/J).

    ``True`` for an empty/unknown branch name — the caller cannot prove it is safe, and the cost of
    being wrong in that direction is a push to `main`. Any candidate equal to the branch after
    stripping ``refs/heads/`` counts, so a recorded default of ``refs/heads/main`` and a
    workstream branch of ``main`` compare equal.
    """
    if not isinstance(branch, str) or not branch.strip():
        return True
    wanted = short_branch(branch)
    for candidate in defaults:
        cleaned = short_branch(candidate)
        if cleaned and cleaned == wanted:
            return True
    return False


def is_diverged(local_only: int, remote_only: int) -> bool:
    """Both sides have commits the other does not: a plain fast-forward is impossible."""
    return local_only > 0 and remote_only > 0


def is_push_ready(*, local_sha: str | None, remote_sha: str | None, branch: str) -> bool:
    """``True`` when a pull request could be opened from this branch right now (V06 D3).

    Requires the remote to hold exactly our commit (otherwise the PR would not show this work) and
    the branch not to be a default branch. It deliberately does **not** ask whether a PR already
    exists: that is G04's read, and this slice must not make a second claim about it.
    """
    return local_sha is not None and remote_sha == local_sha and not is_default_branch(branch)


def aggregate_state(states: tuple[SyncState, ...]) -> SyncState:
    """The single state a multi-branch fetch reports (first match in :data:`STATE_PRECEDENCE`).

    An empty input is a code defect, not a state: return ``UP_TO_DATE`` rather than inventing a
    twelfth value (a caller with no branches has nothing to report).
    """
    for candidate in STATE_PRECEDENCE:
        if candidate in states:
            return candidate
    return SyncState.UP_TO_DATE


__all__ = [
    "HEADS_PREFIX",
    "HTTP_PREFIXES",
    "REMOTE_NAME",
    "STATE_MESSAGES",
    "STATE_PRECEDENCE",
    "TRACKING_PREFIX",
    "AuthAvailability",
    "BranchSync",
    "FetchResult",
    "PushResult",
    "SyncState",
    "aggregate_state",
    "is_default_branch",
    "is_diverged",
    "is_push_ready",
    "short_branch",
]
