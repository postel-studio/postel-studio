"""Advance a branch atomically, and make the checkout that has it follow (V05, doc 19 §5).

This module is the **second** declared git write surface (the first is
:mod:`postel_studio.gitops.worktrees`, S7/S11/V04). It exists so that "integrate a submission into
the default branch" has its own auditable file instead of widening the worktree lifecycle's
allow-list: two unrelated lifecycles (a Bot's workspace vs. `main`) in one file means a reviewer of
either slice has to re-read the other.

Four commands, and nothing else:

1. ``symbolic-ref --quiet --short HEAD`` — which branch does this checkout have? (read; V05 must not
   touch a checkout that is not on the target branch)
2. ``rev-parse --is-bare-repository`` — is there a working tree at all? (read; bare repos and
   missing checkouts are legitimate states)
3. ``update-ref <ref> <new> <old>`` — **the atomic update.** Passing the expected old value turns
   this into a compare-and-swap: git either moves the ref or refuses because the value it expected
   is not there. That refusal is the whole concurrency story of doc 19 §5 — a second integration,
   or a commit landing on `main` while we decide, loses the race instead of overwriting the winner.
4. ``read-tree (-n) -u -m <sha>`` — make the index/working tree match a commit **without touching
   any file that has local modifications**: it refuses ("Entry … not uptodate") instead of
   overwriting, which is the behaviour `git pull` shows a user in the same situation. Measured:
   an untracked file that the update would create gives
   "Untracked working tree file … would be overwritten by merge".

What is deliberately **absent** (doc 19 §5/§6, doc 20 D10; the same red lines V02/V03/V04 keep):

- no ``--force`` / ``-f``, ever;
- no ``merge`` and no ``commit``: integration is a ref update, so a merge commit is not even
  expressible here;
- no ``reset --hard`` / ``checkout -f`` / ``clean``: local work is never destroyed by an
  integration; a refusal is a failure the caller reports;
- no ``push`` and no remote of any kind (V06 owns that);
- no abbreviation of the object ids: caller-supplied ids are validated against the object-id shape
  before they reach git, and ``update-ref`` receives them verbatim.

Subprocess discipline is the repo's one shell (:func:`postel_studio.gitops.repo.git_env`): literal
argv, ``shell=False``, ``stdin=DEVNULL``, a 30 s timeout (a worktree checkout of a large tree is not
a millisecond operation), and non-zero exit → typed refusal, never parsed stderr text.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Final

from postel_studio.gitops.repo import (
    GitTimeoutError,
    GitUnavailableError,
    git_env,
    git_executable,
)

#: Same upper bound as the other write surface (`gitops/worktrees.py`): a checkout of a big tree is
#: not a read. Read-only probes of this module are still cheap, so one timeout serves both.
BRANCH_TIMEOUT_SECONDS: Final = 30.0

#: Object id shape (SHA-1 40 / SHA-256 64, lowercase). This module never accepts a ref **name** from
#: a caller for anything but the branch it is told to advance, and that name is validated too.
_OBJECT_ID: Final = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
#: A branch-shaped ref: no `..`, no `~`/`^`/`:`/space/`?`/`*`, not `-`-leading, not `refs/…`.
#: Callers pass a recorded branch name (`repos.default_branch` / `workstreams.branch`); this is the
#: last assertion before it reaches git, exactly like `worktrees._BRANCH_SAFE`.
_BRANCH_SAFE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,255}")


class GitRefusedError(RuntimeError):
    """git refused the operation (non-zero exit). The caller maps it onto a 07 §1.3 code.

    The message is ours, never git's localized text (05 §4.2): stderr is dropped on purpose.
    """


def _run(
    args: list[str], *, root: Path, timeout: float = BRANCH_TIMEOUT_SECONDS
) -> subprocess.CompletedProcess[str]:
    """Run one literal-argv git command in ``root``; never raises for a non-zero exit."""
    command = [git_executable(), "-C", str(root), *args]
    try:
        return subprocess.run(
            command,
            shell=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            env=git_env(),
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except FileNotFoundError:  # pragma: no cover - probing and running disagree
        raise GitUnavailableError("git is not installed") from None
    except subprocess.TimeoutExpired:
        raise GitTimeoutError(f"git timed out (>{timeout}s)") from None
    except OSError as exc:  # exec failure: still "cannot start it"
        raise GitUnavailableError("git could not be started") from exc


def _check_branch(branch: object) -> str:
    """A branch name that is safe to hand to git as ``refs/heads/<branch>``."""
    if not isinstance(branch, str) or _BRANCH_SAFE.fullmatch(branch) is None:
        raise GitRefusedError("branch name is not safely shaped for the advance path")
    if ".." in branch or branch.endswith("/") or "//" in branch or branch.startswith("refs/"):
        raise GitRefusedError("branch name is not safely shaped for the advance path")
    return branch


def _check_object_id(value: object, *, what: str) -> str:
    """A full 40/64-char object id. Abbreviations and ref names are refused, not resolved."""
    if not isinstance(value, str) or _OBJECT_ID.fullmatch(value) is None:
        raise GitRefusedError(f"{what} is not an object id")
    return value


def checked_out_branch(root: Path) -> str | None:
    """The branch this checkout has checked out, or ``None`` for detached HEAD.

    ``symbolic-ref --quiet --short HEAD`` answers exactly that: a detached HEAD has no symbolic ref
    (exit 1 → ``None``), and a bare repository has HEAD pointing at a branch but **no working tree**
    — :func:`is_bare_repository` is what distinguishes the two, because reconciling a bare repo's
    index would be meaningless.
    """
    result = _run(["symbolic-ref", "--quiet", "--short", "HEAD"], root=root)
    if result.returncode != 0:
        return None
    value = result.stdout.strip()
    return value or None


def is_bare_repository(root: Path) -> bool:
    """Is ``root`` a bare repository (no working tree)? Unanswerable → ``False`` (fail safe: we then
    treat it as a checkout and let the reconciliation refuse if it cannot work)."""
    result = _run(["rev-parse", "--is-bare-repository"], root=root)
    return result.returncode == 0 and result.stdout.strip() == "true"


def advance_branch(root: Path, branch: object, new_sha: object, *, expected_old: object) -> None:
    """Move ``refs/heads/<branch>`` from ``expected_old`` to ``new_sha`` — compare-and-swap.

    ``update-ref <ref> <new> <old>`` is git's atomic primitive: if the current value is not ``old``
    it exits non-zero and leaves the ref alone. That is doc 19 §5's "never force, never a merge
    commit" turned into one command: there is no way to express a force update here, and a
    concurrent writer cannot be overwritten.

    Raises :class:`GitRefusedError` when git refuses (the values did not match, a lock is held, the
    object is missing). The caller re-reads the ref to decide between "main moved" and "someone is
    integrating right now" — this function never guesses which.
    """
    checked_branch = _check_branch(branch)
    new = _check_object_id(new_sha, what="the new head")
    old = _check_object_id(expected_old, what="the expected head")
    result = _run(
        ["update-ref", f"refs/heads/{checked_branch}", new, old],
        root=root,
    )
    if result.returncode != 0:
        raise GitRefusedError("git refused the atomic ref update")


def dry_run_reconcile(root: Path, sha: object) -> bool:
    """Would :func:`reconcile_checkout` succeed? ``read-tree -n -u -m <sha>`` — writes nothing.

    ``-n`` is git's dry run: it performs every check (including "this file has local
    modifications") and reports a refusal through the exit code without touching the index or the
    working tree. V05 uses it **before** the ref update, so the common dirty-checkout case fails
    before `main` moves at all rather than after it.
    """
    target = _check_object_id(sha, what="the tree to check out")
    result = _run(["read-tree", "-n", "-u", "-m", target], root=root)
    return result.returncode == 0


def reconcile_checkout(root: Path, sha: object) -> bool:
    """Make the index/working tree of ``root`` match ``sha``; ``False`` when git refused.

    Two-way merge (``-m``) with ``-u`` updates the files that actually differ, and it **refuses**
    when a file it would touch has local modifications or an untracked file sits in the way. The
    caller treats ``False`` as a dirty checkout (``CHECKOUT_DIRTY``) and rolls the ref back: local
    work is never destroyed by an integration.

    Note this does not move ``HEAD`` — the caller only runs it after proving ``HEAD`` is on the same
    branch, so the ref update and the tree are the same commit by construction.
    """
    target = _check_object_id(sha, what="the tree to check out")
    result = _run(["read-tree", "-u", "-m", target], root=root)
    return result.returncode == 0


#: Everything a caller may translate into a 07 §1.3 code (never swallow one of these silently).
BRANCH_ADVANCE_ERRORS: Final[tuple[type[Exception], ...]] = (
    GitUnavailableError,
    GitTimeoutError,
    GitRefusedError,
)


__all__ = [
    "BRANCH_ADVANCE_ERRORS",
    "BRANCH_TIMEOUT_SECONDS",
    "GitRefusedError",
    "advance_branch",
    "checked_out_branch",
    "dry_run_reconcile",
    "is_bare_repository",
    "reconcile_checkout",
]
