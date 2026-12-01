# C04b · the C04 regression test's barrier is not an ordering primitive

- **Type** chore (test determinism) · **Size** XS · **Branch** `fix/c04-barrier-order` · **Follow-up
  to** [C04](C04-cancel-race.md) (merged as #90). **No product change**: `src/` is untouched.
- **Write scope**: `tests/test_dispatch.py` (the C04 test's barrier only), `docs/design/issues/C04b-*`,
  `docs/codemap/`.
- **Found by**: C08's owner, in a full-suite run on a branch whose diff does **not** touch
  `tests/test_dispatch.py` or `src/postel_studio/orchestrator.py` — 1 failure in 6 runs, while
  `main` at `12d5cff` passed 4/4 full runs and 45 isolated/loaded runs did not reproduce it.

**User path**: none. This is a test that guards a real cancel/claim behaviour; when it fails for a
reason that has nothing to do with that behaviour it costs a whole investigation. The test must be
either red for the right reason or green for the right reason, never red because its own witness
never fired.

## 1. Symptom (the real log, not a paraphrase)

`/tmp/c08_test_run2.txt`, one failure in a 2501-test run, on a branch with an empty diff in both
relevant files:

```text
______________________ test_cancel_losing_the_claim_still_stops_the_worker ______________
[gw6] linux -- Python 3.12.15 /home/postel/workspace/wt/c08/.venv/bin/python

            cancel_thread = threading.Thread(target=do_cancel, name="cancel-c04")
            cancel_thread.start()
>           assert racing.armed.wait(timeout=30), "cancel 没走到迁移（前提没成立）"
E           AssertionError: cancel 没走到迁移（前提没成立）
E           assert False
E            +  where False = wait(timeout=30)
E            +    where wait = <threading.Event at 0x70e227f28b60: unset>.wait
E            +      where <threading.Event at 0x70e227f28b60: unset> = <tests.test_dispatch.ClaimRacingTaskStore object at 0x70e2358fe000>.armed
tests/test_dispatch.py:666: AssertionError
------------------------------ Captured log call -------------------------------
WARNING  postel_studio.orchestrator:orchestrator.py:390 任务 01M8PANWX6XJ05TV794Q98BAAV 在 worker 里失败（AssertionError）
Traceback (most recent call last):
  File ".../src/postel_studio/orchestrator.py", line 357, in _run
    base_sha = self._candidates.snapshot_base(path)  # S11 D2：会话之前，复用也不串任务
  File ".../tests/test_dispatch.py", line 187, in snapshot_base
    assert self.resume.wait(timeout=30), "闸门 30 秒没人放行（测试卡死了）"
AssertionError: 闸门 30 秒没人放行（测试卡死了）
FAILED tests/test_dispatch.py::test_cancel_losing_the_claim_still_stops_the_worker
1 failed, 2499 passed, 1 skipped, 1 warning in 116.33s (0:01:56)
```

Two facts are visible in that log and both matter:

1. `racing.armed` was **never set**, so the premise assertion timed out — the failure is the
   premise, not the assertion under test (`session.cancel()` delivery).
2. The worker was parked at `GatedCandidateMaker.snapshot_base` waiting on `resume`, i.e. **after**
   the claim. `resume` is only set *after* the premise assertion, so the premise and the worker
   each wait on an event the other will never set: a 30 s deadlock that ends as a failure plus an
   unhandled-thread warning.

## 2. Mechanism

`ClaimRacingTaskStore.transition` arms `armed` **conditionally**:

```python
current = self.get(task_id)  # a *second* read of the row
if to_state == "cancelled" and current.state == "queued":
    self.armed.set()  # only here
    assert self.claim_done.wait(timeout=30)  # then wait for the claim
```

and nothing holds the worker before its claim (the test passes no `gate` to `FakeAcquirer`). So
`armed` is not an ordering primitive — it is a *race outcome*. Two orderings starve it, and both
are reachable on a loaded machine:

**(i) the claim wins before cancel's first read.** `cancel` calls `_require_task`, sees `running`,
takes D10's **running** branch and never calls `transition("cancelled")` at all. `armed` can never
fire, no matter how long the test waits. Reproduced deterministically by delaying the cancel
thread's first `get` until the worker has claimed (`/tmp/c04b/repro_c08.py`, 5 s timeout):

```text
racing.armed fired? False
row when the premise assert gives up: running
worker is parked at: snapshot_base (post-claim gate)
store transitions seen by the cancel thread: [('running', 'queued')]
=> C08's log reproduced: the test's premise never held
cancel reply = running, sessions = 1
```

The only transition the cancel thread performed is the worker's own `running` claim — the cancel
took the running branch and answered `running`, exactly like
`test_cancel_after_a_claim_takes_the_running_path`. The product is correct in this ordering; the
test is simply holding the wrong event.

**(ii) cancel reads `queued`, the claim lands before the guard's re-read.** The guard is evaluated
on a *fresh* `self.get`, not on the value cancel branched on. When the claim slips into that
window the guard is `False`, nothing arms — and the transition still succeeds on the legal edge
`running → cancelled`. Product correct, premise primitive blind. Reproduced deterministically by
gating the worker **before** its claim and releasing it while cancel is blocked inside
`transition` (`/tmp/c04b/probe_ii.py`):

```text
(ii) cancel entered transition; row re-read shows cancel believed: queued (branch)
(ii) actual row now = queued (worker still gated before claim)
(ii) racing.armed fired? False
(ii) store transitions seen = [('running', 'queued'), ('cancelled', 'running')]
(ii) cancel reply = cancelled   <- the transition DID succeed
(ii) row = cancelled
```

Ordering (ii) is the one the test *wants* to be in — and it is the one where `armed` is least
reliable, because the very race the test is about is also the race that disables its witness.

**Why it is rare on an idle box and reproducible on a loaded one:** the window is between two
adjacent statements in `cancel` (`_require_task` → `transition`) and between the store's two reads.
On an idle machine the cancel thread is scheduled promptly after `start()`; under xdist with
`-n auto` and other workers competing, it is not. That is why 45 isolated runs and 4 full `main`
runs were green while one branch's 6th run was red — and why "run it again" is not a fix (06 T23).

## 3. Ruling

> **D1 — a barrier must hold the party whose position it claims.** The test needs "cancel reads
> `queued`" to be *true*, not *likely*. The worker gets an `acquire` gate, so it cannot claim until
> the test says so; therefore cancel's read necessarily sees `queued`.

> **D2 — the witness must be the later event, and it must be unconditional.** The premise is
> asserted on `ClaimRacingTaskStore.entered_transition` (set by the cancel thread the moment it is
> inside its transition, independent of what the row says), and the ordering is confirmed on
> `GatedCandidateMaker.claimed` (set by `snapshot_base`, i.e. after `queued → running`). `armed`
> becomes a recorded observation — `states_seen` — so the test can **assert what cancel saw**
> instead of hoping a conditional side-effect fired.
>
> **D2a — the witness must be updated *before* it is signalled.** The first version of D2 set the
> event and only then appended to `states_seen`, so the woken test could read an empty list and fail
> with `assert [] == ['queued']` (caught on this branch, 1 in 5 runs). Record, then signal — an
> event is a promise about the state *at the moment it fires*, not a hint to go look later. This is
> the same class of bug as the one being fixed, one level down, and it is why the assertion checks
> the recorded list rather than a bare "it fired".

> **D3 — no sleeps, and no weakened assertion.** The final assertions are unchanged: reply
> `cancelled`, final row `cancelled` with `started_at` set, `session.cancel()` delivered,
> `snapshot_calls == 1`, lease released. The barrier now proves the ordering those assertions
> assume, instead of assuming it.

Rejected alternatives:

- *Drop the premise assertion and just let the test run* — then a failure no longer says which
  interleaving was exercised, and the "queued branch delivered the cancel" claim becomes untestable
  (the running branch also ends in `session.cancel()`).
- *Raise the timeout / retry* — the same nondeterminism with more wall-clock (06 T23).
- *Park the worker in `snapshot_base` only* — that is after the claim, so cancel is guaranteed to
  take the **running** branch and the queued branch under test is never entered at all.
- *Keep `armed` and re-arm it in a loop* — an event that means "the race came out my way" cannot be
  made into "the race is arranged my way" by watching it longer.

## 4. Acceptance → test map

| # | Acceptance | Test |
|---|---|---|
| 1 | the window-B ordering is *arranged*, not hoped for: worker parked before the claim, released inside cancel's transition, claim observes `queued` | `tests/test_dispatch.py::test_cancel_losing_the_claim_still_stops_the_worker` (its `stores_seen` assertion) |
| 2 | the premise witness cannot be starved: the cancel thread always reaches its transition because the worker cannot claim first | same test (`racing.entered_transition`) |
| 3 | the delivery assertion is still load-bearing | reverse injections `C04 #1` / `C04 #2` in `tests/test_reverse_checks.py` (unchanged) |
| 4 | the other two C04 cancel tests are unaffected | `test_cancel_queued_aborts_without_side_effects`, `test_cancel_after_a_claim_takes_the_running_path` |

## 5. Evidence

Red-before (this branch's test file, previous barrier, against the same product code — the failure
mode is a 30 s premise timeout, so the probe shortens it to 5 s):

```text
$ PYTHONPATH=$PWD uv run python /tmp/c04b/repro_c08.py
racing.armed fired? False
row when the premise assert gives up: running
worker is parked at: snapshot_base (post-claim gate)
=> C08's log reproduced: the test's premise never held
```

Green-after:

```text
$ uv run pytest tests/test_dispatch.py -k cancel
4 passed, 13 deselected in 0.20s
```

Stability, isolation 50×:

```text
$ for i in $(seq 1 50); do uv run pytest \
    tests/test_dispatch.py::test_cancel_losing_the_claim_still_stops_the_worker || exit 1; done
iterations=50 fail=0
```

Stability, full gate with xdist (`check.sh all` → `check.sh test` = `-n auto --dist loadfile`).
Run on this branch **and on pristine `main` (`c9a30f610`, i.e. with the old barrier)** in the same
session, same machine, same load — that control is the point, because a full-suite run on this
repo has other pre-existing flakes and they must not be mistaken for this one.

```text
# pristine main: the OLD barrier (C04 #90's test), 3 full-suite runs
$ cd /home/postel/workspace/wt/c04b-main && for r in 1 2 3; do bash scripts/check.sh test; done
pristine-main run1 exit=1  2 failed, 2543 passed, 1 skipped in 147.63s
  FAILED tests/test_rpc_caps_errors.py::test_real_kernel_ws_end_to_end_run_events_and_caps
  FAILED tests/test_dispatch.py::test_cancel_losing_the_claim_still_stops_the_worker
pristine-main run2 exit=1  2 failed, 2543 passed, 1 skipped, 1 warning in 152.98s
  FAILED tests/test_recovery.py::test_rerun_creates_new_task_id
  FAILED tests/test_dispatch.py::test_cancel_losing_the_claim_still_stops_the_worker
pristine-main run3 exit=1  1 failed, 2544 passed, 1 skipped in 128.68s
  FAILED tests/test_dispatch.py::test_cancel_losing_the_claim_still_stops_the_worker

# this branch: the NEW barrier, 7 full-gate runs
$ for r in 1 2 3 4 5 6 7; do bash scripts/check.sh all; done
c04b run1 exit=1  1 failed, 2544 passed, 1 skipped in 135.82s
  FAILED tests/test_rpc_threads_runs.py::test_park_deny_feeds_the_denial_back_and_continues
c04b run2 exit=1  1 failed, 2544 passed, 1 skipped in 160.32s
  FAILED tests/test_recovery.py::test_rerun_creates_new_task_id
c04b run3 exit=0  2545 passed, 1 skipped in 132.67s
c04b run4 exit=0  2545 passed, 1 skipped in 116.09s
c04b run5 exit=0  2545 passed, 1 skipped in 115.31s
c04b run6 exit=0  2545 passed, 1 skipped in 111.52s
c04b run7 exit=0  2545 passed, 1 skipped in 118.36s
```

**The target test: 3/3 red on `main`, 0/7 red here — and 5 consecutive green full gates
(runs 3–7).** `main` failed the target in *every* full-suite run with exactly C08's assertion
(`racing.armed` unset, 30 s premise timeout): under xdist `-n auto` the flake is far more
reachable than the 1-in-6 originally reported, which is why "rare" undersold it.

The two reds in runs 1–2 are **not** this test and **not** this diff:

| test | this branch | pristine `main` (no diff here) |
|---|---|---|
| `test_cancel_losing_the_claim_still_stops_the_worker` | **0/7** | **3/3** |
| `test_recovery::test_rerun_creates_new_task_id` | 1/7 | 1/3 (+ 2/30 isolated) |
| `test_rpc_threads_runs::test_park_deny_feeds_the_denial_back_and_continues` | 1/7 | fails 1/12 isolated |
| `test_rpc_caps_errors::test_real_kernel_ws_end_to_end_run_events_and_caps` | 0/7 | 1/3 |

Every unrelated red also occurs on a tree that does not contain this change, so none of them is
attributable to this PR, and fixing them is out of scope (the instruction was explicitly not to fix
an unrelated test in this PR). `test_recovery::test_rerun_creates_new_task_id` is the *same family*
as C04 window A — its T44 cleanup `orch.cancel(...)` races the worker's own termination and gets
`INVALID_PARAMS: 任务已结束，不能再取消` — so it is worth its own slice; the other two are
separate wait/timing issues.

Reverse injections still red on an assertion:

```text
$ uv run pytest tests/test_reverse_checks.py -k C04
3 passed, 175 deselected in 2.59s
```

## 6. Codemap

`06-pitfalls.md` gains **T90** (T87–T89 were taken by D04b while this branch was in flight): "a conditional side-effect inside the racer is not a barrier — hold
the party whose position you claim, and assert the later gate". This supersedes the last bullet of
T79, which said the right thing about *ordering* but left the witness conditional.

## 7. Non-goals

Product behaviour (merged in #90, unchanged here); `FakeAcquirer` / `GatedCandidateMaker` semantics
for the other cancel tests; any change to `scripts/check.sh` or the xdist policy.
