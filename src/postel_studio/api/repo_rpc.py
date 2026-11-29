"""D04 handler group 2: `repo.*` over V01's repo service (spec D15).

`repo.list` / `repo.branches` / `repo.diff` and the **local** `repo.bind` stay exactly the shipped
M3 handlers; this module adds the methods doc 18 §5 names on top of the V01 service
(`repo.get/tree/readme/commits/update/unbind`) and the explicit `remoteKind` branch of `repo.bind`
(V01 D2's "the kind is explicit, never sniffed" — D04 is the slice that exposes it).

Caps are applied here, not in the adapter: the repo tree/README/commit page caps are **protocol**
limits (doc 18 §5), so an over-limit read is truncated with a flag rather than silently grown.
Reads never cache (06 §8): every call asks V01/V01's adapter again.
"""

from __future__ import annotations

from typing import Final, Protocol

from postel_studio.api import frames
from postel_studio.api.protocol_errors import guarded
from postel_studio.domain import protocol
from postel_studio.domain.repos import (
    BindOutcome,
    BoundRepo,
    RemoteKind,
    ReviewPolicy,
    UnbindOutcome,
)
from postel_studio.remote import Commit, Page, Readme, TreeEntry
from postel_studio.remote.github.adapter import GITHUB_PLATFORM_CAPABILITIES
from postel_studio.remote.types import READ_ONLY_CAPABILITIES, Capabilities
from postel_studio.repo_service import RepoServiceError

INVALID_PARAMS: Final = frames.INVALID_PARAMS
INTERNAL: Final = frames.INTERNAL
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"
BAD_REF: Final = "BAD_REF"
WORKTREE_CONFLICT: Final = "WORKTREE_CONFLICT"

MSG_INVALID_REPO_ID: Final = "repoId 参数缺失或不是字符串"
MSG_REPO_NOT_BOUND: Final = "仓库未绑定"
MSG_INVALID_REF: Final = "ref 参数不合法"
MSG_INVALID_KIND: Final = "remoteKind 必须是 local 或 github"
MSG_INVALID_POLICY: Final = "reviewPolicy 必须是 auto、assisted 或 manual"
MSG_ADAPTER: Final = "仓库读取失败"


def _fail(code: str, message: str) -> frames.FrameError:
    return frames.FrameError(code, message)


def project_service_error(exc: RepoServiceError) -> frames.FrameError:
    """V01's typed error → the frame's registered code (verbatim; no new code is invented)."""
    return _fail(exc.code, exc.message)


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


class LegacyRepoApi(Protocol):
    """The shipped M3 `RepositoryService.bind` D04 delegates the local path to (spec D15)."""

    def bind(self, params: dict[str, object]) -> dict[str, object]: ...


@guarded
class RepoRpc:
    """`repo.get/tree/readme/commits/update/unbind` + the `remoteKind` branch of `repo.bind`."""

    def __init__(self, service: RepoServiceLike, legacy: LegacyRepoApi) -> None:
        self._service = service
        self._legacy = legacy

    def get(self, params: dict[str, object]) -> dict[str, object]:
        bound = self._require(params)
        return protocol.repo_payload(bound, declared_capabilities(bound))

    def bind(self, params: dict[str, object]) -> dict[str, object]:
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

    def unbind(self, params: dict[str, object]) -> dict[str, object]:
        repo_id = protocol.require_id(params, "repoId")
        try:
            outcome = self._service.unbind(repo_id)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        return {"removed": outcome.removed, "repoId": repo_id}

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

    def tree(self, repo_id: str, ref: str | None = None) -> tuple[TreeEntry, ...]: ...

    def readme(self, repo_id: str, ref: str | None = None) -> Readme | None: ...

    def commits(
        self, repo_id: str, ref: str | None = None, cursor: str | None = None
    ) -> Page[Commit]: ...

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


__all__ = [
    "LegacyRepoApi",
    "RepoRpc",
    "declared_capabilities",
    "project_service_error",
]
