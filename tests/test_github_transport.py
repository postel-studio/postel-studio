"""G02 D1/D9: the one HTTP transport — real sockets, real status objects, no ``requests``.

The transport is the only module allowed to import ``urllib``/``socket``; it must turn 4xx/5xx into
:class:`HttpResponse` (the adapter normalises them) and must turn "no reply" into
:class:`TransportError`. Both behaviours are tested against a real loopback server, plus one real
timeout (small enough not to slow CI).
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest

from postel_studio.remote.github.transport import (
    HttpResponse,
    TransportError,
    UrllibTransport,
    build_url,
)
from tests.fixtures.loopback import FakeServer, Request, Response


@pytest.fixture
def server() -> Iterator[FakeServer]:
    with FakeServer() as running:
        running.route("GET", r"/ok", lambda request: Response.json({"ok": True}))
        running.route(
            "GET",
            r"/missing",
            lambda request: Response.json({"message": "Not Found"}, status=404),
        )

        def slow(request: Request) -> Response:
            time.sleep(0.3)
            return Response.json({"slow": True})

        running.route("GET", r"/slow", slow)
        yield running


def test_200_returns_status_headers_and_body(server: FakeServer) -> None:
    response = UrllibTransport(timeout=5.0).request("GET", f"{server.base_url}/ok")
    assert isinstance(response, HttpResponse)
    assert response.status == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json_text() == '{"ok": true}'
    assert server.requests()[0].headers["user-agent"] == "postel-studio"


def test_4xx_is_a_response_not_an_exception(server: FakeServer) -> None:
    response = UrllibTransport(timeout=5.0).request("GET", f"{server.base_url}/missing")
    assert response.status == 404
    assert "Not Found" in response.json_text()


def test_timeout_becomes_a_typed_transport_error(server: FakeServer) -> None:
    with pytest.raises(TransportError) as excinfo:
        UrllibTransport(timeout=0.05).request("GET", f"{server.base_url}/slow")
    assert excinfo.value.timed_out is True


def test_unreachable_host_becomes_a_transport_error() -> None:
    with pytest.raises(TransportError) as excinfo:
        UrllibTransport(timeout=0.2).request("GET", "http://127.0.0.1:1/nope")
    assert excinfo.value.timed_out is False
    # The message never includes the URL: it can carry query parameters in production.
    assert "127.0.0.1" not in str(excinfo.value)


def test_build_url_quotes_paths_and_encodes_parameters() -> None:
    assert build_url("https://api.example", "/repos/o/n", {"state": "all", "per_page": 100}) == (
        "https://api.example/repos/o/n?state=all&per_page=100"
    )
    assert build_url("https://api.example/", "repos/o/n", None) == "https://api.example/repos/o/n"
    assert build_url("https://api.example", "/contents/a b/c#d", None) == (
        "https://api.example/contents/a%20b/c%23d"
    )
    assert build_url("https://api.example", "/x", {"empty": None}) == "https://api.example/x"


def test_query_parameters_are_sent_by_the_transport(server: FakeServer) -> None:
    transport = UrllibTransport(timeout=5.0)
    transport.request("GET", f"{server.base_url}/ok", params={"state": "open", "per_page": 2})
    request = server.requests()[0]
    assert request.query_first("state") == "open"
    assert request.query_first("per_page") == "2"


def test_a_malformed_url_is_a_typed_transport_error() -> None:
    """C08 D4: every pre-response failure is ``TransportError``, never a stdlib leak.

    ``http.client.InvalidURL`` is an ``HTTPException`` (not ``URLError``/``OSError``) and
    ``urllib.request.Request(...)`` rejects a bad IPv6 URL with a bare ``ValueError``. Both used to
    escape this seam — and ``InvalidURL``'s own message quotes the authority, which is where a
    ``user:password@`` userinfo sits.
    """
    transport = UrllibTransport(timeout=0.2)
    for url in ("https://postel.invalid:99999/x", "https://[bad/x"):
        with pytest.raises(TransportError) as excinfo:
            transport.request("GET", url)
        assert excinfo.value.timed_out is False
        # the message is the exception *class name*, never the URL or a fragment of it
        assert "postel.invalid" not in str(excinfo.value)
        assert "bad" not in str(excinfo.value)
