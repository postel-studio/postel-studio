#!/usr/bin/env python3
"""C09 stability runs: the two race tests at the rate that surfaced them.

Why a script and not inline argv: the proof is *repetition* — 50 sequential rounds per test with
the gate's own flags, plus one saturated harness run that reproduced the red before the fix
(8 concurrent `-n 2 --dist loadfile` lanes = the load profile of `-n auto` on a full suite).
`evidence.py` only runs literal argv, and a readable script beats a TOML-quoted loop.

Verdict lines only (`N passed, M failed`), so the digest moves when a count moves and not when
pytest prints a different timing. Usage:

    python scripts/evidence/c09_stability.py tests   # 50× per test + the saturated harness
    python scripts/evidence/c09_stability.py gates   # the full gate, 3× at -n auto
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FLAKE1 = "tests/test_recovery.py::test_rerun_creates_new_task_id"
FLAKE2 = "tests/test_rpc_caps_errors.py::test_real_kernel_ws_end_to_end_run_events_and_caps"
GATE = ["bash", "scripts/check.sh", "all"]
XDist = ["-n", "2", "--dist", "loadfile", "-p", "no:cacheprovider"]
ROUNDS = 50
LANES = 8
PER_LANE = 10  # 8 × 10 = the 80-run sample that was 36/80 and 4/80 red before the fix


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, check=False)


def _report_failure(done: subprocess.CompletedProcess[str]) -> None:
    tail = (done.stdout + done.stderr).splitlines()[-40:]
    print("\n".join(tail))


def _repeat(node: str, rounds: int) -> int:
    """Run one test `rounds` times; return how many rounds were red (first tail printed)."""
    failed = 0
    for _ in range(rounds):
        done = _run([sys.executable, "-m", "pytest", node, *XDist])
        if done.returncode != 0:
            failed += 1
            if failed == 1:
                _report_failure(done)
    return failed


def _lane(node: str) -> int:
    return _repeat(node, PER_LANE)


def tests() -> int:
    failed = _repeat(FLAKE1, ROUNDS)
    print(f"sequential flake1 {ROUNDS - failed} passed, {failed} failed")
    flake1 = failed

    failed = _repeat(FLAKE2, ROUNDS)
    print(f"sequential flake2 {ROUNDS - failed} passed, {failed} failed")
    flake2 = failed

    with ThreadPoolExecutor(max_workers=LANES) as pool:
        saturated1 = sum(pool.map(_lane, [FLAKE1] * LANES))
        saturated2 = sum(pool.map(_lane, [FLAKE2] * LANES))
    total = LANES * PER_LANE
    print(f"saturated flake1 {total - saturated1} passed, {saturated1} failed")
    print(f"saturated flake2 {total - saturated2} passed, {saturated2} failed")
    return 0 if flake1 + flake2 + saturated1 + saturated2 == 0 else 1


def gates() -> int:
    rounds = 3
    failed = 0
    for round_no in range(1, rounds + 1):
        done = _run(GATE)
        if done.returncode != 0:
            failed += 1
            _report_failure(done)
        else:
            print(f"✅ full gate round {round_no} clean")
    print(f"full gate {rounds - failed} passed, {failed} failed")
    return 0 if failed == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("what", choices=("tests", "gates"))
    args = parser.parse_args()
    return tests() if args.what == "tests" else gates()


if __name__ == "__main__":
    raise SystemExit(main())
