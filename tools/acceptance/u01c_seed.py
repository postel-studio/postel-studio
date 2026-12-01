#!/usr/bin/env python3
"""u01c_rail.mjs 的脚手架：往状态根里造「和原型那一屏同形」的真实数据。

只被浏览器验收脚本调用；分组 / Bot / 群聊 / 仓库 / 会话 / 消息 / 会话状态 / 候选 / 任务
全部走**生产代码的 store**（`ProtocolStore` / `BotStore` / `RepoStore` / `TaskStore` /
`CandidateStore`），不直接拼 SQL —— 外键与状态机由真实实现守门，验收才有意义。

三个**例外**，每个都有理由（而且只发生在种子这一侧，不影响产品代码）：

1. `threads.last_message_at` / `created_at` 用一条 UPDATE 调成固定时间。时间戳没有产品 API
   （消息插入时永远是"现在"），而截图比对需要「3 分钟前 / 1 天前」这类可复现的文案。
2. `sessions.state` 直接写成 `active`：这是内核在 `run.execute` 里做的同一件事
   （`set_session_state`），只是种子不起真回合。
3. `candidates` 的 `base_sha` / `head_sha` 是固定串：候选是 git 事实，种子没有 git；
   `.cnt` / 角标只读 `review_state`，不读 sha；`bots.origin_repo_id` 同理（它决定仓库行画
   「叠头像」还是「字母瓦片」，产品里由 `bot.create {originRepoId}` 写，种子补一行 UPDATE）。

命令行：`python u01c_seed.py <state_root> <repo_path> [<repo_path> ...]`

造的形状（与原型 `P:1018–1085` 的那一屏对齐，好让像素 diff 有意义）：

- 分组 核心（builder / reviewer）/ 维护（maintainer）——与原型那一屏逐行对齐；
- 群聊 postel 维护组（builder + reviewer）；
- 仓库按参数顺序：第 1 个 2 个待审候选、第 2 个 1 个、其余 0 个；
- builder 的会话状态 `active`（→ 状态点 `run`），reviewer 一条 `queued` 任务（→ `wait`），
  maintainer 有历史但空闲（→ `idle`）；
- 三个 Bot 的会话各一条消息，时间分别 ≈ 现在 / 3 分钟前 / 1 天前。
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from postel_studio.api.protocol_store import ProtocolStore, SettingsStore
from postel_studio.candidates import CANDIDATE_ID_PREFIX
from postel_studio.domain.models import (
    Candidate,
    Permission,
    Repo,
    Task,
    candidate_branch,
    repo_id,
    ulid,
)
from postel_studio.domain.protocol import Settings
from postel_studio.storage.db import (
    BotStore,
    CandidateStore,
    RepoStore,
    TaskStore,
)

#: 本地假 provider 的模型名（`u02_provider_stub.py` 对这个名字答话）。
U01C_MODEL: str = "u02-stub"


def _sql(conn_path: Path, statement: str, values: tuple[object, ...]) -> None:
    """种子专用的一行写入（见模块注释 1/3：时间戳与 origin_repo_id 没有产品 API）。"""
    import sqlite3

    conn = sqlite3.connect(str(conn_path))
    try:
        with conn:
            conn.execute(statement, values)
    finally:
        conn.close()


def _stamp_thread(conn_path: Path, thread_id: str, seconds_ago: float) -> None:
    """把一条会话的 last_message_at / created_at 调成固定时刻。"""
    stamp = time.time() - seconds_ago
    _sql(
        conn_path,
        "UPDATE threads SET last_message_at = ?, updated_at = ? WHERE thread_id = ?",
        (stamp, stamp, thread_id),
    )


def _mark_live(state_root: Path) -> int:
    """把「一个回合正在跑 / 一个派活在排队」写成当前状态（**内核启动之后**调用）。

    内核启动时的恢复逻辑会把上次连接遗留的 active 会话置 idle、queued 任务置 interrupted
    （S15 的诚实语义），所以「正在跑」这种状态只能在启动后写——这正是真回合发生时内核自己
    写的那两行（`set_session_state(active)` / `tasks.insert(queued)`）。
    """
    db = state_root / "state.db"
    protocol = ProtocolStore(db)
    bots = BotStore(db)
    tasks = TaskStore(db)
    try:
        builder = bots.find_by_name("builder", include_deleted=False)
        reviewer = bots.find_by_name("reviewer", include_deleted=False)
        if builder is None or reviewer is None:
            print("mark-live: 名册里没有 builder / reviewer", file=sys.stderr)
            return 1
        thread = protocol.list_threads(kind="bot", bot_id=builder.bot_id, limit=1)
        if thread:
            # 与内核 `runs.execute` 同一对写入口：先建会话行，再置 active。
            protocol.ensure_session(thread[0].thread_id, builder.bot_id)
            protocol.set_session_state(thread[0].thread_id, builder.bot_id, "active")
        tasks.insert(
            Task(
                task_id=f"tsk_{ulid()}",
                bot_id=reviewer.bot_id,
                trigger="dialogue",
                trigger_key=None,
                prompt="等一个评审结论",
                base_ref=None,
                state="queued",
                candidate_id=None,
                error_code=None,
                created_at=time.time(),
                started_at=None,
                ended_at=None,
            )
        )
        print("mark-live: builder session=active, reviewer task=queued")
    finally:
        bots.close()
        tasks.close()
        protocol.close()
    return 0


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: u01c_seed.py <state_root> <repo_path> [...] [--mark-live]", file=sys.stderr)
        return 2
    if "--mark-live" in sys.argv[2:]:
        return _mark_live(Path(sys.argv[1]))
    state_root = Path(sys.argv[1])
    repo_paths = [Path(item) for item in sys.argv[2:] if not item.startswith("--")]
    db = state_root / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2

    protocol = ProtocolStore(db)
    bots = BotStore(db)
    repos = RepoStore(db)
    tasks = TaskStore(db)
    candidates = CandidateStore(db)
    settings = SettingsStore(state_root / "settings.json")
    try:
        # 模型配置：D04 的 run 从 settings 解析 provider/model，所以验收要把本地 stub 写成
        # 默认模型（与 u02_seed 同一条路，走产品自己的 SettingsStore）。
        settings.write(Settings(default_provider="openai_chat", default_model=U01C_MODEL))

        core = protocol.create_folder("核心", position=0)
        upkeep = protocol.create_folder("维护", position=10)
        group = protocol.create_group("postel 维护组")

        builder = bots.create("builder", permission=Permission.L2, folder_id=core.folder_id)
        reviewer = bots.create("reviewer", permission=Permission.L2, folder_id=core.folder_id)
        maintainer = bots.create("maintainer", permission=Permission.L1, folder_id=upkeep.folder_id)
        for identity, color in (
            (builder, "#6A6BF5"),
            (reviewer, "#3EC5A8"),
            (maintainer, "#F5A03C"),
        ):
            protocol.update_bot_profile(identity.bot_id, {"color": color})
        protocol.add_members(group.group_id, [builder.bot_id, reviewer.bot_id])

        # 仓库（按参数顺序）：第 1 个 2 个待审、第 2 个 1 个、其余 0 个。
        repo_rows = []
        for path in repo_paths:
            repo = Repo(
                repo_id=repo_id(str(path)),
                path=str(path),
                origin_url=None,
                default_branch="main",
                added_at=time.time(),
                origin_hash=None,
            )
            repos.upsert(repo)
            repo_rows.append(repo)

        # 仓库行的头像来源：`bots.origin_repo_id`（产品里由 `bot.create {originRepoId}` 写）。
        # 没有产品 API 能改它，所以这里一行 UPDATE；它决定的是「叠头像」还是「字母瓦片」。
        def _own(bot_id: str, repo: Repo) -> None:
            _sql(
                db,
                "UPDATE bots SET origin_repo_id = ? WHERE bot_id = ?",
                (repo.repo_id, bot_id),
            )

        if repo_rows:
            _own(builder.bot_id, repo_rows[0])
            _own(reviewer.bot_id, repo_rows[0])
            _own(maintainer.bot_id, repo_rows[min(1, len(repo_rows) - 1)])

        # 三个 Bot 的会话 + 一条消息（时间戳见模块注释 1）。
        ages = {builder.bot_id: 0.0, reviewer.bot_id: 180.0, maintainer.bot_id: 86_400.0}
        for identity in (builder, reviewer, maintainer):
            thread = protocol.create_thread("bot", bot_id=identity.bot_id)
            protocol.insert_message(
                thread.thread_id,
                role="user",
                author_kind="user",
                bot_id=None,
                body=f"给 {identity.name} 的第一条消息",
            )
            protocol.insert_message(
                thread.thread_id,
                role="assistant",
                author_kind="bot",
                bot_id=identity.bot_id,
                body=f"{identity.name} 的回复",
            )
            _stamp_thread(db, thread.thread_id, ages[identity.bot_id])

        group_thread = protocol.create_thread("group", group_id=group.group_id)
        protocol.insert_message(
            group_thread.thread_id,
            role="user",
            author_kind="user",
            bot_id=None,
            body="群聊里的第一条消息",
        )
        _stamp_thread(db, group_thread.thread_id, 20 * 60)

        # 「正在跑 / 在排队」不在这里写：内核启动时的恢复逻辑会把它们改成 idle / interrupted
        # （S15 的诚实语义），所以那两个状态由 `--mark-live` 在**启动之后**写。
        now = time.time()

        # 待审候选：`candidate.list {repoId}` 是按 `tasks → bots.origin_repo_id` join 出来的
        # （候选表不冗余存 repo_id），所以「哪个仓库有几条」由**候选所属 Bot 的归属仓库**决定：
        # repoA 里 builder + reviewer 各 1 条 = 2；repoB 里 maintainer 1 条 = 1；repoC 为 0。
        owners = [(builder, repo_rows[0]), (reviewer, repo_rows[0])] if repo_rows else []
        if len(repo_rows) > 1:
            owners.append((maintainer, repo_rows[1]))
        for index, (owner, repo) in enumerate(owners):
            task_id = f"tsk_{ulid()}"
            tasks.insert(
                Task(
                    task_id=task_id,
                    bot_id=owner.bot_id,
                    trigger="local_event",
                    trigger_key=f"{repo.repo_id}-{index}",
                    prompt=f"#{index} 的派活",
                    base_ref="main",
                    state="succeeded",
                    candidate_id=None,
                    error_code=None,
                    created_at=now - 60 - index,
                    started_at=now - 50 - index,
                    ended_at=now - 40 - index,
                )
            )
            candidates.insert(
                Candidate(
                    candidate_id=f"{CANDIDATE_ID_PREFIX}{ulid()}",
                    task_id=task_id,
                    branch=candidate_branch("builder", task_id),
                    base_sha="0" * 40,
                    head_sha="1" * 40,
                    files_changed=1 + index,
                    insertions=3,
                    deletions=1,
                    review_state="local_only",
                    remote=None,
                    target=None,
                    created_at=now - 40 - index,
                )
            )

        print(
            "seeded folders="
            + ",".join(row.folder_id for row in (core, upkeep))
            + " bots="
            + ",".join(row.bot_id for row in (builder, reviewer, maintainer))
            + " group="
            + group.group_id
            + " repos="
            + ",".join(row.repo_id for row in repo_rows)
            + f" at={now:.0f}"
        )
    finally:
        bots.close()
        repos.close()
        tasks.close()
        candidates.close()
        protocol.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
