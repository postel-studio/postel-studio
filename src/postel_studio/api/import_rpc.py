"""U22 · `bot.import.inspect` / `bot.import` 的 handler（规格 `U22-import-agent.md` §2 D4/D5）。

两个帧，一个判定源（`postel_studio.importer`）：

- `bot.import.inspect {path}` → 这次导入**将会**发生什么（文件名 / 最终名字 / 是否撞名 /
  字节数 / 预览 / 固定的 worker·L1 / 上限）。纯读，不写盘。
- `bot.import {path}` → 真建。顺序是规格 D4 定的 **行最后**：
  1. 解析源与最终名字（所有拒绝都在这一步，盘上零字节）；
  2. 发 `bot_<ULID>` + 建记忆空间（模板 charter + 两个目录）；
  3. 原子写导入的 charter；
  4. 最后 `INSERT` `bots` 行（`BotStore.insert_global`，撞名预检查在同一个写锁里）。
  2/3/4 任何一步失败都会把本次建的目录树删掉再报错（`remove_memory_space_for_id`），所以
  失败之后既没有行、也没有目录——不会留一个"导了一半"的 Bot。

身份/权限**不**从文本推断（规格 §2 D4）：永远 `worker` / `L1`；`defaultApprovalMode` 继承
应用设置（与 `bot.create` 同一个值），作为插入行的一部分写入——落行之后没有任何 profile 写，
所以"半导入"只可能是代码缺陷，不可能是这条路径的中间态。

错误码只用 07 §1.3 已登记的：`INVALID_PARAMS`（路径/文件/大小/编码/名字不合法）、
`ALREADY_EXISTS`（名字在最后一步被抢先占用）、`INTERNAL`（写盘失败）、`PERMISSION_DENIED`
（`require_manager`）。没有新码。
"""

from __future__ import annotations

import sqlite3
import time
from typing import Final

from postel_studio.api import frames
from postel_studio.api.protocol_errors import guarded
from postel_studio.api.protocol_store import SettingsStore
from postel_studio.api.roles import require_manager
from postel_studio.domain import protocol
from postel_studio.domain.models import BOT_ROLE_DEFAULT
from postel_studio.domain.state import StateError, new_bot_id
from postel_studio.importer import (
    CHARTER_FILE,
    ImportPlan,
    ImportRefusedError,
    inspect_payload,
    plan_import,
)
from postel_studio.storage.db import BotStore, insert_global_bot
from postel_studio.storage.paths import (
    atomic_write,
    bot_memory_dir_for_id,
    ensure_memory_space_for_id,
    remove_memory_space_for_id,
)

INVALID_PARAMS: Final = frames.INVALID_PARAMS
ALREADY_EXISTS: Final = "ALREADY_EXISTS"
INTERNAL: Final = frames.INTERNAL

MSG_NAME_TAKEN: Final = "这个名字在上一步被别的 Bot 占用了，再点一次导入"
MSG_MEMORY_FAILED: Final = "记忆目录建不出来（权限或磁盘问题）"
MSG_CHARTER_FAILED: Final = "charter 写不进去，这次导入已回滚"
MSG_INSERT_FAILED: Final = "Bot 落库失败，这次导入已回滚"


def _taken_names(bots: BotStore) -> list[str]:
    """Every name in `bots`, tombstones included: a deleted Bot keeps its name reserved."""
    return [row.name for row in bots.list_global(include_deleted=True)]


@guarded
class ImportRpc:
    """The two import frames over the shipped stores. Same `dict → dict` discipline as D04."""

    def __init__(self, bots: BotStore, settings: SettingsStore) -> None:
        self._bots = bots
        self._settings = settings

    # -- the read ---------------------------------------------------------
    def inspect(self, params: dict[str, object]) -> dict[str, object]:
        """`bot.import.inspect {path}`: what would happen, with nothing written."""
        directory = protocol.require_text(params, "path", max_chars=4096)
        plan = self._plan(directory)
        return inspect_payload(plan)

    # -- the write --------------------------------------------------------
    def create(self, params: dict[str, object], *, actor: str | None = None) -> dict[str, object]:
        """`bot.import {path}`: create the Bot with that charter, all-or-nothing (spec D4)."""
        require_manager(actor, bots=self._bots)
        directory = protocol.require_text(params, "path", max_chars=4096)
        plan = self._plan(directory)
        approval_mode = self._default_approval_mode()
        bot_id = new_bot_id()
        # 2) memory space first (template charter + dirs), 3) overwrite with the imported text,
        # 4) the row last. Steps 2–4 are the only writes; each failure removes the tree.
        try:
            ensure_memory_space_for_id(bot_id, plan.name)
        except OSError as exc:
            remove_memory_space_for_id(bot_id)
            raise frames.FrameError(INTERNAL, MSG_MEMORY_FAILED) from exc
        try:
            atomic_write(
                bot_memory_dir_for_id(bot_id) / CHARTER_FILE,
                plan.source.content.encode("utf-8"),
            )
        except OSError as exc:
            remove_memory_space_for_id(bot_id)
            raise frames.FrameError(INTERNAL, MSG_CHARTER_FAILED) from exc
        try:
            identity = insert_global_bot(
                bot_id,
                plan.name,
                permission="L1",
                role=BOT_ROLE_DEFAULT.value,
                approval_mode=approval_mode,
                created_at=time.time(),
            )
        except StateError as exc:
            remove_memory_space_for_id(bot_id)
            if exc.code == ALREADY_EXISTS:
                raise frames.FrameError(ALREADY_EXISTS, MSG_NAME_TAKEN) from None
            if exc.code == INVALID_PARAMS:  # pragma: no cover - the plan validated every shape
                raise frames.FrameError(INVALID_PARAMS, exc.message) from None
            raise frames.FrameError(INTERNAL, MSG_INSERT_FAILED) from exc
        except sqlite3.IntegrityError:
            # 单写者模型下的唯一现实成因：预检查之后、插入之前同名被抢先占用。
            remove_memory_space_for_id(bot_id)
            raise frames.FrameError(ALREADY_EXISTS, MSG_NAME_TAKEN) from None
        except BaseException:
            remove_memory_space_for_id(bot_id)
            raise
        return protocol.bot_payload(identity)

    # -- internals --------------------------------------------------------
    def _plan(self, directory: str) -> ImportPlan:
        try:
            return plan_import(directory, _taken_names(self._bots))
        except ImportRefusedError as exc:
            raise frames.FrameError(exc.code, exc.message) from None

    def _default_approval_mode(self) -> str:
        """The app-wide default `bot.create` also inherits (D04b D10); "ask" is the fail-safe."""
        try:
            return self._settings.read().default_approval_mode
        except OSError:  # pragma: no cover - the read path already degrades to the defaults
            return "ask"


__all__ = ["ImportRpc"]
