#!/usr/bin/env python3
"""u05_submission.mjs 的脚手架：真仓库 + 真 Bot，以及两个**页面点不到**的 worker 侧动作。

只被浏览器验收脚本调用；仓库是真的 git 仓库（`git init` + 真提交），Bot 走生产 `BotStore`，
仓库绑定走生产 `RepoStore`（与 `u04_seed.py` 同一纪律：不直接拼 SQL，外键与唯一约束由真实现守门）。

为什么 `resubmit` / `cap` 在这里而不是页面上：

- `submission.resubmit` 是 V04 的方法，但 07 §4.14.3 的方法表里**没有**对应的 RPC 行
  （规格 §5「缺失的帧」第 1 条）。开新一轮是 Worker 的动作；页面只负责**读到**新一轮。
- `review.comment` / `review.decide` 有帧，但「10 轮上限」需要 10 次 decide + 10 次 resubmit，
  在浏览器里点 20 次只是把同一个服务调用搬进 UI。这里用生产 service 造出上限状态，
  页面要证明的是它**如实显示**这个状态（U05-S07/S08 的 `ROUNDS_EXCEEDED`）。

命令行：

    python tools/acceptance/u05_seed.py prepare <state_root> <work_dir>
    python tools/acceptance/u05_seed.py resubmit <state_root> <submission_id>
    python tools/acceptance/u05_seed.py cap <state_root> <submission_id>

`prepare` 输出一行 `seeded repo=<repoId> bots=<name:id,…> paths=<work_dir>`。
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from postel_studio.api.submission_rpc import NoMaintainerRoster
from postel_studio.domain.models import Permission, Repo, repo_id
from postel_studio.storage.db import BotStore, RepoStore
from postel_studio.storage.repo_bindings import RepoBindingStore
from postel_studio.storage.submission_store import SubmissionStore
from postel_studio.storage.workstream_store import WorkstreamStore
from postel_studio.storage.worktree_store import WorktreeStore
from postel_studio.submission_service import SubmissionService

#: Bot 名字：每个场景一个 Worker（提交是 per-workstream 的，同一 Bot 的第二次提交会 BUSY）。
WORKERS = ("builder", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth")


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.name=U05 Seed",
            "-c",
            "user.email=u05@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-C",
            str(cwd),
            *args,
        ],
        shell=False,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"seed: git {args} failed: {result.stderr.strip()}")
    return result.stdout


def make_repo(root: Path) -> Path:
    repo = root / "proj"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "--initial-branch=main")
    (repo / "README.md").write_text("# u05-demo\n\nm4 submission page\n", encoding="utf-8")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "app.py").write_text(
        "def reject(params):\n    reason = params.get('reason')\n    ...\n", encoding="utf-8"
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "feat: 初始化仓库")
    return repo


def _service() -> SubmissionService:
    """The production service with production stores (same construction as `api/app.py`)."""
    return SubmissionService(
        SubmissionStore(),
        workstreams=WorkstreamStore(),
        worktrees=WorktreeStore(),
        repos=RepoStore(),
        bindings=RepoBindingStore(),
        reviewers=NoMaintainerRoster(),
    )


def _checkout(submission_id: str) -> Path:
    """The workstream's checkout for one submission (the worker's own directory)."""
    service = _service()
    record = service.get(submission_id)
    if record is None:
        raise SystemExit(f"seed: 没有提交 {submission_id}")
    worktree = WorktreeStore().get(record.repo_id, record.bot_id)  # type: ignore[arg-type]
    if worktree is None:
        raise SystemExit("seed: 这个 Bot 没有工作区行")
    return Path(worktree.path)


def _commit_round(checkout: Path, round_no: int) -> str:
    target = checkout / f"round-{round_no}.txt"
    target.write_text(f"round {round_no}\n", encoding="utf-8")
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-q", "-m", f"round {round_no}")
    return _git(checkout, "rev-parse", "HEAD").strip()


def cmd_prepare(state_root: Path, work: Path) -> int:
    db = state_root / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2
    repo = make_repo(work)
    repos = RepoStore(db)
    bots = BotStore(db)
    try:
        rid = repo_id(str(repo))
        repos.upsert(
            Repo(
                repo_id=rid,
                path=str(repo),
                origin_url=None,
                default_branch="main",
                added_at=time.time(),
                origin_hash=None,
            )
        )
        created: dict[str, str] = {}
        # 每个 Worker 一条工作流 → 各自一个检出、一个分支，互不 BUSY（一批场景要并发存在）。
        for name in WORKERS:
            bot = bots.create(name, permission=Permission.L1, origin_repo_id=rid)
            created[name] = bot.bot_id
        maintainer = bots.create("maintainer", permission=Permission.L1, origin_repo_id=rid)
        created["maintainer"] = maintainer.bot_id
        # 审计卡要的是**真**行（audit.list 是 bot 维度的）：给每个 Worker 一条 ALLOW，
        # 给 builder 再补一条带绝对路径与凭据形态的 DENY —— 页面渲染前要脱敏（U04-S40 口径）。
        from postel_studio.storage import paths as state_paths

        for index, name in enumerate(WORKERS):
            state_paths.append_audit(
                {
                    "at": time.time() - 600 + index,
                    "botId": created[name],
                    "permission": "L1",
                    "action": "workspace.commit",
                    "resource": f"round-{index}.txt",
                    "effect": "ALLOW",
                    "source": "seed",
                    "tool": "workspace.commit",
                    "callId": f"seed-{index}",
                }
            )
        state_paths.append_audit(
            {
                "at": time.time() - 300,
                "botId": created["builder"],
                "permission": "L1",
                "action": "fs.read",
                "resource": "/home/seed/.ssh/id_rsa",
                "effect": "DENY",
                "source": "seed",
                "tool": "fs.read",
                "callId": "seed-deny",
            }
        )
        payload = {
            "repo": rid,
            "bots": created,
            "paths": str(work),
        }
        print("seeded " + json.dumps(payload, ensure_ascii=False))
        return 0
    finally:
        bots.close()
        repos.close()


def cmd_resubmit(state_root: Path, submission_id: str) -> int:
    """Commit one more worker round in the checkout, then open the next round through V04."""
    checkout = _checkout(submission_id)
    service = _service()
    record = service.get(submission_id)
    if record is None:
        print("seed: 未知提交", file=sys.stderr)
        return 2
    head = _commit_round(checkout, 900 + time.time_ns() % 1000)
    result = service.resubmit(submission_id)
    print(
        "resubmitted "
        + json.dumps(
            {
                "workerHead": head,
                "state": result.submission.state,
                "roundNo": result.round.round_no,
                "headSha": result.submission.head_sha,
                "squashed": result.squashed,
            }
        )
    )
    return 0


def cmd_cap(state_root: Path, submission_id: str) -> int:
    """Drive the round loop to the documented cap (10 rounds → ROUNDS_EXCEEDED)."""
    service = _service()
    checkout = _checkout(submission_id)
    rounds = 0
    while True:
        record = service.get(submission_id)
        if record is None:
            print("seed: 未知提交", file=sys.stderr)
            return 2
        if record.state != "changes_requested":
            break
        _commit_round(checkout, 1000 + rounds)
        result = service.resubmit(submission_id)
        rounds += 1
        if result.submission.state == "rejected":
            print(
                "capped "
                + json.dumps(
                    {
                        "rounds": len(service.rounds(submission_id)),
                        "state": result.submission.state,
                        "reason": "ROUNDS_EXCEEDED",
                    }
                )
            )
            return 0
        service.decide(submission_id, "changes_requested", decided_by="human:cap", body="再看一轮")
    print(
        "capped "
        + json.dumps({"rounds": len(service.rounds(submission_id)), "state": record.state})
    )
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    command = argv[1]
    if command == "prepare" and len(argv) >= 4:
        return cmd_prepare(Path(argv[2]), Path(argv[3]))
    if command == "resubmit" and len(argv) >= 4:
        return cmd_resubmit(Path(argv[2]), argv[3])
    if command == "cap" and len(argv) >= 4:
        return cmd_cap(Path(argv[2]), argv[3])
    print(f"未知命令或参数不足：{argv[1:]}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
