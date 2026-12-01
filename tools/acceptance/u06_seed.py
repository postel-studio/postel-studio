#!/usr/bin/env python3
"""u06_inbox.mjs / u06_dispatch.mjs 的脚手架：往状态根里造**真实的**提交（submission）。

只被浏览器验收脚本调用；走**生产代码的 service**（`RepoStore` / `BotStore` / `WorkstreamService`
/ `WorktreeProvider` / `SubmissionService`），不直接拼 SQL——状态机、分支与 squash 由真实实现
守门，验收才有意义。仓库本身是真的 git 仓库（真提交），`submission.create` 读的就是真 diff。

命令行：`python u06_seed.py <state_root> <work_dir>`

造的形状（规格 `docs/design/issues/U06-inbox.md` §3 的边界）：

- `proj` —— 正常仓库（README + `src/app.py`），三只 Bot（builder / reviewer / maintainer）
  加两只只为「多状态」存在的 worker（fixer / rejecter），全部归属 `proj`；
- 五条提交，覆盖 `open` / `in_review` / `changes_requested` / `accepted` / `rejected`：
  待审 = open + in_review = **2**，进行中 = in_review = **1**，要求修改 = **1**，已完成 = **1**，
  已拒绝 = **1**（规格 D3 的桶映射）；
- `empty` —— 空仓库（绑定着、0 条提交）：U06-S06 的空态用；
- 每条提交都真的走过：allocate 工作流 → 取工作区（V02 provider 写行）→ 真提交 →
  `submission.create` → 状态迁移。验收脚本用输出的 id 与内核对账。

输出一行 `seeded …`：`repos=` / `submissions=` / `bots=` / `counts=`（由 `SubmissionStore`
读回，不是这脚本自己数出来的）。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from postel_studio.api.protocol_store import ProtocolStore, SettingsStore
from postel_studio.api.submission_rpc import NoMaintainerRoster
from postel_studio.domain.models import Permission, Repo, repo_id
from postel_studio.domain.protocol import Settings
from postel_studio.gitops.worktree_provider import WorktreeProvider
from postel_studio.storage import paths
from postel_studio.storage.db import BotStore, RepoStore
from postel_studio.storage.repo_bindings import RepoBindingStore
from postel_studio.storage.submission_store import SubmissionStore
from postel_studio.storage.workstream_store import WorkstreamStore
from postel_studio.storage.worktree_store import WorktreeStore
from postel_studio.submission_service import SubmissionService, SubmitRequest
from postel_studio.workstream_service import AllocationRequest, WorkstreamService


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
        "user.name=U06 Seed",
        "-c",
        "user.email=u06@example.invalid",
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
    (repo / "README.md").write_text("# postel-demo\n\nU06 的收件箱种子。\n", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("print('base')\n", encoding="utf-8")
    _commit(repo, "feat: 初始化仓库")
    return repo


def make_empty(root: Path) -> Path:
    repo = _init(root / "empty")
    (repo / "README.md").write_text("# empty\n", encoding="utf-8")
    _commit(repo, "init")
    return repo


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: u06_seed.py <state_root> <work_dir>", file=sys.stderr)
        return 2
    state_root = Path(sys.argv[1])
    work = Path(sys.argv[2])
    db = state_root / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2
    repos = RepoStore(db)
    bots = BotStore(db)
    protocol = ProtocolStore(db)
    worktrees = WorktreeStore(db)
    workstreams = WorkstreamStore(db)
    submissions = SubmissionStore(db)
    bindings = RepoBindingStore(db)
    try:
        # 派活验收用本地 stub provider（真 HTTP + 真 SSE）：只有给了模型名时才写默认模型，
        # 收件箱验收不碰 settings（它不派活）。
        stub_model = os.environ.get("U06_STUB_MODEL", "").strip()
        if stub_model:
            settings = SettingsStore(state_root / "settings.json")
            settings.write(
                Settings(
                    default_provider="openai_chat",
                    default_model=stub_model,
                )
            )
        proj = make_proj(work)
        empty = make_empty(work)
        ids: dict[str, str] = {}
        for key, path in (("proj", proj), ("empty", empty)):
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
        roster = {}
        for name, permission, color in (
            ("builder", Permission.L1, "#6A6BF5"),
            ("reviewer", Permission.L2, "#3EC5A8"),
            ("maintainer", Permission.L1, "#F5A03C"),
            ("fixer", Permission.L1, "#9B5CF6"),
            ("rejecter", Permission.L1, "#F2622A"),
            # 派活的失败路径要一只 L0（只读）Bot。M4 的新建闭集不含 L0（create 会
            # NOT_SUPPORTED），所以先按 L1 建、再走 store 的 update 闭集改成 L0——这正是产品里
            # 「在 Charter 里把权限降下去」的同一行（U06-S08 的错误用例用它）。
            ("reader", Permission.L1, "#8E8E93"),
        ):
            identity = bots.create(name, permission=permission, origin_repo_id=ids["proj"])
            protocol.update_bot_profile(identity.bot_id, {"color": color})
            roster[name] = identity.bot_id
        bots.set_permission(roster["reader"], "L0")

        provider = WorktreeProvider(worktrees, worktrees_root=paths.worktrees_root())
        workstream_service = WorkstreamService(workstreams, repos, worktrees=worktrees)
        submission_service = SubmissionService(
            submissions,
            workstreams=workstreams,
            worktrees=worktrees,
            repos=repos,
            bindings=bindings,
            reviewers=NoMaintainerRoster(),
        )
        plan = (
            ("builder", "t1：候选详情与拒绝理由", "open", None),
            ("reviewer", "t2：收件箱空态与失败原因", "in_review", None),
            ("maintainer", "t3：worktree 回收提示", "changes_requested", "changes_requested"),
            ("fixer", "t4：集成后的 main 基线", "accepted", "accepted"),
            ("rejecter", "t5：被拒绝的改动", "rejected", "rejected"),
        )
        seeded: list[str] = []
        for index, (bot_name, title, target, decision) in enumerate(plan):
            bot_id = roster[bot_name]
            allocated = workstream_service.allocate(
                AllocationRequest(repo_id=ids["proj"], bot_id=bot_id)
            )
            request = workstream_service.acquire_request(allocated.record.workstream_id)
            checkout = Path(provider.acquire(request).record.path)
            (checkout / f"work-{index}.txt").write_text(
                f"{title}\n" * (index + 2), encoding="utf-8"
            )
            _commit(checkout, f"work: {title}")
            result = submission_service.submit(
                SubmitRequest(workstream_id=allocated.record.workstream_id, title=title)
            )
            submission_id = result.submission.submission_id
            if target == "in_review":
                submission_service.start_review(submission_id)
            elif decision is not None:
                submission_service.decide(
                    submission_id, decision, decided_by="human:you", body="seed"
                )
            seeded.append(submission_id)
        rows = submissions.list_for_repo(ids["proj"])
        counts = {
            state: 0
            for state in (
                "open",
                "in_review",
                "changes_requested",
                "accepted",
                "merged",
                "rejected",
                "abandoned",
            )
        }
        for record in rows:
            counts[record.state] = counts.get(record.state, 0) + 1
        print(
            "seeded"
            + f" repos={','.join(f'{k}:{v}' for k, v in ids.items())}"
            + f" submissions={','.join(seeded)}"
            + f" bots={roster['builder']},{roster['reviewer']},{roster['maintainer']}"
            + f",{roster['reader']}"
            + " counts="
            + ",".join(f"{k}:{v}" for k, v in counts.items())
        )
        return 0
    finally:
        bindings.close()
        submissions.close()
        workstreams.close()
        worktrees.close()
        protocol.close()
        bots.close()
        repos.close()


if __name__ == "__main__":
    sys.exit(main())
