# 06 · Era 1 · bootstrap, kernel and gates (S1–S8)

> 上游：[06-pitfalls 索引](../06-pitfalls.md) · 相关：[README.md](../README.md)

---

## 启动与退出

### T1 ❌ 装信号处理器之前写 `server.json` → 留下残骸（已修）

**现象**：客户端一看见 `server.json` 就发 SIGTERM，进程直接死，`finally` 不执行，
盘上留 `server.json` + 锁。

**原因**：信号缺失省动作——`SIGTERM` 缺省是直接终止，**不抛异常**，所以 `finally` 不跑。
窗口期实测约 15~20ms。

**已修**：`_install_signal_handlers()` 移到写文件之前（`server.py:278-279`，紧接 `_BUILDING.set()`；`server.json` 在 292 才写），
并加了 `_BUILDING`/`_STOP` 处理「装好处理器但 uvicorn 还没接管」的那段。

**别再踩**：这七步的顺序是硬要求，见 [03/server §顺序](../03-modules/server.md#顺序是有讲究的启动七步不能换)；C01 新增的 ⑤→⑥（迁移 → 就绪标记）见 T60。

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
[`docs/design/issues/C01-kernel-readiness-order.md`](../../design/issues/C01-kernel-readiness-order.md)。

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

**正解**：一次性 ticket（见 [03/gateway §认证](../03-modules/gateway.md#认证一次性-handshake-ticketd1)）。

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

**判断标准**（见 [02-layers §2.1](../02-layers.md#21-两处函数内-import的理由不同不要混为一谈)）：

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
[gitops](../03-modules/gitops.md#写面gitopsworktreespys7)）。`start_point` 只在建分支时使用。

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
