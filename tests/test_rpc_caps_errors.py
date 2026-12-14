"""D04 · caps, registered error codes, deferred methods and the real-kernel WS end-to-end path.

Three kinds of proof live here:

1. **Error-code contract**: `07 §1.3`'s table, `api/errors.ERROR_TEXT` and the literals used in
   `src/` are reconciled in one place. Adding a code to only one side fails.
2. **Honest unsupported operations**: the deferred D04b groups are absent from the dispatch table
   and answer `UNKNOWN_METHOD`; over-limit input answers `INVALID_PARAMS` (never a clamp).
3. **Real kernel end-to-end**: a real uvicorn on a real port, a real WebSocket, the real gateway,
   and a real `LoopRuntime` + R02 fake provider injected through the `RunFactory` seam — the event
   topics arrive over the same envelope U02 will consume, and `thread.subscribe` is
   connection-level.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
import websockets

from postel_studio.api import errors, frames, gateway
from postel_studio.api.protocol_rpc import SettingsService
from postel_studio.api.protocol_store import SettingsStore
from postel_studio.api.runs import DEFAULT_LIMITS, RunSpec
from postel_studio.domain.protocol import Settings
from postel_studio.runtime.contract import (
    ApprovalPolicy,
    ModelRef,
    RunRequest,
    WorkspaceRef,
)
from postel_studio.runtime.fake import FakeProvider, canonical_script
from postel_studio.runtime.loop import LoopRuntime
from tests.gateway_util import decode_frame, frame_error_code, frame_result, in_process_kernel

DOC = Path(__file__).resolve().parents[1] / "docs/design/07-api-contract.md"
SRC = Path(__file__).resolve().parents[1] / "src/postel_studio"


def _documented_frame_codes() -> set[str]:
    """The frame codes of 07 §1.3's main table (stops at the process-start table)."""
    text = DOC.read_text(encoding="utf-8")
    section = text.split("#### 进程启动错误码", 1)[0]
    codes = set(re.findall(r"^\| `([A-Z_]+)` \| \d+ \|", section, re.MULTILINE))
    assert codes, "could not parse 07 §1.3"
    return codes


def test_new_error_codes_are_registered_in_the_contract_and_error_text() -> None:
    documented = _documented_frame_codes()
    assert {"RUN_BUSY", "REMOTE_AUTH"} <= documented
    assert set(errors.ERROR_TEXT) == documented, sorted(set(errors.ERROR_TEXT) ^ documented)
    assert errors.user_text("RUN_BUSY") != errors.UNKNOWN_CODE_TEXT
    assert errors.user_text("REMOTE_AUTH") != errors.UNKNOWN_CODE_TEXT


def test_every_code_literal_used_in_src_is_registered() -> None:
    """A frame code smuggled into `src/` without registering it is a contract break."""
    pattern = re.compile(
        r"(?:FrameError|_fail|StoreStateError|StateError)\(\s*[\"']([A-Z][A-Z0-9_]+)[\"']"
    )
    found: dict[str, set[str]] = {}
    for path in SRC.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            found.setdefault(match.group(1), set()).add(str(path.relative_to(SRC)))
    assert found, "the scanner found no code literals; the pattern is wrong"
    unregistered = {code: files for code, files in found.items() if code not in errors.ERROR_TEXT}
    # Runtime/provider codes are *not* frame codes (doc 16 §4); allow only those named constants.
    allowed_runtime = {"ADAPTER_UNAVAILABLE", "INTERNAL", "INVALID_PARAMS"}
    unregistered = {
        code: files for code, files in unregistered.items() if code not in allowed_runtime
    }
    assert not unregistered, unregistered


def _providers() -> gateway.Providers:
    def unexpected(*args: object, **kwargs: object) -> object:
        raise AssertionError("a deferred/unknown method must not call a provider")

    return gateway.Providers(
        **cast(
            Any,
            {field.name: unexpected for field in dataclasses.fields(gateway.Providers)},
        )
    )


def test_deferred_method_groups_are_unknown_method() -> None:
    """D04b registered the four deferred groups, so what is left must still refuse honestly."""
    providers = _providers()
    deferred = [
        # Registered since D04b (they were deferred by D04): the absence check moved to
        # `tests/test_d04b_rpc_groups.py`, which asserts each one reaches its handler.
        "worktree.remove",
        "worktree.rebase",
        "workstream.rebase",
        "submission.resubmit",
        "submission.abandon",
        "review.revert",
        "session.transcript",
        "session.compact",
        # `task.list` left this list in D07: it is served now (the Actions tab's read), and
        # `tests/protocol_cases.py` covers its payload/refusals in the conformance suite.
        "system.echo.x",
    ]
    for method in deferred:
        with pytest.raises(frames.FrameError) as caught:
            gateway.dispatch(method, {}, providers)
        assert caught.value.code == frames.UNKNOWN_METHOD, method


def test_caps_are_enforced_not_advertised() -> None:
    from postel_studio.domain import protocol

    with pytest.raises(protocol.ProtocolError):
        protocol.page_size({"limit": protocol.PAGE_SIZE_MAX + 1})
    with pytest.raises(protocol.ProtocolError):
        protocol.require_text(
            {"body": "x" * (protocol.MESSAGE_MAX_CHARS + 1)},
            "body",
            max_chars=protocol.MESSAGE_MAX_CHARS,
        )
    with pytest.raises(protocol.ProtocolError):
        protocol.require_list_of_ids(
            {"m": ["x"] * (protocol.MENTIONS_MAX + 1)}, "m", max_items=protocol.MENTIONS_MAX
        )
    # Tool output is truncated (with a marker) rather than silently shortened.
    text, truncated = protocol.bounded_bytes("a" * (protocol.TOOL_OUTPUT_MAX_BYTES + 1))
    assert truncated is True and text.endswith(protocol.TRUNCATION_MARKER)


def test_settings_get_defaults_set_and_validation(state_home: Path) -> None:
    store = SettingsStore()
    service = SettingsService(store)
    assert service.get({}) == {
        "defaultProvider": None,
        "defaultModel": None,
        "defaultApprovalMode": "ask",
        "theme": None,
        # D08: the fifth key, "never chosen" on a fresh install.
        "defaultReasoning": None,
        # U07-S19: the four M5 keys, with their documented defaults.
        "density": "comfortable",
        "locale": "zh-CN",
        "timezone": "Asia/Shanghai",
        "chatPreferences": {
            "enterToSend": True,
            "showToolActivity": True,
            "streamReplies": True,
            "autoLoadImages": False,
        },
        # U28: every settings payload carries the (empty) custom approval-rule list.
        "approvalRules": [],
        # U27: the local identity and the global checkout cap, with their defaults.
        "localIdentity": {"name": "local", "color": "#3ec5a8"},
        "checkoutLimit": 8,
    }
    assert service.set({"defaultProvider": "openai_chat", "defaultModel": "m1"}) == {
        "defaultProvider": "openai_chat",
        "defaultModel": "m1",
        "defaultApprovalMode": "ask",
        "theme": None,
        "defaultReasoning": None,
        "density": "comfortable",
        "locale": "zh-CN",
        "timezone": "Asia/Shanghai",
        "chatPreferences": {
            "enterToSend": True,
            "showToolActivity": True,
            "streamReplies": True,
            "autoLoadImages": False,
        },
        "approvalRules": [],
        "localIdentity": {"name": "local", "color": "#3ec5a8"},
        "checkoutLimit": 8,
    }
    # D04b D11: the one appearance key the kernel owns; `null` clears it, the set is closed.
    assert service.set({"theme": "light"})["theme"] == "light"
    assert service.get({})["theme"] == "light"
    assert service.set({"theme": None})["theme"] is None
    with pytest.raises(frames.FrameError) as bad_theme:
        service.set({"theme": "purple"})
    assert bad_theme.value.code == "INVALID_PARAMS"
    assert service.get({})["defaultModel"] == "m1"
    merged = service.set({"defaultApprovalMode": "never"})
    assert merged["defaultApprovalMode"] == "never"
    assert service.set({"defaultProvider": None})["defaultProvider"] is None
    with pytest.raises(frames.FrameError) as caught:
        service.set({"unknownKey": 1})
    assert caught.value.code == "INVALID_PARAMS"
    with pytest.raises(frames.FrameError):
        service.set({"defaultProvider": ""})
    # 0600 on disk (the settings file is user data).
    assert oct(store.path.stat().st_mode & 0o777) == "0o600"


def test_settings_corrupt_file_degrades_to_defaults(state_home: Path) -> None:
    store = SettingsStore()
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text("{not json", encoding="utf-8")
    assert SettingsService(store).get({})["defaultApprovalMode"] == "ask"
    store.path.write_text(
        json.dumps({"defaultApprovalMode": 42, "unknown": True}), encoding="utf-8"
    )
    assert SettingsService(store).get({})["defaultApprovalMode"] == "ask"


# ---------------------------------------------------------------------------
# Real kernel over a real WebSocket
# ---------------------------------------------------------------------------


class _WsRunFactory:
    """The RunFactory seam with a real LoopRuntime + R02 fake provider."""

    def build(self, spec: RunSpec) -> tuple[LoopRuntime, RunRequest]:
        runtime = LoopRuntime(FakeProvider(script=canonical_script()))
        request = RunRequest(
            run_id=spec.run_id,
            thread_id=spec.thread_id,
            bot_id=spec.bot_id,
            model=ModelRef(provider=spec.provider, model_id=spec.model),
            system_prompt=spec.system_prompt,
            messages=spec.history,
            tools=(),
            limits=DEFAULT_LIMITS,
            approval_policy=ApprovalPolicy(mode="ask"),
            workspace=WorkspaceRef(path=spec.workspace_path, branch=spec.workspace_branch),
        )
        return runtime, request


ALL_TOPICS = [
    "thread.message.created",
    "thread.message.delta",
    "thread.message.done",
    "run.started",
    "run.updated",
    "agent.tool.started",
    "agent.tool.done",
    "approval.requested",
    "workspace.updated",
]


async def _call(
    ws: Any, request_id: str, method: str, params: dict[str, object]
) -> dict[str, object]:
    await ws.send(json.dumps({"type": "req", "id": request_id, "method": method, "params": params}))
    while True:
        frame = decode_frame(await ws.recv())
        if frame.get("type") == "res" and frame.get("id") == request_id:
            return frame


@pytest.fixture
def settings_file_written(state_home: Path) -> Iterator[None]:
    """Configure a provider/model so the run factory's spec resolves (D04's settings path)."""
    SettingsStore().write(Settings(default_provider="openai_chat", default_model="test-model"))
    yield


def test_real_kernel_ws_end_to_end_run_events_and_caps(
    settings_file_written: None,
) -> None:
    app_kwargs: dict[str, object] = {"run_factory": _WsRunFactory()}
    with in_process_kernel("/gateway/d04", app_kwargs=app_kwargs) as kernel:
        ticket, ws_path = kernel.fetch_page()

        async def scenario() -> tuple[dict[str, object], list[dict[str, object]], str]:
            async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
                await _call(ws, "s1", "subscribe", {"topics": ALL_TOPICS})
                bot = await _call(ws, "b1", "bot.create", {"name": "builder"})
                bot_id = frame_result(bot)["data"]["botId"]  # type: ignore[index]
                thread = await _call(ws, "t1", "thread.create", {"kind": "bot", "botId": bot_id})
                thread_id = frame_result(thread)["data"]["threadId"]  # type: ignore[index]
                # Send without `_call`: the user-message event is published *before* the response
                # frame, so a response-only helper would swallow exactly the event under test.
                await ws.send(
                    json.dumps(
                        {
                            "type": "req",
                            "id": "t2",
                            "method": "thread.send",
                            "params": {"threadId": thread_id, "body": "hi"},
                        }
                    )
                )
                events: list[dict[str, object]] = []
                sent: dict[str, object] = {}
                terminal = False
                # C09 D2：应答与终态事件走两条投递路径（网关接收循环发 res、事件泵发 evt，
                # 两者只靠 send_lock 串行化），到达先后是调度结果，不是协议承诺——02b §2.2
                # 只保证 evt 的 seq 递增。所以按**条件**收集：两个都拿到才停，共用一个总期限。
                # 早先"见到 done 就 break，再断言 sent"把顺序当成了前提，负载高时 res 晚到即红。
                loop = asyncio.get_running_loop()
                deadline = loop.time() + 10.0
                while not (sent and terminal):
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        break
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                    except TimeoutError:
                        break
                    frame = decode_frame(raw)
                    if frame.get("type") == "res" and frame.get("id") == "t2":
                        sent = frame
                        continue
                    if frame.get("type") == "evt":
                        events.append(frame)
                        if frame.get("topic") == "run.updated" and frame["data"]["state"] == "done":  # type: ignore[index]
                            terminal = True
                assert sent, "thread.send 的应答帧没在期限内到达"
                assert terminal, "run.updated{done} 没在期限内到达"
                return sent, events, str(thread_id)

        sent, events, thread_id = asyncio.run(scenario())

    assert sent["ok"] is True, sent
    topics = [str(event["topic"]) for event in events]
    for expected in (
        "thread.message.created",
        "run.started",
        "thread.message.delta",
        "thread.message.done",
        "run.updated",
        "workspace.updated",
    ):
        assert expected in topics, topics
    # Frames are seq-numbered on the connection and strictly increasing (02b §2.2).
    seqs = [int(cast(int, event["seq"])) for event in events]
    assert seqs == sorted(seqs)
    created = next(event for event in events if event["topic"] == "thread.message.created")
    created_data = cast(dict[str, object], created["data"])
    assert cast(dict[str, object], created_data["message"])["role"] == "user"
    assert created_data["threadId"] == thread_id


def test_thread_subscribe_replaces_the_connection_topics(settings_file_written: None) -> None:
    app_kwargs: dict[str, object] = {"run_factory": _WsRunFactory()}
    with in_process_kernel("/gateway/d04-sub", app_kwargs=app_kwargs) as kernel:
        ticket, ws_path = kernel.fetch_page()

        async def scenario() -> tuple[dict[str, object], dict[str, object]]:
            async with websockets.connect(kernel.ws_url(ticket, path=ws_path)) as ws:
                # First subscribe to a topic the thread path does not emit.
                assert (await _call(ws, "s1", "subscribe", {"topics": ["task.updated"]}))[
                    "ok"
                ] is True
                bot = await _call(ws, "b1", "bot.create", {"name": "builder"})
                bot_id = frame_result(bot)["data"]["botId"]  # type: ignore[index]
                thread = await _call(ws, "t1", "thread.create", {"kind": "bot", "botId": bot_id})
                thread_id = frame_result(thread)["data"]["threadId"]  # type: ignore[index]
                subscribed = await _call(ws, "s2", "thread.subscribe", {"threadId": thread_id})
                unknown = await _call(ws, "s3", "thread.subscribe", {"threadId": "thr_nope"})
                return subscribed, unknown

        subscribed, unknown = asyncio.run(scenario())
        assert subscribed["ok"] is True
        data = cast(dict[str, object], frame_result(subscribed)["data"])
        assert data["threadId"] is not None
        assert "thread.message.created" in cast(list[object], data["topics"])
        assert unknown["ok"] is False
        assert frame_error_code(unknown) == "INVALID_PARAMS"


def test_declared_remote_errors_keep_the_gateway_contract() -> None:
    """The remote handler keeps its own `FAILED` states honest (no silent success)."""
    # Pure projection check: a PRP auth error becomes REMOTE_AUTH, not PERMISSION_DENIED.
    from postel_studio.api.remote_rpc import project_remote_error
    from postel_studio.remote.errors import RemoteError

    projected = project_remote_error(RemoteError("auth", "bad credential", op="test"))
    assert projected.code == "REMOTE_AUTH"
    assert project_remote_error(RemoteError("network", "down", op="test")).code == (
        "ADAPTER_UNAVAILABLE"
    )
