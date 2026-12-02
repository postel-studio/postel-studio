"""U14 · the wire spelling of a tool name, and the guard that would have caught the bug.

The bug: we sent internal names (`fs.read`) verbatim as `tools[].function.name`, and the providers'
pattern is `^[a-zA-Z0-9_-]+$` — so **every** run with tools was rejected with HTTP 400 before the
model saw the request. 3000 tests missed it because every provider stub accepts any name and nothing
asserted the shape we send. These tests are that assertion.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from postel_studio.runtime.contract import ToolDescriptor
from postel_studio.runtime.openai_chat import (
    _chunks_from_payload,
    _wire_tool_calls,
    _wire_tools,
    tool_name_map,
    wire_tool_name,
)
from postel_studio.runtime.providers import ToolCallChunk
from postel_studio.runtime.tools.registry import ToolRegistry

from .runtime_tools_util import RecordingSink

#: The providers' own rule (OpenAI / DeepSeek: "string does not match pattern '^[a-zA-Z0-9_-]+$'").
PROVIDER_NAME = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def _tool(name: str) -> ToolDescriptor:
    """One descriptor with a legal shape; only `name` matters to these tests."""
    return ToolDescriptor(
        name=name,
        description="test tool",
        input_schema={"type": "object", "properties": {}},
        category="fs",
        risk="low",
        idempotent=False,
        timeout_ms=1000,
        max_output_bytes=1024,
        source="test",
    )


def _registry(tmp_path: Path) -> ToolRegistry:
    return ToolRegistry(tmp_path, audit=RecordingSink())


def test_every_registered_tool_has_a_provider_safe_wire_name(tmp_path: Path) -> None:
    """The guard: no registered tool may produce a name the provider would refuse.

    This is the test that was missing. It reads the **real** registry, so a new tool with a dot in
    its name fails here instead of in a user's first conversation.
    """
    descriptors = _registry(tmp_path).descriptors()
    assert descriptors, "the registry must expose tools, otherwise this test proves nothing"
    for descriptor in descriptors:
        wire = wire_tool_name(descriptor.name)
        assert PROVIDER_NAME.fullmatch(wire), (
            f"{descriptor.name!r} maps to {wire!r}, which providers reject "
            "(function.name must match ^[a-zA-Z0-9_-]+$)"
        )


def test_wire_names_are_injective_and_reversible(tmp_path: Path) -> None:
    """`wire → internal` is a bijection over one request, so a call can always be routed back."""
    descriptors = _registry(tmp_path).descriptors()
    internal = [d.name for d in descriptors]
    wire = [wire_tool_name(name) for name in internal]
    assert len(set(wire)) == len(wire), f"two tools share a wire name: {wire}"

    mapping = tool_name_map(descriptors)
    assert set(mapping) == set(wire)
    for original, spelled in zip(internal, wire, strict=True):
        assert mapping[spelled] == original, "the reverse map must restore the internal name"


def test_wire_tools_emit_provider_safe_names() -> None:
    """The outbound `tools[]` block carries the wire spelling, not the internal one."""
    [tool] = _wire_tools((_tool("fs.read"),))
    assert tool["function"]["name"] == "fs_read"
    assert PROVIDER_NAME.fullmatch(tool["function"]["name"])


def test_wire_tool_calls_emit_provider_safe_names() -> None:
    """History replay uses the same spelling — otherwise the two rounds disagree."""
    from postel_studio.runtime.contract import ToolCallRef

    [call] = _wire_tool_calls((ToolCallRef(id="call_1", name="git.diff", arguments="{}"),))
    assert call["function"]["name"] == "git_diff"
    assert PROVIDER_NAME.fullmatch(call["function"]["name"])


def test_a_streamed_wire_name_comes_back_as_the_internal_name() -> None:
    """The round trip: the model answers `fs_read`, the kernel must see `fs.read`."""
    payload = {
        "choices": [
            {
                "index": 0,
                "delta": {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_1",
                            "function": {"name": "fs_read", "arguments": ""},
                        }
                    ]
                },
            }
        ]
    }
    names = {"fs_read": "fs.read"}
    chunks = [c for c in _chunks_from_payload(payload, names) if isinstance(c, ToolCallChunk)]
    assert [c.name for c in chunks] == ["fs.read"], "nothing above the adapter may see `fs_read`"


def test_an_unknown_wire_name_is_passed_through_unchanged() -> None:
    """A hallucinated tool name reaches the loop's own "no such tool" path, never a guess."""
    payload = {
        "choices": [
            {
                "index": 0,
                "delta": {
                    "tool_calls": [
                        {"index": 0, "id": "call_1", "function": {"name": "rm_rf", "arguments": ""}}
                    ]
                },
            }
        ]
    }
    chunks = [
        c
        for c in _chunks_from_payload(payload, {"fs_read": "fs.read"})
        if isinstance(c, ToolCallChunk)
    ]
    assert [c.name for c in chunks] == ["rm_rf"]


def test_an_unencodable_or_colliding_name_fails_before_the_network() -> None:
    """A local naming bug must not become an undiagnosable 400."""
    with pytest.raises(Exception) as caught:
        tool_name_map((_tool("fs read"),))  # space: cannot be expressed on the wire
    assert "cannot be expressed" in str(caught.value)

    collide = (_tool("fs.read"), _tool("fs_read"))
    with pytest.raises(Exception) as caught:
        tool_name_map(collide)
    assert "both map to" in str(caught.value)
