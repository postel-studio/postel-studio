#!/usr/bin/env python3
"""u08_markers.mjs 的脚手架：把 U08 的每一种 marker 状态造进真实状态根。

只被浏览器验收脚本调用；走**生产代码的 store**（`ProtocolStore` / `BotStore` / `RepoStore` /
`GroupStore`），不直接拼 SQL —— 外键与唯一约束由真实实现守门，验收才有意义。仓库是**真的
git 仓库**（`git init` + 真提交），所以 README 是页面真的从 `repo.readme` 读回来的第三方
Markdown（U08 D10 的不可信表面）。

造的形状（规格 `docs/design/issues/U08-marker-rendering.md` §3/§4）：

- 三个 Bot：`builder`（active）、`reviewer`（active）、`retired`（**已墓碑**，历史里还有消息）；
- 一条 `UNRESOLVED_ULID`：格式合法、本机不存在（B7）；
- **同一个会话里混着三态**的一条消息（U08-S05 的 `#mixed`）；
- 围栏里的 marker（B4）、正文开头的提及（B2）、200 字符长名字（B10）、正文开头的 Bot 头（B1）、
  只有 marker 的正文（B14）；
- 同一批正文同时放进 **bot / 群聊 / 仓库 Bots** 三个线程（U08-S05 的跨表面一致性）；
- 仓库 README 里有一个**伪造**的 marker（U08 D10：不可信 ⇒ 丢掉，没有 chip）。

输出一行 `seeded …`（id 都在里面），验收脚本用它拼期望的字节。
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from postel_studio.api.protocol_store import ProtocolStore
from postel_studio.domain.models import Repo, repo_id
from postel_studio.storage.db import BotStore, RepoStore

#: A ULID that is well-formed but belongs to no Bot on this machine (the unresolved case).
UNRESOLVED_ULID: str = "01J8Z3K4M5N6P7Q8R9S0T1V9ZZ"

#: The 200-character visible name the chip must keep whole (B10).
LONG_NAME: str = "Long" + "n" * 196


def _git(cwd: Path, *args: str) -> None:
    """Scaffolding git (not the code under test): literal argv, no shell."""
    result = subprocess.run(
        ["git", "-C", str(cwd), *args], shell=False, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise SystemExit(f"seed: git {args} failed: {result.stderr.strip()}")


def _ulid(bot_id: str) -> str:
    """`bot_<ULID>` → `<ULID>`: the marker carries the ULID only (doc 14 §2)."""
    if not bot_id.startswith("bot_"):
        raise SystemExit(f"seed: not a global bot id: {bot_id!r}")
    return bot_id[len("bot_") :]


def _tombstone_mode(state_root: Path, bot_id: str) -> int:
    """`--tombstone <bot_id>`: 把**已经存在**的 Bot 变成墓碑（B17 的刷新检查用）。

    走生产 store 的 `BotStore.tombstone`，与 `bot.delete` 同一条路径；它只设 `deleted_at`，
    不改名字、不碰消息 —— 这正是「历史不可变」的可执行版本（doc 14 §5.1.1）。
    """
    bots = BotStore(state_root / "state.db")
    try:
        bots.tombstone(bot_id)
        row = bots.get_global(bot_id)
        if row is None:
            print(f"seed: 找不到 {bot_id}", file=sys.stderr)
            return 1
        print(f"tombstoned {bot_id} deleted={row.deleted}")
        return 0 if row.deleted else 1
    finally:
        bots.close()


def main() -> int:
    if len(sys.argv) >= 4 and sys.argv[2] == "--tombstone":
        return _tombstone_mode(Path(sys.argv[1]), sys.argv[3])
    if len(sys.argv) < 3:
        print("usage: u08_seed.py <state_root> <repo_path>", file=sys.stderr)
        print("       u08_seed.py <state_root> --tombstone <bot_id>", file=sys.stderr)
        return 2
    state_root = Path(sys.argv[1])
    repo_path = Path(sys.argv[2])
    db = state_root / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2

    protocol = ProtocolStore(db)  # D04：分组 / 线程 / 消息都归它（没有独立的 GroupStore）
    bots = BotStore(db)
    repos = RepoStore(db)
    try:
        builder = bots.create("builder")
        reviewer = bots.create("reviewer")
        retired = bots.create("retired")
        # `tombstone` 返回的是 M3 的 `Bot`（冻结形状，没有 `deleted_at`）；墓碑是 v10 的
        # `BotIdentity` 投影，所以生效与否要看 `get_global`（它**包含**墓碑行）。
        bots.tombstone(retired.bot_id)
        retired_row = bots.get_global(retired.bot_id)
        if retired_row is None or not retired_row.deleted:
            print("seed: 墓碑没有生效", file=sys.stderr)
            return 1
        # D04a：墓碑的名字仍然占着位置（`create` 的预检查不过滤 deleted_at），所以同一个名字
        # **不能**被第二个 Bot 抢走 —— U08-S08 的「不重用 id」在这个版本里是更强的形态。
        no_reuse = "refused"
        try:
            bots.create("retired")
        except Exception:
            pass
        else:
            no_reuse = "REUSED"
            print("seed: 墓碑名字被复用了（D04a 的约束应该拒绝）", file=sys.stderr)
            return 1

        # 同一个文件夹：Bot 会话的提及候选 = 自己 + 同文件夹（U03 D4 的作用域），
        # 所以 U08-S07 的「墓碑不在候选里」必须有一个**非空**的候选表才是证据。
        folder = protocol.create_folder("core")
        for bot_id in (builder.bot_id, reviewer.bot_id):
            protocol.update_bot_profile(bot_id, {"folder_id": folder.folder_id})
        group = protocol.create_group("core")
        protocol.add_members(group.group_id, [builder.bot_id, reviewer.bot_id])

        # 真 git 仓库 + 一个**不可信**的 README（U08 D10）。
        repo_path.mkdir(parents=True, exist_ok=True)
        if not (repo_path / ".git").is_dir():
            _git(repo_path, "init", "-q", "--initial-branch=main")
        (repo_path / "README.md").write_text(
            "# demo\n\n"
            f"Escaped marker here: Hidden<postel-m-{_ulid(reviewer.bot_id)}> and a fenced one:\n\n"
            f"```\nHidden<postel-m-{_ulid(reviewer.bot_id)}>\n```\n",
            encoding="utf-8",
        )
        _git(repo_path, "add", "README.md")
        _git(
            repo_path,
            "-c",
            "user.name=U08 Seed",
            "-c",
            "user.email=u08@example.invalid",
            "commit",
            "-q",
            "-m",
            "init",
        )
        bound_id = repo_id(str(repo_path))
        repos.upsert(
            Repo(
                repo_id=bound_id,
                path=str(repo_path),
                origin_url=None,
                default_branch="main",
                added_at=time.time(),
                origin_hash=None,
            )
        )

        builder_ulid = _ulid(builder.bot_id)
        reviewer_ulid = _ulid(reviewer.bot_id)
        retired_ulid = _ulid(retired.bot_id)

        # 同一批正文进三个线程：跨表面一致性（U08-S05）靠它们逐字相等。
        shared: list[tuple[str, str, str | None]] = [
            ("user", f"请 Reviewer<postel-m-{reviewer_ulid}> 看一下这个提交。", None),
            ("user", f"老同事 Retired<postel-m-{retired_ulid}> 以前 review 过这里。", None),
            ("user", f"Ghost<postel-m-{UNRESOLVED_ULID}> 是谁？", None),
            (
                "user",
                "看代码里的 marker 不算提及：\n"
                f"```\nReviewer<postel-m-{reviewer_ulid}>\n```\n"
                "就这样。",
                None,
            ),
            ("user", f"{LONG_NAME}<postel-m-{UNRESOLVED_ULID}>", None),
            ("assistant", f"<postel-b-{builder_ulid}>收到，开始改。", builder.bot_id),
            # 三态混在一条消息里（U08-S05 的 `#mixed`）。
            (
                "user",
                f"Reviewer<postel-m-{reviewer_ulid}> 和 Retired<postel-m-{retired_ulid}>、 "
                f"Ghost<postel-m-{UNRESOLVED_ULID}> 都在这一行。",
                None,
            ),
            # 正文开头就是提及（B2）：可见名字是空的，chip 只显示 `@` + 解析名。
            ("user", f"<postel-m-{reviewer_ulid}>开头就是提及。", None),
            # 只有 Bot 头、没有正文（B14）。
            ("assistant", f"<postel-b-{builder_ulid}>", builder.bot_id),
            # 墓碑 Bot 自己发过的历史消息：作者行要显示 `已删除`（U08-S03）。
            (
                "assistant",
                f"<postel-b-{retired_ulid}>历史消息：我当时 review 过。",
                retired.bot_id,
            ),
        ]

        # 墓碑 Bot **自己的**会话：删掉之后历史仍然可读（doc 14 §5.3），U08-S06 要看这个。
        retired_thread = protocol.create_thread("bot", bot_id=retired.bot_id, title=None)
        for role, body, author in [
            ("user", f"请 Builder<postel-m-{builder_ulid}> 一起看下这个提交。", None),
            ("assistant", f"<postel-b-{retired_ulid}>收到，我看过了。", retired.bot_id),
        ]:
            protocol.insert_message(
                retired_thread.thread_id,
                role=role,
                author_kind="bot" if role == "assistant" else "user",
                bot_id=author,
                body=body,
            )

        bot_thread = protocol.create_thread("bot", bot_id=builder.bot_id, title=None)
        group_thread = protocol.create_thread("group", group_id=group.group_id, title=None)
        repo_thread = protocol.create_thread("repo", repo_id=bound_id, title=None)
        threads = [bot_thread.thread_id, group_thread.thread_id, repo_thread.thread_id]
        for thread_id in threads:
            for role, body, author in shared:
                protocol.insert_message(
                    thread_id,
                    role=role,
                    author_kind="bot" if role == "assistant" else "user",
                    bot_id=author,
                    body=body,
                )

        print(
            "seeded"
            + f" builder={builder.bot_id}"
            + f" reviewer={reviewer.bot_id}"
            + f" retired={retired.bot_id}"
            + f" unresolved={UNRESOLVED_ULID}"
            + f" longname={len(LONG_NAME)}"
            + f" folder={folder.folder_id}"
            + f" group={group.group_id}"
            + f" repo={bound_id}"
            + f" botThread={bot_thread.thread_id}"
            + f" retiredThread={retired_thread.thread_id}"
            + " retiredMessages=2"
            + f" groupThread={group_thread.thread_id}"
            + f" repoThread={repo_thread.thread_id}"
            + f" messages={len(shared)}"
            + f" noReuse={no_reuse}"
            + f" at={time.time():.0f}"
        )
        return 0
    finally:
        repos.close()
        bots.close()
        protocol.close()


if __name__ == "__main__":
    sys.exit(main())
