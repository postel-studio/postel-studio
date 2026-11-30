# 03 · logging — `src/postel_studio/logging.py`

> 层 L0 · 134 行 · 上游：[模块索引](README.md) · 规格：[S19 D4/D5](../../design/issues/S19-doctor.md) · 相关：[server](server.md) · [diagnostics](diagnostics.md) · [05-security §4.1](../../design/05-security.md)

## 职责

日志落盘的两件硬事，都**不知道状态根在哪**（目录由调用方传进来）：

1. **按大小轮转**（1 MiB × 3），且**轮转出来的新文件也是 `0600`**；
2. **凭据脱敏**（令牌形态 + `token=` 这类赋值），替换成**定长** `…<REDACTED>`。

不 import `storage/paths.py`：两个权限常量（`DIR_MODE` / `FILE_MODE`）与那边各有一份，
靠 `test_log_modes_match_state_root_modes` 对账——同层不互相 import 是 `02-layers §3` 的纪律，
而常量漂移是可以用测试挡住的（下面「为什么不复用」有完整理由）。

## 符号表

| 符号 | 行 | 做什么 | 谁在用 |
|---|---|---|---|
| `DIR_MODE` / `FILE_MODE` | 29 / 30 | `0700` / `0600`（与 `paths.py` 的两个常量相等，测试对账） | 本模块 |
| `MAX_BYTES` / `BACKUP_COUNT` | 33 / 34 | 轮转阈值与备份数（1 MiB × 3） | `open_log`、`api/server.py` 的 `log_config` |
| `REDACTED` | 45 | 定长替换串；**长度泛化**靠它就是定长 | `redact` |
| `_TOKEN` | 48 | `ghp_` / `github_pat_` / `pypi-` / `sk-` / `AKIA` 五种形态 | `redact` |
| `_BEARER` | 57 | `Bearer <值>`：先擦这条，否则只擦掉 "Bearer" 三个词 | `redact` |
| `_ASSIGNMENT` | 59 | `ticket=` / `token=` / `password=` / `secret=` / `authorization:` 的**取值** | `redact` |
| `redact(text)` | 64 | 上面三条按序擦；幂等 | `RedactingFormatter`、测试 |
| `RedactingFormatter` | 75 | `format()` 产物过一遍 `redact()` | `open_log`、`server.log_config`（dictConfig 里用 `()` 指向它） |
| `prepare_dir(dir)` | 86 | 建目录并收紧 `0700`；失败抛 `OSError` 给调用方决定 | `open_log`、`prepare_file` |
| `_touch_private(path)` | 94 | `O_CREAT` 出文件并 `chmod 0600`（已存在也收紧） | `prepare_file`、`SecureRotatingFileHandler._open` |
| `prepare_file(path)` | 102 | 目录 `0700` + 文件 `0600`，**在接 handler 之前**验证「建得出来」 | `open_log`、`server._prepare_kernel_log` |
| `SecureRotatingFileHandler` | 114 | 重写 `_open`：先 `_touch_private` 再交给父类 | `open_log`、dictConfig 的 `class` |
| `open_log(path, …)` | 128 | 组装上面几件：目录 0700 + 文件 0600 + 脱敏 formatter | `diagnostics._log_run` |

## 关键决策与理由

### 为什么要重写 `_open`（而不是只在 `open_log` 里 `chmod` 一次）

`RotatingFileHandler` 滚动时会 `close()` 再 `open()` 新文件，权限由 `umask` 决定。
本机实测（`umask 002`）：用父类时**三份文件全是 `0664`**——连第一份都不是 `0600`，因为
`FileHandler` 自己 `open("a")` 就按 umask 建文件（`umask 022` 的机器上是 `0644`）。只在外面
`chmod` 一次的话，第一次轮转就把权限丢了，而且「日志泄漏」只在出事那天才暴露。

`_open` 里先 `_touch_private()`（`os.open(..., 0o600)` + `chmod` 兜底，上一次轮转留下的旧文件
可能是 0644），再 `super()._open()`：父类看到文件已存在，只负责打开，不再创建。

同一段逻辑也是 `prepare_file()`：`serve` 在 `uvicorn.Config` **之前**用它探一次「这个文件到底
建不建得出来」。不做这一步的话，`dictConfig` 在 `Config.__init__` 里抛
`ValueError: Unable to configure handler 'file'`，内核带 traceback 退出——一个诊断功能把
产品弄挂了（S19 D4 明确禁止，`test_kernel_starts_even_when_the_log_file_is_unusable` 守着）。

### 为什么脱敏挂在 formatter 而不挂在 handler

handler 决定「往哪写」，formatter 决定「这一行长什么样」。脱敏属于后者，挂在 formatter 上
就自动覆盖任何 handler（终端 / 文件 / dictConfig 里那个 `file`）——漏一个 handler 就是漏一条
凭据。`redirect_stderr` 之类的外部重定向也一起被覆盖。

### 为什么不复用 `api/errors.message_safe`

两者要擦的东西**不同**（S19 D5）：

| 出口 | 擦什么 | 为什么 |
|---|---|---|
| `errors.message_safe`（帧） | 路径 + 堆栈 + 凭据 | 帧会被贴进截图 / devtools，用户不该在别人的屏幕里看到自己的路径 |
| `redact`（日志文件） | 只擦凭据 | 日志里没有路径就排不动障；文件在用户自己的 `0700` 目录里，`0600` |

合成一份的两种结果都不对：要么日志丢掉路径（排障变瞎），要么帧把路径漏出去。
两份各有测试守住；S18 的 `message_safe` 与 S19 的 `redact` 都不许删。

### 为什么 `_ASSIGNMENT` 保留键名

`token=…<REDACTED>` 比 `…<REDACTED>` 多留了四个字符，但排障时需要知道**是哪个字段**被擦了
（「是 ticket 还是 password？」）。键名不是凭据。

## 修改须知

- 加一种令牌形态：改 `_TOKEN`，并在 `tests/test_doctor.py::test_credentials_are_redacted`
  的参数表里加一条——**必须是「裸露在行里」的写法**，不能只写 `token=<值>`：
  赋值规则会替令牌正则挡住注入，测试就变成假的了（S19 的反向注入 #1 正是这么发现的）。
- 改轮转参数：`MAX_BYTES` / `BACKUP_COUNT` 会被 `server.log_config` 读走，不用改第二处。
- **不要**在这里 import `storage.paths`（同层）或任何上层模块（分层门禁会拦）。

## 测试

| 守什么 | 在哪 |
|---|---|
| 五种令牌形态被擦、`Bearer` 取值被擦、幂等 | `tests/test_doctor.py::test_credentials_are_redacted` / `::test_bearer_value_is_redacted` / `::test_redaction_is_idempotent` |
| 长度泛化（两段输出逐字节相同） | `::test_redaction_hides_the_length` |
| 目录 `0700`、文件 `0600`、轮转后仍是 `0600` | `::test_log_file_and_dir_are_private` / `::test_rotation_keeps_private_modes` |
| 两个权限常量与 `paths.py` 不漂 | `::test_log_modes_match_state_root_modes` |
| 日志文件建不出来时 `server._prepare_kernel_log()` 返回 `None`（内核据此退化） | `::test_prepare_kernel_log_gives_up_when_the_file_cannot_be_created` |
| 反向注入（删令牌正则 / 轮转 handler 交回父类） | `tests/test_reverse_checks.py` 的 S19 #1 / #2 |
