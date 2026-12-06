"""The repo bind/list/code-read service (V01) — typed, adapter-driven, framework-free.

This is the layer D04's RPC handlers and U04's pages consume. It knows **PRP** (doc 17): every code
read is one ``RemoteAdapter`` operation over a bound repo, and the adapter is chosen by the explicit
``remote_kind`` stored at bind time — never sniffed from a URL, never re-implemented here. It knows
the repo domain (doc 18 §2.1 columns, doc 19 §4 review defaults) through
:mod:`postel_studio.domain.repos` and :mod:`postel_studio.storage.repo_bindings`.

What this module adds on top of the adapters (and *only* this — see V01 D7):

- **bind** validation-first: the repository (and, for GitHub, the remote) must be readable before a
  row is written; local path resolution keeps S3's "persist the root, correct the subdirectory";
- the read default ref and the empty-repository / missing-README empty states;
- **typed errors** projected onto the existing 07 §1.3 codes (no new code is invented);
- **unbind** that only deletes the row and refuses when dependent rows exist.

Layer L3 orchestration: imports downward only (L0/L1/L2 modules). It must not import ``api`` (the
frame layer), ``web`` or a framework; D04 maps :class:`RepoServiceError` onto frames.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol, cast

from postel_studio.domain import protocol, repo_stats
from postel_studio.domain.models import Repo, normalize_origin, origin_hash, repo_id
from postel_studio.domain.repos import (
    BindOutcome,
    BoundRepo,
    InspectOutcome,
    RemoteKind,
    RepoBinding,
    ReviewPolicy,
    UnbindOutcome,
)
from postel_studio.gitops import repo as gitops
from postel_studio.remote import (
    Capability,
    Comment,
    Commit,
    CreatePullRequestInput,
    Cursor,
    FileContent,
    ForkSummary,
    Issue,
    IssueState,
    LocalGitAdapter,
    MarkerEnvelope,
    Page,
    PullRequest,
    PullRequestState,
    Readme,
    Ref,
    RemoteAdapter,
    RemoteError,
    RemoteErrorKind,
    RepoRef,
    Review,
    ReviewEvent,
    ReviewSubmission,
    TreeEntry,
    require_capability,
)
from postel_studio.remote.github.service import open_github_service
from postel_studio.storage.repo_bindings import RepoBindingError, RepoBindingStore

#: 07 §1.3 codes this module can emit. **No new code**: D04 maps them to ``error.code`` verbatim.
#: `NOT_A_REPO` / `BAD_CWD` / `ADAPTER_UNAVAILABLE` / `REPO_NOT_BOUND` / `BAD_REF` /
#: `NOT_SUPPORTED` are S3/S5's; the rest already exist in the table.
BAD_CWD: Final = "BAD_CWD"
INVALID_PARAMS: Final = "INVALID_PARAMS"
NOT_A_REPO: Final = "NOT_A_REPO"
NOT_SUPPORTED: Final = "NOT_SUPPORTED"
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"
BAD_REF: Final = "BAD_REF"
PERMISSION_DENIED: Final = "PERMISSION_DENIED"
ADAPTER_UNAVAILABLE: Final = "ADAPTER_UNAVAILABLE"
BUSY: Final = "BUSY"
ALREADY_EXISTS: Final = "ALREADY_EXISTS"
WORKTREE_CONFLICT: Final = "WORKTREE_CONFLICT"
INTERNAL: Final = "INTERNAL"

#: Human-readable service messages. Deliberately constants: no user path, ref, token or platform
#: body ever reaches a frame through here (05 §4.2); D04 renders ``code`` through ``api/errors``.
_MESSAGES: Final[dict[str, str]] = {
    BAD_CWD: "path must be an absolute path",
    INVALID_PARAMS: "a parameter is missing or invalid",
    NOT_A_REPO: "path is not a git repository",
    NOT_SUPPORTED: "this repository binding is not supported",
    REPO_NOT_BOUND: "repository is not bound or is no longer readable",
    BAD_REF: "the branch or commit does not exist",
    PERMISSION_DENIED: "the adapter does not allow this operation",
    ADAPTER_UNAVAILABLE: "git or the remote API is unavailable",
    BUSY: "the remote is rate limited; retry later",
    ALREADY_EXISTS: "the object already exists",
    WORKTREE_CONFLICT: "repository still has dependent data",
    INTERNAL: "internal failure",
}


class RepoReadAdapter(Protocol):
    """The PRP **read** operations the service needs; satisfied by ``LocalGitAdapter`` and G02's
    ``GitHubService`` (which also owns token refresh/401 replay — that is why the factory returns
    the service, not its raw adapter). Only the documented PRP operations are declared: the service
    calls them as-is and never re-implements one (V01 D7).
    """

    def get_repo(self) -> RepoRef: ...

    def list_refs(self) -> tuple[Ref, ...]: ...

    def get_tree(self, ref: str) -> tuple[TreeEntry, ...]: ...

    def get_file(self, ref: str, path: str) -> FileContent: ...

    def get_readme(self, ref: str) -> Readme: ...

    def list_commits(self, ref: str, page: Cursor | None = None) -> Page[Commit]: ...

    def list_pull_requests(
        self, state: PullRequestState | None = None, page: Cursor | None = None
    ) -> Page[PullRequest]: ...

    def list_issues(
        self, state: IssueState | None = None, page: Cursor | None = None
    ) -> Page[Issue]: ...

    # U04-S44 addition: G08 D1's optional read. The *capability* question is answered by the frame
    # from the declared platform set (G08 D4: without calling), so this protocol only declares the
    # call a capability-declaring binding is allowed to make. The adapter still gates itself.
    def list_forks(self, page: Cursor | None = None) -> Page[ForkSummary]: ...

    # D04 addition: one PRP read op = one method (`remote.pr.get`); declared here so the service
    # never calls an adapter method it has not documented.
    def get_pull_request(self, number: int) -> PullRequest: ...


def _truncate_file_text(text: str, max_bytes: int) -> tuple[str, bool]:
    """Cut a file view's text at `max_bytes` UTF-8 bytes, never mid-code-point.

    `repo.readme`'s shipped rule (decode the kept prefix with ``errors="ignore"``) is the same
    problem; the difference is that a file view must also report the *real* size, which the caller
    keeps from the adapter's answer. Only the text is cut here.
    """
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, False
    return encoded[:max_bytes].decode("utf-8", "ignore"), True


class _WriteSurface(Protocol):
    """The three capability-gated PRP writes (D10). Reached only after the capability gate passes.

    ``LocalGitAdapter`` has all three (and refuses them: G06 D11); ``GitHubService`` gains them when
    G04 wires the write path. Nothing here re-implements a write: it forwards to the adapter.
    """

    def post_comment(self, number: int, body: str, marker: MarkerEnvelope) -> Comment: ...

    def create_pull_request(self, params: CreatePullRequestInput) -> PullRequest: ...

    def submit_review(self, number: int, review: ReviewSubmission) -> Review: ...


#: Adapter factories are the service's seam for testing: the local one maps a checkout path, the
#: GitHub one a (owner, name) pair. In production they are ``LocalGitAdapter`` and G02's
#: ``open_github_service``.
LocalAdapterFactory = Callable[[str], RemoteAdapter]
GitHubAdapterFactory = Callable[[str, str], RepoReadAdapter]

_EMPTY: Final = "empty"
_PRESENT: Final = "present"


class RepoServiceError(Exception):
    """A typed service failure; ``code`` is always an existing 07 §1.3 code (V01 D9).

    ``kind`` keeps the PRP failure kind when the adapter was the source (so a later text layer can
    still say "re-authorise" vs "you lack the rights", G01 D7), and ``retryable`` is the adapter's
    retryability. D04 turns ``code`` into a frame ``error.code`` verbatim.
    """

    code: str
    message: str
    field: str | None
    retryable: bool
    kind: RemoteErrorKind | None

    def __init__(
        self,
        code: str,
        message: str,
        *,
        field: str | None = None,
        retryable: bool = False,
        kind: RemoteErrorKind | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field
        self.retryable = retryable
        self.kind = kind


def _fail(
    code: str,
    *,
    field: str | None = None,
    detail: str | None = None,
    retryable: bool = False,
    kind: RemoteErrorKind | None = None,
) -> RepoServiceError:
    """Build a typed error; ``detail`` must be static text (table names), never user data."""
    message = _MESSAGES[code]
    if detail:
        message = f"{message}: {detail}"
    return RepoServiceError(code, message, field=field, retryable=retryable, kind=kind)


def _default_github_adapter(owner: str, name: str) -> RepoReadAdapter:
    """Production factory: G02's service reads the vault/state root at call time (Q3 there)."""
    return open_github_service(owner, name)


def _coerce_remote_kind(value: RemoteKind | str) -> RemoteKind:
    try:
        return RemoteKind(value)
    except ValueError:
        raise _fail(INVALID_PARAMS, field="remoteKind") from None


def _coerce_review_policy(value: ReviewPolicy | str) -> ReviewPolicy:
    try:
        return ReviewPolicy(value)
    except ValueError:
        raise _fail(INVALID_PARAMS, field="reviewPolicy") from None


@dataclass(frozen=True, slots=True)
class RepoFileView:
    """One file **as a view** (D07 D1): text, or an honest "binary" / "truncated" answer.

    `RepoService.file` already returns the text of a file (the PRP operation). This is the extra
    question the Code tab asks and PRP deliberately cannot answer — *how much of it, and is it
    text at all* — so the shape carries `size` (the real length), `truncated` (cut at the frame's
    cap) and `binary` (not UTF-8). A binary file is data, not an exception: the row exists and the
    page must be able to say "binary, 4 KiB".
    """

    path: str
    ref: str
    size: int | None
    text: str
    truncated: bool
    binary: bool

    @property
    def encoding(self) -> str:
        """What `text` is: `utf-8` when there is text, `binary` when there is deliberately none."""
        return "binary" if self.binary else "utf-8"

    @property
    def byte_count(self) -> int:
        """UTF-8 length of the text actually returned (0 for a binary answer)."""
        return len(self.text.encode("utf-8"))


@dataclass(frozen=True, slots=True)
class RepoStats:
    """The Insights/Code-tab facts (D07 D2), **bounded and stated**.

    `commits` is exact (`rev-list --count`); everything else describes the walk of at most
    `window_commits` commits, and `window_truncated` says whether the history is longer. Nothing
    here is presented as a global figure the walk cannot back.
    """

    ref: str
    commits: int
    contributors: int
    first_commit_at: str | None
    last_commit_at: str | None
    window_commits: int
    window_truncated: bool
    activity: tuple[dict[str, object], ...]
    files: tuple[dict[str, object], ...]
    files_truncated: bool
    last_touched: dict[str, dict[str, object]]
    last_touched_truncated: bool
    languages: tuple[dict[str, object], ...]
    languages_truncated: bool


def _decoded_text(data: bytes, *, truncated: bool) -> tuple[str, bool]:
    """Decode a blob prefix into `(text, binary)`.

    `binary` is decided on **the bytes we returned**: a NUL byte, or content that is not UTF-8.
    That is the honest limit of a capped read — a file that is text for the first MiB and binary
    after it is reported as text *and* `truncated`, which is exactly what the page will show.
    A cut prefix can split a multi-byte code point, so a truncated read decodes lossily
    (`errors="ignore"`) instead of reporting a false "binary".
    """
    if not truncated:
        if b"\x00" in data:
            return "", True
        try:
            return data.decode("utf-8"), False
        except UnicodeDecodeError:
            return "", True
    text = data.decode("utf-8", "ignore")
    # A NUL in the *prefix* is binary evidence even when the read was capped.
    return ("", True) if b"\x00" in data else (text, False)


def _inspect_reason(exc: RepoServiceError) -> str:
    """One human sentence for a path `repo.bind` would refuse — the dialog shows it inline.

    `repo.inspect` answers `ok` on purpose (a half-typed path is not a failure), so the error code
    has to become prose here. The codes are the registered ones; no new vocabulary.
    """
    if exc.code == NOT_A_REPO:
        return "这个目录不是 git 仓库（没有 .git）"
    if exc.code == BAD_CWD:
        return "路径必须是绝对路径"
    return "这个路径不能作为仓库"


class RepoService:
    """Bind/list/unbind repositories and read their code through the stored adapter choice."""

    def __init__(
        self,
        store: RepoBindingStore,
        *,
        local_adapter_factory: LocalAdapterFactory | None = None,
        github_adapter_factory: GitHubAdapterFactory | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._local_factory: LocalAdapterFactory = local_adapter_factory or (
            lambda path: LocalGitAdapter(path)
        )
        self._github_factory: GitHubAdapterFactory = (
            github_adapter_factory or _default_github_adapter
        )
        self._clock = clock

    # -- bind / list / unbind ------------------------------------------------------------------
    def bind(
        self,
        path: str | Path,
        *,
        remote_kind: RemoteKind | str = RemoteKind.LOCAL,
        review_policy: ReviewPolicy | str | None = None,
    ) -> BindOutcome:
        """Bind (or re-bind) a repository; validate reachability **before** writing (V01 D3).

        The adapter choice is explicit (D2): ``github`` requires the checkout's ``origin`` to be a
        ``github.com`` URL and probes the GitHub API through G02's service; ``local`` probes the
        checkout through G06's adapter. The persisted ``path`` is always the repository **root**
        (subdirectory correction, bare repos accepted — S3 D2). Re-binding the same path writes the
        same row and reports ``reused=True`` (D5).
        """
        kind = _coerce_remote_kind(remote_kind)
        policy = _coerce_review_policy(review_policy) if review_policy is not None else None
        raw = str(path)
        if not raw or not Path(raw).is_absolute():
            raise _fail(BAD_CWD, field="path")
        target = Path(raw).resolve()
        try:
            root = self._local_root(target)
            repo = self._repo_entity(root)
            binding = self._github_binding(repo) if kind is RemoteKind.GITHUB else RepoBinding()
        except gitops.GitUnavailableError:
            raise _fail(ADAPTER_UNAVAILABLE, field="path") from None
        except gitops.GitTimeoutError:
            raise _fail(INTERNAL, field="path") from None
        except gitops.GitOutputUndecodableError:
            raise _fail(NOT_SUPPORTED, field="path") from None
        except RemoteError as exc:
            raise self._bind_error(exc, kind=kind) from exc
        try:
            bound, reused = self._store.bind(repo, binding=binding, review_policy=policy)
        except RepoBindingError:
            raise _fail(INTERNAL, field="path") from None
        return BindOutcome(repo=bound, reused=reused)

    def inspect(self, raw_path: str) -> InspectOutcome:
        """U15 D2: what is at this path — read-only, and "not a repo" is *data*, not an error.

        The caller is a dialog whose path field is being filled in; a half-typed path is not a
        failure, so this never raises `NOT_A_REPO`. It also **writes nothing**: `repo.bind` remains
        the only writer and keeps its own validation, so a path picked in a dialog gets no more
        trust than one typed into a box.
        """
        text = raw_path.strip()
        if not text:
            return InspectOutcome(exists=False, reason="还没有填路径")
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            return InspectOutcome(exists=False, reason="相对路径不行，请填绝对路径")
        try:
            target = candidate.resolve()
        except OSError:
            return InspectOutcome(exists=False, reason="这个路径解析不了")
        if not target.exists():
            return InspectOutcome(exists=False, reason="路径不存在")
        if not target.is_dir():
            return InspectOutcome(exists=False, reason="这是一个文件，不是目录")
        try:
            root = self._local_root(target)
        except RepoServiceError as exc:
            return InspectOutcome(exists=True, reason=_inspect_reason(exc), root=str(target))
        except (
            gitops.GitUnavailableError,
            gitops.GitTimeoutError,
            gitops.GitOutputUndecodableError,
        ):
            return InspectOutcome(
                exists=True, reason="git 不可用或超时，探测不了", root=str(target)
            )
        try:
            repo = self._repo_entity(root)
        except (
            gitops.GitUnavailableError,
            gitops.GitTimeoutError,
            gitops.GitOutputUndecodableError,
        ):
            return InspectOutcome(exists=True, reason="git 不可用或超时，探测不了", root=str(root))
        existing = next((row for row in self._store.list() if row.path == str(root)), None)
        return InspectOutcome(
            exists=True,
            is_repo=True,
            root=str(root),
            name=Path(str(root)).name,
            origin_url=repo.origin_url,
            default_branch=repo.default_branch,
            already_bound=existing is not None,
        )

    def list(self) -> list[BoundRepo]:
        """Every bound repo, in ``RepoStore.list`` order (``added_at``, then ``repo_id``)."""
        try:
            return self._store.list()
        except RepoBindingError:
            raise _fail(INTERNAL) from None

    def get(self, repo_id: str) -> BoundRepo:
        """One binding; missing → ``REPO_NOT_BOUND`` (07 §1.3), never ``None`` (V01 D9)."""
        if not isinstance(repo_id, str) or not repo_id:
            raise _fail(INVALID_PARAMS, field="repoId")
        try:
            bound = self._store.get(repo_id)
        except RepoBindingError:
            raise _fail(INTERNAL, field="repoId") from None
        if bound is None:
            raise _fail(REPO_NOT_BOUND, field="repoId")
        return bound

    # -- D04 additions (one PRP op = one method; remote.pr.get needs one PR, not a page walk) -----
    def get_pull_request(self, repo_id: str, number: int) -> PullRequest:
        """One pull request by its number (D04's `remote.pr.get`; G01's `getPullRequest`)."""
        if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
            raise _fail(INVALID_PARAMS, field="number")
        bound = self.get(repo_id)
        adapter = self._read_adapter(bound)
        try:
            return adapter.get_pull_request(number)
        except RemoteError as exc:
            raise self._adapter_error(exc, op="remote.pr.get") from exc

    def update(
        self,
        repo_id: str,
        *,
        review_policy: ReviewPolicy | str | None = None,
        protected_paths: tuple[str, ...] | None = None,
    ) -> BoundRepo:
        """Write the user-managed binding columns (D04's `repo.update`; V01 Q3's update path).

        Only values passed explicitly are written: `RepoBindingStore.bind` preserves the stored
        policy/paths otherwise, which is what makes a rebind non-destructive (V01 D5/D8).
        """
        if not isinstance(repo_id, str) or not repo_id:
            raise _fail(INVALID_PARAMS, field="repoId")
        bound = self.get(repo_id)
        policy = _coerce_review_policy(review_policy) if review_policy is not None else None
        try:
            updated, _ = self._store.bind(
                bound.repo,
                binding=bound.binding,
                review_policy=policy,
                protected_paths=protected_paths,
            )
        except RepoBindingError:
            raise _fail(INTERNAL, field="repoId") from None
        return updated

    def unbind(self, repo_id: str) -> UnbindOutcome:
        """Delete the binding row only (V01 D6); refuse while child rows reference it.

        Never touches a directory, ``.git``, worktree or branch. An unknown id is the idempotent
        ``removed=False`` (07 §2.2's ``{removed:bool}`` shape), not an error.
        """
        if not isinstance(repo_id, str) or not repo_id:
            raise _fail(INVALID_PARAMS, field="repoId")
        try:
            outcome = self._store.unbind(repo_id)
        except RepoBindingError:
            raise _fail(INTERNAL, field="repoId") from None
        if outcome.blocked_by:
            raise _fail(WORKTREE_CONFLICT, field="repoId", detail=", ".join(outcome.blocked_by))
        return outcome

    # -- code reads (one PRP operation each; V01 D7) -------------------------------------------
    def branches(self, repo_id: str) -> tuple[Ref, ...]:
        """Branches then tags via ``listRefs`` (empty tuple for an empty repository)."""
        bound = self.get(repo_id)
        adapter = self._read_adapter(bound)
        try:
            return adapter.list_refs()
        except RemoteError as exc:
            raise self._adapter_error(exc, op="repo.branches") from exc

    def tree(self, repo_id: str, ref: str | None = None) -> tuple[TreeEntry, ...]:
        """The recursive flat tree at ``ref`` (default: :attr:`BoundRepo.default_ref`, V01 D4)."""
        bound = self.get(repo_id)
        adapter = self._read_adapter(bound)
        target = ref if ref is not None else bound.default_ref
        try:
            return adapter.get_tree(target)
        except RemoteError as exc:
            if exc.kind is RemoteErrorKind.NOT_FOUND:
                if self._missing_ref(bound, adapter, target, op="repo.tree") == _EMPTY:
                    return ()
                raise self._ref_error(exc) from exc
            raise self._adapter_error(exc, op="repo.tree") from exc

    def readme(self, repo_id: str, ref: str | None = None) -> Readme | None:
        """The README text at ``ref``; ``None`` is the honest "no README" empty state (V01 D7)."""
        bound = self.get(repo_id)
        adapter = self._read_adapter(bound)
        target = ref if ref is not None else bound.default_ref
        try:
            return adapter.get_readme(target)
        except RemoteError as exc:
            if exc.kind is RemoteErrorKind.NOT_FOUND:
                self._missing_ref(bound, adapter, target, op="repo.readme")
                return None
            raise self._adapter_error(exc, op="repo.readme") from exc

    def file(self, repo_id: str, path: str, ref: str | None = None) -> FileContent:
        """One text file at ``ref``; a missing path at a valid ref is ``INVALID_PARAMS``."""
        bound = self.get(repo_id)
        adapter = self._read_adapter(bound)
        target = ref if ref is not None else bound.default_ref
        try:
            return adapter.get_file(target, path)
        except RemoteError as exc:
            if exc.kind is RemoteErrorKind.NOT_FOUND:
                if self._missing_ref(bound, adapter, target, op="repo.file") == _EMPTY:
                    raise _fail(BAD_REF, field="ref") from exc
                raise _fail(INVALID_PARAMS, field="path") from exc
            raise self._adapter_error(exc, op="repo.file") from exc

    def file_view(
        self,
        repo_id: str,
        path: str,
        ref: str | None = None,
        *,
        max_bytes: int = protocol.FILE_MAX_BYTES,
    ) -> RepoFileView:
        """One file as a view (D07 D1): text, binary, or truncated — never an exception for data.

        The **PRP operation stays the single reader of text**: `adapter.get_file` answers the
        normal case, and its two documented refusals are the only reason this method looks at git
        directly (V01 D7 is about not re-implementing an operation, not about pretending an adapter
        can express an answer it cannot).

        - adapter answers text -> truncate at `max_bytes` and return it;
        - adapter answers `not_found` -> empty repo is `BAD_REF`, otherwise `INVALID_PARAMS`
          (no such file);
        - adapter answers `platform` on a **local** binding -> ask git what the entry *is*: a tree
          is `INVALID_PARAMS`, a blob is binary or the first `max_bytes` of an oversized file;
        - adapter answers `platform` on a **GitHub** binding -> G02 expresses "not a text file" as
          one refusal covering directories and non-UTF-8 alike, so the frame reports `binary:true`.
          The UI never sends a directory (its rows come from `repo.tree`, where `type` is known);
          recorded as a documented limit rather than papered over.
        """
        bound = self.get(repo_id)
        adapter = self._read_adapter(bound)
        target = ref if ref is not None else bound.default_ref
        try:
            content = adapter.get_file(target, path)
        except RemoteError as exc:
            if exc.kind is RemoteErrorKind.NOT_FOUND:
                if self._missing_ref(bound, adapter, target, op="repo.file") == _EMPTY:
                    raise _fail(BAD_REF, field="ref") from exc
                raise _fail(INVALID_PARAMS, field="path") from exc
            if exc.kind is not RemoteErrorKind.PLATFORM:
                raise self._adapter_error(exc, op="repo.file") from exc
            return self._file_view_of_refused_text(bound, path, target, max_bytes)
        text, truncated = _truncate_file_text(content.text, max_bytes)
        return RepoFileView(
            path=content.path,
            ref=target,
            size=len(content.text.encode("utf-8")),
            text=text,
            truncated=truncated,
            binary=False,
        )

    def _file_view_of_refused_text(
        self, bound: BoundRepo, path: str, target: str, max_bytes: int
    ) -> RepoFileView:
        """Classify the `platform` refusal above: binary, too large, or not a file at all."""
        if bound.binding.remote_kind is not RemoteKind.LOCAL:
            # G02: "not UTF-8 text" and "is a directory" share one kind; the honest answer here is
            # the one that is always true of a non-text answer.
            return RepoFileView(
                path=path, ref=target, size=None, text="", truncated=False, binary=True
            )
        root = Path(bound.repo.path)
        try:
            sha = gitops.resolve_commit(root, target)
            info = None if sha is None else gitops.blob_info(root, sha, path)
            if sha is None or info is None:
                raise _fail(INVALID_PARAMS, field="path")
            if info.kind != "blob" or info.size is None:
                raise _fail(INVALID_PARAMS, field="path")
            read = gitops.read_blob(root, sha, path, max_bytes=max_bytes)
        except gitops.GitUnavailableError:
            raise _fail(ADAPTER_UNAVAILABLE, field="repoId") from None
        except gitops.GitTimeoutError:
            raise _fail(INTERNAL, field="repoId") from None
        except gitops.GitOutputUndecodableError:
            raise _fail(NOT_SUPPORTED, field="repoId") from None
        if read is None:  # pragma: no cover - blob_info already proved it is a blob
            raise _fail(INVALID_PARAMS, field="path")
        data, size, truncated = read
        text, binary = _decoded_text(data, truncated=truncated)
        return RepoFileView(
            path=path,
            ref=target,
            size=size,
            text=text,
            truncated=truncated,
            binary=binary,
        )

    def stats(
        self,
        repo_id: str,
        ref: str | None = None,
        *,
        window: int = protocol.STATS_WINDOW_COMMITS,
    ) -> RepoStats:
        """The repository's numbers, read from **local git** (D07 D2), bounded by `window`.

        A GitHub binding is `NOT_SUPPORTED`: the checkout's git is not the remote's history, and
        answering with it would put the same words ("commits", "contributors") on a different
        question. Remote stats need contributor/language operations G01 does not carry.

        An **empty repository** (no refs at all) answers zeroes and nulls — the honest empty state —
        while a bad `ref` on a repository that has refs is `BAD_REF` (V01's shipped classification,
        reused through `_missing_ref`).
        """
        bound = self.get(repo_id)
        if bound.binding.remote_kind is not RemoteKind.LOCAL:
            raise _fail(NOT_SUPPORTED, field="repoId")
        root = Path(bound.repo.path)
        target = ref if ref is not None else bound.default_ref
        adapter = self._read_adapter(bound)
        try:
            sha = gitops.resolve_commit(root, target)
            if sha is None:
                if self._missing_ref(bound, adapter, target, op="repo.stats") == _EMPTY:
                    return RepoStats(
                        ref=target,
                        commits=0,
                        contributors=0,
                        first_commit_at=None,
                        last_commit_at=None,
                        window_commits=0,
                        window_truncated=False,
                        activity=(),
                        files=(),
                        files_truncated=False,
                        last_touched={},
                        last_touched_truncated=False,
                        languages=(),
                        languages_truncated=False,
                    )
                raise _fail(BAD_REF, field="ref")
            count = gitops.commit_count(root, sha)
            walk_text = gitops.log_walk(root, sha, max_commits=window)
            tree_text = gitops.tree_blobs(root, sha)
        except gitops.GitUnavailableError:
            raise _fail(ADAPTER_UNAVAILABLE, field="repoId") from None
        except gitops.GitTimeoutError:
            raise _fail(INTERNAL, field="repoId") from None
        except gitops.GitOutputUndecodableError:
            raise _fail(NOT_SUPPORTED, field="repoId") from None
        # git refused all three reads in the same way: an INFRASTRUCTURE answer, never zeroes.
        if count is None or walk_text is None or tree_text is None:  # pragma: no cover
            raise _fail(INTERNAL, field="repoId")
        try:
            commits = repo_stats.parse_walk(walk_text)
            blobs = repo_stats.parse_tree_blobs(tree_text)
        except repo_stats.StatsParseError:
            # A git output shape this build does not know is a deployment surprise. Reporting
            # zeroes would be a lie about a repository full of commits, so it is an INTERNAL.
            raise _fail(INTERNAL, field="repoId") from None
        files, files_truncated = repo_stats.per_file(commits, max_files=protocol.STATS_FILES_MAX)
        last_touched, last_touched_truncated = repo_stats.last_touch(
            commits, max_paths=protocol.STATS_LAST_TOUCH_MAX
        )
        languages, languages_truncated = repo_stats.languages(
            blobs, max_languages=protocol.STATS_LANGUAGES_MAX
        )
        return RepoStats(
            ref=target,
            commits=count,
            contributors=repo_stats.contributors(commits),
            first_commit_at=self._first_commit_at(root, sha),
            last_commit_at=(commits[0].at if commits else None),
            window_commits=len(commits),
            window_truncated=count > len(commits),
            activity=repo_stats.activity(commits, max_weeks=protocol.STATS_WEEKS_MAX),
            files=files,
            files_truncated=files_truncated,
            last_touched=last_touched,
            last_touched_truncated=last_touched_truncated,
            languages=languages,
            languages_truncated=languages_truncated,
        )

    @staticmethod
    def _first_commit_at(root: Path, sha: str) -> str | None:
        """The root commit's author date (the repository's `firstCommitAt`), or `None`."""
        try:
            root_sha = gitops.root_commit(root, sha)
            meta = None if root_sha is None else gitops.commit_meta(root, root_sha)
        except gitops.GIT_ERRORS:  # pragma: no cover - the same errors the caller already maps
            return None
        if meta is None:
            return None
        try:
            return repo_stats.iso_date(meta[0])
        except repo_stats.StatsParseError:  # pragma: no cover - git always prints ISO-8601
            return None

    def commits(
        self, repo_id: str, ref: str | None = None, cursor: str | None = None
    ) -> Page[Commit]:
        """One page of commits reachable from ``ref`` (G01 cursor; empty page for empty repos)."""
        bound = self.get(repo_id)
        adapter = self._read_adapter(bound)
        target = ref if ref is not None else bound.default_ref
        try:
            return adapter.list_commits(target, cursor)
        except RemoteError as exc:
            if exc.kind is RemoteErrorKind.NOT_FOUND:
                if self._missing_ref(bound, adapter, target, op="repo.commits") == _EMPTY:
                    return Page.empty()
                raise self._ref_error(exc) from exc
            raise self._adapter_error(exc, op="repo.commits", cursor=cursor is not None) from exc

    def pull_requests(
        self,
        repo_id: str,
        state: PullRequestState | None = None,
        cursor: str | None = None,
    ) -> Page[PullRequest]:
        """PR page through the adapter; a local repository honestly has an empty one (G06 D11)."""
        bound = self.get(repo_id)
        adapter = self._read_adapter(bound)
        try:
            return adapter.list_pull_requests(state, cursor)
        except RemoteError as exc:
            raise self._adapter_error(
                exc, op="repo.pull_requests", cursor=cursor is not None
            ) from exc

    def forks(self, repo_id: str, cursor: str | None = None) -> Page[ForkSummary]:
        """One page of forks (G08 D1's optional read) — only when the capability is declared.

        The capability question is **not** answered here: `repo.forks` reads G02 D6's declared
        platform set through `declared_capabilities` and never calls this method for a binding that
        does not advertise ``forks_read`` (a local checkout therefore runs no git command and makes
        no request, G08 D4). What remains is the plain read, shaped exactly like ``commits`` /
        ``issues``: the adapter gates itself again (G08 D5) and every PRP failure is projected onto
        an existing 07 §1.3 code.
        """
        bound = self.get(repo_id)
        adapter = self._read_adapter(bound)
        try:
            return adapter.list_forks(cursor)
        except RemoteError as exc:
            raise self._adapter_error(exc, op="repo.forks", cursor=cursor is not None) from exc

    def issues(
        self,
        repo_id: str,
        state: IssueState | None = None,
        cursor: str | None = None,
    ) -> Page[Issue]:
        """Issue page through the adapter; empty for a local repository, never fabricated."""
        bound = self.get(repo_id)
        adapter = self._read_adapter(bound)
        try:
            return adapter.list_issues(state, cursor)
        except RemoteError as exc:
            raise self._adapter_error(exc, op="repo.issues", cursor=cursor is not None) from exc

    # -- capability-gated writes (prove the honest refusal; G04 lifts GitHub's) ----------------
    def post_comment(self, repo_id: str, number: int, body: str, marker: MarkerEnvelope) -> Comment:
        """Post a PR comment; refused before any request when the adapter lacks ``comment``."""
        bound = self.get(repo_id)
        try:
            writer = self._write_surface(
                bound, op="repo.comment.post", capability=Capability.COMMENT, method="post_comment"
            )
            return writer.post_comment(number, body, marker)
        except RemoteError as exc:
            raise self._adapter_error(exc, op="repo.comment.post") from exc

    def create_pull_request(self, repo_id: str, params: CreatePullRequestInput) -> PullRequest:
        """Open a PR; refused before any request without the ``pull_request`` capability."""
        bound = self.get(repo_id)
        try:
            writer = self._write_surface(
                bound,
                op="repo.pr.create",
                capability=Capability.PULL_REQUEST,
                method="create_pull_request",
            )
            return writer.create_pull_request(params)
        except RemoteError as exc:
            raise self._adapter_error(exc, op="repo.pr.create") from exc

    def submit_review(self, repo_id: str, number: int, event: ReviewEvent, body: str) -> Review:
        """Submit a review; refused before any request without the ``review`` capability.

        The app-facing signature stays ``(number, event, body)`` (the RPC shape U31 will wire); the
        adapter takes a ``ReviewSubmission`` value object (G08 D3), so this seam builds it. ``body``
        is the reviewer's text as typed: the marker is the caller's job (G08 D6).
        """
        bound = self.get(repo_id)
        try:
            writer = self._write_surface(
                bound,
                op="repo.review.submit",
                capability=Capability.REVIEW_WRITE,
                method="submit_review",
            )
            return writer.submit_review(number, ReviewSubmission(event=event, body=body))
        except RemoteError as exc:
            raise self._adapter_error(exc, op="repo.review.submit") from exc

    # -- bind internals ------------------------------------------------------------------------
    def _local_root(self, target: Path) -> Path:
        """Validate with the real adapter, then return the root to persist (S3 D2, G06 D4)."""
        gitops.git_executable()  # missing git is ADAPTER_UNAVAILABLE, not a platform failure
        try:
            adapter = self._local_factory(str(target))
            adapter.get_repo()
        except RemoteError as exc:
            raise self._bind_error(exc, kind=RemoteKind.LOCAL) from exc
        if gitops.is_worktree_root(target):
            return target
        bare = gitops.bare_root(target)
        if bare is not None:
            return bare
        root = gitops.repo_root(target)
        if root is None:  # pragma: no cover - the adapter already proved it is a repository
            raise _fail(NOT_A_REPO, field="path")
        return root

    def _repo_entity(self, root: Path) -> Repo:
        """The S3/S3.5 ``Repo`` entity for a validated root (identity = path, never origin)."""
        origin = gitops.origin_url(root)
        return Repo(
            repo_id=repo_id(str(root)),
            path=str(root),
            origin_url=origin,
            default_branch=gitops.default_branch(root),
            added_at=self._clock(),
            origin_hash=origin_hash(origin),
        )

    def _github_binding(self, repo: Repo) -> RepoBinding:
        """Probe the GitHub side and build the stored binding (D2/D3)."""
        if repo.origin_url is None:
            raise _fail(NOT_SUPPORTED, field="path")
        normalized = normalize_origin(repo.origin_url)
        host, _, rest = normalized.partition("/")
        owner, _, name = rest.partition("/")
        if host.lower() != "github.com" or not owner or not name:
            raise _fail(NOT_SUPPORTED, field="path")
        try:
            adapter = self._github_factory(owner, name)
            remote = adapter.get_repo()
        except RemoteError as exc:
            raise self._bind_error(exc, kind=RemoteKind.GITHUB) from exc
        return RepoBinding(
            remote_kind=RemoteKind.GITHUB,
            remote_owner=owner,
            remote_name=name,
            remote_id=remote.id,
            default_remote_branch=remote.default_branch,
        )

    # -- read internals ------------------------------------------------------------------------
    def _reader(self, bound: BoundRepo) -> RepoReadAdapter:
        """Pick the read adapter by the **stored** kind (D2); the choice is never inferred."""
        if bound.binding.remote_kind is RemoteKind.GITHUB:
            owner = bound.binding.remote_owner
            name = bound.binding.remote_name
            if not owner or not name:  # pragma: no cover - bind always stores both
                raise _fail(INTERNAL, field="repoId")
            return self._github_factory(owner, name)
        return self._local_factory(bound.repo.path)

    def _write_surface(
        self, bound: BoundRepo, *, op: str, capability: Capability, method: str
    ) -> _WriteSurface:
        """Resolve the writer only after the adapter advertises ``capability`` (D10).

        The gate is G01's own ``require_capability`` fact source, so "not declared" means "not
        implemented" and raises ``forbidden`` **before** any request — the service never acts as a
        second capability table. After the gate, the call is a plain forward to the adapter
        (``LocalGitAdapter`` refuses its three writes; GitHub's arrive with G04).
        """
        reader = self._read_adapter(bound)
        require_capability(reader.get_repo().capabilities, capability, op=op)
        writer: object = (
            self._local_factory(bound.repo.path)
            if bound.binding.remote_kind is RemoteKind.LOCAL
            else reader
        )
        if not callable(getattr(writer, method, None)):
            raise _fail(INTERNAL, field="repoId")
        return cast("_WriteSurface", writer)

    def _read_adapter(self, bound: BoundRepo) -> RepoReadAdapter:
        """The adapter for a read, after the bound local path is proven usable (V01 D7)."""
        if bound.binding.remote_kind is RemoteKind.LOCAL:
            try:
                usable = gitops.is_usable_repo(Path(bound.repo.path))
            except gitops.GitUnavailableError:
                raise _fail(ADAPTER_UNAVAILABLE, field="repoId") from None
            except gitops.GitTimeoutError:
                raise _fail(INTERNAL, field="repoId") from None
            except gitops.GitOutputUndecodableError:
                raise _fail(NOT_SUPPORTED, field="repoId") from None
            if not usable:
                raise _fail(REPO_NOT_BOUND, field="repoId")
        return self._reader(bound)

    def _missing_ref(
        self, bound: BoundRepo, adapter: RepoReadAdapter, target: str, *, op: str
    ) -> str:
        """Classify an adapter ``not_found`` on a ref-addressed read (V01 D7).

        Returns ``"empty"`` when the repository has **no refs at all** (the honest empty-repository
        state), ``"present"`` when the requested ref exists (so the op's ``not_found`` means "no
        such file/README/commit"), and raises ``BAD_REF`` when the ref is genuinely missing —
        including a default branch that was renamed or deleted after the bind (boundary B6).
        """
        try:
            refs = adapter.list_refs()
        except RemoteError as exc:
            raise self._adapter_error(exc, op=f"{op}.refs") from exc
        if not refs:
            return _EMPTY
        names = {item.name for item in refs}
        if target == "HEAD" or target in names:
            return _PRESENT
        raise _fail(BAD_REF, field="ref")

    # -- error projection ----------------------------------------------------------------------
    def _ref_error(self, exc: RemoteError) -> RepoServiceError:
        """A ``not_found`` whose ref was proven present is a data anomaly, not a bad ref."""
        return _fail(BAD_REF, field="ref", retryable=exc.retryable, kind=exc.kind)

    def _bind_error(self, exc: RemoteError, *, kind: RemoteKind) -> RepoServiceError:
        """Project an adapter failure during bind (D9): local ``not_found`` is ``NOT_A_REPO``."""
        if exc.kind is RemoteErrorKind.NOT_FOUND:
            code = NOT_A_REPO if kind is RemoteKind.LOCAL else REPO_NOT_BOUND
            return _fail(code, field="path", retryable=exc.retryable, kind=exc.kind)
        return _fail(
            exc.app_code,
            field="path",
            retryable=exc.retryable,
            kind=exc.kind,
        )

    def _adapter_error(
        self, exc: RemoteError, *, op: str, cursor: bool = False
    ) -> RepoServiceError:
        """Project a read/write adapter failure (D9): cursor conflicts are ``INVALID_PARAMS``."""
        if cursor and exc.kind is RemoteErrorKind.CONFLICT:
            return _fail(INVALID_PARAMS, field="cursor", retryable=False, kind=exc.kind)
        return _fail(exc.app_code, retryable=exc.retryable, kind=exc.kind)


__all__ = [
    "ADAPTER_UNAVAILABLE",
    "ALREADY_EXISTS",
    "BAD_CWD",
    "BAD_REF",
    "BUSY",
    "INTERNAL",
    "INVALID_PARAMS",
    "NOT_A_REPO",
    "NOT_SUPPORTED",
    "PERMISSION_DENIED",
    "REPO_NOT_BOUND",
    "WORKTREE_CONFLICT",
    "GitHubAdapterFactory",
    "LocalAdapterFactory",
    "RepoFileView",
    "RepoService",
    "RepoServiceError",
    "RepoStats",
]
