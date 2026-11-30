#!/usr/bin/env python3
"""u01a_shell.mjs 的脚手架：往状态根里造真实 D04 数据（分组 / Bot / 群聊 / 仓库）。

只被浏览器验收脚本调用；走**生产代码的 store**（`ProtocolStore` / `BotStore` / `RepoStore`），
不直接拼 SQL —— 外键与唯一约束由真实实现守门，验收才有意义。

命令行：`python u01a_seed.py <state_root> <label> [--empty]`

`--empty` 不造任何东西（0 bots / 0 folders / 0 groups / 0 repos 的边界用例）；仓库的绑定由剧本
用真实 `repo.bind` 帧完成（那是用户路径），这里只造 WS 上没有"创建入口"的数据：
分组、群聊、以及带 folderId 的 Bot。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from postel_studio.api.protocol_store import ProtocolStore
from postel_studio.domain.models import Permission
from postel_studio.storage.db import BotStore


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: u01a_seed.py <state_root> <label> [--empty]", file=sys.stderr)
        return 2
    state_root = Path(sys.argv[1])
    label = sys.argv[2]
    empty = "--empty" in sys.argv[3:]
    db = state_root / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2
    protocol = ProtocolStore(db)
    bots = BotStore(db)
    try:
        if empty:
            print("seeded nothing (empty boundary)")
            return 0
        core = protocol.create_folder("核心", position=0)
        upkeep = protocol.create_folder("维护", position=10)
        empty_folder = protocol.create_folder("空分组", position=20)
        group = protocol.create_group("postel 维护组")
        builder = bots.create("builder", permission=Permission.L1, folder_id=core.folder_id)
        reviewer = bots.create("reviewer", permission=Permission.L2, folder_id=core.folder_id)
        maintainer = bots.create("maintainer", permission=Permission.L1, folder_id=upkeep.folder_id)
        loose = bots.create("scratch", permission=Permission.L1)  # L0 不可在创建时授予（D04a）
        protocol.add_members(group.group_id, [builder.bot_id, reviewer.bot_id])
        print(
            "seeded folders="
            + ",".join(row.folder_id for row in (core, upkeep, empty_folder))
            + " group="
            + group.group_id
            + " bots="
            + ",".join(row.bot_id for row in (builder, reviewer, maintainer, loose))
            + " repo="
            + label
            + f" at={time.time():.0f}"
        )
    finally:
        bots.close()
        protocol.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
