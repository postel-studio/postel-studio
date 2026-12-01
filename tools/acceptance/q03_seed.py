#!/usr/bin/env python3
"""Q03's fixture: a real repository, a real audit log and real store rows to measure against.

Everything it creates is created through **production code** wherever production code exists:
bots/threads/messages go through `ProtocolStore` / `BotStore`, repositories through `RepoStore`,
and the audit log is written with the same row shape `RunAudit` appends. Three things are
scaffolding on purpose, because no product path can make them quickly:

* the 1 000-commit history is built by `git fast-import` (real commits, real trees — the same thing
  `git commit` would produce, ~1 000× faster);
* the 2 000-message thread is written straight through `ProtocolStore.insert_message` (a product
  path exists — the user sends them one by one — it is just not worth 2 000 round trips);
* the 100 000-line audit log is written as literal JSONL (the row shape is `RunAudit`'s).

Usage::

    python q03_seed.py <state_root> <work_dir>

Prints one JSON line: the ids/paths the harness needs. Exit 0 on success.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from postel_studio.api.protocol_store import ProtocolStore, SettingsStore
from postel_studio.domain.models import Permission, Repo, repo_id
from postel_studio.domain.protocol import Settings
from postel_studio.storage.db import BotStore, RepoStore

#: The model id `q03_provider_stub.py` answers for.
Q03_MODEL: str = "q03-stub"
#: Commits in the fixture repository (B1's "1 000-commit repository").
COMMITS: int = 1_000
#: Lines added on the feature branch (U4/B-unrelated: the page's worst honest diff).
DIFF_LINES: int = 3_000
#: Size of the tracked text file `repo.file` is measured on. Larger than `FILE_MAX_BYTES`
#: (512 KiB) on purpose: the measured case is the shipped cap in action (a truncated read), not a
#: file that happens to sit exactly on it.
BIG_FILE_BYTES: int = 1024 * 1024
#: `audit.jsonl` rows (B3's "large log").
AUDIT_ROWS: int = 100_000
#: Messages in the long thread (U3's "2 000-message thread").
LONG_THREAD_MESSAGES: int = 2_000

AUTHORS: tuple[tuple[str, str], ...] = (
    ("Ada Lovelace", "ada@example.invalid"),
    ("Grace Hopper", "grace@example.invalid"),
    ("Alan Turing", "alan@example.invalid"),
    ("Barbara Liskov", "barbara@example.invalid"),
)


def _git(cwd: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    """Scaffolding git: literal argv, no shell (05 §3.3's discipline)."""
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        shell=False,
        input=input_bytes,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"seed: git {args} failed: {result.stderr.decode('utf-8', 'replace')}")
    return result.stdout


def _fast_import_history(repo: Path, commits: int) -> None:
    """A real `commits`-long history on `main` via one `git fast-import` stream.

    Each commit appends one line to one of 50 files, so `--numstat` has real per-file material for
    `repo.stats` while the tree stays small. Author identity rotates over four people, so the
    contributor count is a real count and not one.
    """
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "--initial-branch=main")
    bodies: dict[str, list[str]] = {}
    stream = bytearray()
    base_ts = 1_700_000_000
    for ordinal in range(1, commits + 1):
        name, email = AUTHORS[ordinal % len(AUTHORS)]
        stamp = base_ts + ordinal * 60
        message = f"commit {ordinal}".encode()
        target = f"history/part-{ordinal % 50:02d}.txt"
        bodies.setdefault(target, []).append(f"change {ordinal}")
        content = ("\n".join(bodies[target]) + "\n").encode()
        stream += b"commit refs/heads/main\n"
        stream += f"mark :{ordinal}\n".encode()
        stream += f"author {name} <{email}> {stamp} +0000\n".encode()
        stream += f"committer {name} <{email}> {stamp} +0000\n".encode()
        stream += f"data {len(message)}\n".encode() + message + b"\n"
        if ordinal > 1:
            # `from` is a file-change-section command: it comes *after* the message data.
            stream += f"from :{ordinal - 1}\n".encode()
        stream += f"M 100644 inline {target}\n".encode()
        stream += f"data {len(content)}\n".encode() + content + b"\n"
    _git(repo, "fast-import", "--quiet", input_bytes=bytes(stream))
    _git(repo, "checkout", "-q", "-f", "main")


def _fixture_repo(work: Path) -> Path:
    """`<work>/fixture-repo`: 1 000 commits + a 512 KiB text file + a binary + a 3 000-line diff."""
    repo = work / "fixture-repo"
    _fast_import_history(repo, COMMITS)
    # The head tree: a text file larger than `FILE_MAX_BYTES` (`repo.file`'s worst cap: a truncated
    # read), a binary (the honest "not text"),
    # and a README so the code tab has something to show.
    line = "0123456789abcdef" * 8  # 128 chars
    big = "\n".join(f"{index:06d} {line}" for index in range(BIG_FILE_BYTES // (len(line) + 8)))
    (repo / "big.txt").write_text(big + "\n", encoding="utf-8")
    (repo / "logo.bin").write_bytes(bytes(range(256)) * 8)
    (repo / "README.md").write_text(
        "# Q03 fixture\n\nA real repository, measured on.\n", encoding="utf-8"
    )
    _git(repo, "add", "big.txt", "logo.bin", "README.md")
    _git(
        repo,
        "-c",
        "user.email=q03@example.invalid",
        "-c",
        "user.name=q03",
        "commit",
        "-q",
        "-m",
        "fixture: the large files",
    )
    main_sha = _git(repo, "rev-parse", "HEAD").decode().strip()
    # The feature branch: 3 000 changed lines, each ~40 chars -> ~120 KiB of patch, which
    # `repo.diff`'s shipped 100 000-char cap truncates. That is the page's worst honest case.
    _git(repo, "checkout", "-q", "-b", "feat/large-diff")
    (repo / "big-change.txt").write_text(
        "".join(f"line {index:04d} of the large diff\n" for index in range(DIFF_LINES)),
        encoding="utf-8",
    )
    _git(repo, "add", "big-change.txt")
    _git(
        repo,
        "-c",
        "user.email=q03@example.invalid",
        "-c",
        "user.name=q03",
        "commit",
        "-q",
        "-m",
        "feat: three thousand lines",
    )
    feat_sha = _git(repo, "rev-parse", "HEAD").decode().strip()
    _git(repo, "checkout", "-q", "main")
    assert main_sha and feat_sha
    return repo


def _audit_rows(state_root: Path, rows: int) -> Path:
    """`audit.jsonl` with `rows` real-shaped rows (B3's large log)."""
    path = state_root / "audit.jsonl"
    stamps = [1_700_000_000 + index for index in range(rows)]
    with path.open("w", encoding="utf-8") as handle:
        for index, stamp in enumerate(stamps):
            handle.write(
                json.dumps(
                    {
                        "at": stamp,
                        "botId": f"bot_{index % 7}",
                        "permission": "L1",
                        "action": "fs.read" if index % 3 else "fs.write",
                        "resource": "notes/input.txt" if index % 3 else "notes/output.txt",
                        "effect": "ALLOW",
                        "source": "tool",
                        "tool": "fs.read" if index % 3 else "fs.write",
                        "callId": f"call_{index:07d}",
                        "argsHash": f"{index:064x}"[:64],
                        "resultBytes": 32 + index % 4096,
                        "durationMs": index % 90,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    return path


def _bot_memory(state_root: Path, bot_id: str) -> Path:
    """The Bot's memory workspace must be a real git repository with the tool round-trip's input."""
    memory = state_root / "bots" / bot_id.lower()
    (memory / "notes").mkdir(parents=True, exist_ok=True)
    (memory / "notes" / "input.txt").write_text("round-trip input\n", encoding="utf-8")
    _git(memory, "init", "-q", "--initial-branch=main")
    _git(memory, "add", "notes/input.txt")
    _git(
        memory,
        "-c",
        "user.email=q03@example.invalid",
        "-c",
        "user.name=q03",
        "commit",
        "-q",
        "-m",
        "seed",
    )
    return memory


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: q03_seed.py <state_root> <work_dir>", file=sys.stderr)
        return 2
    state_root = Path(sys.argv[1])
    work = Path(sys.argv[2])
    work.mkdir(parents=True, exist_ok=True)
    db = state_root / "state.db"
    if not db.is_file():
        print(f"state.db 不存在：{db}", file=sys.stderr)
        return 2
    repo_path = _fixture_repo(work)
    audit = _audit_rows(state_root, AUDIT_ROWS)

    protocol = ProtocolStore(db)
    bots = BotStore(db)
    repos = RepoStore(db)
    settings = SettingsStore(state_root / "settings.json")
    try:
        settings.write(Settings(default_provider="openai_chat", default_model=Q03_MODEL))
        builder = bots.create("perf", permission=Permission.L1)
        # A second Bot whose one thread holds 2 000 messages: the page shows one thread per Bot
        # (`thread.list {limit:1}`), so U3's long thread needs its own Bot to be openable.
        longbot = bots.create("longthread", permission=Permission.L1)
        # `auto` is the point of T3: the tool round-trip must measure the tools, not the approval
        # park. It is still the product's own policy path (`policy_for("L1", "auto")`).
        for identity, color in ((builder, "#6A6BF5"), (longbot, "#3EC5A8")):
            protocol.update_bot_profile(identity.bot_id, {"approval_mode": "auto", "color": color})
        memory = _bot_memory(state_root, builder.bot_id)
        _bot_memory(state_root, longbot.bot_id)

        repos.upsert(
            Repo(
                repo_id=repo_id(str(repo_path)),
                path=str(repo_path),
                origin_url=None,
                default_branch="main",
                added_at=time.time(),
                origin_hash=None,
            )
        )

        # A fresh thread for the turn-latency loop (T1–T3) and for the event replay (T4).
        perf_thread = protocol.create_thread("bot", bot_id=builder.bot_id, title=None)
        # A second bot thread with 2 000 messages (U3). Rendered by the browser harness.
        long_thread = protocol.create_thread("bot", bot_id=longbot.bot_id, title="长线程")
        for index in range(LONG_THREAD_MESSAGES):
            is_user = index % 2 == 0
            protocol.insert_message(
                long_thread.thread_id,
                role="user" if is_user else "assistant",
                author_kind="user" if is_user else "bot",
                bot_id=None if is_user else longbot.bot_id,
                body=f"第 {index + 1} 条：这是长线程里的一句固定文本，用来把消息数堆到 2000。",
            )
        # A repo thread so the repository pages have a thread of their own (U04/U05 parity).
        repo_thread = protocol.create_thread("repo", repo_id=repo_id(str(repo_path)), title=None)
        print(
            json.dumps(
                {
                    "botId": builder.bot_id,
                    "longBotId": longbot.bot_id,
                    "botThreadId": perf_thread.thread_id,
                    "longThreadId": long_thread.thread_id,
                    "repoThreadId": repo_thread.thread_id,
                    "repoId": repo_id(str(repo_path)),
                    "repoPath": str(repo_path),
                    "memoryPath": str(memory),
                    "auditPath": str(audit),
                    "auditRows": AUDIT_ROWS,
                    "commits": COMMITS,
                    "diffLines": DIFF_LINES,
                    "longThreadMessages": LONG_THREAD_MESSAGES,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        return 0
    finally:
        repos.close()
        bots.close()
        protocol.close()


if __name__ == "__main__":
    sys.exit(main())
