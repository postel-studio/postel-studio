"""Agent 通道的可见性入口（S9；A01 起由**原生 runtime**回答，不再是 ACP 子进程握手）。

A01 删掉了 ACP 客户端，但页面仍然问同样两个帧（`agent.list` / `agent.capabilities`）：
本模块因此保留方法名与载荷字段，把答案换成本进程内的原生 runtime（A01 D7）。

- `list`：一条通道 `native`。`available` 是**配置事实**（有没有可用凭据），不是"装没装可执行
  文件"——原生 runtime 不需要外部程序。
- `capabilities`：不握手、不起进程、不联网，只回配置的 provider/model 能力与版本。凭据缺失时
  按 S9 D6 的既有码回 `ADAPTER_UNAVAILABLE`（页面已有对应文案）。
- `target` 仍按 S9 D5 拒绝：帧里指定可执行文件等于任意代码执行，原生 runtime 下这条门更要守。
"""

from __future__ import annotations

import time
from typing import Final

from postel_studio import __version__
from postel_studio.api import frames
from postel_studio.runner import NATIVE_CAPABILITIES, ProviderConfig, ProviderResolver

# 07 §1.3 的既有码，一个不新增（S9 规格 §9 最后一条）。
INVALID_PARAMS: Final = "INVALID_PARAMS"
ADAPTER_UNAVAILABLE: Final = "ADAPTER_UNAVAILABLE"
NOT_SUPPORTED: Final = "NOT_SUPPORTED"
INTERNAL: Final = "INTERNAL"

#: The one channel the native runtime exposes. Historical `acp-stdio` rows are not a live path.
NATIVE_AGENT_KIND: Final = "native"
#: Version tag of the seam the page reports (not a wire protocol: nothing is negotiated).
NATIVE_PROTOCOL_VERSION: Final = "native/1"
NATIVE_AGENT_NAME: Final = "Postel native runtime"

MSG_AGENT_KIND_INVALID: Final = "agentKind 缺失或不是字符串"
MSG_AGENT_KIND_UNKNOWN: Final = "未登记的 Agent 通道"
MSG_TARGET_UNSUPPORTED: Final = "target 第一版不支持（S9 D5）"
MSG_RUNTIME_NOT_CONFIGURED: Final = (
    "原生 runtime 未配置模型凭据：设置 POSTEL_API_KEY（或 DEEPSEEK_API_KEY / OPENAI_API_KEY）"
)

# `AgentsService` 里有个方法叫 `list`，类作用域的 `list[...]` 会被 mypy 解析成那个方法
# （`valid-type`）。列表载荷用模块级别名——与 `bots.py` 同一处教训。
type AgentPayloads = list[dict[str, object]]


def _fail(code: str, message: str) -> frames.FrameError:
    return frames.FrameError(code, message)


def _flags(config: ProviderConfig) -> list[str]:
    """What the configured provider promises, in the page's flat string list."""
    flags = ["streaming"]
    if NATIVE_CAPABILITIES.tools:
        flags.append("tools")
    if config.model:
        flags.append("approvals")
    return flags


class AgentsService:
    """两个只读入口。`config` 由组合根注入（测试可传一份固定配置，不读环境）。"""

    def __init__(
        self, config: ProviderConfig | None = None, resolver: ProviderResolver | None = None
    ) -> None:
        self._config = config if config is not None else ProviderConfig.from_env()
        # D08 (D6): "available" is a kernel-level fact now — a vaulted provider counts even when
        # the environment is empty. `None` keeps A01's env-only answer for embedded use.
        self._resolver = resolver

    def _available(self) -> bool:
        if self._config.available:
            return True
        if self._resolver is None:
            return False
        return self._resolver.availability().configured

    def list(self) -> AgentPayloads:
        """`agent.list`：登记了一条原生通道；`available` 只反映配置，不联网。"""
        return [
            {
                "agentKind": NATIVE_AGENT_KIND,
                "command": [],
                "available": self._available(),
            }
        ]

    def capabilities(self, params: dict[str, object]) -> dict[str, object]:
        """`agent.capabilities`：原生 runtime 的能力（不握手，所以 `elapsedMs` 是真实耗时）。"""
        self._require_channel(params)
        if params.get("target") is not None:
            # S9 D5：唯一说得通的语义是「换一个可执行文件」，而那正是 D2 关掉的门。
            raise _fail(NOT_SUPPORTED, MSG_TARGET_UNSUPPORTED)
        started = time.monotonic()
        if not self._available():
            # 凭据缺失是**配置**事实，不是内核坏了：页面已有 ADAPTER_UNAVAILABLE 的文案。
            raise _fail(ADAPTER_UNAVAILABLE, MSG_RUNTIME_NOT_CONFIGURED)
        elapsed_ms = int((time.monotonic() - started) * 1000)
        return {
            "agentKind": NATIVE_AGENT_KIND,
            "available": True,
            "protocolVersion": NATIVE_PROTOCOL_VERSION,
            "agentName": NATIVE_AGENT_NAME,
            "agentVersion": __version__,
            "flags": _flags(self._config),
            "unsupported": [],
            "elapsedMs": elapsed_ms,
        }

    def _require_channel(self, params: dict[str, object]) -> None:
        raw = params.get("agentKind")
        if not isinstance(raw, str) or not raw:
            raise _fail(INVALID_PARAMS, MSG_AGENT_KIND_INVALID)
        if raw != NATIVE_AGENT_KIND:
            raise _fail(INVALID_PARAMS, MSG_AGENT_KIND_UNKNOWN)
