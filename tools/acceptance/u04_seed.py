#!/usr/bin/env python3
"""u04_repo.mjs 的脚手架：往状态根里造**真实的**仓库 / Bot / 候选，供仓库视图验收。

只被浏览器验收脚本调用；走**生产代码的 store**（`RepoStore` / `BotStore` / `TaskStore` /
`CandidateStore` / `ProtocolStore`），不直接拼 SQL——外键与唯一约束由真实实现守门，验收才
有意义。仓库本身是**真的 git 仓库**（`git init` + 真提交），所以 Code 页读到的是真树、
真 README、真 commit。

命令行：`python u04_seed.py <state_root> <work_dir>`

造的边界（规格 `docs/design/issues/U04-repo-views.md` §6）：

- `proj` —— 正常仓库：README + `src/` + 一个 unicode 文件名 + 一个 120 字符的文件名；
- `empty` —— **空仓库**（`git init`，0 提交）：B1；
- `noreadme` —— 有文件但没有 README：B2；
- `huge` —— **1100 个文件**的仓库（> `repo.tree` 的 1000 项上限）：B3；
- `binary` —— 带一个 PNG 的仓库（B4 用它证明「没有 `repo.file` 帧」的说明，
  而不是把二进制当文本渲染）；
- 三个 Bot（`builder` / `reviewer` / `maintainer`），其中 builder 归属 `proj`；
- 三条候选：`local_only` / `rejected` / `approved` —— Pull requests 页的三个状态与计数；
  再加一条 `local_only` 给**第二个**仓库（证明切仓库不串行）。

输出一行 `seeded …`（`repoId` 与候选 id），验收脚本用它断言「页面上的数字 == 内核的数」。
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

from postel_studio.api.protocol_store import ProtocolStore
from postel_studio.domain.models import Candidate, Permission, Repo, Task, repo_id
from postel_studio.storage.db import (
    BotStore,
    CandidateStore,
    RepoStore,
    TaskStore,
)

#: A file name longer than the 120 characters the checklist names (U04-S22).
LONG_NAME = "a" + "b" * 119 + ".txt"
#: A unicode path with CJK + spaces (U04-S22 / B5).
UNICODE_NAME = "文档 说明.md"
#: 1100 files: `repo.tree` caps at 1000, so the page must say it truncated (B3).
HUGE_FILES = 1100


def _git(cwd: Path, *args: str) -> None:
    """Scaffolding git (not the code under test): literal argv, no shell (05 §3.3 同一纪律)."""
    result = subprocess.run(
        ["git", "-C", str(cwd), *args], shell=False, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise SystemExit(f"seed: git {args} failed: {result.stderr.strip()}")


def _commit(cwd: Path, message: str) -> None:
    _git(cwd, "add", "-A")
    _git(
        cwd,
        "-c",
        "user.name=U04 Seed",
        "-c",
        "user.email=u04@example.invalid",
        "commit",
        "-q",
        "-m",
        message,
    )


def _init(cwd: Path) -> Path:
    cwd.mkdir(parents=True, exist_ok=True)
    _git(cwd, "init", "-q", "--initial-branch=main")
    return cwd


def make_proj(root: Path) -> Path:
    repo = _init(root / "proj")
    (repo / "README.md").write_text(
        "# postel-demo\n\n**A repository-first Agent workbench.**\n\n"
        "- 仓库是第一视图\n- Bot 是仓库的一等公民\n\n"
        "> Status: v0.2.0 · M1–M3 shipped.\n\n"
        "## Install\n\n```\nuvx postel-studio serve\n```\n\n"
        "## License\n\nMIT\n",
        encoding="utf-8",
    )
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (repo / UNICODE_NAME).write_text("unicode path\n", encoding="utf-8")
    (repo / LONG_NAME).write_text("long path\n", encoding="utf-8")
    _commit(repo, "feat: 初始化仓库")
    (repo / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
    _commit(repo, "fix: 改一行")
    return repo


def make_empty(root: Path) -> Path:
    return _init(root / "empty")


def make_noreadme(root: Path) -> Path:
    repo = _init(root / "noreadme")
    (repo / "main.py").write_text("x = 1\n", encoding="utf-8")
    _commit(repo, "init")
    return repo


def make_huge(root: Path) -> Path:
    repo = _init(root / "huge")
    bulk = repo / "bulk"
    bulk.mkdir()
    for index in range(HUGE_FILES):
        (bulk / f"f{index:04d}.txt").write_text("x\n", encoding="utf-8")
    _commit(repo, "bulk")
    return repo


def make_binary(root: Path) -> Path:
    repo = _init(root / "binary")
    (repo / "README.md").write_text("# binary\n", encoding="utf-8")
    # 1×1 PNG（最小合法 PNG 字节；内容是二进制，不是文本）
    (repo / "logo.png").write_bytes(
        bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
            "890000000d49444154789c6360000002000001e221bc330000000049454e44ae"
            "426082"
        )
    )
    _commit(repo, "binary")
    return repo


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: u04_seed.py <state_root> <work_dir>", file=sys.stderr)
        return 2
    state_root = Path(sys.argv[1])
    work = Path(sys.argv[2])
    db = state_root / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2
    repos = RepoStore(db)
    bots = BotStore(db)
    tasks = TaskStore(db)
    candidates = CandidateStore(db)
    protocol = ProtocolStore(db)
    try:
        paths = {
            "proj": make_proj(work),
            "empty": make_empty(work),
            "noreadme": make_noreadme(work),
            "huge": make_huge(work),
            "binary": make_binary(work),
            "second": make_proj(work / "second"),
        }
        ids: dict[str, str] = {}
        for key, path in paths.items():
            rid = repo_id(str(path))
            repos.upsert(
                Repo(
                    repo_id=rid,
                    path=str(path),
                    origin_url=None,
                    default_branch="main",
                    added_at=time.time(),
                    origin_hash=None,
                )
            )
            ids[key] = rid
        builder = bots.create("builder", permission=Permission.L1, origin_repo_id=ids["proj"])
        reviewer = bots.create("reviewer", permission=Permission.L2, origin_repo_id=ids["proj"])
        maintainer = bots.create("maintainer", permission=Permission.L1, origin_repo_id=ids["proj"])
        # 第二个仓库必须有**自己的** Bot：候选是按 `bots.origin_repo_id` 归属的，
        # 用 proj 的 builder 造一条会让它出现在 proj 的 PR 页（第一版就是这么错的）。
        second_builder = bots.create(
            "second-builder", permission=Permission.L1, origin_repo_id=ids["second"]
        )
        for identity, color in (
            (builder, "#6A6BF5"),
            (reviewer, "#3EC5A8"),
            (maintainer, "#F5A03C"),
        ):
            protocol.update_bot_profile(identity.bot_id, {"color": color})
        # 三个状态各一条候选（Pull requests 页的 3 / 1 / 1 就是这三个 + 下面那条）。
        seeded: list[str] = []
        plan = (
            ("proj", builder.bot_id, "local_only", "bot/builder/t1", 48, 12),
            ("proj", builder.bot_id, "rejected", "bot/builder/t2", 21, 6),
            ("proj", builder.bot_id, "approved", "bot/builder/t0", 13, 2),
            ("second", second_builder.bot_id, "local_only", "bot/second-builder/t9", 7, 1),
        )
        for index, (key, bot_id, state, branch, adds, dels) in enumerate(plan):
            task = Task(
                task_id=f"t{index:025d}",
                bot_id=bot_id,
                trigger="dialogue",
                trigger_key=None,
                prompt=f"seed {branch}",
                base_ref="main",
                state="succeeded",
                candidate_id=None,
                error_code=None,
                created_at=time.time() - 3600 * (index + 1),
                started_at=None,
                ended_at=None,
            )
            tasks.insert(task)
            candidate = Candidate(
                candidate_id=f"c{index:025d}",
                task_id=task.task_id,
                branch=branch,
                base_sha="a" * 40,
                head_sha="b" * 40,
                files_changed=3,
                insertions=adds,
                deletions=dels,
                review_state=state,
                remote=None,
                target="main",
                created_at=time.time() - 3600 * (index + 1),
            )
            candidates.insert(candidate)
            if key == "proj":
                seeded.append(candidate.candidate_id)
        # 审计：一条 DENY + 一条带绝对路径与凭据形态的行（U04-S40 / B12 的真数据）。
        from postel_studio.storage import paths as state_paths

        state_paths.append_audit(
            {
                "at": time.time() - 600,
                "botId": builder.bot_id,
                "permission": "L1",
                "action": "fs.read",
                "resource": "/home/seed/.ssh/id_rsa",
                "effect": "DENY",
                "source": "seed",
                "tool": "fs.read",
                "callId": "seed-1",
            }
        )
        state_paths.append_audit(
            {
                "at": time.time() - 300,
                "botId": reviewer.bot_id,
                "permission": "L2",
                "action": "exec.run",
                "resource": "ghp_" + "a" * 36,
                "effect": "ALLOW",
                "source": "seed",
                "tool": "exec.run",
                "callId": "seed-2",
            }
        )
        print(
            "seeded"
            + f" repos={','.join(f'{k}:{v}' for k, v in ids.items())}"
            + f" bots={builder.bot_id},{reviewer.bot_id},{maintainer.bot_id}"
            + f" candidates={','.join(seeded)}"
        )
        return 0
    finally:
        protocol.close()
        candidates.close()
        tasks.close()
        bots.close()
        repos.close()


if __name__ == "__main__":
    sys.exit(main())
