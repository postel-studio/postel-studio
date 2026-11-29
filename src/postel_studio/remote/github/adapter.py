"""GitHub read adapter: REST → PRP (doc 17 §4, G02 D8/D9).

What this module owns is **normalisation**, and nothing else:

- GitHub REST payloads → the frozen PRP types of G01 (``remote/types.py``);
- HTTP status / transport failure → exactly one of the 7 ``RemoteErrorKind`` values;
- GitHub's ``page`` + ``Link: rel="next"`` → the G01 opaque, query-bound cursor contract;
- ``ETag`` / ``If-None-Match`` → a bounded in-memory cache (a 304 reuses the cached payload).

It deliberately contains **no network code**: it takes a
:class:`postel_studio.remote.github.transport.Transport` and the tests hand it one backed by a real
loopback server (D11). It also never talks to the vault: it takes a ``token_provider`` callable, so
the refresh-on-401 logic lives in ``service.py`` and the adapter cannot accidentally persist a
token.

Scope ruling D8: this slice implements the whole **read** half of ``RemoteAdapter`` (all 12 read
operations) because the protocol is one interface; the write half is G04/G05. The adapter therefore
advertises honestly what it can do: ``capabilities() == {read}``. The *platform* fact of doc 17 §4
(``read + comment + pull_request``, never ``review`` per U31) is recorded in
:data:`GITHUB_PLATFORM_CAPABILITIES` for G04 to build on.
"""

from __future__ import annotations

import base64
import binascii
import json
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Final

from postel_studio.remote.adapter import require_capability
from postel_studio.remote.errors import RemoteErrorKind
from postel_studio.remote.github.errors import error, malformed, raise_for_response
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

#: doc 17 §4: GitHub supports these PRP capabilities. ``review`` is deliberately absent (U31).
GITHUB_PLATFORM_CAPABILITIES: Final[Capabilities] = frozenset(
    {Capability.READ, Capability.COMMENT, Capability.PULL_REQUEST}
)

#: What the G02 read adapter can actually do (D8). G04 grows this by implementing the write half.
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
            capabilities=GITHUB_READ_CAPABILITIES,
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
        comments: list[Comment] = []
        for item in raw:
            data = _mapping(item, op="list_comments", what="comment")
            comments.append(
                Comment(
                    id=str(_integer(data, "id", op="list_comments")),
                    raw_body=_optional_string(data, "body"),
                    author=_actor(data.get("user"), ""),
                    created_at=_iso_timestamp(data.get("created_at"), op="list_comments"),
                )
            )
        return tuple(comments)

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
        reviews: list[Review] = []
        for item in raw:
            data = _mapping(item, op="list_reviews", what="review")
            state_name = _string(data, "state", op="list_reviews", what="review state")
            state = _REVIEW_STATES.get(state_name)
            if state is None:
                raise malformed("list_reviews", f"unknown review state {state_name!r}")
            reviews.append(
                Review(
                    id=str(_integer(data, "id", op="list_reviews")),
                    state=state,
                    body=_optional_string(data, "body"),
                    author=_actor(data.get("user"), ""),
                    submitted_at=_iso_timestamp(data.get("submitted_at"), op="list_reviews"),
                )
            )
        return tuple(reviews)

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

    def submit_review(self, number: int, event: ReviewEvent, body: str) -> Review:
        require_capability(self.capabilities(), Capability.REVIEW, op="submit_review")
        raise error(
            RemoteErrorKind.FORBIDDEN,
            "submit_review requires the review capability, which GitHub does not declare (U31)",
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

    def _pull_request(self, payload: object) -> PullRequest:
        data = _mapping(payload, op="get_pull_request", what="pull request")
        state_name = _string(data, "state", op="get_pull_request", what="pull request state")
        try:
            state = PullRequestState(state_name)
        except ValueError as exc:
            raise malformed(
                "get_pull_request", f"unknown pull request state {state_name!r}"
            ) from exc
        base = _mapping(data.get("base"), op="get_pull_request", what="pull request base")
        head = _mapping(data.get("head"), op="get_pull_request", what="pull request head")
        return PullRequest(
            number=_integer(data, "number", op="get_pull_request"),
            title=_string(data, "title", op="get_pull_request"),
            body=_optional_string(data, "body"),
            state=state,
            draft=bool(data.get("draft", False)),
            head=self._head_ref(head, base),
            base=_string(base, "ref", op="get_pull_request", what="pull request base ref"),
            author=_actor(data.get("user"), ""),
            created_at=_iso_timestamp(data.get("created_at"), op="get_pull_request"),
            updated_at=_iso_timestamp(data.get("updated_at"), op="get_pull_request"),
        )

    @staticmethod
    def _head_ref(head: Mapping[str, object], base: Mapping[str, object]) -> str:
        """``owner:branch`` for a fork PR, plain ``branch`` for a same-repository PR (D9)."""
        ref = _string(head, "ref", op="get_pull_request", what="pull request head ref")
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
    ) -> tuple[object, Mapping[str, str]]:
        """One request → decoded JSON + response headers (the single HTTP/status/cache path)."""
        url = build_url("", path, params)
        cache_key = (op, url)
        cached = self._cache.get(cache_key)
        etag = cached[0] if cached is not None else None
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
            payload, headers = self._json(op, "GET", path, params=dict(request_params))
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


__all__ = [
    "DEFAULT_API_BASE",
    "DEFAULT_MAX_PAGES",
    "DEFAULT_PAGE_SIZE",
    "ETAG_CACHE_ENTRIES",
    "GITHUB_PLATFORM_CAPABILITIES",
    "GITHUB_READ_CAPABILITIES",
    "GitHubReadAdapter",
    "TokenProvider",
]
