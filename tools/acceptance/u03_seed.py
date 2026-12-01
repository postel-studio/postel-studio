#!/usr/bin/env python3
"""u03_mentions.mjs 的脚手架：往状态根里造真实 D04 数据（提及要看的每一种状态都在里面）。

只被浏览器验收脚本调用；走**生产代码的 store**（`ProtocolStore` / `BotStore` / `RepoStore`），
不直接拼 SQL —— 外键与唯一约束由真实实现守门，验收才有意义。唯一的例外是**历史 Bot**
（`{repo}/{name}` 形状的 id）：D04a 之后 `BotStore.create` 只会铸 `bot_<ULID>`，历史行只能由
迁移产生，所以这里用 M3 的 `BotStore.insert(Bot(...))` 写入口（还是 store，不是 SQL）——
验收要证明「历史 id 不能被提及」必须真的有一行历史 id。

造的形状（U03 的边界都靠它）：

- 2 个分组、4 个 Bot：`builder` / `reviewer`（核心）、`maintainer`（维护）、`scratch`（未分组）；
- 11 个 `cap01…cap11`（核心）—— 10 个提及上限的素材；
- 1 个群聊（成员 builder + reviewer）—— 作用域 B9（maintainer 不在候选里）；
- 2 个仓库：`<repo1>` 有一个 `repo-scout`（仓库 Bots tab 的候选），`<repo2>` **一个 Bot 都没有**
  —— 作用域 B1（候选空态）；
- 1 个历史 id 的 Bot（`{repo_id}/legacy-bot`，origin_repo = repo1）—— B10（列出但禁用）；
- 1 个墓碑 Bot `retired` —— B4（可见名字 + 中性 chip）；
- builder 的会话历史里：一条**正常提及**（active chip）、一条**墓碑提及**、一条**未解析提及**、
  一条**围栏里的 marker**（字面量）—— B3/B4/B5 的种子。
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from postel_studio.api.protocol_store import ProtocolStore, SettingsStore
from postel_studio.domain.models import Bot, Permission, Repo, repo_id
from postel_studio.domain.models import bot_id as legacy_bot_id
from postel_studio.domain.protocol import Settings
from postel_studio.storage.db import BotStore, RepoStore

#: The model id the acceptance provider stub answers for (see `u02_provider_stub.py`).
U03_MODEL: str = "u02-stub"

#: A ULID that is well-formed but belongs to no Bot on this machine (the unresolved case).
UNRESOLVED_ULID: str = "01J8Z3K4M5N6P7Q8R9S0T1V9ZZ"


def _git(cwd: Path, *args: str) -> None:
    """Scaffolding git (not the code under test): literal argv, no shell."""
    result = subprocess.run(
        ["git", "-C", str(cwd), *args], shell=False, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise SystemExit(f"seed: git {args} failed: {result.stderr.strip()}")


def main() -> int:
    if len(sys.argv) < 4:
        print("usage: u03_seed.py <state_root> <repo_path_1> <repo_path_2>", file=sys.stderr)
        return 2
    state_root = Path(sys.argv[1])
    repo_paths = [Path(item) for item in sys.argv[2:4]]
    db = state_root / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2
    protocol = ProtocolStore(db)
    bots = BotStore(db)
    repos = RepoStore(db)
    settings = SettingsStore(state_root / "settings.json")
    try:
        # D04 的 run 从 settings 解析 provider/model（不是从环境变量）——走产品自己的 store。
        settings.write(Settings(default_provider="openai_chat", default_model=U03_MODEL))
        core = protocol.create_folder("核心", position=0)
        upkeep = protocol.create_folder("维护", position=10)
        group = protocol.create_group("postel 维护组")
        builder = bots.create("builder", permission=Permission.L1, folder_id=core.folder_id)
        reviewer = bots.create("reviewer", permission=Permission.L1, folder_id=core.folder_id)
        maintainer = bots.create("maintainer", permission=Permission.L1, folder_id=upkeep.folder_id)
        loose = bots.create("scratch", permission=Permission.L1)
        for identity, color in (
            (builder, "#6A6BF5"),
            (reviewer, "#3EC5A8"),
            (maintainer, "#F5A03C"),
            (loose, "#9B5CF6"),
        ):
            protocol.update_bot_profile(identity.bot_id, {"color": color})
        # 10 个提及上限的素材：都放在同一个分组里，所以它们都出现在 builder 的候选列表里。
        caps = [
            bots.create(f"cap{index:02d}", permission=Permission.L1, folder_id=core.folder_id)
            for index in range(1, 12)
        ]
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
        # 仓库 Bots tab 的候选：一个真 Bot。第二个仓库**没有** Bot（B1 的空作用域）。
        scout = bots.create("repo-scout", permission=Permission.L1, origin_repo_id=repo_ids[0])

        # 历史 id（`{repo}/{name}`）：M3 的写入口，D04a 之后只能这样造一行历史行。
        legacy_id = legacy_bot_id(repo_ids[0], "legacy-bot")
        bots.insert(
            Bot(
                bot_id=legacy_id,
                repo_id=repo_ids[0],
                name="legacy-bot",
                permission=str(Permission.L1),
                agent_kind=None,
                created_at=time.time(),
            )
        )

        # 墓碑 Bot：可见名字 + 中性 chip（B4）。先建再墓碑，走产品自己的软删除。
        retired = bots.create("retired", permission=Permission.L1, folder_id=core.folder_id)
        protocol.update_bot_profile(retired.bot_id, {"color": "#8A8F98"})
        assert bots.tombstone(retired.bot_id) is not None
        retired_ulid = retired.bot_id[4:]

        # builder 的记忆工作区：真 git 仓库（工具卡要走真工作区，U02 的同一条纪律）
        memory = state_root / "bots" / builder.bot_id.lower()
        memory.mkdir(parents=True, exist_ok=True)
        (memory / "README.md").write_text("旧一行\n", encoding="utf-8")
        _git(memory, "init", "-q", "--initial-branch=main")
        _git(memory, "add", "README.md")
        _git(
            memory,
            "-c",
            "user.email=u03@example.invalid",
            "-c",
            "user.name=u03",
            "commit",
            "-q",
            "-m",
            "seed",
        )

        bot_thread = protocol.create_thread("bot", bot_id=builder.bot_id, title=None)
        seeded: list[str] = []
        for body in (
            # 正常提及（active chip；身份色来自本地 Bot 行）
            f"请 reviewer<postel-m-{reviewer.bot_id[4:]}> 看一下这个提交。",
            # 墓碑提及（deleted chip，可见名字保留）
            f"请 老同事<postel-m-{retired_ulid}> 帮忙回忆一下当时的取舍。",
            # 未解析 marker（unknown id：名字照抄正文，不猜）
            f"请 幽灵<postel-m-{UNRESOLVED_ULID}> 看看这条。",
            # 围栏里的 marker：字面量，不是提及
            "看这段代码里的 marker 不算提及：\n"
            f"```\nreviewer<postel-m-{reviewer.bot_id[4:]}>\n```\n就这样。",
        ):
            protocol.insert_message(
                bot_thread.thread_id,
                role="user",
                author_kind="user",
                bot_id=None,
                body=body,
            )
            seeded.append(body)
        protocol.insert_message(
            bot_thread.thread_id,
            role="assistant",
            author_kind="bot",
            bot_id=builder.bot_id,
            body=f"好，我看一下。<postel-b-{builder.bot_id[4:]}>",
        )

        group_thread = protocol.create_thread("group", group_id=group.group_id, title=None)
        protocol.insert_message(
            group_thread.thread_id,
            role="assistant",
            author_kind="bot",
            bot_id=builder.bot_id,
            body="群里的第一条：新的 head SHA 我会先看 diff。",
        )
        for index, rid in enumerate(repo_ids):
            thread = protocol.create_thread("repo", repo_id=rid, title=None)
            protocol.insert_message(
                thread.thread_id,
                role="assistant",
                author_kind="bot",
                bot_id=scout.bot_id if index == 0 else builder.bot_id,
                body=f"这是仓库 {index + 1} 自己的会话。",
            )

        print(
            "seeded"
            + f" folders={core.folder_id},{upkeep.folder_id}"
            + f" group={group.group_id}"
            + f" bots={builder.bot_id},{reviewer.bot_id},{maintainer.bot_id},{loose.bot_id}"
            + f" caps={','.join(bot.bot_id for bot in caps)}"
            + f" scout={scout.bot_id}"
            + f" legacy={legacy_id}"
            + f" retired={retired.bot_id}"
            + f" botThread={bot_thread.thread_id}"
            + f" groupThread={group_thread.thread_id}"
            + f" repos={','.join(repo_ids)}"
            + f" at={time.time():.0f}"
        )
        return 0
    finally:
        repos.close()
        bots.close()
        protocol.close()


if __name__ == "__main__":
    sys.exit(main())
