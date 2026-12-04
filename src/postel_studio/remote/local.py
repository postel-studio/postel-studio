"""Offline PRP adapter for a git repository on **this machine** (G06 — doc 17 §4).

This is the only file in ``postel_studio.remote`` that is allowed to spawn a process. Everything
else in the package stays IO-free (G01 D13); the local adapter is the seam's second real
implementation and the first one that must work with **no network at all**.

The whole adapter is ground truth from the real ``git`` executable:

- references, trees, blobs and commit pages come from ``git`` subprocesses rooted at the resolved
  repository (literal argument arrays, ``shell=False``, 5 s timeout, hardened environment:
  G06 D13);
- nothing is re-implemented in Python (no pack-file parser, no loose-object reader): if git cannot
  answer, the adapter reports a normalised PRP error instead of guessing;
- nothing is written: the subcommand allowlist is local-only **and** read-only (no ``fetch``/
  ``push``/``clone``/``worktree``), so "no network" and "no writes" are structural, not promises.

Where a local repository has no concept of a platform object the adapter says so honestly (G06
D11): pull requests / issues / reviews / comments are empty pages or ``not_found``, and the three
write operations raise ``forbidden`` because the adapter advertises ``read`` only. There is no fake
data and no silent success.

G08 adds the last two operations, and both are refused for the same reason rather than faked:

- ``list_forks`` is the seam's one *optional read*, gated on ``forks_read``: a local git repository
  has no fork relationship at all, so ``[]`` would claim "0 forks" — a fact this adapter cannot
  know. It raises ``forbidden`` before touching git (G08 D5);
- ``submit_review`` (U31's write) is ``forbidden`` like the other writes: there is no remote review
  store here (G08 D7, 17 §4.1).

Known, deliberate limits (documented in ``docs/design/issues/G06-local-adapter.md``):

- a tag that points at a non-commit object (e.g. a blob) is **skipped** by :meth:`list_refs`: PRP's
  ``Ref.sha`` is a commit (17 §2) and there is no honest representation for a non-commit ref;
- a detached HEAD reports the literal rev ``"HEAD"`` as ``RepoRef.default_branch`` (G06 D3): PRP has
  no "no default branch" value, and inventing ``main`` would be fake data;
- text is returned verbatim — no Markdown rendering, no marker parsing, no line-ending rewriting
  (G01 D3 / G05 owns rendering);
- ``get_file`` returns the blob **at the ref**, not the worktree file, and refuses (``platform``)
  binary or oversized content instead of lossy-decoding it.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, NoReturn

from postel_studio.remote.adapter import require_capability
from postel_studio.remote.errors import RemoteError, RemoteErrorKind
from postel_studio.remote.pagination import (
    Cursor,
    encode_cursor,
    query_fingerprint,
    resolve_offset,
)
from postel_studio.remote.types import (
    READ_ONLY_CAPABILITIES,
    Actor,
    Capabilities,
    Capability,
    Comment,
    Commit,
    CreatePullRequestInput,
    FileContent,
    ForkSummary,
    Issue,
    IssueState,
    MarkerEnvelope,
    Page,
    PullRequest,
    PullRequestState,
    Readme,
    Ref,
    RefKind,
    RepoRef,
    Review,
    ReviewSubmission,
    TreeEntry,
    TreeEntryType,
)

#: Maximum runtime of one read-only local git command. Reads answer in milliseconds; five seconds
#: means the command is stuck (lock file, network filesystem, broken repository).
GIT_TIMEOUT_SECONDS: Final = 5.0

#: ``get_file`` / ``get_readme`` are text surfaces; a larger blob is refused (``platform``) rather
#: than pulled into memory and into a frame. The size is checked **before** the content is read.
MAX_FILE_BYTES: Final = 4 * 1024 * 1024

#: Root README lookup order (G06 D8 — doc 17 does not fix one). Exact, case-sensitive, root only.
README_CANDIDATES: Final[tuple[str, ...]] = (
    "README",
    "README.md",
    "README.markdown",
    "README.rst",
    "README.txt",
    "README.adoc",
    "README.1st",
    "README.mdown",
    "README.mkd",
    "readme",
    "readme.md",
    "readme.rst",
    "readme.txt",
)

#: The **only** git subcommands this adapter may run: all local, all read-only, none of them can
#: reach a network or mutate the repository (G06 D13). ``_run_git`` refuses anything else.
_ALLOWED_SUBCOMMANDS: Final[frozenset[str]] = frozenset(
    {"cat-file", "for-each-ref", "log", "ls-tree", "rev-parse", "symbolic-ref"}
)

#: Subcommands that can talk to a remote. Kept as an explicit deny-set so the allowlist can be
#: audited (a test asserts the two sets are disjoint); never used to execute anything.
_NETWORK_SUBCOMMANDS: Final[frozenset[str]] = frozenset(
    {
        "archive",
        "clone",
        "fetch",
        "ls-remote",
        "pull",
        "push",
        "remote",
        "submodule",
    }
)

#: Inherited variables that would silently point every command at a **different** repository or
#: object store. Dropped from the child environment (the class of bug behind 06-pitfalls T25).
_DROPPED_ENV: Final[tuple[str, ...]] = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
)

#: Object ids this adapter accepts: SHA-1 (40) or SHA-256 (64), lowercase hex, validated by us —
#: never by trusting ``rev-parse``'s echo (same rule as ``gitops/repo.py``).
_OBJECT_ID: Final = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")

#: Characters git forbids in a ref name, plus the ASCII control range handled separately.
_REF_FORBIDDEN_CHARS: Final = frozenset(" ~^:?*[\\")

#: NUL-separated ``for-each-ref`` format: full refname, object id, dereferenced object id, type of
#: the ref target, type of the dereferenced object.
_REF_FORMAT: Final = "%(refname)%00%(objectname)%00%(*objectname)%00%(objecttype)%00%(*objecttype)"

#: NUL-separated ``git log`` record: six single-line fields, then the raw body (which may contain
#: newlines, never NUL). The trailing ``%x00`` makes the record framing unambiguous even for an
#: empty message (git allows ``--allow-empty-message``).
_LOG_FORMAT: Final = "%H%x00%P%x00%an%x00%ae%x00%at%x00%B%x00"

_TREE_TYPES: Final[dict[str, TreeEntryType]] = {
    "blob": TreeEntryType.BLOB,
    "tree": TreeEntryType.TREE,
    "commit": TreeEntryType.COMMIT,
}


# ---------------------------------------------------------------------------
# argument validation (pure functions — the security boundary is here)
# ---------------------------------------------------------------------------


def _invalid_argument(message: str, *, op: str) -> RemoteError:
    return RemoteError(RemoteErrorKind.NOT_FOUND, message, op=op)


def _valid_ref_name(name: str) -> bool:
    """True when ``name`` is a plausible git ref name (a subset of ``git check-ref-format``).

    Rev expressions are rejected on purpose (G06 D5): PRP's ``ref`` is a branch / tag / object id,
    not a second query language. Existence is still proved by ``rev-parse`` afterwards — this only
    rejects shapes git would interpret as something else.
    """
    if not name or name.startswith("-"):
        return False
    if any(char in _REF_FORBIDDEN_CHARS or ord(char) < 0x20 or ord(char) == 0x7F for char in name):
        return False
    if ".." in name or "@{" in name or name == "@":
        return False
    if name.startswith("/") or name.endswith("/") or "//" in name:
        return False
    if name.endswith(".") or name.endswith(".lock"):
        return False
    return all(not part.startswith(".") for part in name.split("/"))


def validated_ref(ref: str, *, op: str) -> str:
    """Validate a PRP ``ref`` argument; ``not_found`` when it can never address a ref (G06 D5).

    Accepted: a full object id, the literal ``HEAD``, a short ref name, or a full refname under
    ``refs/``. Rejected: everything git would read as a revision expression (``main~1``, ``HEAD^``,
    ``HEAD@{1}``), empty strings, option-like strings, and names git forbids.
    """
    if not isinstance(ref, str) or not ref:
        raise _invalid_argument("ref must be a non-empty string", op=op)
    if _OBJECT_ID.fullmatch(ref) or ref == "HEAD":
        return ref
    if _valid_ref_name(ref):
        return ref
    raise _invalid_argument("ref is not a branch, tag or object id", op=op)


def validated_path(path: str, *, op: str) -> str:
    """Validate a repository-relative blob path; ``not_found`` when it cannot address a file (D6).

    ``not_found`` rather than a platform fault: whatever the caller meant, the requested path does
    not exist in this repository tree. Traversal segments are refused here so an invalid argument
    fails as documented instead of turning into an arbitrary git diagnostic (git itself also
    contains ``rev:path`` lookups, so this is argument hygiene, not the only safety layer).
    """
    if not isinstance(path, str) or not path or path.startswith("/") or "\x00" in path:
        raise _invalid_argument("path is not a repository-relative path", op=op)
    if any(segment in ("", ".", "..") for segment in path.split("/")):
        raise _invalid_argument("path is not a repository-relative path", op=op)
    return path


# ---------------------------------------------------------------------------
# subprocess shell: the one place git is executed
# ---------------------------------------------------------------------------


def _git_executable(*, op: str) -> str:
    """Absolute path of ``git`` (never a bare name), or ``platform`` when it is not installed."""
    found = shutil.which("git")
    if found is None:
        raise RemoteError(RemoteErrorKind.PLATFORM, "git executable was not found on PATH", op=op)
    return found


def _environment() -> dict[str, str]:
    """Child environment: no inherited repository overrides, no prompts, no system config.

    Mirrors the hard constraints of ``gitops/repo.py`` (05 §3.3) on purpose — the PRP package must
    not import the kernel's git layer (G06 D1). ``tests/test_local_adapter.py`` compares the two
    environments' invariants so they cannot drift silently.
    """
    env = {key: value for key, value in os.environ.items() if key not in _DROPPED_ENV}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def _checked_subcommand(args: Sequence[str], *, op: str) -> None:
    """Refuse anything outside the local-only allowlist **before** spawning git (G06 D13)."""
    if not args or args[0] not in _ALLOWED_SUBCOMMANDS:
        raise RemoteError(
            RemoteErrorKind.PLATFORM,
            "refusing a git subcommand outside the local-only allowlist",
            op=op,
        )


def _run_git(args: Sequence[str], *, root: Path, op: str) -> subprocess.CompletedProcess[str]:
    """Run one read-only git command and decode it strictly as UTF-8.

    Failures that say nothing about a repository object (git missing, timeout, undecodable output)
    become ``platform``; callers map the exit code themselves (``not_found`` vs ``platform``).
    The error text never contains stderr, the repository path or the environment (G06 D12).
    """
    _checked_subcommand(args, op=op)
    command = [_git_executable(op=op), "-C", str(root), *args]
    try:
        return subprocess.run(
            command,
            shell=False,
            capture_output=True,
            text=True,
            errors="strict",
            timeout=GIT_TIMEOUT_SECONDS,
            env=_environment(),
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RemoteError(RemoteErrorKind.PLATFORM, "git timed out", op=op) from None
    except UnicodeDecodeError:
        raise RemoteError(
            RemoteErrorKind.PLATFORM, "git output could not be decoded as UTF-8", op=op
        ) from None
    except OSError:
        raise RemoteError(RemoteErrorKind.PLATFORM, "git could not be started", op=op) from None


def _run_git_bytes(
    args: Sequence[str], *, root: Path, op: str
) -> subprocess.CompletedProcess[bytes]:
    """Run one read-only git command and keep the raw bytes (blob content: never pre-decoded)."""
    _checked_subcommand(args, op=op)
    command = [_git_executable(op=op), "-C", str(root), *args]
    try:
        return subprocess.run(
            command,
            shell=False,
            capture_output=True,
            text=False,
            timeout=GIT_TIMEOUT_SECONDS,
            env=_environment(),
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RemoteError(RemoteErrorKind.PLATFORM, "git timed out", op=op) from None
    except OSError:
        raise RemoteError(RemoteErrorKind.PLATFORM, "git could not be started", op=op) from None


def _resolve_repository_root(path: str | Path) -> Path:
    """Resolve a user-supplied path to a repository root, or raise ``not_found`` (G06 D4).

    Accepts a work tree (including a subdirectory of one — git discover semantics, documented) and
    a bare repository. Everything else — a plain directory, a file, a ``.git`` directory, a path
    that vanished — is ``not_found`` because it is not a local repository PRP can read.
    """
    target = Path(path)
    if not target.is_dir():
        raise RemoteError(
            RemoteErrorKind.NOT_FOUND, "repository path is not a readable directory", op="open"
        )
    probe = _run_git(
        ["rev-parse", "--is-inside-work-tree", "--is-bare-repository", "--absolute-git-dir"],
        root=target,
        op="open",
    )
    lines = probe.stdout.splitlines()
    if probe.returncode != 0 or len(lines) != 3:
        raise RemoteError(RemoteErrorKind.NOT_FOUND, "path is not a git repository", op="open")
    inside_work_tree, bare, git_dir = (line.strip() for line in lines)
    if inside_work_tree == "true":
        top = _run_git(["rev-parse", "--show-toplevel"], root=target, op="open")
        root = top.stdout.strip()
        if top.returncode != 0 or not root:
            raise RemoteError(
                RemoteErrorKind.NOT_FOUND, "worktree root could not be resolved", op="open"
            )
        return Path(root)
    if bare == "true" and git_dir:
        return Path(git_dir)
    raise RemoteError(RemoteErrorKind.NOT_FOUND, "path is not a git repository", op="open")


def _default_branch(root: Path) -> str:
    """HEAD's branch name, or the literal rev ``HEAD`` when HEAD is detached (G06 D3)."""
    result = _run_git(["symbolic-ref", "--quiet", "--short", "HEAD"], root=root, op="open")
    name = result.stdout.strip()
    if result.returncode == 0 and name:
        return name
    return "HEAD"


def _repo_ref(root: Path) -> RepoRef:
    """The local repository's PRP identity (G06 D2)."""
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:16]
    return RepoRef(
        id=f"local:{digest}",
        owner="local",
        name=root.name or "repository",
        default_branch=_default_branch(root),
        private=True,
        capabilities=READ_ONLY_CAPABILITIES,
    )


def _parse_int(text: str, *, what: str, op: str) -> int:
    """Parse a git-produced integer; a shape change is a platform fault, never a guess."""
    try:
        return int(text)
    except ValueError:
        raise RemoteError(
            RemoteErrorKind.PLATFORM, f"git returned an unexpected {what}", op=op
        ) from None


def _unexpected(op: str, what: str) -> RemoteError:
    return RemoteError(RemoteErrorKind.PLATFORM, f"git returned an unexpected {what}", op=op)


def _isoformat_utc(timestamp: str, *, op: str) -> str:
    """Normalise a unix timestamp to the PRP timestamp shape ``YYYY-MM-DDTHH:MM:SSZ`` (G01 D4)."""
    moment = datetime.fromtimestamp(_parse_int(timestamp, what="commit timestamp", op=op), tz=UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _actor(name: str, email: str, *, op: str) -> Actor:
    """Map a git identity onto PRP's ``Actor`` (G06 D10).

    git has no accounts: the commit identity is the only honest actor. ``platform_id`` is the email
    (git's stable identity field), ``login`` its local part (GitHub-like), ``display_name`` the
    human name. None of it is ever parsed for authorisation.
    """
    platform_id = email or name
    login = email.split("@", 1)[0] if email else name
    if not platform_id or not login:
        raise _unexpected(op, "commit identity")
    return Actor(platform_id=platform_id, login=login, display_name=name or login)


def _parse_log(output: str, *, op: str) -> tuple[Commit, ...]:
    """Split ``_LOG_FORMAT`` output into commits.

    ``git log`` writes ``field\\0…field\\0`` per record and then a ``\\n`` between records, so the
    chunks are ``[sha, parents, name, email, at, body] * n + [``"\n"``]``, with every record after
    the first starting with that newline. Splitting on NUL (never on lines) is what keeps a
    multi-line commit message from being cut apart (see the G06 evidence section).
    """
    chunks = output.split("\x00")
    if (len(chunks) - 1) % 6 != 0:
        raise _unexpected(op, "git log record shape")
    commits: list[Commit] = []
    for index in range(0, len(chunks) - 1, 6):
        raw_sha = chunks[index]
        if index:
            raw_sha = raw_sha.removeprefix("\n")
        sha, parents, name, email, timestamp, message = (
            raw_sha,
            chunks[index + 1],
            chunks[index + 2],
            chunks[index + 3],
            chunks[index + 4],
            chunks[index + 5],
        )
        if not _OBJECT_ID.fullmatch(sha):
            raise _unexpected(op, "commit id")
        parent_ids = tuple(parents.split()) if parents else ()
        if any(not _OBJECT_ID.fullmatch(parent) for parent in parent_ids):
            raise _unexpected(op, "parent id")
        if message.endswith("\n"):
            # The commit object's message always ends with the terminator newline; that one newline
            # is framing, not content. A deliberately authored extra blank line survives.
            message = message[:-1]
        commits.append(
            Commit(
                sha=sha,
                parents=parent_ids,
                author=_actor(name, email, op=op),
                message=message,
                date=_isoformat_utc(timestamp, op=op),
            )
        )
    return tuple(commits)


# ---------------------------------------------------------------------------
# the adapter
# ---------------------------------------------------------------------------


class LocalGitAdapter:
    """``RemoteAdapter`` over a local git repository, offline and read-only (G06).

    Construct with the repository path (a work tree root, a subdirectory of one, or a bare
    repository). Construction probes the repository with real git and raises the normalised
    ``RemoteError(not_found)`` when the path is not a repository; a bad ``page_size`` is a
    programmer error and raises ``ValueError`` (same split as the fake adapter).

    Every read operation re-validates what it needs against git on each call, so a repository that
    is deleted or moved after construction fails honestly (``not_found``) instead of serving stale
    data.
    """

    def __init__(self, path: str | Path, *, page_size: int = 50) -> None:
        if page_size < 1:
            raise ValueError(f"page_size must be >= 1, got {page_size}")
        self._page_size = page_size
        self._root = _resolve_repository_root(path)
        self._repo = _repo_ref(self._root)

    # -- internals -----------------------------------------------------------------------------
    def _repository_present(self) -> bool:
        result = _run_git(["rev-parse", "--is-inside-work-tree"], root=self._root, op="verify")
        return result.returncode == 0

    def _failure(self, op: str) -> RemoteError:
        """Map an unexpected non-zero exit: ``not_found`` if the repo vanished, else ``platform``.

        The message is generic on purpose: git's stderr can contain absolute paths, locale-
        dependent text and environment details, none of which may reach a frame (G06 D12, 05 §4.2).
        """
        if not self._repository_present():
            return RemoteError(RemoteErrorKind.NOT_FOUND, "repository is no longer readable", op=op)
        return RemoteError(RemoteErrorKind.PLATFORM, "git command failed", op=op)

    def _resolve_commit(self, ref: str, *, op: str) -> str:
        """Resolve a validated ``ref`` to a commit id, or raise ``not_found`` (G06 D5)."""
        name = validated_ref(ref, op=op)
        result = _run_git(
            ["rev-parse", "--verify", "--end-of-options", f"{name}^{{commit}}"],
            root=self._root,
            op=op,
        )
        sha = result.stdout.strip()
        if result.returncode != 0 or not _OBJECT_ID.fullmatch(sha):
            raise RemoteError(
                RemoteErrorKind.NOT_FOUND, f"ref {name!r} does not resolve to a commit", op=op
            )
        return sha

    def _refs(self, *, op: str) -> tuple[Ref, ...]:
        result = _run_git(
            ["for-each-ref", f"--format={_REF_FORMAT}", "refs/heads", "refs/tags"],
            root=self._root,
            op=op,
        )
        if result.returncode != 0:
            raise self._failure(op)
        branches: list[Ref] = []
        tags: list[Ref] = []
        for line in result.stdout.splitlines():
            fields = line.split("\x00")
            if len(fields) != 5:
                raise _unexpected(op, "for-each-ref record")
            refname, objectname, peeled, objecttype, peeledtype = fields
            if refname.startswith("refs/heads/"):
                kind, name, sha = RefKind.BRANCH, refname.removeprefix("refs/heads/"), objectname
            elif refname.startswith("refs/tags/"):
                kind, name = RefKind.TAG, refname.removeprefix("refs/tags/")
                if objecttype == "commit":
                    sha = objectname
                elif peeledtype == "commit" and peeled:
                    # Annotated tag: Ref.sha is the commit it resolves to, not the tag object (D9).
                    sha = peeled
                else:
                    continue  # a tag pointing at a non-commit has no honest PRP Ref shape
            else:  # for-each-ref was restricted to heads/tags; anything else is a shape change
                raise _unexpected(op, "for-each-ref refname")
            if not _OBJECT_ID.fullmatch(sha):
                raise _unexpected(op, "ref object id")
            (branches if kind is RefKind.BRANCH else tags).append(
                Ref(name=name, sha=sha, kind=kind)
            )
        branches.sort(key=lambda item: item.name)
        tags.sort(key=lambda item: item.name)
        return tuple(branches) + tuple(tags)

    def _ls_tree(self, sha: str, *, recursive: bool, op: str) -> tuple[TreeEntry, ...]:
        """``git ls-tree`` as flat ``TreeEntry`` records (G06 D7)."""
        args = ["ls-tree", *(["-r"] if recursive else []), "-t", "-l", "-z", "--full-tree", sha]
        result = _run_git(args, root=self._root, op=op)
        if result.returncode != 0:
            raise self._failure(op)
        entries: list[TreeEntry] = []
        for record in result.stdout.split("\x00"):
            if not record:
                continue
            meta, separator, path = record.partition("\t")
            if not separator:
                raise _unexpected(op, "ls-tree record")
            parts = meta.split()
            if len(parts) != 4:
                raise _unexpected(op, "ls-tree record")
            mode, kind, object_sha, size_text = parts
            entry_type = _TREE_TYPES.get(kind)
            if entry_type is None or not _OBJECT_ID.fullmatch(object_sha):
                raise _unexpected(op, "ls-tree entry type")
            size = None if size_text == "-" else _parse_int(size_text, what="blob size", op=op)
            entries.append(
                TreeEntry(path=path, mode=mode, type=entry_type, size=size, sha=object_sha)
            )
        return tuple(entries)

    def _read_text_blob(self, spec: str, *, op: str) -> str:
        """Read one text blob at ``spec`` (``<commit>:<path>``), refusing binary/oversized content.

        Size first, then bytes: a 500 MB blob is refused before it is read, and the text surface is
        never fed a lossy decode (G06 D8).
        """
        size_result = _run_git(["cat-file", "-s", spec], root=self._root, op=op)
        if size_result.returncode != 0:
            raise RemoteError(RemoteErrorKind.NOT_FOUND, "no such file in this revision", op=op)
        size = _parse_int(size_result.stdout.strip(), what="file size", op=op)
        if size > MAX_FILE_BYTES:
            raise RemoteError(
                RemoteErrorKind.PLATFORM,
                f"file is larger than the {MAX_FILE_BYTES} byte text limit",
                op=op,
            )
        content = _run_git_bytes(["cat-file", "blob", spec], root=self._root, op=op)
        if content.returncode != 0:
            raise RemoteError(
                RemoteErrorKind.NOT_FOUND, "path is not a file in this revision", op=op
            )
        data = content.stdout
        if b"\x00" in data:
            raise RemoteError(
                RemoteErrorKind.PLATFORM, "file content is binary; PRP getFile returns text", op=op
            )
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            raise RemoteError(
                RemoteErrorKind.PLATFORM, "file content is not valid UTF-8 text", op=op
            ) from None

    def _empty_page(self, op: str, state: object | None, page: Cursor | None) -> None:
        """A local repository really has zero PRs/issues; the cursor contract still applies."""
        query = query_fingerprint(op, state=state)
        resolve_offset(page, query=query)

    def _missing_object(self, op: str, kind: str, number: int) -> RemoteError:
        return RemoteError(
            RemoteErrorKind.NOT_FOUND,
            f"a local repository has no {kind} {number}",
            op=op,
        )

    def _gate(self, capability: Capability, *, op: str) -> None:
        """The capability gate every refused operation goes through (G01 D11, G08 D5).

        One line, one place: the refusal tests (and the reverse injection that removes it) can only
        be about **this** gate, so an optional read cannot grow a second copy of it.
        """
        require_capability(self.capabilities(), capability, op=op)

    def _refuse_write(self, capability: Capability, *, op: str) -> NoReturn:
        """Every write is refused: a local repository has no remote store to write to (D11/D12).

        The capability gate is the contract (G01 D11); the trailing raise is the fail-closed
        fallback if the capability set ever grows without a backing store — still an error, never
        a silent success.
        """
        self._gate(capability, op=op)
        raise RemoteError(
            RemoteErrorKind.PLATFORM, "a local repository has no writable remote store", op=op
        )

    def _refuse_optional_read(self, capability: Capability, *, op: str) -> NoReturn:
        """Refuse an optional read this adapter cannot answer (G08 D5).

        Same gate as a write, different reason: the operation is a read, but its honest answer is
        not "nothing found" — a local repository has no fork relationship, so an empty page would
        be an invented "0 forks". ``forbidden`` (no request, no subprocess) is the only truthful
        answer, and the page renders it as "this adapter does not expose a fork list".
        """
        self._gate(capability, op=op)
        raise RemoteError(
            RemoteErrorKind.PLATFORM,
            "a local repository has no fork relationship to read",
            op=op,
        )

    # -- read operations (doc 17 §3) -------------------------------------------------------------
    def capabilities(self) -> Capabilities:
        # Static per adapter, so it never fails: a caller may ask before any read (G01 D11).
        return self._repo.capabilities

    def get_repo(self) -> RepoRef:
        result = _run_git(["rev-parse", "--is-inside-work-tree"], root=self._root, op="get_repo")
        if result.returncode != 0:
            raise RemoteError(
                RemoteErrorKind.NOT_FOUND, "repository is no longer readable", op="get_repo"
            )
        return self._repo

    def list_refs(self) -> tuple[Ref, ...]:
        return self._refs(op="list_refs")

    def get_tree(self, ref: str) -> tuple[TreeEntry, ...]:
        sha = self._resolve_commit(ref, op="get_tree")
        return self._ls_tree(sha, recursive=True, op="get_tree")

    def get_file(self, ref: str, path: str) -> FileContent:
        relative = validated_path(path, op="get_file")
        sha = self._resolve_commit(ref, op="get_file")
        text = self._read_text_blob(f"{sha}:{relative}", op="get_file")
        return FileContent(path=relative, text=text)

    def get_readme(self, ref: str) -> Readme:
        sha = self._resolve_commit(ref, op="get_readme")
        root_entries = self._ls_tree(sha, recursive=False, op="get_readme")
        blobs = {entry.path for entry in root_entries if entry.type is TreeEntryType.BLOB}
        for candidate in README_CANDIDATES:
            if candidate in blobs:
                return Readme(
                    path=candidate, text=self._read_text_blob(f"{sha}:{candidate}", op="get_readme")
                )
        raise RemoteError(
            RemoteErrorKind.NOT_FOUND, "repository has no root README", op="get_readme"
        )

    def list_commits(self, ref: str, page: Cursor | None = None) -> Page[Commit]:
        sha = self._resolve_commit(ref, op="list_commits")
        # The fingerprint is bound to the resolved commit: a ref that moves between pages turns the
        # next call into `conflict` (restart from page one) instead of a shifted window (G01 D8).
        query = query_fingerprint("list_commits", ref=sha)
        offset = resolve_offset(page, query=query)
        result = _run_git(
            [
                "log",
                "--no-color",
                f"--format={_LOG_FORMAT}",
                f"--skip={offset}",
                f"--max-count={self._page_size + 1}",
                sha,
            ],
            root=self._root,
            op="list_commits",
        )
        if result.returncode != 0:
            raise self._failure("list_commits")
        commits = _parse_log(result.stdout, op="list_commits")
        items = commits[: self._page_size]
        next_cursor = (
            encode_cursor(query, offset + self._page_size)
            if len(commits) > self._page_size
            else None
        )
        return Page(items=items, next_cursor=next_cursor)

    def list_pull_requests(
        self, state: PullRequestState | None = None, page: Cursor | None = None
    ) -> Page[PullRequest]:
        self._empty_page("list_pull_requests", state, page)
        return Page.empty()

    def get_pull_request(self, number: int) -> PullRequest:
        raise self._missing_object("get_pull_request", "pull request", number)

    def list_comments(self, number: int) -> tuple[Comment, ...]:
        raise self._missing_object("list_comments", "pull request", number)

    def list_issues(
        self, state: IssueState | None = None, page: Cursor | None = None
    ) -> Page[Issue]:
        self._empty_page("list_issues", state, page)
        return Page.empty()

    def get_issue(self, number: int) -> Issue:
        raise self._missing_object("get_issue", "issue", number)

    def list_reviews(self, number: int) -> tuple[Review, ...]:
        raise self._missing_object("list_reviews", "pull request", number)

    def list_forks(self, page: Cursor | None = None) -> Page[ForkSummary]:
        self._refuse_optional_read(Capability.FORKS_READ, op="list_forks")

    # -- write operations (doc 17 §3, capability-gated) -------------------------------------------
    def post_comment(self, number: int, body: str, marker_envelope: MarkerEnvelope) -> Comment:
        self._refuse_write(Capability.COMMENT, op="post_comment")

    def create_pull_request(self, params: CreatePullRequestInput) -> PullRequest:
        self._refuse_write(Capability.PULL_REQUEST, op="create_pull_request")

    def submit_review(self, number: int, review: ReviewSubmission) -> Review:
        self._refuse_write(Capability.REVIEW_WRITE, op="submit_review")


__all__ = [
    "GIT_TIMEOUT_SECONDS",
    "MAX_FILE_BYTES",
    "README_CANDIDATES",
    "LocalGitAdapter",
    "validated_path",
    "validated_ref",
]
