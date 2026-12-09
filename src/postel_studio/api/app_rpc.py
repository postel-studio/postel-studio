"""`app.pair`：把「另一个本机客户端怎么连上这个内核」这件事变成一次可读的读取（U25）。

**为什么需要它。** 侧栏页脚那个链环图标（`#rail-connect`）从 U01a 起就是 `disabled` + `M5` 标签，
理由是「没有帧」（U07 §345）。可一个**桌面客户端 / 编辑器插件**要连过来，需要两样东西：网关路径
和一张**一次性**握手票。前者的真值在 `server.json`，后者只存在于内核的 `TicketRegistry` 里——
页面自己拼不出来，也不该拼。

**它不做什么（比它做什么更重要）**

- 不做 OAuth、不做云端中转、不开远程监听：绑定仍然是 127.0.0.1 回环（U32 明确延后，
  因为**没有非本机客户端**存在，为一个不存在的对端设计授权流程只会先造出一个攻击面）；
- 不把票写进日志、不写进事件、不写进 `server.json`：它只出现在这一次应答里，60 秒后自己过期，
  用一次就作废（`TicketRegistry.consume`）；
- 不接受任何参数：没有「给谁签」这种东西，签了也没有对端可核。
"""

from __future__ import annotations

from typing import Final

from postel_studio.api import frames

__all__ = ["APP_PAIR_TTL_SECONDS", "AppService"]

#: 一张配对票的有效期。与页面自己的握手票同一个 TTL（`gateway.TICKET_TTL_SECONDS` 的语义：
#: 够人抄一次码，不够被旁观者捡走）。这里单独写常量是为了让契约可读：**页面票和配对票同寿命**。
APP_PAIR_TTL_SECONDS: Final = 60.0


class AppService:
    """`app.pair {}` → `{wsPath, pairingCode, ttlSeconds}`。"""

    def __init__(
        self, tickets: object, ws_path: str, ttl_seconds: float = APP_PAIR_TTL_SECONDS
    ) -> None:
        self._tickets = tickets
        self._ws_path = ws_path
        self._ttl = ttl_seconds

    def pair(self, params: dict[str, object]) -> dict[str, object]:
        issue = getattr(self._tickets, "issue", None)
        if issue is None:  # pragma: no cover - 构造错误，不是用户输入错误
            raise frames.FrameError(frames.INTERNAL, "内核没有握手票登记表")
        code = str(issue())
        return {"wsPath": self._ws_path, "pairingCode": code, "ttlSeconds": self._ttl}
