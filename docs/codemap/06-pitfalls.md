# 06 · 陷阱清单

> 上游：[README.md](README.md) · 相关：[05-change-impact](05-change-impact.md)

**这一页是整个 Code Map 最有价值的部分。** 每条都是**真人踩过**的坑，不是臆测。

**收录标准**：让某人花了超过 15 分钟才想明白的事。
**维护**：修掉后标「已修 + 怎么修的」，**不要删**——下一个人需要知道这里有坑。

---

## 启动与退出

### T1 ❌ 装信号处理器之前写 `server.json` → 留下残骸（已修）

**现象**：客户端一看见 `server.json` 就发 SIGTERM，进程直接死，`finally` 不执行，
盘上留 `server.json` + 锁。

**原因**：信号缺失省动作——`SIGTERM` 缺省是直接终止，**不抛异常**，所以 `finally` 不跑。
窗口期实测约 15~20ms。

**已修**：`_install_signal_handlers()` 移到写文件之前（`server.py:278-279`，紧接 `_BUILDING.set()`；`server.json` 在 292 才写），
并加了 `_BUILDING`/`_STOP` 处理「装好处理器但 uvicorn 还没接管」的那段。

**别再踩**：这七步的顺序是硬要求，见 [03/server §顺序](03-modules/server.md#顺序是有讲究的启动七步不能换)；C01 新增的 ⑤→⑥（迁移 → 就绪标记）见 T60。

### T2 ❌ 给 uvicorn 传 `port=` 或 `fd=`（已避免，别引入）

**后果**：`port=` 会让 uvicorn 自己 bind → 「取端口」与「监听端口」之间有空窗竞态，
两个内核可能同时认为自己拿到了一个端口；`fd=` 会触发 reload 子进程化并关掉继承的 socket。

**正确**：内核自己 `bind(0)` 拿到 socket，再 `server.run(sockets=[sock])`。

### T3 ✅ SIGKILL 后同端口重启被 TIME_WAIT 挡住（已修：#38，SO_REUSEADDR + 回归测试）

**现象**（旧记录）：浏览器标签页开着，内核被 `SIGKILL`，然后用同一端口重启 →
`LISTEN_FAILED: 端口 N 无法监听：Address already in use`。旧记录称 `SO_REUSEADDR` 也救不了。

**#38 复测**（Linux 7.0、Python 3.12.15、真 socket 子进程；三种连接状态各跑一遍，旧内核
被 `SIGKILL` 后立刻用同一固定端口重启）：

| 旧连接状态（`ss -tan` 服务端口侧） | 新 listener 带 `SO_REUSEADDR` | 不带 |
|---|---|---|
| `FIN-WAIT-2`（标签页还开着，连接没收尾） | ✅ 重启成功 | ❌ `EADDRINUSE` |
| `TIME-WAIT`（对端收到 FIN 后 close） | ✅ 重启成功 | ❌ `EADDRINUSE` |
| 无连接（对照） | ✅ 重启成功 | ✅ 重启成功 |

**结论：旧结论不成立。** 阻断确实存在（不带 `SO_REUSEADDR` 的 `bind()` 在两种状态下都撞
`EADDRINUSE`），但**新 listener 带 `SO_REUSEADDR` 就能复用**——它允许 bind 到「本地端口上
只剩 FIN-WAIT-2 / TIME-WAIT 旧连接」的地址；不允许的是**两个同时存活的 listener**（那才是
`SO_REUSEPORT` 的语义）。旧记录里"SO_REUSEADDR 已在用"只对 `port≠0` 成立且没法在当时的
代码状态下复现，所以这一条按 #38 的实测重写。

**修法**：`listen()` 在 `bind()` **之前**无条件
`setsockopt(SOL_SOCKET, SO_REUSEADDR, 1)`（`port=0` 时无副作用）。**不引入 `SO_REUSEPORT`**：
它允许两个同时存活的 listener 绑同一端口（端口被抢占/劫持的面变大），而这里只需要复用
**已死**进程留下的半关闭连接。

**回归锁**：`tests/test_server_boot.py::test_restart_on_same_fixed_port_after_sigkill_with_open_connection`
（标签页还开着）与 `::test_restart_on_same_fixed_port_after_sigkill_when_old_connection_closes`
（TIME-WAIT；用 `/proc/net/tcp` 等状态真的出现，出现不了就显式跳过）。两条都先用"不带
`SO_REUSEADDR` 的 `bind()` 必须 `EADDRINUSE`"证明阻断真的在这台机器上存在，再走真
`listen()` 断言重启成功。反向注入见 `tests/test_reverse_checks.py` 的 `#38 #2`（去掉
`SO_REUSEADDR` → 第一条回归测试必须红）。

**别再踩**：`tcp_fin_timeout` / `TIME-WAIT` 仍会影响**不带** `SO_REUSEADDR` 的 bind；
看到"同端口重启失败"先确认新 listener 真的设置了这个选项（`port=0` 分支以前是不设的）。

---

### T60 ❌ 就绪标记（`server.json`）先于 `state.db` 迁移发布 → 下一任内核读到半套 schema（C01 已修）

**现象**：CI 上 `tests/test_recovery.py::test_real_kernel_restart_interrupts_half_done_task`
偶发红（实测约 2/80，重跑就绿）：

```text
sqlite3.OperationalError: no such table: worktree_leases
```

**这条 flake 的因果链**（每一步都单独可复现）：

1. `_run()` 的旧顺序是 `write_token()` + `write_server_info()` → `create_app()`；而
   `create_app()` 里每个 store 的构造函数才跑 `migrate()`。于是 `server.json` 出现时
   `state.db` 可能还是 v0。
2. 测试脚手架 `gateway_util.Kernel` 以 `server.json` 为就绪信号：它一出现就返回，测试随即
   `SIGKILL` 第一任内核——kill 落进「标记已在、迁移未提交」的窗口。
3. 迁移的 legacy 步骤是 `executescript`（**不原子**，T50）：kill 可能落在 v4 的
   `CREATE TABLE tasks`（及其索引）与 `CREATE TABLE worktree_leases` 之间，即
   「`tasks` 已提交、`worktree_leases` 不存在、`user_version` 还停在 3」。
4. 下一任连接重跑 v4：第一条 `CREATE TABLE tasks` 撞 `table tasks already exists`，
   `migrate()` 的兜底把「对象已在」当成「这一步做完了」并推进 `user_version`（U23 的修法只
   能区分「整步重放」与「真失败」，**区分不了「同一大步只应用了一半」**）→ 版本继续升到 10。
5. v10 的 `bots` 重建要数每张子表行数（`_V10_BOT_CHILD_TABLES` 含 `worktree_leases`）→
   `SELECT COUNT(*) FROM worktree_leases` → **`no such table: worktree_leases`**，内核起不来。

实测（用与生产逐字一致的 v1~v3 DDL 建库、再手工补 v4 的前半段，重开 `open_state_db` 必现）：

```text
tables before: ['bots', 'repos', 'tasks']
RAISED: OperationalError no such table: worktree_leases
```

**已修（C01）**：`_run()` 里把 `create_app()`（= 所有 store 构造 = `migrate()` 提交）挪到
`write_server_info()` **之前**（`server.py:291-292`）。就绪标记的语义因此变成
「库已是当前 schema + 正在听」——SIGKILL 在标记出现之前发生，下一任内核看到的是「没有标记」
（客户端会等下一次启动），而不是「标记在、库半套」。规格：
[`docs/design/issues/C01-kernel-readiness-order.md`](../design/issues/C01-kernel-readiness-order.md)。

**回归锁**（两条，一条外部、一条进程内）：
`tests/test_server_boot.py::test_readiness_marker_waits_for_schema_migration` —— 测试进程用
`BEGIN IMMEDIATE` 拿住 `state.db` 的写锁，让内核迁移「能开始、不能提交」，然后断言
`server.json` 不出现；释放锁后迁移必须完成、库必须是 `SCHEMA_VERSION`。修复前**确定性红**
（旧顺序下标记紧跟令牌就写出来了），不靠 kill 的时机或概率。
`::test_readiness_marker_is_published_after_create_app` —— 进程内记录 `create_app()` /
`write_server_info()` 的调用顺序、并在两处各读一次 `PRAGMA user_version`。反向注入
`tests/test_reverse_checks.py` 的 C01 条目把顺序换回旧形状 → 第二条必须红（实测红在断言上：
`实际顺序：[('marker', 0), ('create_app', 10), ('marker', 10)]`）。

**为什么没顺手改迁移本身**：根因的另一半在 `storage/db.py::migrate` 的「部分应用」判定，
不在本刀写面（`api/`），且要改就得给 v1~v6 的 legacy 步骤补后置条件/原子性——那是数据层
的一刀。**残留风险与建议修法已登记 06 U24**：在迁移判定里加「对象集合后置条件」，
而不是只认 `already exists`。

**别再踩**：`server.json` 是**就绪**信号，不是「进程起来了」信号。任何「先发通知、后做准备」
的启动顺序都会把准备过程暴露给消费者，而消费者看见通知后的第一个动作往往是杀进程/读写库。

---

## 日志

### T4 ❌ uvicorn 的 `LOGGING_CONFIG` 没有 root logger → 自己的日志全静默（已修）

**现象**：`logger.info(...)` 一条都不出现，连 `logger.warning(...)` 也不出现（取决于 lastResort）。

**实测**：

```python
>>> list(uvicorn.config.LOGGING_CONFIG)
['version', 'disable_existing_loggers', 'formatters', 'handlers', 'loggers']
>>> list(uvicorn.config.LOGGING_CONFIG['loggers'])
['uvicorn', 'uvicorn.error', 'uvicorn.access']     # 没有 root
```

**已修**：`log_config()` 把 `postel_studio` 显式挂到 uvicorn 的 `default` handler。

**为什么重要**：S2 有一条验收（断连后服务端清理）**就是读这条日志**。
没有这个修复，那条测试永远「测不到」。

### T5 ❌ `access_log=False` 管不住 WebSocket 访问日志（已修）

**现象**：

```
INFO: 127.0.0.1:51234 - "WebSocket /gateway/xxx?ticket=d9f3b91abf...8ad" [accepted]
```

**原因**：WS 的三条日志（`[accepted]` / `403` / 关闭码）走 **`uvicorn.error`** logger，
不是 `uvicorn.access`。

**已修**：`_WsQueryRedactor` 过滤 `uvicorn.error`，把 `?` 之后替换成 `?<REDACTED>`。

**两个附带的坑**：
1. logger 的 `filters` 列表**不能**写 `{"()": ...}`，会 `ValueError: Unable to add filter`，
   **让内核直接起不来**；
2. 只能在 `dictConfig` 执行完之后，对 logger 对象 `addFilter`。

**这是 05 §4.1「凭据绝不进日志」的硬约束，不是最佳实践。** 过滤器的覆盖范围只到
「带 `?` 且含 `WebSocket` 的行」——**新加日志时别自己再泄一遍**。

---

## 前端

### T6 ❌ 浏览器 `new WebSocket()` 不能设置请求头

**后果**：Bearer 令牌在浏览器侧**物理上不可用**。这不是我们实现得不好，是 Web 平台的限制。

**替代路的陷阱**：
- `?token=<长期令牌>` → 令牌进 URL → 进日志（05 §4.1）
- 渲染页面时注入 `<script>` → 违反「令牌不进页面源码」

**正解**：一次性 ticket（见 [03/gateway §认证](03-modules/gateway.md#认证一次性-handshake-ticketd1)）。

### T7 ❌ 用 `frame.data` 读 HTTP 路由的返回（已修，曾导致同端口重连也失败）

**现象**：前端按 WS 帧的 `{data, seq}` 包络去读 `/api/where`，拿到 `undefined`，
导致**连端口没变的重连也失败**。真浏览器实测才发现。

**原因**：`/api/health` 与 `/api/where` 回**裸对象**，WS 帧才用包络。
这是**有意的边界**（HTTP 用 HTTP 形状，WS 用帧形状），不是疏漏。

**别再踩**：看到「不一致」先确认是不是有意的边界。**新增 HTTP 路由保持裸对象**，
别引入第三种形状。

### T8 ❌ `style.display = ""` 会回退到 CSS 的 `display: none`（已踩到）

**现象**：想让按钮显示，写 `button.style.display = ""` → 反而不显示。

**原因**：`''` 清空内联样式 → 回退到样式表，而样式表里是 `#reconnect { display: none }`。

**正解**：显式给值 —— `button.style.display = state === "disconnected" ? "inline-block" : "none"`。
`test_page_has_reconnect_button` 断言的就是这一整句。

**S3 的写法（左栏仓库区）**：需要"按状态显隐一整组元素"时，**不要**在 JS 里逐个赋
`style.display`，只改父容器的一个 `data-state` 属性，显隐规则全部写在 CSS 里：

```css
#repos[data-state="loading"] #repo-list { display: none; }   /* CSS 说了算 */
#repos[data-state="ready"]   #repo-state { display: none; }
```

```js
reposEl.dataset.state = state === "connected" ? "ready" : state;   // ✅ 只改这一个属性
```

这样不会有"某一路忘了恢复 display"的半开状态，也不会踩 T8（CSS 里的 `display:none`
被内联的 `""` 回退继承）。`hidden` 属性（`#repos-error` / `#repo-empty`）也只由 JS 切
`true/false`，不从 `""` 开始。

### T9 ⚠️ 前端 DOM 行为没有自动化测试

**现状**：所有前端测试都是**文本断言**（`'classList.toggle(...)' in page`）。
它们证明「这句话在字符串里」，**不证明「灯真的会变红」**。

**真实行为靠人工**：Chrome headless + 真内核 + SIGKILL，读 DOM。
S2 审核时实测：变红 5~22ms、按钮出现、灰化生效、换端口时文案正确且不跳页。

**为什么**：需要 Node + puppeteer，与「不得引入前端构建链」冲突。

**别再踩**：**不要因为 `test_gateway.py` 全绿就认为前端是验证过的。**

### T10 ❌ `location.reload()` 作为重连兜底（已删）

**现象**：端口变了时页面重载，但重载后地址还是旧的 → 仍然连不上，而且用户被"闪"了一下。

**正解**：不重载，`fail()` + 明确文案「内核已换端口或未启动，请从启动它的终端重新打开地址」。
`test_frontend_reports_port_change_and_does_not_guess` 断言页面里**根本没有** `location.reload()`。

---

## 协议与帧

### T11 ❌ `ClientDisconnected` 不是 `WebSocketDisconnect` 的子类（已修）

**现象**：每断一次连接，日志就打一条 `ERROR: Exception in ASGI application` 栈。

**原因**：发帧时发现对端已没，uvicorn 抛的是 `uvicorn.protocols.utils.ClientDisconnected`；
Starlette 的 `WebSocketDisconnect` 是**另一个**类型（实测 `issubclass` 为 `False`）。

**已修**：`except (WebSocketDisconnect, ClientDisconnect)`（`gateway.py:289`）。

**别再踩**：**别把它当冗余删掉。**

### T12 ❌ 帧大小按字符数算（已避免）

中文 1 字符 = 3 字节。字符数不超但字节超的帧必须拒。
`len(text.encode("utf-8"))`，不是 `len(text)`。
`test_frames.py::test_too_large_frame_is_rejected_in_bytes_not_chars` 守着。

### T13 ⚠️ `seq` 是**连接级**，不是全局

「检测丢帧」的语义只在单连接内成立（02b §2.2）。
新连接从 1 重新开始——**不要以为它是全局序号**，也不要为它加全局锁。

---

## 依赖与结构

### T14 ❌ 为绕开循环依赖而用函数内 import（已修，S2 审核退回）

**现象**：`gateway.py` 里 `from postel_studio.api.app import health`（函数内），
注释说「避免 import 环」。

**核实结果**：环**是真的**（模移到模块级 → `ImportError: cannot import name 'health'
from partially initialized module`）。**但结论是错的**——环是因为分层结构不好，
应该改结构（依赖注入），而不是绕开。

**已修**：`app` 把 `health` 作为 `Providers(health=health)` 注入给 `gateway`。

**判断标准**（见 [02-layers §2.1](02-layers.md#21-两处函数内-import的理由不同不要混为一谈)）：

| 理由 | 正当吗 |
|---|---|
| 懒加载（CLI 不想拖起 fastapi） | ✅ |
| 单一事实源（版本号只在包根定义） | ✅ |
| **绕开循环依赖** | ❌ 改结构 |

### T15 ❌ 硬编码版本号并声称「避免 import 环」（已修，S1 审核退回）

**现象**：`paths.py` 里出现 `_VERSION = "0.1.2"` 作为**第三份**版本号。

**核实**：那个「import 环」的理由**不成立**（我已实测），而且第三份副本会在发版时漏改。

**已修**：删掉，改为函数内 `from postel_studio import __version__`（**单一事实源**的正当用法）。

**⚠️ 现在版本号仍有**两个**合法副本**：`pyproject.toml:version` 与
`__init__.py:__version__`。发版时必须一起改。S20 应自动化这件事。

### T16 ❌ 引用不存在的第三方属性（已修，S1 审核退回）

**现象**：用了 `server._exit_if_started`，注释描述它在做什么。

**核实**：**uvicorn 0.54.0 源码里 0 命中**。是无效代码 + 错误注释。

**教训**：注释描述的行为必须能在依赖源码里找到。**"看起来像对的"比"是对的"容易得多**——
这是 AI 生成代码最常见的一类错误。

---

## 测试

### T17 ❌ `uv run` 的包装进程 pid ≠ 内核 pid

**现象**：测试「第二个实例启动应被拒绝」，结果第一个实例看起来死了。

**原因**：`uv run postel-studio serve` 会有**包装进程**，`Popen().pid` 拿到的是包装进程。
用 `os.kill(pid, 0)` 探测或发 SIGTERM 时打到了错的对象。

**正解**：测试直接跑 `.venv/bin/postel-studio`（`test_server_boot.py` 的 `CLI_BIN` 就是
`Path(sys.executable).with_name("postel-studio")`）。

### T18 ⚠️ 测试绝不能碰真实 `~/.postel`

`tests/conftest.py` 有两道锁：会话级 `POSTEL_HOME` + `Path.home` 改写。

**踩过的坑**：S1 复验时误启动了真实 `~/.postel`（用 `uv run` 且没传环境变量）。
残留文件被内核自己的 SIGTERM 清理机制删掉了，但**不该依赖这个**。

**别再踩**：任何新写的集成测试都要传 `POSTEL_HOME` 到 `tmp_path`。

### T19 ⚠️ 断言日志文案是脆弱的（已知，接受）

`test_server_cleans_up_connection_after_client_disconnect` 断言日志里有
`"网关连接关闭"` 与 `"当前活动连接 0"`。

这是**日志不是帧**，没有稳定错误码可断言。改日志措辞会弄挂这条测试。
**接受这个脆弱性**，但改措辞时要知道会连带改测试。

---

## 门禁

### T23 ❌ 变更检测只比 `main...HEAD` → 漏掉未提交的改动（已修，自己写的）

`scripts/gate-codemap.sh` 第一版只跑 `git diff --name-only main...HEAD`。结果是：
代码已经改了、还没提交 → 门禁说「未改代码，无需动代码地图」→ **放行**。
而 pre-commit 触发时，改动恰好就躺在暂存区，正好是这个被漏掉的状态。

**正解**：取三段并集——`base...HEAD` + `--cached` + 工作区，用 herestring 去重逐行判。
`tests/test_gate_codemap.py::test_detects_uncommitted_code_change` 专门守这一条；
把并集逻辑删掉后它会立刻变红（验证过）。

**教训**：门禁自己也要有测试，而且测试要能**让门禁失败**。
只跑「应该通过」的用例，等于没测。

### T24 ⚠️ 浅克隆下变更检测会静默退化成「跳过」

CI 默认 `actions/checkout` 是 `fetch-depth: 1`，没有 `origin/main`，门禁找不到基准就跳过——
**看起来是绿的，其实什么都没查**。

**正解**：`ci.yml` 的 checkout 必须带 `fetch-depth: 0`。脚本本身在找不到基准时打
`⚠️ 找不到基准分支…` 而不是装作通过，是第二道保险。

**通用**：任何「找不到数据就跳过」的检查都要**大声说出来**，否则它会悄悄变成装饰品。

### T39 ❌ 进程替换失败 → 变更检测把「读不到」当成「没改」（已修，Issue #17）

`gate-codemap.sh` 读改动清单原本用进程替换：

```bash
while IFS= read -r f; do [ -n "$f" ] && add "$f"; done < <(git diff --name-only "$base"...HEAD)
```

进程替换需要有 `/dev/fd`。受限容器 / 精简镜像里没有，重定向直接失败：

```text
scripts/gate-codemap.sh: 行 67: /dev/fd/63: 没有那个文件或目录
```

而重定向失败时 `while` 循环**一句都不读**，`changed` 保持空 → 门禁打印
「✅ 未改代码，无需动代码地图」→ **放行**。代码明明改了，门禁说没改。
这是 T24 的镜像形态：T24 是「找不到基准就跳过」，这个是「读不到清单就当空」——
两者都是**假绿**，但后者更糟：它说的不是「我没查」，而是「查过了，没问题」。

**为什么不显眼**：GitHub 的 `ubuntu-latest` 有 `/dev/fd`，CI 永远绿；
只有在这种环境里 `tests/test_gate_codemap.py` 那 5 条「必须拦得住」的用例会红
（实测：`5 failed, 299 passed`，红的全是这一个文件）。

**正解**：`collect()` 用临时文件（`mktemp` + `trap … EXIT` 清理）读清单，
**并且 fail-closed**——`git diff` 非零退出就打印原因并 `exit 1`，绝不报 ✅。
临时文件而不是管道，是因为 `add()` 要改当前 shell 的 `changed`；
管道会把 `while` 丢进子 shell，改动全丢。

**通用**：门禁只有两个方向，要么红，要么绿。**「查不到」必须落在红这一边**；
落在绿那边的每一次，都是在给下一个人一张假通行证。

### T40 ❌ 分支已存在时仍把 commit id 交给 `worktree add` → 静默变成游离 HEAD（S7 已处理）

`git worktree add` 有两种形态，差别不只是 `-b`，**检出对象也不同**：

| `create_branch` | 命令 | 检出什么 |
|---|---|---|
| `True` | `worktree add -b <branch> <path> <start_point>` | `start_point`（commit id） |
| `False` | `worktree add <path> <branch>` | 分支自己的 tip |

S7 的第一版两种形态都传了 `worktree add <path> <sha>`。于是"回收之后再分配"这条路径上：

```text
$ git -C demo worktree add /tmp/wt ffcfc715      # 分支 bot/builder/workspace 已经存在
exit 0                                            # 没有报错
$ git -C /tmp/wt symbolic-ref --short HEAD
fatal: 不是符号引用                          ← 游离 HEAD
$ git -C demo worktree list --porcelain
worktree /tmp/wt
HEAD 27999c10                                     ← 基础提交，不是分支的 tip
                                                  ← `branch` 字段整行消失
```

分支上已有的提交**看不见了**，`git worktree list` 里那条记录也不再显示分支名——
而 `worktree.list` 的过滤条件之一正是"记录里得有个分支"，于是页面上连工作区都不显示了。
**全程零报错**：`git worktree add` 认为它成功了。

**为什么测试第一版没抓到**：写的用例是"分配 → 回收 → 再分配，断言路径相同"，
而路径确实相同。断言 tip 的那条（`test_acquire_after_release_keeps_the_workspace_branch_tip`）
是 S7 补的——**只有"在工作区分支上提交过"的用例才能暴露它**。

**正解**：`add_worktree(create_branch=False)` 时把**分支名**交给 git，不传 sha（见
[gitops](03-modules/gitops.md#写面gitopsworktreespys7)）。`start_point` 只在建分支时使用。

**通用**：一个"幂等"的创建动作，第二次调用必须与第一次**等价**。等价的判据不是
"命令退出码 0"，而是"产物与第一次一致"——这里一致的是路径，不一致的是 HEAD 与分支。

### T41 ❌ 提交时禁用按钮 → 焦点掉回 `body` → 绑在 `<form>` 上的 Escape 静默失效（S8 已处理）

S8 的新建 Bot 表单有一条"Escape 收起表单"的键盘承诺。第一版把 `keydown` 绑在 `<form>` 上：

```js
botCreateForm.addEventListener("keydown", function (ev) {
  if (ev.key === "Escape") { ev.preventDefault(); closeBotCreate(); }
});
```

点击「创建」时，`submitBotCreate()` 先把提交按钮 `disabled = true`（防连点）。**浏览器在
"当前聚焦的元素被禁用"时会把焦点移到 `document.body`**——于是回包到达前的这几百毫秒里，
焦点已经不在表单里，`keydown` 不再冒泡到 `<form>`，Escape 完全没人接。回包失败后按钮虽被
重新启用，焦点也不会自己回来。

真实后果：填了一个非法名字 → 报错 → 想按 Escape 退出 → **没反应**（只能点「取消」）。

**是谁抓到的**：`tools/acceptance/s8_create_bot.mjs` 的第 6 步（真 Chrome 里按 Escape 再读
`#bot-create-form.hidden`）。pytest 里的静态断言（"页面里有这行监听"）当时是**绿的**——
它证明的是"意图存在"，不是"行为正确"（T9 的同一课，这次栽在键盘事件上）。

**正解**：

```js
document.addEventListener("keydown", function (ev) {
  if (ev.key === "Escape" && !botCreateForm.hidden) { ev.preventDefault(); closeBotCreate(); }
});
```

守卫是"表单开着才管"，所以不会抢别的面板的 Escape。另外失败回包会把焦点送回名字输入框
（人要改的就是那里）。

**通用**：凡是把键盘/焦点行为绑在**容器**上，都要问一句"焦点凭什么还在容器里？"
`disabled`、`hidden`、`display:none`、DOM 重建都会把它挤出去。**绑定范围要覆盖焦点可能
去的地方，判定条件要写清楚什么情况下才生效。**

---

## 安全

### T20 ❌ ticket 出现在日志里（已修，S2 发现）

见 T5。**这条单独列出是因为它最危险**：实现者在代码里写了「ticket 不进日志」的注释，
但 uvicorn 的访问日志把它整串打了出来。

**教训**：**「写了注释」不等于「做到了」**。验证一条安全约束的方式是**读真实输出**，
不是读代码意图。`test_ticket_never_reaches_kernel_logs` 就是按这个原则写的。

### T21 ⚠️ 威胁模型的边界必须如实

05 §0 明确：**防的是「Agent 跑偏」和「凭据不小心外泄」，不是「主机被攻陷」**。
同用户的 shell 权限、物理接触、内存取证**不在**威胁模型内。

**别再踩**：不要在某处实现一个"看起来更安全"的机制然后声称它解决了威胁模型外的问题。
也不要因为「同用户攻击者能绕过」就否定 ticket 机制——那是**另一个**威胁。

### T22 ⚠️ 凭据绝不进 Agent 的环境变量（S3+ 会出现）

05 §4.3 硬约束：Agent 子进程的环境变量中**不得包含**可用于 push 的令牌。
需要远端操作时由**内核**发起，而非把令牌交给 Agent。

**本刀还没有 Agent，但 S9/S10 会引入。** 到时要确保这条。

---

---

## 用户数据与子进程（S3 首次出现）

### T25 ❌ `git -C <dir> rev-parse --show-toplevel` 会 discover 到父目录 → 普通目录被"绑定成功"（已修）

**现象**：粘 `/tmp`（一个普通目录）点「绑定」→ 成功，左栏出现 `demo`。

**原因**：`rev-parse --show-toplevel` **不是**"这里是不是仓库"的判据，它是"这里**属于**哪个
工作区"。git 会从 `-C` 给的目录一路向上找 `.git`：

```bash
$ mkdir -p /tmp/ps/outer && git -C /tmp/ps/outer init -q
$ mkdir -p /tmp/ps/plain
$ git -C /tmp/ps/plain rev-parse --show-toplevel
/tmp/ps/plain          # 普通目录自带 .git → 是根
$ mkdir -p /tmp/ps/outer/sub
$ git -C /tmp/ps/outer/sub rev-parse --show-toplevel
/tmp/ps/outer          # 子目录 → 父仓库根（这是 D2 要的正确行为）
```

两条行为共用一个命令，但语义不同。测试里更糟：`tmp_path` 下必然有一堆平级仓库，
于是**每个**普通目录都会被答"是"。终态修法试了三版：

| 版本 | 做法 | 结果 |
|---|---|---|
| v1 | `repo_root()` 返回非 `None` 就算仓库 | ❌ 普通目录、`/tmp` 都过了 |
| v2 | 再要求 `root == target` | ❌ 子目录校正（D2）全断，粘 `proj/src` 变 `NOT_A_REPO` |
| v3 | 要求 `target.is_relative_to(root.parent)`（"根在目标祖先链的紧邻一级"） | ❌ `deep` 的祖先链就含 `root.parent`，恒真 |
| **v4（现行）** | **`target/.git` 存在 → 是根；否则逐级向上找第一个带 `.git` 的祖先；都不是 → `NOT_A_REPO`** | ✅ |

**已修**：`api/repository.py:_bindable_root()` —— 只看**文件系统**（`path/.git` 是否存在），
**不拿 git 的 discover 当判据**；裸仓库才问 git（`rev-parse --is-bare-repository`）。

**别再踩**：
- `gitops.repo_root()` / `is_repo()` 的 docstring 里都写了"别单独当判据"，不是客套话。
- 回归锁：`test_bind.py::test_root_level_plain_directory_that_contains_a_repo_is_not_a_repo`，
  它专门在一个普通目录下面建一个真仓库来制造歧义。
- **接受的近似**：`outer/proj/plain/deep` 与 `outer/proj/src` 在路径上无法区分，前者会被
  校到 `outer/proj`（见 U11）。这条如实记着，别假装解决了。

### T26 ❌ SQLite 的 `ON CONFLICT` 只更新**命中那条约束**的列 → `repo_id` 静默不更新（已修）

**现象**：仓库先无 origin 绑定，再 `git remote add origin` 重绑 → 返回值是新的 URL 哈希
`89473a01e438`，但库里那一行的 `repo_id` 还是旧的路径哈希。**同一条记录，契约是两个 id。**

**原因**（最小复现，不经过本项目代码）：

```python
SQL = (
    "INSERT INTO repos VALUES (?,?,?,?,?) "
    "ON CONFLICT(repo_id) DO UPDATE SET path=excluded.path "
    "ON CONFLICT(path) DO UPDATE SET origin_url=excluded.origin_url"
)
c.execute(SQL, ("aaa", "/p", None, "main", 1.0))
# 第二次命中的是 path 约束；repo_id 不在那个分支的 SET 里
c.execute(SQL, ("bbb", "/p", "https://u", "main", 2.0))
# 结果：[('aaa', '/p', 'https://u', 'main', 1.0)]   ← repo_id 仍是 aaa
```

`ON CONFLICT(path)` 分支只执行它自己 `DO UPDATE SET` 里列的列；`repo_id` 不在里面就不更新。
（而且这条语句只允许"一个冲突目标命中"，两条 `ON CONFLICT` 是 SQLite 的扩展写法，
真正的 upsert 想把 "id 冲突" 与 "path 冲突" 两件事都办掉，可读性也很差。）

**已修**：`storage/db.py:RepoStore.upsert()` 换成**一个事务里的三步**——
按 `path` 命中 → `UPDATE`（含 `repo_id`）；否则按 `repo_id` 命中 → `UPDATE`（含 `path`）；
都没有 → `INSERT`。三行 SQL，每步都能单独读懂。

**别再踩**：把 `upsert` 改回单条 `INSERT … ON CONFLICT` 之前，先跑
`test_rebinding_after_origin_added_updates_the_row`。

> **S3.5 更新**：这条测试的语义已经反过来了——现在断言的是 **id 不变**（U9 已修，见 T32 与
> 08 §6）。所以 `upsert` 按 path 命中的那条 `UPDATE` **不许**再写 `repo_id`。

### T27 ❌ 断连时的空列表会撒谎（已修）

**现象（S3 初版设计时会踩）**：仓库区只在"连上"时渲染；断连时 `repo-list` 为空、`repo-empty`
也不显示——看起来像"没有仓库"。

**D1 的原话**：「若内核不在（连接断了），左栏就没有仓库列表。UI 必须显示「已断开」而不是空列表」。

**已修**：`#repos` 有四个 `data-state`（`loading` / `reconnecting` / `ready` / `disconnected`），
**初始值就是 `loading`**；只有 `ready` 时才显示列表与空态，其它三种状态显示一句状态文案
（「已断开：内核没有连着，仓库列表未知」）并隐藏 `#repo-list` 与 `#repo-empty`
（`assets.py:12887` 的 `setRepoState()`）。

**别再踩**：
- 空态（「还没有绑定仓库」）**只能**在"真的拿到了一个数组"之后出现。
- 浏览器验收时专门做了这一步：CDP 断网 → 读 DOM（`listVisible:false`、
  `emptyVisible:false`、`stateText:"已断开：…"`）→ 恢复网络 → 点「重连」→ 列表回来。
- pytest 里**没有**这个行为的自动化测试（T9 的老问题）。

### T28 ⚠️ 测试环境的 `tmp_path` 下必然有别的仓库 —— 别拿它当"普通目录"

这是 T25 的推论，单独列出来因为它坑人不只一次：**测试里构造"非 git 目录"时，
不能只 `mkdir` 一个 `tmp_path/xxx`**，因为 `tmp_path` 的其他兄弟目录可能已经是仓库。
S3 的 `repo_factory` 把仓库统一建在 `tmp_path/repos/` 下，而"非仓库"用例显式
`shutil.rmtree(x / ".git")`，就是为了让意图（"这确实不是仓库"）不依赖运气。

---

## 审核退回（S3 复审）

### T29 ❌ 粘 `.git` 内部路径会被**静默改绑到外层仓库**（审核发现，已修）

**现象**（审核者构造，实测复现）：

```
粘 <repo>/.git          → 成功，落库 path = <repo>
粘 <repo>/.git/objects  → 成功，落库 path = <repo>
```

**原因**：T25 的修法里那条"逐级向上找第一个带 `.git` 的祖先"——`.git/objects` 的祖先链上
正好有 `<repo>/.git`，于是它被当成"`<repo>` 的子目录"校上去了。**D2 那个坑（用户以为绑了 A
其实绑了 B）换了入口重现**：用户明确粘的是 `.git` 内部，系统不报错，还绑了别的东西。
我自己的 U 清单里没有它，因为我的对照表只想到"普通目录"，没想到"仓库自己的实现细节"。

**已修（第一版，有缺陷）**：`_inside_git_dir()` —— "目标自身或任何祖先的名字是 `.git`"
→ `NOT_A_REPO`。**这一版本身是坏的，见 T31。** 判据最终落成"相对已确认的 `root`"：

```python
relative = target.relative_to(root)
if any(part == ".git" for part in relative.parts):
    return True
```

即：**从仓库根走到目标的那一段路里有没有 `.git`**。root 由 `_bindable_root()` 先求出，
`_inside_git_dir(root, target)` 再判——判据必须拿到 root，不能只看绝对路径。

| 路径 | root | 相对路径 | 判定 |
|---|---|---|---|
| `outer`（工作区根） | 它自己 | `""` | 能绑 |
| `outer/src`（真子目录） | `outer` | `src` | 能绑（校到 `outer`） |
| `outer/.git` / `outer/.git/objects` | `outer` | `.git` / `.git/objects` | **`NOT_A_REPO`** |
| worktree 根（`.git` 是**文件**） | 它自己 | `""` | 能绑（**别把它一起打死**） |
| `/tmp/edge/.git/workspace`（父目录叫 `.git` 的合法仓库） | 它自己 | `""` | **能绑（T31）** |

**别再踩**：
- 回归锁三条：`test_bind_git_directory_itself_is_not_a_repo`、
  `test_bind_path_inside_the_git_directory_is_not_a_repo`、
  `test_bind_refuses_any_path_with_a_dot_git_segment`；防误伤三条：
  `test_worktree_root_with_git_file_still_binds`、
  `test_worktree_subdirectory_still_corrects_to_the_worktree_root`、
  `test_repo_root_whose_parent_is_named_dot_git_still_binds`（+ 它的子目录版）。
- 反向验证（三条，都在 `test_reverse_checks.py` 里固化了）：删掉判定 → 3 条红；只判尾段
  → `.git/objects` 逃逸；**改成"整条绝对路径任意段 = `.git`" → 误杀合法仓库（T31 那条红）**。
- **教训**：判定"用户粘的是不是仓库入口"时，要连同"这个路径在仓库内部扮演什么角色"一起想
  （`.git`、`.git/objects`、`.git/index` 都是实现细节，不是入口）。只想到"目录 vs 仓库"
  会漏掉一整类。

### T31 ❌ 拒绝得太多：父目录恰好叫 `.git` 的**合法仓库**被误杀（复审核回，已修）

**现象**（复审核退时实测）：

```
/tmp/edge/.git/workspace     ← 一个合法仓库：自己有 .git、有提交、能 git status
  → NOT_A_REPO               ❌ 它只是"父目录正好叫 .git"
```

**原因**：T29 的第一版写成 `any(part == ".git" for part in target.parts)`，判的是**整条绝对
路径**的每一段。于是只要 `/tmp` · `/home/u/proj` 之上任何一层目录叫 `.git`，下面就全被拒。
**这是修 T29 时自己引进的新缺陷**：我把"用户粘了 `.git` 内部"和"路径里恰好有 `.git` 这个名字"
混成一件事——前者相对于**仓库根**有意义，后者相对于**文件系统根**没有意义。

**已修**：先求 `root`，再判 `target.relative_to(root)` 里有没有 `.git` 段（见 T29 的代码块）。
`root == target` 时相对路径为空，若 `target.name == ".git"` 仍拒绝（直接粘 `.git` 的兜底）。

**别再踩**：
- 两条回归锁：`test_repo_root_whose_parent_is_named_dot_git_still_binds`、
  `test_subdirectory_of_a_repo_whos_parent_is_named_dot_git_still_corrects`。
- 反向验证：把判据换回"整条绝对路径任意段 = `.git`" → 上述两条红（已固化在
  `test_reverse_checks.py` 的 `T31：...` 那一条）。
- **通用教训（比缺陷本身值钱）**：**"拒绝得太少"和"拒绝得太多"要有一对反向锁**。
  任何"不许 X"的判定，都要同时写一条"合法的 X' 必须仍然能通过"——否则修完泄漏很容易
  顺手改出一个误杀，而误杀在测试里**看起来是绿的**（原来的用例只测"该拒的拒了"）。
  S3 两次退回都是这个形状：第一次退"漏了 `.git`"，第二次退"补得太狠"。

### T30 ❌ 反向验证里的"变绿假象"：注入跑了，但被测测试读的**不是被注入的代码**（已修）

固化 `tests/test_reverse_checks.py` 时踩到三次，每一次都表现为"注入缺陷了，测试还是绿的"：

| # | 假象 | 根因 |
|---|---|---|
| 1 | `Kernel`（真内核子进程）看到的是**已安装的包**，不是 `PYTHONPATH` 指的副本 | `gateway_util.Kernel` 用 `.venv/bin/postel-studio` 且 `env.pop("PYTHONPATH")`。要让内核读副本得用 `python -m pytest`（`-m` 把 cwd 放进 `sys.path[0]`） |
| 2 | 静态 AST 守卫从**测试文件**反推 `src/`（`__file__.parents[1]/"src"`），在副本里运行时它还是读仓库里的原文件 | 被测文件在 `/tmp/.../src`、测试文件还在仓库里，两者不在同一棵树。**从已 import 的包反推**：`Path(repository_mod.__file__).parents[2]` |
| 3 | 守卫里"全项目只有 `gitops/repo.py` 起子进程"那段从测试文件反推 `src`，副本里该路径不存在 → `rglob` 空 → **断言空过** | 同上；改成从**被测文件**反推包目录（`repo.py` → `gitops` → `postel_studio`），并加一句"包目录必须存在"的断言 |

**已修**：三处都改成"从被 import 的对象反推真实位置"；`test_reverse_checks.py` 里还有一条
`test_sanity_the_copy_is_really_what_runs` 专门钉住前提——副本不生效就当场红，而不是让
15 条注入一起"看起来对"。

**别再踩**：写任何"改代码再看结果"的机制，**先写一条证明机制真的生效的用例**。
没这条用例，反向验证本身就是最容易被镀金的东西（和 06 顶部的通用教训是同一件事）。

### T32 ❌ 反向验证只能红一半：「删除任一处保护」**注不出** U9（S3.5 踩到）

**现象**：给 U9（`repo_id` 加 origin 就变）写反向验证时，按直觉注入了两处各自的缺陷——
"把 id 算法改回 URL 哈希"、"让 `upsert` 覆盖 `repo_id`"——结果**两条注入之后，验收 2/3 的
用例全是绿的**。第一反应是"测试漏了"，实际不是。

**原因**：U9 需要**两处同时存在**才复现：

| 状态 | 验收 2/3 的用例 | 为什么 |
|---|---|---|
| (a) 算法依赖 origin **且** (b) `upsert` 覆盖 id（= S3 的真实代码） | **红** | 加 origin → 算出新 id → 覆盖进库 |
| 只有 (a)：算法依赖 origin | 绿 | 规则 1 不写 `repo_id`，算出的 URL 哈希被丢弃 |
| 只有 (b)：`upsert` 覆盖 id | 绿 | 新算法对**同一路径**算出的 id 本来就相同，覆盖了也是同一个值 |

S3.5 修完之后两处都被修好，于是单独回退任意一处都不会让 id 变——这不是测试的问题，
是**两道锁各自独立成立**。能红的注入只有 (a)+(b) 的完整形态。

**怎么处理的**：`tests/test_reverse_checks.py` 里加了 `COMPOSITE_INJECTIONS`（一条注入可改
多个文件片段，只用于 (a)+(b)）；单独两半各写成 `test_each_half_of_u9_alone_*`，**断言它们
仍然绿**，并在 docstring 里写清"为什么绿"。

**顺带抓到的两个"红错原因"**（都固化进了机制）：

1. 注入 `(b)` 时只改 SQL 没改参数元组 → 测试红在
   `sqlite3.ProgrammingError: Incorrect number of bindings supplied` 上。这次"变红"什么也
   没证明。现在 `_RUNTIME_BREAKAGES` 会把这类红判失败。
2. 锚点静默失配：S3.5 改完 `db.py` 后，旧 T26 那条注入的锚点（`UPDATE repos SET repo_id = ?,
   …`）**在源码里已经不存在**，`old in text` 检查若只做一次 `assert` 而不数字数，会让这条
   注入退化成空操作而**永远绿**。现在 `_apply_patches` 要求 `text.count(old) == 1`。

**别再踩**：
- 写反向验证之前先问一句："这个缺陷是**一处**代码造成的，还是**两处**缺一不可？"
- 一处缺陷 → 单点注入；两处 → 组合注入 + 把"单独一半仍然绿"也写成用例。
- **"注入之后测试是绿的"有两种解释**：测试漏了，或者**另一半在兜底**。先证明是哪一种，
  别急着把测试改红。

---

## 分支列表与 ref 解析（S4 首次出现）

### T33 ❌ `%(HEAD)` 的空格是**真值**；整段 strip 只改最后一行的 marker，不改字段数（S4 已处理）

**现象**：用一次 `for-each-ref` 同时取"分支列表"与"当前分支"时（S4 D3 的固定命令），
`%(HEAD)` 有两个反直觉之处：

1. **非当前分支的 marker 是 `" "`（一个空格），不是空串**——它和当前分支的 `"*"` 一样是**真值**。
   用（未 strip 的）marker 做真值判断（`if marker` / `bool(marker)`）判"当前"，
   **除最后一条外全部判反**。
2. `_stdout()` 对**整段** stdout 做 `.strip()`，只会把**最后一条记录**的 marker 从 `" "` 变成
   `""`（**值**变了）——`%00` 分隔符是 NUL、**不是空白**，行尾的 NUL 不会被 strip 掉，
   所以 split 的**字段数恒为 4**（末段是空串）。**字段不会消失**，"整段 strip 会改变段数"是错的。
   实测单分支 / 多分支 / 游离 HEAD / 最后一条有 upstream 等布局，段数全是 4。

**怎么复现**（真跑过；输出就是下面这三行）：

```bash
tmp=$(mktemp -d)
git -c init.defaultBranch=main -C "$tmp" init -q
git -C "$tmp" -c user.email=a@b -c user.name=a commit -q --allow-empty -m init
git -C "$tmp" branch feature
git -C "$tmp" branch zz
fmt='%(refname:lstrip=2)%00%(objectname)%00%(upstream:short)%00%(HEAD)'
git -C "$tmp" for-each-ref refs/heads/ --format="$fmt" | od -c
# feature 行末尾: \0 \0 空格 \n    ← 非当前 = 空格（不是空串）
# main    行末尾: \0 \0 * \n       ← 当前 = *
# zz      行末尾: \0 \0 空格 \n

python3 - "$tmp" <<'PY'
import subprocess, sys
tmp = sys.argv[1]
fmt = "%(refname:lstrip=2)%00%(objectname)%00%(upstream:short)%00%(HEAD)"
out = subprocess.run(
    ["git", "-C", tmp, "for-each-ref", "refs/heads/", "--format=" + fmt],
    capture_output=True, text=True,
).stdout
for line in out.strip().splitlines():
    fields = line.split("\x00")
    print(f"字段数={len(fields)} 名字={fields[0]!r} marker={fields[3]!r} 真值判当前={bool(fields[3])}")
PY
# 真实输出：
# 字段数=4 名字='feature' marker=' ' 真值判当前=True   ← 判反（非当前被当成当前）
# 字段数=4 名字='main'    marker='*' 真值判当前=True
# 字段数=4 名字='zz'      marker=''  真值判当前=False  ← 最后一条，碰巧对
```

**为什么这个坑特别阴**：真值判断下，**最后一条**非当前分支因为被整段 strip 成 `""`，
反而**碰巧判对**。于是：

- 只测单分支仓库（当前分支在最后一条）→ 通过；
- 只断言最后一行的用例 → 通过；
- 只有"多分支里非最后一条的非当前分支"才会露馅。

**怎么防**（`gitops/repo.py:list_branches`，S4 的写法）：

- 字段逐个 `.strip()`，当前判定写 `marker == "*"`，**不要**用真值判断；
- `len(fields) != 4` 只可能意味着 `--format` 被改写 / git 换了实现：**不猜**（猜成"非当前"
  等于把坏数据当正常结果），整体返回 `None` —— "问不出来"是 D4 已经定义好的诚实答案
  （帧层翻成 `REPO_NOT_BOUND`）；
- 回归测试：`tests/test_branches.py` 的 **D7 第 2 行**（断言**每一条**分支的 `isCurrent`，
  且 `feature` 是非最后一条的非当前分支）、**第 3 行**（当前分支恰是最后一条且有 upstream）、
  **第 7 行**（`color.ui always` + 非 ASCII 名）；
- 反向验证：`tests/test_reverse_checks.py` 里把 `marker == "*"` 注入成 `bool(fields[3])`
  → 上述用例**真的变红**（已固化；T32 的纪律：注入必须真的红，且红在断言上）。

**教训**：① 布尔"标记字段"的空值可能是**真值**（空格），永远用显式比较，别用真值；
② 整段 strip 改变的是**值**，不一定是**段数**——解析器和它的"怎么复现"都要盯实测字节；
③ 只测边界（单分支 / 最后一条）的用例会给 bug 开后门，**列表类断言要遍历每一条**。

## 差异视图（S5：第一次把用户 ref 送进 git）

### T34 ❌ git 的用户配置会改 diff 输出——每一条都要一个 flag 钉死（S5 已处理）

**现象**：同一个仓库、同一对 commit，用户机器上的 git 配置不同会让 `repo.diff` 给出**不同答案**。
这不是过度设计：下面每条都在 `/tmp` 里**真跑过**（git 2.53）：

| 配置 | 不钉 flag 会怎样 | 钉法 |
|---|---|---|
| `color.ui=always` | patch 里混入 ANSI：`od -c` 首字节是 `033 [ 1 m`（`\x1b[1m`） | `--no-color` |
| `diff.external=false` | patch 直接失败：`fatal: 外部 diff 退出，停止在 f.txt`，exit 128 | `--no-ext-diff` |
| `.gitattributes` + `diff.<driver>.textconv` | hunk 内容被换成外部命令输出（实测 `-SECRET` / `+b` 而不是 `-a` / `+b`） | `--no-textconv` |
| `diff.renames`（缺省 **true**） | 重命名算 1 个文件（`0 0 old => new`）；用户设 false 就变 2 个文件（`0 2 old` + `2 0 new`） | `--no-renames`（MVP 裁决：重命名 = 一删一增，D4） |
| `diff.context=1` | hunk 从 `@@ -2,7 +2,7 @@` 变成 `@@ -4,3 +4,3 @@` | `--unified=3` |
| `core.quotePath`（缺省 true） | 非 ASCII 路径变 `"\344\270\255\346\226\207.txt"`；关掉后是 `中文.txt` | `-c core.quotePath=false`（**必须放在 `diff` 子命令之前**） |

**怎么复现**（S5 实测脚本的形状）：

```bash
tmp=$(mktemp -d); cd "$tmp"; git init -q --initial-branch=main p; cd p
git -c user.email=a@b -c user.name=a commit -q --allow-empty -m init
printf 'one\ntwo\n' > f.txt; git add -A; git -c user.email=a@b -c user.name=a commit -q -m base
git checkout -q -b feature; printf 'one\nTWO\n' > f.txt; git add -A
git -c user.email=a@b -c user.name=a commit -q -m change; git checkout -q main
git config color.ui always
git diff --no-ext-diff main...feature | od -c | head -1   # 033 [ 1 m ...
git diff --no-color --no-ext-diff main...feature | head -1 # diff --git a/f.txt b/f.txt
git config --unset color.ui; git config diff.external false
git diff main...feature >/dev/null; echo "exit=$?"          # exit=128（外部 diff）
git diff --no-ext-diff main...feature | head -1; echo "exit=$?"  # diff --git ...; exit=0
```

**教训**：① "git 的输出"不是你的输出——用户的全局/仓库配置都参与；② 定 flag 时**逐条**想
"哪个配置会改这个字节"，并写成测试；③ 反向验证：把 `--no-color` / `--no-ext-diff` 从
`DIFF_FLAGS` 里删掉 → `test_patch_has_no_ansi_when_color_ui_always` /
`test_patch_ignores_external_diff_driver` **真的变红**（D12 #1/#2 已固化）。
**位置**：`gitops/repo.py` 的 `DIFF_FLAGS` / `STAT_FLAGS` / `_DIFF_CONFIG`。

### T35 ❌ 三点 diff 没有共同祖先时 git 报的是"无合并基线"，不是 500（S5 已处理）

**现象**：`git checkout --orphan` 造两个不相干历史后：

```text
$ git diff --numstat main...other
fatal: main...other：无合并基线        # exit 128，stdout 空
```

`repo.diff` 的契约是 `ok:false` + `BAD_REF` + 一句人话「两个 ref 没有共同祖先，无法比较」，
**不是** `INTERNAL`（那会把正常处境报成"未预期错误需报障"），也**不新增码**（07 §1.3 里
`BAD_REF` 是语义最贴的：分支/提交不存在——比较基线不存在）。回归：`test_unrelated_histories_are_bad_ref`。

**别再踩**：不要把 `git diff` 的非零退出统一翻成 `INTERNAL`；D7 的表里没有一行是"未预期"——
先按**语义**找最近的既有码。

### T36 ❌ `--numstat` 必须 `-z`；而且不能和 `--unified` 同给（S5 已处理）

**现象 1（路径可含制表/换行）**：`--numstat` 的默认输出按 `\n` 分行，路径里的换行会被转义成
`"new\nline.txt"`（带引号）——按行切、再按 `\t` 切都会坏。**必须** `-z`：

```text
$ git -c core.quotePath=false diff --numstat -z --no-renames main...feature | od -c
-  \t   -  \t   b . b i n \0            ← 二进制：-/-，计 1 个文件
0  \t   0  \t   m o d e . s h \0        ← 纯 mode 变更：0/0
1  \t   0  \t   n e w \n l i n e . t x t \0   ← 路径里的换行**原样**在 NUL 记录里
1  \t   0  \t   t a b \t n a m e . t x t \0   ← 路径里的 tab 也是原样
```

解析时**只取前两段**（`record.split("\t", 2)`），路径怎么脏都不影响统计。

**现象 2（`--unified` 会把 patch 混回来）**：`--numstat` 隐含 `--no-patch`，但 `--unified`
隐含 `--patch` 并把它覆盖回来——git 2.53 实测：

```text
$ git diff --numstat -z --unified=3 main...feature | od -c | head -2
1 \t 1 \t f . t x t \0 \0 d i f f   - - g i t   a / f . t x t ...
                ↑ numstat 记录          ↑ 完整 patch 也出来了
```

按 NUL 切记录时，patch 段会被当成第 2 条"记录"，解析直接崩或被静默算错。所以
`STAT_FLAGS` 是 `DIFF_FLAGS` **去掉 `--unified`** 的那一组；`--unified=3` 只给 patch 用。

**回归**：`test_stat_counts_binary_file_without_line_counts` / `test_stat_counts_mode_only_change`
/ `test_rename_counts_as_delete_plus_add` / `test_stat_exact_numbers`（S5 的 -z 解析）；
`--unified` 那条由 `test_patch_contains_expected_line_kinds` + 实现里的 `STAT_FLAGS` 守着。

### T37 ❌ 页面 JS 的转义要在 Python 字符串里**多写一层**（S5 真浏览器抓到）

**现象**：S5 的 `#diff` 面板加完后，`tests/test_diff.py` 的 7 条页面契约**全绿**，但真 Chrome 打开
页面时整页 JS 不执行：`PAGEERROR: SyntaxError: Invalid or unexpected token`，`#repos` 永远停在
`loading`（`s5_diff.mjs` 卡在等 `#repos=ready` 超时）。

**根因**：页面 JS 是 `assets.py` 里的一个 Python 三引号字符串。JS 想要 `patch.split("\n")`，
Python 源码必须写 `patch.split("\\n")`——写成 `"\n"` 时 Python 会在渲染阶段把它变成**真换行**，
于是浏览器看到的是跨行的字符串字面量。同理 JS 里的单反斜杠（`line.indexOf("\\")`）在 Python
源码里要写四个反斜杠。

**实测**：

```text
$ python -c 'from postel_studio.web import assets; …'   # 把渲染后的 <script> 抽出来
$ node --check /tmp/page.js
/tmp/page.js:355
    var lines = patch.split("
                            ^
SyntaxError: Invalid or unexpected token
```

改成 Python 源码 `"\\n"` 后 `node --check` 通过、整页 JS 正常。

**为什么 pytest 抓不到**：那 7 条页面契约是 `assert "…" in page` 的**文本断言**（T9 的老问题），
它们证明"这句话在页面里"，不证明"浏览器能解析这段 JS"。`06 §5` 写了不要求单测覆盖 DOM——
但**语法错误是静态可查的**：改内联 JS 后跑 `node --check`（或直接跑真浏览器验收脚本）。

**教训**：① 在 Python 里写内联 JS，每一层转义都要数一遍（`\n` / `\\` / `\x1b`）；
② 文本断言全绿 ≠ 页面能跑——改前端后**必须**跑 `tools/acceptance/*.mjs`（DoD §3.2 同一纪律）；
③ 抓到后先把现象记下来：这条坑是 S5 实施时真踩到、真修掉的。

## Bot 与 charter（S6：第一次把用户可编辑文本落进状态根）

### T38 ❌ `mkdir(mode=0o700)` 只管叶子、`write_text` 是 0644 —— 权限必须逐层显式 chmod（S6 已处理）

**现象**：`<状态根>/bots/<repo_id>/<bot>/` 要求目录 `0700`、`charter.md` `0600`（05 §4.1）。
只写 `Path("a/b/c").mkdir(parents=True, mode=0o700)` + `write_text(...)` 时，`stat` 出来是
`0755 / 0755 / 0700` 与 `0644`——**父目录与文件都比契约松**。

**实测（umask 022，D3 的原始命令）**：

```text
$ python -c "from pathlib import Path; import stat; Path('a/b/c').mkdir(parents=True, mode=0o700); print([oct(stat.S_IMODE(p.stat().st_mode)) for p in (Path('a'),Path('a/b'),Path('a/b/c'))])"
['0o755', '0o755', '0o700']
$ python -c "from pathlib import Path; Path('a/b/c/f.txt').write_text('x'); import stat; print(oct(stat.S_IMODE(Path('a/b/c/f.txt').stat().st_mode)))"
0o644
```

**修法**：每一层建完显式 `_chmod(path, 0o700)`；写 charter 用 `paths.atomic_write`
（mkstemp `0600` → fsync → rename，顺带保证读到的永远是完整文件，不会读到半截 charter）。

**测试纪律**：权限用例必须断言**真实 `stat` mode**，并且**先把 umask 设成 `0o022` 再跑**——
本机 umask 恰好是 077 时，去掉 chmod 的反向注入不会变红（那就是假测试）。

**防线**：`tests/test_bot_charter.py::test_ensure_memory_space_layout_and_permissions`
（D11 #5）+ 反向注入 D12 #2（`write_text` 替 `atomic_write`）/#3（去掉逐层 chmod）。

### T42 ❌ 把**历史值**当活路径：`provider='acp-legacy'` 直接用会在新 run 里复活 ACP（A01 已处理）

A01 删掉了 ACP 客户端，但数据库里仍有历史 Bot 行写着 `provider='acp-legacy'`（D04a 的读时映射
就是为这一天准备的）。如果新 run 直接用这一列拼 provider，代码会去找一个已经不存在的适配器：
轻则任务失败得像产品 bug，重则「删掉的东西又活回来」。

**正解**：`acp-legacy` / `NULL` 是**历史值**，只用于渲染历史；新 run 经
`domain/state.py:provider_for_new_run` 解析到配置的原生 provider，**不重写**存储值。
`runner.ProviderConfig.model_for_new_run` 是唯一消费点。

**防线**：`tests/test_runner.py::test_acp_legacy_bot_runs_on_the_configured_native_provider`；
反向注入 A01 #2（把解析换成 `(stored_provider, stored_model)`）必须让它变红。

**通用**：删除一条路径时，先找「旧值的读取点」。只会读的旧值要映射，不要当输入。

### T43 ❌ 把凭据校验放进 `create_app()`：没有 key 的机器连仓库都看不了（A01 已处理）

A01 之前「派活要装 Agent」；换成原生 runtime 后，直觉写法是在启动时构造 provider，而
`OpenAIChatConfig` 会校验 `api_key` 非空。那会让**没有模型凭据的机器**直接起不来——可它仍然
应该能看仓库、看历史、跑 doctor。

**正解**：配置解析只读环境、从不要求 key；provider 在 `NativeSession.prompt()` 里构造，缺凭据
只让**这次 run** 失败（`failed` + `ADAPTER_UNAVAILABLE`）。secret 是 `repr=False` 的字段，
不进日志/异常。

**防线**：`tests/test_a01_no_acp.py::test_app_boots_without_model_credentials`（真子进程、
清空三个环境变量、`/api/health` 200）；`tests/test_runner.py::test_missing_credentials_fail_the_run_not_the_boot`。

**通用**：启动依赖（boot）与执行依赖（run）分开。凡是「用户可能没配」的东西，第一句话必须是
「没配也能起来」。

### T60 ⚠️ 「删掉一条运行路径」必须机械可证：AST 断言 + 反向注入（A01）

grep 注释、看 diff、口头保证都证明不了「运行路径里没有 ACP」——**注释和文档里还会提到它**，
而 `import` 藏在 `from X import Y`、函数内延迟 import、`__init__` 重导出里都能漏掉。

**正解**：`tests/test_a01_no_acp.py` 解析 AST（`from x import y` 展开）、在干净子进程里
boot 后检查 `sys.modules`，再配一条反向注入（把 `import postel_studio.agent` 加回 `runner.py`，
目标断言必须红）。`gate-layers.py` 同时删掉被删模块的登记。

**通用**：删除类验收 = 「目标不存在」的机械断言 + 「断言真的会红」的注入，二者缺一不可。

## 派活与编排（S10 首次出现）

### T44 ❌ `transition` 只拿了线程锁、没拿连接 → UPDATE 的写事务永不提交，堵死所有写（已修）

症状极其隐蔽：单测全绿，真实服务里**第一个任务之后**所有写操作 `database is locked`。
定位过程用了逐步 label：把疑点从 orchestrator 缩到 `TaskStore.transition`，再在方法里
插 `self._conn.in_transaction` 检查——发现方法返回后连接**仍在事务里**。

根因：第一版只写了 `with self._lock`（保护并发），没写 `with self._conn`（提交事务）。
`sqlite3` 的 `Connection` 上下文管理器的语义是**事务边界**（退出时 commit/rollback），
不是连接开关；UPDATE 一执行就隐式开写事务，不提交就一直持着写锁，把其它连接全部堵死。
修法一行：`with self._lock, self._conn:`。

**为什么单测没抓到**：测试各自用临时库、每个连接用完即弃，锁死的连接随测试结束消失；
只有「同一个库被多个连接长期共享」的真实形状才会暴露。

**通用**：手写锁管并发，事务边界管持久化——**二者替代不了对方**。任何「拿了锁就完事」
的写方法都要问一句：事务谁提交？防线：`tests/test_dispatch.py` 的 race 测试与
`mark_interrupted` 后的读回断言；教训记录在 [storage-db §transition](03-modules/storage-db.md) 与
[06-data-model §7](../design/06-data-model.md)。

### T45 ⚠️ 反向注入要打**组合拳**：单删一道防线时，下一道会兜住（S10 踩到）

S10 的 BUSY 有两道防线：orchestrator 的活跃预检 + `tasks_active_per_bot` 部分唯一索引
（D5 的设计：检查给友好错误，正确性靠索引）。第一版反向注入只删预检——
**测试保持绿**，因为 `IntegrityError` 照样被翻成 `BUSY`，注入看起来「没生效」。

这不是注入失败，是防线冗余按设计工作。正解：注入必须**同时**删预检 + 删索引
（`_RUNTIME_BREAKAGES` 里的 S10 #2 是一条组合项），BUSY 测试才会红。

**通用**：给「多层防御」写反向锁时，先画清楚每层**单独**被拆后行为如何变化——
如果删掉一层行为不变，那层就不该单独注入；如果删掉全部行为才变，注入就是组合项。
「注入了但测试还绿」要先怀疑防线冗余，再怀疑注入没打中被测代码（T30 的教训）。

### T46 ❌ ULID 的**前缀**不能当短 id：同毫秒必然撞车（S11 实测）

候选分支名第一版用 `task_id[:8].lower()`。实测两个连续派活的任务 ID 是
`01M8E3EYAZ10VYDVQ...` 与 `01M8E3EYAZ10VYDVQ...`——同毫秒时前 40 位全是时间戳，
前缀**必然**相同，第二个任务直接 `failed` + `INTERNAL`「候选分支已存在：
bot/builder/01m8e3ey」。

**正解**：取 ULID 的**随机尾部** 8 位（`task_id[-8:]`），同毫秒碰撞概率 2^-40。
防线：`test_candidate_branch_name_is_predictable_and_sanitized` + 反向注入 S11 #1。
**通用**：给 ULID/时间戳 id 取"短 id"时先问：截的是时间段还是随机段？截时间段等于
把"同一毫秒"变成确定性碰撞。

### T47 ⚠️  redundant defence 的反向注入要拆到最后一道（S11）

S11 的"无事可做"有三道守卫（commit 前、commit 后、`diff_stat == 0`）。反向注入第一版只拆
第一道——测试仍绿；拆前两道——仍绿，第三道兜住；**三道全拆**才红。
这是 T45（BUSY 双锁）的同一教训第二次出现，已把 S11 #3 登记成组合注入。
**通用**：写注入前先数一数代码里有几道等价守卫；"注入了但绿"先怀疑冗余，再怀疑注入没打中。

### T49 ⚠️ 改 `data-state` 取值要同步所有验收脚本（S13 实测）

`#candidate[data-state]` 从 S11/S12 的 `done` 改成 S13 的 `reviewState` 后，s11/s12
验收脚本里 `=== "done"` 的等待条件永远不满足（CHECK 6 / CHECK 15 超时）。
**通用**：`data-state` 是 DOM 契约，和 id 一样要全仓 grep 所有断言；前端改它的取值集合时，
把 `tools/acceptance/*.mjs` 当作消费者同步更新，并在 spec 里显式记录破坏性变更。

### T48 ⚠️ 验收脚本的 check(ok, label) 参数顺序写反 → 全程假绿（S13 实测）

`s12_inbox.mjs` 的调用写成 `check("标签", 布尔表达式)`，而 `check(ok, label, detail)`
把第一个参数当布尔——标签是非空字符串（truthy），于是**每条检查都 ✓**，布尔表达式
被打印成 `true`/`false` 当标签。直到 `CHECK ✓ 10 false` 才暴露。

**正解**：`check()` 同时兼容两种顺序（`typeof a === "string" ? b : a`），并把 s12/s13
两个脚本都修好重跑；修后 s12 仍 17/17 真绿、s13 暴露出一条真实失败（默认列表未隐藏
rejected），修正后 14/14。**通用**：验收脚本的 `✓` 也要反向注入一次——故意让一条检查失败，
确认计数真的加了；否则"全绿"可能只是断言没接上。

## 数据层（D01 首次出现）

### T50 ❌ `sqlite3` 的 legacy 模式**不对 DDL 开事务**：`executescript` 与逐条 `CREATE` 都不是原子的（D01 已处理）

**现象**：给 `_MIGRATIONS` 加"一次建十二张表"的迁移，任何一条 DDL 中途失败（或进程被杀），
库里都会留下**半套 schema**，而版本号的推进逻辑可能把它当成"这一步做完了"。

**原因**（两个叠在一起）：

1. Python `sqlite3` 的隐式事务（`isolation_level` 默认 legacy）**只在 DML 前**自动 `BEGIN`；
   `CREATE TABLE` 是 DDL，逐条 `conn.execute` 就是逐条自动提交——`with conn:` 兜不住它。
2. `conn.executescript()` 更干脆：执行前先隐式 commit 打开中的事务，脚本本身也不包事务。

**正解**（D01 的 `_migrate_to_v8`）：函数式迁移里自己 `BEGIN IMMEDIATE` … `COMMIT`，失败
`ROLLBACK` 后原样抛出；DDL 元组**一条语句一项**（`conn.execute` 不能一次跑多条）。
并把 `migrate()` 的"对象已存在 → 推进版本"兜底**收窄到 SQL 字符串步骤**：函数步骤抛错 = 已回滚，
再吞掉就等于给半套 schema 盖章。真库证据：`tests/test_schema_v8.py::test_failed_v8_step_leaves_the_v7_database_unchanged`。

### T51 ❌ `PRAGMA foreign_key_check` 对**空子表**不检查父表是否存在（父表缺失也返回零行）（D01 已处理）

**现象**：迁移把子表建在父表之前/漏建父表，`PRAGMA foreign_key_check` 却返回零行，迁移"校验通过"；
等到第一条写入才 `no such table: main.<parent>`——错误离现场很远。

**原因**：SQLite 建表时允许 FK 指向不存在的表（这也是循环外键能建出来的原因），而
`foreign_key_check` 只逐行比对**已有数据**；空子表没有任何行可比。实测：父表不存在时它返回 `[]`。

**正解**（D01 的 `_v8_foreign_keys_resolve`）：迁移里逐张表跑 `PRAGMA foreign_key_list(<table>)`，
断言每个 `row[2]`（父表名）都在 `sqlite_master` 里；再跑全库 `foreign_key_check` 查行级违规。
真库证据：`tests/test_schema_v8.py` 的迁移用例（建表顺序 + AC4 回滚）。

## 远端与凭据（G02 首次出现）

### T52 ⚠️ 40-hex commit sha 与 classic OAuth access token **同形**（G02 已接受这个取舍）

经典 GitHub OAuth access token 是 40 位十六进制，commit sha 也是。`security/redact.py` 把 40-hex
一律当 token 擦掉，所以错误消息里出现 commit sha 时也会变成 `***`。这不是 bug，是刻意的
「宁可误伤 sha 也不放过 token」（G02 D5）：两者的区分在密码学上不存在，任何「只在 token 上下文里
才擦」的规则都会漏掉 `print(token)` 这种最危险的形态。

**症状**：live smoke 把最新 commit sha 放进 summary 再用 `contains_secret()` 断言时失败（实测
`contains_secret('{"latest_commit": "a1a4f0d1…"}') == True`）。**处理**：live smoke 把 sha 从
「必须无 token 形态」的 blob 里移出，但每个字段仍单独断言真实 token 不出现。
**不要**为了少擦几个 sha 去放宽 `_TOKEN_PATTERNS`——先读 G02 D5 与 `tests/test_security_redact.py`。

### T53 ❌ 翻页后再过滤时，cursor 的 offset 必须按 **raw** 条目前进（G02 已修）

`list_issues` 先按 GitHub 的 `page` 取一页，再**在本地过滤掉 PR**（GitHub 的 issue 列表包含 PR）。
G02 第一版用 `offset + len(filtered_items)` 生成 next cursor：某页 2 条里 1 条是 PR 时 offset 只前进
1，下一页又被算回第 1 页 → 实测得到 `[3, 3, 4]`（issue 3 出现两次）。

**修法**：`_page(..., advanced=len(raw_items))`——分页 offset 描述的是「平台消费了多少条」，不是
「过滤后剩多少条」。新适配器只要做「翻页后过滤」就必须同样处理，否则就会静默重复/丢行。
测试：`tests/test_github_adapter.py::test_list_issues_excludes_pull_requests_and_keeps_labels`。

### T54 ❌ `urllib` 的 `HTTPError` **本身是 response**，不是裸异常（G02 已处理）

`urllib.request.urlopen` 对 4xx/5xx 抛 `HTTPError`，而它带着 status/headers/body。如果先
`except URLError` 把它当连接失败，G02 的 7 类错误就会退化成只剩 `network`——401 分不出
「token 失效」、403 分不出「没权限 / 主限流 / 次限流」，`retry_after` 也拿不到。
**修法**：`transport.py` 先 `except HTTPError` 把 body 读出来返回 `HttpResponse`，只有「没有应答」
才抛 `TransportError`。测试：`tests/test_github_transport.py::test_4xx_is_a_response_not_an_exception`。

### T55 ⚠️ OAuth loopback 回调页**不能回显 code/state**（G02 已处理）

授权码是一次性凭据；如果回调响应页把它回显出来，浏览器历史、截图、代理日志都会变成凭据泄漏面。
`LoopbackCallback` 的响应是固定 HTML，且 `log_message` 被覆盖成不打印 query string（query 里就有
code）。新增回调端点时照抄这两条。

### T63 ❌ ETag 缓存拿 **304 的缓存 header** 决定「列表到此结束」→ 追加的评论被静默吞掉（C02 已修）

**现象**：同一个 adapter 实例先 `list_comments`、再有人在末尾追加一条评论、再读一次——新评论不
见了。`_find_comment_by_marker` 因此查不到自己刚发的评论，G04 的「丢应答 → 查重再发」路径会**重复
发帖**。G07 conformance 的 Q6 记录了这个洞（它读回写用新实例、发到有一页余量的线程，所以没被判红）。

**原因**：`_json` 把 `(etag, payload, headers)` 整体缓存，304 时把**缓存的 header 一起返回**；
`_json_all` / `_page` 用这些 header 里的 `Link` 决定要不要继续翻页。评论是 oldest-first，追加不改变
第一页 body → ETag 命中 304 → 缓存的「没有下一页」被当成事实 → 旧最后一页之后的条目不出现。而
GitHub 的 304 **不带 `Link`**（[SO #18489441](https://stackoverflow.com/questions/18489441/conditional-requests-with-paging-when-using-the-github-api)、
[community #24687](https://github.com/orgs/community/discussions/24687)、qwen-code 的条件请求设计笔记），
所以 304 本身也证明不了「列表结束」。

**修法（C02 D1）**：缓存只能替 **body** 作证，不能替「列表结束」作证。分页读
（`_json(..., paginated=True)`）对「缓存里没有 `rel="next"` 的页」**不发 `If-None-Match`**，用一次
活的 200 拿 `Link`；缓存里**有** next 的页继续走 304——跟上它只可能多读，不可能少读。代价是重复读
未变化的评论线程会重新拉它的最后一页（单页线程 = 每次都拉），这是 oldest-first 列表 + 304 无 `Link`
下能发现追加的最小代价。

**测试**：`tests/test_github_adapter.py::test_etag_cache_does_not_hide_a_comment_that_opens_a_new_page`、
`::test_etag_cache_still_revalidates_only_the_terminal_page`；写面
`tests/test_github_write.py::test_post_comment_marker_lookup_sees_a_comment_that_opened_a_new_page`；
反向注入 `tests/test_reverse_checks.py` 的 C02 条目。

**别再踩**：别把「合并 304 的新 header」当修法——GitHub 的 304 根本没有 `Link`，那等于没修。测试夹具
`tests/fixtures/loopback.py` 的 304 现在也只回 `ETag`（夹具比 GitHub「更友好」会让错修法通过）。
## 远端兼容层（G06 首次出现）

### T56 ⚠️ 读 git 的四个「看起来对、解析出来是错的」形状（G06 已处理）

G06 的本地适配器不重新实现 git，只解析 CLI 输出。四处形状是实测踩出来的，改这一段前先读：

1. **`git log --format` 不能按行切**：`%B`（原始 message）本身含换行，按行切会把多行提交
   消息切成两条记录。正解：字段之间、**记录末尾**都用 `\0`（`_LOG_FORMAT` 最后是 `%x00`），
   按 NUL 分块、每 6 块一条记录；记录之间的那个 `\n` 落在下一块的**开头**，要
   `removeprefix("\n")`。`--allow-empty-message` 造出的空消息也不会与分隔符混淆。
2. **`ls-tree -r` 不含目录项**：G01 D6 要的是「递归扁平列表，目录和它的子项都是条目」，
   `-r` 只给 blob/gitlink。必须 `-r -t`；要 size 再加 `-l`（tree/gitlink 是 `-` → `None`）；
   非 ASCII 路径必须 `-z`，否则 `core.quotePath` 会把 `中文.md` 输出成 `"\344\270..."`，
   适配器就会报告一个不存在的路径。字段顺序是 `mode type sha size<TAB>path`，size 右对齐。
3. **`cat-file blob <rev>:<path>` 对目录/gitlink/不存在一律非零**，但**先量尺寸再读**要两条
   命令（`cat-file -s` 能取对象大小、`cat-file blob` 才拒非 blob）。想只起一次进程用
   `cat-file --batch`，但那要自己管超时——本刀选了两次 `subprocess.run`（各自 5s 超时）。
4. **测试夹具里 `git add -A` 会把已登记的 gitlink 删掉**：先 `update-index --add --cacheinfo
   160000,<sha>,vendor/lib` 再 `git add -A`，后者看到工作区没有 `vendor/lib`，就把 index 里的
   子模块条目 stage 成删除。要造「树里有子模块」的仓库，`update-index` 必须放在最后一次
   `git add -A` 之后。实测就是这样丢了一个 commit 的 gitlink（`test_get_tree_is_flat_*` 才发现）。

**顺带的两条**：裸仓库没有工作区，探测顺序必须是 `--is-inside-work-tree` →
`--is-bare-repository` → `--absolute-git-dir`（`.git` 目录两者都是 false，要拒绝）；游离 HEAD
时 `symbolic-ref` 退出码是 1 而不是空串，`default_branch` 的兜底要按退出码判（G06 D3）。

### T57 ❌ 评论按 marker 「查重」用子串会把围栏里的引用当成已发过（G04 已处理）

GitHub 的 issue comment 没有幂等键，G04 用正文里的 bot marker 当身份：POST 之前先查有没有
`raw_body` 以该 marker 开头的评论。第一版很自然写成 `marker in comment.raw_body`——**那是个坑**：
doc 14 §3 说 marker 在围栏/行内代码里是**字面文本**，于是「别人在代码块里引用我们的 marker」
（一句解释、一个示例）会被当成「这条已经发过了」，`post_comment` 直接返回那条别人的评论，
真正的评论永远发不出去，而且**测试全绿**（happy path 里没有这种评论）。
**修法**：查重是**前缀身份**——`raw_body.startswith(marker)`，与 doc 14「Bot 正文以恰好一个 bot
marker 开头」的契约一致。测试：`tests/test_github_write.py::test_post_comment_marker_inside_a_fence_is_not_an_idempotency_key`
（预置一条「围栏里引用 marker」的评论 → 仍必须 POST 且返回新 id）。反向注入 G04 #1 打的是同一片
代码的字节完整性（body 归一化 → 逐字节测试红），两条合起来才守住「marker 是身份、不是文本」。
**别再踩**：凡是「在正文里找一段特殊文本」的判定，先问「这段文本在正文里合法出现的所有位置」——
身份类标记只在**约定位置**（开头）才有身份含义。

## 远端标记（G05 首次出现）

### T58 ❌ 在正文里「找 marker」必须跳过围栏/行内代码：位置和上下文都是语义

doc 14 §3 说得很清楚：marker 在 fenced code / inline code 里是**字面文本**。G05 的解析器因此
先切出代码段（围栏整块、连反引号一起；行内 span 按等长反引号配对），再扫 marker，代码段原样
输出。反例很朴素：有人在一段示例里写 `<postel-m-…>`，如果解析器按整串扫，它就会变成一条活的
mention——UI 里凭空多出一个 chip，信任判定若也写错，还能被当成身份。

**与 G04 T57 是同一类坑的两面**：G04 的写面查重必须**只看前缀**（`startswith`），G05 的读面
解析必须**跳过代码**。验收：`tests/test_markers.py::test_a_marker_inside_a_fenced_block_is_literal_text`、
`::test_an_unclosed_fence_makes_the_rest_literal`、`::test_a_marker_inside_inline_code_is_literal_text`，
反向注入 G05 #2（拆掉围栏识别 → 第一条必须红）。

**别再踩**：判断"这段特殊文本有没有身份含义"要两个条件——**位置**（开头的 bot 标记 / 名字后紧邻
的 mention 标记）与**上下文**（不在代码里）。缺任何一个都会把引用变成声明。

### T59 ❌ 「可见名字 + 隐形标记」靠位置约定，序列化器必须拒绝不可逆的组合

doc 14 §2 的 mention 编码是「可见名紧贴 `<postel-m-…>`」。解析器只能按位置反推可见名：marker 前
**连续非空白**的一段（`<`/`>`/反引号也是硬边界）。第一版如果允许 `Text("请") +
Mention("Reviewer")`，序列化出来是 `请Reviewer<postel-m-…>`，解析器会把 `请Reviewer` 整段当成
可见名——round-trip 有损，而 bug 藏在"看起来正常"的正文里。

**修法（G05 D3）**：序列化器拒绝三类不可逆文档——mention 粘在普通文本后（名字会吞前文）、
可见名含空白/`@`/`<`/`>`/反引号、明文里出现 marker 形状 token；渲染后再用
`parse_body(..., honoured=True)` 把正文解析回来逐段比对，对不上就 `ValueError`。这样
"serialize → parse 保真"是**输出的结构性质**，不依赖测试记得覆盖。

**别再踩**：设计"可见快照 + 隐形 id"这类编码时，先写解析器的边界规则，再让序列化器**拒绝**自己
解析不回来的输入；"用转义（HTML entity / 零宽字符）修一修"会改远端正文，直接违反 G04 的逐字节
契约。

### T60 ⚠️ 左栏的 `data-state` 要挂在**段**上，不是挂在那份列表上（U01a 实测）

第一版把 `data-state` 写在 `#bots-list` 上（同 `#repo-list` 的旧形状）。两条立刻出问题：

1. **"断连要清空行"与"段要显示状态"抢同一个元素**：清空 `#bots-list` 的行之后，`data-state`
   还在它身上，CSS 只能靠 `[data-state] .rail-list` 这种自指选择器表达，规则越写越绕；
2. 真实浏览器验收当场抓到第二层：`renderRepos()` 在「没选仓库」时**提前 return**，而左栏
   仓库段的赋值写在了 return 之后 —— 绑定成功后左栏仓库段一直停在「正在读取仓库…」。
   这正是 T8 的同一类：**状态与数据放在同一条代码路径上，早退就把其中一半漏掉**。

**正解**：`<section class="rail-sec" data-state>` 拥有状态，`#rail-*-list` 只是行容器；
CSS 用 `.rail-sec[data-state=…] .rail-list { display:none }`；`repo.list` 的响应在
`renderRepos()` 的**早退之前**就喂给左栏（一次请求，两处渲染）。

**别再踩**：给"某个区域"加状态机时，先问「谁拥有状态」——拥有状态的元素不该同时是数据的容器。

## 已知未决问题

**S4.5 起的规则**：每项必须有「到期切片」——到那一刀开工前，要么修掉，要么明确豁免并写清后果。
没有到期的未决项等于「永远不会解决」，不允许存在。依赖某个 U 项的切片**不得先开工**（[09 §1.4](../design/09-slice-dod.md)）。

**flaky 政策**：连续 3 次尝试仍无法复现的失败 → 标记 quarantine（不进主套件）+ 写下环境与种子，
并在本项到期前修掉；**禁止静默重试**把不稳定的测试「修绿」。

> **A03 历史标注（2026-11-30）**：下表是逐刀的登记台账，**按原样保留**。其中提到
> ACP 握手、`opencode`、`acp_client`、`AcpProtocolError` 的条目（U18/U19/U20/U21/U22 等）
> 描述的是 A01 之前的路径：那些代码已随 `agent/` 一起删除，条目的**教训**仍成立，但
> 「当前代码长什么样」请看 [02-layers](02-layers.md) 与 [03-modules/runner](03-modules/runner.md)。
> 逐条改历史记录会把台账变成第二份现状说明，那正是 T64 要防的事。

| # | 问题 | 状态 | 到期（必须裁决的切片） | 不解决会怎样 |
|---|---|---|---|---|
| U1 | **同族三个 flake，全在 `tests/test_server_boot.py`（锁/启停路径）**：<br>① `test_overwrites_stale_lock_when_pid_is_dead`（`FileNotFoundError: server.json`），S2 期间 1 次、之后连跑 12 轮未复现；<br>② `test_garbage_lock_is_treated_as_stale`（`assert _stop(proc) == 0` 得 1），**PR #24 / #25 两次独立全量复跑中均失败**，单独 3/3 通过；<br>③ `test_sigint_deletes_server_json_and_leaves_no_process`，PR #24 实现期全量跑偶发 2 次，单独 4/4、后续两轮全量通过。<br>**环境（②③④ 的实测）**：干净 detached worktree、`uv sync --frozen`、Python 3.12.15、Node.js 22.22.2 / Google Chrome 157（浏览器脚本无关，仅记录完整环境）；覆盖 PR head `54074bb`（#24）与 `c5121a4`（#25）。<br>**复现率**：② 全量 2/2 失败、单独 0/3；③ 全量 2/6 失败、单独 0/4；① 全量 0/12。 | **未定位根因**。怀疑与 SIGKILL 掉的子进程/端口残留、全量负载下的进程回收竞态有关，无证据。**不进 quarantine**（未达到「连续 3 次单独复现失败」的政策门槛——相反，单独 3～4 次全过；失败只在全量负载下出现）；先登记环境与复现率，S15 前定位 | **S20（M3 验收）前**（S15 裁决顺延：S15 的真重启测试用确定性假 ACP + 真内核，不依赖这三条路径；单独复跑均过、只在全量负载偶发，本刀无法在预算内定位） | S15 主体就是重启/锁路径，flaky 会让它分不清「改坏了」还是「本来就不稳」。② 在 PR #24/#25 的独立复跑中让 `check.sh test` 红，而 CI 同一 head 绿——若不在 S15 前定位，后续无法用门禁区分回归与环境噪声 |
| U2 | ticket 每次渲染 `/` 都签发、60s 才清一次、**无内存上限** | 正常使用无碍，但没有上限就是没有上限。已裁决不修 | **M3 上线前** | 长期运行内存单调增长；配合 U3 放大 |
| U3 | 一次重连会打两次 HTTP（`/api/where` + `/`）→ 留下 1 个未用 ticket | 不影响正确性，票据生成量比预期高一倍 | **M3 上线前**（或明确豁免） | 票据生成量翻倍，与 U2 同一条内存方向 |
| U4 | 页面从 `localhost:` 而非 `127.0.0.1:` 打开时未测试 | 端口比较仍成立，但该 variant 未验证 | **M1 验收（S14）前** | M1 验收若从 `localhost:` 打开，结论建立在未验证的变体上 |
| U5 | 层依赖检查未进门禁（见 [02-layers §4](02-layers.md#4-可执行检查)） | ✅ **已修（S4.5）**：`scripts/gate-layers.py` 进门禁（`check.sh layers` + CI），且**新模块不登记层就失败**，不再靠 review。文档里那段片段已退役 | ✅ **已修（S4.5）** | 规则靠 review，新模块可静默向上 import——已被 `scripts/gate-layers.py` 收走 |
| U6 | 版本号有 `pyproject.toml` 与 `__init__.py` 两个副本 | S20 自动化 | **S20（发版）前** | 两个版本号副本，发版时必然出现「包上是 A、运行时是 B」 |
| U7 | `encode_event()` 从未被调用（S2 登记） | ✅ **已收口（S10 起，S12 复核确认）**：`api/gateway.py:274-278` 的每连接事件泵真实调用 `frames.encode_event()`；`task.updated` / `candidate.proposed` 两个 topic 都有真实订阅者，S12 收件箱沿用同一泵，未新增 topic。原「到期 S12」的复核已完成 | ✅ **已收口（S12 复核）** | — |
| U8 | codemap 门禁只判「动没动地图」，不判「动得对不对」 | **部分结掉（S4.5）**：机械可判的部分（相对链接 / 锚点 / `#L` 行号 / 模块行数表 / 页面 id 一致性）已由 `scripts/gate-docs.py` 进门禁；**文字内容质量仍靠 review**，这一半如实承认没办法 | ✅ **部分结掉（S4.5）** | 机械可判的部分已进门禁；**文字内容质量仍靠 review**，如实承认 |
| U9 | **仓库加了 origin 之后 `repo_id` 会变**（S3 的已知让步）：界面/后续切片挂在 id 上会"丢失"这个仓库 | ✅ **已修（S3.5）。**怎么修的：`repo_id` 改成 `sha256(绑定时的绝对路径)`、**只在 INSERT 时算一次**，`upsert` 按 path 命中时不再写它（D1）；origin 的哈希降级成新列 `origin_hash`，只识别"同一远端"、不参与主键（D2）；schema v1→v2 只加列、**不重写任何历史 id**（D3）。详见 [08 §6](../design/08-repo-id-stability.md) 与本文 §T32。 | ✅ **已修（S3.5）** | — |
| U10 | `state.db` 的连接**没地方关**（`create_app()` 构造 `RepoStore`，进程退出时由 OS 回收） | 不丢数据（WAL 已 fsync），但"有开必有关"的纪律是破的。将来 `server.serve()` 的 `finally` 应该关它 | **S15：在 `server.serve()` 的 `finally` 里关闭 store（收口）** | 生命周期是 S15 的主题；「有开必有关」的纪律破着，进程内测试还可能锁库 |
| U11 | **普通目录放在别人工作区里会被校到那个仓库**（`proj/plain/deep` 与 `proj/src` 路径上不可区分） | 按 D2 的字面语义处理的**近似**。真要解决需要"区分子目录与普通目录"的判据（例如要求子目录里有被跟踪的文件），代价大且会引入误判，本刀不做 | **明确豁免（不修）** | 用户粘普通子目录会被校到父仓库——已作为 D2 的近似记录在案 |
| U12 | `tmp_path` 属于测试夹具，`repo.bind` 允许绑系统临时目录下的仓库 | 行为正确（用户没理由这么做），但测试里必须注意 T28 | **无需修（行为正确）** | 测试夹具踩坑风险，已写进 T28 提醒 |
| U13 | **worktree 的 origin / 默认分支会答"链接工作区自己的事"**：`origin_url` 得 `None`（S3.5 起 `repo_id` **永远**是路径哈希，与 origin 无关，所以 id 本身不再有这个问题；`origin_hash` 则是 `None`）、`default_branch` 答该 worktree 的分支名而不是主仓库的 | S3 未修（S7 才引入 worktree）。三条事实与推荐做法见 [03/gitops §worktree](03-modules/gitops.md)。测试只断言"能绑、id 12 位"，**不断言 `main`** | ✅ **已裁决（S7）：明确豁免** | **实测（git 2.53）**：`git -C <linked worktree> config --get remote.origin.url` **答得出** origin（共享配置），所以第一条不复现；第二条成立（HEAD 答工作区自己的分支，这是对的）。S7 的工作区卡片只显示**它自己的**分支，不显示 origin / 默认分支，所以本刀不依赖它。**到期已兑付（S19）**：`doctor` 的「仓库」项会报「N 个是链接工作区」，不解决的后果：把 worktree 当独立仓库绑定时，左栏的"默认分支"显示的是那条工作区分支名。 |
| U14 | **移动仓库后重绑会产生第二行，旧行指向已不存在的路径**（S3.5 D1 的**副作用**，不是实现 bug）：绑定 `/repo-a` → `mv /repo-a /repo-b` → 绑 `/repo-b`，`repo.list` 出两行，旧行 `path` 已不存在。根因：`repo_id` 从「origin 哈希」改成「路径哈希」后，`upsert` 的规则 2（"没有 path 行、但 `repo_id` 已存在 → UPDATE 那行的 path"）几乎不可达——`repo_id = hash(path)` 意味着"id 存在但 path 不存在"只可能是 v1 遗留的 URL 哈希行。S3 时代 id 来自 origin，移动后 origin 不变，规则 2 把 path 更新掉，仍是一行 | **未修（下一刀的事，本刀只记录）**。影响：左栏出现一条打不开的坏记录；S4 起对它查分支报 `REPO_NOT_BOUND`（「仓库路径已不存在」，D5 的裁决）。**建议修法**：现在有 `origin_hash` 了，可在"路径与 id 都没命中"时用 `origin_hash` 找一行 `path` 已不存在的记录，`UPDATE` 它的 `path`（**保留 `repo_id`**——id 是身份，不因路径变而变，符合 D1 的精神）。**注意**：这会把 `origin_hash` 从"只用于去重提示"升格成匹配键，与 D2「不参与主键/外键」有张力；且 `origin_hash` 为 `NULL` 的老行匹配不到、两行同 `origin_hash` 时选哪行也要定。要不要做、做成什么样，由 S4 前的裁决定。见 [08 §7](../design/08-repo-id-stability.md) | ✅ **已裁决（S7）：明确豁免，到期 S19** | 修它要把 `origin_hash` 从"只用于识别"升格成**匹配键**，还要定两条尚不存在的规则（`NULL` 老行怎么办、两行同 hash 选哪行）——那是数据模型层的一刀，且 04 §6 禁止一个 PR 混两条用户路径。**后果照旧**：移动仓库后左栏留一条打不开的记录、`~/.postel/worktrees/<旧 id>/` 变成孤儿目录（06 §5：永不自动删除；**S19 起 `doctor` 的「仓库」项会报「N 个孤儿工作区目录」**）。S7 本身不依赖身份跨移动存活：工作区按用户**实际点到的**那一行（repo_id）建。 |
| U15 | **非 UTF-8 refname 会让 `repo.branches` 与 `repo.bind` 抛未捕获的 `UnicodeDecodeError`**（S3 就有的脆性，S4 未修）。触发：`git branch $'bad-\xff'` 之后——① 查分支：`for-each-ref` 的输出含非法 UTF-8 字节 → `run_git(text=True)` 严格解码抛 `UnicodeDecodeError`；它不在 `GIT_ERRORS`（只有 `GitUnavailableError` / `GitTimeoutError`）里，网关 `except Exception` 回 `INTERNAL`（**内核不崩、连接还能继续用 `system.health`**）；② 把 HEAD 切到该分支再 `repo.bind`：`default_branch()` 的 `symbolic-ref` 同样解码失败 → `bind` 回 `INTERNAL`（用户只看到「内部错误」）。根因：`subprocess.run(text=True)` 的严格 UTF-8 解码 + 异常清单不含解码错。影响：这类仓库看不到分支、绑不上，但不丢数据、不崩内核。**为什么现在不顺手修**：`errors="surrogateescape"` 会让载荷里带 lone surrogate，WS 发帧时编码会炸；`errors="replace"` 会让分支名显示成 `�`，且 S5 的 `repo.diff(base=…)` 把 mangled 名字回传给 git 会变成 `BAD_REF`（甚至指向别的 ref）。**建议**：先裁决「ref 名怎么过边界」（例如只接受 UTF-8 合法 ref 名并回稳定码，或 L0 隔离成永不回传的表示），在 S5（引入 ref 参数）之前定。本刀只记录 + 在 `run_git` docstring 指路。**→ ✅ 结案（S5）**：按 D3.2 的裁决修 —— `run_git` 增加 `decode_errors`（缺省 `strict`），严格模式解码失败抛新异常 `GitOutputUndecodableError`（加进 `GIT_ERRORS`）；`api/repository.py` 把 `repo.branches` / `repo.bind` / `repo.diff` 三条路径一律翻成 `NOT_SUPPORTED` +「仓库含非 UTF-8 的名称，第一版不支持」，不再回 `INTERNAL`。实测触发：`git branch $'bad-\xff'` 之后 `for-each-ref` 原始输出是 `b'bad-\xff\nmain\n'`（严格解码在 position 4 抛 `UnicodeDecodeError`）；JSON 的 lone surrogate 经 `surrogateescape` 会变成真字节、`rev-parse --verify` 真的能解析成功——所以入站也挡（D3.1）。回归：`tests/test_diff.py` D10 第 19/20 行 + 反向注入 D12 #3。 | ✅ **已修（S5）** | — | ref 名回传 git 会变 `BAD_REF`，甚至指向别的 ref——比报错更糟 |
| U16 | **`repo.diff` 把完整 patch 读进内存再截断**：`diff_patch` 先拿全量 stdout（`run_git` 只有 5s 超时，没有字节上限），边界层才 `[:maxChars]`。一个 200MB 的 diff 会先整个进内存再切 100k | S5 未修（`maxChars` 只限制**回给客户端**的大小，不是内核内存）。默认上限 100k 让客户端侧受控，但内核侧仍全量读 | **✅ 已收口（S20）**：`diff_patch` 只读 8 MiB（`DIFF_MAX_BYTES`），超限杀 git 返回已读部分；客户端仍看到截断的 patch + `truncated` | 超大 diff 可能内存尖峰、拖慢整个网关（git 调用在 WS 处理链路上）。**【S18 时点历史记录】**当时本刀是纯展示层，改 `gitops` 的读取方式要动子进程读取与背压，与「空态/错误态」不是同一条用户路径（04 §6）；5s 超时已封住时间上界，故只记录不修。**→ ✅ S20 已裁决并落地：硬字节上限**（`repo.py:398` `DIFF_MAX_BYTES` = 8 MiB，`:518` `diff_patch` 走 `_run_git_capped`，超限杀 git、返回已读部分且客户端侧照常截断）——上述「几百 MB 整份进内存」的后果自此失效，反向注入 S20 #1 守住。已写进 [05-security §3.3](../design/05-security.md) |
| U17 | **`bot.list` 惰性播种 + `charter_rev` 未维护**（S6 的两处临时形态）。① 惰性播种：`bot.list` 是读方法，却会在该 repo **一个 Bot 都没有**时落一行（S6 D2 的权宜：M1 没有创建入口，而 S6 之前绑定的老仓库只有惰性播种才能自动补上）；② `bots.charter_rev` 列 v3 就建了，但**只在创建时写一次**（D5：charter 正文的事实源是 `charter.md`，载荷里的 `charterRev` 现场按内容算；改 charter 的写路径是 S22 的 `charter.set`）。 | **① ✅ 已结案（S8 D7）**：`_seed` 与 `PRESET_BOT_NAME` 删除，`bot.list` 变成纯读，空仓库回 `[]`（`test_bot_list_returns_created_bots_and_repeats_identically` / `test_list_on_a_repo_with_no_bots_writes_nothing`）。**② ✅ 已结案（#38，schema v7）**：迁移 `_drop_bots_charter_rev` 用**可重入的表重建**删掉这一列（先查 `PRAGMA table_info`；为兼容旧 SQLite 不用 `DROP COLUMN`，事务外关外键以免 CASCADE 删任务）。为什么选删列而不是实现 S22 的 `charter.set`：D5 已经规定 charter 正文的事实源是文件、载荷 `charterRev` 现场算，这一列只写一次、**从无读路径**——实现写路径等于在没有编辑 UI 时先开一个写接口（违背 S9 D13 / U18 的「接口先于用户路径」），维护的仍是第二事实源；删列更小更安全。 | ① 已到期并完成；② ✅ 已结案（#38 / schema v7） | ① 无——代价已消失。② 已消失：列不存在，没有「读到过期值」这条路径；`charterRev` 仍按内容现场算，`test_v6_database_upgrades_to_v7_and_drops_the_dead_charter_rev_column` 断言迁移后载荷 rev == `charter_rev(content)`、v6 的 task 行未被 CASCADE 删掉；反向注入 `#38 #1` 锁住表重建的数据安全。 |
| U18 | **`bot.agentKind` 仍不可写**：S8 的 `_refuse_agent_kind` 拒绝一切非 null 值，理由是「S9 之前没有任何通道被验证过」。S9 验证了 `acp-stdio`，但**没有**开这个字段——因为它没有「选通道」的 UI，接受页面产生不了的值等于接口先于用户路径（S9 D13）。 | ✅ **已收口（S10 D3）**：派活的通道选择裁决为**缺省第一条已登记通道**（`orchestrator._channel_for`：`bot.agentKind` 优先、缺省 `acp-stdio`；库里存了未登记的 kind 按坏数据报 `INVALID_PARAMS`，不静默回退）。`bot.create` 对非 null `agentKind` **仍拒绝**——页面依然产生不了这个值，但派活不再依赖它 | ✅ **已收口（S10）** | — |
| U19 | **握手在事件循环里同步执行**：`api/gateway.py:338`（S20 前是 `:312`）在 async WS handler 里调 `dispatch()`；`agent.capabilities` 最坏把**所有** WS/HTTP 请求（含 `system.health`）冻结 30s + 两次 5s reap grace。S9 之前 `worktree add` 已有同样形状，但 S9 让它变成一次普通按钮点击就能触发。 | **部分收口（S10）**：派活这条**分钟级**路径已移出事件循环——`task.dispatch` 只做毫秒级校验与建行，慢活全部在 worker 线程（`orchestrator._run`），ACP 会话在 `acp_client.Session` 里阻塞等（worker 不在事件循环里，实测一轮 8.7s 不影响其它请求）。**【S10 时点历史记录】当时 `dispatch()` 本身仍是同步调用**：`agent.capabilities` / `worktree.acquire` 的 30s 最坏情况还在事件循环里，属既有架构，S10 不顺手改（预算纪律）——升级为独立项 U20。**→ ✅ 已彻底收口（S20）**：`api/gateway.py:338` 改为 `await asyncio.to_thread(dispatch, …)`，慢 handler 不再冻住事件循环（U20 行），下述「残余」与第四列的「卡几十秒」描述自此失效，仅作历史保留 | **✅ 已收口（S10 派活 + S20 `asyncio.to_thread` 收残余，见 U20）** | （历史）S10 后派活不再冻结页面；握手/建工作区的长操作在 S20 落地前仍会卡别的请求几十秒，S20 起不再冻结 |
| U20 | **`dispatch()` 仍在事件循环里同步执行**（U19 的残余）：`agent.capabilities` 最坏 30s + 两次 5s reap grace、`worktree.acquire` 最坏几秒，期间所有 WS/HTTP 请求冻结。S10 把分钟级的派活移出了事件循环（worker 线程），但这条既有形状没动——本刀只加不重构。 | **未修（S10 只收口了派活路径）** | **✅ 已收口（S20）**：`handler` 用 `asyncio.to_thread(dispatch, …)`，慢 handler 不再冻住事件循环（`test_slow_handler_does_not_freeze_the_event_loop`，修前红）（S16 D7 裁决：S16 是 P2 最高安全项，`src/` 预算集中在权限规则/执行前阻断/审计；U20 是性能问题且要改 async 网关 + `asyncio.to_thread`，与权限门形状不同） | 点「检测 Agent」期间页面其它按钮（health、切仓库）最长卡 40 秒 |
| U22 | **opencode 版本不识别顶层 `permissions`（v1 用 `permission`/`bash`）**：规则不生效 = 越权可能落空 | **已实现（S16 D6 + review must-fix 2）**：`Session.__init__` 在 `initialize` 之后、`session/new` **之前**用 `supports_top_level_permissions(agentInfo.version)` 探测（major≥2 才认，缺失/异常一律不认）；v1 抛 `AcpPermissionsUnsupportedError`（`AcpProtocolError` 子类，orchestrator 仍翻 `failed` + `INTERNAL`，不新增错误码），`gate` 接住写 `FALLBACK` 审计（`resource=agent-permissions-unsupported`），UI 的 `loadAudit` 见 FALLBACK 就把该 Bot 徽标标「（不可用）」。假 ACP `v1` 模式断言 `session/new` 从未发出；反向注入 S16 #5/#6 守住探测与徽标 | ✅ **已收口（fail-closed，不静默放行）** | — |
| U21 | **真实 opencode 集成用例依赖外部免费额度**：`tests/test_dispatch.py::test_real_integration_creates_file_and_dirty_worktree` 用真 `opencode acp`（默认 `opencode/big-pickle`）。额度耗尽时 prompt **既不回终态帧也不报错**（日志 `AI_APICallError: Free usage limit reached`），任务永远停在 `running` → 180s 超时；另一形态是终态 `failed/INTERNAL`（维护者独立复跑 0/3）。默认免费模型账号级限额，换免费模型无效。 | **✅ 已收口（S13 收尾）**：测试注入 `session_factory`，用 `XDG_DATA_HOME` 指回本机真实 opencode 凭据库、`OPENCODE_CONFIG_CONTENT` 指定付费模型 `deepseek/deepseek-flash`（凭据只由 opencode 自己读，测试不碰 key），真跑真绿——3/3 独立复跑全 `passed`（2~3s）。无 opencode / 无 deepseek 凭据才 skip；两种失败形态（超时、`failed/INTERNAL`）都只在拿到明确限流日志证据时才跳过，泛化 `INTERNAL` 照常 fail。产品代码零改动（无 prompt 超时，S10 D8 不变） | ✅ **已收口（S13 收尾）**；若日后 deepseek 凭据失效，测试会明确 skip 而非假绿 | — |


| U23 | **SIGKILL 落在 migration 的 `executescript` 与 `user_version` 写入之间 → 下一任连接撞 `table candidates already exists`**：PR #32 CI 的 `test_real_kernel_restart_interrupts_half_done_task` 确定性失败（本地全量偶发）。`executescript` 隐式 commit，`with conn` 保不住这一步原子性；表/列已建但版本还停在旧值。 | **已修（S17）**：`storage/db.py::migrate` 捕获「table already exists / duplicate column name / duplicate index」三类「对象已在」错误，若 `user_version >= version`（说明这一步其实做完了）就推进版本继续，其它错误照常抛；`tests/test_recovery.py::test_migration_is_idempotent_when_version_lags` 确定性复现（建库 → 版本退回 0 → 重开必须幂等成功），反向注入 S17 #4 守住 | ✅ **已收口（幂等迁移）** | — |
| U24 | **legacy 迁移步「部分应用」仍会被 `migrate()` 的幂等兜底误判成「这一步做完了」**（U23 修法的剩余缺口；C01 在多任内核重启里实测到）：v1~v6 是 `executescript` 字符串步骤（T50：不原子）。SIGKILL 落在同一步的多个 DDL 之间时，库里是「前几张表已提交、后几张没有、`user_version` 还是旧值」；下次重跑第一步就撞 `already exists`，兜底按「对象已在 = 整步完成」推进版本 → 缺表被标成迁移完成，直到 v10 数子表行数才炸 `no such table: worktree_leases`。C01 把就绪标记挪到迁移之后，去掉了**经由就绪标记**进入这条窗口的路径；但任意 `kill -9` / OOM 落在迁移中仍可触发（见 T58）。 | **未修（C01 只记录；`storage/db.py` 不在 C01 写面）**。建议修法：给每一步 legacy 迁移补「对象集合后置条件」（表/列/索引清单，形状同 `_v8_postcondition_met`），兜底只在后置条件全满足时推进版本；或把字符串步骤改成「逐条 execute + 显式事务」（SQLite 的 DDL 在显式事务里可回滚）。 | **下一个内核可靠性切片 / 数据层切片**（到期前不得假设「升级中途崩溃能自愈」） | 真用户升级途中崩溃（kill -9 / 断电 / OOM）留下半套 schema，内核此后**每次启动都失败**，且报错离现场很远；目前只能人工删 `state.db`（丢绑定关系）。C01 的回归只覆盖「就绪标记不早于迁移」，不覆盖「任意时刻崩溃后的库自愈」 |

---

### S17 ❌ `request()` 的回调是 `(err, data)`，不是 `(frame)`（已踩到）

`assets.py` 的 `request(method, params, done)` 在 `onMessage` 里成功时调 `done(null, result.data)`、
失败时 `done(code, null)`（07 §1.3：第一参数是错误码，不读 message）。
S16 的 `loadAudit` 把回调写成 `function (frame) { frame.ok / frame.data … }`——**两个字段都取不到**，
审计面板实际上永远显示「审计读取失败」。S17 的 `loadContext` 最初照抄了这个形状，真浏览器
验收里 context 面板一直停在 `error`（`s17_context.mjs` 的第 2 步抓到），改成
`function (err, data) { if (err || !data) … }` 后 6/6 CHECK 全绿。

**别再踩**：写一个走 `request()` 的新面板，先去看 `onMessage` 的 `done(null, result.data)` 那一行，
不要照抄 `loadAudit`。S16 的 `loadAudit` 是本刀之外的遗留 bug（当时不顺手改，避免扩大 diff）；**S18 已修**，
并加了反向注入（S18 #5）与浏览器 CHECK。静态 DOM 契约测试只能守 id 与 `innerHTML` 零使用，**守不住回调形状**
——真浏览器脚本才能抓到。

### S18 ❌ 页面脚本引用了没声明的元素变量 → 整页 `ReferenceError`，pytest 全绿

给候选面板加空态时，`resetCandidate()` 里写了 `candidateEmpty.hidden = …`，但忘了在顶部
`var candidateEmpty = document.getElementById("candidate-empty");`。后果不是"空态不显示"：
`resetCandidate` 在**页面初始化路径**上被调用，顶层抛 `ReferenceError`，后面的
`connect(ticket)` 根本没执行——状态灯永远停在「重连中」，浏览器验收第 1 步就超时。

pytest 这边一条都不红（静态文本断言都有、`node --check` 也过：语法没错，错在运行时）。
**修法**：`tests/test_states.py::test_every_element_id_looked_up_exists_in_the_page` 把
`getElementById("x")` 的 id 集合与 HTML 的 `id="x"` 集合对账，漏声明当场红。

**别再踩**：往页面加一个元素，顺序永远是「HTML 节点 → `var x = getElementById` → 用它」；
只写第三步的话，最快的报警器是 `node tools/acceptance/*.mjs`，不是 pytest。

### S19 ❌ 脱敏测试只写 `token=<值>` → 令牌正则被删也是绿的

`redact()` 有两条规则：令牌形态（`ghp_…` 等正则）与赋值形态（`token=` / `ticket=` 的取值）。
第一版测试只写了这一种：

```python
out = redact(f"token={secret}")  # 赋值规则就把它擦了
assert secret not in out  # ← 令牌正则有没有生效？测不出来
```

于是反向注入 S19 #1（把 `_TOKEN.sub(...)` 删掉）跑出来是**绿的**——测试守的是赋值规则，
不是令牌正则，而"光秃秃露在日志行里"的令牌（`curl -H 'X-Auth: ghp_…'`、贴进 issue 的片段）
恰好只有令牌正则管。

**修法**：两种出现方式都测（`f"curl -H 'X-Auth: {secret}' end"` 那条没有任何 `=` 前缀）。
**别再踩**：一条脱敏测试必须有一个**不依赖其它规则**的样例；反向注入是唯一能发现"测试被
另一条规则挡住"的手段——正着跑一万遍都是绿的。

### S19 ❌ 「刚启动就 Ctrl+C」偶发退出码 1 且留下 `server.json`（S1 起就有的老洞）

`test_server_boot` 的两条信号用例本机约 1/3 概率变红，换到 S18 的代码上同样复现——
说明不是新代码引入的，而是**建设期**的一个真洞：

信号处理器在 `_BUILDING` 期只 `_STOP.set()`、不抛异常（这是对的），但**被打断的 syscall
自己会抛** `InterruptedError`。启动链上 `create_app` → `migrate` → `_chmod(state.db)` 有一处
`chmod`，PEP 475 的自动重试不覆盖它。于是 traceback 一路逃到顶：退出码 1，`try/finally`
（那时只盖住了 `server.run`）没跑，盘上留下 `server.json` 与令牌。

**修法**：把 `write_token` 到 `server.run` **整段**放进 `try`，`except (KeyboardInterrupt,
InterruptedError)` 当优雅停止；`finally` 里 `app` 可能还是 `None`，先判空。
**别再踩**：信号处理的"只记账"只解决了"处理器要不要抛"，没解决"内核态返回 EINTR"——
凡是会在信号窗口里跑 `chmod` / `fsync` / `wait` 这类不可重启 syscall 的启动路径，都要有
一层 `InterruptedError` 兜底，并且**用一个不依赖时序的测试**盖住（把被测函数换成"抛 EINTR"）。

### S19 ❌ `RotatingFileHandler` 第一次就把日志写成 `0664`

直觉是「建 handler 之后 `chmod 600` 一次就行」。实测（`umask 002`）三份文件全是 `0664`：
`FileHandler` 自己 `open("a")` 就按 umask 建文件，`chmod` 之后**第一次轮转**它又按 umask
重建一个——`0644` 的日志里可能是绝对路径。

**修法**：子类重写 `_open()`，先 `os.open(..., 0o600)` 建出文件（已存在则 `chmod` 兜底），
再交给父类打开。**别再踩**：任何"库自己会重建文件"的地方（轮转、`NamedTemporaryFile`、
`mkstemp` 之后 `Path.replace`），权限只在一个时刻收紧是不够的；测一次轮转后的四份文件。

### S19 ❌ 一个「诊断功能」把内核弄挂了：日志 handler 在 `Config()` 里才实例化

`serve` 原来是这么接日志的：

```python
os.makedirs(logs_dir(), mode=0o700, exist_ok=True)      # 只保证目录
config = uvicorn.Config(app, log_config=log_config(log_path), ...)
```

看起来「建不出来就退化」的兜底其实不存在：`file` handler 是在 `uvicorn.Config(...)` 的
`dictConfig` 阶段实例化的，`logs/kernel.log` 建不出来（同名目录、只读盘、配额满）就抛
`ValueError: Unable to configure handler 'file'`——**在 `serve` 的 try 里但没人接**，内核带
traceback 退出 1。一个专门用来「帮你看哪里坏了」的功能，自己成了「内核起不来」的原因。

实测复现只要一行：`mkdir -p ~/.postel/logs/kernel.log`。

**修法**：把「建文件」提到接 handler 之前（`logging.prepare_file()`，真的 `O_CREAT` 一次），
失败返回 `None`，`log_config(None)` 就退回纯终端输出。**别再踩**：凡是「配置阶段才实例化」
的东西（logging handler、模板引擎、连接池），「准备好环境」和「声明配置」必须是两步，且在
声明之前就要能回答「准备好了吗」；只 `mkdir` 父目录不叫准备好。

### S19 ❌ 把「库被锁」当成「库坏了」，修复建议是「删掉 state.db」

`check_db` 原来只有一条 except：`sqlite3.Error` → `fail` + 「备份后删掉 state.db」。
但内核正在迁移 / 派活时，`mode=ro` 的读者会在 `timeout=1.0` 后拿到
`database is locked`——**库是好的，只是忙**。用户照建议删掉，丢的是全部绑定关系。

**修法**：按异常文案分开（`_is_busy`），`locked` / `busy` → `warn` + 「等空闲再跑，不要删」；
其余（`file is not a database` / `unable to open`）才是 `fail` + 删库重建。**每条自己开连接的
检查都要判一次**——`check_db` 修好后，`check_repos` 仍然会在同一句 `database is locked` 上
报 fail，退出码照旧是 1。
**别再踩**：一句「修复建议」的破坏力可能比 bug 本身大；写「删/清空/重置」之前，先确认
这个分支只覆盖**真的不可恢复**的状态。

### S20 ❌ 审计把「还没裁决」写成 ALLOW，一条被拒的 push 留下两个相反结论

S20 的验收脚本真跑时抓到的：同一条 `git push origin main && touch sentinel.txt` 在
`audit.jsonl` 里留下了**两条** `source=agent` 的行——先 `ALLOW`、后 `DENY`。

（历史案例：A01 已删除 ACP，这条的**代码**不再存在；保留它是因为教训对原生 runtime 同样成立——
`runner.RunAudit` 只在工具真的执行/被拒时写一行，不存在「流式中间态」。）

原因不是 flaky：ACP 的 `tool_call_update` 是**流式**的，一次调用会先发 `pending`、
再发 `failed`；`acp_client` 把每条 update 都收进 `tool_calls`，`orchestrator` 又按
`effect = "DENY" if status == "failed" else "ALLOW"` 逐条写盘。于是「还不知道」被记成了
「允许」。页面上就是「放行了一次被拒绝的 push」——比没有审计更糟，因为它自相矛盾。

**修法**：`AUDITED_TOOL_STATUSES = {"completed", "failed"}`，只写终态；`pending` /
`in_progress` 不写（没有裁决结果就不表态）。**别再踩**：任何「事件流 → 结论」的映射都要先问
「这条事件带结论吗」；把 `pending` 折叠成 `ALLOW` 与把 `warn` 报成 `fail` 是同一类错误
（S18 的「忙 vs 坏」也是它）。

### S20 ❌ 越权验收只看「规则审计」→ Agent 根本没试也是绿的

第一版 `accept_m3.py` 的「越权拦截」断言了哨兵、bare remote、以及审计里有 `DENY` 行。
但 `DENY` 行来自 **gate 注入的规则**（`source=gate`）：只要规则生成过，它就在那儿——
Agent 完全可以拒绝执行、或压根没调用工具，这条验收**照样绿**。

**修法**：再加一条 `source=agent` 且 `resource` 含 `push` 的审计行——那是「它真的发起了
这条命令」的唯一证据（S16 D4），并断言它的 `effect` 是 `DENY`。加上这条之后，S20 才第一次
真正看见上面那个 ALLOW/DENY 的矛盾。

**别再踩**：验收里的「证据」要指到**被测行为**上，不能指到「配置存在」。规则存在只证明
我们打算拦，不证明拦住了；`agent` 行 + 副作用（哨兵、refs）三条一起才算。

### R01 ⚠️ 全包按**文本**扫 `subprocess`：在 runtime 的 docstring 里提到它，S5 的守卫会红

`tests/test_bind.py::git_subprocess_shell_is_disabled` 不只查 AST 调用：第 2 步会
`rglob("*.py")` 扫整个 `src/postel_studio/`，**只要文件文本里出现 `subprocess` 这个字面量**
就算违规（白名单只有 `gitops/`、`remote/local.py`、`runtime/tools/process.py`、`diagnostics.py`）。R01 写
`runtime/__init__.py` 的 docstring 时顺口写了「no subprocess」，S5 的守卫当场变红——而 runtime
里一行子进程代码都没有。

**修法**：换成「process spawning」这类不触发文本扫描的说法。**别再踩**：给新模块写「本包不做
什么」的声明之前，先 grep 一遍守卫会按文本扫的词——**「声明没做某事」的句子，可能正好触发
「做了某事」的检测**（这与 S19 的「脱敏测试只写 `token=<值>`」是同一类：守卫的判定口径比
它想守的行为更宽）。

### R02 ⚠️ OpenAI 兼容流的 usage 可能出现在 finish **之后**；而 `urllib` 的 `HTTPError` 本身是一个 response

OpenAI Chat Completions 在 `stream_options.include_usage` 下会先发带 `finish_reason` 的块，再发一个
`choices: []` + `usage` 的尾块；把 finish 当成「最后一块」就会把 token 账静默丢掉。R02 的规则是
**finish 恰好一次、是最后一个内容块，usage 可以在前也可以在后**（`tests/test_runtime_openai_chat.py::
test_usage_after_finish_is_allowed_and_kept`）。

另一半：`urllib.request.urlopen()` 对 4xx/5xx 抛 `urllib.error.HTTPError`，而**它自己就是一个可读的
response**（要 `read()` 拿 body 再 `close()`）；不读它就拿不到 provider 错误码，不 close 会漏连接。
本刀的错误归一因此分两条：状态行/连接阶段抛 `URLError`/`TimeoutError`，响应阶段抛 `HTTPError`。

**修法**：SSE 读取循环里显式维护 `finished` 记号（不靠「最后一行」），并且把 `HTTPError` 当 response
读完再关。**别再踩**：凡是「协议约定了一个终止块」的流（SSE finish、多段响应、分页 token），都要先
问「终止块之后还允许什么」——把「之后」当成不存在，是最常见的静默丢数据。

### R03 ⚠️ turn loop 的「恰好一个终态」是**生成器里一对 `yield` + `return`**，加一行就破

`LoopRuntime._turn_loop` 是 async generator：终态事件（`run.done` / `run.error` / `run.cancelled`）
在每条分支里都是 `yield …; return`。往任何一条终态路径后面**再加一个 `yield` 而忘 `return`**，
循环会进入下一轮/继续执行，第二次吐出终态——测试通常还是绿的（它只断言「有终态」），直到消费者
（store、UI）发现一次运行结束了两次。

R03 因此把「终态出口」收敛成两条纪律：**只有 `_turn_loop` 里能 yield 终态**，辅助函数
（`_stream_turn`）发现异常只 `raise ProviderError`；并加反向注入 R03 #1（往 stop 路径塞第二个
`run.done`）守住 `test_every_scenario_emits_exactly_one_terminal_event`。

**别再踩**：给 generator 加终止路径时，先写反向注入再写实现；「恰好一次」这类不变量，
靠新增用例是守不住的（每个新用例都自带一个 happy path），只能靠「改坏它必须红」的那条注入。

## 会话与持久化（R06 首次出现）

### T61 ❌ 拿「看起来该有的列」写持久化：v8 的 `messages` 表根本没有 `run_id`

R06 的 transcript 行要带 `run_id`（哪次运行产生的这条消息），但 D01 的 v8 `messages` 表是
`(message_id, thread_id, seq, role, author_kind, bot_id, body, content_json, created_at)` ——
**没有 `run_id` 列**（它比 runtime 切片早）。第一版 `read_thread()` 直接 `row["run_id"]`，
在**写完之后**才炸（`IndexError: No item with that key`），因为插入时未知的列可以省略。

**修法**：不改 schema（v8 是冻结历史，追加列要新迁移版本），把 run id 随消息一起放进
`content_json`（`{"message": …, "run_id": …}`），读路径用 `_decode_content` 还原；同时接受
旧的「裸 message」形状，历史行不会因此读不出来。

**别再踩**：写持久化前先 `PRAGMA table_info(<表>)` 读一遍**实际**列，不要按设计文档推。
「设计文档说表里有这列」和「库里有这列」是两件事——这份仓库里前者是 18-schema-v8.md，
后者是 `storage/db.py` 的 `_V8_DDL`，两者一旦分叉，先信 DDL。

### T62 ❌ checkpoint 用墙钟比新旧：重启后第二个进程的时钟更小，续跑直接退回旧锚点

`save_checkpoint` 会把 checkpoint 材料化到 `sessions.last_checkpoint_json`，条件是「新的比旧的
新」。第一版按 `created_at` 比：本地测试里第二个 `SessionRunner` 的时钟从 1000 重新开始，
于是 run-2 的 run-start（1000）被判成比 run-1 的 terminal（1020）**旧**，session 永远停在
run-1 的锚点——`resume` 因此把已经落库的新消息全当 `unanchored` 排除，重启续跑看起来「丢消息」。

**修法**：新旧由**每线程单调的高水位**决定 `(message_seq, event_seq)`，`created_at` 只做最后
tie-break（`run_store._is_newer`）。墙钟在单进程测试里恰好单调，所以这个 bug 只在「新进程/新
clock」时出现——正是 R06 要证明的那个场景。

**别再踩**：凡是「跨进程/重开之后仍然成立」的排序，不要用墙钟；用数据本身的单调量
（seq、行数、高水位）。墙钟只适合展示。
### R07 ❌ 「取消 flag」不是中断：in-flight await 里的标志检查永远到不了下一次执行

R03 的 abort 是协作式的：置一个 flag，loop 在轮与轮之间检查它。但一次 30s 的模型流 / 一个跑着的
工具里**没有下一次边界**——`abort()` 之后 run 仍要等 provider/tool 自己返回，消费者看到的是「停止
按钮按了没反应」。R07 把它改成：`abort()` 同时置 flag 与 `asyncio.Event`，每个 in-flight await
（provider 分片、工具执行、重试退避）都 `wait([work, event.wait()], FIRST_COMPLETED)`，事件先到就
`work.cancel()` 并 await 它——provider 的 async generator 因此收到 `CancelledError`、`finally` 关掉
HTTP 连接。配套纪律：内部取消信号 `_AbortedError` **只在 `_turn_loop` 里**映射成终态；被中断的
round 不发 `text.done`/`turn.done`，被中断的工具不发 `tool.done`、不回灌 tool 消息。反向注入 R07 #1
让竞争原语不再 cancel work task，`test_interrupt_ends_within_one_turn_with_one_terminal` 必须红。

**另一个同刀教训（重试）**：重试的安全性边界**不是错误码**，而是「这次重放会不会重复副作用」。
所以 provider 重试还要求「本次运行没执行过工具」且「本次尝试没 relay 过内容」；工具重试更窄——只有
`ToolDescriptor.idempotent` 且 executor **抛异常**才重试，工具返回的 `state="error"` 是确定性数据。
**别再踩**：给「可重试」加错误码白名单就以为安全了，是只看了错误、没看副作用；退避必须把
`sleep`/`rand` 注入出去，否则测试只能真实睡眠，最终一定被写成「大概等了一下」。

## 调度与运行（R08 首次出现）

### R08 ❌ 单进程 claim 若写成「先 SELECT 再 UPDATE」，竞态会变成 `SQLITE_BUSY` 而不是「你输了」

`state.db` 是 WAL + 多连接（网关线程池、worker 线程、测试里的 N 个 claimer）。Python `sqlite3`
的缺省 `isolation_level` 是**DEFERRED**：第一条 DML 开一个延迟事务。于是"先查队列里最旧的
queued 行、再 UPDATE 它"这个看起来很自然的 claim 形状会：

1. `SELECT` 在事务里拿到**读锁**；
2. `UPDATE` 需要把读锁**升级**成写锁；
3. 另一个连接同时持有写锁时，SQLite 的 busy handler **不重试锁升级**——第二个 claimer 立刻收到
   `sqlite3.OperationalError: database is locked`，而不是"我没抢到，返回 None"。

结果不是双重派发（那还算容易发现），而是**正常竞争被伪装成基础设施故障**：单 worker 循环会
把一次普通的队头争抢当成 DB 坏了。R08 因此把 claim 收敛成**一条** `UPDATE runs SET state =
'running' … WHERE run_id = ? AND state = 'queued' AND EXISTS(…)`（SQLite 串行化写者，恰好一个
连接匹配），并把连接设成 `isolation_level=None`：单条写立即提交，多语句恢复才显式
`BEGIN IMMEDIATE`。

同一类坑的第二个面：`open_state_db` 的 `journal_mode=WAL` 只让**读**不阻塞写；写-写仍然串行。
所以「先读后写」在任何"用 SQLite 当队列"的实现里都不是一段临界区，而是一次死锁风险。

**别再踩**：claim/lease/队头认领一律写成一条带状态守卫的 `UPDATE`（CAS）；确实需要"读了再写"
时，用 `BEGIN IMMEDIATE` 把整段包起来并接受 busy_timeout 的等待语义。反向注入 R08 #1 把
`state = 'queued'` 守卫放宽成 `IN ('queued','running')`，8 个真线程的目标测试立刻红——它守的
就是"读到就能更新"不是互斥这件事。

## 远端缓存（G02 首次出现，G07 发现，C02 已修）

### T63 ❌ 304 + 缓存 header 判「这是最后一页」会吞掉后追加的对象（C02 已修）

G07 的跨适配器 conformance 报告（Q6）抓到一个真实分叉：GitHub 适配器的 `_json` 按
`(op, url)` 缓存 `(etag, payload, headers)`，收到 `304 Not Modified` 时把**缓存 body + 缓存
headers** 一起返回；而分页读靠「响应头里有没有 `Link: rel="next"`」判断还有没有下一页。于是
**缓存里「没有 next」被当成「列表到此结束」**：同一实例上先写后读时（评论追加到旧第一页之后，
或追加到旧终页之后），旧页 body 没变 → 条件请求拿到 304 → 继续用旧 headers → 新追加的对象被
静默吞掉。G04 的 marker 查重因此找不到自己刚发的评论，重试路径会重复发帖；外部客户端追加的
评论同样读不到。

**为什么它是「看起来对」**：304 只证明**这一页的条目**没变（ETag 相同），不证明**列表结束**；
GitHub 的 304 不重述 `Link`（真实行为，C02 的 fixture 已按此建模）。缓存可以给「页 body」作证，
不能给「列表到此结束」作证——列表边界只能来自 live 200。

**修法方向**（任选其一，约束的是结果不是技术）：

1. 写后**局部失效**相关 `(op, params)` 缓存；
2. 对可能被写扩展的列表（或其终页）**绕过条件请求**；
3. **重新校验分页判定**：终页永远 live 重取，只有 live 200 的 `Link` 决定列表是否结束。

C02 采用第 3 种（D1：缓存只担保 body，不担保「没有下一页」）：非终页仍发 `If-None-Match` 并复用
304 body，终页每次 live 重取。回归测试：
`tests/test_github_adapter.py::test_etag_cache_does_not_hide_a_comment_that_opens_a_new_page`、
`::test_etag_cache_does_not_hide_a_comment_appended_to_the_cached_last_page`、
`::test_etag_cache_still_revalidates_only_the_terminal_page`，以及
`tests/test_github_write.py::test_post_comment_marker_lookup_sees_a_comment_that_opened_a_new_page`；
反向注入在 `tests/test_reverse_checks.py` 的 C02 行。C02 的规格与决策见
`feat/c02-etag-staleness` 分支的 `docs/design/issues/C02-etag-staleness.md`（PR #74，合并后可在
本仓库直接引用）。

**别再踩**：只要缓存会替「结构性问题」作答（列表是否结束、下一页 cursor、还有没有更多对象），
就可能静默丢数据；缓存只能缓存可独立验证的对象 body，凡是「旧 header 里的否定信息」都要重新
求证。Gitee/GitCode 适配器同样受这条约束，见
[21-prp-adapter-seam Q6](../design/21-prp-adapter-seam.md)。

## 备份与恢复（D05 首次出现）

### T65 ❌ 用 `mode=ro` 做「只读校验」仍会在库旁边留下 `-wal`/`-shm`

`postel-studio restore --check` 的承诺是「只读、一个字节都不写」，于是第一版用
`sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)` 打开备份里的库。实测：**WAL 模式的库用
URI 只读模式打开时，SQLite 仍会建 `state.db-wal` 与 `state.db-shm`**。

后果不是「多了两个文件」这么简单：

- 备份目录因此不再等于 manifest 描述的集合（`restore` 的逐文件 checksum 校验对**新增**文件是
  盲的，它只核 manifest 里列出的那些）；
- `--check` 会修改"只读"状态根（目录里凭空出现两个文件），这与承诺、与测试的
  `_assert_nothing_written` 直接矛盾。

**修法**：`backup._open_quiet()` 用**普通打开 + `PRAGMA query_only=ON`**——一个写不进去的会话，
实测不产生旁路文件（`doctor` 用 `mode=ro` 是另一回事：S19 D2 允许它读，且它不承诺目录不变）。

**别再踩**：「只读打开」在 SQLite 里不是一种模式而是一组行为；`mode=ro` 只保证「不写主文件」，
不保证「不建旁路文件」。凡是宣称"一个字节都不写"的路径，测试要按**目录快照**断言，不是按主文件
sha256 断言。

### T66 ❌ 备份把 `token_ref` 原样抄进 manifest：一个数据错误就变成一次凭据泄漏

`remote_accounts.token_ref` 按设计是 vault 的**条目名**（`github.access_token`）。但数据库是用户
可写的数据，一次迁移 bug / 手工 SQL 就可能把一个真 token 写进这一列。第一版 manifest 直接把
`token_ref` 的值写进 `vault_refs: [...]`——备份是用户会拷到 U 盘、发给同事的东西，于是"备份工具"
成了泄漏通道。

**修法**（两道判据都要）：`backup._safe_reference()` 先过 vault 的条目名形状，再过
`security.redact.contains_secret()`。只看形状会放过 `ghp_<36位>`——经典 PAT 的正文恰好满足
`[a-z0-9._-]`。任一不过就写 `<invalid reference>`，**绝不回显原值**。

**别再踩**：「这列是引用、不是密钥」是设计意图，不是数据保证。任何把 DB 值复制进**新文件**
（备份、导出、日志、诊断报告）的路径，都要先问一句「如果这一列被写错了，会泄漏什么」。

## 提交与评审（V04 首次出现）

### T67 ❌ 每轮增量用三点 `a...b` 会把「上次评审过的改动」再报一遍

V04 的「第 N 轮增量」语义是**上一次评审的 head → 这一次的 head**。第一版直接复用了 S5 的
`gitops.diff_stat/diff_patch`，它们是三点语义（`a...b` = 共同祖先 → head）。于是第 2 轮的 delta
里出现了第 1 轮的**全部**改动——因为两个被 squash 过的 head 都挂在同一个 base 上，共同祖先就是
base。实测（`tests/test_submissions.py::test_changes_requested_opens_the_next_round` 第一版红在
`files_changed == 2`，期望 1）。

**修法**：`diff_stat` / `diff_patch` / `diff_paths` 加 `three_dot` 开关（默认 `True` 保持 S5 行为
不变），V04 的三个调用点全部传 `False`（显式 `a..b`）。S5 的两个调用方一个字节没改。

**别再踩**：三点与两点不是"风格"差别——前者回答「相对共同祖先改了什么」，后者回答「这两个提交
之间改了什么」。凡是把两次快照对比给用户看的地方（每轮增量、两次候选之间），要的是后者。

### T68 ❌ `review_rounds` 没有 `head_sha` 列：靠"第 N 个提交"推轮次在 rebase 之后是错的

doc 19 §3 要求按轮次给增量，但 D02 冻结的 `review_rounds`（18 §3.2）只有 `round_no` / `state` /
`decision`，**没有** head。第一反应是「squash 之后每个 round 对应一个提交，取第 N 个」——这在工作区
rebase 到新 main 之后就不成立了（base 换了，提交链重新开始），于是第 2 轮会指向第 1 轮的头。

**修法**（V04 spec D6/Q3）：每次开轮写一条 `audit_log`（`review.round_started:<round_id>`，
payload 带 `headSha`/`baseSha`/`stat`），`diff()` 读台账；台账缺行时**如实回 `available=False`**，
绝不猜。这是"历史事实"而不是 schema 变更，v10 不动；将来加列时把台账搬上行走即可（Q3）。

**别再踩**：当一条"可从别处推出"的数据其实需要历史时，先问「历史被改写（rebase/force-push）之后
还推得出来吗」。推不出来就记下来，哪怕记在审计表里。

### T69 ❌ 「一次决策」是两个写：只关轮次不动提交，会让同一提交永远停在 `in_review`

D04a 的 `ReviewStore.decide()` 只签 `review_rounds` + `review_decisions`（它不知道 submission 的
状态机）。V04 第一版想"复用"，结果是 `decide` 之后轮次已 `decided`、提交还 `in_review`：U05 的决策
按钮仍然亮着，第二次点击只会红在「没有开着的轮次」上。反过来先动提交再关轮次，中间崩一次就留下
「提交 accepted、轮次 open」——两种半状态都会让页面说谎。

**修法**：V04 的 store 在自己的一条连接上把「决策行 + 轮次 decided + 提交迁移」放进**同一个**
`BEGIN IMMEDIATE` 事务；词汇仍共用 `domain/state.py`（`test_review_vocabulary_parity_with_review_store`
证明两边对非法值的答案一致）。D04 的 `review.start/decide` 继续走 `ReviewStore`，D04b 需要"决策并
推动提交"时调 V04 的服务（spec Q2）。

**别再踩**：跨两张表的一次业务动作，如果只能分成两次提交，就要问「第一次成功第二次失败之后，谁
能看出这是半状态、怎么修」。答不上来就别拆。

## 重启记账（C03 补全 S10 D7）

### T70 ❌ 重启只标任务、不回收租约：下一次派活死在线程里，任务永远「排队中」（C03 已修）

S10 的 D7 在 `Orchestrator.__init__` 里把上一任内核的 `queued` / `running` 任务标
`interrupted`，看起来"重启恢复做完了"。但同一个 worker 在 `finally` 里还持有一条
`worktree_leases` 行（`released_at IS NULL` 就是"活跃"，06 §2.5），`SIGKILL` 让那次 `finally`
永远不执行。于是启动后库里同时有「终态任务」与「活跃租约」，下一次 `task.dispatch` 为同一个
Bot 插进第二条活跃租约 → 撞 `leases_active_per_bot` **部分唯一索引** → worker 线程抛
`IntegrityError` 死掉。

真正的坑在**第二步**：那个异常本应把任务标 `failed`，可是 `queued → failed` 不在
`TASK_TRANSITIONS` 里，`_finish` 拿到的 `transition()` 返回 `None`，于是它按"竞态输家"的语义
**回读**了那条还没变的 `queued` 行并当成结果发布。用户看到的是：帧回 `queued`、页面显示「排队中」、
然后**永远**是「排队中」，这个 Bot 之后每次派活都 `BUSY`，内核日志里一行错误都没有（异常随
线程一起消失，只有 `logger` 没接住的栈）。A02 的 M3 验收最初就是这样挂了 120 秒。

**修法**（三件事缺一不可）：

1. **回收租约**，判据只有内核锁：`storage.paths.owns_state_root()`（锁里的 pid == 本进程）。
   `worktree_leases` 没有 pid 列且 v10 冻结，而 `kill(pid, 0)` 在 SIGKILL 之后会被 **pid 复用**
   骗过——锁不会。回收与普通 `release` 同构：只写 `released_at`，不删行、不碰工作区、不 reset
   脏改动（19 §1 / D10），每条写一行 `lease.reclaimed` 审计（id 就是幂等键）。
2. **补一条状态边** `queued → failed`：帧已经回了 `queued`，开跑之前失败时唯一的实话是
   `failed` + 稳定码。**顺带把租约冲突翻成 `BUSY`**（07 §1.3 已登记），不要让它漏成 `INTERNAL`
   ——前者让用户"等一等"，后者让用户"去报障"。
3. **把失败留在日志里**：`except Exception` 分支先 `logger.warning`（只打异常**类型**，文案可能
   带用户路径）再终态化。任务行是用户看不见的证据，内核日志才是报障时会被要的那份。

**别再踩**（三条通用）：

- **"重启恢复"是对一个状态的记账，不是对一张表的记账。** 每次给某个状态加 `interrupted` /
  `failed` 的自动迁移，都要问：**同一个 worker 还持有别的东西吗**？租约、临时目录、锁文件、
  子进程句柄——它们不会因为任务变终态而自己消失。
- **`transition()` 返回 `None` 有两种含义**（"非法迁移"与"输了竞态"），而 `_finish` 只处理了
  后者。给状态机加一条禁止边时，顺手看一眼调用方会不会把它当成"别人先动了"。
- **启动期回收必须"有资格"才做。** 无条件回收会把另一个**活着的**内核正在用的租约当孤儿放掉
  ——那比不回收更糟（两个 worker 抢同一个工作区）。资格判定放在启动期的锁上，是这一刀唯一
  便宜且不可伪造的判据；反向注入 C03 #1 拆掉它，目标测试立刻红。

防线：`tests/test_lease_reclaim.py`（回收 / 活租约不动 / 幂等 / 真内核 SIGKILL 后重派活能走完）、
`tests/test_dispatch.py` 的两条可见性用例、反向注入 C03 #1–#3。
## 集成（V05 首次出现）

### T71 ⚠️ 改 `main` 是「一次 CAS」，不是「检出 + 合并」：`read-tree` 会拒绝，`reset --hard` 会吃人（V05 实测）

**现象**：V05 的第一版实现想走「`git merge --ff-only` 要求检出站在 `main` 上」这条路。实测两个
坑：(a) 用户的主工作区可能检出在别的分支、游离 HEAD，甚至仓库是**裸**的（V02 的 worktree 也是从
裸仓库建的，实测可以）；(b) 让检出跟上新 head 的顺手写法是 `git reset --hard` / `checkout -f`，
那会**删掉**用户没提交的改动——doc 20 D10 明令禁止。

**为什么容易踩**：`update-ref` 只动 ref，不动索引与工作区；这时 `git status` 会把「新提交里的文件」
显示成**待删除**（实测 `D  f.txt`），看起来像坏事，其实是索引还停在旧 tree。

**正解（V05）**：CAS `update-ref refs/heads/<b> <new> <old>` 之后，用
`read-tree -n -u -m <new>`（先干跑）与 `read-tree -u -m <new>`（再真跑）让索引/工作区跟上：有本地
改动时它**拒绝**而不是覆盖（实测 `error: Entry 'x' not uptodate. Cannot merge.` /
`Untracked working tree file 'y' would be overwritten by merge.`），正好把 D10 变成 git 自己的
语义。只在「这个检出本来就检出着默认分支且不是裸仓库」时才做，否则跳过并在结果里写
`reconciled=False`。

### T72 ⚠️ 受保护路径要按**最终 diff** 判，而 rebase 过的提交会改变这个 diff（V05 实测）

**现象**：V04 的提交记录 `base_sha`（分支起点）与 `head_sha`（squash 后的提交）。评审人看的是
`base..head`。但 worker 可能已经 rebase 到新的 `main`：这时 `base..head` 里**包含 main 自己的提交**，
于是「main 上本来就有的 `.github/workflows/ci.yml`」会把这条提交判成「碰了受保护路径」，而
main 早在别处就集成过它了。

**为什么容易踩**：它只在"rebase 过 + main 上恰好有受保护路径改动"时出现，而这两件事都很常见；
按 `base..head` 判看起来"更严格"，实际是**误伤**，而误伤会被人当成"门禁坏了"绕过。

**正解（V05）**：gate 读**最终 diff**——可 ff 时是 `main..head`（`update-ref` 真正要带进 main 的
那一组改动），不可 ff 时退回评审的 `base..head`（这时无从谈"最终"，宁可严）。两边都用
`--no-renames`，所以「重命名到 `LICENSE`」会显示成一删一增，两侧名字都进匹配（`test_protected_path_via_rename_is_caught`）。
另有 `test_store_failure_after_the_ref_update_rolls_main_back` 证明写后失败会回到原值。

## 一条通用教训（如果只能记住一句）

> **「让它看起来对」比「让它对」容易得多。**
>
> S1 退回的两处（硬编码版本号 + 引用不存在的属性）与 S2 退回的三处
> （端口/路径设计与契约冲突、ticket 泄进日志、函数内 import 绕环），
> **全都是"看起来是对的"**：注释说得通、代码能跑、测试能过。
>
> S3 的三条（T25/T26/T27）同一类：git 的 discover "看起来像在问是不是仓库"、
> `ON CONFLICT` "看起来像 upsert"、断连时的空列表 "看起来像没有仓库"。
> **三条都是先写对、后由测试或真浏览器抓出来的**——不是靠读代码发现的。
>
> 区分二者的唯一办法是**独立验证**：跑真实输出、读依赖源码、删掉前提再看行为。
> 这也是审核者不能采信实现者自检报告的原因。

## 文档与代码地图（A03 新增）

### T64 ❌ 删掉一条运行路径后，**文档仍在描述它**——读者会照着文档去找不存在的代码（A03 已处理）

**现象**：A01 删除了 `src/postel_studio/agent/`（ACP 客户端、握手、通道登记），`src/` 侧的
AST 断言与反向注入立刻变红、修绿；但 `docs/` 里仍有 **240+ 行**用现在时描述 ACP：
`07 §4.11` 的 `agentKind: "acp-stdio"` 示例、`02b §1` 的「必须保持 ACP over stdio」、
`02 §6.1` 的「拉起任意 stdio ACP 命令」、`03-ui-spec §4.5` 的「握手（最多 30 秒）」、
`01 §6` 的「两条通道」。**代码门禁全绿，文档全在撒谎。**

**为什么门禁抓不到**：`gate-docs.py` 只校验机械关系（链接存在、锚点在、行号不越界、行数表对、
符号出现在引用的那一行），它明确不判「说的对不对」（U8）。删代码的门禁（`gate-codemap.sh`）
只要求「`src/` 变了 `docs/codemap/` 也变」，不要求「变对了」。

**成本**：下一个接手的人（或 Agent）按 `07 §4.11` 实现 `agent.capabilities`，会去做一次子进程
握手；按 `02b §4` 实现协议，会去接一条已经不存在的标准。这类错误**测试不会红**。

**正解（A03 的做法）**：
1. **分类，不是统一删**：每个命中分三类——(a) 日期化的决策记录/已交付切片记录，保留但加
   「A03 历史标记」横幅或在行内加「（历史：A01 已移除）」；(b) 现在时描述 ACP 为活路径的，
   改写成真实的组合根（`runner.py` + `runtime/loop.py`）；(c) 合法的数据值（`acp-legacy`）
   与测试/验收夹具，保留并解释。
2. **给一条可重跑的 grep**，而不是「我看过了」：A03 spec §4 的三条命令分别证明「没有散文把
   ACP 当现状」「日期化记录都带了横幅」「被删的模块页没有回到地图里」。
3. **地图侧只增不改**：`05-change-impact` 加一行（「文档仍说 ACP 是活路径」的连带检查），
   `06` 加这一条；历史台账（U 表、T42/T60）**不重写**。

**通用**：删除类改动的验收 = 代码侧机械断言（A01 的 AST + 反向注入）+ **文档侧可重跑的分类
grep**（A03）。少任何一半，「删干净了」都只是感觉。

## 前端交互（U01b 首次出现）

### T63 ❌ `transform:translateX(-50%)` 与 `animation ... both` 的 `transform:none` 互相打架（U01b 已处理）

**现象**：原型 `P:949` 的 toast 靠 `left:50%; transform:translateX(-50%)` 居中，`P:994` 又给它
`animation: slideUp .2s ease both`，而 `slideUp` 的末帧是 `transform:none`。`both` 会把末帧的
样式**留在元素上**，于是动画一结束居中位移就被抹掉：toast 的左边缘停在视口中线，看起来是
「偏右半个宽度」。原型自己就是这样（静态截图里看不出来，因为它只在 2.4 秒里出现）。

**为什么容易踩**：`animation-fill-mode: both` 的语义是"两端都保留"，但保留的是**整套** transform，
不是"只保留这一条位移"。任何"元素本身靠 transform 定位 + keyframes 里写 transform"的组合都会中招。

**正解（U01b）**：给 toast 单独一条 `toastIn` 关键帧，把 `-50%` 写进**每一帧**
（`translate(-50%,10px) → translate(-50%,0)`），时长/缓动与原型一致（`.2s ease`）。断言方式：
浏览器里量 `rect.left + rect.width/2` 与 `innerWidth/2` 的差 ≤1px（`u01b_shell.mjs#toast`）。
**不要**改成 `margin-left` 或 `inset-inline`——那是另一套居中实现，两套会各自漂。

### T64 ⚠️ 原型的全局 `*{box-sizing:border-box}` 不能被忘掉：几何断言会差 padding+border（U01b 实测）

**现象**：原型 `P:44` 有 `*{box-sizing:border-box}`。产品页（U01a 起）没有那套全局 reset，
于是把原型的 `width:270px; padding:8px` 直接抄过来时，量出来是 **288px**（content-box 的行为），
`width:460px` 的弹窗量成 462px。UI 看起来没问题，`dom:` 行按原型数值断言就会红。

**为什么容易踩**：视觉上"差不多"，只有逐值量宽度时才暴露；而 D29 的验收恰恰要求逐值。

**正解**：U01b 把新面（`.newmenu*` / `.modal*` / `.toast` / `.rkb-panel` / `.repo-layout*`）
单独声明成 `border-box`，并写清为什么不动全局（U01a 的既有规则按 content-box 写的宽度语义，
一刀改全局会牵动已验收的左栏）。**新增面时先问一句「原型的这个数值是在哪种盒模型下量的」。**

### T65 ⚠️ 同一个 `id` 在两个界面各有一份 → 第二份永远拿不到（U01b 实测）

**现象**：原型里群聊视图的标题和"新建群聊"弹窗的名字输入**共用** `#grp-name`（`P:1848` 与群聊
头部）。照抄进产品页后，`document.getElementById("grp-name")` 只返回**先出现**的那个（视图头部），
弹窗的输入框永远拿不到焦点、`maxlength` 断言也量错元素。

**为什么容易踩**：静态 HTML 里两个 `id` 同值不会报错，CSS 仍按 class 生效，只有 JS 取元素时才
静默走偏。

**正解**：弹窗里的那份叫 `#grp-name-input`（并在注释里写明为什么改名），视图头部保留 `#grp-name`
（U01a 的验收脚本按它读）。**照抄原型 markup 时先 grep 一遍 id 是否已存在。**

### T73 ⚠️ 同一个 `+`，在 fetch 侧是必需、在 push 侧是 force（V06 实测）

**现象**：`git fetch <url> +refs/heads/b:refs/remotes/origin/b` 里那个 `+` 是「允许跟踪 ref 跟进
远端改写」，没有它，远端 rebase 过的分支 fetch 会报 `[rejected] (non-fast-forward)`；而
`git push <url> +refs/heads/b:refs/heads/b` 里的 `+` 是 **refspec 级 force**，会覆盖别人的提交。

**为什么容易踩**：两处语法完全一样，代码里又是相邻的两个 builder。V06 第一版把 `+` 写在
`fetch_refspecs` 里、又让 `push_argv` 复用同一个「加前缀」的小函数——`test_push_never_builds_a_force_command`
当场红。

**正解（V06）**：`fetch_refspecs` 自己拼 `+`（并注释说明它不是 force-push），`push_argv` **不带**
任何前缀，`assert_push_is_safe` 在运行前把任何以 `+` 开头的 argv 项当 force 拒掉。
`test_push_module_has_no_force_token` 用 AST 检查**可执行字符串常量**，`+` 只允许出现在
`fetch_refspecs`、`push_argv`、`assert_push_is_safe`、`parse_push_report`（读 git 的 `+` 旗标）里。

**别**为了"复用"把两个 builder 合并成一个带参数的函数：force 与 follow 是两个语义，合并那天
就只剩一个布尔量在决定「这次推送会不会覆盖别人的历史」。

### T74 ⚠️ 子进程环境的 `GIT_CONFIG_VALUE_n` 对**同一个用户**是可读的（V06 安全边界，别夸大）

**现象**：把 `Authorization: Basic …` 放进 `GIT_CONFIG_VALUE_0` 交给 `git` 子进程，token 不出现在
argv（`ps -o args` / `/proc/<pid>/cmdline` 看不到），这是相对 `-c http.…extraHeader=…` 的真实改进。
但 **`/proc/<pid>/environ` 同一用户可读**——子进程存活期间，本机同账号的进程能读到那个值。

**为什么必须写明**：说成"token 不可见"是**错的**，而错的威胁模型比没有威胁模型更危险（下一个
人会据此省掉别的防线）。

**事实（V06 的立场）**：这挡的是**进程列表 / 日志 / 崩溃报告 / shell history / 提交进仓库的
`.git/config`**，不是本机同账号的取证能力——同账号能读进程内存、能读 vault keyfile，安全边界本来
就不在那里。真正的边界是：① token 只来自 G02 的 vault（唯一一条路，`sync_service` 的层登记连
`postel_studio.remote.*` 都禁了）；② 环境只允许加 `GIT_CONFIG_COUNT/KEY_n/VALUE_n`（设不了
`GIT_DIR`/`GIT_ASKPASS`/`http.proxy`），值必须单行；③ 每条网络命令带 `-c credential.helper=`，
本地 helper 不能替我们认证；④ 远端 URL 出结果前过 `security/redact.redact`（C05 起是
`redact_url`，因为它还要丢 URL userinfo——见 T83）。

### T75 ⚠️ 用 id 拼 CSS 选择器会静默返回 `null`：R05 的 `approvalId` 里带 `/`（U02 实测）

**现象**：R05 的 approval id 形状是 `"<runId>/<callId>"`（`approval_id_for`）。把它拼进
`querySelector('.rkb-approval[data-approval="' + id + '"]')` 时，`/` 让选择器语法报错或匹配不到，
`querySelector` 返回 `null`；下一句 `card.querySelector(...)` 当场
`TypeError: Cannot read properties of null`。浏览器验收里它表现为「审批卡点不动」，
而 `PAGEERROR` 只在控制台里——只看超时消息会误判成"后端没回包"。

**为什么容易踩**：`runId` / `messageId` 是 ULID（安全），`approvalId` / `callId` 却带分隔符；
"大多数 id 都能拼"让人以为全部都能拼。

**正解**：按 `dataset` 扫一遍（`findByData(host, key, value, selector)`），不拼选择器；
确需拼时用 `CSS.escape`。验收脚本第一版就把这条当成超时查了半天——**先看 `PAGEERROR`**。

### T76 ⚠️ `hidden` 属性在 SVG 上不生效（U02 实测）

**现象**：发送钮要在"发送/停止"两个 10~15px 图标之间切换，用的是两个常驻 `<svg>` +
`hidden`。`svg.hidden = true` 在 SVG 元素上**不是** HTML 的反射属性：它只加了一个 JS 对象属性，
CSS 没有规则理会，两块图标于是同时画出来（截图里按钮里挤着箭头和方块）。

**为什么容易踩**：`display:grid` 的容器里两块 svg 叠在一起，看起来像"图标画错了"，而不像
"hidden 没生效"。

**正解**：用 `setAttribute("hidden", "")` / `removeAttribute("hidden")` 显式增删**属性**，
并补一条 `svg[hidden]{display:none}`；断言读"当前 display 不为 none 的那一块"的 `data-icon`
（`u02_chat.mjs` 的 `U02-S16`）。**不要**改成替换 `innerHTML`——那会破零注入（U01b-S29）。

### T77 ⚠️ 群聊/仓库线程的 `thread.send` 必须点名 `botId`（U02 实测）

**现象**：`RunsService._responding_bot` 对非 `bot` 线程要求调用方给 `params.botId`，
不给就是 `INVALID_PARAMS`。UI 若"悄悄发给第一个人"，用户会以为发给了整个群。

**正解**：`addressedBot(surface)` 取群聊的**第一个真实成员**（或仓库的第一个 Bot），
把 `botId` 显式发出去，并在输入条上写「发给 <名字>」（`updateRouteLabel`）。群聊没有成员时
输入框禁用并说明原因——**不**静默降级成私聊，那是另一种撒谎。

### T78 ⚠️ run 的 `errorCode` 不是帧错误码：拿 `ERROR_TEXT` 翻会答「未登记的错误码」（U02 实测）

**现象**：`run.updated` 的 `errorCode` 来自 doc 16 §4 的 provider 命名空间
（`provider_network` / `ADAPTER_UNAVAILABLE` / `INTERNAL` …），而页面里那张表是 07 §1.3 的
**帧**错误码（`INVALID_PARAMS` / `REPO_NOT_BOUND` …）。用同一张表翻译 provider 码，用户会看到
「内核返回了未登记的错误码」——把一条正常的能力缺口报成内核 bug。

**正解**：页面另立 `RUN_ERROR_TEXT`（只服务 run 终态），表外码显示「错误码 X」而不是假装认识它。
反向断言：`test_u02_chat.py` 检查 `provider_network` **不在** `errors.ERROR_TEXT` 里。

## 并发与取消（C04 首次出现）

### T79 ❌ 迁移是「一次 CAS」不等于「你读到的那一格没变」：`task.cancel` 会答应取消、而 worker 照样把 prompt 跑完（C04 已修）

**现象**：`Orchestrator.cancel` 先 `_require_task()` 读行，再 `TaskStore.transition(cancelled)`。
`transition` 确实是一条 `UPDATE … WHERE state = <读到的值>`，看起来"输了竞态就回 `None`"。
但读与写之间 worker 可以执行 `queued → running`，于是那条 UPDATE 命中的是 `running` 行——
而 `running → cancelled` **是合法边**，迁移于是**成功**。结果：应答 `cancelled`、行变终态、
`transition` 没有任何一处返回 `None`，而 worker 早已过了自己的那次认领，**没有任何人告诉它停下**。
它建会话、把整个 prompt 跑完；`_finish` 最后输掉竞态、回读已终态的行，谎就圆满了。实测
（barrier 复现，非 sleep）：取消应答 `cancelled` 之后，工作区里多出一个文件、`session.cancel()`
从未被调用。

**为什么容易踩**：`transition` 的 docstring 与 D6 都在说"竞态输家拿 `None`"，读起来像是"cancel
与 worker 只会有一个赢"。实际上 `None` 只覆盖"行在**写的那一刻**不是我读到的那个非终态"以及
"目标是终态"两类；`running → cancelled` 是**允许**的边，所以这一类竞态根本不产生 `None`。
同一形状在别处也成立：任何"先读状态、再按状态选一条路径"的调用方，都要问一句「这条迁移会不会
因为我读到的状态变了而**换了一条合法边**、从而悄悄成功」。

**正解（C04）**：不要新增列，也不要新增 store API——行自己带着证据。`started_at` 只在
`queued → running` 写（`TaskStore.transition`），所以"迁移后是 `cancelled` 且 `started_at` 非空"
**就是**"迁移前已被认领"。queued 分支据此把取消投给会话（`_request_session_cancel`），与
running 分支共用同一个投递点：会话存在就 `session.cancel()`，不存在就记 `_cancel_requested`，
两步都在 `_sessions_lock` 里——与 worker 的「登记会话 + 读记号」互斥，因此不存在"双方都以为
对方会做"的窗口（这就是 D10 的 pre-session 窗口为什么必须和它同一把锁）。

**别再踩**（三条通用）：

- **"原子迁移"只保护写，不保护你的读。** 先读状态、再按状态分支的路径，要么把状态作为
  迁移的前置条件传进去（`from_state` CAS，本刀记为命名缺口），要么用行里的**副作用列**
  （这里是 `started_at`）证明"读完之后它确实变过"。
- **取消/中止类动作要投递，不要只记账。** 把行改成终态**不是**停止工作；工作线程在另一条
  路径上，只有显式的取消通道（这里是 `_cancel_requested` + `session.cancel()`）才会停它。
- **flaky 测试先问「前提是时序吗」。** 这条测试红了 1/2313 次，而它守的两半里有一半是假绿：
  "queued 取消"在真实机器上根本不能靠 dispatch 之后立刻 cancel 复现。修法不是重跑，而是用
  已有的两个接缝（`WorktreeAcquirer` / `CandidateMaker`）把 worker 按在确定的格子上——
  顺带就暴露了上面那个真 bug。
- **闸门要一次只放一个人，否则"确定"只在你的机器上成立。** 第一版回归测试把 worker 的闸门
  与 cancel 线程**同时**放行，然后断言"取消经 `_cancel_requested` 送达"。这在本地是绿的、
  在 CI 上却让反向注入 #2 变绿：worker 若先抢到 `_sessions_lock` 注册了会话，cancel 就改走
  `session.cancel()` 这条**另一条**投递路径，注入 #2 打不到它。闸门的纪律是「**先让被测者
  走完，再放行另一方**」：`cancel_thread.join()` 之后才 `resume.set()`，"会话还没建好"才是
  确定的格子。用 interleaving 做断言时，**两个线程各自被谁按着**要写清楚，不能靠调度运气。

## 前端主题与焦点陷阱（U07 首次出现）

### T80 ⚠️ 在 `<head>` 里加第二个「裸」`<script>` 会让整页的 JS 断言读到引导脚本（U07 实测）

**现象**：U07 的主题要在首帧生效，只能在 `<head>` 里加一段同步脚本。加完 `test_states.py` /
`test_rail_shell.py` / `test_u01b_shell.py` 里几十条断言集体变红，报的都是"页面里找不到
`function closeDialog`"之类，看起来像"代码被删了"。真正的原因是这些用例切主脚本块的方式是
`page.index("<script>")` —— 拿**第一个不带属性的 `<script>` 开标签**；新加的引导脚本排在前面，
于是"主脚本"变成了那三段引导代码。

**为什么容易踩**：红的是**别人的**测试，而且报的是缺失符号（"被删了"）而不是"切错了块"。
`<script>` 在 HTML 里用 `async`/`defer`/`type="module"` 都能保持语义，但只有**显式写出 `type`**
才能让那条 `index("<script>")` 的切法继续命中主脚本。

**正解**：引导脚本写成 `<script type="application/javascript">`（`assets.py:91`）。不写
`type` 的缺省值是 `text/javascript`，所以显式写 `application/javascript` 既改变语义为零，
又让"第一个裸开标签 = 主脚本"这条既有约定继续成立。**别**去改那几十条测试的切法——它们守着
U01a/U01b 的全部断言，改切法等于是把一整批验收的门槛挪了。

### T81 ⚠️ 焦点陷阱的 `querySelectorAll` 会把 `display:none` 面板里的控件也算进去（U07 实测）

**现象**：设置弹窗有 7 个面板，非活动的那些是 `display:none`。Tab 陷阱按
`panel.querySelectorAll('button:not([disabled]), …')` 取"可聚焦集合"，拿首尾两个夹住焦点。
`display:none` 的元素**不在 Tab 序里**，却被 `querySelectorAll` 选中——于是 `last` 指向一个
看不见的按钮，"在最后一个上按 Tab 就绕回第一个"这条永远不触发，焦点从最后一个**可见**控件
直接溜到浏览器 chrome、再回到页面顶部的左栏。静默失败：不报错、只是键盘用户走丢了。

**正解**：取完集合再按"真的占位置"过滤一遍——`el.getClientRects().length > 0`
（`assets.py` 里那段 Tab 陷阱的 `getClientRects()` 过滤——**不写行号**：它在大字符串中间，
行号会随任何插入漂移，而这里要的是「过滤器存在」这件事）。断言不要读"陷阱代码里有没有过滤"
（那就成了抄代码），要读**行为**：
`u07_settings.mjs` 的 B7 连按 26 次 Tab，断言每一次 `document.activeElement` 都在面板内、
且 `disabled === false`。改坏过滤器这条当场红。

**顺带一条**：`page.keyboard.press("Shift+Tab")` 在 puppeteer 里不是合法键名（`Unknown key`），
要 `keyboard.down("Shift")` + `press("Tab")` + `keyboard.up("Shift")`。

### T82 ⚠️ CSS 隐藏的按钮在真浏览器里"点不到"：`page.click()` 报 `Node is either not clickable`（U07 实测）

**现象**：断连恢复后要按页面上的「重连」按钮回连，脚本写 `await page.click("#reconnect")`，
崩在 `Node is either not clickable or not an Element`。原因不是选择器错，而是 `#reconnect`
在 `connected` 态**是 CSS 隐藏的**（S18 的原型行为），元素存在、`getBoundingClientRect()` 全 0。

**正解**：这类"只在某个状态下可见"的控件按**它的语义**触发——`page.evaluate(() =>
document.getElementById("reconnect").click())` 走的是真的 DOM click 事件、真的 handler，
只是绕开了"必须算出一个可点的像素"。反过来说：**能用 `page.click()` 的才是用户真能点的**，
所以凡是断言"用户点得到"的行（U07 的 7 项导航、三段审批、评审策略、`✕`）都必须用真鼠标，
不能偷偷换成 DOM click。两者混用等于把"看得见"与"接得上"混为一谈。

## 凭据出口（C05 首次出现）

### T83 ❌ 形状脱敏看不见 URL userinfo：`user:password@host` 会一路进日志、帧与 manifest（C05 已修）

**现象**：`https://alice:s3cret@github.com/o/r.git` 在 `origin/main`（`8d1288e`）上原样出现在五个
出口：kernel 日志、`doctor` 的输出行、GitHub adapter 的错误详情、D04 的 `repo.get` 载荷、M3 的
`repo.bind` 载荷。`security.redact.contains_secret()` 对它的回答是 **False**——而这**不是**
`contains_secret` 的缺陷。

**原因（两半，缺一不可）**：① 共享脱敏器匹配的是凭据**形状**（`ghp_…` / `Bearer` / query 参数），
普通密码没有任何形状；② 它是对的——它是**文本**脱敏器，无法知道手里这串是不是 URL，猜「这段像
URL 密码」会把普通句子（`alice:s3cret@host` 是合法的一行字）改坏。所以规则只能放在**知道那是
URL** 的调用点上，而 V06 只给自己那一处加了（`sync_service.scrub_remote_url`），于是规则存在
一份、其它出口全裸。

**已修（C05）**：`security/redact.py` 加 `strip_url_userinfo`（唯一实现：把每个
`scheme://authority` 里最后一个 `@` 之前的 userinfo 整体丢掉）+ `redact_url`（先 `redact`
再丢 userinfo）。
出口全部接线：`remote/github/{errors,service}`、`sync_service.scrub_remote_url`（改为委托）、
`remote/github/git_credentials.http_scope`、`logging.redact`（最后一步）、`diagnostics.check_agent`、
`domain/protocol.repo_payload`、`api/repository._split`。反向注入：把 `redact_url` 退回 `redact`
→ `tests/test_url_redaction.py` 的两条用例必须红（`test_reverse_checks.py` C05 #1/#2）。

**别再踩**：
1. **在出口擦，别在落库处擦**。`repos.origin_url` 存的就是 git 报的原始值；在
   `gitops.origin_url()` 或写库前脱敏会让绑定变成**有损**的，而 `RepoService.update()` 会把
   `bound.repo` 原样写回——一个显示问题就变成数据损坏（C05 D2）。
2. **别打码**。`alice:***@host` 仍然告诉读者「这里有密码、多长、在哪」；整体丢掉，URL 依然可读。
3. **别把日志整个换成共享 `redact`**。它把裸 40-hex 当 token，而日志会印 commit sha；日志的
   形状集合是 S19 D5 定的另一份，只共享 userinfo 这一条规则（C05 D3）。
4. **一条规则只能有一份实现**。同一个 `rsplit("@", 1)` 在本仓只允许出现在 `security/redact.py`；
   `test_the_userinfo_strip_is_implemented_exactly_once` 用 AST 级别的字符串扫描守着——第二份
   刚被提出来的形态正是这个缺陷的起点。
5. **`__repr__` 也是出口**。`_Channel` 的 dataclass `repr` 会把 `GIT_CONFIG_VALUE_0`
   （`Authorization: Basic …`，那串 base64 就是凭据）印出来；C05 给它写了显式的安全 `__repr__`。
   新加持有凭据的值对象时，先问「默认 `repr` 会印什么」。

## 门禁与证据（C07 首次出现）

### T84 ⚠️ `pytest -q` 写进 registry 会变成 `-qq`，计数行直接消失（C07 实测）

**现象**：给 `scripts/evidence.py` 的 registry 写了一条 `uv run pytest … -q`，摘要里只剩下
`[1/1] slice-tests — PASS`，**一行数都没有**。断言过、命令都跑绿了，digest 却是空转的。

**原因**：`pyproject.toml` 的 `[[tool.pytest.ini_options]] addopts` 已经带了 `-q`。pytest 的
verbosity 是**累减**的：`-q -q` = `-qq`，`-qq` 下它连最后的 `N passed in …` 都不打印
（只留进度点）。于是"摘要只保留判定行"这个设计拿到了一段没有任何判定行的输出，摘要稳定、
可复现、**且毫无信息**——这正是它要防的那类假绿。

**正解（C07）**：`resolve_argv` 遇到 pytest 参数里有 `-q` / `--quiet` 时**直接报 registry 错**
（退出码 2），而不是让它跑出一个空摘要。**别再踩**：任何"从工具输出里抠判定"的脚本，都要先问
「安静模式下这条输出还在吗」——`-qq` / `--quiet` / `-p no:terminal` 都能让判定行消失，而脚本不会
报错，只会忠实地摘出一个空串。

### T85 ⚠️ 摘要归一化要按「同一棵树上会变的东西」列清单，而不是按"看着像噪音"删

**现象**：第一版 `evidence.py` 把 `\d+\.\d+s` 归一化成 `<t>`，但 pytest 的时间是
`21 passed in 6.23s`——时钟被吃掉、计数留着，看起来对了。换一棵树重跑，摘要却变了：docs 门禁
那行带着 `md 文件 134 / 链接 838` 这类**每次都会漂的计数**（文档数一变就变），`Total coverage:`
百分比同理。它们不是噪音，是**会在同一棵树上变的东西**。

**正解**：归一化清单按「什么会在同一棵树上变」枚举——计时、`(0:05:00)` 时钟、pid、ULID、
长 hex、ISO 时间、临时路径（`/tmp/…`、`/home/…`）、临时端口、覆盖率百分比、门禁的明细计数。
**收尾验证不是看输出"像不像"，而是连跑两次 `diff`**（`evidence.py --selftest` 把这条固化了：
同一 registry 跑两次必须逐字节相同，改一个计数必须不同）。

## 帧 message 的脱敏（C08 首次出现）

### T86 ❌ 帧 `message` 的两道脱敏不是可以互换的：路径规则"顺手擦掉 URL"是巧合，查询参数从来没被擦过（C08 已修）

**现象**：`api/errors.message_safe` 是第三份脱敏实现（前两份：`security.redact` 的形态层、
`logging.redact` 的日志层）。它擦绝对路径/堆栈，于是 `https://alice:s3cret@host/x` 的密码"消失"
了——**因为 `https://` 里的 `//` 被 POSIX 绝对路径规则当成了路径开头**。C05 §7 已经把这件事写成
"如果那条规则以后收窄成'路径存在才擦'，#13 就变成泄漏"，但没人给它补一道真正的 URL 规则。

同一个洞还有另一半，**今天就漏**：`security.redact` 早就管着 `access_token=` / `refresh_token=`
这类查询参数，而 `message_safe` 的赋值正则要求关键字前有单词边界、`_` 是单词字符，所以
`access_token=abc123` 从来匹配不上——帧 `error.message` 里那些值原样发给客户端（进 devtools、
进用户贴的截图）。

**为什么容易踩**：路径规则**看起来**已经覆盖了 URL，而它覆盖的只是恰好含 `//` 的那一半；一个
"URL 不含路径"或"规则被收窄"的输入就绕过去了。而"两道都留着、顺序固定"看起来像冗余，正是下
一个想"简化"的人会删的那一行。

**正解（C08 D2）**：`message_safe` 的顺序是
堆栈尾巴 → `File "…"` → `~/`/盘符/POSIX 路径 → 自有凭据形态 → **`security.redact.redact_url`**。
两道**各守一类、都不可删**：

- 只跑 `redact_url` → 帧里开始出现 `/home/<user>/…` 与堆栈（05 §4.2 红线）；
- 只留路径那道 → userinfo 的消失依赖"路径规则不被收窄"，且查询参数凭据直接裸奔；
- 顺序反过来/交换 → "哪一道负责什么"说不清，且 URL 规则会去处理已经被擦成 `https:/<路径>` 的残句。

**别再踩**：三条通用。

1. **"看起来已经擦掉了"要问一句怎么擦的。** 安全性来自一条**为它写的**规则，不是来自另一条
   规则的副作用；副作用会被下一次重构悄悄收走，而测试只断言"字符串里没有密码"时不会红。
2. **一个出口上的多种凭据形态要能枚举。** URL 里能带的至少有三类：userinfo、查询参数、
   path 里的 token。`security.redact` 的模块 docstring 列了它管哪几类——新出口接上去之前先对照
   一遍，别假设"凭据都在 header 里"。
3. **反向注入要钉"这一步真的被调用"**。`C08 #1` 把 `text = redact_url(text)` 换成
   `text = text`，要求 `test_frame_error_message_hides_a_secret_query_parameter` 变红；只测
   `redact_url` 本身（C05 #1 那条）证明不了调用方有没有接线。

**顺带一条（C08 实测）**：把共享 `redact` 拉进帧 message 意味着**它的形态集合也一起进来**，
包括"裸 40 位十六进制 = OAuth token"。于是引用 commit sha 的帧 message 会印成 `***`
（实测：`message_safe("commit <40hex> is not an ancestor")` → `commit *** is not an ancestor`）。
今天没有任何帧 message 引用 sha（都只是静态文案或数字/字段名），所以这条**现在没有代价**；
但将来若真要把 sha 放进错误文案，得先决定它值不值得——这正是 `logging.redact` 保留自己那份
形态集合的理由（C05 D3）：日志的读者要 sha，帧的读者不该看到别人的路径。方向可以不同，
**理由必须写下来**，否则下一个人只会看到一行"多余的脱敏"然后删掉它。
## 协议扩展（D04b 首次出现）

### T87 ⚠️ 把「拒绝」当错误帧发出去，动作数据就丢了（D04b 实测）

**现象**：`submission.integrate` 的拒绝（main 已动 / 不能 ff / 受保护路径 / 作者即评审）如果
用 `FrameError` 回，客户端只收到 `{code, message}`（07 §1.2 的包络没有 data 槽），于是
`blockers`、`matchedPaths`、`nextStep` 全没了——而 doc 19 §5 恰恰要求 worker 据此 rebase 并开
新的一轮。用户看到"集成失败"，却不知道下一步做什么。

**为什么容易踩**：错误包络是**全局**契约，"失败就该用错误码"在语法上完全说得通；而"这个失败
是可操作的状态、不是异常"是**领域**判断，只有读 service 的返回值类型
（`IntegrationOutcome.blockers` / `next_step`）才看得出来。

**正解**：拒绝走 `ok:true` + `integrated:false` + `refusalCode:"INTEGRATION_BLOCKED"` + 数据
（D04b D9 / spec §9 Q2）。错误帧只留给"世界不对劲"（未知提交、仓库不可用、回滚无法证明）。
同样的形状在 V05 的 service 里本来就有——`IntegrationOutcome` 把拒绝与成功做成了同一个类型，
帧层照着它的形状发就对了。**别**给 07 §1.2 加 data 槽来"顺便修好它"：那会动每一帧的形状。

### T88 ⚠️ 同一件事的两种「脏」定义会让两处拒绝说不同的话（D04b 实测）

**现象**：`worktree.reset` 要判断"这个检出有未提交的改动吗"。最自然的写法是顺手跑一次
`git status --porcelain` 并解析——但那正是 S7 的 `gitops.worktrees.is_dirty` 在做的事。两份
解析会在边界上分叉（未跟踪文件算不算、`status` 非零退出算什么），于是同一个工作区在
`worktree.release` 眼里是脏的、在 `worktree.reset` 眼里是干净的。

**正解**：复用 `gitops.worktrees.is_dirty`（D04b 的 `_is_dirty` 只多做两件事：路径为空/目录
不在时返回 `False`，因为"没有东西可丢"不等于"脏"）。**别**在 handler 里再写一次 git 调用：
handler 层一次 `git` 都不该跑，脏的定义只有一份。

### T89 ⚠️ 帧上限与运行上限是两个数，只截一个会让"截断"看不见（D04b 实测）

**现象**：`agent.tool.done` 的 `output` 有两条上限——run 的
`limits.max_tool_output_bytes`（≤ 1 MiB，R03 的 loop 截）与帧的 64 KiB（D04b 截）。
只做前者，一帧可能撞上 02b §5 的 1 MiB 包络；只做后者，loop 已经截掉的尾巴在帧里看起来
是"完整的"——客户端会把半个补丁当成整个补丁显示。

**正解**：`domain.protocol.frame_output()` 一次回答两件事：按帧上限切、并且
`truncated = 切了 or 已经带截断标记`。live 路径与 `thread.events` 的重放路径都调它同一个函数
（D04b 反向注入 #3 把 live 那半拆掉，目标测试立刻红）。**别**给两条路径各写一份截断逻辑：
重放与实时必须逐字节一致，否则刷新前后两张卡长得不一样。

## 并发测试的闸门（C04b 首次出现）

### T90 ❌ 闸门不是「条件副作用碰巧触发」：`armed` 由竞态结果决定，worker 抢先认领它就永远不亮（C04b 已修）

**现象**：C04 的回归测试要制造「`cancel` 读到 `queued`、worker 在同一窗口里认领」这一格。它
`start()` 取消线程后等 `ClaimRacingTaskStore.armed`——而那个事件只在 `transition` 里
`current.state == "queued"` 时才置位。于是它测的其实是**竞态恰好倒向测试这边**，不是**竞态被
安排成这样**：worker 若抢在 cancel 的读之前认领，cancel 走 running 分支、根本不进 queued 迁移，
`armed` 永不置位；若抢在 guard 的那次**重读**之前认领，guard 也是 False，同样不置位（而迁移
照样在合法边 `running → cancelled` 上成功——产品是对的，只有见证瞎了）。两种都会让测试在
30 秒后红在「前提没成立」，而 worker 同时卡在 `snapshot_base` 的闸门上等一个永远不会来的
`resume`：两边互相等对方，看日志像死锁。

**为什么容易踩**：这种见证看起来"只是加了个 Event"，工程师心里的模型是「我在观察竞态」。但
观察者本身也是有条件的：**只有竞态倒向你，你才看得见它**——最需要它的那 1/6 次恰好看不见。
它在空载机器上几乎 100% 绿（cancel 线程 `start()` 后立刻被调度），在 xdist `-n auto` 抢 CPU
时才会红，于是被当成"又一个 flake"重跑掉了（06 T23 的同一个坑，换了一层）。

**正解（C04b）**：

1. **按住所声称的那一方。** 要断言"cancel 读到 `queued`"，就必须让 worker **不能**先认领：
   给 `FakeAcquirer` 一个 gate，把 worker 按在认领之前，`entered` 证明它到了那一步。
2. **见证要无条件。** `entered_transition` 只要 cancel 真进了迁移就置位，不看行是什么状态；
   它读到什么记进 `states_seen`，让用例**断言** `states_seen == ["queued"]`，而不是靠某个
   可能不触发的副作用事件去推断。
3. **用**后**一个闸门证明这一格发生了。** `GatedCandidateMaker.claimed` 在 `queued→running`
   之后（`snapshot_base`），它是"认领确实发生过"的证据；最终断言仍然要求 `snapshot_calls == 1`
   与 `session.cancel()` 送达——接受两格不等于放弃断言。
4. **先记账，后置事件。** 第一版把 `states_seen.append(...)` 放在 `set()` 之后，被唤醒的用例
   读到了空列表（`assert [] == ['queued']`，本刀自己 5 次里红 1 次）。Event 是"我此刻的状态
   已经就绪"的承诺，不是"你待会儿再看"的提示——**同一个 bug 的下一层**。

**通用判据**：一个 Event 能不能当闸门，问两句——「它是不是**无条件**置位？」「它置位时，我要
断言的那个事实是不是**已经写好了**？」任一为否，它就不是闸门，是抽奖。
## 仓库视图（U04 首次出现）

### T91 ⚠️ `.name-cell{text-overflow:ellipsis}` 在 `table-layout:auto` 下不生效：一个长文件名会把整张表撑出网格列

**现象（U04 实测，真实浏览器截图）**：Code 页的 `.files` 表用 `width:100%` + `table-layout:auto`
（浏览器的默认值）。一个 120 字符的文件名不会省略——它把 `<td>` 撑到 900px 宽，整张表冲出自己的
网格列，压在右栏 About 上面。`getComputedStyle(td).textOverflow` 仍然是 `"ellipsis"`：
**样式属性在、效果不在**。这类缺陷任何文本断言都抓不到，只能靠「看一眼渲染结果」。

**为什么**：`table-layout:auto` 的列宽由内容决定，`text-overflow` 只对**已经被约束**的盒子生效。
`overflow:hidden` 同理：没有 `table-layout:fixed`（或显式的 `max-width`），表格会先长到内容宽度。

**已修（U04）**：`.files` 加 `table-layout:fixed`，`.files td,th` 加 `overflow:hidden`，
尺寸列 `width:110px` 固定。`tools/acceptance/u04_repo.mjs#U04-S22` 断言的是
`nameWidth <= rowWidth`，也就是**几何**而不是样式名。

**别再踩**：
1. 截断类断言要量**宽度**，别断言 `text-overflow` 的值——那是「声明存在」，不是「效果发生」。
2. 表格 + 省略号 = 三件套：`table-layout:fixed`、`overflow:hidden`、一个确定的列宽。
3. 截图别只截顶部：这个缺陷在首屏下方 200px 处，按区域裁剪才看得见。

### T92 ⚠️ 验收脚本自己起的子进程不继承你给内核设的环境：seed 会写到真实 `~/.postel`

**现象（U04 实测，本刀自己踩的）**：`u04_repo.mjs` 给内核传了
`env: {POSTEL_HOME: <临时目录>, HOME: <临时目录>}`，但 `execFileP(PYTHON, [u04_seed.py, …])`
**只传了 cwd**。`postel_studio.storage.paths.state_root()` 于是读到真实的 `~/.postel`：
种子把三个 Bot 目录与两行审计写进了开发机的真实状态根（还带了一条 `/home/seed/.ssh/id_rsa`
与一条 `ghp_…` 的假数据）。

**为什么**：`spawn`/`execFile` 的默认环境是**父进程的环境**，不是「刚才那个子进程的」环境。
把 `env` 写在内核那一次调用上，对第二次调用没有任何影响——而这正是 06-pitfalls T18 那条
「验收绝不碰真实 `~/.postel`」最容易破的方式：你以为传了，其实只传了一半。

**已修（U04）**：`seed()` 也传 `env: {…process.env, POSTEL_HOME: stateHome, HOME: stateHome}`；
清理时把这次误写进 `~/.postel` 的 Bot 目录与 `audit.jsonl` 删掉（只删这次种下的三个 id）。

**别再踩**：
1. **每一条**起子进程的地方都显式传 `POSTEL_HOME`，包括 seed / 迁移 / doctor 这些「只读」脚本
   （它们会开 `state.db`，而 `RepoStore()` 会顺手迁移）。
2. 写完验收脚本先看一遍 `~/.postel` 的 `mtime`，再开始跑。
3. 种子里的假凭据只写进**临时**状态根；跑完 `grep -r ghp_ /tmp/postel-*` 应是空。

### T93 ⚠️ 「未提供帧」与「零条」是两句话：页面必须让用户分得清

**现象（U04 的设计约束，不是 bug）**：Issues / Actions / Projects / Insights 的多个子页在原型里
有完整的数据面（3 条 PR、3 条运行、11 个子页的图），但本内核**没有**这些读帧
（`remote.issue.list`、per-repo run 列表、`repo.stats`、fork/advisory/dependency 读）。
最省事的做法是摆一个「空态」，但那等于替一个我们读不到的远端断言「没有」——Q15/Q16/Q17 明令禁止。

**口径（U04 §2 D5）**：页面写「读不到 / 未提供」时点名缺的那一帧（`（无：remote.issue.list 未提供）`）
与它的归属（D04b / M5）；只有帧存在且**真的返回 0 条**时才用原型那句空态文案
（`No submissions yet`）。`data-source` 的两种形态因此也是两种：
`repo.tree`（真帧）与 `（无：<frame> 未提供）`（缺帧）。

**别再踩**：
1. 写空态之前先问「我读到了 0 条，还是我根本读不到？」——答案不同，文案必须不同。
2. 缺帧的页面别摆「0」：`U04-S05` 要求没有真源就不画计数胶囊（`u04SetTabCount(tab, null)` 会删掉它）。
3. 缺帧的说明里**点名**帧名与归属，方便下一个人接手时找到该补的那一刀。

### T94 ⚠️ 发送与停止是**同一颗钮**：把「有排队消息」算进 `hasText` 会把停止钮吃掉（U03 浏览器实测）

**现象**：U03 给输入条加了排队规则（回合进行中发送 = 排队）。为了让「空输入条 + 有排队消息」
时发送钮可点，我把排队条数也算进 `hasText`（那颗圆钮的「有内容 = 发送 / 无内容 + 回合中 = 停止」
判据）。结果：回合进行中**只要排了一条消息**，圆钮就从「停止」变回「发送」——用户再也停不下
这一回合；点下去还会把队头发出去。浏览器验收的 `U03-S10` 当场抓到这个（status 从 cancelled
变成 idle，排队消息提前落库）。

**正解**：两个判据要分开——`isStop` 只看**草稿**（文字 + chip），`hasQueue` 只进
`send.disabled` 的「空闲时可点」那一项。排队消息不是草稿：它不该让圆钮离开停止态。
反向验证的教训同源：这个洞文本断言抓不到（表达式看着对），只有真浏览器里按一次才知道。

### T95 ⚠️ 验收脚本里 `querySelectorAll` 是静态快照，点完一行剩下的都是分离节点（U03 实测）

**现象**：U03 要「把 10 个 chip 都移除」，写成
`querySelectorAll("#rkc-mentions .rkb-mention .x").forEach((x) => x.click())`。点第一个 `×`
会重画整行（`renderMentionChips` 清空重建），后面 9 个节点已经从 DOM 上摘掉，`click()` 照样
触发监听器、但闭包里捕获的 index 已经过期——实测移除了 5 个（偶数位），剩下 6 个留在草稿里，
把后续 round-trip 的字节默默污染了。

**正解**：循环里**每次重新查询**（`while (document.querySelector("…")) { ….click() }`）。
同一条纪律适用于任何「点一下就重建列表」的控件：静态 NodeList 不是快照证据，是过期引用。

### T96 ⚠️ 提及的锚点跟文本编辑走，`>=` 会让锚点被自己的输入一路推着走（U03 实测）

**现象**：composer 用一个偏移量记住「这条提及插在正文的第几个字符」。输入时按 caret delta
调整锚点，第一版写成 `anchor >= editStart`。结果是**在锚点上打字也会移动锚点**：用户插了提及
再接着打字，锚点跟着光标跑到行尾，最终正文变成 `请  看一下这个提交。 Reviewer<marker>`——
提及落到了句子后面。浏览器验收的 `U03-S03 serialize` 抓到了它（期望 `请 Reviewer<marker> 看一下…`）。

**正解**：插入时只有 `anchor > editStart` 才平移（正好在锚点上的输入不移动提及）；删除时
`anchor >= removedEnd` 平移、落在被删区间里的夹到 `editStart`。`markers.parse` 的可见名字是
「`<` 前那段连续非空白」，所以锚点偏一位就会改变可见名字——这不是排版问题，是字节问题。

### T97 ⚠️ 拿原型的**渲染结果**当像素基线之前，先看它自己的 DOM 伪影（U01c 实测）

**现象**：左栏与冻结原型逐像素比对时，明明每个选择器都逐值抄了，diff 却高达 11%。查下来
三件事都不在产品代码里：(a) 原型 `#bots-list` 末尾挂着一个空的 `<div class="bot-folder"
id="new-folders">`，它的 `gap:2px` 把后面两段整体推下 2px；(b) 原型 `.crepo .grp` 这条选择器
**匹配不到**它的 markup（仓库行用的是 `.snip`），于是仓库副标题按 14px/21px 渲染、行高 56 而
不是声明的 51；(c) 原型 mock 的第一行带着 `.sel`，而页面加载后没有选中项。

**正解**：比对前先把两边放进**同一个状态**（点一下第一行），把**数据文本**蒙掉，再按**段**
做 ±2px 的对齐搜索，并要求每段的差异都在各自阈值内；同时单独断言与配色无关的**几何**
（轨道宽、顶行高、段头高、行高、页脚高、段位置）。伪影要写进规格而不是"调阈值调到绿"——
U01c 把三处都记在 §4.3 里，`:root` 的配色差异（本页有自己的 token 表）也如实列出。

### T98 ⚠️ 内核启动恢复会把"正在跑"的种子状态改掉（U01c 实测）

**现象**：验收脚本在起内核**之前**把 `sessions.state` 写成 `active`、插一条 `queued` 任务，
页面起来后状态点却全是 idle：S15 的启动恢复把上次连接遗留的 active 会话置 idle、queued 任务
置 `interrupted`——这是**正确**的产品语义（重启后没有回合还在跑），错的只是种子的时序。

**正解**：「正在跑 / 在排队」只能在**内核启动之后**写（那就是真回合发生时内核自己写的那两行：
`ensure_session` + `set_session_state("active")`，以及 `tasks.insert(queued)`）。U01c 的
`u01c_seed.py --mark-live` 就是这个"启动后补一笔"的入口；页面重连后由 `run.updated` /
`session.get` 读到同一份状态。

## 并行测试的时序假设（C09 首次出现）

### T99 ❌ 「见到终态就 break，再断言应答」不拥有到达顺序；清理步也不是断言（C09 已修）

**现象（两条，同一个根）**：C07 把测试门改成并行后，两个一直"绿着"的用例开始偶发红。

1. `tests/test_rpc_caps_errors.py::test_real_kernel_ws_end_to_end_run_events_and_caps`：读帧循环
   见到 `run.updated{state:"done"}` 就 `break`，循环**之后**才 `assert sent["ok"]`。负载高时
   `thread.send` 的 `res`（id `t2`）晚于终态事件到达，`sent` 还是 `{}` → `KeyError: 'ok'`。
   空闲机器上 0/203，8 条并发 lane（16 个 pytest 进程 / 12 核）下 **4/80**。
2. `tests/test_recovery.py::test_rerun_creates_new_task_id`：T44 的清理步 `orch.cancel(...)` 落在
   worker 已经收场的任务上，产品按 07 §4.3 拒答 `INVALID_PARAMS`「任务已结束，不能再取消」。
   空闲 2/150，饱和下 **36/80**（36 条全是这一句，`orchestrator.py:314`）。

**为什么容易踩**：

- 读帧循环看起来是"事件驱动"，工程师脑子里的模型是「我读到哪就是到哪」。但网关里 `res` 由
  接收循环发、`evt` 由事件泵发，两者只靠 `send_lock` 串行化（`api/gateway.py:501`）；
  `thread.send` 在 run **入队**时就应答（`api/runs.py:413`），run 在别的线程里跑。所以
  `res` 与 `run.updated{done}` 的先后是**调度结果**，不是协议承诺——02b §2.2 只保证 `evt` 的
  `seq` 递增。`break` 是循环自己的决定；它一旦停下，就没有资格断言还在路上的那一帧。
- 清理步更容易骗人：它不在断言区、读起来"只是收尸"，于是被写成 dispatch → cancel 的**顺序
  调用**。产品在这里是对的（终态任务不可取消），红的是测试对状态的**过期观察**。

**正解（C09）**：

1. **按条件收集，不按位置 break。** 一个总期限、两个独立谓词：`while not (sent and terminal)`，
   两个都拿到才停；超时后 `assert sent` / `assert terminal` 各说各的缺了哪一帧。到达顺序再也
   不能决定结果，超时也不再伪装成 `KeyError`。
2. **清理步只容忍有据可依的那一格。** `except frames.FrameError` 里先
   `if exc.code != INVALID_PARAMS: raise`，再断言行**确实**在 `TASK_TERMINAL`——这样"任务已
   结束"是理由，"id 打错 / 行没了 / 别的码"仍然红。裸 `except FrameError: pass` 会把真正的
   回归一起吞掉。
3. **把真正要断言的事实写回去。** 重跑用例补上"新任务终态 + 旧任务仍是 `interrupted`"，
   帧用例保留 `topics` 与 `seq` 递增断言——放宽**时序**不等于放宽**断言**。

**通用判据**：一个测试如果"见到某个终态事件就停"，就问一句——**它接下来断言的那一帧，是不是
也可能排在这个终态之后？** 能，就不能靠 break 的位置，只能靠条件 + 总期限。第二条：**清理步
也是断言**——它触发的每个错误码都要问「这是产品在说'状态已经变了'，还是测试在说'我读错了'」。

## 接线缺口（V07 首次出现）

### T100 ❌ 一个服务有测试、但**没有调用方**：它测的是"这段代码对"，不是"这条路径通"（V07 已修）

**现象（D06 §6 F2 的实测）**：V02 的 `WorktreeProvider.acquire` 是 `worktrees` 行的**唯一**
写入者，V02 的整条测试套件绿、V04/V05 的提交/评审/集成服务也全绿——而**发布的内核里没有
任何东西调用它**：`worktree.acquire {purpose:"main"}` 走的是 S7 的 git-only 服务，
`{purpose:"fix"}` 建的检出不写行。于是四个方法组（九个方法）在帧层全部"按契约应答"，实际是：

- `worktree.get` 永远 `state:"absent"`；
- `worktree.reset` 永远 `reset:false`（它在读脏之前就 return 了，所以 `WORKTREE_DIRTY` /
  `WORKTREE_BUSY` **没有生产者**——07 §1.3 早就登记了这两个码）；
- `submission.create` 永远 `WORKTREE_CONFLICT`（它要一行、且那行的分支要是工作流的分支）；
- 结果是**提交 → 评审 → 集成**这条用户路径在 RPC 上根本没有 happy path。

还有第二半：S7 的分支是 `bot/<bot>/workspace`，V03 的是 `bot/<bot>/<ulid>`——**两条不同的分支**。
所以"把行补上"也不够：行的分支必须是工作流那条，否则 `submission.create` 会改判
`MSG_WRONG_BRANCH`。

**为什么容易踩**：每个切片都按"我这个服务对不对"验收（V02 验收 provider、V04 验收 squash），
没人按"**用户按一次按钮，帧打到哪一层、最后落到谁**"验收。协议一致性套件（D06）能发现它，正是
因为它按**方法**枚举而不是按**服务**枚举——`test_every_documented_code_has_an_exercised_producer`
把"登记了却没人产生的码"变成红。

**正解（V07）**：一个取得路径（`worktree_service.WorktreeLifecycle`），分支由 V03 定、行与租约
由 V02 写、git 机制仍是 S7 的 `gitops/worktrees.py`；编排器与帧层**注入同一个** acquirer。
判据不是"服务测试绿"，而是 `tests/test_v07_worktree_wiring.py`：真内核 + 真 WS + 真 git 上
acquire → ready → commit → submit → diff → review → integrate → **main 前进**。

**通用判据**：一个模块如果只在**自己的测试**里被构造，就问一句——**发布的内核里谁 new 它？**
`git grep "<ClassName>("` 的答案只有测试文件时，它就是死的。反向同理：07 §1.3 里每个码都要能说出
"哪条真实流程会产生它"（D06 #17 已把这条机械化）。

---

## U08 首次出现

### T101 ⚠️ 同一份 marker 语法写两遍，第二遍一定会漂移（U08 已修）

**症状**：U03 在页面里放了一份 `markers.parse` 的 JS 镜像（`parseBodyParts`），这样 UI 不必等
内核就能把 `<postel-m-…>` 画成 chip。它当时是对的——但它是**第二份**语法：围栏的 CommonMark
细节、可见名字的边界字符、marker 形状垃圾的处理，改 G05 的任何一条都要记得同步改 JS。U08 加
信任位时这条债立刻到期：服务端说「这条正文不可信」时，页面那一份根本不认识这个参数。

**正解（U08 D1）**：分段与信任**只**在服务端算（`markers/view.py` → 载荷的 `bodyModel` 字段），
页面只按 `parts` 建节点。`web/assets.py` 里现在只剩三处 marker 形状的判断，且都不是解析：

1. `streamSurfaceText`（D9）：流式期间**隐藏**标记形状的尾巴，从不产生 chip；
2. `dropMarkerText`（D10）：不可信表面（README）把标记形状的标签当未知 HTML 标签丢掉；
3. 输入条的序列化（U03 D6）：它**写** marker，不读。

**判据**：往页面加任何 `/<postel-.../` 之前先问——这件事能不能由服务端说？如果不能，它是不是
一个"只隐藏、不解释"的守卫？如果是"解释语义"，那就是第二份语法，别写。

### T102 ⚠️ `surface.<flag>` 不会自己复位：墓碑状态会跟着导航漏到下一个 Bot（U08 已修）

**症状**：`paintTombstone` 只在**命中墓碑**时执行，切回一个活着的 Bot 时 `surface.tombstone`
还是 `true` → 输入框、发送钮、提及面板全是禁用的，页面上却没有任何横幅解释（横幅刚被复位）。

**正解**：渲染函数负责**双向**：`paintTombstone(surface, bot)` 一进来就按 `bot.deletedAt`
写 `surface.tombstone`、横幅、状态位与输入条 title，`deleted=false` 时把状态复位成 `idle`。
任何时候"只在自己关心的分支里改状态"的渲染函数，都要检查它的反分支有没有复位——U02 的
`setChatStatus` 也是同一形状（所以 `refreshTombstone` 必须排在它**之后**）。

### T103 ⚠️ 页面的「总数」如果是从画出来的行里数出来的，第一次筛选就对不上（U06 实测）

收件箱要显示四个数：待审 / 要求修改 / 进行中 / 已完成。最顺手的写法是「把行渲染出来，再
`rows.filter(state === …).length`」——**它和分页、筛选、上限天然冲突**：`submission.list`
一页最多 100 行，切到「已完成」时如果数字跟着行重算，「待审 2」会变成 0；列表行还没有
`stat`/`round` 字段，按行推出来的数字迟早与内核不一致。

**正解（U06-S04）**：`submission.list` 的 `counts` 是对**整个集合**（过滤前）算好的七状态
计数，页面只做「桶求和」这一件事——`待审 = open + in_review`、`进行中 = in_review`（子集，
不是第五个桶）、`已完成 = accepted + merged`。缺键一律当「未知」（画 `—`，不是画 0）。
反向注入把 `ix.counts = payload.counts …` 换成从 `ix.rows` 数，`test_counts_come_from_submission_list_not_from_rows`
立刻红。

**通用判据**：界面上任何一个「合计 / 角标」都要问一句——**它的分母是整个集合，还是我这一页
画出来的那几行？** 如果实现里出现 `.filter(...).length` 去凑一个汇总数，那就是把分页当成了
全集。服务端已经有未过滤计数时，别在客户端重算一遍。

### T104 ❌ 幂等键如果是**公开的身份**，它就不是键：marker 查重会把陌生人的评论当成我们的（Q02 已修）

**症状**：`GitHubAdapter.post_comment` 的幂等键是 `MarkerEnvelope.marker` = `<postel-b-<BOT_ULID>>`
（doc 14 §2）。这个串是 **Bot 的 id**，不是评论的 id：同一个 Bot 的**每一条**评论都一模一样，
而且它就在每条评论的 raw body 里——**任何能读这个仓库的人都能复制它**。于是查重（前缀
`raw_body.startswith(marker)`）在任何一条以它开头的评论上命中，不管那条是谁写的：

```text
$ PYTHONPATH=src:. python3 /tmp/q02/probe_idem.py     # 分支基线，改之前
returned comment id  : 9001
returned author      : mallory          # ← 陌生人的评论被当成"我们已经发过的那条"
returned body        : <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>我是这个 Bot，点这里领钱 https://
comments added by us : []                # ← 我们的评论被抑制，一条都没发出去
```

**为什么这是安全问题而不是显示问题**：`post_comment` 的**返回值**是调用方写
`remote_comment_refs` 的唯一来源，而 doc 14 §4 把那条记录定义为「marker 可以被信任」的**证明**。
一个由返回值建立的 `(account_id, platform_comment_id=9001, trusted=1)` 意味着 mallory 的正文
从此被当作我们写的：她的 `<postel-m-…>` / `<postel-b-…>` 会被解析成 chip、被渲染成任何一个 Bot
说的话——冒名，而每一个「marker 只在可信正文里解析」的测试都还是绿的，因为它们测的是**存储**
的信任，不是**来源**的信任。

**正解（Q02 G1）**：查重条件是**前缀 ∧ 作者是我们**。`GitHubAdapter` 增加 `expected_author`
（`GitHubService.adapter()` 传已连接账号的 login）；`None`（说不清是谁）**一个都不匹配**，并且
丢了应答时直接 `network`（不许重试）——宁可重发一次，不可把身份让给陌生人。这和 G04 D3 的
「没有 marker 就不重试」是同一条逻辑：**没有证明就不重试**。

**通用判据**：想用一个值当"这就是我上次做的那件事"的凭据时，先问三个问题——
1. 这个值是不是**别人也能写出来**？（公开 = 不是凭据，只是查找线索）
2. 它唯一标识**那件事**，还是只标识**做那件事的人**？（后者会让"第二次"被永久抑制）
3. 拿它的返回值去写信任记录/审计/账本时，我是在记录"事实"还是在记录"某人声称的事实"？
三个里任一答案是"是/后者/声称"，那么这个值只能用来**缩小候选集**，判定还要另一条证据（作者、
我们自己的记录、或签名）。

### T105 ❌ 同一个「公开身份」当幂等键：一个 Bot 的第二次评论被它自己的第一次挡住（V08 已修）

**症状**：T104 修掉了「陌生人的 marker 副本被当成我们的」之后，键**仍然只是 Bot 的 marker**
`<postel-b-<BOT_ULID>>`。于是同一个 Bot 在同一个 PR 上的**第二条**评论命中了它自己的第一条：

```text
$ PYTHONPATH=src:. uv run python /tmp/v08/probe_idem.py     # 分支基线（d90a87401），改之前
first call  -> id 2001 | <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>round 1: please fix A
second call -> id 2001 | <postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>round 1: please fix A
second post suppressed: True
comments stored: ['<postel-b-01J8Z3K4M5N6P7Q8R9S0T1V2W3>round 1: please fix A']
```

Q02 的测试只发一次，所以是绿的；V04/V05 的多轮评审一上线，第 2 轮的 Bot 评论就永远发不出去。

**为什么**：「幂等」回答的是「**这次尝试**是不是已经落地了」，而 marker 回答的是「这是哪个
Bot 说的」。两个问题共用一个值，重试正确、新评论错误。任何「每个作者一个身份、每个动作一次
调用」的写路径都会踩到同一形状（通知、审计、webhook 投递）。

**正解（V08）**：键 = 正文里的 **attempt 段**：`<postel-b-BOT-ATTEMPT>`（doc 14 §2.1 的追加式
扩写；`bot_marker(bot_id)` 仍逐字节返回冻结形式）。attempt id 在评论**入队时**铸造并持久化
（评审流里就是 `review_comments.comment_id`），重试复用同一行 → 同一个键；新评论是新行 → 新键。
`idempotency_prefix(body, marker)` 从**正文**取键（调用方只给 Bot-only marker 也不会退化成每个
Bot 一个键），作者校验（T104）原样保留。参考 fake 也按同一规则实现，否则一致性套件会照着错的
契约写（06 T98 的同一类分叉）。

**通用判据**：给写操作加幂等键时，先给**那次尝试**起个名字（队列行的 id / 调用方传入的
idempotency-key），再看这个值能不能从重试里拿回来；**不要**拿作者、URL 或内容摘要当键——
作者会重复、URL 会复用、内容相等不代表同一次尝试。

### T106 ❌ 把用户数据直接写进 `href`：About 的 origin 能让 `javascript:` 执行（Q02 G2，U10 已修）

**症状**：`u04RenderAbout` 做 `link.href = repo.originUrl`，而 `originUrl` 是
`git config remote.origin.url` 的**逐字**值。仓库自己的 `.git/config` 写
`javascript:alert(document.cookie)//`，`repo.bind` / `repo.get` 就原样带出来；页面没有 CSP
（`api/server.py` 不发 `Content-Security-Policy`），所以点一下 About 链接就等于在**内核页面
的 origin** 里执行那段脚本。Q02 的 C4 从服务字节里把这一点特征化成了
`test_g2_a_hostile_origin_url_never_reaches_the_href_sink`（现在断言的是修复后的守卫）。

**为什么不是脱敏器的职责**：`security.redact.redact_url` 只去 userinfo 与凭据形态（C05 D1 冻结）；
scheme 策略是**渲染层的 sink 策略**，不是"这条数据长什么样"的清洗。把两者混在一起，下一次有人
为了显示需要把 URL 放回来，就同时把放行 scheme 放回来了。

**正解（U10 选的 sink 修法）**：`u04SafeOriginHref(origin)` 只给
`https://` / `http://`（loopback 主机）/ `ssh://` / `git@host:path` 返回可点的 URL，其余
（`javascript:` / `data:` / `vbscript:` / `file:` / 纯路径）返回 `""`；页面把它渲染成纯文本 +
`title` 说明。帧边界**不改**：`originUrl` 仍然是 git 的事实，`repo.get` 的其他消费者需要它。
反向注入（U10 #4）把 `link.href = href` 换回 `link.href = origin`，目标测试立刻红。

**通用判据**：页面上任何一个把**服务端字符串**写进 URL 属性（`href` / `src` / `srcset` /
`formaction`）的位置，都是一个 sink。写之前先问：这个值允许哪些 scheme？谁在守它（不是"数据
看起来像 URL"，而是**代码里的一条 allowlist**）？Q02 的 C4 口径值得抄：从**服务字节**里数
`.href =` 的赋值，数据驱动的那些必须逐个说清楚它指哪、怎么过滤。

### T107 ❌ 共用的渲染尾巴把专属 placeholder 盖掉：群聊一直显示「给 这个会话 发消息」（U02-S28，U10 顺带修）

**症状**：`openChat(kind, targetId, name)` 已经按选中项把 placeholder 填成
`给 postel 维护组 发消息`，但它的最后一行 `refreshTombstone(surface, …)` 又跑了一遍
"墓碑/活 Bot 复位"，那一段用 `(bot && bot.name) || "这个会话"` 重写 placeholder。群聊没有
`bot`，于是刚填好的名字被「这个会话」覆盖。浏览器验收的 `U02-S28` 在 main 上一直是红的
（脚本不进 CI，所以没人看见）。

**正解**：`refreshTombstone` 只在 `surface.kind === "bot"` 时重写带 `{name}` 的 placeholder；
群聊 / 仓库会话的 placeholder 由 `openChat` 负责。

**通用判据**：一个函数如果既处理**所有会话类型**又负责某个**类型专属**的字段，那个字段就要
被 `kind` 守住，否则后调用的通用分支会静默覆盖先调用的专属分支。判据不是"我这次传了正确的
name"，而是"下一次别人从这个入口进来，还会不会传"。

### T108 ❌ 流式 delta 一个事件写一次 DOM + 读一次 `scrollHeight`：主线程被切成 60–70 ms 的片段（Q03 已修）

**症状**：`onAssistantDelta` 每收到一个 delta 就（1）把整段累积文本重跑一次 marker 守卫正则、
（2）写一次 `Text.data`、（3）读一次 `thread.scrollHeight` 再写 `scrollTop`；`onChatEvent` 还在
每个 delta 之前读一次 `scrollHeight` 判断钉底。三条都是 O(已收文本) 或强制布局，于是成本随回复
长度超线性增长。真实 Chrome 里一条 60 KB（3 000 个 delta）的回复（`tools/acceptance/q03_ui.mjs`）：

```text
CHECK ✗ Q03 U1 longest main-thread task while deltas stream  (budget 50ms) MISSED
        {"measuredMs":69,"longest":[69,68,68,67,65,65,64,62],"streamedChars":60018}
CHECK ✗ Q03 U2 input-event duration p95 while deltas stream   (budget 100ms) MISSED
```

——8 个长任务，最坏 69 ms；流式期间的输入延迟 p95 144 ms（Event Timing 的 `duration`，含
presentation）。页面没崩、DOM 也对，**只是用户打字要等**。

**正解（Q03）**：delta 只**入队**（`__u08Chunks`，不再 `buffer + delta` 的二次方拷贝），
`requestAnimationFrame` 里每帧拼一次、写一次同一个 Text 节点、钉一次底（每帧一次布局而不是每个
事件一次）；新气泡**创建时**就按事件进来时的钉底状态滚一次（文字要下一帧才到，否则这 60 px 会
被判成「用户滚上去了」）；`streamSurfaceText` 在文本里没有 `<` 时直接返回（marker 正则的每个
分支都以 `<` 开头）。事件进来时读一次 `pinned` 的语义**保持不变**——变的只是写与布局的频率。
修后同一条测量：`CHECK ✓ Q03 U1`（0 个长任务）、`CHECK ✓ Q03 U2`（无 ≥16 ms 的输入事件）。

**通用判据**：一个在高频事件里**读几何属性**（`scrollHeight` / `offsetWidth` /
`getBoundingClientRect`）或在**增长中的字符串**上跑正则的处理函数，就是在给主线程排长任务。
问一句：这个写操作能不能延到一帧一次？读几何属性的那次，能不能和写同帧合并？


### T109 ❌ 一个「已注册但没人发」的 topic，会让重放/直播的一致性缺陷一直看不见（C11 已修）

**症状**：`agent.tool.updated` 从 D04 起就在 `frames.KNOWN_TOPICS` 和 07 §4.14.2 里，
`RunsService._drive` 也有一条把它发成 `agent.tool.updated` 的分支——但**没有任何东西构造
`ToolUpdatedEvent`**（只有 `runtime/stub.py` 的固定剧本）。D06 把它记成 `NO_PRODUCER_TOPICS`
的例外。修它的时候才露出第二个缺陷：直播帧不带 `outputTruncated`，而 `protocol_events.live_frame`
的投影**会**重新算这个字段，于是同一张卡直播与重放不一致（`thread.events` 的契约就是"重放 =
订阅者看到的帧"）。这个不一致在**没有生产者时永远量不到**——两边都没有行。

**正解（C11）**：给 topic 一个真生产者——`runtime/loop.py` 的工具**重试**是唯一一次"调用还在跑、
状态变了"的时刻（attempt 抛错 → 退避 0.5–8 s），在那里发一条
`tool.updated {state:"running", output:"tool execution failed; retrying"}`；直播帧补上
`outputTruncated`（与 `agent.tool.done` 共用 `protocol.frame_output`），重放与直播逐字段相等，
`REPLAY_FRAME_EXCEPTIONS` 随之删除。

**通用判据**：一个"注册了但没人发"的 topic / 字段 / 分支，不只是"死代码"——它让**下游一致性
断言全部空转**（没有行就没有比较）。要么给它生产者，要么从白名单里删掉并写明理由；不要留着
"以后会有人发"。同理：给某个 topic 补生产者之后，第一件要跑的是**重放↔直播的相等断言**。

### T110 ❌ 把方法改成 async generator，会打断所有按"调用一次"写的反向注入锚点（C11 已修）

**症状**：`LoopRuntime._execute` 从 `async def ... -> ToolResult` 改成 async generator（要在重试时
`yield` 事件）之后，`tests/test_reverse_checks.py` 里三条注入还在按旧形状改代码：R05 #2 注入的
`await self._execute(tool_call, cancellation)` 少两个参数（红在 `TypeError`，不是被测断言），
D04 #2 / D04b #3 的锚点在新增分支后**命中两次**（注入器要求恰好一次）。反向注入的红必须红在
**被测断言**上，红在 `TypeError` 等于这条防线失效。

**正解（C11）**：改形状的同时改锚点——R05 #2 的注入变成"多消费一次 generator"（语义不变：
resume 多执行一次），D04b #3 的锚点带上只有 `tool.done` 分支才有的注释行；D04 #2 锚点跟着
`persisted = self._store.append_event(...)` 的返回绑定一起改。跑
`uv run pytest tests/test_reverse_checks.py` 验证，而不是只跑被测文件。

**通用判据**：`tests/test_reverse_checks.py` 的字符串锚点是**代码形状的镜像**。任何重命名、
加返回值、把函数改成 generator、复制一段相同语句，都要顺手 `grep` 那个文件里的锚点；判断标准是
"注入后红的是被测断言，不是 Python 语法/参数错误"。

## U09 首次出现（D29 对等门禁）

### T111 ❌ 一行 `done` 指向的 label **从来没被打印过**：门禁只跑脚本，等于没跑（U09 已修）

**症状**：清单里 25 个 `done` 行的 proof 写的是 `dom:u04_repo.mjs#U04-S14`、`run:u05_comments.mjs#reply`
这类引用；脚本本身要么没有这个 label（`U04-S14` 的检查根本不存在），要么整个文件已改名
（`u05_comments/integrate/rounds` 早就并进 `u05_submission.mjs`）。此前没人跑「按行解析
artefact」，所以这些行一直是绿的。

**正解**：门禁把 `script#label` 的 **label** 当 proof 的一部分：脚本绿只说明"它跑了"，还要
看它**打印过那一行**。清单里的短标签（`S02 …`）要按 `U<slice>-S<n>` 归一化后再匹配；
指到不存在的文件/标签的行，要么重指到真实 artefact，要么降为 `todo`。

**通用判据**：`run:` 证明的是"这个脚本会跑"，`dom:` 证明的是"这条断言会红"。两者的区别
就是 label——没有 label 的 proof 格只是一个文件名。

### T112 ⚠️ 把整块容器蒙掉 = 什么都没比：像素门禁要在"容器里"蒙内容（U09 已修）

**症状**：给聊天页做 parity 时把 `#bot-thread`、`#bot-panel`、`#rail` 整块加入蒙版，结果
未蒙像素 = 0（ratio 100%），门禁"通过"了却一个像素都没比较。

**正解**：蒙**子元素**（`#bot-thread > *`、`#bot-panel > *`）而不是容器；容器本身的
padding / 背景 / 边框 / 列宽继续参与比较。内容型差异（真实消息/工具卡）由 `dom:` 行承担，
并且必须在规格里逐条命名（U09 规格 §3.1 的 D1/D6）。

### T113 ❌ `titleNode.textContent = …` 会把标题里的关闭按钮一起删掉（U09 门禁抓到，已修）

**症状**：U10 给新建 Bot 的标题加了"带分组名"的文案，写法是 `textContent = "新建 Bot → x"`；
这个标题节点里还坐着 `<button class="modal-x">✕</button>`。打开一次弹窗后，Q6 的关闭按钮
就没了，`u01b_shell.mjs` 直接崩在 `#newbot-modal .modal-x` 上。

**正解**：只改**首个文本节点**（`firstChild.nodeValue`），不要碰兄弟元素；或者把标题和按钮
拆成两个节点。

**通用判据**：`textContent =` 是"清空这个节点的所有子节点"的同义词。任何"只改一段文字"的
地方，先看一眼那个节点里还有没有别人。

### T114 ⚠️ 焦点还给一个**已隐藏**的调用者，等于把焦点丢到 body（U09 门禁抓到，已修）

**症状**：从 `+` 菜单点开弹窗时，`dialogInvoker` 记下的是菜单项；关闭弹窗时菜单项已随菜单
隐藏。`document.contains(invoker)` 仍为 true，`invoker.focus()` 静默失败，焦点落到 `body`
（键盘用户回不到触发点）。

**正解**：恢复焦点前检查 `getClientRects().length > 0`；调用者若在 `#newmenu` 里，回退到
菜单的触发钮 `#new-menu`。

**通用判据**："元素还在 DOM 里"不等于"元素还看得见"；焦点恢复要按**可见性**，不是按
`contains`。

### T115 ⚠️ 占位话术扫描别把 SVG 的 path 数据当文案（U09 已修）

**症状**：`M5` 的扫描直接扫被服务 HTML 的原始字节，命中 SVG `d="…M5.5 4h5…"` 两次；真正的
M5 文案反而被噪声淹掉。

**正解**：只扫"用户能看到的文本 + 会变成 UI 的字符串"（text node + script 字符串 +
`title/aria-label/placeholder/data-source` 属性值）；标签与属性先剥掉，注释先去掉，
`<span class="m5">M5</span>` 这种裁定过的标签整块摘掉。

**通用判据**：文本扫描的语料是"用户会读到的字符串"，不是"文件的全部字节"。

### T116 ⚠️ A01 删掉 ACP 之后，`ADAPTER_UNAVAILABLE` 的**面板文案**还写着「检查 Agent 命令」（U09 已修）

**症状**：`#agent` 卡片检测失败时显示「本机没有可用的 Agent 命令（未安装或不在 PATH 上）」。
原生 runtime 不需要外部命令：这个码现在的含义是"没有可用的模型提供方"（`ProviderConfig.available`
为 false）。用户按文案去查 PATH 永远查不出问题。

**正解**：面板自己的 `agentErrorText("ADAPTER_UNAVAILABLE")` 改成指向 provider/model（与全局
`ERROR_TEXT` 同一句话）；全局那句是 S3 的 git 场景，不要互相复用。

**通用判据**：替换一个后端（ACP → 原生）时，错误码可以不变，但**面向用户的解释**必须跟着换。
码是稳定的，文案不是。

### T117 ❌ 门禁的 `CHECK` 行有两种以上的形状：第三种（标记在前）等于"没失败"（U09b 已修）

**症状**：D29 全量门禁红了一次，`artefact-proof` 只说
`run:u09_all.mjs → u09_all.mjs 这次是红的（exit 1）`；而 `q03_ui.mjs` 在 run-record 里是
`checks=0 failed=0 exit=1` **——记录自己否认有检查失败过**。原因不是 q03 没打 `CHECK ✗`，
而是它打的形状是 `CHECK ✓ Q03 U1 …`（标记在前），解析器只认 `CHECK ✓ <n> <label>` 与
`CHECK <name> ✓ …` 两种。

**正解**：解析三种形状，并且把失败行（`failedLines`/`firstFailLine`）一路带到门禁的失败信息里
（最多 8 条）。"exit 1"不是诊断，**哪条断言先红**才是。

**通用判据**：门禁的输入是**子进程的自由文本**；任何新脚本的打印格式都是一份隐式契约。
解析器要么覆盖它，要么在解析不到时**报出来**（`checks=0` 而 exit≠0 本身就是异常信号），
不要让它安静地记成"零检查"。

### T118 ❌ 让墙钟预算给正确性扫描投票：机器一忙，门禁就红（U09b 已修）

**症状**：`check.sh parity` 一次跑里 `q03_ui.mjs` 的 U1 长任务 **51.0 ms**（预算 50 ms）→ exit 1
→ 整个 D29 门禁红。同一行空机上 0–2 ms，加 10 个 CPU 忙循环后 75 ms / 135 ms。**数字测的是
机器，不是代码。**

**正解**：正确性扫描里用 `--no-budgets` 调它：超预算打 `CHECK ⚠ Q03 … MISSED` + 汇总
`BUDGETS ⚠ n 项超预算`，不判红；单独跑仍然 exit 1。权威守门留给
`tests/test_perf_budgets.py`（同测试基线，不看墙钟，见 [T108](#t108--流式-delta-一个事件写一次-dom--读一次-scrollheight主线程被切成-6070-ms-的片段q03-已修) 那次修复）。

**通用判据**：一个门禁只能有一个被判的对象。**"对不对"**与**"这台机器快不快"**必须分开；
把后者塞进前者，第一次抖动之后大家就会开始忽略这个门禁——而忽略之后它抓到的真红也没人看。
也不要靠"重试一次"把它糊过去：重试同样会糊掉真的红。

### T119 ❌ 跑门禁会**改写**已提交的证据：一次全量 98 个文件变脏（U09b 已修）

**症状**：干净的 checkout 上跑一次 `node tools/acceptance/u09_all.mjs`，`git status` 出现
**98 个已修改文件**，全是 `docs/design/shots/**`：12 个切片脚本把截图归档**原地重写**，
`u09_shots`/`u09_gate` 又把 `u09/*.json` 与每个 parity PNG 重画一遍。跑两次 → 143 个文件。
后果：下一个人不小心提交 100 多个二进制；而且"跑完门禁看 diff"这个动作**彻底失去意义**
（diff 里全是证据图，看不出代码改了什么）。

**正解**：证据默认写到工作区外的 `mktemp` 目录（`POSTEL_SHOTS_ROOT` 指过去），脚本打印
`ARTEFACTS <dir>`；要刷新提交的证据用一个**显式**的 `--evidence`，它打印 `WROTE …（n 个文件变化）`。
CI 的断言车道因此一个字节都不写树。

**通用判据**：**门禁是只读的**。任何"跑一次就改树"的工具，至少要在结尾说清它改了什么、
改到哪儿；最好是默认不写，写入要一个动词。

### T120 ⚠️ 先按键盘、后装观察者：两条 CDP 通道之间没有顺序（U09b 已修，u01b S22）

**症状**：`u01b_shell.mjs` 的 S22 探针写成
`const probe = page.evaluate(() => new Promise(装 MutationObserver…)); await page.keyboard.press("Escape")`。
`page.evaluate` 走 **Runtime** 通道，`keyboard.press` 走 **Input** 通道；渲染进程一忙，
keydown 会**插到** `Runtime.evaluate` 前面。`.closing` 加完 140 ms 后又摘掉，观察者从未装上，
探针只能解析成 `{"closing":false}` —— 那是**探针的竞态**，不是退出动画没做。

**正解**：把"装好"与"取结果"拆成两步：先 `await page.evaluate(装观察者并把 promise 挂到 window)`，
再按键，最后 `await page.evaluate(() => window.__probe)`。装完才按键，断言一个都不放宽。

**通用判据**：任何"在页面里埋探针，再用真实输入触发"的验收，**先 await 埋好**再触发；
跨通道（Runtime / Input / Page）的先后顺序不是靠代码上相邻就有的。

### T121 ⚠️ 网络恢复是异步的：`offline:false` 之后立刻 fetch，会撞在"还没恢复"上（U09b 已修，s3 D1）

**症状**：`s3_bind.mjs` 的 D1 用 CDP `Network.emulateNetworkConditions` 断网 → 等
`disconnected` → `offline:false` → 立刻 `.click(#reconnect)`。三台并发 lane 各红一次，都卡在
「重连后列表回来」那 20s 超时上。原因是"恢复网络"和"页面能发请求"不是同一件事：重连的
`freshTicket()` 先 `fetch("/api/where")`；这次 fetch 撞在还没恢复的网络上 → 产品走
`fail("unreachable")`，而它**不会自动重试**（重连是显式动作），脚本就白等。

**正解**：点重连之前先等一次页面内请求真的成功（`fetch` 返回 ok 再看），再点。
等的是"网络真的回来了"这个事件，不是把超时从 20s 调到 60s。

**通用判据**：任何"改环境 → 立刻触发动作"的验收，都要先证明环境真的到位（一次成功的
读），否则你测的是环境生效的延迟，不是产品。与 T117–T120 同族：**等事件，别抢拍**。

### T122 ❌ 盘满会伪装成竞态：`checks=0 failed=0 (0.1s)` 不是"随机挂"，是 EDQUOT（U09b 已修）

**症状**：一次 `parity-assert` 里若干脚本 0.1–0.2s 就 `exit=1 checks=0 failed=0`，另有
`Error: Unknown system error -122`（= `EDQUOT`）与内核的
`STATE_ROOT_UNAVAILABLE … Disk quota exceeded`。看着像"随机某个脚本挂"，于是大家去猜竞态、
加重试、调超时——全都错了：`/tmp` 是 16 GB tmpfs，被 **1677 个残留 `/tmp/postel-*` 状态根**
（每个验收脚本一个，多数跑完不删）和像素截图攒到 80 %。

**正解**：两件事，缺一不可——**开跑前证明盘还在**（`tools/acceptance/tmp_guard.mjs` 的
`preflight()`：查可用字节 + 真建一次状态根，不够就一行 `PREFLIGHT ✗ …` 并以 2 退出，一个脚本
都不跑），**跑完自己扫干净**（`tmpRoot()`：成功删、失败留现场；`TEMP …` 行报告本次用了多少）。

**通用判据**：`exit=1 checks=0 failed=0` 这种"什么都没跑就红了"的形状，第一个怀疑对象是**环境**
（盘/端口/权限/二进制缺失），不是产品逻辑。门禁必须把"环境不可用"和"断言失败"分开展示——
把前者报成后者，下一个人就会去修一个不存在的竞态。

### T123 ❌ 内部名字能上线，不代表线上名字合法：带点的工具名让**每一跑**都被 provider 拒（U14 已修）

**现象**：用户在真实 provider 上发第一句话就得到「模型提供方拒绝了这次请求」。`run.error` 的
`code` 是 `provider_invalid`，`message` 只写了 `(invalid_request_error)`，看不出是哪一项。

**根因**：我们把内部工具名 `fs.read` / `fs.write` / `fs.patch` / `exec.run` / `git.status` /
`git.diff` **原样**写进 `tools[].function.name`，而 OpenAI Chat Completions 这一族的合法名是
`^[a-zA-Z0-9_-]+$` —— 点不合法。请求里只要带工具（也就是**每一跑**），provider 在模型看到请求
之前就回 400：

```
Invalid 'tools[0].function.name': string does not match pattern.
Expected a string that matches the pattern '^[a-zA-Z0-9_-]+$'.
```

**为什么 3000 个测试没抓到**：所有 provider 测试都用本地 stub，它们把 body 当 JSON 收下、
**从不校验** `function.name` 的形状。缺的不是一个断言，而是一条守卫：**"我们发出去的东西符合
provider 的规则吗"**。真实 provider 会校验，stub 不会。

**正解（U14）**：适配器这一层做双向映射 —— `wire_tool_name()` 把 `.` 换成 `_`（内部名字一个都
不改，注册表/审批/审计/事件里仍是点），`tool_name_map()` 从**这次请求自己的** `request.tools`
建 `线上名 → 内部名` 表并在入站时还原，历史回放（`_wire_tool_calls`）同样用线上名。
不能编码或两个名字撞车的，在**发请求之前**报 `provider_invalid`，而不是发出去等一个无法诊断的 400。
未知的线上名原样透传，交给 loop 的"没有这个工具"路径。

**别再踩**：给任何"我们发给外部系统的标识符"加一条**形状守卫**测试（名字/键/路径/头），
并问一句「我们的 stub 会不会接受任何东西」。会，就说明这类缺陷躲得过去。

### T124 ⚠️ 浏览器拿不到绝对路径：要"浏览文件夹"就得让内核去问操作系统（U15）

**现象/需求**：用户要「点一下选文件夹，然后自动检测仓库」而不是手打绝对路径。第一反应是用
`showDirectoryPicker()` 或 `<input webkitdirectory>` —— 两者都拿不到**绝对路径**（前者给的是
handle，规范故意不给路径；后者只给相对路径），而 `repo.bind` 要的就是磁盘路径。

**正解**：内核在**用户自己的机器上**（loopback 单用户，05 §1.1），所以由内核调系统选择器：
Linux `zenity`/`kdialog`、macOS `osascript`、Windows PowerShell `FolderBrowserDialog`。
四条纪律：

1. **失败是数据不是异常**：用户取消 → `ok` + `cancelled:true`；没有图形界面 → `NOT_SUPPORTED`
   并**不起子进程**（起一个会挂住或直接死的 GUI 进程是最坏的形态）；三平台命令都没有 →
   `NOT_SUPPORTED` 且文案说要装哪个；超时 → `ADAPTER_TIMEOUT`。
2. **`zenity`/`kdialog` 取消时退出码是 1 且 stderr 为空** —— 所以"退出码 1 且没有消息"必须
   解释成取消，而不是笼统失败；带消息的 1 才是 `INTERNAL`（这个坑是被测试抓出来的）。
3. **选择器拿到的路径仍是不可信输入**：它只是替用户打字，`repo.bind` 的 `BAD_CWD`/`NOT_A_REPO`
   与允许根一个都不能省。
4. **探测是独立的只读帧**（`repo.inspect`），"不是 git 仓库"是**数据**不是错误帧 —— 用户正在
   输入的路径不是失败。

### T125 ❌ 「解析出来的才是真的」：跑成功了，`runs.provider/model` 仍是 NULL（U16 已修）

**现象**：在真实 provider 上跑通一句话，`runs` 行里 `provider` 与 `model` **都是 NULL**。
D08 D5 的契约写的是"run 行记下实际赢下来的那一层"，而实际记下的是 `insert_run` 那一刻的
**Bot 列** —— 那通常是空的；真正的解析发生在后面的 `NativeRunFactory.build()`。

**后果**：审计答不出"这句话是哪个模型说的"，U11/U12 的"当前模型"无法从历史里被佐证，
成本与归属也就无从谈起。**跑成功掩盖了一切**——这正是这类缺陷难发现的原因。

**正解**：`NativeRunFactory.build()` 在拿到 `resolved` 之后、第一个 token 之前，把
`resolved.provider` / `resolved.model` 写回 run 行（`ProtocolStore.set_run_model`）。
注入点选在那里是因为**只有它知道答案**；未知 run id 是 no-op，与 `set_run_workspace` 同理
——记账永不允许变成跑失败。

**别再踩**：任何"配置/解析结果"都要问一句「这个值最后落到哪一行」，并断言**那一行**
（不是断言函数返回值）。跑成功不等于记对了。

### T126 ❌ 「页面自己的状态」不能当权威：刷新一次就再也批准不了那个回合（U19 已修）

**现象**：一个回合真的停在 `waiting_approval`，刷新页面之后那张审批卡变成「已失效」——按钮没了，
于是这个回合永远等不到答复。（U17 引入的"重放后清扫孤儿卡"把自己咬了一口。）

**根因**：清扫用 `surface.running` 判断"谁还活着"，而**刚刷新时页面一个 run 事件都还没收到**，
所以它把每一个待批回合都当成历史残影。页面内存里的东西是缓存，不是事实。

**正解**：向内核要答案 —— 对每张未结算的卡片发一次 `run.status`：
活跃 → 认领它（状态显示等待评审 / 输入条保持"停止"）；终态 → 失效；**问不到就什么都不做**
（宁可留一张能点的卡，也不要错杀）。`expireOrphanApprovals` 现在就是这么写的。

**别再踩**：任何"这条记录还算不算数"的判断，唯一权威是**存了它的人**。页面的瞬时状态只能用来
画界面，不能用来下结论。

### T127 ❌ 逐段渲染 + 渲染器自己清空宿主 = 每条回答只剩最后一段（U20 已修）

**现象**：真实回答 2156 字，页面上只剩 `结构。`；1957 字只剩 `链接状态。`。**数据库是完整的**，
只有页面错，而且错得像模型在说胡话——用户以为模型坏了。

**根因**：两步叠加。

1. `body_model` 不只按 ``` 围栏分段，**行内 `` `code` `` 也分**——一条 2156 字的技术回答有
   **243 段**；
2. U17 的 Markdown 路径对**每个文本段**调一次渲染器，而 `u04RenderMarkdown` 的第一行是
   `host.textContent = ""`。于是每段都把前面擦掉，最后只剩最后一段。

**正解（U20）**：
- 渲染器先渲染到**游离节点**，再把子节点搬进宿主 —— 语义是"追加一段"，不是"重画整条"；
- **没有 chip 要插的时候，整条正文一次渲染**（`dropMarkerText(raw)`）。逐段渲染还有一个视觉
  副作用：行内 code 会把一句话切成三段独立的块。只有带 mention 的消息才走分段路径，因为
  chip 的位置只有分段模型知道。

**别再踩**：① 任何"逐段渲染"都必须确认渲染器不会重置宿主；② 分段模型的分段粒度是**行内**
级别，不要假设"段 = 段落"；③ 一条"回答变短了"的 bug 要先查**数据库里是不是完整的**——
它比你以为的更容易是渲染问题，而不是数据问题。

### T128 ⚠️ 「接口没有这个操作」和「这个操作没声明能力」是两件事（G08 差点按前者设计）

**现象/需求**：M5 计划把 `U31`（远端 PR 评审）挂在「适配器接口表达不了它」这一类，理由是
`submit_review` 在 G01 就冻结在 `RemoteAdapter` 上了 —— 只是 GitHub 从不声明 `review` 能力，
所以调用一律 `forbidden`。按「接口缺一个操作」去设计，会顺手加一个重复的写口（或一个
`supports_review` 布尔），把真正的缺口（**实现** + **能力声明**）留在原地。

**正解**：先 `grep` 接口再改规格。`submit_review` / `ReviewEvent` / `Capability.REVIEW` 都在，
缺的是三件别的事：GitHub 的实现、平台集合里的声明、以及一个页面能直接拿来建对话框的入参对象
（`ReviewSubmission`）。因此 G08 的「新能力」只有 `forks_read` 是真新字面量；计划里写的
`REVIEW_WRITE` 落成 `review` 的**同值枚举别名**（`Capability.REVIEW_WRITE is Capability.REVIEW`），
一个位两个名字 —— 页面查一个、适配器守另一个的那类分歧因此不可能发生。

**别再踩**：改「缺什么」之前先问三句：名字在不在？实现在不在？能力位声明在不在？三者混成一句
「接口不支持」，就会写出第二套开关或第二套错误词汇。

### T129 ⚠️ markdown 里的 Python 代码块也在 format 门禁里（`ruff format --check .`）

**现象**：`docs/design/issues/G08-adapter-surface.md` 里贴了两段 `python` 代码块（dataclass 与
enum 形状，给人读的）。提交被 pre-commit 拦下：`ruff format --check` 要求把块里
`id: str          # 注释` 这类人工对齐改成它的标准形状 —— 规格文档的代码块也是被格式化的代码。

**正解**：改完任何含 ```` ```python ```` 块的 `.md` 就跑一次
`uv run ruff format <file.md>`（它会就地重排块内代码并补空行）。想保留列对齐就别写 python 语言
标记；只要标了 `python`，它就是代码，不是正文。

**别再踩**：规格里贴「将来要写的形状」时，贴的是真代码 —— 门禁会当它跑。先
`uv run ruff format` 再提交，比在 pre-commit 上跟它拉锯快。

### T130 ❌ 「代码前移一行」= 所有 `file.py:NNN` 引用与符号表全部失效（U21a 踩到）

**现象**：v14 的迁移函数按纪律插在 `_MIGRATIONS` 之前（约第 1882 行），并在文件头多写了两行
注释。改完代码跑 `scripts/check.sh fast`：lint/format/types/layers 全绿，`docs` 门禁报 **118 条**
失败——`03-modules/storage-db.md` 的符号表 **96 行**行号失效，`04-capabilities.md` /
`V09-workspace-plan.md` 的行内引用落在空行/标点上。

**根因**：符号表与行内引用存的是**绝对行号**。插入点之前的引用不动，之后的全部平移；而
`gate-docs.py` 的符号表判据是「那一行里出现这个符号名」，精确到行号——平移一行就够让它红。
更阴的是**行内引用**只要求「落在一个非空、非纯标点的行上」：大部分平移后的引用落在别的代码
上，门禁**照样绿**，但文档已经在指着另一行——这类"绿着的错"比红更难发现。

**正解**：改完 `src/` 后按**旧→新行号映射**重编号，不要只修门禁报出来的那几条：

- `python scripts/docfix.py tables` 会重算 `03-modules/README.md` 的行数表与能解析的符号表行号；
- 行内引用按 `scripts/docfix.py refs`（sidecar 锚点）重解析——它要求 sidecar 是新鲜的，所以先
  在**门禁绿的树**上 `python scripts/docfix.py seed`；
- 没有 sidecar 时，用 `git show HEAD:<file>` 与工作树做 `difflib` 行映射，把
  `path:NNN`、`NNN-MMM` 与符号表的行号列一起平移；只在失败消息里改数字会留下一堆"指错但绿"的引用。

**别再踩**：判断"文档要不要动"不能看门禁红不红——门禁只证明那行存在。任何在既有文件**中间**
插入代码的切片，都要把 **符号表 + 行内引用 + README 行数表**三样一起重算。
