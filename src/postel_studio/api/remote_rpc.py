"""D04 handler group 3: `remote.*` over G02/G04 + the D04a account store (spec D16).

Two rules make this module small and honest:

* **No auth re-implementation.** `remote.account.connect` validates the PAT through G02's
  `GitHubService.connect_with_pat` (which validates against `GET /user`, writes the vault and the
  token-free account file). D04 then mirrors the token-free file into `remote_accounts` (the D04a
  store) and reads the DB from then on — one read path, per D04a's "the DB row is a mirror".
* **No write re-implementation.** PR create and comment post go through V01's PRP path
  (`RepoService.create_pull_request` / `post_comment`), which capability-gates inside the adapter.
  A local repo's write therefore answers the registered `PERMISSION_DENIED` instead of pretending.

D07 adds `remote.issue.list`: G01's `listIssues` existed from the first adapter release and was
never exposed as a frame, which is why the repo view's Issues tab could not read anything. It goes
through V01's service like every other remote read (`RepoService.issues`), so the capability
gating, the cursor rules and the honest-empty behaviour of a local repository are the shipped ones
— this module only maps the payload and the caps.

`REMOTE_AUTH` is the one new code here (D14): a **remote** credential problem is not "you lack
permissions on this repo" (`PERMISSION_DENIED`), and the client's next step is "re-connect the
account", not "ask the owner for rights". The PRP `auth` kind projects to it in this module only;
the shipped M3 paths keep their existing projection (U-D04-4).
"""

from __future__ import annotations

from pathlib import Path
from typing import Final, Protocol

from postel_studio.api import frames
from postel_studio.api.protocol_errors import guarded
from postel_studio.api.protocol_store import ProtocolStore
from postel_studio.domain import protocol
from postel_studio.remote import (
    Comment,
    CreatePullRequestInput,
    Issue,
    IssueState,
    MarkerEnvelope,
    Page,
    PullRequest,
    PullRequestState,
)
from postel_studio.remote.errors import RemoteError, RemoteErrorKind
from postel_studio.remote.github import (
    ACCOUNT_FILE,
    GITHUB_DIR,
    AccountStoreError,
)
from postel_studio.repo_service import RepoServiceError
from postel_studio.security.vault import VaultError
from postel_studio.storage.db import RemoteAccount, RemoteAccountStore
from postel_studio.storage.paths import state_root

INVALID_PARAMS: Final = frames.INVALID_PARAMS
INTERNAL: Final = frames.INTERNAL
PERMISSION_DENIED: Final = "PERMISSION_DENIED"
REMOTE_AUTH: Final = protocol.REMOTE_AUTH
ALREADY_EXISTS: Final = "ALREADY_EXISTS"
REPO_NOT_BOUND: Final = "REPO_NOT_BOUND"
ADAPTER_UNAVAILABLE: Final = "ADAPTER_UNAVAILABLE"
BUSY: Final = "BUSY"

MSG_NOT_CONNECTED: Final = "没有已连接的远程账号"
MSG_CONNECT_FAILED: Final = "连接远程账号失败"
MSG_DISCONNECT_FAILED: Final = "断开远程账号失败"
MSG_INVALID_TOKEN: Final = "访问令牌不合法"
MSG_INVALID_NUMBER: Final = "number 参数必须是正整数"
MSG_INVALID_STATE: Final = "state 必须是 open 或 closed"
MSG_INVALID_PR: Final = "PR 参数不合法"
MSG_INVALID_CURSOR: Final = "cursor 参数不合法"
MSG_REMOTE_AUTH: Final = "远程账号需要重新授权"

#: Owner/name used to reach the repo-independent auth surface of `GitHubService`. `connect_with_pat`
#: / `status` / `disconnect` never touch the API path (only `GET /user` and the local vault), so
#: these values never appear in a request; read operations always build a per-repo service.
_ACCOUNT_OWNER: Final = "postel"
_ACCOUNT_REPO: Final = "account"

#: `MarkerEnvelope` for a **human** comment: the body is posted verbatim, no bot marker is injected
#: (markers are U03/G05's composer). An empty marker disables G04's lookup-by-marker retry, which is
#: the honest choice: a human comment has no identity token to deduplicate on (G04 raises a clear
#: `network` error rather than silently duplicating on an ambiguous retry).
NO_MARKER: Final = MarkerEnvelope(marker="")


def _fail(code: str, message: str) -> frames.FrameError:
    return frames.FrameError(code, message)


class AccountServiceLike(Protocol):
    """The repo-independent slice of G02's service (structural, so tests inject a real one)."""

    def connect_with_pat(self, token: str) -> object: ...
    def disconnect(self) -> object: ...
    def status(self) -> object: ...


@guarded
class RemoteAccountsService:
    """`remote.account.list/connect/disconnect` (spec D16)."""

    def __init__(
        self,
        store: RemoteAccountStore,
        protocol_store: ProtocolStore,
        service: AccountServiceLike,
        publisher: object,
        *,
        account_file: Path | None = None,
    ) -> None:
        self._store = store
        self._protocol_store = protocol_store
        self._service = service
        self._publisher = publisher
        self._account_file = (
            account_file if account_file is not None else state_root() / GITHUB_DIR / ACCOUNT_FILE
        )

    def list(self, params: dict[str, object]) -> list[dict[str, object]]:
        return [_account_payload(row, connected=True) for row in self._store.list()]

    def connect(self, params: dict[str, object]) -> dict[str, object]:
        token = protocol.require_text(params, "token", max_chars=1024)
        if any(char in token for char in "\r\n"):
            raise _fail(INVALID_PARAMS, MSG_INVALID_TOKEN)
        try:
            self._service.connect_with_pat(token)
        except RemoteError as exc:
            raise project_remote_error(exc) from None
        except (VaultError, AccountStoreError) as exc:
            raise _fail(INTERNAL, MSG_CONNECT_FAILED) from exc
        return self._mirror_and_payload()

    def disconnect(self, params: dict[str, object]) -> dict[str, object]:
        rows = self._store.list()
        try:
            self._service.disconnect()
        except (VaultError, AccountStoreError) as exc:
            raise _fail(INTERNAL, MSG_DISCONNECT_FAILED) from exc
        for row in rows:
            self._protocol_store.delete_remote_account(row.account_id)
            self._publish(
                "remote.account.updated",
                {"platform": row.platform, "login": row.login, "connected": False},
            )
        return {"connected": False, "disconnected": len(rows)}

    def _mirror_and_payload(self) -> dict[str, object]:
        """Mirror G02's token-free account file into the D04a store, then answer its row."""
        try:
            self._store.migrate_legacy_github_account(self._account_file)
        except Exception as exc:  # LegacyAccountError / OSError: fail closed, no fake account
            raise _fail(INTERNAL, MSG_CONNECT_FAILED) from exc
        rows = self._store.list()
        if not rows:
            raise _fail(INTERNAL, MSG_CONNECT_FAILED)
        row = rows[-1]
        self._publish(
            "remote.account.updated",
            {"platform": row.platform, "login": row.login, "connected": True},
        )
        return _account_payload(row, connected=True)

    def _publish(self, topic: str, data: dict[str, object]) -> None:
        publish = getattr(self._publisher, "publish", None)
        if callable(publish):
            publish(topic, data)


@guarded
class RemoteService:
    """`remote.pr.list/get/create` + `remote.comment.post` through V01's PRP path (spec D16)."""

    def __init__(self, service: RepoServiceLike, publisher: object) -> None:
        self._service = service
        self._publisher = publisher

    def pr_list(self, params: dict[str, object]) -> dict[str, object]:
        repo_id = protocol.require_id(params, "repoId")
        state = _pull_request_state(params)
        cursor = protocol.optional_text(params, "cursor", max_chars=4096)
        try:
            page = self._service.pull_requests(repo_id, state, cursor)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        return {
            "pullRequests": [_pull_request_payload(repo_id, item) for item in page.items],
            "nextCursor": page.next_cursor,
        }

    def pr_get(self, params: dict[str, object]) -> dict[str, object]:
        repo_id = protocol.require_id(params, "repoId")
        number = _require_number(params)
        try:
            pull = self._service.get_pull_request(repo_id, number)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        return _pull_request_payload(repo_id, pull)

    def issue_list(self, params: dict[str, object]) -> dict[str, object]:
        """`remote.issue.list {repoId, state?, cursor?}` — the remote's issues (D07 D3).

        One PRP operation (`listIssues`); a local binding answers the empty page G06 defines
        (`{issues: [], nextCursor: null}`), which is a *result* — a local checkout really has no
        issue tracker — not a capability refusal. The capability distinction lives in
        `repo.get.remoteKind`, which the page already reads.
        """
        repo_id = protocol.require_id(params, "repoId")
        state = protocol.require_issue_state(params)
        cursor = protocol.optional_text(params, "cursor", max_chars=protocol.CURSOR_MAX_CHARS)
        try:
            page = self._service.issues(
                repo_id, IssueState(state) if state is not None else None, cursor
            )
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        return {
            "issues": [_issue_payload(item) for item in page.items],
            "nextCursor": page.next_cursor,
        }

    def pr_create(self, params: dict[str, object]) -> dict[str, object]:
        repo_id = protocol.require_id(params, "repoId")
        head = protocol.require_text(params, "head", max_chars=200)
        base = protocol.require_text(params, "base", max_chars=200)
        title = protocol.require_text(params, "title", max_chars=500)
        body = protocol.optional_text(params, "body", max_chars=protocol.MESSAGE_MAX_CHARS) or ""
        draft = protocol.optional_bool(params, "draft") or False
        request = CreatePullRequestInput(head=head, base=base, title=title, body=body, draft=draft)
        try:
            pull = self._service.create_pull_request(repo_id, request)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        self._publish("remote.pr.created", {"repoId": repo_id, "number": pull.number})
        return _pull_request_payload(repo_id, pull)

    def comment_post(self, params: dict[str, object]) -> dict[str, object]:
        repo_id = protocol.require_id(params, "repoId")
        number = _require_number(params)
        body = protocol.require_text(params, "body", max_chars=protocol.MESSAGE_MAX_CHARS)
        try:
            comment = self._service.post_comment(repo_id, number, body, NO_MARKER)
        except RepoServiceError as exc:
            raise project_service_error(exc) from None
        self._publish(
            "remote.comment.created",
            {"repoId": repo_id, "number": number, "commentId": comment.id},
        )
        return {
            "commentId": comment.id,
            "number": number,
            "author": comment.author.login,
            "body": comment.raw_body,
            "createdAt": comment.created_at,
        }

    def _publish(self, topic: str, data: dict[str, object]) -> None:
        publish = getattr(self._publisher, "publish", None)
        if callable(publish):
            publish(topic, data)


class RepoServiceLike(Protocol):
    """The subset of V01's service the remote handlers use (structural, real service in tests)."""

    def pull_requests(
        self,
        repo_id: str,
        state: PullRequestState | None = None,
        cursor: str | None = None,
    ) -> Page[PullRequest]: ...

    def get_pull_request(self, repo_id: str, number: int) -> PullRequest: ...

    def issues(
        self,
        repo_id: str,
        state: IssueState | None = None,
        cursor: str | None = None,
    ) -> Page[Issue]: ...

    def create_pull_request(self, repo_id: str, params: CreatePullRequestInput) -> PullRequest: ...

    def post_comment(
        self, repo_id: str, number: int, body: str, marker: MarkerEnvelope
    ) -> Comment: ...


def project_remote_error(exc: RemoteError) -> frames.FrameError:
    """PRP error → frame code; `auth` becomes the D04 `REMOTE_AUTH` (D14), everything else is the
    shipped G01 projection (which is already a registered 07 §1.3 code)."""
    if exc.kind is RemoteErrorKind.AUTH:
        return _fail(REMOTE_AUTH, MSG_REMOTE_AUTH)
    return _fail(exc.app_code, exc.message)


def project_service_error(exc: RepoServiceError) -> frames.FrameError:
    """V01's typed error → frame code; keep the PRP kind's auth special case (U-D04-4)."""
    if exc.kind is RemoteErrorKind.AUTH:
        return _fail(REMOTE_AUTH, MSG_REMOTE_AUTH)
    return _fail(exc.code, exc.message)


def _account_payload(row: RemoteAccount, *, connected: bool) -> dict[str, object]:
    """Never includes `token_ref` — the vault entry name is not the client's business (05 §4.1)."""
    return {
        "accountId": row.account_id,
        "platform": row.platform,
        "login": row.login,
        "displayName": row.display_name,
        "avatarUrl": row.avatar_url,
        "scopes": list(row.scopes),
        "connected": connected,
        "connectedAt": row.created_at,
        "lastUsedAt": row.last_used_at,
    }


def _pull_request_payload(repo_id: str, pull: PullRequest) -> dict[str, object]:
    # No `merged` field: PRP's `PullRequest` cannot express "merged" (G01 D10/Q2); inventing one
    # would be worse than the client mapping `state == closed` + the merge indicator it already has.
    return {
        "repoId": repo_id,
        "number": pull.number,
        "title": pull.title,
        "body": pull.body,
        "state": pull.state.value,
        "draft": pull.draft,
        "head": pull.head,
        "base": pull.base,
        "author": pull.author.login,
        "createdAt": pull.created_at,
        "updatedAt": pull.updated_at,
    }


def _issue_payload(issue: Issue) -> dict[str, object]:
    """One issue, with the two display caps applied at the boundary (D07 D3).

    `body` is cut with `protocol.TRUNCATION_MARKER` (the marker makes the cut visible, the same
    convention `agent.tool.done`'s `output` uses) and `labels` keeps the first
    `ISSUES_LABELS_MAX` — an issue with 300 labels is still an issue, not a different shape.
    """
    body, _truncated = protocol.bounded_bytes(issue.body, protocol.ISSUE_BODY_MAX_BYTES)
    return {
        "number": issue.number,
        "title": issue.title,
        "body": body,
        "state": issue.state.value,
        "labels": list(issue.labels[: protocol.ISSUES_LABELS_MAX]),
        "author": issue.author.login,
    }


def _pull_request_state(params: dict[str, object]) -> PullRequestState | None:
    value = params.get("state")
    if value is None:
        return None
    if not isinstance(value, str) or value not in {"open", "closed"}:
        raise _fail(INVALID_PARAMS, MSG_INVALID_STATE)
    return PullRequestState(value)


def _require_number(params: dict[str, object]) -> int:
    value = params.get("number")
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise _fail(INVALID_PARAMS, MSG_INVALID_NUMBER)
    return value


__all__ = [
    "NO_MARKER",
    "RemoteAccountsService",
    "RemoteService",
    "project_remote_error",
    "project_service_error",
]
