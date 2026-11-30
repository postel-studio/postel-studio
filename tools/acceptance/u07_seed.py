#!/usr/bin/env python3
"""u07_settings.mjs 的脚手架：往状态根里造真实 D04 数据（Bot + 两个仓库）。

只被浏览器验收脚本调用；走**生产代码的 store**（`BotStore` / `RepoStore`），不直接拼 SQL ——
唯一约束与外键由真实实现守门，验收才有意义。

命令行：`python u07_seed.py <state_root> <repo_path> [<repo_path_2>]`

造的形状（设置面板要的三类行都齐）：

- 1 个 Bot（`builder`，L1）—— 记忆面板要有一个能打开 charter 的 Bot；
- 2 个仓库 —— 仓库面板要能证明"每个仓库一份评审策略"，而不是一个全局默认值。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from postel_studio.domain.models import Permission, Repo, repo_id
from postel_studio.storage.db import BotStore, RepoStore


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: u07_seed.py <state_root> <repo_path> [<repo_path_2>]", file=sys.stderr)
        return 2
    state_root = Path(sys.argv[1])
    labels = sys.argv[2:]
    db = state_root / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2
    bots = BotStore(db)
    repos = RepoStore(db)
    try:
        bound = []
        for label in labels:
            path = Path(label)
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
            bound.append(repo_id(str(path)))
        # Bot 带 originRepoId：记忆面板的注入预览（memory.context.preview）需要它知道仓库根。
        builder = bots.create("builder", permission=Permission.L1, origin_repo_id=bound[0])
        print("seeded bot=" + builder.bot_id + " repos=" + ",".join(bound))
    finally:
        bots.close()
        repos.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
