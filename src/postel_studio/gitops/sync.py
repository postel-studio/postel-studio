"""V06 · the network git surface: `ls-remote` probe, `fetch`, `push` — and **no force, ever**.

This is the only module in the kernel that runs a git subcommand which can reach a network
(`git ls-remote` / `git fetch` / `git push`). Everything about it is deliberately narrow, because
it is the first place where a kernel-initiated action can *change something outside the machine*:

1. **Literal argv, `shell=False`, a timeout, the shared hardened environment.** The command is
   ``[git, -C <root>, *args]`` — a list of strings, never a shell line, never an f-string. The
   environment comes from :func:`postel_studio.gitops.repo.git_env` (the single source of
   `GIT_TERMINAL_PROMPT=0` / `GIT_CONFIG_NOSYSTEM=1`), so a missing credential can never turn into
   a hung prompt.
2. **No credential helper can answer for us.** Every command carries ``-c credential.helper=``:
   without it a stored helper (or an `askpass` wrapper) could authenticate *us* with a credential
   the vault never saw — a second token path, which doc 17 §8 and V06 D6 forbid. The only accepted
   credential is an HTTP header passed by the caller as **child-environment additions**
   (``GIT_CONFIG_COUNT`` / ``GIT_CONFIG_KEY_n`` / ``GIT_CONFIG_VALUE_n``), which git applies to the
   HTTP transport without ever putting the token in argv, in a file, or in a process title
   (measured: `ps` shows the argv; env is per-process).
3. **There is no force flag — not as a default, not as an option, not as an escape hatch.**
   :data:`PUSH_FLAGS` is a frozen tuple with no force token, the refspec builder never emits a `+`
   prefix, and :func:`push_argv` is the **only** place a push command is assembled. A test asserts
   the assembled argv contains none of :data:`FORBIDDEN_PUSH_TOKENS`; a second test asserts the
   module's source contains no force token at all. Git's own non-fast-forward refusal
   (``[rejected] (fetch first)``) is therefore the second lock behind the service's divergence
   check — not the first.
4. **Parsing is field-based, never prose-based.** `--porcelain` push output is
   ``<flag>\\t<refspec>\\t<summary>``; `--symref` is ``ref: <ref>\\tHEAD`` plus ``<sha>\\t<ref>``.
   Both are split on tabs and prefixes. Git's human text is localized (measured in zh_CN: the same
   rejection prints a different sentence), so matching words would silently break outside English.

What this module does **not** do: classify failures. "Rejected" and "unreachable" are different
things, and only the service knows which of them a credential problem is (it asks the injected
auth source). This layer reports the facts: did the child run, did it exit zero, what did it print.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from postel_studio.domain.sync import HEADS_PREFIX, TRACKING_PREFIX
from postel_studio.gitops.repo import (
    GitTimeoutError,
    GitUnavailableError,
    git_env,
    git_executable,
    run_git,
)

#: Network operations wait longer than a local read (5 s is the read-side budget, S3 D5) and
#: shorter than a checkout (30 s, V02). A fetch of two refs on a healthy remote is ≈100 ms; a hung
#: connection that has not timed out yet is what this bound exists for.
SYNC_TIMEOUT_SECONDS: Final = 30.0

#: Fetch only what this slice reasons about. `--no-tags` keeps an unrelated tag flood out of the
#: object graph; `--no-recurse-submodules` keeps a submodule URL (a second network target we did
#: not authorize) out of the fetch.
FETCH_FLAGS: Final[tuple[str, ...]] = ("--no-tags", "--no-recurse-submodules")

#: Push flags: `--porcelain` (machine-readable one-line-per-ref), no tag following, no submodules.
#: There is deliberately **no** `--force`, `--force-with-lease`, `--mirror`, `--delete` or
#: `--prune`: the absence is the contract (V06 D3), and it is asserted twice in the tests.
PUSH_FLAGS: Final[tuple[str, ...]] = ("--porcelain", "--no-follow-tags", "--no-recurse-submodules")

#: Tokens that must never appear in a push argv. `+` is listed because a `+refspec` is the
#: refspec-level force (it means "allow non-fast-forward").
FORBIDDEN_PUSH_TOKENS: Final[frozenset[str]] = frozenset(
    {"--force", "-f", "--force-with-lease", "--mirror", "--delete", "--prune", "+"}
)

#: Environment keys the credential transport may add. Anything else is refused: an injected
#: `GIT_DIR` / `GIT_ASKPASS` / `GIT_SSH_COMMAND` from a credential source would silently change
#: *which* repository or helper the command uses (the class of bug behind 06 T25).
_CREDENTIAL_ENV_KEYS: Final = re.compile(r"^GIT_CONFIG_(?:COUNT|KEY_\d+|VALUE_\d+)$")

#: Neutralise every credential helper for our own commands (see the module docstring, point 2).
_NO_HELPER: Final[tuple[str, ...]] = ("-c", "credential.helper=")

#: A branch name this module will put into an argv. Strict on purpose: the value comes from the
#: `workstreams` row, and the last assertion before a ref reaches git must not be "it looked fine".
_BRANCH_SAFE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,254}$")
_OBJECT_ID: Final = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


class SyncCommandError(RuntimeError):
    """The child git command could not be built from the given arguments (a code defect).

    Never carries user data: the guards that raise it run on kernel-derived values (a branch name
    from a workstream row, an object id, an environment key).
    """


@dataclass(frozen=True, slots=True)
class RemoteRefs:
    """What `ls-remote --symref` said (V06 D2 step 3).

    ``refs`` maps a **short** branch name (``main``) to its full object id, for the refs that were
    asked about. ``default_branch`` is the remote's own answer to "what is your HEAD" (a symref
    line) and is ``None`` when the remote did not answer it — a bare repository created by hand has
    no HEAD symref, and that is a fact, not an error.
    """

    refs: Mapping[str, str]
    default_branch: str | None = None


@dataclass(frozen=True, slots=True)
class PushReport:
    """One `git push --porcelain` outcome, parsed from flags (V06 D3 step K).

    | field | meaning |
    |---|---|
    | ``new_branch`` | git's `*` flag: the remote ref did not exist before this push |
    | ``up_to_date`` | git's `=` flag: the remote already had this exact commit |
    | ``rejected`` | git's `!` flag: the server refused (a non-fast-forward, a hook, permissions) |
    | ``forced`` | git's `+` flag: the push overwrote a ref — **must never be true** here |
    | ``ref`` | the destination ref the report line describes |
    """

    new_branch: bool = False
    up_to_date: bool = False
    rejected: bool = False
    forced: bool = False
    ref: str = ""


def _checked_branch(branch: object) -> str:
    """Assert a branch name the kernel derived is safe to put into an argv (D3 check D/E)."""
    if not isinstance(branch, str) or _BRANCH_SAFE.fullmatch(branch) is None:
        raise SyncCommandError("branch name is not safely shaped")
    if ".." in branch or branch.endswith("/") or branch.endswith(".lock") or "//" in branch:
        raise SyncCommandError("branch name is not safely shaped")
    return branch


def _checked_object_id(value: object) -> str:
    if not isinstance(value, str) or _OBJECT_ID.fullmatch(value) is None:
        raise SyncCommandError("object id is not a full lowercase hex id")
    return value


def _credential_environment(extra: Mapping[str, str] | None) -> dict[str, str]:
    """Merge credential additions onto the hardened environment (V06 D6).

    Two guards, both fail-closed and both about *not* widening the network surface by accident:

    - only ``GIT_CONFIG_COUNT`` / ``GIT_CONFIG_KEY_n`` / ``GIT_CONFIG_VALUE_n`` may be added — a
      credential source cannot set `GIT_DIR`, `GIT_ASKPASS`, `GIT_SSH_COMMAND` or `http.proxy`;
    - a value may not contain a newline or a NUL, so a header value cannot smuggle a second header
      or a second config entry (the transport builds the header itself; this is the last check).
    """
    env = git_env()
    if not extra:
        return env
    for key, value in extra.items():
        if _CREDENTIAL_ENV_KEYS.fullmatch(key) is None:
            raise SyncCommandError("a credential environment key is not allowed")
        if not isinstance(value, str) or "\n" in value or "\r" in value or "\x00" in value:
            raise SyncCommandError("a credential environment value is not a single line")
        env[key] = value
    count = extra.get("GIT_CONFIG_COUNT")
    if count is not None:
        if not count.isdigit():
            raise SyncCommandError("GIT_CONFIG_COUNT must be a decimal number")
        # Every declared entry must be present: a half-written triple is silently ignored by git,
        # and "the header was never sent" is exactly the failure that looks like a bad token.
        for index in range(int(count)):
            if f"GIT_CONFIG_KEY_{index}" not in extra or f"GIT_CONFIG_VALUE_{index}" not in extra:
                raise SyncCommandError("GIT_CONFIG_COUNT declares a missing config entry")
    return env


def _run_sync(
    args: Sequence[str], *, root: Path, env: Mapping[str, str] | None = None
) -> tuple[int, str]:
    """Run one network git command; ``(returncode, stdout)``.

    A non-zero exit is a *result*, not an exception: git ran and said no, and only the caller knows
    whether that means "unreachable", "rejected" or "up to date". The two failures that genuinely
    mean "this layer cannot work" (no binary, a hung child) stay exceptions. stderr is discarded
    here and never becomes a message — it is localized (measured) and may contain the remote URL,
    which is exactly what 05 §4.2 forbids echoing back.
    """
    command = [git_executable(), "-C", str(root), *_NO_HELPER, *args]
    try:
        result = subprocess.run(
            command,
            shell=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=SYNC_TIMEOUT_SECONDS,
            env=_credential_environment(env),
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except FileNotFoundError:
        raise GitUnavailableError("the git executable is not available") from None
    except subprocess.TimeoutExpired:
        raise GitTimeoutError("the git command timed out") from None
    except OSError as exc:
        raise GitUnavailableError("the git command could not start") from exc
    return result.returncode, result.stdout


def remote_refs(
    root: Path, url: str, refs: Sequence[str], *, env: Mapping[str, str] | None = None
) -> RemoteRefs | None:
    """Probe the remote for ``refs`` (short branch names) — one call answers four questions.

    Returns ``None`` when the remote could not be reached or refused the request (bad path, DNS,
    connection refused, 401): the caller classifies that as ``AUTH`` or ``UNREACHABLE`` by asking
    the injected credential source, because git's own message is localized and untrusted.

    ``refs=()`` is allowed and asks only for the remote's default branch (the symref line), which is
    what "does this remote exist at all?" needs. Absent refs are simply missing from the mapping —
    `ls-remote` exits 0 with no output for a ref that does not exist (measured).
    """
    for branch in refs:
        _checked_branch(branch)
    argv = ["ls-remote", "--symref", url, "HEAD", *(f"{HEADS_PREFIX}{name}" for name in refs)]
    returncode, output = _run_sync(argv, root=root, env=env)
    if returncode != 0:
        return None
    found: dict[str, str] = {}
    default: str | None = None
    for line in output.splitlines():
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) < 2:
            continue
        left, right = fields[0].strip(), fields[1].strip()
        if left.startswith("ref: "):
            # `ref: refs/heads/main\tHEAD` — the remote's default branch, stated by the remote.
            if right == "HEAD":
                target = left[len("ref: ") :].strip()
                default = target[len(HEADS_PREFIX) :] if target.startswith(HEADS_PREFIX) else target
            continue
        if not _OBJECT_ID.fullmatch(left):
            continue
        if right.startswith(HEADS_PREFIX):
            found[right[len(HEADS_PREFIX) :]] = left
    return RemoteRefs(refs=found, default_branch=default)


def fetch_refspecs(branches: Sequence[str]) -> tuple[str, ...]:
    """The `+refs/heads/<b>:refs/remotes/origin/<b>` spec for each branch (V06 D2 step 4).

    The `+` is correct **on the fetch side** and is not a force-push: it lets the tracking ref
    follow a remote rewrite, which is the whole point of a tracking ref. It never touches a local
    branch and never sends anything to the remote (V06 D7 explains the single `origin` namespace).
    """
    return tuple(
        f"+{HEADS_PREFIX}{_checked_branch(branch)}:{TRACKING_PREFIX}{branch}" for branch in branches
    )


def fetch_refs(
    root: Path, url: str, refspecs: Sequence[str], *, env: Mapping[str, str] | None = None
) -> bool:
    """Run the fetch. ``True`` = git exited zero (the tracking refs are updated).

    Only refs the caller already saw with :func:`remote_refs` may be fetched: fetching an absent
    ref is exit 128 (measured), so "fetch everything and see" would turn "this branch was never
    pushed" into a hard failure.
    """
    if not refspecs:
        raise SyncCommandError("a fetch needs at least one refspec")
    argv = ["fetch", *FETCH_FLAGS, url, *refspecs]
    returncode, _ = _run_sync(argv, root=root, env=env)
    return returncode == 0


def push_argv(url: str, branch: str, *, dst: str | None = None) -> list[str]:
    """The **only** place a push command is assembled (V06 D3 step K).

    ``refs/heads/<branch>:refs/heads/<dst>`` with no `+` prefix and nothing from
    :data:`FORBIDDEN_PUSH_TOKENS`. Exposed (rather than inlined in :func:`push_ref`) so a test can
    assert the exact argv — the only mechanical proof that "we never force" holds for the command
    that actually runs. :func:`assert_push_is_safe` is the runtime half of the same lock; it lives
    in :func:`push_ref` so that *building* an argv stays a pure function a test can inspect.
    """
    source = f"{HEADS_PREFIX}{_checked_branch(branch)}"
    destination = f"{HEADS_PREFIX}{_checked_branch(dst if dst is not None else branch)}"
    return ["push", *PUSH_FLAGS, url, f"{source}:{destination}"]


def assert_push_is_safe(argv: Sequence[str]) -> None:
    """Refuse to run a push command that carries a force token (V06 D3, "never force").

    The second of the two locks: :func:`push_argv` does not emit one, and this refuses to hand git
    a command that somehow has one anyway (a future edit of :data:`PUSH_FLAGS`, a caller building
    its own argv). A `+`-prefixed refspec is the refspec-level force and is refused too.
    """
    for token in argv:
        if token in FORBIDDEN_PUSH_TOKENS or token.startswith("+"):
            raise SyncCommandError("a push command may never contain a force token")


def parse_push_report(output: str) -> PushReport:
    """Parse `git push --porcelain` output into flags (never into words).

    A line is ``<flag>\\t<from>:<to>\\t<summary>``; `<flag>` is one of ` ` (fast-forward), `+`
    (forced update), `-` (deleted), `*` (new), `!` (rejected), `=` (up to date). Only the first
    such line is reported, because this module pushes exactly one ref.
    """
    for line in output.splitlines():
        fields = line.split("\t")
        if len(fields) < 2:
            continue
        flag = fields[0].strip()
        if flag not in {" ", "+", "-", "*", "!", "="}:
            continue
        refspec = fields[1].strip()
        destination = refspec.split(":", 1)[1] if ":" in refspec else refspec
        return PushReport(
            new_branch=flag == "*",
            up_to_date=flag == "=",
            rejected=flag == "!",
            forced=flag == "+",
            ref=destination,
        )
    return PushReport()


def push_ref(
    root: Path, url: str, branch: str, *, env: Mapping[str, str] | None = None
) -> PushReport:
    """Push one branch and report what git said.

    A refused push is a :class:`PushReport` with ``rejected=True`` — an answer, not a failure of
    this layer. ``forced=True`` can only appear if somebody made git overwrite a ref, and the
    service treats it as a defect (see ``PUSH_FLAGS``: the flag that would cause it is absent).
    Raises :class:`postel_studio.gitops.repo.GitUnavailableError` /
    :class:`postel_studio.gitops.repo.GitTimeoutError` when the child could not run at all.
    """
    argv = push_argv(url, branch)
    assert_push_is_safe(argv)
    _, output = _run_sync(argv, root=root, env=env)
    return parse_push_report(output)


def tracking_tip(root: Path, branch: str) -> str | None:
    """The recorded tip of ``refs/remotes/origin/<branch>``, or ``None`` (read-only, 5 s budget).

    Uses :func:`postel_studio.gitops.repo.run_git`, the same read-only probe V03/V04 use, so this
    module does not own a second "resolve a ref" implementation.
    """
    _checked_branch(branch)
    result = run_git(["rev-parse", "--verify", "--quiet", f"{TRACKING_PREFIX}{branch}"], root=root)
    sha = result.stdout.strip() if result.returncode == 0 else ""
    return sha if _OBJECT_ID.fullmatch(sha) else None


def branch_tip(root: Path, branch: str) -> str | None:
    """The local branch tip, or ``None`` when the branch does not exist (read-only)."""
    _checked_branch(branch)
    result = run_git(["rev-parse", "--verify", "--quiet", f"{HEADS_PREFIX}{branch}"], root=root)
    sha = result.stdout.strip() if result.returncode == 0 else ""
    return sha if _OBJECT_ID.fullmatch(sha) else None


def is_dirty(root: Path) -> bool:
    """Whether the checkout has uncommitted work (modified **or** untracked) — read-only.

    Same rule as V02's ``gitops/worktrees.is_dirty`` (any `status --porcelain` line, and a failing
    `status` counts as dirty), re-expressed through ``run_git`` so this module never imports the
    write surface. The answer is reported, never acted on: V06 D4 pushes commits, not the tree, so
    dirtiness is information for the user ("these files are not part of the push"), not a refusal.
    """
    result = run_git(["status", "--porcelain", "-uall"], root=root)
    if result.returncode != 0:
        return True
    return bool(result.stdout.strip())


__all__ = [
    "FETCH_FLAGS",
    "FORBIDDEN_PUSH_TOKENS",
    "PUSH_FLAGS",
    "SYNC_TIMEOUT_SECONDS",
    "PushReport",
    "RemoteRefs",
    "SyncCommandError",
    "assert_push_is_safe",
    "branch_tip",
    "fetch_refs",
    "fetch_refspecs",
    "is_dirty",
    "parse_push_report",
    "push_argv",
    "push_ref",
    "remote_refs",
    "tracking_tip",
]
