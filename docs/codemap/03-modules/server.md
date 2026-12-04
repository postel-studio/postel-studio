# 03 · server — `src/postel_studio/api/server.py`

> 层 L2 · 348 行 · 上游：[模块索引](README.md)
> **这是整个仓库最难的一个文件**。它管进程生死，而进程生死充满竞态。

## 职责

**唯一拥有 socket 与信号处理器的模块。** 抢锁 → 选端口 → 装信号 → 写令牌 → **迁移 DB** →
写发现文件 → 起 uvicorn（前台常驻）→ 退出即清场。

## 符号表

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `LOOPBACK` | 56 | `"127.0.0.1"`，硬约束 | `__init__.main()` |
| `GRACE_SECONDS` `5` | 57 | uvicorn 优雅关闭上限 |  |
| `BUILD_SETTLE_SECONDS` `0.2` | 58 | 建设期收信号的等待 |  |
| `LISTEN_BACKLOG` `2048` | 59 |  |  |
| `ERR_PORT_INVALID` / `ERR_LISTEN_FAILED` | 61/62 | 稳定码 | 测试 |
| `_BUILDING` / `_STOP` | 70/71 | 两个 `threading.Event`，见下 |  |
| `listen(port=0)` | 74 | 绑 loopback 并监听；**无条件**设 `SO_REUSEADDR`（T3 / #38：SIGKILL 后同固定端口可复用），返回已监听 socket | `serve`、测试 |
| `serve(port=0, force=False)` | 100 | 前台常驻，返回退出码 | CLI |
| `_WsQueryRedactor` | 124 | 日志过滤器，打掉 WS URL 查询串 | `_install_ws_log_redaction` |
| `KERNEL_LOG_NAME` | 64 | `kernel.log`（S19 D4） | `_prepare_kernel_log` |
| `log_config(log_file=None)` | 142 | uvicorn 日志配置 + 挂内核 logger；**给路径才**加轮转文件 handler（S19 D6） | 测试、`_configured_log_config` |
| `_install_ws_log_redaction()` | 187 | 给 `uvicorn.error` 挂过滤器 |  |
| `_configured_log_config(log_file=None)` | 201 | 合体版（把 `log_file` 透传） | `_run` |
| `_prepare_kernel_log()` | 230 | 建 `logs/`（0700）+ 把 `kernel.log` 真的建出来（0600），返回路径；建不出来只警告（内核照起） | `_run` |
| `_install_signal_handlers()` | 207 | SIGTERM/SIGINT → 优雅停止 | `_run` |
| `gateway_path(root)` | 248 | 由状态根派生 `/gateway/<sha16>` | `_run` |
| `_run(root, sock)` | 260 | 真正的启动与收场；**S15/U10**：`finally` 里 `app.state.close_stores()` 关闭所有 store；**S19**：整段建设期在 `try` 里（EINTR 见下）；**C01**：`create_app()`（迁移）之后才写 `server.json`（见下） | `serve` |

## 关键决策与理由

### 顺序是有讲究的：启动七步不能换

```
① acquire_lock                 ← O_EXCL，先抢锁再谈其它
② listen(port)                 ← 内核自己 bind，拿到端口
③ _install_signal_handlers()   ← **必须早于** ⑥ 写 server.json
④ write_token                  ← 客户端发现内核后要靠它换 ticket
⑤ create_app()                 ← 内含各 store 构造的 migrate()：库迁到 SCHEMA_VERSION
⑥ write_server_info            ← 「看见文件」= 「库已迁移 + 正在听」（**必须晚于 ⑤**，C01）
⑦ uvicorn.run(sockets=[sock])
```

**③ 必须在 ⑥ 之前**，这是 S1 实测出来的坑（T1）：客户端一看见 `server.json` 就可能发信号。
若信号处理器还没装好，Python 走**缺省动作**——`SIGTERM` 直接终止进程，`finally` 根本不执行，
盘上留下 `server.json` + 锁。实测这个窗口约 15~20ms。

**⑥ 必须在 ⑤ 之后**，这是 C01（CI flake
`test_recovery.py::test_real_kernel_restart_interrupts_half_done_task`，`no such table:
worktree_leases`，约 2/80）修出来的坑（T60）：`server.json` 是客户端「内核可用」的唯一信号，
而 `state.db` 的迁移在 `create_app()` 里。旧顺序（先写标记、后 `create_app`）留下一条
「标记已在、schema 还是 v0」的窗口——在窗口里 SIGKILL，下一任内核会读到半套 schema。
**这条顺序被两条测试钉住**（见 §测试），其中进程内那条带反向注入。

`⑤` 要等 `create_app()` **返回**，不是等它开始：`migrate()` 是每个 store 构造函数里跑的
（可重入），只有构造函数全部返回才代表所有 store 看到的库都是当前版本。

### 为什么自己 `bind(0)` 而不是给 uvicorn 传 `port=`

绝不给 uvicorn 传 `port=` 或 `fd=`：
- `port=` 会让 uvicorn 自己 bind，中间存在「取端口 → 监听」的空窗竞态；
- `fd=` 会触发 reload 子进程化，并把它继承到的监听 socket 关掉。

正确做法是**内核自己 bind**，再把同一个 socket 交给 `server.run(sockets=[sock])`。

### `_BUILDING` / `_STOP` 两个 Event 解决的是什么

承接上面 ③④ 之间的窗口期。若在这个窗口收到 `SIGTERM`：

| 做法 | 后果 |
|---|---|
| 处理器直接抛 `KeyboardInterrupt` | 直接跳出 `serve()`，`finally` 被跳过，**盘上留残骸** |
| 处理器只 `_STOP.set()` 不抛 | uvicorn 还没建好，没人收摊 |
| **实际做法**：建设期只记账 | `_await` 后再自己停，收场代码正常执行 |

```python
def _on_stop_signal(signum, frame):
    _STOP.set()
    if _BUILDING.is_set():
        return  # 建设期：只记账
    raise KeyboardInterrupt  # 已交给 uvicorn：走它的优雅关闭
```

`_run` 里对应地：进 uvicorn 前若 `_STOP.is_set()`，先 `sleep(BUILD_SETTLE_SECONDS)`
再 `server.should_exit = True`。

> 这段是 S1 子代理**自己发现**的竞态，我做审核时没能预见到。
> **改这段之前先读一遍 S1 的 issue 与这段注释，否则很容易「简化」掉它。**

### 为什么 `_install_signal_handlers` 检查主线程

```python
if threading.current_thread() is not threading.main_thread():
    return
```

`signal.signal` 只能在主线程调用，否则抛 `ValueError`。
测试里有用例在非主线程起 uvicorn（`test_gateway_inprocess.py`），所以这里要能安全退回缺省行为。

### 日志可见性：uvicorn 的坑（S2 发现）

uvicorn 0.54 的 `LOGGING_CONFIG` **没有 root logger 项**：

```python
>>> list(uvicorn.config.LOGGING_CONFIG)
['version', 'disable_existing_loggers', 'formatters', 'handlers', 'loggers']
>>> list(uvicorn.config.LOGGING_CONFIG['loggers'])
['uvicorn', 'uvicorn.error', 'uvicorn.access']
```

后果：内核自己的 `logging.getLogger("postel_studio.*")` **INFO 级日志全部静默**
（WARNING 靠 `logging.lastResort` 兜底才出得来）。

`log_config()` 把 `postel_studio` 显式挂到 uvicorn 的 `default` handler 上。

**这很重要，因为 S2 有一条验收（断开后服务端清理）就是读这条日志的。**
没有这个修复，那条测试永远「测不到」。

### WS 访问日志的 ticket 泄漏（S2 发现，已修）

uvicorn 的三条 WS 日志（`[accepted]` / `403` / 关闭码）都打
`get_path_with_query_string()`，于是：

```
INFO: 127.0.0.1:51234 - "WebSocket /gateway/xxx?ticket=d9f3b91abf...  [accepted]
```

`access_log=False` **管不着**它——因为它走的是 `uvicorn.error` logger，不是 `uvicorn.access`。
`_WsQueryRedactor` 把 `?` 之后打掉。

**两个实测踩到的坑**：
1. logger 的 `filters` 不能写 `{"()": ...}`，会 `ValueError: Unable to add filter`，
   **让内核直接起不来**；
2. 只能在 `dictConfig` 执行完之后对 logger 对象 `addFilter`。

见 [06-pitfalls §安全](../06-pitfalls/era-1-bootstrap.md#安全)。

### 建设期的 `InterruptedError`：`try` 必须盖住整段启动（S19 修）

建设期（`_BUILDING` 为真）收到 SIGTERM 时，处理器只 `_STOP.set()`、**不抛异常**——但
**被打断的 syscall 自己会抛** `InterruptedError`。`create_app()` → `RepoStore()` →
`migrate()` → `_chmod(state.db)` 这条链上就有一处 `chmod`，PEP 475 的自动重试不覆盖它：

```text
File "src/postel_studio/storage/paths.py", line 43, in _chmod
    path.chmod(mode)
InterruptedError: [Errno 4] Interrupted system call: '/tmp/xxx/state.db'
```

修之前：**「刚启动就 Ctrl+C」偶发退出码 1**（本机约 1/3），`finally` 没跑、盘上留下
`server.json` 与令牌——`test_server_boot` 的两条信号用例因此抖动（在 S18 的代码上同样复现，
不是 S19 引入的）。

修法：把 `write_token` 到 `server.run` **整段**放进 `try`，`except (KeyboardInterrupt,
InterruptedError)` 一律按「优雅停止」处理；`finally` 里的 `app` 可能还没建出来，所以先判
`None`。回归测试：`test_interrupted_startup_exits_zero_and_cleans_up`（把 `create_app`
换成「抛 EINTR」，不依赖时序）。

### 日志落盘：默认不接，给了路径才接（S19 D6）

内核从 S1 起只往 stdout/stderr 写；常驻进程出问题时用户只能翻那个终端。S19 加了
`logs/kernel.log`，但**默认关着**：

```python
def log_config(log_file: Path | None = None) -> dict[str, object]:
    ...
    if log_file is None:
        return config  # 与 S1 起逐字节相同
```

理由：`log_config()` 在测试里被当纯函数用（`test_server_boot`）。无条件多一个文件 handler，
那些测试就会往**真实 `$HOME`** 写文件——S1 的红线（测试绝不碰 `~/.postel`）。

给了路径时加的三样东西：

| 键 | 值 | 为什么 |
|---|---|---|
| `formatters["redacted"]` | `{"()": "postel_studio.logging.RedactingFormatter"}` | 脱敏挂在 formatter 上，文件与终端都覆盖（`_WsQueryRedactor` 只管 WS 查询串） |
| `handlers["file"]` | `class: SecureRotatingFileHandler`，1 MiB × 3 | 轮转出的新文件仍是 `0600`（父类会按 umask 建） |
| `postel_studio` / `uvicorn.error` 的 handlers | `["default", "file"]` | 内核自己的日志 + uvicorn 的启动/关闭行 |

目录由 `_prepare_kernel_log()` 建（`0700`），**建不出来只打一行警告**：诊断能力缺失不该让
内核起不来（同 D4）。`dictConfig` 不负责 `mkdir`，所以这一步必须在 `uvicorn.Config` 之前。

### `gateway_path()` 为什么是「稳定」而不是「随机」

S2 初版每次启动随机生成 `/gateway/<random>`。审核时实测：
重启后路径变了，**旧页面拿着旧路径连不上**，而浏览器读不到 `server.json` 去发现新值。

改为 `sha256(str(state_root))[:16]`：同一机器同一用户 → 同一值，重启不变。
它**不是凭据**（真正的凭据是页面里的 ticket），稳定只为了让 URL 结构跨重启可复用。

详见 D7 裁决（在 `docs/design/issues/S2-connection-state.md`，该节位于尚未合入 main 的 PR #4 分支上）与
[01-overview §5](../01-overview.md#5-现在还没有的东西别去猜)。

## 修改须知

| 如果你要… | 还必须 |
|---|---|
| 改启动顺序 | 重读本页 §「顺序是有讲究的」；跑 `test_server_boot.py` 全部 21 个。**⑤⑥ 不能换**（C01 / T60），`test_readiness_marker_waits_for_schema_migration` 与 `test_readiness_marker_is_published_after_create_app` 会红 |
| 改信号处理 | 至少跑 `test_sigterm_deletes_server_json_and_leaves_no_process`；**别删 `_BUILDING`** |
| 让内核同时监听别的地址 | **禁止**（05 §1.1 硬约束） |
| 加日志 | 确认不会打印 token / ticket / 绝对敏感路径（05 §4.2、§7 清单） |
| 加 `--flag` | `__init__.py` + `test_smoke.py` + README |
| 改 `gateway_path()` | 会打破「重启后旧页面可复用 URL」；`test_ws_path_survives_restart_and_differs_per_state_root` 会失败 |

## 测试

| 测试 | 守什么 |
|---|---|
| `test_serve_writes_server_json_and_serves_health` | 启动后文件齐全、健康检查通 |
| `test_readiness_marker_waits_for_schema_migration` | **C01 / T60**：从外部拿 `state.db` 写锁，让迁移提交不了 → `server.json` 必须不出现；释放后迁移完成、库为 `SCHEMA_VERSION`。修复前确定性红（CI flake 的窗口） |
| `test_readiness_marker_is_published_after_create_app` | **C01 / T60**：进程内记录 `create_app()` / `write_server_info` 的调用顺序，并在两处各读一次 `PRAGMA user_version`；反向注入 C01 把顺序换回旧形状时必须红 |
| `test_page_shows_version_and_state_root` | 页面内容 |
| `test_server_json_does_not_carry_secrets_or_token` | 05 §4.1 |
| `test_sigterm_deletes_server_json_and_leaves_no_process` | SIGTERM 收场（无残留进程） |
| `test_sigint_deletes_server_json_and_leaves_no_process` | Ctrl+C 走同一条路 |
| `test_stdout_prints_clickable_loopback_url` | 打印可点地址 |
| `test_server_json_mode_is_600_and_state_root_is_700` | 权限 |
| `test_executable_port_refuses_busy_port` | `LISTEN_FAILED` |
| `test_restart_on_same_fixed_port_after_sigkill_with_open_connection` | **#38 / T3**：标签页还开着（旧连接 FIN-WAIT-2）→ 同固定端口重启成功；控制断言证明不带 `SO_REUSEADDR` 会 `EADDRINUSE` |
| `test_restart_on_same_fixed_port_after_sigkill_when_old_connection_closes` | **#38 / T3**：旧连接进 TIME-WAIT → 同固定端口重启成功（`/proc/net/tcp` 等状态出现，出现不了显式跳过） |
| `test_rejects_host_other_than_loopback` | `HOST_NOT_ALLOWED` |
| `test_listen_binds_loopback_and_accepts_kernel_assigned_port` | 只绑 loopback |
| `test_ws_path_survives_restart_and_differs_per_state_root` | D7 稳定 wsPath |
| `test_ticket_never_reaches_kernel_logs` | ticket 不进日志（R2） |

### 固定端口在 SIGKILL 后可复用（T3 / #38：原「已知限制」已修）

旧记录说「SIGKILL 后同端口重启必被 TIME_WAIT 挡住，`SO_REUSEADDR` 也救不了」。**#38 用真
socket 复测推翻了它**：新 listener **带** `SO_REUSEADDR` 时，服务端口上只剩 FIN_WAIT_2
（标签页还开着）或 TIME_WAIT（对端随后 close）都能 `bind()` 成功；**不带**才撞
`EADDRINUSE`。`listen()` 因此在 `bind()` 之前无条件
`setsockopt(SOL_SOCKET, SO_REUSEADDR, 1)`（`port=0` 时无副作用）。

**不用 `SO_REUSEPORT`**：它允许两个**同时存活**的 listener 绑同一端口（端口被抢占/劫持的
面变大），而这里只需要复用**已死**进程留下的半关闭连接。回归测试是
`test_restart_on_same_fixed_port_after_sigkill_*`（见上表），反向注入是
`tests/test_reverse_checks.py` 的 `#38 #2`。实测数据与结论全文见
[06-pitfalls T3](../06-pitfalls.md)。

### 就绪标记晚于迁移：为什么不是「先写文件、再慢慢迁」（C01 / T60）

`server.json` 的语义是「内核可用」，不是「进程还活着」。客户端（页面、`doctor`、测试脚手架
`gateway_util.Kernel`）一看见它就开始读写 `state.db`；而迁移在 `create_app()` 的 store
构造函数里。旧顺序先写标记、后 `create_app`，留下一条「标记已在、`schema` 还是 v0」的窗口；
在窗口里 SIGKILL，下一任内核会读到半套 schema（CI 实测 `no such table: worktree_leases`，
根因是 legacy `executescript` 迁移步不原子 + 版本推进判定把「部分应用」当成「已完成」，
后者不在本文件里、已登记为 06 U24）。回归：上表两条；反向注入：`tests/test_reverse_checks.py`
的 C01 条目。
