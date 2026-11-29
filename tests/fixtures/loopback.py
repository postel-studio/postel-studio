"""A minimal real HTTP server for tests: loopback only, real sockets, no mocked parser (G02 D11).

The point of this fixture is that the production code under test performs **real HTTP** over
``127.0.0.1``: ``urllib`` opens a socket, a ``http.server`` thread answers with real bytes, and the
adapter/OAuth client decode/parse those bytes with their production code paths. Nothing here mocks
``json.loads`` or ``urllib``; it only stands in for GitHub's *server* side.

Capabilities the fixtures need and GitHub-like behaviour they emulate:

- route table with regexes, so a test can arm one endpoint with a specific status/body;
- a per-request log (method/path/query/headers/body) used to prove "the token is in a header",
  "no request was sent for a capability-gated write", or "If-None-Match was presented";
- ETag/If-None-Match (200 with ``ETag``, then a 304 that carries the ``ETag`` only, **no ``Link``**
  — GitHub's shape) because the adapter's cache is production code;
- one-shot *armed errors* (``arm_error``) to force 401/403/404/409/422/429/500 etc. without
  building a second dataset.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass(frozen=True, slots=True)
class Request:
    """One request the fake server received (header names lower-cased)."""

    method: str
    path: str
    query: Mapping[str, list[str]]
    headers: Mapping[str, str]
    body: bytes

    def query_first(self, name: str, default: str | None = None) -> str | None:
        values = self.query.get(name)
        return values[0] if values else default

    def json_body(self) -> Mapping[str, Any]:
        if not self.body:
            return {}
        loaded = json.loads(self.body.decode("utf-8"))
        return loaded if isinstance(loaded, dict) else {}


@dataclass(frozen=True, slots=True)
class Response:
    """One response the fake server will send."""

    status: int = 200
    body: bytes = b""
    headers: tuple[tuple[str, str], ...] = ()

    @classmethod
    def json(
        cls,
        payload: object,
        *,
        status: int = 200,
        headers: Sequence[tuple[str, str]] = (),
    ) -> Response:
        return cls(
            status=status,
            body=json.dumps(payload).encode("utf-8"),
            headers=(("Content-Type", "application/json"), *headers),
        )

    @classmethod
    def text(
        cls,
        text: str,
        *,
        status: int = 200,
        headers: Sequence[tuple[str, str]] = (),
    ) -> Response:
        return cls(
            status=status,
            body=text.encode("utf-8"),
            headers=(("Content-Type", "text/plain; charset=utf-8"), *headers),
        )


Handler = Callable[[Request], Response]


class _HTTPServer(ThreadingHTTPServer):
    """Threading server with a back-reference to the fixture that owns the routes."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, owner: FakeServer) -> None:
        self.owner = owner
        super().__init__(("127.0.0.1", 0), _Handler)


class _Handler(BaseHTTPRequestHandler):
    """Translate one HTTP exchange into a :class:`Request` and back into a :class:`Response`."""

    def do_GET(self) -> None:
        self._serve()

    def do_POST(self) -> None:
        self._serve()

    def do_PUT(self) -> None:
        self._serve()

    def do_DELETE(self) -> None:
        self._serve()

    def _serve(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        request = Request(
            method=self.command,
            path=parsed.path,
            query=urllib.parse.parse_qs(parsed.query),
            headers={name.lower(): value for name, value in self.headers.items()},
            body=self.rfile.read(length) if length else b"",
        )
        response = self.server.owner.dispatch(request)  # type: ignore[attr-defined]
        self.send_response(response.status)
        for name, value in response.headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(response.body)))
        self.end_headers()
        self.wfile.write(response.body)

    def log_message(self, format: str, *args: object) -> None:
        return  # keep pytest output clean


class FakeServer:
    """A real loopback HTTP server with a route table, request log and ETag handling."""

    def __init__(self) -> None:
        self._routes: list[tuple[str, re.Pattern[str], Handler]] = []
        self._armed: list[tuple[str, re.Pattern[str], Response]] = []
        self._requests: list[Request] = []
        self._lock = threading.Lock()
        self._server: _HTTPServer | None = None
        self._thread: threading.Thread | None = None

    # -- lifecycle -------------------------------------------------------------------------------
    def start(self) -> FakeServer:
        if self._server is not None:
            raise RuntimeError("server already started")
        self._server = _HTTPServer(self)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def __enter__(self) -> FakeServer:
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @property
    def base_url(self) -> str:
        if self._server is None:
            raise RuntimeError("server is not started")
        return f"http://127.0.0.1:{int(self._server.server_address[1])}"

    # -- routing ---------------------------------------------------------------------------------
    def route(self, method: str, pattern: str, handler: Handler) -> None:
        """Register ``handler`` for ``(method, full-path regex)``. First matching route wins."""
        self._routes.append((method.upper(), re.compile(pattern), handler))

    def arm_error(self, method: str, pattern: str, response: Response) -> None:
        """The next matching request gets ``response`` instead of its route (one shot)."""
        with self._lock:
            self._armed.append((method.upper(), re.compile(pattern), response))

    def dispatch(self, request: Request) -> Response:
        """Route one request; records it, serves an armed error if present, then applies ETags."""
        with self._lock:
            self._requests.append(request)
            for index, (method, pattern, response) in enumerate(self._armed):
                if method == request.method and pattern.fullmatch(request.path):
                    del self._armed[index]
                    return self._with_etag(request, response)
        return self._with_etag(request, self.handle(request))

    def handle(self, request: Request) -> Response:
        """Find the route for ``request``; subclasses may add behaviour (e.g. auth) before this."""
        for method, pattern, handler in self._routes:
            if method == request.method and pattern.fullmatch(request.path):
                return handler(request)
        return Response.json({"message": "Not Found"}, status=404)

    def _with_etag(self, request: Request, response: Response) -> Response:
        """GitHub-like ETag behaviour: a matching ``If-None-Match`` becomes an empty 304.

        The 304 carries the ``ETag`` **only** — it does not restate the response's other headers
        (notably ``Link``). That is how GitHub behaves (no ``Link`` on a 304; see the C02 spec and
        06-pitfalls T61), and the fixture must not be more helpful than the platform: an adapter
        that let a 304's headers decide whether another page exists would look correct here while
        silently dropping pages against real GitHub.
        """
        if request.method != "GET" or response.status != 200 or not response.body:
            return response
        headers = dict(response.headers)
        etag = headers.get("ETag")
        if etag is None:
            etag = (
                '"' + hashlib.sha256(request.path.encode() + response.body).hexdigest()[:20] + '"'
            )
            headers["ETag"] = etag
        if request.headers.get("if-none-match") == etag:
            return Response(status=304, body=b"", headers=(("ETag", etag),))
        return Response(status=response.status, body=response.body, headers=tuple(headers.items()))

    # -- request log -----------------------------------------------------------------------------
    def requests(self) -> tuple[Request, ...]:
        with self._lock:
            return tuple(self._requests)

    def requests_for(self, method: str, needle: str) -> tuple[Request, ...]:
        return tuple(
            request
            for request in self.requests()
            if request.method == method.upper() and needle in request.path
        )

    def clear_requests(self) -> None:
        with self._lock:
            self._requests.clear()


__all__ = ["FakeServer", "Handler", "Request", "Response"]
