#!/usr/bin/env python3
"""A **real local OpenAI-compatible SSE server** for Q03's performance measurements.

Same discipline as `u02_provider_stub.py` (which it deliberately does not modify: that file is
U02's frozen fixture and `u02_chat.mjs` asserts its branches): the kernel's own `openai_chat`
adapter opens a TCP connection here and parses exactly the bytes this server writes. Only the
*model's behaviour* is scripted, chosen from the last user message:

| last user message contains | behaviour |
|---|---|
| `读写` | one assistant turn with **two tool calls in one message**: `fs.read` then `fs.write`;
  the next provider round (once tool results follow the last user message) answers with a stop |
| `长` | a long text answer streamed in `--long-deltas` chunks of `--long-chars` characters
  (the append-path stress) |
| anything else | a short text answer streamed in small chunks |

Why the two extra shapes exist: Q03 measures (a) a *tool round-trip* of `fs.read` + `fs.write`
inside one turn — U02's stub scripts `fs.write` behind an approval park, which measures the
approval gate, not the round trip — and (b) a stream long enough to stress the page's delta
append path (thousands of deltas, not five).

Delays are **off by default** (`--chunk-delay 0`): every millisecond a delta spends in transit here
would be a millisecond the measurement cannot attribute to the kernel or the page.

Usage (the harness passes `--port 0` and reads the port from stdout)::

    python q03_provider_stub.py --port 0 --chunk-delay 0
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Final

TEXT_ANSWER: Final = "收到。这是本地假 provider 的固定回答，用来给回合延迟计时。"
#: The tool round-trip's file, relative to the Bot's memory workspace (the run's `workspace`).
READ_PATH: Final = "notes/input.txt"
WRITE_PATH: Final = "notes/output.txt"
WRITE_CONTENT: Final = "round-tripped by the Q03 provider stub\n"
#: The long answer is deterministic so a budget breach cannot be blamed on different content.
LONG_LINE: Final = "流式追加路径的压力行：这一段由本地假 provider 连续发出，没有真实网络延迟。"


def _piece(text: str, size: int) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


def _chunk(delta: dict[str, Any], finish: str | None = None) -> bytes:
    payload = {
        "id": "chatcmpl-q03",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "q03-stub",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()


def _stream_text(text: str, *, size: int = 6) -> list[bytes]:
    out = [_chunk({"role": "assistant", "content": ""})]
    out.extend(_chunk({"content": piece}) for piece in _piece(text, size))
    out.append(_chunk({}, "stop"))
    out.append(
        b'data: {"id":"chatcmpl-q03","object":"chat.completion.chunk","created":0,'
        b'"model":"q03-stub","choices":[],"usage":{"prompt_tokens":11,"completion_tokens":7,'
        b'"total_tokens":18}}\n\n'
    )
    return out


def _stream_tool_calls(calls: list[tuple[str, str, dict[str, Any]]]) -> list[bytes]:
    """One assistant message carrying ``calls`` as parallel tool calls.

    ``calls`` is ``[(name, call_id, arguments)]``; each argument object is streamed in fragments,
    which is how the wire format delivers them.
    """
    first: list[dict[str, Any]] = [
        {
            "index": position,
            "id": call_id,
            "type": "function",
            "function": {"name": name, "arguments": ""},
        }
        for position, (name, call_id, _) in enumerate(calls)
    ]
    out = [_chunk({"role": "assistant", "content": "", "tool_calls": first})]
    for position, (_, _, arguments) in enumerate(calls):
        wire = json.dumps(arguments, ensure_ascii=False)
        for start in range(0, len(wire), 12):
            out.append(
                _chunk(
                    {
                        "tool_calls": [
                            {"index": position, "function": {"arguments": wire[start : start + 12]}}
                        ]
                    }
                )
            )
    out.append(_chunk({}, "tool_calls"))
    return out


def _last_user_text(body: dict[str, Any]) -> str:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return ""
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            return content if isinstance(content, str) else ""
    return ""


def _tool_results_after_last_user(body: dict[str, Any]) -> list[dict[str, Any]]:
    """Tool results that belong to **this** turn (not to an earlier turn's history).

    The distinction matters for a 20-turn measurement loop: an earlier turn's tool result must not
    make the stub skip the tool call, or later turns would silently measure a plain text turn.
    """
    messages = body.get("messages")
    if not isinstance(messages, list):
        return []
    results: list[dict[str, Any]] = []
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        if message.get("role") == "user":
            break
        if message.get("role") == "tool":
            results.append(message)
    return results


class Handler(BaseHTTPRequestHandler):
    protocol_version: Final = "HTTP/1.1"  # type: ignore[misc]
    chunk_delay: float = 0.0
    long_deltas: int = 3000
    long_chars: int = 20

    def do_POST(self) -> None:
        length = int(self.headers.get("content-length") or "0")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = {}
        text = _last_user_text(body) if isinstance(body, dict) else ""
        results = _tool_results_after_last_user(body) if isinstance(body, dict) else []
        if "读写" in text:
            if results:
                chunks = _stream_text("读写完成：两个工具都执行了。")
            else:
                chunks = _stream_tool_calls(
                    [
                        ("fs_read", "call_q03_read", {"path": READ_PATH}),
                        (
                            "fs_write",
                            "call_q03_write",
                            {"path": WRITE_PATH, "content": WRITE_CONTENT},
                        ),
                    ]
                )
        elif "长" in text:
            payload = LONG_LINE * ((self.long_deltas * self.long_chars) // len(LONG_LINE) + 1)
            chunks = _stream_text(payload, size=self.long_chars)
        else:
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
                if self.chunk_delay:
                    time.sleep(self.chunk_delay)
        except OSError:
            pass  # the client hung up (aborted run): not a measurement failure

    def log_message(self, fmt: str, *args: object) -> None:
        return  # silence the stdlib request log; the harness prints its own evidence


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Q03 provider stub (real HTTP + SSE)")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--chunk-delay", type=float, default=0.0)
    parser.add_argument("--long-deltas", type=int, default=3000)
    parser.add_argument("--long-chars", type=int, default=20)
    args = parser.parse_args(argv)
    Handler.chunk_delay = args.chunk_delay
    Handler.long_deltas = args.long_deltas
    Handler.long_chars = args.long_chars
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(server.server_address[1], flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
