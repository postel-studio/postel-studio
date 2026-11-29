"""A01：`agent.list` / `agent.capabilities` 由原生 runtime 回答（A01 D7 / B13）。

A01 删掉了 ACP 握手，但页面仍问这两个帧。这里钉住三件事：

1. 载荷字段名与 S9 相同（页面不改也能工作）；
2. `available` 是**配置事实**（有没有凭据），不是"装没装可执行文件"；
3. 缺凭据 / 未知通道 / `target` 参数走 07 §1.3 的既有码，不新增错误码。
"""

from __future__ import annotations

import pytest

from postel_studio.api import frames
from postel_studio.api.agents import AgentsService
from postel_studio.runner import ProviderConfig


def _service(*, api_key: str = "") -> AgentsService:
    return AgentsService(
        ProviderConfig(
            provider="openai_chat",
            model="test-model",
            base_url="http://127.0.0.1:9/v1",
            api_key=api_key,
        )
    )


def _error(exc: BaseException) -> frames.FrameError:
    assert isinstance(exc, frames.FrameError)
    return exc


def test_list_reports_one_native_channel() -> None:
    entries = _service().list()
    assert entries == [{"agentKind": "native", "command": [], "available": False}]
    assert _service(api_key="placeholder").list()[0]["available"] is True


def test_capabilities_are_native_and_do_not_negotiate() -> None:
    payload = _service(api_key="placeholder").capabilities({"agentKind": "native"})
    assert payload["agentKind"] == "native"
    assert payload["agentName"] == "Postel native runtime"
    assert payload["protocolVersion"] == "native/1"
    assert payload["unsupported"] == []
    elapsed = payload["elapsedMs"]
    assert isinstance(elapsed, int) and elapsed >= 0
    flags = payload["flags"]
    assert isinstance(flags, list) and "streaming" in flags and "tools" in flags


def test_capabilities_without_credentials_use_the_registered_code() -> None:
    with pytest.raises(frames.FrameError) as excinfo:
        _service().capabilities({"agentKind": "native"})
    assert _error(excinfo.value).code == "ADAPTER_UNAVAILABLE"
    assert "POSTEL_API_KEY" in _error(excinfo.value).message


def test_missing_or_unknown_channel_is_invalid_params() -> None:
    cases: tuple[dict[str, object], ...] = (
        {},
        {"agentKind": ""},
        {"agentKind": 1},
        {"agentKind": "acp-stdio"},
    )
    for params in cases:
        with pytest.raises(frames.FrameError) as excinfo:
            _service().capabilities(params)
        assert _error(excinfo.value).code == "INVALID_PARAMS"


def test_target_is_still_refused() -> None:
    """S9 D5 的门在原生态下更严：帧里指定可执行文件等于任意代码执行。"""
    with pytest.raises(frames.FrameError) as excinfo:
        _service(api_key="placeholder").capabilities(
            {"agentKind": "native", "target": "/tmp/anything"}
        )
    assert _error(excinfo.value).code == "NOT_SUPPORTED"
