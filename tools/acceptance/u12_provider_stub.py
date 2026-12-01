#!/usr/bin/env python3
"""A real local OpenAI-compatible SSE server for U12's browser acceptance.

Not a mock of the adapter: the kernel's `openai_chat` provider opens a TCP connection here and
parses the bytes this server writes. What is scripted is only the model's answer — and, because
U12 must prove that a level chosen **in the UI** reaches the wire, the **last request body** is
kept and served from `GET /__last` (selected fields only: model / stream / reasoning_effort /
message count). The Authorization header is never stored or echoed.

Usage (by the mjs harness): `python u12_provider_stub.py --port 0` prints the port on stdout.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Final

TEXT_ANSWER: Final = "收到。这条回复由本地假 provider 流式发出，用来验模型选择。"

_LOCK = threading.Lock()
_LAST: dict[str, Any] = {}


def _chunk(delta: dict[str, Any], finish: str | None = None) -> bytes:
    payload = {
        "id": "chatcmpl-u12",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "u12-stub",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()


def _stream_text(text: str) -> list[bytes]:
    out = [_chunk({"role": "assistant", "content": ""})]
    for index in range(0, len(text), 6):
        out.append(_chunk({"content": text[index : index + 6]}))
    out.append(_chunk({}, "stop"))
    out.append(
        b'data: {"id":"chatcmpl-u12","object":"chat.completion.chunk","created":0,'
        b'"model":"u12-stub","choices":[],"usage":{"prompt_tokens":5,"completion_tokens":3,'
        b'"total_tokens":8}}\n\n'
    )
    return out


def _selected(body: dict[str, Any]) -> dict[str, Any]:
    """The fields U12 asserts on — never the credential, never the whole prompt."""
    messages = body.get("messages")
    return {
        "model": body.get("model"),
        "stream": body.get("stream"),
        "reasoningEffort": body.get("reasoning_effort"),
        "hasReasoningKey": "reasoning_effort" in body,
        "messageCount": len(messages) if isinstance(messages, list) else 0,
        "requestCount": int(_LAST.get("requestCount", 0)) + 1,
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version: Final = "HTTP/1.1"  # type: ignore[misc]
    chunk_delay: float = 0.0

    def do_GET(self) -> None:
        if not self.path.startswith("/__last"):
            self.send_response(404)
            self.send_header("content-length", "0")
            self.end_headers()
            return
        with _LOCK:
            payload = json.dumps(_LAST, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or "0")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        with _LOCK:
            _LAST.clear()
            _LAST.update(_selected(body))
        chunks = _stream_text(TEXT_ANSWER)
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("cache-control", "no-cache")
        self.send_header("connection", "close")
        self.end_headers()
        try:
            for chunk in chunks:
                self.wfile.write(chunk)
                self.wfile.flush()
        except OSError:
            pass  # the client hung up (aborted run): not the scenario under test

    def log_message(self, fmt: str, *args: object) -> None:
        return  # the harness prints its own evidence


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="U12 provider stub (real HTTP + SSE)")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--chunk-delay", type=float, default=0.0)
    args = parser.parse_args(argv)
    Handler.chunk_delay = args.chunk_delay
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(server.server_address[1], flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
