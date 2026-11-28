# 03 · diagnostics — `src/postel_studio/diagnostics.py`

> 层 L3（CLI 面）· 576 行 · 上游：[模块索引](README.md) · 规格：[S19](../../design/issues/S19-doctor.md) · 相关：[logging](logging.md) · [entry](entry.md) · [paths](paths.md)

## 职责

`postel-studio doctor` 的全部逻辑：九项检查（状态根 / 内核 / 端口 / 数据库 / **仓库** / git /
Agent / 日志 / `.env` 权限）+ 渲染 + 一行日志 + 退出码。

**只读**（S19 D2）。它不建状态根、不写 `state.db`、不碰 `bots/`、不起 Agent
进程、不出网（`port` 只连 `127.0.0.1`）；`worktrees/` 只枚举**目录名**（数孤儿目录）。唯一的写入是状态根**已存在**时往
`logs/doctor.log` 追加一行摘要。

## 符号表

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `OK` / `WARN` / `FAIL` / `SYMBOL` | 40/41/42/43 | 三档状态与对应的符号（`✓` / `⚠` / `✗`） | 全部检查、`render` |
| `SOCKET_TIMEOUT_SECONDS` | 46 | `port` 拨号超时 0.3 秒 | `_dial` |
| `GIT_VERSION_TIMEOUT_SECONDS` | 48 | `git --version` 超时 3 秒 | `check_git` |
| `LOG_NAME` | 49 | `doctor.log` | `_log_run` |
| `LOOPBACK_HOSTS` | 50 | 允许拨号的三个回环写法（05 §1.1） | `check_port` |
| `Check` | 54 | `key / title / status / detail / fix` | 全部检查 |
| `_read_only(path)` | 76 | `file:…?mode=ro` 连接；**所有**读库都走它 | `check_db`、`check_repos` |
| `check_state()` | 91 | 状态根：在不在、是不是目录、`0700` | `CHECKS` |
| `check_kernel()` | 127 | 锁里的 pid 是否存活，且与 `server.json` 一致 | `CHECKS` |
| `check_port()` | 172 | `server.json` 的端口能不能连（只连回环） | `CHECKS` |
| `check_db()` | 221 | `state.db` 只读打开 + `user_version` + 可写前置条件 | `CHECKS` |
| `_orphan_worktree_dirs(repo_ids)` | 282 | `worktrees/` 下不属于任何仓库的目录（只读目录名） | `check_repos` |
| `check_repos()` | 293 | 绑定路径还在不在 / 是不是链接工作区 / 有没有孤儿目录 | `CHECKS` |
| `check_git()` | 350 | `git --version`（字面数组、无 shell、有超时） | `CHECKS` |
| `check_agent()` | 400 | 登记通道的可执行文件在不在 `PATH`（不握手） | `CHECKS` |
| `check_logs()` | 440 | `logs/` 在不在、写不写得动、多大 | `CHECKS` |
| `check_env()` | 466 | 当前目录 `.env` 的权限位（05 §4.2 要求报警） | `CHECKS` |
| `CHECKS` | 485 | 九项**有序**元组：输出顺序就是它 | `collect`、测试 |
| `render(checks, root)` | 503 | 人读输出（每行带 `ok/warn/fail` 字样，脚本也能 grep） | `run` |
| `_summary(checks)` | 518 | 一行摘要（`9 项（5 ok / 3 warn / 1 fail）`） | `_log_run` |
| `_log_run(checks, root)` | 523 | 追加一行到 `logs/doctor.log`；状态根不存在就什么都不做 | `run` |
| `collect()` | 551 | 跑完九项；单项抛异常时**只**把那一项标 FAIL | `run`、测试 |
| `run(stream=None)` | 570 | 打印 + 落日志 + 返回退出码（0 / 1） | `__init__.main`、测试 |

## 关键决策与理由

### 为什么 `fail` 只覆盖「这台机器上有东西坏了」

全新安装第一次跑 `doctor` 时，内核没起、库没建、日志目录没有——这些都是**正常的**。
把它们报成 `fail` 会让第一次使用就是「退出码 1」，用户学到的教训是「别信这个命令」。
所以：

- `warn` = 现在没启用 / 还没建（`doctor` 退出码仍是 0）；
- `fail` = 现在跑也跑不起来（git 没了、库打不开、`server.json` 指向一个死端口）。

退出码只由 `fail` 决定（D3），`doctor && do-something` 因此才不会在健康机器上断掉。

### 为什么「SQLite 可写」不真去写一次

规格要求「SQLite 可写」，而验收 5 要求「运行前后 `state.db` 不变」。两条同时成立的做法只有
一种：**查可写的前置条件，不写**。所以 `check_db` 报两件事：

- 以 `file:…?mode=ro` 打开并读 `PRAGMA user_version`（真能读出来 = 文件不是垃圾）；
- 文件与**目录**的 `W_OK`（SQLite 要写 journal / wal，得先在同一个目录里建文件）。

`detail` 里把「schema v6」与「可写 / 不可写」分开写，不合并成一个含糊的「可写」。

### 为什么读库不能用 `RepoStore`

`storage.db.RepoStore(...)` 的构造函数走 `open_state_db`：`mkdir` + `migrate`。也就是说，
**"打开看一眼"会顺手把库升级到最新 schema**——`doctor` 的只读承诺当场破产，而且升级发生在
用户只想诊断的时候（更别说迁移失败会把一个能用的库留在半路）。

所以本模块自己 `sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)`（`_read_only`），
`repos` 只 `SELECT repo_id, path` 两列。`test_repos_check_does_not_migrate` 把 `user_version`
钉在 1 再跑一次：库还是 1，mtime 与哈希不变；反向注入 S19 #7 把 `_read_only` 换回
`open_state_db`，那条测试立刻变红。

### 为什么「仓库」是第九项（U13 / U14 的到期兑付）

`06-pitfalls` 里两条未决项的「到期切片」都写着 S19，指望的就是 doctor 如实报告：

- **U13**：绑定路径是 git **链接工作区**时，左栏的「默认分支」是那条工作区自己的分支。
  `doctor` 改不了展示语义，但能指出「这个路径是链接工作区」；
- **U14**：仓库移动后重绑会留一条指不到盘的行（`repo_id` 是路径哈希，`upsert` 认不回来），
  外加 `~/.postel/worktrees/<旧 id>/` 变成孤儿目录。`doctor` 报「N 个路径已不存在」「N 个孤儿
  目录」，并说明 09 §5 不会自动删。

两项都只报 `warn`（页面仍然能用，只是那一条记录是坏的），修法各自留给数据模型与 UI 切片。

### 为什么 `port` 只连回环

`server.json` 是磁盘上的文件，谁都能改。照它的 `host` 拨号等于让一个文件把 doctor 引去连
任意地址（SSRF 的本机版本）。`LOOPBACK_HOSTS` 之外的值直接判 `fail` 且**不拨号**——
内核本来只绑 `127.0.0.1`（05 §1.1），出现别的值就说明文件被改过。

### 为什么 Agent 只做静态探测

`agent.capabilities` 是 30 秒超时、会起第三方进程的路径（S9 D4）。`doctor` 要秒回，
而且「没装」与「装了但握手失败」是两件事，自检只说前者。要握手请去页面上的 Agent 卡片。

### 为什么单项异常只标 FAIL

诊断工具自己崩掉是最糟的结果：用户拿不到任何信息，还不知道是环境坏了还是工具坏了。
`collect()` 捕获每一项的异常并转成 `fail` + 「把这一行贴进 issue」，其余七项照常输出。

### 日志为什么直接 `handler.handle(record)`

不想为了写一行而改全局 logger 的级别 / 传播设置（[entry](entry.md) 的纪律：子命令不要引入
模块级可变状态）。`handler.handle()` 绕过 logger 的级别与过滤器，但**仍走 formatter**——
脱敏照样生效（日志模块的测试断言过这一点）。

## 修改须知

- **加一项检查**：往 `CHECKS` 末尾追加，同时改规格 D1 的表、`TITLES`（`tests/test_doctor.py`）
  与本页符号表。顺序是契约：用户按位置记。
- **改判据**：先改 `docs/design/issues/S19-doctor.md` 的 D1，再改代码——判据散落会让
  `warn` / `fail` 的语义慢慢漂成「看心情」。
- **不要**在这里 import 任何 `api/*` handler：分层门禁拦着，而且 CLI 复用 handler 内的判定
  会把两条用户路径绑死（D9）。
- **不要**为了「顺便修一下」在 doctor 里写任何东西——只读是这一刀唯一的卖点。

## 测试

| 守什么 | 在哪 |
|---|---|
| 八项齐全、非 ok 都有修复建议 | `tests/test_doctor.py::test_every_check_appears_in_output` / `::test_warn_and_fail_carry_a_fix` |
| 只读（`state.db` / `server.json` / `token` 前后一致） | `::test_doctor_is_read_only` |
| 不建状态根、不碰 `bots/` | `::test_doctor_does_not_create_state_root` / `::test_doctor_does_not_touch_bots_or_worktrees` |
| 每项的三档判据（含边界矩阵） | `::test_state_root_*` / `::test_*kernel*` / `::test_*db*` / `::test_fails_without_git` / `::test_*agent*` / `::test_logs_*` / `::test_env_*` |
| 退出码只看 fail | `::test_exit_code_ignores_warns` / `::test_exit_code_is_one_on_fail` |
| 单项异常不拖垮整条命令 | `::test_check_that_raises_does_not_kill_the_command` |
| 仓库：路径还在 / 没了 / 链接工作区 / 孤儿目录 / 空表 | `::test_repos_*`（六个用例） |
| 读库不迁移（`user_version` 不变、mtime 不变） | `::test_repos_check_does_not_migrate` |
| 反向注入（建状态根 / 掉一项 / 碰 db / 不校验回环 / 改用 `open_state_db`） | `tests/test_reverse_checks.py` 的 S19 #3–#7 |
