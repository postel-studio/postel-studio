# 03 · assets-boot — `web/assets/boot.py`

> 层 L4 · 477 行 · 上游：[assets](assets.md) · 装配位置：`SECTIONS[8]`、`[15]`、`[17]`

## 1. 职责

主脚本的引导段、传输层与收尾。三段在页面上**不相邻**（脚本头 / 中后段 / 最后），
`sections.py` 按原顺序拼回；它们合起来才是「一条 WS 的生命周期」。

| 常量 | 页面上是什么 |
|---|---|
| `OPEN` | `<script>` + IIFE + `"use strict"`；`HEARTBEAT_INTERVAL_MS` / `RECONNECT_DELAY_MS` / `ERROR_TEXT` / `UNKNOWN_CODE_TEXT` 由 `render_index` 注入；`socket` / `seq` / `pending` / `beatTimer`；每块面板的 DOM 引用与兜底文案 |
| `TRANSPORT` | `setNote` / `clearTimers` / `fail()`（唯一的"向下"出口）/ `send()` / `request()` / `onMessage()` / `connect(ticket)` |
| `TAIL` | `connect(metaTicket ? metaTicket.content : "")` 与 `</script></body></html>` |

## 2. 符号表（`web/assets/boot.py`）

| 符号 | 行 | 内容 |
|---|---|---|
| `OPEN` | 10 | 脚本引导段（230 行） |
| `TRANSPORT` | 244 | 传输层（226 行） |
| `TAIL` | 478 | 收尾调用与闭合标签 |

## 3. 改这里的纪律

- **占位符只有一份清单**：`REQUIRED_PARAMS`（`__init__.py`）与 `render_index` 的替换表必须
  同步；页面里只出现 `%%NAME%%`。常量数字由 Python 注入，测试断言页面里的数字 == Python 常量。
- **断连判定只有两种信号**：socket 的 `close`/`error`，以及心跳到点没回包（内核被 SIGKILL 时
  对端不发 close 帧，只有心跳能发现）。两个预算之和 < 3000ms。
- **`fail()` 是唯一的"向下"出口**，`setState()` 里统一 toggle `stale`，不会只加不删。
- **U27：`done` 回调的第三个参数是服务端的静态 `message`**（`onMessage` 在 `ok:false` 时传
  `done(String(code), null, detail)`）。老的 `function (err, data)` 回调天然忽略它；目前只有
  `settings.py` 的 `saveSettings` 用它显示范围校验句。分支只认 `err`（码），文案只进
  `textContent`，不据此改流程。
- **不 `location.reload()`**：端口变了重载也还是旧地址，只会骗人；`/api/where` 失败就如实提示。
- **没有 `wss://` 分支**（内核只绑 loopback 明文 `ws://`）；将来做远程访问要重新写。
- 传输层位置在页面中后段（U06 之后）是**原顺序**，不要为了"看起来整齐"把它挪到开头。

## 4. 测试

`tests/test_gateway.py` · `tests/test_recovery.py` · `tests/test_injection.py` ·
`tests/test_provider_rpc.py` · `tests/test_q05_version.py`。
