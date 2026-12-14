#!/usr/bin/env python3
"""A **real local OpenAI-compatible SSE server** for U02's browser acceptance.

Not a mock of the adapter: the kernel's `openai_chat` provider opens a TCP connection here and
parses the bytes this server writes, exactly as it would against a real endpoint. What is scripted
is only the *model's behaviour*, chosen from the last user message:

| last user message contains | behaviour |
|---|---|
| `工具` | one `fs.write` tool call (the run parks on the approval gate: L1 + `ask`) |
| `拒绝` | one `exec.run` tool call — the gate **refuses** it in `never` mode (U24: a denied row) |
| `慢` | a text answer streamed with `--chunk-delay` between chunks (streaming + stop) |
| `错` | stream two deltas and then a normalised `provider_error` (failed run mid-stream) |
| anything else | a short text answer streamed in small chunks |

The tool-call turn is answered from the **tool result** (the request then carries a `tool` role
message), so the same process drives a real two-round run: call → execute → answer.

Usage (by the mjs harness): `python u02_provider_stub.py --port 0` prints the port on stdout.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Final

TEXT_ANSWER: Final = "收到。这条回复由本地假 provider 流式发出，用来验会话渲染。"
# U29：Markdown 网络图片的验收答案。前两张是 https 公网地址（应显示域名占位符、点击才加载，
# 由 u29_chat_prefs.mjs 用请求拦截在本地应答）；fail 那张故意 404；其余每一张都必须被拒。
IMAGE_ANSWER: Final = (
    "图片验收：\n\n"
    "![公开图](https://img.example.com/u29.png)\n\n"
    "![开关图](https://cdn.example.com/u29.png)\n\n"
    "![失败图](https://fail.example.com/u29.png)\n\n"
    "![数据](data:image/png;base64,AAAA)\n\n"
    "![脚本](javascript:alert)\n\n"
    "![明文](http://example.com/u29.png)\n\n"
    "![相对](//example.com/u29.png)\n\n"
    "![用户信息](https://user:pass@img.example.com/u29.png)\n\n"
    "![本机名](https://localhost/u29.png)\n\n"
    "![内网名](https://intranet/u29.png)\n\n"
    "![本地域](https://nas.local/u29.png)\n\n"
    "![回环](https://127.0.0.1/u29.png)\n\n"
    "![十进制](https://2130706433/u29.png)\n\n"
    "![私网](https://10.0.0.1/u29.png)\n\n"
    "![私网二](https://192.168.1.1/u29.png)\n\n"
    "![IPv6 回环](https://[::1]/u29.png)\n\n"
    "![IPv4 映射](https://[::ffff:127.0.0.1]/u29.png)\n\n"
    "图片结束。"
)
SLOW_ANSWER: Final = (
    "这一条故意慢一点，好让验收在流式途中看状态、按停止。"
    "每 40 毫秒才来一小段，验收有足够的时间先看清「停止」这颗钮，再把它按下去。"
) * 6
ERROR_AFTER: Final = ("前半句会先到，", "然后这次运行会失败。")
# U10：写一个**已跟踪**的文件，随后的 `git.diff` 才给得出真补丁（差异卡要有原文）。
TOOL_ARGUMENTS: Final = {"path": "README.md", "content": "旧一行\n验收新写的一行。\n"}
DIFF_PATH: Final = {"path": "README.md"}
BIG_PATH: Final = {"path": "big.txt", "max_bytes": 65536}


def _piece(text: str, size: int = 6) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


def _chunk(delta: dict[str, Any], finish: str | None = None) -> bytes:
    payload = {
        "id": "chatcmpl-u02",
        "object": "chat.completion.chunk",
        "created": 0,
        "model": "u02-stub",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()


def _stream_text(text: str) -> list[bytes]:
    out = [_chunk({"role": "assistant", "content": ""})]
    out.extend(_chunk({"content": piece}) for piece in _piece(text))
    out.append(_chunk({}, "stop"))
    out.append(
        b'data: {"id":"chatcmpl-u02","object":"chat.completion.chunk","created":0,'
        b'"model":"u02-stub","choices":[],"usage":{"prompt_tokens":11,"completion_tokens":7,'
        b'"total_tokens":18}}\n\n'
    )
    return out


def _stream_tool_call(
    *,
    name: str = "fs_write",
    call_id: str = "call_u02_1",
    arguments_payload: dict[str, Any] | None = None,
) -> list[bytes]:
    arguments = json.dumps(arguments_payload or TOOL_ARGUMENTS, ensure_ascii=False)
    out = [
        _chunk(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": call_id,
                        "type": "function",
                        "function": {"name": name, "arguments": ""},
                    }
                ],
            }
        )
    ]
    for i in range(0, len(arguments), 12):
        out.append(
            _chunk({"tool_calls": [{"index": 0, "function": {"arguments": arguments[i : i + 12]}}]})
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


def _tool_results(body: dict[str, Any]) -> list[dict[str, Any]]:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return []
    return [m for m in messages if isinstance(m, dict) and m.get("role") == "tool"]


def _wire(name: str) -> str:
    """The provider-safe spelling of a tool name (`.` → `_`), i.e. what a provider actually sees.

    The kernel maps its internal `fs.write` to `fs_write` on the wire (U14), so a fake provider
    must look for the **wire** name in the history it receives — comparing against the internal
    spelling made the stub miss its own earlier call and answer the first turn again.
    """
    return name.replace(".", "_")


def _called(body: dict[str, Any], tool_name: str) -> bool:
    """True when an earlier assistant turn asked for ``tool_name`` (tool_calls in the history)."""
    messages = body.get("messages")
    if not isinstance(messages, list):
        return False
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        calls = message.get("tool_calls")
        if not isinstance(calls, list):
            continue
        for call in calls:
            fn = call.get("function") if isinstance(call, dict) else None
            if isinstance(fn, dict) and fn.get("name") in {tool_name, _wire(tool_name)}:
                return True
    return False


class Handler(BaseHTTPRequestHandler):
    protocol_version: Final = "HTTP/1.1"  # type: ignore[misc]
    chunk_delay: float = 0.0
    slow_delay: float = 0.02

    def do_POST(self) -> None:
        self._delay = self.chunk_delay
        length = int(self.headers.get("content-length") or "0")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            body = {}
        text = _last_user_text(body) if isinstance(body, dict) else ""
        chunks: list[bytes]
        results = _tool_results(body) if isinstance(body, dict) else []
        wrote = _called(body, "fs.write") if isinstance(body, dict) else False
        diffed = _called(body, "git.diff") if isinstance(body, dict) else False
        read_big = _called(body, "fs.read") if isinstance(body, dict) else False
        # U24-S01/S02：**被审批策略拒绝**的那一跑。`exec.run` 在 `never` 模式里是硬拒绝
        # （高风险 + 不询问），所以这一支只产生"一次被拒绝的调用 + 一句说明"，**不产生** diff——
        # 否则同一线程里会多出第二张差异卡，把 U02-S08 的"刷新后差异卡还在"搅浑。
        # 分支放在 `wrote` 之前：历史里有更早的 fs.write，不能让那一支抢走这一跑。
        # U29：Markdown 网络图片的答案（u29_chat_prefs.mjs）。放在最前面，关键词与其它分支不重叠。
        if "网络图片" in text:
            chunks = _stream_text(IMAGE_ANSWER)
        elif "拒绝" in text:
            if _called(body, "exec.run"):
                chunks = _stream_text("这条命令被审批策略拒绝了，我没有执行它。")
            else:
                chunks = _stream_tool_call(
                    name="exec_run", call_id="call_u02_denied", arguments_payload={"command": "ls"}
                )
        elif read_big:
            chunks = _stream_text("读完了，内容太长，工具结果被截断了。")
            self.send_big = True
        if "拒绝" in text:
            pass  # 上面那一支说了算（历史里更早的 fs.write 不许抢走这一跑）
        elif "网络图片" in text:
            pass  # U29：上面那一支已经选好了 IMAGE_ANSWER
        elif wrote and not diffed:
            # 第二次模型轮次：工具执行完了，再看一眼真实工作区差异（`git.diff` 是只读工具，
            # R05 的 low-risk 默认放行，所以这一次不会再弹审批）
            chunks = _stream_tool_call(
                name="git.diff", call_id="call_u02_2", arguments_payload=DIFF_PATH
            )
        elif wrote and diffed:
            chunks = _stream_text("已按审批结果写好文件，差异也在上面了。")
        elif results:
            chunks = _stream_text("工具执行完成。")
        elif "工具" in text:
            chunks = _stream_tool_call()
        elif "错" in text:
            chunks = [_chunk({"role": "assistant", "content": ""})]
            chunks.extend(_chunk({"content": piece}) for piece in _piece(ERROR_AFTER[0]))
            chunks.append(
                b'data: {"error": {"type": "server_error", "message": "stub failure"}}\n\n'
            )
            chunks.append(b"data: [DONE]\n\n")
        elif "截断" in text:
            chunks = _stream_tool_call(
                name="fs_read", call_id="call_u02_big", arguments_payload=BIG_PATH
            )
        elif "差异" in text:
            chunks = _stream_text("先看看工作区里改了什么。")
        elif "慢" in text:
            chunks = _stream_text(SLOW_ANSWER)
            self._delay = self.slow_delay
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
                if self._delay:
                    time.sleep(self._delay)
        except OSError:
            pass  # the client hung up (aborted run): that is the scenario under test

    def log_message(self, fmt: str, *args: object) -> None:
        return  # silence the stdlib request log; the harness prints its own evidence


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="U02 provider stub (real HTTP + SSE)")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--chunk-delay", type=float, default=0.05)
    parser.add_argument(
        "--slow-delay",
        type=float,
        default=0.02,
        help="per-chunk delay for the 慢 branch (the stop test needs a run that is still live)",
    )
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
