#!/usr/bin/env python3
"""u01a_shell.mjs 的脚手架：往状态根里造真实 D04 数据（分组 / Bot / 群聊 / 仓库）。

只被浏览器验收脚本调用；走**生产代码的 store**（`ProtocolStore` / `BotStore`），不直接拼 SQL
—— 外键与唯一约束由真实实现守门，验收才有意义。

命令行：`python u01a_seed.py <state_root> <label> [--empty]`

两种模式：

- 缺省：造 3 个分组（含一个空分组）、2 个群聊、4 个 Bot（3 个进分组、1 个未分组）、
  2 个**超大名字**的 Bot（64 字符：边界 B8 的长名字），并把 `label` 路径绑成一个仓库。
  仓库走 `RepoStore.upsert`（与 `repo.bind` 同一个写入口），因为剧本要验的是**渲染**；
  用户路径的绑定由 `repo.bind` 帧在剧本里另外验（绑第二个仓库时用）。
- `--empty`：什么都不造（0 bots / 0 folders / 0 groups / 0 repos，边界 B1–B4）。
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
        second_group = protocol.create_group("紧急修复组")
        builder = bots.create("builder", permission=Permission.L1, folder_id=core.folder_id)
        reviewer = bots.create("reviewer", permission=Permission.L2, folder_id=core.folder_id)
        maintainer = bots.create("maintainer", permission=Permission.L1, folder_id=upkeep.folder_id)
        loose = bots.create("scratch", permission=Permission.L1)  # L0 不可在创建时授予（D04a）
        long_name = "long-" + "a" * 27  # 32 字符 = 服务端 BOT_NAME_RE 上限（边界 B8）
        long_named = bots.create(long_name, permission=Permission.L1, folder_id=upkeep.folder_id)
        protocol.add_members(group.group_id, [builder.bot_id, reviewer.bot_id])
        protocol.add_members(second_group.group_id, [maintainer.bot_id, loose.bot_id])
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
            + " groups="
            + ",".join(row.group_id for row in (group, second_group))
            + " bots="
            + ",".join(row.bot_id for row in (builder, reviewer, maintainer, loose, long_named))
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
