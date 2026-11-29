"""A **real** local HTTP server standing in for an OpenAI-compatible provider (R02 tests only).

Not a module mock: the adapter opens a TCP connection to this server, sends a real HTTP request,
and parses the SSE bytes the server writes. The only thing scripted is the provider's behaviour
(status, body, chunks, delays), which is exactly the boundary R02 must map.

Usage::

    with OpenAIChatStub(StubResponse(chunks=sse_chunks(payload))) as stub:
        provider = OpenAIChatProvider(config_for(stub.base_url))
        ...
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass(frozen=True, slots=True)
class CapturedRequest:
    """One request the stub received, for wire-shape assertions."""

    method: str
    path: str
    headers: dict[str, str]
    body: bytes

    def json_body(self) -> dict[str, Any]:
        """The JSON request body the adapter sent."""
        payload = json.loads(self.body)
        assert isinstance(payload, dict), f"request body is not a JSON object: {payload!r}"
        return payload


@dataclass(frozen=True, slots=True)
class StubResponse:
    """What the stub should answer with: one scripted HTTP response (body or SSE chunks)."""

    status: int = 200
    body: bytes = b""
    chunks: tuple[bytes, ...] = ()
    delay_before_headers: float = 0.0
    delay_between_chunks: float = 0.0
    content_type: str = "text/event-stream"


def sse_chunks(*payloads: dict[str, Any] | str) -> tuple[bytes, ...]:
    """Encode payload dicts (or raw data strings) as SSE chunks, ending with ``[DONE]``."""
    chunks: list[bytes] = []
    for payload in payloads:
        data = payload if isinstance(payload, str) else json.dumps(payload)
        chunks.append(f"data: {data}\n\n".encode())
    chunks.append(b"data: [DONE]\n\n")
    return tuple(chunks)


def sse_without_done(*payloads: dict[str, Any] | str) -> tuple[bytes, ...]:
    """Encode SSE chunks without the ``[DONE]`` marker (EOF-terminated streams)."""
    chunks: list[bytes] = []
    for payload in payloads:
        data = payload if isinstance(payload, str) else json.dumps(payload)
        chunks.append(f"data: {data}\n\n".encode())
    return tuple(chunks)


class OpenAIChatStub:
    """A threaded local HTTP server that records requests and writes scripted responses.

    A single :class:`StubResponse` answers every request (R02's use). A tuple of responses is
    served in order, one per request — that is how a multi-turn tool round trip is scripted (R03):
    the first response asks for a tool call, the second answers with text. Extra requests repeat
    the last
    response so a test can never hang on an exhausted script.
    """

    def __init__(self, response: StubResponse | tuple[StubResponse, ...]) -> None:
        self._responses = (response,) if isinstance(response, StubResponse) else tuple(response)
        if not self._responses:
            raise ValueError("OpenAIChatStub needs at least one response")
        self._next = 0
        self._response_lock = threading.Lock()
        self.requests: list[CapturedRequest] = []
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler_for(self))
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def response(self) -> StubResponse:
        """The first scripted response (single-response stubs also read this directly)."""
        return self._responses[0]

    def next_response(self) -> StubResponse:
        """Pop the response for the next request (the last one repeats once exhausted)."""
        with self._response_lock:
            index = min(self._next, len(self._responses) - 1)
            self._next += 1
            return self._responses[index]

    @property
    def base_url(self) -> str:
        """The loopback base URL the adapter's ``base_url`` should use."""
        port = self._server.server_address[1]
        return f"http://127.0.0.1:{port}/v1"

    def __enter__(self) -> OpenAIChatStub:
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5.0)

    def record(self, request: CapturedRequest) -> None:
        self.requests.append(request)


def _handler_for(stub: OpenAIChatStub) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length else b""
            stub.record(
                CapturedRequest(
                    method="POST",
                    path=self.path,
                    headers=dict(self.headers.items()),
                    body=body,
                )
            )
            response = stub.next_response()
            try:
                if response.delay_before_headers:
                    time.sleep(response.delay_before_headers)
                self.send_response(response.status)
                self.send_header("Content-Type", response.content_type)
                self.send_header("Connection", "close")
                if response.chunks:
                    self.end_headers()
                    for chunk in response.chunks:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                        if response.delay_between_chunks:
                            time.sleep(response.delay_between_chunks)
                else:
                    self.send_header("Content-Length", str(len(response.body)))
                    self.end_headers()
                    self.wfile.write(response.body)
            except OSError:
                # The adapter timed out and closed its side of the connection; that IS the
                # scenario under test for timeout cases, not a test failure.
                pass

        def log_message(self, format: str, *args: object) -> None:
            """Silence the stdlib request log (tests assert on captured requests instead)."""

    return Handler
