"""U22 · 导入智能体：**只读**一个本地目录里的 charter，并给出这次导入的确定答案。

这个模块回答三个问题，且在写任何东西之前就把它们答完（规格
`docs/design/issues/U22-import-agent.md` §2）：

1. **源是什么**：`<dir>/charter.md`，没有时退回 `<dir>/AGENTS.md`（与 `memory/inject` 读仓库
   上下文用的是同一个回退名）。两者都没有、目录不存在、不是目录、读不了、不是 UTF-8、为空、
   超过 256 KiB——都是**有文案的拒绝**，绝不截断、绝不猜。
2. **叫什么**：目录 basename → `NFKC` + 小写 + 非 `[a-z0-9]` 折叠成 `-` + 收边，再套
   `domain.models.BOT_NAME_RE`（本产品唯一的名字规则）。数字开头补 `bot-`；塌成空串
   （例如纯中文目录名）就拒绝——不发明音译。撞名按 `-2`/`-3` 递增，比较时**大小写不敏感**且
   **算上墓碑**（删掉的 Bot 仍然占着名字，doc 14 §5.1 第 4 条）。
3. **多大**：`MAX_CHARTER_BYTES`。charter 会进每次 run 的系统提示词（`api/runs.py`），静默
   截断会让 Bot 以为自己的人格在句子中间结束，所以超限是拒绝而不是裁剪。

**本模块不写盘、不建 Bot、不认识帧。** 写路径在 `api/import_rpc.py`：它拿这里的
`ImportSource` 去建记忆空间、原子写 charter、最后才落 `bots` 行（规格 D4 的顺序）。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from postel_studio.domain.models import bot_name_ok

#: 产品自己写 charter 时用的文件名（`storage.paths.CHARTER_TEMPLATE` → 同一个文件）。
CHARTER_FILE: Final = "charter.md"
#: 仓库上下文读取器认的同一份回退名；charter.md 存在时**永远**优先。
FALLBACK_CHARTER_FILE: Final = "AGENTS.md"
#: 上限 256 KiB（规格 D3）。charter 是每次 run 的系统提示词输入，截断等于篡改身份。
MAX_CHARTER_BYTES: Final = 256 * 1024
#: `BOT_NAME_RE` 的 32 字符上限（`domain.models.BOT_NAME_RE` 是唯一规则，这里只取长度）。
NAME_MAX_CHARS: Final = 32
#: 预览长度：给用户判断"这是不是我要导入的那份人格"，不是给机器解析的。
PREVIEW_MAX_CHARS: Final = 240

INVALID_PARAMS: Final = "INVALID_PARAMS"
INTERNAL: Final = "INTERNAL"

_MSG_NO_PATH: Final = "请先选择一个文件夹"
_MSG_NOT_FOUND: Final = "找不到这个文件夹"
_MSG_NOT_DIR: Final = "这个路径不是文件夹"
_MSG_UNREADABLE: Final = "读不了这个文件夹（权限或磁盘问题）"
_MSG_NO_CHARTER: Final = "这个文件夹里没有 charter.md 或 AGENTS.md"
_MSG_NO_CHARTER_TOO_LARGE: Final = (
    f"charter 超过 {MAX_CHARTER_BYTES // 1024} KiB 上限；请先精简它，导入不会截断"
)
_MSG_NOT_UTF8: Final = "charter 不是合法的 UTF-8 文本"
_MSG_EMPTY_CHARTER: Final = "charter 是空的"
_MSG_BAD_NAME: Final = "这个文件夹名推导不出合法的 Bot 名（只收小写字母、数字与连字符）"
_MSG_TOO_MANY_COLLISIONS: Final = "同名 Bot 太多，取不到一个不冲突的名字"

_SLUG_RUN: Final = re.compile(r"[^a-z0-9]+")


class ImportRefusedError(Exception):
    """一次导入**没有开始**：`code` 是已登记的 07 §1.3 码，`message` 是给人看的一句话。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ImportSource:
    """一个可导入的源目录：读进来的正文、实际用的文件名、字节数、解析出的目录名。"""

    directory: str
    file: str
    content: str
    size_bytes: int
    basename: str


@dataclass(frozen=True, slots=True)
class ImportPlan:
    """`inspect` 与 `import` 共用的判定结果（名字在这里已经是**最终名**）。"""

    source: ImportSource
    name: str
    name_base: str
    collision: bool


def sanitize_name(raw: object) -> str | None:
    """把目录名变成本产品认的 Bot 名；塌成空或不是字母开头就返回 `None`（不抛）。"""
    if not isinstance(raw, str):
        return None
    text = unicodedata.normalize("NFKC", raw).strip().lower()
    slug = _SLUG_RUN.sub("-", text).strip("-")
    if not slug:
        return None
    if not slug[0].isalpha():
        slug = "bot-" + slug
    slug = slug[:NAME_MAX_CHARS].rstrip("-")
    if not slug or not bot_name_ok(slug):
        return None
    return slug


def unique_name(base: str, taken: Iterable[str]) -> tuple[str, bool]:
    """在 `taken`（大小写不敏感，含墓碑）之外取一个名字：`base`、`base-2`、`base-3`……

    返回值第二项 = "用了后缀"。后缀让整名仍不超过 32 字符：先截 base，再补 `-N`。
    """
    used = {name.casefold() for name in taken if isinstance(name, str)}
    if base.casefold() not in used:
        return base, False
    suffix = 2
    while suffix <= 9999:
        tail = f"-{suffix}"
        head = base[: NAME_MAX_CHARS - len(tail)].rstrip("-") or "bot"
        candidate = head + tail
        if bot_name_ok(candidate) and candidate.casefold() not in used:
            return candidate, True
        suffix += 1
    raise ImportRefusedError(INTERNAL, _MSG_TOO_MANY_COLLISIONS)


def preview_of(content: str) -> str:
    """正文前 `PREVIEW_MAX_CHARS` 个字符（原样换行；超出时末尾一个省略号）。"""
    if len(content) <= PREVIEW_MAX_CHARS:
        return content
    return content[:PREVIEW_MAX_CHARS] + "…"


def _read_capped(path: Path) -> bytes:
    """读一个文件，最多读 cap+1 字节：超限文件不整份读进内存。"""
    with path.open("rb") as handle:
        return handle.read(MAX_CHARTER_BYTES + 1)


def read_source(directory: object) -> ImportSource:
    """读一个源目录；任何不可导入的状态都以 :class:`ImportRefusedError` 说明原因。"""
    if not isinstance(directory, str) or not directory.strip():
        raise ImportRefusedError(INVALID_PARAMS, _MSG_NO_PATH)
    text = directory.strip()
    try:
        path = Path(text).expanduser()
        exists = path.exists()
        is_dir = path.is_dir() if exists else False
    except (OSError, RuntimeError):
        raise ImportRefusedError(INVALID_PARAMS, _MSG_NOT_FOUND) from None
    if not exists:
        raise ImportRefusedError(INVALID_PARAMS, _MSG_NOT_FOUND)
    if not is_dir:
        raise ImportRefusedError(INVALID_PARAMS, _MSG_NOT_DIR)
    resolved = path.resolve()
    charter = resolved / CHARTER_FILE
    fallback = resolved / FALLBACK_CHARTER_FILE
    try:
        if charter.is_file():
            chosen = charter
        elif fallback.is_file():
            chosen = fallback
        else:
            raise ImportRefusedError(INVALID_PARAMS, _MSG_NO_CHARTER)
        data = _read_capped(chosen)
    except ImportRefusedError:
        raise
    except OSError:
        raise ImportRefusedError(INVALID_PARAMS, _MSG_UNREADABLE) from None
    if len(data) > MAX_CHARTER_BYTES:
        raise ImportRefusedError(INVALID_PARAMS, _MSG_NO_CHARTER_TOO_LARGE)
    try:
        # `utf-8-sig` 容忍记事本写出的 BOM；它仍是严 UTF-8（BOM 之外的坏字节会抛）。
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportRefusedError(INVALID_PARAMS, _MSG_NOT_UTF8) from None
    if not content.strip():
        raise ImportRefusedError(INVALID_PARAMS, _MSG_EMPTY_CHARTER)
    return ImportSource(
        directory=str(resolved),
        file=chosen.name,
        content=content,
        size_bytes=len(data),
        basename=resolved.name,
    )


def plan_import(directory: object, taken: Iterable[str]) -> ImportPlan:
    """读源 + 定名，一次把 `inspect` 与 `import` 需要的判定都做完（**不写盘**）。"""
    source = read_source(directory)
    base = sanitize_name(source.basename)
    if base is None:
        raise ImportRefusedError(INVALID_PARAMS, _MSG_BAD_NAME)
    name, collision = unique_name(base, taken)
    return ImportPlan(source=source, name=name, name_base=base, collision=collision)


def inspect_payload(plan: ImportPlan) -> dict[str, object]:
    """`bot.import.inspect` 的载荷（字段表见 07 §4.14.1；恰好这些键）。"""
    return {
        "path": plan.source.directory,
        "file": plan.source.file,
        "name": plan.name,
        "nameBase": plan.name_base,
        "collision": plan.collision,
        "charterBytes": plan.source.size_bytes,
        "preview": preview_of(plan.source.content),
        "permission": "L1",
        "role": "worker",
        "maxCharterBytes": MAX_CHARTER_BYTES,
    }


__all__ = [
    "CHARTER_FILE",
    "FALLBACK_CHARTER_FILE",
    "MAX_CHARTER_BYTES",
    "NAME_MAX_CHARS",
    "PREVIEW_MAX_CHARS",
    "ImportPlan",
    "ImportRefusedError",
    "ImportSource",
    "inspect_payload",
    "plan_import",
    "preview_of",
    "read_source",
    "sanitize_name",
    "unique_name",
]
