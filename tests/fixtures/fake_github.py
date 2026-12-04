"""A fake GitHub REST server: real loopback HTTP, GitHub-shaped payloads (G02 D11).

This fixture stands in for the *server* side only. The adapter under test opens a real socket via
``urllib`` and parses real JSON bytes; no parser/status handler is mocked. The dataset deliberately
contains the awkward shapes the normalisation must handle:

- a classic 40-hex-sha tree with a directory, a file and a submodule (``commit``) entry;
- a file whose contents API payload has no inline content (``encoding: none``) → Git blob API;
- a binary (non-UTF-8) file → ``platform`` error, not mangled text;
- a large README and a comment body with a leading bot marker, an inline mention marker, a fenced
  marker sample and CRLF line endings → byte-for-byte pass-through;
- two pull requests (open / closed+draft), one with a **fork** head (``owner:branch`` label);
- an issue list that contains a pull request (GitHub shares the number namespace) → filtered out;
- reviews in two states, including a dismissed one;
- three **forks** (more than one page at ``page_size=2``) so ``list_forks``' cursor is exercised;
- five commits and enough branches/tags to exercise paging (``page_size=2`` by default).
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping, Sequence

from tests.fixtures.loopback import FakeServer, Request, Response

#: A valid-looking classic PAT (fine to commit: it is a fixture, and the redaction tests need the
#: real token shape so they prove the pattern, not a made-up string).
TEST_TOKEN = "ghp_" + "a" * 36

BOT_ULID = "01J8Z3K4M5N6P7Q8R9S0T1V2W3"

README_TEXT = "# demo\n\nA fixture repository for the G02 adapter tests.\n"
GUIDE_TEXT = "# guide\n\nHow to use it.\n"
APP_TEXT = "print('hello')\n"
LARGE_TEXT = "large file contents\n" * 3
BINARY_BYTES = b"\xff\xfe\x00\x01binary"

#: Raw comment body: markers intact, CRLF + LF mixed, fenced marker sample. Never normalised.
RAW_COMMENT_BODY = (
    f"<postel-b-{BOT_ULID}>收到，开始改。\r\n"
    f"请 Reviewer<postel-m-{BOT_ULID}> 看一下这个提交。\n"
    "\n"
    "```text\n"
    f"not a mention inside code: Reviewer<postel-m-{BOT_ULID}>\n"
    "```\n"
)


def _b64(data: str | bytes) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return base64.b64encode(raw).decode("ascii")


def _user(login: str, user_id: int, name: str) -> dict[str, object]:
    return {"login": login, "id": user_id, "name": name}


def _commit(sha: str, message: str, date: str, parents: Sequence[str] = ()) -> dict[str, object]:
    return {
        "sha": sha,
        "parents": [{"sha": parent} for parent in parents],
        "author": _user("octo", 111, "Octo Cat"),
        "commit": {
            "message": message,
            "author": {"name": "Octo Cat", "email": "octo@example.invalid", "date": date},
        },
    }


class FakeGitHub(FakeServer):
    """A GitHub REST/API double with a fixed dataset and GitHub-shaped pagination/ETags."""

    def __init__(self, *, token: str = TEST_TOKEN, page_size: int = 2) -> None:
        super().__init__()
        self.token = token
        self.page_size = page_size
        self.accepted_tokens: set[str] = {token}
        self.tree_truncated = False
        # Write state (G04 D7): the POST routes append here, so a retry's marker lookup sees what
        # the first attempt created — the fixture must be stateful for idempotency to be real.
        self._pull_records: list[dict[str, object]] = list(self._initial_pulls())
        self._comment_threads: dict[int, list[dict[str, object]]] = {
            number: list(items) for number, items in self._initial_comments().items()
        }
        self._review_threads: dict[int, list[dict[str, object]]] = {
            number: list(items) for number, items in self._initial_reviews().items()
        }
        self._next_comment_id = 2001
        self._next_review_id = 6001
        self._next_pull_number = 3
        self._install_routes()

    # -- endpoints -------------------------------------------------------------------------------
    def __enter__(self) -> FakeGitHub:
        self.start()
        return self

    @property
    def api_base(self) -> str:
        return f"{self.base_url}/api"

    # -- dataset ---------------------------------------------------------------------------------
    @property
    def repo(self) -> dict[str, object]:
        return {
            "id": 4242,
            "full_name": "octo/demo",
            "name": "demo",
            "owner": _user("octo", 111, "Octo Cat"),
            "default_branch": "main",
            "private": False,
        }

    @property
    def branches(self) -> list[dict[str, object]]:
        return [
            {"name": "main", "commit": {"sha": "a" * 40}},
            {"name": "feature/read", "commit": {"sha": "b" * 40}},
            {"name": "test", "commit": {"sha": "c" * 40}},
        ]

    @property
    def tags(self) -> list[dict[str, object]]:
        return [{"name": "v1.0.0", "commit": {"sha": "a" * 40}}]

    @property
    def tree(self) -> list[dict[str, object]]:
        return [
            {
                "path": "README.md",
                "mode": "100644",
                "type": "blob",
                "size": len(README_TEXT),
                "sha": "1" * 40,
            },
            {"path": "docs", "mode": "040000", "type": "tree", "sha": "2" * 40},
            {
                "path": "docs/guide.md",
                "mode": "100644",
                "type": "blob",
                "size": len(GUIDE_TEXT),
                "sha": "3" * 40,
            },
            {"path": "src", "mode": "040000", "type": "tree", "sha": "4" * 40},
            {
                "path": "src/app.py",
                "mode": "100644",
                "type": "blob",
                "size": len(APP_TEXT),
                "sha": "5" * 40,
            },
            {"path": "vendor", "mode": "160000", "type": "commit", "sha": "6" * 40},
        ]

    @property
    def contents(self) -> dict[str, dict[str, object]]:
        return {
            "README.md": {
                "type": "file",
                "path": "README.md",
                "size": len(README_TEXT),
                "sha": "1" * 40,
                "encoding": "base64",
                "content": _b64(README_TEXT),
            },
            "docs/guide.md": {
                "type": "file",
                "path": "docs/guide.md",
                "size": len(GUIDE_TEXT),
                "sha": "3" * 40,
                "encoding": "base64",
                "content": _b64(GUIDE_TEXT),
            },
            "src/app.py": {
                "type": "file",
                "path": "src/app.py",
                "size": len(APP_TEXT),
                "sha": "5" * 40,
                "encoding": "base64",
                "content": _b64(APP_TEXT),
            },
            "large.txt": {
                "type": "file",
                "path": "large.txt",
                "size": len(LARGE_TEXT),
                "sha": "c" * 40,
                "encoding": "none",
                "content": "",
            },
            "image.bin": {
                "type": "file",
                "path": "image.bin",
                "size": len(BINARY_BYTES),
                "sha": "d" * 40,
                "encoding": "base64",
                "content": _b64(BINARY_BYTES),
            },
        }

    @property
    def blobs(self) -> dict[str, str]:
        return {"c" * 40: _b64(LARGE_TEXT)}

    @property
    def commits(self) -> list[dict[str, object]]:
        return [
            _commit(f"{index:040x}", f"commit {index}", f"2026-11-2{index}T09:00:00Z", parents)
            for index, parents in enumerate(
                [(), (f"{1:040x}",), (f"{2:040x}",), (f"{3:040x}",), (f"{4:040x}",)],
                start=1,
            )
        ]

    @property
    def forks(self) -> list[dict[str, object]]:
        """Three forks, newest first (GitHub's ``sort=newest`` default; G08).

        Deliberately more than one page at the default ``page_size=2``: the adapter's cursor and the
        conformance walk have to be real, not a single flat list.
        """
        return [
            {
                "id": 7001,
                "name": "demo",
                "full_name": "mallory/demo",
                "owner": _user("mallory", 333, "Mallory"),
                "html_url": "https://github.invalid/mallory/demo",
                "created_at": "2026-11-28T15:00:00Z",
            },
            {
                "id": 7002,
                "name": "demo",
                "full_name": "ada/demo",
                "owner": _user("ada", 444, "Ada Lovelace"),
                "html_url": "https://github.invalid/ada/demo",
                "created_at": "2026-11-27T09:30:00Z",
            },
            {
                "id": 7003,
                "name": "demo-fork",
                "full_name": "grace/demo-fork",
                "owner": _user("grace", 222, "Grace Hopper"),
                "html_url": "https://github.invalid/grace/demo-fork",
                "created_at": "2026-11-24T08:00:00Z",
            },
        ]

    @property
    def pulls(self) -> list[dict[str, object]]:
        """The mutable pull request table (``POST /pulls`` appends to it)."""
        return self._pull_records

    def _initial_pulls(self) -> list[dict[str, object]]:
        return [
            {
                "number": 1,
                "title": "Add the read path",
                "body": "Adds the read adapter.\n",
                "state": "open",
                "draft": False,
                "head": {
                    "ref": "feature/read",
                    "label": "octo:feature/read",
                    "sha": "b" * 40,
                    "repo": {"full_name": "octo/demo"},
                },
                "base": {"ref": "main", "repo": {"full_name": "octo/demo"}},
                "user": _user("octo", 111, "Octo Cat"),
                "created_at": "2026-11-25T10:00:00Z",
                "updated_at": "2026-11-26T10:00:00Z",
            },
            {
                "number": 2,
                "title": "Old experiment",
                "body": "",
                "state": "closed",
                "draft": True,
                "head": {
                    "ref": "experiment",
                    "label": "someone:experiment",
                    "sha": "e" * 40,
                    "repo": {"full_name": "someone/demo"},
                },
                "base": {"ref": "main", "repo": {"full_name": "octo/demo"}},
                "user": _user("grace", 222, "Grace Hopper"),
                "created_at": "2026-11-21T08:00:00Z",
                "updated_at": "2026-11-22T08:00:00Z",
            },
        ]

    @property
    def issues(self) -> list[dict[str, object]]:
        return [
            # GitHub's /issues list includes pull requests; the adapter must filter this one out.
            {
                "number": 1,
                "title": "Add the read path",
                "body": "",
                "state": "open",
                "labels": [],
                "user": _user("octo", 111, "Octo Cat"),
                "pull_request": {"url": "https://api.github.invalid/pulls/1"},
            },
            {
                "number": 3,
                "title": "Marker rendering puzzle",
                "body": "See the README fence.\n",
                "state": "open",
                "labels": [{"name": "design"}, {"name": "m3"}],
                "user": _user("grace", 222, "Grace Hopper"),
            },
            {
                "number": 4,
                "title": "Ship the seam",
                "body": "",
                "state": "closed",
                "labels": [],
                "user": _user("octo", 111, "Octo Cat"),
            },
        ]

    @property
    def comments(self) -> dict[int, list[dict[str, object]]]:
        """The mutable comment threads (``POST /issues/{n}/comments`` appends to them)."""
        return self._comment_threads

    def _initial_comments(self) -> dict[int, list[dict[str, object]]]:
        return {
            1: [
                {
                    "id": 1001,
                    "body": RAW_COMMENT_BODY,
                    "user": _user("octo", 111, "Octo Cat"),
                    "created_at": "2026-11-25T11:00:00Z",
                },
                {
                    "id": 1002,
                    "body": "LGTM, thanks.",
                    "user": _user("grace", 222, "Grace Hopper"),
                    "created_at": "2026-11-26T09:00:00Z",
                },
            ],
            2: [
                {
                    "id": 1003,
                    "body": "Closing this; superseded.",
                    "user": _user("grace", 222, "Grace Hopper"),
                    "created_at": "2026-11-22T09:00:00Z",
                }
            ],
        }

    @property
    def reviews(self) -> dict[int, list[dict[str, object]]]:
        """The mutable review table (``POST /pulls/{n}/reviews`` appends to it)."""
        return self._review_threads

    def _initial_reviews(self) -> dict[int, list[dict[str, object]]]:
        return {
            1: [
                {
                    "id": 5001,
                    "state": "APPROVED",
                    "body": "Looks good to me.",
                    "user": _user("grace", 222, "Grace Hopper"),
                    "submitted_at": "2026-11-26T12:00:00Z",
                },
                {
                    "id": 5002,
                    "state": "DISMISSED",
                    "body": "Superseded by a later review.",
                    "user": _user("grace", 222, "Grace Hopper"),
                    "submitted_at": "2026-11-26T13:00:00Z",
                },
            ]
        }

    # -- auth ------------------------------------------------------------------------------------
    def handle(self, request: Request) -> Response:
        if request.path.startswith("/api/"):
            authorization = request.headers.get("authorization", "")
            if authorization not in {f"Bearer {token}" for token in self.accepted_tokens}:
                return Response.json({"message": "Bad credentials"}, status=401)
        return super().handle(request)

    # -- routes ----------------------------------------------------------------------------------
    def _paginate(self, request: Request, items: Sequence[object], path: str) -> Response:
        per_page_text = request.query_first("per_page", str(self.page_size)) or str(self.page_size)
        page_text = request.query_first("page", "1") or "1"
        try:
            per_page = max(1, int(per_page_text))
            page = max(1, int(page_text))
        except ValueError:
            return Response.json({"message": "Invalid pagination"}, status=422)
        start = (page - 1) * per_page
        chunk = list(items[start : start + per_page])
        headers: list[tuple[str, str]] = []
        if start + per_page < len(items):
            next_url = f"{self.base_url}{path}?page={page + 1}&per_page={per_page}"
            headers.append(("Link", f'<{next_url}>; rel="next"'))
        return Response.json(chunk, headers=tuple(headers))

    def _install_routes(self) -> None:
        self.route("GET", r"/api/repos/octo/demo", lambda request: Response.json(self.repo))
        self.route("GET", r"/api/user", self._user_route)

        self.route(
            "GET",
            r"/api/repos/octo/demo/branches",
            lambda request: self._paginate(request, self.branches, request.path),
        )
        self.route(
            "GET",
            r"/api/repos/octo/demo/tags",
            lambda request: self._paginate(request, self.tags, request.path),
        )
        self.route("GET", r"/api/repos/octo/demo/git/trees/[^/]+", self._tree_route)
        self.route("GET", r"/api/repos/octo/demo/contents/(?P<path>.+)", self._contents_route)
        self.route("GET", r"/api/repos/octo/demo/readme", self._readme_route)
        self.route(
            "GET",
            r"/api/repos/octo/demo/commits",
            lambda request: self._paginate(request, self.commits, request.path),
        )
        self.route(
            "GET",
            r"/api/repos/octo/demo/pulls",
            lambda request: self._paginate(request, self._pulls_for(request), request.path),
        )
        self.route("GET", r"/api/repos/octo/demo/pulls/(?P<number>\d+)", self._pull_route)
        self.route(
            "GET",
            r"/api/repos/octo/demo/issues",
            lambda request: self._paginate(request, self._issues_for(request), request.path),
        )
        self.route(
            "GET", r"/api/repos/octo/demo/issues/(?P<number>\d+)/comments", self._comments_route
        )
        self.route("GET", r"/api/repos/octo/demo/issues/(?P<number>\d+)", self._issue_route)
        self.route(
            "GET", r"/api/repos/octo/demo/pulls/(?P<number>\d+)/reviews", self._reviews_route
        )
        self.route("GET", r"/api/repos/octo/demo/git/blobs/(?P<sha>[0-9a-f]+)", self._blob_route)
        self.route(
            "GET",
            r"/api/repos/octo/demo/forks",
            lambda request: self._paginate(request, self.forks, request.path),
        )
        # Write endpoints (G04 D7): real POST routes that mutate the dataset above.
        self.route(
            "POST",
            r"/api/repos/octo/demo/issues/(?P<number>\d+)/comments",
            self._post_comment_route,
        )
        self.route("POST", r"/api/repos/octo/demo/pulls", self._create_pull_route)
        self.route(
            "POST",
            r"/api/repos/octo/demo/pulls/(?P<number>\d+)/reviews",
            self._submit_review_route,
        )

    def _user_route(self, request: Request) -> Response:
        return Response.json(
            {"id": 111, "login": "octo", "name": "Octo Cat"},
            headers=(("X-OAuth-Scopes", "repo, read:user"),),
        )

    def _tree_route(self, request: Request) -> Response:
        if request.query_first("recursive") != "1":
            return Response.json({"message": "Not Found"}, status=404)
        return Response.json({"sha": "a" * 40, "truncated": self.tree_truncated, "tree": self.tree})

    def _contents_route(self, request: Request) -> Response:
        path = request.path.split("/contents/", 1)[1]
        if path in {"docs", "src"}:
            # GitHub returns a JSON array for a directory; the adapter must not treat it as a file.
            return Response.json(
                [{"type": "file", "path": f"{path}/placeholder.md", "name": "placeholder.md"}]
            )
        payload = self.contents.get(path)
        if payload is None:
            return Response.json({"message": "Not Found"}, status=404)
        return Response.json(payload)

    def _readme_route(self, request: Request) -> Response:
        return Response.json(
            {
                "type": "file",
                "path": "README.md",
                "sha": "1" * 40,
                "encoding": "base64",
                "content": _b64(README_TEXT),
            }
        )

    def _blob_route(self, request: Request) -> Response:
        sha = request.path.rsplit("/", 1)[-1]
        content = self.blobs.get(sha)
        if content is None:
            return Response.json({"message": "Not Found"}, status=404)
        return Response.json({"sha": sha, "encoding": "base64", "content": content})

    def _pulls_for(self, request: Request) -> list[dict[str, object]]:
        state = request.query_first("state", "open")
        if state in (None, "all"):
            return self.pulls
        return [pull for pull in self.pulls if pull["state"] == state]

    def _issues_for(self, request: Request) -> list[dict[str, object]]:
        state = request.query_first("state", "open")
        issues = self.issues
        if state in (None, "all"):
            return issues
        return [issue for issue in issues if issue["state"] == state]

    def _pull_route(self, request: Request) -> Response:
        number = int(request.path.rsplit("/", 1)[-1])
        for pull in self.pulls:
            if pull["number"] == number:
                return Response.json(pull)
        return Response.json({"message": "Not Found"}, status=404)

    def _issue_route(self, request: Request) -> Response:
        number = int(request.path.rsplit("/", 1)[-1])
        for issue in self.issues:
            if issue["number"] == number:
                # Real GitHub returns the PR payload (with the pull_request key) for a PR number.
                return Response.json(issue)
        return Response.json({"message": "Not Found"}, status=404)

    def _comments_route(self, request: Request) -> Response:
        number = int(request.path.split("/issues/", 1)[1].split("/", 1)[0])
        if number not in self.comments:
            if number in self._known_numbers():
                # A real issue/PR with no comments yet is an empty list, not a 404.
                return self._paginate(request, [], request.path)
            return Response.json({"message": "Not Found"}, status=404)
        return self._paginate(request, self.comments[number], request.path)

    def _reviews_route(self, request: Request) -> Response:
        number = int(request.path.split("/pulls/", 1)[1].split("/", 1)[0])
        if number not in self.reviews:
            return Response.json({"message": "Not Found"}, status=404)
        return self._paginate(request, self.reviews[number], request.path)

    # -- write endpoints (G04 D7) ----------------------------------------------------------------
    def seed_comment(self, number: int, body: str) -> dict[str, object]:
        """Add a comment directly to a thread (test setup without an HTTP round trip)."""
        comment: dict[str, object] = {
            "id": self._next_comment_id,
            "body": body,
            "user": _user("octo", 111, "Octo Cat"),
            "created_at": "2026-11-30T00:00:00Z",
        }
        self._next_comment_id += 1
        self._comment_threads.setdefault(number, []).append(comment)
        return comment

    def _known_numbers(self) -> set[int]:
        """Issue+PR numbers: GitHub shares the number namespace on ``/issues/{n}/comments``."""
        issue_numbers = {int(str(issue["number"])) for issue in self.issues}
        pull_numbers = {int(str(pull["number"])) for pull in self.pulls}
        return issue_numbers | pull_numbers

    def _post_comment_route(self, request: Request) -> Response:
        """Create an issue/PR comment: mutate the thread, return the GitHub-shaped 201 payload."""
        number = int(request.path.split("/issues/", 1)[1].split("/", 1)[0])
        if number not in self._known_numbers():
            return Response.json({"message": "Not Found"}, status=404)
        body = request.json_body().get("body")
        if not isinstance(body, str):
            return Response.json(
                {"message": "Validation Failed", "errors": [{"field": "body"}]}, status=422
            )
        comment: dict[str, object] = {
            "id": self._next_comment_id,
            "body": body,
            "user": _user("octo", 111, "Octo Cat"),
            "created_at": "2026-11-30T00:00:00Z",
        }
        self._next_comment_id += 1
        self._comment_threads.setdefault(number, []).append(comment)
        return Response.json(comment, status=201)

    def _submit_review_route(self, request: Request) -> Response:
        """Submit a review, with GitHub's shapes: 404 for an unknown PR, 422 for a bad event/body.

        GitHub answers 422 (``Validation Failed``) when ``event`` is missing or not one of the three
        literals, and when a ``COMMENT`` review has no body; both must reach the adapter as
        ``conflict`` through the shared status table (G08 D7).
        """
        number = int(request.path.split("/pulls/", 1)[1].split("/", 1)[0])
        if number not in {int(str(pull["number"])) for pull in self.pulls}:
            return Response.json({"message": "Not Found"}, status=404)
        payload = request.json_body()
        event = payload.get("event")
        if event not in {"APPROVE", "REQUEST_CHANGES", "COMMENT"}:
            return Response.json(
                {"message": "Validation Failed", "errors": [{"field": "event"}]}, status=422
            )
        body = payload.get("body")
        if event == "COMMENT" and (not isinstance(body, str) or not body.strip()):
            return Response.json(
                {"message": "Review body is required", "errors": [{"field": "body"}]}, status=422
            )
        state = {
            "APPROVE": "APPROVED",
            "REQUEST_CHANGES": "CHANGES_REQUESTED",
            "COMMENT": "COMMENTED",
        }[str(event)]
        review: dict[str, object] = {
            "id": self._next_review_id,
            "state": state,
            "body": body if isinstance(body, str) else "",
            "user": _user("octo", 111, "Octo Cat"),
            "submitted_at": "2026-11-30T00:00:00Z",
        }
        self._next_review_id += 1
        self._review_threads.setdefault(number, []).append(review)
        return Response.json(review, status=201)

    def _create_pull_route(self, request: Request) -> Response:
        """Create a pull request, with GitHub's 422 shapes (missing fields / bad ref / dupe)."""
        payload = request.json_body()
        head = payload.get("head")
        base = payload.get("base")
        title = payload.get("title")
        missing = [
            {"field": name}
            for name, value in (("head", head), ("base", base), ("title", title))
            if not isinstance(value, str) or not value.strip()
        ]
        if missing:
            return Response.json({"message": "Validation Failed", "errors": missing}, status=422)
        assert isinstance(head, str)
        assert isinstance(base, str)
        assert isinstance(title, str)
        branches = {str(branch["name"]) for branch in self.branches}
        for name, ref in (("head", head), ("base", base)):
            if ref not in branches:
                return Response.json(
                    {"message": f"No commits between main and {ref} ({name})"}, status=422
                )
        for pull in self.pulls:
            pull_head = pull.get("head")
            pull_base = pull.get("base")
            if (
                pull.get("state") == "open"
                and isinstance(pull_head, Mapping)
                and isinstance(pull_base, Mapping)
                and pull_head.get("ref") == head
                and pull_base.get("ref") == base
            ):
                return Response.json(
                    {"message": f"A pull request already exists for octo:{head}."}, status=422
                )
        number = self._next_pull_number
        self._next_pull_number += 1
        created: dict[str, object] = {
            "number": number,
            "title": title,
            "body": payload.get("body") if isinstance(payload.get("body"), str) else "",
            "state": "open",
            "draft": payload.get("draft") is True,
            "head": {
                "ref": head,
                "label": f"octo:{head}",
                "sha": "f" * 40,
                "repo": {"full_name": "octo/demo"},
            },
            "base": {"ref": base, "repo": {"full_name": "octo/demo"}},
            "user": _user("octo", 111, "Octo Cat"),
            "created_at": "2026-11-30T00:00:00Z",
            "updated_at": "2026-11-30T00:00:00Z",
        }
        self.pulls.append(created)
        return Response.json(created, status=201)


def raw_json(response: Response) -> object:
    """Decode a fixture response body (used by tests that assert on the wire shape)."""
    return json.loads(response.body.decode("utf-8"))


__all__ = [
    "BOT_ULID",
    "RAW_COMMENT_BODY",
    "README_TEXT",
    "TEST_TOKEN",
    "FakeGitHub",
    "raw_json",
]
