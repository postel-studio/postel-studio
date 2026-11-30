"""日志落盘：按大小轮转 + 凭据脱敏（S19）。

两条约束来自 05-security，改这个文件时当作底线：

1. **凭据绝不进日志**（05 §4.1 / §4.2）。`redact()` 把令牌形态与 `token=` 这类赋值擦成
   **定长**的 `…<REDACTED>`——定长就是「长度泛化」的落地方式：两个长度不同的令牌脱敏后
   逐字节相同，日志长度反推不出令牌长度（S19 D5）。
2. **文件只能自己看得见**（05 §4.1）。目录 `0700`、文件 `0600`，**轮转出来的新文件也是
   `0600`**：父类滚动后用 `open()` 重开，权限由 `umask` 决定（022 → 0644），所以子类先
   `O_CREAT` 到 0600 再交给父类（T38 的同一条教训：`mkdir(mode=…)` 也只管叶子）。

**与 `api/errors.message_safe` 不共用正则**（S19 D5）：那边给用户看帧，要擦路径与堆栈；
这边是给人排障的日志文件，路径必须留着。要擦的东西不同，合成一份只会两边都不对。

**URL userinfo 例外：那一条规则是共享的**（C05 D3）。日志行里的 `https://user:password@host/…`
才是最容易出现的一种泄漏——任何 `logger.info("… %s", url)` 都会把它写进 `logs/kernel.log`，
而密码不是令牌形状。所以 `redact()` 的最后一步调用
`security.redact.strip_url_userinfo`（那条规则的**唯一**实现）。**不**整个换成
`security.redact.redact`：那个脱敏器把裸 40 位十六进制也当令牌，而日志会印 commit sha，
换过去会开始擦 sha。形状集合各留一份是 S19 D5 的理由，规则本身只有一份。
"""

from __future__ import annotations

import logging
import os
import re
from io import TextIOWrapper
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Final

from postel_studio.security.redact import strip_url_userinfo

# 05 §4.1：目录 0700、文件 0600。与 `storage/paths.py` 的两个常量必须相等——那边是状态根
# 布局的事实源，这里不 import 它（同层不互相 import，`02-layers §3`），改由
# `tests/test_doctor.py::test_log_modes_match_state_root_modes` 对账。
DIR_MODE: Final = 0o700
FILE_MODE: Final = 0o600

# S19 D4：1 MiB × 3 份备份。再大的日志没人看，再小会一天滚十次。
MAX_BYTES: Final = 1024 * 1024
BACKUP_COUNT: Final = 3

REDACTED: Final = "…<REDACTED>"

# 05 §4.2 的四个形态 + `github_pat_`（GitHub 的细粒度令牌，同样是可推代码的凭据）。
_TOKEN: Final = re.compile(
    r"ghp_[A-Za-z0-9]{30,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|pypi-[A-Za-z0-9_-]{40,}"
    r"|sk-[A-Za-z0-9]{20,}"
    r"|AKIA[0-9A-Z]{16}"
)
# `Bearer <值>`：先擦这一条，否则 `Authorization: Bearer xxx` 只会把 "Bearer" 三个词擦掉、
# 真正的值留在原地（05 §4.1 举例的那种泄漏）。
_BEARER: Final = re.compile(r"(?i)\bbearer\s+\S+")
# `ticket=` / `token=` / `password=` 的**取值**（键名保留，排障时需要知道是哪个字段）。
_ASSIGNMENT: Final = re.compile(
    r"(?i)\b(ticket|token|password|passwd|secret|authorization)\b(\s*[=:]\s*)(\S+)"
)


def redact(text: str) -> str:
    """把凭据形态擦成定长 `…<REDACTED>`，再丢掉 URL 的 userinfo（C05 D3）。

    幂等：擦过的文本再擦一遍不变——`strip_url_userinfo` 对已经无 userinfo 的 URL 原样返回。
    最后一步用共享实现（`security.redact.strip_url_userinfo`），不是第二份正则。
    """
    text = _TOKEN.sub(REDACTED, text)
    text = _BEARER.sub(REDACTED, text)
    return strip_url_userinfo(_ASSIGNMENT.sub(rf"\1\2{REDACTED}", text))


class RedactingFormatter(logging.Formatter):
    """`format()` 的产物统一过一遍 `redact()`。

    放在 formatter 而不是 handler：handler 只负责往哪写，格式化是「这一行长什么样」，
    脱敏属于后者。挂在 formatter 上，任何 handler（文件 / stderr）都自动带上。
    """

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def prepare_dir(directory: Path) -> Path:
    """建目录并收紧到 `0700`（已存在也收紧），返回它。失败抛 `OSError` 给调用方决定。"""
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        directory.chmod(DIR_MODE)
    return directory


def _touch_private(path: Path) -> None:
    """把文件建出来（或收紧已有文件）到 `0600`。父目录得先由 `prepare_dir` 建好。"""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, FILE_MODE)
    os.close(fd)
    if os.name == "posix":
        path.chmod(FILE_MODE)


def prepare_file(path: Path) -> Path:
    """建日志文件并确保 `0600`，返回它。失败抛 `OSError`。

    存在的意义是**在接 handler 之前**回答「这个文件到底建不建得出来」：`serve` 用它做
    前置探测，建不出来就退回终端输出，而不是让 `dictConfig` 在 `uvicorn.Config` 里抛
    `ValueError: Unable to configure handler 'file'` 把内核带走（S19 D4）。
    """
    prepare_dir(path.parent)
    _touch_private(path)
    return path


class SecureRotatingFileHandler(RotatingFileHandler):
    """轮转后仍建 `0600` 的轮转文件 handler。

    父类 `doRollover` 之后用 `open()` 重开新文件——权限由 `umask` 决定（022 → `0644`）。
    于是一份日志**第一次写得干干净净，轮转一次就变成全组可读**，而且只在出事那天才暴露。
    修法：重写 `_open`，先 `O_CREAT` + `0600` 把文件建出来（已存在时 `chmod` 兜底，
    上一次轮转留下的旧文件可能是 0644），再交给父类打开。
    """

    def _open(self) -> TextIOWrapper[Any]:
        _touch_private(Path(self.baseFilename))
        return super()._open()


def open_log(
    path: Path,
    *,
    max_bytes: int = MAX_BYTES,
    backup_count: int = BACKUP_COUNT,
) -> logging.Handler:
    """建一个 `0600` 的轮转文件 handler（父目录 `0700`）。调用方负责 `addHandler` / 关闭。

    `max_bytes=0` 表示不轮转（`RotatingFileHandler` 的原义，测试用它造小文件）。
    建不出来抛 `OSError`：要不要退化到 stderr 由调用方决定（D4：诊断能力缺失不该让内核起不来）。
    """
    prepare_dir(path.parent)
    handler = SecureRotatingFileHandler(
        path,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    return handler
