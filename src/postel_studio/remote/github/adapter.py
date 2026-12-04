"""GitHub adapter: REST ↔ PRP (doc 17 §4, G02 D8/D9, G04 D1–D5).

What this module owns is **normalisation**, and nothing else:

- GitHub REST payloads → the frozen PRP types of G01 (``remote/types.py``);
- HTTP status / transport failure → exactly one of the 7 ``RemoteErrorKind`` values;
- GitHub's ``page`` + ``Link: rel="next"`` → the G01 opaque, query-bound cursor contract;
- ``ETag`` / ``If-None-Match`` → a bounded in-memory cache. A 304 may reuse a cached **body**, but
  it never decides the **end of a list**: the last cached page of a list read is re-fetched live
  (C02 D1 / 06 T63 — GitHub does not resend ``Link`` on a 304);
- for writes, the retry/idempotency *decisions* (the arithmetic itself lives in ``retry.py``).

It deliberately contains **no network code**: it takes a
:class:`postel_studio.remote.github.transport.Transport` and the tests hand it one backed by a real
loopback server (D11). It also never talks to the vault: it takes a ``token_provider`` callable, so
the refresh-on-401 logic lives in ``service.py`` and the adapter cannot accidentally persist a
token.

Two classes, by capability ruling (G02 D8, G04 D1):

- :class:`GitHubReadAdapter` — the shipped G02 read half (all 12 read operations), advertising
  honestly ``capabilities() == {read}``. A read-only adapter instance is a real implementation of
  ``RemoteAdapter`` (G06's local adapter is read+comment), so it stays exactly as it was.
- :class:`GitHubAdapter` — the same reads **plus** ``post_comment`` / ``create_pull_request``,
  advertising the platform truth of doc 17 §4 (since G08: ``read + comment + pull_request +
  review + forks_read``). ``submit_review`` and ``list_forks`` are inherited and refuse before any
  request (an instance built with reduced ``capabilities`` is how the tests prove that).

The write path's three invariants (G04 D3/D5): the comment body is sent **byte-for-byte** (markers
are identity evidence, doc 14); a comment retry is **idempotent by marker** (the marker is the body
prefix identity, looked up before posting and again after a lost reply); and a **rate limit is a
budget** (bounded attempts, honoured ``Retry-After``, additive jitter; a non-idempotent PR create
is never retried on a transport failure).
"""

from __future__ import annotations

import base64
import binascii
import json
import random
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Final

from postel_studio.remote.adapter import idempotency_prefix, require_capability
from postel_studio.remote.errors import RemoteError, RemoteErrorKind
from postel_studio.remote.github.errors import error, malformed, raise_for_response
from postel_studio.remote.github.retry import RetryPolicy
from postel_studio.remote.github.transport import (
    DEFAULT_API_VERSION,
    DEFAULT_USER_AGENT,
    HttpResponse,
    Transport,
    TransportError,
    build_url,
)
from postel_studio.remote.pagination import Cursor, encode_cursor, query_fingerprint, resolve_offset
from postel_studio.remote.types import (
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
    ReviewEvent,
    ReviewState,
    ReviewSubmission,
    TreeEntry,
    TreeEntryType,
)

#: The GitHub REST base. Injectable so the tests point at a loopback server (D9).
DEFAULT_API_BASE: Final = "https://api.github.com"

#: GitHub's maximum page size; the adapter asks for it and lets ``Link`` decide "more".
DEFAULT_PAGE_SIZE: Final = 100

#: Internal pagination cap for the operations the PRP interface does not give a cursor
#: (``listRefs`` / ``listComments`` / ``listReviews`` / ``getTree``): exceeding it is a ``platform``
#: error, never a silent truncation (D9).
DEFAULT_MAX_PAGES: Final = 30

#: Bound on the ETag cache. A long-lived session must not grow it without limit.
ETAG_CACHE_ENTRIES: Final = 64

#: The review event the caller decided → the GitHub ``event`` literal (G08 D7).
_REVIEW_EVENTS: Final[Mapping[ReviewEvent, str]] = {
    ReviewEvent.APPROVE: "APPROVE",
    ReviewEvent.REQUEST_CHANGES: "REQUEST_CHANGES",
    ReviewEvent.COMMENT: "COMMENT",
}

#: doc 17 §4/§4.3: GitHub supports these PRP capabilities. G08 adds ``review`` (the review write —
#: the same bit as ``REVIEW_WRITE``) and ``forks_read``; U31 is resolved, so no exception remains.
GITHUB_PLATFORM_CAPABILITIES: Final[Capabilities] = frozenset(
    {
        Capability.READ,
        Capability.COMMENT,
        Capability.PULL_REQUEST,
        Capability.REVIEW_WRITE,
        Capability.FORKS_READ,
    }
)

#: What :class:`GitHubReadAdapter` can actually do (G02 D8). G04 adds a write-capable subclass
#: (:class:`GitHubAdapter`) instead of growing this set — a read-only instance stays honest.
GITHUB_READ_CAPABILITIES: Final[Capabilities] = frozenset({Capability.READ})

#: GitHub review state → PRP state (closed mapping; an unknown state is a ``platform`` error).
_REVIEW_STATES: Final[Mapping[str, ReviewState]] = {
    "APPROVED": ReviewState.APPROVED,
    "CHANGES_REQUESTED": ReviewState.CHANGES_REQUESTED,
    "COMMENTED": ReviewState.COMMENTED,
    "PENDING": ReviewState.PENDING,
    "DISMISSED": ReviewState.DISMISSED,
}

#: A callable returning the current access token (the service owns refresh, not the adapter).
TokenProvider = Callable[[], str]


def _iso_timestamp(value: object, *, op: str) -> str:
    """Normalise GitHub's ISO-8601 timestamp to PRP's ``YYYY-MM-DDTHH:MM:SSZ`` (G01 D4)."""
    if not isinstance(value, str) or not value:
        raise malformed(op, "a timestamp field is missing or not a string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise malformed(op, "a timestamp field is not ISO-8601") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _actor(user: object, fallback_name: str) -> Actor:
    """Map a GitHub user object, falling back to the git identity for unlinked commit authors."""
    if isinstance(user, Mapping):
        login = user.get("login")
        if isinstance(login, str) and login:
            display = user.get("name")
            return Actor(
                platform_id=str(user.get("id", "")),
                login=login,
                display_name=display if isinstance(display, str) and display else login,
            )
    name = fallback_name or "unknown"
    return Actor(platform_id="", login=name, display_name=name)


def _mapping(payload: object, *, op: str, what: str) -> Mapping[str, object]:
    if not isinstance(payload, Mapping):
        raise malformed(op, f"expected a JSON object for {what}")
    return payload


def _sequence(payload: object, *, op: str, what: str) -> Sequence[object]:
    if isinstance(payload, (str, bytes)) or not isinstance(payload, Sequence):
        raise malformed(op, f"expected a JSON array for {what}")
    return payload


def _string(payload: Mapping[str, object], key: str, *, op: str, what: str | None = None) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise malformed(op, f"{what or key} is missing or not a string")
    return value


def _integer(payload: Mapping[str, object], key: str, *, op: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise malformed(op, f"{key} is missing or not an integer")
    return value


def _optional_string(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    return value if isinstance(value, str) else ""


def _decode_base64_text(content: str, *, op: str, what: str) -> str:
    """Decode GitHub's base64 file content and require UTF-8 text (G02 returns text only)."""
    try:
        raw = base64.b64decode(content, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise malformed(op, f"{what} is not valid base64") from exc
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise error(
            RemoteErrorKind.PLATFORM,
            f"{what} is not UTF-8 text; this adapter returns text files only",
            op=op,
        ) from exc


def _comment_from(payload: object, *, op: str) -> Comment:
    """Map a GitHub comment payload (list item or create response) onto PRP's ``Comment``.

    One mapper for both directions on purpose: a created comment and a listed comment are the same
    GitHub object, and a second copy would let the read path and the write path disagree about what
    a comment is (``raw_body`` identical either way — G04 D3).
    """
    data = _mapping(payload, op=op, what="comment")
    return Comment(
        id=str(_integer(data, "id", op=op)),
        raw_body=_optional_string(data, "body"),
        author=_actor(data.get("user"), ""),
        created_at=_iso_timestamp(data.get("created_at"), op=op),
    )


def _next_link(headers: Mapping[str, str]) -> bool:
    """Does this response advertise a next page (``Link: <url>; rel="next"``)?"""
    link = headers.get("link", "")
    return any('rel="next"' in part or "rel=next" in part for part in link.split(","))


class GitHubReadAdapter:
    """The GitHub implementation of PRP's **read** operations (doc 17 §3/§4).

    One adapter instance is bound to one repository (``owner``/``name``), which is the PRP model:
    ``RepoRef`` is the identity the rest of the operations are addressed against. The token comes
    from ``token_provider`` on every request, so a service-level refresh is picked up without
    rebuilding the adapter.
    """

    def __init__(
        self,
        owner: str,
        name: str,
        *,
        token_provider: TokenProvider,
        transport: Transport,
        api_base: str = DEFAULT_API_BASE,
        page_size: int = DEFAULT_PAGE_SIZE,
        max_pages: int = DEFAULT_MAX_PAGES,
        clock: Callable[[], float] = time.time,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        if not owner or not name:
            raise ValueError("GitHubReadAdapter needs a non-empty owner and repository name")
        if page_size < 1 or max_pages < 1:
            raise ValueError("page_size and max_pages must be >= 1")
        self._owner = owner
        self._name = name
        self._token_provider = token_provider
        self._transport = transport
        self._api_base = api_base.rstrip("/")
        self._page_size = page_size
        self._max_pages = max_pages
        self._clock = clock
        self._user_agent = user_agent
        self._cache: OrderedDict[tuple[str, str], tuple[str, object, Mapping[str, str]]] = (
            OrderedDict()
        )

    # -- PRP interface: capabilities -------------------------------------------------------------
    def capabilities(self) -> Capabilities:
        """D8: the read half is implemented, so the honest effective set is ``{read}``."""
        return GITHUB_READ_CAPABILITIES

    # -- PRP interface: read operations ----------------------------------------------------------
    def get_repo(self) -> RepoRef:
        payload, _ = self._json("get_repo", "GET", f"/repos/{self._owner}/{self._name}")
        data = _mapping(payload, op="get_repo", what="repository")
        owner = _mapping(data.get("owner"), op="get_repo", what="repository owner")
        return RepoRef(
            id=_string(data, "full_name", op="get_repo"),
            owner=_string(owner, "login", op="get_repo"),
            name=_string(data, "name", op="get_repo"),
            default_branch=_string(data, "default_branch", op="get_repo"),
            private=bool(data.get("private", False)),
            capabilities=self.capabilities(),
        )

    def list_refs(self) -> tuple[Ref, ...]:
        branches, _ = self._json_all("list_refs", f"/repos/{self._owner}/{self._name}/branches")
        tags, _ = self._json_all("list_refs", f"/repos/{self._owner}/{self._name}/tags")
        refs: list[Ref] = []
        for raw in branches:
            entry = _mapping(raw, op="list_refs", what="branch")
            commit = _mapping(entry.get("commit"), op="list_refs", what="branch commit")
            refs.append(
                Ref(
                    name=_string(entry, "name", op="list_refs"),
                    sha=_string(commit, "sha", op="list_refs"),
                    kind=RefKind.BRANCH,
                )
            )
        for raw in tags:
            entry = _mapping(raw, op="list_refs", what="tag")
            commit = _mapping(entry.get("commit"), op="list_refs", what="tag commit")
            refs.append(
                Ref(
                    name=_string(entry, "name", op="list_refs"),
                    sha=_string(commit, "sha", op="list_refs"),
                    kind=RefKind.TAG,
                )
            )
        return tuple(refs)

    def get_tree(self, ref: str) -> tuple[TreeEntry, ...]:
        payload, _ = self._json(
            "get_tree",
            "GET",
            f"/repos/{self._owner}/{self._name}/git/trees/{ref}",
            params={"recursive": "1"},
        )
        data = _mapping(payload, op="get_tree", what="tree")
        if data.get("truncated") is True:
            raise error(
                RemoteErrorKind.PLATFORM,
                "GitHub truncated this tree; PRP promises the complete recursive tree, so this "
                "is an error instead of a partial result",
                op="get_tree",
            )
        entries: list[TreeEntry] = []
        for raw in _sequence(data.get("tree"), op="get_tree", what="tree entries"):
            entry = _mapping(raw, op="get_tree", what="tree entry")
            entry_type = _string(entry, "type", op="get_tree", what="tree entry type")
            try:
                kind = TreeEntryType(entry_type)
            except ValueError as exc:
                raise malformed("get_tree", f"unknown tree entry type {entry_type!r}") from exc
            size = entry.get("size")
            entries.append(
                TreeEntry(
                    path=_string(entry, "path", op="get_tree"),
                    mode=_string(entry, "mode", op="get_tree"),
                    type=kind,
                    size=size if isinstance(size, int) and not isinstance(size, bool) else None,
                    sha=_string(entry, "sha", op="get_tree"),
                )
            )
        return tuple(entries)

    def get_file(self, ref: str, path: str) -> FileContent:
        payload, _ = self._json(
            "get_file",
            "GET",
            f"/repos/{self._owner}/{self._name}/contents/{path}",
            params={"ref": ref},
        )
        if not isinstance(payload, Mapping):
            raise error(
                RemoteErrorKind.PLATFORM,
                f"{path!r} is a directory, not a file; use get_tree to list it",
                op="get_file",
            )
        data = _mapping(payload, op="get_file", what="file")
        text = self._file_text(data, op="get_file", what=f"file {path!r}")
        return FileContent(path=_optional_string(data, "path") or path, text=text)

    def get_readme(self, ref: str) -> Readme:
        payload, _ = self._json(
            "get_readme",
            "GET",
            f"/repos/{self._owner}/{self._name}/readme",
            params={"ref": ref},
        )
        data = _mapping(payload, op="get_readme", what="README")
        return Readme(
            path=_string(data, "path", op="get_readme"),
            text=self._file_text(data, op="get_readme", what="README"),
        )

    def list_commits(self, ref: str, page: Cursor | None = None) -> Page[Commit]:
        query = query_fingerprint("list_commits", ref=ref)
        offset = resolve_offset(page, query=query)
        raw, headers = self._json(
            "list_commits",
            "GET",
            f"/repos/{self._owner}/{self._name}/commits",
            params={
                "sha": ref,
                "per_page": str(self._page_size),
                "page": str(self._page_number(offset)),
            },
            paginated=True,
        )
        items = tuple(
            self._commit(item) for item in _sequence(raw, op="list_commits", what="commits")
        )
        return self._page(items, offset=offset, query=query, headers=headers)

    def list_pull_requests(
        self, state: PullRequestState | None = None, page: Cursor | None = None
    ) -> Page[PullRequest]:
        query = query_fingerprint("list_pull_requests", state=state)
        offset = resolve_offset(page, query=query)
        raw, headers = self._json(
            "list_pull_requests",
            "GET",
            f"/repos/{self._owner}/{self._name}/pulls",
            params={
                "state": state.value if state is not None else "all",
                "sort": "created",
                "direction": "desc",
                "per_page": str(self._page_size),
                "page": str(self._page_number(offset)),
            },
            paginated=True,
        )
        items = tuple(
            self._pull_request(item)
            for item in _sequence(raw, op="list_pull_requests", what="pull requests")
        )
        return self._page(items, offset=offset, query=query, headers=headers)

    def get_pull_request(self, number: int) -> PullRequest:
        payload, _ = self._json(
            "get_pull_request", "GET", f"/repos/{self._owner}/{self._name}/pulls/{number}"
        )
        return self._pull_request(payload)

    def list_comments(self, number: int) -> tuple[Comment, ...]:
        raw, _ = self._json_all(
            "list_comments", f"/repos/{self._owner}/{self._name}/issues/{number}/comments"
        )
        return tuple(_comment_from(item, op="list_comments") for item in raw)

    def list_issues(
        self, state: IssueState | None = None, page: Cursor | None = None
    ) -> Page[Issue]:
        query = query_fingerprint("list_issues", state=state)
        offset = resolve_offset(page, query=query)
        raw, headers = self._json(
            "list_issues",
            "GET",
            f"/repos/{self._owner}/{self._name}/issues",
            params={
                "state": state.value if state is not None else "all",
                "sort": "created",
                "direction": "desc",
                "per_page": str(self._page_size),
                "page": str(self._page_number(offset)),
            },
            paginated=True,
        )
        raw_items = _sequence(raw, op="list_issues", what="issues")
        issues: list[Issue] = []
        for item in raw_items:
            data = _mapping(item, op="list_issues", what="issue")
            if "pull_request" in data:
                continue  # GitHub's issue list includes PRs; a PR is not an issue in PRP
            issues.append(self._issue(data))
        return self._page(
            tuple(issues),
            offset=offset,
            query=query,
            headers=headers,
            advanced=len(raw_items),
        )

    def get_issue(self, number: int) -> Issue:
        payload, _ = self._json(
            "get_issue", "GET", f"/repos/{self._owner}/{self._name}/issues/{number}"
        )
        data = _mapping(payload, op="get_issue", what="issue")
        if "pull_request" in data:
            raise error(
                RemoteErrorKind.NOT_FOUND,
                f"{number} is a pull request, not an issue",
                op="get_issue",
            )
        return self._issue(data)

    def list_reviews(self, number: int) -> tuple[Review, ...]:
        raw, _ = self._json_all(
            "list_reviews", f"/repos/{self._owner}/{self._name}/pulls/{number}/reviews"
        )
        return tuple(self._review(item, op="list_reviews") for item in raw)

    def list_forks(self, page: Cursor | None = None) -> Page[ForkSummary]:
        """Forks of the bound repository (G08 D1/D2, doc 17 §4.3).

        ``GET /repos/{owner}/{repo}/forks``, paginated exactly like ``list_pull_requests``: the
        cursor is bound to the query, ``Link: rel="next"`` decides whether another page exists, and
        GitHub's fork payload is reduced to PRP's ``ForkSummary`` (no ``node_id``/``parent``/
        ``permissions`` leak: two adapters must agree on this type).
        """
        require_capability(self.capabilities(), Capability.FORKS_READ, op="list_forks")
        query = query_fingerprint("list_forks")
        offset = resolve_offset(page, query=query)
        raw, headers = self._json(
            "list_forks",
            "GET",
            f"/repos/{self._owner}/{self._name}/forks",
            params={
                "sort": "newest",
                "per_page": str(self._page_size),
                "page": str(self._page_number(offset)),
            },
            paginated=True,
        )
        items = tuple(self._fork(item) for item in _sequence(raw, op="list_forks", what="forks"))
        return self._page(items, offset=offset, query=query, headers=headers)

    # -- PRP interface: write operations (G04/G05 own the implementation) ------------------------
    def post_comment(self, number: int, body: str, marker_envelope: MarkerEnvelope) -> Comment:
        require_capability(self.capabilities(), Capability.COMMENT, op="post_comment")
        raise error(
            RemoteErrorKind.FORBIDDEN,
            "post_comment is not implemented by the G02 read adapter (G04 adds it)",
            op="post_comment",
        )

    def create_pull_request(self, params: CreatePullRequestInput) -> PullRequest:
        require_capability(self.capabilities(), Capability.PULL_REQUEST, op="create_pull_request")
        raise error(
            RemoteErrorKind.FORBIDDEN,
            "create_pull_request is not implemented by the G02 read adapter (G04 adds it)",
            op="create_pull_request",
        )

    def submit_review(self, number: int, review: ReviewSubmission) -> Review:
        require_capability(self.capabilities(), Capability.REVIEW_WRITE, op="submit_review")
        raise error(
            RemoteErrorKind.FORBIDDEN,
            "submit_review is not implemented by the G02 read adapter (G08 adds it)",
            op="submit_review",
        )

    # -- mapping helpers -------------------------------------------------------------------------
    def _commit(self, payload: object) -> Commit:
        data = _mapping(payload, op="list_commits", what="commit")
        detail = _mapping(data.get("commit"), op="list_commits", what="commit detail")
        author = _mapping(detail.get("author"), op="list_commits", what="commit author")
        parents = _sequence(data.get("parents", ()), op="list_commits", what="commit parents")
        return Commit(
            sha=_string(data, "sha", op="list_commits"),
            parents=tuple(
                _string(
                    _mapping(parent, op="list_commits", what="parent"), "sha", op="list_commits"
                )
                for parent in parents
            ),
            author=_actor(
                data.get("author"),
                _string(author, "name", op="list_commits", what="commit author name"),
            ),
            message=_string(detail, "message", op="list_commits", what="commit message"),
            date=_iso_timestamp(author.get("date"), op="list_commits"),
        )

    def _pull_request(self, payload: object, *, op: str = "get_pull_request") -> PullRequest:
        """Map a GitHub pull request payload (read response or create response) onto PRP.

        ``op`` only labels malformed-payload errors: the created-PR response shape is the same
        object as ``GET /pulls/{n}``, so the write path and the read path share one mapper
        (G04 D4).
        """
        data = _mapping(payload, op=op, what="pull request")
        state_name = _string(data, "state", op=op, what="pull request state")
        try:
            state = PullRequestState(state_name)
        except ValueError as exc:
            raise malformed(op, f"unknown pull request state {state_name!r}") from exc
        base = _mapping(data.get("base"), op=op, what="pull request base")
        head = _mapping(data.get("head"), op=op, what="pull request head")
        return PullRequest(
            number=_integer(data, "number", op=op),
            title=_string(data, "title", op=op),
            body=_optional_string(data, "body"),
            state=state,
            draft=bool(data.get("draft", False)),
            head=self._head_ref(head, base, op=op),
            base=_string(base, "ref", op=op, what="pull request base ref"),
            author=_actor(data.get("user"), ""),
            created_at=_iso_timestamp(data.get("created_at"), op=op),
            updated_at=_iso_timestamp(data.get("updated_at"), op=op),
        )

    @staticmethod
    def _head_ref(head: Mapping[str, object], base: Mapping[str, object], *, op: str) -> str:
        """``owner:branch`` for a fork PR, plain ``branch`` for a same-repository PR (D9)."""
        ref = _string(head, "ref", op=op, what="pull request head ref")
        head_repo = head.get("repo")
        base_repo = base.get("repo")
        if isinstance(head_repo, Mapping) and isinstance(base_repo, Mapping):
            head_name = head_repo.get("full_name")
            base_name = base_repo.get("full_name")
            if isinstance(head_name, str) and isinstance(base_name, str) and head_name != base_name:
                label = head.get("label")
                if isinstance(label, str) and label:
                    return label
        return ref

    def _issue(self, data: Mapping[str, object]) -> Issue:
        state_name = _string(data, "state", op="get_issue", what="issue state")
        try:
            state = IssueState(state_name)
        except ValueError as exc:
            raise malformed("get_issue", f"unknown issue state {state_name!r}") from exc
        labels: list[str] = []
        for raw in _sequence(data.get("labels", ()), op="get_issue", what="issue labels"):
            if isinstance(raw, Mapping):
                label = raw.get("name")
                if isinstance(label, str):
                    labels.append(label)
            elif isinstance(raw, str):  # pragma: no cover - older payload shape
                labels.append(raw)
        return Issue(
            number=_integer(data, "number", op="get_issue"),
            title=_string(data, "title", op="get_issue"),
            body=_optional_string(data, "body"),
            state=state,
            labels=tuple(labels),
            author=_actor(data.get("user"), ""),
        )

    def _fork(self, payload: object) -> ForkSummary:
        """Map a GitHub fork payload onto PRP's ``ForkSummary`` (G08 D2).

        The fork is a *repository*: its id is the fork repository's id (opaque, D5), the owner is
        the account that owns the fork, and ``html_url`` is the canonical page a human opens. The
        rest of GitHub's payload (``node_id``, ``parent``, ``source``, ``permissions``,
        ``forks_count``) is platform detail PRP does not carry.
        """
        data = _mapping(payload, op="list_forks", what="fork")
        owner = _mapping(data.get("owner"), op="list_forks", what="fork owner")
        return ForkSummary(
            id=str(_integer(data, "id", op="list_forks")),
            owner=_string(owner, "login", op="list_forks", what="fork owner login"),
            name=_string(data, "name", op="list_forks"),
            url=_string(data, "html_url", op="list_forks", what="fork html_url"),
            created_at=_iso_timestamp(data.get("created_at"), op="list_forks"),
        )

    @staticmethod
    def _review(payload: object, *, op: str) -> Review:
        """Map a GitHub review payload (list item or submit response) onto PRP's ``Review``.

        One mapper for both directions, for the same reason as ``_comment_from``: a submitted review
        and a listed review are the same GitHub object, and a second copy would let the write path
        and the read path disagree about ``state``/``body`` (G08 D6: the body must round-trip).
        """
        data = _mapping(payload, op=op, what="review")
        state_name = _string(data, "state", op=op, what="review state")
        state = _REVIEW_STATES.get(state_name)
        if state is None:
            raise malformed(op, f"unknown review state {state_name!r}")
        return Review(
            id=str(_integer(data, "id", op=op)),
            state=state,
            body=_optional_string(data, "body"),
            author=_actor(data.get("user"), ""),
            submitted_at=_iso_timestamp(data.get("submitted_at"), op=op),
        )

    # -- HTTP ------------------------------------------------------------------------------------
    def _page_number(self, offset: int) -> int:
        return offset // self._page_size + 1

    def _page[T](
        self,
        items: Sequence[T],
        *,
        offset: int,
        query: str,
        headers: Mapping[str, str],
        advanced: int | None = None,
    ) -> Page[T]:
        # ``advanced`` is the number of *raw* platform items consumed: list_issues filters PRs out
        # after paging, and the next GitHub page must advance by the raw page size, not by the
        # number of issues that survived the filter.
        consumed = len(items) if advanced is None else advanced
        next_cursor = encode_cursor(query, offset + consumed) if _next_link(headers) else None
        return Page(items=tuple(items), next_cursor=next_cursor)

    def _headers(self, *, etag: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._token_provider()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": DEFAULT_API_VERSION,
            "User-Agent": self._user_agent,
        }
        if etag is not None:
            headers["If-None-Match"] = etag
        return headers

    def _json(
        self,
        op: str,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int | None] | None = None,
        body: bytes | None = None,
        paginated: bool = False,
    ) -> tuple[object, Mapping[str, str]]:
        """One request → decoded JSON + response headers (the single HTTP/status/cache path).

        ``paginated`` marks a caller that reads pagination from the returned headers (every list
        read). For those, the cache may vouch for a page's *body* but never for the **end of the
        list**: a cached page without ``rel="next"`` is re-fetched without ``If-None-Match``,
        because GitHub does not resend ``Link`` on a 304 (C02 D1 / 06 T63). A cached
        ``rel="next"`` is safe to keep using — paging forward can reveal extra items, never hide
        them, and the page behind the link is validated in turn.
        """
        url = build_url("", path, params)
        cache_key = (op, url)
        cached = self._cache.get(cache_key)
        etag = cached[0] if cached is not None else None
        if paginated and cached is not None and not _next_link(cached[2]):
            # The cached verdict "this is the last page" cannot be revalidated cheaply: a 304
            # proves only that the body is unchanged, and it carries no Link. Pay for a live 200.
            etag = None
        response = self._send(op, method, path, params=params, body=body, etag=etag)
        if response.status == 304:
            if cached is None:
                raise error(
                    RemoteErrorKind.PLATFORM,
                    "GitHub answered 304 to an unconditional request",
                    op=op,
                )
            return cached[1], cached[2]
        payload = self._decode_json(op, response)
        new_etag = response.headers.get("etag")
        if new_etag:
            self._cache[cache_key] = (new_etag, payload, response.headers)
            self._cache.move_to_end(cache_key)
            while len(self._cache) > ETAG_CACHE_ENTRIES:
                self._cache.popitem(last=False)
        return payload, response.headers

    def _json_all(
        self, op: str, path: str, *, params: Mapping[str, str | int | None] | None = None
    ) -> tuple[tuple[object, ...], Mapping[str, str]]:
        """Follow ``Link`` to the end for the operations PRP gives no cursor (D9 cap)."""
        collected: list[object] = []
        request_params: dict[str, str | int | None] = {
            **(params or {}),
            "per_page": self._page_size,
        }
        last_headers: Mapping[str, str] = {}
        for page in range(1, self._max_pages + 1):
            request_params["page"] = page
            payload, headers = self._json(
                op, "GET", path, params=dict(request_params), paginated=True
            )
            collected.extend(_sequence(payload, op=op, what="a paged list"))
            last_headers = headers
            if not _next_link(headers):
                return tuple(collected), last_headers
        raise error(
            RemoteErrorKind.PLATFORM,
            f"{op} needs more than {self._max_pages} pages; refusing to return a truncated list",
            op=op,
        )

    def _send(
        self,
        op: str,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int | None] | None = None,
        body: bytes | None = None,
        etag: str | None = None,
    ) -> HttpResponse:
        """Send with exactly one retry for transport failures on an idempotent GET (D9)."""
        url = build_url(self._api_base, path, params)
        try:
            response = self._transport.request(
                method, url, headers=self._headers(etag=etag), body=body
            )
        except TransportError as first_failure:
            if method != "GET":
                raise error(
                    RemoteErrorKind.NETWORK, "the request failed before any reply", op=op
                ) from first_failure
            response = self._retry_send(op, url, body=None, etag=etag, first=first_failure)
        return self._checked(op, response)

    def _retry_send(
        self,
        op: str,
        url: str,
        *,
        body: bytes | None,
        etag: str | None,
        first: TransportError,
    ) -> HttpResponse:
        try:
            return self._transport.request("GET", url, headers=self._headers(etag=etag), body=body)
        except TransportError as exc:
            detail = "timed out" if exc.timed_out else "the connection failed"
            raise error(
                RemoteErrorKind.NETWORK,
                f"GitHub is unreachable after one retry ({detail})",
                op=op,
            ) from exc

    def _checked(self, op: str, response: HttpResponse) -> HttpResponse:
        """Map a non-2xx response onto the closed 7-kind taxonomy (D9, shared with OAuth)."""
        raise_for_response(op, response, now=self._clock())
        return response

    @staticmethod
    def _decode_json(op: str, response: HttpResponse) -> object:
        try:
            return json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise malformed(op, "the response body is not JSON") from exc

    # -- text files ------------------------------------------------------------------------------
    def _file_text(
        self,
        data: Mapping[str, object],
        *,
        op: str,
        what: str,
    ) -> str:
        """Decode a contents-API payload; >1 MiB files have no inline content → Git blob API.

        The Git blob endpoint (same host, same token) is used instead of the payload's
        ``download_url`` so the token is never sent to a host taken from a response body (D9).
        """
        content = data.get("content")
        encoding = data.get("encoding")
        if isinstance(content, str) and content and encoding != "none":
            return _decode_base64_text(content, op=op, what=what)
        sha = data.get("sha")
        if not isinstance(sha, str) or not sha:
            raise malformed(op, f"{what} has neither inline content nor a blob sha")
        payload, _ = self._json(
            op,
            "GET",
            f"/repos/{self._owner}/{self._name}/git/blobs/{sha}",
        )
        blob = _mapping(payload, op=op, what="blob")
        blob_content = blob.get("content")
        if not isinstance(blob_content, str) or not blob_content:
            raise malformed(op, "the Git blob response has no content")
        return _decode_base64_text(blob_content, op=op, what=what)


#: JSON content type for the write requests (``_headers`` only carries auth/version/UA).
_JSON_CONTENT_TYPE: Final[Mapping[str, str]] = {"Content-Type": "application/json"}


class GitHubAdapter(GitHubReadAdapter):
    """The full GitHub PRP adapter: the 12 reads **plus** the two write operations (G04 D1–D5).

    Composition rule (G04 D1): :class:`GitHubReadAdapter` stays a read-only adapter — a real,
    honest implementation with ``capabilities() == {read}`` (G06's local adapter will be
    read+comment). This subclass adds the write half and advertises the platform truth
    ``read + comment + pull_request + review + forks_read`` (17 §4/§4.3; the review write and the
    forks read are G08, which resolves U31). An instance built with reduced ``capabilities`` still
    refuses both inherited operations before any request — that is how the gate is tested.

    Three properties of the write path are the reason it is a separate class with injected
    ``sleep``/``rand``/``retry_policy``:

    - **the body is identity evidence** — it is sent byte-for-byte, never normalised (G04 D3);
    - **a comment retry is idempotent by the attempt's marker** — the existing comment is looked up
      before every post and again after an ambiguous transport failure (G04 D3 / V08), and only a
      comment **we authored** counts as that earlier attempt (Q02 G1: the marker is public and
      copyable — see :meth:`_find_comment_by_marker`). The key is the body's **attempt-scoped**
      bot header, not the Bot id, so the same Bot can post again in the next review round;
    - **rate limits are a budget** — bounded attempts, honoured ``Retry-After``, additive jitter,
      and a non-idempotent PR create is never retried (G04 D5).
    """

    def __init__(
        self,
        owner: str,
        name: str,
        *,
        token_provider: TokenProvider,
        transport: Transport,
        api_base: str = DEFAULT_API_BASE,
        page_size: int = DEFAULT_PAGE_SIZE,
        max_pages: int = DEFAULT_MAX_PAGES,
        clock: Callable[[], float] = time.time,
        user_agent: str = DEFAULT_USER_AGENT,
        capabilities: Capabilities | None = None,
        retry_policy: RetryPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rand: Callable[[], float] = random.random,
        expected_author: str | None = None,
    ) -> None:
        super().__init__(
            owner,
            name,
            token_provider=token_provider,
            transport=transport,
            api_base=api_base,
            page_size=page_size,
            max_pages=max_pages,
            clock=clock,
            user_agent=user_agent,
        )
        # ``capabilities`` exists so the tests can build a reduced (read-only) instance and prove
        # that a missing capability refuses *before* any request (G04 D2).
        self._capabilities = (
            GITHUB_PLATFORM_CAPABILITIES if capabilities is None else frozenset(capabilities)
        )
        self._retry = retry_policy if retry_policy is not None else RetryPolicy()
        self._sleep = sleep
        self._rand = rand
        #: The login we post as — the *authorship* half of the marker idempotency key (Q02 G1).
        #: ``None`` means "this caller cannot name the account", which makes the lookup match
        #: nothing (fail closed: re-posting is a lesser failure than handing a stranger our
        #: identity). ``GitHubService.adapter()`` always passes the connected login.
        self._expected_author = expected_author

    # -- PRP interface: capabilities -------------------------------------------------------------
    def capabilities(self) -> Capabilities:
        """D2/17 §4: read + comment + pull_request; ``review`` is absent on purpose (U31)."""
        return self._capabilities

    # -- PRP interface: write operations ---------------------------------------------------------
    def post_comment(self, number: int, body: str, marker_envelope: MarkerEnvelope) -> Comment:
        """Post ``body`` verbatim; a retry of the same attempt returns the existing comment.

        Flow (G04 D2/D3/D5, V08): capability gate → attempt lookup → ``POST`` → on 429 wait/retry →
        on a transport failure look the attempt up again (the request may have landed) and only
        then retry. The body is the JSON ``body`` field exactly as passed in: no normalisation of
        any kind, so the markers of doc 14 survive byte-for-byte.

        The lookup key is :func:`idempotency_prefix(body, marker_envelope.marker)`: the body's own
        bot header, V08's attempt suffix included. A caller that hands the Bot-only marker for an
        attempt-scoped body still gets a per-attempt key (a second comment is not suppressed).
        """
        require_capability(self.capabilities(), Capability.COMMENT, op="post_comment")
        marker = idempotency_prefix(body, marker_envelope.marker)
        if marker:
            existing = self._find_comment_by_marker(number, marker)
            if existing is not None:
                return existing
        payload: dict[str, object] = {"body": body}
        path = f"/repos/{self._owner}/{self._name}/issues/{number}/comments"
        attempt = 1
        while True:
            try:
                response = self._send_write("post_comment", path, payload)
            except TransportError as exc:
                # A retry is only safe when the lookup can recognise *our* earlier attempt: without
                # a marker (nothing to look for) or without an account name (no way to prove the
                # comment we find is ours) nothing distinguishes a retry from a new comment.
                if not marker or not self._expected_author:
                    raise error(
                        RemoteErrorKind.NETWORK,
                        "the comment request failed before any reply and the earlier attempt "
                        "cannot be recognised (no marker, or no account to attribute it to), so a "
                        "retry could duplicate it; it may or may not have been posted",
                        op="post_comment",
                    ) from exc
                # The reply was lost *after* the request may have landed: the marker lookup is
                # the only trustworthy evidence, so ask before doing anything else.
                existing = self._find_comment_by_marker(number, marker)
                if existing is not None:
                    return existing
                if self._retry.exhausted(attempt):
                    raise error(
                        RemoteErrorKind.NETWORK,
                        f"the comment request failed before any reply after {attempt} attempts; "
                        "it may or may not have been posted",
                        op="post_comment",
                    ) from exc
                self._sleep(self._retry.network_delay(attempt, rand=self._rand))
                attempt += 1
                continue
            except RemoteError as exc:
                delay = self._rate_limit_delay(exc, attempt)
                if delay is None:
                    raise
                self._sleep(delay)
                attempt += 1
                continue
            return _comment_from(self._decode_json("post_comment", response), op="post_comment")

    def create_pull_request(self, params: CreatePullRequestInput) -> PullRequest:
        """Open a pull request; a duplicate open pair is ``conflict`` (G04 D4).

        The input is validated **before** the request (empty head/base/title, ``head == base``),
        the response is normalised by the same mapper as ``get_pull_request``, and a transport
        failure is ambiguous — it raises ``network`` saying the PR may exist, never a silent retry
        (a PR has no idempotency key).
        """
        require_capability(self.capabilities(), Capability.PULL_REQUEST, op="create_pull_request")
        self._validate_pull_request(params)
        payload: dict[str, object] = {
            "title": params.title,
            "head": params.head,
            "base": params.base,
            "body": params.body,
            "draft": params.draft,
        }
        path = f"/repos/{self._owner}/{self._name}/pulls"
        attempt = 1
        while True:
            try:
                response = self._send_write("create_pull_request", path, payload)
            except TransportError as exc:
                raise error(
                    RemoteErrorKind.NETWORK,
                    "the pull request request failed before any reply; it may have been created — "
                    "refresh the pull request list before retrying (a write without an idempotency "
                    "key is never retried automatically)",
                    op="create_pull_request",
                ) from exc
            except RemoteError as exc:
                delay = self._rate_limit_delay(exc, attempt)
                if delay is None:
                    raise
                self._sleep(delay)
                attempt += 1
                continue
            data = _mapping(
                self._decode_json("create_pull_request", response),
                op="create_pull_request",
                what="pull request",
            )
            return self._pull_request(data, op="create_pull_request")

    def submit_review(self, number: int, review: ReviewSubmission) -> Review:
        """Submit a review on PR ``number`` (G08 D3/D6/D7, doc 17 §4.3).

        `POST /repos/{owner}/{repo}/pulls/{n}/reviews` with the caller's ``event`` mapped to
        GitHub's literal and the caller's ``body`` sent **verbatim** (JSON-encoded once by the
        transport, never escaped, trimmed or marker-edited: the marker belongs to the caller, G08
        D6). The response is normalised by the same mapper ``list_reviews`` uses, so what the caller
        gets back is what a later read will show.

        A review has **no idempotency key** on GitHub: a transport failure is ambiguous, so it
        raises ``network`` saying the review may have landed and is never retried automatically
        (doc 21 §1.6). A rate limit is the one retryable case, because it proves nothing landed.
        """
        require_capability(self.capabilities(), Capability.REVIEW_WRITE, op="submit_review")
        self._validate_review(review)
        payload: dict[str, object] = {
            "event": _REVIEW_EVENTS[review.event],
            "body": review.body,
        }
        path = f"/repos/{self._owner}/{self._name}/pulls/{number}/reviews"
        attempt = 1
        while True:
            try:
                response = self._send_write("submit_review", path, payload)
            except TransportError as exc:
                raise error(
                    RemoteErrorKind.NETWORK,
                    "the review request failed before any reply; it may have been submitted — "
                    "refresh the review list before retrying (a review has no idempotency key, so "
                    "it is never retried automatically)",
                    op="submit_review",
                ) from exc
            except RemoteError as exc:
                delay = self._rate_limit_delay(exc, attempt)
                if delay is None:
                    raise
                self._sleep(delay)
                attempt += 1
                continue
            return self._review(self._decode_json("submit_review", response), op="submit_review")

    # -- write internals -------------------------------------------------------------------------
    def _send_write(self, op: str, path: str, payload: Mapping[str, object]) -> HttpResponse:
        """One JSON ``POST``; transport failures stay :class:`TransportError` for the caller.

        The read path maps "no reply" to ``network`` immediately. A write cannot: whether the
        request landed decides whether a retry duplicates a comment, so the retry decision belongs
        to :meth:`post_comment` / :meth:`create_pull_request`. Only the HTTP status is normalised
        here, through the shared table (G02 D9).
        """
        body = json.dumps(dict(payload)).encode("utf-8")
        headers = {**self._headers(), **_JSON_CONTENT_TYPE}
        return self._checked(
            op,
            self._transport.request(
                "POST", build_url(self._api_base, path), headers=headers, body=body
            ),
        )

    def _rate_limit_delay(self, exc: RemoteError, attempt: int) -> float | None:
        """Wait before retrying a rate-limited write; ``None`` means "raise this error now"."""
        if exc.kind is not RemoteErrorKind.RATE_LIMITED or self._retry.exhausted(attempt):
            return None
        return self._retry.rate_limit_delay(exc.retry_after or 0.0, rand=self._rand)

    def _find_comment_by_marker(self, number: int, marker: str) -> Comment | None:
        """The comment whose raw body **starts with** ``marker`` and that **we authored** (G04 D3).

        Prefix (not substring): doc 14 §3 freezes "a Bot-authored body starts with exactly one bot
        marker", while markers inside code fences are literal text. A substring search would treat
        an unrelated comment quoting our marker inside a fence as "already posted" and silently
        suppress a genuine comment.

        **Attempt scope (V08).** ``marker`` is the attempt-scoped bot header
        (:func:`idempotency_prefix`), so two comments by the same Bot differ by their attempt id;
        the frozen Bot-only marker is still accepted for a body that carries no attempt suffix.

        **Authorship (Q02 G1).** A marker is public: it sits in the raw body of every comment we
        posted and any reader of the thread can copy it. A prefix match therefore is not proof that
        the comment is ours — a third party who posts first with our marker would suppress our
        comment and be **returned in its place**, and the caller that records the returned id in
        ``remote_comment_refs`` (doc 14 §4: the record is the proof) would mark a stranger's body
        trusted. So a match also requires ``expected_author``; with no account name the lookup can
        prove nobody's authorship and matches nothing.
        """
        if not self._expected_author:
            return None
        wanted = self._expected_author.casefold()
        for comment in self.list_comments(number):
            if not comment.raw_body.startswith(marker):
                continue
            if comment.author.login.casefold() == wanted:
                return comment
        return None

    @staticmethod
    def _validate_pull_request(params: CreatePullRequestInput) -> None:
        """Reject an unusable head/base/title before spending a request (G04 D4)."""
        for name, value in (("head", params.head), ("base", params.base), ("title", params.title)):
            if not isinstance(value, str) or not value.strip():
                raise error(
                    RemoteErrorKind.CONFLICT,
                    f"cannot create a pull request: {name} is empty (rejected before any request)",
                    op="create_pull_request",
                )
        if params.head == params.base:
            raise error(
                RemoteErrorKind.CONFLICT,
                "cannot create a pull request: head and base are the same branch "
                "(rejected before any request)",
                op="create_pull_request",
            )

    @staticmethod
    def _validate_review(review: ReviewSubmission) -> None:
        """Reject a review GitHub would refuse anyway, before spending a request (G08 D7).

        GitHub answers 422 ("Review body is required") for a ``COMMENT`` review with no text, but
        only for that event: an ``APPROVE`` needs no body. Rejecting it here keeps the failure a
        ``conflict`` with a message the page can show and makes "no request was sent" testable; the
        body itself is never validated for length or content — reviewer prose is user text.
        """
        if not isinstance(review.body, str):
            raise error(
                RemoteErrorKind.CONFLICT,
                "cannot submit a review: the body must be text (rejected before any request)",
                op="submit_review",
            )
        if review.event is ReviewEvent.COMMENT and not review.body.strip():
            raise error(
                RemoteErrorKind.CONFLICT,
                "cannot submit a comment-only review without text (rejected before any request)",
                op="submit_review",
            )


__all__ = [
    "DEFAULT_API_BASE",
    "DEFAULT_MAX_PAGES",
    "DEFAULT_PAGE_SIZE",
    "ETAG_CACHE_ENTRIES",
    "GITHUB_PLATFORM_CAPABILITIES",
    "GITHUB_READ_CAPABILITIES",
    "GitHubAdapter",
    "GitHubReadAdapter",
    "TokenProvider",
]
