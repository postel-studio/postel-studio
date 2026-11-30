"""M1–M3 验收共用脚手架：真内核生命周期、真 WS 帧、trace 读取、真模型开关。

**为什么要有这一份**（A02 D1）：三个验收脚本原本各自复制了一套 `start_kernel` /
`fetch_page` / `stop_kernel` / `surviving_servers`（S14 之后三份几乎逐字相同），A02 又要给三份
都换成「plan 驱动的假 provider」，继续复制就会得到三份会各自腐烂的启动代码。这里把它们收拢
成一份，脚本只写**步骤与断言**。

与旧脚本的两点差异，都是有意的：

1. **内核由 `scripts/accept_kernel.py` 拉起**（它调产品自己的 `api.server.serve()`，只包一层
   `create_app` 注入 R02 的 `FakeProvider`）。旧脚本用 `postel-studio serve`；原生 runtime 之后
   模型 seam 在进程内，不注入就只能打真网络。
2. **不剥 `PYTHONPATH`**（旧脚本剥）。反向验证要能把改坏的 `src` 副本喂进**内核子进程**
   （06-pitfalls T30 的反面：这里的子进程是我们自己的脚本，`PYTHONPATH` 正是注入通道）。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Final

import httpx
import websockets

REPO_ROOT: Final = Path(__file__).resolve().parents[1]
LAUNCHER: Final = REPO_ROOT / "scripts" / "accept_kernel.py"
BOOT_TIMEOUT: Final = 30.0
EXIT_TIMEOUT: Final = 15.0
TASK_TIMEOUT: Final = 120.0
META_TICKET: Final = re.compile(r'<meta name="postel-handshake" content="([^"]+)"')
META_WS_PATH: Final = re.compile(r'<meta name="postel-ws-path" content="([^"]+)"')

#: 真模型开关（A02 D7）：没设成 1 就 SKIP 并打印原因；设了就必须真跑，跑不成算 FAILED。
REAL_MODEL_ENV: Final = "POSTEL_ACCEPT_REAL_MODEL"
#: 离线验收给内核的**占位**凭据：只为让 `agent.capabilities` 走「已配置」分支。
PLACEHOLDER_KEY: Final = "sk-acceptance-placeholder"
#: 关闭端口：任何走到网络适配器的调用都会立刻失败，而不是悄悄成功（A02 D3）。
CLOSED_BASE_URL: Final = "http://127.0.0.1:9/v1"
#: 故障注入（只给测试用）：设成某个步骤名，验收就在那一步失败——用来验证
#: 「失败要指名步骤、要非零退出、清理照样跑完」这条契约。缺省不设 = 不注入。
FAULT_ENV: Final = "POSTEL_ACCEPT_FAULT"
#: 需要从内核子进程环境里**移除**的真实凭据变量（D3）。
REAL_KEY_VARS: Final = ("POSTEL_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY")
ENV_LINE: Final = f"环境：无模型凭据（已移除 {' / '.join(REAL_KEY_VARS)}）"


class RealModelUnavailableError(RuntimeError):
    """`POSTEL_ACCEPT_REAL_MODEL=1` 但环境里没有可用凭据：这是失败，不是跳过。"""


# ---------------------------------------------------------------------------
# 脚手架：git / 内核
# ---------------------------------------------------------------------------


def cli_binary() -> Path:
    """真模型那一轮用的控制台入口（`uv run` 的 `.venv/bin`），回退仓库 `.venv/bin`。"""
    for candidate in (
        Path(sys.executable).with_name("postel-studio"),
        REPO_ROOT / ".venv" / "bin" / "postel-studio",
    ):
        if candidate.exists():
            return candidate
    raise RuntimeError("找不到 postel-studio：先在仓库根跑 `uv sync`")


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
    if result.returncode != 0:
        raise RuntimeError(f"git {args} 失败：{result.stderr}")
    return result.stdout


def offline_env(home: Path, *, plan: Path | None, trace: Path | None) -> dict[str, str]:
    """验收内核的环境：独立 HOME、无真实凭据、占位 key + 关闭端口。"""
    env = dict(os.environ)
    for name in REAL_KEY_VARS:
        env.pop(name, None)
    env["POSTEL_HOME"] = str(home)
    env["HOME"] = str(home)  # 双保险：不落真实 ~/.postel
    env["POSTEL_API_KEY"] = PLACEHOLDER_KEY
    env["POSTEL_BASE_URL"] = CLOSED_BASE_URL
    env["POSTEL_PROVIDER"] = "openai_chat"
    if plan is not None:
        env["POSTEL_ACCEPT_PLAN"] = str(plan)
    if trace is not None:
        env["POSTEL_ACCEPT_TRACE"] = str(trace)
    return env


def start_kernel(
    home: Path,
    log_path: Path,
    *,
    plan: Path | None = None,
    trace: Path | None = None,
) -> tuple[subprocess.Popen[str], str]:
    """起**真内核**（`scripts/accept_kernel.py` → 产品 `serve()`），等它写出 `server.json`。"""
    log = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(LAUNCHER), "--port", "0"],
        cwd=REPO_ROOT,
        env=offline_env(home, plan=plan, trace=trace),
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


def start_model_kernel(home: Path, log_path: Path) -> tuple[subprocess.Popen[str], str]:
    """起**不注入任何 seam** 的真内核（`postel-studio serve`）：真模型那一轮用它。"""
    env = dict(os.environ)
    env["POSTEL_HOME"] = str(home)
    env["HOME"] = str(home)
    log = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [str(cli_binary()), "serve", "--port", "0"],
        cwd=REPO_ROOT,
        env=env,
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


def stop_kernel(proc: subprocess.Popen[str]) -> None:
    """SIGTERM 优雅停；超时则 SIGKILL（不把残留留给用户）。"""
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=EXIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=EXIT_TIMEOUT)


def kill_kernel(proc: subprocess.Popen[str]) -> None:
    """SIGKILL：不给内核收场机会（这就是 S15 要恢复的场景）。"""
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=EXIT_TIMEOUT)


def surviving_servers(home: Path) -> list[int]:
    """仍活着的、属于本次 `POSTEL_HOME` 的内核 pid（按 `/proc/<pid>/environ` 精确匹配）。

    同机可能还有别的内核在跑，只按命令行匹配会误报。非 Linux（读不到 /proc）回退为空：
    验收口径是 Linux（spec §3）。
    """
    root = Path("/proc")
    if not root.is_dir():
        return []
    alive: list[int] = []
    marker = f"POSTEL_HOME={home}".encode()
    for entry in root.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            environ = (entry / "environ").read_bytes()
            cmdline = (entry / "cmdline").read_bytes()
        except OSError:  # 进程刚退出：不算残留
            continue
        if marker in environ.split(b"\0") and (
            b"accept_kernel" in cmdline or b"postel-studio" in cmdline
        ):
            alive.append(int(entry.name))
    return alive


# ---------------------------------------------------------------------------
# 帧
# ---------------------------------------------------------------------------


def fetch_page(base: str) -> tuple[str, str, str]:
    """取 `/`，返回 `(page_html, ticket, ws_path)`（从 meta 抠，不引 HTML 解析库）。"""
    response = httpx.get(f"{base}/", timeout=10.0)
    if response.status_code != 200:
        raise RuntimeError(f"GET / 回 {response.status_code}")
    ticket = META_TICKET.search(response.text)
    ws_path = META_WS_PATH.search(response.text)
    if ticket is None or ws_path is None:
        raise RuntimeError("页面里没有 handshake meta")
    return response.text, ticket.group(1), ws_path.group(1)


def decode(raw: str | bytes) -> dict[str, Any]:
    """一帧 JSON → dict；不是对象就直接失败（别在很远的地方炸）。"""
    parsed = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    if not isinstance(parsed, dict):
        raise RuntimeError(f"帧不是 JSON 对象：{parsed!r}")
    return parsed


def result_data(frame: Mapping[str, Any]) -> Any:
    """取 `result.data`；失败帧直接抛（这本身就是断言）。"""
    if frame.get("ok") is not True:
        raise RuntimeError(f"帧失败：{frame.get('error')}")
    result = frame["result"]
    return result["data"]


class Frames:
    """一条真 WS 连接上的顺序请求（`call` 直接返回 `result.data`）。"""

    def __init__(self, socket: Any) -> None:
        self._socket = socket
        self._seq = 0

    async def send(self, method: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        self._seq += 1
        message: dict[str, Any] = {"type": "req", "id": f"a02-{self._seq}", "method": method}
        if params is not None:
            message["params"] = dict(params)
        await self._socket.send(json.dumps(message))
        return decode(await self._socket.recv())

    async def call(self, method: str, params: Mapping[str, Any] | None = None) -> Any:
        return result_data(await self.send(method, params))

    async def raw(self, method: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """原样回帧（需要看 `ok:false` 的 `error` 时用它，`call` 会抛）。"""
        return await self.send(method, params)


@asynccontextmanager
async def frames(base: str, ws_path: str, ticket: str) -> AsyncIterator[Frames]:
    """连上真 WS（一次性 ticket）。"""
    url = f"ws://{base.removeprefix('http://')}{ws_path}?ticket={ticket}"
    async with websockets.connect(url) as socket:
        yield Frames(socket)


async def wait_terminal(
    client: Frames, task_id: str, *, timeout: float = TASK_TIMEOUT, poll: float = 0.05
) -> dict[str, Any]:
    """等任务离开 `queued`/`running`，返回最后一条 `task.status` 载荷。"""
    deadline = time.monotonic() + timeout
    task: dict[str, Any] = {}
    while time.monotonic() < deadline:
        task = await client.call("task.status", {"taskId": task_id})
        if not isinstance(task, dict):
            raise RuntimeError(f"task.status 载荷不是对象：{task!r}")
        if task.get("state") not in ("queued", "running"):
            return task
        await asyncio.sleep(poll)
    raise RuntimeError(f"任务 {task_id} 在 {timeout}s 内没有终态：{task}")


async def wait_state(
    client: Frames, task_id: str, targets: Iterable[str], *, timeout: float = 30.0
) -> dict[str, Any]:
    """等任务进入 `targets` 之一（用于「它确实在跑，我才能杀内核 / 取消」）。"""
    wanted = tuple(targets)
    deadline = time.monotonic() + timeout
    task: dict[str, Any] = {}
    while time.monotonic() < deadline:
        task = await client.call("task.status", {"taskId": task_id})
        if isinstance(task, dict) and task.get("state") in wanted:
            return task
        await asyncio.sleep(0.02)
    raise RuntimeError(f"任务 {task_id} 在 {timeout}s 内没有进入 {wanted}：{task}")


# ---------------------------------------------------------------------------
# plan / trace
# ---------------------------------------------------------------------------


def write_plan(path: Path, rules: Sequence[Mapping[str, Any]], default: Sequence[Any]) -> Path:
    """写 plan JSON（形状与 `scripts/accept_kernel.py` 的文档字符串一致）。"""
    payload = {"rules": [dict(rule) for rule in rules], "default": list(default)}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def read_trace(path: Path) -> list[dict[str, Any]]:
    """读 trace JSONL；跑起来还没写任何行就回 `[]`。"""
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        parsed = json.loads(line)
        if isinstance(parsed, dict):
            records.append(parsed)
    return records


def runs(trace: Sequence[Mapping[str, Any]], *, run_id: str | None = None) -> list[dict[str, Any]]:
    """trace 里的运行记录（可按 runId 过滤）。"""
    found = [dict(row) for row in trace if row.get("kind") == "run"]
    if run_id is not None:
        found = [row for row in found if row.get("runId") == run_id]
    return found


async def wait_provider_turn(
    trace_path: Path, rule: str, *, timeout: float = 30.0
) -> dict[str, Any]:
    """等**假 provider 真的被问到**（`rule` 那一条轮次已落进 trace）。

    「任务已经 `running`」不等于「运行已经进了 provider」：编排器先迁移状态、再装配上下文、
    最后才调 `session.prompt()`。在这个窗口里 `task.cancel` 会命中 A01 D6 的「prompt 之前就取消」
    分支——那是**正确**的产品行为（任务如实变 `cancelled`，而且一次模型都没问），但事件流是空的，
    所以「取消发生在流式读取中」这类断言必须先把窗口等掉，否则就是**测试**在赛跑
    （CI 上实测丢过一次：`types[-1]` IndexError）。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for turn in provider_turns(read_trace(trace_path), rule=rule):
            return turn
        await asyncio.sleep(0.02)
    raise RuntimeError(f"假 provider 在 {timeout}s 内没有被问到（rule={rule!r}）：{trace_path}")


def provider_turns(
    trace: Sequence[Mapping[str, Any]], *, rule: str | None = None
) -> list[dict[str, Any]]:
    """trace 里由假 provider 服务的模型轮次（`rule` 给了就按规则过滤）。"""
    found = [dict(row) for row in trace if row.get("kind") == "provider"]
    if rule is not None:
        found = [row for row in found if row.get("rule") == rule]
    return found


def event_types(run: Mapping[str, Any]) -> list[str]:
    """一次运行的事件类型序列（`run["events"]` 的投影）。"""
    events = run.get("events")
    if not isinstance(events, list):
        return []
    return [str(event.get("type")) for event in events if isinstance(event, dict)]


def events_named(run: Mapping[str, Any], name: str) -> list[dict[str, Any]]:
    """一次运行里名字为 `name` 的事件（`tool.started` / `tool.done` 用）。"""
    events = run.get("events")
    if not isinstance(events, list):
        return []
    return [
        dict(event) for event in events if isinstance(event, dict) and event.get("name") == name
    ]


# ---------------------------------------------------------------------------
# 审批模式种子（U 车道的 settings RPC 还没落地，A02 D4）
# ---------------------------------------------------------------------------


def seed_approval_mode(home: Path, bot_id: str, mode: str = "auto") -> None:
    """把 Bot 的 v10 行改成 `mode`（用产品自己的 store，不手抄 SQL 建表假设）。

    这是 U 车道 settings RPC 的替身：默认 `ask` 会让 `fs.write`/`exec.run` park 到超时（R05）。
    """
    from postel_studio.storage.db import BotStore

    with BotStore(home / "state.db") as bots, bots._conn:
        bots._conn.execute("UPDATE bots SET approval_mode = ? WHERE bot_id = ?", (mode, bot_id))


# ---------------------------------------------------------------------------
# 真模型（opt-in）
# ---------------------------------------------------------------------------


def injected_fault(step: str) -> str | None:
    """`POSTEL_ACCEPT_FAULT=<step>` 时返回故障原因（测试用；正常跑恒为 `None`）。"""
    wanted = os.environ.get(FAULT_ENV, "").strip()
    if wanted and wanted == step:
        return f"注入的故障（{FAULT_ENV}={wanted}）"
    return None


def real_model_gate() -> str | None:
    """返回「为什么跳过」；返回 `None` 表示**必须**真跑。

    - 没设 `POSTEL_ACCEPT_REAL_MODEL=1` → 跳过（打印原因，绝不假装通过）；
    - 设了但没凭据 → 抛 :class:`RealModelUnavailable`（失败，不是跳过）。
    """
    if os.environ.get(REAL_MODEL_ENV, "").strip() != "1":
        return f"{REAL_MODEL_ENV} 未设为 1（离线验收只跑假 provider）"
    from postel_studio.runner import ProviderConfig

    config = ProviderConfig.from_env()
    if not config.available:
        names = " / ".join(REAL_KEY_VARS)
        raise RealModelUnavailableError(f"{REAL_MODEL_ENV}=1 但没有可用凭据（设置 {names} 之一）")
    return None


def real_model_round(*, work: Path, repo: Path, prompt: str) -> dict[str, Any]:
    """真模型一轮：**不注入任何 seam** 的 `postel-studio serve` → 派活 → 等终态。"""
    home = work / "home-real-model"
    home.mkdir(parents=True, exist_ok=True)
    proc, base = start_model_kernel(home, work / "kernel-real-model.log")
    try:
        _page, ticket, ws_path = fetch_page(base)

        async def drive() -> dict[str, Any]:
            async with frames(base, ws_path, ticket) as client:
                repo_id = (await client.call("repo.bind", {"path": str(repo)}))["repoId"]
                bot = await client.call("bot.create", {"repoId": repo_id, "name": "real-model"})
                seed_approval_mode(home, str(bot["botId"]))
                dispatched = await client.call(
                    "task.dispatch", {"botId": bot["botId"], "prompt": prompt}
                )
                task = await wait_terminal(client, str(dispatched["taskId"]))
                await client.call("worktree.release", {"repoId": repo_id, "botId": bot["botId"]})
                return task

        return asyncio.run(drive())
    finally:
        stop_kernel(proc)


def report_skips(items: Sequence[tuple[str, str]]) -> None:
    """跳过项统一收尾：逐行 `SKIP <项>: <原因>` + 一行 `跳过 N 项：…`（A02 D7）。

    **绝不**把跳过写成一个「通过」：原因必须逐字打出来，收尾行让 `grep` 也看得见跳过了几项。
    """
    for label, reason in items:
        print(f"SKIP {label}: {reason}", flush=True)
    if items:
        print(f"跳过 {len(items)} 项：{'、'.join(label for label, _ in items)}", flush=True)
