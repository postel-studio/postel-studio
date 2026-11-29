"""R01 · request/provider contract types (doc 16 §1, §4).

The runtime seam is only useful if the request shape is complete and immutable: a mutable request
could be edited after ``run()`` started, and a provider capability table that can be mutated is a
provider silently changing what the UI promised. R01-D6 (doc 20 U33) is also asserted here.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError

import pytest

from postel_studio.runtime import (
    ApprovalPolicy,
    ApprovalRule,
    Limits,
    McpSessionRef,
    Message,
    ModelRef,
    ProviderCapabilities,
    ToolDescriptor,
    WorkspaceRef,
)
from tests.runtime_util import make_request


def test_run_request_defaults() -> None:
    """R01-A6 / D6: documented defaults are shipped defaults (origin user, no MCP, cap 1)."""
    request = make_request()
    assert request.origin == "user"
    assert request.mcp_session is None
    assert request.approval_policy.mode == "ask"
    assert request.limits.max_subagent_depth == 1


def test_optional_request_fields_can_be_set_explicitly() -> None:
    """Everything the request can carry non-default is actually representable."""
    request = make_request()
    explicit = type(request)(
        run_id=request.run_id,
        thread_id=request.thread_id,
        bot_id=request.bot_id,
        model=request.model,
        system_prompt=request.system_prompt,
        messages=request.messages,
        tools=request.tools,
        limits=request.limits,
        approval_policy=request.approval_policy,
        workspace=request.workspace,
        mcp_session=McpSessionRef(endpoint="http://127.0.0.1:9/mcp"),
        origin="resume",
    )
    assert explicit.mcp_session is not None
    assert explicit.mcp_session.endpoint.endswith("/mcp")
    assert explicit.origin == "resume"


def test_limits_subagent_depth_default_is_one() -> None:
    """Doc 20 §2 U33, ruled by R01: M1 subagent depth is capped at one level."""
    limits = Limits(max_turns=1, max_tokens=1, wall_clock_seconds=1.0, max_tool_output_bytes=1)
    assert limits.max_subagent_depth == 1
    assert (
        Limits(
            max_turns=1,
            max_tokens=1,
            wall_clock_seconds=1.0,
            max_tool_output_bytes=1,
            max_subagent_depth=0,
        ).max_subagent_depth
        == 0
    )


def test_provider_capabilities_are_complete_and_frozen() -> None:
    """R01-A6: all six doc 16 §4 flags exist; probing surfaces the real numbers, not guesses."""
    full = ProviderCapabilities(
        tools=True,
        parallel_tool_calls=True,
        reasoning=True,
        images=False,
        max_context=128_000,
        streaming=True,
    )
    assert full.tools and full.parallel_tool_calls and full.reasoning and full.streaming
    assert not full.images
    assert full.max_context == 128_000

    minimal = ProviderCapabilities()
    assert not minimal.tools
    assert not minimal.reasoning
    assert minimal.max_context == 0, "0 means 'not probed yet', not 'zero context'"
    assert minimal.streaming, "streaming defaults on: every M1 adapter streams"


_FROZEN_CASES: list[tuple[str, object, str, object]] = [
    ("run_request", make_request(), "origin", "review"),
    (
        "limits",
        Limits(max_turns=1, max_tokens=1, wall_clock_seconds=1.0, max_tool_output_bytes=1),
        "max_turns",
        9,
    ),
    ("approval_policy", ApprovalPolicy(mode="auto"), "mode", "never"),
    ("approval_rule", ApprovalRule(tool="fs.write"), "effect", "deny"),
    ("message", Message(role="user", content="hi"), "content", "bye"),
    ("model_ref", ModelRef(provider="openai_chat", model_id="m"), "model_id", "other"),
    ("workspace_ref", WorkspaceRef(path="/tmp/w", branch="main"), "branch", "other"),
    ("mcp_session_ref", McpSessionRef(endpoint="http://127.0.0.1:9/mcp"), "endpoint", "other"),
    (
        "tool_descriptor",
        ToolDescriptor(
            name="fs.read",
            description="read",
            input_schema={"type": "object"},
            category="fs",
            risk="low",
            idempotent=True,
            timeout_ms=1000,
            max_output_bytes=4096,
            source="native",
        ),
        "name",
        "fs.write",
    ),
    ("provider_capabilities", ProviderCapabilities(tools=True), "tools", False),
]


@pytest.mark.parametrize(
    ("label", "instance", "field", "value"),
    _FROZEN_CASES,
    ids=[case[0] for case in _FROZEN_CASES],
)
def test_contract_types_are_frozen(label: str, instance: object, field: str, value: object) -> None:
    """A request mutable mid-run is a contract bug; every contract type is frozen."""
    assert label  # readable test id; the assertion below is the test
    with pytest.raises(FrozenInstanceError):
        setattr(instance, field, value)
