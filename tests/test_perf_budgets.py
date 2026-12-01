"""Q03 budget guard: the cheap rows are asserted here; the browser rows live in the harness.

Why a unit-level guard exists next to `tools/acceptance/q03_perf.py`: that harness needs a kernel
subprocess, a WebSocket client and a real SSE stub (~40 s), so it cannot run in CI. The two rows
below are the ones a regression can move **without** a browser or a subprocess, and they are the
ones a slow query or a full-file scan would break first:

* **T4** — `thread.events` replay of 200 persisted events (the real handler, a real store);
* **B3** — `audit.list` on a large append-only log (the real handler, a real file).

The budgets are **not** re-declared here: they are read from `tools/acceptance/q03_budgets.json`,
and `test_the_budget_table_in_the_spec_matches_the_json` fails when the spec and the
machine-readable table drift apart — a budget cannot change without its document changing.

The browser rows (U1–U5, M1, M2) are **not** asserted here and are not claimed to be covered: a
pytest has no browser (06-pitfalls T9). `tools/acceptance/q03_ui.mjs` owns them.
"""

from __future__ import annotations

import contextlib
import json
import re
import time
from pathlib import Path

from postel_studio.api.audit_rpc import AuditService
from postel_studio.api.protocol_rpc import ThreadsService
from postel_studio.api.protocol_store import ProtocolStore
from postel_studio.storage.db import BotStore, RepoStore

ROOT = Path(__file__).resolve().parents[1]
BUDGETS_FILE = ROOT / "tools" / "acceptance" / "q03_budgets.json"
SPEC_FILE = ROOT / "docs" / "design" / "issues" / "Q03-performance.md"


def _budgets() -> dict[str, dict[str, object]]:
    rows = json.loads(BUDGETS_FILE.read_text(encoding="utf-8"))["rows"]
    assert isinstance(rows, dict)
    return rows


def _spec_budgets() -> dict[str, int]:
    """The §1 table's per-row budget, in the row's own unit (ms or MB)."""
    text = SPEC_FILE.read_text(encoding="utf-8")
    found: dict[str, int] = {}
    for match in re.finditer(r"^\| \*\*(T\d|B\d|U\d|M\d)\*\* \|.*$", text, re.MULTILINE):
        row = match.group(1)
        numbers = re.findall(r"≤\s*([\d\s]+?)\s*(?:ms|MB)", match.group(0))
        assert numbers, f"规格里的 {row} 行没有 `≤ N ms|MB` 的预算值：{match.group(0)}"
        found[row] = int(numbers[0].replace(" ", ""))
    return found


def _p95(samples: list[float]) -> float:
    ordered = sorted(samples)
    index = max(0, min(len(ordered) - 1, round(0.95 * len(ordered) + 0.5) - 1))
    return ordered[index]


def test_the_budget_table_in_the_spec_matches_the_json() -> None:
    """One source of truth: the machine-readable table and the spec's §1 table must agree."""
    budgets = _budgets()
    spec = _spec_budgets()
    assert set(spec) == set(budgets), {
        f"only in spec: {sorted(set(spec) - set(budgets))}",
        f"only in json: {sorted(set(budgets) - set(spec))}",
    }
    for row, entry in budgets.items():
        assert entry["budget"] == spec[row], f"{row}: JSON {entry['budget']} ≠ 规格 {spec[row]}"


def test_every_budget_declares_its_unit_and_provenance() -> None:
    """A budget with no source is a wish: `provenance` must say P / C / S (see the spec)."""
    for row, entry in _budgets().items():
        assert entry.get("provenance") in {"P", "C", "S", "P+S", "P+C", "-"}, row
        assert entry.get("unit", "ms") in {"ms", "MB"}, row
        assert isinstance(entry.get("stat"), str) and entry["stat"] in {"p95", "max"}, row
        assert isinstance(entry.get("label"), str) and entry["label"], row


def test_a_recorded_miss_must_carry_its_plan() -> None:
    """`accepted_miss` is how a missed budget stays visible instead of turning the guard red.

    That is only honest if the row also says what would fix it — otherwise "accepted" is just a
    quieter way of dropping the number.
    """
    for row, entry in _budgets().items():
        if entry.get("accepted_miss"):
            plan = entry.get("plan")
            assert isinstance(plan, str) and len(plan) > 40, f"{row} 记了未达标却没有计划"


def test_thread_events_replay_of_200_events_is_within_budget(state_home: Path) -> None:
    """T4: the real `thread.events` handler over 200 persisted events, two 100-row pages."""
    state_home.mkdir(parents=True, exist_ok=True)
    store = ProtocolStore(state_home / "state.db")
    bots = BotStore(state_home / "state.db")
    repos = RepoStore(state_home / "state.db")
    try:
        bot = bots.create("guard", permission="L1")
        thread = store.create_thread("bot", bot_id=bot.bot_id)
        run = store.insert_run(
            thread.thread_id, bot.bot_id, origin="user", provider="openai_chat", model="q03-guard"
        )
        for index in range(200):
            store.append_event(
                thread.thread_id,
                run_id=run.run_id,
                event_type="text.delta",
                payload={"delta": f"chunk {index}", "index": index},
            )
        service = ThreadsService(store, bots, repos)
        samples: list[float] = []
        for _ in range(6):  # the first sample is warm-up (SQLite page cache) and is dropped
            started = time.perf_counter()
            after = 0
            read = 0
            while read < 200:
                page = service.events(
                    {"threadId": thread.thread_id, "afterSeq": after, "limit": 100}
                )
                events = page["events"]
                assert isinstance(events, list)
                read += len(events)
                after = int(str(page["nextAfter"]))
                if page.get("hasMore") is not True:
                    break
            samples.append((time.perf_counter() - started) * 1000.0)
        measured = _p95(samples[1:])
        budget = int(str(_budgets()["T4"]["budget"]))
        assert measured <= budget, f"thread.events 200 事件 p95 {measured:.1f}ms > {budget}ms"
    finally:
        repos.close()
        bots.close()
        store.close()


def test_audit_list_on_a_large_log_does_not_regress_further(state_home: Path) -> None:
    """B3 is a **recorded miss**: the shipped reader parses the whole append-only file per page.

    The design's `seq` is a line ordinal (D07 D5), so a paged read only needs a forward scan that
    stops after `limit` rows — but `api/audit_rpc.py` is outside Q03's write scope, so the miss is
    recorded instead of fixed (spec §4). This test keeps it honest in two ways that survive a
    different machine:

    * it fails if the recorded miss disappears from the budget table without being fixed;
    * it fails if the handler costs more than **3× the full-file scan it actually performs** — the
      same read + one `json.loads` per line, timed in this process. Comparing against that baseline
      instead of a wall-clock ceiling is what makes the guard portable: a slower runner scales both
      numbers (Q03's first CI run failed on a `budget × 4 = 1000 ms` ceiling at 1123 ms, which was
      the runner being slower, not a regression).
    """
    budgets = _budgets()
    entry = budgets["B3"]
    assert entry.get("accepted_miss") is True, "B3 的未达标记录被删掉了：要么修了它，要么留记录"
    state_home.mkdir(parents=True, exist_ok=True)
    path = state_home / "audit.jsonl"
    with path.open("w", encoding="utf-8") as handle:
        for index in range(100_000):
            handle.write(
                json.dumps(
                    {
                        "at": 1_700_000_000 + index,
                        "botId": f"bot_{index % 7}",
                        "permission": "L1",
                        "action": "fs.read",
                        "resource": "notes/input.txt",
                        "effect": "ALLOW",
                        "source": "tool",
                        "tool": "fs.read",
                        "callId": f"call_{index:07d}",
                        "argsHash": f"{index:064x}"[:64],
                        "resultBytes": 32 + index % 4096,
                        "durationMs": index % 90,
                    }
                )
                + "\n"
            )
    store = ProtocolStore(state_home / "state.db")
    bots = BotStore(state_home / "state.db")
    repos = RepoStore(state_home / "state.db")
    try:
        service = AuditService(repos, bots, path=path)
        samples: list[float] = []
        for _ in range(5):
            started = time.perf_counter()
            rows = service.list({"limit": 50})
            samples.append((time.perf_counter() - started) * 1000.0)
            assert isinstance(rows, list) and len(rows) == 50
        measured = _p95(samples[1:])
        # The baseline is **the same work the handler does**: read the file, parse every line.
        # A regression (parsing twice, re-reading per row, decoding twice) shows up as a ratio.
        started = time.perf_counter()
        for _ in range(2):
            with path.open(encoding="utf-8") as handle:
                for line in handle:
                    if line.strip():
                        with contextlib.suppress(json.JSONDecodeError):
                            json.loads(line)
        baseline = (time.perf_counter() - started) * 1000.0 / 2
        assert measured <= baseline * 3 + 50, (
            f"audit.list 100k 行 p95 {measured:.1f}ms 超过「同一次全文件扫描」基线 "
            f"{baseline:.1f}ms 的 3 倍 —— 这是新的回归，不是已知的整文件扫描"
        )
    finally:
        repos.close()
        bots.close()
        store.close()
