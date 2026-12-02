"""R03 · the turn loop driven by the **real** OpenAI Chat Completions adapter.

No SSE parser mocking, no loop mocking: ``LoopRuntime`` drives R02's wire adapter, which opens a TCP
connection to a threaded local ``http.server`` and parses the bytes it writes. That is the R03-A8
proof — the same event order and exactly one terminal event as the fake-provider tests, joined
to the real wire path, including a two-turn tool round trip whose second HTTP request body
carries the assistant `tool_calls` + tool-result history.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from postel_studio.runtime import (
    AgentRuntimeEvent,
    ApprovalEffect,
    ApprovalPolicy,
    LoopRuntime,
    ModelRef,
    ProviderCapabilities,
    RunRequest,
    ToolCall,
    ToolResult,
)
from postel_studio.runtime.openai_chat import OpenAIChatConfig, OpenAIChatProvider
from tests.openai_stub import OpenAIChatStub, StubResponse, sse_chunks
from tests.runtime_util import make_request

API_KEY = "sk-r03-secret-key-not-real"
CAPABILITIES = ProviderCapabilities(
    tools=True, parallel_tool_calls=True, reasoning=True, images=False, max_context=64_000
)
TERMINAL_TYPES = ("run.done", "run.error", "run.cancelled")


class RecordingExecutor:
    """A real executor for the wire proof: returns one scripted result and records the call."""

    def __init__(self) -> None:
        self.calls: list[ToolCall] = []

    async def execute(self, call: ToolCall) -> ToolResult:
        self.calls.append(call)
        return ToolResult(content="file body", state="ok", result={"bytes": 9})


class AllowGate:
    """A real gate that always allows (R05 will replace it with the rule matcher)."""

    async def check(self, call: ToolCall, policy: ApprovalPolicy) -> ApprovalEffect:
        return "always_allow"


def make_loop_request() -> RunRequest:
    """The R01 fixture request with the model the wire adapter is configured for."""
    return replace(make_request(), model=ModelRef(provider="openai_chat", model_id="test-model"))


def make_provider(base_url: str) -> OpenAIChatProvider:
    return OpenAIChatProvider(
        OpenAIChatConfig(
            base_url=base_url,
            api_key=API_KEY,
            model_id="test-model",
            capabilities=CAPABILITIES,
            timeout_seconds=5.0,
        )
    )


async def collect(runtime: LoopRuntime, request: RunRequest) -> list[AgentRuntimeEvent]:
    return [event async for event in runtime.run(request)]


def run(runtime: LoopRuntime, request: RunRequest) -> list[AgentRuntimeEvent]:
    return asyncio.run(collect(runtime, request))


def assert_single_terminal(events: list[AgentRuntimeEvent]) -> AgentRuntimeEvent:
    terminals = [event for event in events if event.type in TERMINAL_TYPES]
    assert len(terminals) == 1, f"expected exactly one terminal, got {[e.type for e in events]}"
    assert events[-1] is terminals[0], "terminal event is not last"
    return terminals[0]


def text_delta(text: str) -> dict[str, Any]:
    return {"choices": [{"delta": {"content": text}}]}


def finish(reason: str = "stop") -> dict[str, Any]:
    return {"choices": [{"delta": {}, "finish_reason": reason}]}


def usage(prompt: int, completion: int) -> dict[str, Any]:
    return {"choices": [], "usage": {"prompt_tokens": prompt, "completion_tokens": completion}}


def tool_call_delta(*, index: int, call_id: str, name: str, arguments: str) -> dict[str, Any]:
    return {
        "choices": [
            {
                "delta": {
                    "tool_calls": [
                        {
                            "index": index,
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": arguments},
                        }
                    ]
                }
            }
        ]
    }


def test_openai_adapter_streams_one_prompt_through_the_loop() -> None:
    """R03-A1/A8: one prompt, real HTTP, the documented event order and one terminal."""
    chunks = sse_chunks(
        text_delta("Hello"),
        finish("stop"),
        usage(5, 1),
    )
    with OpenAIChatStub(StubResponse(chunks=chunks)) as stub:
        runtime = LoopRuntime(make_provider(stub.base_url))
        events = run(runtime, make_loop_request())
        assert [event.type for event in events] == [
            "run.started",
            "turn.started",
            "text.delta",
            "text.done",
            "usage",
            "turn.done",
            "run.done",
        ]
        assert events[3].text == "Hello"  # type: ignore[union-attr]
        assert (events[4].prompt_tokens, events[4].completion_tokens) == (5, 1)  # type: ignore[union-attr]
        terminal = assert_single_terminal(events)
        assert terminal.type == "run.done"
        assert terminal.reason == "stop"  # type: ignore[union-attr]
        assert len(stub.requests) == 1
        captured = stub.requests[0]
        assert captured.path == "/v1/chat/completions"
        body = captured.json_body()
        assert body["stream"] is True
        assert body["messages"][1] == {"role": "user", "content": "hello"}
        assert body["tools"][0]["function"]["name"] == "fs_read"  # U14: wire spelling


def test_openai_adapter_tool_round_trip_uses_second_request_history() -> None:
    """R03-A2/A8/D3: the tool round trip survives the wire; the history is on the second POST."""
    first = sse_chunks(
        tool_call_delta(
            index=0, call_id="call_1", name="fs.read", arguments='{"path": "README.md"}'
        ),
        finish("tool_calls"),
    )
    second = sse_chunks(
        text_delta("README.md exists."),
        finish("stop"),
        usage(11, 3),
    )
    executor = RecordingExecutor()
    with OpenAIChatStub((StubResponse(chunks=first), StubResponse(chunks=second))) as stub:
        runtime = LoopRuntime(make_provider(stub.base_url), executor=executor, gate=AllowGate())
        events = run(runtime, make_loop_request())
        assert [event.type for event in events] == [
            "run.started",
            "turn.started",
            "text.done",
            "turn.done",
            "tool.started",
            "tool.done",
            "turn.started",
            "text.delta",
            "text.done",
            "usage",
            "turn.done",
            "run.done",
        ]
        assert len(executor.calls) == 1
        assert executor.calls[0].input == {"path": "README.md"}
        assert len(stub.requests) == 2
        first_messages = stub.requests[0].json_body()["messages"]
        assert [message["role"] for message in first_messages] == ["system", "user"]
        second_messages = stub.requests[1].json_body()["messages"]
        assert second_messages[2] == {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "fs_read", "arguments": '{"path": "README.md"}'},
                }
            ],
        }
        assert second_messages[3] == {
            "role": "tool",
            "content": "file body",
            "tool_call_id": "call_1",
            "name": "fs.read",
        }
        assert second_messages[2]["tool_calls"][0]["function"]["arguments"] == (
            '{"path": "README.md"}'
        )
        terminal = assert_single_terminal(events)
        assert terminal.type == "run.done"


def test_openai_adapter_http_error_becomes_one_run_error() -> None:
    """R03-A3/A8: a wire-level 429 surfaces through the loop as one normalised `run.error`."""
    with OpenAIChatStub(
        StubResponse(status=429, body=b'{"error": {"code": "rate_limit_exceeded"}}')
    ) as stub:
        runtime = LoopRuntime(make_provider(stub.base_url))
        events = run(runtime, make_loop_request())
        assert [event.type for event in events] == ["run.started", "turn.started", "run.error"]
        error = events[-1]
        assert error.code == "provider_rate_limit"  # type: ignore[union-attr]
        assert API_KEY not in error.message  # type: ignore[union-attr]
        assert_single_terminal(events)
        assert "text.done" not in [event.type for event in events]
