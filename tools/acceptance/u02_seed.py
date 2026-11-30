#!/usr/bin/env python3
"""u02_chat.mjs 的脚手架：往状态根里造真实 D04 数据（分组 / Bot / 群聊 / 仓库 + 三条会话）。

只被浏览器验收脚本调用；走**生产代码的 store**（`ProtocolStore` / `BotStore` / `RepoStore`），
不直接拼 SQL —— 外键与唯一约束由真实实现守门，验收才有意义。会话与消息也走 `ProtocolStore`
的写入口（`create_thread` / `insert_message`），所以验收看到的历史就是**内核会返回的那一份**。

命令行：`python u02_seed.py <state_root> <repo_path> [<repo_path_2>]`

造的形状（U02 的边界都靠它）：

- 2 个分组、4 个 Bot：`builder`（核心）/`reviewer`（核心）/`maintainer`（维护）/`scratch`；
- 1 个群聊（2 个成员：builder + reviewer）—— Q21：成员来自真实数据；
- 2 个仓库（`<repo_path>` 与 `<repo_path_2>`）—— U02-S31 的「仓库之间不串消息」用它；
- **bot 会话**：`builder` 的历史（1 条用户 + 1 条助手，同一个日历日）—— U02-S19 的刷新基线；
- **群聊会话**：两条不同 Bot 的消息 —— U02-S25 的「多 Bot 各自名字颜色」；
- **仓库会话**：两个仓库各一条消息 —— U02-S31 的隔离证据。
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from postel_studio.api.protocol_store import ProtocolStore, SettingsStore
from postel_studio.domain.models import Permission, Repo, repo_id
from postel_studio.domain.protocol import Settings
from postel_studio.storage.db import BotStore, RepoStore

#: The model id the acceptance provider stub answers for (see `u02_provider_stub.py`).
U02_MODEL: str = "u02-stub"


def _git(cwd: Path, *args: str) -> None:
    """Scaffolding git (not the code under test): literal argv, no shell (05 §3.3 同一纪律)."""
    result = subprocess.run(
        ["git", "-C", str(cwd), *args], shell=False, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise SystemExit(f"seed: git {args} failed: {result.stderr.strip()}")


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: u02_seed.py <state_root> <repo_path> [<repo_path_2>]", file=sys.stderr)
        return 2
    state_root = Path(sys.argv[1])
    repo_paths = [Path(item) for item in sys.argv[2:]]
    db = state_root / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2
    protocol = ProtocolStore(db)
    bots = BotStore(db)
    repos = RepoStore(db)
    settings = SettingsStore(state_root / "settings.json")
    try:
        # 模型配置：D04 的 run 从 settings 解析 provider/model（不是从环境变量），所以验收要
        # 把本地 stub 写成默认模型，走的是产品自己的 SettingsStore（同一个 settings.json）。
        settings.write(Settings(default_provider="openai_chat", default_model=U02_MODEL))
        core = protocol.create_folder("核心", position=0)
        upkeep = protocol.create_folder("维护", position=10)
        group = protocol.create_group("postel 维护组")
        builder = bots.create("builder", permission=Permission.L1, folder_id=core.folder_id)
        reviewer = bots.create("reviewer", permission=Permission.L2, folder_id=core.folder_id)
        maintainer = bots.create("maintainer", permission=Permission.L1, folder_id=upkeep.folder_id)
        loose = bots.create("scratch", permission=Permission.L1)
        # 每个 Bot 一份**自己的**身份色（`bots.color` 是产品字段；表默认值让所有 Bot 同色，
        # 群聊里就分不出谁是谁）。写进产品 store，不靠前端猜。
        for identity, color in (
            (builder, "#6A6BF5"),
            (reviewer, "#3EC5A8"),
            (maintainer, "#F5A03C"),
            (loose, "#9B5CF6"),
        ):
            protocol.update_bot_profile(identity.bot_id, {"color": color})
        protocol.add_members(group.group_id, [builder.bot_id, reviewer.bot_id])

        repo_ids: list[str] = []
        for path in repo_paths:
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
            repo_ids.append(repo_id(str(path)))

        # `builder` 的记忆工作区变成**真 git 仓库**：`git.diff` 只在仓库里给得出补丁，验收要
        # 看的差异卡必须来自真实工具结果（不是摆一张假卡）。一次提交 + 一个已跟踪文件。
        memory = state_root / "bots" / builder.bot_id.lower()
        memory.mkdir(parents=True, exist_ok=True)
        (memory / "README.md").write_text("旧一行\n", encoding="utf-8")
        # 一个明显超过单次工具输出上限的文件：验收用它证明「工具结果被截断时行上有标记」
        # （U02-S22；上限由 R04 的 registry 决定，这里只负责造素材）。
        (memory / "big.txt").write_text(
            "".join(f"line {i:04d} {'.' * 40}\n" for i in range(4000)), encoding="utf-8"
        )
        _git(memory, "init", "-q", "--initial-branch=main")
        _git(memory, "add", "README.md", "big.txt")
        _git(
            memory,
            "-c",
            "user.email=u02@example.invalid",
            "-c",
            "user.name=u02",
            "commit",
            "-q",
            "-m",
            "seed",
        )

        time.time()
        bot_thread = protocol.create_thread("bot", bot_id=builder.bot_id, title=None)
        protocol.insert_message(
            bot_thread.thread_id,
            role="user",
            author_kind="user",
            bot_id=None,
            body="上一次会话留下的问题：工作区里有什么？",
        )
        protocol.insert_message(
            bot_thread.thread_id,
            role="assistant",
            author_kind="bot",
            bot_id=builder.bot_id,
            body="上一次会话留下的回答：只有 charter 与空的 memory 目录。",
        )
        group_thread = protocol.create_thread("group", group_id=group.group_id, title=None)
        protocol.insert_message(
            group_thread.thread_id,
            role="assistant",
            author_kind="bot",
            bot_id=builder.bot_id,
            body="群里我先说一句：新提交我会先看 diff。",
        )
        protocol.insert_message(
            group_thread.thread_id,
            role="assistant",
            author_kind="bot",
            bot_id=reviewer.bot_id,
            body="我负责对抗式评审，有新的 head SHA 就复核。",
        )
        for index, rid in enumerate(repo_ids):
            thread = protocol.create_thread("repo", repo_id=rid, title=None)
            protocol.insert_message(
                thread.thread_id,
                role="assistant",
                author_kind="bot",
                bot_id=builder.bot_id,
                body=f"这是仓库 {index + 1} 自己的会话，别的仓库看不到这句。",
            )
        started = time.time()
        print(
            "seeded"
            + f" folders={core.folder_id},{upkeep.folder_id}"
            + f" group={group.group_id}"
            + f" bots={builder.bot_id},{reviewer.bot_id},{maintainer.bot_id},{loose.bot_id}"
            + f" botThread={bot_thread.thread_id}"
            + f" groupThread={group_thread.thread_id}"
            + f" repos={','.join(repo_ids)}"
            + f" at={started:.0f}"
        )
        return 0
    finally:
        repos.close()
        bots.close()
        protocol.close()


if __name__ == "__main__":
    sys.exit(main())
