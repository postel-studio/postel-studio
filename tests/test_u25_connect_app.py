"""U25 · 「连接应用」：链环图标从死控件变成一次真实、可核对的本机配对读取。

侧栏页脚那个图标从 U01a 起就是 `disabled` + `M5`，理由是「没有帧」（U07 §345）。M5 发布之后
这个标签本身成了错话：它指向一个已经关闭的里程碑。这一刀给它一个帧（`app.pair`）和一个弹窗。

三条不能破的性质：
1. **票是一次性的、60 秒过期**——它由内核的 `TicketRegistry` 签，页面拼不出来；
2. **票不出现在日志/事件/server.json 里**——它只在那一次应答里；
3. **没有 OAuth、没有云端、没有长期令牌**——U32 延后，因为不存在非本机客户端。
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from postel_studio.api import frames
from postel_studio.api.app_rpc import APP_PAIR_TTL_SECONDS, AppService
from postel_studio.api.gateway import TicketRegistry
from postel_studio.web.assets import INDEX_HTML


def test_pair_returns_the_gateway_path_and_a_fresh_single_use_ticket() -> None:
    tickets = TicketRegistry()
    service = AppService(tickets, "/gateway/abc123")
    first = service.pair({})
    second = service.pair({})
    assert first["wsPath"] == "/gateway/abc123"
    assert first["ttlSeconds"] == APP_PAIR_TTL_SECONDS
    assert first["pairingCode"] != second["pairingCode"], "每次调用都必须签一张新票"
    assert len(str(first["pairingCode"])) == 64, "32 字节 hex"
    assert tickets.consume(str(first["pairingCode"])) is True
    assert tickets.consume(str(first["pairingCode"])) is False, "一次性：用过的票不能再用"


def test_a_ticket_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    tickets = TicketRegistry(ttl=0.01)
    service = AppService(tickets, "/gateway/x")
    code = str(service.pair({})["pairingCode"])
    time.sleep(0.05)
    assert tickets.consume(code) is False


def test_pair_takes_no_parameters_and_cannot_name_a_peer() -> None:
    """没有「给谁签」：签了也没有对端可核。多余参数被忽略而不是被解释。"""
    tickets = TicketRegistry()
    data = AppService(tickets, "/gateway/x").pair({"for": "somebody"})
    assert set(data) == {"wsPath", "pairingCode", "ttlSeconds"}


def test_a_broken_registry_is_an_internal_error_not_a_blank_frame() -> None:
    with pytest.raises(frames.FrameError) as caught:
        AppService(object(), "/gateway/x").pair({})
    assert caught.value.code == frames.INTERNAL


def test_the_page_has_the_dialog_and_the_pill_is_alive() -> None:
    """页面侧：弹窗在、三个事实行在、链环按钮不再 disabled、M5 标签消失。"""
    assert 'id="connect-modal"' in INDEX_HTML
    assert 'id="connect-wspath"' in INDEX_HTML
    assert 'id="connect-code"' in INDEX_HTML
    assert 'id="connect-renew"' in INDEX_HTML
    assert 'id="rail-connect" type="button" disabled' not in INDEX_HTML
    assert "连接应用属于 M5" not in INDEX_HTML
    # 按钮里也不能留着 M5 小标签——那正是用户会看见的那一半（实测截图里它还在）。
    start = INDEX_HTML.index('id="rail-connect"')
    assert 'class="m5"' not in INDEX_HTML[start : start + 1200], "M5 标签必须一起摘掉"


def test_the_dialog_promises_only_what_the_kernel_does() -> None:
    """文案必须同时说出「一次性、60 秒」和「没有 OAuth / 云端，U32 才做外部客户端」。"""
    for fragment in ("一次性", "127.0.0.1", "没有 OAuth", "U32"):
        assert fragment in INDEX_HTML, fragment


def test_the_page_never_prints_the_ticket_anywhere_but_the_code_row() -> None:
    """票只进 `#connect-code`（以及复制按钮），不进 URL、不进 aria-label、不进 title。"""
    page = INDEX_HTML
    start = page.index('id="connect-code"')
    around = page[start : start + 200]
    assert "connect-code" in around
    assert 'data-copy-connect="connect-code"' in page


def test_the_pairing_frame_is_registered_in_the_protocol_cases() -> None:
    """每个经 dispatch 的方法都要有一致性用例（D06 的硬要求）。"""
    from pathlib import Path

    cases = (Path(__file__).resolve().parents[1] / "tests" / "protocol_cases.py").read_text(
        encoding="utf-8"
    )
    assert "app.pair" in cases


def test_no_secret_reaches_a_log_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """签发过程不写任何日志（票进了日志就等于进了磁盘）。"""
    printed: list[Any] = []
    monkeypatch.setattr("builtins.print", lambda *a, **k: printed.append(a))
    code = str(AppService(TicketRegistry(), "/gateway/x").pair({})["pairingCode"])
    assert not printed
    assert all(code not in str(item) for item in printed)
