#!/usr/bin/env python3
"""u01b_shell.mjs 的脚手架：往状态根里造真实 D04 数据（分组 / Bot / 群聊 / 仓库）。

只被浏览器验收脚本调用；走**生产代码的 store**（`ProtocolStore` / `BotStore` / `RepoStore`），
不直接拼 SQL —— 外键与唯一约束由真实实现守门，验收才有意义。

命令行：`python u01b_seed.py <state_root> <repo_path>`

造的形状（左栏验收要的三种落点都齐全）：

- 3 个分组：核心（position 0，2 个 Bot）/ 维护（position 10，1 个 Bot）/ 空分组（20，0 个）；
- 1 个未分组 Bot（`scratch`）—— 拖拽「未分组 ↔ 分组」的起点；
- 1 个群聊（2 个成员）—— 群聊行的拖拽类型守门；
- 1 个仓库（`RepoStore.upsert`，与 `repo.bind` 同一个写入口）。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from postel_studio.api.protocol_store import ProtocolStore
from postel_studio.domain.models import Permission, Repo, repo_id
from postel_studio.storage.db import BotStore, RepoStore


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: u01b_seed.py <state_root> <repo_path>", file=sys.stderr)
        return 2
    state_root = Path(sys.argv[1])
    label = sys.argv[2]
    db = state_root / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2
    protocol = ProtocolStore(db)
    bots = BotStore(db)
    try:
        core = protocol.create_folder("核心", position=0)
        upkeep = protocol.create_folder("维护", position=10)
        empty_folder = protocol.create_folder("空分组", position=20)
        group = protocol.create_group("postel 维护组")
        builder = bots.create("builder", permission=Permission.L1, folder_id=core.folder_id)
        reviewer = bots.create("reviewer", permission=Permission.L2, folder_id=core.folder_id)
        maintainer = bots.create("maintainer", permission=Permission.L1, folder_id=upkeep.folder_id)
        loose = bots.create("scratch", permission=Permission.L1)
        protocol.add_members(group.group_id, [builder.bot_id, reviewer.bot_id])
        path = Path(label)
        repos = RepoStore(db)
        try:
            repos.upsert(
                Repo(
                    repo_id=repo_id(str(path)),
                    path=str(path),
                    origin_url=None,
                    default_branch="main",
                    added_at=time.time(),
                    origin_hash=None,
                )
            )
        finally:
            repos.close()
        print(
            "seeded folders="
            + ",".join(row.folder_id for row in (core, upkeep, empty_folder))
            + " group="
            + group.group_id
            + " bots="
            + ",".join(row.bot_id for row in (builder, reviewer, maintainer, loose))
            + " repo="
            + label
        )
    finally:
        bots.close()
        protocol.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
