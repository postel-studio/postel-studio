#!/usr/bin/env python3
"""M1–M3 验收用的**内核启动器**：真 `postel-studio serve`，只把模型 seam 换成 R02 的 fake provider。

用法（由 `scripts/accept_m1.py` / `accept_m2.py` / `accept_m3.py` 以子进程方式拉起）：

    POSTEL_ACCEPT_PLAN=/tmp/…/plan.json POSTEL_ACCEPT_TRACE=/tmp/…/trace.jsonl \
        python scripts/accept_kernel.py

为什么需要它（A02 D1）：验收的硬约束是「真内核子进程 + 真 WS 帧 + 真 git」，而 A01 之后模型调用
发生在进程内（`runner.NativeSession` → `LoopRuntime` → provider seam）。A01 为测试/验收留了
唯一接缝 `create_app(provider_factory=…)`；本启动器就是那个接缝的**验收用法**：仍然调
`postel_studio.api.server.serve()`（抢锁 / 分端口 / 写 `server.json` / 装信号处理 / 关 store
全部走产品同一条路径），只把 `create_app` 包一层注入一个由 **plan 数据**驱动的 provider。

plan 决定「模型会做什么」，因此验收断言的是内核（runtime / 工具 / 审批门 / 审计 / 状态机）而
不是模型；同一个 plan 跑两次结果必须一致（R02 D7）。plan 是**数据**，不是 mock：每一轮的脚本都
交给 `FakeProvider(script=…)` 执行（R02 的实现本身）。

plan（JSON）形状：

```json
{
  "rules": [
    {"contains": "创建 hello.txt", "turns": [{"tool": "fs.write",
                                             "arguments": {"path": "hello.txt", "content": "x"}},
                                            "text"]},
    {"contains": "@@hold@@", "turns": ["hold"]}
  ],
  "default": ["text"]
}
```

* `contains` 与运行的**用户消息**做子串匹配（上下文注入会前置 charter/AGENTS.md，所以用子串而
  不是全等）；第一条命中的规则生效。
* 一个 turn 是：`"text"`（canonical 文本流）、`"empty"`（只有 finish 的空流）、`"hold"`（永不返回，
  用来让验收在「运行中」SIGKILL 内核）、`{"tool": 名字, "arguments": {…}, "callId": 可选}`（一次工具
  调用 + finish `tool_calls`；`callId` 默认 `call_1`，同一条规则里多次工具调用要各自给一个，审计行
  才分得清）、`{"error": <provider_* 码>}`（归一化错误）。
* turn 用完之后重复最后一个（循环最多只会多跑几轮，验收不会因此挂住）。

trace（JSONL，`POSTEL_ACCEPT_TRACE`）是给验收读的**跨进程证据**，一行一个事件：

* `{"kind": "provider", "rule": …, "turn": n, "script": …}` —— 一次模型轮次由 fake provider 服务；
  「一次 run 里出现过它」就是「没有走真实网络适配器」的机械证据（配合环境里没有凭据、base URL
  指向不可用端口）。
* `{"kind": "run", "runId": …, "stopReason": …, "events": [{type, name?, state?}…], "text": …}` ——
  一次运行的**类型化事件流**。观察方式是把**产品自己的** `NativeSession.prompt` 包一层（调用原
  方法、只记录返回值），没有替换任何内核行为；UI 还没接流式（U 车道），这是 M1 验收能看见
  `text.delta` / `tool.started` / `tool.done` / 恰好一个终态的现成口径（A02 D2）。

退出码与 `serve` 相同（SIGTERM 优雅停为 0）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
# 找不到已安装的包时（裸 checkout、没有 `uv sync`）退到本仓库源码。**追加**到末尾而不是插到最前：
# `PYTHONPATH`（反向注入把改坏的副本放最前）必须优先，否则注入改不到内核。
SOURCE_FALLBACK: Final = str(REPO_ROOT / "src")

#: 一个 turn：`(名字, 脚本)`；`script is None` 表示 hold（永不返回）。
type _Turn = tuple[str, tuple[Any, ...] | None]


class _Trace:
    """跨进程证据：一次 open + 一行 write + flush；多线程（worker）下加锁。"""

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._lock = threading.Lock()

    def write(self, record: Mapping[str, object]) -> None:
        if self._path is None:
            return
        line = json.dumps(dict(record), ensure_ascii=False, sort_keys=True) + "\n"
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()


class _Plan:
    """把 plan 数据编译成「规则 → 每轮脚本」，并按用户消息挑规则。"""

    def __init__(self, data: Mapping[str, object]) -> None:
        rules = data.get("rules", [])
        if not isinstance(rules, list):
            raise SystemExit("accept-kernel: plan.rules 必须是数组")
        self._rules: list[tuple[str, tuple[_Turn, ...]]] = []
        for entry in rules:
            if not isinstance(entry, dict):
                raise SystemExit("accept-kernel: plan.rules 的每一项必须是对象")
            needle = entry.get("contains")
            if not isinstance(needle, str) or not needle:
                raise SystemExit("accept-kernel: 规则缺 contains")
            self._rules.append((needle, _compile_turns(entry.get("turns"))))
        self._default = _compile_turns(data.get("default", ["text"]))

    def for_message(self, content: str) -> tuple[str, tuple[_Turn, ...]]:
        for needle, turns in self._rules:
            if needle in content:
                return needle, turns
        return "<default>", self._default


def _compile_turns(raw: object) -> tuple[_Turn, ...]:
    if not isinstance(raw, list) or not raw:
        raise SystemExit("accept-kernel: turns 必须是非空数组")
    return tuple(_compile_turn(item) for item in raw)


def _compile_turn(raw: object) -> _Turn:
    from postel_studio.runtime.fake import (
        canonical_script,
        empty_stream_script,
        error_script,
        tool_call_script,
    )

    if raw == "text":
        return "text", canonical_script()
    if raw == "empty":
        return "empty", empty_stream_script()
    if raw == "hold":
        return "hold", None
    if isinstance(raw, dict):
        tool = raw.get("tool")
        if isinstance(tool, str) and tool:
            arguments = raw.get("arguments", {})
            if not isinstance(arguments, dict):
                raise SystemExit("accept-kernel: tool 的 arguments 必须是对象")
            call_id = raw.get("callId", "call_1")
            if not isinstance(call_id, str) or not call_id:
                raise SystemExit("accept-kernel: tool 的 callId 必须是非空字符串")
            return tool, tool_call_script(
                call_id=call_id, name=tool, arguments=json.dumps(arguments)
            )
        code = raw.get("error")
        if isinstance(code, str) and code:
            return f"error:{code}", error_script(code)  # type: ignore[arg-type]
    raise SystemExit(f"accept-kernel: 不认识的 turn：{raw!r}")


class _TurnsProvider:
    """一次运行里的模型轮次：每个 `stream()` 取下一个脚本，用完重复最后一个。"""

    def __init__(self, turns: Sequence[_Turn], *, rule: str, trace: _Trace) -> None:
        from postel_studio.runtime.fake import DEFAULT_CAPABILITIES

        self.capabilities = DEFAULT_CAPABILITIES
        self._turns = tuple(turns)
        self._rule = rule
        self._trace = trace
        self._index = 0

    def stream(self, request: Any) -> AsyncIterator[Any]:
        return self._stream(request)

    async def _stream(self, request: Any) -> AsyncIterator[Any]:
        from postel_studio.runtime.fake import FakeProvider

        index = min(self._index, len(self._turns) - 1)
        self._index += 1
        name, script = self._turns[index]
        self._trace.write({"kind": "provider", "rule": self._rule, "turn": index, "script": name})
        if script is None:  # hold：让验收能在「运行中」杀掉内核
            await asyncio.sleep(3600.0)
            return
        async for chunk in FakeProvider(script=script).stream(request):
            yield chunk


class _PlanProvider:
    """按**本次运行的消息**挑一次规则，之后整轮都用同一份脚本序列。"""

    def __init__(self, plan: _Plan, trace: _Trace) -> None:
        self._plan = plan
        self._trace = trace
        self._turns: _TurnsProvider | None = None

    @property
    def capabilities(self) -> Any:
        if self._turns is not None:
            return self._turns.capabilities
        from postel_studio.runtime.fake import DEFAULT_CAPABILITIES

        return DEFAULT_CAPABILITIES

    def stream(self, request: Any) -> AsyncIterator[Any]:
        if self._turns is None:
            rule, turns = self._plan.for_message(_user_message(request))
            self._turns = _TurnsProvider(turns, rule=rule, trace=self._trace)
        return self._turns.stream(request)


def _user_message(request: Any) -> str:
    """运行的用户消息（`RunRequest.messages` 的最后一条）；拿不到就当空串走 default 规则。"""
    messages = getattr(request, "messages", ())
    for message in reversed(messages):
        if getattr(message, "role", "") == "user":
            content = getattr(message, "content", "")
            return content if isinstance(content, str) else ""
    return ""


def _record_events(outcome: Any) -> list[dict[str, object]]:
    """类型化事件流 → trace 记录（只留判定需要的字段，别把整段 payload 灌进证据文件）。"""
    events: list[dict[str, object]] = []
    for event in outcome.events:
        row: dict[str, object] = {"type": event.type}
        for field in ("name", "state", "call_id", "reason", "approval_id", "code"):
            value = getattr(event, field, None)
            if isinstance(value, str) and value:
                row[field] = value
        events.append(row)
    return events


def _install(server_module: Any, plan: _Plan, trace: _Trace) -> None:
    """包一层 `create_app`（注入 plan 驱动的 provider）与 `NativeSession.prompt`（记录事件流）。"""
    from postel_studio import runner

    original_create_app = server_module.create_app
    original_prompt = runner.NativeSession.prompt

    def create_app(
        ws_path: str,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        provider_factory: object = None,
    ) -> Any:
        del provider_factory  # 验收只接受 plan 驱动的 provider
        return original_create_app(
            ws_path,
            host=host,
            port=port,
            provider_factory=lambda model, config: _PlanProvider(plan, trace),
        )

    def prompt(self: Any) -> Any:
        outcome = original_prompt(self)  # 产品方法原样跑，这里只读返回值
        trace.write(
            {
                "kind": "run",
                "runId": self.spec.run_id,
                "botId": self.spec.bot_id,
                "workspace": self.spec.workspace,
                "stopReason": outcome.stop_reason,
                "errorCode": outcome.error_code,
                "text": outcome.text,
                "events": _record_events(outcome),
            }
        )
        return outcome

    server_module.create_app = create_app
    runner.NativeSession.prompt = prompt  # type: ignore[method-assign]


def _load_plan(path: Path | None) -> _Plan:
    if path is None:
        return _Plan({"default": ["text"]})
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"accept-kernel: 读不到 plan {path}：{exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit("accept-kernel: plan 必须是 JSON 对象")
    return _Plan(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="acceptance kernel (fake model seam)")
    parser.add_argument("--port", type=int, default=0, help="0 = 自动挑空闲端口")
    parser.add_argument("--plan", default=None, help="plan JSON（缺省读 POSTEL_ACCEPT_PLAN）")
    parser.add_argument("--trace", default=None, help="trace JSONL（缺省读 POSTEL_ACCEPT_TRACE）")
    args = parser.parse_args(argv)

    sys.path.append(SOURCE_FALLBACK)
    plan_arg = args.plan or os.environ.get("POSTEL_ACCEPT_PLAN", "")
    trace_arg = args.trace or os.environ.get("POSTEL_ACCEPT_TRACE", "")
    trace = _Trace(Path(trace_arg) if trace_arg else None)

    from postel_studio.api import server as server_module

    _install(server_module, _load_plan(Path(plan_arg) if plan_arg else None), trace)
    return int(server_module.serve(args.port))


if __name__ == "__main__":
    sys.exit(main())
