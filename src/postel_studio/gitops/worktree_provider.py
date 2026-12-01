"""The M4 worktree provider: acquire / release / reset and dirty/WIP handling (V02, doc 19 §1).

This module is the **only** place that implements the doc-19 lifecycle on top of a real checkout.
It owns three things and nothing else:

1. **The layout.** ``<worktrees_root>/<repo-id>/<bot-token>/``, derived from ids only
   (``storage.paths.bot_path_token`` shape). The root and the derived path are validated before a
   single byte is written: an absolute root, a root that is not a symlink, and a resolved target
   that is exactly ``<resolved root>/<repo-id>/<bot-token>``. Anything else is
   ``PATH_OUTSIDE_ROOT``.
2. **The git state machine.** ``acquire`` (create / adopt / reuse, lease to a run), ``release``
   (clear the lease, keep every uncommitted byte), ``checkpoint`` (local-only ``wip(...)`` commit),
   ``reset`` (explicit, confirmation-gated: checkpoint then hard reset), and the fix-checkout cap.
3. **The DB row contract.** The ``worktrees`` row is written through an injected
   :class:`WorktreeStateStore` — this module does not import ``storage`` (gitops stays free of
   SQLite) and does not edit ``storage/db.py``. The store implements the Protocol and raises
   :class:`WorktreeStateError`; the provider translates that to its typed error.

Design constraints that shaped the code (see ``docs/design/issues/V02-worktrees.md`` §3):

- **Leave the work recoverable.** No path runs ``git reset --hard`` implicitly, none runs
  ``--force``/``clean -x``; ``reset`` checkpoints first and hard-resets back to the pre-checkpoint
  HEAD, and the checkpoint sha is in the audit event. A failure leaves the checkout or the WIP
  commit behind, never a half-deleted directory.
- **Dirty is git's answer, not the row's.** ``state='ready'`` on a row with uncommitted files is
  healed by the next operation; while a lease is held the row stays ``leased`` (D02 couples it to
  ``lease_run_id``) and dirtiness is still derivable from git.
- **Safe failures.** Error messages are fixed strings; git's stderr (localized) never becomes a
  message, and no absolute path, file content or branch text from the user is echoed back.
- **Subprocess discipline.** One private shell: literal argv, ``shell=False``, 30 s timeout,
  ``stdin=DEVNULL``, the shared :func:`postel_studio.gitops.repo.git_env` (which is the single
  source of ``GIT_TERMINAL_PROMPT=0`` / ``GIT_CONFIG_NOSYSTEM=1``), non-zero exit → typed refusal.
  The only executable is ``git``; commit identity/config is pinned with ``-c`` flags so the user's
  ``commit.gpgsign`` cannot break a checkpoint.

Why a new module instead of extending :mod:`postel_studio.gitops.worktrees`: that module is the M3
write surface whose contract explicitly forbids ``--force`` and ``reset --hard`` (S7 D5 / S11 D5).
V02 needs exactly those two capabilities, behind explicit confirmation and audit, so they live in
this new surface rather than relaxing a contract three other slices depend on.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from postel_studio.gitops.repo import (
    GitTimeoutError,
    GitUnavailableError,
    git_env,
    git_executable,
    is_usable_repo,
)
from postel_studio.gitops.worktrees import (
    WORKTREE_TIMEOUT_SECONDS,
    GitRefusedError,
    WorktreeEntry,
    add_worktree,
    branch_exists,
    checkout_branch,
    list_worktrees,
    prune_worktrees,
    remove_worktree,
)

# ---------------------------------------------------------------------------
# Error vocabulary (doc 19 §1 / doc 18 §5 / 07 §1.3)
# ---------------------------------------------------------------------------

#: 07 §1.3 codes this provider may answer with.
INVALID_PARAMS: Final = "INVALID_PARAMS"
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"
BAD_BASE_REF: Final = "BAD_BASE_REF"
PATH_OUTSIDE_ROOT: Final = "PATH_OUTSIDE_ROOT"
WORKTREE_CONFLICT: Final = "WORKTREE_CONFLICT"
ADAPTER_UNAVAILABLE: Final = "ADAPTER_UNAVAILABLE"
INTERNAL: Final = "INTERNAL"
NOT_SUPPORTED: Final = "NOT_SUPPORTED"

#: The 429 in 07 §1.3 ("the Bot already has a task running"). V02 maps "another run holds this
#: Bot's worktree lease" onto it: the lease IS a run, and the frozen doc-19 name (`WORKTREE_BUSY`)
#: cannot be used until D04b registers it in 07 (V02 spec D9/Q2).
BUSY: Final = "BUSY"

#: The five closed states of the v9 ``worktrees.state`` column (doc 18 §3.2). ``released`` is
#: reserved for the abandon/removal flow (V04+); V02 never writes it.
WORKTREE_STATES: Final[tuple[str, ...]] = ("absent", "ready", "dirty", "leased", "released")

# Fixed messages: readable, no user input, no path, no git output (05 §4.2). The code is the
# contract; the text may change without a protocol break.
MSG_INVALID_REPO_ID: Final = "repo id is not a 12-character lowercase hex id"
MSG_INVALID_BOT_TOKEN: Final = "bot token is not a safe path segment"
MSG_INVALID_BOT_ID: Final = "bot id is missing or not a string"
MSG_INVALID_RUN_ID: Final = "run id is missing or not a string"
MSG_INVALID_BRANCH: Final = "branch name is not a safe ref name"
MSG_INVALID_TASK: Final = "task label is not a safe checkpoint label"
MSG_REPO_NOT_USABLE: Final = "the bound repository is no longer a usable git repository"
MSG_BAD_BASE_SHA: Final = "base sha is not a commit of this repository"
MSG_PATH_OUTSIDE: Final = "the worktree path would escape the kernel state root"
MSG_ROOT_NOT_ABSOLUTE: Final = "the worktrees root is not an absolute path"
MSG_BUSY: Final = "another run holds the lease for this Bot"
MSG_TARGET_OCCUPIED: Final = "the target is occupied by something we did not create"
MSG_STALE_RECORD: Final = "the recorded worktree data does not match the id-derived layout"
MSG_LEASE_WITHOUT_CHECKOUT: Final = "the leased worktree has no checkout on disk"
MSG_NO_ROW: Final = "no worktree is recorded for this (repo, bot)"
MSG_NO_CHECKOUT: Final = "the recorded worktree has no checkout on disk"
MSG_CHECKOUT_BROKEN: Final = "git cannot report the status of this checkout"
MSG_CONFIRM_REQUIRED: Final = "reset is destructive and requires explicit confirmation"
MSG_REBRANCH_DIRTY: Final = "the checkout has uncommitted changes and cannot move to another branch"
MSG_GIT_REFUSED: Final = "git refused the worktree operation"
MSG_GIT_UNAVAILABLE: Final = "the git executable is not available"
MSG_GIT_TIMEOUT: Final = "the git command timed out"

# ---------------------------------------------------------------------------
# Shape validation (ids never reach a path or an argv without one of these)
# ---------------------------------------------------------------------------

#: 06 §2.1 repo identity: 12 lowercase hex (also D04a's path derivation).
_REPO_ID_RE: Final = re.compile(r"^[0-9a-f]{12}$")
#: The directory token D04a derives from a Bot id (``bot_path_token``): lowercase, no separator.
_BOT_TOKEN_RE: Final = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
#: A full object id (SHA-1 or SHA-256). Shorter revisions are not accepted: the caller must have
#: resolved the base first, so V02 never feeds an unvalidated ref into git (S5 D2's one-entry rule).
_OBJECT_ID_RE: Final = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
#: Kernel-generated checkpoint label; never user prose.
_TASK_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
#: Run ids are kernel-minted strings; allow the id alphabet and bound the length.
_RUN_ID_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
#: Branch names come from V03's allocator; validate the argv-safe shape here (git's
#: ``check-ref-format`` rules are applied by git itself and a refusal maps to a conflict).
_BRANCH_RE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,254}$")
#: The suffix a fix checkout appends to the workstream branch (doc 19 §1's second checkout).
_FIX_SUFFIX: Final = "-fix-"
#: Git commit identity/config pinned for kernel commits: a user's global identity or signing
#: configuration must not change a checkpoint's result (the M3 module pins identity the same way).
_COMMIT_CONFIG: Final[tuple[str, ...]] = (
    "-c",
    "user.email=kernel@localhost",
    "-c",
    "user.name=postel",
    "-c",
    "commit.gpgsign=false",
)
#: Status/diff commands must not change shape with the user's config (S5 D4's same discipline).
_STATUS_FLAGS: Final[tuple[str, ...]] = ("status", "--porcelain")
_DIFF_FLAGS: Final[tuple[str, ...]] = (
    "diff",
    "--cached",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--unified=3",
)


class WorktreeProviderError(Exception):
    """A typed provider failure: ``code`` is the contract, ``message`` is for humans/logs."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class WorktreeStateError(RuntimeError):
    """Raised by a :class:`WorktreeStateStore` implementation when a write is refused.

    It carries the same stable code vocabulary as :class:`WorktreeProviderError` so the storage
    layer does not need a second exception hierarchy; the provider catches it and re-raises its own
    typed error with the same code.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Typed surface
# ---------------------------------------------------------------------------


#: Alias for the ``list`` method's return annotation: a method named ``list`` shadows the
#: builtin inside the class body, and mypy then rejects ``list[WorktreeRecord]`` there
#: (the same lesson ``api/web`` modules learned with ``WorktreePayloads``).
type WorktreeRecords = list[WorktreeRecord]


@dataclass(frozen=True, slots=True)
class WorktreeRecord:
    """One ``worktrees`` row (doc 18 §3.2), exactly as persisted."""

    worktree_id: str
    repo_id: str
    bot_id: str
    path: str
    branch: str | None
    base_sha: str | None
    state: str
    lease_run_id: str | None
    created_at: float
    updated_at: float


@dataclass(frozen=True, slots=True)
class AcquireRequest:
    """Everything ``acquire`` needs. ``bot_token`` is the D04a id-derived path segment."""

    repo_id: str
    bot_id: str
    bot_token: str
    repo_root: Path
    base_sha: str
    branch: str
    run_id: str | None = None


@dataclass(frozen=True, slots=True)
class AcquireResult:
    record: WorktreeRecord
    reused: bool
    created: bool
    dirty: bool
    wip_commit: str | None = None


@dataclass(frozen=True, slots=True)
class ReleaseResult:
    record: WorktreeRecord | None
    released: bool
    dirty: bool


@dataclass(frozen=True, slots=True)
class CheckpointResult:
    record: WorktreeRecord
    created: bool
    commit: str | None
    files: int
    diff_sha256: str | None


@dataclass(frozen=True, slots=True)
class ResetResult:
    record: WorktreeRecord | None
    reset: bool
    discarded_files: int
    discarded_diff_sha256: str | None
    wip_commit: str | None


@dataclass(frozen=True, slots=True)
class CheckoutEntry:
    """One linked worktree of the bound repo that belongs under this Bot's layout."""

    path: str
    branch: str | None
    head_sha: str | None
    tracked: bool
    name: str


#: Alias for the ``checkouts`` annotation (defined before the ``list`` method shadows ``list``).
type CheckoutEntries = list[CheckoutEntry]


@dataclass(frozen=True, slots=True)
class FixCheckoutResult:
    path: str
    branch: str
    base_sha: str
    index: int


class WorktreeStateStore(Protocol):
    """The persistence contract the provider needs; implemented by ``storage/worktree_store.py``.

    Implementations raise :class:`WorktreeStateError` for refused writes. The provider only uses
    these seven methods, so the storage layer is replaceable, but the real tests use the real
    SQLite store.
    """

    def get(self, repo_id: str, bot_id: str) -> WorktreeRecord | None: ...

    def list_for_repo(self, repo_id: str) -> list[WorktreeRecord]: ...

    def leased_for_bot(self, bot_id: str) -> WorktreeRecord | None: ...

    def insert(
        self,
        *,
        repo_id: str,
        bot_id: str,
        path: str,
        branch: str,
        base_sha: str,
        state: str,
        lease_run_id: str | None,
        now: float,
    ) -> WorktreeRecord: ...

    def claim(self, repo_id: str, bot_id: str, *, run_id: str, now: float) -> WorktreeRecord: ...

    def release(self, repo_id: str, bot_id: str, *, state: str, now: float) -> WorktreeRecord: ...

    def set_state(self, repo_id: str, bot_id: str, *, state: str, now: float) -> WorktreeRecord: ...

    def retarget(
        self,
        repo_id: str,
        bot_id: str,
        *,
        branch: str,
        base_sha: str,
        state: str,
        now: float,
    ) -> WorktreeRecord: ...


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _chmod_dir(path: Path) -> None:
    """Tighten a directory we create to ``0700`` (POSIX only; the umask would make it looser)."""
    if os.name == "posix":
        path.chmod(0o700)


def _sha256_text(text: str) -> str:
    """sha256 of a diff. The digest is what the audit record keeps (never the diff itself)."""
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _entry_for(entries: Sequence[WorktreeEntry], target: Path) -> WorktreeEntry | None:
    """The ``git worktree list`` record whose path is ``target`` (resolved comparison)."""
    resolved = target.resolve()
    for entry in entries:
        if Path(entry.path).resolve() == resolved:
            return entry
    return None


def _branch_checked_out_elsewhere(
    entries: Sequence[WorktreeEntry], branch: str, target: Path
) -> bool:
    """True when ``branch`` is checked out in a *different* worktree (git will refuse ``add``)."""
    resolved = target.resolve()
    return any(
        entry.branch == branch and Path(entry.path).resolve() != resolved for entry in entries
    )


def _is_empty_dir(path: Path) -> bool:
    """An existing but empty directory: git accepts creating a worktree into it (S7 measured)."""
    return path.is_dir() and not any(path.iterdir())


def _default_clock() -> float:
    return time.time()


class WorktreeProvider:
    """The doc-19 lifecycle over a real checkout and the ``worktrees`` row.

    ``store`` and ``emit`` are injected (gitops has no SQLite/event-bus dependency); ``clock`` is
    injectable so tests can pin ``created_at``/``updated_at``. ``worktrees_root`` is the
    ``<state root>/worktrees`` directory; the provider creates it (and ``<root>/<repo-id>``) with
    ``0700`` when the first checkout for a repo is created.
    """

    def __init__(
        self,
        store: WorktreeStateStore,
        *,
        worktrees_root: Path,
        clock: Callable[[], float] | None = None,
        emit: Callable[[str, Mapping[str, object]], None] | None = None,
    ) -> None:
        self._store = store
        self._worktrees_root = worktrees_root
        self._clock = clock if clock is not None else _default_clock
        self._emit_sink = emit

    # -- layout ------------------------------------------------------------
    @property
    def worktrees_root(self) -> Path:
        """The configured root (as given; not resolved)."""
        return self._worktrees_root

    def layout_path(self, repo_id: object, bot_token: object) -> Path:
        """``<root>/<repo_id>/<bot_token>``, validated and symlink-safe. Never creates anything."""
        root = self._canonical_root()
        return self._layout_under(root, repo_id, bot_token)

    def _canonical_root(self) -> Path:
        """Validate the configured root and return its canonical (resolved) form."""
        root = self._worktrees_root
        if not isinstance(root, Path) or not root.is_absolute():
            raise WorktreeProviderError(PATH_OUTSIDE_ROOT, MSG_ROOT_NOT_ABSOLUTE)
        if root.exists() and (root.is_symlink() or not root.is_dir()):
            raise WorktreeProviderError(PATH_OUTSIDE_ROOT, MSG_PATH_OUTSIDE)
        return root.resolve()

    def _layout_under(self, root: Path, repo_id: object, bot_token: object) -> Path:
        if not isinstance(repo_id, str) or not _REPO_ID_RE.fullmatch(repo_id):
            raise WorktreeProviderError(INVALID_PARAMS, MSG_INVALID_REPO_ID)
        if not isinstance(bot_token, str) or not _BOT_TOKEN_RE.fullmatch(bot_token):
            raise WorktreeProviderError(INVALID_PARAMS, MSG_INVALID_BOT_TOKEN)
        target = root / repo_id / bot_token
        resolved = target.resolve()
        if resolved != root / repo_id / bot_token or not resolved.is_relative_to(root):
            raise WorktreeProviderError(PATH_OUTSIDE_ROOT, MSG_PATH_OUTSIDE)
        return target

    def _ensure_layout(self, repo_id: str) -> None:
        """Create ``<root>`` and ``<root>/<repo_id>`` with ``0700``; nothing else is touched."""
        root = self._canonical_root()
        for path in (root, root / repo_id):
            path.mkdir(parents=True, exist_ok=True)
            _chmod_dir(path)

    def _drop_empty_dir(self, path: Path) -> None:
        """Remove an empty directory **only** when this call created it; never touch content."""
        try:
            if _is_empty_dir(path):
                path.rmdir()
        except OSError:  # pragma: no cover - the original failure is what gets raised
            pass

    def _rollback_created_checkout(self, repo_root: Path, path: Path) -> None:
        """Remove a checkout this call created after the row insert was refused.

        Only the "we just ran ``git worktree add`` and the DB rejected the row" path uses this; a
        checkout that existed before the call is never removed (it may hold the user's work).
        """
        try:
            remove_worktree(repo_root, path)
        except (GitRefusedError, GitUnavailableError, GitTimeoutError):
            self._drop_empty_dir(path)

    def _recorded_path(self, record: WorktreeRecord) -> Path:
        """The layout path for a stored row, refusing a row whose path has drifted."""
        recorded = Path(record.path)
        try:
            expected = self.layout_path(record.repo_id, recorded.name)
        except WorktreeProviderError as exc:
            raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_STALE_RECORD) from exc
        if expected.resolve() != recorded.resolve():
            raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_STALE_RECORD)
        return expected

    # -- git shell ---------------------------------------------------------
    @contextmanager
    def _translated_git_errors(self) -> Iterator[None]:
        """Translate the gitops exception family into typed provider failures."""
        try:
            yield
        except GitUnavailableError as exc:
            raise WorktreeProviderError(ADAPTER_UNAVAILABLE, MSG_GIT_UNAVAILABLE) from exc
        except GitTimeoutError as exc:
            raise WorktreeProviderError(INTERNAL, MSG_GIT_TIMEOUT) from exc
        except GitRefusedError as exc:
            raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_GIT_REFUSED) from exc

    def _run(self, argv: Sequence[str], *, root: Path) -> str:
        """Run one literal-argv git command in ``root``; non-zero exit raises ``GitRefusedError``.

        ``root`` is always a kernel-computed path (the bound repo root or a checkout under the
        state root). The command is a list, ``shell=False`` is explicit, the timeout is the M3
        write timeout, and the environment is the shared hardened one. Non-zero exit never carries
        git's stderr into the exception (localized text + possible user paths, 05 §4.2).
        """
        command = [git_executable(), "-C", str(root), *argv]
        try:
            result = subprocess.run(
                command,
                shell=False,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=WORKTREE_TIMEOUT_SECONDS,
                env=git_env(),
                stdin=subprocess.DEVNULL,
                check=False,
            )
        except FileNotFoundError as exc:
            raise GitUnavailableError(MSG_GIT_UNAVAILABLE) from exc
        except subprocess.TimeoutExpired as exc:
            raise GitTimeoutError(MSG_GIT_TIMEOUT) from exc
        except OSError as exc:
            raise GitUnavailableError(MSG_GIT_UNAVAILABLE) from exc
        if result.returncode != 0:
            raise GitRefusedError(f"git {argv[0]} exited {result.returncode}")
        return result.stdout

    def _status_lines(self, checkout: Path) -> list[str]:
        """``git status --porcelain`` lines: the fact source for "dirty" (never parse stderr)."""
        try:
            output = self._run(_STATUS_FLAGS, root=checkout)
        except GitRefusedError as exc:
            raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_CHECKOUT_BROKEN) from exc
        return [line for line in output.splitlines() if line.strip()]

    def _checkout_state(self, checkout: Path) -> str:
        """``dirty`` when git reports anything in the working tree, else ``ready``."""
        return "dirty" if self._status_lines(checkout) else "ready"

    def _stage_and_hash(self, checkout: Path) -> str:
        """Stage everything (``add -A``) and return sha256 of the staged diff (no file contents)."""
        self._run(["add", "-A"], root=checkout)
        return _sha256_text(self._run(_DIFF_FLAGS, root=checkout))

    def _head(self, checkout: Path) -> str:
        return self._run(["rev-parse", "HEAD"], root=checkout).strip()

    def _commit_checkpoint(self, checkout: Path, message: str) -> str:
        """Commit the staged tree with the pinned kernel identity; return the new HEAD."""
        self._run([*_COMMIT_CONFIG, "commit", "-m", message], root=checkout)
        return self._head(checkout)

    def _entries(self, repo_root: Path) -> list[WorktreeEntry]:
        return list_worktrees(repo_root)

    def _require_usable_repo(self, repo_root: object) -> Path:
        if not isinstance(repo_root, Path) or not is_usable_repo(repo_root):
            raise WorktreeProviderError(REPO_NOT_BOUND, MSG_REPO_NOT_USABLE)
        return repo_root

    def _validated_base_sha(self, base_sha: object) -> str:
        """Shape-only check for a base we cannot ask git about (no checkout on disk)."""
        if not isinstance(base_sha, str) or not _OBJECT_ID_RE.fullmatch(base_sha):
            raise WorktreeProviderError(BAD_BASE_REF, MSG_BAD_BASE_SHA)
        return base_sha

    def _verify_base_sha(self, repo_root: Path, base_sha: object) -> str:
        if not isinstance(base_sha, str) or not _OBJECT_ID_RE.fullmatch(base_sha):
            raise WorktreeProviderError(BAD_BASE_REF, MSG_BAD_BASE_SHA)
        try:
            self._run(["cat-file", "-e", f"{base_sha}^{{commit}}"], root=repo_root)
        except GitRefusedError as exc:
            raise WorktreeProviderError(BAD_BASE_REF, MSG_BAD_BASE_SHA) from exc
        return base_sha

    def _validated_repo_id(self, repo_id: object) -> str:
        if not isinstance(repo_id, str) or not _REPO_ID_RE.fullmatch(repo_id):
            raise WorktreeProviderError(INVALID_PARAMS, MSG_INVALID_REPO_ID)
        return repo_id

    def _validate_identity(self, repo_id: object, bot_id: object) -> tuple[str, str]:
        checked_repo = self._validated_repo_id(repo_id)
        if not isinstance(bot_id, str) or not bot_id:
            raise WorktreeProviderError(INVALID_PARAMS, MSG_INVALID_BOT_ID)
        return checked_repo, bot_id

    def _validate_token(self, repo_id: object, bot_token: object) -> tuple[str, str]:
        checked_repo = self._validated_repo_id(repo_id)
        if not isinstance(bot_token, str) or not _BOT_TOKEN_RE.fullmatch(bot_token):
            raise WorktreeProviderError(INVALID_PARAMS, MSG_INVALID_BOT_TOKEN)
        return checked_repo, bot_token

    def _validate_branch(self, branch: object) -> str:
        if (
            not isinstance(branch, str)
            or not _BRANCH_RE.fullmatch(branch)
            or ".." in branch
            or "//" in branch
            or branch.endswith("/")
            or branch.endswith(".")
            or "@{" in branch
        ):
            raise WorktreeProviderError(INVALID_PARAMS, MSG_INVALID_BRANCH)
        return branch

    def _validate_task(self, task: object) -> str:
        if not isinstance(task, str) or not _TASK_RE.fullmatch(task):
            raise WorktreeProviderError(INVALID_PARAMS, MSG_INVALID_TASK)
        return task

    def _validate_run_id(self, run_id: object) -> str:
        if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
            raise WorktreeProviderError(INVALID_PARAMS, MSG_INVALID_RUN_ID)
        return run_id

    def _emit(self, event: str, payload: Mapping[str, object]) -> None:
        """Emit one doc-19 §7 event to the injected sink (never a path, never file content)."""
        if self._emit_sink is not None:
            self._emit_sink(event, payload)

    # -- reads -------------------------------------------------------------
    def get(self, repo_id: object, bot_id: object) -> WorktreeRecord | None:
        """The row for ``(repo, bot)``, or ``None``. No git call, no write."""
        checked_repo, checked_bot = self._validate_identity(repo_id, bot_id)
        return self._store.get(checked_repo, checked_bot)

    def list(self, repo_id: object) -> WorktreeRecords:
        """All rows of one repo, ordered by bot id (stable output)."""
        return self._store.list_for_repo(self._validated_repo_id(repo_id))

    def checkouts(
        self, *, repo_id: object, bot_token: object, repo_root: object
    ) -> CheckoutEntries:
        """The main checkout plus any fix checkouts of this Bot's layout, read from git.

        A fix checkout has no ``worktrees`` row (v9's ``UNIQUE(repo_id, bot_id)`` cannot represent
        it, V02 spec D8/Q1); it is still a real linked worktree of the repo and the Workspace panel
        must show it. Paths we do not own are not listed.
        """
        checked_repo, checked_token = self._validate_token(repo_id, bot_token)
        if not isinstance(repo_root, Path):
            raise WorktreeProviderError(REPO_NOT_BOUND, MSG_REPO_NOT_USABLE)
        repo = self._require_usable_repo(repo_root)
        root = self._canonical_root()
        with self._translated_git_errors():
            entries = self._entries(repo)
        repo_dir = root / checked_repo
        main = self._layout_under(root, checked_repo, checked_token)
        prefix = f"{checked_token}-fix-"
        found: list[CheckoutEntry] = []
        for entry in entries:
            path = Path(entry.path)
            if not path.resolve().is_relative_to(repo_dir.resolve()):
                continue
            name = path.name
            is_fix = name.startswith(prefix) and name[len(prefix) :].isdigit()
            if name != checked_token and not is_fix:
                continue
            found.append(
                CheckoutEntry(
                    path=entry.path,
                    branch=entry.branch,
                    head_sha=entry.head_sha,
                    tracked=path.resolve() == main.resolve(),
                    name=name,
                )
            )
        found.sort(key=lambda item: (not item.tracked, item.name))
        return found

    # -- acquire -----------------------------------------------------------
    def acquire(self, request: AcquireRequest) -> AcquireResult:
        """Create, adopt or reuse the Bot's checkout, then lease it to ``run_id`` when given.

        The doc-19 lifecycle plus the crash-window rules of V02 spec D11: a checkout that exists in
        git but has no row is adopted (read branch/HEAD from git), a row whose checkout was removed
        is recreated, an occupied directory is a conflict and is never deleted, and a second run is
        ``BUSY`` with nothing written anywhere.
        """
        repo_id, bot_id = self._validate_identity(request.repo_id, request.bot_id)
        _, token = self._validate_token(repo_id, request.bot_token)
        branch = self._validate_branch(request.branch)
        if request.run_id is not None:
            self._validate_run_id(request.run_id)
        repo_root = self._require_usable_repo(request.repo_root)
        base_sha = self._verify_base_sha(repo_root, request.base_sha)
        path = self.layout_path(repo_id, token)
        now = self._clock()
        with self._translated_git_errors():
            record = self._store.get(repo_id, bot_id)
            if record is not None:
                return self._acquire_existing(
                    record, request, repo_id, bot_id, branch, base_sha, repo_root, path, now
                )
            other_lease = self._store.leased_for_bot(bot_id)
            if other_lease is not None:
                raise WorktreeProviderError(BUSY, MSG_BUSY)
            self._ensure_layout(repo_id)
            entries = self._entries(repo_root)
            entry = _entry_for(entries, path)
            if entry is not None and (entry.prunable or not path.is_dir()):
                prune_worktrees(repo_root)
                entries = self._entries(repo_root)
                entry = _entry_for(entries, path)
            if entry is not None and path.is_dir():
                return self._adopt(
                    entry, request, repo_id, bot_id, branch, path, now, created_by_us=False
                )
            if path.exists() and not _is_empty_dir(path):
                raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_TARGET_OCCUPIED)
            try:
                self._add_checkout(repo_root, entries, path, branch, base_sha)
            except WorktreeProviderError:
                self._drop_empty_dir(path)
                raise
            return self._adopt(
                _entry_for(self._entries(repo_root), path),
                request,
                repo_id,
                bot_id,
                branch,
                path,
                now,
                created_by_us=True,
            )

    def _acquire_existing(
        self,
        record: WorktreeRecord,
        request: AcquireRequest,
        repo_id: str,
        bot_id: str,
        branch: str,
        base_sha: str,
        repo_root: Path,
        path: Path,
        now: float,
    ) -> AcquireResult:
        """The row-exists half of ``acquire`` (reuse / re-lease / recreate)."""
        recorded = self._recorded_path(record)
        if recorded.resolve() != path.resolve():
            raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_STALE_RECORD)
        if record.branch is not None and record.branch != branch:
            raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_STALE_RECORD)
        entries = self._entries(repo_root)
        entry = _entry_for(entries, path)
        if record.state == "leased":
            # A live lease owns the checkout: another run never touches it (doc 19 §1).
            if request.run_id is None or request.run_id != record.lease_run_id:
                raise WorktreeProviderError(BUSY, MSG_BUSY)
            if entry is None or not path.is_dir():
                raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_LEASE_WITHOUT_CHECKOUT)
            dirty = bool(self._status_lines(path))
            self._emit_acquired(
                record, reused=True, created=False, dirty=dirty, run_id=request.run_id
            )
            return AcquireResult(record=record, reused=True, created=False, dirty=dirty)
        if request.run_id is not None:
            other = self._store.leased_for_bot(bot_id)
            if other is not None and other.worktree_id != record.worktree_id:
                raise WorktreeProviderError(BUSY, MSG_BUSY)
        if entry is not None and entry.prunable:
            prune_worktrees(repo_root)
            entries = self._entries(repo_root)
            entry = None
        created = False
        if entry is None:
            if path.exists() and not _is_empty_dir(path):
                raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_TARGET_OCCUPIED)
            self._add_checkout(repo_root, entries, path, branch, base_sha)
            created = True
        elif not path.is_dir():
            raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_CHECKOUT_BROKEN)
        dirty = bool(self._status_lines(path))
        if request.run_id is not None:
            record = self._store.claim(repo_id, bot_id, run_id=request.run_id, now=now)
        else:
            record = self._store.set_state(
                repo_id, bot_id, state=("dirty" if dirty else "ready"), now=now
            )
        self._emit_acquired(
            record, reused=not created, created=created, dirty=dirty, run_id=request.run_id
        )
        return AcquireResult(record=record, reused=not created, created=created, dirty=dirty)

    def _adopt(
        self,
        entry: WorktreeEntry | None,
        request: AcquireRequest,
        repo_id: str,
        bot_id: str,
        branch: str,
        path: Path,
        now: float,
        *,
        created_by_us: bool,
    ) -> AcquireResult:
        """Insert the row for a checkout already on disk (fresh create or crash adoption)."""
        if entry is None or entry.branch is None or entry.branch != branch:
            # Detached HEAD or another branch: not the checkout the allocator asked for. Never
            # delete it (it may hold uncommitted work); refuse and let a human decide.
            raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_STALE_RECORD)
        dirty = bool(self._status_lines(path))
        state = "leased" if request.run_id is not None else ("dirty" if dirty else "ready")
        try:
            record = self._store.insert(
                repo_id=repo_id,
                bot_id=bot_id,
                path=str(path),
                branch=branch,
                base_sha=entry.head_sha or request.base_sha,
                state=state,
                lease_run_id=request.run_id,
                now=now,
            )
        except WorktreeStateError as exc:
            if created_by_us:  # only a clean checkout this call created is rolled back
                self._rollback_created_checkout(request.repo_root, path)
            raise WorktreeProviderError(exc.code, exc.message) from exc
        self._emit_acquired(
            record, reused=False, created=created_by_us, dirty=dirty, run_id=request.run_id
        )
        return AcquireResult(record=record, reused=False, created=created_by_us, dirty=dirty)

    def _emit_acquired(
        self,
        record: WorktreeRecord,
        *,
        reused: bool,
        created: bool,
        dirty: bool,
        run_id: str | None,
    ) -> None:
        self._emit(
            "workspace.acquired",
            {
                "worktreeId": record.worktree_id,
                "repoId": record.repo_id,
                "botId": record.bot_id,
                "branch": record.branch,
                "state": record.state,
                "runId": run_id,
                "reused": reused,
                "created": created,
                "dirty": dirty,
            },
        )
        if dirty:
            self._emit(
                "workspace.dirty",
                {
                    "worktreeId": record.worktree_id,
                    "repoId": record.repo_id,
                    "botId": record.bot_id,
                },
            )

    def _add_checkout(
        self,
        repo_root: Path,
        entries: Sequence[WorktreeEntry],
        path: Path,
        branch: str,
        base_sha: str,
    ) -> None:
        """Create the linked worktree, refusing a branch another worktree already owns."""
        if _branch_checked_out_elsewhere(entries, branch, path):
            raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_TARGET_OCCUPIED)
        try:
            add_worktree(
                repo_root,
                path,
                branch=branch,
                start_point=base_sha,
                create_branch=not branch_exists(repo_root, branch),
            )
        except GitRefusedError as exc:
            raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_GIT_REFUSED) from exc

    # -- release -----------------------------------------------------------
    def release(self, repo_id: object, bot_id: object) -> ReleaseResult:
        """Clear the lease, leave the directory and every uncommitted byte in place.

        Makes **no git write**; it only reads ``git status --porcelain`` to write the truthful
        ``ready``/``dirty`` state (or ``absent`` when the directory is gone). Releasing a missing
        row is an idempotent no-op and never creates one.
        """
        checked_repo, checked_bot = self._validate_identity(repo_id, bot_id)
        now = self._clock()
        with self._translated_git_errors():
            record = self._store.get(checked_repo, checked_bot)
            if record is None:
                return ReleaseResult(record=None, released=False, dirty=False)
            path = self._recorded_path(record)
            if path.is_dir():
                state = self._checkout_state(path)
                dirty = state == "dirty"
            else:
                dirty = False
                state = "absent"
            updated = self._store.release(checked_repo, checked_bot, state=state, now=now)
        self._emit(
            "workspace.released",
            {
                "worktreeId": updated.worktree_id,
                "repoId": updated.repo_id,
                "botId": updated.bot_id,
                "branch": updated.branch,
                "state": updated.state,
                "dirty": dirty,
            },
        )
        return ReleaseResult(record=updated, released=True, dirty=dirty)

    # -- checkpoint --------------------------------------------------------
    def checkpoint(
        self, repo_id: object, bot_id: object, *, task: object, run_id: object = None
    ) -> CheckpointResult:
        """Commit the working tree as a local-only ``wip(<task>): checkpoint`` commit."""
        checked_repo, checked_bot = self._validate_identity(repo_id, bot_id)
        label = self._validate_task(task)
        now = self._clock()
        with self._translated_git_errors():
            record = self._store.get(checked_repo, checked_bot)
            if record is None:
                raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_NO_ROW)
            if record.state == "leased" and run_id != record.lease_run_id:
                raise WorktreeProviderError(BUSY, MSG_BUSY)
            path = self._recorded_path(record)
            if not path.is_dir():
                raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_NO_CHECKOUT)
            lines = self._status_lines(path)
            if not lines:
                return CheckpointResult(
                    record=record, created=False, commit=None, files=0, diff_sha256=None
                )
            diff_sha = self._stage_and_hash(path)
            commit = self._commit_checkpoint(path, f"wip({label}): checkpoint")
            if record.state != "leased":
                record = self._store.set_state(checked_repo, checked_bot, state="ready", now=now)
        return CheckpointResult(
            record=record, created=True, commit=commit, files=len(lines), diff_sha256=diff_sha
        )

    # -- reset -------------------------------------------------------------
    def reset(
        self,
        repo_id: object,
        bot_id: object,
        *,
        confirm: bool,
        task: object = "reset",
    ) -> ResetResult:
        """The one destructive path: checkpoint, then hard-reset the Bot's own checkout.

        ``confirm`` is mandatory (``WORKTREE_CONFLICT`` for a dirty checkout without it,
        ``INVALID_PARAMS`` for a clean one). A leased worktree cannot be reset. The discarded diff
        sha256, the WIP commit sha and the file count go to the injected audit/event sink; the hard
        reset exists nowhere else in this module.
        """
        checked_repo, checked_bot = self._validate_identity(repo_id, bot_id)
        label = self._validate_task(task)
        now = self._clock()
        with self._translated_git_errors():
            record = self._store.get(checked_repo, checked_bot)
            if record is None:
                return ResetResult(
                    record=None,
                    reset=False,
                    discarded_files=0,
                    discarded_diff_sha256=None,
                    wip_commit=None,
                )
            if record.state == "leased":
                raise WorktreeProviderError(BUSY, MSG_BUSY)
            path = self._recorded_path(record)
            if not path.is_dir():
                if record.state != "absent":
                    record = self._store.set_state(
                        checked_repo, checked_bot, state="absent", now=now
                    )
                return ResetResult(
                    record=record,
                    reset=False,
                    discarded_files=0,
                    discarded_diff_sha256=None,
                    wip_commit=None,
                )
            lines = self._status_lines(path)
            if not confirm:
                if lines:
                    raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_CONFIRM_REQUIRED)
                raise WorktreeProviderError(INVALID_PARAMS, MSG_CONFIRM_REQUIRED)
            pre_head = self._head(path)
            files = 0
            diff_sha: str | None = None
            wip_commit: str | None = None
            if lines:
                files = len(lines)
                diff_sha = self._stage_and_hash(path)
                wip_commit = self._commit_checkpoint(path, f"wip({label}): checkpoint")
                # The hard reset is allowed here only, after the checkpoint: the content is
                # recoverable by the audited WIP sha, and the working tree is clean again.
                self._run(["reset", "--hard", pre_head], root=path)
            record = self._store.set_state(checked_repo, checked_bot, state="ready", now=now)
        self._emit(
            "workspace.reset",
            {
                "worktreeId": record.worktree_id,
                "repoId": record.repo_id,
                "botId": record.bot_id,
                "branch": record.branch,
                "headSha": pre_head,
                "discardedFiles": files,
                "discardedDiffSha256": diff_sha,
                "wipCommit": wip_commit,
            },
        )
        return ResetResult(
            record=record,
            reset=True,
            discarded_files=files,
            discarded_diff_sha256=diff_sha,
            wip_commit=wip_commit,
        )

    # -- the workstream hand-off (V07 D6) -----------------------------------
    def rebranch(
        self, repo_id: object, bot_id: object, *, branch: object, base_sha: object
    ) -> WorktreeRecord:
        """Move this Bot's existing checkout onto another workstream's branch, at that base.

        A Bot has **one** row (v9's ``UNIQUE(repo_id, bot_id)``) but works through several
        workstreams over time: after an integration the merged workstream leaves the row pointing at
        a branch nobody can submit to any more, so the next acquisition hands the same checkout to
        the next workstream instead of refusing forever. The rules are the ones a checkout with
        somebody's work in it deserves:

        * a leased row is ``BUSY`` (the run owns it — never move a tree under a live run);
        * a dirty tree is ``WORKTREE_CONFLICT`` and stays exactly where it is (no stash, no reset);
        * a row whose checkout is gone is just bookkeeping: it follows the workstream (``absent``)
        * a row already on ``branch`` is returned unchanged (idempotent);
        * the base must be a commit of this repository, and the row records it.

        The one git command is :func:`gitops.worktrees.checkout_branch`; nothing here resets, forces
        or deletes. V07 spec §2 D6 records why the alternative (refuse and make the user remove the
        workspace) was rejected.
        """
        checked_repo, checked_bot = self._validate_identity(repo_id, bot_id)
        target_branch = self._validate_branch(branch)
        now = self._clock()
        with self._translated_git_errors():
            record = self._store.get(checked_repo, checked_bot)
            if record is None:
                raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_NO_ROW)
            if record.state == "leased":
                raise WorktreeProviderError(BUSY, MSG_BUSY)
            path = self._recorded_path(record)
            if record.branch == target_branch:
                return record
            if not path.is_dir():
                # Nothing on disk to move: the row is bookkeeping, so it just follows the
                # workstream and the next `acquire` recreates the checkout on the new branch.
                return self._store.retarget(
                    checked_repo,
                    checked_bot,
                    branch=target_branch,
                    base_sha=self._validated_base_sha(base_sha),
                    state="absent",
                    now=now,
                )
            base = self._verify_base_sha(path, base_sha)
            if self._status_lines(path):
                raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_REBRANCH_DIRTY)
            try:
                checkout_branch(path, target_branch, start_point=base)
            except GitRefusedError as exc:
                raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_GIT_REFUSED) from exc
            state = self._checkout_state(path)
            updated = self._store.retarget(
                checked_repo,
                checked_bot,
                branch=target_branch,
                base_sha=base,
                state=state,
                now=now,
            )
        return updated

    # -- fix checkouts -----------------------------------------------------
    def acquire_fix_checkout(
        self,
        *,
        repo_id: object,
        bot_token: object,
        repo_root: object,
        workstream_branch: object,
        base_sha: object,
    ) -> FixCheckoutResult:
        """Create the workstream's one fix checkout; a second one is ``WORKTREE_CONFLICT``.

        Doc 19 §1 allows at most two checkouts per workstream (the main worktree + one fix
        checkout). v9 cannot store the second one (``UNIQUE(repo_id, bot_id)``), so the count is
        derived from the git registry (V02 spec D8). The main checkout must already exist.
        """
        checked_repo, checked_token = self._validate_token(repo_id, bot_token)
        branch = self._validate_branch(workstream_branch)
        if not isinstance(repo_root, Path):
            raise WorktreeProviderError(REPO_NOT_BOUND, MSG_REPO_NOT_USABLE)
        repo = self._require_usable_repo(repo_root)
        base = self._verify_base_sha(repo, base_sha)
        root = self._canonical_root()
        main_path = self._layout_under(root, checked_repo, checked_token)
        with self._translated_git_errors():
            entries = self._entries(repo)
            main = _entry_for(entries, main_path)
            if main is None or not main_path.is_dir():
                raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_NO_CHECKOUT)
            prefix = f"{branch}{_FIX_SUFFIX}"
            existing = [entry for entry in entries if (entry.branch or "").startswith(prefix)]
            if len(existing) >= 1:
                raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_TARGET_OCCUPIED)
            index = len(existing) + 1
            fix_branch = f"{prefix}{index}"
            self._validate_branch(fix_branch)
            fix_path = self._layout_under(root, checked_repo, f"{checked_token}-fix-{index}")
            self._ensure_layout(checked_repo)
            if fix_path.exists():
                raise WorktreeProviderError(WORKTREE_CONFLICT, MSG_TARGET_OCCUPIED)
            self._add_checkout(repo, entries, fix_path, fix_branch, base)
        return FixCheckoutResult(path=str(fix_path), branch=fix_branch, base_sha=base, index=index)


__all__ = [
    "ADAPTER_UNAVAILABLE",
    "BAD_BASE_REF",
    "BUSY",
    "INTERNAL",
    "INVALID_PARAMS",
    "MSG_BUSY",
    "MSG_CONFIRM_REQUIRED",
    "NOT_SUPPORTED",
    "PATH_OUTSIDE_ROOT",
    "REPO_NOT_BOUND",
    "WORKTREE_CONFLICT",
    "WORKTREE_STATES",
    "AcquireRequest",
    "AcquireResult",
    "CheckoutEntry",
    "CheckpointResult",
    "FixCheckoutResult",
    "ReleaseResult",
    "ResetResult",
    "WorktreeProvider",
    "WorktreeProviderError",
    "WorktreeRecord",
    "WorktreeStateError",
    "WorktreeStateStore",
]
