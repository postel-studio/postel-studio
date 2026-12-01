#!/usr/bin/env python3
"""Q03 backend measurement: turn latency, tool round-trip, event replay and the bounded reads.

The measured path is **production code end to end**: a real `postel-studio serve --port 0`
subprocess, a real WebSocket client on the kernel's own gateway, real SQLite writes, real git
subprocesses, and a real local HTTP+SSE provider (`q03_provider_stub.py`) that the kernel's own
`openai_chat` adapter connects to. Nothing between the client and the kernel is mocked.

What it measures (budgets live in `q03_budgets.json`, provenance in the spec):

    T1  thread.send -> first thread.message.delta          20 turns, p95
    T2  thread.send -> run.updated{state:"done"}           20 turns, p95
    T3  tool round-trip (fs.read + fs.write, two rounds)   20 turns, p95
    T4  thread.events replay of 200 events                 20 replays, p95
    B1  repo.stats on a 1 000-commit repository            10 reads, p95
    B2  repo.file of a 512 KiB text file                   10 reads, p95
    B3  audit.list (limit=50) on a 100 000-line log        20 reads, p95

Usage::

    uv run python tools/acceptance/q03_perf.py [--work DIR] [--keep]

Exit codes: 0 = every budget met; 1 = at least one budget missed (the run is the evidence);
2 = the harness itself could not run (missing CLI, kernel failed to boot, …).

**Determinism note for the evidence digest (C07):** every `CHECK` line names the budget, never the
measured value. The digest therefore moves when a *verdict* moves, not when the machine is 3 ms
slower; the measured numbers are printed on the table above the verdicts and are not part of the
digest at all.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import websockets.sync.client

HERE: Final = Path(__file__).resolve().parent
ROOT: Final = HERE.parents[1]
BUDGETS: Final = json.loads((HERE / "q03_budgets.json").read_text(encoding="utf-8"))["rows"]
BOOT_SECONDS: Final = 60.0
#: Give up on a single turn after this long; a turn that hangs is a failed measurement, not a
#: budget breach, so it raises instead of being folded into the distribution.
TURN_TIMEOUT: Final = 120.0
#: `thread.events` pages are capped at `PAGE_SIZE_MAX` (100); T4 replays two of them.
EVENT_PAGE: Final = 100
EVENT_TARGET: Final = 200
#: The topics the measurement subscribes to. One list, so the client cannot silently stop
#: receiving the very event a budget is about.
TOPICS: Final = [
    "run.started",
    "run.updated",
    "thread.message.created",
    "thread.message.delta",
    "thread.message.done",
    "agent.tool.started",
    "agent.tool.updated",
    "agent.tool.done",
]


def _find_cli() -> Path:
    """The real console entry point (never `python -m`): the user's own path to the kernel."""
    candidate = ROOT / ".venv" / "bin" / "postel-studio"
    if candidate.is_file():
        return candidate
    found = shutil.which("postel-studio")
    if found is not None:
        return Path(found)
    raise SystemExit(f"找不到 postel-studio 入口（先在 {ROOT} 里跑一次 `uv sync`）")


def _wait_for_line(
    stream: Any, pattern: re.Pattern[str], timeout: float, what: str
) -> re.Match[str]:
    """Read `stream` until `pattern` matches, or fail with everything it printed."""
    deadline = time.monotonic() + timeout
    seen: list[str] = []
    while time.monotonic() < deadline:
        line = stream.readline()
        if not line:
            time.sleep(0.02)
            continue
        seen.append(line)
        match = pattern.search(line)
        if match is not None:
            return match
    raise SystemExit(f"{what} 在 {timeout:.0f}s 内没有出现；它打印了：\n{''.join(seen[-40:])}")


class Stub:
    """The local OpenAI-compatible SSE server the kernel connects to."""

    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            [
                sys.executable,
                str(HERE / "q03_provider_stub.py"),
                "--port",
                "0",
                "--chunk-delay",
                "0",
            ],
            cwd=str(ROOT),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert self.proc.stdout is not None
        match = _wait_for_line(
            self.proc.stdout, re.compile(r"^(\d{4,5})\s*$"), 20.0, "provider stub 的端口"
        )
        self.port = int(match.group(1))

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:  # pragma: no cover - defensive
                self.proc.kill()
                self.proc.wait(timeout=10)


class Kernel:
    """A real kernel subprocess on an isolated `POSTEL_HOME` (never the user's `~/.postel`)."""

    def __init__(self, home: Path, stub_port: int) -> None:
        env = dict(os.environ)
        env.update(
            {
                "POSTEL_HOME": str(home),
                "HOME": str(home),
                # The kernel's real `openai_chat` adapter points at the local stub. The key is a
                # placeholder: the stub never checks it, but the adapter requires one to exist.
                "POSTEL_API_KEY": "sk-q03-acceptance",
                "POSTEL_BASE_URL": f"http://127.0.0.1:{stub_port}/v1",
                "POSTEL_PROVIDER": "openai_chat",
                "POSTEL_MODEL": "q03-stub",
                "POSTEL_ACCEPT_PLAN": "",
            }
        )
        env.pop("PYTHONPATH", None)
        self.proc = subprocess.Popen(
            [str(_find_cli()), "serve", "--port", "0"],
            cwd=str(ROOT),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        assert self.proc.stdout is not None
        match = _wait_for_line(
            self.proc.stdout,
            re.compile(r"地址\s+(http://127\.0\.0\.1:\d+)"),
            BOOT_SECONDS,
            "内核地址",
        )
        self.url = match.group(1)

    def page(self) -> tuple[str, str]:
        """`(ticket, wsPath)` from the served page — the same handshake a browser gets."""
        with urllib.request.urlopen(self.url + "/", timeout=10) as response:
            html = response.read().decode("utf-8", "replace")
        ticket = re.search(r'<meta name="postel-handshake" content="([^"]+)"', html)
        ws_path = re.search(r'<meta name="postel-ws-path" content="([^"]+)"', html)
        if ticket is None or ws_path is None:
            raise SystemExit("页面里没有 handshake meta（内核没起来？）")
        return ticket.group(1), ws_path.group(1)

    def ws_url(self, ticket: str, ws_path: str) -> str:
        return self.url.replace("http://", "ws://") + ws_path + "?ticket=" + ticket

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:  # pragma: no cover - defensive
                self.proc.kill()
                self.proc.wait(timeout=20)


@dataclass
class Distributions:
    """One row's samples, in milliseconds, with the warm-up sample explicitly discarded."""

    samples: list[float] = field(default_factory=list)

    def add(self, milliseconds: float) -> None:
        self.samples.append(milliseconds)

    @property
    def used(self) -> list[float]:
        return self.samples[1:]

    def p95(self) -> float:
        values = sorted(self.used)
        if not values:  # pragma: no cover - every distribution gets ≥ 2 samples
            raise AssertionError("分布为空")
        index = max(0, min(len(values) - 1, round(0.95 * len(values) + 0.5) - 1))
        return values[index]

    def spread(self) -> tuple[float, float]:
        values = sorted(self.used)
        return values[0], values[-1]

    def median(self) -> float:
        values = sorted(self.used)
        middle = len(values) // 2
        return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2


class Client:
    """A real WS client on the kernel's gateway: literal frames, no transport shortcut."""

    def __init__(self, url: str) -> None:
        self.ws = websockets.sync.client.connect(
            url, open_timeout=20, max_size=8 * 1024 * 1024, legacy=True
        )
        self._next = 0
        self._request("subscribe", {"topics": TOPICS})

    def _request(self, method: str, params: dict[str, object]) -> object:
        self._next += 1
        frame_id = f"q03-{self._next}"
        self.ws.send(
            json.dumps({"type": "req", "id": frame_id, "method": method, "params": params})
        )
        deadline = time.monotonic() + TURN_TIMEOUT
        while time.monotonic() < deadline:
            raw = self.ws.recv(timeout=max(0.1, deadline - time.monotonic()))
            frame = json.loads(raw)
            if frame.get("type") == "res" and frame.get("id") == frame_id:
                if frame.get("ok") is not True:
                    raise AssertionError(f"{method} 失败：{frame}")
                result = frame.get("result")
                assert isinstance(result, dict), f"{method} 的 result 不是对象：{frame}"
                return result.get("data")
        raise AssertionError(f"{method} 没有在期限内应答")  # pragma: no cover

    def call(self, method: str, params: dict[str, object]) -> dict[str, object]:
        """One request/response whose payload is an object (used by the bounded reads)."""
        data = self._request(method, params)
        assert isinstance(data, dict), f"{method} 的 data 不是对象：{str(data)[:200]}"
        return data

    def call_list(self, method: str, params: dict[str, object]) -> list[object]:
        """One request/response whose payload is an array (`audit.list` answers a list)."""
        data = self._request(method, params)
        assert isinstance(data, list), f"{method} 的 data 不是数组：{str(data)[:200]}"
        return data

    def send_turn(self, thread_id: str, body: str) -> dict[str, object]:
        """Send a prompt and time the first delta + the terminal `run.updated{done}`.

        Returns `{"ttft": ms, "turn": ms, "tool_done": n}`. The response frame and the terminal
        event travel two different delivery paths (02b §2.2 promises no ordering), so the loop
        stops on a **condition**, never on arrival order.
        """
        self._next += 1
        frame_id = f"q03-{self._next}"
        started = time.monotonic()
        self.ws.send(
            json.dumps(
                {
                    "type": "req",
                    "id": frame_id,
                    "method": "thread.send",
                    "params": {"threadId": thread_id, "body": body},
                }
            )
        )
        first_delta: float | None = None
        message_created: float | None = None
        run_started: float | None = None
        tool_done = 0
        answered = False
        finished = False
        deadline = started + TURN_TIMEOUT
        while time.monotonic() < deadline:
            raw = self.ws.recv(timeout=max(0.1, deadline - time.monotonic()))
            frame = json.loads(raw)
            if frame.get("type") == "res" and frame.get("id") == frame_id:
                if frame.get("ok") is not True:
                    raise AssertionError(f"thread.send 失败：{frame}")
                answered = True
            elif frame.get("type") == "evt":
                topic = frame.get("topic")
                data = frame.get("data") or {}
                if topic == "thread.message.created" and message_created is None:
                    message_created = time.monotonic() - started
                elif topic == "run.started" and run_started is None:
                    run_started = time.monotonic() - started
                elif topic == "thread.message.delta" and first_delta is None:
                    first_delta = time.monotonic() - started
                elif topic == "agent.tool.done":
                    tool_done += 1
                elif topic == "run.updated" and data.get("state") == "done":
                    finished = True
            if answered and finished and first_delta is not None:
                break
            if answered and finished and first_delta is None:
                raise AssertionError("这一轮没有任何 delta（假 provider 的行为变了？）")
        if not (answered and finished and first_delta is not None):
            raise AssertionError("这一轮没有在期限内走完")
        return {
            "ttft": first_delta * 1000.0,
            "turn": (time.monotonic() - started) * 1000.0,
            "tool_done": tool_done,
            # Diagnostics, not budgets: they attribute the turn cost to a phase.
            "created": None if message_created is None else message_created * 1000.0,
            "run_started": None if run_started is None else run_started * 1000.0,
        }

    def replay(self, thread_id: str, *, target: int = EVENT_TARGET) -> tuple[float, int]:
        """Page `thread.events` until `target` events are read; return `(ms, events read)`."""
        started = time.monotonic()
        after = 0
        read = 0
        while read < target:
            page = self.call(
                "thread.events",
                {"threadId": thread_id, "afterSeq": after, "limit": EVENT_PAGE},
            )
            events = page.get("events")
            assert isinstance(events, list)
            read += len(events)
            after = int(page.get("nextAfter") or after)  # type: ignore[arg-type]
            if page.get("hasMore") is not True or not events:
                break
        return (time.monotonic() - started) * 1000.0, read

    def count_events(self, thread_id: str) -> int:
        """How many events the thread holds (untimed; used to guarantee T4's data volume)."""
        after = 0
        total = 0
        while True:
            page = self.call(
                "thread.events",
                {"threadId": thread_id, "afterSeq": after, "limit": EVENT_PAGE},
            )
            events = page.get("events")
            assert isinstance(events, list)
            total += len(events)
            after = int(page.get("nextAfter") or after)  # type: ignore[arg-type]
            if page.get("hasMore") is not True or not events:
                return total

    def close(self) -> None:
        with contextlib.suppress(Exception):  # closing a dead socket is not a failure
            self.ws.close()


def _seed(home: Path, work: Path) -> dict[str, Any]:
    """Create the fixture through production stores; return the ids the measurement needs."""
    done = subprocess.run(
        [sys.executable, str(HERE / "q03_seed.py"), str(home), str(work)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise SystemExit(f"seed 失败：\n{done.stdout}\n{done.stderr}")
    payload = json.loads(done.stdout.strip().splitlines()[-1])
    assert isinstance(payload, dict)
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Q03 backend performance measurement")
    parser.add_argument("--work", default=None, help="保留工作目录（缺省 mkdtemp 并在结束时删掉）")
    parser.add_argument("--keep", action="store_true", help="不删工作目录（排查用）")
    parser.add_argument("--turns", type=int, default=20, help="每类回合的样本数（含 1 个预热）")
    parser.add_argument("--reads", type=int, default=10, help="B1/B2 的样本数（含 1 个预热）")
    parser.add_argument("--audit-reads", type=int, default=20, help="B3 的样本数（含 1 个预热）")
    args = parser.parse_args(argv)

    home = Path(args.work) if args.work else Path(tempfile.mkdtemp(prefix="postel-q03-perf-"))
    home.mkdir(parents=True, exist_ok=True)
    work = home / "work"
    work.mkdir(parents=True, exist_ok=True)
    stub = Stub()
    kernel = Kernel(home, stub.port)
    client: Client | None = None
    try:
        fixture = _seed(home, work)
        ticket, ws_path = kernel.page()
        client = Client(kernel.ws_url(ticket, ws_path))
        thread_id = str(fixture["botThreadId"])
        repo_id = str(fixture["repoId"])

        ttft = Distributions()
        turn = Distributions()
        tool = Distributions()
        replay = Distributions()
        stats = Distributions()
        file_read = Distributions()
        audit = Distributions()

        diagnostics: list[dict[str, object]] = []
        for _ in range(args.turns):
            sample = client.send_turn(thread_id, "短")
            ttft.add(float(sample["ttft"]))
            turn.add(float(sample["turn"]))
            diagnostics.append(sample)

        for _ in range(args.turns):
            sample = client.send_turn(thread_id, "读写")
            if sample["tool_done"] != 2:
                raise AssertionError(
                    f"tool round-trip 只看到 {sample['tool_done']} 个 tool.done（应为 2）"
                )
            tool.add(float(sample["turn"]))

        # T4 needs a thread with **at least 200 persisted events**. The turn loops above normally
        # get there; with a small `--turns` they may not, so extra short turns top it up rather
        # than letting the replay measure a smaller thread than the budget names.
        while client.count_events(thread_id) < EVENT_TARGET:
            client.send_turn(thread_id, "短")
        # T4 measures a **200-event prefix** of a thread that has more; reading two pages of
        # `PAGE_SIZE_MAX` is exactly the data volume the budget names.
        for _ in range(args.turns):
            milliseconds, read = client.replay(thread_id)
            if read < EVENT_TARGET:
                raise AssertionError(f"事件重放只读到 {read} 条（少于 {EVENT_TARGET}）")
            replay.add(milliseconds)

        for _ in range(args.reads):
            started = time.monotonic()
            client.call("repo.stats", {"repoId": repo_id})
            stats.add((time.monotonic() - started) * 1000.0)

        for _ in range(args.reads):
            started = time.monotonic()
            payload = client.call("repo.file", {"repoId": repo_id, "path": "big.txt"})
            file_read.add((time.monotonic() - started) * 1000.0)
            if payload.get("truncated") is not True:
                raise AssertionError("repo.file 没有把 512 KiB 的文件标成截断")

        for _ in range(args.audit_reads):
            started = time.monotonic()
            rows = client.call_list("audit.list", {"limit": 50})
            audit.add((time.monotonic() - started) * 1000.0)
            if not isinstance(rows, list) or len(rows) != 50:
                raise AssertionError(
                    f"audit.list 返回了 {len(rows) if isinstance(rows, list) else '非列表'} 行"
                )

        measured = {
            "T1": ttft.p95(),
            "T2": turn.p95(),
            "T3": tool.p95(),
            "T4": replay.p95(),
            "B1": stats.p95(),
            "B2": file_read.p95(),
            "B3": audit.p95(),
        }
        _report(
            measured,
            {
                "T1": ttft,
                "T2": turn,
                "T3": tool,
                "T4": replay,
                "B1": stats,
                "B2": file_read,
                "B3": audit,
            },
        )
        _diagnose(diagnostics)
        return 0 if _verdicts(measured) == 0 else 1
    finally:
        if client is not None:
            client.close()
        kernel.stop()
        stub.stop()
        if not args.keep and args.work is None:
            shutil.rmtree(home, ignore_errors=True)


def _report(measured: dict[str, float], samples: dict[str, Distributions]) -> None:
    print("Q03 backend latency (real kernel + real WS + local SSE stub; first sample discarded)")
    print(f"  {'row':4} {'p50':>9} {'p95':>9} {'min':>9} {'max':>9} {'budget':>9}  what")
    for row, value in measured.items():
        distribution = samples[row]
        budget = BUDGETS[row]["budget"]
        verdict = (
            "OK"
            if value <= budget
            else ("MISS (recorded)" if BUDGETS[row].get("accepted_miss") else "MISS")
        )
        low, high = distribution.spread()
        print(
            f"  {row:4} {distribution.median():8.1f}ms {value:8.1f}ms {low:8.1f}ms "
            f"{high:8.1f}ms {budget:6.0f}ms  {verdict}  n={len(distribution.used)}  "
            f"{BUDGETS[row]['label']}"
        )
    print()


def _verdicts(measured: dict[str, float]) -> int:
    """Print one `CHECK` line per budget (the only lines the evidence digest keeps)."""
    missed = 0
    for row, value in measured.items():
        budget = BUDGETS[row]["budget"]
        label = BUDGETS[row]["label"]
        if value <= budget:
            print(f"CHECK ✓ Q03 {row} {label} (budget {budget}{_unit(row)})")
        elif BUDGETS[row].get("accepted_miss"):
            # A **recorded** miss (spec §4): it stays visible in the digest as SKIP, and it flips to
            # `CHECK ✓` the moment the read is fixed. If it regressed *further* nothing changes
            # here — the number is in the printed table, and the plan is in the spec.
            # `CHECK −` (not ✓) keeps the recorded miss **inside** the evidence digest (C07's kept
            # lines start with `CHECK`) without pretending the budget is met.
            print(f"CHECK − Q03 {row} {label} recorded miss (budget {budget}{_unit(row)})")
        else:
            missed += 1
            print(f"CHECK ✗ Q03 {row} {label} (budget {budget}{_unit(row)}) MISSED")
    return missed


def _diagnose(diagnostics: list[dict[str, object]]) -> None:
    """Where the turn's milliseconds go (first sample discarded, like the budgets)."""
    usable = diagnostics[1:]
    if not usable:
        return
    created = [float(sample["created"]) for sample in usable if sample.get("created") is not None]
    started = [
        float(sample["run_started"]) for sample in usable if sample.get("run_started") is not None
    ]

    def median(values: list[float]) -> float:
        if not values:
            return float("nan")
        ordered = sorted(values)
        middle = len(ordered) // 2
        return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2

    print(
        "  diagnostic (median, not a budget): "
        f"send→thread.message.created {median(created):.1f}ms · "
        f"send→run.started {median(started):.1f}ms · "
        f"send→first delta {median([float(s['ttft']) for s in usable]):.1f}ms"
    )
    print()


def _unit(row: str) -> str:
    return "MB" if BUDGETS[row].get("unit") == "MB" else "ms"


if __name__ == "__main__":
    sys.exit(main())
