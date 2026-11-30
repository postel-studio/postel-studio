# S19 · 一条命令自检

> **A03 历史标记（2026-11-30）**：本规格是当时切片的**决策与实测记录**，其中出现的 ACP /
> `opencode acp` / 握手 / `POSTEL_ACP_COMMAND` 都是**当时**的路径。A01 已删除 ACP
> 客户端与会话工厂（现在派活走进程内的原生 runtime：`runner.py` + `runtime/loop.py`），
> 因此下文不能再被当作现状读。现行契约：[07 §4.11](../07-api-contract.md)、
> [02-architecture §6.1](../02-architecture.md)；删除记录：[A01](A01-acp-removal.md)。

- **里程碑** M3 · **预计** 3h · **依赖** S1 · **优先级** P2
- **用户路径**：跑 `postel-studio doctor` → 看到内核/端口/DB/git/Agent 各项 ✓ 或 ✗ 与修复建议

## 背景

常驻进程出问题时，用户不该翻源码。这一刀给一个**只读**的自检出口。

## 验收标准

1. 输出：内核是否存活、端口、`POSTEL_HOME`、SQLite 可写、git 可用、Agent 探测结果。
2. 每项给出 `ok / warn / fail` 与一句修复建议。
3. 日志写入 `~/.postel/logs/`，按大小轮转。
4. 日志中的 token 被脱敏（含长度泛化）。
5. `doctor` **只读**：运行前后 `state.db` 与配置均不变。
6. 离线可用（不依赖网络）。

## 涉及文件

- `src/postel_studio/diagnostics.py`（新建）
- `src/postel_studio/logging.py`（新建，轮转与脱敏）
- `src/postel_studio/__init__.py`（加 `doctor` 子命令）
- `src/postel_studio/api/server.py`（`log_config(log_file=None)` + 内核日志装配，D6）
- `src/postel_studio/storage/paths.py`（`logs_dir()`，状态根布局的事实源）
- `scripts/gate-layers.py`（登记两个新模块的层与禁止边）
- `tests/test_doctor.py`（新建）、`tests/test_reverse_checks.py`、`tests/test_server_boot.py`、`tests/test_bind.py`
- 文档：`docs/codemap/*`、`docs/design/02-architecture.md`、`05-security.md`、`README.md`

## 测试要求

- 断言输出含全部检查项。
- 脱敏：构造含 `ghp_` / `pypi-` 的日志行，断言被替换且长度也被隐藏。
- 断言命令前后 `state.db` 的 mtime 与内容哈希不变。

## 禁止事项

- 不得在 `doctor` 中执行会改动状态的命令。
- 不得把凭据原样写入日志。
- 不得依赖网络。

---

## 裁决 D1…D9（写完即契约，实现者不得自改）

### D1 九个检查项，顺序固定，状态只有三档

`diagnostics.CHECKS` 是**有序**元组，输出顺序即元组顺序（用户按位置记，别让两版顺序不同）。

| # | key | 标题 | `ok` | `warn` | `fail` |
|---|---|---|---|---|---|
| 1 | `state` | 状态根 | 存在、是目录、`0700` | 不存在（还没跑过内核）/ 权限含组或其他位 / 自己缺 `rwx`（如 `0500`） | 路径存在但**不是目录** |
| 2 | `kernel` | 内核 | 锁里的 pid 存活且与 `server.json` 一致 | 没有锁（未运行）/ 陈旧锁（pid 已死）/ 有活 pid 但没有 `server.json` | — |
| 3 | `port` | 端口 | `server.json` 的端口**能连上** | 没有 `server.json` / `server.json` 坏 | 有 `server.json` 但连不上（内核崩了）/ `host` 不是回环（文件被改过，不拨号） |
| 4 | `db` | 数据库 | 以只读方式打得开、`user_version` ≤ 代码的 `SCHEMA_VERSION`、文件与目录都可写 | `state.db` 还不存在（首次绑定才建）/ 版本比代码旧（下次 `serve` 会迁移）/ **正被内核占用（locked / busy）** | 打不开（损坏 / 不是 SQLite）/ 版本比代码**新** |
| 5 | `repos` | 仓库 | 全部绑定路径都在磁盘上、都不是「`.git` 是文件」的路径、没有孤儿工作区目录 | 一个都没绑 / 有路径已不存在（U14）/ 有链接工作区或子模块（U13）/ 有孤儿目录 / **库正被占用** | 读不出 `repos` 表 |
| 6 | `git` | git | `git --version` 成功 | — | `PATH` 上找不到 / 起不来（超时或非零退出） |
| 7 | `agent` | Agent | 至少一条登记通道的可执行文件在 `PATH` 上 | 全部不可用 | `POSTEL_ACP_COMMAND` 读不懂（S9 D2 fail-closed：派活必失败） |
| 8 | `logs` | 日志 | 目录存在且可写 | 目录还不存在（状态根在 → 本次运行结束时创建；状态根不在 → 不建，也不许承诺会建） | 存在但不可写 |
| 9 | `env` | `.env` 权限 | 当前目录没有 `.env`，或权限不含组/其他位 | `.env` 对组或其他用户可读 | — |

**为什么内核没跑是 `warn` 而不是 `fail`**：全新安装跑一次 doctor，内核本来就还没起。
`fail` 的定义收窄成「**这台机器上有东西坏了**」，否则 doctor 在第一次使用时就报错退出，
用户学到的教训是「别信这个命令」。

### D2 「只读」的边界写在矩阵里，不靠自觉

**不许用 `storage.db.RepoStore`**：它构造时走 `open_state_db` → `mkdir` + `migrate`，
等于「看一眼顺便把库升级了」。所有读都用 `file:…?mode=ro` 自己开连接，`repos` 那一项也只
`SELECT repo_id, path`（不复制 `_COLUMNS` 的语义，只取自检需要的两列）。

| 路径 | doctor 允许做什么 |
|---|---|
| `state.db` | 用 `file:…?mode=ro` **只读**打开 + `PRAGMA user_version`；可写性用 `os.access` 查权限位，**不做写入探针** |
| `server.json` / `kernel.lock` / `token` | 只读；坏 JSON 按「没有」处理（与 `paths.read_server_info` 同一纪律） |
| `bots/` | 完全不碰（连枚举都不做） |
| `worktrees/` | 只枚举**目录名**（不读任何文件），用于数孤儿目录 |
| `logs/doctor.log` | **唯一的写入**：一行摘要，仅当状态根已存在 |
| 状态根本身 | **绝不创建**（状态根不存在时连 `logs/` 也不建，日志只去 stderr） |

`db` 项的可写性判据因此是「文件 `W_OK` + 目录 `W_OK`」：SQLite 要写 `-journal`/`-wal`
得先能建文件，这两条是它的**前置条件**；真去写一次就等于改了用户数据，与本刀的承诺冲突。
规格要求「SQLite 可写」，这里答的是**可写的前置条件全部满足**，`detail` 里把两件事分开写，
不合并成一个含糊的「可写」。

**「锁」不是「坏」**：`mode=ro` 的读连接撞上内核的写事务时，`timeout=1.0` 之后抛
`database is locked`。这一支报 `warn` 且**不许**建议删库——库是好的，只是忙；把「忙」说成
「坏」会让用户删掉一份健康的 `state.db`。`db` 与 `repos` 各开一个连接，**两处都要判**：
只修一处的话，一次「内核正在派活」仍会让另一项 fail、退出码变成 1。

### D3 退出码：只由 `fail` 决定

| 码 | 含义 |
|---|---|
| `0` | 没有 `fail`（有 `warn` 也算 0） |
| `1` | 至少一个 `fail` |
| `2` | 参数错误（argparse 自己的路径） |

理由同 D1：`warn` 是「正常但没启用」，不该让 `doctor && …` 这类脚本断掉。`fail` 是
「现在跑也跑不起来」，必须能被 `set -e` 拦住。

### D4 日志：`logs/` 下两个文件，1 MiB × 3 备份

| 文件 | 谁写 | 内容 |
|---|---|---|
| `<root>/logs/kernel.log` | `serve` | uvicorn 与 `postel_studio.*` 的日志行 |
| `<root>/logs/doctor.log` | `doctor` | 每次运行一行摘要（各项计数 + 状态根） |

- 目录 `0700`、文件 `0600`（05 §4.1；`umask` 022 下默认是 `0755/0644`，必须显式收紧，T38）。
- 轮转 `maxBytes=1 MiB`、`backupCount=3`；**轮转出来的新文件仍是 `0600`**——`RotatingFileHandler`
  滚动后重新 `open()` 用的是 `umask` 缺省，所以用子类先 `O_CREAT` 0600 再交给父类，
  否则「日志泄漏」只会在出事那天才暴露（第一次写得干干净净，轮转一次就变 0644）。
- 目录建不出来（只读盘 / 权限不对）时：`doctor` 退化到只写 stderr，`serve` 打印一行警告后
  **照常起内核**——诊断能力缺失不该让产品或内核起不来。
- **这条要求在 `serve` 里必须前置探测文件、不能只 `mkdir` 目录**：`file` handler 是在
  `uvicorn.Config(...)` 的 `dictConfig` 阶段实例化的，那一步建不出来会抛
  `ValueError: Unable to configure handler 'file'`，内核带 traceback 退出（实测：把
  `logs/kernel.log` 预先建成目录即可复现）。所以 `_prepare_kernel_log()` 用
  `logging.prepare_file()` 真的把文件建一次，失败返回 `None`。

### D5 脱敏：只擦凭据，不擦路径

`logging.redact(text)`：

- 凭据形态（05 §4.2 的四个 + `github_pat_`）：`ghp_`(30+) / `github_pat_`(20+) /
  `pypi-`(40+) / `sk-`(20+) / `AKIA`(16 位大写字母或数字) → 替换成定长 `…<REDACTED>`；
- 赋值形态：`ticket=` / `token=` / `password=` / `secret=` / `Authorization: Bearer …` 的**取值** → `…<REDACTED>`。

**替换成定长串**是「长度泛化」的落地方式：两个长度不同的令牌脱敏后输出**逐字节相同**，
攻击者无法从日志长度反推令牌长度（这是规格第 4 条的判定，测试按这个断言）。

**不擦绝对路径与堆栈**——这与 S18 的 `errors.message_safe` 分工不同，两条都保留：

| 出口 | 擦什么 | 为什么 |
|---|---|---|
| `api/errors.message_safe`（帧） | 路径 + 堆栈 + 凭据 | 帧会被贴进截图 / devtools，用户不该看到自己的路径 |
| `logging.redact`（日志文件） | 只擦凭据 | 没有路径就没法排障；文件本来就在用户自己的 `0700` 目录里 |

两处**不共用一份正则**，因为要擦的东西不同；各自有测试守住，别为了「去重」把它们合并。

### D6 内核日志接进 uvicorn 的 dictConfig，默认不接

`server.log_config(log_file: Path | None = None)`：**默认 `None` 与今天逐字节相同**（既有测试
与 `test_gateway*` 不受影响），传了路径才多一个 `file` handler，挂在 `postel_studio` 与
`uvicorn.error` 两支上。

不能写成「总是加文件 handler」：`log_config()` 被 `test_server_boot` 当作纯函数用，
凭空多一个 handler 会让测试往真实 `$HOME` 写文件——S1 的红线。

### D7 Agent 只做静态探测，不握手

`registry.is_available(command)`（`shutil.which`）就够回答「装了没」。不调
`agent.capabilities`：那是 30 秒超时、会起第三方进程的路径（S9 D4 的同一裁决），
`doctor` 必须秒回。握手失败与「没装」是两件事，`doctor` 只说后者。

### D8 `.env` 权限（05 §4.2 要求 doctor 必须报警）

只看**当前工作目录**的 `.env`（用户在哪跑就查哪，不遍历仓库）。POSIX 上判 `mode & 0o077`；
Windows 上跳过（权限位语义不同，判了也是假答案）。

### D9 不新增帧方法 / 错误码 / 依赖

`doctor` 是 CLI 面，不经 WebSocket，`07-api-contract` 一个字都不改。全部用标准库
（`sqlite3` / `socket` / `subprocess` / `logging.handlers`）。

---

## 边界矩阵（D1 的判据从这些状态里来，不是从 happy path）

| 实体 | 必须覆盖的状态 | 覆盖它的测试 |
|---|---|---|
| 状态根 | 不存在 / `0700` / `0755` / `0500` / **是文件不是目录** | `test_doctor_does_not_create_state_root`、`test_state_root_permissions`、`test_state_root_without_owner_write_is_warn` |
| 内核 | 无锁 / 陈旧锁（pid 已死） / 活 pid + `server.json` / 坏锁 JSON | `test_warns_when_kernel_not_running`、`test_reports_alive_kernel` |
| 端口 | 无 `server.json` / 端口能连 / 端口连不上 / 坏 JSON | `test_fails_when_server_json_port_is_closed` |
| `state.db` | 不存在 / v6 / 版本比代码新 / 不是 SQLite 文件 / 被写事务锁住 | `test_reports_schema_version`、`test_fails_on_newer_schema`、`test_fails_on_corrupt_db`、`test_locked_db_is_warn_and_never_suggests_deleting` |
| git | 在 `PATH` / 不在 / 在但执行失败 | `test_fails_without_git` |
| Agent | 通道可执行 / 不可执行 / 覆盖坏 JSON | `test_warns_without_agent`、`test_fails_on_broken_agent_override` |
| 日志 | 目录不存在（状态根在 / 不在）/ 存在 / 不可写 / 轮转 | `test_rotation_keeps_private_modes`、`test_doctor_logs_one_line`、`test_logs_message_does_not_promise_creation_without_a_state_root` |
| 内核日志 | 文件可建 / 不可建（同名目录占位） | `test_prepare_kernel_log_gives_up_when_the_file_cannot_be_created`、`test_kernel_starts_even_when_the_log_file_is_unusable` |
| 绑定关系 | 没库 / 空表 / 路径还在 / 路径没了（U14）/ 链接工作区（U13）/ 孤儿目录 | `test_repos_*` 五个用例 |
| `user_version` | v1（旧）/ v6（当前）/ v99（更新）/ 不是 SQLite | `test_repos_check_does_not_migrate`、`test_fails_on_newer_schema`、`test_fails_on_corrupt_db` |

## 验收 → 测试映射

| 验收 | 测试 |
|---|---|
| 1 · 六类信息都在 | `test_every_check_appears_in_output`（九项标题逐条断言） |
| 2 · `ok/warn/fail` + 修复建议 | `test_warn_and_fail_carry_a_fix`（非 ok 项必须有 `fix`，且文本里出现「修复：」） |
| 3 · 日志落 `logs/` 并轮转 | `test_doctor_logs_one_line`、`test_rotation_keeps_private_modes`、`test_kernel_writes_its_log_file` |
| 4 · token 脱敏 + 长度泛化 | `test_credentials_are_redacted`、`test_redaction_hides_the_length` |
| 5 · 只读 | `test_doctor_is_read_only`（`state.db` / `server.json` / `token` 的 mtime 与 sha256 前后一致）、`test_doctor_does_not_create_state_root` |
| 6 · 离线 | 代码里没有任何出网调用；`port` 只连 `127.0.0.1`（`test_port_check_only_dials_loopback` 用真 socket 断言） |

## 可执行证据（写规格时作者必须自己跑过）

```bash
# 1) 空状态根：不建目录、九项齐全、退出码 0（没有 fail）
HOME=/tmp/s19probe POSTEL_HOME=/tmp/s19probe/state uv run postel-studio doctor; echo "rc=$?"
# 实测（0.1.2）：
#   ⚠ warn · 日志 — /tmp/s19probe/state/logs 还不存在（状态根还没建）
#           修复：跑一次 postel-studio serve：它会建状态根与 logs/（doctor 自己不建）
#   3 项 ok · 6 项 warn · 0 项 fail      rc=0
ls /tmp/s19probe/state 2>&1        # 期望：No such file or directory（绝不创建）

# 2) 只读证明：跑前跑后哈希一致
uv run python - <<'PY'
from postel_studio.storage import db, paths
from postel_studio import main
import hashlib, os
root = paths.ensure_state_root()
store = db.RepoStore(root / "state.db"); store.close()
before = (os.stat(root / "state.db").st_mtime_ns, hashlib.sha256((root / "state.db").read_bytes()).hexdigest())
main(["doctor"])
after = (os.stat(root / "state.db").st_mtime_ns, hashlib.sha256((root / "state.db").read_bytes()).hexdigest())
print("unchanged", before == after)
PY
# 期望：unchanged True

# 3) 日志文件不可建时内核照起（D4）
mkdir -p /tmp/s19bad/state/logs/kernel.log      # 用同名目录占住
HOME=/tmp/s19bad POSTEL_HOME=/tmp/s19bad/state uv run postel-studio serve --port 0 &
# 实测：打印「警告：日志不可用（IsADirectoryError），本次只输出到终端」，/api/health 仍 200

# 4) 脱敏长度泛化
uv run python -c "from postel_studio.logging import redact; print(redact('a ghp_'+'x'*30+' b'), '|', redact('a ghp_'+'y'*40+' b'))"
# 期望：两段输出逐字节相同（…<REDACTED> 定长）
```

> 第 2 条里的 `RepoStore(...)` 只是**造一个真实的 v6 库**；建造动作发生在测量之前，
> 不在 `doctor` 里（D2）。

## `src/` 预算（04 §1.1，上限 12 文件 / 1000 行）

| 文件 | 预计新增 | 说明 |
|---|---|---|
| `diagnostics.py` | ~280（实际 **+641**） | 九项检查 + 渲染 + 一行日志；估值偏保守，见下 |
| `logging.py` | ~120（实际 **+134**） | `redact` + 定长替换 + 0600 轮转 handler |
| `__init__.py` | ~8（实际 **+11 −1**） | `doctor` 子命令（函数内 import，与 `serve` 同款） |
| `api/server.py` | ~25（实际 **+110 −44**） | `log_config(log_file=None)` + 装配（D6）；**大半是缩进**：整段启动挪进 `try`（EINTR 收口），逻辑只多了「探测日志文件」与两处判空 |
| `storage/paths.py` | ~6（实际 **+8**） | `logs_dir()`（状态根布局的事实源） |
| 合计 | ~440 / 5 文件（实际 **+904 −45** / 5 文件） | 预算内（上限 12 文件 / 1000 行），余量 96 行 |

> 余量只剩 96 行——下一刀若还要往 `diagnostics.py` 加检查，先把 `render` / `_log_run` 拆出去，
> 或者把检查表按「本机 / 仓库」分组。这一刀不拆的理由见下。

**估值偏差**：`diagnostics.py` 写到 ~620 行，超出 ~280 的估计一倍。超的部分是九项检查各自的
`ok/warn/fail` 文案与修复建议（每一项三种状态 × 一句话），以及模块头的只读矩阵——
按 09 §1.5 的口径这属于「预计超了就先拆」的反面案例：总量仍在 1000 行内，
拆成 `diagnostics/checks.py + render.py` 只会让「加一项检查要改三个文件」，故不拆。
