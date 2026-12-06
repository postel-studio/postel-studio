"""D04 handler group 2: `repo.*` over V01's repo service (spec D15).

`repo.list` / `repo.branches` / `repo.diff` and the **local** `repo.bind` stay exactly the shipped
M3 handlers; this module adds the methods doc 18 §5 names on top of the V01 service
(`repo.get/tree/readme/commits/update/unbind`) and the explicit `remoteKind` branch of `repo.bind`
(V01 D2's "the kind is explicit, never sniffed" — D04 is the slice that exposes it).

Caps are applied here, not in the adapter: the repo tree/README/commit page caps are **protocol**
limits (doc 18 §5), so an over-limit read is truncated with a flag rather than silently grown.
Reads never cache (06 §8): every call asks V01/V01's adapter again.

D07 adds the two reads the repo views still lacked: `repo.file` (one file as a **view** — text,
binary or truncated, never an exception for data) and `repo.stats` (the Insights numbers, read from
local git through V01's service). Both delegate to `RepoService`, so the frame layer still owns
nothing but the parameter contract and the camelCase boundary.
"""

from __future__ import annotations

from typing import Final, Protocol

from postel_studio.api import frames
from postel_studio.api.protocol_errors import guarded
from postel_studio.api.roles import BotRoleLookup, require_manager
from postel_studio.domain import protocol
from postel_studio.domain.repos import (
    BindOutcome,
    BoundRepo,
    InspectOutcome,
    RemoteKind,
    ReviewPolicy,
    UnbindOutcome,
)
from postel_studio.native_dialog import PickResult
from postel_studio.remote import (
    Commit,
    ForkSummary,
    Page,
    Readme,
    Review,
    ReviewEvent,
    TreeEntry,
)
from postel_studio.remote.errors import RemoteErrorKind
from postel_studio.remote.github.adapter import GITHUB_PLATFORM_CAPABILITIES
from postel_studio.remote.types import READ_ONLY_CAPABILITIES, Capabilities, Capability
from postel_studio.repo_service import RepoFileView, RepoServiceError, RepoStats
from postel_studio.security.redact import redact_url

INVALID_PARAMS: Final = frames.INVALID_PARAMS
NOT_SUPPORTED: Final = protocol.NOT_SUPPORTED
INTERNAL: Final = frames.INTERNAL
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"
BAD_REF: Final = "BAD_REF"
WORKTREE_CONFLICT: Final = "WORKTREE_CONFLICT"
REMOTE_AUTH: Final = protocol.REMOTE_AUTH

MSG_INVALID_REPO_ID: Final = "repoId 参数缺失或不是字符串"
MSG_REPO_NOT_BOUND: Final = "仓库未绑定"
MSG_INVALID_REF: Final = "ref 参数不合法"
MSG_INVALID_KIND: Final = "remoteKind 必须是 local 或 github"
MSG_INVALID_POLICY: Final = "reviewPolicy 必须是 auto、assisted 或 manual"
MSG_ADAPTER: Final = "仓库读取失败"
MSG_INVALID_NUMBER: Final = "number 参数必须是正整数"
MSG_INVALID_EVENT: Final = "event 必须是 approve、request_changes 或 comment"
MSG_BODY_REQUIRED: Final = "request_changes / comment 必须写评审正文"
MSG_REMOTE_AUTH: Final = "远程账号需要重新授权"


def _fail(code: str, message: str) -> frames.FrameError:
    return frames.FrameError(code, message)


def project_service_error(exc: RepoServiceError) -> frames.FrameError:
    """V01's typed error → the frame's registered code (verbatim; no new code is invented)."""
    return _fail(exc.code, exc.message)


def project_review_error(exc: RepoServiceError) -> frames.FrameError:
    """U31's projection for the **remote write**: a bad credential says "re-connect", not "no
    rights".

    `remote.pr.create` / `remote.comment.post` already split `auth` out as `REMOTE_AUTH`
    (`remote_rpc.project_service_error`); a review is the same kind of remote write, so it gets the
    same sentence. Everything else keeps V01's verbatim code — no new vocabulary (G08 D7).
    """
    if exc.kind is RemoteErrorKind.AUTH:
        return _fail(REMOTE_AUTH, MSG_REMOTE_AUTH)
    return project_service_error(exc)


def declared_capabilities(bound: BoundRepo) -> tuple[str, ...]:
    """The capability strings a `repo.get` caller may rely on.

    Reads the **declared** platform capability set (G02 D6's `GITHUB_PLATFORM_CAPABILITIES` for a
    GitHub binding, PRP's `READ_ONLY_CAPABILITIES` for local) instead of probing the adapter: the
    read paths already gate themselves, and probing a GitHub adapter here would construct the
    vault/transport just to answer a listing.
    """
    capabilities: Capabilities = (
        GITHUB_PLATFORM_CAPABILITIES
        if bound.binding.remote_kind is RemoteKind.GITHUB
        else READ_ONLY_CAPABILITIES
    )
    return tuple(sorted(capability.value for capability in capabilities))


class DirectoryPickerLike(Protocol):
    """`native_dialog.DirectoryPicker`'s one method (structural, so tests pass a fake)."""

    def pick(self) -> PickResult: ...


class LegacyRepoApi(Protocol):
    """The shipped M3 `RepositoryService.bind` D04 delegates the local path to (spec D15)."""

    def bind(self, params: dict[str, object]) -> dict[str, object]: ...


@guarded
class RepoRpc:
    """`repo.get/tree/readme/commits/update/unbind` + the `remoteKind` branch of `repo.bind`."""

    def __init__(
        self,
        service: RepoServiceLike,
        legacy: LegacyRepoApi,
        *,
        bots: BotRoleLookup | None = None,
        picker: DirectoryPickerLike | None = None,
    ) -> None:
        self._service = service
        self._legacy = legacy
        # U15 D1: the folder chooser is injected so tests never spawn a dialog, and so a build
        # without one answers `NOT_SUPPORTED` instead of pretending the feature exists.
        self._picker = picker
        # D09: repo binding is an administrative act. The lookup is optional so existing tests
        # keep their construction; a Bot actor is still refused when it is absent (fail closed).
        self._bots = bots

    def get(self, params: dict[str, object]) -> dict[str, object]:
        bound = self._require(params)
        return protocol.repo_payload(bound, declared_capabilities(bound))

    def inspect(self, params: dict[str, object]) -> dict[str, object]:
        """`repo.inspect {path}` (U15 D2): what is at this path — read-only, never `NOT_A_REPO`.

        A dialog's path field is being typed into, so "not a repo yet" is data, not a failure. The
        answer carries the corrected root (a pasted subdirectory reports the repository root), the
        detected origin (redacted: it can carry credentials, C05) and the default branch.
        """
        raw = protocol.require_text(params, "path", max_chars=4096, allow_empty=True)
        outcome = self._service.inspect(raw)
        return {
            "exists": outcome.exists,
            "isRepo": outcome.is_repo,
            "root": outcome.root,
            "name": outcome.name,
            "originUrl": redact_url(outcome.origin_url) if outcome.origin_url else None,
            "defaultBranch": outcome.default_branch,
            "alreadyBound": outcome.already_bound,
            "reason": outcome.reason,
        }

    def pick(self, params: dict[str, object]) -> dict[str, object]:
        """`repo.pick`: ask the OS for a folder (U15 D1) — the page cannot get an absolute path.

        Three answers, and the difference matters: a path, a **cancel** (an `ok` frame with no
        path — the user changed their mind, that is not an error), or a reason there is no dialog
        here (`NOT_SUPPORTED` on a headless machine or with no chooser installed).
        """
        del params  # no parameters: one dialog, no title override, nothing to inject
        if self._picker is None:
            raise _fail(NOT_SUPPORTED, "这个内核没有配置文件夹选择器")
        result = self._picker.pick()
        if result.error is not None:
            raise _fail(result.error, result.detail)
        return {"path": result.path, "cancelled": result.cancelled}

    def bind(self, params: dict[str, object], *, actor: str | None = None) -> dict[str, object]:
        require_manager(actor, bots=self._bots)
        kind = params.get("remoteKind")
        if kind is not None and kind not in ("local", "github"):
            raise _fail(INVALID_PARAMS, MSG_INVALID_KIND)
        if params.get("repoId") is not None:  # pragma: no cover - defensive, not a documented param
            raise _fail(INVALID_PARAMS, "repo.bind 不接受 repoId")
        if kind is None:
            return self._legacy.bind(params)
        path = protocol.require_text(params, "path", max_chars=4096)
        policy = protocol.require_review_policy(params)
        if kind == "local":
            payload = self._legacy.bind(params)
            repo_id = payload.get("repoId")
            if isinstance(repo_id, str) and policy is not None:
                try:
                    self._service.update(repo_id, review_policy=ReviewPolicy(policy))
                except RepoServiceError as exc:
                    raise project_service_error(exc) from None
                bound = self._service.get(repo_id)
                return protocol.repo_payload(bound, declared_capabilities(bound))
            return payload
        try:
            outcome = self._service.bind(path, remote_kind=RemoteKind.GITHUB, review_policy=policy)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        return protocol.repo_payload(outcome.repo, declared_capabilities(outcome.repo))

    def tree(self, params: dict[str, object]) -> dict[str, object]:
        bound = self._require(params)
        ref = protocol.require_ref(params)
        try:
            entries = self._service.tree(bound.repo_id, ref)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        truncated = len(entries) > protocol.TREE_MAX_ENTRIES
        payload = [_tree_entry(entry) for entry in entries[: protocol.TREE_MAX_ENTRIES]]
        return {"entries": payload, "truncated": truncated}

    def readme(self, params: dict[str, object]) -> dict[str, object] | None:
        bound = self._require(params)
        ref = protocol.require_ref(params)
        try:
            readme = self._service.readme(bound.repo_id, ref)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        return None if readme is None else _readme_payload(readme)

    def commits(self, params: dict[str, object]) -> dict[str, object]:
        bound = self._require(params)
        ref = protocol.require_ref(params)
        cursor = protocol.optional_text(params, "cursor", max_chars=4096)
        try:
            page = self._service.commits(bound.repo_id, ref, cursor)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        return {
            "commits": [_commit_payload(commit) for commit in page.items],
            "nextCursor": page.next_cursor,
        }

    def forks(self, params: dict[str, object]) -> dict[str, object]:
        """`repo.forks {repoId, cursor?}` — the Insights Forks subpage (U04-S44).

        `capability` is the read's own account of whether it happened: ``"forks_read"`` when the
        binding declares G08's optional-read flag and the page was really read, ``null`` when it
        does not — and in that case the adapter is **not called at all** (no git command, no
        HTTP request; G08 D4's "answerable without calling"). The empty list in that answer is
        therefore not a claim that the repository has no forks: one nullable string distinguishes
        "unsupported" from "supported and empty", and there is no second boolean to disagree with
        it (spec `docs/design/issues/U04s44-forks.md` D1/D2).
        """
        bound = self._require(params)
        cursor = protocol.optional_text(params, "cursor", max_chars=4096)
        capability = Capability.FORKS_READ.value
        if capability not in declared_capabilities(bound):
            return {"forks": [], "nextCursor": None, "capability": None}
        try:
            page = self._service.forks(bound.repo_id, cursor)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        return {
            "forks": [_fork_payload(fork) for fork in page.items],
            "nextCursor": page.next_cursor,
            "capability": capability,
        }

    def file(self, params: dict[str, object]) -> dict[str, object]:
        """`repo.file {repoId, ref?, path}` — one file at a ref (D07 D1).

        A binary file is an `ok` answer with `binary:true` and an empty `text`: the row exists and
        the page has to be able to say so. Only a *missing* path (or a directory) is
        `INVALID_PARAMS`, and only a *missing ref* is `BAD_REF` — V01's shipped classification.
        """
        bound = self._require(params)
        path = protocol.require_repo_path(params)
        ref = protocol.require_ref(params)
        try:
            view = self._service.file_view(bound.repo_id, path, ref)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        # The service caps the *bytes read*; the frame caps what one response may carry (raw and
        # JSON-escaped — a text full of control characters expands six-fold). Both caps are real,
        # so the flag is the union: either cut means `truncated:true`.
        text, cut_here = protocol.bounded_view_text(view.text)
        return {
            "path": view.path,
            "ref": view.ref,
            "size": view.size,
            "text": text,
            "bytes": len(text.encode("utf-8")),
            "truncated": view.truncated or cut_here,
            "binary": view.binary,
            "encoding": view.encoding,
        }

    def stats(self, params: dict[str, object]) -> dict[str, object]:
        """`repo.stats {repoId, ref?}` — the bounded numbers Insights renders (D07 D2).

        `window` is part of the payload on purpose: every figure except `commits` describes that
        walk, so the page can label it (`Contributors` in the window) instead of implying a
        global truth the read never computed.
        """
        bound = self._require(params)
        ref = protocol.require_ref(params)
        try:
            stats = self._service.stats(bound.repo_id, ref)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        return {
            "ref": stats.ref,
            "commits": stats.commits,
            "contributors": stats.contributors,
            "firstCommitAt": stats.first_commit_at,
            "lastCommitAt": stats.last_commit_at,
            "window": {
                "commits": stats.window_commits,
                "truncated": stats.window_truncated,
            },
            "activity": [dict(item) for item in stats.activity],
            "files": [dict(item) for item in stats.files],
            "filesTruncated": stats.files_truncated,
            "lastTouched": {path: dict(entry) for path, entry in stats.last_touched.items()},
            "lastTouchedTruncated": stats.last_touched_truncated,
            "languages": [dict(item) for item in stats.languages],
            "languagesTruncated": stats.languages_truncated,
        }

    def update(self, params: dict[str, object]) -> dict[str, object]:
        bound = self._require(params)
        policy = protocol.require_review_policy(params)
        protected = protocol.require_protected_paths(params)
        if policy is None and protected is None:
            return protocol.repo_payload(bound, declared_capabilities(bound))
        if protected is not None and not protected:
            raise _fail(INVALID_PARAMS, "protectedPaths 不能为空数组（空数组表示未自定义）")
        try:
            updated = self._service.update(
                bound.repo_id,
                review_policy=ReviewPolicy(policy) if policy is not None else None,
                protected_paths=tuple(protected) if protected is not None else None,
            )
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        return protocol.repo_payload(updated, declared_capabilities(updated))

    def unbind(self, params: dict[str, object], *, actor: str | None = None) -> dict[str, object]:
        require_manager(actor, bots=self._bots)
        # 07 §1.2's unknown-id rule (C11 / D06 F5): a frame that names an id nobody bound answers
        # the module's registered not-found code. `RepoService.unbind`'s idempotent `removed=False`
        # stays a **service** contract (V01 D6); at the frame boundary an unknown id is not "nothing
        # to remove", it is a repo that does not exist — exactly what `repo.get` answers.
        self._require(params)
        repo_id = protocol.require_id(params, "repoId")
        try:
            outcome = self._service.unbind(repo_id)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        return {"removed": outcome.removed, "repoId": repo_id}

    # -- U31: the remote PR review write -------------------------------------------------------
    def submit_review(self, params: dict[str, object]) -> dict[str, object]:
        """`repo.review.submit {repoId, number, event, body?}` — approve / request changes (U31).

        The plan calls it `repo.submit-review`; a hyphen is not a legal method token (07 §1.4's
        shape), and `repo.review.submit` is already this operation's name inside the service
        (`RepoService.submit_review` passes `op="repo.review.submit"`), beside its shipped siblings
        `repo.comment.post` and `repo.pr.create`.

        **The body is the reviewer's text, carried verbatim.** The Bot marker is the caller's to
        append (G08 D6) and this caller appends **none**: a remote review is a human judgement, not
        a Bot act, so no marker may claim it. Marker-shaped text a human types is passed through
        unchanged — the read side only honours markers on `trusted = 1` rows (G05), which this write
        does not create.

        `request_changes` / `comment` require a body (U31 D2): an unactionable change request is
        refused here, before the adapter, so no request is spent. `approve` may be empty.
        """
        bound = self._require(params)
        number = _require_number(params)
        event = _require_review_event(params)
        body = protocol.optional_text(params, "body", max_chars=protocol.MESSAGE_MAX_CHARS)
        if event is not ReviewEvent.APPROVE and body is None:
            raise _fail(INVALID_PARAMS, MSG_BODY_REQUIRED)
        try:
            review = self._service.submit_review(
                bound.repo_id, number, event, body if body is not None else ""
            )
        except RepoServiceError as exc:
            raise project_review_error(exc) from None
        return _review_payload(bound.repo_id, number, review)

    def _require(self, params: dict[str, object]) -> BoundRepo:
        repo_id = protocol.require_id(params, "repoId")
        try:
            return self._service.get(repo_id)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None


class RepoServiceLike(Protocol):
    """The subset of V01's service D04 uses (structural, so tests can pass the real service)."""

    def get(self, repo_id: str) -> BoundRepo: ...

    def bind(
        self,
        path: str,
        *,
        remote_kind: RemoteKind | str = RemoteKind.LOCAL,
        review_policy: ReviewPolicy | str | None = None,
    ) -> BindOutcome: ...

    def inspect(self, raw_path: str) -> InspectOutcome: ...

    def tree(self, repo_id: str, ref: str | None = None) -> tuple[TreeEntry, ...]: ...

    def readme(self, repo_id: str, ref: str | None = None) -> Readme | None: ...

    def commits(
        self, repo_id: str, ref: str | None = None, cursor: str | None = None
    ) -> Page[Commit]: ...

    def forks(self, repo_id: str, cursor: str | None = None) -> Page[ForkSummary]: ...

    def file_view(
        self, repo_id: str, path: str, ref: str | None = None, *, max_bytes: int = ...
    ) -> RepoFileView: ...

    def stats(self, repo_id: str, ref: str | None = None, *, window: int = ...) -> RepoStats: ...

    def submit_review(self, repo_id: str, number: int, event: ReviewEvent, body: str) -> Review: ...

    def update(
        self,
        repo_id: str,
        *,
        review_policy: ReviewPolicy | str | None = None,
        protected_paths: tuple[str, ...] | None = None,
    ) -> BoundRepo: ...

    def unbind(self, repo_id: str) -> UnbindOutcome: ...


def _tree_entry(entry: TreeEntry) -> dict[str, object]:
    return {
        "path": entry.path,
        "type": entry.type.value,
        "sha": entry.sha,
        "size": entry.size,
    }


def _truncate_readme(text: str) -> tuple[str, bool]:
    encoded = text.encode("utf-8")
    if len(encoded) <= protocol.README_MAX_BYTES:
        return text, False
    return encoded[: protocol.README_MAX_BYTES].decode("utf-8", "ignore"), True


def _readme_payload(readme: Readme) -> dict[str, object]:
    text, truncated = _truncate_readme(readme.text)
    return {"path": readme.path, "text": text, "truncated": truncated}


def _commit_payload(commit: Commit) -> dict[str, object]:
    return {
        "sha": commit.sha,
        "message": commit.message,
        "author": {"login": commit.author.login, "displayName": commit.author.display_name},
        "date": commit.date,
        "parents": list(commit.parents),
    }


def _fork_payload(fork: ForkSummary) -> dict[str, object]:
    """G08 D2's five fields in camelCase — the PRP shape, never GitHub's fork payload."""
    return {
        "id": fork.id,
        "owner": fork.owner,
        "name": fork.name,
        "url": fork.url,
        "createdAt": fork.created_at,
    }


def _review_payload(repo_id: str, number: int, review: Review) -> dict[str, object]:
    """U31 D3: the normalised ``Review`` + the request key; **no** invented ``url``.

    PRP's ``Review`` has no url field (17 §2, G08 D3), and a field no adapter can fill honestly is
    worse than its absence. The page reports ``state`` + ``reviewId``; a later read slice that adds
    ``Review.url`` extends this payload additively.
    """
    return {
        "repoId": repo_id,
        "number": number,
        "reviewId": review.id,
        "state": review.state.value,
        "author": review.author.login,
        "body": review.body,
        "submittedAt": review.submitted_at,
    }


def _require_number(params: dict[str, object]) -> int:
    """A positive integer PR number; ``bool`` is not an int here (``True`` is not PR #1)."""
    value = params.get("number")
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise _fail(INVALID_PARAMS, MSG_INVALID_NUMBER)
    return value


def _require_review_event(params: dict[str, object]) -> ReviewEvent:
    """The closed ``ReviewEvent`` set; anything else is refused, never forwarded to the adapter."""
    value = params.get("event")
    if not isinstance(value, str):
        raise _fail(INVALID_PARAMS, MSG_INVALID_EVENT)
    try:
        return ReviewEvent(value)
    except ValueError:
        raise _fail(INVALID_PARAMS, MSG_INVALID_EVENT) from None


__all__ = [
    "LegacyRepoApi",
    "RepoRpc",
    "declared_capabilities",
    "project_review_error",
    "project_service_error",
]
