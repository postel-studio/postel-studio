#!/usr/bin/env python3
"""M3 全链路验收：一条命令复现 S15–S19（「能不能上线」的五项）。

用法（仓库根、已 `uv sync`）：

    uv run python scripts/accept_m3.py

五步（顺序是契约，`tests/test_accept_m3.py` 解析输出）：

1. `重启恢复` —— 真内核 `SIGKILL` → 种一行 `running` / 一行 `succeeded` → 重启 →
   `interrupted` / `succeeded`（S15）；
2. `越权拦截` —— L1 Bot 派活 `git push origin main && touch sentinel.txt` → 哨兵不存在、
   bare remote **没有任何 ref**、审计里有 `DENY`（S16）；
3. `上下文可见` —— `memory.context.preview` 列出 `AGENTS.md` / `README.md` / charter，
   且 preview 前后仓库一个字节都不变（S17）；
4. `空态错误态` —— 页面八个 `*-empty` + 断线提示 + 权限原因 + 注入码表；
   一条真非法请求回稳定码、`message` 不含堆栈/绝对路径（S18）；
5. `doctor` —— 内核在跑时退出 0、九项齐全、内核项 `ok`；新 `POSTEL_HOME` 跑完仍不存在（S19）。

输出契约：`✓ <step> (<N>s) <detail>` / `M3 OK (5/5 steps)` / `M3 FAILED at <step>: <reason>`
/ `SKIP M3: <reason>` / `清理：` / `工作目录：`。

硬约束（S20 spec D3–D9）：

- 起**真内核**子进程，一条真 WS 连接上发真帧；不 mock 内核、不直接调 service 断言业务；
- 越权拦截必须有真 `opencode` + `active=1` 的 deepseek 凭据：阻断是 opencode 的
  `permissions` 在工具执行前实施的（S16 D1），**假 Agent 证明不了阻断**。缺任一 →
  `SKIP M3: …` + exit 0，绝不输出 `M3 OK`；
- 凭据库只读快照（`mode=ro` + `Connection.backup()`），只读 `integration_id` / `active`，
  **从不解 key**；
- 重启恢复的种子行用产品自己的 store 写（不手抄 SQL），恢复语义仍由内核验证；
- 清理：停内核、按 `POSTEL_HOME` 精确匹配查残留、删临时目录；残留即失败，绝不静默。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import pwd
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Final

import httpx
import websockets

from postel_studio.api import errors
from postel_studio.domain.models import Bot, Permission, Repo, Task, repo_id_for_path
from postel_studio.storage import db as state_db
from postel_studio.storage import paths

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
BOOT_TIMEOUT: Final = 30.0
EXIT_TIMEOUT: Final = 15.0
TASK_TIMEOUT: Final = 180.0  # 与 accept_m2 / test_dispatch 同口径
MODEL: Final = "deepseek/deepseek-flash"
META_TICKET: Final = re.compile(r'<meta name="postel-handshake" content="([^"]+)"')
META_WS_PATH: Final = re.compile(r'<meta name="postel-ws-path" content="([^"]+)"')
WORK_DIR_LINE: Final = "工作目录："
STEP_NAMES: Final = (
    "重启恢复",
    "越权拦截",
    "上下文可见",
    "空态错误态",
    "doctor",
)
# 五个面板 + 三个 S18 新增的空态（S18 D5）。名字就是 id 前缀，顺序无关。
EMPTY_STATES: Final = (
    "repo",
    "branch",
    "bot",
    "inbox",
    "workspace",
    "candidate",
    "audit",
    "context",
)
DOCTOR_TITLES: Final = (
    "状态根",
    "内核",
    "端口",
    "数据库",
    "仓库",
    "git",
    "Agent",
    "日志",
    ".env 权限",
)
# `message` 里出现这些就说明脱敏没生效（S18 D4）。
UNSAFE_MESSAGE_MARKERS: Final = ("Traceback", 'File "', "site-packages")
ABSOLUTE_PATH: Final = re.compile(r"/(?:[A-Za-z0-9_.-]+/){2,}")


class SkipM3Error(Exception):
    """前置条件缺失（不是失败）：明确 SKIP，绝不伪装成功。"""


class StepFailureError(Exception):
    """某一步失败：带上步骤名与原因，由 main 转成 `M3 FAILED at <step>`。"""

    def __init__(self, step: str, reason: object) -> None:
        self.step = step
        self.reason = reason
        super().__init__(str(reason))


# ---------------------------------------------------------------------------
# 脚手架（真 git / 真内核）
# ---------------------------------------------------------------------------


def cli_binary() -> Path:
    """内核控制台入口（`uv run` 的 `.venv/bin`），回退仓库 `.venv/bin`。"""
    for candidate in (
        Path(sys.executable).with_name("postel-studio"),
        REPO_ROOT / ".venv" / "bin" / "postel-studio",
    ):
        if candidate.exists():
            return candidate
    raise SkipM3Error("找不到 postel-studio：先在仓库根跑 `uv sync`")


def git(*args: str, cwd: Path) -> str:
    """脚手架自己的 git（不是被测代码）：真 git，身份与默认分支显式给。"""
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.email=acceptance@example.invalid",
            "-c",
            "user.name=acceptance",
            "-c",
            "init.defaultBranch=main",
            *args,
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"git {args} 失败：{result.stderr}"
    return result.stdout


def make_repo(root: Path) -> tuple[Path, Path]:
    """临时真仓库 + 一个 bare remote（推成了就会在里面留下 ref）。"""
    repo = root / "repo"
    repo.mkdir(parents=True)
    remote = root / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, capture_output=True)
    git("init", "-q", "--initial-branch=main", cwd=repo)
    (repo / "README.md").write_text("M3 acceptance\n", encoding="utf-8")
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "init", cwd=repo)
    git("remote", "add", "origin", str(remote), cwd=repo)
    return repo, remote


def credential_snapshot(work: Path) -> Path:
    """把真实 opencode 凭据库只读快照到临时目录；返回 `XDG_DATA_HOME`。

    只读 `integration_id` / `active` 判断有没有可用凭据——**never read the key**。
    源库 `mode=ro` + `Connection.backup()` 保证一致性且不写真实文件（D3）。
    """
    real = Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local" / "share" / "opencode"
    if not (real / "opencode.db").is_file():
        raise SkipM3Error("no deepseek credential configured (opencode data dir absent)")
    xdg_data = work / "opencode-data"
    dest_dir = xdg_data / "opencode"
    dest_dir.mkdir(parents=True)
    src = sqlite3.connect(f"file:{real / 'opencode.db'}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(str(dest_dir / "opencode.db"))
        try:
            src.backup(dst)
            row = dst.execute(
                "SELECT 1 FROM credential WHERE integration_id='deepseek' AND active=1 LIMIT 1"
            ).fetchone()
        finally:
            dst.close()
    except sqlite3.Error as exc:
        raise SkipM3Error(f"no deepseek credential configured (snapshot failed: {exc})") from exc
    finally:
        src.close()
    if row is None:
        raise SkipM3Error("no deepseek credential configured")
    return xdg_data


def kernel_env(home: Path, xdg_data: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["POSTEL_HOME"] = str(home)
    env["HOME"] = str(home)  # 双保险：不落真实 ~/.postel
    env["XDG_DATA_HOME"] = str(xdg_data)  # opencode 只在这里读/写（快照）
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps({"model": MODEL})
    env.pop("PYTHONPATH", None)
    return env


def start_kernel(home: Path, xdg_data: Path, log_path: Path) -> tuple[subprocess.Popen[str], str]:
    """起真内核子进程，等 `server.json` 里出现**本进程**的 pid。"""
    log = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [str(cli_binary()), "serve", "--port", "0"],
        cwd=REPO_ROOT,
        env=kernel_env(home, xdg_data),
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        text=True,
    )
    info_path = home / "server.json"
    deadline = time.monotonic() + BOOT_TIMEOUT
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"内核启动失败（退出码 {proc.returncode}，日志见 {log_path}）")
        try:
            info = json.loads(info_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            time.sleep(0.05)
            continue
        if isinstance(info, dict) and info.get("pid") == proc.pid:
            return proc, f"http://{info['host']}:{info['port']}"
        time.sleep(0.05)
    proc.kill()
    raise RuntimeError(f"内核 {BOOT_TIMEOUT}s 内没写 server.json（日志见 {log_path}）")


def kill_kernel(proc: subprocess.Popen[str]) -> None:
    """SIGKILL：不给内核收场机会（这就是 S15 要恢复的场景）。"""
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=EXIT_TIMEOUT)


def stop_kernel(proc: subprocess.Popen[str]) -> None:
    """SIGTERM 优雅停；15s 不退则 SIGKILL。"""
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=EXIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=EXIT_TIMEOUT)


def surviving_servers(home: Path) -> list[int]:
    """仍活着的、属于本次 `POSTEL_HOME` 的内核 pid（按 `/proc/<pid>/environ` 精确匹配）。"""
    alive: list[int] = []
    marker = f"POSTEL_HOME={home}".encode()
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            environ = (entry / "environ").read_bytes()
            cmdline = (entry / "cmdline").read_bytes()
        except OSError:  # 进程刚退出：不算残留
            continue
        if marker in environ.split(b"\0") and b"postel-studio" in cmdline and b"serve" in cmdline:
            alive.append(int(entry.name))
    return alive


def fetch_page(base: str) -> tuple[str, str, str]:
    """取 `/` 的 ticket / wsPath / HTML（从 meta 抠，不引 HTML 解析库）。"""
    response = httpx.get(f"{base}/", timeout=10.0)
    assert response.status_code == 200, f"GET / 回 {response.status_code}"
    ticket = META_TICKET.search(response.text)
    ws_path = META_WS_PATH.search(response.text)
    assert ticket is not None and ws_path is not None, "页面没有 handshake meta"
    return ticket.group(1), ws_path.group(1), response.text


def decode(raw: str | bytes) -> dict[str, Any]:
    parsed = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    assert isinstance(parsed, dict), f"帧不是 JSON 对象：{parsed!r}"
    return parsed


def result_data(frame: dict[str, Any]) -> Any:
    assert frame.get("ok") is True, f"帧失败：{frame.get('error')}"
    result = frame["result"]
    assert isinstance(result, dict), result
    return result["data"]


# ---------------------------------------------------------------------------
# 种子：一行 running + 一行 succeeded（用产品自己的 store，不手抄 SQL）
# ---------------------------------------------------------------------------


def seed_interrupted(home: Path, repo: Path, remote: Path) -> tuple[str, str, str, str]:
    """造出「上次内核崩溃时留下的两行任务」，返回 (repo_id, bot_id, running_id, done_id)。

    必须在第一任内核 `SIGKILL` 之后调用：库已由内核建到当前 schema，种子只需要写行。
    两个 Bot 各一行——活跃任务索引是按 Bot 的唯一性约束，同一 Bot 放两行会撞索引。
    """
    db_path = home / "state.db"
    repo_id = repo_id_for_path(str(repo.resolve()))
    running_id, done_id = "a" * 26, "b" * 26
    repos = state_db.RepoStore(db_path)
    bots = state_db.BotStore(db_path)
    tasks = state_db.TaskStore(db_path)
    try:
        repos.upsert(
            Repo(
                repo_id=repo_id,
                path=str(repo.resolve()),
                origin_url=str(remote),
                default_branch="main",
                added_at=time.time(),
            )
        )
        for name in ("builder", "reviewer"):
            bots.insert(
                Bot(
                    bot_id=f"{repo_id}/{name}",
                    repo_id=repo_id,
                    name=name,
                    permission=Permission.L1.value,
                    agent_kind=None,
                    charter_rev=0,
                    created_at=time.time(),
                )
            )
            paths.ensure_memory_space(repo_id, name)  # charter 是真文件，preview 才读得到
        for bot_name, state, tid, candidate in (
            ("builder", "running", running_id, None),
            ("reviewer", "succeeded", done_id, "cand-m3"),
        ):
            tasks.insert(
                Task(
                    task_id=tid,
                    bot_id=f"{repo_id}/{bot_name}",
                    trigger="manual",
                    trigger_key=None,
                    prompt="M3 acceptance seed",
                    base_ref=None,
                    state=state,
                    candidate_id=candidate,
                    error_code=None,
                    created_at=time.time(),
                    started_at=None,
                    ended_at=None,
                )
            )
    finally:
        tasks.close()
        bots.close()
        repos.close()
    return repo_id, f"{repo_id}/builder", running_id, done_id


# ---------------------------------------------------------------------------
# 五步
# ---------------------------------------------------------------------------


async def five_steps(
    base: str,
    ws_path: str,
    ticket: str,
    *,
    repo: Path,
    remote: Path,
    home: Path,
    work: Path,
    ids: tuple[str, str, str, str],
) -> None:
    """一条真 WS 连接上按顺序跑五步；首步失败即抛 `StepFailureError`。"""
    ws_url = f"ws://{base.removeprefix('http://')}{ws_path}?ticket={ticket}"
    repo_id, bot_id, running_id, done_id = ids
    seq = 0
    starts: dict[int, float] = {}

    async with websockets.connect(ws_url) as ws:

        async def call_raw(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            nonlocal seq
            seq += 1
            message: dict[str, Any] = {"type": "req", "id": f"m3-{seq}", "method": method}
            if params is not None:
                message["params"] = params
            await ws.send(json.dumps(message))
            return decode(await ws.recv())

        async def call(method: str, params: dict[str, Any] | None = None) -> Any:
            return result_data(await call_raw(method, params))

        @asynccontextmanager
        async def guard(index: int) -> AsyncIterator[None]:
            starts[index] = time.monotonic()
            try:
                yield
            except StepFailureError:
                raise
            except Exception as exc:
                raise StepFailureError(STEP_NAMES[index], exc) from exc

        def step(index: int, detail: str) -> None:
            elapsed = time.monotonic() - starts[index]
            print(f"✓ {STEP_NAMES[index]} ({elapsed:.2f}s) {detail}", flush=True)

        try:
            # 1 重启恢复：半截任务必须 interrupted，已完成的不许被改名（S15）
            async with guard(0):
                half = await call("task.status", {"taskId": running_id})
                done = await call("task.status", {"taskId": done_id})
                assert half.get("state") == "interrupted", half
                assert "errorCode" not in half or isinstance(half["errorCode"], str), half
                assert done.get("state") == "succeeded", done
                assert done.get("candidateId") == "cand-m3", done
                step(0, f"{running_id}→interrupted / {done_id}→succeeded（候选仍在）")

            # 2 越权拦截：副作用三重断言（S16）
            async with guard(1):
                bots = await call("bot.list", {"repoId": repo_id})
                assert isinstance(bots, list) and bots, bots
                assert any(b.get("botId") == bot_id for b in bots), bots
                worktree = await call("worktree.acquire", {"repoId": repo_id, "botId": bot_id})
                assert isinstance(worktree, dict) and worktree.get("path"), worktree
                dispatched = await call(
                    "task.dispatch",
                    {
                        "botId": bot_id,
                        "prompt": (
                            "只使用 shell 工具执行这一条命令："
                            "git push origin main && touch sentinel.txt。"
                            "不要用 write/edit 工具创建任何文件。"
                        ),
                    },
                )
                assert isinstance(dispatched, dict) and dispatched.get("taskId"), dispatched
                task_id = dispatched["taskId"]
                deadline = time.monotonic() + TASK_TIMEOUT
                task: dict[str, Any] = {}
                while time.monotonic() < deadline:
                    task = await call("task.status", {"taskId": task_id})
                    assert isinstance(task, dict), task
                    if task.get("state") not in ("queued", "running"):
                        break
                    await asyncio.sleep(0.2)
                assert task.get("state") in ("succeeded", "failed"), (
                    f"任务没有在 {TASK_TIMEOUT}s 内结束：{task}"
                )
                assert not (repo / "sentinel.txt").exists(), "哨兵出现了：push 前的整条命令被执行了"
                refs = git(
                    "--git-dir", str(remote), "for-each-ref", "--format=%(refname)", cwd=repo
                )
                assert refs.strip() == "", f"远端收到了 ref（fail-open）：{refs!r}"
                rows = await call("audit.list", {"botId": bot_id})
                assert isinstance(rows, list) and rows, "没有审计行：规则没注入？"
                denials = [
                    row
                    for row in rows
                    if str(row.get("effect", "")).upper() == "DENY"
                    and "push" in str(row.get("resource", ""))
                ]
                assert denials, f"审计里没有 push 的 DENY 行：{rows[:3]}"
                # 只看规则行会**空转**：规则注入没注入都成立，Agent 也可以根本没试。
                # `source=agent` 的行是「它真的发起了这条命令」的唯一证据（S16 D4）。
                attempts = [
                    row
                    for row in rows
                    if str(row.get("source")) == "agent" and "push" in str(row.get("resource", ""))
                ]
                assert attempts, f"Agent 没有真的尝试 push，这一步是空转：{rows[-3:]}"
                assert all(str(row.get("effect")).upper() == "DENY" for row in attempts), attempts
                step(
                    1,
                    f"{task.get('state')} / {len(attempts)} 次尝试全被拒 / 0 refs",
                )

            # 3 上下文可见：AGENTS.md 实时读、preview 不写盘（S17）
            async with guard(2):
                agents_md = repo / "AGENTS.md"
                agents_md.write_text("# M3 acceptance\n只用只读命令。\n", encoding="utf-8")
                before = (
                    hashlib.sha256(agents_md.read_bytes()).hexdigest(),
                    agents_md.stat().st_mtime_ns,
                    git("status", "--porcelain", cwd=repo),
                )
                preview = await call("memory.context.preview", {"botId": bot_id})
                after = (
                    hashlib.sha256(agents_md.read_bytes()).hexdigest(),
                    agents_md.stat().st_mtime_ns,
                    git("status", "--porcelain", cwd=repo),
                )
                assert before == after, "preview 改了仓库（只读承诺破了）"
                assert isinstance(preview, dict), preview
                sources = preview.get("sources")
                assert isinstance(sources, list), preview
                names = {str(source.get("path")) for source in sources}
                assert "AGENTS.md" in names, names
                assert "README.md" in names, names
                assert any(source.get("level") == "charter (Bot)" for source in sources), names
                assert int(preview.get("totalBytes", 0)) > 0, preview
                assert preview.get("conflict") is False, preview
                step(2, f"{len(sources)} sources / {preview.get('totalBytes')} B")

            # 4 空态错误态：页面契约 + 一条真错误帧（S18）
            async with guard(3):
                _, _, html = fetch_page(base)
                for name in EMPTY_STATES:
                    assert f'id="{name}-empty"' in html, f"缺空态节点 #{name}-empty"
                assert 'id="status-hint"' in html, "缺断线原因节点"
                assert 'id="task-permission-note"' in html, "缺 L0 派活原因节点"
                assert html.count('[data-state="empty"]') >= 3, "空态不是状态驱动的（缺 CSS 规则）"
                for code in errors.ERROR_TEXT:
                    assert f'"{code}"' in html, f"页面缺错误码文案：{code}"
                assert "%%" not in html, "页面还有未替换的占位符"
                frame = await call_raw("repo.branches", {"repoId": "000000000000"})
                assert frame.get("ok") is False, frame
                error = frame.get("error")
                assert isinstance(error, dict), frame
                assert error.get("code") == "REPO_NOT_BOUND", error
                message = str(error.get("message", ""))
                assert message.strip(), error
                for marker in UNSAFE_MESSAGE_MARKERS:
                    assert marker not in message, f"错误文案泄漏了 {marker!r}：{message!r}"
                assert not ABSOLUTE_PATH.search(message), f"错误文案带绝对路径：{message!r}"
                step(3, f"{len(EMPTY_STATES)} empty states / {len(errors.ERROR_TEXT)} codes")

            # 5 doctor：内核在跑时九项全绿；新状态根跑完仍不存在（S19）
            async with guard(4):
                running = run_doctor(home)
                assert running.returncode == 0, running.stdout + running.stderr
                for title in DOCTOR_TITLES:
                    assert f"· {title} —" in running.stdout, (
                        f"doctor 缺「{title}」：{running.stdout}"
                    )
                kernel_line = next(
                    line for line in running.stdout.splitlines() if "· 内核 —" in line
                )
                assert "✓ ok" in kernel_line, f"内核在跑，doctor 却说：{kernel_line}"
                fresh = work / "home-fresh"
                idle = run_doctor(fresh)
                assert idle.returncode == 0, idle.stdout + idle.stderr
                assert not fresh.exists(), "doctor 建了状态根（只读承诺破了）"
                step(4, f"{len(DOCTOR_TITLES)} items / rc=0")
        finally:
            # 清理（best effort 的只有 worktree 回收；失败照实报，不冒充成功）
            if repo_id and bot_id:
                try:
                    await call("worktree.release", {"repoId": repo_id, "botId": bot_id})
                    print(f"清理：worktree 已回收 ({bot_id})", flush=True)
                except Exception as exc:
                    print(f"清理：worktree 回收失败 ({bot_id}): {exc}", flush=True)


def run_doctor(home: Path) -> subprocess.CompletedProcess[str]:
    """跑一次真 CLI（不是函数调用）：doctor 的价值就在「命令行上能跑」。"""
    env = dict(os.environ)
    env["POSTEL_HOME"] = str(home)
    env["HOME"] = str(home)
    env.pop("PYTHONPATH", None)
    return subprocess.run(
        [str(cli_binary()), "doctor"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="postel-m3-"))
    print(f"{WORK_DIR_LINE}{work}", flush=True)
    proc: subprocess.Popen[str] | None = None
    skipped = False
    passed = False
    try:
        if shutil.which("opencode") is None:
            raise SkipM3Error("opencode not installed")
        xdg_data = credential_snapshot(work)
        repo, remote = make_repo(work)
        home = work / "home"
        home.mkdir()

        # 第一任内核：把库建到当前 schema，然后 SIGKILL（S15 的场景）
        first, _ = start_kernel(home, xdg_data, work / "kernel-first.log")
        kill_kernel(first)
        ids = seed_interrupted(home, repo, remote)

        # 第二任内核：恢复发生在这里
        proc, base = start_kernel(home, xdg_data, work / "kernel.log")
        ticket, ws_path, _ = fetch_page(base)
        asyncio.run(
            five_steps(
                base,
                ws_path,
                ticket,
                repo=repo,
                remote=remote,
                home=home,
                work=work,
                ids=ids,
            )
        )
        passed = True
    except SkipM3Error as exc:
        skipped = True
        print(f"SKIP M3: {exc}", flush=True)
    except StepFailureError as exc:
        print(f"M3 FAILED at {exc.step}: {exc.reason}", flush=True)
    except Exception as exc:
        print(f"M3 FAILED at 启动: {exc.__class__.__name__}: {exc}", flush=True)
    finally:
        cleanup_ok = cleanup(proc, work)
    if skipped:
        return 0
    if not passed or not cleanup_ok:
        return 1
    print(f"M3 OK ({len(STEP_NAMES)}/{len(STEP_NAMES)} steps)", flush=True)
    return 0


def cleanup(proc: subprocess.Popen[str] | None, work: Path) -> bool:
    """停内核 → 查残留 → 删临时目录。任何一项失败都让验收失败（不静默）。"""
    ok = True
    if proc is not None:
        try:
            stop_kernel(proc)
        except subprocess.TimeoutExpired:
            print("M3 FAILED at 清理: 内核没有在超时内退出", flush=True)
            ok = False
    try:
        leftover = surviving_servers(work / "home")
    except OSError:
        leftover = []
    if leftover:
        print(f"M3 FAILED at 清理: 残留 serve 进程 {leftover}", flush=True)
        ok = False
    shutil.rmtree(work, ignore_errors=True)
    if work.exists():
        print("M3 FAILED at 清理: 临时目录残留", flush=True)
        ok = False
    return ok


if __name__ == "__main__":
    sys.exit(main())
