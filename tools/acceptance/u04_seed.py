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
- `binary` —— 带一个 PNG 的仓库（B4 / U04-S44：二进制文件不会被当文本渲染）；
- `hostile` / `https` / `localpath` —— 三种 origin（`javascript:` / https / 本地路径），
  U10 的 G2 用它证明只有可打开的地址才变成链接；
- `deep` —— 205 个提交的仓库：`repo.stats.window`（200）被截断，页面必须如实说出来；
- 三个 Bot（`builder` / `reviewer` / `maintainer`），其中 builder 归属 `proj`；
- 三条候选：`local_only` / `rejected` / `approved` —— Pull requests 页的三个状态与计数；
  再加一条 `local_only` 给**第二个**仓库（证明切仓库不串行）；
- 两个分组（`核心` / `维护`）—— U10 的「分组 `+` 建进分组」；
- 12 条归档任务（三种状态 + 两种耗时）—— U10 的 Actions 行与分页（page size 10）；
- 一条**真提交**（workstream → worktree.acquire → commit → submission.submit）——
  U04-S31 的「PR 行 → 提交页 → 返回」；
- 一个 GitHub 绑定（无账号）—— U10 的 Issues 读失败路径（真 `remote.issue.list` 的拒绝）。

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
    # U10：Security 页的 SECURITY.md 盒子与 Security policy 质量行来自 `repo.file`。
    (repo / "SECURITY.md").write_text(
        "# Security\n\nReport issues to security@example.invalid.\n", encoding="utf-8"
    )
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


def make_big(root: Path) -> Path:
    """A file over repo.file's 1 MiB cap (U04-S44 / 单文件视图的 truncated 分支)."""
    repo = _init(root / "big")
    (repo / "README.md").write_text("# big\n", encoding="utf-8")
    (repo / "big.txt").write_text("x" * (1024 * 1024 + 4096), encoding="utf-8")
    _commit(repo, "big")
    return repo


def make_origin(root: Path, name: str, origin: str) -> Path:
    """A repository whose `.git/config` carries `origin` (G2's fixture)."""
    repo = _init(root / name)
    (repo / "README.md").write_text(f"# {name}\n", encoding="utf-8")
    _commit(repo, "init")
    _git(repo, "remote", "add", "origin", origin)
    return repo


def make_deep(root: Path) -> Path:
    """205 commits: the bounded window (200) is shorter than the history (U04-S16)."""
    repo = _init(root / "deep")
    (repo / "README.md").write_text("# deep\n", encoding="utf-8")
    (repo / "old-only.txt").write_text("only the first commit touches this\n", encoding="utf-8")
    _commit(repo, "first")
    for index in range(204):
        (repo / "README.md").write_text(f"# deep {index}\n", encoding="utf-8")
        _commit(repo, f"c{index}")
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


def _seed_submission(db_path: Path, repo_key: str, bot_id: str) -> str:
    """A real submission through the shipped services: acquire → commit → submit.

    Nothing here is a shortcut around a production rule: `worktree.acquire` allocates the
    workstream branch and its checkout, the commit is a real git commit in that checkout, and
    `submission.submit` squashes + opens round 1 (the same three steps a worker takes).
    """
    from postel_studio.api.submission_rpc import NoMaintainerRoster
    from postel_studio.api.worktree_rpc import WorktreeRpc
    from postel_studio.api.worktrees import WorktreeService
    from postel_studio.gitops.worktree_provider import WorktreeProvider
    from postel_studio.storage.paths import worktrees_root
    from postel_studio.storage.repo_bindings import RepoBindingStore
    from postel_studio.storage.workstream_store import WorkstreamStore
    from postel_studio.storage.worktree_store import WorktreeStore
    from postel_studio.submission_service import SubmissionService, SubmitRequest
    from postel_studio.workstream_service import WorkstreamService

    db = RepoStore(db_path)
    bots = BotStore(db_path)
    worktrees = WorktreeStore(db_path)
    workstreams = WorkstreamStore(db_path)
    bindings = RepoBindingStore(db_path)
    try:
        provider = WorktreeProvider(worktrees, worktrees_root=worktrees_root())
        workstream_service = WorkstreamService(workstreams, db, worktrees=worktrees)
        rpc = WorktreeRpc(provider, WorktreeService(db, bots), db, bots, workstream_service)
        acquired = rpc.acquire({"repoId": repo_key, "botId": bot_id})
        path = Path(str(acquired["path"]))
        (path / "u10.txt").write_text("u10 seed\n", encoding="utf-8")
        _git(path, "add", "-A")
        _git(
            path,
            "-c",
            "user.name=U10 Seed",
            "-c",
            "user.email=u10@example.invalid",
            "commit",
            "-q",
            "-m",
            "u10: seed submission",
        )
        active = workstreams.active_for(repo_key, bot_id)
        if active is None:
            raise SystemExit("seed: worktree.acquire 没有留下 active workstream")
        service = SubmissionService(
            __import__(
                "postel_studio.storage.submission_store", fromlist=["SubmissionStore"]
            ).SubmissionStore(db_path),
            workstreams=workstreams,
            worktrees=worktrees,
            repos=db,
            bindings=bindings,
            reviewers=NoMaintainerRoster(),
        )
        result = service.submit(
            SubmitRequest(workstream_id=active.workstream_id, title="U10 seed submission")
        )
        return result.submission.submission_id
    finally:
        bindings.close()
        workstreams.close()
        worktrees.close()
        bots.close()
        db.close()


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
            "big": make_big(work),
            "deep": make_deep(work),
            "hostile": make_origin(work, "hostile", "javascript:alert(document.cookie)//"),
            "https": make_origin(work, "https", "https://github.com/octo/demo.git"),
            "localpath": make_origin(work, "localpath", "/tmp/postel-origin/seed.git"),
            "remote": make_origin(work, "remote", "https://github.com/octo/remote.git"),
        }
        ids: dict[str, str] = {}
        origins = {
            "hostile": "javascript:alert(document.cookie)//",
            "https": "https://github.com/octo/demo.git",
            "localpath": "/tmp/postel-origin/seed.git",
            "remote": "https://github.com/octo/remote.git",
        }
        for key, path in paths.items():
            rid = repo_id(str(path))
            origin = origins.get(key)
            repos.upsert(
                Repo(
                    repo_id=rid,
                    path=str(path),
                    origin_url=origin,
                    default_branch="main",
                    added_at=time.time(),
                    origin_hash=None,
                )
            )
            ids[key] = rid
        # GitHub 绑定（无账号）：Issues 页必须走真的 `remote.issue.list` 并把拒绝画出来。
        from postel_studio.domain.repos import RemoteKind, RepoBinding
        from postel_studio.storage.repo_bindings import RepoBindingStore

        bindings = RepoBindingStore()
        try:
            bindings.bind(
                repos.get(ids["remote"]),  # type: ignore[arg-type]
                binding=RepoBinding(
                    remote_kind=RemoteKind.GITHUB,
                    remote_owner="octo",
                    remote_name="remote",
                ),
            )
        finally:
            bindings.close()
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
        # U10：两个分组（rail 的「分组 +」用它证明建进分组）。
        folders = [protocol.create_folder(name) for name in ("核心", "维护")]
        # U10：12 条归档任务 → Actions 的第一页 10 条 + 「加载更多」的 2 条。
        task_ids: list[str] = []
        task_plan = [
            ("succeeded", "seed: 修一行 README", 1200),
            ("failed", "seed: 跑一次失败的测试", 800),
            ("queued", "seed: 排队中的派活", None),
            ("succeeded", "seed: 第二个成功", 4300),
            ("interrupted", "seed: 内核重启打断的派活", 500),
            ("cancelled", "seed: 手动停止的派活", 700),
            ("succeeded", "seed: 第三个成功", 2100),
            ("failed", "seed: 第二个失败", 1500),
            ("succeeded", "seed: 第四个成功", 3100),
            ("succeeded", "seed: 第七个成功", 2600),
            ("succeeded", "seed: 第五个成功", 900),
            ("succeeded", "seed: 第六个成功", 1800),
        ]
        for index, (state, prompt, duration) in enumerate(task_plan):
            created_at = time.time() - 60 * (index + 1)
            started = created_at + 2 if duration is not None else None
            ended = started + duration / 1000 if started is not None else None
            task = Task(
                task_id=f"u10t{index:022d}",
                bot_id=builder.bot_id,
                trigger="dialogue",
                trigger_key=None,
                prompt=prompt + "\n第二行不该出现在标题里",
                base_ref="main",
                state=state,
                candidate_id=None,
                error_code=None,
                created_at=created_at,
                started_at=started,
                ended_at=ended,
            )
            tasks.insert(task)
            task_ids.append(task.task_id)
        # U04-S31：一条**真提交**。走生产路径：worktree.acquire（workstream 分支 + 检出）→
        # 在检出里 commit → submission.submit（squash + 第 1 轮）。
        submission_id = _seed_submission(state_root / "state.db", ids["proj"], builder.bot_id)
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
            + f" tasks={','.join(task_ids)}"
            + f" folders={','.join(f.folder_id for f in folders)}"
            + f" submission={submission_id}"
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
